"""SOLUSDEV-330 P7-03 (P7 spec 1.6; docs/api/bench-sessions.md section 15.3): one media socket's
still requests. The port sends one `still` request at a time, at most `STILL_REQUESTS_PER_S` a
second, and answers what the app sent by `stills_sent` or `STILL_ANSWER_S`. Every version-2
frame is untrusted: a malformed one raises the socket's close, a late or odd one is dropped and
counted. No database, no socket: a fake send, a fake close and a fake clock.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any

import pytest
from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.livebench.looks import still_port
from solus_api.livebench.looks.look_types import (
    STILL_DROPS_MAX,
    STILL_FRAME_VERSION,
    STILL_REQUESTS_PER_S,
    STILL_WIRE_MAX_BYTES,
)
from solus_api.livebench.looks.still_port import RawStill, StillFrameError, StillPort
from solus_api.livebench.session_stream_types import MediaStillsSent

_TSP_JPEG = b"\xff\xd8" + b"\x10" * 64 + b"\xff\xd9"
_TSP_IDS: dict[str, Any] = {
    "user_id": uuid.UUID(int=0x7031),
    "project_id": uuid.UUID(int=0x7032),
    "session_id": uuid.UUID(int=0x7033),
    "part_id": uuid.UUID(int=0x7034),
}
_TSP_RING: dict[str, Any] = {"mode": "ring", "count": 3, "max_width": 640, "max_height": 360}


def _tsp_now_us() -> int:
    return time.time_ns() // 1000


def _tsp_frame(
    request_id: uuid.UUID,
    index: int = 0,
    at_us: int | None = None,
    payload: bytes = _TSP_JPEG,
) -> bytes:
    stamp = _tsp_now_us() if at_us is None else at_us
    head = bytes([STILL_FRAME_VERSION, index]) + request_id.bytes
    return head + stamp.to_bytes(8, "big", signed=True) + payload


class _TspCloseError(Exception):
    """The socket's close error, as the port sees it: an exception with a `code`."""

    def __init__(self, code: int) -> None:
        super().__init__("a send timed out")
        self.code = code


class _TspRig:
    """A port on a fake send (which records each message), a fake close and a fake clock."""

    def __init__(self, fail: BaseException | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.closes: list[tuple[int, str]] = []
        self.clock, self.slept = 100.0, [0.0]
        self.fail = fail
        self.sent_event = asyncio.Event()
        self.port = StillPort(
            **_TSP_IDS,
            send=self.send,
            close=lambda code, reason: self.closes.append((code, reason)),
            now=lambda: self.clock,
            sleep=self.sleep,
        )

    async def send(self, payload: dict[str, Any]) -> None:
        if self.fail is not None:
            raise self.fail
        self.sent.append(payload)
        self.sent_event.set()

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.clock += seconds
        await asyncio.sleep(0)

    async def asked(self, **fields: Any) -> asyncio.Task[tuple[RawStill, ...]]:
        """A request started in its own task, once its message went out: the task."""
        self.sent_event.clear()
        body = {**_TSP_RING, "at_us": _tsp_now_us(), **fields}
        task = asyncio.create_task(self.port.request(**body))
        await asyncio.wait_for(self.sent_event.wait(), 1.0)
        return task

    def request_id(self, at: int = -1) -> uuid.UUID:
        return uuid.UUID(self.sent[at]["request_id"])


def _tsp_close_code(port: StillPort, frame: bytes) -> int:
    with pytest.raises(StillFrameError) as caught:
        port.take(frame)
    return caught.value.code


# ------------------------------------------------------------------------------- requests


async def test_a_ring_request_sends_its_message_and_answers_on_stills_sent() -> None:
    rig = _TspRig()
    at = _tsp_now_us()
    task = await rig.asked(at_us=at)

    request_id = rig.request_id()
    assert rig.sent == [
        {
            "type": "still",
            "request_id": str(request_id),
            "mode": "ring",
            "at_us": at,
            "count": 3,
            "max_width": 640,
            "max_height": 360,
        }
    ]
    rig.port.take(_tsp_frame(request_id, 1, at - 1000))
    rig.port.take(_tsp_frame(request_id, 0, at))
    rig.port.done(MediaStillsSent(type="stills_sent", request_id=request_id, count=2))

    stills = await asyncio.wait_for(task, 1.0)
    assert [(s.index, s.at_us, s.jpeg) for s in stills] == [
        (0, at, _TSP_JPEG),
        (1, at - 1000, _TSP_JPEG),
    ]


async def test_a_request_answers_early_once_its_count_arrived() -> None:
    rig = _TspRig()
    task = await rig.asked(mode="next", count=1, max_width=320, max_height=180)

    rig.port.take(_tsp_frame(rig.request_id()))

    (still,) = await asyncio.wait_for(task, 0.5)  # no stills_sent needed
    assert still.index == 0 and rig.sent[0]["mode"] == "next"


async def test_past_the_answer_time_a_request_answers_what_came(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(still_port, "STILL_ANSWER_S", 0.05)
    rig = _TspRig()
    task = await rig.asked()
    rig.port.take(_tsp_frame(rig.request_id(), 2))

    stills = await asyncio.wait_for(task, 1.0)

    assert [s.index for s in stills] == [2]
    with pytest.raises(StillFrameError):  # the request closed: this frame is a drop now
        for _ in range(STILL_DROPS_MAX + 1):
            rig.port.take(_tsp_frame(rig.request_id(), 0))


async def test_a_second_request_waits_for_the_first() -> None:
    rig = _TspRig()
    first = await rig.asked()
    rig.sent_event.clear()
    second = asyncio.create_task(rig.port.request(**_TSP_RING, at_us=_tsp_now_us()))
    await asyncio.sleep(0.05)
    assert len(rig.sent) == 1  # the second is not sent while the first is open

    rig.port.done(MediaStillsSent(type="stills_sent", request_id=rig.request_id(), count=0))
    assert await asyncio.wait_for(first, 1.0) == ()
    await asyncio.wait_for(rig.sent_event.wait(), 1.0)
    assert len(rig.sent) == 2 and rig.request_id(0) != rig.request_id(1)
    rig.port.done(MediaStillsSent(type="stills_sent", request_id=rig.request_id(), count=0))
    assert await asyncio.wait_for(second, 1.0) == ()


async def test_at_most_two_requests_are_sent_a_second() -> None:
    rig = _TspRig()
    for _ in range(STILL_REQUESTS_PER_S + 1):
        task = await rig.asked()
        rig.port.done(MediaStillsSent(type="stills_sent", request_id=rig.request_id(), count=0))
        await asyncio.wait_for(task, 1.0)

    assert len(rig.sent) == STILL_REQUESTS_PER_S + 1
    assert rig.slept[1:] == [pytest.approx(1.0)]  # the third waited for the second to pass
    assert rig.clock == pytest.approx(101.0)


@pytest.mark.parametrize("field", ["mode", "count", "size", "at_us"])
async def test_a_request_out_of_its_shape_answers_nothing_and_sends_nothing(field: str) -> None:
    rig = _TspRig()
    wrong: dict[str, dict[str, Any]] = {
        "mode": {"mode": "all"},
        "count": {"count": 4},
        "size": {"max_width": 1280, "max_height": 720},
        "at_us": {"at_us": -1},
    }
    body = {**_TSP_RING, "at_us": _tsp_now_us(), **wrong[field]}

    assert await rig.port.request(**body) == ()
    assert rig.sent == [] and rig.closes == []


async def test_a_send_that_times_out_answers_nothing_and_asks_the_socket_to_close_1013() -> None:
    rig = _TspRig(fail=_TspCloseError(1013))

    stills = await rig.port.request(**_TSP_RING, at_us=_tsp_now_us())

    assert stills == ()
    assert rig.closes == [(1013, "a still send failed")]


async def test_a_send_that_fails_otherwise_asks_the_socket_to_close_1011() -> None:
    rig = _TspRig(fail=RuntimeError("socket gone"))

    assert await rig.port.request(**_TSP_RING, at_us=_tsp_now_us()) == ()
    assert await rig.port.request(**_TSP_RING, at_us=_tsp_now_us()) == ()  # closing: no send
    assert rig.closes == [(1011, "a still send failed")]


async def test_close_answers_every_waiting_request_nothing() -> None:
    rig = _TspRig()
    first = await rig.asked()
    rig.port.take(_tsp_frame(rig.request_id()))
    second = asyncio.create_task(rig.port.request(**_TSP_RING, at_us=_tsp_now_us()))
    await asyncio.sleep(0)

    rig.port.close()

    assert await asyncio.wait_for(first, 1.0) == ()  # a still came, but the socket closed
    assert await asyncio.wait_for(second, 1.0) == ()
    assert await rig.port.request(**_TSP_RING, at_us=_tsp_now_us()) == ()
    assert len(rig.sent) == 1


# ------------------------------------------------------------------------------- frames


async def test_a_malformed_still_frame_raises_the_4400_close() -> None:
    rig = _TspRig()
    await rig.asked(count=2)
    request_id = rig.request_id()

    assert _tsp_close_code(rig.port, _tsp_frame(request_id)[:25]) == 4400  # under 26 bytes
    assert _tsp_close_code(rig.port, _tsp_frame(request_id, 2)) == 4400  # past the count
    assert _tsp_close_code(rig.port, _tsp_frame(request_id, at_us=-1)) == 4400
    assert _tsp_close_code(rig.port, _tsp_frame(request_id, at_us=MAX_SAFE_INT + 1)) == 4400


async def test_a_still_over_its_bound_raises_the_4413_close() -> None:
    rig = _TspRig()
    await rig.asked()
    payload = b"\xff\xd8" + b"\x00" * (STILL_WIRE_MAX_BYTES - 1)

    assert _tsp_close_code(rig.port, _tsp_frame(rig.request_id(), payload=payload)) == 4413


async def test_odd_stills_are_dropped_and_counted_and_the_ninth_drop_closes_4429() -> None:
    rig = _TspRig()
    task = await rig.asked()
    request_id = rig.request_id()
    rig.port.take(_tsp_frame(request_id, 0))
    now = _tsp_now_us()
    drops = [
        _tsp_frame(uuid.uuid4()),  # an unknown request
        _tsp_frame(request_id, 0),  # an index already taken
        _tsp_frame(request_id, 1, now - 6_000_000),  # older than STILL_MAX_AGE_S
        _tsp_frame(request_id, 1, now + 6_000_000),  # newer than the clock allows
        _tsp_frame(request_id, 1, payload=b"\x89PNG" + b"\x00" * 16),  # not a JPEG
        _tsp_frame(request_id, 1, payload=b""),
    ]
    for frame in drops:
        rig.port.take(frame)
    rig.port.done(MediaStillsSent(type="stills_sent", request_id=request_id, count=3))
    assert [s.index for s in await asyncio.wait_for(task, 1.0)] == [0]

    rig.port.take(_tsp_frame(request_id, 1))  # a request already answered: drop 7
    rig.port.take(_tsp_frame(request_id, 2))  # drop 8
    assert _tsp_close_code(rig.port, _tsp_frame(request_id, 1)) == 4429


async def test_stills_sent_for_an_unknown_or_closed_request_is_ignored() -> None:
    rig = _TspRig()
    rig.port.done(MediaStillsSent(type="stills_sent", request_id=uuid.uuid4(), count=1))
    task = await rig.asked()
    rig.port.done(MediaStillsSent(type="stills_sent", request_id=uuid.uuid4(), count=1))
    await asyncio.sleep(0.05)
    assert not task.done()  # another id did not close this request

    rig.port.done(MediaStillsSent(type="stills_sent", request_id=rig.request_id(), count=0))
    assert await asyncio.wait_for(task, 1.0) == ()
    rig.port.done(MediaStillsSent(type="stills_sent", request_id=rig.request_id(), count=0))


async def test_a_stills_bytes_never_reach_a_log_record(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    marker = b"\xff\xd8SECRET-PIXELS\xff\xd9"
    rig = _TspRig()
    task = await rig.asked()
    request_id = rig.request_id()
    rig.port.take(_tsp_frame(request_id, 0, payload=marker))
    rig.port.take(_tsp_frame(request_id, 0, payload=marker))  # a drop, logged
    rig.port.take(_tsp_frame(uuid.uuid4(), payload=marker))
    rig.port.close()
    await asyncio.wait_for(task, 1.0)
    failing = _TspRig(fail=RuntimeError(marker.decode("latin-1")))
    await failing.port.request(**_TSP_RING, at_us=_tsp_now_us())

    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "SECRET-PIXELS" not in text and caplog.records  # logged, but never the bytes
    assert "SECRET-PIXELS" not in repr(RawStill(at_us=1, jpeg=marker, index=0))
