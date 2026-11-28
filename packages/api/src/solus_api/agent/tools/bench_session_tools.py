"""SOLUSDEV-330 P1-14 — SOL's bench session tools (docs/api/bench-tools.md §2 to §4).

Four tools over the bench's own services, each as the requesting member:

- `bench.list_sessions` — the sessions the member may see, newest first: what each is of, its
  parts by name, its counts, whether it is theirs, how it was started, the recording that names
  it, and per part what it is judged against (references by source, unmet needs).
- `bench.start_session` — a session of a robot, of picked parts or of a simulated source. It only
  listens. Picking parts of hardware the member already streams attaches to that session.
- `bench.stop_session` — stops a session; when it is the last active session of a running
  recording, the recording is stopped first, so the run is saved complete.
- `bench.record` — starts or stops a recording of the member's own sessions.

None is a static card: they run at once. A start parks an approval only when opening would restart
a running board (its per-call hook, `agent/dynamic_gate.py`), and approval replays the STORED
arguments, which carry Solus's own mark, the boards the card showed and the subject's name. A
model call can send none of the three, and a board that was not on the card is never restarted.

Every entry point (the run, the hook, the stored arguments, the preview) goes through
`_BenchTool.acting`: the tool's own database session, the member as a `sol` actor, and the
member's read scope bound. An unbound scope hides nothing, so a path that skipped it would
resolve hardware a teammate keeps out of the graph (docs/api/hardware.md §1a) and could put its
name and board on a card. A Guide turn (`agent/turn_context.py`) refuses start, stop and record.

Names reach the model as one-line values, never in Solus's own words, and every answer fits the
prompt's result cap: rows left out are counted, never cut mid-way.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, ClassVar, Final

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.cards import chip, fitted, single_line
from solus_api.agent.tools.bench_tool_types import (
    LIST_SESSIONS,
    RECORD,
    START_SESSION,
    STOP_SESSION,
)
from solus_api.agent.tools.hardware_onboarding import (
    _capped_line,
    _fitted,
    _HardwareRead,
    _tool_refusal,
)
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.agent.turn_context import current_action_mode
from solus_api.contracts.action_gate import Card
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.bench_session_service import (
    RestartPlan,
    close_bench_session,
    open_bench_session,
    planned_restart,
    visible_session,
    visible_sessions,
)
from solus_api.livebench.bench_subject_types import BenchActor, BenchDeps, StartedSession
from solus_api.livebench.findings.session_check_types import PartCheck, SessionChecks
from solus_api.livebench.findings.session_checks import visible_checks
from solus_api.livebench.runs.models import MAX_RUN_SESSIONS, RunSummary
from solus_api.livebench.runs.run_recording_service import (
    RECORDER_ABSENT,
    start_recording,
    stop_recording,
)
from solus_api.livebench.runs.run_visibility import summary_without_hidden
from solus_api.livebench.sessions import BenchSessionOut, SessionNotFoundError
from solus_api.models import GraphEntity, Project, User, utcnow

if TYPE_CHECKING:
    from solus_api.livebench.bench_router import BenchSessionIn

logger = logging.getLogger("solus.agent.tools.bench_session_tools")

#: The `source.options` keys a model may send (docs/api/bench-tools.md §3). Neither the provider
#: nor simulator XML is among them: the checked provider is the one that opens, and no
#: model-written scene is ever loaded with no card.
OPTION_KEYS: Final = frozenset(
    {
        "scene_name",
        "world",
        "model",
        "family",
        "mcap_path",
        "sample_hz",
        "duration_seconds",
        "window_seconds",
    }
)
NOTHING_RESTARTS: Final = "Nothing restarts now; call bench.start_session again."
RESTART_NEEDS_APPROVAL: Final = (
    "Starting this restarts a running board; call bench.start_session again so the person can "
    "approve it."
)
ONE_SUBJECT: Final = "Give exactly one of robot_id, part_ids and source."
NO_OWN_SESSION: Final = (
    "No session of yours is active here; start one with bench.start_session, or name the "
    "sessions to record."
)
NO_OWN_RUN: Final = "No recording of yours is running here."
SEVERAL_RUNS: Final = (
    "More than one recording of yours is running; name the one to stop by run_id "
    "(bench.list_sessions shows each session's recording)."
)
PROJECT_GONE: Final = "This project is no longer available."
#: Where a reference a part is judged against can come from, in the order they are reported.
_SOURCES: Final = ("config", "definition", "scene", "sim", "measured", "learned", "derived")
#: Parts one session row names; the rest are counted in `parts_more`, so one row always fits.
_ROW_PARTS: Final = 8
_REF: Final = 160
_MESSAGE: Final = 300
_UUID: Final = {
    "type": "string",
    "format": "uuid",
    "pattern": "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
}
_SOURCE: Final = {
    "type": "object",
    "properties": {
        "provider": {"type": "string", "pattern": "^[a-z0-9][a-z0-9-]{0,31}$"},
        "options": {
            "type": "object",
            "maxProperties": 8,
            "additionalProperties": {
                "anyOf": [
                    {"type": "string", "maxLength": 256},
                    {"type": "number"},
                    {"type": "boolean"},
                ]
            },
        },
    },
    "required": ["provider"],
    "additionalProperties": False,
}


# --------------------------------------------------------------------------- refusals


def _bad_args(message: str) -> ToolException:
    return ToolException(message, code=ToolErrorCode.INVALID_ARGS)


def _refused(exc: APIError) -> ToolException:
    """A bench service's refusal as the model reads it (docs/api/bench-tools.md §1): a restart
    nobody approved is `unauthorized` and worth asking again; anything the request got wrong
    (a 422: `validation_error`, `subject_split`, `subject_mismatch`) is its arguments; the rest
    as the hardware tools type it. The message is one line."""
    if exc.code == "restart_required":
        return ToolException(
            RESTART_NEEDS_APPROVAL, code=ToolErrorCode.UNAUTHORIZED, retryable=True
        )
    typed = _tool_refusal(exc)
    code = ToolErrorCode.INVALID_ARGS if exc.status_code == 422 else typed.code
    return ToolException(single_line(typed.message, _MESSAGE), code=code)


def _refuse_guide(tool: str) -> None:
    """A Guide turn only explains: a tool that acts with no card refuses it itself."""
    if current_action_mode() == "guide":
        raise ToolException(
            f"{tool} acts on the bench and this turn only explains: describe the step instead "
            "of running it.",
            code=ToolErrorCode.UNAUTHORIZED,
        )


# --------------------------------------------------------------------------- arguments


def _checked_body(payload: dict[str, Any]) -> BenchSessionIn:
    """The session service's own request, validated; a refusal names field paths only."""
    from solus_api.livebench.bench_router import BenchSessionIn  # it imports the service

    try:
        return BenchSessionIn.model_validate(payload)
    except ValidationError as exc:
        paths = {".".join(str(step) for step in error["loc"]) for error in exc.errors()}
        named = ", ".join(sorted(paths - {""})[:8]) or "the arguments"
        raise _bad_args(f"Not valid: {single_line(named, _MESSAGE)}.") from None


def _source_body(source: Mapping[str, Any]) -> BenchSessionIn:
    """A simulated source as the session service takes it. The provider must be one of the
    bench's sim-mode providers and every option key on the allow-list; the checked provider is
    written last, so nothing in `options` can replace it."""
    from solus_api.livebench.bench_router import _SIM_PROVIDERS

    provider, options = source["provider"], source.get("options") or {}
    if provider not in _SIM_PROVIDERS:
        raise _bad_args(
            f"source takes one of: {', '.join(sorted(_SIM_PROVIDERS))}. Hardware starts by "
            "robot_id or part_ids."
        )
    if set(options) - OPTION_KEYS:
        raise _bad_args(f"source.options takes only: {', '.join(sorted(OPTION_KEYS))}.")
    return _checked_body({"mode": "sim", "config": {**options, "provider": provider}})


def _session_body(args: Mapping[str, Any]) -> BenchSessionIn:
    """What a start asks the session service for: exactly one of a robot, picked parts and a
    simulated source."""
    if sum(key in args for key in ("robot_id", "part_ids", "source")) != 1:
        raise _bad_args(ONE_SUBJECT)
    if "source" in args:
        return _source_body(args["source"])
    config = (
        {"provider": "robot", "robot_entity_id": args["robot_id"]}
        if "robot_id" in args
        else {"provider": "parts", "part_ids": args["part_ids"]}
    )
    return _checked_body({"mode": "real", "config": config})


# --------------------------------------------------------------------------- what is answered


def _subject_value(record: BenchSessionOut) -> dict[str, Any] | None:
    subject = record.subject
    if subject is None:
        return None
    return {
        "kind": subject.kind,
        "root_id": str(subject.root_id) if subject.root_id is not None else None,
        "name": _capped_line(subject.name),
    }


def _listed_parts(record: BenchSessionOut) -> list[uuid.UUID]:
    """The parts a session names, each once: a lone part itself, the picked parts, then every
    part that resolved."""
    subject = record.subject
    if subject is None:
        return list(record.part_ids)
    lone = [subject.root_id] if subject.kind == "part" and subject.root_id is not None else []
    return list(dict.fromkeys([*lone, *subject.part_ids, *record.part_ids]))


async def _part_names(
    session: AsyncSession, scope: GraphReadScope, part_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, str | None]:
    """Each part's name as the member may read it, one line; a part they may not see, or that
    is gone, has no entry."""
    wanted = list(dict.fromkeys(part_ids))
    if not wanted:
        return {}
    rows = await session.execute(
        select(GraphEntity.id, GraphEntity.name).where(
            scope.entity_predicate(),
            GraphEntity.id.in_(wanted),
            GraphEntity.deleted_at.is_(None),
        )
    )
    return {entity_id: _capped_line(name) for entity_id, name in rows}


def _started_value(
    started: StartedSession, names: Mapping[uuid.UUID, str | None]
) -> dict[str, Any]:
    record = started.record
    return _fitted(
        {
            "session_id": str(record.id),
            "attached": started.attached,
            "subject": _subject_value(record),
            "parts": [{"id": str(part), "name": names.get(part)} for part in _listed_parts(record)],
            "restarted": [single_line(ref, _REF) for ref in started.restarted],
        },
        "parts",
    )


def _check_summary(part: PartCheck) -> dict[str, Any]:
    """What one part is held against now: its references counted by source, how many of them a
    rule compares the reading with (`judged`; a listed bound no rule reads is not checked), and
    how many needs of its rules are unmet."""
    counted = Counter(
        reference.source if reference.source in _SOURCES else "other"
        for reference in part.references
    )
    return {
        "references": {
            source: counted[source] for source in (*_SOURCES, "other") if counted[source]
        },
        "judged": sum(1 for reference in part.references if reference.judged),
        "unmet": len(part.unmet),
    }


def _run_value(run: RunSummary) -> dict[str, Any]:
    subject = run.subject
    return {
        "run_id": str(run.id),
        "name": _capped_line(run.name, 120),
        "status": run.status,
        "started_at": run.started_at.isoformat(),
        "ended_at": run.ended_at.isoformat() if run.ended_at is not None else None,
        "session_ids": [str(session_id) for session_id in run.session_ids],
        "subject": None
        if subject is None
        else {
            "kind": subject.kind,
            "root_id": str(subject.root_id) if subject.root_id is not None else None,
            "source": subject.source,
            "parts": len(subject.part_ids),
        },
        "packets": run.packet_count,
    }


def _still_active(deps: BenchDeps, project_id: uuid.UUID, session_id: uuid.UUID) -> bool:
    try:
        return deps.manager.get(project_id, session_id).status == "active"
    except SessionNotFoundError:
        return False


def _run_to_save(
    deps: BenchDeps, project_id: uuid.UUID, record: BenchSessionOut
) -> uuid.UUID | None:
    """The running recording to stop before `record`'s session is: the one that names it, when
    it is that run's last active session. Stopped first, the run is saved `completed`; left to
    the capture, it would end `interrupted`. `record` is the session as the caller reads it
    (`visible_session`): a run hidden from them is not named on it, so it is never stopped
    here and is left to its capture."""
    recording, captures = record.recording, deps.captures
    if recording is None or captures is None or record.status != "active":
        return None
    capture = captures.active.get(recording.run_id)
    if capture is None:
        return None
    others = capture.session_ids - {record.id}
    if any(_still_active(deps, project_id, other) for other in others):
        return None
    return recording.run_id


# --------------------------------------------------------------------------- the tools


class _BenchTool(_HardwareRead):
    """One bench session tool, bound to a project, the member asking and the bench's services
    (`deps`). `acting` is the one way any of its entry points reads or writes."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        deps: BenchDeps,
    ) -> None:
        super().__init__(sessions, project_id, user_id, deps.local)
        self.deps = deps

    @asynccontextmanager
    async def acting(self) -> AsyncIterator[tuple[AsyncSession, BenchActor]]:
        """The tool's own database session and the member as a `sol` actor (their user and
        team read here), with the member's read scope bound for the block."""
        async with self.sessions() as session:
            user = await session.get(User, self.user_id)
            project = await session.get(Project, self.project_id)
            if user is None or project is None:
                raise ToolException(PROJECT_GONE, code=ToolErrorCode.NOT_FOUND)
            actor = BenchActor(
                project_id=self.project_id, team_id=project.team_id, user=user, via="sol"
            )
            with bind_scope(self.scope()):
                yield session, actor

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError


class ListSessions(_BenchTool):
    name = LIST_SESSIONS
    description = (
        "The bench sessions you may see, newest first: what each is of (a robot, picked parts, "
        "one part, a scene, a recording), its parts by name, how many packets arrived and how "
        "many resolved to no part, whether it is the person's own (mine), how it was started "
        "and the recording that names it. Each part carries a check summary: its references "
        "(bounds it is held against) by source (config, definition, scene, sim, measured, "
        "learned, derived), how many a rule judges (judged) and its unmet needs. An unjudged "
        "reference is not checked yet."
    )
    params: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {"status": {"enum": ["active", "ended"]}},
        "additionalProperties": False,
    }

    def working(self, args: dict[str, Any]) -> str:
        return "Looking at the bench sessions"

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        async with self.acting() as (session, _):
            records = await visible_sessions(
                self.deps, session, self.project_id, self.user_id, status=args.get("status")
            )
            hidden = await self.scope().hidden_ids(session)
            shown = [part for record in records for part in _listed_parts(record)[:_ROW_PARTS]]
            names = await _part_names(session, self.scope(), shown)
        rows = [self._row(record, names, hidden) for record in reversed(records)]
        return _fitted({"sessions": rows}, "sessions")

    def _row(
        self,
        record: BenchSessionOut,
        names: Mapping[uuid.UUID, str | None],
        hidden: frozenset[uuid.UUID],
    ) -> dict[str, Any]:
        parts, checked, recording = _listed_parts(record), self._checked(record.id, hidden), None
        if record.recording is not None:
            recording = {
                "run_id": str(record.recording.run_id),
                "started_at": record.recording.started_at.isoformat(),
            }
        return {
            "session_id": str(record.id),
            "status": record.status,
            "mode": record.mode,
            "subject": _subject_value(record),
            **({} if record.subject is not None else {"label": _capped_line(record.label)}),
            "parts": [
                {"id": str(part), "name": names.get(part), "checks": checked.get(part)}
                for part in parts[:_ROW_PARTS]
            ],
            "parts_more": max(0, len(parts) - _ROW_PARTS),
            "counts": dict(record.counts),
            "mine": record.mine,
            "started_via": record.started_via,
            "recording": recording,
        }

    def _checked(
        self, session_id: uuid.UUID, hidden: frozenset[uuid.UUID]
    ) -> dict[uuid.UUID, dict[str, Any]]:
        """The session's latest check summary per part the member may see; none before its
        first assessment."""
        try:
            stored = self.deps.manager.checks(self.project_id, session_id)
        except SessionNotFoundError:  # it left the ended ring while this list was read
            return {}
        if not isinstance(stored, SessionChecks):
            return {}
        return {part.part_id: _check_summary(part) for part in visible_checks(stored, hidden).parts}


class StartSession(_BenchTool):
    name = START_SESSION
    description = (
        "Start listening to hardware on the bench: a whole robot (robot_id), some of its parts "
        "or one part on its own (part_ids), or a simulated or recorded source (source). It only "
        "listens: nothing is written, flashed or moved. Picking parts of a robot the person "
        "already streams attaches to that connection instead of opening another (attached). A "
        "running board is restarted only after the person approves it on a card, so a start "
        "that would restart one waits for them. Answers the session, what it is of, its parts "
        "and the boards it restarted."
    )
    params: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "robot_id": _UUID,
            "part_ids": {"type": "array", "items": _UUID, "minItems": 1, "maxItems": 64},
            "source": _SOURCE,
        },
        "additionalProperties": False,
    }
    #: SOL continues after the person decides the restart card (its result, or "Not now").
    card_resumes: ClassVar[bool] = True
    #: A PARKED call's arguments: the model's, plus Solus's own mark that the person was asked,
    #: the boards the card showed and the subject it named. The model schema admits none of the
    #: three, so a model can never send them.
    stored_params: ClassVar[dict[str, Any]] = {
        **params,
        "properties": {
            **params["properties"],
            "restart_approved": {"const": True},
            "restart_refs": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 256},
                "minItems": 1,
                "maxItems": 64,
            },
            "shown_subject": {"type": "string", "minLength": 1, "maxLength": 160},
        },
        "required": ["restart_approved", "restart_refs", "shown_subject"],
    }

    def working(self, args: dict[str, Any]) -> str:
        return "Starting a bench session"

    async def _planned(self, args: Mapping[str, Any]) -> RestartPlan:
        """What this start would restart, read as the member; nothing is opened."""
        body = _session_body(args)
        async with self.acting() as (session, actor):
            return await planned_restart(self.deps, session, actor, body)

    async def needs_confirmation(self, args: dict[str, Any]) -> bool:
        """Card the start only when opening would restart a running board. A start the service
        refuses (a subject that is hidden, another project's or split; a device not found) is
        no card: the run gives the typed refusal, and it opens with `restart="refuse"`, so
        nothing restarts on that path. Anything else that fails here is a card (fail closed)."""
        try:
            return bool((await self._planned(args)).refs)
        except APIError as exc:
            logger.info("bench start not carded, the run refuses it: code=%s", exc.code)
            return False

    async def stored_args(self, args: dict[str, Any]) -> dict[str, Any]:
        """Runs only for a call that parks: the boards and the subject the card shows, read now
        as the member. A refusal parks nothing; neither does a start that restarts nothing (a
        hook that timed out), so no card ever asks to restart a board it cannot name."""
        try:
            plan = await self._planned(args)
        except APIError as exc:
            raise _refused(exc) from None
        if not plan.refs:
            raise ToolException(NOTHING_RESTARTS, code=ToolErrorCode.UNAVAILABLE, retryable=True)
        return {
            **args,
            "restart_approved": True,
            "restart_refs": list(plan.refs),
            "shown_subject": single_line(plan.subject_name, _REF) or "hardware",
        }

    async def preview(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        """One row per board the card names, from the stored arguments alone."""
        async with self.acting():
            return [
                {"label": chip(ref, _REF), "before": "running", "after": "restarts"}
                for ref in args.get("restart_refs", ())
            ]

    def card(self, stored: dict[str, Any]) -> Card:
        subject = chip(stored["shown_subject"], 60)
        boards = ", ".join(chip(ref, 140) for ref in stored["restart_refs"])
        return Card(
            **fitted(
                {
                    "kind": "approval",
                    "title": "Approve: restart the board to listen",
                    "body": f"Listening to {subject} restarts: {boards}.",
                    "more": (
                        "Opening a running board's port resets it, so its program starts over; "
                        "listening itself changes nothing."
                    ),
                    "primary": "Restart and listen",
                    "secondary": "Not now",
                    "receipt": f"Started a session on {subject}",
                }
            )
        )

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        _refuse_guide(self.name)
        body = _session_body(args)
        approved = args.get("restart_approved") is True
        async with self.acting() as (session, actor):
            try:
                started = await open_bench_session(
                    self.deps,
                    session,
                    actor,
                    body,
                    restart="approved" if approved else "refuse",
                    approved_refs=frozenset(args.get("restart_refs", ())),
                )
            except APIError as exc:
                raise _refused(exc) from None
            await session.commit()
            names = await _part_names(session, self.scope(), _listed_parts(started.record))
        return _started_value(started, names)


class StopSession(_BenchTool):
    name = STOP_SESSION
    description = (
        "Stop one bench session. When it is the last active session of a running recording, "
        "the recording is stopped first, so the run is saved complete; the answer then names "
        "it (run_saved). Stopping ends the listening; a hardware routine running in the session "
        "stops with it and the arm holds where it is."
    )
    params: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {"session_id": _UUID},
        "required": ["session_id"],
        "additionalProperties": False,
    }

    def working(self, args: dict[str, Any]) -> str:
        return "Stopping the bench session"

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        _refuse_guide(self.name)
        session_id = uuid.UUID(args["session_id"])
        async with self.acting() as (session, actor):
            try:
                shown = await visible_session(
                    self.deps, session, self.project_id, self.user_id, session_id
                )
                run_id = _run_to_save(self.deps, self.project_id, shown)
                if run_id is not None:
                    await stop_recording(self.deps, session, actor, run_id=run_id)
                    await session.commit()  # the run is saved before its session ends
                stopped = await close_bench_session(self.deps, session, actor, session_id)
            except APIError as exc:
                raise _refused(exc) from None
            await session.commit()
        value = {
            "session_id": str(stopped.id),
            "status": stopped.status,
            "subject": _subject_value(stopped),
        }
        return value if run_id is None else {**value, "run_saved": str(run_id)}


class RecordRun(_BenchTool):
    name = RECORD
    description = (
        "Start or stop a recording of the bench. One recording covers every session of the "
        "person on the bench (up to four): start with no session_ids records all of their own "
        "active sessions, never a teammate's. Stop with no run_id stops their one running "
        "recording. A recording is what bench.list_runs, bench.compare_runs and "
        "bench.set_baseline work from, so record before asking how a run compares or what a "
        "part's normal range is. Recording only listens."
    )
    params: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "action": {"enum": ["start", "stop"]},
            "session_ids": {
                "type": "array",
                "items": _UUID,
                "minItems": 1,
                "maxItems": MAX_RUN_SESSIONS,
            },
            "name": {"type": "string", "minLength": 1, "maxLength": 120},
            "run_id": _UUID,
        },
        "required": ["action"],
        "additionalProperties": False,
    }

    def working(self, args: dict[str, Any]) -> str:
        return "Stopping the recording" if args.get("action") == "stop" else "Starting a recording"

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        _refuse_guide(self.name)
        act = self._stop if args["action"] == "stop" else self._start
        async with self.acting() as (session, actor):
            try:
                run = await act(session, actor, args)
            except APIError as exc:
                raise _refused(exc) from None
            await session.commit()
            # the summary as the member may read it: a part hidden from them is not counted
            hidden = await self.scope().hidden_ids(session)
        return _run_value(summary_without_hidden(run, hidden))

    async def _start(
        self, session: AsyncSession, actor: BenchActor, args: Mapping[str, Any]
    ) -> RunSummary:
        named = [uuid.UUID(session_id) for session_id in args.get("session_ids", ())]
        name = single_line(args.get("name", ""), 120) or f"Session {utcnow():%Y-%m-%d %H:%M}"
        return await start_recording(
            self.deps, session, actor, named or await self._own_sessions(session), name
        )

    async def _own_sessions(self, session: AsyncSession) -> list[uuid.UUID]:
        """The member's own active sessions, oldest first, at most what one run records. A
        session that is not theirs is never among them, whether or not they may see it."""
        shown = await visible_sessions(
            self.deps, session, self.project_id, self.user_id, status="active"
        )
        own = [record.id for record in shown if record.mine and record.status == "active"]
        if not own:
            raise ToolException(NO_OWN_SESSION, code=ToolErrorCode.NOT_FOUND)
        return own[:MAX_RUN_SESSIONS]

    async def _stop(
        self, session: AsyncSession, actor: BenchActor, args: Mapping[str, Any]
    ) -> RunSummary:
        run_id = uuid.UUID(args["run_id"]) if "run_id" in args else self._own_run()
        return await stop_recording(self.deps, session, actor, run_id=run_id)

    def _own_run(self) -> uuid.UUID:
        """The member's one running recording in this project; refused with none or several."""
        captures = self.deps.captures
        if captures is None:
            raise ToolException(RECORDER_ABSENT, code=ToolErrorCode.UNAVAILABLE)
        running = [
            capture.info.id
            for capture in tuple(captures.active.values())
            if (capture.project_id, capture.user_id) == (self.project_id, self.user_id)
            and capture.info.status == "running"
        ]
        if not running:
            raise ToolException(NO_OWN_RUN, code=ToolErrorCode.NOT_FOUND)
        if len(running) > 1:
            raise _bad_args(SEVERAL_RUNS)
        return running[0]


_TOOLS: Final = (ListSessions, StartSession, StopSession, RecordRun)


def register_bench_session_tools(
    registry: ToolRegistry,
    sessions: async_sessionmaker[AsyncSession],
    project_id: uuid.UUID,
    *,
    user_id: uuid.UUID,
    deps: BenchDeps,
) -> None:
    """The four session tools, as `user_id` in `project_id`, over the bench's services. Building
    them calls nothing on the local runner."""
    for tool in _TOOLS:
        registry.register(tool(sessions, project_id, user_id, deps))


__all__ = [
    "NOTHING_RESTARTS",
    "OPTION_KEYS",
    "RESTART_NEEDS_APPROVAL",
    "ListSessions",
    "RecordRun",
    "StartSession",
    "StopSession",
    "register_bench_session_tools",
]
