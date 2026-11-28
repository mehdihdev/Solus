"""The robot's own full-rate recording of a run: a stdlib MCAP writer and its caps (P10-06).

Only between `record` and `record_stop` (1.12): `.lock` (held while recording), `meta.json`
first, then segments written as `NNNNNN.open`, named `NNNNNN.mcap` by a link (never replacing a
name) once closed, cut at 60 s and before a message would take one past `ROBOT_SEGMENT_BYTES`.
MCAP version 0, unchunked, CRCs by `zlib.crc32`, as P6's `bounded_mcap` reads it. Raw messages
from the reader's tap, H.264 units and library lines from a tee of the link (stills, VP8 and
raw images never); the format's words from `ros_reader`. Before `record` and every segment each
cap leaves room for a whole segment; a cap reached mid-run stops the recording, not the session.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import struct
import time
import zlib
from typing import Any

from . import recordings, ros_reader

ROBOT_RUN_CAP = 512 * 1024 * 1024  # 10.7: one run on the robot (1.2)
ROBOT_TOTAL_CAP = 2 * 1024 * 1024 * 1024  # 10.7: every run folder together
ROBOT_FREE_FLOOR = 1024 * 1024 * 1024  # 10.7: never written below this much free disk
ROBOT_SEGMENT_BYTES = 16 * 1024 * 1024  # a segment is cut before a message would pass this
ROBOT_SEGMENT_MAX = recordings.ROBOT_SEGMENT_MAX  # the room a new segment must find
SEGMENT_SECONDS = 60.0
CHANNELS_MAX, SCHEMA_BYTES_MAX = 512, 1024 * 1024  # one segment's channels, its schema text
DEFS_KEPT, LIBRARY = 256, "solus-stream/1"  # definition texts kept from the `defs` answers
LIB_SCHEMA = ("solus.TelemetryPacket", "jsonschema", b"{}")  # P6's Solus export channel
VIDEO_SCHEMA = (
    ros_reader.VIDEO_SCHEMA_NAME, ros_reader.SCHEMA_ENCODING,
    ros_reader.VIDEO_SCHEMA_TEXT.encode("utf-8"),
)  # fmt: skip
LIB_ENCODING, H264_WORDS = "json", ("hardware", "x264")
MAGIC = b"\x89MCAP0\r\n"
OP_HEADER, OP_FOOTER, OP_SCHEMA, OP_CHANNEL, OP_MESSAGE = 0x01, 0x02, 0x03, 0x04, 0x05
OP_STATISTICS, OP_DATA_END = 0x0B, 0x0F
FILE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
LOCK_FLAGS = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
# the closed file past its data: the Statistics' head and fixed fields, DataEnd, Footer, magic
_RC_TAIL = 9 + 46 + 9 + 4 + 9 + 20 + len(MAGIC)
_RC_INDEX = re.compile(r"([0-9]{6})\.(mcap|open)")
_RC_SOI = b"\xff\xd8"  # a JPEG still on a camera's channel
_RC_OFF = {"state": "off", "run": None, "bytes": 0, "reason": None}


def _rc_record(op: int, body: bytes) -> bytes:
    return struct.pack("<BQ", op, len(body)) + body


def _rc_str(text: str) -> bytes:
    data = text.encode("utf-8")
    return struct.pack("<I", len(data)) + data


class RobotMcapSegment:
    """One segment file: unchunked MCAP records; its summary and footer when it closes."""

    def __init__(self, fd: int, opened_at: float) -> None:
        self.fd, self.opened_at = fd, opened_at
        self.size = self.crc = self.messages = self.text = self.first_ns = self.last_ns = 0
        self.schemas: dict[tuple[str, str], int] = {}
        self.channels: dict[tuple[str, int, str], int] = {}
        self.counts: dict[int, int] = {}
        self.summary: list[bytes] = []
        self._write(MAGIC + _rc_record(OP_HEADER, _rc_str("ros2") + _rc_str(LIBRARY)))

    def _write(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            view = view[os.write(self.fd, view) :]
        self.crc = zlib.crc32(data, self.crc)
        self.size += len(data)

    def _head(self, schema: tuple[str, str, bytes], channel: tuple[str, int, str]) -> bytes:
        """The Schema and Channel records a message first needs here (b"" when known)."""
        head = b""
        if schema[:2] not in self.schemas:
            body = _rc_str(schema[0]) + _rc_str(schema[1]) + struct.pack("<I", len(schema[2]))
            head = _rc_record(OP_SCHEMA, struct.pack("<H", channel[1]) + body + schema[2])
        if channel not in self.channels:
            cid, body = len(self.channels) + 1, _rc_str(channel[0]) + _rc_str(channel[2])
            head += _rc_record(OP_CHANNEL, struct.pack("<HH", cid, channel[1]) + body + bytes(4))
        return head

    def add(self, schema: tuple[str, str, bytes], topic: str, encoding: str, log_ns: int,
            data: bytes) -> bool:  # fmt: skip
        """Writes the message unless this segment's bounds or, closed, the segment size would
        be passed (an empty segment takes any one message); False when it did not."""
        key, new = schema[:2], int(schema[:2] not in self.schemas)
        channel = (topic, self.schemas.get(key, len(self.schemas) + 1), encoding)
        head, cid = self._head(schema, channel), self.channels.get(channel, len(self.channels) + 1)
        text = self.text + new * len(schema[2])
        summary = sum(map(len, self.summary)) + len(head) + 10 * max(cid, len(self.channels))
        closed = self.size + len(head) + 31 + len(data) + summary + _RC_TAIL  # 31: its head
        full = self.messages and closed > ROBOT_SEGMENT_BYTES
        if full or cid > CHANNELS_MAX or text > SCHEMA_BYTES_MAX:
            return False
        self.schemas.setdefault(key, channel[1])
        self.channels.setdefault(channel, cid)
        self.text, self.summary = text, self.summary + [head] if head else self.summary
        fields = struct.pack("<HIQQ", cid, self.messages & 0xFFFFFFFF, log_ns, log_ns)
        self._write(head + _rc_record(OP_MESSAGE, fields + data))
        self.first_ns = log_ns if not self.messages else min(self.first_ns, log_ns)
        self.last_ns, self.messages = max(self.last_ns, log_ns), self.messages + 1
        self.counts[cid] = self.counts.get(cid, 0) + 1
        return True

    def close(self) -> None:
        """DataEnd (the data section's CRC), the summary, the footer (the summary's CRC)."""
        self._write(_rc_record(OP_DATA_END, struct.pack("<I", self.crc)))
        start, first, last = self.size, self.first_ns, self.last_ns
        sizes = (self.messages, len(self.schemas), len(self.channels), 0, 0, 0, first, last)
        counts = b"".join(struct.pack("<HQ", c, n) for c, n in sorted(self.counts.items()))
        stats = struct.pack("<QHIIIIQQ", *sizes) + struct.pack("<I", len(counts)) + counts
        summary = b"".join(self.summary) + _rc_record(OP_STATISTICS, stats)
        footer = struct.pack("<BQQQ", OP_FOOTER, 20, start, 0)
        crc = zlib.crc32(footer, zlib.crc32(summary))
        self._write(summary + footer + struct.pack("<I", crc) + MAGIC)
        os.fsync(self.fd)


class _RcRun:
    """The recording in progress: its folders' descriptors, its lock, its open segment."""

    def __init__(self, run: str, root_fd: int) -> None:
        self.run, self.root_fd = run, root_fd
        self.run_fd = self.lock_fd = -1
        self.index = self.stored = self.segments = 0
        self.segment: RobotMcapSegment | None = None

    def held(self) -> int:
        return self.stored + (self.segment.size if self.segment is not None else 0)

    def release(self) -> None:
        """Every descriptor closed (the lock's releases it)."""
        seg = self.segment.fd if self.segment is not None else -1
        recordings.release_fds(seg, self.lock_fd, self.run_fd, self.root_fd)
        self.segment, self.run_fd, self.lock_fd, self.root_fd = None, -1, -1, -1


def _rc_room(rec: _RcRun) -> str | None:
    """Why a new segment may not start (each cap leaves room for a whole segment), or None."""
    if rec.index >= recordings.ROBOT_SEGMENTS or rec.stored + ROBOT_SEGMENT_MAX > ROBOT_RUN_CAP:
        return "run_cap"
    if recordings.recordings_used(rec.root_fd) + ROBOT_SEGMENT_MAX > ROBOT_TOTAL_CAP:
        return "total_cap"
    disk = os.statvfs(rec.root_fd)
    if disk.f_bavail * disk.f_frsize - ROBOT_SEGMENT_MAX < ROBOT_FREE_FLOOR:
        return "disk"
    return None


def _rc_file(dir_fd: int, name: str, obj: dict[str, Any]) -> None:
    """A new 0600 file, created exclusively and never through a link, written and synced."""
    fd = os.open(name, FILE_FLAGS, 0o600, dir_fd=dir_fd)
    try:
        data = memoryview(json.dumps(obj, separators=(",", ":")).encode("ascii"))
        while data:
            data = data[os.write(fd, data) :]
        os.fsync(fd)
    finally:
        os.close(fd)


def _rc_resume(rec: _RcRun) -> str | None:
    """A run's folder resumed after its last segment (`busy` if finished or held)."""
    names = os.listdir(rec.run_fd)
    if recordings.DONE in names or recordings.run_held(rec.run_fd):
        return "busy"
    found = [int(m.group(1)) for m in map(_RC_INDEX.fullmatch, names) if m]
    segments = recordings.run_segments(rec.run_fd)
    rec.index, rec.segments = max(found, default=-1) + 1, len(segments)
    rec.stored = sum(size for _, size in segments)
    return None


def _rc_lib_topic(unit: bytes) -> str | None:
    """A library line's device id (`/solus/lib/<id>`, already checked by the sources)."""
    try:
        device = json.loads(unit).get("device_id")
    except (ValueError, AttributeError, RecursionError):
        return None
    return device if type(device) is str else None


class RobotRecorder:
    """The streamer's recorder part (K20's seam): `record`, `record_stop`, the counters'
    `rec`, the reader's message tap and the link's tee of video units and library lines."""

    ops = frozenset(("record", "record_stop"))

    def __init__(self, host: Any) -> None:
        self.host, self.home = host, host.home
        self.clock, self.wall_ns = time.monotonic, time.time_ns
        self.defs: dict[str, bytes] = {}
        self.link_id: str | None = None
        self.video: dict[int, str] = {}
        self.lib: int | None = None
        self.run: _RcRun | None = None
        self.stopped: tuple[str, str, int, int] | None = None  # run, reason, segments, bytes

    def answer(self, req: dict[str, Any]) -> dict[str, Any]:
        run = req["run"]
        if req["op"] == "record_stop":
            return self._record_stop(run)
        if self.run is not None:
            same = self.run.run == run
            return {"op": "recording", "run": run, "ok": same, "reason": None if same else "busy"}
        self.stopped = None
        root = recordings.recordings_root(self.home, make=True)
        rec = None if root is None else _RcRun(run, root)
        try:
            reason = "disk" if rec is None else self._open_folder(rec)
        except OSError:
            reason = "disk"
        if reason is None:
            self.run = rec
        elif rec is not None:
            rec.release()
        return {"op": "recording", "run": run, "ok": reason is None, "reason": reason}

    def _open_folder(self, rec: _RcRun) -> str | None:
        found = recordings.open_run_folder(rec.root_fd, rec.run)
        rec.run_fd = -1 if found is None else found
        reason = (_rc_resume(rec) if found is not None else None) or _rc_room(rec)
        if reason is not None:
            return reason
        if found is None:
            os.mkdir(rec.run, 0o700, dir_fd=rec.root_fd)
            made = recordings.open_run_folder(rec.root_fd, rec.run)
            if made is None:
                return "disk"
            rec.run_fd = made
        rec.lock_fd = os.open(recordings.LOCK, LOCK_FLAGS, 0o600, dir_fd=rec.run_fd)
        try:
            fcntl.flock(rec.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return "busy"
        if found is None:
            started = self.wall_ns() // 1000
            meta = {"v": 1, "run": rec.run, "started_us": started, "link_id": self.link_id}
            _rc_file(rec.run_fd, recordings.META, meta)
        return None

    def _record_stop(self, run: str) -> dict[str, Any]:
        if self.run is not None and self.run.run == run:
            self._end(None)
        stopped, self.stopped = self.stopped, None
        if stopped is not None and stopped[0] == run:
            segments, size, why = stopped[2], stopped[3], stopped[1] or None
        else:  # a run this streamer is not recording: its folder's segments, nothing written
            root = recordings.recordings_root(self.home)
            run_fd = None if root is None else recordings.open_run_folder(root, run)
            listed = [] if run_fd is None else recordings.run_segments(run_fd)
            recordings.release_fds(run_fd, root)
            segments, size, why = len(listed), sum(s for _, s in listed), None
        return {"op": "recorded", "run": run, "segments": segments, "bytes": size, "stopped": why}

    def _end(self, reason: str | None, finished: bool = True) -> None:
        """The recording ends (a cap stops it, not the session); `done.json` unless unlinked."""
        rec, self.run = self.run, None
        if rec is None:
            return
        try:
            self._cut(rec)
            if finished:
                done = {"v": 1, "run": rec.run, "segments": rec.segments, "bytes": rec.stored}
                _rc_file(rec.run_fd, recordings.DONE, {**done, "stopped": reason})
        except OSError:
            reason = reason or "disk"
        finally:
            rec.release()
        self.stopped = (rec.run, reason or "", rec.segments, rec.stored)

    def _cut(self, rec: _RcRun) -> None:
        """The open segment closed and given its name; a name already there raises."""
        seg, rec.segment = rec.segment, None
        if seg is None:
            return
        try:
            seg.close()
        finally:
            os.close(seg.fd)
        name, fd = f"{rec.index - 1:06d}", rec.run_fd
        os.link(
            name + recordings.OPEN_SUFFIX, name + ".mcap", src_dir_fd=fd, dst_dir_fd=fd,
            follow_symlinks=False,
        )  # fmt: skip
        os.unlink(name + recordings.OPEN_SUFFIX, dir_fd=fd)
        rec.stored, rec.segments = rec.stored + seg.size, rec.segments + 1

    def _next(self, rec: _RcRun) -> RobotMcapSegment | None:
        """A new segment, unless a cap is reached or something already has one of its names."""
        name, reason = f"{rec.index:06d}", _rc_room(rec)
        ends = (".mcap", recordings.OPEN_SUFFIX)
        taken = [recordings.entry_stat(rec.run_fd, name + end) is not None for end in ends]
        if reason is not None or any(taken):
            self._end(reason or "disk")
            return None
        fd = os.open(name + recordings.OPEN_SUFFIX, FILE_FLAGS, 0o600, dir_fd=rec.run_fd)
        rec.index += 1
        rec.segment = RobotMcapSegment(fd, self.clock())
        return rec.segment

    def _put(self, topic: str, schema: tuple[str, str, bytes], encoding: str, us: int,
             data: bytes) -> None:  # fmt: skip
        """One message, here or (60 s old or full) in the next segment; never raises."""
        rec, item = self.run, (schema, topic, encoding, max(0, us) * 1000, data)
        try:
            seg = None if rec is None else rec.segment
            if (
                seg is not None
                and self.clock() - seg.opened_at < SEGMENT_SECONDS
                and seg.add(*item)
            ):
                return
            if rec is not None:
                self._cut(rec)
                seg = self._next(rec)
            if seg is not None:
                seg.add(*item)
        except OSError:
            self._end("disk")

    def heard(self, answer: dict[str, Any]) -> None:
        """The streamer's answers: the `defs` ones give each type's definition text."""
        if answer.get("op") != "defs":
            return
        for entry in answer.get("defs", []):
            name, text = entry.get("type"), entry.get("text")
            if type(text) is str and (name in self.defs or len(self.defs) < DEFS_KEPT):
                self.defs[name] = text.encode("utf-8")

    def _message(self, topic: str, type_name: str, recv_us: int, raw: bytes) -> None:
        """The reader's tap: every raw message before decimation (images never come here)."""
        text = self.defs.get(type_name)
        if text is not None:
            schema = (type_name, ros_reader.SCHEMA_ENCODING, text)
            self._put(topic, schema, ros_reader.MESSAGE_ENCODING, recv_us, raw)

    def _h264(self) -> bool:
        part = next((p for p in self.host.parts if hasattr(p, "choice")), None)
        choice = getattr(part, "choice", None)
        return choice is not None and choice.word in H264_WORDS

    def _unit(self, channel: int, producer_us: int, unit: bytes) -> None:
        """A unit the link is sent: a library line, or an H.264 unit of a camera."""
        if self.run is None:
            return
        if channel == self.lib:
            topic = _rc_lib_topic(unit)
            if topic is not None:
                self._put(topic, LIB_SCHEMA, LIB_ENCODING, producer_us, unit.rstrip(b"\n"))
        elif channel in self.video and not unit.startswith(_RC_SOI) and self._h264():
            packed = ros_reader.pack_compressed_image(producer_us, "h264", unit)
            encoding = ros_reader.MESSAGE_ENCODING
            self._put(self.video[channel], VIDEO_SCHEMA, encoding, producer_us, packed)

    def _tee(self, link: Any) -> None:
        """Every unit the parts hand the link passes the recorder first."""
        send = link.send_unit

        def send_unit(channel: int, seq: int, producer_us: int, unit: bytes, flags: int = 0) -> Any:
            self._unit(channel, producer_us, unit)
            return send(channel, seq, producer_us, unit, flags)

        link.send_unit = send_unit

    def opened(self, req: dict[str, Any], link: Any, run_dir: str) -> dict[str, Any]:
        self.link_id = req["link_id"]
        self.video = {c["c"]: c["dev"] for c in req.get("cams", [])}
        self.video.update({i["c"]: i["topic"] for i in req.get("images", [])})
        self.lib = req["lib"]["c"] if req.get("lib") else None
        self._tee(link)
        sources = next((p for p in self.host.parts if hasattr(p, "taps")), None)
        if sources is not None and self._message not in sources.taps:
            sources.taps.append(self._message)
        return {"video": [], "taken": [], "refused": []}

    def counters(self) -> dict[str, Any]:
        """The counters line's `rec`; its once-a-second call also closes a 60 s segment."""
        rec = self.run
        seg = None if rec is None else rec.segment
        if rec is not None and seg is not None and self.clock() - seg.opened_at >= SEGMENT_SECONDS:
            try:
                self._cut(rec)
            except OSError:
                self._end("disk")
        on, stopped = self.run, self.stopped
        if on is not None:
            return {"rec": {"state": "on", "run": on.run, "bytes": on.held(), "reason": None}}
        if stopped is not None and stopped[1]:
            return {"rec": {"state": "stopped", "run": stopped[0], "bytes": stopped[3],
                            "reason": stopped[1]}}  # fmt: skip
        return {"rec": dict(_RC_OFF)}

    def facts(self) -> dict[str, Any]:
        return {}

    def fds(self) -> list[int]:
        return []

    def ready(self, fd: int) -> None:
        return None

    def unlink(self) -> None:
        """The link ended: the segment closed, the run unfinished (`record` resumes it)."""
        self._end(None, finished=False)
        self.stopped, self.video, self.lib = None, {}, None

    close = unlink


# The wiring seam's name (`streamer._st_parts` calls `recorder.stream_part(streamer)`).
stream_part = RobotRecorder
