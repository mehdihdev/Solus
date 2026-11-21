"""SOLUSDEV-326 P5 — `hardware.add_parts` on a lone part's own device: the part follows what
its board streams now (docs/api/hardware.md "SOL's hardware tools"). What `AddParts` stamps,
previews, offers and writes on that path; every other add stays in `hardware_cards`.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any, Final

from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import chip
from solus_api.agent.tools.hardware_card_words import (
    _ONLY_YOU,
    _YOUR_TEAM,
    _chips,
    _clipped,
    _counted,
    _line_row,
    _offer,
    _uuid,
    _Written,
)
from solus_api.contracts.action_gate import Card
from solus_api.graph.read_scope import IN_GRAPH
from solus_api.hardware.detect import ProposalOut
from solus_api.hardware.detection_service import ReplaceableBoard, update_inspected_board
from solus_api.hardware.sketch_sources import print_order_sketch
from solus_api.hardware.store import hardware_entity
from solus_api.services.physical_robots import GraphChangeCounts

_KEEPS_DRIVER: Final = (
    "A Live Bench session already streaming this part keeps its old driver until you stop it "
    "and reopen it."
)


def _replaces(board: ReplaceableBoard) -> dict[str, Any]:
    """What the card shows of the part it would update, stamped beside the stored call."""
    return {
        "part_id": str(board.part.id),
        "name": board.part.name,
        "channels_before": board.channels,
        "driver_before": board.driver,
        "version": board.version,
        "in_graph": board.part.attrs.get(IN_GRAPH) is not False,
    }


def _driver_line(driver: Mapping[str, Any] | None) -> str:
    """A brain's driver and its parameters as one preview value."""
    if driver is None:
        return "none"
    params = ", ".join(f"{key}={value}" for key, value in sorted(driver["params"].items()))
    return f"{driver['driver_id']} ({params})" if params else str(driver["driver_id"])


def _update_rows(
    replaces: Mapping[str, Any], proposal: ProposalOut, device: str, channels: list[str]
) -> list[dict[str, Any]]:
    return [
        _line_row("Part", f"{replaces['name']} (updated in place)"),
        _line_row("Device", device),
        _line_row("Channels", ", ".join(channels), ", ".join(replaces["channels_before"])),
        _line_row(
            "Driver",
            _driver_line({"driver_id": proposal.driver_id, "params": proposal.params}),
            _driver_line(replaces.get("driver_before")),
        ),
        _line_row("Who sees it", _YOUR_TEAM if replaces["in_graph"] else _ONLY_YOU),
    ]


def _update_card(replaces: Mapping[str, Any], proposal: ProposalOut, channels: list[str]) -> Card:
    """The offer to make a lone part follow what its own board streams now."""
    part, before = _clipped(replaces["name"]), list(replaces["channels_before"])
    sketch = print_order_sketch(proposal, channels)
    why = f" Same order as {chip(sketch[0], 60)}." if sketch is not None else ""
    return _offer(
        f"Update {part} to what it streams now",
        f"{chip(proposal.device_ref, 140)} now streams {_counted(len(channels), 'channel')}: "
        f"{_chips(channels)} (was {len(before)}: {_chips(before)}).{why}",
        "Update",
        f"{part} updated",
        more=_KEEPS_DRIVER,
    )


async def _write_update(
    session: AsyncSession,
    local: Any,
    *,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    replaces: Mapping[str, Any],
    proposal: ProposalOut,
    channels: list[str],
) -> _Written:
    """The part the card named, at the config version it showed (the preview just re-read
    both; a save in between is 409)."""
    part = await hardware_entity(session, project_id, _uuid(replaces["part_id"]))
    entry = await update_inspected_board(
        session,
        local,
        project_id=project_id,
        user_id=user_id,
        part=part,
        proposal=proposal,
        channels=channels,
        expected_version=int(replaces["version"]),
    )
    updated = {
        "entity_id": str(part.id),
        "entry_id": str(entry.id),
        "version": entry.config_version,
    }
    return _Written(
        value={
            "part_id": str(part.id),
            "part": part.name,
            "device_ref": proposal.device_ref,
            "in_graph": bool(replaces["in_graph"]),
            "updated": True,
        },
        counts=GraphChangeCounts(entities_updated=1),
        events=(("hardware.config_updated", updated),),
    )
