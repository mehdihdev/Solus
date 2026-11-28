"""SOLUSDEV-330 P8b review round 4 (lane U15): the one definition of "a review's Apply is under
way" that the review's read, the purge, the Sync section's `review_id` and a new review's
expiry all share: the review is `ready` and its NEWEST Apply job (its author's, in its project
and team) is queued or running and younger than an Apply can run.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from solus_api.models import Job, JobKind, JobStatus, NodeSyncReview, User, utcnow
from solus_api.services.node_sync import staged_review
from solus_api.services.node_sync import sync_unit_types as nt
from solus_api.services.node_sync.review_applying import (
    REVIEW_APPLY_HOLD,
    REVIEW_APPLY_REF,
    review_applying,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_sync_unit_tables import _sutb_project, _sutb_review

_TRAP_YOUNG = timedelta(seconds=1)


async def _trap_review(db: AsyncSession, state: str = "ready") -> tuple[dict[str, Any], uuid.UUID]:
    ids: dict[str, Any] = await _sutb_project(db)
    review = _sutb_review(ids, state=state)
    db.add(review)
    await db.flush()
    return ids, review.id


def _trap_job(
    ids: dict[str, Any], review_id: uuid.UUID, status: JobStatus, age: timedelta, **over: Any
) -> Job:
    values: dict[str, Any] = {
        "project_id": ids["project"], "team_id": ids["team"], "kind": JobKind.SYNC,
        "status": status, "created_by": ids["user"], "created_at": utcnow() - age,
        "result_ref": staged_review.apply_ref(review_id), **over,
    }  # fmt: skip
    return Job(**values)


async def _trap_held(db: AsyncSession, review_id: uuid.UUID) -> bool:
    await db.flush()
    row = NodeSyncReview
    return bool(await db.scalar(select(review_applying(row)).where(row.id == review_id)))


def test_the_hold_is_an_apply_s_bound_and_the_ref_is_the_apply_s() -> None:
    assert timedelta(seconds=nt.REVIEW_APPLY_SECONDS + 60) == REVIEW_APPLY_HOLD
    review_id = uuid.uuid4()
    assert staged_review.apply_ref(review_id) == f"{REVIEW_APPLY_REF}{review_id}"


async def test_a_ready_review_whose_newest_apply_is_queued_or_running_is_held(
    db: AsyncSession,
) -> None:
    for status in (JobStatus.QUEUED, JobStatus.RUNNING):
        ids, review_id = await _trap_review(db)
        db.add(_trap_job(ids, review_id, status, _TRAP_YOUNG))
        assert await _trap_held(db, review_id), status


async def test_no_apply_a_settled_newest_or_an_apply_past_its_bound_is_not_held(
    db: AsyncSession,
) -> None:
    ids, none = await _trap_review(db)
    assert not await _trap_held(db, none)
    ids, settled = await _trap_review(db)
    db.add(_trap_job(ids, settled, JobStatus.RUNNING, timedelta(seconds=30)))
    db.add(_trap_job(ids, settled, JobStatus.FAILED, _TRAP_YOUNG))  # the newest
    assert not await _trap_held(db, settled)
    ids, old = await _trap_review(db)
    db.add(_trap_job(ids, old, JobStatus.RUNNING, REVIEW_APPLY_HOLD * 2))
    assert not await _trap_held(db, old)


async def test_only_a_ready_review_and_only_its_author_s_job_hold_it(db: AsyncSession) -> None:
    ids, queued = await _trap_review(db, state="queued")
    db.add(_trap_job(ids, queued, JobStatus.RUNNING, _TRAP_YOUNG))
    assert not await _trap_held(db, queued)
    other = User(supabase_user_id=f"sub-{uuid.uuid4()}", email="trap-other@example.com")
    db.add(other)
    await db.flush()
    ids, theirs = await _trap_review(db)
    db.add(_trap_job(ids, theirs, JobStatus.RUNNING, _TRAP_YOUNG, created_by=other.id))
    assert not await _trap_held(db, theirs)
