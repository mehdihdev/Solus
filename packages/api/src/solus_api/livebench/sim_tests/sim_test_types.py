"""A test of the Simulation node (SOLUSDEV-330 P9, spec 1.3): a saved routine with a pass rule,
stored in `.solus` section `tests`. Data only: a routine is numbers per part id, a pass rule is
rule ids, part ids and a severity; nothing is evaluated or handed to SOL as an instruction.
Strict per field (floats take an int or a float, ints and bools strict, a UUID its canonical
text), so a JSON-decoded dict parses. Imports only the standard library and pydantic
(`services/solus_payloads.py` loads it); `known_rule_ids` imports the rules inside. It names no
simulator: the routed-call digest reads the routine tool's keys, never its module."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Annotated, Any, Final, Literal, Self, get_args
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_validator,
)

TEST_NAME_MAX_CHARS: Final = 120  # a row's name; = SimulationModelCreate.name's bound
TEST_NOTES_MAX_CHARS: Final = 1000  # notes are data, shown on the row's detail only
MAX_TEST_PARTS: Final = 16  # = the routine tool's target bound: one routine moves <= 16 joints
MAX_WAYPOINTS: Final = 16  # = the routine tool's waypoint bound
MAX_PASS_CLAUSES: Final = 8  # one card lists them all
MAX_CLAUSE_RULES: Final = 18  # = len(SIGNAL_RULES) at HEAD; a test asserts it does not shrink
MAX_FAILING_KEPT: Final = 8  # failing findings kept on a result; the count is kept whole
TEST_PAYLOAD_MAX_BYTES: Final = 48 * 1024  # the stored payload's JSON, checked on every write
DURATION_MIN_S: Final = 1.0  # = the routine tool's bounds
DURATION_MAX_S: Final = 60.0
RAD_ABS_MAX: Final = 1000.0  # a target past ±1000 rad is a typo; inside the routine tool's ±1e6
SPEED_MAX_RAD_S: Final = 1000.0  # = the routine tool's sweep speed bound
RUN_GRACE_SECONDS: Final = 120  # a running mark expires at start + duration_s + this
SCENE_REF_MAX_CHARS: Final = 512  # = the simulator ledger's (and a sim Run's) scene_ref bound
RULE_ID_PATTERN: Final = r"^[a-z][a-z0-9_]{0,63}$"
PROVIDER_PATTERN: Final = r"^[a-z][a-z0-9_]{0,31}$"  # = agent/tools/sim_mapping.PROVIDER
PassSeverity = Literal["info", "warning", "critical"]  # = checkers.interface.Severity's values
HARDWARE_TARGET: Final = "hardware"  # ROUTINE_TOOL.format(target=...): the routine tool (P9H)
HARDWARE_GRACE_SECONDS: Final = 300  # a hardware mark expires at start + duration_s + this
HARDWARE_ARG_KEYS: Final = ("routine", "duration_s", "sweep", "waypoints")
END_REASON_PATTERN: Final = r"^[a-z][a-z0-9_]{0,31}$"
_SttHardwareReason = Literal["not_started", "routine_ended", "routine_limited", "not_in_graph"]
_STT_HARDWARE_REASONS: Final = frozenset(get_args(_SttHardwareReason))
NotJudgedReason = Literal[
    "no_part_checked", "rules_not_checkable", "other_routine", "not_finished", "test_changed",
    _SttHardwareReason,
]  # fmt: skip
_Where = Literal["sim", "hardware"]
#: The routine tool's inputs the sim branch files as `attrs.sim.routine` (its model minus
#: `session_id` and `dry_run`): the one digest of the routed call and of the filed routine.
ROUTINE_KEYS: Final = ("model", "routine", "duration_s", "joints", "waypoints", "sweep")
_STT_HEX64: Final = r"^[0-9a-f]{64}$"


def _stt_uuid(value: object) -> object:
    """A `UUID`, or its canonical text (`str(UUID(v)) == v`): never an int, `"1"` or braces."""
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("a UUID in its canonical text is required")
    return value


def _stt_version(value: object) -> object:
    if type(value) is not int:
        raise ValueError("schema_version is the integer 1")
    return value


def _stt_printable(value: str) -> str:
    if not all(char.isprintable() or char == "\n" for char in value):
        raise ValueError("notes are printable text and newlines only")
    return value


def _stt_unique(values: Sequence[object], what: str) -> None:
    if len(set(values)) != len(values):
        raise ValueError(f"{what} must be unique")


_Float = Annotated[float, Field(strict=True, allow_inf_nan=False)]
_Id = Annotated[UUID, BeforeValidator(_stt_uuid)]
_Rad = Annotated[_Float, Field(ge=-RAD_ABS_MAX, le=RAD_ABS_MAX)]
_Seconds = Annotated[_Float, Field(ge=0.0, le=DURATION_MAX_S)]
_Duration = Annotated[_Float, Field(ge=DURATION_MIN_S, le=DURATION_MAX_S)]
_Speed = Annotated[_Float, Field(gt=0.0, le=SPEED_MAX_RAD_S)]
_RuleId = Annotated[str, StringConstraints(strict=True, pattern=RULE_ID_PATTERN)]
_Hex64 = Annotated[str, StringConstraints(strict=True, pattern=_STT_HEX64)]
_Provider = Annotated[str, StringConstraints(strict=True, pattern=PROVIDER_PATTERN)]
_EndReason = Annotated[str, StringConstraints(strict=True, pattern=END_REASON_PATTERN)]
_Version = Annotated[Literal[1], BeforeValidator(_stt_version)]
_NoteText = Annotated[str, StringConstraints(strict=True, max_length=TEST_NOTES_MAX_CHARS)]
_Notes = Annotated[_NoteText, AfterValidator(_stt_printable)]
_Count = Annotated[StrictInt, Field(ge=0)]
_SceneRef = Annotated[
    str, StringConstraints(strict=True, min_length=1, max_length=SCENE_REF_MAX_CHARS)
]


class _SttModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PartTarget(_SttModel):
    part_id: _Id
    rad: _Rad


class SimWaypoint(_SttModel):
    t_s: _Seconds
    targets: list[PartTarget] = Field(min_length=1, max_length=MAX_TEST_PARTS)

    @model_validator(mode="after")
    def _stt_unique_targets(self) -> Self:
        _stt_unique([target.part_id for target in self.targets], "a waypoint's parts")
        return self


class SimSweep(_SttModel):
    part_id: _Id
    lower_rad: _Rad
    upper_rad: _Rad
    speed_rad_s: _Speed

    @model_validator(mode="after")
    def _stt_ordered(self) -> Self:
        if self.lower_rad >= self.upper_rad:
            raise ValueError("a sweep's lower_rad is below its upper_rad")
        return self


def _stt_check_waypoints(
    waypoints: list[SimWaypoint] | None, sweep: SimSweep | None, duration_s: float
) -> None:
    if not waypoints or sweep is not None:
        raise ValueError("a joint trajectory has waypoints and no sweep")
    times = [point.t_s for point in waypoints]
    if any(later <= earlier for earlier, later in zip(times, times[1:], strict=False)):
        raise ValueError("waypoint times are strictly increasing")
    if times[-1] > duration_s:
        raise ValueError("every waypoint is within duration_s")


class SimRoutine(_SttModel):
    kind: Literal["joint_trajectory", "sweep"]
    duration_s: _Duration
    waypoints: list[SimWaypoint] | None = Field(max_length=MAX_WAYPOINTS)
    sweep: SimSweep | None

    @model_validator(mode="after")
    def _stt_one_shape(self) -> Self:
        if self.kind == "joint_trajectory":
            _stt_check_waypoints(self.waypoints, self.sweep, self.duration_s)
        elif self.waypoints is not None or self.sweep is None:
            raise ValueError("a sweep has a sweep and no waypoints")
        return self


class PassClause(_SttModel):
    """Passes unless a finding of one of `rule_ids` on one of `part_ids` (empty: every part of
    the test) is raised at or above `severity_at_least`. Nothing else can be said."""

    rule_ids: list[_RuleId] = Field(min_length=1, max_length=MAX_CLAUSE_RULES)
    part_ids: list[_Id] = Field(max_length=MAX_TEST_PARTS)
    severity_at_least: PassSeverity = "warning"

    @field_validator("rule_ids", "part_ids")
    @classmethod
    def _stt_unique_ids(cls, value: list[Any], info: ValidationInfo) -> list[Any]:
        _stt_unique(value, f"a clause's {info.field_name}")
        return sorted(value) if info.field_name == "rule_ids" else value


def _stt_moved(routine: SimRoutine) -> set[UUID]:
    if routine.sweep is not None:
        return {routine.sweep.part_id}
    return {target.part_id for point in routine.waypoints or () for target in point.targets}


class BenchTestSpec(_SttModel):
    """The editable part of a test. `part_ids` are every part of it: the parts the routine
    drives and the parts it only watches; every driven part and every clause part is in it."""

    schema_version: _Version = 1
    part_ids: list[_Id] = Field(min_length=1, max_length=MAX_TEST_PARTS)
    routine: SimRoutine
    pass_rule: list[PassClause] = Field(min_length=1, max_length=MAX_PASS_CLAUSES)
    notes: _Notes | None

    @model_validator(mode="after")
    def _stt_parts_of_the_test(self) -> Self:
        _stt_unique(self.part_ids, "a test's parts")
        parts = set(self.part_ids)
        if not _stt_moved(self.routine) <= parts:
            raise ValueError("every part the routine drives is a part of the test")
        if any(not set(clause.part_ids) <= parts for clause in self.pass_rule):
            raise ValueError("every part a clause names is a part of the test")
        return self


class FailingFinding(_SttModel):
    finding_id: _Id
    rule_id: _RuleId
    part_id: _Id
    severity: PassSeverity
    at: AwareDatetime


def _stt_check_hardware_result(result: JudgedResult) -> None:
    """P9H: an end and the hardware reasons are a hardware result's only; it has no sim Run."""
    hardware_only = result.routine_end is not None or result.reason in _STT_HARDWARE_REASONS
    if result.where == "sim" and hardware_only:
        raise ValueError("an end reason or a hardware reason is a hardware result's only")
    if result.where == "hardware" and result.sim_run_id is not None:
        raise ValueError("a hardware result has no sim Run")
    ids = (result.session_id, result.run_id, result.routine_end)
    if result.reason == "not_in_graph" and ids != (None, None, None):
        raise ValueError("a not_in_graph result names no session, Run or end")


class JudgedResult(_SttModel):
    """A last verdict: `reason` exactly when not judged; failing rows on a failure only."""

    verdict: Literal["passed", "failed", "not_judged"]
    where: _Where
    at: AwareDatetime
    fingerprint: _Hex64
    session_id: _Id | None
    run_id: _Id | None
    sim_run_id: _Id | None
    failing: list[FailingFinding] = Field(max_length=MAX_FAILING_KEPT)
    failing_count: _Count
    reason: NotJudgedReason | None
    routine_end: _EndReason | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def _stt_consistent(self) -> Self:
        if (self.verdict == "not_judged") != (self.reason is not None):
            raise ValueError("a reason is given exactly when the test is not judged")
        if self.failing and self.verdict != "failed":
            raise ValueError("failing findings are kept on a failure only")
        if self.failing_count < len(self.failing):
            raise ValueError("failing_count counts every failing finding")
        _stt_check_hardware_result(self)
        return self


class RunningMark(_SttModel):
    session_id: _Id
    run_id: _Id | None
    started_by: _Id
    started_at: AwareDatetime
    expires_at: AwareDatetime
    fingerprint: _Hex64
    routed_digest: _Hex64
    provider: _Provider
    opened_session: StrictBool  # this test opened the session (False: the caller's own one)
    opened_recording: StrictBool  # this test started the session's recording
    scene_ref: _SceneRef | None = None  # the routed world's, as the ledger holds it (P9 review)
    where: _Where = Field(default="sim", exclude_if=lambda value: value == "sim")  # P9H
    robot_id: _Id | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def _stt_where(self) -> Self:
        """P9H: a hardware mark names its robot, routes to the routine tool and opens nothing.
        A sim mark dumps neither key (absent: sim, no robot), so a P9 entry keeps its bytes."""
        hardware = self.where == "hardware"
        if (self.robot_id is not None, self.provider == HARDWARE_TARGET) != (hardware, hardware):
            raise ValueError("a robot and the routine tool are a hardware mark's, and its only")
        opened = (self.run_id, self.scene_ref, self.opened_session, self.opened_recording)
        if hardware and opened != (None, None, False, False):
            raise ValueError("a hardware mark opens nothing: no Run, session, recording or scene")
        return self


class StoredBenchTest(_SttModel):
    """A test as its `.solus` entry's payload stores it (`GET /solus` answers this)."""

    schema_version: _Version = 1
    spec: BenchTestSpec
    fingerprint: _Hex64
    last_result: JudgedResult | None = None
    running: RunningMark | None = None


def _stt_digest(value: object) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


def bench_test_fingerprint(spec: BenchTestSpec) -> str:
    """The spec without its notes: renaming or annotating a test keeps its last result."""
    return _stt_digest(spec.model_dump(mode="json", exclude={"notes"}))


def driven_parts(spec: BenchTestSpec) -> list[UUID]:
    """The parts the routine moves (its waypoints' targets, or its sweep's part), in part order."""
    moved = _stt_moved(spec.routine)
    return [part for part in spec.part_ids if part in moved]


def _stt_number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError("a finite number is due")
    return float(value)


def _stt_mapping(value: object) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("an object is due")
    return value


def _stt_waypoint(value: object) -> dict[str, Any]:
    point = _stt_mapping(value)
    positions = _stt_mapping(point.get("positions"))
    numbers = {str(joint): _stt_number(rad) for joint, rad in positions.items()}
    return {**point, "t_s": _stt_number(point.get("t_s")), "positions": numbers}


def _stt_waypoints(value: object) -> list[dict[str, Any]] | None:
    if value is None:
        return None
    if not isinstance(value, list | tuple):
        raise ValueError("waypoints are a list")
    return [_stt_waypoint(point) for point in value]


def _stt_sweep(value: object) -> dict[str, Any] | None:
    if value is None:
        return None
    sweep = _stt_mapping(value)
    numbers = {key: _stt_number(sweep.get(key)) for key in ("lower", "upper", "speed_rad_s")}
    return {**sweep, **numbers}


def _stt_normal(routine: Mapping[str, Any]) -> dict[str, Any]:
    kept = {key: _stt_mapping(routine).get(key) for key in ROUTINE_KEYS}
    return {
        **kept,
        "duration_s": _stt_number(kept["duration_s"]),
        "waypoints": _stt_waypoints(kept["waypoints"]),
        "sweep": _stt_sweep(kept["sweep"]),
    }


def routed_digest(routine: Mapping[str, Any]) -> str:
    """Of the routed call and of the filed routine: `ROUTINE_KEYS` only (absent is null), every
    number a float; `ValueError` when a value is not a number where one is due."""
    try:
        return _stt_digest(_stt_normal(routine))
    except TypeError as exc:
        raise ValueError("a routine call is JSON data") from exc


_Joint = Annotated[str, StringConstraints(strict=True, to_lower=True)]


class _SttHwSweep(_SttModel):
    joint: _Joint
    lower: _Float
    upper: _Float
    speed: _Float


class _SttHwPosition(_SttModel):
    joint: _Joint
    position: _Float


class _SttHwWaypoint(_SttModel):
    t_s: _Float
    positions: list[_SttHwPosition]

    @field_validator("positions")
    @classmethod
    def _stt_by_joint(cls, value: list[_SttHwPosition]) -> list[_SttHwPosition]:
        return sorted(value, key=lambda row: row.joint)


class _SttHwCall(_SttModel):  # HARDWARE_ARG_KEYS; extra="forbid" refuses robot_id and shown
    routine: Annotated[str, StringConstraints(strict=True)]
    duration_s: _Float
    sweep: _SttHwSweep | None = None
    waypoints: list[_SttHwWaypoint] | None = None


def hardware_args_digest(args: Mapping[str, Any]) -> str:
    """P9H: of the routine call without `robot_id` (and a card row's `shown`): its own keys only
    (absent is null), every number a float, positions sorted by their lower-cased joint;
    `ValueError` for any other key or shape. Equal for the call, its card row and its Run."""
    return _stt_digest(_SttHwCall.model_validate(args).model_dump(mode="json"))


def fresh_test(spec: BenchTestSpec) -> StoredBenchTest:
    """A new test: its fingerprint set, no result, not running."""
    return StoredBenchTest(spec=spec, fingerprint=bench_test_fingerprint(spec))


def merged_test(previous: StoredBenchTest, edited: BenchTestSpec) -> StoredBenchTest:
    """The edited spec; the last result kept only when the fingerprint is equal; running kept."""
    new = bench_test_fingerprint(edited)
    kept = previous.last_result if new == previous.fingerprint else None
    return StoredBenchTest(spec=edited, fingerprint=new, last_result=kept, running=previous.running)


def is_running(test: StoredBenchTest, now: datetime) -> bool:
    """A running mark that expires after `now`. An expired mark is not running anywhere."""
    return test.running is not None and test.running.expires_at > now


def payload_bytes(test: StoredBenchTest) -> int:
    """The stored payload's JSON size, checked against `TEST_PAYLOAD_MAX_BYTES`."""
    return len(test.model_dump_json().encode())


def known_rule_ids() -> frozenset[str]:
    # Imported here: this module is loaded by `services/solus_payloads.py` and stays light.
    from solus_api.livebench.findings.rules import SIGNAL_RULES

    return frozenset(rule.rule_id for rule in SIGNAL_RULES)


def unknown_rules(spec: BenchTestSpec) -> list[str]:
    """The spec's rule ids that are not signal rules, sorted."""
    named = {rule_id for clause in spec.pass_rule for rule_id in clause.rule_ids}
    return sorted(named - known_rule_ids())
