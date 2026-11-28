"""SOLUSDEV-330 P1-09: a run moves with what it is of on Add/Remove from graph
(docs/api/hardware.md §1a; docs/api/bench-runs.md, "The record's attrs").

Before P1 only a robot's runs moved. A lone part's runs now move with the part, and a run of parts
of several roots is hidden while any one of its roots is. A finished run is no longer filed into
`.solus` (SOLUSDEV-330 P4, decision 22). The route and the helpers are the ones `test_in_graph.py`
uses."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.hardware.operations import HardwareEntityCreate, ReviewedHardwareOperations
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunManifest, RunSubject, RunSummary
from solus_api.models import SolusEntry, utcnow
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _fresh, _hidden_run, _onboard, _Team, _team

_RVM_SEEN = {"record": True, "listed": True}
_RVM_UNKNOWN = {"record": False, "listed": False}


async def _lone(db: AsyncSession, team: _Team, name: str) -> uuid.UUID:
    """A part on no robot that Alice onboarded and added to the graph."""
    created, _ = await ReviewedHardwareOperations(db, team.project_id, team.alice_id).create(
        uuid.uuid4(),
        HardwareEntityCreate.model_validate({"kind": "part", "name": name}),
        in_graph=True,
        onboarded_by=team.alice_id,
    )
    await db.commit()
    return uuid.UUID(str(created["entity"]["id"]))


async def _recorded(
    db: AsyncSession,
    app: FastAPI,
    team: _Team,
    subject: RunSubject,
    *,
    roots: tuple[uuid.UUID, ...] = (),
) -> RunSummary:
    """A finished run of `subject` that Alice recorded and saved as a capture saves it."""
    started = utcnow()
    info = RunSummary(
        id=uuid.uuid4(),
        subject=subject,
        name=f"Sweep {uuid.uuid4().hex[:8]}",
        origin="live",
        status="completed",
        started_at=started,
    )
    record = run_store.new_record(team.project_id, info, team.alice_id, roots=roots)
    db.add(record)
    await db.flush()
    manifest = RunManifest(subject=subject, started_at=started)
    await run_store.save(
        db, app.state.artifact_store, record, info, manifest, team.alice_id, final=True
    )
    return info


async def _set(
    client: AsyncClient, team: _Team, headers: dict[str, str], entity: uuid.UUID, in_graph: bool
) -> None:
    url = team.url("hardware", "entities", str(entity), "graph")
    response = await client.put(url, headers=headers, json={"in_graph": in_graph})
    assert response.status_code == 200, response.text


async def _view(
    client: AsyncClient,
    db: AsyncSession,
    team: _Team,
    headers: dict[str, str],
    viewer: uuid.UUID,
    info: RunSummary,
) -> dict[str, Any]:
    """What one member reads of a run: its record and the run list (no `.solus` document)."""
    listed = await client.get(team.url("bench", "runs"), headers=headers)
    assert listed.status_code == 200, listed.text
    db.expire_all()  # the route wrote through its own session
    readable = True
    with bind_scope(GraphReadScope(team.project_id, viewer_id=viewer)):
        try:
            await run_store.record(db, team.project_id, info.id)
        except APIError as error:
            assert error.status_code == 404
            readable = False
    filing = {
        str(entry.id)
        for entry in await db.scalars(
            select(SolusEntry).where(SolusEntry.artifact_id == info.artifact_id)
        )
    }
    assert len(filing) == 0  # SOLUSDEV-330 P4 (decision 22): a finished run is not filed
    return {
        "record": readable,
        "listed": str(info.id) in {row["id"] for row in listed.json()["data"]["runs"]},
    }


async def test_a_lone_parts_run_and_its_filed_document_move_with_the_part(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    bob = uuid.UUID(team.bob["id"])
    part = await _lone(db, team, "Spare servo")
    other = await _lone(db, team, "Another servo")
    info = await _recorded(db, app, team, RunSubject(kind="part", root_id=part, part_ids=[part]))
    untouched = await _recorded(
        db, app, team, RunSubject(kind="part", root_id=other, part_ids=[other])
    )
    assert await _view(client, db, team, bob_headers, bob, info) == _RVM_SEEN

    await _set(client, team, alice_headers, part, False)
    assert await _view(client, db, team, bob_headers, bob, info) == _RVM_UNKNOWN
    assert await _view(client, db, team, alice_headers, team.alice_id, info) == _RVM_SEEN
    # another part's run stays where it was
    assert await _view(client, db, team, bob_headers, bob, untouched) == _RVM_SEEN

    await _set(client, team, alice_headers, part, True)
    assert await _view(client, db, team, bob_headers, bob, info) == _RVM_SEEN


async def test_a_robots_runs_still_move_with_the_robot(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    """By the record's `subject_key`, and a run stored before P1 by its `summary.robot_id`."""
    team = await _team(client, alice_headers, bob_headers)
    bob = uuid.UUID(team.bob["id"])
    robot = (await _onboard(db, team)).robot.id
    keyed = await _hidden_run(db, app, team, robot, final=True)
    legacy = await _hidden_run(db, app, team, robot, final=True)
    (row,) = await _fresh(db, [legacy.id])
    summary = {k: v for k, v in row.attrs["summary"].items() if k not in ("subject", "session_ids")}
    row.attrs = {
        **{key: value for key, value in row.attrs.items() if not key.startswith("subject_")},
        "summary": summary,
    }
    await db.commit()
    (stored,) = await _fresh(db, [keyed.id])
    assert stored.attrs["subject_key"] == str(robot)

    for info in (keyed, legacy):
        assert await _view(client, db, team, bob_headers, bob, info) == _RVM_UNKNOWN
    await _set(client, team, alice_headers, robot, True)
    for info in (keyed, legacy):
        assert await _view(client, db, team, bob_headers, bob, info) == _RVM_SEEN
    await _set(client, team, alice_headers, robot, False)
    for info in (keyed, legacy):
        assert await _view(client, db, team, bob_headers, bob, info) == _RVM_UNKNOWN
        assert await _view(client, db, team, alice_headers, team.alice_id, info) == _RVM_SEEN
    (row,) = await _fresh(db, [legacy.id])
    assert "subject_key" not in row.attrs  # moved by its robot, never rewritten


async def test_a_rootless_run_is_hidden_while_any_of_its_roots_is(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    bob = uuid.UUID(team.bob["id"])
    first = await _lone(db, team, "Left board")
    second = await _lone(db, team, "Right board")
    info = await _recorded(
        db,
        app,
        team,
        RunSubject(kind="parts", part_ids=[first, second]),
        roots=(first, second),
    )

    async def seen() -> dict[str, Any]:
        return await _view(client, db, team, bob_headers, bob, info)

    assert await seen() == _RVM_SEEN
    for part in (first, second):  # hiding either part hides the run
        await _set(client, team, alice_headers, part, False)
        assert await seen() == _RVM_UNKNOWN
        await _set(client, team, alice_headers, part, True)
        assert await seen() == _RVM_SEEN

    await _set(client, team, alice_headers, first, False)
    await _set(client, team, alice_headers, second, False)
    assert await seen() == _RVM_UNKNOWN
    await _set(client, team, alice_headers, first, True)
    assert await seen() == _RVM_UNKNOWN  # the other root is still hidden
    assert await _view(client, db, team, alice_headers, team.alice_id, info) == _RVM_SEEN
    await _set(client, team, alice_headers, second, True)
    assert await seen() == _RVM_SEEN  # the last hidden root is shown
    (row,) = await _fresh(db, [info.id])
    assert sorted(row.attrs["subject_roots"]) == sorted([str(first), str(second)])


# ── a part's own runs follow the part wherever its flags are stamped (P1 fixes) ──────────


async def _rvm_attach(
    client: AsyncClient, team: _Team, headers: dict[str, str], robot: uuid.UUID, part: uuid.UUID
) -> None:
    """Put a lone part on a robot, as the attach route does."""
    url = team.url("hardware", "robots", str(robot), "parts", "attach")
    response = await client.post(url, headers=headers, json={"entity_ids": [str(part)]})
    assert response.status_code == 200, response.text


async def _rvm_part_run(db: AsyncSession, app: FastAPI, team: _Team, part: uuid.UUID) -> RunSummary:
    return await _recorded(db, app, team, RunSubject(kind="part", root_id=part, part_ids=[part]))


async def test_a_lone_parts_runs_hide_when_it_is_put_on_a_hidden_robot(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    """Putting her own part on a robot she keeps out of the graph hides the part: the runs
    recorded of it while it was a lone part in the graph hide with it, and come back when the
    robot is added."""
    team = await _team(client, alice_headers, bob_headers)
    bob = uuid.UUID(team.bob["id"])
    part = await _lone(db, team, "Spare servo")
    info = await _rvm_part_run(db, app, team, part)
    robot = (await _onboard(db, team)).robot.id  # out of the graph
    assert await _view(client, db, team, bob_headers, bob, info) == _RVM_SEEN

    await _rvm_attach(client, team, alice_headers, robot, part)

    assert await _view(client, db, team, bob_headers, bob, info) == _RVM_UNKNOWN
    assert await _view(client, db, team, alice_headers, team.alice_id, info) == _RVM_SEEN
    by_part = await client.get(
        team.url("bench", "runs"), headers=bob_headers, params={"subject": str(part)}
    )
    assert by_part.json()["data"]["runs"] == []
    await _set(client, team, alice_headers, robot, True)
    assert await _view(client, db, team, bob_headers, bob, info) == _RVM_SEEN


async def test_a_former_lone_parts_runs_move_with_its_later_robot(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    bob = uuid.UUID(team.bob["id"])
    part = await _lone(db, team, "Spare servo")
    info = await _rvm_part_run(db, app, team, part)
    robot = (await _onboard(db, team, in_graph=True)).robot.id
    await _rvm_attach(client, team, alice_headers, robot, part)
    assert await _view(client, db, team, bob_headers, bob, info) == _RVM_SEEN

    await _set(client, team, alice_headers, robot, False)
    assert await _view(client, db, team, bob_headers, bob, info) == _RVM_UNKNOWN
    assert await _view(client, db, team, alice_headers, team.alice_id, info) == _RVM_SEEN
    await _set(client, team, alice_headers, robot, True)
    assert await _view(client, db, team, bob_headers, bob, info) == _RVM_SEEN


async def test_a_hidden_lone_parts_runs_come_back_when_it_joins_the_graph_on_a_robot(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    """A part out of the graph put on a robot in the graph joins the graph: so do its runs."""
    team = await _team(client, alice_headers, bob_headers)
    bob = uuid.UUID(team.bob["id"])
    part = await _lone(db, team, "Spare servo")
    info = await _rvm_part_run(db, app, team, part)
    await _set(client, team, alice_headers, part, False)
    robot = (await _onboard(db, team, in_graph=True)).robot.id
    assert await _view(client, db, team, bob_headers, bob, info) == _RVM_UNKNOWN

    await _rvm_attach(client, team, alice_headers, robot, part)

    assert await _view(client, db, team, bob_headers, bob, info) == _RVM_SEEN


async def test_a_run_of_a_robot_and_a_part_now_on_it_moves_with_the_robot(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    """A rootless run recorded a robot and a lone part, which was then put on that robot. The
    two roots now move together, so neither holds the run back when the robot is added."""
    team = await _team(client, alice_headers, bob_headers)
    bob = uuid.UUID(team.bob["id"])
    part = await _lone(db, team, "Spare servo")
    robot = (await _onboard(db, team, in_graph=True)).robot.id
    info = await _recorded(
        db, app, team, RunSubject(kind="parts", part_ids=[part]), roots=(robot, part)
    )
    await _rvm_attach(client, team, alice_headers, robot, part)

    await _set(client, team, alice_headers, robot, False)
    assert await _view(client, db, team, bob_headers, bob, info) == _RVM_UNKNOWN
    await _set(client, team, alice_headers, robot, True)
    assert await _view(client, db, team, bob_headers, bob, info) == _RVM_SEEN


async def test_a_rootless_run_of_more_than_64_roots_moves_with_every_root(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    """The 65th root of a rootless run is kept, so the run still moves with it."""
    team = await _team(client, alice_headers, bob_headers)
    bob = uuid.UUID(team.bob["id"])
    last = await _lone(db, team, "The last board")
    others = [uuid.uuid4() for _ in range(64)]
    subject = RunSubject(kind="parts", part_ids=[*others, last])
    info = await _recorded(db, app, team, subject, roots=(*others, last))
    (row,) = await _fresh(db, [info.id])
    assert len(row.attrs["subject_roots"]) == 65

    await _set(client, team, alice_headers, last, False)
    assert await _view(client, db, team, bob_headers, bob, info) == _RVM_UNKNOWN
    assert await _view(client, db, team, alice_headers, team.alice_id, info) == _RVM_SEEN
    # a run saved while that root is out of the graph takes its flags
    saved_hidden = await _recorded(db, app, team, subject, roots=(*others, last))
    (row,) = await _fresh(db, [saved_hidden.id])
    assert (row.attrs.get("in_graph"), row.attrs.get("onboarded_by")) == (
        False,
        str(team.alice_id),
    )
    await _set(client, team, alice_headers, last, True)
    assert await _view(client, db, team, bob_headers, bob, info) == _RVM_SEEN
    assert await _view(client, db, team, bob_headers, bob, saved_hidden) == _RVM_SEEN
