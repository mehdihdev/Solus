"""SOLUSDEV-330 P1 (docs/api/bench-sessions.md §6 and §7): what a teammate reads of a bench
session through the routes.

Hardware kept out of the graph is its onboarder's alone on every read path, and so is a device a
real session streams that resolves to no entity. The session record a teammate may see leaves
that device out, as the device reads and the stream do; and a teammate's `POST /bench/sessions`
on hardware hidden from them is the `404` of an unknown subject, with nothing opened.

Every request here goes through the app: the viewer's read scope is the one the route binds.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from fixtures.fake_arm import PART_NAMES, ROBOT_NAME, seed_fake_arm
from httpx import AsyncClient
from solus_api.agent.interfaces import TelemetryWindowSummary
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.read_scope import visibility_attrs
from solus_api.hardware.topology import endpoint_id
from solus_api.livebench.sessions import SessionManager
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_robot_provider import _RobotLocal
from test_bench_router import TapConn
from test_bench_session_service import _svc_lone_part
from test_hardware_detect import DEVICE_REF
from test_in_graph import _onboard, _team
from test_session_link_brains import _TLB_HOST, _tlb_host

_BSV_RAW = "raw-x"
_BSV_LONE_NAME = "lone board"


async def _bsv_reads(
    client: AsyncClient, bench: str, session_id: str, headers: dict[str, str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """One member's reads of a session: its row in the list and its detail, then the project's
    observed devices."""
    listed = await client.get(f"{bench}/sessions", headers=headers)
    detail = await client.get(f"{bench}/sessions/{session_id}", headers=headers)
    devices = await client.get(f"{bench}/telemetry-devices", headers=headers)
    assert (listed.status_code, detail.status_code, devices.status_code) == (200, 200, 200)
    (row,) = [found for found in listed.json()["data"] if found["id"] == session_id]
    return [row, detail.json()["data"]], devices.json()["data"]["device_ids"]


async def _bsv_onboarded_session(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    team: Any,
    robot_id: Any,
    *,
    kept: int = 64,
    facts: dict[str, Any] | None = None,
) -> tuple[SessionManager, TapConn, Any]:
    """Alice's session of a robot as the onboarding paths start one (`started_via="hardware"`,
    the boards it opens, no subject), on a manager that lists `kept` device ids and runs no
    evaluator: the reads are what is tested. `facts` are the connection's device facts."""
    manager = SessionManager(app.state.telemetry_plumbing, device_ids_kept=kept)
    monkeypatch.setattr(app.state, "bench_sessions", manager)
    conn = TapConn()
    conn.device_facts = facts

    async def open_conn() -> TapConn:
        return conn

    record = await manager.start(
        team.project_id,
        mode="real",
        provider="robot",
        label="Robot arm",
        open_conn=open_conn,
        device={"device_ref": DEVICE_REF},
        robot_entity_id=robot_id,
        owner_user_id=team.alice_id,
        started_via="hardware",
        device_refs=[DEVICE_REF],
    )
    return manager, conn, record


@pytest.mark.parametrize("kept", [64, 1], ids=["the record lists the board", "its list is full"])
async def test_a_visible_sessions_unresolved_device_is_left_out_of_a_teammates_record(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    kept: int,
) -> None:
    """Decision 17 on the session record: Alice's session of a robot in the graph also streams
    a board that resolves to no entity. Bob may see the session, but reads neither that board's
    id, nor how many packets were unresolved, nor the window its channels are in; the device
    read hides the same board from him. Alice reads her session whole. The trim is decided by
    rule, not by what the record lists: it holds too when the record's `device_ids` were full
    before the board came (`kept` 1), so the board is not among them."""
    team = await _team(client, alice_headers, bob_headers)
    arm = await _onboard(db, team, in_graph=True)
    manager, conn, record = await _bsv_onboarded_session(
        app, monkeypatch, team, arm.robot.id, kept=kept
    )
    resolved, now = f"{DEVICE_REF}/1", datetime.now(UTC)
    await conn.tap(TelemetryPacket(device_id=resolved, timestamp=now, values={"position": 1.0}))
    await conn.tap(TelemetryPacket(device_id=_BSV_RAW, timestamp=now, values={"raw.amps": 2.0}))
    assert conn.callback is not None
    window = TelemetryWindowSummary(
        window_start=now - timedelta(seconds=1),
        window_end=now,
        summary="2 signal(s)",
        signals={"raw.amps": {"mean": 2.0}, "position": {"mean": 1.0}},
    )
    await conn.callback(window)
    bench, session_id = team.url("bench"), str(record.id)

    try:
        hers, her_devices = await _bsv_reads(client, bench, session_id, alice_headers)
        his, his_devices = await _bsv_reads(client, bench, session_id, bob_headers)
    finally:
        await manager.aclose_all()

    for row in his:
        assert row["device_ids"] == [resolved]
        assert row["counts"] == {"ingested": 1, "unresolved": 0}
        assert row["last_summary"] is None
        assert row["mine"] is False
        assert "raw" not in json.dumps(row)
    for row in hers:
        assert sorted(row["device_ids"]) == sorted([resolved, _BSV_RAW][:kept])
        assert row["counts"] == {"ingested": 1, "unresolved": 1}
        assert row["last_summary"]["signals"]["raw.amps"] == {"mean": 2.0}
        assert row["mine"] is True
    # the record and the device read hide the same board
    assert _BSV_RAW in her_devices and resolved in her_devices
    assert _BSV_RAW not in his_devices and resolved in his_devices


async def test_a_session_an_onboarding_path_opened_states_its_robot_to_whoever_may_see_it(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§3: every session states what it listens to. The onboarding paths state no subject, so
    the record is presented with the robot it was started on, for its opener and a teammate.
    Once another member keeps that robot out of the graph, its name is no longer the opener's
    to read: she still sees her session, with no subject."""
    team = await _team(client, alice_headers, bob_headers)
    arm = await _onboard(db, team, in_graph=True)
    manager, _, record = await _bsv_onboarded_session(app, monkeypatch, team, arm.robot.id)
    bench, session_id = team.url("bench"), str(record.id)
    bob_id = UUID(team.bob["id"])

    try:
        hers, _ = await _bsv_reads(client, bench, session_id, alice_headers)
        his, _ = await _bsv_reads(client, bench, session_id, bob_headers)
        robot = await db.get(GraphEntity, arm.robot.id, populate_existing=True)
        assert robot is not None
        robot.attrs = {**robot.attrs, **visibility_attrs(in_graph=False, onboarded_by=bob_id)}
        await db.commit()
        hers_after, _ = await _bsv_reads(client, bench, session_id, alice_headers)
        his_after, _ = await _bsv_reads(client, bench, session_id, bob_headers)
    finally:
        await manager.aclose_all()

    assert record.subject is None  # the manager's own record states none
    subject: dict[str, Any] = {
        "kind": "robot",
        "root_id": str(arm.robot.id),
        "name": "Private arm",
        "part_ids": [],
        "recording": None,
    }
    for row in (*hers, *his, *his_after):
        assert row["subject"] == subject and row["started_via"] == "hardware"
    for row in hers_after:
        assert row["subject"] is None and row["mine"] is True
        assert "Private arm" not in json.dumps(row)


async def test_a_teammate_reads_no_brain_and_no_host_label_of_a_hidden_brain(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P3 link rows through the routes: Alice keeps her arm's brain out of the graph and a
    reviewed host computer sits above it; her session's row of that board is host-stamped.
    Bob, who may see the session, reads no row of that board in the list and the detail, so no
    `brain_id` and no `label` of it (decision 17, `1d1c0209`); Alice reads both."""
    team = await _team(client, alice_headers, bob_headers)
    arm = await _onboard(db, team, in_graph=True)
    brain = await db.get(GraphEntity, endpoint_id(team.project_id, DEVICE_REF))
    assert brain is not None
    brain.attrs = {**brain.attrs, **visibility_attrs(in_graph=False, onboarded_by=team.alice_id)}
    await _tlb_host(db, team.project_id, [brain.id])
    await db.commit()
    manager, conn, record = await _bsv_onboarded_session(
        app, monkeypatch, team, arm.robot.id, facts={"stamps": {DEVICE_REF: "host"}}
    )
    now = datetime.now(UTC)
    await conn.tap(TelemetryPacket(device_id=f"{DEVICE_REF}/1", timestamp=now, values={"p": 1.0}))
    bench, session_id = team.url("bench"), str(record.id)

    try:
        hers, _ = await _bsv_reads(client, bench, session_id, alice_headers)
        his, _ = await _bsv_reads(client, bench, session_id, bob_headers)
    finally:
        await manager.aclose_all()

    for row in hers:
        assert [(link["brain_id"], link["label"]) for link in row["links"]] == [
            (str(brain.id), _TLB_HOST)
        ]
    assert his
    for row in his:
        assert [link["device_ref"] for link in row["links"]] == []
        assert _TLB_HOST not in json.dumps(row) and str(brain.id) not in json.dumps(row)


async def test_a_teammates_start_of_hidden_hardware_is_404_and_opens_nothing(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    """`POST /bench/sessions` runs under the request's viewer scope: for a robot, a part of it
    and a lone part their onboarder keeps out of the graph, every provider that names hardware
    answers a teammate the `404` of an unknown subject, names nothing and opens nothing. The
    onboarder's own start of the same part opens."""
    team = await _team(client, alice_headers, bob_headers)
    local = app.state.bench_local = _RobotLocal()
    arm = await seed_fake_arm(db, team.project_id, user_id=None)
    lone = await _svc_lone_part(db, team.project_id)
    for entity_id in (arm.robot, *arm.parts, lone):
        row = await db.get(GraphEntity, entity_id)
        assert row is not None
        row.attrs = {
            **row.attrs,
            **visibility_attrs(in_graph=False, onboarded_by=team.alice_id),
        }
    await db.commit()
    url = team.url("bench", "sessions")
    bodies: list[dict[str, Any]] = [
        {"mode": "real", "config": {"provider": "parts", "part_ids": [str(lone)]}},
        {"mode": "real", "config": {"provider": "parts", "part_ids": [str(arm.parts[0])]}},
        {"mode": "real", "config": {"provider": "hardware", "entity_id": str(lone)}},
        {"mode": "real", "config": {"provider": "robot", "robot_entity_id": str(arm.robot)}},
    ]
    secrets = [ROBOT_NAME, PART_NAMES[0], _BSV_LONE_NAME, str(lone), str(arm.robot)]
    secrets.append(str(arm.parts[0]))

    refused = [await client.post(url, json=body, headers=bob_headers) for body in bodies]
    opened_for_bob = list(local.opened)
    active_for_bob = app.state.bench_sessions.list(team.project_id, status="active")
    mine = await client.post(url, json=bodies[0], headers=alice_headers)

    try:
        for response in refused:
            assert response.status_code == 404, response.text
            assert response.json()["error"]["code"] == "not_found"
            assert not [secret for secret in secrets if secret in response.text]
        assert opened_for_bob == [] and active_for_bob == []
        assert mine.status_code == 201, mine.text  # the same body, as the part's onboarder
        assert len(local.opened) == 1
    finally:
        await app.state.bench_sessions.aclose_all()
