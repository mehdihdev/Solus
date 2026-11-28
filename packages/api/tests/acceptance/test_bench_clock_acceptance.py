"""SOLUSDEV-330 P3-11 — the P3 server acceptance: one time axis, through the real path.

A board that stamps its lines with its own clock since boot (`serial_lb06_since_boot.json`, the
fake arm's six positions at 20 Hz: `micros()` wraps 30 s in and the board restarts 60 s in) goes
in at `POST /bench/sessions` as a replay and comes out on the session's time axis:

    open_replay -> the lb06 driver -> part routing -> the session tap (one arrival stamp, the
    hold, placement) -> the telemetry buffer, the link rows, the recording, the window evaluator

The transport is the gated one of `test_stall_replay.py`: it hands over only the frames a test
has released and moves a frame arrival clock to each frame's recorded time, so every arrival is
`WALL` plus its frame time and every placed time is exact. Scenarios 5 and 6 run on the real
clock instead (a realtime replay beside a host-clocked session; the socket). No model is called:
each scenario counts the gateway's `model call start` lines (0 each) and one table prints at the
end.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

import pytest
from conftest import ALICE, bearer
from fastapi import FastAPI
from fixtures.fake_arm import DEVICE_REF, FakeArm, seed_fake_arm
from httpx import AsyncClient
from livebench.hardware.replay import load_recording
from solus_api.agent.deterministic_facts import GraphFactSources
from solus_api.connectors.httpcache import InMemoryCacheStore
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.resolver import CachingEntityResolver, DbEntityResolver
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.hardware.config import part_ref
from solus_api.livebench.bench_router import BenchEventRing
from solus_api.livebench.findings.envelopes import EnvelopeCache
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.findings.rules.rule_base import RuleHit, WindowContext
from solus_api.livebench.findings.window_evaluator import WindowEvaluator
from solus_api.livebench.runs import capture as capture_module
from solus_api.livebench.runs import run_recording_service, snapshot
from solus_api.livebench.runs.capture import RunCaptureManager
from solus_api.livebench.sessions import SessionManager, SessionView
from solus_api.models import utcnow
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from starlette.testclient import TestClient
from test_bridge import _run, _setup_project
from test_deterministic import _ask
from test_run_subject import _lone_part
from test_sessions import FakeConn, _start
from test_stall_replay import (
    FIXTURES,
    PARTS,
    RECORDING,
    WALL,
    _arm_in_a_project,
    _Clock,
    _Gate,
    _gate_the_transport,
    _Parked,
    _replay_body,
    _Stopwatch,
)

# Siblings under acceptance/: pytest puts this directory on sys.path; mypy (whose path holds
# tests/, not tests/acceptance/) resolves them through the `acceptance` namespace package.
# `_no_real_provider` is autouse, in this module too.
if TYPE_CHECKING:
    from acceptance.test_sim_acceptance import _no_real_provider as _no_real_provider
else:
    from test_sim_acceptance import _no_real_provider as _no_real_provider

Maker = async_sessionmaker[AsyncSession]

SINCE_BOOT: Final = "serial_lb06_since_boot.json"
#: The fake arm's parts, in address order: what routing keys each servo's packets by.
SERVOS: Final = tuple(part_ref(DEVICE_REF, str(n)) for n in range(1, PARTS + 1))
TICK: Final = timedelta(milliseconds=50)
EXACT: Final = timedelta(milliseconds=1)
BOOT: Final = datetime(1970, 1, 1, tzinfo=UTC)
HOST_REF: Final = "usb:HOST-CLOCK-0011"
BOOT_REF: Final = "usb:BOOT-CLOCK-0011"
GATEWAY_LOGGER: Final = "solus.orchestration.gateway"
START_LINE: Final = "model call start"
_BCA_REPORT: list[tuple[str, int]] = []


@pytest.fixture(scope="session", autouse=True)
def _bca_print_report(request: pytest.FixtureRequest) -> Iterator[None]:
    yield
    reporter: Any = request.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None or not _BCA_REPORT:
        return
    lines = [f"  {scenario:<52} model calls {made}" for scenario, made in _BCA_REPORT]
    for line in ("", "P3-11 one time axis acceptance", *lines):
        reporter.write_line(line)


@pytest.fixture(autouse=True)
def _bca_gateway_lines(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=GATEWAY_LOGGER)


def _bca_told(caplog: pytest.LogCaptureFixture, scenario: str) -> None:
    """The scenario's model calls, counted from the gateway's start lines: none."""
    made = sum(1 for r in caplog.records if r.getMessage().startswith(START_LINE))
    _BCA_REPORT.append((scenario, made))
    assert made == 0, scenario


async def _bca_until(done: Callable[[], bool], what: str, seconds: float = 30) -> None:
    deadline = time.monotonic() + seconds
    while not done():
        if time.monotonic() > deadline:
            pytest.fail(f"timed out waiting for {what}")
        await asyncio.sleep(0.005)


# ---------------------------------------------------------------------------- the bench


@dataclass
class _BcaBench:
    """The app's routes over a session manager, buffer and capture manager of the test's own;
    the fake arm in a project; the gate (None: the real transport and the real clock)."""

    client: AsyncClient
    headers: dict[str, str]
    project: uuid.UUID
    arm: FakeArm
    maker: Maker
    buffer: InMemoryTelemetryBuffer
    plumbing: TelemetryPlumbing
    manager: SessionManager
    captures: RunCaptureManager
    views: list[SessionView]
    gate: _Gate | None
    session_id: uuid.UUID = field(default_factory=uuid.uuid4)
    frame_times: list[float] = field(default_factory=list)
    #: seconds of the recording released so far: the axis's present is `WALL` plus this
    at: float = 0.0

    @property
    def url(self) -> str:
        return f"/api/v1/projects/{self.project}/bench"

    def now(self) -> datetime:
        return WALL + timedelta(seconds=self.at)

    async def replay(self, recording: str, **over: Any) -> uuid.UUID:
        body = _replay_body(self.arm.robot, recording, **over)
        started = await self.client.post(f"{self.url}/sessions", headers=self.headers, json=body)
        assert started.status_code == 201, started.text
        self.session_id = uuid.UUID(started.json()["data"]["id"])
        self.frame_times = [frame.at_s for frame in load_recording(FIXTURES / recording).frames]
        return self.session_id

    def ingested(self) -> int:
        return self.manager.get(self.project, self.session_id).counts["ingested"]

    def rows(self, session_id: uuid.UUID | None = None) -> dict[str, dict[str, Any]]:
        record = self.manager.get(self.project, session_id or self.session_id)
        return {row["source"]: row for row in record.links}

    async def release(self, until: float, *, held: int = 0) -> None:
        """Hand over the frames recorded before `until` s; wait until the transport took them
        and the session ingested all but the last `held` (a hold still open)."""
        gate = self.gate
        assert gate is not None
        allowed = sum(1 for at in self.frame_times if at < until)
        gate.allowed, self.at = allowed, until
        want = (allowed - held) * PARTS
        await _bca_until(
            lambda: gate.taken >= allowed and self.ingested() >= want, f"{want} packets in"
        )

    async def stamps(self, device: str) -> list[datetime]:
        view = await self.plumbing.get_device_recent(self.project, device)
        return [point.timestamp for series in view.signals for point in series.points]


async def _bca_bench(
    app: FastAPI,
    client: AsyncClient,
    headers: dict[str, str],
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    *,
    gated: bool,
) -> _BcaBench:
    maker: Maker = async_sessionmaker(engine, expire_on_commit=False)
    project, arm = await _arm_in_a_project(client, headers, maker)
    buffer = InMemoryTelemetryBuffer()
    plumbing = TelemetryPlumbing(buffer, CachingEntityResolver(DbEntityResolver(maker)))
    views: list[SessionView] = []
    gate = _Gate() if gated else None
    clock = gate.arrivals.clock if gate is not None else None
    manager = SessionManager(plumbing, evaluator_factory=lambda view: _Parked(views), clock=clock)
    captures = RunCaptureManager(maker, app.state.artifact_store, manager)
    plumbing.capture_sink = captures.ingest
    app.state.telemetry_plumbing, app.state.bench_sessions = plumbing, manager
    app.state.bench_runs = captures
    app.state.settings.bench_replay_root = FIXTURES
    if gate is not None:
        _gate_the_transport(monkeypatch, gate)
    return _BcaBench(
        client, headers, project, arm, maker, buffer, plumbing, manager, captures, views, gate
    )


@pytest.fixture
async def bca_bench(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[_BcaBench]:
    """The gated bench: frames released by the test, arrivals on the frame clock."""
    bench = await _bca_bench(app, client, alice_headers, engine, monkeypatch, gated=True)
    yield bench
    await bench.captures.aclose()
    await bench.manager.aclose_all()


@pytest.fixture
async def bca_live(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[_BcaBench]:
    """The real transport, paced by its recorded times, and the real clock."""
    bench = await _bca_bench(app, client, alice_headers, engine, monkeypatch, gated=False)
    yield bench
    await bench.captures.aclose()
    await bench.manager.aclose_all()


def _bca_clock(row: Mapping[str, Any]) -> dict[str, Any]:
    clock: dict[str, Any] = row["clock"]
    return {key: clock[key] for key in ("state", "basis", "stamped_by", "method")}


ALIGNED: Final = {
    "state": "aligned",
    "basis": "since_boot",
    "stamped_by": "device",
    "method": "arrival_min",
}


# ---------------------------------------------------------------------------- 1 to 4: the board


async def test_1_a_since_boot_capture_through_the_lb06_driver_lands_on_the_axis(
    bca_bench: _BcaBench, caplog: pytest.LogCaptureFixture
) -> None:
    bench = bca_bench
    session_id = await bench.replay(SINCE_BOOT)

    await bench.release(2)

    for device in SERVOS:
        stamps = await bench.stamps(device)
        assert len(stamps) == 40, device
        assert all(abs(at - (WALL + k * TICK)) <= EXACT for k, at in enumerate(stamps)), device
        assert all(at.year != 1970 for at in stamps)
    detail = await bench.client.get(f"{bench.url}/sessions/{session_id}", headers=bench.headers)
    rows = {row["source"]: row for row in detail.json()["data"]["links"]}
    assert set(rows) == set(SERVOS)
    assert all(_bca_clock(rows[device]) == ALIGNED for device in SERVOS)
    recent = await bench.client.get(
        f"{bench.url}/device-recent", headers=bench.headers, params={"device_id": list(SERVOS)}
    )
    times = [
        datetime.fromisoformat(point["timestamp"])
        for device in recent.json()["data"]["devices"]
        for series in device["signals"]
        for point in series["points"]
    ]
    assert len(times) == 40 * PARTS
    assert min(times) == WALL and max(times) <= WALL + timedelta(seconds=2)
    _bca_told(caplog, "1 since-boot capture lands on the axis")


async def test_2_its_wrap_keeps_the_trace_running(
    bca_bench: _BcaBench, caplog: pytest.LogCaptureFixture
) -> None:
    bench = bca_bench
    await bench.replay(SINCE_BOOT)

    await bench.release(40)

    assert bench.ingested() == 40 * 20 * PARTS  # every frame
    rows = bench.rows()
    assert all(rows[device]["wraps"] == 1 for device in SERVOS)
    wrap = WALL + timedelta(seconds=30)
    for device in SERVOS:
        stamps = await bench.stamps(device)
        assert stamps[0] < wrap < stamps[-1], device
        steps = [later - earlier for earlier, later in zip(stamps, stamps[1:], strict=False)]
        assert max(steps) <= timedelta(milliseconds=60) and min(steps) > timedelta(0), device
    _bca_told(caplog, "2 the wrap at 30 s")


async def test_3_its_restart_holds_again_and_comes_after_the_last_sample(
    bca_bench: _BcaBench, caplog: pytest.LogCaptureFixture
) -> None:
    bench = bca_bench
    await bench.replay(SINCE_BOOT)

    await bench.release(60.5, held=10)  # the restart's first ten frames are held
    await _bca_until(
        lambda: all(bench.rows()[d]["clock"]["state"] == "estimating" for d in SERVOS),
        "the restart's hold",
    )
    before = {device: await bench.stamps(device) for device in SERVOS}
    await bench.release(60.51)  # the frame 0.5 s after the restart settles the hold
    await bench.release(62)

    last = WALL + timedelta(seconds=59.95)
    for device in SERVOS:
        assert max(before[device]) - last <= EXACT, device  # nothing of the restart yet
        after = [at for at in await bench.stamps(device) if at > max(before[device])]
        assert abs(after[0] - (WALL + timedelta(seconds=60))) <= EXACT, device
        assert len(after) == 2 * 20 and after == sorted(after)
    rows = bench.rows()
    for device in SERVOS:
        row = rows[device]
        assert (row["resets"], row["dropped"], row["out_of_order"]) == (1, 0, 0), device
        assert _bca_clock(row) == ALIGNED
    _bca_told(caplog, "3 the restart at 60 s")


def _bca_axis_clock(monkeypatch: pytest.MonkeyPatch, bench: _BcaBench) -> None:
    """A recording's start, checkpoints and stop read the axis's present, as the session's
    packets do (the frame clock): `WALL` plus the seconds released."""
    for module in (snapshot, run_recording_service, capture_module):
        monkeypatch.setattr(module, "utcnow", bench.now)


async def _bca_run(bench: _BcaBench, run_id: str) -> dict[str, Any]:
    detail = await bench.client.get(f"{bench.url}/runs/{run_id}", headers=bench.headers)
    assert detail.status_code == 200, detail.text
    data: dict[str, Any] = detail.json()["data"]
    return data


async def test_4_a_recording_keeps_the_axis_the_producer_times_and_the_clock_table(
    bca_bench: _BcaBench, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recorded from 10 s to 75 s of frame time: across the wrap and the restart. A checkpoint
    between the two keeps the 32-bit modulus; the restart starts the board's clock again (rule
    R3), so the final rows keep the wrap and the reset counted and no modulus."""
    bench = bca_bench
    _bca_axis_clock(monkeypatch, bench)
    session_id = await bench.replay(SINCE_BOOT)
    await bench.release(10)
    started = await bench.client.post(
        f"{bench.url}/runs",
        headers=bench.headers,
        json={"session_ids": [str(session_id)], "name": "Since boot"},
    )
    assert started.status_code == 201, started.text
    run_id = started.json()["data"]["id"]

    await bench.release(45)
    await bench.captures.persist(bench.captures.active[uuid.UUID(run_id)], final=False)
    checkpoint = (await _bca_run(bench, run_id))["manifest"]["clocks"]
    await bench.release(75)
    stopped = await bench.client.post(f"{bench.url}/runs/{run_id}/stop", headers=bench.headers)
    assert stopped.status_code == 200, stopped.text
    run = await _bca_run(bench, run_id)

    assert [(r["modulus_us"], r["wraps"], r["resets"]) for r in checkpoint] == [
        (2**32, 1, 0)
    ] * PARTS
    manifest, summary = run["manifest"], run["summary"]
    assert manifest["schema_version"] == 3
    span = (
        datetime.fromisoformat(summary["started_at"]),
        datetime.fromisoformat(summary["ended_at"]),
    )
    assert span == (WALL + timedelta(seconds=10), WALL + timedelta(seconds=75))
    # Every packet is counted by the overview, exactly. The sample (`packets`) holds every packet
    # only while it fits its byte share: since P5 keeps room for sensor rows this recording is past
    # it, so the sample is thinned to one packet a device a cell and says so (`sample_cell_ms`).
    every = (75 - 10) * 20 * PARTS
    counted = [
        max(row["count"] for row in manifest["overview"] if row["device_id"] == servo)
        for servo in SERVOS
    ]
    assert sum(counted) == every
    packets = manifest["packets"]
    assert len(packets) <= every
    assert (len(packets) == every) == (manifest["sample_cell_ms"] == 0)
    assert {p["device_id"] for p in packets} == set(SERVOS)
    assert all(span[0] <= datetime.fromisoformat(p["timestamp"]) <= span[1] for p in packets)
    produced = [p["producer_at"] for p in packets]
    assert all(at.startswith("1970-01-01T") for at in produced)
    assert any(at.startswith("1970-01-01T01:11:") for at in produced)  # before the wrap
    assert any(at.startswith("1970-01-01T00:00:0") for at in produced)  # after it, and after
    clocks = {row["device_id"]: row for row in manifest["clocks"]}
    assert sorted(clocks) == sorted(SERVOS)
    for row in clocks.values():
        assert (row["basis"], row["stamped_by"], row["method"]) == (
            "since_boot",
            "device",
            "arrival_min",
        )
        assert (row["wraps"], row["resets"], len(row["segments"])) == (1, 1, 2)
        assert row["modulus_us"] is None  # R3: the restarted board's clock starts again
    _bca_told(caplog, "4 a recording across the wrap and the restart")


# ---------------------------------------------------------------------------- 5 and 6: the present


def _bca_host_conn() -> FakeConn:
    conn = FakeConn()
    conn.device_facts = {"stamps": {HOST_REF: "host"}}
    return conn


async def _bca_host_session(bench: _BcaBench, conn: FakeConn) -> uuid.UUID:
    record = await _start(
        bench.manager, bench.project, conn, mode="real", provider="robot", device_refs=[HOST_REF]
    )
    session_id: uuid.UUID = record.id
    return session_id


async def test_5_beside_a_host_clock_both_sessions_are_on_one_axis(
    bca_live: _BcaBench, caplog: pytest.LogCaptureFixture
) -> None:
    """A realtime replay of the board beside a session whose packets are stamped on the host as
    they arrive (`stamps: host`), on the real clock."""
    bench = bca_live
    await bench.replay(SINCE_BOOT, realtime=True)
    conn = _bca_host_conn()
    host = await _bca_host_session(bench, conn)
    sent: list[datetime] = []
    for k in range(40):  # 2 s at 20 Hz
        sent.append(utcnow())
        packet = TelemetryPacket(device_id=HOST_REF, timestamp=sent[-1], seq=k, values={"q": 1.0})
        await conn.tap(packet)
        await asyncio.sleep(0.05)
    await _bca_until(
        lambda: all(bench.rows()[d]["clock"]["state"] == "aligned" for d in SERVOS), "aligned"
    )

    row = bench.rows(host)[HOST_REF]
    assert {key: row["clock"][key] for key in ("state", "basis", "stamped_by", "offset_ms")} == {
        "state": "host",
        "basis": "wall",
        "stamped_by": "host",
        "offset_ms": 0.0,
    }
    assert row["delay_ms"] is not None and 0 <= row["delay_ms"] < 50
    assert await bench.stamps(HOST_REF) == sent  # stored as sent, at their arrivals
    rows = bench.rows()
    assert all(rows[d]["delay_ms"] is not None and rows[d]["delay_ms"] < 50 for d in SERVOS)
    newest = [max(await bench.stamps(device)) for device in SERVOS]
    now = utcnow()
    assert all(timedelta(0) <= now - at < timedelta(seconds=1) for at in [*newest, sent[-1]])
    _bca_told(caplog, "5 beside a host clock, one axis")


def _bca_frame_with_points(client: TestClient, project: str, session_id: str) -> datetime:
    """The newest point of the first socket frame of the session that carries one."""
    token = bearer(**ALICE)["Authorization"][7:]
    deadline = time.monotonic() + 8
    with client.websocket_connect(f"/ws/v1/bench/sessions/{session_id}") as socket:
        socket.send_json({"type": "authenticate", "project_id": project, "token": token})
        while time.monotonic() < deadline:
            frame = socket.receive_json()
            points = [
                datetime.fromisoformat(point["timestamp"])
                for device in frame.get("devices", [])
                for series in device["signals"]
                for point in series["points"]
            ]
            if points:
                return max(points)
    pytest.fail("no socket frame carried a point")


def _bca_recent(client: TestClient, project: str) -> list[datetime]:
    recent = client.get(
        f"/api/v1/projects/{project}/bench/device-recent",
        headers=bearer(**ALICE),
        params={"device_id": list(SERVOS)},
    )
    return [
        datetime.fromisoformat(point["timestamp"])
        for device in recent.json()["data"]["devices"]
        for series in device["signals"]
        for point in series["points"]
    ]


def test_6_a_capture_on_its_own_clock_streams_at_the_present(
    make_app: Callable[..., FastAPI], caplog: pytest.LogCaptureFixture
) -> None:
    """The stall capture (its 2026-10-25 clock) and the since-boot capture, each replayed in
    real time for 3 s on the app's own session manager and the real clock: on the socket and in
    `device-recent` within 8 s of now."""
    app = make_app(bench_replay_root=FIXTURES)
    app.state.device_watch = None  # no port is ever enumerated here
    headers = bearer(**ALICE)
    with TestClient(app) as client:
        _, project = _setup_project(client, headers)
        arm: FakeArm = _run(lambda db: seed_fake_arm(db, uuid.UUID(project), user_id=None))
        for recording in (RECORDING, SINCE_BOOT):
            began = time.monotonic()
            started = client.post(
                f"/api/v1/projects/{project}/bench/sessions",
                headers=headers,
                json=_replay_body(arm.robot, recording, realtime=True),
            )
            assert started.status_code == 201, started.text
            session_id = started.json()["data"]["id"]
            on_socket = _bca_frame_with_points(client, project, session_id)
            time.sleep(max(0.0, 3 - (time.monotonic() - began)))
            recent = _bca_recent(client, project)
            now = datetime.now(UTC)
            client.post(
                f"/api/v1/projects/{project}/bench/sessions/{session_id}/stop", headers=headers
            )

            assert now - on_socket < timedelta(seconds=8), recording
            assert recent and all(now - at < timedelta(seconds=8) for at in recent), recording
    _bca_told(caplog, "6 both captures stream at the present")


# ---------------------------------------------------------------------------- 7 to 9: the readers


class _BcaSpy(_Stopwatch):
    """A real rule that also keeps, per part, the newest sample of every window it judged."""

    def __init__(self, rule: Any) -> None:
        super().__init__(rule)
        self.newest: dict[uuid.UUID, datetime] = {}

    def evaluate(self, ctx: WindowContext) -> list[RuleHit]:
        seen = [sample.timestamp for rows in ctx.samples.values() for sample in rows]
        if seen:
            self.newest[ctx.part_id] = max(self.newest.get(ctx.part_id, seen[0]), *seen)
        return super().evaluate(ctx)


async def _bca_two_boards(bench: _BcaBench) -> tuple[uuid.UUID, uuid.UUID]:
    async with bench.maker() as db:
        boot = await _lone_part(db, bench.project, "boot board", BOOT_REF)
        host = await _lone_part(db, bench.project, "host board", HOST_REF)
    return boot.id, host.id


async def _bca_feed_both(bench: _BcaBench, conn: FakeConn, seconds: int) -> None:
    """Both boards at 20 Hz on the frame clock: one on its clock since boot, one stamped on
    the host at its arrival."""
    assert bench.gate is not None
    frame = bench.gate.arrivals
    for k in range(seconds * 20):
        at = k * 0.05
        frame.move_to(at)
        board = BOOT + timedelta(seconds=5 + at)
        await conn.tap(TelemetryPacket(device_id=BOOT_REF, timestamp=board, seq=k, values=_BCA_Q))
        frame.move_to(at + 0.001)
        stamped = WALL + timedelta(seconds=at + 0.001)
        await conn.tap(TelemetryPacket(device_id=HOST_REF, timestamp=stamped, seq=k, values=_BCA_Q))


_BCA_Q: Final = {"board.position": 1.0}


async def test_7_the_window_evaluator_judges_both_boards_on_one_frontier(
    bca_bench: _BcaBench, caplog: pytest.LogCaptureFixture
) -> None:
    bench = bca_bench
    boot, host = await _bca_two_boards(bench)
    conn = _bca_host_conn()
    await _start(
        bench.manager,
        bench.project,
        conn,
        mode="real",
        provider="robot",
        device_refs=[BOOT_REF, HOST_REF],
    )
    await _bca_feed_both(bench, conn, seconds=4)
    (view,) = bench.views
    spy, clock = _BcaSpy(SIGNAL_RULES[0]), _Clock()
    evaluator = WindowEvaluator(
        bench.buffer,
        bench.maker,
        EnvelopeCache(InMemoryCacheStore()),
        [spy],
        BenchEventRing(),
        now=clock,
        cpu_budget_ms=60_000,
    )

    for _ in range(4):
        clock.at += timedelta(seconds=1)
        await evaluator.tick(view)

    assert set(spy.newest) == {boot, host}
    assert all(at > WALL + timedelta(seconds=3) for at in spy.newest.values())
    assert abs(spy.newest[boot] - spy.newest[host]) <= timedelta(milliseconds=50)
    _bca_told(caplog, "7 one frontier for both boards")


async def test_8_sol_reads_the_axis(bca_bench: _BcaBench, caplog: pytest.LogCaptureFixture) -> None:
    """The first tier's "latest position of servo 1" answers with a time of the session's axis."""
    bench = bca_bench
    await bench.replay(SINCE_BOOT)
    await bench.release(2)
    facts = GraphFactSources(bench.maker, bench.project, uuid.uuid4(), telemetry=bench.plumbing)

    answer = await _ask(
        bench.maker, bench.project, "what is the latest position of servo 1?", facts=facts
    )

    assert answer is not None
    assert WALL.strftime("%Y-%m-%d") in answer.text and "1970" not in answer.text
    _bca_told(caplog, "8 SOL reads the axis")


async def test_9_a_sim_session_stores_as_sent(
    bca_bench: _BcaBench, caplog: pytest.LogCaptureFixture
) -> None:
    bench = bca_bench
    conn = FakeConn()
    record = await _start(bench.manager, bench.project, conn)
    sent = [BOOT + timedelta(seconds=5 + k * 0.05) for k in range(12)]

    for k, at in enumerate(sent):
        await conn.tap(
            TelemetryPacket(device_id="sim/boot-joint", timestamp=at, seq=k, values=_BCA_Q)
        )

    assert await bench.stamps("sim/boot-joint") == sent
    row = bench.rows(record.id)["sim/boot-joint"]
    assert _bca_clock(row) == {
        "state": "as_sent",
        "basis": "since_boot",
        "stamped_by": "device",
        "method": None,
    }
    _bca_told(caplog, "9 a sim session stores as sent")
