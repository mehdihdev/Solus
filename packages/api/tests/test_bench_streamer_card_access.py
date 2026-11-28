"""SOLUSDEV-330 P10-17: who may reach `bench.install_streamer` (P10 spec 1.18, decision 17).

It registers only beside a local runner (never on production), carries a static
`requires_confirmation`, is on no auto-run list, is refused in Guide, and its gate refuses a
teammate who did not connect the computer, a root login and another team before anything is
parked or any probe runs on the robot.
"""

# ruff: noqa: F401, F811 — the rig's fixtures are imported into this namespace for pytest to find
from __future__ import annotations

import shutil
import uuid
from typing import Any
from unittest.mock import MagicMock

import pytest
from hardware_host_rig import HcHosts, HcKey, hc_fake, hc_identity, hc_keys, hc_room
from solus_api.agent.command_auto import AUTO_TOOLS
from solus_api.agent.command_gate import COMMAND_TOOLS
from solus_api.agent.dynamic_gate import registered_tool
from solus_api.agent.execution_policy import _BRIDGE_SCHEMAS, _ONSHAPE, register_owned_routine
from solus_api.agent.modes import DIRECT_WRITE_TOOLS, ActionMode, build_mode_dispatch
from solus_api.agent.tools.bench_registration import register_bench_tools
from solus_api.agent.tools.bench_tool_types import BENCH_CARDS
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode, ToolResult
from solus_api.graph.live import LiveHub
from solus_api.hardware.device_watch import watcher_wanted
from solus_api.hardware.in_graph import set_in_graph
from solus_api.hardware.ssh_hosts import holding_robots
from solus_api.livebench.robot_link.link_types import INSTALL_STREAMER
from solus_api.models import User
from solus_api.services.machines import MachineIn, upsert_machine
from sqlalchemy.ext.asyncio import AsyncEngine
from test_bench_registration import _br_deps, _br_registry
from test_bench_streamer_card import (
    _tbsc_park,
    _tbsc_refused,
    _tbsc_rows,
    _tbsc_seed,
    _tbsc_tools,
    _TbscStreams,
    tbsc_model_calls,
    tbsc_streams,
)
from test_ssh_hosts import World, _team_project

pytestmark = pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="ssh-keygen missing")

_TBSCA_ROOT = "Solus does not act as root on a robot computer: connect as an ordinary user."


def _tbsca_names(registry: ToolRegistry) -> set[str]:
    return {row.name for row in registry.list()}


# ---------------------------------------------------------------------------- registration


def test_it_registers_only_with_a_local_runner_and_never_on_production() -> None:
    hub, local = LiveHub(), object()
    deps = _br_deps(hub=hub, looks=MagicMock(), recordings=MagicMock())
    hosted = _br_registry(user_id=uuid.uuid4(), bench=deps, graph_hub=hub)
    production = _br_registry(
        user_id=uuid.uuid4(), bench=deps, graph_hub=hub,
        hardware_local=local if watcher_wanted("production", local) else None,
    )  # fmt: skip
    laptop = _br_registry(
        user_id=uuid.uuid4(), bench=deps, graph_hub=hub,
        hardware_local=local if watcher_wanted("development", local) else None,
    )  # fmt: skip
    alone = ToolRegistry()
    register_bench_tools(
        alone, MagicMock(), uuid.uuid4(), user_id=uuid.uuid4(), deps=deps, hardware_local=None
    )

    assert INSTALL_STREAMER in BENCH_CARDS
    assert INSTALL_STREAMER not in _tbsca_names(hosted) | _tbsca_names(production)
    assert INSTALL_STREAMER not in _tbsca_names(alone)
    assert INSTALL_STREAMER in _tbsca_names(laptop)


def test_its_card_is_static_and_on_no_auto_run_list_or_owned_routine() -> None:
    hub = LiveHub()
    registry = _br_registry(
        user_id=uuid.uuid4(), team_id=uuid.uuid4(),
        bench=_br_deps(hub=hub, looks=MagicMock(), recordings=MagicMock()), graph_hub=hub,
        hardware_local=object(),
    )  # fmt: skip
    tool = registered_tool(registry, INSTALL_STREAMER)

    assert tool is not None and tool.descriptor.requires_confirmation is True
    assert getattr(tool, "needs_confirmation", None) is None
    assert len(tool.descriptor.description) <= 300
    lists = (AUTO_TOOLS, _ONSHAPE, set(_BRIDGE_SCHEMAS), DIRECT_WRITE_TOOLS, COMMAND_TOOLS)
    assert not any(INSTALL_STREAMER in set(names) for names in lists)
    for family in ("onshape", "machine", "command", "bridge"):
        register_owned_routine(tool, family=family)
    assert getattr(tool, "_build_authority", None) is None


async def test_a_guide_turn_refuses_it_and_a_direct_call_is_unauthorized(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams,
) -> None:  # fmt: skip
    brain = await _tbsc_seed(hc_room, hc_keys["a"], hc_fake)
    registry = _tbsc_tools(engine, hc_room, hc_fake, tbsc_streams)
    call = ToolCall(tool=INSTALL_STREAMER, args={"host_id": str(brain)})
    reached: list[ToolCall] = []

    async def dispatch(sent: ToolCall) -> ToolResult:
        reached.append(sent)
        return await registry.invoke(sent)

    guide = build_mode_dispatch(ActionMode.GUIDE, registry.list(), dispatch, registry=registry)
    explained = await guide(call)
    direct = await registry.invoke(call)

    assert explained.error is not None and explained.error.code is ToolErrorCode.UNAUTHORIZED
    assert reached == []
    assert direct.error is not None and direct.error.code is ToolErrorCode.UNAUTHORIZED
    assert "approves its card" in direct.error.message
    assert tbsc_streams.calls == [] and await _tbsc_rows(hc_room) == 0


# ---------------------------------------------------------------------------- the gate


async def _tbsca_box(w: World, who: User, box: str, project: Any) -> None:
    machine = MachineIn(hostname=box, os="linux", arch="arm64")
    await upsert_machine(w.db, project.id, who.id, box, machine)
    await w.db.commit()


async def test_a_teammate_who_did_not_connect_the_computer_is_refused_before_any_probe(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams,
) -> None:  # fmt: skip
    brain = await _tbsc_seed(hc_room, hc_keys["a"], hc_fake)
    await _tbsca_box(hc_room, hc_room.mate, "mate-box", hc_room.project)
    on_their_box = _tbsc_tools(
        engine, hc_room, hc_fake, tbsc_streams, user=hc_room.mate, box="mate-box"
    )
    on_owners_box = _tbsc_tools(engine, hc_room, hc_fake, tbsc_streams, user=hc_room.mate)
    host, mate = {"host_id": str(brain)}, hc_room.mate
    calls = len(hc_fake.calls)

    hidden = await _tbsc_park(engine, on_their_box, hc_room, host, user=mate)
    (robot,) = await holding_robots(hc_room.db, hc_room.project.id, hc_room.owner.id, brain)
    await set_in_graph(hc_room.db, hc_room.project, hc_room.owner, robot.id, True, hub=LiveHub())
    await hc_room.db.commit()
    theirs = await _tbsc_park(engine, on_their_box, hc_room, host, user=mate)
    owners = await _tbsc_park(engine, on_owners_box, hc_room, host, user=mate)

    # out of the graph the computer is the onboarder's alone: the same answer as an unknown one
    assert _tbsc_refused(hidden, ToolErrorCode.NOT_FOUND) == "Robot computer not found"
    message = _tbsc_refused(theirs, ToolErrorCode.UNAVAILABLE)
    assert message == "Connect this robot computer yourself first"  # ssh_not_connected
    _tbsc_refused(owners, ToolErrorCode.NOT_FOUND)  # not the owner of this machine
    assert len(hc_fake.calls) == calls and tbsc_streams.calls == []
    assert await _tbsc_rows(hc_room) == 0


async def test_a_root_login_is_refused_and_no_probe_runs(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams,
) -> None:  # fmt: skip
    brain = await _tbsc_seed(hc_room, hc_keys["a"], hc_fake, user="root")
    tools = _tbsc_tools(engine, hc_room, hc_fake, tbsc_streams)

    parked = await _tbsc_park(engine, tools, hc_room, {"host_id": str(brain)})

    assert _tbsc_refused(parked, ToolErrorCode.UNAUTHORIZED) == _TBSCA_ROOT
    assert tbsc_streams.calls == [] and await _tbsc_rows(hc_room) == 0


async def test_another_team_cannot_name_the_brain(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams,
) -> None:  # fmt: skip
    brain = await _tbsc_seed(hc_room, hc_keys["a"], hc_fake)
    tag = uuid.uuid4().hex[:8]
    stranger = User(
        supabase_user_id=f"sub-s-{tag}", email=f"s-{tag}@example.com", data_collection_consent=True
    )
    hc_room.db.add(stranger)
    await hc_room.db.flush()
    other = await _team_project(hc_room.db, tag, stranger)
    await _tbsca_box(hc_room, stranger, "stranger-box", other)
    tools = _tbsc_tools(
        engine, hc_room, hc_fake, tbsc_streams, user=stranger, project=other, box="stranger-box"
    )

    parked = await _tbsc_park(
        engine, tools, hc_room, {"host_id": str(brain)}, user=stranger, project=other
    )

    message = _tbsc_refused(parked, ToolErrorCode.NOT_FOUND)
    assert str(brain) not in message
    assert tbsc_streams.calls == [] and await _tbsc_rows(hc_room) == 0
