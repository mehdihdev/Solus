"""Wire the allowlisted roster onto a server instance (SOLUSDEV-100 T1b).

Only the upstream tool modules that CONTAIN allowlisted tools are ever
invoked, and each runs against the TrimmingRegistrar so its non-allowlisted
siblings are never registered. Upstream modules never touched here (their
tools are dead by omission): analysis_tools, export_tools (thumbnails via
kicad-cli), drc_tools, pattern_tools, validation_tools, and every upstream
resource/prompt registration. Tested by tests/test_overlay_tool_trimming.py.
"""

from typing import Any, cast

from solus.development.board_render import register_board_render
from solus.development_registration import register_development_tools
from solus.netlist_export import register_export_tools
from solus.netlist_reads import register_netlist_reads
from solus.pdf_export import register_pdf_export
from solus.project_discovery import register_project_discovery
from solus.roster import FULL_ROSTER
from solus.spice_export import register_spice_export
from solus.trimming import SupportsToolDecorator, TrimmingRegistrar
from solus.write.set_symbol_property import register_write_tools


class _Without:
    """Pass upstream registrations through, dropping the named ones."""

    def __init__(self, registrar: TrimmingRegistrar, *names: str) -> None:
        self._registrar = registrar
        self._names = frozenset(names)

    def tool(self, *args: Any, **kwargs: Any) -> Any:
        def decorator(fn: Any) -> Any:
            if fn.__name__ in self._names:
                return fn
            return self._registrar.tool(*args, **kwargs)(fn)

        return decorator


def register_allowlisted_tools(mcp: SupportsToolDecorator) -> TrimmingRegistrar:
    """Register exactly FULL_ROSTER on `mcp`; returns the registrar so callers
    can audit what was registered vs. blocked."""
    registrar = TrimmingRegistrar(mcp, allowed=FULL_ROSTER)

    # Imported lazily: upstream lives on sys.path only after the entry
    # module's bootstrap (or the test scaffolding) has run.
    from kicad_mcp.tools.bom_tools import register_bom_tools
    from kicad_mcp.tools.project_tools import register_project_tools

    # Upstream's register functions annotate their parameter as FastMCP, but
    # only use the @mcp.tool() decorator surface — exactly what the registrar
    # duck-types (SupportsToolDecorator). The trim depends on NOT being a real
    # FastMCP, so the mismatch is intentional, not incidental.
    shim = cast(Any, registrar)
    # Upstream's list_projects walks paths outside the workspace; the
    # workspace-scoped Solus implementation replaces it under the same name.
    register_project_tools(_Without(registrar, "list_projects"))
    register_project_discovery(registrar)
    register_netlist_reads(registrar)
    register_bom_tools(shim)
    register_export_tools(registrar)
    register_spice_export(registrar)
    register_pdf_export(registrar)
    register_board_render(registrar)
    register_write_tools(registrar)
    register_development_tools(registrar)

    if set(registrar.registered) != FULL_ROSTER:
        missing = FULL_ROSTER - set(registrar.registered)
        raise RuntimeError(
            "upstream no longer provides the allowlisted roster "
            f"(missing: {sorted(missing)}) — re-vendor review required"
        )
    return registrar
