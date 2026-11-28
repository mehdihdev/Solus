"""SOLUSDEV-330 P5 review round 3 (C1: T4 to T9, T12; docs/api/bench-sessions.md section 15.3):
the order of a media socket's end, and a direct turn.

A socket's end never waits on an upload before what must happen at once: the adopted sink is
released and its close started (not awaited), the stream row ends, the part rests on the app's
own `1000`, the events are emitted and the server's close code is sent; only then are the held
closes waited for, shielded. So a recorded camera taken off on purpose rests at once (T6 to T9),
and an app that reconnects after a retried code finds no live row of its part (T4, T5). On a
direct turn the new sink takes units only once `record on` went out (T12), and then only from
the first key unit (round 4: U3, U4).
"""

from __future__ import annotations

import asyncio
import time
import uuid

import jwt
import pytest
from conftest import ALICE, make_token
from solus_api.livebench.media_socket import _MsSocket
from solus_api.livebench.media_units import AccessUnit
from solus_api.livebench.session_stream_types import MEDIA_POLL_SECONDS
from starlette.testclient import WebSocketTestSession
from test_media_socket import (
    _TMS_ALICE,
    TmsRig,
    _tms_recording,
    _tms_stream_id,
    _tms_unit,
    _tms_units,
    tms_closed,
    tms_next,
    tms_quiet,
)
from test_media_socket import tms as tms
from test_media_socket_record_turns import (
    _TMSR_BOUNDS,
    _TMSR_OFF,
    _TMSR_ON,
    _TMSR_REAUTH,
    _TMSR_SLACK,
    _tmsr_held,
    _tmsr_opened_as,
    _tmsr_refusals,
    _tmsr_release,
    _tmsr_set,
    _tmsr_stop_run,
    _TmsrHeldSink,
    _TmsrHeldUpload,
    _TmsrTurns,
)
from test_media_socket_rest import _tmsrest_ended, _tmsrest_send, _tmsrest_view


@pytest.mark.parametrize("code", [1000, 4000], ids=["on-purpose", "capture-ended"])
def test_a_recorded_cameras_row_ends_at_once_and_it_rests_on_1000_while_its_close_is_held(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    """T6 to T9: the sink's close is held; the row ends and the part rests (`1000`) at once."""
    run = _tmsr_held(tms, monkeypatch)
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        stream_id = _tms_stream_id(tms.opened(ws))
        _tmsrest_send(tms, ws, session_id, tms.key)
        view = _tmsrest_view(tms)
        run.on = True
        assert tms_next(ws, 1.5) == _TMSR_ON
        ws.send_bytes(_tms_unit())
        tms.until(lambda: run.sink.taken == 1, "the unit taken")
        try:
            ws.close(code, "capture ended" if code == 4000 else None)
            tms.until(_tmsrest_ended(tms, session_id, str(stream_id)), "the row's end, held")
            assert run.sink.closing and not run.sink.closed  # its close still waits
            assert (tms.camera in view.parts) is (code == 4000)  # a fault stays judged
            row = tms.row(session_id, str(stream_id))
            assert (row["end_reason"], row["units"]) == ("closed", 1)  # final at the end
        finally:
            _tmsr_release(tms, run.sink)
        tms.until(lambda: run.sink.closed, "the close let go")
        tms.until(lambda: not tms.app.state.bench_media_count, "the socket's end")

    assert tms.released == [stream_id]  # released once
    assert _tmsr_refusals(tms) == []


def test_an_app_that_reopens_after_4401_while_an_old_upload_waits_is_opened_not_refused(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T4, T5: the run stops, its last upload is held, the token expires (`4401`): the row ends
    at once, so the app's retry is `opened` (no `4422`), and the segment is still filed."""
    monkeypatch.setattr(f"{_TMSR_BOUNDS}.MEDIA_REAUTHORIZE_SECONDS", _TMSR_REAUTH)
    upload = _TmsrHeldUpload()
    upload.patch(monkeypatch)
    session_id = tms.start()
    token = make_token(ALICE["sub"], ALICE["email"], expires_in=6)
    expires = float(jwt.decode(token, options={"verify_signature": False})["exp"])

    with tms.socket(session_id) as ws:
        answer = _tmsr_opened_as(tms, ws, {"Authorization": f"Bearer {token}"})
        stream_id = _tms_stream_id(answer)
        run_id = _tms_recording(tms, ws, session_id)
        _tms_units(ws, 2)
        tms.until(lambda: tms.conn(session_id).streams.rows()[-1].units == 2, "2 units taken")
        stopping = tms.portal.start_task_soon(_tmsr_stop_run, tms, run_id)
        try:
            tms.until(lambda: upload.entered == 1, "the last upload held")
            assert tms_next(ws, 2.0) == _TMSR_OFF
            assert time.time() < expires  # the upload is held before the token expires
            wait = expires - time.time() + MEDIA_POLL_SECONDS + _TMSR_REAUTH + _TMSR_SLACK
            assert tms_closed(ws, wait) == 4401
            tms.until(_tmsrest_ended(tms, session_id, str(stream_id)), "the row's end, held")
            with tms.socket(session_id) as again:  # the app's retry, with a fresh token
                assert tms.opened(again)["stream_id"] != str(stream_id)
            assert upload.entered == 1 and not stopping.done()  # the upload still waits
        finally:
            tms.call(_tmsr_set(upload.gate))
        assert stopping.result(timeout=10) == 200
        tms.until(lambda: not tms.app.state.bench_media_count, "the sockets' end")

    data = tms.client.get(tms.url("runs", run_id), headers=_TMS_ALICE).json()["data"]
    cameras = [row for row in data["manifest"]["sensors"] if row["kind"] == "camera"]
    assert sum(row["segment"]["frame_count"] for row in cameras) == 2 and tms.sensor_rows() == 1
    assert tms.row(session_id, str(stream_id))["end_reason"] == "closed"
    assert _tmsr_refusals(tms) == []


def test_on_a_direct_turn_a_unit_before_record_on_reaches_neither_sink(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T12: `record on` of the turn is held; the old encoder's unit read meanwhile changes
    neither sink's counts nor the row; the first unit after `record on` reaches the new sink."""
    first, second = _TmsrHeldSink(), _TmsrHeldSink()
    turns = _TmsrTurns(first, second)
    monkeypatch.setattr(tms.app.state.bench_runs, "video_sink", turns.video_sink)
    gate, read = asyncio.Event(), [0]
    send, take = _MsSocket._send, _MsSocket._take

    async def held(socket: _MsSocket, payload: dict[str, object]) -> None:
        if payload == _TMSR_ON and turns.at == 1:
            await gate.wait()
        await send(socket, payload)

    def counted(socket: _MsSocket, unit: AccessUnit) -> None:
        read[0] += 1
        take(socket, unit)

    monkeypatch.setattr(_MsSocket, "_send", held)
    monkeypatch.setattr(_MsSocket, "_take", counted)
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        try:
            stream_id = str(_tms_stream_id(tms.opened(ws)))
            turns.at = 0
            assert tms_next(ws, 1.5) == _TMSR_ON
            ws.send_bytes(_tms_unit())
            tms.until(lambda: first.taken == 1, "the unit taken by A")

            turns.at = 1
            assert tms_next(ws, 1.5) == _TMSR_OFF
            ws.send_bytes(_tms_unit(key=False))  # the old encoder's unit, in flight
            tms.until(lambda: read[0] == 2, "the unit read")
            assert (first.taken, second.taken) == (1, 0)
            assert tms.row(session_id, stream_id)["units"] == 1

            tms.call(_tmsr_set(gate))
            assert tms_next(ws, 1.5) == _TMSR_ON
            ws.send_bytes(_tms_unit())  # the new encoder's first unit
            tms.until(lambda: second.taken == 1, "the unit taken by B")
            assert first.taken == 1 and tms.row(session_id, stream_id)["units"] == 2
        finally:  # a failure above never leaves a close held under the rig's teardown
            for held_close in (gate, first.held, second.held):
                tms.call(_tmsr_set(held_close))
        ws.close()
        tms.until(lambda: not tms.app.state.bench_media_count, "the socket's end")

    assert _tmsr_refusals(tms) == []
    assert tms.released == [uuid.UUID(stream_id)] * 2  # A at the turn, B at the end


# ------------------------------------------------------------------------------- the first key


class _TmseoGapSink(_TmsrHeldSink):
    """A held sink that also keeps the `gap` frames handed to it."""

    def __init__(self) -> None:
        super().__init__()
        self.gaps: list[int] = []

    def gap(self, from_us: int, to_us: int, count: int) -> None:
        self.gaps.append(count)


def _tmseo_turned(
    tms: TmsRig, ws: WebSocketTestSession, turns: _TmsrTurns, first: _TmsrHeldSink
) -> str:
    """Run A records one unit, then turns to run B in one poll; the app read both frames (no
    send held): the stream's id."""
    stream_id = str(_tms_stream_id(tms.opened(ws)))
    turns.at = 0
    assert tms_next(ws, 1.5) == _TMSR_ON
    ws.send_bytes(_tms_unit())
    tms.until(lambda: first.taken == 1, "the unit taken by A")
    turns.at = 1
    assert tms_next(ws, 1.5) == _TMSR_OFF
    assert tms_next(ws, 1.5) == _TMSR_ON
    return stream_id


def _tmseo_gap(count: int) -> dict[str, object]:
    now_us = time.time_ns() // 1000
    return {"type": "gap", "from_us": now_us - 1000, "to_us": now_us, "count": count}


def test_after_a_direct_turn_the_new_sink_takes_nothing_until_the_first_key_unit(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U3, U4: no send held. After `record on` went out, the old encoder's delta and `gap` in
    flight reach neither sink nor the row; the first key unit does, and all after it."""
    first, second = _TmseoGapSink(), _TmseoGapSink()
    turns = _TmsrTurns(first, second)
    monkeypatch.setattr(tms.app.state.bench_runs, "video_sink", turns.video_sink)
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        try:
            stream_id = _tmseo_turned(tms, ws, turns, first)
            ws.send_bytes(_tms_unit(key=False))  # the old encoder's delta, in flight
            ws.send_json(_tmseo_gap(2))  # and its gap
            ws.send_bytes(_tms_unit())  # the new encoder's first unit: a key
            tms.until(lambda: second.taken >= 1, "the key taken by B")
            assert (first.taken, second.taken, second.gaps, first.gaps) == (1, 1, [], [])
            assert tms.row(session_id, stream_id)["units"] == 2

            ws.send_json(_tmseo_gap(3))
            ws.send_bytes(_tms_unit(key=False))  # a delta after the key is taken
            tms.until(lambda: second.taken == 2, "the delta taken by B")
            assert (second.gaps, first.taken) == ([3], 1)
            assert tms.row(session_id, stream_id)["units"] == 3
        finally:
            for held_close in (first.held, second.held):
                tms.call(_tmsr_set(held_close))
        ws.close()
        tms.until(lambda: not tms.app.state.bench_media_count, "the socket's end")

    assert _tmsr_refusals(tms) == []


@pytest.mark.parametrize("key", [True, False], ids=["a-late-key-is-taken", "a-delta-is-4409"])
def test_past_the_grace_after_a_direct_turn_a_key_is_taken_and_a_delta_closes_4409(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch, key: bool
) -> None:
    """U3, U4: the grace is zero. The check for the first key comes before the grace's: a new
    encoder that starts late is taken; a delta before any key is video while not recording."""
    monkeypatch.setattr(f"{_TMSR_BOUNDS}.MEDIA_RECORD_OFF_GRACE_SECONDS", 0.0)
    first, second = _TmsrHeldSink(), _TmsrHeldSink()
    turns = _TmsrTurns(first, second)
    monkeypatch.setattr(tms.app.state.bench_runs, "video_sink", turns.video_sink)
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        try:
            stream_id = _tmseo_turned(tms, ws, turns, first)
            time.sleep(0.05)  # past the grace from `record off`
            ws.send_bytes(_tms_unit(key=key))
            if key:
                tms.until(lambda: second.taken == 1, "the late key taken by B")
                assert tms_quiet(ws, 0.3) and tms.row(session_id, stream_id)["units"] == 2
            else:
                assert tms_closed(ws) == 4409
                assert second.taken == 0 and tms.row(session_id, stream_id)["units"] == 1
        finally:
            for held_close in (first.held, second.held):
                tms.call(_tmsr_set(held_close))
        if key:
            ws.close()
        tms.until(lambda: not tms.app.state.bench_media_count, "the socket's end")

    assert _tmsr_refusals(tms) == ([] if key else [4409])
