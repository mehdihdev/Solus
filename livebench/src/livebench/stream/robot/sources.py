"""The streamer's sources: the ROS reader, the telemetry library's port, CAN read only (P10-04).

`stream_part(streamer)` is this module's part (K20's seam). It answers `offer` and `defs` from the
ROS reader (started for the offer in the streamer's run folder, again at each `open` that asks
for topics) and at `open` opens the library's UDP port on 127.0.0.1 and one receive-only socket
per CAN interface. Nothing is ever sent on either: the streamer never writes to a bus. Each
channel's agreed rate holds before the link (the excess is dropped and counted in
`drops.budget`, the link goes on); a source that dies, hangs or floods ends alone with one word.
Seams: `image_sinks[c]` (P10-05: `(receive µs, encoding or format word, bytes)`, never raising)
and `taps` (P10-06: `(topic, type, receive µs, raw)` of every message, images never).
"""

from __future__ import annotations

import json
import os
import re
import socket
import struct
import time
from typing import Any, Callable

from . import children, ros_reader, wire

LIB_LINES_PER_S, LIB_BYTES_PER_S = 200, 256 * 1024  # the library's agreed rate (1.2)
LIB_LINE_MAX, LIB_DEVICE_MAX, LIB_PREFIX = 64 * 1024, 500, "/solus/lib/"
CAN_DATAGRAMS_PER_S, CAN_BYTES_PER_S = 500, 600 * 1024  # a CAN channel's agreed rate (1.2)
CAN_FRAMES_PER_DATAGRAM, CAN_HELLO_MAX = 32, 8
PAYLOAD_MAX = wire.PAYLOAD_MAX  # a frame batch is never fragmented
READS_PER_WAKE = 64  # datagrams or frames read in one wake, so nothing else starves
OFFER_WAIT_S, DEFS_WAIT_S = 8.0, 5.0  # the reader starts, discovers for a second, answers
DEFS_LINE_MAX = wire.CONTROL_LINE_MAX - 16 * 1024  # room kept for the null entries
NET_DIR = "/sys/class/net"
_SO_NAME = re.compile(r"/?[A-Za-z0-9_][A-Za-z0-9_./:@+-]*")
_SO_CAN = re.compile(r"(can|vcan|slcan)[0-9]{1,3}")
_SO_CLASSIC, _SO_FD = struct.Struct("=IB3x8s"), struct.Struct("=IBB2x64s")  # the kernel's frames
_SO_FDF = 0x04  # the kernel's CANFD_FDF: a CAN FD frame
_SO_EMPTY_OFFER = {"op": "offered", "topics": [], "refused": [], "workspace_used": False}


class SourceRefusedError(ValueError):
    """A source that cannot open; `word` is the `opened` refusal's reason."""

    def __init__(self, word: str) -> None:
        super().__init__(word)
        self.word = word


def _so_wall_us() -> int:
    return time.time_ns() // 1000


def _so_no_constant(_text: str) -> Any:
    raise ValueError("NaN or Infinity")


def _so_lib_unit(data: bytes) -> bytes | None:
    """One library line with its `device_id` as `/solus/lib/<id>`; None when it is refused."""
    try:
        line = json.loads(data.decode("utf-8"), parse_constant=_so_no_constant)
        device = line.get("device_id") if type(line) is dict else None
        if len(data) > LIB_LINE_MAX or type(device) is not str or len(device) > LIB_DEVICE_MAX:
            return None
        renamed = {**line, "device_id": LIB_PREFIX + device}
        text = json.dumps(renamed, separators=(",", ":"), allow_nan=False)
    except (ValueError, RecursionError):
        return None
    return text.encode("ascii") + b"\n" if _SO_NAME.fullmatch(device) else None


def _so_frame(data: bytes) -> bytes | None:
    """A kernel frame as `can_id u32 ‖ len u8 ‖ flags u8 ‖ data[len]`; None past its length."""
    if len(data) == _SO_CLASSIC.size:
        can_id, length, payload = _SO_CLASSIC.unpack(data)
        flags, most = 0, 8
    elif len(data) == _SO_FD.size:
        can_id, length, kernel_flags, payload = _SO_FD.unpack(data)
        flags, most = (kernel_flags & 0x03) | _SO_FDF, 64
    else:
        return None
    return None if length > most else struct.pack(">IBB", can_id, length, flags) + payload[:length]


def can_interfaces(net_dir: str) -> list[str]:
    """The CAN interfaces this computer has (the hello's `can`)."""
    try:
        names = os.listdir(net_dir)
    except OSError:
        return []
    return sorted(name for name in names if _SO_CAN.fullmatch(name))[:CAN_HELLO_MAX]


class _SoSource:
    """A datagram source on one channel: its socket, its budget, its sequence, its end word."""

    sock: Any

    def __init__(self, c: int, link: Any, window: children.RateWindow, wall_us: Any) -> None:
        self.c, self.link, self.window, self.wall_us = c, link, window, wall_us
        self.seq = self.refused = 0
        self.ended: str | None = None

    def fileno(self) -> int | None:
        return None if self.ended else int(self.sock.fileno())

    def close(self, word: str = "closed") -> None:
        if self.ended is None:
            self.ended = word
            self.sock.close()

    def _send(self, unit: bytes) -> None:
        if not self.window.take(len(unit)):
            self.link.drops["budget"] += 1
            return
        self.link.send_unit(self.c, self.seq, self.wall_us(), unit)
        self.seq += 1


class LibPort(_SoSource):
    """The telemetry library's UDP port on 127.0.0.1 for this link: lines in, never a reply."""

    def __init__(
        self, c: int, port: int, link: Any, clock: Callable[[], float], wall_us: Any,
        make: Callable[..., Any] = socket.socket,
    ) -> None:  # fmt: skip
        super().__init__(
            c, link, children.RateWindow(LIB_LINES_PER_S, LIB_BYTES_PER_S, clock), wall_us
        )
        self.sock = make(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.sock.bind(("127.0.0.1", port))
            self.sock.setblocking(False)
        except OSError:
            self.sock.close()
            raise SourceRefusedError("port_busy") from None

    def ready(self) -> None:
        for _ in range(READS_PER_WAKE):
            try:
                data, source = self.sock.recvfrom(LIB_LINE_MAX + 1)
            except BlockingIOError:
                return
            except OSError:
                return self.close("died")
            loopback = type(source) is tuple and source[:1] == ("127.0.0.1",)
            unit = _so_lib_unit(data) if loopback else None
            if unit is None:
                self.refused += 1
            else:
                self._send(unit)


class CanReader(_SoSource):
    """One CAN interface, opened to listen only: frames batched to the link, never sent to it."""

    def __init__(
        self, c: int, iface: str, link: Any, clock: Callable[[], float], wall_us: Any,
        make: Callable[..., Any] = socket.socket,
    ) -> None:  # fmt: skip
        if type(iface) is not str or not _SO_CAN.fullmatch(iface):
            raise SourceRefusedError("can_iface")
        super().__init__(
            c, link, children.RateWindow(CAN_DATAGRAMS_PER_S, CAN_BYTES_PER_S, clock), wall_us
        )
        try:
            self.sock = make(socket.PF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
        except OSError:
            raise SourceRefusedError("can_open") from None
        try:
            self.sock.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_FD_FRAMES, 1)
            self.sock.bind((iface,))
            self.sock.setblocking(False)
        except OSError:
            self.sock.close()
            raise SourceRefusedError("can_open") from None

    def _frames(self) -> list[bytes]:
        frames = []
        for _ in range(READS_PER_WAKE):
            try:
                frame = _so_frame(self.sock.recv(_SO_FD.size))
            except BlockingIOError:
                break
            except OSError:
                self.close("died")
                break
            self.refused += frame is None
            frames += [frame] if frame is not None else []
        return frames

    def ready(self) -> None:
        batch: list[bytes] = []
        for frame in self._frames():
            full = len(batch) == CAN_FRAMES_PER_DATAGRAM
            if batch and (full or sum(map(len, batch)) + len(frame) > PAYLOAD_MAX):
                self._send(b"".join(batch))
                batch = []
            batch.append(frame)
        if batch:
            self._send(b"".join(batch))


def _so_defs(types: list[str], texts: dict[str, str | None]) -> list[dict[str, Any]]:
    """The `defs` answer's entries, a text dropped to null once the line would pass its bound."""
    out, room = [], DEFS_LINE_MAX
    for name in types:
        entry = {"type": name, "text": texts.get(name)}
        if entry["text"] is not None and len(json.dumps(entry)) + 1 > room:
            entry = {"type": name, "text": None}
        out.append(entry)
        room -= len(json.dumps(entry)) + 1
    return out


class SourcesPart:
    """The streamer's sources (its wiring part): the ROS reader, the library's port, CAN."""

    ops = frozenset(("offer", "defs"))

    def __init__(self, host: Any) -> None:
        self.host, self.home, self.net_dir = host, host.home, NET_DIR
        self.clock: Callable[[], float] = time.monotonic
        self.wall_us: Callable[[], int] = _so_wall_us
        self.make_socket: Callable[..., Any] = socket.socket
        self.ros: dict[str, Any] | None = None
        self.reader: children.ReaderChild | None = None
        self.route: ros_reader.ReaderRoute | None = None
        self.lib: LibPort | None = None
        self.cans: list[CanReader] = []
        self.image_sinks: dict[int, ros_reader.ImageSink] = {}
        self.taps: list[ros_reader.MessageTap] = []

    def answer(self, req: dict[str, Any]) -> dict[str, Any]:
        if req["op"] == "offer":
            return self._offer(req["ros"])
        return {"op": "defs", "defs": _so_defs(list(req["types"]), self._texts(req["types"]))}

    def _offer(self, ros: dict[str, Any]) -> dict[str, Any]:
        self.ros = dict(ros)
        reader = self.reader
        if reader is None or reader.ended or reader.ros != ros:
            self._stop_reader()
            reader = self._spawn(self.host.run_folder())
        body = reader.wait_record(ros_reader.RECORD_TOPICS, OFFER_WAIT_S, self._route) if (
            reader is not None and reader.say({"op": "topics"})
        ) else None  # fmt: skip
        offered = ros_reader.offered_of(body) if body is not None else None
        if reader is not None and body is not None and offered is None:
            reader.end("malformed")
        return dict(_SO_EMPTY_OFFER) if offered is None else offered

    def _spawn(self, folder: str | None) -> children.ReaderChild | None:
        """A reader with the last offer's settings in `folder`; None when it cannot start."""
        try:
            if self.ros is not None and folder is not None:
                self.reader = children.ReaderChild(self.home, self.ros, folder, self.clock)
                return self.reader
        except (children.ReaderRefusedError, OSError):
            self.reader = None
        return None

    def _texts(self, types: list[str]) -> dict[str, str | None]:
        reader, texts = self.reader, {}
        if reader is None or not types or not reader.say({"op": "defs", "types": types}):
            return {}
        kind = ros_reader.RECORD_DEFINITION
        for body in reader.wait_records(kind, len(types), DEFS_WAIT_S, self._route):
            got = ros_reader.definition_of(body, set(types))
            if got is None:
                reader.end("malformed")
                break
            texts[got[0]] = got[1]
        return texts

    def _route(self, kind: int, body: bytes) -> None:
        reader, route = self.reader, self.route
        if reader is not None and not reader.ended and route is not None:
            if not route.on_record(kind, body):
                reader.end("malformed")

    def facts(self) -> dict[str, Any]:
        return {"can": can_interfaces(self.net_dir)}

    def fds(self) -> list[int]:
        sources: list[Any] = [self.reader, self.lib, *self.cans]
        return [fd for s in sources if s is not None and (fd := s.fileno()) is not None]

    def ready(self, fd: int) -> None:
        if self.reader is not None and fd == self.reader.fileno():
            for kind, body in self.reader.records():
                self._route(kind, body)
            return
        for source in [self.lib, *self.cans]:
            if source is not None and fd == source.fileno():
                source.ready()

    def opened(self, req: dict[str, Any], link: Any, run_dir: str) -> dict[str, Any]:
        self.unlink()
        taken: list[int] = []
        refused: list[dict[str, Any]] = []
        made = self.clock, self.wall_us, self.make_socket
        for item in req.get("can", []):
            try:
                self.cans.append(CanReader(item["c"], item["iface"], link, *made))
                taken.append(item["c"])
            except SourceRefusedError as refusal:
                refused.append({"c": item["c"], "reason": refusal.word})
        lib = req.get("lib")
        try:
            self.lib = LibPort(lib["c"], lib["port"], link, *made) if lib else None
            taken.extend([lib["c"]] if lib else [])
        except SourceRefusedError as refusal:
            refused.append({"c": lib["c"], "reason": refusal.word})  # type: ignore[index]
        self._open_reader(req, link, run_dir, taken, refused)
        return {"video": [], "taken": taken, "refused": refused}

    def _open_reader(
        self, req: dict[str, Any], link: Any, run_dir: str, taken: list[int], refused: list[Any]
    ) -> None:
        want = [w for w in req.get("want", []) if w["kind"] != "video"]  # video: the encoders'
        images = req.get("images", [])
        if not want and not images:
            return
        reader = self._spawn(run_dir)
        if reader is None:
            word = "no_offer" if self.ros is None else "no_reader"
            refused.extend({"c": w["c"], "reason": word} for w in want)
            return
        self.route = ros_reader.ReaderRoute(
            want, images, link, self.image_sinks, self.taps, self.clock
        )
        reader.say({"op": "subscribe", "topics": self.route.subscriptions()})
        taken.extend(w["c"] for w in want)

    def counters(self) -> dict[str, Any]:
        return {}  # drops are counted on the link's own `drops`

    def _stop_reader(self) -> None:
        if self.reader is not None:
            self.reader.end("stopped")
            self.reader = None

    def unlink(self) -> None:
        """The link ended: every source ends, the reader before its run folder goes."""
        self._stop_reader()
        for source in [self.lib, *self.cans]:
            if source is not None:
                source.close()
        self.route, self.lib, self.cans = None, None, []

    close = unlink


# The wiring seam's name (`streamer._st_parts` calls `sources.stream_part(streamer)`).
stream_part = SourcesPart
