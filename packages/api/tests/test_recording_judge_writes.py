"""SOLUSDEV-330 P6-14: what the offline judging writes (P6 spec 1.14 "It writes nothing else").

A `before_flush` listener sees every `GraphEntity` added, changed or deleted while a recording is
judged: finding rows and the run's own record, nothing else. Every part is judged as its own root,
so the arm's robot gets no `missing_signals` though the arm's checks have unmet needs; parts and
the robot's surveyed topic keep their attrs and version."""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph import kinds
from solus_api.hardware.ssh_host_survey import MANAGED_BY
from solus_api.models import Domain, GraphEntity
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import Session
from test_in_graph import _Team, _team
from test_recording_judge import _trj_judge, _trj_source, _trj_world, _TrjWorld

type _TrjwSeen = list[tuple[str, str, uuid.UUID]]


def _trjw_rows(session: Session, seen: _TrjwSeen) -> None:
    """Every graph row this flush adds, changes (a real change only) or deletes."""
    for change, rows in (("new", session.new), ("dirty", session.dirty), ("gone", session.deleted)):
        for row in rows:
            if isinstance(row, GraphEntity) and (change != "dirty" or session.is_modified(row)):
                seen.append((change, row.kind, row.id))


@contextlib.contextmanager
def _trjw_watch() -> Iterator[_TrjwSeen]:
    seen: _TrjwSeen = []

    def listen(session: Session, _context: Any, _instances: Any) -> None:
        _trjw_rows(session, seen)

    event.listen(Session, "before_flush", listen)
    try:
        yield seen
    finally:
        event.remove(Session, "before_flush", listen)


async def _trjw_held(world: _TrjWorld, ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple[Any, ...]]:
    async with world.maker() as session:
        rows = [await session.get(GraphEntity, entity_id) for entity_id in ids]
    return {row.id: (row.version, row.attrs, row.external_ref) for row in rows if row}


@pytest.fixture
async def team(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _Team:
    return await _team(client, alice_headers, bob_headers)


async def _trjw_survey(world: _TrjWorld) -> uuid.UUID:
    """A topic the robot's survey found (onboarding's row; the judge never writes one)."""
    async with world.maker() as session:
        row = GraphEntity(
            project_id=world.pid, kind=kinds.ROS_TOPIC, domain=Domain.CODE, origin="system",
            name="/joint_states", attrs={"managed_by": MANAGED_BY, "robot_id": str(world.robot)},
        )  # fmt: skip
        session.add(row)
        await session.commit()
        return row.id


async def test_a_judging_writes_finding_rows_and_the_run_record_only(
    app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path
) -> None:
    world = await _trj_world(app, engine, team, tmp_path)
    survey = await _trjw_survey(world)
    kept = [world.robot, world.arm, world.camera, survey]
    before = await _trjw_held(world, kept)
    with _trjw_watch() as seen:
        outcome = await _trj_judge(world)
    assert outcome.findings > 0 and not outcome.failed
    others = [
        (change, kind, entity_id)
        for change, kind, entity_id in seen
        if kind != kinds.FINDING and not (entity_id == world.run_id and change == "dirty")
    ]
    assert others == []
    assert (kinds.FINDING in {kind for _, kind, _ in seen}) and world.run_id in {
        e for *_, e in seen
    }
    assert not [entry for entry in seen if entry[0] == "gone"]
    assert await _trjw_held(world, kept) == before


async def test_the_arm_s_robot_gets_no_missing_signals_though_the_arm_has_unmet_needs(
    app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path
) -> None:
    world = await _trj_world(app, engine, team, tmp_path)
    await _trj_judge(world)
    judged = {row.part_id: row for row in (await _trj_source(world)).judged_parts}
    assert judged[world.arm].unmet > 0
    async with world.maker() as session:
        robot = await session.get(GraphEntity, world.robot)
    assert robot is not None and "missing_signals" not in robot.attrs
