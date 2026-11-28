"""App factory wiring."""

from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from solus_api.core.config import Settings
from sqlalchemy.ext.asyncio import AsyncEngine


@pytest.mark.parametrize("failure", ["startup", "body", "cleanup"])
async def test_lifespan_closes_resources_even_when_a_phase_fails(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from types import SimpleNamespace

    from solus_api import main

    events: list[str] = []

    async def noop(*args: object) -> None:
        pass

    async def start() -> None:
        events.append("start")
        if failure == "startup":
            raise RuntimeError("startup")

    async def coordinator_close() -> None:
        events.append("coordinator")
        if failure == "cleanup":
            raise RuntimeError("cleanup")

    async def sessions_close() -> None:
        events.append("sessions")

    async def narrator_close() -> None:
        events.append("narrator")

    async def hub_close() -> None:
        events.append("hub")

    monkeypatch.setattr(main, "configure_logging", lambda: None)
    monkeypatch.setattr(main, "report_provider_refs", noop)
    monkeypatch.setattr(main, "create_all_tables", noop)
    app.state.graph_hub = SimpleNamespace(start=noop, stop=hub_close)
    app.state.hardware_connections = SimpleNamespace(startup=start, aclose=coordinator_close)
    app.state.bench_sessions = SimpleNamespace(aclose_all=sessions_close)
    app.state.narrator = SimpleNamespace(aclose=narrator_close)
    app.state.device_watch = None
    with pytest.raises(RuntimeError, match=failure):
        async with app.router.lifespan_context(app):
            if failure == "body":
                raise RuntimeError("body")
    # SOLUSDEV-321 P2-T6: the narrator's timers are cancelled once no session can hand it ids.
    assert events[-4:] == ["coordinator", "sessions", "narrator", "hub"]


async def test_one_envelope_cache_feeds_the_evaluator_and_is_dropped_by_the_fanout(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SOLUSDEV-321 P2-T3: the app builds ONE `EnvelopeCache`. A robot session's window evaluator
    reads through it, and the graph-changed fan-out the lifespan installs drops that very
    instance — its log-once state is per instance."""
    import uuid
    from types import SimpleNamespace

    from solus_api import main
    from solus_api.livebench.findings.window_evaluator import WindowEvaluator
    from solus_api.livebench.sessions import SessionView

    async def noop(*args: object) -> None:
        pass

    monkeypatch.setattr(main, "configure_logging", lambda: None)
    monkeypatch.setattr(main, "report_provider_refs", noop)
    monkeypatch.setattr(main, "create_all_tables", noop)
    app.state.graph_hub = SimpleNamespace(start=noop, stop=noop, on_graph_changed=None)
    app.state.hardware_connections = SimpleNamespace(startup=noop, aclose=noop)
    app.state.device_watch = None
    cache, dropped = app.state.envelope_cache, list[uuid.UUID]()

    async def invalidate(project_id: uuid.UUID) -> None:
        dropped.append(project_id)

    monkeypatch.setattr(cache, "invalidate", invalidate)
    view = SessionView(
        project_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        robot_entity_id=uuid.uuid4(),
        owner_user_id=None,
        parts={},
    )

    evaluator = app.state.bench_sessions._evaluator_factory(view)
    async with app.router.lifespan_context(app):
        await app.state.graph_hub.on_graph_changed(view.project_id)

    assert isinstance(evaluator, WindowEvaluator) and evaluator._cache is cache
    assert dropped == [view.project_id]


async def test_lifespan_guards_the_process_once_and_the_test_session_stays_inspectable(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SOLUSDEV-330 P6-29: the flag is applied once, at startup, from the setting (never in
    `create_app`); the suite's setting keeps pytest itself inspectable."""
    from types import SimpleNamespace

    from solus_api import main

    async def noop(*args: object) -> None:
        pass

    calls: list[bool] = []
    monkeypatch.setattr(main, "guard_process", lambda *, inspectable: calls.append(inspectable))
    monkeypatch.setattr(main, "configure_logging", lambda: None)
    monkeypatch.setattr(main, "report_provider_refs", noop)
    monkeypatch.setattr(main, "create_all_tables", noop)
    app.state.graph_hub = SimpleNamespace(start=noop, stop=noop, on_graph_changed=None)
    app.state.hardware_connections = SimpleNamespace(startup=noop, aclose=noop)
    app.state.device_watch = None
    assert calls == []
    async with app.router.lifespan_context(app):
        assert calls == [True]
    assert calls == [True]


async def test_lifespan_purges_staged_reviews_at_start_and_awaits_the_review_runner(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    client: Any,
    db: Any,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """SOLUSDEV-330 P8-30b (A22 g): an expired review's stored result is gone once the app has
    started, and shutdown awaits the review runner's close (fetches in flight end recorded)."""
    from types import SimpleNamespace

    from solus_api import main
    from solus_api.services.node_sync import staged_review
    from test_node_sync_routes import _tnsr_world
    from test_staged_review import _tsr_review_row, _tsr_row

    async def noop(*args: object) -> None:
        pass

    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    expired = await _tsr_review_row(db, world, world.git, -1)
    await db.commit()
    closed: list[str] = []
    runner = staged_review.review_runner(app.state)
    real_close = runner.aclose

    async def aclose() -> None:
        closed.append("runner")
        await real_close()

    monkeypatch.setattr(runner, "aclose", aclose)
    monkeypatch.setattr(main, "configure_logging", lambda: None)
    monkeypatch.setattr(main, "report_provider_refs", noop)
    monkeypatch.setattr(main, "create_all_tables", noop)
    app.state.graph_hub = SimpleNamespace(start=noop, stop=noop, on_graph_changed=None)
    app.state.hardware_connections = SimpleNamespace(startup=noop, aclose=noop)
    app.state.device_watch = None
    async with app.router.lifespan_context(app):
        row = await _tsr_row(app.state.sessionmaker, expired)
        assert (row.result, row.state, closed) == (None, "expired", [])
    assert closed == ["runner"]


def test_create_app_mounts_v1_routes(app: FastAPI) -> None:
    paths = {route.path for route in app.routes}  # type: ignore[attr-defined]
    expected = {
        "/healthz",
        "/readyz",
        "/api/v1/version",
        "/api/v1/users/me",
        "/api/v1/users/me/settings",
        "/api/v1/users/me/notifications",
        "/api/v1/teams",
        "/api/v1/teams/{team_id}",
        "/api/v1/teams/{team_id}/members/{user_id}",
        "/api/v1/teams/{team_id}/invites",
        "/api/v1/invites/{invite_token}/accept",
        "/api/v1/teams/{team_id}/activity",
        "/api/v1/teams/{team_id}/projects",
        "/api/v1/projects/{project_id}",
        "/api/v1/projects/{project_id}/jobs",
        "/api/v1/jobs/{job_id}",
        "/api/v1/jobs/{job_id}/cancel",
    }
    missing = expected - paths
    assert not missing, f"missing routes: {missing}"


def test_sentry_init_is_noop_without_dsn(app: FastAPI) -> None:
    """SYS-02: no SOLUS_SENTRY_DSN → the SDK is never initialized, so every
    capture in the tool executor is a documented no-op (keyless-safe)."""
    import sentry_sdk

    assert app.state.settings.sentry_dsn is None
    assert sentry_sdk.get_client().is_active() is False


def test_sentry_init_kwargs_scrub_requests_and_disable_log_events(
    monkeypatch: "pytest.MonkeyPatch",
) -> None:
    """Sec review C1/M1: the DSN-configured init must strip request query data
    (OAuth ?code=…) and must not auto-convert ERROR logs into Sentry events."""
    from typing import Any

    import sentry_sdk
    from sentry_sdk.integrations.logging import LoggingIntegration
    from solus_api.core.config import Settings
    from solus_api.main import _scrub_sentry_event, create_app

    captured: dict[str, Any] = {}
    monkeypatch.setattr(sentry_sdk, "init", lambda **kwargs: captured.update(kwargs))
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]  # valid pydantic-settings runtime kwarg
        supabase_jwt_secret="test-secret",
        sentry_dsn="https://key@sentry.example.invalid/1",
    )
    create_app(settings=settings)

    assert captured["send_default_pii"] is False
    assert captured["include_local_variables"] is False
    assert captured["max_request_body_size"] == "never"
    assert captured["before_send"] is _scrub_sentry_event
    (integration,) = captured["integrations"]
    assert isinstance(integration, LoggingIntegration)

    event = {"request": {"query_string": "code=LIVE-OAUTH-CODE", "url": "https://a/x?code=SECRET"}}
    scrubbed = _scrub_sentry_event(event, {})
    assert "query_string" not in scrubbed["request"]
    assert scrubbed["request"]["url"] == "https://a/x"


def test_integration_cache_has_no_durable_store_by_default(app: FastAPI) -> None:
    assert app.state.cad_store is None
    assert app.state.integration_cache._durable is None


async def test_create_app_wires_the_durable_cad_store_into_the_integration_cache(
    settings: Settings, engine: AsyncEngine, tmp_path: Path
) -> None:
    from solus_api.main import create_app
    from solus_api.storage.cad_store import LocalCadStore

    configured = settings.model_copy(update={"cad_store_local_root": str(tmp_path / "cad")})
    application = create_app(settings=configured, engine=engine)
    await application.state.hardware_connections.aclose()

    assert isinstance(application.state.cad_store, LocalCadStore)
    assert application.state.integration_cache._durable is application.state.cad_store


async def test_worker_startup_wires_the_durable_cad_store_into_its_cache(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from solus_api.connectors import worker
    from solus_api.storage.cad_store import LocalCadStore

    class _Engine:
        async def dispose(self) -> None:
            return None

    configured = settings.model_copy(update={"cad_store_local_root": str(tmp_path / "cad")})
    monkeypatch.setattr("solus_api.core.config.Settings", lambda: configured)
    monkeypatch.setattr(worker, "build_engine", lambda _url: _Engine())
    monkeypatch.setattr(worker, "build_registry", lambda *_a, **_k: object())
    monkeypatch.setattr(worker, "build_secret_store", lambda *_a, **_k: object())
    monkeypatch.setattr("solus_api.storage.build_artifact_store", lambda _s: object())
    ctx: dict[str, Any] = {}

    await worker._on_startup(ctx)

    assert isinstance(ctx["cad_store"], LocalCadStore)
    assert ctx["integration_cache"]._durable is ctx["cad_store"]
    await worker._on_shutdown(ctx)
