"""SOLUSDEV-330 P6-17 review fix: a part takes one channel a recording, also while its first
mapping's re-judge has not filed the channel yet (queued, or the approval answered
`judging: false`). The plan counts the part's committed alias for another still-raw channel of
the run, so a second channel is `HAS_ONE` and parks nothing; the repair (a NEW call with the same
run, device and part) still parks, writes no second alias and queues the re-judge again, but only
while no re-judge of that run and part is queued or running (review round 3: that order files the
channel, and a card for the same part would claim a mapping its refile refuses)."""

from __future__ import annotations

import uuid

import pytest
from solus_api.agent.tools.bench_tool_types import MAP_CHANNEL
from solus_api.agent.tools.hardware_cards import CHANGED
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode
from test_bench_map_channel import (
    _TBMC_ARM,
    _TBMC_BATTERY,
    _TBMC_HAS_ONE,
    _tbmc_alias,
    _tbmc_aliases,
    _tbmc_cards,
    _tbmc_error,
    _tbmc_events,
    _tbmc_judged,
    _tbmc_part,
    _tbmc_source,
    _tbmc_unparked,
    _TbmcJudging,
    _TbmcWorld,
)
from test_bench_map_channel import runner as runner  # the card's own fixtures
from test_bench_map_channel import team as team
from test_bench_map_channel import world as world

_TBMCP_ALIAS = {"provider": "ros2", "device_id": _TBMC_ARM}
_TBMCP_MAPPED = "bench.channel_mapped"


class _TbmcpJudging(_TbmcJudging):
    """The job runner double, with its read: an order it queued (`answer`) never runs, so it
    stays pending for its run and part."""

    def pending_part(self, run_id: uuid.UUID, part_id: uuid.UUID) -> bool:
        return self.answer and any(
            (str(o["run_id"]), str(o["part_id"])) == (str(run_id), str(part_id)) for o in self.asked
        )


async def _tbmcp_first(world: _TbmcWorld, answer: bool) -> None:
    """(arm, ARM) approved; the re-judge queued (`answer`) or not, and never run: ARM stays raw."""
    world.recordings = _TbmcpJudging(answer=answer)
    value = (await world.approve(world.alice, await world.park(world.alice, world.args()))).value
    assert value is not None and value["mapped"] is True and value["judging"] is answer
    (raw,) = [c for c in (await _tbmc_source(world)).channels if c.device_id == _TBMC_ARM]
    assert raw.part_id is None


@pytest.mark.parametrize("answer", [True, False])
async def test_a_second_channel_is_refused_while_the_first_mapping_is_pending(
    world: _TbmcWorld, answer: bool
) -> None:
    await _tbmcp_first(world, answer)
    before = await _tbmc_part(world, world.arm)
    cards = await _tbmc_cards(world)

    error = _tbmc_unparked(await world.park(world.alice, world.args(device=_TBMC_BATTERY)))

    assert (error.message, error.code) == (_TBMC_HAS_ONE, ToolErrorCode.INVALID_ARGS)
    assert _TBMC_BATTERY not in error.message
    assert await _tbmc_cards(world) == cards
    after = await _tbmc_part(world, world.arm)
    assert (after.attrs, after.version) == (before.attrs, before.version)
    assert _tbmc_aliases(after) == [_TBMCP_ALIAS]


async def test_the_repair_of_a_mapping_whose_rejudge_was_not_queued_parks_and_queues_it(
    world: _TbmcWorld,
) -> None:
    await _tbmcp_first(world, False)
    written = await _tbmc_part(world, world.arm)
    world.hub.frames.clear()

    value = (await world.approve(world.alice, await world.park(world.alice, world.args()))).value

    assert value is not None and value["mapped"] is True
    repaired = await _tbmc_part(world, world.arm)
    assert _tbmc_aliases(repaired) == [_TBMCP_ALIAS]
    assert repaired.version == written.version and world.hub.frames == []
    assert [order["device_id"] for order in world.recordings.asked] == [_TBMC_ARM, _TBMC_ARM]


async def test_no_repair_card_parks_while_the_mapping_s_rejudge_is_still_queued(
    world: _TbmcWorld,
) -> None:
    """Review round 3, finding 3: that order will file the channel; a second order would be
    refused by the refile, so the card is refused with the fixed sentence instead."""
    await _tbmcp_first(world, True)
    cards = await _tbmc_cards(world)

    error = _tbmc_unparked(await world.park(world.alice, world.args()))

    assert (error.message, error.code) == (_TBMC_HAS_ONE, ToolErrorCode.INVALID_ARGS)
    assert await _tbmc_cards(world) == cards
    assert [order["device_id"] for order in world.recordings.asked] == [_TBMC_ARM]


@pytest.mark.parametrize(
    ("first", "other"), [(_TBMC_ARM, _TBMC_BATTERY), (_TBMC_BATTERY, _TBMC_ARM)]
)
async def test_a_part_with_two_aliases_takes_no_second_card_before_its_refile_runs(
    world: _TbmcWorld, first: str, other: str
) -> None:
    """Review round 3, finding 3: the first card is approved and its re-judge is queued, not
    run; a card for the other channel is refused (the same fixed sentence), parks nothing, and
    neither claims a mapping nor emits one."""
    await _tbmc_alias(world, world.arm, _TBMC_ARM)
    await _tbmc_alias(world, world.arm, _TBMC_BATTERY)
    world.recordings = _TbmcpJudging()
    assert (
        await world.approve(world.alice, await world.park(world.alice, world.args(device=first)))
    ).ok
    cards = await _tbmc_cards(world)

    error = _tbmc_unparked(await world.park(world.alice, world.args(device=other)))

    assert (error.message, error.code) == (_TBMC_HAS_ONE, ToolErrorCode.INVALID_ARGS)
    assert other not in error.message and await _tbmc_cards(world) == cards
    assert len(await _tbmc_events(world, _TBMCP_MAPPED)) == 1
    assert [order["device_id"] for order in world.recordings.asked] == [first]


async def test_two_repair_cards_parked_together_only_the_first_approval_maps(
    world: _TbmcWorld,
) -> None:
    """Both parked before either approval (the part answers to both channels): the second
    approval re-plans under the lock, sees the first's order queued and maps nothing."""
    await _tbmc_alias(world, world.arm, _TBMC_ARM)
    await _tbmc_alias(world, world.arm, _TBMC_BATTERY)
    world.recordings = _TbmcpJudging()
    first = await world.park(world.alice, world.args())
    second = await world.park(world.alice, world.args(device=_TBMC_BATTERY))
    assert (await world.approve(world.alice, first)).ok

    replayed = await world.tools(world.alice).invoke_stored(
        ToolCall(tool=MAP_CHANNEL, args=dict(second.args))
    )
    decided = await world.approve(world.alice, second)

    assert (_tbmc_error(replayed).message, _tbmc_error(replayed).code) == (
        CHANGED,
        ToolErrorCode.UNAVAILABLE,
    )
    refused = f"{_TBMC_HAS_ONE.rstrip('.')}. Nothing was applied."  # the preview's own refusal
    assert _tbmc_error(decided).message == refused
    assert len(await _tbmc_events(world, _TBMCP_MAPPED)) == 1
    assert [order["device_id"] for order in world.recordings.asked] == [_TBMC_ARM]


@pytest.mark.parametrize(
    ("first", "other"), [(_TBMC_ARM, _TBMC_BATTERY), (_TBMC_BATTERY, _TBMC_ARM)]
)
async def test_a_part_with_two_aliases_raw_in_an_older_recording_maps_either_one(
    world: _TbmcWorld, first: str, other: str
) -> None:
    """Review round 2: the arm answers to both channels (each alias written by a mapping in
    another recording), both still raw here. A card for either is the repair: it parks, its
    approval writes no alias and files that channel; the other then stays raw and a card for it
    is refused by the filed check."""
    await _tbmc_alias(world, world.arm, _TBMC_ARM)
    await _tbmc_alias(world, world.arm, _TBMC_BATTERY)
    held = await _tbmc_part(world, world.arm)
    world.hub.frames.clear()

    parked = await world.park(world.alice, world.args(device=first))
    value = (await world.approve(world.alice, parked)).value

    assert value is not None and value["mapped"] is True and value["judging"] is True
    after = await _tbmc_part(world, world.arm)
    assert (after.attrs, after.version) == (held.attrs, held.version) and world.hub.frames == []
    await _tbmc_judged(world)
    filed = {c.device_id: c.part_id for c in (await _tbmc_source(world)).channels}
    assert (filed[first], filed[other]) == (world.arm, None)
    error = _tbmc_unparked(await world.park(world.alice, world.args(device=other)))
    assert (error.message, error.code) == (_TBMC_HAS_ONE, ToolErrorCode.INVALID_ARGS)


async def test_a_second_channel_card_parked_before_the_first_approval_goes_stale(
    world: _TbmcWorld,
) -> None:
    world.recordings = _TbmcpJudging()
    second = await world.park(world.alice, world.args(device=_TBMC_BATTERY))
    first = await world.park(world.alice, world.args())
    assert (await world.approve(world.alice, first)).ok
    before = await _tbmc_part(world, world.arm)

    replayed = await world.tools(world.alice).invoke_stored(
        ToolCall(tool=MAP_CHANNEL, args=dict(second.args))
    )
    decided = await world.approve(world.alice, second)

    refused = f"{_TBMC_HAS_ONE.rstrip('.')}. Nothing was applied."  # the preview's own refusal
    for result, sentence in ((replayed, CHANGED), (decided, refused)):
        assert (_tbmc_error(result).message, _tbmc_error(result).code) == (
            sentence,
            ToolErrorCode.UNAVAILABLE,
        )
    after = await _tbmc_part(world, world.arm)
    assert (after.attrs, after.version) == (before.attrs, before.version)
    assert _tbmc_aliases(after) == [_TBMCP_ALIAS]
    assert [order["device_id"] for order in world.recordings.asked] == [_TBMC_ARM]
