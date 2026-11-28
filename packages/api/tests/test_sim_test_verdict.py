"""The verdict of a sim test (SOLUSDEV-330 P9-05, spec 1.5): pure, first match wins.

`judge_test` only FILTERS the findings the window evaluator raised in the test's own session;
it reads no database, no run and no clock. Vacuous runs never pass."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from solus_api.livebench.sim_tests.sim_test_types import (
    MAX_FAILING_KEPT,
    BenchTestSpec,
    JudgedResult,
    RunningMark,
)
from solus_api.livebench.sim_tests.sim_test_verdict import (
    JudgeInput,
    SessionFinding,
    judge_test,
)

ARM = UUID(int=0xA1)  # driven: the sweep moves it
MOTOR = UUID(int=0xB2)  # watched only: named in a clause
STRANGER = UUID(int=0xC3)  # not a part of the test
SESSION = UUID(int=0x5E55)
OTHER_SESSION = UUID(int=0x5E56)
RUN = UUID(int=0x0101)
SIM_RUN = UUID(int=0x0202)
STARTER = UUID(int=0x0303)
FP = "a" * 64
OTHER_FP = "b" * 64
T0 = datetime(2001, 2, 3, 4, 5, 6, tzinfo=UTC)
NOW = T0 + timedelta(minutes=5)
CURRENT = "current_over_rating"
STALL = "tracking_error_stall"
TEMP = "temp_trend_to_limit"


def _tstv_clause(
    rules: Sequence[str], parts: Sequence[UUID] = (), at_least: str = "warning"
) -> dict[str, Any]:
    return {"rule_ids": list(rules), "part_ids": list(parts), "severity_at_least": at_least}


def _tstv_spec(*clauses: dict[str, Any]) -> BenchTestSpec:
    sweep = {"part_id": ARM, "lower_rad": -1.0, "upper_rad": 1.0, "speed_rad_s": 0.5}
    return BenchTestSpec.model_validate(
        {
            "part_ids": [ARM, MOTOR],
            "routine": {"kind": "sweep", "duration_s": 5.0, "waypoints": None, "sweep": sweep},
            "pass_rule": list(clauses) or [_tstv_clause([CURRENT], [MOTOR])],
            "notes": None,
        }
    )


def _tstv_running() -> RunningMark:
    return RunningMark(
        session_id=SESSION,
        run_id=RUN,
        started_by=STARTER,
        started_at=T0,
        expires_at=T0 + timedelta(minutes=3),
        fingerprint=FP,
        routed_digest="c" * 64,
        provider="sim_a",
        opened_session=True,
        opened_recording=True,
    )


def _tstv_finding(n: int = 1, **changes: Any) -> SessionFinding:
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


def _tstv_given(spec: BenchTestSpec | None = None, **changes: Any) -> JudgeInput:
    base = JudgeInput(
        spec=spec or _tstv_spec(),
        fingerprint=FP,
        running=_tstv_running(),
        now=NOW,
        findings=(),
        checkable=_CHECKED,
        sim_run_id=SIM_RUN,
        other_routine=False,
        stored_fingerprint=FP,
    )
    return dataclasses.replace(base, **changes)


def _tstv_not_judged(result: JudgedResult, reason: str) -> None:
    assert result.verdict == "not_judged"
    assert result.reason == reason
    assert result.failing == []
    assert result.failing_count == 0


# --- the rules, in order --------------------------------------------------------------------


def test_a_changed_test_wins_over_every_other_rule() -> None:
    given = _tstv_given(
        stored_fingerprint=OTHER_FP,
        sim_run_id=None,
        other_routine=True,
        findings=[_tstv_finding()],
        checkable={},
    )
    _tstv_not_judged(judge_test(given), "test_changed")


def test_another_routine_with_no_sim_run_is_not_judged() -> None:
    given = _tstv_given(sim_run_id=None, other_routine=True, findings=[_tstv_finding()])
    _tstv_not_judged(judge_test(given), "other_routine")


def test_no_sim_run_is_not_finished() -> None:
    given = _tstv_given(sim_run_id=None, findings=[_tstv_finding()])
    result = judge_test(given)
    _tstv_not_judged(result, "not_finished")
    assert result.sim_run_id is None


def test_another_routine_beside_the_routed_run_does_not_stop_the_judging() -> None:
    assert judge_test(_tstv_given(other_routine=True)).verdict == "passed"


def test_a_counting_finding_fails_even_when_another_clause_is_not_checkable() -> None:
    spec = _tstv_spec(_tstv_clause([CURRENT], [MOTOR]), _tstv_clause(["sensor_frozen"], [ARM]))
    result = judge_test(_tstv_given(spec, findings=[_tstv_finding()], checkable={}))
    assert result.verdict == "failed"
    assert result.reason is None
    assert result.failing_count == 1


def test_no_part_checked_is_not_judged() -> None:
    _tstv_not_judged(judge_test(_tstv_given(checkable={})), "no_part_checked")


def test_a_checked_part_outside_the_test_checks_nothing_of_it() -> None:
    given = _tstv_given(checkable={STRANGER: frozenset({CURRENT})})
    _tstv_not_judged(judge_test(given), "no_part_checked")


def test_one_clause_with_no_checkable_pair_is_not_judged_although_another_is() -> None:
    spec = _tstv_spec(_tstv_clause([CURRENT], [MOTOR]), _tstv_clause(["sensor_frozen"], [ARM]))
    _tstv_not_judged(judge_test(_tstv_given(spec)), "rules_not_checkable")


def test_every_clause_checkable_on_one_of_its_parts_is_judged() -> None:
    spec = _tstv_spec(_tstv_clause([CURRENT]), _tstv_clause([STALL, "sensor_frozen"], [ARM]))
    checkable = {ARM: frozenset({STALL}), MOTOR: frozenset({CURRENT})}
    result = judge_test(_tstv_given(spec, checkable=checkable))
    assert result.verdict == "passed"


# --- passed and failed ----------------------------------------------------------------------


def test_a_checked_run_with_no_finding_passes() -> None:
    result = judge_test(_tstv_given())
    assert result == JudgedResult(
        verdict="passed",
        where="sim",
        at=NOW,
        fingerprint=FP,
        session_id=SESSION,
        run_id=RUN,
        sim_run_id=SIM_RUN,
        failing=[],
        failing_count=0,
        reason=None,
    )


def test_a_matching_finding_fails_the_test() -> None:
    finding = _tstv_finding(severity="critical")
    result = judge_test(_tstv_given(findings=[finding]))
    assert result.verdict == "failed"
    assert result.reason is None
    assert result.failing_count == 1
    assert [row.model_dump() for row in result.failing] == [
        {
            "finding_id": finding.finding_id,
            "rule_id": CURRENT,
            "part_id": MOTOR,
            "severity": "critical",
            "at": finding.last_seen,
        }
    ]
    assert (result.session_id, result.run_id, result.sim_run_id) == (SESSION, RUN, SIM_RUN)
    assert (result.at, result.fingerprint, result.where) == (NOW, FP, "sim")


def test_a_finding_seen_exactly_at_the_start_counts() -> None:
    finding = _tstv_finding(last_seen=T0)
    assert judge_test(_tstv_given(findings=[finding])).verdict == "failed"


@pytest.mark.parametrize(
    "changes",
    [
        {"session_id": OTHER_SESSION},
        {"session_id": None},
        {"source": "sol"},
        {"source": "checker"},
        {"last_seen": T0 - timedelta(microseconds=1)},
        {"part_ids": frozenset({ARM})},
        {"part_ids": frozenset({STRANGER})},
        {"severity": "info"},
        {"rule_ids": frozenset({TEMP})},
    ],
    ids=[
        "another_session",
        "no_session",
        "a_sol_look",
        "a_checker",
        "before_the_start",
        "a_part_outside_the_clause",
        "not_a_part_of_the_test",
        "below_the_severity",
        "another_rule",
    ],
)
def test_a_finding_that_does_not_count_leaves_the_test_passed(changes: dict[str, Any]) -> None:
    result = judge_test(_tstv_given(findings=[_tstv_finding(**changes)]))
    assert result.verdict == "passed"
    assert result.failing_count == 0


def test_a_clause_severity_is_a_floor() -> None:
    spec = _tstv_spec(_tstv_clause([CURRENT], [MOTOR], at_least="critical"))
    warn = judge_test(_tstv_given(spec, findings=[_tstv_finding(severity="warning")]))
    crit = judge_test(_tstv_given(spec, findings=[_tstv_finding(severity="critical")]))
    assert (warn.verdict, crit.verdict) == ("passed", "failed")


def test_a_folded_rule_counts() -> None:
    finding = _tstv_finding(rule_ids=frozenset({STALL, CURRENT}))
    spec = _tstv_spec(_tstv_clause([CURRENT], [MOTOR]))
    result = judge_test(_tstv_given(spec, findings=[finding]))
    assert result.verdict == "failed"
    assert result.failing[0].rule_id == CURRENT


def test_an_empty_clause_part_list_covers_every_part_of_the_test() -> None:
    spec = _tstv_spec(_tstv_clause([STALL]))
    finding = _tstv_finding(rule_ids=frozenset({STALL}), part_ids=frozenset({ARM}))
    result = judge_test(_tstv_given(spec, findings=[finding]))
    assert result.verdict == "failed"
    assert result.failing[0].part_id == ARM


def test_a_failing_row_names_the_first_test_part_the_finding_covers() -> None:
    spec = _tstv_spec(_tstv_clause([CURRENT]))
    finding = _tstv_finding(part_ids=frozenset({MOTOR, ARM, STRANGER}))
    result = judge_test(_tstv_given(spec, findings=[finding]))
    assert result.failing[0].part_id == ARM


# --- vacuous runs never pass ----------------------------------------------------------------


def test_a_rule_set_aside_on_a_position_only_part_is_not_checkable() -> None:
    # The part streams only a position channel: the current rule cannot apply, so its
    # PartCheck lists nothing for it and the runner gives it an EMPTY checkable set.
    spec = _tstv_spec(_tstv_clause([CURRENT], [MOTOR]))
    checkable = {ARM: frozenset({STALL}), MOTOR: frozenset[str]()}
    _tstv_not_judged(judge_test(_tstv_given(spec, checkable=checkable)), "rules_not_checkable")


def test_a_truncated_check_checks_nothing() -> None:
    spec = _tstv_spec(_tstv_clause([STALL]))
    _tstv_not_judged(
        judge_test(_tstv_given(spec, checkable={ARM: frozenset()})), "rules_not_checkable"
    )


def test_a_part_absent_from_checkable_is_not_checked() -> None:
    spec = _tstv_spec(_tstv_clause([CURRENT], [MOTOR]))
    checkable = {ARM: frozenset({CURRENT, STALL})}
    _tstv_not_judged(judge_test(_tstv_given(spec, checkable=checkable)), "rules_not_checkable")


def test_a_watched_only_part_is_judged_like_a_driven_one() -> None:
    spec = _tstv_spec(_tstv_clause([CURRENT], [MOTOR]))
    checkable = {MOTOR: frozenset({CURRENT})}
    passed = judge_test(_tstv_given(spec, checkable=checkable))
    failed = judge_test(_tstv_given(spec, checkable=checkable, findings=[_tstv_finding()]))
    assert (passed.verdict, failed.verdict) == ("passed", "failed")


# --- the failing list -----------------------------------------------------------------------


def test_sixty_five_findings_keep_eight_rows_and_the_whole_count() -> None:
    findings = [_tstv_finding(n, last_seen=T0 + timedelta(seconds=n)) for n in range(1, 66)]
    result = judge_test(_tstv_given(findings=findings))
    assert result.verdict == "failed"
    assert len(result.failing) == MAX_FAILING_KEPT == 8
    assert result.failing_count == 65
    assert [row.finding_id for row in result.failing] == [UUID(int=0xF000 + n) for n in range(1, 9)]


def test_failing_rows_are_sorted_by_last_seen_then_id() -> None:
    late = _tstv_finding(1, last_seen=T0 + timedelta(seconds=30))
    tie_high = _tstv_finding(9, last_seen=T0 + timedelta(seconds=20))
    tie_low = _tstv_finding(3, last_seen=T0 + timedelta(seconds=20))
    early = _tstv_finding(7, last_seen=T0 + timedelta(seconds=5))
    result = judge_test(_tstv_given(findings=[late, tie_high, early, tie_low]))
    expected = [early, tie_low, tie_high, late]
    assert [row.finding_id for row in result.failing] == [f.finding_id for f in expected]
    assert [row.at for row in result.failing] == [f.last_seen for f in expected]


def test_only_counting_findings_are_counted() -> None:
    findings = [_tstv_finding(1), _tstv_finding(2, source="sol"), _tstv_finding(3)]
    result = judge_test(_tstv_given(findings=findings))
    assert result.failing_count == 2
    assert [row.finding_id for row in result.failing] == [UUID(int=0xF001), UUID(int=0xF003)]


# --- purity ---------------------------------------------------------------------------------


def test_the_verdict_is_pure_and_reads_no_clock() -> None:
    given = _tstv_given(findings=[_tstv_finding(1), _tstv_finding(2)])
    first, second = judge_test(given), judge_test(given)
    assert first == second
    assert first.at == NOW  # a moment of 2001: the given `now`, never the clock
    assert given == _tstv_given(findings=[_tstv_finding(1), _tstv_finding(2)])


def test_the_input_is_frozen() -> None:
    given = _tstv_given()
    with pytest.raises(dataclasses.FrozenInstanceError):
        given.now = T0  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        _tstv_finding().source = "sol"  # type: ignore[misc]
