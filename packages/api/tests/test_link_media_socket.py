"""SOLUSDEV-330 P10-15 (P10 spec 1.13 R5, K17): the downstream stream socket,
`WS /ws/v1/bench/sessions/{session_id}/streams/{stream_id}`, one robot computer's video, scan or
point stream from the server to the app.

The first frame is `MediaAuthenticate` within its time and byte bounds; then the server sends
binary frames only: video `pack_unit`'s (from the first key unit), a scan `1 ‖ body`, a point
cloud `2 ‖ body`. Any frame from the client after authentication closes 4400. The send queue is
bounded: past 2 MiB it drops to the next key unit. The caps are the media socket's own app-state
counters. Who may open it is `test_link_media_socket_access.py`.

The robot's link is a double holding the session's stream rows (`TlmsLink`); the app, the
database and the portal are the media socket's rig (`test_media_socket.tms`). No robot, no ssh,
no model call: units are synthetic.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Literal

import anyio
import pytest
from conftest import BOB, bearer
from solus_api.bridge.service import ConnectRateLimiter
from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.livebench.media_units import AccessUnit, pack_unit
from solus_api.livebench.robot_link import link_media_socket as lms
from solus_api.livebench.robot_link.link_connection import LinkStreamUnit
from solus_api.livebench.robot_link.link_events import LinkTakers
from solus_api.livebench.session_stream_types import (
    MEDIA_CONNECTS_PER_IP,
    MEDIA_SOCKETS_TOTAL,
    MEDIA_UNIT_MAX_BYTES,
    SessionStreamOut,
    StreamClockOut,
    StreamKind,
)
from solus_api.livebench.sessions import SessionManager
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect
from test_bench_router import TapConn
from test_media_socket import _TMS_KEY_PAYLOAD, TmsRig, tms_closed
from test_media_socket import tms as tms
from test_media_units import _TMU_SLICE

_TLMS_WAIT = 5.0
_TLMS_BOUNDS = "solus_api.livebench.session_stream_types"
_TLMS_BOB = bearer(**BOB, expires_in=86_400)
_TLMS_CODECS: dict[StreamKind, str] = {"video": "avc1.42E01F", "scan": "lidar", "points": "lidar"}
_TLMS_KINDS: tuple[StreamKind, ...] = ("video", "scan", "points")
_TlmsLidar = Literal["scan", "points"]
_TLMS_LIDAR: tuple[tuple[_TlmsLidar, bytes], ...] = (("scan", b"\x01"), ("points", b"\x02"))


def tlms_row(
    part_id: uuid.UUID, device_id: str, kind: StreamKind = "video", codec: str | None = None
) -> SessionStreamOut:
    """One robot computer's live stream row of `part_id`, as `RobotLinkStreams` makes it."""
    return SessionStreamOut(
        stream_id=uuid.uuid4(),
        part_id=part_id,
        device_id=device_id,
        kind=kind,
        codec=codec or _TLMS_CODECS[kind],
        clock=StreamClockOut(basis="wall", stamped_by="device"),
        producer="robot-computer",
        status="live",
        started_at=datetime.now(UTC),
        brain_id=uuid.uuid4(),
        encoder="x264" if kind == "video" else None,
    )


class TlmsLink(TapConn):
    """A robot link as the socket reads it: `robot_link`, the stream rows, `subscribe_stream`."""

    robot_link = True

    def __init__(self, rows: list[SessionStreamOut]) -> None:
        super().__init__()
        self._rows = rows
        self.streams = self  # `streams.rows()`, as `RobotLinkStreams`
        self.takers: dict[uuid.UUID, list[Callable[[LinkStreamUnit], object]]] = {}
        self.caps, self.people = LinkTakers(), list[tuple[uuid.UUID | None, bool]]()

    def rows(self) -> list[SessionStreamOut]:
        return list(self._rows)

    def subscribe_stream(
        self, stream_id: uuid.UUID, taker: Callable[[LinkStreamUnit], object], *,
        person: uuid.UUID | None = None, owner: bool = False,
    ) -> Callable[[], None]:  # fmt: skip
        """As `RobotLinkConnection`'s: the link's own caps (`LinkTakers`), the callers noted."""
        if stream_id not in {row.stream_id for row in self._rows}:
            raise KeyError("no such stream")
        release = self.caps.add(stream_id, taker, person, owner)
        self.people.append((person, owner))
        self.takers[stream_id] = [*self.takers.get(stream_id, []), taker]

        def unsubscribe() -> None:
            release()
            self.takers[stream_id] = [t for t in self.takers[stream_id] if t is not taker]

        return unsubscribe

    def publish(self, unit: LinkStreamUnit) -> None:
        for taker in tuple(self.takers.get(unit.stream_id, ())):
            taker(unit)

    def end(self, stream_id: uuid.UUID) -> None:
        ended = {"status": "ended", "ended_at": datetime.now(UTC), "end_reason": "session_ended"}
        self._rows = [
            row.model_copy(update=ended) if row.stream_id == stream_id else row
            for row in self._rows
        ]


@dataclass
class TlmsRobot:
    """Alice's robot session over a `TlmsLink`, on the media socket's rig."""

    tms: TmsRig
    link: TlmsLink
    session_id: uuid.UUID

    def row(self, kind: StreamKind = "video") -> SessionStreamOut:
        return next(row for row in self.link.rows() if row.kind == kind)

    @contextlib.contextmanager
    def socket(
        self, stream_id: uuid.UUID | None = None, session_id: uuid.UUID | None = None
    ) -> Iterator[WebSocketTestSession]:
        stream = stream_id or self.row().stream_id
        path = f"/ws/v1/bench/sessions/{session_id or self.session_id}/streams/{stream}"
        with self.tms.client.websocket_connect(path) as ws:
            yield ws

    def takers(self, stream_id: uuid.UUID | None = None) -> int:
        return len(self.link.takers.get(stream_id or self.row().stream_id, []))

    def watch(
        self, ws: WebSocketTestSession, headers: dict[str, str] | None = None, **kw: Any
    ) -> None:
        """Authenticate and wait until the socket took the stream."""
        stream = kw.pop("stream_id", None) or self.row().stream_id
        self.tms.auth(ws, headers, **kw)
        self.tms.until(lambda: self.takers(stream) == 1, "the socket subscribed")

    def publish(self, unit: LinkStreamUnit) -> None:
        self.tms.portal.call(self.link.publish, unit)


def tlms_start(tms: TmsRig, *rows: SessionStreamOut, root: uuid.UUID | None = None) -> TlmsRobot:
    """Alice's real session on `root` (the camera) whose link holds `rows` (else one video row,
    one scan row and one point row of the camera)."""
    held = list(rows) or [tlms_row(tms.camera, tms.key, kind) for kind in _TLMS_KINDS]
    link = TlmsLink(held)

    async def start() -> uuid.UUID:
        manager: SessionManager = tms.app.state.bench_sessions

        async def open_conn() -> TlmsLink:
            return link

        record = await manager.start(
            tms.project_id, mode="real", provider="robot", label="robot", open_conn=open_conn,
            robot_entity_id=root or tms.camera, owner_user_id=tms.team.alice_id, evaluate=False,
        )  # fmt: skip
        return record.id

    return TlmsRobot(tms, link, tms.call(start))


def tlms_next(ws: WebSocketTestSession, timeout: float = _TLMS_WAIT) -> bytes | str | int:
    """The socket's next message: a binary frame, a text frame, or the close code once closed.
    Raises `TimeoutError` when nothing comes within `timeout` seconds."""

    async def receive() -> Any:
        with anyio.fail_after(timeout):
            return await ws._send_rx.receive()

    message = ws.portal.call(receive)
    if message["type"] == "websocket.close":
        return int(message.get("code", 1000))
    if message.get("bytes") is not None:
        return bytes(message["bytes"])
    return str(message.get("text"))


def tlms_closed(ws: WebSocketTestSession, timeout: float = _TLMS_WAIT) -> int:
    """The close code the socket ends with; every frame before it is skipped."""
    while not isinstance(message := tlms_next(ws, timeout), int):
        pass
    return message


def tlms_unit(
    row: SessionStreamOut, *, key: bool = True, payload: bytes | None = None, at_us: int = 0
) -> LinkStreamUnit:
    kind = row.kind
    body = payload if payload is not None else (_TMS_KEY_PAYLOAD if key else _TMU_SLICE)
    return LinkStreamUnit(row.stream_id, kind, key, at_us or time.time_ns() // 1000, body)


def _tlms_frame(unit: LinkStreamUnit) -> bytes:
    return pack_unit(AccessUnit(unit.key, unit.producer_us, unit.payload, ()))


@pytest.fixture
def tlms(tms: TmsRig) -> TlmsRobot:
    return tlms_start(tms)


# ------------------------------------------------------------------------------- the first frame


def test_no_first_frame_within_the_timeout_closes_4401(
    tlms: TlmsRobot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{_TLMS_BOUNDS}.MEDIA_AUTH_TIMEOUT_SECONDS", 0.05)

    with tlms.socket() as ws:
        assert tlms_next(ws) == 4401

    tlms.tms.until(lambda: not tlms.tms.app.state.bench_media_count, "the count down")


def test_an_auth_frame_over_its_bound_closes_4413(tlms: TlmsRobot) -> None:
    with tlms.socket() as ws:
        ws.send_text("x" * 9217)
        assert tlms_next(ws) == 4413


@pytest.mark.parametrize("first", ["binary", "malformed", "extra key"])
def test_a_binary_or_malformed_first_frame_closes_4400(tlms: TlmsRobot, first: str) -> None:
    body = {"type": "authenticate", "token": "t", "project_id": str(tlms.tms.project_id)}
    with tlms.socket() as ws:
        if first == "binary":
            ws.send_bytes(b"\x01\x00")
        else:
            ws.send_json({**body, "extra": 1} if first == "extra key" else {"type": "hello"})
        assert tlms_next(ws) == 4400
    assert tlms.takers() == 0


# ------------------------------------------------------------------------------- the frames


def test_video_frames_are_pack_units_from_the_first_key_unit(tlms: TlmsRobot) -> None:
    row = tlms.row("video")
    delta, key, after = tlms_unit(row, key=False), tlms_unit(row), tlms_unit(row, key=False)

    with tlms.socket() as ws:
        tlms.watch(ws)
        tlms.publish(delta)  # before any key unit: a decoder could not start on it
        tlms.publish(key)
        tlms.publish(after)

        assert tlms_next(ws) == _tlms_frame(key)
        assert tlms_next(ws) == _tlms_frame(after)


def test_a_vp8_key_unit_carries_its_key_flag(tms: TmsRig) -> None:
    robot = tlms_start(tms, tlms_row(tms.camera, tms.key, "video", "vp8"))
    unit = tlms_unit(robot.row(), payload=b"\x10\x02\x00\x9d\x01\x2a\x80\x02\xe0\x01")

    with robot.socket() as ws:
        robot.watch(ws)
        robot.publish(unit)
        frame = tlms_next(ws)

    assert isinstance(frame, bytes) and frame == _tlms_frame(unit)
    assert frame[:2] == b"\x01\x01"  # version 1, the key flag


def test_scan_and_points_frames_are_their_kind_byte_and_body(tlms: TlmsRobot) -> None:
    for kind, byte in _TLMS_LIDAR:
        row = tlms.row(kind)
        body = bytes(range(40))
        with tlms.socket(row.stream_id) as ws:
            tlms.watch(ws, stream_id=row.stream_id)
            tlms.publish(LinkStreamUnit(row.stream_id, kind, True, 123, body))
            assert tlms_next(ws) == byte + body


def test_a_still_is_never_sent_down_the_stream(tlms: TlmsRobot) -> None:
    row = tlms.row("video")
    still = LinkStreamUnit(row.stream_id, "still", False, 1, b"\xff\xd8" + bytes(30))
    key = tlms_unit(row)

    with tlms.socket() as ws:
        tlms.watch(ws)
        tlms.publish(still)
        tlms.publish(key)
        assert tlms_next(ws) == _tlms_frame(key)  # the still was dropped, never sent


@pytest.mark.parametrize("case", ["too large", "before the epoch", "past a safe integer"])
def test_a_unit_too_large_or_out_of_time_makes_no_frame(case: str) -> None:
    stream = uuid.uuid4()
    big = bytes(MEDIA_UNIT_MAX_BYTES - 9)  # with the 10-byte header: one byte over
    unit = {
        "too large": LinkStreamUnit(stream, "video", True, 1, big),
        "before the epoch": LinkStreamUnit(stream, "video", True, -1, _TMS_KEY_PAYLOAD),
        "past a safe integer": LinkStreamUnit(stream, "video", True, MAX_SAFE_INT + 1, b"x"),
    }[case]

    assert lms.link_stream_frame(unit) is None
    fits, over = bytes(MEDIA_UNIT_MAX_BYTES - 1), bytes(MEDIA_UNIT_MAX_BYTES)  # and the kind byte
    assert lms.link_stream_frame(LinkStreamUnit(stream, "scan", True, 1, fits)) == b"\x01" + fits
    assert lms.link_stream_frame(LinkStreamUnit(stream, "points", True, 1, over)) is None


@pytest.mark.parametrize("sent", ["text", "binary"])
def test_any_client_frame_after_authentication_closes_4400(tlms: TlmsRobot, sent: str) -> None:
    with tlms.socket() as ws:
        tlms.watch(ws)
        ws.send_text("{}") if sent == "text" else ws.send_bytes(b"\x01")
        assert tlms_next(ws) == 4400

    tlms.tms.until(lambda: tlms.takers() == 0, "the taker removed")
    tlms.tms.until(lambda: not tlms.tms.app.state.bench_media_users, "the user's count down")


def test_stopping_the_session_closes_1000_and_unsubscribes(tlms: TlmsRobot) -> None:
    with tlms.socket() as ws:
        tlms.watch(ws)
        tlms.tms.stop(tlms.session_id)
        assert tlms_closed(ws) == 1000

    assert tlms.takers() == 0


def test_the_stream_row_ending_closes_1000(tlms: TlmsRobot) -> None:
    with tlms.socket() as ws:
        tlms.watch(ws)
        tlms.tms.portal.call(tlms.link.end, tlms.row().stream_id)
        assert tlms_next(ws) == 1000


def test_an_unknown_stream_or_session_closes_4404(tlms: TlmsRobot) -> None:
    for stream, session in ((uuid.uuid4(), None), (None, uuid.uuid4())):
        with tlms.socket(stream, session) as ws:
            tlms.tms.auth(ws)
            assert tlms_next(ws) == 4404


def test_a_stream_row_of_no_robot_computer_closes_4404(tms: TmsRig) -> None:
    local = tlms_row(tms.camera, tms.key).model_copy(update={"brain_id": None, "encoder": None})
    robot = tlms_start(tms, local)  # a row of this computer's camera, not a robot computer's

    with robot.socket() as ws:
        tms.auth(ws)
        assert tlms_next(ws) == 4404


def test_on_an_api_with_no_local_runtime_the_socket_closes_4404(
    tlms: TlmsRobot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lms, "watcher_wanted", lambda env, local: False)

    with tlms.socket() as ws:
        tlms.tms.auth(ws)
        assert tlms_next(ws) == 4404
    assert tlms.takers() == 0


# ------------------------------------------------------------------------------- the send queue


def _tlms_unit(key: bool, size: int) -> LinkStreamUnit:
    payload = (_TMS_KEY_PAYLOAD if key else _TMU_SLICE).ljust(size, b"\x00")
    return LinkStreamUnit(uuid.uuid4(), "video", key, 1, payload)


async def test_a_queue_past_two_mib_drops_to_the_next_key_unit() -> None:
    queue = lms.LinkStreamQueue()
    first, delta = _tlms_unit(True, 900_000), _tlms_unit(False, 900_000)
    queue.put(first)
    queue.put(delta)  # 1.8 MB queued: under the bound

    queue.put(_tlms_unit(False, 900_000))  # past 2 MiB: everything queued goes, this too
    assert (queue.pending, queue.dropped) == (0, 3)
    queue.put(_tlms_unit(False, 10))  # still waiting for a key unit
    key = _tlms_unit(True, 10)
    queue.put(key)

    assert (queue.pending, queue.dropped) == (1, 4)
    assert await asyncio.wait_for(queue.take(), 1.0) == lms.link_stream_frame(key)
    assert lms.LMS_QUEUE_MAX_BYTES == 2 * 1024 * 1024


async def test_a_key_unit_past_the_bound_starts_the_queue_again_with_itself() -> None:
    queue = lms.LinkStreamQueue()
    for _ in range(2):
        queue.put(_tlms_unit(True, 900_000))
    newest = _tlms_unit(True, 900_000)

    queue.put(newest)

    assert (queue.pending, queue.dropped) == (1, 2)
    assert await asyncio.wait_for(queue.take(), 1.0) == lms.link_stream_frame(newest)


async def test_the_queue_is_bounded_in_frames_as_well_as_bytes() -> None:
    queue = lms.LinkStreamQueue()
    queue.put(_tlms_unit(True, 10))
    for _ in range(lms.LMS_QUEUE_MAX_FRAMES - 1):
        queue.put(_tlms_unit(False, 10))
    assert queue.pending == lms.LMS_QUEUE_MAX_FRAMES

    queue.put(_tlms_unit(False, 10))

    assert (queue.pending, queue.dropped) == (0, lms.LMS_QUEUE_MAX_FRAMES + 1)


async def test_take_waits_for_a_frame_and_never_blocks_put() -> None:
    queue = lms.LinkStreamQueue()
    waiting = asyncio.ensure_future(queue.take())
    await asyncio.sleep(0)
    assert not waiting.done()

    unit = _tlms_unit(True, 10)
    queue.put(unit)

    assert await asyncio.wait_for(waiting, 1.0) == lms.link_stream_frame(unit)


# ------------------------------------------------------------------------------- the caps


def _tlms_users(tms: TmsRig) -> dict[uuid.UUID, int]:
    users: dict[uuid.UUID, int] = getattr(tms.app.state, "bench_media_users", {})
    return users


def test_media_and_robot_sockets_share_one_persons_cap(
    tlms: TlmsRobot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{_TLMS_BOUNDS}.MEDIA_SOCKETS_PER_USER", 2)
    tms, alice = tlms.tms, tlms.tms.team.alice_id
    camera_session = tms.start()

    with tms.socket(camera_session) as media, tlms.socket() as robot:
        tms.opened(media)
        tlms.watch(robot)
        tms.until(lambda: _tlms_users(tms).get(alice) == 2, "one media and one robot socket")
        with tlms.socket() as third:
            tms.auth(third)
            assert tlms_next(third) == 4429  # a robot socket past her cap
        with tms.socket(camera_session) as fourth:
            tms.auth(fourth)
            assert tms_closed(fourth) == 4429  # and a media socket too
        assert tlms.takers() == 1
        robot.close()
        media.close()
    tms.until(lambda: not _tlms_users(tms), "every count down")
    tms.until(lambda: not tms.app.state.bench_media_count, "the process's count down")

    budgets = [payload for _, payload in tms.events("rate_limit.exceeded")]
    assert budgets == [{"budget": "robot_stream_socket", "retry_after_seconds": 60}]


def test_a_teammates_third_socket_on_one_stream_is_refused_and_the_owner_still_watches(
    tlms: TlmsRobot,
) -> None:
    tms, stream = tlms.tms, tlms.row().stream_id
    with tlms.socket() as one, tlms.socket() as two:
        for n, ws in enumerate((one, two), start=1):
            tms.auth(ws, _TLMS_BOB)
            tms.until(lambda n=n: tlms.takers(stream) == n, "Bob's socket subscribed")  # type: ignore[misc]
        with tlms.socket() as third:
            tms.auth(third, _TLMS_BOB)
            assert tlms_next(third) == 4429  # the existing close: too many takers of the stream
        with tlms.socket() as mine:
            tms.auth(mine)  # Alice, the session's owner
            tms.until(lambda: tlms.takers(stream) == 3, "the owner's socket subscribed")
            tlms.publish(tlms_unit(tlms.row()))
            assert isinstance(tlms_next(mine), bytes)
    bob, alice = uuid.UUID(tms.team.bob["id"]), tms.team.alice_id
    assert tlms.link.people == [(bob, False), (bob, False), (alice, True)]


def test_the_61st_connect_a_minute_from_one_host_is_refused_with_its_event(
    tlms: TlmsRobot,
) -> None:
    tms = tlms.tms
    with tlms.socket() as ws:  # the first connect makes the host's limiter, as the media socket's
        tms.auth(ws, {"Authorization": "Bearer not-a-token"})
        assert tlms_next(ws) == 4401
    limiter: ConnectRateLimiter = tms.app.state.bench_media_ip_limiter
    assert all(limiter.allow("testclient") for _ in range(MEDIA_CONNECTS_PER_IP - 1))

    with tlms.socket() as ws:  # the 61st of this minute
        tms.auth(ws)
        assert tlms_next(ws) == 4429

    assert tlms.takers() == 0
    budgets = [payload for _, payload in tms.events("rate_limit.exceeded")]
    assert budgets == [{"budget": "robot_stream_socket", "retry_after_seconds": 60}]
    assert tms.app.state.bench_media_users == {}


def test_past_the_processs_socket_total_the_connect_is_refused_before_accept(
    tlms: TlmsRobot,
) -> None:
    tlms.tms.call(_tlms_set_count(tlms.tms, MEDIA_SOCKETS_TOTAL))

    with pytest.raises(WebSocketDisconnect) as caught:
        with tlms.socket():
            pass

    assert caught.value.code == 4429
    assert tlms.tms.app.state.bench_media_count == MEDIA_SOCKETS_TOTAL


def _tlms_set_count(tms: TmsRig, count: int) -> Callable[[], Any]:
    async def set_count() -> None:
        state = tms.app.state
        state.bench_media_count, state.bench_media_users = count, {}
        state.bench_media_ip_limiter = ConnectRateLimiter(MEDIA_CONNECTS_PER_IP)

    return set_count


def _tlms_limited(tms: TmsRig, held: int = 0) -> None:
    """The test client's host past its connect limit, `held` limited sockets already held."""
    tms.call(_tlms_set_count(tms, 0))
    limiter: ConnectRateLimiter = tms.app.state.bench_media_ip_limiter
    assert all(limiter.allow("testclient") for _ in range(MEDIA_CONNECTS_PER_IP))
    tms.app.state.bench_robot_stream_limited = held


def _tlms_held(tms: TmsRig) -> int:
    return int(getattr(tms.app.state, "bench_robot_stream_limited", 0))


def test_a_limited_hosts_connect_never_raises_the_shared_count(
    tlms: TlmsRobot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lms, "LMS_LIMITED_AUTH_SECONDS", _TLMS_WAIT)
    tms, state = tlms.tms, tlms.tms.app.state
    _tlms_limited(tms)

    with tlms.socket() as ws:  # no frame yet: held in a limited slot, not in the shared total
        tms.until(lambda: _tlms_held(tms) == 1, "held as a limited socket")
        assert state.bench_media_count == 0
        tms.auth(ws)
        assert tlms_next(ws) == 4429

    tms.until(lambda: not _tlms_held(tms), "the limited count down")
    assert (state.bench_media_count, state.bench_media_users, tlms.takers()) == (0, {}, 0)


def test_a_limited_host_waits_a_short_time_for_its_first_frame(
    tlms: TlmsRobot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lms, "LMS_LIMITED_AUTH_SECONDS", 0.05)
    _tlms_limited(tlms.tms)

    with tlms.socket() as ws:  # the media socket's own wait stays 5 s
        assert tlms_next(ws, timeout=2.0) == 4401

    tlms.tms.until(lambda: not _tlms_held(tlms.tms), "the limited count down")


def test_past_the_limited_slots_a_limited_connect_is_refused_before_accept(
    tlms: TlmsRobot,
) -> None:
    tms, state = tlms.tms, tlms.tms.app.state
    _tlms_limited(tms, held=lms.LMS_LIMITED_MAX)

    with pytest.raises(WebSocketDisconnect) as caught:
        with tlms.socket():
            pass

    assert caught.value.code == 4429
    assert (state.bench_media_count, _tlms_held(tms)) == (0, lms.LMS_LIMITED_MAX)
    assert tms.events("rate_limit.exceeded") == []
    tms.call(_tlms_set_count(tms, 0))  # a host within its limit is still served
    with tlms.socket() as ws:
        tlms.watch(ws)
        ws.close()
    tms.until(lambda: not state.bench_media_count, "the process's count down")


class _TlmsQuietWs:
    """A socket that accepts and is never closed by the client (the cancel test's)."""

    def __init__(self, users: dict[uuid.UUID, int]) -> None:
        self.app = SimpleNamespace(state=SimpleNamespace(bench_media_users=users))
        self.closed: list[int] = []

    async def accept(self) -> None:
        return None

    async def close(self, code: int) -> None:
        self.closed.append(code)


async def test_a_cancelled_handler_cleans_up_and_then_re_raises_the_cancellation() -> None:
    alice = uuid.uuid4()
    users = {alice: 1}
    socket = lms._LmsSocket(_TlmsQuietWs(users), uuid.uuid4(), uuid.uuid4())  # type: ignore[arg-type]
    unsubscribed: list[bool] = []
    running, forever = asyncio.Event(), asyncio.Event()

    async def run(limited: bool) -> None:  # subscribed and counted, then blocked at its await
        socket.caller = lms._LmsCaller(alice, uuid.uuid4(), uuid.uuid4(), time.time() + 60)
        socket.counted, socket.unsubscribe = True, lambda: unsubscribed.append(True)
        running.set()
        await forever.wait()

    socket._run = run  # type: ignore[method-assign]
    serving = asyncio.create_task(socket.serve(False))
    await asyncio.wait_for(running.wait(), _TLMS_WAIT)

    serving.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(serving, _TLMS_WAIT)
    assert serving.cancelled()
    assert unsubscribed == [True] and users == {}


def test_the_bounds_are_the_cards() -> None:
    assert (lms.LMS_QUEUE_MAX_BYTES, lms.LMS_QUEUE_MAX_FRAMES) == (2 * 1024 * 1024, 256)
    assert (lms.LMS_SCAN_KIND, lms.LMS_POINTS_KIND) == (1, 2)
    assert lms.LMS_BUDGET == "robot_stream_socket"
    assert (lms.LMS_LIMITED_MAX, lms.LMS_LIMITED_AUTH_SECONDS) == (4, 1.0)
