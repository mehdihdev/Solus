"""SOLUSDEV-330 P8-07: twin meshes (spec 1.12; docs/api/bench-scene.md "The twin").

One row per CAD element at one export revision; its bytes a retained, owned artifact made once
from the export the source's connector stored at sync time (its `stored_export` hook: no call), in
the bounded child, as an ARQ job or in this process's bounded runner. A job builds no connector
client, enqueues no sync and never raises; a failure is logged by row id and exception class only.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Final, NamedTuple, cast
from uuid import UUID

from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.connectors import step_parser, step_tessellation
from solus_api.connectors.registry import UnknownConnectorError
from solus_api.graph import kinds
from solus_api.graph.read_scope import resolve_scope
from solus_api.livebench.twin import twin_types as tt
from solus_api.models import (
    Artifact,
    ArtifactScope,
    CadTwinMesh,
    Domain,
    GraphEntity,
    Source,
    SourceStatus,
    User,
    utcnow,
)
from solus_api.services.artifacts import TWIN_MESH_TOOL, store_artifact_bytes
from solus_api.services.connections import account_ref_for
from solus_api.services.events import emit_event

if TYPE_CHECKING:
    from solus_api.connectors.integration_cache import IntegrationCache
    from solus_api.connectors.registry import ConnectorRegistry
    from solus_api.deps import ProjectContext
    from solus_api.storage import ArtifactStore

logger = logging.getLogger("solus.livebench.twin.meshes")

MESH_JOB_NAME: Final = "twin_mesh_prepare"  # the ARQ function (`connectors/worker.py`)
_TM_ATTRS: Final = ("document_id", "element_id", "export_revision", "export_fingerprint")
_TM_ID: Final = re.compile(tt.TWIN_ID_PATTERN)
_TM_RULES: Final = (_TM_ID, _TM_ID, _TM_ID, re.compile(r"^[\x20-\x7e]{1,128}$"))  # = the hook's
_TM_LEAF: Final = (kinds.PART, Domain.MECHANICAL, "connector", False)
_TM_NOT_CONNECTED: Final = (SourceStatus.PENDING, SourceStatus.DISCONNECTED)
_TM_STALE: Final = timedelta(seconds=tt.MESH_QUEUED_STALE_SECONDS)
_TM_FLOATS: Final = 9  # per triangle
_TM_PROCESS: dict[str, TwinMeshJobs] = {}  # this process's one runner (`process_runner`)
_TmScope = tuple[UUID, UUID, UUID | None]  # (project_id, team_id, requested_by)
_TmRefused = list[tuple[UUID, tt.TwinReason]]


class _TmElement(NamedTuple):  # a mesh row's key besides its project and team (column names)
    source_id: UUID
    document_key: str
    element_key: str
    export_revision: str
    export_fingerprint: str


@dataclass(frozen=True)
class MeshRequestDone:
    """Counts, rows to dispatch after the commit, nodes refused at once, a full team queue."""

    out: tt.MeshRequestOut
    dispatch: tuple[UUID, ...] = ()
    refused: tuple[tuple[UUID, tt.TwinReason], ...] = ()
    team_busy: bool = False


@dataclass(frozen=True)
class BodyMesh:
    """A body's mesh, or why it has no ready one (`TwinBody.mesh` and `TwinBody.reason`)."""

    mesh: tt.TwinMeshRef | None
    reason: tt.TwinReason | None


@dataclass(frozen=True)
class MeshJobDeps:
    """What a job needs, from the API's app state or the worker's ARQ context."""

    sessionmaker: async_sessionmaker[AsyncSession]
    registry: ConnectorRegistry
    cache: IntegrationCache | None
    artifact_store: ArtifactStore

    @classmethod
    def of_app(cls, state: Any) -> MeshJobDeps:
        cache = getattr(state, "integration_cache", None)
        return cls(state.sessionmaker, state.connector_registry, cache, state.artifact_store)

    @classmethod
    def of_worker(cls, ctx: Mapping[str, Any]) -> MeshJobDeps:
        cache = ctx.get("integration_cache")
        return cls(ctx["sessionmaker"], ctx["registry"], cache, ctx["artifact_store"])


@dataclass(frozen=True)
class _TmOutcome:
    status: tt.MeshStatus
    reason: tt.TwinReason | None = None
    mesh: dict[str, Any] | None = None
    counts: tuple[int, ...] = ()


def _tm_identity(node: GraphEntity) -> tuple[_TmElement, str] | None:
    """The leaf's mesh row and occurrence key; None when an attr is missing or malformed."""
    values = [node.attrs.get(name) for name in _TM_ATTRS]
    rules = zip(values, _TM_RULES, strict=True)
    if node.source_id is None or not all(isinstance(v, str) and r.fullmatch(v) for v, r in rules):
        return None
    prefix, ref = f"{values[0]}:{values[1]}:", node.external_ref or ""
    key = ref.removeprefix(prefix) if ref.startswith(prefix) else ""
    if not 0 < len(key) <= tt.TWIN_KEY_MAX_CHARS:
        return None
    return _TmElement(node.source_id, *map(str, values)), key


def _tm_element(row: CadTwinMesh) -> _TmElement:
    return _TmElement(*(getattr(row, name) for name in _TmElement._fields))


def _tm_refusal(source: Source | None, reader: bool) -> tt.TwinReason | None:
    """Why no mesh can be made now (1.12's order), or None."""
    if source is None or source.status in _TM_NOT_CONNECTED:
        return "connection_revoked"
    return None if reader else "no_geometry_here"


async def _tm_rows(db: AsyncSession, scope: _TmScope, elements: Iterable[_TmElement]) -> Any:
    """`{element: row}` of this project and team."""
    wanted = list(elements)
    identity = tuple_(*(getattr(CadTwinMesh, name) for name in _TmElement._fields))
    scoped = (CadTwinMesh.project_id == scope[0], CadTwinMesh.team_id == scope[1])
    rows = await db.scalars(select(CadTwinMesh).where(*scoped, identity.in_(wanted)))
    return {_tm_element(row): row for row in rows} if wanted else {}


async def _tm_sources(db: AsyncSession, scope: _TmScope, ids: Iterable[UUID | None]) -> Any:
    """`{source_id: source}` of this project and team."""
    scoped = (Source.id.in_(set(ids)), Source.project_id == scope[0], Source.team_id == scope[1])
    return {row.id: row for row in await db.scalars(select(Source).where(*scoped))}


def _tm_body(key: str, row: CadTwinMesh) -> BodyMesh:
    counts = {entry.get("key"): entry.get("triangles") for entry in row.keys}
    if key not in counts:
        return BodyMesh(mesh=None, reason="over_twin_cap")
    ready = row.status == "ready"
    count = counts[key] if ready and isinstance(counts[key], int) else None
    ref = {"mesh_id": row.id, "key": key, "status": row.status, "triangles": count}
    reason = None if ready else ("preparing" if row.status == "queued" else row.reason)
    return BodyMesh(mesh=tt.TwinMeshRef.model_validate(ref), reason=cast(tt.TwinReason, reason))


async def body_meshes(
    session: AsyncSession, *, project_id: UUID, team_id: UUID, leaves: Sequence[GraphEntity]
) -> dict[UUID, BodyMesh]:
    """Each leaf's mesh at its node's current export revision, or why it has none (1.12)."""
    scope: _TmScope = (project_id, team_id, None)
    identities = {leaf.id: _tm_identity(leaf) for leaf in leaves}
    elements = {identity[0] for identity in identities.values() if identity is not None}
    rows = await _tm_rows(session, scope, elements)
    sources = await _tm_sources(session, scope, (el.source_id for el in elements))
    reader, answer = step_parser.step_reader_available(), {}
    for leaf in leaves:
        identity = identities[leaf.id]
        row = rows.get(identity[0]) if identity is not None else None
        why = _tm_refusal(sources.get(leaf.source_id), reader) or "no_stored_geometry"
        answer[leaf.id] = _tm_body(identity[1], row) if identity and row else BodyMesh(None, why)
    return answer


async def _tm_insert(session: AsyncSession, scope: _TmScope, el: _TmElement) -> UUID | None:
    """One queued row with the element's first `MESH_ELEMENT_MAX_KEYS` leaves at this revision
    in key order (`ON CONFLICT DO NOTHING`); its id, or None when it existed."""
    prefix = f"{el.document_key}:{el.element_key}:"
    same = {"is_assembly": False, **dict(zip(_TM_ATTRS, el[1:], strict=True))}
    refs = await session.scalars(
        select(GraphEntity.external_ref)
        .where(
            GraphEntity.project_id == scope[0],
            GraphEntity.source_id == el.source_id,
            GraphEntity.deleted_at.is_(None),
            GraphEntity.kind == kinds.PART,
            GraphEntity.external_ref.startswith(prefix, autoescape=True),
            GraphEntity.attrs.contains(same),
        )
        .order_by(GraphEntity.external_ref.collate("C"))
        .limit(tt.MESH_ELEMENT_MAX_KEYS)
    )
    found = (ref.removeprefix(prefix) for ref in refs if ref is not None)
    keys = dict.fromkeys(key for key in found if 0 < len(key) <= tt.TWIN_KEY_MAX_CHARS)
    who = {"project_id": scope[0], "team_id": scope[1], "requested_by": scope[2]}
    row = {**who, **el._asdict(), "keys": [{"key": k, "triangles": None} for k in keys]}
    statement = insert(CadTwinMesh).values(**row, status="queued")
    statement = statement.on_conflict_do_nothing(constraint="uq_cad_twin_meshes_export")
    return cast(UUID | None, await session.scalar(statement.returning(CadTwinMesh.id)))


async def _tm_team_busy(session: AsyncSession, team_id: UUID) -> bool:
    queued = (CadTwinMesh.status == "queued", CadTwinMesh.updated_at >= utcnow() - _TM_STALE)
    held = select(func.count()).select_from(CadTwinMesh).where(CadTwinMesh.team_id == team_id)
    return int(await session.scalar(held.where(*queued)) or 0) >= tt.MESH_QUEUED_PER_TEAM


async def _tm_askable(
    session: AsyncSession, scope: _TmScope, leaves: Sequence[GraphEntity]
) -> tuple[list[_TmElement], _TmRefused]:
    """The elements a mesh can be made for now, and every leaf refused at once with its reason."""
    refused: _TmRefused = []
    groups: dict[_TmElement, list[UUID]] = {}
    for leaf in leaves:
        identity = _tm_identity(leaf)
        if identity is None:
            refused.append((leaf.id, "no_stored_geometry"))
        else:
            groups.setdefault(identity[0], []).append(leaf.id)
    sources = await _tm_sources(session, scope, (el.source_id for el in groups))
    reader, asked = step_parser.step_reader_available(), []
    for el, ids in groups.items():
        reason = _tm_refusal(sources.get(el.source_id), reader)
        if reason is None:
            asked.append(el)
        refused.extend((node_id, reason) for node_id in ids if reason is not None)
    return asked, refused


async def queue_element_meshes(
    session: AsyncSession, *, scope: _TmScope, leaves: Sequence[GraphEntity], capped: bool
) -> MeshRequestDone:
    """`request_meshes`' body for leaves already read in the asker's view; `capped` applies the
    per-team cap (a person asks; the sync-time capture asks as the system). The caller commits,
    then dispatches."""
    asked, refused = await _tm_askable(session, scope, leaves)
    existing: dict[_TmElement, CadTwinMesh] = await _tm_rows(session, scope, asked)
    old = utcnow() - _TM_STALE
    stale = [row for row in existing.values() if row.status == "queued" and row.updated_at < old]
    new = [el for el in asked if el not in existing]
    if capped and (new or stale) and await _tm_team_busy(session, scope[1]):
        return MeshRequestDone(tt.MeshRequestOut(queued=0, ready=0, refused=0), team_busy=True)
    inserted = [await _tm_insert(session, scope, el) for el in new]
    for row in stale:
        row.updated_at = utcnow()
    await session.flush()
    statuses = [row.status for row in existing.values()]
    counts = {status: statuses.count(status) for status in ("queued", "ready", "refused")}
    counts["queued"], counts["refused"] = (
        counts["queued"] + len(new),
        counts["refused"] + len(refused),
    )
    out = tt.MeshRequestOut(**counts)
    dispatch = tuple(row_id for row_id in inserted if row_id is not None)
    return MeshRequestDone(out, dispatch + tuple(row.id for row in stale), tuple(refused))


async def request_meshes(
    session: AsyncSession, ctx: ProjectContext, node_ids: Sequence[UUID]
) -> MeshRequestDone:
    """Rows for the visible leaves among `node_ids` (1.12), read in the asker's scope."""
    scope = await resolve_scope(session, ctx.project.id, ctx.user.id)
    live = (GraphEntity.id.in_(set(node_ids)), GraphEntity.deleted_at.is_(None))
    nodes = await session.scalars(select(GraphEntity).where(*live, scope.entity_predicate()))
    ordered = sorted(nodes, key=lambda node: node.id)
    shapes = ((n, (n.kind, n.domain, n.origin, n.attrs.get("is_assembly"))) for n in ordered)
    leaves = [node for node, shape in shapes if shape == _TM_LEAF]
    who = (ctx.project.id, ctx.team.id, ctx.user.id)
    return await queue_element_meshes(session, scope=who, leaves=leaves, capped=True)


async def _tm_read(deps: MeshJobDeps, row_id: UUID) -> tuple[CadTwinMesh, str | None] | None:
    """The queued row (detached, read only) and its export through the source's connector hook
    (found with `getattr`, built by the plain factory: no client, no credential, no call)."""
    async with deps.sessionmaker() as session:
        row = await session.get(CadTwinMesh, row_id)
        if row is None or row.status != "queued":
            return None
        scoped = (Source.project_id == row.project_id, Source.team_id == row.team_id)
        source = await session.scalar(select(Source).where(Source.id == row.source_id, *scoped))
    try:
        connector = None if source is None else deps.registry.create(source.type.value)
    except UnknownConnectorError:
        connector = None
    hook = getattr(connector, "stored_export", None)
    if source is None or hook is None:
        return row, None
    attrs = dict(zip(_TM_ATTRS, _tm_element(row)[1:], strict=True))
    export = await hook(deps.cache, account_ref_for(source), attrs)
    return row, export if isinstance(export, str) and export else None


def _tm_counts(mesh: Any, keys: Sequence[str]) -> tuple[int, ...]:
    """Triangles per key; ValueError when the child's answer is not the keys' meshes."""
    if not isinstance(mesh, dict) or set(mesh) != set(keys):
        raise ValueError("mesh keys differ")
    vertices = [mesh[key].get("vertices") if isinstance(mesh[key], dict) else None for key in keys]
    if any(not isinstance(v, list) or not v or len(v) % _TM_FLOATS for v in vertices):
        raise ValueError("mesh vertices malformed")
    return tuple(len(cast(list[Any], v)) // _TM_FLOATS for v in vertices)


async def _tm_tessellate(row: CadTwinMesh, export: str | None) -> _TmOutcome:
    if export is None:
        return _TmOutcome("refused", "no_stored_geometry")
    if len(export.encode()) > step_tessellation.MAX_BYTES:  # the child is not started
        return _TmOutcome("refused", "too_large")
    keys = [str(entry.get("key")) for entry in row.keys]
    failure: Exception
    reason: tt.TwinReason
    try:
        mesh = await step_tessellation.tessellate_isolated(export, keys)
        return _TmOutcome("ready", mesh=mesh, counts=_tm_counts(mesh, keys))
    except (step_tessellation.CadGeometryError, TimeoutError) as exc:
        failure, reason = exc, "too_detailed"
    except Exception as exc:  # noqa: BLE001 - any other refusal or crash of the child
        failure, reason = exc, "unreadable"
    logger.warning("twin mesh %s refused %s: %s", row.id, reason, type(failure).__name__)
    return _TmOutcome("refused", reason)


async def _tm_artifact(
    db: AsyncSession, store: ArtifactStore, row: CadTwinMesh, data: bytes
) -> UUID:
    """The mesh JSON as a retained, owned artifact of the project (bytes first, then the row)."""
    artifact_id = await store_artifact_bytes(store, data)
    uri = f"/api/v1/projects/{row.project_id}/artifacts/{artifact_id}/content"
    artifact = Artifact(id=artifact_id, project_id=row.project_id, scope=ArtifactScope.PROJECT)
    artifact.uri, artifact.media_type, artifact.size_bytes = uri, "application/json", len(data)
    artifact.storage_location, artifact.created_by = store.backend, row.requested_by
    artifact.source_tool, artifact.retained = TWIN_MESH_TOOL, True
    db.add(artifact)
    await db.flush()
    return artifact_id


async def _tm_finish(deps: MeshJobDeps, job: CadTwinMesh, outcome: _TmOutcome) -> None:
    """The outcome on the row, still queued, and `bench.twin_mesh_prepared` as its requester."""
    async with deps.sessionmaker() as session:
        scoped = (CadTwinMesh.project_id == job.project_id, CadTwinMesh.team_id == job.team_id)
        mine = select(CadTwinMesh).where(CadTwinMesh.id == job.id, *scoped)
        row = await session.scalar(mine.with_for_update())
        if row is None or row.status != "queued":
            return
        if outcome.mesh is not None:
            data = json.dumps(outcome.mesh).encode()
            row.artifact_id = await _tm_artifact(session, deps.artifact_store, row, data)
            pairs = zip((str(e.get("key")) for e in row.keys), outcome.counts, strict=True)
            row.keys = [{"key": key, "triangles": count} for key, count in pairs]
            row.triangles = sum(outcome.counts)
        row.status, row.reason = outcome.status, outcome.reason
        logger.info("twin mesh %s ended %s (%s)", row.id, row.status, row.reason)
        user = None if row.requested_by is None else await session.get(User, row.requested_by)
        payload: dict[str, Any] = {"mesh_id": str(row.id), "status": row.status}
        payload |= {"reason": row.reason, "triangles": row.triangles}
        if user is not None:
            name, team = "bench.twin_mesh_prepared", row.team_id
            emit_event(
                session,
                user=user,
                event_type=name,
                team_id=team,
                project_id=row.project_id,
                payload=payload,
            )
        await session.commit()


async def prepare_mesh(deps: MeshJobDeps, row_id: UUID | str) -> None:
    """One job (the runner's and `twin_mesh_prepare`'s body): a queued row becomes `ready` with
    its artifact, or `refused` with its reason. Never raises; a cancellation still propagates."""
    try:
        target = UUID(str(row_id))
    except ValueError:
        logger.warning("twin mesh job refused: malformed row id")
        return
    try:
        read = await _tm_read(deps, target)
        if read is not None:
            await _tm_finish(deps, read[0], await _tm_tessellate(*read))
    except Exception as exc:  # noqa: BLE001 - a job never raises
        logger.error("twin mesh %s job failed: %s", target, type(exc).__name__)


class TwinMeshJobs:
    """This process's bounded runner: `MESH_QUEUE_MAX` waiting, `MESH_JOBS_AT_ONCE` running,
    each job in an empty context (the system view)."""

    def __init__(self) -> None:
        self._queue: asyncio.Queue[tuple[MeshJobDeps, UUID]] = asyncio.Queue(tt.MESH_QUEUE_MAX)
        self._tasks: list[asyncio.Task[None]] = []
        self._closed = False

    def submit(self, deps: MeshJobDeps, row_id: UUID) -> bool:
        """Queue one job; False when the runner is full or closed (the route's 429)."""
        try:
            if self._closed:
                return False
            self._queue.put_nowait((deps, row_id))
        except asyncio.QueueFull:
            logger.warning("twin mesh runner full: row %s not queued", row_id)
            return False
        loop, empty = asyncio.get_running_loop(), contextvars.Context
        drains = range(tt.MESH_JOBS_AT_ONCE - len(self._tasks))
        self._tasks += [loop.create_task(self._drain(), context=empty()) for _ in drains]
        return True

    async def _drain(self) -> None:
        while True:
            deps, row_id = await self._queue.get()
            try:
                await prepare_mesh(deps, row_id)
            except Exception as exc:  # noqa: BLE001 - the runner outlives any one job
                logger.error("twin mesh runner job %s failed: %s", row_id, type(exc).__name__)
            finally:
                self._queue.task_done()

    async def aclose(self) -> None:
        """Cancel the running job (its child is killed) and drop what waits."""
        self._closed = True
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []


def process_runner() -> TwinMeshJobs:
    """This process's one runner, made on first use."""
    return _TM_PROCESS.get("runner") or _TM_PROCESS.setdefault("runner", TwinMeshJobs())


async def close_process_runner() -> None:
    """The shutdown path's call; a no-op when no runner was made."""
    runner = _TM_PROCESS.pop("runner", None)
    if runner is not None:
        await runner.aclose()


async def dispatch_mesh_jobs(
    row_ids: Sequence[UUID], *, arq_pool: Any = None, deps: MeshJobDeps | None = None
) -> bool:
    """One ARQ job per row with a pool (`routers/sources.py:_dispatch_sync`'s rule), else this
    process's runner; False when the runner refused one (full). Called after the commit."""
    if arq_pool is not None:
        for row_id in row_ids:
            await arq_pool.enqueue_job(MESH_JOB_NAME, str(row_id), _job_id=f"twin-mesh:{row_id}")
        return True
    if deps is None:
        raise ValueError("a mesh dispatch needs an ARQ pool or the job's dependencies")
    runner = process_runner()
    return all([runner.submit(deps, row_id) for row_id in row_ids])
