"""Plan derivation: Solus derives every name, ID and check; the model sends none (P7-T6)."""

from __future__ import annotations

from typing import Any

import pytest
from livebench.hardware.bus_ops import FieldRule
from solus_api.hardware.guided_plan import GuidedPlan, PlanRefused, derive_plan

NAMES = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
TABLE = [{"name": n, "id": i + 1, "model": 777} for i, n in enumerate(NAMES)]
RULES = {
    "id": FieldRule("id", "eeprom", None, 1, 253, frozenset({777}), "sole_responder", "x"),
    "torque_enable": FieldRule(
        "torque_enable", "ram", frozenset({0}), None, None, frozenset({777}), None, "y"
    ),
}


def raw_step(**kw: Any) -> dict[str, Any]:
    return {"title": "Do it", "say": "Please do it.", "primary": "Done", **kw}


def derive_it(steps: Any, table: Any = TABLE, rules: Any = RULES) -> GuidedPlan:
    return derive_plan(steps, table, rules, device_label="USB adapter")


def why_refused(steps: Any, **kw: Any) -> str:
    with pytest.raises(PlanRefused) as err:
        derive_it(steps, **kw)
    return err.value.words


def test_six_id_steps_are_derived_from_the_table() -> None:
    p = derive_it(
        [
            raw_step(write="set_id", motor=n, primary="x", check="torque_is_off")
            for n in reversed(NAMES)
        ]
    )
    assert p.summary_title == "Approve: set 6 motor IDs"
    assert p.receipt == "6 motor IDs set"
    assert p.totals == {"writes": 6, "motors": 6}
    s = p.steps[2]  # highest ID first: gripper 6, wrist_roll 5, wrist_flex 4
    assert s.primary == "Set it to ID 4" and s.secondary == "Stop"
    assert s.line == "Writes ID 4 to this motor's memory."
    assert s.write is not None and (s.write.field, s.write.targets, s.write.value) == (
        "id",
        "sole",
        4,
    )
    assert s.check is not None and s.check.name == "exactly_one_responder"
    assert s.check.params == {"ids": list(range(1, 13)), "not_ids": [5, 6], "models": [777]}
    assert p.steps[0].check.params["not_ids"] == []  # type: ignore[union-attr]


def test_ids_beyond_twelve_join_the_scan() -> None:
    table = [{"name": "a", "id": 20, "model": 777}]
    p = derive_it([raw_step(write="set_id", motor="a")], table)
    assert p.steps[0].check.params["ids"] == [*range(1, 13), 20]  # type: ignore[union-attr]


def test_torque_off_and_calibrate() -> None:
    p = derive_it(
        [
            raw_step(write="torque_off"),
            raw_step(record="middle"),
            raw_step(record="range", check="exactly_one_responder"),
        ]
    )
    assert p.summary_title == "Approve: turn torque off and calibrate"
    assert p.receipt == "calibration readings taken" and p.calibrates
    off, mid, rng = p.steps
    assert off.primary == "Turn torque off"
    assert off.line == "Turns torque off on 6 motors: the arm goes limp and can fall; hold it."
    assert off.check is not None and off.check.name == "responders_equal"
    assert off.check.params == {"expected": [1, 2, 3, 4, 5, 6]}
    assert (
        off.write is not None and off.write.targets == (1, 2, 3, 4, 5, 6) and off.write.value == 0
    )
    assert mid.check is not None and mid.check.name == "torque_is_off"
    assert rng.check is not None and rng.check.name == "joint_moved"
    assert rng.check.params["names"] == NAMES


def test_plain_steps_and_titles() -> None:
    p = derive_it([raw_step(check="responders_equal"), raw_step(alternative="Skip")] * 2)
    assert p.summary_title == "Approve: 4 guided steps"
    assert p.steps[0].check is not None and p.steps[0].check.params == {
        "expected": [1, 2, 3, 4, 5, 6]
    }
    assert p.steps[1].check is None and p.steps[1].secondary == "Skip"
    assert derive_it([raw_step(check="torque_is_off")]).steps[0].secondary == "Stop"
    plain = derive_it([raw_step(check="exactly_one_responder"), raw_step(check="joint_moved")])
    assert plain.steps[0].check is not None and plain.steps[0].check.params["models"] == [777]
    assert plain.steps[1].check is not None and plain.steps[1].check.params["names"] == NAMES


def test_a_step_without_check_needs_no_table() -> None:
    assert derive_it([raw_step()], None).steps[0].check is None


@pytest.mark.parametrize(
    "extra", [{"check": "responders_equal"}, {"record": "middle"}, {"write": "torque_off"}]
)
def test_steps_that_check_write_or_record_need_a_table(extra: dict[str, Any]) -> None:
    words = "This step needs the robot's motors: authorize its config first."
    assert why_refused([raw_step(**extra)], table=None) == words
    assert why_refused([raw_step(**extra)], table=[]) == words


def test_step_count_bounds() -> None:
    assert "1 to 16" in why_refused([])
    assert "17" in why_refused([raw_step()] * 17)
    assert len(derive_it([raw_step()] * 16).steps) == 16
    assert why_refused("nope")


def test_unknown_motor_and_duplicate_set_id() -> None:
    assert "not in this robot's motor table" in why_refused(
        [raw_step(write="set_id", motor="ghost")]
    )
    assert "not in this robot's motor table" in why_refused([raw_step(write="set_id")])
    assert "already has a set-ID" in why_refused([raw_step(write="set_id", motor="gripper")] * 2)


def test_rule_refusals_use_the_rules_words() -> None:
    bad = [{"name": "a", "id": 254, "model": 777}]
    words = why_refused([raw_step(write="set_id", motor="a")], table=bad)
    assert words == "id cannot be above 253; 254 is too high."
    no_torque = {"id": RULES["id"]}
    cannot = "Solus cannot write to this device's bus."
    assert why_refused([raw_step(write="torque_off")], rules=no_torque) == cannot
    wide = {
        **RULES,
        "torque_enable": FieldRule(
            "torque_enable", "ram", frozenset({1}), None, None, frozenset(), None, ""
        ),
    }
    assert "can only be one of 1" in why_refused([raw_step(write="torque_off")], rules=wide)


def test_alternative_on_a_write_step_refused() -> None:
    assert "second button is Stop" in why_refused(
        [raw_step(write="torque_off", alternative="Skip")]
    )


def test_write_and_record_together_and_motor_on_other_steps() -> None:
    assert "not both" in why_refused([raw_step(write="torque_off", record="middle")])
    assert "only a set_id" in why_refused([raw_step(motor="gripper")])


def test_record_ordering() -> None:
    assert "after the middle" in why_refused([raw_step(record="range")])
    assert "once" in why_refused([raw_step(record="middle")] * 2)
    twice = [raw_step(record="middle"), raw_step(record="range"), raw_step(record="range")]
    assert "after the middle" in why_refused(twice)
    assert "after the middle" in why_refused([raw_step(record="range"), raw_step(record="middle")])


@pytest.mark.parametrize(
    "bad",
    [
        {"title": "x" * 61},
        {"title": "one two three four five six seven eight nine"},
        {"title": ""},
        {"title": "multi\nline"},
        {"title": "bell\x07"},
        {"title": "line sep"},
        {"title": 5},
        {"say": "y" * 241},
        {"say": "a\r\nb"},
        {"primary": "p" * 25},
        {"primary": None},
        {"alternative": "q" * 25},
        {"alternative": "a\tb"},
        {"check": "position_near"},
        {"write": "set_baud"},
        {"record": "all"},
        {"sneaky": 1},
    ],
)
def test_text_and_field_validation(bad: dict[str, Any]) -> None:
    assert why_refused([{**raw_step(), **bad}])


def test_limits_are_inclusive() -> None:
    ok = raw_step(title="a b c d e f g h", say="s" * 240, primary="p" * 24, alternative="q" * 24)
    assert derive_it([ok]).steps[0].secondary == "q" * 24
    assert derive_it([raw_step(title="t" * 60)])


def test_non_mapping_step_refused() -> None:
    assert why_refused(["do it"])


def test_body_names_the_device() -> None:
    assert "USB adapter" in derive_it([raw_step()], None).body


def test_ids_are_set_from_the_highest_to_the_lowest() -> None:
    """A new motor answers at ID 1, so an already-set ID 1 cannot be told from it (P7-T18)."""
    words = why_refused([raw_step(write="set_id", motor=n) for n in NAMES])
    assert "from the highest to the lowest" in words
