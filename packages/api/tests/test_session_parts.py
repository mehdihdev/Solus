"""SOLUSDEV-330 P3-10: how a session roots and notes its resolved parts (`session_parts.py`).

Moved out of `sessions.py` unchanged: a part is rooted once under the session's declared root,
else its robot, else itself, bounded by `kept`; a sim session's wire robot is the one robot its
parts share; each part keeps the event time its channels began, bounded. No manager: a plain
session record in, its fields after."""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

import pytest
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.session_parts import LiveParts, note_part, rest_part, root_part

T0 = datetime(2026, 1, 1, tzinfo=UTC)


@dataclass
class _TspSession:
    """A session record double: only the fields the part helpers read and write."""

    mode: Literal["sim", "real"] = "real"
    declared_root: uuid.UUID | None = None
    robot_entity_id: uuid.UUID | None = None
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    project_id: uuid.UUID = field(default_factory=uuid.uuid4)
    tried_parts: dict[uuid.UUID, uuid.UUID | None] = field(default_factory=dict)
    roots: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)
    parts: dict[uuid.UUID, dict[str, datetime]] = field(default_factory=dict)
    rested: set[uuid.UUID] = field(default_factory=set)


def _tsp_robots(
    robots: dict[uuid.UUID, uuid.UUID], asked: list[uuid.UUID]
) -> Callable[[uuid.UUID, uuid.UUID], Awaitable[uuid.UUID | None]]:
    async def robot_of(project_id: uuid.UUID, part_id: uuid.UUID) -> uuid.UUID | None:
        asked.append(part_id)
        return robots.get(part_id)

    return robot_of


def _tsp_packet(values: dict[str, float], at: datetime = T0) -> TelemetryPacket:
    return TelemetryPacket(device_id="usb:BOARD-0001", timestamp=at, values=values)


async def test_root_part_roots_under_the_declared_root_without_a_lookup() -> None:
    root, part = uuid.uuid4(), uuid.uuid4()
    asked: list[uuid.UUID] = []
    session = _TspSession(declared_root=root)
    await root_part(session, part, kept=8, robot_of_part=_tsp_robots({}, asked))
    assert session.roots == {part: root}
    assert asked == []


async def test_root_part_roots_under_the_parts_robot_else_itself_once_a_part() -> None:
    robot, on_robot, alone = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    asked: list[uuid.UUID] = []
    session = _TspSession()
    lookup = _tsp_robots({on_robot: robot}, asked)
    for part in (on_robot, alone, on_robot):
        await root_part(session, part, kept=8, robot_of_part=lookup)
    assert session.roots == {on_robot: robot, alone: alone}
    assert asked == [on_robot, alone]  # once a part
    assert session.robot_entity_id is None  # a real session's record names no robot here


async def test_root_part_with_no_lookup_or_a_failing_one_roots_a_part_under_itself() -> None:
    part, other = uuid.uuid4(), uuid.uuid4()

    async def broken(project_id: uuid.UUID, part_id: uuid.UUID) -> uuid.UUID | None:
        raise RuntimeError("graph down")

    session = _TspSession()
    await root_part(session, part, kept=8, robot_of_part=None)
    await root_part(session, other, kept=8, robot_of_part=broken)
    assert session.roots == {part: part, other: other}


async def test_root_part_is_bounded_by_kept() -> None:
    session, asked = _TspSession(), list[uuid.UUID]()
    for _ in range(5):
        await root_part(session, uuid.uuid4(), kept=3, robot_of_part=_tsp_robots({}, asked))
    assert len(session.tried_parts) == 3
    assert len(session.roots) == 3


async def test_a_sim_session_keeps_its_one_robot_and_two_robots_set_it_to_none() -> None:
    robot_a, robot_b = uuid.uuid4(), uuid.uuid4()
    part_a, part_a2, part_b = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    lookup = _tsp_robots({part_a: robot_a, part_a2: robot_a, part_b: robot_b}, [])
    session = _TspSession(mode="sim")
    await root_part(session, part_a, kept=8, robot_of_part=lookup)
    await root_part(session, part_a2, kept=8, robot_of_part=lookup)
    one_robot = session.robot_entity_id
    await root_part(session, part_b, kept=8, robot_of_part=lookup)
    assert one_robot == robot_a
    assert session.robot_entity_id is None
    assert session.roots == {part_a: robot_a, part_a2: robot_a, part_b: robot_b}


def test_note_part_keeps_the_first_seen_time_of_each_channel() -> None:
    session, part = _TspSession(), uuid.uuid4()
    later = T0 + timedelta(seconds=1)
    note_part(session, part, _tsp_packet({"a": 1.0}), kept=8, channels_kept=4)
    note_part(session, part, _tsp_packet({"a": 2.0, "b": 3.0}, later), kept=8, channels_kept=4)
    assert session.parts == {part: {"a": T0, "b": later}}


@pytest.mark.parametrize(("kept", "channels_kept"), [(2, 3)])
def test_note_part_is_bounded_in_parts_and_channels(kept: int, channels_kept: int) -> None:
    session = _TspSession()
    packet = _tsp_packet({f"c{i}": float(i) for i in range(6)})
    for _ in range(4):
        note_part(session, uuid.uuid4(), packet, kept=kept, channels_kept=channels_kept)
    assert len(session.parts) == kept
    assert all(len(channels) == channels_kept for channels in session.parts.values())


# ---------------------------------------------------------------------- a part at rest (B4)


def _tsp_two_noted() -> tuple[_TspSession, uuid.UUID, uuid.UUID]:
    session, a, b = _TspSession(), uuid.uuid4(), uuid.uuid4()
    note_part(session, a, _tsp_packet({"brightness": 1.0}), kept=8, channels_kept=4)
    note_part(session, b, _tsp_packet({"brightness": 2.0}), kept=8, channels_kept=4)
    return session, a, b


def test_a_part_at_rest_leaves_the_live_parts_and_stays_among_the_resolved() -> None:
    session, a, b = _tsp_two_noted()
    live = LiveParts(session.parts, session.rested)

    assert rest_part(session, b) is True

    assert dict(live) == {a: {"brightness": T0}} and len(live) == 1 and list(live) == [a]
    assert b not in live and live.get(b) is None
    with pytest.raises(KeyError):
        live[b]
    assert set(session.parts) == {a, b}  # still resolved: the record's part_ids keep it


def test_a_part_never_noted_does_not_rest() -> None:
    session, a, b = _tsp_two_noted()
    stranger = uuid.uuid4()

    assert rest_part(session, stranger) is False

    assert session.rested == set()
    assert set(LiveParts(session.parts, session.rested)) == {a, b}


def test_a_packet_of_a_part_at_rest_notes_it_live_again() -> None:
    session, a, b = _tsp_two_noted()
    live = LiveParts(session.parts, session.rested)
    rest_part(session, b)
    rest_part(session, b)  # twice is once

    later = T0 + timedelta(seconds=5)
    note_part(session, b, _tsp_packet({"brightness": 3.0}, later), kept=8, channels_kept=4)

    assert set(live) == {a, b} and session.rested == set()
    assert live[b] == {"brightness": T0}  # the channel's first time, as before


def test_the_live_parts_follow_the_session_as_it_changes() -> None:
    session = _TspSession()
    live = LiveParts(session.parts, session.rested)
    part = uuid.uuid4()
    assert len(live) == 0 and dict(live) == {}

    note_part(session, part, _tsp_packet({"a": 1.0}), kept=8, channels_kept=4)

    assert dict(live) == {part: {"a": T0}}  # LIVE, as the evaluator reads it
