"""SOLUSDEV-330 (P10 review round 1, lane X3): a robot computer's camera answers a look.

A robot computer's link registers a still port for each of its cameras with the `StillBroker`
under (project, session, camera) for the person who connected it. That session holds no
`local_media` connection, yet it is a live camera session for its owner: SOL's look, a person's
look, a finding's look, a watch and a running test's timed looks all reach its port, the camera
set read from the ports the broker holds. For anybody else it is no camera session at all: a
teammate's look, a teammate's turn and a look scheduled for a teammate get nothing, and the port
is never asked. Every model call goes to the scripted provider (`_TblGateway`), counted."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.agent.tools.bench_tool_types import WATCH
from solus_api.livebench.bench_subject_types import BenchSubject
from solus_api.livebench.looks.look_types import LOOK_WORDS
from solus_api.livebench.looks.look_watch import WatchStarted
from solus_api.livebench.looks.still_broker import StillBroker
from solus_api.livebench.looks.still_port import RawStill, StillMode
from solus_api.models import SolMode
from sqlalchemy.ext.asyncio import AsyncEngine
from test_bench_look_tools import _tblt_call, _tblt_value
from test_look_scheduler import (
    _TLSC_JPEG,
    _tlsc_build,
    _tlsc_eventually,
    _tlsc_finding,
    _tlsc_quiet,
    _TlscRig,
)
from test_sessions import FakeConn, _start


@dataclass
class _TllrPort:
    """A robot computer's still port as the broker holds it: it answers every ask, counted."""

    project_id: uuid.UUID
    session_id: uuid.UUID
    part_id: uuid.UUID
    user_id: uuid.UUID
    asks: list[StillMode] = field(default_factory=list)

    async def request(
        self, *, mode: StillMode, at_us: int, count: int, max_width: int, max_height: int
    ) -> tuple[RawStill, ...]:
        self.asks.append(mode)
        return tuple(RawStill(at_us=at_us + n, jpeg=_TLLR_JPEG, index=n) for n in range(count))


_TLLR_JPEG = _TLSC_JPEG


@dataclass
class _TllrRig:
    rig: _TlscRig
    broker: StillBroker
    session: uuid.UUID
    port: _TllrPort

    def status_of(self, session: uuid.UUID | None = None) -> Any:
        return self.rig.scheduler.status(self.rig.project, session or self.session)

    async def look(self, asker: uuid.UUID) -> Any:
        rig = self.rig
        return await rig.scheduler.look_now(
            rig.project, self.session, asker=asker, team_id=rig.team_id, part_id=None,
            question=None, turn=None, turn_id=None, mode=SolMode.EXPERT,
        )  # fmt: skip

    def hook_of(self, owner: uuid.UUID) -> Any:
        rig = self.rig
        hook = rig.scheduler.bound(rig.view(self.session, owner))
        assert hook is not None
        return hook


async def _tllr_session(rig: _TlscRig, owner: uuid.UUID, provider: str) -> uuid.UUID:
    """An active real session of the rig's robot owned by `owner`, with no media connection."""
    subject = BenchSubject(kind="robot", root_id=rig.robot, name="rig", part_ids=[rig.cam1])
    record = await _start(
        rig.manager, rig.project, FakeConn(), mode="real", provider=provider,
        owner_user_id=owner, robot_entity_id=rig.robot, subject=subject,
    )  # fmt: skip
    return uuid.UUID(str(record.id))


@pytest.fixture
async def tllr(
    client: AsyncClient,
    app: FastAPI,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[_TllrRig]:
    rig = await _tlsc_build(client, app, engine, alice_headers, bob_headers, monkeypatch)
    broker = StillBroker()  # the real one: its user check is the only gate
    rig.scheduler.attach(
        manager=rig.manager, media=rig.media, broker=broker,
        artifacts=app.state.artifact_store, captures=None,
    )  # fmt: skip
    session = await _tllr_session(rig, rig.alice_id, "hardware")
    port = _TllrPort(rig.project, session, rig.cam1, rig.alice_id)
    broker.register(port)
    try:
        yield _TllrRig(rig, broker, session, port)
    finally:
        await rig.scheduler.aclose()
        await rig.manager.aclose_all()


async def test_the_owners_robot_session_is_a_camera_session_until_its_port_leaves(
    tllr: _TllrRig,
) -> None:
    rig = tllr.rig
    assert tllr.status_of() is not None
    assert rig.media.get(rig.project, tllr.session) is None  # no local media connection
    answer = rig.scheduler.set_cadence(rig.project, tllr.session, 10)  # the route's 409 path
    assert answer is not None and answer.cadence_s == 10
    assert rig.scheduler.status(uuid.uuid4(), tllr.session) is None  # another project
    tllr.broker.unregister(tllr.port)  # the link closed
    assert tllr.status_of() is None
    assert rig.scheduler.set_cadence(rig.project, tllr.session, 10) is None
    assert tllr.port.asks == [] and rig.gateway.calls == []


async def test_the_owners_look_asks_the_port_and_a_teammates_look_asks_nothing(
    tllr: _TllrRig,
) -> None:
    rig = tllr.rig
    mine = await tllr.look(rig.alice_id)
    assert mine.outcome == "looked"
    assert tllr.port.asks == ["ring"]
    assert rig.calls(tllr.session) == {"look": 1}
    (call,) = rig.gateway.calls
    assert call["user_id"] == rig.alice_id and call["purpose"] == "look"
    theirs = await tllr.look(rig.bob_id)
    assert theirs.outcome == "owner_only"
    asked = await tllr.broker.ask(
        billed_user=rig.bob_id, project_id=rig.project, session_id=tllr.session,
        part_id=rig.cam1, mode="ring", at_us=0, count=3, max_width=1280, max_height=720,
    )  # fmt: skip
    assert asked == ()
    assert tllr.port.asks == ["ring"] and len(rig.gateway.calls) == 1


async def test_a_finding_looks_on_the_owners_robot_camera_and_never_for_a_teammate(
    tllr: _TllrRig,
) -> None:
    rig = tllr.rig
    await tllr.hook_of(rig.bob_id)(rig.robot, [await _tlsc_finding(rig)])
    await _tlsc_quiet(rig)
    assert tllr.port.asks == [] and rig.gateway.calls == []
    await tllr.hook_of(rig.alice_id)(rig.robot, [await _tlsc_finding(rig)])
    await _tlsc_eventually(lambda: rig.calls(tllr.session).get("look") == 1)
    assert tllr.port.asks == ["ring"] and len(rig.gateway.calls) == 1


async def test_a_running_test_arms_the_owners_robot_camera_and_never_a_teammates(
    tllr: _TllrRig,
) -> None:
    rig = tllr.rig
    bus = await _tllr_session(rig, rig.alice_id, "serial")
    mates = await _tllr_session(rig, rig.bob_id, "serial")
    assert rig.scheduler.set_test_running(rig.project, mates, True) is False
    assert rig.scheduler.set_test_running(rig.project, bus, True) is True
    status = tllr.status_of()
    assert status is not None and status.test_running
    assert rig.scheduler.set_test_running(rig.project, tllr.session, True) is True  # itself
    await rig.clock.advance(6)
    assert rig.calls(tllr.session) == {"look": 1}
    assert tllr.port.asks == ["ring"] and len(rig.gateway.calls) == 1


async def test_a_watch_on_the_robot_camera_is_the_owners_only(tllr: _TllrRig) -> None:
    rig = tllr.rig
    start = rig.scheduler.start_watch
    theirs = await start(
        rig.project, tllr.session, asker=rig.bob_id, team_id=rig.team_id, part_id=None, seconds=5
    )
    assert theirs == "owner_only"
    mine = await start(
        rig.project, tllr.session, asker=rig.alice_id, team_id=rig.team_id, part_id=None,
        seconds=5,
    )  # fmt: skip
    assert isinstance(mine, WatchStarted)
    # the watch's task emits its start event (a database write) before it asks for its first
    # still: wait for that ask in real time, as the fake clock does not wait for an unparked task
    await _tlsc_eventually(lambda: "next" in tllr.port.asks)
    await rig.clock.advance(1)
    assert "next" in tllr.port.asks and "ring" not in tllr.port.asks
    assert rig.gateway.calls == []


async def test_the_watch_tool_refuses_a_part_that_is_no_port_of_the_robot_session(
    tllr: _TllrRig,
) -> None:
    rig = tllr.rig
    args = {"session_id": str(tllr.session), "part_id": str(rig.encoder), "seconds": 5}
    refused = _tblt_value(await _tblt_call(rig, WATCH, args))
    assert refused["watch_id"] is None and refused["note"] == LOOK_WORDS["not_found"]
    started = _tblt_value(await _tblt_call(rig, WATCH, {**args, "part_id": str(rig.cam1)}))
    assert started["watch_id"] is not None
    assert rig.gateway.calls == []
