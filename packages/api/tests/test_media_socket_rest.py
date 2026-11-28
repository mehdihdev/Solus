"""SOLUSDEV-330 P5 review round 2, from the second live pass (B4-stream-rest; docs/api/
bench-sessions.md section 15.3): a camera the person stops on purpose is at rest.

The app closes a media socket `1000` when it ends the stream on purpose (the part left the bench,
the page was left, a renew) and `4000` `capture ended` when the camera stopped delivering frames.
A client `1000` on an open stream rests its part: it leaves the live parts the window evaluator
judges (`SessionView.parts`) and stays in the session's record and subject, so a new socket of it
opens with no new start and its first packet makes it live again. A `4000`, a socket that just
drops (`1001`, `1006`, no code) and every server close leave the part judged, as before.

The rig is the media socket's (`test_media_socket.TmsRig`): its evaluator is parked and keeps the
view, whose `parts` the test reads. The rules themselves are the camera acceptance's
(`acceptance/test_bench_camera_rest_acceptance.py`).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

import pytest
from solus_api.livebench.local_media import LocalMediaConnection
from solus_api.livebench.sessions import SessionManager, SessionView
from starlette.testclient import WebSocketTestSession
from test_media_socket import TmsRig, _tms_packets, tms_closed
from test_media_socket import tms as tms
from test_media_socket_bounds import _tmsb_two_cameras


def _tmsrest_view(tms: TmsRig) -> SessionView:
    (view,) = tms.views
    return view


def _tmsrest_two(tms: TmsRig) -> tuple[uuid.UUID, uuid.UUID, str]:
    """A session of two cameras of one robot: its id, the second camera and its key."""
    second, second_key = tms.call(lambda: _tmsb_two_cameras(tms))
    return tms.start(tms.camera, second), second, second_key


def _tmsrest_send(tms: TmsRig, ws: WebSocketTestSession, session_id: uuid.UUID, key: str) -> None:
    """One measure packet of `key`, and wait until the session ingested it."""
    before = tms.ingested(session_id)
    ws.send_json(_tms_packets(key))
    tms.until(lambda: tms.ingested(session_id) == before + 1, "the packet")


def _tmsrest_ended(tms: TmsRig, session_id: uuid.UUID, stream_id: str) -> Callable[[], bool]:
    rows = tms.conn(session_id).streams.rows
    return lambda: any(str(r.stream_id) == stream_id and r.status == "ended" for r in rows())


def _tmsrest_spy(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    """Every key the socket asks the connection to rest after its queue, in order."""
    asked: list[uuid.UUID] = []
    real = LocalMediaConnection.after_queued

    def spy(conn: LocalMediaConnection, key: uuid.UUID, then: Callable[[], object]) -> None:
        asked.append(key)
        real(conn, key, then)

    monkeypatch.setattr(LocalMediaConnection, "after_queued", spy)
    return asked


def test_a_camera_closed_on_purpose_rests_until_a_new_stream_of_it_sends(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_id, second, second_key = _tmsrest_two(tms)
    asked = _tmsrest_spy(monkeypatch)
    with tms.socket(session_id) as steady:
        tms.opened(steady)
        _tmsrest_send(tms, steady, session_id, tms.key)
        with tms.socket(session_id) as ws:
            stream_id = tms.opened(ws, second)["stream_id"]
            _tmsrest_send(tms, ws, session_id, second_key)
            view = _tmsrest_view(tms)
            assert set(view.parts) == {tms.camera, second}

            ws.close(1000)  # the app: its part left the bench
            tms.until(_tmsrest_ended(tms, session_id, stream_id), "the end")

        assert set(view.parts) == {tms.camera} and second not in view.parts
        assert asked == [second]
        assert tms.row(session_id, stream_id)["end_reason"] == "closed"  # as before
        record = tms.session(session_id)
        assert set(record["subject"]["part_ids"]) == {str(tms.camera), str(second)}
        assert set(record["part_ids"]) == {str(tms.camera), str(second)}  # still resolved

        with tms.socket(session_id) as again:  # no new start: the same session
            tms.opened(again, second)
            assert second not in view.parts  # opened, nothing sent yet
            _tmsrest_send(tms, again, session_id, second_key)
            assert set(view.parts) == {tms.camera, second}  # judged again
        manager: SessionManager = tms.app.state.bench_sessions
        assert [s.id for s in manager.list(tms.project_id, status="active")] == [session_id]
        _tmsrest_send(tms, steady, session_id, tms.key)
        assert tms.views == [view]  # one evaluator, one view, all along


@pytest.mark.parametrize(
    "close",
    [
        {"code": 4000, "reason": "capture ended"},  # the camera stopped: a fault
        {"code": 1001},
        {"code": 1006},  # the socket dropped
        {},  # a disconnect with no code reads 1005, never the app's 1000
    ],
    ids=["capture-ended", "going-away", "dropped", "no-code"],
)
def test_a_camera_whose_capture_ended_or_whose_socket_dropped_stays_judged(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch, close: dict[str, object]
) -> None:
    session_id, second, second_key = _tmsrest_two(tms)
    asked = _tmsrest_spy(monkeypatch)
    with tms.socket(session_id) as steady:
        tms.opened(steady)
        _tmsrest_send(tms, steady, session_id, tms.key)
        with tms.socket(session_id) as ws:
            stream_id = tms.opened(ws, second)["stream_id"]
            _tmsrest_send(tms, ws, session_id, second_key)

            ws.send({"type": "websocket.disconnect", **close})
            tms.until(_tmsrest_ended(tms, session_id, stream_id), "the end")

        assert set(_tmsrest_view(tms).parts) == {tms.camera, second}  # B is judged: its gap
        assert asked == []
        assert tms.row(session_id, stream_id)["end_reason"] == "closed"


def test_a_server_close_after_opened_leaves_the_camera_judged(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_id, second, second_key = _tmsrest_two(tms)
    asked = _tmsrest_spy(monkeypatch)
    with tms.socket(session_id) as steady:
        tms.opened(steady)
        _tmsrest_send(tms, steady, session_id, tms.key)
        with tms.socket(session_id) as ws:
            stream_id = tms.opened(ws, second)["stream_id"]
            _tmsrest_send(tms, ws, session_id, second_key)
            ws.send_text("not json")  # the server refuses: 4400
            assert tms_closed(ws) == 4400
            tms.until(_tmsrest_ended(tms, session_id, stream_id), "the end")

        assert set(_tmsrest_view(tms).parts) == {tms.camera, second}
        assert asked == [] and tms.row(session_id, stream_id)["end_reason"] == "refused"
