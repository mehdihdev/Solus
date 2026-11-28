"""SOLUSDEV-330 P5-07 — the stream measures a camera or a lidar sends, and the four limit keys a
person sets on its part (decision 25): which measures a part's channel names stand for, and that
none of them joins the six envelope quantities SOL's context orders by (ruling 8).
"""

from __future__ import annotations

import pytest
from solus_api.livebench.findings.envelopes import QUANTITIES
from solus_api.livebench.findings.measure_limits import (
    MEASURE_KEYS,
    MEASURE_SET_IN,
    MEASURES,
    SIGNATURE,
    STREAM_MEASURES,
    measure_quantities,
)


@pytest.mark.parametrize(
    ("names", "quantities"),
    [
        ((), ()),
        (("cam.brightness",), ("brightness",)),
        (("brightness",), ("brightness",)),
        (("frame_rate", "cam.brightness"), ("frame_rate", "brightness")),
        (("cam.brightness", "frame_rate"), ("frame_rate", "brightness")),  # MEASURES order
        (("lidar.closest_range", "lidar.closest_range"), ("closest_range",)),
        (("cam.frame_signature", "cam.scene_change"), ()),  # no limit key: no envelope
        (("servo3.position", "servo3.current"), ()),
        (("brightness.raw", "cam_brightness", "camera.Brightness"), ()),  # the last segment only
    ],
)
def test_measure_quantities_per_name(names: tuple[str, ...], quantities: tuple[str, ...]) -> None:
    assert measure_quantities(names) == quantities


def test_measure_quantities_reads_any_iterable_once() -> None:
    assert measure_quantities(iter(["a.closest_range", "b.frame_rate"])) == (
        "frame_rate",
        "closest_range",
    )


def test_no_measure_is_an_envelope_quantity() -> None:
    assert not set(STREAM_MEASURES) & set(QUANTITIES)
    assert set(MEASURES) | {SIGNATURE} <= set(STREAM_MEASURES)


def test_every_limit_key_names_a_measure_with_a_unit_and_where_to_set_it() -> None:
    assert MEASURE_KEYS == {
        "frame_rate_min_hz": ("frame_rate", "limit", "lo", "Hz"),
        "brightness_min_pct": ("brightness", "limit", "lo", "%"),
        "brightness_max_pct": ("brightness", "limit", "hi", "%"),
        "closest_range_min_m": ("closest_range", "limit", "lo", "m"),
    }
    assert {quantity for quantity, *_ in MEASURE_KEYS.values()} == set(MEASURES)
    assert set(MEASURE_SET_IN) == set(MEASURES)
    for key, (quantity, *_) in MEASURE_KEYS.items():
        assert f"`{key}`" in MEASURE_SET_IN[quantity]
