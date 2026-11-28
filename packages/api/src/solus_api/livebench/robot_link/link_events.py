"""What a robot link hands out: its data events, its log lines, its stream units' takers
(SOLUSDEV-330 P10 spec 1.15, 1.8 and 1.13 R5).

`bench.robot_link_opened` at the link's first verified data, `bench.robot_link_carrier` at each
carrier switch, `bench.robot_link_ended` once on every end path (none after it). Each is written
for the session's owner through `emit_event`, in a database session of its own, off the link: a
write that fails or outlasts `LINK_EVENT_S` is logged and the link goes on. One summary line a link
every `LINK_SUMMARY_S` while it is up. Ids, counts and closed-set words only: never a robot's
host, address, login, topic or any text it sent. A stream's takers (`LinkTakers`) are bounded per
stream, per person, and so that the session's owner is never locked out of their own stream.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal, Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.models import User
from solus_api.services.events import emit_event

logger = logging.getLogger(__name__)

LINK_SUMMARY_S: Final = 10.0  # one summary line a link this often while it is up
LINK_EVENT_S: Final = 5.0  # one event's write, its database session's opening included
LINK_SUBSCRIBERS_MAX: Final = 8  # sockets on one stream's units (the server's own: as many more)
LINK_PERSON_SUBSCRIBERS: Final = 2  # one person's sockets on one stream
LINK_OTHERS_SUBSCRIBERS: Final = 6  # everyone's but the session owner's: the owner keeps room
LinkTaker = Callable[[Any], object]  # a `link_connection.LinkStreamUnit`'s taker
LinkEventWord = Literal[
    "bench.robot_link_opened", "bench.robot_link_carrier", "bench.robot_link_ended"
]


@dataclass(frozen=True, slots=True)
class LinkTally:
    """A link's counts: `dropped` is every unit or datagram lost after it verified (the
    receiver's, the connection's, failed video checks, the full queue's, full CAN feeds')."""

    packets: int
    rejected: int
    late: int
    dropped: int
    queue_dropped: int


@dataclass(frozen=True, slots=True)
class LinkEventScope:
    """Whose events: the session's owner, team and project; `bind` opens each write's session."""

    bind: Any
    user_id: UUID
    team_id: UUID
    project_id: UUID
    session_id: UUID


class LinkEvents(Protocol):
    def emit(self, event: LinkEventWord, payload: dict[str, Any]) -> None: ...

    async def drain(self) -> None: ...


class LinkEventSink:
    """`LinkEvents` into `data_events`: each write a task of its own, never raised."""

    def __init__(self, scope: LinkEventScope) -> None:
        self._scope = scope
        self._tasks: set[asyncio.Task[None]] = set()

    def emit(self, event: LinkEventWord, payload: dict[str, Any]) -> None:
        task = asyncio.get_running_loop().create_task(self._write(event, payload))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        """Every write begun, done (each is bounded by `LINK_EVENT_S`)."""
        if self._tasks:
            await asyncio.wait(set(self._tasks))

    async def _write(self, event: LinkEventWord, payload: dict[str, Any]) -> None:
        scope = self._scope
        try:
            async with asyncio.timeout(LINK_EVENT_S), AsyncSession(scope.bind) as db:
                user = await db.get(User, scope.user_id)
                if user is None:
                    return
                body = {"session_id": str(scope.session_id), **payload}
                emit_event(db, user=user, event_type=event, team_id=scope.team_id,
                           project_id=scope.project_id, payload=body)  # fmt: skip
                await db.commit()
        except Exception as exc:  # the link goes on: its event is lost, said by its type
            logger.warning("robot link event failed: event=%s session=%s error=%s", event,
                           scope.session_id, type(exc).__name__)  # fmt: skip


@dataclass(frozen=True, slots=True, eq=False)
class _LevTaker:
    take: LinkTaker
    person: UUID | None  # None: the server's own (a recording, the looks' stills)
    owner: bool


def _lev_full(held: Sequence[_LevTaker], new: _LevTaker) -> bool:
    if new.person is None:
        return sum(t.person is None for t in held) >= LINK_SUBSCRIBERS_MAX
    sockets = [t for t in held if t.person is not None]
    theirs, others = sum(t.person == new.person for t in sockets), sum(not t.owner for t in sockets)
    crowded = not new.owner and others >= LINK_OTHERS_SUBSCRIBERS
    return len(sockets) >= LINK_SUBSCRIBERS_MAX or theirs >= LINK_PERSON_SUBSCRIBERS or crowded


class LinkTakers:
    """Each stream's takers: `LINK_SUBSCRIBERS_MAX` sockets, `LINK_PERSON_SUBSCRIBERS` a person,
    `LINK_OTHERS_SUBSCRIBERS` for all but the session's owner (who is never locked out); the
    server's own takers hold `LINK_SUBSCRIBERS_MAX` of their own. Full: `ValueError`."""

    def __init__(self) -> None:
        self._held: dict[UUID, tuple[_LevTaker, ...]] = {}

    def of(self, stream_id: UUID) -> tuple[LinkTaker, ...]:
        return tuple(taker.take for taker in self._held.get(stream_id, ()))

    def add(
        self, stream_id: UUID, take: LinkTaker, person: UUID | None, owner: bool
    ) -> Callable[[], None]:
        held, new = self._held.get(stream_id, ()), _LevTaker(take, person, owner)
        if _lev_full(held, new):
            raise ValueError("too many takers")
        self._held = {**self._held, stream_id: (*held, new)}

        def remove() -> None:
            left = tuple(t for t in self._held.get(stream_id, ()) if t is not new)
            self._held = {**self._held, stream_id: left}

        return remove

    def clear(self) -> None:
        self._held = {}


class LinkReport:
    """One link's events and lines: opened once, a carrier event per switch, ended once."""

    def __init__(
        self, brain_id: UUID, events: LinkEvents | None, *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:  # fmt: skip
        self._brain, self._events, self._sleep = brain_id, events, sleep
        self._opened = self._ended = False

    def opened(self, carrier: str, cipher: str, channels: int) -> None:
        if not (self._opened or self._ended):
            self._opened = True
            self._emit("bench.robot_link_opened",
                       {"carrier": carrier, "cipher": cipher, "channels": channels})  # fmt: skip

    def switched(self, carrier: str, reason: str) -> None:
        if not self._ended:
            self._emit("bench.robot_link_carrier", {"carrier": carrier, "reason": reason})

    async def run(self, read: Callable[[], tuple[LinkTally, str]]) -> None:
        """The summary line every `LINK_SUMMARY_S` until cancelled; a read that fails is said
        by its type and the loop goes on."""
        while True:
            await self._sleep(LINK_SUMMARY_S)
            try:
                tally, carrier = read()
            except Exception as exc:
                logger.warning("robot link summary failed: brain=%s error=%s", self._brain,
                               type(exc).__name__)  # fmt: skip
                continue
            logger.info("robot link summary: brain=%s carrier=%s packets=%d rejected=%d "
                        "late=%d dropped=%d", self._brain, carrier, tally.packets,
                        tally.rejected, tally.late, tally.dropped)  # fmt: skip

    async def ended(self, reason: str, tally: LinkTally) -> None:
        """The end line and event, once; then every event write is awaited."""
        if self._ended:
            return
        self._ended = True
        logger.info("robot link ended: brain=%s reason=%s packets=%d rejected=%d late=%d "
                    "dropped=%d queue_dropped=%d", self._brain, reason, tally.packets,
                    tally.rejected, tally.late, tally.dropped, tally.queue_dropped)  # fmt: skip
        counts = {"packets": tally.packets, "rejected": tally.rejected, "late": tally.late,
                  "dropped": tally.dropped}  # fmt: skip
        self._emit("bench.robot_link_ended", {"reason": reason, **counts})
        if self._events is not None:
            await self._events.drain()

    def _emit(self, event: LinkEventWord, payload: dict[str, Any]) -> None:
        if self._events is None:
            return
        try:
            self._events.emit(event, {"brain_id": str(self._brain), **payload})
        except Exception as exc:  # never into the link: the event is lost, said by its type
            logger.warning("robot link event failed: event=%s brain=%s error=%s", event,
                           self._brain, type(exc).__name__)  # fmt: skip
