"""SOLUSDEV-330 P7 review: a judging never reads a look's row back into a run.

A look's concern is a finding row of the look rule (`LOOK_RULE_ID`) whose evidence names the run
(`recorded`, `session_id` and `run_id` the run), so the judge's read by the run answers it. Such a
row enters a run's manifest only through `file_look_finding`, for the run's recorder: a teammate's
look never reaches the recorder's manifest through a (re-)judge, and a recorder's look the
manifest already holds stays there, unchanged, across it."""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.checkers.interface import Severity
from solus_api.graph.findings import FindingSpec, raise_finding
from solus_api.graph.recorded_findings import RECORDED_KEY
from solus_api.livebench.looks.look_recorded import file_look_finding
from solus_api.livebench.looks.look_types import LOOK_HEADLINE, LOOK_RULE_ID
from solus_api.livebench.runs import store as run_store
from solus_api.models import Domain
from sqlalchemy.ext.asyncio import AsyncEngine
from test_in_graph import _Team, _team
from test_recording_judge import (
    _trj_by_id,
    _trj_entity,
    _trj_judge,
    _trj_manifest,
    _trj_rows,
    _trj_world,
    _TrjWorld,
)


@pytest.fixture
async def team(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _Team:
    return await _team(client, alice_headers, bob_headers)


@pytest.fixture
async def world(app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path) -> _TrjWorld:
    return await _trj_world(app, engine, team, tmp_path)


async def _trjl_look(world: _TrjWorld, asker: uuid.UUID) -> uuid.UUID:
    """A look's concern on the camera at 5 s into the run, as `asker` (look_evidence's shape)."""
    started = run_store.summary(await _trj_entity(world)).started_at
    moment, run = started + timedelta(seconds=5), str(world.run_id)
    evidence: dict[str, Any] = {
        "look_id": str(uuid.uuid4()), "robot_id": str(world.camera), "session_id": run,
        "window_start": (moment - timedelta(seconds=1)).isoformat(),
        "window_end": (moment + timedelta(seconds=1)).isoformat(),
        "camera_id": str(world.camera), "trigger": "asked", "still_ids": [], "note_id": None,
        "run_id": run, RECORDED_KEY: True,
    }  # fmt: skip
    spec = FindingSpec(
        rule_id=LOOK_RULE_ID, severity=Severity.WARNING, source="sol", headline=LOOK_HEADLINE,
        subjects=[world.camera], evidence=evidence, domain=Domain.PROJECT,
        bucket=f"{run}:{world.camera}:{asker}",
    )  # fmt: skip
    async with world.maker() as session:
        row = await raise_finding(session, world.pid, spec)
        await session.commit()
        return row.id


async def test_a_teammate_s_look_never_reaches_the_run_through_a_judging(
    world: _TrjWorld,
) -> None:
    bob = uuid.UUID(world.team.bob["id"])
    look = await _trjl_look(world, bob)
    assert look in {row.id for row in await _trj_rows(world)}  # the read by the run answers it
    outcome = await _trj_judge(world)
    held = _trj_by_id(await _trj_manifest(world))
    assert look not in held
    judged = [row for row in await _trj_rows(world) if row.attrs["rule_id"] != LOOK_RULE_ID]
    assert judged and outcome.findings == len(judged)
    assert set(held) == {row.id for row in judged}


async def test_a_recorder_s_look_filed_before_stays_in_the_manifest_across_a_re_judge(
    world: _TrjWorld,
) -> None:
    await _trj_judge(world)
    look = await _trjl_look(world, world.team.alice_id)
    async with world.maker() as session:
        filed = await file_look_finding(
            session, world.app.state.artifact_store, project_id=world.pid,
            run_id=world.run_id, finding_id=look, asker=world.team.alice_id, ttl=3600,
        )  # fmt: skip
    assert filed
    before = _trj_by_id(await _trj_manifest(world))[look]
    outcome = await _trj_judge(world)
    assert _trj_by_id(await _trj_manifest(world))[look] == before
    judged = [row for row in await _trj_rows(world) if row.attrs["rule_id"] != LOOK_RULE_ID]
    assert outcome.findings == len(judged)
