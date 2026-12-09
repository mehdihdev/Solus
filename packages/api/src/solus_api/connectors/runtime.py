"""Sync executor — runs a connector against a Source and lands the result in
the graph (SOLUSDEV-103). The shared seam every connector flows through.

State persistence: each run creates a Sync record, updates the Source's status
/cursor/last_error, and (when driven by an endpoint) resolves a linked Job.
Graph writes are upserts keyed on (source_id, external_ref) so re-syncs update
rather than duplicate, and stale connector-owned rows are soft-deleted (ADR-027
graph-as-living-documentation), never physically removed.

Heavy work runs as a background job (ADR-005), never in the request path —
the API enqueues this; the ARQ worker (and a dev inline fallback) invokes it.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Final

from solus_contracts.relations import normalize_domain_pair
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.connectors.code_content import read_software
from solus_api.connectors.contracts import (
    AuthKind,
    Connector,
    ConnectorError,
    Credentials,
    OAuthConnector,
    SyncContext,
    SyncResult,
)
from solus_api.connectors.github_app import is_installation_ref, resolve_installation_credentials
from solus_api.connectors.scoped_apply import live_unit_edges, live_unit_entities, scope_sync_result
from solus_api.connectors.secrets import SecretNotFoundError, SecretStore
from solus_api.connectors.sync_events import emit_sync_outcome
from solus_api.graph import kinds
from solus_api.graph.inference import infer_after_sync
from solus_api.graph.live import graph_changed_frame
from solus_api.graph.read_scope import IN_GRAPH, ONBOARDED_BY
from solus_api.models import (
    Activity,
    Domain,
    GraphEdge,
    GraphEntity,
    Job,
    JobStatus,
    Source,
    SourceStatus,
    SourceType,
    Sync,
    SyncTrigger,
    utcnow,
)
from solus_api.services.activity import record_activity
from solus_api.services.environment_divergence import recompute_divergences_guarded
from solus_api.services.local_links import reconcile_local_links

if TYPE_CHECKING:
    from datetime import datetime

    from solus_api.connectors.registry import ConnectorRegistry

logger = logging.getLogger("solus.connectors.runtime")

#: Sources whose sync can move a local clone ↔ code-host repo link (SOLUSDEV-249).
_LINKABLE_TYPES: Final = frozenset({SourceType.LOCAL, SourceType.GITHUB, SourceType.GITLAB})

#: Bounds for the persisted, API-visible `last_error` payload (§7 — bound
#: message sizes; a connector/provider error must not round-trip unbounded
#: text into every source list).
ERROR_CODE_MAX = 128
ERROR_MESSAGE_MAX = 1024

#: Shown for non-ConnectorError failures instead of raw exception text, which
#: can echo SQL statements, bound parameters, or ingested content back to the
#: UI (SOLUSDEV-114 security review). The full detail stays in server logs.
INTERNAL_SYNC_ERROR_MESSAGE = "Internal sync error — details are in the server logs."

#: A source whose secret_ref points at nothing (e.g. the token lived in the
#: in-memory dev store and evaporated on restart). Actionable, and it must not
#: echo the opaque ref itself — that's what SecretNotFoundError carries.
MISSING_CREDENTIALS_MESSAGE = (
    "The stored credentials for this source could not be found — "
    "disconnect and reconnect it to store a new token."
)

#: Attrs Solus writes on a connector's own rows, which a re-sync must not wipe (M118/M126/M148):
#: `expected` (`simulation/sim_facts.py` records a sim result's values), `motifs`
#: (`checkers/netlist_motifs.py`, recomputed by the triggered matrix run), `motif_labels`
#: (`agent/tools/label_motifs.py`), `sim_asked` (`agent/tools/simulate.py`) and `measured`
#: (`livebench/runs/baseline_setting.py`). A key the connector itself emits still wins — except
#: who sees hardware (`in_graph`, `onboarded_by`; SOLUSDEV-326) and `measured` (SOLUSDEV-330),
#: which untrusted connector content can neither set nor clear.
VISIBILITY_ATTR_KEYS: Final = (IN_GRAPH, ONBOARDED_BY)
CONNECTOR_BLOCKED_ATTR_KEYS: Final = (*VISIBILITY_ATTR_KEYS, "measured")
SOLUS_OWNED_ATTR_KEYS: Final = (
    "expected",
    "motifs",
    "motif_labels",
    "sim_asked",
    "measured",
    *VISIBILITY_ATTR_KEYS,
)


def _with_solus_owned(row: GraphEntity | None, props: dict[str, Any]) -> dict[str, Any]:
    """`props` over the Solus-owned attrs `row` holds (none for a new row)."""
    held = row.attrs if row is not None else {}
    emitted = {k: v for k, v in props.items() if k not in CONNECTOR_BLOCKED_ATTR_KEYS}
    return {**{k: held[k] for k in SOLUS_OWNED_ATTR_KEYS if k in held}, **emitted}


def connector_error_payload(exc: Exception) -> dict[str, str]:
    """API-safe ``{code, message}`` for a sync/connect failure.

    Connector-authored errors pass through bounded; a vanished stored secret
    gets an actionable message; anything else degrades to a generic message so
    internal exception text never reaches a client.
    """
    if isinstance(exc, ConnectorError):
        return {"code": exc.code[:ERROR_CODE_MAX], "message": exc.message[:ERROR_MESSAGE_MAX]}
    if isinstance(exc, SecretNotFoundError):
        return {"code": "missing_credentials", "message": MISSING_CREDENTIALS_MESSAGE}
    return {"code": "sync_error", "message": INTERNAL_SYNC_ERROR_MESSAGE}


class _Counts:
    __slots__ = (
        "entities_created",
        "entities_deleted",
        "entities_updated",
        "relations_created",
        "relations_deleted",
    )

    def __init__(self) -> None:
        self.entities_created = 0
        self.entities_updated = 0
        self.entities_deleted = 0
        self.relations_created = 0
        self.relations_deleted = 0

    @property
    def changed(self) -> bool:
        """Did this sync actually move the graph? (SOLUSDEV-167)

        `entities_deleted` exists for this verdict. Without it a DELETE-ONLY
        sync leaves every counter at zero and reads as "nothing happened" — so
        the live-propagation publish would be suppressed and a teammate would
        never learn entities were removed.
        """
        return bool(
            self.entities_created
            or self.entities_updated
            or self.entities_deleted
            or self.relations_created
            or self.relations_deleted
        )


async def apply_sync_result(
    session: AsyncSession, source: Source, result: SyncResult, *, key_prefix: str | None = None
) -> tuple[_Counts, list[dict[str, str]]]:
    """Reconcile a connector's output into the graph for one source.

    Entities are upserted by external_ref (== the connector's source_key); stale
    ones are soft-deleted (ADR-027 living documentation). Relations are diffed by
    (src, dst, type). Returns counts + non-fatal per-item errors. `key_prefix`: scoped_apply.py.
    """
    result = scope_sync_result(result, key_prefix, source_id=source.id)
    counts = _Counts()
    errors: list[dict[str, str]] = [dict(e) for e in _as_error_dicts(result)]

    # Serialize per SOURCE (SOLUSDEV-167). Below is a read-modify-write: SELECT
    # the live rows, then branch insert/update in Python. Two concurrent syncs of
    # one source both SELECT before either commits, both INSERT, and the loser
    # raises UniqueViolationError on uq_graph_entity_source_ref — the partial
    # unique index turns the race into an error, not into correctness.
    # Transaction-scoped, so it releases on commit; different sources and tenants
    # never contend. Same idiom as fingerprint ingestion and the linker, which
    # take the equivalent lock keyed on project.
    # ponytail: a per-row ON CONFLICT upsert is the upgrade if this ever
    # contends; serializing one source's syncs costs nothing today.
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"sync:{source.id}", 0)))
    )

    existing = (await session.scalars(live_unit_entities(source.id, key_prefix))).all()
    by_key: dict[str, GraphEntity] = {e.external_ref: e for e in existing if e.external_ref}
    seen: set[str] = set()

    for out in result.entities:
        if out.domain.value == "workspace":  # the connector contract's own Domain enum
            # SOLUSDEV-246 ST2 (ADR-027): the workspace layer is Solus-written
            # only; a connector claiming it is refused per item, never landed.
            errors.append(
                {"item": out.source_key, "message": "connectors may not emit the workspace domain"}
            )
            continue
        seen.add(out.source_key)
        row = by_key.get(out.source_key)
        props = _with_solus_owned(row, dict(out.properties))
        hints = dict(out.modality_hints)  # W0-06 fingerprint channel → its own column
        if row is None:
            row = GraphEntity(
                project_id=source.project_id,
                source_id=source.id,
                source_connector=source.type.value,
                origin="connector",
                external_ref=out.source_key,
                kind=out.type,
                domain=out.domain,
                name=out.name,
                attrs=props,
                modality_hints=hints,
            )
            session.add(row)
            by_key[out.source_key] = row
            counts.entities_created += 1
        elif (
            row.name != out.name
            or row.kind != out.type
            or row.domain != out.domain
            or row.attrs != props
            or row.modality_hints != hints
        ):
            row.name = out.name
            row.kind = out.type
            row.domain = out.domain
            row.attrs = props
            row.modality_hints = hints
            row.version += 1
            counts.entities_updated += 1

    await session.flush()  # assign ids to newly inserted entities
    key_to_id = {key: row.id for key, row in by_key.items() if key in seen}
    key_to_domain = {key: row.domain.value for key, row in by_key.items() if key in seen}

    await _reconcile_relations(
        session, source, result, key_to_id, key_to_domain, counts, errors, key_prefix
    )

    # ponytail: soft-deletes THIS source's own stale entities. Cross-source edges
    # (e.g. the fingerprint's same_as links, not built yet) that point at a
    # tombstoned endpoint are not reconciled here — revisit when Feature Area 4
    # starts creating cross-source edges.
    stale = [row for key, row in by_key.items() if key not in seen]
    for row in stale:
        row.deleted_at = utcnow()
        # A tombstone IS a change (SOLUSDEV-167). Without the bump a
        # version-watching consumer sees the row's last live version forever and
        # never learns it was removed.
        row.version += 1
        counts.entities_deleted += 1
    if stale:
        await session.flush()
    return counts, errors


def _as_error_dicts(result: SyncResult) -> list[dict[str, str]]:
    return [{"item": e.item, "message": e.message} for e in result.errors]


async def _reconcile_relations(
    session: AsyncSession,
    source: Source,
    result: SyncResult,
    key_to_id: dict[str, uuid.UUID],
    key_to_domain: dict[str, str],
    counts: _Counts,
    errors: list[dict[str, str]],
    key_prefix: str | None = None,
) -> None:
    # Only CONNECTOR-origin edges are the sync's to reconcile. A `system` edge
    # (SOLUSDEV-249: the local clone's `clone_of` link to its code-host repo)
    # sits under the same source_id but is owned by `services/local_links.py`,
    # which reconciles it after every relevant sync — tombstoning it here would
    # churn it on every pass.
    existing_rels = (await session.scalars(live_unit_edges(source.id, key_prefix))).all()
    existing_map = {(r.src_id, r.dst_id, r.relation_type): r for r in existing_rels}

    desired: dict[tuple[uuid.UUID, uuid.UUID, str], dict[str, object]] = {}
    domain_pairs: dict[tuple[uuid.UUID, uuid.UUID, str], str] = {}
    for rel in result.relations:
        from_id = key_to_id.get(rel.from_key)
        to_id = key_to_id.get(rel.to_key)
        if from_id is None or to_id is None:
            errors.append(
                {
                    "item": f"{rel.from_key} -> {rel.to_key}",
                    "message": "relation endpoint is not an emitted entity",
                }
            )
            continue
        edge = (from_id, to_id, rel.type)
        desired[edge] = dict(rel.properties)
        # domain_pair is derived from the endpoints' domains at write time (W0-05).
        domain_pairs[edge] = normalize_domain_pair(
            key_to_domain[rel.from_key], key_to_domain[rel.to_key]
        )

    for edge, props in desired.items():
        row = existing_map.get(edge)
        if row is None:
            session.add(
                GraphEdge(
                    project_id=source.project_id,
                    source_id=source.id,
                    origin="connector",
                    src_id=edge[0],
                    dst_id=edge[1],
                    relation_type=edge[2],
                    domain_pair=domain_pairs[edge],
                    confidence=1.0,
                    attrs=props,
                )
            )
            counts.relations_created += 1
        elif row.attrs != props or row.domain_pair != domain_pairs[edge]:
            # Same edge key, but its metadata moved: an endpoint's domain changed
            # (→ domain_pair) or RelationOut.properties changed. Keep it current
            # instead of freezing it at first-write.
            row.attrs = props
            row.domain_pair = domain_pairs[edge]
    for edge, row in existing_map.items():
        if edge not in desired:
            row.deleted_at = utcnow()
            counts.relations_deleted += 1
    await session.flush()


def refresh_secret_ref(secret_ref: str) -> str:
    """The SecretStore ref holding a source's OAuth REFRESH token (SOLUS-CAD-01).

    Derived from the access-token ref so the write (`_complete_oauth`) and the
    reads (here, and the post-refresh re-persist) can never drift — the same
    one-definition rule MCP-05's `license_secret_ref` follows. Sources connected
    before this ticket simply have no such secret; that is not an error.
    """
    return f"{secret_ref}/refresh"


async def resolve_credentials(secret_store: SecretStore, secret_ref: str) -> Credentials:
    """Access token plus, when one was stored, the refresh token.

    A reserved `github-app/installation/{id}` ref (SOLUSDEV-216) is never in the store:
    it is dispatched to the App minter, which checks the installation is live and active
    and returns a short-lived token. The SecretStore is not touched for it."""
    if is_installation_ref(secret_ref):
        return await resolve_installation_credentials(secret_ref)
    token = await secret_store.get(secret_ref)
    try:
        refresh_token: str | None = await secret_store.get(refresh_secret_ref(secret_ref))
    except SecretNotFoundError:
        refresh_token = None
    return Credentials(token=token, refresh_token=refresh_token)


#: Back-compat alias for the private name this used to carry.
_resolve_credentials = resolve_credentials


async def call_with_refresh[T](
    *,
    connector: Connector,
    credentials: Credentials,
    secret_store: SecretStore,
    secret_ref: str | None,
    run: Callable[[Credentials], Awaitable[T]],
) -> T:
    """Run `run`, refreshing an expired OAuth token at most ONCE and retrying.

    Onshape access tokens live 60 minutes (SOLUS-CAD-01), so `invalid_credentials`
    is an ordinary, expected outcome rather than a user error — for a sync AND
    for any other authenticated connector call (the document/repo picker is the
    other one; a user editing their selection an hour after connecting would
    otherwise just get a 502). The runtime owns persistence because it holds the
    SecretStore; the connector owns the provider-specific refresh call. Bounded
    to a single attempt so a permanently-broken credential can never spin against
    the token endpoint.
    """
    try:
        return await run(credentials)
    except ConnectorError as exc:
        if (
            exc.code != "invalid_credentials"
            or not isinstance(connector, OAuthConnector)
            # The base `refresh_credentials` REFUSES, so calling it would replace
            # the caller's real `invalid_credentials` with a misleading
            # `oauth_refresh_failed`. GitLab already stores a refresh token
            # without having opted in — gate on the override, not the token.
            or type(connector).refresh_credentials is OAuthConnector.refresh_credentials
            or not credentials.refresh_token
            or not secret_ref
            # An installation token is re-minted, never stored: no write-back, ever.
            or is_installation_ref(secret_ref)
        ):
            raise
        logger.info("refreshing expired %s credentials", connector.provider)
        refreshed = await connector.refresh_credentials(credentials)
        # Persist BOTH, REFRESH TOKEN FIRST: providers that rotate the refresh
        # token (Onshape does, on every use) have already invalidated the old
        # one by now. If the second write fails, this ordering leaves a stale
        # access token beside a VALID refresh token — which the next call
        # self-heals. The reverse ordering would strand the source permanently.
        if refreshed.refresh_token:
            await secret_store.put(refresh_secret_ref(secret_ref), refreshed.refresh_token)
        await secret_store.put(secret_ref, refreshed.token)
        return await run(refreshed)


async def _sync_with_refresh(
    *,
    connector: Connector,
    credentials: Credentials,
    config: dict[str, Any],
    cursor: dict[str, Any],
    secret_store: SecretStore,
    secret_ref: str | None,
) -> SyncResult:
    """Run one sync, refreshing an expired OAuth token at most ONCE.

    The refresh-and-retry mechanics are shared with every other authenticated
    connector call (see `call_with_refresh`); this only supplies the sync.
    """
    return await call_with_refresh(
        connector=connector,
        credentials=credentials,
        secret_store=secret_store,
        secret_ref=secret_ref,
        run=lambda creds: connector.sync(
            SyncContext(credentials=creds, config=config, cursor=cursor)
        ),
    )


def unit_view(
    connector: Any, config: dict[str, Any], cursor: dict[str, Any], key: str | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """A unit's config COPY and cursor entries (P8-26); never widened to the whole source."""
    if key is None:
        return config, cursor
    try:
        return connector.narrow_config(config, key), connector.merge_cursor({}, cursor, key)
    except (AttributeError, ValueError) as exc:
        raise ConnectorError("unit_not_tracked", "This source does not track that unit") from exc


async def run_sync(
    *,
    source_id: uuid.UUID,
    sessionmaker: async_sessionmaker[AsyncSession],
    connector: Connector,
    secret_store: SecretStore,
    trigger: SyncTrigger = SyncTrigger.MANUAL,
    job_id: uuid.UUID | None = None,
    acting_user_id: uuid.UUID | None = None,
    force: bool = False,
    hub: Any | None = None,
    registry: ConnectorRegistry | None = None,
    unit_key: str | None = None,
) -> uuid.UUID | None:
    """Run one sync end-to-end. Records a Sync row and returns its id; failures
    are recorded on the Sync/Source/Job (never raised) so the caller's 202 stands
    and the error is answerable from the records (CLAUDE.md §6). Returns None only
    if the source vanished before the run could start (logged, nothing to record).

    `acting_user_id` (SOLUSDEV-100 T4b, F3) is the resolved user whose bridge
    session (if any) an EDA connector's live acquirer may use — resolution
    happens in `worker.execute_source_sync`; this is logged here purely for
    observability ("why did this sync not use live acquisition?" — CLAUDE.md
    §6), since `connector` is already fully constructed by the time it
    reaches `run_sync`.
    """
    try:
        sync_id, config, cursor, secret_ref = await _begin_sync_cancellable(
            sessionmaker, source_id, trigger, job_id, unit_key
        )
    except Exception:
        logger.exception("sync setup failed for source=%s (deleted before start?)", source_id)
        return None
    logger.info(
        "sync acting_user=%s source=%s sync=%s",
        acting_user_id,
        source_id,
        sync_id,
    )

    probing = True  # a stale unit, like a failed probe, leaves the source usable
    try:
        config, cursor = unit_view(connector, config, cursor, unit_key)
        probing = False
        if connector.auth_kind is AuthKind.NONE:
            # Committed-export connectors (EDA family) carry no tool credential
            # by design (SOLUSDEV-100) — sync runs with empty credentials.
            credentials = Credentials(token="")
        elif not secret_ref:
            raise ConnectorError("no_credentials", "Source has no stored credentials")
        else:
            credentials = await _resolve_credentials(secret_store, secret_ref)
        # An auth-none connector normally has no cheap probe (a committed export
        # IS the sync); one that declares `cheap_probe` (SOLUSDEV-249: the local
        # folder's content digest over the bridge) gets the freshness gate too.
        probes = connector.auth_kind is not AuthKind.NONE or bool(
            getattr(connector, "cheap_probe", False)
        )
        if not force and cursor and probes:
            probing = True
            changed, credentials = await detect_changes_with_refresh(
                connector=connector,
                credentials=credentials,
                config=config,
                cursor=cursor,
                secret_store=secret_store,
                secret_ref=secret_ref,
            )
            probing = False
            if not changed:
                await _commit_skipped(sessionmaker, source_id, sync_id, job_id, unit_key)
                return sync_id
        result = await _sync_with_refresh(
            connector=connector,
            credentials=credentials,
            config=config,
            cursor=cursor,
            secret_store=secret_store,
            secret_ref=secret_ref,
        )
        # SOLUSDEV-321 P6: a code host's ROS packages, read at the synced commit (never fails).
        result = await read_software(connector, credentials, config, result)
    except asyncio.CancelledError:
        await _record_cancelled_sync(sessionmaker, source_id, sync_id, job_id)
        raise
    except Exception as exc:
        await _record_failure(sessionmaker, source_id, sync_id, job_id, exc, probe=probing)
        return sync_id

    try:
        await _commit_success(
            sessionmaker, source_id, sync_id, job_id, result, hub, registry, connector, unit_key
        )
    except asyncio.CancelledError:
        await _record_cancelled_sync(sessionmaker, source_id, sync_id, job_id)
        raise
    except Exception as exc:  # graph-write failure is still a sync failure
        logger.exception("sync apply failed for source=%s", source_id)
        await _record_failure(sessionmaker, source_id, sync_id, job_id, exc)
    return sync_id


SyncGuard = Callable[[AsyncSession, Source], Awaitable[None]]  # P8-30b: raises to refuse
SyncAdmit = Callable[[Source], None]  # P8b U7: a staged begin's check of its locked Source


def _admit_any(_source: Source) -> None:
    """A staged begin with no check of its own."""


#: Set only by `commit_staged_sync` around its begin (a context value, so `_begin_sync` keeps the
#: one signature every sync and every test double calls it with): the staged begin's check of
#: the locked Source, run before anything is written; None for every other sync.
_STAGED_ADMIT: ContextVar[SyncAdmit | None] = ContextVar("staged_admit", default=None)


async def commit_staged_sync(
    sessionmaker: async_sessionmaker[AsyncSession], source_id: uuid.UUID, result: SyncResult, *,
    unit_key: str | None, job_id: uuid.UUID | None, hub: Any | None,
    registry: ConnectorRegistry | None, connector: Any, guard: SyncGuard | None = None,
    seconds: float | None = None, marks_before: datetime | None = None,
    admit: SyncAdmit = _admit_any,
) -> tuple[uuid.UUID, str | None]:  # fmt: skip
    """Land a reviewed `SyncResult` with no call (P8-30, P8-30b), its commit under `guard` within
    `seconds`, clearing marks made up to `marks_before` (when its data was read): the Sync's id
    and None or the failure's code; a cancel is recorded, re-raised. Its begin runs `admit` on
    the locked Source (raising refuses it, nothing written) and never moves a source in ERROR:
    no call is made, so whether the source reads as in error is never this commit's to change."""
    token = _STAGED_ADMIT.set(admit)
    try:
        begin = _begin_sync_cancellable(
            sessionmaker, source_id, SyncTrigger.MANUAL, job_id, unit_key
        )
        sync_id, *_ = await begin
    finally:
        _STAGED_ADMIT.reset(token)
    try:
        async with asyncio.timeout(seconds):
            await _commit_success(
                sessionmaker, source_id, sync_id, job_id, result, hub, registry, connector,
                unit_key, guard=guard, marks_before=marks_before,
            )  # fmt: skip
    except asyncio.CancelledError:
        await _record_cancelled_sync(sessionmaker, source_id, sync_id, job_id)
        raise
    except Exception as exc:  # a stale base, a graph-write failure, the bound: the Sync's failure
        return sync_id, await _record_staged_failure(sessionmaker, source_id, sync_id, job_id, exc)
    return sync_id, None


async def _record_staged_failure(
    sessionmaker: async_sessionmaker[AsyncSession], source_id: uuid.UUID, sync_id: uuid.UUID,
    job_id: uuid.UUID | None, exc: Exception,
) -> str | None:  # fmt: skip
    """The failure's code (past the bound: `timeout`) on the Sync and the Job; the Source, which a
    staged commit never wrote, is freed and keeps `last_error`: the review stays applicable. None,
    changing nothing, when the commit had landed (the end came in the work after it, A23 b)."""
    late = ConnectorError("timeout", "The apply ran past its bound")
    payload = connector_error_payload(late if isinstance(exc, TimeoutError) else exc)
    code, error = payload["code"], type(exc).__name__  # the type, never the text (CAD values)
    async with sessionmaker() as session:
        source = await session.get(Source, source_id, with_for_update=True)
        if (sync := await session.get(Sync, sync_id)) is not None:
            if sync.status is JobStatus.SUCCEEDED:
                logger.warning("staged sync landed: sync=%s late_error=%s", sync_id, error)
                return None
            sync.status, sync.finished_at = JobStatus.FAILED, utcnow()
            sync.errors = [*sync.errors, {"item": "sync", "message": payload["message"]}]
        if source is not None and source.status is SourceStatus.SYNCING:
            source.status = SourceStatus.CONNECTED
        await _mark_job(session, job_id, JobStatus.FAILED, error=dict(payload))
        if source is not None and sync is not None:
            await emit_sync_outcome(
                session, job_id=job_id, source=source, sync=sync, error_code=code
            )
        await session.commit()
    logger.warning(
        "staged sync failed: source=%s sync=%s code=%s error=%s", source_id, sync_id, code, error
    )
    return code


async def _unchanged(
    *,
    connector: Connector,
    credentials: Credentials,
    config: dict[str, object],
    cursor: dict[str, object],
) -> bool:
    """Read the cheap signal; errors propagate without authorizing an export."""
    if not cursor:
        return False  # never synced: there is nothing to compare against
    if connector.auth_kind is AuthKind.NONE:
        # The committed-export (EDA) family has NO cheap signal: its probe is
        # `content_sha` over the FULL export, so `detect_changes` performs the
        # same bridge round-trip / kicad-cli run that `sync()` is about to make.
        # Gating here would HALVE nothing and DOUBLE the changed path. Their
        # saving comes from the sensor upstream (the companion's `change` frame)
        # deciding whether to trigger a sync at all.
        # ponytail: revisit if the export tool ever grows a cheap fingerprint
        # argument — then this branch becomes the same one-call probe as the rest.
        return False
    ctx = SyncContext(credentials=credentials, config=config, cursor=cursor)
    return not await connector.detect_changes(ctx)


async def detect_changes_with_refresh(
    *,
    connector: Connector,
    credentials: Credentials,
    config: dict[str, Any],
    cursor: dict[str, Any],
    secret_store: SecretStore,
    secret_ref: str | None,
) -> tuple[bool, Credentials]:
    """Refresh around the cheap probe and return the credentials it actually used.

    In particular, the following sync must not retry with an already-rotated
    refresh token. All probe errors propagate; absence of evidence never buys
    an export.
    """
    used = credentials

    async def probe(creds: Credentials) -> bool:
        nonlocal used
        used = creds
        return await connector.detect_changes(
            SyncContext(credentials=creds, config=config, cursor=cursor)
        )

    changed = await call_with_refresh(
        connector=connector,
        credentials=credentials,
        secret_store=secret_store,
        secret_ref=secret_ref,
        run=probe,
    )
    return changed, used


def retryable_probe_error(exc: Exception) -> bool:
    """Authentication failures require user action; transport/cache failures defer."""
    return not isinstance(exc, SecretNotFoundError) and not (
        isinstance(exc, ConnectorError)
        and exc.code
        in {
            "invalid_credentials",
            "oauth_refresh_failed",
            "no_credentials",
            "missing_credentials",
            "invalid_config",
            "config_invalid",
            "invalid_repo",
            "invalid_branch",
            "oauth_not_configured",
            "forbidden",
        }
    )


async def _commit_skipped(
    sessionmaker: async_sessionmaker[AsyncSession],
    source_id: uuid.UUID,
    sync_id: uuid.UUID,
    job_id: uuid.UUID | None,
    unit_key: str | None = None,
) -> None:
    """Close out a sync that was not needed.

    This CANNOT be a bare `return` from `run_sync`: `_begin_sync` has already
    committed `Sync.status = RUNNING`, `Source.status = SYNCING` and the Job,
    so returning early would leave the source permanently SYNCING — which 409s
    every manual sync from then on and drops the source out of the change
    sweep, since that selects only CONNECTED. The cursor is deliberately left
    untouched: nothing was read, so there is nothing new to remember.
    """
    async with sessionmaker() as session:
        source = await session.get(Source, source_id)
        sync = await session.get(Sync, sync_id)
        if source is None or sync is None:
            raise ValueError("source/sync vanished mid-run")
        source.status = SourceStatus.CONNECTED
        source.last_synced_at = utcnow()
        source.last_error = None
        sync.status = JobStatus.SUCCEEDED
        sync.unchanged = True  # read as `checked` (SOLUSDEV-330 P8)
        sync.finished_at = utcnow()
        from solus_api.services.node_sync.sync_units import clear_mark

        await clear_mark(session, source_id, unit_key, before=sync.started_at)  # P8-28: A18
        await _mark_job(session, job_id, JobStatus.SUCCEEDED, progress=100)
        await session.commit()
    logger.info("sync skipped (unchanged) source=%s sync=%s", source_id, sync_id)


async def _begin_sync_cancellable(
    sessionmaker: async_sessionmaker[AsyncSession],
    source_id: uuid.UUID,
    trigger: SyncTrigger,
    job_id: uuid.UUID | None,
    unit_key: str | None = None,
) -> tuple[uuid.UUID, dict[str, object], dict[str, object], str | None]:
    setup = asyncio.create_task(_begin_sync(sessionmaker, source_id, trigger, job_id, unit_key))
    try:
        return await asyncio.shield(setup)
    except asyncio.CancelledError:
        # Finish setup before closing its own records: cancellation at commit
        # must not leave an accepted Job/Sync permanently RUNNING.
        try:
            interrupted_id, _, _, _ = await setup
        except Exception:
            logger.exception("sync setup failed during cancellation source=%s", source_id)
        else:
            await _record_cancelled_sync(sessionmaker, source_id, interrupted_id, job_id)
        raise


async def _begin_sync(
    sessionmaker: async_sessionmaker[AsyncSession],
    source_id: uuid.UUID,
    trigger: SyncTrigger,
    job_id: uuid.UUID | None,
    unit_key: str | None = None,
) -> tuple[uuid.UUID, dict[str, object], dict[str, object], str | None]:
    async with sessionmaker() as session:
        source = await session.get(Source, source_id, with_for_update=True)
        if source is None:
            raise ValueError(f"source {source_id} not found")
        if (admit := _STAGED_ADMIT.get()) is not None:
            admit(source)  # a staged begin: refused before anything is written
        sync = Sync(
            source_id=source.id,
            project_id=source.project_id,
            job_id=job_id,
            trigger=trigger,
            status=JobStatus.RUNNING,
            started_at=utcnow(),
            unit_key=unit_key,
        )
        if admit is None or source.status is not SourceStatus.ERROR:  # no call: an error stays
            source.status = SourceStatus.SYNCING
        session.add(sync)
        await _mark_job(session, job_id, JobStatus.RUNNING)
        await session.commit()
        await session.refresh(sync)
        logger.info("sync started source=%s sync=%s trigger=%s", source_id, sync.id, trigger.value)
        return sync.id, dict(source.config), dict(source.cursor), source.secret_ref


#: The history row's domain per connector family (`Activity.domain` is a filter, not a fact
#: about the entities landed); absent for a family that spans several.
_SYNC_DOMAIN: dict[SourceType, str] = {
    SourceType.GITHUB: Domain.CODE.value,
    SourceType.GITLAB: Domain.CODE.value,
    SourceType.LOCAL: Domain.CODE.value,
    SourceType.ROS: Domain.CODE.value,
    SourceType.KICAD: Domain.ELECTRICAL.value,
    SourceType.ALTIUM: Domain.ELECTRICAL.value,
    SourceType.ONSHAPE: Domain.MECHANICAL.value,
    SourceType.FREECAD: Domain.MECHANICAL.value,
}
#: The one entity a sync "is about" when the graph has such a root (a repo, a clone, a
#: folder, a CAD document, an export); else the history row names nothing.
_SOURCE_ROOT_KINDS = (
    kinds.CODE_REPO,
    kinds.LOCAL_CLONE,
    kinds.LOCAL_FOLDER,
    kinds.CAD_DOCUMENT,
    kinds.DESIGN_EXPORT,
)


async def _source_root_entity(session: AsyncSession, source: Source) -> uuid.UUID | None:
    root: uuid.UUID | None = await session.scalar(
        select(GraphEntity.id)
        .where(
            GraphEntity.project_id == source.project_id,
            GraphEntity.source_id == source.id,
            GraphEntity.kind.in_(_SOURCE_ROOT_KINDS),
            GraphEntity.deleted_at.is_(None),
        )
        .order_by(GraphEntity.created_at, GraphEntity.id)
        .limit(1)
    )
    return root


async def _commit_success(
    sessionmaker: async_sessionmaker[AsyncSession],
    source_id: uuid.UUID,
    sync_id: uuid.UUID,
    job_id: uuid.UUID | None,
    result: SyncResult,
    hub: Any | None = None,
    registry: ConnectorRegistry | None = None,
    connector: Any = None,
    unit_key: str | None = None,
    *,
    guard: SyncGuard | None = None,
    marks_before: datetime | None = None,
) -> None:
    async with sessionmaker() as session:
        source = await session.get(Source, source_id)
        sync = await session.get(Sync, sync_id)
        if source is None or sync is None:
            raise ValueError("source/sync vanished mid-run")
        # P8 A23: EVERY commit re-reads its Source under apply_sync_result's own lock, so a unit's
        # cursor merge never writes back another commit's entry it read before that lock.
        key = func.hashtextextended(f"sync:{source_id}", 0)
        await session.execute(select(func.pg_advisory_xact_lock(key)))
        await session.refresh(source)
        if guard is not None:  # P8-30b: a staged commit's compare-and-swap, under the sync lock
            await guard(session, source)
        prefix = None if unit_key is None else connector.unit_key_prefix(unit_key)
        counts, errors = await apply_sync_result(session, source, result, key_prefix=prefix)
        new = dict(result.cursor)  # a unit sync keeps the other units' cursor entries
        source.cursor = connector.merge_cursor(source.cursor, new, unit_key) if prefix else new
        # SOLUSDEV-249: a local clone's `clone_of` edge to its code-host repo is
        # derived from BOTH sides — reconcile it whenever either side moved.
        if source.type in _LINKABLE_TYPES:
            await reconcile_local_links(session, source.project_id)
        # SOLUSDEV-320: edges inferred from what this sync landed, in the same
        # transaction. `infer_after_sync` guards every module; it never fails the sync.
        if registry is not None:
            try:
                await infer_after_sync(
                    session, source.project_id, source_id=source_id, registry=registry
                )
            except Exception:  # noqa: BLE001 — inference is best-effort, the sync stands
                logger.exception(
                    "inference failed project=%s source=%s", source.project_id, source_id
                )
        # SOLUSDEV-320 P5: the environment spec and per-machine divergences follow the
        # graph; guarded the same way, never failing the sync.
        await recompute_divergences_guarded(session, source.project_id)
        source.last_synced_at = utcnow()
        if guard is None or source.status is not SourceStatus.ERROR:  # a staged commit: no call
            source.status, source.last_error = SourceStatus.CONNECTED, None
        sync.status = JobStatus.SUCCEEDED
        sync.entities_created = counts.entities_created
        sync.entities_updated = counts.entities_updated
        sync.relations_created = counts.relations_created
        sync.relations_deleted = counts.relations_deleted
        sync.errors = errors
        sync.finished_at = utcnow()
        from solus_api.services.node_sync.sync_units import clear_mark

        before = marks_before or sync.started_at  # a staged commit's data: its review's fetch
        await clear_mark(session, source_id, unit_key, before=before)  # P8-27, A18, A23
        # SOLUSDEV-320 P5-T7 (solus.md §9): one history row per completed sync, naming the
        # source's root entity when the graph has one.
        root_id = await _source_root_entity(session, source)
        record_activity(
            session,
            team_id=source.team_id,
            activity_type="sync.completed",
            project_id=source.project_id,
            domain=_SYNC_DOMAIN.get(source.type),
            payload={
                "source_id": str(source_id),
                "sync_id": str(sync_id),
                "entities_created": counts.entities_created,
                "entities_updated": counts.entities_updated,
                "relations_created": counts.relations_created,
                "relations_deleted": counts.relations_deleted,
                "errors": len(errors),
            },
            entity_ids=[root_id] if root_id is not None else [],
        )
        await _mark_job(session, job_id, JobStatus.SUCCEEDED, progress=100)
        await emit_sync_outcome(session, job_id=job_id, source=source, sync=sync)
        await session.commit()
        project_id = source.project_id
        logger.info(
            "sync ok source=%s sync=%s created=%d updated=%d rels=+%d/-%d errors=%d",
            source_id,
            sync_id,
            counts.entities_created,
            counts.entities_updated,
            counts.relations_created,
            counts.relations_deleted,
            len(errors),
        )
    # AFTER the commit, and in its own guard (SOLUSDEV-167). Publishing inside
    # the transaction would let a subscriber refetch pre-commit state, and
    # publishing unguarded would be worse: `_commit_success` is called inside
    # `run_sync`'s try/except, so a dead Redis or a closed socket would flip an
    # ALREADY-COMMITTED successful sync to FAILED. Fan-out is never worth a lie
    # about whether the sync worked.
    #
    # Gated on `counts.changed` so a no-op sync does not wake every open session
    # — which is also why `_Counts` had to learn about deletions: a delete-only
    # sync leaves every other counter at zero.
    if hub is not None and counts.changed:
        try:
            await hub.publish(
                project_id,
                graph_changed_frame(
                    project_id=project_id,
                    source_id=source_id,
                    sync_id=sync_id,
                    counts=counts,
                    at=utcnow().isoformat(),
                ),
            )
        except Exception:  # noqa: BLE001 — see above
            logger.exception("graph fan-out failed source=%s (sync stands)", source_id)
    # SOLUSDEV-321 P6: a code source's creator's expertise follows it, after the commit and
    # guarded inside (`recompute_after_sync` never raises), so the sync stands whatever it does.
    from solus_api.agent.expertise import recompute_after_sync

    await recompute_after_sync(sessionmaker, source_id)


async def _record_cancelled_sync(
    sessionmaker: async_sessionmaker[AsyncSession],
    source_id: uuid.UUID,
    sync_id: uuid.UUID,
    job_id: uuid.UUID | None,
) -> None:
    """Close only this canceled run; never overwrite a successor's source state."""
    error = {"code": "sync_cancelled", "message": "Synchronization was interrupted; retry later"}
    async with sessionmaker() as session:
        source = await session.get(Source, source_id, with_for_update=True)
        sync = await session.get(Sync, sync_id)
        if sync is None or sync.status is not JobStatus.RUNNING:
            return  # a committed successful result remains successful
        sync.status = JobStatus.FAILED
        sync.errors = [*sync.errors, {"item": "sync", "message": error["message"]}]
        sync.finished_at = utcnow()
        await _mark_job(session, job_id, JobStatus.FAILED, error=dict(error))
        latest = await session.scalar(
            select(Sync.id)
            .where(Sync.source_id == source_id)
            .order_by(Sync.created_at.desc(), Sync.id.desc())
            .limit(1)
        )
        if source is not None and latest == sync_id and source.status is SourceStatus.SYNCING:
            source.status = SourceStatus.CONNECTED
            source.last_error = dict(error)
        await session.commit()


async def _outcome_changed(session: AsyncSession, source: Source, code: str) -> bool:
    """False when this source's latest sync history row is already a failure with `code`."""
    latest = (
        await session.execute(
            select(Activity.type, Activity.payload)
            .where(
                Activity.team_id == source.team_id,
                Activity.project_id == source.project_id,
                Activity.type.in_(("sync.completed", "sync.failed")),
                Activity.payload["source_id"].astext == str(source.id),
            )
            .order_by(Activity.created_at.desc(), Activity.id.desc())
            .limit(1)
        )
    ).first()
    return latest is None or latest.type != "sync.failed" or latest.payload.get("code") != code


async def _record_failure(
    sessionmaker: async_sessionmaker[AsyncSession],
    source_id: uuid.UUID,
    sync_id: uuid.UUID,
    job_id: uuid.UUID | None,
    exc: Exception,
    *,
    probe: bool = False,
) -> None:
    payload = connector_error_payload(exc)
    # Log the FULL exception text — only the sanitized payload is persisted.
    logger.warning(
        "sync failed source=%s sync=%s code=%s: %s", source_id, sync_id, payload["code"], exc
    )
    async with sessionmaker() as session:
        source = await session.get(Source, source_id)
        sync = await session.get(Sync, sync_id)
        if source is None or sync is None:
            # The rows vanished mid-run; nothing left to mark. Log loudly so a
            # stuck RUNNING sync is at least traceable (CLAUDE.md §6).
            logger.error(
                "could not record sync failure: source=%s sync=%s missing", source_id, sync_id
            )
        if source is not None:
            source.status = (
                SourceStatus.CONNECTED
                if probe and retryable_probe_error(exc)
                else SourceStatus.ERROR
            )
            source.last_error = dict(payload)
        if sync is not None:
            sync.status = JobStatus.FAILED
            sync.errors = [*sync.errors, {"item": "sync", "message": payload["message"]}]
            sync.finished_at = utcnow()
        await _mark_job(session, job_id, JobStatus.FAILED, error=dict(payload))
        if source is not None and sync is not None:
            # A history row when the source's outcome CHANGES to this failure (solus.md §9):
            # a source stuck failing (retried probes) must not flood the feed or every
            # teammate's socket. Only the sanitized payload already on the source is kept.
            if await _outcome_changed(session, source, str(payload["code"])):
                record_activity(
                    session,
                    team_id=source.team_id,
                    activity_type="sync.failed",
                    project_id=source.project_id,
                    domain=_SYNC_DOMAIN.get(source.type),
                    payload={"source_id": str(source_id), "sync_id": str(sync_id), **payload},
                )
            await emit_sync_outcome(
                session,
                job_id=job_id,
                source=source,
                sync=sync,
                error_code=str(payload["code"]),
            )
        await session.commit()


async def _mark_job(
    session: AsyncSession,
    job_id: uuid.UUID | None,
    status: JobStatus,
    *,
    progress: int | None = None,
    error: dict[str, object] | None = None,
) -> None:
    if job_id is None:
        return
    job = await session.get(Job, job_id)
    if job is None:
        return
    job.status = status
    if progress is not None:
        job.progress = progress
    if error is not None:
        job.error = error
    if status in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED):
        job.finished_at = utcnow()


async def source_entity_count(session: AsyncSession, source_id: uuid.UUID) -> int:
    """Total entities a source owns — used in source detail summaries."""
    total = await session.scalar(
        select(func.count())
        .select_from(GraphEntity)
        .where(GraphEntity.source_id == source_id, GraphEntity.deleted_at.is_(None))
    )
    return int(total or 0)


async def source_entity_counts(
    session: AsyncSession, source_ids: list[uuid.UUID]
) -> dict[uuid.UUID, int]:
    """Entity counts for many sources in one grouped query (avoids N+1 on the
    source-list endpoint)."""
    if not source_ids:
        return {}
    rows = await session.execute(
        select(GraphEntity.source_id, func.count())
        .where(GraphEntity.source_id.in_(source_ids), GraphEntity.deleted_at.is_(None))
        .group_by(GraphEntity.source_id)
    )
    return {sid: int(count) for sid, count in rows.all() if sid is not None}
