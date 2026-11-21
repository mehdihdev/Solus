"""A robot computer stays connected only while a robot holds it (SOLUSDEV-326 P6 phase review).

A robot holds a computer through the live membership edge its config derives to the computer's
brain node. When the last holder goes (its robot is deleted, or a config write drops the ssh
identity) the node keeps nothing of the connection: every per-member fact leaves it, and what
the surveys recorded under it is retired. `release_unheld` is the one function both callers use.

The generic config writer never ADDS a computer either (`refuse_added`): a computer is connected
by the Trust and pin card alone. Nothing here touches a connection or the network.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from typing import Any, Final, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.graph.edges import retire_edge
from solus_api.graph.read_scope import current_scope
from solus_api.hardware.config import EntityHardwareConfig, TransportKind
from solus_api.hardware.topology import MEMBERSHIP, endpoint_id
from solus_api.models import GraphEdge, GraphEntity, Project, SolusEntry, User, utcnow
from solus_api.services.events import emit_event

RELEASED_EVENT: Final = "hardware.host_released"
REFUSAL: Final = (
    "A robot computer is connected with SOL's Trust and pin card, not by editing the configuration."
)
Reason = Literal["robot_deleted", "identity_removed"]


def _per_member() -> set[str]:
    from solus_api.hardware.ssh_hosts import _PER_MEMBER  # lazy: that module imports the writer

    return set(_PER_MEMBER)


# --- who holds a computer ---


async def is_held(session: AsyncSession, project_id: uuid.UUID, brain_id: uuid.UUID) -> bool:
    """A live robot of this project holds the brain (whoever may see that robot)."""
    found = await session.scalar(
        select(GraphEdge.id)
        .join(GraphEntity, GraphEntity.id == GraphEdge.src_id)
        .where(
            GraphEdge.project_id == project_id,
            GraphEntity.project_id == project_id,
            GraphEdge.dst_id == brain_id,
            GraphEdge.relation_type == MEMBERSHIP,
            GraphEdge.origin == "manual",
            GraphEdge.source_id.is_(None),
            GraphEdge.deleted_at.is_(None),
            GraphEntity.deleted_at.is_(None),
        )
        .limit(1)
    )
    return found is not None


async def ssh_brains_of(
    session: AsyncSession, project_id: uuid.UUID, robot_id: uuid.UUID
) -> list[uuid.UUID]:
    """The robot computers this robot holds now."""
    rows = await session.scalars(
        select(GraphEdge.dst_id)
        .join(GraphEntity, GraphEntity.id == GraphEdge.dst_id)
        .where(
            GraphEdge.project_id == project_id,
            GraphEdge.src_id == robot_id,
            GraphEdge.relation_type == MEMBERSHIP,
            GraphEdge.origin == "manual",
            GraphEdge.source_id.is_(None),
            GraphEdge.deleted_at.is_(None),
            GraphEntity.attrs["channel"].astext == TransportKind.SSH.value,
        )
    )
    return list(rows)


# --- release ---


async def release_unheld(
    session: AsyncSession,
    project_id: uuid.UUID,
    brain_ids: Iterable[uuid.UUID],
    *,
    reason: Reason,
    actor_id: uuid.UUID | None = None,
) -> list[uuid.UUID]:
    """Release each brain no live robot holds, in the caller's transaction (which flushed the
    change that freed it): the per-member facts leave the node, its survey rows and their edges
    are retired, and `hardware.host_released` {brain_id, reason} is emitted (as `actor_id`, else
    as the member who had connected it). A brain still held, or already bare, is untouched.
    Returns the brains released."""
    from solus_api.hardware.ssh_host_survey import MANAGED_BY

    released: list[uuid.UUID] = []
    for brain_id in dict.fromkeys(brain_ids):
        brain = await session.get(GraphEntity, brain_id, populate_existing=True)
        if (
            brain is None
            or brain.project_id != project_id
            or brain.attrs.get("channel") != TransportKind.SSH.value
            or await is_held(session, project_id, brain_id)
        ):
            continue
        stale = set(brain.attrs) & _per_member()
        connected_by = (brain.attrs.get("ssh") or {}).get("by")
        if stale:
            brain.attrs = {k: v for k, v in brain.attrs.items() if k not in stale}
        retired = await _retire_survey(session, project_id, brain_id, MANAGED_BY)
        if not stale and not retired:
            continue
        released.append(brain_id)
        await _emit(session, project_id, actor_id or _member_id(connected_by), brain_id, reason)
    await session.flush()
    return released


async def _retire_survey(
    session: AsyncSession, project_id: uuid.UUID, brain_id: uuid.UUID, marker: str
) -> int:
    """Soft-delete what this brain's surveys recorded: its entities, and its edges through the
    edge helper. How many rows were live."""
    rows = list(
        await session.scalars(
            select(GraphEntity).where(
                GraphEntity.project_id == project_id,
                GraphEntity.attrs["managed_by"].astext == marker,
                GraphEntity.attrs["brain_id"].astext == str(brain_id),
                GraphEntity.deleted_at.is_(None),
            )
        )
    )
    edges = list(
        await session.scalars(
            select(GraphEdge).where(
                GraphEdge.project_id == project_id,
                GraphEdge.attrs["managed_by"].astext == marker,
                GraphEdge.attrs["brain_id"].astext == str(brain_id),
                GraphEdge.deleted_at.is_(None),
            )
        )
    )
    now = utcnow()
    for row in rows:
        row.deleted_at = now
    for edge in edges:
        retire_edge(edge)
    return len(rows) + len(edges)


def _member_id(value: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


async def _emit(
    session: AsyncSession,
    project_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    brain_id: uuid.UUID,
    reason: Reason,
) -> None:
    user = await session.get(User, actor_id) if actor_id is not None else None
    project = await session.get(Project, project_id)
    if user is not None and project is not None:
        emit_event(
            session,
            user=user,
            event_type=RELEASED_EVENT,
            team_id=project.team_id,
            project_id=project_id,
            payload={"brain_id": str(brain_id), "reason": reason},
        )


# --- the config writer's side ---


def stored_ssh(entry: SolusEntry | None) -> set[str]:
    """The ssh fingerprints on a stored config's identity items (a legacy v1 payload has none)."""
    payload = entry.payload if entry is not None else None
    items = payload.get("identity") if isinstance(payload, dict) else None
    found: set[str] = set()
    for item in items if isinstance(items, list) else []:
        binding = item.get("binding") if isinstance(item, dict) else None
        if isinstance(binding, dict) and binding.get("kind") == TransportKind.SSH.value:
            found.add(str(binding.get("binding")))
    return found


def _given_ssh(config: EntityHardwareConfig) -> set[str]:
    return {
        item.binding.binding
        for item in config.identity
        if item.binding is not None and item.binding.kind is TransportKind.SSH
    }


def refuse_added(before: set[str], config: EntityHardwareConfig) -> None:
    """422 when `config` names an ssh identity the stored config (`before`) does not: keeping one
    or removing one is allowed. It runs before any check that could reveal whether another robot
    holds a key."""
    if _given_ssh(config) - before:
        raise APIError(422, "validation_error", REFUSAL)


async def release_dropped(
    session: AsyncSession,
    project_id: uuid.UUID,
    before: set[str],
    config: EntityHardwareConfig,
    actor_id: uuid.UUID | None,
) -> None:
    """Release the computers `config` no longer names (`before`: the ones it held)."""
    gone = before - _given_ssh(config)
    if gone:
        await release_unheld(
            session,
            project_id,
            [endpoint_id(project_id, f"ssh:{fp}") for fp in sorted(gone)],
            reason="identity_removed",
            actor_id=actor_id,
        )


async def inherited_attrs(
    session: AsyncSession, project_id: uuid.UUID, node: GraphEntity
) -> Mapping[str, Any]:
    """The attrs a derived brain node keeps when a config write adopts it: an ssh node no live
    robot holds whose facts are not the writing member's starts over."""
    ssh = node.attrs.get("ssh")
    if not isinstance(ssh, dict):
        return node.attrs
    viewer = current_scope(project_id).viewer_id
    if ssh.get("by") == (str(viewer) if viewer else None) or await is_held(
        session, project_id, node.id
    ):
        return node.attrs
    stale = _per_member()
    return {k: v for k, v in node.attrs.items() if k not in stale}
