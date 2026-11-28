"""SOLUSDEV-330 P5 review fixes (docs/api/bench-sessions.md section 15.3): the media socket's
`record` turns.

A socket that opens while a run records its session is answered `opened` with `record` true and
its first unit reaches the sink with no `record` frame in between. When the sink goes away the
app is told `record off` first, the 2 s grace counts from that frame, and only then is the old
sink released and its close started, so a slow close never turns into a `4409`; a unit more than
the grace after `record off` still closes the socket `4409`.

Round 2 (R1 to R4, R12): the poll never waits for a sink's close, so the token's expiry and the
session's end close the socket on time while a long final upload runs; a socket that ends while
an old sink's close is in flight never cancels its upload; a direct turn from one run's sink to
the next is `record off` then `record on`, never a `4409`.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from conftest import ALICE, make_token
from httpx import ASGITransport, AsyncClient
from solus_api.livebench.media_units import AccessUnit
from solus_api.livebench.runs.run_video_recorder import _RvrVideo
from solus_api.livebench.runs.video_segment_writer import VideoSegmentClosed
from solus_api.livebench.session_stream_types import (
    MEDIA_POLL_SECONDS,
    SessionStreamOut,
)
from starlette.testclient import WebSocketTestSession
from test_media_socket import (
    _TMS_ALICE,
    TmsRig,
    _tms_open,
    _tms_recording,
    _tms_stream_id,
    _tms_unit,
    _tms_units,
    tms_closed,
    tms_next,
    tms_quiet,
)
from test_media_socket import tms as tms
from test_media_socket_bounds import _tmsb_two_cameras

#: the socket reads its bounds from this module at each use, so a test patches them there
_TMSR_BOUNDS = "solus_api.livebench.session_stream_types"
_TMSR_GRACE = 1.0
_TMSR_REAUTH = 0.5
_TMSR_SLACK = 1.0
_TMSR_OFF = {"type": "record", "on": False}
_TMSR_ON = {"type": "record", "on": True}


class _TmsrHeldSink:
    """A run's video sink whose close waits until the test lets it go."""

    def __init__(self) -> None:
        self.taken = 0
        self.closing = False
        self.closed = False
        self.held = asyncio.Event()  # bound to the app's loop at its first wait

    def put(self, unit: AccessUnit) -> bool:
        self.taken += 1
        return True

    def gap(self, from_us: int, to_us: int, count: int) -> None:
        return None

    async def close(self) -> None:
        self.closing = True
        await self.held.wait()
        self.closed = True


class _TmsrRun:
    """`RunCaptureManager.video_sink` as the test turns it: the held sink while `on`."""

    def __init__(self, sink: _TmsrHeldSink) -> None:
        self.sink, self.on = sink, False

    def video_sink(self, session_id: uuid.UUID, stream: SessionStreamOut) -> _TmsrHeldSink | None:
        return self.sink if self.on else None


def _tmsr_held(tms: TmsRig, monkeypatch: pytest.MonkeyPatch) -> _TmsrRun:
    monkeypatch.setattr(f"{_TMSR_BOUNDS}.MEDIA_RECORD_OFF_GRACE_SECONDS", _TMSR_GRACE)
    run = _TmsrRun(_TmsrHeldSink())
    monkeypatch.setattr(tms.app.state.bench_runs, "video_sink", run.video_sink)
    return run


def _tmsr_release(tms: TmsRig, sink: _TmsrHeldSink) -> None:
    async def release() -> None:
        sink.held.set()

    tms.call(release)


def _tmsr_opened_as(
    tms: TmsRig, ws: WebSocketTestSession, headers: dict[str, str] | None
) -> dict[str, Any]:
    if headers is None:
        return tms.opened(ws)
    tms.auth(ws, headers)
    ws.send_json(_tms_open(tms.camera))
    answer = tms_next(ws)
    assert isinstance(answer, dict) and answer["type"] == "opened", answer
    return answer


def _tmsr_recording_then_off(
    tms: TmsRig,
    ws: WebSocketTestSession,
    session_id: uuid.UUID,
    run: _TmsrRun,
    headers: dict[str, str] | None = None,
) -> float:
    """Recording on, one unit taken, recording off: when `record off` reached the test. The old
    sink is released at once and its close runs in the background, held."""
    stream_id = _tms_stream_id(_tmsr_opened_as(tms, ws, headers))
    run.on = True
    assert tms_next(ws, 1.5) == _TMSR_ON
    ws.send_bytes(_tms_unit())
    tms.until(lambda: run.sink.taken == 1, "the unit taken")
    run.on = False
    assert tms_next(ws, 1.5) == _TMSR_OFF  # before the close is let go
    told = time.monotonic()
    tms.until(lambda: tms.released == [stream_id], "the sink released, its close started")
    assert run.sink.closing and not run.sink.closed and tms.adopted == [stream_id]
    return told


def _tmsr_refusals(tms: TmsRig) -> list[int]:
    return [payload["code"] for _, payload in tms.events("bench.stream_refused")]


# ------------------------------------------------------------------------------- opened


def test_a_socket_opened_while_a_run_records_is_opened_recording(tms: TmsRig) -> None:
    second, _ = tms.call(lambda: _tmsb_two_cameras(tms))
    session_id = tms.start(tms.camera, second)

    with tms.socket(session_id) as first:
        tms.opened(first)
        _tms_recording(tms, first, session_id)
        with tms.socket(session_id) as added:  # a camera opened mid-run
            answer = tms.opened(added, second)
            assert answer["record"] is True
            stream_id = _tms_stream_id(answer)
            assert tms.adopted[-1] == stream_id  # adopted at the open, not at a poll
            added.send_bytes(_tms_unit())  # at once: no `record` frame waited for

            tms.until(lambda: tms.conn(session_id).streams.rows()[-1].units == 1, "unit taken")
            assert tms_quiet(added, 0.7)  # no `record` frame follows (a poll passed)


# ------------------------------------------------------------------------------- record off


def test_record_off_goes_out_before_a_slow_close_and_units_within_the_grace_are_dropped(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _tmsr_held(tms, monkeypatch)
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        told = _tmsr_recording_then_off(tms, ws, session_id, run)
        start = datetime.now(UTC)
        for n in range(5):  # the app's units in flight while the close is held
            ws.send_bytes(_tms_unit(start + timedelta(milliseconds=n)))
            time.sleep(0.1)
        assert time.monotonic() - told < _TMSR_GRACE
        assert tms_quiet(ws, 0.1)
        stream_id = _tms_stream_id({"stream_id": str(tms.adopted[0])})
        row = tms.row(session_id, str(stream_id))
        assert (row["status"], row["units"]) == ("live", 1)  # the dropped units are counted nowhere

        _tmsr_release(tms, run.sink)
        tms.until(lambda: run.sink.closed, "the close let go")
        assert tms.released == [stream_id] and tms_quiet(ws, 0.2)

    row = tms.row(session_id, str(stream_id))
    assert (row["status"], row["end_reason"]) == ("ended", "closed")
    assert _tmsr_refusals(tms) == []


def test_the_grace_counts_from_record_off_and_is_not_started_again_after_the_close(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _tmsr_held(tms, monkeypatch)
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        told = _tmsr_recording_then_off(tms, ws, session_id, run)
        time.sleep(0.6)
        _tmsr_release(tms, run.sink)
        tms.until(lambda: run.sink.closed, "the close let go")
        time.sleep(max(0.0, told + _TMSR_GRACE + 0.15 - time.monotonic()))
        ws.send_bytes(_tms_unit())  # past the grace from `record off`, within it from the close

        assert tms_closed(ws) == 4409

    assert _tmsr_refusals(tms) == [4409]


# ------------------------------------------------------------------------------- the poll goes on


def _tmsr_ended_after_release(tms: TmsRig, session_id: uuid.UUID, run: _TmsrRun) -> str:
    """The held close let go: the socket's end waits for it, then ends the row (its reason)."""
    assert run.sink.closing and not run.sink.closed  # the close is still held
    _tmsr_release(tms, run.sink)
    tms.until(lambda: not tms.app.state.bench_media_count, "the socket's end")
    tms.until(lambda: run.sink.closed, "the close let go")
    (row,) = tms.session(session_id)["streams"]
    assert row["status"] == "ended"
    return str(row["end_reason"])


def test_a_token_that_expires_while_an_old_sinks_close_is_held_closes_4401_on_time(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{_TMSR_BOUNDS}.MEDIA_REAUTHORIZE_SECONDS", _TMSR_REAUTH)
    run = _tmsr_held(tms, monkeypatch)
    session_id = tms.start()
    token = make_token(ALICE["sub"], ALICE["email"], expires_in=4)
    expires = float(jwt.decode(token, options={"verify_signature": False})["exp"])

    with tms.socket(session_id) as ws:
        try:
            _tmsr_recording_then_off(tms, ws, session_id, run, {"Authorization": f"Bearer {token}"})
            assert time.time() < expires  # the close is held before the token expires
            wait = expires - time.time() + MEDIA_POLL_SECONDS + _TMSR_REAUTH + _TMSR_SLACK
            assert tms_closed(ws, wait) == 4401
            assert _tmsr_ended_after_release(tms, session_id, run) == "closed"
        finally:
            _tmsr_release(tms, run.sink)

    assert _tmsr_refusals(tms) == []


def test_a_session_that_ends_while_an_old_sinks_close_is_held_closes_1000_on_time(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{_TMSR_BOUNDS}.MEDIA_REAUTHORIZE_SECONDS", _TMSR_REAUTH)
    run = _tmsr_held(tms, monkeypatch)
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        try:
            _tmsr_recording_then_off(tms, ws, session_id, run)
            tms.stop(session_id)
            assert tms_closed(ws, MEDIA_POLL_SECONDS + _TMSR_REAUTH + _TMSR_SLACK) == 1000
            assert _tmsr_ended_after_release(tms, session_id, run) == "session_ended"
        finally:
            _tmsr_release(tms, run.sink)

    assert _tmsr_refusals(tms) == []


class _TmsrFailingSink(_TmsrHeldSink):
    async def close(self) -> None:
        self.closing = True
        raise RuntimeError("a sink that breaks its promise")


def test_an_old_sinks_close_that_fails_is_logged_once_with_the_ids_and_the_socket_lives(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    run = _TmsrRun(_TmsrFailingSink())
    monkeypatch.setattr(tms.app.state.bench_runs, "video_sink", run.video_sink)
    session_id = tms.start()

    def failed() -> list[str]:
        lines = [record.getMessage() for record in caplog.records]
        return [line for line in lines if "sink close failed" in line]

    with caplog.at_level(logging.WARNING, logger="solus_api.livebench.media_socket"):
        with tms.socket(session_id) as ws:
            stream_id = _tms_stream_id(tms.opened(ws))
            run.on = True
            assert tms_next(ws, 1.5) == _TMSR_ON
            run.on = False
            assert tms_next(ws, 1.5) == _TMSR_OFF
            tms.until(lambda: bool(failed()), "the failure logged")
            assert tms_quiet(ws, 0.7)  # a poll passed: the socket lives
            ws.close()
            tms.until(lambda: not tms.app.state.bench_media_count, "the socket's end")

    assert failed() == [
        f"media socket sink close failed: session={session_id} stream={stream_id} "
        "error=RuntimeError"
    ]
    assert tms.row(session_id, str(stream_id))["end_reason"] == "closed"


# ------------------------------------------------------------------------------- the last upload


class _TmsrHeldUpload:
    """Every run video upload held until the test lets it go (the real filing after)."""

    def __init__(self) -> None:
        self.entered, self.gate = 0, asyncio.Event()

    def patch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        real = _RvrVideo.upload

        async def held(video: _RvrVideo, closed: VideoSegmentClosed) -> Any:
            self.entered += 1
            await self.gate.wait()
            return await real(video, closed)

        monkeypatch.setattr(_RvrVideo, "upload", held)


async def _tmsr_stop_run(tms: TmsRig, run_id: str) -> int:
    async with AsyncClient(transport=ASGITransport(app=tms.app), base_url="http://test") as client:
        response = await client.post(tms.url("runs", run_id, "stop"), headers=_TMS_ALICE)
    return response.status_code


def test_a_socket_that_ends_while_an_old_sinks_close_waits_never_cancels_its_last_upload(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2 to R4: the run is stopped, its last segment's upload is held, the poll drops the sink
    (`record off`) and the app quits while that close waits: the segment is still filed."""
    upload = _TmsrHeldUpload()
    upload.patch(monkeypatch)
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        stream_id = _tms_stream_id(tms.opened(ws))
        run_id = _tms_recording(tms, ws, session_id)
        _tms_units(ws, 2)
        tms.until(lambda: tms.conn(session_id).streams.rows()[-1].units == 2, "2 units taken")
        stopping = tms.portal.start_task_soon(_tmsr_stop_run, tms, run_id)
        tms.until(lambda: upload.entered == 1, "the last upload held")
        assert tms_next(ws, 2.0) == _TMSR_OFF
        time.sleep(0.2)  # the old sink's close waits on the held upload

        ws.close()  # the app quits
        tms.until(lambda: tms.released == [stream_id], "the sink released")
        time.sleep(0.3)  # the socket's end has reached the close's waiter
        tms.call(_tmsr_set(upload.gate))
        assert stopping.result(timeout=10) == 200
        tms.until(lambda: not tms.app.state.bench_media_count, "the socket's end")

    data = tms.client.get(tms.url("runs", run_id), headers=_TMS_ALICE).json()["data"]
    cameras = [row for row in data["manifest"]["sensors"] if row["kind"] == "camera"]
    assert sum(row["segment"]["frame_count"] for row in cameras) == 2 and tms.sensor_rows() == 1
    recording = data["recording"]
    assert (recording["sensor_dropped"], recording["sensor_gaps"]) == (0, [])
    assert tms.row(session_id, str(stream_id))["end_reason"] == "closed"


def _tmsr_set(event: asyncio.Event) -> Any:
    async def release() -> None:
        event.set()

    return release


# ------------------------------------------------------------------------------- a direct turn


class _TmsrTurns:
    """`video_sink` answering run A's sink, then run B's (`at`), with no poll between."""

    def __init__(self, *sinks: _TmsrHeldSink) -> None:
        self.sinks, self.at = sinks, -1

    def video_sink(self, session_id: uuid.UUID, stream: SessionStreamOut) -> _TmsrHeldSink | None:
        return self.sinks[self.at] if self.at >= 0 else None


def test_a_direct_turn_from_one_runs_sink_to_the_next_is_off_then_on_and_never_4409(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R12: run A files and run B starts within one poll, A's close held, the last `record off`
    long past: the app reads `record off` then `record on`, and its next unit reaches B."""
    monkeypatch.setattr(f"{_TMSR_BOUNDS}.MEDIA_RECORD_OFF_GRACE_SECONDS", _TMSR_GRACE)
    first, second = _TmsrHeldSink(), _TmsrHeldSink()
    turns = _TmsrTurns(first, second)
    monkeypatch.setattr(tms.app.state.bench_runs, "video_sink", turns.video_sink)
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        stream_id = _tms_stream_id(tms.opened(ws))
        turns.at = 0
        assert tms_next(ws, 1.5) == _TMSR_ON
        ws.send_bytes(_tms_unit())
        tms.until(lambda: first.taken == 1, "the unit taken by A")
        time.sleep(_TMSR_GRACE + 0.2)  # the grace of `opened` is long past

        turns.at = 1
        assert tms_next(ws, 1.5) == _TMSR_OFF
        assert tms_next(ws, 1.5) == _TMSR_ON
        ws.send_bytes(_tms_unit())  # the new encoder's first unit
        tms.until(lambda: second.taken == 1, "the unit taken by B")
        assert first.closing and not first.closed and first.taken == 1
        assert tms_quiet(ws, 0.3) and tms.adopted == [stream_id, stream_id]

        _tmsr_release(tms, first)
        _tmsr_release(tms, second)
        ws.close()
        tms.until(lambda: not tms.app.state.bench_media_count, "the socket's end")

    row = tms.row(session_id, str(stream_id))
    assert (row["end_reason"], row["units"]) == ("closed", 2)
    assert _tmsr_refusals(tms) == []
