"""SOLUSDEV-100 T1b — allowlist.yaml is the COMPLETE single-file draft: the
read roster plus the T2b write tool, validating against the cloud-side
ServerAllowlist model and surviving the validate_inventory ingress gate."""

import logging

import pytest
import yaml
from solus_api.bridge.allowlist import (
    COMPOSED_NAME_MAX,
    ServerAllowlist,
    load_allowlist,
    validate_inventory,
)
from solus_api.bridge.frames import HelloData, HelloServer, HelloTool

# The support module's import bootstrap (sys.path + lockfile-dep stubs) must
# run BEFORE any `solus` import — keep this line above them.
from test_overlay_support import ALLOWLIST_YAML, FORK, MCP_ROOT  # isort: skip

from solus.roster import READ_ROSTER, WRITE_ROSTER


def _parsed() -> ServerAllowlist:
    return ServerAllowlist.model_validate(yaml.safe_load(ALLOWLIST_YAML.read_text()))


# --- shape: the model accepts the file ------------------------------------------


def test_allowlist_validates_against_the_server_allowlist_model() -> None:
    parsed = _parsed()
    assert parsed.server == "kicad" == FORK.name


def test_allowlist_is_the_complete_draft_in_one_file() -> None:
    """Read roster AND the T2b write tool land together so no later MR ever
    widens an existing allowlist (integrations/mcp/CLAUDE.md rule 2). The
    exceptions, `export_spice_netlist` (SOLUSDEV-321 P4-T3) and the two PDF exports
    (P5), are drafted in-branch and flagged for the humans to ratify."""
    names = {tool.name for tool in _parsed().tools}
    assert names == READ_ROSTER | WRITE_ROSTER
    assert {"export_spice_netlist", "export_schematic_pdf", "export_board_pdf"} <= names
    # SOLUSDEV-330: the PCB layout tools, approved in chat 2026-11-30
    assert {
        "sync_board_from_schematic",
        "set_board_outline",
        "place_footprints",
        "add_tracks",
        "add_zone",
        "check_board_drc",
        "render_board",
        "export_board_glb",
        "get_board_geometry",
    } <= names


def test_only_the_pdf_exports_and_the_3d_render_return_an_image() -> None:
    """SOLUSDEV-321 P5 (R102, R125): `returns_image` marks the two exports SOL's render reads, and
    no other entry: only their artifact is ever consumed as an image, and the cloud keeps them off
    the model's tool list. Both stay unconfirmed reads with a reviewable reason. SOLUSDEV-330 adds
    `render_board` (the isometric 3D PNG) on the same terms."""
    by_name = {tool.name: tool for tool in _parsed().tools}
    flagged = {name for name, tool in by_name.items() if tool.returns_image}
    assert flagged == {"export_schematic_pdf", "export_board_pdf", "render_board"}
    for name in flagged:
        reason = by_name[name].reason
        assert by_name[name].requires_confirmation is False
        assert reason is not None and "ratification" in reason
    specs = validate_inventory(_hello(sorted(by_name)), load_allowlist(MCP_ROOT))
    assert {spec.remote_name for spec in specs if spec.returns_image} == flagged


def test_only_the_board_glb_export_returns_a_model() -> None:
    """SOLUSDEV-330: `returns_model` marks the one export whose artifact is a GLB the orbit
    viewer loads; it is an unconfirmed, ratified-reason read like `render_board`."""
    entries = {
        entry["name"]: entry for entry in yaml.safe_load(ALLOWLIST_YAML.read_text())["tools"]
    }
    assert {name for name, entry in entries.items() if entry.get("returns_model")} == {
        "export_board_glb"
    }
    entry = entries["export_board_glb"]
    assert entry["requires_confirmation"] is False and "returns_image" not in entry
    assert entry["reason"].endswith("approved in chat 2026-12-02 (SOLUSDEV-330)")


def test_only_the_design_drawings_export_returns_a_document() -> None:
    """ADR-049: `returns_document` marks the one export whose PDF a design report is made of."""
    by_name = {tool.name: tool for tool in _parsed().tools}
    assert {name for name, tool in by_name.items() if tool.returns_document} == {
        "export_design_drawings"
    }
    entry = by_name["export_design_drawings"]
    assert entry.requires_confirmation is False and entry.returns_image is False
    assert (entry.reason or "").endswith("approved in chat 2026-12-26 (SOLUSDEV-341)")
    specs = validate_inventory(_hello(sorted(by_name)), load_allowlist(MCP_ROOT))
    assert [s.remote_name for s in specs if s.returns_document] == ["export_design_drawings"]


def test_read_roster_entries_are_unconfirmed_reads_with_reasons() -> None:
    by_name = {tool.name: tool for tool in _parsed().tools}
    for name in sorted(READ_ROSTER):
        entry = by_name[name]
        assert entry.requires_confirmation is False, f"{name} is a read tool"
        assert entry.reason, f"{name} needs its one-line reviewable reason"


def test_set_symbol_property_is_confirmation_gated_with_a_reason() -> None:
    by_name = {tool.name: tool for tool in _parsed().tools}
    entry = by_name["set_symbol_property"]
    assert entry.requires_confirmation is True
    assert entry.reason is not None and "mutat" in entry.reason.lower()


def test_every_composed_name_fits_the_bound() -> None:
    parsed = _parsed()
    for tool in parsed.tools:
        assert len(parsed.server) + 1 + len(tool.name) <= COMPOSED_NAME_MAX


# --- the real tree loads without a single skipped entry ---------------------------


def test_load_allowlist_accepts_the_kicad_file_without_skips(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.ERROR, logger="solus.bridge.allowlist"):
        loaded = load_allowlist(MCP_ROOT)
    assert [record.getMessage() for record in caplog.records] == []
    assert set(loaded.servers["kicad"]) == READ_ROSTER | WRITE_ROSTER
    assert "export_spice_netlist" in loaded.servers["kicad"]  # SOLUSDEV-321 P4-T3, flagged


# --- the ingress gate: validate_inventory -----------------------------------------


def _hello(tool_names: list[str]) -> HelloData:
    return HelloData(
        protocol_version=1,
        companion_version="0.0.0-test",
        companion_instance_id="t1b-test",
        servers=(
            HelloServer(
                server="kicad",
                tools=tuple(
                    HelloTool(name=name, input_schema={"type": "object"}) for name in tool_names
                ),
            ),
        ),
    )


def test_validate_inventory_passes_the_read_roster_unconfirmed() -> None:
    allowlist = load_allowlist(MCP_ROOT)
    specs = validate_inventory(_hello(sorted(READ_ROSTER)), allowlist)
    by_remote = {spec.remote_name: spec for spec in specs}
    assert set(by_remote) == READ_ROSTER
    for name, spec in by_remote.items():
        assert spec.server == "kicad"
        assert spec.descriptor.name == f"kicad.{name}"
        assert spec.descriptor.requires_confirmation is False


def test_validate_inventory_flags_set_symbol_property_as_confirmation_gated() -> None:
    allowlist = load_allowlist(MCP_ROOT)
    specs = validate_inventory(_hello(["set_symbol_property"]), allowlist)
    assert len(specs) == 1
    assert specs[0].descriptor.requires_confirmation is True


def test_validate_inventory_drops_tools_outside_the_allowlist() -> None:
    allowlist = load_allowlist(MCP_ROOT)
    specs = validate_inventory(
        _hello([*sorted(READ_ROSTER), "run_drc_check", "open_project", "rm_rf_everything"]),
        allowlist,
    )
    assert {spec.remote_name for spec in specs} == READ_ROSTER


def test_board_writes_are_confirmation_gated_and_board_reads_are_not() -> None:
    """SOLUSDEV-330: every PCB write is previewed and approved; the DRC and the render never
    write the design."""
    by_name = {tool.name: tool for tool in _parsed().tools}
    writes = {"sync_board_from_schematic", "set_board_outline", "place_footprints", "add_tracks",
              "add_zone"}  # fmt: skip
    for name in writes:
        assert by_name[name].requires_confirmation is True, name
        assert by_name[name].reason, name
    for name in ("check_board_drc", "render_board", "get_board_geometry"):
        assert by_name[name].requires_confirmation is False, name
    assert "approved in chat 2026-12-01 (SOLUSDEV-330)" in ALLOWLIST_YAML.read_text()
    assert "approved in chat 2026-11-30 (SOLUSDEV-330)" in ALLOWLIST_YAML.read_text()
