"""Verified upload previews; execution runs only with a single-use ownership token that a
dry run of the same plan registered moments before."""

from __future__ import annotations

import hashlib
import os
import stat
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from pydantic import Field, ValidationError, field_validator

from . import arduino_compile as compiler
from .arduino_head import holds_snapshot, sketch_entries
from .arduino_install import (
    held_directory,
    operation_lock,
    read_bounded,
    verify_cli,
    verify_runtime,
)
from .arduino_manifest import CLI_SHA256, canonical_bytes
from .arduino_process import closed_environment, run_bounded, sandbox_argv
from .arduino_toolchain import ArduinoError, ArduinoRuntime, _display_digest, _fingerprint
from .git_execution import GitOperationError, Repository

_SYS_TTY = Path("/sys/class/tty")

# Serial-ownership tokens: token -> (plan binding, monotonic expiry, device_ref).
# Process-local, so a restart forgets every token and execution fails closed. This server
# shares no secret with the API and cannot tell who issued a token; it enforces presence,
# single use, the lifetime and the binding to a plan it recomputes itself. A token is never
# logged, shown or hashed into a plan. One live token per device, and OWNERSHIP_LIMIT
# devices: repeated dry runs for one board cannot fill the table against another's upload.
OWNERSHIP_TTL_S = 60.0
OWNERSHIP_LIMIT = 8
_OWNERSHIP: dict[str, tuple[str, float, str]] = {}
_OWNERSHIP_LOCK = threading.Lock()


def _live_tokens() -> dict[str, tuple[str, float, str]]:
    """The table without its expired entries; the caller holds the lock."""
    now = time.monotonic()
    for token in [token for token, entry in _OWNERSHIP.items() if entry[1] <= now]:
        del _OWNERSHIP[token]
    return _OWNERSHIP


def _register_token(token: str, binding: str, device_ref: str) -> None:
    """A device's newer registration replaces its older one: one upload per device."""
    with _OWNERSHIP_LOCK:
        live = _live_tokens()
        if token in live:
            raise ArduinoError("ownership_token_reused")
        older = [held for held, entry in live.items() if entry[2] == device_ref]
        if not older and len(live) >= OWNERSHIP_LIMIT:  # one entry per device
            raise ArduinoError("resource_limit")
        for held in older:
            del live[held]
        live[token] = (binding, time.monotonic() + OWNERSHIP_TTL_S, device_ref)


def _consume_token(token: str) -> str:
    """Single use: the token is gone whatever the upload then does."""
    with _OWNERSHIP_LOCK:
        entry = _live_tokens().pop(token, None)
    if entry is None:
        raise ArduinoError("ownership_token_invalid")
    return entry[0]


def _o_path() -> int:
    """Linux's O_PATH. There is no fallback to a real open, which would invoke the
    serial driver's open/reset, so other platforms refuse."""
    if not hasattr(os, "O_PATH"):
        raise ArduinoError("device_unavailable")
    flag: int = getattr(os, "O_PATH")  # noqa: B009 - Linux-only attribute
    return flag


_PROC = Path("/proc")


def _sysfs_text(path: Path) -> str:
    with path.open() as source:
        value = source.read(256)
    if len(value) == 256:
        raise ValueError("resource_limit")
    return value.strip()


class UploadArgs(compiler.CompileArgs):
    build_id: str
    device_ref: str = Field(min_length=5, max_length=200)
    ownership_token: str | None = Field(default=None, pattern="^[0-9a-f]{32}$")

    @field_validator("build_id")
    @classmethod
    def valid_build_id(cls, value: str) -> str:
        if str(uuid.UUID(value)) != value:
            raise ValueError("invalid_arguments")
        return value

    @field_validator("device_ref")
    @classmethod
    def valid_device(cls, value: str) -> str:
        if (
            not value.startswith("usb:")
            or not value.isprintable()
            or any(char in value for char in "/\\\x00")
        ):
            raise ValueError("invalid_arguments")
        return value


@dataclass(frozen=True)
class UsbTarget:
    device_ref: str
    path: str
    location: str
    serial: str | None
    vid: int
    pid: int

    @property
    def identity_basis(self) -> str:
        return "serial" if self.serial else "port_position"


def enumerate_usb() -> list[UsbTarget]:
    """Read Linux USB sysfs metadata only; never open or reset a serial port."""
    result = []
    for tty in _SYS_TTY.iterdir():
        if not tty.name.startswith(("ttyUSB", "ttyACM")):
            continue
        try:
            device = (tty / "device").resolve(strict=True)
            usb = next(
                parent
                for parent in (device, *device.parents)
                if (parent / "idVendor").is_file() and (parent / "idProduct").is_file()
            )
            vid = int(_sysfs_text(usb / "idVendor"), 16)
            pid = int(_sysfs_text(usb / "idProduct"), 16)
            serial_path = usb / "serial"
            serial = _sysfs_text(serial_path) if serial_path.is_file() else None
            if serial and (serial.startswith("port-") or not serial.isprintable()):
                serial = None
            ref = "usb:" + (serial or "port-" + usb.name)
            UploadArgs.valid_device(ref)
            result.append(UsbTarget(ref, "/dev/" + tty.name, usb.name, serial, vid, pid))
        except (OSError, ValueError, StopIteration):
            continue
    return result


def resolve_device(device_ref: str) -> UsbTarget:
    matches = [device for device in enumerate_usb() if device.device_ref == device_ref]
    if not matches:
        raise ArduinoError("device_unavailable")
    if len(matches) != 1:
        raise ArduinoError("device_ambiguous")
    device = matches[0]
    if (device.vid, device.pid) not in _USB_PROFILES:
        raise ArduinoError("profile_unsupported")
    return device


# The frozen profiles' USB identities, each with the profiles it can be: the Uno's own
# interface is a known Uno, and the CH340 bridge that Uno and Nano clones use is not
# evidence of a board model. Every other USB identity refuses.
_UNO_ONLY = frozenset({"arduino:avr:uno"})
_USB_PROFILES: dict[tuple[int, int], frozenset[str]] = {
    (0x2341, 0x0043): _UNO_ONLY,
    (0x2A03, 0x0043): _UNO_ONLY,
    (0x1A86, 0x7523): frozenset(compiler.BOARDS),
}


def refuse_incompatible_profile(device: UsbTarget, fqbn: str) -> None:
    """A known board's USB identity refuses every profile but its own."""
    if fqbn not in _USB_PROFILES.get((device.vid, device.pid), frozenset()):
        raise ArduinoError("profile_unsupported")


def application_artifact(manifest: dict[str, Any], sketch: str) -> dict[str, Any]:
    expected = sketch.split("/")[-1] + ".ino.hex"
    matches = [
        entry
        for entry in manifest["artifacts"]
        if entry["path"] == expected and entry["kind"] == "hex"
    ]
    if len(matches) != 1:
        raise ArduinoError("integrity_mismatch")
    return dict(matches[0])


def upload_outcome(result: dict[str, Any]) -> dict[str, Any]:
    state = (
        "flashed"
        if result["ok"] and result["started"]
        else ("unknown" if result["started"] else "unchanged")
    )
    return {"device_state": state, **result}


def _device_stat(device: UsbTarget) -> tuple[int, int, int]:
    info = Path(device.path).lstat()
    if not stat.S_ISCHR(info.st_mode):
        raise ArduinoError("device_unavailable")
    return info.st_dev, info.st_ino, info.st_rdev


def _refuse_busy(device: UsbTarget) -> None:
    """Check readable process handles without opening the target; owned jobs also serialize."""
    for process in _PROC.iterdir():
        if not process.name.isdecimal():
            continue
        try:
            for handle in (process / "fd").iterdir():
                try:
                    if os.readlink(handle).removesuffix(" (deleted)") == device.path:
                        if int(process.name) == os.getpid():
                            import fcntl

                            flags = fcntl.fcntl(int(handle.name), fcntl.F_GETFL)
                            if flags & _o_path():
                                continue
                        raise ArduinoError("device_busy")
                except FileNotFoundError:
                    continue
        except (PermissionError, FileNotFoundError):
            continue


def _command(
    runtime: ArduinoRuntime,
    job: Path,
    artifact: str,
    *,
    fqbn: str,
    job_fd: int | None = None,
    packages_fd: int | None = None,
    device_fd: int | None = None,
    preview: bool = False,
) -> tuple[str, ...]:
    argv = (
        str(runtime.cli_path),
        "--config-file",
        str(job / "arduino-cli.json"),
        "--no-color",
        "upload",
        "--fqbn",
        compiler._profile(fqbn),
        "--port",
        "/dev/solus-upload",
        "--protocol",
        "serial",
        "--input-file",
        str(job / "output" / artifact),
        "--verify",
    )
    return sandbox_argv(
        runtime.cli_path,
        job,
        argv,
        packages=runtime.root / "data/packages",
        writable_fd=job_fd,
        packages_fd=packages_fd,
        device_fd=device_fd,
        upload=True,
        preview=preview,
    )


def _manifest(
    runtime: ArduinoRuntime,
    snapshot: compiler.SketchSnapshot,
    toolchain: str,
    args: UploadArgs,
    deadline: float,
) -> dict[str, Any]:
    with held_directory(runtime.root / "builds" / args.build_id) as (build, _):
        manifest = compiler._existing_build(
            build, snapshot, toolchain, args.build_id, deadline, fqbn=args.fqbn
        )
    if manifest is None:
        raise ArduinoError("integrity_mismatch")
    application_artifact(manifest, args.sketch)
    return manifest


def hex_image(body: bytes, limit: int) -> bytes:
    """The bytes an Intel HEX file places from address 0, gaps as 0xFF. Record types
    00, 01, 02 and 04 only; every checksum is verified; an overlap, data after the end
    record or anything at or past `limit` refuses."""
    image = bytearray()
    placed = bytearray(limit)
    base, ended = 0, False
    for line in body.split():
        try:
            if ended or not line.startswith(b":"):
                raise ValueError
            record = bytes.fromhex(line[1:].decode("ascii"))
        except ValueError:
            raise ArduinoError("integrity_mismatch") from None
        if len(record) < 5 or len(record) != record[0] + 5 or sum(record) % 256:
            raise ArduinoError("integrity_mismatch")
        kind, data = record[3], record[4:-1]
        start = base + int.from_bytes(record[1:3], "big")
        if kind == 0 and start + len(data) <= limit and not any(placed[start : start + len(data)]):
            image.extend(b"\xff" * (start + len(data) - len(image)))
            image[start : start + len(data)] = data
            placed[start : start + len(data)] = b"\x01" * len(data)
        elif kind == 1 and not data:
            ended = True
        elif kind in (2, 4) and len(data) == 2:
            base = int.from_bytes(data, "big") << (4 if kind == 2 else 16)
        else:
            raise ArduinoError("integrity_mismatch")
    if not ended or not image:
        raise ArduinoError("integrity_mismatch")
    return bytes(image)


def _application_bytes(body: bytes, fqbn: str) -> int:
    """The bytes an upload writes: the image the HEX places (the one the chip compare reads),
    never the size of the text that carries it (which is over twice as large)."""
    return len(hex_image(body, compiler.BOARDS[fqbn].max_app_bytes))


def verified_artifact_body(build: Path, artifact: dict[str, Any]) -> bytes:
    """A published build's application artifact, only when it still has its recorded digest."""
    body = read_bounded(build / artifact["path"], 32 * 1024**2)
    if hashlib.sha256(body).hexdigest() != artifact["sha256"]:
        raise ArduinoError("integrity_mismatch")
    return body


def _commit_state(
    root: Path, sketch: str, snapshot: compiler.SketchSnapshot
) -> tuple[str, str | None]:
    """The Commit row and the full HEAD id: whether the snapshot being flashed is HEAD's
    sketch, by content. `git status` is not asked: it trusts the index, whose flags and
    cached stat data can hide an edit. Read without writing; nothing is guessed when the
    repository cannot be read."""
    try:
        repo = Repository(root)
        head = repo.head()
        entries = sketch_entries(repo, head, sketch)
    except GitOperationError as exc:
        return f"not read ({exc})", None
    except (OSError, ValueError):  # ValueError: a config key that is not UTF-8
        return "not read (unsupported_repository)", None
    # Clean only when equal: a listing the snapshot rules refuse is not the snapshot.
    same = holds_snapshot(entries, repo.oid_length, sketch, snapshot) is True
    state = " (clean)" if same else f" + uncommitted changes in {sketch}"
    return head[:12] + state, head


def usb_rows(device: UsbTarget, fqbn: str) -> list[tuple[str, str]]:
    """What a card says about the device: observed USB facts apart from the selected profile."""
    return [
        ("Device", device.device_ref),
        ("Observed port", device.path),
        ("USB VID:PID", f"{device.vid:04x}:{device.pid:04x}"),
        (
            "USB identity basis",
            "USB serial"
            if device.serial
            else "Port-bound USB location; not a unique board identity",
        ),
        ("Selected board profile", fqbn),
        (
            "Observed board",
            "Unknown MCU behind USB bridge"
            if device.vid == 0x1A86
            else "USB identity compatible with selected profile",
        ),
    ]


def _preview(
    root: Path,
    args: UploadArgs,
    runtime: ArduinoRuntime,
    snapshot: compiler.SketchSnapshot,
    manifest: dict[str, Any],
    device: UsbTarget,
) -> dict[str, Any]:
    artifact = application_artifact(manifest, args.sketch)
    job = runtime.root / "builds" / (".upload-" + args.build_id)
    commit_row, commit = _commit_state(root, args.sketch, snapshot)
    body = verified_artifact_body(runtime.root / "builds" / args.build_id, artifact)
    values = [
        ("Workspace", str(root)),
        ("Sketch", args.sketch),
        ("Commit", commit_row),
        *usb_rows(device, args.fqbn),
        (
            "Serial ownership",
            "Solus holds this port for the upload; execution needs its single-use token",
        ),
        ("Consequence", "Replace existing firmware with this application; one attempt, no retry"),
        ("Build ID", args.build_id),
        ("Application artifact", artifact["path"]),
        ("Application size", f"{_application_bytes(body, args.fqbn)} bytes"),
        ("Source SHA-256", _display_digest(snapshot.sha256)),
        ("CLI SHA-256", _display_digest(CLI_SHA256)),
        ("Toolchain SHA-256", _display_digest(manifest["toolchain_sha256"])),
        ("Manifest SHA-256", _display_digest(manifest["manifest_sha256"])),
        ("Artifact SHA-256", _display_digest(artifact["sha256"])),
    ]
    command = canonical_bytes(
        _command(runtime, job, artifact["path"], fqbn=args.fqbn, preview=True)
    ).decode()
    values.extend(
        (f"Exact sandbox argv {index // 400 + 1}", command[index : index + 400])
        for index in range(0, len(command), 400)
    )
    if len(values) >= 40 or any(len(value) > 400 or not value.isprintable() for _, value in values):
        raise ArduinoError("preview_too_large")
    rows = [{"label": label, "before": None, "after": value} for label, value in values]
    fingerprint = _fingerprint(
        {
            "rows": rows,
            "device": asdict(device),
            "inode": _device_stat(device),
            "source": snapshot.identity,
            "commit": commit,
        }
    )
    rows.append({"label": "Plan fingerprint", "before": None, "after": fingerprint})
    return {"ok": True, "dry_run": True, "preview": rows, "fingerprint": fingerprint}


@dataclass(frozen=True)
class _Plan:
    runtime: ArduinoRuntime
    snapshot: compiler.SketchSnapshot
    manifest: dict[str, Any]
    device: UsbTarget
    preview: dict[str, Any]

    def binding(self, args: UploadArgs) -> str:
        """What a token is bound to: this exact plan, device and build."""
        return _fingerprint(
            {
                "fingerprint": self.preview["fingerprint"],
                "device_ref": args.device_ref,
                "build_id": args.build_id,
            }
        )


def _plan(root: Path, args: UploadArgs, deadline: float) -> _Plan:
    """Verify the whole plan from current state, write-free and without opening the device.
    The preview and the execution both come through here, so they agree or refuse."""
    runtime = ArduinoRuntime()
    verify_cli(runtime.cli_path)
    toolchain = verify_runtime(runtime.root, runtime.config(), deadline=deadline)
    snapshot = compiler.read_sketch(root, args.sketch, deadline=deadline)
    if compiler._build_id(root, snapshot, toolchain, args.fqbn) != args.build_id:
        raise ArduinoError("stale_state")
    manifest = _manifest(runtime, snapshot, toolchain, args, deadline)
    device = resolve_device(args.device_ref)
    refuse_incompatible_profile(device, args.fqbn)
    preview = _preview(root, args, runtime, snapshot, manifest, device)
    return _Plan(runtime, snapshot, manifest, device, preview)


def arduino_upload(
    root: Path,
    *,
    sketch: str,
    fqbn: str,
    build_id: str,
    device_ref: str,
    dry_run: bool = False,
    ownership_token: str | None = None,
) -> dict[str, Any]:
    """Preview the immutable build and target; execute only with the single-use ownership
    token that a dry run of this same plan registered."""
    try:
        args = UploadArgs.model_validate(
            {
                "sketch": sketch,
                "fqbn": fqbn,
                "build_id": build_id,
                "device_ref": device_ref,
                "dry_run": dry_run,
                "ownership_token": ownership_token,
            }
        )
    except ValidationError:
        raise ArduinoError("invalid_arguments") from None
    deadline = time.monotonic() + 120
    root = root.absolute()
    if args.dry_run:
        # No busy check here: the session Solus pauses for the flash holds the port while
        # the card is shown. The launch refuses a port anyone still has open.
        plan = _plan(root, args, deadline)
        if args.ownership_token is not None:
            _register_token(args.ownership_token, plan.binding(args), args.device_ref)
        return plan.preview
    # O_PATH pins a node, not the serial driver's ownership, and the uploader reopens its
    # port. So execution needs the token of whoever holds the port for this upload, and
    # refuses without one before any device inspection.
    if args.ownership_token is None:
        raise ArduinoError("ownership_token_required")
    bound = _consume_token(args.ownership_token)
    # The lock compile and prepare take, after the token is spent: a busy refusal still
    # uses the token up. Revalidation and the launch both run under it, so no second
    # upload, compile or install overlaps this one.
    with operation_lock(ArduinoRuntime().root.parent):
        plan = _plan(root, args, deadline)
        if plan.binding(args) != bound:
            raise ArduinoError("stale_state")
        return _execute(
            root,
            plan.runtime,
            args,
            plan.device,
            _device_stat(plan.device),
            plan.snapshot,
            plan.manifest,
            deadline,
        )


def _execute(
    root: Path,
    runtime: ArduinoRuntime,
    args: UploadArgs,
    device: UsbTarget,
    device_inode: tuple[int, int, int],
    snapshot: compiler.SketchSnapshot,
    manifest: dict[str, Any],
    deadline: float,
) -> dict[str, Any]:
    with held_directory(runtime.root / "data/packages") as (_, packages_fd):
        verify_runtime(runtime.root, runtime.config(), deadline=deadline)
        observed = (runtime.root / "data/packages").lstat()
        pinned = os.fstat(packages_fd)
        if (observed.st_dev, observed.st_ino) != (pinned.st_dev, pinned.st_ino):
            raise ArduinoError("stale_state")
        with held_directory(runtime.root / "builds") as (builds, builds_fd):
            name = ".upload-" + args.build_id
            os.mkdir(name, mode=0o700, dir_fd=builds_fd)
            with held_directory(builds / name) as (job, job_fd):
                try:
                    canonical_job = runtime.root / "builds" / name
                    compiler._prepare_job(job, canonical_job, args.sketch.split("/")[-1], snapshot)
                    artifact = application_artifact(manifest, args.sketch)
                    body = verified_artifact_body(builds / args.build_id, artifact)
                    if len(body) != artifact["size_bytes"]:
                        raise ArduinoError("integrity_mismatch")
                    (job / "output" / artifact["path"]).write_bytes(body)
                    if compiler.read_sketch(root, args.sketch, deadline=deadline) != snapshot:
                        raise ArduinoError("stale_state")
                    if (
                        verify_runtime(runtime.root, runtime.config(), deadline=deadline)
                        != manifest["toolchain_sha256"]
                    ):
                        raise ArduinoError("stale_state")
                    return _run_upload(
                        runtime,
                        device,
                        device_inode,
                        canonical_job,
                        job_fd,
                        packages_fd,
                        artifact["path"],
                        deadline,
                        fqbn=args.fqbn,
                    )
                finally:
                    compiler._cleanup_job(name, builds_fd, job_fd)


def _run_upload(
    runtime: ArduinoRuntime,
    device: UsbTarget,
    device_inode: tuple[int, int, int],
    job: Path,
    job_fd: int,
    packages_fd: int,
    artifact: str,
    deadline: float,
    *,
    fqbn: str,
) -> dict[str, Any]:
    with held_device(device, device_inode) as descriptor:
        return upload_outcome(
            run_bounded(
                _command(
                    runtime,
                    job,
                    artifact,
                    fqbn=fqbn,
                    job_fd=job_fd,
                    packages_fd=packages_fd,
                    device_fd=descriptor,
                ),
                cwd=job,
                env=closed_environment(job),
                deadline=deadline,
            )
        )


@contextmanager
def held_device(device: UsbTarget, device_inode: tuple[int, int, int]) -> Iterator[int]:
    """The planned node, held for one launch: still the node and the USB device the plan
    saw, and open in no process. An upload and a chip read both launch through here."""
    before = _device_stat(device)
    if before != device_inode:
        raise ArduinoError("stale_state")
    # O_PATH holds the inode without invoking the serial driver's open/reset operation.
    descriptor = os.open(device.path, _o_path() | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        pinned = os.fstat(descriptor)
        if (pinned.st_dev, pinned.st_ino, pinned.st_rdev) != before or not stat.S_ISCHR(
            pinned.st_mode
        ):
            raise ArduinoError("stale_state")
        if resolve_device(device.device_ref) != device or _device_stat(device) != before:
            raise ArduinoError("stale_state")
        _refuse_busy(device)
        yield descriptor
    finally:
        os.close(descriptor)
