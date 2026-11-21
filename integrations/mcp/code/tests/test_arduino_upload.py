"""Upload consent binds a real USB identity and the exact immutable application build."""

import hashlib
import os
import struct
import subprocess
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from code_paths import overlay_module  # isort: skip

upload = overlay_module("arduino_upload")

UNO = "arduino:avr:uno"
NANO = "arduino:avr:nano:cpu=atmega328"
NANO_OLD = "arduino:avr:nano:cpu=atmega328old"
TOKEN = "0123456789abcdef" * 2
# One four-byte data record and the end-of-file record.
HEX = b":0400000001020304F2\n:00000001FF\n"


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b":00000001FF\n",
        HEX[:20],
        b"0400000001020304F2\n:00000001FF\n",
        b":04zz\n:00000001FF\n",
        b":\n" + HEX,
        HEX.replace(b"F2", b"F3"),
        # What the chip compare refuses, the flash card refuses too: one parser (`hex_image`).
        HEX.replace(b":00000001FF", b":0400000001020304F2\n:00000001FF"),  # an overlap
        HEX + b":0400040001020304EE\n",  # data after the end record
        b":0400000300000000F9\n" + HEX,  # a start address record
        b":020000040001F9\n" + HEX,  # past the board's application limit
    ],
)
def test_application_size_refuses_a_hex_it_cannot_count(body: bytes) -> None:
    with pytest.raises(upload.ArduinoError, match="integrity_mismatch"):
        upload._application_bytes(body, UNO)


def test_application_size_is_the_image_the_chip_compare_reads() -> None:
    extended = b":020000040000FA\n" + HEX.replace(b"\n", b"\r\n")
    assert upload._application_bytes(HEX, UNO) == upload._application_bytes(extended, UNO) == 4
    assert overlay_module("arduino_chip").hex_image is upload.hex_image


@pytest.fixture(autouse=True)
def no_registered_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(upload, "_OWNERSHIP", {})


@pytest.fixture
def executions(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The device-touching half replaced: what the token gate hands it, and nothing else."""
    calls: list[Any] = []

    def execute(
        root: Any,
        runtime: Any,
        args: Any,
        device: Any,
        inode: Any,
        snapshot: Any,
        manifest: Any,
        deadline: float,
    ) -> dict[str, Any]:
        calls.append((args, device, inode))
        return {"ok": True, "started": True, "device_state": "flashed"}

    monkeypatch.setattr(upload, "_execute", execute)
    return calls


@pytest.mark.parametrize("fqbn", [UNO, NANO, NANO_OLD])
def test_exactly_three_board_profiles_are_accepted(fqbn: str) -> None:
    args = upload.UploadArgs.model_validate(
        {
            "sketch": "Sensor",
            "fqbn": fqbn,
            "build_id": str(uuid.uuid4()),
            "device_ref": "usb:port-1-2",
        }
    )
    assert args.fqbn == fqbn


@pytest.mark.parametrize(
    "extra",
    [
        {"device_ref": "/dev/ttyUSB0"},
        {"build_id": "../bad"},
        {"dry_run": "true"},
        {"fqbn": "arduino:avr:mega"},
        {"fqbn": "arduino:avr:nano"},
        {"fqbn": "arduino:avr:nano:cpu=atmega168"},
        {"fqbn": "ARDUINO:AVR:UNO"},
        {"fqbn": "arduino:avr:uno "},
        {"port": "ttyUSB0"},
        {"ownership_token": TOKEN[:31]},
        {"ownership_token": TOKEN + "0"},
        {"ownership_token": "g" * 32},
        {"ownership_token": TOKEN.upper()},
        {"ownership_token": TOKEN + "\n"},
        {"ownership_token": 7},
    ],
)
def test_closed_upload_arguments(extra: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        upload.UploadArgs.model_validate(
            {
                "sketch": "Sensor",
                "fqbn": "arduino:avr:uno",
                "build_id": str(uuid.uuid4()),
                "device_ref": "usb:port-1-2",
                **extra,
            }
        )


def test_only_exact_application_hex_is_selected() -> None:
    good = {"path": "Sensor.ino.hex", "kind": "hex"}
    boot = {"path": "Sensor.ino.with_bootloader.hex", "kind": "hex"}
    assert upload.application_artifact({"artifacts": [boot, good]}, "Sensor") == good
    for entries in ([boot], [good, good], [{"path": "other.hex", "kind": "hex"}]):
        with pytest.raises(upload.ArduinoError, match="integrity_mismatch"):
            upload.application_artifact({"artifacts": entries}, "Sensor")


def test_usb_resolution_refuses_missing_ambiguous_and_incompatible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    good = upload.UsbTarget("usb:port-1-2", "/dev/ttyUSB0", "1-2", None, 0x1A86, 0x7523)
    monkeypatch.setattr(upload, "enumerate_usb", lambda: [good])
    assert upload.resolve_device(good.device_ref) == good
    assert good.identity_basis == "port_position"
    with pytest.raises(upload.ArduinoError, match="device_unavailable"):
        upload.resolve_device("usb:missing")
    monkeypatch.setattr(upload, "enumerate_usb", lambda: [good, good])
    with pytest.raises(upload.ArduinoError, match="device_ambiguous"):
        upload.resolve_device(good.device_ref)
    driver = upload.UsbTarget("usb:board", "/dev/ttyACM0", "1-3", "board", 0x0483, 0x5740)
    monkeypatch.setattr(upload, "enumerate_usb", lambda: [driver])
    with pytest.raises(upload.ArduinoError, match="profile_unsupported"):
        upload.resolve_device(driver.device_ref)


@pytest.mark.parametrize(
    "result,state",
    [
        ({"ok": False, "started": False}, "unchanged"),
        ({"ok": False, "started": True, "timed_out": True}, "unknown"),
        ({"ok": True, "started": True}, "flashed"),
    ],
)
def test_device_outcome_preserves_uncertain_started_upload(
    result: dict[str, Any], state: str
) -> None:
    assert upload.upload_outcome(result)["device_state"] == state


@pytest.fixture
def prepared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> tuple[Path, Any, dict[str, Any], list[Any]]:
    runtime_module = overlay_module("arduino_toolchain")
    monkeypatch.setattr(runtime_module, "_application_root", lambda: tmp_path)
    runtime = runtime_module.ArduinoRuntime()
    (tmp_path / "Sensor").mkdir()
    (tmp_path / "Sensor/Sensor.ino").write_text("void setup() {}\nvoid loop() {}\n")
    (runtime.root / "data/packages").mkdir(parents=True)
    snapshot = upload.compiler.read_sketch(tmp_path, "Sensor")
    fqbn = getattr(request, "param", UNO)
    build_id = upload.compiler._build_id(tmp_path, snapshot, "a" * 64, fqbn)
    build = runtime.root / "builds" / build_id
    build.mkdir(parents=True)
    (build / "Sensor.ino.hex").write_bytes(HEX)
    manifest = upload.compiler._artifact_manifest(
        build, snapshot, "a" * 64, build_id, time.monotonic() + 5, fqbn=fqbn
    )
    (build / "manifest.json").write_bytes(upload.canonical_bytes(manifest))
    device = upload.UsbTarget("usb:port-1-2", "/dev/null", "1-2", None, 0x1A86, 0x7523)
    monkeypatch.setattr(upload, "enumerate_usb", lambda: [device])
    monkeypatch.setattr(upload, "_refuse_busy", lambda target: None)
    monkeypatch.setattr(upload, "verify_cli", lambda path: None)
    monkeypatch.setattr(upload, "verify_runtime", lambda *args, **kwargs: "a" * 64)
    monkeypatch.setattr(upload, "_command", lambda *args, **kwargs: ("owned-upload",))
    calls: list[Any] = []

    def run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append((args, kwargs))
        assert (kwargs["cwd"] / "output/Sensor.ino.hex").read_bytes() == HEX
        return {"ok": True, "started": True, "exit_code": 0}

    monkeypatch.setattr(upload, "run_bounded", run)
    args = {
        "sketch": "Sensor",
        "fqbn": fqbn,
        "build_id": build_id,
        "device_ref": device.device_ref,
    }
    return tmp_path, runtime, args, calls


@pytest.mark.parametrize("prepared", [NANO, NANO_OLD], indirect=True)
def test_nano_build_previews_and_stages_with_its_own_profile(
    prepared: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, args, calls = prepared
    profiles: list[str] = []

    def command(*a: Any, **kw: Any) -> tuple[str, ...]:
        profiles.append(kw["fqbn"])
        return ("owned-upload",)

    monkeypatch.setattr(upload, "_command", command)
    plan = upload.arduino_upload(root, **args, dry_run=True)
    assert {"label": "Selected board profile", "before": None, "after": args["fqbn"]} in plan[
        "preview"
    ]
    assert UNO not in str(plan["preview"]) and calls == []
    # The staging helper directly, past the token gate; /dev/null is the device.
    assert internal_execute(prepared)["device_state"] == "flashed"
    assert profiles == [args["fqbn"]] * 2 and len(calls) == 1


def _plug(monkeypatch: pytest.MonkeyPatch, vid: int, pid: int) -> None:
    device = upload.UsbTarget("usb:port-1-2", "/dev/null", "1-2", None, vid, pid)
    monkeypatch.setattr(upload, "enumerate_usb", lambda: [device])


@pytest.mark.parametrize("prepared", [NANO, NANO_OLD], indirect=True)
@pytest.mark.parametrize("usb", [(0x2341, 0x0043), (0x2A03, 0x0043)])
def test_known_uno_usb_identity_refuses_a_nano_profile(
    prepared: Any, monkeypatch: pytest.MonkeyPatch, usb: tuple[int, int]
) -> None:
    root, _, args, calls = prepared
    _plug(monkeypatch, *usb)
    with pytest.raises(upload.ArduinoError, match="profile_unsupported"):
        upload.arduino_upload(root, **args, dry_run=True)
    assert calls == []


@pytest.mark.parametrize("usb", [(0x2341, 0x0043), (0x2A03, 0x0043)])
def test_uno_profile_on_its_own_usb_identity_is_the_only_compatible_claim(
    prepared: Any, monkeypatch: pytest.MonkeyPatch, usb: tuple[int, int]
) -> None:
    root, _, args, _ = prepared
    _plug(monkeypatch, *usb)
    plan = upload.arduino_upload(root, **args, dry_run=True)
    assert {
        "label": "Observed board",
        "before": None,
        "after": "USB identity compatible with selected profile",
    } in plan["preview"]


@pytest.mark.parametrize("prepared", [UNO, NANO, NANO_OLD], indirect=True)
def test_usb_bridge_never_claims_a_board_for_any_profile(prepared: Any) -> None:
    root, _, args, _ = prepared
    plan = upload.arduino_upload(root, **args, dry_run=True)
    assert {
        "label": "Observed board",
        "before": None,
        "after": "Unknown MCU behind USB bridge",
    } in plan["preview"]
    assert "compatible with selected profile" not in str(plan["preview"])


@pytest.mark.parametrize("other", [NANO, NANO_OLD])
def test_build_for_one_profile_never_uploads_as_another(prepared: Any, other: str) -> None:
    root, _, args, calls = prepared
    with pytest.raises(upload.ArduinoError, match="stale_state"):
        upload.arduino_upload(root, **{**args, "fqbn": other}, dry_run=True)
    assert calls == []


def test_manifest_naming_another_profile_refuses(prepared: Any) -> None:
    root, runtime, args, _ = prepared
    path = runtime.root / "builds" / args["build_id"] / "manifest.json"
    path.write_bytes(path.read_bytes().replace(UNO.encode(), NANO.encode()))
    with pytest.raises(upload.ArduinoError, match="integrity_mismatch"):
        upload.arduino_upload(root, **args, dry_run=True)


def test_execution_without_a_token_refuses_before_device_inspection(
    prepared: Any, monkeypatch: pytest.MonkeyPatch, executions: list[Any]
) -> None:
    root, _, args, calls = prepared
    monkeypatch.setattr(upload, "resolve_device", lambda ref: pytest.fail("device inspected"))
    monkeypatch.setattr(upload, "verify_cli", lambda path: pytest.fail("plan computed"))
    with pytest.raises(upload.ArduinoError, match="ownership_token_required"):
        upload.arduino_upload(root, **args)
    assert calls == [] and executions == []


def test_registered_token_executes_once_with_the_recomputed_inode(
    prepared: Any, executions: list[Any]
) -> None:
    root, _, args, _ = prepared
    plan = upload.arduino_upload(root, **args, dry_run=True, ownership_token=TOKEN)
    assert plan["dry_run"] and executions == []
    result = upload.arduino_upload(root, **args, ownership_token=TOKEN)
    assert result["device_state"] == "flashed" and TOKEN not in str(result)
    ((parsed, device, inode),) = executions
    assert inode == upload._device_stat(device) and device.device_ref == args["device_ref"]
    assert parsed.build_id == args["build_id"] and parsed.fqbn == args["fqbn"]
    with pytest.raises(upload.ArduinoError, match="ownership_token_invalid"):
        upload.arduino_upload(root, **args, ownership_token=TOKEN)
    assert len(executions) == 1


def test_execution_takes_the_operation_lock_and_a_busy_refusal_spends_the_token(
    prepared: Any, executions: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, runtime, args, _ = prepared
    lock = overlay_module("arduino_install").operation_lock
    with lock(runtime.root.parent):
        # A dry run takes no lock: the lock file is a write.
        upload.arduino_upload(root, **args, dry_run=True, ownership_token=TOKEN)
        with pytest.raises(upload.ArduinoError, match="operation_busy"):
            upload.arduino_upload(root, **args, ownership_token=TOKEN)
    assert executions == []
    with pytest.raises(upload.ArduinoError, match="ownership_token_invalid"):
        upload.arduino_upload(root, **args, ownership_token=TOKEN)
    assert executions == []

    def execute(*arguments: Any) -> Any:
        # Held for the whole execution, not only the revalidation.
        with pytest.raises(upload.ArduinoError, match="operation_busy"):
            with lock(runtime.root.parent):
                pass
        executions.append(arguments)

    monkeypatch.setattr(upload, "_execute", execute)
    upload.arduino_upload(root, **args, dry_run=True, ownership_token=TOKEN)
    upload.arduino_upload(root, **args, ownership_token=TOKEN)
    assert len(executions) == 1
    with lock(runtime.root.parent):  # released afterwards
        pass


def test_unknown_token_never_executes(prepared: Any, executions: list[Any]) -> None:
    root, _, args, _ = prepared
    upload.arduino_upload(root, **args, dry_run=True, ownership_token=TOKEN)
    with pytest.raises(upload.ArduinoError, match="ownership_token_invalid"):
        upload.arduino_upload(root, **args, ownership_token="f" * 32)
    assert executions == []


def _later(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    now = time.monotonic
    monkeypatch.setattr(upload, "time", SimpleNamespace(monotonic=lambda: now() + seconds))


def test_expired_token_never_executes(
    prepared: Any, executions: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, args, _ = prepared
    upload.arduino_upload(root, **args, dry_run=True, ownership_token=TOKEN)
    _later(monkeypatch, 61)
    with pytest.raises(upload.ArduinoError, match="ownership_token_invalid"):
        upload.arduino_upload(root, **args, ownership_token=TOKEN)
    assert executions == [] and upload._OWNERSHIP == {}


@pytest.mark.parametrize("change", ["build", "device", "sketch", "inode"])
def test_token_runs_only_the_plan_it_was_registered_with(
    prepared: Any, executions: list[Any], monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    root, _, args, _ = prepared
    upload.arduino_upload(root, **args, dry_run=True, ownership_token=TOKEN)
    changed = dict(args)
    source = (root / "Sensor/Sensor.ino").read_text()
    with monkeypatch.context() as patch:
        if change == "build":
            changed["build_id"] = str(uuid.uuid4())
        elif change == "device":
            other = upload.UsbTarget("usb:port-1-3", "/dev/null", "1-3", None, 0x1A86, 0x7523)
            patch.setattr(upload, "enumerate_usb", lambda: [other])
            changed["device_ref"] = other.device_ref
        elif change == "sketch":
            (root / "Sensor/Sensor.ino").write_text(source + "// edited after the card\n")
        else:
            patch.setattr(upload, "_device_stat", lambda device: (100, 200, 300))
        with pytest.raises(upload.ArduinoError, match="stale_state"):
            upload.arduino_upload(root, **changed, ownership_token=TOKEN)
    # Consumed on every outcome: the registered plan itself no longer runs with it.
    (root / "Sensor/Sensor.ino").write_text(source)
    assert upload.arduino_upload(root, **args, dry_run=True)["ok"]
    with pytest.raises(upload.ArduinoError, match="ownership_token_invalid"):
        upload.arduino_upload(root, **args, ownership_token=TOKEN)
    assert executions == []


def _boards(monkeypatch: pytest.MonkeyPatch, count: int) -> list[dict[str, Any]]:
    """`count` enumerated boards, the fixture's own first; every node is /dev/null."""
    boards = [
        upload.UsbTarget(f"usb:port-1-{index}", "/dev/null", f"1-{index}", None, 0x1A86, 0x7523)
        for index in range(2, 2 + count)
    ]
    monkeypatch.setattr(upload, "enumerate_usb", lambda: boards)
    return [{"device_ref": board.device_ref} for board in boards]


def test_live_token_is_never_registered_twice(prepared: Any, executions: list[Any]) -> None:
    root, _, args, _ = prepared
    upload.arduino_upload(root, **args, dry_run=True, ownership_token=TOKEN)
    with pytest.raises(upload.ArduinoError, match="ownership_token_reused"):
        upload.arduino_upload(root, **args, dry_run=True, ownership_token=TOKEN)
    # The refusal changes nothing: the first registration still runs.
    assert upload.arduino_upload(root, **args, ownership_token=TOKEN)["device_state"] == "flashed"


def test_second_registration_for_a_device_evicts_its_first(
    prepared: Any, executions: list[Any]
) -> None:
    root, _, args, _ = prepared
    first, second = "1" * 32, "2" * 32
    upload.arduino_upload(root, **args, dry_run=True, ownership_token=first)
    upload.arduino_upload(root, **args, dry_run=True, ownership_token=second)
    assert list(upload._OWNERSHIP) == [second]
    with pytest.raises(upload.ArduinoError, match="ownership_token_invalid"):
        upload.arduino_upload(root, **args, ownership_token=first)
    assert executions == []
    upload.arduino_upload(root, **args, ownership_token=second)
    assert len(executions) == 1


def test_eight_devices_fill_the_table_and_a_ninth_is_refused(
    prepared: Any, executions: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, args, _ = prepared
    boards = _boards(monkeypatch, 9)
    tokens = [f"{index:032x}" for index in range(11)]
    for board, token in zip(boards[:8], tokens[:8], strict=True):
        upload.arduino_upload(root, **{**args, **board}, dry_run=True, ownership_token=token)
    ninth = {**args, **boards[8]}
    with pytest.raises(upload.ArduinoError, match="resource_limit"):
        upload.arduino_upload(root, **ninth, dry_run=True, ownership_token=tokens[8])
    with pytest.raises(upload.ArduinoError, match="ownership_token_invalid"):
        upload.arduino_upload(root, **ninth, ownership_token=tokens[8])
    assert list(upload._OWNERSHIP) == tokens[:8]
    # A device already in the full table re-registers, any number of times.
    for token in tokens[9:]:
        upload.arduino_upload(root, **args, dry_run=True, ownership_token=token)
    assert list(upload._OWNERSHIP) == [*tokens[1:8], tokens[10]]
    upload.arduino_upload(root, **args, ownership_token=tokens[10])
    assert len(executions) == 1
    # The spent token freed its device's place.
    upload.arduino_upload(root, **ninth, dry_run=True, ownership_token=tokens[8])


def test_expired_registrations_free_their_places(
    prepared: Any, executions: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, args, _ = prepared
    boards = _boards(monkeypatch, 9)
    for index, board in enumerate(boards[:8]):
        upload.arduino_upload(
            root, **{**args, **board}, dry_run=True, ownership_token=f"{index:032x}"
        )
    _later(monkeypatch, 61)
    upload.arduino_upload(root, **{**args, **boards[8]}, dry_run=True, ownership_token=TOKEN)
    assert list(upload._OWNERSHIP) == [TOKEN] and executions == []


def test_refused_plan_registers_no_token(prepared: Any) -> None:
    root, _, args, _ = prepared
    with pytest.raises(upload.ArduinoError, match="stale_state"):
        upload.arduino_upload(
            root, **{**args, "build_id": str(uuid.uuid4())}, dry_run=True, ownership_token=TOKEN
        )
    assert upload._OWNERSHIP == {}


def test_preview_ignores_a_held_port_and_the_launch_still_refuses_it(
    prepared: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, args, calls = prepared

    def busy(device: Any) -> Any:
        raise upload.ArduinoError("device_busy")

    monkeypatch.setattr(upload, "_refuse_busy", busy)
    assert upload.arduino_upload(root, **args, dry_run=True)["ok"]
    with pytest.raises(upload.ArduinoError, match="device_busy"):
        internal_execute(prepared)
    assert calls == []


def _rows(plan: dict[str, Any]) -> dict[str, Any]:
    return {row["label"]: row["after"] for row in plan["preview"]}


def test_preview_is_write_free_and_names_size_and_serial_ownership(prepared: Any) -> None:
    root, runtime, args, calls = prepared
    before = sorted(str(p) for p in root.rglob("*"))
    plan = upload.arduino_upload(root, **args, dry_run=True)
    assert sorted(str(p) for p in root.rglob("*")) == before
    assert calls == []
    rows, text = _rows(plan), str(plan["preview"])
    # The bytes written to the chip, never the size of the HEX text that carries them.
    assert rows["Application size"] == "4 bytes" and len(HEX) == 32
    assert rows["Serial ownership"] == (
        "Solus holds this port for the upload; execution needs its single-use token"
    )
    assert rows["Commit"] == "not read (unsupported_repository)"
    assert "Prior firmware" not in rows and "Upload availability" not in rows
    assert "Unknown; no backup" not in text and "exclusive serial ownership" not in text
    assert "not a unique board identity" in text
    assert len(plan["preview"]) < 40
    assert not list((runtime.root / "builds").glob(".upload-*"))


def test_token_is_in_no_row_and_no_fingerprint_input(
    prepared: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, args, _ = prepared
    inputs: list[Any] = []
    fingerprint = upload._fingerprint

    def recorded(value: Any) -> Any:
        inputs.append(value)
        return fingerprint(value)

    monkeypatch.setattr(upload, "_fingerprint", recorded)
    plain = upload.arduino_upload(root, **args, dry_run=True)
    held = upload.arduino_upload(root, **args, dry_run=True, ownership_token=TOKEN)
    assert held == plain and TOKEN not in str(held)
    assert inputs and TOKEN not in str(inputs)
    with pytest.raises(upload.ArduinoError, match="ownership_token_invalid"):
        upload.arduino_upload(root, **args, ownership_token="f" * 32)
    with pytest.raises(upload.ArduinoError) as refusal:
        upload.arduino_upload(root, **args, dry_run=True, ownership_token=TOKEN)
    assert TOKEN not in str(refusal.value) and TOKEN not in str(inputs)


def _git(root: Path, *arguments: str) -> str:
    return subprocess.check_output(["/usr/bin/git", "-C", str(root), *arguments], text=True).strip()


def test_commit_row_names_head_and_whether_the_sketch_matches_it(prepared: Any) -> None:
    root, _, args, _ = prepared
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.name", "Fixture Author")
    _git(root, "config", "user.email", "fixture@example.invalid")
    (root / ".gitignore").write_text(".venv/\n")
    _git(root, "add", ".gitignore", "Sensor")
    _git(root, "commit", "-m", "Sensor")
    head = _git(root, "rev-parse", "HEAD")
    state = {p: p.read_bytes() for p in (root / ".git").rglob("*") if p.is_file()}
    started = time.monotonic()
    clean = upload.arduino_upload(root, **args, dry_run=True)
    elapsed = time.monotonic() - started
    assert _rows(clean)["Commit"] == head[:12] + " (clean)"
    assert state == {p: p.read_bytes() for p in (root / ".git").rglob("*") if p.is_file()}
    # The decide-time preview bound is 10 s (confirmations.py); a small sketch is far inside it.
    assert elapsed < 3, elapsed

    # The commit is part of the plan: the same sketch bytes at another HEAD are another plan.
    _git(root, "commit", "--allow-empty", "-m", "Unrelated")
    moved = upload.arduino_upload(root, **args, dry_run=True)
    assert _rows(moved)["Commit"] == _git(root, "rev-parse", "HEAD")[:12] + " (clean)"
    assert moved["fingerprint"] != clean["fingerprint"]

    # An edited sketch is another build, so its row is read directly: tracked, then untracked.
    head = _git(root, "rev-parse", "HEAD")
    dirty = (head[:12] + " + uncommitted changes in Sensor", head)
    (root / "Sensor/Sensor.ino").write_text(EDITED)
    assert _commit_row(root) == dirty
    _git(root, "checkout", "--", "Sensor")
    assert _commit_row(root) == (head[:12] + " (clean)", head)
    (root / "Sensor/notes.h").write_text("// untracked\n")
    assert _commit_row(root) == dirty


EDITED = "void setup() {}\nvoid loop() { delay(1); }\n"


def _commit_row(root: Path) -> tuple[str, str | None]:
    """The Commit row for the sketch as it is on disk: the snapshot a flash would take."""
    snapshot = upload.compiler.read_sketch(root, "Sensor")
    return upload._commit_state(root, "Sensor", snapshot)  # type: ignore[no-any-return]


def _committed_sketch(root: Path, object_format: str = "sha1") -> str:
    (root / "Sensor").mkdir()
    (root / "Sensor/Sensor.ino").write_text("void setup() {}\nvoid loop() {}\n")
    _git(root, "init", "-b", "main", f"--object-format={object_format}")
    _git(root, "config", "user.name", "Fixture Author")
    _git(root, "config", "user.email", "fixture@example.invalid")
    _git(root, "add", "Sensor")
    _git(root, "commit", "-m", "Sensor")
    return _git(root, "rev-parse", "HEAD")


def _cache_edited_stat(root: Path, path: str) -> None:
    """Rewrite the index entry's cached stat data to the edited file's, as a sandboxed
    command can on Linux: Git then never reads the file's content again."""
    info = os.stat(root / path)
    index = root / ".git/index"
    data = bytearray(index.read_bytes())
    assert data[:4] == b"DIRC" and struct.unpack(">I", data[4:8])[0] == 2
    position = 12
    for _ in range(struct.unpack(">I", data[8:12])[0]):
        length = struct.unpack(">H", data[position + 60 : position + 62])[0] & 0xFFF
        if bytes(data[position + 62 : position + 62 + length]) == path.encode():
            struct.pack_into(
                ">IIIIII",
                data,
                position,
                int(info.st_ctime),
                info.st_ctime_ns % 10**9,
                int(info.st_mtime),
                info.st_mtime_ns % 10**9,
                info.st_dev & 0xFFFFFFFF,
                info.st_ino & 0xFFFFFFFF,
            )
            struct.pack_into(">I", data, position + 36, info.st_size)
        position += (62 + length + 8) // 8 * 8
    body = bytes(data[:-20])
    index.write_bytes(body + hashlib.sha1(body, usedforsecurity=False).digest())
    later = time.time() + 60  # an index newer than the file: the entry is not racily clean
    os.utime(index, (later, later))


@pytest.mark.parametrize("hidden", ["--skip-worktree", "--assume-unchanged", "cached stat data"])
def test_commit_row_is_decided_by_content_whatever_the_index_says(
    tmp_path: Path, hidden: str
) -> None:
    """Each of these makes `git status` say the edited sketch is clean."""
    head = _committed_sketch(tmp_path)
    assert _commit_row(tmp_path) == (head[:12] + " (clean)", head)
    if hidden.startswith("--"):
        _git(tmp_path, "update-index", hidden, "Sensor/Sensor.ino")
    (tmp_path / "Sensor/Sensor.ino").write_text(EDITED)
    if not hidden.startswith("--"):
        _cache_edited_stat(tmp_path, "Sensor/Sensor.ino")
    assert _git(tmp_path, "status", "--porcelain") == ""
    assert _commit_row(tmp_path) == (head[:12] + " + uncommitted changes in Sensor", head)


def test_commit_row_compares_sha256_blob_ids_in_a_sha256_repository(tmp_path: Path) -> None:
    head = _committed_sketch(tmp_path, "sha256")
    assert len(head) == 64 and _commit_row(tmp_path) == (head[:12] + " (clean)", head)
    (tmp_path / "Sensor/Sensor.ino").write_text(EDITED)
    assert _commit_row(tmp_path) == (head[:12] + " + uncommitted changes in Sensor", head)


def test_commit_row_says_not_read_when_the_listing_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _committed_sketch(tmp_path)
    real = upload.Repository.run

    def refusing(self: object, args: list[str], **kwargs: object) -> object:
        if args[0] == "cat-file":
            raise upload.GitOperationError("output_too_large")
        return real(self, args, **kwargs)

    monkeypatch.setattr(upload.Repository, "run", refusing)
    assert _commit_row(tmp_path) == ("not read (output_too_large)", None)


def test_commit_row_reports_an_unreadable_repository_without_guessing(prepared: Any) -> None:
    assert _commit_row(prepared[0]) == ("not read (unsupported_repository)", None)


def test_commit_row_reports_a_config_that_is_not_utf8_as_unreadable(prepared: Any) -> None:
    root = prepared[0]
    _git(root, "init", "-q")
    with (root / ".git/config").open("ab") as config:
        config.write(b'[branch "caf\xe9"]\n\tremote = origin\n')
    assert _commit_row(root) == ("not read (unsupported_repository)", None)


@pytest.mark.parametrize("change", ["source", "artifact", "manifest", "symlink", "foreign"])
def test_stale_or_foreign_artifact_never_launches(prepared: Any, change: str) -> None:
    root, runtime, args, calls = prepared
    build = runtime.root / "builds" / args["build_id"]
    if change == "source":
        (root / "Sensor/Sensor.ino").write_text("changed")
    elif change == "foreign":
        args["build_id"] = str(uuid.uuid4())
    elif change == "symlink":
        (build / "Sensor.ino.hex").unlink()
        (build / "Sensor.ino.hex").symlink_to(root / "Sensor/Sensor.ino")
    else:
        (build / ("manifest.json" if change == "manifest" else "Sensor.ino.hex")).write_text(
            "changed"
        )
    with pytest.raises(upload.ArduinoError):
        upload.arduino_upload(root, **args, dry_run=True)
    assert calls == []


def internal_execute(prepared: Any) -> Any:
    """Exercise the staging helper directly, past the public tool's token gate."""
    root, runtime, args, _ = prepared
    parsed = upload.UploadArgs.model_validate(args)
    snapshot = upload.compiler.read_sketch(root, args["sketch"])
    deadline = time.monotonic() + 5
    manifest = upload._manifest(runtime, snapshot, "a" * 64, parsed, deadline)
    device = upload.resolve_device(args["device_ref"])
    return upload._execute(
        root, runtime, parsed, device, upload._device_stat(device), snapshot, manifest, deadline
    )


def test_internal_started_timeout_is_unknown_and_not_retried(
    prepared: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, runtime, args, calls = prepared

    def timeout(*arguments: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(arguments)
        return {"ok": False, "started": True, "timed_out": True, "stderr_tail": "timeout"}

    monkeypatch.setattr(upload, "run_bounded", timeout)
    result = internal_execute(prepared)
    assert result["device_state"] == "unknown" and result["stderr_tail"] == "timeout"
    assert len(calls) == 1
    assert not list((runtime.root / "builds").glob(".upload-*"))


def test_internal_source_changes_while_preparing_job_never_launches(
    prepared: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, args, calls = prepared
    original = upload.compiler._prepare_job

    def mutate(*arguments: Any) -> Any:
        original(*arguments)
        (root / "Sensor/Sensor.ino").write_text("changed during job setup")

    monkeypatch.setattr(upload.compiler, "_prepare_job", mutate)
    with pytest.raises(upload.ArduinoError, match="stale_state"):
        internal_execute(prepared)
    assert calls == []


def test_internal_port_inode_replaced_after_preview_never_launches(
    prepared: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, args, calls = prepared
    original = upload.compiler._prepare_job

    def mutate(*arguments: Any) -> Any:
        original(*arguments)
        monkeypatch.setattr(upload, "_device_stat", lambda device: (100, 200, 300))

    monkeypatch.setattr(upload.compiler, "_prepare_job", mutate)
    with pytest.raises(upload.ArduinoError, match="stale_state"):
        internal_execute(prepared)
    assert calls == []


def test_complete_upload_command_is_offline_verified_and_only_one_device(tmp_path: Path) -> None:
    runtime = upload.ArduinoRuntime()
    argv = upload._command(runtime, tmp_path, "Sensor.ino.hex", fqbn=UNO, preview=True)
    at = argv.index("--fqbn") + 1
    assert argv.count("--fqbn") == 1 and argv[at] == UNO
    for fqbn in (NANO, NANO_OLD):
        other = upload._command(runtime, tmp_path, "Sensor.ino.hex", fqbn=fqbn, preview=True)
        assert other[at] == fqbn and other[:at] + other[at + 1 :] == argv[:at] + argv[at + 1 :]
    assert "--unshare-all" in argv and "--share-net" not in argv
    assert argv.count("--dev-bind") == 1
    assert argv[argv.index("--dev-bind") + 1 : argv.index("--dev-bind") + 3] == (
        "/proc/self/fd/<held-device-fd>",
        "/dev/solus-upload",
    )
    assert "--verify" in argv and "--input-file" in argv
    assert "--protocol" in argv and "--fqbn" in argv
    assert "board" not in argv and "--upload" not in argv
    assert "--ro-bind-fd" in argv


def test_device_descriptor_is_not_granted_to_compile(tmp_path: Path) -> None:
    process = overlay_module("arduino_process")
    descriptor = os.open("/dev/null", os.O_PATH | os.O_NOFOLLOW)
    try:
        with pytest.raises(upload.ArduinoError, match="invalid_arguments"):
            process.sandbox_argv(
                tmp_path / "cli", tmp_path, ("owned",), device_fd=descriptor, preview=True
            )
        argv = [
            str(process.BWRAP),
            "--dev-bind",
            f"/proc/self/fd/{descriptor}",
            "/dev/solus-upload",
        ]
        assert process._sandbox_descriptors(argv) == ((descriptor,), [])
        with pytest.raises(upload.ArduinoError):
            process._sandbox_descriptors(
                [str(process.BWRAP), "--dev-bind", "/dev/null", "/dev/solus-upload"]
            )
    finally:
        os.close(descriptor)


def test_bounded_output_uses_existing_progress_without_invented_percent(tmp_path: Path) -> None:
    process = overlay_module("arduino_process")
    progress = overlay_module("progress")
    events = []
    token = progress.OUTPUT_CALLBACK.set(lambda stream, text: events.append((stream, text)))
    try:
        result = process.run_bounded(
            [sys.executable, "-c", "print('verification output')"],
            cwd=tmp_path,
            env=process.closed_environment(tmp_path),
            deadline=time.monotonic() + 5,
        )
    finally:
        progress.OUTPUT_CALLBACK.reset(token)
    assert result["ok"] and events == [("stdout", "verification output\n")]


@pytest.mark.parametrize(
    "serial,basis,ref",
    [
        (None, "port_position", "usb:port-1-2"),
        ("board-id", "serial", "usb:board-id"),
        ("port-forged", "port_position", "usb:port-1-2"),
    ],
)
def test_sysfs_enumeration_reads_identity_without_opening_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, serial: str | None, basis: str, ref: str
) -> None:
    tty = tmp_path / "tty/ttyUSB0"
    tty.mkdir(parents=True)
    usb = tmp_path / "usb/1-2"
    interface = usb / "1-2:1.0"
    interface.mkdir(parents=True)
    (usb / "idVendor").write_text("1a86\n")
    (usb / "idProduct").write_text("7523\n")
    if serial is not None:
        (usb / "serial").write_text(serial)
    (tty / "device").symlink_to(interface)
    (tmp_path / "tty/ttyS0").mkdir()
    (tmp_path / "tty/ttyACM1").mkdir()
    monkeypatch.setattr(upload, "_SYS_TTY", tmp_path / "tty")
    found = upload.enumerate_usb()
    assert len(found) == 1 and found[0].device_ref == ref
    assert found[0].identity_basis == basis and found[0].path == "/dev/ttyUSB0"
    (usb / "serial").write_text("x" * 1000)
    assert upload.enumerate_usb() == []


def test_busy_process_is_refused_without_opening_device(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handles = tmp_path / "123/fd"
    handles.mkdir(parents=True)
    (handles / "7").symlink_to("/dev/ttyUSB0")
    monkeypatch.setattr(upload, "_PROC", tmp_path)
    device = upload.UsbTarget("usb:id", "/dev/ttyUSB0", "1-2", "id", 0x1A86, 0x7523)
    with pytest.raises(upload.ArduinoError, match="device_busy"):
        upload._refuse_busy(device)
