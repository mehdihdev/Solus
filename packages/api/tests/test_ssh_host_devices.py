"""SOLUSDEV-326 P6-T11: devices behind a robot computer (hardware/ssh_host_devices.py).

`hardware.list_devices` and `hardware.inspect_device` gain an optional `host_id` (a brain id the
caller connected and pinned); with it they ask the facade's RemoteHost where they ask the laptop's
runner today. `hardware.add_parts` from a remote inspection stamps the host, writes the device's
identity item with `via` = the computer's `ssh:<fp>`, lands only on the robot that owns that
computer and asks the remote host whether the device is still there. Machine memory stays the
laptop's. A robot is never reached: the facade is a `FakeHosts`, its host a `FakeRemote`.
"""

from __future__ import annotations

import inspect
import uuid
from typing import Any

import pytest
import test_ssh_hosts as base
from livebench.deploy.ssh import HostTarget
from livebench.remote.host import RemoteHost
from livebench.remote.host import RemoteHostError as HostError
from solus_api.agent.dynamic_gate import needs_card, registered_tool
from solus_api.agent.tools.hardware_cards import ADD_CONNECTION, ADD_PARTS
from solus_api.agent.tools.hardware_onboarding import (
    INSPECT_DEVICE,
    LIST_DEVICES,
    register_hardware_tools,
)
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode, ToolResult
from solus_api.core.errors import APIError
from solus_api.graph.live import LiveHub
from solus_api.hardware import ssh_hosts
from solus_api.hardware.detect import ProposalOut
from solus_api.hardware.device_memory import this_machine
from solus_api.hardware.host_topology import LocalHostProvider
from solus_api.hardware.inspections import INSPECTIONS
from solus_api.hardware.ssh_hosts import device_ref
from solus_api.hardware.store import read_entity_config
from solus_api.models import DataEvent, GraphEntity, User
from solus_api.services.machines import MachineIn, upsert_machine
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_hardware_cards import _approve, _offer, _park, _ran, _refused
from test_hardware_detect import DEVICE_REF, _wire_device, _wire_proposal
from test_ssh_hosts import World, _connect, _robot_of, _team_project

world, keys, _identity = base.world, base.keys, base._identity  # noqa: SLF001
pytestmark = pytest.mark.usefixtures("_identity")

NOT_PINNED = "This computer's host key is not pinned: connect to it first (hardware.connect_host)"
CHANGED = (
    "The host key changed: nothing runs on this computer under its pinned key. If it was "
    "reinstalled, connect to it again (hardware.connect_host): its new key is a new computer "
    "to trust"
)
NO_AGENT = "Install the agent first (hardware.install_agent)"
LAPTOP_REF = "usb:LAPTOP1"
ON = "pi@pi.local"
Keys = dict[str, tuple[str, str, str]]


# --- the stand-ins -------------------------------------------------------------------------------


class FakeRemote:
    """`RemoteHost`'s three device calls, answering from fields and recording every call."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.devices: list[dict[str, Any]] = [_wire_device()]
        self.proposal: dict[str, Any] = _wire_proposal()
        self.restarts = False
        self.fail: BaseException | None = None

    def _hit(self, *call: Any) -> None:
        self.calls.append(call)
        if self.fail is not None:
            raise self.fail

    def names(self) -> list[str]:
        return [call[0] for call in self.calls]

    def detect_devices(self) -> list[dict[str, Any]]:
        self._hit("detect_devices")
        return list(self.devices)

    def propose_device(self, device_ref: str, **options: Any) -> dict[str, Any] | None:
        self._hit("propose_device", device_ref, options)
        return dict(self.proposal) if device_ref == self.proposal["device_ref"] else None

    def listen_restarts(self, device_ref: str) -> bool:
        self._hit("listen_restarts", device_ref)
        return self.restarts


class FakeHosts:
    def __init__(self, remote: FakeRemote) -> None:
        self.remote = remote
        self.pin: dict[str, str] | None = None
        self.reached: list[tuple[dict[str, Any], str]] = []

    def pinned(self, brain_id: str, *, home: Any = None) -> dict[str, str] | None:
        return self.pin

    def host(self, target: dict[str, Any], fingerprint: str, *, home: Any = None) -> FakeRemote:
        self.reached.append((target, fingerprint))
        return self.remote


class HostsLocal(base._Local):  # noqa: SLF001
    """The laptop: its own runner (one device, counted) and the SSH facade."""

    def __init__(self, hosts: FakeHosts) -> None:
        super().__init__(base.HOST_ID)
        self.fake = hosts
        self.calls: list[str] = []

    def hosts(self) -> FakeHosts:
        return self.fake

    def detect_devices(self) -> list[dict[str, Any]]:
        self.calls.append("detect_devices")
        return [_wire_device(LAPTOP_REF)]

    def propose_device(self, device_ref: str, **options: Any) -> dict[str, Any] | None:
        self.calls.append("propose_device")
        return None

    def listen_restarts(self, device_ref: str) -> bool:
        self.calls.append("listen_restarts")
        return False


@pytest.mark.parametrize("name", ["detect_devices", "propose_device", "listen_restarts"])
def test_the_fake_remote_mirrors_remote_host(name: str) -> None:
    fake = list(inspect.signature(getattr(FakeRemote(), name)).parameters)
    assert fake == list(inspect.signature(getattr(RemoteHost, name)).parameters)[1:]


@pytest.mark.parametrize("name", ["pinned", "host"])
def test_the_fake_facade_mirrors_livebench_remote(name: str) -> None:
    from livebench import remote

    assert (
        inspect.signature(getattr(FakeHosts(FakeRemote()), name)).parameters.keys()
        == inspect.signature(getattr(remote, name)).parameters.keys()
    )


class Rig:
    def __init__(self, w: World, brain: uuid.UUID, keys_: Keys) -> None:
        self.w, self.brain, self.keys = w, brain, keys_
        self.remote = FakeRemote()
        self.hosts = FakeHosts(self.remote)
        self.hosts.pin = {"key_type": keys_["ed25519"][0], "fingerprint": keys_["ed25519"][2]}
        self.local = HostsLocal(self.hosts)
        self.engine: AsyncEngine = w.db.bind  # type: ignore[assignment]
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    def registry(self, user: Any = None, local: Any = None) -> ToolRegistry:
        registry = ToolRegistry()
        register_hardware_tools(
            registry,
            self.sessions,
            self.w.project.id,
            user_id=(user or self.w.owner).id,
            local=local or self.local,
            hub=LiveHub(),
        )
        return registry

    async def call(self, tool: str, user: Any = None, local: Any = None, **args: Any) -> ToolResult:
        return await self.registry(user, local).invoke(ToolCall(tool=tool, args=args))

    async def ok(self, tool: str, **args: Any) -> dict[str, Any]:
        return _ran(await self.call(tool, **args))

    async def refused(self, tool: str, user: Any = None, local: Any = None, **args: Any) -> Any:
        result = await self.call(tool, user, local, **args)
        assert not result.ok and result.error is not None, result.value
        return result.error

    async def inspected(self) -> str:
        summary = await self.ok(INSPECT_DEVICE, host_id=str(self.brain), device_ref=DEVICE_REF)
        return str(summary["inspection_id"])

    async def park(self, tool: str, registry: ToolRegistry, **args: Any) -> Any:
        return await _park(
            self.engine,
            registry,
            str(self.w.project.team_id),
            self.w.project.id,
            self.w.owner.id,
            tool,
            args,
        )

    async def approve(self, registry: ToolRegistry, parked: Any) -> ToolResult:
        return await _approve(self.engine, registry, parked, self.w.project.id, self.w.owner.id)

    async def add_parts(self, registry: ToolRegistry, inspection: str) -> Any:
        target = {"kind": "existing", "robot_id": await _robot_of(self.w, self.brain)}
        return await self.park(ADD_PARTS, registry, inspection_id=inspection, target=target)

    async def config(self, robot: str) -> Any:
        async with self.sessions() as session:
            _, config = await read_entity_config(session, self.w.project.id, uuid.UUID(robot))
        assert config is not None
        return config


@pytest.fixture
async def rig(world: World, keys: Keys) -> Rig:
    INSPECTIONS._entries.clear()  # noqa: SLF001
    world.owner.data_collection_consent = True
    brain = await _connect(world, keys)
    return Rig(world, brain, keys)


def _inspected_proposal(ref: str) -> ProposalOut:
    return ProposalOut.model_validate({**_wire_proposal(), "device_ref": ref})


def _preview_row(rows: list[dict[str, Any]], label: str) -> dict[str, Any]:
    return next(row for row in rows if row["label"] == label)


def _host_args(rig: Rig, tool: str) -> dict[str, Any]:
    return {
        "host_id": str(rig.brain),
        **({"device_ref": DEVICE_REF} if tool == INSPECT_DEVICE else {}),
    }


# --- list_devices --------------------------------------------------------------------------------


async def test_list_devices_with_host_id_lists_the_robot_computers_devices_not_the_laptops(
    rig: Rig,
) -> None:
    listed = await rig.ok(LIST_DEVICES, host_id=str(rig.brain))

    assert [row["device_ref"] for row in listed["devices"]] == [DEVICE_REF]
    assert [row["state"] for row in listed["devices"]] == ["new"]
    assert rig.local.calls == []  # the laptop was never enumerated
    target, fingerprint = rig.hosts.reached[0]
    assert target["brain_id"] == str(rig.brain) and fingerprint == rig.keys["ed25519"][2]
    assert (target["host"], target["user"], target["port"]) == ("10.0.0.5", "pi", 22)


async def test_list_devices_without_host_id_is_the_laptops_alone(rig: Rig) -> None:
    listed = await rig.ok(LIST_DEVICES)

    assert [row["device_ref"] for row in listed["devices"]] == [LAPTOP_REF]
    assert rig.hosts.reached == [] and rig.remote.calls == []


async def test_a_remote_listing_keeps_no_machine_memory_and_names_no_gone_rows(rig: Rig) -> None:
    remembered = [{"device_ref": "usb:GONE", "present": False, "headline": "left"}]
    async with rig.sessions() as session:
        identity = await LocalHostProvider(rig.local).identity()
        machine = await this_machine(session, rig.w.project.id, identity)
        assert machine is not None
        machine.attrs = {**machine.attrs, "devices": remembered}
        await session.commit()

    here = await rig.ok(LIST_DEVICES)
    there = await rig.ok(LIST_DEVICES, host_id=str(rig.brain))

    assert "usb:GONE" in {row["device_ref"] for row in here["devices"]}  # the laptop's memory
    assert "usb:GONE" not in {row["device_ref"] for row in there["devices"]}
    async with rig.sessions() as session:
        after = await this_machine(session, rig.w.project.id, identity)
    assert after is not None and after.attrs["devices"] == remembered


async def test_a_port_position_device_on_a_robot_computer_is_qualified_by_its_brain(
    rig: Rig, keys: Keys, world: World
) -> None:
    """The real facade class, its relay answered by a stub: a serial-less port's ref carries the
    first 8 hex of the brain id, so the same USB port on two computers is two devices."""

    class Ports(RemoteHost):
        def _ports(self) -> list[dict[str, Any]]:
            return [
                {
                    "path": "/dev/ttyUSB0",
                    "vid": "1a86",
                    "pid": "55d3",
                    "serial": None,
                    "location": "1-2.3",
                    "node": None,
                    "connected_ms": [],
                }
            ]

    other = await _connect(world, keys, kind="second", target_spec={"name": "Other"})
    refs = [
        Ports(HostTarget(str(brain), "pi.local", "pi", 22), "fp").detect_devices()[0]["device_ref"]
        for brain in (rig.brain, other)
    ]

    assert refs[0] == f"usb:port-{str(rig.brain)[:8]}.1-2.3"
    assert refs[1] == f"usb:port-{str(other)[:8]}.1-2.3" and refs[0] != refs[1]


async def test_a_remote_inspection_is_not_the_laptops_inspection_of_the_same_ref(rig: Rig) -> None:
    mine = INSPECTIONS.put(rig.w.project.id, rig.w.owner.id, _inspected_proposal(DEVICE_REF))
    remote_id = await rig.inspected()

    listed = await rig.ok(LIST_DEVICES, host_id=str(rig.brain))

    assert remote_id != mine.id
    assert listed["devices"][0]["inspection_id"] == remote_id


# --- the refusals --------------------------------------------------------------------------------


@pytest.mark.parametrize("tool", [LIST_DEVICES, INSPECT_DEVICE])
async def test_only_the_machine_owner_who_connected_the_computer_may_ask(
    rig: Rig, tool: str
) -> None:
    mate_local = await base._mate_machine(rig.w)  # noqa: SLF001
    mate_local.hosts = rig.local.hosts  # type: ignore[attr-defined]

    elsewhere = await rig.refused(tool, rig.w.mate, rig.local, **_host_args(rig, tool))
    hidden = await rig.refused(tool, rig.w.mate, mate_local, **_host_args(rig, tool))
    await base._share(rig.w, rig.brain, uuid.UUID(await _robot_of(rig.w, rig.brain)))  # noqa: SLF001
    seen = await rig.refused(tool, rig.w.mate, mate_local, **_host_args(rig, tool))

    assert elsewhere.code is ToolErrorCode.NOT_FOUND  # not this machine's owner
    assert hidden.code is ToolErrorCode.NOT_FOUND  # a brain the teammate may not see
    assert seen.code is ToolErrorCode.UNAVAILABLE  # seen, but not who connected the computer
    assert rig.hosts.reached == [] and rig.remote.calls == []


@pytest.mark.parametrize("tool", [LIST_DEVICES, INSPECT_DEVICE])
async def test_an_unpinned_or_re_keyed_computer_is_refused_before_it_is_reached(
    rig: Rig, tool: str
) -> None:
    rig.hosts.pin = None
    unpinned = await rig.refused(tool, **_host_args(rig, tool))
    rig.hosts.pin = {"key_type": "ssh-ed25519", "fingerprint": "SHA256:other"}
    changed = await rig.refused(tool, **_host_args(rig, tool))

    assert (unpinned.message, unpinned.code) == (NOT_PINNED, ToolErrorCode.UNAUTHORIZED)
    assert changed.message == CHANGED
    assert rig.hosts.reached == [] and rig.remote.calls == []


@pytest.mark.parametrize("tool", [LIST_DEVICES, INSPECT_DEVICE])
async def test_a_computer_without_the_agent_says_install_it(rig: Rig, tool: str) -> None:
    rig.remote.fail = HostError("agent_missing")

    refusal = await rig.refused(tool, **_host_args(rig, tool))

    assert refusal.message == NO_AGENT


async def test_a_host_id_that_is_no_brain_of_this_project_is_refused(rig: Rig) -> None:
    unknown = await rig.refused(LIST_DEVICES, host_id=str(uuid.uuid4()))
    malformed = await rig.refused(LIST_DEVICES, host_id="not-a-uuid")

    assert unknown.code is ToolErrorCode.NOT_FOUND
    assert malformed.code is ToolErrorCode.INVALID_ARGS
    assert rig.remote.calls == []


async def test_a_model_names_no_fingerprint_user_or_port(rig: Rig) -> None:
    for tool in (LIST_DEVICES, INSPECT_DEVICE):
        found = {d.name: d for d in rig.registry().list()}[tool]
        assert found.params["additionalProperties"] is False
        assert "host_id" in found.params["properties"]
        assert "host_id" not in found.params.get("required", [])
        named = set(found.params["properties"])
        assert not {"fingerprint", "user", "port", "host", "target"} & named


# --- inspect_device ------------------------------------------------------------------------------


async def test_inspect_device_with_host_id_listens_through_the_remote_host_and_keeps_it(
    rig: Rig,
) -> None:
    summary = await rig.ok(INSPECT_DEVICE, host_id=str(rig.brain), device_ref=DEVICE_REF)

    kept = INSPECTIONS.get(rig.w.project.id, rig.w.owner.id, summary["inspection_id"])
    assert kept is not None and kept.host == rig.brain
    assert rig.remote.names() == ["listen_restarts", "propose_device"]
    assert rig.local.calls == []
    events = await rig.w.db.scalars(
        select(DataEvent).where(DataEvent.event_type == "hardware.inspected")
    )
    assert [event.payload.get("host_id") for event in events] == [str(rig.brain)]


async def test_a_laptop_inspection_has_no_host(rig: Rig) -> None:
    INSPECTIONS.put(rig.w.project.id, rig.w.owner.id, _inspected_proposal(LAPTOP_REF))

    kept = INSPECTIONS.latest(rig.w.project.id, rig.w.owner.id, LAPTOP_REF)

    assert kept is not None and kept.host is None
    assert INSPECTIONS.latest(rig.w.project.id, rig.w.owner.id, LAPTOP_REF, host=rig.brain) is None


async def test_a_remote_board_that_would_restart_parks_a_card_that_names_the_computer(
    rig: Rig,
) -> None:
    rig.remote.restarts = True
    registry = rig.registry()
    args = _host_args(rig, INSPECT_DEVICE)
    tool = registered_tool(registry, INSPECT_DEVICE)
    assert tool is not None and await needs_card(tool, args) is True

    parked = await rig.park(INSPECT_DEVICE, registry, **args)

    assert parked.card is not None and f"on {ON}" in parked.card["body"]
    assert parked.args["restart_approved"] is True and parked.args["host_id"] == str(rig.brain)
    assert "propose_device" not in rig.remote.names()  # not before the card
    result = await rig.approve(registry, parked)
    assert result.ok, result.error
    assert "propose_device" in rig.remote.names()


@pytest.mark.parametrize("fault", ["unpinned", "re_keyed", "unreachable"])
async def test_a_restart_card_for_a_computer_that_is_not_usable_parks_nothing(
    rig: Rig, fault: str
) -> None:
    rig.remote.restarts = True
    if fault == "unpinned":
        rig.hosts.pin = None
    elif fault == "re_keyed":
        rig.hosts.pin = {"key_type": "ssh-ed25519", "fingerprint": "SHA256:other"}
    else:
        rig.remote.fail = HostError("unreachable")
    args = _host_args(rig, INSPECT_DEVICE)
    tool = registered_tool(rig.registry(), INSPECT_DEVICE)

    assert tool is not None and await needs_card(tool, args) is False
    refusal = await rig.refused(INSPECT_DEVICE, **args)

    assert (
        refusal.message
        == {
            "unpinned": NOT_PINNED,
            "re_keyed": CHANGED,
            "unreachable": "Solus could not reach the robot computer over SSH.",
        }[fault]
    )


async def test_a_restart_approval_is_refused_when_the_login_changed_since_the_card(
    rig: Rig,
) -> None:
    rig.remote.restarts = True
    registry = rig.registry()
    parked = await rig.park(INSPECT_DEVICE, registry, **_host_args(rig, INSPECT_DEVICE))
    row = await rig.w.db.get(GraphEntity, rig.brain)
    assert row is not None
    row.attrs = {**row.attrs, "ssh": {**row.attrs["ssh"], "user": "ubuntu"}}  # reconnected
    await rig.w.db.commit()
    rig.remote.calls.clear()

    result = await rig.approve(registry, parked)

    assert not result.ok and "login changed" in str(result.error.message)  # type: ignore[union-attr]
    assert "propose_device" not in rig.remote.names()


async def test_a_restart_card_for_a_teammate_who_may_not_reach_it_parks_nothing(rig: Rig) -> None:
    rig.remote.restarts = True
    args = _host_args(rig, INSPECT_DEVICE)
    tool = registered_tool(rig.registry(rig.w.mate), INSPECT_DEVICE)

    assert tool is not None and await needs_card(tool, args) is False
    assert rig.hosts.reached == [] and rig.remote.calls == []


# --- another team --------------------------------------------------------------------------------


async def test_another_team_reaches_no_remote_path_with_this_teams_brain_id(rig: Rig) -> None:
    stranger = User(supabase_user_id=f"sub-x-{uuid.uuid4().hex}", email=f"{uuid.uuid4().hex}@x.io")
    rig.w.db.add(stranger)
    await rig.w.db.flush()
    other = await _team_project(rig.w.db, "other", stranger)
    await upsert_machine(
        rig.w.db, other.id, stranger.id, base.HOST_ID, MachineIn(hostname="b", os="linux", arch="x")
    )
    await rig.w.db.commit()
    rig.remote.restarts = True
    registry = ToolRegistry()
    register_hardware_tools(
        registry, rig.sessions, other.id, user_id=stranger.id, local=rig.local, hub=LiveHub()
    )

    async def refused(tool: str, **args: Any) -> Any:
        result = await registry.invoke(ToolCall(tool=tool, args=args))
        assert not result.ok and result.error is not None, result.value
        assert result.error.code is ToolErrorCode.NOT_FOUND

    await refused(LIST_DEVICES, host_id=str(rig.brain))
    await refused(INSPECT_DEVICE, host_id=str(rig.brain), device_ref=DEVICE_REF)
    inspect_tool = registered_tool(registry, INSPECT_DEVICE)
    assert inspect_tool is not None
    assert await needs_card(inspect_tool, _host_args(rig, INSPECT_DEVICE)) is False
    # an inspection of the stranger's own, stamped with the owner's brain, parks no add_parts card
    kept = INSPECTIONS.put(other.id, stranger.id, _inspected_proposal(DEVICE_REF), host=rig.brain)
    target = {"kind": "existing", "robot_id": await _robot_of(rig.w, rig.brain)}
    added = await _park(
        rig.engine,
        registry,
        str(other.team_id),
        other.id,
        stranger.id,
        ADD_PARTS,
        {"inspection_id": kept.id, "target": target},
    )
    assert added.confirmation_id is None
    assert rig.hosts.reached == [] and rig.remote.calls == []


# --- add_parts -----------------------------------------------------------------------------------


async def test_add_parts_from_a_remote_inspection_stamps_the_host_and_writes_via(rig: Rig) -> None:
    registry = rig.registry()
    robot = await _robot_of(rig.w, rig.brain)

    parked = await rig.add_parts(registry, await rig.inspected())

    _offer(parked)
    assert parked.args["host"] == str(rig.brain)
    assert _preview_row(parked.preview, "On")["after"] == ON
    rig.local.calls.clear()
    rig.remote.calls.clear()

    value = _ran(await rig.approve(registry, parked))

    assert value["robot_id"] == robot and len(value["part_ids"]) == 2
    assert rig.remote.names() == ["detect_devices"]  # the robot computer was asked
    assert rig.local.calls == []  # never the laptop
    by_ref = {item.device_ref: item for item in (await rig.config(robot)).identity}
    ssh_ref = device_ref(rig.keys["ed25519"][1])
    assert by_ref[DEVICE_REF].via == ssh_ref and by_ref[ssh_ref].via is None
    assert by_ref[DEVICE_REF].binding is not None and by_ref[DEVICE_REF].protocol is not None


@pytest.mark.parametrize(
    "target", [{"kind": "new", "name": "Fresh"}, {"kind": "none", "name": "Lone board"}]
)
async def test_add_parts_from_a_remote_inspection_refuses_new_or_none_and_says_why(
    rig: Rig, target: dict[str, Any]
) -> None:
    inspection = await rig.inspected()

    parked = await rig.park(ADD_PARTS, rig.registry(), inspection_id=inspection, target=target)

    message = _refused(parked, ToolErrorCode.INVALID_ARGS)
    assert "robot computer" in message and "robot_id" in message


async def test_add_parts_from_a_remote_inspection_refuses_a_robot_that_does_not_own_it(
    rig: Rig, keys: Keys
) -> None:
    await _connect(rig.w, keys, kind="second", target_spec={"name": "Other"})
    foreign = await rig.w.db.scalar(
        select(GraphEntity.id).where(
            GraphEntity.project_id == rig.w.project.id,
            GraphEntity.kind == "physical_robot",
            GraphEntity.name == "Other",
        )
    )
    assert foreign is not None

    parked = await rig.park(
        ADD_PARTS,
        rig.registry(),
        inspection_id=await rig.inspected(),
        target={"kind": "existing", "robot_id": str(foreign)},
    )

    assert parked.confirmation_id is None
    assert parked.result.error is not None and "own" in parked.result.error.message


async def test_a_model_cannot_send_the_host_of_an_add_parts_call(rig: Rig) -> None:
    parked = await rig.park(
        ADD_PARTS,
        rig.registry(),
        inspection_id=await rig.inspected(),
        target={"kind": "existing", "robot_id": await _robot_of(rig.w, rig.brain)},
        host=str(rig.brain),
    )

    assert parked.confirmation_id is None


async def test_add_parts_asks_the_remote_host_and_refuses_when_the_device_left(rig: Rig) -> None:
    registry = rig.registry()
    parked = await rig.add_parts(registry, await rig.inspected())
    rig.remote.devices = []  # unplugged from the robot computer since

    result = await rig.approve(registry, parked)

    assert not result.ok and result.error is not None
    assert "no longer connected" in result.error.message
    robot = await _robot_of(rig.w, rig.brain)
    assert DEVICE_REF not in {i.device_ref for i in (await rig.config(robot)).identity}


async def test_add_parts_refuses_at_approval_when_the_pin_changed_since_the_card(rig: Rig) -> None:
    registry = rig.registry()
    parked = await rig.add_parts(registry, await rig.inspected())
    rig.hosts.pin = {"key_type": "ssh-ed25519", "fingerprint": "SHA256:other"}
    rig.remote.calls.clear()

    result = await rig.approve(registry, parked)

    assert not result.ok and result.error is not None and result.error.message == CHANGED
    assert rig.remote.calls == []


async def test_add_parts_refuses_when_the_computer_changed_hands_during_the_remote_ask(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = rig.registry()
    parked = await rig.add_parts(registry, await rig.inspected())
    robot = await _robot_of(rig.w, rig.brain)

    def taken(*_: Any) -> list[dict[str, Any]]:
        import solus_api.hardware.ssh_host_devices as module

        async def gone(*_a: Any, **_k: Any) -> Any:
            raise APIError(409, "ssh_not_connected", "Another member holds it")

        monkeypatch.setattr(module, "target", gone)
        return [_wire_device()]

    monkeypatch.setattr(rig.remote, "detect_devices", taken)

    result = await rig.approve(registry, parked)

    assert not result.ok
    assert DEVICE_REF not in {i.device_ref for i in (await rig.config(robot)).identity}


async def test_a_remote_inspection_hands_the_remote_host_the_member_to_scope_sources(
    rig: Rig,
) -> None:
    await rig.inspected()

    options = next(call[2] for call in rig.remote.calls if call[0] == "propose_device")
    assert options["member"] == str(rig.w.owner.id) and options["scope"] == str(rig.w.project.id)


async def test_a_remote_agent_failure_at_approval_is_one_fixed_sentence(rig: Rig) -> None:
    registry = rig.registry()
    parked = await rig.add_parts(registry, await rig.inspected())
    rig.remote.fail = HostError("agent_missing")

    result = await rig.approve(registry, parked)

    assert not result.ok and result.error is not None and result.error.message == NO_AGENT


async def test_add_connection_refuses_a_remote_inspection(rig: Rig) -> None:
    bare = {**_wire_proposal(), "level": "transport", "driver_id": None, "params": {}, "rows": []}
    rig.remote.proposal = bare
    inspection = await rig.inspected()

    parked = await rig.park(
        ADD_CONNECTION,
        rig.registry(),
        inspection_id=inspection,
        target={"kind": "existing", "robot_id": await _robot_of(rig.w, rig.brain)},
    )

    assert parked.confirmation_id is None
    assert parked.result.error is not None and "robot computer" in parked.result.error.message


# --- no DB connection is held across the robot (phase review, correctness #2) --------------------


def _watch_pool(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Connections checked out of the pool beyond the test's own, at each call to the robot."""
    pool = rig.engine.sync_engine.pool
    base_held = pool.checkedout()  # type: ignore[attr-defined]
    held: list[int] = []
    for name in ("detect_devices", "propose_device", "listen_restarts"):
        original = getattr(rig.remote, name)

        def spied(*a: Any, _original: Any = original, **k: Any) -> Any:
            held.append(pool.checkedout() - base_held)  # type: ignore[attr-defined]
            return _original(*a, **k)

        monkeypatch.setattr(rig.remote, name, spied)
    return held


async def test_inspect_device_on_a_robot_computer_holds_no_connection_across_the_robot(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _watch_pool(rig, monkeypatch)

    await rig.inspected()

    assert held and set(held) == {0}


async def test_add_parts_on_a_robot_computer_holds_no_connection_across_the_robot(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = rig.registry()
    parked = await rig.add_parts(registry, await rig.inspected())
    held = _watch_pool(rig, monkeypatch)

    result = await rig.approve(registry, parked)

    assert result.ok, result.error
    assert held == [0]


# --- the owner gate runs again after the robot answered (phase review) -------------------------


def _swap_target_during(rig: Rig, monkeypatch: pytest.MonkeyPatch, method: str, mode: str) -> None:
    """Replace the gate's `target` lookup the moment the robot is asked via `method`."""
    import solus_api.hardware.ssh_host_devices as module

    real = ssh_hosts.target

    async def changed_hands(*_a: Any, **_k: Any) -> Any:
        raise APIError(409, "ssh_not_connected", "Another member holds it")

    async def rekeyed(*a: Any, **k: Any) -> Any:
        spec, _fingerprint = await real(*a, **k)
        return spec, "SHA256:other"

    async def removed(*_a: Any, **_k: Any) -> Any:
        raise APIError(404, "not_found", "gone")

    swap = {"changed_hands": changed_hands, "rekeyed": rekeyed, "removed": removed}[mode]
    original = getattr(rig.remote, method)

    def hooked(*a: Any, **k: Any) -> Any:
        monkeypatch.setattr(module, "target", swap)
        return original(*a, **k)

    monkeypatch.setattr(rig.remote, method, hooked)


@pytest.mark.parametrize("mode", ["changed_hands", "rekeyed", "removed"])
async def test_inspect_device_on_a_robot_computer_is_refused_when_it_changed_hands_was_rekeyed_or_removed_during_the_listen(  # noqa: E501
    rig: Rig, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    _swap_target_during(rig, monkeypatch, "propose_device", mode)

    result = await rig.call(INSPECT_DEVICE, host_id=str(rig.brain), device_ref=DEVICE_REF)

    assert not result.ok
    async with rig.sessions() as session:
        events = await session.scalar(
            select(func.count())
            .select_from(DataEvent)
            .where(DataEvent.event_type == "hardware.inspected")
        )
    assert events == 0
    assert not any(e.host == rig.brain for e in INSPECTIONS._entries.values())  # noqa: SLF001


async def test_add_parts_refuses_when_the_computer_was_rekeyed_during_the_remote_ask(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = rig.registry()
    parked = await rig.add_parts(registry, await rig.inspected())
    robot = await _robot_of(rig.w, rig.brain)
    _swap_target_during(rig, monkeypatch, "detect_devices", "rekeyed")

    result = await rig.approve(registry, parked)

    assert not result.ok and result.error is not None and result.error.message == CHANGED
    assert DEVICE_REF not in {i.device_ref for i in (await rig.config(robot)).identity}
