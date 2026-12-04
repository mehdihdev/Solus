"""SOLUSDEV-330 — a `returns_model` tool's output (the board as binary glTF) crossing into the API.

As `consume_tool_image` does for pictures, `bridge.service.consume_tool_model` reads the one
artifact a flagged tool uploaded for this call, once, through `consume_tool_artifact`'s
anti-forgery conditions; never more than `MAX_TOOL_MODEL_BYTES`, and only when the bytes are a
GLB by their own header (magic, version 2, a length that matches) whatever the companion claimed
its type to be. An image-flagged tool's artifact is never read as a model, nor the other way.
"""

from __future__ import annotations

import struct
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from solus_api.agent.tools.shapes import ToolResult
from solus_api.bridge.allowlist import AllowedTool, BridgeToolSpec
from solus_api.bridge.service import MAX_TOOL_MODEL_BYTES, consume_tool_model
from sqlalchemy.ext.asyncio import AsyncEngine
from test_bridge_images import TTL, _flagged_spec, _live, _tool_scope, _ToolScope, _uploaded


def _glb(payload: bytes = b"{}  ", *, version: int = 2, magic: bytes = b"glTF") -> bytes:
    body = struct.pack("<I", len(payload)) + b"JSON" + payload
    return magic + struct.pack("<II", version, 12 + len(body)) + body


def _model_spec(returns_model: bool = True) -> BridgeToolSpec:
    return replace(_flagged_spec(returns_image=False), returns_model=returns_model)


async def _consume(
    scope: _ToolScope, ref: dict[str, Any], *, call_id: str, spec: BridgeToolSpec | None = None
) -> bytes | None:
    result = ToolResult.success(call_id, {"format": "glb", "artifact_ref": ref, "degraded": False})
    async with scope.maker() as db:
        return await consume_tool_model(
            db,
            scope.store,
            spec=spec or _model_spec(),
            result=result,
            project_id=scope.project_id,
            team_id=scope.team_id,
            user_id=scope.user_id,
            ttl_seconds=TTL,
        )


@pytest.mark.parametrize("claimed", ["model/gltf-binary", "application/octet-stream"])
async def test_a_flagged_tools_glb_is_read_once(
    engine: AsyncEngine, tmp_path: Path, claimed: str
) -> None:
    scope = await _tool_scope(engine, tmp_path)
    data = _glb()
    ref = await _uploaded(scope, data, claimed, call_id="c-ok")

    assert await _consume(scope, ref, call_id="c-ok") == data
    assert not await _live(scope, ref)  # read once
    assert await _consume(scope, ref, call_id="c-ok") is None


@pytest.mark.parametrize(
    "data",
    [
        _glb(magic=b"gltf"),
        _glb(version=1),
        _glb()[:-1],  # the header's length no longer matches
        b"\x89PNG\r\n\x1a\n" + bytes(16),
    ],
)
async def test_bytes_that_are_not_a_glb_are_refused(
    engine: AsyncEngine, tmp_path: Path, data: bytes
) -> None:
    scope = await _tool_scope(engine, tmp_path)
    ref = await _uploaded(scope, data, "model/gltf-binary", call_id="c-bad")
    assert await _consume(scope, ref, call_id="c-bad") is None


async def test_only_a_model_flagged_tool_is_read_and_within_the_cap(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    scope = await _tool_scope(engine, tmp_path)
    ref = await _uploaded(scope, _glb(), "model/gltf-binary", call_id="c-flag")
    # An image-flagged (or unflagged) tool's artifact is never read as a model, nor touched.
    assert await _consume(scope, ref, call_id="c-flag", spec=_flagged_spec()) is None
    assert await _consume(scope, ref, call_id="c-flag", spec=_model_spec(False)) is None
    assert await _live(scope, ref)
    big = {**ref, "size_bytes": MAX_TOOL_MODEL_BYTES + 1}
    assert await _consume(scope, big, call_id="c-flag") is None


def test_the_allowlist_carries_returns_model_and_it_never_implies_an_image() -> None:
    entry = AllowedTool.model_validate({"name": "export_board_glb", "returns_model": True})
    assert entry.returns_model and not entry.returns_image
    assert AllowedTool.model_validate({"name": "x"}).returns_model is False


async def test_a_claimed_type_is_logged_escaped_never_as_raw_lines(
    engine: AsyncEngine, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Review (SOLUSDEV-330): the claimed media type is companion text; a newline in it must not
    forge a log line."""
    import logging

    scope = await _tool_scope(engine, tmp_path)
    ref = await _uploaded(scope, b"not a glb", "model/x\nFAKE", call_id="c-log")
    with caplog.at_level(logging.WARNING, logger="solus.bridge.service"):
        assert await _consume(scope, ref, call_id="c-log") is None
    logged = [r.getMessage() for r in caplog.records if "model refused" in r.getMessage()]
    assert logged and all("\n" not in line for line in logged)
