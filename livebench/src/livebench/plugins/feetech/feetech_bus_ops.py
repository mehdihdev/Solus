"""Feetech STS bus operations (SOLUSDEV-326 P7-T2): the checked-write half of the bus seam.

Protocol 0 only: SCS-series servos are read, never written (Q22). Every EEPROM write is wrapped
by Solus itself: read the model, set the memory lock (address 55) to 0 and read back 0, write,
read the value back, set the lock to 1 and read back 1 (Q9). A value already there is not
written, and nothing is ever retried. Baud is never changed (Q8): index 0 on a 1 Mbaud bus is a
verified no-op. Calibration (offset and limits) is written only through `apply_calibration`.

One structured log line per write names the device, id, field, verified and the reply class; it
never carries a value.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping, Sequence
from types import MappingProxyType
from typing import Final

from pydantic import BaseModel

from livebench.hardware.bus_ops import (
    Area,
    BusRefused,
    BusUncertain,
    CalibrationValues,
    FieldRule,
    Precondition,
    Reply,
    ReplyClass,
    WriteResult,
    rule_refusal,
)
from livebench.hardware.channel import Channel, as_bus_port
from livebench.plugins.feetech.feetech_codec import FeetechBus, FeetechCodec
from livebench.plugins.feetech.feetech_definitions import (
    DEFAULT_RESOLUTION,
    FEETECH_MODELS,
    FEETECH_RESOLUTION,
    HOMING_OFFSET_MAX,
    MAX_SERVO_ID,
)

logger = logging.getLogger(__name__)

_STS3215: Final = 777
_BROADCAST_ID: Final = 254
_FULL_TURN: Final = 4096
_MIDDLE: Final = 2047
#: A recorded range this wide (ticks) means the joint's readings wrap: saved as a full turn.
FULL_TURN_SPAN: Final = 4000
#: A new offset landing exactly one tick past +-2047 is nudged back by this much and the saved
#: range shifted with it; further out cannot be calibrated.
OFFSET_EDGE_NUDGE: Final = 1
_PHASE_BIT_4: Final = 0x10
_COLLISION_READS: Final = 3
_REPLY_LEN: Final = 8  # a Present_Position status reply: 6 overhead + 2 params
_CALIBRATION_ONLY: Final = frozenset({"homing_offset", "min_limit", "max_limit"})
_STEPS: Final = ("unlock", "write", "read back", "lock")
_LINK_LOST: Final = "The adapter stopped answering during the write: it may have landed."
_LEFT_UNLOCKED: Final = " The motor's memory may be left unlocked; power-cycle it."
_CALIBRATION_FIELDS: Final = ("homing_offset", "min_limit", "max_limit")

_REGISTER: Final = {
    "model": "Model_Number",
    "position": "Present_Position",
    "id": "ID",
    "baud": "Baud_Rate",
    "torque_enable": "Torque_Enable",
    "homing_offset": "Homing_Offset",
    "min_limit": "Min_Position_Limit",
    "max_limit": "Max_Position_Limit",
}


def _field_rule(
    field: str,
    area: Area,
    consequence: str,
    *,
    allowed: frozenset[int] | None = None,
    low: int | None = None,
    high: int | None = None,
    precondition: Precondition | None = None,
) -> FieldRule:
    return FieldRule(
        field, area, allowed, low, high, frozenset({_STS3215}), precondition, consequence
    )


#: What may be written, readable without opening the bus (Q14 as recommended).
FEETECH_BUS_RULES: Final[Mapping[str, FieldRule]] = MappingProxyType(
    {
        "id": _field_rule(
            "id",
            "eeprom",
            "changes the number this motor answers to on the bus",
            low=1,
            high=MAX_SERVO_ID,
            precondition="sole_responder",
        ),
        "torque_enable": _field_rule(
            "torque_enable", "ram", "lets the joint go limp", allowed=frozenset({0})
        ),
        "homing_offset": _field_rule(
            "homing_offset",
            "eeprom",
            "moves the motor's zero point",
            low=-HOMING_OFFSET_MAX,
            high=HOMING_OFFSET_MAX,
            precondition="torque_off",
        ),
        "min_limit": _field_rule(
            "min_limit",
            "eeprom",
            "changes how far the joint may turn down",
            low=0,
            high=_FULL_TURN - 1,
            precondition="torque_off",
        ),
        "max_limit": _field_rule(
            "max_limit",
            "eeprom",
            "changes how far the joint may turn up",
            low=0,
            high=_FULL_TURN - 1,
            precondition="torque_off",
        ),
    }
)


def _wrap(delta: int) -> int:
    return (delta + _FULL_TURN // 2) % _FULL_TURN - _FULL_TURN // 2


class FeetechBusOps:
    """One open bus. Blocking, one caller at a time (the handle's lock)."""

    def __init__(self, channel: Channel, params: BaseModel) -> None:
        if getattr(params, "protocol_version", 0) != 0:
            raise BusRefused(
                "unsupported", "Solus reads this motor series but does not write to it."
            )
        self._device = channel.identity.device_ref
        self._bus = FeetechBus(as_bus_port(channel), FeetechCodec(0))

    def rules(self) -> Mapping[str, FieldRule]:
        return FEETECH_BUS_RULES

    def close(self) -> None:
        self._bus.close()

    # ── reads ────────────────────────────────────────────────────────────────────

    def read(self, servo_id: int, name: str) -> int | None:
        raw = self._bus.read_register(servo_id, _REGISTER[name])
        if raw is not None and name == "homing_offset":
            return FeetechCodec.homing_offset(raw)
        return raw

    def model_label(self, model: int) -> str | None:
        return FEETECH_MODELS.get(model)

    def resolution(self, model: int) -> int:
        return FEETECH_RESOLUTION.get(FEETECH_MODELS.get(model, ""), DEFAULT_RESOLUTION)

    def scan(self, ids: Sequence[int]) -> list[Reply]:
        replies: list[Reply] = []
        for servo_id in ids:
            reply = self._bus.ping_class(servo_id)
            model = self._model_of(servo_id) if reply in ("clean", "error_flagged") else None
            replies.append(Reply(servo_id, reply, model))
        return replies

    def _model_of(self, servo_id: int) -> int | None:
        """The model number from any valid reply, a motor reporting a fault included."""
        register = self._bus.codec.table["Model_Number"]
        frame = self._bus.codec.read(servo_id, register)
        reply, params = self._bus.exchange(servo_id, frame, _REPLY_LEN)
        if params is None or len(params) < register.size:
            return None
        return self._bus.codec.unword(params)

    def collides(self, servo_id: int) -> bool:
        """Several motors at one id answer on top of each other: garbled bytes, or a second
        reply behind the first, in any of three reads."""
        for _ in range(_COLLISION_READS):
            data = self._bus.read_window(servo_id, "Present_Position", 2)
            reply, _params = FeetechCodec.classify_reply(data, servo_id=servo_id)
            if reply == "garbled" or (reply != "silent" and len(data) > _REPLY_LEN):
                return True
        return False

    # ── checked writes ───────────────────────────────────────────────────────────

    def write(self, servo_id: int, field: str, value: int) -> WriteResult:
        return self._link_guarded((field,), lambda: self._checked_write(servo_id, field, value))

    def _checked_write(self, servo_id: int, field: str, value: int) -> WriteResult:
        rule = self._allowed_rule(servo_id, field, value)
        self._require_model(servo_id, rule)
        self._require_precondition(servo_id, rule)
        before = self.read(servo_id, field)
        if before == value:
            return WriteResult(servo_id, field, before, value, True, True, "clean", ())
        if field == "id" and self._bus.ping_class(value) != "silent":
            raise BusRefused("already_assigned", f"Something already answers at ID {value}.")
        if rule.area == "ram":
            return self._write_ram(servo_id, field, value, before)
        return self._write_eeprom(servo_id, field, value, before)

    def _link_guarded(self, fields: tuple[str, ...], op: Callable[[], WriteResult]) -> WriteResult:
        """`op` with the link-failure answer (spec 1.5); nothing is retried."""
        self._sent, self._relocked = "", False
        try:
            return op()
        except OSError as exc:
            if not self._sent:  # before the first change frame
                raise BusRefused("not_here", "The adapter stopped answering.") from exc
            unlocked = self._sent == "eeprom" and not self._relocked
            words = _LINK_LOST + _LEFT_UNLOCKED if unlocked else _LINK_LOST
            raise BusUncertain(words, (*fields, "lock") if unlocked else fields) from exc

    @staticmethod
    def _allowed_rule(servo_id: int, field: str, value: int) -> FieldRule:
        rule = FEETECH_BUS_RULES.get(field)
        if field == "baud":
            raise BusRefused("unsupported", "Solus does not change a motor's baud rate.")
        if rule is None or field in _CALIBRATION_ONLY:
            raise BusRefused("unsupported", f"Solus does not write {field} one value at a time.")
        if servo_id in (0, _BROADCAST_ID) or (field == "id" and value == _BROADCAST_ID):
            raise BusRefused(
                "broadcast", "ID 254 reaches every motor at once; Solus never uses it."
            )
        if not 1 <= servo_id <= MAX_SERVO_ID:
            raise BusRefused("out_of_range", f"{servo_id} is not a motor ID.")
        words = rule_refusal(rule, value)
        if words is not None:
            raise BusRefused("out_of_range", words)
        return rule

    def _require_model(self, servo_id: int, rule: FieldRule) -> None:
        model = self.read(servo_id, "model")
        if model is None:
            if self._bus.ping_class(servo_id) == "garbled":
                raise BusRefused("collision", "Several motors answer at this ID.")
            if self._model_of(servo_id) is not None:
                raise BusRefused(
                    "precondition", f"The motor at ID {servo_id} reports a fault: clear it first."
                )
            raise BusRefused("not_here", f"No motor answered at ID {servo_id}.")
        if model not in rule.models:
            raise BusRefused("wrong_model", "Solus does not write to this motor model.")

    def _require_precondition(self, servo_id: int, rule: FieldRule) -> None:
        if rule.precondition == "torque_off" and self.read(servo_id, "torque_enable") != 0:
            raise BusRefused("precondition", "The motor's torque is on; turn it off first.")
        if rule.precondition == "sole_responder" and self.collides(servo_id):
            raise BusRefused("collision", "Several motors answer at this ID.")

    def _unlock(self, servo_id: int) -> None:
        self._sent = "eeprom"  # the first change frame: marked before it is sent
        self._bus.write_register(servo_id, "Lock", 0)
        lock = self._bus.read_register(servo_id, "Lock")
        if lock is None:  # unknown, not refused: the unlock may have landed (the uncertain answer)
            raise OSError("the unlock was not read back")
        if lock != 0:
            raise BusRefused(
                "precondition", "the motor's memory would not unlock; nothing was changed"
            )

    def _relock(self, servo_ids: Sequence[int]) -> bool:
        """Lock 1 and read it back, at the first id that takes it. One try each."""
        for servo_id in servo_ids:
            self._bus.write_register(servo_id, "Lock", 1)
            if self._bus.read_register(servo_id, "Lock") == 1:
                self._relocked = True
                return True
        return False

    def _send(self, servo_id: int, field: str, value: int) -> ReplyClass:
        raw = FeetechCodec.encode_offset(value) if field == "homing_offset" else value
        return self._bus.write_register(servo_id, _REGISTER[field], raw)

    def _write_ram(self, servo_id: int, field: str, value: int, before: int | None) -> WriteResult:
        self._sent = "ram"  # the first change frame: marked before it is sent
        reply = self._send(servo_id, field, value)
        after = self.read(servo_id, field)
        self._log(servo_id, field, after == value, reply)
        if after != value:
            raise BusUncertain(f"The motor's {field} may have changed.", (field,))
        steps = ("write", "read back")
        return WriteResult(servo_id, field, before, after, True, False, reply, steps)

    def _write_eeprom(
        self, servo_id: int, field: str, value: int, before: int | None
    ) -> WriteResult:
        self._unlock(servo_id)
        reply = self._send(servo_id, field, value)
        verified, after = self._verify(servo_id, field, value)
        if field == "id":
            order = [value] if verified else [value, servo_id]
        else:
            order = [servo_id]
        locked = self._relock(order)
        self._log(servo_id, field, verified and locked, reply)
        if not verified:
            words = (
                f"The motor may now answer at ID {value}."
                if field == "id"
                else f"The motor's {field} may have changed."
            )
            raise BusUncertain(words, (field,) if locked else (field, "lock"))
        if not locked:
            raise BusUncertain("The motor's memory is left unlocked; power-cycle it.", ("lock",))
        return WriteResult(servo_id, field, before, after, True, False, reply, _STEPS)

    def _verify(self, servo_id: int, field: str, value: int) -> tuple[bool, int | None]:
        if field == "id":
            new, old = self._bus.ping_class(value), self._bus.ping_class(servo_id)
            return new == "clean" and old == "silent", value if new == "clean" else None
        after = self.read(servo_id, field)
        return after == value, after

    def _log(self, servo_id: int, field: str, verified: bool, reply: ReplyClass) -> None:
        logger.info(
            "feetech write device=%s id=%d field=%s verified=%s reply=%s",
            self._device,
            servo_id,
            field,
            verified,
            reply,
        )

    # ── calibration ──────────────────────────────────────────────────────────────

    def calibration_blocker(self, servo_id: int) -> str | None:
        mode = self._bus.read_register(servo_id, "Operating_Mode")
        phase = self._bus.read_register(servo_id, "Phase")
        if mode is None or phase is None:
            return "Solus could not read this motor's mode; check it is powered and connected."
        if mode != 0:
            return "This motor is not in position mode, so it cannot be calibrated here."
        if phase & _PHASE_BIT_4:
            return "This motor's phase setting changes how positions read; Solus will not use it."
        return None

    def calibration(
        self,
        middle: Mapping[int, int],
        offsets: Mapping[int, int],
        ranges: Mapping[int, tuple[int, int]],
        wrapped: Collection[int] = (),
    ) -> dict[int, CalibrationValues]:
        """Pure. The middle pose becomes 2047 and ranges move with it. An offset landing one
        tick past the edge is nudged back and the range shifted by that tick."""
        out: dict[int, CalibrationValues] = {}
        for servo_id, mid in middle.items():
            new = offsets[servo_id] + mid - _MIDDLE
            if abs(new) > HOMING_OFFSET_MAX + OFFSET_EDGE_NUDGE:
                raise BusRefused("not_calibratable", f"Motor {servo_id} is too far off centre.")
            offset = max(-HOMING_OFFSET_MAX, min(HOMING_OFFSET_MAX, new))
            low, high = ranges[servo_id]
            if servo_id in wrapped or high - low >= FULL_TURN_SPAN:
                out[servo_id] = CalibrationValues(
                    homing_offset=offset, range_min=0, range_max=_FULL_TURN - 1, full_turn=1
                )
                continue
            base = _MIDDLE + new - offset
            out[servo_id] = CalibrationValues(
                homing_offset=offset,
                range_min=self._moved(base, low, mid),
                range_max=self._moved(base, high, mid),
                full_turn=0,
            )
        return out

    @staticmethod
    def _moved(base: int, tick: int, mid: int) -> int:
        return max(0, min(_FULL_TURN - 1, base + _wrap(tick - mid)))

    def apply_calibration(self, servo_id: int, values: CalibrationValues) -> WriteResult:
        return self._link_guarded(_CALIBRATION_FIELDS, lambda: self._calibrate(servo_id, values))

    def _calibrate(self, servo_id: int, values: CalibrationValues) -> WriteResult:
        low, high, offset = values["range_min"], values["range_max"], values["homing_offset"]
        if not 0 <= low < high <= _FULL_TURN - 1 or abs(offset) > HOMING_OFFSET_MAX:
            raise BusRefused("out_of_range", "That calibration is outside what the motor holds.")
        rule = FEETECH_BUS_RULES["homing_offset"]
        self._require_model(servo_id, rule)
        self._require_precondition(servo_id, rule)
        before = self.read(servo_id, "homing_offset")
        self._unlock(servo_id)
        reply: ReplyClass = "silent"
        wanted = (("homing_offset", offset), ("min_limit", low), ("max_limit", high))
        for field, value in wanted:
            reply = self._send(servo_id, field, value)
        verified = all(self.read(servo_id, field) == value for field, value in wanted)
        locked = self._relock([servo_id])
        self._log(servo_id, "calibration", verified and locked, reply)
        if not verified:
            raise BusUncertain(
                "The motor's calibration may have changed.", tuple(field for field, _ in wanted)
            )
        if not locked:
            raise BusUncertain("The motor's memory is left unlocked; power-cycle it.", ("lock",))
        return WriteResult(servo_id, "calibration", before, offset, True, False, reply, _STEPS)


def open_feetech_bus_ops(channel: Channel, params: BaseModel) -> FeetechBusOps:
    return FeetechBusOps(channel, params)
