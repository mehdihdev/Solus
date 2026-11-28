"""The bench wiring `create_app` calls (SOLUSDEV-330), kept out of `main.py` for its size.

`build_look_scheduler` makes the app's one look scheduler (P7: looks outside a turn).
`wire_bench_evidence` runs once the sessions and the run captures exist: recordings from a file
(P6), the scheduler's reads with its sandboxed decoder (P7, P7-23), and what SOL writes about a
recorded session once it stops (P4-17). Nothing here calls a model: `complete` is only handed on.
"""

from __future__ import annotations

from contextlib import AsyncExitStack
from typing import Any

from solus_api.core.config import Settings


def build_look_scheduler(state: Any, complete: Any, telemetry_buffer: Any) -> Any:
    """The app's one `LookScheduler`: its caller is billed like the narrator's (the app's
    sessionmaker, secret store, redis and enqueue). The class is read from its module at call
    time, so a test may stand one in."""
    from solus_api.agent.vision.bench_look import LookCaller
    from solus_api.livebench.looks import look_scheduler
    from solus_api.livebench.looks.look_guards import LookGuards

    caller = LookCaller(
        complete, state.sessionmaker, state.secret_store, state.redis,
        getattr(state, "enqueue", None),
    )  # fmt: skip
    return look_scheduler.LookScheduler(caller, state.sessionmaker, telemetry_buffer, LookGuards())


def mount_bench_routers(app: Any) -> None:
    """The bench's routers on `app`, in the order `main.py` mounted them: the stream and media
    sockets, the sessions, the checks, the part views, the runs, recordings from a file and
    their topics, the looks, a run's files, frames and scans, the scene, the Simulation panel's
    read. A new bench router is added HERE, at the place its paths need."""
    from solus_api.livebench.bench_checks_routes import router as bench_checks_router
    from solus_api.livebench.bench_part_views_routes import router as bench_part_views_router
    from solus_api.livebench.bench_router import router as bench_router
    from solus_api.livebench.looks.look_routes import router as bench_looks_router
    from solus_api.livebench.media_socket import media_router
    from solus_api.livebench.recordings.intake_route import router as bench_recordings_router
    from solus_api.livebench.recordings.recording_topics_route import router as bench_topics_router
    from solus_api.livebench.robot_link.robot_link_routes import robot_link_router
    from solus_api.livebench.runs.router import router as bench_runs_router
    from solus_api.livebench.runs.run_file_routes import router as bench_run_files_router
    from solus_api.livebench.runs.run_frames_route import router as bench_run_frames_router
    from solus_api.livebench.runs.run_scans_route import router as bench_run_scans_router
    from solus_api.livebench.scene.router import router as bench_scene_router
    from solus_api.livebench.stream import router as bench_stream_router
    from solus_api.livebench.twin.twin_routes import twin_router
    from solus_api.routers import bench_simulation

    for router in (
        bench_stream_router,
        media_router,
        bench_router,
        bench_checks_router,
        bench_part_views_router,
        bench_runs_router,
        bench_recordings_router,  # SOLUSDEV-330 P6: recordings from a file
        bench_topics_router,
        bench_looks_router,
        bench_run_files_router,
        bench_run_frames_router,
        bench_run_scans_router,
        bench_scene_router,
        robot_link_router,  # SOLUSDEV-330 P10-15: a robot computer's streams (R5)
        bench_simulation.router,
        twin_router,  # SOLUSDEV-330 P8-09: the twin, its meshes, the add menu's CAD rows
    ):
        app.include_router(router)


def wire_twin_meshes(state: Any, cleanup: AsyncExitStack) -> None:
    """SOLUSDEV-330 P8-09, at the API's startup: the store a twin mesh's bytes are deleted from,
    and what this process's mesh runner needs for a capture made by an inline sync. At shutdown
    both are unbound and the runner is closed (its running child killed)."""
    from solus_api.livebench.twin import twin_capture, twin_mesh_purge, twin_meshes

    cleanup.push_async_callback(_unwire_twin_meshes)  # first, so a failed bind still unwinds
    twin_mesh_purge.bind_twin_mesh_store(state.artifact_store)
    twin_capture.bind_twin_capture_deps(twin_meshes.MeshJobDeps.of_app(state))


async def _unwire_twin_meshes() -> None:
    from solus_api.livebench.twin import twin_capture, twin_mesh_purge, twin_meshes

    twin_capture.bind_twin_capture_deps(None)
    twin_mesh_purge.bind_twin_mesh_store(None)
    await twin_meshes.close_process_runner()


async def close_robot_pulls(state: Any) -> None:
    """K33 (g): the app's robot pulls close at shutdown (every pull cancelled, the robot keeps
    its copy); an API with none (hosted, or no watcher) has nothing to close."""
    if (pulls := getattr(state, "robot_pulls", None)) is not None:
        await pulls.aclose()


def start_robot_pulls(state: Any) -> None:
    """K34 (c): the sweep of the laptop's leftover pull files runs from API start (the lifespan),
    not only once a robot link opens; an API with no pulls starts nothing."""
    if (pulls := getattr(state, "robot_pulls", None)) is not None:
        pulls.start()


def wire_bench_evidence(state: Any, settings: Settings, complete: Any) -> None:
    """Recordings from a file, the look scheduler's reads, and the write-up of a stopped
    recording, on `state` (which already holds the sessions, the cameras, the run captures and
    the scheduler). Every stop path of a recording schedules its write-up, billed to its
    recorder (the narrator's dependencies)."""
    from solus_api.livebench.looks.decoded_cache import CachedDecoder, DecodedCache
    from solus_api.livebench.looks.still_broker import still_broker_of
    from solus_api.livebench.looks.still_decoder import ChildStillDecoder
    from solus_api.livebench.recordings.import_jobs import RecordingImports
    from solus_api.livebench.robot_link.link_planning import bind_link_app
    from solus_api.livebench.robot_link.link_recording import RobotPulls
    from solus_api.livebench.robot_link.pull_filing import OneConversion
    from solus_api.livebench.runs.write_up import WriteUpWriter

    bind_link_app(state)  # P10-14: a robot computer's start reads it; unbound (None) at shutdown
    state.bind_link_app = bind_link_app  # main.py's lifespan cleanup: `bind_link_app(None)`
    conversions = OneConversion()  # P10-19: one conversion a process, an import's or a pull's
    state.bench_recordings = RecordingImports(
        state.sessionmaker, state.artifact_store, state.envelope_cache, settings,
        converter=conversions,
    )  # fmt: skip
    decoder = ChildStillDecoder(
        settings.bench_look_decoder_bin, state.bench_runs.spool_dir, dev=settings.app_env == "dev"
    )
    state.bench_looks.attach(
        manager=state.bench_sessions,
        media=state.bench_media,
        broker=still_broker_of(state),
        artifacts=state.artifact_store,
        captures=state.bench_runs,
        decoder=CachedDecoder(decoder, DecodedCache()),
    )
    state.write_ups = WriteUpWriter(
        complete,
        state.sessionmaker,
        state.artifact_store,
        state.secret_store,
        state.redis,
        getattr(state, "enqueue", None),
        ttl_seconds=settings.artifact_ttl_seconds,
    )
    pulls = state.robot_pulls = RobotPulls.of_app(state, settings, conversions)  # P10-19
    schedule = state.write_ups.schedule  # a run with a robot copy is written up after its pull
    state.bench_runs.on_stopped = pulls.after_pull(schedule) if pulls else schedule
