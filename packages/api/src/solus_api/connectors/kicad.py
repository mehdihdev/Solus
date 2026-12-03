"""The KiCad connector (SOLUSDEV-100 / SOLUSDEV-252, SOLUS-EDA-01).

A KiCad source ingests up to two committed design inputs, both untrusted text
under the family's 8 MiB bound (CLAUDE.md §7; contract §2.1 invariant 4):

* `config["export"]` — a KiCad netlist in EITHER format, content-detected:
  the XML netlist (`--format kicadxml`) or the default S-expression `.net`
  (W0-08 §5.2). Identical field mapping either way, so the fingerprint
  channels (`part_number` from an MPN custom field, `schematic_symbol_name`
  from libsource, `datasheet_ref`) flow the same. A live `ExportAcquirer`
  (bridge/MCP export, SOLUSDEV-100 T4a) is tried first when injected and the
  family base falls back to the inline text on decline/failure
  (`EdaExportConnector._select_export`).
* `config["board"]` — a `.kicad_pcb` board file (§5.2a): footprints →
  components (no `schematic_symbol_name`, by design), pads → net memberships.
  Inline only in v1 — no live acquisition tool exists for it.

At least one must be present. With both, `kicad_reconcile` applies §5.2a: the
netlist is authoritative for identity and connectivity, the board corroborates
(layer), and every disagreement is a per-item `SyncError` — never merged
silently. A board-only source uses the board as its connectivity source.

A raw `.kicad_sch`/`.kicad_pro` — or a board handed in as the netlist and vice
versa — is refused with `export_format_unsupported` and guidance naming the
accepted routes (`kicad_formats`); a schematic is never half-parsed into a
components-only graph (§5.2). The change-detection hash covers both texts.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar, Final

from solus_api.connectors.contracts import (
    Capability,
    ConnectorError,
    SyncContext,
    SyncError,
    SyncResult,
)
from solus_api.connectors.eda import EdaExportConnector, Netlist, build_graph
from solus_api.connectors.export_common import content_sha as _content_sha
from solus_api.connectors.kicad_netlist import parse_kicad_netlist
from solus_api.connectors.kicad_pcb import parse_kicad_pcb
from solus_api.connectors.kicad_reconcile import mismatch_item, reconcile_kicad

#: The `SyncContext.config` key the `.kicad_pcb` board text arrives on (§5.2a).
BOARD_CONFIG_KEY: Final = "board"

_NO_INPUT_MESSAGE: Final = (
    "kicad: no design input — supply a netlist export on config['export'] (KiCad XML "
    "or S-expression; or via the live acquirer) and/or a .kicad_pcb board file on "
    "config['board']."
)


class KicadConnector(EdaExportConnector):
    """Committed-KiCad connector: netlist export and/or board file → the shared
    electrical graph (module docstring; contract §5.2/§5.2a)."""

    provider: ClassVar[str] = "kicad"
    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {Capability.CHANGE_SIGNAL, Capability.NETLIST, Capability.RENDER, Capability.STRUCTURE}
    )
    #: RENDER (SOLUSDEV-321 P5, R104): the companion tools that export a view as PDF, by view. Each
    #: is flagged `returns_image` in the fork's allowlist; SOL's renderer consumes its one uploaded
    #: artifact and rasterises the first page (`agent/vision/renderers.py`).
    render_tools: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            "sheet": "kicad.export_schematic_pdf",
            "board": "kicad.export_board_pdf",
            # SOLUSDEV-330: the finished board in 3D (a PNG, not a PDF)
            "board3d": "kicad.render_board",
        }
    )
    #: SOLUSDEV-330: the companion export that hands over the routed board as binary glTF for the
    #: desktop's orbit viewer; flagged `returns_model` in the fork's allowlist and read through
    #: `bridge.service.consume_tool_model` by the board model route.
    model_tool: ClassVar[str] = "kicad.export_board_glb"
    #: The two design inputs. `export` rides the family's acquisition chain;
    #: `board` is inline only (§5.2a). `project_path` (live acquisition of the
    #: netlist) enables the generic source-row project binding UI.
    config_fields: ClassVar[tuple[str, ...]] = ("export", BOARD_CONFIG_KEY, "project_path")

    def parse(self, text: str) -> Netlist:
        """The family's single-export entry point: the netlist (either format).

        NOT used by this connector's own `sync()`, which reads two inputs and
        reconciles them — this satisfies the `EdaExportConnector` contract and
        the family conformance suite. Anything needing the full KiCad behaviour
        must go through `sync()`, not here.
        """
        return parse_kicad_netlist(text)

    async def sync(self, ctx: SyncContext) -> SyncResult:
        netlist_text, board_text = await self._read_inputs(ctx)
        # Each parser's refusal propagates unchanged — a board handed in as the
        # netlist yields the "supply it as the board" guidance, and vice versa.
        netlist = parse_kicad_netlist(netlist_text) if netlist_text is not None else None
        board = parse_kicad_pcb(board_text) if board_text is not None else None
        entities, relations, errors = build_graph(reconcile_kicad(netlist, board))
        return SyncResult(
            entities=entities,
            relations=relations,
            cursor={"content_sha": _combined(netlist_text, board_text)},
            errors=[_relabel(error) for error in errors],
        )

    async def detect_changes(self, ctx: SyncContext) -> bool:
        # Re-parse-and-diff (W0-05 §7) over BOTH inputs (§5.2a). On any
        # acquisition failure, be safe and let a full sync decide.
        try:
            netlist_text, board_text = await self._read_inputs(ctx)
        except ConnectorError:
            return True
        return _combined(netlist_text, board_text) != ctx.cursor.get("content_sha")

    async def _read_inputs(self, ctx: SyncContext) -> tuple[str | None, str | None]:
        """`(netlist_text, board_text)` — the acquisition chain for the netlist,
        inline only for the board; raises `export_unavailable` when neither exists."""
        netlist_text = await self._select_export(ctx)
        board_text = self._inline_text(ctx, BOARD_CONFIG_KEY)
        if netlist_text is None and board_text is None:
            raise ConnectorError("export_unavailable", _NO_INPUT_MESSAGE)
        return netlist_text, board_text


def _combined(netlist_text: str | None, board_text: str | None) -> str:
    """The change-detection digest over BOTH inputs: each side is hashed first,
    so the halves are fixed-width and no byte can shift across the boundary
    (a literal separator cannot promise that — any separator character can
    appear inside a quoted string). An absent side is a stable empty digest."""
    return _content_sha(_content_sha(netlist_text or "") + _content_sha(board_text or ""))


def _relabel(error: SyncError) -> SyncError:
    """`build_graph` files every parser warning under `parse`; a reconciliation
    finding is about ONE part or net, so label it that way (§5.2a per-item)."""
    item = mismatch_item(error.message)
    return error if item is None else SyncError(item=item, message=error.message)
