"""SOLUSDEV-330 P7-11: the look scheduler wired into the app (P7 spec 1.13).

`create_app` builds ONE `LookScheduler` on `app.state.bench_looks` and attaches it to the
session manager, the cameras, the still broker, the artifact store and the run captures. A
session's evaluator hears the narrator first, exactly as before, then the scheduler; the
session manager's event sink still fills the bench's event ring, then the scheduler hears the
event; a bench SOL turn holds its person's scheduled looks while it streams. Building the app
makes no model call: no test here reaches a provider.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from conftest import create_project, create_team, me
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import ValidationError
from solus_api import main
from solus_api.agent.runtime import AgentRunContext
from solus_api.agent.stream import AgentEvent
from solus_api.agent.vision.bench_look import LookCaller
from solus_api.core.config import Settings
from solus_api.graph import read_scope
from solus_api.livebench.bench_router import BenchEventRing
from solus_api.livebench.bench_subjects import bench_deps_of
from solus_api.livebench.looks import look_scheduler
from solus_api.livebench.looks import look_types as lt
from solus_api.livebench.looks.decoded_cache import CachedDecoder
from solus_api.livebench.looks.look_guards import LookGuards
from solus_api.livebench.looks.look_scheduler import LookScheduler
from solus_api.livebench.looks.still_broker import still_broker_of
from solus_api.livebench.session_view_types import SessionView
from solus_api.routers import sol
from sqlalchemy.ext.asyncio import AsyncEngine
from test_sol import _create_conversation

_Hook = Callable[[uuid.UUID, list[uuid.UUID]], Awaitable[None]]
_TLW_LOOKS_PATH = "/api/v1/projects/{project_id}/bench/sessions/{session_id}/looks"


def _tlw_view(owner: uuid.UUID | None) -> SessionView:
    return SessionView(
        project_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        robot_entity_id=uuid.uuid4(),
        owner_user_id=owner,
        parts={},
    )


async def _tlw_noop(*_args: object) -> None:
    pass


async def _tlw_open_gate(*_args: Any, **_kwargs: Any) -> None:
    """The per-minute turn gate, open (it counts real seconds per user for the process)."""


def _tlw_quiet_lifespan(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lifespan with no logging set-up, no provider report, no tables and no hub."""
    monkeypatch.setattr(main, "configure_logging", lambda: None)
    monkeypatch.setattr(main, "report_provider_refs", _tlw_noop)
    monkeypatch.setattr(main, "create_all_tables", _tlw_noop)
    app.state.graph_hub = SimpleNamespace(start=_tlw_noop, stop=_tlw_noop)
    app.state.hardware_connections = SimpleNamespace(startup=_tlw_noop, aclose=_tlw_noop)
    app.state.device_watch = None


class _TlwHooks:
    """Each bound function patched in: what it was bound with and what its hook heard."""

    def __init__(self) -> None:
        self.bound: list[tuple[str, SessionView]] = []
        self.heard: list[tuple[str, uuid.UUID, list[uuid.UUID]]] = []

    def binder(self, name: str, silent: bool = False) -> Callable[[SessionView], _Hook | None]:
        def bound(view: SessionView) -> _Hook | None:
            self.bound.append((name, view))
            if silent:
                return None

            async def on_raised(root_id: uuid.UUID, finding_ids: list[uuid.UUID]) -> None:
                self.heard.append((name, root_id, finding_ids))

            return on_raised

        return bound


class _TlwRunner:
    """The scripted runner: one message, a look at what the scheduler holds, then a second
    message or a failure. No model is called."""

    def __init__(self, holds: list[tuple[str, uuid.UUID, uuid.UUID]]) -> None:
        self.holds = holds
        self.during: list[list[tuple[str, uuid.UUID, uuid.UUID]]] = []
        self.fail = False

    async def run(self, ctx: AgentRunContext) -> AsyncIterator[AgentEvent]:
        yield AgentEvent.message("Looking.")
        self.during.append(list(self.holds))
        if self.fail:
            raise RuntimeError("the runner broke")
        yield AgentEvent.message("Done.")


async def test_create_app_builds_one_attached_scheduler_and_calls_no_model(
    settings: Settings, engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scheduler gets the gateway's `complete` (never called while the app is built), the
    app's sessionmaker, secret store, redis and enqueue, the telemetry buffer and fresh guards;
    it is attached once to the app's own manager, cameras, broker, artifacts and captures, with
    no decoder (`NO_DECODER` until the decoder card)."""
    from solus_api.hardware.runtime_owner import RuntimeOwner

    calls: list[object] = []
    made: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def no_model(*args: object, **kwargs: object) -> None:
        calls.append(args)
        raise AssertionError("building the app called a model")

    class _TlwScheduler(LookScheduler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            made.append((args, kwargs))
            super().__init__(*args, **kwargs)

        def attach(self, **kwargs: Any) -> None:
            made.append(((), kwargs))
            super().attach(**kwargs)

    monkeypatch.setattr(main, "complete", no_model)
    monkeypatch.setattr(look_scheduler, "LookScheduler", _TlwScheduler)
    app = main.create_app(settings=settings, engine=engine)
    state = app.state
    try:
        (args, kwargs), (_, attached) = made
        caller, sessionmaker, buffer, guards = args
        assert state.bench_looks is not None and isinstance(state.bench_looks, _TlwScheduler)
        assert isinstance(caller, LookCaller) and cast(object, caller.complete_fn) is no_model
        assert caller.sessionmaker is state.sessionmaker and sessionmaker is state.sessionmaker
        assert caller.secret_store is state.secret_store and caller.redis is state.redis
        assert caller.enqueue is getattr(state, "enqueue", None)
        assert buffer is state.telemetry_plumbing._buffer and isinstance(guards, LookGuards)
        assert kwargs == {}
        assert attached == {
            "manager": state.bench_sessions,
            "media": state.bench_media,
            "broker": still_broker_of(state),
            "artifacts": state.artifact_store,
            "captures": state.bench_runs,
            "decoder": state.bench_looks.decoder,
        }
        # P7-23: the cached decoder of the sandboxed child; with no binary named it decodes nothing
        assert isinstance(state.bench_looks.decoder, CachedDecoder)
        assert state.bench_looks.decoder is not lt.NO_DECODER
        assert bench_deps_of(state).looks is state.bench_looks
        assert calls == []
    finally:
        state.hardware_connections.owner = RuntimeOwner(home=tmp_path, location=tmp_path)
        await state.write_ups.aclose()
        await state.hardware_connections.aclose()


async def test_the_looks_router_is_mounted(app: FastAPI, client: AsyncClient) -> None:
    """`PUT .../looks` is a route of the app: unauthenticated it is a 401, not a 404."""
    routes = {
        (getattr(route, "path", None), method)
        for route in app.routes
        for method in getattr(route, "methods", None) or ()
    }
    url = _TLW_LOOKS_PATH.format(project_id=uuid.uuid4(), session_id=uuid.uuid4())

    answer = await client.put(url, json={"cadence_s": 5})

    assert (_TLW_LOOKS_PATH, "PUT") in routes
    assert answer.status_code == 401, answer.text


async def test_the_evaluator_hears_the_narrator_first_then_the_scheduler(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both bound to the same view; each hook gets the very objects the evaluator passed."""
    hooks = _TlwHooks()
    monkeypatch.setattr(app.state.narrator, "bound", hooks.binder("narrator"))
    monkeypatch.setattr(app.state.bench_looks, "bound", hooks.binder("looks"))
    view, root, ids = _tlw_view(uuid.uuid4()), uuid.uuid4(), [uuid.uuid4(), uuid.uuid4()]

    evaluator = app.state.bench_sessions._evaluator_factory(view)
    await evaluator._on_raised(root, ids)

    assert hooks.bound == [("narrator", view), ("looks", view)]
    assert [(name, at) for name, at, _ in hooks.heard] == [("narrator", root), ("looks", root)]
    assert all(heard is ids for _, _, heard in hooks.heard)


@pytest.mark.parametrize(("silent", "alone"), [("narrator", "looks"), ("looks", "narrator")])
async def test_with_one_hook_none_the_other_is_called_alone(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, silent: str, alone: str
) -> None:
    hooks = _TlwHooks()
    monkeypatch.setattr(app.state.narrator, "bound", hooks.binder("narrator", silent == "narrator"))
    monkeypatch.setattr(app.state.bench_looks, "bound", hooks.binder("looks", silent == "looks"))
    root, ids = uuid.uuid4(), [uuid.uuid4()]

    evaluator = app.state.bench_sessions._evaluator_factory(_tlw_view(uuid.uuid4()))
    await evaluator._on_raised(root, ids)

    assert hooks.heard == [(alone, root, ids)]


@pytest.mark.parametrize(("sim", "heard_by_a_routine"), [(False, True), (True, False)])
async def test_a_simulations_warning_never_reaches_a_real_routines_listener(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, sim: bool, heard_by_a_routine: bool
) -> None:
    """The owner's decision of 2026-11-23, after the merge of SOLUSDEV-326: a warning raised in
    a SIMULATION session of a robot tells the narrator and the look scheduler as before, but
    never the listeners of a real motion routine on that robot (it would stop a real arm for a
    finding that exists only in a simulator). A real session's warning still reaches them."""
    from dataclasses import replace

    from solus_api.livebench.findings.raised_fanout import RAISED

    hooks = _TlwHooks()
    monkeypatch.setattr(app.state.narrator, "bound", hooks.binder("narrator"))
    monkeypatch.setattr(app.state.bench_looks, "bound", hooks.binder("looks"))
    view = replace(_tlw_view(uuid.uuid4()), sim=sim)
    robot, ids = view.robot_entity_id, [uuid.uuid4()]
    routine: list[tuple[uuid.UUID, list[uuid.UUID]]] = []

    async def listener(robot_id: uuid.UUID, finding_ids: list[uuid.UUID]) -> None:
        routine.append((robot_id, finding_ids))

    unsubscribe = RAISED.listen(view.project_id, robot, listener)
    try:
        evaluator = app.state.bench_sessions._evaluator_factory(view)
        await evaluator._on_raised(robot, ids)
    finally:
        unsubscribe()

    assert [name for name, _, _ in hooks.heard] == ["narrator", "looks"]
    assert routine == ([(robot, ids)] if heard_by_a_routine else [])


async def test_a_session_with_no_owner_has_no_on_raised(app: FastAPI) -> None:
    """The narrator's hook is None for an ownerless view, and so is the scheduler's."""
    view = _tlw_view(None)

    evaluator = app.state.bench_sessions._evaluator_factory(view)

    assert app.state.narrator.bound(view) is None and app.state.bench_looks.bound(view) is None
    assert evaluator._on_raised is None


async def test_the_event_sink_fills_the_ring_as_before_and_the_scheduler_hears_each_event(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ring holds what `BenchEventRing.record` alone would; a malformed event still raises
    to the manager unchanged, and the scheduler has heard it too."""
    heard: list[tuple[uuid.UUID, dict[str, Any], uuid.UUID | None]] = []
    monkeypatch.setattr(
        app.state.bench_looks, "hear_change", lambda p, e, ent: heard.append((p, e, ent))
    )
    project, camera, at = uuid.uuid4(), uuid.uuid4(), datetime(2026, 11, 22, 9, 0, tzinfo=UTC)
    events: list[tuple[dict[str, Any], uuid.UUID | None]] = [
        (
            {"kind": "change_point", "device_id": "cam-1", "signal": "cam.scene_change", "at": at},
            camera,
        ),
        ({"kind": "threshold_breach", "device_id": "imu-1", "signal": "accel", "at": at}, None),
    ]
    alone = BenchEventRing()
    sink = app.state.bench_sessions._event_sink

    for event, entity in events:
        alone.record(project, event, entity)
        sink(project, event, entity)
    with pytest.raises(ValidationError):
        sink(project, {"kind": "nonsense"}, None)

    assert app.state.bench_events.owned(project, 10) == alone.owned(project, 10)
    assert len(alone.owned(project, 10)) == 2
    assert heard == [(project, e, ent) for e, ent in events] + [
        (project, {"kind": "nonsense"}, None)
    ]


async def test_shutdown_closes_the_scheduler_after_the_sessions(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No look starts after `aclose_all`: the sessions close first, then the scheduler, then
    the narrator."""
    order: list[str] = []
    looks_close = app.state.bench_looks.aclose

    async def closed(name: str) -> None:
        order.append(name)

    async def looks() -> None:
        order.append("looks")
        await looks_close()

    _tlw_quiet_lifespan(app, monkeypatch)
    app.state.bench_sessions = SimpleNamespace(aclose_all=lambda: closed("sessions"))
    app.state.narrator = SimpleNamespace(aclose=lambda: closed("narrator"))
    monkeypatch.setattr(app.state.bench_looks, "aclose", looks)

    async with app.router.lifespan_context(app):
        pass

    assert order == ["sessions", "looks", "narrator"]


async def _tlw_cut(scope: Any, stream: AsyncIterator[str]) -> AsyncIterator[str]:
    """The response closing the stream after its first frame, as a client that leaves does."""
    first = await anext(stream)
    await stream.aclose()  # type: ignore[attr-defined]
    yield first


async def test_a_bench_turn_holds_its_persons_looks_while_it_streams(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Held while the bench turn streams and released after its last frame, after a failed
    stream and after a closed one; a turn without the bench surface holds nothing."""
    holds: list[tuple[str, uuid.UUID, uuid.UUID]] = []
    scheduler = app.state.bench_looks
    monkeypatch.setattr(scheduler, "hold", lambda p, u: holds.append(("hold", p, u)))
    monkeypatch.setattr(scheduler, "release", lambda p, u: holds.append(("release", p, u)))
    monkeypatch.setattr(sol, "check_frequency_cap", _tlw_open_gate)
    runner = _TlwRunner(holds)
    app.state.agent_runner = runner
    alice = uuid.UUID((await me(client, alice_headers))["id"])
    team = await create_team(client, alice_headers)
    project = await create_project(client, alice_headers, team["id"])
    chat = await _create_conversation(client, alice_headers, project["id"])
    url = f"/api/v1/projects/{project['id']}/sol/conversations/{chat['id']}/messages"
    pid = uuid.UUID(project["id"])
    held, released = ("hold", pid, alice), ("release", pid, alice)

    async def say(**extra: Any) -> list[tuple[str, uuid.UUID, uuid.UUID]]:
        holds.clear()
        body = {"content": "what is on the bench?", **extra}
        answer = await client.post(url, headers=alice_headers, json=body)
        assert answer.status_code == 200, answer.text
        return list(holds)

    plain = await say()
    on_bench = await say(surface="bench")
    runner.fail = True
    failed = await say(surface="bench")
    runner.fail = False
    with pytest.MonkeyPatch.context() as cut:
        cut.setattr(read_scope, "scoped_stream", _tlw_cut)
        closed = await say(surface="bench")

    assert plain == [] and runner.during[0] == []
    assert runner.during[1:3] == [[held], [held]]
    assert on_bench == [held, released] and failed == [held, released]
    assert closed == [held, released] and len(runner.during) == 3
