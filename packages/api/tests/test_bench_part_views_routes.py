"""SOLUSDEV-330 P2-04: `GET /bench/part-views` (docs/api/bench-sessions.md section 13) through
the app: who may read it, and what a teammate may not learn from it.

The add menu, the picker and the windows read this route and nothing else, so what it hides
is what the bench hides: hardware its onboarder keeps out of the graph, the robot of such
hardware, the owner's device memory and a session the caller may not see. Every request goes
through the app, so the read scope is the one `ProjectCtx` binds.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from conftest import BOB, add_member, create_project, create_team, me
from fastapi import FastAPI
from fixtures.fake_arm import DEVICE_REF, PART_NAMES, ROBOT_NAME, FakeArm, seed_fake_arm
from httpx import AsyncClient, Response
from solus_api.connectors import runtime as connector_runtime
from solus_api.connectors.registry import ConnectorRegistry
from solus_api.graph import kinds
from solus_api.graph.edges import write_edge
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.read_scope import visibility_attrs
from solus_api.hardware.config import part_ref
from solus_api.livebench.bench_part_view_types import MAX_VIEW_ROOTS, PartViewsOut
from solus_api.livebench.findings.session_check_types import (
    CheckChannel,
    PartCheck,
    SessionChecks,
)
from solus_api.livebench.sessions import SessionManager
from solus_api.models import Domain, GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_router import TapConn

_BPV_LONE_NAME = "prototype board"
_BPV_LONE_REF = "usb:LONE-0001"
_BPV_HIDDEN_ROBOT = "secret rover"
_BPV_CAD_REF = "doc:element:root/bracket"
_BPV_SEEN = "2026-11-04T09:00:00+00:00"
_BPV_T0 = datetime(2026, 11, 1, 9, tzinfo=UTC)


class _BpvTeam:
    """Alice (the onboarder) and Bob (a teammate) in one project, with the seeded hardware:
    the arm in the graph, Alice's lone part kept out of it, and a connector's part that her
    hidden robot holds."""

    def __init__(self, project: str, alice: str, bob: str) -> None:
        self.project, self.alice, self.bob = uuid.UUID(project), uuid.UUID(alice), uuid.UUID(bob)
        self.arm: FakeArm
        self.lone: uuid.UUID
        self.hidden_robot: uuid.UUID
        self.cad: uuid.UUID

    @property
    def url(self) -> str:
        return f"/api/v1/projects/{self.project}/bench/part-views"


async def _bpv_api_entity(
    db: AsyncSession, project: uuid.UUID, name: str, *, kind: str = kinds.PART, **fields: Any
) -> uuid.UUID:
    """One hardware entity: a manual electrical part (a robot is the project's) unless
    `fields` say otherwise."""
    stated: dict[str, Any] = {
        "domain": Domain.PROJECT if kind == kinds.PHYSICAL_ROBOT else Domain.ELECTRICAL,
        "origin": "manual",
        "attrs": {},
        **fields,
    }
    entity = GraphEntity(project_id=project, kind=kind, name=name, **stated)
    db.add(entity)
    await db.flush()
    return entity.id


async def _bpv_api_age(db: AsyncSession, *ids: uuid.UUID) -> None:
    """Make `ids` one minute apart, oldest first: the order the rows come in. Commits."""
    for minute, entity_id in enumerate(ids):
        row = await db.get(GraphEntity, entity_id)
        assert row is not None
        row.created_at = _BPV_T0 + timedelta(minutes=minute)
    await db.commit()


async def _bpv_api_team(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    *,
    role: str = "member",
) -> _BpvTeam:
    alice, bob = await me(client, alice_headers), await me(client, bob_headers)
    team = await create_team(client, alice_headers)
    project = await create_project(client, alice_headers, team["id"])
    await add_member(client, alice_headers, bob_headers, BOB, team["id"], role=role)
    seeded = _BpvTeam(project["id"], alice["id"], bob["id"])
    kept_out = visibility_attrs(in_graph=False, onboarded_by=seeded.alice)
    seeded.arm = await seed_fake_arm(db, seeded.project, user_id=None)
    seeded.lone = await _bpv_api_entity(
        db,
        seeded.project,
        _BPV_LONE_NAME,
        external_ref=_BPV_LONE_REF,
        attrs={"device_ref": _BPV_LONE_REF, **kept_out},
    )
    seeded.hidden_robot = await _bpv_api_entity(
        db, seeded.project, _BPV_HIDDEN_ROBOT, kind=kinds.PHYSICAL_ROBOT, attrs=dict(kept_out)
    )
    seeded.cad = await _bpv_api_entity(
        db,
        seeded.project,
        "bracket",
        origin="connector",
        domain=Domain.MECHANICAL,
        external_ref=_BPV_CAD_REF,
    )
    await write_edge(
        db,
        project_id=seeded.project,
        src_id=seeded.hidden_robot,
        dst_id=seeded.cad,
        relation_type="contains",
        origin="manual",
        confidence=1.0,
        evidence=[],
        created_by=None,
    )
    await _bpv_api_age(
        db, seeded.arm.robot, *seeded.arm.parts, seeded.lone, seeded.hidden_robot, seeded.cad
    )
    return seeded


async def _bpv_api_get(
    client: AsyncClient, url: str, headers: dict[str, str] | None, *roots: uuid.UUID | str
) -> Response:
    return await client.get(
        url, headers=headers or {}, params={"root_id": [str(root) for root in roots]}
    )


async def _bpv_api_rows(
    client: AsyncClient, url: str, headers: dict[str, str], *roots: uuid.UUID
) -> dict[str, dict[str, Any]]:
    """One member's rows, by entity id; the body validates as the frozen shape."""
    answered = await _bpv_api_get(client, url, headers, *roots)
    assert answered.status_code == 200, answered.text
    body = answered.json()
    assert list(body) == ["data"]
    PartViewsOut.model_validate(body["data"])
    return {row["entity_id"]: row for row in body["data"]["parts"]}


async def _bpv_api_session(
    app: FastAPI, team: _BpvTeam, root: uuid.UUID, *devices: str
) -> uuid.UUID:
    """Alice's real session started on `root`, after one packet of each of `devices` resolved."""
    manager: SessionManager = app.state.bench_sessions
    conn = TapConn()

    async def open_conn() -> TapConn:
        return conn

    record = await manager.start(
        team.project,
        mode="real",
        provider="robot",
        label="bench",
        open_conn=open_conn,
        robot_entity_id=root,
        owner_user_id=team.alice,
        evaluate=False,
    )
    now = datetime.now(UTC)
    for device in devices:
        await conn.tap(TelemetryPacket(device_id=device, timestamp=now, values={"position": 1.0}))
    return record.id


async def _bpv_api_machine(db: AsyncSession, team: _BpvTeam, *devices: dict[str, Any]) -> None:
    """Alice's machine in the project, remembering `devices`."""
    db.add(
        GraphEntity(
            project_id=team.project,
            kind=kinds.MACHINE,
            domain=Domain.RUNTIME,
            origin="system",
            name="laptop",
            canonical_key=f"machine:{team.alice}",
            attrs={"owner_user_id": str(team.alice), "devices": list(devices), "dismissed": {}},
        )
    )
    await db.commit()


async def test_no_token_is_401_and_another_teams_member_gets_404(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """Cross-team isolation: Bob, on another team, cannot read Alice's project through the
    route, and his own project lists none of her hardware, whatever `root_id` he sends."""
    alice = await me(client, alice_headers)
    team = await create_team(client, alice_headers)
    project = await create_project(client, alice_headers, team["id"])
    hers = _BpvTeam(project["id"], alice["id"], alice["id"])
    arm = await seed_fake_arm(db, hers.project, user_id=None)
    await _bpv_api_age(db, arm.robot, *arm.parts)
    await me(client, bob_headers)
    bobs_team = await create_team(client, bob_headers, "Other team")
    bobs_project = await create_project(client, bob_headers, bobs_team["id"])
    his_url = f"/api/v1/projects/{bobs_project['id']}/bench/part-views"

    anonymous = await _bpv_api_get(client, hers.url, None)
    through_hers = await _bpv_api_get(client, hers.url, bob_headers)
    through_his = await _bpv_api_get(client, his_url, bob_headers, arm.robot, arm.parts[0])
    mine = await _bpv_api_rows(client, hers.url, alice_headers)

    assert anonymous.status_code == 401
    assert through_hers.status_code == 404
    assert through_hers.json()["error"]["code"] == "not_found"
    assert through_his.status_code == 200
    assert through_his.json()["data"] == {"parts": [], "complete": True}
    for refused in (anonymous, through_hers, through_his):
        assert str(arm.robot) not in refused.text and ROBOT_NAME not in refused.text
    assert list(mine) == [str(part) for part in arm.parts]


async def test_the_menu_hides_hidden_hardware_from_teammates(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """The menu, the picker and the windows read this route and nothing else. A teammate of the
    lone part's onboarder gets no row for it, with and without `root_id=<its id>`, and no row
    names it; the onboarder gets it. A viewer reads the route like any member."""
    team = await _bpv_api_team(client, db, alice_headers, bob_headers, role="viewer")

    theirs = await _bpv_api_get(client, team.url, bob_headers)
    asked = await _bpv_api_get(client, team.url, bob_headers, team.lone)
    hers = await _bpv_api_rows(client, team.url, alice_headers)
    hers_asked = await _bpv_api_rows(client, team.url, alice_headers, team.lone)

    assert (theirs.status_code, asked.status_code) == (200, 200)
    shown = [row["entity_id"] for row in theirs.json()["data"]["parts"]]
    assert shown == [*(str(part) for part in team.arm.parts), str(team.cad)]
    assert asked.json()["data"] == {"parts": [], "complete": True}
    for told in (theirs.text, asked.text):
        assert str(team.lone) not in told and _BPV_LONE_NAME not in told
        assert _BPV_LONE_REF not in told
    assert hers[str(team.lone)]["name"] == _BPV_LONE_NAME
    assert hers[str(team.lone)]["in_graph"] is False
    assert list(hers_asked) == [str(team.lone)]


async def test_a_visible_part_of_a_hidden_robot_names_no_robot(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """A connector's part is always in the graph. Held by a robot its onboarder keeps out, it
    reads as a part of no robot for a teammate: no robot id, no name, no flag, and the robot
    is no root to ask by. Its onboarder reads the robot."""
    team = await _bpv_api_team(client, db, alice_headers, bob_headers)

    theirs = await _bpv_api_rows(client, team.url, bob_headers)
    by_robot = await _bpv_api_get(client, team.url, bob_headers, team.hidden_robot)
    hers = await _bpv_api_rows(client, team.url, alice_headers)
    hers_by_robot = await _bpv_api_rows(client, team.url, alice_headers, team.hidden_robot)

    row = theirs[str(team.cad)]
    assert (row["root_id"], row["robot_id"], row["robot_name"], row["robot_in_graph"]) == (
        str(team.cad),
        None,
        None,
        None,
    )
    assert by_robot.json()["data"] == {"parts": [], "complete": True}
    listed = await _bpv_api_get(client, team.url, bob_headers)
    for told in (listed.text, by_robot.text):
        assert str(team.hidden_robot) not in told and _BPV_HIDDEN_ROBOT not in told
    mine = hers[str(team.cad)]
    assert (mine["root_id"], mine["robot_name"], mine["robot_in_graph"]) == (
        str(team.hidden_robot),
        _BPV_HIDDEN_ROBOT,
        False,
    )
    assert list(hers_by_robot) == [str(team.cad)]


async def test_a_teammates_status_never_says_identifying_or_last_seen(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """The device memory is its machine owner's alone: Alice reads her board being identified
    and her lone part last seen; Bob reads the same hardware as not connected."""
    team = await _bpv_api_team(client, db, alice_headers, bob_headers)
    await _bpv_api_machine(
        db,
        team,
        {"device_ref": DEVICE_REF, "last_seen": _BPV_SEEN, "present": True, "state": "inspecting"},
        {"device_ref": _BPV_LONE_REF, "last_seen": _BPV_SEEN, "present": False},
    )

    hers = await _bpv_api_rows(client, team.url, alice_headers)
    theirs = await _bpv_api_rows(client, team.url, bob_headers)

    arm_parts = [str(part) for part in team.arm.parts]
    assert {hers[part]["status"]["kind"] for part in arm_parts} == {"identifying"}
    assert hers[str(team.lone)]["status"] == {
        "kind": "last_seen",
        "at": "2026-11-04T09:00:00Z",
        "session_id": None,
    }
    assert {row["status"]["kind"] for row in theirs.values()} == {"not_connected"}
    assert all(row["status"]["at"] is None for row in theirs.values())


async def test_seventeen_roots_are_refused_and_sixteen_are_read(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _bpv_api_team(client, db, alice_headers, bob_headers)
    many = [uuid.uuid4() for _ in range(MAX_VIEW_ROOTS)]

    too_many = await _bpv_api_get(client, team.url, alice_headers, *many, team.arm.robot)
    at_the_cap = await _bpv_api_rows(client, team.url, alice_headers, *many[1:], team.arm.robot)
    malformed = await _bpv_api_get(client, team.url, alice_headers, "not-a-uuid")

    assert too_many.status_code == 422
    assert too_many.json()["error"]["code"] == "validation_error"
    assert malformed.status_code == 422
    assert list(at_the_cap) == [str(part) for part in team.arm.parts]
    assert {row["robot_name"] for row in at_the_cap.values()} == {ROBOT_NAME}
    assert [row["name"] for row in at_the_cap.values()] == list(PART_NAMES)


async def test_a_session_hidden_from_the_caller_does_not_make_a_part_connected(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """Two sessions of Alice's that Bob may not see. One is on her hidden robot and resolved
    the connector's part it holds. The other is on the arm and also carries her hidden lone
    part, which hides the whole session: it is the only session of the arm's first part. For
    Bob neither part is connected, names a session, has a live channel or a channel the
    session added. Alice reads both connected, with their sessions."""
    team = await _bpv_api_team(client, db, alice_headers, bob_headers)
    part, device = team.arm.parts[0], part_ref(DEVICE_REF, "1")
    on_hidden = await _bpv_api_session(app, team, team.hidden_robot, _BPV_CAD_REF)
    on_arm = await _bpv_api_session(app, team, team.arm.robot, device, _BPV_LONE_REF)
    app.state.bench_sessions.note_checks(
        team.project,
        on_arm,
        SessionChecks(
            session_id=on_arm,
            parts=[
                PartCheck(
                    part_id=part,
                    root_id=team.arm.robot,
                    channels=[CheckChannel(name="servo1.position"), CheckChannel(name="extra")],
                )
            ],
        ),
    )

    theirs = await _bpv_api_rows(client, team.url, bob_headers)
    hers = await _bpv_api_rows(client, team.url, alice_headers)

    nothing = {"kind": "not_connected", "at": None, "session_id": None}
    assert theirs[str(part)]["status"] == nothing and theirs[str(team.cad)]["status"] == nothing
    channels = theirs[str(part)]["channels"]
    assert len(channels) == 5 and all(channel["declared"] for channel in channels)
    assert not any(channel["live"] for channel in channels)
    told = (await _bpv_api_get(client, team.url, bob_headers)).text
    assert str(on_arm) not in told and str(on_hidden) not in told and "extra" not in told
    assert hers[str(part)]["status"] == {**nothing, "kind": "connected", "session_id": str(on_arm)}
    assert hers[str(team.cad)]["status"]["session_id"] == str(on_hidden)
    assert hers[str(team.lone)]["status"]["session_id"] == str(on_arm)
    live = [channel["name"] for channel in hers[str(part)]["channels"] if channel["live"]]
    assert live == ["servo1.position", "extra"]


async def test_the_route_makes_no_connector_call(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The read is Solus's own state. With every way to a connector made to raise (building one,
    reading its credentials, calling it), the route still answers."""
    team = await _bpv_api_team(client, db, alice_headers, bob_headers)

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the part views must not reach a connector")

    monkeypatch.setattr(ConnectorRegistry, "create", forbidden)
    monkeypatch.setattr(ConnectorRegistry, "create_scoped", forbidden)
    monkeypatch.setattr(connector_runtime, "resolve_credentials", forbidden)
    monkeypatch.setattr(connector_runtime, "call_with_refresh", forbidden)

    rows = await _bpv_api_rows(client, team.url, alice_headers)

    assert list(rows) == [*(str(part) for part in team.arm.parts), str(team.cad), str(team.lone)]
