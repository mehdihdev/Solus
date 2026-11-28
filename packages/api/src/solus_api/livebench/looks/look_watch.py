"""SOLUSDEV-330 P7-09: a watch, `bench.watch`'s bounded burst of looks at one live camera (P7
spec 1.8 "The watch").

Twice a second it asks the owner's app for the next small still (fitted again here); every 5 s it
hands what came to its host, the scheduler, for one look. It ends on its own: on time or after
`WATCH_LOOKS_MAX` looks, at the session's cap, when the camera's port goes or the session ends, on
a 402, or when the breaker opens (three timed-out or failed looks in a row). It never extends
itself and never raises; logs name ids and class names only."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, Final, Protocol
from uuid import UUID

from solus_api.agent.vision.look_stills import fit_still
from solus_api.livebench.looks import look_types as lt
from solus_api.livebench.looks.look_guards import LookGuards
from solus_api.livebench.looks.still_broker import StillBroker
from solus_api.models import SolMode

logger = logging.getLogger(__name__)

_LW_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_LW_FIT: Final = partial(
    fit_still, max_width=lt.WATCH_STILL_MAX_WIDTH, max_height=lt.WATCH_STILL_MAX_HEIGHT,
    max_bytes=lt.WATCH_STILL_MAX_BYTES,
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class WatchStarted:
    watch_id: UUID
    ends_at: datetime
    looks_max: int


@dataclass(frozen=True, slots=True)
class WatchState:
    watch_id: UUID
    running: bool
    ended: lt.WatchEnd | None
    looks: int
    sees: tuple[str, ...]
    finding_ids: tuple[UUID, ...]


@dataclass(slots=True)
class LiveWatch:
    """One watch, kept after it ends so its asker can read how it went."""

    watch_id: UUID
    project_id: UUID
    session_id: UUID
    asker: UUID
    team_id: UUID
    camera: UUID
    ends_at: datetime
    seconds: int
    mode: SolMode
    task: asyncio.Task[None] | None = None
    ended: lt.WatchEnd | None = None
    looks: int = 0
    sees: tuple[str, ...] = ()
    finding_ids: tuple[UUID, ...] = ()
    stills: deque[lt.LookStill] = field(
        default_factory=lambda: deque(maxlen=lt.WATCH_STILLS_PER_LOOK)
    )

    @property
    def running(self) -> bool:
        return self.ended is None

    def state(self) -> WatchState:
        return WatchState(
            self.watch_id, self.running, self.ended, self.looks, self.sees, self.finding_ids
        )


#: a look the host made (its result and the finding it raised or bumped), or its refusal
WatchLooked = tuple[lt.LookResult, UUID | None] | lt.LookOutcome


class WatchHost(Protocol):
    """What a watch asks of the scheduler that runs it."""

    def watch_alive(self, watch: LiveWatch) -> bool:
        """The watch's session is still the asker's live camera session."""
        ...

    async def watch_look(self, watch: LiveWatch, stills: tuple[lt.LookStill, ...]) -> WatchLooked:
        """One look at `stills`, admitted (not scheduled), counted `watch`; never raises."""
        ...

    async def watch_told(self, watch: LiveWatch, kind: str, payload: dict[str, Any]) -> None:
        """One data event as the asker; never raises."""
        ...


@dataclass(frozen=True, slots=True)
class _LwKit:
    broker: StillBroker
    guards: LookGuards
    now: Callable[[], datetime]  # the wall clock: a still's `at_us` only
    sleep: Callable[[float], Awaitable[None]]
    mono: Callable[[], float]  # the deadlines (the watch's end and next look), from `began`
    began: float


async def run_watch(
    host: WatchHost,
    watch: LiveWatch,
    *,
    broker: StillBroker,
    guards: LookGuards,
    now: Callable[[], datetime],
    sleep: Callable[[float], Awaitable[None]],
    mono: Callable[[], float] = time.monotonic,
) -> None:
    """The watch's task, from its `bench.watch_started` to its `bench.watch_ended`. It runs
    its seconds on `mono`: a step of the wall clock neither stretches nor cuts it."""
    kit = _LwKit(broker, guards, now, sleep, mono, mono())
    started = {"session_id": str(watch.session_id), "watch_id": str(watch.watch_id)}
    await host.watch_told(watch, "bench.watch_started", started | {"seconds": watch.seconds})
    reason: lt.WatchEnd = "breaker"  # a watch that fails inside ends as a failing one
    try:
        reason = await _lw_watching(host, watch, kit)
    except Exception as error:
        logger.warning("watch %s failed: error=%s", watch.watch_id, type(error).__name__)
    finally:
        watch.stills.clear()  # a cancelled watch keeps none either
    await end_watch(host, watch, reason)


async def end_watch(host: WatchHost, watch: LiveWatch, reason: lt.WatchEnd) -> None:
    """Ends the watch once, with its reason (the first wins); no still it gathered outlives it."""
    watch.stills.clear()
    if watch.ended is not None:
        return
    watch.ended = reason
    payload = {"session_id": str(watch.session_id), "watch_id": str(watch.watch_id)}
    await host.watch_told(
        watch, "bench.watch_ended", payload | {"looks": watch.looks, "reason": reason}
    )


def _lw_stop(host: WatchHost, watch: LiveWatch, kit: _LwKit) -> lt.WatchEnd | None:
    if not host.watch_alive(watch):
        return "session_ended"
    if not kit.broker.has_port(watch.project_id, watch.session_id, watch.camera):
        return "camera_stopped"
    if kit.guards.used(watch.session_id) >= lt.LOOK_SESSION_CAP:
        return "cap"
    return None


async def _lw_watching(host: WatchHost, watch: LiveWatch, kit: _LwKit) -> lt.WatchEnd:
    next_look, ends = kit.began + lt.LOOK_SPACING_S, kit.began + watch.seconds  # from its start
    while True:
        stop = _lw_stop(host, watch, kit)
        if stop is not None:
            return stop
        await _lw_still(watch, kit)
        if kit.mono() >= next_look:
            stop = await _lw_look(host, watch, kit)
            if stop is not None:
                return stop
            next_look += lt.LOOK_SPACING_S
        if kit.mono() >= ends or watch.looks >= lt.WATCH_LOOKS_MAX:
            return "time"
        await kit.sleep(1 / lt.WATCH_STILL_HZ)


async def _lw_still(watch: LiveWatch, kit: _LwKit) -> None:
    """The next still the app taps (`mode="next"`), small, fitted again on the server."""
    raw = await kit.broker.ask(
        billed_user=watch.asker,
        project_id=watch.project_id,
        session_id=watch.session_id,
        part_id=watch.camera,
        mode="next",
        at_us=(kit.now() - _LW_EPOCH) // timedelta(microseconds=1),
        count=1,
        max_width=lt.WATCH_STILL_MAX_WIDTH,
        max_height=lt.WATCH_STILL_MAX_HEIGHT,
    )
    for still in raw:
        fitted = await asyncio.to_thread(_LW_FIT, still.jpeg, at_us=still.at_us)
        if fitted is not None:
            watch.stills.append(fitted)


async def _lw_look(host: WatchHost, watch: LiveWatch, kit: _LwKit) -> lt.WatchEnd | None:
    """One look at the stills kept since the last; the watch's end when it must stop."""
    if not watch.stills:
        return None
    stills = tuple(watch.stills)
    watch.stills.clear()
    looked = await host.watch_look(watch, stills)
    if looked == "in_flight":  # a person's own look runs: the next turn of the loop
        return None
    if isinstance(looked, str):  # the session went away meanwhile; the cap or an hourly ceiling
        return "session_ended" if looked == "not_live" else "cap"
    result, finding = looked
    watch.looks += 1
    if result.sees:
        watch.sees = (*watch.sees, result.sees)[-lt.WATCH_SEES_KEPT :]
    if finding is not None and finding not in watch.finding_ids:
        watch.finding_ids = (*watch.finding_ids, finding)
    if result.outcome == "budget":
        return "budget"
    failing = kit.guards.failing(watch.session_id) >= lt.LOOK_BREAKER_FAILURES
    return "breaker" if result.outcome == "breaker" or failing else None
