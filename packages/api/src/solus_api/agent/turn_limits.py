"""Hard server-owned ceilings, selected only from a validated action mode and routing tier."""

from dataclasses import KW_ONLY, dataclass, replace
from typing import Final

from solus_api.agent.modes import ActionMode
from solus_api.agent.prompt import TOOL_RESULT_CAP
from solus_api.orchestration import gateway
from solus_api.orchestration.enums import Complexity
from solus_api.orchestration.type_estimator import estimate_tokens

#: Guide's rounds and tool calls, readable without the orchestration config: the runner's
#: `MAX_MODEL_ROUNDS` and `MAX_TOOL_CALLS` are these.
GUIDE_MODEL_ROUNDS: Final = 5
GUIDE_TOOL_CALLS: Final = 8

#: What every round re-sends whatever the turns hold — the system prompt and the tool specs — for a
#: caller that has not measured it: the transport's mode-only `turn_limits(mode)` and tests. The
#: runner always measures its own turn's (`fixed_tokens=`), so its cap follows the tool inventory
#: it really sends and this default is never what a model turn is held to. It is the part as
#: re-measured (last: SOLUSDEV-319 and SOLUSDEV-322 merged) from packages/api with `uv run python`:
#: `build_sol_registry(async_sessionmaker(), project_id, user_id=…, team_id=…,
#: secret_store=InMemorySecretStore(), connectors=ConnectorRegistry(), systems=<a SolSystems>,
#: artifact_store, enqueue, presence_service, companion_deployment_service and scene_enqueue
#: bound)` for the in-process tools, then, as the runner counts them,
#: `estimate_tokens(system_prompt(SolMode.GUIDE, None, None, with_screenshot=True,
#: action_mode=ActionMode.DO, nonce=…))` plus
#: `estimate_tokens(tools_text(tool_specs(model_visible(registry.list()), nonce=…)))`, rounded up
#: to the next 1,000. Re-measured for SOLUSDEV-326 P7-T13 with `hardware_bus_writes` on too (the
#: four write cards, `hardware.calibration_file`; the step tool is never offered): 21,164, so
#: re-pinned 21,000 -> 22,000 (Q18). SOLUSDEV-326 P8-T10 added `hardware.run_routine` (the running
#: row is never offered): 21,584 with the opt-in on (20,442 off), under the pin, which stays.
#: SOLUSDEV-326 P9-T8 added `hardware.board_pin_map`, `hardware.check_firmware_against_board` and
#: `hardware.add_board`: 21,501 with the opt-in on (20,779 off), under the pin, which stays.
#: Before that, for SOLUSDEV-326 P6-T10 with `hardware_local` and
#: `graph_hub` bound and `hardware=True` (92 tools: the nine SSH host tools join the 83 of the
#: sandbox lane): 20,213 — 18,411 at P2-T5 (82 tools), 17,258 with the hub and no card tools;
#: 15,527 at P2-T4, which bound no hub. SOLUSDEV-330 adds the bench's deps to that measure
#: (`bench=BenchDeps(...)` with run captures, the artifact store and the hub, and
#: `bench=True, bench_sessions=True` on the prompt: the nine `bench.*` session, run and baseline
#: tools): 20,987 with 91 tools before main's SSH host tools were merged in, 22,985 with both
#: after that merge; 23,526 with the look scheduler bound too (`looks=`: `bench.look` and
#: `bench.watch`, P7); 23,783 with the recording job runner bound as well (`recordings=`:
#: `bench.map_channel`, and `bench.open_run`'s sentence on a recording, P6; 104 tools); 24,469
#: with `bench.save_test` (P9; 105 tools); 24,681 with `bench.run_test` and the reworded bench
#: tools (P9's review). With main's final hardware onboarding merged in (2026-11-23: the
#: servo-bus opt-in's write cards, `hardware.run_routine` and the board tools, measured with
#: `hardware_bus_writes` on AND the bench's deps bound): 25,840. That measure, like main's own
#: before it, bound no routine host, so `hardware.run_routine` (registered only where a watcher
#: runs) was never counted: with `routine_host=RoutineHost(...)` bound too it is 26,267, so
#: 27,000 (found by the review of the merge's seams). On the Onshape side, SOLUSDEV-330 added
#: `onshape.extrude_new` and `onshape.find_planar_faces` (22,272 measured, 23,000) and general
#: authoring (add_feature references, create_sketch, move_instance, four mate types: 25,778,
#: 27,000), measured without the bench. The merge of main (the bench) into the Onshape branch
#: (2026-12-03) puts both tool sets in one registry: 31,186 measured, so 27,000 -> 32,000.
#: Main had since grown to 32,538 (found by SOLUSDEV-341): 33,000.
#: `tests/test_sol_turn_limits.py` re-measures it and fails when the default no longer covers
#: the measurement or sits more than 2,000 tokens above it.
FIXED_PROMPT_TOKENS: Final = 33_000


@dataclass(frozen=True, slots=True)
class TurnLimits:
    """What one turn may spend. `max_input_tokens` caps each round's whole request, not the turn's
    sum; `max_model_calls` counts every gateway call carrying the turn's id (the rounds, the
    planner's tie-break, a screen read); the web caps are the research tool's (P1-T5).
    `cap_wait_seconds` is how long a round waits for the per-minute model-call cap."""

    model_rounds: int
    tool_calls: int
    timeout_seconds: float
    _: KW_ONLY
    max_input_tokens: int
    max_model_calls: int
    web_searches: int
    web_fetches: int
    cap_wait_seconds: int = gateway.SHORT_CAP_WAIT_SECONDS


#: Model rounds, tool calls, wall-clock seconds and model calls (the rounds plus room for the
#: planner's tie-break and a screen read), by action mode.
_MODE_CEILINGS: Final = {
    ActionMode.GUIDE: (GUIDE_MODEL_ROUNDS, GUIDE_TOOL_CALLS, 120.0, 6),
    ActionMode.DO: (16, 24, 300.0, 18),
}
#: SOLUSDEV-341 (ADR-048): the same four once a Build turn has edited a KiCad design. One small
#: board is about 40 writes with their reads, and its circuit is simulated after each.
_KICAD_DESIGN_CEILINGS: Final = (48, 80, 900.0, 50)
#: (searches, fetches) by tier. A trivial turn gets the standard pair; whether it may spend them
#: is the research gate's call (P1-T5: an explicit ask, `/web`, or an MPN-shaped missing term).
_WEB_CAPS: Final = {
    Complexity.TRIVIAL: (1, 2),
    Complexity.STANDARD: (1, 2),
    Complexity.HARD: (3, 4),
}


def turn_limits(
    mode: ActionMode, tier: Complexity | None = None, *, fixed_tokens: int | None = None
) -> TurnLimits:
    """The ceilings for `mode` at `tier`. No tier means the standard one: the transport, which
    reads only the timeout and the tool cap, asks before any tier is known.

    A round's request may reach the tier's context budget plus the fixed part of the request
    plus one default-size tool result (`TOOL_RESULT_CAP` characters) per tool call the mode
    allows. The fixed part — the system prompt and the tool specs — is `fixed_tokens` when the
    caller measured it (the runner always does, so a larger tool inventory raises its cap with
    it) and `FIXED_PROMPT_TOKENS` when not. The result term is NOT sized from the largest
    `result_cap` a tool may raise: a turn dominated by `read_code_file`, `read_document` or
    `rail_current` results fills the room faster, and for such a turn `input_tokens` is the
    ceiling that binds."""
    if not isinstance(mode, ActionMode):
        raise ValueError("A validated action mode is required")
    if tier is not None and not isinstance(tier, Complexity):
        raise ValueError("A routing tier is required")
    tier = tier or Complexity.STANDARD
    rounds, tools, seconds, model_calls = _MODE_CEILINGS[mode]
    searches, fetches = _WEB_CAPS[tier]
    config = gateway.default_orchestration_config()
    return TurnLimits(
        rounds,
        tools,
        seconds,
        max_input_tokens=config.context_budget.total_for(tier)
        + (FIXED_PROMPT_TOKENS if fixed_tokens is None else fixed_tokens)
        + tools * _one_result(),
        max_model_calls=model_calls,
        web_searches=searches,
        web_fetches=fetches,
    )


def _one_result() -> int:
    """The tokens of one default-size tool result."""
    config = gateway.default_orchestration_config().type_estimator
    return estimate_tokens("x" * TOOL_RESULT_CAP, config=config)


def kicad_design_limits(limits: TurnLimits, mode: ActionMode) -> TurnLimits:
    """`limits` for a Build turn that has edited a KiCad design; unchanged in Guide. The input cap
    grows by one default-size result per tool call gained, as `turn_limits` sizes it. The web caps
    and every credit and spending cap stay as they are."""
    if mode is not ActionMode.DO:
        return limits
    rounds, tools, seconds, model_calls = _KICAD_DESIGN_CEILINGS
    gained = max(tools - limits.tool_calls, 0)
    return replace(
        limits,
        model_rounds=rounds,
        tool_calls=tools,
        timeout_seconds=seconds,
        max_model_calls=model_calls,
        max_input_tokens=limits.max_input_tokens + gained * _one_result(),
        # A design's rounds are quick reads and writes, more than the cap allows a minute. The
        # cap stands; the turn waits its window out, inside its own clock (live 2026-12-23).
        cap_wait_seconds=gateway.default_orchestration_config().limits.frequency_window_seconds,
    )
