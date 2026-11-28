"""The one definition of "a review's Apply is under way" (SOLUSDEV-330 P8b, docs/api/workspace.md
"Sync per node"). The review's read, the purge, the Sync section's `review_id` and a new review's
expiry all use it, so a late review held by its Apply reads `ready`, keeps its copy, is reopened
from the Sync section and is not dropped by the person's next review, under one rule and one
bound. It imports neither `staged_review` nor `node_sync_service` (both import it).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Final

from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.orm import aliased

from solus_api import models as orm
from solus_api.services.node_sync import sync_unit_types as nt

REVIEW_APPLY_REF: Final = "node_sync_review:"  # an Apply job's `result_ref`: this, then the id
#: While its newest Apply is under way a review keeps reading `ready` and keeps its copy (no
#: longer than an Apply can run: a job a crash left running does not hold it past its expiry).
_REVIEW_APPLY_UNDER_WAY: Final = (orm.JobStatus.QUEUED, orm.JobStatus.RUNNING)
REVIEW_APPLY_HOLD: Final = timedelta(seconds=nt.REVIEW_APPLY_SECONDS + 60)


def review_applying(review: type[orm.NodeSyncReview]) -> ColumnElement[bool]:
    """True for a `ready` review whose NEWEST Apply job (its author's, in its project and team)
    is queued or running and younger than an Apply can run. Correlated to `review`."""
    job, newer = orm.Job, aliased(orm.Job)
    ref = func.concat(REVIEW_APPLY_REF, review.id)
    newest = (
        select(newer.id).where(
            newer.result_ref == ref, newer.project_id == review.project_id,
            newer.team_id == review.team_id, newer.created_by == review.user_id,
        ).order_by(newer.created_at.desc(), newer.id.desc()).limit(1)
        .correlate(review).scalar_subquery()
    )  # fmt: skip
    under_way = select(job.id).where(
        job.id == newest, job.status.in_(_REVIEW_APPLY_UNDER_WAY),
        job.created_at > func.now() - REVIEW_APPLY_HOLD,
    )  # fmt: skip
    return and_(review.state == "ready", under_way.exists())
