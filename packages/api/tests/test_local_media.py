"""SOLUSDEV-330 P5-11 (P5 spec 1.4, decision 27): the `local_media` provider.

A camera part on this computer is a real session of provider `local_media`: started by
`POST /bench/sessions` with the camera parts, fed by the media socket through
`LocalMediaConnection.feed`, its measures ingested like any packet (the tap, the plumbing, the
evaluator and a run's capture), its stream rows on the record. Its connection reads connected
until the session ends, so no sweep ends it; ending the session ends its streams and closes
every video sink it was handed.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import uuid
import weakref
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fixtures.camera_part import camera_part
from httpx import AsyncClient, Response
from solus_api.connectors.live import LiveStatus
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench import bench_session_index as index
from solus_api.livebench.local_media import (
    LOCAL_MEDIA,
    LOCAL_MEDIA_QUEUE_MAX,
    LocalMediaConnection,
    LocalMediaRegistry,
)
from solus_api.livebench.media_units import AccessUnit
from solus_api.livebench.session_stream_types import MEDIA_CODEC, MediaOpen, SessionStreamOut
from solus_api.livebench.session_streams import StreamRefusedError
from solus_api.livebench.sessions import SessionManager, SessionView
from solus_api.models import DataEvent, User
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_router import TapConn
from test_in_graph import _Team, _team

_TLM_WAIT = 5.0


class _TlmParked:
    """An evaluator that keeps its view and judges nothing: the test ticks a real one."""

    def __init__(self, views: list[SessionView], view: SessionView) -> None:
        views.append(view)

    def start(self, view: SessionView) -> asyncio.Task[None]:
        return asyncio.create_task(_tlm_parked())


async def _tlm_parked() -> None:
    await asyncio.Event().wait()


@dataclass
class _TlmRig:
    client: AsyncClient
    app: FastAPI
    team: _Team
    headers: dict[str, str]
    camera: uuid.UUID
    key: str
    judge: Callable[[SessionView], Any]
    views: list[SessionView] = field(default_factory=list)

    def url(self, *parts: str) -> str:
        return self.team.url("bench", *parts)

    async def start(self, *part_ids: uuid.UUID) -> Response:
        body = {
            "mode": "real",
            "config": {"provider": LOCAL_MEDIA, "part_ids": [str(p) for p in part_ids]},
        }
        return await self.client.post(self.url("sessions"), headers=self.headers, json=body)

    async def started(self, *part_ids: uuid.UUID) -> uuid.UUID:
        response = await self.start(*(part_ids or (self.camera,)))
        assert response.status_code == 201, response.text
        return uuid.UUID(response.json()["data"]["id"])

    def conn(self, session_id: uuid.UUID) -> LocalMediaConnection:
        conn = self.app.state.bench_media.get(self.team.project_id, session_id)
        assert isinstance(conn, LocalMediaConnection)
        return conn

    async def read(self, session_id: uuid.UUID) -> dict[str, Any]:
        response = await self.client.get(
            self.url("sessions", str(session_id)), headers=self.headers
        )
        assert response.status_code == 200, response.text
        data: dict[str, Any] = response.json()["data"]
        return data


@pytest.fixture
async def tlm(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> AsyncIterator[_TlmRig]:
    team = await _team(client, alice_headers, bob_headers)
    await db.execute(update(User).values(data_collection_consent=True))
    await db.commit()
    camera, key = await camera_part(client, team.project_id, alice_headers)
    manager: SessionManager = app.state.bench_sessions
    real = manager._evaluator_factory
    assert real is not None
    rig = _TlmRig(client, app, team, alice_headers, camera, key, real)
    monkeypatch.setattr(manager, "_evaluator_factory", lambda view: _TlmParked(rig.views, view))
    monkeypatch.setattr(app.state.write_ups, "complete", None)  # no model is ever called
    monkeypatch.setattr(app.state.bench_runs, "spool_dir", tmp_path / "spool")
    yield rig
    await app.state.bench_runs.aclose()
    await app.state.write_ups.aclose()  # while it still has no model
    await manager.aclose_all()


async def _tlm_until(condition: Callable[[], bool], what: str) -> None:
    deadline = asyncio.get_running_loop().time() + _TLM_WAIT
    while not condition():
        assert asyncio.get_running_loop().time() < deadline, f"timed out waiting for {what}"
        await asyncio.sleep(0.01)


def _tlm_packet(key: str, at: datetime, seq: int, **values: float) -> TelemetryPacket:
    units = {"brightness": "%", "frame_rate": "Hz", "frame_signature": "id"}
    return TelemetryPacket(
        device_id=key,
        timestamp=at,
        values=values,
        seq=seq,
        units={name: units[name] for name in values if name in units},
    )


def _tlm_measures(key: str, count: int, *, start: datetime | None = None) -> list[TelemetryPacket]:
    at = start or datetime.now(UTC)
    return [
        _tlm_packet(
            key,
            at + timedelta(milliseconds=200 * n),
            n,
            brightness=40.0 + n,
            frame_rate=15.0,
            frame_signature=float(1000 + n),
        )
        for n in range(count)
    ]


def _tlm_ingested(rig: _TlmRig, session_id: uuid.UUID) -> int:
    record = rig.app.state.bench_sessions.get(rig.team.project_id, session_id)
    return int(record.counts["ingested"])


async def _tlm_events(db: AsyncSession) -> list[str]:
    rows = await db.scalars(
        select(DataEvent.event_type)
        .where(DataEvent.event_type.like("bench.%"))
        .order_by(DataEvent.created_at, DataEvent.id)
    )
    return list(rows)


def _tlm_open(part_id: uuid.UUID) -> MediaOpen:
    return MediaOpen(
        type="open", part_id=part_id, kind="video", codec=MEDIA_CODEC, width=640, height=360, fps=15
    )


class _TlmSink:
    """A video sink that records its close; `fails` makes the close raise."""

    def __init__(self, closed: list[str], name: str, *, fails: bool = False) -> None:
        self.closed, self.name, self.fails = closed, name, fails

    def put(self, unit: AccessUnit) -> bool:
        return True

    def gap(self, from_us: int, to_us: int, count: int) -> None:
        return None

    async def close(self) -> None:
        self.closed.append(self.name)
        if self.fails:
            raise RuntimeError("upload broke")


# ------------------------------------------------------------------------------- starting


async def test_a_start_answers_a_lone_camera_session_of_local_media(
    tlm: _TlmRig, db: AsyncSession
) -> None:
    response = await tlm.start(tlm.camera)

    assert response.status_code == 201, response.text
    data = response.json()["data"]
    assert (data["provider"], data["mode"], data["status"]) == (LOCAL_MEDIA, "real", "active")
    assert data["subject"]["kind"] == "part"
    assert data["subject"]["root_id"] == str(tlm.camera)
    assert data["subject"]["part_ids"] == [str(tlm.camera)]
    assert data["subject"]["name"] == "bench_cam"
    assert data["label"] == "Camera on this computer · bench_cam"
    assert data["robot_entity_id"] == str(tlm.camera)
    assert data["mine"] is True and data["last_summary"] is None and data["device"] is None
    assert data["streams"] == []
    assert data["started_via"] == "bench"
    assert await _tlm_events(db) == ["bench.session_started"]
    assert tlm.conn(uuid.UUID(data["id"])).cameras == {tlm.camera: tlm.key}


async def test_a_second_start_of_the_same_camera_attaches_and_emits_nothing(
    tlm: _TlmRig, db: AsyncSession
) -> None:
    first = await tlm.started()

    again = await tlm.start(tlm.camera)

    assert again.status_code == 200, again.text
    assert again.json()["data"]["id"] == str(first)
    assert again.json()["data"]["mine"] is True
    assert await _tlm_events(db) == ["bench.session_started"]
    assert len(tlm.app.state.bench_sessions.list(tlm.team.project_id, status="active")) == 1


async def test_a_teammates_start_of_the_same_camera_opens_a_session_of_their_own(
    tlm: _TlmRig, bob_headers: dict[str, str]
) -> None:
    """The attach rule is the caller's own sessions only (LM2)."""
    mine = await tlm.started()
    body = {"mode": "real", "config": {"provider": LOCAL_MEDIA, "part_ids": [str(tlm.camera)]}}

    theirs = await tlm.client.post(tlm.url("sessions"), headers=bob_headers, json=body)

    assert theirs.status_code == 201, theirs.text
    assert theirs.json()["data"]["id"] != str(mine)


# ------------------------------------------------------------------------------- one session a root


async def _tlm_robot(rig: _TlmRig, count: int) -> list[tuple[uuid.UUID, str]]:
    """A robot of `count` cameras: each camera's id and device key."""
    robot = await rig.client.post(
        rig.team.url("hardware", "entities"),
        headers={**rig.headers, "Idempotency-Key": str(uuid.uuid4())},
        json={"kind": "robot", "name": "camera rig"},
    )
    assert robot.status_code == 201, robot.text
    parent = uuid.UUID(robot.json()["data"]["entity"]["id"])
    return [
        await camera_part(
            rig.client,
            rig.team.project_id,
            rig.headers,
            name=f"cam_{n}",
            binding=f"BENCH-W{n}",
            parent_id=parent,
        )
        for n in range(count)
    ]


def _tlm_active(rig: _TlmRig) -> list[uuid.UUID]:
    return [
        row.id for row in rig.app.state.bench_sessions.list(rig.team.project_id, status="active")
    ]


async def test_a_start_that_adds_a_camera_of_the_root_widens_the_callers_session(
    tlm: _TlmRig, db: AsyncSession
) -> None:
    """One `local_media` session a root for a person: the new camera joins the connection and
    the session, the answer is that session attached, and no second start is emitted."""
    (cam_a, key_a), (cam_b, key_b) = await _tlm_robot(tlm, 2)
    first = await tlm.started(cam_a)

    widened = await tlm.start(cam_a, cam_b)

    assert widened.status_code == 200, widened.text
    data = widened.json()["data"]
    assert data["id"] == str(first) and data["mine"] is True
    assert data["subject"]["part_ids"] == [str(cam_a), str(cam_b)]
    assert _tlm_active(tlm) == [first]
    assert await _tlm_events(db) == ["bench.session_started"]
    conn = tlm.conn(first)
    assert conn.cameras == {cam_a: key_a, cam_b: key_b}
    assert conn.device_facts == {"stamps": {key_a: "host", key_b: "host"}}
    row = conn.open_stream(_tlm_open(cam_b), datetime.now(UTC))  # a camera of the session now
    assert (row.part_id, row.device_id) == (cam_b, key_b)
    conn.feed([_tlm_packet(key_b, datetime.now(UTC), 0, brightness=3.0)])
    await _tlm_until(lambda: _tlm_ingested(tlm, first) == 1, "the added camera's packet")
    record = await tlm.read(first)  # the session takes the added camera's packets
    assert record["device_ids"] == [key_b] and record["part_ids"] == [str(cam_b)]


async def test_a_ninth_camera_of_the_root_is_refused_and_changes_nothing(tlm: _TlmRig) -> None:
    cameras = await _tlm_robot(tlm, 9)
    first = await tlm.started(*(camera for camera, _ in cameras[:8]))

    refused = await tlm.start(cameras[8][0])

    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "validation_error"
    assert _tlm_active(tlm) == [first]
    assert len((await tlm.read(first))["subject"]["part_ids"]) == 8
    assert tlm.conn(first).cameras == dict(cameras[:8])


async def test_two_concurrent_starts_of_one_camera_give_one_session(
    tlm: _TlmRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start's sweep awaits (a dead session to close, here a sleep), so without the lock
    the second start finds no session yet and opens its own."""
    manager: SessionManager = tlm.app.state.bench_sessions
    sweep = manager._sweep_dead

    async def slow_sweep(project_id: uuid.UUID) -> None:
        await asyncio.sleep(0.05)
        await sweep(project_id)

    monkeypatch.setattr(manager, "_sweep_dead", slow_sweep)

    answers = await asyncio.gather(tlm.start(tlm.camera), tlm.start(tlm.camera))

    assert sorted(answer.status_code for answer in answers) == [200, 201]
    assert len(_tlm_active(tlm)) == 1
    assert await _tlm_events(db) == ["bench.session_started"]


async def test_a_teammates_start_of_the_same_root_opens_their_own_and_widens_nothing(
    tlm: _TlmRig, bob_headers: dict[str, str]
) -> None:
    (cam_a, key_a), (cam_b, _) = await _tlm_robot(tlm, 2)
    mine = await tlm.started(cam_a)
    body = {
        "mode": "real",
        "config": {"provider": LOCAL_MEDIA, "part_ids": [str(cam_a), str(cam_b)]},
    }

    theirs = await tlm.client.post(tlm.url("sessions"), headers=bob_headers, json=body)

    assert theirs.status_code == 201, theirs.text
    assert theirs.json()["data"]["id"] != str(mine)
    assert (await tlm.read(mine))["subject"]["part_ids"] == [str(cam_a)]
    assert tlm.conn(mine).cameras == {cam_a: key_a}


def test_a_start_lock_is_one_per_project_person_and_root_and_is_not_kept_once_free() -> None:
    registry = LocalMediaRegistry()
    project, user, root = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    lock = registry.start_lock(project, user, root)

    assert registry.start_lock(project, user, root) is lock
    assert registry.start_lock(project, uuid.uuid4(), root) is not lock
    assert registry.start_lock(project, user, uuid.uuid4()) is not lock
    kept = weakref.ref(lock)
    del lock
    gc.collect()
    assert kept() is None


# ------------------------------------------------------------------------------- the ingest


async def test_fed_packets_reach_the_tap_the_plumbing_the_checks_and_the_run(
    tlm: _TlmRig,
) -> None:
    session_id = await tlm.started()
    measures = _tlm_measures(tlm.key, 10)
    refused = tlm.conn(session_id).feed(measures[:5])
    await _tlm_until(lambda: _tlm_ingested(tlm, session_id) == 5, "5 packets ingested")
    run = await tlm.client.post(  # a run records once something on the session resolved
        tlm.url("runs"), headers=tlm.headers, json={"session_ids": [str(session_id)], "name": "cam"}
    )
    assert run.status_code == 201, run.text
    run_id = run.json()["data"]["id"]

    refused += tlm.conn(session_id).feed(measures[5:])
    await _tlm_until(lambda: _tlm_ingested(tlm, session_id) == 10, "10 packets ingested")

    assert refused == 0
    record = await tlm.read(session_id)
    assert record["device_ids"] == [tlm.key] and record["part_ids"] == [str(tlm.camera)]
    assert record["last_summary"] is None  # no window summaries are built (LM4)
    (link,) = record["links"]
    assert (link["carrier"], link["source"], link["device_ref"]) == ("local", tlm.key, None)
    assert link["clock"]["stamped_by"] == "host"

    view = tlm.views[-1]
    await tlm.judge(view).tick(view)
    checks = await tlm.client.get(
        tlm.url("sessions", str(session_id), "checks"), headers=tlm.headers
    )
    assert checks.status_code == 200, checks.text
    (part,) = checks.json()["data"]["parts"]
    unmet = {(row["rule_id"], row["name"]) for row in part["unmet"]}
    assert ("sensor_out_of_range", "brightness.limit") in unmet
    assert ("sensor_out_of_range", "frame_rate.limit") in unmet
    out_of_range = {name for rule, name in unmet if rule == "sensor_out_of_range"}
    assert not any(name.startswith("position") for name in out_of_range)  # each mode (1.8)

    stopped = await tlm.client.post(tlm.url("runs", run_id, "stop"), headers=tlm.headers)
    assert stopped.status_code == 200, stopped.text
    await tlm.app.state.write_ups.settled(uuid.UUID(run_id), _TLM_WAIT)  # its fixed lines only
    detail = await tlm.client.get(tlm.url("runs", run_id), headers=tlm.headers)
    assert detail.status_code == 200, detail.text
    overview = detail.json()["data"]["manifest"]["overview"]
    assert {row["device_id"] for row in overview} == {tlm.key}
    assert {row["signal"] for row in overview} >= {"brightness", "frame_rate"}


async def test_a_packet_of_another_part_is_not_taken(tlm: _TlmRig) -> None:
    """The session takes only the asked parts (`only_parts`): a packet that resolves to another
    camera of the project is dropped before the ingest."""
    _, other = await camera_part(
        tlm.client, tlm.team.project_id, tlm.headers, name="cam_b", binding="BENCH-FIXTURE-OTHER"
    )
    session_id = await tlm.started()
    now = datetime.now(UTC)

    tlm.conn(session_id).feed([_tlm_packet(other, now, 0, brightness=1.0)])
    tlm.conn(session_id).feed([_tlm_packet(tlm.key, now, 0, brightness=2.0)])
    await _tlm_until(lambda: _tlm_ingested(tlm, session_id) == 1, "the camera's packet")

    record = await tlm.read(session_id)
    assert record["device_ids"] == [tlm.key]
    assert record["counts"] == {"ingested": 1, "unresolved": 0}


async def test_a_full_queue_refuses_and_counts_and_never_raises() -> None:
    registry = LocalMediaRegistry()
    camera = uuid.uuid4()
    conn = LocalMediaConnection(cameras={camera: "usb:CAM"}, registry=registry)
    packets = _tlm_measures("usb:CAM", LOCAL_MEDIA_QUEUE_MAX + 5)

    assert conn.feed(packets) == 5  # no pump yet: the queue holds its bound, the rest refused
    assert conn.feed(packets[:3]) == 3

    await conn.aclose()
    assert conn.feed(packets[:2]) == 2  # closed: every packet refused
    assert conn.status() is LiveStatus.DISCONNECTED


async def test_a_tap_that_raises_is_logged_once_and_the_pump_goes_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    conn = LocalMediaConnection(cameras={uuid.uuid4(): "usb:CAM"}, registry=LocalMediaRegistry())
    seen: list[int] = []

    async def tap(packet: TelemetryPacket) -> None:
        seen.append(packet.seq or 0)
        if len(seen) <= 2:
            raise RuntimeError("tap broke")

    conn.tap = tap
    window: Any = None
    with caplog.at_level(logging.WARNING):
        await conn.subscribe(window)
        conn.feed(_tlm_measures("usb:CAM", 4))
        await _tlm_until(lambda: len(seen) == 4, "the pump to go on")
        await conn.aclose()

    assert seen == [0, 1, 2, 3]
    assert sum("local media tap failed" in record.message for record in caplog.records) == 1


# ------------------------------------------------------------------------------- streams


async def test_the_connection_reads_connected_then_streaming_and_is_not_swept(
    tlm: _TlmRig,
) -> None:
    session_id = await tlm.started()
    conn = tlm.conn(session_id)
    assert conn.status() is LiveStatus.CONNECTED

    row = conn.open_stream(_tlm_open(tlm.camera), datetime.now(UTC))

    assert conn.status() is LiveStatus.STREAMING
    assert (row.part_id, row.device_id, row.status) == (tlm.camera, tlm.key, "live")
    assert conn.device_facts == {"stamps": {tlm.key: "host"}}
    record = await tlm.read(session_id)
    assert record["link"] == "streaming"
    assert [stream["stream_id"] for stream in record["streams"]] == [str(row.stream_id)]
    second, _ = await camera_part(
        tlm.client, tlm.team.project_id, tlm.headers, name="cam_b", binding="BENCH-FIXTURE-TWO"
    )
    await tlm.started(second)  # the next start sweeps the dead: this session is not one
    assert (await tlm.read(session_id))["status"] == "active"


async def test_an_open_for_a_part_that_is_not_a_camera_of_the_connection_is_refused() -> None:
    camera = uuid.uuid4()
    conn = LocalMediaConnection(cameras={camera: "usb:CAM"}, registry=LocalMediaRegistry())

    with pytest.raises(StreamRefusedError):
        conn.open_stream(_tlm_open(uuid.uuid4()), datetime.now(UTC))
    conn.open_stream(_tlm_open(camera), datetime.now(UTC))
    with pytest.raises(StreamRefusedError):
        conn.open_stream(_tlm_open(camera), datetime.now(UTC))  # it streams already
    await conn.aclose()
    with pytest.raises(StreamRefusedError):
        conn.open_stream(_tlm_open(camera), datetime.now(UTC))  # the session ended


async def test_stopping_the_session_ends_every_stream_before_on_ended_runs(tlm: _TlmRig) -> None:
    session_id = await tlm.started()
    conn = tlm.conn(session_id)
    conn.open_stream(_tlm_open(tlm.camera), datetime.now(UTC))
    manager: SessionManager = tlm.app.state.bench_sessions
    seen: list[list[str]] = []

    async def on_ended(project_id: uuid.UUID, ended: uuid.UUID) -> None:
        seen.append([row.end_reason or "" for row in manager.get(project_id, ended).streams])

    manager.on_ended = on_ended
    stopped = await tlm.client.post(
        tlm.url("sessions", str(session_id), "stop"), headers=tlm.headers
    )

    assert stopped.status_code == 200, stopped.text
    assert seen == [["session_ended"]]
    (row,) = stopped.json()["data"]["streams"]
    assert (row["status"], row["end_reason"]) == ("ended", "session_ended")
    assert tlm.app.state.bench_media.get(tlm.team.project_id, session_id) is None


async def test_aclose_closes_every_adopted_sink_and_a_failing_one_does_not_stop_the_rest(
    caplog: pytest.LogCaptureFixture,
) -> None:
    registry = LocalMediaRegistry()
    first, second = uuid.uuid4(), uuid.uuid4()
    conn = LocalMediaConnection(cameras={first: "usb:A", second: "usb:B"}, registry=registry)
    project, session = uuid.uuid4(), uuid.uuid4()
    registry.bind(project, session, conn)
    now = datetime.now(UTC)
    a = conn.open_stream(_tlm_open(first), now)
    b = conn.open_stream(_tlm_open(second), now)
    closed: list[str] = []
    conn.adopt_sink(a.stream_id, _TlmSink(closed, "a", fails=True))
    conn.adopt_sink(b.stream_id, _TlmSink(closed, "b"))
    released = uuid.uuid4()
    conn.adopt_sink(released, _TlmSink(closed, "released"))
    conn.release_sink(released)
    conn.release_sink(uuid.uuid4())  # unknown: a no-op

    with caplog.at_level(logging.WARNING):
        await conn.aclose()
        await conn.aclose()  # idempotent

    assert sorted(closed) == ["a", "b"]  # each once; the released sink is the socket's
    assert [row.end_reason for row in conn.streams.rows()] == ["session_ended"] * 2
    assert registry.get(project, session) is None
    assert any("RuntimeError" in record.getMessage() for record in caplog.records)


def test_the_registry_binds_gets_and_drops_by_connection() -> None:
    registry = LocalMediaRegistry()
    conn = LocalMediaConnection(cameras={}, registry=registry)
    other = LocalMediaConnection(cameras={}, registry=registry)
    project, session, second = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    registry.bind(project, session, conn)
    registry.bind(project, second, other)

    assert registry.get(project, session) is conn
    assert registry.get(uuid.uuid4(), session) is None  # another project's key: nothing
    registry.drop(conn)
    assert registry.get(project, session) is None and registry.get(project, second) is other


def test_streams_of_answers_a_local_media_connections_rows_and_nothing_else() -> None:
    conn = LocalMediaConnection(cameras={uuid.uuid4(): "usb:A"}, registry=LocalMediaRegistry())
    (camera,) = conn.cameras
    row = conn.open_stream(_tlm_open(camera), datetime.now(UTC))

    class _Rows:
        def __init__(self, answer: object) -> None:
            self.streams = type("S", (), {"rows": lambda _self: answer})()

    assert index.streams_of(conn) == [row]
    assert index.streams_of(TapConn()) == []
    assert index.streams_of(object()) == []
    assert index.streams_of(None) == []
    assert index.streams_of(_Rows("not a list")) == []
    assert index.streams_of(_Rows([row, {"stream_id": "x"}])) == []
    assert index.streams_of(_Rows([row] * 33)) == []
    assert index.streams_of(type("N", (), {"streams": type("R", (), {"rows": 3})()})()) == []
    assert all(isinstance(found, SessionStreamOut) for found in index.streams_of(_Rows([row])))


async def test_a_session_of_another_provider_lists_no_streams(tlm: _TlmRig) -> None:
    manager: SessionManager = tlm.app.state.bench_sessions

    async def open_tap() -> TapConn:
        return TapConn()

    record = await manager.start(
        tlm.team.project_id, mode="real", provider="robot", label="arm", open_conn=open_tap
    )
    assert record.streams == []


# ------------------------------------------------------------------------------- refusals


async def test_nine_cameras_in_one_body_are_refused_by_the_config_bound(tlm: _TlmRig) -> None:
    response = await tlm.start(*(uuid.uuid4() for _ in range(9)))
    assert response.status_code == 422, response.text


async def test_a_part_that_is_not_a_camera_is_not_a_camera(tlm: _TlmRig) -> None:
    plain = await tlm.client.post(
        tlm.team.url("hardware", "entities"),
        headers={**tlm.headers, "Idempotency-Key": str(uuid.uuid4())},
        json={"kind": "part", "name": "bracket"},
    )
    assert plain.status_code == 201, plain.text

    response = await tlm.start(uuid.UUID(plain.json()["data"]["entity"]["id"]))

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "not_a_camera"
    assert "bracket" not in response.text


async def test_a_camera_with_no_device_key_has_no_device_key(tlm: _TlmRig) -> None:
    config = {
        "schema_version": 2,
        "component": {"telemetry": [{"name": "frame", "display": "video"}]},
        "provenance": {"component": {"by": "user"}},
    }
    keyless = await tlm.client.post(
        tlm.team.url("hardware", "entities"),
        headers={**tlm.headers, "Idempotency-Key": str(uuid.uuid4())},
        json={"kind": "part", "name": "keyless cam", "config": config},
    )
    assert keyless.status_code == 201, keyless.text

    response = await tlm.start(uuid.UUID(keyless.json()["data"]["entity"]["id"]))

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "no_device_key"


@pytest.mark.parametrize("missing", ["production", "no runner", "no registry"])
async def test_an_api_with_no_local_runtime_refuses_the_start(
    tlm: _TlmRig, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    state = tlm.app.state
    if missing == "production":
        monkeypatch.setattr(state.settings, "app_env", "production")
    elif missing == "no runner":
        monkeypatch.setattr(state, "bench_local", None)
    else:
        monkeypatch.setattr(state, "bench_media", None)

    response = await tlm.start(tlm.camera)

    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "source_unavailable"
    assert state.bench_sessions.list(tlm.team.project_id) == []
