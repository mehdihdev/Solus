"""SOLUSDEV-330 P4-06: the segment reader and the export (P4 spec section 1.5).

Segments are written here with the MCAP writer directly, as the recorder lays them out (one
json channel a device, topic = device id, payload the packet's json form, `log_time` the placed
time, `publish_time` the producer's time). No database, no artifact store.
"""

from __future__ import annotations

import io
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from mcap.reader import make_reader
from mcap.writer import CompressionType, Writer
from solus_api.graph.codec import encode_json
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.runs.models import RecordedPacket, RunManifest
from solus_api.livebench.runs.recording_reader import (
    ReadTally,
    RecordingRewrite,
    iter_segment,
    placed_devices,
    rewrite_recording,
)
from solus_api.livebench.runs.run_clock_types import RunClock

_TRR_START = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)
_TRR_ROBOT = uuid.UUID(int=0x6601)
_TRR_SERVO = "servo A"
_TRR_BOARD = "BOARD-0001"
_TRR_OTHER = "servo B"

Row = tuple[str, str, bytes, int, int]


def _trr_ns(moment: datetime) -> int:
    return (moment - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1) * 1000


def _trr_packet(device: str, second: float, value: float = 1.0) -> TelemetryPacket:
    return TelemetryPacket(
        device_id=device,
        timestamp=_TRR_START + timedelta(seconds=second),
        values={"position": value},
        units={"position": "deg"},
    )


def _trr_row(
    packet: TelemetryPacket, producer_at: datetime | None = None, *, topic: str | None = None
) -> Row:
    log_ns = _trr_ns(packet.timestamp)
    publish_ns = _trr_ns(producer_at) if producer_at is not None else log_ns
    payload = encode_json(packet).encode()
    return (topic or packet.device_id, "json", payload, log_ns, publish_ns)


def _trr_segment(rows: list[Row]) -> bytes:
    stream = io.BytesIO()
    writer = Writer(stream, chunk_size=1024 * 1024, compression=CompressionType.ZSTD)
    writer.start(profile="", library="test")
    schema = writer.register_schema(name="solus.TelemetryPacket", encoding="jsonschema", data=b"{}")
    channels: dict[tuple[str, str], int] = {}
    for topic, encoding, data, log_ns, publish_ns in rows:
        key = (topic, encoding)
        if key not in channels:
            channels[key] = writer.register_channel(
                topic=topic, message_encoding=encoding, schema_id=schema
            )
        writer.add_message(
            channel_id=channels[key], log_time=log_ns, data=data, publish_time=publish_ns
        )
    writer.finish()
    return stream.getvalue()


def _trr_read(
    data: bytes,
    devices: set[str],
    placed: set[str] | None = None,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> tuple[list[RecordedPacket], ReadTally]:
    tally = ReadTally()
    packets = list(
        iter_segment(
            data,
            devices=frozenset(devices),
            placed=frozenset(placed or set()),
            start=start,
            end=end,
            tally=tally,
        )
    )
    return packets, tally


def _trr_clock(device: str, basis: str) -> RunClock:
    return RunClock.model_validate(
        {"source": f"usb:{_TRR_BOARD}", "device_id": device, "basis": basis, "stamped_by": "device"}
    )


def test_a_placed_packet_keeps_its_placed_time_and_its_producer_time() -> None:
    placed = _trr_packet(_TRR_SERVO, 1.0, 12.5)
    producer = datetime(2026, 1, 1, 0, 0, 3, tzinfo=UTC)
    unplaced = _trr_packet(_TRR_OTHER, 2.0, 7.0)
    data = _trr_segment([_trr_row(placed, producer), _trr_row(unplaced, producer)])

    packets, tally = _trr_read(data, {_TRR_SERVO, _TRR_OTHER}, {_TRR_SERVO})

    assert [packet.device_id for packet in packets] == [_TRR_SERVO, _TRR_OTHER]
    first, second = packets
    assert isinstance(first, RecordedPacket) and isinstance(second, RecordedPacket)
    assert first.timestamp == placed.timestamp and first.producer_at == producer
    assert first.values == {"position": 12.5} and first.units == {"position": "deg"}
    assert second.timestamp == unplaced.timestamp and second.producer_at is None
    assert tally.decoded == 2 and tally.mismatched == 0 and tally.undecodable == 0


def test_a_placed_packet_whose_publish_time_is_its_log_time_has_no_producer_time() -> None:
    data = _trr_segment([_trr_row(_trr_packet(_TRR_SERVO, 1.0))])

    packets, _ = _trr_read(data, {_TRR_SERVO}, {_TRR_SERVO})

    assert packets[0].producer_at is None
    assert "producer_at" not in packets[0].model_dump()


def test_only_the_devices_asked_are_decoded_and_an_empty_set_decodes_nothing() -> None:
    data = _trr_segment(
        [_trr_row(_trr_packet(_TRR_SERVO, 1.0)), _trr_row(_trr_packet(_TRR_OTHER, 2.0))]
    )

    packets, tally = _trr_read(data, {_TRR_SERVO})
    nothing, empty_tally = _trr_read(data, set())

    assert [packet.device_id for packet in packets] == [_TRR_SERVO]
    assert tally.decoded == 1
    assert nothing == [] and empty_tally.decoded == 0


def test_a_payload_naming_another_device_than_its_topic_is_counted_and_dropped() -> None:
    hidden = _trr_packet(_TRR_OTHER, 1.0)
    data = _trr_segment(
        [_trr_row(hidden, topic=_TRR_SERVO), _trr_row(_trr_packet(_TRR_SERVO, 2.0))]
    )

    packets, tally = _trr_read(data, {_TRR_SERVO})

    assert [packet.device_id for packet in packets] == [_TRR_SERVO]
    assert tally.mismatched == 1 and tally.decoded == 1


def test_a_non_json_channel_is_skipped_and_garbage_counts_undecodable() -> None:
    good = _trr_packet(_TRR_SERVO, 3.0)
    log_ns = _trr_ns(_TRR_START)
    data = _trr_segment(
        [
            (_TRR_SERVO, "cdr", b"\x00\x01\x02", log_ns, log_ns),
            (_TRR_SERVO, "json", b"{not json", log_ns + 1000, log_ns + 1000),
            (_TRR_SERVO, "json", b'{"values": {}}', log_ns + 2000, log_ns + 2000),
            _trr_row(good),
        ]
    )

    packets, tally = _trr_read(data, {_TRR_SERVO})

    assert [packet.timestamp for packet in packets] == [good.timestamp]
    assert tally.skipped_topics == 1
    assert tally.undecodable == 2 and tally.decoded == 1


def test_start_and_end_limit_the_messages_by_log_time() -> None:
    rows = [_trr_row(_trr_packet(_TRR_SERVO, float(second))) for second in range(10)]
    data = _trr_segment(rows)

    packets, _ = _trr_read(
        data,
        {_TRR_SERVO},
        start=_TRR_START + timedelta(seconds=3),
        end=_TRR_START + timedelta(seconds=6),
    )

    seconds = [(packet.timestamp - _TRR_START).total_seconds() for packet in packets]
    assert seconds == [3.0, 4.0, 5.0, 6.0]


def test_messages_come_back_in_log_time_order() -> None:
    late = _trr_row(_trr_packet(_TRR_SERVO, 5.0))
    early = _trr_row(_trr_packet(_TRR_SERVO, 1.0))
    data = _trr_segment([late, early])

    packets, _ = _trr_read(data, {_TRR_SERVO})

    seconds = [(packet.timestamp - _TRR_START).total_seconds() for packet in packets]
    assert seconds == [1.0, 5.0]


def test_rewrite_recording_keeps_only_the_allowed_topics_with_their_times() -> None:
    producer = datetime(2026, 1, 1, tzinfo=UTC)
    first_rows = [
        _trr_row(_trr_packet(_TRR_SERVO, 1.0), producer),
        _trr_row(_trr_packet(_TRR_OTHER, 1.5)),
        _trr_row(_trr_packet(_TRR_SERVO, 2.0)),
    ]
    second_rows = [
        _trr_row(_trr_packet(_TRR_OTHER, 3.0)),
        _trr_row(_trr_packet(_TRR_SERVO, 3.5), producer + timedelta(seconds=1)),
    ]
    out = io.BytesIO()

    count = rewrite_recording(
        [_trr_segment(first_rows), _trr_segment(second_rows)], out, devices=frozenset({_TRR_SERVO})
    )

    out.seek(0)
    read = [
        (channel.topic, message.log_time, message.publish_time, message.data)
        for _schema, channel, message in make_reader(out).iter_messages(log_time_order=False)
    ]
    expected = [row for row in first_rows + second_rows if row[0] == _TRR_SERVO]
    assert count == 3
    assert read == [(topic, log, publish, data) for topic, _enc, data, log, publish in expected]
    assert [log for _topic, log, _pub, _data in read] == sorted(row[3] for row in expected)


def test_a_rewrite_fed_one_segment_at_a_time_writes_what_rewrite_recording_writes() -> None:
    """The export hands the writer one fetched segment at a time (S3.2): started, each segment
    added in turn, finished. The bytes and the count match the one-call rewrite."""
    segments = [
        _trr_segment(
            [_trr_row(_trr_packet(_TRR_SERVO, 1.0)), _trr_row(_trr_packet(_TRR_OTHER, 2))]
        ),
        _trr_segment([_trr_row(_trr_packet(_TRR_SERVO, 3.0))]),
    ]
    devices = frozenset({_TRR_SERVO})
    whole, piecewise = io.BytesIO(), io.BytesIO()
    count = rewrite_recording(segments, whole, devices=devices)

    rewrite = RecordingRewrite(piecewise, devices=devices)
    added = [rewrite.add(data) for data in segments]

    assert (added, rewrite.finish()) == ([1, 1], count)
    assert piecewise.getvalue() == whole.getvalue()


def test_a_rewrite_of_no_device_skips_every_segment_and_writes_an_empty_recording() -> None:
    out = io.BytesIO()
    rewrite = RecordingRewrite(out, devices=frozenset())

    assert rewrite.add(b"not even a recording") == 0  # never read: no device to copy
    assert rewrite.finish() == 0
    out.seek(0)
    assert list(make_reader(out).iter_messages()) == []


def test_rewrite_recording_with_no_device_writes_a_valid_empty_recording() -> None:
    out = io.BytesIO()

    count = rewrite_recording(
        [_trr_segment([_trr_row(_trr_packet(_TRR_SERVO, 1.0))])], out, devices=frozenset()
    )

    out.seek(0)
    assert count == 0
    assert list(make_reader(out).iter_messages()) == []


def test_the_rewritten_recording_reads_back_through_the_reader() -> None:
    out = io.BytesIO()
    rewrite_recording(
        [_trr_segment([_trr_row(_trr_packet(_TRR_SERVO, 1.0, 4.0))])],
        out,
        devices=frozenset({_TRR_SERVO}),
    )

    packets, _ = _trr_read(out.getvalue(), {_TRR_SERVO})

    assert [packet.values for packet in packets] == [{"position": 4.0}]


def test_placed_devices_reads_every_clock_row_that_is_not_wall() -> None:
    manifest = RunManifest(
        robot_id=_TRR_ROBOT,
        started_at=_TRR_START,
        clocks=[
            _trr_clock(_TRR_SERVO, "since_boot"),
            _trr_clock(_TRR_OTHER, "recorded"),
            _trr_clock("servo C", "wall"),
        ],
    )

    assert placed_devices(manifest) == frozenset({_TRR_SERVO, _TRR_OTHER})
    assert placed_devices(RunManifest(robot_id=_TRR_ROBOT, started_at=_TRR_START)) == frozenset()


@pytest.mark.parametrize("cut", [8, 40, 200])
def test_a_segment_with_its_footer_cut_raises_a_value_error_naming_no_payload(cut: int) -> None:
    marker = "position-marker-reading"
    packet = TelemetryPacket(device_id=_TRR_SERVO, timestamp=_TRR_START, values={marker: 1.0})
    data = _trr_segment([_trr_row(packet)] * 50)

    with pytest.raises(ValueError) as raised:
        _trr_read(data[:-cut], {_TRR_SERVO})

    assert marker not in str(raised.value)
    assert raised.value.__cause__ is None or marker not in str(raised.value.__cause__)


def test_bytes_that_are_no_recording_raise_a_value_error() -> None:
    with pytest.raises(ValueError):
        _trr_read(b"not a recording at all", {_TRR_SERVO})
