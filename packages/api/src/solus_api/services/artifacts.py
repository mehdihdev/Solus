"""Artifact upload/fetch business logic (SOLUSDEV-100 T4c,
docs/api/artifacts.md). Field validation, the bytes-first/row-after create
path, the §4.1 scope check, §4.2 TTL + one-shot consumption, and a small
per-key fixed-window limiter for the §4.5 upload budgets.
"""

from __future__ import annotations

import re
import time
import uuid
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile
from uuid6 import uuid7

from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.read_scope import current_scope
from solus_api.models import (
    Artifact,
    ArtifactScope,
    GraphEntity,
    Project,
    artifact_is_accessible,
    ensure_utc,
    utcnow,
)

if TYPE_CHECKING:
    from solus_api.storage import ArtifactStore

MAX_MEDIA_TYPE_LEN = 255
MAX_SOURCE_TOOL_LEN = 64
MAX_CALL_ID_LEN = 64  # matches artifacts.tool_call_id (String(64))
_READ_CHUNK_BYTES = 65_536
_MEDIA_TYPE_RE = re.compile(r"^[A-Za-z0-9][\w.+-]*/[A-Za-z0-9][\w.+-]*$")
#: The `source_tool` of a run's full-rate segment (SOLUSDEV-330 P4): an MCAP file the recorder
#: uploads. Reserved on upload; never served by the generic routes outside the system view.
RECORDING_TOOL: Final = "bench.recording"
#: The `source_tool` a run's save gives each sensor file its manifest lists (SOLUSDEV-330 P4-20):
#: the durable mark the generic routes refuse it by. Reserved on upload like `RECORDING_TOOL`.
RUN_SENSOR_TOOL: Final = "bench.run_sensor"
#: A look's still and note (SOLUSDEV-330 P7, 1.10): owned, read through the look's routes only.
LOOK_STILL_TOOL: Final = "bench.look_still"
LOOK_NOTE_TOOL: Final = "bench.look_note"
#: A Live Bench twin mesh (SOLUSDEV-330 P8, spec 1.7): owned, read through the twin's routes only.
TWIN_MESH_TOOL: Final = "bench.twin_mesh"


def _validation_error(message: str) -> APIError:
    return APIError(422, "validation_error", message)


def validate_media_type(value: str | None) -> str:
    if not value or len(value) > MAX_MEDIA_TYPE_LEN or not _MEDIA_TYPE_RE.match(value):
        raise _validation_error("media_type must be a syntactically valid MIME type")
    return value


#: SOLUSDEV-330: the pictures SOL shows in the chat, and since ADR-049 a design report. A reopened
#: chat shows them again, so they live
#: `CHAT_PICTURE_TTL_SECONDS` rather than the hand-off TTL; every other artifact is unchanged.
CHAT_PICTURE_TOOLS: Final = frozenset({"render_view", "make_diagram", "design_report"})
CHAT_PICTURE_TTL_SECONDS: Final = 60 * 24 * 3600


def validate_source_tool(value: str | None) -> str | None:
    """An upload's `source_tool`. The owned kinds (`OWNED_TOOLS`: a run's manifest, full-rate
    segment and sensor file, a presence plan's source and binary) are reserved: the upload
    route is this check's only caller, so no member files bytes as any of them."""
    if value is None:
        return None
    if len(value) > MAX_SOURCE_TOOL_LEN:
        raise _validation_error(f"source_tool must be at most {MAX_SOURCE_TOOL_LEN} characters")
    if value in OWNED_TOOLS:
        raise _validation_error("source_tool is reserved")
    if value in CHAT_PICTURE_TOOLS:
        # SOLUSDEV-330: the chat-picture lifetime is the server's own tools' alone.
        raise _validation_error("source_tool names a tool reserved to Solus")
    return value


def validate_call_id(value: str | None) -> str | None:
    if value is None:
        return None
    if len(value) > MAX_CALL_ID_LEN:
        raise _validation_error(f"call_id must be at most {MAX_CALL_ID_LEN} characters")
    return value


async def read_bounded(upload: UploadFile, max_bytes: int) -> bytes:
    """Read `upload` in chunks, aborting the instant the running total exceeds
    `max_bytes` — the streamed half of §4.4's "Content-Length + streaming"
    enforcement, so a lying Content-Length header can never overshoot the cap."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise APIError(413, "payload_too_large", "Upload exceeds the size limit")
        chunks.append(chunk)
    return b"".join(chunks)


async def create_artifact(
    session: AsyncSession,
    store: ArtifactStore,
    *,
    project_id: uuid.UUID,
    created_by: uuid.UUID,
    data: bytes,
    media_type: str,
    source_tool: str | None,
    tool_call_id: str | None,
) -> Artifact:
    """Bytes are written to the store FIRST; the row is only added/flushed once
    the write succeeds — a mid-write failure never leaves a DB row pointing at
    bytes that don't exist (a leftover blob with no row is harmless and inert;
    it never leaks, since no artifact_id reaches a client on that path)."""
    artifact_id = await store_artifact_bytes(store, data)
    return await add_artifact_row(
        session,
        store,
        artifact_id,
        project_id=project_id,
        created_by=created_by,
        size_bytes=len(data),
        media_type=media_type,
        source_tool=source_tool,
        tool_call_id=tool_call_id,
    )


async def store_artifact_bytes(store: ArtifactStore, data: bytes) -> uuid.UUID:
    """`create_artifact`'s store step: the bytes under a new artifact id, and no row yet. A
    caller that takes the row step later (a run's segment, under its capture's lock) deletes
    the bytes itself when that step never comes."""
    artifact_id = uuid7()
    await store.put(str(artifact_id), data)
    return artifact_id


async def add_artifact_row(
    session: AsyncSession,
    store: ArtifactStore,
    artifact_id: uuid.UUID,
    *,
    project_id: uuid.UUID,
    created_by: uuid.UUID,
    size_bytes: int,
    media_type: str,
    source_tool: str | None,
    tool_call_id: str | None,
) -> Artifact:
    """`create_artifact`'s row step: the row of bytes `store_artifact_bytes` stored, added and
    flushed (its foreign key locks the project row until the transaction ends)."""
    artifact = Artifact(
        id=artifact_id,
        project_id=project_id,
        scope=ArtifactScope.PROJECT,
        uri=f"/api/v1/projects/{project_id}/artifacts/{artifact_id}/content",
        media_type=media_type,
        size_bytes=size_bytes,
        storage_location=store.backend,
        created_by=created_by,
        source_tool=source_tool,
        tool_call_id=tool_call_id,
    )
    session.add(artifact)
    await session.flush()
    return artifact


def _is_chat_picture(artifact: Artifact) -> bool:
    kept = ("image/", "application/pdf")  # a PDF is a design report's
    return artifact.source_tool in CHAT_PICTURE_TOOLS and artifact.media_type.startswith(kept)


def _is_expired(artifact: Artifact, ttl_seconds: int, *, now: datetime | None = None) -> bool:
    if artifact.retained:  # a `.solus` document is kept, not a hand-off buffer (SOLUSDEV-240)
        return False
    if _is_chat_picture(artifact):
        ttl_seconds = max(ttl_seconds, CHAT_PICTURE_TTL_SECONDS)
    return ensure_utc(artifact.created_at) + timedelta(seconds=ttl_seconds) <= (now or utcnow())


def _ensure_live_and_accessible(
    artifact: Artifact | None,
    *,
    ttl_seconds: int,
    requester_id: uuid.UUID,
    requester_has_project_access: bool,
) -> Artifact:
    """§3/§4 404 semantics: unknown, foreign, soft-deleted (consumed/expired),
    or a PRIVATE artifact you didn't create — all collapse to the SAME 404, so
    there is no existence oracle."""
    if artifact is None or artifact.deleted_at is not None or _is_expired(artifact, ttl_seconds):
        raise APIError(404, "not_found", "Artifact not found")
    if not artifact_is_accessible(
        scope=artifact.scope,
        created_by=artifact.created_by,
        requester_id=requester_id,
        requester_has_project_access=requester_has_project_access,
    ):
        raise APIError(404, "not_found", "Artifact not found")
    return artifact


#: The `source_tool` of a bench run's saved manifest (`livebench/runs/store.save`).
CAPTURE_TOOL = "bench.capture"


#: The `source_tool` of a presence plan's source and binary (`hardware/presence.py` prepare).
PRESENCE_TOOL = "hardware.presence.prepare"

#: The kinds an owner writes (a run's manifest, segment and sensor file, a presence plan's source
#: and binary): an upload never names one, and an import never claims one as its sensor.
OWNED_TOOLS: Final = frozenset(
    {CAPTURE_TOOL, RECORDING_TOOL, RUN_SENSOR_TOOL, PRESENCE_TOOL, LOOK_STILL_TOOL, LOOK_NOTE_TOOL}
    | {TWIN_MESH_TOOL}
)


async def owner_attrs(
    session: AsyncSession, project_id: uuid.UUID, artifact: Artifact
) -> list[dict[str, Any]]:
    """The attrs of the bench run or presence plan that names `artifact` as its saved manifest,
    source or binary (none for any other artifact), whoever asks: they carry the robot's
    visibility keys, which the artifact and every `.solus` copy of it follow (hardware.md §1a)."""
    from solus_api.hardware.presence import KIND as PRESENCE_PLAN  # presence imports this module

    key = str(artifact.id)
    if artifact.source_tool == CAPTURE_TOOL:
        kind = kinds.BENCH_RUN
        named = or_(
            GraphEntity.attrs["checkpoint_id"].astext == key,
            GraphEntity.attrs["summary"]["artifact_id"].astext == key,
        )
    elif artifact.source_tool == PRESENCE_TOOL:
        kind = PRESENCE_PLAN
        named = or_(
            GraphEntity.attrs["source_artifact_id"].astext == key,
            GraphEntity.attrs["binary_artifact_id"].astext == key,
        )
    else:
        return []
    owners = await session.scalars(
        select(GraphEntity.attrs).where(
            GraphEntity.project_id == project_id, GraphEntity.kind == kind, named
        )
    )
    return list(owners)


async def _runs_saved_as(
    session: AsyncSession, project_id: uuid.UUID, artifact_id: uuid.UUID
) -> list[GraphEntity]:
    """The bench run records of the project whose saved manifest is this artifact: their
    checkpoint, or the final manifest a finished run names (`summary.artifact_id`)."""
    key = str(artifact_id)
    runs = await session.scalars(
        select(GraphEntity).where(
            GraphEntity.project_id == project_id,
            GraphEntity.kind == kinds.BENCH_RUN,
            or_(
                GraphEntity.attrs["checkpoint_id"].astext == key,
                GraphEntity.attrs["summary"]["artifact_id"].astext == key,
            ),
        )
    )
    return list(runs)


async def hidden_with_owner(
    session: AsyncSession, project_id: uuid.UUID, artifact: Artifact
) -> bool:
    """SOLUSDEV-326, SOLUSDEV-330 P1 (docs/api/hardware.md §1a): the same 404 as an unknown
    artifact, for a document whose owner withholds it from the viewer. A presence plan's source
    and binary are seen by whoever sees the plan, which carries its robot's keys. A bench run's
    saved manifest is served as it is stored, so nothing can be left out of it: it is withheld
    from a viewer the run routes would refuse, or would answer with anything left out (hardware
    hidden from them, packets only the run's recorder may read), and wherever the run's record
    cannot tell. The run's own rule decides that, never this module
    (`run_visibility.raw_manifest_withheld`). The system view sees all."""
    scope = current_scope(project_id)
    if scope.viewer_id is None:
        return False
    if artifact.source_tool == CAPTURE_TOOL:
        # imported here: the run store imports this module
        from solus_api.livebench.runs.run_visibility import raw_manifest_withheld

        for run in await _runs_saved_as(session, project_id, artifact.id):
            if await raw_manifest_withheld(session, run):
                return True
        return False
    return any(scope.hides(attrs) for attrs in await owner_attrs(session, project_id, artifact))


def _run_file(project_id: uuid.UUID, artifact: Artifact) -> bool:
    """SOLUSDEV-330 P4 (P4 spec 1.8, P4-20): a run's own file — a full-rate segment, or a sensor
    file a run's save marked (`RUN_SENSOR_TOOL`) — is read through the run's routes only, which
    decide what a viewer may decode. Outside the system view it is the 404 of an unknown
    artifact for everyone, its recorder included. The artifact itself answers, so the refusal
    holds whatever its run's attrs say later and after the run is deleted. A sensor file a run
    saved before P4 listed carries no mark and reads as it did. A look's still and note (P7) are
    read through the look's routes only, likewise, and a twin mesh (P8) through the twin's."""
    if current_scope(project_id).viewer_id is None:
        return False
    looks = (LOOK_STILL_TOOL, LOOK_NOTE_TOOL)
    return artifact.source_tool in (RECORDING_TOOL, RUN_SENSOR_TOOL, *looks, TWIN_MESH_TOOL)


async def withheld_from_viewer(
    session: AsyncSession, project_id: uuid.UUID, artifact: Artifact
) -> bool:
    """The one question every generic path asks of an artifact (the artifact routes, filing by
    id, one `.solus` entry by id): its owner withholds it from the viewer (`hidden_with_owner`),
    or it is a run's own file (`_run_file`). The system view sees all."""
    if _run_file(project_id, artifact):
        return True
    return await hidden_with_owner(session, project_id, artifact)


async def get_artifact_metadata(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    artifact_id: uuid.UUID,
    requester_id: uuid.UUID,
    requester_has_project_access: bool,
    ttl_seconds: int,
) -> Artifact:
    artifact = await session.get(Artifact, artifact_id)
    if artifact is not None and artifact.project_id != project_id:
        artifact = None
    if artifact is not None and await withheld_from_viewer(session, project_id, artifact):
        artifact = None
    return _ensure_live_and_accessible(
        artifact,
        ttl_seconds=ttl_seconds,
        requester_id=requester_id,
        requester_has_project_access=requester_has_project_access,
    )


async def read_artifact_content(
    session: AsyncSession,
    store: ArtifactStore,
    *,
    project_id: uuid.UUID,
    artifact_id: uuid.UUID,
    requester_id: uuid.UUID,
    requester_has_project_access: bool,
    ttl_seconds: int,
) -> tuple[bytes, str]:
    """Non-destructive read of an artifact's bytes — the generic HTTP content
    route (docs/api/artifacts.md §4). Scope/TTL/accessibility-checked exactly
    like the metadata route (§3); NEVER consumes or deletes anything.

    Phase 4 H1/M3 fix: this route used to fetch-and-destroy on every GET with
    no role check, so ANY project reader (viewer, share-only) could silently
    destroy a design export by reading it once. One-shot consumption is not a
    property of a generic content-serving route at all — it is now exclusive
    to `consume_tool_artifact`, the bridge acquirer's own internal path."""
    artifact = await get_artifact_metadata(
        session,
        project_id=project_id,
        artifact_id=artifact_id,
        requester_id=requester_id,
        requester_has_project_access=requester_has_project_access,
        ttl_seconds=ttl_seconds,
    )

    from solus_api.storage import ArtifactNotFoundError

    try:
        data = await store.get(str(artifact.id))
    except ArtifactNotFoundError:
        raise APIError(404, "not_found", "Artifact not found") from None
    return data, artifact.media_type


async def fetch_artifact_bytes(
    session: AsyncSession,
    store: ArtifactStore,
    *,
    project_id: uuid.UUID,
    artifact_id: uuid.UUID,
    requester_id: uuid.UUID,
    ttl_seconds: int,
    max_bytes: int,
) -> tuple[Artifact, bytes]:
    """The server-side lazy byte fetch W0-04 §4 describes (SOLUSDEV-252 P6:
    `read_document` rendering a stored PDF). Project-scoped, live-only, the same
    404 collapse as the HTTP routes, and size-capped on the ROW before the store
    is touched — a consumer with a fixed memory budget never reads what it will
    refuse. Non-destructive: nothing here consumes or soft-deletes."""
    artifact = await get_artifact_metadata(
        session,
        project_id=project_id,
        artifact_id=artifact_id,
        requester_id=requester_id,
        requester_has_project_access=True,
        ttl_seconds=ttl_seconds,
    )
    if (artifact.size_bytes or 0) > max_bytes:
        raise APIError(413, "payload_too_large", "Artifact exceeds the size limit for this read")

    from solus_api.storage import ArtifactNotFoundError

    try:
        data = await store.get(str(artifact.id))
    except ArtifactNotFoundError:
        raise APIError(404, "not_found", "Artifact not found") from None
    if len(data) > max_bytes:  # the row lied; the bytes are authoritative
        raise APIError(413, "payload_too_large", "Artifact exceeds the size limit for this read")
    return artifact, data


async def consume_tool_artifact(
    session: AsyncSession,
    store: ArtifactStore,
    *,
    project_id: uuid.UUID,
    team_id: uuid.UUID,
    artifact_id: uuid.UUID,
    requester_id: uuid.UUID,
    source_tool: str,
    tool_call_id: str,
    ttl_seconds: int,
) -> tuple[bytes, str]:
    """THE ONLY artifact consumption path in the codebase (docs/api/artifacts.md
    §4.3, Phase 4 H1/M3 fix). Enforces every one of the six anti-forgery
    conditions before a companion's `tool_result`-referenced `ArtifactRef` is
    ever read, then soft-deletes the row and removes the backing bytes in the
    SAME transaction as the match — one-shot, first consumer wins, mirroring
    the FOR-UPDATE + same-transaction-soft-delete concurrency guarantee this
    replaces (previously `fetch_and_consume_content`, which only enforced
    project scope + accessibility; the three ToolCall-identity checks lived,
    duplicated and incompletely, in `connectors/mcp_acquire.py`).

    Never reachable via HTTP: its callers are `connectors/mcp_acquire.py`'s bridge
    export acquirer and `bridge/service.py:consume_tool_image` (SOL's render of a
    `returns_image` companion export, SOLUSDEV-321 P5), so a companion can never
    trigger consumption of an artifact through any client-facing route.

    All six conditions must hold, or the artifact is left completely
    untouched and a 404 is raised (no existence oracle, same posture as every
    other artifact read):

    1. `artifacts.project_id` == `project_id` (the call's bound project scope),
    2. the project's `team_id` == `team_id` (the call's bound team scope),
    3. `artifacts.created_by` == `requester_id` (the dispatched session user),
    4. `artifacts.source_tool` == `source_tool` (the dispatched `{server}.{tool}`),
    5. `artifacts.tool_call_id` == `tool_call_id` (the dispatched call id),
    6. the artifact is live — not already consumed, not TTL-expired.
    """
    artifact = await session.scalar(
        select(Artifact)
        .where(Artifact.id == artifact_id, Artifact.project_id == project_id)
        .with_for_update()
    )
    if artifact is None or artifact.deleted_at is not None or _is_expired(artifact, ttl_seconds):
        raise APIError(404, "not_found", "Artifact not found")

    project = await session.get(Project, project_id)
    if (
        project is None
        or project.team_id != team_id
        or artifact.created_by != requester_id
        or artifact.source_tool != source_tool
        or artifact.tool_call_id != tool_call_id
    ):
        raise APIError(404, "not_found", "Artifact not found")

    media_type = artifact.media_type
    storage_key = str(artifact.id)
    artifact.deleted_at = utcnow()
    await session.commit()

    from solus_api.storage import ArtifactNotFoundError

    try:
        data = await store.get(storage_key)
    except ArtifactNotFoundError:
        raise APIError(404, "not_found", "Artifact not found") from None
    await store.delete(storage_key)
    return data, media_type


async def sweep_expired_artifacts(
    session: AsyncSession,
    store: ArtifactStore,
    *,
    ttl_seconds: int,
    now: datetime | None = None,
) -> int:
    """ARQ cron target (§4.2): soft-deletes any live artifact past its TTL and
    removes its bytes. Registration is deferred — see the T4c completion
    report (the cron list lives in connectors/worker.py, owned by T4b)."""
    at = now or utcnow()
    cutoff = at - timedelta(seconds=ttl_seconds)
    picture_cutoff = at - timedelta(seconds=max(ttl_seconds, CHAT_PICTURE_TTL_SECONDS))
    # Spelled without NOT(... IN ...): a NULL source_tool must still read as "not a picture".
    not_a_chat_picture = or_(
        Artifact.source_tool.is_(None),
        Artifact.source_tool.not_in(CHAT_PICTURE_TOOLS),
        and_(
            Artifact.media_type.not_like("image/%"),
            Artifact.media_type != "application/pdf",
        ),
    )
    candidates = (
        await session.scalars(
            select(Artifact).where(
                Artifact.deleted_at.is_(None),
                Artifact.retained.is_(False),
                Artifact.created_at <= cutoff,
                or_(not_a_chat_picture, Artifact.created_at <= picture_cutoff),
            )
        )
    ).all()
    for artifact in candidates:
        await store.delete(str(artifact.id))
        artifact.deleted_at = utcnow()
    if candidates:
        await session.commit()
    return len(candidates)


class FixedWindowLimiter:
    """Reusable per-key fixed-window counter — mirrors `core.ratelimit`'s
    bucket-key mechanics (SOLUSDEV-100 T4c) for named budgets that don't fit
    that ASGI middleware's per-path shape (a per-team accepted-BYTE budget, a
    per-user upload-request budget).

    Two known limits, both intentional for v1 (Phase 4 M2 — documented here,
    not silently left as a surprise): (a) **per-process, in-memory** — a
    multi-instance API deployment gets one independent counter per instance,
    so the real enforced limit is `limit * instance_count`; a shared Redis
    counter is the named follow-up when the API goes multi-instance (mirrors
    `bridge_revocation_poll_seconds`'s own documented single-instance gap).
    (b) counters are pruned lazily on `bump` — see `_evict_stale` — so memory
    stays bounded by the number of DISTINCT keys seen in the CURRENT window,
    never by the lifetime count of every key this process has ever seen."""

    def __init__(self, window_seconds: int = 60) -> None:
        self._window_seconds = window_seconds
        self._counters: dict[str, tuple[int, int]] = {}

    def bump(self, key: str, amount: int = 1) -> int:
        window = int(time.time()) // self._window_seconds
        self._evict_stale(window)
        stored_window, count = self._counters.get(key, (window, 0))
        if stored_window != window:
            count = 0
        count += amount
        self._counters[key] = (window, count)
        return count

    def _evict_stale(self, current_window: int) -> None:
        """Drop every counter from a window before the current one. Without
        this (Phase 4 M2), a key is added on first use and NEVER removed — a
        limiter driven by untrusted, high-cardinality keys (per-user ids,
        per-team ids) grows without bound for the life of the process."""
        stale_keys = [
            key for key, (window, _count) in self._counters.items() if window != current_window
        ]
        for key in stale_keys:
            del self._counters[key]
