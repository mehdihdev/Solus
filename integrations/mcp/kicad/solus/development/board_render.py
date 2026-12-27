"""`render_board`: a high-quality isometric 3D picture of the saved board, as one artifact.

Like `export_board_pdf`: the board is read no-follow into a private copy outside the workspace and
kicad-cli (pinned, fixed argv, no shell) works only on that copy. Zones are refilled on the copy so
the copper shows, then `pcb render` writes a PNG that is read back bounded, checked for the PNG
signature and published as this call's one artifact (`publish_artifact`). If the image passes the
cloud's bound it is re-rendered smaller. The design itself is never written.
"""

import os
import re
from pathlib import Path
from typing import Any, Literal

from solus.cli_detect import detect_kicad_cli
from solus.development.board_snapshot import run_cli
from solus.development.models import DevelopmentError
from solus.development.structural import head
from solus.export_files import publish_artifact, read_regular_at
from solus.pdf_export import NO_BOARD_REASON, _board_snapshot, _project_file
from solus.spice_export import _is_flatpak_adapter
from solus.write.sexpr import Node, SExprSyntaxError, TokenKind, parse

RESULT_FORMAT = "png"
#: The cloud's own bound on a render's image (`bridge/service.py:MAX_TOOL_IMAGE_BYTES`).
MAX_IMAGE_BYTES = 2 * 1024 * 1024
SIZES = ((1600, 1200), (1200, 900), (800, 600))
ISOMETRIC = "-45,0,45"
ZOOM = "0.8"
View = Literal["isometric", "top", "bottom"]
#: How each picture is taken. None is the chat's: lit, with shadows, on KiCad's own backdrop. The
#: named views are for a printed page, where a shadow is a grey smear.
_PLAIN = ["--quality", "basic", "--background", "transparent"]
CAMERAS: dict[View | None, list[str]] = {
    None: ["--quality", "high", "--rotate", ISOMETRIC, "--zoom", ZOOM, "--background", "opaque"],
    "isometric": [*_PLAIN, "--rotate", ISOMETRIC, "--zoom", ZOOM],
    "top": [*_PLAIN, "--side", "top", "--zoom", "0.95"],
    "bottom": [*_PLAIN, "--side", "bottom", "--zoom", "0.95"],
}
FILL_TIMEOUT_S = 60
RENDER_TIMEOUT_S = 120
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_OUTPUT = "render.png"

RENDER_CLI_UNAVAILABLE_REASON = (
    "kicad-cli unavailable (headless posture): a 3D render needs KiCad's own renderer"
)
RENDER_FLATPAK_REASON = "the Flatpak kicad-cli adapter holds no 3D render"
RENDER_FAILED_REASON = "kicad-cli 3D render failed, or the image passed 2 MiB at every size"

__all__ = ["NO_BOARD_REASON", "render_board_impl", "strip_foreign_models"]


#: The one place a model may come from: KiCad's own versioned 3D library variable, no traversal,
#: no nested variables. Absolute paths, other variables and project-relative files are dropped.
_PINNED_MODEL = re.compile(r"\$\{KICAD\d{1,2}_3DMODEL_DIR\}/[A-Za-z0-9_.+,()#\- /]+")


def _is_pinned_model(path: str | None) -> bool:
    return (
        path is not None
        and _PINNED_MODEL.fullmatch(path) is not None
        and ".." not in path.split("/")
        and "//" not in path
    )


def _model_path(model: Node) -> str | None:
    return model.children[1].value if len(model.children) > 1 else None


def _foreign_model_spans(root: Node) -> list[tuple[int, int]]:
    """Outermost non-pinned `model` nodes at any depth (footprints, legacy modules, anything)."""
    spans: list[tuple[int, int]] = []
    stack = [root]
    while stack:
        node = stack.pop()
        for child in node.children:
            if child.kind is not TokenKind.LPAREN:
                continue
            if head(child) == "model":
                if not _is_pinned_model(_model_path(child)):
                    spans.append((child.start, child.end))
            else:
                stack.append(child)
    return sorted(spans)


def strip_foreign_models(data: bytes) -> bytes:
    """The private board copy without any 3D model kicad-cli could load from outside KiCad's
    pinned library (another team's files, ${HOME}, an environment variable), wherever the node
    sits; the result is re-scanned and refused if any foreign model remains."""
    try:
        for start, end in reversed(_foreign_model_spans(parse(data))):
            data = data[:start] + data[end:]
        if _foreign_model_spans(parse(data)):
            raise DevelopmentError("guard_failed")
    except (SExprSyntaxError, UnicodeError) as exc:
        raise DevelopmentError("guard_failed") from exc
    return data


def _result(
    filename: str, artifact: str | None, size: int, shape: tuple[int, int], reason: str | None
) -> dict[str, Any]:
    return {
        "format": RESULT_FORMAT,
        "filename": filename,
        "bytes": size,
        "width": shape[0] if artifact else 0,
        "height": shape[1] if artifact else 0,
        "artifact_path": artifact,
        "degraded": artifact is None,
        "reason": reason,
    }


def _read_png(directory: Path) -> bytes | None:
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        data = read_regular_at(descriptor, _OUTPUT, MAX_IMAGE_BYTES)
    except (OSError, DevelopmentError):
        return None
    finally:
        os.close(descriptor)
    return data if data.startswith(_PNG_MAGIC) else None


def _render(cli: str, source: Path, view: View | None) -> tuple[bytes, tuple[int, int]] | None:
    directory = source.parent
    fill = ["pcb", "drc", "--format", "json", "--refill-zones", "--save-board"]
    run_cli(cli, [*fill, "--output", str(directory / "fill.json"), str(source)], FILL_TIMEOUT_S)
    for width, height in SIZES:
        argv = ["pcb", "render", "--output", str(directory / _OUTPUT)]
        argv += ["--width", str(width), "--height", str(height)]
        argv += [*CAMERAS[view], str(source)]
        if not run_cli(cli, argv, RENDER_TIMEOUT_S):
            return None
        image = _read_png(directory)
        if image is not None:
            return image, (width, height)
    return None


def render_board_impl(project_path: str, view: View | None = None) -> dict[str, Any]:
    project = _project_file(project_path)
    board = project.with_suffix(".kicad_pcb")
    filename = f"{project.stem}-board-{view or '3d'}.png"
    cli = detect_kicad_cli()
    if cli is None:
        return _result(filename, None, 0, (0, 0), RENDER_CLI_UNAVAILABLE_REASON)
    if _is_flatpak_adapter(cli):
        return _result(filename, None, 0, (0, 0), RENDER_FLATPAK_REASON)
    if not board.exists() and not board.is_symlink():
        return _result(filename, None, 0, (0, 0), NO_BOARD_REASON)
    with _board_snapshot(board) as source:
        source.write_bytes(strip_foreign_models(source.read_bytes()))
        rendered = _render(cli, source, view)
    if rendered is None:
        return _result(filename, None, 0, (0, 0), RENDER_FAILED_REASON)
    image, shape = rendered
    return _result(filename, publish_artifact(filename, image), len(image), shape, None)
