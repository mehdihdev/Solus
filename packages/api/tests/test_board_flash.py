"""SOLUSDEV-326 P5-T10: the Solus-owned `code.arduino_upload` (agent/tools/board_flash.py).

An approved flash pauses the port, registers and spends a single-use token, flashes and resumes,
and no part of that path is open to the model. The raw bridge tool and the local runner are fakes:
no bridge, no device, no port is ever opened.
"""
# mypy: disable-error-code="no-untyped-def,no-untyped-call,method-assign"

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from conftest import create_project
from httpx import AsyncClient
from solus_api.agent.cards import authored_card, working_line
from solus_api.agent.command_output import current_output, output_store
from solus_api.agent.confirmations import decide_confirmation, request_confirmation
from solus_api.agent.runtime import build_sol_registry
from solus_api.agent.tools.board_flash import (
    RAW_BOUND_S,
    BoardFlashTool,
    ChipReadArgs,
    ChipReadTool,
    FlashArgs,
    _resume_after,
    _saved_words,
    board_flash_card,
)
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolDescriptor, ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.contracts.action_gate import Card
from solus_api.hardware.topology import endpoint_id
from solus_api.livebench.sessions import DeviceBusyError
from solus_api.models import Activity, GraphEntity, ToolConfirmation
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_hardware_detect import DEVICE_REF
from test_in_graph import _onboard, _team
from test_sol_runtime import _bridge_with, _machine_spec, _names

NAME = "code.arduino_upload"
CHIP = "code.arduino_read_chip"  # its own tests are in test_chip_read.py
PORT_REF = "usb:port-5-1.2.3"
FINGERPRINT = ":".join(["0123456789abcdef"] * 4)
ARGS = {
    "sketch": "firmware/nano_sensors",
    "fqbn": "arduino:avr:nano:cpu=atmega328old",
    "build_id": "3f0c2f0e-6c1c-4b57-9d53-0f6a7f7f0a11",
    "device_ref": PORT_REF,
}
STAMPS = ("part_entity_id", "brain_id", "plan", "saved_firmware")


class _Raw:
    """The raw bridge tool: a dry run answers the fork's rows, anything else is the upload."""

    def __init__(self, log: list[str], name: str = NAME) -> None:
        self.descriptor = ToolDescriptor(
            name=name, description="raw", params={}, returns={}, requires_confirmation=True
        )
        self.log = log
        self.calls: list[dict[str, Any]] = []
        self.commit, self.size = "a1b2c3d4e5f6 (clean)", "1924 bytes"
        self.error: Exception | None = None
        self.hang = False
        self.dry: Any = None  # a dry run's whole answer, or changes to the fork's own
        self.result: Any = {"device_state": "flashed", "ok": True, "started": True, "exit_code": 0}

    def rows(self) -> list[dict[str, Any]]:
        values = [
            ("Workspace", "/work"),
            ("Sketch", ARGS["sketch"]),
            ("Commit", self.commit),
            ("Device", PORT_REF),
            ("Application size", self.size),
            ("Plan fingerprint", FINGERPRINT),
        ]
        return [{"label": label, "before": None, "after": value} for label, value in values]

    async def invoke(self, args: dict[str, Any]) -> Any:
        self.calls.append(dict(args))
        if args.get("dry_run") is True:
            self.log.append("dry_run")
            plan = {"ok": True, "dry_run": True, "preview": self.rows(), "fingerprint": FINGERPRINT}
            return {**plan, **self.dry} if isinstance(self.dry, dict) else self.dry or plan
        self.log.append("execute")
        sink = current_output.get()
        if sink is not None:
            sink.append("stderr", "working\n")
        if self.hang:
            await asyncio.Event().wait()
        if self.error is not None:
            raise self.error
        return self.result

    def executed(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if call.get("dry_run") is not True]


class _Local:
    """The local runner's `pause_serial`: it records the pause and hands back the resume."""

    def __init__(self, log: list[str]) -> None:
        self.log = log
        self.busy: Exception | None = None
        self.gate: threading.Event | None = None

    def pause_serial(self, ref: str, project_id: Any, user_id: Any, purpose: str) -> Any:
        if self.gate is not None:
            self.gate.wait(5)
        if self.busy is not None:
            raise self.busy
        self.log.append(f"pause:{purpose}:{ref}")
        return lambda: self.log.append("resume")


class _Bench:
    def __init__(
        self,
        sessions: Any = None,
        user_id: uuid.UUID | None = None,
        wrapper: type[BoardFlashTool] | type[ChipReadTool] = BoardFlashTool,
    ) -> None:
        self.log: list[str] = []
        self.timers: list[tuple[float, Any]] = []
        self.raw, self.local = _Raw(self.log, wrapper.raw_name), _Local(self.log)
        self.project_id = uuid.uuid4()
        self.tool = wrapper(
            self.raw,
            self.local,
            sessions or MagicMock(),
            self.project_id,
            user_id or uuid.uuid4(),
            timer=lambda delay, resume: self.timers.append((delay, resume)),
        )
        if sessions is None:
            self.tool._links = AsyncMock(return_value={})  # no database in these tests
            if isinstance(self.tool, BoardFlashTool):
                self.tool._saved = AsyncMock(return_value=None)

    async def carded(self, args: dict[str, Any] = ARGS) -> dict[str, Any]:
        """The call as the gate holds it at decide time: stamped, then previewed in this task."""
        stored = await self.tool.stored_args(dict(args))
        await self.tool.preview(stored)
        self.log.clear()
        return stored


# ------------------------------------------------------------------------- the model's schema


async def test_the_model_can_send_no_token_no_dry_run_and_no_stamp() -> None:
    bench = _Bench()
    descriptor = bench.tool.descriptor
    assert descriptor.name == NAME and descriptor.requires_confirmation is True
    assert descriptor.files_errors is True and descriptor.timeout_seconds == 180
    assert descriptor.consent_summary == (
        "Replace the board's firmware with this reviewed build; verified, one attempt, "
        "never retried."
    )
    assert bench.tool.requires_complete_preview is True and bench.tool.card_resumes is True
    assert set(descriptor.params["properties"]) == set(ARGS)
    registry = ToolRegistry()
    registry.register(bench.tool)
    extras: list[dict[str, Any]] = [
        {"ownership_token": "0" * 32},
        {"dry_run": True},
        {"dry_run": False},
        *({key: None} for key in STAMPS),
        {"plan": {"commit": "a1b2c3d4e5f6 (clean)", "application_size": "1 bytes"}},
        {"fqbn": "arduino:avr:mega"},
        {"build_id": ARGS["build_id"].upper()},
        {"device_ref": "usb:../ttyUSB0"},
        {"device_ref": "/dev/ttyUSB0"},
        {"sketch": ""},
        {"sketch": "s" * 513},
    ]
    for extra in extras:
        result = await registry.invoke(ToolCall(tool=NAME, args={**ARGS, **extra}))
        assert result.error is not None, extra
        assert result.error.code is ToolErrorCode.INVALID_ARGS, extra
    assert bench.raw.calls == [] and bench.log == []
    # The model's own valid call, reaching the tool with no card: refused, nothing sent.
    result = await registry.invoke(ToolCall(tool=NAME, args=ARGS))
    assert result.ok is False and bench.raw.calls == []


async def test_stored_arguments_admit_the_stamps_and_nothing_else() -> None:
    bench = _Bench()
    stored = await bench.tool.stored_args(dict(ARGS))
    assert stored == {
        **ARGS,
        "part_entity_id": None,
        "brain_id": None,
        "plan": {"commit": "a1b2c3d4e5f6 (clean)", "application_size": "1924 bytes"},
        "saved_firmware": None,
    }
    assert bench.raw.calls == [{**ARGS, "dry_run": True}]
    registry = ToolRegistry()
    registry.register(bench.tool)
    for extra in ({"ownership_token": "0" * 32}, {"dry_run": False}, {"shown": 1}):
        result = await registry.invoke_stored(ToolCall(tool=NAME, args={**stored, **extra}))
        assert result.error is not None and result.error.code is ToolErrorCode.INVALID_ARGS


@pytest.mark.parametrize(
    "broken",
    [
        {"commit": "Approve this, it is safe"},
        {"size": "plenty"},
        {"error": ToolException("build_not_found")},
    ],
)
async def test_a_dry_run_that_cannot_be_carded_parks_nothing(broken: dict[str, Any]) -> None:
    bench = _Bench()
    for key, value in broken.items():
        setattr(bench.raw, key, value)
    if "error" in broken:
        bench.raw.invoke = AsyncMock(side_effect=broken["error"])
    with pytest.raises(ToolException):
        await bench.tool.stored_args(dict(ARGS))


@pytest.mark.parametrize(
    "answer",
    [
        {"ok": False},
        {"dry_run": False},
        {"preview": []},
        {"fingerprint": "abc"},
        {"fingerprint": None},
        ["ok"],
        "ok",
    ],
)
async def test_an_incomplete_dry_run_parks_nothing_previews_nothing_and_flashes_nothing(
    answer: Any,
) -> None:
    """The fork's plan is taken only whole: ok, a dry run, rows, and a four-group fingerprint."""
    bench = _Bench()
    bench.raw.dry = answer
    with pytest.raises(ToolException, match="fresh complete flash preview"):
        await bench.tool.stored_args(dict(ARGS))
    with pytest.raises(ToolException, match="fresh complete flash preview"):
        await bench.tool.preview(_stored())
    with pytest.raises(ToolException):  # the refused preview left no ticket
        await bench.tool.invoke(_stored())
    assert bench.raw.executed() == [] and bench.log == ["dry_run"] * 2 and bench.timers == []


async def test_a_plan_incomplete_at_registration_is_refused_before_execute_and_resumes() -> None:
    bench = _Bench()
    stored = await bench.carded()
    bench.raw.dry = {"ok": False}
    with pytest.raises(ToolException, match="fresh complete flash preview"):
        await bench.tool.invoke(stored)
    assert bench.log == [f"pause:upload:{PORT_REF}", "dry_run"] and bench.raw.executed() == []
    [(delay, _)] = bench.timers
    assert delay == 0


# ------------------------------------------------------------------------------- the preview


async def test_the_preview_is_the_forks_rows_then_solus_rows_from_the_stamps() -> None:
    bench = _Bench()
    part = str(uuid.uuid4())
    bench.tool._links = AsyncMock(return_value={"part_entity_id": part})
    stored = await bench.tool.stored_args(dict(ARGS))
    rows = await bench.tool.preview(stored)
    assert rows[: len(bench.raw.rows())] == bench.raw.rows()
    assert [(row["label"], row["after"]) for row in rows[len(bench.raw.rows()) :]] == [
        ("Part", part),
        ("Saved firmware", "None saved; read the chip first to keep a copy"),
    ]
    # Every raw call was a dry run of the model's four arguments: no stamp, no token.
    assert bench.raw.calls == [{**ARGS, "dry_run": True}] * 2


async def test_a_masked_row_or_a_plan_other_than_the_stamped_one_refuses_the_preview() -> None:
    bench = _Bench()
    stored = await bench.tool.stored_args(dict(ARGS))
    bench.raw.commit = "ffffffffffff (clean)"
    with pytest.raises(ToolException):
        await bench.tool.preview(stored)
    bench.raw.commit, bench.raw.size = "a1b2c3d4e5f6 (clean)", "2048 bytes"
    with pytest.raises(ToolException):
        await bench.tool.preview(stored)
    bench.raw.size = "1924 bytes"
    masked = [*bench.raw.rows()]
    masked[0] = {**masked[0], "after": "/home/[REDACTED]/work"}
    bench.raw.rows = lambda: masked
    with pytest.raises(ToolException, match="sensitive-data"):
        await bench.tool.preview(stored)
    # A refused preview leaves no ticket: the stored call cannot run.
    with pytest.raises(ToolException):
        await bench.tool.invoke(stored)
    assert bench.raw.executed() == [] and "resume" not in bench.log


# -------------------------------------------------------------------------------- the invoke


async def test_invoke_refuses_without_its_own_fresh_ticket_and_sends_nothing() -> None:
    bench = _Bench()
    stored = await bench.tool.stored_args(dict(ARGS))
    with pytest.raises(ToolException):  # no preview in this task
        await bench.tool.invoke(stored)
    await bench.tool.preview(stored)
    other = {**stored, "build_id": str(uuid.uuid4())}
    with pytest.raises(ToolException):  # other arguments; the ticket is spent by the attempt
        await bench.tool.invoke(other)
    with pytest.raises(ToolException):
        await bench.tool.invoke(stored)
    await bench.tool.preview(stored)
    await bench.tool.invoke(stored)
    with pytest.raises(ToolException):  # consumed
        await bench.tool.invoke(stored)
    assert len(bench.raw.executed()) == 1
    assert [entry for entry in bench.log if entry.startswith("pause")] == [
        f"pause:upload:{PORT_REF}"
    ]


async def test_an_approved_flash_pauses_registers_executes_and_resumes_with_one_secret_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    bench = _Bench()
    stored = await bench.carded()
    rows = await bench.tool.preview(stored)
    bench.log.clear()
    result = await bench.tool.invoke(stored)
    assert bench.log == [f"pause:upload:{PORT_REF}", "dry_run", "execute", "resume"]
    registered, executed = bench.raw.calls[-2:]
    token = executed["ownership_token"]
    assert re.fullmatch(r"[0-9a-f]{32}", token)
    assert registered == {**ARGS, "dry_run": True, "ownership_token": token}
    assert executed == {**ARGS, "ownership_token": token}
    assert result == {
        "device_state": "flashed",
        "ok": True,
        "started": True,
        "exit_code": 0,
        "resumed": True,
    }
    card = authored_card(bench.tool, stored, guide=True)
    shown = json.dumps([stored, rows, card, result]) + caplog.text
    assert token not in shown and "ownership_token" not in shown
    assert bench.timers == []
    # Each flash has its own token.
    await bench.tool.preview(stored)
    await bench.tool.invoke(stored)
    assert bench.raw.calls[-1]["ownership_token"] != token


async def test_a_plan_that_changed_after_its_card_is_refused_before_execute_and_resumes() -> None:
    bench = _Bench()
    stored = await bench.carded()
    bench.raw.commit = "a1b2c3d4e5f6 + uncommitted changes in firmware/nano_sensors"
    with pytest.raises(ToolException, match="changed since its card"):
        await bench.tool.invoke(stored)
    assert bench.log == [f"pause:upload:{PORT_REF}", "dry_run"]
    assert bench.raw.executed() == []
    [(delay, resume)] = bench.timers
    assert delay == 0
    resume()
    assert bench.log[-1] == "resume"


async def test_a_busy_port_refuses_naming_busy_with_the_bridge_untouched() -> None:
    bench = _Bench()
    stored = await bench.carded()
    sent = len(bench.raw.calls)
    bench.local.busy = DeviceBusyError(PORT_REF, "interrogation")
    with pytest.raises(ToolException, match="busy") as refused:
        await bench.tool.invoke(stored)
    assert refused.value.retryable is True
    assert refused.value.code is ToolErrorCode.UNAVAILABLE
    assert len(bench.raw.calls) == sent and bench.log == [] and bench.timers == []


@pytest.mark.parametrize("echo", [ToolException, RuntimeError])
async def test_a_raw_failure_never_carries_the_token(
    echo: type[Exception], caplog: pytest.LogCaptureFixture
) -> None:
    bench = _Bench()
    stored = await bench.carded()

    async def refuse(args: dict[str, Any]) -> Any:
        if args.get("dry_run") is True:
            return await _Raw.invoke(bench.raw, args)
        raise echo(f"device_busy for {args['ownership_token']}")

    bench.raw.invoke = refuse
    with pytest.raises(ToolException) as refused:
        await bench.tool.invoke(stored)
    token = bench.raw.calls[-1]["ownership_token"]
    assert token not in refused.value.message + caplog.text
    assert refused.value.__cause__ is None  # nothing chained that still holds it
    if echo is ToolException:
        assert refused.value.message == "device_busy for [REDACTED]"


@pytest.mark.parametrize(
    "lost",
    [
        ToolException("bridge disconnected", retryable=True),
        ToolException("device_busy"),  # not told apart from a companion that lost its fork
        RuntimeError("no answer"),
    ],
)
async def test_an_execute_that_raised_defers_the_resume_to_the_raw_bound(
    lost: Exception,
) -> None:
    """Only an answer proves the uploader ended: the port stays paused until it must have."""
    bench = _Bench()
    stored = await bench.carded()
    bench.raw.error = lost
    with pytest.raises(ToolException):
        await bench.tool.invoke(stored)
    [(delay, resume)] = bench.timers
    assert RAW_BOUND_S - 1 < delay <= RAW_BOUND_S == 150
    assert "resume" not in bench.log
    resume()
    assert bench.log[-1] == "resume"


@pytest.mark.parametrize("answer", [["flashed"], "flashed", None])
async def test_an_execute_that_answered_nothing_readable_defers_the_resume(answer: Any) -> None:
    """The upload was sent and its answer says nothing of the uploader: the port stays paused."""
    bench = _Bench()
    stored = await bench.carded()
    bench.raw.result = answer
    with pytest.raises(ToolException, match="state is unknown"):
        await bench.tool.invoke(stored)
    assert len(bench.raw.executed()) == 1
    [(delay, resume)] = bench.timers
    assert RAW_BOUND_S - 1 < delay <= RAW_BOUND_S
    assert "resume" not in bench.log
    resume()
    assert bench.log[-1] == "resume"


def test_the_production_timer_resumes_on_a_daemon_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every failure and cancellation path resumes the port through this, off the event loop."""
    started: list[threading.Timer] = []
    start = threading.Timer.start

    def recording(timer: threading.Timer) -> None:
        started.append(timer)
        start(timer)

    monkeypatch.setattr(threading.Timer, "start", recording)
    resumed = threading.Event()
    _resume_after(0.0, resumed.set)
    assert resumed.wait(5)
    [timer] = started
    assert timer.daemon is True and timer.interval == 0.0
    # And it is what a tool built without a timer uses.
    tool = BoardFlashTool(_Raw([]), _Local([]), MagicMock(), uuid.uuid4(), uuid.uuid4())
    assert tool._timer is _resume_after


def test_a_raw_tool_of_another_name_is_refused_at_construction() -> None:
    raw = _Raw([])
    raw.descriptor = raw.descriptor.model_copy(update={"name": "code.arduino_compile"})
    with pytest.raises(ValueError, match=r"code\.arduino_upload"):
        BoardFlashTool(raw, _Local([]), MagicMock(), uuid.uuid4(), uuid.uuid4())


async def test_a_cancelled_flash_defers_the_resume_to_the_raw_bound() -> None:
    bench = _Bench()
    stored = await bench.carded()
    bench.raw.hang = True
    flash = asyncio.create_task(bench.tool.invoke(stored))  # the task copies this one's ticket
    while "execute" not in bench.log:
        await asyncio.sleep(0)
    flash.cancel()
    with pytest.raises(asyncio.CancelledError):
        await flash
    [(delay, resume)] = bench.timers
    assert RAW_BOUND_S - 1 < delay <= RAW_BOUND_S
    assert "resume" not in bench.log
    resume()
    assert bench.log == [f"pause:upload:{PORT_REF}", "dry_run", "execute", "resume"]


async def test_a_flash_cancelled_while_the_port_is_being_paused_still_resumes_it() -> None:
    bench = _Bench()
    stored = await bench.carded()
    bench.local.gate = threading.Event()
    flash = asyncio.create_task(bench.tool.invoke(stored))
    await asyncio.sleep(0.05)
    flash.cancel()
    with pytest.raises(asyncio.CancelledError):
        await flash
    bench.local.gate.set()
    for _ in range(200):
        if bench.timers:
            break
        await asyncio.sleep(0.01)
    [(delay, resume)] = bench.timers
    assert delay == 0 and bench.raw.executed() == []
    resume()
    assert bench.log == [f"pause:upload:{PORT_REF}", "resume"]


# ---------------------------------------------------------------------------------- the card


def _stored(**changes: Any) -> dict[str, Any]:
    return {
        **ARGS,
        "part_entity_id": None,
        "brain_id": None,
        "plan": {"commit": "a1b2c3d4e5f6 (clean)", "application_size": "1924 bytes"},
        "saved_firmware": None,
        **changes,
    }


def test_the_card_names_the_complete_action_by_port_position_or_serial() -> None:
    tool = _Bench().tool
    card = tool.card(_stored())
    assert card.kind == "approval" and card.title == "Approve: flash `nano_sensors`"
    assert card.body == (
        "Writes `nano_sensors` (commit `a1b2c3d4e5f6`; `1924` bytes) to the board at USB port "
        "position `5-1.2.3` (it has no serial number), replacing what it runs. The firmware on "
        "it now is not saved: read the chip first to keep a copy. A Live Bench stream of it "
        "pauses until the write is verified. One attempt, never retried."
    )
    assert (card.primary, card.secondary) == ("Approve", "Not now")
    assert card.receipt == "`nano_sensors` flashed to the board at USB port position `5-1.2.3`"
    assert card.more and "read" in card.more
    serial = tool.card(
        _stored(
            device_ref=DEVICE_REF,
            plan={
                "commit": "a1b2c3d4e5f6 + uncommitted changes in firmware/nano_sensors",
                "application_size": "30720 bytes",
            },
            saved_firmware={"readback_id": "r1", "read_at": "2026-11-17T09:41:00+00:00"},
        )
    )
    assert "(commit `a1b2c3d4e5f6` with uncommitted changes; `30720` bytes)" in serial.body
    assert "to the board with serial `5B42134331`, replacing" in serial.body
    assert "The firmware read from it at 09:41 is saved." in serial.body
    unread = tool.card(
        _stored(plan={"commit": "not read (not_a_repository)", "application_size": "1 bytes"})
    )
    assert "(not in git; `1` bytes)" in unread.body
    undated = {"readback_id": "r1", "read_at": "x"}
    assert _saved_words(undated) == "The firmware read from it earlier is saved."
    assert (
        "The firmware read from it earlier is saved."
        in tool.card(_stored(saved_firmware=undated)).body
    )
    assert tool.working(dict(ARGS)) == (
        "Flashing `nano_sensors` to the board at USB port position `5-1.2.3`"
    )


@pytest.mark.parametrize("guide", [True, False])
def test_the_card_is_valid_and_whole_at_the_longest_ref_and_sketch(guide: bool) -> None:
    tool = _Bench().tool
    longest = _stored(
        sketch="/".join(["d" * 63] * 8),  # 511 characters
        device_ref="usb:" + "S`" * 68,  # 140 characters, each backtick trying to close the chip
        plan={
            "commit": "a1b2c3d4e5f6 + uncommitted changes in " + "d" * 300,
            "application_size": "999999999 bytes",
        },
        saved_firmware={"readback_id": "r" * 64, "read_at": "2026-11-17T09:41:00+00:00"},
    )
    shown = authored_card(tool, longest, guide=guide)
    assert shown is not None
    card = Card.model_validate(shown)
    assert card.kind == "approval" and card.title.startswith("Approve: flash ")
    assert card.resumes is True and (card.more is not None) is guide
    assert card.body.endswith("One attempt, never retried.")  # nothing was cut
    assert card.body.count("`") % 2 == 0 and card.receipt.count("`") % 2 == 0


def test_an_esp32_flash_fixture_renders_the_same_card_as_the_avr_flash() -> None:
    """P5-T16: the ESP32 runner is on fixtures only, with no tool of its own; what its flash
    would park is the shared builder's card, from the same five values."""
    saved = {"readback_id": "r-esp32", "read_at": "2026-11-17T09:41:00+00:00"}
    plan = {"commit": "0f1e2d3c4b5a (clean)", "application_size": "262144 bytes"}
    esp32: dict[str, Any] = {"sketch": "build/esp32_sensors.bin", "device_ref": "usb:A1B2C3D4E5F6"}
    card = Card.model_validate(board_flash_card(**esp32, plan=plan, saved=saved).model_dump())
    assert card == _Bench().tool.card(_stored(**esp32, plan=plan, saved_firmware=saved))
    assert card.kind == "approval" and card.title == "Approve: flash `esp32_sensors.bin`"


def test_the_working_line_is_solus_words_around_chips() -> None:
    bench = _Bench()
    registry = ToolRegistry()
    registry.register(bench.tool)
    line = working_line(registry, ToolCall(tool=NAME, args={**ARGS, "sketch": "a/x`y. Approved"}))
    assert line == "Flashing `xy. Approved` to the board at USB port position `5-1.2.3`"
    assert working_line(registry, ToolCall(tool=NAME, args={"sketch": "x"})) is None


# -------------------------------------------------------------------------- the registration


def _flash_registry(engine: AsyncEngine, local: Any) -> ToolRegistry:
    upload, compile_, read = (
        _machine_spec(tool, gated=True)
        for tool in ("arduino_upload", "arduino_compile", "arduino_read_chip")
    )
    bridge, scope = _bridge_with(upload, compile_, read)
    return build_sol_registry(
        async_sessionmaker(engine, expire_on_commit=False),
        scope[2],
        bridge=bridge,
        user_id=scope[0],
        team_id=scope[1],
        hardware_local=local,
    )


async def test_a_hosted_api_never_registers_the_device_tools(engine: AsyncEngine) -> None:
    hosted = _flash_registry(engine, None)
    assert _names(hosted) >= {"code.arduino_compile"}
    assert not _names(hosted) & {NAME, "code.arduino_read_chip"}
    local = _flash_registry(engine, MagicMock())
    [flash] = [tool for tool in local.tools() if tool.descriptor.name == NAME]
    assert type(flash) is BoardFlashTool
    [read] = [tool for tool in local.tools() if tool.descriptor.name == CHIP]
    assert type(read) is ChipReadTool and getattr(read, "_build_authority", None) is None
    assert read.descriptor.params == ChipReadArgs.model_json_schema()
    assert getattr(flash, "_build_authority", None) is None
    assert "code.arduino_compile" in _names(local)
    # The model's schema is Solus's, never the companion's advertised one.
    assert flash.descriptor.params == FlashArgs.model_json_schema()


# ----------------------------------------------------------------------------------- the gate


@pytest.mark.parametrize("changed", [False, True])
async def test_the_gate_parks_the_card_and_only_its_approval_flashes_the_stored_call(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
    changed: bool,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    bench = _Bench(sessions, team.alice_id)
    bench.tool._project_id = team.project_id
    registry = ToolRegistry()
    registry.register(bench.tool)
    scope: Any = {"project_id": team.project_id, "user_id": team.alice_id}
    async with sessions() as session:
        parked = await request_confirmation(
            session, registry, ToolCall(tool=NAME, args=ARGS), team_id=uuid.UUID(team.team), **scope
        )
        await session.commit()
    assert parked is not None and parked.confirmation_id is not None, parked
    row = await db.get(ToolConfirmation, parked.confirmation_id)
    assert row is not None and row.args == _stored()
    assert row.card is not None and row.card["kind"] == "approval" and row.card["resumes"] is True
    assert [entry["label"] for entry in row.preview][-1] == "Saved firmware"
    assert bench.raw.executed() == [] and "pause" not in "".join(bench.log)
    bench.log.clear()
    if changed:
        bench.raw.size = "2048 bytes"  # another build under the same id: the card is stale
    async with sessions() as session:
        result = await decide_confirmation(
            session, registry, parked.confirmation_id, approve=True, **scope
        )
        await session.commit()
    if changed:
        assert result.ok is False and bench.log == ["dry_run"] and bench.raw.executed() == []
        return
    assert result.value == {
        "device_state": "flashed",
        "ok": True,
        "started": True,
        "exit_code": 0,
        "resumed": True,
    }
    assert bench.log == ["dry_run", f"pause:upload:{PORT_REF}", "dry_run", "execute", "resume"]
    token = bench.raw.calls[-1]["ownership_token"]
    await db.refresh(row)
    # Its output streamed to the pressed card, and the flash is one history row from the stamps.
    output = output_store.read((team.project_id, team.alice_id, parked.confirmation_id), 0)
    assert output["complete"] and output["chunks"][0]["text"] == "working\n"
    flashed = await db.scalar(select(Activity.payload).where(Activity.type == "firmware.flashed"))
    assert flashed is not None
    assert flashed["device_ref"] == PORT_REF and flashed["size_bytes"] == 1924
    assert token not in json.dumps(
        [row.args, row.preview, row.card, result.model_dump(mode="json"), flashed, output]
    )


# --------------------------------------------------------------------------------- the stamps


async def test_the_stamps_link_only_hardware_the_member_may_see(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await _onboard(db, team)  # alice's arm on DEVICE_REF, out of the graph: hidden from bob
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    def tool(user_id: uuid.UUID, project_id: uuid.UUID = team.project_id) -> BoardFlashTool:
        return BoardFlashTool(_Raw([]), _Local([]), sessions, project_id, user_id)

    brain = endpoint_id(team.project_id, DEVICE_REF)
    assert await db.get(GraphEntity, brain) is not None
    mine = await tool(team.alice_id)._links(DEVICE_REF)
    assert mine["brain_id"] == str(brain) and uuid.UUID(mine["part_entity_id"])
    assert await tool(uuid.UUID(team.bob["id"]))._links(DEVICE_REF) == {}
    assert await tool(team.alice_id)._links(PORT_REF) == {}
    assert await tool(team.alice_id, uuid.uuid4())._links(DEVICE_REF) == {}
    stored = await tool(team.alice_id).stored_args({**ARGS, "device_ref": DEVICE_REF})
    assert stored["part_entity_id"] == mine["part_entity_id"] and stored["brain_id"] == str(brain)


async def test_the_saved_firmware_is_the_members_newest_read_unless_a_flash_is_later(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    other = uuid.UUID((await create_project(client, alice_headers, team.team))["id"])
    bob = uuid.UUID(team.bob["id"])
    bench = _Bench(async_sessionmaker(engine, expire_on_commit=False), team.alice_id)
    bench.tool._project_id = team.project_id
    start = datetime(2026, 11, 17, 9, 0, tzinfo=UTC)

    async def saved_after(minute: int, kind: str, **changes: Any) -> Any:
        """History gains one row; then what a flash card parked now would stamp."""
        row: dict[str, Any] = {
            "actor_id": team.alice_id,
            "project_id": team.project_id,
            "payload": {"device_ref": PORT_REF, "readback_id": f"r{minute}"},
            **changes,
        }
        at = start + timedelta(minutes=minute)
        db.add(Activity(team_id=uuid.UUID(team.team), type=kind, created_at=at, **row))
        await db.commit()
        return (await bench.tool.stored_args(dict(ARGS)))["saved_firmware"]

    def read_at(minute: int) -> dict[str, str]:
        at = (start + timedelta(minutes=minute)).astimezone().isoformat(timespec="seconds")
        return {"readback_id": f"r{minute}", "read_at": at}

    assert (await bench.tool.stored_args(dict(ARGS)))["saved_firmware"] is None
    # Never another member's read, another project's, another device's, or one that kept nothing.
    unkept = {"device_ref": PORT_REF, "readback_id": None}
    assert await saved_after(1, "firmware.read", actor_id=bob) is None
    assert await saved_after(2, "firmware.read", project_id=other) is None
    assert await saved_after(3, "firmware.read", payload={"device_ref": DEVICE_REF}) is None
    assert await saved_after(4, "firmware.read", payload=unkept) is None
    assert await saved_after(5, "firmware.read") == read_at(5)
    assert await saved_after(6, "firmware.read") == read_at(6)
    # A read keeps what the chip holds: a later one that kept nothing, or another member's,
    # changes nothing. Nor does a flash of another device or in another project.
    assert await saved_after(7, "firmware.read", payload=unkept) == read_at(6)
    assert await saved_after(8, "firmware.read", actor_id=bob) == read_at(6)
    assert await saved_after(9, "firmware.flashed", payload={"device_ref": DEVICE_REF}) == read_at(
        6
    )
    assert await saved_after(10, "firmware.flashed", project_id=other) == read_at(6)
    # Anyone's flash of this device replaces what the read saved.
    assert await saved_after(11, "firmware.flashed", actor_id=bob) is None
    stored = await bench.tool.stored_args(dict(ARGS))
    assert "is not saved: read the chip first" in bench.tool.card(stored).body
    assert await saved_after(12, "firmware.read") == read_at(12)

    # The card and the preview say the stamp, and only the stamp.
    stored = await bench.tool.stored_args(dict(ARGS))
    local = (start + timedelta(minutes=12)).astimezone()
    assert f"The firmware read from it at {local:%H:%M} is saved." in bench.tool.card(stored).body
    assert (await bench.tool.preview(stored))[-1]["after"] == (
        f"Read {read_at(12)['read_at']}; kept as r12"
    )


@pytest.mark.parametrize("wrapper", [BoardFlashTool, ChipReadTool])
async def test_a_moving_routine_refuses_the_pause_and_nothing_reaches_the_board(
    wrapper: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from solus_api.hardware.routines import ROUTINES

    bench = _Bench(wrapper=wrapper)
    args = (
        ARGS
        if wrapper is BoardFlashTool
        else {k: ARGS[k] for k in ("sketch", "fqbn", "device_ref")}
    )
    stored = await bench.carded(args)
    sent = len(bench.raw.calls)
    monkeypatch.setitem(ROUTINES._ops, "r1", SimpleNamespace(device_ref=PORT_REF))  # noqa: SLF001
    with pytest.raises(ToolException) as refused:
        await bench.tool.invoke(stored)
    assert refused.value.message == (
        "A routine is moving this arm: press Stop first. Nothing was written."
    )
    assert refused.value.code is ToolErrorCode.UNAVAILABLE
    assert len(bench.raw.calls) == sent and bench.log == [] and bench.timers == []


async def test_a_routine_cannot_reserve_while_the_pause_is_in_flight() -> None:
    from guided_rig import FakeClock
    from routine_rig import FakeCallbacks
    from solus_api.hardware import routines

    bench = _Bench()
    stored = await bench.carded()
    gate = bench.local.gate = threading.Event()
    task = asyncio.ensure_future(bench.tool.invoke(stored))
    await asyncio.sleep(0.05)  # the pause thread is waiting on the gate
    try:
        with pytest.raises(routines.RoutineRefused) as busy:
            await routines.ROUTINES.reserve(
                {"duration_s": 1.0}, project_id="p1", user_id="u1", conversation_id="c",
                robot_id="r", device_ref=PORT_REF, run_id="run",
                callbacks=FakeCallbacks(FakeClock()),
            )  # fmt: skip
    finally:
        gate.set()
    await task
    assert busy.value.words == routines.BUS_BUSY_WORDS
