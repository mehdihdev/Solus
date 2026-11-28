"""SOLUSDEV-330 P1-07 — `GET /bench/sessions/{session_id}/checks` (docs/api/bench-sessions.md §8):
what a session's evaluator could and could not check, per part, as the caller may see it.

Read only, any member. The session follows the hardware it listens to (§6): a session or a part
another member keeps out of the graph is not the caller's to read.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from conftest import BOB, add_member, create_project, create_team, me
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph import kinds
from solus_api.graph.read_scope import visibility_attrs
from solus_api.livebench.findings.session_check_types import (
    CheckChannel,
    CheckReference,
    PartCheck,
    SessionChecks,
    UnmetNeed,
)
from solus_api.livebench.sessions import SessionManager
from solus_api.models import Domain, GraphEntity
from test_bench_router import TapConn

ASSESSED = datetime(2026, 11, 17, 9, tzinfo=UTC)


async def _open_tap() -> TapConn:
    return TapConn()


async def _checks_project(client: AsyncClient, headers: dict[str, str]) -> tuple[str, str, str]:
    """(the caller's user id, their team, a project of it)."""
    user = await me(client, headers)
    team = await create_team(client, headers)
    project = await create_project(client, headers, team["id"])
    return user["id"], team["id"], project["id"]


async def _checks_entity(
    app: FastAPI, project: str, kind: str, name: str, **attrs: Any
) -> uuid.UUID:
    async with app.state.sessionmaker() as db:
        entity = GraphEntity(
            project_id=uuid.UUID(project),
            kind=kind,
            domain=Domain.PROJECT if kind == kinds.PHYSICAL_ROBOT else Domain.ELECTRICAL,
            origin="manual",
            name=name,
            attrs=attrs,
        )
        db.add(entity)
        await db.commit()
        return entity.id


async def _checks_session(app: FastAPI, project: str, root: uuid.UUID, owner: str) -> uuid.UUID:
    """A real session of `root` that `owner` started; nothing judges it here."""
    manager: SessionManager = app.state.bench_sessions
    record = await manager.start(
        uuid.UUID(project),
        mode="real",
        provider="robot",
        label="arm",
        open_conn=_open_tap,
        robot_entity_id=root,
        owner_user_id=uuid.UUID(owner),
        evaluate=False,
    )
    return record.id


async def _checks_get(
    client: AsyncClient, headers: dict[str, str] | None, project: str, session_id: uuid.UUID
) -> Any:
    url = f"/api/v1/projects/{project}/bench/sessions/{session_id}/checks"
    return await client.get(url, headers=headers or {})


async def test_checks_are_empty_before_an_assessment_and_the_stored_ones_after(
    client: AsyncClient, alice_headers: dict[str, str], app: FastAPI
) -> None:
    owner, _, project = await _checks_project(client, alice_headers)
    robot = await _checks_entity(app, project, kinds.PHYSICAL_ROBOT, "arm")
    part = await _checks_entity(app, project, kinds.PART, "servo")
    session_id = await _checks_session(app, project, robot, owner)

    before = await _checks_get(client, alice_headers, project, session_id)

    assert before.status_code == 200, before.text
    assert before.json()["data"] == {
        "session_id": str(session_id),
        "parts": [],
        "assessed_at": None,
        "truncated": False,
    }

    stored = SessionChecks(
        session_id=session_id,
        parts=[
            PartCheck(
                part_id=part,
                root_id=robot,
                channels=[CheckChannel(name="servo.current", unit="A")],
                references=[
                    CheckReference(
                        channel="servo.current",
                        quantity="current",
                        slot="limit",
                        source="config",
                        judged=True,
                    ),
                    CheckReference(channel="a0", slot="rate", source="measured"),
                ],
                unmet=[
                    UnmetNeed(
                        rule_id="rail_sag_correlated",
                        kind="channel",
                        name="voltage",
                        text="voltage channel",
                    )
                ],
            )
        ],
        assessed_at=ASSESSED,
    )
    app.state.bench_sessions.note_checks(uuid.UUID(project), session_id, stored)

    after = await _checks_get(client, alice_headers, project, session_id)

    assert after.status_code == 200, after.text
    assert after.json()["data"] == stored.model_dump(mode="json")
    assert SessionChecks.model_validate(after.json()["data"]) == stored
    # every reference says whether a rule compares the reading with it (SOLUSDEV-330 P2, S2)
    listed = after.json()["data"]["parts"][0]["references"]
    assert [(ref["channel"], ref["judged"]) for ref in listed] == [
        ("servo.current", True),
        ("a0", False),
    ]


async def test_a_part_hidden_from_the_caller_is_left_out(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str], app: FastAPI
) -> None:
    """A teammate reads a session whose root they may see, without the part its owner keeps out
    of the graph; the owner reads both."""
    owner, team, project = await _checks_project(client, alice_headers)
    await me(client, bob_headers)
    await add_member(client, alice_headers, bob_headers, BOB, team)
    robot = await _checks_entity(app, project, kinds.PHYSICAL_ROBOT, "arm")
    shown = await _checks_entity(app, project, kinds.PART, "servo")
    kept_out = visibility_attrs(in_graph=False, onboarded_by=uuid.UUID(owner))
    hidden = await _checks_entity(app, project, kinds.PART, "prototype", **kept_out)
    session_id = await _checks_session(app, project, robot, owner)
    stored = SessionChecks(
        session_id=session_id,
        parts=[PartCheck(part_id=shown, root_id=robot), PartCheck(part_id=hidden, root_id=robot)],
        assessed_at=ASSESSED,
    )
    app.state.bench_sessions.note_checks(uuid.UUID(project), session_id, stored)

    theirs = await _checks_get(client, bob_headers, project, session_id)
    hers = await _checks_get(client, alice_headers, project, session_id)

    assert theirs.status_code == 200, theirs.text
    assert [part["part_id"] for part in theirs.json()["data"]["parts"]] == [str(shown)]
    assert str(hidden) not in theirs.text and "prototype" not in theirs.text
    assert [part["part_id"] for part in hers.json()["data"]["parts"]] == [str(shown), str(hidden)]


async def test_a_session_hidden_from_a_teammate_is_not_found(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str], app: FastAPI
) -> None:
    """A session of a robot its onboarder keeps out of the graph is the owner's alone: a
    teammate gets the answer an unknown session gets."""
    owner, team, project = await _checks_project(client, alice_headers)
    await me(client, bob_headers)
    await add_member(client, alice_headers, bob_headers, BOB, team)
    kept_out = visibility_attrs(in_graph=False, onboarded_by=uuid.UUID(owner))
    robot = await _checks_entity(app, project, kinds.PHYSICAL_ROBOT, "prototype arm", **kept_out)
    session_id = await _checks_session(app, project, robot, owner)
    stored = SessionChecks(session_id=session_id, parts=[PartCheck(part_id=robot, root_id=robot)])
    app.state.bench_sessions.note_checks(uuid.UUID(project), session_id, stored)

    theirs = await _checks_get(client, bob_headers, project, session_id)
    unknown = await _checks_get(client, bob_headers, project, uuid.uuid4())
    hers = await _checks_get(client, alice_headers, project, session_id)

    assert (theirs.status_code, unknown.status_code) == (404, 404)
    assert theirs.json()["error"] == unknown.json()["error"]
    assert theirs.json()["error"]["code"] == "not_found"
    assert str(robot) not in theirs.text
    assert hers.status_code == 200 and len(hers.json()["data"]["parts"]) == 1


async def test_another_teams_project_and_no_token_learn_nothing(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str], app: FastAPI
) -> None:
    """Cross-tenant: a member of another team cannot read the session through Alice's project
    (404) nor through their own (404, the session is not theirs); no token is 401."""
    owner, _, project = await _checks_project(client, alice_headers)
    _, _, bobs_project = await _checks_project(client, bob_headers)
    robot = await _checks_entity(app, project, kinds.PHYSICAL_ROBOT, "arm")
    session_id = await _checks_session(app, project, robot, owner)

    through_hers = await _checks_get(client, bob_headers, project, session_id)
    through_his = await _checks_get(client, bob_headers, bobs_project, session_id)
    anonymous = await _checks_get(client, None, project, session_id)

    assert (through_hers.status_code, through_his.status_code) == (404, 404)
    assert anonymous.status_code == 401
    for refused in (through_hers, through_his, anonymous):
        assert str(robot) not in refused.text
