"""A test whose run could not be filed is refused at START (SOLUSDEV-330 P9 review, finding 6).

The routine's run hook files a sim Run only for a robot: the simulation model it ran on is bound
to one, or a part the routine moved belongs to one (`livebench/sim_runs.record_sim_run`). The
runner does not know which model the routine tool will name, so it refuses only when NO live
simulation model of the project is bound to a live robot AND no part the test drives belongs to
one: then no Run can ever be filed and the judge could only wait for the mark to expire. Nothing
is opened, recorded, armed or marked. A watched part on a robot does not count (the routine does
not move it, so the hook never resolves it)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.hardware.store import ROBOT_KIND
from solus_api.livebench.sim_tests import sim_test_runner
from solus_api.livebench.sim_tests.sim_test_runner import NO_ROBOT_TO_FILE, NOT_YET
from solus_api.models import Domain, GraphEntity
from solus_api.simulation.sessions_ledger import SessionsLedger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_sim_test_runner import (
    MODEL,
    PROVIDER,
    WORLD,
    Maker,
    TstrBench,
    TstrWorld,
    _tstr_alias,
    _tstr_part,
    tstr_nothing_opened,
    tstr_owned_world,
    tstr_refused,
    tstr_save,
    tstr_seed,
    tstr_spec,
    tstr_start,
    tstr_stored,
)


@pytest.fixture
def maker(engine: AsyncEngine) -> Maker:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def world(maker: Maker) -> TstrWorld:
    return await tstr_seed(maker)


@pytest.fixture
def ledger(maker: Maker) -> SessionsLedger:
    return SessionsLedger(maker)


@pytest.fixture
async def bench(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[TstrBench]:
    made = TstrBench()
    monkeypatch.setattr(sim_test_runner, "start_recording", made.recorder.start)
    monkeypatch.setattr(sim_test_runner, "stop_recording", made.recorder.stop)
    try:
        yield made
    finally:
        await made.manager.aclose_all()


async def tstrn_loner(maker: Maker, world: TstrWorld) -> uuid.UUID:
    """A part with a joint of the model in the world, on no robot."""
    async with maker() as db:
        alias = _tstr_alias(PROVIDER, f"{WORLD}/{MODEL}/loner")
        part = _tstr_part(world.project, "Loner servo", [alias])
        db.add(part)
        await db.commit()
        return part.id


async def tstrn_bound_model(maker: Maker, world: TstrWorld) -> None:
    """A simulation model of the project bound to the rig's live robot."""
    async with maker() as db:
        robot = await db.scalar(
            select(GraphEntity.id).where(
                GraphEntity.project_id == world.project, GraphEntity.kind == ROBOT_KIND
            )
        )
        model = GraphEntity(
            project_id=world.project,
            kind="simulation_model",
            domain=Domain.PROJECT,
            origin="manual",
            name="Rover model",
            attrs={"robot_id": str(robot)},
        )
        db.add(model)
        await db.commit()


async def test_a_test_driving_only_a_part_on_no_robot_is_refused_before_anything_opens(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    loner = await tstrn_loner(maker, world)
    entry_id = await tstr_save(maker, world, tstr_spec([loner], [world.arm]))  # arm: watched

    refused = await tstr_refused(tstr_start(maker, bench, ledger, world, entry_id))

    assert refused.message == (
        "A test's run can be filed only for a robot: neither this simulation model nor a part "
        "the test drives belongs to one. Nothing was started."
    )
    assert refused.message == NO_ROBOT_TO_FILE and refused.code == ToolErrorCode.UNAVAILABLE
    tstr_nothing_opened(bench, world)
    assert (await tstr_stored(maker, world, entry_id)).running is None


async def test_a_driven_part_on_a_robot_starts(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    loner = await tstrn_loner(maker, world)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm, loner]))

    answer = await tstr_start(maker, bench, ledger, world, entry_id)

    assert answer["routed"] is True and answer["next_args"]["joints"] == ["shoulder", "loner"]


async def test_a_simulation_model_bound_to_a_robot_lets_a_lone_part_start(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    loner = await tstrn_loner(maker, world)
    await tstrn_bound_model(maker, world)
    entry_id = await tstr_save(maker, world, tstr_spec([loner]))

    answer = await tstr_start(maker, bench, ledger, world, entry_id)

    assert answer["routed"] is True and answer["next_args"]["joints"] == ["loner"]


def test_not_yet_says_an_unfiled_run_ends_not_judged_when_time_is_up() -> None:
    assert NOT_YET == (
        "The routine has not filed its run yet; call bench.run_test with step judge again when it "
        "returns. If the routine has ended without filing a run, the test ends not judged when "
        "its time is up."
    )
