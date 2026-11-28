"""SOLUSDEV-330 P5-07 — the two sensor rules on a camera's (or a lidar's) stream measures
(spec 1.8 M1 to M4): `sensor_out_of_range` against the limits a person set on the part, and
`sensor_frozen` on a frame signature that stops changing.

Pure: every window is built in place with `test_rule_base`'s builders, on a graph that holds the
camera alone (so a hit's subjects are the camera and its evidence carries no code site). The
actuator branches are the existing sensor rule tests' (`test_sensor_rules.py`), run untouched.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, Final

from solus_api.agent.interfaces import GraphContext
from solus_api.graph.packet import RecentSample
from solus_api.livebench.findings.envelopes import Envelope
from solus_api.livebench.findings.rules.rule_base import MAX_ABS_VALUE, RuleHit, WindowContext
from solus_api.livebench.findings.rules.sensor_rules import SensorFrozen, SensorOutOfRange
from solus_api.livebench.findings.window_folding import coalesce
from test_rule_base import PART, at, context, envelope_of, node

_TSM_NAME: Final = "bench cam"
_TSM_HZ: Final = 5.0  # the tap's rate (ruling 2)


def _tsm_series(
    values: Sequence[float], *, hz: float = _TSM_HZ, unit: str | None = None, start: float = 0.0
) -> tuple[RecentSample, ...]:
    return tuple(
        RecentSample(timestamp=at(start + index / hz), value=value, unit=unit)
        for index, value in enumerate(values)
    )


def _tsm_window(
    samples: Mapping[str, tuple[RecentSample, ...]],
    envelopes: Mapping[str, Envelope] | None = None,
    *,
    judged: Mapping[str, datetime] | None = None,
) -> WindowContext:
    graph = GraphContext(entities=[node(PART, _TSM_NAME)], edges=[])
    return context(samples, envelopes=envelopes or {}, graph=graph, judged=judged)


def _tsm_limit(quantity: str, unit: str, lo: float | None, hi: float | None) -> Envelope:
    return envelope_of(quantity, unit, limit=(lo, hi))


_TSM_DARK: Final = {"brightness": _tsm_limit("brightness", "%", 20.0, None)}
_TSM_SLOW: Final = {"frame_rate": _tsm_limit("frame_rate", "Hz", 10.0, None)}


def _tsm_out(window: WindowContext) -> list[RuleHit]:
    return SensorOutOfRange().evaluate(window)


def _tsm_only(hits: Sequence[RuleHit]) -> RuleHit:
    assert len(hits) == 1, hits
    return hits[0]


def _tsm_span(samples: Sequence[RecentSample]) -> dict[str, Any]:
    return {
        "window_start": samples[0].timestamp.isoformat(),
        "window_end": samples[-1].timestamp.isoformat(),
    }


# ---------------------------------------------------------------------------- out of range


def test_brightness_under_its_minimum_reads_dark() -> None:
    brightness = _tsm_series([15.0, 5.0, 12.0], unit="%")
    window = _tsm_window(
        {"cam.brightness": brightness, "cam.frame_rate": _tsm_series([15.0] * 3)}, _TSM_DARK
    )

    hit = _tsm_only(_tsm_out(window))

    assert (hit.rule_id, hit.subjects, hit.causes) == ("sensor_out_of_range", (PART,), ())
    assert hit.headline == "bench cam picture is dark: brightness 5.0 %, below its 20.0 % limit"
    record = {"quantity": "brightness", "value": 5.0, "bound": 20.0, "side": "lower"}
    assert hit.evidence == {
        **record,
        "bounds_source": "config",
        "unit": "%",
        "samples": 3,
        **_tsm_span(brightness),
        "breaches": [{**record, "unit": "%", "samples": 3}],
    }


def test_brightness_over_its_maximum_reads_too_bright() -> None:
    bright = {"brightness": _tsm_limit("brightness", "%", None, 80.0)}
    window = _tsm_window({"cam.brightness": _tsm_series([95.0] * 4)}, bright)

    hit = _tsm_only(_tsm_out(window))

    assert (hit.evidence["side"], hit.evidence["bound"]) == ("upper", 80.0)
    assert hit.headline == (
        "bench cam picture is too bright: brightness 95.0 %, above its 80.0 % limit"
    )


def test_frame_rate_under_its_minimum() -> None:
    window = _tsm_window({"cam.frame_rate": _tsm_series([4.0] * 3)}, _TSM_SLOW)

    hit = _tsm_only(_tsm_out(window))

    assert hit.evidence["quantity"] == "frame_rate"
    assert hit.headline == "bench cam frame rate is 4.0 Hz, below its 10.0 Hz limit"


def test_closest_range_under_its_minimum() -> None:
    near = {"closest_range": _tsm_limit("closest_range", "m", 0.3, None)}
    window = _tsm_window({"lidar.closest_range": _tsm_series([0.1] * 3, hz=10.0)}, near)

    hit = _tsm_only(_tsm_out(window))

    assert (hit.evidence["quantity"], hit.evidence["side"]) == ("closest_range", "lower")
    assert hit.headline == "bench cam sees something 0.1 m away, closer than its 0.3 m limit"


def test_two_quantities_out_of_range_are_one_hit_for_the_first_in_measures_order() -> None:
    samples = {"cam.brightness": _tsm_series([10.0] * 3), "cam.frame_rate": _tsm_series([4.0] * 2)}
    window = _tsm_window(samples, {**_TSM_DARK, **_TSM_SLOW})

    hit = _tsm_only(_tsm_out(window))

    assert (hit.evidence["quantity"], hit.evidence["value"]) == ("frame_rate", 4.0)
    assert hit.headline == "bench cam frame rate is 4.0 Hz, below its 10.0 Hz limit"
    assert hit.evidence["breaches"] == [
        {
            "quantity": "frame_rate",
            "value": 4.0,
            "bound": 10.0,
            "side": "lower",
            "unit": "Hz",
            "samples": 2,
        },
        {
            "quantity": "brightness",
            "value": 10.0,
            "bound": 20.0,
            "side": "lower",
            "unit": "%",
            "samples": 3,
        },
    ]
    assert hit.evidence["samples"] == 2


def test_a_quantity_with_no_stated_limit_is_never_judged() -> None:
    slow_and_lit = {
        "cam.brightness": _tsm_series([50.0] * 3),
        "cam.frame_rate": _tsm_series([4.0] * 3),
    }
    assert _tsm_out(_tsm_window(slow_and_lit, _TSM_DARK)) == []

    slow_and_dark = {
        "cam.brightness": _tsm_series([10.0] * 3),
        "cam.frame_rate": _tsm_series([4.0] * 3),
    }
    hit = _tsm_only(_tsm_out(_tsm_window(slow_and_dark, _TSM_DARK)))
    assert [one["quantity"] for one in hit.evidence["breaches"]] == ["brightness"]


def test_a_sample_already_judged_does_not_fire_again() -> None:
    dark = _tsm_series([10.0] * 3)
    judged = {"cam.brightness": dark[-1].timestamp}
    assert _tsm_out(_tsm_window({"cam.brightness": dark}, _TSM_DARK, judged=judged)) == []
    newer = (*dark, RecentSample(timestamp=dark[-1].timestamp + timedelta(seconds=0.2), value=9.0))
    hit = _tsm_only(_tsm_out(_tsm_window({"cam.brightness": newer}, _TSM_DARK, judged=judged)))
    assert (hit.evidence["value"], hit.evidence["samples"]) == (9.0, 1)


def test_a_reading_on_its_limit_is_inside_it() -> None:
    window = _tsm_window({"cam.brightness": _tsm_series([20.0] * 3)}, _TSM_DARK)
    assert _tsm_out(window) == []


# ---------------------------------------------------------------------------- the frozen picture


def _tsm_frozen(values: Sequence[float], hz: float) -> list[RuleHit]:
    window = _tsm_window({"cam.frame_signature": _tsm_series(values, hz=hz, unit="id")})
    return SensorFrozen().evaluate(window)


def test_ten_identical_signatures_over_1_2_s_read_frozen() -> None:
    signatures = _tsm_series([7.0] * 10, hz=7.5, unit="id")  # 9 intervals, 1.2 s
    window = _tsm_window(
        {"cam.frame_signature": signatures, "cam.brightness": _tsm_series([50.0] * 6)}
    )

    hit = _tsm_only(SensorFrozen().evaluate(window))

    assert (hit.rule_id, hit.causes, hit.subjects) == ("sensor_frozen", (), (PART,))
    assert hit.headline == "bench cam shows the same picture for 10 samples"
    assert hit.evidence == {
        "quantity": "frame_signature",
        "value": 7.0,
        "samples": 10,
        "unit": "id",
        **_tsm_span(signatures),
    }


def test_nine_signatures_or_ten_over_0_8_s_or_a_changing_one_do_not() -> None:
    assert _tsm_frozen([7.0] * 9, 7.5) == []
    assert _tsm_frozen([7.0] * 10, 9 / 0.8) == []
    assert _tsm_frozen([7.0, 8.0] * 10, 7.5) == []


def test_a_frozen_run_already_judged_does_not_fire_again() -> None:
    signatures = _tsm_series([7.0] * 12, hz=7.5)
    judged = {"cam.frame_signature": signatures[-1].timestamp}
    window = _tsm_window({"cam.frame_signature": signatures}, judged=judged)
    assert SensorFrozen().evaluate(window) == []


def test_repeated_frame_rates_and_brightness_never_read_frozen() -> None:
    steady = {
        "cam.frame_rate": _tsm_series([15.0] * 20),
        "cam.brightness": _tsm_series([40.0] * 20),
    }
    assert SensorFrozen().evaluate(_tsm_window(steady)) == []
    moving = {**steady, "cam.frame_signature": _tsm_series([float(i) for i in range(20)])}
    assert SensorFrozen().evaluate(_tsm_window(moving)) == []


def test_a_signature_past_the_sanity_bound_is_dropped_and_29_bits_fit_under_it() -> None:
    assert 2**29 - 1 < MAX_ABS_VALUE < 1_000_000_001
    assert _tsm_frozen([1_000_000_001.0] * 10, 7.5) == []
    assert len(_tsm_frozen([float(2**29 - 1)] * 10, 7.5)) == 1


def test_a_frozen_dark_picture_is_one_frozen_hit_with_out_of_range_in_also() -> None:
    samples = {
        "cam.frame_signature": _tsm_series([0.0] * 12, hz=7.5),
        "cam.brightness": _tsm_series([1.0] * 12, hz=7.5),
    }
    window = _tsm_window(samples, _TSM_DARK)
    hits = [*SensorFrozen().evaluate(window), *SensorOutOfRange().evaluate(window)]
    assert sorted(hit.rule_id for hit in hits) == ["sensor_frozen", "sensor_out_of_range"]

    ((part, best, also),) = coalesce((PART, hit) for hit in hits)

    assert (part, best.rule_id, also) == (PART, "sensor_frozen", ("sensor_out_of_range",))
