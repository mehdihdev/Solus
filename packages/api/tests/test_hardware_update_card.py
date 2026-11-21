"""`agent/tools/hardware_update_card`: the words of add_parts' lone-board Update path. The path
itself is driven end to end in test_hardware_cards.py (a reflashed lone board)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

from solus_api.agent.tools.hardware_update_card import _driver_line, _update_rows
from solus_api.hardware.detect import ProposalOut

_REPLACES: dict[str, Any] = {
    "name": "Nano",
    "channels_before": ["a"],
    "driver_before": None,
    "in_graph": False,
}


def test_a_driver_is_one_line_with_its_params_sorted() -> None:
    assert _driver_line(None) == "none"
    assert _driver_line({"driver_id": "line", "params": {}}) == "line"
    assert _driver_line({"driver_id": "line", "params": {"b": 2, "a": 1}}) == "line (a=1, b=2)"


def test_the_update_rows_show_what_was_and_what_will_be() -> None:
    proposal = cast(ProposalOut, SimpleNamespace(driver_id="line", params={"baud": 9600}))
    rows = _update_rows(_REPLACES, proposal, "usb:1", ["a", "b"])
    assert [(row["label"], row["before"], row["after"]) for row in rows] == [
        ("Part", None, "Nano (updated in place)"),
        ("Device", None, "usb:1"),
        ("Channels", "a", "a, b"),
        ("Driver", "none", "line (baud=9600)"),
        ("Who sees it", None, "Only you, in your hardware connections"),
    ]
    team = _update_rows({**_REPLACES, "in_graph": True}, proposal, "usb:1", ["a"])
    assert team[-1]["after"] == "Your team, in the workspace graph"
