"""SOLUSDEV-330 P5-07 — `Needs.each` (decision 26): a live-signal rule judging a part's stream
measures on their own, one quantity at a time (`rule_base.each_mode`, `_gaps`, `judged_names`),
and the session's checks agreeing with the rule per quantity (`session_checks._judged_bounds`).

Pure: every window is built in place with `test_rule_base`'s builders. A camera window streams
`cam.brightness`, `cam.frame_rate` and `cam.frame_signature` and no position channel; an actuator
window is the fake arm's servo, whose output must not move by a byte (a frozen copy of what the
code gave before `each` existed).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Final

import pytest
from solus_api.checkers.cells import RULES_BY_ID
from solus_api.livebench.findings.envelopes import Envelope
from solus_api.livebench.findings.measure_limits import MEASURE_SET_IN
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.findings.rules.rule_base import (
    Needs,
    SignalRule,
    WindowContext,
    each_mode,
    judged_names,
    unmet,
    unmet_needs,
)
from solus_api.livebench.findings.session_checks import CheckLedger, _judged_bounds
from test_rule_base import PART, ROBOT, SESSION, arm_envelopes, arm_graph, at, context, series
from test_rule_base import envelope_of as _tne_envelope

_TNE_CAMERA: Final = ("cam.brightness", "cam.frame_rate", "cam.frame_signature")
_TNE_ARM: Final = tuple(
    f"servo3.{q}" for q in ("position", "commanded_position", "current", "temperature", "voltage")
)


def _tne_rule(rule_id: str) -> SignalRule:
    return next(rule for rule in SIGNAL_RULES if rule.rule_id == rule_id)


def _tne_window(
    channels: Sequence[str], envelopes: Mapping[str, Envelope] | None = None
) -> WindowContext:
    """A window streaming `channels` (ten samples each), held against `envelopes` only."""
    samples = {name: series([1.0] * 10) for name in channels}
    return context(samples, envelopes={} if envelopes is None else envelopes, graph=arm_graph())


def _tne_limits(*, brightness: bool = False, frame_rate: bool = False) -> dict[str, Envelope]:
    stated: dict[str, Envelope] = {}
    if brightness:
        stated["brightness"] = _tne_envelope("brightness", "%", limit=(20.0, None))
    if frame_rate:
        stated["frame_rate"] = _tne_envelope("frame_rate", "Hz", limit=(10.0, None))
    return stated


def _tne_rows(rule: SignalRule, window: WindowContext) -> list[tuple[str, str, str | None, str]]:
    rows = unmet_needs(rule.needs, window, rule_id=rule.rule_id, judges=rule.judges)
    return [(row.kind, row.name, row.set_in, row.text) for row in rows]


# ---------------------------------------------------------------------------- the mode switch


def test_each_mode_is_empty_for_an_actuator_and_for_a_rule_without_each() -> None:
    out_of_range = _tne_rule("sensor_out_of_range")
    assert each_mode(out_of_range.needs, _tne_window(_TNE_ARM).samples) == ()
    camera = _tne_window(_TNE_CAMERA).samples
    assert each_mode(Needs(channels=("position",)), camera) == ()
    assert each_mode(_tne_rule("current_over_rating").needs, camera) == ()


def test_a_camera_window_asks_each_limit_and_no_position() -> None:
    out_of_range = _tne_rule("sensor_out_of_range")
    window = _tne_window(_TNE_CAMERA)

    assert each_mode(out_of_range.needs, window.samples) == ("frame_rate", "brightness")
    assert _tne_rows(out_of_range, window) == [
        (
            "fact",
            "frame_rate.limit",
            MEASURE_SET_IN["frame_rate"],
            f"frame_rate.limit (set it in {MEASURE_SET_IN['frame_rate']})",
        ),
        (
            "fact",
            "brightness.limit",
            MEASURE_SET_IN["brightness"],
            f"brightness.limit (set it in {MEASURE_SET_IN['brightness']})",
        ),
    ]
    assert unmet(out_of_range.needs, window, judges=out_of_range.judges) == (
        f"frame_rate.limit (set it in {MEASURE_SET_IN['frame_rate']})",
        f"brightness.limit (set it in {MEASURE_SET_IN['brightness']})",
    )
    assert judged_names(out_of_range.needs, out_of_range.judges, window) == ()


def test_without_the_rules_judges_each_mode_asks_no_limit() -> None:
    """The keyword's default: a caller that passes no `judges` is told nothing is lacking."""
    out_of_range = _tne_rule("sensor_out_of_range")
    assert unmet(out_of_range.needs, _tne_window(_TNE_CAMERA)) == ()


def test_both_limits_stated_lack_nothing_and_both_are_judged() -> None:
    out_of_range = _tne_rule("sensor_out_of_range")
    window = _tne_window(_TNE_CAMERA, _tne_limits(brightness=True, frame_rate=True))

    assert _tne_rows(out_of_range, window) == []
    assert judged_names(out_of_range.needs, out_of_range.judges, window) == (
        "frame_rate.limit",
        "brightness.limit",
    )
    assert _judged_bounds(SIGNAL_RULES, window) == {"frame_rate.limit", "brightness.limit"}


def test_sensor_frozen_on_a_camera_lacks_nothing() -> None:
    frozen = _tne_rule("sensor_frozen")
    window = _tne_window(_TNE_CAMERA)

    assert each_mode(frozen.needs, window.samples) == ("frame_signature",)
    assert _tne_rows(frozen, window) == []
    assert judged_names(frozen.needs, frozen.judges, window) == ()


def test_one_stated_limit_is_judged_and_the_other_is_unmet_per_quantity() -> None:
    """Data check and the rule agree: brightness judged, frame rate unmet, in the ledger too."""
    out_of_range = _tne_rule("sensor_out_of_range")
    window = _tne_window(_TNE_CAMERA, _tne_limits(brightness=True))

    assert judged_names(out_of_range.needs, out_of_range.judges, window) == ("brightness.limit",)
    assert [name for _, name, *_ in _tne_rows(out_of_range, window)] == ["frame_rate.limit"]
    assert _judged_bounds(SIGNAL_RULES, window) == {"brightness.limit"}

    ledger = CheckLedger()
    ledger.assess(window.graph, {PART: window}, SIGNAL_RULES, lambda _: ROBOT)
    (part,) = ledger.snapshot(SESSION, at(60.0)).parts
    asked = [row.name for row in part.unmet if row.rule_id == "sensor_out_of_range"]
    assert asked == ["frame_rate.limit"]
    judged = {(ref.quantity, ref.slot) for ref in part.references if ref.judged}
    assert judged == {("brightness", "limit")}


def test_a_window_with_a_position_channel_is_judged_as_today() -> None:
    out_of_range = _tne_rule("sensor_out_of_range")
    mixed = ("servo3.position", "cam.brightness")
    bare = _tne_window(mixed, _tne_limits(brightness=True))

    assert each_mode(out_of_range.needs, bare.samples) == ()
    assert [name for _, name, *_ in _tne_rows(out_of_range, bare)] == ["position.limit"]
    assert judged_names(out_of_range.needs, out_of_range.judges, bare) == ()

    held = _tne_window(mixed, {**arm_envelopes(), **_tne_limits(brightness=True)})
    assert _tne_rows(out_of_range, held) == []
    assert judged_names(out_of_range.needs, out_of_range.judges, held) == ("position.limit",)


_TNE_TWO_BRIGHTNESS: Final = ("channel", "brightness", None, "one brightness channel, not 2")


def test_two_channels_of_a_quantity_leave_it_out_and_say_so() -> None:
    out_of_range = _tne_rule("sensor_out_of_range")
    doubled = _tne_window(("a.brightness", "b.brightness", "cam.frame_rate"))
    assert each_mode(out_of_range.needs, doubled.samples) == ("frame_rate",)
    assert _tne_rows(out_of_range, doubled)[0] == _TNE_TWO_BRIGHTNESS
    assert [name for _, name, *_ in _tne_rows(out_of_range, doubled)] == [
        "brightness",
        "frame_rate.limit",
    ]
    stated = _tne_window(tuple(doubled.samples), _tne_limits(brightness=True, frame_rate=True))
    assert judged_names(out_of_range.needs, out_of_range.judges, stated) == ("frame_rate.limit",)


def test_a_part_with_several_channels_of_every_measure_is_in_the_mode_and_asks_no_position() -> (
    None
):
    """Entry 29: a stereo camera onboarded as one part. By the contract's words a part with no
    position channel is not asked for position needs in the mode: it is told the real gap."""
    out_of_range, frozen = _tne_rule("sensor_out_of_range"), _tne_rule("sensor_frozen")
    alone = _tne_window(("a.brightness", "b.brightness"))
    assert each_mode(out_of_range.needs, alone.samples) == ()
    assert _tne_rows(out_of_range, alone) == [_TNE_TWO_BRIGHTNESS]
    assert unmet(out_of_range.needs, alone, judges=out_of_range.judges) == (
        "one brightness channel, not 2",
    )
    stereo = _tne_window(
        tuple(
            f"{side}.{q}" for q in ("brightness", "frame_rate", "frame_signature") for side in "ab"
        ),
        _tne_limits(brightness=True, frame_rate=True),
    )
    assert [text for *_, text in _tne_rows(out_of_range, stereo)] == [
        "one frame_rate channel, not 2",
        "one brightness channel, not 2",
    ]
    assert [text for *_, text in _tne_rows(frozen, stereo)] == [
        "one frame_signature channel, not 2"
    ]
    assert judged_names(out_of_range.needs, out_of_range.judges, stereo) == ()
    assert _judged_bounds(SIGNAL_RULES, stereo) == frozenset()
    assert out_of_range.evaluate(stereo) == []
    assert frozen.evaluate(stereo) == []


def test_a_part_with_no_channel_of_channels_or_of_each_is_outside_the_mode() -> None:
    """A velocity-only servo streams no measure: it is asked for its position needs as today."""
    out_of_range, frozen = _tne_rule("sensor_out_of_range"), _tne_rule("sensor_frozen")
    velocity = _tne_window(("servo3.commanded_velocity",))
    assert each_mode(out_of_range.needs, velocity.samples) == ()
    assert [name for _, name, *_ in _tne_rows(out_of_range, velocity)] == [
        "position",
        "position.limit",
    ]
    assert [name for _, name, *_ in _tne_rows(frozen, velocity)] == [
        "position",
        "commanded_position",
    ]


# ---------------------------------------------------------------------------- the actuator, frozen

_TNE_VELOCITY_SET_IN: Final = (
    "the part's limits (`velocity_max`) in the part's config or its library definition"
)
#: What every signal rule lacked on the fake arm's servo 3 with its envelopes, before `each`.
_TNE_FULL_ROWS: Final = [
    [
        "command_rate_exceeds_limit",
        "channel",
        "commanded_velocity",
        None,
        "commanded_velocity channel",
    ],
    [
        "command_rate_exceeds_limit",
        "fact",
        "velocity.limit",
        _TNE_VELOCITY_SET_IN,
        f"velocity.limit (set it in {_TNE_VELOCITY_SET_IN})",
    ],
    ["body_lag", "relation", "mates_with", None, "mates_with relation"],
    ["body_lag", "relation", "mounts", None, "mounts relation"],
    ["controller_reset_under_load", "channel", "reset_count", None, "reset_count channel"],
]
#: The same with only a position channel and no envelope: (rule, kind, name, set_in, text) of
#: every row, as JSON, digested (29 rows; the names are listed below for a reader).
_TNE_BARE_DIGEST: Final = "55e38a91797406878de2a9b476b7d8178298a7ac428449e44404628e3b1bb942"
_TNE_BARE_NAMES: Final = [
    ("command_exceeds_limit", "commanded_position"),
    ("command_exceeds_limit", "position.limit"),
    ("command_rate_exceeds_limit", "commanded_velocity"),
    ("command_rate_exceeds_limit", "velocity.limit"),
    ("tracking_error_stall", "commanded_position"),
    ("tracking_error_stall", "current"),
    ("tracking_error_stall", "current.warn"),
    ("tracking_error_slip", "commanded_position"),
    ("tracking_error_slip", "current"),
    ("tracking_error_slip", "current.nominal"),
    ("tracking_oscillation", "commanded_position"),
    ("tracking_oscillation", "current"),
    ("body_lag", "commanded_position"),
    ("body_lag", "mates_with"),
    ("body_lag", "mounts"),
    ("current_over_rating", "current"),
    ("current_over_rating", "current.limit"),
    ("rail_sag_correlated", "current"),
    ("rail_sag_correlated", "voltage"),
    ("rail_sag_correlated", "current.nominal"),
    ("controller_reset_under_load", "reset_count"),
    ("controller_reset_under_load", "current"),
    ("controller_reset_under_load", "current.nominal"),
    ("sensor_frozen", "commanded_position"),
    ("sensor_out_of_range", "position.limit"),
    ("temp_trend_to_limit", "temperature"),
    ("temp_trend_to_limit", "temperature.limit"),
    ("time_to_limit", "current"),
    ("time_to_limit", "current.limit"),
]


def _tne_all_rows(window: WindowContext) -> list[list[str | None]]:
    return [
        [row.rule_id, row.kind, row.name, row.set_in, row.text]
        for rule in SIGNAL_RULES
        for row in unmet_needs(rule.needs, window, rule_id=rule.rule_id, judges=rule.judges)
    ]


def test_an_actuators_unmet_rows_judged_names_and_texts_are_unchanged() -> None:
    full = _tne_window(_TNE_ARM, arm_envelopes())
    assert _tne_all_rows(full) == _TNE_FULL_ROWS
    assert _judged_bounds(SIGNAL_RULES, full) == {"current.limit", "position.limit"}
    judged = {
        rule.rule_id: names
        for rule in SIGNAL_RULES
        if (names := judged_names(rule.needs, rule.judges, full))
    }
    assert judged == {
        "sensor_out_of_range": ("position.limit",),
        "current_over_rating": ("current.limit",),
    }

    bare = _tne_window(("servo3.position",))
    rows = _tne_all_rows(bare)
    assert [(row[0], row[2]) for row in rows] == _TNE_BARE_NAMES
    assert hashlib.sha256(json.dumps(rows).encode()).hexdigest() == _TNE_BARE_DIGEST
    assert _judged_bounds(SIGNAL_RULES, bare) == frozenset()


# ---------------------------------------------------------------------------- the contract


@pytest.mark.parametrize("rule_id", sorted(RULES_BY_ID))
def test_every_matrix_rule_leaves_each_empty_and_its_needs_still_validate(rule_id: str) -> None:
    needs = RULES_BY_ID[rule_id].needs
    assert needs.each == ()
    assert Needs.model_validate(needs.model_dump()) == needs


def test_only_the_two_sensor_rules_set_each() -> None:
    assert {rule.rule_id: rule.needs.each for rule in SIGNAL_RULES if rule.needs.each} == {
        "sensor_out_of_range": ("frame_rate", "brightness", "closest_range"),
        "sensor_frozen": ("frame_signature",),
    }
