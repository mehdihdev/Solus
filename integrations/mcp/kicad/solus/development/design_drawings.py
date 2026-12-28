"""`export_design_drawings`: the vector drawings and the facts a design report is made of (ADR-049).

    args   {"project_path": str, "drawing": "schematic" | "board"}
    result {"format": "pdf", "filename", "bytes", "artifact_path", "degraded", "reason",
            "drawing", "fingerprint", "facts": {...}, "missing": [str]}

`schematic`: every sheet without its frame; the title block and KiCad's bill of materials.
`board`: three pages at full scale (front assembly, back assembly, outline); size, holes,
placements of the parts to fit, layers. `absent` says the design has no board.
`fingerprint_only` answers with the fingerprint of the saved files (every sheet), so a report can
tell that nothing changed while it was made.

The pinned kicad-cli works with a fixed argv on a private no-follow copy, one
export after another: two runs on one copy fail on the project's lock. The PDF is this call's one
artifact. A fact KiCad could not export is named in `missing`; the design is never written.
"""

import csv
import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field
from solus.development import design_facts as facts
from solus.development.board_snapshot import run_cli
from solus.development.models import DevelopmentError, fingerprint
from solus.export_files import publish_artifact, read_regular_at
from solus.netlist_export import _find_schematic, _schematic_snapshot
from solus.pdf_export import (
    NO_BOARD_REASON,
    _board_snapshot,
    _cli_or_reason,
    _project_file,
)

#: The artifact store's default upload bound is 8 MiB; a report must fit under it with its pictures.
MAX_DRAWINGS_BYTES = 4 * 1024 * 1024
MAX_EXPORT_BYTES = 4 * 1024 * 1024
TIMEOUT_S = 30
DRAWINGS_FAILED_REASON = "kicad-cli could not draw the design, or the drawings passed 4 MiB"
#: The board drawing's pages, in order.
BOARD_PAGES = ("F.Fab", "B.Fab", "Edge.Cuts")

_SCHEMATIC_PDF = ["sch", "export", "pdf", "--exclude-drawing-sheet", "--no-background-color"]
_SCHEMATIC_PDF += ["--exclude-pdf-property-popups", "--exclude-pdf-hierarchical-links"]
_SCHEMATIC_PDF += ["--exclude-pdf-metadata"]
_PARTS = ["sch", "export", "bom", "--fields", ",".join(facts.BOM_FIELDS)]
_PARTS += ["--labels", ",".join(facts.BOM_FIELDS), "--ref-range-delimiter", ""]
_GROUPED = ("Value", "Footprint", "${DNP}", *facts.MANUFACTURER_FIELDS, *facts.PART_NUMBER_FIELDS)
_PARTS += ["--group-by", ",".join(_GROUPED)]
_BOARD_PDF = ["pcb", "export", "pdf", "--mode-multipage", "--layers", ",".join(BOARD_PAGES)]
_BOARD_PDF += ["--common-layers", "Edge.Cuts", "--black-and-white", "--exclude-value"]
_BOARD_PDF += ["--sketch-pads-on-fab-layers", "--crossout-DNP-footprints-on-fab-layers"]
# Holes are left out: the report marks each one from the drill file.
_BOARD_PDF += ["--scale", "1", "--drill-shape-opt", "0"]
_NUMBERS = ["pcb", "export", "stats", "--format", "json", "--units", "mm"]
_PLACED = ["pcb", "export", "pos", "--format", "csv", "--units", "mm", "--side", "both"]
_PLACED += ["--exclude-dnp"]
_DRILL = ["pcb", "export", "drill", "--format", "excellon", "--excellon-units", "mm"]
_DRILL += ["--excellon-zeros-format", "decimal", "--excellon-oval-format", "alternate"]


class _Exports:
    """The exports of one private copy, and the names of those KiCad did not deliver."""

    def __init__(self, cli: str, source: Path) -> None:
        self.cli = cli
        self.source = source
        self.missing: list[str] = []

    def file(self, operation: list[str], name: str, *, into: bool = False) -> bytes | None:
        """The export's file, read back no-follow and bounded; None when there is none. `into`: the
        export takes a directory and KiCad gives the file its `name` there."""
        directory = self.source.parent
        target = f"{directory}{os.sep}" if into else str(directory / name)
        if not run_cli(self.cli, [*operation, "--output", target, str(self.source)], TIMEOUT_S):
            return None
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            return read_regular_at(descriptor, name, MAX_EXPORT_BYTES)
        except (OSError, DevelopmentError):
            return None
        finally:
            os.close(descriptor)

    def fact(self, label: str, raw: bytes | None, read: Callable[[bytes], Any]) -> Any:
        """One reading of an export, or None with its label in `missing`."""
        try:
            if raw is not None:
                return read(raw)
        except (ValueError, KeyError, TypeError, AttributeError, DevelopmentError, csv.Error):
            pass
        self.missing.append(label)
        return None


def _rows(exports: _Exports, label: str, raw: bytes | None, read: Callable[[str], Any]) -> Any:
    found = exports.fact(label, raw, lambda data: read(data.decode("utf-8")))
    if found is None:
        return None
    rows, cut = found
    if cut:
        exports.missing.append(f"the rest of the {label}")
    return rows


def _kicad_version(cli: str) -> str | None:
    """The version the pinned kicad-cli states, `10.0.1`; None when it states none."""
    try:
        done = subprocess.run(  # noqa: S603 - pinned binary, fixed argument, no shell
            [cli, "version"], stdin=subprocess.DEVNULL, capture_output=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    found = re.match(rb"\d{1,3}(?:\.\d{1,4}){1,3}", done.stdout)
    return found[0].decode() if found else None


def _schematic(exports: _Exports) -> tuple[bytes | None, dict[str, Any]]:
    data = exports.source.read_bytes()
    pdf = exports.file(_SCHEMATIC_PDF, "drawings.pdf")
    parts = exports.file(_PARTS, "parts.csv")
    return pdf, {
        "kicad_version": _kicad_version(exports.cli),
        "title_block": exports.fact("title block", data, facts.schematic_title),
        "parts": _rows(exports, "parts list", parts, facts.parts_list),
    }


def _board(exports: _Exports) -> tuple[bytes | None, dict[str, Any]]:
    data = exports.source.read_bytes()
    exports.source.write_bytes(facts.on_large_paper(data))
    pdf = exports.file(_BOARD_PDF, "drawings.pdf")
    stats = exports.file(_NUMBERS, "numbers.json")
    placed = exports.file(_PLACED, "placed.csv")
    drilled = exports.file(_DRILL, exports.source.stem + ".drl", into=True)
    size = exports.fact("board size", stats, facts.board_numbers) or {}
    return pdf, {
        "size": size,
        "corner_mm": facts.corner(data, size),
        "holes": _rows(exports, "drill table", drilled, facts.holes),
        "placements": _rows(exports, "part positions", placed, facts.placements),
        "build": exports.fact("layers", data, facts.build),
    }


def _result(filename: str, drawing: str, reason: str | None, **known: Any) -> dict[str, Any]:
    blank: dict[str, Any] = {
        "bytes": 0,
        "artifact_path": None,
        "fingerprint": None,
        "facts": {},
        "absent": False,
        "missing": [],
    }
    return {
        "format": "pdf",
        "filename": filename,
        "drawing": drawing,
        "degraded": reason is not None,
        "reason": reason,
        **blank,
        **known,
    }


def _digest(source: Path) -> str:
    """The snapshot's fingerprint: every sheet of a schematic, not only the first."""
    files = sorted(source.parent.rglob(f"*{source.suffix}"))
    return fingerprint(b"\0".join(p.name.encode() + b"\0" + p.read_bytes() for p in files))


def export_design_drawings(
    project_path: str,
    drawing: Annotated[
        Literal["schematic", "board"], Field(description="Which file of the design to draw.")
    ] = "schematic",
    fingerprint_only: Annotated[
        bool, Field(description="Answer with the saved files' fingerprint alone, no drawing.")
    ] = False,
) -> dict[str, Any]:
    project = _project_file(project_path)
    filename = f"{project.stem}-{drawing}-drawings.pdf"
    board = project.with_suffix(".kicad_pcb")
    if drawing == "board" and not board.exists() and not board.is_symlink():
        return _result(filename, drawing, NO_BOARD_REASON, absent=True)
    cli, reason = _cli_or_reason()
    if cli is None and not fingerprint_only:
        return _result(filename, drawing, reason)
    snapshot = (
        _board_snapshot(board)
        if drawing == "board"
        else _schematic_snapshot(_find_schematic(project))
    )
    with snapshot as source:
        digest = _digest(source)
        if cli is None or fingerprint_only:
            return _result(filename, drawing, None, fingerprint=digest)
        exports = _Exports(cli, source)
        pdf, known = _board(exports) if drawing == "board" else _schematic(exports)
    if pdf is None or not pdf.startswith(b"%PDF-") or len(pdf) > MAX_DRAWINGS_BYTES:
        return _result(filename, drawing, DRAWINGS_FAILED_REASON, fingerprint=digest)
    return _result(
        filename,
        drawing,
        None,
        bytes=len(pdf),
        artifact_path=publish_artifact(filename, pdf),
        fingerprint=digest,
        facts=known,
        missing=exports.missing,
    )
