"""SOLUSDEV-330 P5 review round 2, from the second live pass (B4-stream-rest): a camera the person
takes off the bench raises no `stream_gap`, through the routes, the media socket and the real
rules (`SIGNAL_RULES`), on the camera acceptance's rig (`test_bench_camera_acceptance.bca`).

Two cameras of one robot in one `local_media` session. The app closes the second camera's socket
`1000` (its part left the bench): no rule judges it, while the first, open and silent, is judged
as before and raises its gap. A new socket of the second opens with no new start and it is judged
again: closed `4000` (`capture ended`), its gap is raised. A socket that just drops (`1006`)
raises the gap as before. No camera, no device, no network; the one scripted model adapter.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from solus_api.graph.codec import to_wire
from solus_api.graph.packet import TelemetryPacket
from solus_api.models import GraphEntity, utcnow
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.testclient import WebSocketTestSession
from test_media_socket_bounds import _tmsb_two_cameras
from test_media_socket_record_turns import _tmsr_set, _TmsrHeldUpload

# Siblings under acceptance/: pytest puts this directory on sys.path; mypy (whose path holds
# tests/, not tests/acceptance/) resolves them through the `acceptance` namespace package.
# `_no_real_provider` is autouse, in this module too.
if TYPE_CHECKING:
    from acceptance.test_bench_camera_acceptance import (
        _BCA_FPS,
        _BCA_PERIOD,
        _bca_cameras,
        _bca_poll,
        _bca_units,
        _BcaRig,
        tms_next,
    )
    from acceptance.test_bench_camera_acceptance import bca as bca
    from acceptance.test_sim_acceptance import _no_real_provider as _no_real_provider
else:
    from test_bench_camera_acceptance import (
        _BCA_FPS,
        _BCA_PERIOD,
        _bca_cameras,
        _bca_poll,
        _bca_units,
        _BcaRig,
        tms_next,
    )
    from test_bench_camera_acceptance import bca as bca
    from test_sim_acceptance import _no_real_provider as _no_real_provider


def _bcr_gapped(bca: _BcaRig, session_id: uuid.UUID) -> set[uuid.UUID]:
    """The parts the session's `stream_gap` findings are about."""
    project, bucket = bca.rig.project_id, str(session_id)

    async def read(db: AsyncSession) -> set[uuid.UUID]:
        rows = await db.scalars(select(GraphEntity).where(GraphEntity.project_id == project))
        return {
            uuid.UUID(subject)
            for row in rows
            if row.attrs.get("rule_id") == "stream_gap"
            and row.attrs.get("evidence", {}).get("session_id") == bucket
            for subject in row.attrs.get("subjects", ())
        }

    gapped: set[uuid.UUID] = bca.rig.db(read)
    return gapped


def _bcr_silence(bca: _BcaRig, session_id: uuid.UUID) -> None:
    """Three ticks, each a second further on the evaluator's clock: past every camera's timeout."""
    for _ in range(3):
        bca.ahead += timedelta(seconds=1)
        bca.tick(session_id)


def _bcr_close(
    bca: _BcaRig, ws: WebSocketTestSession, session_id: uuid.UUID, stream_id: str, code: int
) -> None:
    """The app's close, read by the socket (its row ended) before the client's exit closes again."""
    ws.close(code, "capture ended" if code == 4000 else None)
    rows = bca.rig.conn(session_id).streams.rows
    bca.rig.until(lambda: any(str(r.stream_id) == stream_id and r.ended_at for r in rows()), "end")


def test_a_camera_taken_off_on_purpose_is_judged_by_no_rule_while_its_twin_is(
    bca: _BcaRig,
) -> None:
    rig = bca.rig
    second, second_key = rig.call(lambda: _tmsb_two_cameras(rig))
    session_id = rig.start(rig.camera, second)
    with rig.socket(session_id) as first:
        rig.opened(first)
        with rig.socket(session_id) as ws:
            stream_id = rig.opened(ws, second)["stream_id"]
            bca.measures(ws, session_id, 15, key=second_key)
            bca.measures(first, session_id, 15)
            bca.tick(session_id)
            _bcr_close(bca, ws, session_id, stream_id, 1000)  # the second camera left the bench

        _bcr_silence(bca, session_id)
        assert _bcr_gapped(bca, session_id) == {rig.camera}  # the open, silent one: a fault

        with rig.socket(session_id) as ws:  # back on the bench: no new start
            stream_id = rig.opened(ws, second)["stream_id"]
            bca.measures(ws, session_id, 15, key=second_key)
            bca.tick(session_id)
            _bcr_close(bca, ws, session_id, stream_id, 4000)  # the camera stopped

        _bcr_silence(bca, session_id)
        assert _bcr_gapped(bca, session_id) == {rig.camera, second}  # judged again
    assert [row["status"] for row in rig.session(session_id)["streams"]].count("live") == 0
    rig.until(lambda: bca.model.calls >= 1, "the narrator's call")
    _bca_poll(lambda: bool(bca.ledger()), "its usage row")  # committed after the answer
    assert set(bca.ledger()) == {"narration"}  # billed to the owner (the ledger's own check)


def _bcr_first_second(
    bca: _BcaRig, ws: WebSocketTestSession, session_id: uuid.UUID, count: int
) -> None:
    """`count` measure packets of a stream's first second, as the app sends them: no
    `frame_rate` (it rates a second of frames first), no `scene_change` (no frame before)."""
    stamps = [bca.stamp + _BCA_PERIOD * n for n in range(count)]
    units = {"brightness": "%", "frame_signature": "id"}
    packets = [
        to_wire(
            TelemetryPacket(
                device_id=bca.rig.key,
                timestamp=at,
                values={"brightness": 50.0, "frame_signature": float(bca.seq + n)},
                units=units,
                seq=bca.seq + n,
            )
        )
        for n, at in enumerate(stamps)
    ]
    bca.stamp, bca.seq = stamps[-1] + _BCA_PERIOD, bca.seq + count
    ws.send_json({"type": "packets", "packets": packets})
    bca.sent[session_id] = total = bca.sent.get(session_id, 0) + count
    bca.rig.until(lambda: bca.rig.ingested(session_id) == total, "the measures")


def test_a_camera_back_from_a_rest_raises_no_gap_before_its_first_frame_rate(
    bca: _BcaRig,
) -> None:
    """Round 3 (T1, T2): its arrivals from before the rest are forgotten, so a channel the new
    stream has not sent yet is not silent for the whole rest; once it stops, its gap is raised."""
    rig = bca.rig
    session_id = rig.start()
    with rig.socket(session_id) as ws:
        stream_id = rig.opened(ws)["stream_id"]
        bca.measures(ws, session_id, 15)  # all four measures
        bca.tick(session_id)
        _bcr_close(bca, ws, session_id, stream_id, 1000)  # taken off the bench

    bca.ahead += timedelta(seconds=60)  # a minute off the bench, every part at rest
    _bcr_silence(bca, session_id)
    assert _bcr_gapped(bca, session_id) == set()

    with rig.socket(session_id) as ws:  # put back
        stream_id = rig.opened(ws)["stream_id"]
        _bcr_first_second(bca, ws, session_id, 4)
        bca.tick(session_id)
        assert _bcr_gapped(bca, session_id) == set()
        bca.measures(ws, session_id, 5)  # its second second: every measure
        bca.tick(session_id)
        _bcr_close(bca, ws, session_id, stream_id, 4000)  # the camera stopped

    _bcr_silence(bca, session_id)
    assert _bcr_gapped(bca, session_id) == {rig.camera}


def test_a_recorded_camera_taken_off_rests_at_once_while_its_last_segment_files(
    bca: _BcaRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 3 (T6 to T9): the last upload of the camera taken off is held; it rests at once, the
    evaluator raises no gap for it while the upload waits, and the segment is still filed."""
    rig, upload = bca.rig, _TmsrHeldUpload()
    upload.patch(monkeypatch)
    second, second_key = rig.call(lambda: _tmsb_two_cameras(rig))
    session_id = rig.start(rig.camera, second)
    with rig.socket(session_id) as first, rig.socket(session_id) as ws:
        rig.opened(first)
        stream_id = rig.opened(ws, second)["stream_id"]
        bca.measures(ws, session_id, 2, key=second_key)
        bca.measures(first, session_id, 2)
        run_id = rig.record(session_id)
        for socket in (first, ws):
            assert tms_next(socket, 1.0) == {"type": "record", "on": True}
        _bca_units(ws, utcnow(), 2 * _BCA_FPS)
        streams = rig.conn(session_id).streams
        rig.until(lambda: [row.units for row in streams.rows()] == [0, 30], "units taken")
        bca.measures(ws, session_id, 15, key=second_key)
        bca.tick(session_id)
        try:
            _bcr_close(bca, ws, session_id, stream_id, 1000)  # its row ends, upload held
            rig.until(lambda: upload.entered >= 1, "its last upload held")
            _bcr_silence(bca, session_id)
            assert _bcr_gapped(bca, session_id) == {rig.camera}  # the open, silent one only
            assert upload.entered == 1 and second not in bca.judges[session_id][1].parts
        finally:
            rig.call(_tmsr_set(upload.gate))
        bca.stop_run(run_id)

    by_key = {row["device_id"]: row for row in _bca_cameras(bca.run(run_id))}
    assert by_key[second_key]["segment"]["frame_count"] == 2 * _BCA_FPS


def test_a_camera_whose_socket_drops_raises_its_gap(bca: _BcaRig) -> None:
    rig = bca.rig
    session_id = rig.start()
    with rig.socket(session_id) as ws:
        stream_id = rig.opened(ws)["stream_id"]
        bca.measures(ws, session_id, 15)
        bca.tick(session_id)
        _bcr_close(bca, ws, session_id, stream_id, 1006)  # no close frame: the link was lost

    _bcr_silence(bca, session_id)
    assert _bcr_gapped(bca, session_id) == {rig.camera}
    assert rig.row(session_id, stream_id)["end_reason"] == "closed"
