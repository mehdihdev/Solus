"""SOLUSDEV-330 P5-15 (P5 spec 1.1, 1.2): every bound the media socket keeps.

Device input is untrusted: a frame over its bound closes `4413`, a rate over its bound `4429`, a
refused open `4422`, a packet or a unit that does not parse, or carries another device or a time
outside the clock window, `4400`. Each closes one socket, logs one line naming the session, the
stream and the reason (never a payload), emits `bench.stream_refused` once, and never touches
the API, the session or another socket.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fixtures.camera_part import camera_part
from httpx import ASGITransport, AsyncClient
from solus_api.livebench import media_socket
from solus_api.livebench.media_units import UnitError, parse_unit
from solus_api.livebench.session_stream_types import (
    MEDIA_BYTES_PER_SECOND,
    MEDIA_RATE_WINDOW_SECONDS,
    MEDIA_UNIT_MAX_BYTES,
)
from starlette.testclient import WebSocketTestSession
from test_media_socket import (
    _TMS_ALICE,
    _TMS_KEY_PAYLOAD,
    TmsRig,
    _tms_open,
    _tms_packets,
    _tms_unit,
    tms_closed,
    tms_quiet,
)
from test_media_socket import tms as tms
from test_media_units import _tmu_fuzz_set

_TMSB_HEADER = 10


def _tmsb_close(tms: TmsRig, send: Any, part_id: uuid.UUID | None = None) -> int:
    """A fresh session's socket, opened on the camera; `send(ws)`; the close code."""
    session_id = tms.start()
    with tms.socket(session_id) as ws:
        tms.opened(ws, part_id)
        send(ws)
        return tms_closed(ws)


def _tmsb_refusals(tms: TmsRig) -> list[int]:
    return [payload["code"] for _, payload in tms.events("bench.stream_refused")]


# ------------------------------------------------------------------------------- binary frames


def test_a_binary_frame_over_one_mib_closes_4413(tms: TmsRig) -> None:
    oversize = _tms_unit(payload=_TMS_KEY_PAYLOAD + b"\xff" * MEDIA_UNIT_MAX_BYTES)

    assert _tmsb_close(tms, lambda ws: ws.send_bytes(oversize)) == 4413
    assert _tmsb_refusals(tms) == [4413]


def _tmsb_mib_units(ws: WebSocketTestSession, count: int) -> None:
    """`count` key units of exactly 1 MiB each, header included, 10 ms apart."""
    fill = b"\xff" * (MEDIA_UNIT_MAX_BYTES - _TMSB_HEADER - len(_TMS_KEY_PAYLOAD))
    start = datetime.now(UTC)
    for n in range(count):
        ws.send_bytes(
            _tms_unit(start + timedelta(milliseconds=10 * n), payload=_TMS_KEY_PAYLOAD + fill)
        )


def test_a_byte_rate_above_one_mib_a_second_over_five_seconds_closes_4429(tms: TmsRig) -> None:
    assert _tmsb_close(tms, lambda ws: _tmsb_mib_units(ws, 6)) == 4429  # 6 MiB within 5 s


def test_five_mib_within_five_seconds_is_within_the_rate(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        tms.opened(ws)
        _tmsb_mib_units(ws, 5)
        assert tms_quiet(ws, 0.5)  # dropped (no run records), never refused


class _TmsbClock:
    """`time` for the media socket module alone, its monotonic clock moved by the test."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


def _tmsb_rated(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, _TmsbClock]:
    clock = _TmsbClock()
    monkeypatch.setattr(media_socket, "time", clock)
    ws = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    return media_socket._MsSocket(cast(Any, ws), uuid.uuid4()), clock


def test_ten_thousand_tiny_frames_keep_the_byte_window_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    socket, clock = _tmsb_rated(monkeypatch)

    for _ in range(10_000):  # 15-byte units, 1 ms apart: 10 s of frames
        socket._rate_bytes(15)
        clock.now += 0.001
        assert len(socket.binary) <= 51  # 100 ms buckets, whatever the number of frames


def test_the_bucketed_byte_window_keeps_its_limit_and_its_close_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    socket, clock = _tmsb_rated(monkeypatch)
    limit = int(MEDIA_BYTES_PER_SECOND * MEDIA_RATE_WINDOW_SECONDS)

    socket._rate_bytes(limit)  # the whole window's bytes at once is within the rate
    clock.now += 4.9
    with pytest.raises(media_socket._MsCloseError) as caught:  # one byte more within 5 s
        socket._rate_bytes(1)
    assert caught.value.code == 4429
    clock.now += 0.25  # past the window and its bucket: those bytes have left
    socket._rate_bytes(limit)


def test_a_unit_going_back_in_time_closes_4400(tms: TmsRig) -> None:
    at = datetime.now(UTC)

    def send(ws: WebSocketTestSession) -> None:
        ws.send_bytes(_tms_unit(at))
        ws.send_bytes(_tms_unit(at - timedelta(milliseconds=1)))

    assert _tmsb_close(tms, send) == 4400


@pytest.mark.parametrize("offset", [timedelta(seconds=-61), timedelta(seconds=6)])
def test_a_unit_outside_the_clock_window_closes_4400(tms: TmsRig, offset: timedelta) -> None:
    unit = _tms_unit(datetime.now(UTC) + offset)

    assert _tmsb_close(tms, lambda ws: ws.send_bytes(unit)) == 4400


# ------------------------------------------------------------------------------- the open


def _tmsb_open_close(tms: TmsRig, body: dict[str, Any] | str) -> int:
    session_id = tms.start()
    with tms.socket(session_id) as ws:
        tms.auth(ws)
        if isinstance(body, str):
            ws.send_text(body)
        else:
            ws.send_json(body)
        return tms_closed(ws)


def test_an_open_over_four_kib_closes_4413(tms: TmsRig) -> None:
    padded = '{"type": "open", "pad": "' + "x" * 4096 + '"}'

    assert _tmsb_open_close(tms, padded) == 4413


def test_an_open_with_an_unknown_field_closes_4400(tms: TmsRig) -> None:
    assert _tmsb_open_close(tms, _tms_open(tms.camera, audio=True)) == 4400


def test_an_open_that_is_not_json_closes_4400(tms: TmsRig) -> None:
    assert _tmsb_open_close(tms, "{") == 4400


def test_a_binary_frame_before_opened_closes_4400(tms: TmsRig) -> None:
    session_id = tms.start()
    with tms.socket(session_id) as ws:
        tms.auth(ws)
        ws.send_bytes(_tms_unit())
        assert tms_closed(ws) == 4400


async def _tmsb_parts(tms: TmsRig) -> tuple[uuid.UUID, uuid.UUID]:
    """Another camera of the project and a part that is no camera, neither in the session."""
    async with AsyncClient(transport=ASGITransport(app=tms.app), base_url="http://test") as client:
        other, _ = await camera_part(
            client, tms.project_id, _TMS_ALICE, name="cam_b", binding="BENCH-FIXTURE-OTHER"
        )
        plain = await client.post(
            tms.team.url("hardware", "entities"),
            headers={**_TMS_ALICE, "Idempotency-Key": str(uuid.uuid4())},
            json={"kind": "part", "name": "bracket"},
        )
    assert plain.status_code == 201, plain.text
    return other, uuid.UUID(plain.json()["data"]["entity"]["id"])


def test_an_open_of_a_part_outside_the_subject_or_no_camera_or_live_closes_4422(
    tms: TmsRig,
) -> None:
    other, plain = tms.call(lambda: _tmsb_parts(tms))

    assert _tmsb_open_close(tms, _tms_open(other)) == 4422
    assert _tmsb_open_close(tms, _tms_open(plain)) == 4422
    session_id = tms.start()
    with tms.socket(session_id) as live:
        tms.opened(live)
        with tms.socket(session_id) as again:
            tms.auth(again)
            again.send_json(_tms_open(tms.camera))
            assert tms_closed(again) == 4422
        assert tms_quiet(live, 0.2)  # the live stream is untouched
    assert _tmsb_refusals(tms) == [4422, 4422, 4422]


# ------------------------------------------------------------------------------- text frames


def test_a_text_frame_over_sixteen_kib_closes_4413(tms: TmsRig) -> None:
    assert _tmsb_close(tms, lambda ws: ws.send_text("x" * (16 * 1024 + 1))) == 4413


def test_twenty_one_text_frames_in_a_second_close_4429(tms: TmsRig) -> None:
    now_us = int(datetime.now(UTC).timestamp() * 1_000_000)
    gap = {"type": "gap", "from_us": now_us, "to_us": now_us, "count": 1}

    def send(ws: WebSocketTestSession) -> None:
        for _ in range(21):
            ws.send_json(gap)

    assert _tmsb_close(tms, send) == 4429


def test_twenty_text_frames_in_a_second_are_within_the_rate(tms: TmsRig) -> None:
    session_id = tms.start()
    with tms.socket(session_id) as ws:
        tms.opened(ws)
        for _ in range(20):
            ws.send_json(_tms_packets(tms.key))
        assert tms_quiet(ws, 0.3)
    tms.until(lambda: tms.ingested(session_id) == 20, "20 measures")


def test_a_text_frame_that_is_no_media_text_closes_4400(tms: TmsRig) -> None:
    assert _tmsb_close(tms, lambda ws: ws.send_json({"type": "open"})) == 4400


def test_a_measure_of_another_device_closes_4400(tms: TmsRig) -> None:
    frame = _tms_packets("usb:SOMEONE-ELSE")

    assert _tmsb_close(tms, lambda ws: ws.send_json(frame)) == 4400


def test_a_packet_that_does_not_decode_closes_4400(tms: TmsRig) -> None:
    frame = {"type": "packets", "packets": [{"device_id": tms.key, "values": {}}]}

    assert _tmsb_close(tms, lambda ws: ws.send_json(frame)) == 4400


@pytest.mark.parametrize("offset", [timedelta(seconds=-61), timedelta(seconds=6)])
def test_a_measure_outside_the_clock_window_closes_4400(tms: TmsRig, offset: timedelta) -> None:
    frame = _tms_packets(tms.key, at=datetime.now(UTC) + offset)

    assert _tmsb_close(tms, lambda ws: ws.send_json(frame)) == 4400
    assert tms.ingested(tms.app.state.bench_sessions.list(tms.project_id)[-1].id) == 0


# ------------------------------------------------------------------------------- the fuzz set


async def _tmsb_two_cameras(tms: TmsRig) -> tuple[uuid.UUID, str]:
    """A robot holding the rig's camera's twin and a second camera: the second's id and key."""
    async with AsyncClient(transport=ASGITransport(app=tms.app), base_url="http://test") as client:
        robot = await client.post(
            tms.team.url("hardware", "entities"),
            headers={**_TMS_ALICE, "Idempotency-Key": str(uuid.uuid4())},
            json={"kind": "robot", "name": "camera rig"},
        )
        assert robot.status_code == 201, robot.text
        parent = uuid.UUID(robot.json()["data"]["entity"]["id"])
        first = await camera_part(
            client, tms.project_id, _TMS_ALICE, name="cam_l", binding="BENCH-L", parent_id=parent
        )
        second = await camera_part(
            client, tms.project_id, _TMS_ALICE, name="cam_r", binding="BENCH-R", parent_id=parent
        )
    tms.camera, tms.key = first
    return second


def _tmsb_ingested(tms: TmsRig, session_id: uuid.UUID, count: int) -> Callable[[], bool]:
    return lambda: tms.ingested(session_id) == count


def _tmsb_reason(frame: bytes) -> str:
    with pytest.raises(UnitError) as caught:
        parse_unit(frame)
    return caught.value.reason


def test_every_malformed_unit_closes_its_own_socket_and_nothing_else(
    tms: TmsRig, caplog: pytest.LogCaptureFixture
) -> None:
    second, second_key = tms.call(lambda: _tmsb_two_cameras(tms))
    session_id = tms.start(tms.camera, second)
    fuzz = _tmu_fuzz_set()

    with caplog.at_level(logging.INFO), tms.socket(session_id) as steady:
        tms.opened(steady, second)
        for n, (name, frame) in enumerate(fuzz):
            with tms.socket(session_id) as ws:
                tms.opened(ws)
                ws.send_bytes(frame)
                assert tms_closed(ws) == 4400, name
            steady.send_json(_tms_packets(second_key))
            tms.until(_tmsb_ingested(tms, session_id, n + 1), f"measure {n}")
        assert tms_quiet(steady, 0.2)

    assert tms.client.get("/healthz").status_code == 200
    assert tms.session(session_id)["status"] == "active"
    assert _tmsb_refusals(tms) == [4400] * len(fuzz)
    logged = "\n".join(record.getMessage() for record in caplog.records)
    for name, frame in fuzz:
        assert f"reason={_tmsb_reason(frame)}" in logged, name
