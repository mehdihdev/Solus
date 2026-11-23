"""The AUTHORED simulator's motion registers (SOLUSDEV-326 P8-T2). Addresses are the vendor's
published STS table, AUTHORED here and unverified on a real servo until P10."""

from servo_bus_sim import ServoBusSim, SimServo

TORQUE, ACCEL, GOAL, SPEED, LIMIT = 40, 41, 42, 46, 48


def test_power_on_state_is_torque_off_full_limit_goal_at_position() -> None:
    servo = SimServo(1, position=1500)
    assert servo.get(TORQUE) == 0 and servo.get(LIMIT, 2) == 1000
    assert servo.get(GOAL, 2) == 1500 and servo.get(SPEED, 2) == 0 and servo.get(ACCEL) == 0


def test_motion_registers_write_and_read_back() -> None:
    servo = SimServo(1)
    for address, size, value in ((ACCEL, 1, 20), (GOAL, 2, 1234), (SPEED, 2, 300), (LIMIT, 2, 500)):
        servo.write(address, value.to_bytes(size, "little"))
        assert servo.get(address, size) == value


def test_position_moves_toward_the_goal_at_the_speed_when_torque_is_on() -> None:
    servo = SimServo(1, position=2000)
    servo.poke(GOAL, 2400, 2)
    servo.poke(SPEED, 200, 2)
    servo.poke(TORQUE, 1)
    servo.advance(0.5)
    assert servo.position == 2100  # 200 ticks/s for half a second
    for _ in range(10):
        servo.advance(0.5)
    assert servo.position == 2400  # arrives and stays: never overshoots
    assert servo.get(56, 2) == 2400  # the Present_Position register follows


def test_moves_down_too_and_zero_speed_means_unlimited() -> None:
    servo = SimServo(1, position=2000)
    servo.poke(GOAL, 1000, 2)
    servo.poke(TORQUE, 1)
    servo.advance(0.01)
    assert servo.position == 1000


def test_no_motion_with_torque_off_zero_limit_or_disconnected() -> None:
    for setup in ("off", "limit0", "gone"):
        servo = SimServo(1, position=2000)
        servo.poke(GOAL, 2500, 2)
        servo.poke(SPEED, 100, 2)
        servo.poke(TORQUE, 0 if setup == "off" else 1)
        if setup == "limit0":
            servo.poke(LIMIT, 0, 2)
        if setup == "gone":
            servo.connected = False
        servo.advance(1.0)
        assert servo.position == 2000, setup


def test_a_stuck_goal_register_ignores_the_write_so_the_servo_stays_put() -> None:
    servo = SimServo(1, position=2000, stuck={GOAL, GOAL + 1})
    servo.write(GOAL, (2500).to_bytes(2, "little"))
    servo.write(SPEED, (100).to_bytes(2, "little"))
    servo.write(TORQUE, b"\x01")
    servo.advance(1.0)
    assert servo.position == 2000


def test_the_bus_advances_every_servo() -> None:
    a, b = SimServo(1, position=0), SimServo(2, position=100)
    sim = ServoBusSim([a, b])
    for s, goal in ((a, 50), (b, 40)):
        s.poke(GOAL, goal, 2)
        s.poke(SPEED, 10, 2)
        s.poke(TORQUE, 1)
    sim.advance(2.0)
    assert (a.position, b.position) == (20, 80)


def test_a_power_cycle_drops_torque_and_resets_the_goal() -> None:
    servo = SimServo(1, position=2000)
    servo.poke(GOAL, 2500, 2)
    servo.poke(TORQUE, 1)
    servo.advance(1.0)
    servo.power_cycle()
    assert servo.get(TORQUE) == 0 and servo.get(GOAL, 2) == servo.position
