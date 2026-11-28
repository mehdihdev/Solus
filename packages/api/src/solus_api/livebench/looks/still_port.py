"""SOLUSDEV-330 P7-03: one media socket's still requests (P7 spec 1.6; docs/api/bench-sessions.md
section 15.3).

A port belongs to one media socket whose `open` said `stills`. It sends one `still` request at
a time (a second waits for the first), at most `STILL_REQUESTS_PER_S` a second, through the
socket's own send, and answers what the app sent by its `stills_sent` or by `STILL_ANSWER_S`.
The app is untrusted: every version-2 frame is checked here, a malformed one raises the socket's
close (`StillFrameError`), a late or odd one is dropped and counted. A still is kept in memory on
its open request only and handed to the asker; its bytes are never logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Final, Literal
from uuid import UUID, uuid4

from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.livebench import session_stream_types as sst
from solus_api.livebench.looks.look_types import (
    LOOK_STILL_MAX_HEIGHT,
    LOOK_STILL_MAX_WIDTH,
    LOOK_STILLS_MAX,
    STILL_ANSWER_S,
    STILL_DROPS_MAX,
    STILL_HEADER_BYTES,
    STILL_MAX_AGE_S,
    STILL_REQUESTS_PER_S,
    STILL_WIRE_MAX_BYTES,
    WATCH_STILL_MAX_HEIGHT,
    WATCH_STILL_MAX_WIDTH,
)

logger = logging.getLogger(__name__)

StillMode = Literal["ring", "next"]
_SP_MODES: Final = frozenset({"ring", "next"})
#: the two sizes a request asks for: a look's (ring) and a watch's (next)
_SP_SIZES: Final = frozenset(
    {(LOOK_STILL_MAX_WIDTH, LOOK_STILL_MAX_HEIGHT), (WATCH_STILL_MAX_WIDTH, WATCH_STILL_MAX_HEIGHT)}
)
_SP_JPEG: Final = b"\xff\xd8"
_SP_US: Final = 1_000_000
_SP_SEND_FAILED: Final = "a still send failed"
_SP_REFUSED: Final = "still request refused: session=%s part=%s reason=out of its shape"
_SP_FAILED: Final = "still request failed: session=%s part=%s error=%s"
_SP_DROPPED: Final = "still dropped: session=%s part=%s reason=%s drops=%d"


class StillFrameError(Exception):
    """A still frame the socket closes on: its close `code` and fixed words for the log line."""

    def __init__(self, code: int, reason: str) -> None:
        super().__init__(reason)
        self.code, self.reason = code, reason


@dataclass(frozen=True, slots=True)
class RawStill:
    """One still as the app sent it, in memory only (its bytes are never in a repr or a log)."""

    at_us: int
    jpeg: bytes = field(repr=False)
    index: int


@dataclass(frozen=True, slots=True)
class _SpHeader:
    index: int
    request_id: UUID
    at_us: int
    payload: bytes = field(repr=False)


def _sp_header(frame: bytes) -> _SpHeader:
    """A version-2 frame's header (each 4400) and its payload's bound (4413)."""
    if len(frame) < STILL_HEADER_BYTES:
        raise StillFrameError(4400, "a still frame under its header")
    at_us = int.from_bytes(frame[18:STILL_HEADER_BYTES], "big", signed=True)
    if not 0 <= at_us <= MAX_SAFE_INT:
        raise StillFrameError(4400, "a still's capture time out of range")
    if frame[1] >= LOOK_STILLS_MAX:
        raise StillFrameError(4400, "a still's index past any request")
    payload = frame[STILL_HEADER_BYTES:]
    if len(payload) > STILL_WIRE_MAX_BYTES:
        raise StillFrameError(4413, "a still over its bound")
    return _SpHeader(frame[1], UUID(bytes=frame[2:18]), at_us, payload)


def _sp_odd(header: _SpHeader, now_us: int) -> str | None:
    """Why a well-formed still of the open request is dropped by its time or bytes, else None."""
    if header.at_us < now_us - STILL_MAX_AGE_S * _SP_US:
        return "too old"
    if header.at_us > now_us + sst.MEDIA_CLOCK_AHEAD_SECONDS * _SP_US:
        return "ahead of the clock"
    if not header.payload.startswith(_SP_JPEG):
        return "not a jpeg"
    return None


def _sp_shaped(mode: str, at_us: int, count: int, size: tuple[int, int]) -> bool:
    in_range = 1 <= count <= LOOK_STILLS_MAX and 0 <= at_us <= MAX_SAFE_INT
    return in_range and mode in _SP_MODES and size in _SP_SIZES


def _sp_close_code(error: Exception) -> int:
    """The socket close error's own code (1013 on a send timeout), else 1011."""
    code = getattr(error, "code", None)
    valid = isinstance(code, int) and not isinstance(code, bool) and 1000 <= code <= 4999
    return code if valid and isinstance(code, int) else 1011


class _SpRequest:
    """The one open request: its id, its count and the stills taken for it, by index."""

    def __init__(self, count: int) -> None:
        self.request_id, self.count = uuid4(), count
        self.stills: dict[int, RawStill] = {}
        self.answered = asyncio.Event()

    def message(self, mode: StillMode, at_us: int, size: tuple[int, int]) -> dict[str, Any]:
        width, height = size
        return {
            "type": "still",
            "request_id": str(self.request_id),
            "mode": mode,
            "at_us": at_us,
            "count": self.count,
            "max_width": width,
            "max_height": height,
        }


class StillPort:
    """One media socket's still requests, for the socket's user, session and camera."""

    def __init__(
        self,
        *,
        user_id: UUID,
        project_id: UUID,
        session_id: UUID,
        part_id: UUID,
        send: Callable[[dict[str, Any]], Awaitable[None]],
        close: Callable[[int, str], None],
        now: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        self.user_id, self.project_id = user_id, project_id
        self.session_id, self.part_id = session_id, part_id
        self._send, self._close, self._now, self._sleep = send, close, now, sleep
        self._turn = asyncio.Lock()
        self._sent: deque[float] = deque(maxlen=STILL_REQUESTS_PER_S)
        self._open: _SpRequest | None = None
        self._drops, self._closed = 0, False

    async def request(
        self, *, mode: StillMode, at_us: int, count: int, max_width: int, max_height: int
    ) -> tuple[RawStill, ...]:
        """The stills the app sent for one request, in index order; () when it sent none, the
        request is out of its shape, a send failed or the socket closed. Never raises."""
        size = (max_width, max_height)
        if not _sp_shaped(mode, at_us, count, size):
            logger.warning(_SP_REFUSED, self.session_id, self.part_id)
            return ()
        async with self._turn:
            if not self._closed:
                await self._pace()
            if self._closed:
                return ()
            request = _SpRequest(count)
            return await self._ask(request, request.message(mode, at_us, size))

    async def _pace(self) -> None:
        """At most `STILL_REQUESTS_PER_S` sends in any second: wait for the oldest to pass."""
        while len(self._sent) == STILL_REQUESTS_PER_S:
            wait = 1.0 - (self._now() - self._sent[0])
            if wait <= 0:
                break
            await self._sleep(wait)
        self._sent.append(self._now())

    async def _ask(self, request: _SpRequest, message: dict[str, Any]) -> tuple[RawStill, ...]:
        self._open = request
        try:
            await self._send(message)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(request.answered.wait(), STILL_ANSWER_S)
        except Exception as error:
            self._failed(error)
            return ()
        finally:
            self._open = None
        if self._closed:
            return ()
        return tuple(request.stills[index] for index in sorted(request.stills))

    def _failed(self, error: Exception) -> None:
        """A send that failed: the socket asked to close in its own task, once."""
        logger.warning(_SP_FAILED, self.session_id, self.part_id, type(error).__name__)
        if not self._closed:
            self._closed = True
            self._close(_sp_close_code(error), _SP_SEND_FAILED)

    def take(self, frame: bytes) -> None:
        """One version-2 frame: taken for the open request, or dropped and counted; raises
        `StillFrameError` for a frame the socket closes on."""
        header = _sp_header(frame)
        request = self._open
        if request is None or request.request_id != header.request_id:
            self._drop("no open request")
            return
        if header.index >= request.count:
            raise StillFrameError(4400, "a still's index past its request's count")
        taken = header.index in request.stills or request.answered.is_set()
        reason = "already taken" if taken else _sp_odd(header, time.time_ns() // 1000)
        if reason is not None:
            self._drop(reason)
            return
        request.stills[header.index] = RawStill(header.at_us, header.payload, header.index)
        if len(request.stills) >= request.count:
            request.answered.set()

    def _drop(self, reason: str) -> None:
        self._drops += 1
        logger.debug(_SP_DROPPED, self.session_id, self.part_id, reason, self._drops)
        if self._drops > STILL_DROPS_MAX:
            raise StillFrameError(4429, "stills dropped past their bound")

    def done(self, sent: sst.MediaStillsSent) -> None:
        """The app's answer is complete; one for another or a closed request is ignored."""
        request = self._open
        if request is not None and request.request_id == sent.request_id:
            request.answered.set()

    def close(self) -> None:
        """The socket finishes: every waiting request answers ()."""
        self._closed = True
        if self._open is not None:
            self._open.answered.set()
