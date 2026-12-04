"""The PCB tools are registered with exact schemas, strict arguments and real MCP refusals."""

import inspect
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from board_support import EMPTY_BOARD, write_library  # isort: skip
from test_overlay_support import FakeMCP  # isort: skip
from solus.development import board_common
from solus.development.footprint_library import FootprintResolver
from solus.development.models import fingerprint
from solus.development_registration import DESCRIPTIONS
from solus.registration import register_allowlisted_tools

BOARD_WRITES = {
    "sync_board_from_schematic",
    "set_board_outline",
    "place_footprints",
    "add_tracks",
    "add_zone",
}
BOARD_READS = {"check_board_drc", "render_board", "export_board_glb", "get_board_geometry"}
BOARD = "adapter.kicad_pcb"


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(ws))
    library = write_library(tmp_path / "lib")
    monkeypatch.setattr(board_common, "footprint_resolver", lambda: FootprintResolver(library))
    (ws / BOARD).write_bytes(EMPTY_BOARD)
    yield ws


def outline_args(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "board_path": BOARD,
        "expected_fingerprint": fingerprint(EMPTY_BOARD),
        "origin": {"x_mm": 100, "y_mm": 84},
        "width_mm": 32,
        "height_mm": 32,
        "mounting_holes": [{"x_mm": 2, "y_mm": 2}],
        "dry_run": True,
    }
    base.update(overrides)
    return base


def test_all_board_tools_register_with_explicit_schemas() -> None:
    server = FakeMCP()
    register_allowlisted_tools(server)
    assert BOARD_WRITES | BOARD_READS <= server.tools.keys()
    for name in BOARD_WRITES | BOARD_READS:
        parameters = inspect.signature(server.tools[name]).parameters
        assert "kwargs" not in parameters and "ctx" not in parameters, name
    for name in BOARD_WRITES:
        parameters = inspect.signature(server.tools[name]).parameters
        assert parameters["dry_run"].default is False, name
        assert "expected_fingerprint" in parameters, name


@pytest.mark.parametrize("name", sorted(BOARD_WRITES | {"check_board_drc", "get_board_geometry"}))
def test_descriptions_state_the_exact_argument_shapes(name: str) -> None:
    text = DESCRIPTIONS[name]
    assert len(text) < 1500
    shapes = {
        "sync_board_from_schematic": ("schematic_path", "20 per call", "Add-only"),
        "set_board_outline": ("origin is", '"x_mm"', "mounting_holes", "1.1 mm"),
        "place_footprints": ('"rotation_deg"', '"side":"back"', "0, 90, 180 or 270"),
        "add_tracks": ('"waypoints"', '"via":true', "45 degrees", "pad must be a string"),
        "add_zone": ('"F.Cu"', "inset 0.5 mm", "0.25 mm"),
        "check_board_drc": ("fingerprint", "never count as passing"),
        "get_board_geometry": (
            "expected_fingerprint",
            "absolute board coordinates",
            "add_tracks waypoints",
            "truncated_lists",
        ),
    }[name]
    for fragment in shapes:
        assert fragment in text, fragment


def test_registered_outline_dry_run_previews_without_touching_the_board(workspace: Path) -> None:
    server = FakeMCP()
    register_allowlisted_tools(server)
    result = server.tools["set_board_outline"](**outline_args())
    assert result["dry_run"] is True and result["preview"]
    assert (workspace / BOARD).read_bytes() == EMPTY_BOARD


def test_an_absolute_board_path_inside_the_workspace_is_accepted_as_relative(
    workspace: Path,
) -> None:
    server = FakeMCP()
    register_allowlisted_tools(server)
    result = server.tools["set_board_outline"](**outline_args(board_path=str(workspace / BOARD)))
    assert result["board_path"] == BOARD


@pytest.mark.parametrize("outside", ["../adapter.kicad_pcb", "/etc/adapter.kicad_pcb"])
def test_a_board_outside_the_workspace_is_an_error(workspace: Path, outside: str) -> None:
    server = FakeMCP()
    register_allowlisted_tools(server)
    with pytest.raises(ValueError, match="path_escapes_workspace"):
        server.tools["set_board_outline"](**outline_args(board_path=outside))


def test_a_refusal_is_an_error_with_its_explanation(workspace: Path) -> None:
    server = FakeMCP()
    register_allowlisted_tools(server)
    with pytest.raises(ValueError, match="stale_plan: "):
        server.tools["set_board_outline"](
            **outline_args(expected_fingerprint="0" * 16 + (":" + "0" * 16) * 3)
        )


@pytest.mark.parametrize(
    "extra", [{"unexpected": True}, {"dry_run": "true"}, {"width_mm": "32"}, {"width_mm": True}]
)
async def test_real_mcp_rejects_extra_fields_and_coercion(
    workspace: Path, extra: dict[str, Any]
) -> None:
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("KiCad test")
    register_allowlisted_tools(server)
    with pytest.raises(ToolError):
        await server.call_tool("set_board_outline", outline_args(**extra))
    assert (workspace / BOARD).read_bytes() == EMPTY_BOARD


async def test_real_mcp_accepts_integer_millimetres(workspace: Path) -> None:
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("KiCad test")
    register_allowlisted_tools(server)
    await server.call_tool("set_board_outline", outline_args())
    assert (workspace / BOARD).read_bytes() == EMPTY_BOARD


def test_registered_geometry_read_returns_the_fingerprint_without_writing(workspace: Path) -> None:
    server = FakeMCP()
    register_allowlisted_tools(server)
    result = server.tools["get_board_geometry"](board_path=str(workspace / BOARD))
    assert result["fingerprint"] == fingerprint(EMPTY_BOARD) and result["footprints"] == []
    assert (workspace / BOARD).read_bytes() == EMPTY_BOARD
    with pytest.raises(ValueError, match="path_escapes_workspace"):
        server.tools["get_board_geometry"](board_path="../x.kicad_pcb")


@pytest.mark.parametrize("tool", ["render_board", "export_board_glb"])
@pytest.mark.parametrize("extra", [{"unexpected": True}, {"project_path": 5}])
async def test_render_board_is_strict_like_the_other_owned_tools(
    workspace: Path, extra: dict[str, Any], tool: str
) -> None:
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("KiCad test")
    register_allowlisted_tools(server)
    arguments: dict[str, Any] = {"project_path": str(workspace / "x.kicad_pro"), **extra}
    with pytest.raises(ToolError):
        await server.call_tool(tool, arguments)


def test_render_board_errors_never_carry_design_paths(workspace: Path) -> None:
    server = FakeMCP()
    register_allowlisted_tools(server)
    with pytest.raises(ValueError) as refused:
        server.tools["render_board"](project_path=str(workspace / "missing.kicad_pro"))
    assert str(workspace) not in str(refused.value) and str(refused.value).startswith(
        "guard_failed"
    )
