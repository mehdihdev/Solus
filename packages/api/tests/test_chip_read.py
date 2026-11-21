"""SOLUSDEV-326 P5-T12: the Solus-owned `code.arduino_read_chip` (agent/tools/board_flash.py).

An approved chip read pauses the port, observes the plan again, reads and resumes, and no call of
it ever carries an ownership token. The fakes are test_board_flash's: no bridge, no device, no
port is ever opened.
"""
# mypy: disable-error-code="no-untyped-def,no-untyped-call,method-assign"

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import AsyncClient
from solus_api.agent.cards import authored_card, working_line
from solus_api.agent.command_output import output_store
from solus_api.agent.confirmations import decide_confirmation, request_confirmation
from solus_api.agent.tools.board_flash import CHIP_RAW_BOUND_S, BoardFlashTool, ChipReadTool
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.contracts.action_gate import Card
from solus_api.livebench.sessions import DeviceBusyError
from solus_api.models import ToolConfirmation
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_board_flash import ARGS, CHIP, PORT_REF, STAMPS, _Bench, _Local, _Raw
from test_hardware_detect import DEVICE_REF
from test_in_graph import _team

CHIP_ARGS = {key: ARGS[key] for key in ("sketch", "fqbn", "device_ref")}
CHIP_STORED = {**CHIP_ARGS, "part_entity_id": None, "brain_id": None}
READ = {
    "ok": True,
    "dry_run": False,
    "device_state": "unchanged",
    "signature": "1e950f",
    "answered_fqbn": "arduino:avr:nano:cpu=atmega328old",
    "readback_id": "7b1f6f0e-51a4-4a55-8f0e-0d7d8a3b9c11",
    "match": None,
    "compared": [{"label": "HEAD a1b2c3d4e5f6", "commit": "a1b2c3d4e5f6", "build_id": "b1"}],
    "not_compared": [],
}
PAUSED = f"pause:chip_read:{PORT_REF}"


class _ChipBench(_Bench):
    def __init__(self, sessions: Any = None, user_id: uuid.UUID | None = None) -> None:
        super().__init__(sessions, user_id, ChipReadTool)
        self.raw.result = dict(READ)

    async def carded(self, args: dict[str, Any] = CHIP_ARGS) -> dict[str, Any]:
        return await super().carded(args)


def _token_calls(bench: _Bench) -> list[dict[str, Any]]:
    return [call for call in bench.raw.calls if "ownership_token" in call]


async def test_the_chip_read_takes_a_sketch_a_profile_and_a_device_and_nothing_else() -> None:
    bench = _ChipBench()
    descriptor = bench.tool.descriptor
    assert descriptor.name == CHIP and descriptor.requires_confirmation is True
    assert descriptor.files_errors is True and descriptor.timeout_seconds == 360
    assert descriptor.consent_summary == (
        "Restart the board and read its chip signature and flash; nothing is written to it."
    )
    assert bench.tool.requires_complete_preview is True and bench.tool.card_resumes is True
    assert set(descriptor.params["properties"]) == set(CHIP_ARGS)
    registry = ToolRegistry()
    registry.register(bench.tool)
    extras: list[dict[str, Any]] = [
        {"ownership_token": "0" * 32},
        {"dry_run": True},
        {"dry_run": False},
        {"build_id": ARGS["build_id"]},
        *({key: None} for key in STAMPS),
        {"fqbn": "arduino:avr:mega"},
        {"device_ref": "/dev/ttyUSB0"},
        {"device_ref": "usb:../ttyUSB0"},
        {"sketch": ""},
    ]
    for extra in extras:
        result = await registry.invoke(ToolCall(tool=CHIP, args={**CHIP_ARGS, **extra}))
        assert result.error is not None, extra
        assert result.error.code is ToolErrorCode.INVALID_ARGS, extra
    assert bench.raw.calls == [] and bench.log == []
    # The model's own valid call, reaching the tool with no card: refused, nothing sent.
    result = await registry.invoke(ToolCall(tool=CHIP, args=CHIP_ARGS))
    assert result.ok is False and bench.raw.calls == [] and bench.log == []
    # A parked call holds the model's arguments and the two links, nothing else.
    assert await bench.tool.stored_args(dict(CHIP_ARGS)) == CHIP_STORED
    assert bench.raw.calls == [{**CHIP_ARGS, "dry_run": True}]
    for extra in ({"ownership_token": "0" * 32}, {"dry_run": False}, {"plan": None}):
        stored = await registry.invoke_stored(ToolCall(tool=CHIP, args={**CHIP_STORED, **extra}))
        assert stored.error is not None and stored.error.code is ToolErrorCode.INVALID_ARGS


async def test_an_approved_chip_read_pauses_reobserves_reads_and_resumes_with_no_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    bench = _ChipBench()
    part = str(uuid.uuid4())
    bench.tool._links = AsyncMock(return_value={"part_entity_id": part})
    stored = await bench.tool.stored_args(dict(CHIP_ARGS))
    rows = await bench.tool.preview(stored)
    assert rows == [*bench.raw.rows(), {"label": "Part", "before": None, "after": part}]
    bench.log.clear()
    result = await bench.tool.invoke(stored)
    assert bench.log == [PAUSED, "dry_run", "execute", "resume"]
    # Three dry runs of the model's arguments, then the read: no stamp and never a token.
    assert bench.raw.calls == [*[{**CHIP_ARGS, "dry_run": True}] * 3, CHIP_ARGS]
    assert result == {**READ, "resumed": True}
    assert bench.timers == [] and _token_calls(bench) == []
    card = authored_card(bench.tool, stored, guide=True)
    assert "ownership_token" not in json.dumps([bench.raw.calls, card, result]) + caplog.text
    with pytest.raises(ToolException):  # the ticket is spent
        await bench.tool.invoke(stored)
    assert len(bench.raw.executed()) == 1


async def test_a_chip_read_without_its_own_fresh_ticket_pauses_and_sends_nothing() -> None:
    bench = _ChipBench()
    stored = await bench.tool.stored_args(dict(CHIP_ARGS))
    bench.log.clear()
    with pytest.raises(ToolException, match="fresh complete chip read preview"):
        await bench.tool.invoke(stored)
    await bench.tool.preview(stored)
    with pytest.raises(ToolException):  # other arguments; the ticket is spent by the attempt
        await bench.tool.invoke({**stored, "sketch": "firmware/other"})
    with pytest.raises(ToolException):
        await bench.tool.invoke(stored)
    assert bench.raw.executed() == [] and bench.log == ["dry_run"] and bench.timers == []


@pytest.mark.parametrize("answer", [{"ok": False}, {"fingerprint": "abc"}, ["ok"], "masked"])
async def test_a_chip_read_preview_that_is_not_whole_parks_and_reads_nothing(answer: Any) -> None:
    bench = _ChipBench()
    if answer == "masked":
        masked = [{**bench.raw.rows()[0], "after": "/home/[REDACTED]/work"}]
        bench.raw.rows = lambda: masked
    else:
        bench.raw.dry = answer
    refusal = "sensitive-data" if answer == "masked" else "fresh complete chip read preview"
    with pytest.raises(ToolException, match=refusal):
        await bench.tool.stored_args(dict(CHIP_ARGS))
    with pytest.raises(ToolException, match=refusal):
        await bench.tool.preview(dict(CHIP_STORED))
    with pytest.raises(ToolException):  # the refused preview left no ticket
        await bench.tool.invoke(dict(CHIP_STORED))
    assert bench.raw.executed() == [] and bench.log == ["dry_run"] * 2 and bench.timers == []


async def test_a_chip_read_plan_that_changed_after_its_card_reads_nothing_and_resumes() -> None:
    bench = _ChipBench()
    stored = await bench.carded()
    bench.raw.commit = "ffffffffffff (clean)"  # another candidate set: other rows
    with pytest.raises(ToolException, match="changed since its card"):
        await bench.tool.invoke(stored)
    assert bench.log == [PAUSED, "dry_run"] and bench.raw.executed() == []
    [(delay, resume)] = bench.timers
    assert delay == 0 and _token_calls(bench) == []
    resume()
    assert bench.log[-1] == "resume"


async def test_a_busy_port_refuses_the_chip_read_naming_busy_with_the_bridge_untouched() -> None:
    bench = _ChipBench()
    stored = await bench.carded()
    sent = len(bench.raw.calls)
    bench.local.busy = DeviceBusyError(PORT_REF, None)
    with pytest.raises(ToolException) as refused:
        await bench.tool.invoke(stored)
    assert refused.value.message == (
        f"{PORT_REF} is busy: something else has it open. Nothing was sent to the board; "
        "try again once it is free."
    )
    assert refused.value.retryable is True and refused.value.code is ToolErrorCode.UNAVAILABLE
    assert len(bench.raw.calls) == sent and bench.log == [] and bench.timers == []


@pytest.mark.parametrize(
    "lost", [ToolException("device_busy"), RuntimeError("no answer"), ["read"], "cancel"]
)
async def test_a_chip_read_sent_with_no_result_keeps_the_port_paused_for_its_own_bound(
    lost: Any,
) -> None:
    """Only an answer proves avrdude ended: the port stays paused for the 330 s bridge bound."""
    bench = _ChipBench()
    stored = await bench.carded()
    if lost == "cancel":
        bench.raw.hang = True
        read = asyncio.create_task(bench.tool.invoke(stored))
        while "execute" not in bench.log:
            await asyncio.sleep(0)
        read.cancel()
        with pytest.raises(asyncio.CancelledError):
            await read
    else:
        if isinstance(lost, Exception):
            bench.raw.error = lost
        else:
            bench.raw.result = lost
        with pytest.raises(ToolException) as refused:
            await bench.tool.invoke(stored)
        if not isinstance(lost, ToolException):
            assert "Nothing was written" in refused.value.message
            assert "no answer" not in refused.value.message
    [(delay, resume)] = bench.timers
    assert CHIP_RAW_BOUND_S - 1 < delay <= CHIP_RAW_BOUND_S == 330
    assert "resume" not in bench.log and _token_calls(bench) == []
    resume()
    assert bench.log == [PAUSED, "dry_run", "execute", "resume"]


def test_the_chip_read_card_says_the_board_restarts_and_nothing_is_written() -> None:
    tool = _ChipBench().tool
    card = tool.card(dict(CHIP_STORED))
    assert card.kind == "approval"
    assert card.title == "Approve: check which firmware the board runs"
    assert card.body == (
        "This restarts the board at USB port position `5-1.2.3` (it has no serial number). It "
        "reads the chip signature and flash contents. Nothing is written. Then it compares "
        "them with `nano_sensors` at HEAD and its recent commits. A Live Bench stream of it "
        "pauses meanwhile."
    )
    assert (card.primary, card.secondary) == ("Approve", "Skip")
    assert card.receipt == "Read the chip of the board at USB port position `5-1.2.3`"
    assert card.more and "bootloader" in card.more
    serial = tool.card({**CHIP_STORED, "device_ref": DEVICE_REF})
    assert serial.body.startswith("This restarts the board with serial `5B42134331`. It reads")
    assert tool.working(dict(CHIP_ARGS)) == (
        "Reading the chip of the board at USB port position `5-1.2.3`"
    )
    registry = ToolRegistry()
    registry.register(tool)
    assert working_line(registry, ToolCall(tool=CHIP, args={"sketch": "x"})) is None


@pytest.mark.parametrize("guide", [True, False])
def test_the_chip_read_card_is_whole_at_the_longest_ref_and_sketch(guide: bool) -> None:
    longest = {
        **CHIP_STORED,
        "sketch": "/".join(["d" * 63] * 8),
        "device_ref": "usb:" + "S`" * 68,
    }
    shown = authored_card(_ChipBench().tool, longest, guide=guide)
    assert shown is not None
    card = Card.model_validate(shown)
    assert card.resumes is True and (card.more is not None) is guide
    assert card.body.endswith("pauses meanwhile.")  # nothing was cut
    assert card.body.count("`") % 2 == 0 and card.receipt.count("`") % 2 == 0


def test_each_wrapper_refuses_the_other_raw_tool_at_construction() -> None:
    with pytest.raises(ValueError, match=r"code\.arduino_read_chip"):
        ChipReadTool(_Raw([]), _Local([]), MagicMock(), uuid.uuid4(), uuid.uuid4())
    with pytest.raises(ValueError, match=r"code\.arduino_upload"):
        BoardFlashTool(_Raw([], CHIP), _Local([]), MagicMock(), uuid.uuid4(), uuid.uuid4())


async def test_the_gate_parks_the_chip_read_card_and_only_its_approval_reads(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    bench = _ChipBench(sessions, team.alice_id)
    bench.tool._project_id = team.project_id
    registry = ToolRegistry()
    registry.register(bench.tool)
    scope: Any = {"project_id": team.project_id, "user_id": team.alice_id}
    async with sessions() as session:
        parked = await request_confirmation(
            session,
            registry,
            ToolCall(tool=CHIP, args=CHIP_ARGS),
            team_id=uuid.UUID(team.team),
            **scope,
        )
        await session.commit()
    assert parked is not None and parked.confirmation_id is not None, parked
    row = await db.get(ToolConfirmation, parked.confirmation_id)
    assert row is not None and row.args == CHIP_STORED and row.preview == bench.raw.rows()
    assert row.card is not None and row.card["resumes"] is True
    assert row.card["title"] == "Approve: check which firmware the board runs"
    assert bench.log == ["dry_run"] * 2 and bench.raw.executed() == []
    bench.log.clear()
    async with sessions() as session:
        result = await decide_confirmation(
            session, registry, parked.confirmation_id, approve=True, **scope
        )
        await session.commit()
    assert result.value == {**READ, "resumed": True}
    assert bench.log == ["dry_run", PAUSED, "dry_run", "execute", "resume"]
    assert _token_calls(bench) == []
    # Its output streamed to the pressed card; the read is one history row, and it is the saved
    # firmware that a flash card of the same board names.
    output = output_store.read((team.project_id, team.alice_id, parked.confirmation_id), 0)
    assert output["complete"] and output["chunks"][0]["text"] == "working\n"
    flash = _Bench(sessions, team.alice_id)
    flash.tool._project_id = team.project_id
    saved = (await flash.tool.stored_args(dict(ARGS)))["saved_firmware"]
    assert saved is not None and saved["readback_id"] == READ["readback_id"]


@pytest.mark.parametrize("local", [True, False])
def test_no_raw_board_tool_reaches_the_registry_beside_its_wrapper(local: bool) -> None:
    """P5-C1: with a local runner SOL is offered the wrappers alone; without one, no board
    tool at all. The raw bridge tools are never registered and never handed on."""
    from solus_api.agent.runtime import _register_board_tools
    from solus_api.agent.tools.board_flash import BOARD_WRAPPERS

    other = _Raw([], "code.read_file")
    registry = ToolRegistry()
    rest = _register_board_tools(
        registry,
        [_Raw([]), _Raw([], CHIP), other],
        _Local([]) if local else None,
        MagicMock(),
        uuid.uuid4(),
        uuid.uuid4(),
    )
    assert rest == [other]
    registered = {tool.descriptor.name: type(tool) for tool in registry.tools()}
    assert registered == (dict(BOARD_WRAPPERS) if local else {})
    assert registered.get(CHIP, ChipReadTool) is ChipReadTool
    assert all(
        getattr(tool, "requires_complete_preview", None) is True for tool in registry.tools()
    )
