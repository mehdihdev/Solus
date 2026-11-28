"""SOLUSDEV-330 P8-24: the CAD connector's unit and cost hooks (connector contract Edit 9).

Every hook is a zero-call capability read with `getattr` by shared code. Calls are counted at
the respx router across all hosts: a hook that reached the network would show here. The
estimate is proven against the fixture upstream's meter, never against the real service.
"""

from __future__ import annotations

import hashlib
import inspect
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx
from conftest import TEST_JWT_SECRET, requires_occt
from fixtures.onshape_fake import FakeOnshape, Meter
from solus_api.connectors.contracts import Credentials, SyncContext
from solus_api.connectors.onshape import PROJECTION_VERSION, OnshapeConnector
from solus_api.connectors.registry import ConnectorContext, _onshape_meter
from solus_api.core.config import Settings
from solus_api.models import Source, SourceStatus, SourceType
from solus_api.routers import sources as sources_router
from solus_api.routers.sources import _quota_states
from solus_api.services.onshape_webhooks import STATE_KEY
from test_connector_quota import FakeRedis

_TOSU_APP = hashlib.sha256(b"app-one").hexdigest()
_TOSU_MV = "abc123def456"  # the fixture's current microversion
_TOSU_OTHER_MV = "fff000fff000"
_TOSU_WS = "w1"

_TOSU_OCCT: pytest.MarkDecorator = requires_occt  # typed: the conftest mark is untyped


def _tosu_connector() -> OnshapeConnector:
    return OnshapeConnector(client_id="cid", client_secret="sec", poll_interval=0.0)


def _tosu_settings() -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        supabase_jwt_secret=TEST_JWT_SECRET,
        onshape_client_id="app-one",
        onshape_client_secret="shh-secret",
        onshape_quota_pool="owner",
    )


def _tosu_source(
    config: dict[str, Any] | None = None, kind: SourceType = SourceType.ONSHAPE
) -> Source:
    return Source(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        team_id=uuid.uuid4(),
        type=kind,
        name="cad",
        status=SourceStatus.CONNECTED,
        config=config if config is not None else {"_onshape_oauth_application": _TOSU_APP},
        account_external_id="acct-a",
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


def _tosu_cursor(microversions: dict[str, str]) -> dict[str, Any]:
    return {
        "microversions": dict(microversions),
        "workspaces": {doc: _TOSU_WS for doc in microversions},
        "projection_version": PROJECTION_VERSION,
    }


@pytest.fixture
def _tosu_no_calls() -> Iterator[respx.Router]:
    """A catch-all that answers every host: a hook that made a call would be counted here."""
    with respx.mock(assert_all_called=False) as router:
        router.route().mock(return_value=httpx.Response(500))
        yield router
    assert len(router.calls) == 0, f"a hook made {len(router.calls)} call(s)"


@pytest.fixture
async def _tosu_onshape() -> AsyncIterator[tuple[FakeOnshape, Meter]]:
    fake = FakeOnshape()
    async with respx.mock(assert_all_called=False) as router:
        router.route().mock(side_effect=fake)
        yield fake, Meter(router)
    assert fake.unhandled == [], f"unhandled Onshape endpoints: {fake.unhandled}"


# ------------------------------------------------------------------ the unit


def test_sync_unit_of_answers_the_document_of_a_node(_tosu_no_calls: respx.Router) -> None:
    connector = _tosu_connector()
    attrs = {"document_id": "dA", "element_id": "e1"}
    assert connector.sync_unit_of(attrs) == ("dA", "dA")
    assert connector.sync_unit_of(attrs, name=" Rover chassis ") == ("dA", "Rover chassis")
    assert connector.sync_unit_of(attrs, name="x" * 400) == ("dA", "x" * 160)
    assert connector.sync_unit_of(attrs, config={"documents": ["dA"]}) == ("dA", "dA")


@pytest.mark.parametrize("attrs", [{}, {"document_id": "../x"}, {"document_id": 7}])
def test_sync_unit_of_is_none_without_a_valid_document(
    attrs: dict[str, Any], _tosu_no_calls: respx.Router
) -> None:
    assert _tosu_connector().sync_unit_of(attrs) is None


def test_sync_unit_of_is_none_for_a_legacy_single_element_config(
    _tosu_no_calls: respx.Router,
) -> None:
    legacy = {"document_id": "dA", "workspace_id": "w1", "element_id": "e1"}
    assert _tosu_connector().sync_unit_of({"document_id": "dA"}, config=legacy) is None


def test_narrow_config_copies_and_keeps_one_document(_tosu_no_calls: respx.Router) -> None:
    config = {"documents": ["dA", "dB"], STATE_KEY: {"generation": 2}}
    before = {"documents": ["dA", "dB"], STATE_KEY: {"generation": 2}}
    narrowed = _tosu_connector().narrow_config(config, "dB")
    assert narrowed == {"documents": ["dB"], STATE_KEY: {"generation": 2}}
    assert narrowed is not config
    assert config == before
    narrowed[STATE_KEY]["generation"] = 9
    assert config[STATE_KEY] == {"generation": 2}


@pytest.mark.parametrize(
    "unit_key", ["dC", "../x", "d A", "", "x" * 65, "dA:document", "dA/elements"]
)
def test_narrow_config_refuses_an_untracked_or_malformed_unit(
    unit_key: str, _tosu_no_calls: respx.Router
) -> None:
    with pytest.raises(ValueError):
        _tosu_connector().narrow_config({"documents": ["dA", "dB"]}, unit_key)


@pytest.mark.parametrize(
    "config",
    [
        {"document_id": "dA", "workspace_id": "w1", "element_id": "e1"},
        {"documents": "dA"},
        {"documents": ["dA", "../x"]},
        {},
    ],
)
def test_narrow_config_refuses_a_legacy_or_unreadable_selection(
    config: dict[str, Any], _tosu_no_calls: respx.Router
) -> None:
    with pytest.raises(ValueError):
        _tosu_connector().narrow_config(config, "dA")


def test_unit_key_prefix_covers_only_its_document(_tosu_no_calls: respx.Router) -> None:
    prefix = _tosu_connector().unit_key_prefix("dA")
    assert "dA:document".startswith(prefix)
    assert "dA:e1:root/part-1".startswith(prefix)
    assert not "dA2:document".startswith(prefix)
    assert not "dB:e1:root".startswith(prefix)
    with pytest.raises(ValueError):
        _tosu_connector().unit_key_prefix("../x")


# ------------------------------------------------------------------ the cursor


def test_merge_cursor_keeps_every_other_document(_tosu_no_calls: respx.Router) -> None:
    old = _tosu_cursor({"dA": _TOSU_OTHER_MV, "dB": _TOSU_OTHER_MV, "dC": "__gone__"})
    new = _tosu_cursor({"dA": _TOSU_MV})
    merged = _tosu_connector().merge_cursor(old, new, "dA")
    assert merged["microversions"] == {"dA": _TOSU_MV, "dB": _TOSU_OTHER_MV, "dC": "__gone__"}
    assert set(merged["workspaces"]) == {"dA", "dB", "dC"}
    assert merged["projection_version"] == PROJECTION_VERSION
    assert old["microversions"]["dA"] == _TOSU_OTHER_MV  # the old cursor is not changed


def test_merge_cursor_keeps_a_stale_projection_of_the_other_documents(
    _tosu_no_calls: respx.Router,
) -> None:
    old = {**_tosu_cursor({"dA": _TOSU_MV, "dB": _TOSU_MV}), "projection_version": "old"}
    merged = _tosu_connector().merge_cursor(old, _tosu_cursor({"dA": _TOSU_MV}), "dA")
    assert merged["projection_version"] == "old"  # dB still needs its reparse
    first = _tosu_connector().merge_cursor({}, _tosu_cursor({"dA": _TOSU_MV}), "dA")
    assert first["projection_version"] == PROJECTION_VERSION
    assert first["microversions"] == {"dA": _TOSU_MV}


def test_merge_cursor_refuses_a_malformed_unit(_tosu_no_calls: respx.Router) -> None:
    with pytest.raises(ValueError):
        _tosu_connector().merge_cursor({}, {}, "../x")


async def test_detect_changes_on_a_merged_cursor_says_unchanged(
    _tosu_onshape: tuple[FakeOnshape, Meter],
) -> None:
    """The key set equals the selection after a unit sync, so nothing re-syncs forever."""
    _, meter = _tosu_onshape
    connector = _tosu_connector()
    old = _tosu_cursor({"dA": _TOSU_OTHER_MV, "dB": _TOSU_MV})
    merged = connector.merge_cursor(old, _tosu_cursor({"dA": _TOSU_MV}), "dA")
    meter.reset()
    assert meter.counted == 0
    ctx = SyncContext(
        credentials=Credentials(token="access", refresh_token="refresh"),
        config={"documents": ["dA", "dB"]},
        cursor=merged,
    )
    assert await connector.detect_changes(ctx) is False
    assert set(merged["microversions"]) == {"dA", "dB"}


# ------------------------------------------------------------------ the cost


def test_the_connector_counts_calls_and_names_itself(_tosu_no_calls: respx.Router) -> None:
    connector = _tosu_connector()
    assert connector.sync_call_budget() is True
    assert connector.display_label == "Onshape"
    assert OnshapeConnector.display_label == "Onshape"


def test_estimate_counts_each_exportable_element(_tosu_no_calls: respx.Router) -> None:
    connector = _tosu_connector()
    empty = connector.estimate_sync_calls("dA", [])
    assembly = connector.estimate_sync_calls("dA", ["ASSEMBLY"])
    studio = connector.estimate_sync_calls("dA", ["PARTSTUDIO"])
    assert empty == 3  # probe, workspace, listing
    assert assembly == empty + 2 + 1 + 1 + 10
    assert studio == assembly + 1
    assert connector.estimate_sync_calls("dA", ["DRAWING", "VARIABLESTUDIO"]) == empty
    with pytest.raises(ValueError):
        connector.estimate_sync_calls("../x", ["ASSEMBLY"])


def test_estimate_counts_an_unknown_kind_as_its_dearest(_tosu_no_calls: respx.Router) -> None:
    """A20 (b): shared code passes an empty kind word per element (the graph stores none);
    an unknown kind (empty, or not a string) costs what the dearest kind costs, per element,
    so the answer stays an upper bound; a known kind that is not exported still costs 0."""
    connector = _tosu_connector()
    empty = connector.estimate_sync_calls("dA", [])
    studio = connector.estimate_sync_calls("dA", ["PARTSTUDIO"]) - empty
    assert studio >= connector.estimate_sync_calls("dA", ["ASSEMBLY"]) - empty
    assert connector.estimate_sync_calls("dA", [""]) == empty + studio
    assert connector.estimate_sync_calls("dA", ["", ""]) == empty + 2 * studio
    unknown: Any = [None, 7]  # not strings: the hook is fed by shared code, never trusted
    assert connector.estimate_sync_calls("dA", unknown) == empty + 2 * studio
    assert connector.estimate_sync_calls("dA", ["", "DRAWING"]) == empty + studio


@_TOSU_OCCT
async def test_a_fixture_unit_sync_spends_at_most_the_estimate(
    _tosu_onshape: tuple[FakeOnshape, Meter],
) -> None:
    """The worst case the fixture can script: first sight (no workspace in the cursor) and
    every poll spent before the translation is done."""
    fake, meter = _tosu_onshape
    fake.poll_depth = 9  # ten status reads: the connector's whole poll allowance
    connector = _tosu_connector()
    config = connector.narrow_config({"documents": ["dA", "dB"]}, "dA")
    ctx = SyncContext(credentials=Credentials(token="access"), config=config, cursor={})
    meter.reset()
    estimate = connector.estimate_sync_calls("dA", ["ASSEMBLY", "PARTSTUDIO"])
    assert meter.counted == 0
    assert await connector.detect_changes(ctx) is True
    result = await connector.sync(ctx)
    assert result.errors == []
    assert meter.by_route["translations_poll"] == 20
    assert 0 < meter.counted <= estimate
    assert all("/dB" not in str(call.request.url) for call in meter.router.calls)


# ------------------------------------------------------------------ the meter


async def test_quota_state_answers_the_meter_of_the_account_ledger(
    _tosu_no_calls: respx.Router,
) -> None:
    redis, settings, source = FakeRedis(), _tosu_settings(), _tosu_source()
    ledger = _onshape_meter(
        settings,
        redis,
        ConnectorContext(
            project_id=source.project_id,
            team_id=source.team_id,
            account_ref="acct-a",
            onshape_application=_TOSU_APP,
            label="sync",
        ),
    )
    await ledger.record(200)
    await ledger.record(200)
    state = await _tosu_connector().quota_state(settings, redis, source)
    assert state is not None
    assert (state.used, state.allowance, state.degraded, state.exhausted) == (2, 2500, False, False)
    assert state == await ledger.state()
    assert await _tosu_connector().quota_state(settings, None, source) is None


async def test_quota_states_reads_the_hook_for_each_source(
    _tosu_no_calls: respx.Router,
) -> None:
    redis, settings = FakeRedis(), _tosu_settings()
    cad, git, ros = (
        _tosu_source(),
        _tosu_source({}, SourceType.GITHUB),
        _tosu_source({}, SourceType.ROS),
    )
    request: Any = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(settings=settings, redis=redis))
    )
    states = await _quota_states(request, [cad, git, ros])
    assert set(states) == {cad.id}
    assert states[cad.id] == await _tosu_connector().quota_state(settings, redis, cad)
    no_redis: Any = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(settings=settings, redis=None))
    )
    assert await _quota_states(no_redis, [cad]) == {}


def test_the_router_names_no_vendor_meter() -> None:
    body = inspect.getsource(_quota_states)
    assert "SourceType.ONSHAPE" not in body
    assert "_onshape_meter" not in inspect.getsource(sources_router)
    assert "quota_state" in body


# ------------------------------------------------------------------ change notices


def _tosu_webhook(delivered: bool) -> dict[str, Any]:
    past = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    return {
        "status": "registered",
        "subscriptions": {"dA": "sub-1"},
        "deliveries": {"dA": past} if delivered else {},
    }


def test_notices_are_free_follows_a_healthy_subscription(_tosu_no_calls: respx.Router) -> None:
    connector = _tosu_connector()
    healthy = _tosu_source({"documents": ["dA"], STATE_KEY: _tosu_webhook(True)})
    undelivered = _tosu_source({"documents": ["dA"], STATE_KEY: _tosu_webhook(False)})
    assert connector.notices_are_free(healthy) is True
    assert connector.notices_are_free(undelivered) is False
    assert connector.notices_are_free(_tosu_source({"documents": ["dA"]})) is False


@pytest.mark.parametrize(
    "config",
    [
        {"documents": "dA", STATE_KEY: {"status": "registered"}},
        {"documents": ["../x"], STATE_KEY: {"status": "registered"}},
        {"documents": ["dA"], STATE_KEY: "junk"},
        {"documents": ["dA"], STATE_KEY: {"status": "registered", "deliveries": {"dA": 7}}},
    ],
)
def test_notices_are_free_is_false_on_a_malformed_config(
    config: dict[str, Any], _tosu_no_calls: respx.Router
) -> None:
    assert _tosu_connector().notices_are_free(_tosu_source(config)) is False


def test_acknowledge_notice_moves_only_the_acknowledged_generation(
    _tosu_no_calls: respx.Router,
) -> None:
    state = {
        **_tosu_webhook(True),
        "generation": 4,
        "acknowledged": 1,
        "recovery_attempts": 2,
        "recover_after": "2026-11-23T10:00:00+00:00",
        "first_hint_at": "2026-11-23T09:00:00+00:00",
        "last_hint_at": "2026-11-23T09:01:00+00:00",
    }
    source = _tosu_source({"documents": ["dA"], STATE_KEY: dict(state)})
    _tosu_connector().acknowledge_notice(source)
    assert source.config == {"documents": ["dA"], STATE_KEY: {**state, "acknowledged": 4}}


def _tosu_held(seconds: int) -> dict[str, str]:
    return {str(uuid.uuid4()): (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()}


# a hold's expiry is made when the test runs (a long parallel run starts a test minutes after
# collecting it): its seconds from now are the parameter
@pytest.mark.parametrize(
    ("extra", "moves"),
    [
        ({"write_turn_holds": 300}, False),  # A23 (a): the release reconciles
        ({"reconcile_owed": 4}, False),  # A23 (b): an approved write's reconcile is owed
        ({"reconcile_owed": 1}, True),  # a reconcile a sync already acknowledged
        ({"write_turn_holds": -60}, True),  # an expired hold holds nothing
    ],
    ids=["held", "owed", "owed-and-seen", "expired-hold"],
)
def test_acknowledge_notice_never_takes_an_approved_writes_reconcile_away(
    extra: dict[str, Any], moves: bool, _tosu_no_calls: respx.Router
) -> None:
    if "write_turn_holds" in extra:
        extra = {"write_turn_holds": _tosu_held(extra["write_turn_holds"])}
    state = {"generation": 4, "acknowledged": 1, **extra}
    source = _tosu_source({"documents": ["dA"], STATE_KEY: dict(state)})
    _tosu_connector().acknowledge_notice(source)
    assert source.config[STATE_KEY]["acknowledged"] == (4 if moves else 1)


@pytest.mark.parametrize(
    "config",
    [
        {"documents": ["dA"]},
        {"documents": ["dA"], STATE_KEY: {"generation": 2, "acknowledged": 3}},
        {"documents": ["dA"], STATE_KEY: {"generation": "x"}},
        {"documents": ["dA"], STATE_KEY: "junk"},
    ],
)
def test_acknowledge_notice_leaves_a_seen_or_unreadable_state(
    config: dict[str, Any], _tosu_no_calls: respx.Router
) -> None:
    source = _tosu_source(config)
    before = dict(source.config)
    _tosu_connector().acknowledge_notice(source)
    assert source.config == before
