"""SOLUSDEV-330 P8b review round 2 (lane U7): what an Apply does to its SOURCE, and the end of a
review row a crash left fetching (docs/api/workspace.md "Sync per node").

(a) An Apply lands only while its source is still connected (not PENDING or DISCONNECTED: the
spend rule's set). A revoke that came first makes it land nothing; the review ends as the purge
ends it (`expired`, its copy dropped); the source's status is never moved back by the Apply.
(b) An Apply makes no call, so it never changes whether a source reads as in error: a landed,
stale or failed Apply leaves an ERROR source's status and `last_error` exactly as they were.
(c) A review left `queued` or `running` past its expiry ends `failed` `sync_cancelled` by the
stored purge, and then falls under the 7-day delete.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from typing import Any, Final

import pytest
import respx
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.connectors import runtime
from solus_api.connectors.contracts import ConnectorError, SyncContext, SyncResult
from solus_api.models import (
    AccountConnection,
    Job,
    JobStatus,
    NodeSyncReview,
    Source,
    SourceStatus,
    SourceSyncUnit,
    Sync,
    SyncTrigger,
    utcnow,
)
from solus_api.services import connections
from solus_api.services.node_sync import staged_review
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_node_sync_routes import _TnsrWorld
from test_staged_apply import (
    _TSA_WAIT,
    _tsa_apply,
    _tsa_block,
    _tsa_hold,
    _tsa_name,
    _tsa_ready,
    _tsa_source,
    _TsaFinish,
)
from test_staged_review import (
    _TSR_STAGED_A,
    _tsr_graph,
    _tsr_registry,
    _tsr_review,
    _tsr_row,
    _tsr_wire,
    _tsr_world,
    _TsrCad,
    _TsrPlan,
)
from test_sync_unit_tables import _sutb_project, _sutb_review

_TSAS_BROKEN: Final = {"code": "invalid_credentials", "message": "Reconnect this account"}


@pytest.fixture
def _tsas_maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def _tsas_runner(app: FastAPI) -> Any:
    runner = staged_review.review_runner(app.state)
    yield runner
    await asyncio.wait_for(runner.aclose(), _TSA_WAIT)


@pytest.fixture
def _tsas_world(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsas_runner: staged_review.ReviewRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    """Builds the world and a ready review of dA by Alice; no call is made, no finish runs."""
    spy = _TsaFinish()

    async def finish(_deps: Any, *ids: Any, **_rest: Any) -> None:
        spy.inline.append(ids)

    monkeypatch.setattr("solus_api.services.node_sync.staged_finish.finish_staged_apply", finish)

    async def build() -> tuple[_TnsrWorld, dict[str, Any]]:
        return await _tsa_ready(client, app, db, _tsas_runner, (alice_headers, bob_headers))

    return build


@pytest.fixture
def _tsas_no_calls() -> Any:
    with respx.mock(assert_all_called=False) as router:
        router.route().respond(500)
        yield router
    assert len(router.calls) == 0, f"an Apply made {len(router.calls)} call(s)"


async def _tsas_job(maker: async_sessionmaker[AsyncSession], response: Any) -> Job:
    assert response.status_code == 202, response.text
    async with maker() as db:
        job = await db.get(Job, uuid.UUID(response.json()["data"]["job_id"]))
    assert job is not None
    return job


async def _tsas_syncs(maker: async_sessionmaker[AsyncSession], job: Job) -> list[JobStatus]:
    async with maker() as db:
        return list(await db.scalars(select(Sync.status).where(Sync.job_id == job.id)))


async def _tsas_revoke(app: FastAPI, maker: async_sessionmaker[AsyncSession], world: Any) -> None:
    """The owner revokes the account connection the CAD source is bound to."""
    async with maker() as db:
        source = await db.get(Source, world.cad)
        assert source is not None and source.connection_id is not None
        connection = await db.get(AccountConnection, source.connection_id)
        assert connection is not None
        assert await connections.revoke_connection(db, app.state.secret_store, connection) == 1
        await db.commit()


async def _tsas_set_status(
    maker: async_sessionmaker[AsyncSession], world: Any, status: SourceStatus, error: Any
) -> None:
    async with maker() as db:
        await db.execute(
            update(Source).where(Source.id == world.cad).values(status=status, last_error=error)
        )
        await db.commit()


# ------------------------------------------------------------- (a) a revoke beside an Apply


@pytest.mark.parametrize("where", ["before", "after"])
async def test_an_apply_after_a_revoke_lands_nothing_and_the_source_stays_disconnected(
    client: AsyncClient,
    app: FastAPI,
    _tsas_maker: async_sessionmaker[AsyncSession],
    _tsas_world: Any,
    _tsas_no_calls: respx.Router,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
) -> None:
    """The revoke lands before the Apply's begin (`before`) or between its begin and its commit
    (`after`): the commit refuses, the review ends `expired` with its copy dropped, the job is
    failed `not_connected`, and the source reads DISCONNECTED with no credential."""
    world, review = await _tsas_world()
    before = await _tsr_graph(_tsas_maker, world.project)
    hold = _tsa_hold(monkeypatch, where)
    applying = asyncio.create_task(_tsa_apply(client, world, review))
    await asyncio.wait_for(hold.entered.wait(), _TSA_WAIT)

    await _tsas_revoke(app, _tsas_maker, world)
    hold.release.set()
    job = await _tsas_job(_tsas_maker, await asyncio.wait_for(applying, _TSA_WAIT))

    source = await _tsa_source(_tsas_maker, world)
    assert (source.status, source.secret_ref, source.connection_id) == (
        SourceStatus.DISCONNECTED, None, None,
    )  # fmt: skip
    assert await _tsr_graph(_tsas_maker, world.project) == before
    assert JobStatus.SUCCEEDED not in await _tsas_syncs(_tsas_maker, job)
    assert (job.status, (job.error or {}).get("code")) == (JobStatus.FAILED, "not_connected")
    row = await _tsr_row(_tsas_maker, review["review_id"])
    assert (row.state, row.result) == ("expired", None)


async def test_a_revoke_waits_for_an_apply_whose_commit_passed_its_check(
    client: AsyncClient,
    app: FastAPI,
    _tsas_maker: async_sessionmaker[AsyncSession],
    _tsas_world: Any,
    _tsas_no_calls: respx.Router,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Past the check, the commit holds the source's row (a revoke locks it), so no revoke lands
    between the check and the rows: the Apply lands, then the revoke disconnects the source."""
    world, review = await _tsas_world()
    entered, release, real = asyncio.Event(), asyncio.Event(), runtime.apply_sync_result

    async def write(*args: Any, **kwargs: Any) -> Any:  # the graph write, held by the test
        entered.set()
        await asyncio.wait_for(release.wait(), _TSA_WAIT)
        return await real(*args, **kwargs)

    monkeypatch.setattr(runtime, "apply_sync_result", write)
    applying = asyncio.create_task(_tsa_apply(client, world, review))
    await asyncio.wait_for(entered.wait(), _TSA_WAIT)

    async with _tsas_maker() as db:
        with pytest.raises(DBAPIError, match="could not obtain lock"):
            await db.execute(
                select(Source.id).where(Source.id == world.cad).with_for_update(nowait=True)
            )
    release.set()
    job = await _tsas_job(_tsas_maker, await asyncio.wait_for(applying, _TSA_WAIT))
    await _tsas_revoke(app, _tsas_maker, world)

    assert job.status is JobStatus.SUCCEEDED
    assert (await _tsa_source(_tsas_maker, world)).status is SourceStatus.DISCONNECTED


async def test_a_row_that_references_the_source_goes_in_while_an_apply_holds_it(
    client: AsyncClient,
    _tsas_maker: async_sessionmaker[AsyncSession],
    _tsas_world: Any,
    _tsas_no_calls: respx.Router,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Apply's lock on the source row keeps its key free: a new review or a mark of the same
    source (each a key share of it) goes in at once, while a revoke's lock still waits."""
    world, review = await _tsas_world()
    entered, release, real = asyncio.Event(), asyncio.Event(), runtime.apply_sync_result

    async def write(*args: Any, **kwargs: Any) -> Any:  # the graph write, held by the test
        entered.set()
        await asyncio.wait_for(release.wait(), _TSA_WAIT)
        return await real(*args, **kwargs)

    monkeypatch.setattr(runtime, "apply_sync_result", write)
    applying = asyncio.create_task(_tsa_apply(client, world, review))
    await asyncio.wait_for(entered.wait(), _TSA_WAIT)
    try:
        held = await _tsr_row(_tsas_maker, review["review_id"])
        async with _tsas_maker() as db:
            await db.execute(text("SET LOCAL lock_timeout = '200ms'"))
            db.add(_tsas_copy(held))
            db.add(
                SourceSyncUnit(
                    project_id=held.project_id, team_id=held.team_id, source_id=world.cad,
                    unit_key="dZ", changed_at=utcnow(), changed_via="webhook",
                )
            )  # fmt: skip
            await db.commit()
        async with _tsas_maker() as db:
            with pytest.raises(DBAPIError, match="could not obtain lock"):
                await db.execute(
                    select(Source.id).where(Source.id == world.cad).with_for_update(nowait=True)
                )
    finally:
        release.set()
        job = await _tsas_job(_tsas_maker, await asyncio.wait_for(applying, _TSA_WAIT))
    assert job.status is JobStatus.SUCCEEDED


def _tsas_copy(row: NodeSyncReview) -> NodeSyncReview:
    """A new, ended review of the same source and person (no result): a row that references it."""
    return NodeSyncReview(
        project_id=row.project_id, team_id=row.team_id, source_id=row.source_id,
        unit_key="dB", entity_id=row.entity_id, user_id=row.user_id, state="failed",
        base_sync_id=row.base_sync_id, base_cursor_digest=row.base_cursor_digest,
    )  # fmt: skip


# --------------------------------------------------- (b) an Apply never touches an error


@pytest.mark.parametrize(
    ("status", "error", "after"),
    [
        (SourceStatus.ERROR, _TSAS_BROKEN, (SourceStatus.ERROR, _TSAS_BROKEN)),
        (SourceStatus.CONNECTED, None, (SourceStatus.CONNECTED, None)),
    ],
    ids=["error", "connected"],
)
async def test_a_landed_apply_leaves_an_error_source_in_error(
    client: AsyncClient,
    _tsas_maker: async_sessionmaker[AsyncSession],
    _tsas_world: Any,
    _tsas_no_calls: respx.Router,
    status: SourceStatus,
    error: Any,
    after: tuple[SourceStatus, Any],
) -> None:
    world, review = await _tsas_world()
    await _tsas_set_status(_tsas_maker, world, status, error)

    job = await _tsas_job(_tsas_maker, await _tsa_apply(client, world, review))

    assert job.status is JobStatus.SUCCEEDED
    assert await _tsa_name(_tsas_maker, world, "dA:e1:p1") == "bracket v2"  # the copy landed
    source = await _tsa_source(_tsas_maker, world)
    assert (source.status, source.last_error) == after


async def test_a_stale_apply_leaves_an_error_source_in_error(
    client: AsyncClient,
    _tsas_maker: async_sessionmaker[AsyncSession],
    _tsas_world: Any,
    _tsas_no_calls: respx.Router,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world, review = await _tsas_world()
    await _tsas_set_status(_tsas_maker, world, SourceStatus.ERROR, _TSAS_BROKEN)
    hold = _tsa_hold(monkeypatch, "after")
    applying = asyncio.create_task(_tsa_apply(client, world, review))
    await asyncio.wait_for(hold.entered.wait(), _TSA_WAIT)
    async with _tsas_maker() as other:  # another sync of the unit succeeded meanwhile
        other.add(
            Sync(
                source_id=world.cad, project_id=world.project, trigger=SyncTrigger.MANUAL,
                status=JobStatus.SUCCEEDED, started_at=utcnow(), finished_at=utcnow(),
                unit_key="dA",
            )
        )  # fmt: skip
        await other.commit()
    hold.release.set()

    job = await _tsas_job(_tsas_maker, await asyncio.wait_for(applying, _TSA_WAIT))

    assert (job.error or {}).get("code") == "review_stale"
    source = await _tsa_source(_tsas_maker, world)
    assert (source.status, source.last_error) == (SourceStatus.ERROR, _TSAS_BROKEN)


async def test_a_failed_apply_leaves_an_error_source_in_error(
    client: AsyncClient,
    _tsas_maker: async_sessionmaker[AsyncSession],
    _tsas_world: Any,
    _tsas_no_calls: respx.Router,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world, review = await _tsas_world()
    await _tsas_set_status(_tsas_maker, world, SourceStatus.ERROR, _TSAS_BROKEN)
    _tsa_block(monkeypatch, fail_once=True)

    job = await _tsas_job(_tsas_maker, await _tsa_apply(client, world, review))

    assert (job.error or {}).get("code") == "sync_error"
    source = await _tsa_source(_tsas_maker, world)
    assert (source.status, source.last_error) == (SourceStatus.ERROR, _TSAS_BROKEN)
    row = await _tsr_row(_tsas_maker, review["review_id"])
    assert (row.state, row.result is not None) == ("ready", True)


# ------------------------------------------------------ (c) a row a crash left fetching


async def test_the_stored_purge_ends_a_review_left_fetching_and_the_delete_takes_it(
    db: AsyncSession, engine: AsyncEngine
) -> None:
    """Rows a crash left `queued` or `running` past their expiry end `failed` `sync_cancelled`;
    one made over 7 days ago is then deleted. One still inside its expiry (a live fetch) stays."""
    ids = await _sutb_project(db)
    now, week = utcnow(), timedelta(days=8)
    rows = {
        ("queued", "old"): _sutb_review(ids, state="queued", created_at=now - week,
                                        expires_at=now - week),
        ("running", "old"): _sutb_review(ids, state="running", created_at=now - week,
                                         expires_at=now - week),
        ("running", "late"): _sutb_review(ids, state="running", created_at=now - timedelta(hours=1),
                                          expires_at=now - timedelta(minutes=40)),
        ("queued", "live"): _sutb_review(ids, state="queued", created_at=now,
                                         expires_at=now + timedelta(minutes=20)),
    }  # fmt: skip
    db.add_all(rows.values())
    await db.commit()

    await staged_review.purge_stored_reviews(async_sessionmaker(engine))

    async with async_sessionmaker(engine)() as check:
        left = {
            row.id: (row.state, row.reason) for row in await check.scalars(select(NodeSyncReview))
        }
    assert left == {
        rows[("running", "late")].id: ("failed", "sync_cancelled"),
        rows[("queued", "live")].id: ("queued", None),
    }


# ------------------------------------- (d) a fetch's last write lands only on a fetching row


class _TsasBadPlan(_TsrPlan):
    """A fetch that waits at its gate, then fails with a connector error."""

    async def run(self, ctx: SyncContext) -> SyncResult:
        await super().run(ctx)
        raise ConnectorError("upstream_error", "The fetch failed")


#: How the row ended while its fetch ran: the stored purge, or another end state written.
_TSAS_ENDED: Final = {
    "purged": ("failed", "sync_cancelled", False),
    "expired": ("expired", None, False),
    "ready": ("ready", None, True),
}


async def _tsas_end(maker: async_sessionmaker[AsyncSession], review_id: Any, how: str) -> None:
    """End the fetching row under its fetch: the real purge past its expiry, or a direct write."""
    review = NodeSyncReview.id == uuid.UUID(str(review_id))
    async with maker() as db:
        if how == "purged":
            past = utcnow() - timedelta(seconds=1)
            await db.execute(update(NodeSyncReview).where(review).values(expires_at=past))
        else:
            kept: dict[str, Any] | None = {"entities": []} if how == "ready" else None
            await db.execute(update(NodeSyncReview).where(review).values(state=how, result=kept))
        await db.commit()
    if how == "purged":
        await staged_review.purge_stored_reviews(maker)


@pytest.mark.parametrize("how", sorted(_TSAS_ENDED))
@pytest.mark.parametrize("path", ["ready", "error", "cancel"])
async def test_a_fetch_that_ends_after_its_row_ended_stores_nothing(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsas_maker: async_sessionmaker[AsyncSession],
    _tsas_runner: staged_review.ReviewRunner,
    _tsas_no_calls: respx.Router,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    path: str,
    how: str,
) -> None:
    """A row the purge ended (or any other end state) while its fetch ran keeps its state and
    reason: the fetch's `ready`, `failed` or `sync_cancelled` write lands on no row, queues no
    frame, and the ready path says so in one info line."""
    world = await _tsr_world(client, alice_headers, bob_headers, db)
    kind = _TsasBadPlan if path == "error" else _TsrPlan
    plan = kind(result=_TSR_STAGED_A, gate=asyncio.Event())
    await _tsr_wire(app, db, _tsr_registry(cad=_TsrCad(plan)))
    started = await _tsr_review(client, world, world.nodes["dA:e1:p1"], alice_headers)
    review_id = started.json()["data"]["review_id"]
    await asyncio.wait_for(plan.entered.wait(), _TSA_WAIT)
    await _tsas_end(_tsas_maker, review_id, how)
    frames: list[uuid.UUID] = []
    monkeypatch.setattr(
        "solus_api.services.node_sync.sync_units.queue_marks_frame",
        lambda _s, source: frames.append(source.id),
    )
    caplog.set_level("INFO", logger=staged_review.__name__)

    if path == "cancel":
        await asyncio.wait_for(_tsas_runner.aclose(), _TSA_WAIT)
    else:
        assert plan.gate is not None
        plan.gate.set()
        await asyncio.wait_for(_tsas_runner.idle(), _TSA_WAIT)

    row = await _tsr_row(_tsas_maker, review_id)
    assert (row.state, row.reason, row.result is not None) == _TSAS_ENDED[how]
    assert frames == []
    said = [r.getMessage() for r in caplog.records if r.getMessage().startswith("review not ")]
    assert said == (
        [f"review not stored: review={review_id} write=ready state=ended"]
        if path == "ready"
        else []
    )
