"""SOLUSDEV-330 P9-10: who `bench.save_test` answers, and where it registers (P9 spec 1.8,
decision 17). The tool runs as the member who asks: a part hidden from them and another team's
part each answer `Part not found.`, as an unknown one does, and a hidden name appears nowhere in
the answer or on a card; the parts of two robots are refused."""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from typing import Any
from unittest.mock import MagicMock

import pytest
from conftest import create_project, create_team
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.agent.cards import chip
from solus_api.agent.tools.bench_registration import register_bench_tools
from solus_api.agent.tools.bench_tool_types import SAVE_TEST, SET_BASELINE
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.livebench.bench_subjects import bench_deps_of
from test_bench_save_card import (
    _TBSVC_EVIL_KEY,
    _tbsvc_card,
    _tbsvc_cards,
    _tbsvc_counts,
    _tbsvc_entity,
    _tbsvc_events,
    _tbsvc_unparked,
    _tbsvc_untouched,
    _TbsvcHub,
    _TbsvcWorld,
)
from test_bench_save_card import team as team  # the card's own fixtures
from test_bench_save_card import world as world
from test_run_subject import _hide

_TBSVS_SECRET = "secret gripper"


async def test_a_part_hidden_from_the_member_is_part_not_found_and_never_named(
    world: _TbsvcWorld,
) -> None:
    async with world.maker() as db:
        secret = await _tbsvc_entity(db, world.pid, _TBSVS_SECRET)
        await db.commit()
        await _hide(db, world.bob, secret.id)
    counts = await _tbsvs_counts(world)
    args = world.args()
    args["part_ids"] = [*args["part_ids"], str(secret.id)]

    parked = await world.park(world.alice, args)
    error = _tbsvc_unparked(parked)

    assert error.message == "Part not found."
    assert _TBSVS_SECRET not in json.dumps(parked.result.model_dump(mode="json"))
    assert _TBSVS_SECRET not in json.dumps(parked.preview)
    assert await _tbsvc_cards(world) == 0
    await _tbsvc_untouched(world, counts)


async def _tbsvs_counts(world: _TbsvcWorld) -> tuple[int, int, int]:
    return await _tbsvc_counts(world)


async def _tbsvs_foreign_part(
    client: AsyncClient, world: _TbsvcWorld, bob: dict[str, str]
) -> uuid.UUID:
    """A part in a project of Bob's own team."""
    team = await create_team(client, bob)
    project = uuid.UUID(str((await create_project(client, bob, team["id"]))["id"]))
    async with world.maker() as db:
        part = await _tbsvc_entity(db, project, "foreign arm")
        await db.commit()
    return part.id


async def test_another_teams_part_is_part_not_found_as_an_unknown_one_is(
    world: _TbsvcWorld, client: AsyncClient, bob_headers: dict[str, str]
) -> None:
    foreign = await _tbsvs_foreign_part(client, world, bob_headers)
    counts = await _tbsvs_counts(world)
    answers = []
    for part in (foreign, uuid.uuid4()):
        args = world.args()
        args["part_ids"] = [*args["part_ids"], str(part)]
        answers.append(_tbsvc_unparked(await world.park(world.alice, args)).model_dump())

    assert answers[0] == answers[1]
    assert answers[0]["message"] == "Part not found."
    assert "foreign arm" not in json.dumps(answers)
    assert await _tbsvc_cards(world) == 0
    await _tbsvc_untouched(world, counts)


@pytest.mark.parametrize("name", [_TBSVC_EVIL_KEY, "<img src=x onerror=alert(1)>"])
async def test_an_adversarial_name_is_only_ever_a_chip_or_a_json_value(
    world: _TbsvcWorld, name: str
) -> None:
    parked = await world.park(world.alice, world.args(name=name))
    card = _tbsvc_card(parked)
    value = (await world.approve(world.alice, parked)).value

    quoted = chip(name, 120)
    for text in (card.body, card.receipt):
        assert quoted in text and name not in text.replace(quoted, "")
    for text in (card.title, card.more or "", card.primary, card.secondary or ""):
        assert name not in text
    assert parked.preview[0]["after"] == name and parked.args["shown"]["name"] == name
    assert value is not None and name not in json.dumps(value)
    assert name not in json.dumps(await _tbsvc_events(world))


async def test_the_parts_of_two_robots_are_refused(world: _TbsvcWorld) -> None:
    counts = await _tbsvs_counts(world)
    args = world.args()
    args["part_ids"] = [*args["part_ids"], str(world.wheel)]

    error = _tbsvc_unparked(await world.park(world.alice, args))

    assert error.message == "A test's parts belong to one robot."
    assert "Cart" not in error.message and "wheel" not in error.message
    assert await _tbsvc_cards(world) == 0
    await _tbsvc_untouched(world, counts)


# ---------------------------------------------------------------------------- registration


def _tbsvs_names(app: FastAPI, hardware_local: Any | None, **over: Any) -> set[str]:
    deps = replace(bench_deps_of(app.state), **over)
    registry = ToolRegistry()
    some = uuid.uuid4()
    register_bench_tools(
        registry, MagicMock(), some, user_id=some, deps=deps, hardware_local=hardware_local
    )
    return {row.name for row in registry.list() if row.name in (SET_BASELINE, SAVE_TEST)}


def test_the_card_registers_beside_the_baseline_card_with_or_without_a_local_runner(
    app: FastAPI,
) -> None:
    hub: Any = _TbsvcHub()

    for local in (None, object()):
        assert _tbsvs_names(app, local, hub=hub) == {SET_BASELINE, SAVE_TEST}
        assert _tbsvs_names(app, local, hub=hub, recordings=None, looks=None) == {
            SET_BASELINE,
            SAVE_TEST,
        }
        assert _tbsvs_names(app, local, hub=None) == set()
