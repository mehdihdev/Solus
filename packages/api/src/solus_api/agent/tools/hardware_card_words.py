"""The words SOL's hardware cards share (`hardware_cards`, `hardware_graph_cards`,
`hardware_update_card`): one preview row, a name chip, the offer card cut to its bounds, and
what a write answers. A leaf: it reads nothing and imports no card tool.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final

from solus_api.agent.cards import chip, fitted, single_line
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.contracts.action_gate import Card, CardField
from solus_api.core.errors import APIError
from solus_api.services.physical_robots import GraphChangeCounts

_ONLY_YOU: Final = "Only you, in your hardware connections"
_YOUR_TEAM: Final = "Your team, in the workspace graph"
_KEPT_OUT: Final = (
    "It stays in your hardware connections, seen only by you, until you add it to the "
    "workspace graph."
)
_ON_ROBOT: Final = "Parts on a robot are seen by whoever sees the robot."


def _line_row(label: object, after: object, before: object = None) -> dict[str, Any]:
    """One complete preview row: each text one printable line, capped."""

    def line(value: object) -> str | None:
        return None if value is None else single_line(value, 400) or "-"

    return {"label": single_line(label, 120) or "-", "before": line(before), "after": line(after)}


def _clipped(value: object) -> str:
    return single_line(value, 60)


def _counted(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _chips(names: Sequence[str], shown: int = 3) -> str:
    """Up to `shown` names, each one code chip, then how many more."""
    listed = ", ".join(chip(name, 40) for name in names[:shown])
    rest = len(names) - shown
    return f"{listed} and {rest} more" if rest > 0 else listed


def _offer(
    title: str,
    body: str,
    primary: str,
    receipt: str,
    *,
    more: str,
    field: CardField | None = None,
) -> Card:
    # Cut to the contract's bounds: a card that failed them would park its call with no card.
    return Card(
        **fitted(
            {
                "kind": "offer",
                "title": title,
                "body": body,
                "more": more,
                "field": field,
                "primary": primary,
                "secondary": "Not now",
                "receipt": single_line(receipt, 160),
            }
        )
    )


def _refusal_of(message: str, code: ToolErrorCode = ToolErrorCode.INVALID_ARGS) -> ToolException:
    return ToolException(message, code=code)


def _stored_name(value: object) -> str:
    """A name as the hardware writers store it: one line, each run of whitespace one space."""
    return " ".join(str(value).split())


def _uuid(value: object) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise APIError(422, "validation_error", f"Not an id: {single_line(value, 40)}") from None


@dataclass(frozen=True)
class _Written:
    """What a write answers, and what follows its commit: the data events and one fan-out."""

    value: dict[str, Any]
    counts: GraphChangeCounts | None = None
    events: tuple[tuple[str, dict[str, Any]], ...] = ()
