"""export_board_glb: the saved board as binary glTF for the orbit viewer, one artifact."""

import json
import stat
import struct
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from board_support import EMPTY_BOARD  # isort: skip
from test_overlay_support import write_minimal_project  # isort: skip
from solus.cli_detect import detect_kicad_cli
from solus.development import board_glb
from solus.development.board_glb import (
    GLB_CLI_UNAVAILABLE_REASON,
    GLB_FAILED_REASON,
    GLB_FLATPAK_REASON,
    GLB_INVALID_REASON,
    MAX_MODEL_BYTES,
    NO_BOARD_REASON,
    export_board_glb_impl,
)
from solus.workspace import ARTIFACT_DIR_NAME


def glb(
    total: int | None = None, version: int = 2, magic: bytes = b"glTF", pad: int = 200
) -> bytes:
    body = b"x" * pad
    size = 12 + len(body) if total is None else total
    return magic + struct.pack("<II", version, size) + body


GOOD = glb()

FAKE = """#!{python}
import json, sys
argv = sys.argv[1:]
with open({record!r}, "a") as record:
    record.write(json.dumps(argv) + "\\n")
if argv[:3] == ["pcb", "export", "glb"]:
    open({record!r} + ".board", "w").write(open(argv[-1]).read())
    payload = {payload!r}
    if payload is None:
        sys.exit(4)
    open(argv[argv.index("-o") + 1], "wb").write(payload)
else:
    open(argv[argv.index("--output") + 1], "w").write("{{}}")
    if {fail_fill!r}:
        sys.exit(2)
"""


@pytest.fixture(autouse=True)
def _headless(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    (tmp_path / "empty").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.delenv("KICAD_CLI_PATH", raising=False)
    detect_kicad_cli.cache_clear()
    yield
    detect_kicad_cli.cache_clear()


def pin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, payload: bytes | None,
        fail_fill: bool = False) -> Path:  # fmt: skip
    cli, record = tmp_path / "bin" / "kicad-cli", tmp_path / "calls.jsonl"
    cli.parent.mkdir()
    cli.write_text(
        FAKE.format(python=sys.executable, record=str(record), payload=payload, fail_fill=fail_fill)
    )
    cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("KICAD_CLI_PATH", str(cli))
    detect_kicad_cli.cache_clear()
    return record


@pytest.fixture
def project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path]:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(workspace))
    pro = write_minimal_project(workspace / "proj")
    (pro.parent / "board.kicad_pcb").write_bytes(EMPTY_BOARD)
    return workspace, pro


def calls(record: Path) -> list[list[str]]:
    return [json.loads(line) for line in record.read_text().splitlines()]


def test_the_export_fills_zones_on_a_private_copy_then_publishes_the_glb(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path]
) -> None:
    workspace, pro = project
    record = pin(monkeypatch, tmp_path, GOOD)
    result = export_board_glb_impl(str(pro))
    assert result == {
        "format": "glb",
        "filename": "board-board-3d.glb",
        "bytes": len(GOOD),
        "artifact_path": f"{ARTIFACT_DIR_NAME}/board-board-3d.glb",
        "degraded": False,
        "reason": None,
    }
    fill, export = calls(record)
    assert fill[:2] == ["pcb", "drc"] and "--refill-zones" in fill and "--save-board" in fill
    copy = Path(export[-1])
    assert export == [
        "pcb", "export", "glb", "--subst-models", "--include-tracks", "--include-pads",
        "--include-zones", "--include-silkscreen", "--include-soldermask",
        "-o", str(copy.parent / "board.glb"), str(copy),
    ]  # fmt: skip
    assert copy.name == "board.kicad_pcb" and not copy.is_relative_to(workspace)
    assert (workspace / ARTIFACT_DIR_NAME / "board-board-3d.glb").read_bytes() == GOOD
    assert (pro.parent / "board.kicad_pcb").read_bytes() == EMPTY_BOARD


def test_a_failed_zone_fill_still_exports(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path]
) -> None:
    pin(monkeypatch, tmp_path, GOOD, fail_fill=True)
    assert export_board_glb_impl(str(project[1]))["degraded"] is False


@pytest.mark.parametrize(
    "payload",
    [
        glb(magic=b"PNG\x00"),
        glb(version=1),
        glb(total=12 + 200 + 1),
        glb(total=12),
        b"",
        b"glTF",
        b"%PDF-1.4",
        glb(pad=MAX_MODEL_BYTES),
    ],
    ids=["magic", "version", "length-high", "length-low", "empty", "short", "pdf", "oversize"],
)
def test_an_invalid_or_oversize_glb_is_degraded_and_never_published(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path], payload: bytes
) -> None:
    pin(monkeypatch, tmp_path, payload)
    result = export_board_glb_impl(str(project[1]))
    assert result["degraded"] is True and result["reason"] == GLB_INVALID_REASON
    assert result["artifact_path"] is None and result["bytes"] == 0
    assert not (project[0] / ARTIFACT_DIR_NAME).exists()


def test_a_glb_exactly_at_the_cap_is_accepted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path]
) -> None:
    exact = glb(pad=MAX_MODEL_BYTES - 12)
    assert len(exact) == MAX_MODEL_BYTES
    pin(monkeypatch, tmp_path, exact)
    assert export_board_glb_impl(str(project[1]))["bytes"] == MAX_MODEL_BYTES


def test_a_failing_cli_is_degraded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path]
) -> None:
    pin(monkeypatch, tmp_path, None)
    result = export_board_glb_impl(str(project[1]))
    assert result["reason"] == GLB_FAILED_REASON and result["artifact_path"] is None


def test_without_a_cli_the_export_is_degraded_with_no_artifact(project: tuple[Path, Path]) -> None:
    result = export_board_glb_impl(str(project[1]))
    assert result["degraded"] is True and result["artifact_path"] is None
    assert result["reason"] == GLB_CLI_UNAVAILABLE_REASON


def test_the_flatpak_adapter_degrades(
    monkeypatch: pytest.MonkeyPatch, project: tuple[Path, Path]
) -> None:
    monkeypatch.setattr(board_glb, "detect_kicad_cli", lambda: "/x/adapter")
    monkeypatch.setattr(board_glb, "_is_flatpak_adapter", lambda cli: True)
    assert export_board_glb_impl(str(project[1]))["reason"] == GLB_FLATPAK_REASON


def test_a_project_without_a_board_is_degraded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path]
) -> None:
    pin(monkeypatch, tmp_path, GOOD)
    (project[1].parent / "board.kicad_pcb").unlink()
    result = export_board_glb_impl(str(project[1]))
    assert result["degraded"] is True and result["reason"] == NO_BOARD_REASON


@pytest.mark.parametrize("bad", ["x.kicad_sch", "missing.kicad_pro"])
def test_only_an_existing_project_file_is_accepted(project: tuple[Path, Path], bad: str) -> None:
    with pytest.raises(ValueError):
        export_board_glb_impl(str(project[1].parent / bad))


def test_a_symlinked_board_is_not_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path]
) -> None:
    pin(monkeypatch, tmp_path, GOOD)
    board = project[1].parent / "board.kicad_pcb"
    outside = tmp_path / "outside.kicad_pcb"
    outside.write_bytes(EMPTY_BOARD)
    board.unlink()
    board.symlink_to(outside)
    with pytest.raises(Exception) as raised:
        export_board_glb_impl(str(project[1]))
    assert "path_escapes_workspace" in str(raised.value)


def test_result_envelope_keys_are_stable(project: tuple[Path, Path]) -> None:
    result: dict[str, Any] = export_board_glb_impl(str(project[1]))
    assert set(result) == {"format", "filename", "bytes", "artifact_path", "degraded", "reason"}


def test_only_models_under_the_pinned_3d_library_reach_the_exporter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path]
) -> None:
    from test_board_render import MODELS, OK_MODEL, _board_with_models  # isort: skip

    original = _board_with_models()
    (project[1].parent / "board.kicad_pcb").write_bytes(original)
    record = pin(monkeypatch, tmp_path, GOOD)
    assert export_board_glb_impl(str(project[1]))["degraded"] is False
    seen = Path(str(record) + ".board").read_text()
    assert OK_MODEL in seen and seen.count("(model ") == 1
    for model in MODELS[:-1]:
        assert model not in seen, model
    assert (project[1].parent / "board.kicad_pcb").read_bytes() == original


def test_an_unparseable_board_is_refused_before_the_cli_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path]
) -> None:
    from solus.development.models import DevelopmentError

    record = pin(monkeypatch, tmp_path, GOOD)
    (project[1].parent / "board.kicad_pcb").write_bytes(b"(kicad_pcb (model ")
    with pytest.raises(DevelopmentError):
        export_board_glb_impl(str(project[1]))
    assert not record.exists()
