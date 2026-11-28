"""SOLUSDEV-330 P1-19 — P1 acceptance on a scripted provider: SOL runs the bench, in process.

Every SOL turn runs the production shape — `LlmRunner` over the gateway (metering, ledger, the
`model call start` line), `build_mode_dispatch` outside `build_dispatch` with the real
`request_confirmation` park, `decide_confirmation` for approvals — with ONE substitution: the
provider adapter is `_LbaModel`, defined here, which emits each scenario's tool calls and never
leaves the process (`build_adapter_registry` is forbidden for the module, the sim acceptance's
guard). The narrator and the session write-up writer reach the same gateway with it too.

The bench is the app's routes and socket over a real `SessionManager` (evaluators with the real
rules, ticked by the test), a real `RunCaptureManager` and a fake local runner (`open_robot`,
`listen_restarts`, a drivable tap per open): the fake arm plus one lone part Alice keeps out of
the graph. Each scenario's scripted calls must equal the gateway's `model call start` lines; one
table prints at the end. The gateway admits 20 calls a minute a person: scenario 1 is two tests.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator, Iterator, Mapping, MutableMapping, Sequence
from datetime import timedelta
from typing import Any, Final, cast

import pytest
from fastapi import FastAPI
from fixtures.fake_arm import CHANNELS, DEVICE_REF, DRIVER_ID, LIMITS, ROBOT_NAME, seed_fake_arm
from fixtures.fake_systems import FakeSolSystems
from httpx import AsyncClient
from solus_api.agent import prompt
from solus_api.agent.confirmations import decide_confirmation, request_confirmation
from solus_api.agent.execution_policy import BuildExecutionPolicy
from solus_api.agent.finding_narration import Narrator
from solus_api.agent.modes import ActionMode, build_mode_dispatch
from solus_api.agent.runtime import AgentRunContext, LlmRunner, build_dispatch
from solus_api.agent.tools.bench_registration import register_bench_tools
from solus_api.agent.tools.bench_tool_types import (
    COMPARE_RUNS,
    LIST_RUNS,
    LIST_SESSIONS,
    OPEN_RUN,
    RECORD,
    SET_BASELINE,
    START_SESSION,
    STOP_SESSION,
    WHAT_CHANGED,
)
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolResult
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.graph import kinds
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.read_scope import visibility_attrs
from solus_api.graph.resolver import DbEntityResolver
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.hardware import config as hw
from solus_api.hardware.store import put_entity_config
from solus_api.livebench.bench_subjects import bench_deps_of
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.findings.window_evaluator import WindowEvaluator
from solus_api.livebench.runs.capture import RunCaptureManager
from solus_api.livebench.runs.write_up import WriteUpWriter
from solus_api.livebench.sessions import SessionManager, SessionView
from solus_api.livebench.sim_runs import part_robot_lookup
from solus_api.models import CreditLedger, Domain, GraphEntity, ToolConfirmation, utcnow
from solus_api.orchestration import gateway
from solus_api.orchestration.providers import ImageBlock, ToolConversation, ToolUse, Usage
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_bench_router import FakeLocal, TapConn
from test_in_graph import _Team, _team

from test_sim_acceptance import _HEADER, CallOutcome, ReportRow, SeenTurn, _fund, _line  # type: ignore[import-not-found]  # isort: skip
from test_sim_acceptance import _no_real_provider as _no_real_provider  # autouse; off mypy's path

Maker = async_sessionmaker[AsyncSession]
_LbaItem = tuple[str, dict[str, Any]]
_LbaRound = Sequence[str | _LbaItem]

GATEWAY_LOGGER: Final = "solus.orchestration.gateway"
START_LINE: Final = "model call start"
PROVIDERS: Final = ("anthropic", "openai", "google")
WAITING: Final = "waiting for the person to approve"
LONE_SERIAL: Final = "LONE-ACC-0001"
LONE_REF: Final = f"usb:{LONE_SERIAL}"
LONE_NAME: Final = "lone acceptance board"
HZ: Final = 20.0
#: What the write-up's scripted model answers: a reply that does not parse (the fixed lines stand).
SUMMARY_REPLY: Final = '["Possible stall; the cause remains uncertain."]'
_LBA_USER_SET: Final = hw.ProvenanceRecord(by=hw.FieldProvenance.USER)
_LBA_REPORT: list[ReportRow] = []


@pytest.fixture(scope="session", autouse=True)
def _lba_print_report(request: pytest.FixtureRequest) -> Iterator[None]:
    yield
    reporter: Any = request.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None or not _LBA_REPORT:
        return
    for line in ("", "P1-19 bench tools acceptance", _HEADER, *map(_line, _LBA_REPORT)):
        reporter.write_line(line)


# ----------------------------------------------------------------------- the scripted model


class _LbaModel:
    """One provider adapter, in process. A tool-calling round pops the next scripted round (text
    and tool uses under the provider-safe names); any other call answers `reply`. Counted."""

    def __init__(
        self,
        rounds: Sequence[_LbaRound] = (),
        offered: Mapping[str, str] | None = None,
        *,
        reply: str = "ok",
    ) -> None:
        self.rounds: deque[_LbaRound] = deque(rounds)
        self.offered, self.reply, self.calls = offered or {}, reply, 0

    async def stream(
        self,
        model_name: str,
        query: str,
        *,
        max_tokens: int,
        images: Sequence[ImageBlock] | None = None,
        conversation: ToolConversation | None = None,
        reasoning_effort: str | None = None,
        show_thinking: bool = False,
    ) -> AsyncIterator[str | ToolUse | Usage]:
        self.calls += 1
        if conversation is None or not self.rounds:
            yield self.reply
            yield Usage(tokens_in=5, tokens_out=1)
            return
        for index, item in enumerate(self.rounds.popleft()):
            if isinstance(item, str):
                yield item
                continue
            tool, args = item
            yield ToolUse(id=f"tu_{self.calls}_{index}", name=self.offered[tool], args=args)
        yield Usage(tokens_in=5, tokens_out=2)

    def adapters(self) -> dict[str, Any]:
        return {name: self for name in PROVIDERS}


def _lba_ok(outcome: CallOutcome) -> dict[str, Any]:
    assert outcome.ok and outcome.value is not None, (outcome.tool, outcome.error)
    return cast(dict[str, Any], outcome.value)  # CallOutcome is Any here: see the imports


def _lba_rows_of(outcome: CallOutcome) -> list[dict[str, Any]]:
    """A read tool's answer, one JSON row a line."""
    return [json.loads(line) for line in str(_lba_ok(outcome)["text"]).splitlines()]


def _lba_said(outcome: CallOutcome) -> str:
    return json.dumps(outcome.value) if outcome.ok else str(outcome.error)


# ------------------------------------------------------------------------------- the bench


class _LbaLocal(FakeLocal):
    """The fake local runner (its `listen_restarts` answers from `restarts`) with the robot
    opener. Every open hands back a `TapConn` the test drives."""

    async def open_robot(
        self, config: dict[str, Any], *, project_id: uuid.UUID, user_id: uuid.UUID | None = None
    ) -> TapConn:
        return await self._open("robot", config=config, project_id=project_id, user_id=user_id)


async def _lba_never(seconds: float) -> None:
    """The evaluators' ticker never wakes on its own: the test ticks each one."""
    await asyncio.Event().wait()


class _LbaBench:
    """One project's bench and SOL surface for Alice (who onboards) and Bob (a teammate)."""

    def __init__(self, app: FastAPI, team: _Team, caplog: pytest.LogCaptureFixture) -> None:
        self.app, self.team, self.caplog = app, team, caplog
        self.maker: Maker = app.state.sessionmaker
        self.local, self.buffer = _LbaLocal(), InMemoryTelemetryBuffer(capacity=4096)
        plumbing = TelemetryPlumbing(self.buffer, DbEntityResolver(self.maker))
        self.narrator_model, self.summary_model = _LbaModel(), _LbaModel(reply=SUMMARY_REPLY)
        complete = functools.partial(gateway.complete, adapters=self.narrator_model.adapters())
        fast = {"debounce_seconds": 0.05, "flush_interval_seconds": 0.05}
        self.narrator = Narrator(complete, self.maker, app.state.secret_store, None, None, **fast)
        self.evaluators: dict[uuid.UUID, tuple[WindowEvaluator, SessionView]] = {}
        self.manager = SessionManager(
            plumbing,
            event_sink=app.state.bench_events.record,
            evaluator_factory=self._evaluator,
            robot_of_part=part_robot_lookup(self.maker),
        )
        self.captures = RunCaptureManager(self.maker, app.state.artifact_store, self.manager)
        plumbing.capture_sink = self.captures.ingest
        # P4-17: a stop's write-up, with no model until a scenario names one (scenario 8)
        held = (self.maker, app.state.artifact_store, app.state.secret_store, None, None)
        ttl = app.state.settings.artifact_ttl_seconds
        self.write_ups = app.state.write_ups = WriteUpWriter(None, *held, ttl_seconds=ttl)
        self.captures.on_stopped = self.write_ups.schedule
        app.state.telemetry_plumbing, app.state.bench_local = plumbing, self.local
        app.state.bench_sessions, app.state.bench_runs = self.manager, self.captures
        self.conns: dict[uuid.UUID, TapConn] = {}
        self.cursor, self.scripted, self.started = utcnow(), 0, time.perf_counter()
        caplog.set_level(logging.INFO, logger=GATEWAY_LOGGER)

    @property
    def project(self) -> uuid.UUID:
        return self.team.project_id

    @property
    def alice(self) -> uuid.UUID:
        return self.team.alice_id

    @property
    def bob(self) -> uuid.UUID:
        return uuid.UUID(self.team.bob["id"])

    def _evaluator(self, view: SessionView) -> WindowEvaluator:
        evaluator = WindowEvaluator(
            self.buffer,
            self.maker,
            self.app.state.envelope_cache,
            SIGNAL_RULES,
            self.app.state.bench_events,
            on_raised=self.narrator.bound(view),
            artifacts=self.app.state.artifact_store,
            artifact_ttl_seconds=self.app.state.settings.artifact_ttl_seconds,
            now=lambda: max(utcnow(), self.cursor),
            sleep=_lba_never,
        )
        self.evaluators[view.session_id] = (evaluator, view)
        return evaluator

    def registry(self, user: uuid.UUID) -> ToolRegistry:
        """The `bench.*` family as `user`, registered as `build_sol_registry` registers it."""
        registry = ToolRegistry()
        register_bench_tools(
            registry,
            self.maker,
            self.project,
            user_id=user,
            deps=bench_deps_of(self.app.state),
            hardware_local=self.local,
        )
        return registry

    async def turn(
        self, user: uuid.UUID, rounds: Sequence[_LbaRound], *, mode: ActionMode, force: bool
    ) -> list[CallOutcome]:
        registry = self.registry(user)
        descriptors = tuple(registry.list())
        model = _LbaModel(rounds, prompt.provider_tool_names(descriptors))
        policy = BuildExecutionPolicy(registry, mode, force_confirmation=force)

        async def park(call: Any) -> Any:
            team, project = uuid.UUID(self.team.team), self.project
            async with self.maker() as db:
                parked = await request_confirmation(
                    db, registry, call, project_id=project, team_id=team, user_id=user
                )
                await db.commit()
                return parked

        gated = build_dispatch(registry, park, routine_policy=policy)
        ctx = AgentRunContext(
            prompt="Run the bench.",
            tools=descriptors,
            dispatch=build_mode_dispatch(mode, descriptors, gated, registry=registry),
            executed_build_calls=policy.executed_calls,
            systems=FakeSolSystems(),
            project_id=self.project,
            action_mode=mode,
            force_confirmation=force,
            user_id=user,
            sessionmaker=self.maker,
            secret_store=InMemorySecretStore(),
        )
        events = [event async for event in LlmRunner(adapters=model.adapters()).run(ctx)]
        self.scripted += model.calls
        return cast(list[CallOutcome], SeenTurn(events).outcomes)  # SeenTurn is Any here

    async def call(self, tool: str, args: dict[str, Any], **turn: Any) -> CallOutcome:
        """One plain chat turn whose model calls one tool, then answers: Alice's Do turn unless
        `user`, `mode` or `force` say otherwise."""
        rounds: list[_LbaRound] = [[(tool, args)], ["Done."]]
        user, mode = turn.pop("user", self.alice), turn.pop("mode", ActionMode.DO)
        (outcome,) = await self.turn(user, rounds, mode=mode, force=turn.pop("force", False))
        return outcome

    async def start(self, args: dict[str, Any], **turn: Any) -> uuid.UUID:
        """`bench.start_session` in a turn; the session id, its tap kept for `feed`."""
        value = _lba_ok(await self.call(START_SESSION, args, **turn))
        session_id = uuid.UUID(value["session_id"])
        if not value["attached"]:
            self.conns[session_id] = self.local.conns[-1]
        return session_id

    async def record(self, session_id: uuid.UUID, rows: Sequence[Mapping[str, float]]) -> str:
        """`bench.record` start, the rows streamed, `bench.record` stop: the run id. One row
        first, unrecorded, so the session has resolved its part (a run records what resolved)."""
        await self.feed(session_id, LONE_REF, rows[:1])
        args = {"action": "start", "session_ids": [str(session_id)], "name": "Acceptance"}
        run_id = str(_lba_ok(await self.call(RECORD, args))["run_id"])
        await self.feed(session_id, LONE_REF, rows)
        stopped = _lba_ok(await self.call(RECORD, {"action": "stop", "run_id": run_id}))
        assert stopped["status"] == "completed", stopped
        return run_id

    async def approve(self, card_id: uuid.UUID) -> ToolResult:
        mine = {"project_id": self.project, "user_id": self.alice}
        async with self.maker() as db:
            registry = self.registry(self.alice)
            result = await decide_confirmation(db, registry, card_id, approve=True, **mine)
            await db.commit()
        return result

    async def feed(
        self, session_id: uuid.UUID, device_id: str, rows: Sequence[Mapping[str, float]]
    ) -> None:
        """One packet a row through the session's tap, `HZ` apart in event time, never before
        the last packet and never before now (a run counts from its start)."""
        start = max(self.cursor, utcnow())
        units = {f"{part}.{quantity}": unit for quantity, unit in CHANNELS for part in _LBA_PARTS}
        for index, values in enumerate(rows):
            packet = TelemetryPacket(
                device_id=device_id,
                timestamp=start + timedelta(seconds=index / HZ),
                values=dict(values),
                units={name: units[name] for name in values},
            )
            await self.conns[session_id].tap(packet)
        self.cursor = start + timedelta(seconds=len(rows) / HZ)

    async def judge(self, session_id: uuid.UUID) -> list[uuid.UUID]:
        """One tick of the session's evaluator; a raise waits for its one narration call."""
        evaluator, view = self.evaluators[session_id]
        before = self.narrated(session_id)
        raised = await evaluator.tick(view)
        deadline = time.perf_counter() + 10
        while raised and self.narrated(session_id) <= before:
            assert time.perf_counter() < deadline, "the narrator never called"
            await asyncio.sleep(0.02)
        return raised

    def narrated(self, session_id: uuid.UUID) -> int:
        return self.manager.model_calls(self.project, session_id).get("narrator", 0)

    async def cards(self) -> list[ToolConfirmation]:
        async with self.maker() as db:
            return list(await db.scalars(select(ToolConfirmation).order_by(ToolConfirmation.id)))

    async def finding(self, finding_id: uuid.UUID) -> GraphEntity:
        async with self.maker() as db:
            row = await db.get(GraphEntity, finding_id, populate_existing=True)
        assert row is not None
        return row

    async def finish(self, name: str, note: str = "") -> None:
        scripted = self.scripted + self.narrator_model.calls + self.summary_model.calls
        starts = sum(1 for r in self.caplog.records if r.getMessage().startswith(START_LINE))
        async with self.maker() as db:
            ledger = await db.scalar(select(func.count()).select_from(CreditLedger))
            cards = await db.scalar(select(func.count()).select_from(ToolConfirmation))
        seconds = time.perf_counter() - self.started
        row = ReportRow(name, scripted, starts, int(ledger or 0), int(cards or 0), seconds, note)
        assert row.real == 0, row  # every model call was a scripted one
        _LBA_REPORT.append(row)


_LBA_PARTS: Final = ("lone", "servo3")


def _lba_rows(count: int, **values: float) -> list[dict[str, float]]:
    return [{f"lone.{name}": value for name, value in values.items()} for _ in range(count)]


def _lba_sweep(count: int = 40) -> list[dict[str, float]]:
    """The lone part's position swept over 0 to 19 deg: what a baseline measures."""
    return [{"lone.position": float(index % 20)} for index in range(count)]


async def _lba_lone_part(db: AsyncSession, team: _Team) -> uuid.UUID:
    """A part on no robot, bound on its own to `LONE_REF`, configured as the fake arm's parts
    are (`lone.<quantity>`, the fake limits), kept out of the graph by Alice."""
    part = GraphEntity(
        project_id=team.project_id,
        kind=kinds.PART,
        domain=Domain.ELECTRICAL,
        origin="manual",
        name=LONE_NAME,
        external_ref=LONE_REF,
        attrs=visibility_attrs(in_graph=False, onboarded_by=team.alice_id),
    )
    db.add(part)
    await db.flush()
    binding = hw.PortableTransportBinding(kind=hw.TransportKind.USB_SERIAL, binding=LONE_SERIAL)
    brain = hw.BrainIdentity(binding=binding, protocol=hw.ProtocolBinding(driver_id=DRIVER_ID))
    config = hw.EntityHardwareConfig(
        entity_id=part.id,
        identity=[brain],
        component=hw.PartConfig(
            telemetry=[hw.TelemetryChannel(name=f"lone.{q}", unit=unit) for q, unit in CHANNELS],
            limits=hw.PartLimits(values=dict(LIMITS)),
        ),
        provenance={"identity": _LBA_USER_SET, "component": _LBA_USER_SET},
    )
    await put_entity_config(
        db, team.project_id, part, config, expected_version=0, created_by=team.alice_id
    )
    await db.commit()
    return part.id


class _LbaWorld:
    def __init__(
        self, bench: _LbaBench, client: AsyncClient, headers: tuple[dict[str, str], ...]
    ) -> None:
        self.bench, self.client = bench, client
        self.alice, self.bob = headers
        self.robot = self.servo3 = self.lone = uuid.uuid4()

    def url(self, *parts: str) -> str:
        return self.bench.team.url("bench", *parts)


@pytest.fixture
async def lba(
    app: FastAPI,
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    caplog: pytest.LogCaptureFixture,
) -> AsyncIterator[_LbaWorld]:
    team = await _team(client, alice_headers, bob_headers)
    arm = await seed_fake_arm(db, team.project_id, user_id=team.alice_id)
    await db.commit()
    world = _LbaWorld(_LbaBench(app, team, caplog), client, (alice_headers, bob_headers))
    world.robot, world.servo3 = arm.robot, arm.parts[2]
    world.lone = await _lba_lone_part(db, team)
    for user in (world.bench.alice, world.bench.bob):
        await _fund(world.bench.maker, user)
    try:
        yield world
    finally:
        await world.bench.narrator.aclose()
        await world.bench.captures.aclose()
        await world.bench.write_ups.aclose()
        await world.bench.manager.aclose_all()


async def _lba_lone_finding(lba: _LbaWorld) -> tuple[uuid.UUID, GraphEntity]:
    """Alice listens to the lone part, which draws 2.4 A against its 1.0 A rating."""
    bench = lba.bench
    session_id = await bench.start({"part_ids": [str(lba.lone)]})
    await bench.feed(session_id, LONE_REF, _lba_rows(30, current=2.4))
    (finding_id,) = await bench.judge(session_id)
    return session_id, await bench.finding(finding_id)


async def _lba_run_attrs(lba: _LbaWorld, run_id: str) -> dict[str, Any]:
    return dict((await lba.bench.finding(uuid.UUID(run_id))).attrs)


async def _lba_socket(app: FastAPI, project: uuid.UUID, session_id: uuid.UUID, token: str) -> Any:
    """What a member's bench socket gets first, driven in this loop: a frame, or its close code."""
    auth = json.dumps({"type": "authenticate", "project_id": str(project), "token": token})
    inbox: asyncio.Queue[MutableMapping[str, Any]] = asyncio.Queue()
    inbox.put_nowait({"type": "websocket.connect"})
    inbox.put_nowait({"type": "websocket.receive", "text": auth})
    first: asyncio.Future[Any] = asyncio.get_running_loop().create_future()

    async def send(message: MutableMapping[str, Any]) -> None:
        if not first.done() and message["type"] == "websocket.close":
            first.set_result(message.get("code", 1000))
        elif not first.done() and message["type"] == "websocket.send":
            first.set_result(json.loads(message["text"]))
            inbox.put_nowait({"type": "websocket.disconnect", "code": 1000})

    path = f"/ws/v1/bench/sessions/{session_id}"
    scope: dict[str, Any] = {"type": "websocket", "asgi": {"version": "3.0"}, "scheme": "ws"}
    scope |= {"path": path, "raw_path": path.encode(), "query_string": b"", "root_path": ""}
    scope |= {"headers": [(b"host", b"test")], "client": ("127.0.0.1", 50000)}
    scope |= {"server": ("test", 80), "subprotocols": [], "state": {}}
    served = asyncio.create_task(app(scope, inbox.get, send))
    result = await asyncio.wait_for(first, 10)
    await asyncio.wait_for(served, 10)
    return result


# ============================================================================== scenario 1


async def test_scenario_1a_each_session_tool_answers_ok(lba: _LbaWorld) -> None:
    """One scripted turn a tool: start_session, record start, stop, list_sessions, stop."""
    bench = lba.bench
    session_id = await bench.start({"part_ids": [str(lba.lone)]})
    run_id = await bench.record(session_id, _lba_sweep())

    listed = _lba_ok(await bench.call(LIST_SESSIONS, {}))
    stopped = _lba_ok(await bench.call(STOP_SESSION, {"session_id": str(session_id)}))

    (row,) = listed["sessions"]
    assert (row["session_id"], row["started_via"], row["mine"]) == (str(session_id), "sol", True)
    assert row["subject"] == {"kind": "part", "root_id": str(lba.lone), "name": LONE_NAME}
    assert stopped["status"] == "ended" and "run_saved" not in stopped
    assert (await _lba_run_attrs(lba, run_id))["summary"]["status"] == "completed"
    await bench.finish("1a session tools", "start, record start+stop, list, stop: all ok")


async def _lba_rest_run(lba: _LbaWorld, session_id: str) -> str:
    """A run recorded through the routes (no model call): start, the sweep, stop."""
    post = functools.partial(lba.client.post, headers=lba.alice)
    started = await post(lba.url("runs"), json={"session_ids": [session_id], "name": "Rest"})
    assert started.status_code == 201, started.text
    run_id = str(started.json()["data"]["id"])
    await lba.bench.feed(uuid.UUID(session_id), LONE_REF, _lba_sweep())
    stopped = await post(lba.url("runs", run_id, "stop"))
    assert stopped.status_code == 200, stopped.text
    return run_id


async def test_scenario_1b_each_run_tool_answers_ok(lba: _LbaWorld) -> None:
    """One scripted turn a tool over two runs recorded through the routes: list_runs, open_run
    summary then detail, compare_runs, what_changed, set_baseline through its card."""
    bench = lba.bench
    body = {"mode": "real", "config": {"provider": "parts", "part_ids": [str(lba.lone)]}}
    opened = await lba.client.post(lba.url("sessions"), json=body, headers=lba.alice)
    assert opened.status_code == 201, opened.text
    session_id = str(opened.json()["data"]["id"])
    bench.conns[uuid.UUID(session_id)] = bench.local.conns[-1]
    await bench.feed(uuid.UUID(session_id), LONE_REF, _lba_sweep(1))
    first, second = await _lba_rest_run(lba, session_id), await _lba_rest_run(lba, session_id)
    calls: list[_LbaItem] = [
        (LIST_RUNS, {"subject_id": str(lba.lone)}),
        (OPEN_RUN, {"run_id": first}),
        (OPEN_RUN, {"run_id": first, "part_ids": [str(lba.lone)], "points": 20}),
        (COMPARE_RUNS, {"baseline_id": first, "candidate_id": second}),
        (WHAT_CHANGED, {"run_id": first, "other_run_id": second}),
    ]

    answered = [await bench.call(tool, args) for tool, args in calls]
    parked = await bench.call(SET_BASELINE, {"run_id": second})
    (card,) = await bench.cards()
    approved = await bench.approve(card.id)

    rows = [_lba_rows_of(outcome) for outcome in answered]
    assert {row["run_id"] for row in rows[0][1:]} == {first, second}
    assert rows[1][0]["subject"] == {"kind": "part", "root_id": str(lba.lone), "source": "live"}
    assert rows[2][0]["series"] == 1  # the one channel recorded
    assert not parked.ok and WAITING in str(parked.error) and card.tool == SET_BASELINE
    assert approved.ok and approved.value is not None, approved.error
    assert (approved.value["baseline"], approved.value["bands"]) == (True, 1)
    await bench.finish("1b run tools", "list, open x2, compare, what_changed, set_baseline: ok")


# ============================================================================== scenario 2


async def test_scenario_2_a_plain_chat_turn_starts_a_session_with_no_card(
    lba: _LbaWorld,
) -> None:
    bench = lba.bench
    lone = await bench.start({"part_ids": [str(lba.lone)]}, force=False)
    robot = await bench.start({"robot_id": str(lba.robot)}, force=True)

    assert await bench.cards() == []
    for session_id in (lone, robot):
        record = bench.manager.get(bench.project, session_id)
        assert (record.status, record.started_via) == ("active", "sol"), record
    await bench.finish("2 plain chat start", "force_confirmation false then true: 0 cards")


# ============================================================================== scenario 3


async def test_scenario_3_the_restart_approval_replays_stored_args(lba: _LbaWorld) -> None:
    bench = lba.bench
    bench.local.restarts = {DEVICE_REF}
    args = {"robot_id": str(lba.robot)}

    parked = await bench.call(START_SESSION, args)
    (card,) = await bench.cards()
    opened_before = list(bench.local.opened)
    approved = await bench.approve(card.id)

    assert not parked.ok and WAITING in str(parked.error)
    assert parked.args == args  # the model's own arguments never carried the mark
    marks = {"restart_approved": True, "restart_refs": [DEVICE_REF], "shown_subject": ROBOT_NAME}
    assert card.args == {**args, **marks}
    assert opened_before == []
    assert approved.ok and approved.value is not None, approved.error
    assert approved.value["restarted"] == [DEVICE_REF]
    (opened,) = bench.local.opened  # approving opens once
    assert opened["kind"] == "robot"
    record = bench.manager.get(bench.project, uuid.UUID(approved.value["session_id"]))
    assert record.device is not None and record.device["restarted"] == [DEVICE_REF]
    await bench.finish("3 restart approval", "1 card; stored args replayed; 1 open")


# ============================================================================== scenario 4


async def test_scenario_4_a_lone_part_raises_a_finding(lba: _LbaWorld) -> None:
    session_id, finding = await _lba_lone_finding(lba)

    checks = await lba.client.get(lba.url("sessions", str(session_id), "checks"), headers=lba.alice)

    assert finding.attrs["rule_id"] == "current_over_rating"
    assert finding.attrs["evidence"]["robot_id"] == str(lba.lone)
    assert checks.status_code == 200, checks.text
    assert [part["part_id"] for part in checks.json()["data"]["parts"]] == [str(lba.lone)]
    assert lba.bench.narrated(session_id) == 1
    await lba.bench.finish("4 lone part finding", "current_over_rating under the part")


# ============================================================================== scenario 5


async def test_scenario_5_a_measured_band_survives_a_cache_flush_and_loses_to_a_limit(
    lba: _LbaWorld,
) -> None:
    bench = lba.bench
    first = await bench.start({"part_ids": [str(lba.lone)]})
    run_id = await bench.record(first, _lba_sweep())
    await bench.call(SET_BASELINE, {"run_id": run_id})
    (card,) = await bench.cards()
    assert (await bench.approve(card.id)).ok
    part = await bench.finding(lba.lone)
    assert set(part.attrs["measured"]) == {"lone.position"}
    _lba_ok(await bench.call(STOP_SESSION, {"session_id": str(first)}))
    await bench.app.state.envelope_cache.invalidate(bench.project)

    later = await bench.start({"part_ids": [str(lba.lone)]})
    await bench.feed(later, LONE_REF, _lba_rows(30, position=60.0))
    (outside_id,) = await bench.judge(later)
    await bench.feed(later, LONE_REF, _lba_rows(30, position=170.0))
    raised = await bench.judge(later)

    outside = await bench.finding(outside_id)
    assert outside.attrs["rule_id"] == "outside_baseline_band"
    assert outside.attrs["evidence"]["bounds_source"] == "measured"
    assert outside.attrs["evidence"]["robot_id"] == str(lba.lone)
    (limit,) = [await bench.finding(found) for found in raised if found != outside_id]
    assert limit.attrs["rule_id"] == "sensor_out_of_range"
    assert limit.attrs["evidence"]["also"] == ["outside_baseline_band"]
    assert limit.attrs["evidence"]["bounds_source"] == "config"
    await bench.finish("5 measured band", "band after a cache flush; the config limit wins")


# ============================================================================== scenario 6, 9


async def test_scenario_6_and_9_hidden_hardware_is_invisible_and_unstartable(
    lba: _LbaWorld,
) -> None:
    """6: a teammate's turn and routes see no session and no run of the hidden lone part and
    cannot start it. 9: neither names the part, its session, its run or its finding."""
    bench, bob = lba.bench, lba.bench.bob
    session_id, finding = await _lba_lone_finding(lba)
    run_id = await bench.record(session_id, _lba_rows(25, position=5.0))
    sid = str(session_id)

    listed = await bench.call(LIST_SESSIONS, {}, user=bob)
    runs = await bench.call(LIST_RUNS, {}, user=bob)
    by_part = await bench.call(LIST_RUNS, {"subject_id": str(lba.lone)}, user=bob)
    opened = await bench.call(OPEN_RUN, {"run_id": run_id}, user=bob)
    started = await bench.call(START_SESSION, {"part_ids": [str(lba.lone)]}, user=bob)
    get = functools.partial(lba.client.get, headers=lba.bob)
    rest = {
        "sessions": await get(lba.url("sessions")),
        "detail": await get(lba.url("sessions", sid)),
        "checks": await get(lba.url("sessions", sid, "checks")),
        "runs": await get(lba.url("runs"), params={"subject": str(lba.lone)}),
    }
    tokens = [h["Authorization"].removeprefix("Bearer ") for h in (lba.bob, lba.alice)]
    sockets = [await _lba_socket(bench.app, bench.project, session_id, t) for t in tokens]
    findings = await get(f"/api/v1/projects/{bench.project}/findings")

    assert _lba_ok(listed) == {"sessions": [], "more": 0}
    assert len(_lba_rows_of(runs)) == len(_lba_rows_of(by_part)) == 1  # the head row alone
    assert (opened.error, started.error) == ("Run not found", "Part not found")
    assert [response.status_code for response in rest.values()] == [200, 404, 404, 200]
    assert rest["sessions"].json()["data"] == [] and rest["runs"].json()["data"]["runs"] == []
    assert sockets[0] == 4404 and sockets[1]["type"] == "telemetry"  # Alice still streams it
    said = " ".join(_lba_said(o) for o in (listed, runs, by_part, opened, started))
    said += " ".join(response.text for response in rest.values())
    for secret in (LONE_NAME, str(lba.lone), sid, run_id, str(finding.id)):
        assert secret not in said, secret
    # decision 17's accepted residual, not widened: the existing findings read still shows it
    assert findings.status_code == 200 and str(finding.id) in findings.text
    assert bench.manager.get(bench.project, session_id).status == "active"
    await bench.finish("6+9 hidden hardware", "teammate: no session, run, name or finding; 4404")


# ============================================================================== scenario 7


async def test_scenario_7_guide_refuses_start_stop_and_record(lba: _LbaWorld) -> None:
    bench = lba.bench
    session_id = await bench.start({"part_ids": [str(lba.lone)]})
    await bench.feed(session_id, LONE_REF, _lba_rows(1, position=5.0))
    sid = [str(session_id)]
    acts: list[_LbaItem] = [
        (START_SESSION, {"part_ids": [str(lba.lone)]}),
        (RECORD, {"action": "start", "session_ids": sid}),
        (STOP_SESSION, {"session_id": sid[0]}),
    ]

    guide = await bench.turn(bench.alice, [acts, ["ok"]], mode=ActionMode.GUIDE, force=False)
    unchanged = (len(bench.local.opened), dict(bench.captures.active))
    explain = await bench.turn(bench.alice, [acts[:2], ["ok"]], mode=ActionMode.DO, force=True)
    run_id = _lba_ok(explain[1])["run_id"]
    record_stop = await bench.call(RECORD, {"action": "stop", "run_id": run_id}, force=True)
    stop = await bench.call(STOP_SESSION, {"session_id": sid[0]}, force=True)

    assert [o.ok for o in guide] == [False] * 3, guide
    assert all("only explains" in str(o.error) for o in guide), [o.error for o in guide]
    assert unchanged == (1, {})
    assert _lba_ok(explain[0])["attached"] is True
    assert all(o.ok for o in (record_stop, stop)), (record_stop.error, stop.error)
    assert bench.manager.get(bench.project, session_id).status == "ended"
    assert await bench.cards() == []
    await bench.finish("7 guide refuses", "Guide: 3 refusals; explain turn (do, forced): 4 ok")


# ============================================================================== scenario 8


async def test_scenario_8_the_model_call_ledger(
    lba: _LbaWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1.7a: a run carries only the session's calls made while it recorded; P4-17: its stop's
    write-up adds one `summary` call and the narrate route's regenerate another. The writer's
    model is the scripted one from before the stop."""
    bench = lba.bench
    session_id, _ = await _lba_lone_finding(lba)
    after_flush = await bench.record(session_id, _lba_rows(25, position=5.0))
    flushed = bench.narrated(session_id)
    await bench.write_ups.settled(uuid.UUID(after_flush), 10)  # its write-up had no model

    args = {"action": "start", "session_ids": [str(session_id)]}
    during = str(_lba_ok(await bench.call(RECORD, args))["run_id"])
    await bench.feed(session_id, LONE_REF, _lba_rows(30, current=2.4))
    assert await bench.judge(session_id)  # narrated while the recording runs
    adapters = bench.summary_model.adapters()
    scripted = functools.partial(gateway.complete, adapters=adapters)
    monkeypatch.setattr(bench.write_ups, "complete", scripted)
    _lba_ok(await bench.call(RECORD, {"action": "stop", "run_id": during}))
    await bench.write_ups.settled(uuid.UUID(during), 10)
    narrated = await lba.client.post(lba.url("runs", during, "narrate"), headers=lba.alice)

    assert (flushed, bench.narrated(session_id)) == (1, 2)
    assert "narrator" not in (await _lba_run_attrs(lba, after_flush)).get("model_calls", {})
    assert narrated.status_code == 200, narrated.text
    assert narrated.json()["data"]["write_up"]["state"] == "written"
    assert (await _lba_run_attrs(lba, during))["model_calls"] == {"narrator": 1, "summary": 2}
    note = "session narrator 2; run 1 narrator + 2 summary (the stop's write-up, a regenerate)"
    await bench.finish("8 ledger", note)


# ============================================================================== scenario 10


async def test_scenario_10_a_sim_session_is_a_session_like_any_other(lba: _LbaWorld) -> None:
    bench = lba.bench
    async with bench.maker() as db:
        servo = await db.get(GraphEntity, lba.servo3)
        assert servo is not None
        servo.attrs = {**servo.attrs, "sim_aliases": [{"provider": "mujoco", "device_id": "j3"}]}
        await db.commit()
    source = {"provider": "mujoco", "options": {"scene_name": "arm"}}
    session_id = await bench.start({"source": source})
    stall = {"servo3.position": 10.0, "servo3.commanded_position": 40.0, "servo3.current": 2.4}
    await bench.feed(session_id, "j3", [stall] * 30)

    raised = await bench.judge(session_id)
    listed = _lba_ok(await bench.call(LIST_SESSIONS, {}))

    (row,) = listed["sessions"]
    assert row["mode"] == "sim" and row["subject"]["kind"] == "scene"
    assert [part["id"] for part in row["parts"]] == [str(lba.servo3)]
    assert row["counts"] == {"ingested": 30, "unresolved": 0}
    found = [await bench.finding(finding_id) for finding_id in raised]
    assert found and all(f.attrs["evidence"]["sim"] is True for f in found)
    assert {f.attrs["evidence"]["robot_id"] for f in found} == {str(lba.robot)}
    await bench.finish("10 sim session", f"scene row, 1 part, {len(found)} sim finding(s)")
