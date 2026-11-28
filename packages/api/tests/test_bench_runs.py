"""Run capture uses accepted scope and durable retained artifacts; fixtures never move hardware."""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs.models import RunManifest
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_router import _hw_project, _robot
from test_run_analysis import manifest as _manifest

# `test_run_analysis.manifest` is untyped; type it once here, not at every call.
# ponytail: import it directly again once test_run_analysis types the helper.
manifest: Callable[[], RunManifest] = _manifest


@pytest.mark.asyncio
async def test_capture_sink_receives_session_bound_packets_after_resolution() -> None:
    from solus_api.graph.buffer import InMemoryTelemetryBuffer
    from solus_api.graph.packet import TelemetryPacket
    from solus_api.graph.telemetry import IngestedPacket, TelemetryPlumbing

    project, session, entity = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    plumbing = TelemetryPlumbing(
        InMemoryTelemetryBuffer(), AsyncMock(resolve=AsyncMock(return_value=entity))
    )
    observed: list[IngestedPacket] = []
    plumbing.capture_sink = observed.append
    packet = TelemetryPacket(device_id="fixture", timestamp=datetime.now(UTC), values={"x": 1})
    await plumbing.ingest(project, packet, session_id=session)
    assert observed == [IngestedPacket(project, session, packet, None, entity, None)]


@pytest.mark.asyncio
async def test_import_retains_manifest_and_refuses_other_tenants(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    from solus_api.livebench.runs.router import router
    from solus_api.models import Artifact, User
    from solus_api.services.artifacts import create_artifact
    from sqlalchemy import select

    if not any(getattr(route, "path", "").endswith("/runs/import") for route in app.routes):
        app.include_router(router)
    project, _ = await _hw_project(client, alice_headers)
    robot = await _robot(client, alice_headers, project)
    run = manifest()
    run.robot_id = uuid.UUID(robot["id"])
    # Import cannot invent live graph parts. Empty graph metadata is legal,
    # producing an explicit insufficient-evidence result.
    run.parts = []
    user = await db.scalar(select(User).where(User.email == "alice@example.com"))
    assert user
    artifact = await create_artifact(
        db,
        app.state.artifact_store,
        project_id=uuid.UUID(project),
        created_by=user.id,
        data=run.model_dump_json().encode(),
        media_type="application/json",
        source_tool=None,
        tool_call_id=None,
    )
    await db.commit()
    url = f"/api/v1/projects/{project}/bench/runs"
    body = {
        "robot_id": robot["id"],
        "artifact_id": str(artifact.id),
        "name": "Synthetic baseline",
        "origin": "synthetic",
    }
    assert (await client.post(url + "/import", json=body)).status_code == 401
    assert (await client.post(url + "/import", headers=bob_headers, json=body)).status_code == 404
    result = await client.post(url + "/import", headers=alice_headers, json=body)
    assert result.status_code == 201, result.text
    summary = result.json()["data"]
    assert summary["origin"] == "synthetic"
    assert summary["status"] == "completed"
    saved = await db.get(Artifact, uuid.UUID(summary["artifact_id"]), populate_existing=True)
    assert saved and saved.retained
    detail = await client.get(url + "/" + summary["id"], headers=alice_headers)
    assert detail.status_code == 200
    assert len(detail.json()["data"]["manifest"]["packets"]) == 3
    listing = await client.get(url, headers=alice_headers)
    assert listing.json()["data"]["runs"][0]["id"] == summary["id"]
    found = await client.get(url + "/" + summary["id"] + "/findings", headers=alice_headers)
    assert found.json()["data"]["findings"] == []
    assert found.json()["data"]["evidence_origin"] == "synthetic"
    narrated = await client.post(url + "/" + summary["id"] + "/narrate", headers=alice_headers)
    # only a recorded live session is written up (review S4.3)
    assert (narrated.status_code, narrated.json()["error"]["code"]) == (409, "not_a_session")
    compared = await client.post(
        url + "/compare",
        headers=alice_headers,
        json={"baseline_id": summary["id"], "candidate_id": summary["id"]},
    )
    assert compared.status_code == 200, compared.text
    assert compared.json()["data"]["divergences"] == []
    assert (await client.get(url + "/" + summary["id"], headers=bob_headers)).status_code == 404
    assert (await client.post(url + "/" + summary["id"] + "/stop", headers=alice_headers)).json()[
        "data"
    ]["status"] == "completed"


@pytest.mark.asyncio
async def test_capture_is_bounded_and_session_scoped() -> None:
    from solus_api.graph.packet import TelemetryPacket
    from solus_api.graph.telemetry import IngestedPacket
    from solus_api.livebench.runs.capture import Capture, RunCaptureManager
    from solus_api.livebench.runs.models import MAX_PACKETS, RunSummary

    project, session_id, user, part = (uuid.uuid4() for _ in range(4))
    run = manifest()
    run.packets = []
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=run.robot_id,
        session_id=session_id,
        name="Bounded",
        origin="live",
        status="running",
        started_at=run.started_at,
    )
    capture = Capture(project, user, info, run, 100)
    # the session manager lists no unresolved device of another member: nothing is held back
    sessions = Mock(raw_device_owners=lambda _project: {})
    manager = RunCaptureManager(AsyncMock(), AsyncMock(), sessions)
    manager.active[info.id] = capture
    packet = TelemetryPacket(device_id="fixture", timestamp=datetime.now(UTC), values={"x": 1})
    for where, session in ((uuid.uuid4(), session_id), (project, uuid.uuid4()), (project, None)):
        manager.ingest(IngestedPacket(where, session, packet, None, part, None))
    assert not capture.recorded and not capture.sample.packets()
    for _ in range(MAX_PACKETS + 1):  # P4: past MAX_PACKETS the sample thins and the run goes on
        manager.ingest(IngestedPacket(project, session_id, packet, None, part, None))
    assert capture.recorded == MAX_PACKETS + 1 and 0 < len(capture.sample.packets()) <= MAX_PACKETS
    assert info.status == "running" and info.drop_count == 0


@pytest.mark.asyncio
async def test_capture_checkpoint_restores_interrupted_count(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
) -> None:
    from solus_api.livebench.runs import store
    from solus_api.livebench.runs.models import RunSummary
    from solus_api.livebench.runs.router import router
    from solus_api.models import User
    from sqlalchemy import select

    if not any(getattr(route, "path", "").endswith("/runs/import") for route in app.routes):
        app.include_router(router)
    project, _ = await _hw_project(client, alice_headers)
    robot = await _robot(client, alice_headers, project)
    user = await db.scalar(select(User).where(User.email == "alice@example.com"))
    assert user
    run = manifest()
    run.robot_id = uuid.UUID(robot["id"])
    run.parts = []
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=run.robot_id,
        name="Lost process",
        origin="live",
        status="running",
        started_at=run.started_at,
    )
    record = store.new_record(uuid.UUID(project), info, user.id)
    db.add(record)
    await db.flush()
    await store.save(db, app.state.artifact_store, record, info, run, user.id, final=False)
    from test_run_lost_heartbeat import stale_checkpoint

    await stale_checkpoint(db, info.id)  # its process is gone: no checkpoint for 30 s (T1.2)
    url = f"/api/v1/projects/{project}/bench/runs/{info.id}"
    result = await client.get(url, headers=alice_headers)
    assert result.json()["data"]["summary"]["status"] == "interrupted"
    assert result.json()["data"]["summary"]["packet_count"] == 3
    compared = await client.post(
        f"/api/v1/projects/{project}/bench/runs/compare",
        headers=alice_headers,
        json={"baseline_id": str(info.id), "candidate_id": str(info.id)},
    )
    assert compared.status_code == 200, compared.text
    stopped = await client.post(url + "/stop", headers=alice_headers)
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["data"]["status"] == "interrupted"
    assert stopped.json()["data"]["artifact_id"]
    repeated = await client.post(url + "/stop", headers=alice_headers)
    assert repeated.json()["data"] == stopped.json()["data"]


@pytest.mark.asyncio
async def test_run_route_inputs_and_unknown_scope(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    unverified_headers: dict[str, str],
) -> None:
    from solus_api.livebench.runs.router import router

    if not any(getattr(route, "path", "").endswith("/runs/import") for route in app.routes):
        app.include_router(router)
    project, _ = await _hw_project(client, alice_headers)
    robot = await _robot(client, alice_headers, project)
    url = f"/api/v1/projects/{project}/bench/runs"
    body = {"robot_id": robot["id"], "session_id": str(uuid.uuid4()), "name": "Unknown"}
    assert (await client.post(url, json=body, headers=alice_headers)).status_code == 404
    assert (
        await client.get(url + "/" + str(uuid.uuid4()), headers=alice_headers)
    ).status_code == 404
    assert (await client.get(url + "?limit=51", headers=alice_headers)).status_code == 422
    assert (
        await client.post(url, json={**body, "execute": True}, headers=alice_headers)
    ).status_code == 422
    assert (await client.get(url, headers=unverified_headers)).status_code == 403


@pytest.mark.asyncio
async def test_start_capture_stop_files_exact_session_packets(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from solus_api.graph.packet import TelemetryPacket
    from solus_api.livebench.runs.router import router
    from solus_api.livebench.sessions import BenchSessionOut
    from test_hardware_router import _saved_serial_arm

    if not any(getattr(route, "path", "").endswith("/runs/import") for route in app.routes):
        app.include_router(router)
    project, _ = await _hw_project(client, alice_headers)
    robot = await _robot(client, alice_headers, project)
    config = await _saved_serial_arm(client, alice_headers, project, robot["id"])
    configured = await client.put(
        f"/api/v1/projects/{project}/hardware/robots/{robot['id']}/config",
        headers=alice_headers,
        json={"config": config},
    )
    assert configured.status_code == 200, configured.text
    session_id = uuid.uuid4()
    bench = BenchSessionOut(
        id=session_id,
        mode="real",
        provider="robot",
        status="active",
        link="connected",
        label="Fixture read-only stream",
        created_at=datetime.now(UTC),
        ended_at=None,
        device={"device_ref": "usb:" + config["identity"]["binding"]},
        device_ids=[],
        counts={},
        last_summary=None,
    )
    monkeypatch.setattr(app.state.bench_sessions, "get", lambda p, s: bench)
    monkeypatch.setattr(app.state.bench_sessions, "owner_of", lambda p, s: None)  # nobody's
    url = f"/api/v1/projects/{project}/bench/runs"
    body = {"robot_id": robot["id"], "session_id": str(session_id), "name": "Read-only fixture"}
    result = await client.post(url, headers=alice_headers, json=body)
    assert result.status_code == 201, result.text
    identity = result.json()["data"]["id"]
    try:
        packet = TelemetryPacket(
            device_id="fixture",
            timestamp=datetime.now(UTC),
            values={"position": 4},
            units={"position": "deg"},
        )
        for one in (uuid.uuid4(), session_id):  # another session's packet is not recorded
            await app.state.telemetry_plumbing.ingest(uuid.UUID(project), packet, session_id=one)
        stop = await client.post(url + "/" + identity + "/stop", headers=alice_headers)
        assert stop.status_code == 200, stop.text
        assert stop.json()["data"]["packet_count"] == 1
        assert stop.json()["data"]["artifact_id"]
        assert stop.json()["data"]["status"] == "completed"
        detail = await client.get(url + "/" + identity, headers=alice_headers)
        assert detail.json()["data"]["manifest"]["snapshots"]
        # every run read says whether it is the robot's baseline; a capture is saved without it
        from solus_api.models import GraphEntity

        assert detail.json()["data"]["summary"]["baseline"] is False
        row = await db.get(GraphEntity, uuid.UUID(identity), populate_existing=True)
        assert row is not None and "baseline" not in row.attrs["summary"]
    finally:
        await app.state.bench_runs.aclose()


@pytest.mark.asyncio
async def test_manifest_sensor_artifacts_are_retained_transitively(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
) -> None:
    from solus_api.livebench.runs import store
    from solus_api.livebench.runs.models import RunSummary, SensorReference
    from solus_api.models import User
    from solus_api.services.artifacts import create_artifact
    from sqlalchemy import select

    project, _ = await _hw_project(client, alice_headers)
    robot = await _robot(client, alice_headers, project)
    user = await db.scalar(select(User).where(User.email == "alice@example.com"))
    assert user
    sensor = await create_artifact(
        db,
        app.state.artifact_store,
        project_id=uuid.UUID(project),
        created_by=user.id,
        data=b"fixture image",
        media_type="image/png",
        source_tool=None,
        tool_call_id=None,
    )
    run = manifest()
    run.robot_id = uuid.UUID(robot["id"])
    run.sensors = [
        SensorReference(
            artifact_id=sensor.id, timestamp=run.started_at, kind="camera", device_id="fixture"
        )
    ]
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=run.robot_id,
        name="Sensor",
        origin="synthetic",
        status="completed",
        started_at=run.started_at,
    )
    record = store.new_record(uuid.UUID(project), info, user.id)
    db.add(record)
    await db.flush()
    await store.save(db, app.state.artifact_store, record, info, run, user.id, final=True)
    await db.refresh(sensor)
    assert sensor.retained


@pytest.mark.asyncio
async def test_imported_part_reference_must_belong_to_selected_robot(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
) -> None:
    from solus_api.core.errors import APIError
    from solus_api.livebench.runs.snapshot import validate_references

    project, _ = await _hw_project(client, alice_headers)
    first = await _robot(client, alice_headers, project)
    second = await _robot(client, alice_headers, project)
    run = manifest()
    run.robot_id = uuid.UUID(first["id"])
    run.parts[0].entity_id = uuid.UUID(second["id"])
    with pytest.raises(APIError):
        await validate_references(db, uuid.UUID(project), run)


@pytest.mark.asyncio
async def test_checkpoint_cannot_overwrite_terminal_run_or_drop_truncation(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
) -> None:
    from solus_api.livebench.runs import store
    from solus_api.livebench.runs.capture import Capture
    from solus_api.livebench.runs.models import RunSummary
    from solus_api.models import User
    from sqlalchemy import select

    project, _ = await _hw_project(client, alice_headers)
    robot = await _robot(client, alice_headers, project)
    user = await db.scalar(select(User).where(User.email == "alice@example.com"))
    assert user
    run = manifest()
    run.robot_id = uuid.UUID(robot["id"])
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=run.robot_id,
        name="Terminal",
        origin="live",
        status="completed",
        started_at=run.started_at,
    )
    record = store.new_record(uuid.UUID(project), info, user.id)
    db.add(record)
    await db.flush()
    await store.save(db, app.state.artifact_store, record, info, run, user.id, final=True)
    artifact = info.artifact_id
    stale = info.model_copy(update={"status": "running"})
    capture = Capture(uuid.UUID(project), user.id, stale, run, 100)
    app.state.bench_runs.active[info.id] = capture
    saved = await app.state.bench_runs.persist(capture, final=False)
    assert saved.status == "completed"
    assert saved.artifact_id == artifact
    assert not app.state.bench_runs.contains(info.id)


def test_snapshot_redacts_private_paths_and_secret_shaped_metadata() -> None:
    from solus_api.livebench.runs.snapshot import portable_json

    text = portable_json(
        {
            "source": "/home/operator/private/control.py",
            "nested": {"access_token": "private", "source": "C:\\Users\\operator\\private"},
            "calibration": {"source": "~/.local/calibration.json"},
            "code_site": "control.py:12",
            "value": 4,
        }
    )
    assert "/home/operator" not in text
    assert "C:" not in text
    assert "~/.local" not in text
    assert "access_token" not in text
    assert "control.py:12" in text


def test_explicit_graph_rating_and_config_channels_populate_evidence() -> None:
    from solus_api.hardware.config import PartConfig
    from solus_api.livebench.runs.snapshot import part_evidence
    from solus_api.models import Domain, GraphEntity

    part = GraphEntity(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        kind="part",
        domain=Domain.ELECTRICAL,
        name="Rated fixture",
        origin="manual",
        external_ref="fixture/joint",
        attrs={
            "specs": {"stall_current_a": 2},
            "code_site": "control.py:12",
            "cad_revision": "fixture-m1",
        },
    )
    config = PartConfig.model_validate(
        {
            "telemetry": [
                {"name": "position", "unit": "deg"},
                {"name": "current", "unit": "A"},
                {"name": "command", "unit": "deg"},
            ],
            "limits": {"values": {"position_min_deg": -90, "position_max_deg": 90}},
        }
    )
    evidence = part_evidence(part, config)
    assert evidence.stall_current_a == 2
    assert evidence.current_signal == "current"
    assert evidence.position_signal == "position"
    assert evidence.command_signal == "command"
    assert evidence.position_max == 90
    assert evidence.code_site == "control.py:12"


@pytest.mark.parametrize(
    "method,suffix,body",
    [
        (
            "post",
            "",
            {"robot_id": str(uuid.uuid4()), "session_id": str(uuid.uuid4()), "name": "Probe"},
        ),
        ("get", "", None),
        ("post", "/00000000-0000-0000-0000-000000000001/stop", None),
        ("post", "/compare", {"baseline_id": str(uuid.uuid4()), "candidate_id": str(uuid.uuid4())}),
        ("get", "/00000000-0000-0000-0000-000000000001/findings", None),
        ("post", "/00000000-0000-0000-0000-000000000001/narrate", None),
    ],
)
@pytest.mark.asyncio
async def test_all_run_operations_enforce_auth_and_project_isolation(
    method: str,
    suffix: str,
    body: dict[str, str] | None,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    project, _ = await _hw_project(client, alice_headers)
    url = f"/api/v1/projects/{project}/bench/runs" + suffix
    assert (await client.request(method, url, json=body)).status_code == 401
    assert (await client.request(method, url, json=body, headers=bob_headers)).status_code == 404
    own = await client.request(method, url, json=body, headers=alice_headers)
    assert own.status_code == (200 if method == "get" and suffix == "" else 404)


@pytest.mark.parametrize("value", [{"data": [0] * 257}, {"data": "x" * 4097}, {"data": object()}])
def test_portable_snapshot_rejects_unbounded_or_non_json_values(value: dict[str, object]) -> None:
    from solus_api.livebench.runs.snapshot import portable_json

    with pytest.raises(ValueError):
        portable_json(value)


@pytest.mark.asyncio
async def test_imported_snapshot_rejects_unknown_source(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
) -> None:
    from solus_api.core.errors import APIError
    from solus_api.livebench.runs.models import RevisionSnapshot
    from solus_api.livebench.runs.snapshot import validate_references

    project, _ = await _hw_project(client, alice_headers)
    robot = await _robot(client, alice_headers, project)
    run = manifest()
    run.robot_id = uuid.UUID(robot["id"])
    run.parts = []
    run.snapshots = [
        RevisionSnapshot(
            entity_id=run.robot_id, kind="code", name="Unknown source", source_id=uuid.uuid4()
        )
    ]
    with pytest.raises(APIError):
        await validate_references(db, uuid.UUID(project), run)


@pytest.mark.asyncio
async def test_checkpoint_worker_detects_ended_session_without_completing_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import Mock

    from solus_api.livebench.runs.capture import Capture, RunCaptureManager
    from solus_api.livebench.runs.models import RunSummary

    run = manifest()
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=run.robot_id,
        session_id=uuid.uuid4(),
        name="Ended",
        origin="live",
        status="running",
        started_at=run.started_at,
    )
    capture = Capture(uuid.uuid4(), uuid.uuid4(), info, run, 100)
    manager = RunCaptureManager(
        AsyncMock(),
        AsyncMock(),
        Mock(get=lambda *_: SimpleNamespace(status="ended")),
        checkpoint_seconds=0.001,
    )

    async def persist(item: Capture, *, final: bool, announce: bool = False) -> RunSummary:
        # the loop ended the run itself: its final save announces it (bench.run_stopped)
        assert final and announce and item.info.status == "interrupted"
        manager.active.pop(item.info.id)
        return item.info

    persisted = AsyncMock(side_effect=persist)
    monkeypatch.setattr(manager, "persist", persisted)
    manager.add(capture)
    assert capture.task
    await asyncio.wait_for(capture.task, timeout=1)
    persisted.assert_awaited_once()


def test_imported_metadata_is_portable_and_malformed_metadata_is_rejected() -> None:
    from solus_api.livebench.runs.models import RevisionSnapshot
    from solus_api.livebench.runs.snapshot import portable_manifest

    run = manifest()
    assert run.robot_id is not None  # the fixture run is of a robot (`robot_id` is nullable)
    run.parts[0].code_site = "/home/private/control.py:12"
    run.snapshots = [
        RevisionSnapshot(
            entity_id=run.robot_id,
            kind="config",
            name="Config",
            data='{"source":"/home/private/calibration.json","gain":1}',
        )
    ]
    portable = portable_manifest(run)
    assert portable.parts[0].code_site is None
    assert portable.snapshots[0].data is not None
    assert "/home/private" not in portable.snapshots[0].data
    assert run.parts[0].code_site == "/home/private/control.py:12"
    run.snapshots[0].data = "not JSON"
    with pytest.raises(ValueError):
        portable_manifest(run)


def test_missing_or_invalid_rating_never_becomes_positive_evidence() -> None:
    from solus_api.livebench.runs.snapshot import part_evidence
    from solus_api.models import Domain, GraphEntity

    entity = GraphEntity(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        kind="part",
        domain=Domain.ELECTRICAL,
        name="Unrated",
        origin="manual",
        external_ref="fixture",
        attrs={"specs": {"stall_current_a": True}},
    )
    assert part_evidence(entity, None).stall_current_a is None
    entity.attrs = {"specs": {"stall_current_a": 10**400}}
    assert part_evidence(entity, None).stall_current_a is None


# ── SOLUSDEV-330 P1-12: `session_ids` on a start, `?subject=` on the list ────────────────


async def _live_session(
    app: FastAPI, project: uuid.UUID, owner: uuid.UUID, subject: Any, **started: Any
) -> tuple[Any, Any]:
    """An active real session on the app's manager that judges nothing, and its connection."""
    from test_bench_router import TapConn

    conn = TapConn()

    async def opener() -> TapConn:
        return conn

    record = await app.state.bench_sessions.start(
        project,
        mode="real",
        label="a session",
        open_conn=opener,
        robot_entity_id=subject.root_id,
        owner_user_id=owner,
        evaluate=False,
        subject=subject,
        started_via="bench",
        **started,
    )
    return record, conn


async def _listed(
    client: AsyncClient, url: str, headers: dict[str, str], **query: str
) -> list[str]:
    """The ids of the runs one member's list answers, newest first."""
    response = await client.get(url, headers=headers, params=query)
    assert response.status_code == 200, response.text
    return [run["id"] for run in response.json()["data"]["runs"]]


@pytest.mark.asyncio
async def test_session_ids_start_one_run_and_the_list_filters_by_subject(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """A start names its sessions and the sessions say what the run is of. `?subject=` keeps
    the runs of a root or of one of the recorded parts, so a robot session's run is returned
    for one of the robot's parts; a run of hardware its onboarder keeps out of the graph is on
    neither list for a teammate, who can neither record nor stop it."""
    from fixtures.fake_arm import DEVICE_REF, seed_fake_arm
    from solus_api.graph.packet import TelemetryPacket
    from solus_api.livebench.bench_subject_types import BenchSubject
    from test_in_graph import _team
    from test_run_subject import _hide, _lone_part

    team = await _team(client, alice_headers, bob_headers)
    project, alice = team.project_id, team.alice_id
    arm = await seed_fake_arm(db, project, user_id=None)
    await db.commit()
    board = await _lone_part(db, project)
    await _hide(db, alice, board.id)
    of_arm = BenchSubject(kind="robot", root_id=arm.robot, name="Fake arm")
    of_board = BenchSubject(kind="part", root_id=board.id, name="lone board")
    url = team.url("bench", "runs")
    try:
        arm_session, _ = await _live_session(
            app, project, alice, of_arm, provider="robot", device={"device_ref": DEVICE_REF}
        )
        board_session, conn = await _live_session(
            app, project, alice, of_board, provider="hardware"
        )
        assert board.external_ref is not None
        await conn.tap(  # the board resolves: its session now has something to record
            TelemetryPacket(
                device_id=board.external_ref,
                timestamp=datetime.now(UTC),
                values={"board.position": 1.0},
                units={"board.position": "deg"},
            )
        )
        named = {"session_ids": [str(arm_session.id)], "name": "Arm"}

        started = await client.post(url, headers=alice_headers, json=named)
        assert started.status_code == 201, started.text
        arm_run = started.json()["data"]
        assert arm_run["session_ids"] == [str(arm_session.id)]
        assert arm_run["session_id"] == str(arm_session.id)
        assert (arm_run["robot_id"], arm_run["subject"]["kind"]) == (str(arm.robot), "robot")
        assert set(arm_run["subject"]["part_ids"]) == {str(part) for part in arm.parts}
        of_the_board = await client.post(
            url, headers=alice_headers, json={"session_ids": [str(board_session.id)], "name": "B"}
        )
        assert of_the_board.status_code == 201, of_the_board.text
        board_run = of_the_board.json()["data"]
        assert (board_run["robot_id"], board_run["subject"]["kind"]) == (None, "part")

        again = await client.post(url, headers=alice_headers, json=named)
        assert again.status_code == 409, again.text
        assert again.json()["error"]["code"] == "already_recording"
        assert again.json()["error"]["details"] == [{"run_id": arm_run["id"]}]
        for body in (
            {"name": "Neither"},
            {**named, "session_id": str(arm_session.id)},
            {"session_ids": [], "name": "None"},
            {"session_ids": [str(uuid.uuid4()) for _ in range(5)], "name": "Five"},
        ):
            assert (await client.post(url, headers=alice_headers, json=body)).status_code == 422

        both = [board_run["id"], arm_run["id"]]
        assert await _listed(client, url, alice_headers) == both
        assert await _listed(client, url, alice_headers, subject=str(arm.robot)) == both[1:]
        assert await _listed(client, url, alice_headers, subject=str(arm.parts[0])) == both[1:]
        assert await _listed(client, url, alice_headers, subject=str(board.id)) == both[:1]
        assert await _listed(client, url, alice_headers, subject=str(uuid.uuid4())) == []
        bad = await client.get(url, headers=alice_headers, params={"subject": "not-an-id"})
        assert bad.status_code == 422

        # Bob is on the team; the board is Alice's alone
        assert await _listed(client, url, bob_headers) == both[1:]
        assert await _listed(client, url, bob_headers, subject=str(board.id)) == []
        assert await _listed(client, url, bob_headers, subject=str(arm.parts[0])) == both[1:]
        record = await client.post(
            url, headers=bob_headers, json={"session_ids": [str(board_session.id)], "name": "B"}
        )
        stop = await client.post(f"{url}/{board_run['id']}/stop", headers=bob_headers)
        assert (record.status_code, stop.status_code) == (404, 404)
        assert app.state.bench_runs.contains(uuid.UUID(board_run["id"]))

        stopped = await client.post(f"{url}/{board_run['id']}/stop", headers=alice_headers)
        assert stopped.status_code == 200, stopped.text
        assert (stopped.json()["data"]["status"], stopped.json()["data"]["robot_id"]) == (
            "completed",
            None,
        )
    finally:
        await app.state.bench_runs.aclose()
        await app.state.bench_sessions.aclose_all()


@pytest.mark.parametrize(
    "method,query,body",
    [
        ("post", None, {"session_ids": [str(uuid.uuid4())], "name": "Probe"}),
        ("get", {"subject": str(uuid.uuid4())}, None),
    ],
)
@pytest.mark.asyncio
async def test_session_ids_and_the_subject_filter_enforce_auth_and_project_isolation(
    method: str,
    query: dict[str, str] | None,
    body: dict[str, Any] | None,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    project, _ = await _hw_project(client, alice_headers)
    url = f"/api/v1/projects/{project}/bench/runs"
    assert (await client.request(method, url, params=query, json=body)).status_code == 401
    other_team = await client.request(method, url, params=query, json=body, headers=bob_headers)
    assert other_team.status_code == 404
    own = await client.request(method, url, params=query, json=body, headers=alice_headers)
    assert own.status_code == (200 if method == "get" else 404)
    if method == "get":
        assert own.json()["data"] == {"runs": [], "next_cursor": None}
