"""SOLUSDEV-331 T7a: tenant isolation for the FreeCAD fork (CLAUDE.md section 7).

Team A has a live companion (its FreeCAD, its fork) in the shared bridge registry. Team B, with a
different team, project and user, drives every FreeCAD path that dispatches or reads: the model's
tool, the live acquirer, the renderer, and an artifact A's companion uploaded. Nothing may reach
A's session, and nothing of A's may come back. Mirrors the KiCad isolation tests.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path

import pytest
from solus_api.agent.tools.shapes import ToolDescriptor, ToolResult
from solus_api.agent.tools.tool import ToolException
from solus_api.bridge.service import ingest_result
from solus_api.bridge.tool import BridgeTool
from solus_api.models import Artifact
from solus_api.services.artifacts import create_artifact
from sqlalchemy.ext.asyncio import AsyncEngine
from test_freecad_acquire import TOOL, World, _acquirer, _ctx, _fcstd, _world

SECRET_TEXT = "WristMount-TEAM-A-ONLY"


def _tool_for(world: World, *, user: uuid.UUID, team: uuid.UUID, project: uuid.UUID) -> BridgeTool:
    return BridgeTool(
        descriptor=ToolDescriptor(
            name="freecad.measure", description="m", params={"type": "object"}, returns={}
        ),
        sessions=world.sessions,
        user_id=user,
        team_id=team,
        project_id=project,
        call_cap_bytes=262_144,
    )


@pytest.fixture
def stranger() -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    return uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


async def test_team_b_cannot_dispatch_a_freecad_tool_to_team_as_companion(
    engine: AsyncEngine, tmp_path: Path, stranger: tuple[uuid.UUID, uuid.UUID, uuid.UUID]
) -> None:
    world = await _world(engine, tmp_path)
    user, team, project = stranger

    with pytest.raises(ToolException):
        await _tool_for(world, user=user, team=team, project=project).invoke({"document": "Wrist"})

    assert world.sent == []


@pytest.mark.parametrize("mix", ["user", "team", "project"])
async def test_one_matching_id_is_not_enough_to_reach_a_companion(
    engine: AsyncEngine, tmp_path: Path, mix: str
) -> None:
    world = await _world(engine, tmp_path)
    ids = {"user": uuid.uuid4(), "team": uuid.uuid4(), "project": uuid.uuid4()}
    ids[mix] = {"user": world.user_id, "team": world.team_id, "project": world.project_id}[mix]

    with pytest.raises(ToolException):
        await _tool_for(world, **ids).invoke({"document": "Wrist"})

    assert world.sent == []


async def test_team_bs_acquirer_never_dispatches_into_team_as_session(
    engine: AsyncEngine, tmp_path: Path, stranger: tuple[uuid.UUID, uuid.UUID, uuid.UUID]
) -> None:
    world = await _world(engine, tmp_path)
    user, team, project = stranger
    acquirer = _acquirer(world, project_id=project, team_id=team, acting_user_id=user)

    assert await acquirer.acquire(_ctx()) is None
    assert world.sent == []


async def test_team_b_cannot_consume_an_artifact_team_as_companion_uploaded(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    """B's own companion answers with an `artifact_ref` naming A's upload: refused, A's bytes
    never returned, and A's artifact stays unconsumed."""
    a = await _world(engine, tmp_path / "a")
    b = await _world(engine, tmp_path / "b")
    async with a.maker() as db:
        stolen = await create_artifact(
            db,
            a.store,
            project_id=a.project_id,
            created_by=a.user_id,
            data=_fcstd() + SECRET_TEXT.encode(),
            media_type="application/octet-stream",
            source_tool=TOOL,
            tool_call_id="a-call",
        )
        await db.commit()
    ref = {
        "artifact_id": str(stolen.id),
        "uri": stolen.uri,
        "media_type": "application/octet-stream",
        "storage": "local",
        "size_bytes": 10,
    }

    async def companion_of_b() -> None:
        while not b.sent:
            await asyncio.sleep(0.005)
        call_id = json.loads(b.sent[-1])["data"]["call_id"]
        envelope = {"document": "WristMount", "format": "fcstd", "path": None, "artifact_ref": ref}
        ingest_result(b.live, ToolResult.success(call_id, envelope))

    forged = asyncio.create_task(companion_of_b())
    try:
        result = await _acquirer(b).acquire(_ctx())
    finally:
        forged.cancel()

    assert result is None
    async with a.maker() as db:
        row = await db.get(Artifact, stolen.id)
    assert row is not None and row.deleted_at is None  # A's artifact untouched


async def test_team_bs_renderer_never_reaches_team_as_companion(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    from solus_api.agent.vision.renderers import Renderers, RenderPlan, RenderRefusedError, ViewSpec
    from solus_api.connectors.secrets import InMemorySecretStore

    a = await _world(engine, tmp_path / "a")
    b = await _world(engine, tmp_path / "b")  # B's project has no live companion registered
    renderers = Renderers(
        sessions=b.maker,
        project_id=b.project_id,
        user_id=b.user_id,
        team_id=b.team_id,
        secret_store=InMemorySecretStore(),
        artifact_store=b.store,
        artifact_ttl_seconds=3600,
        bridge=a.sessions,  # the shared bridge holds ONLY team A's session
    )
    plan = RenderPlan(
        renderer="freecad",
        revision="r",
        labelled=(),
        tools={"iso": "freecad.get_view"},
        source_id=uuid.uuid4(),
    )

    with pytest.raises(RenderRefusedError, match="no companion is connected"):
        await renderers.render(plan, ViewSpec("iso"))

    assert a.sent == [] and b.sent == []
