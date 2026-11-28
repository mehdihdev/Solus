"""SOLUSDEV-330 P9-08 — `GET /bench/simulation`: the Simulation panel's read (spec 1.11,
docs/api/simulation.md section 8a), with no companion session.

Who may read (a verified member of the project's team; a viewer is refused; another team's
project is a 404), what a member sees (their own visible simulation models only), the live world
SOL owns and whether it is theirs, the local runner, the rate limit and its event, and the strict
shape of the answer. The companion's part of the read is in `test_bench_simulation_companion.py`.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import BOB, add_member, create_project, create_team, me
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.sim_panel_types import BenchSimulationOut
from solus_api.models import DataEvent, Domain, GraphEntity
from solus_api.simulation.sessions_ledger import SessionsLedger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_isaac_tools import simulation_model

_TBSR_OFFLINE = "The companion is offline (bridge offline)."


@dataclass(frozen=True)
class _TbsrTeam:
    project: str
    team: str
    alice: uuid.UUID
    bob: uuid.UUID

    @property
    def route(self) -> str:
        return f"/api/v1/projects/{self.project}/bench/simulation"


async def _tbsr_team(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    *,
    bob_role: str | None = "member",
) -> _TbsrTeam:
    alice = await me(client, alice_headers)
    bob = await me(client, bob_headers)
    team = await create_team(client, alice_headers, "Sim panel team")
    project = await create_project(client, alice_headers, team["id"], "Sim panel")
    if bob_role is not None:
        await add_member(client, alice_headers, bob_headers, BOB, team["id"], role=bob_role)
    return _TbsrTeam(project["id"], team["id"], uuid.UUID(alice["id"]), uuid.UUID(bob["id"]))


def _tbsr_entity(project: str, kind: str, name: str, **attrs: Any) -> GraphEntity:
    return GraphEntity(
        id=uuid.uuid4(),
        project_id=uuid.UUID(project),
        kind=kind,
        domain=Domain.SIMULATION if kind == "simulation_model" else Domain.MECHANICAL,
        origin="manual",
        name=name,
        attrs=attrs,
    )


async def _tbsr_model(db: AsyncSession, project: str, name: str, **part_attrs: Any) -> uuid.UUID:
    """A simulation model over three parts carrying `part_attrs` (two links, one joint)."""
    parts = [_tbsr_entity(project, "component", f"{name} part {i}", **part_attrs) for i in range(3)]
    db.add_all(parts)
    await db.flush()
    definition = simulation_model([str(p.id) for p in parts], joint_count=1, sensor=False)
    model = _tbsr_entity(project, "simulation_model", name, simulation_model=definition)
    db.add(model)
    await db.commit()
    return model.id


async def _tbsr_read(client: AsyncClient, team: _TbsrTeam, headers: dict[str, str]) -> Any:
    response = await client.get(team.route, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def test_without_a_token_is_401(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> None:
    team = await _tbsr_team(client, alice_headers, bob_headers)
    assert (await client.get(team.route)).status_code == 401


async def test_an_unverified_caller_is_refused_at_the_router(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    unverified_headers: dict[str, str],
) -> None:
    team = await _tbsr_team(client, alice_headers, bob_headers)
    assert (await client.get(team.route, headers=unverified_headers)).status_code == 403


async def test_a_viewer_is_refused(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> None:
    team = await _tbsr_team(client, alice_headers, bob_headers, bob_role="viewer")
    response = await client.get(team.route, headers=bob_headers)
    assert response.status_code == 403, response.text


async def test_another_teams_project_is_404(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _tbsr_team(client, alice_headers, bob_headers, bob_role=None)
    await _tbsr_model(db, team.project, "Alice arm")
    response = await client.get(team.route, headers=bob_headers)
    assert response.status_code == 404, response.text
    assert "Alice arm" not in response.text


async def test_with_no_bridge_the_companion_is_offline_and_scenes_are_the_callers_own(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _tbsr_team(client, alice_headers, bob_headers)
    shared = await _tbsr_model(db, team.project, "Shared arm")
    hidden = await _tbsr_model(
        db, team.project, "Bob rig", in_graph=False, onboarded_by=str(team.bob)
    )

    data = await _tbsr_read(client, team, alice_headers)

    assert data["companion"] == "not_connected"
    assert (data["files"], data["files_more"], data["files_dropped"]) == ([], 0, 0)
    assert data["roots"] is None
    assert [row["id"] for row in data["scenes"]] == [str(shared)]
    assert data["scenes"][0] == {
        "id": str(shared),
        "name": "Shared arm",
        "robot_id": None,
        "robot_name": None,
        "parts": 2,
        "joints": 1,
        "compiled": False,
    }
    assert data["scenes_more"] == 0
    assert "Bob rig" not in json.dumps(data)
    rows = {row["provider"]: row for row in data["simulators"]}
    assert "calculators" not in rows and "ngspice" not in rows
    for provider in ("gazebo", "isaac"):
        assert rows[provider]["connected"] is False
        assert rows[provider]["runnable"] is False
        assert rows[provider]["reason"] == _TBSR_OFFLINE
        assert rows[provider]["on_server"] is False
    assert rows["mujoco"]["on_server"] is True
    as_bob = await _tbsr_read(client, team, bob_headers)
    assert {row["id"] for row in as_bob["scenes"]} == {str(shared), str(hidden)}


async def test_the_owned_world_is_yours_only_for_the_member_who_started_it(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    engine: AsyncEngine,
) -> None:
    team = await _tbsr_team(client, alice_headers, bob_headers)
    ledger = SessionsLedger(async_sessionmaker(engine, expire_on_commit=False))
    assert (await _tbsr_read(client, team, alice_headers))["owned_world"] is None
    await ledger.record_attached(
        project_id=uuid.UUID(team.project),
        provider="gazebo",
        session_id="attached-1",
        scene_ref=None,
        created_by=team.alice,
    )
    assert (await _tbsr_read(client, team, alice_headers))["owned_world"] is None
    await ledger.record_owned_start(
        project_id=uuid.UUID(team.project),
        provider="gazebo",
        session_id="owned-1",
        call_id=None,
        scene_ref=None,
        created_by=team.alice,
    )

    mine = await _tbsr_read(client, team, alice_headers)
    theirs = await _tbsr_read(client, team, bob_headers)

    assert mine["owned_world"] == {"provider": "gazebo", "yours": True}
    assert theirs["owned_world"] == {"provider": "gazebo", "yours": False}
    rows = {row["provider"]: row for row in mine["simulators"]}
    assert (rows["gazebo"]["owned_running"], rows["gazebo"]["attached_running"]) == (1, 1)


@pytest.mark.parametrize("local,expected", [(None, False), ("runner", True)])
async def test_runner_follows_the_apps_local_runner(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    app: FastAPI,
    local: str | None,
    expected: bool,
) -> None:
    team = await _tbsr_team(client, alice_headers, bob_headers)
    app.state.bench_local = None if local is None else SimpleNamespace(name=local)
    assert (await _tbsr_read(client, team, alice_headers))["runner"] is expected


async def test_the_21st_read_in_a_minute_is_429_and_emits_its_event(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from solus_api.services import artifacts

    team = await _tbsr_team(client, alice_headers, bob_headers)
    consent = await client.patch(
        "/api/v1/users/me/settings", json={"data_collection_consent": True}, headers=alice_headers
    )
    assert consent.status_code == 200, consent.text
    # Keep the burst in one fixed window regardless of the wall-clock minute.
    clock = [1200.0]
    monkeypatch.setattr(artifacts, "time", SimpleNamespace(time=lambda: clock[0]))
    for _ in range(20):
        assert (await client.get(team.route, headers=alice_headers)).status_code == 200

    refused = await client.get(team.route, headers=alice_headers)

    assert refused.status_code == 429
    assert refused.headers["Retry-After"] == "60"
    assert refused.json()["error"]["message"] == "Too many simulation reads; wait a minute"
    events = (
        await db.scalars(
            select(DataEvent).where(
                DataEvent.event_type == "rate_limit.exceeded",
                DataEvent.project_id == uuid.UUID(team.project),
            )
        )
    ).all()
    assert [(e.user_id, e.payload) for e in events] == [
        (team.alice, {"budget": "bench_simulation", "retry_after_seconds": 60})
    ]
    assert (await client.get(team.route, headers=bob_headers)).status_code == 200
    clock[0] += 60
    assert (await client.get(team.route, headers=alice_headers)).status_code == 200


async def test_the_answer_is_strict_and_holds_no_capabilities(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _tbsr_team(client, alice_headers, bob_headers)
    await _tbsr_model(db, team.project, "Shared arm")
    response = await client.get(team.route, headers=alice_headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    BenchSimulationOut.model_validate_json(json.dumps(data), strict=True)
    assert "capabilities" not in response.text
    assert set(data) == {
        "runner",
        "companion",
        "simulators",
        "scenes",
        "scenes_more",
        "files",
        "files_more",
        "files_dropped",
        "roots",
        "owned_world",
    }
    assert set(data["simulators"][0]) == {
        "provider",
        "installed",
        "version",
        "connected",
        "runnable",
        "owned_running",
        "attached_running",
        "reason",
        "on_server",
    }
