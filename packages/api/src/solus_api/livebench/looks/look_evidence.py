"""SOLUSDEV-330 P7-06 — the look's warning, its stills and its note (P7 spec 1.9, 1.10).

`keep_look` keeps a `raised` look as ONE warning (`sol_look`, `source "sol"`, `LOOK_HEADLINE`, a
severity set here, never the model's) through `raise_finding`, on the concern's part only: the
camera is a subject only when it is the concern (a subject's name is answered to every member). A
look is SOL's observation, never a rule. The evidence holds ids and times only; the model's words
are in the note (`LOOK_NOTE_TOOL`) beside at most 3 stills (`LOOK_STILL_TOOL`): owned, retained,
`tool_call_id` the bucket. The stills' bytes are stored BEFORE the project's lock (a row that
already holds this key stores none); under the lock, in one transaction with one commit: a
dismissed row is left alone, an existing row keeps its stills and note, a new row's stills get rows
while they fit the bucket's bound, the raise, then the note's one write (`finding_id` filled) and
its row. After the commit, a still that got no row has its bytes deleted; a cancel then never
loses the finding's id (the delete runs on, shielded). A failure or a cancel BEFORE the commit
rolls back and deletes every byte stored. A commit that raises (an error or a cancel: the server
may have applied it) keeps the bytes its rows hold, logged with their count: if it did not
apply, at most 4 inert blobs stay with no row (a row without bytes would be worse). Never
raises but a cancel; logs ids and fixed words.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import accumulate
from typing import Any, Final
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from uuid6 import uuid7

from solus_api.checkers.interface import Severity
from solus_api.graph import kinds
from solus_api.graph.findings import FindingSpec, canonical_finding_key, raise_finding
from solus_api.graph.recorded_findings import RECORDED_KEY
from solus_api.livebench.looks import look_types as lt
from solus_api.livebench.looks.look_types import LookConcern, LookRequest, LookResult, LookStill
from solus_api.models import Artifact, Domain, GraphEntity
from solus_api.services.artifacts import (
    LOOK_NOTE_TOOL,
    LOOK_STILL_TOOL,
    add_artifact_row,
    store_artifact_bytes,
)
from solus_api.services.solus_graph import lock_project
from solus_api.storage import ArtifactStore

logger = logging.getLogger(__name__)

_LE_WINDOW: Final = timedelta(seconds=1)
_LE_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)

#: A still whose bytes are stored and whose row is not yet added: its artifact id, the still.
_LeStaged = tuple[UUID, LookStill]


class _LeSkipError(Exception):
    """Nothing is kept, for a fixed reason (its one argument, logged)."""


@dataclass(frozen=True, slots=True)
class _LeConcern:
    """The concern's offered part, its domain, and the cleaned words (the note's only)."""

    part_id: UUID
    domain: Domain
    what: str


@dataclass(slots=True)
class _LeKept:
    """The store, every key this look stored, and those a committed row holds: a key no row
    holds is deleted when the look ends (committed or not)."""

    store: ArtifactStore
    keys: list[str] = field(default_factory=list)

    async def stage(self, stills: Sequence[LookStill]) -> tuple[_LeStaged, ...]:
        """The bytes of at most 3 stills of a look's shape, and no row (no lock held)."""
        staged: list[_LeStaged] = []
        for still in [s for s in stills if _le_shaped(s)][: lt.LOOK_STILLS_MAX]:
            artifact_id = await store_artifact_bytes(self.store, still.jpeg)
            self.keys.append(str(artifact_id))
            staged.append((artifact_id, still))
        return tuple(staged)

    async def put(self, artifact_id: UUID, data: bytes) -> None:
        await self.store.put(str(artifact_id), data)
        self.keys.append(str(artifact_id))  # as `store_artifact_bytes`: once stored

    def settle(self, held: Sequence[str]) -> None:
        """After the commit: only the keys no row holds are left to delete."""
        self.keys = [key for key in self.keys if key not in set(held)]

    async def drop(self, look_id: UUID) -> None:
        for key in self.keys:
            try:
                await self.store.delete(key)
            except Exception as exc:  # a leftover blob with no row is inert: logged
                logger.warning("look %s cleanup failed: error=%s", look_id, type(exc).__name__)


async def _le_row(
    db: AsyncSession, kept: _LeKept, request: LookRequest, artifact_id: UUID, tool: str,
    media: str, size: int,
) -> Artifact:  # fmt: skip
    """`run_video_filing`'s row step for bytes already stored, then `retained`."""
    row = await add_artifact_row(
        db, kept.store, artifact_id, project_id=request.project_id,
        created_by=request.billed_user, size_bytes=size, media_type=media,
        source_tool=tool, tool_call_id=str(request.bucket),
    )  # fmt: skip
    row.retained = True
    return row


@dataclass(frozen=True, slots=True)
class _LeNote:
    """A new row's note before its write: its id, its body (`finding_id` null), its still ids."""

    note_id: UUID
    body: dict[str, Any]
    still_ids: list[str]


def _le_run(request: LookRequest) -> str | None:
    """The run the look belongs to: the recording looked at, or the run its session records."""
    if request.recorded:
        return str(request.bucket)
    return None if request.recording_run is None else str(request.recording_run)


def _le_run_keys(request: LookRequest) -> dict[str, Any]:
    run = _le_run(request)
    keys: dict[str, Any] = {} if run is None else {"run_id": run}
    return {**keys, RECORDED_KEY: True} if request.recorded else keys


def _le_evidence(
    request: LookRequest, look_id: UUID, still_ids: Sequence[str], note_id: str | None
) -> dict[str, Any]:
    """1.9's keys exactly: ids and times, never a number, a name or a model's word."""
    return {
        "look_id": str(look_id),
        "robot_id": str(request.root_id),
        "session_id": str(request.bucket),
        "window_start": (request.moment - _LE_WINDOW).isoformat(),
        "window_end": (request.moment + _LE_WINDOW).isoformat(),
        "camera_id": str(request.camera.part_id),
        "trigger": request.trigger,
        "still_ids": list(still_ids),
        "note_id": note_id,
        **_le_run_keys(request),
    }


def _le_bucket(request: LookRequest) -> str:
    """`<session>:<camera>` live (only the owner looks live); a recording's carries the asker,
    `<run>:<camera>:<asker>`, so one member's look never bumps, reuses or dismisses another's row
    (B13 (b))."""
    bucket = f"{request.bucket}:{request.camera.part_id}"
    return f"{bucket}:{request.billed_user}" if request.recorded else bucket


def _le_spec(request: LookRequest, concern: _LeConcern, evidence: dict[str, Any]) -> FindingSpec:
    return FindingSpec(
        rule_id=lt.LOOK_RULE_ID,
        severity=Severity.WARNING,
        source="sol",
        headline=lt.LOOK_HEADLINE,
        subjects=[concern.part_id],
        evidence=evidence,
        domain=concern.domain,
        bucket=_le_bucket(request),
    )


async def _le_concern(db: AsyncSession, request: LookRequest, concern: LookConcern) -> _LeConcern:
    """The offered part the concern's label names, live in the look's project."""
    part = next((p for p in request.offered if p.label == concern.part), None)
    if part is None:
        raise _LeSkipError("not_offered")
    domain = await db.scalar(
        select(GraphEntity.domain).where(
            GraphEntity.id == part.part_id,
            GraphEntity.project_id == request.project_id,
            GraphEntity.deleted_at.is_(None),
        )
    )
    if domain is None:
        raise _LeSkipError("part_gone")
    return _LeConcern(part.part_id, domain, concern.what)


async def _le_existing(db: AsyncSession, project_id: UUID, spec: FindingSpec) -> GraphEntity | None:
    """The row of the spec's key, read afresh (the read under the lock follows an unlocked one:
    a row already in the session would otherwise keep what that first read saw)."""
    query = select(GraphEntity).where(
        GraphEntity.project_id == project_id,
        GraphEntity.kind == kinds.FINDING,
        GraphEntity.canonical_key == canonical_finding_key(project_id, spec),
        GraphEntity.deleted_at.is_(None),
    )
    row: GraphEntity | None = await db.scalar(query.execution_options(populate_existing=True))
    return row


async def _le_used(db: AsyncSession, request: LookRequest) -> int:
    """The bucket's stored look bytes: live rows of the two kinds with its id as call id."""
    total = await db.scalar(
        select(func.coalesce(func.sum(Artifact.size_bytes), 0)).where(
            Artifact.project_id == request.project_id,
            Artifact.source_tool.in_((LOOK_STILL_TOOL, LOOK_NOTE_TOOL)),
            Artifact.tool_call_id == str(request.bucket),
            Artifact.deleted_at.is_(None),
        )
    )
    return int(total or 0)


def _le_shaped(still: LookStill) -> bool:
    width_ok = 1 <= still.width <= lt.LOOK_STILL_MAX_WIDTH
    height_ok = 1 <= still.height <= lt.LOOK_STILL_MAX_HEIGHT
    return width_ok and height_ok and len(still.jpeg) <= lt.LOOK_STILL_MAX_BYTES


def _le_fitting(staged: Sequence[_LeStaged], room: int) -> tuple[_LeStaged, ...]:
    """The staged stills that fit in `room`, the first first (the last dropped first)."""
    totals = accumulate(len(still.jpeg) for _, still in staged)
    return tuple(pair for pair, total in zip(staged, totals, strict=True) if total <= room)


def _le_note(
    request: LookRequest, result: LookResult, concern: _LeConcern, look_id: UUID,
    stills: Sequence[tuple[str, LookStill]],
) -> dict[str, Any]:  # fmt: skip
    """1.10's note, keys in order; `finding_id` is filled after the raise. `offered_ids`,
    `scan_device`, `asked_by` (the person the look was asked by and billed to) and `asked` (the
    request carried a question: the note is then its asker's alone) are the server's only (B13
    (a), round 2): who may read the note; never served."""
    return {
        "version": 1,
        "look_id": str(look_id),
        "finding_id": None,
        "run_id": _le_run(request),
        "camera_id": str(request.camera.part_id),
        "trigger": request.trigger,
        "at": request.moment.isoformat(),
        "sees": result.sees or "",
        "what": concern.what,
        "stills": [_le_still_out(key, still, request.moment) for key, still in stills],
        "offered_ids": [str(p.part_id) for p in request.offered][: lt.LOOK_OFFERED_PARTS_MAX],
        "scan_device": request.scan_device,
        "asked_by": str(request.billed_user),
        "asked": request.question is not None,
    }


def _le_still_out(key: str, still: LookStill, moment: datetime) -> dict[str, Any]:
    """`at_us`: microseconds since the epoch; 0 is unknown, the look's moment."""
    at = moment if still.at_us <= 0 else _LE_EPOCH + timedelta(microseconds=still.at_us)
    return {"artifact_id": key, "at": at.isoformat(), "width": still.width,
            "height": still.height}  # fmt: skip


def _le_encoded(note: dict[str, Any]) -> bytes:
    data = json.dumps(note, ensure_ascii=False, separators=(",", ":")).encode()
    if len(data) > lt.LOOK_NOTE_MAX_BYTES:  # sees and what are bounded: never in practice
        raise ValueError("look note over its bound")
    return data


async def _le_store(
    db: AsyncSession, kept: _LeKept, request: LookRequest, result: LookResult,
    concern: _LeConcern, look_id: UUID, staged: Sequence[_LeStaged],
) -> _LeNote:  # fmt: skip
    """A new row's stills (rows for the staged ones within the bucket's bound) and its note's
    body and id; the note's bytes are written after the raise (`_le_fill`)."""
    room = lt.LOOK_BUCKET_MAX_BYTES - await _le_used(db, request) - lt.LOOK_NOTE_MAX_BYTES
    filed: list[tuple[str, LookStill]] = []
    for artifact_id, still in _le_fitting(staged, room):
        size = len(still.jpeg)
        await _le_row(db, kept, request, artifact_id, LOOK_STILL_TOOL, "image/jpeg", size)
        filed.append((str(artifact_id), still))
    body = _le_note(request, result, concern, look_id, filed)
    _le_encoded(body)  # over its bound: nothing is raised
    return _LeNote(uuid7(), body, [key for key, _ in filed])


async def _le_fill(
    db: AsyncSession, kept: _LeKept, request: LookRequest, note: _LeNote, finding_id: UUID
) -> None:
    """The note, `finding_id` filled, written once, then its row, in the same transaction."""
    data = _le_encoded({**note.body, "finding_id": str(finding_id)})
    await kept.put(note.note_id, data)
    await _le_row(db, kept, request, note.note_id, LOOK_NOTE_TOOL, "application/json", len(data))


def _le_reused(existing: GraphEntity | None, note: _LeNote | None) -> tuple[list[str], str | None]:
    """The ids the raise names: a new row's stills and note, or the existing row's first ones."""
    if note is not None:
        return note.still_ids, str(note.note_id)
    attrs: dict[str, Any] = {} if existing is None else existing.attrs
    evidence: dict[str, Any] = attrs.get("evidence") or {}
    note_id = evidence.get("note_id")
    return list(evidence.get("still_ids") or []), None if note_id is None else str(note_id)


def _le_dismissed(existing: GraphEntity | None) -> None:
    if existing is not None and existing.attrs.get("status") == "dismissed":
        raise _LeSkipError("dismissed")


async def _le_keep(
    db: AsyncSession, kept: _LeKept, request: LookRequest, result: LookResult, look_id: UUID,
    asked: LookConcern,
) -> UUID:  # fmt: skip
    """The stills' bytes first, unlocked (none for a row that exists already); then 1.9's three
    steps under the project's lock, and one commit."""
    concern = await _le_concern(db, request, asked)
    probe = _le_spec(request, concern, _le_evidence(request, look_id, [], None))
    early = await _le_existing(db, request.project_id, probe)
    _le_dismissed(early)
    staged = () if early is not None else await kept.stage(request.stills)
    await lock_project(db, request.project_id)
    existing = await _le_existing(db, request.project_id, probe)
    _le_dismissed(existing)
    note: _LeNote | None = None
    if existing is None:  # a row gone since the first read: its note, and only staged stills
        note = await _le_store(db, kept, request, result, concern, look_id, staged)
    still_ids, note_id = _le_reused(existing, note)
    spec = _le_spec(request, concern, _le_evidence(request, look_id, still_ids, note_id))
    row = await raise_finding(db, request.project_id, spec)
    if note is not None:
        await _le_fill(db, kept, request, note, row.id)
    await _le_commit(db, kept, [*still_ids, *([] if note is None else [str(note.note_id)])],
                     look_id)  # fmt: skip
    return row.id


async def _le_commit(db: AsyncSession, kept: _LeKept, held: list[str], look_id: UUID) -> None:
    """The one commit. Whatever it raises (a cancel included), the server may have applied it:
    the bytes its rows hold are kept (a row without bytes is worse than an inert blob), logged
    with their count; only the staged stills the bound left out remain to delete."""
    try:
        await db.commit()
    except BaseException:
        kept.settle(held)
        logger.warning("look %s commit unsettled: kept=%d", look_id, len(held))
        raise
    kept.settle(held)


async def _le_undo(db: AsyncSession, kept: _LeKept, look_id: UUID) -> None:
    try:
        await db.rollback()
    except Exception as exc:  # the session's owner closes it; the bytes still go
        logger.warning("look %s rollback failed: error=%s", look_id, type(exc).__name__)
    await kept.drop(look_id)


async def keep_look(
    db: AsyncSession, artifacts: ArtifactStore, request: LookRequest, result: LookResult, *,
    look_id: UUID,
) -> UUID | None:  # fmt: skip
    """Keep a `raised` look (1.9): the finding's id when one was raised or bumped, else None.
    One transaction; never raises (logged). A cancel deletes the bytes no row holds and passes."""
    if result.outcome != "raised" or result.concern is None:
        return None
    kept = _LeKept(artifacts)
    try:
        finding_id = await _le_keep(db, kept, request, result, look_id, result.concern)
    except _LeSkipError as skip:
        await _le_undo(db, kept, look_id)
        logger.info("look %s kept nothing (%s) bucket=%s", look_id, skip, request.bucket)
        return None
    except Exception as exc:  # noqa: BLE001 — keep_look never raises (1.9)
        await _le_undo(db, kept, look_id)
        error = type(exc).__name__
        logger.warning("look %s not kept: bucket=%s error=%s", look_id, request.bucket, error)
        return None
    except BaseException:
        await asyncio.shield(kept.drop(look_id))
        raise
    logger.info("look %s kept finding=%s bucket=%s", look_id, finding_id, request.bucket)
    await _le_tidy(kept, look_id)
    return finding_id


async def _le_tidy(kept: _LeKept, look_id: UUID) -> None:
    """After the commit: the staged stills the bound left out, deleted (logged if it fails). The
    finding is kept, so a cancel here never loses its id: the delete runs on, shielded, and the
    cancel is absorbed (logged) so the caller still gets the id."""
    if not kept.keys:
        return
    try:
        await asyncio.shield(kept.drop(look_id))
    except asyncio.CancelledError:
        logger.info("look %s cancelled after its commit: cleanup left to finish", look_id)
