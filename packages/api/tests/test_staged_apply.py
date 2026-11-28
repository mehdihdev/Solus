"""SOLUSDEV-330 P8-30b: the Apply step of a review (spec A22; docs/api/workspace.md "Sync per
node").

Apply is a compare-and-swap: the staged result lands only when the unit's base (its last
succeeded sync and its cursor entries) is still the review's, checked inside the commit's own
transaction under the source's sync lock. A stale Apply is the review's failure, not the
source's. Apply spends no call (a respx router answering 500 to anything counts them).
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Final

import pytest
import respx
from conftest import bearer, create_project, create_team
from fastapi import FastAPI
from httpx import AsyncClient, Response
from solus_api.connectors import runtime
from solus_api.connectors.contracts import SyncResult
from solus_api.models import (
    GraphEntity,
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
from solus_api.services.node_sync import staged_apply, staged_review
from solus_api.services.node_sync import sync_unit_types as nt
from solus_api.services.node_sync import sync_units as su
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_node_sync_routes import _TnsrWorld
from test_staged_review import (
    _TSR_STAGED_A,
    _tsr_document,
    _tsr_graph,
    _tsr_part,
    _tsr_placed,
    _tsr_registry,
    _tsr_row,
    _tsr_staged,
    _tsr_wire,
    _tsr_world,
    _TsrCad,
    _TsrPlan,
)

_TSA_WAIT: Final = 30.0  # seconds any wait of this file may take
_TSA_CAROL: Final = {"sub": "00000000-0000-0000-0000-0000000ca501", "email": "carol@example.com"}
_TSA_FINISH: Final = "solus_api.services.node_sync.staged_finish.finish_staged_apply"
#: What an ordinary sync of dA lands while an Apply is held: newer than the review's copy.
_TSA_NEWER: Final = SyncResult(
    entities=[
        _tsr_document(),
        _tsr_part("dA:e1:p1", "bracket v3"),
        _tsr_part("dA:e1:p2", "arm"),
        _tsr_part("dA:e1:p3", "wrist"),
    ],
    relations=[_tsr_placed([2.0, 0.0, 0.0])],
    cursor={"microversions": {"dA": "m3"}},
)


@dataclass
class _TsaHold:
    """Holds the Apply's begin (`before` it or `after` it) until the test releases it."""

    where: str
    entered: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)

    async def pause(self, at: str) -> None:
        if self.where == at:
            self.entered.set()
            await asyncio.wait_for(self.release.wait(), _TSA_WAIT)


@pytest.fixture
def _tsa_maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def _tsa_runner(app: FastAPI) -> AsyncIterator[staged_review.ReviewRunner]:
    runner = staged_review.review_runner(app.state)
    yield runner
    await asyncio.wait_for(runner.aclose(), _TSA_WAIT)


@pytest.fixture
def _tsa_no_calls() -> Iterator[respx.Router]:
    with respx.mock(assert_all_called=False) as router:
        router.route().respond(500)
        yield router
    assert len(router.calls) == 0, f"an Apply made {len(router.calls)} call(s)"


def _tsa_hold(monkeypatch: pytest.MonkeyPatch, where: str) -> _TsaHold:
    """Hold the begin of a sync that carries a job (the Apply's); a sync with none runs free."""
    hold, real = _TsaHold(where), runtime._begin_sync

    async def held(
        maker: Any, source_id: uuid.UUID, trigger: SyncTrigger, job_id: uuid.UUID | None,
        unit_key: str | None = None,
    ) -> Any:  # fmt: skip
        if job_id is not None:
            await hold.pause("before")
        begun = await real(maker, source_id, trigger, job_id, unit_key)
        if job_id is not None:
            await hold.pause("after")
        return begun

    monkeypatch.setattr(runtime, "_begin_sync", held)
    return hold


async def _tsa_ordinary(app: FastAPI, world: _TnsrWorld, maker: Any) -> None:
    """An ordinary sync of dA, as the worker runs one, landing `_TSA_NEWER`."""
    connector = _TsrCad(_TsrPlan(result=_TSA_NEWER))
    sync_id = await runtime.run_sync(
        source_id=world.cad, sessionmaker=maker, connector=connector,
        secret_store=app.state.secret_store, force=True, unit_key="dA",
    )  # fmt: skip
    async with maker() as db:
        sync = await db.get(Sync, sync_id)
        assert sync is not None and sync.status is JobStatus.SUCCEEDED


async def _tsa_apply(client: AsyncClient, world: _TnsrWorld, review: dict[str, Any]) -> Any:
    return await client.post(
        f"{world.base}/sync-reviews/{review['review_id']}/apply",
        headers=_TSA_HEADERS["alice"],
    )


_TSA_HEADERS: dict[str, dict[str, str]] = {}  # the people of the running test, set by `_tsa_ready`


async def _tsa_ready(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    runner: staged_review.ReviewRunner,
    people: tuple[dict[str, str], dict[str, str]],
) -> tuple[_TnsrWorld, dict[str, Any]]:
    """The world and a ready review of dA by Alice (its staged copy is `_TSR_STAGED_A`)."""
    _TSA_HEADERS.update(alice=people[0], bob=people[1])
    world = await _tsr_world(client, people[0], people[1], db)
    return world, await _tsr_staged(client, app, world, db, runner, people[0])


async def _tsa_outcome(
    maker: async_sessionmaker[AsyncSession], response: Response
) -> tuple[Sync, Job]:
    """The Apply's Sync row and Job, from its 202."""
    assert response.status_code == 202, response.text
    job_id = uuid.UUID(response.json()["data"]["job_id"])
    async with maker() as db:
        sync, job = (
            await db.scalar(select(Sync).where(Sync.job_id == job_id)),
            await db.get(Job, job_id),
        )
    assert sync is not None and job is not None
    return sync, job


async def _tsa_source(maker: async_sessionmaker[AsyncSession], world: _TnsrWorld) -> Source:
    async with maker() as db:
        source = await db.get(Source, world.cad)
        assert source is not None
        return source


async def _tsa_name(maker: async_sessionmaker[AsyncSession], world: _TnsrWorld, key: str) -> str:
    async with maker() as db:
        row = await db.get(GraphEntity, world.nodes[key])
        assert row is not None
        return row.name


async def _tsa_read(client: AsyncClient, world: _TnsrWorld, review_id: Any, who: str) -> Any:
    return await client.get(f"{world.base}/sync-reviews/{review_id}", headers=_TSA_HEADERS[who])


def _tsa_failed_stale(sync: Sync, job: Job) -> None:
    assert (sync.status, sync.unit_key) == (JobStatus.FAILED, "dA")
    assert job.status is JobStatus.FAILED and (job.error or {}).get("code") == "review_stale"


# ------------------------------------------------------------------- the compare-and-swap


@pytest.mark.parametrize("where", ["before", "after"])
async def test_an_ordinary_sync_beside_the_apply_wins_and_the_apply_is_stale(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsa_maker: async_sessionmaker[AsyncSession],
    _tsa_runner: staged_review.ReviewRunner,
    _tsa_no_calls: respx.Router,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
    _tsa_frames: list[uuid.UUID],
) -> None:
    world, review = await _tsa_ready(client, app, db, _tsa_runner, (alice_headers, bob_headers))
    hold = _tsa_hold(monkeypatch, where)
    applying = asyncio.create_task(_tsa_apply(client, world, review))
    await asyncio.wait_for(hold.entered.wait(), _TSA_WAIT)

    await _tsa_ordinary(app, world, _tsa_maker)
    _tsa_frames.clear()
    last_error = (await _tsa_source(_tsa_maker, world)).last_error
    hold.release.set()
    response = await asyncio.wait_for(applying, _TSA_WAIT)

    # The newer rows and cursor stand: the older staged copy did not land over them.
    assert await _tsa_name(_tsa_maker, world, "dA:e1:p1") == "bracket v3"
    source = await _tsa_source(_tsa_maker, world)
    assert source.cursor["microversions"]["dA"] == "m3"
    assert (source.status, source.last_error) == (SourceStatus.CONNECTED, last_error)
    _tsa_failed_stale(*await _tsa_outcome(_tsa_maker, response))
    row = await _tsr_row(_tsa_maker, review["review_id"])
    assert (row.state, row.reason, row.result) == ("failed", "review_stale", None)
    read = (await _tsa_read(client, world, review["review_id"], "alice")).json()["data"]
    assert (read["state"], read["reason"]) == ("failed", "review_stale")
    assert (read["apply"]["state"], read["apply"]["reason"]) == ("failed", "review_stale")
    assert _tsa_frames == [world.cad]  # the stale end tells the panel to read again


async def test_a_stale_apply_frees_the_source_and_keeps_its_last_error(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsa_maker: async_sessionmaker[AsyncSession],
    _tsa_runner: staged_review.ReviewRunner,
    _tsa_no_calls: respx.Router,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world, review = await _tsa_ready(client, app, db, _tsa_runner, (alice_headers, bob_headers))
    earlier = {"code": "earlier", "message": "An earlier sync failed"}
    async with _tsa_maker() as other:
        await other.execute(update(Source).where(Source.id == world.cad).values(last_error=earlier))
        await other.commit()
    before = await _tsr_graph(_tsa_maker, world.project)
    hold = _tsa_hold(monkeypatch, "after")
    applying = asyncio.create_task(_tsa_apply(client, world, review))
    await asyncio.wait_for(hold.entered.wait(), _TSA_WAIT)
    async with _tsa_maker() as other:  # another sync of the unit succeeds while Apply is held
        other.add(
            Sync(
                source_id=world.cad, project_id=world.project, trigger=SyncTrigger.MANUAL,
                status=JobStatus.SUCCEEDED, started_at=utcnow(), finished_at=utcnow(),
                unit_key="dA",
            )
        )  # fmt: skip
        await other.commit()

    hold.release.set()
    response = await asyncio.wait_for(applying, _TSA_WAIT)

    assert await _tsr_graph(_tsa_maker, world.project) == before
    source = await _tsa_source(_tsa_maker, world)
    assert (source.status, source.last_error) == (SourceStatus.CONNECTED, earlier)
    _tsa_failed_stale(*await _tsa_outcome(_tsa_maker, response))
    async with _tsa_maker() as check:
        kept = await check.scalar(
            select(NodeSyncReview.result).where(NodeSyncReview.id == uuid.UUID(review["review_id"]))
        )
    assert kept is None


def test_the_staged_copy_is_older_than_the_ordinary_sync() -> None:
    """The fixtures say what the cases above rely on."""
    assert _TSR_STAGED_A.cursor != _TSA_NEWER.cursor
    assert _tsr_registry() is not None and _tsr_wire is not None


# ------------------------------------------- a failed Apply keeps the review; the finish


@dataclass
class _TsaFinish:
    """Every inline finish (its ids) and every job the fake ARQ pool was asked to run."""

    inline: list[tuple[Any, ...]] = field(default_factory=list)
    jobs: list[tuple[Any, ...]] = field(default_factory=list)

    async def enqueue_job(self, name: str, *args: Any, **_kwargs: Any) -> None:
        self.jobs.append((name, *args))


@pytest.fixture
def _tsa_finish(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> _TsaFinish:
    spy = _TsaFinish()

    async def finish(_deps: Any, *ids: Any, **_rest: Any) -> None:
        spy.inline.append(ids)

    monkeypatch.setattr(_TSA_FINISH, finish)
    monkeypatch.setattr(app.state, "arq_pool", spy, raising=False)
    return spy


@pytest.fixture
def _tsa_frames(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    """The source of every zero-count `graph.changed` frame queued (the panel reads on one);
    a test clears it once its review is ready."""
    frames, queue = [], su.queue_marks_frame

    def announce(session: AsyncSession, source: Source) -> None:
        frames.append(source.id)
        queue(session, source)

    monkeypatch.setattr(su, "queue_marks_frame", announce)
    return frames


def _tsa_block(monkeypatch: pytest.MonkeyPatch, fail_once: bool = False) -> asyncio.Event:
    """The commit's graph write: fails once (`fail_once`), else blocks until the bound or a
    cancel ends it. The event is set when the write is reached."""
    entered, real, failures = asyncio.Event(), runtime.apply_sync_result, [fail_once]

    async def write(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        if failures.pop() if failures else False:
            raise RuntimeError("graph write failed")
        if not fail_once:
            await asyncio.wait_for(asyncio.Event().wait(), _TSA_WAIT)
        return await real(*args, **kwargs)

    monkeypatch.setattr(runtime, "apply_sync_result", write)
    return entered


async def _tsa_kept(
    client: AsyncClient,
    maker: async_sessionmaker[AsyncSession],
    world: _TnsrWorld,
    review: Any,
    job: Job,
) -> None:
    """The review is `ready` again with its stored result, the Source is not left syncing, and
    the read names the failed Apply with the job's code (the panel's "Apply again" line)."""
    row = await _tsr_row(maker, review["review_id"])
    assert (row.state, row.reason, row.result is not None) == ("ready", None, True)
    assert (await _tsa_source(maker, world)).status is SourceStatus.CONNECTED
    read = (await _tsa_read(client, world, review["review_id"], "alice")).json()["data"]
    assert read["state"] == "ready"
    code = (job.error or {}).get("code")
    assert read["apply"] == {"job_id": str(job.id), "state": "failed", "reason": code}


async def _tsa_hidden(client: AsyncClient, world: _TnsrWorld, review_id: Any) -> None:
    """Still 404 for a teammate and for another team's member."""
    carol = bearer(_TSA_CAROL["sub"], _TSA_CAROL["email"])
    team_b = await create_team(client, carol, name="Team B")
    project_b = await create_project(client, carol, team_b["id"])
    for path, who in (
        (f"{world.base}/sync-reviews/{review_id}", _TSA_HEADERS["bob"]),
        (f"{world.base}/sync-reviews/{review_id}", carol),
        (f"/api/v1/projects/{project_b['id']}/sync-reviews/{review_id}", carol),
    ):
        assert (await client.get(path, headers=who)).status_code == 404, path


async def test_a_graph_write_failure_keeps_the_review_and_a_second_apply_lands_it(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsa_maker: async_sessionmaker[AsyncSession],
    _tsa_runner: staged_review.ReviewRunner,
    _tsa_no_calls: respx.Router,
    _tsa_finish: _TsaFinish,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    _tsa_frames: list[uuid.UUID],
) -> None:
    world, review = await _tsa_ready(client, app, db, _tsa_runner, (alice_headers, bob_headers))
    _tsa_block(monkeypatch, fail_once=True)
    caplog.clear()
    _tsa_frames.clear()

    sync, job = await _tsa_outcome(_tsa_maker, await _tsa_apply(client, world, review))

    assert (sync.status, (job.error or {}).get("code")) == (JobStatus.FAILED, "sync_error")
    assert _tsa_frames == [world.cad]  # the failed end tells the panel to read again
    failed = [r for r in caplog.records if r.getMessage().startswith("staged sync failed:")]
    assert failed and "code=sync_error error=RuntimeError" in failed[0].getMessage()
    # The error's TYPE, never its text (a database error's text carries the CAD rows' values).
    assert all(r.exc_info is None and r.exc_text is None for r in failed)
    assert all("graph write failed" not in r.getMessage() for r in caplog.records)
    await _tsa_kept(client, _tsa_maker, world, review, job)
    assert _tsa_finish.inline == []  # a failed Apply never finishes

    again, second = await _tsa_outcome(_tsa_maker, await _tsa_apply(client, world, review))

    assert again.status is JobStatus.SUCCEEDED
    assert await _tsa_name(_tsa_maker, world, "dA:e1:p1") == "bracket v2"
    row = await _tsr_row(_tsa_maker, review["review_id"])
    assert (row.state, row.result) == ("applied", None)
    assert _tsa_finish.inline == [(world.cad, "dA", again.id)]
    read = (await _tsa_read(client, world, review["review_id"], "alice")).json()["data"]
    assert read["apply"] == {"job_id": str(second.id), "state": "succeeded", "reason": None}


async def test_an_apply_past_its_bound_fails_timeout_and_keeps_the_review(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsa_maker: async_sessionmaker[AsyncSession],
    _tsa_runner: staged_review.ReviewRunner,
    _tsa_no_calls: respx.Router,
    _tsa_finish: _TsaFinish,
    monkeypatch: pytest.MonkeyPatch,
    _tsa_frames: list[uuid.UUID],
) -> None:
    world, review = await _tsa_ready(client, app, db, _tsa_runner, (alice_headers, bob_headers))
    entered = _tsa_block(monkeypatch)
    monkeypatch.setattr(nt, "REVIEW_APPLY_SECONDS", 0.2)
    _tsa_frames.clear()

    sync, job = await _tsa_outcome(_tsa_maker, await _tsa_apply(client, world, review))

    assert entered.is_set()
    assert (sync.status, (job.error or {}).get("code")) == (JobStatus.FAILED, "timeout")
    assert job.status is JobStatus.FAILED and _tsa_frames == [world.cad]
    await _tsa_kept(client, _tsa_maker, world, review, job)
    assert await _tsa_name(_tsa_maker, world, "dA:e1:p1") == "bracket"
    assert _tsa_finish.inline == []


async def test_a_cancelled_apply_is_recorded_and_keeps_the_review(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsa_maker: async_sessionmaker[AsyncSession],
    _tsa_runner: staged_review.ReviewRunner,
    _tsa_no_calls: respx.Router,
    _tsa_finish: _TsaFinish,
    monkeypatch: pytest.MonkeyPatch,
    _tsa_frames: list[uuid.UUID],
) -> None:
    world, review = await _tsa_ready(client, app, db, _tsa_runner, (alice_headers, bob_headers))
    entered = _tsa_block(monkeypatch)
    _tsa_frames.clear()
    applying = asyncio.create_task(_tsa_apply(client, world, review))
    await asyncio.wait_for(entered.wait(), _TSA_WAIT)

    await asyncio.wait_for(_tsa_runner.aclose(), _TSA_WAIT)  # an API shutdown cancels it
    sync, job = await _tsa_outcome(_tsa_maker, await asyncio.wait_for(applying, _TSA_WAIT))

    assert sync.status is JobStatus.FAILED
    assert (job.status, (job.error or {}).get("code")) == (JobStatus.FAILED, "sync_cancelled")
    assert _tsa_frames == [world.cad]
    await _tsa_kept(client, _tsa_maker, world, review, job)
    assert _tsa_finish.inline == []


@pytest.mark.parametrize(
    ("inline", "redis_url", "queued"),
    [(True, None, False), (False, "redis://queue.invalid:6379/0", True), (False, None, False)],
    ids=["sync_inline", "worker_queue", "neither"],
)
async def test_a_succeeded_apply_drops_the_result_and_dispatches_the_finish_once(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsa_maker: async_sessionmaker[AsyncSession],
    _tsa_runner: staged_review.ReviewRunner,
    _tsa_no_calls: respx.Router,
    _tsa_finish: _TsaFinish,
    monkeypatch: pytest.MonkeyPatch,
    inline: bool,
    redis_url: str | None,
    queued: bool,
    _tsa_frames: list[uuid.UUID],
) -> None:
    world, review = await _tsa_ready(client, app, db, _tsa_runner, (alice_headers, bob_headers))
    chosen = {"sync_inline": inline, "redis_url": redis_url}
    monkeypatch.setattr(app.state, "settings", app.state.settings.model_copy(update=chosen))
    _tsa_frames.clear()

    sync, job = await _tsa_outcome(_tsa_maker, await _tsa_apply(client, world, review))

    assert (sync.status, job.status) == (JobStatus.SUCCEEDED, JobStatus.SUCCEEDED)
    row = await _tsr_row(_tsa_maker, review["review_id"])
    assert (row.state, row.result) == ("applied", None)
    ids = (str(world.cad), "dA", str(sync.id))
    assert _tsa_finish.jobs == ([("finish_staged_apply", *ids)] if queued else [])
    assert _tsa_finish.inline == ([] if queued else [(world.cad, "dA", sync.id)])
    read = (await _tsa_read(client, world, review["review_id"], "alice")).json()["data"]
    assert (read["state"], read["reason"]) == ("applied", None)
    assert read["apply"] == {"job_id": str(job.id), "state": "succeeded", "reason": None}
    assert world.cad in _tsa_frames  # the landed end tells the panel to read again
    await _tsa_hidden(client, world, review["review_id"])


def _tsa_outcomes(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """The error code of every sync outcome event the commits emit (None: succeeded)."""
    from solus_api.connectors.sync_events import emit_sync_outcome as real

    seen: list[str | None] = []

    async def emit(session: AsyncSession, **kwargs: Any) -> None:
        seen.append(kwargs.get("error_code"))
        await real(session, **kwargs)

    monkeypatch.setattr(runtime, "emit_sync_outcome", emit)
    return seen


async def _tsa_applied(maker: async_sessionmaker[AsyncSession], review: dict[str, Any]) -> None:
    row = await _tsr_row(maker, review["review_id"])
    assert (row.state, row.reason, row.result) == ("applied", None, None)


# ------------------------------------------------- P8 A23 (b): Apply's commit and its end


async def test_two_applies_of_one_review_land_it_once_and_it_reads_applied(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsa_maker: async_sessionmaker[AsyncSession],
    _tsa_runner: staged_review.ReviewRunner,
    _tsa_no_calls: respx.Router,
    _tsa_finish: _TsaFinish,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A double click: both requests read `ready` before either goes on. The review lands once;
    the other Apply lands nothing and is told the review is not ready, never `review_stale`."""
    world, review = await _tsa_ready(client, app, db, _tsa_runner, (alice_headers, bob_headers))
    outcomes, both, real = _tsa_outcomes(monkeypatch), asyncio.Barrier(2), staged_apply._sa_check

    async def check(*args: Any) -> None:
        await real(*args)
        await asyncio.wait_for(both.wait(), _TSA_WAIT)

    monkeypatch.setattr(staged_apply, "_sa_check", check)
    responses = await asyncio.wait_for(
        asyncio.gather(_tsa_apply(client, world, review), _tsa_apply(client, world, review)),
        _TSA_WAIT,
    )

    ends = [await _tsa_outcome(_tsa_maker, response) for response in responses]
    codes = {(sync.status, (job.error or {}).get("code")) for sync, job in ends}
    assert codes == {(JobStatus.SUCCEEDED, None), (JobStatus.FAILED, "review_not_ready")}
    assert sorted(outcomes, key=str) == [None, "review_not_ready"]
    await _tsa_applied(_tsa_maker, review)
    assert await _tsa_name(_tsa_maker, world, "dA:e1:p1") == "bracket v2"
    (landed,) = [sync for sync, _ in ends if sync.status is JobStatus.SUCCEEDED]
    assert _tsa_finish.inline == [(world.cad, "dA", landed.id)]


@pytest.mark.parametrize("made", ["after_the_fetch", "before_the_fetch"])
async def test_apply_clears_only_the_marks_made_up_to_the_reviews_fetch(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsa_maker: async_sessionmaker[AsyncSession],
    _tsa_runner: staged_review.ReviewRunner,
    _tsa_no_calls: respx.Router,
    _tsa_finish: _TsaFinish,
    made: str,
) -> None:
    """A notice that came after the review read the unit is newer than what Apply lands: its
    mark stays (A18 b, counted from the fetch); one from before the fetch is cleared."""
    world, review = await _tsa_ready(client, app, db, _tsa_runner, (alice_headers, bob_headers))
    fetched = (await _tsr_row(_tsa_maker, review["review_id"])).created_at
    at = fetched + timedelta(microseconds=1 if made == "after_the_fetch" else -1)
    async with _tsa_maker() as other:
        mark = await other.scalar(
            select(SourceSyncUnit).where(
                SourceSyncUnit.source_id == world.cad, SourceSyncUnit.unit_key == "dA"
            )
        )
        if mark is None:
            mark = SourceSyncUnit(
                project_id=world.project, team_id=uuid.UUID(world.team), source_id=world.cad,
                unit_key="dA",
            )  # fmt: skip
            other.add(mark)
        mark.changed_at, mark.changed_via, mark.changed_token = at, "webhook", "t2"
        await other.commit()

    sync, _ = await _tsa_outcome(_tsa_maker, await _tsa_apply(client, world, review))

    assert sync.status is JobStatus.SUCCEEDED
    async with _tsa_maker() as check:
        kept = await check.scalar(
            select(SourceSyncUnit.changed_at).where(
                SourceSyncUnit.source_id == world.cad, SourceSyncUnit.unit_key == "dA"
            )
        )
    assert kept == (at if made == "after_the_fetch" else None)


def _tsa_tail(monkeypatch: pytest.MonkeyPatch, end: str) -> asyncio.Event:
    """The work after the commit committed (the expertise recompute): it ends with the bound's
    `TimeoutError` at that await (`timeout`), or blocks there until a cancel (`cancel`)."""
    from solus_api.agent import expertise

    entered = asyncio.Event()

    async def tail(*_args: Any) -> None:
        entered.set()
        if end == "timeout":
            raise TimeoutError
        await asyncio.wait_for(asyncio.Event().wait(), _TSA_WAIT)

    monkeypatch.setattr(expertise, "recompute_after_sync", tail)
    return entered


@pytest.mark.parametrize("end", ["timeout", "cancel"])
async def test_an_apply_ended_after_its_commit_landed_stands_and_still_finishes(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsa_maker: async_sessionmaker[AsyncSession],
    _tsa_runner: staged_review.ReviewRunner,
    _tsa_no_calls: respx.Router,
    _tsa_finish: _TsaFinish,
    monkeypatch: pytest.MonkeyPatch,
    end: str,
) -> None:
    world, review = await _tsa_ready(client, app, db, _tsa_runner, (alice_headers, bob_headers))
    outcomes, entered = _tsa_outcomes(monkeypatch), _tsa_tail(monkeypatch, end)
    applying = asyncio.create_task(_tsa_apply(client, world, review))
    await asyncio.wait_for(entered.wait(), _TSA_WAIT)
    if end == "cancel":
        await asyncio.wait_for(_tsa_runner.aclose(), _TSA_WAIT)  # an API shutdown cancels it

    sync, job = await _tsa_outcome(_tsa_maker, await asyncio.wait_for(applying, _TSA_WAIT))

    assert (sync.status, job.status, job.error) == (JobStatus.SUCCEEDED, JobStatus.SUCCEEDED, None)
    assert outcomes == [None]  # one outcome, the success; no second, failed one
    await _tsa_applied(_tsa_maker, review)
    assert await _tsa_name(_tsa_maker, world, "dA:e1:p1") == "bracket v2"
    assert (await _tsa_source(_tsa_maker, world)).status is SourceStatus.CONNECTED
    assert _tsa_finish.inline == [(world.cad, "dA", sync.id)]


async def test_a_finish_that_cannot_be_queued_is_logged_never_raised(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A queue failure after a committed Apply ends in one warning with ids and the error's type;
    the Apply's task never fails on it (the twin and scenes then follow at the next sync)."""
    from types import SimpleNamespace

    from solus_api.routers import sources as routers_sources

    class _TsaDeadPool:
        async def enqueue_job(self, *args: object) -> None:
            raise ConnectionError("redis is gone")

    async def _dead(app: object) -> _TsaDeadPool:
        return _TsaDeadPool()

    monkeypatch.setattr(routers_sources, "_arq_pool", _dead)
    settings = SimpleNamespace(sync_inline=False, redis_url="redis://localhost:1/0")
    app: Any = SimpleNamespace(state=SimpleNamespace(settings=settings))
    source = SimpleNamespace(id=uuid.uuid4())
    subject: Any = SimpleNamespace(source=source, unit_key="dA")
    caplog.clear()
    await staged_apply._sa_finish(app, subject, uuid.uuid4())
    lines = [r.getMessage() for r in caplog.records]
    assert any(line.startswith("staged apply finish not queued:") for line in lines), lines
    assert all("redis" not in line for line in lines)  # the error's type, never its text


# ----------------------------------------------------------- the review read names its Apply


@pytest.mark.parametrize(("where", "word"), [("before", "queued"), ("after", "running")])
async def test_the_review_read_during_an_apply_names_it_queued_or_running(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsa_maker: async_sessionmaker[AsyncSession],
    _tsa_runner: staged_review.ReviewRunner,
    _tsa_no_calls: respx.Router,
    _tsa_finish: _TsaFinish,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
    word: str,
) -> None:
    """A frame read before the commit lands finds the review `ready` and its Apply under way:
    the panel keeps waiting, never shows the failure line. Others still read 404."""
    world, review = await _tsa_ready(client, app, db, _tsa_runner, (alice_headers, bob_headers))
    hold = _tsa_hold(monkeypatch, where)
    applying = asyncio.create_task(_tsa_apply(client, world, review))
    await asyncio.wait_for(hold.entered.wait(), _TSA_WAIT)

    during = (await _tsa_read(client, world, review["review_id"], "alice")).json()["data"]
    await _tsa_hidden(client, world, review["review_id"])
    hold.release.set()
    _, job = await _tsa_outcome(_tsa_maker, await asyncio.wait_for(applying, _TSA_WAIT))

    assert during["state"] == "ready"
    assert during["apply"] == {"job_id": str(job.id), "state": word, "reason": None}
    after = (await _tsa_read(client, world, review["review_id"], "alice")).json()["data"]
    assert (after["state"], after["apply"]["state"]) == ("applied", "succeeded")


async def test_an_apply_that_cannot_begin_ends_failed_and_tells_the_panel(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsa_maker: async_sessionmaker[AsyncSession],
    _tsa_runner: staged_review.ReviewRunner,
    _tsa_no_calls: respx.Router,
    _tsa_finish: _TsaFinish,
    _tsa_frames: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A begin that raises (no Sync row was made) leaves no Apply job queued forever: the job
    ends `failed` `interrupted`, the review stays `ready` with its copy, and the frame is sent."""
    world, review = await _tsa_ready(client, app, db, _tsa_runner, (alice_headers, bob_headers))

    async def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("begin failed")

    monkeypatch.setattr(runtime, "_begin_sync", broken)
    _tsa_frames.clear()

    response = await _tsa_apply(client, world, review)

    assert response.status_code == 202, response.text
    async with _tsa_maker() as session:
        job = await session.get(Job, uuid.UUID(response.json()["data"]["job_id"]))
    assert job is not None and job.status is JobStatus.FAILED
    assert (job.error or {}).get("code") == "interrupted" and job.finished_at is not None
    assert _tsa_frames == [world.cad]
    await _tsa_kept(client, _tsa_maker, world, review, job)
