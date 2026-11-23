"""SOLUSDEV-326 FU-E: the "This port is busy" Problem card, authored by Solus alone.

`hardware.inspect_device` that meets a busy port remembers the DeviceBusyError sentence for the
member and device (`remember_busy`) and tells the model to call `hardware.port_busy`. That card's
title and body come only from the remembered sentence, clipped: the model's arguments name a
device and nothing else, so it cannot author the text. Approving it ("Try again") listens again;
a port still busy is remembered afresh and the model parks a fresh card.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any, ClassVar, Final

from solus_api.agent.cards import chip, single_line
from solus_api.agent.tools.hardware_card_words import _line_row, _refusal_of
from solus_api.agent.tools.hardware_host_cards import HostCard, HostRecent, _host_card
from solus_api.agent.tools.hardware_onboarding import _DEVICE_REF
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.contracts.action_gate import Card

BUSY_PORT: Final = "hardware.port_busy"
_TEXT: Final = 300
#: (project, member, device_ref) -> the busy sentence of the last inspection that met a busy port.
BUSY_PORTS = HostRecent()


def remember_busy(project_id: uuid.UUID, user_id: uuid.UUID, device_ref: str, message: str) -> None:
    BUSY_PORTS.put((project_id, user_id, device_ref), single_line(message, _TEXT))


class PortBusy(HostCard):
    name = BUSY_PORT
    working_line = "Checking the busy port"
    description = (
        "Ask the person to free a busy port, after hardware.inspect_device says it is busy "
        "(device_ref as given there). Parks a card in Solus's own words; Try again listens again."
    )
    params: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {"device_ref": _DEVICE_REF},
        "required": ["device_ref"],
        "additionalProperties": False,
    }
    consent = "Listen to the shown port again"

    def _key(self, ref: object) -> tuple[uuid.UUID, uuid.UUID, str]:
        return (self.project_id, self.user_id, str(ref))

    async def plan(self, args: Mapping[str, Any]) -> dict[str, Any]:
        message = BUSY_PORTS.get(self._key(args["device_ref"]))
        if message is None:
            raise _refusal_of(
                "That port was not found busy: call hardware.inspect_device first.",
                ToolErrorCode.NOT_FOUND,
            )
        return {"device_ref": args["device_ref"], "message": message}

    def rows(self, stored: Mapping[str, Any]) -> list[dict[str, Any]]:
        shown = stored["shown"]
        return [_line_row("Problem", shown["message"]), _line_row("Port", shown["device_ref"])]

    def card(self, stored: dict[str, Any]) -> Card:
        shown = stored["shown"]
        return _host_card(
            "problem",
            "This port is busy",
            shown["message"],
            "Try again",
            f"Listened to {chip(shown['device_ref'], 140)} again",
            more="Only one program can have a serial port open at a time.",
        )

    async def run(self, shown: Mapping[str, Any]) -> dict[str, Any]:
        from solus_api.agent.tools.hardware_onboarding import InspectDevice

        key = self._key(shown["device_ref"])
        BUSY_PORTS.drop(key)
        inspector = InspectDevice(self.sessions, self.project_id, self.user_id, self.local)
        try:
            return await inspector.listen({"device_ref": shown["device_ref"]})
        except ToolException:
            if BUSY_PORTS.get(key) is None:
                raise
        return {
            "busy": True,
            "next": f"Still busy: call {BUSY_PORT} again to ask the person again.",
        }
