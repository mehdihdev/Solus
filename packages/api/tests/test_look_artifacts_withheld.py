"""SOLUSDEV-330 P7-06: a look's stills and note are owned kinds (P7 spec 1.10).

No upload may name `bench.look_still` or `bench.look_note`; every generic artifact route answers
either kind the 404 of an unknown artifact to every member, its writer (the camera's onboarder)
included, and to another team alike; filing one into `.solus` by id is refused; the system view
still reads them; the TTL sweep never deletes them (`retained`). They are read through the look's
own routes only (P7-10), under the camera's visibility."""

from __future__ import annotations

import io
import uuid
from datetime import timedelta
from typing import Any

import pytest
from conftest import bearer, create_project, create_team, me
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.models import Artifact, utcnow
from solus_api.services.artifacts import (
    LOOK_NOTE_TOOL,
    LOOK_STILL_TOOL,
    OWNED_TOOLS,
    create_artifact,
    get_artifact_metadata,
    read_artifact_content,
    sweep_expired_artifacts,
)
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _Team, _team

_TLAW_CAROL = bearer(
    sub="00000000-0000-0000-0000-0000000000c7", email="carol.looks@example.com", expires_in=86_400
)
_TLAW_KINDS = [
    (LOOK_STILL_TOOL, "image/jpeg", b"\xff\xd8a look still"),
    (LOOK_NOTE_TOOL, "application/json", b'{"version": 1}'),
]


async def _tlaw_kept(
    db: AsyncSession, app: FastAPI, team: _Team, tool: str, media: str, data: bytes
) -> uuid.UUID:
    """One look artifact as `keep_look` keeps it: owned kind, the bucket as its call id, kept."""
    artifact = await create_artifact(
        db,
        app.state.artifact_store,
        project_id=team.project_id,
        created_by=team.alice_id,
        data=data,
        media_type=media,
        source_tool=tool,
        tool_call_id=str(uuid.uuid4()),
    )
    artifact.retained = True
    await db.commit()
    return artifact.id


async def _tlaw_codes(
    client: AsyncClient, team: _Team, artifact_id: uuid.UUID, *headers: dict[str, str]
) -> list[list[int]]:
    url = team.url("artifacts", str(artifact_id))
    return [
        [(await client.get(path, headers=member)).status_code for path in (url, f"{url}/content")]
        for member in headers
    ]


async def _tlaw_carol(client: AsyncClient) -> None:
    """Carol, in a team of her own: another team."""
    await me(client, _TLAW_CAROL)
    team = await create_team(client, _TLAW_CAROL, "Team C")
    await create_project(client, _TLAW_CAROL, team["id"])


def test_both_kinds_are_owned() -> None:
    assert {LOOK_STILL_TOOL, LOOK_NOTE_TOOL} <= OWNED_TOOLS
    assert (LOOK_STILL_TOOL, LOOK_NOTE_TOOL) == ("bench.look_still", "bench.look_note")


@pytest.mark.parametrize("tool", [LOOK_STILL_TOOL, LOOK_NOTE_TOOL])
async def test_an_upload_naming_a_look_kind_is_reserved(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str], tool: str
) -> None:
    team = await _team(client, alice_headers, bob_headers)

    refused = await client.post(
        team.url("artifacts"),
        data={"media_type": "image/jpeg", "source_tool": tool},
        files={"file": ("still.jpg", io.BytesIO(b"\xff\xd8"), "application/octet-stream")},
        headers=bob_headers,
    )

    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "validation_error"
    assert "reserved" in refused.json()["error"]["message"]


@pytest.mark.parametrize(("tool", "media", "data"), _TLAW_KINDS)
async def test_the_generic_routes_answer_404_to_every_member_and_another_team(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    tool: str,
    media: str,
    data: bytes,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await _tlaw_carol(client)
    artifact_id = await _tlaw_kept(db, app, team, tool, media, data)

    codes = await _tlaw_codes(client, team, artifact_id, alice_headers, bob_headers, _TLAW_CAROL)

    assert codes == [[404, 404]] * 3


@pytest.mark.parametrize(("tool", "media", "data"), _TLAW_KINDS)
async def test_filing_a_look_artifact_into_solus_is_refused(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    tool: str,
    media: str,
    data: bytes,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    artifact_id = await _tlaw_kept(db, app, team, tool, media, data)
    body = {"kind": "artifact", "artifact_id": str(artifact_id), "name": "look.jpg"}

    for headers in (alice_headers, bob_headers):
        filed = await client.post(
            team.url("solus", "documentation", "entries"), json=body, headers=headers
        )
        assert filed.status_code == 404, filed.text
        assert filed.json()["error"]["code"] == "not_found"


@pytest.mark.parametrize(("tool", "media", "data"), _TLAW_KINDS)
async def test_the_system_view_still_reads_them(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    tool: str,
    media: str,
    data: bytes,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    artifact_id = await _tlaw_kept(db, app, team, tool, media, data)
    where: dict[str, Any] = {
        "project_id": team.project_id,
        "artifact_id": artifact_id,
        "requester_id": team.alice_id,
        "requester_has_project_access": True,
        "ttl_seconds": 3600,
    }

    row = await get_artifact_metadata(db, **where)
    content, media_type = await read_artifact_content(db, app.state.artifact_store, **where)

    assert row.id == artifact_id and row.source_tool == tool
    assert (content, media_type) == (data, media)


async def test_the_ttl_sweep_never_deletes_them(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    kept = [await _tlaw_kept(db, app, team, *kind) for kind in _TLAW_KINDS]

    await sweep_expired_artifacts(
        db, app.state.artifact_store, ttl_seconds=1, now=utcnow() + timedelta(days=365)
    )

    for (_, _, data), artifact_id in zip(_TLAW_KINDS, kept, strict=True):
        row = await db.get(Artifact, artifact_id, populate_existing=True)
        assert row is not None and row.deleted_at is None and row.retained is True
        assert await app.state.artifact_store.get(str(artifact_id)) == data
