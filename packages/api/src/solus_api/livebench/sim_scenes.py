"""SOLUSDEV-330 P9-06 — what a scene node is (spec 1.6, `docs/api/simulation.md` section 8a).

A scene node is a graph entity of a kind in `contracts/action_gate.SCENE_NODE_KINDS`, live, of
THIS project, that the viewer may see: the entity passes the bound scope's entity predicate,
every entity its definition binds (`attrs.simulation_model`, parsed as `SimulationModel`) is live
and passes it too, and its `attrs.robot_id`, when set, names a live robot root the scope shows.
One missing piece is "not found", the same None for every reason. A world FILE is not a scene
node. Both readers use the scope the caller bound; neither raises on a malformed node: it is left
out and logged with ids only. A name is data, answered as stored; whoever writes it into a
sentence quotes it (`routers/sol_bench_scene.py`). This module names no simulator.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from pydantic import ValidationError
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.tools.isaac_models import SimulationModel
from solus_api.contracts.action_gate import SCENE_NODE_KINDS
from solus_api.graph.read_scope import current_scope
from solus_api.hardware.store import ROBOT_KIND
from solus_api.models import Domain, GraphEntity
from solus_api.services.solus_graph import ORIGIN

logger = logging.getLogger("solus.livebench.sim_scenes")

#: One panel; the rest are counted.
MAX_SCENE_ROWS: Final = 200
#: The same bound as `SimulationModelCreate.name`; the scene turn cuts a quoted name to it.
SCENE_NAME_MAX_CHARS: Final = 120


@dataclass(frozen=True)
class SceneNode:
    id: uuid.UUID
    name: str
    robot_id: uuid.UUID | None
    robot_name: str | None
    parts: int
    joints: int
    compiled: bool


@dataclass(frozen=True)
class _SsCandidate:
    """A stored node whose definition parsed; it is a scene node once its bindings are seen."""

    id: uuid.UUID
    name: str
    model: SimulationModel
    robot_id: uuid.UUID | None
    compiled: bool

    def bound_ids(self) -> set[uuid.UUID]:
        return {uuid.UUID(identity) for identity in self.model.entity_ids()}


def _ss_robot_id(value: object) -> uuid.UUID | None:
    """None when unset; ValueError when set to anything but UUID text."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("robot_id is not text")
    return uuid.UUID(value)


def _ss_compiled(attrs: Mapping[str, Any]) -> bool:
    artifacts = attrs.get("artifacts")
    return isinstance(artifacts, dict) and artifacts.get("mjcf") is not None


def _ss_candidate(row_id: uuid.UUID, name: str, attrs: object) -> _SsCandidate | None:
    if not isinstance(attrs, dict):
        return None
    try:
        model = SimulationModel.model_validate(attrs.get("simulation_model"))
        robot_id = _ss_robot_id(attrs.get("robot_id"))
    except (ValidationError, AttributeError, ValueError):
        return None
    return _SsCandidate(row_id, name, model, robot_id, _ss_compiled(attrs))


def _ss_stored(project_id: uuid.UUID) -> Select[tuple[uuid.UUID, str, Any]]:
    return select(GraphEntity.id, GraphEntity.name, GraphEntity.attrs).where(
        GraphEntity.project_id == project_id,
        GraphEntity.kind.in_(SCENE_NODE_KINDS),
        GraphEntity.deleted_at.is_(None),
        current_scope(project_id).entity_predicate(),
    )


async def _ss_visible(
    session: AsyncSession, project_id: uuid.UUID, ids: set[uuid.UUID]
) -> set[uuid.UUID]:
    """The bound entities that are live and seen (`SimulationModelService._components`'s rule)."""
    if not ids:
        return set()
    rows = await session.scalars(
        select(GraphEntity.id).where(
            GraphEntity.project_id == project_id,
            GraphEntity.id.in_(ids),
            GraphEntity.deleted_at.is_(None),
            GraphEntity.domain != Domain.WORKSPACE,
            current_scope(project_id).entity_predicate(),
        )
    )
    return set(rows)


async def _ss_robots(
    session: AsyncSession, project_id: uuid.UUID, ids: set[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """The robots the scope shows (`hardware/store.robot_root`'s rule), by id, with their names."""
    if not ids:
        return {}
    rows = await session.execute(
        select(GraphEntity.id, GraphEntity.name).where(
            GraphEntity.project_id == project_id,
            GraphEntity.id.in_(ids),
            GraphEntity.deleted_at.is_(None),
            GraphEntity.kind == ROBOT_KIND,
            GraphEntity.origin == ORIGIN,
            GraphEntity.source_id.is_(None),
            current_scope(project_id).entity_predicate(),
        )
    )
    return dict(rows.tuples().all())


def _ss_parse(
    project_id: uuid.UUID, rows: Iterable[tuple[uuid.UUID, str, Any]]
) -> list[_SsCandidate]:
    parsed: list[_SsCandidate] = []
    malformed: list[str] = []
    for row_id, name, attrs in rows:
        candidate = _ss_candidate(row_id, name, attrs)
        if candidate is None:
            malformed.append(str(row_id))
        else:
            parsed.append(candidate)
    if malformed:
        logger.warning(
            "scene nodes left out: malformed simulation_model project=%s count=%d ids=%s",
            project_id,
            len(malformed),
            ",".join(malformed),
        )
    return parsed


async def _ss_nodes(
    session: AsyncSession, project_id: uuid.UUID, rows: Iterable[tuple[uuid.UUID, str, Any]]
) -> list[SceneNode]:
    candidates = _ss_parse(project_id, rows)
    bound = set().union(*(candidate.bound_ids() for candidate in candidates))
    visible = await _ss_visible(session, project_id, bound)
    robots = await _ss_robots(
        session, project_id, {c.robot_id for c in candidates if c.robot_id is not None}
    )
    return [
        SceneNode(
            id=c.id,
            name=c.name,
            robot_id=c.robot_id,
            robot_name=robots.get(c.robot_id) if c.robot_id is not None else None,
            parts=len(c.model.links),
            joints=len(c.model.joints),
            compiled=c.compiled,
        )
        for c in candidates
        if c.bound_ids() <= visible and (c.robot_id is None or c.robot_id in robots)
    ]


async def scene_node(
    session: AsyncSession, project_id: uuid.UUID, scene_id: uuid.UUID
) -> SceneNode | None:
    """The scene node `scene_id` in the bound scope, or None for every reason it is not one."""
    rows = await session.execute(_ss_stored(project_id).where(GraphEntity.id == scene_id))
    nodes = await _ss_nodes(session, project_id, rows.tuples().all())
    return nodes[0] if nodes else None


async def scene_nodes(session: AsyncSession, project_id: uuid.UUID) -> tuple[list[SceneNode], int]:
    """The project's scene nodes in the bound scope, by name then id, at most `MAX_SCENE_ROWS`,
    and how many more there are."""
    rows = await session.execute(_ss_stored(project_id).order_by(GraphEntity.name, GraphEntity.id))
    nodes = await _ss_nodes(session, project_id, rows.tuples().all())
    return nodes[:MAX_SCENE_ROWS], max(0, len(nodes) - MAX_SCENE_ROWS)
