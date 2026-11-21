"""`agent/tools/hardware_card_words`: the words the hardware cards share."""

from __future__ import annotations

import uuid

import pytest
from solus_api.agent.cards import chip
from solus_api.agent.tools.hardware_card_words import (
    _chips,
    _counted,
    _line_row,
    _offer,
    _stored_name,
    _uuid,
)
from solus_api.core.errors import APIError


def test_a_count_a_chip_list_and_a_row_read_as_one_line() -> None:
    assert (_counted(1, "part"), _counted(2, "part")) == ("1 part", "2 parts")
    assert _chips(["a", "b", "c"], 2) == f"{chip('a', 40)}, {chip('b', 40)} and 1 more"
    assert _line_row("Part", "x") == {"label": "Part", "before": None, "after": "x"}
    assert _line_row("", "", "was") == {"label": "-", "before": "was", "after": "-"}
    assert _stored_name("  my \n robot ") == "my robot"


def test_an_offer_is_cut_to_the_contract_and_a_bad_id_is_refused() -> None:
    card = _offer("t" * 500, "b" * 5000, "Add", "r" * 500, more="m")
    assert card.kind == "offer" and card.secondary == "Not now" and len(card.receipt or "") <= 160
    known = uuid.uuid4()
    assert _uuid(str(known)) == known
    with pytest.raises(APIError):
        _uuid("/dev/ttyUSB0")
