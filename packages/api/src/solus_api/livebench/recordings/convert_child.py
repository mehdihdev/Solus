"""SOLUSDEV-330 P6-09: the converter child (P6 spec 1.7, 1.10, 1.11), run as `python -I -m <this>
<bag> <out dir> <run id> <format>`: it bounds itself, reads the bag through the adapter (a Solus
export's json itself) and writes the telemetry segments (by recorded time), the sensor segments,
`manifest.json` and `result.json` (exit 0), or only a `result.json` of reason and limit (exit 3).
Names are held to their grammar; no byte of the bag is logged; no socket, database or model call."""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import math
import os
import re
import resource
import sys
import threading
import time
import warnings
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final
from uuid import UUID, uuid5

from PIL import Image

from solus_api.graph import packet as gp
from solus_api.graph.codec import PacketDecodeError, decode_json, encode_json
from solus_api.livebench.recordings import convert_cage as ck
from solus_api.livebench.recordings import convert_media as cm
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings import sensor_segments as ss
from solus_api.livebench.recordings.ros2 import BagChannel, RosRefused, open_bag
from solus_api.livebench.recordings.ros2 import ros2_decode as rd
from solus_api.livebench.recordings.ros2.ros2_bag import BagItems
from solus_api.livebench.runs import models as rm
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import recording_writer as rw
from solus_api.livebench.runs.recording_budget import RecordingBudget
from solus_api.livebench.runs.run_overview import OVERVIEW_AHEAD_SLACK, OverviewBuilder, SampleGrid

logger = logging.getLogger(__name__)

EXIT_CONVERTED: Final = 0
EXIT_REFUSED: Final = 3
_CC_RESULT: Final = "result.json"
_CC_MANIFEST: Final = "manifest.json"
_CC_OURS: Final = re.compile(  # every name the child writes (1.7); a refusal removes exactly these
    r"^([0-9a-f-]{36}-(s[0-9]{3}-)?[0-9]{5}\.mcap|result\.json|manifest\.json)$"
)
_CC_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_CC_ONE_US: Final = timedelta(microseconds=1)
_CC_SECOND_US: Final = 1_000_000
#: a file whose first kept time is before this is placed at the import's start (1.10)
_CC_REBASE_BEFORE_US: Final = (datetime(2001, 1, 1, tzinfo=UTC) - _CC_EPOCH) // _CC_ONE_US
_CC_PUT_WAIT_SECONDS: Final = 0.001
_CC_GAP_JOIN: Final = timedelta(seconds=1)
_CC_MAX_RATE_HZ: Final = 1_000_000.0
_CC_CUT_KEPT: Final = 65_536  # ids cut or refused that are kept, so each is counted once
_CC_FORMATS: Final[Mapping[str, it.BagFormat]] = {"mcap": "mcap", "ros2_db3": "ros2_db3"}
_CC_SENSOR_HZ: Final[Mapping[str, int]] = {  # the most media a sensor view keeps a second (1.2)
    "image": it.IMAGE_MAX_FPS, "compressed_image": it.IMAGE_MAX_FPS,
    "laser_scan": it.SCAN_MAX_HZ, "point_cloud": it.POINTS_MAX_HZ,
}  # fmt: skip
#: CPU seconds the soft bound sits below the hard one: the kernel sends SIGXCPU there (no handler:
#: the child dies by it, which the parent reads as the limit `cpu`), SIGKILL only at the hard one
_CC_CPU_SOFT_MARGIN: Final = 2
_CC_BOUNDS: Final = (  # the child's own (kind, soft, hard) bounds (1.2, 1.7), set before it reads
    # the bag; no core file first, so the CPU bound's SIGXCPU can never write one
    (resource.RLIMIT_CORE, 0, 0),
    (resource.RLIMIT_AS, it.CHILD_ADDRESS_BYTES, it.CHILD_ADDRESS_BYTES),
    (resource.RLIMIT_CPU, max(1, it.CHILD_CPU_SECONDS - _CC_CPU_SOFT_MARGIN), it.CHILD_CPU_SECONDS),
    (resource.RLIMIT_FSIZE, it.CHILD_FILE_BYTES, it.CHILD_FILE_BYTES),
    (resource.RLIMIT_NOFILE, it.CHILD_OPEN_FILES, it.CHILD_OPEN_FILES),
)
_CcGaps = tuple[rt.SegmentGap, ...]
_CcStart = Callable[[], None]


def _cc_cost(packet: gp.TelemetryPacket) -> int:
    """`runs/capture._cost`, copied (importing `capture.py` loads the database layers)."""
    units = packet.units
    signals = sum(64 + len(name) * 12 + len(units.get(name, "")) * 6 for name in packet.values)
    return 256 + len(packet.device_id) * 6 + signals


def _cc_at(at_us: int) -> datetime:
    return _CC_EPOCH + timedelta(microseconds=at_us)


def _cc_fits(pattern: str, name: str, most: int) -> bool:
    return len(name) <= most and re.fullmatch(pattern, name) is not None


def _cc_gap_added(gaps: _CcGaps, at: datetime, n: int) -> _CcGaps:
    """`gaps` with `n` unwritten at `at`: joined to the last within 1 s or past `MAX_RUN_GAPS`."""
    if gaps and (len(gaps) >= rt.MAX_RUN_GAPS or at - gaps[-1].to_at <= _CC_GAP_JOIN):
        last = gaps[-1]
        low, high = min(last.from_at, at), max(last.to_at, at)
        return (*gaps[:-1], rt.SegmentGap(from_at=low, to_at=high, count=last.count + n))
    return (*gaps, rt.SegmentGap(from_at=at, to_at=at, count=n))


@dataclass
class _CcDevice:
    """One device of the run as the child counts it (the child's own, single thread)."""

    device_id: str
    topic: str
    type_name: str
    kind: it.RecordingChannelKind
    reason: it.RawReason | None = None
    count: int = 0
    first_us: int | None = None
    last_us: int = 0
    signals: dict[str, None] = field(default_factory=dict)

    def note(self, at_us: int) -> None:
        self.count, self.last_us = self.count + 1, at_us
        self.first_us = at_us if self.first_us is None else self.first_us

    def turn_raw(self, reason: it.RawReason) -> None:
        self.kind, self.reason = "raw", reason

    def out(self) -> it.RecordingChannel:
        first = None if self.first_us is None else _cc_at(self.first_us)
        span = (self.last_us - (self.first_us or 0)) / _CC_SECOND_US
        rate = min(self.count / span, _CC_MAX_RATE_HZ) if self.count > 1 and span > 0 else None
        return it.RecordingChannel(
            device_id=self.device_id, topic=self.topic, type=self.type_name, kind=self.kind,
            count=self.count, rate_hz=rate, first_at=first,
            last_at=None if first is None else _cc_at(self.last_us),
            signals=list(self.signals) if self.kind == "scalar" else [], reason=self.reason,
        )  # fmt: skip


@dataclass
class _CcChannel:
    """One channel of the bag: its view, its message count, and its media gates."""

    bag: BagChannel
    view: rd.ViewKind
    gate: cm.RateGate | None
    measures: cm.RateGate = field(default_factory=lambda: cm.RateGate(it.MEASURE_HZ))
    frames: cm.FrameRateCounter = field(default_factory=cm.FrameRateCounter)
    previous: cm.StoredPicture | None = None
    count: int = 0
    devices: int = 0
    cut: bool = False
    past_kept: bool = False  # it cut an id once the run's `_CC_CUT_KEPT` were held


def _cc_channel(bag: BagChannel) -> _CcChannel:
    view: rd.ViewKind = "not_numeric" if bag.plan is None else rd.channel_view(bag.type, bag.plan)
    hz = _CC_SENSOR_HZ.get(view) if bag.plan is not None else None
    return _CcChannel(bag, view, None if hz is None else cm.RateGate(hz))


class _CcRun:
    """One conversion: the bag's items in, the run's packets, media and counts out."""

    def __init__(self, out_dir: Path, run_id: UUID, channels: list[BagChannel], wall_us: int):
        self._out_dir, self._run_id, self._wall_us, self._clock_us = out_dir, run_id, wall_us, 0
        self._channels = [_cc_channel(bag) for bag in channels]
        self._topics = frozenset(bag.topic for bag in channels)  # each owns its id (1.10)
        self._closed: list[rw.SegmentClosed] = []
        self._lock = threading.Lock()
        self._gaps: _CcGaps = ()
        budget = RecordingBudget(rt.SESSION_RECORDING_CAP)
        self._writer = rw.SegmentWriter(  # its segments age by the recorded clock (1.10)
            out_dir, run_id, on_closed=self._closed.append, on_dropped=self._on_dropped,
            budget=budget, now=lambda: _cc_at(self._clock_us) + OVERVIEW_AHEAD_SLACK,
            monotonic=lambda: self._clock_us / _CC_SECOND_US,
        )  # fmt: skip
        self._sensors = ss.SensorSegmentWriter(out_dir, run_id, budget=budget)
        self._devices: dict[str, _CcDevice] = {}
        self._cut: set[tuple[str, str]] = set()  # (asking topic, id), at most `_CC_CUT_KEPT`
        self._pairs: set[tuple[str, str]] = set()
        self._grid: tuple[OverviewBuilder, SampleGrid] | None = None
        self._shift_us: int | None = None
        self._first_us: int | None = None
        self._stop: tuple[it.StopWord, int] | None = None
        #: the telemetry's bytes before compression, and the stop its bound made (C4(a)); one
        #: segment's schema and channel records at most (`_heads`, for the devices put so far)
        self._telemetry, self._heads, self._put = 0, rw._RW_SCHEMA_BYTES, set[str]()
        self._capped: tuple[it.StopWord, datetime] | None = None
        self._rebased = False
        self.names_refused = self.channels_cut = self._messages = self._late = 0
        self._refused = self._undecoded = 0

    def _placed(self, log_time_ns: int) -> int | None:
        """The item's µs on the run's axis (rebased once, by the first); None past MAX_SAFE_INT."""
        at_us = log_time_ns // 1000
        if self._shift_us is None:
            self._rebased = at_us < _CC_REBASE_BEFORE_US
            self._shift_us = self._wall_us - at_us if self._rebased else 0
        at_us += self._shift_us
        return at_us if 0 <= at_us <= gp.MAX_SAFE_INT else None

    def read(self, items: BagItems) -> None:
        """Every item in time order, until the end, `MAX_MESSAGES` or 6 h of recorded time."""
        for item in items:
            if self._messages >= it.MAX_MESSAGES:
                self._stop = ("message_limit", self._clock_us)
                return
            self._messages += 1
            at_us = self._placed(item.log_time_ns)
            if at_us is None:
                self._late += 1
                continue
            if self._first_us is None:
                self._first_us, started = at_us, _cc_at(at_us)
                overview = OverviewBuilder(started, now=lambda: _cc_at(self._clock_us))
                self._grid = (overview, SampleGrid(started, it.CONVERT_SAMPLE_BYTES))
            elif at_us - self._first_us > it.MAX_RECORDING_SECONDS * _CC_SECOND_US:
                self._stop = ("duration_limit", self._clock_us)
                return
            self._clock_us = max(self._clock_us, at_us)
            self._take(self._channels[item.channel], item.data, at_us)

    def _take(self, channel: _CcChannel, data: bytes, at_us: int) -> None:
        channel.count += 1
        bag = channel.bag
        if bag.plan is None and bag.raw_reason is None:
            self._export(channel, data, at_us)
        elif bag.plan is None:
            self._device(bag.topic, channel, "raw", bag.raw_reason, at_us)
        else:
            try:
                self._view(channel, rd.decode_message(bag.plan, data), at_us)
            except rd.CdrError as exc:
                if exc.reason == "limit_exceeded":  # a bound broken on purpose refuses the file
                    raise RosRefused(exc.reason, exc.limit) from None
                self._undecoded += 1

    def _export(self, channel: _CcChannel, data: bytes, at_us: int) -> None:
        """A Solus export's packet: its device id must be its channel's topic."""
        packet: gp.TelemetryPacket | None = None
        with contextlib.suppress(PacketDecodeError):
            packet = decode_json(data)
        same = packet is not None and packet.device_id == channel.bag.topic
        device = self._device(channel.bag.topic, channel, "scalar", at_us=at_us) if same else None
        if packet is None or device is None:
            self._undecoded += 1
            return
        self._packet(device, at_us, packet.values, packet.units)

    def _view(self, channel: _CcChannel, message: Mapping[str, Any], at_us: int) -> None:
        kind = rd.VIEW_CHANNEL_KINDS[channel.view]
        if kind == "raw":
            self._device(channel.bag.topic, channel, "raw", "not_numeric", at_us)
            return
        if kind == "camera":
            self._camera(channel, message, at_us)
            return
        if kind == "lidar":
            self._lidar(channel, message, at_us)
        readings = rd.scalar_readings(channel.view, channel.bag.topic, message)
        self.names_refused += readings.names_refused + readings.leaves_dropped
        noted = at_us if kind == "scalar" else None  # a lidar's message is noted by `_lidar`
        for reading in readings.devices:
            device = self._device(reading.device_id, channel, kind, at_us=noted)
            if device is not None:
                self._packet(device, at_us, reading.values, reading.units)

    def _device(
        self, device_id: str, channel: _CcChannel, kind: it.RecordingChannelKind,
        reason: it.RawReason | None = None, at_us: int | None = None,
    ) -> _CcDevice | None:  # fmt: skip
        """The run's device of that id, made on first sight (noted at `at_us`); None when its
        name fails, is another channel's topic or another topic's device, or the run holds
        `MAX_RECORDING_CHANNELS` already (each id counted once a topic). A topic owns its own
        id: what is refused to one topic never blocks another's ask."""
        topic = channel.bag.topic
        device, key = self._devices.get(device_id), (topic, device_id)
        if device is not None and device.topic == topic:
            pass
        elif key in self._cut:
            device = None
        elif device is not None:  # another topic's device: refused, never merged
            device = None
            self._cut_id(key, channel, fits=False)
        else:
            fits = _cc_fits(it.CHANNEL_NAME_PATTERN, device_id, it.DEVICE_MAX_CHARS) and (
                device_id == topic or device_id not in self._topics
            )
            if fits and len(self._devices) < it.MAX_RECORDING_CHANNELS:
                device = _CcDevice(device_id, topic, channel.bag.type, kind, reason)
                self._devices[device_id] = device
                channel.devices += 1
            else:
                self._cut_id(key, channel, fits=fits)
        if device is not None and at_us is not None:
            device.note(at_us)
        return device

    def _cut_id(self, key: tuple[str, str], channel: _CcChannel, *, fits: bool) -> None:
        """Count a (topic, id) cut or refused once: when remembered, or once a channel past the
        ids kept (one no longer remembered is not told from a new one, so not counted again)."""
        remembered = len(self._cut) < _CC_CUT_KEPT
        if remembered:
            self._cut.add(key)
        if remembered or not channel.past_kept:
            self.channels_cut += fits
            self.names_refused += not fits
        channel.past_kept = channel.past_kept or not remembered
        channel.cut = channel.cut or fits

    def _signals(self, device: _CcDevice, values: Mapping[str, float]) -> dict[str, float]:
        """The values kept: grammar names, finite, in the run's 4,096 pairs. A new pair past them
        is dropped; a scalar device turns raw for it, a camera or lidar keeps its kind (its
        sensor rows stay true to its channel)."""
        kept: dict[str, float] = {}
        for name, value in values.items():
            if not _cc_fits(it.SIGNAL_NAME_PATTERN, name, it.SIGNAL_MAX_CHARS):
                self.names_refused += 1
                continue
            pair = (device.device_id, name)
            if not math.isfinite(value):
                continue
            if pair not in self._pairs and len(self._pairs) >= it.MAX_SIGNALS_RUN:
                if device.kind == "scalar":
                    device.turn_raw("too_many_signals")
                continue
            self._pairs.add(pair)
            kept[name] = value
            if len(device.signals) < it.MAX_NUMERIC_LEAVES:
                device.signals.setdefault(name)
        return kept

    def _packet(
        self, device: _CcDevice, at_us: int, values: Mapping[str, float], units: Mapping[str, str]
    ) -> None:
        """The device's packets of one message: 256 signals a packet, units cut to 32."""
        kept, at = self._signals(device, values), _cc_at(at_us)
        names, step = list(kept), gp.MAX_SIGNALS_PER_PACKET
        for start in range(0, len(names), step):
            part = {name: kept[name] for name in names[start : start + step]}
            unit = {name: units[name][: gp.MAX_UNIT_LEN] for name in part if units.get(name)}
            self._record(rm.RecordedPacket(
                device_id=device.device_id, timestamp=at, values=part, units=unit))  # fmt: skip

    def _record(self, packet: rm.RecordedPacket) -> None:
        """The overview and the sample take every packet, whatever the writer does (1.10)."""
        if self._grid is not None:
            self._grid[0].add(packet)
            self._grid[1].add(packet, _cc_cost(packet))
        heads = (len(self._closed) + 1) * self._heads  # every segment's, at most
        if self._capped is None and self._telemetry + heads >= it.IMPORT_MAX_UNCOMPRESSED_BYTES:
            self._capped = ("session_cap", packet.timestamp)  # the writer's cap word (1.3)
        if self._capped is not None or self._writer_stopped():
            self._not_written(packet)  # stopped: no measuring encode either (C5(e))
            return
        if packet.device_id not in self._put:
            self._put.add(packet.device_id)
            self._heads += rw._RW_CHANNEL_HEAD + len(packet.device_id.encode())
        self._telemetry += rw._RW_MESSAGE_HEAD + len(encode_json(packet).encode())
        while not self._writer.put(packet, None):  # a blocking put: the writer's queue drains
            if self._writer_stopped():
                self._not_written(packet)
                return
            time.sleep(_CC_PUT_WAIT_SECONDS)

    def _writer_stopped(self) -> bool:
        """The writer's own stop, read now (its thread sets it)."""
        return self._writer.totals.stop_reason is not None

    def _not_written(self, packet: rm.RecordedPacket) -> None:
        self._refused += 1
        self._on_dropped(packet.timestamp, 1)

    def _on_dropped(self, at: datetime, count: int) -> None:
        """Packets not written (the writer's thread calls it too)."""
        with self._lock:
            self._gaps = _cc_gap_added(self._gaps, at, count)

    def _admitted(self, channel: _CcChannel, kind: ss.SensorKind, at_us: int) -> bool:
        if channel.gate is None or channel.gate.admit(at_us):
            return True
        self._sensors.drop(channel.bag.topic, kind, at_us)
        return False

    def _frame(
        self, channel: _CcChannel, message: Mapping[str, Any], at_us: int
    ) -> bytes | cm.RawFrame | None:
        """The picture to store, or None for an H.264 unit (passed through, structure checked)."""
        if channel.view == "image":
            raw = rd.raw_frame_of(message)
            return cm.RawFrame(encoding=raw.encoding, width=raw.width, height=raw.height,
                step=raw.step, data=bytes(raw.data), big_endian=raw.big_endian)  # fmt: skip
        frame = rd.compressed_frame_of(message)
        if frame.codec == "h264":
            self._sensors.put_video(channel.bag.topic, at_us, frame.data)
            return None
        return frame.data

    def _camera(self, channel: _CcChannel, message: Mapping[str, Any], at_us: int) -> None:
        """A picture decoded and stored again (at most 10 a second), measured at most 5."""
        topic = channel.bag.topic
        device = self._device(topic, channel, "camera", at_us=at_us)
        if device is None:
            return
        rate = channel.frames.add(at_us)
        source = self._frame(channel, message, at_us)
        if source is None or not self._admitted(channel, "camera", at_us):
            return
        try:
            picture = cm.normalise_picture(source)
        except cm.MediaRefusedError:
            self._sensors.drop(topic, "camera", at_us)
            return
        self._sensors.put_picture(topic, at_us, picture)
        if channel.measures.admit(at_us):
            values = cm.frame_measures(picture, previous=channel.previous, frame_rate=rate)
            channel.previous = picture
            self._packet(device, at_us, values, cm.MEASURE_UNITS)

    def _lidar(self, channel: _CcChannel, message: Mapping[str, Any], at_us: int) -> None:
        topic = channel.bag.topic
        noted = self._device(topic, channel, "lidar", at_us=at_us) is not None
        if not noted or not self._admitted(channel, "lidar", at_us):
            return
        try:
            if channel.view == "laser_scan":
                scan = rd.scan_of(message)
                packed = cm.pack_scan(scan.angle_min, scan.angle_increment, scan.ranges,
                    range_min=scan.range_min, range_max=scan.range_max)  # fmt: skip
                self._sensors.put_scan(topic, at_us, packed)
            else:
                self._sensors.put_points(topic, at_us, cm.pack_points(rd.cloud_of(message).points))
        except cm.MediaRefusedError:
            self._sensors.drop(topic, "lidar", at_us)

    def close(self) -> tuple[rw.WriterTotals, ss.SensorOutcome]:
        """Close both writers (idempotent); every segment is on disk after it."""
        return self._writer.close(), self._sensors.close()

    def _stopped(self, totals: rw.WriterTotals) -> tuple[it.StopWord | None, datetime | None]:
        """The run's first stop: the writer's (the session cap), the import's bound before
        compression (`session_cap` too) or the reading's; the writer's first at a tie."""
        reading = None if self._stop is None else (self._stop[0], _cc_at(self._stop[1]))
        stops = [stop for stop in (self._capped, reading) if stop is not None]
        word, at = totals.stop_reason, totals.stopped_at
        if word is not None and at is not None:
            if word == "writer_failed" or word == "interrupted":
                raise RuntimeError("the segment writer failed")
            stops.insert(0, (word, at))
        return min(stops, key=lambda stop: stop[1]) if stops else (None, None)

    def _table(self, outcome: ss.SensorOutcome) -> list[it.RecordingChannel]:
        """Every device, sorted by id; a channel that gave none is listed by its topic, raw."""
        for device_id in self._devices.keys() & set(outcome.no_key_unit):
            self._devices[device_id].turn_raw("no_key_unit")
        for channel in self._channels:
            if channel.devices or channel.cut:
                continue
            reason: it.RawReason = "empty" if channel.count == 0 else "not_numeric"
            device = self._device(channel.bag.topic, channel, "raw", reason)
            if device is not None and device.count == 0:
                device.count = channel.count
        return [self._devices[key].out() for key in sorted(self._devices)]

    def _sensor_rows(self, outcome: ss.SensorOutcome) -> list[it.ConvertedSensor]:
        """The sensor rows of devices that stay media. A `no_key_unit` device turns raw, so its
        rows (pictures of a channel that also sent H.264) and their files go: the writer's
        shares already leave it out, and a raw channel lists no row (1.7's checks agree)."""
        gone = outcome.no_key_unit
        for row in outcome.sensors:
            if row.device_id in gone:
                (self._out_dir / row.segment.file).unlink(missing_ok=True)
        return [row for row in outcome.sensors if row.device_id not in gone]

    def outputs(
        self, fmt: it.BagFormat, items: BagItems, totals: rw.WriterTotals, outcome: ss.SensorOutcome
    ) -> tuple[it.ConvertResult, rm.RunManifest]:
        stop, stopped_at = self._stopped(totals)
        first = self._first_us if self._first_us is not None else self._wall_us
        segments = [it.ConvertedSegment(
            file=c.path.name, index=c.index, from_at=c.from_at, to_at=c.to_at,
            message_count=c.message_count, bytes=c.bytes,
        ) for c in sorted(self._closed, key=lambda c: c.index)]  # fmt: skip
        result = it.ConvertResult(
            format=fmt, started_at=_cc_at(first), ended_at=_cc_at(max(first, self._clock_us)),
            rebased=self._rebased, channels=self._table(outcome), channels_cut=self.channels_cut,
            names_refused=self.names_refused + items.names_refused, messages_read=self._messages,
            messages_late=self._late + items.messages_late, segments=segments,
            sensors=self._sensor_rows(outcome), written=totals.written, stop=stop,
            stopped_at=stopped_at,
            dropped=totals.dropped + self._refused + self._undecoded, gaps=list(self._gaps),
            sensor_devices=None if outcome.devices is None else list(outcome.devices),
        )  # fmt: skip
        return result, self._manifest(result)

    def _manifest(self, result: it.ConvertResult) -> rm.RunManifest:
        """1.7's manifest; each row's artifact id is provisional, `uuid5(run id, file)`."""
        started, run = result.started_at, self._run_id
        empty = (OverviewBuilder(started), SampleGrid(started, it.CONVERT_SAMPLE_BYTES))
        overview, sample = self._grid or empty
        sensors = [rm.SensorReference(
            artifact_id=uuid5(run, s.segment.file), timestamp=s.segment.from_at, kind=s.kind,
            device_id=s.device_id, segment=s.sensor,
        ) for s in result.sensors]  # fmt: skip
        segments = [
            rt.RecordingSegment(artifact_id=uuid5(run, s.file), **s.model_dump(exclude={"file"}))
            for s in result.segments
        ]
        return rm.RunManifest(
            subject=rm.RunSubject(kind="recording", source="recording"), started_at=started,
            packets=sample.packets(), sample_cell_ms=sample.cell_ms, sensors=sensors,
            devices=[channel.device_id for channel in result.channels], segments=segments,
            overview_bucket_ms=overview.bucket_ms, overview=overview.rows(),
        )  # fmt: skip


def _cc_write(path: Path, data: bytes, most: int) -> None:
    if len(data) > most:
        raise ValueError("an output file is past its bound")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW  # a new file, never a link
    with os.fdopen(os.open(path, flags, 0o600), "wb") as stream:
        stream.write(data)


def _cc_refusal(out_dir: Path, exc: Exception) -> tuple[it.ImportReason, it.ImportLimit | None]:
    """The child's files removed (its names only, never a link), the refusal written alone."""
    if isinstance(exc, RosRefused):
        reason, limit = exc.reason, exc.limit
    elif isinstance(exc, OSError) and exc.errno == errno.EFBIG:
        reason, limit = "limit_exceeded", "file_size"
    else:  # the parent reads a missing answer as `converter_failed` too
        reason, limit = "converter_failed", None
    with contextlib.suppress(OSError), os.scandir(out_dir) as entries:
        for entry in entries:
            if _CC_OURS.fullmatch(entry.name) and entry.is_file(follow_symlinks=False):
                os.unlink(entry.path)
        answer = json.dumps({"reason": reason, "limit": limit}).encode()
        _cc_write(out_dir / _CC_RESULT, answer, it.CHILD_RESULT_MAX_BYTES)
    return reason, limit


def _cc_convert(bag: Path, out: Path, run_id: UUID, fmt: it.BagFormat, start: _CcStart) -> None:
    rw.claim_spool(out)
    channels, items = open_bag(bag, fmt)
    run = _CcRun(out, run_id, channels, (datetime.now(UTC) - _CC_EPOCH) // _CC_ONE_US)
    try:
        start()
        run.read(items)
    finally:
        totals, outcome = run.close()
    result, manifest = run.outputs(fmt, items, totals, outcome)
    _cc_write(out / _CC_MANIFEST, rm.encode_manifest(manifest), it.CHILD_MANIFEST_MAX_BYTES)
    _cc_write(out / _CC_RESULT, result.model_dump_json().encode(), it.CHILD_RESULT_MAX_BYTES)


def convert(
    bag: Path, out_dir: Path, run_id: UUID, format: it.BagFormat,  # noqa: A002 — the spec's name
    *, on_started: _CcStart = lambda: None,
) -> int:  # fmt: skip
    """`bag` (its magic must say `format`) into a run's files under `out_dir`: 0 and both files, or
    3 and a `result.json` of reason and limit; `on_started` runs once the writers run. No raise."""
    try:
        _cc_convert(bag, out_dir, run_id, format, on_started)
    except Exception as exc:  # every failure is a fixed reason; the bag's bytes go nowhere
        sys.stderr.write(f"{type(exc).__name__}\n")
        reason, limit = _cc_refusal(out_dir, exc)
        said = "recording conversion refused: run=%s reason=%s limit=%s"
        logger.info(said, run_id, reason, limit)
        return EXIT_REFUSED
    return EXIT_CONVERTED


def _cc_limits(*bounds: tuple[int, int, int]) -> None:
    """As `step_tessellation._apply_resource_limits`: a bound the OS refuses is tolerated."""
    for kind, soft, hard in bounds:
        with contextlib.suppress(ValueError, OSError):
            resource.setrlimit(kind, (soft, hard))


def _cc_args(argv: list[str]) -> tuple[Path, Path, UUID, it.BagFormat] | None:
    """Exactly four: two absolute paths, a canonical uuid, a format word."""
    bag, out, run, fmt = argv if len(argv) == 4 else ("", "", "", "")
    with contextlib.suppress(ValueError):
        paths, run_id = (Path(bag), Path(out)), UUID(run)
        if fmt in _CC_FORMATS and str(run_id) == run and all(p.is_absolute() for p in paths):
            return paths[0], paths[1], run_id, _CC_FORMATS[fmt]
    return None


def _cc_probe(path: Path) -> None:
    """Test only: the limits in force and whether a fork is refused, added to `result.json`."""
    pid = -1
    with contextlib.suppress(OSError):
        pid = os.fork()
        if pid == 0:
            os._exit(0)
        os.waitpid(pid, 0)
    names = (
        "RLIMIT_AS",
        "RLIMIT_CPU",
        "RLIMIT_FSIZE",
        "RLIMIT_NPROC",
        "RLIMIT_NOFILE",
        "RLIMIT_CORE",
    )
    limits = {name: resource.getrlimit(getattr(resource, name)) for name in names}  # (soft, hard)
    data = {**json.loads(path.read_bytes()), "limits": limits, "fork_refused": pid < 0}
    path.unlink()
    _cc_write(path, json.dumps(data).encode(), it.CHILD_RESULT_MAX_BYTES)


def _cc_main() -> int:
    """The process entry: bounds first, then the arguments, then the conversion."""
    _cc_limits(*_CC_BOUNDS)
    Image.MAX_IMAGE_PIXELS = it.IMAGE_MAX_PIXELS
    warnings.simplefilter("error", Image.DecompressionBombWarning)
    if sys.argv[1:2] == ["--selftest"]:  # tests only: the cage, its refusals written down
        return ck.selftest(sys.argv[2:])
    args = _cc_args(sys.argv[1:])
    if args is None:
        return 2  # not the parent's four arguments
    if (caged := ck.confine_converter(args[0], args[1])) is not None:
        return caged  # 4 or 5: not confined, nothing of the recording read
    # RLIMIT_NPROC refuses threads too (Linux): set once the writer's one thread runs (non-root)
    nproc = (resource.RLIMIT_NPROC, it.CHILD_PROCESSES, it.CHILD_PROCESSES)
    code = convert(*args, on_started=lambda: _cc_limits(nproc))
    if code == EXIT_CONVERTED and os.environ.get("SOLUS_TEST_CHILD_LIMITS") == "1":  # test only
        _cc_probe(args[1] / _CC_RESULT)
    return code


if __name__ == "__main__":
    sys.exit(_cc_main())
