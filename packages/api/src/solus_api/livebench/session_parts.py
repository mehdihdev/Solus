"""SOLUSDEV-330 P3-10: how a bench session roots and notes its resolved parts.

Moved out of `sessions.py` unchanged (its line budget): a resolved part is rooted once, under
the session's declared root, else its robot, else itself; a sim session's wire robot is the one
robot its parts share; each part remembers the event time each of its channels began. Both are
bounded (SOLUSDEV-321 P2-T3, SOLUSDEV-330 P1). The session record is the manager's; these
functions change only the fields `PartSession` names.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterator, Mapping
from collections.abc import Set as AbstractSet
from datetime import datetime
from typing import Protocol
from uuid import UUID

from solus_api.graph.packet import TelemetryPacket

logger = logging.getLogger(__name__)

#: the lookup of the robot a part is on: (project id, part id) -> the robot, or None
RobotOfPart = Callable[[UUID, UUID], Awaitable[UUID | None]]


class PartSession(Protocol):
    """The fields of a session record the part helpers read and write."""

    robot_entity_id: UUID | None

    @property
    def id(self) -> UUID: ...

    @property
    def project_id(self) -> UUID: ...

    @property
    def mode(self) -> str: ...  # "sim" or "real"

    @property
    def declared_root(self) -> UUID | None: ...

    @property
    def tried_parts(self) -> dict[UUID, UUID | None]: ...

    @property
    def roots(self) -> dict[UUID, UUID]: ...

    @property
    def parts(self) -> dict[UUID, dict[str, datetime]]: ...

    @property
    def rested(self) -> set[UUID]: ...  # the noted parts at rest (`rest_part`)


async def root_part(
    session: PartSession, part_id: UUID, *, kept: int, robot_of_part: RobotOfPart | None
) -> None:
    """Name the root a resolved part is judged under, once per part and for at most `kept`
    parts: the session's declared root, else the part's robot, else the part itself. A sim
    session's wire robot (P5-T3) is still the one robot its parts share — a second robot sets
    it to None — but every part is judged under its own root either way."""
    if part_id in session.tried_parts or len(session.tried_parts) >= kept:
        return
    session.tried_parts[part_id] = None
    if session.declared_root is not None:
        session.roots[part_id] = session.declared_root
        return
    robot = session.tried_parts[part_id] = await _spt_robot_for(session, part_id, robot_of_part)
    session.roots[part_id] = robot or part_id
    if session.mode == "sim" and robot is not None:
        _spt_wire_robot(session, robot)


def _spt_wire_robot(session: PartSession, robot: UUID) -> None:
    """A sim session's record names the one robot its parts share, and none for two."""
    robots = {found for found in session.tried_parts.values() if found is not None}
    if len(robots) == 1 and session.robot_entity_id is None:
        session.robot_entity_id = robot
    elif len(robots) > 1 and session.robot_entity_id is not None:
        logger.warning(
            "sim session streams parts of two robots; its record names none: project=%s session=%s",
            session.project_id,
            session.id,
        )
        session.robot_entity_id = None


async def _spt_robot_for(
    session: PartSession, part_id: UUID, robot_of_part: RobotOfPart | None
) -> UUID | None:
    """The robot a part is on; None for a part on none, and for a lookup that fails."""
    if robot_of_part is None:
        return None
    try:
        return await robot_of_part(session.project_id, part_id)
    except Exception as exc:
        logger.warning(
            "robot lookup failed: project=%s session=%s part=%s error=%s",
            session.project_id,
            session.id,
            part_id,
            type(exc).__name__,
        )
        return None


def note_part(
    session: PartSession,
    part_id: UUID,
    packet: TelemetryPacket,
    *,
    kept: int,
    channels_kept: int,
) -> None:
    """Remember a resolved part's channels and the event time each began, bounded: at most
    `kept` parts of `channels_kept` channels (P2-T3). A packet of a part at rest makes it live
    again (`rest_part`)."""
    session.rested.discard(part_id)
    channels = session.parts.get(part_id)
    if channels is None:
        if len(session.parts) >= kept:
            return
        channels = session.parts[part_id] = {}
    for name in packet.values:
        if name not in channels and len(channels) < channels_kept:
            channels[name] = packet.timestamp


def rest_part(session: PartSession, part_id: UUID) -> bool:
    """SOLUSDEV-330 P5 (B4): a resolved part whose stream the person ended on purpose is at
    rest: it stays among the session's parts (its record, its subject) and leaves the live
    parts the window evaluator judges (`LiveParts`) until a packet of it is noted again. A part
    never noted does not rest (the set stays within the parts kept); True when it rests."""
    if part_id not in session.parts:
        return False
    session.rested.add(part_id)
    return True


class LiveParts(Mapping[UUID, Mapping[str, datetime]]):
    """The parts a session's window evaluator judges (`SessionView.parts`), LIVE: the session's
    noted parts, those at rest left out. A read-only view; it copies nothing."""

    def __init__(
        self, parts: Mapping[UUID, Mapping[str, datetime]], rested: AbstractSet[UUID]
    ) -> None:
        self._parts, self._rested = parts, rested

    def __getitem__(self, part_id: UUID) -> Mapping[str, datetime]:
        if part_id in self._rested:
            raise KeyError(part_id)
        return self._parts[part_id]

    def __iter__(self) -> Iterator[UUID]:
        return (part_id for part_id in self._parts if part_id not in self._rested)

    def __len__(self) -> int:
        return sum(1 for _ in self)
