"""SOLUSDEV-326 P8-T10: `hardware.run_routine` and `hardware.routine_running` registration behind
the servo-bus opt-in, and the app wiring around them (fan-out, shutdown order, orphan expiry)."""

from __future__ import annotations

import uuid
from contextlib import AsyncExitStack
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from solus_api import main
from solus_api.agent import execution_policy
from solus_api.agent.command_auto import AUTO_TOOLS
from solus_api.agent.modes import ActionMode, build_mode_dispatch
from solus_api.agent.research import SERVER_DRIVEN_TOOLS, model_visible, withhold_server_driven
from solus_api.agent.runtime import build_sol_registry
from solus_api.agent.tools import ToolRegistry
from solus_api.agent.tools import hardware_card_registry as reg
from solus_api.agent.tools.hardware_bus_names import ROUTINE_RUNNING, RUN_ROUTINE
from solus_api.agent.tools.shapes import ToolCall, ToolResult
from solus_api.graph.live import LiveHub
from solus_api.hardware.guided import OPERATIONS
from solus_api.hardware.routines import ROUTINES
from solus_api.livebench.findings.raised_fanout import RAISED
from solus_api.livebench.sessions import SessionView

ROUTINE_TOOLS = (RUN_ROUTINE, ROUTINE_RUNNING)


HOST = reg.RoutineHost(
    bench_sessions=object(), captures=object(), artifacts=object(), ttl_seconds=77
)


def _sol_registry(*, bus_writes: bool, host: reg.RoutineHost | None = HOST) -> ToolRegistry:
    return build_sol_registry(
        MagicMock(),
        uuid.uuid4(),
        user_id=uuid.uuid4(),
        hardware_local=object(),
        graph_hub=LiveHub(),
        hardware_bus_writes=bus_writes,
        routine_host=host,
    )


def test_both_tools_register_only_with_the_opt_in() -> None:
    off = {d.name for d in _sol_registry(bus_writes=False).list()}
    on = {d.name for d in _sol_registry(bus_writes=True).list()}
    assert not set(ROUTINE_TOOLS) & off
    assert set(ROUTINE_TOOLS) <= on


def test_bus_writes_without_a_watcher_host_register_no_routine_tool() -> None:
    names = {d.name for d in _sol_registry(bus_writes=True, host=None).list()}
    assert not set(ROUTINE_TOOLS) & names
    assert "hardware.bus_write" in names  # the rest of the bus tools are unaffected


def test_the_card_is_listed_before_the_host_cards_and_the_row_is_not_a_card() -> None:
    cards = reg.HARDWARE_CARDS
    assert cards[cards.index(RUN_ROUTINE) - 1] == "hardware.save_calibration"
    assert cards.index(RUN_ROUTINE) < cards.index("hardware.connect_host")  # before the host cards
    assert ROUTINE_RUNNING not in cards


def test_the_registered_card_binds_the_hosts_app_state() -> None:
    host = HOST
    found: Any = {t.descriptor.name: t for t in _sol_registry(bus_writes=True).tools()}
    tool = found[RUN_ROUTINE]
    assert tool.bench_sessions is host.bench_sessions
    assert tool.captures is host.captures
    assert tool.artifacts is host.artifacts
    assert tool.ttl_seconds == 77


def test_the_row_is_server_driven_and_never_offered() -> None:
    assert ROUTINE_RUNNING in SERVER_DRIVEN_TOOLS
    registry = _sol_registry(bus_writes=True)
    assert ROUTINE_RUNNING in {d.name for d in registry.list()}
    offered = {d.name for d in model_visible(registry.list())}
    assert ROUTINE_RUNNING not in offered and RUN_ROUTINE in offered


async def test_a_model_call_to_the_row_is_an_unknown_tool() -> None:
    reached: list[str] = []

    async def inner(call: ToolCall) -> ToolResult:
        reached.append(call.tool)
        return ToolResult.success(call.call_id, {})

    result = await withhold_server_driven(inner)(ToolCall(tool=ROUTINE_RUNNING, args={}))
    assert not result.ok and reached == []
    assert result.error is not None and "No tool named" in result.error.message


def test_neither_tool_is_on_an_auto_run_list_or_owned() -> None:
    assert not set(ROUTINE_TOOLS) & set(AUTO_TOOLS)
    assert not set(ROUTINE_TOOLS) & set(execution_policy._ONSHAPE)
    assert not set(ROUTINE_TOOLS) & set(execution_policy._BRIDGE_SCHEMAS)
    for tool in _sol_registry(bus_writes=True).tools():
        if tool.descriptor.name in ROUTINE_TOOLS:
            for family in ("onshape", "machine", "command", "bridge"):
                execution_policy.register_owned_routine(tool, family=family)
            assert getattr(tool, "_build_authority", None) is None


async def test_the_card_has_complete_previews_and_guide_mode_refuses_it() -> None:
    registry = _sol_registry(bus_writes=True)
    tools = {t.descriptor.name: t for t in registry.tools()}
    for name in ROUTINE_TOOLS:
        tool = tools[name]
        assert tool.descriptor.requires_confirmation is True
        assert getattr(tool, "requires_complete_preview", False) is True
        assert callable(getattr(tool, "preview", None))
    ran: list[str] = []

    async def inner(call: ToolCall) -> ToolResult:
        ran.append(call.tool)
        return ToolResult.success(call.call_id, {})

    guide = build_mode_dispatch(ActionMode.GUIDE, registry.list(), inner, registry=registry)
    for name in ROUTINE_TOOLS:
        assert not (await guide(ToolCall(tool=name, args={}, call_id="g"))).ok
    assert ran == []


# ---------------------------------------------------------------------------- app wiring


async def test_start_expires_orphaned_routine_rows_and_shutdown_ends_routines_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    for name in ("expire_orphaned_steps", "expire_orphaned_routine_rows"):

        async def fake(maker: Any, _name: str = name) -> int:
            calls.append(_name)
            return 0

        monkeypatch.setattr(main, name, fake)

    async def end_routines(reason: str) -> None:
        calls.append(f"routines:{reason}")

    async def end_operations(reason: str) -> None:
        calls.append(f"operations:{reason}")

    async def sessions_close() -> None:
        calls.append("sessions_closed")

    monkeypatch.setattr(ROUTINES, "end_all", end_routines)
    monkeypatch.setattr(OPERATIONS, "end_all", end_operations)
    monkeypatch.setattr(main, "watcher_wanted", lambda *_: True)
    served = SimpleNamespace(state=SimpleNamespace(bench_local=object(), sessionmaker=object()))

    async with AsyncExitStack() as cleanup:
        cleanup.push_async_callback(sessions_close)  # what lifespan pushes before the lifecycle
        await main._guided_lifecycle(served, SimpleNamespace(app_env="dev"), cleanup)  # type: ignore[arg-type]
        assert calls == ["expire_orphaned_steps", "expire_orphaned_routine_rows"]
    assert calls.index("sessions_closed") > calls.index("routines:restart")
    assert "operations:restart" in calls


async def test_a_raised_warning_reaches_a_routine_through_the_sessions_on_raised() -> None:
    project, robot = uuid.uuid4(), uuid.uuid4()
    narrated: list[Any] = []
    heard: list[Any] = []

    async def narrate(r: uuid.UUID, ids: list[uuid.UUID]) -> None:
        narrated.append(ids)

    async def routine(r: uuid.UUID, ids: list[uuid.UUID]) -> None:
        heard.append((r, ids))

    narrator = SimpleNamespace(bound=lambda view: narrate)
    served = SimpleNamespace(state=SimpleNamespace(narrator=narrator))
    view = SessionView(project, uuid.uuid4(), robot, uuid.uuid4(), {})  # a routine's own session
    off = RAISED.listen(project, robot, routine)
    try:
        found = [uuid.uuid4()]
        on_raised = main.session_on_raised(served, view)  # type: ignore[arg-type]
        assert on_raised is not None
        await on_raised(robot, found)
    finally:
        off()
    assert narrated == [found] and heard == [(robot, found)]
    ownerless = SessionView(project, uuid.uuid4(), robot, None, {})
    assert main.session_on_raised(served, ownerless) is None  # type: ignore[arg-type]


async def test_each_app_holds_its_own_host_and_only_with_the_opt_in_and_a_watcher(
    settings: Any, engine: Any
) -> None:
    off = main.create_app(settings=settings, engine=engine)
    assert off.state.routine_host is None  # opt-in off
    on = main.create_app(
        settings=settings.model_copy(update={"hardware_bus_writes": True}), engine=engine
    )
    other = main.create_app(
        settings=settings.model_copy(update={"hardware_bus_writes": True}), engine=engine
    )
    host = on.state.routine_host
    assert host is not None
    assert host.bench_sessions is on.state.bench_sessions
    assert host.captures is on.state.bench_runs
    assert host.artifacts is on.state.artifact_store
    assert host.ttl_seconds == settings.artifact_ttl_seconds
    assert other.state.routine_host is not host  # nothing leaks between apps
    assert other.state.routine_host.captures is other.state.bench_runs
    assert off.state.routine_host is None  # a later app did not bind the first


async def test_no_watcher_means_no_host(
    settings: Any, engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "watcher_wanted", lambda *a: False)
    app = main.create_app(
        settings=settings.model_copy(update={"hardware_bus_writes": True}), engine=engine
    )
    assert app.state.routine_host is None
