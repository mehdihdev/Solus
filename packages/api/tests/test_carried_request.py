"""A short reply about a half-built board keeps the board's model (SOLUSDEV-341)."""

import pytest
from solus_api.agent.carried_request import request_to_estimate

BOARD = (
    "Create a BME280 breakout board with I2C pull-ups and decoupling on a 400 kHz bus, draw the "
    "schematic and a routed two-layer board, and fix whatever the simulation shows is wrong."
)


def tool(name: str) -> tuple[str, str, object]:
    return ("tool", "", {"call": {"tool": name}, "result": {}})


ASKED = ("user", BOARD, None)
DREW = tool("kicad.add_symbol")
REPLY = ("assistant", "Half done.", None)


@pytest.mark.parametrize("message", ["Continue", 'Chose "Use 1.0 kΩ"'])
def test_a_short_reply_is_as_hard_as_the_board_it_carries_on(message: str) -> None:
    assert request_to_estimate(message, [ASKED, DREW, REPLY]) == BOARD


def test_replies_in_a_row_reach_back_to_the_request() -> None:
    prior = [ASKED, DREW, REPLY, ("user", "Continue", None), DREW, REPLY]
    assert request_to_estimate("Continue", prior) == BOARD


@pytest.mark.parametrize(
    "prior",
    [
        [],
        [ASKED, REPLY],  # nothing was drawn
        [ASKED, tool("search_graph"), REPLY],
        [ASKED, DREW, REPLY, ("user", "hi", None), REPLY],  # the talk moved on
        [ASKED, ("tool", "", None), ("tool", "", {"call": "x"}), REPLY],
    ],
)
def test_any_other_short_message_stands_alone(prior: list[tuple[str, str, object]]) -> None:
    assert request_to_estimate("Continue", prior) == "Continue"


def test_a_message_that_is_not_trivial_stands_alone() -> None:
    message = "why is my SLAM drifting when the robot turns"
    assert request_to_estimate(message, [ASKED, DREW, REPLY]) == message
