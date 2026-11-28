"""SOLUSDEV-330 P6: the child's sensor segments (P6 spec 1.11): a recording's pictures, H.264 units,
polar scans and clouds in MCAP files the committed frames guard reads.

One file a segment (`<run id>-s<NNN>-<index:05d>.mcap`, 0600, `NNN` the device's number in the
order the run met it), one channel whose topic is the device id, uncompressed chunks, a summary
and a chunk index. A segment closes, as live, at 60 s of RECORDED time or 16 MiB, before a key
unit (every picture and scan is one); and before any unit when it would pass the child's file
limit (`CHILD_FILE_BYTES`, with room for its open chunk and summary) or twice the age, after which
an H.264 device waits for its next key unit. Every device shares the run's `RecordingBudget` (the
telemetry writer's too) and its `MAX_VIDEO_SEGMENTS`: at the cap every device stops
(`session_cap`); past the segment count a device stops when it needs a new segment
(`segment_limit`). Whatever is not written is counted on its device (`SensorDeviceTotals`); past
`MAX_VIDEO_DEVICES` devices the share is None and the media go on (P5b's rule).

An H.264 unit is checked for structure only (`media_units.parse_unit`); its codec is read from
the device's first SPS, and a device with no SPS before its first key unit stays raw
(`no_key_unit`). Synchronous, one thread: the child is single-purpose. Pure but for its files.
"""

from __future__ import annotations

import contextlib
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Final, Literal
from uuid import UUID

from mcap.writer import CompressionType, Writer

from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.livebench.media_units import (
    MEDIA_FLAG_KEY,
    MEDIA_UNIT_VERSION,
    AccessUnit,
    UnitError,
    parse_unit,
)
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings.convert_media import StoredPicture
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs.recording_budget import RecordingBudget
from solus_api.livebench.runs.recording_writer import claim_spool
from solus_api.livebench.runs.video_frames import VIDEO_MESSAGE_ENCODING

#: one codec byte (1 JPEG, 2 PNG), then the picture's bytes
IMAGE_MESSAGE_ENCODING: Final = "solus.image"
#: angle_min f32le, angle_increment f32le, count u32le, ranges f32le[count] (NaN: no return)
SCAN_MESSAGE_ENCODING: Final = "solus.scan"
#: count u32le, xyz f32le[3 x count]
POINTS_MESSAGE_ENCODING: Final = "solus.points"
IMAGE_CODECS: Final = {1: "image/jpeg", 2: "image/png"}
SENSOR_PRODUCER: Final = "recording"

type SensorKind = Literal["camera", "lidar"]

_SS_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_SS_NS_PER_US: Final = 1_000
_SS_US_PER_SECOND: Final = 1_000_000
_SS_FILE_FLAGS: Final = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
_SS_FILE_MODE: Final = 0o600
#: what an open segment may still add past its file's size before its footer: the chunk not
#: yet flushed (at most `SEGMENT_CHUNK_BYTES`), its message index, the summary and the footer
_SS_HARD_RESERVE: Final = 2 * rt.SEGMENT_CHUNK_BYTES
#: drops within this of a gap join it (the run totals' rule, run_recorder._RREC_GAP_JOIN)
_SS_GAP_JOIN: Final = timedelta(seconds=1)
_SS_MAX_DEVICES: Final = 1000  # `NNN` in a file name
_SS_START: Final = b"\x00\x00\x01"
_SS_SPS: Final = 7
_SS_NAL_TYPE: Final = 0x1F


@dataclass(frozen=True, slots=True)
class _SsMessage:
    """One message bound for a device's segment, with what its segment states."""

    kind: SensorKind
    codec: str
    encoding: str
    payload: bytes
    capture_us: int
    key: bool = True
    width: int | None = None
    height: int | None = None


@dataclass
class _SsOpen:
    """A device's open segment: owned by the writer."""

    path: Path
    index: int
    stream: IO[bytes]
    writer: Writer
    channel: int
    head: _SsMessage
    from_us: int
    to_us: int
    count: int = 0


@dataclass
class _SsDevice:
    """One device's state and counts."""

    number: int
    device_id: str
    kind: SensorKind
    open: _SsOpen | None = None
    bytes: int = 0
    dropped: int = 0
    gaps: tuple[rt.SegmentGap, ...] = ()
    group: tuple[int, int, int] | None = None  # the open run of drops: from, to, count (µs)
    stop: tuple[int, rt.StopReason] | None = None
    need_key: bool = False
    video: bool = False
    avc: str | None = None
    no_key_unit: bool = False
    rows: list[it.ConvertedSensor] = field(default_factory=list)


@dataclass(frozen=True)
class SensorOutcome:
    """What the writer wrote and did not: the rows (in the order their segments closed), each
    device's share (None past `MAX_VIDEO_DEVICES`), the run's sensor totals, and the H.264
    devices that stay raw `no_key_unit` (no row, no share)."""

    sensors: tuple[it.ConvertedSensor, ...]
    devices: tuple[rt.SensorDeviceTotals, ...] | None
    bytes: int
    dropped: int
    gaps: tuple[rt.SegmentGap, ...]
    stopped_at: datetime | None
    stop_reason: rt.StopReason | None
    no_key_unit: frozenset[str]


def _ss_time(capture_us: int) -> datetime:
    return _SS_EPOCH + timedelta(microseconds=max(0, min(capture_us, MAX_SAFE_INT)))


def _ss_gap_added(
    gaps: tuple[rt.SegmentGap, ...], group: tuple[int, int, int], limit: int
) -> tuple[rt.SegmentGap, ...]:
    """`gaps` with a run of drops added: joined into the last gap within 1 s of it or past
    `limit`, else a new gap (run_recorder._rrec_extended's rule)."""
    from_at, to_at, count = _ss_time(group[0]), _ss_time(group[1]), group[2]
    last = gaps[-1] if gaps else None
    near = last is not None and from_at - last.to_at <= _SS_GAP_JOIN >= last.from_at - to_at
    if last is None or not (near or len(gaps) >= limit):
        return (*gaps, rt.SegmentGap(from_at=from_at, to_at=to_at, count=count))
    joined = rt.SegmentGap(
        from_at=min(last.from_at, from_at), to_at=max(last.to_at, to_at), count=last.count + count
    )
    return (*gaps[:-1], joined)


def _ss_unit(data: bytes, capture_us: int) -> AccessUnit | None:
    """`data` (one Annex-B access unit) as a unit `parse_unit` takes, its key flag found by its
    pictures; None when it is none or past `VIDEO_UNIT_MAX_BYTES`."""
    if len(data) > it.VIDEO_UNIT_MAX_BYTES or not 0 <= capture_us <= MAX_SAFE_INT:
        return None
    head = capture_us.to_bytes(8, "big", signed=True)
    for flags in (0, MEDIA_FLAG_KEY):
        with contextlib.suppress(UnitError):
            return parse_unit(bytes([MEDIA_UNIT_VERSION, flags]) + head + data)
    return None


def _ss_avc(payload: bytes) -> str | None:
    """`avc1.PPCCLL` from the unit's first SPS (profile, constraints, level), else None."""
    at = payload.find(_SS_START)
    while at >= 0:
        header = at + len(_SS_START)
        if header + 4 <= len(payload) and payload[header] & _SS_NAL_TYPE == _SS_SPS:
            return "avc1." + payload[header + 1 : header + 4].hex()
        at = payload.find(_SS_START, header)
    return None


def _ss_metadata(message: _SsMessage) -> dict[str, str]:
    sides = {"width": message.width, "height": message.height}
    return {"codec": message.codec} | {k: "" if v is None else str(v) for k, v in sides.items()}


def _ss_row(device: _SsDevice, segment: _SsOpen, size: int) -> it.ConvertedSensor:
    from_at, to_at, head = _ss_time(segment.from_us), _ss_time(segment.to_us), segment.head
    return it.ConvertedSensor(
        segment=it.ConvertedSegment(
            file=segment.path.name, index=segment.index, from_at=from_at, to_at=to_at,
            message_count=segment.count, bytes=size,
        ),
        device_id=device.device_id,
        kind=device.kind,
        sensor=rt.SensorSegment(
            from_at=from_at, to_at=to_at, codec=head.codec, producer=SENSOR_PRODUCER,
            width=head.width, height=head.height, frame_count=segment.count,
        ),
    )  # fmt: skip


def _ss_totals(device: _SsDevice, stop: tuple[int, rt.StopReason] | None) -> rt.SensorDeviceTotals:
    held = device.stop or stop
    return rt.SensorDeviceTotals(
        device_id=device.device_id, bytes=device.bytes, dropped=device.dropped,
        gaps=list(device.gaps), stopped_at=None if held is None else _ss_time(held[0]),
        stop_reason=None if held is None else held[1],
    )  # fmt: skip


class SensorSegmentWriter:
    """Writes a converted recording's sensor messages into segments under `out_dir`."""

    def __init__(
        self,
        out_dir: Path,
        run_id: UUID,
        *,
        budget: RecordingBudget,
        max_bytes: int = rt.SEGMENT_MAX_BYTES,
        max_seconds: float = rt.SEGMENT_MAX_SECONDS,
        hard_bytes: int = it.CHILD_FILE_BYTES,
        max_segments: int = rt.MAX_VIDEO_SEGMENTS,
    ) -> None:
        claim_spool(out_dir)
        self._out_dir, self._run_id, self._budget = out_dir, run_id, budget
        self._max_bytes, self._hard_bytes = max_bytes, hard_bytes
        self._max_us = int(max_seconds * _SS_US_PER_SECOND)
        self._max_segments = max_segments
        self._devices: dict[str, _SsDevice] = {}
        self._rows: list[it.ConvertedSensor] = []
        self._segments = 0
        self._stop: tuple[int, rt.StopReason] | None = None
        self._outcome: SensorOutcome | None = None

    def put_picture(self, device_id: str, capture_us: int, picture: StoredPicture) -> bool:
        """One stored picture of a camera; False when it was not written (counted)."""
        message = _SsMessage(
            "camera", IMAGE_CODECS[picture.codec], IMAGE_MESSAGE_ENCODING,
            bytes([picture.codec]) + picture.data, capture_us,
            width=picture.width, height=picture.height,
        )  # fmt: skip
        return self._ss_put(device_id, message)

    def put_scan(self, device_id: str, capture_us: int, packed: bytes) -> bool:
        """One packed polar scan (`convert_media.pack_scan`) of a lidar."""
        message = _SsMessage("lidar", "solus.scan", SCAN_MESSAGE_ENCODING, packed, capture_us)
        return self._ss_put(device_id, message)

    def put_points(self, device_id: str, capture_us: int, packed: bytes) -> bool:
        """One packed cloud (`convert_media.pack_points`) of a lidar."""
        message = _SsMessage("lidar", "solus.points", POINTS_MESSAGE_ENCODING, packed, capture_us)
        return self._ss_put(device_id, message)

    def put_video(self, device_id: str, capture_us: int, data: bytes) -> bool:
        """One Annex-B access unit of a camera, checked for structure only. False when it was
        not written: counted, except for a device that stays raw `no_key_unit`."""
        device = self._ss_device(device_id, "camera")
        device.video = True
        unit = None if device.no_key_unit else _ss_unit(data, capture_us)
        if unit is None:
            return self._ss_refused(device, capture_us)
        device.avc = device.avc or _ss_avc(unit.payload)
        if device.avc is None:
            device.no_key_unit = unit.key  # no SPS before its first key unit: raw
            return self._ss_refused(device, capture_us)
        flags = bytes([MEDIA_FLAG_KEY if unit.key else 0])
        message = _SsMessage(
            "camera", device.avc, VIDEO_MESSAGE_ENCODING, flags + unit.payload, capture_us,
            key=unit.key,
        )  # fmt: skip
        return self._ss_put(device_id, message)

    def drop(self, device_id: str, kind: SensorKind, capture_us: int, count: int = 1) -> None:
        """The child's own drop of `count` messages (past a rate cap, a picture refused)."""
        device = self._ss_device(device_id, kind)
        if count > 0 and not device.no_key_unit:
            self._ss_drop(device, capture_us, count)

    def close(self) -> SensorOutcome:
        """Close every open segment and answer the outcome; idempotent."""
        if self._outcome is None:
            for device in self._devices.values():
                self._ss_seal(device)
                self._ss_flush(device)
                device.no_key_unit = device.no_key_unit or (device.video and device.avc is None)
            self._outcome = self._ss_outcome()
        return self._outcome

    # ── the write path ──────────────────────────────────────────────────────────────────────

    def _ss_device(self, device_id: str, kind: SensorKind) -> _SsDevice:
        device = self._devices.get(device_id)
        if device is None:
            if len(device_id) > rt.DEVICE_MAX_CHARS or not re.fullmatch(
                rt.CHANNEL_NAME_PATTERN, device_id
            ):
                raise ValueError("a sensor device id outside the channel grammar")
            if len(self._devices) >= _SS_MAX_DEVICES:
                raise ValueError("too many sensor devices in one run")
            device = _SsDevice(len(self._devices), device_id, kind)
            self._devices = {**self._devices, device_id: device}
        if device.kind != kind:
            raise ValueError("a sensor device keeps one kind")
        return device

    def _ss_put(self, device_id: str, message: _SsMessage) -> bool:
        device = self._ss_device(device_id, message.kind)
        if self._outcome is not None or not 0 <= message.capture_us <= MAX_SAFE_INT:
            return self._ss_refused(device, message.capture_us)
        if not self._ss_writable(device, message):
            return self._ss_refused(device, message.capture_us)
        self._ss_add(device, message)
        if self._budget.reached(self._ss_open_bytes()):
            self._ss_halt(message.capture_us)
        return True

    def _ss_refused(self, device: _SsDevice, capture_us: int) -> bool:
        if not device.no_key_unit:
            self._ss_drop(device, capture_us, 1)
        return False

    def _ss_writable(self, device: _SsDevice, message: _SsMessage) -> bool:
        """Whether `message` can be written now: its device's open segment is cut first when it
        must be, and a new one opened for a key unit."""
        if self._stop is not None or device.stop is not None:
            return False
        if device.need_key and not message.key:
            return False
        segment = device.open
        if segment is not None and self._ss_cut(segment, message):
            self._ss_seal(device)
            segment = None
        if segment is None:
            return message.key and self._ss_start(device, message)
        return True

    def _ss_cut(self, segment: _SsOpen, message: _SsMessage) -> bool:
        """Before a key unit at the limits; before any unit when the head changed (a codec or
        a size), at the hard size or at twice the age."""
        head = segment.head
        changed = (head.codec, head.width, head.height) != (
            message.codec, message.width, message.height,
        )  # fmt: skip
        age = message.capture_us - segment.from_us
        size = segment.stream.tell()
        hard = size + len(message.payload) + _SS_HARD_RESERVE > self._hard_bytes
        if changed or hard or age >= 2 * self._max_us:
            return True
        return message.key and (size >= self._max_bytes or age >= self._max_us)

    def _ss_start(self, device: _SsDevice, message: _SsMessage) -> bool:
        if self._budget.reached(self._ss_open_bytes()):
            self._ss_halt(message.capture_us)
            return False
        if self._segments >= self._max_segments:
            device.stop = (message.capture_us, "segment_limit")
            return False
        index, self._segments = self._segments, self._segments + 1
        path = self._out_dir / f"{self._run_id}-s{device.number:03d}-{index:05d}.mcap"
        stream = os.fdopen(os.open(path, _SS_FILE_FLAGS, _SS_FILE_MODE), "wb")
        writer = Writer(stream, chunk_size=rt.SEGMENT_CHUNK_BYTES, compression=CompressionType.NONE)
        writer.start()
        channel = writer.register_channel(
            device.device_id, message.encoding, 0, _ss_metadata(message)
        )
        at = message.capture_us
        device.open = _SsOpen(path, index, stream, writer, channel, message, at, at)
        return True

    def _ss_add(self, device: _SsDevice, message: _SsMessage) -> None:
        segment = device.open
        assert segment is not None  # _ss_writable opened it
        ns = message.capture_us * _SS_NS_PER_US
        segment.writer.add_message(segment.channel, ns, message.payload, ns)
        segment.count += 1
        segment.from_us = min(segment.from_us, message.capture_us)
        segment.to_us = max(segment.to_us, message.capture_us)
        device.need_key = device.need_key and not message.key
        self._ss_flush(device)

    def _ss_open_bytes(self) -> int:
        return sum(d.open.stream.tell() for d in self._devices.values() if d.open is not None)

    def _ss_halt(self, capture_us: int) -> None:
        """The session cap: every device stops and its open segment is sealed."""
        if self._stop is None:
            self._stop = (capture_us, "session_cap")
        for device in self._devices.values():
            self._ss_seal(device)

    def _ss_seal(self, device: _SsDevice) -> None:
        segment, device.open = device.open, None
        if segment is None:
            return
        try:
            segment.writer.finish()
            size = segment.stream.tell()
        finally:
            segment.stream.close()
        self._budget.add(size)
        device.bytes += size
        self._rows.append(_ss_row(device, segment, size))

    def _ss_drop(self, device: _SsDevice, capture_us: int, count: int) -> None:
        """`count` messages of `device` not written: joined to its open run of drops."""
        device.dropped += count
        device.need_key = device.video
        group = device.group
        device.group = (
            (capture_us, capture_us, count)
            if group is None
            else (min(group[0], capture_us), max(group[1], capture_us), group[2] + count)
        )

    def _ss_flush(self, device: _SsDevice) -> None:
        if device.group is not None:
            device.gaps = _ss_gap_added(device.gaps, device.group, rt.MAX_DEVICE_GAPS)
            device.group = None

    def _ss_outcome(self) -> SensorOutcome:
        kept = [d for d in self._devices.values() if not d.no_key_unit]
        totals = tuple(_ss_totals(d, self._stop) for d in kept)
        stops = [(t.stopped_at, t.stop_reason) for t in totals if t.stopped_at is not None]
        if self._stop is not None and not kept:
            stops.append((_ss_time(self._stop[0]), self._stop[1]))
        at, reason = min(stops, key=lambda stop: stop[0], default=(None, None))
        gaps: tuple[rt.SegmentGap, ...] = ()
        for gap in sorted((g for t in totals for g in t.gaps), key=lambda g: g.from_at):
            span = (_ss_us(gap.from_at), _ss_us(gap.to_at), gap.count)
            gaps = _ss_gap_added(gaps, span, rt.MAX_RUN_GAPS)
        return SensorOutcome(
            sensors=tuple(self._rows),
            devices=None if len(totals) > rt.MAX_VIDEO_DEVICES else totals,
            bytes=sum(t.bytes for t in totals), dropped=sum(t.dropped for t in totals),
            gaps=gaps, stopped_at=at, stop_reason=reason,
            no_key_unit=frozenset(d.device_id for d in self._devices.values() if d.no_key_unit),
        )  # fmt: skip


def _ss_us(at: datetime) -> int:
    return (at - _SS_EPOCH) // timedelta(microseconds=1)
