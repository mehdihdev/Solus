"""SOLUSDEV-330 P7-09 (P7 spec 1.8 "The scheduler"): when SOL looks outside a turn.

A finding of warning or worse, a scene-change change point on a camera, the cadence while a test
runs and a watch's burst each hand ONE look to the look function, billed to the camera session's
owner, through the guards. The hooks return at once and never raise into the evaluator, the
narrator's fan-out or the event sink. The real `LookCaller` on the replay adapter (no network, no
real model); a fake still broker; sessions made through the app as `test_look_live.py` makes them;
a fake clock for the scheduler and its guards.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fixtures.camera_part import camera_part
from fixtures.fake_arm import seed_fake_arm
from httpx import AsyncClient
from PIL import Image
from solus_api.agent.vision.bench_look import LOOK_EXPERT_LINE, LOOK_GUIDE_LINE, LookCaller
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.graph import kinds
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.livebench.local_media import LOCAL_MEDIA, LocalMediaRegistry
from solus_api.livebench.looks import look_scheduler
from solus_api.livebench.looks.look_guards import LookGuards
from solus_api.livebench.looks.look_scheduler import LookScheduler, change_sink, fan_out_raised
from solus_api.livebench.looks.look_types import (
    NO_DECODER,
    LookRequest,
    LookResult,
    StillDecoder,
)
from solus_api.livebench.looks.look_watch import WatchStarted
from solus_api.livebench.looks.still_broker import StillBroker
from solus_api.livebench.looks.still_port import RawStill, StillMode
from solus_api.livebench.sessions import SessionManager, SessionView
from solus_api.models import DataEvent, Domain, GraphEntity, SolMode, User
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_bench_look import PROVIDER, _TblAdapter, _TblGateway
from test_in_graph import _Team, _team
from test_sessions import FakeConn, _manager, _packet, _start
from test_window_evaluator import _evaluator, _stall, _streams

_TLSC_T0: Final = datetime(2026, 11, 22, 9, tzinfo=UTC)
_TLSC_LOGGER: Final = "solus_api.livebench.looks.look_scheduler"
type _TlscHook = Callable[[uuid.UUID, list[uuid.UUID]], Awaitable[None]]


def _tlsc_jpeg(size: tuple[int, int] = (640, 360)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (60, 90, 120)).save(out, format="JPEG")
    return out.getvalue()


_TLSC_JPEG: Final = _tlsc_jpeg()


class _TlscClock:
    """The scheduler's and the guards' time: it moves only when a test advances it."""

    def __init__(self) -> None:
        self.at = 0.0
        self._sleepers: list[tuple[float, asyncio.Future[None]]] = []

    def mono(self) -> float:
        return self.at

    def utc(self) -> datetime:
        return _TLSC_T0 + timedelta(seconds=self.at)

    async def sleep(self, seconds: float) -> None:
        if seconds <= 0:
            await asyncio.sleep(0)
            return
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._sleepers.append((self.at + seconds, future))
        await future

    def _parked(self) -> int:
        self._sleepers = [(at, f) for at, f in self._sleepers if not f.done()]
        return len(self._sleepers)

    async def advance(self, seconds: float, step: float = 0.5) -> None:
        """Moves time in steps; after each, waits (real time) until what woke has parked again."""
        end = self.at + seconds
        while self.at < end - 1e-9:
            parked = self._parked()
            self.at = min(end, self.at + step)
            for at, future in list(self._sleepers):
                if at <= self.at + 1e-9 and not future.done():
                    future.set_result(None)
            deadline = time.monotonic() + 2.0
            await asyncio.sleep(0.005)
            while self._parked() < parked and time.monotonic() < deadline:
                await asyncio.sleep(0.005)


class _TlscBroker(StillBroker):
    """The still broker: a port for every camera until `port` is False; each ask answered."""

    def __init__(self) -> None:
        super().__init__()
        self.port = True
        self.asks: list[dict[str, Any]] = []

    def has_port(self, project_id: uuid.UUID, session_id: uuid.UUID, part_id: uuid.UUID) -> bool:
        return self.port

    async def ask(
        self,
        *,
        billed_user: uuid.UUID,
        project_id: uuid.UUID,
        session_id: uuid.UUID,
        part_id: uuid.UUID,
        mode: StillMode,
        at_us: int,
        count: int,
        max_width: int,
        max_height: int,
    ) -> tuple[RawStill, ...]:
        self.asks.append(
            {"user": billed_user, "session": session_id, "part": part_id, "mode": mode}
            | {"at_us": at_us, "count": count, "size": (max_width, max_height)}
        )
        if not self.port:
            return ()
        return tuple(RawStill(at_us=at_us + n, jpeg=_TLSC_JPEG, index=n) for n in range(count))


@dataclass
class _TlscRig:
    client: AsyncClient
    app: FastAPI
    team: _Team
    alice: dict[str, str]
    bob: dict[str, str]
    robot: uuid.UUID
    cam1: uuid.UUID
    encoder: uuid.UUID
    maker: async_sessionmaker[AsyncSession]
    clock: _TlscClock
    guards: LookGuards
    adapter: _TblAdapter
    gateway: _TblGateway
    broker: _TlscBroker
    scheduler: LookScheduler
    sessionmakes: list[int] = field(default_factory=list)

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
        response = await self.client.post(
            self.team.url("bench", "sessions"), headers=headers, json=body
        )
        assert response.status_code in (200, 201), response.text  # 200: the owner's own, again
        return uuid.UUID(response.json()["data"]["id"])

    def calls(self, session: uuid.UUID) -> dict[str, int]:
        return self.manager.model_calls(self.project, session)

    def view(self, session: uuid.UUID, owner: uuid.UUID | None = None, **kw: Any) -> SessionView:
        return SessionView(self.project, session, self.robot, owner, {}, **kw)

    async def events(self, event_type: str) -> list[dict[str, Any]]:
        async with self.maker() as db:
            rows = await db.scalars(select(DataEvent).where(DataEvent.event_type == event_type))
            return [dict(row.payload) for row in rows]

    async def user(self, **values: Any) -> None:
        async with self.maker() as db:
            await db.execute(update(User).where(User.id == self.alice_id).values(**values))
            await db.commit()


async def _tlsc_entity(
    rig_client: AsyncClient, team: _Team, headers: dict[str, str], body: dict[str, Any]
) -> uuid.UUID:
    response = await rig_client.post(
        team.url("hardware", "entities"),
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json=body,
    )
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["data"]["entity"]["id"])


class _TlscMaker:
    """The scheduler's sessionmaker, counting each session it makes."""

    def __init__(self, inner: async_sessionmaker[AsyncSession], made: list[int]) -> None:
        self._inner, self._made = inner, made

    def __call__(self) -> AsyncSession:
        self._made.append(1)
        return self._inner()


async def _tlsc_build(
    client: AsyncClient,
    app: FastAPI,
    engine: AsyncEngine,
    alice: dict[str, str],
    bob: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    caller: Any = None,
) -> _TlscRig:
    team = await _team(client, alice, bob)
    manager: SessionManager = app.state.bench_sessions
    monkeypatch.setattr(manager, "_evaluator_factory", None)  # the sessions judge nothing here
    monkeypatch.setattr(app.state.write_ups, "complete", None)  # no write-up model call
    robot = await _tlsc_entity(client, team, alice, {"kind": "robot", "name": "camera rig"})
    cam1, _ = await camera_part(
        client, team.project_id, alice, name="cam_front", binding="TLSC-1", parent_id=robot
    )
    body = {"kind": "part", "name": "wheel_encoder", "parent_id": str(robot)}
    encoder = await _tlsc_entity(client, team, alice, body)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    clock, adapter, gateway, made = _TlscClock(), _TblAdapter(), _TblGateway(), list[int]()
    guards = LookGuards(now=clock.mono)
    real = LookCaller(
        gateway, maker, InMemorySecretStore(), None, None, adapters={PROVIDER: adapter}
    )
    counted: Any = _TlscMaker(maker, made)
    buffer = InMemoryTelemetryBuffer()
    scheduler = LookScheduler(
        caller or real, counted, buffer, guards, now=clock.utc, sleep=clock.sleep
    )
    broker = _TlscBroker()
    scheduler.attach(
        manager=manager,
        media=app.state.bench_media,
        broker=broker,
        artifacts=app.state.artifact_store,
        captures=None,
    )
    rig = _TlscRig(
        client,
        app,
        team,
        alice,
        bob,
        robot,
        cam1,
        encoder,
        maker,
        clock,
        guards,
        adapter,
        gateway,
        broker,
        scheduler,
        made,
    )
    await rig.user(data_collection_consent=True)
    return rig


@pytest.fixture
async def tlsc(
    client: AsyncClient,
    app: FastAPI,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[_TlscRig]:
    rig = await _tlsc_build(client, app, engine, alice_headers, bob_headers, monkeypatch)
    try:
        yield rig
    finally:
        await rig.scheduler.aclose()
        await rig.manager.aclose_all()


async def _tlsc_eventually(check: Callable[[], bool], seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "the condition never held"
        await asyncio.sleep(0.02)


async def _tlsc_quiet(rig: _TlscRig) -> None:
    """Real time for what was armed to run; the clock does not move."""
    await asyncio.sleep(0.3)


async def _tlsc_finding(rig: _TlscRig, **attrs: Any) -> uuid.UUID:
    """A finding row as a raise leaves it: an observer warning on the encoder, open."""
    base: dict[str, Any] = {
        "rule_id": "stream_gap",
        "severity": "warning",
        "status": "open",
        "source": "observer",
        "subjects": [str(rig.encoder)],
        "evidence": {"robot_id": str(rig.robot)},
        "last_seen": rig.clock.utc().isoformat(),
    }
    async with rig.maker() as db:
        row = GraphEntity(
            project_id=rig.project,
            kind=kinds.FINDING,
            domain=Domain.ELECTRICAL,
            origin="system",
            name="finding",
            attrs={**base, **attrs},
        )
        db.add(row)
        await db.commit()
        return row.id


def _tlsc_hook(rig: _TlscRig, session: uuid.UUID) -> _TlscHook:
    hook = rig.scheduler.bound(rig.view(session, rig.alice_id))
    assert hook is not None
    return hook


def _tlsc_change(signal: str, at: datetime, kind: str = "change_point") -> dict[str, Any]:
    return {
        "kind": kind,
        "device_id": "usb:TLSC-1",
        "signal": signal,
        "at": at.isoformat(),
        "value": 1.0,
        "detail": {},
    }


def _tlsc_us(at: datetime) -> int:
    return (at - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)


# ---------------------------------------------------------------------------- a finding


async def _tlsc_arm(rig: _TlscRig) -> tuple[Any, uuid.UUID]:
    """The fake arm in the rig's project, a camera on it and the owner's camera session of it."""
    async with rig.maker() as db:
        arm = await seed_fake_arm(db, rig.project, user_id=None)
        await db.commit()
    cam, _ = await camera_part(
        rig.client, rig.project, rig.alice, name="arm_cam", binding="TLSC-9", parent_id=arm.robot
    )
    return arm, await rig.started(rig.alice, cam)


@pytest.mark.parametrize(
    ("mode", "line"), [(SolMode.GUIDE, LOOK_GUIDE_LINE), (SolMode.EXPERT, LOOK_EXPERT_LINE)]
)
async def test_a_warning_from_a_real_tick_makes_one_look_billed_to_the_owner_in_their_mode(
    tlsc: _TlscRig, mode: SolMode, line: str
) -> None:
    await tlsc.user(sol_mode=mode)
    arm, session = await _tlsc_arm(tlsc)
    heard: list[tuple[uuid.UUID, list[uuid.UUID]]] = []

    async def narrator(root: uuid.UUID, ids: list[uuid.UUID]) -> None:
        heard.append((root, list(ids)))

    view = SessionView(tlsc.project, session, arm.robot, tlsc.alice_id, {arm.parts[2]: _streams(3)})
    buffer = InMemoryTelemetryBuffer()
    evaluator = _evaluator(
        tlsc.maker, buffer, on_raised=fan_out_raised(narrator, tlsc.scheduler.bound(view))
    )
    await _stall(buffer, tlsc.project, arm, 3, start=0.0, seconds=1.5)

    raised = await evaluator.tick(view)

    assert raised and heard == [(arm.robot, raised)]
    await _tlsc_eventually(lambda: tlsc.calls(session).get("look") == 1)
    (call,) = tlsc.gateway.calls
    assert call["user_id"] == tlsc.alice_id and call["purpose"] == "look"
    assert line in call["query"]
    (event,) = await tlsc.events("bench.look")
    assert event["session_id"] == str(session) and event["trigger"] == "finding"
    assert event["outcome"] == "looked" and event["raised"] is False and event["finding_id"] is None


async def test_the_narrator_hears_the_same_ids_whatever_the_other_hook_does() -> None:
    heard: list[tuple[uuid.UUID, list[uuid.UUID]]] = []

    async def narrator(root: uuid.UUID, ids: list[uuid.UUID]) -> None:
        heard.append((root, ids))

    async def raising(root: uuid.UUID, ids: list[uuid.UUID]) -> None:
        raise RuntimeError("the scheduler is down")

    root, ids = uuid.uuid4(), [uuid.uuid4(), uuid.uuid4()]
    for hooks in ((narrator, raising), (raising, narrator)):
        fanned = fan_out_raised(*hooks)
        assert fanned is not None
        await fanned(root, ids)
    assert heard == [(root, ids), (root, ids)]
    only = fan_out_raised(None, narrator)
    assert only is not None
    await only(root, ids)
    other = fan_out_raised(narrator, None)
    assert other is not None
    await other(root, ids)
    assert len(heard) == 4 and fan_out_raised(None, None) is None


async def test_the_hook_returns_at_once_reads_nothing_and_never_holds_the_tick(
    tlsc: _TlscRig,
) -> None:
    tlsc.adapter.hang = True  # the provider sleeps: a look takes long
    arm, session = await _tlsc_arm(tlsc)
    view = SessionView(tlsc.project, session, arm.robot, tlsc.alice_id, {arm.parts[2]: _streams(3)})
    hook = tlsc.scheduler.bound(view)
    assert hook is not None
    finding = await _tlsc_finding(tlsc, subjects=[str(arm.parts[2])])
    before = len(tlsc.sessionmakes)
    started = time.perf_counter()
    await hook(arm.robot, [finding])
    assert time.perf_counter() - started < 0.05
    assert len(tlsc.sessionmakes) == before  # no database read inside the hook

    async def narrator(root: uuid.UUID, ids: list[uuid.UUID]) -> None:
        return None

    buffer = InMemoryTelemetryBuffer()
    await _stall(buffer, tlsc.project, arm, 3, start=0.0, seconds=1.5)
    await _evaluator(tlsc.maker, buffer, on_raised=narrator).tick(view)  # the first raise

    async def timed(on_raised: _TlscHook | None) -> float:
        started = time.perf_counter()
        await _evaluator(tlsc.maker, buffer, on_raised=on_raised).tick(view)
        return time.perf_counter() - started

    alone = await timed(narrator)
    both = await timed(fan_out_raised(narrator, hook))
    assert both < alone + 0.5


async def test_only_an_open_observer_warning_heard_once_makes_a_look(tlsc: _TlscRig) -> None:
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    hook = _tlsc_hook(tlsc, session)
    ignored = [
        await _tlsc_finding(tlsc, severity="info"),
        await _tlsc_finding(tlsc, source="checker"),
        await _tlsc_finding(tlsc, rule_id="sol_look", source="sol"),
        await _tlsc_finding(tlsc, status="dismissed"),
        await _tlsc_finding(tlsc, evidence={"recorded": True, "session_id": str(uuid.uuid4())}),
    ]
    await hook(tlsc.robot, ignored)
    await _tlsc_quiet(tlsc)
    assert tlsc.gateway.calls == []
    good = await _tlsc_finding(tlsc, severity="critical")
    await hook(tlsc.robot, [good])
    await _tlsc_eventually(lambda: tlsc.calls(session).get("look") == 1)
    await tlsc.clock.advance(6)
    await hook(tlsc.robot, [good])  # a re-raise of a heard id
    await _tlsc_quiet(tlsc)
    await tlsc.clock.advance(6)
    assert len(tlsc.gateway.calls) == 1
    assert tlsc.broker.asks[0]["mode"] == "ring" and tlsc.broker.asks[0]["user"] == tlsc.alice_id


# ---------------------------------------------------------------------------- a change


async def test_a_scene_change_on_the_camera_makes_one_look_at_the_events_time(
    tlsc: _TlscRig,
) -> None:
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    ring = tlsc.app.state.bench_events
    sink = change_sink(ring.record, tlsc.scheduler)
    first = tlsc.clock.utc() - timedelta(seconds=2)
    sink(tlsc.project, _tlsc_change("scene_change", first), tlsc.cam1)
    await _tlsc_eventually(lambda: len(tlsc.gateway.calls) == 1)
    assert tlsc.broker.asks[-1]["at_us"] == _tlsc_us(first)
    await tlsc.clock.advance(6)
    second = tlsc.clock.utc()
    sink(tlsc.project, _tlsc_change("cam.scene_change", second), tlsc.cam1)
    await _tlsc_eventually(lambda: len(tlsc.gateway.calls) == 2)
    assert tlsc.broker.asks[-1]["at_us"] == _tlsc_us(second)
    await tlsc.clock.advance(6)
    at = tlsc.clock.utc()
    sink(tlsc.project, _tlsc_change("scene_change_rate", at), tlsc.cam1)
    sink(tlsc.project, _tlsc_change("scene_change", at, kind="threshold_breach"), tlsc.cam1)
    sink(tlsc.project, _tlsc_change("scene_change", at), tlsc.encoder)
    sink(tlsc.project, _tlsc_change("scene_change", at), None)
    await _tlsc_quiet(tlsc)
    await tlsc.clock.advance(6)
    assert len(tlsc.gateway.calls) == 2 and tlsc.calls(session) == {"look": 2}
    assert len(ring.recent(tlsc.project, 100)) == 6  # the ring recorded every event first


async def test_a_camera_two_owners_hold_makes_no_look_and_one_owner_looks_on_the_newest(
    tlsc: _TlscRig, caplog: pytest.LogCaptureFixture
) -> None:
    mine = await tlsc.started(tlsc.alice, tlsc.cam1)
    theirs = await tlsc.started(tlsc.bob, tlsc.cam1)
    caplog.set_level(logging.INFO, logger=_TLSC_LOGGER)
    tlsc.scheduler.hear_change(
        tlsc.project, _tlsc_change("scene_change", tlsc.clock.utc()), tlsc.cam1
    )
    await _tlsc_quiet(tlsc)
    assert tlsc.gateway.calls == [] and tlsc.calls(mine) == {} and tlsc.calls(theirs) == {}
    assert len([r for r in caplog.records if "owners" in r.getMessage()]) == 1
    await tlsc.manager.stop(tlsc.project, theirs)
    # the route answers the owner's own live session of the root again: one session an owner
    assert await tlsc.started(tlsc.alice, tlsc.cam1) == mine
    tlsc.scheduler.hear_change(
        tlsc.project, _tlsc_change("scene_change", tlsc.clock.utc()), tlsc.cam1
    )
    await _tlsc_eventually(lambda: tlsc.calls(mine).get("look") == 1)
    await _tlsc_quiet(tlsc)
    assert len(tlsc.gateway.calls) == 1 and tlsc.calls(theirs) == {}


async def test_an_inner_sink_that_raises_disables_the_observer_and_the_scheduler_still_hears() -> (
    None
):
    project, camera = uuid.uuid4(), uuid.uuid4()
    heard: list[tuple[uuid.UUID, dict[str, Any], uuid.UUID | None]] = []

    class _Hearing(LookScheduler):
        def hear_change(self, project_id: uuid.UUID, event: Any, entity: uuid.UUID | None) -> None:
            heard.append((project_id, dict(event), entity))

    def inner(project_id: uuid.UUID, event: dict[str, Any], entity: uuid.UUID | None) -> None:
        raise ValueError("the ring is full")

    scheduler = _Hearing(Mock(), Mock(), Mock(), LookGuards())
    observer = Mock()
    observer.add.return_value = [
        {"kind": "change_point", "device_id": "cam", "signal": "scene_change"}
    ]
    manager, _ = _manager(
        project,
        {"cam": camera},
        observer_factory=lambda: observer,
        event_sink=change_sink(inner, scheduler),
    )
    conn = FakeConn()
    await _start(manager, project, conn)
    await conn.drive(_packet("cam", 0, scene_change=1))
    await conn.drive(_packet("cam", 1, scene_change=1))
    await manager.aclose_all()
    observer.add.assert_called_once()  # disabled after the first raise, as before
    assert heard == [(project, observer.add.return_value[0], camera)]
    await scheduler.aclose()


# ---------------------------------------------------------------------------- the cadence


async def test_the_cadence_looks_only_while_a_test_runs(tlsc: _TlscRig) -> None:
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    await tlsc.clock.advance(12)
    assert tlsc.gateway.calls == []  # P7's product never sets test_running
    assert tlsc.scheduler.set_test_running(tlsc.project, session, True) is True
    await tlsc.clock.advance(16)  # looks 5, 10 and 15 s after the seam is switched on
    assert tlsc.calls(session) == {"look": 3}
    status = tlsc.scheduler.status(tlsc.project, session)
    assert status is not None and status.test_running and status.cadence_s == 5 and status.used == 3
    off = tlsc.scheduler.set_cadence(tlsc.project, session, 0)
    assert off is not None and off.cadence_s == 0
    await tlsc.clock.advance(15)
    assert tlsc.calls(session) == {"look": 3}
    sim = await _start(tlsc.manager, tlsc.project, FakeConn(), owner_user_id=tlsc.alice_id)
    assert tlsc.scheduler.set_test_running(tlsc.project, sim.id, True) is False
    await tlsc.manager.stop(tlsc.project, session)
    assert tlsc.scheduler.set_test_running(tlsc.project, session, True) is False
    assert tlsc.scheduler.set_test_running(tlsc.project, uuid.uuid4(), True) is False


# ---------------------------------------------------------------------------- skips


async def test_an_ownerless_a_sim_and_a_replay_session_never_look(tlsc: _TlscRig) -> None:
    assert tlsc.scheduler.bound(tlsc.view(uuid.uuid4(), None)) is None
    assert tlsc.scheduler.bound(tlsc.view(uuid.uuid4(), tlsc.alice_id, sim=True)) is None
    replay = await _start(
        tlsc.manager, tlsc.project, FakeConn(), mode="real", provider="replay",
        owner_user_id=tlsc.alice_id, robot_entity_id=tlsc.robot,
    )  # fmt: skip
    hook = _tlsc_hook(tlsc, replay.id)
    await hook(tlsc.robot, [await _tlsc_finding(tlsc)])
    await _tlsc_quiet(tlsc)
    assert tlsc.gateway.calls == [] and tlsc.calls(replay.id) == {}


async def test_a_held_owner_is_skipped_with_turn_said_once(tlsc: _TlscRig) -> None:
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    tlsc.scheduler.hold(tlsc.project, tlsc.alice_id)
    assert tlsc.scheduler.set_test_running(tlsc.project, session, True)
    await tlsc.clock.advance(16)
    assert tlsc.gateway.calls == []
    assert await tlsc.events("bench.look_skipped") == [
        {"session_id": str(session), "reason": "turn"}
    ]
    status = tlsc.scheduler.status(tlsc.project, session)
    assert status is not None and status.note == "turn"
    tlsc.scheduler.release(tlsc.project, tlsc.alice_id)
    await tlsc.clock.advance(6)
    assert tlsc.calls(session) == {"look": 1}


# ---------------------------------------------------------------------------- the watch
# (its own tests: test_look_watch.py)


async def _tlsc_watch(rig: _TlscRig, session: uuid.UUID) -> uuid.UUID:
    watch = await rig.scheduler.start_watch(
        rig.project, session, asker=rig.alice_id, team_id=rig.team_id, part_id=None, seconds=60
    )
    assert isinstance(watch, WatchStarted)
    return watch.watch_id


# ---------------------------------------------------------------------------- the recorded seam


@dataclass
class _TlscBuild:
    answer: Any
    asked: list[StillDecoder] = field(default_factory=list)

    async def __call__(self, db: AsyncSession, decoder: StillDecoder) -> Any:
        assert isinstance(db, AsyncSession)
        self.asked.append(decoder)
        return self.answer


def _tlsc_recorded(rig: _TlscRig, run: uuid.UUID) -> LookRequest:
    from solus_api.livebench.looks.look_types import LookStill, OfferedPart

    camera = OfferedPart(label="P1", part_id=rig.cam1, name="cam_front")
    return LookRequest(
        project_id=rig.project, team_id=rig.team_id, billed_user=rig.alice_id, bucket=run,
        recorded=True, recording_run=None, camera=camera, offered=(camera,), moment=rig.clock.utc(),
        stills=(LookStill(at_us=0, jpeg=_TLSC_JPEG, width=640, height=360),), numbers={},
        scan=None, question=None, trigger="asked", root_id=rig.robot,
    )  # fmt: skip


async def test_a_recorded_look_goes_through_its_own_bucket_build_and_count(
    tlsc: _TlscRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = uuid.uuid4()
    counted: list[tuple[uuid.UUID, uuid.UUID, str]] = []
    after: list[uuid.UUID] = []
    finding = uuid.uuid4()

    async def count_run_call(
        db: AsyncSession, project_id: uuid.UUID, run_id: uuid.UUID, kind: str
    ) -> None:
        counted.append((project_id, run_id, kind))

    async def keep_look(
        db: Any, artifacts: Any, request: Any, result: LookResult, *, look_id: uuid.UUID
    ) -> uuid.UUID | None:
        return finding if result.outcome == "raised" else None

    async def after_raise(db: AsyncSession, finding_id: uuid.UUID) -> None:
        after.append(finding_id)

    monkeypatch.setattr("solus_api.livebench.runs.store.count_run_call", count_run_call)
    monkeypatch.setattr(look_scheduler, "keep_look", keep_look)
    build = _TlscBuild(_tlsc_recorded(tlsc, run))
    assert tlsc.scheduler.decoder is NO_DECODER

    async def look(answer: Any = None, turn: Any = None) -> LookResult:
        return await tlsc.scheduler.look_recording(
            tlsc.project, run, asker=tlsc.alice_id, team_id=tlsc.team_id, build=answer or build,
            after_raise=after_raise, turn=turn, turn_id=None, mode=SolMode.GUIDE,
        )  # fmt: skip

    looked = await look()
    assert looked.outcome == "looked" and build.asked == [NO_DECODER]
    assert tlsc.guards.used((run, tlsc.alice_id)) == 1 and after == []
    assert counted == [(tlsc.project, run, "look")]
    await tlsc.clock.advance(6)
    tlsc.adapter.answer = json.dumps(
        {"sees": "A loose cable.", "concern": {"part": "P1", "what": "Cable loose."}}
    )
    raised = await look()
    assert raised.outcome == "raised" and after == [finding] and len(counted) == 2
    for outcome in ("h264_unavailable", "not_found"):
        refused = await look(_TlscBuild(outcome))
        assert refused == LookResult(outcome, None, None, 0, False)
    assert tlsc.guards.used((run, tlsc.alice_id)) == 2 and len(tlsc.gateway.calls) == 2
    events = await tlsc.events("bench.look")
    assert [e["run_id"] for e in events] == [str(run)] * 4


# ---------------------------------------------------------------------------- the end


async def test_a_session_that_ends_drops_its_record_and_aclose_cancels_everything(
    tlsc: _TlscRig,
) -> None:
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    assert tlsc.scheduler.set_test_running(tlsc.project, session, True)
    await tlsc.clock.advance(6)
    assert tlsc.guards.used(session) == 1
    await tlsc.manager.stop(tlsc.project, session)
    await tlsc.clock.advance(2)
    assert tlsc.guards.used(session) == 0 and tlsc.scheduler.status(tlsc.project, session) is None
    assert (tlsc.project, session) not in tlsc.scheduler._records
    await tlsc.clock.advance(10)
    assert tlsc.calls(session) == {"look": 1}
    live = await tlsc.started(tlsc.alice, tlsc.cam1)
    tlsc.adapter.hang = True
    assert tlsc.scheduler.set_test_running(tlsc.project, live, True)
    watch_id = await _tlsc_watch(tlsc, live)
    await tlsc.clock.advance(6)
    await _tlsc_eventually(lambda: len(tlsc.adapter.sent) >= 1)  # the watch's look hangs
    record_task = tlsc.scheduler._records[(tlsc.project, live)].task
    watch_task = tlsc.scheduler._watches[watch_id].task
    tasks = [task for task in (record_task, watch_task) if task is not None]
    assert len(tasks) == 2 and not any(task.done() for task in tasks)
    await asyncio.wait_for(tlsc.scheduler.aclose(), 5)
    assert all(task.done() and task.cancelled() for task in tasks)
    tlsc.scheduler.hear_change(
        tlsc.project, _tlsc_change("scene_change", tlsc.clock.utc()), tlsc.cam1
    )
    assert tlsc.scheduler.set_test_running(tlsc.project, live, True) is False
