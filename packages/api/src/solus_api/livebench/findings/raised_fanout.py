"""The window evaluator's `on_raised` is ONE callable (ids only). This fans it out (SOLUSDEV-326
P8-T5): the narrator (`first`) still hears every raise, then whoever listens for that project's
robot, e.g. a running routine that must stop on a warning-or-worse finding. A failure in any of
them is logged and swallowed: narration and observation never stop."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Collection
from typing import TYPE_CHECKING, Final
from uuid import UUID

from sqlalchemy import select

from solus_api.graph import kinds
from solus_api.graph.read_scope import system_view
from solus_api.models import GraphEntity

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from solus_api.livebench.sessions import SessionView

logger = logging.getLogger(__name__)

OnRaised = Callable[[UUID, list[UUID]], Awaitable[None]]
SEVERE: Final = ("warning", "critical")


class RaisedFanout:
    """Listeners keyed by (project, robot); `combined` builds a session's `on_raised`."""

    def __init__(self) -> None:
        self._listeners: dict[tuple[UUID, UUID], list[OnRaised]] = {}

    def listen(self, project_id: UUID, robot_id: UUID, callback: OnRaised) -> Callable[[], None]:
        """Hear that robot's raises; returns an idempotent unsubscribe."""
        self._listeners.setdefault((project_id, robot_id), []).append(callback)

        def unsubscribe() -> None:
            key = (project_id, robot_id)
            remaining = [cb for cb in self._listeners.get(key, ()) if cb is not callback]
            if remaining:
                self._listeners[key] = remaining
            else:
                self._listeners.pop(key, None)

        return unsubscribe

    def combined(self, first: OnRaised | None, view: SessionView) -> OnRaised:
        """`first` (the narrator; None for an ownerless session), then each listener for the
        session's project and the robot raised on."""

        async def on_raised(robot_id: UUID, finding_ids: list[UUID]) -> None:
            heard = [first] if first is not None else []
            # a copy: a listener may unsubscribe while it is notified
            heard += self._listeners.get((view.project_id, robot_id), [])
            for callback in heard:
                try:
                    await callback(robot_id, finding_ids)
                except Exception:
                    logger.exception(
                        "on_raised listener failed project=%s robot=%s", view.project_id, robot_id
                    )

        return on_raised


async def severe_ids(
    sessions: async_sessionmaker[AsyncSession], project_id: UUID, ids: Collection[UUID]
) -> set[UUID]:
    """Which of `ids` are this project's live findings of warning severity or worse."""
    if not ids:
        return set()
    stmt = select(GraphEntity.id).where(
        GraphEntity.project_id == project_id,
        GraphEntity.kind == kinds.FINDING,
        GraphEntity.deleted_at.is_(None),
        GraphEntity.id.in_(list(ids)),
        GraphEntity.attrs["severity"].astext.in_(SEVERE),
    )
    async with sessions() as db:
        with system_view():
            return set(await db.scalars(stmt))


RAISED = RaisedFanout()
