"""The verdict of a sim test (SOLUSDEV-330 P9, spec 1.5): pure, no I/O, first match wins.

It only FILTERS the findings the window evaluator raised in the test's own session (source
`observer`, that session, since the start); it adds no rule and no detector, and never reads a
run's capped finding list, so a 65th finding still fails a test. A run that judged nothing
never reads `passed`: `checkable` is given positively (the rules that apply to a checked part
and lack nothing; the empty set for a truncated check) and every clause must be checkable on
one of its parts. The runner gathers the input; `now` is given, the clock is never read."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal
from uuid import UUID

from solus_api.checkers.interface import Severity, severity_rank
from solus_api.livebench.sim_tests.sim_test_types import (
    MAX_FAILING_KEPT,
    BenchTestSpec,
    FailingFinding,
    JudgedResult,
    NotJudgedReason,
    PassClause,
    PassSeverity,
    RunningMark,
)

_STV_OBSERVER: Final = (
    "observer"  # the window evaluator's findings; a sol look or a checker's is not
)
_StvVerdict = Literal["passed", "failed", "not_judged"]
ROUTINE_DONE: Final = "done"  # = a member of hardware.routines.END_REASONS (a test pins it)
ROUTINE_NOT_STARTED: Final = "not_started"  # = hardware_routine.NOT_STARTED (a test pins it)
ROUTINE_UNLIMITED: Final = "request"  # a joint the planner did not limit (motion_plan's _Bound)


@dataclass(frozen=True)
class JudgedRoutine:
    """P9H: the test's routine as the judge read it, for a hardware mark only."""

    run_id: UUID | None  # the test's routine Run; None when none was filed for it
    end_reason: str | None  # its manifest.routine.end_reason when in MANIFEST_END_REASONS
    limited: bool = False  # the planner limited a joint (bound != ROUTINE_UNLIMITED), or unreadable
    left_graph: bool = False  # the robot or a part of the test is out of the graph at judge time


@dataclass(frozen=True)
class SessionFinding:
    """A finding of the session as the verdict reads it: its rule (and the folded `also`), its
    subjects, its severity, its source, the session it was raised in and when it was last seen."""

    finding_id: UUID
    rule_ids: frozenset[str]
    part_ids: frozenset[UUID]
    severity: PassSeverity
    source: str
    session_id: UUID | None
    last_seen: datetime


@dataclass(frozen=True)
class JudgeInput:
    """Everything the verdict reads. `checkable` holds, per CHECKED part, the rule ids that can
    judge it (empty for a truncated check); a part with no channel checked is not a key."""

    spec: BenchTestSpec
    fingerprint: str
    running: RunningMark
    now: datetime
    findings: Sequence[SessionFinding]
    checkable: Mapping[UUID, frozenset[str]]
    sim_run_id: UUID | None  # the sim Run whose routine digest is the routed one
    other_routine: bool  # a sim Run of the caller filed after the start, another routine
    stored_fingerprint: str  # the entry's fingerprint now
    routine: JudgedRoutine | None = None  # None: a sim mark, or a hardware one nobody looked for


def _stv_covered(spec: BenchTestSpec, clause: PassClause) -> frozenset[UUID]:
    """The parts a clause covers: its own, or every part of the test when it names none."""
    return frozenset(clause.part_ids or spec.part_ids)


def _stv_in_window(given: JudgeInput, finding: SessionFinding) -> bool:
    running = given.running
    return (
        finding.source == _STV_OBSERVER
        and finding.session_id == running.session_id
        and finding.last_seen >= running.started_at
    )


def _stv_matches(spec: BenchTestSpec, clause: PassClause, finding: SessionFinding) -> bool:
    floor = severity_rank(Severity(clause.severity_at_least))
    return (
        bool(finding.rule_ids & set(clause.rule_ids))
        and bool(finding.part_ids & _stv_covered(spec, clause))
        and severity_rank(Severity(finding.severity)) >= floor
    )


def _stv_row(spec: BenchTestSpec, finding: SessionFinding) -> FailingFinding | None:
    """The failing row of a counting finding (its first matching clause's rule, and the first
    test part it covers), or None when no clause counts it."""
    clause = next((c for c in spec.pass_rule if _stv_matches(spec, c, finding)), None)
    if clause is None:
        return None
    covered = finding.part_ids & _stv_covered(spec, clause)
    return FailingFinding(
        finding_id=finding.finding_id,
        rule_id=min(finding.rule_ids & set(clause.rule_ids)),
        part_id=next(part for part in spec.part_ids if part in covered),
        severity=finding.severity,
        at=finding.last_seen,
    )


def _stv_failing(given: JudgeInput) -> list[FailingFinding]:
    """Every counting finding's row, by `last_seen` then finding id."""
    rows = (_stv_row(given.spec, f) for f in given.findings if _stv_in_window(given, f))
    return sorted((row for row in rows if row is not None), key=lambda r: (r.at, r.finding_id))


def _stv_hardware(given: JudgeInput) -> bool:
    return given.running.where == "hardware"


def _stv_hardware_unrun(given: JudgeInput) -> NotJudgedReason | None:
    """P9H rules 2 to 5: nobody looked, the hardware left the graph, no Run, or nothing moved."""
    routine = given.routine
    if routine is None:
        return "not_finished"
    if routine.left_graph:
        return "not_in_graph"
    if routine.run_id is None:
        return "other_routine" if given.other_routine else "not_started"
    return "not_started" if routine.end_reason == ROUTINE_NOT_STARTED else None


def _stv_hardware_cut(given: JudgeInput) -> NotJudgedReason | None:
    """P9H rules 7 and 8, after the failing findings: the routine stopped early, or was limited."""
    routine = given.routine
    if not _stv_hardware(given) or routine is None:
        return None
    if routine.end_reason != ROUTINE_DONE:
        return "routine_ended"
    return "routine_limited" if routine.limited else None


def _stv_unrun_reason(given: JudgeInput) -> NotJudgedReason | None:
    """Rules 1 to 3: the test changed, or the routed routine has no sim Run (on hardware: P9H's
    rules 2 to 5)."""
    if given.stored_fingerprint != given.running.fingerprint:
        return "test_changed"
    if _stv_hardware(given):
        return _stv_hardware_unrun(given)
    if given.sim_run_id is None:
        return "other_routine" if given.other_routine else "not_finished"
    return None


def _stv_clause_checkable(given: JudgeInput, clause: PassClause) -> bool:
    rules = set(clause.rule_ids)
    covered = _stv_covered(given.spec, clause)
    return any(rules & given.checkable[part] for part in covered if part in given.checkable)


def _stv_unchecked_reason(given: JudgeInput) -> NotJudgedReason | None:
    """Rules 5 and 6: no part of the test checked, or a clause no checked part can judge."""
    if not set(given.checkable) & set(given.spec.part_ids):
        return "no_part_checked"
    if not all(_stv_clause_checkable(given, clause) for clause in given.spec.pass_rule):
        return "rules_not_checkable"
    return None


def _stv_result(
    given: JudgeInput,
    verdict: _StvVerdict,
    reason: NotJudgedReason | None = None,
    failing: Sequence[FailingFinding] = (),
) -> JudgedResult:
    session_id, run_id, sim_run_id, routine_end = _stv_ids(given)
    return JudgedResult(
        verdict=verdict,
        where=given.running.where,
        at=given.now,
        fingerprint=given.fingerprint,
        session_id=session_id,
        run_id=run_id,
        sim_run_id=sim_run_id,
        failing=list(failing[:MAX_FAILING_KEPT]),
        failing_count=len(failing),
        reason=reason,
        routine_end=routine_end,
    )


def _stv_ids(given: JudgeInput) -> tuple[UUID | None, UUID | None, UUID | None, str | None]:
    """Session, Run, sim Run and end. On hardware: the routine's Run and end, and none of them
    for a result written without looking at the graph (nobody looked, or it left the graph)."""
    running = given.running
    if not _stv_hardware(given):
        return running.session_id, running.run_id, given.sim_run_id, None
    routine = given.routine
    if routine is None or routine.left_graph:
        return None, None, None, None
    return running.session_id, routine.run_id, None, routine.end_reason


def judge_test(given: JudgeInput) -> JudgedResult:
    """The verdict of spec 1.5 (P9H 1.3 on hardware), first match wins. A raised finding is
    proof its rule ran on that part, so it fails the test before any checkability rule."""
    reason = _stv_unrun_reason(given)
    if reason is not None:
        return _stv_result(given, "not_judged", reason)
    failing = _stv_failing(given)
    if failing:
        return _stv_result(given, "failed", failing=failing)
    reason = _stv_hardware_cut(given) or _stv_unchecked_reason(given)
    if reason is not None:
        return _stv_result(given, "not_judged", reason)
    return _stv_result(given, "passed")
