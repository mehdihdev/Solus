"""Read one board's chip through its bootloader, writing nothing to it, and name the
workspace build it runs."""

from __future__ import annotations

import datetime
import hashlib
import os
import shutil
import stat
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from pydantic import Field, ValidationError, field_validator

from . import arduino_compile as compiler
from .arduino_head import same_as_head, sketch_entries, tree_entry
from .arduino_install import (
    held_descriptor,
    held_directory,
    operation_lock,
    read_bounded,
    verify_cli,
    verify_runtime,
)
from .arduino_manifest import AVRDUDE_PATH, AVRDUDE_SHA256, CLI_SHA256, canonical_bytes
from .arduino_process import (
    AVRDUDE_IMAGE,
    cancelled,
    check_deadline,
    closed_environment,
    run_bounded,
    sandbox_argv,
    sealed_image,
)
from .arduino_toolchain import ArduinoError, ArduinoRuntime, _display_digest, _fingerprint
from .arduino_upload import (
    UploadArgs,
    UsbTarget,
    _device_stat,
    application_artifact,
    held_device,
    hex_image,
    refuse_incompatible_profile,
    resolve_device,
    usb_rows,
    verified_artifact_body,
)
from .git_execution import GitOperationError, Repository
from .progress import OUTPUT_CALLBACK, LineOutput

READ_DEADLINE_S = 300.0
# Comparison builds stop this long before the deadline, so the read itself still runs.
# avrdude gives a silent bootloader ten attempts, about 54 s; a Nano may need two speeds.
READ_RESERVE_S = 120.0
FLASH_BYTES = 32 * 1024
MAX_EARLIER = 5  # commits before HEAD that changed the sketch
MAX_CANDIDATES = 7
MAX_READBACKS = 64
EFFECT = (
    "Restarts the board through its bootloader, reads its chip signature and flash, "
    "writes nothing to it"
)
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class ReadChipArgs(compiler.CompileArgs):
    device_ref: str = Field(min_length=5, max_length=200)

    @field_validator("device_ref")
    @classmethod
    def usb_reference(cls, value: str) -> str:
        return UploadArgs.valid_device(value)


@dataclass(frozen=True)
class ChipCandidate:
    """One build the chip may be running; `reason` says why it cannot be compared."""

    label: str
    commit: str | None
    snapshot: compiler.SketchSnapshot | None = None
    reason: str | None = None

    def entry(self, **extra: str | None) -> dict[str, str | None]:
        return {"label": self.label, "commit": self.commit, **extra}


@dataclass(frozen=True)
class ChipPlan:
    runtime: ArduinoRuntime
    toolchain: str
    device: UsbTarget
    inode: tuple[int, int, int]
    candidates: tuple[ChipCandidate, ...]
    preview: dict[str, Any]


def commit_snapshot(
    repo: Repository, commit: str, sketch: str, blobs: dict[str, bytes]
) -> compiler.SketchSnapshot:
    """One commit's sketch directory, read from the object store under the working-copy
    snapshot's rules. Anything those rules exclude refuses the commit; nothing is skipped."""
    entries = sketch_entries(repo, commit, sketch)
    if len(entries) > compiler.MAX_SOURCE_ENTRIES:
        raise ArduinoError("resource_limit")
    files: dict[str, bytes] = {}
    for entry in entries:
        relative, blob = tree_entry(entry, sketch)
        if blob not in blobs:
            blobs[blob] = repo.verified_object("blob", blob)
        files[relative] = blobs[blob]
        if (
            len(files[relative]) > compiler.MAX_SOURCE_FILE_BYTES
            or sum(map(len, files.values())) > compiler.MAX_SOURCE_BYTES
        ):
            raise ArduinoError("resource_limit")
    if sketch.split("/")[-1] + ".ino" not in files:
        raise ArduinoError("invalid_sketch")
    return compiler.SketchSnapshot(
        MappingProxyType(files), compiler.snapshot_digest(files), (0, 0, 0, 0)
    )


def chip_candidates(
    root: Path, sketch: str, deadline: float
) -> tuple[compiler.SketchSnapshot, tuple[ChipCandidate, ...]]:
    """The working copy and the builds to compare: the working copy when it differs from
    HEAD and no listed commit has its content, HEAD, and up to five earlier commits that
    changed the sketch. Read without writing. A HEAD whose snapshot is refused is still
    told apart from the working copy by blob ids: equal, those bytes are listed as HEAD;
    unknown, the working copy is not listed at all. With no repository this server
    reads, the working copy is listed with the refusal and no commit claim."""
    working = compiler.read_sketch(root, sketch, deadline=deadline)
    commits: list[str] = []
    unread: str | None = None
    try:
        repo = Repository(root)
        head = repo.head()
        # One more than the limit: HEAD itself may be the first commit the log names.
        log = repo.run(
            [
                "log",
                "--no-show-signature",  # on the command line too: no gpg.program runs
                f"--max-count={MAX_EARLIER + 1}",
                "--format=%H",
                "--",
                sketch,
            ]
        )
        earlier = [commit for commit in log.decode("ascii").split() if commit != head]
        commits = [head, *earlier[:MAX_EARLIER]]
        for commit in commits:
            repo.check_oid(commit)
    except (OSError, ValueError) as exc:  # no repository this server can read
        commits = []
        # As the upload's Commit row: a refusal code, never an OS or decoding message.
        refused = isinstance(exc, GitOperationError)
        unread = str(exc) if refused else "unsupported_repository"
    found: list[ChipCandidate] = []
    seen: set[str] = set()
    blobs: dict[str, bytes] = {}
    uncommitted = True
    for commit in commits:
        check_deadline(deadline)
        label = ("HEAD " if commit == head else "") + commit[:12]
        try:
            snapshot = commit_snapshot(repo, commit, sketch, blobs)
        except (ArduinoError, GitOperationError) as exc:
            same = commit == head and same_as_head(repo, head, sketch, working)
            uncommitted = uncommitted and same is False
            if not same:
                found.append(ChipCandidate(label, commit, reason=str(exc)))
                continue
            snapshot = working
        if snapshot.sha256 not in seen:
            seen.add(snapshot.sha256)
            found.append(ChipCandidate(label, commit, snapshot))
    if uncommitted and working.sha256 not in seen:
        state = "uncommitted" if unread is None else f"Git not read: {unread}"
        found.insert(0, ChipCandidate(f"working copy ({state})", None, working))
    return working, tuple(found[:MAX_CANDIDATES])


def chip_job(device_ref: str) -> str:
    """The job directory's name under builds/: one per device, the same in the preview."""
    return ".chip-" + str(uuid.uuid5(compiler.BUILD_NAMESPACE, device_ref))


def avrdude_argv(
    runtime: ArduinoRuntime,
    job: Path,
    fqbn: str,
    baud: int,
    *,
    job_fd: int | None = None,
    packages_fd: int | None = None,
    device_fd: int | None = None,
    image: int | None = None,
    preview: bool = False,
) -> tuple[str, ...]:
    """The one avrdude launch: two read operations and nothing that can write.
    Never -e, -F, -t, a write or verify operation, a fuse or a lock memory."""
    board = compiler.BOARDS[compiler._profile(fqbn)]
    if baud not in board.bauds or ":" in str(job):  # ':' separates a -U operation's fields
        raise ArduinoError("invalid_arguments")
    output = job / "output"
    argv = (
        AVRDUDE_IMAGE,
        "-C",
        str(job / "data/packages" / Path(AVRDUDE_PATH).parents[1] / "etc/avrdude.conf"),
        "-p",
        board.mcu,
        "-c",
        "arduino",
        "-P",
        "/dev/solus-upload",
        "-b",
        str(baud),
        "-D",
        "-q",
        "-U",
        f"signature:r:{output / 'signature.hex'}:h",
        "-U",
        f"flash:r:{output / 'flash.bin'}:r",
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
        images=((AVRDUDE_IMAGE, image),),
    )


def chip_plan(root: Path, args: ReadChipArgs, deadline: float) -> ChipPlan:
    """Verify the whole plan from current state, write-free and without opening the
    device. The preview and the execution both come through here."""
    runtime = ArduinoRuntime()
    verify_cli(runtime.cli_path)
    toolchain = verify_runtime(runtime.root, runtime.config(), deadline=deadline)
    sealed_image(runtime.root / "data/packages" / AVRDUDE_PATH, AVRDUDE_SHA256)
    device = resolve_device(args.device_ref)
    refuse_incompatible_profile(device, args.fqbn)
    inode = _device_stat(device)
    working, candidates = chip_candidates(root, args.sketch, deadline)
    bauds = compiler.BOARDS[args.fqbn].bauds
    refused = [f"{c.label} ({c.reason})" for c in candidates if c.snapshot is None]
    values = [
        ("Workspace", str(root)),
        ("Sketch", args.sketch),
        *usb_rows(device, args.fqbn),
        ("Effect", EFFECT),
        (
            "Bootloader speeds",
            f"{bauds[0]} baud"
            + "".join(
                f", then {baud} baud once if the board does not answer" for baud in bauds[1:]
            ),
        ),
        ("Compared with", ", ".join(c.label for c in candidates if c.snapshot is not None)),
        *([("Not comparable", ", ".join(refused))] if refused else []),
        (
            "Comparison builds",
            "compiled offline in the sandbox when not already built; nothing is sent to the board",
        ),
        ("Readback kept in", ".venv/arduino/readbacks (local, read-only)"),
        ("CLI SHA-256", _display_digest(CLI_SHA256)),
        ("avrdude SHA-256", _display_digest(AVRDUDE_SHA256)),
        ("Toolchain SHA-256", _display_digest(toolchain)),
    ]
    job = runtime.root / "builds" / chip_job(args.device_ref)
    command = canonical_bytes(avrdude_argv(runtime, job, args.fqbn, bauds[0], preview=True))
    text = command.decode()
    values.extend(
        (f"Exact sandbox argv {index // 400 + 1}", text[index : index + 400])
        for index in range(0, len(text), 400)
    )
    if len(values) >= 39 or any(len(value) > 400 or not value.isprintable() for _, value in values):
        raise ArduinoError("preview_too_large")
    rows = [{"label": label, "before": None, "after": value} for label, value in values]
    fingerprint = _fingerprint(
        {
            "rows": rows,
            "device": asdict(device),
            "inode": inode,
            "source": working.identity,
            "candidates": [
                [c.commit, c.snapshot.sha256 if c.snapshot is not None else c.reason]
                for c in candidates
            ],
        }
    )
    rows.append({"label": "Plan fingerprint", "before": None, "after": fingerprint})
    preview = {"ok": True, "dry_run": True, "preview": rows, "fingerprint": fingerprint}
    return ChipPlan(runtime, toolchain, device, inode, candidates, preview)


def arduino_read_chip(
    root: Path, *, sketch: str, fqbn: str, device_ref: str, dry_run: bool = False
) -> dict[str, Any]:
    """Preview the read, or restart the board and read it. Nothing is written to it."""
    try:
        args = ReadChipArgs.model_validate(
            {"sketch": sketch, "fqbn": fqbn, "device_ref": device_ref, "dry_run": dry_run}
        )
    except ValidationError:
        raise ArduinoError("invalid_arguments") from None
    deadline = time.monotonic() + READ_DEADLINE_S
    root = root.absolute()
    if args.dry_run:
        # No busy check and no lock: the session Solus pauses for the read holds the port
        # while the card is shown, and the lock file would be a write.
        return chip_plan(root, args, deadline).preview
    with operation_lock(ArduinoRuntime().root.parent):
        plan = chip_plan(root, args, deadline)
        built, skipped = comparison_builds(root, args, plan, deadline - READ_RESERVE_S)
        check_deadline(deadline)  # a cancelled read never reaches the device
        return read_board(args, plan, built, skipped, deadline)


def comparison_builds(
    root: Path, args: ReadChipArgs, plan: ChipPlan, deadline: float
) -> tuple[list[tuple[ChipCandidate, dict[str, Any]]], list[dict[str, str | None]]]:
    """Build every comparable candidate before the device is touched: (candidate,
    manifest) for each build, and why each of the others is not compared."""
    status = LineOutput(OUTPUT_CALLBACK.get())
    built: list[tuple[ChipCandidate, dict[str, Any]]] = []
    skipped = [c.entry(reason=c.reason) for c in plan.candidates if c.snapshot is None]
    for candidate in plan.candidates:
        if candidate.snapshot is None:
            continue
        reason: str | None = "not_built_in_time"
        if not cancelled() and time.monotonic() < deadline:
            silenced = OUTPUT_CALLBACK.set(None)  # the compiler's report never streams
            try:
                result = compiler.compile_snapshot(
                    root,
                    plan.runtime,
                    plan.toolchain,
                    args.sketch,
                    args.fqbn,
                    candidate.snapshot,
                    deadline,
                    working_copy=candidate.commit is None,
                )
                reason = None if result["ok"] else str(result.get("reason") or "command_failed")
            except ArduinoError as exc:
                reason = str(exc)
            finally:
                OUTPUT_CALLBACK.reset(silenced)
        if reason is None:
            built.append((candidate, result["artifact_manifest"]))
        else:
            skipped.append(candidate.entry(reason=reason))
        status.feed("stdout", f"comparison build {candidate.label}: {reason or 'ready'}\n".encode())
    return built, skipped


def candidate_image(builds: Path, manifest: dict[str, Any], args: ReadChipArgs) -> bytes:
    """The application image of one verified published build."""
    artifact = application_artifact(manifest, args.sketch)
    body = verified_artifact_body(builds / manifest["build_id"], artifact)
    return hex_image(body, compiler.BOARDS[args.fqbn].max_app_bytes)


def stage_chip_job(name: str, builds_fd: int) -> int:
    """Create and hold the job directory. The operation lock is held, so a directory
    already there is a crashed read's, and it is cleared."""
    try:
        os.mkdir(name, mode=0o700, dir_fd=builds_fd)
    except FileExistsError:
        leftover = os.open(name, _DIRECTORY, dir_fd=builds_fd)
        try:
            compiler._cleanup_job(name, builds_fd, leftover)
        finally:
            os.close(leftover)
        os.mkdir(name, mode=0o700, dir_fd=builds_fd)
    return os.open(name, _DIRECTORY, dir_fd=builds_fd)


def read_board(
    args: ReadChipArgs,
    plan: ChipPlan,
    built: list[tuple[ChipCandidate, dict[str, Any]]],
    skipped: list[dict[str, str | None]],
    deadline: float,
) -> dict[str, Any]:
    runtime = plan.runtime
    with held_directory(runtime.root / "data/packages") as (_, packages_fd):
        if verify_runtime(runtime.root, runtime.config(), deadline=deadline) != plan.toolchain:
            raise ArduinoError("stale_state")
        observed = (runtime.root / "data/packages").lstat()
        pinned = os.fstat(packages_fd)
        if (observed.st_dev, observed.st_ino) != (pinned.st_dev, pinned.st_ino):
            raise ArduinoError("stale_state")
        with held_directory(runtime.root / "builds") as (builds, builds_fd):
            # Images first: a build that cannot be read back never costs a board restart.
            images: list[tuple[ChipCandidate, str, bytes]] = []
            for candidate, manifest in built:
                try:
                    image = candidate_image(builds, manifest, args)
                    images.append((candidate, manifest["build_id"], image))
                except ArduinoError as exc:
                    skipped.append(candidate.entry(reason=str(exc)))
            name = chip_job(args.device_ref)
            with held_descriptor(stage_chip_job(name, builds_fd)) as (job, job_fd):
                try:
                    for part in ("data/packages", "output", "home", "tmp"):
                        (job / part).mkdir(mode=0o700, parents=True)
                    canonical_job = runtime.root / "builds" / name
                    run, tried = read_device(
                        args, plan, canonical_job, job, job_fd, packages_fd, deadline
                    )
                    return finish_read(args, plan, job, run, tried, images, skipped)
                finally:
                    compiler._cleanup_job(name, builds_fd, job_fd)


def read_device(
    args: ReadChipArgs,
    plan: ChipPlan,
    canonical_job: Path,
    job: Path,
    job_fd: int,
    packages_fd: int,
    deadline: float,
) -> tuple[dict[str, Any], list[int]]:
    """Run avrdude: once, or for a board that never answered at the first speed, once more
    at the profile's second. Every launch holds and re-checks the node as an upload does:
    the silent first attempt is long enough for the port to be taken or the board swapped."""
    runtime = plan.runtime
    tried: list[int] = []
    for baud in compiler.BOARDS[args.fqbn].bauds:
        with held_device(plan.device, plan.inode) as descriptor:
            image = sealed_image(runtime.root / "data/packages" / AVRDUDE_PATH, AVRDUDE_SHA256)
            tried.append(baud)
            run = run_bounded(
                avrdude_argv(
                    runtime,
                    canonical_job,
                    args.fqbn,
                    baud,
                    job_fd=job_fd,
                    packages_fd=packages_fd,
                    device_fd=descriptor,
                    image=image,
                ),
                cwd=job,
                env=closed_environment(canonical_job),
                deadline=deadline,
            )
        # No bootloader answered: avrdude exited non-zero having read nothing.
        if run["ok"] or not run["exit_code"] or os.listdir(job / "output"):
            break
    return run, tried


def parse_signature(body: bytes) -> str:
    """avrdude's `:h` output for the signature memory: exactly three bytes."""
    try:
        values = bytes(int(part, 16) for part in body.decode("ascii").strip().split(","))
    except ValueError:
        raise ArduinoError("integrity_mismatch") from None
    if len(values) != 3:
        raise ArduinoError("integrity_mismatch")
    return values.hex()


def answered_profile(fqbn: str, baud: int) -> str:
    """The profile whose own bootloader speed answered: a Nano that answers at its
    second speed is the other Nano."""
    if baud == compiler.BOARDS[fqbn].bauds[0]:
        return fqbn
    family = fqbn.rsplit(":", 1)[0]
    return next(
        (
            name
            for name, board in compiler.BOARDS.items()
            if name != fqbn and name.rsplit(":", 1)[0] == family and board.bauds[0] == baud
        ),
        fqbn,
    )


def finish_read(
    args: ReadChipArgs,
    plan: ChipPlan,
    job: Path,
    run: dict[str, Any],
    tried: list[int],
    images: list[tuple[ChipCandidate, str, bytes]],
    skipped: list[dict[str, str | None]],
) -> dict[str, Any]:
    outcome = {"dry_run": False, "device_state": "unchanged", "speeds_tried": tried}
    unread = skipped + [candidate.entry(reason="chip_not_read") for candidate, _, _ in images]
    if not run["ok"]:
        return {**outcome, **run, "compared": [], "not_compared": unread}
    try:
        signature = parse_signature(read_bounded(job / "output/signature.hex", 64))
        flash = read_bounded(job / "output/flash.bin", FLASH_BYTES)
    except ArduinoError:
        return {
            **outcome,
            **run,
            "ok": False,
            "reason": "read_unverified",
            "compared": [],
            "not_compared": unread,
        }
    padded = flash.ljust(FLASH_BYTES, b"\xff")
    compared = [candidate.entry(build_id=build_id) for candidate, build_id, _ in images]
    match = next(
        (
            entry
            for entry, (_, _, image) in zip(compared, images, strict=True)
            if padded.startswith(image)
        ),
        None,
    )
    device, digest = plan.device, hashlib.sha256(flash).hexdigest()
    answered = answered_profile(args.fqbn, tried[-1])
    record = {
        "schema_version": 1,
        "device_ref": device.device_ref,
        "usb": f"{device.vid:04x}:{device.pid:04x}",
        "identity_basis": device.identity_basis,
        "answered_fqbn": answered,
        "signature": signature,
        "sha256": digest,
        "size_bytes": len(flash),
        "read_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
    }
    try:
        readback_id: str | None = store_readback(plan.runtime.root, flash, record)
    except (OSError, ArduinoError):  # the read stands; the caller sees nothing was kept
        readback_id = None
    return {
        **outcome,
        "signature": signature,
        "mcu": compiler.BOARDS[args.fqbn].mcu,
        "answered_fqbn": answered,
        "readback_id": readback_id,
        "flash_sha256": _display_digest(digest),
        "size_bytes": len(flash),
        "match": match,
        "compared": compared,
        "not_compared": skipped,
        **run,
    }


def store_readback(runtime_root: Path, flash: bytes, record: dict[str, Any]) -> str:
    """Keep one read under readbacks/<uuid4>/ as read-only files, then drop the oldest
    readbacks past the limit. Every component is opened without following links."""
    readback_id = str(uuid.uuid4())
    with held_directory(runtime_root) as (_, root_fd):
        try:
            os.mkdir("readbacks", mode=0o700, dir_fd=root_fd)
        except FileExistsError:
            pass
        store = os.open("readbacks", _DIRECTORY, dir_fd=root_fd)
    with held_descriptor(store) as (_, store_fd):
        os.mkdir(readback_id, mode=0o700, dir_fd=store_fd)
        entry = os.open(readback_id, _DIRECTORY, dir_fd=store_fd)
        try:
            manifest = canonical_bytes({**record, "readback_id": readback_id})
            for name, body in (("flash.bin", flash), ("manifest.json", manifest)):
                descriptor = os.open(
                    name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400, dir_fd=entry
                )
                with os.fdopen(descriptor, "wb") as output:
                    output.write(body)
        finally:
            os.close(entry)
        prune_readbacks(store_fd)
    return readback_id


def prune_readbacks(store_fd: int) -> None:
    """Remove the oldest readbacks past the limit; anything that is not one stays."""
    kept: list[tuple[int, str]] = []
    for name in os.listdir(store_fd):
        info = os.stat(name, dir_fd=store_fd, follow_symlinks=False)
        try:
            is_readback = stat.S_ISDIR(info.st_mode) and str(uuid.UUID(name)) == name
        except ValueError:
            continue
        if is_readback:
            kept.append((info.st_mtime_ns, name))
    for _, name in sorted(kept)[: max(0, len(kept) - MAX_READBACKS)]:
        shutil.rmtree(name, dir_fd=store_fd)
