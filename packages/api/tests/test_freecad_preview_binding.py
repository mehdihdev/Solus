"""SOLUSDEV-331 T7a: the FreeCAD writes build their approval card from a REAL dry run.

The onshape pitfall: a gated write missing from the complete-preview set shows argument-only
rows (or refuses as stale). `build_design` and `save_document` are bound to the companion's own
plan, exactly as the KiCad writes are.
"""

import asyncio
import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from solus_api.agent.confirmations import _build_preview
from solus_api.agent.tools.shapes import ToolDescriptor, ToolResult
from solus_api.bridge.registry import BridgeSession, InMemoryBridgeSessionRegistry
from solus_api.bridge.service import ingest_result
from solus_api.bridge.tool import BridgeTool

PLAN = [
    {"label": "Body", "before": None, "after": "WristMount"},
    {"label": "Pad", "before": None, "after": "32 x 32 mm, 4 mm thick"},
    {"label": "Saved to", "before": "old:fp", "after": "new:fp"},
]


def _tool(sessions: InMemoryBridgeSessionRegistry, scope: tuple[Any, ...], name: str) -> BridgeTool:
    return BridgeTool(
        descriptor=ToolDescriptor(
            name=name,
            description="d",
            params={"type": "object"},
            returns={"type": "object"},
            requires_confirmation=True,
            consent_summary="changes your FreeCAD document",
        ),
        sessions=sessions,
        user_id=scope[0],
        team_id=scope[1],
        project_id=scope[2],
        call_cap_bytes=262_144,
    )


async def _rows(
    name: str,
    args: dict[str, Any],
    reply: dict[str, Any],
    reasons: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    scope = (uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
    sent: list[str] = []

    async def send(frame: str) -> None:
        sent.append(frame)

    async def close(code: int) -> None:
        return None

    session = BridgeSession(
        session_id=uuid.uuid4().hex,
        user_id=scope[0],
        team_id=scope[1],
        project_id=scope[2],
        companion_instance_id="i-1",
        companion_version="0.1.0",
        protocol_version=1,
        connected_at=datetime.now(UTC),
        token_exp=datetime.now(UTC),
        inventory=(),
        send=send,
        close=close,
        max_inflight=8,
    )
    sessions = InMemoryBridgeSessionRegistry()
    sessions.bind(session)
    seen: list[dict[str, Any]] = []

    async def companion() -> None:
        while not sent:
            await asyncio.sleep(0.005)
        data = json.loads(sent[0])["data"]
        seen.append(data["args"])
        ingest_result(session, ToolResult.success(data["call_id"], reply))

    answer = asyncio.create_task(companion())
    try:
        rows = await _build_preview(_tool(sessions, scope, name), args, quota_failures=reasons)
    finally:
        answer.cancel()
    return rows, seen


@pytest.mark.parametrize("name", ["freecad.build_design", "freecad.save_document"])
def test_a_freecad_write_requires_the_complete_preview(name: str) -> None:
    tool = _tool(InMemoryBridgeSessionRegistry(), (uuid.uuid4(),) * 3, name)
    assert tool.requires_complete_preview is True


@pytest.mark.parametrize("name", ["freecad.build_design", "freecad.save_document"])
async def test_the_card_rows_are_the_companions_own_dry_run_plan(name: str) -> None:
    rows, seen = await _rows(name, {"document": "Wrist"}, {"dry_run": True, "preview": PLAN})

    assert rows == PLAN
    assert seen == [{"document": "Wrist", "dry_run": True}]  # the same call plus one flag


@pytest.mark.parametrize("name", ["freecad.build_design", "freecad.save_document"])
async def test_argument_only_rows_never_stand_in_for_the_plan(name: str) -> None:
    rows, _ = await _rows(name, {"document": "Wrist"}, {"dry_run": True, "argv": ["x"]})

    assert rows == []  # no preview, no card: the write refuses rather than show arguments


async def test_a_read_tool_is_never_called_with_dry_run() -> None:
    rows, seen = await _rows("freecad.measure", {"document": "Wrist"}, {"ok": True})

    assert seen == [] or "dry_run" not in seen[0]
    assert rows != PLAN


async def test_a_design_that_does_not_fit_gets_no_card_and_sol_hears_why() -> None:
    # SOLUSDEV-332: the plate's screw holes meet solid wrist material; nothing is parked.
    reasons: list[str] = []
    reply = {"dry_run": True, "preview": PLAN, "warnings": ["hole_blocked:plate"]}

    rows, _ = await _rows("freecad.build_design", {"document": "Wrist"}, reply, reasons)

    assert rows == []
    (reason,) = reasons
    assert "hole_blocked:plate" in reason and "metrics.fit" in reason


async def test_a_fitting_design_keeps_its_card() -> None:
    reply = {"dry_run": True, "preview": PLAN, "warnings": ["no_fastener_holes:plate"]}

    rows, _ = await _rows("freecad.build_design", {"document": "Wrist"}, reply)

    assert rows == PLAN
