"""SOLUSDEV-330 P7-14: the run detail's `model_calls` (docs/api/bench-runs.md, "`model_calls` on
the run detail").

`GET /runs/{run_id}` answers the record's `attrs.model_calls` (the known kinds, whole counts above
0) to a reader from whom NOTHING of the run is withheld (`VideoSight.nothing_withheld`), a run with
no camera included, and `null` to any other: a count of looks would tell a teammate that SOL
looked at a camera that can be hidden from them. `store.detail` is not changed.
"""

from __future__ import annotations

import uuid
from typing import Any

from conftest import create_project, create_team
from httpx import AsyncClient
from solus_api.graph import kinds
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_run_tools import (
    _brt_entity,
    _brt_file,
    _brt_part,
    _brt_robot_subject,
    _BrtRig,
)
from test_bench_run_tools import brt as brt
from test_run_subject import _hide

_DETAIL_KEYS = {"summary", "manifest", "recording", "write_up", "model_calls"}


async def _trdmc_run(
    rig: _BrtRig, db: AsyncSession, calls: Any, *, hide_one: bool = False
) -> uuid.UUID:
    """A robot run of two parts and no camera row, its record holding `calls` as `model_calls`
    (`calls` is written as it is, to say what a record can hold). With `hide_one`, one of its
    parts is kept out of the graph afterwards: Alice's alone, withheld from Bob."""
    robot = await _brt_entity(db, rig.project, "arm", kinds.PHYSICAL_ROBOT)
    shown = await _brt_entity(db, rig.project, "elbow")
    other = await _brt_entity(db, rig.project, "wrist")
    parts = [
        _brt_part(shown, "elbow", "arm/elbow"),
        _brt_part(other, "wrist", "arm/wrist"),
    ]
    run = await _brt_file(rig, db, subject=_brt_robot_subject(robot, parts), parts=parts)
    row = await db.get(GraphEntity, run, populate_existing=True)
    assert row is not None
    row.attrs = {**row.attrs, "model_calls": calls}
    await db.commit()
    if hide_one:
        await _hide(db, rig.alice, other)
    return run


async def _trdmc_detail(
    client: AsyncClient, rig: _BrtRig, run: uuid.UUID, headers: dict[str, str]
) -> dict[str, Any]:
    response = await client.get(rig.team.url("bench", "runs", str(run)), headers=headers)
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


async def test_a_run_with_no_camera_answers_its_counts_to_its_recorder(
    client: AsyncClient, brt: _BrtRig, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    run = await _trdmc_run(brt, db, {"notice": 2, "narrator": 1})

    detail = await _trdmc_detail(client, brt, run, alice_headers)

    assert detail["manifest"]["sensors"] == []  # no camera row
    assert detail["model_calls"] == {"notice": 2, "narrator": 1}


async def test_a_recorded_runs_look_watch_and_narrator_counts_are_answered_as_they_are(
    client: AsyncClient, brt: _BrtRig, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    run = await _trdmc_run(brt, db, {"look": 3, "watch": 6, "narrator": 1})

    detail = await _trdmc_detail(client, brt, run, alice_headers)

    assert detail["model_calls"] == {"look": 3, "watch": 6, "narrator": 1}


async def test_a_teammate_from_whom_nothing_of_the_run_is_withheld_reads_the_counts(
    client: AsyncClient, brt: _BrtRig, db: AsyncSession, bob_headers: dict[str, str]
) -> None:
    run = await _trdmc_run(brt, db, {"notice": 2, "narrator": 1})

    detail = await _trdmc_detail(client, brt, run, bob_headers)

    assert detail["model_calls"] == {"notice": 2, "narrator": 1}


async def test_a_teammate_from_whom_a_part_of_the_run_is_withheld_reads_none(
    client: AsyncClient,
    brt: _BrtRig,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    run = await _trdmc_run(brt, db, {"look": 3, "watch": 6}, hide_one=True)

    his = await _trdmc_detail(client, brt, run, bob_headers)
    hers = await _trdmc_detail(client, brt, run, alice_headers)

    assert [part["name"] for part in his["manifest"]["parts"]] == ["elbow"]  # something withheld
    assert "model_calls" in his and his["model_calls"] is None
    assert hers["model_calls"] == {"look": 3, "watch": 6}  # the onboarder keeps hers


async def test_a_run_with_no_counts_reads_an_empty_map(
    client: AsyncClient, brt: _BrtRig, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    run = await _trdmc_run(brt, db, {})
    row = await db.get(GraphEntity, run, populate_existing=True)
    assert row is not None
    row.attrs = {key: held for key, held in row.attrs.items() if key != "model_calls"}
    await db.commit()

    absent = await _trdmc_detail(client, brt, run, alice_headers)
    empty = await _trdmc_detail(client, brt, await _trdmc_run(brt, db, {}), alice_headers)

    assert absent["model_calls"] == {} and empty["model_calls"] == {}


async def test_an_unknown_kind_or_a_count_that_is_not_a_whole_number_is_left_out(
    client: AsyncClient, brt: _BrtRig, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    stored = {
        "look": 2,
        "mystery": 5,
        "watch": "3",
        "narrator": 1.5,
        "notice": True,
        "summary": 0,
        "extra": [1],
    }
    run = await _trdmc_run(brt, db, stored)

    detail = await _trdmc_detail(client, brt, run, alice_headers)

    assert detail["model_calls"] == {"look": 2}


async def test_a_record_whose_counts_are_not_a_map_reads_an_empty_map(
    client: AsyncClient, brt: _BrtRig, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    run = await _trdmc_run(brt, db, [("look", 2)])

    detail = await _trdmc_detail(client, brt, run, alice_headers)

    assert detail["model_calls"] == {}


async def test_every_other_key_of_the_detail_is_as_before(
    client: AsyncClient, brt: _BrtRig, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    run = await _trdmc_run(brt, db, {"look": 1})

    detail = await _trdmc_detail(client, brt, run, alice_headers)

    assert set(detail) == _DETAIL_KEYS
    assert detail["summary"]["id"] == str(run)
    assert [part["name"] for part in detail["manifest"]["parts"]] == ["elbow", "wrist"]


async def test_the_detail_needs_a_sign_in_and_stays_in_its_own_team(
    client: AsyncClient,
    brt: _BrtRig,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    run = await _trdmc_run(brt, db, {"look": 3})
    url = brt.team.url("bench", "runs", str(run))
    elsewhere = await create_project(
        client, bob_headers, (await create_team(client, bob_headers))["id"]
    )
    foreign = f"/api/v1/projects/{elsewhere['id']}/bench/runs/{run}"

    assert (await client.get(url)).status_code == 401
    assert (await client.get(foreign, headers=bob_headers)).status_code == 404
    assert (await client.get(url, headers=alice_headers)).status_code == 200
