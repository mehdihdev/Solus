"""The error text a strict tool refusal carries: `<stable code>: <fixed explanation>`.

FastMCP turns the raised ValueError into `isError`, the companion forwards the
text, and SOL reads it — a bare code left the model guessing at the cause. The
explanations are fixed strings: never paths or design contents.
"""

from solus.development.models import NO_BOARD_FINGERPRINT

REFUSAL_EXPLANATIONS = {
    "already_exists": "the target already exists; nothing was written",
    "ambiguous_target": "the reference, pin or pad is not unique in the design or library",
    "cli_failed": "the installed kicad-cli failed to run the check",
    "courtyards_overlap": "these two parts would sit in each other's courtyard, which fails the "
    "design rules check; no part was moved. Place them at least that much further apart",
    "file_too_large": "the file exceeds the size limit this tool will read",
    "guard_failed": "the file could not be read or written safely; nothing was changed",
    "invalid_arguments": "the arguments do not match the tool's schema",
    "invalid_drc_report": "kicad-cli produced a DRC report this tool cannot read",
    "invalid_erc_report": "kicad-cli produced an ERC report this tool cannot read",
    "invalid_geometry": "the coordinates, wire route or track route are not valid for placement",
    "library_unavailable": "that symbol or footprint was not found in the installed KiCad "
    "libraries",
    "live_preview_required": "the sheet or board is open in KiCad but this change was not "
    "previewed as a live KiCad edit (or that preview expired); preview it again so the "
    "approval shows that KiCad will save and reload the sheet or board",
    "mutation_unverified": "the written file did not match the planned change; it was rolled back",
    "open_in_editor": "the schematic or board is open in KiCad's Schematic Editor or PCB Editor, "
    "which would overwrite this change on its next save; ask the user to close that window in "
    "KiCad (the project window can stay open), then retry",
    "no_board": "there is no board file at that path yet. Do not write one by hand: call "
    "sync_board_from_schematic with this board_path and expected_fingerprint "
    f"{NO_BOARD_FINGERPRINT}, which creates the board and adds the schematic's footprints",
    "not_found": "the referenced symbol, pin, wire, pad or net was not found in the design",
    "path_escapes_workspace": "the path is outside the linked project workspace",
    "property_not_found": "the symbol has no property with that name",
    "reference_not_found": "no symbol or footprint with that reference exists in the design",
    "route_blocked": "this route touches another net's copper, or has no clear path; none of the "
    "routes was written. Leave waypoints out so a clear path is found. If there still is none, "
    "move or turn the parts so their pads face each other, or give them more room, and route "
    "again",
    "search_too_long": "no clear path was found in the time allowed; no route was written. Route "
    "fewer nets in one call, or move the parts further apart",
    "stale_plan": "the design or library changed since it was read; read it again and retry",
    "track_too_thin": "the board's design rules allow no thinner track; no route was written. "
    "Use at least that width, or leave width_mm out",
    "unsupported_board_version": "the board file is older than KiCad 10's format; open it in "
    "KiCad 10 and save it, then retry",
    "unsupported_symbol": "the symbol or schematic uses a construct this tool cannot edit "
    "safely (multi-unit symbol, or an embedded definition that differs from the installed library)",
    "unsupported_value": "an argument has an unsupported value or format",
}


def refusal_message(reason: str, detail: str = "") -> str:
    explanation = REFUSAL_EXPLANATIONS.get(reason)
    if explanation and detail:
        explanation = f"{detail}: {explanation}"
    return f"{reason}: {explanation}" if explanation else reason
