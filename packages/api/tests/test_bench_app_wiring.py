"""SOLUSDEV-330: the bench wiring `create_app` calls.

Moved out of `main.py` at the merge of SOLUSDEV-326's final onboarding (the file-size cap):
the look scheduler's construction (P7), and what the bench keeps and writes once its sessions
and run captures exist: recordings from a file (P6), the scheduler's reads with its sandboxed
decoder (P7), and the write-up of a stopped recording (P4-17). `test_look_wiring.py` pins what
the scheduler is attached to; nothing here calls a model.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
import uuid
from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final, cast

import pytest
import respx
import test_link_recording as tlr
from conftest import requires_occt as _tbaw_occt
from fastapi import FastAPI
from fixtures.onshape_fake import FakeOnshape
from guided_rig import FakeClock
from solus_api import main
from solus_api.agent.vision.bench_look import LookCaller
from solus_api.hardware import routines, ssh_hosts
from solus_api.hardware.routines import RoutineRegistry
from solus_api.livebench import bench_app_wiring
from solus_api.livebench.looks import look_scheduler
from solus_api.livebench.looks.decoded_cache import CachedDecoder
from solus_api.livebench.looks.look_guards import LookGuards
from solus_api.livebench.looks.look_scheduler import LookScheduler
from solus_api.livebench.recordings.import_jobs import RecordingImports
from solus_api.livebench.robot_link import link_recording as lr
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link import pull_client
from solus_api.livebench.runs.routine_stop import drain_routine_stops
from solus_api.livebench.runs.write_up import WriteUpWriter
from solus_api.livebench.twin import twin_capture, twin_mesh_purge, twin_meshes
from solus_api.models import CadTwinMesh
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_look_wiring import _tlw_quiet_lifespan
from test_routine_stop_shield import _ty1_moving, _Ty1Callbacks, _Ty1Handle, _ty2_cancelled_in_join
from test_twin_capture import (
    _TTC_LOGGER,
    _TTC_PART_STUDIO,
    _ttc_old_row,
    _ttc_rows,
    _ttc_sync,
    _ttc_world,
)

#: conftest.py holds the one definition of when OCCT is missing; this only gives it its type.
_TBAW_REQUIRES_OCCT: pytest.MarkDecorator = _tbaw_occt
_TBAW_WAIT_SECONDS: Final = 30.0


def test_build_look_scheduler_hands_the_scheduler_its_caller_the_buffer_and_fresh_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scheduler class is read from its module at call time (a test may stand one in); it
    gets the caller built from the app's own state, the telemetry buffer and new guards."""
    made: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    class _BawScheduler:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            made.append((args, kwargs))

    monkeypatch.setattr(look_scheduler, "LookScheduler", _BawScheduler)
    state = SimpleNamespace(
        sessionmaker=object(), secret_store=object(), redis=object(), enqueue=object()
    )
    complete, buffer = object(), object()

    built = bench_app_wiring.build_look_scheduler(state, complete, buffer)

    ((args, kwargs),) = made
    caller, sessionmaker, held, guards = args
    assert isinstance(built, _BawScheduler) and kwargs == {}
    assert isinstance(caller, LookCaller)
    assert caller.complete_fn is complete
    assert caller.sessionmaker is state.sessionmaker and sessionmaker is state.sessionmaker
    assert caller.secret_store is state.secret_store and caller.redis is state.redis
    assert caller.enqueue is state.enqueue
    assert held is buffer and isinstance(guards, LookGuards)


def test_build_look_scheduler_passes_no_enqueue_where_the_app_has_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made: list[tuple[Any, ...]] = []

    class _BawBare:
        def __init__(self, *args: Any) -> None:
            made.append(args)

    monkeypatch.setattr(look_scheduler, "LookScheduler", _BawBare)
    state = SimpleNamespace(sessionmaker=object(), secret_store=object(), redis=None)

    bench_app_wiring.build_look_scheduler(state, object(), object())

    assert made[0][0].enqueue is None


def test_mount_bench_routers_mounts_each_bench_router_once_in_its_order() -> None:
    """The bench's routers are mounted by one call, in the order `main.py` had them: the
    stream and media sockets, the session routes, the checks, the part views, the runs, the
    recordings, the looks, a run's files, frames and scans, the scene, then the Simulation
    panel's read. A router mounted twice, or one left out, would change what a path answers."""
    from solus_api.livebench.bench_router import router as sessions_router
    from solus_api.livebench.looks.look_routes import router as looks_router
    from solus_api.livebench.runs.router import router as runs_router
    from solus_api.livebench.stream import router as stream_router
    from solus_api.livebench.twin.twin_routes import twin_router
    from solus_api.routers import bench_simulation

    seen: list[Any] = []
    stand_in = SimpleNamespace(include_router=seen.append)

    bench_app_wiring.mount_bench_routers(stand_in)

    assert len(seen) == len({id(router) for router in seen}) == 16  # P10-15: the robot link's
    assert seen[0] is stream_router and seen[-1] is twin_router
    assert seen[-2] is bench_simulation.router
    assert seen.index(sessions_router) < seen.index(runs_router) < seen.index(looks_router)


def test_mount_bench_routers_mounts_the_robot_link_router_once_right_after_the_scene() -> None:
    """SOLUSDEV-330 P10-15: the robot link's router (R5, the downstream stream socket) is
    mounted once, at the place K1 gives it: right after the scene's router."""
    from solus_api.livebench.robot_link.robot_link_routes import robot_link_router
    from solus_api.livebench.scene.router import router as scene_router

    seen: list[Any] = []
    stand_in = SimpleNamespace(include_router=seen.append)

    bench_app_wiring.mount_bench_routers(stand_in)

    assert [router is robot_link_router for router in seen].count(True) == 1
    assert seen.index(robot_link_router) == seen.index(scene_router) + 1


async def _tbaw_written_up_at_once(state: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """P10 K33 (a), behaviour not identity: with no robot pulls the capture's `on_stopped` is the
    writer's own `schedule`; with them, the wrapper writes a run with no robot copy up at once
    (the writer's task is the spy: no model is called)."""
    on_stopped = state.bench_runs.on_stopped
    if state.robot_pulls is None:
        assert on_stopped == state.write_ups.schedule  # a bound method: equal, never identical
        return
    landed: list[tuple[uuid.UUID, uuid.UUID]] = []

    async def scheduled(project_id: uuid.UUID, run_id: uuid.UUID) -> None:
        landed.append((project_id, run_id))

    monkeypatch.setattr(state.write_ups, "_scheduled", scheduled)
    project_id, run_id = uuid.uuid4(), uuid.uuid4()
    on_stopped(project_id, run_id)
    await state.write_ups.settled(run_id, 5.0)
    assert landed == [(project_id, run_id)]


async def test_the_app_wires_recordings_the_scheduler_and_the_write_ups(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`create_app` leaves one of each on the app's state, and every stop path of a recording
    schedules its write-up."""
    state = app.state

    assert isinstance(state.bench_looks, LookScheduler)
    assert isinstance(state.bench_looks.decoder, CachedDecoder)
    assert isinstance(state.bench_recordings, RecordingImports)
    assert isinstance(state.write_ups, WriteUpWriter)
    await _tbaw_written_up_at_once(state, monkeypatch)


# ---------------------------------------------------- SOLUSDEV-330 P8-09: the twin's meshes


async def test_wire_twin_meshes_binds_the_store_and_the_capture_and_unwinds_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bound for the process's life; at shutdown both unbound and the runner closed."""
    closed: list[str] = []

    async def close() -> None:
        closed.append("runner")

    monkeypatch.setattr(twin_meshes, "close_process_runner", close)
    state = SimpleNamespace(
        sessionmaker=object(), connector_registry=object(), artifact_store=object()
    )

    async with AsyncExitStack() as cleanup:
        bench_app_wiring.wire_twin_meshes(state, cleanup)
        assert twin_mesh_purge._TMP_BOUND == {"store": state.artifact_store}
        assert twin_capture._TC_DEPS == {"deps": twin_meshes.MeshJobDeps.of_app(state)}
        assert closed == []

    assert twin_mesh_purge._TMP_BOUND == {} and twin_capture._TC_DEPS == {}
    assert closed == ["runner"]


@_TBAW_REQUIRES_OCCT
async def test_after_the_apis_startup_an_inline_sync_dispatches_its_twin_mesh_job(
    app: FastAPI,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Before the startup a sync of a drawn element leaves its row queued with the "no runner"
    warning; after it the same kind of sync dispatches the job to this process's runner; after
    the shutdown nothing is bound again."""
    maker = async_sessionmaker(engine, expire_on_commit=False)
    ran: list[uuid.UUID] = []
    finished = asyncio.Event()

    async def prepared(_deps: twin_meshes.MeshJobDeps, row_id: uuid.UUID | str) -> None:
        ran.append(uuid.UUID(str(row_id)))
        finished.set()

    async def queued_after_sync(account: str) -> CadTwinMesh:
        world = await _ttc_world(maker, account)
        await _ttc_old_row(maker, world, _TTC_PART_STUDIO)
        assert await _ttc_sync(maker, world) is not None
        (_, row) = await _ttc_rows(maker, world)
        return row

    monkeypatch.setattr(twin_meshes, "prepare_mesh", prepared)
    _tlw_quiet_lifespan(app, monkeypatch)
    async with respx.mock(assert_all_called=False) as router:
        router.route().mock(side_effect=FakeOnshape(poll_depth=0))
        with caplog.at_level(logging.WARNING, logger=_TTC_LOGGER):
            before = await queued_after_sync("acct-before")
            async with app.router.lifespan_context(app):
                during = await queued_after_sync("acct-during")
                await asyncio.wait_for(finished.wait(), _TBAW_WAIT_SECONDS)
            after = await queued_after_sync("acct-after")

    assert ran == [during.id]
    assert {before.status, after.status} == {"queued"}
    unbound = [r.getMessage() for r in caplog.records if "(no runner)" in r.getMessage()]
    assert unbound == [
        f"twin capture source={row.source_id}: 1 mesh row(s) not dispatched (no runner)"
        for row in (before, after)
    ]


# ------------------------------- SOLUSDEV-330 Y2 (M2 review r2, finding 1): routine stops drained


class _Ty2SlowEnd(_Ty1Callbacks):
    """A routine's end that takes a thread hop, as onboarding's database work does."""

    async def on_end(self, op: Any, reason: str, detail: str | None) -> None:
        await asyncio.to_thread(lambda: None)
        await super().on_end(op, reason, detail)


async def _ty3_on_a_finding(
    registry: RoutineRegistry, handle: _Ty1Handle, callbacks: _Ty1Callbacks
) -> None:
    """Y3: a routine ending on a warning finding, in its join (no stopper of its Run started it)."""
    op = await _ty1_moving(registry, handle, callbacks)
    asyncio.create_task(registry.on_raised(op.project_id, op.robot_id, ["warning-1"]))  # noqa: RUF006
    assert await asyncio.to_thread(handle.joining.wait, _TBAW_WAIT_SECONDS)


@pytest.mark.parametrize(
    ("origin", "reason"),
    [(_ty2_cancelled_in_join, "stopped"), (_ty3_on_a_finding, "finding")],
    ids=["cancelled_stopper", "finding"],
)
async def test_a_routine_stop_in_flight_at_shutdown_ends_before_the_hardware_connections_close(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, origin: Any, reason: str
) -> None:
    """A stop in flight (its join, then its end that files the Run), whoever started it, is
    awaited at shutdown before the hardware connections close (Y3) and the captures close."""
    registry, handle, callbacks = RoutineRegistry(FakeClock()), _Ty1Handle(), _Ty2SlowEnd()
    monkeypatch.setattr(routines, "ROUTINES", registry)
    _tlw_quiet_lifespan(app, monkeypatch)
    at_close: list[tuple[str, bool]] = []
    close_runs, drain = app.state.bench_runs.aclose, drain_routine_stops

    async def draining() -> None:  # the join may finish once the drain has begun
        handle.let_go.set()
        await drain()

    async def hardware_close() -> None:
        at_close.append(("hardware", callbacks.ended.is_set()))

    async def runs_close() -> None:
        at_close.append(("runs", callbacks.ended.is_set()))
        await close_runs()

    app.state.hardware_connections = SimpleNamespace(startup=_ty2_noop, aclose=hardware_close)
    monkeypatch.setattr(app.state.bench_runs, "aclose", runs_close)
    monkeypatch.setattr(main, "drain_routine_stops", draining)
    try:
        async with app.router.lifespan_context(app):
            await origin(registry, handle, callbacks)
    finally:
        handle.let_go.set()
        await registry.end_all("restart")

    assert at_close == [("hardware", True), ("runs", True)]
    assert callbacks.ends == [(reason, None)]


async def _ty2_noop() -> None:
    return None


# ------------------ SOLUSDEV-330 P10-14 (K31 b): a robot computer's start reads the running app


async def test_the_running_app_binds_the_link_planning_and_its_shutdown_unbinds_it(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unbound, every robot-computer start answers `LOCAL_ONLY` (503): the app's state is bound
    while the app runs, and nothing is bound once it stopped."""
    from solus_api.livebench.robot_link import link_planning

    bound = link_planning._LP_BOUND
    monkeypatch.setattr(bound, "state", bound.state)  # restored after the test, whatever it does
    _tlw_quiet_lifespan(app, monkeypatch)

    async with app.router.lifespan_context(app):
        assert bound.state is app.state

    assert bound.state is None


# ------- SOLUSDEV-330 K33 (g): the robot pulls close at shutdown, after the runs, before write-ups


@pytest.mark.parametrize("with_pulls", [True, False], ids=["pulls", "no_pulls"])
async def test_the_robot_pulls_close_at_shutdown_after_the_runs_and_before_the_write_ups(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, with_pulls: bool
) -> None:
    """A run stopped at shutdown may hand its robot copy to the pulls, so they close after the
    runs (cancelling every pull; the robot keeps its copy) and before the write-ups, which still
    take the write-up a cancelled pull schedules. An API with no pulls (hosted, or no watcher)
    shuts down as before."""
    _tlw_quiet_lifespan(app, monkeypatch)
    closed: list[str] = []
    close_runs, close_write_ups = app.state.bench_runs.aclose, app.state.write_ups.aclose

    async def runs_close() -> None:
        closed.append("runs")
        await close_runs()

    async def pulls_close() -> None:
        closed.append("pulls")

    async def write_ups_close() -> None:
        closed.append("write_ups")
        await close_write_ups()

    monkeypatch.setattr(app.state.bench_runs, "aclose", runs_close)
    monkeypatch.setattr(app.state.write_ups, "aclose", write_ups_close)
    stub = SimpleNamespace(aclose=pulls_close, start=lambda: closed.append("start"))
    app.state.robot_pulls = stub if with_pulls else None

    async with app.router.lifespan_context(app):
        assert closed == (["start"] if with_pulls else [])  # K34 (c): the sweep from API start

    order = ["runs", "pulls", "write_ups"] if with_pulls else ["runs", "write_ups"]
    assert closed == (["start", *order] if with_pulls else order)


async def test_at_shutdown_a_pull_in_flight_ends_written_up_and_a_late_hand_over_spawns_nothing(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """K34 (a) with a real `RobotPulls`: the pull cancelled at shutdown stores its end and its
    write-up reaches the still-open scheduler, as does a stopped run's not yet handed over; that
    run's hand-over, when its link closes after the pulls, spawns nothing."""
    _tlw_quiet_lifespan(app, monkeypatch)
    landed: list[uuid.UUID] = []

    async def scheduled(project_id: uuid.UUID, run_id: uuid.UUID) -> None:
        landed.append(run_id)

    spawned: list[object] = []

    async def control(*args: Any) -> object:
        spawned.append(args[1])
        return object()

    async def gate(*args: Any) -> tuple[dict[str, str], str]:
        return {"user": "robot"}, "SHA256:fp"

    monkeypatch.setattr(app.state.write_ups, "_scheduled", scheduled)
    monkeypatch.setattr(ssh_hosts, "target", gate)
    tlr.Client.end, tlr.Client.release, tlr.Client.made = "done", asyncio.Event(), []
    filing, late = tlr.Filing(), uuid.UUID(int=40)
    pulls = lr.RobotPulls(app.state.sessionmaker, object(), tlr.Captures(tmp_path), object(),
                          conversions=None, ttl_seconds=60, filing=filing,
                          seams=lr.PullSeams(control=control, client=tlr.Client))  # fmt: skip
    monkeypatch.setattr(app.state, "robot_pulls", pulls)

    async with app.router.lifespan_context(app):
        assert pulls._sweeper is not None  # the laptop's leftovers are swept from API start
        on_stopped = pulls.after_pull(app.state.write_ups.schedule)
        for run_id in (tlr.RUN, late):
            pulls.expect(run_id, tlr.U, tlr.P, tlr.B)
            pulls.recorded(run_id)
            on_stopped(tlr.P, run_id)
        pulls.handed(tlr.RUN, offset_us=0)
        await tlr._tlr_until(lambda: tlr.Client.made)

    assert sorted(landed) == sorted([tlr.RUN, late])
    assert [r.state for r in filing.robots if r.state in ("cancelled", "left")] == [
        "left",
        "cancelled",
    ]
    pulls.handed(late, offset_us=0)
    assert len(spawned) == 1 and pulls._tasks == set() and pulls._sweeper is None


async def test_a_pull_launch_cancelled_while_it_spawns_is_ended_when_it_lands() -> None:
    """K34 (a): `_lrc_control` shields the launch, as `link_planning._lp_spawn` does."""
    entered, go, ended = threading.Event(), threading.Event(), list[float]()

    def spawn(*args: Any) -> Any:
        entered.set()
        go.wait(5)
        return SimpleNamespace(end=ended.append, nonce="n")

    streams = SimpleNamespace(build_streamer=lambda: SimpleNamespace(sha256="ab"),
                              spawn_streamer=spawn)  # fmt: skip
    local = SimpleNamespace(robot_streams=lambda: streams)
    launch = asyncio.create_task(lr._lrc_control(local, {"user": "robot"}, "SHA256:fp"))
    await tlr._tlr_until(entered.is_set)
    launch.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(launch, 5)
    go.set()
    await tlr._tlr_until(lambda: ended)
    assert len(ended) == 1


@pytest.mark.parametrize(("app_env", "local"), [("production", True), ("dev", False)])
def test_no_pulls_on_a_hosted_api_or_one_without_a_local_runtime(
    tmp_path: Path, app_env: str, local: bool
) -> None:
    """(Moved from `test_link_recording.py`, its file at its line cap.)"""
    state = SimpleNamespace(
        sessionmaker=None, bench_local=object() if local else None, artifact_store=None,
        bench_runs=SimpleNamespace(spool_dir=tmp_path),
    )  # fmt: skip
    settings = SimpleNamespace(app_env=app_env, artifact_ttl_seconds=3600)
    assert lr.RobotPulls.of_app(state, settings, None) is None


async def test_the_app_holds_its_pulls_and_one_converter_for_imports_and_pulls(
    app: FastAPI,
) -> None:
    state = app.state
    if state.bench_local is None:
        pytest.skip("no local runtime in this environment")
    pulls = state.robot_pulls
    assert isinstance(pulls, lr.RobotPulls)
    assert state.bench_recordings._converter is pulls._filing.conversions  # one a process
    assert state.bench_runs.on_stopped.__qualname__.startswith("RobotPulls.after_pull")


async def test_the_sweep_runs_at_start_without_a_link_and_survives_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, fresh = (tmp_path / "robot" / str(uuid.UUID(int=n)) for n in (41, 42))
    for folder in (old, fresh):
        folder.mkdir(parents=True)
        (folder / "0001.mcap.part").write_bytes(b"x")
    stale = time.time() - lt.PULL_PART_TTL_S - 60
    os.utime(old / "0001.mcap.part", (stale, stale))
    sweep, passes = pull_client.sweep_pull_parts, list[int]()

    def flaky(spool: Path) -> int:
        passes.append(1)
        if len(passes) == 1:
            raise OSError("scandir")
        return int(sweep(spool))

    monkeypatch.setattr(pull_client, "sweep_pull_parts", flaky)
    monkeypatch.setattr(lr, "LRC_SWEEP_S", 0.0)
    pulls = lr.RobotPulls(cast(Any, None), object(), tlr.Captures(tmp_path), object(),
                          conversions=None, ttl_seconds=60, filing=tlr.Filing())  # fmt: skip
    pulls.start()
    await tlr._tlr_until(lambda: len(passes) >= 2 and not (old / "0001.mcap.part").exists())
    assert (fresh / "0001.mcap.part").exists()
    await pulls.aclose()
    assert pulls._sweeper is None
