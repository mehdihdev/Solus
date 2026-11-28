"""The link-failure answer of the Feetech bus ops (SOLUSDEV-330 P12-05, spec 1.5): an `OSError`
before the first change frame is "the adapter stopped answering"; at or after it the write "may
have landed" (with the unlocked words while an unlock is not undone). Nothing is retried. The
port is the authored simulator with one exchange made to fail; never a real port."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from livebench.hardware.bus_ops import BusOps, BusRefused, BusUncertain, CalibrationValues
from livebench.hardware.channel import Frame
from livebench.plugins.feetech.feetech_bus_ops import open_feetech_bus_ops
from livebench.plugins.feetech.feetech_driver import FeetechParams
from servo_bus_sim import ServoBusSim, SimServo

_PING, _READ, _WRITE = 0x01, 0x02, 0x03
_MODEL, _ID, _MIN, _MAX, _OFFSET, _TORQUE, _LOCK, _POSITION = 3, 5, 9, 11, 31, 40, 55, 56
_STOPPED = "The adapter stopped answering."
_LANDED = "The adapter stopped answering during the write: it may have landed."
_UNLOCKED = _LANDED + " The motor's memory may be left unlocked; power-cycle it."
_CALIBRATION = ("homing_offset", "min_limit", "max_limit")


class _FailingSim(ServoBusSim):
    """The simulator whose `nth` request matching `match` raises `OSError`: before the frame
    reaches the bus, or (`landed`) after the servo took it and before its reply is read."""

    def __init__(
        self,
        servo: SimServo,
        match: Callable[[bytes], bool],
        nth: int = 1,
        *,
        landed: bool = False,
    ) -> None:
        super().__init__([servo])
        self._match, self._left, self._landed = match, nth, landed
        self.attempted: list[bytes] = []

    def send(self, frame: Frame) -> None:
        self.attempted.append(frame.payload)
        if self._match(frame.payload):
            self._left -= 1
            if self._left == 0:
                if self._landed:
                    super().send(frame)
                raise OSError("the adapter went away")
        super().send(frame)


def _request_at(instruction: int, address: int) -> Callable[[bytes], bool]:
    return lambda frame: frame[4] == instruction and len(frame) > 6 and frame[5] == address


def _ping_to(servo_id: int) -> Callable[[bytes], bool]:
    return lambda frame: frame[4] == _PING and frame[2] == servo_id


def _never(_frame: bytes) -> bool:
    return False


def _ops(sim: ServoBusSim) -> BusOps:
    return open_feetech_bus_ops(sim, FeetechParams())


def _no_write_twice(sim: _FailingSim) -> None:
    writes = [frame for frame in sim.attempted if frame[4] == _WRITE]
    assert len(writes) == len(set(writes))


def _calibration_values() -> CalibrationValues:
    return CalibrationValues(homing_offset=-1934, range_min=907, range_max=3220, full_turn=0)


def _torque_on() -> SimServo:
    servo = SimServo(1)
    servo.poke(_TORQUE, 1)
    return servo


def _raise_os_error(*_args: object) -> None:
    raise OSError("the adapter went away")


# ── a RAM field (torque off) ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("instruction", "address"),
    [(_READ, _MODEL), (_READ, _TORQUE)],
    ids=["model-read", "before-read"],
)
def test_a_ram_write_refuses_when_the_link_fails_before_the_write(
    instruction: int, address: int
) -> None:
    sim = _FailingSim(_torque_on(), _request_at(instruction, address))
    with pytest.raises(BusRefused) as caught:
        _ops(sim).write(1, "torque_enable", 0)
    assert (caught.value.reason, caught.value.words) == ("not_here", _STOPPED)
    assert sim.frames(_WRITE) == []


@pytest.mark.parametrize(
    ("instruction", "address", "nth", "landed"),
    [
        (_WRITE, _TORQUE, 1, False),
        (_WRITE, _TORQUE, 1, True),
        (_READ, _TORQUE, 2, False),
    ],
    ids=["value-write", "value-write-landed", "read-back"],
)
def test_a_ram_write_may_have_landed_when_the_link_fails_at_or_after_it(
    instruction: int, address: int, nth: int, landed: bool
) -> None:
    sim = _FailingSim(_torque_on(), _request_at(instruction, address), nth, landed=landed)
    with pytest.raises(BusUncertain) as caught:
        _ops(sim).write(1, "torque_enable", 0)
    assert (caught.value.words, caught.value.may_have_changed) == (_LANDED, ("torque_enable",))
    _no_write_twice(sim)


# ── an EEPROM field (the ID) ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "match",
    [
        _request_at(_READ, _MODEL),
        _request_at(_READ, _POSITION),
        _request_at(_READ, _ID),
        _ping_to(5),
    ],
    ids=["model-read", "precondition-read", "before-read", "id-ping-check"],
)
def test_an_id_write_refuses_when_the_link_fails_before_the_unlock(
    match: Callable[[bytes], bool],
) -> None:
    sim = _FailingSim(SimServo(1), match)
    with pytest.raises(BusRefused) as caught:
        _ops(sim).write(1, "id", 5)
    assert (caught.value.reason, caught.value.words) == ("not_here", _STOPPED)
    assert [frame for frame in sim.attempted if frame[4] == _WRITE] == []


@pytest.mark.parametrize(
    ("match", "nth"),
    [
        (_request_at(_WRITE, _LOCK), 1),
        (_request_at(_READ, _LOCK), 1),
        (_request_at(_WRITE, _ID), 1),
        (_ping_to(5), 2),
        (_request_at(_WRITE, _LOCK), 2),
        (_request_at(_READ, _LOCK), 2),
    ],
    ids=["unlock-write", "unlock-read-back", "value-write", "verify", "relock", "relock-read"],
)
def test_an_id_write_may_have_landed_and_left_the_memory_unlocked(
    match: Callable[[bytes], bool], nth: int
) -> None:
    sim = _FailingSim(SimServo(1), match, nth)
    with pytest.raises(BusUncertain) as caught:
        _ops(sim).write(1, "id", 5)
    assert (caught.value.words, caught.value.may_have_changed) == (_UNLOCKED, ("id", "lock"))
    _no_write_twice(sim)


def test_a_failure_after_the_relock_read_back_drops_the_unlocked_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sim = _FailingSim(SimServo(1), _never)
    ops = _ops(sim)
    monkeypatch.setattr(ops, "_log", _raise_os_error)  # the only step after the relock
    with pytest.raises(BusUncertain) as caught:
        ops.write(1, "id", 5)
    assert (caught.value.words, caught.value.may_have_changed) == (_LANDED, ("id",))
    _no_write_twice(sim)


class _SilentLockSim(ServoBusSim):
    """The simulator whose servo takes every frame but never answers a read of Lock."""

    def _respond(self, data: bytes) -> bytes:
        reply = super()._respond(data)
        return b"" if data[4] == _READ and data[5] == _LOCK else reply


@pytest.mark.parametrize("step", ["id", "calibration"])
def test_an_unlock_never_read_back_may_have_landed_and_left_the_memory_unlocked(
    step: str,
) -> None:
    sim = _SilentLockSim([SimServo(1)])
    ops = _ops(sim)
    with pytest.raises(BusUncertain) as caught:
        if step == "id":
            ops.write(1, "id", 5)
        else:
            ops.apply_calibration(1, _calibration_values())
    fields = ("id",) if step == "id" else _CALIBRATION
    assert (caught.value.words, caught.value.may_have_changed) == (_UNLOCKED, (*fields, "lock"))
    assert [f[5:7] for f in sim.frames(_WRITE)] == [bytes([_LOCK, 0])]  # Lock 0 went out, alone


def test_the_unlock_refusal_is_unchanged() -> None:
    servo = SimServo(1)
    servo.stuck.add(_LOCK)  # acks the unlock and ignores it: Lock still reads 1
    sim = _FailingSim(servo, _never)
    with pytest.raises(BusRefused) as caught:
        _ops(sim).write(1, "id", 5)
    assert caught.value.words == "the motor's memory would not unlock; nothing was changed"


# ── apply_calibration ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "match",
    [_request_at(_READ, _MODEL), _request_at(_READ, _TORQUE), _request_at(_READ, _OFFSET)],
    ids=["model-read", "precondition-read", "before-read"],
)
def test_a_calibration_refuses_when_the_link_fails_before_the_unlock(
    match: Callable[[bytes], bool],
) -> None:
    sim = _FailingSim(SimServo(1), match)
    with pytest.raises(BusRefused) as caught:
        _ops(sim).apply_calibration(1, _calibration_values())
    assert (caught.value.reason, caught.value.words) == ("not_here", _STOPPED)
    assert [frame for frame in sim.attempted if frame[4] == _WRITE] == []


@pytest.mark.parametrize(
    ("match", "nth"),
    [
        (_request_at(_WRITE, _LOCK), 1),
        (_request_at(_READ, _LOCK), 1),
        (_request_at(_WRITE, _OFFSET), 1),
        (_request_at(_WRITE, _MIN), 1),
        (_request_at(_WRITE, _MAX), 1),
        (_request_at(_READ, _OFFSET), 2),
        (_request_at(_READ, _MAX), 1),
        (_request_at(_WRITE, _LOCK), 2),
        (_request_at(_READ, _LOCK), 2),
    ],
    ids=[
        "unlock-write",
        "unlock-read-back",
        "offset-write",
        "min-write",
        "max-write",
        "verify-offset",
        "verify-max",
        "relock",
        "relock-read",
    ],
)
def test_a_calibration_may_have_landed_and_left_the_memory_unlocked(
    match: Callable[[bytes], bool], nth: int
) -> None:
    sim = _FailingSim(SimServo(1), match, nth)
    with pytest.raises(BusUncertain) as caught:
        _ops(sim).apply_calibration(1, _calibration_values())
    assert caught.value.words == _UNLOCKED
    assert caught.value.may_have_changed == (*_CALIBRATION, "lock")
    _no_write_twice(sim)


def test_a_calibration_failure_after_the_relock_read_back_drops_the_unlocked_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sim = _FailingSim(SimServo(1), _never)
    ops = _ops(sim)
    monkeypatch.setattr(ops, "_log", _raise_os_error)  # the only step after the relock
    with pytest.raises(BusUncertain) as caught:
        ops.apply_calibration(1, _calibration_values())
    assert (caught.value.words, caught.value.may_have_changed) == (_LANDED, _CALIBRATION)
    _no_write_twice(sim)


def test_a_bus_that_answers_writes_as_before() -> None:
    sim = _FailingSim(SimServo(1), _never)
    ops = _ops(sim)
    assert ops.write(1, "id", 5).verified is True
    assert ops.apply_calibration(5, _calibration_values()).verified is True
