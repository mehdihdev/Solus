"""The Solus FreeCAD MCP server: ten typed tools over the add-on's loopback RPC (ADR-045).

Tools are registered from a fixed table (`allowlist.yaml` is the single source of truth); there is
no code-execution tool and upstream's server module is never imported. Refusals are tool errors
whose text is `<code>: <fixed explanation>`.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from typing import Any, Final

from mcp import types
from mcp.server.lowlevel import Server

from .arguments import MAX_INPUT_BYTES, Args
from .client import AddonClient, endpoint_from_env
from .confinement import Workspace
from .errors import FreeCADToolError, invalid
from .reads import read_tools
from .toolkit import ToolContext, ToolOutput, ToolSpec
from .writes import write_tools

LOG: Final = logging.getLogger("solus.freecad.server")
SERVER_NAME: Final = "solus-freecad"


def _failure(text: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], isError=True)


class SolusFreeCADServer:
    """Owns the add-on client, the workspace and the tool table; `call` is the one dispatch path."""

    def __init__(self, env: Mapping[str, str]) -> None:
        self._context = ToolContext(
            client=AddonClient(endpoint_from_env(env)),
            workspace=Workspace(env.get("SOLUS_MCP_WORKSPACE")),
        )
        self._specs: dict[str, ToolSpec] = {
            spec.name: spec for spec in (*read_tools(), *write_tools())
        }

    def list_tools(self) -> list[types.Tool]:
        return [spec.to_tool() for spec in self._specs.values()]

    async def call(self, name: str, arguments: Mapping[str, Any] | None) -> types.CallToolResult:
        try:
            output = await asyncio.to_thread(self._dispatch, name, arguments or {})
        except FreeCADToolError as error:
            return _failure(str(error))
        except Exception:
            LOG.exception("tool %s failed unexpectedly", name)
            return _failure(str(FreeCADToolError("op_failed", {"reason": "internal_error"})))
        text = types.TextContent(type="text", text=json.dumps(output.structured, indent=2))
        return types.CallToolResult(
            content=[text, *output.extra], structuredContent=output.structured, isError=False
        )

    def _dispatch(self, name: str, arguments: Mapping[str, Any]) -> ToolOutput:
        spec = self._specs.get(name)
        if spec is None:
            raise invalid("$.name", "unknown_op")
        if len(json.dumps(arguments, default=str).encode()) > MAX_INPUT_BYTES:
            raise invalid("$", "plan_too_large")
        args = Args(arguments)
        parsed = spec.parse(args)
        args.finish()
        return spec.run(self._context, parsed)


def build_mcp_server(env: Mapping[str, str]) -> Server[Any, Any]:
    solus = SolusFreeCADServer(env)
    server: Server[Any, Any] = Server(SERVER_NAME)

    @server.list_tools()  # type: ignore[no-untyped-call,untyped-decorator]
    async def _list_tools() -> list[types.Tool]:
        return solus.list_tools()

    @server.call_tool(validate_input=False)  # type: ignore[untyped-decorator]
    async def _call_tool(name: str, arguments: dict[str, Any] | None) -> types.CallToolResult:
        return await solus.call(name, arguments)

    return server


async def serve(env: Mapping[str, str]) -> None:
    from mcp.server.stdio import stdio_server

    server = build_mcp_server(env)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())
