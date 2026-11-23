"""SOLUSDEV-326 P9-T5 — `hardware.add_board`: a KiCad-designed chip as a board, behind its card.

Modelled on the P2 cards (`hardware_cards`): `stored_args` stamps beside the model's arguments what
the card shows (`shown`: the source's sync time, the chip, the planned parts and limits, read now as
the member), the preview re-reads it and refuses once it no longer holds, and approval runs the
stored call (`board_writes.add_board`) as the member. Never auto-run: it is gated statically
(`requires_confirmation`), refused in Guide mode by the mode dispatch like every card, and on no
auto-run list. With `inspection_id` (an inspection whose `board_match` names this chip, card #13)
approval also binds the inspected device to the board's brain, and "Not now" dismisses that device.
Not registered here: P9-T8 registers it.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import chip
from solus_api.agent.confirmations import _canonical
from solus_api.agent.tools.hardware_card_words import (
    _KEPT_OUT,
    _clipped,
    _line_row,
    _offer,
    _refusal_of,
    _uuid,
    _Written,
)
from solus_api.agent.tools.hardware_cards import CHANGED, _HardwareCard
from solus_api.agent.tools.hardware_onboarding import DeviceOffer
from solus_api.contracts.action_gate import Card
from solus_api.core.errors import APIError
from solus_api.hardware import board_design as bd
from solus_api.hardware.board_writes import ALREADY, add_board, existing_board, loaded_design
from solus_api.hardware.boards import plan_of
from solus_api.hardware.detect import ProposalOut
from solus_api.models import Source
from solus_api.services.physical_robots import GraphChangeCounts
from solus_api.services.solus_graph import lock_project

ADD_BOARD: Final = "hardware.add_board"
MISMATCH: Final = "That device does not match {}'s chip."
_ID: Final = {"type": "string", "pattern": "^[0-9a-fA-F-]{36}$"}


def _limit_line(limit: Mapping[str, Any]) -> str:
    return f"{limit['quantity']} {limit['value']:g} {limit['unit']}"


class AddBoard(DeviceOffer, _HardwareCard):
    name = ADD_BOARD
    description = (
        "Add a KiCad-designed chip (component_id) as a board: its planned parts and the limits "
        "from its schematic. inspection_id also binds the device whose board_match named it. "
        "Parks a card."
    )
    params = {
        "type": "object",
        "properties": {"component_id": _ID, "inspection_id": _ID},
        "required": ["component_id"],
        "additionalProperties": False,
    }
    consent = "Add the shown board and its planned parts to your hardware"
    optional_stamps = ("proposal", "board_match")

    def working(self, args: dict[str, Any]) -> str:
        return "Preparing the board to add"

    def stamp(self, args: dict[str, Any]) -> dict[str, Any]:
        stored: dict[str, Any] = {"component_id": str(_uuid(args["component_id"]))}
        if "inspection_id" not in args:
            return stored
        found = self._inspection(args)
        match = getattr(found, "board_match", None)
        return {
            **stored,
            "inspection_id": args["inspection_id"],
            "proposal": found.proposal.model_dump(mode="json"),
            "board_match": (
                {**match, "candidates": found.board_candidates}
                if isinstance(match, Mapping)
                else None
            ),
        }

    async def shown(self, session: AsyncSession, args: Mapping[str, Any]) -> dict[str, Any]:
        component = uuid.UUID(args["component_id"])
        found = await loaded_design(
            session, self.project_id, self.user_id, self.visible(), component
        )
        if "proposal" in args:
            match = args.get("board_match")
            if not isinstance(match, Mapping) or str(match.get("component_id")) != str(component):
                raise APIError(409, "conflict", MISMATCH.format(found.project_name))
        elif await existing_board(session, self.visible(), component) is not None:
            raise APIError(409, "conflict", ALREADY.format(found.project_name))
        roles, limits = await plan_of(found)
        synced = (
            await session.scalar(select(Source.last_synced_at).where(Source.id == found.source_id))
            if found.source_id
            else None
        )
        return {
            "project": found.project_name,
            "refdes": bd.schematic_line(found.mcu.name),
            "chip": bd.schematic_line(found.mcu.attrs.get("value", "")),
            "source": {
                "id": str(found.source_id),
                "synced_at": synced.isoformat() if synced else None,
            },
            "expected": [{"role": r["role"], "components": r["components"]} for r in roles],
            "limits": [dict(x) for x in limits],
        }

    def rows(self, stored: Mapping[str, Any]) -> list[dict[str, Any]]:
        shown = stored["shown"]
        limits = ", ".join(_limit_line(x) for x in shown["limits"]) or "none in the design"
        roles = ", ".join(x["role"] for x in shown["expected"]) or "none"
        device = []
        if "proposal" in stored:
            proposal = ProposalOut.model_validate(stored["proposal"])
            device = [_line_row("Device", proposal.headline or proposal.device_ref)]
        return [
            _line_row("Board", shown["project"]),
            _line_row("Chip", f"{shown['refdes']} {shown['chip']}"),
            _line_row("Expected parts", f"{len(shown['expected'])}: {roles}"),
            _line_row("Limits", limits),
            *device,
        ]

    def card(self, stored: dict[str, Any]) -> Card:
        shown = stored["shown"]
        project, refdes = shown["project"], chip(shown["refdes"], 40)
        if "proposal" in stored:
            family = (stored.get("board_match") or {}).get("family")
            lead = f"A {chip(family, 24)} board" if family else "A board of this chip family"
            return _offer(
                f"This is your {_clipped(project)} board",
                f"{lead} is plugged in, and this design uses one: {refdes} in your KiCad "
                "schematic. I already know its pins and the parts on it.",
                "Add",
                f"{_clipped(project)} added",
                more=_KEPT_OUT,
            )
        return _offer(
            f"Add {_clipped(project)} as a board",
            f"{refdes} is a {chip(shown['chip'], 60)}, a programmable chip. Adding it shows its "
            "pins, the parts on it and the limits from your schematic.",
            "Add",
            f"{_clipped(project)} added",
            more=_KEPT_OUT,
        )

    async def write(self, session: AsyncSession, args: Mapping[str, Any]) -> _Written:
        await lock_project(session, self.project_id)
        if await self.shown(session, args) != args["shown"]:  # as it stands now, under the lock
            raise _refusal_of(CHANGED)
        device = ProposalOut.model_validate(args["proposal"]) if "proposal" in args else None
        match = args.get("board_match") or {}
        added = await add_board(
            session,
            project_id=self.project_id,
            user_id=self.user_id,
            visible=self.visible(),
            component_id=uuid.UUID(args["component_id"]),
            device=device,
            candidates=int(match.get("candidates", 1)),
            key=uuid.uuid5(self.project_id, f"{self.user_id}:{ADD_BOARD}:{_canonical(args)}"),
        )
        changed = added.entities_created or added.relations_created
        counts = GraphChangeCounts(
            entities_created=added.entities_created, relations_created=added.relations_created
        )
        return _Written(value=added.value, counts=counts if changed else None, events=added.events)


__all__ = ["ADD_BOARD", "AddBoard"]
