"""SOLUSDEV-331 T1 - `allowlist.yaml` is the Solus-owned DRAFT of the exposed tool roster.

It validates against the cloud-side `ServerAllowlist` model, lists ONLY the Solus typed tools of
`docs/api/freecad-development.md`, never lists upstream's code-execution tools, marks exactly the
two writes as confirmation-gated, and is flagged as an agent draft awaiting human ratification
(integrations/mcp/CLAUDE.md rule 2).
"""

import json

import yaml
from solus_api.agent.tools.untrusted import SAFE_REMOTE_NAME
from solus_api.bridge.allowlist import COMPOSED_NAME_MAX, ServerAllowlist, load_allowlist

from .freecad_paths import ALLOWLIST, FORK_DIR, MCP_ROOT  # isort: skip

TYPED_TOOLS = frozenset(
    {
        "get_status",
        "list_documents",
        "inspect_document",
        "inspect_step",
        "measure",
        "check_clearance",
        "export_document",
        "get_view",
        "build_design",
        "save_document",
    }
)
WRITE_TOOLS = frozenset({"build_design", "save_document"})
NEVER_EXPOSED = (
    "execute_code",
    "execute_code_async",
    "run_fem_analysis",
    "insert_part_from_library",
)


def _raw() -> dict[str, object]:
    data = yaml.safe_load(ALLOWLIST.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _parsed() -> ServerAllowlist:
    return ServerAllowlist.model_validate(_raw())


def test_allowlist_validates_against_the_server_allowlist_model() -> None:
    parsed = _parsed()
    assert parsed.server == "freecad" == FORK_DIR.name


def test_the_companion_launches_this_fork() -> None:
    assert _parsed().launched_by == "companion"
    assert _parsed().url is None


def test_the_roster_is_exactly_the_typed_tools() -> None:
    names = [tool.name for tool in _parsed().tools]
    assert len(names) == len(set(names)), "duplicate allowlist entry"
    assert set(names) == TYPED_TOOLS


def test_code_execution_tools_are_never_listed() -> None:
    text = ALLOWLIST.read_text(encoding="utf-8")
    names = {tool.name for tool in _parsed().tools}
    for banned in NEVER_EXPOSED:
        assert banned not in names
        assert banned not in text, f"{banned} must not even be mentioned in the allowlist"


def test_exactly_the_two_writes_require_confirmation() -> None:
    gated = {tool.name for tool in _parsed().tools if tool.requires_confirmation}
    assert gated == WRITE_TOOLS
    for tool in _parsed().tools:
        if tool.requires_confirmation:
            assert tool.reason, f"{tool.name} is destructive and needs a reviewable reason"


def test_only_get_view_returns_an_image() -> None:
    flagged = {tool.name for tool in _parsed().tools if tool.returns_image}
    assert flagged == {"get_view"}


def test_names_fit_the_composed_name_bound() -> None:
    for tool in _parsed().tools:
        assert SAFE_REMOTE_NAME.fullmatch(tool.name)
        assert len("freecad") + 1 + len(tool.name) <= COMPOSED_NAME_MAX


def test_long_running_tools_declare_their_own_bound() -> None:
    by_name = {tool.name: tool for tool in _parsed().tools}
    # The cloud bound must exceed the add-on's own deadline (docs/api section 4: build 120 s).
    assert by_name["build_design"].timeout_seconds is not None
    assert by_name["build_design"].timeout_seconds > 120


def test_the_file_is_flagged_as_an_agent_draft_pending_ratification() -> None:
    header = ALLOWLIST.read_text(encoding="utf-8").split("server:", 1)[0]
    assert "DRAFT" in header
    assert "ratif" in header.lower()


def test_load_allowlist_parses_the_real_tree_with_freecad_present() -> None:
    loaded = load_allowlist(MCP_ROOT)
    assert "freecad" in loaded.servers


def test_platform_metadata_declares_supported_platforms() -> None:
    meta = json.loads((FORK_DIR / "platform.json").read_text(encoding="utf-8"))
    assert meta["display_name"] == "FreeCAD"
    assert set(meta["supported_platforms"]) == {"darwin", "win32", "linux"}
