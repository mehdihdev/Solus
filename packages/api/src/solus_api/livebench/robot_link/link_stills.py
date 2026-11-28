"""Stills from a robot computer's cameras, for looks (SOLUSDEV-330 P10-27S; P10 spec 1.11a;
docs/api/bench-sessions.md section 15.3, "Stills from a robot computer's cameras").

The link's `stills_factory` (P10-13), run after `opened`, registers one `RobotStillPort` a live
camera row with the `StillBroker` for the session's owner; the link closes it first on every end
path, and it unregisters every port before anything else. A port keeps the camera's last
`STILL_RING` JPEG stills in memory only, on the session axis, and answers as P7's `StillPort`. It
sends nothing to the robot. A still (untrusted) is kept only within its rate, time and bytes, and
when its header reads as a JPEG of at most `STILL_MAX_SIDE`; nothing is decoded here, and its
bytes are in no log line and no repr. Only the look billed to the port's user gets a still
(`StillBroker.ask`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import Callable
from functools import partial
from typing import Final
from uuid import UUID

from solus_api.bridge.service import ImageRefusedError, checked_image
from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.livebench.looks.look_types import (
    LOOK_STILL_MAX_HEIGHT,
    LOOK_STILL_MAX_WIDTH,
    LOOK_STILLS_MAX,
    STILL_ANSWER_S,
    STILL_MAX_AGE_S,
    STILL_WIRE_MAX_BYTES,
    WATCH_STILL_MAX_HEIGHT,
    WATCH_STILL_MAX_WIDTH,
)
from solus_api.livebench.looks.still_broker import StillBroker
from solus_api.livebench.looks.still_port import RawStill, StillMode
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link.link_connection import (
    AttachmentFactory,
    LinkStreamUnit,
    RobotLinkConnection,
)
from solus_api.livebench.session_stream_types import (
    MAX_SESSION_STREAMS,
    MEDIA_CLOCK_AHEAD_SECONDS,
    SessionStreamOut,
)

logger = logging.getLogger(__name__)

ROBOT_STILLS_PER_S: Final = 2 * lt.STILL_HZ  # stills a camera takes in any second (sent: STILL_HZ)
ROBOT_STILL_MAX_BYTES: Final = STILL_WIRE_MAX_BYTES  # one still, as P7's bound on an app's
ROBOT_STILL_PORTS_MAX: Final = MAX_SESSION_STREAMS  # ports a link registers: its live camera rows
_LST_US: Final = 1_000_000
_LST_MODES: Final = frozenset({"ring", "next"})
_LST_SIZES: Final = frozenset(
    {(LOOK_STILL_MAX_WIDTH, LOOK_STILL_MAX_HEIGHT), (WATCH_STILL_MAX_WIDTH, WATCH_STILL_MAX_HEIGHT)}
)
_LST_IMAGE_ERRORS: Final = (ImageRefusedError, OSError, ValueError, SyntaxError)
_LST_DROPPED: Final = "robot still dropped: session=%s part=%s reason=%s drops=%d"
_LST_REFUSED: Final = "robot still request refused: session=%s part=%s reason=out of its shape"
_LST_SKIPPED: Final = "robot still port not subscribed: session=%s part=%s error=%s"
_LST_OPENED: Final = "robot stills registered: session=%s ports=%d"
_LST_CLOSED: Final = "robot stills unregistered: session=%s ports=%d drops=%d"


def _lst_unfit(jpeg: bytes) -> str | None:
    """Why the bytes are no still a look may take, by their size and header alone, else None."""
    if len(jpeg) > ROBOT_STILL_MAX_BYTES:
        return "over_bytes"
    try:
        media_type, width, height = checked_image(jpeg)
    except _LST_IMAGE_ERRORS:
        return "not_an_image"
    if media_type != "image/jpeg":
        return "not_a_jpeg"
    max_width, max_height = lt.STILL_MAX_SIDE
    return "over_size" if width > max_width or height > max_height else None


def _lst_shaped(mode: str, at_us: int, count: int, size: tuple[int, int]) -> bool:
    in_range = 1 <= count <= LOOK_STILLS_MAX and 0 <= at_us <= MAX_SAFE_INT
    return in_range and mode in _LST_MODES and size in _LST_SIZES


def _lst_nearest(ring: tuple[RawStill, ...], at_us: int, count: int) -> tuple[RawStill, ...]:
    """Up to `count` stills nearest the moment (within `STILL_MAX_AGE_S`), in time order."""
    near = [s for s in ring if abs(s.at_us - at_us) <= STILL_MAX_AGE_S * _LST_US]
    picked = sorted(near, key=lambda s: abs(s.at_us - at_us))[:count]
    in_time = sorted(picked, key=lambda s: s.at_us)
    return tuple(RawStill(s.at_us, s.jpeg, index) for index, s in enumerate(in_time))


class RobotStillPort:
    """One robot camera's last stills, for its user, session and camera part (a `StillSource`)."""

    def __init__(
        self, *, user_id: UUID, project_id: UUID, session_id: UUID, part_id: UUID,
        offset_us: Callable[[], int | None], mono: Callable[[], float] = time.monotonic,
        wall_us: Callable[[], int] = lambda: time.time_ns() // 1000,
        answer_s: float = STILL_ANSWER_S,
    ) -> None:  # fmt: skip
        self.user_id, self.project_id = user_id, project_id
        self.session_id, self.part_id = session_id, part_id
        self.answer_s = answer_s
        self._offset_us, self._wall_us, self._mono = offset_us, wall_us, mono
        self._ring: tuple[RawStill, ...] = ()
        self._taken: deque[float] = deque(maxlen=ROBOT_STILLS_PER_S)
        self._fresh = asyncio.Event()
        self.drops, self._closed = 0, False

    def __repr__(self) -> str:
        ids = f"session={self.session_id}, part={self.part_id}"
        return f"RobotStillPort({ids}, kept={self.kept}, drops={self.drops})"

    @property
    def kept(self) -> int:
        return len(self._ring)

    def take(self, unit: LinkStreamUnit) -> None:
        """One unit of the camera's row: a still kept, or dropped and counted. Never raises."""
        if self._closed or unit.kind != "still":
            return
        placed = unit.producer_us + (self._offset_us() or 0)
        reason = self._over_rate() or self._out_of_time(placed) or _lst_unfit(unit.payload)
        if reason is not None:
            self.drops += 1
            logger.debug(_LST_DROPPED, self.session_id, self.part_id, reason, self.drops)
            return
        self._ring = (*self._ring, RawStill(placed, unit.payload, 0))[-lt.STILL_RING :]
        fresh, self._fresh = self._fresh, asyncio.Event()
        fresh.set()

    def _over_rate(self) -> str | None:
        """At most `ROBOT_STILLS_PER_S` takes in any second, counted before any check."""
        now = self._mono()
        if len(self._taken) == ROBOT_STILLS_PER_S and now - self._taken[0] < 1.0:
            return "over_rate"
        self._taken.append(now)
        return None

    def _out_of_time(self, placed: int) -> str | None:
        """As P7's port: not older than `STILL_MAX_AGE_S`, not ahead past the media clock bound."""
        now = self._wall_us()
        if not 0 <= placed <= MAX_SAFE_INT:
            return "out_of_range"
        if placed < now - STILL_MAX_AGE_S * _LST_US:
            return "too_old"
        if placed > now + MEDIA_CLOCK_AHEAD_SECONDS * _LST_US:
            return "ahead_of_the_clock"
        return None

    async def request(
        self, *, mode: StillMode, at_us: int, count: int, max_width: int, max_height: int
    ) -> tuple[RawStill, ...]:
        """`ring`: up to `count` kept stills nearest the moment; `next`: the next still within
        `answer_s`; () out of shape, closed or with none. Nothing is sent. Never raises."""
        if not _lst_shaped(mode, at_us, count, (max_width, max_height)):
            logger.warning(_LST_REFUSED, self.session_id, self.part_id)
            return ()
        if self._closed:
            return ()
        if mode == "ring":
            return _lst_nearest(self._ring, at_us, count)
        return await self._next()

    async def _next(self) -> tuple[RawStill, ...]:
        fresh = self._fresh
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(fresh.wait(), self.answer_s)
        if self._closed or not fresh.is_set() or not self._ring:
            return ()
        newest = self._ring[-1]
        return (RawStill(newest.at_us, newest.jpeg, 0),)

    def close(self) -> None:
        """The link ends: the stills are dropped and a waiting `next` answers ()."""
        self._closed, self._ring = True, ()
        self._fresh.set()


def _lst_cameras(link: RobotLinkConnection) -> list[SessionStreamOut]:
    """The link's live camera rows, one a part, at most `ROBOT_STILL_PORTS_MAX`."""
    rows = [r for r in link.streams.rows() if r.kind == "video" and r.status == "live"]
    parts = {row.part_id: row for row in reversed(rows)}  # the first row of a part is kept
    return [row for row in rows if parts[row.part_id] is row][:ROBOT_STILL_PORTS_MAX]


class RobotStillsAttachment:
    """A link's still ports in the broker, from the link's `opened` to its first end step."""

    def __init__(
        self, link: RobotLinkConnection, broker: StillBroker, *, user_id: UUID,
        project_id: UUID, session_id: UUID,
    ) -> None:  # fmt: skip
        self._broker, self._session = broker, session_id
        ports: list[RobotStillPort] = []
        stops: list[Callable[[], None]] = []
        for row in _lst_cameras(link):
            port = RobotStillPort(
                user_id=user_id, project_id=project_id, session_id=session_id,
                part_id=row.part_id, offset_us=lambda: link.transport.link_offset_us,
            )  # fmt: skip
            try:
                stops.append(link.subscribe_stream(row.stream_id, port.take))
            except (KeyError, ValueError) as error:
                logger.warning(_LST_SKIPPED, session_id, row.part_id, type(error).__name__)
                continue
            ports.append(port)
        self._ports, self._stops = tuple(ports), tuple(stops)
        for port in self._ports:
            broker.register(port)
        logger.info(_LST_OPENED, session_id, len(self._ports))

    async def aclose(self) -> None:
        """Every port leaves the broker first, then its row and its stills. Idempotent."""
        ports, stops = self._ports, self._stops
        self._ports, self._stops = (), ()
        for port in ports:
            self._broker.unregister(port)
        for stop in stops:
            stop()
        for port in ports:
            port.close()
        if ports:
            logger.info(_LST_CLOSED, self._session, len(ports), sum(p.drops for p in ports))


def robot_stills_factory(
    broker: StillBroker, *, user_id: UUID, project_id: UUID, session_id: UUID
) -> AttachmentFactory:
    """The link's `stills_factory`. `user_id` is the session's owner: the member who connected
    the computer and opened the session; the broker answers its ports for that person alone."""
    return partial(
        RobotStillsAttachment, broker=broker, user_id=user_id, project_id=project_id,
        session_id=session_id,
    )  # fmt: skip
