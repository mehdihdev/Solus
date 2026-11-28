"""SOLUSDEV-330 P1-12: comparing two recorded runs, behind one service
(docs/api/bench-runs.md, "Recording" and "Comparing against a simulation").

`POST /bench/runs/compare` and SOL's `bench.compare_runs` both call `compare_run_pair`, so a
comparison is answered and refused the same way whoever asked. Every read is the caller's:
`current_scope` is whatever the route or the tool bound, and nothing bound hides nothing, so a
tool binds its member's scope first.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.read_scope import current_scope
from solus_api.livebench.runs import analysis, store
from solus_api.livebench.runs.capture import RunCaptureManager
from solus_api.livebench.runs.models import RunManifest
from solus_api.livebench.runs.run_visibility import compared_unhidden, load_visible_runs
from solus_api.livebench.scene.part_bindings import bound_scenes, scene_joint_for_part
from solus_api.models import GraphEntity
from solus_api.storage import ArtifactStore

logger = logging.getLogger(__name__)

#: What a comparison's twin is built from (R117): the simulation's id and attrs, and the scenes
#: binding the candidate's parts to joints.
type TwinSource = tuple[UUID, dict[str, Any], list[tuple[UUID, dict[str, Any]]]]


async def _twin_source(
    db: AsyncSession, project_id: UUID, sim_result_id: UUID, real: RunManifest
) -> TwinSource:
    """The project's live `sim_result` a comparison's twin is built from, under the person's read
    scope (this read is the kind check: another project's id, or an entity of another kind, is
    not found), and the scenes that bind the real run's parts to its joints."""
    attrs = await db.scalar(
        select(GraphEntity.attrs).where(
            GraphEntity.id == sim_result_id,
            GraphEntity.project_id == project_id,
            GraphEntity.kind == kinds.SIM_RESULT,
            GraphEntity.deleted_at.is_(None),
            current_scope(project_id).entity_predicate(),
        )
    )
    if attrs is None:
        raise APIError(404, "not_found", "Simulation result not found")
    scenes = await bound_scenes(db, project_id, [part.entity_id for part in real.parts])
    return sim_result_id, attrs, scenes


def _compared_runs(
    baseline: RunManifest, candidate: RunManifest, twin: TwinSource | None
) -> dict[str, Any]:
    """`compare`, with the twin's run built from the simulation, on the candidate's parts, in the
    baseline's place when the comparison names one (R117)."""
    if twin is not None:
        sim_result_id, attrs, scenes = twin
        joint_of = partial(scene_joint_for_part, scenes)
        baseline = analysis.twin_run(attrs, candidate, joint_of, sim_result_id=sim_result_id)
    return analysis.compare(baseline, candidate)


async def _stopped_run(
    db: AsyncSession, captures: RunCaptureManager, project_id: UUID, run_id: UUID
) -> GraphEntity:
    """One side of a comparison: the run's record, read as the caller. `404` for a run out of
    the caller's reach; `409 run_active` while it is still capturing, here or in another process
    (a running record that is not lost, `RunCaptureManager.lost`)."""
    entity = await store.record(db, project_id, run_id)
    status = store.summary(entity).status
    if status == "running" and not captures.lost(entity.id, status, entity.updated_at):
        raise APIError(409, "run_active", "Stop both runs before comparing")
    return entity


async def compare_run_pair(
    db: AsyncSession,
    artifacts: ArtifactStore,
    captures: RunCaptureManager,
    project_id: UUID,
    user_id: UUID,
    ttl_seconds: int,
    baseline_id: UUID,
    candidate_id: UUID,
    sim_result_id: UUID | None,
) -> dict[str, Any]:
    """The deterministic comparison of two runs of this project, read as the caller. With
    `sim_result_id` the twin's run built from that simulation stands in for the baseline, which
    is still resolved (R117). Both manifests are read without the hardware hidden from the
    caller (`run_visibility.load_visible_runs`), so every list, `source_snapshots_changed` and
    the simulation verdicts are computed from what the caller may see. `404` for a run or
    simulation out of reach, `409 run_active` for a run still capturing, `422 robot_mismatch`
    for runs that share neither root nor part."""
    entities = [
        await _stopped_run(db, captures, project_id, baseline_id),
        await _stopped_run(db, captures, project_id, candidate_id),
    ]
    runs = await load_visible_runs(db, artifacts, entities, user_id, ttl_seconds)
    baseline, candidate = runs.manifests
    twin = (
        None
        if sim_result_id is None
        else await _twin_source(db, project_id, sim_result_id, candidate)
    )
    try:
        compared = await asyncio.to_thread(_compared_runs, baseline, candidate, twin)
        return compared_unhidden(compared, runs.withheld)
    except ValueError:
        logger.info(
            "runs not comparable project=%s baseline=%s candidate=%s",
            project_id,
            baseline_id,
            candidate_id,
        )
        raise APIError(422, "robot_mismatch", "Compare runs of the same robot") from None
