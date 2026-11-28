"""SOLUSDEV-330 P8-27: the choke point every automatic starter calls (spec 1.21).

`on_change_notice` marks the units a notice names, decides per unit by its policy, calls the
connector's `acknowledge_notice` hook, commits nothing, calls nothing over the network and queues
one zero-count `graph.changed` frame that is published only after the caller's commit. A
successful sync clears its marks (a unit sync its unit, a whole sync every unit); a failed one
clears none. Shared code: neither module names a vendor.
"""

from __future__ import annotations

import inspect
import json
import uuid
from collections.abc import Mapping
from typing import Any, Final
from unittest.mock import AsyncMock

import pytest
import respx
from httpx import Response
from solus_api.connectors import worker
from solus_api.connectors.contracts import AuthKind, ConnectorError, SyncContext, SyncResult
from solus_api.connectors.registry import ConnectorRegistry
from solus_api.connectors.runtime import run_sync
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.core.db import build_sessionmaker
from solus_api.graph.live import Channel
from solus_api.graph.live_publisher import drain_pending_publishes
from solus_api.models import (
    DataEvent,
    JobStatus,
    Project,
    Source,
    SourceStatus,
    SourceSyncUnit,
    SourceType,
    Sync,
    SyncTrigger,
    Team,
    User,
)
from solus_api.services.node_sync import change_notices, sync_units
from solus_api.services.node_sync.change_notices import NoticeOutcome, on_change_notice
from solus_api.services.node_sync.sync_units import marked_units
from solus_api.services.onshape_webhooks import (
    acknowledge_state,
    hint_state,
    owe_reconcile,
    save_state,
    state_for,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_change_notice_starters import (
    _tcns_cad,
    _tcns_marks,
    _tcns_policy,
    _tcns_recovery_job,
    _tcns_run,
    _tcns_state,
)

_TCN_STATE_KEY: Final = "_onshape_webhook"  # the CAD connector's webhook state (test-side only)


class _TcnHub:
    def __init__(self) -> None:
        self.published: list[tuple[Channel, dict[str, Any]]] = []

    async def publish_to(self, target: Channel, frame: dict[str, Any]) -> None:
        self.published.append((target, frame))

    def graph_changed(self) -> list[tuple[Channel, dict[str, Any]]]:
        return [(c, f) for c, f in self.published if f["type"] == "graph.changed"]


class _TcnUnits:
    """A connector double with units (`documents`), no network, and an acknowledge spy."""

    provider = "onshape"
    auth_kind = AuthKind.NONE
    capabilities: frozenset[Any] = frozenset()

    def __init__(self, *, metered: bool = True, fail: bool = False) -> None:
        self.metered, self.fail = metered, fail
        self.acks: list[uuid.UUID] = []

    def sync_call_budget(self) -> bool:
        return self.metered

    def narrow_config(self, config: Mapping[str, Any], unit_key: str) -> dict[str, Any]:
        if unit_key not in config.get("documents", []):
            raise ValueError("untracked")
        return {**config, "documents": [unit_key]}

    def unit_key_prefix(self, unit_key: str) -> str:
        return f"{unit_key}:"

    def merge_cursor(
        self, old: Mapping[str, Any], new: Mapping[str, Any], unit_key: str
    ) -> dict[str, Any]:
        return {**old, **new}

    def acknowledge_notice(self, source: Source) -> None:
        self.acks.append(source.id)

    async def detect_changes(self, ctx: SyncContext) -> bool:
        return True

    async def sync(self, ctx: SyncContext) -> SyncResult:
        if self.fail:
            raise ConnectorError("upstream_error", "the double failed")
        return SyncResult()  # a sync that changed nothing


class _TcnWhole:
    """A connector double with no unit hooks and no acknowledge hook: a free whole source."""

    provider = "github"
    auth_kind = AuthKind.NONE


def _tcn_registry(connector: object) -> ConnectorRegistry:
    registry = ConnectorRegistry()
    registry.register(str(getattr(connector, "provider", "onshape")), lambda: connector)  # type: ignore[arg-type,return-value]
    return registry


@pytest.fixture
def _tcn_hub() -> _TcnHub:
    return _TcnHub()


@pytest.fixture
def _tcn_maker(engine: AsyncEngine, _tcn_hub: _TcnHub) -> async_sessionmaker[AsyncSession]:
    return build_sessionmaker(engine, hub=_tcn_hub)  # type: ignore[arg-type]


async def _tcn_source(
    maker: async_sessionmaker[AsyncSession],
    *,
    kind: SourceType = SourceType.ONSHAPE,
    state: dict[str, Any] | None = None,
) -> Source:
    async with maker() as db:
        team = Team(name="A")
        db.add(team)
        await db.flush()
        project = Project(team_id=team.id, name="P")
        db.add(project)
        await db.flush()
        config: dict[str, Any] = {"documents": ["dA", "dB"]}
        if state is not None:
            config[_TCN_STATE_KEY] = state
        source = Source(
            project_id=project.id, team_id=team.id, type=kind, name="src",
            status=SourceStatus.CONNECTED, config=config, secret_ref=None,
        )  # fmt: skip
        db.add(source)
        await db.commit()
        return source


async def _tcn_policy(
    maker: async_sessionmaker[AsyncSession], source: Source, unit_key: str, policy: str
) -> None:
    async with maker() as db:
        db.add(
            SourceSyncUnit(
                project_id=source.project_id,
                team_id=source.team_id,
                source_id=source.id,
                unit_key=unit_key,
                policy=policy,
            )  # fmt: skip
        )
        await db.commit()


async def _tcn_notice(
    maker: async_sessionmaker[AsyncSession],
    source: Source,
    unit_keys: tuple[str, ...] | None,
    connector: object,
    **kwargs: Any,
) -> NoticeOutcome:
    async with maker() as db:
        row = await db.get(Source, source.id)
        assert row is not None
        outcome = await on_change_notice(
            db, row, unit_keys, "webhook", registry=_tcn_registry(connector), **kwargs
        )
        await db.commit()
    await drain_pending_publishes()
    return outcome


async def _tcn_marks(maker: async_sessionmaker[AsyncSession], source: Source) -> dict[str, Any]:
    async with maker() as db:
        rows = await db.scalars(
            select(SourceSyncUnit).where(
                SourceSyncUnit.source_id == source.id, SourceSyncUnit.changed_at.is_not(None)
            )
        )
        return {row.unit_key: row for row in rows}


# ------------------------------------------------------------------ marks and the decision


async def test_tell_me_marks_the_unit_and_syncs_nothing(
    _tcn_maker: async_sessionmaker[AsyncSession],
) -> None:
    source = await _tcn_source(_tcn_maker)

    outcome = await _tcn_notice(_tcn_maker, source, ("dA",), _TcnUnits(), token="tok-1")

    assert outcome == NoticeOutcome(marked=("dA",), sync=())
    (mark,) = (await _tcn_marks(_tcn_maker, source)).values()
    assert (mark.unit_key, mark.changed_via, mark.changed_verified, mark.changed_token) == (
        "dA",
        "webhook",
        True,
        "tok-1",
    )


async def test_automatic_answers_the_unit_to_sync(
    _tcn_maker: async_sessionmaker[AsyncSession],
) -> None:
    source = await _tcn_source(_tcn_maker)

    free = await _tcn_notice(_tcn_maker, source, ("dA",), _TcnUnits(metered=False))

    assert free == NoticeOutcome(marked=("dA",), sync=("dA",))


async def test_nothing_marks_without_a_badge(_tcn_maker: async_sessionmaker[AsyncSession]) -> None:
    source = await _tcn_source(_tcn_maker)
    await _tcn_policy(_tcn_maker, source, "dA", "nothing")

    outcome = await _tcn_notice(_tcn_maker, source, ("dA",), _TcnUnits(metered=False))

    assert outcome == NoticeOutcome(marked=("dA",), sync=())
    assert set(await _tcn_marks(_tcn_maker, source)) == {"dA"}
    async with _tcn_maker() as db:
        marks, _ = await marked_units(db, source.project_id, source.team_id)
    assert marks == []  # the marks read leaves a do-nothing unit out


async def test_no_unit_keys_marks_every_unit_row_and_the_whole_source(
    _tcn_maker: async_sessionmaker[AsyncSession],
) -> None:
    source = await _tcn_source(_tcn_maker)
    await _tcn_policy(_tcn_maker, source, "dB", "nothing")

    outcome = await _tcn_notice(_tcn_maker, source, None, _TcnUnits(metered=False), verified=False)

    assert outcome == NoticeOutcome(marked=("", "dB"), sync=("",))
    marks = await _tcn_marks(_tcn_maker, source)
    assert set(marks) == {"", "dB"}
    assert {row.changed_verified for row in marks.values()} == {False}


async def test_a_notice_with_no_unit_marks_only_the_units_the_source_still_tracks(
    _tcn_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A23 (e): dGone's row outlived its document's removal; no notice marks it again."""
    source = await _tcn_source(_tcn_maker)
    await _tcn_policy(_tcn_maker, source, "dGone", "automatic")
    await _tcn_policy(_tcn_maker, source, "dB", "tell_me")

    outcome = await _tcn_notice(_tcn_maker, source, None, _TcnUnits())

    assert outcome == NoticeOutcome(marked=("", "dB"), sync=())
    assert set(await _tcn_marks(_tcn_maker, source)) == {"", "dB"}


@pytest.mark.parametrize(
    ("connector", "unit_keys", "marked"),
    [
        ("units", ("dA", "dZ", "../x", "d" * 65, "dA"), ("dA",)),
        ("units", ("", "dB"), ("", "dB")),
        ("whole", ("dA",), ()),
        ("whole", ("",), ("",)),
    ],
)
async def test_a_unit_the_source_does_not_track_is_dropped(
    connector: str,
    unit_keys: tuple[str, ...],
    marked: tuple[str, ...],
    _tcn_maker: async_sessionmaker[AsyncSession],
) -> None:
    source = await _tcn_source(_tcn_maker)
    double = _TcnUnits() if connector == "units" else _TcnWhole()
    registry_kind = SourceType.ONSHAPE if connector == "units" else SourceType.GITHUB
    if registry_kind is SourceType.GITHUB:
        async with _tcn_maker() as db:
            row = await db.get(Source, source.id)
            assert row is not None
            row.type = SourceType.GITHUB
            await db.commit()

    outcome = await _tcn_notice(_tcn_maker, source, unit_keys, double)

    assert outcome.marked == marked
    assert tuple(sorted(await _tcn_marks(_tcn_maker, source))) == marked


async def test_a_token_is_cleaned_of_control_characters_and_cut(
    _tcn_maker: async_sessionmaker[AsyncSession],
) -> None:
    source = await _tcn_source(_tcn_maker)
    token = "\x00a\x1b[31m\n‮" + "x" * 300

    await _tcn_notice(_tcn_maker, source, ("dA",), _TcnUnits(), token=token)

    stored = (await _tcn_marks(_tcn_maker, source))["dA"].changed_token
    assert stored == ("a[31m" + "x" * 300)[:128]
    assert len(stored) == 128


async def test_the_acknowledge_hook_is_called_once_per_notice_when_the_connector_has_it(
    _tcn_maker: async_sessionmaker[AsyncSession],
) -> None:
    source = await _tcn_source(_tcn_maker)
    double = _TcnUnits()

    await _tcn_notice(_tcn_maker, source, ("dA",), double)
    await _tcn_notice(_tcn_maker, source, ("dA", "dB"), double)
    await _tcn_notice(_tcn_maker, source, ("dZ",), double)

    assert double.acks == [source.id, source.id, source.id]
    whole = _TcnWhole()
    assert not hasattr(whole, "acknowledge_notice")
    outcome = await _tcn_notice(_tcn_maker, source, ("",), whole)  # a connector with no hook
    assert outcome.marked == ("",)


@pytest.mark.parametrize(
    ("metered", "unit_keys", "acks", "queues"),
    [
        (False, ("dA",), [], True),  # automatic: the worker acknowledges after the sync
        (True, ("dA",), ["ack"], False),  # tell_me: nothing will be queued
        (False, ("dZ",), ["ack"], False),  # it marked nothing
        (False, ("dA", "dB"), [], False),  # mixed: nothing queued, dA's sync still needs it
    ],
    ids=["automatic", "tell_me", "nothing_marked", "mixed"],
)
async def test_the_notice_is_acknowledged_only_when_nothing_will_be_queued(
    metered: bool,
    unit_keys: tuple[str, ...],
    acks: list[str],
    queues: bool,
    _tcn_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A19 (a): an `automatic` notice leaves the generation to the worker's sync, so a failed
    enqueue is retried by the recovery; so does a notice that leaves an `automatic` unit marked
    and unqueued (r2 [1]); any other notice is acknowledged at once."""
    source = await _tcn_source(_tcn_maker)
    await _tcn_policy(_tcn_maker, source, "dB", "tell_me")
    double = _TcnUnits(metered=metered)

    outcome = await _tcn_notice(_tcn_maker, source, unit_keys, double)

    assert ["ack" for _ in double.acks] == acks
    assert outcome.queues is queues
    assert NoticeOutcome().queues is False  # nothing marked: nothing to queue


async def test_it_commits_nothing_and_calls_no_connector_over_the_network(
    _tcn_maker: async_sessionmaker[AsyncSession],
) -> None:
    """The real registry's CAD connector (its acknowledge hook included): zero calls."""
    source = await _tcn_source(_tcn_maker, state={"generation": 2, "acknowledged": 1})
    with respx.mock(assert_all_called=False) as router:
        router.route().mock(return_value=Response(500))
        async with _tcn_maker() as db:
            row = await db.get(Source, source.id)
            assert row is not None
            outcome = await on_change_notice(db, row, ("dA",), "webhook")
            assert outcome == NoticeOutcome(marked=("dA",), sync=())
            assert row.config[_TCN_STATE_KEY]["acknowledged"] == 2  # in place, uncommitted
            await db.rollback()
        assert router.calls.call_count == 0
    await drain_pending_publishes()
    assert await _tcn_marks(_tcn_maker, source) == {}
    async with _tcn_maker() as db:
        stored = await db.get(Source, source.id)
        assert stored is not None and stored.config[_TCN_STATE_KEY]["acknowledged"] == 1


async def test_the_frame_is_published_after_the_commit_and_not_after_a_rollback(
    _tcn_maker: async_sessionmaker[AsyncSession], _tcn_hub: _TcnHub
) -> None:
    source = await _tcn_source(_tcn_maker)
    async with _tcn_maker() as db:
        row = await db.get(Source, source.id)
        assert row is not None
        await on_change_notice(db, row, ("dA",), "webhook", registry=_tcn_registry(_TcnUnits()))
        await db.flush()
        await drain_pending_publishes()
        assert _tcn_hub.graph_changed() == []  # nothing before the commit
        await db.rollback()
    await drain_pending_publishes()
    assert _tcn_hub.graph_changed() == []

    await _tcn_notice(_tcn_maker, source, ("dA",), _TcnUnits())

    ((channel, frame),) = _tcn_hub.graph_changed()
    assert channel == Channel.project(source.project_id)
    assert (frame["source_id"], frame["sync_id"]) == (str(source.id), None)
    assert set(frame["counts"].values()) == {0}


async def test_a_notice_that_marks_nothing_queues_no_frame(
    _tcn_maker: async_sessionmaker[AsyncSession], _tcn_hub: _TcnHub
) -> None:
    source = await _tcn_source(_tcn_maker)

    outcome = await _tcn_notice(_tcn_maker, source, ("dZ",), _TcnUnits())

    assert outcome == NoticeOutcome(marked=(), sync=())
    assert _tcn_hub.graph_changed() == []


async def test_the_event_is_emitted_only_when_the_caller_has_a_user(
    _tcn_maker: async_sessionmaker[AsyncSession],
) -> None:
    source = await _tcn_source(_tcn_maker)
    async with _tcn_maker() as db:
        user = User(supabase_user_id="sb-u", email="u@x.test", data_collection_consent=True)
        db.add(user)
        await db.commit()

    await _tcn_notice(_tcn_maker, source, ("dA",), _TcnUnits(metered=False), user=user)
    await _tcn_notice(_tcn_maker, source, ("dB",), _TcnUnits(metered=False))

    async with _tcn_maker() as db:
        events = list(await db.scalars(select(DataEvent)))
    assert [(e.event_type, e.payload) for e in events] == [
        (
            "source.change_noticed",
            {"source_id": str(source.id), "units": 1, "via": "webhook", "synced": 1},
        )
    ]


# ------------------------------------------------------------------ a sync takes its marks off


async def _tcn_run(
    maker: async_sessionmaker[AsyncSession],
    source: Source,
    connector: _TcnUnits,
    unit_key: str | None,
) -> Sync:
    sync_id = await run_sync(
        source_id=source.id, sessionmaker=maker, connector=connector,  # type: ignore[arg-type]
        secret_store=InMemorySecretStore(), force=True, unit_key=unit_key,
    )  # fmt: skip
    await drain_pending_publishes()
    async with maker() as db:
        sync = await db.get(Sync, sync_id)
        assert sync is not None
        return sync


async def test_a_unit_sync_clears_its_units_mark_only_and_announces_it_when_nothing_changed(
    _tcn_maker: async_sessionmaker[AsyncSession], _tcn_hub: _TcnHub
) -> None:
    source = await _tcn_source(_tcn_maker)
    await _tcn_notice(_tcn_maker, source, ("", "dA", "dB"), _TcnUnits())
    _tcn_hub.published.clear()

    sync = await _tcn_run(_tcn_maker, source, _TcnUnits(), "dA")

    assert (sync.status, sync.entities_created, sync.entities_updated) == (
        JobStatus.SUCCEEDED,
        0,
        0,
    )
    assert set(await _tcn_marks(_tcn_maker, source)) == {"", "dB"}
    ((_, frame),) = _tcn_hub.graph_changed()
    assert (frame["source_id"], frame["sync_id"], set(frame["counts"].values())) == (
        str(source.id),
        None,
        {0},
    )


async def test_a_whole_source_sync_clears_every_units_mark(
    _tcn_maker: async_sessionmaker[AsyncSession],
) -> None:
    source = await _tcn_source(_tcn_maker)
    await _tcn_notice(_tcn_maker, source, ("", "dA", "dB"), _TcnUnits())

    sync = await _tcn_run(_tcn_maker, source, _TcnUnits(), None)

    assert sync.status is JobStatus.SUCCEEDED
    assert await _tcn_marks(_tcn_maker, source) == {}


@pytest.mark.parametrize("unit_key", ["dA", None])
async def test_a_failed_sync_clears_no_mark(
    unit_key: str | None,
    _tcn_maker: async_sessionmaker[AsyncSession],
    _tcn_hub: _TcnHub,
) -> None:
    source = await _tcn_source(_tcn_maker)
    await _tcn_notice(_tcn_maker, source, ("", "dA", "dB"), _TcnUnits())
    _tcn_hub.published.clear()

    sync = await _tcn_run(_tcn_maker, source, _TcnUnits(fail=True), unit_key)

    assert sync.status is JobStatus.FAILED
    assert set(await _tcn_marks(_tcn_maker, source)) == {"", "dA", "dB"}
    assert _tcn_hub.graph_changed() == []


async def test_a_unit_sync_acknowledges_the_whole_generation_but_the_other_units_mark_stays(
    _tcn_maker: async_sessionmaker[AsyncSession],
) -> None:
    """`worker._run` acknowledges the source's whole webhook generation after a successful unit
    sync when no `automatic` mark is left (A19 (b)): B's pending change, under `tell_me`, is
    acknowledged at the connector by a sync of A. That is acceptable only because B's MARK keeps
    the change: proven here (an `automatic` B: `test_change_notice_starters.py`)."""
    source = await _tcn_source(_tcn_maker, state={"generation": 5, "acknowledged": 3})
    double = _TcnUnits()
    await _tcn_notice(_tcn_maker, source, ("dA",), double)
    await _tcn_notice(_tcn_maker, source, ("dB",), double)

    sync_id = await worker._run(
        double, source.id, _tcn_maker, InMemorySecretStore(), SyncTrigger.MANUAL,
        None, None, True, None, None, unit_key="dA",
    )  # fmt: skip
    await drain_pending_publishes()

    async with _tcn_maker() as db:
        sync = await db.get(Sync, sync_id)
        stored = await db.get(Source, source.id)
        assert sync is not None and stored is not None
        assert (sync.status, sync.unit_key) == (JobStatus.SUCCEEDED, "dA")
        assert stored.config[_TCN_STATE_KEY]["acknowledged"] == 5  # B's generation went too
        marks, _ = await marked_units(db, source.project_id, source.team_id)
    assert set(await _tcn_marks(_tcn_maker, source)) == {"dB"}
    assert [(m.unit_key, m.policy) for m in marks] == [("dB", "tell_me")]  # B still reads changed


class _TcnSkips(_TcnUnits):
    """A double whose cheap probe answers "unchanged" (the sync is skipped, A18 (a)); with
    `late` it first lands a notice for dA, after the sync started (A18 (b))."""

    cheap_probe = True

    def __init__(
        self,
        *,
        skip: bool = True,
        late: tuple[async_sessionmaker[AsyncSession], Source] | None = None,
    ) -> None:
        super().__init__()
        self.skip, self.late = skip, late

    async def detect_changes(self, ctx: SyncContext) -> bool:
        if self.late is not None:
            maker, source = self.late
            await _tcn_notice(maker, source, ("dA",), _TcnUnits())
        return not self.skip


async def _tcn_probed_run(
    maker: async_sessionmaker[AsyncSession], source: Source, connector: _TcnSkips, unit: str | None
) -> Sync:
    """A run that asks the probe first (not forced), on a source with a cursor."""
    async with maker() as db:
        row = await db.get(Source, source.id)
        assert row is not None
        row.cursor = {"dA": "m1", "dB": "m1"}
        await db.commit()
    sync_id = await run_sync(
        source_id=source.id, sessionmaker=maker, connector=connector,  # type: ignore[arg-type]
        secret_store=InMemorySecretStore(), unit_key=unit,
    )  # fmt: skip
    await drain_pending_publishes()
    async with maker() as db:
        sync = await db.get(Sync, sync_id)
        assert sync is not None
        return sync


@pytest.mark.parametrize(("unit_key", "left"), [("dA", {"", "dB"}), (None, set())])
async def test_a_sync_skipped_as_unchanged_clears_its_marks_and_announces_it(
    unit_key: str | None,
    left: set[str],
    _tcn_maker: async_sessionmaker[AsyncSession],
    _tcn_hub: _TcnHub,
) -> None:
    source = await _tcn_source(_tcn_maker)
    await _tcn_notice(_tcn_maker, source, ("", "dA", "dB"), _TcnUnits())
    _tcn_hub.published.clear()

    sync = await _tcn_probed_run(_tcn_maker, source, _TcnSkips(), unit_key)

    assert (sync.status, sync.unchanged) == (JobStatus.SUCCEEDED, True)
    assert set(await _tcn_marks(_tcn_maker, source)) == left
    ((_, frame),) = _tcn_hub.graph_changed()
    assert (frame["source_id"], frame["sync_id"], set(frame["counts"].values())) == (
        str(source.id),
        None,
        {0},
    )


@pytest.mark.parametrize("skip", [True, False], ids=["skipped", "synced"])
async def test_a_notice_that_lands_after_the_sync_started_survives_it(
    skip: bool, _tcn_maker: async_sessionmaker[AsyncSession]
) -> None:
    """dB's notice came before the sync started: cleared. dA's landed during it: the sync's data
    predates that change, so its mark stays (A18 (b))."""
    source = await _tcn_source(_tcn_maker)
    await _tcn_notice(_tcn_maker, source, ("dB",), _TcnUnits())

    sync = await _tcn_probed_run(
        _tcn_maker, source, _TcnSkips(skip=skip, late=(_tcn_maker, source)), None
    )

    assert (sync.status, sync.unchanged) == (JobStatus.SUCCEEDED, skip)
    marks = await _tcn_marks(_tcn_maker, source)
    assert set(marks) == {"dA"}
    assert sync.started_at is not None and marks["dA"].changed_at > sync.started_at


# ------------------------------------------------------------------ shared code


@pytest.mark.parametrize("module", ["change_notices", "sync_units"])
def test_the_shared_modules_name_no_vendor(module: str) -> None:
    text = inspect.getsource({"change_notices": change_notices, "sync_units": sync_units}[module])
    for vendor in ("onshape", "github", "gitlab", "kicad", "altium"):
        assert vendor not in text.lower()


async def test_no_job_or_sync_is_recorded_by_a_notice(
    _tcn_maker: async_sessionmaker[AsyncSession],
) -> None:
    source = await _tcn_source(_tcn_maker)

    await _tcn_notice(_tcn_maker, source, ("dA",), _TcnUnits(metered=False))

    async with _tcn_maker() as db:
        assert await db.scalar(select(func.count()).select_from(Sync)) == 0


# ------------------------------------- what the CAD source's notices acknowledge (U6, r2 0 1)


async def _tcn_deliver(maker: async_sessionmaker[AsyncSession], source: Source, doc: str) -> bool:
    """One webhook delivery for `doc`, as the route takes it: inside a lease it is marked by the
    hint itself; the delivery that takes the lease asks the choke point after its limiters."""
    from solus_api.routers.webhooks import _accept_onshape_hint

    body = {"documentId": doc, "messageId": f"m-{uuid.uuid4()}", "event": "onshape.model.x"}
    async with maker() as db:
        row = await db.get(Source, source.id, with_for_update=True)
        assert row is not None
        hint = await _accept_onshape_hint(db, row, json.dumps(body).encode())
        if hint.schedule:
            await on_change_notice(db, row, [doc], "webhook")
            await db.commit()
    return hint.schedule


@pytest.mark.parametrize("policy", ["automatic", None])
async def test_a_tell_me_notice_never_acknowledges_what_a_waiting_automatic_unit_needs(
    policy: str | None, _tcn_maker: async_sessionmaker[AsyncSession]
) -> None:
    """dB (`tell_me`) takes the lease; dA's notice lands inside it (marked, not queued); dB's next
    one lands inside it too. With dA `automatic`, that last notice leaves the generation to dA's
    sync, which the recovery queues; with every unit `tell_me` it acknowledges as before."""
    source, _ = await _tcns_cad(_tcn_maker, policy=policy)
    taken = [await _tcn_deliver(_tcn_maker, source, doc) for doc in ("dB", "dA", "dB")]
    third = await _tcns_state(_tcn_maker, source.id)
    redis = AsyncMock()

    recovered = await worker.recover_onshape_hints({"sessionmaker": _tcn_maker, "redis": redis})

    assert taken == [True, False, False]
    if policy is None:
        assert third["acknowledged"] == third["generation"] == 3
        assert recovered == 0
        redis.enqueue_job.assert_not_awaited()
        return
    assert third.get("acknowledged", 0) < third["generation"] == 3
    assert recovered == 1
    assert redis.enqueue_job.await_args_list == [_tcns_recovery_job(source, unit_key="dA")]
    await _tcns_run(_tcn_maker, source, "dA")
    last = await _tcns_state(_tcn_maker, source.id)
    assert last["acknowledged"] == last["generation"]
    assert set(await _tcns_marks(_tcn_maker, source.id)) == {"dB"}  # dB keeps its badge


async def _tcn_reconciled(maker: async_sessionmaker[AsyncSession], source: Source) -> None:
    """The owed whole-source reconcile succeeded: it acknowledges the generation it captured."""
    async with maker() as db:
        row = await db.get(Source, source.id, with_for_update=True)
        assert row is not None
        save_state(row, acknowledge_state(state_for(row), 1))
        await db.commit()


@pytest.mark.parametrize("stale", [False, True], ids=["recorded", "unrecorded"])
async def test_the_recovery_keeps_a_held_notices_own_mark_and_marks_no_other_unit(
    stale: bool, _tcn_maker: async_sessionmaker[AsyncSession]
) -> None:
    """r2 [0]: an approved write owes generation 1; dA's `tell_me` notice lands while that is owed
    (generation 2, not acknowledged); the reconcile then acknowledges 1. The recovery acknowledges
    2 and leaves dA's mark as it is: no whole-source mark, dB unmarked. A later generation whose
    own notice never marked a unit (`stale`) is still swept whole."""
    source, _ = await _tcns_cad(_tcn_maker, state=owe_reconcile(hint_state({})))
    await _tcns_policy(_tcn_maker, source, "dB", "tell_me")
    await _tcn_deliver(_tcn_maker, source, "dA")
    await _tcn_reconciled(_tcn_maker, source)
    if stale:  # a delivery the route dropped after raising the generation
        async with _tcn_maker() as db:
            row = await db.get(Source, source.id, with_for_update=True)
            assert row is not None
            save_state(row, hint_state(state_for(row), event_id="m-late"))
            await db.commit()
    redis = AsyncMock()

    await worker.recover_onshape_hints({"sessionmaker": _tcn_maker, "redis": redis})

    marks = await _tcns_marks(_tcn_maker, source.id)
    left = await _tcns_state(_tcn_maker, source.id)
    redis.enqueue_job.assert_not_awaited()
    assert left["acknowledged"] == left["generation"] == (3 if stale else 2)
    if stale:
        assert {key: row.changed_via for key, row in marks.items()} == {
            "": "sweep", "dA": "sweep", "dB": "sweep"
        }  # fmt: skip
        return
    assert {key: row.changed_via for key, row in marks.items()} == {"dA": "webhook"}
