"""SOLUSDEV-326 P9-T9: cross-layer acceptance of "a board the user designed" on the motor_driver
fixture. Every step goes through the REGISTERED tools (`build_sol_registry`, a fake local runner),
cards park and are approved through the real confirmation path, no model is called (the gateway is
trapped and the credit ledger is empty at the end) and no port is opened (the runner refuses
every open). Fixture-only: the KiCad graph is the fixture netlist through the real parser and
mapping, the firmware is a copy of the fixture's `fw/` in a scratch folder."""

from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path
from typing import Any

import pytest
from fixtures.motor_driver_board import FIXTURE_DIR
from httpx import AsyncClient
from solus_api.agent.runtime import build_sol_registry
from solus_api.agent.tools.hardware_board import CHECK_FIRMWARE, PIN_MAP
from solus_api.agent.tools.hardware_board_card import ADD_BOARD
from solus_api.agent.tools.hardware_onboarding import INSPECT_DEVICE
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall
from solus_api.graph import kinds
from solus_api.graph.live import LiveHub
from solus_api.hardware.device_watch import DeviceWatcher
from solus_api.hardware.inspections import INSPECTIONS
from solus_api.hardware.local_sources import VerifiedHardwareSource
from solus_api.hardware.store import read_entity_config
from solus_api.models import CreditLedger, CreditTxnType, GraphEdge, GraphEntity
from solus_api.orchestration import gateway
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_hardware_board_writes import ROLES, seeded_team
from test_hardware_boards import REF, add_board_part, seed_board
from test_hardware_cards import _approve, _consent, _events, _factory, _offer, _park, _pure, _ran
from test_hardware_cards import _Runner as _CardRunner
from test_hardware_detect import _wire_device, _wire_proposal
from test_hardware_onboarding import _Local
from test_in_graph import _Team, _team

ST_VID, ST_PID = 0x0483, 0x5740
SERIAL_A, SERIAL_B = "usb:A", "usb:B"
FAMILY = "An STM32 board is plugged in, and this design uses one."
INO = "fw/motor_driver/motor_driver.ino"


class _NoPorts(_Local):
    """This computer as SOL reaches it: enumerates and interrogates, refuses every open."""

    def __init__(self) -> None:
        super().__init__()
        self.port_opens: list[str] = []
        self.devices = []
        self.proposals = {}

    async def _open(self, kind: str, **kwargs: Any) -> Any:
        self.port_opens.append(kind)
        raise AssertionError("a port was opened")

    def stlink(self, ref: str) -> None:
        """Plug in a simulated 0483:5740 with this serial (no port, no /dev node)."""
        device = {**_wire_device(ref), "vid": ST_VID, "pid": ST_PID, "headline": "an STM32"}
        device["identity"] = {
            **device["identity"],
            "binding": ref[4:],
            "vid": ST_VID,
            "pid": ST_PID,
        }
        self.devices.append(device)
        proposal = json.loads(json.dumps(_wire_proposal()).replace("5B42134331", ref[4:]))
        proposal.update({"device_ref": ref, "headline": "an STM32", "identity": device["identity"]})
        self.proposals[ref] = proposal


class _Folder:
    """The authorized local folder holding fw/, read as a verified source. The real local reader
    refuses a `.ino` (a known gap, T4), so this serves the bytes the way a granted ref would."""

    def __init__(self, root: Path) -> None:
        self.ino = root / INO

    def read_source(self, project: uuid.UUID, account: uuid.UUID, ref: str) -> Any:
        return VerifiedHardwareSource(ref, ".ino", self.ino.read_bytes(), self.ino.name)

    def fix(self) -> None:
        self.ino.write_text(self.ino.read_text().replace("PB1", "PB0"))


@pytest.fixture(autouse=True)
def model_trap(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setattr(INSPECTIONS, "_entries", type(INSPECTIONS._entries)())
    calls: list[str] = []
    for name in ("stream", "complete", "computer_use"):
        monkeypatch.setattr(gateway, name, lambda *a, _n=name, **k: calls.append(_n))
    return calls


@pytest.fixture
def folder(tmp_path: Path) -> _Folder:
    shutil.copytree(FIXTURE_DIR / "fw", tmp_path / "fw")
    return _Folder(tmp_path)


def _sol(
    engine: AsyncEngine, team: _Team, runner: Any, folder: _Folder | None = None
) -> ToolRegistry:
    registry = build_sol_registry(
        _factory(engine),
        team.project_id,
        user_id=team.alice_id,
        hardware_local=runner,
        graph_hub=LiveHub(),
    )
    for tool in registry.tools():
        if tool.descriptor.name == CHECK_FIRMWARE and folder is not None:
            tool.sources = folder  # type: ignore[attr-defined]
    return registry


async def _read(registry: ToolRegistry, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    result = await registry.invoke(ToolCall(tool=tool, args=args))
    assert result.ok and result.value is not None, result.error
    return result.value


async def _parts(db: AsyncSession) -> list[GraphEntity]:
    await db.rollback()  # read what the tools committed
    rows = await db.scalars(select(GraphEntity).where(GraphEntity.kind == kinds.PART))
    return list(rows)


async def _findings(db: AsyncSession) -> list[GraphEntity]:
    await db.rollback()
    rows = await db.scalars(select(GraphEntity).where(GraphEntity.kind == kinds.FINDING))
    return list(rows)


async def _model_calls_are_zero(db: AsyncSession, trapped: list[str]) -> None:
    ledger = await db.scalar(
        select(func.count())
        .select_from(CreditLedger)
        .where(CreditLedger.type == CreditTxnType.USAGE)
    )
    assert trapped == [] and ledger == 0


async def _add(engine: AsyncEngine, sol: ToolRegistry, team: _Team, args: dict[str, Any]) -> Any:
    return await _park(engine, sol, team.team, team.project_id, team.alice_id, ADD_BOARD, args)


EXPECTED_ROWS = {
    "M1_PWM": (["PA8"], "U2", "IN1"),
    "ISENSE": (["PB0"], "U2", "shunt R12, 10 mOhm, gain 20"),
    "ENC_A": (["PA0"], "J2", "pin 1"),
    "ENC_B": (["PA1"], "J2", "pin 2"),
    "CAN_RX": (["PA11"], "U3", "R"),
    "CAN_TX": (["PA12"], "U3", "D"),
    "DRV_TEMP": (["PA4"], "TH1", "pin 1"),
}


async def test_steps_1_to_4_pin_map_card_mismatch_and_its_resolution(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
    folder: _Folder,
    model_trap: list[str],
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)  # 1. synced
    await _consent(db)
    runner = _NoPorts()
    sol = _sol(engine, team, runner, folder)
    assert {PIN_MAP, CHECK_FIRMWARE, ADD_BOARD} <= {d.name for d in sol.list()}

    # 2. one row per net, as the schematic states
    (board,) = (await _read(sol, PIN_MAP, {}))["boards"]
    assert board["board"] == {
        "name": "motor_driver",
        "source": "kicad:motor_driver",
        "components": 16,
        "nets": 19,
    }
    got = {
        r["net"]: (r["pins"], r["goes_to"][0]["refdes"], r["goes_to"][0]["detail"])
        for r in board["pins"]
    }
    assert got == EXPECTED_ROWS and all(len(r["goes_to"]) == 1 for r in board["pins"])
    assert board["limits"][0] == {
        "quantity": "current_a",
        "value": 60.0,
        "unit": "A",
        "source": "kicad:Q1",
    }

    # 3. parking writes nothing; approval writes the board and 5 planned parts
    parked = await _add(engine, sol, team, {"component_id": str(seeded.mcu)})
    assert _offer(parked)["title"] == "Add motor_driver as a board"
    assert await _parts(db) == []
    await _pure(sol, parked, _CardRunner())
    value = _ran(await _approve(engine, sol, parked, team.project_id, team.alice_id))
    parts = await _parts(db)
    planned = [p for p in parts if "role" in p.attrs]
    (board_part,) = [p for p in parts if "design" in p.attrs]
    assert len(parts) == 6 and {p.attrs["role"] for p in planned} == ROLES
    assert value["board"] == "motor_driver" and value["bound"] is False
    assert all(p.attrs["expected_from"].startswith("kicad:") for p in planned)
    for p in planned:
        _, config = await read_entity_config(db, team.project_id, p.id)
        assert config is not None and config.component is not None
        assert config.component.lifecycle == "planned"
        assert config.provenance_of("component").by == "sol"
    edges = list(await db.scalars(select(GraphEdge)))
    assert {e.relation_type for e in edges if e.src_id == board_part.id} == {"contains"}
    assert [e for e in edges if e.relation_type == "same_as"] == []  # a plan is not a component
    (motor,) = [p for p in planned if p.attrs["role"] == "motor"]
    _, mconfig = await read_entity_config(db, team.project_id, motor.id)
    assert mconfig is not None and mconfig.component is not None
    assert mconfig.component.limits is not None
    assert mconfig.component.limits.values == {"current_a": 60.0}
    assert mconfig.provenance_of("component.limits.values.current_a").source == "kicad:Q1"
    [(_, added)] = await _events(db, "hardware.board_added")
    assert added == {"expected_count": 5, "limit_count": 3, "bound": False}

    # 4. the firmware in the folder: one finding, line 5
    args = {"component_id": str(seeded.mcu), "source_ref": REF}
    (mismatch,) = (await _read(sol, CHECK_FIRMWARE, args))["mismatches"]
    assert (mismatch["kind"], mismatch["code"], mismatch["schematic"]) == ("pin", "PB1", "PB0")
    assert (mismatch["net"], mismatch["line"]) == ("ISENSE", 5)
    (finding,) = await _findings(db)
    fa = finding.attrs
    assert (fa["rule_id"], fa["severity"], fa["status"]) == (
        "board.firmware_mismatch",
        "warning",
        "open",
    )
    assert fa["evidence"]["code"] == "PB1" and fa["evidence"]["schematic"] == "PB0"
    assert fa["evidence"]["line"] == 5 and fa["evidence"]["net"] == "ISENSE"
    assert set(fa["subjects"]) == {str(seeded.mcu), str(seeded.ids["net:ISENSE"])}
    assert len(await _parts(db)) == 6  # the check parked no card and wrote no part
    await db.refresh(board_part)
    assert len(board_part.attrs["firmware_check"]["mismatches"]) == 1

    # 4b. the user fixes the firmware copy (PB1 -> PB0); a later clean check resolves it
    folder.fix()
    again = await _read(sol, CHECK_FIRMWARE, args)
    assert again["mismatches"] == [] and again["checked"]
    (finding,) = await _findings(db)
    assert finding.attrs["status"] == "resolved"
    await db.refresh(board_part)
    stored = board_part.attrs["firmware_check"]
    assert stored["mismatches"] == [] and stored["checked"] >= 1
    checks = await _events(db, "hardware.firmware_checked")
    assert [n for n, _ in checks] == ["hardware.firmware_checked"] * 2
    assert runner.port_opens == []
    await _model_calls_are_zero(db, model_trap)


async def test_the_finding_evidence_names_the_firmware_file(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
    folder: _Folder,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    sol = _sol(engine, team, _NoPorts(), folder)
    await _read(sol, CHECK_FIRMWARE, {"component_id": str(seeded.mcu), "source_ref": REF})
    (finding,) = await _findings(db)
    # the base name only: a local path never reaches the graph
    assert finding.attrs["evidence"]["file"] == "motor_driver.ino"


async def test_step_5_a_plugged_in_stm32_offers_card_13_and_approval_binds_it(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
    model_trap: list[str],
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    await _consent(db)
    runner = _NoPorts()
    runner.stlink(SERIAL_A)
    sol = _sol(engine, team, runner)

    seen = await _read(sol, INSPECT_DEVICE, {"device_ref": SERIAL_A})

    assert seen["headline"] == FAMILY and "U1" not in seen["headline"]
    assert seen["board_match"] == {
        "component_id": str(seeded.mcu),
        "part_id": None,
        "family": "an STM32",
    }
    args = {"component_id": str(seeded.mcu), "inspection_id": seen["inspection_id"]}
    parked = await _add(engine, sol, team, args)
    assert _offer(parked)["title"] == "This is your motor_driver board"
    assert any(row["label"] == "Device" for row in parked.preview)
    assert await _parts(db) == []  # parked: nothing written

    value = _ran(await _approve(engine, sol, parked, team.project_id, team.alice_id))

    assert value["bound"] is True and value["device_ref"] == SERIAL_A
    (board,) = [p for p in await _parts(db) if "design" in p.attrs]
    _, config = await read_entity_config(db, team.project_id, board.id)
    assert config is not None and [b.device_ref for b in config.identity] == [SERIAL_A]
    assert config.provenance_of("identity.0.binding").by == "detected"
    got = await _events(db, "hardware.board_added", "hardware.board_matched")
    assert [n for n, _ in got] == [
        "hardware.board_matched",  # the inspection's
        "hardware.board_added",
        "hardware.board_matched",  # the approval's
    ]
    assert got[1][1] == {"expected_count": 5, "limit_count": 3, "bound": True}
    assert got[2][1] == {"candidate_count": 1, "matched": True}
    assert runner.port_opens == []
    await _model_calls_are_zero(db, model_trap)


async def test_step_6_two_identical_devices_and_two_boards_match_none_and_unplug_names_one(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
    model_trap: list[str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await seed_board(db, team)
    await seed_board(db, team)
    await _consent(db)
    runner = _NoPorts()
    runner.stlink(SERIAL_A)
    runner.stlink(SERIAL_B)
    sol = _sol(engine, team, runner)

    seen = await _read(sol, INSPECT_DEVICE, {"device_ref": SERIAL_A})
    other = await _read(sol, INSPECT_DEVICE, {"device_ref": SERIAL_B})

    for answer in (seen, other):
        assert answer["board_match"] is None and answer["board_candidates"] == 2
        assert answer["headline"] == "an STM32"  # family only, never a chip
    refused = await _add(
        engine,
        sol,
        team,
        {"component_id": str(uuid.uuid4()), "inspection_id": seen["inspection_id"]},
    )
    assert refused.confirmation_id is None and await _parts(db) == []
    events = await _events(db, "hardware.board_matched")
    assert [p for _, p in events] == [{"candidate_count": 2, "matched": False}] * 2

    # the unplug fallback: the watcher's diff names the device the person pulled
    hub = LiveHub()
    queue = hub.subscribe(team.project_id)
    watcher = DeviceWatcher(hub, runner)
    await watcher._tick()
    runner.devices = [d for d in runner.devices if d["device_ref"] != SERIAL_A]
    await watcher._tick()
    frames = [json.loads(queue.get_nowait()) for _ in range(queue.qsize())]
    before, after = ({d["device_ref"] for d in f["devices"]} for f in frames)
    assert before - after == {SERIAL_A} and after == {SERIAL_B}
    assert runner.port_opens == []
    await _model_calls_are_zero(db, model_trap)


async def test_step_7_the_route_answers_null_sections_for_a_board_with_no_data(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    seeded = await seed_board(db, team)
    part = await add_board_part(db, seeded)

    response = await client.get(team.url("hardware", "boards", str(part.id)), headers=alice_headers)

    data = response.json()["data"]
    assert response.status_code == 200
    assert data["firmware_check"] is None and data["hardware"] == {"state": "not_seen"}
    assert data["pins"] and data["board"]["name"] == "motor_driver"

    chip = await db.get(GraphEntity, seeded.mcu)
    assert chip is not None
    await db.delete(chip)  # the schematic is gone: the design sections have no data either
    await db.commit()
    bare = (
        await client.get(team.url("hardware", "boards", str(part.id)), headers=alice_headers)
    ).json()["data"]
    assert [bare[k] for k in ("why", "pins", "expected", "limits", "firmware_check")] == [None] * 5
    assert bare["hardware"] == {"state": "not_seen"}


async def test_step_7_after_a_clean_check_the_route_says_checked_with_no_mismatch(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
    folder: _Folder,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    sol = _sol(engine, team, _NoPorts(), folder)
    parked = await _add(engine, sol, team, {"component_id": str(seeded.mcu)})
    value = _ran(await _approve(engine, sol, parked, team.project_id, team.alice_id))
    folder.fix()
    await _read(sol, CHECK_FIRMWARE, {"component_id": str(seeded.mcu), "source_ref": REF})

    response = await client.get(
        team.url("hardware", "boards", value["part_id"]), headers=alice_headers
    )

    data = response.json()["data"]
    assert data["firmware_check"]["mismatches"] == [] and data["firmware_check"]["checked"] >= 1
    assert data["hardware"] == {"state": "not_seen"} and len(data["pins"]) == 7


async def test_the_board_matched_event_has_one_payload_shape(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
) -> None:
    team, _ = await seeded_team(client, alice_headers, bob_headers, db)
    await _consent(db)
    runner = _NoPorts()
    runner.stlink(SERIAL_A)
    await _read(_sol(engine, team, runner), INSPECT_DEVICE, {"device_ref": SERIAL_A})

    [(_, payload)] = await _events(db, "hardware.board_matched")

    assert set(payload) == {"candidate_count", "matched"}
