"""Mapping a converted recording's channels to parts that already exist (P6 spec 1.13).

Read only, under the caller's bound scope (`current_scope(project_id).entity_predicate()`, never
`include_hidden`): a device id resolves to ONE live, visible part whose `external_ref` equals it
or whose `attrs.sim_aliases` holds the `ros2` alias row `bench.map_channel` writes (R1); with a
run robot the part must be one of that robot's (R2). Two matches leave a channel raw, and one
part takes one channel a run. SOL's "looks like" candidates (R3), the survey hint (R4) and the
checks a mapping's target passes (R5) live here too. Nothing here writes a row.

Every device id, topic and type is untrusted (it came out of a file): it is a bound parameter of
a query, never logged; logs carry ids and counts only.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Mapping, Sequence
from typing import Final

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.graph.kinds import ROS_TOPIC
from solus_api.graph.read_scope import current_scope
from solus_api.graph.resolver import ALIASES, with_alias
from solus_api.hardware.config import EntityHardwareConfig
from solus_api.hardware.ssh_host_survey import MANAGED_BY
from solus_api.hardware.store import PART_KINDS, config_of, configuration_entries
from solus_api.livebench.recordings.import_types import RecordingChannel
from solus_api.livebench.sim_runs import robot_of_part
from solus_api.models import GraphEntity
from solus_api.services.solus_graph import ORIGIN

logger = logging.getLogger("solus.livebench.recordings.mapping")

#: The provider of the alias rows `bench.map_channel` writes (Q4(b)); P10 reads the same.
ROS2_ALIAS_TAG: Final = "ros2"
#: How many rows one device's query reads: two already make it ambiguous; more leave room for
#: the robot filter to drop another robot's parts and still see an ambiguity in its own.
_RM_MATCH_ROWS: Final = 16
#: The parts one candidates read considers (a project's parts, not a recording's channels).
_RM_CANDIDATE_PARTS: Final = 4096
_RM_NOT_FOUND: Final = "Part not found"


def _rm_normalised(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _rm_live_parts(project_id: uuid.UUID) -> tuple[ColumnElement[bool], ...]:
    """Live parts of the project the bound reader may see."""
    return (
        current_scope(project_id).entity_predicate(),
        GraphEntity.kind.in_(PART_KINDS),
        GraphEntity.deleted_at.is_(None),
    )


class _RmRobots:
    """`robot_of_part`, asked once per part within one call."""

    def __init__(self, session: AsyncSession, project_id: uuid.UUID) -> None:
        self._session, self._project_id = session, project_id
        self._known: dict[uuid.UUID, uuid.UUID | None] = {}

    async def of(self, part_id: uuid.UUID) -> uuid.UUID | None:
        if part_id not in self._known:
            robot = await robot_of_part(self._session, self._project_id, part_id)
            self._known = {**self._known, part_id: robot}
        return self._known[part_id]

    async def keep(
        self, part_ids: Sequence[uuid.UUID], robot_id: uuid.UUID | None
    ) -> list[uuid.UUID]:
        if robot_id is None:
            return list(part_ids)
        return [part for part in part_ids if await self.of(part) == robot_id]


# ── R1, R2 resolution ────────────────────────────────────────────────────────────────────────


async def _rm_matches(
    session: AsyncSession, project_id: uuid.UUID, device_id: str
) -> list[uuid.UUID]:
    """The visible live parts answering `device_id` by `external_ref` or the `ros2` alias."""
    alias = {"provider": ROS2_ALIAS_TAG, "device_id": device_id}
    stmt = with_alias(
        select(GraphEntity.id).where(*_rm_live_parts(project_id)), device_id, ALIASES, alias
    )
    return list(await session.scalars(stmt.limit(_RM_MATCH_ROWS)))


async def resolve_channels(
    session: AsyncSession,
    project_id: uuid.UUID,
    device_ids: Sequence[str],
    *,
    robot_id: uuid.UUID | None,
) -> dict[str, uuid.UUID]:
    """Device id → the one part it resolves to; a device left out stays raw. Ambiguity (two
    parts for one device) and a part already taken by an earlier device leave it raw."""
    robots = _RmRobots(session, project_id)
    resolved: dict[str, uuid.UUID] = {}
    for device_id in dict.fromkeys(device_ids):
        found = await robots.keep(await _rm_matches(session, project_id, device_id), robot_id)
        if len(found) > 1:
            logger.info("recording channel ambiguous project=%s matches=%d", project_id, len(found))
        elif found and found[0] in resolved.values():
            logger.info("recording channel's part already taken project=%s", project_id)
        elif found:
            resolved = {**resolved, device_id: found[0]}
    return resolved


# ── R3 candidates ────────────────────────────────────────────────────────────────────────────


async def _rm_prefixes(
    session: AsyncSession, project_id: uuid.UUID, parts: Sequence[GraphEntity]
) -> dict[uuid.UUID, frozenset[str]]:
    """Part id → the normalised `<joint>` prefixes of its declared telemetry channels."""
    try:
        entries = await configuration_entries(session, project_id, [part.id for part in parts])
    except APIError:
        logger.warning("hardware config unreadable project=%s: no prefix candidates", project_id)
        return {}
    prefixes: dict[uuid.UUID, frozenset[str]] = {}
    for entry in entries:
        config = config_of(entry)
        if isinstance(config, EntityHardwareConfig) and config.component is not None:
            names = (channel.name.split(".", 1)[0] for channel in config.component.telemetry)
            prefixes = {**prefixes, config.entity_id: frozenset(map(_rm_normalised, names))}
    return prefixes


def _rm_named(
    wanted: str, parts: Sequence[GraphEntity], prefixes: Mapping[uuid.UUID, frozenset[str]]
) -> list[uuid.UUID]:
    if not wanted:
        return []
    return [
        part.id
        for part in parts
        if _rm_normalised(part.name) == wanted or wanted in prefixes.get(part.id, frozenset())
    ]


async def _rm_candidate_parts(session: AsyncSession, project_id: uuid.UUID) -> list[GraphEntity]:
    stmt = select(GraphEntity).where(*_rm_live_parts(project_id)).limit(_RM_CANDIDATE_PARTS)
    return sorted(await session.scalars(stmt), key=lambda part: (part.name, part.id))


async def channel_candidates(
    session: AsyncSession,
    project_id: uuid.UUID,
    channels: Sequence[RecordingChannel],
    *,
    robot_id: uuid.UUID | None,
    limit: int = 3,
) -> dict[str, list[uuid.UUID]]:
    """Unmapped device id → up to `limit` visible parts (by name) whose normalised name, or a
    declared telemetry channel's prefix, is the device id's normalised last segment. With
    `robot_id` (the survey hint), that robot's parts only. A channel with none is left out."""
    unmapped = [channel.device_id for channel in channels if channel.part_id is None]
    if not unmapped or limit < 1:
        return {}
    parts = await _rm_candidate_parts(session, project_id)
    prefixes = await _rm_prefixes(session, project_id, parts)
    robots = _RmRobots(session, project_id)
    found: dict[str, list[uuid.UUID]] = {}
    for device_id in dict.fromkeys(unmapped):
        wanted = _rm_normalised(device_id.rsplit("/", 1)[-1])
        named = await robots.keep(_rm_named(wanted, parts, prefixes), robot_id)
        if named:
            found = {**found, device_id: named[:limit]}
    return found


# ── R4 the survey hint ───────────────────────────────────────────────────────────────────────


def _rm_robot_ref(text: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(text) if text else None
    except ValueError:
        return None


async def survey_robot_hint(
    session: AsyncSession, project_id: uuid.UUID, topics: Mapping[str, str]
) -> tuple[uuid.UUID | None, int]:
    """`(robot_id, overlap)`: the robot whose visible survey `ros_topic` rows name strictly more
    of the recording's topics (`topics` maps each to its type; a row's surveyed type, when set,
    must equal it) than any other robot's, at least one; else `(None, 0)`. A hint only."""
    if not topics:
        return None, 0
    stmt = select(
        GraphEntity.name,
        GraphEntity.attrs["type"].astext,
        GraphEntity.attrs["robot_id"].astext,
    ).where(
        current_scope(project_id).entity_predicate(),
        GraphEntity.kind == ROS_TOPIC,
        GraphEntity.deleted_at.is_(None),
        GraphEntity.attrs["managed_by"].astext == MANAGED_BY,
        GraphEntity.name.in_(list(topics)),
    )
    seen: dict[uuid.UUID, frozenset[str]] = {}
    for name, surveyed, robot_text in await session.execute(stmt):
        robot = _rm_robot_ref(robot_text)
        if robot is not None and surveyed in (None, topics.get(name)):
            seen = {**seen, robot: seen.get(robot, frozenset()) | {name}}
    ranked = sorted(((len(names), robot) for robot, names in seen.items()), reverse=True)
    if not ranked or (len(ranked) > 1 and ranked[0][0] == ranked[1][0]):
        return None, 0
    overlap, robot = ranked[0]
    return robot, overlap


# ── R5 a mapping's target ────────────────────────────────────────────────────────────────────


async def map_target(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    run_robot: uuid.UUID | None,
    part_id: uuid.UUID,
) -> GraphEntity:
    """The live visible manual part `part_id` (of `run_robot` when the run has one) a mapping may
    write its alias on; anything else is the one 404, whatever the reason."""
    part = await session.scalar(
        select(GraphEntity).where(GraphEntity.id == part_id, *_rm_live_parts(project_id))
    )
    if part is None or part.origin != ORIGIN or part.source_id is not None:
        raise APIError(404, "not_found", _RM_NOT_FOUND)
    if run_robot is not None and await robot_of_part(session, project_id, part_id) != run_robot:
        raise APIError(404, "not_found", _RM_NOT_FOUND)
    return part
