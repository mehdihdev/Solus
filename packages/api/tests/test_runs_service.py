"""The runs service (start/stop) and the run routes it backs: the route responses stay as they
were, and the service itself refuses what the routes refused."""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.core.errors import APIError
from solus_api.livebench.runs.models import RoutineRecord
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_router import _hw_project, _robot, _saved_serial_arm

Ids = tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]  # project, robot, session, user


def _bench(session_id: uuid.UUID, status: str = "active", ref: str = "usb:fixture") -> Any:
    from solus_api.livebench.sessions import BenchSessionOut

    return BenchSessionOut(
        id=session_id,
        mode="real",
        provider="robot",
        status=status,  # type: ignore[arg-type]
        link="connected",
        label="Fixture read-only stream",
        created_at=datetime.now(UTC),
        ended_at=None,
        device={"device_ref": ref},
        device_ids=[],
        counts={},
        last_summary=None,
    )


async def _setup(
    client: AsyncClient,
    app: FastAPI,
    headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    status: str = "active",
) -> tuple[str, str, uuid.UUID]:
    from solus_api.livebench.runs.router import router

    if not any(getattr(route, "path", "").endswith("/runs/import") for route in app.routes):
        app.include_router(router)
    project, _ = await _hw_project(client, headers)
    robot = await _robot(client, headers, project)
    config = await _saved_serial_arm(client, headers, project, robot["id"])
    ref = "usb:" + config["identity"]["binding"]
    saved = await client.put(
        f"/api/v1/projects/{project}/hardware/robots/{robot['id']}/config",
        headers=headers,
        json={"config": config},
    )
    assert saved.status_code == 200, saved.text
    session_id = uuid.uuid4()
    # SOLUSDEV-330: each id is its own session (one running run records a session)
    monkeypatch.setattr(app.state.bench_sessions, "get", lambda p, s: _bench(s, status, ref))
    return project, robot["id"], session_id


def _sweep_record() -> RoutineRecord:
    return RoutineRecord(
        kind="sweep",
        args={"joint": "shoulder_pan", "magnitude": 0.1},
        bounds={"duration_s": 5},
        torque_limit_fraction=0.5,
        approver_id=uuid.uuid4(),
        confirmation_id="conf-1",
    )


@pytest.mark.asyncio
async def test_run_routes_answer_as_before(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, robot, session_id = await _setup(client, app, alice_headers, monkeypatch)
    url = f"/api/v1/projects/{project}/bench/runs"
    try:
        body = {"robot_id": robot, "session_id": str(session_id), "name": "Pinned"}
        started = await client.post(url, headers=alice_headers, json=body)
        assert started.status_code == 201, started.text
        data = started.json()["data"]
        assert set(started.json()) == {"data"}
        # SOLUSDEV-330: the recording service's answer adds the subject, the sessions, the
        # record's flags and its recording mode to main's keys
        assert set(data) == {
            "id", "robot_id", "session_id", "name", "origin", "status", "started_at",
            "ended_at", "packet_count", "drop_count", "artifact_id", "subject", "session_ids",
            "recorded_count", "baseline", "pinned", "recording_mode",
        }  # fmt: skip
        assert (data["origin"], data["status"], data["ended_at"]) == ("live", "running", None)
        stopped = await client.post(url + "/" + data["id"] + "/stop", headers=alice_headers)
        assert stopped.status_code == 200
        done = stopped.json()["data"]
        assert set(done) == set(data)
        assert done["status"] == "completed" and done["ended_at"] and done["artifact_id"]
        detail = await client.get(url + "/" + data["id"], headers=alice_headers)
        assert detail.json()["data"]["manifest"].get("routine") is None
    finally:
        await app.state.bench_runs.aclose()


@pytest.mark.asyncio
async def test_run_route_refusals_are_unchanged(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, robot, session_id = await _setup(client, app, alice_headers, monkeypatch)
    url = f"/api/v1/projects/{project}/bench/runs"
    body = {"robot_id": robot, "session_id": str(session_id), "name": "R"}
    try:
        for _ in range(4):  # SOLUSDEV-330: four sessions, each in its own run
            each = {**body, "session_id": str(uuid.uuid4())}
            assert (await client.post(url, headers=alice_headers, json=each)).status_code == 201
        full = await client.post(url, headers=alice_headers, json=body)
        assert full.status_code == 409
        assert full.json()["error"]["code"] == "run_limit"
        assert full.json()["error"]["message"] == "Stop an active run before starting another"
        missing = await client.post(url + "/" + str(uuid.uuid4()) + "/stop", headers=alice_headers)
        assert missing.status_code == 404
    finally:
        await app.state.bench_runs.aclose()


@pytest.mark.asyncio
async def test_run_route_session_refusals_are_unchanged(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, robot, session_id = await _setup(client, app, alice_headers, monkeypatch, "ended")
    url = f"/api/v1/projects/{project}/bench/runs"
    body = {"robot_id": robot, "session_id": str(session_id), "name": "R"}
    inactive = await client.post(url, headers=alice_headers, json=body)
    assert inactive.status_code == 409
    assert inactive.json()["error"]["code"] == "session_inactive"
    assert inactive.json()["error"]["message"] == "Run capture requires an active session"


async def _ids(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> Ids:
    from solus_api.models import User

    project, robot, session_id = await _setup(client, app, headers, monkeypatch)
    user = await db.scalar(select(User).where(User.email == "alice@example.com"))
    assert user
    return uuid.UUID(project), uuid.UUID(robot), session_id, user.id


async def _start(
    app: FastAPI,
    db: AsyncSession,
    ids: Ids,
    routine: RoutineRecord | None = None,
    project: uuid.UUID | None = None,
    session: uuid.UUID | None = None,
) -> Any:
    from solus_api.livebench.runs import service

    try:  # a refused request rolls back, as the route's session does
        info = await service.start_run(
            db,
            project_id=project or ids[0],
            user_id=ids[3],
            robot_id=ids[1],
            session_id=session or ids[2],
            name="Routine: sweep shoulder_pan",
            bench_sessions=app.state.bench_sessions,
            captures=app.state.bench_runs,
            artifacts=app.state.artifact_store,
            routine=routine,
        )
    except APIError:
        await db.rollback()
        raise
    await db.commit()
    return info


async def _stop(
    app: FastAPI,
    db: AsyncSession,
    ids: Ids,
    run_id: uuid.UUID,
    project: uuid.UUID | None = None,
    end_reason: str | None = None,
) -> Any:
    from solus_api.livebench.runs import service

    try:  # a refused request rolls back, as the route's session does
        info = await service.stop_run(
            db,
            project_id=project or ids[0],
            run_id=run_id,
            captures=app.state.bench_runs,
            artifacts=app.state.artifact_store,
            ttl=app.state.settings.artifact_ttl_seconds,
            user_id=ids[3],
            end_reason=end_reason,
        )
    except APIError:
        await db.rollback()
        raise
    await db.commit()
    return info


async def _filed_record(app: FastAPI, db: AsyncSession, ids: Ids, run_id: uuid.UUID) -> Any:
    from solus_api.livebench.runs import store

    entity = await store.record(db, ids[0], run_id)
    manifest = await store.load(
        db, app.state.artifact_store, entity, ids[3], app.state.settings.artifact_ttl_seconds
    )
    return manifest.routine


@pytest.mark.asyncio
async def test_service_start_stop_files_the_routine_and_end_reason(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await _ids(client, app, db, alice_headers, monkeypatch)
    record = _sweep_record()
    try:
        info = await _start(app, db, ids, record)
        assert info.status == "running" and info.origin == "live"
        done = await _stop(app, db, ids, info.id, end_reason="stopped_by_person")
        assert done.status == "completed" and done.artifact_id
        filed = await _filed_record(app, db, ids, info.id)
        assert filed == record.model_copy(update={"end_reason": "stopped_by_person"})
    finally:
        await app.state.bench_runs.aclose()


@pytest.mark.asyncio
async def test_service_stop_without_a_routine_ignores_end_reason(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await _ids(client, app, db, alice_headers, monkeypatch)
    try:
        info = await _start(app, db, ids)
        await _stop(app, db, ids, info.id, end_reason="duration")
        assert await _filed_record(app, db, ids, info.id) is None
    finally:
        await app.state.bench_runs.aclose()


@pytest.mark.asyncio
async def test_service_stop_of_a_run_lost_from_memory_is_interrupted_with_reason(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await _ids(client, app, db, alice_headers, monkeypatch)
    try:
        info = await _start(app, db, ids, _sweep_record())
        capture = app.state.bench_runs.active.pop(info.id)
        assert capture.task
        capture.task.cancel()
        done = await _stop(app, db, ids, info.id, end_reason="app_exit")
        assert done.status == "interrupted"
        assert (await _filed_record(app, db, ids, info.id)).end_reason == "app_exit"
    finally:
        await app.state.bench_runs.aclose()


@pytest.mark.asyncio
async def test_service_start_refuses_what_the_route_refused(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from solus_api.livebench.sessions import SessionNotFoundError

    ids = await _ids(client, app, db, alice_headers, monkeypatch)
    try:
        for _ in range(4):  # SOLUSDEV-330: four sessions, each in its own run
            await _start(app, db, ids, session=uuid.uuid4())
        with pytest.raises(APIError) as full:
            await _start(app, db, ids)
        assert (full.value.status_code, full.value.code) == (409, "run_limit")
    finally:
        await app.state.bench_runs.aclose()

    def gone(p: uuid.UUID, s: uuid.UUID) -> Any:
        raise SessionNotFoundError

    monkeypatch.setattr(app.state.bench_sessions, "get", gone)
    with pytest.raises(APIError) as missing:
        await _start(app, db, ids)
    assert missing.value.status_code == 404
    monkeypatch.setattr(
        app.state.bench_sessions, "get", lambda p, s: _bench(s, "ended", "usb:" + "x")
    )
    with pytest.raises(APIError) as inactive:
        await _start(app, db, ids)
    assert (inactive.value.status_code, inactive.value.code) == (409, "session_inactive")


@pytest.mark.asyncio
async def test_service_is_team_scoped(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await _ids(client, app, db, alice_headers, monkeypatch)
    other, _ = await _hw_project(client, bob_headers)
    try:
        with pytest.raises(APIError) as start:
            await _start(app, db, ids, project=uuid.UUID(other))
        assert start.value.status_code == 404
        info = await _start(app, db, ids)
        with pytest.raises(APIError) as stop:
            await _stop(app, db, ids, info.id, project=uuid.UUID(other))
        assert stop.value.status_code == 404
        assert (await _stop(app, db, ids, info.id)).status == "completed"
    finally:
        await app.state.bench_runs.aclose()
