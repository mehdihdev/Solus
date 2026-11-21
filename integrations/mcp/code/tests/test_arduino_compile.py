"""Strict board-profile compilation input, bounded snapshots and immutable artifact checks."""

import time
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any, get_args

import pytest
from pydantic import ValidationError

from code_paths import overlay_module  # isort: skip

compile_tool = overlay_module("arduino_compile")


@pytest.fixture
def sketch(tmp_path: Path) -> Path:
    root = tmp_path / "Blink"
    root.mkdir()
    (root / "Blink.ino").write_text("void setup() {}\nvoid loop() {}\n")
    return tmp_path


@pytest.mark.parametrize("value", ["", ".", "../x", "/tmp/x", "a/../x", "a\\b", "-bad", ".git/x"])
def test_invalid_sketch_arguments(value: str) -> None:
    with pytest.raises((ValidationError, compile_tool.ArduinoError)):
        compile_tool.CompileArgs.model_validate({"sketch": value, "fqbn": "arduino:avr:uno"})


UNO = "arduino:avr:uno"
NANO = "arduino:avr:nano:cpu=atmega328"
NANO_OLD = "arduino:avr:nano:cpu=atmega328old"


class _Workspace:
    """A workspace root with a fixed identity, so a build id can be a literal."""

    def stat(self) -> SimpleNamespace:
        return SimpleNamespace(st_dev=1, st_ino=2)

    def __str__(self) -> str:
        return "/workspace"


def _snapshot() -> Any:
    return compile_tool.SketchSnapshot(MappingProxyType({}), "b" * 64, (1, 2, 3, 4))


@pytest.mark.parametrize("fqbn", [UNO, NANO, NANO_OLD])
def test_exactly_three_board_profiles_are_accepted(fqbn: str) -> None:
    args = compile_tool.CompileArgs.model_validate({"sketch": "Blink", "fqbn": fqbn})
    assert args.fqbn == fqbn


@pytest.mark.parametrize(
    "args",
    [
        {"fqbn": "arduino:avr:nano"},
        {"fqbn": "arduino:avr:nano:cpu=atmega168"},
        {"fqbn": "ARDUINO:AVR:UNO"},
        {"fqbn": "arduino:avr:uno "},
        {"fqbn": "arduino:avr:uno,build.extra_flags=-DX"},
        {"fqbn": b"arduino:avr:uno"},
        {"fqbn": 1},
        {"dry_run": "true"},
        {"port": "/dev/ttyACM0"},
    ],
)
def test_other_boards_coercions_and_extra_fields_refuse(args: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        compile_tool.CompileArgs.model_validate({"sketch": "Blink", "fqbn": UNO, **args})


def test_board_table_covers_exactly_the_accepted_profiles() -> None:
    assert set(get_args(compile_tool.Fqbn)) == set(compile_tool.BOARDS) == {UNO, NANO, NANO_OLD}
    board = compile_tool.Board
    assert dict(compile_tool.BOARDS) == {
        UNO: board("atmega328p", (115200,), 32256),
        NANO: board("atmega328p", (115200, 57600), 30720),
        NANO_OLD: board("atmega328p", (57600, 115200), 30720),
    }
    with pytest.raises(TypeError):
        compile_tool.BOARDS[UNO] = board("atmega168", (19200,), 14336)


def test_board_table_matches_the_pinned_core() -> None:
    boards_txt = Path(__file__).resolve().parents[4] / (
        ".venv/arduino/data/packages/arduino/hardware/avr/1.8.8/boards.txt"
    )
    if not boards_txt.is_file():
        pytest.skip("the pinned Arduino core is not installed")
    pinned = dict(line.split("=", 1) for line in boards_txt.read_text().splitlines() if "=" in line)
    prefixes = {
        UNO: "uno.",
        NANO: "nano.menu.cpu.atmega328.",
        NANO_OLD: "nano.menu.cpu.atmega328old.",
    }
    for fqbn, prefix in prefixes.items():
        board = compile_tool.BOARDS[fqbn]
        assert pinned[prefix + "build.mcu"] == board.mcu
        assert int(pinned[prefix + "upload.speed"]) == board.bauds[0]
        assert int(pinned[prefix + "upload.maximum_size"]) == board.max_app_bytes


def test_uno_build_id_and_manifest_are_unchanged_and_profiles_differ(tmp_path: Path) -> None:
    # Golden values recorded from the tree before the Nano profiles existed (2007aae9).
    build_id = compile_tool._build_id(_Workspace(), _snapshot(), "a" * 64, UNO)
    assert build_id == "ec6c9fe8-28eb-51ea-a4d0-45287546d4a1"
    (tmp_path / "Blink.ino.hex").write_bytes(b":00000001FF\n")
    manifest = compile_tool._artifact_manifest(
        tmp_path, _snapshot(), "a" * 64, build_id, time.monotonic() + 5, fqbn=UNO
    )
    assert manifest["manifest_sha256"] == (
        "3a751f2de5b9fa41012211030e937846a43a7df88510a05c0910fd158724e2c7"
    )
    ids = {
        fqbn: compile_tool._build_id(_Workspace(), _snapshot(), "a" * 64, fqbn)
        for fqbn in (UNO, NANO, NANO_OLD)
    }
    assert len(set(ids.values())) == 3
    nano = compile_tool._artifact_manifest(
        tmp_path, _snapshot(), "a" * 64, ids[NANO], time.monotonic() + 5, fqbn=NANO
    )
    assert nano["fqbn"] == NANO and nano["manifest_sha256"] != manifest["manifest_sha256"]


def test_compile_argv_carries_only_the_selected_profile(tmp_path: Path) -> None:
    runtime = compile_tool.ArduinoRuntime()
    argvs = {
        fqbn: compile_tool._command(runtime, tmp_path, "Blink", fqbn=fqbn, preview=True)
        for fqbn in (UNO, NANO, NANO_OLD)
    }
    uno = argvs[UNO]
    at = uno.index("--fqbn") + 1
    assert uno.count("--fqbn") == 1 and uno[at] == UNO
    for fqbn, argv in argvs.items():
        assert argv[at] == fqbn and argv[:at] + argv[at + 1 :] == uno[:at] + uno[at + 1 :]


def test_source_snapshot_digest_binds_files_and_detects_changes(sketch: Path) -> None:
    first = compile_tool.read_sketch(sketch, "Blink")
    (sketch / "Blink/local.h").write_text("#define TEST 1\n")
    second = compile_tool.read_sketch(sketch, "Blink")
    assert first.sha256 != second.sha256
    assert "local.h" in second.files


@pytest.mark.parametrize("name", ["sketch.yaml", "sketch.yml"])
def test_profile_refuses_before_execution(sketch: Path, name: str) -> None:
    (sketch / "Blink" / name).write_text("default_port: /dev/ttyACM0")
    with pytest.raises(compile_tool.ArduinoError, match="profile_unsupported"):
        compile_tool.read_sketch(sketch, "Blink")


def test_symlinks_and_executable_scripts_refuse(sketch: Path) -> None:
    link = sketch / "Blink/local.h"
    link.symlink_to("/etc/passwd")
    with pytest.raises(compile_tool.ArduinoError):
        compile_tool.read_sketch(sketch, "Blink")
    link.unlink()
    script = sketch / "Blink/build.sh"
    script.write_text("exit 0\n")
    script.chmod(0o755)
    with pytest.raises(compile_tool.ArduinoError):
        compile_tool.read_sketch(sketch, "Blink")


def test_primary_ino_required(sketch: Path) -> None:
    (sketch / "Blink/Blink.ino").unlink()
    with pytest.raises(compile_tool.ArduinoError, match="invalid_sketch"):
        compile_tool.read_sketch(sketch, "Blink")


@pytest.fixture
def compiler(sketch: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Any]:
    runtime_module = overlay_module("arduino_toolchain")
    monkeypatch.setattr(runtime_module, "_application_root", lambda: sketch)
    monkeypatch.setattr(compile_tool, "verify_cli", lambda path: None)
    runtime = runtime_module.ArduinoRuntime()
    (runtime.root / "builds").mkdir(parents=True)
    (runtime.root / "data/packages").mkdir(parents=True)
    monkeypatch.setattr(
        runtime_module.ArduinoRuntime, "probe", lambda self: {"cli": {"available": True}}
    )
    monkeypatch.setattr(compile_tool, "verify_runtime", lambda *a, **kw: "a" * 64)
    monkeypatch.setattr(compile_tool, "_command", lambda *a, **kw: ("owned-sandbox-command",))

    def execute(
        argv: Any, *, cwd: Path, env: Any, deadline: float, expect_json_success: bool = False
    ) -> dict[str, Any]:
        assert expect_json_success is True
        assert (cwd / "source/Blink/Blink.ino").read_bytes() == (
            sketch / "Blink/Blink.ino"
        ).read_bytes()
        (cwd / "output/Blink.ino.hex").write_bytes(b":00000001FF\n")
        return {
            "ok": True,
            "started": True,
            "exit_code": 0,
            "reason": None,
            "stdout_tail": '{"success":true}',
            "stderr_tail": "",
            "stdout_truncated": False,
            "stderr_truncated": False,
            "timed_out": False,
        }

    monkeypatch.setattr(compile_tool, "run_bounded", execute)
    return sketch, runtime


def test_compile_preview_then_publish_and_verify_noop(compiler: tuple[Path, Any]) -> None:
    root, runtime = compiler
    before = sorted(str(p) for p in root.rglob("*"))
    plan = compile_tool.arduino_compile(root, sketch="Blink", fqbn="arduino:avr:uno", dry_run=True)
    assert plan["dry_run"] and before == sorted(str(p) for p in root.rglob("*"))
    result = compile_tool.arduino_compile(root, sketch="Blink", fqbn="arduino:avr:uno")
    artifact = result["artifact_manifest"]
    assert result["ok"] and result["started"]
    assert (runtime.root / "builds" / artifact["build_id"] / "manifest.json").is_file()
    second = compile_tool.arduino_compile(root, sketch="Blink", fqbn="arduino:avr:uno")
    assert second["artifact_manifest"] == artifact and second["changed"] is False
    assert not second["started"]


def test_nano_compile_publishes_its_own_build_beside_the_uno_one(
    compiler: tuple[Path, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, runtime = compiler
    commands: list[str] = []

    def command(*a: Any, **kw: Any) -> tuple[str, ...]:
        commands.append(kw["fqbn"])
        return ("owned",)

    monkeypatch.setattr(compile_tool, "_command", command)
    uno = compile_tool.arduino_compile(root, sketch="Blink", fqbn=UNO)["artifact_manifest"]
    plan = compile_tool.arduino_compile(root, sketch="Blink", fqbn=NANO_OLD, dry_run=True)
    assert {"label": "FQBN", "before": None, "after": NANO_OLD} in plan["preview"]
    result = compile_tool.arduino_compile(root, sketch="Blink", fqbn=NANO_OLD)
    nano = result["artifact_manifest"]
    assert result["started"] and nano["fqbn"] == NANO_OLD == result["artifact_summary"]["fqbn"]
    assert nano["build_id"] != uno["build_id"] and uno["fqbn"] == UNO
    # Each run plans then launches; the dry run only plans.
    assert commands == [UNO] * 2 + [NANO_OLD] * 3
    stored = (runtime.root / "builds" / nano["build_id"] / "manifest.json").read_bytes()
    assert stored == compile_tool.canonical_bytes(nano)
    again = compile_tool.arduino_compile(root, sketch="Blink", fqbn=NANO_OLD)
    assert again["artifact_manifest"] == nano and not again["started"]


def test_compile_snapshot_builds_a_commit_snapshot_and_reuses_its_published_build(
    compiler: tuple[Path, Any],
) -> None:
    root, runtime = compiler
    working = compile_tool.read_sketch(root, "Blink")
    assert compile_tool.snapshot_digest(working.files) == working.sha256
    # The same files as a commit would give them: no directory identity to re-read.
    commit = compile_tool.SketchSnapshot(working.files, working.sha256, (0, 0, 0, 0))
    deadline = time.monotonic() + 30
    with pytest.raises(compile_tool.ArduinoError, match="stale_state"):
        compile_tool.compile_snapshot(root, runtime, "a" * 64, "Blink", UNO, commit, deadline)
    with pytest.raises(ValidationError):
        compile_tool.compile_snapshot(
            root, runtime, "a" * 64, "Blink", "arduino:avr:mega", commit, deadline
        )
    assert not list((runtime.root / "builds").iterdir())
    built = compile_tool.compile_snapshot(
        root, runtime, "a" * 64, "Blink", UNO, commit, deadline, working_copy=False
    )
    manifest = built["artifact_manifest"]
    assert built["ok"] and built["started"] and manifest["source_sha256"] == working.sha256
    # A commit build that the working copy no longer matches still publishes and is reused.
    (root / "Blink/Blink.ino").write_text("void setup() {}\nvoid loop() { delay(1); }\n")
    again = compile_tool.compile_snapshot(
        root, runtime, "a" * 64, "Blink", UNO, commit, deadline, working_copy=False
    )
    assert again["artifact_manifest"] == manifest and not again["started"]
    (root / "Blink/Blink.ino").write_bytes(working.files["Blink.ino"])
    # It is the build arduino_compile gives the same source.
    same = compile_tool.arduino_compile(root, sketch="Blink", fqbn=UNO)
    assert same["artifact_manifest"] == manifest and not same["started"]


def test_exit_zero_with_unsuccessful_json_never_publishes(
    compiler: tuple[Path, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, runtime = compiler
    monkeypatch.setattr(
        compile_tool,
        "run_bounded",
        lambda *a, **kw: {
            "ok": False,
            "started": True,
            "exit_code": 0,
            "reason": "compilation_unverified",
            "stdout_tail": '{"success":false}',
            "stderr_tail": "",
            "stdout_truncated": False,
            "stderr_truncated": False,
            "timed_out": False,
        },
    )
    result = compile_tool.arduino_compile(root, sketch="Blink", fqbn="arduino:avr:uno")
    assert not result["ok"] and result["exit_code"] == 0
    assert "artifact_manifest" not in result
    assert not list((runtime.root / "builds").glob("*/manifest.json"))


def test_changed_source_after_compiler_does_not_publish(
    compiler: tuple[Path, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, runtime = compiler
    execute = compile_tool.run_bounded

    def mutate(*args: Any, **kwargs: Any) -> Any:
        result = execute(*args, **kwargs)
        (root / "Blink/Blink.ino").write_text("changed")
        return result

    monkeypatch.setattr(compile_tool, "run_bounded", mutate)
    result = compile_tool.arduino_compile(root, sketch="Blink", fqbn="arduino:avr:uno")
    assert not result["ok"] and "artifact_manifest" not in result
    assert not list((runtime.root / "builds").glob("*/manifest.json"))


def test_empty_directories_count_toward_snapshot_bound(
    sketch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(compile_tool, "MAX_SOURCE_ENTRIES", 3)
    for name in ("a", "b", "c", "d"):
        (sketch / "Blink" / name).mkdir()
    with pytest.raises(compile_tool.ArduinoError, match="resource_limit"):
        compile_tool.read_sketch(sketch, "Blink")


def test_failed_attempt_cleanup_allows_another_approved_attempt(
    compiler: tuple[Path, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, runtime = compiler
    execute = compile_tool.run_bounded
    monkeypatch.setattr(
        compile_tool,
        "run_bounded",
        lambda *a, **kw: {
            "ok": False,
            "started": True,
            "exit_code": 1,
            "reason": "command_failed",
            "stdout_tail": "",
            "stderr_tail": "failure",
            "stdout_truncated": False,
            "stderr_truncated": False,
            "timed_out": False,
        },
    )
    failed = compile_tool.arduino_compile(root, sketch="Blink", fqbn="arduino:avr:uno")
    assert not failed["ok"] and not list((runtime.root / "builds").iterdir())
    monkeypatch.setattr(compile_tool, "run_bounded", execute)
    succeeded = compile_tool.arduino_compile(root, sketch="Blink", fqbn="arduino:avr:uno")
    assert succeeded["ok"] and not list((runtime.root / "builds").glob(".pending-*"))


def test_atomic_publication_never_replaces_existing_directory(tmp_path: Path) -> None:
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    target.mkdir()
    (target / "keep.txt").write_text("keep")
    with pytest.raises(compile_tool.ArduinoError, match="stale_state"):
        compile_tool._publish_noreplace(source, target)
    assert (target / "keep.txt").read_text() == "keep" and source.is_dir()


def test_artifact_summary_precedes_logs_and_preserves_raw_manifest(
    compiler: tuple[Path, Any],
) -> None:
    import re

    root, _ = compiler
    result = compile_tool.arduino_compile(root, sketch="Blink", fqbn="arduino:avr:uno")
    assert next(iter(result)) == "artifact_summary"
    summary = result["artifact_summary"]
    assert re.fullmatch(r"[0-9a-f]{16}(?::[0-9a-f]{16}){3}", summary["manifest_fingerprint"])
    assert (
        summary["manifest_fingerprint"].replace(":", "")
        == result["artifact_manifest"]["manifest_sha256"]
    )


def test_cleanup_never_erases_swapped_real_directory(tmp_path: Path) -> None:
    import os

    job = tmp_path / "attempt"
    job.mkdir()
    (job / "owned.tmp").write_text("owned")
    parent_fd = compile_tool.open_directory(tmp_path)
    job_fd = compile_tool.open_directory(job)
    job.rename(tmp_path / "moved-owned-attempt")
    job.mkdir()
    (job / "keep.txt").write_text("not owned by this attempt")
    try:
        compile_tool._cleanup_job("attempt", parent_fd, job_fd)
    finally:
        os.close(job_fd)
        os.close(parent_fd)
    assert (job / "keep.txt").read_text() == "not owned by this attempt"
    assert not list((tmp_path / "moved-owned-attempt").iterdir())


def test_partial_snapshot_copy_is_cleaned_without_blocking_next_attempt(
    compiler: tuple[Path, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, runtime = compiler
    original = compile_tool._prepare_job

    def fail_copy(job: Path, *args: Any) -> None:
        (job / "partial.tmp").write_text("partial")
        raise compile_tool.ArduinoError("stale_state")

    monkeypatch.setattr(compile_tool, "_prepare_job", fail_copy)
    with pytest.raises(compile_tool.ArduinoError, match="stale_state"):
        compile_tool.arduino_compile(root, sketch="Blink", fqbn="arduino:avr:uno")
    assert not list((runtime.root / "builds").iterdir())
    monkeypatch.setattr(compile_tool, "_prepare_job", original)
    assert compile_tool.arduino_compile(root, sketch="Blink", fqbn="arduino:avr:uno")["ok"]
