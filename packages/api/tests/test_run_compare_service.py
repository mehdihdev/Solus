"""SOLUSDEV-330 P1-12, stage A: comparing two runs behind one service
(docs/api/bench-runs.md, "Recording").

`compare_run_pair` is what `POST /bench/runs/compare` ran in its own body: the route and SOL's
`bench.compare_runs` both call it, so a comparison is answered, and refused, the same way for
either. Every run read is the caller's: `bind_scope` stands for the member a route or a tool
bound, and an unbound scope hides nothing.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from httpx import AsyncClient
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.livebench.runs import store
from solus_api.livebench.runs.capture import Capture
from solus_api.livebench.runs.models import RunManifest, RunSummary
from solus_api.livebench.runs.run_compare_service import compare_run_pair
from solus_api.models import GraphEntity, User
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_router import _hw_project
from test_run_analysis import manifest as _fixture_manifest
from test_run_lost_heartbeat import stale_checkpoint
from test_runs_compare_twin import _shoulder_routine

_RCS_TTL = 3600


async def _alice(db: AsyncSession) -> uuid.UUID:
    user = await db.scalar(select(User).where(User.email == "alice@example.com"))
    assert user is not None
    return user.id


async def _filed(
    db: AsyncSession, app: FastAPI, project: uuid.UUID, user: uuid.UUID, *, status: str
) -> tuple[RunSummary, RunManifest]:
    """A run of its own robot, saved as a capture saves it (a checkpoint, or the final filing)."""
    run: RunManifest = _fixture_manifest()
    info = RunSummary.model_validate(
        {
            "id": uuid.uuid4(),
            "robot_id": run.robot_id,
            "name": f"Run {uuid.uuid4().hex[:8]}",
            "origin": "live",
            "status": status,
            "started_at": run.started_at,
        }
    )
    record = store.new_record(project, info, user)
    db.add(record)
    await db.flush()
    final = status != "running"
    await store.save(db, app.state.artifact_store, record, info, run, user, final=final)
    return info, run


async def _compare(
    db: AsyncSession,
    app: FastAPI,
    project: uuid.UUID,
    user: uuid.UUID,
    baseline: uuid.UUID,
    candidate: uuid.UUID,
    sim_result: uuid.UUID | None = None,
) -> dict[str, Any]:
    return await compare_run_pair(
        db,
        app.state.artifact_store,
        app.state.bench_runs,
        project,
        user,
        _RCS_TTL,
        baseline,
        candidate,
        sim_result,
    )


async def _refusal(call: Any) -> tuple[int, str, str]:
    with pytest.raises(APIError) as caught:
        await call
    return caught.value.status_code, caught.value.code, caught.value.message


async def test_a_pair_compares_as_the_route_compares_it(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    engine: Any,
    alice_headers: dict[str, str],
) -> None:
    f = await _shoulder_routine(client, db, engine, app, alice_headers)
    project, user = uuid.UUID(f["url"].split("/")[4]), await _alice(db)
    run, sim = uuid.UUID(f["run"]), uuid.UUID(f["sim"])
    runs = {"baseline_id": f["run"], "candidate_id": f["run"]}

    plain = await _compare(db, app, project, user, run, run)
    against_twin = await _compare(db, app, project, user, run, run, sim)

    by_route = await client.post(f["url"], headers=alice_headers, json=runs)
    twin_by_route = await client.post(
        f["url"], headers=alice_headers, json={**runs, "sim_result_id": f["sim"]}
    )
    assert by_route.status_code == twin_by_route.status_code == 200, by_route.text
    assert jsonable_encoder(plain) == by_route.json()["data"]
    assert jsonable_encoder(against_twin) == twin_by_route.json()["data"]
    assert (plain["divergences"], against_twin["expected_source"]) == ([], "sim")
    assert against_twin["evidence"]["sim_result_id"] == f["sim"]


async def test_a_simulation_of_another_project_or_another_kind_is_not_found(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    engine: Any,
    alice_headers: dict[str, str],
) -> None:
    f = await _shoulder_routine(client, db, engine, app, alice_headers)
    other = await _shoulder_routine(client, db, engine, app, alice_headers)
    project, user = uuid.UUID(f["url"].split("/")[4]), await _alice(db)
    run = uuid.UUID(f["run"])

    for wrong in (other["sim"], f["part"]):
        refused = await _refusal(_compare(db, app, project, user, run, run, uuid.UUID(wrong)))
        assert refused == (404, "not_found", "Simulation result not found")


async def test_a_run_still_capturing_is_refused_and_a_lost_capture_compares(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project = uuid.UUID((await _hw_project(client, alice_headers))[0])
    user = await _alice(db)
    done, _ = await _filed(db, app, project, user, status="completed")
    live, run = await _filed(db, app, project, user, status="running")

    # checkpointed a moment ago and held by no capture here: another process records it (T1.2)
    refused = await _refusal(_compare(db, app, project, user, live.id, done.id))
    assert refused == (409, "run_active", "Stop both runs before comparing")

    # its capture was lost with the process: the last checkpoint is what there is to compare
    await stale_checkpoint(db, live.id)
    assert (await _compare(db, app, project, user, live.id, live.id))["divergences"] == []

    app.state.bench_runs.active[live.id] = Capture(project, user, live, run, 100)
    try:
        for pair in ((live.id, done.id), (done.id, live.id)):
            refused = await _refusal(_compare(db, app, project, user, *pair))
            assert refused == (409, "run_active", "Stop both runs before comparing")
    finally:
        app.state.bench_runs.active.pop(live.id)


async def test_runs_of_two_robots_are_a_robot_mismatch(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project = uuid.UUID((await _hw_project(client, alice_headers))[0])
    user = await _alice(db)
    first, _ = await _filed(db, app, project, user, status="completed")
    second, _ = await _filed(db, app, project, user, status="completed")

    refused = await _refusal(_compare(db, app, project, user, first.id, second.id))

    assert refused == (422, "robot_mismatch", "Compare runs of the same robot")


async def test_a_run_of_another_project_or_of_hidden_hardware_is_not_found(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    mine = uuid.UUID((await _hw_project(client, alice_headers))[0])
    theirs = uuid.UUID((await _hw_project(client, bob_headers))[0])
    user = await _alice(db)
    run, _ = await _filed(db, app, mine, user, status="completed")
    hidden, _ = await _filed(db, app, mine, user, status="completed")
    record = await db.get(GraphEntity, hidden.id, populate_existing=True)
    assert record is not None
    record.attrs = {**record.attrs, **visibility_attrs(in_graph=False, onboarded_by=user)}
    await db.commit()

    # another team's project never reads this team's run, on either side of the pair
    for pair in ((run.id, uuid.uuid4()), (uuid.uuid4(), run.id)):
        assert (await _refusal(_compare(db, app, theirs, user, *pair)))[:2] == (404, "not_found")
    assert (await _refusal(_compare(db, app, theirs, user, run.id, run.id)))[:2] == (
        404,
        "not_found",
    )
    # a teammate never compares a run of hardware its onboarder keeps out of the graph
    with bind_scope(GraphReadScope(mine, viewer_id=uuid.uuid4())):
        for pair in ((hidden.id, run.id), (run.id, hidden.id)):
            assert (await _refusal(_compare(db, app, mine, user, *pair)))[:2] == (
                404,
                "not_found",
            )
    with bind_scope(GraphReadScope(mine, viewer_id=user)):
        assert (await _compare(db, app, mine, user, hidden.id, hidden.id))["divergences"] == []
