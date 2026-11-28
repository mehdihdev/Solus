"""The laptop's control client of a robot link (P10-09; spec 1.5, 1.7, 1.8 "Ending", 1.4).

`LinkControl` reads the streamer's hello after bounded login noise BEFORE it writes a byte,
then records on a thread-free asyncio reader with bounded buffers. Every robot line is
untrusted: J records pass a token bucket before parsing, large ones are parsed in a worker
thread, each must pass its strict model, and a failure ends the link with a fixed word (never
the robot's text). The session key of `opened` goes straight into `derive_link_keys`. Every end
path says bye, closes the process's stdin, kills its group after the grace and runs the hooks.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Final, Literal, Protocol, TypeVar, get_args

from pydantic import BaseModel

from solus_api.livebench.robot_link import link_keys
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link import link_wire as lw
from solus_api.livebench.robot_link.link_keys import LAPTOP_SALT_BYTES, LINK_ID_BYTES, LinkKeys
from solus_api.livebench.robot_link.link_types import (
    HANDSHAKE_S,
    HEARTBEAT_EVERY_S,
    HEARTBEAT_LOST_S,
)

logger = logging.getLogger(__name__)

LinkEndWord = Literal[
    "closed", "bye", "eof", "protocol", "streamer_mismatch", "over_budget", "heartbeat",
    "robot_error", "timeout", "counter_exhausted", "write_failed",
]  # fmt: skip
CarrierWord = Literal["udp", "ssh"]
END_GRACE_S: Final = 3.0  # stdin closed, then this long for the process before its group is killed
CONTROL_ASK_S: Final = 10.0  # one answer's deadline
WRITE_S: Final = 10.0  # one record's drain
_LC_BYE_S: Final = 1.0  # the parting bye's drain
_LC_CHUNK: Final = 64 * 1024  # one read from the pipe
_LC_HELLO_MAX: Final = 64 * 1024  # the hello line itself, past the noise
_LC_RECORDS: Final = float(lt.CONTROL_RECORDS_PER_S)
_LC_BYTES: Final = float(lt.CONTROL_BYTES_PER_S)
_LC_BYE: Final = lw.pack_record(lw.RecordKind.JSON, b'{"op":"bye"}')
_LC_HB: Final = lt.LinkSignal(op="hb")
_A = TypeVar("_A", bound=BaseModel)


class LinkEndedError(Exception):
    """The link ended (or a read or write found it ended). Its text is the fixed word only."""

    def __init__(self, reason: LinkEndWord) -> None:
        super().__init__(reason)
        self.reason: LinkEndWord = reason


class LinkProcess(Protocol):
    """The ssh process the streamer runs under (P10-07 spawns it; its launch line is written)."""

    stdout: asyncio.StreamReader
    stdin: asyncio.StreamWriter

    async def wait(self) -> object: ...

    def kill_group(self) -> None: ...


@dataclass(frozen=True, slots=True)
class ClockSample:
    """Laptop send `t1`, robot receive `t2` and send `t3`, laptop receive `t4` (wall ns)."""

    t1: int
    t2: int
    t3: int
    t4: int


@dataclass(frozen=True, slots=True)
class LinkAsk:
    """The channels the laptop asks for at `open` (P10-13 fills it; the carrier is the link's)."""

    want: tuple[lt.WantTopic, ...] = ()
    cams: tuple[lt.WantCamera, ...] = ()
    images: tuple[lt.WantImage, ...] = ()
    can: tuple[lt.WantCan, ...] = ()
    lib: lt.WantLib | None = None


@dataclass(frozen=True, slots=True)
class OpenedLink:
    """`opened` without its session key: the link id, the derived keys (None with no cipher)."""

    link_id: bytes = field(repr=False)
    keys: LinkKeys | None = field(repr=False)
    udp_port: int | None
    video: tuple[lt.OpenedVideo, ...]
    refused: tuple[lt.RefusedChannel, ...]


def _lc_parse(body: bytes) -> lt.StreamerLine:
    return lt.STREAMER_LINE.validate_json(body)


class _LcPipe:
    """The robot's stdout as lines (the hello) then exact reads (records), bounded."""

    def __init__(self, reader: asyncio.StreamReader) -> None:
        self._reader = reader
        self._buf = bytearray()

    async def _more(self) -> None:
        chunk = await self._reader.read(_LC_CHUNK)
        if not chunk:  # the channel ended (a cut ssh connection), between records or inside one
            raise LinkEndedError("eof")
        self._buf += chunk

    async def line(self, limit: int) -> bytes:
        while (end := self._buf.find(b"\n")) < 0:
            if len(self._buf) > limit:
                raise LinkEndedError("protocol")
            await self._more()
        if end > limit:
            raise LinkEndedError("protocol")
        line = bytes(self._buf[:end])
        del self._buf[: end + 1]
        return line

    async def exactly(self, size: int) -> bytes:
        while len(self._buf) < size:
            await self._more()
        data = bytes(self._buf[:size])
        del self._buf[:size]
        return data


class _LcBucket:
    """`CONTROL_RECORDS_PER_S` and `CONTROL_BYTES_PER_S` with one second of burst."""

    def __init__(self, now: float) -> None:
        self._at, self._records, self._bytes = now, _LC_RECORDS, _LC_BYTES

    def wait(self, now: float, size: int) -> float:
        """0 when one record of `size` is taken now, else the seconds until it could be."""
        passed, self._at = max(0.0, now - self._at), max(self._at, now)
        self._records = min(_LC_RECORDS, self._records + passed * _LC_RECORDS)
        self._bytes = min(_LC_BYTES, self._bytes + passed * _LC_BYTES)
        short = max((1.0 - self._records) / _LC_RECORDS, (size - self._bytes) / _LC_BYTES)
        if short > 0:
            return short
        self._records, self._bytes = self._records - 1.0, self._bytes - size
        return 0.0


class LinkControl:
    """One streamer's control channel: the hello, the records, asks, heartbeat and every end."""

    def __init__(
        self, process: LinkProcess, *, nonce: str, sha: str, mode: Literal["link", "pull"] = "link",
        clock: Callable[[], float] = time.monotonic, wall_ns: Callable[[], int] = time.time_ns,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, grace_s: float = END_GRACE_S,
    ) -> None:  # fmt: skip
        self._process, self._nonce, self._sha, self._mode = process, nonce, sha, mode
        self._clock, self._wall_ns, self._sleep, self._grace = clock, wall_ns, sleep, grace_s
        self._pipe, self._bucket = _LcPipe(process.stdout), _LcBucket(clock())
        self._throttled_since: float | None = None
        self._heard = clock()
        self._pending: dict[str, deque[asyncio.Future[lt.StreamerLine]]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._closing: asyncio.Task[None] | None = None
        self._ending = asyncio.Event()
        self.hello: lt.StreamerHello | None = None
        self.ended: LinkEndWord | None = None
        self.robot_code: str | None = None
        self.last_counters: lt.StreamerCounters | None = None
        self.unsolicited = self.datagrams_dropped = 0
        self.on_counters: Callable[[lt.StreamerCounters], None] | None = None
        self.on_datagram: Callable[[bytes, bool], None] | None = None  # body, plain
        self.on_end: Callable[[], Awaitable[None]] | None = None  # first: the transport's UDP
        self.on_closed: Callable[[], None] | None = None  # last: the transport's keys

    @property
    def tasks(self) -> tuple[asyncio.Task[None], ...]:
        return (*self._tasks, *([self._closing] if self._closing else []))

    # --- the hello ------------------------------------------------------------------------------
    async def start(self) -> lt.StreamerHello:
        """Read the hello (nothing is written before it), then start the reader and heartbeat."""
        try:
            async with asyncio.timeout(HANDSHAKE_S):
                self.hello = await self._read_hello()
        except TimeoutError:
            await self._fail("timeout")
        except LinkEndedError as exc:
            await self._fail(exc.reason)
        assert self.hello is not None
        self._heard = self._clock()
        for work in (self._read(), self._beat()):
            self._tasks.add(asyncio.create_task(work))
        return self.hello

    async def _fail(self, reason: LinkEndWord) -> None:
        self.end(reason)
        await self.wait_ended()
        raise LinkEndedError(reason)

    async def _read_hello(self) -> lt.StreamerHello:
        mine, skipped = f"{lt.LINK_PROTO} {self._nonce} ".encode(), 0
        while True:
            line = await self._pipe.line(lt.HELLO_PREAMBLE_MAX - skipped + _LC_HELLO_MAX)
            if line.startswith(mine):
                break
            skipped += len(line) + 1
            if line.startswith(f"{lt.LINK_PROTO} ".encode()) or skipped > lt.HELLO_PREAMBLE_MAX:
                raise LinkEndedError("protocol")  # another nonce, or too much noise
        try:
            hello = lt.StreamerHello.model_validate_json(line[len(mine) :])
        except ValueError:
            raise LinkEndedError("protocol") from None
        if hello.sha != self._sha:
            raise LinkEndedError("streamer_mismatch")
        if hello.mode != self._mode:
            raise LinkEndedError("protocol")
        return hello

    # --- the records -----------------------------------------------------------------------------
    async def _read(self) -> None:
        try:
            while True:
                head = await self._pipe.exactly(lw.RECORD_HEADER_BYTES)
                kind, size = lw.record_header(head)
                if kind is not lw.RecordKind.JSON:
                    self._datagram(await self._pipe.exactly(size), kind is lw.RecordKind.PLAIN)
                    continue
                await self._admit(size)
                self._dispatch(await self._parse(await self._pipe.exactly(size)))
        except lt.LinkRefusalError:
            self.end("protocol")
        except LinkEndedError as exc:
            self.end(exc.reason)

    async def _admit(self, size: int) -> None:
        """The bucket before parsing; throttled without a break for `EXCESS_END_S` ends it."""
        waited = False
        while (short := self._bucket.wait(self._clock(), size)) > 0:
            now, waited = self._clock(), True
            since = now if self._throttled_since is None else self._throttled_since
            self._throttled_since = since
            if now - since >= lt.EXCESS_END_S:
                raise LinkEndedError("over_budget")
            await self._sleep(short)
        if not waited:
            self._throttled_since = None

    async def _parse(self, body: bytes) -> lt.StreamerLine:
        try:
            if len(body) > lt.CONTROL_OFFLOOP_BYTES:
                return await asyncio.to_thread(_lc_parse, body)
            return _lc_parse(body)
        except (ValueError, RecursionError):
            raise LinkEndedError("protocol") from None

    def _dispatch(self, line: lt.StreamerLine) -> None:
        if isinstance(line, lt.StreamerCounters):
            self._heard, self.last_counters = self._clock(), line
            if self.on_counters is not None:
                self.on_counters(line)
            return
        if isinstance(line, lt.StreamerError):
            self.robot_code = line.code
            raise LinkEndedError("robot_error")
        waiting = self._pending.get(line.op)
        while waiting and waiting[0].done():  # an ask that timed out, its `finally` not yet run
            waiting.popleft()
        if not waiting:
            self.unsolicited += 1
            return
        waiting.popleft().set_result(line)

    def _datagram(self, body: bytes, plain: bool) -> None:
        if self.on_datagram is None:
            self.datagrams_dropped += 1
        else:
            self.on_datagram(body, plain)

    async def _beat(self) -> None:
        with contextlib.suppress(LinkEndedError):
            while True:
                await self._sleep(HEARTBEAT_EVERY_S)
                if self._clock() - self._heard >= HEARTBEAT_LOST_S:
                    self.end("heartbeat")
                    return
                await self.send(_LC_HB)

    # --- asks and writes -----------------------------------------------------------------------
    async def send(self, line: BaseModel) -> None:
        """One laptop line (a strict model of `link_types`) as a J record."""
        await self._write(lw.pack_record(lw.RecordKind.JSON, line.model_dump_json().encode()))

    async def send_datagram(self, data: bytes, *, plain: bool) -> None:
        """One laptop datagram on the SSH carrier (`P` only on a link with no cipher)."""
        kind = lw.RecordKind.PLAIN if plain else lw.RecordKind.DATAGRAM
        await self._write(lw.pack_record(kind, data))

    async def _write(self, record: bytes) -> None:
        if self.hello is None or self.ended is not None:
            raise LinkEndedError(self.ended or "protocol")
        try:
            self._process.stdin.write(record)
            async with asyncio.timeout(WRITE_S):
                await self._process.stdin.drain()
        except (OSError, RuntimeError, TimeoutError):
            self.end("write_failed")
            raise LinkEndedError("write_failed") from None

    async def ask(self, line: BaseModel, answer: type[_A], timeout: float = CONTROL_ASK_S) -> _A:
        """Send `line` and wait for the robot's answer of `answer`'s op (oldest ask first)."""
        if self.ended is not None:
            raise LinkEndedError(self.ended)
        op: str = get_args(answer.model_fields["op"].annotation)[0]
        waiting = self._pending.setdefault(op, deque())
        future: asyncio.Future[lt.StreamerLine] = asyncio.get_running_loop().create_future()
        waiting.append(future)
        try:
            await self.send(line)
            async with asyncio.timeout(timeout):
                got = await future
        finally:
            if future in waiting:
                waiting.remove(future)
        if not isinstance(got, answer):
            self.end("protocol")
            raise LinkEndedError("protocol")
        return got

    async def pings(self) -> list[ClockSample]:
        """`PINGS` control-line pings in laptop and robot wall time (1.8, the clock)."""
        samples = []
        for _ in range(lt.PINGS):
            t1 = self._wall_ns()
            pong = await self.ask(lt.LinkSignal(op="ping"), lt.StreamerPong)
            samples.append(ClockSample(t1, pong.time_ns, pong.time_ns, self._wall_ns()))
        return samples

    async def open_link(self, ask: LinkAsk, carrier: CarrierWord) -> OpenedLink:
        """`open` with a new link id and salt from `secrets`; the keys from `opened`'s key."""
        assert self.hello is not None
        link_id = secrets.token_bytes(LINK_ID_BYTES)
        salt = bytearray(secrets.token_bytes(LAPTOP_SALT_BYTES))
        line = lt.LinkOpen(
            link_id=link_id.hex(), laptop_salt=salt.hex(), carrier=carrier, want=list(ask.want),
            cams=list(ask.cams), images=list(ask.images), can=list(ask.can), lib=ask.lib,
        )  # fmt: skip
        opened = await self.ask(line, lt.StreamerOpened)
        del line
        plain = self.hello.cipher == "none"
        if opened.udp_port is not None and (plain or carrier == "ssh"):
            self.end("protocol")
            raise LinkEndedError("protocol")
        key = None if plain else bytearray.fromhex(opened.session_key)
        keys = None if key is None else link_keys.derive_link_keys(key, link_id, salt)
        salt[:] = bytes(len(salt))
        video, refused = tuple(opened.video), tuple(opened.refused)
        return OpenedLink(link_id, keys, opened.udp_port, video, refused)

    # --- the end -------------------------------------------------------------------------------
    def end(self, reason: LinkEndWord) -> None:
        """End the link once, for `reason`; `wait_ended` or `aclose` awaits the whole end."""
        if self._closing is not None:
            return
        self.ended = reason
        logger.info("robot_link.control_end: reason=%s", reason)
        self._closing = asyncio.get_running_loop().create_task(self._shutdown(reason))
        self._ending.set()

    async def wait_ended(self) -> LinkEndWord:
        await self._ending.wait()
        assert self._closing is not None and self.ended is not None
        await asyncio.shield(self._closing)
        return self.ended

    async def aclose(self) -> None:
        self.end("closed")
        await self.wait_ended()

    async def _shutdown(self, reason: LinkEndWord) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for waiting in self._pending.values():
            for future in waiting:
                if not future.done():
                    future.set_exception(LinkEndedError(reason))
        try:
            await (self.on_end() if self.on_end is not None else asyncio.sleep(0))
        except Exception as exc:  # the end goes on: stdin, the group and the keys still close
            logger.error("robot_link.end_hook_failed: error=%s", type(exc).__name__)
        await self._say_bye()
        self._process.stdin.close()
        with contextlib.suppress(TimeoutError, OSError):
            async with asyncio.timeout(self._grace):
                await self._process.wait()
        with contextlib.suppress(OSError):
            self._process.kill_group()
        if self.on_closed is not None:
            self.on_closed()

    async def _say_bye(self) -> None:
        stdin = self._process.stdin
        if self.hello is None or stdin.is_closing():
            return
        with contextlib.suppress(OSError, RuntimeError, TimeoutError):
            stdin.write(_LC_BYE)
            async with asyncio.timeout(_LC_BYE_S):
                await stdin.drain()
