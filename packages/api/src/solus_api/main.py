"""App factory. Run with: uvicorn --factory solus_api.main:create_app"""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any

import redis.asyncio as redis_asyncio
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from solus_api.agent.feeds import DbSolSystems
from solus_api.agent.finding_narration import Narrator
from solus_api.agent.perf import SemanticCache
from solus_api.agent.project_card import ProjectCardCache
from solus_api.agent.research import ResearchCache
from solus_api.agent.runtime import LlmRunner
from solus_api.agent.tools.hardware_card_registry import RoutineHost
from solus_api.agent.tools.hardware_guided_step import expire_orphaned_steps
from solus_api.agent.tools.hardware_routine_running import expire_orphaned_routine_rows
from solus_api.billing.stripe_gateway import StripeGateway
from solus_api.bridge.allowlist import load_allowlist
from solus_api.bridge.registry import InMemoryBridgeSessionRegistry
from solus_api.bridge.service import ConnectRateLimiter
from solus_api.connectors.github_app import configure_github_app
from solus_api.connectors.httpcache import InMemoryCacheStore, RedisCacheStore
from solus_api.connectors.local_acquire import BridgeFolderAcquirer
from solus_api.connectors.mcp_acquire import BridgeExportAcquirer
from solus_api.connectors.registry import (
    AcquirerFactory,
    ConnectorContext,
    LocalAcquirerFactory,
    build_integration_cache,
    build_registry,
)
from solus_api.connectors.secrets import build_secret_store
from solus_api.core.body_limits import SolMessageBodyLimit
from solus_api.core.config import Settings
from solus_api.core.db import build_engine, build_sessionmaker
from solus_api.core.errors import register_error_handlers
from solus_api.core.logging import configure_logging
from solus_api.core.process_guard import guard_process
from solus_api.core.ratelimit import RateLimitMiddleware
from solus_api.core.security import build_jwks_client
from solus_api.core.startup_checks import report_pack_config, report_provider_refs
from solus_api.corpus import router as corpus_router
from solus_api.extensions.bom_catalog_setup import prepare_catalog
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.graph_changed_fanout import (
    FANOUT_JOB_IDS,
    GraphChangedFanout,
    graph_changed_callbacks,
)
from solus_api.graph.live import LiveHub
from solus_api.graph.live_access import StreamLimiter
from solus_api.graph.resolver import CachingEntityResolver, DbEntityResolver
from solus_api.graph.search_text import SOLUS_PAYLOAD_TEXT_STATEMENTS
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.hardware import expected_router, guided_router, hardware_router, library_router
from solus_api.hardware.connections import HardwareConnections
from solus_api.hardware.device_watch import DeviceWatcher, watcher_wanted
from solus_api.hardware.guided import OPERATIONS
from solus_api.hardware.routines import ROUTINES
from solus_api.hardware.sim_arm import install_sim_arm
from solus_api.livebench.bench_app_wiring import (
    build_look_scheduler,
    close_robot_pulls,
    mount_bench_routers,
    start_robot_pulls,
    wire_bench_evidence,
    wire_twin_meshes,
)
from solus_api.livebench.bench_router import BenchEventRing
from solus_api.livebench.findings.envelopes import EnvelopeCache
from solus_api.livebench.findings.raised_fanout import RAISED, OnRaised
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.findings.window_evaluator import WindowEvaluator
from solus_api.livebench.local_media import LocalMediaRegistry
from solus_api.livebench.runs.capture import RunCaptureManager
from solus_api.livebench.runs.routine_stop import drain_routine_stops
from solus_api.livebench.sessions import SessionManager, SessionView, load_local
from solus_api.livebench.sim_runs import part_robot_lookup
from solus_api.models import Base
from solus_api.orchestration.embeddings import build_embed_fn
from solus_api.orchestration.gateway import complete, default_orchestration_config
from solus_api.routers import (
    academic,
    account_hosted,
    activity,
    artifacts,
    billing,
    board_models,
    bridge,
    code_environment,
    code_processes,
    connections,
    design_reports,
    edges,
    entities,
    events,
    extensions,
    findings,
    history,
    hosted,
    integrations,
    invites,
    jobs,
    live,
    local_folder,
    machines,
    members,
    meta,
    my_invites,
    notifications,
    orchestration,
    panel,
    projects,
    search,
    simulation_models,
    sol,
    solus_config,
    sources,
    sourcing,
    team_github,
    team_github_members,
    team_github_repos,
    teams,
    users,
    webhooks,
    webhooks_github_app,
    widgets,
    workspace_layout,
)
from solus_api.routers.users import PANEL_APPROVALS_PER_MINUTE
from solus_api.services.artifacts import FixedWindowLimiter
from solus_api.services.cad_purge import run_startup_cad_purges
from solus_api.services.node_sync.node_sync_routes import node_sync_router
from solus_api.services.node_sync.staged_review import purge_stored_reviews, review_runner
from solus_api.services.stripe_cancel import run_startup_stripe_cancels
from solus_api.services.supabase_admin import build_supabase_admin
from solus_api.services.upload_budget import UploadBudget
from solus_api.storage import build_artifact_store
from solus_api.storage.cad_store import build_cad_store
from solus_api.toolkb import router as toolkb


async def create_all_tables(engine: AsyncEngine) -> None:
    """Create tables from ORM metadata (dev only — production uses migrations).

    The pgvector extension must exist before the embedding columns can be created; `pg_trgm`
    and `solus_payload_text()` before the generated search columns (SOLUSDEV-320 T7).
    """
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        for statement in SOLUS_PAYLOAD_TEXT_STATEMENTS:
            await conn.execute(text(statement))
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_warn_on_missing_columns)


def _warn_on_missing_columns(conn: Any) -> None:
    """Say so when the dev database is behind the models.

    `create_all` creates missing TABLES and silently does nothing about missing
    COLUMNS on tables that already exist. So a dev database that predates a new
    column boots perfectly and then fails deep inside whichever request first
    touches it — SOLUSDEV-168 lost an evening to exactly that: the app came up
    clean, the FeatureScript enable flow registered its OAuth client, and only
    then died on `oauth_states.code_verifier does not exist`.

    Dev-only and advisory: production runs migrations, and a warning must never
    stop a server booting. Anything unexpected here is swallowed for the same
    reason — a broken drift CHECK must not be worse than the drift.
    """
    from sqlalchemy import inspect as sa_inspect

    try:
        inspector = sa_inspect(conn)
        missing: list[str] = []
        for name, table in Base.metadata.tables.items():
            if not inspector.has_table(name):
                continue
            live = {column["name"] for column in inspector.get_columns(name)}
            missing.extend(f"{name}.{c.name}" for c in table.columns if c.name not in live)
    except Exception:  # noqa: BLE001 — advisory only
        logging.getLogger("solus.main").debug(
            "could not check the dev schema against the models", exc_info=True
        )
        return
    if missing:
        logging.getLogger("solus.main").warning(
            "DEV DATABASE IS BEHIND THE MODELS — %d column(s) missing: %s. "
            "`create_all` cannot add a column to an existing table. "
            "Run `cd packages/api && uv run alembic upgrade head`, or requests "
            "touching these will fail at runtime, not at startup.",
            len(missing),
            ", ".join(sorted(missing)[:12]),
        )


def _build_bridge_acquirer_factory(app: FastAPI, settings: Settings) -> AcquirerFactory:
    """Closes over `app` (not its `.state` attributes) so this may be built
    and handed to `build_registry` at ANY point during app assembly — the
    factory only reads `app.state.bridge_sessions`/`sessionmaker`/
    `artifact_store` lazily, the first time a sync actually dispatches a live
    export (well after `create_app` returns and every attribute is set)."""

    def _factory(ctx: ConnectorContext, tool_name: str) -> BridgeExportAcquirer:
        if ctx.project_id is None or ctx.team_id is None:
            # Live acquisition resolves a companion session by project; an
            # account-scoped context (SOLUSDEV-241) has none to resolve.
            raise ValueError("live export acquisition needs a project-scoped context")
        return BridgeExportAcquirer(
            sessions=app.state.bridge_sessions,
            sessionmaker=app.state.sessionmaker,
            store=app.state.artifact_store,
            project_id=ctx.project_id,
            team_id=ctx.team_id,
            acting_user_id=ctx.acting_user_id,
            tool_name=tool_name,
            call_cap_bytes=settings.bridge_tool_call_max_bytes,
            artifact_ttl_seconds=settings.artifact_ttl_seconds,
            inline_max_bytes=settings.artifact_inline_max_bytes,
            dispatch_timeout_seconds=settings.bridge_tool_timeout_seconds,
        )

    return _factory


def _build_local_acquirer_factory(app: FastAPI, settings: Settings) -> LocalAcquirerFactory:
    """The local-folder twin of `_build_bridge_acquirer_factory` (SOLUSDEV-249):
    reads `app.state.bridge_sessions` lazily, per sync run."""

    def _factory(ctx: ConnectorContext) -> BridgeFolderAcquirer:
        if ctx.project_id is None or ctx.team_id is None:
            raise ValueError("local folder acquisition needs a project-scoped context")
        return BridgeFolderAcquirer(
            sessions=app.state.bridge_sessions,
            project_id=ctx.project_id,
            team_id=ctx.team_id,
            acting_user_id=ctx.acting_user_id,
            call_cap_bytes=settings.bridge_tool_call_max_bytes,
            dispatch_timeout_seconds=settings.bridge_tool_timeout_seconds,
        )

    return _factory


def _scrub_sentry_event(event: Any, _hint: Any) -> Any:
    """§7 (sec review C1): the ASGI integration attaches request data the default
    scrubber misses — `query_string` carries OAuth authorization codes on the
    integration callback routes. Strip the query surface entirely."""
    request = event.get("request") if isinstance(event, dict) else None
    if isinstance(request, dict):
        request.pop("query_string", None)
        url = request.get("url")
        if isinstance(url, str):
            request["url"] = url.split("?", 1)[0]
    return event


#: Bounds Redis connection setup so a black-holed host cannot hang a request or the relay.
_REDIS_CONNECT_TIMEOUT_SECONDS = 5.0


def _enqueue_budgets_job(app: FastAPI) -> Callable[[str, str], Awaitable[Any]]:
    """`enqueue(job_name, project_id)` over the one ARQ pool per process, resolved at call
    time so a Redis that is down at boot never fails startup. Each job is queued under its own
    stable id (`FANOUT_JOB_IDS`, SOLUSDEV-321 R46)."""

    async def enqueue(job_name: str, project_id: str) -> None:
        pool = await sources._arq_pool(app)
        await pool.enqueue_job(job_name, project_id, _job_id=FANOUT_JOB_IDS[job_name](project_id))

    return enqueue


async def _guided_lifecycle(served: FastAPI, settings: Settings, cleanup: AsyncExitStack) -> None:
    """SOLUSDEV-326 P7: where hardware tools may run (a local runner, never production) no guided
    operation survives a restart, and shutdown frees every adapter one holds."""
    if watcher_wanted(settings.app_env, served.state.bench_local):
        await expire_orphaned_steps(served.state.sessionmaker)
        await expire_orphaned_routine_rows(served.state.sessionmaker)
        cleanup.push_async_callback(OPERATIONS.end_all, "restart")
        # pushed last, so it runs before the sessions close (LIFO): no routine outlives its port
        cleanup.push_async_callback(ROUTINES.end_all, "restart")


def session_on_raised(served: FastAPI, view: SessionView) -> OnRaised | None:
    """A session's `on_raised`: the narrator bound to its owner, then each routine listening on
    the robot raised on (a warning stops a moving arm). A session with no owner gets none: no
    narrator is billed for it, and a routine only ever runs on its caller's own session. A
    SIMULATION session tells the narrator alone (the owner's decision, 2026-11-23): a warning
    that exists only in a simulator never stops a real arm that is moving. While it stays
    open it still refuses the next routine, which is onboarding's own check."""
    if view.owner_user_id is None:
        return None
    narrator = served.state.narrator.bound(view)
    return narrator if view.sim else RAISED.combined(narrator, view)


def create_app(settings: Settings | None = None, engine: AsyncEngine | None = None) -> FastAPI:
    # Settings' required fields (the JWT secret) come from the environment at
    # runtime; mypy can't see env-driven init, hence the targeted ignore.
    resolved_settings = settings if settings is not None else Settings()  # type: ignore[call-arg]
    resolved_engine = engine if engine is not None else build_engine(resolved_settings.database_url)

    if resolved_settings.sentry_dsn:
        import sentry_sdk
        from sentry_sdk.integrations.logging import LoggingIntegration

        # §7: PII, stack-frame locals, request bodies, and query strings stay OUT
        # of Sentry — an OAuth callback's ?code=… must never ride an error event
        # (sec review C1), and ERROR logs must not auto-become events carrying raw
        # exception strings from tools/providers (sec review M1): only deliberate
        # Solus capture_* calls create events; log breadcrumbs remain.
        sentry_sdk.init(
            dsn=resolved_settings.sentry_dsn,
            send_default_pii=False,
            include_local_variables=False,
            max_request_body_size="never",
            before_send=_scrub_sentry_event,
            integrations=[LoggingIntegration(level=logging.INFO, event_level=None)],
        )

    @asynccontextmanager
    async def lifespan(served: FastAPI) -> AsyncIterator[None]:
        configure_logging()
        guard_process(inspectable=resolved_settings.api_process_inspectable)
        if resolved_settings.auto_create_tables:
            await create_all_tables(resolved_engine)
        served.state.extension_catalog = await prepare_catalog(
            served.state.sessionmaker, served.state.artifact_store, resolved_settings
        )
        # SOLUSDEV-252: name the missing provider refs at boot (never fatal).
        try:
            await report_provider_refs(served.state.secret_store, resolved_settings)
        except Exception:
            logging.getLogger("solus.main").exception("provider ref check failed")
        report_pack_config(resolved_settings)
        # ADR-038 §1: purges that were due while no process ran (also the only retry in
        # inline mode, together with the next revoke-related request).
        await run_startup_cad_purges(
            served.state.sessionmaker, served.state.integration_cache.durable_store
        )
        await purge_stored_reviews(served.state.sessionmaker)  # P8-30b: expired review results
        # SOLUSDEV-313: Stripe cancels due while no process ran. This IS awaited at boot, but
        # bounded: the drain runs under run_stripe_cancels_after_commit's INLINE_TIMEOUT_SECONDS
        # (15s) and never raises, so a slow or down Stripe delays startup by at most that
        # long and never fails it. Leftover rows keep their lease and are retried by the cron.
        try:
            await run_startup_stripe_cancels(
                served.state.sessionmaker, StripeGateway(served.state.secret_store)
            )
        except Exception:
            logging.getLogger("solus.main").exception("startup stripe cancel drain failed")
        # SOLUSDEV-167: begin relaying cross-process graph frames. No-op without
        # Redis, in which case the hub still fans out within this process.
        async with AsyncExitStack() as cleanup:
            # Register before startup so partial startup and body failures also
            # release resources. ExitStack still closes later resources if one fails.
            cleanup.push_async_callback(served.state.graph_hub.stop)
            cleanup.push_async_callback(review_runner(served.state).aclose)  # P8-30b: fetches end
            # SOLUSDEV-320 resolution 18 / SOLUSDEV-321 P0-T5: every published `graph.changed`
            # runs the one registration list (graph/graph_changed_fanout.py) — the budgets
            # re-queue (by name, when a queue exists, else inline) and the project-card drop.
            served.state.graph_hub.on_graph_changed = GraphChangedFanout(
                graph_changed_callbacks(
                    sessionmaker=served.state.sessionmaker,
                    enqueue=(
                        _enqueue_budgets_job(served)
                        if resolved_settings.redis_url and not resolved_settings.sync_inline
                        else None
                    ),
                    store=served.state.integration_store,
                    # P2-T3: the ONE envelope cache the window evaluators read through
                    envelopes=served.state.envelope_cache,
                )
            )
            cleanup.callback(served.state.graph_hub.on_graph_changed.close)
            # P2-T6: closes after the sessions (LIFO): no evaluator hears a closed narrator.
            cleanup.push_async_callback(served.state.narrator.aclose)
            cleanup.push_async_callback(served.state.bench_looks.aclose)  # P7: after the sessions
            cleanup.callback(served.state.bind_link_app, None)  # P10-14: after the sessions close
            cleanup.push_async_callback(served.state.bench_sessions.aclose_all)
            # P4-17: closes after the captures (LIFO), so the shutdown's stops are written up
            cleanup.push_async_callback(served.state.write_ups.aclose)
            # K33 (g): after the runs (a stop hands its robot copy over), before the write-ups
            cleanup.push_async_callback(close_robot_pulls, served.state)
            start_robot_pulls(served.state)  # K34 (c): the leftovers' sweep from API start
            cleanup.push_async_callback(served.state.bench_runs.aclose)
            cleanup.push_async_callback(served.state.bench_recordings.aclose)  # P6: before runs
            cleanup.push_async_callback(served.state.hardware_connections.aclose)
            # Y3: stops in flight file their Runs before the connections (and the captures) close
            cleanup.push_async_callback(drain_routine_stops)
            wire_twin_meshes(served.state, cleanup)  # P8-09: mesh store, capture, runner close
            if served.state.device_watch is not None:
                cleanup.push_async_callback(served.state.device_watch.stop)
            await _guided_lifecycle(served, resolved_settings, cleanup)
            await served.state.graph_hub.start()
            await served.state.hardware_connections.startup()
            if served.state.device_watch is not None:
                await served.state.device_watch.start()
            yield

    app = FastAPI(
        title="Solus API",
        version=resolved_settings.api_version,
        openapi_url="/api/v1/openapi.json",
        docs_url="/api/v1/docs",
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.engine = resolved_engine
    app.state.extension_catalog = "unchecked"  # set by the lifespan; reported at /readyz
    # SOLUSDEV-68 live verification: `/readyz` reported `redis: configured`
    # while nothing ever assigned this, so `check_frequency_cap` always took its
    # `redis is None` branch, then fail-open — turn-admission rate limiting (§7) was
    # off everywhere and the 429 path was dead code. `from_url` is lazy (no
    # connect at startup) and `redis.asyncio` satisfies the gate's `RedisLike`
    # protocol; a Redis outage now fails CLOSED on the gate's per-process local
    # window (SOLUSDEV-321), so this adds fleet-wide enforcement without a new
    # failure mode.
    app.state.redis = (
        # redis.asyncio ships no stubs for from_url; the gate only needs the
        # five sorted-set commands its RedisLike protocol declares.
        # `socket_connect_timeout` bounds only connection setup; a `socket_timeout` would
        # also break the relay's blocking pubsub `listen()`.
        redis_asyncio.from_url(  # type: ignore[no-untyped-call]
            resolved_settings.redis_url, socket_connect_timeout=_REDIS_CONNECT_TIMEOUT_SECONDS
        )
        if resolved_settings.redis_url
        else None
    )
    # SOLUSDEV-167: the integration cache + single-flight store. Redis when one
    # is configured (shared across processes AND users — two engineers on one
    # Onshape document then cost ONE fetch), otherwise per-process, which
    # coalesces this worker's callers only. Same assembly-time backend choice as
    # the telemetry buffer and the entity resolver below.
    app.state.integration_store = (
        RedisCacheStore(app.state.redis) if app.state.redis is not None else InMemoryCacheStore()
    )
    app.state.project_card_cache = ProjectCardCache(app.state.integration_store)
    # SOLUSDEV-321 P2-T3: ONE part-envelope cache, the same store: the window evaluators read
    # through it and the graph-changed fan-out drops it (its log-once state is per instance).
    app.state.envelope_cache = EnvelopeCache(app.state.integration_store)
    # SOLUSDEV-321 P1-T5: web research digests, per project and question, for a week — a repeat
    # ask costs no web call. Same store, same backend choice.
    app.state.research_cache = ResearchCache(app.state.integration_store)
    if app.state.redis is None:
        logging.getLogger("solus.main").warning(
            "integration cache is per-process (no SOLUS_REDIS_URL): concurrent "
            "syncs coalesce within one API process only"
        )
    # SOLUSDEV-241: the read side of the spine — listings, change signals and
    # versioned payloads, keyed on the provider ACCOUNT so projects and
    # teammates on one grant share one fetch. Same store, same backend choice.
    # ADR-038 §1: payloads (STEP exports, part metadata) are written once to the durable
    # CAD store when one is configured; Redis then holds only the index.
    app.state.cad_store = build_cad_store(resolved_settings)
    logging.getLogger("solus.main").info(
        "durable CAD store %s",
        "enabled (%s)" % ("s3" if resolved_settings.cad_store_s3_bucket else "local")
        if app.state.cad_store is not None
        else "disabled (Redis-only payload cache, 8 MiB cap)",
    )
    app.state.integration_cache = build_integration_cache(
        resolved_settings, app.state.integration_store, durable=app.state.cad_store
    )
    # SOLUSDEV-167: project-scoped graph-change fan-out. Routing is structural
    # — one channel per project — so a frame's channel, never its body, decides
    # who receives it.
    app.state.graph_hub = LiveHub(app.state.redis)
    # SOLUSDEV-312 (ADR-037): the hub rides every session so committed team/project changes
    # publish themselves (graph/live_publisher.py), and the SSE routes share one stream cap.
    app.state.sessionmaker = build_sessionmaker(
        resolved_engine, settings=resolved_settings, hub=app.state.graph_hub
    )
    app.state.live_stream_limiter = StreamLimiter()
    if app.state.graph_hub.fanout_mode == "local_only":
        logging.getLogger("solus.main").warning(
            "live fan-out is process-local (no SOLUS_REDIS_URL): teammates connected to a "
            "different API process will not receive live updates"
        )
    # Connector framework (SOLUSDEV-103): one registry + secret store per app.
    # T4b (MCP-04): the EDA family also gets a bridge export acquirer factory
    # here (the API process HAS a bridge session registry, unlike the ARQ
    # worker — connectors/worker.py's `build_registry` call passes none).
    app.state.connector_registry = build_registry(
        resolved_settings,
        acquirer_factory=_build_bridge_acquirer_factory(app, resolved_settings),
        local_acquirer_factory=_build_local_acquirer_factory(app, resolved_settings),
        redis=app.state.redis,
        cache=app.state.integration_cache,
    )
    app.state.secret_store = build_secret_store(resolved_settings, app.state.sessionmaker)
    configure_github_app(resolved_settings, app.state.sessionmaker)
    # Supabase admin (service-role) for account-lifecycle actions (SOLUSDEV-82).
    app.state.supabase_admin = build_supabase_admin(resolved_settings)
    # JWKS client for verifying Supabase's asymmetric (ES256) access tokens
    # (SOLUSDEV-152, ADR-009). None when supabase_url is unset — then only legacy
    # HS256 tokens validate. Keys are cached in-process; the auth path never fetches
    # per request once warm.
    app.state.jwks_client = build_jwks_client(resolved_settings)
    # SOLUS-RUN-01: the real model-driven runner. `ScaffoldRunner` stays in
    # runtime.py as the model-free double the transport tests pin (conftest), so
    # the loop guard / timeout / error-masking suites still run with no API key.
    app.state.agent_runner = LlmRunner()
    # Local bridge (SOLUSDEV-154): session registry + allowlist + connect limiter.
    # Allowlist root is loaded ONCE at assembly; tests point it at a fixture dir.
    app.state.bridge_sessions = InMemoryBridgeSessionRegistry()
    app.state.bridge_allowlist = load_allowlist(Path(resolved_settings.bridge_allowlist_root))
    app.state.bridge_connect_limiter = ConnectRateLimiter(
        resolved_settings.bridge_connect_rate_per_minute
    )
    # A7-01: panel pairing approvals, keyed on the authenticated user. Its own
    # bucket so a burst of bridge connects cannot block someone linking a panel.
    app.state.panel_approve_limiter = ConnectRateLimiter(PANEL_APPROVALS_PER_MINUTE)
    # SEC-M1: separate PRE-AUTH per-IP throttle (the per-user one runs post-auth).
    app.state.bridge_ip_connect_limiter = ConnectRateLimiter(
        resolved_settings.bridge_connect_rate_per_minute
    )
    # Live Bench (SOLUSDEV-66 LB-05): the LNK-06 plumbing goes live — bounded
    # in-memory buffer + DB entity resolver + per-project observer-event ring.
    # Redis buffer backend is a one-line swap here when multi-process serving needs it.
    telemetry_buffer = InMemoryTelemetryBuffer()
    app.state.telemetry_plumbing = TelemetryPlumbing(
        telemetry_buffer,
        # SOLUSDEV-72: positive-TTL cache — a 50 Hz per-joint stream must not
        # cost one DB query per packet. Negatives are never cached, so a
        # freshly-linked entity attaches on the next packet.
        CachingEntityResolver(DbEntityResolver(app.state.sessionmaker)),
    )
    app.state.bench_events = BenchEventRing()
    # SOLUSDEV-321 P2-T3b: the window evaluator's CPU budget (`observer:` in models.yaml), once.
    observer = default_orchestration_config().observer
    # SOLUSDEV-72: bench sessions — the server-side start/stop of local
    # connections. `bench_local` is the OPTIONAL runtime import of
    # livebench.local (never a declared dependency): on a server without
    # livebench it is None and every local source reports honestly unavailable.
    app.state.bench_local = load_local()
    # SOLUSDEV-326 FU-D: dev-only simulated arm (setting + not production + a local runner).
    install_sim_arm(resolved_settings, app.state.bench_local)
    # SOLUSDEV-321 P2-T6: ONE narrator; each robot session's evaluator hands it what a tick raised,
    # bound below to the session's owner — who is billed for the one call a flush makes.
    app.state.narrator = Narrator(
        complete,
        app.state.sessionmaker,
        app.state.secret_store,
        app.state.redis,
        getattr(app.state, "enqueue", None),
    )
    from solus_api.livebench.looks.look_scheduler import change_sink, fan_out_raised

    # SOLUSDEV-330 P7: the one look scheduler (looks outside a turn)
    app.state.bench_looks = looks = build_look_scheduler(app.state, complete, telemetry_buffer)
    app.state.bench_sessions = SessionManager(
        app.state.telemetry_plumbing,
        observer_factory=getattr(app.state.bench_local, "session_observers", None),
        event_sink=change_sink(app.state.bench_events.record, looks),
        # SOLUSDEV-321 P2-T3: a robot session's window evaluator — its own ticker over the parts'
        # buffered telemetry, raising what the live-signal rules find. Built per session; the
        # artifact store (assigned below) is read when a session starts, for the baseline run.
        # P2-T6: its `on_raised` is the narrator bound to the session's owner (none: no owner).
        # SOLUSDEV-322 P5-T3: a sim session adopts the robot of its first resolved part.
        robot_of_part=part_robot_lookup(app.state.sessionmaker),
        evaluator_factory=lambda view: WindowEvaluator(
            telemetry_buffer,
            app.state.sessionmaker,
            app.state.envelope_cache,
            SIGNAL_RULES,
            app.state.bench_events,
            on_raised=fan_out_raised(session_on_raised(app, view), looks.bound(view)),
            artifacts=app.state.artifact_store,
            artifact_ttl_seconds=resolved_settings.artifact_ttl_seconds,
            cpu_budget_ms=observer.cpu_budget_ms,
            cpu_budget_ms_per_part=observer.cpu_budget_ms_per_part,
        ),
    )
    app.state.bench_media = LocalMediaRegistry()  # SOLUSDEV-330 P5: cameras on this computer
    provider_factory = getattr(app.state.bench_local, "presence_provider", None)
    app.state.presence_provider = (
        provider_factory()
        if resolved_settings.app_env == "dev" and callable(provider_factory)
        else None
    )
    app.state.hardware_connections = HardwareConnections(
        sessions=app.state.sessionmaker,
        manager=app.state.bench_sessions,
        local=app.state.bench_local,
        hub=app.state.graph_hub,
    )
    # SOLUSDEV-250: hot-detect — diff the machine's device list at ~1 Hz and push
    # it to subscribed sessions on THIS process only (never Redis).
    # A production API never watches its own host's ports for tenants, even if a future
    # image ships livebench: the watcher exists only for the local runtime.
    # SOLUSDEV-326: each change is written into this machine's device memory.
    app.state.device_watch = (
        DeviceWatcher(
            app.state.graph_hub,
            app.state.bench_local,
            sessions=app.state.sessionmaker,
            # P5-T11: a plug-in's inspection reads its owner's workspace sketches.
            bridge=app.state.bridge_sessions,
            bridge_call_cap_bytes=resolved_settings.bridge_tool_call_max_bytes,
        )
        if watcher_wanted(resolved_settings.app_env, app.state.bench_local)
        else None
    )
    # SYS-04 (SOLUSDEV-138): SOL answers from the REAL W0-07 feeds — graph,
    # telemetry buffer, SYS-02 retrieval — never from canned fixtures. Sits after
    # the telemetry plumbing it wraps. Embeds at this seam are unmetered by
    # decision (ADR-018 ambient posture; volume is bounded by the metered,
    # frequency-capped turn admission) and degrade loudly to full-text retrieval
    # while `openai_api_key` is unseeded.
    app.state.sol_systems = DbSolSystems(
        app.state.sessionmaker,
        app.state.telemetry_plumbing,
        # SOLUSDEV-321 P0-T6: SOL embeds only with SOLUS_FINGERPRINT_EMBEDDING_ENABLED;
        # off (the default) retrieval runs full-text only — zero embedding calls a turn.
        embed=(
            build_embed_fn(app.state.secret_store, allow_unmetered=True)
            if resolved_settings.fingerprint_embedding_enabled
            else None
        ),
        # SYS-05: TTL'd semantic cache over the retrieval feeds (hit-rate logged).
        cache=SemanticCache(),
    )
    # CORPUS C2 (ADR-036): the corpus is pulled through this same DbSolSystems
    # (rag_query source_type "corpus"); the HTTP search route is full-text only.
    # Artifacts (SOLUSDEV-100 T4c): byte-storage backend (S3 prod / local dev)
    # + the §4.5 upload-route budgets (separate from the global rate limiter).
    app.state.artifact_store = build_artifact_store(resolved_settings)
    app.state.bench_runs = RunCaptureManager(
        app.state.sessionmaker,
        app.state.artifact_store,
        app.state.bench_sessions,
        spool_dir=resolved_settings.bench_recording_spool_dir,
        data_root=resolved_settings.bench_data_root,
    )
    app.state.telemetry_plumbing.capture_sink = app.state.bench_runs.ingest
    # SOLUSDEV-330: recordings from a file (P6), the scheduler's reads and decoder (P7), and
    # the write-up of a stopped recording (P4-17), scheduled by every stop path
    wire_bench_evidence(app.state, resolved_settings, complete)
    # SOLUSDEV-326 P8: the routine card reads the app's live state through the registry builder.
    # Only where a watcher runs: the same condition that ends routines at shutdown.
    app.state.routine_host = (
        RoutineHost(
            app.state.bench_sessions,
            app.state.bench_runs,
            app.state.artifact_store,
            resolved_settings.artifact_ttl_seconds,
        )
        if resolved_settings.hardware_bus_writes
        and watcher_wanted(resolved_settings.app_env, app.state.bench_local)
        else None
    )
    # SOLUSDEV-167: per-source webhook delivery budget, in DAYS. One delivery
    # schedules a sync whose probe loops per tracked document, so a per-minute
    # window could authorise hundreds of upstream calls a minute against an
    # allowance of 2,500 a YEAR. See WEBHOOK_DELIVERIES_PER_DAY for the
    # arithmetic. ponytail: per-process like every FixedWindowLimiter here, so
    # the real ceiling is budget x instances — a shared Redis counter is the
    # upgrade, and the quota meter is the backstop underneath either way.
    app.state.webhook_limiter = FixedWindowLimiter(window_seconds=86_400)
    # Per-source cap on deliveries of any kind (pings, translation.complete, hints) so
    # non-scheduling traffic is bounded too; see WEBHOOK_INGEST_PER_MINUTE.
    app.state.webhook_ingest_limiter = FixedWindowLimiter(window_seconds=60)
    # SOLUSDEV-100 M2 follow-up: Redis-backed (aggregate across instances) with an
    # in-memory fallback when Redis is unset or down.
    app.state.artifact_upload_request_limiter = UploadBudget("requests", 60, app.state.redis)
    app.state.artifact_upload_byte_limiter = UploadBudget("bytes", 3600, app.state.redis)
    app.state.recording_import_byte_limiter = UploadBudget("recording-bytes", 3600, app.state.redis)
    app.state.recording_import_user_byte_limiter = UploadBudget(
        "recording-bytes-user", 3600, app.state.redis
    )

    register_error_handlers(app)
    # SOLUSDEV-252 review M1: innermost, so a 411/413 still carries CORS headers
    # and counts against the write budget like any other rejected write.
    app.add_middleware(SolMessageBodyLimit)
    # Starlette wraps each add_middleware around the previous, so the LAST one
    # added is outermost. The limiter goes first so CORS ends up outside it:
    # preflight OPTIONS are answered by CORS, never counted, and a 429 still
    # carries the CORS headers the renderer needs to read `rate_limited`
    # (SOLUSDEV-234 — the old order had these backwards).
    app.add_middleware(
        RateLimitMiddleware,
        limit_per_minute=resolved_settings.rate_limit_per_minute,
        write_limit_per_minute=resolved_settings.write_rate_limit_per_minute,
        # MO-04: the classify preview fires on typing pauses — its own generous
        # bucket, never counted against the shared budget.
        path_limits={
            "/api/v1/orchestration/classify": resolved_settings.classify_rate_limit_per_minute,
            # A7-01: unauthenticated, and behind the ALB every caller shares one
            # bucket (core/ratelimit sees the LB's IP), so it gets its own rather
            # than eating the shared budget every panel load.
            "/api/v1/panel/pair/start": resolved_settings.panel_pair_rate_limit_per_minute,
            # SOLUSDEV-216: GitHub's delivery volume must never share (or drain) the
            # global unauthenticated write bucket.
            "/api/v1/webhooks/github/app": (
                resolved_settings.github_app_webhook_rate_limit_per_minute
            ),
        },
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(meta.router)
    app.include_router(users.router)
    app.include_router(notifications.router)
    app.include_router(events.router)
    app.include_router(teams.router)
    app.include_router(members.router)
    app.include_router(invites.team_router)
    app.include_router(invites.accept_router)
    app.include_router(my_invites.router)
    app.include_router(activity.router)
    app.include_router(projects.team_router)
    app.include_router(projects.project_router)
    app.include_router(jobs.router)
    app.include_router(integrations.router)
    app.include_router(connections.router)
    app.include_router(billing.router)
    app.include_router(billing.actions_router)
    app.include_router(academic.router)
    from solus_api.routers import source_revisions

    app.include_router(source_revisions.router)
    app.include_router(node_sync_router)  # before sources: `/sources/sync-marks` is not an id
    app.include_router(sources.router)
    app.include_router(local_folder.router)
    app.include_router(code_environment.router)
    app.include_router(code_processes.router)
    app.include_router(board_models.router)
    app.include_router(design_reports.router)
    app.include_router(hosted.router)
    app.include_router(account_hosted.router)
    app.include_router(artifacts.router)
    app.include_router(solus_config.router)
    app.include_router(hardware_router.router)
    app.include_router(library_router.router)
    app.include_router(expected_router.router)
    app.include_router(guided_router.router)
    app.include_router(workspace_layout.router)
    app.include_router(entities.router)
    app.include_router(edges.router)
    app.include_router(search.router)
    app.include_router(findings.router)
    app.include_router(history.router)
    app.include_router(machines.router)
    app.include_router(simulation_models.router)
    from solus_api.routers import isaac_connection

    app.include_router(isaac_connection.router)
    app.include_router(sol.router)
    from solus_api.routers import outcomes, sol_cards, sol_confirmations, usage_turns

    app.include_router(sol_confirmations.router)
    # SOLUSDEV-326: the Hardware page's open-card slot.
    app.include_router(sol_cards.router)
    # SOLUSDEV-321 P8: proposal outcomes and the caller's own usage rows, per project.
    app.include_router(outcomes.router)
    app.include_router(usage_turns.router)
    # The bench's routers, in their order (livebench/bench_app_wiring.py: a new one goes there).
    mount_bench_routers(app)
    app.include_router(bridge.router)
    app.include_router(orchestration.router)
    app.include_router(panel.router)
    app.include_router(toolkb.router)
    app.include_router(corpus_router.router)
    app.include_router(webhooks.router)
    # SOLUSDEV-216 (ADR-039): team-owned GitHub App installations (link, repos, members, webhook).
    app.include_router(team_github.router)
    app.include_router(team_github_repos.router)
    app.include_router(team_github_members.router)
    app.include_router(webhooks_github_app.router)
    app.include_router(live.router)
    app.include_router(live.account_router)
    # SOLUSDEV-235: the extensions aggregator (catalog, publishing, installs,
    # storage, layout, policy sub-routers mount onto it as the EXT tasks land).
    app.include_router(extensions.router)
    # SOLUSDEV-246: first-party bundle capability routes (widget-bundles.md §3).
    app.include_router(widgets.router)
    app.include_router(sourcing.router)
    from solus_api.routers import staff_integrations

    app.include_router(staff_integrations.router)
    return app
