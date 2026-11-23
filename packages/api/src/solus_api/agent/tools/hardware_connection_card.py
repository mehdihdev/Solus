"""SOLUSDEV-326 P2-T5 — `hardware.add_connection`: a device nothing was identified on, kept as a
plain connection of a new or existing robot. Moved out of `hardware_cards` (P7-T17) to keep that
module under its size bound; `hardware_cards` re-exports it, and is the module to import it from
(this one imports the shared card machinery from it)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import chip, single_line
from solus_api.agent.tools.hardware_card_words import (
    _clipped,
    _line_row,
    _offer,
    _refusal_of,
    _Written,
)
from solus_api.agent.tools.hardware_cards import (
    ADD_CONNECTION,
    ADD_PARTS,
    _HardwareCard,
    _port_note,
    _robot_line,
    _robot_name,
    _robot_shown,
    _robot_written,
    _stored_target,
    _target_schema,
    _who_sees,
)
from solus_api.agent.tools.hardware_onboarding import DeviceOffer
from solus_api.contracts.action_gate import Card, CardField
from solus_api.core.errors import APIError
from solus_api.hardware.detect import ConfirmIn, ProposalOut
from solus_api.hardware.detection_service import confirm_inspected
from solus_api.hardware.device_memory import device_context
from solus_api.hardware.ssh_host_devices import local_proposal
from solus_api.models import GraphEntity

_ID = {"type": "string", "pattern": "^[0-9a-fA-F-]{36}$"}


class AddConnection(DeviceOffer, _HardwareCard):
    name = ADD_CONNECTION
    description = (
        "Keep a device hardware.inspect_device identified nothing on as a plain connection of a "
        "new robot (target new + name) or an existing one (robot_id). Parks a card."
    )
    params = {
        "type": "object",
        "properties": {"inspection_id": _ID, "target": _target_schema("new", "existing")},
        "required": ["inspection_id", "target"],
        "additionalProperties": False,
    }
    consent = "Keep the shown device as a plain connection"
    stamps = ("shown", "proposal")

    def working(self, args: dict[str, Any]) -> str:
        return "Preparing to keep the device as a connection"

    def stamp(self, args: dict[str, Any]) -> dict[str, Any]:
        proposal = local_proposal(self._inspection(args))
        heard = proposal.driver_id or proposal.rows or proposal.params or proposal.stream
        if heard or proposal.identity is None or proposal.identity.kind.value != "usb_serial":
            raise _refusal_of(
                "Only a USB serial device nothing was identified on is kept as a plain "
                f"connection; {ADD_PARTS} adds what was found."
            )
        target = _stored_target(args["target"])
        return {**args, "target": target, "proposal": proposal.model_dump(mode="json")}

    async def shown(self, session: AsyncSession, args: Mapping[str, Any]) -> dict[str, Any]:
        await self._refuse_held(session, str(args["proposal"]["device_ref"]))
        return {"robot": await _robot_shown(session, self.project_id, args["target"])}

    async def _refuse_held(self, session: AsyncSession, device_ref: str) -> None:
        """409 when other hardware already holds the device: the write would re-bind it to that
        holder, not make the connection this card offers. A holder the member may see is named;
        one they may not is never (docs/api/hardware.md §1a)."""
        context = await device_context(session, self.project_id, [{"device_ref": device_ref}], None)
        holders = context.holders.get(device_ref, ())
        if not holders:
            return
        seen = next((held for held, attrs in holders if not self.scope().hides(attrs)), None)
        holder = await session.get(GraphEntity, seen) if seen is not None else None
        named = (
            "a teammate's hardware that isn't in the graph yet"
            if holder is None
            else single_line(holder.name, 120)
        )
        raise APIError(
            409,
            "conflict",
            f"This device is already connected to {named}. Nothing was added.",
        )

    def rows(self, stored: Mapping[str, Any]) -> list[dict[str, Any]]:
        proposal = ProposalOut.model_validate(stored["proposal"])
        return [
            _line_row("Robot", _robot_line(stored)),
            _line_row("Connection", f"{proposal.device_ref}{_port_note(proposal)}"),
            _line_row("Who sees it", _who_sees(stored)),
        ]

    def card(self, stored: dict[str, Any]) -> Card:
        proposal = ProposalOut.model_validate(stored["proposal"])
        new = stored["target"]["kind"] == "new"
        robot = chip(_robot_name(stored), 60)
        return _offer(
            "Firmware and protocol are unknown",
            f"Keep {chip(proposal.device_ref, 140)} as a plain connection of "
            f"{'a new robot ' if new else ''}{robot}; its raw data shows as it streams."
            + _port_note(proposal),
            "Add as a connection",
            f"{_clipped(proposal.device_ref)} kept as a connection",
            more="Solus keeps only how to reach it; what it is can be named later.",
            field=CardField(label="Robot name", value=_robot_name(stored)) if new else None,
        )

    async def write(self, session: AsyncSession, args: Mapping[str, Any]) -> _Written:
        proposal = ProposalOut.model_validate(args["proposal"])
        body = ConfirmIn.model_validate(
            {
                "target": dict(args["target"]),
                "accepted": [],
                "connection_only": True,
                "start_session": False,
            }
        )
        result = await confirm_inspected(
            session,
            self.local,
            project_id=self.project_id,
            user_id=self.user_id,
            proposal=proposal,
            body=body,
            in_graph=False,
            onboarded_by=self.user_id,
        )
        return _robot_written(result, proposal, None)
