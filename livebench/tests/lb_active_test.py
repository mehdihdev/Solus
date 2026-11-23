"""RBT-04: active identification — gated motion, honest correlation, NO RESULT over guesses."""

import pytest
from livebench.recognition.active import (
    EDGE_MARGIN_FRACTION,
    GAP_S,
    MAX_DURATION_SECONDS,
    MAX_MAGNITUDE,
    MAX_ROUTINE_JOINTS,
    MAX_SPEED_FRACTION_PER_S,
    MAX_WAYPOINTS,
    START_DRIFT_FRACTION,
    TICK_S,
    TORQUE_LIMIT_FRACTION,
    TRACKING_FRACTION,
    TRACKING_S,
    MotionPlan,
    RoutineJoint,
    RoutinePlan,
    correlate,
    propose_motion,
    run_active_identification,
)
from solus_api.contracts.action_gate import ToolConfirmationEvent
from solus_api.fingerprint.contract import MatchState, Modality


def plan(magnitude: float = 0.05) -> MotionPlan:
    return MotionPlan(actuator="servo:9", magnitude=magnitude, duration_seconds=0.5)


class Capture:
    """Scripted telemetry capture: baseline first, then the during-motion samples."""

    def __init__(self, baseline: dict[str, list[float]], during: dict[str, list[float]]) -> None:
        self._phases = [baseline, during]

    async def __call__(self, seconds: float) -> dict[str, list[float]]:
        return self._phases.pop(0)


BASELINE = {
    "ch0": [0.0, 0.01, -0.01, 0.0],
    "ch1": [1.0, 1.01, 0.99, 1.0],
    "ch2": [5.0, 5.01, 4.99, 5.0],
}


class TestMotionPlanBounds:
    def test_magnitude_is_conservative_and_bounded(self) -> None:
        with pytest.raises(ValueError, match="magnitude"):
            MotionPlan(actuator="a", magnitude=MAX_MAGNITUDE * 2, duration_seconds=0.5)
        with pytest.raises(ValueError, match="duration"):
            MotionPlan(actuator="a", magnitude=0.05, duration_seconds=30.0)

    def test_proposal_shows_the_exact_commanded_value_and_actuator(self) -> None:
        event = propose_motion(plan(0.05))

        assert isinstance(event, ToolConfirmationEvent)
        assert "servo:9" in event.summary
        assert "0.05" in event.summary
        preview_text = " ".join(f"{row.label} {row.after}" for row in event.preview)
        assert "servo:9" in preview_text
        assert "0.05" in preview_text


class TestGate:
    async def test_refusal_leaves_hardware_untouched(self) -> None:
        commanded: list[MotionPlan] = []

        async def command(motion: MotionPlan) -> None:
            commanded.append(motion)

        async def refuse(event: ToolConfirmationEvent) -> bool:
            return False

        result = await run_active_identification(
            plan(), command=command, capture=Capture(BASELINE, BASELINE), approval=refuse
        )

        assert commanded == []
        assert result.verdict == "refused"
        assert result.channel is None

    async def test_approval_commands_exactly_the_proposed_motion(self) -> None:
        commanded: list[MotionPlan] = []

        async def command(motion: MotionPlan) -> None:
            commanded.append(motion)

        async def approve(event: ToolConfirmationEvent) -> bool:
            return True

        during = {**BASELINE, "ch1": [3.0, 3.2, 2.9, 3.1]}
        await run_active_identification(
            plan(0.05), command=command, capture=Capture(BASELINE, during), approval=approve
        )

        assert len(commanded) == 1
        assert commanded[0].magnitude == 0.05


async def _approve(event: ToolConfirmationEvent) -> bool:
    return True


async def _noop_command(motion: MotionPlan) -> None:
    return None


class TestCorrelation:
    async def test_clear_deflection_identifies_the_channel_as_bus_grade(self) -> None:
        during = {**BASELINE, "ch1": [3.0, 3.2, 2.9, 3.1]}

        result = await run_active_identification(
            plan(), command=_noop_command, capture=Capture(BASELINE, during), approval=_approve
        )

        assert result.verdict == "identified"
        assert result.channel == "ch1"
        assert result.evidence is not None
        assert result.evidence.modality is Modality.TELEMETRY_CHANNEL
        assert result.evidence.state is MatchState.MATCHED
        assert result.evidence.confidence == 0.9
        assert "commanded" in result.evidence.evidence["note"]

    async def test_ambiguous_response_declares_no_result(self) -> None:
        # Two channels deflect the same — the correct answer is "cannot tell".
        during = {**BASELINE, "ch0": [2.0, 2.1, 1.9, 2.0], "ch1": [3.0, 3.1, 2.9, 3.0]}

        result = await run_active_identification(
            plan(), command=_noop_command, capture=Capture(BASELINE, during), approval=_approve
        )

        assert result.verdict == "no_result"
        assert result.channel is None
        assert result.evidence is None

    async def test_no_response_declares_no_result(self) -> None:
        result = await run_active_identification(
            plan(), command=_noop_command, capture=Capture(BASELINE, BASELINE), approval=_approve
        )

        assert result.verdict == "no_result"
        assert result.channel is None

    def test_correlate_scores_are_deterministic(self) -> None:
        during = {**BASELINE, "ch2": [8.0, 8.1, 7.9, 8.0]}
        scores = correlate(BASELINE, during)
        assert max(scores, key=lambda name: scores[name]) == "ch2"
        assert scores["ch0"] < 1.0


def joint(**kw: object) -> RoutineJoint:
    base: dict[str, object] = {
        "part_id": "p1",
        "label": "shoulder_pan",
        "unit": "deg",
        "requested_lower": 10.0,
        "requested_upper": 30.0,
        "lower": 10.0,
        "upper": 30.0,
        "bound": "request",
        "speed": 5.0,
    }
    return RoutineJoint(**(base | kw))  # type: ignore[arg-type]


def routine(**kw: object) -> RoutinePlan:
    base: dict[str, object] = {
        "kind": "sweep",
        "joints": (joint(),),
        "duration_s": 4.0,
        "waypoints": (),
        "torque_limit_fraction": 0.5,
        "from_sim_run": None,
    }
    return RoutinePlan(**(base | kw))  # type: ignore[arg-type]


def test_old_caps_unchanged_and_new_constants_exist() -> None:
    assert (MAX_MAGNITUDE, MAX_DURATION_SECONDS) == (0.2, 5.0)
    assert (MAX_SPEED_FRACTION_PER_S, EDGE_MARGIN_FRACTION) == (0.2, 0.05)
    assert (MAX_ROUTINE_JOINTS, MAX_WAYPOINTS, TORQUE_LIMIT_FRACTION) == (8, 16, 0.5)
    assert (TICK_S, GAP_S, TRACKING_FRACTION, TRACKING_S, START_DRIFT_FRACTION) == (
        0.1,
        0.5,
        0.1,
        0.5,
        0.02,
    )


class TestRoutinePlan:
    def test_refuses_too_long_or_empty(self) -> None:
        with pytest.raises(ValueError, match="duration"):
            routine(duration_s=MAX_DURATION_SECONDS + 0.1)
        with pytest.raises(ValueError, match="duration"):
            routine(duration_s=0)
        with pytest.raises(ValueError, match="joint"):
            routine(joints=())

    def test_plan_is_frozen(self) -> None:
        with pytest.raises(AttributeError):
            routine().duration_s = 1.0  # type: ignore[misc]

    def test_proposal_for_one_joint_is_complete(self) -> None:
        event = propose_motion(routine())

        assert event.tool == "hardware.run_routine"
        assert event.summary == "Sweep shoulder_pan 10 deg to 30 deg for 4 s"
        rows = {r.label: r for r in event.preview}
        assert rows["shoulder_pan"].after == "10 deg to 30 deg"
        assert rows["Duration"].after == "4 s"
        assert "5" in (rows["Speed"].after or "")
        assert rows["Torque limit"].after == "50%"
        assert "Stop" in (rows["Stops"].after or "")
        assert "gap in readings" in (rows["Stops"].after or "")
        assert "Sim run" not in rows
        assert event.args["kind"] == "sweep"
        assert event.args["duration_s"] == 4.0

    def test_every_joint_gets_a_row_and_clamped_requests_say_so(self) -> None:
        clamped = joint(
            part_id="p2", label="elbow", requested_upper=50.0, upper=40.0, bound="calibration"
        )
        event = propose_motion(routine(joints=(joint(), clamped)))

        assert event.summary == "Sweep 2 joints (shoulder_pan, elbow) for 4 s"
        rows = {r.label: r for r in event.preview}
        assert "requested" not in (rows["shoulder_pan"].after or "")
        assert "requested 10 deg to 50 deg" in (rows["elbow"].after or "")
        assert "calibration" in (rows["elbow"].after or "")

    def test_start_is_the_before_value(self) -> None:
        rows = {r.label: r for r in propose_motion(routine(joints=(joint(start=12.5),))).preview}
        assert rows["shoulder_pan"].before == "12.5 deg"

    def test_sim_run_rows_only_when_from_sim_run(self) -> None:
        event = propose_motion(routine(from_sim_run="run-123"))
        assert {r.label: r.after for r in event.preview}["Sim run"] == "run-123"
        assert event.args["from_sim_run"] == "run-123"

    def test_motion_plan_path_unchanged(self) -> None:
        assert propose_motion(plan(0.05)).tool == "active_identification"
