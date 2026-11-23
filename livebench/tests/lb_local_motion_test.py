"""SOLUSDEV-326 P8-T3: the `local` facade for routines (plan, then start on a live port)."""

from collections.abc import Mapping, Sequence
from uuid import uuid4

import pytest
import serial
from livebench.hardware import motion as motion_seam
from livebench.hardware.bus_ops import BusRefused
from livebench.hardware.motion import MotionPorts, PrepareWire
from livebench.hardware.serial_owner import Claimant, SerialOwner

from livebench import local

REF = "usb:LOCALMOTION1"
PROJECT, USER = uuid4(), uuid4()
JOINT = {
    "part_id": "p1",
    "label": "shoulder",
    "servo_id": 1,
    "unit": "deg",
    "span_lo": -100.0,
    "span_hi": 100.0,
    "start": 0.0,
    "zero_tick": 2048.0,
    "ticks_per_unit": 10.0,
}
JOG = {"routine": "jog", "joint": "p1", "by": 2.0, "speed": 10.0}


class OpsDouble:
    closed = False

    def __init__(self) -> None:
        self.goals: list[int] = []
        self.pos = 2048

    def prepare(self, ids: Sequence[int], torque: float, speed: int, accel: int) -> PrepareWire:
        return {"joints": [{"id": i, "before": {}, "after": {}, "verified": True} for i in ids]}

    def goal(self, servo_id: int, ticks: int) -> bool:
        self.goals.append(ticks)
        self.pos = ticks
        return True

    def present(self) -> tuple[float, Mapping[int, int]]:
        import time

        return time.monotonic(), {1: self.pos}

    def hold(self, ids: Sequence[int]) -> Mapping[int, bool]:
        return {i: True for i in ids}

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def ports(monkeypatch: pytest.MonkeyPatch) -> tuple[MotionPorts, OpsDouble]:
    owner = SerialOwner()
    owner.hold(REF, Claimant.of("session", PROJECT, USER), lambda: serial.serial_for_url("loop://"))
    registry = MotionPorts(owner=owner)
    ops = OpsDouble()
    registry.register(REF, ops)
    monkeypatch.setattr(motion_seam, "MOTION_PORTS", registry)
    return registry, ops


def test_plan_routine_returns_wire_summary_and_card_rows() -> None:
    out = local.plan_routine(JOG, [JOINT])
    assert "refusal" not in out
    assert out["summary"].startswith("Jog ") and "shoulder" in out["summary"]
    labels = [r["label"] for r in out["rows"]]
    assert labels[0] == "shoulder" and {"Duration", "Speed", "Torque limit", "Stops"} <= set(labels)
    assert out["plan"]["kind"] == "jog" and out["plan"]["joints"][0]["servo_id"] == 1


def test_plan_routine_refusal_carries_the_words() -> None:
    out = local.plan_routine({**JOG, "by": 99.0}, [JOINT])
    assert out == {"refusal": "shoulder would move more than 20% of its range: a routine may not."}


def test_start_routine_runs_on_the_callers_port_and_ends_done(
    ports: tuple[MotionPorts, OpsDouble],
) -> None:
    _, ops = ports
    plan = local.plan_routine(JOG, [JOINT])["plan"]
    handle = local.start_routine(REF, plan, project_id=PROJECT, user_id=USER)
    handle.join(5)
    assert handle.status()["state"] == "ended" and handle.status()["reason"] == "done"
    assert ops.goals and ops.goals[-1] > 2048


def test_handle_stop_ends_the_routine(ports: tuple[MotionPorts, OpsDouble]) -> None:
    plan = local.plan_routine({**JOG, "by": 20.0, "speed": 4.0}, [JOINT])["plan"]
    handle = local.start_routine(REF, plan, project_id=PROJECT, user_id=USER)
    handle.stop("stopped")
    handle.join(5)
    assert handle.status()["reason"] == "stopped"


def test_another_members_session_is_refused_and_nothing_is_written(
    ports: tuple[MotionPorts, OpsDouble],
) -> None:
    _, ops = ports
    plan = local.plan_routine(JOG, [JOINT])["plan"]
    with pytest.raises(BusRefused):
        local.start_routine(REF, plan, project_id=PROJECT, user_id=uuid4())
    assert ops.goals == []


def test_no_session_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(motion_seam, "MOTION_PORTS", MotionPorts(owner=SerialOwner()))
    plan = local.plan_routine(JOG, [JOINT])["plan"]
    with pytest.raises(BusRefused):
        local.start_routine(REF, plan, project_id=PROJECT, user_id=USER)


def test_malformed_or_unconvertible_plan_is_refused_before_any_port(
    ports: tuple[MotionPorts, OpsDouble],
) -> None:
    with pytest.raises(ValueError):
        local.start_routine(REF, {"kind": "jog"}, project_id=PROJECT, user_id=USER)
    bare = {k: v for k, v in JOINT.items() if k not in ("zero_tick", "ticks_per_unit")}
    plan = local.plan_routine(JOG, [bare])["plan"]
    with pytest.raises(ValueError):
        local.start_routine(REF, plan, project_id=PROJECT, user_id=USER)
    assert ports[1].goals == []


def test_live_ticks_read_the_callers_own_port(ports: tuple[MotionPorts, OpsDouble]) -> None:
    assert local.live_ticks(REF, project_id=PROJECT, user_id=USER) == {1: 2048}


def test_live_ticks_are_none_when_the_sweep_is_stale(
    ports: tuple[MotionPorts, OpsDouble], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ports[1], "present", lambda: (0.0, {1: 5}))
    assert local.live_ticks(REF, project_id=PROJECT, user_id=USER) is None


def test_live_ticks_refuse_another_members_session(ports: tuple[MotionPorts, OpsDouble]) -> None:
    with pytest.raises(BusRefused):
        local.live_ticks(REF, project_id=PROJECT, user_id=uuid4())


def test_tick_pairs_come_from_the_driver_and_unknown_drivers_have_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from livebench.hardware import registries

    driver = SimpleNamespace(tick_pairs=lambda config: {"p1": (1, 2048.0, 10.0)})
    stub = SimpleNamespace(drivers=SimpleNamespace(get=lambda key: driver if key == "d" else None))
    monkeypatch.setattr(registries, "default_registries", lambda: stub)
    assert local.tick_pairs("d", object()) == {"p1": (1, 2048.0, 10.0)}
    assert local.tick_pairs("other", object()) == {}
