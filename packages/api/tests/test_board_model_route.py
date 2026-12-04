"""SOLUSDEV-330 — `POST /projects/{project_id}/entities/{entity_id}/board-model`.

The desktop's orbit viewer asks for a board's 3D model. The route reads the entity in the caller's
own graph scope, finds the KiCad source that draws it (`Renderers.plan`), has the CALLER'S OWN
companion run the flagged `export_board_glb`, reads that one artifact through
`consume_tool_model` and re-stores it as the caller's TTL artifact for the content route. A non-
member, another team's project, an entity no board source draws and a missing companion all get
honest refusals; nothing is ever dispatched for them.
"""

from __future__ import annotations

import asyncio
import json
import struct
import uuid
from datetime import UTC, datetime
from typing import Any

from conftest import create_project, create_team
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.agent.tools.shapes import ToolDescriptor, ToolResult
from solus_api.bridge.allowlist import BridgeToolSpec
from solus_api.bridge.registry import BridgeSession
from solus_api.bridge.service import ingest_result
from solus_api.models import (
    DataEvent,
    Domain,
    GraphEntity,
    Source,
    SourceStatus,
    SourceType,
    User,
)
from solus_api.services.artifacts import create_artifact
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

TOOL = "kicad.export_board_glb"


def _glb() -> bytes:
    body = struct.pack("<I", 4) + b"JSON" + b"{}  "
    return b"glTF" + struct.pack("<II", 2, 12 + len(body)) + body


class _Companion:
    def __init__(self, app: FastAPI, *, degraded: bool = False) -> None:
        self.app = app
        self.sent: list[dict[str, Any]] = []
        self.degraded = degraded
        self.session: BridgeSession | None = None

    async def _send(self, frame: str) -> None:
        data = json.loads(frame)["data"]
        self.sent.append(data)
        asyncio.get_running_loop().create_task(self._answer(data))

    async def _answer(self, call: dict[str, Any]) -> None:
        assert self.session is not None
        if self.degraded:
            value: dict[str, Any] = {"format": "glb", "degraded": True, "reason": "no kicad-cli"}
        else:
            maker = async_sessionmaker(self.app.state.engine, expire_on_commit=False)
            data = _glb()
            async with maker() as db:
                artifact = await create_artifact(
                    db,
                    self.app.state.artifact_store,
                    project_id=self.session.project_id,
                    created_by=self.session.user_id,
                    data=data,
                    media_type="model/gltf-binary",
                    source_tool=call["tool"],
                    tool_call_id=call["call_id"],
                )
                await db.commit()
            ref = {
                "artifact_id": str(artifact.id),
                "uri": artifact.uri,
                "media_type": "model/gltf-binary",
                "storage": "local",
                "size_bytes": len(data),
            }
            value = {"format": "glb", "artifact_ref": ref, "degraded": False, "reason": None}
        ingest_result(self.session, ToolResult.success(call["call_id"], value))

    def bind(self, user_id: uuid.UUID, team_id: uuid.UUID, project_id: uuid.UUID) -> None:
        async def _close(code: int) -> None:
            return None

        spec = BridgeToolSpec(
            server="kicad",
            remote_name="export_board_glb",
            descriptor=ToolDescriptor(
                name=TOOL, description="d", params={"type": "object"}, returns={"type": "object"}
            ),
            returns_model=True,
        )
        self.session = BridgeSession(
            session_id=uuid.uuid4().hex,
            user_id=user_id,
            team_id=team_id,
            project_id=project_id,
            companion_instance_id="c" * 32,
            companion_version="0.1.0",
            protocol_version=1,
            connected_at=datetime.now(UTC),
            token_exp=datetime.now(UTC),
            inventory=(spec,),
            send=self._send,
            close=_close,
            max_inflight=8,
        )
        self.app.state.bridge_sessions.bind(self.session)


async def _board(
    client: AsyncClient, db: AsyncSession, headers: dict[str, str]
) -> tuple[str, str, str, uuid.UUID]:
    """A project with a linked KiCad source and one of its parts: (team, project, user, part)."""
    team = await create_team(client, headers)
    project = await create_project(client, headers, team["id"])
    me = (await client.get("/api/v1/users/me", headers=headers)).json()["data"]
    source = Source(
        project_id=uuid.UUID(project["id"]),
        team_id=uuid.UUID(team["id"]),
        type=SourceType.KICAD,
        name="camera-adapter",
        status=SourceStatus.CONNECTED,
        config={"project_path": "cam/cam.kicad_pro"},
    )
    db.add(source)
    await db.flush()
    part = GraphEntity(
        project_id=uuid.UUID(project["id"]),
        source_id=source.id,
        source_connector="kicad",
        kind="component",
        domain=Domain.ELECTRICAL,
        origin="connector",
        name="J2",
        attrs={},
    )
    db.add(part)
    await db.commit()
    return team["id"], project["id"], me["id"], part.id


def _url(project: str, entity: uuid.UUID | str) -> str:
    return f"/api/v1/projects/{project}/entities/{entity}/board-model"


async def test_the_callers_companion_exports_the_board_and_it_is_served_once_stored(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    team, project, user, part = await _board(client, db, alice_headers)
    await db.execute(update(User).values(data_collection_consent=True))
    await db.commit()
    companion = _Companion(app)
    companion.bind(uuid.UUID(user), uuid.UUID(team), uuid.UUID(project))

    response = await client.post(_url(project, part), headers=alice_headers)

    assert response.status_code == 201, response.text
    data = response.json()["data"]
    assert data["media_type"] == "model/gltf-binary" and data["size_bytes"] == len(_glb())
    (call,) = companion.sent
    assert (call["tool"], call["args"]) == (TOOL, {"project_path": "cam/cam.kicad_pro"})
    content = await client.get(
        f"/api/v1/projects/{project}/artifacts/{data['artifact_id']}/content", headers=alice_headers
    )
    assert content.status_code == 200 and content.content == _glb()
    events = (
        await db.scalars(select(DataEvent).where(DataEvent.event_type == "board_model.exported"))
    ).all()
    assert [e.payload for e in events] == [
        {"entity_id": str(part), "bytes": len(_glb()), "renderer": "kicad"}
    ]


async def test_without_a_companion_or_with_a_degraded_export_it_is_an_honest_409(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    team, project, user, part = await _board(client, db, alice_headers)
    offline = await client.post(_url(project, part), headers=alice_headers)
    assert offline.status_code == 409 and offline.json()["error"]["code"] == "model_unavailable"

    _Companion(app, degraded=True).bind(uuid.UUID(user), uuid.UUID(team), uuid.UUID(project))
    degraded = await client.post(_url(project, part), headers=alice_headers)
    assert degraded.status_code == 409 and "no kicad-cli" in degraded.json()["error"]["message"]


async def test_an_entity_no_board_source_draws_is_404_and_nothing_is_dispatched(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    team, project, user, part = await _board(client, db, alice_headers)
    companion = _Companion(app)
    companion.bind(uuid.UUID(user), uuid.UUID(team), uuid.UUID(project))
    loose = GraphEntity(
        project_id=uuid.UUID(project),
        kind="note",
        domain=Domain.ELECTRICAL,
        origin="user",
        name="loose",
        attrs={},
    )
    db.add(loose)
    await db.commit()

    for entity in (loose.id, uuid.uuid4(), "not-a-uuid"):
        status = (await client.post(_url(project, entity), headers=alice_headers)).status_code
        assert status in (404, 422)
    assert companion.sent == []


async def test_a_non_member_another_teams_project_and_no_token_never_reach_a_companion(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team, project, user, part = await _board(client, db, alice_headers)
    companion = _Companion(app)
    companion.bind(uuid.UUID(user), uuid.UUID(team), uuid.UUID(project))
    bob_team = await create_team(client, bob_headers)
    bob_project = await create_project(client, bob_headers, bob_team["id"])

    assert (await client.post(_url(project, part), headers=bob_headers)).status_code == 404
    # Bob's own project, Alice's entity: the graph read is scoped to Bob's project.
    foreign = await client.post(_url(bob_project["id"], part), headers=bob_headers)
    assert foreign.status_code == 404
    assert (await client.post(_url(project, part))).status_code == 401
    assert companion.sent == []


async def test_board_model_requests_are_rate_limited(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    from solus_api.routers.board_models import MODEL_LIMIT

    _, project, _, part = await _board(client, db, alice_headers)
    statuses = [
        (await client.post(_url(project, part), headers=alice_headers)).status_code
        for _ in range(MODEL_LIMIT + 1)
    ]
    assert statuses[:-1] == [409] * MODEL_LIMIT  # no companion: refused, but counted
    assert statuses[-1] == 429
