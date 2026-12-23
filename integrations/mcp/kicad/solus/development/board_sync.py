"""`sync_board_from_schematic`: add-only footprints with pad nets, staged below the board.

Connectivity comes from the installed kicad-cli's official netlist export of a private,
no-follow snapshot of the schematic (never from a hand parse). Footprints already on the board are
never changed or removed; the board is only ever added to. A project with no board file yet gets
KiCad's empty one, when the caller expects none (`NO_BOARD_FINGERPRINT`).
"""

from dataclasses import dataclass
from typing import Any
from xml.etree import ElementTree as ET  # noqa: S405 - DTD/entities refused before parsing

from solus.cli_detect import detect_kicad_cli
from solus.development import board_common
from solus.development.board_blank import BLANK_BOARD
from solus.development.board_common import natural_key, original_board
from solus.development.board_inputs import (
    MAX_BATCH,
    board_reference,
    coordinate,
    net_name,
    pad_number,
)
from solus.development.board_model import footprints, outline_bounds
from solus.development.board_structural import insert_board_nodes
from solus.development.commit import read_board_if_any, read_schematic
from solus.development.common import entity_uuid, finish, format_number, workspace
from solus.development.common import text as checked_text
from solus.development.footprint_library import FootprintDefinition
from solus.development.footprint_transform import check_embeddable, embed_footprint, pad_extent
from solus.development.models import NO_BOARD_FINGERPRINT, DevelopmentError
from solus.development.models import board_path as valid_board_path
from solus.development.models import schematic_path as valid_schematic_path
from solus.development.plan import MutationPlan
from solus.netlist_export import _cli_export, _schematic_snapshot

_MAX_XML = 32 * 1024 * 1024
_MAX_COMPONENTS = 1024
_MAX_PINS = 20_000
_UNCONNECTED = "unconnected-("  # KiCad's own net for a pin nothing connects to
STAGING_GAP_MM = 3.0
STAGING_MARGIN_MM = 6.0
STAGING_ROW_LIMIT_MM = 80.0
DEFAULT_ORIGIN = (20.0, 20.0)
_MAX_SKIPPED_ROWS = 6
_MAX_UNMATCHED_ROWS = 4
_MAX_UNMATCHED_SHOWN = 10
NO_FOOTPRINT = "no footprint assigned"
NOT_INSTALLED = "footprint not found in the installed libraries"
NOT_ANNOTATED = (
    "reference is not usable on a board (a letter first, then letters, digits or underscore)"
)
NOT_PLACEABLE = "footprint holds content this tool cannot place safely (for example a keepout zone)"


@dataclass(frozen=True)
class Component:
    footprint: str
    value: str
    fields: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class SchematicNetlist:
    components: dict[str, Component]
    pin_nets: dict[tuple[str, str], str]


def _text(node: ET.Element, tag: str) -> str:
    found = node.findall(tag)
    if len(found) > 1:
        raise DevelopmentError("ambiguous_target")
    return (found[0].text or "").strip() if found else ""


#: Symbol fields KiCad does not copy into a footprint as extra properties.
_NOT_COPIED = frozenset({"Reference", "Value", "Footprint"})
_EMPTY = "~"  # KiCad's spelling of an empty Datasheet/Description


def _fields(comp: ET.Element) -> tuple[tuple[str, str], ...]:
    found: dict[str, str] = {}
    for libsource in comp.findall("libsource"):
        found["Description"] = libsource.get("description") or ""
    for field in comp.findall("fields/field"):
        found[field.get("name") or ""] = (field.text or "").strip()
    return tuple(
        (name, text)
        for name, text in found.items()
        if name
        and name not in _NOT_COPIED
        and len(name) <= 64
        and len(text) <= 256
        and text not in ("", _EMPTY)
    )


def parse_kicadxml(data: bytes) -> SchematicNetlist:
    """Components (footprint, value) and each connected pin's net from a kicadxml netlist."""
    try:
        if len(data) > _MAX_XML:
            raise DevelopmentError("file_too_large")
        text = data.decode("utf-8")
        if "<!DOCTYPE" in text or "<!ENTITY" in text or "\x00" in text:
            raise DevelopmentError("guard_failed")
        root = ET.fromstring(text)  # noqa: S314 - size/UTF-8/DTD guard above
    except (UnicodeError, ET.ParseError) as exc:
        raise DevelopmentError("guard_failed") from exc
    if root.tag != "export":
        raise DevelopmentError("guard_failed")
    components: dict[str, Component] = {}
    for comp in root.findall("components/comp"):
        reference = comp.get("ref") or ""
        if not reference or len(reference) > 64 or reference in components:
            raise DevelopmentError("ambiguous_target")
        checked_text(reference, 64)  # a control character is refused with fixed text, never echoed
        components[reference] = Component(
            _text(comp, "footprint"), _text(comp, "value"), _fields(comp)
        )
        if len(components) > _MAX_COMPONENTS:
            raise DevelopmentError("file_too_large")
    return SchematicNetlist(components, _pin_nets(root, components))


def _pin_nets(root: ET.Element, components: dict[str, Component]) -> dict[tuple[str, str], str]:
    pins: dict[tuple[str, str], str] = {}
    seen: set[tuple[str, str]] = set()
    for net in root.findall("nets/net"):
        nodes = net.findall("node")
        name = net.get("name") or ""
        for node in nodes:
            key = (node.get("ref") or "", node.get("pin") or "")
            if key[0] not in components or not key[1] or key in seen:
                raise DevelopmentError("ambiguous_target")
            seen.add(key)
            if len(seen) > _MAX_PINS:
                raise DevelopmentError("file_too_large")
            pins[key] = net_name(name)
    return pins


def read_schematic_netlist(schematic: str) -> SchematicNetlist:
    """The schematic's official netlist; the tests replace this seam."""
    root = workspace()
    cli = detect_kicad_cli()
    if cli is None:
        raise DevelopmentError("cli_failed")
    with _schematic_snapshot(root / schematic) as snapshot:
        data = _cli_export(cli, snapshot, "sync.xml")
    if data is None:
        raise DevelopmentError("cli_failed")
    return parse_kicadxml(data)


def _staging_origin(original: bytes) -> tuple[float, float]:
    bounds = outline_bounds(original)
    if bounds is not None:
        return bounds[0], bounds[3] + STAGING_MARGIN_MM
    placed = footprints(original).values()
    if placed:
        return min(v.x_mm for v in placed), max(v.y_mm for v in placed) + 10.0
    return DEFAULT_ORIGIN


def _stage(
    definitions: list[FootprintDefinition], origin: tuple[float, float]
) -> list[tuple[float, float]]:
    """Footprint origins in tidy rows: each part's pads clear of the previous part's."""
    positions = []
    cursor_x, row_y, row_height = origin[0], origin[1], 0.0
    for definition in definitions:
        low_x, high_x, low_y, high_y = pad_extent(definition)
        if cursor_x > origin[0] and cursor_x - origin[0] > STAGING_ROW_LIMIT_MM:
            cursor_x, row_y, row_height = origin[0], row_y + row_height + STAGING_GAP_MM, 0.0
        positions.append((round(cursor_x - low_x, 4), round(row_y - low_y, 4)))
        cursor_x += (high_x - low_x) + STAGING_GAP_MM
        row_height = max(row_height, high_y - low_y)
    return positions


def _unmatched_pins(netlist: SchematicNetlist, reference: str, pads: list[str]) -> list[str]:
    """Connected schematic pins of `reference` the footprint has no pad for (safe-looking pin
    names only, so no free-form design text reaches a card)."""
    known = set(pads)
    found = []
    for ref, pin in sorted(netlist.pin_nets):
        if ref != reference or pin in known:
            continue
        try:
            found.append(pad_number(pin))
        except DevelopmentError:
            continue
    return found[:_MAX_UNMATCHED_SHOWN]


def _shown(reference: str) -> str:
    """A reference that is safe to show; anything else is a fixed placeholder (card labels and
    results carry no free-form design text)."""
    try:
        return board_reference(reference)
    except DevelopmentError:
        return "(unannotated)"


def _resolvable(
    reference: str, component: Component, taken: set[str]
) -> tuple[FootprintDefinition | None, str | None]:
    try:
        board_reference(reference)
    except DevelopmentError:
        return None, NOT_ANNOTATED
    if not component.footprint:
        return None, NO_FOOTPRINT
    try:
        definition = board_common.footprint_resolver().resolve(component.footprint)
        check_embeddable(definition)
    except DevelopmentError as exc:
        if exc.reason == "unsupported_symbol":
            return None, NOT_PLACEABLE
        if exc.reason != "library_unavailable":
            raise
        return None, NOT_INSTALLED
    return definition, None


def _board_to_fill(board_path: str, expected_fingerprint: str) -> tuple[str, bytes | None]:
    """The board to add to, or None for a project that has no board file yet."""
    path = valid_board_path(board_path)
    if (
        expected_fingerprint == NO_BOARD_FINGERPRINT
        and read_board_if_any(workspace(), path) is None
    ):
        return path, None
    return original_board(path, expected_fingerprint)


def sync_board_from_schematic(
    board_path: str,
    schematic_path: str,
    expected_fingerprint: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    path, existing = _board_to_fill(board_path, expected_fingerprint)
    original = BLANK_BOARD if existing is None else existing
    sheet = valid_schematic_path(schematic_path)
    read_schematic(workspace(), sheet)  # confined, no-follow existence check
    netlist = read_schematic_netlist(sheet)
    on_board = set(footprints(original))
    wanted = sorted(
        (r for r in netlist.components if not r.startswith("#") and r not in on_board),
        key=natural_key,
    )
    skipped: list[dict[str, str]] = []
    pending: list[tuple[str, Component, FootprintDefinition]] = []
    for reference in wanted:
        definition, reason = _resolvable(reference, netlist.components[reference], on_board)
        if definition is None:
            skipped.append({"reference": _shown(reference), "reason": str(reason)})
        else:
            pending.append((reference, netlist.components[reference], definition))
    batch, rest = pending[:MAX_BATCH], pending[MAX_BATCH:]
    operation = {"operation": "sync_board_from_schematic", "schematic_path": sheet,
                 "references": [reference for reference, _c, _d in batch]}  # fmt: skip
    positions = _stage([d for _r, _c, d in batch], _staging_origin(original))
    nodes, created, rows = [], [], []
    if existing is None:
        rows.append(
            {"label": "Create board", "before": None, "after": "two copper layers, no outline yet"}
        )
    unmatched: dict[str, list[str]] = {}
    for (reference, component, definition), (x, y) in zip(batch, positions, strict=True):
        nets = {
            number: netlist.pin_nets[(reference, number)]
            for number in dict.fromkeys(definition.pad_numbers)
            if (reference, number) in netlist.pin_nets
        }
        identity = entity_uuid(path, existing, operation, f"footprint:{reference}")
        value = component.value or None
        nodes.append(
            embed_footprint(
                definition,
                reference=reference,
                value=value,
                identity=identity,
                x_mm=coordinate(x),
                y_mm=coordinate(y),
                nets=nets,
                fields=dict(component.fields),
            )
        )
        connected = sum(
            1
            for number in definition.pad_numbers
            if number in nets and not nets[number].startswith(_UNCONNECTED)
        )
        created.append({"kind": "footprint", "reference": reference, "uuid": identity})
        missing = _unmatched_pins(netlist, reference, definition.pad_numbers)
        if missing:
            unmatched[reference] = missing
        rows.append(
            {
                "label": f"Add footprint {reference}",
                "before": None,
                "after": f"{definition.library_id} at ({format_number(x)}, {format_number(y)}) mm;"
                f" {connected} of {len(definition.pad_numbers)} pads connected",
            }
        )
    rows += [
        {"label": f"Skipped {s['reference']}", "before": None, "after": s["reason"]}
        for s in skipped[:_MAX_SKIPPED_ROWS]
    ]
    if len(skipped) > _MAX_SKIPPED_ROWS:
        extra = len(skipped) - _MAX_SKIPPED_ROWS
        rows.append({"label": "Skipped", "before": None, "after": f"{extra} more"})
    for reference, pins in list(unmatched.items())[:_MAX_UNMATCHED_ROWS]:
        rows.append(
            {
                "label": f"No matching pad {reference}",
                "before": None,
                "after": f"schematic pins {', '.join(pins)} have no pad on {reference}",
            }
        )
    if len(unmatched) > _MAX_UNMATCHED_ROWS:
        extra = len(unmatched) - _MAX_UNMATCHED_ROWS
        rows.append({"label": "No matching pad", "before": None, "after": f"{extra} more parts"})
    if rest:
        rows.append({"label": "Remaining", "before": None, "after": f"{len(rest)} more; run again"})
    proposed = insert_board_nodes(original, nodes) if nodes else original
    result = finish(MutationPlan.build(path, existing, proposed, operation, rows), dry_run, created)
    return {**result, "skipped": skipped, "remaining": len(rest), "unmatched_pins": unmatched}
