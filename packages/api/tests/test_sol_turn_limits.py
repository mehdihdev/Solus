"""Server-owned action-mode ceilings and independent transport enforcement."""

from pathlib import Path
from typing import Any, cast

import pytest
from solus_api.agent.modes import ActionMode
from solus_api.agent.stream import AgentEventType
from solus_api.orchestration import gateway
from solus_api.orchestration.providers import ToolUse, Usage
from test_sol_reasoner import _ctx, _run


@pytest.mark.parametrize(
    "mode,expected",
    [
        # model_rounds, tool_calls, timeout_seconds, max_input_tokens (the standard tier's
        # 24,000-token context budget + 27,000 fixed prompt + 1,000 per allowed tool call),
        # max_model_calls, web_searches, web_fetches (SOLUSDEV-321 P1-T3; P5 fix 1, M3;
        # SOLUSDEV-322 P8-T4 and the P10 merge of main; SOLUSDEV-326 P2-T5's card tools and
        # P6's SSH host tools; SOLUSDEV-330 P1's nine bench tools: 23,000 with both merged; P7's
        # two look tools: 24,000; P9's save-test card: 25,000; main's final hardware onboarding
        # merged in (SOLUSDEV-326 P7-T13's servo-bus opt-in measured with the bench): 26,000;
        # with the routine host bound too, so `hardware.run_routine` counts: 27,000; the merge
        # of main into the Onshape branch, both tool sets together: 32,000;
        # re-measured by SOLUSDEV-341: 33,000).
        (ActionMode.GUIDE, (5, 8, 120, 65_000, 6, 1, 2, 5)),
        (ActionMode.DO, (16, 24, 300, 81_000, 18, 1, 2, 5)),
    ],
)
def test_server_owned_limits(mode: ActionMode, expected: tuple[int, ...]) -> None:
    from dataclasses import astuple

    from solus_api.agent.turn_limits import turn_limits

    assert astuple(turn_limits(mode)) == expected


def test_a_measured_fixed_part_replaces_the_default() -> None:
    """SOLUSDEV-321 P1-T3 F3: the runner measures the system prompt and tool specs it sends and
    passes them in, so the cap follows the real inventory; the default (14,000) is only for a
    caller that has not measured. Nothing but the input cap moves, and there is no floor."""
    from dataclasses import replace

    from solus_api.agent.turn_limits import turn_limits
    from solus_api.orchestration.enums import Complexity

    default = turn_limits(ActionMode.GUIDE, Complexity.STANDARD)
    assert default.max_input_tokens == 24_000 + 33_000 + 8 * 1_000
    big = turn_limits(ActionMode.GUIDE, Complexity.STANDARD, fixed_tokens=20_000)
    assert big.max_input_tokens == 24_000 + 20_000 + 8 * 1_000
    assert big == replace(default, max_input_tokens=big.max_input_tokens)
    none = turn_limits(ActionMode.GUIDE, Complexity.STANDARD, fixed_tokens=0)
    assert none.max_input_tokens == 24_000 + 8_000


def test_the_default_fixed_part_tracks_what_the_runner_measures(tmp_path: Path) -> None:
    """SOLUSDEV-321 P5 fix 1 (M3): the default fixed part is what a caller that has not measured
    is held to. Measured as the runner measures its own turn (`runtime.py`: the system prompt and
    the model-visible tool specs as text, both through the type estimator), over the fully bound
    registry `turn_limits.py` names, it must cover the measurement and stay within 2,000 tokens of
    it: a growing tool inventory cannot leave the default quietly stale."""
    import uuid

    from fixtures.fake_systems import FakeSolSystems
    from solus_api.agent import prompt
    from solus_api.agent.research import model_visible
    from solus_api.agent.runtime import build_sol_registry
    from solus_api.agent.tools.hardware_card_registry import RoutineHost
    from solus_api.agent.turn_limits import FIXED_PROMPT_TOKENS
    from solus_api.connectors.registry import ConnectorRegistry
    from solus_api.connectors.secrets import InMemorySecretStore
    from solus_api.graph.live import LiveHub
    from solus_api.livebench.bench_subject_types import BenchDeps
    from solus_api.models import SolMode
    from solus_api.orchestration import gateway
    from solus_api.orchestration.type_estimator import estimate_tokens
    from solus_api.storage import LocalArtifactStore
    from sqlalchemy.ext.asyncio import async_sessionmaker

    async def enqueue(*args: Any, **kwargs: Any) -> None:
        return None

    stand_in: Any = object()
    hub = LiveHub()
    artifacts = LocalArtifactStore(str(tmp_path))
    registry = build_sol_registry(
        async_sessionmaker(),
        uuid.uuid4(),
        user_id=uuid.uuid4(),
        team_id=uuid.uuid4(),
        secret_store=InMemorySecretStore(),
        connectors=ConnectorRegistry(),
        systems=FakeSolSystems(),
        artifact_store=artifacts,
        enqueue=enqueue,
        presence_service=object(),
        companion_deployment_service=object(),
        scene_enqueue=enqueue,
        # SOLUSDEV-326 P2-T4: a local API's hardware reads, and the note that names them; P2-T5:
        # with the app's hub, its card tools too.
        hardware_local=object(),
        graph_hub=hub,
        # SOLUSDEV-326 P7-T13: measured with the servo-bus opt-in on, so its descriptors count.
        hardware_bus_writes=True,
        # SOLUSDEV-326 P8: `hardware.run_routine` is bound only with a routine host (a local API
        # where a watcher runs, the configuration the bench runs in). Without it the measure
        # leaves that tool's schema out; building the tools calls nothing on the host.
        routine_host=RoutineHost(stand_in, stand_in, artifacts, 3600),
        # SOLUSDEV-330 P1: the bench's deps, so the nine bench tools and both bench notes count.
        # Building the tools calls nothing on the manager, the captures or the local runner.
        # SOLUSDEV-330 P7: with the look scheduler bound, `bench.look` and `bench.watch` count too
        # (building the tools calls nothing on it). P6: with the recording job runner bound,
        # `bench.map_channel` counts as well.
        bench=BenchDeps(
            local=object(),
            settings=None,
            manager=stand_in,
            captures=stand_in,
            artifacts=artifacts,
            hub=hub,
            looks=stand_in,
            recordings=stand_in,
        ),
    )
    nonce = prompt.new_nonce()
    system = prompt.system_prompt(
        SolMode.GUIDE,
        None,
        None,
        with_screenshot=True,
        action_mode=ActionMode.DO,
        nonce=nonce,
        hardware=True,
        bench=True,
        bench_sessions=True,
    )
    tools = prompt.tool_specs(model_visible(registry.list()), nonce=nonce)
    estimator = gateway.default_orchestration_config().type_estimator
    measured = estimate_tokens(system, config=estimator) + estimate_tokens(
        prompt.tools_text(tools), config=estimator
    )

    assert measured <= FIXED_PROMPT_TOKENS <= measured + 2_000


@pytest.mark.parametrize("value", ["do", "build", {"model_rounds": 999}, None])
def test_unvalidated_inputs_cannot_select_build_limits(value: Any) -> None:
    from solus_api.agent.turn_limits import turn_limits

    with pytest.raises(ValueError):
        turn_limits(value)


def test_request_cannot_supply_numeric_limits() -> None:
    from pydantic import ValidationError
    from solus_api.routers.sol import MessageCreate

    with pytest.raises(ValidationError):
        MessageCreate.model_validate({"content": "go", "action_mode": "do", "model_rounds": 999})


class _RepeatingModel:
    # `_run` types its model as the sibling file's `_ScriptedModel`; this fake is duck-typed,
    # so the tests below hold it as `Any`.
    def __init__(self, batch: int = 1) -> None:
        self.seen: list[Any] = []
        self.batch = batch

    async def stream(self, *args: Any, conversation: Any, **kwargs: Any) -> Any:
        self.seen.append(conversation)
        for index in range(self.batch):
            yield ToolUse(
                id=f"call_{len(self.seen)}_{index}", name="onshape__get_variables", args={"d": "x"}
            )
        yield Usage(tokens_in=5, tokens_out=2)


@pytest.mark.parametrize("consumer_close", [False, True])
async def test_cancellation_closes_runner_and_persists_completed_work(
    monkeypatch: Any, consumer_close: bool
) -> None:
    import asyncio
    import uuid
    from collections.abc import AsyncGenerator
    from types import SimpleNamespace

    from solus_api.agent.runtime import AgentRunContext, AgentRunner
    from solus_api.agent.stream import AgentEvent
    from solus_api.agent.tools.shapes import ToolCall, ToolResult
    from solus_api.routers.sol import _run_and_persist
    from sqlalchemy.ext.asyncio import async_sessionmaker

    persisted: list[Any] = []
    closed: list[bool] = []

    async def persist(**kwargs: Any) -> Any:
        persisted.append(kwargs)
        return uuid.uuid4()

    class Runner:
        async def run(self, ctx: Any) -> Any:
            try:
                yield AgentEvent.tool_call(ToolCall(tool="get_entity", args={}, call_id="done"))
                yield AgentEvent.tool_result(ToolResult.success("done", {"observed": True}))
                raise asyncio.CancelledError
            finally:
                closed.append(True)

    monkeypatch.setattr("solus_api.routers.sol._persist_turn", persist)
    stream = _run_and_persist(
        runner=cast(AgentRunner, Runner()),
        ctx=cast(AgentRunContext, SimpleNamespace(action_mode=ActionMode.DO)),
        sessionmaker=cast(async_sessionmaker[Any], None),
        conversation_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        team_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        sol_mode="guide",
        action_mode="do",
        parked=[],
    )
    if consumer_close:
        assert "tool_call" in await anext(stream)
        assert "tool_result" in await anext(stream)
        assert isinstance(stream, AsyncGenerator)
        await stream.aclose()
    else:
        with pytest.raises(asyncio.CancelledError):
            _ = [event async for event in stream]
    assert closed == [True]
    assert len(persisted) == 1
    assert len(persisted[0]["tool_turns"]) == 1
    assert persisted[0]["aborted"] == "cancelled"


async def test_stalled_runner_cleanup_is_bounded() -> None:
    import asyncio

    from solus_api.routers.sol import _close_runner

    async def stalled() -> Any:
        try:
            yield None
        finally:
            await asyncio.Event().wait()

    stream = stalled()
    await anext(stream)
    await asyncio.wait_for(_close_runner(stream), timeout=6)


async def test_timeout_does_not_wait_for_stalled_generator_finally() -> None:
    import asyncio

    from solus_api.routers.sol import _bounded_events

    release = asyncio.Event()

    async def stalled() -> Any:
        try:
            await asyncio.Event().wait()
            yield None
        finally:
            await release.wait()

    stream = _bounded_events(stalled(), lambda: 0.01)
    try:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(anext(stream), timeout=0.5)
    finally:
        release.set()


@pytest.mark.parametrize("mode,rounds", [(ActionMode.GUIDE, 5), (ActionMode.DO, 16)])
async def test_final_round_is_tool_free_and_rogue_requests_never_dispatch(
    engine: Any, mode: ActionMode, rounds: int
) -> None:
    model: Any = _RepeatingModel()
    events = await _run(model, await _ctx(engine, "Inspect this assembly", action_mode=mode))
    assert len(model.seen) == rounds
    # SOLUSDEV-321 P0-T4: the tools stay listed (a cache-stable request) and are
    # withheld through tool_choice.
    assert model.seen[-1].tool_choice == "none"
    assert model.seen[-1].tools == model.seen[0].tools
    assert sum(event.type is AgentEventType.TOOL_CALL for event in events) == rounds - 1


@pytest.mark.parametrize("mode,cap", [(ActionMode.GUIDE, 8), (ActionMode.DO, 24)])
async def test_batched_model_requests_cannot_exceed_tool_cap(
    engine: Any, mode: ActionMode, cap: int
) -> None:
    model: Any = _RepeatingModel(batch=30)
    events = await _run(model, await _ctx(engine, "Inspect this assembly", action_mode=mode))
    assert sum(event.type is AgentEventType.TOOL_CALL for event in events) == cap
    assert len(model.seen) == 2
    assert model.seen[-1].tool_choice == "none"
    # The results turn, then the closing synthesis turn.
    assert len(model.seen[-1].messages[-2].tool_results) == 30


# ── SOLUSDEV-341: a Build turn that edits a KiCad design gets longer limits ─────────────────


def test_a_kicad_design_turn_gets_its_own_ceilings_and_nothing_else_moves() -> None:
    from dataclasses import replace

    from solus_api.agent.turn_limits import kicad_design_limits, turn_limits

    normal = turn_limits(ActionMode.DO)
    raised = kicad_design_limits(normal, ActionMode.DO)
    assert (raised.model_rounds, raised.tool_calls, raised.timeout_seconds) == (48, 80, 900.0)
    assert raised.max_model_calls == 50
    assert normal.cap_wait_seconds == 5
    window = gateway.default_orchestration_config().limits.frequency_window_seconds
    assert raised.cap_wait_seconds == window
    assert raised.max_input_tokens == normal.max_input_tokens + (80 - 24) * 1_000
    assert kicad_design_limits(raised, ActionMode.DO) == raised
    assert (raised.web_searches, raised.web_fetches) == (normal.web_searches, normal.web_fetches)
    assert replace(raised, web_searches=0) != raised


def test_guide_never_gets_the_kicad_ceilings() -> None:
    from solus_api.agent.turn_limits import kicad_design_limits, turn_limits

    guide = turn_limits(ActionMode.GUIDE)
    assert kicad_design_limits(guide, ActionMode.GUIDE) == guide


def test_only_a_reviewed_kicad_write_counts_as_a_design_edit() -> None:
    from solus_api.bridge.allowlist import is_kicad_design_write

    assert is_kicad_design_write("kicad.add_symbol")
    assert is_kicad_design_write("kicad.add_tracks")
    for name in ("kicad.simulate_circuit", "kicad.run_drc", "freecad.build_design", "", "kicad."):
        assert not is_kicad_design_write(name)


class _KicadModel(_RepeatingModel):
    async def stream(self, *args: Any, conversation: Any, **kwargs: Any) -> Any:
        self.seen.append(conversation)
        yield ToolUse(id=f"call_{len(self.seen)}", name="kicad_add_symbol", args={})
        yield Usage(tokens_in=5, tokens_out=2)


@pytest.mark.parametrize("ran,rounds", [(True, 48), (False, 16)])
async def test_the_runner_goes_on_only_for_a_kicad_write_that_ran(
    engine: Any, monkeypatch: Any, ran: bool, rounds: int
) -> None:
    from dataclasses import replace

    from solus_api.agent.tools.shapes import ToolCall, ToolDescriptor, ToolResult

    waits: list[int] = []

    async def admit(*args: Any, wait_seconds: int, **kwargs: Any) -> None:
        """This model answers at once, faster than the per-minute cap allows."""
        waits.append(wait_seconds)

    monkeypatch.setattr("solus_api.orchestration.gateway.admit_frequency", admit)
    executed: set[str] = set()

    async def dispatch(call: ToolCall) -> ToolResult:
        if ran:
            executed.add(call.call_id)
        return ToolResult.success(call.call_id, {"done": ran})

    descriptor = ToolDescriptor(
        name="kicad.add_symbol",
        description="add",
        params={"type": "object"},
        returns={"type": "object"},
        requires_confirmation=True,
    )
    ctx = await _ctx(engine, "Build a board", action_mode=ActionMode.DO)
    ctx = replace(ctx, tools=(descriptor,), dispatch=dispatch, executed_build_calls=executed)
    model: Any = _KicadModel()
    await _run(model, ctx)
    assert len(model.seen) == rounds
    assert model.seen[-1].tool_choice == "none"
    # The person's own request is still refused at once; only the work it started waits.
    assert waits[0] == 5
    assert set(waits[1:]) == ({60} if ran else {5})


@pytest.mark.parametrize("ran", [True, False])
async def test_the_route_extends_its_clock_only_for_a_kicad_write_that_ran(
    monkeypatch: Any, ran: bool
) -> None:
    """The stream's own time and tool ceilings move with the runner's."""
    import uuid
    from types import SimpleNamespace

    from solus_api.agent.stream import AgentEvent
    from solus_api.agent.tools.shapes import ToolCall, ToolResult
    from solus_api.routers import sol

    persisted: list[Any] = []

    async def persist(**kwargs: Any) -> Any:
        persisted.append(kwargs)
        return uuid.uuid4()

    class Runner:
        async def run(self, ctx: Any) -> Any:
            for n in range(40):
                call = ToolCall(tool="kicad.add_symbol", args={}, call_id=f"c{n}")
                yield AgentEvent.tool_call(call)
                yield AgentEvent.tool_result(ToolResult.success(call.call_id, {}))

    monkeypatch.setattr(sol, "_persist_turn", persist)
    executed = {f"c{n}" for n in range(40)} if ran else set()
    stream = sol._run_and_persist(
        runner=cast(Any, Runner()),
        ctx=cast(Any, SimpleNamespace(action_mode=ActionMode.DO, executed_build_calls=executed)),
        sessionmaker=cast(Any, None),
        conversation_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        team_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        sol_mode="guide",
        action_mode="do",
        parked=[],
    )
    _ = [event async for event in stream]
    assert persisted[0]["aborted"] == (None if ran else "loop_limit")
    assert len(persisted[0]["tool_turns"]) == (40 if ran else 24)


async def test_an_allowance_raised_after_an_event_covers_the_next_one() -> None:
    import asyncio

    from solus_api.routers.sol import _bounded_events

    allowed = [0.05]

    async def events() -> Any:
        yield 1
        await asyncio.sleep(0.1)
        yield 2

    seen: list[Any] = []
    async for event in _bounded_events(events(), lambda: allowed[0]):
        seen.append(event)
        allowed[0] = 5.0
    assert seen == [1, 2]
