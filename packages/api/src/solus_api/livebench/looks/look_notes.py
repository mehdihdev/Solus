"""SOLUSDEV-330 P7-10 — the one reader of a look's note and stills (P7 spec 1.11; docs/api/
bench-sessions.md §16.7). The look routes and `bench.look`'s finding form read through here, so
a look's visibility is decided in ONE place.

None for every refusal alike (the answer of an unknown finding), under the viewer's view (a
turn's bound scope as the member, else `resolve_scope` bound), in this order:
1. the finding unknown, another project's or not `sol_look`; the camera (`evidence.camera_id`)
   hidden from the viewer (decision 17); for a recorded look, the run unreadable (its manifest
   as the viewer reads it is kept for step 3);
2. for a still: the artifact not one of the finding's stills (no byte read);
3. the note's gate (`_ln_gated`), for the note AND before every still: the note's row must be a
   live note of this project; its bytes are then read, in the system view, as the gate's own
   input (never answered unless it passes): a note that does not parse or names another
   finding; a note from a look that carried a question whose asker is not the viewer, or with no
   valid `asked_by` (B13 (a), round 2: a question can name what only its asker sees); an
   offered part (`offered_ids`, 1 to 8 ids) no longer a live entity visible to the viewer, or no
   valid list; a recorded look's `scan_device` not among the run's devices as the viewer reads it;
4. for a still: its row not a live still of this project; only then are its bytes read (system
   view, as `_rfr_bytes` reads a segment), and bytes that are not a JPEG are None.
The note loses its server-only keys (`_LN_DROPPED`) before `LookNoteOut` (extra keys forbidden)
validates it. Never raises; logs ids, fixed reasons and an exception's class name only.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any, Final
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.read_scope import bind_scope, current_scope, resolve_scope, system_view
from solus_api.graph.recorded_findings import is_recorded_finding
from solus_api.livebench.looks import look_types as lt
from solus_api.livebench.looks.look_types import LookNoteOut
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunManifest
from solus_api.livebench.runs.run_visibility import load_visible
from solus_api.models import Artifact, GraphEntity
from solus_api.services.artifacts import LOOK_NOTE_TOOL, LOOK_STILL_TOOL, fetch_artifact_bytes
from solus_api.storage import ArtifactStore

logger = logging.getLogger(__name__)

#: The stored note's keys the wire does not carry (P7-06's note, 1.10).
_LN_DROPPED: Final = ("version", "run_id", "offered_ids", "scan_device", "asked_by", "asked")
_LN_JPEG: Final = b"\xff\xd8\xff"


class _LnRefusedError(Exception):
    """A refusal of 1.11's list; its one argument is a fixed reason (logged)."""


@dataclass(frozen=True, slots=True)
class _LnAsk:
    db: AsyncSession
    artifacts: ArtifactStore
    project_id: UUID
    viewer_id: UUID
    finding_id: UUID
    ttl: int


@dataclass(frozen=True, slots=True)
class _LnLook:
    """A look whose finding, camera and run the viewer may read: the artifacts it names, and a
    recorded look's run as the viewer reads it (None for a live look)."""

    note_id: UUID | None
    still_ids: tuple[UUID, ...]
    visible: RunManifest | None = None


def _ln_uuid(value: object) -> UUID | None:
    if not isinstance(value, str):
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


async def _ln_finding(db: AsyncSession, project_id: UUID, finding_id: UUID) -> GraphEntity:
    """The project's live `sol_look` finding in the bound view; a recorded one too (this read
    names its recording: the run is checked next)."""
    scope = current_scope(project_id)
    row: GraphEntity | None = await db.scalar(
        select(GraphEntity).where(
            GraphEntity.id == finding_id,
            GraphEntity.kind == kinds.FINDING,
            GraphEntity.deleted_at.is_(None),
            scope.entity_predicate(include_recorded=True),
        )
    )
    if row is None or (row.attrs or {}).get("rule_id") != lt.LOOK_RULE_ID:
        raise _LnRefusedError("finding")
    return row


async def _ln_camera(db: AsyncSession, project_id: UUID, evidence: Mapping[str, Any]) -> None:
    camera = _ln_uuid(evidence.get("camera_id"))
    visible = (GraphEntity.deleted_at.is_(None), current_scope(project_id).entity_predicate())
    query = select(GraphEntity.id).where(GraphEntity.id == camera, *visible)
    if camera is None or await db.scalar(query) is None:
        raise _LnRefusedError("camera")


async def _ln_run(ask: _LnAsk, row: GraphEntity, evidence: Mapping[str, Any]) -> RunManifest | None:
    """A recorded look follows its run: readable by the viewer, as every run read decides; the
    run's manifest as the viewer reads it. None for a live look."""
    if not is_recorded_finding(row.attrs):
        return None
    run = _ln_uuid(evidence.get("run_id"))
    if run is None:
        raise _LnRefusedError("run")
    try:
        entity = await run_store.record(ask.db, ask.project_id, run)
        return await load_visible(ask.db, ask.artifacts, entity, ask.viewer_id, ask.ttl)
    except APIError as exc:
        raise _LnRefusedError("run") from exc


async def _ln_checked(ask: _LnAsk) -> _LnLook:
    """The finding's, the camera's and the run's checks, in that order."""
    row = await _ln_finding(ask.db, ask.project_id, ask.finding_id)
    found = row.attrs.get("evidence")
    evidence: Mapping[str, Any] = found if isinstance(found, Mapping) else {}
    await _ln_camera(ask.db, ask.project_id, evidence)
    visible = await _ln_run(ask, row, evidence)
    listed = evidence.get("still_ids")
    stills = tuple(map(_ln_uuid, listed if isinstance(listed, list) else []))
    note_id = _ln_uuid(evidence.get("note_id"))
    return _LnLook(note_id, tuple(s for s in stills if s is not None), visible)


def _ln_offered(stored: Mapping[str, Any]) -> frozenset[UUID]:
    """The stored note's offered part ids: 1 to 8 ids, else refused (a note written before the
    list existed is refused for everyone)."""
    listed = stored.get("offered_ids")
    if not isinstance(listed, list) or not 1 <= len(listed) <= lt.LOOK_OFFERED_PARTS_MAX:
        raise _LnRefusedError("offered")
    ids = [_ln_uuid(value) for value in listed]
    if None in ids:
        raise _LnRefusedError("offered")
    return frozenset(i for i in ids if i is not None)


def _ln_asked_seen(ask: _LnAsk, stored: Mapping[str, Any]) -> None:
    """A note built from a look that carried a question is its asker's alone (a question can name
    what only the asker sees): readable when `asked` is exactly False or `asked_by` is the
    viewer. No valid `asked_by`: refused for everyone."""
    asker = _ln_uuid(stored.get("asked_by"))
    if asker is None or (stored.get("asked") is not False and asker != ask.viewer_id):
        raise _LnRefusedError("asked")


async def _ln_parts_seen(ask: _LnAsk, stored: Mapping[str, Any]) -> None:
    """Every part the look offered is live and visible to the viewer: one count."""
    ids = _ln_offered(stored)
    seen = await ask.db.scalar(
        select(func.count(GraphEntity.id)).where(
            GraphEntity.id.in_(ids),
            GraphEntity.project_id == ask.project_id,
            GraphEntity.deleted_at.is_(None),
            current_scope(ask.project_id).entity_predicate(),
        )
    )
    if seen != len(ids):
        raise _LnRefusedError("offered")


def _ln_scan_seen(look: _LnLook, stored: Mapping[str, Any]) -> None:
    """A recorded look's scan device is one the viewer's view of the run keeps: `load_visible`
    drops a device that is its recorder's alone (`recorder_only_devices`) or a hidden part's."""
    device = stored.get("scan_device")
    if device is None:
        return
    run = look.visible
    seen = set() if run is None else {*run.devices, *(row.device_id for row in run.sensors)}
    if not isinstance(device, str) or device not in seen:
        raise _LnRefusedError("scan")


async def _ln_gated(ask: _LnAsk, look: _LnLook) -> LookNoteOut:
    """The stored note, read (system view) only to decide: every offered part and the scan
    device must be the viewer's to see, else the refusal of an unknown finding."""
    if look.note_id is None:
        raise _LnRefusedError("artifact")
    data = await _ln_bytes(ask, look.note_id, LOOK_NOTE_TOOL, lt.LOOK_NOTE_MAX_BYTES)
    stored = _ln_stored(data)
    note = _ln_parsed(stored, ask.finding_id)
    _ln_asked_seen(ask, stored)
    await _ln_parts_seen(ask, stored)
    _ln_scan_seen(look, stored)
    return note


async def _ln_bytes(ask: _LnAsk, artifact_id: UUID, kind: str, max_bytes: int) -> bytes:
    """The row first (this project's live row of `kind`), then the bytes in the system view."""
    row, wanted = await ask.db.get(Artifact, artifact_id), (ask.project_id, kind, None)
    if row is None or (row.project_id, row.source_tool, row.deleted_at) != wanted:
        raise _LnRefusedError("artifact")
    try:
        with system_view():
            _, data = await fetch_artifact_bytes(
                ask.db, ask.artifacts, project_id=ask.project_id, artifact_id=artifact_id,
                requester_id=ask.viewer_id, ttl_seconds=ask.ttl, max_bytes=max_bytes,
            )  # fmt: skip
    except APIError as exc:
        raise _LnRefusedError("unreadable") from exc
    return data


def _ln_stored(data: bytes) -> dict[str, Any]:
    try:
        stored = json.loads(data)
    except ValueError as exc:
        raise _LnRefusedError("unparsed") from exc
    if not isinstance(stored, dict):
        raise _LnRefusedError("unparsed")
    return stored


def _ln_parsed(stored: Mapping[str, Any], finding_id: UUID) -> LookNoteOut:
    kept = {key: value for key, value in stored.items() if key not in _LN_DROPPED}
    try:
        note = LookNoteOut.model_validate_json(json.dumps(kept))
    except (ValueError, ValidationError) as exc:
        raise _LnRefusedError("unparsed") from exc
    if note.finding_id != finding_id:
        raise _LnRefusedError("unparsed")
    return note


async def _ln_note(ask: _LnAsk) -> LookNoteOut:
    return await _ln_gated(ask, await _ln_checked(ask))


async def _ln_still(artifact_id: UUID, ask: _LnAsk) -> bytes:
    look = await _ln_checked(ask)
    if artifact_id not in look.still_ids:
        raise _LnRefusedError("artifact")
    await _ln_gated(ask, look)
    data = await _ln_bytes(ask, artifact_id, LOOK_STILL_TOOL, lt.LOOK_STILL_MAX_BYTES)
    if not data.startswith(_LN_JPEG):
        raise _LnRefusedError("not_jpeg")
    return data


async def _ln_guarded[T](ask: _LnAsk, read: Callable[[_LnAsk], Awaitable[T]]) -> T | None:
    """`read` under the viewer's scope: a turn's bound scope when it is the viewer's, else the
    viewer's own, resolved. None for a refusal or a failure (logged)."""
    try:
        scope = current_scope(ask.project_id)
        if scope.viewer_id != ask.viewer_id:
            scope = await resolve_scope(ask.db, ask.project_id, ask.viewer_id)
        with bind_scope(scope):
            return await read(ask)
    except _LnRefusedError as refused:
        logger.info(
            "look read refused finding=%s viewer=%s reason=%s",
            ask.finding_id, ask.viewer_id, refused,
        )  # fmt: skip
    except Exception as exc:  # never raises: the class name only (a message can quote data)
        logger.warning(
            "look read failed finding=%s viewer=%s error=%s",
            ask.finding_id, ask.viewer_id, type(exc).__name__,
        )  # fmt: skip
    return None


async def read_look_note(
    db: AsyncSession, artifacts: ArtifactStore, *, project_id: UUID, viewer_id: UUID,
    finding_id: UUID, ttl: int,
) -> LookNoteOut | None:  # fmt: skip
    """What a look saw, for `viewer_id`; None for every refusal of 1.11 alike. Never raises."""
    ask = _LnAsk(db, artifacts, project_id, viewer_id, finding_id, ttl)
    return await _ln_guarded(ask, _ln_note)


async def read_look_still(
    db: AsyncSession, artifacts: ArtifactStore, *, project_id: UUID, viewer_id: UUID,
    finding_id: UUID, artifact_id: UUID, ttl: int,
) -> bytes | None:  # fmt: skip
    """One still's stored JPEG bytes, for `viewer_id`; None for every refusal. Never raises."""
    ask = _LnAsk(db, artifacts, project_id, viewer_id, finding_id, ttl)
    return await _ln_guarded(ask, partial(_ln_still, artifact_id))
