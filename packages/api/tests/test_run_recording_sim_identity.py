"""SOLUSDEV-330 P9 live record item 10 — a test's recording of a simulator session.

`bench.run_test` records its session (simulation.md section 8a step 12); a run id is null only with
no recorder or a session already recording. A simulator session that adopted a robot streams
simulator devices (`p9_arm/fake_arm/servo_1_joint_1`), never the robot's accepted hardware refs,
so the robot snapshot's identity check refused it (`404 not_found`, the live API log's
`sim test recording refused ... code=not_found`). Its identity is its mapping: the parts it
resolved are the robot's own. A simulator session that resolved a part of another robot is still
refused.
"""
# ruff: noqa: F401, F811 — the first file's fixtures are imported into this namespace for pytest

from __future__ import annotations

import uuid
from dataclasses import replace

import pytest
from fastapi import FastAPI
from fixtures.fake_arm import FakeArm
from httpx import AsyncClient
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.edges import write_edge
from solus_api.graph.packet import TelemetryPacket
from solus_api.hardware.topology import MARKER, MEMBERSHIP
from solus_api.livebench.runs.models import SimRunInfo
from solus_api.livebench.sessions import BenchSessionOut
from solus_api.models import Domain, GraphEntity, User, utcnow
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_router import TapConn
from test_hardware_router import _hw_project
from test_run_recording_service import _refusal, _robot_session, _RrsRig, _session, rig
from test_run_subject import _arm, _hide, _lone_part, _rs_bench

_RRSI_JOINT = "p9_arm/fake_arm/servo_1_joint_1"
_RRSI_OTHER_JOINT = "p9_arm/rover/wheel_joint"


async def _rrsi_sim_session(rig: _RrsRig, arm: FakeArm) -> BenchSessionOut:
    """A simulator session that adopted the robot (no subject, the robot as its root)."""
    conn = TapConn()

    async def opener() -> TapConn:
        return conn

    record = await rig.manager.start(
        rig.project, mode="sim", provider="gazebo", label="Gazebo p9_arm/fake_arm",
        open_conn=opener, device=None, robot_entity_id=arm.robot,
        owner_user_id=rig.alice.id, evaluate=False, subject=None, started_via="sol",
    )  # fmt: skip
    rig.conns[record.id] = conn
    return record


async def _rrsi_stream(rig: _RrsRig, session_id: object, part: object) -> None:
    rig.resolver.known[_RRSI_JOINT] = part  # type: ignore[assignment]
    packet = TelemetryPacket(
        device_id=_RRSI_JOINT, timestamp=utcnow(),
        values={"servo_1_joint_1.position": 0.4}, units={"servo_1_joint_1.position": "rad"},
    )  # fmt: skip
    await rig.conns[session_id].tap(packet)  # type: ignore[index]


async def test_a_sim_session_of_the_robot_records_as_that_robot(
    rig: _RrsRig, db: AsyncSession
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _rrsi_sim_session(rig, arm)
    await _rrsi_stream(rig, bench.id, arm.parts[0])

    started = await rig.start([bench.id], origin="sim", sim=SimRunInfo(provider="gazebo"))

    assert started.origin == "sim" and started.status == "running"
    assert started.robot_id == arm.robot


async def test_a_sim_session_that_resolved_another_robots_part_is_still_refused(
    rig: _RrsRig, db: AsyncSession
) -> None:
    arm = await _arm(db, rig.project)
    stranger = await _lone_part(db, rig.project, ref="usb:LONE-BOARD-0003")
    bench = await _rrsi_sim_session(rig, arm)
    await _rrsi_stream(rig, bench.id, stranger.id)

    with pytest.raises(APIError) as caught:
        await rig.start([bench.id], origin="sim", sim=SimRunInfo(provider="gazebo"))
    assert (caught.value.status_code, caught.value.code) == (404, "not_found")


# ── security review of 12e56b30 (M1, M2 and the missing cases) ──────────────────────────────


async def _rrsi_sim(
    rig: _RrsRig, root: uuid.UUID | None, owner: User | None = None
) -> BenchSessionOut:
    """A simulator session adopting `root` (or none), opened by `owner` (Alice by default)."""
    conn = TapConn()

    async def opener() -> TapConn:
        return conn

    record = await rig.manager.start(
        rig.project, mode="sim", provider="gazebo", label="Gazebo world",
        open_conn=opener, device=None, robot_entity_id=root,
        owner_user_id=(owner or rig.alice).id, evaluate=False, subject=None, started_via="sol",
    )  # fmt: skip
    rig.conns[record.id] = conn
    return record


async def _rrsi_joint(rig: _RrsRig, session_id: uuid.UUID, joint: str, part: uuid.UUID) -> None:
    """One simulator packet whose joint resolves to `part` from now on."""
    rig.resolver.known[joint] = part
    packet = TelemetryPacket(
        device_id=joint, timestamp=utcnow(), values={"joint.position": 0.1},
        units={"joint.position": "rad"},
    )  # fmt: skip
    await rig.conns[session_id].tap(packet)  # type: ignore[index]


async def _rrsi_rover(db: AsyncSession, project: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    """A second robot of the project with one part of its own: (robot, part)."""
    rover = GraphEntity(
        project_id=project, kind=kinds.PHYSICAL_ROBOT, domain=Domain.PROJECT, origin="manual",
        name="rover", external_ref="usb:ROVER-0001",
    )  # fmt: skip
    wheel = GraphEntity(
        project_id=project, kind=kinds.PART, domain=Domain.ELECTRICAL, origin="manual",
        name="wheel", external_ref="usb:ROVER-0001#1",
    )  # fmt: skip
    db.add_all([rover, wheel])
    await db.flush()
    await write_edge(
        db, project_id=project, src_id=rover.id, dst_id=wheel.id, relation_type=MEMBERSHIP,
        origin="manual", confidence=1.0, evidence=[], created_by=None,
        attrs={"managed_by": MARKER, "robot_id": str(rover.id)}, managed_by=MARKER,
    )  # fmt: skip
    await db.commit()
    return rover.id, wheel.id


async def test_a_recording_of_simulator_sessions_only_is_a_sim_run_whatever_the_caller_said(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """M1: `POST /runs`, `bench.record` and the routine service name no origin (`live`)."""
    arm = await _arm(db, rig.project)
    bench = await _rrsi_sim(rig, arm.robot)
    await _rrsi_joint(rig, bench.id, _RRSI_JOINT, arm.parts[0])

    started = await rig.start([bench.id], robot_id=arm.robot)

    assert (started.origin, started.robot_id) == ("sim", arm.robot)
    assert started.subject is not None and started.subject.source == "sim_session"


async def test_a_simulator_session_never_carries_an_unrelated_real_board_into_the_robots_run(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """M2: every real session of a robot's run passes the robot's identity check itself; a
    simulator session of the robot vouches only for itself."""
    arm = await _arm(db, rig.project)
    sim = await _rrsi_sim(rig, arm.robot)
    await _rrsi_joint(rig, sim.id, _RRSI_JOINT, arm.parts[0])
    stray = await _session(rig, None, provider="serial", device={"device_ref": "usb:ELSEWHERE"})

    for order in ([sim.id, stray.id], [stray.id, sim.id]):
        assert await _refusal(rig.start(order, robot_id=arm.robot)) == (404, "not_found")
    assert rig.captures.active == {}

    # the robot's own hardware beside its simulator session: recorded, and a live run
    real = await _robot_session(rig, arm)
    both = await rig.start([sim.id, real.id], robot_id=arm.robot)
    assert (both.origin, both.robot_id) == ("live", arm.robot)


async def test_a_member_who_did_not_onboard_hidden_hardware_never_records_it_through_a_sim(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """Decision 17: hardware out of the graph is its onboarder's alone, on every read path."""
    arm = await _arm(db, rig.project)
    await _hide(db, rig.alice.id, arm.robot, *arm.parts)
    bobs = await _rrsi_sim(rig, arm.robot, owner=rig.bob)
    await _rrsi_joint(rig, bobs.id, _RRSI_JOINT, arm.parts[0])
    alices = await _rrsi_sim(rig, arm.robot)
    await _rrsi_joint(rig, alices.id, _RRSI_JOINT, arm.parts[0])
    as_bob = rig.actor(rig.bob)

    assert await _refusal(rig.start([bobs.id], actor=as_bob)) == (404, "not_found")
    named = rig.start([bobs.id], actor=as_bob, robot_id=arm.robot)
    assert await _refusal(named) == (404, "not_found")
    assert await _refusal(rig.start([alices.id], actor=as_bob)) == (404, "not_found")
    assert rig.captures.active == {}
    assert (await rig.start([alices.id])).robot_id == arm.robot  # its onboarder records it


async def test_a_simulator_session_that_resolved_nothing_is_not_the_robot(
    rig: _RrsRig, db: AsyncSession
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _rrsi_sim(rig, arm.robot)
    assert bench.part_ids == []

    assert await _refusal(rig.start([bench.id])) == (404, "not_found")
    assert await _refusal(rig.start([bench.id], robot_id=arm.robot)) == (404, "not_found")


async def test_a_simulator_session_whose_parts_span_two_robots_is_neither(
    rig: _RrsRig, db: AsyncSession
) -> None:
    arm = await _arm(db, rig.project)
    rover, wheel = await _rrsi_rover(db, rig.project)
    bench = await _rrsi_sim(rig, None)
    await _rrsi_joint(rig, bench.id, _RRSI_JOINT, arm.parts[0])
    await _rrsi_joint(rig, bench.id, _RRSI_OTHER_JOINT, wheel)

    for robot in (arm.robot, rover):
        assert await _refusal(rig.start([bench.id], robot_id=robot)) == (404, "not_found")
    assert rig.captures.active == {}


async def test_a_simulator_session_of_another_project_is_not_found(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, bob_headers: dict[str, str]
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _rrsi_sim(rig, arm.robot)
    await _rrsi_joint(rig, bench.id, _RRSI_JOINT, arm.parts[0])
    elsewhere = uuid.UUID((await _hw_project(client, bob_headers))[0])
    theirs = replace(rig.actor(rig.bob), project_id=elsewhere)

    refused = rig.start([bench.id], actor=theirs, robot_id=arm.robot)
    assert await _refusal(refused) == (404, "not_found")
    assert rig.captures.active == {}


async def test_the_runs_route_stores_a_simulator_only_recording_as_a_sim_run(
    rig: _RrsRig,
    db: AsyncSession,
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    arm = await _arm(db, rig.project)
    bench = _rs_bench(
        mode="sim", provider="gazebo", robot_entity_id=arm.robot,
        part_ids=[arm.parts[0]], device_ids=[_RRSI_JOINT],
    )  # fmt: skip
    monkeypatch.setattr(app.state.bench_sessions, "get", lambda p, s: bench)
    monkeypatch.setattr(app.state.bench_sessions, "owner_of", lambda p, s: rig.alice.id)
    url = f"/api/v1/projects/{rig.project}/bench/runs"
    try:
        body = {"session_ids": [str(bench.id)], "name": "Simulated sweep"}
        answer = await client.post(url, headers=alice_headers, json=body)
        assert answer.status_code == 201, answer.text
        assert answer.json()["data"]["origin"] == "sim"
        stored = await db.get(GraphEntity, uuid.UUID(answer.json()["data"]["id"]))
        assert stored is not None and stored.attrs["summary"]["origin"] == "sim"
    finally:
        await app.state.bench_runs.aclose()
