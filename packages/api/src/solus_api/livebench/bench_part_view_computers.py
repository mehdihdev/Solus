"""SOLUSDEV-330 P10 (on-screen record, defect 1): which robots of a part views read hold a robot
computer that the viewer may open on Live Bench now, so their rows read connected
(bench-sessions.md section 13, the status rule) and the add menu offers them as any robot.

A robot computer is ready for the viewer when the robot holds a live SSH onboard brain the viewer
may see (decision 17: `visible_to`), the viewer is the member who connected it (`ssh.by`, the
start's `ssh_hosts.target` gate), and the viewer approved Live Bench's streamer for that brain (an
approved `bench.install_streamer` card of theirs whose stored `shown.brain_id` names it, the
start's `streamer_choice` gate). The card's digest must equal the streamer this process last built
(`note_streamer_build`, which the start's gate calls; nothing is built here): a card for an older
build, which the start answers with `streamer_missing`, reads not connected. Before any start has
built it in this process, the brain alone decides. Two bounded statements for every row of a
read; nothing reaches the robot.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import TYPE_CHECKING, Final
from uuid import UUID

from sqlalchemy import select

from solus_api.graph.read_scope import visible_to
from solus_api.hardware.topology import MARKER, MEMBERSHIP
from solus_api.livebench.robot_link.link_types import INSTALL_STREAMER
from solus_api.models import ConfirmationStatus, GraphEdge, GraphEntity, ToolConfirmation

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

#: Robot computers read for one part views read (a robot holds one or two).
_BPVC_BRAINS: Final = 1024


class _BpvcBuilt:
    """The streamer digest this process last built (a start's gate notes it): no build here."""

    sha256: str | None = None


def note_streamer_build(sha256: str) -> None:
    """The start's gate built the streamer: part views compare install cards with this digest."""
    _BpvcBuilt.sha256 = sha256


async def _bpvc_brains(
    db: AsyncSession, project_id: UUID, viewer_id: UUID, robot_ids: Collection[UUID]
) -> list[tuple[UUID, UUID]]:
    """(robot, brain) for each live SSH onboard brain a listed robot holds that the viewer sees
    and connected."""
    rows = await db.execute(
        select(GraphEdge.src_id, GraphEntity.id)
        .join(GraphEntity, GraphEntity.id == GraphEdge.dst_id)
        .where(
            GraphEdge.project_id == project_id,
            GraphEdge.src_id.in_(robot_ids),
            GraphEdge.relation_type == MEMBERSHIP,
            GraphEdge.attrs["managed_by"].astext == MARKER,
            GraphEdge.origin == "manual",
            GraphEdge.source_id.is_(None),
            GraphEdge.deleted_at.is_(None),
            GraphEntity.project_id == project_id,
            GraphEntity.deleted_at.is_(None),
            GraphEntity.attrs["channel"].astext == "ssh",
            GraphEntity.attrs["brain_kind"].astext == "onboard",
            GraphEntity.attrs["ssh"]["by"].astext == str(viewer_id),
            visible_to(viewer_id),
        )
        .order_by(GraphEdge.src_id, GraphEntity.id)
        .limit(_BPVC_BRAINS)
    )
    return [(robot, brain) for robot, brain in rows.tuples()]


async def _bpvc_set_up(
    db: AsyncSession, project_id: UUID, viewer_id: UUID, brains: Collection[UUID]
) -> frozenset[str]:
    """The brains (as text) the viewer approved Live Bench's streamer for."""
    card = ToolConfirmation
    named = card.args["shown"]["brain_id"].as_string()
    stmt = select(named).where(
        card.project_id == project_id,
        card.user_id == viewer_id,
        card.tool == INSTALL_STREAMER,
        card.status == ConfirmationStatus.APPROVED,
        named.in_([str(brain) for brain in brains]),
    )
    if (built := _BpvcBuilt.sha256) is not None:  # L7: the build the start would answer for
        stmt = stmt.where(card.args["shown"]["sha256"].as_string() == built)
    found = await db.scalars(stmt.distinct())
    return frozenset(brain for brain in found if brain is not None)


async def ready_robot_computers(
    db: AsyncSession, project_id: UUID, viewer_id: UUID, robot_ids: Collection[UUID]
) -> frozenset[UUID]:
    """The listed robots whose robot computer the viewer may open on Live Bench now."""
    if not robot_ids:
        return frozenset()
    held = await _bpvc_brains(db, project_id, viewer_id, robot_ids)
    if not held:
        return frozenset()
    set_up = await _bpvc_set_up(db, project_id, viewer_id, {brain for _, brain in held})
    return frozenset(robot for robot, brain in held if str(brain) in set_up)
