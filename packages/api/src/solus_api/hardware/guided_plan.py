"""Guided-step plan derivation (SOLUSDEV-326 P7-T6).

SOL proposes raw steps; Solus derives every name, ID, check parameter and button from the motor
table and the driver's static rules, never from the model. Pure: no I/O, no database, no agents.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

MAX_STEPS = 16
MAX_TITLE_CHARS = 60
MAX_TITLE_WORDS = 8
MAX_SAY_CHARS = 240
MAX_LABEL_CHARS = 24
SCAN_IDS = tuple(range(1, 13))
STOP_LABEL = "Stop"
NEEDS_TABLE = "This step needs the robot's motors: authorize its config first."
_KEYS = {"title", "say", "check", "write", "motor", "record", "primary", "alternative"}
_WRITES = ("set_id", "torque_off")
_RECORDS = ("middle", "range")
_FORCED_BY_RECORD = {"middle": "torque_is_off", "range": "joint_moved"}
_BAD_CATEGORIES = {"Cc", "Cf", "Zl", "Zp"}


class PlanRefused(Exception):  # noqa: N818 - parallels BusRefused
    def __init__(self, words: str) -> None:
        super().__init__(words)
        self.words = words


@dataclass(frozen=True)
class StepCheck:
    name: str
    params: dict[str, Any]


@dataclass(frozen=True)
class StepWrite:
    field: str
    targets: tuple[int, ...] | str  # ids, or "sole" = the sole responder of the check
    value: int


@dataclass(frozen=True)
class GuidedStep:
    title: str
    say: str
    check: StepCheck | None
    write: StepWrite | None
    record: str | None
    primary: str
    secondary: str
    line: str | None


@dataclass(frozen=True)
class GuidedPlan:
    steps: tuple[GuidedStep, ...]
    motors: tuple[tuple[str, int, int | None], ...]  # (name, id, model)
    writes: int
    summary_title: str
    body: str
    receipt: str

    @property
    def totals(self) -> dict[str, int]:
        return {"writes": self.writes, "motors": len(self.motors)}

    @property
    def calibrates(self) -> bool:
        return {s.record for s in self.steps} >= set(_RECORDS)


def _clean_line(value: object, label: str, limit: int, words: int | None = None) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PlanRefused(f"A step's {label} must be a non-empty line of text.")
    if len(value) > limit or (words is not None and len(value.split()) > words):
        suffix = f" and {words} words" if words else ""
        raise PlanRefused(f"A step's {label} is limited to {limit} characters{suffix}.")
    if any(unicodedata.category(c) in _BAD_CATEGORIES for c in value):
        raise PlanRefused(f"A step's {label} must be one line without control characters.")
    return value


def _rule_words(rules: Mapping[str, Any], field: str, value: int) -> str | None:
    rule = rules.get(field)
    if rule is None:
        return "Solus cannot write to this device's bus."
    from livebench.hardware.bus_ops import rule_refusal  # lazy: livebench is never a declared dep

    return rule_refusal(rule, value)


class _PlanWalk:
    """Walks the steps in order, remembering what earlier steps did."""

    def __init__(self, table: list[Mapping[str, Any]] | None, rules: Mapping[str, Any]) -> None:
        self.table, self.rules = table, rules
        self.ids = [m["id"] for m in table or ()]
        self.set_motors: set[str] = set()
        self.set_ids: list[int] = []
        self.recorded: list[str] = []

    def need_table(self) -> list[Mapping[str, Any]]:
        if not self.table:
            raise PlanRefused(NEEDS_TABLE)
        return self.table

    def step(self, index: int, raw: object) -> GuidedStep:
        if not isinstance(raw, Mapping) or set(raw) - _KEYS:
            raise PlanRefused(f"Step {index + 1} has a field Solus does not know.")
        title = _clean_line(raw.get("title"), "title", MAX_TITLE_CHARS, MAX_TITLE_WORDS)
        say = _clean_line(raw.get("say"), "text", MAX_SAY_CHARS)
        write, record, alt = raw.get("write"), raw.get("record"), raw.get("alternative")
        if write is not None and write not in _WRITES:
            raise PlanRefused(f"Step {index + 1}: write must be one of {', '.join(_WRITES)}.")
        if record is not None and record not in _RECORDS:
            raise PlanRefused(f"Step {index + 1}: record must be one of {', '.join(_RECORDS)}.")
        if write and record:
            raise PlanRefused(f"Step {index + 1} either writes or records, not both.")
        if raw.get("motor") is not None and write != "set_id":
            raise PlanRefused(f"Step {index + 1}: only a set_id step names a motor.")
        if write and alt is not None:
            raise PlanRefused("A step that writes has no alternative: its second button is Stop.")
        check, spec, primary, line = self._derive(raw, write, record)
        if primary is None:
            primary = _clean_line(raw.get("primary"), "primary button", MAX_LABEL_CHARS)
        secondary = STOP_LABEL if alt is None else _clean_line(alt, "alternative", MAX_LABEL_CHARS)
        return GuidedStep(title, say, check, spec, record, primary, secondary, line)

    def _derive(
        self, raw: Mapping[str, Any], write: object, record: object
    ) -> tuple[StepCheck | None, StepWrite | None, str | None, str | None]:
        name = raw.get("check")
        if name is not None:
            from livebench.hardware.bus_ops import CHECKS  # lazy, see _rule_words

            if name not in CHECKS:
                raise PlanRefused(f"check must be one of {', '.join(CHECKS)}.")
        if write == "set_id":
            return self._set_id(raw.get("motor"))
        if write == "torque_off":
            table = self.need_table()
            if bad := _rule_words(self.rules, "torque_enable", 0):
                raise PlanRefused(bad)
            line = (
                f"Turns torque off on {len(table)} motors: the arm goes limp and can fall; hold it."
            )
            return (
                StepCheck("responders_equal", {"expected": list(self.ids)}),
                StepWrite("torque_enable", tuple(self.ids), 0),
                "Turn torque off",
                line,
            )
        if record:
            self._record(str(record))
            name = _FORCED_BY_RECORD[str(record)]
        if name is None:
            return None, None, None, None
        return StepCheck(name, self._plain_params(name)), None, None, None

    def _plain_params(self, name: str) -> dict[str, Any]:
        table = self.need_table()
        if name == "exactly_one_responder":
            models = sorted({m["model"] for m in table if m["model"] is not None})
            return {"ids": sorted({*SCAN_IDS, *self.ids}), "not_ids": [], "models": models}
        if name == "joint_moved":
            return {"ids": list(self.ids), "names": [m["name"] for m in table]}
        if name == "responders_equal":
            return {"expected": list(self.ids)}
        return {"ids": list(self.ids)}

    def _set_id(self, name: object) -> tuple[StepCheck, StepWrite, str, str]:
        motor = next((m for m in self.need_table() if m["name"] == name), None)
        if motor is None:
            raise PlanRefused("That motor is not in this robot's motor table.")
        if motor["name"] in self.set_motors:
            raise PlanRefused(f"Motor {motor['name']} already has a set-ID step.")
        value = motor["id"]
        if bad := _rule_words(self.rules, "id", value):
            raise PlanRefused(bad)
        if self.set_ids and value > min(self.set_ids):
            # A new motor answers at ID 1, so an already-set ID 1 cannot be told from it: IDs go
            # from the highest to the lowest, ID 1 last.
            raise PlanRefused(
                "Set the motors' IDs from the highest to the lowest (gripper first, ID 1 last): "
                "a new motor answers at ID 1."
            )
        params = {
            "ids": sorted({*SCAN_IDS, *self.ids}),
            "not_ids": sorted(self.set_ids),
            "models": [motor["model"]],
        }
        self.set_motors.add(motor["name"])
        self.set_ids.append(value)
        return (
            StepCheck("exactly_one_responder", params),
            StepWrite("id", "sole", value),
            f"Set it to ID {value}",
            f"Writes ID {value} to this motor's memory.",
        )

    def _record(self, record: str) -> None:
        self.need_table()
        if record == "middle" and "middle" in self.recorded:
            raise PlanRefused("A plan records the middle once.")
        if record == "range" and ("range" in self.recorded or "middle" not in self.recorded):
            raise PlanRefused("Record the range once, after the middle.")
        self.recorded.append(record)


def derive_plan(
    steps: object,
    motors: Sequence[Mapping[str, Any]] | None,
    rules: Mapping[str, Any],
    *,
    device_label: str,
) -> GuidedPlan:
    if not isinstance(steps, Sequence) or isinstance(steps, str | bytes):
        raise PlanRefused("Steps must be a list.")
    if not 1 <= len(steps) <= MAX_STEPS:
        raise PlanRefused(f"A plan has 1 to {MAX_STEPS} steps; this one has {len(steps)}.")
    table = list(motors) if motors else None
    walk = _PlanWalk(table, rules)
    derived = tuple(walk.step(i, raw) for i, raw in enumerate(steps))
    writes = sum(1 for s in derived if s.write)
    id_writes = len(walk.set_ids)
    calibrates = {s.record for s in derived} >= set(_RECORDS)
    torque = any(s.write and s.write.field == "torque_enable" for s in derived)
    receipt = "calibration readings taken" if calibrates else "guided steps finished"
    if id_writes and id_writes == writes:
        title, receipt = f"Approve: set {id_writes} motor IDs", f"{id_writes} motor IDs set"
    elif torque and calibrates:
        title = "Approve: turn torque off and calibrate"
    else:
        title = f"Approve: {len(derived)} guided steps"
    body = (
        f"{len(derived)} guided steps on {device_label}, {writes} of them writing to a motor. "
        "Each step asks again before it does anything."
    )
    motor_rows = tuple((m["name"], m["id"], m["model"]) for m in table or ())
    return GuidedPlan(derived, motor_rows, writes, title, body, receipt)
