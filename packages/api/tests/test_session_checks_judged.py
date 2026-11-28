"""SOLUSDEV-330 P2 review (S2, entry 7) — `CheckReference.judged`: which of the bounds a part is
held against a rule compares the part's present reading with.

A part's checks list every bound of every envelope, whether or not a rule reads it. `judged` is
true only on a bound some rule states in its `judges` while that rule lacks nothing for the part:
there, and nowhere else, no finding means the reading is inside the bound. A voltage, a torque, a
measured velocity and a temperature have a limit no rule compares the reading with, so their
references are never marked. Pure but for the last test, which runs the real evaluator against
the database.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

import pytest
from pydantic import ValidationError
from solus_api.checkers.interface import Severity
from solus_api.graph.packet import RecentSample
from solus_api.livebench.findings.envelopes import Envelope
from solus_api.livebench.findings.measured_bands import MeasuredBand
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.findings.rules.rule_base import (
    Needs,
    RuleHit,
    SignalRule,
    WindowContext,
    fact_need,
)
from solus_api.livebench.findings.session_check_types import (
    CheckReference,
    PartCheck,
    SessionChecks,
)
from solus_api.livebench.findings.session_checks import CheckLedger
from solus_api.livebench.sessions import SessionView
from solus_contracts.relations import MatrixCell
from sqlalchemy.ext.asyncio import AsyncEngine
from test_rule_base import PART, ROBOT, SESSION, at, context, envelope_of
from test_window_evaluator import _arm, _CountingBuffer, _evaluator, _event_time, _feed, _maker

_SCJ_POSITION = envelope_of("position", "deg", warn=(-120.0, 120.0), limit=(-150.0, 150.0))
_SCJ_VOLTAGE = envelope_of("voltage", "V", warn=(6.24, 8.16), limit=(6.0, 8.4))
_SCJ_CURRENT = envelope_of("current", "A", nominal=(None, 1.0), warn=(None, 1.6), limit=(None, 2.0))


class _ScjRule:
    """A rule double: what it needs and the bounds it says it judges; it never hits."""

    matrix_cell: MatrixCell | None = None

    def __init__(self, rule_id: str, needs: Needs, judges: tuple[str, ...]) -> None:
        self.rule_id, self.needs, self.judges = rule_id, needs, judges

    def severity(self, evidence: Mapping[str, Any]) -> Severity:
        return Severity.WARNING

    def evaluate(self, ctx: WindowContext) -> list[RuleHit]:
        return []


def _scj_series(unit: str | None = None) -> tuple[RecentSample, ...]:
    return tuple(RecentSample(timestamp=at(i / 2.0), value=1.0, unit=unit) for i in range(4))


def _scj_window(channels: Sequence[str], envelopes: Mapping[str, Envelope]) -> WindowContext:
    """A window that streams `channels` and is held against `envelopes` only."""
    return context({name: _scj_series() for name in channels}, envelopes=envelopes)


def _scj_assessed(
    ledger: CheckLedger, window: WindowContext, rules: Sequence[SignalRule] = SIGNAL_RULES
) -> PartCheck:
    ledger.assess(window.graph, {PART: window}, rules, lambda _: ROBOT)
    (part,) = ledger.snapshot(SESSION, at(60.0)).parts
    return part


def _scj_judged(part: PartCheck) -> dict[tuple[str | None, str], bool]:
    """(quantity, slot) -> `judged`, of each reference of the part."""
    return {(ref.quantity, ref.slot): ref.judged for ref in part.references}


def _scj_checked(
    channels: Sequence[str],
    envelopes: Mapping[str, Envelope],
    rules: Sequence[SignalRule] = SIGNAL_RULES,
) -> dict[tuple[str | None, str], bool]:
    return _scj_judged(_scj_assessed(CheckLedger(), _scj_window(channels, envelopes), rules))


# ---------------------------------------------------------------------------- the real rules


def test_a_position_limit_is_judged_and_a_voltage_limit_no_rule_reads_is_not() -> None:
    """The finding's own case: a part with a voltage and a position limit that streams voltage,
    current and position. The position reading is compared with its limit
    (`sensor_out_of_range`); no rule compares the voltage with its limit."""
    judged = _scj_checked(
        ("servo3.voltage", "servo3.current", "servo3.position"),
        {"voltage": _SCJ_VOLTAGE, "position": _SCJ_POSITION},
    )

    assert judged == {
        ("position", "limit"): True,
        ("position", "warn"): False,
        ("voltage", "limit"): False,
        ("voltage", "warn"): False,
    }


def test_a_current_limit_is_judged_and_its_warn_and_nominal_are_not() -> None:
    """`current_over_rating` compares the current with the rating. The warn and nominal bounds
    are read only together with something else (a stall, a slip, a sag), never on their own."""
    judged = _scj_checked(("servo3.current",), {"current": _SCJ_CURRENT})

    assert judged == {
        ("current", "limit"): True,
        ("current", "warn"): False,
        ("current", "nominal"): False,
    }


def test_a_temperature_limit_only_a_forecast_reads_is_not_judged() -> None:
    """`temp_trend_to_limit` and `time_to_limit` lack nothing here, and both only forecast: a
    temperature steady above its limit raises nothing, so its limit is not judged."""
    temperature = envelope_of("temperature", "degC", warn=(None, 56.0), limit=(None, 70.0))

    judged = _scj_checked(
        ("servo3.temperature", "servo3.current"),
        {"temperature": temperature, "current": _SCJ_CURRENT},
    )

    assert judged[("temperature", "limit")] is False
    assert judged[("temperature", "warn")] is False
    assert judged[("current", "limit")] is True


def test_a_velocity_and_a_torque_limit_are_not_judged() -> None:
    """Only the commanded velocity is compared with the velocity limit, never the measured one,
    and nothing reads a torque limit: neither reference is marked, with every command rule's
    needs met."""
    judged = _scj_checked(
        ("servo3.velocity", "servo3.commanded_velocity", "servo3.torque"),
        {
            "velocity": envelope_of("velocity", "deg/s", limit=(None, 90.0)),
            "torque": envelope_of("torque", "N·m", limit=(None, 2.0)),
        },
    )

    assert judged == {("velocity", "limit"): False, ("torque", "limit"): False}


@pytest.mark.parametrize(
    "channels",
    [
        ("servo3.current",),  # no position channel at all
        ("servo3.commanded_position",),  # the command is compared, the reading is not there
        ("a.position", "b.position"),  # two: which one is meant is not known
    ],
)
def test_a_limit_is_not_judged_while_its_rule_lacks_the_channel(channels: tuple[str, ...]) -> None:
    """`sensor_out_of_range` cannot run without the one position channel, so the position limit
    the part is held against is listed and not judged."""
    judged = _scj_checked(channels, {"position": _SCJ_POSITION})

    assert judged == {("position", "limit"): False, ("position", "warn"): False}


def test_a_measured_band_reference_is_never_marked() -> None:
    """A channel's measured band and rate name no quantity bound a rule states: not marked."""
    band = MeasuredBand(lo=1.0, hi=3.0, hz=2.0, unit="V", n=40, run_id=SESSION, measured_at=at(0.0))
    window = _scj_window(("a0", "servo3.position"), {"position": _SCJ_POSITION})
    part = _scj_assessed(CheckLedger(), replace(window, bands={"a0": band}))

    marks = {
        (ref.channel, ref.quantity, ref.slot, ref.source): ref.judged for ref in part.references
    }
    assert marks == {
        ("a0", None, "nominal", "measured"): False,
        ("a0", None, "rate", "measured"): False,
        ("servo3.position", "position", "limit", "config"): True,
        ("servo3.position", "position", "warn", "derived"): False,
    }


# ---------------------------------------------------------------------------- what a rule states


def test_the_ledger_marks_what_a_rule_says_it_judges_and_only_while_it_lacks_nothing() -> None:
    """The mark comes from the rule's own `judges` and its needs: a rule that judges the voltage
    limit marks it; the same rule lacking a relation marks nothing; no rule marks nothing."""
    channels, envelopes = ("servo3.voltage",), {"voltage": _SCJ_VOLTAGE}
    held = Needs(channels=("voltage",), facts=(fact_need("voltage", "limit"),))
    lacking = held.model_copy(update={"relations": ("powers",)})

    with_rule = _scj_checked(channels, envelopes, (_ScjRule("holds", held, ("voltage.limit",)),))
    unmet_rule = _scj_checked(
        channels, envelopes, (_ScjRule("holds", lacking, ("voltage.limit",)),)
    )
    no_rule = _scj_checked(channels, envelopes, ())

    assert with_rule == {("voltage", "limit"): True, ("voltage", "warn"): False}
    assert unmet_rule == {("voltage", "limit"): False, ("voltage", "warn"): False}
    assert no_rule == {("voltage", "limit"): False, ("voltage", "warn"): False}


def test_one_rule_lacking_a_need_does_not_unmark_a_bound_another_rule_judges() -> None:
    """Two rules state the same bound: it is judged as long as one of them lacks nothing."""
    held = Needs(channels=("voltage",), facts=(fact_need("voltage", "limit"),))
    lacking = held.model_copy(update={"relations": ("powers",)})
    rules = (
        _ScjRule("lacks", lacking, ("voltage.limit",)),
        _ScjRule("holds", held, ("voltage.limit",)),
    )

    judged = _scj_checked(("servo3.voltage",), {"voltage": _SCJ_VOLTAGE}, rules)

    assert judged[("voltage", "limit")] is True


def test_a_bound_with_no_single_channel_is_not_judged_whatever_a_rule_states() -> None:
    """A rule that states a bound and names no channel need still judges nothing where the
    quantity has no one channel: there is no reading to compare."""
    careless = _ScjRule("careless", Needs(), ("voltage.limit", "voltage.warn"))

    silent = _scj_checked(("servo3.current",), {"voltage": _SCJ_VOLTAGE}, (careless,))
    streaming = _scj_checked(("servo3.voltage",), {"voltage": _SCJ_VOLTAGE}, (careless,))

    assert silent == {("voltage", "limit"): False, ("voltage", "warn"): False}
    assert streaming == {("voltage", "limit"): True, ("voltage", "warn"): True}


# ---------------------------------------------------------------------------- over a session


def test_a_limit_turns_judged_when_its_channel_starts_to_stream() -> None:
    """The limit is listed from the first window and judged from the window that brings the
    position channel: the ledger assesses the part again and says it changed."""
    ledger = CheckLedger()
    envelopes = {"position": _SCJ_POSITION}

    before = _scj_judged(_scj_assessed(ledger, _scj_window(("servo3.current",), envelopes)))
    grown = _scj_window(("servo3.current", "servo3.position"), envelopes)
    ledger.assess(grown.graph, {PART: grown}, SIGNAL_RULES, lambda _: ROBOT)
    changed = ledger.changed()
    after = _scj_judged(_scj_assessed(ledger, grown))

    assert before[("position", "limit")] is False
    assert changed is True
    assert after[("position", "limit")] is True


def test_a_limit_stated_mid_session_is_listed_and_judged_from_then_on() -> None:
    """A part that streams its position with no limit has no reference to mark; once the limit
    is stated the reference is there and judged."""
    ledger = CheckLedger()
    channels = ("servo3.position",)

    before = _scj_judged(_scj_assessed(ledger, _scj_window(channels, {})))
    after = _scj_judged(_scj_assessed(ledger, _scj_window(channels, {"position": _SCJ_POSITION})))

    assert before == {}
    assert after == {("position", "limit"): True, ("position", "warn"): False}


# ---------------------------------------------------------------------------- the wire


def test_judged_is_an_added_field_that_reads_false_when_it_is_not_given() -> None:
    """Additive on the wire: a reference built without it is not judged, the dump carries the
    key, and the model still refuses a field it does not know."""
    reference = CheckReference(
        channel="servo3.voltage", quantity="voltage", slot="limit", source="config"
    )

    assert reference.judged is False
    assert reference.model_dump(mode="json")["judged"] is False
    assert CheckReference.model_validate(
        {"slot": "limit", "source": "config", "judged": True}
    ).judged
    with pytest.raises(ValidationError):
        CheckReference.model_validate({"slot": "limit", "source": "config", "checked": True})
    with pytest.raises(ValidationError):
        CheckReference.model_validate({"slot": "limit", "source": "config", "judged": None})


# ---------------------------------------------------------------------------- through the evaluator


async def test_the_evaluator_hands_a_session_which_of_its_limits_are_judged(
    engine: AsyncEngine,
) -> None:
    """The finding's scenario on the real evaluator, rules and database. A servo of the fake arm
    reads 14 V against its 8.4 V limit and 75 degC against its 70 degC limit: no rule raises
    anything, and its checks say those two limits are not judged. Its position and current
    limits are judged."""
    maker = _maker(engine)
    project, arm = await _arm(maker)
    servo = arm.parts[2]
    buffer = _CountingBuffer()
    steady = {
        "position": ("deg", 10.0),
        "current": ("A", 0.5),
        "voltage": ("V", 14.0),
        "temperature": ("degC", 75.0),
    }
    for quantity, (unit, value) in steady.items():
        await _feed(buffer, project, servo, f"servo3.{quantity}", unit, [value] * 20, start=0.0)
    received: list[SessionChecks] = []
    streams = {f"servo3.{quantity}": _event_time(0) for quantity in steady}
    view = SessionView(
        project, uuid.uuid4(), arm.robot, None, {servo: streams}, checks=received.append
    )

    raised = await _evaluator(maker, buffer).tick(view)

    assert raised == []
    (checks,) = received
    (part,) = checks.parts
    assert _scj_judged(part) == {
        ("position", "limit"): True,
        ("position", "warn"): False,
        ("current", "limit"): True,
        ("current", "warn"): False,
        ("current", "nominal"): False,
        ("voltage", "limit"): False,
        ("voltage", "warn"): False,
        ("temperature", "limit"): False,
        ("temperature", "warn"): False,
    }
