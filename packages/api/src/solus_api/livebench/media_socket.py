"""SOLUSDEV-330 P5-15: the media socket, one camera stream of a `local_media` session (P5 spec
1.2, 1.10; docs/api/bench-sessions.md section 15.3).

Only the session's owner sends: measures to the session's pump, access units to a run's video
sink while one records it. Every frame is untrusted, bounded (`session_stream_types`, `sst`) and
a malformed one closes this socket alone, logged once (never a payload); nothing raises past it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import jwt
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.bridge.service import ConnectRateLimiter
from solus_api.core.errors import APIError
from solus_api.core.security import decode_token
from solus_api.deps import get_project_context, require_role
from solus_api.graph.codec import PacketDecodeError, from_wire
from solus_api.graph.packet import TelemetryPacket
from solus_api.hardware.device_watch import watcher_wanted
from solus_api.livebench import session_stream_types as sst
from solus_api.livebench.bench_subjects import session_hidden
from solus_api.livebench.local_media import LOCAL_MEDIA, SESSION_ENDED, LocalMediaConnection
from solus_api.livebench.looks.look_types import STILL_FRAME_VERSION
from solus_api.livebench.looks.still_broker import still_broker_of
from solus_api.livebench.looks.still_port import StillFrameError, StillPort
from solus_api.livebench.media_units import AccessUnit, UnitError, VideoSink, parse_unit
from solus_api.livebench.session_streams import StreamRefusedError
from solus_api.livebench.sessions import BenchSessionOut, SessionNotFoundError
from solus_api.models import Role, User, utcnow
from solus_api.services.events import emit_event

logger = logging.getLogger(__name__)

media_router = APIRouter()

#: the closes that refuse the socket's input (`bench.stream_refused`, once a socket)
_MS_REFUSING: Final = frozenset({4400, 4409, 4413, 4422, 4429})
_MS_TEXT: Final[TypeAdapter[sst.MediaPackets | sst.MediaGap | sst.MediaStillsSent]] = TypeAdapter(
    sst.MediaText
)
_MS_US: Final = 1_000_000
_MS_STILL: Final = bytes([STILL_FRAME_VERSION])  # SOLUSDEV-330 P7: a still's first byte
_MS_CLOSED: Final = "media socket closed: session=%s stream=%s code=%d reason=%s"
_MS_EVENT_FAILED: Final = "media socket event failed: session=%s event=%s error=%s"
_MS_CLOSE_FAILED: Final = "media socket sink close failed: session=%s stream=%s error=%s"


class _MsCloseError(Exception):
    """Close the socket with `code`; `reason` is fixed words for the one log line."""

    def __init__(self, code: int, reason: str) -> None:
        super().__init__(reason)
        self.code, self.reason = code, reason


@dataclass(frozen=True, slots=True)
class _MsCaller:
    user_id: UUID
    team_id: UUID
    project_id: UUID
    expires: float  # the token's expiry, epoch seconds


def _ms_expiry(token: str) -> float:
    """The token's expiry, already verified centrally; a missing or odd one is 4401."""
    raw = jwt.decode(token, options={"verify_signature": False}).get("exp")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        raise _MsCloseError(4401, "token has no expiry")
    return float(raw)


def _ms_record(state: Any, project_id: UUID, session_id: UUID) -> BenchSessionOut:
    try:
        record: BenchSessionOut = state.bench_sessions.get(project_id, session_id)
    except SessionNotFoundError:
        raise _MsCloseError(4404, "unknown session") from None
    return record


def _ms_live(state: Any, record: BenchSessionOut) -> None:
    """A live `local_media` session (4409) on a local API with the media registry (4404)."""
    if record.provider != LOCAL_MEDIA or record.status != "active":
        raise _MsCloseError(4409, "not a live camera session")
    local = watcher_wanted(state.settings.app_env, getattr(state, "bench_local", None))
    if not local or getattr(state, "bench_media", None) is None:
        raise _MsCloseError(4404, "no local api")


async def _ms_checked(
    db: AsyncSession, state: Any, auth: sst.MediaAuthenticate, session_id: UUID, user: User
) -> UUID:
    """Project, session, hidden (4404: no owner exemption), role, owner (4403): the team."""
    try:
        ctx = await get_project_context(auth.project_id, user, db)
    except APIError:
        raise _MsCloseError(4404, "unknown project") from None
    record = _ms_record(state, auth.project_id, session_id)
    if await session_hidden(db, auth.project_id, user.id, record, None):
        raise _MsCloseError(4404, "hidden session")
    try:
        require_role(ctx, Role.MEMBER)
    except APIError:
        raise _MsCloseError(4403, "role") from None
    if state.bench_sessions.owner_of(auth.project_id, session_id) != user.id:
        raise _MsCloseError(4403, "not the owner")
    _ms_live(state, record)
    return ctx.team.id


async def _ms_authorize(state: Any, auth: sst.MediaAuthenticate, session_id: UUID) -> _MsCaller:
    """Step 2 of the socket, at connect and at every re-authorisation."""
    try:
        claims = decode_token(auth.token, state.settings, state.jwks_client)
    except (APIError, ValueError, OverflowError, TypeError):
        raise _MsCloseError(4401, "token refused") from None
    async with state.sessionmaker() as db:
        user = await db.scalar(select(User).where(User.supabase_user_id == claims.sub))
        if user is None:
            raise _MsCloseError(4401, "unknown user")
        team_id = await _ms_checked(db, state, auth, session_id, user)
        user_id = user.id
    return _MsCaller(user_id, team_id, auth.project_id, _ms_expiry(auth.token))


def _ms_packet(wire: dict[str, Any], device_id: str, now_us: int) -> TelemetryPacket:
    """A packet that decodes, of the stream's device, within the clock window (each 4400)."""
    try:
        packet = from_wire(wire)
    except PacketDecodeError:
        raise _MsCloseError(4400, "a packet does not decode") from None
    if packet.device_id != device_id:
        raise _MsCloseError(4400, "a packet of another device")
    _ms_in_window(int(packet.timestamp.timestamp() * _MS_US), now_us, "a packet")
    return packet


def _ms_in_window(at_us: int, now_us: int, what: str) -> None:
    behind = sst.MEDIA_CLOCK_BEHIND_SECONDS * _MS_US
    if not now_us - behind <= at_us <= now_us + sst.MEDIA_CLOCK_AHEAD_SECONDS * _MS_US:
        raise _MsCloseError(4400, f"{what} outside the clock window")


async def _ms_emit(maker: Any, caller: _MsCaller, kind: str, payload: dict[str, Any]) -> None:
    """One data event for the socket's user, in its own transaction (ids, words, counts)."""
    async with maker() as db:
        user = await db.get(User, caller.user_id)
        if user is None:
            return
        team, project = caller.team_id, caller.project_id
        emit_event(
            db, user=user, event_type=kind, team_id=team, project_id=project, payload=payload
        )
        await db.commit()


class _MsSocket:
    """One media socket: its caller, its stream row, its sink and its rates."""

    def __init__(self, ws: WebSocket, session_id: UUID) -> None:
        self.ws, self.session_id, self.state = ws, session_id, ws.app.state
        self.auth: sst.MediaAuthenticate | None = None
        self.caller: _MsCaller | None = None
        self.conn: LocalMediaConnection | None = None
        self.row: sst.SessionStreamOut | None = None
        self.sink: VideoSink | None = None
        self.taking = True  # False on a direct turn until the first key unit after `record on`
        self.on_sent = True  # False on a direct turn while its `record on` is being sent
        self.closing: frozenset[asyncio.Task[None]] = frozenset()  # old sinks' closes in flight
        self.off_at = time.monotonic()  # the last `record off` (or `opened` with record false)
        self.last_us, self.counted, self.next_auth = 0, False, 0.0
        self.texts: deque[float] = deque()
        self.binary: deque[tuple[int, int]] = deque()  # (bucket index, bytes)
        self.binary_bytes = 0
        self.port: StillPort | None = None  # SOLUSDEV-330 P7: when `open` said `stills`
        self.sending = asyncio.Lock()  # the port's sends and the poll's never interleave
        self.ending: asyncio.Future[None] | None = None  # `request_close`'s, made in `_run`

    async def _receive(self) -> str | bytes:
        message = await self.ws.receive()
        if message["type"] == "websocket.disconnect":  # no code: 1005, never the app's 1000
            raise WebSocketDisconnect(message.get("code", 1005))
        if message.get("text") is not None:
            return str(message["text"])
        return bytes(message.get("bytes") or b"")

    async def _first_text(self, bound: int, what: str, timeout_code: int) -> str:
        """The next frame, which must be text within its bound and in time."""
        try:
            frame = await asyncio.wait_for(self._receive(), sst.MEDIA_AUTH_TIMEOUT_SECONDS)
        except TimeoutError:
            raise _MsCloseError(timeout_code, f"no {what} frame in time") from None
        if not isinstance(frame, str):
            raise _MsCloseError(4400, f"a binary {what} frame")
        if len(frame.encode()) > bound:
            raise _MsCloseError(4413, f"{what} frame over its bound")
        return frame

    async def _send(self, payload: dict[str, Any]) -> None:
        text = json.dumps(payload)
        async with self.sending:  # whole frames, one at a time (the port's and the poll's)
            try:
                await asyncio.wait_for(self.ws.send_text(text), sst.MEDIA_SEND_TIMEOUT_SECONDS)
            except TimeoutError:
                raise _MsCloseError(1013, "a send timed out") from None

    async def _authenticate(self) -> None:
        raw = await self._first_text(sst.MEDIA_AUTH_MAX_BYTES, "authenticate", 4401)
        try:
            self.auth = sst.MediaAuthenticate.model_validate_json(raw)
        except ValidationError:
            raise _MsCloseError(4400, "malformed authenticate") from None
        self.caller = await _ms_authorize(self.state, self.auth, self.session_id)
        self.next_auth = time.monotonic() + sst.MEDIA_REAUTHORIZE_SECONDS
        users: dict[UUID, int] = self.state.bench_media_users
        if users.get(self.caller.user_id, 0) >= sst.MEDIA_SOCKETS_PER_USER:
            raise _MsCloseError(4429, "too many sockets of the user")
        users[self.caller.user_id] = users.get(self.caller.user_id, 0) + 1
        self.counted = True

    def uncount(self) -> None:
        users: dict[UUID, int] = self.state.bench_media_users
        if self.counted and self.caller is not None:
            users[self.caller.user_id] -= 1
            if not users[self.caller.user_id]:
                del users[self.caller.user_id]

    def _reserve(self, asked: sst.MediaOpen) -> tuple[LocalMediaConnection, sst.SessionStreamOut]:
        """The row, reserved with no await between the check and the insert (4422)."""
        assert self.caller is not None
        record = _ms_record(self.state, self.caller.project_id, self.session_id)
        conn = self.state.bench_media.get(self.caller.project_id, self.session_id)
        if conn is None:
            raise _MsCloseError(1000, "session ended")
        if record.subject is None or asked.part_id not in record.subject.part_ids:
            raise _MsCloseError(4422, "part not in the session")
        try:
            return conn, conn.open_stream(asked, utcnow())
        except StreamRefusedError as refused:
            code = 1000 if refused.reason == SESSION_ENDED else 4422
            raise _MsCloseError(code, refused.reason) from None

    async def _open(self) -> None:
        raw = await self._first_text(sst.MEDIA_OPEN_MAX_BYTES, "open", 4400)
        try:
            asked = sst.MediaOpen.model_validate_json(raw)
        except ValidationError:
            raise _MsCloseError(4400, "malformed open") from None
        self.conn, row = self._reserve(asked)
        self.row = row  # before the sink is asked for: it is the row's
        sink = self._video_sink()
        if sink is not None:
            self.conn.adopt_sink(row.stream_id, sink)
            self.sink = sink
        self.off_at = time.monotonic()
        ids = {"stream_id": str(row.stream_id), "device_id": row.device_id}
        await self._send({"type": "opened", **ids, "record": sink is not None})
        if asked.stills:
            self._open_port(row.part_id)
        opened = {"session_id": str(self.session_id), "stream_id": str(row.stream_id)}
        await self._emit("bench.stream_opened", {**opened, "kind": row.kind, "codec": row.codec})

    def _open_port(self, part_id: UUID) -> None:
        """The still port, registered after `opened`: the socket's own sends and close."""
        assert self.caller is not None
        self.port = StillPort(
            user_id=self.caller.user_id,
            project_id=self.caller.project_id,
            session_id=self.session_id,
            part_id=part_id,
            send=self._send,
            close=self.request_close,
        )
        still_broker_of(self.state).register(self.port)

    def _drop_port(self) -> None:
        """First when the socket finishes: no look reaches it, a waiting request answers ()."""
        port, self.port = self.port, None
        if port is not None:
            still_broker_of(self.state).unregister(port)
            port.close()

    def request_close(self, code: int, reason: str) -> None:
        """A close asked from another task (the port's), ended in the socket's own `_run`."""
        if self.ending is not None and not self.ending.done():
            self.ending.set_exception(_MsCloseError(code, reason))

    async def _read_loop(self) -> None:
        while True:
            frame = await self._receive()
            if isinstance(frame, str):
                self._on_text(frame)
            else:
                self._on_binary(frame)

    def _on_text(self, frame: str) -> None:
        if len(frame.encode()) > sst.MEDIA_TEXT_MAX_BYTES:
            raise _MsCloseError(4413, "text frame over its bound")
        now = time.monotonic()
        while self.texts and now - self.texts[0] >= 1.0:
            self.texts.popleft()
        if len(self.texts) >= sst.MEDIA_TEXT_PER_SECOND:
            raise _MsCloseError(4429, "text frames over their rate")
        self.texts.append(now)
        try:
            message = _MS_TEXT.validate_json(frame)
        except ValidationError:
            raise _MsCloseError(4400, "malformed text frame") from None
        if isinstance(message, sst.MediaStillsSent):
            if self.port is not None:  # with no port, ignored
                self.port.done(message)
            return
        if isinstance(message, sst.MediaGap):
            if self.sink is not None and self.taking:  # never the old encoder's, on a turn
                self.sink.gap(message.from_us, message.to_us, message.count)
            return
        assert self.conn is not None and self.row is not None
        now_us = time.time_ns() // 1000
        self.conn.feed([_ms_packet(wire, self.row.device_id, now_us) for wire in message.packets])

    def _rate_bytes(self, size: int) -> None:
        """Bytes over the window in fixed buckets (`(index, bytes)`): bounded in count whatever
        the number of frames; a bucket leaves only once all of it is past the window."""
        window, span = sst.MEDIA_RATE_WINDOW_SECONDS, sst.MEDIA_RATE_BUCKET_SECONDS
        bucket, kept = math.floor(time.monotonic() / span), round(window / span)
        while self.binary and bucket - self.binary[0][0] > kept:
            self.binary_bytes -= self.binary.popleft()[1]
        if self.binary_bytes + size > sst.MEDIA_BYTES_PER_SECOND * window:
            raise _MsCloseError(4429, "bytes over their rate")
        if self.binary and self.binary[-1][0] == bucket:
            self.binary[-1] = (bucket, self.binary[-1][1] + size)
        else:
            self.binary.append((bucket, size))
        self.binary_bytes += size

    def _on_binary(self, frame: bytes) -> None:
        if len(frame) > sst.MEDIA_UNIT_MAX_BYTES:
            raise _MsCloseError(4413, "binary frame over its bound")
        self._rate_bytes(len(frame))
        if self.port is not None and frame[:1] == _MS_STILL:  # no port: `parse_unit`'s 4400
            self._still(self.port, frame)  # `frame[:1]`, never `frame[0]`: b"" is parse_unit's
            return
        try:
            unit = parse_unit(frame)
        except UnitError as error:
            raise _MsCloseError(4400, error.reason) from None
        if unit.capture_us < self.last_us:
            raise _MsCloseError(4400, "a unit goes back in time")
        _ms_in_window(unit.capture_us, time.time_ns() // 1000, "a unit")
        self.last_us = unit.capture_us
        self._take(unit)

    def _still(self, port: StillPort, frame: bytes) -> None:
        """A version-2 frame to the port (its checks); never the sink, never `last_us`."""
        try:
            port.take(frame)
        except StillFrameError as refused:
            raise _MsCloseError(refused.code, refused.reason) from None

    def _take(self, unit: AccessUnit) -> None:
        """To the open sink (the row grows by what it took); else, and on a direct turn until
        the first key unit after its `record on` went out (even past the grace), dropped, 4409
        past the grace. An old encoder's key still in flight then cannot be told apart."""
        if self.sink is not None and self.on_sent and unit.key:
            self.taking = True  # the new encoder starts with a key unit
        if self.sink is None or not self.taking:
            if time.monotonic() - self.off_at > sst.MEDIA_RECORD_OFF_GRACE_SECONDS:
                raise _MsCloseError(4409, "video while not recording")
            return
        if self.sink.put(unit) and self.conn is not None and self.row is not None:
            self.conn.streams.add(self.row.stream_id, units=1, bytes=len(unit.payload))

    def _video_sink(self) -> VideoSink | None:
        captures = getattr(self.state, "bench_runs", None)
        if captures is None or self.row is None:
            return None
        sink: VideoSink | None = captures.video_sink(self.session_id, self.row)
        return sink

    async def _poll_loop(self) -> None:
        while True:
            await asyncio.sleep(sst.MEDIA_POLL_SECONDS)
            if self.conn is None or self.conn.closed:
                raise _MsCloseError(1000, "session ended")
            await self._reauthorize_when_due()
            await self._follow_recording()

    async def _reauthorize_when_due(self) -> None:
        assert self.caller is not None and self.auth is not None
        if time.time() >= self.caller.expires:
            raise _MsCloseError(4401, "token expired")
        if time.monotonic() < self.next_auth:
            return
        try:
            self.caller = await _ms_authorize(self.state, self.auth, self.session_id)
        except _MsCloseError as close:
            if close.code == 4409 and self._session_ended():  # its stop has not closed us yet
                raise _MsCloseError(1000, "session ended") from None
            raise
        self.next_auth = time.monotonic() + sst.MEDIA_REAUTHORIZE_SECONDS

    def _session_ended(self) -> bool:
        """This socket's `local_media` session reads ended (another provider never does)."""
        assert self.caller is not None
        record = _ms_record(self.state, self.caller.project_id, self.session_id)
        return record.provider == LOCAL_MEDIA and record.status == "ended"

    async def _follow_recording(self) -> None:
        """The old sink dropped (`record off`), then the new one adopted (`record on`): a direct
        turn from one run's sink to the next is an off followed by an on, in one poll; the new
        sink takes units and gaps only from the first key unit read after `record on` went out
        (the old encoder's are in flight; an old key among them cannot be told apart)."""
        assert self.conn is not None and self.row is not None
        sink, old = self._video_sink(), self.sink
        if sink is old:
            return
        self.sink = None
        if old is not None:
            await self._drop_sink(old)
        if sink is not None:
            self.conn.adopt_sink(self.row.stream_id, sink)
            self.sink, self.taking, self.on_sent = sink, old is None, old is None
            await self._send({"type": "record", "on": True})
            self.on_sent = True

    async def _drop_sink(self, old: VideoSink) -> None:
        """`record off` sent first, the grace counted from that send; then, even after a failed
        send, the old sink released and its close started in the background: the poll never
        waits for its uploads (`serve` does, last)."""
        try:
            self.off_at = time.monotonic()  # units in flight during the send
            await self._send({"type": "record", "on": False})
            self.off_at = time.monotonic()
        finally:
            self._close_later(old)

    def _close_later(self, old: VideoSink) -> None:
        assert self.conn is not None and self.row is not None
        self.conn.release_sink(self.row.stream_id)
        task = asyncio.ensure_future(old.close())
        self.closing = self.closing | {task}
        task.add_done_callback(self._close_done)

    def _close_done(self, task: asyncio.Task[None]) -> None:
        """A close that ended leaves the set; one that failed is logged once, with the ids."""
        self.closing = self.closing - {task}
        error = None if task.cancelled() else task.exception()
        if error is not None:
            stream = self.row.stream_id if self.row is not None else None
            logger.warning(_MS_CLOSE_FAILED, self.session_id, stream, type(error).__name__)

    async def serve(self) -> None:
        code, reason, open_ = 1000, "closed", True
        try:
            await self.ws.accept()
            await self._run()
        except _MsCloseError as close:
            code, reason = close.code, close.reason
        except WebSocketDisconnect as gone:
            code, reason, open_ = gone.code, "disconnected", False
        except asyncio.CancelledError:
            code, reason, open_ = 1001, "cancelled", False
        except Exception as exc:
            code, reason = 1011, type(exc).__name__
            logger.warning("media socket failed: session=%s error=%s", self.session_id, reason)
        with contextlib.suppress(asyncio.CancelledError):
            await self._finish(code, open_)
        stream = self.row.stream_id if self.row is not None else None
        logger.info(_MS_CLOSED, self.session_id, stream, code, reason)
        if open_:
            await self._close_ws(code)
        if self.closing:  # last, shielded: a cancelled end cancels no upload
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(asyncio.gather(*self.closing, return_exceptions=True))

    async def _close_ws(self, code: int) -> None:
        with contextlib.suppress(Exception, asyncio.CancelledError):
            await self.ws.close(code)

    async def _run(self) -> None:
        self.ending = asyncio.get_running_loop().create_future()  # before the port can exist
        await self._authenticate()
        await self._open()
        reading, polling = self._read_loop(), self._poll_loop()
        tasks = [asyncio.create_task(reading), asyncio.create_task(polling), self.ending]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _finish(self, code: int, open_: bool) -> None:
        """At once, whatever an upload takes: the adopted sink released and its close started
        (`serve` waits for it last), the row ended (its units and bytes are final: they grow
        only in `_take`), the part at rest on the app's own 1000, then the events emitted."""
        self._drop_port()
        refusing = open_ and code in _MS_REFUSING
        # the server's own 1000 is always the session ending, even before its stop ended the row
        reason: sst.StreamEndReason = "session_ended" if open_ and code == 1000 else "closed"
        sink, self.sink = self.sink, None
        if sink is not None:
            self._close_later(sink)
        if self.conn is not None and self.row is not None:
            stream_id = self.row.stream_id
            self.conn.streams.end(stream_id, "refused" if refusing else reason, utcnow())
            if not open_ and code == 1000:  # the app ended it on purpose (4000: the capture ended)
                self._rest_part()
            row = next((r for r in self.conn.streams.rows() if r.stream_id == stream_id), self.row)
            ended = {"reason": row.end_reason, "units": row.units, "bytes": row.bytes}
            await self._emit("bench.stream_ended", {"stream_id": str(stream_id), **ended})
        if refusing:
            await self._emit("bench.stream_refused", {"code": code})

    def _rest_part(self) -> None:
        """The part at rest once the packets this stream sent went through the session's pump
        (a packet still queued would note it live again): no rule judges it until a packet of
        it comes again; it stays in the session's subject. Never raises (the connection's)."""
        if self.conn is None or self.row is None or self.caller is None:
            return  # no open stream (the row is opened only after authenticating)
        manager, project, part = self.state.bench_sessions, self.caller.project_id, self.row.part_id
        self.conn.after_queued(part, lambda: manager.rest_part(project, self.session_id, part))

    async def _emit(self, kind: str, payload: dict[str, Any]) -> None:
        """A data event naming the session, for the authenticated caller only; never raises."""
        if self.caller is None:
            return
        try:
            body = {"session_id": str(self.session_id), **payload}
            await _ms_emit(self.state.sessionmaker, self.caller, kind, body)
        except Exception as exc:
            logger.warning(_MS_EVENT_FAILED, self.session_id, kind, type(exc).__name__)


def _ms_admitted(ws: WebSocket) -> bool:
    """Step 1, before `accept`, on counters of its own (never the bench stream's)."""
    state = ws.app.state
    for name, value in {"bench_media_count": 0, "bench_media_users": {}}.items():
        if not hasattr(state, name):
            setattr(state, name, value)
    if not hasattr(state, "bench_media_ip_limiter"):
        state.bench_media_ip_limiter = ConnectRateLimiter(sst.MEDIA_CONNECTS_PER_IP)
    host = ws.client.host if ws.client is not None else "unknown"
    allowed: bool = state.bench_media_ip_limiter.allow(host)
    return allowed and state.bench_media_count < sst.MEDIA_SOCKETS_TOTAL


@media_router.websocket("/ws/v1/bench/sessions/{session_id}/media")
async def bench_media_socket(ws: WebSocket, session_id: UUID) -> None:
    state = ws.app.state
    if not _ms_admitted(ws):
        logger.info(_MS_CLOSED, session_id, None, 4429, "connect limit")
        await ws.close(4429)
        return
    state.bench_media_count += 1
    socket = _MsSocket(ws, session_id)
    try:
        await socket.serve()
    finally:
        state.bench_media_count -= 1
        socket.uncount()
