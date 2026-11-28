"""SOLUSDEV-330 P12-02: the servo emulator on a pty (`servo_pty.ServoPty`).

Every exchange goes through a raw `os.read`/`os.write` on the pty's slave, as a serial adapter's
node would carry it. Nothing here opens a real device.
"""

import os
import select
import time
from collections.abc import Callable, Iterator

import pytest
from servo_bus_sim import SimServo, sim_status_reply
from servo_pty import ServoPty

_PING, _READ, _WRITE = 0x01, 0x02, 0x03
_LEVEL, _MAX, _TORQUE, _GOAL, _SPEED, _LOCK, _PRESENT = 8, 11, 40, 42, 46, 55, 56
_QUIET_S = 0.2


def req(servo_id: int, instruction: int, params: bytes = b"") -> bytes:
    body = bytes([servo_id, len(params) + 2, instruction, *params])
    return b"\xff\xff" + body + bytes([~sum(body) & 0xFF])


def write(servo_id: int, address: int, value: int, size: int = 1) -> bytes:
    return req(servo_id, _WRITE, bytes([address]) + value.to_bytes(size, "little"))


def read(servo_id: int, address: int, size: int) -> bytes:
    return req(servo_id, _READ, bytes([address, size]))


def take(fd: int, want: int, timeout: float = 1.0) -> bytes:
    """Up to `want` bytes, or what came within `timeout`."""
    got, end = b"", time.monotonic() + timeout
    while len(got) < want:
        left = end - time.monotonic()
        if left <= 0 or not select.select([fd], [], [], left)[0]:
            break
        got += os.read(fd, want - len(got))
    return got


def quiet(fd: int, seconds: float = _QUIET_S) -> bytes:
    return take(fd, 4096, seconds)


def ask(fd: int, frame: bytes, want: int) -> bytes:
    os.write(fd, frame)
    return take(fd, want)


def ack(servo_id: int) -> bytes:
    return sim_status_reply(servo_id)


def present(fd: int, servo_id: int = 1) -> int:
    reply = ask(fd, read(servo_id, _PRESENT, 2), 8)
    assert len(reply) == 8, reply.hex()
    return int.from_bytes(reply[5:7], "little")


def wait_until(check: Callable[[], bool], timeout: float = 2.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        select.select([], [], [], 0.01)
    return check()


@pytest.fixture
def servos() -> list[SimServo]:
    return [SimServo(1)]


@pytest.fixture
def bus(servos: list[SimServo]) -> Iterator[ServoPty]:
    emulator = ServoPty(servos)
    yield emulator
    emulator.close()
    assert not emulator.running


@pytest.fixture
def slave(bus: ServoPty) -> Iterator[int]:
    fd = os.open(bus.slave_path, os.O_RDWR | os.O_NOCTTY)
    yield fd
    os.close(fd)


# --------------------------------------------------------------------------- the protocol


def test_the_slave_is_a_pty_and_close_ends_the_thread() -> None:
    emulator = ServoPty([SimServo(1)])
    assert emulator.slave_path.startswith("/dev/pts/")
    alive_before = emulator.running
    emulator.close()
    assert (alive_before, emulator.running) == (True, False)
    emulator.close()  # twice is harmless


def test_ping_answers(slave: int) -> None:
    assert ask(slave, req(1, _PING), 6) == ack(1)
    assert quiet(slave) == b""


def test_read_of_present_answers(slave: int) -> None:
    assert ask(slave, read(1, _PRESENT, 2), 8) == sim_status_reply(1, (2047).to_bytes(2, "little"))


def test_model_number_reads_777(slave: int) -> None:
    assert ask(slave, read(1, 3, 2), 8) == sim_status_reply(1, (777).to_bytes(2, "little"))


def test_id_write_between_unlock_and_lock_persists_across_power_cycle(
    bus: ServoPty, slave: int
) -> None:
    assert ask(slave, write(1, _LOCK, 0), 6) == ack(1)
    assert ask(slave, write(1, 5, 7), 6) == ack(1)  # the ack carries the old id
    assert ask(slave, write(7, _LOCK, 1), 6) == ack(7)
    bus.power_cycle()
    assert ask(slave, req(7, _PING), 6) == ack(7)
    os.write(slave, req(1, _PING))
    assert quiet(slave) == b""  # nobody is at the old id any more


def test_lock_1_refuses_an_eeprom_write(bus: ServoPty, slave: int) -> None:
    assert ask(slave, write(1, _MAX, 3000, 2), 6) == ack(1)  # Lock reads 1 after power-on
    bus.power_cycle()
    assert ask(slave, read(1, _MAX, 2), 8) == sim_status_reply(1, (0x0FFF).to_bytes(2, "little"))


def test_ack_off_sends_no_status_but_ping_and_read_answer(slave: int) -> None:
    assert ask(slave, write(1, _LOCK, 0), 6) == ack(1)
    os.write(slave, write(1, _LEVEL, 0))
    assert quiet(slave) == b""
    os.write(slave, write(1, _GOAL, 2100, 2))
    assert quiet(slave) == b""
    assert ask(slave, req(1, _PING), 6) == ack(1)
    assert present(slave) == 2047


def test_torque_on_moves_present_toward_goal_at_goal_speed(slave: int) -> None:
    assert ask(slave, write(1, _SPEED, 100, 2), 6) == ack(1)
    assert ask(slave, write(1, _GOAL, 2247, 2), 6) == ack(1)
    assert quiet(slave) == b"" and present(slave) == 2047  # torque off: it stays
    started = time.monotonic()
    assert ask(slave, write(1, _TORQUE, 1), 6) == ack(1)
    assert wait_until(lambda: present(slave) > 2047)
    reached = present(slave)
    elapsed = time.monotonic() - started
    assert 2047 < reached < 2247
    assert reached - 2047 <= 100 * elapsed + 2  # never faster than Goal_Speed


def test_move_by_hand_changes_present_at_its_time(bus: ServoPty, slave: int) -> None:
    bus.move_by_hand(1, 40, bus.now())
    assert present(slave) == 2087
    bus.move_by_hand(1, -10, bus.now() + 0.3)
    assert present(slave) == 2087
    assert wait_until(lambda: present(slave) == 2077)


# --------------------------------------------------------------------------- framing and the log


def test_a_frame_split_across_two_writes_is_answered_once(slave: int) -> None:
    frame = read(1, _PRESENT, 2)
    os.write(slave, frame[:3])
    assert quiet(slave, 0.05) == b""
    os.write(slave, frame[3:])
    assert take(slave, 8) == sim_status_reply(1, (2047).to_bytes(2, "little"))
    assert quiet(slave) == b""


def test_garbage_is_answered_by_nothing(bus: ServoPty, slave: int) -> None:
    bad_sum = req(1, _PING)[:-1] + b"\x00"
    os.write(slave, b"\x00\x13noise\xff" + bad_sum + b"\xff\xff\x01\x01")
    assert quiet(slave) == b""
    assert bus.frames("in") == []
    assert ask(slave, req(1, _PING), 6) == ack(1)  # the parser found its feet again


def test_the_log_holds_every_frame_both_ways_with_monotonic_times(
    bus: ServoPty, slave: int
) -> None:
    ask(slave, req(1, _PING), 6)
    ask(slave, read(1, _PRESENT, 2), 8)
    log = bus.log
    assert [entry.way for entry in log] == ["in", "out", "in", "out"]
    assert [entry.data for entry in log] == [
        req(1, _PING),
        ack(1),
        read(1, _PRESENT, 2),
        sim_status_reply(1, (2047).to_bytes(2, "little")),
    ]
    times = [entry.at_s for entry in log]
    assert times == sorted(times) and 0 <= times[0] <= bus.now()


# --------------------------------------------------------------------------- faults


def test_reply_delay_holds_every_reply(bus: ServoPty, slave: int) -> None:
    bus.reply_delay_s = 0.3
    os.write(slave, req(1, _PING))
    assert quiet(slave, 0.1) == b""
    assert take(slave, 6) == ack(1)
    sent, answered = (entry.at_s for entry in bus.log)
    assert answered - sent >= 0.3


def test_a_silent_id_answers_nothing(bus: ServoPty, slave: int) -> None:
    bus.silent_ids = {1}
    os.write(slave, req(1, _PING))
    assert quiet(slave) == b""
    bus.silent_ids = set()
    assert ask(slave, req(1, _PING), 6) == ack(1)


def test_a_late_reply_comes_after_the_bus_timeout_once(bus: ServoPty, slave: int) -> None:
    bus.late_reply_s = 0.4
    os.write(slave, req(1, _PING))
    assert quiet(slave, 0.15) == b""  # a bus timeout would have given up here
    assert take(slave, 6) == ack(1)
    os.write(slave, req(1, _PING))
    assert take(slave, 6, 0.15) == ack(1)  # once only: the next reply is on time
    assert [bus.late_reply_s] == [None]


def test_garble_breaks_the_reply_checksum(bus: ServoPty, slave: int) -> None:
    bus.garble = True
    reply = ask(slave, req(1, _PING), 6)
    assert reply[:-1] == ack(1)[:-1] and reply[-1] != ack(1)[-1]


@pytest.mark.parametrize("in_sync", [True, False])
def test_two_motors_at_one_id(in_sync: bool) -> None:
    emulator = ServoPty([SimServo(1), SimServo(1)], in_sync=in_sync)
    fd = os.open(emulator.slave_path, os.O_RDWR | os.O_NOCTTY)
    try:
        reply = ask(fd, req(1, _PING), 7) + quiet(fd, 0.1)
    finally:
        os.close(fd)
        emulator.close()
    if in_sync:
        assert reply == ack(1)  # identical replies in step look like one servo
    else:
        assert len(reply) == 7 and reply != ack(1) + b"\x00"  # the second lands a byte late


def test_a_foreign_master_writes_onto_the_bus_and_repeats(bus: ServoPty, slave: int) -> None:
    stray = req(9, _PING)  # nobody answers id 9
    bus.foreign(bus.now() + 0.05, stray, every_s=0.1)
    assert take(slave, 2 * len(stray)) == stray + stray
    assert bus.frames("foreign")[:2] == [stray, stray]


def test_a_foreign_frame_inside_an_exchange_interleaves_with_the_reply(
    bus: ServoPty, slave: int
) -> None:
    bus.reply_delay_s = 0.4
    stray = req(9, _PING)
    os.write(slave, req(1, _PING))
    bus.foreign(bus.now() + 0.1, stray)
    half = len(ack(1)) // 2
    assert take(slave, half + len(stray)) == ack(1)[:half] + stray
    assert take(slave, len(ack(1)) - half) == ack(1)[half:]
    assert quiet(slave) == b""


def test_a_foreign_write_moves_the_servo(bus: ServoPty, slave: int) -> None:
    order = write(1, _GOAL, 2100, 2)
    bus.foreign(bus.now(), order)
    assert take(slave, len(order) + 6) == order + ack(1)  # Solus hears both the order and its ack
    assert ask(slave, read(1, _GOAL, 2), 8) == sim_status_reply(1, (2100).to_bytes(2, "little"))


@pytest.mark.parametrize("servos", [[SimServo(1, stuck={42, 43})]])
def test_lying_echo_reads_back_the_last_write(bus: ServoPty, slave: int) -> None:
    assert ask(slave, write(1, _GOAL, 3000, 2), 6) == ack(1)
    assert ask(slave, read(1, _GOAL, 2), 8) == sim_status_reply(1, (2047).to_bytes(2, "little"))
    bus.lie("echo")
    assert ask(slave, read(1, _GOAL, 2), 8) == sim_status_reply(1, (3000).to_bytes(2, "little"))
    bus.lie(None)
    assert ask(slave, read(1, _GOAL, 2), 8) == sim_status_reply(1, (2047).to_bytes(2, "little"))


def test_lying_frozen_position_ignores_a_move(bus: ServoPty, slave: int) -> None:
    bus.lie("frozen")
    bus.move_by_hand(1, 50, bus.now())
    assert present(slave) == 2047
    bus.lie(None)
    assert present(slave) == 2097


def test_lying_offset_position_adds_its_ticks(bus: ServoPty, slave: int) -> None:
    bus.lie("offset", 7)
    assert present(slave) == 2054
    whole = ask(slave, read(1, _PRESENT - 2, 6), 12)  # a wider read carries the same lie
    assert int.from_bytes(whole[7:9], "little") == 2054
    assert bus.servo(1).position == 2047
