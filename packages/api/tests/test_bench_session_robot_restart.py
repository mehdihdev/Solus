"""SOLUSDEV-330 P10-14: the bench service over a robot computer (P10 spec 1.14's five edits).

A robot with a robot computer is planned with `computers=True` and `link_planning.plan_links`;
its `SessionOpening` carries the `LinkRunner` and `routed`, so a partial attach prepares the
computer again the same way and both restart checks ask the runner: a serial board read through
the relay that restarts on open is held to the restart approval exactly as a laptop board is,
and an error from the computer counts as restarting. SOL's start (`planned_restart`, then
`open_bench_session`) spawns the streamer once and takes one start token. A servo bus behind the
computer that is not quiet at its open is refused with R6's session sentence, and its adapter's
ref is still the session's (K24 (d)).
"""

# ruff: noqa: F401, F811 — the rig's fixtures are imported into this namespace for pytest to find
from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from hardware_host_rig import HcKey, hc_identity, hc_keys, hc_room
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench import bench_session_service as bss
from solus_api.livebench.bench_router import BenchSessionIn
from solus_api.livebench.bench_subject_types import BenchDeps
from solus_api.livebench.looks.still_broker import still_broker_of
from solus_api.livebench.robot_link import link_planning as lp
from solus_api.livebench.robot_link.link_connection import RobotLinkConnection
from solus_api.livebench.robot_link.link_offer import OfferCamera, OfferPlan
from solus_api.livebench.robot_link.link_stills import robot_stills_factory
from solus_api.models import GraphEntity
from test_bench_session_service import _SvcManager
from test_link_planning import (
    LAPTOP,
    STREAMS,
    TlpHosts,
    TlpLocal,
    TlpStreams,
    tlp_actor,
    tlp_behind,
    tlp_bound,
    tlp_card,
    tlp_hosts,
    tlp_local,
    tlp_peer,
    tlp_robot,
    tlp_streams,
)
from test_ssh_hosts import World

pytestmark = pytest.mark.skipif(
    __import__("shutil").which("ssh-keygen") is None, reason="ssh-keygen missing"
)


@pytest.fixture
async def tbr_manager() -> AsyncIterator[_SvcManager]:
    manager = _SvcManager()
    try:
        yield manager
    finally:
        await manager.aclose_all()


def _tbr_deps(local: TlpLocal, manager: _SvcManager) -> BenchDeps:
    return BenchDeps(local=local, settings=None, manager=manager, captures=None, artifacts=None,
                     hub=None)  # fmt: skip


def _tbr_body(robot: uuid.UUID) -> BenchSessionIn:
    return BenchSessionIn.model_validate(
        {"mode": "real", "config": {"provider": "robot", "robot_entity_id": str(robot)}}
    )


def _tbr_scope(w: World) -> Any:
    return bind_scope(GraphReadScope(w.project.id, viewer_id=w.owner.id))


async def test_a_relayed_board_that_restarts_is_parked_as_a_laptop_board_is(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams, tbr_manager: _SvcManager,
) -> None:  # fmt: skip
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts, LAPTOP,
                            tlp_behind("usb_serial", "RELAY1"))  # fmt: skip
    await tlp_card(hc_room, rover.brain)
    tlp_streams.restarts = {"usb:RELAY1": True}
    deps, actor = _tbr_deps(tlp_local, tbr_manager), tlp_actor(hc_room)

    with _tbr_scope(hc_room):
        planned = await bss.planned_restart(deps, hc_room.db, actor, _tbr_body(rover.robot))
        with pytest.raises(APIError) as refused:
            await bss.open_bench_session(deps, hc_room.db, actor, _tbr_body(rover.robot),
                                         restart="refuse")  # fmt: skip

    assert planned == bss.RestartPlan(refs=("usb:RELAY1",), subject_name="Rover")
    assert (refused.value.status_code, refused.value.code) == (409, "restart_required")
    assert refused.value.details == [{"device_ref": "usb:RELAY1"}]
    assert "spawn" not in tlp_streams.names() and "open_relayed" not in tlp_streams.names()
    assert tbr_manager.list(hc_room.project.id) == []


async def test_an_error_from_the_computer_counts_as_restarting(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams, tbr_manager: _SvcManager,
) -> None:  # fmt: skip
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts, tlp_behind("usb_serial", "RELAY1"))
    await tlp_card(hc_room, rover.brain)
    tlp_streams.restarts = {"usb:RELAY1": OSError("the relay went away")}
    deps = _tbr_deps(tlp_local, tbr_manager)

    with _tbr_scope(hc_room):
        planned = await bss.planned_restart(deps, hc_room.db, tlp_actor(hc_room),
                                            _tbr_body(rover.robot))  # fmt: skip

    assert planned.refs == ("usb:RELAY1",)


async def test_a_partial_attach_prepares_the_computer_again_with_the_same_routing(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
) -> None:  # fmt: skip
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts, LAPTOP,
                            tlp_behind("usb_serial", "RELAY1"))  # fmt: skip
    await tlp_card(hc_room, rover.brain)
    root = await hc_room.db.get(GraphEntity, rover.robot)
    assert root is not None
    actor = tlp_actor(hc_room)

    with _tbr_scope(hc_room):
        opening = await bss._hardware_opening(tlp_local, hc_room.db, actor, root)
        narrowed = await bss._narrowed(
            tlp_local, actor, opening, frozenset({rover.ref, "usb:RELAY1"})
        )

    assert isinstance(opening.runner, lp.LinkRunner) and opening.routed == {rover.ref: None}
    assert opening.refs == frozenset({rover.ref, "usb:AAA", "usb:RELAY1"})
    assert narrowed.refs == frozenset({rover.ref, "usb:RELAY1"})
    assert narrowed.runner is opening.runner and narrowed.routed == opening.routed
    assert narrowed.device is not None and "unreachable" not in narrowed.device


async def test_a_robot_with_no_computer_is_planned_with_the_local_runner_itself(
    hc_room: World, tlp_local: TlpLocal, tbr_manager: _SvcManager
) -> None:
    from fixtures.fake_arm import seed_fake_arm

    arm = await seed_fake_arm(hc_room.db, hc_room.project.id, user_id=None)
    root = await hc_room.db.get(GraphEntity, arm.robot)
    assert root is not None
    with _tbr_scope(hc_room):
        opening = await bss._hardware_opening(tlp_local, hc_room.db, tlp_actor(hc_room), root)
    assert opening.runner is tlp_local and opening.routed is None


async def test_sols_start_plans_twice_and_spawns_once(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams, tbr_manager: _SvcManager, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts)
    await tlp_card(hc_room, rover.brain)
    taken: list[uuid.UUID] = []
    real_take = lp.LINK_STARTS.take

    def take(user: uuid.UUID) -> int | None:
        taken.append(user)
        return real_take(user)

    monkeypatch.setattr(lp.LINK_STARTS, "take", take)
    deps, actor, body = (
        _tbr_deps(tlp_local, tbr_manager),
        tlp_actor(hc_room),
        _tbr_body(rover.robot),
    )

    async with tlp_peer(monkeypatch):
        with _tbr_scope(hc_room):
            planned = await bss.planned_restart(deps, hc_room.db, actor, body)
            assert taken == [] and "spawn" not in tlp_streams.names()
            started = await bss.open_bench_session(deps, hc_room.db, actor, body,
                                                   restart="approved")  # fmt: skip
        try:
            assert planned.refs == ()
            assert tlp_streams.names().count("spawn") == 1 and taken == [hc_room.owner.id]
            assert started.record.status == "active"
            assert tbr_manager.started[-1]["device_refs"] == frozenset({rover.ref})
        finally:
            await tbr_manager.aclose_all()


async def test_a_servo_bus_not_quiet_at_its_open_is_refused_and_its_ref_is_the_sessions(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams, tbr_manager: _SvcManager, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """R6 (P12-15) and K24 (d): a byte waited on the servo bus at its open; the adapter's ref is
    in the session's `device_refs`, its row says R6's session sentence, the link opens."""
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts,
                            tlp_behind("usb_serial", "SERVO1", "servo-bus"))  # fmt: skip
    await tlp_card(hc_room, rover.brain)
    tlp_streams.relayed_error = STREAMS.RemoteBusRefusedError(STREAMS.SERVO_BUS_REFUSAL)
    deps, actor = _tbr_deps(tlp_local, tbr_manager), tlp_actor(hc_room)

    async with tlp_peer(monkeypatch):
        with _tbr_scope(hc_room):
            started = await bss.open_bench_session(deps, hc_room.db, actor,
                                                   _tbr_body(rover.robot))  # fmt: skip
        try:
            device = started.record.device
            assert device is not None
            assert device["unreachable"] == [
                {"device_ref": "usb:SERVO1", "error": STREAMS.SERVO_BUS_REFUSAL}
            ]
            assert tbr_manager.started[-1]["device_refs"] == frozenset({rover.ref, "usb:SERVO1"})
        finally:
            await tbr_manager.aclose_all()


# ------------------- K31 (c): the session's id reaches the link before it opens, for its stills


def _tbr_asked(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, Any, Any]]:
    """Every `session_for` the bench service asks: (runner, the id given, the answer)."""
    asked: list[tuple[Any, Any, Any]] = []
    real = lp.session_for

    def spy(runner: Any, session_id: uuid.UUID | None = None) -> uuid.UUID | None:
        answer = real(runner, session_id)
        asked.append((runner, session_id, answer))
        return answer

    monkeypatch.setattr(lp, "session_for", spy)
    return asked


async def test_a_robot_cameras_stills_port_is_its_sessions_for_the_owner_and_ends_with_it(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_bound: Any, tbr_manager: _SvcManager, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The id the manager starts the session with is the one the runner gave the link's stills
    factory, with the session's owner as its user; the camera's port is registered under that
    session once the link opened and gone once the session stopped. No ssh, no socket."""
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts)
    await tlp_card(hc_room, rover.brain)
    cam = uuid.uuid4()

    async def plan(_self: Any, *_a: Any) -> OfferPlan:
        return OfferPlan(rover.ref, 64, cameras=(OfferCamera("/dev/video0", cam, "cam-front"),))

    async def landing(_self: Any) -> frozenset[uuid.UUID]:
        return frozenset({cam})

    monkeypatch.setattr(lp._LpPlanner, "plan", plan)
    monkeypatch.setattr(lp._LpPlanner, "landing", landing)
    made: list[dict[str, Any]] = []

    def factory(broker: Any, **kwargs: Any) -> Any:
        made.append(kwargs)
        return robot_stills_factory(broker, **kwargs)

    monkeypatch.setattr(lp, "robot_stills_factory", factory, raising=False)
    broker, project = still_broker_of(tlp_bound), hc_room.project.id
    deps = _tbr_deps(tlp_local, tbr_manager)

    async with tlp_peer(monkeypatch):
        with _tbr_scope(hc_room):
            started = await bss.open_bench_session(deps, hc_room.db, tlp_actor(hc_room),
                                                   _tbr_body(rover.robot))  # fmt: skip
        session = started.record.id
        try:
            assert tbr_manager.started[-1]["session_id"] == session
            assert made == [{"user_id": hc_room.owner.id, "project_id": project,
                             "session_id": session}]  # fmt: skip
            assert broker.has_port(project, session, cam)
        finally:
            await tbr_manager.stop(project, session)
        assert not broker.has_port(project, session, cam)


async def test_a_laptop_session_passes_no_id_and_the_manager_mints_one(
    hc_room: World, tlp_local: TlpLocal, tbr_manager: _SvcManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from fixtures.fake_arm import seed_fake_arm

    asked = _tbr_asked(monkeypatch)
    arm = await seed_fake_arm(hc_room.db, hc_room.project.id, user_id=None)
    deps = _tbr_deps(tlp_local, tbr_manager)

    with _tbr_scope(hc_room):
        started = await bss.open_bench_session(deps, hc_room.db, tlp_actor(hc_room),
                                               _tbr_body(arm.robot))  # fmt: skip

    assert asked == [(tlp_local, None, None)]
    assert tbr_manager.started[-1]["session_id"] is None
    assert isinstance(started.record.id, uuid.UUID)
    assert "_session" not in vars(tlp_local)  # the plain runner is not touched


async def test_an_attach_to_the_callers_session_tells_the_runner_that_sessions_id(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams, tbr_manager: _SvcManager, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts)
    await tlp_card(hc_room, rover.brain)
    asked = _tbr_asked(monkeypatch)
    deps, actor, body = (
        _tbr_deps(tlp_local, tbr_manager),
        tlp_actor(hc_room),
        _tbr_body(rover.robot),
    )

    async with tlp_peer(monkeypatch):
        with _tbr_scope(hc_room):
            first = await bss.open_bench_session(deps, hc_room.db, actor, body)
            again = await bss.open_bench_session(deps, hc_room.db, actor, body)
        try:
            session = first.record.id
            assert again.attached and again.record.id == session
            [(opened, none, minted), (attached, given, answer)] = asked
            assert isinstance(opened, lp.LinkRunner) and none is None and minted == session
            assert isinstance(attached, lp.LinkRunner) and attached is not opened
            assert given == answer == session
            assert tlp_streams.names().count("spawn") == 1
        finally:
            await tbr_manager.aclose_all()
