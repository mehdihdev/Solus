"""SOLUSDEV-330 P7-03 (P7 spec 1.6; docs/api/bench-sessions.md section 15.3): the still request on
the media socket. A socket whose `open` said `stills` registers a still port after `opened`; the
server's `still` request goes out as text and the app answers with version-2 binary frames and
`stills_sent`. A still never reaches the video sink nor moves video's time order; the socket's
sends never interleave; the port closes its socket through the socket's own task.

Driven as `test_media_socket.py` drives the socket (the session's owner, a live `local_media`
session, one portal). No camera, no model call: the stills are a few fixed bytes.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import functools
import logging
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from conftest import BOB, bearer
from solus_api.livebench import media_socket
from solus_api.livebench import session_stream_types as sst
from solus_api.livebench.looks.look_types import STILL_FRAME_VERSION, STILL_WIRE_MAX_BYTES
from solus_api.livebench.looks.still_broker import StillBroker, still_broker_of
from solus_api.livebench.looks.still_port import RawStill
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocket
from test_media_socket import (
    _TMS_KEY_PAYLOAD,
    TmsRig,
    _tms_open,
    _tms_packets,
    _tms_unit,
    _tms_us,
    tms_closed,
    tms_next,
)
from test_media_socket import tms as tms

_TMSS_BOB = bearer(**BOB, expires_in=86_400)
_TMSS_JPEG = b"\xff\xd8" + b"\x20" * 96 + b"\xff\xd9"
_TMSS_WAIT = 5.0


def _tmss_frame(
    request_id: uuid.UUID, index: int = 0, at_us: int | None = None, payload: bytes = _TMSS_JPEG
) -> bytes:
    stamp = time.time_ns() // 1000 if at_us is None else at_us
    head = bytes([STILL_FRAME_VERSION, index]) + request_id.bytes
    return head + stamp.to_bytes(8, "big", signed=True) + payload


def _tmss_opened(tms: TmsRig, ws: WebSocketTestSession, stills: bool = True) -> dict[str, Any]:
    """Authenticate as Alice and open the camera's stream, saying whether it answers stills."""
    tms.auth(ws)
    ws.send_json(_tms_open(tms.camera, stills=stills))
    answer = tms_next(ws)
    assert isinstance(answer, dict) and answer["type"] == "opened", answer
    return answer


def _tmss_broker(tms: TmsRig) -> StillBroker:
    return still_broker_of(tms.app.state)


def _tmss_has_port(tms: TmsRig, session_id: uuid.UUID) -> bool:
    return _tmss_broker(tms).has_port(tms.project_id, session_id, tms.camera)


def _tmss_ask(
    tms: TmsRig, session_id: uuid.UUID, **fields: Any
) -> concurrent.futures.Future[tuple[RawStill, ...]]:
    """The owner's ring request started on the app's loop (the scheduler's side): its future."""
    body = {
        "billed_user": tms.team.alice_id,
        "project_id": tms.project_id,
        "session_id": session_id,
        "part_id": tms.camera,
        "mode": "ring",
        "at_us": time.time_ns() // 1000,
        "count": 3,
        "max_width": 640,
        "max_height": 360,
        **fields,
    }
    return tms.portal.start_task_soon(functools.partial(_tmss_broker(tms).ask, **body))


def _tmss_still(ws: WebSocketTestSession) -> uuid.UUID:
    message = tms_next(ws)
    assert isinstance(message, dict) and message["type"] == "still", message
    return uuid.UUID(message["request_id"])


def _tmss_refusals(tms: TmsRig) -> list[int]:
    return [payload["code"] for _, payload in tms.events("bench.stream_refused")]


# ------------------------------------------------------------------------------- the request


def test_an_open_with_stills_registers_a_port_after_opened(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    register, send_text = StillBroker.register, WebSocket.send_text

    def registered(broker: StillBroker, port: Any) -> None:
        order.append("register")
        register(broker, port)

    async def sent(ws: WebSocket, data: str) -> None:
        order.append(data.split('"')[3])  # the message's type
        await send_text(ws, data)

    monkeypatch.setattr(StillBroker, "register", registered)
    monkeypatch.setattr(WebSocket, "send_text", sent)
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        _tmss_opened(tms, ws)
        assert order == ["opened", "register"] and _tmss_has_port(tms, session_id)


def test_an_open_without_stills_registers_no_port(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        _tmss_opened(tms, ws, stills=False)
        assert not _tmss_has_port(tms, session_id)
        assert _tmss_ask(tms, session_id).result(_TMSS_WAIT) == ()


def test_a_request_goes_out_as_text_and_the_apps_stills_answer_it(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        _tmss_opened(tms, ws)
        at = time.time_ns() // 1000
        future = _tmss_ask(tms, session_id, at_us=at)
        message = tms_next(ws)
        assert isinstance(message, dict)
        request_id = uuid.UUID(message["request_id"])
        assert message == {
            "type": "still",
            "request_id": str(request_id),
            "mode": "ring",
            "at_us": at,
            "count": 3,
            "max_width": 640,
            "max_height": 360,
        }
        ws.send_bytes(_tmss_frame(request_id, 1, at - 1_000_000))
        ws.send_bytes(_tmss_frame(request_id, 0, at))
        ws.send_json({"type": "stills_sent", "request_id": str(request_id), "count": 2})

        stills = future.result(_TMSS_WAIT)
        assert [(s.index, s.at_us, s.jpeg) for s in stills] == [
            (0, at, _TMSS_JPEG),
            (1, at - 1_000_000, _TMSS_JPEG),
        ]


def test_a_teammate_cannot_open_the_socket_and_so_has_no_port(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        tms.auth(ws, _TMSS_BOB)
        assert tms_closed(ws) == 4403

    assert not _tmss_has_port(tms, session_id)


def test_the_sockets_finish_unregisters_the_port_and_answers_a_waiting_request(
    tms: TmsRig,
) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        _tmss_opened(tms, ws)
        future = _tmss_ask(tms, session_id)
        _tmss_still(ws)
        ws.close()

        assert future.result(_TMSS_WAIT) == ()
    tms.until(lambda: not _tmss_has_port(tms, session_id), "the port unregistered")


# ------------------------------------------------------------------------------- the frames


def test_a_still_on_a_socket_opened_without_stills_closes_4400(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        _tmss_opened(tms, ws, stills=False)
        ws.send_bytes(_tmss_frame(uuid.uuid4()))
        assert tms_closed(ws) == 4400

    assert _tmss_refusals(tms) == [4400]


@pytest.mark.parametrize("stills", [True, False])
def test_an_empty_binary_frame_closes_4400(tms: TmsRig, stills: bool) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        _tmss_opened(tms, ws, stills=stills)
        ws.send_bytes(b"")
        assert tms_closed(ws) == 4400


def test_a_still_one_byte_over_its_bound_closes_4413(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        _tmss_opened(tms, ws)
        future = _tmss_ask(tms, session_id)
        request_id = _tmss_still(ws)
        payload = b"\xff\xd8" + b"\x00" * (STILL_WIRE_MAX_BYTES - 1)
        ws.send_bytes(_tmss_frame(request_id, payload=payload))
        assert tms_closed(ws) == 4413
        assert future.result(_TMSS_WAIT) == ()

    assert _tmss_refusals(tms) == [4413]


def test_a_flood_of_stills_over_the_byte_rate_closes_4429(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(sst, "MEDIA_BYTES_PER_SECOND", 64 * 1024)  # 320 KiB a 5 s window
    caplog.set_level(logging.INFO, logger=media_socket.__name__)
    session_id = tms.start()
    big = b"\xff\xd8" + b"\x00" * (200 * 1024)

    with tms.socket(session_id) as ws:
        _tmss_opened(tms, ws)
        ws.send_bytes(_tmss_frame(uuid.uuid4(), payload=big))  # dropped: one drop of eight
        ws.send_bytes(_tmss_frame(uuid.uuid4(), payload=big))  # over the rate
        assert tms_closed(ws) == 4429

    assert _tmss_refusals(tms) == [4429]
    assert any("bytes over their rate" in r.getMessage() for r in caplog.records)


def test_a_still_never_reaches_the_sink_nor_moves_videos_time_order(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        _tmss_opened(tms, ws)
        ws.send_json(_tms_packets(tms.key, 2))
        tms.until(lambda: tms.ingested(session_id) == 2, "the measures")
        tms.record(session_id)
        assert tms_next(ws, 1.0) == {"type": "record", "on": True}
        now = datetime.now(UTC)
        ws.send_bytes(_tmss_frame(uuid.uuid4(), at_us=_tms_us(now)))  # dropped, counted
        ws.send_bytes(_tms_unit(now - timedelta(seconds=1)))  # before the still: still taken

        conn = tms.conn(session_id)
        tms.until(lambda: conn.streams.rows()[-1].units == 1, "the unit taken")
        row = conn.streams.rows()[-1]
        assert (row.units, row.bytes) == (1, len(_TMS_KEY_PAYLOAD))


def test_stills_sent_with_no_port_is_ignored_and_packets_still_feed(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        _tmss_opened(tms, ws, stills=False)
        ws.send_json({"type": "stills_sent", "request_id": str(uuid.uuid4()), "count": 0})
        ws.send_json(_tms_packets(tms.key, 3))
        tms.until(lambda: tms.ingested(session_id) == 3, "the measures after stills_sent")


# ------------------------------------------------------------------------------- the sends


def _tmss_blocking_spy(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[tuple[str, str]], Callable[[], None]]:
    """Every server text send, as (in|out, type); a `still` send is held until released."""
    seen: list[tuple[str, str]] = []
    release = tms.portal.call(_tmss_event)
    send_text = WebSocket.send_text

    async def spied(ws: WebSocket, data: str) -> None:
        kind = data.split('"')[3]
        seen.append(("in", kind))
        if kind == "still":
            await release.wait()
        await send_text(ws, data)
        seen.append(("out", kind))

    monkeypatch.setattr(WebSocket, "send_text", spied)
    return seen, lambda: tms.portal.call(_tmss_set, release)


async def _tmss_event() -> asyncio.Event:
    return asyncio.Event()


async def _tmss_set(event: asyncio.Event) -> None:
    event.set()


def test_the_polls_record_send_and_a_still_send_never_interleave(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sst, "MEDIA_SEND_TIMEOUT_SECONDS", 4.0)  # the held still send
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        _tmss_opened(tms, ws)
        ws.send_json(_tms_packets(tms.key, 2))
        tms.until(lambda: tms.ingested(session_id) == 2, "the measures")
        seen, release = _tmss_blocking_spy(tms, monkeypatch)
        future = _tmss_ask(tms, session_id)
        tms.until(lambda: ("in", "still") in seen, "the still send started")
        tms.record(session_id)
        time.sleep(1.0)  # two polls: the record send waits for the still's
        release()

        request_id = _tmss_still(ws)
        assert tms_next(ws) == {"type": "record", "on": True}
        ws.send_json({"type": "stills_sent", "request_id": str(request_id), "count": 0})
        assert future.result(_TMSS_WAIT) == ()

    assert seen[:4] == [("in", "still"), ("out", "still"), ("in", "record"), ("out", "record")]


def test_a_port_send_that_times_out_closes_the_socket_1013_in_its_own_task(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    send, finish = media_socket._MsSocket._send, media_socket._MsSocket._finish
    finishes: list[int] = []

    async def timed_out(socket: Any, payload: dict[str, Any]) -> None:
        if payload["type"] == "still":
            raise media_socket._MsCloseError(1013, "a send timed out")
        await send(socket, payload)

    async def finished(socket: Any, code: int, open_: bool) -> None:
        finishes.append(code)
        await finish(socket, code, open_)

    monkeypatch.setattr(media_socket._MsSocket, "_send", timed_out)
    monkeypatch.setattr(media_socket._MsSocket, "_finish", finished)
    caplog.set_level(logging.INFO, logger=media_socket.__name__)
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        _tmss_opened(tms, ws)
        future = _tmss_ask(tms, session_id)

        assert future.result(_TMSS_WAIT) == ()
        assert tms_closed(ws) == 1013
    tms.until(lambda: not tms.app.state.bench_media_count, "the counters down")

    closes = [r for r in caplog.records if r.getMessage().startswith("media socket closed")]
    assert len(closes) == 1 and "code=1013" in closes[0].getMessage()
    assert finishes == [1013] and not _tmss_has_port(tms, session_id)
