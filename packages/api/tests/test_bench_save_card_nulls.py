"""SOLUSDEV-330 P9 live record items 5 and 6 — `bench.save_test`'s routine takes the routine's
other half as null (docs/api/bench-tools.md section 11: `waypoints: [...] | null`,
`sweep: {...} | null`), and a row that replaces nothing has no `before` (null, as
`contracts/action_gate.DiffRow` says), so the card draws it as a value row and never reads
`Before: Empty string`. The Test row keeps its `none` / `replaced ...` word.
"""
# ruff: noqa: F401, F811 — the first file's fixtures are imported into this namespace for pytest

from __future__ import annotations

from typing import Any

from solus_api.contracts.action_gate import DiffRow
from test_bench_save_card import (
    _TBSVC_NAME,
    _tbsvc_card,
    _tbsvc_trajectory,
    _TbsvcWorld,
    team,
    world,
)

_TBSNL_SWEEP = {
    "kind": "sweep", "duration_s": 10, "waypoints": None,
}  # fmt: skip


def _tbsnl_sweep(world: _TbsvcWorld) -> dict[str, Any]:
    sweep = {"part_id": str(world.elbow), "lower_rad": -1, "upper_rad": 1, "speed_rad_s": 0.5}
    return {**_TBSNL_SWEEP, "sweep": sweep}


async def test_a_trajectory_with_sweep_null_parks_its_card(world: _TbsvcWorld) -> None:
    routine = {**_tbsvc_trajectory([world.shoulder, world.elbow]), "sweep": None}

    parked = await world.park(world.alice, world.args(routine=routine))

    _tbsvc_card(parked)
    assert parked.preview[4]["after"] == "joint trajectory · 4 s · 2 waypoints"


async def test_a_sweep_with_waypoints_null_parks_its_card(world: _TbsvcWorld) -> None:
    args = world.args(part_ids=[str(world.elbow)], routine=_tbsnl_sweep(world))
    args["pass_rule"] = [{"rule_ids": ["stream_gap"], "part_ids": []}]

    parked = await world.park(world.alice, args)

    _tbsvc_card(parked)
    assert parked.preview[2]["after"] == "sweep · 10 s"


async def test_rows_that_replace_nothing_have_no_before(world: _TbsvcWorld) -> None:
    parked = await world.park(world.alice, world.args(notes="check the elbow"))

    _tbsvc_card(parked)
    head, *rest = parked.preview
    assert head == {"label": "Test", "before": "none", "after": _TBSVC_NAME}
    assert rest and all(row["before"] is None for row in rest), rest
    assert parked.args["shown"]["rows"] == parked.preview
    for row in parked.preview:
        DiffRow.model_validate(row)
