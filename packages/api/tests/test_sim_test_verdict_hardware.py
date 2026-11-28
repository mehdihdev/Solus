"""A saved test run on hardware (SOLUSDEV-330 P9H-02, spec 1.2 and 1.3): its shapes and verdict.

The mark and the result gain `where` (and the mark a `robot_id`, the result a `routine_end`);
every entry stored before P9H loads and dumps the same bytes. The verdict stays pure: it only
filters the window evaluator's findings and reads the routine's end as the judge gives it."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, get_args
from uuid import UUID

import pytest
from pydantic import ValidationError
from solus_api.hardware.routines import END_REASONS, MANIFEST_END_REASONS
from solus_api.livebench.sim_tests.sim_test_types import (
    END_REASON_PATTERN,
    HARDWARE_ARG_KEYS,
    HARDWARE_GRACE_SECONDS,
    HARDWARE_TARGET,
    RUN_GRACE_SECONDS,
    BenchTestSpec,
    JudgedResult,
    RunningMark,
    StoredBenchTest,
    hardware_args_digest,
)
from solus_api.livebench.sim_tests.sim_test_verdict import (
    ROUTINE_DONE,
    ROUTINE_NOT_STARTED,
    ROUTINE_UNLIMITED,
    JudgedRoutine,
    JudgeInput,
    SessionFinding,
    judge_test,
)

ARM = UUID(int=0xA1)  # driven: the sweep moves it
MOTOR = UUID(int=0xB2)  # watched only: named in a clause
STRANGER = UUID(int=0xC3)  # not a part of the test
ROBOT = UUID(int=0xB0B)
SESSION = UUID(int=0x5E55)
OTHER_SESSION = UUID(int=0x5E56)
ROUTINE_RUN = UUID(int=0x0404)
SIM_RUN = UUID(int=0x0202)
STARTER = UUID(int=0x0303)
FP = "a" * 64
OTHER_FP = "b" * 64
T0 = datetime(2001, 2, 3, 4, 5, 6, tzinfo=UTC)
NOW = T0 + timedelta(minutes=5)
AT = "2026-11-22T10:00:00Z"
CURRENT = "current_over_rating"
STALL = "tracking_error_stall"
TEMP = "temp_trend_to_limit"
NEW_REASONS = ("not_started", "routine_ended", "routine_limited", "not_in_graph")
JOINT_A = "0000000a-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
JOINT_B = "0000000b-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


# --- 1. the mark ------------------------------------------------------------------------------


def _tsvh_mark(**over: Any) -> dict[str, Any]:
    return {
        "session_id": str(SESSION),
        "run_id": None,
        "started_by": str(STARTER),
        "started_at": AT,
        "expires_at": "2026-11-22T10:05:05Z",
        "fingerprint": FP,
        "routed_digest": "c" * 64,
        "provider": HARDWARE_TARGET,
        "opened_session": False,
        "opened_recording": False,
        "scene_ref": None,
        "where": "hardware",
        "robot_id": str(ROBOT),
        **over,
    }


def _tsvh_sim_mark(**over: Any) -> dict[str, Any]:
    """A sim mark exactly as P9 stored it: neither `where` nor `robot_id`."""
    return {
        "session_id": str(SESSION),
        "run_id": str(SIM_RUN),
        "started_by": str(STARTER),
        "started_at": AT,
        "expires_at": "2026-11-22T10:02:10Z",
        "fingerprint": FP,
        "routed_digest": "c" * 64,
        "provider": "sim_one",
        "opened_session": True,
        "opened_recording": True,
        "scene_ref": "worlds/arm.sdf",
        **over,
    }


def _tsvh_refused(model: type[RunningMark] | type[JudgedResult], raw: Any) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(raw)


def test_a_hardware_mark_parses_and_dumps_its_two_keys() -> None:
    mark = RunningMark.model_validate(_tsvh_mark())

    assert (mark.where, mark.robot_id, mark.provider) == ("hardware", ROBOT, "hardware")
    dumped = mark.model_dump(mode="json")
    assert (dumped["where"], dumped["robot_id"]) == ("hardware", str(ROBOT))
    assert RunningMark.model_validate(json.loads(mark.model_dump_json())) == mark


@pytest.mark.parametrize(
    "breach",
    [
        {"robot_id": None},
        {"provider": "sim_one"},
        {"run_id": str(SIM_RUN)},
        {"opened_session": True},
        {"opened_recording": True},
        {"scene_ref": "worlds/arm.sdf"},
        {"where": "moon"},
    ],
    ids=["no_robot", "provider", "run_id", "opened_session", "opened_recording", "scene", "moon"],
)
def test_a_hardware_mark_refuses_each_breach(breach: dict[str, Any]) -> None:
    _tsvh_refused(RunningMark, _tsvh_mark(**breach))


def test_a_hardware_mark_without_its_robot_key_is_refused() -> None:
    raw = _tsvh_mark()
    del raw["robot_id"]
    _tsvh_refused(RunningMark, raw)


def test_a_sim_mark_refuses_a_robot_or_the_hardware_provider() -> None:
    _tsvh_refused(RunningMark, _tsvh_sim_mark(robot_id=str(ROBOT)))
    _tsvh_refused(RunningMark, _tsvh_sim_mark(where="sim", robot_id=str(ROBOT)))
    _tsvh_refused(RunningMark, _tsvh_sim_mark(provider=HARDWARE_TARGET))


def test_a_stored_sim_mark_without_the_keys_reads_as_sim_and_dumps_unchanged() -> None:
    mark = RunningMark.model_validate(_tsvh_sim_mark())

    assert (mark.where, mark.robot_id) == ("sim", None)
    assert mark.model_dump(mode="json") == _tsvh_sim_mark()
    assert RunningMark.model_validate(_tsvh_sim_mark(where="sim", robot_id=None)) == mark


def test_the_grace_of_a_hardware_mark_is_five_minutes_and_the_sim_one_unchanged() -> None:
    assert (HARDWARE_GRACE_SECONDS, RUN_GRACE_SECONDS) == (300, 120)
    assert HARDWARE_ARG_KEYS == ("routine", "duration_s", "sweep", "waypoints")
    assert END_REASON_PATTERN == r"^[a-z][a-z0-9_]{0,31}$"


# --- 2. the result ----------------------------------------------------------------------------


def _tsvh_result(**over: Any) -> dict[str, Any]:
    return {
        "verdict": "not_judged",
        "where": "hardware",
        "at": AT,
        "fingerprint": FP,
        "session_id": str(SESSION),
        "run_id": str(ROUTINE_RUN),
        "sim_run_id": None,
        "failing": [],
        "failing_count": 0,
        "reason": "routine_ended",
        "routine_end": "stopped",
        **over,
    }


def _tsvh_sim_result(**over: Any) -> dict[str, Any]:
    """A sim result exactly as P9 stored it: no `routine_end`."""
    return {
        "verdict": "passed",
        "where": "sim",
        "at": AT,
        "fingerprint": FP,
        "session_id": str(SESSION),
        "run_id": str(SIM_RUN),
        "sim_run_id": str(SIM_RUN),
        "failing": [],
        "failing_count": 0,
        "reason": None,
        **over,
    }


def test_a_hardware_result_with_its_end_parses_and_round_trips() -> None:
    result = JudgedResult.model_validate(_tsvh_result())

    assert (result.where, result.routine_end) == ("hardware", "stopped")
    assert result.model_dump(mode="json") == _tsvh_result()


@pytest.mark.parametrize("end", ["s" * 32, "done", "a1_b"])
def test_an_end_reason_takes_the_pattern(end: str) -> None:
    assert JudgedResult.model_validate(_tsvh_result(routine_end=end)).routine_end == end


@pytest.mark.parametrize("end", ["Stopped", "", "s" * 33, "1st", "a-b", 3])
def test_an_end_reason_outside_the_pattern_is_refused(end: Any) -> None:
    _tsvh_refused(JudgedResult, _tsvh_result(routine_end=end))


def test_a_sim_result_refuses_an_end_and_a_hardware_result_a_sim_run() -> None:
    _tsvh_refused(JudgedResult, _tsvh_sim_result(routine_end="done"))
    _tsvh_refused(JudgedResult, _tsvh_result(sim_run_id=str(SIM_RUN)))
    _tsvh_refused(JudgedResult, _tsvh_result(where="moon"))


@pytest.mark.parametrize("reason", NEW_REASONS)
def test_a_hardware_reason_on_a_sim_result_is_refused(reason: str) -> None:
    _tsvh_refused(JudgedResult, _tsvh_sim_result(verdict="not_judged", reason=reason))


@pytest.mark.parametrize("reason", NEW_REASONS)
def test_a_hardware_reason_parses_with_not_judged_only(reason: str) -> None:
    ids = {"session_id": None, "run_id": None, "routine_end": None}
    over = ids if reason == "not_in_graph" else {}
    assert JudgedResult.model_validate(_tsvh_result(reason=reason, **over)).reason == reason
    _tsvh_refused(JudgedResult, _tsvh_result(verdict="passed", reason=reason, **over))
    _tsvh_refused(JudgedResult, _tsvh_result(verdict="failed", reason=reason, **over))


@pytest.mark.parametrize("named", ["session_id", "run_id", "routine_end"])
def test_a_not_in_graph_result_names_no_session_run_or_end(named: str) -> None:
    ids = {"session_id": None, "run_id": None, "routine_end": None}
    kept = {"session_id": str(SESSION), "run_id": str(ROUTINE_RUN), "routine_end": "done"}
    _tsvh_refused(JudgedResult, _tsvh_result(reason="not_in_graph", **{**ids, named: kept[named]}))


def test_a_stored_result_without_its_end_reads_and_dumps_unchanged() -> None:
    result = JudgedResult.model_validate(_tsvh_sim_result())

    assert (result.where, result.routine_end) == ("sim", None)
    assert result.model_dump(mode="json") == _tsvh_sim_result()
    hardware = JudgedResult.model_validate(_tsvh_result(routine_end=None))
    assert "routine_end" not in hardware.model_dump(mode="json")


def _tsvh_old_payload() -> dict[str, Any]:
    sweep = {"part_id": str(ARM), "lower_rad": -1.0, "upper_rad": 1.0, "speed_rad_s": 0.5}
    spec = {
        "schema_version": 1,
        "part_ids": [str(ARM), str(MOTOR)],
        "routine": {"kind": "sweep", "duration_s": 5.0, "waypoints": None, "sweep": sweep},
        "pass_rule": [
            {"rule_ids": [CURRENT], "part_ids": [str(MOTOR)], "severity_at_least": "info"}
        ],
        "notes": "Watch the elbow.",
    }
    return {
        "schema_version": 1,
        "spec": spec,
        "fingerprint": FP,
        "last_result": _tsvh_sim_result(),
        "running": _tsvh_sim_mark(),
    }


def test_an_entry_stored_before_p9h_round_trips_to_the_same_bytes() -> None:
    old = _tsvh_old_payload()

    stored = StoredBenchTest.model_validate(json.loads(json.dumps(old)))

    assert stored.model_dump_json() == json.dumps(old, separators=(",", ":"))


# --- 3. the digest of the routine call --------------------------------------------------------


def _tsvh_sweep_call(**over: Any) -> dict[str, Any]:
    sweep = {"joint": JOINT_A, "lower": -10.0, "upper": 10.0, "speed": 5.0}
    return {"routine": "sweep", "duration_s": 3.0, "sweep": sweep, **over}


def _tsvh_trajectory_call(**over: Any) -> dict[str, Any]:
    first = [{"joint": JOINT_A, "position": 0.0}, {"joint": JOINT_B, "position": 1.5}]
    second = [{"joint": JOINT_A, "position": 4.0}, {"joint": JOINT_B, "position": -2.0}]
    waypoints = [{"t_s": 0.0, "positions": first}, {"t_s": 2.0, "positions": second}]
    return {"routine": "joint_trajectory", "duration_s": 2.0, "waypoints": waypoints, **over}


def test_the_digest_reads_an_int_as_a_float() -> None:
    assert hardware_args_digest(_tsvh_sweep_call(duration_s=3)) == hardware_args_digest(
        _tsvh_sweep_call()
    )
    whole = _tsvh_trajectory_call()
    whole["waypoints"][1]["positions"][0]["position"] = 4
    assert hardware_args_digest(whole) == hardware_args_digest(_tsvh_trajectory_call())


def test_the_digest_ignores_key_order_and_absent_null_keys() -> None:
    call = _tsvh_sweep_call()
    reordered = dict(reversed(list(call.items())))
    reordered["sweep"] = dict(reversed(list(call["sweep"].items())))

    assert hardware_args_digest(reordered) == hardware_args_digest(call)
    assert hardware_args_digest({**call, "waypoints": None}) == hardware_args_digest(call)


def test_the_digest_ignores_position_order_and_joint_case() -> None:
    call = _tsvh_trajectory_call()
    swapped = _tsvh_trajectory_call()
    swapped["waypoints"][0]["positions"].reverse()
    upper = _tsvh_sweep_call(sweep={**_tsvh_sweep_call()["sweep"], "joint": JOINT_A.upper()})

    assert hardware_args_digest(swapped) == hardware_args_digest(call)
    assert hardware_args_digest(upper) == hardware_args_digest(_tsvh_sweep_call())


def test_the_digest_follows_a_number_a_waypoint_and_the_routine_word() -> None:
    base = hardware_args_digest(_tsvh_trajectory_call())
    moved = _tsvh_trajectory_call()
    moved["waypoints"][1]["positions"][1]["position"] = -2.5
    dropped = _tsvh_trajectory_call()
    dropped["waypoints"].pop()

    assert hardware_args_digest(moved) != base
    assert hardware_args_digest(dropped) != base
    assert hardware_args_digest(_tsvh_trajectory_call(routine="sweep")) != base
    assert hardware_args_digest(_tsvh_trajectory_call(duration_s=2.5)) != base


@pytest.mark.parametrize(
    "extra",
    [
        {"robot_id": str(ROBOT)},
        {"shown": {"asked": {}}},
        {"from_sim_run": str(SIM_RUN)},
        {"joint": JOINT_A},
        {"by": 5.0},
        {"speed": 5.0},
    ],
    ids=["robot_id", "shown", "from_sim_run", "joint", "by", "speed"],
)
def test_the_digest_refuses_a_key_outside_the_routine_call(extra: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        hardware_args_digest(_tsvh_sweep_call(**extra))


def _tsvh_bad_calls() -> list[Any]:
    sweep = _tsvh_sweep_call()["sweep"]
    nameless = _tsvh_trajectory_call()
    del nameless["waypoints"][0]["positions"][0]["joint"]
    return [
        _tsvh_sweep_call(duration_s=True),
        _tsvh_sweep_call(duration_s=float("nan")),
        _tsvh_sweep_call(sweep={**sweep, "lower": False}),
        _tsvh_sweep_call(sweep={**sweep, "margin": 1.0}),
        _tsvh_sweep_call(sweep={**sweep, "joint": 7}),
        _tsvh_sweep_call(routine=None),
        _tsvh_sweep_call(sweep=[1, 2]),
        nameless,
        _tsvh_trajectory_call(waypoints={"t_s": 0.0}),
        _tsvh_trajectory_call(waypoints=[{"t_s": 0.0, "positions": [], "at": 1}]),
        _tsvh_trajectory_call(waypoints=[{"t_s": 0.0, "positions": {"a": 1.0}}]),
        [("routine", "sweep")],
    ]


@pytest.mark.parametrize("index", range(12))
def test_the_digest_refuses_what_is_not_the_routine_calls_shape(index: int) -> None:
    with pytest.raises(ValueError):
        hardware_args_digest(_tsvh_bad_calls()[index])


# --- 4. the constants, pinned against the registry and the planner -----------------------------


def test_the_constants_name_the_routine_tool_and_its_end_reasons() -> None:
    from livebench.hardware import motion_plan
    from solus_api.agent.tools import hardware_routine
    from solus_api.livebench.sim_tests.sim_test_types import _SttHwCall
    from solus_api.simulation.providers.external_providers import ROUTINE_TOOL

    assert tuple(_SttHwCall.model_fields) == HARDWARE_ARG_KEYS
    assert ROUTINE_TOOL.format(target=HARDWARE_TARGET) == "hardware.run_routine"
    assert ROUTINE_DONE in END_REASONS
    assert ROUTINE_NOT_STARTED == hardware_routine.NOT_STARTED
    assert ROUTINE_NOT_STARTED in MANIFEST_END_REASONS
    assert ROUTINE_UNLIMITED in get_args(motion_plan._Bound)


# --- 5. the verdict on hardware ---------------------------------------------------------------


def _tsvh_clause(
    rules: Sequence[str], parts: Sequence[UUID] = (), at_least: str = "warning"
) -> dict[str, Any]:
    return {"rule_ids": list(rules), "part_ids": list(parts), "severity_at_least": at_least}


def _tsvh_spec(*clauses: dict[str, Any]) -> BenchTestSpec:
    sweep = {"part_id": ARM, "lower_rad": -1.0, "upper_rad": 1.0, "speed_rad_s": 0.5}
    return BenchTestSpec.model_validate(
        {
            "part_ids": [ARM, MOTOR],
            "routine": {"kind": "sweep", "duration_s": 5.0, "waypoints": None, "sweep": sweep},
            "pass_rule": list(clauses) or [_tsvh_clause([CURRENT], [MOTOR])],
            "notes": None,
        }
    )


def _tsvh_running() -> RunningMark:
    return RunningMark.model_validate(
        _tsvh_mark(started_at=T0, expires_at=T0 + timedelta(minutes=6))
    )


def _tsvh_finding(n: int = 1, **changes: Any) -> SessionFinding:
    base = SessionFinding(
        finding_id=UUID(int=0xF000 + n),
        rule_ids=frozenset({CURRENT}),
        part_ids=frozenset({MOTOR}),
        severity="warning",
        source="observer",
        session_id=SESSION,
        last_seen=T0 + timedelta(seconds=10),
    )
    return dataclasses.replace(base, **changes)


_CHECKED: Mapping[UUID, frozenset[str]] = {
    ARM: frozenset({STALL}),
    MOTOR: frozenset({CURRENT, TEMP}),
}
DONE = JudgedRoutine(run_id=ROUTINE_RUN, end_reason="done")


def _tsvh_given(
    routine: JudgedRoutine | None = DONE, spec: BenchTestSpec | None = None, **changes: Any
) -> JudgeInput:
    base = JudgeInput(
        spec=spec or _tsvh_spec(),
        fingerprint=FP,
        running=_tsvh_running(),
        now=NOW,
        findings=(),
        checkable=_CHECKED,
        sim_run_id=None,
        other_routine=False,
        stored_fingerprint=FP,
        routine=routine,
    )
    return dataclasses.replace(base, **changes)


def _tsvh_with_run(result: JudgedResult, end: str | None) -> None:
    assert (result.where, result.sim_run_id) == ("hardware", None)
    assert (result.session_id, result.run_id, result.routine_end) == (SESSION, ROUTINE_RUN, end)


def _tsvh_without_ids(result: JudgedResult) -> None:
    assert (result.where, result.sim_run_id) == ("hardware", None)
    assert (result.session_id, result.run_id, result.routine_end) == (None, None, None)


def _tsvh_not_judged(result: JudgedResult, reason: str) -> None:
    assert (result.verdict, result.reason) == ("not_judged", reason)
    assert (result.failing, result.failing_count) == ([], 0)


_TSVH_EVERY_ROW: list[JudgedRoutine | None] = [
    None,
    JudgedRoutine(run_id=ROUTINE_RUN, end_reason="done", left_graph=True),
    JudgedRoutine(run_id=None, end_reason=None),
    JudgedRoutine(run_id=ROUTINE_RUN, end_reason="not_started"),
    JudgedRoutine(run_id=ROUTINE_RUN, end_reason="stopped"),
    JudgedRoutine(run_id=ROUTINE_RUN, end_reason="done", limited=True),
    DONE,
]


@pytest.mark.parametrize("index", range(len(_TSVH_EVERY_ROW)))
def test_a_changed_test_beats_every_row(index: int) -> None:
    given = _tsvh_given(
        _TSVH_EVERY_ROW[index], stored_fingerprint=OTHER_FP, findings=[_tsvh_finding()]
    )
    _tsvh_not_judged(judge_test(given), "test_changed")


def test_nobody_looked_for_the_routine_reads_not_finished_with_no_ids() -> None:
    result = judge_test(_tsvh_given(None, findings=[_tsvh_finding()], other_routine=True))

    _tsvh_not_judged(result, "not_finished")
    _tsvh_without_ids(result)


def test_hardware_that_left_the_graph_reads_not_in_graph_even_when_it_failed() -> None:
    left = JudgedRoutine(run_id=ROUTINE_RUN, end_reason="done", left_graph=True)

    result = judge_test(_tsvh_given(left, findings=[_tsvh_finding()]))

    _tsvh_not_judged(result, "not_in_graph")
    _tsvh_without_ids(result)
    JudgedResult.model_validate(result.model_dump(mode="json"))


@pytest.mark.parametrize(("other", "reason"), [(False, "not_started"), (True, "other_routine")])
def test_no_run_reads_not_started_or_another_routine(other: bool, reason: str) -> None:
    unrun = JudgedRoutine(run_id=None, end_reason=None)

    result = judge_test(_tsvh_given(unrun, findings=[_tsvh_finding()], other_routine=other))

    _tsvh_not_judged(result, reason)
    assert (result.session_id, result.run_id, result.routine_end) == (SESSION, None, None)


def test_a_run_that_did_not_start_ignores_a_failing_finding() -> None:
    unmoved = JudgedRoutine(run_id=ROUTINE_RUN, end_reason=ROUTINE_NOT_STARTED, limited=True)

    result = judge_test(_tsvh_given(unmoved, findings=[_tsvh_finding()]))

    _tsvh_not_judged(result, "not_started")
    _tsvh_with_run(result, "not_started")


@pytest.mark.parametrize(
    ("end", "limited"), [("done", False), ("stopped", False), ("done", True), (None, True)]
)
def test_a_failing_finding_fails_whatever_the_end_or_limit(end: str | None, limited: bool) -> None:
    routine = JudgedRoutine(run_id=ROUTINE_RUN, end_reason=end, limited=limited)

    result = judge_test(_tsvh_given(routine, findings=[_tsvh_finding(), _tsvh_finding(2)]))

    assert (result.verdict, result.reason, result.failing_count) == ("failed", None, 2)
    _tsvh_with_run(result, end)


@pytest.mark.parametrize("end", ["stopped", "finding", "timeout", "restart", "session_ended", None])
def test_a_routine_that_did_not_finish_reads_routine_ended(end: str | None) -> None:
    routine = JudgedRoutine(run_id=ROUTINE_RUN, end_reason=end)

    result = judge_test(_tsvh_given(routine, checkable={}))

    _tsvh_not_judged(result, "routine_ended")
    _tsvh_with_run(result, end)


def test_a_limited_routine_reads_routine_limited_before_the_checkability_rules() -> None:
    limited = JudgedRoutine(run_id=ROUTINE_RUN, end_reason="done", limited=True)

    result = judge_test(_tsvh_given(limited, checkable={}))

    _tsvh_not_judged(result, "routine_limited")
    _tsvh_with_run(result, "done")


def test_a_done_routine_with_nothing_checked_reads_no_part_checked() -> None:
    result = judge_test(_tsvh_given(checkable={STRANGER: frozenset({CURRENT})}))

    _tsvh_not_judged(result, "no_part_checked")
    _tsvh_with_run(result, "done")


def test_a_done_routine_with_a_clause_no_part_can_judge_reads_rules_not_checkable() -> None:
    result = judge_test(_tsvh_given(checkable={ARM: frozenset({STALL})}))

    _tsvh_not_judged(result, "rules_not_checkable")
    _tsvh_with_run(result, "done")


def test_a_done_unlimited_routine_with_every_clause_checkable_passes() -> None:
    result = judge_test(_tsvh_given(sim_run_id=SIM_RUN))

    assert (result.verdict, result.reason, result.failing) == ("passed", None, [])
    _tsvh_with_run(result, "done")
    assert JudgedResult.model_validate(json.loads(result.model_dump_json())) == result


# --- 6. the sim filter, unchanged ----------------------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"session_id": OTHER_SESSION},
        {"source": "sol_look"},
        {"last_seen": T0 - timedelta(seconds=1)},
        {"part_ids": frozenset({STRANGER})},
    ],
    ids=["other_session", "not_observer", "before_the_window", "outside_the_clause"],
)
def test_a_finding_outside_the_tests_window_never_fails_a_hardware_test(
    changes: dict[str, Any],
) -> None:
    result = judge_test(_tsvh_given(findings=[_tsvh_finding(**changes)]))

    assert result.verdict == "passed"
    _tsvh_with_run(result, "done")


def test_the_window_the_judge_passes_is_the_marks_start() -> None:
    late = _tsvh_running().model_copy(update={"started_at": T0 + timedelta(seconds=30)})

    result = judge_test(_tsvh_given(running=late, findings=[_tsvh_finding()]))

    assert result.verdict == "passed"


# --- the sim path stays as it was ----------------------------------------------------------------


def test_a_sim_input_of_nine_fields_has_no_routine_and_stores_no_end() -> None:
    sim_mark = RunningMark.model_validate(
        _tsvh_sim_mark(started_at=T0, expires_at=T0 + timedelta(minutes=3))
    )
    given = JudgeInput(_tsvh_spec(), FP, sim_mark, NOW, (), _CHECKED, SIM_RUN, False, FP)

    result = judge_test(dataclasses.replace(given, routine=JudgedRoutine(None, "stopped")))

    assert given.routine is None
    assert (result.verdict, result.where, result.routine_end) == ("passed", "sim", None)
    assert (result.run_id, result.sim_run_id) == (SIM_RUN, SIM_RUN)
    assert "routine_end" not in result.model_dump(mode="json")
