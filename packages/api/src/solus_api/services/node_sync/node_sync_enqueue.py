"""The node sync link SOL's `workspace.sync_node` reaches the Sync service through (SOLUSDEV-330
P8-31, spec 1.23; docs/api/bench-tools.md §13). `deps.py` builds one per request for the member
asking, as `routers/sol.create_scene_enqueue`. It enqueues as `POST /entities/{id}/sync` does:
the route's checks in its order, then the one enqueue (`routers/sources.enqueue_sync`, which
checks the spender again), so the job is the member's, with the manual trigger. A service refusal
comes back as a `NodeSyncRefused`, never raised. The caller binds the member's read scope.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from fastapi import BackgroundTasks, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.deps import ProjectContext, require_role
from solus_api.models import Role
from solus_api.routers import sources
from solus_api.services.node_sync import node_sync_service as nss

if TYPE_CHECKING:
    from solus_api.core.config import Settings

#: A revision view is never synced: the routes answer 403 `forbidden`, SOL's card its own code.
REVISION_VIEW_WORDS: Final = "A revision view is not synced; sync the source it was taken from."


async def checked_node(
    session: AsyncSession, ctx: ProjectContext, entity_id: uuid.UUID, *, registry: Any,
    settings: Settings, redis: object | None, revision_code: str = "forbidden",
) -> nss.NodeSyncSubject:  # fmt: skip
    """The checks every way to spend a node's sync runs, in one order (8.8, ADR-044 item 6): a
    member, the node's subject, never a revision view (403 `revision_code`), a syncable source,
    who may spend (a refusal emits `connector_budget.refused`), then the meter's band."""
    require_role(ctx, Role.MEMBER)
    subject = await nss.node_sync_subject(session, ctx, entity_id, registry=registry)
    if subject.revision:
        raise APIError(403, revision_code, REVISION_VIEW_WORDS)
    sources._require_syncable(subject.source, registry)
    await nss.refuse_unless_spender(session, ctx, subject.source, registry=registry)
    await nss.refuse_if_exhausted(session, ctx, subject, settings=settings, redis=redis)
    return subject


@dataclass(frozen=True, slots=True)
class NodeSyncRefused:
    """A refusal as the service answered it: its status, code and fixed sentence."""

    status: int
    code: str
    message: str


async def _nse_typed[T](work: Awaitable[T]) -> T | NodeSyncRefused:
    """`work`'s answer, or the service's refusal as a value."""
    try:
        return await work
    except APIError as exc:
        return NodeSyncRefused(exc.status_code, exc.code, exc.message)


@dataclass(frozen=True, slots=True)
class NodeSyncLink:
    """One member's way to a node's Sync section and its one enqueue."""

    request: Request
    background_tasks: BackgroundTasks
    settings: Settings
    ctx: ProjectContext
    registry: Any
    redis: object | None

    async def _checked(self, session: AsyncSession, entity_id: uuid.UUID) -> nss.NodeSyncSubject:
        """The routes' checks (`checked_node`), the card's revision refusal with its own code."""
        return await checked_node(session, self.ctx, entity_id, registry=self.registry,
                                  settings=self.settings, redis=self.redis,
                                  revision_code="revision_view")  # fmt: skip

    async def check(self, session: AsyncSession, entity_id: uuid.UUID) -> NodeSyncRefused | None:
        """None when the member may sync the node now, else why not."""
        checked = await _nse_typed(self._checked(session, entity_id))
        return checked if isinstance(checked, NodeSyncRefused) else None

    async def enqueue(
        self, session: AsyncSession, entity_id: uuid.UUID
    ) -> uuid.UUID | NodeSyncRefused:
        """The job queued for the node's unit (its whole source when it has none), as the member."""
        return await _nse_typed(self._enqueue(session, entity_id))

    async def _enqueue(self, session: AsyncSession, entity_id: uuid.UUID) -> uuid.UUID:
        subject = await self._checked(session, entity_id)
        nss.record_node_sync(session, self.ctx, subject, subject.unit_key, "unit")
        return await sources.enqueue_sync(
            session, self.ctx, subject.source, self.request, self.background_tasks,
            self.settings.model_copy(update={"sync_inline": False}), Response(),
            unit_key=subject.unit_key or None,
        )  # fmt: skip


def create_node_sync(
    request: Request, background_tasks: BackgroundTasks, settings: Settings, ctx: ProjectContext
) -> NodeSyncLink:
    """The link for SOL's turn, as the member the request is for (`deps.get_sol_registry`)."""
    state = request.app.state
    registry, redis = state.connector_registry, getattr(state, "redis", None)
    return NodeSyncLink(request, background_tasks, settings, ctx, registry, redis)
