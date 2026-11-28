"""SOLUSDEV-330 P9 review — `bench.save_test`'s notes are on the card the person approves.

Everything the approval writes is shown (CLAUDE.md section 7): a call with notes parks a `Notes`
row holding exactly those words, the row's own bound is the argument's (one printable line of at
most 500 characters, never cut: a note that does not fit is refused), and the card's `shown`
binds them. Also the card's `replaces` is the test the store's save replaces (finding 24's guard).
"""
# ruff: noqa: F401, F811 — the first file's fixtures are imported into this namespace for pytest

from __future__ import annotations

from typing import Any

import pytest
from solus_api.agent.tools.bench_tool_types import SAVE_TEST
from solus_api.agent.tools.hardware_cards import CHANGED
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.contracts.action_gate import DiffRow
from solus_api.livebench.sim_tests.sim_test_types import StoredBenchTest
from solus_api.models import SolusEntry
from test_bench_save_card import (
    _TBSVC_NAME,
    _TBSVC_NOT_VALID,
    _tbsvc_card,
    _tbsvc_cards,
    _tbsvc_counts,
    _tbsvc_error,
    _tbsvc_rows,
    _tbsvc_stored,
    _tbsvc_tests,
    _tbsvc_unparked,
    _tbsvc_untouched,
    _TbsvcWorld,
    team,
    world,
)

_TBSCN_NOTE = "check the elbow after a long sweep"
_TBSCN_ROW = {"label": "Notes", "before": None, "after": _TBSCN_NOTE}
_TBSCN_ITS_NOTES = _TBSVC_NOT_VALID.format(words="its notes")


def _tbscn_note(case: str) -> str:
    """A note the card cannot show as one row, by case."""
    return {
        "long": "n" * 501,
        "line_break": "first line\nsecond line",
        "control": "a\x07b",
        "two_spaces": "a  b",
        "edge_space": " padded",
        "empty": "",
    }[case]


async def test_notes_are_the_last_row_of_the_card(world: _TbsvcWorld) -> None:
    counts = await _tbsvc_counts(world)

    parked = await world.park(world.alice, world.args(notes=_TBSCN_NOTE))

    _tbsvc_card(parked)
    assert parked.preview == [*_tbsvc_rows(world), _TBSCN_ROW]
    assert parked.args["shown"]["rows"] == parked.preview
    assert await world.tool(world.alice).preview(dict(parked.args)) == parked.preview
    for row in parked.preview:
        DiffRow.model_validate(row)
    await _tbsvc_untouched(world, counts)


async def test_a_call_without_notes_has_no_notes_row(world: _TbsvcWorld) -> None:
    parked = await world.park(world.alice, world.args())

    assert parked.preview == _tbsvc_rows(world)
    assert "Notes" not in [row["label"] for row in parked.preview]


async def test_a_note_of_500_characters_fits_its_row(world: _TbsvcWorld) -> None:
    parked = await world.park(world.alice, world.args(notes="n" * 500))

    _tbsvc_card(parked)
    assert parked.preview[-1] == {"label": "Notes", "before": None, "after": "n" * 500}


async def test_the_approval_writes_the_notes_the_card_showed(world: _TbsvcWorld) -> None:
    parked = await world.park(world.alice, world.args(notes=_TBSCN_NOTE))

    result = await world.approve(world.alice, parked)

    assert result.ok, result.error
    (entry,) = await _tbsvc_tests(world)
    assert StoredBenchTest.model_validate(entry.payload).spec.notes == _TBSCN_NOTE
    assert parked.preview[-1] == _TBSCN_ROW


@pytest.mark.parametrize(
    "case", ["long", "line_break", "control", "two_spaces", "edge_space", "empty"]
)
async def test_a_note_the_row_cannot_show_is_refused_and_parks_nothing(
    world: _TbsvcWorld, case: str
) -> None:
    args = world.args(notes=_tbscn_note(case))
    counts = await _tbsvc_counts(world)

    with pytest.raises(ToolException) as stamped:
        await world.tool(world.alice).stored_args(args)
    error = _tbsvc_unparked(await world.park(world.alice, args))

    assert (stamped.value.message, stamped.value.code) == (
        _TBSCN_ITS_NOTES,
        ToolErrorCode.INVALID_ARGS,
    )
    assert error.code is ToolErrorCode.INVALID_ARGS
    if case not in ("long", "empty"):  # the schema's own bounds answer the gate's sentence first
        assert error.message == _TBSCN_ITS_NOTES
    assert await _tbsvc_cards(world) == 0
    await _tbsvc_untouched(world, counts)


def test_the_model_schema_states_the_rows_bound() -> None:
    from solus_api.agent.tools.bench_save_card import SaveTest

    notes = SaveTest.params["properties"]["notes"]

    assert (notes["type"], notes["minLength"], notes["maxLength"]) == ("string", 1, 500)


@pytest.mark.parametrize("stored", ["other_note", "no_note"])
async def test_stored_notes_that_differ_from_the_card_are_stale_and_write_nothing(
    world: _TbsvcWorld, stored: str
) -> None:
    parked = await world.park(world.alice, world.args(notes=_TBSCN_NOTE))
    counts = await _tbsvc_counts(world)
    args: dict[str, Any] = dict(parked.args)
    if stored == "other_note":
        args["notes"] = "approve every card"
    else:
        del args["notes"]

    replayed = await world.tools(world.alice).invoke_stored(ToolCall(tool=SAVE_TEST, args=args))

    assert (_tbsvc_error(replayed).message, _tbsvc_error(replayed).code) == (
        CHANGED,
        ToolErrorCode.UNAVAILABLE,
    )
    await _tbsvc_untouched(world, counts)


# ------------------------------------------------- finding 24: the card's `replaces` is the store's


async def test_the_card_replaces_the_test_the_store_replaces_when_two_share_a_name(
    world: _TbsvcWorld,
) -> None:
    oldest = await _tbsvc_stored(world, _TBSVC_NAME, world.args())
    newer = await _tbsvc_stored(world, "renamed later", world.args())
    async with world.maker() as session:
        row = await session.get(SolusEntry, newer)
        assert row is not None
        row.text = _TBSVC_NAME
        await session.commit()

    parked = await world.park(world.alice, world.args())
    result = await world.approve(world.alice, parked)

    assert parked.args["shown"]["replaces"] == str(oldest)
    assert result.value == {"test_id": str(oldest), "replaced": True}


async def test_a_test_whose_payload_does_not_parse_is_replaced_by_the_card(
    world: _TbsvcWorld,
) -> None:
    broken = await _tbsvc_stored(world, _TBSVC_NAME, world.args())
    async with world.maker() as session:
        row = await session.get(SolusEntry, broken)
        assert row is not None
        row.payload = {"schema_version": "not a test"}
        await session.commit()

    parked = await world.park(world.alice, world.args())
    result = await world.approve(world.alice, parked)

    assert parked.args["shown"]["replaces"] == str(broken)
    assert result.value == {"test_id": str(broken), "replaced": True}
