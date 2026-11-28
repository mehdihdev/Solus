"""SOLUSDEV-330 P5-11 (P5 spec 1.4, decision 17): who may start a `local_media` session and who
reads it.

The start goes through `POST /bench/sessions`: authenticated, a member's role, team-scoped (a
camera of another team is the 404 of an unknown part), and a camera kept out of the graph is its
onboarder's alone, on the start and on every read of the session. The stream rows ride on the
record, and `present_session` keeps, for anyone but the owner, only the rows of the record's own
picked parts.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from conftest import BOB, add_member, create_project, create_team, me
from fastapi import FastAPI
from fixtures.camera_part import camera_part
from httpx import AsyncClient, Response
from solus_api.livebench.bench_subject_types import BenchSubject
from solus_api.livebench.bench_subjects import present_session
from solus_api.livebench.local_media import LOCAL_MEDIA
from solus_api.livebench.session_stream_types import MEDIA_CODEC, SessionStreamOut, StreamClockOut
from solus_api.livebench.sessions import BenchSessionOut
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _team

_TLA_AT = datetime(2026, 11, 21, 9, tzinfo=UTC)


def _tla_body(*part_ids: uuid.UUID) -> dict[str, Any]:
    return {
        "mode": "real",
        "config": {"provider": LOCAL_MEDIA, "part_ids": [str(p) for p in part_ids]},
    }


async def _tla_start(
    client: AsyncClient, project: object, headers: dict[str, str], *part_ids: uuid.UUID
) -> Response:
    url = f"/api/v1/projects/{project}/bench/sessions"
    return await client.post(url, headers=headers, json=_tla_body(*part_ids))


@pytest.fixture
async def _tla_closed(app: FastAPI) -> AsyncIterator[None]:
    yield
    await app.state.bench_sessions.aclose_all()


async def test_an_unauthenticated_start_is_401(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    camera, _ = await camera_part(client, team.project_id, alice_headers)

    assert (await _tla_start(client, team.project, {}, camera)).status_code == 401


async def test_a_viewer_may_not_start_a_camera_session(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str], app: FastAPI
) -> None:
    await me(client, alice_headers)
    await me(client, bob_headers)
    team = await create_team(client, alice_headers)
    project = await create_project(client, alice_headers, team["id"])
    await add_member(client, alice_headers, bob_headers, BOB, team["id"], "viewer")
    camera, _ = await camera_part(client, project["id"], alice_headers)

    refused = await _tla_start(client, project["id"], bob_headers, camera)

    assert refused.status_code == 403, refused.text
    assert app.state.bench_sessions.list(uuid.UUID(project["id"])) == []


async def test_another_teams_camera_is_404_on_either_project(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    app: FastAPI,
    _tla_closed: None,
) -> None:
    await me(client, alice_headers)
    await me(client, bob_headers)
    team_a = await create_team(client, alice_headers, "Team A")
    project_a = await create_project(client, alice_headers, team_a["id"])
    team_b = await create_team(client, bob_headers, "Team B")
    project_b = await create_project(client, bob_headers, team_b["id"])
    camera, _ = await camera_part(client, project_a["id"], alice_headers)

    on_his = await _tla_start(client, project_b["id"], bob_headers, camera)
    on_hers = await _tla_start(client, project_a["id"], bob_headers, camera)

    assert on_his.status_code == 404, on_his.text
    assert on_hers.status_code == 404, on_hers.text
    assert app.state.bench_sessions.list(uuid.UUID(project_b["id"])) == []
    assert app.state.bench_sessions.list(uuid.UUID(project_a["id"])) == []


async def test_a_hidden_camera_is_its_onboarders_alone_on_the_start_and_the_reads(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tla_closed: None,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    camera, _ = await camera_part(db, team.project_id, team.alice_id, in_graph=False)

    his = await _tla_start(client, team.project, bob_headers, camera)
    hers = await _tla_start(client, team.project, alice_headers, camera)

    assert his.status_code == 404, his.text
    assert hers.status_code == 201, hers.text
    session_id = hers.json()["data"]["id"]
    sessions = team.url("bench", "sessions")
    listed = await client.get(sessions, headers=bob_headers)
    assert listed.status_code == 200
    assert session_id not in {row["id"] for row in listed.json()["data"]}
    detail = await client.get(f"{sessions}/{session_id}", headers=bob_headers)
    assert detail.status_code == 404, detail.text
    mine = await client.get(f"{sessions}/{session_id}", headers=alice_headers)
    assert mine.status_code == 200 and mine.json()["data"]["mine"] is True


def _tla_row(part_id: uuid.UUID) -> SessionStreamOut:
    return SessionStreamOut(
        stream_id=uuid.uuid4(),
        part_id=part_id,
        device_id=f"usb:{part_id.hex[:8]}",
        kind="video",
        codec=MEDIA_CODEC,
        clock=StreamClockOut(basis="wall", stamped_by="host"),
        producer="this-computer",
        status="live",
        started_at=_TLA_AT,
    )


def test_present_session_keeps_a_row_of_an_unpicked_part_for_the_owner_only() -> None:
    """A crafted record whose streams name a part outside `subject.part_ids` (the second guard:
    a session naming a hidden part is hidden whole already)."""
    owner, teammate, picked, stray = (uuid.uuid4() for _ in range(4))
    rows = [_tla_row(picked), _tla_row(stray)]
    record = BenchSessionOut(
        id=uuid.uuid4(),
        mode="real",
        provider=LOCAL_MEDIA,
        status="active",
        link="streaming",
        label="Camera on this computer · cam",
        created_at=_TLA_AT,
        ended_at=None,
        device=None,
        device_ids=[],
        counts={"ingested": 0, "unresolved": 0},
        last_summary=None,
        subject=BenchSubject(kind="part", root_id=picked, name="cam", part_ids=[picked]),
        streams=rows,
    )

    for_owner = present_session(record, viewer_id=owner, owner_id=owner, recording=None)
    for_teammate = present_session(record, viewer_id=teammate, owner_id=owner, recording=None)
    no_subject = present_session(
        record.model_copy(update={"subject": None}),
        viewer_id=teammate,
        owner_id=owner,
        recording=None,
    )

    assert for_owner.streams == rows
    assert for_teammate.streams == [rows[0]]
    assert no_subject.streams == []
    assert record.streams == rows  # the record given is not touched
