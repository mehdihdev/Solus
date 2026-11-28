"""SOLUSDEV-330 P4: a run's full-rate recording read back (P4 spec section 1.5).

Pure: no database, no artifact store, no asyncio. Bytes in, packets out. A segment is one MCAP
file as the recorder writes it: one json channel a device, its topic the device id, its payload
the packet's json form (`graph.codec.encode_json`), `log_time` the placed time and
`publish_time` the producer's own time when the session placed the packet.

Who sees what (decision 17): every read takes the device ids the caller may read and decodes
only those topics (an MCAP `topics=` list includes, it never excludes); an empty set decodes
nothing, never "all devices". A payload whose `device_id` is not its topic is never yielded.

A segment is untrusted bytes: records are bounded (`record_size_limit`), one bad message is
counted and dropped, and a file the MCAP reader cannot walk (a cut footer, garbage) raises one
`ValueError` naming only the failure's type, never a payload.
"""

from __future__ import annotations

import io
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import IO, Any, Final

from mcap.reader import SeekingReader
from mcap.writer import CompressionType, Writer

from solus_api.graph.codec import decode_json
from solus_api.livebench.runs.models import RecordedPacket, RunManifest
from solus_api.livebench.runs.recording_types import (
    SEGMENT_CHUNK_BYTES,
    RecordingSegment,
    RunRecording,
)

_RR_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_RR_RECORD_LIMIT: Final = 4 * SEGMENT_CHUNK_BYTES
_RR_ENCODING: Final = "json"
_RR_SCHEMA: Final = "solus.TelemetryPacket"
_RR_SCHEMA_ENCODING: Final = "jsonschema"
_RR_LIBRARY: Final = "solus"
_RR_UNREADABLE: Final = "recording segment unreadable"


@dataclass
class ReadTally:
    """What a read decoded and what it left out, counted across the segments it is handed."""

    decoded: int = 0
    mismatched: int = 0
    undecodable: int = 0
    skipped_topics: int = 0


def _rr_ns(moment: datetime) -> int:
    """An aware instant as integer nanoseconds since the epoch (µs exact, as the packets)."""
    delta = moment - _RR_EPOCH
    micros = delta.days * 86_400_000_000 + delta.seconds * 1_000_000 + delta.microseconds
    return micros * 1000


def _rr_at(ns: int) -> datetime | None:
    """Nanoseconds since the epoch as an aware UTC instant; None when out of range."""
    try:
        return _RR_EPOCH + timedelta(microseconds=ns // 1000)
    except OverflowError:
        return None


def _rr_records(
    data: bytes, devices: frozenset[str], start_ns: int | None, end_ns: int | None
) -> Iterator[tuple[Any, Any]]:
    """The (channel, message) pairs of `devices`' topics in log-time order. Any failure of the
    MCAP reader becomes one `ValueError` that names the failure's type only."""
    try:
        reader = SeekingReader(io.BytesIO(data), record_size_limit=_RR_RECORD_LIMIT)
        messages = reader.iter_messages(
            topics=sorted(devices), start_time=start_ns, end_time=end_ns, log_time_order=True
        )
        for _schema, channel, message in messages:
            if channel.topic in devices:
                yield channel, message
    except Exception as exc:  # the MCAP reader raises many unrelated types on hostile bytes
        raise ValueError(f"{_RR_UNREADABLE}: {type(exc).__name__}") from None


def _rr_packet(
    topic: str, message: Any, is_placed: bool, tally: ReadTally
) -> RecordedPacket | None:
    """One json message as a recorded packet, or None (counted) when it cannot be one."""
    try:
        packet = decode_json(message.data)
    except ValueError:
        tally.undecodable += 1
        return None
    if packet.device_id != topic:
        tally.mismatched += 1
        return None
    tally.decoded += 1
    fields: dict[str, Any] = dict(packet)
    fields_set = set(packet.model_fields_set)
    if is_placed and message.publish_time != message.log_time:
        producer_at = _rr_at(message.publish_time)
        if producer_at is not None:
            fields["producer_at"] = producer_at
            fields_set.add("producer_at")
    return RecordedPacket.model_construct(_fields_set=fields_set, **fields)


def iter_segment(
    data: bytes,
    *,
    devices: frozenset[str],
    placed: frozenset[str],
    start: datetime | None = None,
    end: datetime | None = None,
    tally: ReadTally,
) -> Iterator[RecordedPacket]:
    """The packets of `devices` in one segment, in log-time order. `start` and `end` bound the
    log time, both inclusive. `producer_at` is the publish time for a device in `placed` whose
    publish time differs from its log time, else None. Raises `ValueError` on bytes that are no
    readable MCAP."""
    if not devices:
        return
    start_ns = None if start is None else max(0, _rr_ns(start))
    end_ns = None if end is None else max(0, _rr_ns(end) + 1)
    skipped: set[int] = set()
    for channel, message in _rr_records(data, devices, start_ns, end_ns):
        if channel.message_encoding != _RR_ENCODING:
            if channel.id not in skipped:
                skipped.add(channel.id)
                tally.skipped_topics += 1
            continue
        packet = _rr_packet(channel.topic, message, channel.topic in placed, tally)
        if packet is not None:
            yield packet


def _rr_copy(
    writer: Any, schema_id: int, channels: dict[str, int], data: bytes, devices: frozenset[str]
) -> int:
    """Copies one segment's json messages of `devices` into `writer`; returns how many."""
    count = 0
    for channel, message in _rr_records(data, devices, None, None):
        if channel.message_encoding != _RR_ENCODING:
            continue
        if channel.topic not in channels:
            channels[channel.topic] = writer.register_channel(
                topic=channel.topic, message_encoding=_RR_ENCODING, schema_id=schema_id
            )
        writer.add_message(
            channel_id=channels[channel.topic],
            log_time=message.log_time,
            data=message.data,
            publish_time=message.publish_time,
            sequence=message.sequence,
        )
        count += 1
    return count


class RecordingRewrite:
    """One MCAP being written to `out` (zstd chunks of `SEGMENT_CHUNK_BYTES`) a segment at a
    time: started when built, each segment's json messages of `devices` copied by `add` in
    log-time order (payloads, log and publish times as they are), closed by `finish`. So a
    caller holds one segment at a time, and each step can run in a worker thread of its own.
    With no device no segment is read and the result is a valid recording with no message."""

    def __init__(self, out: IO[bytes], *, devices: frozenset[str]) -> None:
        self._devices = devices
        self._writer = Writer(out, chunk_size=SEGMENT_CHUNK_BYTES, compression=CompressionType.ZSTD)
        self._writer.start(profile="", library=_RR_LIBRARY)
        self._schema_id = self._writer.register_schema(
            name=_RR_SCHEMA, encoding=_RR_SCHEMA_ENCODING, data=b"{}"
        )
        self._channels: dict[str, int] = {}
        self._count = 0

    def add(self, data: bytes) -> int:
        """Copy one segment; returns how many messages it gave. Raises `ValueError` on bytes
        that are no readable MCAP."""
        if not self._devices:
            return 0
        copied = _rr_copy(self._writer, self._schema_id, self._channels, data, self._devices)
        self._count += copied
        return copied

    def finish(self) -> int:
        """Write the summary and footer; returns the count of every message added."""
        self._writer.finish()
        return self._count


def rewrite_recording(segments: Iterable[bytes], out: IO[bytes], *, devices: frozenset[str]) -> int:
    """One MCAP written to `out` holding every json message of `devices` from `segments`, read
    one segment at a time in the order given (`RecordingRewrite`). Returns the count."""
    rewrite = RecordingRewrite(out, devices=devices)
    for data in segments if devices else ():
        rewrite.add(data)
    return rewrite.finish()


def offset_at(origin: datetime, ms: int) -> datetime:
    """`ms` after `origin`; the latest instant a datetime holds when that is past it."""
    try:
        return origin + timedelta(milliseconds=ms)
    except OverflowError:
        return datetime.max.replace(tzinfo=UTC)


def overlapping_segments(
    segments: Sequence[RecordingSegment], start: datetime, end: datetime | None
) -> list[RecordingSegment]:
    """The segments holding a message between `start` and `end` (None: the run's end), in
    index order."""
    return [
        segment
        for segment in sorted(segments, key=lambda one: one.index)
        if segment.to_at >= start and (end is None or segment.from_at <= end)
    ]


def recording_uncovered(recording: RunRecording, start: datetime, end: datetime | None) -> bool:
    """Whether `recording` leaves part of `[start, end]` (None: to the run's end) unwritten:
    past the stop of a capped or failed recording, or over a gap. A drop no gap spans (more
    dropped than the gaps count) may lie anywhere past the last segment: it marks only a window
    reaching past that segment."""
    last = max((segment.to_at for segment in recording.segments), default=None)
    unspanned = recording.dropped > sum(gap.count for gap in recording.gaps)
    stops = [at for at in (recording.stopped_at, last if unspanned else None) if at]
    if any(end is None or end > at for at in stops):
        return True
    return any(gap.to_at >= start and (end is None or gap.from_at <= end) for gap in recording.gaps)


def placed_devices(manifest: RunManifest) -> frozenset[str]:
    """The device ids whose clock row has a basis other than "wall": the session placed their
    packets, so a segment's publish time is their producer's own time."""
    return frozenset(clock.device_id for clock in manifest.clocks if clock.basis != "wall")
