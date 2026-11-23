"""SOLUSDEV-326 P8-T8: read a sim Run into a hardware routine request (ADR-014, 2026-11-15).

`sim_routine` turns a recorded sim Run (origin "sim", this project, this robot, not pruned) into
the already-mapped request `local.plan_routine` takes, plus the rows of what the sim predicted.
Both recorded shapes are read with strict models and trusted no further: the Gazebo name-keyed
shape (`model`, joint names, `t_s`) and the Isaac entity-keyed one (joint entity ids, no `t_s`, so
its waypoints spread evenly over `duration_s`). Radians become degrees; a percent joint is refused.

The sim's own joint ranges are dropped: bounds come from the robot's calibration and config, in the
planner. Above a cap the planner refuses; nothing here scales. The sim result is evidence for the
user, never proof of physical safety.
"""

from __future__ import annotations

import logging
import math
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import single_line
from solus_api.agent.tools.gazebo_models import GzSweep, GzWaypoint, Name
from solus_api.agent.tools.isaac_models import Number, RoutineSpec, Strict
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.read_scope import current_scope
from solus_api.livebench.runs import store
from solus_api.livebench.runs.models import PartEvidence, RunManifest, SimRunInfo
from solus_api.models import GraphEntity
from solus_api.storage import ArtifactStore

logger = logging.getLogger("solus.agent.hardware_routine_sim")

ASSUMPTION: Final = "Assumes the sim zero is this joint's calibrated middle."
UNREADABLE: Final = "That sim run's routine cannot be read: nothing moved."
NO_FACT: Final = "No sim result is recorded for that run."
RUNG: Final = 4
MAX_RESULTS: Final = 50
LABEL_CAP: Final = 24
DEGREES: Final = "deg"
_Wire = Mapping[str, Mapping[str, Any]]


@dataclass(frozen=True)
class SimRoutine:
    """`request` and `from_sim` go to `local.plan_routine(request, joints, from_sim)`; `rows` are
    (label, text) pairs for the card; the rest are the sim facts the card body names."""

    request: dict[str, Any]
    from_sim: dict[str, str]
    rows: tuple[tuple[str, str], ...]
    provider: str
    family: str | None
    version: str | None
    run_date: str


class _GazeboRoutine(Strict):
    model: Name
    routine: str
    duration_s: Number
    joints: list[Name] | None = None
    waypoints: list[GzWaypoint] | None = None
    sweep: GzSweep | None = None


@dataclass(frozen=True)
class _SimRead:
    """A routine normalised: joints by the sim's own key, positions in radians. `match` says
    whether a manifest part is the sim joint `key`."""

    duration_s: float
    waypoints: list[tuple[float, dict[str, float]]]
    sweep: tuple[str, float, float, float] | None  # key, lower, upper, speed_rad_s
    match: Callable[[PartEvidence, str], bool]


def _words_refusal(words: str, code: ToolErrorCode = ToolErrorCode.INVALID_ARGS) -> ToolException:
    return ToolException(words, code=code, retryable=False)


def _gazebo_read(raw: dict[str, Any]) -> _SimRead:
    gz = _GazeboRoutine.model_validate(raw)

    def match(part: PartEvidence, key: str) -> bool:
        return part.device_id.endswith(f"/{gz.model}/{key}")  # `<world>/<model>/<joint>`

    if gz.routine == "sweep" and gz.sweep is not None and not gz.waypoints:
        sw = gz.sweep
        return _SimRead(gz.duration_s, [], (sw.joint, sw.lower, sw.upper, sw.speed_rad_s), match)
    if gz.routine == "joint_trajectory" and gz.waypoints and gz.sweep is None:
        steps = [(w.t_s, dict(w.positions)) for w in gz.waypoints]
        return _SimRead(gz.duration_s, steps, None, match)
    raise ValueError("not a routine")


def _isaac_read(raw: dict[str, Any]) -> _SimRead:
    spec = RoutineSpec.model_validate(raw)
    if spec.sweep is not None:
        sw = spec.sweep

        def on_articulation(part: PartEvidence, key: str) -> bool:
            return part.device_id == f"{sw.articulation}/{key}"

        key = (sw.joint, sw.lower, sw.upper, sw.speed_rad_s)
        return _SimRead(spec.duration_s, [], key, on_articulation)
    count = len(spec.waypoints)
    steps = [
        (
            spec.duration_s * (index + 1) / count,
            {p.joint_entity_id: p.position_rad for p in wp.positions},
        )
        for index, wp in enumerate(spec.waypoints)
    ]

    def by_entity(part: PartEvidence, key: str) -> bool:
        return key in (part.device_id, str(part.entity_id))

    return _SimRead(spec.duration_s, steps, None, by_entity)


def _read_sim_routine(sim: SimRunInfo | None) -> _SimRead:
    if sim is None:
        raise ValueError("no sim info")
    try:
        return _gazebo_read(sim.routine) if "model" in sim.routine else _isaac_read(sim.routine)
    except ValidationError as exc:
        raise ValueError("unreadable") from exc


def _to_degrees(rad: float) -> float:
    return rad * 180 / math.pi


def _map_sim_joint(
    manifest: RunManifest, read: _SimRead, key: str, joints: _Wire
) -> tuple[str, str]:
    """(part id, display label) of a sim joint, or the refusal."""
    name = single_line(key, LABEL_CAP)
    hits = [p for p in manifest.parts if read.match(p, key)]
    wire = joints.get(str(hits[0].entity_id)) if len(hits) == 1 else None
    if wire is None or wire.get("span_lo") is None or wire.get("span_hi") is None:
        raise _words_refusal(f"{name} in the sim has no calibrated motor on this robot.")
    if wire.get("unit") != DEGREES:
        raise _words_refusal(
            f"{name} is a percent joint: a sim routine in radians cannot be mapped to it."
        )
    return str(hits[0].entity_id), single_line(wire.get("label", name), LABEL_CAP)


def _plan_request(read: _SimRead, ids: Mapping[str, str]) -> dict[str, Any]:
    if read.sweep is not None:
        key, lower, upper, speed = read.sweep
        sweep = {
            "joint": ids[key],
            "lower": _to_degrees(lower),
            "upper": _to_degrees(upper),
            "speed": _to_degrees(speed),
        }
        return {"routine": "sweep", "sweep": sweep, "duration_s": read.duration_s}
    waypoints = [
        {
            "t_s": t,
            "positions": [{"joint": ids[k], "position": _to_degrees(v)} for k, v in pose.items()],
        }
        for t, pose in read.waypoints
    ]
    return {"routine": "joint_trajectory", "duration_s": read.duration_s, "waypoints": waypoints}


async def _rung4_joints(
    session: AsyncSession,
    project_id: uuid.UUID,
    robot_id: uuid.UUID,
    run: GraphEntity,
    sim: SimRunInfo,
) -> dict[str, Any] | None:
    """Per-joint {target, final, error} of the robot's rung-4 result for this run: the first one
    recorded after the Run was filed whose recorded routine is the Run's own."""
    rows = await session.scalars(
        select(GraphEntity)
        .where(
            GraphEntity.project_id == project_id,
            GraphEntity.kind == kinds.SIM_RESULT,
            GraphEntity.deleted_at.is_(None),
            GraphEntity.attrs["subject_id"].astext == str(robot_id),
            GraphEntity.attrs["rung"].astext == str(RUNG),
            GraphEntity.created_at >= run.created_at,
            current_scope(project_id).entity_predicate(),
        )
        .order_by(GraphEntity.created_at)
        .limit(MAX_RESULTS)
    )
    for row in rows:
        inputs = (row.attrs.get("provenance") or {}).get("inputs") or {}
        if (inputs.get("routine") or {}).get("value") == sim.routine:
            found = (inputs.get("joints") or {}).get("value")
            return found if isinstance(found, dict) else None
    return None


def _rad_value(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value)


def _prediction_rows(
    fact: dict[str, Any] | None, labels: Mapping[str, str], sim: SimRunInfo, date: str
) -> tuple[tuple[str, str], ...]:
    solver = " ".join(w for w in (sim.provider, sim.family, sim.version) if w)
    rows = [("Sim run", single_line(f"{solver}, {date}", 80))]
    if fact is None:
        rows.append(("Sim prediction", NO_FACT))
    for key, label in labels.items():
        got = (fact or {}).get(key)
        if not isinstance(got, dict):
            continue
        target, final, error = (_rad_value(got.get(n)) for n in ("target", "final", "error"))
        if target is not None and final is not None and error is not None:
            text = f"target {target:g} rad, final {final:g} rad, error {error:g} rad"
            rows.append((f"Sim {label}", text))
    rows.append(("Assumption", ASSUMPTION))
    return tuple(rows)


async def sim_routine(
    session: AsyncSession,
    artifacts: ArtifactStore,
    *,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    robot_id: uuid.UUID,
    run_id: uuid.UUID,
    joints: _Wire,
    ttl_seconds: int = 3600,
) -> SimRoutine:
    """`joints` is the planner's joint wire keyed by part entity id (the calibrated motors of this
    robot). Raises `ToolException` with the route plan's words; reads, never writes."""
    try:
        entity = await store.record(session, project_id, run_id)
    except APIError as exc:
        raise _words_refusal("No such sim run.", ToolErrorCode.NOT_FOUND) from exc
    info = store.summary(entity)
    if info.origin != "sim":
        raise _words_refusal("That run is not a sim run.")
    if info.robot_id != robot_id:
        raise _words_refusal("That sim run was recorded on another robot.")
    pruned = _words_refusal("That sim run was pruned; run it in sim again.")
    if entity.attrs.get("payload_deleted_at"):
        raise pruned
    try:
        manifest = await store.load(session, artifacts, entity, user_id, ttl_seconds)
    except APIError as exc:
        raise pruned from exc
    except ValueError as exc:
        raise _words_refusal(UNREADABLE) from exc
    sim = manifest.sim
    try:
        read = _read_sim_routine(sim)
    except ValueError as exc:
        logger.info("sim routine unreadable project=%s run=%s", project_id, run_id)
        raise _words_refusal(UNREADABLE) from exc
    assert sim is not None
    keys = [read.sweep[0]] if read.sweep else list(read.waypoints[0][1])
    mapped = {key: _map_sim_joint(manifest, read, key, joints) for key in keys}
    ids = {key: part for key, (part, _) in mapped.items()}
    if len(set(ids.values())) != len(ids):  # two sim joints on one motor
        raise _words_refusal(UNREADABLE)
    fact = await _rung4_joints(session, project_id, robot_id, entity, sim)
    date = info.started_at.date().isoformat()
    labels = {key: label for key, (_, label) in mapped.items()}
    return SimRoutine(
        request=_plan_request(read, ids),
        from_sim={"run_id": str(run_id)},
        rows=_prediction_rows(fact, labels, sim, date),
        provider=sim.provider,
        family=sim.family,
        version=sim.version,
        run_date=date,
    )
