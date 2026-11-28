"""SOLUSDEV-330 P3-10: the session tap — one stamp, the hold, placement, link clocks.

The manager's tap stamps each packet's arrival before anything awaits, hands it to the
session's clock, ingests what the clock places (`[]` while a device holds), and answers what
the window aggregators see. The session's link rows read the clock's facts, `clocks_of` its run
rows. Over the real plumbing and the in-memory buffer; arrivals come from a frame clock the
test moves (`fixtures.session_clocks`), so every time asserted here is exact.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fixtures.session_clocks import FrameArrivalClock
from livebench.telemetry.windowing import WindowAggregator
from solus_api.agent.interfaces import TelemetryWindow, TelemetryWindowSummary
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.resolver import DictEntityResolver
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.hardware.local_runtime import BrainsConnection
from solus_api.livebench.bench_subjects import present_session
from solus_api.livebench.sessions import SessionManager, SessionView
from test_sessions import FakeConn, _Evaluator, _start

WALL = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)
BOOT = datetime(1970, 1, 1, tzinfo=UTC)
STEP = 0.05  # 20 Hz: the eleventh packet of a hold spans 0.5 s and settles it
LATENCY = 0.002
SETTLED_AT = 10  # the packet index whose arrival settles a fresh hold
BOARD = "usb:BOARD-0001"


class _StpObserver:
    """A session observer double: one event a packet, naming its device and time."""

    def __init__(self) -> None:
        self.seen: list[TelemetryPacket] = []
        self.forgotten: list[str] = []

    def add(self, packet: TelemetryPacket) -> list[dict[str, Any]]:
        self.seen.append(packet)
        return [{"device_id": packet.device_id, "at": packet.timestamp}]

    def forget(self, device_id: str) -> None:
        self.forgotten.append(device_id)


class _StpMovingResolver(DictEntityResolver):
    """A resolver that moves the frame clock by 200 ms while it resolves."""

    def __init__(self, mapping: dict[tuple[uuid.UUID, str], uuid.UUID], frame: _StpFrame) -> None:
        super().__init__(mapping)
        self._frame = frame

    async def resolve(
        self, project_id: uuid.UUID, device_id: str, *, source: str | None = None
    ) -> uuid.UUID | None:
        self._frame.advance(0.2)
        return await super().resolve(project_id, device_id, source=source)


class _StpFrame(FrameArrivalClock):
    """The frame clock, remembering where it stands."""

    def __init__(self) -> None:
        super().__init__(WALL)
        self.at = 0.0

    def move_to(self, seconds: float) -> None:
        self.at = seconds
        super().move_to(seconds)

    def advance(self, seconds: float) -> None:
        self.move_to(self.at + seconds)


class _StpRig:
    """A manager over the real plumbing, its buffer and a frame clock."""

    def __init__(self, resolved: dict[str, uuid.UUID], **kwargs: Any) -> None:
        self.project = uuid.uuid4()
        self.frame = _StpFrame()
        self.buffer = InMemoryTelemetryBuffer()
        mapping = {(self.project, device): entity for device, entity in resolved.items()}
        resolver = kwargs.pop("resolver", None) or DictEntityResolver(mapping)
        self.plumbing = TelemetryPlumbing(self.buffer, resolver)
        self.manager = SessionManager(self.plumbing, clock=self.frame.clock, **kwargs)

    async def start(self, conn: Any, **kwargs: Any) -> Any:
        defaults: dict[str, Any] = {"mode": "real", "provider": "robot"}
        return await _start(self.manager, self.project, conn, **{**defaults, **kwargs})

    async def feed(self, conn: Any, packet: TelemetryPacket, at: float) -> Sequence[Any]:
        self.frame.move_to(at)
        answered: Sequence[Any] = await conn.tap(packet)
        return answered

    async def samples(self, entity: uuid.UUID, signal: str = "q") -> list[datetime]:
        return [s.timestamp for s in await self.buffer.recent(self.project, entity, signal)]


def _stp_conn(stamps: dict[str, str] | None = None) -> FakeConn:
    conn = FakeConn()
    if stamps is not None:
        conn.device_facts = {"stamps": stamps}
    return conn


def _stp_boot(k: int, *, device: str = BOARD, seq: int | None = None, boot_s: float = 5.0) -> Any:
    """Packet `k` of a since-boot board: `boot_s` plus `k` steps since boot, `seq` k."""
    at = BOOT + timedelta(seconds=boot_s + k * STEP)
    return TelemetryPacket(
        device_id=device, timestamp=at, seq=k if seq is None else seq, values={"q": float(k)}
    )


def _stp_arrival(k: int, start: float = 0.0) -> float:
    return start + k * STEP + LATENCY


def _stp_axis(seconds: float) -> datetime:
    return WALL + timedelta(microseconds=round(seconds * 1_000_000))


async def _stp_settle(rig: _StpRig, conn: FakeConn, *, start: float = 0.0, **kw: Any) -> list[Any]:
    """Feed a fresh hold's packets 0..SETTLED_AT; what the tap answered for each."""
    return [
        await rig.feed(conn, _stp_boot(k, **kw), _stp_arrival(k, start))
        for k in range(SETTLED_AT + 1)
    ]


async def test_the_arrival_is_stamped_before_the_admission_awaits() -> None:
    entity = uuid.uuid4()
    rig = _StpRig({})
    rig.plumbing = TelemetryPlumbing(
        rig.buffer, _StpMovingResolver({(rig.project, BOARD): entity}, rig.frame)
    )
    rig.manager = SessionManager(rig.plumbing, clock=rig.frame.clock)
    conn = _stp_conn({BOARD: "host"})
    record = await rig.start(conn, device_refs=[BOARD], only_parts=[entity])
    packet = TelemetryPacket(device_id=BOARD, timestamp=WALL, values={"q": 1.0})

    (stored,) = await rig.feed(conn, packet, 0.0)

    (row,) = rig.manager.get(rig.project, record.id).links
    assert rig.frame.at == pytest.approx(0.4)  # two resolves, 200 ms each
    assert row["last_at"] == WALL.isoformat().replace("+00:00", "Z")
    assert row["delay_ms"] == 0.0  # arrival − producer time, the arrival before the resolves
    assert stored.timestamp == WALL


async def test_a_since_boot_device_of_a_real_session_is_held_then_placed_at_its_arrivals() -> None:
    entity = uuid.uuid4()
    rig = _StpRig({BOARD: entity})
    conn = _stp_conn({BOARD: "per_packet"})
    record = await rig.start(conn, device_refs=[BOARD])

    answers = await _stp_settle(rig, conn)

    assert answers[:SETTLED_AT] == [[] for _ in range(SETTLED_AT)]
    released = answers[SETTLED_AT]
    arrivals = [_stp_axis(_stp_arrival(k)) for k in range(SETTLED_AT + 1)]
    assert [p.timestamp for p in released] == arrivals
    assert await rig.samples(entity) == arrivals
    assert rig.manager.get(rig.project, record.id).counts == {"ingested": 11, "unresolved": 0}


async def test_nothing_is_buffered_or_counted_while_the_device_holds() -> None:
    entity = uuid.uuid4()
    rig = _StpRig({BOARD: entity})
    conn = _stp_conn()
    record = await rig.start(conn, device_refs=[BOARD])
    for k in range(SETTLED_AT):
        assert await rig.feed(conn, _stp_boot(k), _stp_arrival(k)) == []
    assert await rig.samples(entity) == []
    assert rig.manager.get(rig.project, record.id).counts == {"ingested": 0, "unresolved": 0}


async def test_a_host_stamped_device_and_every_packet_of_a_sim_session_are_stored_as_sent() -> None:
    entity, sim_entity = uuid.uuid4(), uuid.uuid4()
    rig = _StpRig({BOARD: entity, "world/arm": sim_entity})
    real, sim = _stp_conn({BOARD: "host"}), _stp_conn()
    await rig.start(real, device_refs=[BOARD])
    await rig.start(sim, mode="sim", provider="sim-provider")
    host_times = [_stp_axis(k * STEP) for k in range(3)]

    for k, at in enumerate(host_times):
        packet = TelemetryPacket(device_id=BOARD, timestamp=at, values={"q": float(k)})
        assert [p.timestamp for p in await rig.feed(real, packet, k * STEP + 0.001)] == [at]
    boot = [_stp_boot(k, device="world/arm") for k in range(3)]
    for k, packet in enumerate(boot):
        assert await rig.feed(sim, packet, _stp_arrival(k)) == [packet]

    assert await rig.samples(entity) == host_times
    assert await rig.samples(sim_entity) == [p.timestamp for p in boot]  # 1970, as sent


async def test_the_parts_the_observer_and_the_tap_carry_placed_times() -> None:
    entity, robot = uuid.uuid4(), uuid.uuid4()
    observer, events, evaluator = _StpObserver(), list[dict[str, Any]](), _Evaluator()
    rig = _StpRig(
        {BOARD: entity},
        observer_factory=lambda: observer,
        event_sink=lambda project, event, found: events.append(event),
        evaluator_factory=lambda view: evaluator,
    )
    conn = _stp_conn()
    await rig.start(conn, device_refs=[BOARD], robot_entity_id=robot)

    released = (await _stp_settle(rig, conn))[SETTLED_AT]

    first = _stp_axis(_stp_arrival(0))
    (view,) = evaluator.views
    assert isinstance(view, SessionView)
    assert view.parts == {entity: {"q": first}}
    placed = [p.timestamp for p in released]
    assert [p.timestamp for p in observer.seen] == placed
    assert [event["at"] for event in events] == placed
    assert placed[0] == first
    await rig.manager.aclose_all()


async def test_a_restart_forgets_the_device_and_counts_a_reset_not_a_disorder() -> None:
    entity = uuid.uuid4()
    observer, events = _StpObserver(), list[dict[str, Any]]()
    rig = _StpRig(
        {BOARD: entity},
        observer_factory=lambda: observer,
        event_sink=lambda project, event, found: events.append(event),
    )
    conn = _stp_conn()
    record = await rig.start(conn, device_refs=[BOARD])
    await _stp_settle(rig, conn)
    for k in range(SETTLED_AT + 1, 20):
        await rig.feed(conn, _stp_boot(k), _stp_arrival(k))
    before = len(events)

    restart = _stp_arrival(20)
    released = (await _stp_settle(rig, conn, start=restart, boot_s=0.1))[SETTLED_AT]

    assert observer.forgotten == [BOARD]
    assert len(events) == before + len(released)  # it keeps raising events
    assert released[0].timestamp > _stp_axis(_stp_arrival(19))
    (row,) = rig.manager.get(rig.project, record.id).links
    assert (row["out_of_order"], row["resets"], row["dropped"]) == (0, 1, 0)


async def test_after_a_host_suspend_the_boards_placed_packets_reach_the_buffer_at_the_wall() -> (
    None
):
    """R17: the laptop slept 1 h (the monotonic clock stood, the wall moved on). The session
    re-anchors its axis, the board holds again and its placed packets land within 2 s of the
    wall clock, where the stream's 8 s window and `device-recent` read them."""
    entity = uuid.uuid4()
    rig = _StpRig({BOARD: entity})
    conn = _stp_conn()
    record = await rig.start(conn, device_refs=[BOARD])
    await _stp_settle(rig, conn)
    rig.frame.step(3600.0)

    later = range(SETTLED_AT + 1, 2 * SETTLED_AT + 2)
    answers = [
        await rig.feed(conn, _stp_boot(k, boot_s=5.0 + 3600.0), _stp_arrival(k)) for k in later
    ]

    assert answers[:SETTLED_AT] == [[] for _ in range(SETTLED_AT)]  # it holds again
    wall_now = _stp_axis(3600.0 + rig.frame.at)
    placed = (await rig.samples(entity))[SETTLED_AT + 1 :]
    assert len(placed) == SETTLED_AT + 1
    assert all(wall_now - timedelta(seconds=2) <= at <= wall_now for at in placed)
    (row,) = rig.manager.get(rig.project, record.id).links
    assert (row["resets"], row["out_of_order"], row["dropped"]) == (0, 0, 0)


async def test_a_board_that_restarted_during_a_suspend_is_forgotten_and_counted_as_a_reset() -> (
    None
):
    """S3.1: the board ran to seq 19, the laptop slept 1 h and the board reset in it. Its first
    packet after resume (seq 0) is a reset as well as a new segment: the observer forgets the
    board and the link counters re-base its seq."""
    entity = uuid.uuid4()
    observer, events = _StpObserver(), list[dict[str, Any]]()
    rig = _StpRig(
        {BOARD: entity},
        observer_factory=lambda: observer,
        event_sink=lambda project, event, found: events.append(event),
    )
    conn = _stp_conn()
    record = await rig.start(conn, device_refs=[BOARD])
    await _stp_settle(rig, conn)
    for k in range(SETTLED_AT + 1, 20):
        await rig.feed(conn, _stp_boot(k), _stp_arrival(k))
    rig.frame.step(3600.0)

    released = (await _stp_settle(rig, conn, start=_stp_arrival(20), boot_s=0.1))[SETTLED_AT]

    assert observer.forgotten == [BOARD]
    assert [p.seq for p in observer.seen[-len(released) :]] == list(range(SETTLED_AT + 1))
    (row,) = rig.manager.get(rig.project, record.id).links
    assert (row["out_of_order"], row["resets"], row["dropped"]) == (0, 1, 0)


async def test_the_record_reads_the_session_clock() -> None:
    entity = uuid.uuid4()
    rig = _StpRig({BOARD: entity})
    conn = _stp_conn()
    record = await rig.start(conn, device_refs=[BOARD])
    await _stp_settle(rig, conn)

    (row,) = rig.manager.get(rig.project, record.id).links

    clock = row["clock"]
    assert (clock["state"], clock["basis"], clock["stamped_by"], clock["method"]) == (
        "aligned",
        "since_boot",
        "device",
        "arrival_min",
    )
    assert row["delay_ms"] == 0.0
    assert row["last_at"] == _stp_axis(_stp_arrival(SETTLED_AT)).isoformat().replace("+00:00", "Z")
    assert row["status"] == "connected"
    rig.frame.move_to(_stp_arrival(SETTLED_AT) + 4.0)
    (row,) = rig.manager.get(rig.project, record.id).links
    assert row["status"] == "stale"  # the session clock's monotonic now, not the process's


async def test_clocks_of_returns_one_row_a_device_also_after_the_session_ended() -> None:
    entity, other = uuid.uuid4(), uuid.uuid4()
    rig = _StpRig({BOARD: entity, "usb:BOARD-0002": other})
    conn = _stp_conn()
    record = await rig.start(conn, device_refs=[BOARD, "usb:BOARD-0002"])
    assert rig.manager.clocks_of(rig.project, record.id) == []
    await _stp_settle(rig, conn)
    host = TelemetryPacket(device_id="usb:BOARD-0002", timestamp=_stp_axis(1.0), values={"q": 1})
    await rig.feed(conn, host, 1.0)

    await rig.manager.stop(rig.project, record.id)
    rows = rig.manager.clocks_of(rig.project, record.id)

    assert [(r.device_id, r.basis, r.method) for r in rows] == [
        (BOARD, "since_boot", "arrival_min"),
        ("usb:BOARD-0002", "wall", None),
    ]
    assert rows[0].segments[0].from_seq == 0


async def test_a_session_stopped_while_a_device_holds_drops_the_held_packets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    entity = uuid.uuid4()
    rig = _StpRig({BOARD: entity})
    conn = _stp_conn()
    record = await rig.start(conn, device_refs=[BOARD])
    for k in range(3):
        await rig.feed(conn, _stp_boot(k), _stp_arrival(k))

    with caplog.at_level(logging.INFO, logger="solus_api.livebench.sessions"):
        await rig.manager.stop(rig.project, record.id)

    assert any(
        "held packets dropped" in r.message and "count=3" in r.message for r in caplog.records
    )
    assert await rig.samples(entity) == []
    assert rig.manager.get(rig.project, record.id).counts["ingested"] == 0


async def test_a_packet_a_real_session_does_not_admit_reaches_the_aggregators_at_its_arrival() -> (
    None
):
    """S2.1: picked parts hold the board while a since-boot stray of another part is not
    admitted. The stray reaches the aggregators at its arrival, so no window is dated 1970 and
    the stray's signal is still summarised after the board is placed."""
    picked, other = uuid.uuid4(), uuid.uuid4()
    rig = _StpRig({BOARD: picked, "usb:BOARD-0002": other})
    conn = _stp_conn()
    await rig.start(conn, device_refs=[BOARD], only_parts=[picked])
    aggregator = WindowAggregator(window=TelemetryWindow(duration_seconds=0.25))
    summaries: list[TelemetryWindowSummary] = []

    async def pump(packet: TelemetryPacket, at: float) -> Sequence[TelemetryPacket]:
        answered = await rig.feed(conn, packet, at)
        summaries.extend(s for p in answered if (s := aggregator.add(p)) is not None)
        return answered

    def stray(k: int) -> TelemetryPacket:
        at = BOOT + timedelta(seconds=7.0 + k * STEP)
        return TelemetryPacket(device_id="usb:BOARD-0002", timestamp=at, seq=k, values={"r": 1.0})

    (first,) = await pump(stray(0), 0.001)
    for k in range(3 * SETTLED_AT):
        await pump(_stp_boot(k), _stp_arrival(k))
        await pump(stray(k + 1), _stp_arrival(k) + 0.001)

    assert first.timestamp == _stp_axis(0.001)
    assert (first.device_id, first.seq, first.values) == ("usb:BOARD-0002", 0, {"r": 1.0})
    assert summaries and all(s.window_start >= WALL for s in summaries)
    assert "r" in summaries[-1].signals and "q" in summaries[-1].signals
    assert await rig.samples(other, "r") == []


async def test_a_packet_a_sim_session_does_not_admit_keeps_its_own_time() -> None:
    picked, other = uuid.uuid4(), uuid.uuid4()
    rig = _StpRig({"world/arm": picked, "world/leg": other})
    conn = _stp_conn()
    await rig.start(conn, mode="sim", provider="sim-provider", only_parts=[picked])
    stray = TelemetryPacket(device_id="world/leg", timestamp=BOOT, seq=0, values={"q": 1.0})

    answered = await rig.feed(conn, stray, 0.0)

    assert list(answered) == [stray]
    assert answered[0] is stray
    assert await rig.samples(other) == []


class _StpSwitchResolver(DictEntityResolver):
    """A resolver whose bindings a test removes and restores."""

    def __init__(self) -> None:
        super().__init__({})
        self.bound: dict[str, uuid.UUID] = {}

    async def resolve(
        self, project_id: uuid.UUID, device_id: str, *, source: str | None = None
    ) -> uuid.UUID | None:
        return self.bound.get(device_id)


async def test_a_teammate_reads_no_clock_of_a_device_after_it_stopped_resolving() -> None:
    """S2.2: the board's part resolves and is placed, then its binding is removed and the
    producer restarts. The reset and the clock after it are the owner's alone: the board row a
    teammate reads carries none of them until the part resolves again."""
    entity, owner, teammate, part = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), f"{BOARD}/2"
    resolver = _StpSwitchResolver()
    resolver.bound[part] = entity
    rig = _StpRig({}, resolver=resolver)
    conn = _stp_conn()
    record = await rig.start(conn, device_refs=[BOARD], owner_user_id=owner)
    await _stp_settle(rig, conn, device=part)

    def board() -> dict[str, Any]:
        out = rig.manager.get(rig.project, record.id)
        theirs = present_session(out, viewer_id=teammate, owner_id=owner, recording=None)
        rows: list[dict[str, Any]] = list(theirs.links)
        (row,) = rows
        return row

    assert board()["clock"]["state"] == "aligned"
    del resolver.bound[part]
    restart = _stp_arrival(20)
    await _stp_settle(rig, conn, start=restart, boot_s=0.1, device=part)

    gone = board()
    assert (gone["source"], gone["clock"], gone["delay_ms"]) == (BOARD, None, None)
    assert (gone["resets"], gone["wraps"]) == (0, 0)
    resolver.bound[part] = entity
    k = SETTLED_AT + 1
    await rig.feed(conn, _stp_boot(k, device=part, boot_s=0.1), _stp_arrival(k, restart))
    back = board()
    assert (back["clock"]["state"], back["resets"]) == ("aligned", 1)


async def test_a_session_over_two_brains_reads_both_brains_stamps() -> None:
    left_part, right_part = uuid.uuid4(), uuid.uuid4()
    rig = _StpRig({"usb:LEFT": left_part, "usb:RIGHT": right_part})
    left, right = _stp_conn({"usb:LEFT": "host"}), _stp_conn({"usb:RIGHT": "device"})
    brains = BrainsConnection([left, right])
    record = await rig.start(brains, device_refs=["usb:LEFT", "usb:RIGHT"])
    for conn, device in ((left, "usb:LEFT"), (right, "usb:RIGHT")):
        packet = TelemetryPacket(device_id=device, timestamp=WALL, values={"q": 1.0})
        await rig.feed(conn, packet, 0.001)

    rows = {row["source"]: row for row in rig.manager.get(rig.project, record.id).links}

    assert rows["usb:LEFT"]["clock"]["stamped_by"] == "host"
    assert rows["usb:LEFT"]["clock"]["state"] == "host"
    assert rows["usb:RIGHT"]["clock"]["stamped_by"] == "device"
    assert rows["usb:RIGHT"]["clock"]["state"] == "as_sent"
    await asyncio.wait_for(rig.manager.aclose_all(), timeout=5)
