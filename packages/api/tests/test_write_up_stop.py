"""SOLUSDEV-330 P4-17: the write-up after a stop (P4 spec 1.10 and K3 step 2; WU5's stamp).

Every stop path of a recorded session's run (the stop route, `bench.record`'s and
`bench.stop_session`'s stops, the sessions ending, the shutdown, a lost capture) hands the run to
`WriteUpWriter.schedule` once, which makes exactly one call in the background: the stop answers
first, the record reads `writing`, then `written`. The writer closes after the captures, so the
shutdown's write-ups finish inside its `aclose`; one still held at its timeout is cancelled and
leaves the `writing` stamp. Imports and sim runs get none.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.agent.tools.bench_tool_types import RECORD, STOP_SESSION
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.core.config import Settings
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.livebench.bench_subject_types import BenchActor
from solus_api.livebench.runs.capture import RunCaptureManager
from solus_api.livebench.runs.router import manager as run_manager
from solus_api.livebench.runs.run_recording_service import start_recording
from solus_api.livebench.runs.write_up import WriteUpWriter
from solus_api.livebench.sessions import SessionManager
from solus_api.models import User
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_bench_session_tools import _bst_ok, _bst_part_session, _BstLocal, _BstRig
from test_in_graph import _team
from test_run_lost_heartbeat import stale_checkpoint
from test_run_recording_service import _RrsResolver
from test_write_up import _twu_attrs, _twu_file, _twu_part, _TwuModel, _TwuRig

_TWS_WAIT = 10.0


@dataclass
class _TwsRig:
    bench: _BstRig
    writer: WriteUpWriter
    model: _TwuModel
    filing: _TwuRig

    @property
    def alice(self) -> uuid.UUID:
        return self.bench.alice

    async def recording(self, db: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
        """Alice records one lone part's session through `bench.record`: (run, session)."""
        _, session = await _bst_part_session(self.bench, db, self.alice, "board one")
        args = {"action": "start", "session_ids": [str(session)]}
        run = _bst_ok(await self.bench.call(self.alice, RECORD, args))
        return uuid.UUID(run["run_id"]), session


@pytest.fixture
async def tws(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[_TwsRig]:
    team = await _team(client, alice_headers, bob_headers)
    await db.execute(update(User).values(data_collection_consent=True))
    await db.commit()
    resolver = _RrsResolver()
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), resolver)
    sessions = SessionManager(plumbing, max_active_per_project=8)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    artifacts = app.state.artifact_store
    captures = RunCaptureManager(
        maker, artifacts, sessions, checkpoint_seconds=0.05, spool_dir=tmp_path / "spool"
    )
    plumbing.capture_sink = captures.ingest
    settings = SimpleNamespace(
        bench_data_root=None,
        bench_replay_root=None,
        artifact_ttl_seconds=app.state.settings.artifact_ttl_seconds,
    )
    bench = _BstRig(team, maker, _BstLocal(), sessions, captures, resolver, settings)
    model = _TwuModel()
    writer = WriteUpWriter(
        model, maker, artifacts, InMemorySecretStore(), None, None, ttl_seconds=60
    )
    captures.on_stopped = writer.schedule
    for name, value in (("bench_runs", captures), ("bench_sessions", sessions)):
        monkeypatch.setattr(app.state, name, value)
    monkeypatch.setattr(app.state, "write_ups", writer)
    try:
        yield _TwsRig(bench, writer, model, _TwuRig(team, maker, artifacts))
    finally:
        if model.gate is not None:
            model.gate.set()
        await captures.aclose()
        await writer.aclose()
        await sessions.aclose_all()


async def _tws_state(db: AsyncSession, run_id: uuid.UUID) -> str | None:
    held = (await _twu_attrs(db, run_id)).get("write_up")
    return None if held is None else str(held["state"])


async def _tws_gone(tws: _TwsRig, run_id: uuid.UUID) -> None:
    """Until the capture of the run is filed (its sessions ended)."""
    for _ in range(int(_TWS_WAIT / 0.02)):
        if not tws.bench.captures.contains(run_id):
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the capture was never filed")


async def _tws_lost(tws: _TwsRig, db: AsyncSession) -> uuid.UUID:
    """A running record whose capture is gone (the API restarted) and whose last checkpoint is
    older than `LOST_AFTER_SECONDS` (P4 review round 2, T1.2: a fresh one is another process's)."""
    part = await _twu_part(tws.filing, db, "lost board")
    run_id = await _twu_file(tws.filing, db, [part], status="running")
    await stale_checkpoint(db, run_id)
    return run_id


async def _tws_stop(
    tws: _TwsRig, path: str, client: AsyncClient, headers: dict[str, str], db: AsyncSession
) -> uuid.UUID:
    """One recording stopped by `path`: the run it stopped."""
    if path == "lost":
        run_id = await _tws_lost(tws, db)
        _bst_ok(await tws.bench.call(tws.alice, RECORD, {"action": "stop", "run_id": str(run_id)}))
        return run_id
    run_id, session = await tws.recording(db)
    if path == "route":
        url = tws.bench.team.url("bench", "runs", str(run_id), "stop")
        assert (await client.post(url, headers=headers)).status_code == 200
    elif path == "record":
        _bst_ok(await tws.bench.call(tws.alice, RECORD, {"action": "stop", "run_id": str(run_id)}))
    elif path == "stop_session":
        _bst_ok(await tws.bench.call(tws.alice, STOP_SESSION, {"session_id": str(session)}))
    elif path == "sessions_ended":
        await tws.bench.manager.stop(tws.bench.project, session)
        await _tws_gone(tws, run_id)
    else:
        await tws.bench.captures.aclose()
    return run_id


@pytest.mark.parametrize(
    "path", ["route", "record", "stop_session", "sessions_ended", "shutdown", "lost"]
)
async def test_every_stop_path_makes_exactly_one_call(
    tws: _TwsRig,
    db: AsyncSession,
    client: AsyncClient,
    alice_headers: dict[str, str],
    path: str,
) -> None:
    run_id = await _tws_stop(tws, path, client, alice_headers, db)
    await tws.writer.settled(run_id, _TWS_WAIT)

    assert len(tws.model.calls) == 1, path
    assert await _tws_state(db, run_id) == "written"
    assert (await _twu_attrs(db, run_id))["model_calls"].get("summary") == 1


async def test_the_stop_answers_before_the_model_and_the_record_reads_writing_first(
    tws: _TwsRig, db: AsyncSession, client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    tws.model.gate = asyncio.Event()
    run_id, _ = await tws.recording(db)

    stopped = await client.post(
        tws.bench.team.url("bench", "runs", str(run_id), "stop"), headers=alice_headers
    )
    writing = await _tws_state(db, run_id)
    waited = asyncio.create_task(tws.writer.settled(run_id, _TWS_WAIT))
    await asyncio.sleep(0.1)
    held = waited.done()
    tws.model.gate.set()
    await asyncio.wait_for(waited, _TWS_WAIT)

    assert stopped.status_code == 200 and stopped.json()["data"]["status"] == "completed"
    assert writing == "writing" and held is False
    assert await _tws_state(db, run_id) == "written"


async def test_settled_returns_at_its_timeout_while_the_write_is_held(
    tws: _TwsRig, db: AsyncSession
) -> None:
    tws.model.gate = asyncio.Event()
    run_id, _ = await tws.recording(db)
    _bst_ok(await tws.bench.call(tws.alice, RECORD, {"action": "stop", "run_id": str(run_id)}))

    await asyncio.wait_for(tws.writer.settled(run_id, 0.1), 2)

    assert await _tws_state(db, run_id) == "writing"
    # a run with no write in flight answers at once: waiting out its 5 s timeout would raise here
    await asyncio.wait_for(tws.writer.settled(uuid.uuid4(), 5), 0.5)


async def test_a_lost_runs_regenerate_closes_it_and_writes_it_up_once(
    tws: _TwsRig, db: AsyncSession, client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    """Review round 1 (S4.8): a run its record says is running but no capture holds (a lost
    run, `interrupted` in the detail) is closed by its recorder's regenerate as a Stop closes
    it, then written up and stored as a stopped session's: one call, no second write."""
    run_id = await _tws_lost(tws, db)
    url = tws.bench.team.url("bench", "runs", str(run_id))

    answer = await client.post(f"{url}/narrate", headers=alice_headers)
    await tws.writer.settled(run_id, _TWS_WAIT)
    detail = await client.get(url, headers=alice_headers)

    assert answer.status_code == 200, answer.text
    assert answer.json()["data"]["stored"] is True
    assert len(tws.model.calls) == 1
    attrs = await _twu_attrs(db, run_id)
    assert attrs["model_calls"].get("summary") == 1
    assert attrs["summary"]["status"] == "interrupted"
    assert await _tws_state(db, run_id) == "written"
    assert detail.json()["data"]["summary"]["status"] == "interrupted"


async def test_a_teammates_regenerate_of_a_lost_run_closes_it_and_the_stop_writes_it_up(
    tws: _TwsRig, db: AsyncSession, client: AsyncClient, bob_headers: dict[str, str]
) -> None:
    """The teammate's write is answered and never stored; the stop's own write-up (the
    recorder's, scheduled by the close) is."""
    run_id = await _tws_lost(tws, db)
    url = tws.bench.team.url("bench", "runs", str(run_id))

    answer = await client.post(f"{url}/narrate", headers=bob_headers)
    await tws.writer.settled(run_id, _TWS_WAIT)

    assert answer.status_code == 200, answer.text
    assert answer.json()["data"]["stored"] is False
    assert sorted(str(call["user_id"]) for call in tws.model.calls) == sorted(
        [str(tws.alice), tws.bench.team.bob["id"]]
    )
    assert await _tws_state(db, run_id) == "written"
    assert (await _twu_attrs(db, run_id))["summary"]["status"] == "interrupted"


async def test_the_shutdowns_write_finishes_inside_the_writers_aclose(
    tws: _TwsRig, db: AsyncSession
) -> None:
    tws.model.gate = asyncio.Event()
    run_id, _ = await tws.recording(db)

    await tws.bench.captures.aclose()
    before = await _tws_state(db, run_id)
    closing = asyncio.create_task(tws.writer.aclose(timeout=_TWS_WAIT))
    await asyncio.sleep(0.05)
    tws.model.gate.set()
    await closing

    assert before == "writing"
    assert await _tws_state(db, run_id) == "written"


async def test_a_write_held_past_the_timeout_is_cancelled_and_a_later_schedule_refused(
    tws: _TwsRig, db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    tws.model.gate = asyncio.Event()
    run_id, _ = await tws.recording(db)
    await tws.bench.captures.aclose()

    await tws.writer.aclose(timeout=0.1)
    with caplog.at_level(logging.WARNING):
        tws.writer.schedule(tws.bench.project, run_id)

    assert await _tws_state(db, run_id) == "writing"
    assert len(tws.model.calls) == 1
    assert any(
        "write-up refused" in r.getMessage() and str(run_id) in r.getMessage()
        for r in caplog.records
    )


async def test_a_sim_run_and_an_import_get_no_write_up(
    tws: _TwsRig, db: AsyncSession, client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    from solus_api.models import Artifact
    from solus_api.services.artifacts import create_artifact
    from test_bench_runs import manifest
    from test_hardware_router import _hw_project, _robot

    _, session = await _bst_part_session(tws.bench, db, tws.alice, "sim board")
    user = await db.get(User, tws.alice)
    assert user is not None
    actor = BenchActor(
        project_id=tws.bench.project, team_id=uuid.UUID(tws.bench.team.team), user=user, via="bench"
    )
    async with tws.bench.maker() as fresh:
        with bind_scope(GraphReadScope(actor.project_id, viewer_id=user.id)):
            sim = await start_recording(
                tws.bench.deps, fresh, actor, [session], "Sim", origin="sim"
            )
    _bst_ok(await tws.bench.call(tws.alice, RECORD, {"action": "stop", "run_id": str(sim.id)}))
    project, _ = await _hw_project(client, alice_headers)
    robot = await _robot(client, alice_headers, project)
    run = manifest()
    run.robot_id, run.parts = uuid.UUID(robot["id"]), []
    artifact: Artifact = await create_artifact(
        db,
        tws.bench.captures.artifacts,
        project_id=uuid.UUID(project),
        created_by=tws.alice,
        data=run.model_dump_json().encode(),
        media_type="application/json",
        source_tool=None,
        tool_call_id=None,
    )
    await db.commit()
    body = {
        "robot_id": robot["id"],
        "artifact_id": str(artifact.id),
        "name": "In",
        "origin": "recorded",
    }
    imported = await client.post(
        f"/api/v1/projects/{project}/bench/runs/import", headers=alice_headers, json=body
    )
    await asyncio.sleep(0.2)

    assert imported.status_code == 201, imported.text
    assert tws.model.calls == []
    assert await _tws_state(db, sim.id) is None
    assert await _tws_state(db, uuid.UUID(imported.json()["data"]["id"])) is None


async def test_the_writer_closes_after_the_captures(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    from solus_api import main

    events: list[str] = []

    async def noop(*args: object) -> None:
        pass

    def closer(name: str) -> Any:
        async def close(*args: object, **kwargs: object) -> None:
            events.append(name)

        return close

    monkeypatch.setattr(main, "configure_logging", lambda: None)
    monkeypatch.setattr(main, "report_provider_refs", noop)
    monkeypatch.setattr(main, "create_all_tables", noop)
    app.state.graph_hub = SimpleNamespace(start=noop, stop=noop)
    app.state.hardware_connections = SimpleNamespace(startup=noop, aclose=noop)
    app.state.device_watch = None
    app.state.bench_runs = SimpleNamespace(aclose=closer("bench_runs"))
    app.state.write_ups = SimpleNamespace(aclose=closer("write_ups"))
    app.state.bench_sessions = SimpleNamespace(aclose_all=closer("sessions"))
    async with app.router.lifespan_context(app):
        pass

    assert events == ["bench_runs", "write_ups", "sessions"]


async def test_the_app_wires_the_writer_and_the_data_root_spool(
    settings: Settings, engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """main.py and the router's `manager` hand the captures the writer's `schedule` and spool
    under the data root when one is set (P4-SEC1's default)."""
    from solus_api.main import create_app

    root = tmp_path / "bench-data"
    configured = settings.model_copy(update={"bench_data_root": str(root)})
    application = create_app(settings=configured, engine=engine)
    await application.state.hardware_connections.aclose()
    state = application.state
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(**vars(state)["_state"])))
    del request.app.state.bench_runs
    built = run_manager(request)  # type: ignore[arg-type]

    from test_bench_app_wiring import _tbaw_written_up_at_once  # P10 K33 (a)

    await _tbaw_written_up_at_once(state, monkeypatch)
    assert state.bench_runs.spool_dir.is_relative_to(root)
    assert built.spool_dir.is_relative_to(root) and built.on_stopped == state.write_ups.schedule
