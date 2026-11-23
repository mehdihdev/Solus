"""The AUTHORED servo-bus simulator behaves like the wire it claims to be (SOLUSDEV-326 P7-T2)."""

import json
from pathlib import Path

import pytest
from livebench.hardware.channel import Frame
from livebench.plugins.feetech.feetech_codec import FeetechCodec
from servo_bus_sim import ServoBusSim, SimServo, sim_status_reply

_FIXTURES = Path(__file__).parent / "fixtures" / "servo_bus"
codec = FeetechCodec()


def ask(sim: ServoBusSim, frame: bytes) -> bytes:
    sim.send(Frame(payload=frame))
    out = sim.recv()
    return out.payload if out else b""


def entries(name: str) -> list[dict[str, str]]:
    return json.loads((_FIXTURES / name).read_text())["entries"]  # type: ignore[no-any-return]


def test_fixtures_are_labelled_and_requests_are_valid_frames() -> None:
    for name, label in (("recorded.json", "RECORDED"), ("authored.json", "AUTHORED")):
        for entry in entries(name):
            raw = bytes.fromhex(entry["request_hex"])
            assert entry["label"] == label and entry["provenance"]
            assert (~sum(raw[2:-1]) & 0xFF) == raw[-1]
            if label == "AUTHORED":
                assert entry["reason"]


def test_recorded_and_authored_replies_match_the_simulator() -> None:
    sim = ServoBusSim([SimServo(1)])
    sim.servos[0].set_position(2048)
    sim.servos[0].poke(55, 0)  # unlocked, so the authored write frames take effect
    for entry in entries("recorded.json") + entries("authored.json"):
        if entry["reply_hex"] is not None:
            assert ask(sim, bytes.fromhex(entry["request_hex"])).hex() == entry["reply_hex"]


def test_authored_write_frames_are_what_the_codec_builds() -> None:
    sts = codec.table
    assert codec.write(1, sts["Lock"], 0).hex() == "ffff0104033700c0"
    assert codec.write(1, sts["ID"], 6).hex() == "ffff0104030506ec"
    assert codec.write(6, sts["Lock"], 1).hex() == "ffff0604033701ba"
    assert codec.write(1, sts["Homing_Offset"], 0x0F8E).hex() == "ffff0105031f8e0f3a"
    assert codec.write(1, sts["Min_Position_Limit"], 907).hex() == "ffff010503098b035f"
    assert codec.write(1, sts["Max_Position_Limit"], 3220).hex() == "ffff0105030b940c4b"


def test_a_silent_id_and_a_disconnected_servo_stay_silent() -> None:
    sim = ServoBusSim([SimServo(1, connected=False), SimServo(2)])
    assert ask(sim, codec.ping(1)) == b"" and ask(sim, codec.ping(3)) == b""
    assert ask(sim, codec.ping(2)) == sim_status_reply(2)


def test_servos_at_another_port_rate_are_silent() -> None:
    sim = ServoBusSim([SimServo(1, baud_index=1)], port_baud=1_000_000)
    assert ask(sim, codec.ping(1)) == b""
    assert ask(ServoBusSim([SimServo(1, baud_index=1)], port_baud=500_000), codec.ping(1)) != b""


def test_error_byte_is_carried_in_every_reply() -> None:
    sim = ServoBusSim([SimServo(1, error=0x04)])
    assert ask(sim, codec.ping(1)) == sim_status_reply(1, b"", 0x04)


def test_two_servos_at_one_id_collide_unless_in_sync() -> None:
    pair = [SimServo(1), SimServo(1, model=2825)]
    garbled = ask(ServoBusSim(pair), codec.read_model(1))
    assert FeetechCodec.parse_reply(garbled, servo_id=1) is None
    synced = ask(ServoBusSim([SimServo(1), SimServo(1)], in_sync=True), codec.read_model(1))
    assert FeetechCodec.parse_reply(synced, servo_id=1) == (777).to_bytes(2, "little")


def test_id_write_acks_with_the_old_or_the_new_id() -> None:
    for ack, expected in (("old", 1), ("new", 6)):
        sim = ServoBusSim([SimServo(1, ack_id=ack)])
        sim.servos[0].poke(55, 0)
        assert ask(sim, codec.write(1, codec.table["ID"], 6))[2] == expected
        assert ask(sim, codec.ping(6)) != b"" and ask(sim, codec.ping(1)) == b""


def test_response_level_zero_sends_no_write_ack_but_still_answers_reads() -> None:
    sim = ServoBusSim([SimServo(1)])
    sim.servos[0].poke(8, 0)
    assert ask(sim, codec.write_goal_position(1, 100)) == b""
    assert sim.servos[0].get(42, 2) == 100
    assert ask(sim, codec.ping(1)) != b""


def test_power_cycle_reverts_eeprom_written_under_lock_and_resets_ram() -> None:
    servo = SimServo(1)
    sim = ServoBusSim([servo])
    ask(sim, codec.write(1, codec.table["Homing_Offset"], 100))  # Lock 1: not persisted
    ask(sim, codec.write_torque(1, enabled=True))
    sim.power_cycle()
    assert servo.get(31, 2) == 0 and servo.get(40) == 0 and servo.get(55) == 1
    ask(sim, codec.write(1, codec.table["Lock"], 0))
    ask(sim, codec.write(1, codec.table["Homing_Offset"], 100))
    sim.power_cycle()
    assert servo.get(31, 2) == 100


def test_strict_mode_fails_on_an_unplanned_frame_and_the_transcript_records_the_rest() -> None:
    sim = ServoBusSim([SimServo(1)], strict_frames={codec.ping(1)})
    assert ask(sim, codec.ping(1)) != b""
    with pytest.raises(AssertionError, match="unplanned frame"):
        sim.send(Frame(payload=codec.ping(2)))
    assert [req for req, _ in sim.transcript] == [codec.ping(1)]
    assert sim.frames(0x01) == [codec.ping(1)] and sim.frames(0x03) == []


def test_broadcast_writes_apply_and_nothing_answers() -> None:
    sim = ServoBusSim([SimServo(1), SimServo(2)])
    assert ask(sim, codec.write_torque(254, enabled=True)) == b""
    assert [s.get(40) for s in sim.servos] == [1, 1]


def test_bad_frames_and_stuck_registers_are_ignored() -> None:
    sim = ServoBusSim([SimServo(1)])
    assert ask(sim, b"\xff\xff\x01\x02\x01\x00") == b""  # bad checksum
    sim.servos[0].stuck.add(40)
    ask(sim, codec.write_torque(1, enabled=True))
    assert sim.servos[0].get(40) == 0
    sim.close()
    assert sim.closed and sim.recv() is None
