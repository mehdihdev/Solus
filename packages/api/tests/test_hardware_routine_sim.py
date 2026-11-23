"""SOLUSDEV-326 P8-T8: `sim_routine` reads a sim Run into a plan_routine request plus what the sim
predicted. Radians become degrees, a sim range never becomes a bound, every refusal writes
nothing, and a run of another project is not found."""

from __future__ import annotations

import math
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fixtures.fake_arm import seed_fake_arm
from solus_api.agent.tools.hardware_routine_sim import ASSUMPTION, SimRoutine, sim_routine
from solus_api.agent.tools.tool import ToolException
from solus_api.graph.live import LiveHub
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.sim_runs import JointSample, record_sim_run
from solus_api.models import GraphEntity, User
from solus_api.storage import LocalArtifactStore
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_solus_layer import _project

from livebench import local

Maker = async_sessionmaker[AsyncSession]
ELBOW = "demo/arm1/elbow"
DEG = 180 / math.pi
NO_MOTOR = "elbow in the sim has no calibrated motor on this robot."
GZ_TRAJECTORY: dict[str, Any] = {
    "model": "arm1",
    "routine": "joint_trajectory",
    "duration_s": 2.0,
    "joints": ["elbow"],
    "waypoints": [
        {"t_s": 1.0, "positions": {"elbow": 0.1}},
        {"t_s": 2.0, "positions": {"elbow": 0.0}},
    ],
}


class Rig:
    def __init__(self, maker: Maker, store: LocalArtifactStore, project: uuid.UUID) -> None:
        self.maker, self.store, self.project = maker, store, project
        self.user = uuid.uuid4()
        self.arm: Any = None

    async def record(
        self,
        provider: str,
        routine: dict[str, Any],
        device_id: str,
        joint: str,
        *,
        target: float | None = 0.1,
    ) -> uuid.UUID:
        async with self.maker() as db:
            row = await db.get(GraphEntity, self.arm.parts[2])
            assert row is not None
            alias = {"provider": provider, "device_id": device_id}
            row.attrs = {**row.attrs, "sim_aliases": [alias]}
            await db.commit()
        samples = [
            JointSample(device_id, joint, i * 0.5, p, 0.0, target)
            for i, p in enumerate([0.0, 0.05, 0.098])
        ]
        outcome = await record_sim_run(
            self.maker,
            LiveHub(),
            self.store,
            project_id=self.project,
            provider=provider,
            family="gz" if provider == "gazebo" else None,
            version="8.15.0",
            model_entity_id=None,
            scene_ref="demo.sdf",
            routine_args=routine,
            samples=samples,
            created_by=self.user,
        )
        assert outcome.run_id is not None, outcome.reason
        return outcome.run_id

    def joints(self, *, unit: str = "deg", span: tuple[float, float] | None = (-100, 100)) -> Any:
        part = str(self.arm.parts[2])
        wire = {
            "part_id": part,
            "label": "elbow_flex",
            "servo_id": 3,
            "unit": unit,
            "span_lo": None if span is None else span[0],
            "span_hi": None if span is None else span[1],
            "start": 0.0,
        }
        return {part: wire}

    async def call(self, run_id: uuid.UUID, **over: Any) -> SimRoutine:
        args: dict[str, Any] = {
            "project_id": self.project,
            "user_id": self.user,
            "robot_id": self.arm.robot,
            "run_id": run_id,
            "joints": self.joints(),
            **over,
        }
        async with self.maker() as db:
            return await sim_routine(db, self.store, **args)

    async def refused(self, run_id: uuid.UUID, words: str, **kw: Any) -> None:
        with pytest.raises(ToolException) as caught:
            await self.call(run_id, **kw)
        assert str(caught.value) == words

    async def edit(
        self,
        run: uuid.UUID,
        edit: Callable[[GraphEntity], None] | None = None,
        routine: dict[str, Any] | None = None,
    ) -> None:
        """Edit the stored record's attrs and, for `routine`, the manifest's `sim.routine`."""
        async with self.maker() as db:
            entity = await run_store.record(db, self.project, run)
            entity.attrs = {**entity.attrs, "summary": dict(entity.attrs["summary"])}
            if edit is not None:
                edit(entity)
                entity.attrs = dict(entity.attrs)
            if routine is not None:
                manifest = await run_store.load(db, self.store, entity, self.user, 3600)
                assert manifest.sim is not None
                manifest.sim = manifest.sim.model_copy(update={"routine": routine})
                info = run_store.summary(entity)
                await run_store.save(db, self.store, entity, info, manifest, self.user, final=True)
            await db.commit()


@pytest.fixture
async def rig(engine: AsyncEngine, tmp_path: Path) -> Rig:
    maker = async_sessionmaker(engine, expire_on_commit=False)
    project = await _project(maker)
    made = Rig(maker, LocalArtifactStore(str(tmp_path / "artifacts")), project)
    async with maker() as db:
        made.arm = await seed_fake_arm(db, project, user_id=None)
        db.add(User(id=made.user, supabase_user_id=f"s-{made.user.hex[:8]}", email="t@example.com"))
        await db.commit()
    return made


async def test_gazebo_trajectory_maps_to_part_id_and_degrees(rig: Rig) -> None:
    run = await rig.record("gazebo", GZ_TRAJECTORY, ELBOW, "elbow")
    got = await rig.call(run)
    part = str(rig.arm.parts[2])
    assert got.request["routine"] == "joint_trajectory"
    assert got.request["duration_s"] == 2.0
    first = got.request["waypoints"][0]
    assert first["t_s"] == 1.0
    assert first["positions"] == [{"joint": part, "position": pytest.approx(0.1 * DEG)}]
    assert got.from_sim == {"run_id": str(run)}


async def test_isaac_trajectory_is_entity_keyed_and_spread_evenly(rig: Rig) -> None:
    joint = str(rig.arm.parts[2])
    routine = {
        "routine": "joint_trajectory",
        "duration_s": 4,
        "joints": [{"joint_entity_id": joint, "lower": -1.0, "upper": 1.0}],
        "waypoints": [
            {"positions": [{"joint_entity_id": joint, "position_rad": 0.1}]},
            {"positions": [{"joint_entity_id": joint, "position_rad": 0.0}]},
        ],
    }
    run = await rig.record("isaac", routine, joint, joint)
    got = await rig.call(run)
    assert [w["t_s"] for w in got.request["waypoints"]] == [2.0, 4.0]
    assert got.request["waypoints"][1]["positions"][0]["joint"] == joint


async def test_gazebo_sweep_converts_bounds_and_speed(rig: Rig) -> None:
    routine = {
        "model": "arm1",
        "routine": "sweep",
        "duration_s": 3.0,
        "sweep": {"joint": "elbow", "lower": -0.05, "upper": 0.05, "speed_rad_s": 0.02},
    }
    got = await rig.call(await rig.record("gazebo", routine, ELBOW, "elbow"))
    sweep = got.request["sweep"]
    assert got.request["routine"] == "sweep" and got.request["duration_s"] == 3.0
    assert sweep["joint"] == str(rig.arm.parts[2])
    assert (sweep["lower"], sweep["upper"], sweep["speed"]) == (
        pytest.approx(-0.05 * DEG),
        pytest.approx(0.05 * DEG),
        pytest.approx(0.02 * DEG),
    )


async def test_isaac_sweep_maps_through_articulation_and_joint(rig: Rig) -> None:
    routine = {
        "routine": "sweep",
        "duration_s": 3,
        "sweep": {
            "articulation": "/World/Arm",
            "joint": "elbow",
            "lower": -0.05,
            "upper": 0.05,
            "speed_rad_s": 0.02,
        },
    }
    got = await rig.call(await rig.record("isaac", routine, "/World/Arm/elbow", "elbow"))
    assert got.request["sweep"]["joint"] == str(rig.arm.parts[2])


async def test_predicted_rows_come_from_the_rung_four_fact(rig: Rig) -> None:
    got = await rig.call(await rig.record("gazebo", GZ_TRAJECTORY, ELBOW, "elbow", target=0.1))
    text = " | ".join(f"{label}: {value}" for label, value in got.rows)
    assert "gazebo gz 8.15.0" in text
    assert "elbow_flex" in text and "target 0.1 rad" in text and "final 0.098 rad" in text
    assert "error 0.002 rad" in text
    assert ("Assumption", ASSUMPTION) in got.rows
    assert ASSUMPTION == "Assumes the sim zero is this joint's calibrated middle."
    assert (got.provider, got.family, got.version) == ("gazebo", "gz", "8.15.0")


async def test_no_rung_four_fact_still_reads_the_routine(rig: Rig) -> None:
    got = await rig.call(await rig.record("gazebo", GZ_TRAJECTORY, ELBOW, "elbow", target=None))
    assert any("No sim result" in value for _, value in got.rows)


async def test_unknown_run_is_not_found(rig: Rig) -> None:
    await rig.refused(uuid.uuid4(), "No such sim run.")


async def test_another_projects_run_is_not_found(rig: Rig) -> None:
    run = await rig.record("gazebo", GZ_TRAJECTORY, ELBOW, "elbow")
    rig.project = await _project(rig.maker)
    await rig.refused(run, "No such sim run.")


async def test_non_sim_run_is_refused(rig: Rig) -> None:
    run = await rig.record("gazebo", GZ_TRAJECTORY, ELBOW, "elbow")
    await rig.edit(run, lambda e: e.attrs["summary"].update(origin="live"))
    await rig.refused(run, "That run is not a sim run.")


async def test_run_of_another_robot_is_refused(rig: Rig) -> None:
    run = await rig.record("gazebo", GZ_TRAJECTORY, ELBOW, "elbow")
    await rig.refused(run, "That sim run was recorded on another robot.", robot_id=uuid.uuid4())


async def test_pruned_run_is_refused(rig: Rig) -> None:
    run = await rig.record("gazebo", GZ_TRAJECTORY, ELBOW, "elbow")
    await rig.edit(run, lambda e: e.attrs.update(payload_deleted_at="2026-11-01T00:00:00Z"))
    await rig.refused(run, "That sim run was pruned; run it in sim again.")


@pytest.mark.parametrize(
    "routine",
    [
        {"nonsense": True},
        {**GZ_TRAJECTORY, "extra": 1},
        {**GZ_TRAJECTORY, "waypoints": [{"t_s": "soon", "positions": {"elbow": 0.1}}]},
        {"routine": "sweep", "duration_s": 3, "sweep": {"lower": 0}},
    ],
)
async def test_unreadable_routine_is_refused(rig: Rig, routine: dict[str, Any]) -> None:
    run = await rig.record("gazebo", GZ_TRAJECTORY, ELBOW, "elbow")
    await rig.edit(run, routine=routine)
    await rig.refused(run, "That sim run's routine cannot be read: nothing moved.")


async def test_joint_without_a_part_in_the_manifest_is_refused(rig: Rig) -> None:
    run = await rig.record("gazebo", GZ_TRAJECTORY, ELBOW, "elbow")
    await rig.edit(run, routine={**GZ_TRAJECTORY, "model": "other"})
    await rig.refused(run, NO_MOTOR)


async def test_part_not_a_motor_of_this_robot_is_refused(rig: Rig) -> None:
    run = await rig.record("gazebo", GZ_TRAJECTORY, ELBOW, "elbow")
    await rig.refused(run, NO_MOTOR, joints={})


async def test_uncalibrated_motor_is_refused(rig: Rig) -> None:
    run = await rig.record("gazebo", GZ_TRAJECTORY, ELBOW, "elbow")
    await rig.refused(run, NO_MOTOR, joints=rig.joints(span=None))


async def test_percent_joint_is_refused(rig: Rig) -> None:
    run = await rig.record("gazebo", GZ_TRAJECTORY, ELBOW, "elbow")
    words = "elbow is a percent joint: a sim routine in radians cannot be mapped to it."
    await rig.refused(run, words, joints=rig.joints(unit="%"))


async def test_untrusted_names_are_clipped_to_one_line(rig: Rig) -> None:
    run = await rig.record("gazebo", GZ_TRAJECTORY, ELBOW, "elbow")
    wires = rig.joints()
    next(iter(wires.values()))["label"] = "bad\nline‮" + "x" * 80
    got = await rig.call(run, joints=wires)
    assert all("\n" not in f"{a}{b}" and "‮" not in f"{a}{b}" for a, b in got.rows)
    assert all(len(a) <= 80 for a, _ in got.rows)


async def test_a_sim_range_never_widens_the_bounds(rig: Rig) -> None:
    joint = str(rig.arm.parts[2])
    routine = {
        "routine": "joint_trajectory",
        "duration_s": 2,
        "joints": [{"joint_entity_id": joint, "lower": -3.0, "upper": 3.0}],  # +-172 deg in sim
        "waypoints": [{"positions": [{"joint_entity_id": joint, "position_rad": 0.06}]}],
    }
    run = await rig.record("isaac", routine, joint, joint)
    wires = rig.joints(span=(-10, 10))
    got = await rig.call(run, joints=wires)
    assert "lower" not in got.request and "upper" not in got.request
    planned = local.plan_routine(got.request, list(wires.values()), got.from_sim)
    assert "refusal" not in planned
    (used,) = planned["plan"]["joints"]
    assert used["upper"] == pytest.approx(0.06 * DEG) and used["upper"] <= 9.0
    assert planned["plan"]["from_sim_run"] == str(run)


async def test_above_a_cap_the_planner_refuses_never_scales(rig: Rig) -> None:
    routine = {**GZ_TRAJECTORY, "waypoints": [{"t_s": 1.0, "positions": {"elbow": 1.0}}]}
    run = await rig.record("gazebo", routine, ELBOW, "elbow")
    got = await rig.call(run)
    planned = local.plan_routine(got.request, list(rig.joints().values()), got.from_sim)
    assert planned == {
        "refusal": "elbow_flex would move more than 20% of its range: a routine may not."
    }
