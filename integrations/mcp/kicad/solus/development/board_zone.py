"""`add_zone`: a copper pour covering the outline (inset), filled by kicad-cli on a private copy.

The fill is KiCad's own: the proposed zone node is spliced into a private copy of the board,
`kicad-cli pcb drc --refill-zones --save-board` fills it, and only that zone node (with its filled
polygons) is lifted back into the plan, so every other byte of the board is untouched. Without a
usable kicad-cli the unfilled zone is written and the preview says so.
"""

import os
from pathlib import Path
from typing import Any

from solus.development.board_common import original_board
from solus.development.board_inputs import net_name
from solus.development.board_model import footprints, outline_bounds
from solus.development.board_router import board_copper, board_grid, track, via, via_beside
from solus.development.board_snapshot import (
    private_directory,
    run_cli,
    usable_cli,
    write_snapshot,
)
from solus.development.board_structural import board_document, direct_uuid, insert_board_nodes
from solus.development.board_tracks import (
    DEFAULT_WIDTH_MM,
    minimum_width_mm,
    segment_node,
    via_node,
)
from solus.development.commit import read_project
from solus.development.common import entity_uuid, finish, format_number, quoted, workspace
from solus.development.models import DevelopmentError
from solus.development.plan import MutationPlan
from solus.development.structural import children, head, value
from solus.export_files import read_regular_at

ZONE_LAYERS = ("F.Cu", "B.Cu")
INSET_MM = 0.5
CLEARANCE_MM = 0.25
MIN_WIDTH_MM = 0.2
MIN_POUR_MM = 1.0
#: Vias one pour may add, one for each pad.
MAX_JOINS = 16
#: The call has 30 seconds in all, and the bench runs again after the write.
FILL_TIMEOUT_S = 12
MAX_FILLED_BYTES = 8 * 1024 * 1024
NOT_FILLED = "not filled: {why}; KiCad fills it when you press B in the PCB Editor"
FILLED = "filled by kicad-cli (the copper shown is KiCad's own fill)"


def _exists(root: Any, net: str, layer: str) -> bool:
    for zone in children(root, "zone"):
        nets = [value(n) for n in children(zone, "net")]
        layers = [value(n) for n in children(zone, "layer")]
        for many in children(zone, "layers"):
            layers += [str(item.value) for item in many.children[1:]]
        if net in nets and layer in layers:
            return True
    return False


def _unfilled(net: str, layer: str, box: tuple[float, float, float, float], uid: str) -> bytes:
    x0, y0, x1, y1 = (format_number(v) for v in box)
    head_ = f'(zone (net {quoted(net).decode()}) (layer "{layer}") (uuid "{uid}") (hatch edge 0.5)'
    return (
        f"{head_} (connect_pads (clearance {format_number(CLEARANCE_MM)}))"
        f" (min_thickness {format_number(MIN_WIDTH_MM)})"
        " (fill (thermal_gap 0.5) (thermal_bridge_width 0.5) (island_removal_mode 0))"
        f" (polygon (pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1}))))"
    ).encode()


def _joins(
    path: str, original: bytes, net: str, layer: str, operation: dict[str, Any]
) -> tuple[list[bytes], list[dict[str, Any]]]:
    """Vias from the net's pads on the other side down to this pour, each on a short track.

    Two pours that meet at one header pin are no ground plane, and KiCad reports the second as an
    isolated island."""
    pads = [
        pad
        for view in footprints(original).values()
        for pad in view.pads
        if pad.net == net and pad.copper_layers and layer not in pad.copper_layers
    ][:MAX_JOINS]
    nodes: list[bytes] = []
    created: list[dict[str, Any]] = []
    if not pads:
        return nodes, created
    try:
        copper = board_copper(original)
        grid = board_grid(original, copper)
    except DevelopmentError:  # a board too large to search is still poured, without the vias
        return nodes, created
    width = max(DEFAULT_WIDTH_MM, minimum_width_mm(path))
    for index, pad in enumerate(pads):
        try:
            points = via_beside(grid, copper, pad, width)
        except DevelopmentError:  # the search's budget is spent: keep what was found
            break
        if points is None:
            continue
        side = pad.copper_layers[0]
        for step, (a, b) in enumerate(zip(points, points[1:], strict=False)):
            uid = entity_uuid(path, original, operation, f"join{index}:segment{step}")
            nodes.append(segment_node(a, b, width, side, net, uid))
            created.append({"kind": "segment", "uuid": uid})
            copper.append(track(net, side, a, b, width))
        uid = entity_uuid(path, original, operation, f"join{index}:via")
        nodes.append(via_node(points[-1], net, uid))
        created.append({"kind": "via", "uuid": uid})
        copper.append(via(net, points[-1]))
    return nodes, created


def _filled_zone(
    cli: str, board: bytes, name: str, project: bytes | None, uid: str
) -> bytes | None:
    files = {name: board}
    if project is not None:
        files[name.removesuffix(".kicad_pcb") + ".kicad_pro"] = project
    with private_directory() as directory:
        write_snapshot(directory, files)
        argv = ["pcb", "drc", "--format", "json", "--refill-zones", "--save-board"]
        argv += ["--output", str(directory / "drc.json"), str(directory / name)]
        if not run_cli(cli, argv, FILL_TIMEOUT_S):
            return None
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            filled = read_regular_at(descriptor, name, MAX_FILLED_BYTES)
        except (OSError, DevelopmentError):
            return None
        finally:
            os.close(descriptor)
    return _lift(filled, uid)


def _lift(filled: bytes, uid: str) -> bytes | None:
    try:
        root = board_document(filled)
    except DevelopmentError:
        return None
    for node in root.children:
        if head(node) == "zone" and direct_uuid(node) == uid:
            if not children(node, "filled_polygon"):
                return None
            return filled[node.start : node.end]
    return None


def add_zone(
    board_path: str,
    expected_fingerprint: str,
    net: str,
    layer: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    path, original = original_board(board_path, expected_fingerprint)
    net = net_name(net)
    if layer not in ZONE_LAYERS:
        raise DevelopmentError("invalid_geometry")
    if net not in {p.net for v in footprints(original).values() for p in v.pads}:
        raise DevelopmentError("not_found")
    bounds = outline_bounds(original)
    if bounds is None:
        raise DevelopmentError("invalid_geometry")
    box = (
        round(bounds[0] + INSET_MM, 4),
        round(bounds[1] + INSET_MM, 4),
        round(bounds[2] - INSET_MM, 4),
        round(bounds[3] - INSET_MM, 4),
    )
    if box[2] - box[0] < MIN_POUR_MM or box[3] - box[1] < MIN_POUR_MM:
        raise DevelopmentError("invalid_geometry")
    if _exists(board_document(original), net, layer):
        raise DevelopmentError("already_exists")
    operation = {"operation": "add_zone", "net": net, "layer": layer}
    uid = entity_uuid(path, original, operation, "zone")
    node = _unfilled(net, layer, box, uid)
    joins, joined = _joins(path, original, net, layer, operation)
    cli = usable_cli()
    filled = None
    if cli is not None:
        project = read_project(
            workspace().resolve(), path.removesuffix(".kicad_pcb") + ".kicad_pro"
        )
        filled = _filled_zone(
            cli, insert_board_nodes(original, [*joins, node]), Path(path).name, project, uid
        )
    why = "kicad-cli is unavailable" if cli is None else "kicad-cli could not fill it"
    rows = [
        {
            "label": "Copper zone",
            "before": None,
            "after": f"{net} on {layer}, inside the outline by {format_number(INSET_MM)} mm, "
            f"clearance {format_number(CLEARANCE_MM)} mm, thermal reliefs",
        },
        {
            "label": "Zone fill",
            "before": None,
            "after": FILLED if filled else NOT_FILLED.format(why=why),
        },
    ]
    vias = sum(item["kind"] == "via" for item in joined)
    if vias:
        after = f"{vias}, beside the {net} pads on the other side, each on a short track"
        rows.append({"label": "Vias to the pour", "before": None, "after": after})
    proposed = insert_board_nodes(original, [*joins, filled or node])
    created = [{"kind": "zone", "uuid": uid}, *joined]
    return finish(MutationPlan.build(path, original, proposed, operation, rows), dry_run, created)
