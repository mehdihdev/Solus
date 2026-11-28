"""SOLUSDEV-330 P7-08 (P7 spec 1.8 "The live input"): a live look's input.

`camera_session` and `camera_sessions_of` find a live camera session in memory only;
`live_look_request` builds one look's request under the camera session owner's own read scope
(decision 17): the parts offered by label, the numbers of the moment, and the stills the owner's
app answers, each made fit for a look. A part or a camera hidden from the owner gives that look
nothing, and the function never raises.
"""

from __future__ import annotations

import asyncio
import contextvars
import io
import json
import uuid
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fixtures.camera_part import camera_part
from httpx import AsyncClient
from PIL import Image
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.packet import RecentSample
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.local_media import LOCAL_MEDIA, LocalMediaRegistry
from solus_api.livebench.looks import look_live
from solus_api.livebench.looks.look_live import (
    CameraSession,
    camera_session,
    camera_sessions_of,
    live_look_request,
)
from solus_api.livebench.looks.look_types import LookRequest, LookStill, LookTrigger
from solus_api.livebench.looks.still_port import RawStill
from solus_api.livebench.sessions import SessionManager
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_subjects import _sub_captures, _sub_run
from test_in_graph import _Team, _team

_TLL_AT = datetime(2026, 11, 22, 9, tzinfo=UTC)
_TLL_AT_US = int(_TLL_AT.timestamp()) * 1_000_000
_TLL_S = 1_000_000


@dataclass
class _TllRig:
    client: AsyncClient
    app: FastAPI
    team: _Team
    alice: dict[str, str]
    bob: dict[str, str]
    robot: uuid.UUID
    cam1: uuid.UUID
    cam2: uuid.UUID
    encoder: uuid.UUID

    @property
    def project(self) -> uuid.UUID:
        return self.team.project_id

    @property
    def team_id(self) -> uuid.UUID:
        return uuid.UUID(self.team.team)

    @property
    def alice_id(self) -> uuid.UUID:
        return self.team.alice_id

    @property
    def bob_id(self) -> uuid.UUID:
        return uuid.UUID(self.team.bob["id"])

    @property
    def manager(self) -> SessionManager:
        manager: SessionManager = self.app.state.bench_sessions
        return manager

    @property
    def media(self) -> LocalMediaRegistry:
        media: LocalMediaRegistry = self.app.state.bench_media
        return media

    async def started(self, headers: dict[str, str], *part_ids: uuid.UUID) -> uuid.UUID:
        body = {
            "mode": "real",
            "config": {"provider": LOCAL_MEDIA, "part_ids": [str(p) for p in part_ids]},
        }
        url = self.team.url("bench", "sessions")
        response = await self.client.post(url, headers=headers, json=body)
        assert response.status_code == 201, response.text
        return uuid.UUID(response.json()["data"]["id"])

    def cam(self, owner: uuid.UUID, camera: uuid.UUID | None = None) -> CameraSession:
        """A camera session made by hand (no session started): the robot's two cameras."""
        return CameraSession(
            session_id=uuid.uuid4(),
            owner_id=owner,
            root_id=self.robot,
            camera_id=camera or self.cam1,
            recording_run=None,
            part_ids=(self.cam1, self.cam2),
        )


async def _tll_entity(
    client: AsyncClient, team: _Team, headers: dict[str, str], body: dict[str, Any]
) -> uuid.UUID:
    response = await client.post(
        team.url("hardware", "entities"),
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json=body,
    )
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["data"]["entity"]["id"])


async def _tll_part(rig: _TllRig, name: str) -> uuid.UUID:
    body = {"kind": "part", "name": name, "parent_id": str(rig.robot)}
    return await _tll_entity(rig.client, rig.team, rig.alice, body)


@pytest.fixture
async def tll(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[_TllRig]:
    team = await _team(client, alice_headers, bob_headers)
    manager: SessionManager = app.state.bench_sessions
    monkeypatch.setattr(manager, "_evaluator_factory", None)  # nothing is judged here
    monkeypatch.setattr(app.state.write_ups, "complete", None)  # no model is ever called
    robot = await _tll_entity(client, team, alice_headers, {"kind": "robot", "name": "camera rig"})
    cam1, _ = await camera_part(
        client, team.project_id, alice_headers, name="cam_front", binding="TLL-1", parent_id=robot
    )
    cam2, _ = await camera_part(
        client, team.project_id, alice_headers, name="cam_wrist", binding="TLL-2", parent_id=robot
    )
    body = {"kind": "part", "name": "wheel_encoder", "parent_id": str(robot)}
    encoder = await _tll_entity(client, team, alice_headers, body)
    yield _TllRig(client, app, team, alice_headers, bob_headers, robot, cam1, cam2, encoder)
    await app.state.write_ups.aclose()
    await manager.aclose_all()


# ----------------------------------------------------------------------------- the fakes


def _tll_jpeg(shade: int, size: tuple[int, int] = (1280, 720)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (shade, shade, shade)).save(out, format="JPEG")
    return out.getvalue()


def _tll_raw(*offsets_s: float) -> tuple[RawStill, ...]:
    return tuple(
        RawStill(at_us=_TLL_AT_US + int(offset * _TLL_S), jpeg=_tll_jpeg(40 + 20 * n), index=n)
        for n, offset in enumerate(offsets_s)
    )


@dataclass
class _TllBroker:
    """The still broker's `ask`, answering what it is given (or raising)."""

    stills: tuple[RawStill, ...] = field(default_factory=lambda: _tll_raw(-1.0, 0.0, 1.0))
    error: Exception | None = None
    asks: list[dict[str, Any]] = field(default_factory=list)

    async def ask(self, **kwargs: Any) -> tuple[RawStill, ...]:
        self.asks.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.stills


class _TllBuffer(InMemoryTelemetryBuffer):
    """The in-memory buffer, noting every part it is read for (and raising when told to)."""

    def __init__(self, *, fail: bool = False) -> None:
        super().__init__()
        self.read: list[uuid.UUID] = []
        self.fail = fail

    async def signal_names(self, project_id: uuid.UUID, entity_id: uuid.UUID) -> list[str]:
        self.read.append(entity_id)
        if self.fail:
            raise RuntimeError("buffer down")
        return await super().signal_names(project_id, entity_id)

    async def recent(
        self,
        project_id: uuid.UUID,
        entity_id: uuid.UUID,
        signal: str,
        *,
        limit: int | None = None,
        since: datetime | None = None,
    ) -> list[RecentSample]:
        self.read.append(entity_id)
        return await super().recent(project_id, entity_id, signal, limit=limit, since=since)

    async def put(
        self, project: uuid.UUID, part: uuid.UUID, signal: str, ago_s: float, value: float
    ) -> None:
        at = _TLL_AT - timedelta(seconds=ago_s)
        await self.append(project, part, signal, at, value, unit="%")


class _TllDeadDb:
    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("database down")


async def _tll_request(
    db: Any,
    rig: _TllRig,
    cam: CameraSession,
    *,
    buffer: _TllBuffer | None = None,
    broker: _TllBroker | None = None,
    subjects: Sequence[uuid.UUID] = (),
    question: str | None = None,
    trigger: LookTrigger = "finding",
    watch_stills: Sequence[LookStill] = (),
    moment: datetime = _TLL_AT,
) -> LookRequest | str:
    return await live_look_request(
        cast(AsyncSession, db),
        cam,
        team_id=rig.team_id,
        buffer=buffer or _TllBuffer(),
        broker=cast(Any, broker or _TllBroker()),
        project_id=rig.project,
        moment=moment,
        trigger=trigger,
        subjects=subjects,
        question=question,
        watch_stills=watch_stills,
    )


def _tll_built(result: LookRequest | str) -> LookRequest:
    assert isinstance(result, LookRequest), result
    return result


# ------------------------------------------------------------------------ camera_session


async def test_camera_session_finds_the_owners_session_and_the_asked_camera(
    tll: _TllRig,
) -> None:
    session = await tll.started(tll.alice, tll.cam1, tll.cam2)
    record = tll.manager.get(tll.project, session)
    assert record.subject is not None and record.subject.root_id == tll.robot

    def found(part_id: uuid.UUID | None) -> CameraSession | None:
        return camera_session(
            tll.manager,
            tll.media,
            project_id=tll.project,
            owner_id=tll.alice_id,
            root_id=tll.robot,
            part_id=part_id,
        )

    asked = found(tll.cam2)
    assert asked is not None
    assert (asked.session_id, asked.owner_id, asked.root_id) == (session, tll.alice_id, tll.robot)
    assert asked.camera_id == tll.cam2 and asked.recording_run is None
    assert set(asked.part_ids) == {tll.cam1, tll.cam2}
    first = record.subject.part_ids[0]
    for part_id in (None, tll.encoder, uuid.uuid4()):
        other = found(part_id)
        assert other is not None and other.camera_id == first


async def test_camera_session_names_the_run_the_session_records_now(tll: _TllRig) -> None:
    session = await tll.started(tll.alice, tll.cam1)
    run = _sub_run(session)

    def found(captures: Any) -> CameraSession | None:
        return camera_session(
            tll.manager,
            tll.media,
            project_id=tll.project,
            owner_id=tll.alice_id,
            root_id=tll.robot,
            part_id=tll.cam1,
            captures=captures,
        )

    recording = found(_sub_captures(run))
    assert recording is not None and recording.recording_run == run.id
    stopped = found(_sub_captures(_sub_run(session, "completed")))
    assert stopped is not None and stopped.recording_run is None
    elsewhere = found(_sub_captures(_sub_run(uuid.uuid4())))
    assert elsewhere is not None and elsewhere.recording_run is None


async def test_camera_session_is_none_for_a_teammate_another_root_an_unbound_or_ended_one(
    tll: _TllRig,
) -> None:
    session = await tll.started(tll.alice, tll.cam1)

    def found(owner: uuid.UUID, root: uuid.UUID) -> CameraSession | None:
        return camera_session(
            tll.manager,
            tll.media,
            project_id=tll.project,
            owner_id=owner,
            root_id=root,
            part_id=None,
        )

    assert found(tll.alice_id, tll.robot) is not None
    assert found(tll.bob_id, tll.robot) is None  # a teammate is never the owner
    assert found(tll.alice_id, tll.encoder) is None
    assert found(tll.alice_id, uuid.uuid4()) is None
    conn = tll.media.get(tll.project, session)
    assert conn is not None
    tll.media.drop(conn)
    assert found(tll.alice_id, tll.robot) is None  # no bound connection
    tll.media.bind(tll.project, session, conn)
    await tll.manager.stop(tll.project, session)
    assert found(tll.alice_id, tll.robot) is None  # ended


async def test_camera_sessions_of_answers_every_owners_session_holding_the_camera(
    tll: _TllRig,
) -> None:
    mine = await tll.started(tll.alice, tll.cam1, tll.cam2)
    theirs = await tll.started(tll.bob, tll.cam1)

    def held(camera: uuid.UUID) -> tuple[CameraSession, ...]:
        return camera_sessions_of(tll.manager, tll.media, project_id=tll.project, camera_id=camera)

    both = held(tll.cam1)
    assert {(row.session_id, row.owner_id) for row in both} == {
        (mine, tll.alice_id),
        (theirs, tll.bob_id),
    }
    assert all(row.camera_id == tll.cam1 and row.root_id == tll.robot for row in both)
    assert [row.session_id for row in held(tll.cam2)] == [mine]
    assert held(tll.encoder) == () and held(uuid.uuid4()) == ()
    await tll.manager.stop(tll.project, theirs)
    assert [row.session_id for row in held(tll.cam1)] == [mine]


# --------------------------------------------------------------------- live_look_request


async def test_a_request_is_the_owners_look_at_the_camera_of_the_session(
    tll: _TllRig, db: AsyncSession
) -> None:
    session = await tll.started(tll.alice, tll.cam1, tll.cam2)
    cam = camera_session(
        tll.manager,
        tll.media,
        project_id=tll.project,
        owner_id=tll.alice_id,
        root_id=tll.robot,
        part_id=tll.cam1,
    )
    assert cam is not None
    broker = _TllBroker()

    request = _tll_built(
        await _tll_request(
            db, tll, cam, broker=broker, subjects=[tll.encoder], question="Is the lid open?"
        )
    )

    assert (request.project_id, request.team_id, request.billed_user) == (
        tll.project,
        tll.team_id,
        tll.alice_id,
    )
    assert (request.bucket, request.root_id, request.recorded) == (session, tll.robot, False)
    assert request.recording_run is None and request.scan is None and request.watch is False
    assert (request.moment, request.trigger, request.question) == (
        _TLL_AT,
        "finding",
        "Is the lid open?",
    )
    assert (request.camera.label, request.camera.part_id, request.camera.name) == (
        "P1",
        tll.cam1,
        "cam_front",
    )
    assert [(p.label, p.part_id) for p in request.offered] == [
        ("P1", tll.cam1),
        ("P2", tll.encoder),
        ("P3", tll.cam2),
    ]
    assert broker.asks == [
        {
            "billed_user": tll.alice_id,
            "project_id": tll.project,
            "session_id": session,
            "part_id": tll.cam1,
            "mode": "ring",
            "at_us": _TLL_AT_US,
            "count": 3,
            "max_width": 640,
            "max_height": 360,
        }
    ]


async def test_the_offered_parts_are_at_most_eight_one_line_and_redacted(
    tll: _TllRig, db: AsyncSession
) -> None:
    long_name = "first line\nsecond line " + "n" * 120
    extras = [await _tll_part(tll, long_name)]
    extras += [await _tll_part(tll, f"part_{n}") for n in range(8)]
    secret = await _tll_part(tll, "api_key=sk-live-Zq81mX0pL4vR7tY2wB9nC3dF6gH5jK")

    request = _tll_built(
        await _tll_request(db, tll, tll.cam(tll.alice_id), subjects=[secret, tll.cam1, *extras])
    )

    assert len(request.offered) == 8
    assert [p.label for p in request.offered] == [f"P{n}" for n in range(1, 9)]
    assert [p.part_id for p in request.offered] == [tll.cam1, secret, *extras[:6]]
    for part in request.offered:
        assert len(part.name) <= 80 and "\n" not in part.name and part.name == part.name.strip()
    assert "Zq81mX0pL4vR7tY2wB9nC3dF6gH5jK" not in request.offered[1].name
    assert request.offered[2].name.startswith("first line second line n")


async def test_the_numbers_are_the_newest_sample_at_or_before_the_moment_within_two_seconds(
    tll: _TllRig, db: AsyncSession
) -> None:
    buffer = _TllBuffer()
    await buffer.put(tll.project, tll.cam1, "brightness", 0.5, 41.0)
    await buffer.put(tll.project, tll.cam1, "brightness", 0.25, 42.0)
    await buffer.put(tll.project, tll.cam1, "brightness", -0.3, 99.0)  # after the moment
    await buffer.put(tll.project, tll.cam1, "frame_rate", 3.0, 15.0)  # too old
    at = _TLL_AT - timedelta(seconds=1)
    await buffer.append(tll.project, tll.encoder, "ticks", at, 7.0)  # no unit

    request = _tll_built(
        await _tll_request(db, tll, tll.cam(tll.alice_id), buffer=buffer, subjects=[tll.encoder])
    )

    assert request.numbers == {
        "P1": {"brightness": (42.0, "%", 250)},
        "P2": {"ticks": (7.0, "", 1000)},
    }


async def test_the_numbers_are_bounded_per_part_in_all_and_in_bytes(
    tll: _TllRig, db: AsyncSession
) -> None:
    extras = [await _tll_part(tll, f"extra_{n}") for n in range(3)]
    parts = [tll.cam1, tll.cam2, tll.encoder, *extras]
    buffer = _TllBuffer()
    for part in parts:
        for n in range(20):
            await buffer.put(tll.project, part, f"s{n:02d}", 0.1, float(n))
    cam = tll.cam(tll.alice_id)

    request = _tll_built(
        await _tll_request(db, tll, cam, buffer=buffer, subjects=[tll.encoder, *extras])
    )

    assert all(len(signals) <= 16 for signals in request.numbers.values())
    assert sum(len(signals) for signals in request.numbers.values()) == 64
    long_buffer = _TllBuffer()
    for n in range(16):
        await long_buffer.put(tll.project, tll.cam1, f"{'x' * 120}_{n:02d}", 0.1, 1.0)
        await long_buffer.put(tll.project, tll.cam2, f"{'y' * 120}_{n:02d}", 0.1, 1.0)
    wide = _tll_built(await _tll_request(db, tll, cam, buffer=long_buffer))
    assert 0 < len(json.dumps(wide.numbers)) <= 4096
    assert sum(len(signals) for signals in wide.numbers.values()) < 32


async def test_the_stills_nearest_the_moment_and_a_second_either_side_are_kept_and_fitted(
    tll: _TllRig, db: AsyncSession
) -> None:
    broker = _TllBroker(stills=_tll_raw(-2.0, -0.9, 0.1, 1.2))

    request = _tll_built(await _tll_request(db, tll, tll.cam(tll.alice_id), broker=broker))

    offsets = [still.at_us - _TLL_AT_US for still in request.stills]
    assert offsets == [-900_000, 100_000, 1_200_000]
    for still in request.stills:
        assert (still.width, still.height) == (640, 360)
        assert still.jpeg[:2] == b"\xff\xd8" and len(still.jpeg) <= 160 * 1024


async def test_a_still_that_is_not_a_picture_is_dropped_and_none_left_is_no_picture(
    tll: _TllRig, db: AsyncSession
) -> None:
    good, bad = _tll_raw(0.0)[0], RawStill(at_us=_TLL_AT_US + _TLL_S, jpeg=b"not a jpeg", index=1)
    cam = tll.cam(tll.alice_id)

    kept = _tll_built(await _tll_request(db, tll, cam, broker=_TllBroker(stills=(good, bad))))
    assert [still.at_us for still in kept.stills] == [_TLL_AT_US]
    assert await _tll_request(db, tll, cam, broker=_TllBroker(stills=(bad,))) == "no_picture"
    assert await _tll_request(db, tll, cam, broker=_TllBroker(stills=())) == "no_picture"


async def test_watch_stills_are_used_as_given_and_the_broker_is_not_asked(
    tll: _TllRig, db: AsyncSession
) -> None:
    stills = [
        LookStill(at_us=_TLL_AT_US + n, jpeg=_tll_jpeg(90, (320, 180)), width=320, height=180)
        for n in range(2)
    ]
    broker = _TllBroker()
    cam = tll.cam(tll.alice_id)

    request = _tll_built(
        await _tll_request(db, tll, cam, broker=broker, trigger="watch", watch_stills=stills)
    )

    assert request.stills == tuple(stills) and request.watch is True
    assert request.trigger == "watch" and broker.asks == []


# ------------------------------------------------------------------------------- the scope


async def test_the_bound_scope_is_the_owners_even_in_a_task_with_no_turn(
    tll: _TllRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[GraphReadScope] = []
    real = bind_scope

    @contextmanager
    def spy(scope: GraphReadScope) -> Iterator[None]:
        seen.append(scope)
        with real(scope):
            yield

    monkeypatch.setattr(look_live, "bind_scope", spy)
    request = _tll_request(db, tll, tll.cam(tll.bob_id), subjects=[tll.encoder])

    result = await asyncio.get_running_loop().create_task(request, context=contextvars.Context())

    assert isinstance(result, LookRequest) and result.billed_user == tll.bob_id
    assert seen and all(scope.viewer_id == tll.bob_id for scope in seen)
    assert all(scope.project_id == tll.project for scope in seen)


async def test_a_part_out_of_the_graph_is_offered_to_its_onboarder_only(
    tll: _TllRig, db: AsyncSession
) -> None:
    hidden, _ = await camera_part(
        db, tll.project, tll.alice_id, name="secret_arm", binding="TLL-H1", in_graph=False
    )
    theirs = await tll.started(tll.bob, tll.cam1)
    bobs = camera_session(
        tll.manager,
        tll.media,
        project_id=tll.project,
        owner_id=tll.bob_id,
        root_id=tll.robot,
        part_id=None,
    )
    assert bobs is not None and bobs.session_id == theirs
    buffer = _TllBuffer()
    await buffer.put(tll.project, hidden, "brightness", 0.1, 12.0)

    alices = _tll_built(
        await _tll_request(db, tll, tll.cam(tll.alice_id), buffer=buffer, subjects=[hidden])
    )
    assert [p.part_id for p in alices.offered][:2] == [tll.cam1, hidden]
    assert alices.numbers["P2"] == {"brightness": (12.0, "%", 100)}

    buffer.read.clear()
    for_bob = _tll_built(await _tll_request(db, tll, bobs, buffer=buffer, subjects=[hidden]))
    assert hidden not in [p.part_id for p in for_bob.offered]
    assert [p.part_id for p in for_bob.offered] == [tll.cam1]
    assert hidden not in buffer.read  # the onboarder's ring is never read for a teammate


async def test_a_camera_hidden_from_the_owner_is_not_found_and_nothing_is_asked(
    tll: _TllRig, db: AsyncSession
) -> None:
    hidden, _ = await camera_part(
        db, tll.project, tll.alice_id, name="secret_cam", binding="TLL-H2", in_graph=False
    )
    broker, buffer = _TllBroker(), _TllBuffer()

    result = await _tll_request(db, tll, tll.cam(tll.bob_id, hidden), broker=broker, buffer=buffer)

    assert result == "not_found"
    assert broker.asks == [] and buffer.read == []
    unknown = await _tll_request(db, tll, tll.cam(tll.alice_id, uuid.uuid4()), broker=broker)
    assert unknown == "not_found" and broker.asks == []


# ------------------------------------------------------------------------- never raises


async def test_a_broker_that_raises_is_no_picture(tll: _TllRig, db: AsyncSession) -> None:
    broker = _TllBroker(error=RuntimeError("socket gone"))

    assert await _tll_request(db, tll, tll.cam(tll.alice_id), broker=broker) == "no_picture"


async def test_a_buffer_that_raises_leaves_the_numbers_out(tll: _TllRig, db: AsyncSession) -> None:
    buffer = _TllBuffer(fail=True)

    request = _tll_built(await _tll_request(db, tll, tll.cam(tll.alice_id), buffer=buffer))

    assert request.numbers == {} and len(request.stills) == 3


async def test_a_database_that_raises_is_failed(tll: _TllRig) -> None:
    assert await _tll_request(_TllDeadDb(), tll, tll.cam(tll.alice_id)) == "failed"


async def test_no_transaction_is_held_open_while_the_owners_app_is_asked_for_stills(
    tll: _TllRig, db: AsyncSession
) -> None:
    """The reads end before the wait for the app (up to 2 s): a pooled connection never sits
    idle in a transaction across it (review finding 15, the live half)."""
    open_at_ask: list[bool] = []

    class _TllWatchingBroker(_TllBroker):
        async def ask(self, **kwargs: Any) -> tuple[RawStill, ...]:
            open_at_ask.append(db.in_transaction())
            return await super().ask(**kwargs)

    cam = tll.cam(tll.alice_id)
    request = _tll_built(await _tll_request(db, tll, cam, broker=_TllWatchingBroker()))
    assert open_at_ask == [False]
    assert len(request.stills) == 3 and request.offered[0].part_id == cam.camera_id


async def test_a_naive_moment_is_failed_and_nothing_is_asked(
    tll: _TllRig, db: AsyncSession
) -> None:
    broker = _TllBroker()
    naive = _TLL_AT.replace(tzinfo=None)

    result = await _tll_request(db, tll, tll.cam(tll.alice_id), broker=broker, moment=naive)

    assert result == "failed" and broker.asks == []
