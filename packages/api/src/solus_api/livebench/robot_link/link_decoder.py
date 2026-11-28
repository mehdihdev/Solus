"""SOLUSDEV-330 P10-11 (P10 spec 1.11): the live decoder's parent and the records it trades with
the caged child (`link_decode_child`); nothing of a robot's raw message is decoded in this process.

One child a link, one record in flight, each answered within `DECODE_DEADLINE_S` (a fresh child's
first answer also gets `_LD_START_S` for its imports), else the child's process group is killed.
Every answer is untrusted: strict models (names, finite values, counts, the asked channel and
time), then `TelemetryPacket`'s own validators. A deadline, a failed model or an ended child
restarts it once (its definitions sent again); a second failure is `decoder_stopped`; a child that
cannot confine itself (exit 4, or 5 when privileged) is `decoder_unconfined` and decodes nothing.
Records are `kind u8 ‖ len u32 ‖ body`, big-endian. In: 1 define (JSON `{c, topic, type, view,
text}`), 2 message and 3 still (`c u16 ‖ producer_us i64 ‖ bytes`). Out: 1 readings (JSON `{c,
at_us, devices: [{device_id, values, units}]}`), 2 scan and 3 points (P6's stored layouts), 4
measures (JSON `{c, at_us, values, units}`), 5 refused (JSON `{c, reason}`). Each in-record has
one final answer (1, 4 or 5): a define's is empty readings (`at_us` 0) or a refusal; a message of
a `scan` or `points` channel sends its lidar record first. Logs carry ids, words and counts."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import math
import os
import signal
import struct
import sys
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from solus_api.graph.packet import MAX_SAFE_INT, MAX_UNIT_LEN, TelemetryPacket
from solus_api.livebench.recordings.import_types import POINTS_MAX_POINTS, SCAN_MAX_POINTS
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.runs import recording_types as rt

logger = logging.getLogger(__name__)

DECODER_COMMAND: Final = (
    sys.executable, "-I", "-m", "solus_api.livebench.robot_link.link_decode_child",
)  # fmt: skip
DECODER_ENV: Final = MappingProxyType({  # the child's whole environment, never the API's
    "PATH": "/usr/bin:/bin", "LC_ALL": "C", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
})  # fmt: skip
DECODER_ADDRESS_BYTES: Final = 1024**3  # the child's RLIMIT_AS
DECODER_UNCONFINED_EXIT, DECODER_PRIVILEGED_EXIT = 4, 5  # the converter's two cage codes
DECODER_CHANNEL_MAX: Final = lt.CHANNEL_INDEX_MAX
DECODER_DEVICES_MAX, DECODER_SIGNALS_MAX = 64, 256  # a message's devices, a device's signals
DECODER_RECORD: Final = struct.Struct(">BI")
DECODER_STAMP: Final = struct.Struct(">Hq")
DECODER_IN_DEFINE, DECODER_IN_MESSAGE, DECODER_IN_STILL = 1, 2, 3
DECODER_OUT_READINGS, DECODER_OUT_SCAN, DECODER_OUT_POINTS = 1, 2, 3
DECODER_OUT_MEASURES, DECODER_OUT_REFUSED = 4, 5
DECODER_IN_MAX: Final = MappingProxyType({  # a define's JSON escapes a byte in at most 6
    DECODER_IN_DEFINE: 6 * lt.DEFINITION_MAX_BYTES + 4096,
    DECODER_IN_MESSAGE: DECODER_STAMP.size + lt.UNIT_MAX_BYTES,
    DECODER_IN_STILL: DECODER_STAMP.size + lt.UNIT_MAX_BYTES,
})  # fmt: skip
DECODER_OUT_MAX: Final = MappingProxyType({  # 64 devices of 256 signals fit the readings' bound
    DECODER_OUT_READINGS: 4 * 1024 * 1024, DECODER_OUT_SCAN: 12 + 4 * SCAN_MAX_POINTS,
    DECODER_OUT_POINTS: 4 + 12 * POINTS_MAX_POINTS, DECODER_OUT_MEASURES: 4096,
    DECODER_OUT_REFUSED: 256,
})  # fmt: skip
DecoderView = Literal["numbers", "scan", "points"]
DecoderRefusalWord = Literal[
    "too_large", "undefined", "definition", "view", "name", "time", "undecodable", "not_finite",
    "too_many_signals", "too_many_devices", "picture",
]  # fmt: skip
DecoderState = Literal["idle", "running", "unconfined", "stopped", "closed"]
DecoderReason = Literal[
    "decoder_deadline", "decoder_protocol", "decoder_ended", "decoder_unconfined",
    "decoder_stopped",
]  # fmt: skip

_LD_START_S, _LD_EXIT_WAIT_S, _LD_RESTARTS = 10.0, 1.0, 1
_LD_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_LD_VIEWS: Final = ("numbers", "scan", "points")
_LD_LIDAR: Final[Mapping[int, Literal["scan", "points"]]] = MappingProxyType(
    {DECODER_OUT_SCAN: "scan", DECODER_OUT_POINTS: "points"}
)
_LD_SCAN_HEAD, _LD_POINTS_HEAD = struct.Struct("<ffI"), struct.Struct("<I")
_LD_CAGE_EXITS: Final = (DECODER_UNCONFINED_EXIT, DECODER_PRIVILEGED_EXIT)
#: The context every line of a link's decoder carries after its fixed words (`_log_facts`).
_LD_FACTS: Final = "link=%s state=%s reason=%s restarts=%s dropped=%s refused=%s"
_LD_STARTED: Final = "live decoder child started: " + _LD_FACTS  # fixed words, built once here
_LD_STOPPED: Final = "live decoder stopped: " + _LD_FACTS
_LD_RESTARTING: Final = "live decoder child restarts: " + _LD_FACTS
_LD_NOT_TAKEN: Final = "live decoder output not taken: " + _LD_FACTS + " error=%s"

_LdName = Annotated[
    str, Field(min_length=1, max_length=rt.SIGNAL_MAX_CHARS, pattern=rt.SIGNAL_NAME_PATTERN)
]
_LdDeviceId = Annotated[
    str, Field(min_length=1, max_length=rt.DEVICE_MAX_CHARS, pattern=rt.CHANNEL_NAME_PATTERN)
]
_LdNumber = Annotated[float, Field(allow_inf_nan=False)]
_LdUnit = Annotated[str, Field(min_length=1, max_length=MAX_UNIT_LEN)]
_LdChannel = Annotated[int, Field(ge=0, le=lt.CHANNEL_INDEX_MAX)]
_LdAt = Annotated[int, Field(ge=0, le=MAX_SAFE_INT)]


class _LdModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)


class _LdDevice(_LdModel):
    device_id: _LdDeviceId
    values: Annotated[dict[_LdName, _LdNumber], Field(min_length=1, max_length=256)]
    units: Annotated[dict[_LdName, _LdUnit], Field(max_length=256)]


class _LdReadings(_LdModel):
    c: _LdChannel
    at_us: _LdAt
    devices: Annotated[list[_LdDevice], Field(max_length=DECODER_DEVICES_MAX)]


class _LdMeasures(_LdModel):
    c: _LdChannel
    at_us: _LdAt
    values: Annotated[dict[_LdName, _LdNumber], Field(min_length=1, max_length=8)]
    units: Annotated[dict[_LdName, _LdUnit], Field(max_length=8)]


class _LdRefused(_LdModel):
    c: _LdChannel
    reason: DecoderRefusalWord


@dataclass(frozen=True, slots=True)
class DecodedReadings:
    c: int
    packets: tuple[TelemetryPacket, ...]


@dataclass(frozen=True, slots=True)
class DecodedLidar:
    c: int
    at_us: int
    kind: Literal["scan", "points"]
    body: bytes  # P6's stored layout, checked


@dataclass(frozen=True, slots=True)
class DecodedMeasures:
    c: int
    at_us: int
    values: Mapping[str, float]
    units: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class DecodedRefusal:
    c: int
    reason: DecoderRefusalWord


DecodedOutput = DecodedReadings | DecodedLidar | DecodedMeasures | DecodedRefusal


@dataclass(frozen=True, slots=True)
class DecoderStats:
    state: DecoderState
    reason: DecoderReason | None
    dropped: int
    refused: int
    restarts: int


@dataclass(frozen=True, slots=True)
class _LdItem:
    kind: int
    c: int
    at_us: int
    record: bytes


class _LdProtocolError(Exception):
    """An answer the parent cannot validate."""


class _LdEndedError(Exception):
    """The child's pipes closed (it ended), or it could not be started."""


def decoder_define_record(
    c: int, topic: str, type_name: str, view: DecoderView, text: str | None
) -> bytes:
    body = json.dumps({"c": c, "topic": topic, "type": type_name, "view": view, "text": text})
    return DECODER_RECORD.pack(DECODER_IN_DEFINE, len(body)) + body.encode()


def decoder_unit_record(kind: int, c: int, producer_us: int, data: bytes) -> bytes:
    head = DECODER_RECORD.pack(kind, DECODER_STAMP.size + len(data))
    return head + DECODER_STAMP.pack(c, producer_us) + data


def _ld_define_ok(c: int, topic: str, type_name: str, view: str, text: str | None) -> bool:
    size = 0 if text is None else len(text.encode("utf-8", "surrogatepass"))
    names = 0 < len(topic) <= rt.TOPIC_MAX_CHARS and 0 < len(type_name) <= rt.TYPE_MAX_CHARS
    sound = names and size <= lt.DEFINITION_MAX_BYTES and view in _LD_VIEWS
    return sound and 0 <= c <= lt.CHANNEL_INDEX_MAX


def _ld_lidar_ok(kind: int, body: bytes) -> bool:
    """`body` is a whole scan (angles finite) or a whole cloud, within P6's point bounds."""
    if kind == DECODER_OUT_SCAN and len(body) >= _LD_SCAN_HEAD.size:
        first, step, count = _LD_SCAN_HEAD.unpack_from(body)
        sound = math.isfinite(first) and math.isfinite(step) and count <= SCAN_MAX_POINTS
        return bool(sound and len(body) == _LD_SCAN_HEAD.size + 4 * count)
    if kind == DECODER_OUT_POINTS and len(body) >= _LD_POINTS_HEAD.size:
        count = int(_LD_POINTS_HEAD.unpack_from(body)[0])
        return count <= POINTS_MAX_POINTS and len(body) == _LD_POINTS_HEAD.size + 12 * count
    return False


def _ld_need(ok: bool) -> None:
    if not ok:
        raise _LdProtocolError


def _ld_readings(item: _LdItem, body: bytes) -> DecodedReadings | None:
    """A message's readings (None when no device), or a define's empty answer (None)."""
    readings = _LdReadings.model_validate_json(body)
    _ld_need(item.kind != DECODER_IN_STILL and (readings.c, readings.at_us) == (item.c, item.at_us))
    _ld_need(item.kind == DECODER_IN_MESSAGE or not readings.devices)
    at = _LD_EPOCH + timedelta(microseconds=readings.at_us)
    packets = tuple(
        TelemetryPacket(device_id=d.device_id, timestamp=at, values=d.values, units=d.units)
        for d in readings.devices
    )
    return DecodedReadings(item.c, packets) if packets else None


def _ld_measures(item: _LdItem, body: bytes) -> DecodedMeasures:
    measures = _LdMeasures.model_validate_json(body)
    _ld_need(item.kind == DECODER_IN_STILL and (measures.c, measures.at_us) == (item.c, item.at_us))
    _ld_need(measures.units.keys() <= measures.values.keys())
    return DecodedMeasures(item.c, item.at_us, measures.values, measures.units)


def _ld_refusal(item: _LdItem, body: bytes) -> DecodedRefusal:
    refused = _LdRefused.model_validate_json(body)
    _ld_need(refused.c == item.c)
    return DecodedRefusal(item.c, refused.reason)


_LD_FINALS: Final[Mapping[int, Callable[[_LdItem, bytes], DecodedOutput | None]]] = (
    MappingProxyType({
        DECODER_OUT_READINGS: _ld_readings, DECODER_OUT_MEASURES: _ld_measures,
        DECODER_OUT_REFUSED: _ld_refusal,
    })
)  # fmt: skip


def _ld_final(item: _LdItem, kind: int, body: bytes) -> DecodedOutput | None:
    """The in-record's final answer, checked against what was asked. Raises `_LdProtocolError`
    (a model's error too) or `ValidationError` from a packet's own validators."""
    final = _LD_FINALS.get(kind)
    _ld_need(final is not None)
    try:
        return final(item, body) if final is not None else None
    except ValidationError:
        raise _LdProtocolError from None


async def _ld_answer(stdout: asyncio.StreamReader) -> tuple[int, bytes]:
    try:
        kind, length = DECODER_RECORD.unpack(await stdout.readexactly(DECODER_RECORD.size))
        _ld_need(length <= DECODER_OUT_MAX.get(kind, -1))
        return kind, await stdout.readexactly(length)
    except asyncio.IncompleteReadError:
        raise _LdEndedError from None


@functools.cache
def _ld_warn_unconfined() -> None:
    """Off Linux the child runs with its limits only: said once a process (P6C 1.5)."""
    logger.warning("live decoder child runs unconfined: platform=%s", sys.platform)


class LinkDecoder:
    """One link's decoder. `define`, `message` and `still` answer whether the record was queued
    (False: refused before queueing, dropped past the queue's bytes, or decoding has ended); the
    checked outputs go to `deliver` in order. Use it from the event loop; `aclose` ends it."""

    def __init__(
        self, deliver: Callable[[DecodedOutput], None], *, link_id: str,
        command: Sequence[str] = DECODER_COMMAND, deadline_s: float = lt.DECODE_DEADLINE_S,
        queue_bytes: int = lt.DECODER_QUEUE_BYTES,
    ) -> None:  # fmt: skip
        self._deliver, self._link_id, self._command = deliver, link_id, tuple(command)
        self._deadline_s, self._queue_bytes, self._queued = deadline_s, queue_bytes, 0
        self._queue: deque[_LdItem] = deque()
        self._defines: dict[int, _LdItem] = {}
        self._views: dict[int, DecoderView] = {}
        self._proc: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task[None] | None = None
        self._wake, self._settled, self._fresh = asyncio.Event(), asyncio.Event(), False
        self._settled.set()
        self._state: DecoderState = "idle"
        self._reason: DecoderReason | None = None
        self._dropped = self._refused = self._restarts = self._failures = 0

    @property
    def stats(self) -> DecoderStats:
        return DecoderStats(self._state, self._reason, self._dropped, self._refused, self._restarts)

    def define(
        self, c: int, topic: str, type_name: str, view: DecoderView, text: str | None
    ) -> bool:
        """A channel's definition text (None: the robot sent none, which the child refuses)."""
        if not _ld_define_ok(c, topic, type_name, view, text):
            return False
        item = _LdItem(
            DECODER_IN_DEFINE, c, 0, decoder_define_record(c, topic, type_name, view, text)
        )
        if not self._put(item):
            return False
        self._defines, self._views = {**self._defines, c: item}, {**self._views, c: view}
        return True

    def message(self, c: int, producer_us: int, data: bytes) -> bool:
        return self._unit(DECODER_IN_MESSAGE, c, producer_us, data)

    def still(self, c: int, producer_us: int, jpeg: bytes) -> bool:
        return self._unit(DECODER_IN_STILL, c, producer_us, jpeg)

    async def settled(self) -> None:
        """Returns once nothing waits and nothing is in flight, or decoding has ended."""
        await self._settled.wait()

    async def aclose(self) -> None:
        """Ends the worker and the child (its input closed, then its group killed)."""
        if self._state == "closed":
            return
        self._state, (task, self._task) = "closed", (self._task, None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self._end_child(kill=False)
        self._queue.clear()
        self._queued = 0
        self._settled.set()

    def _unit(self, kind: int, c: int, at_us: int, data: bytes) -> bool:
        sound = 0 <= c <= lt.CHANNEL_INDEX_MAX and 0 <= at_us <= MAX_SAFE_INT
        if not sound or len(data) > lt.UNIT_MAX_BYTES:
            return False
        return self._put(_LdItem(kind, c, at_us, decoder_unit_record(kind, c, at_us, data)))

    def _put(self, item: _LdItem) -> bool:
        if self._state not in ("idle", "running"):
            return False
        if self._queued + len(item.record) > self._queue_bytes:
            self._dropped += 1
            return False
        self._queue.append(item)
        self._queued += len(item.record)
        self._settled.clear()
        self._wake.set()
        if self._task is None:
            self._state = "running"
            self._task = asyncio.get_running_loop().create_task(self._run())
        return True

    async def _run(self) -> None:
        while self._state == "running":
            if not self._queue:
                self._settled.set()
                self._wake.clear()
                await self._wake.wait()
                continue
            item = self._queue.popleft()
            self._queued -= len(item.record)
            await self._serve(item)
        self._queue.clear()
        self._queued = 0
        self._settled.set()

    async def _serve(self, item: _LdItem) -> None:
        try:
            if self._proc is None:
                self._proc = await self._spawn()
                for define in [d for d in self._defines.values() if d is not item]:
                    await self._trade(self._proc, define)  # its answer was handed already
            outputs = await self._trade(self._proc, item)
        except TimeoutError:
            await self._failed("decoder_deadline", item)
        except _LdProtocolError:
            await self._failed("decoder_protocol", item)
        except _LdEndedError:
            code = await self._end_child(kill=False)
            await self._failed("decoder_ended", item, unconfined=code in _LD_CAGE_EXITS)
        else:
            self._hand(outputs)

    async def _trade(self, proc: asyncio.subprocess.Process, item: _LdItem) -> list[DecodedOutput]:
        deadline = self._deadline_s + (_LD_START_S if self._fresh else 0.0)
        self._fresh = False
        return await asyncio.wait_for(self._answers(proc, item), deadline)

    async def _answers(
        self, proc: asyncio.subprocess.Process, item: _LdItem
    ) -> list[DecodedOutput]:
        if proc.stdin is None or proc.stdout is None:
            raise _LdEndedError
        try:
            proc.stdin.write(item.record)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            raise _LdEndedError from None
        kind, body = await _ld_answer(proc.stdout)
        lidar: list[DecodedOutput] = []
        if kind in _LD_LIDAR:
            asked = item.kind == DECODER_IN_MESSAGE and self._views.get(item.c) == _LD_LIDAR[kind]
            _ld_need(asked and _ld_lidar_ok(kind, body))
            lidar = [DecodedLidar(item.c, item.at_us, _LD_LIDAR[kind], body)]
            kind, body = await _ld_answer(proc.stdout)
        final = _ld_final(item, kind, body)
        return [*lidar, *([final] if final is not None else [])]

    async def _spawn(self) -> asyncio.subprocess.Process:
        """The child, argv only, its own session, the fixed environment; stderr is not kept."""
        if sys.platform != "linux":
            _ld_warn_unconfined()
        pipe = asyncio.subprocess.PIPE
        try:
            proc = await asyncio.create_subprocess_exec(
                *self._command, stdin=pipe, stdout=pipe, stderr=asyncio.subprocess.DEVNULL,
                env=dict(DECODER_ENV), cwd="/", start_new_session=True,
            )  # fmt: skip
        except OSError:
            raise _LdEndedError from None
        self._fresh = True
        logger.info(_LD_STARTED, *self._log_facts())
        return proc

    async def _failed(
        self, reason: DecoderReason, item: _LdItem, *, unconfined: bool = False
    ) -> None:
        """The child ended. Unconfined, or a second time, decoding stops; else it restarts with
        the next record. A define that failed is forgotten, so it is not sent again."""
        await self._end_child(kill=True)
        self._defines = {c: d for c, d in self._defines.items() if d is not item}
        self._failures += 1
        if unconfined or self._failures > _LD_RESTARTS:
            self._state = "unconfined" if unconfined else "stopped"
            self._reason = "decoder_unconfined" if unconfined else "decoder_stopped"
            logger.warning(_LD_STOPPED, *self._log_facts())
            return
        self._restarts += 1
        self._reason = reason
        logger.warning(_LD_RESTARTING, *self._log_facts())

    async def _end_child(self, *, kill: bool) -> int | None:
        """Its exit code (None when none runs). Its input is closed; unless `kill`, it is given
        `_LD_EXIT_WAIT_S` to end by itself; then its whole group is killed."""
        proc = self._proc
        if proc is None:
            return None
        if proc.stdin is not None:
            proc.stdin.close()
        if not kill:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(proc.wait(), _LD_EXIT_WAIT_S)
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
        code = await proc.wait()
        self._proc = None
        return code

    def _hand(self, outputs: list[DecodedOutput]) -> None:
        for output in outputs:
            self._refused += isinstance(output, DecodedRefusal)
            try:
                self._deliver(output)
            except Exception as exc:  # the taker's fault must not stop the link's decoding
                logger.warning(_LD_NOT_TAKEN, *self._log_facts(), type(exc).__name__)

    def _log_facts(self) -> tuple[object, ...]:
        """`_LD_FACTS`'s values: the link's id, closed-set words and counts only."""
        return (
            self._link_id, self._state, self._reason,
            self._restarts, self._dropped, self._refused,
        )  # fmt: skip
