"""SOLUSDEV-330 P10-15: the downstream stream socket, one robot computer's video, scan or point
stream from the server to the app (P10 spec 1.13 R5, K17; docs/api/bench-sessions.md §17.12).

The first frame is the media socket's `MediaAuthenticate`. It is authorized like the bench
stream, at connect and every `MEDIA_REAUTHORIZE_SECONDS`, and the stream's own part must be in the
caller's graph scope (decision 17); only then is the stream subscribed, so a refused caller gets
its close code and not one frame. Then the server sends binary frames only; any client frame
closes 4400. The socket counts in the media socket's app-state counters (one cap for both kinds).
Nothing from the robot is logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import jwt
from fastapi import WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.bridge.service import ConnectRateLimiter
from solus_api.core.errors import APIError
from solus_api.core.security import decode_token
from solus_api.deps import get_project_context, require_role
from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.graph.read_scope import resolve_scope
from solus_api.hardware.device_watch import watcher_wanted
from solus_api.livebench import session_stream_types as sst
from solus_api.livebench.bench_subjects import session_hidden
from solus_api.livebench.media_units import MEDIA_UNIT_HEADER_BYTES, AccessUnit, pack_unit
from solus_api.livebench.robot_link.link_connection import LinkStreamUnit
from solus_api.livebench.session_link_types import MAX_SESSION_LINKS
from solus_api.livebench.sessions import SessionNotFoundError
from solus_api.models import GraphEntity, Role, User
from solus_api.services.events import emit_event

logger = logging.getLogger(__name__)

LMS_QUEUE_MAX_BYTES: Final = 2 * 1024 * 1024  # queued bytes of one socket
LMS_QUEUE_MAX_FRAMES: Final = 256  # queued frames of one socket
LMS_SCAN_KIND: Final = 1  # a polar scan: `pack_scan`'s body follows
LMS_POINTS_KIND: Final = 2  # a point cloud: `pack_points`'s body follows
LMS_BUDGET: Final = "robot_stream_socket"
LMS_LIMITED_MAX: Final = 4  # sockets of hosts past their connect rate held at once
LMS_LIMITED_AUTH_SECONDS: Final = 1.0  # such a socket's wait for its first frame
_LMS_LIMITED: Final = "bench_robot_stream_limited"  # their app-state count: not the shared total
_LMS_LIDAR: Final = {"scan": bytes([LMS_SCAN_KIND]), "points": bytes([LMS_POINTS_KIND])}
#: `ConnectRateLimiter`'s fixed window of 60 s: when a refused connect may come again
_LMS_REFUSED: Final = {"budget": LMS_BUDGET, "retry_after_seconds": 60}
_LMS_CLOSED: Final = (
    "robot stream socket closed: session=%s stream=%s code=%d reason=%s sent=%d dropped=%d"  # noqa: E501
)
Taker = Callable[[LinkStreamUnit], object]


class _LmsCloseError(Exception):
    """Close the socket with `code`; `reason` is fixed words for the one log line."""

    def __init__(self, code: int, reason: str) -> None:
        super().__init__(reason)
        self.code, self.reason = code, reason


@dataclass(frozen=True, slots=True)
class _LmsCaller:
    user_id: UUID
    team_id: UUID
    project_id: UUID
    expires: float  # the token's expiry, epoch seconds


def link_stream_frame(unit: LinkStreamUnit) -> bytes | None:
    """The frame of `unit`: video `pack_unit`'s, a scan `1 ‖ body`, a point cloud `2 ‖ body`.
    None: a still, a frame over `MEDIA_UNIT_MAX_BYTES`, a video time out of 0..MAX_SAFE_INT."""
    head = MEDIA_UNIT_HEADER_BYTES if unit.kind == "video" else 1
    if len(unit.payload) + head > sst.MEDIA_UNIT_MAX_BYTES:
        return None
    if unit.kind == "video":
        if not 0 <= unit.producer_us <= MAX_SAFE_INT:
            return None
        return pack_unit(AccessUnit(unit.key, unit.producer_us, unit.payload, ()))
    kind = _LMS_LIDAR.get(unit.kind)
    return None if kind is None else kind + unit.payload


class LinkStreamQueue:
    """One socket's frames to send. `put` is the link's taker: it never raises or blocks. Past
    either bound every queued frame is dropped and nothing is taken until a key unit; a new queue
    waits for one too (a decoder starts on it). A scan or a point cloud is always a key unit."""

    def __init__(self) -> None:
        self._frames: deque[bytes] = deque()
        self._bytes, self._ready = 0, asyncio.Event()
        self.wanting_key, self.dropped, self.sent = True, 0, 0

    @property
    def pending(self) -> int:
        return len(self._frames)

    def put(self, unit: LinkStreamUnit) -> None:
        frame = link_stream_frame(unit)
        if frame is None:
            self.dropped += 1
            return
        full = len(self._frames) >= LMS_QUEUE_MAX_FRAMES
        if full or self._bytes + len(frame) > LMS_QUEUE_MAX_BYTES:
            self.dropped += len(self._frames)
            self._frames.clear()
            self._bytes, self.wanting_key = 0, True
        if self.wanting_key and not unit.key:
            self.dropped += 1
            return
        self.wanting_key = False
        self._frames.append(frame)
        self._bytes += len(frame)
        self._ready.set()

    async def take(self) -> bytes:
        while not self._frames:
            self._ready.clear()
            await self._ready.wait()
        frame = self._frames.popleft()
        self._bytes -= len(frame)
        return frame


def _lms_expiry(token: str) -> float:
    """The token's expiry, already verified centrally; a missing or odd one is 4401."""
    raw = jwt.decode(token, options={"verify_signature": False}).get("exp")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        raise _LmsCloseError(4401, "token has no expiry")
    return float(raw)


async def _lms_part_seen(db: AsyncSession, project_id: UUID, user_id: UUID, part_id: UUID) -> bool:
    """The stream's part is a live entity of the project in the caller's scope (the viewer
    clause: a part not in the graph is its onboarder's alone)."""
    scope = await resolve_scope(db, project_id, user_id)
    where = (scope.entity_predicate(), GraphEntity.deleted_at.is_(None), GraphEntity.id == part_id)
    return await db.scalar(select(GraphEntity.id).where(*where).limit(1)) is not None


async def _lms_checked(
    db: AsyncSession, state: Any, auth: sst.MediaAuthenticate, ids: tuple[UUID, UUID], user: User
) -> UUID:
    """Project, session, hidden session (each 4404), role (4403), a live robot row of the
    stream on a local API, its part (each 4404): the caller's team."""
    (session_id, stream_id), project_id = ids, auth.project_id
    try:
        ctx = await get_project_context(project_id, user, db)
        record = state.bench_sessions.get(project_id, session_id)
        owner = state.bench_sessions.owner_of(project_id, session_id)
    except (APIError, SessionNotFoundError):
        raise _LmsCloseError(4404, "unknown project or session") from None
    if await session_hidden(db, project_id, user.id, record, owner):
        raise _LmsCloseError(4404, "hidden session")
    try:
        require_role(ctx, Role.MEMBER)
    except APIError:
        raise _LmsCloseError(4403, "role") from None
    if not watcher_wanted(state.settings.app_env, getattr(state, "bench_local", None)):
        raise _LmsCloseError(4404, "no local api")
    rows = [r for r in record.streams if r.stream_id == stream_id and r.status == "live"]
    if not rows or rows[0].brain_id is None:
        raise _LmsCloseError(4404, "no such robot stream")
    if not await _lms_part_seen(db, project_id, user.id, rows[0].part_id):
        raise _LmsCloseError(4404, "hidden part")
    return ctx.team.id


async def _lms_authorize(
    state: Any, auth: sst.MediaAuthenticate, ids: tuple[UUID, UUID]
) -> _LmsCaller:
    """At connect and at every re-authorisation."""
    try:
        claims = decode_token(auth.token, state.settings, state.jwks_client)
    except (APIError, ValueError, OverflowError, TypeError):
        raise _LmsCloseError(4401, "token refused") from None
    async with state.sessionmaker() as db:
        user = await db.scalar(select(User).where(User.supabase_user_id == claims.sub))
        if user is None:
            raise _LmsCloseError(4401, "unknown user")
        team_id, user_id = await _lms_checked(db, state, auth, ids, user), user.id
    return _LmsCaller(user_id, team_id, auth.project_id, _lms_expiry(auth.token))


def _lms_links(state: Any, project_id: UUID, session_id: UUID) -> Sequence[Any]:
    """The session's robot links: its connection when it is one, else its brains' `links()`.
    `SessionManager` has no public read of a session's connection: `_find`, here alone."""
    try:
        conn = state.bench_sessions._find(project_id, session_id).conn
    except SessionNotFoundError:
        return ()
    if getattr(conn, "robot_link", False) is True:
        return (conn,)
    links = getattr(conn, "links", None)
    return tuple(links())[:MAX_SESSION_LINKS] if callable(links) else ()


def _lms_owner(state: Any, caller: _LmsCaller, session_id: UUID) -> bool:
    """Whether the caller started the session (the link keeps its owner room on each stream)."""
    try:
        return bool(state.bench_sessions.owner_of(caller.project_id, session_id) == caller.user_id)
    except SessionNotFoundError:
        return False


def _lms_subscribe(
    links: Sequence[Any], stream_id: UUID, taker: Taker, caller: _LmsCaller, owner: bool
) -> Callable[[], None]:
    """`subscribe_stream` on the link that holds the row (`RobotLinkConnection`'s), as the
    caller: the link's caps a stream, a person and all but its owner are its own."""
    for link in links:
        try:
            unsubscribe: Callable[[], None] = link.subscribe_stream(
                stream_id, taker, person=caller.user_id, owner=owner
            )
            return unsubscribe
        except KeyError:
            continue  # another brain's link
        except ValueError:
            raise _LmsCloseError(4429, "too many takers of the stream") from None
    raise _LmsCloseError(1000, "the stream ended")  # its row was live a moment ago


def _lms_gone(message: Any) -> None:
    if message["type"] == "websocket.disconnect":  # no code: 1005, never the app's 1000
        raise WebSocketDisconnect(message.get("code", 1005))


class _LmsSocket:
    """One stream socket: its caller, its subscription, its send queue."""

    def __init__(self, ws: WebSocket, session_id: UUID, stream_id: UUID) -> None:
        self.ws, self.state, self.ids = ws, ws.app.state, (session_id, stream_id)
        self.auth: sst.MediaAuthenticate | None = None
        self.caller: _LmsCaller | None = None
        self.queue = LinkStreamQueue()
        self.unsubscribe: Callable[[], None] | None = None
        self.counted, self.next_auth = False, 0.0

    async def _first_frame(self, wait: float) -> sst.MediaAuthenticate:
        try:
            message = await asyncio.wait_for(self.ws.receive(), wait)
        except TimeoutError:
            raise _LmsCloseError(4401, "no authenticate frame in time") from None
        _lms_gone(message)
        text = message.get("text")
        if text is None:
            raise _LmsCloseError(4400, "a binary authenticate frame")
        if len(str(text).encode()) > sst.MEDIA_AUTH_MAX_BYTES:
            raise _LmsCloseError(4413, "authenticate frame over its bound")
        try:
            return sst.MediaAuthenticate.model_validate_json(text)
        except ValidationError:
            raise _LmsCloseError(4400, "malformed authenticate") from None

    async def _authenticate(self, limited: bool) -> None:
        wait = LMS_LIMITED_AUTH_SECONDS if limited else sst.MEDIA_AUTH_TIMEOUT_SECONDS
        self.auth = await self._first_frame(wait)
        self.caller = caller = await _lms_authorize(self.state, self.auth, self.ids)
        self.next_auth = time.monotonic() + sst.MEDIA_REAUTHORIZE_SECONDS
        users: dict[UUID, int] = self.state.bench_media_users
        if limited:
            await self._refuse(caller, "connect limit")
        if users.get(caller.user_id, 0) >= sst.MEDIA_SOCKETS_PER_USER:
            await self._refuse(caller, "too many sockets of the user")
        users[caller.user_id] = users.get(caller.user_id, 0) + 1
        self.counted = True

    async def _refuse(self, caller: _LmsCaller, reason: str) -> None:
        """`rate_limit.exceeded` committed in its own session, then the 4429."""
        try:
            async with self.state.sessionmaker() as db:
                user = await db.get(User, caller.user_id)
                if user is not None:
                    emit_event(
                        db, user=user, event_type="rate_limit.exceeded", team_id=caller.team_id,
                        project_id=caller.project_id, payload=dict(_LMS_REFUSED),
                    )  # fmt: skip
                    await db.commit()
        except Exception as exc:
            logger.warning("robot stream socket event failed: session=%s error=%s",
                           self.ids[0], type(exc).__name__)  # fmt: skip
        raise _LmsCloseError(4429, reason)

    async def _read_loop(self) -> None:
        """The client sends nothing after authentication: any frame closes the socket."""
        _lms_gone(await self.ws.receive())
        raise _LmsCloseError(4400, "a client frame after authentication")

    async def _send_loop(self) -> None:
        while True:
            frame = await self.queue.take()
            try:
                await asyncio.wait_for(self.ws.send_bytes(frame), sst.MEDIA_SEND_TIMEOUT_SECONDS)
            except TimeoutError:
                raise _LmsCloseError(1013, "a send timed out") from None
            self.queue.sent += 1

    async def _poll_loop(self) -> None:
        while True:
            await asyncio.sleep(sst.MEDIA_POLL_SECONDS)
            self._still_live()
            await self._reauthorize_when_due()

    def _still_live(self) -> None:
        """The session and the stream row still live, else the app's own 1000."""
        assert self.caller is not None
        session_id, stream_id = self.ids
        try:
            record = self.state.bench_sessions.get(self.caller.project_id, session_id)
        except SessionNotFoundError:
            raise _LmsCloseError(1000, "session ended") from None
        live = any(r.stream_id == stream_id and r.status == "live" for r in record.streams)
        if record.status == "ended" or not live:
            raise _LmsCloseError(1000, "the stream ended")

    async def _reauthorize_when_due(self) -> None:
        """As the bench stream: a refused re-authorisation is 4401 for the token, else 4403."""
        assert self.caller is not None and self.auth is not None
        if time.time() >= self.caller.expires:
            raise _LmsCloseError(4401, "token expired")
        if time.monotonic() < self.next_auth:
            return
        try:
            self.caller = await _lms_authorize(self.state, self.auth, self.ids)
        except _LmsCloseError as close:
            raise _LmsCloseError(4401 if close.code == 4401 else 4403, close.reason) from None
        self.next_auth = time.monotonic() + sst.MEDIA_REAUTHORIZE_SECONDS

    async def _run(self, limited: bool) -> None:
        await self._authenticate(limited)
        caller, (session_id, stream_id) = self.caller, self.ids
        assert caller is not None
        links = _lms_links(self.state, caller.project_id, session_id)
        owner = _lms_owner(self.state, caller, session_id)
        self.unsubscribe = _lms_subscribe(links, stream_id, self.queue.put, caller, owner)
        loops = (self._read_loop(), self._send_loop(), self._poll_loop())
        tasks = [asyncio.create_task(loop) for loop in loops]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.wait(tasks)  # not `gather`: a cancellation here keeps its own message

    async def serve(self, limited: bool) -> None:
        code, reason, open_ = 1000, "closed", True
        cancelled: asyncio.CancelledError | None = None
        try:
            await self.ws.accept()
            await self._run(limited)
        except _LmsCloseError as close:
            code, reason = close.code, close.reason
        except WebSocketDisconnect as gone:
            code, reason, open_ = gone.code, "disconnected", False
        except asyncio.CancelledError as cancel:
            code, reason, open_, cancelled = 1001, "cancelled", False, cancel
        except Exception as exc:
            code, reason = 1011, type(exc).__name__
            logger.warning("robot stream socket failed: session=%s error=%s", self.ids[0], reason)
        self.release()
        logger.info(_LMS_CLOSED, *self.ids, code, reason, self.queue.sent, self.queue.dropped)
        if cancelled is not None:  # cleaned up: the same cancellation goes on up
            raise cancelled
        if open_:
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await self.ws.close(code)

    def release(self) -> None:
        """Unsubscribed and uncounted, once (`serve`'s end and the handler's `finally`)."""
        unsubscribe, self.unsubscribe = self.unsubscribe, None
        if unsubscribe is not None:
            unsubscribe()
        if self.counted and self.caller is not None:
            self.counted = False
            users: dict[UUID, int] = self.state.bench_media_users
            users[self.caller.user_id] -= 1
            if not users[self.caller.user_id]:
                del users[self.caller.user_id]


def _lms_admitted(ws: WebSocket) -> bool:
    """The host within `MEDIA_CONNECTS_PER_IP` connects a minute, on the media socket's own
    counters, created as `media_socket._ms_admitted` creates them when absent."""
    state = ws.app.state
    for name, value in {"bench_media_count": 0, "bench_media_users": {}, _LMS_LIMITED: 0}.items():
        if not hasattr(state, name):
            setattr(state, name, value)
    if not hasattr(state, "bench_media_ip_limiter"):
        state.bench_media_ip_limiter = ConnectRateLimiter(sst.MEDIA_CONNECTS_PER_IP)
    allowed: bool = state.bench_media_ip_limiter.allow(ws.client.host if ws.client else "unknown")
    return allowed


async def robot_stream_socket(ws: WebSocket, session_id: UUID, stream_id: UUID) -> None:
    """R5. Past `MEDIA_SOCKETS_TOTAL`: 4429 before accept. A host past its connect rate is held
    in one of `LMS_LIMITED_MAX` slots of its own (never the shared total; all held: 4429 before
    accept) and refused 4429 once its caller is known (so `rate_limit.exceeded` names them)."""
    state, limited = ws.app.state, not _lms_admitted(ws)
    held, cap = (_LMS_LIMITED, LMS_LIMITED_MAX) if limited else ("bench_media_count", 0)
    full = getattr(state, held) >= (cap or sst.MEDIA_SOCKETS_TOTAL)
    if full or state.bench_media_count >= sst.MEDIA_SOCKETS_TOTAL:
        logger.info(_LMS_CLOSED, session_id, stream_id, 4429, "socket limit", 0, 0)
        await ws.close(4429)
        return
    setattr(state, held, getattr(state, held) + 1)
    socket = _LmsSocket(ws, session_id, stream_id)
    try:
        await socket.serve(limited)
    finally:
        setattr(state, held, getattr(state, held) - 1)
        socket.release()
