"""SOLUSDEV-326 P10-T1: SIMULATED end-to-end acceptance of robot onboarding on the Arduino chain.

No hardware is connected ("just simulate for now"), so every step here is SIMULATED and its real
check is owed (plan P10 section A). The steps run through the REGISTERED tools
(`build_sol_registry`): each card is parked with `request_confirmation` and approved or rejected
with `decide_confirmation` as the member, the way the gate does it. No model is called (the
gateway is trapped and the credit ledger holds no usage row) and no port is opened (the local
runner refuses every open, and its `pause_serial` only records). The code fork is a fake client
behind the bridge's `dispatch`: file reads and writes go to a scratch folder through the real
companion `MachineServer`; compile, upload and chip read answer recorded plans.
"""

from __future__ import annotations

import json
import re
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from livebench.hardware.driver import DriverRegistry
from livebench.hardware.interrogator import Interrogation
from livebench.hardware.replay import RecordedFrame, ReplayChannel
from livebench.plugins.lb06.lb06_driver import Lb06Driver
from solus_api.agent.command_auto import AUTO_TOOLS
from solus_api.agent.command_gate import COMMAND_TOOLS
from solus_api.agent.confirmations import request_confirmation
from solus_api.agent.dynamic_gate import registered_tool
from solus_api.agent.execution_policy import _BRIDGE_SCHEMAS, _ONSHAPE, BuildExecutionPolicy
from solus_api.agent.modes import DIRECT_WRITE_TOOLS, ActionMode
from solus_api.agent.runtime import build_sol_registry
from solus_api.agent.tools.board_flash import CHIP_READ, SKETCH_COMPILE
from solus_api.agent.tools.hardware_card_registry import RoutineHost
from solus_api.agent.tools.hardware_cards import ADD_PARTS, HARDWARE_CARDS, SET_IN_GRAPH
from solus_api.agent.tools.hardware_onboarding import INSPECT_DEVICE
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import (
    ToolCall,
    ToolDescriptor,
    ToolError,
    ToolErrorCode,
    ToolResult,
)
from solus_api.bridge.allowlist import BridgeToolSpec
from solus_api.bridge.registry import BridgeSession, InMemoryBridgeSessionRegistry
from solus_api.graph.codec import encode_json
from solus_api.graph.live import LiveHub
from solus_api.graph.packet import TelemetryPacket
from solus_api.hardware import sketch_sources
from solus_api.hardware.config import (
    BusMapEntry,
    HardwareConfig,
    ProtocolBinding,
    TransportBinding,
    TransportKind,
)
from solus_api.hardware.detect import ProposalOut
from solus_api.hardware.device_watch import DeviceWatcher
from solus_api.hardware.inspections import INSPECTIONS
from solus_api.livebench.sessions import DeviceBusyError
from solus_api.models import (
    Activity,
    ConfirmationStatus,
    Conversation,
    CreditLedger,
    CreditTxnType,
    GraphEntity,
    SolusEntry,
    ToolConfirmation,
)
from solus_api.orchestration import gateway
from solus_companion.machine.server import MachineServer
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_board_flash import FINGERPRINT
from test_chip_read import READ
from test_device_memory import _fresh_machine
from test_device_memory import host as host
from test_device_watch import _reader
from test_hardware_cards import _approve, _consent, _factory, _line_board, _offer, _on, _park, _ran
from test_hardware_detect import _wire_device, _wire_proposal
from test_hardware_onboarding import _Local
from test_hardware_onboarding import private_home as private_home
from test_hardware_onboarding_sketches import LineRunner
from test_in_graph import _onboard, _Team, _team
from test_local_acquire import MACHINE
from test_plug_in import _owned, _plugged, _states
from test_sketch_sources import linked

PORT_A = "usb:port-1-1.2.3"  # a CH340 clone: no USB serial, so its ref is its port position
PORT_B = "usb:port-1-1.2.4"  # the same board, plugged into the next port
SERIAL = "usb:SERIAL01"  # a board that does have a serial number
SKETCH_DEVICE = "usb:5B42134331"  # the device ref the NanoSixChannels example ships with
FQBN = "arduino:avr:nano:cpu=atmega328old"
SKETCH = "firmware/nano_sensors"
INO = f"{SKETCH}/nano_sensors.ino"
SIX_CHANNELS = (
    Path(__file__).parents[3]
    / "libs/solus-telemetry/arduino/examples/NanoSixChannels/NanoSixChannels.ino"
)
BUILD_ID = "3f0c2f0e-6c1c-4b57-9d53-0f6a7f7f0a11"
UPLOAD = "code.arduino_upload"
WRITE = "machine.write_file"
BOARD_TOOLS = (UPLOAD, CHIP_READ, SKETCH_COMPILE)
PORT_NOTE = "It has no serial number, so it is tied to this USB port."
THREE_PRINTS = (
    "void setup() { Serial.begin(115200); }\n"
    "void loop() {\n"
    "  Serial.print(temp); Serial.print(',');\n"
    "  Serial.print(hum); Serial.print(',');\n"
    "  Serial.println(lux);\n"
    "}\n"
)


# ------------------------------------------------------------------------------ the simulators


class SimRunner(_Local):
    """This computer as SOL reaches it: it enumerates and interrogates what it was given,
    records every pause and resume, and refuses every open."""

    def __init__(self) -> None:
        super().__init__()
        self.devices = []
        self.proposals = {}
        self.proposal = None
        self.port_opens: list[str] = []
        self.log: list[str] = []
        self.pause_error: Exception | None = None

    async def _open(self, kind: str, **kwargs: Any) -> Any:
        self.port_opens.append(kind)
        raise AssertionError("a port was opened")

    def plug(self, ref: str, proposal: dict[str, Any] | None = None) -> None:
        """A simulated CH340 `1a86:7523` at `ref` (no port, no /dev node)."""
        binding = ref.removeprefix("usb:")
        device = {**_wire_device(ref), "pid": 0x7523, "headline": "a CH340 board"}
        device["identity"] = {**device["identity"], "binding": binding, "pid": 0x7523}
        device["identity_basis"] = "port_position" if binding.startswith("port-") else "serial"
        self.devices = [d for d in self.devices if d["device_ref"] != ref] + [device]
        found = json.loads(json.dumps(proposal or _wire_proposal()).replace("5B42134331", binding))
        found.update({"device_ref": ref, "identity": device["identity"]})
        found["identity_basis"] = device["identity_basis"]
        self.proposals[ref] = found

    def unplug(self, ref: str) -> None:
        self.devices = [d for d in self.devices if d["device_ref"] != ref]

    def pause_serial(self, ref: str, project_id: Any, user_id: Any, purpose: str) -> Any:
        if self.pause_error is not None:
            raise self.pause_error
        self.log.append(f"pause:{purpose}:{ref}")
        return lambda: self.log.append("resume")


class SimFork:
    """The code fork as the companion answers it. `machine.*` runs on the real companion
    `MachineServer` over a scratch folder; the Arduino tools answer recorded plans. Every call is
    kept, so a test can say what reached the fork and what did not."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.server = MachineServer(root)
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.size = "1924 bytes"

    def of(self, name: str) -> list[dict[str, Any]]:
        return [args for called, args in self.calls if called == name]

    def executed(self, name: str) -> list[dict[str, Any]]:
        return [args for args in self.of(name) if args.get("dry_run") is not True]

    async def dispatch(self, session: Any, name: str, args: dict[str, Any], **_: Any) -> ToolResult:
        self.calls.append((name, dict(args)))
        if name == "machine.read_code_file":
            path = self.root / args["path"]
            if not path.is_file():
                return sim_refusal()
            text = path.read_text()
            return ToolResult.success(
                "c", {"path": args["path"], "encoding": "utf-8", "content": text}
            )
        if name == WRITE:
            done = await self.server.call_tool("write_file", dict(args))
            if done.isError or done.structuredContent is None:
                return sim_refusal()
            return ToolResult.success("c", done.structuredContent)
        return ToolResult.success("c", self._arduino(name, args))

    def _arduino(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if args.get("dry_run") is True:
            values = [
                ("Workspace", "/work"),
                ("Sketch", args["sketch"]),
                ("Commit", "a1b2c3d4e5f6 (clean)"),
                ("Device", args.get("device_ref", "-")),
                ("Application size", self.size),
                ("Plan fingerprint", FINGERPRINT),
            ]
            rows = [{"label": label, "before": None, "after": value} for label, value in values]
            return {"ok": True, "dry_run": True, "preview": rows, "fingerprint": FINGERPRINT}
        if name == SKETCH_COMPILE:
            return {"ok": True, "dry_run": False, "build_id": BUILD_ID}
        if name == CHIP_READ:
            return dict(READ)
        return {"device_state": "flashed", "ok": True, "started": True, "exit_code": 0}


def sim_refusal() -> ToolResult:
    return ToolResult.failure("c", ToolError(code=ToolErrorCode.NOT_FOUND, message="refused"))


def sim_spec(server: str, tool: str, *, gated: bool) -> BridgeToolSpec:
    descriptor = ToolDescriptor(
        name=f"{server}.{tool}",
        description=tool,
        params={"type": "object"},
        returns={"type": "object"},
        requires_confirmation=gated,
        consent_summary="do a thing" if gated else None,
    )
    return BridgeToolSpec(server=server, remote_name=tool, descriptor=descriptor)


def sim_bridge(team: _Team) -> InMemoryBridgeSessionRegistry:
    """A live companion of Alice's for this project, advertising the Arduino chain."""

    async def send(frame: str) -> None:
        return None

    async def close(code: int) -> None:
        return None

    specs = (
        sim_spec("machine", "read_code_file", gated=False),
        sim_spec("machine", "write_file", gated=True),
        sim_spec("code", "arduino_compile", gated=True),
        sim_spec("code", "arduino_upload", gated=True),
        sim_spec("code", "arduino_read_chip", gated=True),
    )
    bridge = InMemoryBridgeSessionRegistry()
    bridge.bind(
        BridgeSession(
            session_id=uuid.uuid4().hex,
            user_id=team.alice_id,
            team_id=uuid.UUID(team.team),
            project_id=team.project_id,
            companion_instance_id=MACHINE,
            companion_version="0.1.0",
            protocol_version=1,
            connected_at=datetime.now(UTC),
            token_exp=datetime.now(UTC),
            inventory=specs,
            send=send,
            close=close,
            max_inflight=4,
        )
    )
    return bridge


@pytest.fixture(autouse=True)
def model_trap(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setattr(INSPECTIONS, "_entries", type(INSPECTIONS._entries)())
    calls: list[str] = []
    for name in ("stream", "complete", "computer_use"):
        monkeypatch.setattr(gateway, name, lambda *a, _n=name, **k: calls.append(_n))
    return calls


@pytest.fixture
def fork(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimFork:
    """The fork behind every bridge dispatch the tools make (tool calls, preview reads and the
    sketch reader), over a scratch workspace holding the NanoSixChannels example."""
    (tmp_path / SKETCH).mkdir(parents=True)
    shutil.copy(SIX_CHANNELS, tmp_path / INO)
    fake = SimFork(tmp_path)
    for module in ("solus_api.bridge.tool", "solus_api.bridge.service"):
        monkeypatch.setattr(f"{module}.dispatch", fake.dispatch)
    monkeypatch.setattr(sketch_sources, "dispatch", fake.dispatch)
    return fake


def sim_sol(
    engine: AsyncEngine, team: _Team, runner: Any, bridge: Any = None, **options: Any
) -> ToolRegistry:
    return build_sol_registry(
        _factory(engine),
        team.project_id,
        user_id=team.alice_id,
        team_id=uuid.UUID(team.team),
        bridge=bridge,
        hardware_local=runner,
        graph_hub=LiveHub(),
        **options,
    )


async def sim_no_model(db: AsyncSession, trapped: list[str]) -> None:
    ledger = await db.scalar(
        select(func.count())
        .select_from(CreditLedger)
        .where(CreditLedger.type == CreditTxnType.USAGE)
    )
    assert trapped == [] and ledger == 0


async def sim_read(registry: ToolRegistry, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    result = await registry.invoke(ToolCall(tool=tool, args=args))
    assert result.ok and result.value is not None, result.error
    return result.value


async def sim_slot(client: AsyncClient, team: _Team, headers: dict[str, str]) -> dict[str, Any]:
    response = await client.get(team.url("sol", "cards", "open"), headers=headers)
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


def sim_lone(team: _Team, ref: str) -> dict[str, Any]:
    """The lone-board `add_parts` arguments for a four-column board this member inspected."""
    proposal = _on(ref, _line_board())
    proposal["identity"] = {**proposal["identity"], "binding": ref.removeprefix("usb:")}
    proposal["identity_basis"] = "port_position" if ref.startswith("usb:port-") else "serial"
    kept = INSPECTIONS.put(team.project_id, team.alice_id, ProposalOut.model_validate(proposal))
    return {"inspection_id": kept.id, "target": {"kind": "none", "name": "Nano"}}


async def sim_parts(db: AsyncSession) -> list[GraphEntity]:
    await db.rollback()  # read what the tools committed
    rows = await db.scalars(select(GraphEntity).where(GraphEntity.kind == "part"))
    return list(rows)


async def sim_detected(
    client: AsyncClient, team: _Team, headers: dict[str, str]
) -> dict[str, dict[str, Any]]:
    response = await client.get(team.url("hardware", "detected"), headers=headers)
    assert response.status_code == 200, response.text
    return {row["device_ref"]: row for row in response.json()["data"]}


async def sim_ids(client: AsyncClient, headers: dict[str, str], url: str) -> set[str]:
    response = await client.get(url, headers=headers)
    assert response.status_code == 200, response.text
    rows = response.json()["data"]
    return {str(row["id"]) for row in (rows["items"] if isinstance(rows, dict) else rows)}


def sim_app(app: FastAPI, runner: Any) -> None:
    app.state.bench_local = runner
    if hasattr(app.state, "hardware_connections"):
        app.state.hardware_connections.local = runner


# ------------------------------------------------------------------------------------- step 1


async def test_step_1_plug_in_is_inspected_with_no_model_and_leaves_exactly_one_card(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    app: FastAPI,
    engine: AsyncEngine,
    host: list[str | None],
    model_trap: list[str],
) -> None:
    team = await _owned(client, alice_headers, bob_headers, db)
    hub, runner = LiveHub(), SimRunner()
    runner.plug(PORT_A)
    _reader(hub, team.project, str(team.alice_id))

    await _plugged(app, hub, runner)  # SIMULATED: a CH340 1a86:7523, no serial, port 1-1.2.3

    assert await _states(app, team.project) == {PORT_A: "inspected"}
    assert [asked["device_ref"] for asked in runner.asked] == [PORT_A] and model_trap == []
    kept = INSPECTIONS.latest(team.project_id, team.alice_id, PORT_A)
    assert kept is not None and [row.address for row in kept.proposal.rows] == ["1", "2"]
    assert kept.proposal.identity_basis == "port_position"
    # the owner's first turn: the plug-in's inspection answers it, and no port opens
    sol = sim_sol(engine, team, runner)
    seen = await sim_read(sol, INSPECT_DEVICE, {"device_ref": PORT_A})
    assert seen["inspection_id"] == kept.id and len(runner.asked) == 1
    # the first card is parked as the gate would (in the owner's conversation), and is the only
    # one in the slot
    chat = Conversation(
        project_id=team.project_id, team_id=uuid.UUID(team.team), created_by=team.alice_id
    )
    db.add(chat)
    await db.commit()
    args = {"inspection_id": kept.id, "target": {"kind": "new", "name": "Rover"}}
    async with _factory(engine)() as session:
        parked = await request_confirmation(
            session,
            sol,
            ToolCall(tool=ADD_PARTS, args=args),
            project_id=team.project_id,
            team_id=uuid.UUID(team.team),
            user_id=team.alice_id,
            conversation_id=chat.id,
        )
        await session.commit()
    assert parked is not None
    _offer(parked)
    slot = await sim_slot(client, team, alice_headers)
    assert slot["card"]["tool"] == ADD_PARTS and slot["queued"] == 0
    assert slot["card"]["confirmation_id"] == str(parked.confirmation_id)
    assert PORT_NOTE in slot["card"]["card"]["body"]
    assert (await sim_slot(client, team, bob_headers))["card"] is None  # a teammate's slot
    assert runner.port_opens == []
    await sim_no_model(db, model_trap)


# ------------------------------------------------------------------------------------- step 2


class ThreeColumns(LineRunner):
    """The real runner hearing a board that prints three numbers a line."""

    def _listen(self, identity: Any, **_: Any) -> list[Any]:
        self.listens.append(identity.device_ref)
        heard = Interrogation(
            interrogator_id="framing",
            driver_id="raw-lines",
            params={"baud": self.baud},
            bus_map=[BusMapEntry(protocol="raw-lines", address=a, model=None) for a in "012"],
            evidence=[],
            confidence=0.25,
            summary="3 float channels at 50 Hz",
            details={"framing": "csv", "channel_count": 3, "update_hz": 50.0},
        )
        return [heard]


async def test_step_2_a_sketch_names_the_channels_the_card_says_why_and_add_writes_the_part(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
    fork: SimFork,
    monkeypatch: pytest.MonkeyPatch,
    model_trap: list[str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await _consent(db)
    (fork.root / INO).write_text(THREE_PRINTS)
    await linked(db, team, team.alice_id, INO)
    runner = ThreeColumns(monkeypatch)  # SIMULATED: a board printing temp,hum,lux at 115200
    sol = sim_sol(engine, team, runner, sim_bridge(team))

    seen = await sim_read(sol, INSPECT_DEVICE, {"device_ref": SKETCH_DEVICE})

    assert seen["stream"]["names"] == ["temp", "hum", "lux"]
    assert [match["label"] for match in seen["repo_matches"]] == ["nano_sensors.ino"]
    assert str(fork.root) not in str(seen)  # no workspace path reaches the model
    args = {"inspection_id": seen["inspection_id"], "target": {"kind": "none", "name": "Nano"}}
    parked = await _park(engine, sol, team.team, team.project_id, team.alice_id, ADD_PARTS, args)
    card = _offer(parked)
    assert card["title"] == "Add this board as a part"
    assert card["body"] == (
        f"`{SKETCH_DEVICE}` prints 3 values per line in the same order as `nano_sensors.ino`: "
        "`temp`, `hum`, `lux` at your sketch's baud."
    )
    assert await sim_parts(db) == []  # parked: nothing written

    value = _ran(await _approve(engine, sol, parked, team.project_id, team.alice_id))

    (part,) = await sim_parts(db)
    assert part.id == uuid.UUID(value["part_id"]) and part.external_ref == SKETCH_DEVICE
    entry = await db.scalar(select(SolusEntry).where(SolusEntry.configured_entity_id == part.id))
    assert entry is not None and entry.payload is not None
    assert [c["name"] for c in entry.payload["component"]["telemetry"]] == ["temp", "hum", "lux"]
    assert runner.listens == [SKETCH_DEVICE]
    await sim_no_model(db, model_trap)


# ------------------------------------------------------------------------------------- step 3


async def test_step_3_not_now_survives_a_rebuild_from_the_database(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    app: FastAPI,
    engine: AsyncEngine,
    host: list[str | None],
    model_trap: list[str],
) -> None:
    team = await _owned(client, alice_headers, bob_headers, db)
    runner = SimRunner()
    runner.plug(PORT_A)
    sim_app(app, runner)
    hub = LiveHub()
    _reader(hub, team.project, str(team.alice_id))
    await _plugged(app, hub, runner)
    kept = INSPECTIONS.latest(team.project_id, team.alice_id, PORT_A)
    assert kept is not None
    sol = sim_sol(engine, team, runner)
    args = {"inspection_id": kept.id, "target": {"kind": "new", "name": "Rover"}}
    parked = await _park(engine, sol, team.team, team.project_id, team.alice_id, ADD_PARTS, args)

    said = await client.post(
        team.url("sol", "confirmations", str(parked.confirmation_id)),
        json={"decision": "reject"},
        headers=alice_headers,
    )

    assert said.status_code == 200, said.text
    assert (await _fresh_machine(app, team.project))["dismissed"] == {str(team.alice_id): [PORT_A]}
    # rebuild: an empty inspection store and a new watcher; only the database remains
    INSPECTIONS._entries.clear()
    fresh_hub = LiveHub()
    _reader(fresh_hub, team.project, str(team.alice_id))
    watcher = DeviceWatcher(fresh_hub, runner, sessions=app.state.sessionmaker)
    await watcher._tick()
    await watcher.settled()
    assert [asked["device_ref"] for asked in runner.asked] == [PORT_A]  # not inspected again
    assert INSPECTIONS.latest(team.project_id, team.alice_id, PORT_A) is None
    mine = await sim_detected(client, team, alice_headers)
    assert mine[PORT_A]["dismissed"] is True and mine[PORT_A]["bound_to"] is None
    theirs = await sim_detected(client, team, bob_headers)
    assert theirs[PORT_A]["dismissed"] is False  # Bob's own answer
    assert runner.port_opens == []
    await sim_no_model(db, model_trap)


async def test_step_3_a_replug_names_the_same_part_by_serial_and_only_the_port_without_one(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    app: FastAPI,
    engine: AsyncEngine,
    host: list[str | None],
    model_trap: list[str],
) -> None:
    team = await _owned(client, alice_headers, bob_headers, db)
    runner = SimRunner()
    sim_app(app, runner)
    sol = sim_sol(engine, team, runner)
    me = (team.project_id, team.alice_id)
    held = {}
    for ref in (SERIAL, PORT_A):  # both boards were added earlier as lone parts
        runner.plug(ref, _line_board())
        parked = await _park(engine, sol, team.team, *me, ADD_PARTS, sim_lone(team, ref))
        held[ref] = _ran(await _approve(engine, sol, parked, *me))
    runner.devices = []

    # the board with a serial number: another port, the same ref, the same part
    runner.plug(SERIAL, _line_board())
    rows = await sim_detected(client, team, alice_headers)
    assert rows[SERIAL]["bound_to"] == held[SERIAL]["part_id"]
    # the board with none: the new port is a new ref; it claims no part, and the card says why
    runner.unplug(SERIAL)
    runner.plug(PORT_B, _line_board())
    rows = await sim_detected(client, team, alice_headers)
    assert rows[PORT_B]["bound_to"] is None and rows[PORT_B]["identity_basis"] == "port_position"
    parked = await _park(engine, sol, team.team, *me, ADD_PARTS, sim_lone(team, PORT_B))
    assert PORT_NOTE in _offer(parked)["body"]
    assert held[PORT_A]["part_id"] != held[SERIAL]["part_id"]
    assert runner.port_opens == []
    await sim_no_model(db, model_trap)


# ------------------------------------------------------------------------------------- step 4


async def test_step_4_a_port_another_program_holds_is_said_busy(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    app: FastAPI,
    engine: AsyncEngine,
    host: list[str | None],
    fork: SimFork,
    model_trap: list[str],
) -> None:
    team = await _owned(client, alice_headers, bob_headers, db)
    runner = SimRunner()
    runner.plug(PORT_A)
    runner.busy = True  # SIMULATED: the serial owner's DeviceBusyError
    hub = LiveHub()
    _reader(hub, team.project, str(team.alice_id))
    await _plugged(app, hub, runner)
    assert await _states(app, team.project) == {PORT_A: "busy"}
    sol = sim_sol(engine, team, runner, sim_bridge(team))

    heard = await sol.invoke(ToolCall(tool=INSPECT_DEVICE, args={"device_ref": PORT_A}))
    assert heard.ok is False and heard.error is not None
    assert "busy" in heard.error.message.lower()

    # and a chip read the person approved: the pause finds the port held, and the card says so
    runner.pause_error = DeviceBusyError(PORT_A, None)
    args = {"sketch": SKETCH, "fqbn": FQBN, "device_ref": PORT_A}
    parked = await _park(engine, sol, team.team, team.project_id, team.alice_id, CHIP_READ, args)
    done = await _approve(engine, sol, parked, team.project_id, team.alice_id)
    assert done.ok is False and done.error is not None
    assert "busy" in done.error.message.lower()
    assert fork.executed(CHIP_READ) == [] and runner.log == []  # nothing reached the board
    assert runner.port_opens == []
    await sim_no_model(db, model_trap)


# ------------------------------------------------------------------------------------- step 5


async def sim_lines(source: str, count: int) -> list[TelemetryPacket]:
    """The lines the flashed sketch prints, as its source states them (device_id, names, units),
    replayed through the real lb06 driver: a recording, not a port."""
    device = re.search(r'SolusTelemetry telemetry\(Serial, "([^"]+)"\)', source)
    channels = re.findall(r'telemetry\.add\("([^"]+)", [^,]+, "([^"]+)"\)', source)
    assert device is not None and len(channels) == 6
    frames = []
    for seq in range(count):
        packet = TelemetryPacket(
            device_id=device[1],
            timestamp=datetime(2026, 1, 1, tzinfo=UTC),
            values={name: 1.0 + seq for name, _ in channels},
            units=dict(channels),
            seq=seq,
        )
        frames.append(RecordedFrame(at_s=seq * 0.01, payload=encode_json(packet).encode() + b"\n"))
    identity = TransportBinding(kind=TransportKind.USB_SERIAL, binding=device[1][4:])
    config = HardwareConfig(
        robot_entity_id=uuid.uuid4(),
        identity=identity,
        protocol=ProtocolBinding(driver_id="lb06", params={"baud": 115200, "timeout_s": 0.1}),
        provenance={"identity": {"by": "detected"}, "protocol": {"by": "user"}},  # type: ignore[dict-item]
    )
    registry = DriverRegistry()
    registry.register(Lb06Driver)
    stream = registry.open_source(config, ReplayChannel(TransportKind.USB_SERIAL, identity, frames))
    heard: list[TelemetryPacket] = []
    async for packet in stream:
        heard.append(packet)
        if len(heard) == count:
            break
    await stream.aclose()
    return heard


async def test_step_5_read_edit_compile_flash_each_its_own_card_and_six_named_channels(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
    fork: SimFork,
    model_trap: list[str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await _consent(db)
    runner = SimRunner()
    runner.plug(PORT_A, _line_board())  # SIMULATED: the Nano is plugged in throughout
    sol = sim_sol(engine, team, runner, sim_bridge(team))
    me = (team.project_id, team.alice_id)
    # the board is already a part of this project, keyed by its port-position ref
    added = await _park(engine, sol, team.team, *me, ADD_PARTS, sim_lone(team, PORT_A))
    part = _ran(await _approve(engine, sol, added, *me))["part_id"]
    ino = fork.root / INO
    original = ino.read_text()

    # 1. read the chip: its own card; the answer is "unknown build"
    chip_args = {"sketch": SKETCH, "fqbn": FQBN, "device_ref": PORT_A}
    read = await _park(engine, sol, team.team, *me, CHIP_READ, chip_args)
    assert read.card is not None and read.card["resumes"] is True
    assert fork.executed(CHIP_READ) == [] and runner.log == []  # parked: nothing happened
    answer = _ran(await _approve(engine, sol, read, *me))
    assert answer["match"] is None and answer["readback_id"] == READ["readback_id"]
    assert runner.log == [f"pause:chip_read:{PORT_A}", "resume"]
    assert fork.executed(CHIP_READ) == [chip_args]  # no ownership token, ever

    # 2. edit: the device_id the sketch reports becomes this board's ref (a diff card)
    edited = original.replace(SKETCH_DEVICE, PORT_A)
    assert edited != original
    write = await _park(engine, sol, team.team, *me, WRITE, {"path": INO, "content": edited})
    assert write.card is not None and write.card["title"] == "Edit `nano_sensors.ino`"
    shown = json.dumps(write.preview)
    assert SKETCH_DEVICE in shown and PORT_A in shown
    assert ino.read_text() == original  # parked: not written
    _ran(await _approve(engine, sol, write, *me))
    assert ino.read_text() == edited

    # 3. compile: its own card, offline, nothing on the board changes
    compile_args = {"sketch": SKETCH, "fqbn": FQBN}
    built = await _park(engine, sol, team.team, *me, SKETCH_COMPILE, compile_args)
    assert built.card is not None and "Nothing on the board changes." in built.card["body"]
    assert fork.executed(SKETCH_COMPILE) == []
    build_id = _ran(await _approve(engine, sol, built, *me))["build_id"]
    assert build_id == BUILD_ID

    # 4. flash: an approval card; the token is bound to the card's plan, device and build
    flash_args = {**compile_args, "build_id": build_id, "device_ref": PORT_A}
    flash = await _park(engine, sol, team.team, *me, UPLOAD, flash_args)
    assert flash.card is not None and flash.card["kind"] == "approval"
    rows = {row["label"]: row["after"] for row in flash.preview}
    assert rows["Plan fingerprint"] == FINGERPRINT and rows["Device"] == PORT_A
    assert rows["Part"] == part and READ["readback_id"] in rows["Saved firmware"]
    assert fork.executed(UPLOAD) == []
    runner.log.clear()
    flashed = _ran(await _approve(engine, sol, flash, *me))
    assert flashed["device_state"] == "flashed" and flashed["resumed"] is True
    assert runner.log == [f"pause:upload:{PORT_A}", "resume"]
    registered, executed = fork.of(UPLOAD)[-2:]
    token = executed["ownership_token"]
    assert re.fullmatch(r"[0-9a-f]{32}", token)
    assert registered == {**flash_args, "dry_run": True, "ownership_token": token}
    assert executed == {**flash_args, "ownership_token": token}
    row = await db.get(ToolConfirmation, flash.confirmation_id)
    assert row is not None and row.status is ConfirmationStatus.APPROVED
    assert token not in json.dumps([row.args, row.preview, row.card, flashed])
    history = await db.scalar(select(Activity).where(Activity.type == "firmware.flashed"))
    assert history is not None and history.payload["device_ref"] == PORT_A
    assert history.entity_ids == [part] and token not in json.dumps(history.payload)

    # 5. the recorded lines of the flashed sketch: six named channels with units
    packets = await sim_lines(ino.read_text(), 5)
    assert {p.device_id for p in packets} == {PORT_A} and [p.seq for p in packets] == [
        0,
        1,
        2,
        3,
        4,
    ]
    assert packets[0].units == {
        "base.velocity": "m/s",
        "base.yaw_rate": "rad/s",
        "imu.accel_z": "m/s^2",
        "motor.current": "A",
        "battery.voltage": "V",
        "chassis.temperature": "degC",
    }
    assert set(packets[0].values) == set(packets[0].units)
    assert runner.port_opens == []
    await sim_no_model(db, model_trap)


async def test_step_5_a_build_that_changed_after_its_card_is_never_flashed(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
    fork: SimFork,
    model_trap: list[str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    runner = SimRunner()
    sol = sim_sol(engine, team, runner, sim_bridge(team))
    args = {"sketch": SKETCH, "fqbn": FQBN, "build_id": BUILD_ID, "device_ref": PORT_A}
    parked = await _park(engine, sol, team.team, team.project_id, team.alice_id, UPLOAD, args)
    fork.size = "2048 bytes"  # another build under the same id

    refused = await _approve(engine, sol, parked, team.project_id, team.alice_id)

    assert refused.ok is False
    assert fork.executed(UPLOAD) == [] and runner.log == []
    await sim_no_model(db, model_trap)


# ------------------------------------------------------------------------------------- step 6


async def test_step_6_every_hardware_card_tool_parks_and_none_is_an_owned_routine(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    engine: AsyncEngine,
    fork: SimFork,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    registry = sim_sol(
        engine,
        team,
        SimRunner(),
        sim_bridge(team),
        hardware_bus_writes=True,  # SOLUS_HARDWARE_BUS_WRITES=1
        routine_host=RoutineHost(object(), object(), object(), 3600),
    )
    carded = {*HARDWARE_CARDS, *BOARD_TOOLS}
    gated = carded | {
        tool.descriptor.name
        for tool in registry.tools()
        if tool.descriptor.requires_confirmation
        and (tool.descriptor.name.startswith("hardware.") or tool.descriptor.name in BOARD_TOOLS)
    }
    assert all(registered_tool(registry, name) is not None for name in carded)
    lists = (AUTO_TOOLS, _ONSHAPE, set(_BRIDGE_SCHEMAS), DIRECT_WRITE_TOOLS, COMMAND_TOOLS)
    policy = BuildExecutionPolicy(registry, ActionMode.DO)
    for name in sorted(gated):
        tool = registered_tool(registry, name)
        assert tool is not None and getattr(tool, "_build_authority", None) is None, name
        assert not any(name in members for members in lists), name
        assert await policy.prepare(ToolCall(tool=name, args={})) is False, name  # to the gate


# ------------------------------------------------------------------------------------- step 7


async def test_step_7_adding_to_the_graph_shows_the_robot_and_removing_keeps_it_on_the_page(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
    model_trap: list[str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await _consent(db)
    result = await _onboard(db, team)  # a detected arm: a robot, two parts, one brain
    robot = str(result.robot.id)
    parts = {str(p) for p in result.part_ids}
    sol = sim_sol(engine, team, SimRunner())
    me = (team.project_id, team.alice_id)
    topology = team.url("hardware", "robots", robot, "topology")
    listing = team.url("hardware", "parts")

    # before: Alice's alone; the teammate sees nothing
    assert (await client.get(topology, headers=alice_headers)).status_code == 200
    assert (await client.get(topology, headers=bob_headers)).status_code == 404
    assert not parts & await sim_ids(client, bob_headers, listing)

    parked = await _park(
        engine, sol, team.team, *me, SET_IN_GRAPH, {"entity_id": robot, "in_graph": True}
    )
    _offer(parked)
    assert (await client.get(topology, headers=bob_headers)).status_code == 404  # parked only
    _ran(await _approve(engine, sol, parked, *me))
    seen = await client.get(topology, headers=bob_headers)
    assert seen.status_code == 200, seen.text
    assert {"brain", "bus"} <= {node["role"] for node in seen.json()["data"]["nodes"]}
    assert parts <= await sim_ids(client, bob_headers, listing)

    removed = await _park(
        engine, sol, team.team, *me, SET_IN_GRAPH, {"entity_id": robot, "in_graph": False}
    )
    _ran(await _approve(engine, sol, removed, *me))
    assert (await client.get(topology, headers=bob_headers)).status_code == 404
    # the Hardware page's list keeps it for its onboarder
    assert parts <= await sim_ids(client, alice_headers, listing)
    assert (await client.get(topology, headers=alice_headers)).status_code == 200
    await sim_no_model(db, model_trap)
