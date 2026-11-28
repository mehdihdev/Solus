"""SOLUSDEV-330 P10-20 (P10 spec 1.13 "Every route", R1 to R4): who may call the leftovers read
and the pull, cancel and delete of a run's robot copy. Each is authenticated, verified, the member
role, team-scoped, 404 for another team's project and for an unknown or hidden row alike,
owner-only where it names a robot computer, and 503 `source_unavailable` where the API watches no
ports. Nothing is spawned on any refusal."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from conftest import add_member, bearer, create_team, me
from fastapi import FastAPI
from httpx import Response
from solus_api.graph.read_scope import visibility_attrs
from solus_api.models import Domain, GraphEntity
from test_pull_routes import (
    BRAIN,
    SESSION,
    Rig,
    TprLink,
    _tpr_delete_on_peer,
    rig,
    tpr_copy,
    tpr_left,
    tpr_refused,
    tpr_robot,
    tpr_run,
    tpr_run_url,
)

__all__ = ["rig"]  # the fixture, shared with test_pull_routes.py

_TPRA_ROUTES = ["r1", "r2", "r3", "r4"]
_TPRA_RUNS = ["r2", "r3", "r4"]
_TPRA_CAROL = {"sub": "carol-viewer-sub", "email": "carol-viewer@example.com"}
_TPRA_DAVE = {"sub": "dave-other-team-sub", "email": "dave-other-team@example.com"}


async def _tpra_call(rig: Rig, route: str, headers: dict[str, str] | None,
                     run_id: uuid.UUID | None = None) -> Response:  # fmt: skip
    """`route` as `headers` calls it (no headers: unauthenticated)."""
    run_id = run_id or await tpr_run(rig, rig.team.alice_id, robot=tpr_copy())
    if route == "r1":
        url = rig.url("sessions", str(SESSION), "robot-recordings")
        return await rig.client.get(url, headers=headers)
    if route == "r4":
        return await rig.client.delete(tpr_run_url(rig, run_id), headers=headers)
    tail = "pull" if route == "r2" else "cancel"
    return await rig.client.post(tpr_run_url(rig, run_id, tail), headers=headers)


def _tpra_nothing_spawned(rig: Rig) -> None:
    assert [entry for entry in rig.log if entry[0] == "spawn"] == []


@pytest.fixture
def tpra_rig(rig: Rig) -> Rig:
    rig.sessions.conn = TprLink(BRAIN, [tpr_left(uuid.uuid4())])
    return rig


@pytest.mark.parametrize("route", _TPRA_ROUTES)
async def test_unauthenticated_is_401(tpra_rig: Rig, route: str) -> None:
    resp = await _tpra_call(tpra_rig, route, None)
    assert resp.status_code == 401, resp.text
    _tpra_nothing_spawned(tpra_rig)


@pytest.mark.parametrize("route", _TPRA_ROUTES)
async def test_a_viewer_is_403(tpra_rig: Rig, alice_headers: dict[str, str], route: str) -> None:
    carol = bearer(_TPRA_CAROL["sub"], _TPRA_CAROL["email"])
    await me(tpra_rig.client, carol)
    await add_member(tpra_rig.client, alice_headers, carol, _TPRA_CAROL, tpra_rig.team.team,
                     role="viewer")  # fmt: skip
    tpr_refused(await _tpra_call(tpra_rig, route, carol), 403, "forbidden")
    _tpra_nothing_spawned(tpra_rig)


@pytest.mark.parametrize("route", _TPRA_ROUTES)
async def test_another_team_is_404(tpra_rig: Rig, route: str) -> None:
    dave = bearer(_TPRA_DAVE["sub"], _TPRA_DAVE["email"])
    await me(tpra_rig.client, dave)
    await create_team(tpra_rig.client, dave, name="Other robots")
    tpr_refused(await _tpra_call(tpra_rig, route, dave), 404, "not_found")
    _tpra_nothing_spawned(tpra_rig)


@pytest.mark.parametrize("route", _TPRA_ROUTES)
@pytest.mark.parametrize("api", ["production", "hosted"])
async def test_an_api_that_watches_no_ports_is_503(
    tpra_rig: Rig, app: FastAPI, alice_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch,
    route: str, api: str,
) -> None:  # fmt: skip
    run_id = await tpr_run(tpra_rig, tpra_rig.team.alice_id, robot=tpr_copy())
    if api == "production":
        production = app.state.settings.model_copy(update={"app_env": "production"})
        monkeypatch.setattr(app.state, "settings", production)
    else:
        monkeypatch.setattr(app.state, "bench_local", None)
    resp = await _tpra_call(tpra_rig, route, alice_headers, run_id)
    tpr_refused(resp, 503, "source_unavailable")
    assert tpra_rig.log == []


async def test_no_pulls_on_the_app_is_503_for_the_run_routes(
    tpra_rig: Rig, app: FastAPI, alice_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app.state, "robot_pulls", None)
    for route in _TPRA_RUNS:
        tpr_refused(await _tpra_call(tpra_rig, route, alice_headers), 503, "source_unavailable")


@pytest.mark.parametrize("route", _TPRA_RUNS)
async def test_a_teammate_from_whom_the_run_is_hidden_is_404(
    tpra_rig: Rig, bob_headers: dict[str, str], route: str
) -> None:
    """Bob recorded it, but the run is Alice's alone (hardware she keeps out of the graph)."""
    bob = uuid.UUID(tpra_rig.team.bob["id"])
    tpra_rig.connected[BRAIN] = bob
    run_id = await tpr_run(tpra_rig, bob, robot=tpr_copy(), only_for=tpra_rig.team.alice_id)
    tpr_refused(await _tpra_call(tpra_rig, route, bob_headers, run_id), 404, "not_found")
    assert tpra_rig.log == []


@pytest.mark.parametrize("route", _TPRA_RUNS)
async def test_a_teammate_who_may_read_the_run_but_did_not_record_it_is_404(
    tpra_rig: Rig, bob_headers: dict[str, str], route: str
) -> None:
    run_id = await tpr_run(tpra_rig, tpra_rig.team.alice_id, robot=tpr_copy())
    tpr_refused(await _tpra_call(tpra_rig, route, bob_headers, run_id), 404, "not_found")
    assert tpra_rig.log == []


@pytest.mark.parametrize("route", ["r2", "r4"])
async def test_a_teammate_who_did_not_connect_the_computer_is_404(
    tpra_rig: Rig, bob_headers: dict[str, str], route: str
) -> None:
    """Bob recorded the run, but the robot computer is Alice's (connected by her, out of the
    graph): the gate refuses him before anything is spawned."""
    bob = uuid.UUID(tpra_rig.team.bob["id"])
    run_id = await tpr_run(tpra_rig, bob, robot=tpr_copy())
    tpr_refused(await _tpra_call(tpra_rig, route, bob_headers, run_id), 404, "not_found")
    assert tpra_rig.log == [("gate", bob)]


async def test_a_teammate_who_may_read_the_run_sees_its_copy_deleted_and_no_brain(
    tpra_rig: Rig, alice_headers: dict[str, str]
) -> None:
    """Alice's robot computer is out of the graph: after her R4, Bob reads `deleted` and a null
    brain, every other key as Alice reads it."""
    async with tpra_rig.maker() as session:
        brain = GraphEntity(
            project_id=tpra_rig.team.project_id, domain=Domain.PROJECT, kind="onboard_brain",
            origin="manual", name="Robot computer",
            attrs=visibility_attrs(in_graph=False, onboarded_by=tpra_rig.team.alice_id),
        )  # fmt: skip
        session.add(brain)
        await session.commit()
    tpra_rig.connected[brain.id] = tpra_rig.team.alice_id
    run_id = await tpr_run(tpra_rig, tpra_rig.team.alice_id, robot=tpr_copy(brain.id))

    assert (await _tpr_delete_on_peer(tpra_rig, run_id, alice_headers)).status_code == 200

    mine = await tpr_robot(tpra_rig, run_id, tpra_rig.team.alice_id)
    theirs = await tpr_robot(tpra_rig, run_id, uuid.UUID(tpra_rig.team.bob["id"]))
    assert (mine["state"], mine["brain_id"]) == ("deleted", str(brain.id))
    assert (theirs["state"], theirs["brain_id"]) == ("deleted", None)
    assert {**theirs, "brain_id": mine["brain_id"]} == mine


async def test_r1_for_a_session_the_caller_does_not_own_is_404(
    tpra_rig: Rig, bob_headers: dict[str, str]
) -> None:
    tpr_refused(await _tpra_call(tpra_rig, "r1", bob_headers), 404, "not_found")
    assert tpra_rig.log == []


async def test_r1_for_another_project_s_session_is_404(
    tpra_rig: Rig, alice_headers: dict[str, str]
) -> None:
    tpra_rig.sessions.project_id = uuid.uuid4()  # the manager holds it under another project
    tpr_refused(await _tpra_call(tpra_rig, "r1", alice_headers), 404, "not_found")


async def test_r1_never_names_another_member_s_leftover(
    tpra_rig: Rig, alice_headers: dict[str, str]
) -> None:
    bob = uuid.UUID(tpra_rig.team.bob["id"])
    theirs = await tpr_run(tpra_rig, bob, robot=tpr_copy())
    tpra_rig.sessions.conn = SimpleNamespace(links=lambda: (TprLink(BRAIN, [tpr_left(theirs)]),))

    resp = await _tpra_call(tpra_rig, "r1", alice_headers)

    assert resp.status_code == 200, resp.text
    assert resp.json()["data"] == {"recordings": [], "others": 1, "others_bytes": 1000}
