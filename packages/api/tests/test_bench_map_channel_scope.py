"""SOLUSDEV-330 P6-17: who `bench.map_channel` answers, and where it registers (P6 spec 1.16,
decision 17). The tool runs as the member who asks: a teammate never reads the importer's raw
channels, a part hidden from the member is `Part not found.` and its name appears nowhere, and
another team's run is `This recording is not available.`, the same as an unknown one."""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from conftest import create_project, create_team
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.agent.tools.bench_baseline_card import register_bench_baseline_card
from solus_api.agent.tools.bench_map_channel import register_bench_map_channel
from solus_api.agent.tools.bench_registration import register_bench_tools
from solus_api.agent.tools.bench_tool_types import MAP_CHANNEL, SET_BASELINE
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.livebench.bench_subjects import bench_deps_of
from solus_api.livebench.recordings import converter as cv
from solus_api.livebench.recordings.import_filing import file_recording
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_bench_map_channel import (
    _TBMC_ARM,
    _tbmc_cards,
    _tbmc_part,
    _tbmc_unparked,
    _tbmc_untouched,
    _TbmcHub,
    _TbmcJudging,
    _TbmcWorld,
)
from test_bench_map_channel import runner as runner  # the card's own fixtures
from test_bench_map_channel import team as team
from test_bench_map_channel import world as world
from test_recording_judge import _TRJ_FIXTURE, _trj_bag, _trj_part
from test_run_subject import _hide

_TBMCS_SECRET = "secret gripper"


async def test_a_teammate_cannot_map_the_importers_raw_channel(world: _TbmcWorld) -> None:
    before = await _tbmcs_held(world)

    error = _tbmc_unparked(await world.park(world.bob, world.args()))

    assert error.message == "That channel is not a raw channel of this recording."
    assert _TBMC_ARM not in error.message
    assert await _tbmc_cards(world) == 0
    await _tbmc_untouched(world, before)


async def _tbmcs_held(world: _TbmcWorld) -> Any:
    return await _tbmc_part(world, world.arm)


async def test_a_part_hidden_from_the_member_is_part_not_found_and_never_named(
    world: _TbmcWorld,
) -> None:
    async with world.maker() as db:
        secret = await _trj_part(db, world.team, _TBMCS_SECRET, None)
        await db.commit()
        await _hide(db, world.bob, secret.id)
    before = await _tbmcs_held(world)

    parked = await world.park(world.alice, world.args(secret.id))
    error = _tbmc_unparked(parked)

    assert error.message == "Part not found."
    assert _TBMCS_SECRET not in json.dumps(parked.result.model_dump(mode="json"))
    assert _TBMCS_SECRET not in json.dumps(parked.preview)
    assert await _tbmc_cards(world) == 0
    await _tbmc_untouched(world, before)


async def _tbmcs_foreign_run(
    client: AsyncClient, app: FastAPI, engine: AsyncEngine, bob: dict[str, str], tmp_path: Path,
    bob_id: uuid.UUID,
) -> uuid.UUID:  # fmt: skip
    """The fixture converted and filed in a project of Bob's own team."""
    team = await create_team(client, bob)
    project = uuid.UUID(str((await create_project(client, bob, team["id"]))["id"]))
    spool = tmp_path / "foreign"
    spool.mkdir(mode=0o700)
    run_id = uuid.uuid4()
    converted = await cv.run_converter(
        _trj_bag(tmp_path, None), run_id=run_id, format="ros2_db3",
        work=spool / "job.work", out=spool / "job.out",
    )  # fmt: skip
    assert isinstance(converted, cv.Converted), converted
    maker = async_sessionmaker(engine, expire_on_commit=False)
    await file_recording(
        maker, app.state.artifact_store, project_id=project, user_id=bob_id, run_id=run_id,
        name="bench_sqlite.db3", robot_id=None, source_bytes=_TRJ_FIXTURE.stat().st_size,
        converted=converted,
    )  # fmt: skip
    return run_id


async def test_another_teams_run_is_not_available_as_an_unknown_one_is(
    world: _TbmcWorld, client: AsyncClient, app: FastAPI, engine: AsyncEngine,
    bob_headers: dict[str, str], tmp_path: Path,
) -> None:  # fmt: skip
    foreign = await _tbmcs_foreign_run(client, app, engine, bob_headers, tmp_path, world.bob)
    before = await _tbmcs_held(world)
    answers = []
    for run_id in (foreign, uuid.uuid4()):
        args = {**world.args(), "run_id": str(run_id)}
        answers.append(_tbmc_unparked(await world.park(world.alice, args)).model_dump())

    assert answers[0] == answers[1]
    assert answers[0]["message"] == "This recording is not available."
    assert await _tbmc_cards(world) == 0
    await _tbmc_untouched(world, before)


# ---------------------------------------------------------------------------- registration


def _tbmcs_names(app: FastAPI, **over: Any) -> set[str]:
    deps = replace(bench_deps_of(app.state), **over)
    registry = ToolRegistry()
    some = uuid.uuid4()
    register_bench_tools(registry, MagicMock(), some, user_id=some, deps=deps, hardware_local=None)
    return {row.name for row in registry.list() if row.name in (SET_BASELINE, MAP_CHANNEL)}


def test_the_card_registers_beside_the_baseline_card_only_with_the_job_runner(
    app: FastAPI,
) -> None:
    hub: Any = _TbmcHub()
    runner: Any = _TbmcJudging()

    assert _tbmcs_names(app, hub=hub, recordings=runner) == {SET_BASELINE, MAP_CHANNEL}
    assert _tbmcs_names(app, hub=hub, recordings=None) == {SET_BASELINE}
    assert _tbmcs_names(app, hub=None, recordings=runner) == set()
    assert _tbmcs_names(app, hub=hub, recordings=runner, artifacts=None) == set()
    alone = ToolRegistry()
    deps = replace(bench_deps_of(app.state), hub=hub, recordings=None)
    register_bench_map_channel(alone, MagicMock(), uuid.uuid4(), user_id=uuid.uuid4(), deps=deps)
    register_bench_baseline_card(alone, MagicMock(), uuid.uuid4(), user_id=uuid.uuid4(), deps=deps)
    assert [row.name for row in alone.list()] == [SET_BASELINE]
