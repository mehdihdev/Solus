"""SOLUSDEV-330 P2-06: the bench block SOL gets on a bench turn (docs/api/API-implementation.md
§11, "The bench block"; shapes in `agent/bench_context_types.py`).

Two steps, kept apart so the route reads and the runner writes:

- `load_bench_context` reads what is on one person's Live Bench now: the active sessions they
  may see, the parts on each by name, and the open findings of those sessions' roots. Every
  read is that person's: hardware another member keeps out of the graph gives no session, no
  name and no finding.
- `bench_context_block` writes it as one fenced `kind=bench` data block. `data_block` cuts at
  its cap, which would end the block mid-JSON, so the context is shrunk until it fits and is
  then written whole.

Every name and headline is ingested text (CLAUDE.md §7): one printable line here
(`single_line`), JSON inside the fence there. Nothing is detected: the block says what Solus
already knows and compares no value.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from sqlalchemy import select

from solus_api.agent.bench_context_types import (
    BENCH_BLOCK_CAP,
    BENCH_BLOCK_KIND,
    BENCH_BLOCK_WHAT,
    MAX_CONTEXT_FINDING_PARTS,
    MAX_CONTEXT_FINDINGS,
    MAX_CONTEXT_PARTS,
    MAX_CONTEXT_SESSIONS,
    BenchContextFinding,
    BenchContextPart,
    BenchContextSession,
    BenchScreenContext,
)
from solus_api.agent.cards import single_line
from solus_api.agent.prompt import data_block
from solus_api.core.errors import APIError
from solus_api.graph.findings import MAX_LIMIT, list_findings, load_finding
from solus_api.graph.read_scope import GraphReadScope, bind_scope, current_scope, resolve_scope
from solus_api.graph.recorded_findings import is_recorded_finding
from solus_api.livebench.bench_session_service import visible_sessions
from solus_api.models import GraphEntity

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from solus_api.livebench.bench_subject_types import BenchDeps
    from solus_api.livebench.sessions import BenchSessionOut

logger = logging.getLogger("solus.agent.bench_context")

_BCX_NAME: Final = 80
_BCX_HEADLINE: Final = 160
_BCX_RULE: Final = 128
_BCX_SEVERITY: Final = 16
#: Four sessions, each with the root it was started on and the root its subject names.
_BCX_MAX_ROOTS: Final = 8
#: The order findings are listed in; any other severity follows.
_BCX_RANK: Final[Mapping[str, int]] = {"critical": 0, "warning": 1}
_BCX_LAST_RANK: Final = len(_BCX_RANK)
#: A root's open findings are read `_BCX_PAGE` rows at a time, at most `_BCX_PAGES` pages for
#: the ranked severities and as many again for every severity. Past them the ranked ones may
#: be short and `more_findings` is a floor.
_BCX_PAGE: Final[int] = MAX_LIMIT
_BCX_PAGES: Final[int] = 4


def _bcx_shown(records: Sequence[BenchSessionOut]) -> list[BenchSessionOut]:
    """The sessions the block lists: the viewer's own first, then the newest, four at most."""
    newest = sorted(records, key=lambda record: record.created_at, reverse=True)
    return sorted(newest, key=lambda record: not record.mine)[:MAX_CONTEXT_SESSIONS]


def _bcx_parts_of(record: BenchSessionOut) -> list[UUID]:
    """The parts on a session, each once: a lone part itself, the picked parts, then every part
    that resolved."""
    subject = record.subject
    if subject is None:
        return list(record.part_ids)
    lone = [subject.root_id] if subject.kind == "part" and subject.root_id is not None else []
    return list(dict.fromkeys([*lone, *subject.part_ids, *record.part_ids]))


def _bcx_roots(records: Iterable[BenchSessionOut]) -> list[UUID]:
    """The distinct roots the sessions are judged under, in session order, eight at most."""
    named = (
        root
        for record in records
        for root in (record.robot_entity_id, record.subject.root_id if record.subject else None)
        if root is not None
    )
    return list(dict.fromkeys(named))[:_BCX_MAX_ROOTS]


async def _bcx_names(
    db: AsyncSession, scope: GraphReadScope, part_ids: Iterable[UUID]
) -> dict[UUID, str]:
    """Each part's name as the viewer may read it, one line: one statement. A part they may not
    see, or that is gone, has no entry."""
    wanted = list(dict.fromkeys(part_ids))
    if not wanted:
        return {}
    rows = await db.execute(
        select(GraphEntity.id, GraphEntity.name).where(
            scope.entity_predicate(),
            GraphEntity.id.in_(wanted),
            GraphEntity.deleted_at.is_(None),
        )
    )
    return {part_id: single_line(name, _BCX_NAME) for part_id, name in rows}


def _bcx_session(record: BenchSessionOut, names: Mapping[UUID, str]) -> BenchContextSession:
    """One presented session as the block states it; parts past the cap are counted."""
    subject = record.subject
    named = [
        BenchContextPart(id=part, name=names[part])
        for part in _bcx_parts_of(record)
        if part in names
    ]
    return BenchContextSession(
        id=record.id,
        subject_kind=subject.kind if subject is not None else None,
        subject_name=(single_line(subject.name, _BCX_NAME) or None) if subject else None,
        mine=record.mine,
        started_via=record.started_via,
        recording=record.recording is not None,
        parts=named[:MAX_CONTEXT_PARTS],
        more_parts=max(0, len(named) - MAX_CONTEXT_PARTS),
    )


def _bcx_first_seen(row: GraphEntity) -> datetime:
    """When the finding was first raised; its row's creation where the attr is unusable."""
    try:
        seen = datetime.fromisoformat(str((row.attrs or {}).get("first_seen")))
    except ValueError:
        return row.created_at
    return seen if seen.tzinfo is not None else row.created_at


def _bcx_finding(row: GraphEntity, hidden: Collection[UUID]) -> BenchContextFinding | None:
    """One open finding as the block states it; None for one that has a subject the viewer may
    not see, and for one whose subjects cannot be read (it is left out, never guessed at)."""
    attrs: Mapping[str, Any] = row.attrs or {}
    try:
        subjects = [UUID(str(subject)) for subject in attrs.get("subjects") or []]
    except (TypeError, ValueError):
        logger.warning("finding with unreadable subjects left out of the bench block: %s", row.id)
        return None
    if any(subject in hidden for subject in subjects):
        return None
    return BenchContextFinding(
        id=row.id,
        rule_id=single_line(attrs.get("rule_id", ""), _BCX_RULE),
        severity=single_line(attrs.get("severity", ""), _BCX_SEVERITY),
        headline=single_line(attrs.get("headline", row.name), _BCX_HEADLINE),
        parts=subjects[:MAX_CONTEXT_FINDING_PARTS],
        first_seen=_bcx_first_seen(row),
    )


async def _bcx_pinned_row(db: AsyncSession, project_id: UUID, pinned: UUID) -> GraphEntity | None:
    """The open finding of the project a notice pins; None when it is gone, closed, another
    project's or no finding at all."""
    try:
        row = await load_finding(db, project_id, pinned)
    except APIError:
        return None
    live = not is_recorded_finding(row.attrs)  # a recording's finding is never the live bench's
    return row if live and (row.attrs or {}).get("status") == "open" else None


async def _bcx_open_rows(
    db: AsyncSession, project_id: UUID, root: UUID, severities: Collection[str] | None
) -> list[GraphEntity]:
    """One root's open findings of `severities` (None: of every severity), newest first, read
    by cursor to the end, or to the page bound when there are more."""
    rows: list[GraphEntity] = []
    cursor: str | None = None
    for _ in range(_BCX_PAGES):
        found, meta = await list_findings(
            db, project_id, robot=root, severities=severities, cursor=cursor, limit=_BCX_PAGE
        )
        rows += found
        cursor = meta["next_cursor"]
        if cursor is None:
            return rows
    logger.info(
        "bench block: more open findings than one read takes project=%s root=%s severities=%s",
        project_id,
        root,
        severities,
    )
    return rows


async def _bcx_findings(
    db: AsyncSession, scope: GraphReadScope, roots: Sequence[UUID], pinned: UUID | None
) -> tuple[list[BenchContextFinding], int]:
    """The open findings of `roots` the viewer may read, `critical` then `warning` then the
    rest, the oldest first inside each, and how many did not fit the list. Each root is read
    to the end, the ranked severities first and then every severity, so an old critical
    finding is listed whatever was raised since; a root hidden from the viewer is not read.
    The count is made of the rows read and shown to this viewer, never in SQL (that would
    count findings of hardware hidden from them); past the page bound it is a floor.

    `pinned` (a finding notice's own finding) is listed first, whatever root it is on, under
    the same rule as the others: not for a viewer one of its subjects is hidden from."""
    if not roots and pinned is None:
        return [], 0
    hidden = await scope.hidden_ids(db)
    rows: dict[UUID, GraphEntity] = {}
    for root in roots:
        if root in hidden:
            continue
        for severities in (tuple(_BCX_RANK), None):
            found = await _bcx_open_rows(db, scope.project_id, root, severities)
            rows |= {row.id: row for row in found}
    if pinned is not None and pinned not in rows:
        rows |= {
            row.id: row for row in (await _bcx_pinned_row(db, scope.project_id, pinned),) if row
        }
    shown = [finding for row in rows.values() if (finding := _bcx_finding(row, hidden))]
    shown.sort(
        key=lambda f: (
            f.id != pinned,
            _BCX_RANK.get(f.severity, _BCX_LAST_RANK),
            f.first_seen,
            str(f.id),
        )
    )
    return shown[:MAX_CONTEXT_FINDINGS], max(0, len(shown) - MAX_CONTEXT_FINDINGS)


async def load_bench_context(
    db: AsyncSession,
    deps: BenchDeps,
    project_id: UUID,
    user_id: UUID,
    *,
    pinned: UUID | None = None,
) -> BenchScreenContext:
    """What is on `user_id`'s Live Bench in the project now: the active sessions they may see
    (four at most), the parts on each by name (24 at most, the rest counted) and the open
    findings of those sessions' roots (16 at most, the rest counted). `pinned` is the finding
    a finding notice is about: it is listed first when it is open and theirs to read.

    Read only. Inside the route the read scope is bound for the caller and is the one used, so
    its source views and branches apply; anywhere else the caller's own is resolved and bound,
    so nothing is ever read as nobody, or as whoever happens to be bound."""
    scope = current_scope(project_id)
    if scope.viewer_id != user_id:
        scope = await resolve_scope(db, project_id, user_id)
    with bind_scope(scope):
        records = _bcx_shown(await visible_sessions(deps, db, project_id, user_id, status="active"))
        names = await _bcx_names(
            db, scope, (part for record in records for part in _bcx_parts_of(record))
        )
        findings, more = await _bcx_findings(db, scope, _bcx_roots(records), pinned)
    return BenchScreenContext(
        findings=findings,
        more_findings=more,
        sessions=[_bcx_session(record, names) for record in records],
    )


def _bcx_payload(context: BenchScreenContext) -> dict[str, Any]:
    return {"what": BENCH_BLOCK_WHAT, **context.model_dump(mode="json")}


def _bcx_fits(nonce: str, context: BenchScreenContext) -> bool:
    """Whether the context is written whole at the cap. Measured on the very text `data_block`
    writes (its escapes included), with one character of room: a body that needs it is cut."""
    probe = data_block(nonce, BENCH_BLOCK_KIND, _bcx_payload(context), cap=BENCH_BLOCK_CAP + 1)
    return len(probe.split("\n", 2)[1]) <= BENCH_BLOCK_CAP


def _bcx_unnamed(context: BenchScreenContext) -> BenchScreenContext | None:
    """The context with the last named session's subject name taken off; None with none."""
    sessions = context.sessions
    named = [at for at, session in enumerate(sessions) if session.subject_name is not None]
    if not named:
        return None
    bare = sessions[named[-1]].model_copy(update={"subject_name": None})
    return context.model_copy(
        update={"sessions": [*sessions[: named[-1]], bare, *sessions[named[-1] + 1 :]]}
    )


def _bcx_smaller(context: BenchScreenContext) -> BenchScreenContext | None:
    """The context one step smaller, or None when nothing is left to give up. A part goes
    first, from the end of the session that lists the most; with no part listed, the last
    finding while more than one is left; then a subject name (one outside ASCII encodes to many
    characters); the first finding, which a notice pins, goes last of all. What is dropped is
    counted where the shape has a counter. The context given is untouched."""
    sessions = context.sessions
    most = max(range(len(sessions)), key=lambda at: len(sessions[at].parts), default=None)
    if most is not None and sessions[most].parts:
        fewer = sessions[most].model_copy(
            update={
                "parts": sessions[most].parts[:-1],
                "more_parts": sessions[most].more_parts + 1,
            }
        )
        return context.model_copy(
            update={"sessions": [*sessions[:most], fewer, *sessions[most + 1 :]]}
        )
    if len(context.findings) <= 1 and (unnamed := _bcx_unnamed(context)) is not None:
        return unnamed
    if not context.findings:
        return None
    return context.model_copy(
        update={"findings": context.findings[:-1], "more_findings": context.more_findings + 1}
    )


def bench_context_block(nonce: str, context: BenchScreenContext) -> str:
    """The fenced `kind=bench` block for the live turn: the context as one JSON line, `findings`
    before `sessions`. Built to fit, never cut: the context is shrunk (`_bcx_smaller`) until its
    encoded form is at or under `BENCH_BLOCK_CAP`, so the fence always holds whole JSON and
    what was left out is counted. A context that already fits is written unchanged."""
    fitted = context
    while not _bcx_fits(nonce, fitted):
        smaller = _bcx_smaller(fitted)
        if smaller is None:  # only fixed-size fields are left: unreachable at the real cap
            logger.error("bench block does not fit its cap with nothing left to drop")
            break
        fitted = smaller
    return data_block(nonce, BENCH_BLOCK_KIND, _bcx_payload(fitted), cap=BENCH_BLOCK_CAP)
