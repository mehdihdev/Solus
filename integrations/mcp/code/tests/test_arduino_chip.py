"""A chip read restarts one board, writes nothing to it, and names the build it runs.

Fakes stand in for the toolchain, the compiler and avrdude; the device node is /dev/null
and is never opened for I/O. Git is the real pinned binary on a disposable repository."""

import datetime
import hashlib
import json
import os
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from code_paths import overlay_module  # isort: skip

chip = overlay_module("arduino_chip")
upload = overlay_module("arduino_upload")
compiler = overlay_module("arduino_compile")
process = overlay_module("arduino_process")
progress = overlay_module("progress")

UNO = "arduino:avr:uno"
NANO = "arduino:avr:nano:cpu=atmega328"
NANO_OLD = "arduino:avr:nano:cpu=atmega328old"
SOURCE = "void setup() {}\nvoid loop() {}\n"
EDITED = "void setup() {}\nvoid loop() { delay(1); }\n"
ARGS = {"sketch": "Sensor", "fqbn": NANO, "device_ref": "usb:port-1-2"}
END = b":00000001FF\n"
HEX32 = "f" * 32  # the shape of the upload's field, which a chip read does not take


def chip_record(kind: int, address: int, data: bytes) -> bytes:
    body = bytes([len(data)]) + address.to_bytes(2, "big") + bytes([kind]) + data
    return b":" + (body + bytes([-sum(body) % 256])).hex().upper().encode() + b"\n"


def chip_hex(data: bytes, start: int = 0) -> bytes:
    """Intel HEX text for `data` at `start`, without the end record."""
    return b"".join(
        chip_record(0, start + at, data[at : at + 16]) for at in range(0, len(data), 16)
    )


def source_image(source: str) -> bytes:
    """The application image the fake compiler builds from one primary sketch file."""
    return hashlib.sha256(source.encode()).digest() * 8


def chip_git(root: Path, *arguments: str) -> str:
    return subprocess.check_output(["/usr/bin/git", "-C", str(root), *arguments], text=True).strip()


def chip_repo(root: Path) -> str:
    """Commit the workspace sketch; the runtime under .venv stays untracked."""
    chip_git(root, "init", "-b", "main")
    chip_git(root, "config", "user.name", "Fixture Author")
    chip_git(root, "config", "user.email", "fixture@example.invalid")
    (root / ".gitignore").write_text(".venv/\n")
    return commit_all(root, "Sensor")


def commit_all(root: Path, message: str) -> str:
    chip_git(root, "add", "-A")
    chip_git(root, "commit", "--allow-empty", "-m", message)
    return chip_git(root, "rev-parse", "HEAD")


def chip_rows(plan: dict[str, Any]) -> dict[str, Any]:
    return {row["label"]: row["after"] for row in plan["preview"]}


def _run_result(ok: bool, **extra: Any) -> dict[str, Any]:
    return {
        "ok": ok,
        "started": True,
        "exit_code": 0 if ok else 1,
        "reason": None if ok else "command_failed",
        "stdout_tail": "",
        "stderr_tail": "",
        "stdout_truncated": False,
        "stderr_truncated": False,
        "timed_out": False,
        **extra,
    }


@dataclass
class FakeBoard:
    flash: bytes = b""
    answers: tuple[int, ...] = (115200, 57600)
    runs: list[int] = field(default_factory=list)
    compiled: list[str] = field(default_factory=list)
    failing: set[str] = field(default_factory=set)  # sources whose build fails
    streamed: list[bool] = field(default_factory=list)


Bench = tuple[Path, Any, FakeBoard]


@pytest.fixture
def chip_bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Bench:
    toolchain = overlay_module("arduino_toolchain")
    monkeypatch.setattr(toolchain, "_application_root", lambda: tmp_path)
    runtime = toolchain.ArduinoRuntime()
    (runtime.root / "data/packages").mkdir(parents=True)
    (runtime.root / "builds").mkdir()
    (tmp_path / "Sensor").mkdir()
    (tmp_path / "Sensor/Sensor.ino").write_text(SOURCE)
    for module in (chip, compiler):
        monkeypatch.setattr(module, "verify_cli", lambda path: None)
        monkeypatch.setattr(module, "verify_runtime", lambda *a, **kw: "a" * 64)
    monkeypatch.setattr(chip, "sealed_image", lambda path, digest: 99)
    device = upload.UsbTarget("usb:port-1-2", "/dev/null", "1-2", None, 0x1A86, 0x7523)
    monkeypatch.setattr(upload, "enumerate_usb", lambda: [device])
    monkeypatch.setattr(upload, "_refuse_busy", lambda target: None)
    monkeypatch.setattr(compiler, "_command", lambda *a, **kw: ("owned-compile",))
    board = FakeBoard()

    def compile_run(
        argv: Any, *, cwd: Path, env: Any, deadline: float, expect_json_success: bool = False
    ) -> dict[str, Any]:
        source = (cwd / "source/Sensor/Sensor.ino").read_text()
        board.compiled.append(source)
        report = '{"success":true,"compiler_out":"private"}'
        callback = progress.OUTPUT_CALLBACK.get()
        if callback is not None:  # what the real drain does with compiler output
            callback("stdout", report)
        if source in board.failing:
            return _run_result(False, stderr_tail="error: expected ';'")
        (cwd / "output/Sensor.ino.hex").write_bytes(chip_hex(source_image(source)) + END)
        return _run_result(True, stdout_tail=report)

    def avrdude_run(argv: Any, *, cwd: Path, env: Any, deadline: float) -> Any:
        baud = int(argv[1])
        board.runs.append(baud)
        board.streamed.append(progress.OUTPUT_CALLBACK.get() is not None)
        if baud not in board.answers:
            return _run_result(False, stderr_tail="programmer is not responding")
        (cwd / "output/signature.hex").write_bytes(b"0x1e,0x95,0xf\n")
        (cwd / "output/flash.bin").write_bytes(board.flash)
        return _run_result(True, stderr_tail="avrdude done.  Thank you.")

    monkeypatch.setattr(compiler, "run_bounded", compile_run)
    monkeypatch.setattr(chip, "run_bounded", avrdude_run)
    monkeypatch.setattr(
        chip, "avrdude_argv", lambda runtime, job, fqbn, baud, **kw: ("owned-avrdude", str(baud))
    )
    return tmp_path, runtime, board


def read_now(root: Path, **overrides: Any) -> dict[str, Any]:
    result: dict[str, Any] = chip.arduino_read_chip(root, **{**ARGS, **overrides})
    return result


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        str(path): path.read_bytes() if path.is_file() else None for path in sorted(root.rglob("*"))
    }


@pytest.mark.parametrize(
    "extra",
    [
        {"device_ref": "/dev/ttyUSB0"},
        {"device_ref": "usb:a/b"},
        {"device_ref": "usb:"},
        {"device_ref": "usb:" + "a" * 197},
        {"device_ref": "usb:port\n1"},
        {"dry_run": "true"},
        {"dry_run": 1},
        {"fqbn": "arduino:avr:mega"},
        {"fqbn": "arduino:avr:nano"},
        {"fqbn": "arduino:avr:uno,build.extra_flags=-DX"},
        {"sketch": "../Sensor"},
        {"port": "/dev/ttyUSB0"},
        {"build_id": str(uuid.uuid4())},
        {"ownership_token": HEX32},
        {"baud": 9600},
    ],
)
def test_closed_chip_read_arguments(extra: dict[str, Any]) -> None:
    assert chip.ReadChipArgs.model_validate(ARGS).device_ref == ARGS["device_ref"]
    with pytest.raises(ValidationError):
        chip.ReadChipArgs.model_validate({**ARGS, **extra})


def test_invalid_arguments_refuse_before_anything_is_inspected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chip, "verify_cli", lambda path: pytest.fail("plan computed"))
    for extra in ({"device_ref": "/dev/ttyUSB0"}, {"fqbn": "arduino:avr:mega"}, {"dry_run": 1}):
        with pytest.raises(chip.ArduinoError, match="invalid_arguments"):
            read_now(tmp_path, **extra)


def test_dry_run_is_write_free_and_opens_no_device(
    chip_bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, runtime, board = chip_bench
    head = chip_repo(root)
    monkeypatch.setattr(upload, "_o_path", lambda: pytest.fail("device node opened"))
    monkeypatch.setattr(chip, "run_bounded", lambda *a, **kw: pytest.fail("avrdude ran"))
    monkeypatch.setattr(compiler, "run_bounded", lambda *a, **kw: pytest.fail("compiler ran"))
    before = _tree(root)
    started = time.monotonic()
    plan = read_now(root, dry_run=True)
    # The decide-time preview bound is 10 s; a small sketch's history is far inside it.
    assert time.monotonic() - started < 3
    assert _tree(root) == before
    rows = chip_rows(plan)
    assert plan["ok"] and plan["dry_run"] and rows["Plan fingerprint"] == plan["fingerprint"]
    assert list(rows)[:8] == [
        "Workspace",
        "Sketch",
        "Device",
        "Observed port",
        "USB VID:PID",
        "USB identity basis",
        "Selected board profile",
        "Observed board",
    ]
    assert rows["Effect"] == (
        "Restarts the board through its bootloader, reads its chip signature and flash, "
        "writes nothing to it"
    )
    assert rows["Bootloader speeds"] == (
        "115200 baud, then 57600 baud once if the board does not answer"
    )
    assert rows["Compared with"] == f"HEAD {head[:12]}" and "Not comparable" not in rows
    assert rows["Comparison builds"] == (
        "compiled offline in the sandbox when not already built; nothing is sent to the board"
    )
    assert rows["Readback kept in"] == ".venv/arduino/readbacks (local, read-only)"
    assert {"CLI SHA-256", "avrdude SHA-256", "Toolchain SHA-256", "Exact sandbox argv 1"} <= set(
        rows
    )
    assert len(plan["preview"]) < 40
    assert all(len(row["after"]) <= 400 and row["after"].isprintable() for row in plan["preview"])
    assert chip_rows(read_now(root, fqbn=UNO, dry_run=True))["Bootloader speeds"] == "115200 baud"

    # The plan binds the commits and the working copy, not only what the rows show.
    assert read_now(root, dry_run=True)["fingerprint"] == plan["fingerprint"]
    (root / "Sensor/Sensor.ino").write_text(EDITED)
    dirty = read_now(root, dry_run=True)
    assert chip_rows(dirty)["Compared with"] == f"working copy (uncommitted), HEAD {head[:12]}"
    (root / "Sensor/Sensor.ino").write_text(EDITED + "// again\n")
    again = read_now(root, dry_run=True)
    assert chip_rows(again)["Compared with"] == chip_rows(dirty)["Compared with"]
    assert len({plan["fingerprint"], dirty["fingerprint"], again["fingerprint"]}) == 3
    assert board.runs == [] and board.compiled == []


def test_known_uno_usb_identity_refuses_a_nano_chip_read(
    chip_bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, board = chip_bench
    device = upload.UsbTarget("usb:port-1-2", "/dev/null", "1-2", None, 0x2341, 0x0043)
    monkeypatch.setattr(upload, "enumerate_usb", lambda: [device])
    with pytest.raises(chip.ArduinoError, match="profile_unsupported"):
        read_now(root, dry_run=True)
    assert read_now(root, fqbn=UNO, dry_run=True)["ok"] and board.runs == []


@pytest.mark.parametrize("fqbn", [UNO, NANO, NANO_OLD])
def test_avrdude_argv_reads_two_memories_and_can_write_nothing(tmp_path: Path, fqbn: str) -> None:
    runtime = chip.ArduinoRuntime()
    job = tmp_path / "job"
    for baud in compiler.BOARDS[fqbn].bauds:
        argv = chip.avrdude_argv(runtime, job, fqbn, baud, preview=True)
        assert argv[argv.index("--") + 1 :] == (
            "/usr/libexec/solus/avrdude",
            "-C",
            f"{job}/data/packages/arduino/tools/avrdude/8.0.0-arduino1/etc/avrdude.conf",
            "-p",
            "atmega328p",
            "-c",
            "arduino",
            "-P",
            "/dev/solus-upload",
            "-b",
            str(baud),
            "-D",
            "-q",
            "-U",
            f"signature:r:{job}/output/signature.hex:h",
            "-U",
            f"flash:r:{job}/output/flash.bin:r",
        )
        assert not {"-e", "-F", "-t", "-u", "-V", "-x", "-E"} & set(argv)
        operations = [argv[at + 1].split(":") for at, token in enumerate(argv) if token == "-U"]
        assert [(memory, mode) for memory, mode, *_ in operations] == [
            ("signature", "r"),
            ("flash", "r"),
        ]
        # The held node is the only device, and the tool is the sealed image.
        assert argv[argv.index("--dev-bind") + 1 :][:2] == (
            "/proc/self/fd/<held-device-fd>",
            "/dev/solus-upload",
        )
        assert argv[argv.index("<verified-avrdude-fd>") + 1] == process.AVRDUDE_IMAGE
        assert "--unshare-all" in argv
    for refused in ((fqbn, 9600), ("arduino:avr:mega", 115200)):
        with pytest.raises(chip.ArduinoError, match="invalid_arguments"):
            chip.avrdude_argv(runtime, job, *refused, preview=True)


def test_nano_silent_at_its_first_speed_is_tried_once_at_the_other(chip_bench: Bench) -> None:
    root, runtime, board = chip_bench
    board.answers = (57600,)
    result = read_now(root)
    assert board.runs == [115200, 57600] and result["speeds_tried"] == board.runs
    assert result["ok"] and result["answered_fqbn"] == NANO_OLD
    board.answers, board.runs = (115200,), []
    assert read_now(root)["answered_fqbn"] == NANO and board.runs == [115200]
    board.answers, board.runs = (115200,), []
    assert read_now(root, fqbn=NANO_OLD)["answered_fqbn"] == NANO
    assert board.runs == [57600, 115200]

    board.answers, board.runs = (), []
    failed = read_now(root)
    assert board.runs == [115200, 57600]
    assert not failed["ok"] and failed["exit_code"] == 1 and failed["reason"] == "command_failed"
    assert failed["device_state"] == "unchanged" and failed["dry_run"] is False
    assert failed["stderr_tail"] == "programmer is not responding"
    assert failed["compared"] == [] and "readback_id" not in failed and "match" not in failed
    assert [entry["reason"] for entry in failed["not_compared"]] == ["chip_not_read"]
    assert not list((runtime.root / "builds").glob(".chip-*"))


def test_uno_tries_only_its_one_speed(chip_bench: Bench) -> None:
    root, _, board = chip_bench
    board.answers = (57600,)
    assert not read_now(root, fqbn=UNO)["ok"] and board.runs == [115200]
    board.answers, board.runs = (115200,), []
    assert read_now(root, fqbn=UNO)["answered_fqbn"] == UNO and board.runs == [115200]


@pytest.mark.parametrize("outcome", ["partial", "killed"])
def test_only_a_bootloader_that_never_answered_is_tried_again(
    chip_bench: Bench, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    root, _, board = chip_bench

    def run(argv: Any, *, cwd: Path, env: Any, deadline: float) -> Any:
        board.runs.append(int(argv[1]))
        if outcome == "partial":  # it answered, then the read failed
            (cwd / "output/signature.hex").write_bytes(b"0x1e,0x95,0xf\n")
            return _run_result(False)
        return _run_result(False, exit_code=None, reason="deadline_exceeded", timed_out=True)

    monkeypatch.setattr(chip, "run_bounded", run)
    assert not read_now(root)["ok"] and board.runs == [115200]


@pytest.mark.parametrize("files", [{}, {"signature.hex": b"0x1e,0x95\n"}, {"flash.bin": b"x"}])
def test_exit_zero_without_both_readable_outputs_is_not_a_read(
    chip_bench: Bench, monkeypatch: pytest.MonkeyPatch, files: dict[str, bytes]
) -> None:
    root, runtime, _ = chip_bench

    def run(argv: Any, *, cwd: Path, env: Any, deadline: float) -> Any:
        for name, body in files.items():
            (cwd / "output" / name).write_bytes(body)
        return _run_result(True)

    monkeypatch.setattr(chip, "run_bounded", run)
    result = read_now(root)
    assert not result["ok"] and result["reason"] == "read_unverified"
    assert not (runtime.root / "readbacks").exists()


def test_flash_larger_than_the_chip_is_not_a_read(chip_bench: Bench) -> None:
    root, runtime, board = chip_bench
    board.flash = b"\x00" * (32 * 1024 + 1)
    result = read_now(root)
    assert not result["ok"] and result["reason"] == "read_unverified"
    assert not (runtime.root / "readbacks").exists()


def test_busy_port_refuses_before_avrdude_runs(
    chip_bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, runtime, board = chip_bench

    def busy(device: Any) -> Any:
        raise chip.ArduinoError("device_busy")

    monkeypatch.setattr(upload, "_refuse_busy", busy)
    # The session Solus pauses holds the port while the card is shown.
    assert read_now(root, dry_run=True)["ok"]
    with pytest.raises(chip.ArduinoError, match="device_busy"):
        read_now(root)
    assert board.runs == [] and not (runtime.root / "readbacks").exists()
    assert not list((runtime.root / "builds").glob(".chip-*"))


def test_port_taken_between_the_two_speeds_refuses_the_second_launch(
    chip_bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, runtime, board = chip_bench
    board.answers = (57600,)

    def busy(device: Any) -> Any:  # another process opens the port during the silent first attempt
        if board.runs:
            raise chip.ArduinoError("device_busy")

    monkeypatch.setattr(upload, "_refuse_busy", busy)
    with pytest.raises(chip.ArduinoError, match="device_busy"):
        read_now(root)
    assert board.runs == [115200] and not (runtime.root / "readbacks").exists()
    assert not list((runtime.root / "builds").glob(".chip-*"))


@pytest.mark.parametrize("change", ["node", "board"])
def test_board_swapped_between_the_two_speeds_refuses_the_second_launch(
    chip_bench: Bench, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    root, runtime, board = chip_bench
    board.answers = (57600,)
    real = upload._device_stat
    other = upload.UsbTarget("usb:port-1-2", "/dev/null", "1-2", None, 0x2341, 0x0043)
    if change == "node":  # the same name is a different node after the first attempt
        monkeypatch.setattr(
            upload, "_device_stat", lambda d: (100, 200, 300) if board.runs else real(d)
        )
    else:  # a different board enumerated at the same port
        first = upload.enumerate_usb()
        monkeypatch.setattr(upload, "enumerate_usb", lambda: [other] if board.runs else first)
    with pytest.raises(chip.ArduinoError, match="stale_state"):
        read_now(root)
    assert board.runs == [115200] and not (runtime.root / "readbacks").exists()
    assert not list((runtime.root / "builds").glob(".chip-*"))


def test_node_replaced_after_planning_is_stale(
    chip_bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, runtime, board = chip_bench
    real, calls = upload._device_stat, []

    def replaced(device: Any) -> Any:
        calls.append(device)
        return real(device) if len(calls) == 1 else (100, 200, 300)

    monkeypatch.setattr(upload, "_device_stat", replaced)
    with pytest.raises(chip.ArduinoError, match="stale_state"):
        read_now(root)
    assert board.runs == [] and not list((runtime.root / "builds").glob(".chip-*"))


def test_device_gone_after_planning_is_stale(
    chip_bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, board = chip_bench
    other = upload.UsbTarget("usb:port-1-2", "/dev/null", "1-9", None, 0x1A86, 0x7523)
    compile_run = compiler.run_bounded

    def replug(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(upload, "enumerate_usb", lambda: [other])
        return compile_run(*args, **kwargs)

    monkeypatch.setattr(compiler, "run_bounded", replug)
    with pytest.raises(chip.ArduinoError, match="stale_state"):
        read_now(root)
    assert board.runs == []


def test_chip_read_takes_the_operation_lock(chip_bench: Bench) -> None:
    root, runtime, board = chip_bench
    lock = overlay_module("arduino_install").operation_lock
    with lock(runtime.root.parent):
        assert read_now(root, dry_run=True)["ok"]  # a dry run takes no lock
        with pytest.raises(chip.ArduinoError, match="operation_busy"):
            read_now(root)
    assert board.runs == [] and board.compiled == []


def test_cancelled_read_never_reaches_the_device(
    chip_bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, board = chip_bench
    cancelled = threading.Event()
    compile_run = compiler.run_bounded

    def cancel(*args: Any, **kwargs: Any) -> Any:
        cancelled.set()
        return compile_run(*args, **kwargs)

    monkeypatch.setattr(compiler, "run_bounded", cancel)
    token = process.CANCEL_EVENT.set(cancelled)
    try:
        with pytest.raises(chip.ArduinoError, match="resource_limit"):
            read_now(root)
    finally:
        process.CANCEL_EVENT.reset(token)
    assert board.runs == []


def test_head_match_names_the_commit(chip_bench: Bench) -> None:
    root, runtime, board = chip_bench
    head = chip_repo(root)
    # The application, stale bytes of an older larger sketch, then the bootloader.
    board.flash = source_image(SOURCE) + b"\x12" * 40 + b"\xff" * 100 + b"BOOT"
    result = read_now(root)
    match = result["match"]
    assert match == {"label": f"HEAD {head[:12]}", "commit": head, "build_id": match["build_id"]}
    assert (runtime.root / "builds" / match["build_id"] / "manifest.json").is_file()
    assert result["compared"] == [match] and result["not_compared"] == []
    assert result["ok"] and result["dry_run"] is False and result["device_state"] == "unchanged"
    assert result["signature"] == "1e950f" and result["mcu"] == "atmega328p"
    assert result["size_bytes"] == len(board.flash) and result["exit_code"] == 0
    digest = hashlib.sha256(board.flash).hexdigest()
    assert result["flash_sha256"].replace(":", "") == digest and ":" in result["flash_sha256"]
    assert board.compiled == [SOURCE] and board.runs == [115200]
    # The build is published: a second read compiles nothing.
    assert read_now(root)["match"] == match and board.compiled == [SOURCE]
    # A read that trims the erased tail still matches.
    board.flash = source_image(SOURCE)
    assert read_now(root)["match"] == match


def test_dirty_working_copy_that_matches_is_named_working_copy(chip_bench: Bench) -> None:
    root, _, board = chip_bench
    head = chip_repo(root)
    (root / "Sensor/Sensor.ino").write_text(EDITED)
    board.flash = source_image(EDITED)
    result = read_now(root)
    assert result["match"]["label"] == "working copy (uncommitted)"
    assert result["match"]["commit"] is None
    assert [(entry["label"], entry["commit"]) for entry in result["compared"]] == [
        ("working copy (uncommitted)", None),
        (f"HEAD {head[:12]}", head),
    ]
    board.flash = source_image(SOURCE)
    assert read_now(root)["match"]["commit"] == head


def test_earlier_commit_matches_and_an_unknown_build_is_never_guessed(chip_bench: Bench) -> None:
    root, _, board = chip_bench
    first = chip_repo(root)
    (root / "Sensor/Sensor.ino").write_text(EDITED)
    edit = commit_all(root, "Edit")
    head = commit_all(root, "Unrelated")  # HEAD itself did not touch the sketch
    board.flash = source_image(SOURCE)
    result = read_now(root)
    assert result["match"]["label"] == first[:12] and result["match"]["commit"] == first
    # The commit that last touched the sketch is HEAD's content: listed once, as HEAD.
    assert [entry["commit"] for entry in result["compared"]] == [head, first] and edit != head
    board.flash = b"\x0c\x94" * 500
    unknown = read_now(root)
    assert unknown["ok"] and unknown["match"] is None and len(unknown["compared"]) == 2
    assert unknown["readback_id"]


def test_at_most_head_and_five_earlier_commits_are_compared(chip_bench: Bench) -> None:
    root, _, _ = chip_bench
    commits = [chip_repo(root)]
    for index in range(8):
        (root / "Sensor/Sensor.ino").write_text(SOURCE + f"// {index}\n")
        commits.append(commit_all(root, f"Edit {index}"))
    (root / "Sensor/Sensor.ino").write_text(EDITED)
    result = read_now(root)
    assert [entry["commit"] for entry in result["compared"]] == [None, *commits[:-7:-1]]


def test_head_that_did_not_touch_the_sketch_still_reaches_only_five_earlier_commits(
    chip_bench: Bench,
) -> None:
    root, _, _ = chip_bench
    commits = [chip_repo(root)]
    for index in range(8):
        (root / "Sensor/Sensor.ino").write_text(SOURCE + f"// {index}\n")
        commits.append(commit_all(root, f"Edit {index}"))
    head = commit_all(root, "Unrelated")
    # The five earlier commits are commits[-1:-6:-1]; the newest has HEAD's content and
    # is listed once, as HEAD. The sixth earlier commit, commits[-6], is never reached.
    expected = [head, *commits[-2:-6:-1]]
    assert [entry["commit"] for entry in read_now(root)["compared"]] == expected
    (root / "Sensor/Sensor.ino").write_text(EDITED)
    assert [entry["commit"] for entry in read_now(root)["compared"]] == [None, *expected]


def test_working_copy_with_a_listed_commits_content_is_not_listed_again(chip_bench: Bench) -> None:
    root, _, board = chip_bench
    first = chip_repo(root)
    (root / "Sensor/Sensor.ino").write_text(EDITED)
    head = commit_all(root, "Edit")
    (root / "Sensor/Sensor.ino").write_text(SOURCE)  # differs from HEAD, equals `first`
    board.flash = source_image(SOURCE)
    result = read_now(root)
    assert [entry["commit"] for entry in result["compared"]] == [head, first]
    assert result["match"]["commit"] == first


def test_workspace_without_a_repository_compares_the_working_copy_alone(chip_bench: Bench) -> None:
    root, _, board = chip_bench
    board.flash = source_image(SOURCE)
    result = read_now(root)
    assert result["match"]["label"] == "working copy (Git not read: unsupported_repository)"
    assert len(result["compared"]) == 1 and result["not_compared"] == []


def test_failed_comparison_build_is_reported_and_the_others_are_compared(chip_bench: Bench) -> None:
    root, _, board = chip_bench
    head = chip_repo(root)
    (root / "Sensor/Sensor.ino").write_text(EDITED)
    board.failing, board.flash = {EDITED}, source_image(SOURCE)
    result = read_now(root)
    assert result["ok"] and result["match"]["commit"] == head
    assert result["not_compared"] == [
        {"label": "working copy (uncommitted)", "commit": None, "reason": "command_failed"}
    ]
    assert "expected ';'" not in str(result)


def _bad_commit(root: Path, kind: str, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """A commit the snapshot rules refuse, then the same tree without the offender."""
    name = {"script": "build.sh", "profile": "sketch.yaml"}.get(kind, "extra.h")
    offender = root / "Sensor" / name
    if kind == "symlink":
        offender.symlink_to("Sensor.ino")
    elif kind == "submodule":
        oid = chip_git(root, "rev-parse", "HEAD")
        chip_git(root, "update-index", "--add", "--cacheinfo", f"160000,{oid},Sensor/{name}")
        chip_git(root, "commit", "-m", "Offender")
        chip_git(root, "rm", "--cached", f"Sensor/{name}")
        return chip_git(root, "rev-parse", "HEAD"), commit_all(root, "Remove the offender")
    else:
        offender.write_text("#define EXTRA 1\n" * 8)
        if kind == "executable":
            offender.chmod(0o755)
        if kind == "oversized":
            monkeypatch.setattr(compiler, "MAX_SOURCE_FILE_BYTES", 64)
    bad = commit_all(root, "Offender")
    offender.unlink()
    return bad, commit_all(root, "Remove the offender")


@pytest.mark.parametrize(
    "kind,reason",
    [
        ("symlink", "invalid_sketch"),
        ("executable", "invalid_sketch"),
        ("submodule", "invalid_sketch"),
        ("script", "invalid_sketch"),
        ("oversized", "resource_limit"),
        ("profile", "profile_unsupported"),
    ],
)
def test_commit_the_snapshot_rules_refuse_is_listed_not_comparable(
    chip_bench: Bench, monkeypatch: pytest.MonkeyPatch, kind: str, reason: str
) -> None:
    root, _, board = chip_bench
    chip_repo(root)
    bad, head = _bad_commit(root, kind, monkeypatch)
    rows = chip_rows(read_now(root, dry_run=True))
    # The first commit has HEAD's content, so it is HEAD's build and is listed once.
    assert rows["Compared with"] == f"HEAD {head[:12]}"
    assert rows["Not comparable"] == f"{bad[:12]} ({reason})"
    board.flash = source_image(SOURCE)
    result = read_now(root)
    assert result["match"]["commit"] == head and len(result["compared"]) == 1
    assert result["not_compared"] == [{"label": bad[:12], "commit": bad, "reason": reason}]
    assert board.compiled == [SOURCE]


def test_commit_snapshot_is_the_working_copy_snapshot_of_the_same_files(chip_bench: Bench) -> None:
    root, _, _ = chip_bench
    (root / "Sensor/lib").mkdir()
    (root / "Sensor/lib/filter.h").write_text("#define ALPHA 3\n")
    (root / "Sensorium").mkdir()  # a sibling whose name starts with the sketch's
    (root / "Sensorium/Sensorium.ino").write_text(SOURCE)
    head = chip_repo(root)
    repo = chip.Repository(root)
    snapshot = chip.commit_snapshot(repo, head, "Sensor", {})
    working = compiler.read_sketch(root, "Sensor")
    assert dict(snapshot.files) == dict(working.files) and snapshot.sha256 == working.sha256
    assert set(snapshot.files) == {"Sensor.ino", "lib/filter.h"}
    with pytest.raises(chip.ArduinoError, match="invalid_sketch"):
        chip.commit_snapshot(repo, head, "Missing", {})


@pytest.mark.parametrize(
    "body", [b"0x1e,0x95\n", b"0x1e,0x95,0xf,0x0\n", b"1e950f", b"", b"\xff", b"0x1e,0x95,0x100\n"]
)
def test_signature_is_exactly_three_bytes(body: bytes) -> None:
    assert chip.parse_signature(b"0x1e,0x95,0xf\n") == "1e950f"
    assert chip.parse_signature(b"0x1E,0x95,0x0F") == "1e950f"
    with pytest.raises(chip.ArduinoError, match="integrity_mismatch"):
        chip.parse_signature(body)


def test_readback_is_stored_read_only_with_its_manifest(chip_bench: Bench) -> None:
    root, runtime, board = chip_bench
    board.flash = b"\x0c\x94" * 300
    result = read_now(root)
    assert uuid.UUID(result["readback_id"]).version == 4
    store = runtime.root / "readbacks" / result["readback_id"]
    assert sorted(path.name for path in store.iterdir()) == ["flash.bin", "manifest.json"]
    assert (store / "flash.bin").read_bytes() == board.flash
    assert all(path.stat().st_mode & 0o777 == 0o400 for path in store.iterdir())
    manifest = json.loads((store / "manifest.json").read_bytes())
    read_at = datetime.datetime.fromisoformat(manifest["read_at"])
    assert read_at.utcoffset() == datetime.timedelta(0)
    assert abs((datetime.datetime.now(datetime.UTC) - read_at).total_seconds()) < 60
    assert manifest == {
        "schema_version": 1,
        "readback_id": result["readback_id"],
        "device_ref": "usb:port-1-2",
        "usb": "1a86:7523",
        "identity_basis": "port_position",
        "answered_fqbn": NANO,
        "signature": "1e950f",
        "sha256": hashlib.sha256(board.flash).hexdigest(),
        "size_bytes": 600,
        "read_at": manifest["read_at"],
    }
    assert not list((runtime.root / "builds").glob(".chip-*"))


def test_sixty_fifth_readback_removes_the_oldest(tmp_path: Path) -> None:
    kept = []
    for index in range(64):
        kept.append(chip.store_readback(tmp_path, b"flash %d" % index, {"index": index}))
        os.utime(tmp_path / "readbacks" / kept[-1], ns=(index * 10**9, index * 10**9))
    (tmp_path / "readbacks/notes").mkdir()  # not a readback: never counted or removed
    assert {path.name for path in (tmp_path / "readbacks").iterdir()} == {*kept, "notes"}
    newest = chip.store_readback(tmp_path, b"newest", {})
    assert {path.name for path in (tmp_path / "readbacks").iterdir()} == {
        *kept[1:],
        newest,
        "notes",
    }


def test_readback_store_that_is_a_symlink_is_never_written_through(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "readbacks").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        chip.store_readback(tmp_path, b"flash", {})
    assert not list(outside.iterdir())


def test_read_whose_readback_cannot_be_kept_still_reports_the_chip(
    chip_bench: Bench, tmp_path: Path
) -> None:
    root, runtime, board = chip_bench
    (runtime.root / "readbacks").symlink_to(tmp_path, target_is_directory=True)
    board.flash = source_image(SOURCE)
    result = read_now(root)
    assert result["ok"] and result["readback_id"] is None and result["match"]


def test_crashed_read_leftover_does_not_block_the_next_read(chip_bench: Bench) -> None:
    root, runtime, board = chip_bench
    name = chip.chip_job(ARGS["device_ref"])
    assert name.startswith(".chip-") and name == chip.chip_job(ARGS["device_ref"])
    (runtime.root / "builds" / name / "output").mkdir(parents=True)
    (runtime.root / "builds" / name / "output/flash.bin").write_bytes(b"stale")
    board.flash = b"fresh"
    result = read_now(root)
    assert result["ok"] and result["size_bytes"] == 5
    assert not list((runtime.root / "builds").glob(".chip-*"))


def test_compiler_report_never_streams_and_each_build_gets_one_line(chip_bench: Bench) -> None:
    root, _, board = chip_bench
    head = chip_repo(root)
    (root / "Sensor/Sensor.ino").write_text(EDITED)
    lines = []
    token = progress.OUTPUT_CALLBACK.set(lambda stream, text: lines.append((stream, text)))
    try:
        assert read_now(root)["ok"]
    finally:
        progress.OUTPUT_CALLBACK.reset(token)
    assert len(board.compiled) == 2 and not any("success" in text for _, text in lines)
    assert lines == [
        ("stdout", "comparison build working copy (uncommitted): ready\n"),
        ("stdout", f"comparison build HEAD {head[:12]}: ready\n"),
    ]
    assert board.streamed == [True]  # avrdude's own output streams


def test_builds_out_of_time_are_reported_and_the_chip_is_still_read(
    chip_bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, board = chip_bench
    head = chip_repo(root)
    (root / "Sensor/Sensor.ino").write_text(EDITED)
    clock, late = time.monotonic, [0.0]
    monkeypatch.setattr(chip, "time", SimpleNamespace(monotonic=lambda: clock() + late[0]))
    compile_run = compiler.run_bounded

    def slow(*args: Any, **kwargs: Any) -> Any:
        late[0] = chip.READ_DEADLINE_S - chip.READ_RESERVE_S + 1
        return compile_run(*args, **kwargs)

    monkeypatch.setattr(compiler, "run_bounded", slow)
    board.flash = source_image(EDITED)
    result = read_now(root)
    assert result["ok"] and result["match"]["label"] == "working copy (uncommitted)"
    assert [entry["label"] for entry in result["compared"]] == ["working copy (uncommitted)"]
    assert result["not_compared"] == [
        {"label": f"HEAD {head[:12]}", "commit": head, "reason": "not_built_in_time"}
    ]
    assert board.compiled == [EDITED] and board.runs == [115200]
    # A silent bootloader costs avrdude about 54 s a speed; the reserve covers both.
    assert chip.READ_DEADLINE_S == 300 and chip.READ_RESERVE_S == 120
