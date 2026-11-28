"""SOLUSDEV-330 P1 fixes: the `bench.set_baseline` card names every baseline it replaces
(agent/tools/bench_baseline_card.py, docs/api/bench-tools.md §8, decision 19).

A subject has one baseline by the service's own rule, so more than one is a record written by
hand. The card still names the whole action: each replaced baseline is a stored preview row,
never "and N more"; more than one card names is refused and parks nothing.
"""

from __future__ import annotations

import json
import re

from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.graph import kinds
from sqlalchemy.ext.asyncio import AsyncSession
from test_baseline_setting import _bls_entity, _bls_part_subject
from test_bench_baseline_card import (
    _BBC_TWO,
    _bbc_arm,
    _bbc_card,
    _bbc_cards,
    _bbc_many,
    _bbc_marked,
    _bbc_ok,
    _bbc_unparked,
    _BbcRig,
)
from test_bench_baseline_card import bbc as bbc
from test_run_subject import _hide


async def test_every_replaced_baseline_is_named_on_the_card(bbc: _BbcRig, db: AsyncSession) -> None:
    part = await _bls_entity(db, bbc.project, "lone board", kinds.PART)
    subject = _bls_part_subject(part.id)
    older = {
        name: (await bbc.recorded(db, subject, {}, name=name, marked=True)).id
        for name in ("first", "second", "third")
    }
    run = await bbc.recorded(db, subject, {part.id: ("usb:LONE", _BBC_TWO)}, name="Morning")

    parked = await bbc.park(bbc.alice, {"run_id": str(run.id)})

    body = _bbc_card(parked).body
    assert re.search(r"and \d+ more", body) is None
    assert "with 2 measured bands. It replaces 3 earlier baselines, each listed below." in body
    rows = [row for row in parked.preview if row["label"].startswith("replaced baseline · ")]
    assert sorted(row["label"] for row in rows) == [
        f"replaced baseline · {name}" for name in ("first", "second", "third")
    ]
    assert {(row["before"], row["after"]) for row in rows} == {("baseline", "not baseline")}
    value = _bbc_ok(await bbc.approve(bbc.alice, parked))
    assert sorted(value["replaced"]) == sorted(str(run_id) for run_id in older.values())
    assert [await _bbc_marked(db, run_id) for run_id in older.values()] == [False] * 3


async def test_a_replaced_baseline_hidden_from_the_member_is_unmarked_and_never_named(
    bbc: _BbcRig, db: AsyncSession
) -> None:
    """One baseline per subject is the invariant, so the earlier baseline is unmarked also
    when the member cannot read that run (Bob keeps it out of the graph). It is never named to
    her: the card says "an earlier session", and the answer carries the ids she may read and
    only a count of the others."""
    part = await _bls_entity(db, bbc.project, "lone board", kinds.PART)
    subject = _bls_part_subject(part.id)
    readable = await bbc.recorded(db, subject, {}, name="Last week", marked=True)
    older = await bbc.recorded(db, subject, {}, name="Bob's private sweep", marked=True)
    await _hide(db, bbc.bob, older.id)
    run = await bbc.recorded(db, subject, {part.id: ("usb:LONE", _BBC_TWO)}, name="Morning")

    parked = await bbc.park(bbc.alice, {"run_id": str(run.id)})
    value = _bbc_ok(await bbc.approve(bbc.alice, parked))

    labels = [row["label"] for row in parked.preview if row["label"].startswith("replaced")]
    assert sorted(labels) == [
        "replaced baseline · Last week",
        "replaced baseline · an earlier session",
    ]
    for seen in (parked.card, parked.preview, parked.args, value):
        text = json.dumps(seen, default=str)
        assert str(older.id) not in text and "private sweep" not in text
    assert (value["replaced"], value["replaced_hidden"]) == ([str(readable.id)], 1)
    assert [await _bbc_marked(db, held.id) for held in (readable, older)] == [False, False]
    assert await _bbc_marked(db, run.id) is True


async def test_the_answer_counts_only_the_parts_the_member_may_see(
    bbc: _BbcRig, db: AsyncSession
) -> None:
    """A part of the run was taken off its robot and kept out of the graph by Bob after the
    run was saved. Alice sets the baseline for the part she sees: the answer is her summary of
    the run, so its subject counts one part, as `bench.list_runs` counts it for her."""
    arm = await _bbc_arm(bbc, db)
    devices = {arm.shoulder.id: ("usb:S", _BBC_TWO), arm.elbow.id: ("usb:E", _BBC_TWO)}
    run = await bbc.recorded(db, arm.subject, devices)
    await _hide(db, bbc.bob, arm.elbow.id)

    asked = {"run_id": str(run.id), "part_ids": [str(arm.shoulder.id)]}
    value = _bbc_ok(await bbc.approve(bbc.alice, await bbc.park(bbc.alice, asked)))

    assert (value["subject"]["parts"], value["parts"], value["bands"]) == (1, 1, 2)
    assert (value["run_id"], value["baseline"]) == (str(run.id), True)
    assert (value["replaced"], value["replaced_hidden"]) == ([], 0)
    assert str(arm.elbow.id) not in json.dumps(value)


async def test_more_replaced_baselines_than_a_card_names_parks_nothing(
    bbc: _BbcRig, db: AsyncSession
) -> None:
    part = await _bls_entity(db, bbc.project, "lone board", kinds.PART)
    subject = _bls_part_subject(part.id)
    older = [(await bbc.recorded(db, subject, {}, marked=True)).id for _ in range(9)]
    run = await bbc.recorded(db, subject, {part.id: ("usb:LONE", _BBC_TWO)})

    refused = await bbc.park(bbc.alice, {"run_id": str(run.id)})

    message = _bbc_unparked(refused, ToolErrorCode.INVALID_ARGS)
    assert "9 baselines" in message and "at most 8" in message
    assert await _bbc_cards(db) == 0
    assert [await _bbc_marked(db, run_id) for run_id in older] == [True] * 9


async def test_a_replaced_baseline_counts_toward_the_fifty_rows(
    bbc: _BbcRig, db: AsyncSession
) -> None:
    """Fifty bands fit one card alone; with the baseline they replace, the card needs 51 rows."""
    arm = await _bbc_arm(bbc, db)
    older = await bbc.recorded(db, arm.subject, {}, marked=True)
    fits = {arm.shoulder.id: ("usb:S", _bbc_many(25)), arm.elbow.id: ("usb:E", _bbc_many(25))}
    run = await bbc.recorded(db, arm.subject, fits)

    refused = await bbc.park(bbc.alice, {"run_id": str(run.id)})

    message = _bbc_unparked(refused, ToolErrorCode.INVALID_ARGS)
    assert "51" in message and "choose fewer parts" in message
    assert await _bbc_cards(db) == 0 and await _bbc_marked(db, older.id) is True
