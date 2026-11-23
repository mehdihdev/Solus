"""SOLUSDEV-326 P7-T3: the four vendor-free bus checks and the range tracker, over a fake BusOps."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from livebench.hardware.bus_checks import MOVED_TICKS, RangeTracker, run_check
from livebench.hardware.bus_ops import CalibrationValues, FieldRule, Reply, ReplyClass, WriteResult

SERVO = 777
RES = 4096


class FakeOps:
    """A vendor-free bus: `bus` maps id -> (reply class, model); positions are a queue per id."""

    def __init__(self, bus: dict[int, tuple[ReplyClass, int | None]] | None = None) -> None:
        self.bus = bus or {}
        self.positions: dict[int, list[int]] = {}
        self.torque: dict[int, int] = {}
        self.shared: set[int] = set()
        self.position_reads: list[int] = []

    def rules(self) -> Mapping[str, FieldRule]:
        return {}

    def scan(self, ids: Sequence[int]) -> list[Reply]:
        # mirrors the real scan: the model is read from any motor that answered at all
        answered = ("clean", "error_flagged")
        return [
            Reply(i, self.bus[i][0], self.bus[i][1] if self.bus[i][0] in answered else None)
            for i in ids
            if i in self.bus
        ]

    def collides(self, servo_id: int) -> bool:
        return servo_id in self.shared

    def read(self, servo_id: int, name: str) -> int | None:
        if name == "model":
            return SERVO
        if name == "torque_enable":
            return self.torque.get(servo_id)
        queue = self.positions.get(servo_id, [])
        self.position_reads.append(servo_id)
        return queue.pop(0) if len(queue) > 1 else (queue[0] if queue else None)

    def model_label(self, model: int) -> str | None:
        return {SERVO: "ST-3215 servo", 5: "XL-330 servo"}.get(model)

    def resolution(self, model: int) -> int:
        return RES

    def write(self, servo_id: int, field: str, value: int) -> WriteResult:
        raise AssertionError("checks never write")

    def calibration_blocker(self, servo_id: int) -> str | None:
        return None

    def calibration(
        self, middle: Any, offsets: Any, ranges: Any, wrapped: Any = ()
    ) -> dict[int, CalibrationValues]:
        return {}

    def apply_calibration(self, servo_id: int, values: CalibrationValues) -> WriteResult:
        raise AssertionError("checks never write")

    def close(self) -> None:
        return None


def _lone(ops: FakeOps, **params: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"ids": list(range(1, 13)), "not_ids": [], "models": [SERVO]}
    return dict(run_check(ops, "exactly_one_responder", {**base, **params}, RangeTracker()))


def _fits(result: Mapping[str, Any]) -> bool:
    return len(result["line"]) <= 120


def test_exactly_one_ok_names_id_and_model() -> None:
    result = _lone(FakeOps({1: ("clean", SERVO)}))
    assert result["ok"] and result["line"] == "1 motor seen at ID 1 · ST-3215 servo"
    assert (result["done"], result["total"]) == (1, 1)
    assert result["responders"] == [{"id": 1, "model": SERVO, "label": "ST-3215 servo"}]


def test_exactly_one_none_answers() -> None:
    result = _lone(FakeOps())
    assert not result["ok"] and result["line"] == "No motor answers yet"
    assert result["responders"] == []


def test_exactly_one_two_answer() -> None:
    result = _lone(FakeOps({1: ("clean", SERVO), 4: ("clean", SERVO)}))
    assert not result["ok"]
    assert result["line"] == "2 motors answer (IDs 1, 4): connect only one"


def test_exactly_one_garbled_is_a_collision_of_replies() -> None:
    result = _lone(FakeOps({1: ("clean", SERVO), 2: ("garbled", None)}))
    assert result["line"] == "Replies collided: more than one motor is answering"


def test_exactly_one_error_flagged_counts_and_notes_the_fault() -> None:
    result = _lone(FakeOps({3: ("error_flagged", SERVO)}))
    assert result["ok"] and "it reports a fault" in result["line"]
    assert "unknown model" not in result["line"] and "ST-3215" in result["line"]
    two = _lone(FakeOps({3: ("error_flagged", SERVO), 4: ("clean", SERVO)}))
    assert two["line"].startswith("2 motors answer")


def test_exactly_one_already_assigned_names_the_joint() -> None:
    ops = FakeOps({6: ("clean", SERVO)})
    result = _lone(ops, not_ids=[5, 6], names=["wrist_roll", "gripper"])
    assert not result["ok"]
    assert result["line"] == "The motor at ID 6 is gripper, already set: connect the next one"


def test_exactly_one_collision() -> None:
    ops = FakeOps({1: ("clean", SERVO)})
    ops.shared = {1}
    assert _lone(ops)["line"] == "Two motors share ID 1: connect only one"


def test_exactly_one_wrong_model() -> None:
    result = _lone(FakeOps({1: ("clean", 5)}))
    assert result["line"] == "The motor at ID 1 is a XL-330 servo, not a ST-3215 servo"
    assert "model 99" in _lone(FakeOps({1: ("clean", 99)}))["line"]


def _same_set(ops: FakeOps, **params: Any) -> dict[str, Any]:
    names = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
    base: dict[str, Any] = {"expected": [1, 2, 3, 4, 5, 6], "models": [SERVO], "names": names}
    return dict(run_check(ops, "responders_equal", {**base, **params}, RangeTracker()))


def _six_arm(skip: int | None = None, **extra: tuple[ReplyClass, int | None]) -> FakeOps:
    bus: dict[int, tuple[ReplyClass, int | None]] = {
        i: ("clean", SERVO) for i in range(1, 7) if i != skip
    }
    return FakeOps({**bus, **{int(k[1:]): v for k, v in extra.items()}})


def test_responders_equal_all_present() -> None:
    result = _same_set(_six_arm())
    assert result["ok"] and result["line"] == "6 of 6 answer, IDs 1 to 6"
    assert (result["done"], result["total"]) == (6, 6)
    assert len(result["responders"]) == 6


def test_responders_equal_missing_and_extra() -> None:
    result = _same_set(_six_arm(skip=3, i9=("clean", SERVO)))
    assert not result["ok"]
    assert result["line"] == (
        "5 of 6 answer; missing elbow_flex (ID 3); an extra motor answers at ID 9"
    )
    assert (result["done"], result["total"]) == (5, 6)


def test_responders_equal_garbled_and_wrong_model() -> None:
    assert not _same_set(_six_arm(i9=("garbled", None)))["ok"]
    result = _same_set(FakeOps({**_six_arm().bus, 2: ("clean", 5)}))
    assert not result["ok"] and "ID 2 is a XL-330 servo" in result["line"]


def test_torque_is_off() -> None:
    ops = FakeOps()
    ops.torque = {i: 0 for i in range(1, 7)}
    ids = {"ids": [1, 2, 3, 4, 5, 6]}
    ok = dict(run_check(ops, "torque_is_off", ids, RangeTracker()))
    assert ok["ok"] and ok["line"] == "torque off on 6 motors"
    ops.torque.update({2: 1, 3: 1})
    on = dict(run_check(ops, "torque_is_off", ids, RangeTracker()))
    assert not on["ok"] and on["line"] == "torque is on at IDs 2, 3"
    assert (on["done"], on["total"]) == (4, 6)


def test_torque_is_off_says_a_silent_motor_did_not_answer() -> None:
    ops = FakeOps()
    ops.torque = {1: 0, 3: 0, 4: 1}  # 2 is silent
    result = dict(run_check(ops, "torque_is_off", {"ids": [1, 2, 3, 4]}, RangeTracker()))
    assert not result["ok"]
    assert result["line"] == "no answer from ID 2; torque is on at ID 4"
    only = dict(run_check(ops, "torque_is_off", {"ids": [9]}, RangeTracker()))
    assert only["line"] == "no answer from ID 9"


def _moved_check(ops: FakeOps, tracker: RangeTracker, **params: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"ids": [1, 2, 3, 4, 5], "names": ["a", "b", "c", "d", "e"]}
    return dict(run_check(ops, "joint_moved", {**base, **params}, tracker))


def test_joint_moved_progress_line_and_one_read_per_id_per_call() -> None:
    ops, tracker = FakeOps(), RangeTracker()
    ops.positions = {1: [0, 500], 2: [0, 500], 3: [0, 50], 4: [10], 5: [10]}
    first = _moved_check(ops, tracker)
    assert ops.position_reads == [1, 2, 3, 4, 5]
    assert not first["ok"] and first["line"] == "5 not moved yet"
    second = _moved_check(ops, tracker)
    assert second["line"] == "a and b done · c moving · 2 not moved yet"
    assert (second["done"], second["total"]) == (2, 5)
    assert len(ops.position_reads) == 10


def test_joint_moved_threshold_knob_and_default() -> None:
    assert MOVED_TICKS == 200
    ops, tracker = FakeOps(), RangeTracker()
    ops.positions = {1: [0, 50]}
    one = {"ids": [1], "names": ["a"]}
    _moved_check(ops, tracker, **one, threshold=40)
    assert _moved_check(ops, tracker, **one, threshold=40)["ok"]
    assert not _moved_check(ops, tracker, **one, threshold=60)["ok"]


def test_joint_moved_wrap_counts_as_moved_and_all_done_is_ok() -> None:
    ops, tracker = FakeOps(), RangeTracker()
    ops.positions = {1: [2000, -2000]}  # a jump of more than half a turn
    one = {"ids": [1], "names": ["a"]}
    _moved_check(ops, tracker, **one)
    result = _moved_check(ops, tracker, **one)
    assert result["ok"] and result["line"] == "a done"
    assert tracker.ranges()[1] == (-2000, 2000, True)


def test_joint_moved_line_is_shortened_to_fit() -> None:
    ids = list(range(1, 13))
    names = [f"a_very_long_joint_name_number_{i}" for i in ids]
    ops, tracker = FakeOps(), RangeTracker()
    ops.positions = {i: [0, 500] if i < 7 else [0, 5] for i in ids}
    _moved_check(ops, tracker, ids=ids, names=names)
    result = _moved_check(ops, tracker, ids=ids, names=names)
    assert _fits(result) and result["line"] == "6 done · 6 moving"


def test_range_tracker_min_max_and_wrapped() -> None:
    tracker = RangeTracker()
    for position in (10, -30, 40):
        tracker.add(1, position, RES)
    assert tracker.ranges() == {1: (-30, 40, False)}


def test_unknown_check_and_bad_ids_are_refused() -> None:
    ops = FakeOps()
    with pytest.raises(ValueError, match="unknown check"):
        run_check(ops, "position_near", {}, RangeTracker())
    for bad in ({"ids": "123"}, {"ids": [999]}, {"ids": [True]}, {"ids": list(range(40))}, {}):
        with pytest.raises(ValueError):
            run_check(ops, "torque_is_off", bad, RangeTracker())


def test_every_line_fits_the_budget() -> None:
    ops = FakeOps({i: ("clean", SERVO) for i in range(1, 13)})
    assert _fits(_lone(ops, not_ids=[1], names={"1": "x" * 300}))
    assert _fits(_same_set(ops, names=["n" * 200] * 6, expected=[1, 2, 3, 50, 51, 52]))
