"""SOLUSDEV-331 T7a: FreeCAD design writes never auto-run, in Build or in Guide mode.

`build_design` and `save_document` are not in the reviewed-schema table, so Build authority is
never granted to them: not by name, not by a matching schema hash, not by a complete preview.
Every call parks for the user's card (ADR-045).
"""
# mypy: disable-error-code="no-untyped-def,no-untyped-call,attr-defined"

import hashlib
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from solus_api.agent import execution_policy
from solus_api.agent.execution_policy import BuildExecutionPolicy, register_owned_routine
from solus_api.agent.modes import ActionMode
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolDescriptor
from solus_api.bridge.registry import InMemoryBridgeSessionRegistry
from solus_api.bridge.tool import BridgeTool

WRITES = ["freecad.build_design", "freecad.save_document"]
ROWS = [{"label": "Pad", "before": None, "after": "Body / Pad 32 mm"}]
PARAMS = {"type": "object", "properties": {"document": {"type": "string"}}}


def _tool(name: str) -> BridgeTool:
    tool = BridgeTool(
        descriptor=ToolDescriptor(
            name=name,
            description="freecad write",
            params=PARAMS,
            returns={"type": "object"},
            requires_confirmation=True,
            consent_summary="changes your FreeCAD document",
        ),
        sessions=InMemoryBridgeSessionRegistry(),
        user_id=uuid4(),
        team_id=uuid4(),
        project_id=uuid4(),
        call_cap_bytes=65536,
    )
    tool.preview = AsyncMock(return_value=ROWS)
    return tool


@pytest.mark.parametrize("name", WRITES)
def test_the_writes_are_not_in_the_reviewed_schema_table(name) -> None:
    assert name not in execution_policy._BRIDGE_SCHEMAS
    assert not any(key.startswith("freecad.") for key in execution_policy._BRIDGE_SCHEMAS)


@pytest.mark.parametrize("mode", [ActionMode.DO, ActionMode.GUIDE])
@pytest.mark.parametrize("name", WRITES)
async def test_a_freecad_write_never_auto_runs(name, mode) -> None:
    tool = _tool(name)
    register_owned_routine(tool, family="bridge")
    registry = ToolRegistry()
    registry.register(tool)

    prepared = await BuildExecutionPolicy(registry, mode).prepare(ToolCall(tool=name, args={}))

    assert prepared is False
    tool.preview.assert_not_called()  # nothing even previewed for a routine run


@pytest.mark.parametrize("name", WRITES)
async def test_a_matching_schema_hash_still_cannot_grant_build_authority(monkeypatch, name) -> None:
    tool = _tool(name)
    digest = hashlib.sha256(
        json.dumps(PARAMS, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    monkeypatch.setitem(execution_policy._BRIDGE_SCHEMAS, name, digest)
    register_owned_routine(tool, family="bridge")
    registry = ToolRegistry()
    registry.register(tool)

    assert getattr(tool, "_build_authority", None) is None
    assert (
        await BuildExecutionPolicy(registry, ActionMode.DO).prepare(ToolCall(tool=name, args={}))
        is False
    )


async def test_a_model_dry_run_of_a_freecad_write_does_not_waive_the_card() -> None:
    assert not any(n.startswith("freecad.") for n in execution_policy._DRY_RUN_WRITES_NOTHING)
