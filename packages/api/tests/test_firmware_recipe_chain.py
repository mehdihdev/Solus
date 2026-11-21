"""SOLUSDEV-326 P5-T14: editing, compiling and flashing are always separate cards.

`code.arduino_compile` gets a Solus-owned card wrapper (`board_flash.SketchCompileCardTool`), and
the firmware chain — `firmware_recipe`, then `machine.write_file`, then the compile, then the
flash — parks one call per step, each with its own card, so each reaches the Hardware slot and SOL
continues after it. The bridge tools, the local runner and the model are fakes: no bridge, no
device and no provider is reached.
"""
# mypy: disable-error-code="no-untyped-def,no-untyped-call"

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fixtures.fake_arm import CODE_PATH
from solus_api.agent.cards import authored_card, working_line
from solus_api.agent.confirmations import decide_confirmation, request_confirmation
from solus_api.agent.execution_policy import BuildExecutionPolicy, register_owned_routine
from solus_api.agent.modes import ActionMode
from solus_api.agent.tools.board_flash import SKETCH_COMPILE, BoardFlashTool, SketchCompileCardTool
from solus_api.agent.tools.machine_writes import build_machine_write_tool
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolDescriptor
from solus_api.agent.tools.tool import ToolException
from solus_api.agent.turn_context import PerceptionTurn, bind_perception, bind_turn_id
from solus_api.contracts.action_gate import Card
from solus_api.models import ToolConfirmation
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_board_flash import ARGS, _flash_registry, _Local, _Raw
from test_firmware_recipe import PROPOSED, _arm, _budget, _recipe, _replying
from test_machine_writes import Telling

COMPILE = {"sketch": "firmware/nano_sensors", "fqbn": "arduino:avr:nano:cpu=atmega328old"}
ROWS = [{"label": "Sketch", "before": None, "after": COMPILE["sketch"]}]


class _RawCompile:
    """The raw bridge compile: its own complete preview, and the build it answers."""

    requires_complete_preview = True

    def __init__(self, *, previews: bool = True) -> None:
        self.descriptor = ToolDescriptor(
            name=SKETCH_COMPILE,
            description="raw compile",
            params={"type": "object"},
            returns={"type": "object"},
            requires_confirmation=True,
            consent_summary="compile",
        )
        self.calls: list[dict[str, Any]] = []
        if previews:
            self.preview = self._rows

    async def _rows(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        self.calls.append({**args, "dry_run": True})
        return [dict(row) for row in ROWS]

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(dict(args))
        return {"ok": True, "build_id": ARGS["build_id"]}


def test_the_compile_card_is_an_offer_that_says_nothing_on_the_board_changes() -> None:
    tool = SketchCompileCardTool(_RawCompile())

    card = tool.card(dict(COMPILE))

    assert (card.kind, card.primary, card.secondary) == ("offer", "Compile", "Not now")
    assert card.title == "Compile `nano_sensors` for the Nano"
    assert card.body == (
        "Builds `nano_sensors` from the working copy for `arduino:avr:nano:cpu=atmega328old` "
        "offline in a sandbox. Nothing on the board changes."
    )
    assert card.receipt == "`nano_sensors` compiled"
    assert tool.card_resumes is True and tool.working(dict(COMPILE)) == "Compiling `nano_sensors`"
    assert tool.card({**COMPILE, "fqbn": "arduino:avr:uno"}).title.endswith("for the Uno")
    # A profile Solus does not know is named on the body alone, as the chip it was sent as.
    other = tool.card({**COMPILE, "fqbn": "x`y for the Nano"})
    assert (
        other.title == "Compile `nano_sensors` for its board" and "`xy for the Nano`" in other.body
    )


@pytest.mark.parametrize("guide", [False, True])
def test_the_compile_card_holds_its_bounds_at_the_longest_sketch_and_profile(guide: bool) -> None:
    tool = SketchCompileCardTool(_RawCompile())
    shown = authored_card(tool, {"sketch": "s/" + "n" * 510, "fqbn": "f" * 4000}, guide=guide)
    assert shown is not None and shown["resumes"] is True
    card = Card.model_validate(shown)
    assert card.body.endswith("Nothing on the board changes.") and card.body.count("`") == 4


async def test_the_compile_wrapper_delegates_and_keeps_the_complete_preview() -> None:
    raw = _RawCompile()
    tool = SketchCompileCardTool(raw)

    assert tool.descriptor is raw.descriptor and tool.requires_complete_preview is True
    assert await tool.preview(dict(COMPILE)) == ROWS
    assert await tool.invoke(dict(COMPILE)) == {"ok": True, "build_id": ARGS["build_id"]}
    assert raw.calls == [{**COMPILE, "dry_run": True}, COMPILE]
    # Never an owned routine, for any family: only a decision on its card compiles.
    for family in ("onshape", "machine", "command", "bridge"):
        register_owned_routine(tool, family=family)
    assert getattr(tool, "_build_authority", None) is None
    registry = ToolRegistry()
    registry.register(tool)
    call = ToolCall(tool=SKETCH_COMPILE, args=dict(COMPILE))
    assert await BuildExecutionPolicy(registry, ActionMode.DO).prepare(call) is False
    assert working_line(registry, call) == "Compiling `nano_sensors`"
    assert working_line(registry, ToolCall(tool=SKETCH_COMPILE, args={})) is None

    # A raw tool that cannot preview is refused, never carded on its arguments alone.
    with pytest.raises(ToolException):
        await SketchCompileCardTool(_RawCompile(previews=False)).preview(dict(COMPILE))
    with pytest.raises(ValueError, match="code.arduino_compile"):
        SketchCompileCardTool(_Raw([]))


async def test_the_compile_is_carded_on_a_hosted_api_and_a_local_one(engine: AsyncEngine) -> None:
    for local in (None, MagicMock()):
        registry = _flash_registry(engine, local)
        [tool] = [tool for tool in registry.tools() if tool.descriptor.name == SKETCH_COMPILE]
        assert type(tool) is SketchCompileCardTool, local
        assert getattr(tool, "_build_authority", None) is None
        assert tool.descriptor.requires_confirmation is True


async def test_the_firmware_chain_parks_the_edit_the_compile_and_the_flash_as_three_cards(
    db: AsyncSession, engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """firmware_recipe proposes; then the write, the compile and the flash each park their own
    call with their own resuming card — never one card for two steps — and each decision runs
    only its own stored call."""
    held = await _arm(db, tmp_path)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    writer = build_machine_write_tool(Telling(tmp_path))
    register_owned_routine(writer, family="machine")  # as the runtime registers it
    compiler, upload = _RawCompile(), _Raw([])
    flasher = BoardFlashTool(upload, _Local(upload.log), sessions, held.project_id, held.user_id)
    registry = ToolRegistry()
    for tool in (writer, SketchCompileCardTool(compiler), flasher):
        registry.register(tool)
    _replying(monkeypatch, f"```cpp\n{PROPOSED}```\n")
    scope: Any = {"project_id": held.project_id, "user_id": held.user_id}

    async def park(call: ToolCall) -> uuid.UUID:
        async with sessions() as session:
            parked = await request_confirmation(
                session, registry, call, team_id=held.team_id, **scope
            )
            await session.commit()
        assert parked is not None and parked.confirmation_id is not None, parked
        return parked.confirmation_id

    with bind_turn_id(uuid.uuid4()), bind_perception(PerceptionTurn(_budget())):
        answer = await _recipe(engine, held, writer).prepare(
            {"board_id": str(held.arm.brain), "path": CODE_PATH}
        )
        write = ToolCall(
            tool="machine.write_file", args={"path": answer["path"], "content": answer["content"]}
        )
        # The recipe's routing still forces the write to its card, where Build would run it.
        assert await BuildExecutionPolicy(registry, ActionMode.DO).prepare(write) is False
        ids = [
            await park(write),
            await park(ToolCall(tool=SKETCH_COMPILE, args=dict(COMPILE))),
            await park(ToolCall(tool="code.arduino_upload", args=dict(ARGS))),
        ]

    assert len(set(ids)) == 3
    rows = list(
        await db.scalars(
            select(ToolConfirmation)
            .where(ToolConfirmation.project_id == held.project_id)
            .order_by(ToolConfirmation.created_at, ToolConfirmation.id)
        )
    )
    assert [row.tool for row in rows] == [
        "machine.write_file",
        SKETCH_COMPILE,
        "code.arduino_upload",
    ]
    cards = [Card.model_validate(row.card) for row in rows]
    assert [card.kind for card in cards] == ["offer", "offer", "approval"]
    assert [card.primary for card in cards] == ["Save the edit", "Compile", "Approve"]
    assert all(card.resumes for card in cards)
    # Nothing ran while the three waited: no write, no build, no upload.
    assert (tmp_path / CODE_PATH).read_text() != PROPOSED
    assert [call for call in compiler.calls if "dry_run" not in call] == []
    assert upload.executed() == []

    # Each decision runs its own stored call and nothing else.
    for confirmation in ids[:2]:
        async with sessions() as session:
            result = await decide_confirmation(
                session, registry, confirmation, approve=True, **scope
            )
            await session.commit()
        assert result.ok, result.error
    assert (tmp_path / CODE_PATH).read_text() == PROPOSED
    assert [call for call in compiler.calls if "dry_run" not in call] == [COMPILE]
    assert upload.executed() == []
