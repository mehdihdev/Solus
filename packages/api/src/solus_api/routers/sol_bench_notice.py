"""SOLUSDEV-330 P2-07: the bench turn of the SOL message route: the bench notice, and the
bench block of a turn sent from the Live Bench.

`MessageCreate.notice {kind: "bench", event, ref}` (docs/api/API-implementation.md §11,
docs/contracts/action-gate.md §Cards 4): something was put on the bench, a finding was raised
there, a recording stopped or a recorded session was opened. The server checks `ref` is the
caller's to see (422 otherwise, one message for every reason, naming nothing) and writes the
turn's words itself. Every name, run name and headline in them is ingested text, so each goes
in as one printable line, JSON-quoted as data, never raw. The turn is stored as the caller's
with `attrs.authored_by = "solus"`; no `sol.message` is logged and the resume chain is not
reset.

What a person may make SOL say is bounded, always per person: `bench_notice_cap` notices per
live session, else per run, else per project an hour; `bench_notice_hourly_ceiling` per project
an hour in all; a finding, a stop or an open once; and one notice per event and key in two
seconds (`bench_notice_finding_debounce_seconds` for a finding). All of it is read when the
turn is checked (`BenchTurn.prompt`) and claimed when it is admitted (`BenchTurn.record`, after
the credit and frequency gates), so a turn refused with 402 or 429 spends nothing. The tables
these limits live in are bounded per person as well (`_BN_PERSON_QUOTA`): a person who fills
their share is refused alone, and nobody can fill a table for the others.

Every model call of a notice turn is counted, not the turn: on the session at each call, on
the run once when the stream ends, and for a person key in the settle log line only.

`MessageCreate.surface: "bench"` grants nothing; it only selects the bench block
(`agent/bench_context.py`), which a bench notice gets from its kind.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol, cast
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.bench_context import load_bench_context
from solus_api.agent.cards import single_line
from solus_api.agent.conversation import ConversationService
from solus_api.agent.deterministic import DeterministicAnswer
from solus_api.contracts.action_gate import BenchNotice, BenchNoticeEvent
from solus_api.core.errors import APIError
from solus_api.deps import ProjectCtx
from solus_api.graph.findings import load_finding
from solus_api.graph.read_scope import GraphReadScope, bind_scope, current_scope, resolve_scope
from solus_api.graph.recorded_findings import is_recorded_finding
from solus_api.hardware.store import PART_KINDS, ROBOT_KIND
from solus_api.livebench.bench_session_service import visible_sessions
from solus_api.livebench.bench_subjects import bench_deps_of
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.run_visibility import load_visible
from solus_api.livebench.runs.write_up import WriteUpWriter, stored_write_up, viewer_write_up
from solus_api.livebench.sessions import SessionNotFoundError
from solus_api.models import Domain, GraphEdge, GraphEntity, SolMode, TurnRole
from solus_api.routers.sol_bench_preset import _bnp_preset as _bn_preset
from solus_api.services.events import emit_event
from solus_api.services.physical_robots import ownership_edge
from solus_api.services.solus_graph import ORIGIN

if TYPE_CHECKING:
    from solus_api.agent.bench_context_types import BenchScreenContext
    from solus_api.livebench.bench_subject_types import BenchDeps
    from solus_api.livebench.sessions import BenchSessionOut

#: `_bn_preset` is the preset's words, moved to `sol_bench_preset`; the name stays importable here.
__all__ = ["_bn_preset"]

logger = logging.getLogger("solus.routers.sol_bench_notice")

_BnKind = Literal["session", "run", "person"]
_BnKey = tuple[Any, ...]

_BN_DEBOUNCE_SECONDS: Final = 2.0
#: How long a cap counter and a once entry are kept after their last admitted notice.
_BN_KEEP_SECONDS: Final = 24 * 3600.0
#: The entries of one person a table holds at most: at it, that person alone is refused.
_BN_PERSON_QUOTA: Final[int] = 256
#: The entries a table holds at most, whoever they are of: the memory backstop.
_BN_TABLE_CAP: Final[int] = 32_768
_BN_SETTLE_SECONDS: Final = 5.0
_BN_NAME: Final = 80
_BN_HEADLINE: Final = 160
_BN_MAX_PARTS: Final = 3
#: The subjects of one finding whose names are read.
_BN_SUBJECT_ROWS: Final = 64
_BN_SEVERITIES: Final = ("warning", "critical")
_BN_CONNECTOR: Final = "connector"
_BN_CAD_NODE: Final = "CAD node"
_BN_CAPPED: Final = "notice_capped"
_BN_DEBOUNCED: Final = "notice_debounced"
_BN_REFUSALS: Final[Mapping[str, str]] = {
    _BN_CAPPED: "SOL has said enough about this for now.",
    _BN_DEBOUNCED: "SOL was already told about that.",
}
#: The fixed sentences. Every `{name}`, `{headline}` and name in `{parts}` is JSON-quoted
#: ingested text (`_bn_quoted`); `{what}` and `{severity}` are Solus's own words.
_BN_WORDS: Final[Mapping[str, str]] = {
    "added": "Solus put this on the Live Bench: the {what} {name}.",
    "finding": "The Live Bench raised a finding: {headline} (severity {severity}){parts}.",
    "stopped": "A recording on the Live Bench stopped: {name}.",
    "opened": "A recorded session was opened on the Live Bench: {name}.",
}
_SERVICE = ConversationService()
PRESET_WAIT_SECONDS: Final = 20.0


@dataclass(frozen=True)
class _BnCount:
    """Notices admitted on one key, when the last one was, and whether a refusal by this
    counter was reported. `bench.notice_capped` is stored at the first refusal a counter at
    its limit makes: once per cap key refused by its own cap, and once per person, project
    and UTC hour when the hourly ceiling refuses. A full table, a person at their quota and a
    cap of zero refuse with no counter at its limit, so they store none."""

    count: int
    touched: float
    told: bool = False


def _bn_person(at: _BnKey) -> UUID:
    """Whose entry a table key is: a cap key names its person second (a person key) or last
    (a session or run key); every other key names them first."""
    if at[0] == "person":
        return cast(UUID, at[1])
    return cast(UUID, at[2] if at[0] in ("session", "run") else at[0])


class _BnTable[V]:
    """One table of the notice state and, beside it, how many of its entries each person
    holds. `put` and `prune` are the only writers, so the count is always true."""

    def __init__(self) -> None:
        self.rows: dict[_BnKey, V] = {}
        self.held: dict[UUID, int] = {}

    def put(self, at: _BnKey, value: V) -> None:
        if at not in self.rows:
            person = _bn_person(at)
            self.held[person] = self.held.get(person, 0) + 1
        self.rows[at] = value

    def prune(self, over: Callable[[_BnKey, V], bool]) -> None:
        """Drop every entry `over` says has run out."""
        for at in [at for at, value in self.rows.items() if over(at, value)]:
            del self.rows[at]
            person = _bn_person(at)
            left = self.held.get(person, 0) - 1
            if left > 0:
                self.held[person] = left
            else:
                self.held.pop(person, None)

    def no_room(self, at: _BnKey) -> bool:
        """Whether a new entry `at` cannot be written: its person holds their quota here, or
        the table is full. An entry the table already holds always has room."""
        if at in self.rows:
            return False
        if self.held.get(_bn_person(at), 0) >= _BN_PERSON_QUOTA:
            return True
        return len(self.rows) >= _BN_TABLE_CAP


# Module state, per API process, on `_bn_now`'s clock (a restart clears it; the hourly ceiling
# bounds what that allows). A person holds at most `_BN_PERSON_QUOTA` entries of each table and
# is refused alone at it, so one person cannot fill a table for the others; `_BN_TABLE_CAP`
# entries each is the memory backstop. Only what has run out is pruned, so a full table or
# share refuses and a live counter is never evicted.
# ponytail: a multi-process API would keep these in Redis, as the device notice's window.
#: (person, project, key kind, session or run, event) -> when its debounce window ends.
_bn_windows: _BnTable[float] = _BnTable()
#: (person, event, ref) -> when that finding, stop or open was admitted.
_bn_once: _BnTable[float] = _BnTable()
#: the cap key (`_bn_key`) -> its counter.
_bn_caps: _BnTable[_BnCount] = _BnTable()
#: (person, project, UTC hour) -> every notice of theirs admitted in that hour.
_bn_ceilings: _BnTable[_BnCount] = _BnTable()
#: The settle tasks in flight, kept so none is collected before it ends.
_bn_settling: set[asyncio.Future[None]] = set()
_bn_now = time.monotonic


def _bn_hour() -> int:
    """The UTC hour, counted from the epoch: what a person key and the ceiling are of."""
    return int(time.time() // 3600)


@dataclass(frozen=True)
class _BnLimits:
    cap: int
    ceiling: int
    finding_debounce: float


@dataclass(frozen=True)
class _BnTarget:
    """What a checked notice is about: its cap key's kind, the session or run behind that
    key, and the words Solus writes."""

    kind: _BnKind
    ident: UUID | None
    words: str


@dataclass(frozen=True)
class _BnAsk:
    """One checked notice as the limits see it."""

    user_id: UUID
    project_id: UUID
    event: BenchNoticeEvent
    ref: UUID
    kind: _BnKind
    ident: UUID | None
    limits: _BnLimits

    @property
    def window(self) -> _BnKey:
        return (self.user_id, self.project_id, self.kind, self.ident, self.event)

    @property
    def once(self) -> _BnKey | None:
        """The once rule's key; an add may repeat (a thing is taken off and added again)."""
        return None if self.event == "added" else (self.user_id, self.event, self.ref)

    def ceiling(self, hour: int) -> _BnKey:
        return (self.user_id, self.project_id, hour)


@dataclass(frozen=True)
class _BnVerdict:
    """`code`: why the notice is refused, None when it may pass. `first`: a capped key's first
    refusal. `count`: the notices admitted on its key so far, a claimed one included."""

    code: str | None
    first: bool = False
    count: int = 0


@dataclass(frozen=True)
class _BnRead:
    """What a resolver reads with: the caller's own scope, bound while it runs."""

    db: AsyncSession
    deps: BenchDeps
    scope: GraphReadScope
    user_id: UUID


class _BnBody(Protocol):
    """The two fields of `MessageCreate` that make a turn the bench's."""

    @property
    def surface(self) -> str | None: ...

    @property
    def notice(self) -> object: ...


# ------------------------------------------------------------------------------ the limits


def _bn_key(ask: _BnAsk, hour: int) -> _BnKey:
    """The cap key, always per person: the live session that carries the thing, else the run,
    else the person in this project this hour."""
    if ask.kind == "person":
        return ("person", ask.user_id, ask.project_id, hour)
    return (ask.kind, ask.ident, ask.user_id)


def _bn_prune(now: float, hour: int) -> None:
    """Drop what has run out, and nothing else: a debounce window that passed, an hour that
    ended, a cap or once entry with no admitted notice for 24 h."""
    stale = now - _BN_KEEP_SECONDS
    _bn_windows.prune(lambda _key, until: now >= until)
    _bn_once.prune(lambda _key, admitted: admitted <= stale)
    _bn_caps.prune(
        lambda key, held: key[-1] < hour if key[0] == "person" else held.touched <= stale
    )
    _bn_ceilings.prune(lambda key, _held: key[-1] < hour)


def _bn_no_room(ask: _BnAsk, key: _BnKey, hour: int) -> bool:
    """Whether admitting the notice needs a new entry in a table that has no room for it:
    the person holds their quota of it, or it is full (`_BnTable.no_room`)."""
    wanted: list[tuple[_BnTable[Any], _BnKey]] = [
        (_bn_windows, ask.window),
        (_bn_caps, key),
        (_bn_ceilings, ask.ceiling(hour)),
    ]
    if ask.once is not None:
        wanted.append((_bn_once, ask.once))
    return any(table.no_room(at) for table, at in wanted)


def _bn_admitted(table: _BnTable[_BnCount], at: _BnKey) -> int:
    held = table.rows.get(at)
    return held.count if held is not None else 0


def _bn_refusal(ask: _BnAsk, key: _BnKey, hour: int) -> str | None:
    """Why the notice may not pass now, None when it may. Nothing is written. A limit set to
    zero admits nothing."""
    if ask.once in _bn_once.rows or ask.window in _bn_windows.rows:
        return _BN_DEBOUNCED
    if _bn_admitted(_bn_caps, key) >= ask.limits.cap:
        return _BN_CAPPED
    if _bn_admitted(_bn_ceilings, ask.ceiling(hour)) >= ask.limits.ceiling:
        return _BN_CAPPED
    return _BN_CAPPED if _bn_no_room(ask, key, hour) else None


def _bn_first_refusal(ask: _BnAsk, key: _BnKey, hour: int) -> bool:
    """Whether a capped notice is the first refusal of the counter that refused it (the cap
    key's, else the hourly ceiling's), remembered on that counter. A full table, a person at
    their quota and a cap of zero have no counter at its limit, and say no."""
    counters = (
        (_bn_caps, key, ask.limits.cap),
        (_bn_ceilings, ask.ceiling(hour), ask.limits.ceiling),
    )
    for table, at, limit in counters:
        held = table.rows.get(at)
        if held is not None and held.count >= limit:
            table.put(at, replace(held, told=True))
            return not held.told
    return False


def _bn_write(ask: _BnAsk, key: _BnKey, now: float, hour: int) -> int:
    """Claim the window, the once rule, the cap and the ceiling: the count on the cap key."""
    window = ask.limits.finding_debounce if ask.event == "finding" else _BN_DEBOUNCE_SECONDS
    _bn_windows.put(ask.window, now + window)
    if ask.once is not None:
        _bn_once.put(ask.once, now)
    for table, at in ((_bn_caps, key), (_bn_ceilings, ask.ceiling(hour))):
        held = table.rows.get(at, _BnCount(0, now))
        table.put(at, replace(held, count=held.count + 1, touched=now))
    return _bn_caps.rows[key].count


def _bn_claim(ask: _BnAsk, *, claim: bool) -> _BnVerdict:
    """Read every limit and, with `claim`, spend them. Synchronous, with no await between the
    check and the claim, so two notices in one tick cannot both pass. A capped key's first
    refusal is reported only where it is checked (`claim` false), where the event is stored."""
    now, hour = _bn_now(), _bn_hour()
    _bn_prune(now, hour)
    key = _bn_key(ask, hour)
    code = _bn_refusal(ask, key, hour)
    if code is not None:
        first = code == _BN_CAPPED and not claim and _bn_first_refusal(ask, key, hour)
        return _BnVerdict(code, first=first)
    return _BnVerdict(None, count=_bn_write(ask, key, now, hour) if claim else 0)


def _bn_refused(code: str) -> APIError:
    return APIError(409, code, _BN_REFUSALS[code])


def _bn_not_on_bench() -> APIError:
    """The one 422, the same for every reason: it never says which, and names nothing."""
    return APIError(422, "validation_error", "That is not on your bench.")


# ------------------------------------------------------------------------------- the words


def _bn_quoted(text: object, cap: int) -> str:
    """Ingested text as data: one printable line, capped, JSON-quoted."""
    return json.dumps(single_line(text, cap))


def _bn_words(event: BenchNoticeEvent, **said: str) -> str:
    return _BN_WORDS[event].format(**said)


# --------------------------------------------------------------------- what `ref` must be


async def _bn_scope(db: AsyncSession, project_id: UUID, user_id: UUID) -> GraphReadScope:
    """The caller's own read scope: the one the route bound, else theirs resolved, so nothing
    is ever checked as nobody or as whoever happens to be bound."""
    scope = current_scope(project_id)
    return scope if scope.viewer_id == user_id else await resolve_scope(db, project_id, user_id)


async def _bn_entity(read: _BnRead, ref: UUID) -> GraphEntity | None:
    """A live entity of the project in the caller's view; None for anything else."""
    found: GraphEntity | None = await read.db.scalar(
        select(GraphEntity)
        .where(
            read.scope.entity_predicate(),
            GraphEntity.id == ref,
            GraphEntity.deleted_at.is_(None),
        )
        .execution_options(populate_existing=True)
    )
    return found


async def _bn_run(read: _BnRead, ref: UUID) -> run_store.RunRead:
    """A run the caller can read (`runs/store.py:record`), else the 422."""
    try:
        return run_store.summary(await run_store.record(read.db, read.scope.project_id, ref))
    except (APIError, KeyError, ValidationError):
        raise _bn_not_on_bench() from None


async def _bn_held(read: _BnRead, part_id: UUID) -> bool:
    """Whether a robot owns the part (the ownership rule the part views use)."""
    edge = await read.db.scalar(
        select(GraphEdge.id)
        .where(ownership_edge(read.scope.project_id), GraphEdge.dst_id == part_id)
        .limit(1)
    )
    return edge is not None


async def _bn_hardware(read: _BnRead, row: GraphEntity) -> str | None:
    """What an added entity is, in Solus's words: a Physical Robot, a hardware part (manual,
    or one a robot owns, as the part views list them) or a CAD node (a mechanical node a
    connector wrote that no robot owns). None for anything else."""
    if row.kind == ROBOT_KIND:
        return "robot" if row.origin == ORIGIN and row.source_id is None else None
    if row.kind in PART_KINDS and (row.origin == ORIGIN or await _bn_held(read, row.id)):
        return "part"
    cad = row.domain == Domain.MECHANICAL and row.origin == _BN_CONNECTOR
    return _BN_CAD_NODE if cad else None


def _bn_carries(record: BenchSessionOut, ref: UUID) -> bool:
    """Whether a session carries the thing: a part that resolved on it, or its robot."""
    root = record.subject.root_id if record.subject is not None else None
    return ref in record.part_ids or ref in (record.robot_entity_id, root)


async def _bn_session_of(read: _BnRead, carries: Callable[[BenchSessionOut], bool]) -> UUID | None:
    """The caller's live session that carries the thing: an active session they may see,
    their own first. None when there is none."""
    records = await visible_sessions(
        read.deps, read.db, read.scope.project_id, read.user_id, status="active"
    )
    mine_first = sorted(records, key=lambda record: not record.mine)
    return next((record.id for record in mine_first if carries(record)), None)


async def _bn_names(read: _BnRead, ids: Sequence[UUID]) -> list[str]:
    """The quoted names of the live entities among `ids` the caller may see, in that order."""
    if not ids:
        return []
    rows = await read.db.execute(
        select(GraphEntity.id, GraphEntity.name).where(
            read.scope.entity_predicate(),
            GraphEntity.id.in_(ids[:_BN_SUBJECT_ROWS]),
            GraphEntity.deleted_at.is_(None),
        )
    )
    names = {found: name for found, name in rows}
    return [_bn_quoted(names[part], _BN_NAME) for part in ids if part in names]


async def _bn_open_finding(read: _BnRead, ref: UUID) -> tuple[GraphEntity, list[UUID]]:
    """An open finding of the project with severity warning or critical, none of whose
    subjects is hidden from the caller, with its subjects; else the 422. One whose subjects
    cannot be read is refused: nobody can say whether the caller may see them."""
    try:
        row = await load_finding(read.db, read.scope.project_id, ref)
        attrs: Mapping[str, Any] = row.attrs or {}
        subjects = [UUID(str(subject)) for subject in attrs.get("subjects") or []]
    except (APIError, TypeError, ValueError):
        raise _bn_not_on_bench() from None
    told = attrs.get("status") == "open" and attrs.get("severity") in _BN_SEVERITIES
    told = told and not is_recorded_finding(attrs)  # a recording's finding is not on the bench
    if not told or (await read.scope.hidden_ids(read.db)).intersection(subjects):
        raise _bn_not_on_bench()
    return row, subjects


def _bn_stated_session(attrs: Mapping[str, Any]) -> UUID | None:
    """The session a finding's evidence says raised it; None when it states none."""
    evidence = attrs.get("evidence")
    stated = evidence.get("session_id") if isinstance(evidence, Mapping) else None
    try:
        return UUID(str(stated)) if stated else None
    except ValueError:
        return None


async def _bn_resolved_added(read: _BnRead, ref: UUID) -> _BnTarget:
    row = await _bn_entity(read, ref)
    if row is None:
        raise _bn_not_on_bench()
    if row.kind == run_store.RUN_KIND:
        name = _bn_quoted((await _bn_run(read, ref)).name, _BN_NAME)
        return _BnTarget("run", ref, _bn_words("added", what="recorded session", name=name))
    what = await _bn_hardware(read, row)
    if what is None:
        raise _bn_not_on_bench()
    session = (
        None
        if what == _BN_CAD_NODE
        else await _bn_session_of(read, lambda record: _bn_carries(record, ref))
    )
    words = _bn_words("added", what=what, name=_bn_quoted(row.name, _BN_NAME))
    return _BnTarget("session" if session else "person", session, words)


async def _bn_resolved_finding(read: _BnRead, ref: UUID) -> _BnTarget:
    row, subjects = await _bn_open_finding(read, ref)
    names = (await _bn_names(read, subjects))[:_BN_MAX_PARTS]
    stated = _bn_stated_session(row.attrs)
    session = await _bn_session_of(read, lambda record: record.id == stated) if stated else None
    words = _bn_words(
        "finding",
        headline=_bn_quoted(row.attrs.get("headline", row.name), _BN_HEADLINE),
        # One of the two literals it was just checked against, so it is written bare.
        severity=str(row.attrs["severity"]),
        parts=f" on {', '.join(names)}" if names else "",
    )
    return _BnTarget("session" if session else "person", session, words)


async def _bn_resolved_stopped(read: _BnRead, ref: UUID) -> _BnTarget:
    run = await _bn_run(read, ref)
    if run.status == "running":  # a client cannot have SOL told that a live recording stopped
        raise _bn_not_on_bench()
    return _BnTarget("run", ref, _bn_words("stopped", name=_bn_quoted(run.name, _BN_NAME)))


async def _bn_resolved_opened(read: _BnRead, ref: UUID) -> _BnTarget:
    run = await _bn_run(read, ref)
    return _BnTarget("run", ref, _bn_words("opened", name=_bn_quoted(run.name, _BN_NAME)))


_BN_RESOLVERS: Final[Mapping[str, Callable[[_BnRead, UUID], Awaitable[_BnTarget]]]] = {
    "added": _bn_resolved_added,
    "finding": _bn_resolved_finding,
    "stopped": _bn_resolved_stopped,
    "opened": _bn_resolved_opened,
}


# ---------------------------------------------------------------------- events, the ledger


async def _bn_tell_capped(db: AsyncSession, ctx: ProjectCtx, ask: _BnAsk) -> None:
    """Store `bench.notice_capped` for a key's first refusal. Committed here: the request is
    refused next and its session discarded; nothing else is pending this early in the route.
    A failure is logged, never raised: the refusal stands either way."""
    try:
        emit_event(
            db,
            user=ctx.user,
            event_type="bench.notice_capped",
            team_id=ctx.team.id,
            project_id=ctx.project.id,
            payload={"event": ask.event, "key": ask.kind},
        )
        await db.commit()
    except Exception:
        logger.warning(
            "bench.notice_capped not stored project=%s user=%s",
            ask.project_id,
            ask.user_id,
            exc_info=True,
        )
        await db.rollback()


async def _bn_count_run_calls(
    sessionmaker: async_sessionmaker[Any], project_id: UUID, run_id: UUID, calls: int
) -> None:
    """Add a notice turn's model calls to its run's ledger, in a session of its own. Counted as
    the system: the notice was admitted for a reader of the run, and the ledger is Solus's."""
    async with sessionmaker() as db:
        with bind_scope(GraphReadScope(project_id)):
            for _ in range(calls):
                await run_store.count_run_call(db, project_id, run_id, "notice")
                await db.flush()
        await db.commit()


class BenchTurn:
    """One bench turn of the SOL message route: a turn sent with `surface: "bench"`, or a
    bench notice. Built per request by `bench_turn`; `deps` is None on an API with no bench.

    For a notice the route calls `prompt` (the checks and the words, nothing claimed), then
    `record` once the turn is admitted (the claim, the event, the stored turn), hands `note`
    to the runner as its model-call hook and wraps the stream in `around`. A turn that only
    said `surface: "bench"` uses `context` alone."""

    def __init__(
        self, deps: BenchDeps | None, limits: _BnLimits, write_ups: WriteUpWriter | None = None
    ) -> None:
        self.deps = deps
        self._limits = limits
        self._write_ups = write_ups
        self._ask: _BnAsk | None = None
        self._calls = 0

    async def prompt(self, db: AsyncSession, ctx: ProjectCtx, notice: BenchNotice) -> str:
        """The notice's words, after its checks: 503 with no bench on this API, 422 unless
        `ref` is what its event needs, 409 when a limit refuses it. The limits are only read
        here: they are claimed when the notice is admitted (`record`)."""
        if self.deps is None:
            raise APIError(503, "source_unavailable", "The Live Bench is not on this server.")
        project_id, user_id = ctx.project.id, ctx.user.id
        scope = await _bn_scope(db, project_id, user_id)
        with bind_scope(scope):
            read = _BnRead(db, self.deps, scope, user_id)
            target = await _BN_RESOLVERS[notice.event](read, notice.ref)
        ask = _BnAsk(
            user_id, project_id, notice.event, notice.ref, target.kind, target.ident, self._limits
        )
        verdict = _bn_claim(ask, claim=False)
        if verdict.code is not None:
            logger.info(
                "bench notice refused project=%s user=%s event=%s key=%s code=%s",
                project_id,
                user_id,
                notice.event,
                target.kind,
                verdict.code,
            )
            if verdict.first:
                await _bn_tell_capped(db, ctx, ask)
            raise _bn_refused(verdict.code)
        self._ask = ask
        return target.words

    async def record(
        self,
        db: AsyncSession,
        ctx: ProjectCtx,
        conversation_id: UUID,
        text: str,
        notice: BenchNotice,
    ) -> None:
        """Claim the notice's limits, emit `bench.notice_sent` and store the turn as the
        caller's, authored by Solus: here, after the credit and frequency gates, so a notice
        refused by one spends nothing. 409 when another notice took its place since it was
        checked. Flushes; the route commits."""
        ask = self._ask
        if ask is None:
            raise RuntimeError("a bench notice is recorded only after it was checked")
        verdict = _bn_claim(ask, claim=True)
        if verdict.code is not None:
            raise _bn_refused(verdict.code)
        emit_event(
            db,
            user=ctx.user,
            event_type="bench.notice_sent",
            team_id=ctx.team.id,
            project_id=ctx.project.id,
            payload={"event": ask.event, "key": ask.kind, "count": verdict.count},
        )
        await _SERVICE.append_turn(
            db,
            conversation_id=conversation_id,
            project_id=ctx.project.id,
            role=TurnRole.USER,
            content=text,
            attrs={"authored_by": "solus", "notice": notice.model_dump(mode="json")},
        )

    async def preset(
        self, db: AsyncSession, ctx: ProjectCtx, notice: BenchNotice
    ) -> DeterministicAnswer | None:
        """A stopped notice's answer from its run's write-up once written (1.18). Never raises."""
        ask, deps = self._ask, self.deps
        if notice.event != "stopped" or ask is None or deps is None or deps.artifacts is None:
            return None
        if self._write_ups is not None:
            await self._write_ups.settled(ask.ref, timeout=PRESET_WAIT_SECONDS)
        try:
            with bind_scope(await _bn_scope(db, ask.project_id, ask.user_id)):
                entity = await run_store.record(db, ask.project_id, ask.ref)
                await db.refresh(entity, ["attrs"])  # the write-up landed after `prompt` read it
                if (written := stored_write_up(entity)) is None or written.state != "written":
                    return None
                ttl = deps.settings.artifact_ttl_seconds
                manifest = await load_visible(db, deps.artifacts, entity, ask.user_id, ttl)
                shown = cast(dict[str, Any], await viewer_write_up(db, entity, manifest, written))
        except Exception:
            logger.warning("bench notice preset not read run=%s", ask.ref, exc_info=True)
            return None
        cameras = len({row.device_id for row in manifest.sensors if row.kind == "camera"})
        guide = ctx.user.sol_mode == SolMode.GUIDE
        return _bn_preset(shown, len(manifest.parts), guide=guide, cameras=cameras)

    async def context(self, db: AsyncSession, ctx: ProjectCtx) -> BenchScreenContext | None:
        """What is on the caller's bench now, for the turn's bench block; None with no bench
        on this API (the turn then runs with no block). A finding notice pins its own finding
        (checked in `prompt`), so the block lists the finding SOL was just told about first."""
        if self.deps is None:
            return None
        ask = self._ask
        pinned = ask.ref if ask is not None and ask.event == "finding" else None
        return await load_bench_context(db, self.deps, ctx.project.id, ctx.user.id, pinned=pinned)

    def note(self) -> None:
        """One model call of this notice's turn (the runner's `on_model_call`). A session key
        counts it on the session at once; every key tallies it for the settle. Never raises: a
        session that ended mid-turn is ignored."""
        self._calls += 1
        ask, deps = self._ask, self.deps
        if ask is None or deps is None or ask.kind != "session" or ask.ident is None:
            return
        try:
            deps.manager.note_model_call(ask.project_id, ask.ident, "notice")
        except SessionNotFoundError:
            logger.info(
                "bench notice call not counted, its session ended project=%s session=%s",
                ask.project_id,
                ask.ident,
            )
        except Exception:
            logger.exception(
                "bench notice call not counted project=%s session=%s", ask.project_id, ask.ident
            )

    async def around(
        self, stream: AsyncIterator[str], sessionmaker: async_sessionmaker[Any]
    ) -> AsyncIterator[str]:
        """A notice turn's frames, passed through; when the stream ends, however it ends, the
        tally is settled. The settle runs as a task of its own, so a cancelled response still
        writes a run's calls."""
        try:
            async for frame in stream:
                yield frame
        finally:
            settle = asyncio.ensure_future(self._settle(sessionmaker))
            _bn_settling.add(settle)
            settle.add_done_callback(_bn_settling.discard)
            await asyncio.wait({settle})

    async def _settle(self, sessionmaker: async_sessionmaker[Any]) -> None:
        """Write a run key's calls to the run (bounded, in its own session) and log the one
        line the report reads a person key's calls from. Never raises."""
        ask, calls = self._ask, self._calls
        kind = ask.kind if ask is not None else "person"
        if ask is not None and ask.kind == "run" and ask.ident is not None and calls:
            try:
                async with asyncio.timeout(_BN_SETTLE_SECONDS):
                    await _bn_count_run_calls(sessionmaker, ask.project_id, ask.ident, calls)
            except Exception:
                logger.exception(
                    "bench notice calls not written to the run project=%s run=%s calls=%s",
                    ask.project_id,
                    ask.ident,
                    calls,
                )
        logger.info("bench notice settled key=%s calls=%s", kind, calls)


def bench_turn(state: Any, body: _BnBody) -> BenchTurn | None:
    """The bench turn for a message body, None unless it says `surface: "bench"` or carries a
    bench notice: a turn that is neither never reads the bench state. `state` is the app
    state; on one with no session manager (a hosted API, a bare test app) the turn has no
    `deps`."""
    if body.surface != "bench" and not isinstance(body.notice, BenchNotice):
        return None
    settings = state.settings
    deps = bench_deps_of(state) if getattr(state, "bench_sessions", None) is not None else None
    limits = _BnLimits(
        cap=settings.bench_notice_cap,
        ceiling=settings.bench_notice_hourly_ceiling,
        finding_debounce=settings.bench_notice_finding_debounce_seconds,
    )
    return BenchTurn(deps, limits, getattr(state, "write_ups", None))
