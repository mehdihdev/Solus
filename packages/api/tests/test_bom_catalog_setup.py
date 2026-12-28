"""Shipped BOM release and automatic setup use the real registry lifecycle."""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from solus_api.core.config import Settings
from solus_api.core.errors import APIError
from solus_api.extensions import bom_catalog_setup as setup
from solus_api.extensions.bundle import inspect_bundle
from solus_api.extensions.first_party_catalog import BomNotPublishedError

# Stand-ins: every test replaces the functions that would use them.
SESSIONS: Any = "sessions"
STORE: Any = "store"


def settings(**kwargs: Any) -> Settings:
    return Settings(_env_file=None, supabase_jwt_secret="test-only-signing-value", **kwargs)  # type: ignore[call-arg]


def test_shipped_release_is_deterministic_and_valid() -> None:
    first = setup.bom_bundle()
    assert first == setup.bom_bundle()
    report = inspect_bundle(first)
    assert report.ok, report.problems
    assert report.manifest is not None
    assert report.manifest.extension.id == "bom"
    assert report.manifest.extension.requires == [["eda", "cad"]]


async def test_configured_publisher_runs_real_provisioner(monkeypatch: pytest.MonkeyPatch) -> None:
    publisher = uuid4()
    provision = AsyncMock(return_value=uuid4())
    monkeypatch.setattr(setup, "ensure_bom_catalog", provision)
    health = AsyncMock()
    monkeypatch.setattr(setup, "check_bom_catalog", health)
    config = settings(staff_user_ids=str(publisher), first_party_publisher_id=publisher)
    await setup.prepare_catalog(SESSIONS, STORE, config)
    provision.assert_awaited_once_with(SESSIONS, STORE, config, publisher, setup.bom_bundle())
    health.assert_awaited_once_with(SESSIONS, STORE)


async def test_existing_catalog_needs_no_staff_to_remain_visible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    health = AsyncMock(return_value=None)
    monkeypatch.setattr(setup, "check_bom_catalog", health)
    assert await setup.prepare_catalog(SESSIONS, STORE, settings()) == "ready"
    health.assert_awaited_once_with(SESSIONS, STORE)


async def test_production_boots_before_the_first_publication(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A new database cannot hold the listing yet: its publisher has to sign in first, and nobody
    can sign in to an API that refuses to start (SOLUSDEV-342)."""
    never = AsyncMock(side_effect=BomNotPublishedError())
    monkeypatch.setattr(setup, "check_bom_catalog", never)
    with caplog.at_level(logging.WARNING):
        state = await setup.prepare_catalog(SESSIONS, STORE, settings(app_env="production"))
    assert state == "pending"
    assert "SOLUS_FIRST_PARTY_PUBLISHER_ID" in caplog.text


async def test_production_damaged_catalog_still_fails_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    damaged = APIError(409, "first_party_catalog_conflict", "BOM bundle bytes are missing")
    monkeypatch.setattr(setup, "check_bom_catalog", AsyncMock(side_effect=damaged))
    with pytest.raises(APIError, match="bytes are missing"):
        await setup.prepare_catalog(SESSIONS, STORE, settings(app_env="production"))


async def test_production_unreadable_catalog_still_fails_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(setup, "check_bom_catalog", AsyncMock(side_effect=RuntimeError("missing")))
    with pytest.raises(RuntimeError, match="missing"):
        await setup.prepare_catalog(SESSIONS, STORE, settings(app_env="production"))


async def test_unpublished_catalog_is_never_pending_once_a_publisher_is_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    publisher = uuid4()
    monkeypatch.setattr(setup, "ensure_bom_catalog", AsyncMock())
    monkeypatch.setattr(setup, "check_bom_catalog", AsyncMock(side_effect=BomNotPublishedError()))
    with pytest.raises(BomNotPublishedError):
        await setup.prepare_catalog(SESSIONS, STORE, settings(first_party_publisher_id=publisher))


async def test_dev_missing_catalog_reports_setup(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(setup, "check_bom_catalog", AsyncMock(side_effect=RuntimeError("missing")))
    with caplog.at_level(logging.WARNING):
        assert await setup.prepare_catalog(SESSIONS, STORE, settings()) == "pending"
    assert "SOLUS_FIRST_PARTY_PUBLISHER_ID" in caplog.text


async def test_configured_setup_failure_is_never_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    publisher = uuid4()
    monkeypatch.setattr(
        setup, "ensure_bom_catalog", AsyncMock(side_effect=RuntimeError("conflict"))
    )
    with pytest.raises(RuntimeError, match="conflict"):
        await setup.prepare_catalog(SESSIONS, STORE, settings(first_party_publisher_id=publisher))


@pytest.mark.parametrize("healthy", [True, False])
async def test_operator_command_checks_health_and_always_disposes(
    monkeypatch: pytest.MonkeyPatch, healthy: bool
) -> None:
    from types import SimpleNamespace

    engine = SimpleNamespace(dispose=AsyncMock())
    health = AsyncMock(side_effect=None if healthy else RuntimeError("missing bundle"))
    monkeypatch.setattr(setup, "Settings", lambda: settings())
    monkeypatch.setattr(setup, "build_engine", lambda _url: engine)
    monkeypatch.setattr(setup, "build_sessionmaker", lambda *_args, **_kwargs: SESSIONS)
    monkeypatch.setattr(setup, "build_artifact_store", lambda _settings: STORE)
    monkeypatch.setattr(setup, "prepare_catalog", AsyncMock())
    monkeypatch.setattr(setup, "check_bom_catalog", health)
    if healthy:
        await setup._run()
    else:
        with pytest.raises(RuntimeError, match="missing bundle"):
            await setup._run()
    health.assert_awaited_once_with(SESSIONS, STORE)
    engine.dispose.assert_awaited_once()
