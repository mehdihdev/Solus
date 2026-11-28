"""SOLUSDEV-72: the bench SessionManager — in-process LiveConnection sessions that
tee every packet into the existing TelemetryPlumbing sink (one telemetry path).

Pure unit tests: a fake tappable connection + the in-memory buffer/dict resolver.
Route-level coverage (auth, cross-tenant 404s, config validation) lives in
`test_bench_session_routes.py`.
"""

import asyncio
import logging
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fixtures.session_clocks import FrameArrivalClock, fixed_arrival_clock
from solus_api.agent.interfaces import TelemetryWindow, TelemetryWindowSummary
from solus_api.connectors.live import BatchCallback, LiveStatus
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.read_scope import GraphReadScope, bind_scope, current_scope
from solus_api.graph.resolver import DictEntityResolver
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.livebench.bench_subject_types import MAX_SUBJECT_PARTS, BenchSubject
from solus_api.livebench.findings.session_check_types import SessionChecks
from solus_api.livebench.sessions import (
    DEFAULT_CHANNELS_KEPT,
    SessionManager,
    SessionNotFoundError,
    SessionStillStartingError,
    SessionView,
    TooManySessionsError,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _packet(device: str, sec: float, **values: float) -> TelemetryPacket:
    return TelemetryPacket(device_id=device, timestamp=T0 + timedelta(seconds=sec), values=values)


class FakeConn:
    """A tappable LiveConnection double the manager can drive end to end."""

    #: What a real connection reports about its devices. A test sets it where it matters;
    #: the manager reads it with `getattr`, so an unset one is simply absent.
    device_facts: dict[str, Any]

    def __init__(self) -> None:
        self.tap: Any = None
        self.project_id: uuid.UUID | None = None
        self.window: TelemetryWindow | None = None
        self.callback: BatchCallback | None = None
        self.closed = False
        self._status = LiveStatus.DISCONNECTED

    async def subscribe(self, window: TelemetryWindow) -> str:
        self.window = window
        self._status = LiveStatus.CONNECTED
        return "h1"

    def on_batch(self, handle: str, callback: BatchCallback) -> None:
        self.callback = callback

    async def unsubscribe(self, handle: str) -> None:  # pragma: no cover - manager never calls
        raise AssertionError("manager must tear down via aclose, never unsubscribe")

    def status(self) -> LiveStatus:
        return self._status

    async def aclose(self) -> None:
        self.closed = True
        self._status = LiveStatus.DISCONNECTED

    async def drive(self, *packets: TelemetryPacket) -> None:
        self._status = LiveStatus.STREAMING
        for p in packets:
            await self.tap(p)


def _manager(
    project: uuid.UUID, resolved: dict[str, uuid.UUID] | None = None, **kwargs: Any
) -> tuple[SessionManager, TelemetryPlumbing]:
    mapping = {(project, dev): ent for dev, ent in (resolved or {}).items()}
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver(mapping))
    return SessionManager(plumbing, **{"clock": fixed_arrival_clock(T0), **kwargs}), plumbing


async def _start(manager: SessionManager, project: uuid.UUID, conn: FakeConn, **kwargs: Any) -> Any:
    async def open_conn() -> FakeConn:
        return conn

    defaults: dict[str, Any] = {
        "mode": "sim",
        "provider": "mujoco",
        "label": "test session",
        "open_conn": open_conn,
    }
    defaults.update(kwargs)
    return await manager.start(project, **defaults)


async def test_start_subscribes_taps_into_plumbing_and_counts() -> None:
    project, entity = uuid.uuid4(), uuid.uuid4()
    manager, plumbing = _manager(project, resolved={"demo/rod": entity})
    conn = FakeConn()
    record = await _start(manager, project, conn, window_seconds=2.0)

    assert record.status == "active"
    assert conn.window is not None and conn.window.duration_seconds == 2.0
    await conn.drive(_packet("demo/rod", 0.0, qvel=1.0), _packet("serial:mystery", 0.1, v=2.0))

    view = await plumbing.get_recent_values(project, entity)
    assert [p.value for s in view.signals for p in s.points] == [1.0]
    device_view = await plumbing.get_device_recent(project, "serial:mystery")
    assert device_view.signals  # the unresolved stream is viewable, keyed by device

    out = manager.get(project, record.id)
    assert out.counts == {"ingested": 1, "unresolved": 1}
    assert out.device_ids == ["demo/rod", "serial:mystery"]
    assert out.link == "streaming"


async def test_last_summary_is_retained_from_on_batch() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project)
    conn = FakeConn()
    record = await _start(manager, project, conn)
    assert conn.callback is not None
    await conn.callback(
        TelemetryWindowSummary(
            window_start=T0, window_end=T0 + timedelta(seconds=1), summary="1 signal(s)"
        )
    )
    out = manager.get(project, record.id)
    assert out.last_summary is not None and out.last_summary["summary"] == "1 signal(s)"


async def test_session_cap_refuses_and_open_failure_frees_the_slot() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project, max_active_per_project=1)
    await _start(manager, project, FakeConn())
    with pytest.raises(TooManySessionsError):
        await _start(manager, project, FakeConn())

    other = uuid.uuid4()

    async def broken_open() -> FakeConn:
        raise RuntimeError("no such simulator")

    with pytest.raises(RuntimeError):
        await manager.start(other, mode="sim", provider="mujoco", label="x", open_conn=broken_open)
    assert manager.list(other) == []  # the failed placeholder never lingers
    await _start(manager, other, FakeConn())  # and the slot is reusable


async def test_stop_is_idempotent_and_closes_the_connection() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project)
    conn = FakeConn()
    record = await _start(manager, project, conn)

    stopped = await manager.stop(project, record.id)
    assert stopped.status == "ended" and stopped.ended_at is not None
    assert conn.closed
    again = await manager.stop(project, record.id)  # idempotent, still the ended record
    assert again.status == "ended"


async def test_close_failure_logs_type_without_private_driver_text(caplog: Any) -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project)

    class BrokenClose(FakeConn):
        async def aclose(self) -> None:
            raise RuntimeError("/private/calibration-close-sentinel")

    record = await _start(manager, project, BrokenClose())
    stopped = await manager.stop(project, record.id)
    assert stopped.status == "ended"
    assert "RuntimeError" in caplog.text
    assert str(project) in caplog.text and str(record.id) in caplog.text
    assert "/private/calibration-close-sentinel" not in caplog.text


async def test_stop_while_starting_refuses() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project)
    gate: asyncio.Future[FakeConn] = asyncio.get_running_loop().create_future()

    async def slow_open() -> FakeConn:
        return await gate

    task = asyncio.create_task(
        manager.start(project, mode="sim", provider="mujoco", label="slow", open_conn=slow_open)
    )
    await asyncio.sleep(0)
    (pending,) = manager.list(project)
    with pytest.raises(SessionStillStartingError):
        await manager.stop(project, pending.id)
    gate.set_result(FakeConn())
    await task


async def test_lookup_is_project_scoped_and_unknown_ids_raise() -> None:
    project_a, project_b = uuid.uuid4(), uuid.uuid4()
    manager, _ = _manager(project_a)
    record = await _start(manager, project_a, FakeConn())

    with pytest.raises(SessionNotFoundError):
        manager.get(project_b, record.id)
    with pytest.raises(SessionNotFoundError):
        await manager.stop(project_b, record.id)
    with pytest.raises(SessionNotFoundError):
        manager.get(project_a, uuid.uuid4())


async def test_list_filters_by_status_and_mode_and_ended_ring_is_bounded() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project, ended_kept=2)
    kept = await _start(manager, project, FakeConn(), mode="real", provider="serial")
    for _ in range(3):
        record = await _start(manager, project, FakeConn())
        await manager.stop(project, record.id)

    assert {r.id for r in manager.list(project, status="active")} == {kept.id}
    assert [r.mode for r in manager.list(project, mode="real")] == ["real"]
    assert len(manager.list(project, status="ended")) == 2  # bounded, oldest evicted


async def test_aclose_all_closes_every_active_session() -> None:
    project_a, project_b = uuid.uuid4(), uuid.uuid4()
    manager, _ = _manager(project_a)
    conn_a, conn_b = FakeConn(), FakeConn()
    await _start(manager, project_a, conn_a)
    await _start(manager, project_b, conn_b)

    await manager.aclose_all()
    assert conn_a.closed and conn_b.closed
    assert manager.list(project_a, status="active") == []
    assert manager.list(project_b, status="active") == []


async def test_shutdown_closes_a_late_open_that_suppresses_cancellation() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project)
    entered = asyncio.Event()
    release = asyncio.Event()
    conn = FakeConn()

    async def opening() -> FakeConn:
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            return conn
        return conn

    task = asyncio.create_task(
        manager.start(project, mode="real", provider="robot", label="late", open_conn=opening)
    )
    await entered.wait()
    closing = asyncio.create_task(manager.aclose_all())
    await asyncio.sleep(0)
    release.set()
    await closing
    assert task.done()
    assert conn.closed
    assert manager.list(project, status="active") == []


async def test_subscribe_failure_closes_acquired_connection() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project)

    class Broken(FakeConn):
        async def subscribe(self, window: TelemetryWindow) -> str:
            raise ValueError("subscription unavailable")

    conn = Broken()
    with pytest.raises(ValueError):
        await _start(manager, project, conn)
    assert conn.closed
    assert manager.list(project, status="active") == []


async def test_cancellation_drains_thread_acquisition_and_closes_its_result() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project)
    entered, release = threading.Event(), threading.Event()
    conn = FakeConn()

    def acquire() -> FakeConn:
        entered.set()
        release.wait()
        return conn

    async def opening() -> FakeConn:
        return await asyncio.to_thread(acquire)

    task = asyncio.create_task(
        manager.start(project, mode="real", provider="robot", label="thread", open_conn=opening)
    )
    await asyncio.to_thread(entered.wait)
    task.cancel()
    await asyncio.sleep(0)
    try:
        assert not task.done(), "Cancellation must retain the real in-flight acquisition"
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    assert conn.closed
    assert manager.list(project, status="active") == []


async def test_repeated_cancellation_cannot_interrupt_acquired_connection_close() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project)
    entered, released, closing, closed = (asyncio.Event() for _ in range(4))

    class SlowClose(FakeConn):
        async def aclose(self) -> None:
            closing.set()
            await closed.wait()
            await super().aclose()

    conn = SlowClose()

    async def opening() -> FakeConn:
        entered.set()
        await released.wait()
        return conn

    task = asyncio.create_task(
        manager.start(project, mode="real", provider="robot", label="repeat", open_conn=opening)
    )
    await entered.wait()
    task.cancel()
    released.set()
    await closing.wait()
    task.cancel()
    await asyncio.sleep(0)
    try:
        assert not task.done()
    finally:
        closed.set()
        await asyncio.gather(task, return_exceptions=True)
    assert conn.closed


async def test_tap_binds_the_requesting_project_never_packet_content() -> None:
    # Isolation (§7): a session opened under project A must never feed project B,
    # no matter what device ids the stream claims.
    project_a, project_b = uuid.uuid4(), uuid.uuid4()
    entity_b = uuid.uuid4()
    mapping = {(project_b, "shared/dev"): entity_b}
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver(mapping))
    manager = SessionManager(plumbing)
    conn = FakeConn()

    async def open_conn() -> FakeConn:
        return conn

    await manager.start(project_a, mode="sim", provider="mujoco", label="a", open_conn=open_conn)
    await conn.drive(_packet("shared/dev", 0.0, v=1.0))

    assert (await plumbing.get_recent_values(project_b, entity_b)).signals == []
    assert (await plumbing.get_device_recent(project_a, "shared/dev")).signals  # under A


async def test_device_ids_are_bounded() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project, device_ids_kept=3)
    conn = FakeConn()
    record = await _start(manager, project, conn)
    await conn.drive(*(_packet(f"dev/{i}", float(i), v=1.0) for i in range(6)))
    out = manager.get(project, record.id)
    assert len(out.device_ids) == 3


# ── Phase-4 review fixes (SOLUSDEV-72) ──────────────────────────────────────────


class SlowCloseConn(FakeConn):
    """aclose yields once mid-teardown — the interleaving window of the race."""

    def __init__(self) -> None:
        super().__init__()
        self.close_entries = 0

    async def aclose(self) -> None:
        self.close_entries += 1
        await asyncio.sleep(0)  # park here so a concurrent stop can interleave
        await super().aclose()


async def test_concurrent_stops_tear_down_exactly_once() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project)
    conn = SlowCloseConn()
    record = await _start(manager, project, conn)

    first, second = await asyncio.gather(
        manager.stop(project, record.id), manager.stop(project, record.id)
    )
    assert first.status == "ended" and second.status == "ended"
    assert conn.close_entries == 1  # never double-closed
    assert len(manager.list(project, status="ended")) == 1  # never duplicated


async def test_dead_pump_session_frees_its_cap_slot() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project, max_active_per_project=1)
    dead = FakeConn()
    record = await _start(manager, project, dead)
    dead._status = LiveStatus.DISCONNECTED  # pump finished (duration/replay elapsed)

    replacement = await _start(manager, project, FakeConn())  # sweeps, not 409
    assert replacement.status == "active"
    swept = manager.get(project, record.id)
    assert swept.status == "ended"
    assert dead.closed  # its port/subprocess was actually released


async def test_repeated_cancel_during_subscribe_failure_cleanup_drains_close() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project)
    subscribing, closing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Deferred(FakeConn):
        async def subscribe(self, window: TelemetryWindow) -> str:
            subscribing.set()
            await asyncio.Event().wait()
            return "unused"

        async def aclose(self) -> None:
            closing.set()
            await release.wait()
            await super().aclose()

    conn = Deferred()
    task = asyncio.create_task(_start(manager, project, conn))
    await subscribing.wait()
    task.cancel()
    await closing.wait()
    task.cancel()
    await asyncio.sleep(0)
    try:
        assert not task.done()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    assert conn.closed


async def test_shutdown_waits_for_already_closing_session() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project)
    closing, release = asyncio.Event(), asyncio.Event()

    class Deferred(FakeConn):
        async def aclose(self) -> None:
            closing.set()
            await release.wait()
            await super().aclose()

    conn = Deferred()
    record = await _start(manager, project, conn)
    stop = asyncio.create_task(manager.stop(project, record.id))
    await closing.wait()
    shutdown = asyncio.create_task(manager.aclose_all())
    await asyncio.sleep(0)
    try:
        assert not shutdown.done()
    finally:
        release.set()
        await asyncio.gather(stop, shutdown)
    assert conn.closed


async def test_display_roles_require_observed_device_and_isolate_projects() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project)
    conn = FakeConn()
    conn.device_facts = {"channel_roles": {"device": {"health": "diagnostic", "other": "bogus"}}}
    record = await _start(manager, project, conn)
    assert manager.channel_roles(project, "device") == {}
    await conn.drive(_packet("device", 0, health=1))
    assert manager.channel_roles(project, "device") == {"health": "diagnostic"}
    assert manager.channel_roles(uuid.uuid4(), "device") == {}
    assert manager.channel_roles(project, "other") == {}
    await manager.stop(project, record.id)
    assert manager.channel_roles(project, "device") == {}


async def test_conflicting_session_channel_roles_remain_unknown() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project)
    for role in ("diagnostic", "primary"):
        conn = FakeConn()
        conn.device_facts = {"channel_roles": {"device": {"health": role}}}
        await _start(manager, project, conn)
        await conn.drive(_packet("device", 0, health=1))
    assert manager.channel_roles(project, "device") == {}
    await manager.aclose_all()


async def test_channel_display_needs_an_observed_device_and_agreeing_sessions() -> None:
    """SOLUSDEV-326: the config's per-channel display/range rides the role path — read only for
    a device this project's session observed, malformed declarations dropped, and two sessions
    that disagree leave the channel undeclared."""
    project = uuid.uuid4()
    manager, _ = _manager(project)
    angle = {"display": "angle", "range": {"min": -90, "max": 90}}
    conn = FakeConn()
    conn.device_facts = {
        "channel_display": {
            "device": {
                "j.position": angle,
                "j.state": {"display": "state"},
                "bad": {"display": "sparkline"},
                "null": {"display": None},
                "worse": {"range": {"min": 2, "max": 1}},
                "odd": {"display": "plot", "colour": "red"},
            }
        }
    }
    await _start(manager, project, conn)
    assert manager.channel_display(project, "device") == {}
    await conn.drive(_packet("device", 0, health=1))
    assert manager.channel_display(project, "device") == {
        "j.position": angle,
        "j.state": {"display": "state"},
    }
    assert manager.channel_display(uuid.uuid4(), "device") == {}
    other = FakeConn()
    other.device_facts = {
        "channel_display": {
            "device": {"j.position": {"display": "plot"}, "j.state": {"display": "state"}}
        }
    }
    await _start(manager, project, other)
    await other.drive(_packet("device", 0, health=1))
    assert manager.channel_display(project, "device") == {"j.state": {"display": "state"}}
    await manager.aclose_all()


# ── SOLUSDEV-321 P2-T3: a robot session runs its window evaluator ──────────────


class _Evaluator:
    """A window-evaluator double: keeps the view it was started on; its ticker sleeps until
    cancelled — or, `stubborn`, swallows the cancel and waits for `release`."""

    def __init__(self, *, stubborn: bool = False) -> None:
        self.views: list[SessionView] = []
        self.task: asyncio.Task[None] | None = None
        self.stubborn = stubborn
        self.release = asyncio.Event()

    def start(self, view: SessionView) -> asyncio.Task[None]:
        self.views.append(view)
        self.task = asyncio.create_task(self._ticks())
        return self.task

    async def _ticks(self) -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            if not self.stubborn:
                raise
            await self.release.wait()


async def _robot_session(
    manager: SessionManager, project: uuid.UUID, conn: FakeConn, **kwargs: Any
) -> Any:
    return await _start(manager, project, conn, mode="real", provider="robot", **kwargs)


async def test_a_robot_session_starts_its_evaluator_and_stop_cancels_it() -> None:
    project, robot, owner = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    evaluator = _Evaluator()
    manager, _ = _manager(project, evaluator_factory=lambda view: evaluator)
    record = await _robot_session(
        manager, project, FakeConn(), robot_entity_id=robot, owner_user_id=owner
    )

    (view,) = evaluator.views
    assert (view.project_id, view.session_id, view.robot_entity_id, view.owner_user_id) == (
        project,
        record.id,
        robot,
        owner,
    )
    assert record.robot_entity_id == robot
    task = evaluator.task
    assert task is not None and not task.done()

    stopped = await manager.stop(project, record.id)
    assert task.cancelled()  # cancelled, and awaited before the stop returned
    assert stopped.robot_entity_id == robot


async def test_a_part_bound_on_its_own_keeps_its_subject_and_is_judged_under_itself() -> None:
    """SOLUSDEV-330 P1: a lone part's session names its part (who may see the session follows
    it) and is judged like any other; the root its view names for the part is the part."""
    project, part = uuid.uuid4(), uuid.uuid4()
    evaluator = _Evaluator()
    manager, _ = _manager(
        project, resolved={"imu/1": part}, evaluator_factory=lambda view: evaluator
    )
    conn = FakeConn()
    record = await _robot_session(
        manager, project, conn, robot_entity_id=part, owner_user_id=None, evaluate=True
    )
    await conn.drive(_packet("imu/1", 1.0, a=1.0))

    (view,) = evaluator.views
    assert view.robot_entity_id == part and view.root_of(part) == part
    assert view.roots == {part: part}
    assert record.robot_entity_id == part
    await manager.aclose_all()


async def test_a_session_without_a_robot_runs_no_evaluator() -> None:
    project = uuid.uuid4()
    evaluator = _Evaluator()
    manager, _ = _manager(project, evaluator_factory=lambda view: evaluator)
    record = await _start(manager, project, FakeConn())
    assert evaluator.views == []
    assert record.robot_entity_id is None
    await manager.aclose_all()


async def test_the_view_holds_each_resolved_part_with_the_event_time_each_channel_began() -> None:
    project, servo, other = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    evaluator = _Evaluator()
    manager, _ = _manager(
        project,
        resolved={"arm/3": servo, "arm/4": other},
        evaluator_factory=lambda view: evaluator,
    )
    conn = FakeConn()
    await _robot_session(manager, project, conn, robot_entity_id=uuid.uuid4())
    await conn.drive(
        _packet("arm/3", 1.0, a=1.0, b=2.0),
        _packet("arm/3", 2.0, a=1.0, c=3.0),
        _packet("arm/4", 3.0, d=4.0),
        _packet("stray", 4.0, e=5.0),  # unresolved: not a part
    )

    (view,) = evaluator.views
    second = timedelta(seconds=1)
    assert view.parts == {
        servo: {"a": T0 + second, "b": T0 + second, "c": T0 + 2 * second},
        other: {"d": T0 + 3 * second},
    }
    await manager.aclose_all()


async def test_the_resolved_parts_and_their_channels_are_bounded() -> None:
    project = uuid.uuid4()
    entities = {f"arm/{i}": uuid.uuid4() for i in range(4)}
    evaluator = _Evaluator()
    manager, _ = _manager(
        project, resolved=entities, device_ids_kept=2, evaluator_factory=lambda view: evaluator
    )
    conn = FakeConn()
    await _robot_session(manager, project, conn, robot_entity_id=uuid.uuid4())
    wide = {f"s{j}": 1.0 for j in range(DEFAULT_CHANNELS_KEPT + 8)}
    await conn.drive(*(_packet(f"arm/{i}", float(i), **wide) for i in range(4)))

    (view,) = evaluator.views
    assert list(view.parts) == [entities["arm/0"], entities["arm/1"]]
    assert all(len(channels) == DEFAULT_CHANNELS_KEPT for channels in view.parts.values())
    await manager.aclose_all()


async def test_stop_waits_for_the_evaluator_only_within_its_bound(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("solus_api.livebench.sessions.EVALUATOR_STOP_SECONDS", 0.05)
    project = uuid.uuid4()
    evaluator = _Evaluator(stubborn=True)
    manager, _ = _manager(project, evaluator_factory=lambda view: evaluator)
    record = await _robot_session(manager, project, FakeConn(), robot_entity_id=uuid.uuid4())
    await asyncio.sleep(0)  # the ticker is running when the stop comes

    stopped = await asyncio.wait_for(manager.stop(project, record.id), 5)

    assert stopped.status == "ended"
    assert "did not stop" in caplog.text and str(record.id) in caplog.text
    evaluator.release.set()
    assert evaluator.task is not None
    await evaluator.task


class _SourceRecordingResolver:
    """Keeps the `source` each lookup carried (SOLUSDEV-322 P5-T2)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    async def resolve(
        self, project_id: uuid.UUID, device_id: str, *, source: str | None = None
    ) -> uuid.UUID | None:
        self.calls.append((device_id, source))
        return None


async def test_sim_session_tap_passes_its_provider_as_source() -> None:
    """A sim session's packets resolve under its provider — the tag that lets the resolver read a
    part's `sim_aliases` — and a real session's under none, whatever its provider is called."""
    project, resolver = uuid.uuid4(), _SourceRecordingResolver()
    manager = SessionManager(TelemetryPlumbing(InMemoryTelemetryBuffer(), resolver))
    manager.clock = fixed_arrival_clock(T0)  # SOLUSDEV-330 P3: the packets' own dates
    sim, real = FakeConn(), FakeConn()
    await _start(manager, project, sim, mode="sim", provider="sim-provider-a")
    await _start(manager, project, real, mode="real", provider="serial-driver")

    await sim.drive(_packet("world/arm/elbow", 0.0, q=1.0))
    await real.drive(_packet("usb:ARM/3", 0.0, q=1.0))

    assert resolver.calls == [("world/arm/elbow", "sim-provider-a"), ("usb:ARM/3", None)]
    await manager.aclose_all()


# ── SOLUSDEV-322 P5-T3: a sim session adopts the robot of its resolved parts ───────────────


class _Robots:
    """A `robot_of_part` double: part → robot, counting lookups."""

    def __init__(self, robots: dict[uuid.UUID, uuid.UUID | None]) -> None:
        self.robots, self.calls = robots, list[uuid.UUID]()

    async def __call__(self, project_id: uuid.UUID, part_id: uuid.UUID) -> uuid.UUID | None:
        self.calls.append(part_id)
        return self.robots.get(part_id)


async def test_sim_session_adopts_the_robot_of_its_first_resolved_part_and_starts_the_evaluator() -> None:  # noqa: E501 # fmt: skip
    project, robot, elbow, wrist = (uuid.uuid4() for _ in range(4))
    evaluator, robots = _Evaluator(), _Robots({elbow: robot, wrist: robot})
    manager, _ = _manager(
        project,
        resolved={"w/arm/elbow": elbow, "w/arm/wrist": wrist},
        evaluator_factory=lambda view: evaluator,
        robot_of_part=robots,
    )
    conn = FakeConn()
    record = await _start(manager, project, conn, provider="sim-provider-a")
    assert record.robot_entity_id is None and evaluator.views == []

    await conn.drive(
        _packet("stray", 0.5, x=1.0),  # unresolved: no lookup
        _packet("w/arm/elbow", 1.0, **{"elbow.position": 0.1}),
        _packet("w/arm/elbow", 2.0, **{"elbow.position": 0.2}),  # tried once, not again
        _packet("w/arm/wrist", 3.0, **{"wrist.position": 0.3}),
    )

    (view,) = evaluator.views
    assert (view.robot_entity_id, view.sim) == (robot, True)
    assert manager.get(project, record.id).robot_entity_id == robot
    assert robots.calls == [elbow, wrist]
    assert view.parts == {
        elbow: {"elbow.position": T0 + timedelta(seconds=1)},
        wrist: {"wrist.position": T0 + timedelta(seconds=3)},
    }
    task = evaluator.task
    assert task is not None and not task.done()
    await manager.stop(project, record.id)
    assert task.cancelled()


async def test_sim_session_with_parts_of_two_robots_judges_both_and_logs(caplog: Any) -> None:
    """SOLUSDEV-330 P1: the wire robot is none after the second robot, but nothing stops the
    evaluator: its view names each part's own robot."""
    project, robot_a, robot_b, elbow, other = (uuid.uuid4() for _ in range(5))
    evaluator = _Evaluator()
    manager, _ = _manager(
        project,
        resolved={"w/a/elbow": elbow, "w/b/elbow": other},
        evaluator_factory=lambda view: evaluator,
        robot_of_part=_Robots({elbow: robot_a, other: robot_b}),
    )
    conn = FakeConn()
    record = await _start(manager, project, conn, provider="sim-provider-a")
    with caplog.at_level(logging.WARNING, logger="solus_api.livebench.sessions"):
        await conn.drive(
            _packet("w/a/elbow", 1.0, **{"elbow.position": 0.1}),
            _packet("w/b/elbow", 2.0, **{"elbow.position": 0.2}),
            _packet("w/a/elbow", 3.0, **{"elbow.position": 0.3}),
        )

    assert manager.get(project, record.id).robot_entity_id is None
    (view,) = evaluator.views  # started once, at the first robot, and never restarted
    assert view.sim and view.roots == {elbow: robot_a, other: robot_b}
    assert (view.root_of(elbow), view.root_of(other)) == (robot_a, robot_b)
    assert evaluator.task is not None and not evaluator.task.done()
    (warning,) = [r for r in caplog.records if "two robots" in r.getMessage()]
    assert str(record.id) in warning.getMessage()
    await manager.aclose_all()
    assert evaluator.task.cancelled()


async def test_only_a_session_with_a_declared_root_never_looks_a_robot_up() -> None:
    """A real session started on a robot starts its evaluator at start, as before, and every
    part it resolves is that robot's: no lookup."""
    project, part, robot = (uuid.uuid4() for _ in range(3))
    evaluator, robots = _Evaluator(), _Robots({part: uuid.uuid4()})
    manager, _ = _manager(
        project,
        resolved={"arm/1": part},
        evaluator_factory=lambda view: evaluator,
        robot_of_part=robots,
    )
    conn = FakeConn()
    record = await _robot_session(manager, project, conn, robot_entity_id=robot)
    (view,) = evaluator.views  # at start, before any packet
    await conn.drive(_packet("arm/1", 1.0, a=1.0), _packet("arm/1", 2.0, a=1.0))

    assert robots.calls == []
    assert evaluator.views == [view] and view.robot_entity_id == robot
    assert view.roots == {part: robot} and view.root_of(part) == robot
    assert manager.roots_of(project, record.id) == {part: robot}
    assert manager.get(project, record.id).robot_entity_id == robot
    await manager.aclose_all()


# ── SOLUSDEV-326: a session's pump, tap and evaluator read as the system ──────────


class _PumpingConn(FakeConn):
    """Spawns its pump on subscribe, as the livebench connections do, so the pump copies the
    ContextVars of whoever started the session; it records the read scope it saw."""

    def __init__(self, project: uuid.UUID) -> None:
        super().__init__()
        self.scope_project = project
        self.pump_viewers: list[uuid.UUID | None] = []
        self.pump: asyncio.Task[None] | None = None

    async def subscribe(self, window: TelemetryWindow) -> str:
        handle = await super().subscribe(window)
        self.pump = asyncio.create_task(self._pump())
        return handle

    async def _pump(self) -> None:
        self.pump_viewers.append(current_scope(self.scope_project).viewer_id)
        await self.drive(_packet("arm/1", 1.0, a=1.0))


class _ScopeEvaluator(_Evaluator):
    def __init__(self, project: uuid.UUID) -> None:
        super().__init__()
        self.scope_project = project
        self.viewers: list[uuid.UUID | None] = []

    async def _ticks(self) -> None:
        self.viewers.append(current_scope(self.scope_project).viewer_id)
        await super()._ticks()


async def test_a_session_started_in_a_request_reads_in_the_system_view() -> None:
    """The request's viewer must not follow the session into its pump, tap or evaluator: a
    teammate-started stream of hardware they cannot see still resolves, and is still judged."""
    project, part, robot, viewer = (uuid.uuid4() for _ in range(4))
    seen: list[uuid.UUID | None] = []

    class _Resolver:
        async def resolve(
            self, project_id: uuid.UUID, device_id: str, *, source: str | None = None
        ) -> uuid.UUID | None:
            seen.append(current_scope(project_id).viewer_id)
            return part

    evaluator = _ScopeEvaluator(project)
    manager = SessionManager(
        TelemetryPlumbing(InMemoryTelemetryBuffer(), _Resolver()),
        evaluator_factory=lambda view: evaluator,
    )
    manager.clock = fixed_arrival_clock(T0)  # SOLUSDEV-330 P3: the packets' own dates
    conn = _PumpingConn(project)
    scope = GraphReadScope(project, viewer_id=viewer)
    with bind_scope(scope):
        await _start(manager, project, conn, mode="real", provider="robot", robot_entity_id=robot)
        assert current_scope(project) == scope  # the request keeps its own view
    assert conn.pump is not None
    await conn.pump
    await asyncio.sleep(0)

    assert conn.pump_viewers == [None] and seen == [None] and evaluator.viewers == [None]
    await manager.aclose_all()


# ── SOLUSDEV-330 P1: subject, roots, attach primitives, checks and ledger slots ──────────


async def test_the_record_carries_its_subject_who_started_it_and_its_sorted_parts() -> None:
    project, robot, first, second = (uuid.uuid4() for _ in range(4))
    manager, _ = _manager(project, resolved={"arm/1": first, "arm/2": second})
    plain = await _start(manager, project, FakeConn())
    assert (plain.subject, plain.started_via, plain.part_ids) == (None, "api", [])
    assert (plain.links, plain.mine, plain.recording) == ([], False, None)

    subject = BenchSubject(kind="robot", root_id=robot, name="Arm")
    conn = FakeConn()
    record = await _robot_session(
        manager, project, conn, robot_entity_id=robot, subject=subject, started_via="sol"
    )
    assert (record.subject, record.started_via, record.part_ids) == (subject, "sol", [])
    await conn.drive(_packet("arm/2", 1.0, a=1.0), _packet("arm/1", 2.0, a=1.0))

    out = manager.get(project, record.id)
    assert out.subject == subject and out.started_via == "sol"
    assert out.part_ids == sorted([first, second], key=str)
    await manager.aclose_all()


async def test_the_records_parts_stop_at_the_subject_cap() -> None:
    project = uuid.uuid4()
    entities = {f"arm/{i}": uuid.uuid4() for i in range(70)}
    manager, _ = _manager(project, resolved=entities, device_ids_kept=80)
    conn = FakeConn()
    record = await _start(manager, project, conn, mode="real", provider="serial")
    await conn.drive(*(_packet(device, 1.0, a=1.0) for device in entities))

    part_ids = manager.get(project, record.id).part_ids
    assert len(part_ids) == MAX_SUBJECT_PARTS
    assert part_ids == sorted(list(entities.values())[:MAX_SUBJECT_PARTS], key=str)
    await manager.aclose_all()


def test_root_of_reads_the_mapping_and_falls_back_to_the_sessions_root() -> None:
    project, session, robot, mapped, root, loose = (uuid.uuid4() for _ in range(6))
    view = SessionView(project, session, robot, None, {}, roots={mapped: root})
    assert view.root_of(mapped) == root and view.root_of(loose) == robot

    # built positionally with no `roots`, as the evaluator's own tests build it
    old = SessionView(project, session, robot, None, {mapped: {}})
    assert (old.sim, old.roots, old.checks, old.ledger) == (False, {}, None, None)
    assert old.root_of(mapped) == robot and old.root_of(loose) == robot


async def test_a_rootless_real_session_roots_each_part_once_and_judges_from_the_first() -> None:
    project, robot, servo, imu = (uuid.uuid4() for _ in range(4))
    evaluator, robots = _Evaluator(), _Robots({servo: robot})  # the imu is on no robot
    manager, _ = _manager(
        project,
        resolved={"arm/1": servo, "imu/1": imu},
        evaluator_factory=lambda view: evaluator,
        robot_of_part=robots,
    )
    conn = FakeConn()
    record = await _start(manager, project, conn, mode="real", provider="parts")
    await conn.drive(_packet("stray", 0.5, x=1.0))  # unresolved: no root, no lookup
    assert evaluator.views == [] and robots.calls == []

    await conn.drive(
        _packet("imu/1", 1.0, a=1.0),
        _packet("imu/1", 2.0, a=1.0),
        _packet("arm/1", 3.0, b=1.0),
        _packet("arm/1", 4.0, b=1.0),
    )

    (view,) = evaluator.views
    assert view.robot_entity_id == imu  # the first resolved part's root: the part itself
    assert view.roots == {imu: imu, servo: robot}
    assert (view.root_of(imu), view.root_of(servo)) == (imu, robot)
    assert robots.calls == [imu, servo]
    assert view.parts == {
        imu: {"a": T0 + timedelta(seconds=1)},
        servo: {"b": T0 + timedelta(seconds=3)},
    }
    out = manager.get(project, record.id)
    assert out.robot_entity_id is None  # the wire field: a real session adopts no robot
    assert out.part_ids == sorted([imu, servo], key=str)
    await manager.aclose_all()


async def test_a_rootless_session_whose_first_part_has_a_robot_is_judged_under_that_robot() -> None:
    project, robot, servo = (uuid.uuid4() for _ in range(3))
    evaluator = _Evaluator()
    manager, _ = _manager(
        project,
        resolved={"arm/1": servo},
        evaluator_factory=lambda view: evaluator,
        robot_of_part=_Robots({servo: robot}),
    )
    conn = FakeConn()
    await _start(manager, project, conn, mode="real", provider="parts")
    await conn.drive(_packet("arm/1", 1.0, a=1.0))

    (view,) = evaluator.views
    assert view.robot_entity_id == robot and view.roots == {servo: robot}
    await manager.aclose_all()


async def test_a_root_lookup_that_fails_roots_the_part_under_itself_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    project, part = uuid.uuid4(), uuid.uuid4()
    calls: list[uuid.UUID] = []

    async def broken(project_id: uuid.UUID, part_id: uuid.UUID) -> uuid.UUID | None:
        calls.append(part_id)
        raise RuntimeError("/private/lookup-sentinel")

    evaluator = _Evaluator()
    manager, _ = _manager(
        project,
        resolved={"imu/1": part},
        evaluator_factory=lambda view: evaluator,
        robot_of_part=broken,
    )
    conn = FakeConn()
    record = await _start(manager, project, conn, mode="real", provider="serial")
    await conn.drive(_packet("imu/1", 1.0, a=1.0), _packet("imu/1", 2.0, a=1.0))

    assert calls == [part]  # once, not per packet
    assert manager.roots_of(project, record.id) == {part: part}
    (view,) = evaluator.views
    assert view.robot_entity_id == part
    assert "robot lookup failed" in caplog.text and str(record.id) in caplog.text
    assert "/private/lookup-sentinel" not in caplog.text
    await manager.aclose_all()


async def test_a_session_started_with_evaluate_false_is_never_judged() -> None:
    project, part, robot = (uuid.uuid4() for _ in range(3))
    evaluator = _Evaluator()
    manager, _ = _manager(
        project, resolved={"arm/1": part}, evaluator_factory=lambda view: evaluator
    )
    rootless, rooted = FakeConn(), FakeConn()
    record = await _start(
        manager, project, rootless, mode="real", provider="serial", evaluate=False
    )
    await _robot_session(manager, project, rooted, robot_entity_id=robot, evaluate=False)
    await rootless.drive(_packet("arm/1", 1.0, a=1.0))
    await rooted.drive(_packet("arm/1", 1.0, a=1.0))

    assert evaluator.views == []
    assert manager.get(project, record.id).part_ids == [part]  # named, not judged
    await manager.aclose_all()


async def test_a_session_with_picked_parts_ingests_only_those_parts() -> None:
    project, picked, other = (uuid.uuid4() for _ in range(3))
    evaluator = _Evaluator()
    manager, plumbing = _manager(
        project,
        resolved={"arm/1": picked, "arm/2": other},
        evaluator_factory=lambda view: evaluator,
    )
    conn = FakeConn()
    record = await _start(
        manager, project, conn, mode="real", provider="parts", only_parts=[picked]
    )
    await conn.drive(
        _packet("arm/2", 1.0, a=2.0),  # another part: dropped before ingest
        _packet("arm/1", 2.0, a=1.0),
        _packet("stray", 3.0, a=3.0),  # resolves to nothing: still passes
    )

    out = manager.get(project, record.id)
    assert out.counts == {"ingested": 1, "unresolved": 1}
    assert out.part_ids == [picked]
    assert out.device_ids == ["arm/1", "stray"]
    assert (await plumbing.get_recent_values(project, other)).signals == []
    assert (await plumbing.get_device_recent(project, "stray")).signals
    (view,) = evaluator.views  # no lookup to ask: each part is its own root
    assert view.roots == {picked: picked} and list(view.parts) == [picked]
    await manager.aclose_all()


async def test_widen_adds_to_the_filter_and_to_the_subjects_parts() -> None:
    project, robot, picked, other = (uuid.uuid4() for _ in range(4))
    manager, _ = _manager(project, resolved={"arm/1": picked, "arm/2": other})
    subject = BenchSubject(kind="parts", root_id=robot, name="Arm", part_ids=[picked])
    picks = {picked}
    conn = FakeConn()
    record = await _start(
        manager,
        project,
        conn,
        mode="real",
        provider="parts",
        subject=subject,
        only_parts=picks,
    )
    await conn.drive(_packet("arm/2", 1.0, a=1.0))
    assert manager.get(project, record.id).counts == {"ingested": 0, "unresolved": 0}

    wider = manager.widen(project, record.id, [other, picked, other])

    assert wider.subject is not None and wider.subject.part_ids == [picked, other]
    assert wider.subject.model_copy(update={"part_ids": [picked]}) == subject
    assert picks == {picked} and subject.part_ids == [picked]  # the caller's own are untouched
    await conn.drive(_packet("arm/2", 2.0, a=1.0))
    out = manager.get(project, record.id)
    assert out.counts == {"ingested": 1, "unresolved": 0} and out.part_ids == [other]
    with pytest.raises(SessionNotFoundError):
        manager.widen(project, uuid.uuid4(), [other])
    with pytest.raises(SessionNotFoundError):
        manager.widen(uuid.uuid4(), record.id, [other])
    await manager.aclose_all()


async def test_a_widen_past_the_part_cap_raises_and_changes_nothing() -> None:
    project, late = uuid.uuid4(), uuid.uuid4()
    held = [uuid.uuid4() for _ in range(MAX_SUBJECT_PARTS - 2)]
    manager, _ = _manager(project, resolved={"arm/late": late})
    subject = BenchSubject(kind="parts", name="Arm", part_ids=held)
    conn = FakeConn()
    record = await _start(
        manager, project, conn, mode="real", provider="parts", subject=subject, only_parts=held
    )

    with pytest.raises(ValueError):
        manager.widen(project, record.id, [late, uuid.uuid4(), uuid.uuid4()])

    assert manager.get(project, record.id).subject == subject
    await conn.drive(_packet("arm/late", 1.0, a=1.0))
    assert manager.get(project, record.id).counts == {"ingested": 0, "unresolved": 0}
    exact = manager.widen(project, record.id, [late, uuid.uuid4()])  # exactly the cap is fine
    assert exact.subject is not None and len(exact.subject.part_ids) == MAX_SUBJECT_PARTS
    await manager.aclose_all()


async def test_widening_a_session_that_takes_everything_changes_nothing() -> None:
    project, robot, part = (uuid.uuid4() for _ in range(3))
    manager, _ = _manager(project, resolved={"arm/1": part})
    subject = BenchSubject(kind="robot", root_id=robot, name="Arm")
    conn = FakeConn()
    record = await _robot_session(manager, project, conn, robot_entity_id=robot, subject=subject)

    wider = manager.widen(project, record.id, [uuid.uuid4()])

    assert wider.subject == subject  # empty still means everything that resolves
    await conn.drive(_packet("arm/1", 1.0, a=1.0))
    assert manager.get(project, record.id).counts == {"ingested": 1, "unresolved": 0}
    await manager.aclose_all()


async def test_holders_are_the_callers_active_sessions_that_hold_a_ref() -> None:
    project, elsewhere, me, mate = (uuid.uuid4() for _ in range(4))
    manager, _ = _manager(project)
    mine = await _robot_session(
        manager, project, FakeConn(), owner_user_id=me, device_refs={"usb:A", "usb:B"}
    )
    theirs = await _robot_session(
        manager, project, FakeConn(), owner_user_id=mate, device_refs=["usb:C"]
    )
    await _robot_session(manager, elsewhere, FakeConn(), owner_user_id=me, device_refs=["usb:F"])
    ended = await _robot_session(
        manager, project, FakeConn(), owner_user_id=me, device_refs=["usb:D"]
    )
    await manager.stop(project, ended.id)
    gate: asyncio.Future[FakeConn] = asyncio.get_running_loop().create_future()

    async def slow_open() -> FakeConn:
        return await gate

    starting = asyncio.create_task(
        _robot_session(
            manager,
            project,
            FakeConn(),
            open_conn=slow_open,
            owner_user_id=me,
            device_refs=["usb:E"],
        )
    )
    await asyncio.sleep(0)
    asked = {"usb:A", "usb:C", "usb:D", "usb:E", "usb:F", "usb:Z"}

    assert manager.holders(project, me, asked) == [(mine.id, frozenset({"usb:A"}))]
    assert manager.holders(project, mate, asked) == [(theirs.id, frozenset({"usb:C"}))]
    assert manager.holders(project, me, {"usb:Z"}) == []
    assert manager.holders(project, me, set()) == []
    assert manager.holders(uuid.uuid4(), me, asked) == []

    gate.set_result(FakeConn())
    late = await starting  # once its connection lands it holds its ref
    assert manager.holders(project, me, {"usb:E", "usb:B"}) == [
        (mine.id, frozenset({"usb:B"})),
        (late.id, frozenset({"usb:E"})),
    ]
    await manager.aclose_all()
    assert manager.holders(project, me, asked) == []


async def test_owner_of_and_roots_of_answer_for_an_active_and_an_ended_session() -> None:
    project, owner, robot, part = (uuid.uuid4() for _ in range(4))
    manager, _ = _manager(project, resolved={"arm/1": part})
    conn = FakeConn()
    record = await _robot_session(
        manager, project, conn, robot_entity_id=robot, owner_user_id=owner
    )
    ownerless = await _start(manager, project, FakeConn())
    assert manager.roots_of(project, record.id) == {}
    await conn.drive(_packet("arm/1", 1.0, a=1.0))

    for _ in ("active", "ended"):
        assert manager.owner_of(project, record.id) == owner
        assert manager.owner_of(project, ownerless.id) is None
        roots = manager.roots_of(project, record.id)
        assert roots == {part: robot}
        roots[uuid.uuid4()] = robot  # a copy: the session's own mapping is not the caller's
        assert manager.roots_of(project, record.id) == {part: robot}
        await manager.stop(project, record.id)
        await manager.stop(project, ownerless.id)

    for lookup in (manager.owner_of, manager.roots_of):
        with pytest.raises(SessionNotFoundError):
            lookup(project, uuid.uuid4())
        with pytest.raises(SessionNotFoundError):
            lookup(uuid.uuid4(), record.id)


class _LateResolver:
    """A resolver whose devices can come to resolve while a session streams."""

    def __init__(self) -> None:
        self.known: dict[str, uuid.UUID] = {}

    async def resolve(
        self, project_id: uuid.UUID, device_id: str, *, source: str | None = None
    ) -> uuid.UUID | None:
        return self.known.get(device_id)


async def test_raw_device_owners_lists_a_real_sessions_unresolved_devices() -> None:
    project, owner, resolver = uuid.uuid4(), uuid.uuid4(), _LateResolver()
    manager = SessionManager(TelemetryPlumbing(InMemoryTelemetryBuffer(), resolver), ended_kept=1)
    manager.clock = fixed_arrival_clock(T0)  # SOLUSDEV-330 P3: the packets' own dates
    real, ownerless, sim = FakeConn(), FakeConn(), FakeConn()
    record = await _start(
        manager, project, real, mode="real", provider="serial", owner_user_id=owner
    )
    await _start(manager, project, ownerless, mode="real", provider="serial")
    await _start(manager, project, sim)
    await real.drive(_packet("serial:a", 1.0, v=1.0), _packet("serial:b", 2.0, v=1.0))
    await ownerless.drive(_packet("serial:c", 1.0, v=1.0))
    await sim.drive(_packet("world/stray", 1.0, v=1.0))  # a sim session's are not listed

    everything = {"serial:a": owner, "serial:b": owner, "serial:c": None}
    assert manager.raw_device_owners(project) == everything
    assert manager.raw_device_owners(uuid.uuid4()) == {}

    resolver.known["serial:a"] = uuid.uuid4()
    await real.drive(_packet("serial:a", 3.0, v=1.0))
    assert manager.raw_device_owners(project) == {"serial:b": owner, "serial:c": None}

    await manager.stop(project, record.id)  # still told apart while it is in the ended ring
    assert manager.raw_device_owners(project) == {"serial:b": owner, "serial:c": None}
    pushed = await _start(manager, project, FakeConn())
    await manager.stop(project, pushed.id)  # the ring keeps one: the first session leaves it
    assert manager.raw_device_owners(project) == {"serial:c": None}
    await manager.aclose_all()


async def test_the_unresolved_devices_a_session_remembers_are_bounded() -> None:
    project, owner = uuid.uuid4(), uuid.uuid4()
    manager, _ = _manager(project, device_ids_kept=2)
    conn = FakeConn()
    await _start(manager, project, conn, mode="real", provider="serial", owner_user_id=owner)
    await conn.drive(*(_packet(f"serial:{i}", float(i), v=1.0) for i in range(5)))
    assert manager.raw_device_owners(project) == {"serial:0": owner, "serial:1": owner}
    await manager.aclose_all()


async def test_checks_round_trip_for_an_active_and_an_ended_session() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project)
    record = await _start(manager, project, FakeConn())
    assert manager.checks(project, record.id) is None

    first = SessionChecks(session_id=record.id)
    manager.note_checks(project, record.id, first)
    assert manager.checks(project, record.id) is first

    await manager.stop(project, record.id)
    assert manager.checks(project, record.id) is first
    second = SessionChecks(session_id=record.id, truncated=True)
    manager.note_checks(project, record.id, second)
    assert manager.checks(project, record.id) is second

    with pytest.raises(SessionNotFoundError):
        manager.checks(project, uuid.uuid4())
    with pytest.raises(SessionNotFoundError):
        manager.note_checks(project, uuid.uuid4(), first)
    with pytest.raises(SessionNotFoundError):
        manager.checks(uuid.uuid4(), record.id)


async def test_model_calls_count_per_kind_and_refuse_an_unknown_kind() -> None:
    project = uuid.uuid4()
    manager, _ = _manager(project)
    record = await _start(manager, project, FakeConn())
    assert manager.model_calls(project, record.id) == {}

    for kind in ("narrator", "look", "narrator"):
        manager.note_model_call(project, record.id, kind)
    calls = manager.model_calls(project, record.id)
    assert calls == {"narrator": 2, "look": 1}
    calls["narrator"] = 99  # a copy
    assert manager.model_calls(project, record.id) == {"narrator": 2, "look": 1}

    with pytest.raises(ValueError):
        manager.note_model_call(project, record.id, "chat")
    assert manager.model_calls(project, record.id) == {"narrator": 2, "look": 1}
    with pytest.raises(SessionNotFoundError):
        manager.note_model_call(project, uuid.uuid4(), "narrator")
    with pytest.raises(SessionNotFoundError):
        manager.model_calls(uuid.uuid4(), record.id)

    await manager.stop(project, record.id)  # an ended session still counts and answers
    manager.note_model_call(project, record.id, "summary")
    assert manager.model_calls(project, record.id) == {"narrator": 2, "look": 1, "summary": 1}


async def test_the_views_ledger_and_checks_land_on_its_session() -> None:
    project, robot = uuid.uuid4(), uuid.uuid4()
    evaluator = _Evaluator()
    manager, _ = _manager(project, evaluator_factory=lambda view: evaluator)
    record = await _robot_session(manager, project, FakeConn(), robot_entity_id=robot)
    other = await _robot_session(manager, project, FakeConn(), robot_entity_id=robot)
    view, _ = evaluator.views
    assert view.session_id == record.id and view.ledger is not None and view.checks is not None

    view.ledger("narrator")
    checks = SessionChecks(session_id=record.id)
    view.checks(checks)

    assert manager.model_calls(project, record.id) == {"narrator": 1}
    assert manager.checks(project, record.id) is checks
    assert manager.model_calls(project, other.id) == {}  # its own session's only
    assert manager.checks(project, other.id) is None
    with pytest.raises(ValueError):
        view.ledger("chat")
    await manager.aclose_all()


class _EarlyConn(FakeConn):
    """Delivers one packet while the session is still subscribing; `fail` then fails the start."""

    def __init__(self, *, fail: bool = False) -> None:
        super().__init__()
        self.fail = fail

    async def subscribe(self, window: TelemetryWindow) -> str:
        handle = await super().subscribe(window)
        await self.tap(_packet("arm/1", 1.0, a=1.0))
        if self.fail:
            raise ValueError("subscription unavailable")
        return handle


async def test_a_packet_that_lands_while_the_session_starts_starts_one_evaluator_only() -> None:
    project, part, robot = (uuid.uuid4() for _ in range(3))
    evaluator = _Evaluator()
    manager, _ = _manager(
        project, resolved={"arm/1": part}, evaluator_factory=lambda view: evaluator
    )
    record = await _robot_session(manager, project, _EarlyConn(), robot_entity_id=robot)

    (view,) = evaluator.views
    assert view.roots == {part: robot}
    task = evaluator.task
    assert task is not None and not task.done()
    await manager.stop(project, record.id)
    assert task.cancelled()


async def test_a_start_that_fails_after_a_packet_cancels_the_evaluator_it_started() -> None:
    project, part, robot = (uuid.uuid4() for _ in range(3))
    evaluator = _Evaluator()
    manager, _ = _manager(
        project, resolved={"arm/1": part}, evaluator_factory=lambda view: evaluator
    )
    conn = _EarlyConn(fail=True)
    with pytest.raises(ValueError):
        await _robot_session(manager, project, conn, robot_entity_id=robot)

    assert conn.closed and manager.list(project) == []
    assert evaluator.task is not None
    await asyncio.gather(evaluator.task, return_exceptions=True)
    assert evaluator.task.cancelled()


async def test_a_packet_that_lands_after_the_stop_starts_no_evaluator() -> None:
    project, part = uuid.uuid4(), uuid.uuid4()
    evaluator = _Evaluator()
    manager, _ = _manager(
        project, resolved={"arm/1": part}, evaluator_factory=lambda view: evaluator
    )
    conn = FakeConn()
    record = await _start(manager, project, conn, mode="real", provider="serial")
    await manager.stop(project, record.id)

    await conn.tap(_packet("arm/1", 1.0, a=1.0))  # a flush that outlives the session

    assert evaluator.views == []


# ── SOLUSDEV-330 P2-05: the link counters on the record ──────────────────────────────────


async def test_a_session_that_took_packets_lists_its_links() -> None:
    """One row per source, counted as the tap admits packets: the packets, the rate over the
    last five whole seconds of the monotonic clock, and whether any packet resolved."""
    project, entity, frame = uuid.uuid4(), uuid.uuid4(), FrameArrivalClock(T0)  # P3: its clock
    manager, _ = _manager(project, resolved={"demo/rod": entity}, clock=frame.clock)
    record = await _start(manager, project, conn := FakeConn())
    assert record.links == []  # nothing taken yet

    for tick in range(12):  # 2 Hz from 0.0 to 5.5 s
        frame.move_to(tick / 2)
        await conn.drive(_packet("demo/rod", tick / 2, qvel=1.0))
    await conn.drive(_packet("serial:mystery", 5.9, v=2.0))
    frame.move_to(6.0)

    links = {row["source"]: row for row in manager.get(project, record.id).links}
    assert set(links) == {"demo/rod", "serial:mystery"}
    rod = links["demo/rod"]
    assert (rod["packets"], rod["rate_hz"], rod["carrier"], rod["resolved"]) == (
        12,
        2.0,
        "sim",
        True,
    )
    assert (links["serial:mystery"]["packets"], links["serial:mystery"]["resolved"]) == (1, False)
    await manager.aclose_all()
