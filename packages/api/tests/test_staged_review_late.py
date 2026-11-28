"""SOLUSDEV-330 P8b review round 3 (lane U12): a review whose newest Apply is queued or running
reads `ready` past its `expires_at`, and the purge keeps its copy, until that Apply settles
(docs/api/workspace.md "Sync per node": the review stays `ready` until the commit lands). With
no Apply, a settled one, or one older than an Apply can run, the ordinary rule holds: it reads
`expired` and the purge drops its copy.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from typing import Any

import pytest
import respx
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.models import Job, JobKind, JobStatus, NodeSyncReview, utcnow
from solus_api.services.node_sync import staged_review
from solus_api.services.node_sync import sync_unit_types as nt
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_node_sync_routes import _TnsrWorld
from test_staged_apply import (
    _TSA_HEADERS,
    _TSA_WAIT,
    _tsa_apply,
    _tsa_hold,
    _tsa_read,
    _tsa_ready,
    _TsaFinish,
)
from test_staged_review import _tsr_review, _tsr_row


@pytest.fixture
def _tsrl_maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def _tsrl_runner(app: FastAPI) -> Any:
    runner = staged_review.review_runner(app.state)
    yield runner
    await asyncio.wait_for(runner.aclose(), _TSA_WAIT)


@pytest.fixture
def _tsrl_world(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsrl_runner: staged_review.ReviewRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    """Builds the world and a ready review of dA by Alice; no finish runs."""
    spy = _TsaFinish()

    async def finish(_deps: Any, *ids: Any, **_rest: Any) -> None:
        spy.inline.append(ids)

    monkeypatch.setattr("solus_api.services.node_sync.staged_finish.finish_staged_apply", finish)

    async def build() -> tuple[_TnsrWorld, dict[str, Any]]:
        return await _tsa_ready(client, app, db, _tsrl_runner, (alice_headers, bob_headers))

    return build


@pytest.fixture
def _tsrl_no_calls() -> Any:
    with respx.mock(assert_all_called=False) as router:
        router.route().respond(500)
        yield router
    assert len(router.calls) == 0, f"an Apply made {len(router.calls)} call(s)"


async def _tsrl_late(maker: async_sessionmaker[AsyncSession], review_id: Any) -> None:
    """The review's `expires_at` passes (a minute ago)."""
    async with maker() as db:
        await db.execute(
            update(NodeSyncReview)
            .where(NodeSyncReview.id == uuid.UUID(str(review_id)))
            .values(expires_at=utcnow() - timedelta(minutes=1))
        )
        await db.commit()


async def _tsrl_job(
    maker: async_sessionmaker[AsyncSession], review_id: Any, status: JobStatus, age: timedelta
) -> uuid.UUID:
    """An Apply job of the review, as `apply_review` queues one, `age` old."""
    row = await _tsr_row(maker, review_id)
    async with maker() as db:
        job = Job(
            project_id=row.project_id, team_id=row.team_id, kind=JobKind.SYNC, status=status,
            created_by=row.user_id, result_ref=staged_review.apply_ref(row.id),
            created_at=utcnow() - age,
        )  # fmt: skip
        db.add(job)
        await db.commit()
        return job.id


async def _tsrl_read(client: AsyncClient, world: _TnsrWorld, review_id: Any) -> dict[str, Any]:
    response = await _tsa_read(client, world, review_id, "alice")
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


@pytest.mark.parametrize("status", [JobStatus.QUEUED, JobStatus.RUNNING], ids=["queued", "running"])
async def test_a_late_review_with_an_apply_under_way_reads_ready_and_keeps_its_copy(
    client: AsyncClient,
    _tsrl_maker: async_sessionmaker[AsyncSession],
    _tsrl_world: Any,
    status: JobStatus,
) -> None:
    world, review = await _tsrl_world()
    await _tsrl_late(_tsrl_maker, review["review_id"])
    job_id = await _tsrl_job(_tsrl_maker, review["review_id"], status, timedelta(seconds=1))

    data = await _tsrl_read(client, world, review["review_id"])

    assert data["state"] == "ready"
    assert data["apply"] == {"job_id": str(job_id), "state": status.value, "reason": None}
    row = await _tsr_row(_tsrl_maker, review["review_id"])
    assert (row.state, row.result is not None) == ("ready", True)


@pytest.mark.parametrize(
    ("status", "age"),
    [
        (None, timedelta(seconds=1)),
        (JobStatus.FAILED, timedelta(seconds=1)),
        (JobStatus.RUNNING, timedelta(seconds=nt.REVIEW_APPLY_SECONDS * 2)),
    ],
    ids=["no-apply", "failed-apply", "apply-older-than-its-bound"],
)
async def test_a_late_review_with_no_apply_under_way_reads_expired_and_loses_its_copy(
    client: AsyncClient,
    _tsrl_maker: async_sessionmaker[AsyncSession],
    _tsrl_world: Any,
    status: JobStatus | None,
    age: timedelta,
) -> None:
    world, review = await _tsrl_world()
    await _tsrl_late(_tsrl_maker, review["review_id"])
    if status is not None:
        await _tsrl_job(_tsrl_maker, review["review_id"], status, age)

    data = await _tsrl_read(client, world, review["review_id"])

    assert data["state"] == "expired"
    row = await _tsr_row(_tsrl_maker, review["review_id"])
    assert (row.state, row.result) == ("expired", None)


async def _tsrl_section(client: AsyncClient, world: _TnsrWorld, ref: str = "dA:e1:p1") -> Any:
    """The Sync section's `review_id` as Alice reads it."""
    node = world.nodes[ref]
    response = await client.get(f"{world.base}/entities/{node}/sync", headers=_TSA_HEADERS["alice"])
    assert response.status_code == 200, response.text
    return response.json()["data"]["review_id"]


@pytest.mark.parametrize("status", [JobStatus.QUEUED, JobStatus.RUNNING], ids=["queued", "running"])
async def test_a_late_review_with_an_apply_under_way_is_the_sync_sections_review(
    client: AsyncClient,
    _tsrl_maker: async_sessionmaker[AsyncSession],
    _tsrl_world: Any,
    status: JobStatus,
) -> None:
    """Round 4 (U15): the reopened panel follows the Apply (the section names the review)."""
    world, review = await _tsrl_world()
    await _tsrl_late(_tsrl_maker, review["review_id"])
    await _tsrl_job(_tsrl_maker, review["review_id"], status, timedelta(seconds=1))

    assert await _tsrl_section(client, world) == review["review_id"]
    assert (await _tsrl_read(client, world, review["review_id"]))["state"] == "ready"


@pytest.mark.parametrize(
    "jobs",
    [
        (),
        ((JobStatus.RUNNING, timedelta(seconds=30)), (JobStatus.FAILED, timedelta(seconds=1))),
        ((JobStatus.RUNNING, timedelta(seconds=nt.REVIEW_APPLY_SECONDS * 2)),),
    ],
    ids=["no-apply", "newest-apply-failed", "apply-older-than-its-bound"],
)
async def test_a_late_review_with_no_apply_under_way_is_not_the_sections_and_reads_expired(
    client: AsyncClient,
    _tsrl_maker: async_sessionmaker[AsyncSession],
    _tsrl_world: Any,
    jobs: tuple[tuple[JobStatus, timedelta], ...],
) -> None:
    """The section, the read and the purge share one rule: the NEWEST Apply, within its bound."""
    world, review = await _tsrl_world()
    await _tsrl_late(_tsrl_maker, review["review_id"])
    for status, age in jobs:
        await _tsrl_job(_tsrl_maker, review["review_id"], status, age)

    assert await _tsrl_section(client, world) is None
    assert (await _tsrl_read(client, world, review["review_id"]))["state"] == "expired"
    row = await _tsr_row(_tsrl_maker, review["review_id"])
    assert (row.state, row.result) == ("expired", None)


async def _tsrl_reviews(maker: async_sessionmaker[AsyncSession]) -> int:
    async with maker() as db:
        return len((await db.scalars(select(NodeSyncReview.id))).all())


async def test_reviewing_the_unit_again_while_its_apply_is_under_way_is_refused_and_keeps_it(
    client: AsyncClient,
    _tsrl_maker: async_sessionmaker[AsyncSession],
    _tsrl_world: Any,
) -> None:
    """Round 4 (U15): no second fetch of the unit (the calls are not spent twice) and the copy
    the pressed Apply lands stays."""
    world, review = await _tsrl_world()
    await _tsrl_job(_tsrl_maker, review["review_id"], JobStatus.QUEUED, timedelta(seconds=1))

    again = await _tsr_review(client, world, world.nodes["dA:e1:p1"], _TSA_HEADERS["alice"])

    assert (again.status_code, again.json()["error"]["code"]) == (409, "sync_in_progress")
    assert again.json()["error"]["message"] == "A sync is already running for this source"
    row = await _tsr_row(_tsrl_maker, review["review_id"])
    assert (row.state, row.result is not None, await _tsrl_reviews(_tsrl_maker)) == (
        "ready",
        True,
        1,
    )


async def test_reviewing_another_unit_while_an_apply_is_under_way_keeps_that_reviews_copy(
    client: AsyncClient,
    _tsrl_maker: async_sessionmaker[AsyncSession],
    _tsrl_world: Any,
    _tsrl_runner: staged_review.ReviewRunner,
) -> None:
    """A new review drops the person's other ready copies, never one whose Apply is under way."""
    world, review = await _tsrl_world()
    await _tsrl_job(_tsrl_maker, review["review_id"], JobStatus.QUEUED, timedelta(seconds=1))

    other = await _tsr_review(client, world, world.nodes["dB:e2:p2"], _TSA_HEADERS["alice"])
    assert other.status_code == 202, other.text
    await asyncio.wait_for(_tsrl_runner.idle(), _TSA_WAIT)

    row = await _tsr_row(_tsrl_maker, review["review_id"])
    assert (row.state, row.result is not None) == ("ready", True)


async def test_an_apply_whose_review_passes_its_expiry_before_its_commit_reads_ready_then_applied(
    client: AsyncClient,
    _tsrl_maker: async_sessionmaker[AsyncSession],
    _tsrl_world: Any,
    _tsrl_no_calls: respx.Router,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The panel is never told a review expired for changes that then land: the Apply is held
    past its begin (its job running, the review row free), the expiry passes, a read purges."""
    world, review = await _tsrl_world()
    hold = _tsa_hold(monkeypatch, "after")
    applying = asyncio.create_task(_tsa_apply(client, world, review))
    try:
        await asyncio.wait_for(hold.entered.wait(), _TSA_WAIT)
        await _tsrl_late(_tsrl_maker, review["review_id"])
        during = await _tsrl_read(client, world, review["review_id"])
    finally:
        hold.release.set()
        response = await asyncio.wait_for(applying, _TSA_WAIT)
    assert response.status_code == 202, response.text

    assert (during["state"], during["apply"]["state"]) == ("ready", "running")
    after = await _tsrl_read(client, world, review["review_id"])
    assert (after["state"], after["apply"]["state"]) == ("applied", "succeeded")
