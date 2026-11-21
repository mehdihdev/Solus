"""SOLUSDEV-326 P5-T11: the plug-in path reads the owner's workspace sketches.

A board that arrives is inspected for its machine's owner with no model call
(`hardware/plug_in.py`); with the owner's companion connected, the watcher reads their workspace
sketches (`hardware/sketch_sources.py`) and the inspection kept for them already names the
channels. The runner is the real one over a port layer that opens nothing; the companion is a
fake.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph.live import LiveHub
from solus_api.hardware.device_watch import DeviceWatcher
from solus_api.hardware.inspections import INSPECTIONS
from solus_api.hardware.plug_in import inspect_arrival
from sqlalchemy.ext.asyncio import AsyncSession
from test_device_memory import host as host
from test_device_watch import _reader
from test_hardware_detect import DEVICE_REF
from test_hardware_onboarding import private_home as private_home
from test_hardware_onboarding_sketches import LineRunner
from test_in_graph import _Team
from test_plug_in import _owned, _states, _tick
from test_plug_in import fresh_store as fresh_store
from test_plug_in import no_model as no_model
from test_sketch_sources import CAP, SKETCH, Companion, linked, online
from test_sketch_sources import companion as companion


def _heard_names(team: _Team) -> list[str] | None:
    """The channel names of the inspection the plug-in kept for the owner."""
    kept = INSPECTIONS.latest(team.project_id, team.alice_id, DEVICE_REF)
    assert kept is not None and kept.unasked and kept.proposal.stream is not None
    return kept.proposal.stream.channel_names


async def test_a_plugged_in_board_is_named_from_the_owners_sketch_with_no_model_call(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    app: FastAPI,
    host: list[str | None],
    no_model: list[str],
    companion: Companion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await _owned(client, alice_headers, bob_headers, db)
    await linked(db, team, team.alice_id, "rover/rover.ino")
    companion.files = {"rover/rover.ino": SKETCH}
    hub, local = LiveHub(), LineRunner(monkeypatch)
    _reader(hub, team.project, str(team.alice_id))
    watcher = DeviceWatcher(
        hub,
        local,
        sessions=app.state.sessionmaker,
        bridge=online(team, team.alice_id),
        bridge_call_cap_bytes=CAP,
    )

    await _tick(watcher)

    assert no_model == [] and local.listens == [DEVICE_REF]
    assert companion.asked == ["rover/rover.ino"]
    assert _heard_names(team) == ["ax", "ay"]
    kept = INSPECTIONS.latest(team.project_id, team.alice_id, DEVICE_REF)
    assert kept is not None and kept.proposal.summary.endswith(
        "your sketch names them ax, ay at your sketch's rate and baud"
    )
    assert await _states(app, team.project) == {DEVICE_REF: "inspected"}


async def test_without_the_owners_companion_the_arrival_is_still_inspected(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    app: FastAPI,
    host: list[str | None],
    companion: Companion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await _owned(client, alice_headers, bob_headers, db)
    await linked(db, team, team.alice_id, "rover/rover.ino")
    companion.files = {"rover/rover.ino": SKETCH}
    hub, local = LiveHub(), LineRunner(monkeypatch)
    _reader(hub, team.project, str(team.alice_id))
    # Only a teammate's companion is connected: the owner's sketch is not read through it.
    bridge = online(team, uuid.UUID(team.bob["id"]))
    watcher = DeviceWatcher(hub, local, sessions=app.state.sessionmaker, bridge=bridge)

    await _tick(watcher)

    assert companion.asked == [] and _heard_names(team) is None
    assert await _states(app, team.project) == {DEVICE_REF: "inspected"}


async def test_sketches_that_cannot_be_read_never_stop_an_arrivals_listen(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    app: FastAPI,
    host: list[str | None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await _owned(client, alice_headers, bob_headers, db)
    local = LineRunner(monkeypatch)

    async def broken(session: Any) -> list[dict[str, Any]]:
        raise RuntimeError("sketches unavailable")

    state = await inspect_arrival(
        app.state.sessionmaker,
        local,
        project_id=team.project_id,
        user_id=team.alice_id,
        device_ref=DEVICE_REF,
        sketches=broken,
    )

    assert state == "inspected" and local.listens == [DEVICE_REF]
    assert _heard_names(team) is None


async def test_an_arrival_that_stops_being_fresh_while_sketches_are_read_is_not_restarted(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    app: FastAPI,
    host: list[str | None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P5-T11 review: the restart check is the last thing before the listen — the plug-in path
    has no card, so a board that ran past its fresh window during the reads is left alone."""
    team = await _owned(client, alice_headers, bob_headers, db)
    local = LineRunner(monkeypatch)

    async def slow(session: Any) -> list[dict[str, Any]]:
        local.restarts = True
        return []

    state = await inspect_arrival(
        app.state.sessionmaker,
        local,
        project_id=team.project_id,
        user_id=team.alice_id,
        device_ref=DEVICE_REF,
        sketches=slow,
    )

    assert state == "unknown" and local.listens == []
    assert INSPECTIONS.latest(team.project_id, team.alice_id, DEVICE_REF) is None


def test_the_app_gives_its_watcher_the_bridge_sessions(app: FastAPI) -> None:
    watcher = app.state.device_watch
    assert watcher is not None  # the test app has a local runtime (`watcher_wanted`)
    assert watcher._bridge is app.state.bridge_sessions
