"""The bus seam (SOLUSDEV-326 P7-T1): the one vendor-free interface every servo-bus task builds on.

A ProtocolDriver MAY carry two optional class attributes, read with `getattr` the way
`requires_packages` is read (a driver without them cannot be written to):

- `bus_ops`: a callable `(channel, params) -> BusOps` opening one bus for writes.
- `bus_rules`: a static `Mapping[str, FieldRule]`, readable without opening the bus.

`BusOps` is what a plugin provides for one open bus (blocking, one caller at a time).
`BusHandle` is what `livebench.local.open_bus` returns to the API, which never imports livebench
at module level, so it speaks wire dicts only and every method takes the handle's one lock.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, TypedDict

ReplyClass = Literal["clean", "error_flagged", "garbled", "silent"]
Area = Literal["eeprom", "ram"]
Precondition = Literal["torque_off", "sole_responder"]
RefusalReason = Literal[
    "not_here",
    "unsupported",
    "zero_responders",
    "many_responders",
    "collision",
    "already_assigned",
    "wrong_model",
    "out_of_range",
    "precondition",
    "broadcast",
    "not_calibratable",
]

WRITE_FIELDS = ("id", "baud", "torque_enable", "homing_offset", "min_limit", "max_limit")
READ_NAMES = ("model", "position", "torque_enable", "homing_offset", "min_limit", "max_limit")
# ponytail: position_near deferred (Q16); add it here when wanted.
CHECKS = ("exactly_one_responder", "responders_equal", "torque_is_off", "joint_moved")


@dataclass(frozen=True)
class FieldRule:
    """What may be written to one field, in Solus words."""

    field: str
    area: Area
    allowed: frozenset[int] | None
    low: int | None
    high: int | None
    models: frozenset[int]
    precondition: Precondition | None
    consequence: str


def rule_refusal(rule: FieldRule, value: int) -> str | None:
    """A Solus sentence naming the bound the value breaks, or None when it is allowed."""
    if rule.allowed is not None and value not in rule.allowed:
        options = ", ".join(str(v) for v in sorted(rule.allowed))
        return f"{rule.field} can only be one of {options}; {value} is not allowed."
    if rule.low is not None and value < rule.low:
        return f"{rule.field} cannot be below {rule.low}; {value} is too low."
    if rule.high is not None and value > rule.high:
        return f"{rule.field} cannot be above {rule.high}; {value} is too high."
    return None


@dataclass(frozen=True)
class Reply:
    servo_id: int
    reply: ReplyClass
    model: int | None


@dataclass(frozen=True)
class WriteResult:
    servo_id: int
    field: str
    before: int | None
    after: int | None
    verified: bool
    skipped: bool
    reply: ReplyClass
    steps: tuple[str, ...]


class CalibrationValues(TypedDict):
    homing_offset: int
    range_min: int
    range_max: int
    full_turn: int


class BusRefused(Exception):  # noqa: N818 - name fixed by the P7 spec
    """Raised BEFORE any frame that changes a servo."""

    def __init__(self, reason: RefusalReason, words: str) -> None:
        super().__init__(words)
        self.reason = reason
        self.words = words


class BusUncertain(Exception):  # noqa: N818 - name fixed by the P7 spec
    """A change frame was sent and its read-back did not verify. Nobody retries it."""

    def __init__(self, words: str, may_have_changed: tuple[str, ...]) -> None:
        super().__init__(words)
        self.words = words
        self.may_have_changed = may_have_changed


class BusOps(Protocol):
    def rules(self) -> Mapping[str, FieldRule]: ...
    def scan(self, ids: Sequence[int]) -> list[Reply]: ...
    def collides(self, servo_id: int) -> bool: ...
    def read(self, servo_id: int, name: str) -> int | None:
        """One of READ_NAMES; position is signed."""
        ...

    def model_label(self, model: int) -> str | None: ...
    def resolution(self, model: int) -> int: ...
    def write(self, servo_id: int, field: str, value: int) -> WriteResult: ...
    def calibration_blocker(self, servo_id: int) -> str | None: ...
    def calibration(
        self,
        middle: Mapping[int, int],
        offsets: Mapping[int, int],
        ranges: Mapping[int, tuple[int, int]],
        wrapped: Collection[int] = (),
    ) -> dict[int, CalibrationValues]:
        """Pure. `wrapped` holds the ids whose readings were seen to wrap: full-turn joints."""
        ...

    def apply_calibration(self, servo_id: int, values: CalibrationValues) -> WriteResult: ...
    def close(self) -> None: ...


class ResponderWire(TypedDict):
    id: int
    model: int | None
    label: str | None


class CheckWire(TypedDict):
    ok: bool
    line: str
    done: int
    total: int
    responders: list[ResponderWire]


class WriteWire(TypedDict):
    id: int
    field: str
    before: int | None
    after: int | None
    verified: bool
    skipped: bool
    reply: ReplyClass
    steps: list[str]


class BusHandle(Protocol):
    """Wire dicts only; every method blocks and takes the handle's one lock."""

    device_ref: str

    def rules(self) -> dict[str, dict[str, object]]: ...
    def check(self, name: str, params: dict[str, object]) -> CheckWire: ...
    def record(self, kind: Literal["middle", "range"], ids: Sequence[int]) -> dict[str, object]: ...
    def write(self, servo_id: int | None, field: str, value: int) -> WriteWire:
        """servo_id None = the sole responder of the last passing exactly_one_responder check."""
        ...

    def calibration(self) -> dict[str, CalibrationValues]: ...
    def apply_calibration(self, servo_id: int, values: CalibrationValues) -> WriteWire: ...
    def close(self) -> None:
        """Idempotent."""
        ...
