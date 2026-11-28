"""SOLUSDEV-330 P4-16: who reads a run's files (P4 spec 1.11, decision 17; docs/api/bench-runs.md,
"A run's files" and "Per viewer").

Every route is authenticated, member-only and team-scoped through `store.record`: a viewer role
is 403, a hidden robot's run and another team's run are 404 on all four routes, and another
team's segment and sensor ids are unknown by artifact id. A recorder-only device's channels are
absent from a teammate's window, export and manifest. Once the hardware moves into the graph a
teammate reads the run.
"""

from __future__ import annotations

import uuid

from conftest import BOB as BOB_USER
from conftest import add_member, create_project, create_team, me
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph import kinds
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _onboard, _Team, _team
from test_recorded_run_reader import _TRD_LOOSE, _TRD_SERVO_A, _TRD_SERVO_B, _trd_entity
from test_run_file_routes import (
    _TRF_DEVICES,
    _trf_manifest,
    _trf_read,
    _trf_recorded,
    _trf_run_of,
    _trf_save,
    _trf_topics,
    _TrfRun,
)

_TRA_ROUTES = ("window", "recording", "manifest", "sensors")


def _tra_path(run: _TrfRun, route: str, *, run_id: uuid.UUID | None = None) -> str:
    """One of the four routes of `run` (another run's id under the same project when given)."""
    if route == "sensors":
        return run.url("sensors", str(run.sensor), run=run_id)
    if route == "window":
        return run.url("window", run=run_id) + f"?part_ids={run.elbow}"
    return run.url(route, run=run_id)


async def _tra_codes(
    client: AsyncClient, run: _TrfRun, headers: dict[str, str], **path: uuid.UUID
) -> list[int]:
    return [
        (await client.get(_tra_path(run, route, **path), headers=headers)).status_code
        for route in _TRA_ROUTES
    ]


async def _tra_team_with(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str], role: str
) -> _Team:
    """A team of Alice's where Bob holds `role`."""
    alice = await me(client, alice_headers)
    bob = await me(client, bob_headers)
    team = await create_team(client, alice_headers, name=f"Team {role}")
    project = await create_project(client, alice_headers, team["id"])
    await add_member(client, alice_headers, bob_headers, BOB_USER, team["id"], role=role)
    return _Team(project["id"], team["id"], alice, bob)


async def _tra_own_team(client: AsyncClient, headers: dict[str, str], name: str) -> _Team:
    """A team of one person, who records its runs (the team's `alice` and `bob` alike)."""
    person = await me(client, headers)
    team = await create_team(client, headers, name=name)
    project = await create_project(client, headers, team["id"])
    return _Team(project["id"], team["id"], person, person)


async def test_the_four_routes_need_a_session(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    run = await _trf_recorded(db, app, await _team(client, alice_headers, bob_headers))

    assert await _tra_codes(client, run, {}) == [401] * 4


async def test_a_viewer_role_is_forbidden_on_the_four_routes(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _tra_team_with(client, alice_headers, bob_headers, "viewer")
    run = await _trf_recorded(db, app, team)

    assert await _tra_codes(client, run, bob_headers) == [403] * 4
    assert await _tra_codes(client, run, alice_headers) == [200] * 4


async def test_a_recorder_only_device_is_absent_from_a_teammates_window_export_and_manifest(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    run = await _trf_recorded(db, app, await _team(client, alice_headers, bob_headers))
    window = run.url("window") + f"?part_ids={run.elbow}&part_ids={run.wrist}&from_ms=1000"

    his = await client.get(window, headers=bob_headers)
    export = await client.get(run.url("recording"), headers=bob_headers)
    manifest = await client.get(run.url("manifest"), headers=bob_headers)
    hers = await client.get(run.url("recording"), headers=alice_headers)

    assert [r.status_code for r in (his, export, manifest, hers)] == [200] * 4
    series = his.json()["data"]["series"]
    assert {one["device_id"] for one in series} == {_TRD_SERVO_A, _TRD_SERVO_B}
    assert _trf_topics(export.content) == {_TRD_SERVO_A, _TRD_SERVO_B}
    assert _TRD_LOOSE not in _trf_read(export.content)
    shown = manifest.json()
    assert shown["devices"] == [_TRD_SERVO_A, _TRD_SERVO_B]
    assert {row["device_id"] for row in shown["overview"]} == {_TRD_SERVO_A, _TRD_SERVO_B}
    assert _trf_topics(hers.content) == set(_TRF_DEVICES)


async def test_a_hidden_robots_run_is_unknown_to_a_teammate_until_it_moves_into_the_graph(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    onboarded = await _onboard(db, team)
    elbow, wrist = onboarded.part_ids
    run = await _trf_run_of(db, app, team, (onboarded.robot.id, elbow, wrist), 2)

    hidden = await _tra_codes(client, run, bob_headers)
    hers = await _tra_codes(client, run, alice_headers)
    graph = team.url("hardware", "entities", str(onboarded.robot.id), "graph")
    added = await client.put(graph, headers=alice_headers, json={"in_graph": True})
    assert added.status_code == 200, added.text
    shown = await _tra_codes(client, run, bob_headers)
    export = await client.get(run.url("recording"), headers=bob_headers)

    assert hidden == [404] * 4
    assert hers == [200] * 4
    assert shown == [200] * 4
    assert set(_trf_read(export.content)) == {_TRD_SERVO_A, _TRD_SERVO_B}


async def test_another_team_gets_404_for_a_teams_run_and_its_files(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """Team B (Bob's, which Alice is not in) asks for team A's run under its own project, and
    for team A's segment and sensor ids by artifact id: the generic routes, and a run of its own
    whose manifest names A's segments (a save refuses another project's sensor, so B's run
    cannot list it). Every one is unknown; B's export decodes nothing of A's."""
    run_a = await _trf_recorded(db, app, await _tra_own_team(client, alice_headers, "Team A"))
    team_b = await _tra_own_team(client, bob_headers, "Team B")
    robot = await _trd_entity(db, team_b.project_id, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _trd_entity(db, team_b.project_id, "elbow", kinds.PART)
    parts = [(elbow, "elbow", _TRD_SERVO_A)]
    own = await _trf_save(db, app, team_b, _trf_manifest(robot, parts, run_a.segments))
    as_b = _TrfRun(team_b, own, robot, elbow, elbow, run_a.segments, run_a.sensor)

    assert await _tra_codes(client, as_b, bob_headers, run_id=run_a.run) == [404] * 4
    for artifact in (*(row.artifact_id for row in run_a.segments), run_a.sensor):
        url = team_b.url("artifacts", str(artifact))
        assert (await client.get(url, headers=bob_headers)).status_code == 404
        assert (await client.get(f"{url}/content", headers=bob_headers)).status_code == 404
    sensor = await client.get(as_b.url("sensors", str(run_a.sensor)), headers=bob_headers)
    assert sensor.status_code == 404
    export = await client.get(as_b.url("recording"), headers=bob_headers)
    assert export.status_code == 200, export.text
    assert _trf_read(export.content) == {}
