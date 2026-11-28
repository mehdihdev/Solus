"""A fake robot computer for the robot link's tests (P10-10; spec 1.3, 1.4, 1.7, 1.8, 1.17).

The real wire and keys of P10-02: a hello line after login noise, records over two OS pipes,
a UDP socket on 127.0.0.1 port 0 that acks an authenticated hello only from the port it seals.
Every answer of 1.7 comes from a `PeerScript` filled from fixtures; misbehaviour on request.
Bounded queues, timed writes, a run limit, seeded randomness; `aclose()` ends all it made.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import json
import logging
import os
import random
import socket
import struct
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Final, Literal
from uuid import UUID

from solus_api.livebench.robot_link import link_keys as lk
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link import link_wire as lw

_LOG = logging.getLogger(__name__)
_FIXTURES: Final = Path(__file__).parent / "fixtures"
_VECTORS: Final = json.loads((_FIXTURES / "robot_link/wire_vectors.json").read_text("utf-8"))
VECTOR_DERIVATION: Final[dict[str, str]] = dict(_VECTORS["derivation"])
PEER_NONCE: Final = "7065657231303130"
PEER_SHA: Final = "5e" * 32
PEER_RUN: Final = UUID("5011d0c0-ffee-4042-8000-00000000f00d")
PEER_STARTED_US: Final = 1_763_900_000_000_000
WRITE_S: Final = 10.0  # a write the laptop never reads gives up here
RUN_LIMIT_S: Final = 60.0
SENT_LOG_MAX: Final = 512  # datagrams kept for `replay`
RECEIVED_MAX: Final = 4096  # laptop lines kept
FLOOD_FIRST_COUNTER: Final = 1 << 40  # far above any counter a test reaches
_R2L, _L2R = lk.LinkDirection.R2L, lk.LinkDirection.L2R
_DT = lw.DatagramType
_RK = lw.RecordKind
_RP_OUTER: Final = struct.Struct(">2sBB8sQ")
_RP_RECORD: Final = struct.Struct(">BI")
_RP_FLAGS: Final = {"video": lw.FLAG_KEY_UNIT, "scan": lw.FLAG_ZLIB, "points": lw.FLAG_ZLIB}
_RP_CAN_FRAME: Final = struct.pack(">IBB", 0x123, 2, 0) + b"\xab\xcd"
_RP_LIB_LINE: Final = b'{"id":"lib0","v":1.5}'
_RP_SEGMENTS: Final = 3
_RP_CONTROL: Final = lw.InnerHeader(lw.CONTROL_CHANNEL)

Carrier = Literal["udp", "ssh"]
Addr = tuple[str, int]
Streams = tuple[asyncio.StreamReader, asyncio.StreamWriter]
HostileRec = Literal["parent_name", "size_lies", "digest_lies", "data_longer", "data_digest_lies"]


@dataclass(frozen=True, slots=True)
class PeerSegment:
    """One recorded segment the robot holds: a grammar name and its bytes."""

    name: str
    data: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class PeerScript:
    """What the scripted robot says and holds; `default_peer_script` fills it from fixtures."""

    mode: Literal["link", "pull"] = "link"
    cipher: Literal["chacha20poly1305", "none"] = "chacha20poly1305"
    sha: str = PEER_SHA
    session_key: bytes = field(default=b"", repr=False)
    wrong_key: bool = False  # seal with a key other than the one issued in `opened`
    clock_ahead_ns: int = 0
    noise: bytes = b""  # login-shell noise before the hello line
    hello: Mapping[str, Any] = field(default_factory=dict)  # merged into the hello's JSON
    topics: tuple[tuple[str, str, int], ...] = ()
    refused_topics: tuple[tuple[str, str], ...] = ()
    defs: Mapping[str, str | None] = field(default_factory=dict)
    refuse_channels: Mapping[int, str] = field(default_factory=dict)
    encoder: Literal["hardware", "x264", "vp8"] = "x264"
    units: Mapping[str, bytes] = field(default_factory=dict, repr=False)  # by channel kind
    recordings: Mapping[UUID, tuple[PeerSegment, ...]] = field(default_factory=dict)
    complete: bool = True
    record_refusal: Literal["run_cap", "total_cap", "disk", "busy"] | None = None
    hostile_rec: HostileRec | None = None
    cut_rec_at: int | None = None  # `rec_data` bytes served before the channel drops
    cut_inside: bool = False  # the drop cuts the last `rec_data` record half-way (a cut ssh)
    tamper: Callable[[dict[str, Any]], dict[str, Any]] | None = None  # every answer line
    laptop_host: str = "127.0.0.1"  # the SSH client's address: first datagrams only from it
    seed: int = 0
    run_limit_s: float = RUN_LIMIT_S


@dataclass(slots=True)
class PeerStats:
    sent: int = 0
    sent_udp: int = 0
    sent_ssh: int = 0
    drops_queue: int = 0
    drops_port: int = 0
    rejected: int = 0
    received_datagrams: int = 0
    acks: int = 0
    echoes: int = 0
    hb: int = 0


def _rp_payload(name: str) -> bytes:
    return bytes.fromhex(next(c for c in _VECTORS["cases"] if c["name"] == name)["payload"])


@functools.cache
def _rp_fixture_segments() -> tuple[PeerSegment, ...]:
    data = (_FIXTURES / "recordings" / "bench_mcap_plain.mcap").read_bytes()
    step = -(-len(data) // _RP_SEGMENTS)
    parts = [data[i * step : (i + 1) * step] for i in range(_RP_SEGMENTS)]
    return tuple(PeerSegment(f"{i:06d}.mcap", part) for i, part in enumerate(parts))


def default_peer_script(**changes: Any) -> PeerScript:
    """The scripted robot: the golden vectors' key and units, one recorded run of 3 segments."""
    scan = _rp_payload("compressed_scan")
    units = {"numbers": _rp_payload("data_numbers"), "video": _rp_payload("key_unit")}
    units |= {"scan": scan, "points": scan, "can": _RP_CAN_FRAME, "lib": _RP_LIB_LINE}
    joints, ranges = "demo_msgs/msg/Joints", "demo_msgs/msg/Scan"
    base = PeerScript(
        session_key=bytes.fromhex(VECTOR_DERIVATION["session_key"]),
        topics=(("/arm/joints", joints, 1), ("/scan", ranges, 1)),
        defs={joints: "float64[] position\n", ranges: "float32[] ranges\n"},
        units=units,
        recordings={PEER_RUN: _rp_fixture_segments()},
    )
    return replace(base, **changes)


def _rp_record(kind: int, body: bytes) -> bytes:
    """A record with no bound checked, so a test can send what `pack_record` refuses."""
    return _RP_RECORD.pack(kind, len(body)) + body


def _rp_video_asks(line: lt.LinkOpen) -> list[lt.WantCamera | lt.WantImage]:
    return [*line.cams, *line.images]


def _rp_channels(line: lt.LinkOpen, refused: Mapping[int, str]) -> dict[int, str]:
    pairs = [(w.c, str(w.kind)) for w in line.want]
    pairs += [(v.c, "video") for v in _rp_video_asks(line)]
    pairs += [(c.c, "can") for c in line.can] + ([(line.lib.c, "lib")] if line.lib else [])
    return {c: kind for c, kind in pairs if c not in refused}


def _rp_videos(line: lt.LinkOpen, encoder: str) -> list[dict[str, Any]]:
    codec = "vp8" if encoder == "vp8" else "avc1.42e01f"
    return [
        {"c": v.c, "encoder": encoder, "codec": codec, "width": v.width, "height": v.height,
         "fps": v.fps}
        for v in _rp_video_asks(line)
    ]  # fmt: skip


def _rp_listed(name: str, data: bytes, hostile: HostileRec | None) -> dict[str, Any]:
    lie = b"lie" if hostile == "digest_lies" else b""
    return {
        "name": "../x" if hostile == "parent_name" else name,
        "size": len(data) + (1024 if hostile == "size_lies" else 0),
        "sha256": hashlib.sha256(data + lie).hexdigest(),
    }


def _rp_bytes(held: Mapping[str, bytes]) -> int:
    return sum(map(len, held.values()))


class RobotLinkPeer:
    """The scripted robot: control records over pipes, datagrams over loopback UDP."""

    def __init__(self, script: PeerScript | None = None, *, nonce: str = PEER_NONCE) -> None:
        self.script = script or default_peer_script()
        self.nonce = nonce
        self.stats = PeerStats()
        self.carrier: Carrier = "udp"
        self.end_reason: str | None = None
        self._received: deque[lt.LaptopLine] = deque(maxlen=RECEIVED_MAX)
        self._recordings = {
            r: {s.name: s.data for s in segs} for r, segs in self.script.recordings.items()
        }
        self._rec: tuple[Literal["off", "on", "stopped"], UUID | None] = ("off", None)
        self._served = 0
        self._channels: dict[int, str] = {}
        self._seqs: dict[int, int] = {}
        self._rng = random.Random(self.script.seed)
        self._flood_counter = FLOOD_FIRST_COUNTER
        self._sent_log: deque[bytes] = deque(maxlen=SENT_LOG_MAX)
        self._link_id = bytes(8)
        self._keys: lk.LinkKeys | None = None
        self._wire_keys: lk.LinkKeys | None = None
        self._sender: lw.DatagramSender | None = None
        self._window = lk.ReplayWindow()
        self._sock: socket.socket | None = None
        self._udp_peer: Addr | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._limit: asyncio.TimerHandle | None = None
        self._tick = asyncio.Event()
        self._fds: list[int] = []
        self._laptop_fds = (-1, -1)
        self._transports: list[asyncio.BaseTransport] = []
        self._writer: asyncio.StreamWriter | None = None
        self._handlers: dict[str, Callable[[Any], Awaitable[None]]] = {
            "offer": self._answer_offer, "defs": self._answer_defs, "open": self._answer_open,
            "ping": self._answer_signal, "hb": self._answer_signal, "bye": self._answer_signal,
            "carrier": self._answer_carrier, "record": self._answer_record,
            "record_stop": self._answer_record_stop, "rec_list": self._answer_rec_list,
            "rec_read": self._answer_rec_read, "rec_done": self._answer_rec_done,
            "rec_delete": self._answer_rec_delete,
        }  # fmt: skip

    # --- life ---------------------------------------------------------------------------------
    async def __aenter__(self) -> RobotLinkPeer:
        try:
            await self.start()
        except BaseException:
            await self.aclose()
            raise
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def start(self) -> None:
        """Make the pipes, write the noise and the hello line, start reading the laptop."""
        to_robot_r, to_robot_w = os.pipe()
        to_laptop_r, to_laptop_w = os.pipe()
        self._fds = [to_robot_r, to_robot_w, to_laptop_r, to_laptop_w]
        self._laptop_fds = (to_laptop_r, to_robot_w)
        reader, self._writer = await self._streams(to_robot_r, to_laptop_w)
        self._writer.write(self.script.noise + self._hello_line())
        self._tasks.append(asyncio.create_task(self._read_control(reader)))
        loop = asyncio.get_running_loop()
        self._limit = loop.call_later(self.script.run_limit_s, self._end, "run_limit")

    async def laptop_streams(self) -> Streams:
        """The laptop's ends: the robot's stdout to read, its stdin to write. Owned by the peer."""
        return await self._streams(*self._laptop_fds)

    async def _streams(self, rfd: int, wfd: int) -> Streams:
        loop = asyncio.get_running_loop()
        self._fds = [fd for fd in self._fds if fd not in (rfd, wfd)]
        reader = asyncio.StreamReader(limit=lt.CONTROL_LINE_MAX + 64)
        rpipe, wpipe = open(rfd, "rb", buffering=0), open(wfd, "wb", buffering=0)
        rt, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), rpipe)
        self._transports.append(rt)
        protocol = asyncio.StreamReaderProtocol(asyncio.StreamReader())
        wt, _ = await loop.connect_write_pipe(lambda: protocol, wpipe)
        self._transports.append(wt)
        return reader, asyncio.StreamWriter(wt, protocol, None, loop)

    async def aclose(self) -> None:
        """End the link; await every task; close the socket and the pipes; forget the keys."""
        self._end("closed")
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for transport in self._transports:
            if not isinstance(transport, asyncio.WriteTransport):
                transport.close()
            elif transport.get_write_buffer_size() or not transport.is_closing():
                transport.abort()  # a closing transport with data left would wait forever
        for fd in self._fds:
            os.close(fd)
        self._fds = []
        for keys in {id(k): k for k in (self._keys, self._wire_keys) if k}.values():
            keys.forget()
        await asyncio.sleep(0)  # the pipe transports close their files on the next turn

    def _end(self, reason: str) -> None:
        if self.end_reason is not None:
            return
        self.end_reason = reason
        _LOG.info("robot_link_peer.end reason=%s", reason)
        if self._limit is not None:
            self._limit.cancel()
        if self._writer is not None:
            self._writer.close()
        current = asyncio.current_task()
        for task in self._tasks:
            if task is not current:
                task.cancel()
        self._tick.set()

    # --- waits (each bounded by its timeout) ------------------------------------------------------
    async def _wait(self, ready: Callable[[], bool], timeout: float) -> None:
        async with asyncio.timeout(timeout):
            while not ready():
                self._tick.clear()
                await self._tick.wait()

    async def wait_line(self, op: str, timeout: float) -> lt.LaptopLine:
        await self._wait(lambda: any(line.op == op for line in self._received), timeout)
        return next(line for line in self._received if line.op == op)

    async def wait_ended(self, timeout: float) -> str:
        await self._wait(lambda: self.end_reason is not None, timeout)
        return str(self.end_reason)

    async def wait_udp_ready(self, timeout: float) -> None:
        await self._wait(lambda: self._udp_peer is not None, timeout)

    async def wait_stat(self, name: str, value: int, timeout: float) -> None:
        await self._wait(lambda: int(getattr(self.stats, name)) >= value, timeout)

    @property
    def received(self) -> tuple[lt.LaptopLine, ...]:
        return tuple(self._received)

    @property
    def udp_port(self) -> int | None:
        return None if self._sock is None else int(self._sock.getsockname()[1])

    @property
    def udp_closed(self) -> bool:
        return self._sock is None or self._sock.fileno() == -1

    # --- the control channel --------------------------------------------------------------------
    def _now_ns(self) -> int:
        return time.time_ns() + self.script.clock_ahead_ns

    def _hello_line(self) -> bytes:
        s, held = self.script, self._recordings
        body = {
            "v": 1, "sha": s.sha, "mode": s.mode, "py": [3, 10, 12], "time_ns": self._now_ns(),
            "mono_ns": time.monotonic_ns(), "cipher": s.cipher, "distros": ["jazzy"],
            "encoders": {"h264": None if s.encoder == "vp8" else s.encoder, "vp8": True,
                         "jpeg": True},
            "cams": ["/dev/video0"], "can": ["vcan0"], "disk_free": 64 << 30,
            "rec_used": sum(_rp_bytes(h) for h in held.values()),
            "leftovers": [
                {"run": str(run), "bytes": _rp_bytes(h), "segments": len(h), "complete": s.complete,
                 "started_us": PEER_STARTED_US}
                for run, h in held.items()
            ],
            **s.hello,
        }  # fmt: skip
        return f"{lt.LINK_PROTO} {self.nonce} {json.dumps(body)}\n".encode()

    async def _read_control(self, reader: asyncio.StreamReader) -> None:
        try:
            while self.end_reason is None:
                kind, body = await lw.read_record(reader)
                if kind is _RK.JSON:
                    await self._on_line(body)
                else:
                    await self._on_datagram(body, None, kind)
        except lt.LinkRefusalError as exc:
            self._end("eof" if exc.reason == "short" else "protocol")
        except (OSError, TimeoutError):
            self._end("write_failed")

    async def _on_line(self, body: bytes) -> None:
        try:
            line = lt.LAPTOP_LINE.validate_json(body)
        except ValueError:
            await self.send_error("protocol", end="protocol")
            return
        self._received.append(line)
        self._tick.set()
        await self._handlers[line.op](line)

    async def _write(self, data: bytes) -> None:
        if self.end_reason is not None or self._writer is None:
            return
        self._writer.write(data)
        await asyncio.wait_for(self._writer.drain(), WRITE_S)

    async def _answer(self, obj: dict[str, Any]) -> None:
        tamper = self.script.tamper
        await self.send_line(tamper(obj) if tamper else obj)

    async def send_line(self, obj: Mapping[str, Any]) -> None:
        """One `J` record of `obj` as given: no model checks it, so it may be hostile."""
        await self._write(_rp_record(_RK.JSON, json.dumps(obj, separators=(",", ":")).encode()))

    async def send_error(self, code: str, *, end: str = "error") -> None:
        """`{op: "error", code}`, then the robot ends."""
        await self.send_line({"op": "error", "code": code})
        self._end(end)

    async def drop_channel(self) -> None:
        """The SSH channel drops: the laptop reads EOF."""
        self._end("dropped")

    async def send_counters(self) -> None:
        st, (state, run) = self.stats, self._rec
        held = self._recordings.get(run, {}) if run else {}
        await self._answer({
            "op": "counters", "sent": st.sent, "sent_udp": st.sent_udp, "sent_ssh": st.sent_ssh,
            "drops": {"queue": st.drops_queue, "budget": 0, "reader": 0},
            "rec": {"state": state, "run": str(run) if run else None, "bytes": _rp_bytes(held),
                    "reason": None},
            "enc": [{"c": c, "cpu_pct": 12.5, "fps": 30.0}
                    for c, kind in self._channels.items() if kind == "video"],
        })  # fmt: skip

    async def flood_control(self, count: int, size: int = lt.CONTROL_LINE_MAX) -> None:
        """`count` valid JSON records of `size` bytes each, as fast as the pipe takes them."""
        head, tail = b'{"op":"counters","pad":"', b'"}'
        record = _rp_record(_RK.JSON, head + b"a" * (size - len(head) - len(tail)) + tail)
        for _ in range(count):
            await self._write(record)

    # --- answers ----------------------------------------------------------------------------------
    async def _answer_offer(self, line: lt.LinkOffer) -> None:
        s = self.script
        await self._answer({
            "op": "offered", "topics": [{"topic": t, "type": y, "pubs": n} for t, y, n in s.topics],
            "refused": [{"topic": t, "reason": r} for t, r in s.refused_topics],
            "workspace_used": line.ros.workspace is not None,
        })  # fmt: skip

    async def _answer_defs(self, line: lt.LinkDefsAsk) -> None:
        defs = [{"type": t, "text": self.script.defs.get(t)} for t in line.types]
        await self._answer({"op": "defs", "defs": defs})

    async def _answer_open(self, line: lt.LinkOpen) -> None:
        s = self.script
        self._link_id, salt = bytes.fromhex(line.link_id), bytes.fromhex(line.laptop_salt)
        self._keys = lk.derive_link_keys(s.session_key, self._link_id, salt)
        other = hashlib.sha256(s.session_key).digest()
        wire = lk.derive_link_keys(other, self._link_id, salt) if s.wrong_key else self._keys
        self._wire_keys, plain = wire, s.cipher == "none"
        self._sender = lw.DatagramSender(_R2L, self._link_id, None if plain else wire)
        self.carrier = "ssh" if plain else line.carrier
        self._channels = _rp_channels(line, s.refuse_channels)
        await self._answer({
            "op": "opened", "session_key": s.session_key.hex(),
            "udp_port": None if self.carrier == "ssh" else self._open_udp(),
            "video": _rp_videos(line, s.encoder),
            "refused": [{"c": c, "reason": r} for c, r in s.refuse_channels.items()],
        })  # fmt: skip

    async def _answer_signal(self, line: lt.LinkSignal) -> None:
        if line.op == "ping":
            await self._answer({"op": "pong", "time_ns": self._now_ns()})
        elif line.op == "hb":
            self.stats.hb += 1
        else:
            self._end("bye")

    async def _answer_carrier(self, line: lt.LinkCarrierSwitch) -> None:
        self.carrier = line.to
        await self._answer({"op": "carrier", "to": line.to})

    async def _answer_record(self, line: lt.LinkRunAsk) -> None:
        reason = self.script.record_refusal or ("busy" if self._rec[0] == "on" else None)
        if reason is None:
            self._rec = ("on", line.run)
        run, ok = str(line.run), reason is None
        await self._answer({"op": "recording", "run": run, "ok": ok, "reason": reason})

    async def _answer_record_stop(self, line: lt.LinkRunAsk) -> None:
        held = self._recordings.get(line.run, {})
        self._rec = ("stopped", line.run)
        await self._answer({
            "op": "recorded", "run": str(line.run), "segments": len(held),
            "bytes": _rp_bytes(held), "stopped": None,
        })  # fmt: skip

    async def _answer_rec_list(self, line: lt.LinkRunAsk) -> None:
        held, hostile = self._recordings.get(line.run, {}), self.script.hostile_rec
        await self._answer({
            "op": "rec_list", "run": str(line.run),
            "segments": [_rp_listed(name, data, hostile) for name, data in sorted(held.items())],
            "complete": self.script.complete and line.run in self._recordings,
        })  # fmt: skip

    def _rec_chunk(self, data: bytes, line: lt.LinkRecRead) -> bytes:
        chunk = data[line.offset : line.offset + line.n]
        if self.script.hostile_rec == "data_longer":
            chunk += bytes(16)
        if self.script.cut_rec_at is not None:
            chunk = chunk[: max(self.script.cut_rec_at - self._served, 0)]
        self._served += len(chunk)
        return chunk

    async def _answer_rec_read(self, line: lt.LinkRecRead) -> None:
        data = self._recordings.get(line.run, {}).get(line.name)
        if data is None:
            await self.send_error("no_segment")
            return
        chunk = self._rec_chunk(data, line)
        lie = b"lie" if self.script.hostile_rec == "data_digest_lies" else b""
        answer = {
            "op": "rec_data", "run": str(line.run), "name": line.name, "offset": line.offset,
            "data": base64.b64encode(chunk).decode(),
            "sha256": hashlib.sha256(chunk + lie).hexdigest(),
        }  # fmt: skip
        cut = self.script.cut_rec_at
        dropping = cut is not None and self._served >= cut
        if dropping and self.script.cut_inside:  # the connection is cut inside the record
            whole = _rp_record(_RK.JSON, json.dumps(answer, separators=(",", ":")).encode())
            await self._write(whole[: len(whole) // 2])
        else:
            await self._answer(answer)
        if dropping:
            self._end("dropped")

    async def _answer_rec_done(self, line: lt.LinkRecDone) -> None:
        held = self._recordings.get(line.run, {})
        data = held.get(line.name)
        removed = data is not None and hashlib.sha256(data).hexdigest() == line.sha256
        if removed:
            rest = {name: d for name, d in held.items() if name != line.name}
            self._recordings = {r: h for r, h in self._recordings.items() if r != line.run}
            self._recordings.update({line.run: rest} if rest else {})
        run, name = str(line.run), line.name
        await self._answer({"op": "rec_done", "run": run, "name": name, "removed": removed})

    async def _answer_rec_delete(self, line: lt.LinkRunAsk) -> None:
        held = self._recordings.get(line.run, {})
        self._recordings = {r: h for r, h in self._recordings.items() if r != line.run}
        await self._answer({"op": "rec_deleted", "run": str(line.run), "removed": len(held)})

    # --- datagrams --------------------------------------------------------------------------------
    def _open_udp(self) -> int:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
        sock.bind(("127.0.0.1", 0))
        self._sock = sock
        task = asyncio.create_task(self._read_udp(sock))
        task.add_done_callback(lambda _task: sock.close())  # after the reader left the fd
        self._tasks.append(task)
        return int(sock.getsockname()[1])

    async def _read_udp(self, sock: socket.socket) -> None:
        loop = asyncio.get_running_loop()
        while self.end_reason is None:
            try:
                data, addr = await loop.sock_recvfrom(sock, lt.RECV_BUFFER)
            except ConnectionRefusedError:  # an ICMP answer to an earlier send
                continue
            await self._on_datagram(data, addr, _RK.DATAGRAM)

    def _accepts(self, addr: Addr) -> bool:
        if self._udp_peer is not None:
            return addr == self._udp_peer
        return addr[0] == self.script.laptop_host

    def _open_l2r(self, data: bytes, addr: Addr | None, kind: lw.RecordKind) -> lw.Datagram | None:
        try:
            if addr is not None and not self._accepts(addr):
                raise lt.LinkRefusalError("link")
            if kind is _RK.PLAIN and self.script.cipher == "none":
                return lw.open_plain(_L2R, self._link_id, self._window, data)
            if kind is _RK.PLAIN or self._keys is None:
                raise lt.LinkRefusalError("kind")
            return lw.open_datagram(self._keys, _L2R, self._link_id, self._window, data)
        except lt.LinkRefusalError:
            self.stats.rejected += 1
            return None

    async def _on_datagram(self, data: bytes, addr: Addr | None, kind: lw.RecordKind) -> None:
        self.stats.received_datagrams += 1
        try:
            dgram = self._open_l2r(data, addr, kind)
            if dgram is None:
                return
            if dgram.outer.type is _DT.HELLO and addr is not None:
                await self._on_hello(dgram, addr)
            elif dgram.outer.type is _DT.ECHO:
                await self._on_echo(dgram, "ssh" if addr is None else "udp")
            elif dgram.outer.type is _DT.BYE:
                self._end("bye")
        finally:
            self._tick.set()

    async def _on_hello(self, dgram: lw.Datagram, addr: Addr) -> None:
        if lw.unpack_hello(dgram.payload).laptop_port != addr[1]:
            self.stats.drops_port += 1
            return
        if self._udp_peer is None and self._sock is not None:
            self._sock.connect(addr)
            self._udp_peer = addr
        self.stats.acks += 1
        await self._emit(_DT.ACK, _RP_CONTROL, b"", "udp")

    async def _on_echo(self, dgram: lw.Datagram, via: Carrier) -> None:
        t2 = self._now_ns()
        self.stats.echoes += 1
        reply = lw.pack_echo_reply(lw.unpack_echo(dgram.payload), t2, self._now_ns())
        await self._emit(_DT.ECHO_REPLY, _RP_CONTROL, reply, via)

    def _ready(self, route: Carrier) -> bool:
        ready = self.end_reason is None and (route == "ssh" or self._udp_peer is not None)
        if not ready:
            self.stats.drops_queue += 1
        return ready

    async def _emit(
        self,
        dtype: lw.DatagramType,
        inner: lw.InnerHeader,
        payload: bytes,
        via: Carrier | None = None,
    ) -> None:
        route = via or self.carrier
        if self._sender is None or not self._ready(route):
            return
        data = self._sender.datagram(dtype, inner, payload)
        self._sent_log.append(data)
        await self._carry(data, route)

    async def _carry(self, data: bytes, route: Carrier) -> None:
        if route == "udp" and self._sock is not None:
            try:
                self._sock.send(data)
            except (BlockingIOError, ConnectionRefusedError):
                self.stats.drops_queue += 1
                return
            self.stats.sent_udp += 1
        else:
            kind = _RK.PLAIN if self.script.cipher == "none" else _RK.DATAGRAM
            await self._write(_rp_record(kind, data))
            self.stats.sent_ssh += 1
        self.stats.sent += 1

    async def _carry_raw(self, data: bytes) -> None:
        if self._ready(self.carrier):
            await self._carry(data, self.carrier)

    async def send_unit(
        self, c: int, unit: bytes, *, flags: int = 0, producer_us: int | None = None
    ) -> int:
        """One unit on channel `c`, fragmented as the wire does; the datagrams it took."""
        seq, self._seqs[c] = self._seqs.get(c, 0), self._seqs.get(c, 0) + 1
        stamp = self._now_ns() // 1000 if producer_us is None else producer_us
        parts = lw.fragment_unit(unit)
        for i, part in enumerate(parts):
            await self._emit(_DT.DATA, lw.InnerHeader(c, seq, stamp, i, len(parts), flags), part)
        return len(parts)

    async def stream_script(self) -> int:
        """One fixture unit on every channel `opened` agreed; the datagrams it took."""
        sent = 0
        for c, kind in self._channels.items():
            unit = self.script.units.get(kind, b"\x00")
            sent += await self.send_unit(c, unit, flags=_RP_FLAGS.get(kind, 0))
        return sent

    # --- misbehaviour ----------------------------------------------------------------------------
    async def burst(self, c: int, count: int) -> int:
        """`count` units on channel `c` with no pacing: past any agreed rate."""
        unit = self.script.units.get(self._channels.get(c, "numbers"), b"\x00")
        for _ in range(count):
            await self.send_unit(c, unit)
        return count

    async def send_incomplete(self, c: int, frag_count: int) -> None:
        """A unit of `frag_count` fragments whose last fragment is never sent."""
        seq, self._seqs[c] = self._seqs.get(c, 0), self._seqs.get(c, 0) + 1
        for i in range(frag_count - 1):
            inner = lw.InnerHeader(c, seq, self._now_ns() // 1000, i, frag_count, 0)
            await self._emit(_DT.DATA, inner, bytes(lt.PAYLOAD_MAX))

    async def replay(self, count: int) -> int:
        """The last `count` datagrams sent, sent again byte for byte."""
        again = list(self._sent_log)[-count:]
        for data in again:
            await self._carry_raw(data)
        return len(again)

    async def forge(self, count: int) -> int:
        """`count` fresh datagrams, each with one bit of its tag flipped."""
        if self._sender is None:
            return 0
        for _ in range(count):
            data = bytearray(self._sender.datagram(_DT.DATA, lw.InnerHeader(0), b"forged"))
            data[-1] ^= 1
            await self._carry_raw(bytes(data))
        return count

    def _junk(self, size: int) -> bytes:
        self._flood_counter += 1
        head = _RP_OUTER.pack(
            lw.MAGIC, lw.WIRE_VERSION, _DT.DATA, self._link_id, self._flood_counter
        )
        return head + self._rng.randbytes(size - lt.OUTER_BYTES)

    async def flood(self, count: int) -> int:
        """`count` full-size datagrams: a good header, a seeded random body, no valid tag."""
        for _ in range(count):
            await self._carry_raw(self._junk(lt.DATAGRAM_MAX))
        return count

    async def send_oversize(self) -> None:
        """One datagram one byte past `DATAGRAM_MAX`."""
        await self._carry_raw(self._junk(lt.DATAGRAM_MAX + 1))
