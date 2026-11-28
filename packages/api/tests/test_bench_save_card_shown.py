"""SOLUSDEV-330 P9 review round 2 — `bench.save_test` stores exactly the text its card shows.

The gate redacts every row of a complete-preview card, and a row's text is one line with runs of
spaces collapsed. So a name or notes the redactor would change, or a name whose one-line form is
not itself, would be shown one way and stored another: the card refuses them with its fixed
sentence and parks nothing, at the call AND on the stored arguments an approval replays.
"""
# ruff: noqa: F401, F811 — the first file's fixtures are imported into this namespace for pytest

from __future__ import annotations

from typing import Any

import pytest
from solus_api.agent.confirmations import ParkedCall
from solus_api.agent.tools import bench_save_card
from solus_api.agent.tools.bench_tool_types import SAVE_TEST
from solus_api.agent.tools.hardware_cards import CHANGED
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from test_bench_save_card import (
    _TBSVC_NOT_VALID,
    _tbsvc_cards,
    _tbsvc_counts,
    _tbsvc_error,
    _tbsvc_stored,
    _tbsvc_tests,
    _tbsvc_unparked,
    _tbsvc_untouched,
    _TbsvcWorld,
    team,
    world,
)

_TK2_HASH = "Regression for commit 3f9a2c1b7e4d5a6b8c9d0e1f2a3b4c5d6e7f8a9b"
_TK2_KEY = "staging uses api_key=sk-live-abc123 for the sim"
_TK2_WORDS = {"name": "its name", "notes": "its notes"}


def _tk2_args(world: _TbsvcWorld, field: str, value: str) -> dict[str, Any]:
    return world.args(**{field: value})


async def _tk2_refused(world: _TbsvcWorld, args: dict[str, Any], words: str) -> None:
    """Refused in the closed sentence at the call and by the gate; nothing parked or written."""
    counts = await _tbsvc_counts(world)
    sentence = _TBSVC_NOT_VALID.format(words=words)

    with pytest.raises(ToolException) as stamped:
        await world.tool(world.alice).stored_args(args)
    error = _tbsvc_unparked(await world.park(world.alice, args))

    assert (stamped.value.message, stamped.value.code) == (sentence, ToolErrorCode.INVALID_ARGS)
    assert (error.message, error.code) == (sentence, ToolErrorCode.INVALID_ARGS)
    assert await _tbsvc_cards(world) == 0
    await _tbsvc_untouched(world, counts)


# ---------------------------------------------- finding 1: nothing the redactor would change


@pytest.mark.parametrize("value", [_TK2_HASH, _TK2_KEY], ids=["entropic", "assignment"])
@pytest.mark.parametrize("field", ["notes", "name"])
async def test_text_the_redactor_would_change_is_refused_and_parks_nothing(
    world: _TbsvcWorld, field: str, value: str
) -> None:
    await _tk2_refused(world, _tk2_args(world, field, value), _TK2_WORDS[field])


_TK2_STORED = pytest.mark.parametrize(
    ("field", "value"),
    [
        ("notes", _TK2_HASH),
        ("notes", _TK2_KEY),
        ("name", _TK2_HASH),
        ("name", _TK2_KEY),
        ("name", "elbow  sweep"),
    ],
    ids=["notes-entropic", "notes-assignment", "name-entropic", "name-assignment", "name-run"],
)


async def _tk2_parked_unchecked(
    world: _TbsvcWorld, monkeypatch: pytest.MonkeyPatch, field: str, value: str
) -> ParkedCall:
    """A card parked as if the check did not exist (one parked before it): its STORED args carry
    text the card showed otherwise."""
    with monkeypatch.context() as patched:
        patched.setattr(bench_save_card, "_bsc_as_shown", lambda _: True, raising=False)
        parked = await world.park(world.alice, _tk2_args(world, field, value))
    assert parked.args[field] == value
    return parked


@_TK2_STORED
async def test_approving_a_stored_call_holding_text_not_shown_as_is_writes_nothing(
    world: _TbsvcWorld, monkeypatch: pytest.MonkeyPatch, field: str, value: str
) -> None:
    parked = await _tk2_parked_unchecked(world, monkeypatch, field, value)
    counts = await _tbsvc_counts(world)

    result = await world.approve(world.alice, parked)

    # The gate plans the card again from the stored args first, and the card refuses them.
    words = _TBSVC_NOT_VALID.format(words=_TK2_WORDS[field])
    assert _tbsvc_error(result).message == f"{words} Nothing was applied."
    await _tbsvc_untouched(world, counts)


@_TK2_STORED
async def test_replaying_the_stored_args_past_the_gate_writes_nothing(
    world: _TbsvcWorld, monkeypatch: pytest.MonkeyPatch, field: str, value: str
) -> None:
    parked = await _tk2_parked_unchecked(world, monkeypatch, field, value)
    counts = await _tbsvc_counts(world)
    call = ToolCall(tool=SAVE_TEST, args=dict(parked.args))

    replayed = await world.tools(world.alice).invoke_stored(call)

    assert (_tbsvc_error(replayed).message, _tbsvc_error(replayed).code) == (
        CHANGED,
        ToolErrorCode.UNAVAILABLE,
    )
    await _tbsvc_untouched(world, counts)


async def test_plain_words_that_redaction_leaves_alone_still_park_and_save(
    world: _TbsvcWorld,
) -> None:
    args = world.args(name="elbow key sweep", notes="the api key lives in the vault, not here")

    parked = await world.park(world.alice, args)
    result = await world.approve(world.alice, parked)

    assert result.ok, result.error
    (entry,) = await _tbsvc_tests(world)
    assert entry.text == "elbow key sweep"


# ------------------------------------------------- finding 9: a name is shown as it is stored


@pytest.mark.parametrize("name", ["a  b", "elbow   sweep"])
async def test_a_name_with_a_run_of_spaces_is_refused_and_parks_nothing(
    world: _TbsvcWorld, name: str
) -> None:
    await _tk2_refused(world, world.args(name=name), "its name")


async def test_a_run_of_spaces_beside_a_stored_test_of_the_one_space_name_is_refused_too(
    world: _TbsvcWorld,
) -> None:
    """The space-run rule holds also beside a stored `elbow sweep`: no second test is parked
    under a name that would show as the stored one. (The rule is that a row shows exactly what
    is stored; names of other scripts that look alike are not refused.)"""
    stored = await _tbsvc_stored(world, "elbow sweep", world.args())

    error = _tbsvc_unparked(await world.park(world.alice, world.args(name="elbow  sweep")))

    assert (error.message, error.code) == (
        _TBSVC_NOT_VALID.format(words="its name"),
        ToolErrorCode.INVALID_ARGS,
    )
    assert [entry.id for entry in await _tbsvc_tests(world)] == [stored]
    assert await _tbsvc_cards(world) == 0


# ------------------------------- P9 round 3 finding 1: no character that draws as blank, NFC only

_TK3_BLANKS = {
    "nbsp": " ",
    "en-space": " ",
    "ideographic-space": "　",
    "braille-blank": "⠀",
    "hangul-filler": "ㅤ",
    "halfwidth-hangul-filler": "ﾠ",
    "hangul-choseong-filler": "ᅟ",
    "hangul-jungseong-filler": "ᅠ",
}


@pytest.mark.parametrize("field", ["name", "notes"])
@pytest.mark.parametrize("blank", list(_TK3_BLANKS.values()), ids=list(_TK3_BLANKS))
async def test_a_character_that_draws_as_blank_but_is_not_a_space_is_refused(
    world: _TbsvcWorld, field: str, blank: str
) -> None:
    await _tk2_refused(world, _tk2_args(world, field, f"elbow{blank}sweep"), _TK2_WORDS[field])


@pytest.mark.parametrize("field", ["name", "notes"])
async def test_a_text_not_in_composed_form_is_refused(world: _TbsvcWorld, field: str) -> None:
    decomposed = "café sweep"  # NFD: shown as the stored NFC "café sweep" would be
    await _tk2_refused(world, _tk2_args(world, field, decomposed), _TK2_WORDS[field])


async def test_a_composed_accented_name_still_parks_and_saves(world: _TbsvcWorld) -> None:
    parked = await world.park(world.alice, world.args(name="café sweep"))
    result = await world.approve(world.alice, parked)

    assert result.ok, result.error
    (entry,) = await _tbsvc_tests(world)
    assert entry.text == "café sweep"
