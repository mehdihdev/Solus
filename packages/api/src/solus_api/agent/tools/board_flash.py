"""SOLUSDEV-326 P5: the Solus-owned `code.arduino_upload` and `code.arduino_read_chip`
(docs/api/hardware.md §4 "The board tools on a local runner"). Raw bridge authority never
reaches the model.

The model sends a sketch, a board profile and a device (and, to flash, a build). Solus stamps
what the card says when the call parks, previews with the fork's own dry run, and an approved
call runs pause → dry run → execute → resume. The flash's dry run registers an ownership token
minted inside that replay, which lives only in its locals: never a stored argument, a row, a card
text, a result or a log value. The chip read carries no token at any step.
Registered only on an API with a local runner (`runtime._register_board_tools`), never as an
owned routine, so nothing but the person's decision on its card runs either.
"""

import asyncio
import json
import logging
import secrets
import threading
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from datetime import datetime
from typing import Annotated, Any, ClassVar, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.cards import chip
from solus_api.agent.tools import flash_history
from solus_api.agent.tools.flash_history import FLASHED, READ
from solus_api.agent.tools.machine_writes import _FINGERPRINT, _MASK, _canonical, _refuse, _Ticket
from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
from solus_api.agent.tools.tool import Tool, ToolException
from solus_api.bridge.tool import _diff_rows
from solus_api.contracts.action_gate import Card
from solus_api.graph.read_scope import GraphReadScope
from solus_api.hardware.bindings import binding_subjects
from solus_api.hardware.guided import ROUTINE_MOVING_WORDS
from solus_api.hardware.routines import ROUTINES, RoutineRefused
from solus_api.hardware.topology import endpoint_id
from solus_api.livebench.sessions import DeviceBusyError, SerialPurpose
from solus_api.models import Activity, GraphEntity

logger = logging.getLogger("solus.agent.board_flash")

#: The tool names and the fork's row grammar have one definition, in the history leaf.
BOARD_FLASH: Final = flash_history.FLASH_TOOL
CHIP_READ: Final = flash_history.READ_TOOL
_COMMIT_ROW: Final = flash_history.COMMIT_ROW
_SIZE_ROW: Final = flash_history.SIZE_ROW
#: The raw bridge entry's bound (allowlist `timeout_seconds`); the fork kills its uploader at
#: 120 s. A port whose upload never answered is not reopened before this long after it was sent.
RAW_BOUND_S: Final = 150.0
#: The chip read's bridge bound; the fork's own deadline for builds and read is 300 s.
CHIP_RAW_BOUND_S: Final = 330.0
_NAME_CHARS: Final = 32
_IDENTITY_CHARS: Final = 36
SKETCH_COMPILE: Final = "code.arduino_compile"
_FQBN_CHARS: Final = 64
#: The three board profiles as a card's title names them; any other is "its board".
_PROFILE_WORDS: Final = {
    "arduino:avr:uno": "the Uno",
    "arduino:avr:nano:cpu=atmega328": "the Nano",
    "arduino:avr:nano:cpu=atmega328old": "the Nano",
}

_Sketch = Annotated[str, Field(min_length=1, max_length=512)]
_Fqbn = Literal[
    "arduino:avr:uno", "arduino:avr:nano:cpu=atmega328", "arduino:avr:nano:cpu=atmega328old"
]
_DeviceRef = Annotated[str, Field(pattern=f"^{flash_history.DEVICE_REF.pattern}$")]


class FlashArgs(BaseModel):
    """What the model may send: no `dry_run`, no token, no stamp."""

    model_config = ConfigDict(extra="forbid", strict=True)
    sketch: _Sketch
    fqbn: _Fqbn
    build_id: str = Field(pattern=r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    device_ref: _DeviceRef


class FlashPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    commit: str = Field(max_length=400)
    application_size: str = Field(max_length=40)


class SavedFirmware(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    readback_id: str = Field(min_length=1, max_length=128)
    read_at: str = Field(max_length=40)


class FlashStored(FlashArgs):
    """A parked call's arguments: the model's, plus what Solus read when it parked."""

    part_entity_id: str | None = None
    brain_id: str | None = None
    plan: FlashPlan
    saved_firmware: SavedFirmware | None = None


class ChipReadArgs(BaseModel):
    """What the model may send to read a chip: no `dry_run`, no token, no stamp."""

    model_config = ConfigDict(extra="forbid", strict=True)
    sketch: _Sketch
    fqbn: _Fqbn
    device_ref: _DeviceRef


class ChipReadStored(ChipReadArgs):
    part_entity_id: str | None = None
    brain_id: str | None = None


def _fork_plan(rows: list[dict[str, Any]]) -> dict[str, str]:
    """The fork's `Commit` and `Application size` rows, each once and in its documented shape:
    the card says them, and they are a companion's words."""
    found = {
        key: [row["after"] for row in rows if row["label"] == label]
        for key, label in (("commit", "Commit"), ("application_size", "Application size"))
    }
    shapes = {"commit": _COMMIT_ROW, "application_size": _SIZE_ROW}
    for key, values in found.items():
        if (
            len(values) != 1
            or not isinstance(values[0], str)
            or not shapes[key].fullmatch(values[0])
        ):
            raise _refuse("The flash preview names no readable commit or size; nothing was parked.")
    return {key: values[0] for key, values in found.items()}


def _board_words(device_ref: str) -> tuple[str, str]:
    """The board as a card names it, and the aside a port-bound identity carries."""
    binding = device_ref.removeprefix("usb:")
    if binding.startswith("port-"):
        position = chip(binding.removeprefix("port-"), _IDENTITY_CHARS)
        return f"the board at USB port position {position}", " (it has no serial number)"
    return f"the board with serial {chip(binding, _IDENTITY_CHARS)}", ""


def _sketch_chip(sketch: object) -> str:
    return chip(str(sketch).rsplit("/", 1)[-1], _NAME_CHARS)


def _commit_words(commit: str) -> str:
    matched = _COMMIT_ROW.fullmatch(commit)
    if matched is None or matched["head"] is None:
        return "not in git"
    return f"commit {chip(matched['head'], 12)}" + (
        " with uncommitted changes" if matched["dirty"] else ""
    )


def _saved_words(saved: Mapping[str, Any] | None) -> str:
    if saved is None:
        return "The firmware on it now is not saved: read the chip first to keep a copy."
    try:
        at = datetime.fromisoformat(str(saved["read_at"])).strftime("%H:%M")
    except ValueError:
        return "The firmware read from it earlier is saved."
    return f"The firmware read from it at {at} is saved."


def board_flash_card(
    *, sketch: str, plan: Mapping[str, str], device_ref: str, saved: Mapping[str, Any] | None
) -> Card:
    """The approval card of one firmware write, from stored values alone. Every value is a chip
    capped so the whole body fits its bound: the full ref and path are on the preview rows."""
    name = _sketch_chip(sketch)
    board, aside = _board_words(device_ref)
    size = _SIZE_ROW.fullmatch(plan["application_size"])
    written = f"{chip(size['bytes'], 9)} bytes" if size else "size unknown"
    return Card(
        kind="approval",
        title=f"Approve: flash {name}",
        body=(
            f"Writes {name} ({_commit_words(plan['commit'])}; {written}) to {board}{aside}, "
            f"replacing what it runs. {_saved_words(saved)} A Live Bench stream of it pauses "
            "until the write is verified. One attempt, never retried."
        ),
        more=(
            "The board restarts into its bootloader, which writes the new program over the "
            "serial port; Solus then reads it back and compares it with the build."
        ),
        primary="Approve",
        secondary="Not now",
        receipt=f"{name} flashed to {board}",
    )


def _resume_after(delay: float, resume: Callable[[], None]) -> None:
    """`resume` on a daemon thread after `delay` seconds: it may block on a port reopen, and a
    cancelled call cannot await it."""
    timer = threading.Timer(delay, resume)
    timer.daemon = True
    timer.start()


def _without(token: str | None, value: Any) -> Any:
    """`value` (a result, a message) with the token masked, should a companion ever echo it."""
    return value if token is None else json.loads(json.dumps(value).replace(token, _MASK))


class _BoardTool(ABC):
    """One fork tool that opens a board's serial port, as the gate and the model see it. An
    approved stored call runs ticket → pause → dry run → execute → resume."""

    requires_complete_preview = True
    card_resumes = True
    raw_name: ClassVar[str]
    _what: ClassVar[str]  # the action, in refusals and log lines
    _purpose: ClassVar[SerialPurpose]
    _bound: ClassVar[float]
    _args: ClassVar[type[BaseModel]]
    _stored: ClassVar[type[BaseModel]]
    _unanswered: ClassVar[str]
    _unreadable: ClassVar[str]

    def __init__(
        self,
        raw: Tool,
        local: Any,
        sessions: async_sessionmaker[AsyncSession],
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        timer: Callable[[float, Callable[[], None]], None] = _resume_after,
    ) -> None:
        if raw.descriptor.name != self.raw_name:
            raise ValueError(f"Expected the owned {self.raw_name} bridge capability")
        self._raw, self._local, self._sessions = raw, local, sessions
        self._project_id, self._user_id, self._timer = project_id, user_id, timer
        self._ticket: ContextVar[_Ticket | None] = ContextVar("board_tool_preview", default=None)
        self._descriptor = self._describe()

    @abstractmethod
    def _describe(self) -> ToolDescriptor:
        """What the model is offered: Solus's own words and schema, never the companion's."""

    @property
    def descriptor(self) -> ToolDescriptor:
        return self._descriptor

    def _token(self) -> str | None:
        """The ownership token this call registers and spends: none, unless the tool writes."""
        return None

    def _plan(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        """What the card says of the fork's rows, stamped at park and required equal at decide."""
        return {}

    def _solus_rows(self, stored: dict[str, Any]) -> list[tuple[str, str]]:
        return [("Part", stored["part_entity_id"])] if stored["part_entity_id"] else []

    def _parse(self, model: type[BaseModel], args: dict[str, Any]) -> dict[str, Any]:
        try:
            return model.model_validate(args).model_dump()
        except ValidationError:
            raise _refuse(f"Invalid {self._what} arguments.") from None

    def _fork(self, stored: dict[str, Any]) -> dict[str, Any]:
        return {key: stored[key] for key in self._args.model_fields}

    def _clear(self) -> None:
        ticket = self._ticket.get()
        if ticket is not None:
            ticket.consumed = True
        self._ticket.set(None)

    async def _observe(
        self, fork: dict[str, Any], token: str | None = None
    ) -> tuple[list[dict[str, Any]], str]:
        """One raw dry run: the fork's complete rows and fingerprint. With `token`, the fork
        also registers it for this plan."""
        extra = {} if token is None else {"ownership_token": token}
        plan = await self._raw.invoke({**fork, "dry_run": True, **extra})
        complete = isinstance(plan, dict) and plan.get("ok") is True and plan.get("dry_run") is True
        rows = _diff_rows(plan.get("preview")) if complete else []
        fingerprint = plan.get("fingerprint") if complete else None
        if not rows or not isinstance(fingerprint, str) or not _FINGERPRINT.fullmatch(fingerprint):
            raise _refuse(f"A fresh complete {self._what} preview is required.")
        if any(_MASK in value for row in rows for value in row.values() if isinstance(value, str)):
            raise _refuse(
                f"The complete {self._what} preview is unavailable after sensitive-data filtering."
            )
        return rows, fingerprint

    async def _links(self, device_ref: str) -> dict[str, str]:
        """The hardware this device is, for the history row: the robot or part whose live
        config binds it and its topology endpoint, each only when this member may see it."""
        scope = GraphReadScope(self._project_id, viewer_id=self._user_id)
        async with self._sessions() as session:
            found = {
                "part_entity_id": (
                    await binding_subjects(session, self._project_id, [device_ref])
                ).get(device_ref),
                "brain_id": await session.get(
                    GraphEntity, endpoint_id(self._project_id, device_ref)
                ),
            }
        return {
            key: str(entity.id)
            for key, entity in found.items()
            if entity is not None
            and entity.project_id == self._project_id
            and entity.deleted_at is None
            and not scope.hides(entity.attrs)
        }

    async def stored_args(self, args: dict[str, Any]) -> dict[str, Any]:
        """Runs when the call parks: a refused dry run (a `ToolException`) parks nothing."""
        parsed = self._parse(self._args, args)
        rows, _ = await self._observe(parsed)
        stamped = {**parsed, **self._plan(rows), **await self._links(parsed["device_ref"])}
        return self._parse(self._stored, stamped)

    async def preview(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        self._clear()
        stored = self._parse(self._stored, args)
        rows, fingerprint = await self._observe(self._fork(stored))
        if any(stored[key] != value for key, value in self._plan(rows).items()):
            raise _refuse("The build or its commit changed since this card was made; ask again.")
        self._ticket.set(_Ticket(_canonical(stored), _canonical(rows), fingerprint))
        return [
            *rows,
            *(
                {"label": label, "before": None, "after": value}
                for label, value in self._solus_rows(stored)
            ),
        ]

    def _refused(self, device_ref: str, reason: str, error: ToolException) -> ToolException:
        logger.warning("%s refused device_ref=%.200r reason=%s", self._what, device_ref, reason)
        return error

    async def _pause(self, device_ref: str) -> Callable[[], None]:
        """The port, given to the fork's own tool: the resume. Busy is said busy."""
        try:  # held until the pause lands: the paused port then keeps a routine out
            release = ROUTINES.hold_bus(device_ref)
        except RoutineRefused:
            raise self._refused(
                device_ref,
                "routine",
                ToolException(ROUTINE_MOVING_WORDS, code=ToolErrorCode.UNAVAILABLE),
            ) from None
        try:
            return await self._pause_held(device_ref)
        finally:
            release()

    async def _pause_held(self, device_ref: str) -> Callable[[], None]:
        pausing = asyncio.ensure_future(
            asyncio.to_thread(
                self._local.pause_serial,
                device_ref,
                self._project_id,
                self._user_id,
                self._purpose,
            )
        )
        try:
            resume: Callable[[], None] = await asyncio.shield(pausing)
        except asyncio.CancelledError:
            # The thread cannot be stopped: whatever it pauses is resumed when it returns.
            pausing.add_done_callback(
                lambda done: (
                    not done.cancelled()
                    and done.exception() is None
                    and self._timer(0.0, done.result())
                )
            )
            raise
        except DeviceBusyError as busy:
            raise self._refused(
                device_ref,
                "busy",
                ToolException(
                    f"{busy} Nothing was sent to the board; try again once it is free.",
                    code=ToolErrorCode.UNAVAILABLE,
                    retryable=True,
                ),
            ) from None
        return resume

    async def _run(
        self, fork: dict[str, Any], ticket: _Ticket, sent: list[float]
    ) -> dict[str, Any]:
        """Observe the plan again (registering a fresh token, when this tool has one), require
        it to be the one the person approved, then execute. `sent` gains the time execution
        was sent. A token never leaves this frame."""
        token = self._token()
        extra = {} if token is None else {"ownership_token": token}
        try:
            rows, fingerprint = await self._observe(fork, token)
            if fingerprint != ticket.fingerprint or _canonical(rows) != ticket.rows:
                raise self._refused(
                    fork["device_ref"],
                    "plan_changed",
                    _refuse(
                        "The plan changed since its card; nothing was sent to the board. Ask again."
                    ),
                )
            sent.append(time.monotonic())
            result = await self._raw.invoke({**fork, **extra})
        except ToolException as error:
            raise ToolException(
                _without(token, error.message), code=error.code, retryable=error.retryable
            ) from None
        except Exception as error:  # its text is never surfaced: it could carry the token
            logger.warning(
                "%s failed device_ref=%.200r reason=%s",
                self._what,
                fork["device_ref"],
                type(error).__name__,
            )
            raise _refuse(self._unanswered) from None
        if not isinstance(result, dict):
            raise _refuse(self._unreadable)
        return dict(_without(token, result))

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        """Only ever the approved card's stored call, after its own decide-time preview."""
        ticket = self._ticket.get()
        spent = ticket is None or ticket.consumed
        self._clear()
        stored = self._parse(self._stored, args)
        if ticket is None or spent or ticket.args != _canonical(stored):
            raise self._refused(
                stored["device_ref"],
                "no_ticket",
                _refuse(f"A fresh complete {self._what} preview is required; nothing was sent."),
            )
        fork = self._fork(stored)
        resume = await self._pause(fork["device_ref"])
        sent: list[float] = []
        try:
            result = await self._run(fork, ticket, sent)
        except BaseException:
            # Before execution was sent nothing runs on the board: resume now. After it, only an
            # answer proves the fork's program ended, so the port stays paused until it must have.
            # ponytail: a fork refusal at launch also waits the bound; tell the fork's stable
            # pre-launch codes apart here if that pause is ever felt.
            wait = sent[0] + self._bound - time.monotonic() if sent else 0.0
            self._timer(max(0.0, wait), resume)
            raise
        await asyncio.to_thread(resume)
        return {**result, "resumed": True}


class BoardFlashTool(_BoardTool):
    raw_name = BOARD_FLASH
    _what = "flash"
    _purpose = "upload"
    _bound = RAW_BOUND_S
    _args = FlashArgs
    _stored = FlashStored
    _unanswered = "The upload did not answer; the board's state is unknown."
    _unreadable = "The upload answered nothing readable; the board's state is unknown."
    stored_params: Final = FlashStored.model_json_schema()

    def _describe(self) -> ToolDescriptor:
        return ToolDescriptor(
            name=BOARD_FLASH,
            description=(
                "Flash one compiled sketch build onto one USB board. Needs the build_id that "
                "code.arduino_compile answered for this sketch and profile, and the board's "
                "device_ref. The person approves a card naming the board, commit and size "
                "first; a Live Bench stream of the board pauses during the write. One "
                "attempt: on a failure report device_state and stop, never retry."
            ),
            params=FlashArgs.model_json_schema(),
            returns={"type": "object"},
            timeout_seconds=180,
            requires_confirmation=True,
            consent_summary=(
                "Replace the board's firmware with this reviewed build; verified, one "
                "attempt, never retried."
            ),
            files_errors=True,
        )

    def _token(self) -> str:
        return secrets.token_hex(16)

    def _plan(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        return {"plan": _fork_plan(rows)}

    async def _saved(self, device_ref: str) -> dict[str, str] | None:
        """The firmware this member's newest kept chip read of the device saved, unless anyone
        has flashed the device since: a readback lives on its reader's machine, and a flash
        replaces what it kept. From history rows (`flash_history`), never a companion."""
        kept = and_(
            Activity.type == READ,
            Activity.actor_id == self._user_id,
            Activity.payload["readback_id"].astext.is_not(None),
        )
        async with self._sessions() as session:
            row = await session.scalar(
                select(Activity)
                .where(
                    Activity.project_id == self._project_id,
                    Activity.payload["device_ref"].astext == device_ref,
                    or_(Activity.type == FLASHED, kept),
                )
                .order_by(Activity.created_at.desc())
                .limit(1)
            )
        if row is None or row.type != READ:
            return None
        # The API host's own zone: these tools exist only on the member's local runner.
        read_at = row.created_at.astimezone().isoformat(timespec="seconds")
        return {"readback_id": str(row.payload["readback_id"]), "read_at": read_at}

    async def stored_args(self, args: dict[str, Any]) -> dict[str, Any]:
        stored = await super().stored_args(args)
        saved = await self._saved(stored["device_ref"])
        return self._parse(self._stored, {**stored, "saved_firmware": saved})

    def _solus_rows(self, stored: dict[str, Any]) -> list[tuple[str, str]]:
        saved = stored["saved_firmware"]
        return [
            *super()._solus_rows(stored),
            (
                "Saved firmware",
                f"Read {saved['read_at']}; kept as {saved['readback_id']}"
                if saved
                else "None saved; read the chip first to keep a copy",
            ),
        ]

    def card(self, stored_args: dict[str, Any]) -> Card:
        return board_flash_card(
            sketch=stored_args["sketch"],
            plan=stored_args["plan"],
            device_ref=stored_args["device_ref"],
            saved=stored_args.get("saved_firmware"),
        )

    def working(self, args: dict[str, Any]) -> str:
        return f"Flashing {_sketch_chip(args['sketch'])} to {_board_words(args['device_ref'])[0]}"


class ChipReadTool(_BoardTool):
    """The chip read: the board restarts and nothing is written. No ownership token, ever."""

    raw_name = CHIP_READ
    _what = "chip read"
    _purpose = "chip_read"
    _bound = CHIP_RAW_BOUND_S
    _args = ChipReadArgs
    _stored = ChipReadStored
    _unanswered = (
        "The chip read did not answer. Nothing was written to the board; it may have restarted."
    )
    _unreadable = (
        "The chip read answered nothing readable. Nothing was written to the board; it may "
        "have restarted."
    )
    stored_params: Final = ChipReadStored.model_json_schema()

    def _describe(self) -> ToolDescriptor:
        return ToolDescriptor(
            name=CHIP_READ,
            description=(
                "Find which build of a workspace sketch one USB board runs. Restarts the board "
                "through its bootloader, reads its chip signature and flash, writes nothing, "
                "and compares the flash with builds of the sketch at HEAD and its recent "
                "commits. Needs the sketch, the board profile and the board's device_ref. The "
                "person approves a card first; a Live Bench stream of the board pauses during "
                "the read. A null match is an unknown build: never guess one."
            ),
            params=ChipReadArgs.model_json_schema(),
            returns={"type": "object"},
            timeout_seconds=360,
            requires_confirmation=True,
            consent_summary=(
                "Restart the board and read its chip signature and flash; nothing is written to it."
            ),
            files_errors=True,
        )

    def card(self, stored_args: dict[str, Any]) -> Card:
        board, aside = _board_words(stored_args["device_ref"])
        return Card(
            kind="approval",
            title="Approve: check which firmware the board runs",
            body=(
                f"This restarts {board}{aside}. It reads the chip signature and flash contents. "
                f"Nothing is written. Then it compares them with "
                f"{_sketch_chip(stored_args['sketch'])} at HEAD and its recent commits. A Live "
                "Bench stream of it pauses meanwhile."
            ),
            more=(
                "The board restarts into its bootloader, which answers what chip it is and what "
                "program it holds; Solus keeps that read as the saved firmware."
            ),
            primary="Approve",
            secondary="Skip",
            receipt=f"Read the chip of {board}",
        )

    def working(self, args: dict[str, Any]) -> str:
        return f"Reading the chip of {_board_words(args['device_ref'])[0]}"


class SketchCompileCardTool:
    """`code.arduino_compile` with a card (P5-T14), so a parked compile reaches the Hardware
    slot and SOL continues after it: compiling is its own card, never the edit's or the flash's.
    The descriptor, the complete preview and the call are the bridge tool's own; it touches no
    board, so it is registered with or without a local runner. Never an owned routine."""

    requires_complete_preview = True
    card_resumes = True

    def __init__(self, raw: Tool) -> None:
        if raw.descriptor.name != SKETCH_COMPILE:
            raise ValueError(f"Expected the {SKETCH_COMPILE} bridge capability")
        self._raw = raw

    @property
    def descriptor(self) -> ToolDescriptor:
        return self._raw.descriptor

    async def preview(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        builder = getattr(self._raw, "preview", None)
        if builder is None:
            raise _refuse("A fresh complete compile preview is required.")
        rows: list[dict[str, Any]] = await builder(args)
        return rows

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        return await self._raw.invoke(args)

    def card(self, stored_args: dict[str, Any]) -> Card:
        name, fqbn = _sketch_chip(stored_args["sketch"]), str(stored_args["fqbn"])
        return Card(
            kind="offer",
            title=f"Compile {name} for {_PROFILE_WORDS.get(fqbn, 'its board')}",
            body=(
                f"Builds {name} from the working copy for {chip(fqbn, _FQBN_CHARS)} offline in "
                "a sandbox. Nothing on the board changes."
            ),
            primary="Compile",
            secondary="Not now",
            receipt=f"{name} compiled",
        )

    def working(self, args: dict[str, Any]) -> str:
        return f"Compiling {_sketch_chip(args['sketch'])}"


#: The fork's tools that open a board's serial port, each with its Solus-owned wrapper.
BOARD_WRAPPERS: Final[Mapping[str, type[_BoardTool]]] = {
    wrapper.raw_name: wrapper for wrapper in (BoardFlashTool, ChipReadTool)
}
