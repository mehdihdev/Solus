"""The curated tool roster the Solus kicad server registers (SOLUSDEV-100 T1b).

Single Python-side statement of what `allowlist.yaml` (the human-ratified
source of truth for the cloud gate) exposes. The registration shim registers
EXACTLY `READ_ROSTER`; everything else upstream defines is never registered —
dead in-process, not merely hidden.

Draft-name mapping (spec draft -> upstream reality, recorded in PROVENANCE):
    list_projects         -> list_projects           (exact)
    get_project_summary   -> get_project_structure
    extract_netlist       -> extract_project_netlist
    get_schematic_summary -> analyze_schematic_connections
    analyze_bom           -> analyze_bom             (exact)
    export_netlist        -> Solus-authored (solus/netlist_export.py); upstream
                             has no single-shot netlist FILE export tool.

Composed-name discipline: every `kicad.{name}` fits the 128-char bound
(`packages/api/src/solus_api/bridge/allowlist.py::COMPOSED_NAME_MAX`).
"""

# Upstream-defined tools the allowlist exposes, registered verbatim by name.
EXPOSED_UPSTREAM_TOOLS: frozenset[str] = frozenset(
    {
        "list_projects",
        "get_project_structure",
        "extract_project_netlist",
        "analyze_schematic_connections",
        "analyze_bom",
    }
)

# Solus-authored tools this overlay adds. `export_spice_netlist` (SOLUSDEV-321 P4-T3,
# solus/spice_export.py) and `export_schematic_pdf` / `export_board_pdf` (SOLUSDEV-321 P5,
# solus/pdf_export.py) widen an existing allowlist: drafted in-branch and flagged for the
# humans to ratify (integrations/mcp/CLAUDE.md rule 2). The PCB layout tools (SOLUSDEV-330: the
# five board writes in WRITE_ROSTER plus `check_board_drc` and `render_board`) were approved in
# chat 2026-11-30; `get_board_geometry` was approved in chat 2026-12-01 and
# `export_board_glb` in chat 2026-12-02 (SOLUSDEV-330). `simulate_circuit` was approved in chat
# 2026-12-23 (SOLUSDEV-341, ADR-048) and `export_design_drawings` in chat 2026-12-26 (ADR-049).
SOLUS_AUTHORED_TOOLS: frozenset[str] = frozenset(
    {
        "export_netlist",
        "get_symbol_definition",
        "get_schematic_geometry",
        "check_erc",
        "export_spice_netlist",
        "export_schematic_pdf",
        "export_board_pdf",
        "check_board_drc",
        "render_board",
        "export_board_glb",
        "get_board_geometry",
        "simulate_circuit",
        "export_design_drawings",
    }
)

# What the running server actually registers.
READ_ROSTER: frozenset[str] = EXPOSED_UPSTREAM_TOOLS | SOLUS_AUTHORED_TOOLS

# Solus-authored write tools (T2b). Allowlisted from day one (so no later MR
# widened an existing allowlist - integrations/mcp/CLAUDE.md rule 2); each
# carries requires_confirmation: true in allowlist.yaml.
WRITE_ROSTER: frozenset[str] = frozenset(
    {
        "set_symbol_property",
        "create_schematic",
        "add_symbol",
        "add_wire",
        "add_net_label",
        "mark_no_connect",
        "sync_board_from_schematic",
        "set_board_outline",
        "place_footprints",
        "add_tracks",
        "add_zone",
    }
)

# The full registered surface: reads + confirmation-gated writes.
FULL_ROSTER: frozenset[str] = READ_ROSTER | WRITE_ROSTER
