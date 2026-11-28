"""SOLUSDEV-330 P1-15 — SOL's bench run tools (docs/api/bench-tools.md §6 and §7).

Four bounded reads over the recorded runs, each as the requesting member:

- `bench.list_runs` — the runs the member may see, newest first, by subject, with the cursor.
- `bench.open_run` — one run: its summary, or with `part_ids` a window of those parts' signals
  (`RunSignalReader`), fitted to `OPEN_RUN_CAP`.
- `bench.compare_runs` — `run_compare_service.compare_run_pair`, the compare route's own service.
- `bench.what_changed` — `run_changes.snapshot_changes` between two runs, named by id or by a
  subject and two times.

Every handler opens its own database session and binds the member's read scope first (the
store's reads go through `current_scope`, and an unbound scope hides nothing). A run of hardware
a teammate keeps out of the graph, or of another project, is `not_found` like an unknown id, and
is never listed. A manifest is read through the routes' own loader
(`run_visibility.load_visible`), which drops the parts, snapshots, findings and packets of
hardware hidden from the member before anything reads it; a listed run counts only the parts
the member may see. Names reach the model as one-line printable JSON
values; each tool says what it is doing in Solus's own words (`working`). Every answer is rows
(`read_tool.bounded_read_tool`); what a cap leaves out is counted, never cut.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import chain, zip_longest
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import select

from solus_api.agent.cards import single_line
from solus_api.agent.tools.bench_run_texts import (
    CHANGED_TEXT,
    CHECKING_LINE,
    COMPARE_TEXT,
    COMPARING_LINE,
    LIST_TEXT,
    LISTING_LINE,
    OPEN_TEXT,
    OPENING_LINE,
    WorkingRead,
)
from solus_api.agent.tools.bench_tool_types import (
    COMPARE_RUNS,
    LIST_RUNS,
    OPEN_RUN,
    WHAT_CHANGED,
)
from solus_api.agent.tools.hardware_onboarding import _tool_refusal
from solus_api.agent.tools.read_tool import (
    MAX_ROWS,
    RESULT_CAP,
    ReadHandler,
    ReadResult,
    _row_text,
    _wire_length,
    bounded_read_tool,
    int_arg,
    uuid_arg,
)
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope, current_scope
from solus_api.livebench.runs import run_visibility, store
from solus_api.livebench.runs.models import RunFinding, RunManifest, RunSummary
from solus_api.livebench.runs.recording_types import RunWriteUp
from solus_api.livebench.runs.run_changes import snapshot_changes
from solus_api.livebench.runs.run_compare_service import compare_run_pair
from solus_api.livebench.runs.run_signal_reader import RecordedRunReader, segment_fetcher
from solus_api.livebench.runs.run_signal_types import RunSignalSeries, SignalWindow
from solus_api.livebench.runs.write_up_plan import shown_write_up
from solus_api.models import GraphEntity, User

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from solus_api.agent.tools.registry import ToolRegistry
    from solus_api.livebench.bench_subject_types import BenchDeps
    from solus_api.storage import ArtifactStore

logger = logging.getLogger("solus.agent.tools.bench_run_tools")

#: `bench.open_run`'s result cap on the wire, characters.
OPEN_RUN_CAP: Final = 6_000
#: Buckets a series of a window holds at most, by default, and at least once fitted.
MAX_POINTS: Final = 200
DEFAULT_POINTS: Final = 100
MIN_POINTS: Final = 10
#: What a run's summary names at most.
SHOWN_FINDINGS: Final = 16
SHOWN_PARTS: Final = 16
#: How far `bench.what_changed` looks for the run at or before a time: pages of the subject's
#: runs, newest first.
WHAT_CHANGED_PAGES: Final = 4
WHAT_CHANGED_PAGE_SIZE: Final = 50
_SEARCHED: Final = WHAT_CHANGED_PAGES * WHAT_CHANGED_PAGE_SIZE
#: The first row of an answer is its head, so an answer holds one item row fewer than the rows.
_ITEM_ROWS: Final = MAX_ROWS - 1
_LIST_DEFAULT: Final = 10
_NAME: Final = 120
_PART_NAME: Final = 80
_MESSAGE: Final = 300
_FINDING_SUBJECTS: Final = 8
#: The keys whose values are names, with the most characters each keeps (the models' bounds,
#: a part's name excepted); every other text value is made one line uncut.
_NAMED: Final = {"name": _PART_NAME, "device_id": 512, "signal": 128, "unit": 32}
_EMPTY: Final = _wire_length("")
_NEWLINE: Final = _wire_length("\n") - _EMPTY

_UUID: Final = {
    "type": "string",
    "format": "uuid",
    "pattern": "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
}
_TIME: Final = {"type": "string", "minLength": 1, "maxLength": 64}
_UUIDS: Final = {"type": "array", "items": _UUID, "minItems": 1, "maxItems": 64}
_LIST_PARAMS: Final = {
    "type": "object",
    "properties": {
        "subject_id": {**_UUID, "description": "A robot or part: keep the runs of it."},
        "limit": {"type": "integer", "minimum": 1, "maximum": _ITEM_ROWS},
        "cursor": {**_UUID, "description": "The next_cursor of the previous page."},
    },
    "additionalProperties": False,
}
_OPEN_PARAMS: Final = {
    "type": "object",
    "properties": {
        "run_id": _UUID,
        "part_ids": {**_UUIDS, "description": "The parts whose signals to read."},
        "signals": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 128},
            "minItems": 1,
            "maxItems": 64,
        },
        "from_ms": {"type": "integer", "minimum": 0},
        "to_ms": {"type": "integer", "minimum": 0},
        "points": {"type": "integer", "minimum": 1, "maximum": MAX_POINTS},
    },
    "required": ["run_id"],
    "additionalProperties": False,
}
_COMPARE_PARAMS: Final = {
    "type": "object",
    "properties": {"baseline_id": _UUID, "candidate_id": _UUID, "sim_result_id": _UUID},
    "required": ["baseline_id", "candidate_id"],
    "additionalProperties": False,
}
_CHANGED_PARAMS: Final = {
    "type": "object",
    "properties": {
        "run_id": _UUID,
        "other_run_id": _UUID,
        "subject_id": _UUID,
        "from": _TIME,
        "to": _TIME,
    },
    "additionalProperties": False,
}
_RUN_FORM: Final = frozenset({"run_id", "other_run_id"})
_TIME_FORM: Final = frozenset({"subject_id", "from", "to"})
_ONE_FORM: Final = "Give either run_id and other_run_id, or subject_id, from and to."
_WINDOW_ONLY: Final = ("signals", "from_ms", "to_ms")
#: A comparison's lists, in the answer's order, and the key each item's row carries.
_COMPARED: Final = (
    ("config_changes", "config_change"),
    ("divergences", "divergence"),
    ("finding_deltas", "finding_delta"),
    ("clamp_attributions", "clamp"),
    ("insufficient", "insufficient"),
)
#: What changed, in the answer's order; `not_recorded` follows the lists that changed.
_CHANGES: Final = (
    "revisions",
    "config_versions",
    "cad_revisions",
    "code_sites",
    "device_ids",
    "parts_added",
    "parts_removed",
    "entity_revisions",
)

type _Row = Mapping[str, Any]


# --------------------------------------------------------------------------- arguments


def _bad_run_args(message: str) -> ToolException:
    return ToolException(message, code=ToolErrorCode.INVALID_ARGS)


def _optional_uuid(args: Mapping[str, Any], key: str) -> uuid.UUID | None:
    return uuid_arg(args, key) if args.get(key) is not None else None


def _uuid_list(args: Mapping[str, Any], key: str) -> tuple[uuid.UUID, ...]:
    try:
        return tuple(uuid.UUID(str(value)) for value in args.get(key) or ())
    except ValueError:
        raise _bad_run_args(f"{key} must be UUIDs") from None


def _utc_aware(at: datetime) -> datetime:
    """`at`, read as UTC when it states no offset."""
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)


def _time_arg(args: Mapping[str, Any], key: str) -> datetime:
    """An ISO 8601 time; one without an offset reads as UTC."""
    try:
        return _utc_aware(datetime.fromisoformat(str(args[key])))
    except ValueError:
        raise _bad_run_args(f"{key} must be an ISO 8601 time") from None


@dataclass(frozen=True)
class _WindowAsk:
    """What `bench.open_run` was asked to read of a run's signals."""

    part_ids: tuple[uuid.UUID, ...]
    signals: tuple[str, ...] | None
    from_ms: int | None
    to_ms: int | None
    points: int


def _window_ask(args: Mapping[str, Any]) -> _WindowAsk | None:
    """The window `args` ask for; None without `part_ids` (the summary is asked for)."""
    points = args.get("points", DEFAULT_POINTS)
    if not isinstance(points, int) or not 1 <= points <= MAX_POINTS:
        raise _bad_run_args(f"points is 1 to {MAX_POINTS}")
    if not args.get("part_ids"):
        if any(key in args for key in _WINDOW_ONLY):
            raise _bad_run_args("signals, from_ms and to_ms read a window: give part_ids too")
        return None
    from_ms, to_ms = args.get("from_ms"), args.get("to_ms")
    if from_ms is not None and to_ms is not None and to_ms < from_ms:
        raise _bad_run_args("to_ms is before from_ms")
    signals = args.get("signals")
    return _WindowAsk(
        _uuid_list(args, "part_ids"),
        tuple(str(name) for name in signals) if signals else None,
        from_ms,
        to_ms,
        points,
    )


@dataclass(frozen=True)
class _TimesAsk:
    """`bench.what_changed` by a subject and two times, the `from` side first."""

    subject_id: uuid.UUID
    times: tuple[datetime, datetime]


def _changed_ask(args: Mapping[str, Any]) -> tuple[uuid.UUID, uuid.UUID] | _TimesAsk:
    """`bench.what_changed`'s one argument form: two runs, or a subject and two times."""
    given = frozenset(args) & (_RUN_FORM | _TIME_FORM)
    if given == _RUN_FORM:
        return uuid_arg(args, "run_id"), uuid_arg(args, "other_run_id")
    if given == _TIME_FORM:
        times = (_time_arg(args, "from"), _time_arg(args, "to"))
        return _TimesAsk(uuid_arg(args, "subject_id"), times)
    raise _bad_run_args(_ONE_FORM)


# --------------------------------------------------------------------------- what is answered


def _run_line(value: object, cap: int = _PART_NAME) -> str:
    return single_line(value, cap)


def _row_size(row: _Row) -> int:
    """What one row adds to the result on the wire (the encoding escapes each character alone,
    so the sizes add up)."""
    return _wire_length(_row_text(row)) - _EMPTY


def _fitted_rows(head: Callable[[int], _Row], rows: Sequence[_Row], cap: int) -> list[_Row]:
    """`head(shown)` then the first `shown` of `rows`, as many as fit `cap` on the wire and the
    row bound. The head counts what was left out, so nothing is cut silently."""
    sizes = [_row_size(row) for row in rows[:_ITEM_ROWS]]
    shown = len(sizes)
    while shown and _EMPTY + sum(sizes[:shown]) + _NEWLINE * shown + _row_size(head(shown)) > cap:
        shown -= 1
    return [head(shown), *rows[:shown]]


def _run_row(info: store.RunRead) -> dict[str, Any]:
    subject = store.run_subject(info)
    return {
        "run_id": str(info.id),
        "name": _run_line(info.name, _NAME),
        "status": info.status,
        "origin": info.origin,
        "started_at": info.started_at.isoformat(),
        "ended_at": info.ended_at.isoformat() if info.ended_at is not None else None,
        "subject": {
            "kind": subject.kind,
            "root_id": str(subject.root_id) if subject.root_id is not None else None,
            "source": subject.source,
            "parts": len(subject.part_ids),
        },
        "packets": info.packet_count,
        "drops": info.drop_count,
        "baseline": info.baseline,
        "pinned": info.pinned,
    }


def _brief(info: RunSummary) -> dict[str, Any]:
    return {
        "run_id": str(info.id),
        "name": _run_line(info.name, _NAME),
        "started_at": info.started_at.isoformat(),
        "status": info.status,
    }


def _finding_value(finding: RunFinding) -> dict[str, Any]:
    return {
        "rule_id": _run_line(finding.rule_id, 128),
        "severity": finding.severity,
        "count": finding.count,
        "subjects": [str(subject) for subject in finding.subjects[:_FINDING_SUBJECTS]],
        "first_seen": finding.first_seen.isoformat(),
        "last_seen": finding.last_seen.isoformat(),
    }


def _what_happened(
    entity: GraphEntity, manifest: RunManifest, hidden: frozenset[uuid.UUID], mode: str | None
) -> list[str]:
    """The write-up's what_happened lines as `shown_write_up` shows them the member, in their
    SOL `mode` (review S5.2), at most 8."""
    try:
        held = RunWriteUp.model_validate(entity.attrs.get("write_up"))
    except ValueError:
        return []
    findings = frozenset(finding.finding_id for finding in manifest.findings)
    shown = shown_write_up(
        held, hidden=hidden, findings=findings, compared_readable=False, sol_mode=mode
    )
    return [_run_line(line["text"], _MESSAGE) for line in shown["blocks"]["what_happened"][:8]]


def _summary_rows(
    info: store.RunRead,
    manifest: RunManifest,
    lines: Sequence[str],
    recording: Mapping[str, Any] | None = None,
) -> list[_Row]:
    """A run's summary: what it is of, its counts, the baseline flag, its parts by name (as many
    as fit the head alone), recorded_count, a converted run's `recording` block (shrunk first),
    the write-up's lines and newest findings; no samples."""
    run = _run_row(info)
    subject = {key: value for key, value in run["subject"].items() if key != "parts"}
    parts = [
        _flat_names({"id": str(part.entity_id), "name": part.name, "device_id": part.device_id})
        for part in manifest.parts[:SHOWN_PARTS]
    ]
    newest = sorted(manifest.findings, key=lambda f: (f.last_seen, f.rule_id), reverse=True)
    rows = [{"finding": _finding_value(found)} for found in newest[:SHOWN_FINDINGS]]
    named = len(parts)
    held: dict[str, Any] = {}  # the `recording` block, fitted below

    def head(shown: int) -> _Row:
        return {
            **run,
            "subject": subject,
            "truncated": info.status == "truncated",
            "findings": len(newest),
            "findings_more": len(newest) - shown,
            "parts_more": len(manifest.parts) - named,
            "parts": parts[:named],
            "recorded_count": info.recorded_count,
            **held,
            "what_happened": list(lines),
        }

    if recording is not None:  # its channels give way before any part or finding row does
        from solus_api.agent.tools.bench_recording_rows import fitted_recording  # imports us

        held = {"recording": fitted_recording(recording, head, rows)}
    while named and _EMPTY + _row_size(head(0)) > OPEN_RUN_CAP:
        named -= 1
    return _fitted_rows(head, rows, OPEN_RUN_CAP)


def _series_row(series: RunSignalSeries, names: Mapping[uuid.UUID, str]) -> _Row:
    part = names.get(series.part_id) if series.part_id is not None else None
    named = {"device_id": series.device_id, "signal": series.signal, "unit": series.unit}
    return {
        "part": _run_line(part) if part is not None else None,
        "part_id": str(series.part_id) if series.part_id is not None else None,
        **_flat_names(named),
        "t_ms": series.t_ms,
        "lo": series.lo,
        "hi": series.hi,
    }


def _window_rows(
    info: RunSummary, window: SignalWindow | None, names: Mapping[uuid.UUID, str]
) -> list[_Row]:
    """A window's series as rows, as many as fit, after a head that counts the rest."""
    rows = [_series_row(series, names) for series in window.series] if window else []
    span = window.model_dump(exclude={"series"}) if window else {}

    def head(shown: int) -> _Row:
        return {**_brief(info), **span, "series": len(rows), "more": len(rows) - shown}

    return _fitted_rows(head, rows, OPEN_RUN_CAP)


def _point_steps(points: int) -> Iterator[int]:
    """`points`, then halved, down to `MIN_POINTS`: a coarser window fits more series."""
    yield points
    while points > MIN_POINTS:
        points = max(MIN_POINTS, points // 2)
        yield points


def _comparison_rows(result: Mapping[str, Any]) -> list[_Row]:
    """A comparison as rows: its evidence, then each list's items taken in turn, so one long list
    never hides the others; the head counts each list and what was left out."""
    lists = {key: _flat_names(list(result.get(key) or ())) for key, _ in _COMPARED}
    turns = zip_longest(*([(key, {tag: item}) for item in lists[key]] for key, tag in _COMPARED))
    tagged = [pair for pair in chain.from_iterable(turns) if pair is not None]
    evidence = result.get("evidence")
    lead: list[_Row] = [{"evidence": _flat_names(evidence)}] if evidence else []

    def head(shown: int) -> _Row:
        seen = Counter(key for key, _ in tagged[: max(0, shown - len(lead))])
        left = {key: len(items) - seen[key] for key, items in lists.items()}
        return {
            "expected_source": result.get("expected_source"),
            "source_snapshots_changed": result.get("source_snapshots_changed"),
            "counts": {key: len(items) for key, items in lists.items()},
            "left_out": {**left, "evidence": len(lead) - min(shown, len(lead))},
        }

    return _fitted_rows(head, [*lead, *(row for _, row in tagged)], RESULT_CAP)


def _flat_names(value: Any, cap: int | None = None) -> Any:
    """A copy of `value` with every text in it one printable line: a name (`_NAMED`) capped at
    its bound, any other text (a device id before and after, a revision, a data key) uncut."""
    if isinstance(value, str):
        return _run_line(value, len(value) if cap is None else cap)
    if isinstance(value, Mapping):
        return {key: _flat_names(item, _NAMED.get(key)) for key, item in value.items()}
    if isinstance(value, list):
        return [_flat_names(item) for item in value]
    return value


def _change_rows(
    before: RunSummary, after: RunSummary, changes: Mapping[str, Any], *, stopped: bool
) -> list[_Row]:
    """What changed as rows: each list that changed, then what was not recorded, then how much
    both runs recorded the same. The head counts every list, so one that does not fit is still
    named, with how many it holds, and says when the search for the runs stopped at its bound."""
    searched = {"searched": f"the {_SEARCHED} newest sessions of this subject"} if stopped else {}
    lists = [(key, changes[key]) for key in (*_CHANGES, "not_recorded")]
    rows: list[_Row] = [
        *({key: _flat_names(held)} for key, held in lists if held["items"]),
        {"unchanged": changes["unchanged"]},
    ]
    counts = {key: len(held["items"]) + held["more"] for key, held in lists}

    def head(shown: int) -> _Row:
        return {
            "before": _brief(before),
            "after": _brief(after),
            "counts": counts,
            "left_out": [key for row in rows[shown:] for key in row],
            **searched,
        }

    return _fitted_rows(head, rows, RESULT_CAP)


def _no_run_note(at: datetime, stopped: bool) -> str:
    note = f"no session recorded before {at.isoformat()}"
    if stopped:
        return f"{note}: the search stopped at the {_SEARCHED} newest sessions of this subject"
    return note


def _started(row: GraphEntity) -> datetime:
    return _utc_aware(store.summary(row).started_at)


def _latest_at(
    found: Sequence[GraphEntity | None], rows: Sequence[GraphEntity], times: Sequence[datetime]
) -> list[GraphEntity | None]:
    """`found` with each time set to the run of `found` and `rows` that started latest at or
    before it. The store pages by filing, not by start (an import is filed now with its
    manifest's start), so a later page can hold a later start. A tie keeps the held run, the
    newer filed. A new list."""
    return [
        max(
            [run for run in (held, *rows) if run is not None and _started(run) <= time],
            key=_started,
            default=None,
        )
        for held, time in zip(found, times, strict=True)
    ]


def _run_refusal(exc: APIError) -> ToolException:
    """A run service's refusal as the model reads it: a 422 is its arguments (`robot_mismatch`,
    `validation_error`), the rest as the hardware tools type it. One line."""
    typed = _tool_refusal(exc)
    code = ToolErrorCode.INVALID_ARGS if exc.status_code == 422 else typed.code
    return ToolException(single_line(typed.message, _MESSAGE), code=code)


def _typed_refusals(handler: ReadHandler) -> ReadHandler:
    """`handler`, with a service refusal typed; a 404 stays for the read tool to answer."""

    async def read(args: dict[str, Any]) -> ReadResult:
        try:
            return await handler(args)
        except APIError as exc:
            if exc.status_code == 404:
                raise
            raise _run_refusal(exc) from None

    return read


# --------------------------------------------------------------------------- the tools


class _BenchRunReads:
    """The four reads, bound to a project, the member asking and the bench's services. Every
    read goes through `reading`."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        deps: BenchDeps,
    ) -> None:
        self.sessions, self.project_id = sessions, project_id
        self.user_id, self.deps = user_id, deps

    @property
    def artifacts(self) -> ArtifactStore:
        if self.deps.artifacts is None:
            raise APIError(503, "source_unavailable", "Run storage is not available")
        return self.deps.artifacts

    def scope(self) -> GraphReadScope:
        """The turn's bound view (its source branches), always as this member."""
        bound = current_scope(self.project_id)
        return bound if bound.viewer_id == self.user_id else replace(bound, viewer_id=self.user_id)

    @asynccontextmanager
    async def reading(self) -> AsyncIterator[AsyncSession]:
        """The read's own database session, with the member's read scope bound for the block."""
        async with self.sessions() as session:
            with bind_scope(self.scope()):
                yield session

    @property
    def ttl_seconds(self) -> int:
        return int(self.deps.settings.artifact_ttl_seconds)

    def shown(self, entity: GraphEntity) -> store.RunRead:
        """The run's summary as the routes answer it: a lost run (no capture here holds it and its
        last checkpoint is stale, `RunCaptureManager.lost`) is interrupted."""
        info = store.summary(entity)
        captures = self.deps.captures
        if captures is not None and captures.lost(info.id, info.status, entity.updated_at):
            return info.model_copy(update={"status": "interrupted"})
        return info

    async def manifest(self, session: AsyncSession, entity: GraphEntity) -> RunManifest:
        """The run's manifest without what is hidden from the member: the routes' own loader,
        called inside `reading`, which binds the member's scope."""
        return await run_visibility.load_visible(
            session, self.artifacts, entity, self.user_id, self.ttl_seconds
        )

    async def list_runs(self, args: dict[str, Any]) -> ReadResult:
        subject, cursor = _optional_uuid(args, "subject_id"), _optional_uuid(args, "cursor")
        limit = int_arg(args, "limit", default=_LIST_DEFAULT, high=_ITEM_ROWS)
        async with self.reading() as session:
            rows, next_cursor = await store.list_records(
                session, self.project_id, self.user_id, subject=subject, limit=limit, cursor=cursor
            )
            hidden = await self.scope().hidden_ids(session)
        # a run counts only the parts the member may see, as `open_run` lists them
        seen = [run_visibility.summary_without_hidden(self.shown(row), hidden) for row in rows]
        runs = [_run_row(info) for info in seen]

        def head(shown: int) -> _Row:
            # a page cut to fit goes on after the last run it shows, so no run is skipped
            more = runs[shown - 1]["run_id"] if 0 < shown < len(runs) else next_cursor
            return {"runs": shown, "next_cursor": more}

        return _fitted_rows(head, runs, RESULT_CAP)

    async def open_run(self, args: dict[str, Any]) -> ReadResult:
        run_id, ask = uuid_arg(args, "run_id"), _window_ask(args)
        async with self.reading() as session:
            entity = await store.record(session, self.project_id, run_id)
            manifest = await self.manifest(session, entity)
            if ask is not None:
                return await self.window(session, entity, manifest, ask)
            hidden = await self.scope().hidden_ids(session)
            reader = await session.get(User, self.user_id)
            from solus_api.agent.tools.bench_recording_rows import recording_block  # imports us

            recording = await recording_block(session, self.project_id, entity, manifest)
        mode = None if reader is None else reader.sol_mode
        lines = _what_happened(entity, manifest, hidden, mode)
        return _summary_rows(self.shown(entity), manifest, lines, recording)

    async def window(
        self, session: AsyncSession, entity: GraphEntity, manifest: RunManifest, ask: _WindowAsk
    ) -> list[_Row]:
        """The parts' window, read with the session of `reading`, coarsened until every series the
        row bound allows fits or the coarsest still does not; the rest are counted. A part the run
        did not record (or hidden from the member) has no series, and none at all no window."""
        info, ttl, uid = self.shown(entity), self.ttl_seconds, self.user_id
        fetch = segment_fetcher(session, self.artifacts, entity, user_id=uid, ttl_seconds=ttl)
        reader = RecordedRunReader(fetch)
        names = {part.entity_id: part.name for part in manifest.parts}
        wanted = [part for part in ask.part_ids if part in names]
        if not wanted:
            return _window_rows(info, None, names)
        rows: list[_Row] = []
        # the recording read once, each step a re-bucketing of what it read
        asked = (wanted, ask.signals, ask.from_ms, ask.to_ms)
        for window in await reader.windows(entity, manifest, asked, list(_point_steps(ask.points))):
            rows = _window_rows(info, window, names)
            # a coarser window shows no row past the row bound, so it is the cap that coarsens
            if len(rows) - 1 == min(len(window.series), _ITEM_ROWS):
                break
        return rows

    async def compare_runs(self, args: dict[str, Any]) -> ReadResult:
        baseline, candidate = uuid_arg(args, "baseline_id"), uuid_arg(args, "candidate_id")
        sim_result = _optional_uuid(args, "sim_result_id")
        artifacts, captures = self.deps.artifacts, self.deps.captures
        if artifacts is None or captures is None:
            raise APIError(503, "source_unavailable", "Run storage is not available")
        async with self.reading() as session:
            result = await compare_run_pair(
                session,
                artifacts,
                captures,
                self.project_id,
                self.user_id,
                self.ttl_seconds,
                baseline,
                candidate,
                sim_result,
            )
        return _comparison_rows(result)

    async def what_changed(self, args: dict[str, Any]) -> ReadResult:
        ask = _changed_ask(args)
        async with self.reading() as session:
            pair = await self.pair(session, ask)
            if isinstance(pair, str):
                return pair
            before = await self.manifest(session, pair[0])
            after = await self.manifest(session, pair[1])
        changes = snapshot_changes(before, after)
        return _change_rows(self.shown(pair[0]), self.shown(pair[1]), changes, stopped=pair[2])

    async def pair(
        self, session: AsyncSession, ask: tuple[uuid.UUID, uuid.UUID] | _TimesAsk
    ) -> tuple[GraphEntity, GraphEntity, bool] | str:
        """The two runs `what_changed` compares, earlier side first, and whether the search for
        them stopped at its bound; the note that answers when a time has no run."""
        if not isinstance(ask, _TimesAsk):
            return (
                await store.record(session, self.project_id, ask[0]),
                await store.record(session, self.project_id, ask[1]),
                False,
            )
        await self.visible_subject(session, ask.subject_id)
        found, stopped = await self.search(session, ask.subject_id, ask.times)
        first, second = found
        if first is None or second is None:
            return _no_run_note(ask.times[0] if first is None else ask.times[1], stopped)
        return first, second, stopped

    async def visible_subject(self, session: AsyncSession, subject_id: uuid.UUID) -> None:
        """404 for a subject the member cannot see: hidden hardware, another project's, gone."""
        found = await session.scalar(
            select(GraphEntity.id).where(
                self.scope().entity_predicate(),
                GraphEntity.id == subject_id,
                GraphEntity.deleted_at.is_(None),
            )
        )
        if found is None:
            raise APIError(404, "not_found", "Subject not found")

    async def search(
        self, session: AsyncSession, subject_id: uuid.UUID, times: Sequence[datetime]
    ) -> tuple[list[GraphEntity | None], bool]:
        """The run that started latest at or before each time, reading every page up to
        `WHAT_CHANGED_PAGES`; and whether the search stopped with runs left unread."""
        found: list[GraphEntity | None] = [None] * len(times)
        cursor: uuid.UUID | None = None
        for _ in range(WHAT_CHANGED_PAGES):
            rows, next_cursor = await store.list_records(
                session,
                self.project_id,
                self.user_id,
                subject=subject_id,
                limit=WHAT_CHANGED_PAGE_SIZE,
                cursor=cursor,
            )
            found = _latest_at(found, rows, times)
            if next_cursor is None:
                return found, False
            cursor = uuid.UUID(next_cursor)
        logger.info(
            "what_changed search stopped project=%s subject=%s", self.project_id, subject_id
        )
        return found, True


def register_bench_run_tools(
    registry: ToolRegistry,
    sessions: async_sessionmaker[AsyncSession],
    project_id: uuid.UUID,
    *,
    user_id: uuid.UUID,
    deps: BenchDeps,
) -> None:
    """Add the four run reads, bound to ONE project and ONE member. Nothing without the API's run
    captures and artifact store."""
    if deps.artifacts is None or deps.captures is None:
        return
    reads = _BenchRunReads(sessions, project_id, user_id, deps)
    tools: tuple[tuple[str, str, dict[str, Any], ReadHandler, str], ...] = (
        (LIST_RUNS, LIST_TEXT, _LIST_PARAMS, reads.list_runs, LISTING_LINE),
        (OPEN_RUN, OPEN_TEXT, _OPEN_PARAMS, reads.open_run, OPENING_LINE),
        (COMPARE_RUNS, COMPARE_TEXT, _COMPARE_PARAMS, reads.compare_runs, COMPARING_LINE),
        (WHAT_CHANGED, CHANGED_TEXT, _CHANGED_PARAMS, reads.what_changed, CHECKING_LINE),
    )
    for name, description, params, handler, line in tools:
        cap = OPEN_RUN_CAP if name == OPEN_RUN else RESULT_CAP
        read = bounded_read_tool(
            name, description, params, _typed_refusals(handler), result_cap=cap
        )
        registry.register(WorkingRead(read, line))
