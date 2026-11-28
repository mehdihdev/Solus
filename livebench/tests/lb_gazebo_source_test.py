"""LB-01 / SOLUSDEV-322 P3-T5: Gazebo topic echo (JSON lines) → LB-06 packets. A `joint_state`
topic splits into one packet per joint (`<world>/<model>/<joint>`, rad / rad/s); the binary comes
from `SOLUS_GAZEBO_PATH` only; the live subprocess path runs against the recorded fixture CLI."""

import asyncio
import json
import logging
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from livebench.sim import gazebo_source
from livebench.sim.gazebo_family import GazeboNotAvailableError, find_exe
from livebench.sim.gazebo_source import (
    GazeboTopicSource,
    packets_from_json_lines,
    stdout_lines,
)
from solus_api.graph.packet import TelemetryPacket

T0 = datetime(2026, 1, 1, tzinfo=UTC)
GZ8 = Path(__file__).resolve().parent / "fixtures" / "bin" / "gz8"
JOINT_TOPIC = "/world/empty/model/twolink/joint_state"
# Recorded from Harmonic gz 8.15.0 on 2026-11-09 (see fixtures/bin/gz_replay.py).
JOINT_LINE = (
    b'{"header":{"stamp":{"sec":"15","nsec":838000000}},"name":"twolink","id":10,'
    b'"joint":[{"name":"shoulder","id":20,"axis1":{"xyz":{"y":1},"limitLower":-1.57,'
    b'"limitUpper":1.57,"position":0.91339023173050071,"velocity":0.71177044306127879}},'
    b'{"name":"elbow","id":21,"axis1":{"xyz":{"y":1},"position":0.013115564070374449,'
    b'"velocity":0.12584293534387486}}]}'
)


async def lines(*items: bytes) -> AsyncIterator[bytes]:
    for item in items:
        yield item


def clock() -> datetime:
    return T0


async def test_json_lines_become_packets_with_topic_as_device() -> None:
    reader = lines(b'{"position": 1.5, "velocity": -0.2}', b'{"position": 1.6}')

    packets = [p async for p in packets_from_json_lines("/model/arm/joint", reader, clock=clock)]

    assert len(packets) == 2
    assert packets[0].device_id == "/model/arm/joint"
    assert packets[0].values == {"position": 1.5, "velocity": -0.2}
    assert packets[0].timestamp == T0


async def test_malformed_and_non_numeric_lines_are_skipped() -> None:
    reader = lines(b"{broken", b'{"state": "ok"}', b'{"v": 2.0}', b"")

    packets = [p async for p in packets_from_json_lines("/t", reader, clock=clock)]

    assert [p.values for p in packets] == [{"v": 2.0}]


async def test_nested_gz_messages_flatten() -> None:
    reader = lines(b'{"pose": {"position": {"x": 1.0, "z": 3.0}}}')

    packets = [p async for p in packets_from_json_lines("/pose", reader, clock=clock)]

    assert packets[0].values == {"pose.position.x": 1.0, "pose.position.z": 3.0}


async def test_joint_state_message_splits_into_one_packet_per_joint() -> None:
    packets = [
        p async for p in packets_from_json_lines(JOINT_TOPIC, lines(JOINT_LINE), clock=clock)
    ]

    assert [p.device_id for p in packets] == ["empty/twolink/shoulder", "empty/twolink/elbow"]
    shoulder = packets[0]
    assert shoulder.values == {
        "shoulder.position": 0.91339023173050071,
        "shoulder.velocity": 0.71177044306127879,
    }
    assert shoulder.units == {"shoulder.position": "rad", "shoulder.velocity": "rad/s"}
    assert shoulder.timestamp == T0
    assert packets[1].values["elbow.position"] == pytest.approx(0.013115564070374449)


async def test_joint_state_drops_non_finite_and_hostile_joints() -> None:
    line = (
        b'{"joint":[{"name":"ok","axis1":{"position":0.5,"velocity":"fast"}},'
        b'{"name":"nan","axis1":{"position":NaN}},{"name":42,"axis1":{"position":1}},'
        b'{"name":"' + b"x" * 300 + b'","axis1":{"position":1}},"not-a-joint"]}'
    )

    packets = [p async for p in packets_from_json_lines(JOINT_TOPIC, lines(line), clock=clock)]

    assert [p.device_id for p in packets] == ["empty/twolink/ok", "empty/twolink/nan"]
    assert packets[0].values == {"ok.position": 0.5}  # a non-numeric velocity is not a signal
    assert packets[0].units == {"ok.position": "rad"}
    # A NaN is not a signal; the omitted velocity is proto3's zero (P9 defect 1).
    assert packets[1].values == {"nan.velocity": 0.0}


async def test_a_joint_resting_at_zero_streams_zeros_not_nothing() -> None:
    # proto3 JSON omits zero values: a joint at rest at 0 rad prints an axis with neither key
    # (P9 part 2, defect 1). Only a joint with no axis object at all is not a reading.
    line = (
        b'{"joint":[{"name":"rest","axis1":{"xyz":{"y":1}}},'
        b'{"name":"moving","axis1":{"velocity":0.25}},{"name":"bare"}]}'
    )

    packets = [p async for p in packets_from_json_lines(JOINT_TOPIC, lines(line), clock=clock)]

    assert [p.device_id for p in packets] == ["empty/twolink/rest", "empty/twolink/moving"]
    assert packets[0].values == {"rest.position": 0.0, "rest.velocity": 0.0}
    assert packets[0].units == {"rest.position": "rad", "rest.velocity": "rad/s"}
    assert packets[1].values == {"moving.position": 0.0, "moving.velocity": 0.25}


def test_source_refuses_flag_shaped_topics_and_requires_one() -> None:
    with pytest.raises(ValueError):
        GazeboTopicSource([], exe=GZ8 / "gz")
    with pytest.raises(ValueError):
        GazeboTopicSource(["-rf"], exe=GZ8 / "gz")
    assert GazeboTopicSource(["/t"], exe=GZ8 / "gz").argv("/t") == [
        str(GZ8 / "gz"), "topic", "-e", "-t", "/t", "--json-output",
    ]  # fmt: skip


async def test_live_fixture_echo_streams_per_joint_packets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")  # the fixture is reached by SOLUS_GAZEBO_PATH only
    exe = find_exe("gz", env={"SOLUS_GAZEBO_PATH": str(GZ8)})
    with pytest.raises(GazeboNotAvailableError):
        find_exe("gz", env={})

    packets = [p async for p in GazeboTopicSource([JOINT_TOPIC], exe=exe)]

    assert len(packets) == 6  # three recorded messages × two joints
    assert {p.device_id for p in packets} == {"empty/twolink/shoulder", "empty/twolink/elbow"}
    assert all(
        p.units["shoulder.velocity"] == "rad/s" for p in packets if "shoulder" in p.device_id
    )


async def test_an_overlong_stdout_line_drops_itself_not_the_stream() -> None:
    # 200 000 bytes is past asyncio's 64 KiB StreamReader limit (readline() would raise ValueError
    # and end the topic) and past MAX_PACKET_BYTES, so the line can never be a packet anyway.
    child = (
        "import sys; w = sys.stdout.write; w('x' * 200000 + '\\n'); "
        "w('{\"v\": 2.0}\\n'); w('y' * 70000); w('\\n{\"v\": 3.0}\\n'); w('{\"v\": 4.0}')"
    )
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", child, stdout=asyncio.subprocess.PIPE
    )

    packets = [p async for p in packets_from_json_lines("/t", stdout_lines(proc), clock=clock)]
    await proc.wait()

    assert [p.values for p in packets] == [{"v": 2.0}, {"v": 3.0}, {"v": 4.0}]


async def test_topic_child_never_sees_planted_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOLUS_DATABASE_URL", "postgresql://planted")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "planted-key")
    monkeypatch.setenv("GZ_PARTITION", "bench")
    source = GazeboTopicSource(["/t"], exe=GZ8 / "gz")

    proc = await source._spawn(
        [sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"]
    )
    assert proc.stdout is not None
    child = json.loads(await proc.stdout.read())
    await source.aclose()

    assert child["GZ_PARTITION"] == "bench" and "PATH" in child
    assert not {"SOLUS_DATABASE_URL", "ANTHROPIC_API_KEY"} & set(child)


# ------------------------------------------- a publisher faster than the session (P9 defect 2)


def _packet(device: str, value: float) -> TelemetryPacket:
    return TelemetryPacket(device_id=device, timestamp=T0, values={"v": value})


class _BurstSource(GazeboTopicSource):
    """Each topic emits its burst at once (no await between packets, like a 1 kHz pipe read in
    one chunk), then stays open until the test releases it."""

    def __init__(self, bursts: dict[str, list[TelemetryPacket]]) -> None:
        super().__init__(list(bursts), exe=GZ8 / "gz")
        self.bursts, self.release, self.sent = bursts, asyncio.Event(), asyncio.Event()
        self._unsent = len(bursts)

    async def _topic_packets(self, topic: str) -> AsyncIterator[TelemetryPacket]:
        for packet in self.bursts[topic]:
            yield packet
        self._unsent -= 1
        if not self._unsent:
            self.sent.set()
        await self.release.wait()


async def test_a_flooding_publisher_delivers_the_newest_packet_per_device(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(gazebo_source, "_now", lambda: 0.0, raising=False)  # no interval passes
    burst = 1000
    source = _BurstSource(
        {f"/{d}": [_packet(d, float(i)) for i in range(burst)] for d in ("a", "b")}
    )
    stream = aiter(source)

    with caplog.at_level(logging.WARNING, logger=gazebo_source.__name__):
        first = await asyncio.wait_for(anext(stream), 5)  # a waiting session takes the first
        await asyncio.wait_for(source.sent.wait(), 5)  # ...then is busy while both bursts land
        later = [await asyncio.wait_for(anext(stream), 5) for _ in range(2)]
        source.release.set()
        rest = [p async for p in stream]

    assert (first.device_id, first.values) == ("a", {"v": 0.0})
    assert {p.device_id: p.values for p in later} == {
        "a": {"v": burst - 1.0},
        "b": {"v": burst - 1.0},
    }  # what the busy session had not taken yet was replaced, not queued behind
    assert rest == []
    dropped = 2 * burst - 3  # everything but a's first and each device's newest
    lines = [r.getMessage() for r in caplog.records if "dropped" in r.getMessage()]
    assert lines == [f"gz source dropped stale packets: n={dropped} total={dropped}"]


async def test_undelivered_devices_are_bounded_oldest_dropped_first() -> None:
    devices = [f"d{i}" for i in range(gazebo_source.MAX_PENDING_DEVICES + 44)]
    buffer = gazebo_source.LatestPerDevice("gz")

    for device in devices:
        buffer.put(_packet(device, 1.0))
    buffer.put(None)
    out = []
    while (packet := await asyncio.wait_for(buffer.next(pumps=1), 5)) is not None:
        out.append(packet.device_id)

    assert out == devices[44:]
    assert buffer.dropped == 44


async def test_drops_are_logged_at_most_once_per_interval(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    now = [0.0]
    monkeypatch.setattr(gazebo_source, "_now", lambda: now[0], raising=False)
    buffer = gazebo_source.LatestPerDevice("gz")

    with caplog.at_level(logging.WARNING, logger=gazebo_source.__name__):
        for step in range(40):  # 39 drops, the clock a quarter interval on per packet
            now[0] = step * gazebo_source.DROP_LOG_INTERVAL_S / 4
            buffer.put(_packet("a", float(step)))
        buffer.flush()

    counts = [r.getMessage() for r in caplog.records if "dropped" in r.getMessage()]
    assert counts == [
        f"gz source dropped stale packets: n=4 total={4 * k}" for k in range(1, 10)
    ] + ["gz source dropped stale packets: n=3 total=39"]
    assert buffer.dropped == 39
