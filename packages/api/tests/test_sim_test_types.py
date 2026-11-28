"""SOLUSDEV-330 P9-03: the shapes of a test of the Simulation node (`livebench/sim_tests/
sim_test_types.py`, spec 1.3). A test is data only: every model refuses an extra key, a wrong
type and each bound by one past it; a pass rule names rule ids, part ids and a severity and
nothing else. The routed-call digest is checked against what the sim branch really files (the
routine tool's own model, dumped, minus the hook's non-inputs). No database is asked for.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, get_args

import pytest
from pydantic import BaseModel, ValidationError
from solus_api.agent.tools.gazebo_models import RunRoutine
from solus_api.checkers.interface import Severity
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.sim_runs import _NOT_INPUTS
from solus_api.livebench.sim_tests.sim_test_types import (
    MAX_CLAUSE_RULES,
    MAX_FAILING_KEPT,
    MAX_PASS_CLAUSES,
    MAX_TEST_PARTS,
    MAX_WAYPOINTS,
    ROUTINE_KEYS,
    TEST_NAME_MAX_CHARS,
    TEST_NOTES_MAX_CHARS,
    TEST_PAYLOAD_MAX_BYTES,
    BenchTestSpec,
    FailingFinding,
    JudgedResult,
    PartTarget,
    PassClause,
    PassSeverity,
    RunningMark,
    SimRoutine,
    SimSweep,
    SimWaypoint,
    StoredBenchTest,
    bench_test_fingerprint,
    driven_parts,
    fresh_test,
    is_running,
    known_rule_ids,
    merged_test,
    payload_bytes,
    routed_digest,
    unknown_rules,
)

logger = logging.getLogger(__name__)

_TSTT_PARTS = [str(uuid.UUID(int=n)) for n in range(1, 40)]
PART_A, PART_B, PART_C = _TSTT_PARTS[0], _TSTT_PARTS[1], _TSTT_PARTS[2]
SESSION_ID = str(uuid.uuid4())
USER_ID = str(uuid.uuid4())
HEX = "a" * 64
AT = "2026-11-22T10:00:00Z"
RULE = "current_over_rating"


def _tstt_trajectory(**over: Any) -> dict[str, Any]:
    return {
        "kind": "joint_trajectory",
        "duration_s": 10.0,
        "waypoints": [
            {"t_s": 0.0, "targets": [{"part_id": PART_A, "rad": 0.0}]},
            {"t_s": 5.0, "targets": [{"part_id": PART_A, "rad": 1.2}]},
        ],
        "sweep": None,
        **over,
    }


def _tstt_sweep_routine(**over: Any) -> dict[str, Any]:
    sweep = {"part_id": PART_A, "lower_rad": -1.0, "upper_rad": 1.0, "speed_rad_s": 0.5}
    return {"kind": "sweep", "duration_s": 10.0, "waypoints": None, "sweep": sweep, **over}


def _tstt_spec(**over: Any) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "part_ids": [PART_A, PART_B],
        "routine": _tstt_trajectory(),
        "pass_rule": [{"rule_ids": [RULE], "part_ids": [PART_B], "severity_at_least": "warning"}],
        "notes": "Watch the elbow.\nAnd the motor.",
        **over,
    }


def _tstt_failing(**over: Any) -> dict[str, Any]:
    row = {"finding_id": str(uuid.uuid4()), "rule_id": RULE, "part_id": PART_B}
    return {**row, "severity": "critical", "at": AT, **over}


def _tstt_result(**over: Any) -> dict[str, Any]:
    return {
        "verdict": "passed",
        "where": "sim",
        "at": AT,
        "fingerprint": HEX,
        "session_id": SESSION_ID,
        "run_id": None,
        "sim_run_id": None,
        "failing": [],
        "failing_count": 0,
        "reason": None,
        **over,
    }


def _tstt_mark(**over: Any) -> dict[str, Any]:
    return {
        "session_id": SESSION_ID,
        "run_id": None,
        "started_by": USER_ID,
        "started_at": AT,
        "expires_at": "2026-11-22T10:02:10Z",
        "fingerprint": HEX,
        "routed_digest": "b" * 64,
        "provider": "sim_one",
        "opened_session": True,
        "opened_recording": False,
        **over,
    }


def _tstt_stored(**over: Any) -> dict[str, Any]:
    spec = _tstt_spec()
    fingerprint = bench_test_fingerprint(BenchTestSpec.model_validate(spec))
    return {
        "schema_version": 1,
        "spec": spec,
        "fingerprint": fingerprint,
        "last_result": None,
        "running": None,
        **over,
    }


_TSTT_VALID: list[tuple[type[BaseModel], dict[str, Any]]] = [
    (PartTarget, {"part_id": PART_A, "rad": 0.5}),
    (SimWaypoint, {"t_s": 0.0, "targets": [{"part_id": PART_A, "rad": 0.5}]}),
    (SimSweep, _tstt_sweep_routine()["sweep"]),
    (SimRoutine, _tstt_trajectory()),
    (PassClause, {"rule_ids": [RULE], "part_ids": [], "severity_at_least": "info"}),
    (BenchTestSpec, _tstt_spec()),
    (FailingFinding, _tstt_failing()),
    (JudgedResult, _tstt_result()),
    (RunningMark, _tstt_mark()),
    (StoredBenchTest, _tstt_stored()),
]


def _tstt_refused(model: type[BaseModel], raw: Any) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(raw)


@pytest.mark.parametrize(("model", "raw"), _TSTT_VALID, ids=lambda v: getattr(v, "__name__", ""))
def test_every_model_takes_its_valid_shape_and_refuses_an_extra_key(
    model: type[BaseModel], raw: dict[str, Any]
) -> None:
    model.model_validate(raw)

    _tstt_refused(model, {**raw, "extra": 1})


@pytest.mark.parametrize("value", ["1", True, None, [1.0]])
def test_a_float_takes_a_number_only(value: Any) -> None:
    _tstt_refused(PartTarget, {"part_id": PART_A, "rad": value})
    _tstt_refused(SimRoutine, _tstt_trajectory(duration_s=value))


def test_an_int_is_a_float() -> None:
    assert PartTarget.model_validate({"part_id": PART_A, "rad": 1}).rad == 1.0


@pytest.mark.parametrize("value", [1, "true", 0])
def test_a_bool_is_a_bool_only(value: Any) -> None:
    _tstt_refused(RunningMark, _tstt_mark(opened_session=value))
    _tstt_refused(RunningMark, _tstt_mark(opened_recording=value))


def test_a_mark_names_the_routed_scene_or_none_within_the_ledgers_bound() -> None:
    """P9 review finding 4: the routed world's scene reference (optional; a mark stored before
    it existed still parses), at most 512 characters like the simulator ledger's."""
    assert RunningMark.model_validate(_tstt_mark()).scene_ref is None
    kept = RunningMark.model_validate(_tstt_mark(scene_ref="w" * 512))
    assert kept.scene_ref == "w" * 512
    _tstt_refused(RunningMark, _tstt_mark(scene_ref="w" * 513))
    _tstt_refused(RunningMark, _tstt_mark(scene_ref=7))


@pytest.mark.parametrize("value", ["3", 3.0, True, -1])
def test_failing_count_is_an_int_of_zero_or_more(value: Any) -> None:
    _tstt_refused(JudgedResult, _tstt_result(failing_count=value))


@pytest.mark.parametrize("value", ["1", 1, f"{{{PART_A}}}", PART_A.replace("-", ""), "x" * 36])
def test_a_uuid_is_a_uuid_or_its_canonical_text(value: Any) -> None:
    _tstt_refused(PartTarget, {"part_id": value, "rad": 0.0})
    _tstt_refused(RunningMark, _tstt_mark(session_id=value))
    _tstt_refused(FailingFinding, _tstt_failing(finding_id=value))


def test_a_uuid_takes_a_uuid_object() -> None:
    target = PartTarget.model_validate({"part_id": uuid.UUID(PART_A), "rad": 0.0})

    assert target.part_id == uuid.UUID(PART_A)


@pytest.mark.parametrize("value", ["1", True, 1.0, 2, None])
def test_schema_version_is_exactly_the_integer_one(value: Any) -> None:
    _tstt_refused(BenchTestSpec, _tstt_spec(schema_version=value))
    _tstt_refused(StoredBenchTest, _tstt_stored(schema_version=value))


def test_the_bounds_match_the_routine_tool() -> None:
    assert (MAX_TEST_PARTS, MAX_WAYPOINTS, MAX_PASS_CLAUSES) == (16, 16, 8)
    assert (TEST_NAME_MAX_CHARS, TEST_NOTES_MAX_CHARS, MAX_FAILING_KEPT) == (120, 1000, 8)
    assert TEST_PAYLOAD_MAX_BYTES == 48 * 1024


def _tstt_waypoints(count: int, part: str = PART_A) -> list[dict[str, Any]]:
    return [{"t_s": float(n), "targets": [{"part_id": part, "rad": 0.1}]} for n in range(count)]


_TSTT_ROUTINES_PAST_A_BOUND = [
    ("17 waypoints", _tstt_trajectory(duration_s=60.0, waypoints=_tstt_waypoints(17))),
    ("duration 0.9", _tstt_trajectory(duration_s=0.9, waypoints=_tstt_waypoints(1))),
    ("duration 60.1", _tstt_trajectory(duration_s=60.1)),
    ("duration NaN", _tstt_trajectory(duration_s=float("nan"))),
    ("duration inf", _tstt_trajectory(duration_s=float("inf"))),
    ("a waypoint at -0.1", _tstt_trajectory(waypoints=[{**_tstt_waypoints(1)[0], "t_s": -0.1}])),
    (
        "not increasing",
        _tstt_trajectory(waypoints=[_tstt_waypoints(2)[1], {**_tstt_waypoints(2)[1]}]),
    ),
    (
        "decreasing",
        _tstt_trajectory(waypoints=[_tstt_waypoints(2)[1], _tstt_waypoints(2)[0]]),
    ),
    ("after duration", _tstt_trajectory(duration_s=1.0, waypoints=_tstt_waypoints(3))),
    (
        "a speed of 0",
        _tstt_sweep_routine(sweep={**_tstt_sweep_routine()["sweep"], "speed_rad_s": 0}),
    ),
    (
        "a speed of 1000.1",
        _tstt_sweep_routine(sweep={**_tstt_sweep_routine()["sweep"], "speed_rad_s": 1000.1}),
    ),
    (
        "lower == upper",
        _tstt_sweep_routine(sweep={**_tstt_sweep_routine()["sweep"], "lower_rad": 1.0}),
    ),
    (
        "lower > upper",
        _tstt_sweep_routine(sweep={**_tstt_sweep_routine()["sweep"], "lower_rad": 2.0}),
    ),
    (
        "upper 1000.1",
        _tstt_sweep_routine(sweep={**_tstt_sweep_routine()["sweep"], "upper_rad": 1000.1}),
    ),
    ("trajectory with a sweep", _tstt_trajectory(sweep=_tstt_sweep_routine()["sweep"])),
    ("sweep with waypoints", _tstt_sweep_routine(waypoints=_tstt_waypoints(1))),
    ("sweep with neither", _tstt_sweep_routine(sweep=None)),
    ("trajectory with neither", _tstt_trajectory(waypoints=None)),
    ("trajectory with no waypoint", _tstt_trajectory(waypoints=[])),
    ("another kind", _tstt_trajectory(kind="spin")),
]


@pytest.mark.parametrize(
    "routine",
    [r for _, r in _TSTT_ROUTINES_PAST_A_BOUND],
    ids=[n for n, _ in _TSTT_ROUTINES_PAST_A_BOUND],
)
def test_a_routine_past_a_bound_is_refused(routine: dict[str, Any]) -> None:
    _tstt_refused(SimRoutine, routine)


def test_a_routine_at_its_bounds_is_taken() -> None:
    waypoints = [
        {"t_s": float(n) * 4, "targets": [{"part_id": PART_A, "rad": -1000}]} for n in range(16)
    ]

    SimRoutine.model_validate(_tstt_trajectory(duration_s=60, waypoints=waypoints))
    SimRoutine.model_validate(_tstt_trajectory(duration_s=1, waypoints=_tstt_waypoints(2)))
    sweep = {"part_id": PART_A, "lower_rad": -1000, "upper_rad": 1000, "speed_rad_s": 1000}
    SimRoutine.model_validate(_tstt_sweep_routine(sweep=sweep))


@pytest.mark.parametrize("rad", [1000.1, -1000.1, float("nan"), float("inf"), float("-inf")])
def test_a_target_past_1000_rad_or_not_finite_is_refused(rad: float) -> None:
    _tstt_refused(PartTarget, {"part_id": PART_A, "rad": rad})


def test_a_waypoint_takes_16_unique_targets_and_refuses_17_or_a_duplicate() -> None:
    targets = [{"part_id": p, "rad": 0.0} for p in _TSTT_PARTS[:17]]

    SimWaypoint.model_validate({"t_s": 0.0, "targets": targets[:16]})
    _tstt_refused(SimWaypoint, {"t_s": 0.0, "targets": targets})
    _tstt_refused(SimWaypoint, {"t_s": 0.0, "targets": [targets[0], targets[0]]})
    _tstt_refused(SimWaypoint, {"t_s": 0.0, "targets": []})


def test_a_spec_takes_16_unique_parts_and_refuses_17_none_or_a_duplicate() -> None:
    BenchTestSpec.model_validate(_tstt_spec(part_ids=_TSTT_PARTS[:16]))

    _tstt_refused(BenchTestSpec, _tstt_spec(part_ids=_TSTT_PARTS[:17]))
    _tstt_refused(BenchTestSpec, _tstt_spec(part_ids=[PART_A, PART_B, PART_A]))
    _tstt_refused(BenchTestSpec, _tstt_spec(part_ids=[]))


def test_a_spec_takes_8_clauses_and_refuses_9_or_none() -> None:
    clause = {"rule_ids": [RULE], "part_ids": [], "severity_at_least": "warning"}

    BenchTestSpec.model_validate(_tstt_spec(pass_rule=[clause] * 8))
    _tstt_refused(BenchTestSpec, _tstt_spec(pass_rule=[clause] * 9))
    _tstt_refused(BenchTestSpec, _tstt_spec(pass_rule=[]))


def test_a_note_takes_1000_characters_and_newlines_and_refuses_1001_or_a_control() -> None:
    BenchTestSpec.model_validate(_tstt_spec(notes="n" * 1000))
    BenchTestSpec.model_validate(_tstt_spec(notes=None))

    _tstt_refused(BenchTestSpec, _tstt_spec(notes="n" * 1001))
    _tstt_refused(BenchTestSpec, _tstt_spec(notes="a\x00b"))
    _tstt_refused(BenchTestSpec, _tstt_spec(notes="a\x1b[31mb"))
    _tstt_refused(BenchTestSpec, _tstt_spec(notes=12))


def test_a_routine_or_clause_naming_a_part_outside_the_test_is_refused() -> None:
    outside_waypoint = _tstt_trajectory(waypoints=_tstt_waypoints(1, part=PART_C))
    outside_sweep = _tstt_sweep_routine(sweep={**_tstt_sweep_routine()["sweep"], "part_id": PART_C})
    outside_clause = [{"rule_ids": [RULE], "part_ids": [PART_C], "severity_at_least": "info"}]

    _tstt_refused(BenchTestSpec, _tstt_spec(routine=outside_waypoint))
    _tstt_refused(BenchTestSpec, _tstt_spec(routine=outside_sweep))
    _tstt_refused(BenchTestSpec, _tstt_spec(pass_rule=outside_clause))


def test_a_clause_takes_18_rule_ids_and_16_parts_and_refuses_one_more() -> None:
    rules = [f"rule_{n:02d}" for n in range(19)]
    parts = [str(uuid.uuid4()) for _ in range(17)]

    PassClause.model_validate({"rule_ids": rules[:18], "part_ids": parts[:16]})
    _tstt_refused(PassClause, {"rule_ids": rules, "part_ids": []})
    _tstt_refused(PassClause, {"rule_ids": [RULE], "part_ids": parts})
    _tstt_refused(PassClause, {"rule_ids": [], "part_ids": []})


def test_a_clause_refuses_a_duplicate_rule_or_part_and_sorts_its_rules() -> None:
    clause = PassClause.model_validate({"rule_ids": ["sensor_frozen", RULE], "part_ids": []})

    assert clause.rule_ids == [RULE, "sensor_frozen"]
    assert clause.severity_at_least == "warning"
    _tstt_refused(PassClause, {"rule_ids": [RULE, RULE], "part_ids": []})
    _tstt_refused(PassClause, {"rule_ids": [RULE], "part_ids": [PART_A, PART_A]})


@pytest.mark.parametrize(
    "rule_id",
    [
        "Sensor_Frozen",
        "sensor frozen",
        "x;rm -rf /",
        '{"$eval": 1}',
        {"$eval": 1},
        "a" * 65,
        ["sensor_frozen"],
        "_sensor",
        "9sensor",
        "sensor_frozen\n",
        "",
        1,
    ],
)
def test_a_pass_rule_is_data_only_a_bad_rule_id_is_refused(rule_id: Any) -> None:
    _tstt_refused(PassClause, {"rule_ids": [rule_id], "part_ids": []})
    _tstt_refused(FailingFinding, _tstt_failing(rule_id=rule_id))


def test_a_rule_id_of_64_characters_is_taken() -> None:
    PassClause.model_validate({"rule_ids": ["a" * 64], "part_ids": []})


@pytest.mark.parametrize("severity", ["fatal", "Warning", "", 1, None])
def test_a_pass_rule_refuses_a_severity_outside_the_enum(severity: Any) -> None:
    _tstt_refused(PassClause, {"rule_ids": [RULE], "part_ids": [], "severity_at_least": severity})


@pytest.mark.parametrize("key", ["when", "expression", "message", "command"])
def test_a_pass_rule_refuses_a_free_text_clause_key(key: str) -> None:
    _tstt_refused(PassClause, {"rule_ids": [RULE], "part_ids": [], key: "rule fires if x > 1"})


def test_pass_severity_is_the_checker_severity() -> None:
    assert set(get_args(PassSeverity)) == {s.value for s in Severity}


def test_unknown_rules_names_ids_not_in_the_signal_rules() -> None:
    every = sorted(rule.rule_id for rule in SIGNAL_RULES)
    clauses = [
        {"rule_ids": every[:9], "part_ids": []},
        {"rule_ids": every[9:], "part_ids": []},
        {"rule_ids": ["made_up_rule", "sol_look", RULE], "part_ids": []},
    ]
    spec = BenchTestSpec.model_validate(_tstt_spec(pass_rule=clauses))

    assert unknown_rules(spec) == ["made_up_rule", "sol_look"]
    assert unknown_rules(BenchTestSpec.model_validate(_tstt_spec(pass_rule=clauses[:2]))) == []


def test_known_rule_ids_are_the_signal_rules_and_a_clause_holds_them_all() -> None:
    assert known_rule_ids() == frozenset(rule.rule_id for rule in SIGNAL_RULES)
    assert MAX_CLAUSE_RULES >= len(SIGNAL_RULES)


def _tstt_fingerprint(raw: dict[str, Any]) -> str:
    return bench_test_fingerprint(BenchTestSpec.model_validate(raw))


def test_the_fingerprint_is_stable_across_key_order_and_rule_order() -> None:
    raw = _tstt_spec(pass_rule=[{"rule_ids": [RULE, "sensor_frozen"], "part_ids": []}])
    reordered = dict(reversed(list(raw.items())))
    reordered["pass_rule"] = [{"part_ids": [], "rule_ids": ["sensor_frozen", RULE]}]

    assert _tstt_fingerprint(raw) == _tstt_fingerprint(reordered)
    assert len(_tstt_fingerprint(raw)) == 64


def test_the_fingerprint_ignores_the_notes_and_follows_a_target() -> None:
    base = _tstt_fingerprint(_tstt_spec())
    moved = _tstt_trajectory()
    moved["waypoints"] = [
        moved["waypoints"][0],
        {"t_s": 5.0, "targets": [{"part_id": PART_A, "rad": 1.3}]},
    ]

    assert _tstt_fingerprint(_tstt_spec(notes="Another note.")) == base
    assert _tstt_fingerprint(_tstt_spec(notes=None)) == base
    assert _tstt_fingerprint(_tstt_spec(routine=moved)) != base
    assert _tstt_fingerprint(_tstt_spec(routine=_tstt_trajectory(duration_s=11))) != base


def _tstt_routed_trajectory(*, every_key: bool, **over: Any) -> dict[str, Any]:
    call: dict[str, Any] = {
        "session_id": "sess-1",
        "model": "arm",
        "routine": "joint_trajectory",
        "duration_s": 10,
        "waypoints": [{"t_s": 0, "positions": {"elbow": 0}}, {"t_s": 5, "positions": {"elbow": 1}}],
        **over,
    }
    return {**call, "joints": None, "sweep": None, "dry_run": False} if every_key else call


def _tstt_routed_sweep(*, every_key: bool, **over: Any) -> dict[str, Any]:
    call: dict[str, Any] = {
        "session_id": "sess-1",
        "model": "arm",
        "routine": "sweep",
        "duration_s": 10,
        "sweep": {"joint": "elbow", "lower": -1, "upper": 1, "speed_rad_s": 1},
        **over,
    }
    return {**call, "joints": None, "waypoints": None, "dry_run": True} if every_key else call


def _tstt_filed(routed_call: dict[str, Any]) -> dict[str, Any]:
    """What `sim_run_hook` files as `attrs.sim.routine` for this call, built by the real code."""
    native = RunRoutine.model_validate(routed_call).model_dump()
    return {k: v for k, v in native.items() if k not in _NOT_INPUTS}


@pytest.mark.parametrize("builder", [_tstt_routed_trajectory, _tstt_routed_sweep])
@pytest.mark.parametrize("every_key", [True, False])
def test_the_routed_digest_equals_the_filed_routine(builder: Any, every_key: bool) -> None:
    call = builder(every_key=every_key)

    assert routed_digest(call) == routed_digest(_tstt_filed(call))
    assert routed_digest(call) == routed_digest(_tstt_filed(builder(every_key=not every_key)))
    assert len(routed_digest(call)) == 64


def test_the_routed_digest_ignores_session_dry_run_and_other_keys() -> None:
    call = _tstt_routed_trajectory(every_key=True)
    noisy = {**call, "session_id": "sess-2", "dry_run": True, "label": "x", "extra": {"a": 1}}

    assert routed_digest(noisy) == routed_digest(call)
    assert routed_digest({k: v for k, v in call.items() if k != "session_id"}) == routed_digest(
        call
    )


def test_the_routed_digest_writes_every_number_as_a_float() -> None:
    ints = _tstt_routed_sweep(every_key=False)
    floats = _tstt_routed_sweep(
        every_key=False,
        duration_s=10.0,
        sweep={"joint": "elbow", "lower": -1.0, "upper": 1.0, "speed_rad_s": 1.0},
    )
    trajectory = _tstt_routed_trajectory(
        every_key=False,
        duration_s=10.0,
        waypoints=[
            {"t_s": 0.0, "positions": {"elbow": 0.0}},
            {"t_s": 5.0, "positions": {"elbow": 1.0}},
        ],
    )

    assert routed_digest(ints) == routed_digest(floats)
    assert routed_digest(_tstt_routed_trajectory(every_key=False)) == routed_digest(trajectory)


def test_the_routed_digest_follows_target_joint_duration_and_kind() -> None:
    base = routed_digest(_tstt_routed_trajectory(every_key=True))
    other_target = [{"t_s": 0, "positions": {"elbow": 0}}, {"t_s": 5, "positions": {"elbow": 2}}]
    other_joint = [{"t_s": 0, "positions": {"wrist": 0}}, {"t_s": 5, "positions": {"wrist": 1}}]

    assert routed_digest(_tstt_routed_trajectory(every_key=True, waypoints=other_target)) != base
    assert routed_digest(_tstt_routed_trajectory(every_key=True, waypoints=other_joint)) != base
    assert routed_digest(_tstt_routed_trajectory(every_key=True, duration_s=11)) != base
    assert routed_digest(_tstt_routed_trajectory(every_key=True, routine="sweep")) != base
    assert routed_digest(_tstt_routed_trajectory(every_key=True, model="leg")) != base


@pytest.mark.parametrize(
    "call",
    [
        _tstt_routed_trajectory(every_key=True, duration_s="10"),
        _tstt_routed_trajectory(every_key=True, duration_s=True),
        _tstt_routed_trajectory(every_key=True, duration_s=None),
        _tstt_routed_trajectory(
            every_key=True, waypoints=[{"t_s": "0", "positions": {"elbow": 0}}]
        ),
        _tstt_routed_trajectory(
            every_key=True, waypoints=[{"t_s": 0, "positions": {"elbow": "0"}}]
        ),
        _tstt_routed_trajectory(every_key=True, waypoints=[{"positions": {"elbow": 0}}]),
        _tstt_routed_trajectory(every_key=True, waypoints=[{"t_s": 0, "positions": ["elbow"]}]),
        _tstt_routed_trajectory(every_key=True, waypoints=["elbow"]),
        _tstt_routed_trajectory(every_key=True, waypoints={"t_s": 0}),
        _tstt_routed_sweep(
            every_key=True, sweep={"joint": "elbow", "lower": "-1", "upper": 1, "speed_rad_s": 1}
        ),
        _tstt_routed_sweep(every_key=True, sweep={"joint": "elbow", "upper": 1, "speed_rad_s": 1}),
        _tstt_routed_sweep(every_key=True, sweep="elbow"),
        _tstt_routed_sweep(every_key=False, joints={"elbow"}),
        _tstt_routed_sweep(every_key=True, duration_s=float("nan")),
        "not a call",
    ],
)
def test_the_routed_digest_refuses_what_is_not_a_number_where_one_is_due(call: Any) -> None:
    with pytest.raises(ValueError):
        routed_digest(call)


def test_routine_keys_are_the_routine_tool_inputs() -> None:
    assert set(ROUTINE_KEYS) == set(RunRoutine.model_fields) - _NOT_INPUTS


def test_driven_parts_are_the_moved_parts_in_part_order() -> None:
    waypoints = [
        {"t_s": 0.0, "targets": [{"part_id": PART_C, "rad": 0.0}, {"part_id": PART_A, "rad": 0.0}]},
        {"t_s": 1.0, "targets": [{"part_id": PART_A, "rad": 1.0}]},
    ]
    trajectory = _tstt_spec(
        part_ids=[PART_A, PART_B, PART_C], routine=_tstt_trajectory(waypoints=waypoints)
    )
    sweep = _tstt_spec(part_ids=[PART_B, PART_A], routine=_tstt_sweep_routine())

    assert driven_parts(BenchTestSpec.model_validate(trajectory)) == [
        uuid.UUID(PART_A),
        uuid.UUID(PART_C),
    ]
    assert driven_parts(BenchTestSpec.model_validate(sweep)) == [uuid.UUID(PART_A)]


def test_a_fresh_test_has_its_fingerprint_no_result_and_is_not_running() -> None:
    spec = BenchTestSpec.model_validate(_tstt_spec())
    test = fresh_test(spec)

    assert test.spec == spec
    assert test.fingerprint == bench_test_fingerprint(spec)
    assert test.last_result is None and test.running is None


def _tstt_with_result_and_mark() -> StoredBenchTest:
    stored = StoredBenchTest.model_validate(_tstt_stored())
    result = _tstt_result(fingerprint=stored.fingerprint)
    return StoredBenchTest.model_validate(_tstt_stored(last_result=result, running=_tstt_mark()))


def test_merged_test_keeps_the_result_for_a_notes_only_edit() -> None:
    previous = _tstt_with_result_and_mark()
    edited = BenchTestSpec.model_validate(_tstt_spec(notes="Only the note changed."))

    merged = merged_test(previous, edited)

    assert merged.spec == edited
    assert merged.last_result == previous.last_result
    assert merged.running == previous.running
    assert merged.fingerprint == previous.fingerprint


def test_merged_test_clears_the_result_for_a_routine_edit_and_keeps_running() -> None:
    previous = _tstt_with_result_and_mark()
    edited = BenchTestSpec.model_validate(_tstt_spec(routine=_tstt_trajectory(duration_s=20.0)))

    merged = merged_test(previous, edited)

    assert merged.last_result is None
    assert merged.running == previous.running
    assert merged.fingerprint == bench_test_fingerprint(edited) != previous.fingerprint
    assert previous.last_result is not None


def test_is_running_until_the_mark_expires() -> None:
    test = _tstt_with_result_and_mark()
    assert test.running is not None
    expires = test.running.expires_at

    assert is_running(test, expires - timedelta(microseconds=1))
    assert not is_running(test, expires)
    assert not is_running(test, expires + timedelta(seconds=1))
    assert not is_running(fresh_test(test.spec), datetime(2026, 11, 22, tzinfo=UTC))


def test_a_stored_test_round_trips_through_json() -> None:
    test = _tstt_with_result_and_mark()

    decoded = json.loads(json.dumps(test.model_dump(mode="json")))
    back = StoredBenchTest.model_validate(decoded)

    assert back == test
    assert back.running is not None
    assert (back.running.opened_session, back.running.opened_recording) == (True, False)
    assert isinstance(decoded["spec"]["part_ids"][0], str)


@pytest.mark.parametrize("field", ["at", "started_at", "expires_at"])
def test_a_time_is_aware(field: str) -> None:
    if field == "at":
        _tstt_refused(JudgedResult, _tstt_result(at="2026-11-22T10:00:00"))
    else:
        _tstt_refused(RunningMark, _tstt_mark(**{field: "2026-11-22T10:00:00"}))


@pytest.mark.parametrize("value", ["A" * 64, "a" * 63, "g" * 64, None])
def test_a_fingerprint_is_64_lowercase_hex(value: Any) -> None:
    _tstt_refused(JudgedResult, _tstt_result(fingerprint=value))
    _tstt_refused(RunningMark, _tstt_mark(routed_digest=value))
    _tstt_refused(StoredBenchTest, _tstt_stored(fingerprint=value))


@pytest.mark.parametrize("provider", ["Sim", "1sim", "s" * 33, "a-b", ""])
def test_a_running_mark_refuses_a_bad_provider(provider: str) -> None:
    _tstt_refused(RunningMark, _tstt_mark(provider=provider))


def test_a_judged_result_has_a_reason_exactly_when_not_judged() -> None:
    JudgedResult.model_validate(_tstt_result(verdict="not_judged", reason="not_finished"))
    JudgedResult.model_validate(
        _tstt_result(verdict="failed", failing=[_tstt_failing()], failing_count=9)
    )

    _tstt_refused(JudgedResult, _tstt_result(reason="not_finished"))
    _tstt_refused(JudgedResult, _tstt_result(verdict="not_judged"))
    _tstt_refused(JudgedResult, _tstt_result(verdict="failed", reason="other_routine"))
    _tstt_refused(JudgedResult, _tstt_result(verdict="not_judged", reason="flaky"))
    # P9H-02: a hardware result parses (no sim Run); `where` is sim or hardware only.
    JudgedResult.model_validate(_tstt_result(where="hardware"))
    _tstt_refused(JudgedResult, _tstt_result(where="hardware", sim_run_id=SESSION_ID))
    _tstt_refused(JudgedResult, _tstt_result(where="moon"))


def test_a_judged_result_keeps_failing_rows_on_a_failure_only_and_at_most_8() -> None:
    rows = [_tstt_failing() for _ in range(9)]
    JudgedResult.model_validate(_tstt_result(verdict="failed", failing=rows[:8], failing_count=30))

    _tstt_refused(JudgedResult, _tstt_result(failing=rows[:1], failing_count=1))
    _tstt_refused(
        JudgedResult,
        _tstt_result(
            verdict="not_judged", reason="test_changed", failing=rows[:1], failing_count=1
        ),
    )
    _tstt_refused(JudgedResult, _tstt_result(verdict="failed", failing=rows, failing_count=9))
    _tstt_refused(JudgedResult, _tstt_result(verdict="failed", failing=rows[:3], failing_count=2))


def _tstt_full(*, moved: int, rules: int, watched: int, note: str) -> StoredBenchTest:
    """16 parts and 16 waypoints moving `moved` of them, 8 clauses of `rules` rule ids and
    `watched` parts, a 1,000-character note, 8 failing findings and a running mark."""
    parts = _TSTT_PARTS[:16]
    targets = [{"part_id": p, "rad": -999.9999999999999} for p in parts[:moved]]
    waypoints = [{"t_s": n * 3.999999999999999, "targets": targets} for n in range(16)]
    rule_ids = sorted(rule.rule_id for rule in SIGNAL_RULES)[:rules]
    clause = {"rule_ids": rule_ids, "part_ids": parts[:watched], "severity_at_least": "critical"}
    routine = _tstt_trajectory(duration_s=60.0, waypoints=waypoints)
    spec = _tstt_spec(part_ids=parts, routine=routine, pass_rule=[clause] * 8, notes=note * 1000)
    failing = [_tstt_failing(at="2026-11-22T10:00:00.123456Z") for _ in range(8)]
    result = _tstt_result(verdict="failed", failing=failing, failing_count=2**31, at=AT)
    stored = fresh_test(BenchTestSpec.model_validate(spec))
    full = {**stored.model_dump(mode="json"), "last_result": result, "running": _tstt_mark()}
    return StoredBenchTest.model_validate(full)


def test_payload_bytes_is_the_json_size_and_a_full_sized_test_is_under_the_bound() -> None:
    test = _tstt_with_result_and_mark()
    full = _tstt_full(moved=6, rules=4, watched=4, note="n")
    logger.info(
        "a full-sized test: %d bytes (bound %d)", payload_bytes(full), TEST_PAYLOAD_MAX_BYTES
    )

    assert payload_bytes(test) == len(test.model_dump_json().encode())
    assert payload_bytes(test) < TEST_PAYLOAD_MAX_BYTES // 8
    assert payload_bytes(full) < TEST_PAYLOAD_MAX_BYTES


def test_payload_bytes_of_the_largest_valid_test_is_under_the_bound() -> None:
    # Every schema bound at its maximum is about 34 KB: the byte bound (48 KiB) holds it, so the
    # schema's own bounds are what limit a test and the byte check is the backstop behind them.
    largest = _tstt_full(moved=16, rules=MAX_CLAUSE_RULES, watched=16, note="é")
    logger.info(
        "largest valid test: %d bytes (bound %d)", payload_bytes(largest), TEST_PAYLOAD_MAX_BYTES
    )

    assert payload_bytes(largest) < TEST_PAYLOAD_MAX_BYTES


def test_the_module_loads_no_models_and_no_findings() -> None:
    code = (
        "import sys, solus_api.livebench.sim_tests.sim_test_types; "
        "loaded = [m for m in sys.modules if m.startswith('solus_api.')]; "
        "assert 'solus_api.models' not in loaded, loaded; "
        "assert not any(m.startswith('solus_api.livebench.findings') for m in loaded), loaded; "
        "assert not any(m.startswith('solus_api.agent') for m in loaded), loaded"
    )
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, timeout=60)

    assert done.returncode == 0, done.stderr.decode()
