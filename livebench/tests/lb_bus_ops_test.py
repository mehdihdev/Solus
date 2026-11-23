"""The bus seam (SOLUSDEV-326 P7-T1): constants, rule_refusal, refusals, and Protocol fit."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

from livebench.hardware.bus_ops import (
    CHECKS,
    READ_NAMES,
    WRITE_FIELDS,
    BusHandle,
    BusOps,
    BusRefused,
    BusUncertain,
    CalibrationValues,
    CheckWire,
    FieldRule,
    Reply,
    WriteResult,
    WriteWire,
    rule_refusal,
)


def _field_rule(**kw: object) -> FieldRule:
    base: dict[str, object] = {
        "field": "baud",
        "area": "eeprom",
        "allowed": None,
        "low": None,
        "high": None,
        "models": frozenset({1}),
        "precondition": None,
        "consequence": "changes the speed the servo talks at",
    }
    return FieldRule(**{**base, **kw})  # type: ignore[arg-type]


def test_constants_exact() -> None:
    assert WRITE_FIELDS == (
        "id",
        "baud",
        "torque_enable",
        "homing_offset",
        "min_limit",
        "max_limit",
    )
    assert READ_NAMES == (
        "model",
        "position",
        "torque_enable",
        "homing_offset",
        "min_limit",
        "max_limit",
    )
    assert CHECKS == ("exactly_one_responder", "responders_equal", "torque_is_off", "joint_moved")


def test_rule_refusal_allowed_set() -> None:
    rule = _field_rule(allowed=frozenset({1, 2}))
    assert rule_refusal(rule, 1) is None
    words = rule_refusal(rule, 3)
    assert words is not None and "baud" in words and "1, 2" in words


def test_rule_refusal_bounds() -> None:
    rule = _field_rule(low=0, high=10)
    assert rule_refusal(rule, 0) is None
    assert rule_refusal(rule, 10) is None
    low = rule_refusal(rule, -1)
    high = rule_refusal(rule, 11)
    assert low is not None and "0" in low
    assert high is not None and "10" in high


def test_rule_refusal_half_open_and_unbounded() -> None:
    assert rule_refusal(_field_rule(), 10**9) is None
    assert rule_refusal(_field_rule(low=5), 4) is not None
    assert rule_refusal(_field_rule(low=5), 10**9) is None
    assert rule_refusal(_field_rule(high=5), -(10**9)) is None
    assert rule_refusal(_field_rule(high=5), 6) is not None


def test_bus_refused_fields() -> None:
    err = BusRefused("many_responders", "Two servos answered.")
    assert err.reason == "many_responders" and err.words == "Two servos answered."
    assert str(err) == "Two servos answered."


def test_bus_uncertain_fields() -> None:
    err = BusUncertain("Unsure.", ("id",))
    assert err.words == "Unsure." and err.may_have_changed == ("id",)


class _FakeOps:
    def rules(self) -> Mapping[str, FieldRule]:
        return {"baud": _field_rule()}

    def scan(self, ids: Sequence[int]) -> list[Reply]:
        return [Reply(servo_id=i, reply="clean", model=1) for i in ids]

    def collides(self, servo_id: int) -> bool:
        return False

    def read(self, servo_id: int, name: str) -> int | None:
        return None

    def model_label(self, model: int) -> str | None:
        return None

    def resolution(self, model: int) -> int:
        return 4096

    def write(self, servo_id: int, field: str, value: int) -> WriteResult:
        return WriteResult(servo_id, field, 0, value, True, False, "clean", ())

    def calibration_blocker(self, servo_id: int) -> str | None:
        return None

    def calibration(
        self,
        middle: Mapping[int, int],
        offsets: Mapping[int, int],
        ranges: Mapping[int, tuple[int, int]],
        wrapped: Collection[int] = (),
    ) -> dict[int, CalibrationValues]:
        return {}

    def apply_calibration(self, servo_id: int, values: CalibrationValues) -> WriteResult:
        return self.write(servo_id, "homing_offset", values["homing_offset"])

    def close(self) -> None:
        return None


class _FakeHandle:
    device_ref = "dev"

    def rules(self) -> dict[str, dict[str, object]]:
        return {}

    def check(self, name: str, params: dict[str, object]) -> CheckWire:
        return {"ok": True, "line": "", "done": 1, "total": 1, "responders": []}

    def record(self, kind: str, ids: Sequence[int]) -> dict[str, object]:
        return {}

    def write(self, servo_id: int | None, field: str, value: int) -> WriteWire:
        return {
            "id": 1,
            "field": field,
            "before": 0,
            "after": value,
            "verified": True,
            "skipped": False,
            "reply": "clean",
            "steps": [],
        }

    def calibration(self) -> dict[str, CalibrationValues]:
        return {}

    def apply_calibration(self, servo_id: int, values: CalibrationValues) -> WriteWire:
        return self.write(servo_id, "homing_offset", values["homing_offset"])

    def close(self) -> None:
        return None


def test_fakes_satisfy_protocols() -> None:
    ops: BusOps = _FakeOps()
    handle: BusHandle = _FakeHandle()
    assert ops.scan([3])[0].servo_id == 3
    assert handle.write(None, "id", 2)["after"] == 2
