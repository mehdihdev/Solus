"""SOLUSDEV-330 P6-14: who reads a judged recording's findings (P6 spec 1.14a, decision 37).

"Recording view only": after a judging, the findings lists (every filter), the Workspace's badge
counts, the severity counts, the generic entity read and search answer none of the run's
findings, for the importer and a teammate alike; the arm's LIVE finding is untouched. The run's
own reads list them, a read by id answers each, and the judge's read by run answers exactly that
run's: another recording on the same parts keeps its own."""

from __future__ import annotations

import dataclasses
import uuid
from collections import Counter
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.connectors.httpcache import InMemoryCacheStore
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.findings import count_findings_by_severity
from solus_api.livebench.bench_router import BenchEventRing
from solus_api.livebench.findings.envelopes import EnvelopeCache
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.findings.window_evaluator import WindowEvaluator
from solus_api.livebench.session_view_types import SessionView
from solus_api.models import GraphEntity, utcnow
from sqlalchemy.ext.asyncio import AsyncEngine
from test_in_graph import _Team, _team
from test_recording_judge import (
    _trj_file,
    _trj_judge,
    _trj_rows,
    _trj_rule,
    _trj_world,
    _TrjWorld,
)

type _TrjrHeaders = dict[str, str]


@pytest.fixture
async def team(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _Team:
    return await _team(client, alice_headers, bob_headers)


async def _trjr_live(world: _TrjWorld) -> uuid.UUID:
    """A live session's `sensor_out_of_range` on the arm (1.4 rad past its 1 rad limit)."""
    buffer = InMemoryTelemetryBuffer()
    began = utcnow() - timedelta(seconds=3)
    for step in range(10):
        at = began + timedelta(seconds=step / 10)
        await buffer.append(world.pid, world.arm, "position", at, 1.4, unit="rad")
    evaluator = WindowEvaluator(
        buffer, world.maker, EnvelopeCache(InMemoryCacheStore()), SIGNAL_RULES, BenchEventRing()
    )
    view = SessionView(
        world.pid, uuid.uuid4(), world.robot, None, {world.arm: {"position": began}},
        roots={world.arm: world.robot},
    )  # fmt: skip
    raised = await evaluator.tick(view)
    async with world.maker() as session:
        rows = [await session.get(GraphEntity, finding) for finding in raised]
    (live,) = [row for row in rows if row and row.attrs["rule_id"] == "sensor_out_of_range"]
    assert "recorded" not in live.attrs["evidence"]
    return live.id


async def _trjr_get(client: AsyncClient, url: str, headers: _TrjrHeaders) -> Any:
    answer = await client.get(url, headers=headers)
    assert answer.status_code == 200, answer.text[:500]
    return answer.json()


async def _trjr_lists(
    client: AsyncClient, world: _TrjWorld, headers: _TrjrHeaders
) -> dict[str, list[dict[str, Any]]]:
    """`GET /findings` with no filter, by the arm's robot, and by each part."""
    base = world.team.url("findings")
    asks = {
        "all": "", "robot": f"?robot={world.robot}", "camera": f"?subject={world.camera}",
        "arm": f"?subject={world.arm}",
    }  # fmt: skip
    return {
        name: (await _trjr_get(client, f"{base}{query}", headers))["data"]
        for name, query in asks.items()
    }


def _trjr_badges(rows: list[dict[str, Any]]) -> Counter[str]:
    """As `useFindings.groupFindingsBySubject` counts them: one a finding and subject."""
    return Counter(subject for row in rows for subject in row["subjects"])


async def _trjr_severities(world: _TrjWorld) -> dict[str, int]:
    async with world.maker() as session:
        return await count_findings_by_severity(session, world.pid)


async def test_no_list_badge_or_count_answers_a_judged_recording_s_findings(
    app: FastAPI, engine: AsyncEngine, team: _Team, client: AsyncClient, tmp_path: Path,
    alice_headers: _TrjrHeaders, bob_headers: _TrjrHeaders,
) -> None:  # fmt: skip
    world = await _trj_world(app, engine, team, tmp_path)
    live = await _trjr_live(world)
    before = {
        who: await _trjr_lists(client, world, headers)
        for who, headers in (("a", alice_headers), ("b", bob_headers))
    }
    severities = await _trjr_severities(world)
    await _trj_judge(world)
    recorded = {row.id for row in await _trj_rows(world)}
    assert recorded and live not in recorded
    for who, headers in (("a", alice_headers), ("b", bob_headers)):
        after = await _trjr_lists(client, world, headers)
        for name, rows in after.items():
            assert not {uuid.UUID(row["id"]) for row in rows} & recorded, (who, name)
        (arm_live,) = after["arm"]
        (held,) = before[who]["arm"]
        assert (arm_live["id"], arm_live["count"], arm_live["last_seen"]) == (
            held["id"], held["count"], held["last_seen"],
        )  # fmt: skip
        assert _trjr_badges(after["all"]) == _trjr_badges(before[who]["all"])
    assert await _trjr_severities(world) == severities


async def test_the_entity_read_and_search_answer_none_of_them(
    app: FastAPI, engine: AsyncEngine, team: _Team, client: AsyncClient, tmp_path: Path,
    alice_headers: _TrjrHeaders, bob_headers: _TrjrHeaders,
) -> None:  # fmt: skip
    world = await _trj_world(app, engine, team, tmp_path)
    await _trj_judge(world)
    rows = await _trj_rows(world)
    (frozen,) = _trj_rule(rows, "sensor_frozen", world.camera)
    headline = str(frozen.attrs["headline"])[:200]
    for headers in (alice_headers, bob_headers):
        entities = await client.get(world.team.url("entities?type=finding"), headers=headers)
        found = await client.get(world.team.url("search"), params={"q": headline}, headers=headers)
        for answer in (entities, found):
            assert answer.status_code == 200, answer.text[:500]
            assert not [row.id for row in rows if str(row.id) in answer.text]


async def test_the_run_s_own_reads_list_them_and_a_read_by_id_answers_each(
    app: FastAPI, engine: AsyncEngine, team: _Team, client: AsyncClient, tmp_path: Path,
    alice_headers: _TrjrHeaders,
) -> None:  # fmt: skip
    world = await _trj_world(app, engine, team, tmp_path)
    live = await _trjr_live(world)
    await _trj_judge(world)
    rows = await _trj_rows(world)
    named = [
        *_trj_rule(rows, "sensor_frozen", world.camera),
        *_trj_rule(rows, "sensor_out_of_range", world.camera),
        *_trj_rule(rows, "sensor_out_of_range", world.arm),
    ]
    assert len(named) == 3
    run = world.team.url("bench", "runs", str(world.run_id))
    detail = await _trjr_get(client, run, alice_headers)
    listed = {finding["finding_id"] for finding in detail["data"]["manifest"]["findings"]}
    assert {str(row.id) for row in named} <= listed and str(live) not in listed
    # the run's analysis read (`analysis.findings`: stall cards from the manifest) answers too
    analysis = await client.get(f"{run}/findings", headers=alice_headers)
    assert analysis.status_code == 200 and str(live) not in analysis.text
    for row in named:
        one = await _trjr_get(client, world.team.url("findings", str(row.id)), alice_headers)
        assert one["data"]["evidence"]["recorded"] is True
    assert live not in {row.id for row in rows}  # the judge's own read: the run's only


async def test_a_second_recording_on_the_same_parts_keeps_its_own_findings(
    app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path
) -> None:
    first = await _trj_world(app, engine, team, tmp_path)
    second = dataclasses.replace(
        first, run_id=await _trj_file(app, first.maker, team, tmp_path, None)
    )
    await _trj_judge(first)
    await _trj_judge(second)
    mine, theirs = await _trj_rows(first), await _trj_rows(second)
    assert mine and theirs
    assert not {row.id for row in mine} & {row.id for row in theirs}
    assert {row.attrs["evidence"]["session_id"] for row in mine} == {str(first.run_id)}
