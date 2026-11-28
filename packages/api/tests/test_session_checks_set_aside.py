"""SOLUSDEV-330 P5b (decision 33) — the check ledger sets aside the rules that cannot apply to a
part (`session_checks.rule_applies`, `PartCheck.set_aside`; docs/api/bench-sessions.md §8,
"Rules that cannot apply").

A rule cannot apply when its needs name at least one channel quantity (`channels` and `each`) and
the part has no channel of any of them, streamed or declared. Its rows leave `unmet` and the
robot's `missing_signals`; the rule still runs and judges nothing, so `judged` does not move. The
real `SIGNAL_RULES` throughout. Pure but for the evaluator test and the route test.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Final, cast

from conftest import BOB, add_member, me
from fastapi import FastAPI
from fixtures.camera_part import CAMERA_CHANNELS
from httpx import AsyncClient
from solus_api.agent.tools.bench_session_tools import _check_summary
from solus_api.graph import kinds
from solus_api.graph.packet import RecentSample
from solus_api.graph.read_scope import visibility_attrs
from solus_api.livebench.findings.envelopes import Envelope
from solus_api.livebench.findings.measure_limits import MEASURE_SET_IN
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.findings.rules.rule_base import (
    FactNeed,
    Needs,
    SignalRule,
    WindowContext,
)
from solus_api.livebench.findings.session_check_types import PartCheck, SessionChecks
from solus_api.livebench.findings.session_checks import CheckLedger, rule_applies
from solus_api.livebench.sessions import SessionView
from sqlalchemy.ext.asyncio import AsyncEngine
from test_bench_checks_routes import ASSESSED, _checks_entity, _checks_get, _checks_project
from test_bench_checks_routes import _checks_session as _scsa_route_session
from test_needs_each import _TNE_ARM, _TNE_FULL_ROWS, _tne_limits
from test_rule_base import PART, PART_NAME, ROBOT, SESSION, arm_graph, at, context, series
from test_session_checks import _ScRule
from test_window_evaluator import (
    _arm,
    _bare_part,
    _CountingBuffer,
    _entity_row,
    _evaluator,
    _event_time,
    _feed,
    _maker,
)

#: the fixture camera's channels, named as a part with no role prefix streams them
_SCSA_CAMERA: Final = tuple(name for name, _, _ in CAMERA_CHANNELS)
#: the rules the fixture camera has no channel for (decision 33: 28 rows of 11 rules)
_SCSA_CAMERA_ASIDE: Final = (
    "body_lag",
    "command_exceeds_limit",
    "command_rate_exceeds_limit",
    "controller_reset_under_load",
    "current_over_rating",
    "rail_sag_correlated",
    "temp_trend_to_limit",
    "time_to_limit",
    "tracking_error_slip",
    "tracking_error_stall",
    "tracking_oscillation",
)
_SCSA_IMU: Final = tuple(f"imu.{axis}" for axis in ("accel_x", "accel_y", "accel_z")) + tuple(
    f"imu.{axis}" for axis in ("gyro_x", "gyro_y", "gyro_z")
)


def _scsa_window(
    channels: Sequence[str],
    *,
    envelopes: Mapping[str, Envelope] | None = None,
    declared: Sequence[str] = (),
) -> WindowContext:
    """A window streaming `channels` (ten samples each) with `declared` channels that have not
    streamed, held against `envelopes` only (none unless given)."""
    samples: dict[str, tuple[RecentSample, ...]] = {name: series([1.0] * 10) for name in channels}
    samples.update({name: () for name in declared})
    return context(samples, envelopes=envelopes or {}, graph=arm_graph())


def _scsa_check(window: WindowContext, rules: Sequence[SignalRule] = SIGNAL_RULES) -> PartCheck:
    ledger = CheckLedger()
    ledger.assess(window.graph, {PART: window}, rules, lambda _: ROBOT)
    (part,) = ledger.snapshot(SESSION, at(60.0)).parts
    return part


def _scsa_rows(part: PartCheck) -> set[tuple[str, str]]:
    return {(row.rule_id, row.name) for row in part.unmet}


def _scsa_aside(window: WindowContext) -> list[str]:
    return sorted(
        rule.rule_id for rule in SIGNAL_RULES if not rule_applies(rule.needs, window.samples)
    )


# ---------------------------------------------------------------------------- the test


def test_rule_applies_reads_the_parts_channels_in_either_mode() -> None:
    servo = {"servo.current": series([1.0])}
    camera = {name: series([1.0]) for name in _SCSA_CAMERA}
    out_of_range = next(rule for rule in SIGNAL_RULES if rule.rule_id == "sensor_out_of_range")

    assert rule_applies(Needs(), servo) is True
    assert rule_applies(Needs(channels=("current",)), servo) is True
    assert rule_applies(Needs(channels=("current",)), {"cam.brightness": ()}) is False
    assert rule_applies(out_of_range.needs, camera) is True  # through `each`
    assert rule_applies(Needs(facts=(FactNeed(name="x.limit", set_in="nowhere"),)), {}) is True
    assert rule_applies(Needs(relations=("mounts",)), {}) is True
    assert rule_applies(Needs(channels=("current",)), {"a.current": (), "b.current": ()}) is True
    assert rule_applies(Needs(channels=("position",)), {"servo.commanded_position": ()}) is False
    assert rule_applies(Needs(channels=("current",)), {"servo.current": ()}) is True  # declared


def test_rule_applies_reads_every_channel_field_of_needs() -> None:
    """A ratchet: a new field of `Needs` must be weighed here before it can bypass the test."""
    assert set(Needs.model_fields) == {"channels", "relations", "facts", "each"}


# ---------------------------------------------------------------------------- per part


def test_the_fixture_camera_keeps_only_its_two_limit_rows() -> None:
    window = _scsa_window(_SCSA_CAMERA[1:], declared=_SCSA_CAMERA[:1])
    part = _scsa_check(window)

    assert _scsa_aside(window) == list(_SCSA_CAMERA_ASIDE)
    assert part.set_aside == 11
    assert _scsa_rows(part) == {
        ("sensor_out_of_range", "brightness.limit"),
        ("sensor_out_of_range", "frame_rate.limit"),
    }
    assert {row.name: row.set_in for row in part.unmet} == {
        f"{q}.limit": MEASURE_SET_IN[q] for q in ("brightness", "frame_rate")
    }

    limited = _scsa_check(
        _scsa_window(_SCSA_CAMERA[1:], envelopes=_tne_limits(brightness=True, frame_rate=True))
    )
    assert limited.unmet == [] and limited.set_aside == 11
    judged = {f"{ref.quantity}.{ref.slot}" for ref in limited.references if ref.judged}
    assert judged == {"brightness.limit", "frame_rate.limit"}


def test_an_actuator_sets_aside_only_the_rules_it_has_no_channel_for() -> None:
    full = _scsa_check(context({name: series([1.0] * 10) for name in _TNE_ARM}))
    pinned = cast("list[list[str | None]]", _TNE_FULL_ROWS)
    kept = [row for row in pinned if row[0] != "command_rate_exceeds_limit"]

    assert full.set_aside == 1
    assert [[r.rule_id, r.kind, r.name, r.set_in, r.text] for r in full.unmet] == sorted(
        kept, key=lambda row: (row[0], row[1], row[2], row[4])
    )


def test_a_servo_streaming_only_its_position_keeps_the_rules_that_read_it() -> None:
    part = _scsa_check(_scsa_window(("servo3.position",)))

    assert part.set_aside == 10
    assert _scsa_rows(part) == {
        ("body_lag", "commanded_position"),
        ("body_lag", "mates_with"),
        ("body_lag", "mounts"),
        ("sensor_frozen", "commanded_position"),
        ("sensor_out_of_range", "position.limit"),
    }


def test_an_imu_keeps_only_the_temperature_rule_it_can_judge() -> None:
    plain = _scsa_check(_scsa_window(_SCSA_IMU))
    warm = _scsa_check(_scsa_window((*_SCSA_IMU, "imu.temperature")))

    assert (plain.set_aside, plain.unmet) == (13, [])
    assert warm.set_aside == 12
    assert _scsa_rows(warm) == {("temp_trend_to_limit", "temperature.limit")}


def test_a_lone_board_lacks_nothing_it_could_judge() -> None:
    lone = _scsa_check(_scsa_window(("a0",)))
    board = _scsa_check(_scsa_window(("board.reset_count",)))

    assert (lone.set_aside, lone.unmet) == (13, [])
    assert {row.text for row in board.unmet if row.rule_id == "controller_reset_under_load"} >= {
        "current channel"
    }
    assert ("controller_reset_under_load", "current.nominal") in _scsa_rows(board)
    assert board.set_aside == 12


def test_a_declared_channel_that_has_not_streamed_counts_as_had() -> None:
    bare = _scsa_check(_scsa_window(("servo3.position",)))
    declared = _scsa_check(_scsa_window(("servo3.position",), declared=("servo3.current",)))

    assert (bare.set_aside, declared.set_aside) == (10, 3)
    assert ("time_to_limit", "current.limit") in _scsa_rows(declared)
    assert ("time_to_limit", "current.limit") not in _scsa_rows(bare)


def test_a_set_aside_rule_returns_when_its_channel_streams() -> None:
    ledger = CheckLedger()
    first = _scsa_window(("servo3.position",))
    ledger.assess(first.graph, {PART: first}, SIGNAL_RULES, lambda _: ROBOT)
    (before,) = ledger.snapshot(SESSION, at(1.0)).parts
    lines_before = ledger.missing_lines(ROBOT) or []

    grown = _scsa_window(("servo3.position", "servo3.current"))
    ledger.assess(grown.graph, {PART: grown}, SIGNAL_RULES, lambda _: ROBOT)
    assert ledger.changed() is True
    (after,) = ledger.snapshot(SESSION, at(2.0)).parts
    lines_after = ledger.missing_lines(ROBOT) or []

    assert (before.set_aside, after.set_aside) == (10, 3)
    returned = {row.rule_id for row in after.unmet} - {row.rule_id for row in before.unmet}
    assert {"current_over_rating", "time_to_limit", "tracking_error_stall"} <= returned
    assert f"{PART_NAME}: current.limit (set it in" not in " ".join(lines_before)
    gained = set(lines_after) - set(lines_before)
    assert gained and all(line.startswith(f"{PART_NAME}: ") for line in gained)
    assert any("current.limit" in line for line in gained)


def test_a_rule_that_reads_no_channel_is_never_set_aside() -> None:
    rules = (
        _ScRule("open", Needs()),
        _ScRule("related", Needs(relations=("mounts",))),
        _ScRule("stated", Needs(facts=(FactNeed(name="x.limit", set_in="nowhere"),))),
    )
    part = _scsa_check(_scsa_window(("a0",)), rules)

    assert part.set_aside == 0
    assert {row.rule_id for row in part.unmet} == {"related", "stated"}


def test_set_aside_counts_any_rule_and_never_raises() -> None:
    """A rule with no id still counts (the wire carries no id), and more rules than the wire's
    bound are counted to it: the ledger never raises."""
    nameless = _scsa_check(_scsa_window(("a0",)), (_ScRule("", Needs(channels=("none",))),))
    many = [_ScRule(f"r{n:03}", Needs(channels=(f"none{n}",))) for n in range(300)]
    crowded = _scsa_check(_scsa_window(("a0",)), many)

    assert (nameless.set_aside, nameless.unmet) == (1, [])
    assert (crowded.set_aside, crowded.unmet) == (256, [])


def test_judged_is_the_same_with_and_without_the_rules_set_aside() -> None:
    """A set-aside rule lacks its channels and judges nothing: the references read the same when
    only the rules that apply are handed to the ledger."""
    for window in (
        _scsa_window(_SCSA_CAMERA[1:], envelopes=_tne_limits(brightness=True, frame_rate=True)),
        context({name: series([1.0] * 10) for name in _TNE_ARM}),
    ):
        applying = [rule for rule in SIGNAL_RULES if rule_applies(rule.needs, window.samples)]
        every, only = _scsa_check(window), _scsa_check(window, applying)
        assert every.references == only.references
        assert every.unmet == only.unmet and only.set_aside == 0


# ---------------------------------------------------------------------------- the readers agree


def test_missing_lines_name_the_rows_the_checks_list() -> None:
    window = _scsa_window(_SCSA_CAMERA[1:])
    ledger = CheckLedger()
    ledger.assess(window.graph, {PART: window}, SIGNAL_RULES, lambda _: ROBOT)
    (part,) = ledger.snapshot(SESSION, at(1.0)).parts

    lines = ledger.missing_lines(ROBOT)

    assert lines == sorted(f"{PART_NAME}: {row.text}" for row in part.unmet)
    assert lines is not None and len(lines) == 2
    for quantity in ("commanded_position", "current", "voltage", "temperature"):
        assert not any(quantity in line for line in lines)


def test_sols_summary_counts_only_the_needs_that_apply() -> None:
    part = _scsa_check(_scsa_window(_SCSA_CAMERA[1:]))
    assert _check_summary(part)["unmet"] == 2


async def test_a_camera_robots_missing_signals_hold_only_its_limit_lines(
    engine: AsyncEngine,
) -> None:
    """Under the evaluator, on the real database: a part under a robot streams the camera's
    measures. Its robot's `missing_signals` are the two limit lines, and the session's checks
    count the 11 rules set aside. (A real camera is its own root and gets no such list: this
    proves the one filter every reader shares.)"""
    maker = _maker(engine)
    project, arm = await _arm(maker)
    bare = await _bare_part(maker, project)
    buffer = _CountingBuffer()
    for quantity, unit in (("frame_rate", "Hz"), ("brightness", "%")):
        await _feed(buffer, project, bare, f"bare.{quantity}", unit, [30.0] * 20, start=0.0)
    signatures = [float(n) for n in range(20)]  # a moving picture: nothing frozen
    await _feed(buffer, project, bare, "bare.frame_signature", "id", signatures, start=0.0)
    streams = {f"bare.{q}": _event_time(0) for q in ("frame_rate", "brightness", "frame_signature")}
    received: list[SessionChecks] = []
    view = SessionView(
        project, uuid.uuid4(), arm.robot, None, {bare: streams}, checks=received.append
    )

    assert await _evaluator(maker, buffer).tick(view) == []

    missing = (await _entity_row(maker, arm.robot)).attrs["missing_signals"]
    assert missing == sorted(
        f"bare servo: {q}.limit (set it in {MEASURE_SET_IN[q]})"
        for q in ("brightness", "frame_rate")
    )
    (checks,) = received
    (part,) = checks.parts
    assert part.set_aside == 11


# ---------------------------------------------------------------------------- who sees it


async def test_a_hidden_parts_check_is_absent_for_a_teammate_set_aside_included(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str], app: FastAPI
) -> None:
    owner, team, project = await _checks_project(client, alice_headers)
    await me(client, bob_headers)
    await add_member(client, alice_headers, bob_headers, BOB, team)
    robot = await _checks_entity(app, project, kinds.PHYSICAL_ROBOT, "arm")
    shown = await _checks_entity(app, project, kinds.PART, "servo")
    kept_out = visibility_attrs(in_graph=False, onboarded_by=uuid.UUID(owner))
    hidden = await _checks_entity(app, project, kinds.PART, "prototype camera", **kept_out)
    session_id = await _scsa_route_session(app, project, robot, owner)
    stored = SessionChecks(
        session_id=session_id,
        parts=[
            PartCheck(part_id=shown, root_id=robot, set_aside=1),
            PartCheck(part_id=hidden, root_id=robot, set_aside=11),
        ],
        assessed_at=ASSESSED,
    )
    app.state.bench_sessions.note_checks(uuid.UUID(project), session_id, stored)

    theirs = await _checks_get(client, bob_headers, project, session_id)
    hers = await _checks_get(client, alice_headers, project, session_id)

    assert theirs.status_code == 200, theirs.text
    assert [(p["part_id"], p["set_aside"]) for p in theirs.json()["data"]["parts"]] == [
        (str(shown), 1)
    ]
    assert str(hidden) not in theirs.text and "prototype" not in theirs.text
    assert hers.json()["data"] == stored.model_dump(mode="json")
    assert [p["set_aside"] for p in hers.json()["data"]["parts"]] == [1, 11]
