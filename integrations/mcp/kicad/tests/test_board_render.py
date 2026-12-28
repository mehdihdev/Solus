"""render_board: a high-quality isometric 3D PNG of the saved board, published as one artifact."""

import json
import stat
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from board_support import EMPTY_BOARD  # isort: skip
from test_overlay_support import write_minimal_project  # isort: skip
from solus.cli_detect import detect_kicad_cli
from solus.development import board_render
from solus.development.board_render import (
    NO_BOARD_REASON,
    RENDER_CLI_UNAVAILABLE_REASON,
    RENDER_FAILED_REASON,
    RENDER_FLATPAK_REASON,
    render_board_impl,
)
from solus.workspace import ARTIFACT_DIR_NAME

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 200

FAKE = """#!{python}
import json, sys
argv = sys.argv[1:]
with open({record!r}, "a") as record:
    record.write(json.dumps(argv) + "\\n")
open({record!r} + ".board", "w").write(open(argv[-1]).read())
out = argv[argv.index("--output") + 1]
if argv[:2] == ["pcb", "render"]:
    width = int(argv[argv.index("--width") + 1])
    payload = {payloads!r}.get(str(width))
    if payload is None:
        sys.exit(4)
    open(out, "wb").write(payload)
else:
    open(out, "w").write("{{}}")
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


def pin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, payloads: dict[str, bytes],
        fail_fill: bool = False) -> Path:  # fmt: skip
    cli, record = tmp_path / "bin" / "kicad-cli", tmp_path / "calls.jsonl"
    cli.parent.mkdir()
    cli.write_text(
        FAKE.format(
            python=sys.executable, record=str(record), payloads=payloads, fail_fill=fail_fill
        )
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


def test_the_render_fills_zones_on_a_private_copy_then_publishes_the_png(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path]
) -> None:
    workspace, pro = project
    record = pin(monkeypatch, tmp_path, {"1600": PNG})
    result = render_board_impl(str(pro))
    assert result == {
        "format": "png",
        "filename": "board-board-3d.png",
        "bytes": len(PNG),
        "width": 1600,
        "height": 1200,
        "artifact_path": f"{ARTIFACT_DIR_NAME}/board-board-3d.png",
        "degraded": False,
        "reason": None,
    }
    fill, render = calls(record)
    assert fill[:2] == ["pcb", "drc"] and "--refill-zones" in fill and "--save-board" in fill
    assert render[:2] == ["pcb", "render"]
    for flag, expected in (
        ("--quality", "high"),
        ("--rotate", "-45,0,45"),
        ("--background", "opaque"),
        ("--width", "1600"),
        ("--height", "1200"),
    ):
        assert render[render.index(flag) + 1] == expected
    for argv in (fill, render):
        assert Path(argv[-1]).name == "board.kicad_pcb"
        assert not Path(argv[-1]).is_relative_to(workspace)
    assert (workspace / ARTIFACT_DIR_NAME / "board-board-3d.png").read_bytes() == PNG
    assert (pro.parent / "board.kicad_pcb").read_bytes() == EMPTY_BOARD


def test_a_failed_zone_fill_still_renders(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path]
) -> None:
    pin(monkeypatch, tmp_path, {"1600": PNG}, fail_fill=True)
    assert render_board_impl(str(project[1]))["degraded"] is False


def test_an_image_over_the_cap_is_retried_smaller(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path]
) -> None:
    big = b"\x89PNG\r\n\x1a\n" + b"x" * (board_render.MAX_IMAGE_BYTES + 1)
    record = pin(monkeypatch, tmp_path, {"1600": big, "1200": big, "800": PNG})
    result = render_board_impl(str(project[1]))
    assert (result["width"], result["height"], result["bytes"]) == (800, 600, len(PNG))
    assert [c[c.index("--width") + 1] for c in calls(record) if c[1] == "render"] == [
        "1600", "1200", "800"
    ]  # fmt: skip


def test_never_shrinks_to_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path]
) -> None:
    big = b"\x89PNG\r\n\x1a\n" + b"x" * (board_render.MAX_IMAGE_BYTES + 1)
    pin(monkeypatch, tmp_path, {"1600": big, "1200": big, "800": big})
    result = render_board_impl(str(project[1]))
    assert result["degraded"] is True and result["reason"] == RENDER_FAILED_REASON
    assert result["artifact_path"] is None


@pytest.mark.parametrize("payload", [b"not a png", b"", b"%PDF-1.4"])
def test_a_non_png_output_is_degraded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path], payload: bytes
) -> None:
    pin(monkeypatch, tmp_path, {"1600": payload, "1200": payload, "800": payload})
    result = render_board_impl(str(project[1]))
    assert result["degraded"] is True and result["reason"] == RENDER_FAILED_REASON
    assert not (project[0] / ARTIFACT_DIR_NAME).exists()


def test_a_failing_cli_is_degraded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path]
) -> None:
    pin(monkeypatch, tmp_path, {})
    assert render_board_impl(str(project[1]))["reason"] == RENDER_FAILED_REASON


def test_without_a_cli_the_render_is_degraded_with_no_artifact(project: tuple[Path, Path]) -> None:
    result = render_board_impl(str(project[1]))
    assert result["degraded"] is True and result["artifact_path"] is None
    assert result["reason"] == RENDER_CLI_UNAVAILABLE_REASON


def test_the_flatpak_adapter_degrades(
    monkeypatch: pytest.MonkeyPatch, project: tuple[Path, Path]
) -> None:
    monkeypatch.setattr(board_render, "detect_kicad_cli", lambda: "/x/adapter")
    monkeypatch.setattr(board_render, "_is_flatpak_adapter", lambda cli: True)
    assert render_board_impl(str(project[1]))["reason"] == RENDER_FLATPAK_REASON


def test_a_project_without_a_board_is_degraded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path]
) -> None:
    pin(monkeypatch, tmp_path, {"1600": PNG})
    (project[1].parent / "board.kicad_pcb").unlink()
    result = render_board_impl(str(project[1]))
    assert result["degraded"] is True and result["reason"] == NO_BOARD_REASON


@pytest.mark.parametrize("bad", ["x.kicad_sch", "missing.kicad_pro"])
def test_only_an_existing_project_file_is_accepted(project: tuple[Path, Path], bad: str) -> None:
    with pytest.raises(ValueError):
        render_board_impl(str(project[1].parent / bad))


def test_a_symlinked_board_is_not_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path]
) -> None:
    pin(monkeypatch, tmp_path, {"1600": PNG})
    board = project[1].parent / "board.kicad_pcb"
    outside = tmp_path / "outside.kicad_pcb"
    outside.write_bytes(EMPTY_BOARD)
    board.unlink()
    board.symlink_to(outside)
    with pytest.raises(Exception) as raised:
        render_board_impl(str(project[1]))
    assert "path_escapes_workspace" in str(raised.value)


def test_result_envelope_keys_are_stable(
    monkeypatch: pytest.MonkeyPatch, project: tuple[Path, Path]
) -> None:
    result: dict[str, Any] = render_board_impl(str(project[1]))
    assert set(result) == {
        "format", "filename", "bytes", "width", "height", "artifact_path", "degraded", "reason"
    }  # fmt: skip


OK_MODEL = "${KICAD10_3DMODEL_DIR}/Lib.3dshapes/part.step"
MODELS = [
    "/etc/secret.step",
    "${HOME}/Private/other-team.step",
    "${SOME_SECRET_ENV}/a.step",
    "${KICAD10_3DMODEL_DIR}/../../etc/passwd",
    "${KICAD10_3DMODEL_DIR}/${HOME}/x.step",
    "${KIPRJMOD}/own.step",
    "own.step",
    "../outside.step",
    OK_MODEL,
]


def _board_with_models() -> bytes:
    from board_support import board_with, footprint

    models = "".join(
        f'\t\t(model "{m}" (offset (xyz 0 0 0)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 0)))\n'
        for m in MODELS
    )
    text = footprint("R1", "u1").replace("\n\t)\n", "\n" + models + "\t)\n")
    return board_with(text)


def test_only_models_under_the_pinned_3d_library_reach_the_renderer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path]
) -> None:
    workspace, pro = project
    original = _board_with_models()
    (pro.parent / "board.kicad_pcb").write_bytes(original)
    record = pin(monkeypatch, tmp_path, {"1600": PNG})
    assert render_board_impl(str(pro))["degraded"] is False
    seen = Path(str(record) + ".board").read_text()
    assert OK_MODEL in seen
    for model in MODELS[:-1]:
        assert model not in seen, model
    assert seen.count("(model ") == 1
    assert (pro.parent / "board.kicad_pcb").read_bytes() == original  # only the copy changed


def test_a_board_that_cannot_be_parsed_is_refused_before_the_cli_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: tuple[Path, Path]
) -> None:
    record = pin(monkeypatch, tmp_path, {"1600": PNG})
    (project[1].parent / "board.kicad_pcb").write_bytes(b"(kicad_pcb (model ")
    from solus.development.models import DevelopmentError

    with pytest.raises(DevelopmentError):
        render_board_impl(str(project[1]))
    assert not record.exists()


def test_models_are_stripped_at_any_depth_including_legacy_modules() -> None:
    from solus.development.board_render import strip_foreign_models

    data = (
        b"(kicad_pcb (version 20260206)\n"
        b'\t(footprint "A" (layer "F.Cu") (group "g" (model "/etc/x.step")))\n'
        b'\t(other (nested (model "${HOME}/y.step")))\n'
        b'\t(module "B" (layer F.Cu) (model /abs/legacy.wrl (at (xyz 0 0 0))))\n'
        b'\t(module "C" (model ${KICAD10_3DMODEL_DIR}/Lib.3dshapes/ok.step))\n'
        b'\t(model "/top/level.step")\n)\n'
    )
    out = strip_foreign_models(data)
    for gone in (b"/etc/x.step", b"${HOME}", b"/abs/legacy.wrl", b"/top/level.step"):
        assert gone not in out
    assert b"${KICAD10_3DMODEL_DIR}/Lib.3dshapes/ok.step" in out
    assert out.count(b"(model") == 1


def test_a_surviving_foreign_model_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    from solus.development import board_render
    from solus.development.models import DevelopmentError

    real = board_render._foreign_model_spans
    calls: list[int] = []

    def misses_the_first_time(root: Any) -> list[tuple[int, int]]:
        calls.append(1)
        return [] if len(calls) == 1 else real(root)

    monkeypatch.setattr(board_render, "_foreign_model_spans", misses_the_first_time)
    with pytest.raises(DevelopmentError) as raised:
        board_render.strip_foreign_models(b'(kicad_pcb (module "B" (model "/etc/x.step")))')
    assert raised.value.reason == "guard_failed"


@pytest.mark.parametrize(
    ("view", "camera"),
    [("isometric", "--rotate -45,0,45"), ("top", "--side top"), ("bottom", "--side bottom")],
)
def test_a_named_view_is_plain_on_a_clear_background(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    project: tuple[Path, Path],
    view: board_render.View,
    camera: str,
) -> None:
    record = pin(monkeypatch, tmp_path, {"1600": PNG})
    result = render_board_impl(str(project[1]), view)
    assert result["filename"] == f"board-board-{view}.png" and result["degraded"] is False
    argv = " ".join(calls(record)[-1])
    assert camera in argv
    assert "--quality basic --background transparent" in argv
