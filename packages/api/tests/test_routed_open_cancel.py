"""SOLUSDEV-330 P12 write wave: a cancelled open never leaks the bus handle (W4c item A).

`asyncio.to_thread` cannot stop its thread: when the awaiting task is cancelled while an adapter
opens, the open still finishes and returns a handle. `bus_route.open_bus_owned` closes that handle
off the loop (a routed handle's keepalive stops with it), so the adapter is free for the next open.
The open blocks on an event the test releases; every wait is bounded; these cases are DB-free.
Item E: no tool holds a database session while the relay is measured (a session spy).
"""
# ruff: noqa: F401, F811 — the rigs' fixtures are imported into this namespace for pytest to find

from __future__ import annotations

import asyncio
import contextlib
import threading
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from conftest import add_member, bearer, me
from hardware_host_rig import _hc_park, hc_identity, hc_keys, hc_room
from httpx import AsyncClient
from livebench.stream.routed_bus import RoutedHandle
from solus_api.agent.confirmations import CONFIRMATION_TTL
from solus_api.agent.tools import hardware_calibration as cal
from solus_api.agent.tools.hardware_bus_names import BUS_WRITE, RUN_GUIDED, SAVE_CALIBRATION
from solus_api.agent.tools.hardware_bus_write import BusWrite
from solus_api.agent.tools.hardware_guided import RunGuided
from solus_api.agent.tools.hardware_guided_step import GuidedStepTool
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.graph.live import LiveHub
from solus_api.livebench.robot_link import bus_route
from solus_api.livebench.sessions import DeviceBusyError
from solus_api.models import ConfirmationStatus, ToolConfirmation, utcnow
from solus_api.routers import sol_confirmations
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine
from test_bus_route import _tbr_spy, tbr_hosts, tbr_lap, tbr_switch_on
from test_hardware_bus_gate import REF
from test_hardware_cards import _approve, _factory
from test_hardware_guided_card import conversation_of, park_guided
from test_hardware_guided_step import press
from test_hardware_routed_writes import (
    OP,
    TORQUE,
    _thrw_mine,
    _thrw_operations,
    _ThrwChannel,
    _ThrwClock,
    _ThrwFacade,
    thrw_laptop,
    thrw_rig,
)
from test_hardware_save_calibration import READINGS, keep
from test_sol import _project
from test_ssh_hosts import World

_TROC_WAIT_S = 5.0
_TROC_REF = "usb:TROC"
_TROC_ROUTE = {
    "brain_id": "00000000-0000-0000-0000-00000000b0c1",
    "fingerprint": "SHA256:troc",
    "host": "troc-host",
    "user": "troc-user",
    "port": 2222,
}


class _TrocHandle:
    """An open bus: `close` frees the adapter, once."""

    def __init__(self, local: _TrocLocal) -> None:
        self.local, self.device_ref, self.closes = local, _TROC_REF, 0
        self.closed = threading.Event()

    def close(self) -> None:
        self.closes += 1
        self.local.held = False
        self.closed.set()


class _TrocClock:
    def mono_clock(self) -> dict[str, float]:
        return {"slowest_ms": 1.0, "best_ms": 1.0}


class _TrocChannel:
    def strayed(self) -> bool:
        return False


class _TrocLocal:
    """An adapter that is held while a handle is open; the open blocks until `release`."""

    def __init__(self, *, routed: bool = False) -> None:
        self.routed, self.held = routed, False
        self.opening, self.release = threading.Event(), threading.Event()
        self.error: Exception | None = None
        self.handles: list[Any] = []

    def hosts(self) -> SimpleNamespace:
        return SimpleNamespace(host=lambda target, fingerprint: SimpleNamespace(target=target))

    def open_bus(self, ref: str, driver_id: str, params: Any, **who: Any) -> Any:
        if self.held:
            raise DeviceBusyError(ref, "bus_operation")
        self.opening.set()
        assert self.release.wait(_TROC_WAIT_S)
        if self.error is not None:
            raise self.error
        self.held = True
        inner = _TrocHandle(self)
        handle: Any = inner
        if self.routed:
            handle = RoutedHandle(
                cast(Any, inner), cast(Any, _TrocClock()), cast(Any, _TrocChannel())
            )
        self.handles.append(handle)
        return handle


def _troc_facade(monkeypatch: pytest.MonkeyPatch, local: _TrocLocal) -> None:
    """The routed facade is the same fake adapter (its handles are real `RoutedHandle`s)."""
    module = SimpleNamespace(RoutedLocal=lambda _l, _h: local, RELAY_DELAY_MAX_MS=100)
    monkeypatch.setattr(bus_route, "_routed", lambda: module)


def _troc_target(route: dict[str, Any] | None) -> SimpleNamespace:
    return SimpleNamespace(
        device_ref=_TROC_REF,
        driver_id="drv",
        params={},
        route=route,
        stamp=lambda: {"identity": {}},
    )


async def _troc_cancel_mid_open(local: _TrocLocal, opening: Awaitable[Any]) -> None:
    """Start `opening`, cancel it while the adapter opens, then let the open finish."""
    task = asyncio.ensure_future(opening)
    assert await asyncio.to_thread(local.opening.wait, _TROC_WAIT_S)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, _TROC_WAIT_S)
    assert local.handles == []  # the open is still running in its thread
    local.release.set()


async def _troc_closed(local: _TrocLocal) -> _TrocHandle:
    async with asyncio.timeout(_TROC_WAIT_S):
        while not local.handles:
            await asyncio.sleep(0.01)
    handle = local.handles[0]
    inner: _TrocHandle = handle._handle if local.routed else handle  # noqa: SLF001
    assert await asyncio.to_thread(inner.closed.wait, _TROC_WAIT_S)
    return inner


def _troc_open(local: _TrocLocal, route: dict[str, Any] | None) -> Awaitable[Any]:
    who = {"project_id": uuid.uuid4(), "user_id": uuid.uuid4()}
    return bus_route.open_bus_owned(local, route, _TROC_REF, "drv", {}, **who)


@pytest.mark.parametrize("routed", [False, True])
async def test_a_cancel_during_the_open_closes_the_handle_and_frees_the_adapter(
    monkeypatch: pytest.MonkeyPatch, routed: bool
) -> None:
    local = _TrocLocal(routed=routed)
    _troc_facade(monkeypatch, local)
    await _troc_cancel_mid_open(local, _troc_open(local, _TROC_ROUTE if routed else None))
    inner = await _troc_closed(local)
    assert inner.closes == 1 and local.held is False
    if routed:
        assert local.handles[0]._stop.is_set()  # noqa: SLF001 - the keepalive stopped
    again = await _troc_open(local, _TROC_ROUTE if routed else None)  # no DeviceBusyError
    await asyncio.to_thread(again.close)


async def test_an_open_that_raises_after_the_cancel_leaks_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local = _TrocLocal()
    local.error = OSError("gone")
    await _troc_cancel_mid_open(local, _troc_open(local, None))
    await asyncio.sleep(0.05)
    assert local.handles == [] and local.held is False


async def test_an_open_that_is_not_cancelled_returns_its_handle_open() -> None:
    local = _TrocLocal()
    local.release.set()
    handle = await _troc_open(local, None)
    assert handle.closes == 0 and local.held is True
    await asyncio.to_thread(handle.close)


def _troc_tool_opens(local: _TrocLocal) -> list[Callable[[], Awaitable[Any]]]:
    """The one open of each write tool, toward an adapter here."""
    who = (cast(Any, None), uuid.uuid4(), uuid.uuid4(), local, LiveHub())
    target = _troc_target(None)
    write = BusWrite(*who)
    return [
        lambda: write._write_held({"target": {"identity": {}}}, target),  # noqa: SLF001
        lambda: cal.SaveCalibration(*who)._open(cast(Any, target)),  # noqa: SLF001
        lambda: RunGuided(*who)._open(cast(Any, target)),  # noqa: SLF001
    ]


@pytest.mark.parametrize("which", [0, 1, 2], ids=["bus_write", "save_calibration", "run_guided"])
async def test_each_write_tool_closes_a_handle_whose_open_was_cancelled(which: int) -> None:
    local = _TrocLocal()
    await _troc_cancel_mid_open(local, _troc_tool_opens(local)[which]())
    assert (await _troc_closed(local)).closes == 1 and local.held is False


# --- no database session is open while the relay is measured (W4c item E) ---------------------
# (here, not in test_hardware_routed_writes.py: that file is at the 800-line bound)


class _TrocSessions:
    """The tools' session factory, counting the sessions open right now."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.real, self.open = _factory(engine), 0
        self.seen: list[int] = []  # `open` at each relay measurement

    def __call__(self) -> Any:
        return self._one()

    @contextlib.asynccontextmanager
    async def _one(self) -> AsyncIterator[Any]:
        self.open += 1
        try:
            async with self.real() as session:
                yield session
        finally:
            self.open -= 1


_TROC_STEPS = [{"title": "Off", "say": "Turn it off.", "primary": "Done", "write": "torque_off"}]


def _troc_registry(spy: _TrocSessions, w: World, local: Any) -> ToolRegistry:
    registry, who = ToolRegistry(), (cast(Any, spy), w.project.id, w.owner.id, local, LiveHub())
    for tool in (BusWrite(*who), RunGuided(*who), cal.SaveCalibration(*who)):
        registry.register(tool)
    registry.register(GuidedStepTool(cast(Any, spy), w.project.id, w.owner.id))
    return registry


def _troc_channel_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rig's channel as `RoutedHandle` asks it since c225c9f7 (`step`, `forgive`)."""

    @contextlib.contextmanager
    def step(channel: _ThrwChannel, kind: str) -> Iterator[int]:
        yield 0

    monkeypatch.setattr(_ThrwChannel, "step", step, raising=False)
    monkeypatch.setattr(_ThrwChannel, "forgive", lambda channel, before: None, raising=False)


@pytest.mark.usefixtures("switch_on")
@pytest.mark.parametrize("name", [BUS_WRITE, RUN_GUIDED, SAVE_CALIBRATION])
async def test_no_session_is_open_while_the_relay_is_measured_at_park_and_approval(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: Any,
    laptop: Any,
    rig: Any,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    robot, _ = await _thrw_mine(hc_room, hc_keys, hosts)
    spy = _TrocSessions(engine)
    measure, clock = _ThrwFacade.relay_delay, _ThrwClock.mono_clock

    def measured(facade: _ThrwFacade, ref: str) -> dict[str, int]:
        spy.seen.append(spy.open)
        return measure(facade, ref)

    def clocked(host: _ThrwClock) -> dict[str, float]:
        spy.seen.append(spy.open)
        return clock(host)

    monkeypatch.setattr(_ThrwFacade, "relay_delay", measured)
    monkeypatch.setattr(_ThrwClock, "mono_clock", clocked)
    _troc_channel_steps(monkeypatch)
    registry = _troc_registry(spy, hc_room, laptop)
    keep(OP, hc_room.owner.id, hc_room.project.id, READINGS)
    table: dict[str, dict[str, Any]] = {
        BUS_WRITE: TORQUE,
        RUN_GUIDED: {"device_ref": REF, "steps": _TROC_STEPS},
        SAVE_CALIBRATION: {"robot_id": str(robot.id), "operation_id": OP},
    }
    args = table[name]
    conversation = await conversation_of(hc_room)
    if name == RUN_GUIDED:
        parked = await park_guided(engine, registry, hc_room, conversation, args)
    else:
        parked = await _hc_park(engine, registry, hc_room, name, args)
    approved = await _approve(engine, registry, parked, hc_room.project.id, hc_room.owner.id)
    assert approved.ok, approved.error
    if name == RUN_GUIDED:  # the step that writes is measured before it is pressed (item C)
        await press(engine, registry, hc_room)  # its check may refuse: the delay was measured first
    assert len(spy.seen) == (3 if name == RUN_GUIDED else 2) and set(spy.seen) == {0}


# --- a viewer is refused by the decide route's role gate before any tool runs (W4c item F) ----
# (here, not in test_bus_route.py: that file is at the 800-line bound)

_TROC_VIEWER = {"sub": "00000000-0000-0000-0000-0000000b5e01", "email": "troc-viewer@example.com"}


async def test_a_viewer_approving_their_own_bus_write_card_gets_403_and_nothing_runs(
    client: AsyncClient, alice_headers: dict[str, str], db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    team, project = await _project(client, alice_headers)
    viewer = bearer(_TROC_VIEWER["sub"], _TROC_VIEWER["email"])
    await add_member(client, alice_headers, viewer, _TROC_VIEWER, team["id"], role="viewer")
    row = ToolConfirmation(
        project_id=uuid.UUID(project["id"]),
        team_id=uuid.UUID(team["id"]),
        user_id=uuid.UUID((await me(client, viewer))["id"]),
        tool=BUS_WRITE,
        args=dict(TORQUE),
        summary="Turn torque off",
        expires_at=utcnow() + CONFIRMATION_TTL,
    )
    db.add(row)
    await db.commit()
    row_id, decided = row.id, list[Any]()

    async def decide(*args: Any, **kwargs: Any) -> None:
        decided.append(args)  # reached only past the role gate

    monkeypatch.setattr(sol_confirmations, "decide_confirmation", decide)
    seen = _tbr_spy(monkeypatch)  # the gate's binding query
    url = f"/api/v1/projects/{project['id']}/sol/confirmations/{row_id}"
    response = await client.post(url, headers=viewer, json={"decision": "approve"})
    assert response.status_code == 403, response.text
    db.expire_all()
    status = await db.scalar(select(ToolConfirmation.status).where(ToolConfirmation.id == row_id))
    assert status is ConfirmationStatus.PENDING and decided == [] and seen == []
