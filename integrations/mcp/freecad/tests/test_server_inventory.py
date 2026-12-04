"""The server registers exactly the allowlisted ten typed tools and nothing else (ADR-045)."""

from __future__ import annotations

import asyncio

import yaml

from .freecad_paths import ALLOWLIST  # isort: skip
from .test_server_support import make_server, server_module  # isort: skip

FORBIDDEN = ("execute_code", "execute_code_async", "run_fem_analysis", "insert_part_from_library")


def _allowlist() -> dict[str, dict[str, object]]:
    data = yaml.safe_load(ALLOWLIST.read_text("utf-8"))
    return {tool["name"]: tool for tool in data["tools"]}


def test_registered_tools_equal_the_allowlist() -> None:
    server = make_server(None, None)

    names = {tool.name for tool in server.list_tools()}

    assert names == set(_allowlist())
    assert len(names) == 10


def test_no_code_execution_tool_is_registered() -> None:
    names = {tool.name for tool in make_server(None, None).list_tools()}

    assert not names & set(FORBIDDEN)


def test_every_schema_rejects_unknown_fields() -> None:
    for tool in make_server(None, None).list_tools():
        assert tool.inputSchema["type"] == "object"
        assert tool.inputSchema["additionalProperties"] is False, tool.name


def test_descriptions_never_name_a_forbidden_tool() -> None:
    for tool in make_server(None, None).list_tools():
        assert not any(name in (tool.description or "") for name in FORBIDDEN)


def test_unknown_tool_is_refused_not_dispatched() -> None:
    result = asyncio.run(make_server(None, None).call("execute_code", {"code": "1"}))

    assert result.isError is True
    assert result.content[0].text.startswith("invalid_plan: ")  # type: ignore[union-attr]


def test_the_mcp_server_lists_tools_through_the_sdk_handlers() -> None:
    mcp_server = server_module().build_mcp_server({})

    from mcp import types

    handler = mcp_server.request_handlers[types.ListToolsRequest]
    result = asyncio.run(handler(types.ListToolsRequest(method="tools/list")))

    assert {tool.name for tool in result.root.tools} == set(_allowlist())  # type: ignore[attr-defined]
