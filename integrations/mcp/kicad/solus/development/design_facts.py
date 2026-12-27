"""What a design report states about a design, read from KiCad's own exports and the saved files.

Every reader is pure (text in, plain values out), bounded, and leaves a fact it cannot read as
None or out of the list: a report prints a missing fact as not set and never guesses one.
"""

import csv
import io
import json
import re
from typing import Any

from solus.development.board_model import outline_bounds
from solus.development.board_structural import board_document
from solus.development.models import DevelopmentError
from solus.development.structural import children, document, head
from solus.write.sexpr import Node

MAX_TEXT = 160
#: One row's references: a design can hold hundreds of one capacitor.
MAX_REFERENCES = 4000
MAX_ROWS = 500
MAX_HOLES = 2000
#: How far KiCad's stated size may sit from the corners read off the outline (mm): farther, the
#: outline has curves the corners do not show, and positions are left absolute.
OUTLINE_SLACK_MM = 0.2

#: The spellings of a manufacturer's name and part number seen in KiCad projects.
MANUFACTURER_FIELDS = ("Manufacturer", "MANUFACTURER", "Manufacturer_Name", "Mfr", "MFR")
PART_NUMBER_FIELDS = (
    "MPN",
    "Manufacturer Part Number",
    "Manufacturer_Part_Number",
    "Mfr Part",
    "Mfr. Part",
    "Part Number",
)
BOM_FIELDS = (
    "Reference",
    "Value",
    "Footprint",
    "${QUANTITY}",
    "${DNP}",
    *MANUFACTURER_FIELDS,
    *PART_NUMBER_FIELDS,
)

_NUMBER = re.compile(r"\s*(-?\d+(?:\.\d+)?)\s*(mm)?")
_TOOL = re.compile(r"T(\d+)C(\d+(?:\.\d+)?)$")
_PICK = re.compile(r"T(\d+)$")
_AT = r"X(-?\d+(?:\.\d+)?)Y(-?\d+(?:\.\d+)?)"
_HIT = re.compile(rf"{_AT}(?:G85{_AT})?$")
_APERTURE = re.compile(r"; #@! TA\.AperFunction,(Plated|NonPlated),\w+,(\w+)")


def text(raw: Any) -> str | None:
    """Printable, trimmed, bounded; None when nothing is left."""
    if not isinstance(raw, str):
        return None
    kept = "".join(c if c.isprintable() else " " for c in raw[: MAX_TEXT * 4]).strip()
    return kept[:MAX_TEXT] or None


def _number(raw: Any) -> float | None:
    found = _NUMBER.match(raw) if isinstance(raw, str) else None
    return round(float(found[1]), 4) if found else None


def _leaf(node: Node, name: str) -> str | None:
    found = children(node, name)
    return text(found[0].children[1].value) if found and len(found[0].children) > 1 else None


def title_block(root: Node) -> dict[str, str | None]:
    blocks = children(root, "title_block")
    names = {"title": "title", "revision": "rev", "date": "date", "company": "company"}
    return {name: _leaf(blocks[0], token) if blocks else None for name, token in names.items()}


def schematic_title(data: bytes) -> dict[str, str | None]:
    return title_block(document(data))


def parts_list(exported: str) -> tuple[list[dict[str, Any]], bool]:
    """KiCad's own bill of materials, one row per group of like parts; True when any was cut."""
    rows: list[dict[str, Any]] = []
    cut = False
    for row in csv.DictReader(io.StringIO(exported)):
        if len(rows) == MAX_ROWS:
            return rows, True
        references, shortened = _references(row.get("Reference"))
        cut = cut or shortened
        quantity = row.get("${QUANTITY}") or row.get("QUANTITY") or ""
        rows.append(
            {
                "references": references,
                "quantity": int(quantity) if quantity.isdigit() else None,
                "value": text(row.get("Value")),
                "footprint": text(row.get("Footprint")),
                "not_fitted": bool(text(row.get("${DNP}") or row.get("DNP"))),
                "manufacturer": _first(row, MANUFACTURER_FIELDS),
                "part_number": _first(row, PART_NUMBER_FIELDS),
            }
        )
    return rows, cut


def _references(raw: Any) -> tuple[str, bool]:
    """`C1, C2`, and whether some were left out: whole references only."""
    listed = [kept for part in str(raw or "").split(",") if (kept := text(part))]
    found = ", ".join(listed)
    if len(found) <= MAX_REFERENCES:
        return found, False
    return found[:MAX_REFERENCES].rpartition(", ")[0], True


def _first(row: dict[str, Any], names: tuple[str, ...]) -> str | None:
    return next((kept for name in names if (kept := text(row.get(name)))), None)


def board_numbers(exported: bytes) -> dict[str, float | None]:
    body = json.loads(exported)
    board = body.get("board") if isinstance(body, dict) else None
    if not isinstance(board, dict):
        raise DevelopmentError("guard_failed")
    names = {
        "width_mm": "width",
        "height_mm": "height",
        "thickness_mm": "board_thickness",
        "narrowest_track_mm": "min_track_width",
        "smallest_clearance_mm": "min_track_clearance",
        "smallest_drill_mm": "min_drill_diameter",
    }
    # KiCad states 0 where the board has none of a thing: that is no measurement.
    return {name: _number(board.get(key)) or None for name, key in names.items()}


def holes(drill_file: str) -> tuple[list[dict[str, Any]], bool]:
    """Every hit of an Excellon file KiCad wrote (metric, absolute, y up): tool by tool."""
    tools: dict[str, dict[str, Any]] = {}
    plated: bool | None = None
    used_for: str | None = None
    current: dict[str, Any] | None = None
    count = 0
    for raw in drill_file.splitlines():
        line = raw.strip()
        if found := _APERTURE.match(line):
            plated, used_for = found[1] == "Plated", found[2]
        elif found := _TOOL.match(line):
            tools[found[1]] = {
                "diameter_mm": float(found[2]),
                "plated": plated,
                "used_for": {"ViaDrill": "via", "ComponentDrill": "part"}.get(used_for or ""),
                "hits": [],
            }
        elif found := _PICK.match(line):
            current = tools.get(found[1])
        elif current is not None and (found := _HIT.match(line)):
            if count == MAX_HOLES:
                return list(tools.values()), True
            count += 1
            at = [float(number) for number in found.groups() if number]
            current["hits"].append([-n if i % 2 else n for i, n in enumerate(at)])
    return [tool for tool in tools.values() if tool["hits"]], False


def placements(exported: str) -> tuple[list[dict[str, Any]], bool]:
    rows: list[dict[str, Any]] = []
    for row in csv.DictReader(io.StringIO(exported)):
        if len(rows) == MAX_ROWS:
            return rows, True
        x, y, turn = (_number(row.get(key)) for key in ("PosX", "PosY", "Rot"))
        if x is None or y is None:
            continue
        rows.append(
            {
                "reference": text(row.get("Ref")),
                "value": text(row.get("Val")),
                "x_mm": x,
                "y_mm": -y + 0.0,
                "rotation_deg": turn,
                "side": "bottom" if row.get("Side") == "bottom" else "top",
            }
        )
    return rows, False


def corner(data: bytes, size: dict[str, float | None]) -> list[float] | None:
    """The outline's lower-left corner [x, y] (y down), when its corners tell its whole size."""
    bounds, width, height = outline_bounds(data), size.get("width_mm"), size.get("height_mm")
    if bounds is None or width is None or height is None:
        return None
    left, top, right, bottom = bounds
    if max(abs(right - left - width), abs(bottom - top - height)) > OUTLINE_SLACK_MM:
        return None
    return [round(left, 4), round(bottom, 4)]


def build(data: bytes) -> dict[str, Any]:
    """The layers and finish the board file states. A board nobody gave a stackup states none."""
    root = board_document(data)
    copper = [
        node.children[1].value
        for table in children(root, "layers")
        for node in table.children
        if len(node.children) > 1 and str(node.children[1].value).endswith(".Cu")
    ]
    setups = children(root, "setup")
    stacks = children(setups[0], "stackup") if setups else []
    layers = [_stack_layer(node) for node in children(stacks[0], "layer")] if stacks else []
    return {
        "copper_layers": len(copper),
        "stackup": layers[:64],
        "finish": _leaf(stacks[0], "copper_finish") if stacks else None,
        "title_block": title_block(root),
    }


def _stack_layer(node: Node) -> dict[str, Any]:
    return {
        "name": text(node.children[1].value) if len(node.children) > 1 else None,
        "type": _leaf(node, "type"),
        "thickness_mm": _number(_leaf(node, "thickness")),
        "material": _leaf(node, "material"),
        "color": _leaf(node, "color"),
    }


def on_large_paper(data: bytes) -> bytes:
    """The private board copy on KiCad's largest sheet: a drawing is plotted at its place on the
    sheet, and one outside it would be cut off."""
    papers = [node for node in board_document(data).children if head(node) == "paper"]
    if len(papers) != 1:
        raise DevelopmentError("guard_failed")
    return data[: papers[0].start] + b'(paper "A0")' + data[papers[0].end :]
