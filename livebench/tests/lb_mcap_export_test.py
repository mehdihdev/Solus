"""CON-03: viz-out — LB-06 packets → Foxglove-consumable MCAP, and the round trip."""

import io
from datetime import UTC, datetime, timedelta

from livebench.telemetry.mcap_export import write_packets
from livebench.telemetry.mcap_ingest import read_packets
from mcap.reader import make_reader
from solus_api.graph.packet import TelemetryPacket

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def test_export_then_read_round_trips() -> None:
    packets = [
        TelemetryPacket(
            device_id="motor-1",
            timestamp=T0 + timedelta(seconds=i),
            values={"rpm": 100.0 * i},
            seq=i,
        )
        for i in range(1, 4)
    ] + [TelemetryPacket(device_id="imu", timestamp=T0, values={"ax": 0.5}, units={"ax": "m/s^2"})]
    buf = io.BytesIO()

    written = write_packets(buf, packets)
    buf.seek(0)
    read_back = list(read_packets(buf))

    assert written == 4
    assert sorted(read_back, key=lambda p: (p.device_id, p.seq or 0)) == sorted(
        packets, key=lambda p: (p.device_id, p.seq or 0)
    )


def test_export_writes_one_json_channel_per_device() -> None:
    packets = [
        TelemetryPacket(device_id="a", timestamp=T0, values={"v": 1.0}),
        TelemetryPacket(device_id="b", timestamp=T0, values={"v": 2.0}),
        TelemetryPacket(device_id="a", timestamp=T0 + timedelta(seconds=1), values={"v": 3.0}),
    ]
    buf = io.BytesIO()
    write_packets(buf, packets)
    buf.seek(0)

    summary = make_reader(buf).get_summary()
    assert summary is not None
    channels = {c.topic: c.message_encoding for c in summary.channels.values()}

    assert channels == {"a": "json", "b": "json"}


class _Placed(TelemetryPacket):
    """A packet as a run keeps it (SOLUSDEV-330 P3): `timestamp` on the session's time axis,
    `producer_at` the producer's own time, set only when the session placed the packet."""

    producer_at: datetime | None = None


def _message_times(packets: list[TelemetryPacket]) -> list[tuple[int, int]]:
    buf = io.BytesIO()
    write_packets(buf, packets)
    buf.seek(0)
    return [
        (message.log_time, message.publish_time)
        for _, _, message in make_reader(buf).iter_messages(log_time_order=False)
    ]


def _ns(moment: datetime) -> int:
    return (moment - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1) * 1_000


def test_a_placed_packet_publishes_at_its_producers_time_and_logs_at_its_placed_time() -> None:
    since_boot = datetime(1970, 1, 1, 1, 11, tzinfo=UTC) + timedelta(microseconds=7)
    placed = _Placed(device_id="usb:B", timestamp=T0, values={"a": 1.0}, producer_at=since_boot)
    assert _message_times([placed]) == [(_ns(T0), _ns(since_boot))]


def test_a_packet_without_a_producer_time_writes_both_times_from_its_timestamp() -> None:
    as_sent = T0 + timedelta(seconds=2, microseconds=3)
    plain = TelemetryPacket(device_id="a", timestamp=as_sent, values={"v": 1.0})
    unplaced = _Placed(device_id="b", timestamp=as_sent, values={"v": 2.0})
    assert _message_times([plain, unplaced]) == [(_ns(as_sent), _ns(as_sent))] * 2


def test_a_producer_time_outside_the_safe_range_publishes_at_its_log_time() -> None:
    """Above `MAX_SAFE_INT` µs (an imported run keeps the `producer_at` it carries) as below
    zero: the export still writes, and reads back, with publish time = log time."""
    packets: list[TelemetryPacket] = [
        _Placed(device_id=device, timestamp=T0, values={"v": 1.0}, producer_at=producer_at)
        for device, producer_at in (
            ("a", datetime(9999, 1, 1, tzinfo=UTC)),
            ("b", datetime(1969, 1, 1, tzinfo=UTC)),
        )
    ]
    buf = io.BytesIO()

    assert _message_times(packets) == [(_ns(T0), _ns(T0))] * 2
    write_packets(buf, packets)
    buf.seek(0)
    assert [packet.timestamp for packet in read_packets(buf)] == [T0, T0]


def test_export_of_nothing_writes_a_valid_empty_file() -> None:
    buf = io.BytesIO()

    written = write_packets(buf, [])
    buf.seek(0)

    assert written == 0
    assert list(read_packets(buf)) == []
