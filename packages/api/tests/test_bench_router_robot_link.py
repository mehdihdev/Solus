"""SOLUSDEV-330 P10-12: the bench router's two device reads over a robot link (P10 spec 1.10,
"The read paths of `bench_router.py` are not edited"; decision 17).

`GET .../bench/telemetry-devices` and `GET .../bench/events` read a session's devices with no
alias source. Over a robot link a teammate reads neither the owner's unresolved link device nor
a device that resolved through its `ros2` alias to a part the owner keeps out of the graph; the
owner reads both. Another team reads nothing of the project. The router is not edited: these
tests hold its reads to the decision for the new devices.

The real app over the test database; Alice's real session over a fake robot link connection
(`TapConn` with a robot link's device facts); the session's events recorded as its event sink
records them (attributed to the entity the session resolved the device to).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Final

from conftest import bearer, me
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph import kinds
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.read_scope import visibility_attrs
from solus_api.livebench.sessions import SessionManager
from solus_api.models import Domain, GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_router import TapConn
from test_in_graph import _Team, _team

_TBRL_CAROL: Final = bearer(sub="00000000-0000-0000-0000-0000000010c5", email="carol@example.com")
_TBRL_REF: Final = "ssh:" + "L" * 43
_TBRL_MAPPED: Final = "/joint_states/private_elbow"
_TBRL_RAW: Final = "/battery/voltage"
_TBRL_AT: Final = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)


async def _tbrl_hidden_part(db: AsyncSession, team: _Team) -> uuid.UUID:
    """A part Alice keeps out of the graph, mapped by its `ros2` alias to the link's topic."""
    part = GraphEntity(
        project_id=team.project_id,
        kind=kinds.PART,
        domain=Domain.ELECTRICAL,
        origin="manual",
        name="private elbow",
        attrs={
            "sim_aliases": [{"provider": "ros2", "device_id": _TBRL_MAPPED}],
            **visibility_attrs(in_graph=False, onboarded_by=team.alice_id),
        },
    )
    db.add(part)
    await db.commit()
    return part.id


def _tbrl_link(part: uuid.UUID) -> TapConn:
    """The link of the robot that holds `part` (its landing set)."""
    conn = TapConn()
    ids = [_TBRL_MAPPED, _TBRL_RAW]
    conn.device_facts = {
        "offsets": {_TBRL_REF: 0},
        "folds": dict.fromkeys(ids, _TBRL_REF),
        "alias_source": dict.fromkeys(ids, "ros2"),
        "allowed": [part],
        "link": {_TBRL_REF: {"carrier": "udp"}},
    }
    return conn


async def _tbrl_session(
    app: FastAPI, team: _Team, part: uuid.UUID
) -> tuple[SessionManager, uuid.UUID]:
    """Alice's real session over the link; one packet of each device, and one event of each."""
    manager: SessionManager = app.state.bench_sessions
    conn = _tbrl_link(part)

    async def open_conn() -> TapConn:
        return conn

    record = await manager.start(
        team.project_id,
        mode="real",
        provider="robot",
        label="Robot computer",
        open_conn=open_conn,
        owner_user_id=team.alice_id,
        device_refs=[_TBRL_REF],
        evaluate=False,
    )
    for device in (_TBRL_MAPPED, _TBRL_RAW):
        await conn.tap(TelemetryPacket(device_id=device, timestamp=_TBRL_AT, values={"v": 1.0}))
    return manager, record.id


def _tbrl_event(device: str) -> dict[str, Any]:
    return {"kind": "stream_gap", "device_id": device, "signal": "v", "at": _TBRL_AT.isoformat()}


async def _tbrl_reads(
    client: AsyncClient, team: _Team, headers: dict[str, str]
) -> tuple[set[str], set[str]]:
    devices = await client.get(team.url("bench", "telemetry-devices"), headers=headers)
    events = await client.get(team.url("bench", "events"), headers=headers)
    assert (devices.status_code, events.status_code) == (200, 200), (devices.text, events.text)
    link = {_TBRL_MAPPED, _TBRL_RAW}
    return (
        set(devices.json()["data"]["device_ids"]) & link,
        {row["device_id"] for row in events.json()["data"]} & link,
    )


async def test_a_teammate_reads_neither_link_device_and_the_owner_reads_both(
    client: AsyncClient,
    db: AsyncSession,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    part = await _tbrl_hidden_part(db, team)
    manager, session_id = await _tbrl_session(app, team, part)
    app.state.bench_events.record(team.project_id, _tbrl_event(_TBRL_MAPPED), part)
    app.state.bench_events.record(team.project_id, _tbrl_event(_TBRL_RAW), None)

    out = manager.get(team.project_id, session_id)
    assert (out.counts, out.part_ids) == ({"ingested": 1, "unresolved": 1}, [part])
    owner = await _tbrl_reads(client, team, alice_headers)
    teammate = await _tbrl_reads(client, team, bob_headers)

    assert owner == ({_TBRL_MAPPED, _TBRL_RAW}, {_TBRL_MAPPED, _TBRL_RAW})
    assert teammate == (set(), set())
    await manager.stop(team.project_id, session_id)


async def test_another_team_reads_nothing_of_the_projects_link_devices(
    client: AsyncClient,
    db: AsyncSession,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    part = await _tbrl_hidden_part(db, team)
    manager, session_id = await _tbrl_session(app, team, part)
    await me(client, _TBRL_CAROL)

    devices = await client.get(team.url("bench", "telemetry-devices"), headers=_TBRL_CAROL)
    events = await client.get(team.url("bench", "events"), headers=_TBRL_CAROL)
    anonymous = await client.get(team.url("bench", "telemetry-devices"))

    assert (devices.status_code, events.status_code, anonymous.status_code) == (404, 404, 401)
    assert _TBRL_RAW not in devices.text and _TBRL_MAPPED not in events.text
    await manager.stop(team.project_id, session_id)
