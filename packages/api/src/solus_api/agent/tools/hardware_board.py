"""SOLUSDEV-326 P9-T4 — SOL's two reads of a board the person designed, each as the requesting
member (docs/api/hardware.md "A board the user designed"). Neither is gated, neither parks a card:

- `hardware.board_pin_map` — a KiCad-designed chip's pins, the nets they sit on and what is on the
  far end, the parts and limits the schematic implies. A pure read.
- `hardware.check_firmware_against_board` — an authorized firmware file against that pin map. It
  may raise `board.firmware_mismatch`, Solus's own observation (a finding, no card).

Schematic and firmware text is untrusted: the service hands it over as single capped lines, and
Solus's own `working` lines carry none of it. Not registered here: P9-T8 registers them.
"""

from __future__ import annotations

import uuid
from typing import Any, Final

from solus_api.agent.tools.hardware_onboarding import (
    _UUID,
    RESULT_BUDGET,
    _encoded_length,
    _HardwareRead,
    _tool_refusal,
)
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.core.errors import APIError
from solus_api.hardware.boards import BoardService, FirmwareSources
from solus_api.hardware.local_sources import LocalHardwareSources, LocalSourceError

PIN_MAP: Final = "hardware.board_pin_map"
CHECK_FIRMWARE: Final = "hardware.check_firmware_against_board"
BOARD_READS: Final = (PIN_MAP, CHECK_FIRMWARE)
_SOURCE_REF: Final = {"type": "string", "pattern": r"^source:[0-9a-f-]{36}$"}
#: The per-board lists a too-wide answer gives up, last first.
_TRIMMED: Final = ("pins", "expected", "limits")
_CHECK_LISTS: Final = ("checked", "unknown", "mismatches")


def _cut_to_budget(value: dict[str, Any], rows: list[dict[str, Any]], keys: tuple[str, ...]) -> Any:
    """`value` with the lists `keys` of each of `rows` halved until it encodes within the
    budget; what was left out is counted in `more_rows`."""
    left_out = 0
    while _encoded_length(value) > RESULT_BUDGET:
        longest = max(
            ((row, key) for row in rows for key in keys if row.get(key)),
            key=lambda pair: len(pair[0][pair[1]]),
            default=None,
        )
        if longest is None:
            break
        row, key = longest
        keep = len(row[key]) // 2
        left_out += len(row[key]) - keep
        row[key] = row[key][:keep]
    return {**value, "more_rows": left_out} if left_out else value


async def _refusing(call: Any) -> Any:
    try:
        return await call
    except APIError as exc:
        raise _tool_refusal(exc) from None


class BoardPinMap(_HardwareRead):
    name = PIN_MAP
    description = (
        "A KiCad-designed chip's pins: each net, what is on its far end, the parts the schematic "
        "implies and its own limits. component_id names one chip; omit it for every chip."
    )
    params = {
        "type": "object",
        "properties": {"component_id": _UUID},
        "additionalProperties": False,
    }

    def working(self, args: dict[str, Any]) -> str:
        return "Reading the board's pin map"

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        wanted = uuid.UUID(args["component_id"]) if "component_id" in args else None
        async with self.sessions() as session:
            boards = BoardService(session, self.project_id, self.user_id, self.visible())
            found = await _refusing(boards.pin_map(wanted))
        return _cut_to_budget(found, found["boards"], _TRIMMED)  # type: ignore[no-any-return]


class CheckFirmwareAgainstBoard(_HardwareRead):
    name = CHECK_FIRMWARE
    description = (
        "Compare an authorized firmware file (source_ref) with a chip's schematic pins, CAN "
        "bitrate and gain. Only what both state is compared. A mismatch is raised as a finding."
    )
    params = {
        "type": "object",
        "properties": {"component_id": _UUID, "source_ref": _SOURCE_REF},
        "required": ["component_id", "source_ref"],
        "additionalProperties": False,
    }
    #: The reader of authorized sources; None is this API's local runner (a test supplies its own).
    sources: FirmwareSources | None = None

    def working(self, args: dict[str, Any]) -> str:
        return "Checking the firmware against the board"

    def _sources(self) -> FirmwareSources:
        if self.sources is not None:
            return self.sources
        try:
            return LocalHardwareSources.for_local_runner(self.local)
        except LocalSourceError:
            raise ToolException(
                "The local hardware runner is unavailable.", code=ToolErrorCode.UNAVAILABLE
            ) from None

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        sources = self._sources()
        async with self.sessions() as session:
            boards = BoardService(session, self.project_id, self.user_id, self.visible())
            check = await _refusing(
                boards.firmware_check(uuid.UUID(args["component_id"]), args["source_ref"], sources)
            )
        value = {"component_id": args["component_id"], **check}
        return _cut_to_budget(value, [value], _CHECK_LISTS)  # type: ignore[no-any-return]


__all__ = ["BOARD_READS", "CHECK_FIRMWARE", "PIN_MAP", "BoardPinMap", "CheckFirmwareAgainstBoard"]
