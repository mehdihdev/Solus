"""Bench sessions from a robot's config (docs/api/hardware.md §6): provider "robot" opens
through the driver registry with the HardwareConfig as the only source of truth — transport
identity, driver id and parameters all come from the document, never from the request."""

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from conftest import create_project, create_team, me
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.sessions import DeviceNotFoundError
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_router import FakeLocal, TapConn

FIXTURES = Path(__file__).parent / "fixtures" / "hardware"


class _RobotLocal(FakeLocal):
    def __init__(self) -> None:
        super().__init__()
        self.robot_error: Exception | None = None

    async def open_robot(
        self, config: dict[str, Any], *, project_id: uuid.UUID, user_id: uuid.UUID | None = None
    ) -> TapConn:
        if self.robot_error is not None:
            raise self.robot_error
        return await self._open("robot", config=config, project_id=project_id, user_id=user_id)


@pytest.fixture
def robot_local(app: FastAPI) -> _RobotLocal:
    fake = _RobotLocal()
    app.state.bench_local = fake
    return fake


async def _robot_project(client: AsyncClient, headers: dict[str, str]) -> tuple[str, str]:
    await me(client, headers)
    team = await create_team(client, headers)
    project = await create_project(client, headers, team["id"])
    resp = await client.post(
        f"/api/v1/projects/{project['id']}/entities",
        headers=headers,
        json={"type": "physical_robot", "name": "Follower"},
    )
    assert resp.status_code == 201, resp.text
    return str(project["id"]), str(resp.json()["data"]["id"])


async def _configure(
    client: AsyncClient, headers: dict[str, str], project_id: str, robot_id: str
) -> None:
    raw = json.loads((FIXTURES / "serial_arm.json").read_text())
    raw["robot_entity_id"] = robot_id
    raw["parts"] = {}
    raw["bus_map"] = []
    raw["provenance"] = {
        k: v for k, v in raw["provenance"].items() if not k.startswith(("parts.", "bus_map."))
    }
    resp = await client.put(
        f"/api/v1/projects/{project_id}/hardware/robots/{robot_id}/config",
        headers=headers,
        json={"config": raw},
    )
    assert resp.status_code == 200, resp.text


def _robot_session_body(robot_id: str, mode: str = "real") -> dict[str, Any]:
    return {"mode": mode, "config": {"provider": "robot", "robot_entity_id": robot_id}}


async def test_robot_session_opens_from_the_config(
    client: AsyncClient, alice_headers: dict[str, str], robot_local: _RobotLocal
) -> None:
    project_id, robot_id = await _robot_project(client, alice_headers)
    await _configure(client, alice_headers, project_id, robot_id)
    resp = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions",
        headers=alice_headers,
        json=_robot_session_body(robot_id),
    )
    assert resp.status_code == 201, resp.text
    record = resp.json()["data"]
    assert record["provider"] == "robot" and record["mode"] == "real"
    assert record["device"]["device_ref"] == "usb:5B42134331"
    assert record["device"]["driver_id"] == "feetech-sts"
    assert record["device"]["serial_number"] == "5B42134331"
    assert record["device"]["baud"] == 1_000_000
    assert "usb:5B42134331" in record["label"]
    opened = robot_local.opened[0]
    assert opened["kind"] == "robot"
    assert opened["config"]["identity"]["binding"] == "5B42134331"
    assert opened["config"]["protocol"]["driver_id"] == "feetech-sts"
    assert opened["project_id"] == uuid.UUID(project_id)
    assert record["robot_entity_id"] == robot_id  # SOLUSDEV-321 P2-T3: the session knows it


async def test_the_robot_session_hands_its_evaluator_the_robot_and_its_owner(
    client: AsyncClient, alice_headers: dict[str, str], robot_local: _RobotLocal, app: FastAPI
) -> None:
    """SOLUSDEV-321 P2-T3: the route passes the robot it resolved and the member who started the
    session; the session's window evaluator is handed both (the owner's identity is the one a
    background read or narration of this session runs under)."""
    import asyncio

    from solus_api.livebench.sessions import SessionManager, SessionView

    views: list[SessionView] = []

    class _Recorder:
        def start(self, view: SessionView) -> asyncio.Task[None]:
            views.append(view)
            return asyncio.create_task(asyncio.sleep(3600))

    app.state.bench_sessions = SessionManager(
        app.state.telemetry_plumbing, evaluator_factory=lambda view: _Recorder()
    )
    project_id, robot_id = await _robot_project(client, alice_headers)
    await _configure(client, alice_headers, project_id, robot_id)
    user = await me(client, alice_headers)

    resp = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions",
        headers=alice_headers,
        json=_robot_session_body(robot_id),
    )

    assert resp.status_code == 201, resp.text
    (view,) = views
    assert view.project_id == uuid.UUID(project_id)
    assert view.session_id == uuid.UUID(resp.json()["data"]["id"])
    assert view.robot_entity_id == uuid.UUID(robot_id)
    assert view.owner_user_id == uuid.UUID(user["id"])
    await app.state.bench_sessions.aclose_all()


async def test_robot_session_needs_identity_and_protocol(
    client: AsyncClient, alice_headers: dict[str, str], robot_local: _RobotLocal
) -> None:
    project_id, robot_id = await _robot_project(client, alice_headers)
    resp = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions",
        headers=alice_headers,
        json=_robot_session_body(robot_id),
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "validation_error"
    assert robot_local.opened == []


async def test_robot_session_for_an_unknown_robot_is_404(
    client: AsyncClient, alice_headers: dict[str, str], robot_local: _RobotLocal
) -> None:
    project_id, _ = await _robot_project(client, alice_headers)
    resp = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions",
        headers=alice_headers,
        json=_robot_session_body(str(uuid.uuid4())),
    )
    assert resp.status_code == 404, resp.text


async def test_robot_session_only_runs_in_real_mode(
    client: AsyncClient, alice_headers: dict[str, str], robot_local: _RobotLocal
) -> None:
    project_id, robot_id = await _robot_project(client, alice_headers)
    resp = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions",
        headers=alice_headers,
        json=_robot_session_body(robot_id, mode="sim"),
    )
    assert resp.status_code == 422, resp.text


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (DeviceNotFoundError("no device with serial '5B42134331'"), 404, "device_not_found"),
        (RuntimeError("usb:5B42134331: no transport"), 503, "source_unavailable"),
    ],
)
async def test_robot_session_maps_open_failures_honestly(
    client: AsyncClient,
    alice_headers: dict[str, str],
    robot_local: _RobotLocal,
    error: Exception,
    status: int,
    code: str,
) -> None:
    project_id, robot_id = await _robot_project(client, alice_headers)
    await _configure(client, alice_headers, project_id, robot_id)
    robot_local.robot_error = error
    resp = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions",
        headers=alice_headers,
        json=_robot_session_body(robot_id),
    )
    assert resp.status_code == status, resp.text
    assert resp.json()["error"]["code"] == code


async def test_serial_config_accepts_a_driver_id_and_generic_params(
    client: AsyncClient, alice_headers: dict[str, str], robot_local: _RobotLocal
) -> None:
    project_id, _ = await _robot_project(client, alice_headers)
    resp = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions",
        headers=alice_headers,
        json={
            "mode": "real",
            "config": {
                "provider": "serial",
                "serial_number": "5B42135040",
                "driver_id": "json-lines",
                "driver_params": {"timeout_s": 0.2},
            },
        },
    )
    assert resp.status_code == 201, resp.text
    opened = robot_local.opened[0]
    assert opened["kind"] == "serial"
    assert opened["driver_id"] == "json-lines"
    assert opened["driver_params"] == {"timeout_s": 0.2}
    assert resp.json()["data"]["device"]["driver_id"] == "json-lines"


async def test_serial_config_bounds_driver_params(
    client: AsyncClient, alice_headers: dict[str, str], robot_local: _RobotLocal
) -> None:
    project_id, _ = await _robot_project(client, alice_headers)
    resp = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions",
        headers=alice_headers,
        json={
            "mode": "real",
            "config": {
                "provider": "serial",
                "serial_number": "5B42135040",
                "driver_params": {f"k{i}": i for i in range(40)},
            },
        },
    )
    assert resp.status_code == 422, resp.text


@pytest.mark.parametrize("state", ["saved", "absent", "deleted", "foreign"])
async def test_hardware_provider_uses_saved_part_connection(
    client: AsyncClient,
    alice_headers: dict[str, str],
    robot_local: _RobotLocal,
    db: AsyncSession,
    state: str,
) -> None:
    from solus_api.models import GraphEntity, utcnow
    from test_hardware_lifecycle_phase3 import _connection, _save
    from test_hardware_ownership import _create

    project, _ = await _robot_project(client, alice_headers)
    part = (await _create(client, alice_headers, project, kind="part", name="Controller"))["entity"]
    if state != "absent":
        await _save(client, alice_headers, project, _connection(part["id"]))
    if state == "deleted":
        node = await db.get(GraphEntity, uuid.UUID(part["id"]))
        assert node is not None
        node.deleted_at = utcnow()
        await db.commit()
    if state == "foreign":
        project, _ = await _robot_project(client, alice_headers)
    response = await client.post(
        f"/api/v1/projects/{project}/bench/sessions",
        headers=alice_headers,
        json={"mode": "real", "config": {"provider": "hardware", "entity_id": part["id"]}},
    )
    assert response.status_code == (
        201 if state == "saved" else 422 if state == "absent" else 404
    ), response.text
    if state == "saved":
        assert response.json()["data"]["device"]["device_path"] is None
        assert robot_local.opened[0]["config"]["robot_entity_id"] == part["id"]
    else:
        assert robot_local.opened == []


async def test_a_lone_parts_session_is_judged_under_the_part_itself(
    client: AsyncClient, alice_headers: dict[str, str], robot_local: _RobotLocal, app: FastAPI
) -> None:
    """SOLUSDEV-330 P1: every session is judged (docs/api/bench-sessions.md §9). A part bound on
    its own used to name its subject and judge nothing; its session now runs a window evaluator
    whose root is the part, and says what it is of."""
    import asyncio

    from solus_api.livebench.sessions import SessionManager, SessionView
    from test_hardware_lifecycle_phase3 import _connection, _save
    from test_hardware_ownership import _create

    views: list[SessionView] = []

    class _Recorder:
        def start(self, view: SessionView) -> asyncio.Task[None]:
            views.append(view)
            return asyncio.create_task(asyncio.sleep(3600))

    app.state.bench_sessions = SessionManager(
        app.state.telemetry_plumbing, evaluator_factory=lambda view: _Recorder()
    )
    project, _ = await _robot_project(client, alice_headers)
    part = (await _create(client, alice_headers, project, kind="part", name="Controller"))["entity"]
    await _save(client, alice_headers, project, _connection(part["id"]))

    response = await client.post(
        f"/api/v1/projects/{project}/bench/sessions",
        headers=alice_headers,
        json={"mode": "real", "config": {"provider": "hardware", "entity_id": part["id"]}},
    )

    assert response.status_code == 201, response.text
    record = response.json()["data"]
    assert record["robot_entity_id"] == part["id"]
    assert record["subject"] == {
        "kind": "part",
        "root_id": part["id"],
        "name": "Controller",
        "part_ids": [],
        "recording": None,
    }
    assert record["started_via"] == "bench"
    (view,) = views
    assert view.robot_entity_id == uuid.UUID(part["id"])
    assert view.root_of(uuid.UUID(part["id"])) == uuid.UUID(part["id"])
    await app.state.bench_sessions.aclose_all()


# ------------------------------------------------------------ SOLUSDEV-320 P5-T4 host binding


async def _bound_robot(
    client: AsyncClient,
    headers: dict[str, str],
    db: AsyncSession,
    host_machine_id: str | None,
) -> tuple[str, str]:
    from solus_api.models import GraphEntity

    project_id, robot_id = await _robot_project(client, headers)
    await _configure(client, headers, project_id, robot_id)
    if host_machine_id is not None:
        robot = await db.get(GraphEntity, uuid.UUID(robot_id))
        assert robot is not None
        robot.attrs = {**robot.attrs, "host_machine_id": host_machine_id}
        await db.commit()
    return project_id, robot_id


@pytest.mark.parametrize(
    ("bound", "local", "status"),
    [
        ("a" * 32, "a" * 32, 201),  # match
        ("a" * 32, "b" * 32, 409),  # mismatch
        (None, "b" * 32, 201),  # no confirmed host → skipped
        ("a" * 32, None, 201),  # no local identity → skipped
    ],
)
async def test_robot_session_checks_the_confirmed_host(
    client: AsyncClient,
    alice_headers: dict[str, str],
    robot_local: _RobotLocal,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    bound: str | None,
    local: str | None,
    status: int,
) -> None:
    from solus_api.hardware.host_topology import LocalHostProvider

    async def identity(self: LocalHostProvider) -> str | None:
        return local

    monkeypatch.setattr(LocalHostProvider, "identity", identity)
    project_id, robot_id = await _bound_robot(client, alice_headers, db, bound)
    resp = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions",
        headers=alice_headers,
        json=_robot_session_body(robot_id),
    )
    assert resp.status_code == status, resp.text
    if status == 409:
        error = resp.json()["error"]
        assert error["code"] == "host_mismatch"
        assert error["details"] == [{"host_machine_id": bound, "local_host_id": local}]
        assert robot_local.opened == []
    else:
        assert len(robot_local.opened) == 1
