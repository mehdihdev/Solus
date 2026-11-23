"""A person may only SAVE finite limits, positive velocities, ordered position bounds (SOLUSDEV-326
P8). The check is on the write routes, not on load: a config stored before the rule still reads."""

import pytest
from solus_api.hardware.config import PartConfig, PartLimits, limits_problem


@pytest.mark.parametrize(
    "values",
    [
        {"velocity_max": 0},
        {"velocity_max": -1.5},
        {"velocity_max_dps": 0},
        {"position_min_deg": 10, "position_max_deg": 10},
        {"position_min_deg": 20, "position_max_deg": 10},
        {"position_min": 5, "position_max": 1},
        {"current_a": float("nan")},
        {"current_a": float("inf")},
        {"position_max_deg": float("-inf")},
    ],
)
def test_rejects_bad_limits(values: dict[str, float]) -> None:
    assert PartLimits(values=values).problem() is not None


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"velocity_max": 0.1, "current_a": 2},
        {"position_min_deg": -90, "position_max_deg": 90},
        {"position_min_deg": -90},
        {"position_min": 0, "position_max": 1},
        {"position_min_deg": 50, "position_max_rad": 1},  # different units are not compared
    ],
)
def test_accepts_good_limits(values: dict[str, float]) -> None:
    assert PartLimits(values=values).problem() is None


def test_a_stored_config_with_bad_limits_still_loads() -> None:
    """Reading must never break on a config saved before the rule."""
    stored = PartConfig.model_validate({"limits": {"values": {"velocity_max": 0}}})
    assert stored.limits is not None and stored.limits.values == {"velocity_max": 0}


def test_limits_problem_finds_limits_nested_in_a_config() -> None:
    good = PartConfig.model_validate({"limits": {"values": {"velocity_max": 1}}})
    bad = PartConfig.model_validate({"limits": {"values": {"current_a": float("inf")}}})
    assert limits_problem(good) is None
    assert limits_problem(bad) == "limit values must be finite"
