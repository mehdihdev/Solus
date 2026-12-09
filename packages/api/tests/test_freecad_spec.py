"""SOLUSDEV-331 T7a: the FreeCAD fork's launch spec and its Solus-owned allowlist wiring."""

from pathlib import Path

from solus_api.agent.tools.mcp_servers import FREECAD, KICAD, MCP_SERVER_CATALOG
from solus_api.agent.tools.mcp_tool import LicenseTier
from solus_api.bridge.allowlist import (
    load_allowlist,
    requires_complete_preview,
    supports_dry_run,
)

MCP_ROOT = Path(__file__).resolve().parents[3] / "integrations" / "mcp"
WRITES = ("build_design", "save_document")
READS = (
    "get_status",
    "list_documents",
    "inspect_document",
    "inspect_step",
    "measure",
    "check_clearance",
    "export_document",
    "get_view",
)


def test_freecad_spec_mirrors_kicad_and_is_free_tier() -> None:
    assert FREECAD.name == "freecad"
    assert FREECAD.license_tier is KICAD.license_tier is LicenseTier.FREE
    assert FREECAD.url is None  # a vendored fork the companion launches, never a vendor URL
    assert FREECAD.command is not None
    launcher = Path(FREECAD.command)
    assert launcher.is_absolute()  # pinned, never PATH or CWD resolved
    assert launcher == MCP_ROOT / "freecad" / "bin" / "launch"
    assert launcher.exists()


def test_freecad_is_in_the_catalog_under_its_own_name() -> None:
    assert MCP_SERVER_CATALOG["freecad"] is FREECAD
    assert MCP_SERVER_CATALOG["kicad"] is KICAD


def test_freecad_allowlist_is_companion_launched_with_ten_tools() -> None:
    loaded = load_allowlist(MCP_ROOT)
    tools = loaded.servers["freecad"]
    assert set(tools) == {*READS, *WRITES}
    for name in WRITES:
        assert tools[name].requires_confirmation is True
        assert tools[name].supports_dry_run is True
    for name in READS:
        assert tools[name].requires_confirmation is False
        assert tools[name].supports_dry_run is False
    assert tools["get_view"].returns_image is True
    assert not any(tools[name].returns_image for name in (*READS, *WRITES) if name != "get_view")


def test_only_the_two_writes_carry_complete_previews_and_dry_runs() -> None:
    for name in WRITES:
        assert requires_complete_preview(f"freecad.{name}"), name
        assert supports_dry_run(f"freecad.{name}"), name
    for name in READS:
        assert not requires_complete_preview(f"freecad.{name}"), name
        assert not supports_dry_run(f"freecad.{name}"), name
