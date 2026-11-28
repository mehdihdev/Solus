"""SOLUSDEV-330 P5-15 (P5 spec 1.2, 1.10; docs/api/bench-sessions.md section 15.3): the media
socket, `WS /ws/v1/bench/sessions/{session_id}/media`, one socket per camera stream.

The owner of a `local_media` session authenticates, opens one camera's stream and reads `opened`
with the camera's device key; measure packets go through the session's pump into the one ingest;
access units go to a run's video sink only while a run records the session (`record` on and
off), and the stream row grows by what the sink took. The socket's close ends the row and the
session's stop closes the socket.

Starlette's `TestClient` drives the socket on one shared portal, so the session's pump, the
run capture and every request live on one event loop; the database is the app's own (a NullPool
engine, `make_app`). No camera, no device, no model call: units are synthetic.
"""

from __future__ import annotations

import contextlib
import json
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

import anyio
import anyio.from_thread
import pytest
from conftest import ALICE, BOB, bearer
from fastapi import FastAPI
from fixtures.camera_part import camera_part
from httpx import ASGITransport, AsyncClient
from solus_api.graph.codec import to_wire
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.local_media import LOCAL_MEDIA, LocalMediaConnection
from solus_api.livebench.media_units import AccessUnit, VideoSink, pack_unit
from solus_api.livebench.runs.video_segment_writer import VideoSegmentWriter
from solus_api.livebench.session_stream_types import MEDIA_CODEC
from solus_api.livebench.sessions import SessionManager, SessionView
from solus_api.models import Artifact, DataEvent, GraphEntity, User
from solus_api.services.artifacts import RUN_SENSOR_TOOL
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.testclient import TestClient, WebSocketTestSession
from test_in_graph import _Team, _team
from test_local_media import _TlmParked
from test_media_units import _TMU_IDR, _TMU_PPS, _TMU_SLICE, _TMU_SPS

_TMS_WAIT = 5.0
_TMS_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_TMS_KEY_PAYLOAD = _TMU_SPS + _TMU_PPS + _TMU_IDR
#: Minted at import, so they must outlive the whole test session (a full run can pass the hour).
_TMS_ALICE = bearer(**ALICE, expires_in=86_400)
_TMS_BOB = bearer(**BOB, expires_in=86_400)
_T = TypeVar("_T")


def _tms_us(at: datetime) -> int:
    return (at - _TMS_EPOCH) // timedelta(microseconds=1)


def _tms_unit(
    at: datetime | None = None, *, key: bool = True, payload: bytes | None = None
) -> bytes:
    """One binary frame: a key unit (SPS, PPS, IDR) or a delta slice, stamped `at` (now)."""
    body = payload if payload is not None else (_TMS_KEY_PAYLOAD if key else _TMU_SLICE)
    stamp = _tms_us(at or datetime.now(UTC))
    return pack_unit(AccessUnit(key=key, capture_us=stamp, payload=body, nal_types=()))


def _tms_packets(key: str, count: int = 1, at: datetime | None = None) -> dict[str, Any]:
    """A `packets` frame of `count` measure packets of device `key`, 200 ms apart from `at`."""
    start = at or datetime.now(UTC)
    packets = [
        to_wire(
            TelemetryPacket(
                device_id=key,
                timestamp=start + timedelta(milliseconds=200 * n),
                values={"brightness": 40.0 + n, "frame_rate": 15.0},
                units={"brightness": "%", "frame_rate": "Hz"},
                seq=n,
            )
        )
        for n in range(count)
    ]
    return {"type": "packets", "packets": packets}


def _tms_open(part_id: uuid.UUID, **extra: Any) -> dict[str, Any]:
    body = {
        "type": "open",
        "part_id": str(part_id),
        "kind": "video",
        "codec": MEDIA_CODEC,
        "width": 640,
        "height": 360,
        "fps": 15,
    }
    return {**body, **extra}


def _tms_token(headers: dict[str, str]) -> str:
    return headers["Authorization"].removeprefix("Bearer ")


def tms_next(ws: WebSocketTestSession, timeout: float = _TMS_WAIT) -> dict[str, Any] | int:
    """The socket's next message: a JSON text frame, or the close code once it closed. Raises
    `TimeoutError` when nothing comes within `timeout` seconds."""

    async def receive() -> Any:
        with anyio.fail_after(timeout):
            return await ws._send_rx.receive()

    message = ws.portal.call(receive)
    if message["type"] == "websocket.close":
        return int(message.get("code", 1000))
    decoded: dict[str, Any] = json.loads(message["text"])
    return decoded


def tms_closed(ws: WebSocketTestSession, timeout: float = _TMS_WAIT) -> int:
    """The close code the socket ends with; every text frame before it is skipped."""
    while True:
        message = tms_next(ws, timeout)
        if isinstance(message, int):
            return message


def tms_quiet(ws: WebSocketTestSession, seconds: float) -> bool:
    """True when the socket sends nothing (and does not close) within `seconds`."""
    try:
        tms_next(ws, seconds)
    except TimeoutError:
        return True
    return False


@dataclass
class TmsRig:
    """One app on one portal: Alice (the camera's onboarder) and Bob (a member) in one team."""

    app: FastAPI
    client: TestClient
    portal: anyio.from_thread.BlockingPortal
    team: _Team
    camera: uuid.UUID
    key: str
    judge: Callable[[SessionView], Any]
    views: list[SessionView] = field(default_factory=list)
    adopted: list[uuid.UUID] = field(default_factory=list)
    released: list[uuid.UUID] = field(default_factory=list)

    @property
    def project_id(self) -> uuid.UUID:
        return self.team.project_id

    def url(self, *parts: str) -> str:
        return self.team.url("bench", *parts)

    def call(self, work: Callable[[], Awaitable[_T]]) -> _T:
        return self.portal.call(work)

    def db(self, work: Callable[[AsyncSession], Awaitable[_T]]) -> _T:
        """`work` on one session of the app's own database, committed."""

        async def run() -> _T:
            async with self.app.state.sessionmaker() as session:
                result = await work(session)
                await session.commit()
                return result

        return self.portal.call(run)

    def until(self, condition: Callable[[], bool], what: str, seconds: float = _TMS_WAIT) -> None:
        """Wait (on the test's thread) until `condition`, read on the app's loop, holds."""
        deadline = time.monotonic() + seconds
        while not self.portal.call(_tms_sync(condition)):
            assert time.monotonic() < deadline, f"timed out waiting for {what}"
            time.sleep(0.02)

    def start(self, *part_ids: uuid.UUID, headers: dict[str, str] | None = None) -> uuid.UUID:
        body = {
            "mode": "real",
            "config": {
                "provider": LOCAL_MEDIA,
                "part_ids": [str(p) for p in part_ids or (self.camera,)],
            },
        }
        response = self.client.post(self.url("sessions"), headers=headers or _TMS_ALICE, json=body)
        assert response.status_code in (200, 201), response.text
        return uuid.UUID(response.json()["data"]["id"])

    def stop(self, session_id: uuid.UUID) -> None:
        response = self.client.post(
            self.url("sessions", str(session_id), "stop"), headers=_TMS_ALICE
        )
        assert response.status_code == 200, response.text

    def session(self, session_id: uuid.UUID) -> dict[str, Any]:
        response = self.client.get(self.url("sessions", str(session_id)), headers=_TMS_ALICE)
        assert response.status_code == 200, response.text
        data: dict[str, Any] = response.json()["data"]
        return data

    def row(self, session_id: uuid.UUID, stream_id: str) -> dict[str, Any]:
        rows: list[dict[str, Any]] = self.session(session_id)["streams"]
        (row,) = [r for r in rows if r["stream_id"] == stream_id]
        return row

    def conn(self, session_id: uuid.UUID) -> LocalMediaConnection:
        conn = self.app.state.bench_media.get(self.project_id, session_id)
        assert isinstance(conn, LocalMediaConnection)
        return conn

    def ingested(self, session_id: uuid.UUID) -> int:
        manager: SessionManager = self.app.state.bench_sessions
        return int(manager.get(self.project_id, session_id).counts["ingested"])

    @contextlib.contextmanager
    def socket(self, session_id: uuid.UUID, query: str = "") -> Iterator[WebSocketTestSession]:
        with self.client.websocket_connect(
            f"/ws/v1/bench/sessions/{session_id}/media{query}"
        ) as ws:
            yield ws

    def auth(
        self,
        ws: WebSocketTestSession,
        headers: dict[str, str] | None = None,
        project: uuid.UUID | None = None,
    ) -> None:
        ws.send_json(
            {
                "type": "authenticate",
                "token": _tms_token(headers or _TMS_ALICE),
                "project_id": str(project or self.project_id),
            }
        )

    def opened(self, ws: WebSocketTestSession, part_id: uuid.UUID | None = None) -> dict[str, Any]:
        """Authenticate as Alice and open the part's stream (the camera): the `opened` answer."""
        self.auth(ws)
        ws.send_json(_tms_open(part_id or self.camera))
        answer = tms_next(ws)
        assert isinstance(answer, dict) and answer["type"] == "opened", answer
        return answer

    def record(self, session_id: uuid.UUID) -> str:
        """A run recording the session: its id."""
        body = {"session_ids": [str(session_id)], "name": "camera run"}
        response = self.client.post(self.url("runs"), headers=_TMS_ALICE, json=body)
        assert response.status_code == 201, response.text
        return str(response.json()["data"]["id"])

    def events(self, prefix: str = "bench.stream") -> list[tuple[str, dict[str, Any]]]:
        async def read(session: AsyncSession) -> list[tuple[str, dict[str, Any]]]:
            rows = await session.scalars(
                select(DataEvent)
                .where(DataEvent.event_type.like(f"{prefix}%"))
                .order_by(DataEvent.created_at, DataEvent.id)
            )
            return [(row.event_type, dict(row.payload)) for row in rows]

        return self.db(read)

    def sensor_rows(self) -> int:
        async def count(session: AsyncSession) -> int:
            found = await session.scalar(
                select(func.count())
                .select_from(Artifact)
                .where(Artifact.source_tool == RUN_SENSOR_TOOL)
            )
            return int(found or 0)

        return self.db(count)


def _tms_sync(condition: Callable[[], bool]) -> Callable[[], Awaitable[bool]]:
    async def read() -> bool:
        return condition()

    return read


async def _tms_setup(app: FastAPI) -> tuple[_Team, uuid.UUID, str]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        team = await _team(client, _TMS_ALICE, _TMS_BOB)
        camera, key = await camera_part(client, team.project_id, _TMS_ALICE)
    async with app.state.sessionmaker() as session:
        await session.execute(update(User).values(data_collection_consent=True))
        await session.commit()
    return team, camera, key


async def _tms_teardown(app: FastAPI) -> None:
    await app.state.bench_runs.aclose()
    await app.state.write_ups.aclose()  # while it still has no model
    await app.state.bench_sessions.aclose_all()


def _tms_spies(rig: TmsRig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every sink the connection adopts and releases, by stream id, in order."""
    adopt, release = LocalMediaConnection.adopt_sink, LocalMediaConnection.release_sink

    def adopted(conn: LocalMediaConnection, stream_id: uuid.UUID, sink: VideoSink) -> None:
        rig.adopted.append(stream_id)
        adopt(conn, stream_id, sink)

    def released(conn: LocalMediaConnection, stream_id: uuid.UUID) -> None:
        rig.released.append(stream_id)
        release(conn, stream_id)

    monkeypatch.setattr(LocalMediaConnection, "adopt_sink", adopted)
    monkeypatch.setattr(LocalMediaConnection, "release_sink", released)


@pytest.fixture
def tms(
    make_app: Callable[..., FastAPI], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[TmsRig]:
    app = make_app(
        artifact_local_root=str(tmp_path / "artifacts"),
        bench_recording_spool_dir=tmp_path / "spool",
    )
    monkeypatch.setattr(app.state.write_ups, "complete", None)  # no model is ever called
    with anyio.from_thread.start_blocking_portal() as portal:
        client = TestClient(app)
        client.portal = portal
        team, camera, key = portal.call(_tms_setup, app)
        manager: SessionManager = app.state.bench_sessions
        real = manager._evaluator_factory
        assert real is not None
        rig = TmsRig(app, client, portal, team, camera, key, real)
        monkeypatch.setattr(manager, "_evaluator_factory", lambda view: _TlmParked(rig.views, view))
        _tms_spies(rig, monkeypatch)
        try:
            yield rig
        finally:
            portal.call(_tms_teardown, app)


def _tms_stream_id(answer: dict[str, Any]) -> uuid.UUID:
    return uuid.UUID(answer["stream_id"])


# ------------------------------------------------------------------------------- open


def test_the_owner_opens_a_stream_and_reads_its_device_key(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        answer = tms.opened(ws)

        assert set(answer) == {"type", "stream_id", "device_id", "record"}
        assert (answer["device_id"], answer["record"]) == (tms.key, False)
        row = tms.row(session_id, answer["stream_id"])
        assert (row["part_id"], row["device_id"], row["status"]) == (
            str(tms.camera),
            tms.key,
            "live",
        )
        assert (row["units"], row["bytes"], row["width"], row["height"]) == (0, 0, 640, 360)
        assert tms.session(session_id)["link"] == "streaming"
        (opened,) = [payload for kind, payload in tms.events() if kind == "bench.stream_opened"]
        assert opened == {
            "session_id": str(session_id),
            "stream_id": answer["stream_id"],
            "kind": "video",
            "codec": MEDIA_CODEC,
        }  # ids and words only


def test_measure_packets_reach_the_session_and_its_checks(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        tms.opened(ws)
        ws.send_json(_tms_packets(tms.key, 5))
        tms.until(lambda: tms.ingested(session_id) == 5, "5 measures ingested")

        record = tms.session(session_id)
        assert record["device_ids"] == [tms.key] and record["part_ids"] == [str(tms.camera)]
        view = tms.views[-1]
        tms.call(lambda: tms.judge(view).tick(view))
        checks = tms.client.get(tms.url("sessions", str(session_id), "checks"), headers=_TMS_ALICE)
        assert checks.status_code == 200, checks.text
        (part,) = checks.json()["data"]["parts"]
        unmet = {(row["rule_id"], row["name"]) for row in part["unmet"]}
        assert ("sensor_out_of_range", "brightness.limit") in unmet  # the camera's rows


# ------------------------------------------------------------------------------- recording


def _tms_recording(tms: TmsRig, ws: WebSocketTestSession, session_id: uuid.UUID) -> str:
    """Measures first (a run records once something resolved), then a run: `record` on."""
    ws.send_json(_tms_packets(tms.key, 2))
    tms.until(lambda: tms.ingested(session_id) == 2, "the measures")
    run_id = tms.record(session_id)
    assert tms_next(ws, 1.0) == {"type": "record", "on": True}  # within one poll
    return run_id


def _tms_units(ws: WebSocketTestSession, count: int, start: datetime | None = None) -> None:
    at = start or datetime.now(UTC)
    for n in range(count):
        ws.send_bytes(_tms_unit(at + timedelta(milliseconds=100 * n)))


def test_a_run_turns_recording_on_files_the_units_and_turns_it_off(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        stream_id = _tms_stream_id(tms.opened(ws))
        run_id = _tms_recording(tms, ws, session_id)
        assert tms.adopted == [stream_id]  # the sink is the connection's too

        _tms_units(ws, 4)
        tms.until(lambda: tms.conn(session_id).streams.rows()[-1].units == 4, "4 units taken")
        row = tms.row(session_id, str(stream_id))
        assert (row["units"], row["bytes"]) == (4, 4 * len(_TMS_KEY_PAYLOAD))

        stopped = tms.client.post(tms.url("runs", run_id, "stop"), headers=_TMS_ALICE)
        assert stopped.status_code == 200, stopped.text
        assert tms_next(ws, 2.0) == {"type": "record", "on": False}
        tms.until(lambda: tms.released == [stream_id], "the sink released")
        assert tms.row(session_id, str(stream_id))["status"] == "live"

    detail = tms.client.get(tms.url("runs", run_id), headers=_TMS_ALICE)
    assert detail.status_code == 200, detail.text
    data = detail.json()["data"]
    cameras = [row for row in data["manifest"]["sensors"] if row["kind"] == "camera"]
    assert cameras and all(row["device_id"] == tms.key and row["segment"] for row in cameras)
    assert sum(row["segment"]["frame_count"] for row in cameras) == 4
    assert data["recording"]["sensor_bytes"] > 0 and tms.sensor_rows() == len(cameras)


async def _tms_interrupt(session: AsyncSession, run_id: uuid.UUID) -> None:
    """Another process closed the record under this one (P4 V1.2)."""
    record = await session.get(GraphEntity, run_id)
    assert record is not None
    summary = {**record.attrs["summary"], "status": "interrupted"}
    record.attrs = {**record.attrs, "summary": summary}


def test_a_record_closed_elsewhere_turns_recording_off_and_the_stream_lives(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        stream_id = _tms_stream_id(tms.opened(ws))
        run_id = _tms_recording(tms, ws, session_id)
        _tms_units(ws, 2)
        tms.until(lambda: tms.conn(session_id).streams.rows()[-1].units == 2, "2 units taken")

        tms.db(lambda session: _tms_interrupt(session, uuid.UUID(run_id)))

        # one checkpoint (2 s) and one poll (0.5 s)
        assert tms_next(ws, 4.0) == {"type": "record", "on": False}
        tms.until(lambda: tms.released == [stream_id], "the sink released")
        filed = tms.sensor_rows()
        ws.send_bytes(_tms_unit())  # within the grace: dropped quietly
        ws.send_json(_tms_packets(tms.key, 3))  # the measures go on
        tms.until(lambda: tms.ingested(session_id) == 5, "the measures after the close")
        assert tms_quiet(ws, 0.3)
        assert (
            tms.sensor_rows() == filed and tms.row(session_id, str(stream_id))["status"] == "live"
        )


def test_the_session_stopped_while_recording_closes_the_sink_once(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    closes: list[int] = []
    close = VideoSegmentWriter.close

    def counted(writer: VideoSegmentWriter, timeout: float = 30.0) -> Any:
        closes.append(1)
        return close(writer, timeout)

    monkeypatch.setattr(VideoSegmentWriter, "close", counted)
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        stream_id = _tms_stream_id(tms.opened(ws))
        _tms_recording(tms, ws, session_id)
        _tms_units(ws, 2)
        tms.until(lambda: tms.conn(session_id).streams.rows()[-1].units == 2, "2 units taken")

        tms.stop(session_id)  # `aclose` closes the sink first; the socket's close is a no-op

        assert tms_closed(ws) == 1000
    tms.until(lambda: tms.released == [stream_id], "the sink released")
    tms.until(lambda: not tms.app.state.bench_runs.active, "the run filed")
    assert closes == [1]
    assert tms.sensor_rows() >= 1


# ------------------------------------------------------------------------------- reconnects


def test_a_reconnect_opens_a_new_row_and_an_open_beside_a_live_one_is_refused(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as first:
        before = tms.opened(first)
        with tms.socket(session_id) as beside:
            tms.auth(beside)
            beside.send_json(_tms_open(tms.camera))
            assert tms_closed(beside) == 4422
        first.close()
        tms.until(lambda: tms.conn(session_id).streams.rows()[0].status == "ended", "the end")

    with tms.socket(session_id) as again:
        after = tms.opened(again)
        rows = tms.session(session_id)["streams"]

    assert after["stream_id"] != before["stream_id"]
    assert [(row["stream_id"], row["status"]) for row in rows] == [
        (before["stream_id"], "ended"),
        (after["stream_id"], "live"),
    ]
    assert rows[0]["end_reason"] == "closed"


def test_a_unit_with_no_recording_is_dropped_then_closes_after_the_grace(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        opened_at = time.monotonic()
        stream_id = tms.opened(ws)["stream_id"]
        ws.send_bytes(_tms_unit())

        assert tms_quiet(ws, 0.3)  # within 2 s of `opened` with `record` false: dropped
        assert tms.row(session_id, stream_id)["units"] == 0
        time.sleep(max(0.0, 2.1 - (time.monotonic() - opened_at)))
        ws.send_bytes(_tms_unit())
        assert tms_closed(ws) == 4409

    row = tms.row(session_id, stream_id)
    assert (row["status"], row["end_reason"], row["units"]) == ("ended", "refused", 0)


# ------------------------------------------------------------------------------- ends


def test_closing_the_socket_ends_the_stream_closed_and_emits_stream_ended(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        stream_id = tms.opened(ws)["stream_id"]
        ws.close()
        tms.until(lambda: not tms.app.state.bench_media_count, "the counters down")

    row = tms.row(session_id, stream_id)
    assert (row["status"], row["end_reason"]) == ("ended", "closed")
    (ended,) = [payload for kind, payload in tms.events() if kind == "bench.stream_ended"]
    assert ended == {
        "session_id": str(session_id),
        "stream_id": stream_id,
        "reason": "closed",
        "units": 0,
        "bytes": 0,
    }
    assert tms.app.state.bench_media_users == {}
    assert tms.session(session_id)["status"] == "active"


def test_the_sessions_stop_closes_the_socket_1000(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        stream_id = tms.opened(ws)["stream_id"]
        tms.stop(session_id)
        assert tms_closed(ws) == 1000

    row = tms.row(session_id, stream_id)
    assert (row["status"], row["end_reason"]) == ("ended", "session_ended")
    kinds = [kind for kind, _ in tms.events()]
    assert kinds == ["bench.stream_opened", "bench.stream_ended"]  # no refusal
    tms.until(lambda: not tms.app.state.bench_media_count, "the counters down")
