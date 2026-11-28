"""SOLUSDEV-330 P7-09: the scheduler's record of one live camera session, what it hands one look,
the pure helpers its triggers use (P7 spec 1.8 "A record"), and the three wrappers the app wires
around it (`fan_out_raised`, `change_sink`, `hold_looks`; all moved out of `look_scheduler.py`,
which re-exports the wrappers). No I/O; nothing here judges a signal."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.turn_context import PerceptionTurn
from solus_api.graph.recorded_findings import is_recorded_finding
from solus_api.livebench.findings.raised_fanout import RAISED
from solus_api.livebench.looks import look_types as lt
from solus_api.livebench.looks.look_live import CameraSession
from solus_api.livebench.looks.look_watch import LiveWatch
from solus_api.livebench.session_view_types import SessionView
from solus_api.models import GraphEntity, Project, SolMode

if TYPE_CHECKING:
    from solus_api.livebench.looks.look_scheduler import LookScheduler

logger = logging.getLogger(__name__)

_LssHook = Callable[[UUID, list[UUID]], Awaitable[None]]
_LssSink = Callable[[UUID, dict[str, Any], UUID | None], None]
_LSS_SEVERITIES: Final = frozenset({"warning", "critical"})


@dataclass(frozen=True, slots=True)
class LssTrigger:
    kind: lt.LookTrigger
    moment: datetime
    camera: UUID | None = None
    subjects: tuple[UUID, ...] = ()


@dataclass(slots=True)
class LssRecord:
    """One live camera session's looks (1.8 "A record")."""

    project_id: UUID
    session_id: UUID
    owner_id: UUID
    team_id: UUID | None = None
    cadence_s: int = lt.LOOK_CADENCE_DEFAULT_S  # armed or not: the scheduler's book of arms
    heard: dict[UUID, None] = field(default_factory=dict)
    pending: LssTrigger | None = None
    cadence_at: float | None = None  # the deadlines: the scheduler's monotonic clock
    cadence_was: tuple[float, float] | None = None  # the last timed look due: (was due, moved to)
    retry_at: float | None = None
    admitted_at: float | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    watch: LiveWatch | None = None
    in_flight: UUID | None = None
    last_at: datetime | None = None
    note: lt.LookNote | None = None
    said: set[str] = field(default_factory=set)


@dataclass(frozen=True, slots=True)
class LssAsk:
    """One admitted live look; `mode` None is the owner's, read at the look."""

    look_id: UUID
    project_id: UUID
    cam: CameraSession
    team_id: UUID
    trigger: LssTrigger
    mode: SolMode | None
    kind: str  # the session ledger's kind
    timeout_s: float
    question: str | None = None
    stills: tuple[lt.LookStill, ...] = ()
    turn: PerceptionTurn | None = None
    turn_id: UUID | None = None


def lss_nothing(outcome: lt.LookOutcome) -> lt.LookResult:
    return lt.LookResult(outcome, None, None, 0, False)


@dataclass(slots=True)
class LssSent:
    """What one admitted look came to so far. Once its model call is entered it is a sent call
    whatever happens next (a cancel, a failure while it is kept): its slots stay, it is counted
    (1.4's `called` rule); before that, a look that came to nothing sent nothing."""

    stills: int | None = None  # set as the call is entered
    result: lt.LookResult | None = None
    keep: asyncio.Future[UUID | None] | None = None  # keeping and filing, once it answered

    def entered(self, stills: int) -> None:
        self.stills = stills

    def came_to(self) -> lt.LookResult:
        if self.result is not None:
            return self.result
        if self.stills is None:
            return lss_nothing("failed")
        return lt.LookResult("timed_out", None, None, self.stills, True)


def lss_stale_cadence(
    record: LssRecord, trigger: LssTrigger | None, cadence_on: Callable[[LssRecord], bool]
) -> bool:
    """A timed look whose cadence is off by now (no live arm, an arm past its end, a mapped arm's
    gate closed, a watch running, cadence 0) is dropped, parked by the guards or not: a closed
    gate spends nothing. A trigger of another kind (a finding, a change) is never gated."""
    if trigger is None or trigger.kind != "cadence" or cadence_on(record):
        return False
    if record.pending is trigger:
        record.pending = record.retry_at = None
    was, record.cadence_was = record.cadence_was, None
    if was is not None and record.cadence_at == was[1]:
        record.cadence_at = was[0]  # never taken: its period is given back
    return True


def lss_timed(record: LssRecord, now: float, moment: datetime) -> LssTrigger:
    """A timed look comes due: the camera's clock moves one period on, and the moment it was due
    is kept, so a look dropped before it is taken (`lss_stale_cadence`) gives its period back."""
    due = now if record.cadence_at is None else record.cadence_at
    record.cadence_at = now + record.cadence_s
    record.cadence_was = (due, record.cadence_at)
    return LssTrigger("cadence", moment)


async def lss_team_of(record: LssRecord, sessionmaker: async_sessionmaker[AsyncSession]) -> UUID:
    """The record's team, read once (moved out of `look_scheduler.py`)."""
    if record.team_id is None:
        async with sessionmaker() as db:
            found = select(Project.team_id).where(Project.id == record.project_id)
            record.team_id = await db.scalar(found)
    if record.team_id is None:
        raise LookupError("the session's project has no team")
    return record.team_id


def lss_turn_counts(turn: PerceptionTurn | None) -> bool:
    """A turn whose budget counts its calls (moved out of `look_scheduler.py`)."""
    return turn is not None and turn.budget.counts_calls


def lss_status(record: LssRecord, used: int, armed: bool) -> lt.SessionLooksOut:
    """A record's wire shape (moved out of `look_scheduler.py`): `armed` is `test_running`."""
    watch = record.watch if record.watch is not None and record.watch.running else None
    return lt.SessionLooksOut(
        used=min(used, lt.LOOK_SESSION_CAP), cap=lt.LOOK_SESSION_CAP, cadence_s=record.cadence_s,
        test_running=armed, in_flight=record.in_flight,
        watching=None if watch is None else watch.camera,
        watching_until=None if watch is None else watch.ends_at,
        last_at=record.last_at, note=record.note,
    )  # fmt: skip


def lss_moment(value: object) -> datetime | None:
    """An aware moment from an event's `at` or a row's `last_seen`; None when unreadable."""
    try:
        moment = datetime.fromisoformat(value) if isinstance(value, str) else value
    except ValueError:
        return None
    ok = isinstance(moment, datetime) and moment.tzinfo is not None
    return moment.astimezone(UTC) if ok and isinstance(moment, datetime) else None


def lss_triggers(attrs: Mapping[str, Any]) -> bool:
    """An open observer warning or worse that no look raised and no recording holds."""
    return (
        attrs.get("severity") in _LSS_SEVERITIES
        and attrs.get("status") == "open"
        and attrs.get("source") == "observer"
        and attrs.get("rule_id") != lt.LOOK_RULE_ID
        and not is_recorded_finding(attrs)
    )


def lss_subjects(rows: Iterable[GraphEntity]) -> tuple[UUID, ...]:
    out: dict[UUID, None] = {}
    for subject in (s for row in rows for s in row.attrs.get("subjects") or ()):
        try:
            out[UUID(str(subject))] = None
        except ValueError:
            continue
    return tuple(out)


def lss_remember(table: dict[UUID, None], ids: Iterable[UUID]) -> None:
    table.update(dict.fromkeys(ids))
    while len(table) > lt.LOOK_SEEN_MAX:
        del table[next(iter(table))]


def lss_payload(look: UUID, ask: str, result: lt.LookResult, found: UUID | None) -> dict[str, Any]:
    """`bench.look`'s ids, fixed words and counts (1.15)."""
    return {
        "look_id": str(look), "trigger": ask, "stills": result.stills, "outcome": result.outcome,
        "raised": found is not None, "finding_id": None if found is None else str(found),
    }  # fmt: skip


def _lss_warn(what: str, ident: object, error: BaseException) -> None:
    logger.warning("%s: id=%s error=%s", what, ident, type(error).__name__)


# --- a look's keep at the app's shutdown (P7 review round 3) ---
def lss_keep_cut(keep: asyncio.Future[Any]) -> bool:
    """The shutdown cut `keep` and nobody cancelled the task that awaited it (finding 1): that
    caller ends the look with no finding; a real cancel of the caller is raised again."""
    task = asyncio.current_task()
    return keep.cancelled() and task is not None and task.cancelling() == 0


def lss_stop_if_cut(look: UUID) -> None:
    """A keep whose cut was absorbed below it (the tidy after the commit) stops here, before it
    tells anyone or files anything (finding 4): the finding stays committed."""
    task = asyncio.current_task()
    if task is not None and task.cancelling():
        logger.info("look keep cut before filing: look=%s", look)
        raise asyncio.CancelledError


async def lss_tell_routines(request: lt.LookRequest, finding: UUID) -> None:
    """A live look's kept warning is a warning like any other (ADR-043 item 4): its robot's
    routine listeners hear it once, through the window evaluator's fan-out with no narrator
    (it is not told again; a look's finding never triggers a look). Each listener that raises
    is logged and swallowed there."""
    view = SessionView(request.project_id, request.bucket, request.root_id, None, {})
    await RAISED.combined(None, view)(request.root_id, [finding])


# --- the three wrappers the app wires around the scheduler (re-exported by look_scheduler) ---
def fan_out_raised(*hooks: _LssHook | None) -> _LssHook | None:
    """One `on_raised` calling each hook in turn (the narrator first); one that raises is logged
    with its index and never stops the next. None when every hook is None."""
    live = tuple(hook for hook in hooks if hook is not None)
    if not live:
        return None

    async def on_raised(root_id: UUID, finding_ids: list[UUID]) -> None:
        for index, hook in enumerate(live):
            try:
                await hook(root_id, finding_ids)
            except Exception as error:
                _lss_warn(f"on_raised hook {index} failed", root_id, error)

    return on_raised


def change_sink(inner: _LssSink, scheduler: LookScheduler) -> _LssSink:
    """The session manager's event sink: `inner` first and unchanged (its exception propagates
    to the manager, which disables the observer as before), then the scheduler hears it."""

    def sink(project_id: UUID, event: dict[str, Any], entity: UUID | None) -> None:
        try:
            inner(project_id, event, entity)
        finally:
            try:
                scheduler.hear_change(project_id, event, entity)
            except Exception as error:
                _lss_warn("look change sink", project_id, error)

    return sink


async def hold_looks[T](
    scheduler: LookScheduler | None, project_id: UUID, user_id: UUID, stream: AsyncIterator[T]
) -> AsyncIterator[T]:
    """The owner's scheduled looks stand back while their bench turn streams: held on the first
    item, released in a finally (a cancelled or failed stream releases too)."""
    held = False
    try:
        async for item in stream:
            if not held and scheduler is not None:
                scheduler.hold(project_id, user_id)
                held = True
            yield item
    finally:
        if held and scheduler is not None:
            scheduler.release(project_id, user_id)
        closing = getattr(stream, "aclose", None)
        if closing is not None:
            await closing()
