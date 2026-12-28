"""Register only the owned schematic operations, with protocol-level refusals."""

import os
from collections.abc import Callable
from functools import wraps
from pathlib import PurePosixPath
from typing import Any

from solus.development.models import NO_BOARD_FINGERPRINT, DevelopmentError
from solus.refusals import refusal_message
from solus.trimming import SupportsToolDecorator

DESCRIPTIONS = {
    "get_symbol_definition": "Read an installed library symbol's actual pins and fingerprint. "
    "When that library lacks the symbol, found is false and installed_as lists where it is. "
    "Use its exact library_id and library_fingerprint when proposing placement.",
    "get_schematic_geometry": "Read schematic symbols, transformed pin positions, wires, labels "
    "and the current file fingerprint. Read before proposing a schematic change.",
    "check_erc": "Run the installed KiCad electrical rules checker on a saved schematic. "
    "Returns actual findings; unavailable checks never count as passing.",
    "create_schematic": "Create one new standalone schematic sheet. Requires the target to be "
    "absent and explicit approval. Makes the folder and the KiCad "
    "project file it goes with when they are missing. "
    "dry_run shows the exact proposed sheet without writing.",
    "add_symbol": "Place one real installed library symbol in a schematic. Read the library and "
    "schematic first; supply both fingerprints. "
    'at is {"x_mm":101.6,"y_mm":50.8} (0-1000 mm sheet coordinates, each a multiple of '
    "1.27 so pins land on KiCad's connection grid); rotation_deg is 0, 90, 180 or 270. "
    "References of power: symbols start with # (#PWR01, #FLG01). "
    "Requires approval; dry_run writes nothing.",
    "add_wire": "Connect two observed pins or existing wire endpoints with an orthogonal wire. "
    'Each start/end is {"pin":{"reference":"R1","pin_number":"1"}} or '
    '{"wire_uuid":"observed UUID","endpoint":0}; endpoint is integer 0 or 1. '
    'pin_number must be a string. Optional via is [{"x_mm":100.0,"y_mm":50.0}]. '
    "Use the current schematic fingerprint. Requires approval; dry_run writes nothing.",
    "add_net_label": "Add a net label at an observed pin or wire endpoint. Use the current file "
    'fingerprint. anchor is {"pin":{"reference":"R1","pin_number":"1"}} or '
    '{"wire_uuid":"observed UUID","endpoint":0}; endpoint is integer 0 or 1 and '
    "pin_number must be a string. On a pin the label points away from its symbol; "
    "rotation_deg sets the direction only at a wire endpoint. "
    "Requires approval; dry_run writes nothing.",
    "mark_no_connect": "Mark one intentionally unused observed pin as not connected. Refuses "
    'connected pins. pin is {"reference":"R1","pin_number":"1"}; pin_number must be '
    "a string. Requires the current file fingerprint and approval; dry_run writes nothing.",
    "sync_board_from_schematic": "Add a real library footprint to the board for each schematic "
    "symbol that has a Footprint field and is not on the board yet, with pad nets from the "
    "schematic (unconnected pads get none). Add-only: existing footprints are never changed. New "
    "parts are staged in a row below the board outline, at most 20 per call (the result's "
    "remaining count says how many are left; call again). Takes board_path, schematic_path and "
    "the board's current fingerprint. It also creates the board when there is no file yet: "
    f"expected_fingerprint is then {NO_BOARD_FINGERPRINT}; never write a board file by hand. "
    "Requires approval; dry_run writes nothing.",
    "set_board_outline": "Draw the board outline as one Edge.Cuts rectangle plus 0-4 M2 mounting "
    "holes (MountingHole:MountingHole_2.2mm_M2, references H1...). "
    'origin is {"x_mm":100,"y_mm":84} (top-left corner, 0-1000 mm); width_mm and height_mm are '
    'the size; mounting_holes is [{"x_mm":2,"y_mm":2}] with each hole relative to origin and at '
    "least 1.1 mm inside every edge. Refuses a board that already has an outline. "
    "Requires the board's current fingerprint and approval; dry_run writes nothing.",
    "place_footprints": "Move, rotate and flip existing footprints, at most 20 per call. "
    'placements is [{"reference":"J1","x_mm":116,"y_mm":88,"rotation_deg":0,"side":"back"}]: '
    "x_mm/y_mm is the footprint origin in board mm (0-1000), rotation_deg is 0, 90, 180 or 270 "
    'as KiCad stores it, side is "front" or "back" (back is KiCad\'s exact flip). Reference, '
    "value, nets and pad identities are kept. Parts whose courtyards would overlap are refused, "
    "naming the two. Requires the board's current fingerprint and approval; dry_run "
    "writes nothing.",
    "add_tracks": "Route copper between two pads of the same net, at most 20 routes per call. "
    "Leave waypoints out and a clear path is found around the other nets, with vias if needed: "
    "send every connection of the board in one call, ground included, once the parts are placed "
    "and before add_zone. A track cannot be removed here, so a call with any route that touches "
    "another net or finds no path is refused whole, naming it. "
    'routes is [{"start":{"reference":"J1","pad":"1"},"end":{"reference":"J2","pad":"1"},'
    '"waypoints":[{"x_mm":112.5,"y_mm":96,"via":false}],"width_mm":0.2}]. pad must be a '
    "string. Every segment (pad centre to first waypoint, between waypoints, last waypoint to "
    'end pad) must be horizontal, vertical or exactly 45 degrees. A waypoint with "via":true '
    "places a 0.6/0.3 mm via and switches F.Cu/B.Cu there. The route starts on the start pad's "
    'copper layer (optional "layer":"F.Cu"|"B.Cu" for through-hole pads) and must end on a '
    "layer the end pad has. width_mm is 0.1-2.0 but not under the "
    "project's own minimum (0.2 unless it sets another), default 0.2. Requires the board's current "
    "fingerprint and approval; dry_run writes nothing.",
    "add_zone": 'Pour copper on one layer. net is an existing net name; layer is "F.Cu" or '
    '"B.Cu". The zone covers the board outline inset 0.5 mm (clearance 0.25 mm, minimum width '
    "0.2 mm, thermal reliefs) and is filled with kicad-cli when available. "
    "Each pad of the net on the other side "
    "gets a short track and a via down to it where there is room, so route first. Needs an "
    "outline. "
    "Requires the board's current fingerprint and approval; dry_run writes nothing.",
    "get_board_geometry": "Read a saved board: its current fingerprint (use it as "
    "expected_fingerprint for the next board write), outline bounds {origin, width_mm, "
    "height_mm} or null, each footprint's reference, library_id, side, at {x_mm, y_mm, "
    "rotation_deg} and pads [{number, net or null, layers, x_mm, y_mm, size_mm}], plus tracks, "
    "vias and zones (net, layer, filled). Pad x_mm/y_mm are absolute board coordinates of the "
    "pad centre, usable directly as add_tracks waypoints. Optional reference limits it to one "
    "footprint. Output is bounded (300 pads, 300 tracks); truncated and truncated_lists say "
    "what was cut.",
    "render_board": "Render the KiCad project's saved board as a high-quality isometric 3D "
    "picture (PNG). project_path is the project's .kicad_pro. Zones are refilled on a private "
    "copy and only models from KiCad's own 3D library are drawn; the design is never written. "
    "view (isometric, top or bottom) draws it plain on a clear background, for a page. "
    "Publishes the image (at most 2 MiB) as this call's artifact. Without a native kicad-cli, "
    "or without a board, the result carries degraded: true and a reason, with no artifact.",
    "export_board_glb": "Export the KiCad project's saved board as a binary glTF (GLB) 3D model "
    "for an orbit viewer. project_path is the project's .kicad_pro. Zones are refilled on a "
    "private copy and only models from KiCad's own 3D library are included; the design is never "
    "written. Publishes the model (at most 8 MiB) as this call's artifact. Without a native "
    "kicad-cli, or without a board, the result carries degraded: true and a reason, with no "
    "artifact.",
    "export_design_drawings": "Export the KiCad project's saved schematic or board as one PDF of "
    "vector drawings, with the facts a design report states (title block, parts list, size, holes, "
    "part positions, layers). project_path is the project's .kicad_pro. Works on a private copy; "
    "the design is never written. Publishes the PDF (at most 4 MiB) as this call's artifact. "
    "Without a native kicad-cli, or without a board, the result carries degraded: true and a "
    "reason, with no artifact.",
    "simulate_circuit": "Simulate the saved schematic on this machine (LTspice, or KiCad's "
    "ngspice) and test it against limits. State the whole bench early; parts not drawn yet are "
    "listed in waiting_for. Every later edit of the design runs it again and returns simulation. "
    "Omit bench to reuse the last one. include_board adds routed copper; include_trace returns "
    "waveforms. not_simulated is never a pass. Never writes the design.",
    "check_board_drc": "Run KiCad's design rules check on a saved board (zones refilled on a "
    "private copy; schematic parity when the project has a schematic). Returns error, warning, "
    "unconnected and parity counts, a bounded violation list and the board's current "
    "fingerprint. Unavailable checks never count as passing.",
}


_PATH_KEYS = ("schematic_path", "board_path")


def _workspace_relative(value: Any) -> Any:
    """An absolute schematic or board path inside the workspace, as the relative path the
    tools take. Lexical only: anything else passes through unchanged, so the
    tools' own confinement still refuses it."""
    raw = os.environ.get("SOLUS_MCP_WORKSPACE", "")
    if not isinstance(value, str) or not value.startswith("/") or not raw:
        return value
    path = PurePosixPath(value)
    if ".." in path.parts:
        return value
    for root in {PurePosixPath(raw), PurePosixPath(os.path.realpath(raw))}:
        if path.is_relative_to(root) and path != root:
            return path.relative_to(root).as_posix()
    return value


def _guard(
    function: Callable[..., dict[str, Any]], path_keys: tuple[str, ...] = _PATH_KEYS
) -> Callable[..., dict[str, Any]]:
    @wraps(function)
    def guarded(**kwargs: Any) -> dict[str, Any]:
        for key in path_keys:
            if key in kwargs:
                kwargs[key] = _workspace_relative(kwargs[key])
        try:
            return function(**kwargs)
        except DevelopmentError as exc:
            # FastMCP turns exceptions into isError, which the companion maps to
            # a failed ToolResult. A plain refusal dict would look successful.
            raise ValueError(refusal_message(exc.reason, exc.detail)) from None
        except (OSError, RecursionError, ValueError, IndexError, KeyError, TypeError):
            # Never let a raw exception message (it can quote design text) reach the model.
            raise ValueError(refusal_message("guard_failed")) from None

    guarded_metadata: Any = guarded
    guarded_metadata._solus_strict_refusals = True
    return guarded


def register_development_tools(mcp: SupportsToolDecorator) -> None:
    from solus.development.board_drc import check_board_drc
    from solus.development.board_geometry import get_board_geometry
    from solus.development.board_glb import export_board_glb_impl
    from solus.development.board_outline import set_board_outline
    from solus.development.board_place import place_footprints
    from solus.development.board_render import View, render_board_impl
    from solus.development.board_sync import sync_board_from_schematic
    from solus.development.board_tracks import add_tracks
    from solus.development.board_zone import add_zone
    from solus.development.design_drawings import export_design_drawings
    from solus.development.erc import check_erc
    from solus.development.schematic import (
        add_symbol,
        create_schematic,
        get_schematic_geometry,
        get_symbol_definition,
    )
    from solus.development.wiring import add_net_label, add_wire, mark_no_connect
    from solus.simulation.tool import simulate_circuit

    def render_board(project_path: str, view: View | None = None) -> dict[str, Any]:
        return render_board_impl(project_path, view)

    # The render takes the project's absolute .kicad_pro path as given (confined by the registrar).
    mcp.tool(description=DESCRIPTIONS["render_board"])(_guard(render_board, path_keys=()))

    def export_board_glb(project_path: str) -> dict[str, Any]:
        return export_board_glb_impl(project_path)

    mcp.tool(description=DESCRIPTIONS["export_board_glb"])(_guard(export_board_glb, path_keys=()))

    drawings = _guard(export_design_drawings, path_keys=())
    mcp.tool(description=DESCRIPTIONS["export_design_drawings"])(drawings)

    for function in (
        get_symbol_definition,
        get_schematic_geometry,
        check_erc,
        create_schematic,
        add_symbol,
        add_wire,
        add_net_label,
        mark_no_connect,
        sync_board_from_schematic,
        set_board_outline,
        place_footprints,
        add_tracks,
        add_zone,
        check_board_drc,
        get_board_geometry,
        simulate_circuit,
    ):
        mcp.tool(description=DESCRIPTIONS[function.__name__])(_guard(function))
