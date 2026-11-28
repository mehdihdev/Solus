"""SOLUSDEV-330 P10-12: a robot link's packets in a session (P10 spec 1.9 and 1.10).

A robot link's connection declares, in its device facts, the alias source of its device ids
(`ros2`), the parts its packets may land on (`allowed`: its robot's own), its devices' fold
under the computer's ref, the link's clock offset and its row facts. The session ingests the
link's packets with that source, so a part mapped by its `ros2` alias resolves (in a session of
picked parts and past the unresolved cap too); a link packet that would land on a part not
allowed (listed nowhere) is dropped before the capture sink and every buffer and counted
unresolved on the computer's row, while a device the link does not fold (a laptop board) lands
as before; a real session's
`ros2` packet is recorded as a real one. A connection without these facts behaves as before.

Over the test database with the real resolver (`DbEntityResolver`) and a fake link connection.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from fixtures.session_clocks import fixed_arrival_clock
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.resolver import DbEntityResolver
from solus_api.graph.telemetry import IngestedPacket, TelemetryPlumbing
from solus_api.livebench.runs.capture import Capture, RunCaptureManager
from solus_api.livebench.runs.models import RunSummary
from solus_api.livebench.sessions import SessionManager
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_resolver import _part, _project, _seed
from test_run_analysis import manifest
from test_sessions import T0, FakeConn, _start

_TRL_REF = "ssh:" + "r" * 43
_TRL_ELBOW = "/joint_states/elbow"
_TRL_THEIRS = "/other_arm/joint_states/elbow"
_TRL_RAW = "/battery/voltage"
_TRL_BOARD = "BENCH-BOARD-0001"
_TRL_SENTENCE = "The robot computer's streamer stopped."


class _TrlLink(FakeConn):
    """A robot link's connection double: its device facts, as `RobotLinkConnection` declares."""

    def __init__(self, allowed: list[uuid.UUID], offset_us: int = -300_000) -> None:
        super().__init__()
        ids = [_TRL_ELBOW, _TRL_THEIRS, _TRL_RAW]
        self.device_facts = {
            "offsets": {_TRL_REF: offset_us},
            "folds": dict.fromkeys(ids, _TRL_REF),
            "alias_source": dict.fromkeys(ids, "ros2"),
            "allowed": allowed,
            "link": {_TRL_REF: {"carrier": "ssh", "late": 2, "fallback_reason": "udp_silent"}},
        }


def _trl_packet(device: str, ms: int = 0, **values: float) -> TelemetryPacket:
    """Stamped by a robot 300 ms ahead of the laptop's T0."""
    stamp = T0 + timedelta(milliseconds=300 + ms)
    return TelemetryPacket(device_id=device, timestamp=stamp, values=values or {"v": 1.0})


async def _trl_bench(
    engine: AsyncEngine, **kwargs: Any
) -> tuple[SessionManager, TelemetryPlumbing, uuid.UUID, uuid.UUID, uuid.UUID]:
    """A manager over the real resolver; the project, this robot's elbow (mapped by its `ros2`
    alias) and another robot's elbow (mapped by its own)."""
    maker = async_sessionmaker(engine, expire_on_commit=False)
    project = await _project(maker, "p10-12-session")
    mine, theirs = await _seed(
        maker,
        project,
        _part(project, "elbow", aliases=[{"provider": "ros2", "device_id": _TRL_ELBOW}]),
        _part(project, "their elbow", aliases=[{"provider": "ros2", "device_id": _TRL_THEIRS}]),
    )
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DbEntityResolver(maker))
    manager = SessionManager(plumbing, clock=fixed_arrival_clock(T0), **kwargs)
    return manager, plumbing, project, mine, theirs


async def _trl_real(
    manager: SessionManager, project: uuid.UUID, conn: FakeConn, **kwargs: Any
) -> Any:
    return await _start(
        manager,
        project,
        conn,
        mode="real",
        provider="robot",
        owner_user_id=kwargs.pop("owner", uuid.uuid4()),
        device_refs=[_TRL_REF],
        **kwargs,
    )


async def test_a_link_packet_resolves_a_part_by_its_ros2_alias(engine: AsyncEngine) -> None:
    manager, plumbing, project, mine, theirs = await _trl_bench(engine)
    conn = _TrlLink(allowed=[mine])
    record = await _trl_real(manager, project, conn)

    await conn.drive(_trl_packet(_TRL_ELBOW, position=0.5))

    out = manager.get(project, record.id)
    assert out.counts == {"ingested": 1, "unresolved": 0} and out.part_ids == [mine]
    view = await plumbing.get_recent_values(project, mine)
    assert [point.value for signal in view.signals for point in signal.points] == [0.5]
    assert [point.timestamp for signal in view.signals for point in signal.points] == [T0]
    await manager.aclose_all()


async def test_the_computers_row_counts_its_channels_and_reads_its_link_facts(
    engine: AsyncEngine,
) -> None:
    manager, _, project, mine, _ = await _trl_bench(engine)
    conn = _TrlLink(allowed=[mine])
    record = await _trl_real(manager, project, conn)

    await conn.drive(_trl_packet(_TRL_ELBOW), _trl_packet(_TRL_RAW, 1), _trl_packet(_TRL_THEIRS, 2))
    conn.device_facts = {
        **conn.device_facts,
        "link": {_TRL_REF: {"carrier": "udp", "error": _TRL_SENTENCE}},
    }

    (row,) = manager.get(project, record.id).links
    assert (row["source"], row["device_ref"], row["packets"], row["resolved"]) == (
        _TRL_REF,
        _TRL_REF,
        3,
        True,
    )
    assert (row["carrier"], row["error"], row["late"]) == ("udp", _TRL_SENTENCE, 0)
    assert row["clock"]["stamped_by"] == "device" and row["clock"]["method"] == "ssh-rtt8"
    await manager.aclose_all()


async def test_a_session_of_picked_parts_admits_the_alias_resolved_part(
    engine: AsyncEngine,
) -> None:
    """The admission check resolves with the link's alias source too: a part not picked (here
    allowed by the link too) is kept out, as a picked part's packet is let in."""
    manager, plumbing, project, mine, theirs = await _trl_bench(engine)
    conn = _TrlLink(allowed=[mine, theirs])
    record = await _trl_real(manager, project, conn, only_parts=[mine])

    await conn.drive(
        _trl_packet(_TRL_ELBOW, position=0.5),
        _trl_packet(_TRL_THEIRS, 1, position=0.7),
        _trl_packet(_TRL_RAW, 2),
    )

    out = manager.get(project, record.id)
    assert out.counts["ingested"] == 1 and out.part_ids == [mine]
    assert (await plumbing.get_recent_values(project, mine)).signals
    assert (await plumbing.get_recent_values(project, theirs)).signals == []
    await manager.aclose_all()


async def test_an_alias_resolved_part_gets_through_past_the_unresolved_cap(
    engine: AsyncEngine,
) -> None:
    manager, plumbing, project, mine, theirs = await _trl_bench(engine, device_ids_kept=1)
    conn = _TrlLink(allowed=[mine])
    record = await _trl_real(manager, project, conn)

    await conn.drive(_trl_packet(_TRL_RAW), _trl_packet(_TRL_ELBOW, 1, position=0.5))

    out = manager.get(project, record.id)
    assert out.counts == {"ingested": 1, "unresolved": 1} and out.part_ids == [mine]
    assert (await plumbing.get_recent_values(project, mine)).signals
    await manager.aclose_all()


async def test_a_packet_of_a_part_not_allowed_is_dropped_and_counted_unresolved(
    engine: AsyncEngine,
) -> None:
    manager, plumbing, project, mine, theirs = await _trl_bench(engine)
    handed: list[IngestedPacket] = []
    plumbing.capture_sink = handed.append
    conn = _TrlLink(allowed=[mine])
    record = await _trl_real(manager, project, conn)

    direct = await plumbing.ingest(
        project, _trl_packet(_TRL_THEIRS), source="ros2", only=frozenset({mine})
    )
    await conn.drive(_trl_packet(_TRL_THEIRS, 1, position=0.5))

    assert (direct.entity_id, direct.accepted) == (None, 0)
    assert handed == []
    assert (await plumbing.get_recent_values(project, theirs)).signals == []
    assert (await plumbing.get_device_recent(project, _TRL_THEIRS)).signals == []
    assert _TRL_THEIRS not in plumbing.observed_device_ids(project)
    out = manager.get(project, record.id)
    assert out.counts == {"ingested": 0, "unresolved": 1} and out.part_ids == []
    (row,) = out.links
    assert (row["source"], row["packets"], row["resolved"]) == (_TRL_REF, 1, False)
    await manager.aclose_all()


class _TrlEcho:
    """An observer that answers one event per packet, of the packet's own device."""

    def add(self, packet: TelemetryPacket) -> list[dict[str, Any]]:
        return [{"device_id": packet.device_id, "kind": "spike"}]

    def forget(self, device_id: str) -> None:
        return None


async def test_a_packet_the_allow_list_refuses_reaches_no_observer_ring_or_window(
    engine: AsyncEngine,
) -> None:
    """K28: refused before the observer. No event, no ring entry, nothing back to the tap."""
    events: list[tuple[uuid.UUID, dict[str, Any], uuid.UUID | None]] = []
    manager, _, project, mine, _ = await _trl_bench(
        engine, observer_factory=_TrlEcho, event_sink=lambda *e: events.append(e)
    )
    conn = _TrlLink(allowed=[mine])
    record = await _trl_real(manager, project, conn)

    back = await conn.tap(_trl_packet(_TRL_THEIRS, position=0.5))

    assert back == [] and events == []
    assert manager.get(project, record.id).counts == {"ingested": 0, "unresolved": 1}
    await conn.tap(_trl_packet(_TRL_ELBOW, 1, position=0.5))  # the control: an allowed part
    assert [(event["device_id"], entity) for _, event, entity in events] == [(_TRL_ELBOW, mine)]
    await manager.aclose_all()


async def test_a_link_packet_of_another_robots_part_listed_nowhere_is_dropped(
    engine: AsyncEngine,
) -> None:
    """S1: the allow-list needs nothing listed about the other robot (a deny-list did)."""
    manager, plumbing, project, mine, theirs = await _trl_bench(engine)
    handed: list[IngestedPacket] = []
    plumbing.capture_sink = handed.append
    conn = _TrlLink(allowed=[mine])
    assert str(theirs) not in repr(conn.device_facts)
    record = await _trl_real(manager, project, conn)

    await conn.drive(_trl_packet(_TRL_THEIRS, position=0.5), _trl_packet(_TRL_ELBOW, 1))

    assert [item.entity_id for item in handed] == [mine]
    assert (await plumbing.get_recent_values(project, theirs)).signals == []
    out = manager.get(project, record.id)
    assert out.counts == {"ingested": 1, "unresolved": 1} and out.part_ids == [mine]
    await manager.aclose_all()


async def test_a_laptop_board_beside_the_link_still_lands_on_its_own_part(
    engine: AsyncEngine,
) -> None:
    """A device no link folds (a board on the laptop) is not held to the link's allow-list."""
    manager, plumbing, project, mine, _ = await _trl_bench(engine)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    (board,) = await _seed(maker, project, _part(project, "board", external_ref=_TRL_BOARD))
    conn = _TrlLink(allowed=[mine])
    record = await _trl_real(manager, project, conn)

    await conn.drive(_trl_packet(_TRL_BOARD, position=0.25))

    out = manager.get(project, record.id)
    assert out.counts == {"ingested": 1, "unresolved": 0} and out.part_ids == [board]
    assert (await plumbing.get_recent_values(project, board)).signals
    await manager.aclose_all()


async def test_a_ros2_packet_of_a_real_session_is_recorded_as_a_real_one(
    engine: AsyncEngine,
) -> None:
    manager, plumbing, project, mine, theirs = await _trl_bench(engine)
    user, run = uuid.uuid4(), manifest()
    run.packets = []
    conn = _TrlLink(allowed=[mine])
    record = await _trl_real(manager, project, conn, owner=user)
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=run.robot_id,
        session_id=record.id,
        name="Robot link",
        origin="live",
        status="running",
        started_at=T0 - timedelta(seconds=1),
    )
    capture = Capture(project, user, info, run, 100)
    captures = RunCaptureManager(None, None, manager)  # type: ignore[arg-type]
    captures.active[info.id] = capture
    handed: list[IngestedPacket] = []

    def sink(item: IngestedPacket) -> None:
        handed.append(item)
        captures.ingest(item)

    plumbing.capture_sink = sink

    await conn.drive(_trl_packet(_TRL_ELBOW, position=0.5))

    assert [(item.source, item.entity_id) for item in handed] == [("ros2", mine)]
    assert capture.recorded == 1
    (kept,) = capture.sample.packets()
    assert kept.timestamp == T0 and kept.producer_at == T0 + timedelta(milliseconds=300)
    await manager.aclose_all()


async def test_a_connection_without_the_facts_resolves_as_before(engine: AsyncEngine) -> None:
    """No alias source: the `ros2` alias does not resolve; nothing is refused or folded."""
    manager, plumbing, project, mine, _ = await _trl_bench(engine)
    conn = FakeConn()
    record = await _trl_real(manager, project, conn)

    await conn.drive(_trl_packet(_TRL_ELBOW))

    out = manager.get(project, record.id)
    assert out.counts == {"ingested": 0, "unresolved": 1} and out.part_ids == []
    (row,) = out.links
    assert (row["source"], row["carrier"], "late" in row) == (_TRL_ELBOW, None, False)
    assert (await plumbing.get_recent_values(project, mine)).signals == []
    await manager.aclose_all()
