"""Feetech BusOps over the AUTHORED simulator (SOLUSDEV-326 P7-T2): checked writes, calibration,
collision evidence. Never a real port."""

import logging

import pytest
from livebench.hardware.bus_ops import BusOps, BusRefused, BusUncertain, CalibrationValues
from livebench.hardware.channel import as_bus_port
from livebench.plugins.feetech.feetech_bus_ops import FEETECH_BUS_RULES, open_feetech_bus_ops
from livebench.plugins.feetech.feetech_codec import FeetechBus, FeetechCodec
from livebench.plugins.feetech.feetech_driver import FeetechParams, FeetechStsDriver
from servo_bus_sim import ServoBusSim, SimServo

_WRITE = 0x03


def make(*servos: SimServo, **kw: object) -> tuple[ServoBusSim, BusOps]:
    sim = ServoBusSim(list(servos), **kw)  # type: ignore[arg-type]
    return sim, open_feetech_bus_ops(sim, FeetechParams())


def refused_write(
    ops: BusOps, sim: ServoBusSim, servo_id: int, field: str, value: int
) -> BusRefused:
    before = len(sim.frames(_WRITE))
    with pytest.raises(BusRefused) as caught:
        ops.write(servo_id, field, value)
    assert len(sim.frames(_WRITE)) == before  # a refusal sends no change frame
    return caught.value


# ── rules and the driver seam ─────────────────────────────────────────────────────


def test_the_allowlist_is_exactly_the_recommended_one() -> None:
    rules = FEETECH_BUS_RULES
    assert set(rules) == {"id", "torque_enable", "homing_offset", "min_limit", "max_limit"}
    assert all(rule.models == frozenset({777}) for rule in rules.values())
    assert (rules["id"].low, rules["id"].high, rules["id"].area) == (1, 253, "eeprom")
    assert rules["id"].precondition == "sole_responder"
    assert rules["torque_enable"].allowed == frozenset({0}) and rules["torque_enable"].area == "ram"
    assert (rules["homing_offset"].low, rules["homing_offset"].high) == (-2047, 2047)
    for name in ("homing_offset", "min_limit", "max_limit"):
        assert rules[name].precondition == "torque_off" and rules[name].area == "eeprom"
    for name in ("min_limit", "max_limit"):
        assert (rules[name].low, rules[name].high) == (0, 4095)
    assert all(rule.consequence for rule in rules.values())


def test_the_driver_carries_only_the_two_seam_attributes() -> None:
    assert FeetechStsDriver.bus_rules is FEETECH_BUS_RULES
    sim = ServoBusSim([SimServo(1)])
    ops = FeetechStsDriver.bus_ops(sim, FeetechParams())
    assert ops.rules() is FEETECH_BUS_RULES


def test_scs_protocol_is_refused_before_the_bus_is_touched() -> None:
    sim = ServoBusSim([SimServo(1)])
    with pytest.raises(BusRefused) as caught:
        open_feetech_bus_ops(sim, FeetechParams(protocol_version=1))
    assert caught.value.reason == "unsupported" and sim.transcript == []


# ── refusals before any change frame ──────────────────────────────────────────────


def test_every_refusal_sends_no_change_frame() -> None:
    sim, ops = make(SimServo(1), SimServo(2, model=2825))
    assert refused_write(ops, sim, 1, "id", 0).reason == "out_of_range"
    assert refused_write(ops, sim, 1, "id", 254).reason == "broadcast"
    assert refused_write(ops, sim, 1, "id", 300).reason == "out_of_range"
    assert refused_write(ops, sim, 0, "id", 5).reason == "broadcast"
    assert refused_write(ops, sim, 254, "id", 5).reason == "broadcast"
    assert refused_write(ops, sim, 1, "colour", 1).reason == "unsupported"
    assert refused_write(ops, sim, 1, "min_limit", 100).reason == "unsupported"  # calibration only
    assert (
        refused_write(ops, sim, 1, "homing_offset", 5).reason == "unsupported"
    )  # apply_calibration
    assert refused_write(ops, sim, 1, "torque_enable", 1).reason == "out_of_range"
    assert refused_write(ops, sim, 1, "baud", 3).reason == "unsupported"
    assert refused_write(ops, sim, 2, "id", 9).reason == "wrong_model"  # another model than 777
    assert refused_write(ops, sim, 7, "id", 9).reason == "not_here"
    assert sim.frames(_WRITE) == []


def test_homing_offset_needs_torque_off() -> None:
    servo = SimServo(1)
    sim, ops = make(servo)
    servo.poke(40, 1)
    assert ops.calibration_blocker(1) is None
    with pytest.raises(BusRefused) as caught:
        ops.apply_calibration(1, _values())
    assert caught.value.reason == "precondition"
    servo.poke(40, 0)
    assert ops.apply_calibration(1, _values()).verified is True


def test_an_id_write_with_several_motors_at_that_id_is_a_collision() -> None:
    sim, ops = make(*(SimServo(1, position=2000 + i) for i in range(6)))
    assert refused_write(ops, sim, 1, "id", 2).reason == "collision"


def test_an_id_that_already_answers_is_not_assigned_twice() -> None:
    sim, ops = make(SimServo(1), SimServo(2))
    assert refused_write(ops, sim, 1, "id", 2).reason == "already_assigned"


def test_baud_is_never_written_and_a_non_1m_port_is_unsupported() -> None:
    servo = SimServo(1)
    sim, ops = make(servo)
    assert refused_write(ops, sim, 1, "baud", 0).reason == "unsupported"  # even the current value
    assert sim.frames(_WRITE) == []
    slow = SimServo(1, baud_index=1)  # answers only at 500 kbaud
    sim = ServoBusSim([slow], port_baud=500_000)
    ops = open_feetech_bus_ops(sim, FeetechParams(baud=500_000))
    assert refused_write(ops, sim, 1, "baud", 0).reason == "unsupported"


# ── checked writes ────────────────────────────────────────────────────────────────


def test_unlock_that_does_not_read_back_sends_no_value_frame() -> None:
    servo = SimServo(1)
    servo.stuck.add(55)
    sim, ops = make(servo)
    with pytest.raises(BusRefused, match="would not unlock; nothing was changed"):
        ops.write(1, "id", 7)
    (frame,) = sim.frames(_WRITE)
    assert frame == FeetechCodec().write(1, FeetechCodec().table["Lock"], 0)


def test_an_id_write_unlocks_writes_verifies_and_relocks_at_the_new_id() -> None:
    servo = SimServo(1)
    sim, ops = make(servo)
    result = ops.write(1, "id", 6)
    assert result.steps == ("unlock", "write", "read back", "lock")
    assert (result.before, result.after, result.verified, result.skipped) == (1, 6, True, False)
    assert servo.get(55) == 1  # Q9: locked again, at the new id
    sim.power_cycle()
    assert servo.current_id == 6
    frames = [f.hex() for f in sim.frames(_WRITE)]
    assert frames == ["ffff0104033700c0", "ffff0104030506ec", "ffff0604033701ba"]


def test_an_id_write_whose_new_id_stays_silent_is_uncertain() -> None:
    servo = SimServo(1)
    servo.stuck.add(5)  # acks the write, ignores it: the old id keeps answering
    sim, ops = make(servo)
    with pytest.raises(BusUncertain, match="may now answer at ID 6"):
        ops.write(1, "id", 6)
    assert len([f for f in sim.frames(_WRITE) if f[5] == 5]) == 1  # nothing was retried


def test_response_level_zero_sends_no_ack_yet_still_verifies() -> None:
    servo = SimServo(1)
    servo.poke(8, 0)
    sim, ops = make(servo)
    result = ops.write(1, "id", 7)
    assert result.verified and result.reply == "silent" and result.after == 7
    assert sim.frames(_WRITE)[1].hex() == "ffff0104030507eb"


def test_a_write_that_does_not_stick_is_uncertain_and_never_retried() -> None:
    servo = SimServo(1)
    servo.stuck.add(5)
    sim, ops = make(servo)
    with pytest.raises(BusUncertain) as caught:
        ops.write(1, "id", 40)
    assert "id" in caught.value.may_have_changed
    assert len([f for f in sim.frames(_WRITE) if f[5] == 5]) == 1
    assert servo.get(55) == 1  # the lock was put back anyway


def test_an_equal_value_is_a_skipped_verified_no_op_with_no_frame() -> None:
    sim, ops = make(SimServo(1))
    result = ops.write(1, "id", 1)
    assert (result.skipped, result.verified, result.steps) == (True, True, ())
    assert sim.frames(_WRITE) == []


def test_torque_off_is_a_ram_write_without_unlock() -> None:
    servo = SimServo(1)
    servo.poke(40, 1)
    sim, ops = make(servo)
    result = ops.write(1, "torque_enable", 0)
    assert result.verified and result.steps == ("write", "read back")
    assert servo.get(40) == 0 and len(sim.frames(_WRITE)) == 1


def test_six_motors_set_one_at_a_time_survive_a_power_cycle() -> None:
    servos = [SimServo(1, position=2000 + i) for i in range(6)]
    for servo in servos:
        servo.connected = False
    sim, ops = make(*servos)
    for index, servo in enumerate(servos, start=1):
        servo.connected = True
        assert ops.write(1, "id", index).verified
        servo.connected = False
    for servo in servos:
        servo.connected = True
    sim.power_cycle()
    assert [s.current_id for s in servos] == [1, 2, 3, 4, 5, 6]
    assert [r.reply for r in ops.scan(range(1, 8))] == ["clean"] * 6 + ["silent"]


def test_the_same_without_unlock_reverts_on_power_cycle() -> None:
    servo = SimServo(1)
    sim = ServoBusSim([servo])
    bus = FeetechBus(as_bus_port(sim))
    bus.write_register(1, "ID", 6)  # Lock is 1: lives in RAM only
    assert servo.current_id == 6
    sim.power_cycle()
    assert servo.current_id == 1


# ── reads, scan, collisions ───────────────────────────────────────────────────────


def test_reads_decode_position_and_offset_and_name_the_model() -> None:
    servo = SimServo(1)
    servo.poke(31, 0x800 | 589, 2)
    servo.set_position(0x8000 | 12)
    _, ops = make(servo)
    assert ops.read(1, "position") == -12 and ops.read(1, "homing_offset") == -589
    assert ops.read(1, "model") == 777 and ops.read(1, "torque_enable") == 0
    assert ops.read(1, "min_limit") == 0 and ops.read(1, "max_limit") == 4095
    assert ops.read(9, "model") is None
    assert ops.model_label(777) == "STS3215" and ops.model_label(5) is None
    assert ops.resolution(777) == 4096


def test_scan_reports_clean_garbled_and_silent_ids_with_models() -> None:
    _, ops = make(SimServo(1), SimServo(3), SimServo(3, position=10), SimServo(4, model=2825))
    replies = {r.servo_id: r for r in ops.scan([1, 2, 3, 4])}
    assert (replies[1].reply, replies[1].model) == ("clean", 777)
    assert replies[2].reply == "silent" and replies[2].model is None
    assert replies[3].reply == "garbled" and replies[3].model is None
    assert (replies[4].reply, replies[4].model) == ("clean", 2825)


def test_collides_sees_two_motors_but_not_one_or_none() -> None:
    _, one = make(SimServo(1))
    assert one.collides(1) is False and one.collides(2) is False
    _, two = make(SimServo(1, position=5), SimServo(1, position=900))
    assert two.collides(1) is True


def test_a_log_line_per_write_carries_no_values(caplog: pytest.LogCaptureFixture) -> None:
    _, ops = make(SimServo(1))
    with caplog.at_level(logging.INFO, logger="livebench.plugins.feetech.feetech_bus_ops"):
        ops.write(1, "id", 99)
    (record,) = [r for r in caplog.records if "feetech write" in r.getMessage()]
    text = record.getMessage()
    assert "field=id" in text and "verified=True" in text and "SIM0000001" in text
    assert "99" not in text


# ── calibration ───────────────────────────────────────────────────────────────────


def test_calibration_centres_the_middle_at_2047_and_shifts_the_range() -> None:
    _, ops = make()
    out = ops.calibration({1: 2100}, {1: 10}, {1: (1000, 3000)})
    assert out[1]["homing_offset"] == 10 + 2100 - 2047 == 63
    assert (out[1]["range_min"], out[1]["range_max"], out[1]["full_turn"]) == (947, 2947, 0)


def test_calibration_wraps_a_range_across_the_seam_and_clamps() -> None:
    _, ops = make()
    out = ops.calibration({1: 100}, {1: 0}, {1: (3900, 200)})
    assert out[1]["range_min"] == 2047 + (3900 - 100 - 4096) == 1751
    assert out[1]["range_max"] == 2147
    clamped = ops.calibration({1: 2047}, {1: 0}, {1: (0, 3000)})
    assert (clamped[1]["range_min"], clamped[1]["range_max"]) == (0, 3000)
    top = ops.calibration({1: 100}, {1: 0}, {1: (100, 2000)})
    assert top[1]["range_max"] == 2047 + 1900 - 0 and top[1]["range_min"] == 2047


def test_a_joint_whose_readings_wrap_is_saved_as_a_full_turn() -> None:
    _, ops = make()
    out = ops.calibration({1: 2047}, {1: 0}, {1: (0, 4095)})
    assert (out[1]["range_min"], out[1]["range_max"], out[1]["full_turn"]) == (0, 4095, 1)


def test_calibration_edge_at_plus_2048_is_nudged_one_tick_and_the_range_shifted() -> None:
    _, ops = make()
    out = ops.calibration({1: 4095}, {1: 0}, {1: (3000, 4095)})
    assert out[1]["homing_offset"] == 2047
    assert (out[1]["range_min"], out[1]["range_max"]) == (2048 + 3000 - 4095, 2048)
    low = ops.calibration({1: 0}, {1: -1}, {1: (0, 100)})
    assert low[1]["homing_offset"] == -2047
    assert (low[1]["range_min"], low[1]["range_max"]) == (2046, 2146)


def test_calibration_beyond_the_edge_is_not_calibratable() -> None:
    _, ops = make()
    with pytest.raises(BusRefused) as caught:
        ops.calibration({1: 4095}, {1: 1000}, {1: (0, 10)})
    assert caught.value.reason == "not_calibratable"


def test_calibration_blocker_names_mode_phase_and_silence() -> None:
    servo = SimServo(1)
    _, ops = make(servo)
    assert ops.calibration_blocker(1) is None
    servo.poke(33, 1)
    assert "mode" in (ops.calibration_blocker(1) or "").lower()
    servo.poke(33, 0)
    servo.poke(18, 0x10)
    assert ops.calibration_blocker(1) is not None
    assert ops.calibration_blocker(9) is not None  # unreadable


def _values(**kw: int) -> CalibrationValues:
    base = {"homing_offset": -1934, "range_min": 907, "range_max": 3220, "full_turn": 0}
    return CalibrationValues(**{**base, **kw})  # type: ignore[typeddict-item]


def test_apply_calibration_unlocks_writes_three_reads_back_and_locks() -> None:
    servo = SimServo(1)
    sim, ops = make(servo)
    result = ops.apply_calibration(1, _values())
    assert result.verified and result.steps == ("unlock", "write", "read back", "lock")
    assert [f.hex() for f in sim.frames(_WRITE)] == [
        "ffff0104033700c0",
        "ffff0105031f8e0f3a",
        "ffff010503098b035f",
        "ffff0105030b940c4b",
        "ffff0104033701bf",
    ]
    sim.power_cycle()
    assert (servo.get(31, 2), servo.get(9, 2), servo.get(11, 2)) == (0x0F8E, 907, 3220)


def test_apply_calibration_refused_with_torque_on_or_a_bad_range() -> None:
    servo = SimServo(1)
    servo.poke(40, 1)
    sim, ops = make(servo)
    with pytest.raises(BusRefused) as caught:
        ops.apply_calibration(1, _values())
    assert caught.value.reason == "precondition" and sim.frames(_WRITE) == []
    servo.poke(40, 0)
    for bad in (
        _values(range_min=3000, range_max=3000),
        _values(range_min=0, range_max=0),
        _values(range_max=5000),
        _values(homing_offset=2048),
    ):
        with pytest.raises(BusRefused):
            ops.apply_calibration(1, bad)
    assert sim.frames(_WRITE) == []


def test_apply_calibration_that_does_not_read_back_is_uncertain() -> None:
    servo = SimServo(1)
    servo.stuck.add(9)
    _, ops = make(servo)
    with pytest.raises(BusUncertain):
        ops.apply_calibration(1, _values())
    assert servo.get(55) == 1


def test_close_closes_the_port() -> None:
    sim, ops = make(SimServo(1))
    ops.close()
    assert sim.closed


def test_scan_reads_the_model_of_a_motor_that_reports_a_fault() -> None:
    _, ops = make(SimServo(1, error=0x20))
    (reply,) = ops.scan([1])
    assert (reply.reply, reply.model) == ("error_flagged", 777)


def test_a_write_to_a_faulted_motor_says_so_not_that_nothing_answered() -> None:
    sim, ops = make(SimServo(1, error=0x20))
    refused = refused_write(ops, sim, 1, "id", 9)
    assert refused.reason == "precondition" and "fault" in str(refused)


def test_a_wrapped_joint_is_saved_as_a_full_turn_whatever_span_was_seen() -> None:
    _, ops = make()
    out = ops.calibration({1: 2047}, {1: 0}, {1: (150, 3950)}, wrapped=[1])
    assert (out[1]["range_min"], out[1]["range_max"], out[1]["full_turn"]) == (0, 4095, 1)
    assert ops.calibration({1: 2047}, {1: 0}, {1: (150, 3950)})[1]["full_turn"] == 0
