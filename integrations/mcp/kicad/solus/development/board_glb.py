"""`export_board_glb`: the saved board as binary glTF for SOL's orbit viewer, as one artifact.

Same posture as `render_board`: the board is read no-follow into a private copy outside the
workspace, every 3D model outside KiCad's pinned library is stripped from the copy, zones are
refilled on it, and kicad-cli (pinned, fixed argv, no shell) exports the GLB from that copy only.
The file is read back bounded, its GLB header is checked, and it is published as this call's one
artifact (`publish_artifact`). The design itself is never written.
"""

import os
import struct
from pathlib import Path
from typing import Any

from solus.cli_detect import detect_kicad_cli
from solus.development.board_render import strip_foreign_models
from solus.development.board_snapshot import run_cli
from solus.development.models import DevelopmentError
from solus.export_files import publish_artifact, read_regular_at
from solus.pdf_export import NO_BOARD_REASON, _board_snapshot, _project_file
from solus.spice_export import _is_flatpak_adapter

RESULT_FORMAT = "glb"
MAX_MODEL_BYTES = 8 * 1024 * 1024  # the cloud's artifact upload bound (bridge MAX_TOOL_MODEL_BYTES)
FILL_TIMEOUT_S = 60
EXPORT_TIMEOUT_S = 60
_OUTPUT = "board.glb"
_GLB_MAGIC = b"glTF"
_GLB_VERSION = 2
_HEADER_BYTES = 12

GLB_CLI_UNAVAILABLE_REASON = (
    "kicad-cli unavailable (headless posture): a 3D model export needs KiCad's own exporter"
)
GLB_FLATPAK_REASON = "the Flatpak kicad-cli adapter holds no 3D model export"
GLB_FAILED_REASON = "kicad-cli 3D model export failed"
GLB_INVALID_REASON = "the exported 3D model was not a valid GLB, or passed 8 MiB"

__all__ = ["NO_BOARD_REASON", "export_board_glb_impl"]


def _result(filename: str, artifact: str | None, size: int, reason: str | None) -> dict[str, Any]:
    return {
        "format": RESULT_FORMAT,
        "filename": filename,
        "bytes": size if artifact else 0,
        "artifact_path": artifact,
        "degraded": artifact is None,
        "reason": reason,
    }


def _is_valid_glb(data: bytes) -> bool:
    if len(data) < _HEADER_BYTES or not data.startswith(_GLB_MAGIC):
        return False
    version: int
    total: int
    version, total = struct.unpack_from("<II", data, 4)
    return version == _GLB_VERSION and total == len(data)


def _read_glb(directory: Path) -> bytes:
    """The exported bytes (OSError if absent), `file_too_large` past the cap."""
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        return read_regular_at(descriptor, _OUTPUT, MAX_MODEL_BYTES)
    finally:
        os.close(descriptor)


def _export(cli: str, source: Path) -> tuple[bytes | None, str | None]:
    directory = source.parent
    fill = ["pcb", "drc", "--format", "json", "--refill-zones", "--save-board"]
    run_cli(cli, [*fill, "--output", str(directory / "fill.json"), str(source)], FILL_TIMEOUT_S)
    argv = ["pcb", "export", "glb", "--subst-models", "--include-tracks", "--include-pads"]
    argv += ["--include-zones", "--include-silkscreen", "--include-soldermask"]
    argv += ["-o", str(directory / _OUTPUT), str(source)]
    if not run_cli(cli, argv, EXPORT_TIMEOUT_S):
        return None, GLB_FAILED_REASON
    try:
        data = _read_glb(directory)
    except DevelopmentError:
        return None, GLB_INVALID_REASON
    except OSError:
        return None, GLB_FAILED_REASON
    return (data, None) if _is_valid_glb(data) else (None, GLB_INVALID_REASON)


def export_board_glb_impl(project_path: str) -> dict[str, Any]:
    project = _project_file(project_path)
    board = project.with_suffix(".kicad_pcb")
    filename = f"{project.stem}-board-3d.glb"
    cli = detect_kicad_cli()
    if cli is None:
        return _result(filename, None, 0, GLB_CLI_UNAVAILABLE_REASON)
    if _is_flatpak_adapter(cli):
        return _result(filename, None, 0, GLB_FLATPAK_REASON)
    if not board.exists() and not board.is_symlink():
        return _result(filename, None, 0, NO_BOARD_REASON)
    with _board_snapshot(board) as source:
        source.write_bytes(strip_foreign_models(source.read_bytes()))
        data, reason = _export(cli, source)
    if data is None:
        return _result(filename, None, 0, reason)
    return _result(filename, publish_artifact(filename, data), len(data), None)
