"""SOLUSDEV-330 P7-10: the look routes (P7 spec 1.11; docs/api/bench-sessions.md §16.4, §16.7).

`PUT .../bench/sessions/{session_id}/looks` sets how often SOL looks at the owner's live camera
session while a test runs (0 off, else 5..60) and answers `SessionLooksOut`; a session that is not
an active `local_media` one is 409, an API that is not local (or production) or has no scheduler
503, and `bench.looks_set` carries the session id and the number only. `GET .../bench/looks/
{finding_id}` answers a look's note; `.../stills/{artifact_id}` one of its stills, the stored JPEG
bytes, never cached and never sniffed. An artifact that is not the look's matching kind, and a
deleted one, is 404. The app here has a scheduler on `app.state.bench_looks` and the router
included (P7-11 wires both into `create_app`).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fixtures.camera_part import camera_part
from httpx import AsyncClient, Response
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.livebench.local_media import LOCAL_MEDIA
from solus_api.livebench.looks import look_routes
from solus_api.livebench.looks.look_guards import LookGuards
from solus_api.livebench.looks.look_scheduler import LookScheduler
from solus_api.livebench.looks.look_types import LOOK_SESSION_CAP
from solus_api.livebench.looks.still_broker import StillBroker
from solus_api.livebench.sessions import SessionManager
from solus_api.models import Artifact, DataEvent, User
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_in_graph import _Team, _team
from test_look_notes import (
    _tln_evidence,
    _tln_jpeg,
    _tln_kept,
    _tln_part,
    _tln_request,
    _TlnBench,
    _TlnLook,
    _TlnSpy,
)
from test_sessions import FakeConn, _start


@dataclass
class _TlrRig:
    client: AsyncClient
    app: FastAPI
    team: _Team
    alice: dict[str, str]
    bob: dict[str, str]
    robot: uuid.UUID
    camera: uuid.UUID
    scheduler: LookScheduler
    bench: _TlnBench

    @property
    def project(self) -> uuid.UUID:
        return self.team.project_id

    @property
    def manager(self) -> SessionManager:
        manager: SessionManager = self.app.state.bench_sessions
        return manager

    async def started(self, headers: dict[str, str]) -> uuid.UUID:
        """The member's live camera session of the rig's camera."""
        body = {"mode": "real", "config": {"provider": LOCAL_MEDIA, "part_ids": [str(self.camera)]}}
        response = await self.client.post(
            self.team.url("bench", "sessions"), headers=headers, json=body
        )
        assert response.status_code in (200, 201), response.text
        return uuid.UUID(response.json()["data"]["id"])

    async def put(self, session: uuid.UUID, body: Any, headers: dict[str, str]) -> Response:
        url = self.team.url("bench", "sessions", str(session), "looks")
        return await self.client.put(url, headers=headers, json=body)

    async def note(self, finding: uuid.UUID, headers: dict[str, str]) -> Response:
        return await self.client.get(self.team.url("bench", "looks", str(finding)), headers=headers)

    async def still(
        self, finding: uuid.UUID, artifact: uuid.UUID, headers: dict[str, str]
    ) -> Response:
        path = ("bench", "looks", str(finding), "stills", str(artifact))
        return await self.client.get(self.team.url(*path), headers=headers)


async def _tlr_entity(
    client: AsyncClient, team: _Team, headers: dict[str, str], body: dict[str, Any]
) -> uuid.UUID:
    response = await client.post(
        team.url("hardware", "entities"),
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json=body,
    )
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["data"]["entity"]["id"])


async def _tlr_build(
    client: AsyncClient, db: AsyncSession, app: FastAPI, engine: AsyncEngine,
    alice: dict[str, str], bob: dict[str, str], monkeypatch: pytest.MonkeyPatch,
) -> _TlrRig:  # fmt: skip
    """Alice's rig with a camera; the looks router included and a scheduler on the app."""
    app.include_router(look_routes.router)
    manager: SessionManager = app.state.bench_sessions
    monkeypatch.setattr(manager, "_evaluator_factory", None)  # the sessions judge nothing here
    monkeypatch.setattr(app.state.write_ups, "complete", None)  # no write-up model call
    team = await _team(client, alice, bob)
    robot = await _tlr_entity(client, team, alice, {"kind": "robot", "name": "look rig"})
    camera, _ = await camera_part(
        client, team.project_id, alice, name="cam_front", binding="TLR-1", parent_id=robot
    )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    scheduler = LookScheduler(Mock(), maker, InMemoryTelemetryBuffer(), LookGuards())
    scheduler.attach(
        manager=manager, media=app.state.bench_media, broker=StillBroker(),
        artifacts=app.state.artifact_store, captures=None,
    )  # fmt: skip
    monkeypatch.setattr(app.state, "bench_looks", scheduler, raising=False)
    motor = await _tln_part(db, team.project_id, "motor", "elbow motor")
    bench = _TlnBench(team, robot, camera, motor, _TlnSpy(app.state.artifact_store))
    async with maker() as session:
        await session.execute(
            update(User).where(User.id == team.alice_id).values(data_collection_consent=True)
        )
        await session.commit()
    return _TlrRig(client, app, team, alice, bob, robot, camera, scheduler, bench)


@pytest.fixture
async def tlr(
    client: AsyncClient,
    db: AsyncSession,
    app: FastAPI,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[_TlrRig]:
    rig = await _tlr_build(client, db, app, engine, alice_headers, bob_headers, monkeypatch)
    try:
        yield rig
    finally:
        await rig.scheduler.aclose()
        await rig.manager.aclose_all()


async def _tlr_look(db: AsyncSession, rig: _TlrRig) -> _TlnLook:
    return await _tln_kept(db, rig.bench, _tln_request(rig.bench, uuid.uuid4()))


# ---------------------------------------------------------------- PUT .../looks


async def test_the_owner_sets_the_cadence_and_reads_how_sol_looks(tlr: _TlrRig) -> None:
    session = await tlr.started(tlr.alice)

    set_30 = await tlr.put(session, {"cadence_s": 30}, tlr.alice)
    status = tlr.scheduler.status(tlr.project, session)
    off = await tlr.put(session, {"cadence_s": 0}, tlr.alice)

    assert set_30.status_code == 200, set_30.text
    data = set_30.json()["data"]
    assert (data["cadence_s"], data["used"], data["cap"]) == (30, 0, LOOK_SESSION_CAP)
    assert data["test_running"] is False and data["in_flight"] is None
    assert status is not None and status.cadence_s == 30
    assert off.status_code == 200 and off.json()["data"]["cadence_s"] == 0
    after = tlr.scheduler.status(tlr.project, session)
    assert after is not None and after.cadence_s == 0


@pytest.mark.parametrize(
    "body",
    [{"cadence_s": 4}, {"cadence_s": 61}, {"cadence_s": -5}, {"cadence_s": "5"},
     {"cadence_s": 5.0}, {"cadence_s": 5, "extra": 1}, {}, [5]],
)  # fmt: skip
async def test_a_cadence_outside_0_or_5_to_60_and_an_extra_key_are_422(
    tlr: _TlrRig, body: Any
) -> None:
    session = await tlr.started(tlr.alice)

    response = await tlr.put(session, body, tlr.alice)

    assert response.status_code == 422, response.text
    status = tlr.scheduler.status(tlr.project, session)
    assert status is not None and status.cadence_s == 5


@pytest.mark.parametrize("cadence", [5, 60])
async def test_the_bounds_are_accepted(tlr: _TlrRig, cadence: int) -> None:
    session = await tlr.started(tlr.alice)

    response = await tlr.put(session, {"cadence_s": cadence}, tlr.alice)

    assert response.status_code == 200 and response.json()["data"]["cadence_s"] == cadence


async def test_a_serial_session_and_an_ended_camera_session_are_409(tlr: _TlrRig) -> None:
    serial = await _start(
        tlr.manager, tlr.project, FakeConn(), mode="real", provider="serial",
        owner_user_id=tlr.team.alice_id,
    )  # fmt: skip
    camera = await tlr.started(tlr.alice)
    await tlr.manager.stop(tlr.project, camera)

    answers = [await tlr.put(s, {"cadence_s": 10}, tlr.alice) for s in (serial.id, camera)]

    for response in answers:
        assert response.status_code == 409, response.text
        error = response.json()["error"]
        assert error["code"] == "not_a_camera_session"
        assert error["message"] == look_routes.NOT_A_CAMERA_SESSION


async def test_a_production_api_and_an_api_with_no_scheduler_are_503(
    tlr: _TlrRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await tlr.started(tlr.alice)
    production = tlr.app.state.settings.model_copy(update={"app_env": "production"})

    with monkeypatch.context() as patched:
        patched.setattr(tlr.app.state, "settings", production)
        hosted = await tlr.put(session, {"cadence_s": 10}, tlr.alice)
    with monkeypatch.context() as patched:
        patched.delattr(tlr.app.state, "bench_looks")
        absent = await tlr.put(session, {"cadence_s": 10}, tlr.alice)

    for response in (hosted, absent):
        assert response.status_code == 503, response.text
        assert response.json()["error"]["code"] == "source_unavailable"
    status = tlr.scheduler.status(tlr.project, session)
    assert status is not None and status.cadence_s == 5


async def test_bench_looks_set_carries_the_session_id_and_the_number_only(
    tlr: _TlrRig, db: AsyncSession
) -> None:
    session = await tlr.started(tlr.alice)

    assert (await tlr.put(session, {"cadence_s": 15}, tlr.alice)).status_code == 200
    assert (await tlr.put(session, {"cadence_s": 4}, tlr.alice)).status_code == 422

    rows = await db.scalars(select(DataEvent).where(DataEvent.event_type == "bench.looks_set"))
    assert [dict(row.payload) for row in rows] == [{"session_id": str(session), "cadence_s": 15}]


# ---------------------------------------------------------------- GET a look's note and stills


async def test_the_note_route_answers_the_notes_fields(tlr: _TlrRig, db: AsyncSession) -> None:
    look = await _tlr_look(db, tlr)

    response = await tlr.note(look.finding, tlr.alice)

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert list(data) == [
        "finding_id", "look_id", "camera_id", "trigger", "at", "sees", "what", "stills"
    ]  # fmt: skip
    assert (data["finding_id"], data["camera_id"]) == (str(look.finding), str(tlr.camera))
    assert [s["artifact_id"] for s in data["stills"]] == [str(s) for s in look.stills]
    assert all((s["width"], s["height"]) == (640, 360) for s in data["stills"])


async def test_the_still_route_answers_the_jpeg_bytes_never_cached_never_sniffed(
    tlr: _TlrRig, db: AsyncSession
) -> None:
    look = await _tlr_look(db, tlr)

    answers = [await tlr.still(look.finding, s, tlr.alice) for s in look.stills]

    for n, response in enumerate(answers):
        assert response.status_code == 200
        assert response.content == _tln_jpeg(n)
        assert response.headers["content-type"] == "image/jpeg"
        assert response.headers["cache-control"] == "private, no-store"
        assert response.headers["x-content-type-options"] == "nosniff"


async def test_a_still_id_that_is_the_notes_and_a_note_id_that_is_a_stills_are_404(
    tlr: _TlrRig, db: AsyncSession
) -> None:
    look = await _tlr_look(db, tlr)
    as_still = await tlr.still(look.finding, look.note, tlr.alice)
    await _tln_evidence(db, look.finding, note_id=str(look.stills[0]), still_ids=[str(look.note)])

    as_note = await tlr.note(look.finding, tlr.alice)
    swapped = await tlr.still(look.finding, look.note, tlr.alice)

    for response in (as_still, as_note, swapped):
        assert response.status_code == 404, response.text
        assert response.json()["error"]["message"] == look_routes.LOOK_NOT_FOUND


async def _tlr_delete(db: AsyncSession, artifact_id: uuid.UUID) -> None:
    row = await db.get(Artifact, artifact_id, populate_existing=True)
    assert row is not None
    row.deleted_at = datetime.now(UTC)
    await db.commit()


async def test_a_deleted_still_and_a_deleted_note_are_404(tlr: _TlrRig, db: AsyncSession) -> None:
    """A deleted still is 404 and its siblings stay; a deleted note is 404 and, as every still
    is read only through its note's check (B13 (a)), so is every still."""
    look = await _tlr_look(db, tlr)
    await _tlr_delete(db, look.stills[0])

    gone = await tlr.still(look.finding, look.stills[0], tlr.alice)
    kept = await tlr.still(look.finding, look.stills[1], tlr.alice)
    shown = await tlr.note(look.finding, tlr.alice)
    await _tlr_delete(db, look.note)
    note = await tlr.note(look.finding, tlr.alice)
    orphan = await tlr.still(look.finding, look.stills[1], tlr.alice)

    assert (gone.status_code, kept.status_code, shown.status_code) == (404, 200, 200)
    assert (note.status_code, orphan.status_code) == (404, 404)
    assert note.json() == gone.json() == orphan.json()
