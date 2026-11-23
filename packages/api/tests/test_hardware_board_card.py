"""SOLUSDEV-326 P9-T5 — `hardware.add_board`: the card that adds a KiCad-designed chip as a board.

Parking writes nothing; approval runs the stored call as the member through `board_writes`; a
re-synced source makes the card stale; a teammate's or another team's design is `No such
component.`; Guide mode refuses it and it is on no auto-run list. No device is ever opened.
"""

from __future__ import annotations

import dataclasses
import json
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from solus_api.agent.command_auto import AUTO_TOOLS
from solus_api.agent.command_gate import COMMAND_TOOLS
from solus_api.agent.execution_policy import _BRIDGE_SCHEMAS, _ONSHAPE, BuildExecutionPolicy
from solus_api.agent.modes import DIRECT_WRITE_TOOLS, ActionMode, build_mode_dispatch
from solus_api.agent.tools.hardware_board_card import ADD_BOARD, AddBoard
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode, ToolResult
from solus_api.agent.tools.tool import ToolException
from solus_api.graph import kinds
from solus_api.graph.live import LiveHub
from solus_api.hardware.detect import ProposalOut
from solus_api.hardware.inspections import INSPECTIONS, Inspection
from solus_api.models import GraphEntity, Source
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_hardware_board_writes import ROLES, seeded_team
from test_hardware_cards import (
    _approve,
    _bob,
    _consent,
    _events,
    _factory,
    _offer,
    _park,
    _pure,
    _ran,
    _Runner,
)
from test_hardware_detect import DEVICE_REF, _wire_proposal


class _Hub(LiveHub):
    def __init__(self) -> None:
        super().__init__()
        self.frames: list[Any] = []

    async def publish(self, project_id: uuid.UUID, frame: Any) -> None:
        self.frames.append(frame)


@dataclasses.dataclass(frozen=True)
class _Matched(Inspection):
    """An inspection as P9-T6 will keep it: with the board it matched."""

    board_match: dict[str, Any] | None = None


def _tools(
    engine: AsyncEngine, project: uuid.UUID, user: uuid.UUID, runner: _Runner, hub: LiveHub
) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(AddBoard(_factory(engine), project, user, runner, hub))
    return registry


def _matched(team: Any, component: uuid.UUID | None) -> str:
    plain = INSPECTIONS.put(
        team.project_id, team.alice_id, ProposalOut.model_validate(_wire_proposal())
    )
    match = None if component is None else {"component_id": str(component)}
    INSPECTIONS._entries[plain.id] = _Matched(
        **dataclasses.asdict(plain) | {"board_match": match, "board_candidates": 1}
    )
    return plain.id


async def _count(db: AsyncSession) -> int:
    rows = await db.scalar(
        select(func.count()).select_from(GraphEntity).where(GraphEntity.kind == kinds.PART)
    )
    return int(rows or 0)


async def test_parking_writes_nothing_and_approval_writes_the_board_with_its_planned_parts(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    await _consent(db)
    runner, hub = _Runner(), _Hub()
    alice = _tools(engine, team.project_id, team.alice_id, runner, hub)

    parked = await _park(
        engine,
        alice,
        team.team,
        team.project_id,
        team.alice_id,
        ADD_BOARD,
        {"component_id": str(seeded.mcu)},
    )

    card = _offer(parked)
    assert card["title"] == "Add motor_driver as a board" and card["primary"] == "Add"
    assert "programmable chip" in card["body"]
    rows = {row["label"]: row["after"] for row in parked.preview}
    assert rows["Board"] == "motor_driver" and rows["Chip"].startswith("U1 ")
    assert rows["Expected parts"].startswith("5:") and "current_a 60 A" in rows["Limits"]
    assert "Device" not in rows
    assert await _count(db) == 0 and hub.frames == []
    await _pure(alice, parked, runner)

    value = _ran(await _approve(engine, alice, parked, team.project_id, team.alice_id))

    assert value["board"] == "motor_driver" and value["bound"] is False
    assert {p["role"] for p in value["planned"]} == ROLES
    assert await _count(db) == 6
    [(_, payload)] = await _events(db, "hardware.board_added")
    assert payload == {"expected_count": 5, "limit_count": 3, "bound": False}
    assert len(hub.frames) == 1
    assert runner.calls == []  # nothing listened to a device


async def test_a_resynced_source_makes_the_card_stale_and_writes_nothing(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    alice = _tools(engine, team.project_id, team.alice_id, _Runner(), _Hub())
    parked = await _park(
        engine,
        alice,
        team.team,
        team.project_id,
        team.alice_id,
        ADD_BOARD,
        {"component_id": str(seeded.mcu)},
    )
    source = await db.get(Source, seeded.source.id)
    assert source is not None
    from datetime import UTC, datetime

    source.last_synced_at = datetime.now(UTC)
    await db.commit()

    result = await _approve(engine, alice, parked, team.project_id, team.alice_id)

    assert not result.ok
    assert await _count(db) == 0


async def test_an_edited_field_or_an_extra_argument_never_reaches_the_stored_call(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    alice = _tools(engine, team.project_id, team.alice_id, _Runner(), _Hub())
    args = {"component_id": str(seeded.mcu)}

    parked = await _park(engine, alice, team.team, team.project_id, team.alice_id, ADD_BOARD, args)
    bad = await _park(
        engine,
        alice,
        team.team,
        team.project_id,
        team.alice_id,
        ADD_BOARD,
        {**args, "name": "Evil"},
    )

    assert parked.card is not None and parked.card.get("field") is None
    assert set(parked.args) == {"component_id", "shown"}
    assert bad.confirmation_id is None and bad.result.error is not None
    assert bad.result.error.code is ToolErrorCode.INVALID_ARGS
    value = _ran(await _approve(engine, alice, parked, team.project_id, team.alice_id))
    assert value["board"] == "motor_driver"


async def test_the_inspection_variant_binds_the_device_and_not_now_dismisses_it(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    await _consent(db)
    alice = _tools(engine, team.project_id, team.alice_id, _Runner(), _Hub())
    args = {"component_id": str(seeded.mcu), "inspection_id": _matched(team, seeded.mcu)}

    parked = await _park(engine, alice, team.team, team.project_id, team.alice_id, ADD_BOARD, args)

    assert _offer(parked)["title"] == "This is your motor_driver board"
    assert any(row["label"] == "Device" for row in parked.preview)
    assert parked.args["board_match"]["candidates"] == 1  # the inspection's own count
    assert AddBoard.declined_device(AddBoard.__new__(AddBoard), parked.args) == DEVICE_REF
    value = _ran(await _approve(engine, alice, parked, team.project_id, team.alice_id))
    assert value["bound"] is True and value["device_ref"] == DEVICE_REF
    names = [
        name for name, _ in await _events(db, "hardware.board_added", "hardware.board_matched")
    ]
    assert names == ["hardware.board_added", "hardware.board_matched"]


async def test_the_plain_card_dismisses_no_device(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    assert AddBoard.declined_device(AddBoard.__new__(AddBoard), {"component_id": "x"}) is None


async def test_a_device_that_does_not_match_this_chip_is_refused_before_a_card(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    alice = _tools(engine, team.project_id, team.alice_id, _Runner(), _Hub())
    inspected = _matched(team, None)

    parked = await _park(
        engine,
        alice,
        team.team,
        team.project_id,
        team.alice_id,
        ADD_BOARD,
        {"component_id": str(seeded.mcu), "inspection_id": inspected},
    )

    assert parked.confirmation_id is None and parked.result.error is not None
    assert parked.result.error.message.startswith("That device does not match motor_driver's chip.")
    assert await _count(db) == 0


async def test_a_second_card_for_a_board_already_added_is_refused_in_the_routes_words(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    alice = _tools(engine, team.project_id, team.alice_id, _Runner(), _Hub())
    args = {"component_id": str(seeded.mcu)}
    first = await _park(engine, alice, team.team, team.project_id, team.alice_id, ADD_BOARD, args)
    _ran(await _approve(engine, alice, first, team.project_id, team.alice_id))

    again = await _park(engine, alice, team.team, team.project_id, team.alice_id, ADD_BOARD, args)

    assert again.confirmation_id is None and again.result.error is not None
    assert again.result.error.message == "motor_driver is already a board in this workspace."
    assert await _count(db) == 6


async def test_a_non_chip_is_refused_and_a_teammate_or_other_team_sees_no_such_component(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db, hidden=True)
    other, _ = await seeded_team(client, alice_headers, bob_headers, db)
    runner, hub = _Runner(), _Hub()
    alice = _tools(engine, team.project_id, team.alice_id, runner, hub)
    bob = _tools(engine, team.project_id, _bob(team), runner, hub)
    foreign = _tools(engine, other.project_id, other.alice_id, runner, hub)

    async def park(tools: ToolRegistry, who: Any, project: Any, component: uuid.UUID) -> Any:
        return await _park(
            engine,
            tools,
            who.team,
            project,
            who.alice_id if who is not team else _bob(team),
            ADD_BOARD,
            {"component_id": str(component)},
        )

    not_chip = await park(alice, team, team.project_id, seeded.ids["U2"])
    hidden = await park(bob, team, team.project_id, seeded.mcu)
    elsewhere = await park(foreign, other, other.project_id, seeded.mcu)

    assert not_chip.result.error is not None
    assert not_chip.result.error.message == (
        "U2 is not a programmable chip, so it cannot be a board's brain."
    )
    for refused in (hidden, elsewhere):
        assert refused.confirmation_id is None and refused.result.error is not None
        assert refused.result.error.code is ToolErrorCode.NOT_FOUND
        assert refused.result.error.message == "No such component."
        assert "motor_driver" not in json.dumps(refused.result.error.message)
    assert await _count(db) == 0


async def test_guide_mode_refuses_the_card_and_it_can_never_auto_run(
    engine: AsyncEngine,
) -> None:
    project, user = uuid.uuid4(), uuid.uuid4()
    registry = _tools(engine, project, user, _Runner(), _Hub())
    tool = AddBoard(_factory(engine), project, user, _Runner(), _Hub())
    ran: list[str] = []

    async def inner(call: ToolCall) -> ToolResult:
        ran.append(call.tool)
        return ToolResult.success(call.call_id, {})

    guide = build_mode_dispatch(ActionMode.GUIDE, registry.list(), inner, registry=registry)
    refused = await guide(ToolCall(tool=ADD_BOARD, args={}, call_id="g"))

    assert not refused.ok and ran == []
    lists = (AUTO_TOOLS, _ONSHAPE, set(_BRIDGE_SCHEMAS), DIRECT_WRITE_TOOLS, COMMAND_TOOLS)
    assert not any(ADD_BOARD in names for names in lists)
    assert tool.descriptor.requires_confirmation is True and tool.requires_complete_preview
    assert getattr(tool, "_build_authority", None) is None
    assert (
        await BuildExecutionPolicy(registry, ActionMode.DO).prepare(
            ToolCall(tool=ADD_BOARD, args={})
        )
        is False
    )
    with pytest.raises(ToolException):  # no `shown`: only an approved card's stored call runs
        await tool.invoke({"component_id": str(uuid.uuid4())})
