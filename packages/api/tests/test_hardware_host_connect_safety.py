"""SOLUSDEV-326 P6 phase review (lane B1): what connect_host may scan, move and answer.

A failed ssh run proves nothing about the server, so only a probe that SUCCEEDED moves a
computer; a search result is scanned without a card only where the search found it; a cloned host
key never merges two robots; and a computer no live robot holds is not found. The fakes are the
shared rig's (`hardware_host_rig`); nothing reaches a network.
"""
# ruff: noqa: F401, F811 — the rig's fixtures are imported into this namespace for pytest to find

from __future__ import annotations

import inspect
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from hardware_host_rig import (
    HcHosts,
    HcKey,
    HcLocal,
    _hc_approve,
    _hc_card,
    _hc_park,
    _hc_refused,
    _hc_rows,
    _hc_seed,
    _hc_tools,
    hc_fake,
    hc_home,
    hc_identity,
    hc_keys,
    hc_room,
)
from hardware_host_rig import _hc_found as _rig_found
from livebench.deploy.ssh import SshRunner
from solus_api.agent import dynamic_gate
from solus_api.agent.confirmations import request_confirmation
from solus_api.agent.dynamic_gate import registered_tool
from solus_api.agent.tools.hardware_host_cards import (
    APPROVE_HOST_FOLDER,
    CONNECT_HOST,
)
from solus_api.agent.tools.hardware_hosts import READ_HOST_FILE
from solus_api.agent.tools.hardware_onboarding import INSPECT_DEVICE, register_hardware_tools
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode
from solus_api.graph.live import LiveHub
from solus_api.hardware.ssh_host_release import release_unheld
from solus_api.models import GraphEntity, SolMode, utcnow
from sqlalchemy.ext.asyncio import AsyncEngine
from test_hardware_cards import _factory, _ran
from test_ssh_hosts import World, _robot_of

pytestmark = pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="ssh-keygen missing")

NOT_PROVED = "The computer did not prove itself at that address; the saved address was kept."
CLONE = (
    "That computer offers the host key of one you already connected (host_id {brain}). A "
    "different computer made from the same image needs its own host keys before it can be "
    "connected. Nothing was changed. For that same computer, call again with its host_id and no "
    "target."
)


def _found(w: World, host: str = "10.0.0.5", **row: Any) -> str:
    """A search result as the facade returns it: an mDNS row carries its resolved address."""
    return _rig_found(w, host, **{"address": host, **row})


def _everything(engine: AsyncEngine, w: World, hosts: HcHosts) -> ToolRegistry:
    registry = ToolRegistry()
    register_hardware_tools(
        registry, _factory(engine), w.project.id, user_id=w.owner.id, local=HcLocal(hosts),
        hub=LiveHub(),
    )  # fmt: skip
    return registry


async def _gate(engine: AsyncEngine, tools: ToolRegistry, w: World, args: dict[str, Any]) -> Any:
    """What the confirmation gate does with this call: None when it needs no card."""
    async with _factory(engine)() as session:
        return await request_confirmation(
            session, tools, ToolCall(tool=CONNECT_HOST, args=args),
            project_id=w.project.id, team_id=w.project.team_id, user_id=w.owner.id,
            sol_mode=SolMode.GUIDE,
        )  # fmt: skip


def _pinned_command(brain: uuid.UUID, key: str = "id_ed25519.pub") -> str:
    return (
        "ssh-copy-id -o UserKnownHostsFile=~/.solus/ssh/known_hosts "
        f'-o HostKeyAlias="{brain}" -o StrictHostKeyChecking=yes '
        f"-o CheckHostIP=no -o UpdateHostKeys=no -i ~/.ssh/{key} -p 22 pi@10.0.0.5"
    )


# --- transport #0: only a probe that succeeded moves a computer ---------------------------------


async def test_a_replayed_key_that_fakes_a_refused_login_moves_nothing_and_parks_no_refused_card(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey]
) -> None:
    brain = await _hc_seed(hc_room, hc_keys["a"], hc_fake)
    hc_fake.scans["10.6.6.6"] = (hc_keys["a"][0], hc_keys["a"][1])  # the robot's public key
    hc_fake.probe_error = "auth_refused"  # a pre-key-exchange DISCONNECT the impostor wrote
    tools = _hc_tools(engine, hc_room, hc_fake)

    value = _ran(
        await tools.invoke(
            ToolCall(tool=CONNECT_HOST, args={"candidate_id": _found(hc_room, "10.6.6.6")})
        )
    )

    assert value == {
        "host_id": str(brain),
        "connected": False,
        "problem": "auth_refused",
        "moved": False,
        "note": NOT_PROVED,
    }
    row = await hc_room.db.get(GraphEntity, brain, populate_existing=True)
    assert row is not None and row.attrs["ssh"]["address"] == "10.0.0.5"
    hc_fake.probe_error = None
    assert await _gate(engine, tools, hc_room, {"host_id": str(brain)}) is None  # no refused card
    assert "10.6.6.6" not in repr(value.get("note"))


async def test_a_first_pin_whose_login_is_refused_parks_the_refused_card_with_the_pinned_command(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey], hc_home: Path
) -> None:
    hc_fake.scans["10.0.0.5"] = (hc_keys["a"][0], hc_keys["a"][1])
    tools = _hc_tools(engine, hc_room, hc_fake)
    args = {"candidate_id": _found(hc_room), "target": {"kind": "new", "name": "Rover Pi"}}
    parked = await _hc_park(engine, tools, hc_room, CONNECT_HOST, args)
    hc_fake.probe_error = "auth_refused"

    value = await _hc_approve(engine, tools, hc_room, parked)

    brain = uuid.UUID(value["host_id"])
    assert value == {"host_id": str(brain), "connected": False, "problem": "auth_refused"}
    refused = await _hc_park(engine, tools, hc_room, CONNECT_HOST, {"host_id": str(brain)})
    card = _hc_card(refused)
    assert card["kind"] == "problem" and card["title"] == "Your key was refused"
    assert f"`{_pinned_command(brain)}`" in card["body"]
    assert "`ssh-add`" in card["body"]


async def test_a_successful_probe_at_a_new_address_moves_the_computer_and_says_so(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey]
) -> None:
    brain = await _hc_seed(hc_room, hc_keys["a"], hc_fake)
    robot = await _robot_of(hc_room, brain)
    hc_fake.scans["10.0.0.99"] = (hc_keys["a"][0], hc_keys["a"][1])
    tools = _hc_tools(engine, hc_room, hc_fake)
    args = {"candidate_id": _found(hc_room, "10.0.0.99")}

    assert await _gate(engine, tools, hc_room, args) is None  # no card
    value = _ran(await tools.invoke(ToolCall(tool=CONNECT_HOST, args=args)))

    assert value == {
        "host_id": str(brain), "connected": True, "robot_id": robot, "moved_from": "10.0.0.5",
    }  # fmt: skip
    row = await hc_room.db.get(GraphEntity, brain, populate_existing=True)
    assert row is not None and row.attrs["ssh"]["address"] == "10.0.0.99"


async def test_a_reconnect_at_the_same_address_names_the_robot_and_no_old_address(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey]
) -> None:
    brain = await _hc_seed(hc_room, hc_keys["a"], hc_fake)
    tools = _hc_tools(engine, hc_room, hc_fake)

    value = _ran(await tools.invoke(ToolCall(tool=CONNECT_HOST, args={"host_id": str(brain)})))

    assert value == {
        "host_id": str(brain), "connected": True, "robot_id": await _robot_of(hc_room, brain),
    }  # fmt: skip


# --- authority #0: what may be scanned without a card --------------------------------------------


async def test_a_model_port_on_a_found_row_needs_the_contact_card_and_scans_nothing(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts
) -> None:
    tools = _hc_tools(engine, hc_room, hc_fake)
    args = {
        "candidate_id": _found(hc_room), "port": 4444, "target": {"kind": "new", "name": "R"},
    }  # fmt: skip
    tool: Any = registered_tool(tools, CONNECT_HOST)
    hc_fake.gone = True  # any facade call would fail the test

    assert await tool.needs_confirmation(dict(args)) is True
    parked = await _hc_park(engine, tools, hc_room, CONNECT_HOST, args)

    assert _hc_card(parked)["title"] == "Approve: contact `10.0.0.5` to read its host key"
    assert _hc_rows(parked.preview)["Computer"] == "pi@10.0.0.5:4444"
    assert hc_fake.calls == []


async def test_the_found_ports_own_number_is_not_a_change(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey]
) -> None:
    hc_fake.scans["10.0.0.5"] = (hc_keys["a"][0], hc_keys["a"][1])
    tools = _hc_tools(engine, hc_room, hc_fake)
    args = {"candidate_id": _found(hc_room), "port": 22, "target": {"kind": "new", "name": "R"}}

    parked = await _hc_park(engine, tools, hc_room, CONNECT_HOST, args)

    assert _hc_card(parked)["title"] == "Approve: trust and pin"
    assert hc_fake.names() == ["scan_key", "pinned"]


@pytest.mark.parametrize(
    "row",
    [
        {"host": "x.attacker.example", "address": "93.184.216.34"},  # a public address
        {"host": "pi.local", "address": "2606:2800:220:1:248:1893:25c8:1946"},
        {"host": "x.attacker.example", "address": "x.attacker.example"},  # not an address
        {"host": "pi.local"},  # no resolved address at all
        {"host": "pi.local", "address": "127.0.0.1"},  # this machine, at an advertised port
        {"host": "pi.local", "address": "0.0.0.0"},
        {"host": "pi.local", "address": "::"},
        {"host": "pi.local", "address": "169.254.169.254"},  # link-local: cloud metadata
    ],
)
async def test_an_mdns_row_without_a_private_address_is_a_contact_and_nothing_is_scanned(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, row: dict[str, str]
) -> None:
    tools = _hc_tools(engine, hc_room, hc_fake)
    cid = _rig_found(hc_room, **row)
    args = {"candidate_id": cid, "target": {"kind": "new", "name": "R"}}
    tool: Any = registered_tool(tools, CONNECT_HOST)
    hc_fake.gone = True

    assert await tool.needs_confirmation(dict(args)) is True
    parked = await _hc_park(engine, tools, hc_room, CONNECT_HOST, args)

    assert _hc_card(parked)["title"].startswith("Approve: contact")
    assert hc_fake.calls == []


async def test_an_mdns_row_is_scanned_at_its_address_never_at_the_name_it_advertised(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey]
) -> None:
    hc_fake.scans["10.0.0.5"] = (hc_keys["a"][0], hc_keys["a"][1])
    cid = _rig_found(hc_room, "robot-arm.local", address="10.0.0.5")
    tools = _hc_tools(engine, hc_room, hc_fake)
    args = {"candidate_id": cid, "target": {"kind": "new", "name": "R"}}

    parked = await _hc_park(engine, tools, hc_room, CONNECT_HOST, args)

    assert [c for c in hc_fake.calls if c[0] == "scan_key"] == [("scan_key", "10.0.0.5", 22)]
    assert _hc_rows(parked.preview)["Computer"] == "pi@10.0.0.5:22"


async def test_the_loopback_row_at_another_port_parks_the_contact_card(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey]
) -> None:
    hc_fake.scans["localhost"] = (hc_keys["a"][0], hc_keys["a"][1])
    tools = _hc_tools(engine, hc_room, hc_fake)
    row = {"source": "loopback", "address": "127.0.0.1"}
    target = {"kind": "new", "name": "R"}

    other = await _hc_park(
        engine, tools, hc_room, CONNECT_HOST,
        {"candidate_id": _rig_found(hc_room, "localhost", **row), "port": 2200, "target": target},
    )  # fmt: skip
    assert _hc_card(other)["title"].startswith("Approve: contact")
    assert hc_fake.calls == []

    own = await _hc_park(
        engine, tools, hc_room, CONNECT_HOST,
        {"candidate_id": _rig_found(hc_room, "localhost", **row), "target": target},
    )  # fmt: skip
    assert _hc_card(own)["title"] == "Approve: trust and pin"  # at its own port: as before


async def test_a_computer_the_member_connected_keeps_its_port(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey]
) -> None:
    brain = await _hc_seed(hc_room, hc_keys["a"], hc_fake)
    tools = _hc_tools(engine, hc_room, hc_fake)
    seen = len(hc_fake.calls)

    message = await _hc_refused(
        engine, tools, hc_room, CONNECT_HOST, {"host_id": str(brain), "port": 4444},
        ToolErrorCode.INVALID_ARGS,
    )  # fmt: skip

    assert "port" in message and len(hc_fake.calls) == seen


# --- authority #2: a slow scan on a computer that is already pinned ---------------------------


class _SlowFirstScan(HcHosts):
    def scan_key(self, host: str, port: int, *, home: Any = None) -> dict[str, str]:
        if not any(call[0] == "scan_key" for call in self.calls):
            time.sleep(0.4)  # longer than the (patched) hook bound
        return super().scan_key(host, port, home=home)


async def test_a_hook_that_timed_out_on_a_pinned_computer_says_to_call_again_and_parks_nothing(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, HcKey],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slow = _SlowFirstScan()
    brain = await _hc_seed(hc_room, hc_keys["a"], slow)
    monkeypatch.setattr(dynamic_gate, "HOOK_TIMEOUT_SECONDS", 0.1)
    tools = _hc_tools(engine, hc_room, slow)

    message = await _hc_refused(
        engine, tools, hc_room, CONNECT_HOST, {"host_id": str(brain)}, ToolErrorCode.UNAVAILABLE
    )

    assert message == (
        "That computer is already connected: call hardware.connect_host again, which needs no "
        "card. Nothing was parked."
    )
    assert "preview" not in message


# --- critic #7: a cloned host key is one computer, never two robots -----------------------------


async def test_a_clone_of_a_connected_computer_cannot_be_connected_as_another_robot(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey]
) -> None:
    brain = await _hc_seed(hc_room, hc_keys["a"], hc_fake)
    await _hc_seed(hc_room, hc_keys["b"], hc_fake, address="10.0.0.7")  # another robot
    other = await _robot_of_name(hc_room, "Rover 10.0.0.7")
    hc_fake.scans["10.0.0.6"] = (hc_keys["a"][0], hc_keys["a"][1])  # the clone, same host key
    tools = _hc_tools(engine, hc_room, hc_fake)
    cid = _found(hc_room, "10.0.0.6")
    seen = len(hc_fake.calls)

    for target in ({"kind": "new", "name": "Rover B"}, {"kind": "existing", "robot_id": other}):
        message = await _hc_refused(
            engine, tools, hc_room, CONNECT_HOST, {"candidate_id": cid, "target": target},
            ToolErrorCode.INVALID_ARGS,
        )  # fmt: skip
        assert message == CLONE.format(brain=brain)

    assert [c[0] for c in hc_fake.calls[seen:]] == ["scan_key", "pinned"] * 2  # looked, no probe
    row = await hc_room.db.get(GraphEntity, brain, populate_existing=True)
    assert row is not None and row.attrs["ssh"]["address"] == "10.0.0.5"


async def test_the_robot_that_holds_the_computer_may_be_named_and_the_answer_says_which(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey]
) -> None:
    brain = await _hc_seed(hc_room, hc_keys["a"], hc_fake)
    robot = await _robot_of(hc_room, brain)
    hc_fake.scans["10.0.0.6"] = (hc_keys["a"][0], hc_keys["a"][1])
    tools = _hc_tools(engine, hc_room, hc_fake)
    args = {
        "candidate_id": _found(hc_room, "10.0.0.6"),
        "target": {"kind": "existing", "robot_id": robot},
    }

    assert await _gate(engine, tools, hc_room, args) is None
    value = _ran(await tools.invoke(ToolCall(tool=CONNECT_HOST, args=args)))

    assert value == {
        "host_id": str(brain), "connected": True, "robot_id": robot, "moved_from": "10.0.0.5",
    }  # fmt: skip


async def _robot_of_name(w: World, name: str) -> str:
    from sqlalchemy import select

    found = await w.db.scalar(
        select(GraphEntity.id).where(
            GraphEntity.project_id == w.project.id,
            GraphEntity.kind == "physical_robot",
            GraphEntity.name == name,
        )
    )
    assert found is not None
    return str(found)


# --- critic #0: a computer no live robot holds ----------------------------------------------------


async def _orphan(w: World, brain: uuid.UUID) -> None:
    robot = await w.db.get(GraphEntity, uuid.UUID(await _robot_of(w, brain)))
    assert robot is not None
    robot.deleted_at = utcnow()
    await w.db.commit()


async def test_every_host_tool_family_treats_an_orphaned_computer_as_not_found(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey]
) -> None:
    brain = await _hc_seed(hc_room, hc_keys["a"], hc_fake)
    tools = _everything(engine, hc_room, hc_fake)
    assert await _gate(engine, tools, hc_room, {"host_id": str(brain)}) is None  # held: card-free
    await _orphan(hc_room, brain)
    seen = len(hc_fake.calls)
    gone = "Robot computer not found"

    read = await tools.invoke(
        ToolCall(tool=READ_HOST_FILE, args={"host_id": str(brain), "path": "/home/pi/ws/a.py"})
    )
    assert not read.ok and read.error is not None and gone in read.error.message
    device = await tools.invoke(
        ToolCall(tool=INSPECT_DEVICE, args={"host_id": str(brain), "device_ref": "usb:1-1"})
    )
    assert not device.ok and device.error is not None and gone in device.error.message
    card = await _hc_refused(
        engine, tools, hc_room, APPROVE_HOST_FOLDER,
        {"host_id": str(brain), "path": "/home/pi/ws"}, ToolErrorCode.NOT_FOUND,
    )  # fmt: skip
    assert gone in card
    assert [c[0] for c in hc_fake.calls[seen:] if c[0] in ("host", "probe")] == []


async def test_reconnecting_an_orphaned_computer_takes_the_trust_card_and_binds_the_new_robot(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey]
) -> None:
    brain = await _hc_seed(hc_room, hc_keys["a"], hc_fake)
    await _orphan(hc_room, brain)
    tools = _hc_tools(engine, hc_room, hc_fake)
    assert await _gate(engine, tools, hc_room, {"host_id": str(brain)}) is not None  # a card now
    await _hc_refused(
        engine, tools, hc_room, CONNECT_HOST, {"host_id": str(brain)}, ToolErrorCode.INVALID_ARGS
    )  # a target is required

    parked = await _hc_park(
        engine, tools, hc_room, CONNECT_HOST,
        {"host_id": str(brain), "target": {"kind": "new", "name": "Rover Again"}},
    )  # fmt: skip
    assert _hc_card(parked)["title"] == "Approve: trust and pin"
    value = await _hc_approve(engine, tools, hc_room, parked)

    assert value == {"host_id": str(brain), "connected": True}
    assert await _gate(engine, tools, hc_room, {"host_id": str(brain)}) is None  # held again


# --- correctness #0: the card's tool timeout covers what it calls ---------------------------------


def test_connect_hosts_timeout_covers_a_keyscan_and_a_probe() -> None:
    keyscan = float(re.search(r"timeout=(\d+)", inspect.getsource(SshRunner.keyscan)).group(1))  # type: ignore[union-attr]
    probe = float(inspect.signature(SshRunner.run).parameters["timeout"].default)
    registry = ToolRegistry()
    register_hardware_tools(
        registry, _factory(None),  # type: ignore[arg-type]
        uuid.uuid4(), user_id=uuid.uuid4(), local=HcLocal(HcHosts()),
        hub=LiveHub(),
    )  # fmt: skip
    tool = registered_tool(registry, CONNECT_HOST)
    assert tool is not None
    declared = tool.descriptor.timeout_seconds
    assert declared is not None and declared >= keyscan + probe


async def test_a_released_computer_is_not_found_like_an_unknown_id(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey]
) -> None:
    brain = await _hc_seed(hc_room, hc_keys["a"], hc_fake)
    await _orphan(hc_room, brain)
    async with _factory(engine)() as session:
        await release_unheld(session, hc_room.project.id, [brain], reason="robot_deleted")
        await session.commit()
    tools = _hc_tools(engine, hc_room, hc_fake)

    released = await _hc_refused(
        engine, tools, hc_room, CONNECT_HOST, {"host_id": str(brain)}, ToolErrorCode.NOT_FOUND
    )
    unknown = await _hc_refused(
        engine,
        tools,
        hc_room,
        CONNECT_HOST,
        {"host_id": str(uuid.uuid4())},
        ToolErrorCode.NOT_FOUND,
    )

    assert released == unknown and "Robot computer not found" in released


async def test_a_refused_command_too_long_to_show_whole_is_never_parked_cut(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey]
) -> None:
    long_name = ".".join(["a" * 60] * 4)
    brain = await _hc_seed(hc_room, hc_keys["a"], hc_fake, address=long_name)
    hc_fake.probe_error = "auth_refused"
    tools = _hc_tools(engine, hc_room, hc_fake)
    first = _ran(await tools.invoke(ToolCall(tool=CONNECT_HOST, args={"host_id": str(brain)})))
    assert first["problem"] == "auth_refused"

    assert await _gate(engine, tools, hc_room, {"host_id": str(brain)}) is None  # no cut card
