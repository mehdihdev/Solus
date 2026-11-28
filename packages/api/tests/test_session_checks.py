"""SOLUSDEV-330 P1-07 — the session check ledger (`livebench/findings/session_checks.py`): what
the window evaluator could and could not check for each part of a session, as
`GET /bench/sessions/{id}/checks` answers it, and the robot's `missing_signals` written from it.

The ledger is a display structure: its caps are a wire bound, so it sorts and cuts, and never
raises. Pure but for `write_missing_signals`, which runs against the real database.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest
from solus_api.checkers.interface import Severity
from solus_api.graph import kinds
from solus_api.graph.packet import RecentSample
from solus_api.livebench.findings.measured_bands import MeasuredBand
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.findings.rules.rule_base import (
    FactNeed,
    Needs,
    RuleHit,
    WindowContext,
    unmet,
)
from solus_api.livebench.findings.session_check_types import PartCheck, SessionChecks
from solus_api.livebench.findings.session_checks import (
    MAX_MISSING_SIGNALS,
    CheckLedger,
    rule_applies,
    visible_checks,
    write_missing_signals,
)
from solus_api.livebench.sessions import SessionView
from solus_api.models import Domain, GraphEntity, Project, Team
from solus_api.services.solus_graph import lock_project
from solus_contracts.relations import MatrixCell
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_rule_base import (
    PART,
    PART_NAME,
    ROBOT,
    SESSION,
    arm_graph,
    at,
    context,
    envelope_of,
    node,
)
from test_window_evaluator import (
    _LOGGER,
    WALL,
    _arm,
    _bare_part,
    _Counted,
    _CountingBuffer,
    _entity_row,
    _evaluator,
    _event_time,
    _feed,
    _Heard,
    _maker,
    _session_findings,
    _session_view,
    _stall,
    _streams,
)

_SC_OTHER = uuid.UUID(int=41)
_SC_LONE = uuid.UUID(int=42)
_SC_RUN = uuid.UUID(int=90)


class _ScRule:
    """A rule double: an id and what it needs; it never hits and judges no bound."""

    matrix_cell: MatrixCell | None = None
    judges: tuple[str, ...] = ()

    def __init__(self, rule_id: str, needs: Needs) -> None:
        self.rule_id, self.needs = rule_id, needs

    def severity(self, evidence: Mapping[str, Any]) -> Severity:
        return Severity.WARNING

    def evaluate(self, ctx: WindowContext) -> list[RuleHit]:
        return []


def _sc_series(count: int = 4, unit: str | None = None) -> tuple[RecentSample, ...]:
    return tuple(
        RecentSample(timestamp=at(index / 2.0), value=1.0, unit=unit) for index in range(count)
    )


def _sc_band(*, hz: float | None = 2.0, unit: str | None = "V") -> MeasuredBand:
    return MeasuredBand(lo=1.0, hi=3.0, hz=hz, unit=unit, n=40, run_id=_SC_RUN, measured_at=at(0.0))


def _sc_window(
    samples: Mapping[str, tuple[RecentSample, ...]],
    *,
    bands: Mapping[str, MeasuredBand] | None = None,
    **over: Any,
) -> WindowContext:
    """A part's window with no envelope and no band unless given."""
    over.setdefault("envelopes", {})
    return replace(context(samples, **over), bands=bands or {})


def _sc_to_robot(_: uuid.UUID) -> uuid.UUID:
    return ROBOT


def _sc_refs(part: PartCheck) -> set[tuple[str | None, str | None, str, str]]:
    return {(ref.channel, ref.quantity, ref.slot, ref.source) for ref in part.references}


def _sc_wanting(count: int, rule_id: str = "wanting") -> _ScRule:
    """A rule that needs `count` facts nothing states."""
    facts = tuple(FactNeed(name=f"{rule_id}.{n:03}", set_in="nowhere") for n in range(count))
    return _ScRule(rule_id, Needs(facts=facts))


# ---------------------------------------------------------------------------- assess, snapshot


def test_assess_gives_a_parts_channels_references_and_unmet_needs() -> None:
    """One `PartCheck` a part: its channels with their units, each reference by slot and source
    (a quantity's bounds and rate from its envelope, a channel's measured band and rate), and
    one row per need a rule lacks, its text exactly `rule_base.unmet`'s."""
    samples = {
        "servo3.current": _sc_series(unit="A"),
        "servo3.position": _sc_series(),
        "a0": _sc_series(unit="V"),
    }
    current = envelope_of(
        "current", "A", nominal=(None, 1.0), warn=(None, 1.6), limit=(None, 2.0), expected_hz=20.0
    )
    window = _sc_window(samples, envelopes={"current": current}, bands={"a0": _sc_band()})
    ledger = CheckLedger()

    ledger.assess(window.graph, {PART: window}, SIGNAL_RULES, _sc_to_robot)
    checks = ledger.snapshot(SESSION, at(60.0))

    assert (checks.session_id, checks.assessed_at, checks.truncated) == (SESSION, at(60.0), False)
    (part,) = checks.parts
    assert (part.part_id, part.root_id, part.truncated, part.rules_skipped) == (
        PART,
        ROBOT,
        False,
        0,
    )
    assert [(channel.name, channel.unit) for channel in part.channels] == [
        ("a0", "V"),
        ("servo3.current", "A"),
        ("servo3.position", None),
    ]
    assert _sc_refs(part) == {
        ("servo3.current", "current", "nominal", "config"),
        ("servo3.current", "current", "warn", "derived"),
        ("servo3.current", "current", "limit", "config"),
        ("servo3.current", "current", "rate", "learned"),
        ("a0", None, "nominal", "measured"),
        ("a0", None, "rate", "measured"),
    }
    for rule in SIGNAL_RULES:  # a rule set aside (P5b, decision 33) lists no row
        rows = [row for row in part.unmet if row.rule_id == rule.rule_id]
        applies = rule_applies(rule.needs, window.samples)
        wanted = sorted(unmet(rule.needs, window)) if applies else []
        assert sorted(row.text for row in rows) == wanted, rule.rule_id
    assert part.set_aside == 3  # command_exceeds_limit, command_rate_exceeds_limit, temp_trend
    kinds_named = {(row.kind, row.name, row.set_in is not None) for row in part.unmet}
    assert ("channel", "voltage", False) in kinds_named
    assert ("relation", "mates_with", False) in kinds_named
    assert ("fact", "position.limit", True) in kinds_named


def test_a_measured_band_is_one_reference_where_the_envelope_already_names_it() -> None:
    """A band on a quantity's channel is that quantity's nominal (source `measured`), said once;
    under a nominal somebody stated it is no reference at all (nothing is judged against it)."""
    samples = {"servo3.voltage": _sc_series(unit="V"), "servo3.current": _sc_series(unit="A")}
    envelopes = {
        "voltage": envelope_of(
            "voltage", "V", nominal=(1.0, 3.0), expected_hz=2.0, source="measured"
        ),
        "current": envelope_of("current", "A", nominal=(None, 1.0)),
    }
    measured_rate = {**envelopes["voltage"].bounds_source, "expected_hz": "measured"}
    envelopes["voltage"] = envelopes["voltage"].model_copy(update={"bounds_source": measured_rate})
    bands = {"servo3.voltage": _sc_band(), "servo3.current": _sc_band(hz=None, unit="A")}
    window = _sc_window(samples, envelopes=envelopes, bands=bands)
    ledger = CheckLedger()

    ledger.assess(window.graph, {PART: window}, (), _sc_to_robot)
    (part,) = ledger.snapshot(SESSION, at(1.0)).parts

    assert _sc_refs(part) == {
        ("servo3.voltage", "voltage", "nominal", "measured"),
        ("servo3.voltage", "voltage", "rate", "measured"),
        ("servo3.current", "current", "nominal", "config"),
    }


def test_a_part_is_assessed_at_its_first_samples_and_again_when_its_channels_grow() -> None:
    """A window with no sample assesses nothing. A later packet that brings a channel a rule
    needed drops that need; a window that brings nothing new changes nothing."""
    ledger = CheckLedger()
    silent = _sc_window({"servo3.position": ()})
    ledger.assess(silent.graph, {PART: silent}, SIGNAL_RULES, _sc_to_robot)
    assert ledger.changed() is False
    assert ledger.snapshot(SESSION, at(0.0)) == SessionChecks(session_id=SESSION)
    assert ledger.roots() == () and ledger.missing_lines(ROBOT) is None

    command = {"servo3.commanded_position": _sc_series(), "servo3.position": _sc_series()}
    first = _sc_window(command)  # the tracking rules read the command: they apply
    ledger.assess(first.graph, {PART: first}, SIGNAL_RULES, _sc_to_robot)
    assert ledger.changed() is True
    (before,) = ledger.snapshot(SESSION, at(1.0)).parts
    assert ledger.changed() is False  # a snapshot is what the change was for

    grown = _sc_window({**command, "servo3.current": _sc_series(unit="A")})
    ledger.assess(grown.graph, {PART: grown}, SIGNAL_RULES, _sc_to_robot)
    assert ledger.changed() is True
    (after,) = ledger.snapshot(SESSION, at(2.0)).parts
    ledger.assess(grown.graph, {PART: grown}, SIGNAL_RULES, _sc_to_robot)

    assert "current channel" in {row.text for row in before.unmet}
    assert "current channel" not in {row.text for row in after.unmet}
    assert [channel.name for channel in before.channels] == [
        "servo3.commanded_position",
        "servo3.position",
    ]
    assert [channel.name for channel in after.channels] == [
        "servo3.commanded_position",
        "servo3.current",
        "servo3.position",
    ]
    assert ledger.changed() is False


def test_a_part_is_assessed_again_when_what_it_is_held_against_changes() -> None:
    """A baseline set mid-session gives the part a measured band on the channels it already
    streams: the next window shows the new references. The same window again changes nothing."""
    ledger = CheckLedger()
    samples = {"a0": _sc_series(unit="V")}
    bare = _sc_window(samples)
    ledger.assess(bare.graph, {PART: bare}, SIGNAL_RULES, _sc_to_robot)
    (before,) = ledger.snapshot(SESSION, at(1.0)).parts
    assert _sc_refs(before) == set()

    banded = _sc_window(samples, bands={"a0": _sc_band()})
    ledger.assess(banded.graph, {PART: banded}, SIGNAL_RULES, _sc_to_robot)
    assert ledger.changed() is True
    (after,) = ledger.snapshot(SESSION, at(2.0)).parts
    assert _sc_refs(after) == {
        ("a0", None, "nominal", "measured"),
        ("a0", None, "rate", "measured"),
    }

    ledger.assess(banded.graph, {PART: banded}, SIGNAL_RULES, _sc_to_robot)
    assert ledger.changed() is False  # nothing changed: no new snapshot


def test_a_limit_stated_mid_session_drops_its_unmet_need_and_its_missing_line() -> None:
    """A config nominal added while the part streams the same channels is a new reference, its
    fact need is met, and the robot's `missing_signals` lose that line."""
    ledger = CheckLedger()
    samples = {"servo3.current": _sc_series(unit="A")}
    bare = _sc_window(samples)
    ledger.assess(bare.graph, {PART: bare}, SIGNAL_RULES, _sc_to_robot)
    (before,) = ledger.snapshot(SESSION, at(1.0)).parts
    lines_before = ledger.missing_lines(ROBOT)
    need = "current.nominal"
    assert need in {row.name for row in before.unmet if row.kind == "fact"}

    stated = {"current": envelope_of("current", "A", nominal=(None, 1.0))}
    configured = _sc_window(samples, envelopes=stated)
    ledger.assess(configured.graph, {PART: configured}, SIGNAL_RULES, _sc_to_robot)
    (after,) = ledger.snapshot(SESSION, at(2.0)).parts

    assert ("servo3.current", "current", "nominal", "config") in _sc_refs(after)
    assert need not in {row.name for row in after.unmet if row.kind == "fact"}
    lines_after = ledger.missing_lines(ROBOT)
    assert lines_before is not None and lines_after is not None
    assert not any(need in line for line in lines_after)
    assert set(lines_after) < set(lines_before)


def test_note_skipped_counts_a_parts_rule_runs_left_out_on_the_cpu_budget() -> None:
    """`rules_skipped` is the count since the session started, per part; a part never skipped
    reads 0, and a skip of a part not assessed yet adds no part."""
    window = _sc_window({"servo3.position": _sc_series()})
    windows = {PART: window, _SC_OTHER: replace(window, part_id=_SC_OTHER)}
    ledger = CheckLedger()
    ledger.assess(window.graph, windows, (), _sc_to_robot)
    ledger.snapshot(SESSION, at(1.0))

    ledger.note_skipped(PART)
    ledger.note_skipped(PART)
    ledger.note_skipped(_SC_LONE)

    assert ledger.changed() is True
    checks = ledger.snapshot(SESSION, at(2.0))
    assert {part.part_id: part.rules_skipped for part in checks.parts} == {PART: 2, _SC_OTHER: 0}


def test_a_channel_is_listed_once_it_streams_and_keeps_the_unit_it_stated() -> None:
    """A channel the config declares is a key of the window before it streams: it is listed only
    once it has a sample, with its unit when a sample states one, and stays listed while silent."""
    ledger = CheckLedger()
    declared = _sc_window({"servo3.position": _sc_series(), "servo3.current": ()})
    ledger.assess(declared.graph, {PART: declared}, (), _sc_to_robot)
    (before,) = ledger.snapshot(SESSION, at(1.0)).parts

    streaming = _sc_window({"servo3.position": (), "servo3.current": _sc_series(unit="amps")})
    ledger.assess(streaming.graph, {PART: streaming}, (), _sc_to_robot)
    (after,) = ledger.snapshot(SESSION, at(2.0)).parts

    assert [(channel.name, channel.unit) for channel in before.channels] == [
        ("servo3.position", None)
    ]
    assert [(channel.name, channel.unit) for channel in after.channels] == [
        ("servo3.current", "A"),  # the canonical spelling
        ("servo3.position", None),
    ]


def test_note_dropped_fills_off_unit_and_future() -> None:
    """The channels whose samples were set aside, by reason, sorted and each once; a part shows
    them once it is assessed."""
    ledger = CheckLedger()
    ledger.note_dropped(PART, "servo3.current", "off_unit")
    ledger.note_dropped(PART, "servo3.voltage", "future")
    ledger.note_dropped(PART, "a0", "off_unit")
    ledger.note_dropped(PART, "a0", "off_unit")
    assert ledger.snapshot(SESSION, at(0.0)).parts == []  # nothing assessed yet

    window = _sc_window({"servo3.position": _sc_series()})
    ledger.assess(window.graph, {PART: window}, (), _sc_to_robot)
    (part,) = ledger.snapshot(SESSION, at(1.0)).parts
    assert (part.dropped.off_unit, part.dropped.future) == (
        ["a0", "servo3.current"],
        ["servo3.voltage"],
    )

    ledger.note_dropped(PART, "servo3.position", "future")
    assert ledger.changed() is True
    (later,) = ledger.snapshot(SESSION, at(2.0)).parts
    assert later.dropped.future == ["servo3.position", "servo3.voltage"]


# ---------------------------------------------------------------------------- missing lines


def test_missing_lines_are_a_roots_sorted_part_lines() -> None:
    """`<label>: <need>` for every assessed part under the root, sorted and each once; another
    root's parts are another list, and a root nothing was assessed under has none."""
    graph = arm_graph(entities=[node(_SC_OTHER, "servo 4 (joint 4)"), node(_SC_LONE, "lone board")])
    samples = {"servo3.position": _sc_series()}
    windows = {
        part: _sc_window(samples, graph=graph, part=part) for part in (PART, _SC_OTHER, _SC_LONE)
    }
    roots = {PART: ROBOT, _SC_OTHER: ROBOT, _SC_LONE: _SC_LONE}
    ledger = CheckLedger()

    ledger.assess(graph, windows, SIGNAL_RULES, roots.__getitem__)
    robot_lines, lone_lines = ledger.missing_lines(ROBOT), ledger.missing_lines(_SC_LONE)

    assert ledger.roots() == tuple(sorted({ROBOT, _SC_LONE}, key=str))
    assert robot_lines is not None and lone_lines is not None
    assert robot_lines == sorted(set(robot_lines))
    window = windows[PART]
    applying = [rule for rule in SIGNAL_RULES if rule_applies(rule.needs, window.samples)]
    needs = {need for rule in applying for need in unmet(rule.needs, window)}
    assert set(robot_lines) == {
        f"{label}: {need}" for label in (PART_NAME, "servo 4 (joint 4)") for need in needs
    }
    assert set(lone_lines) == {f"lone board: {need}" for need in needs}
    assert ledger.missing_lines(uuid.UUID(int=77)) is None
    assert ledger.missing_changes() == {ROBOT: robot_lines, _SC_LONE: lone_lines}
    ledger.listed({ROBOT: robot_lines})
    assert ledger.missing_changes() == {_SC_LONE: lone_lines}  # a root at a time


def test_missing_lines_stop_at_the_cap_and_say_nothing_new_once_listed() -> None:
    """At most `MAX_MISSING_SIGNALS` lines, the first of the sorted list. Once the evaluator
    has `listed` them the root has nothing to say until its list changes."""
    window = _sc_window({"servo3.position": _sc_series()})
    ledger = CheckLedger()
    ledger.assess(
        window.graph, {PART: window}, (_sc_wanting(MAX_MISSING_SIGNALS + 6),), _sc_to_robot
    )

    lines = ledger.missing_lines(ROBOT)

    every = sorted(
        f"{PART_NAME}: wanting.{n:03} (set it in nowhere)" for n in range(MAX_MISSING_SIGNALS + 6)
    )
    assert MAX_MISSING_SIGNALS == 64
    assert lines == every[:MAX_MISSING_SIGNALS]
    assert ledger.missing_lines(ROBOT) == lines  # asking is no promise that it was written
    assert ledger.missing_changes() == {ROBOT: lines}
    ledger.listed({ROBOT: lines})
    assert ledger.missing_lines(ROBOT) is None and ledger.missing_changes() == {}

    grown = _sc_window({"servo3.position": _sc_series(), "servo3.current": _sc_series()})
    ledger.assess(grown.graph, {PART: grown}, (_sc_wanting(2),), _sc_to_robot)
    assert ledger.missing_lines(ROBOT) == every[:2]


# ---------------------------------------------------------------------------- the caps


def test_a_part_past_every_cap_is_cut_in_sorted_order_and_never_refused() -> None:
    """The plan's worst part: 32 channels, each with a measured band and a rate, under rules that
    leave more than 128 needs unmet. Every list is cut to its cap in sorted order and the part
    says it was truncated; nothing raises."""
    names = [f"a{n:02}" for n in range(32)]
    window = _sc_window(
        {name: _sc_series(unit="V") for name in names}, bands={name: _sc_band() for name in names}
    )
    rules = [_sc_wanting(8, f"rule{n:02}") for n in range(20)]  # 160 needs
    ledger = CheckLedger()

    ledger.assess(window.graph, {PART: window}, rules, _sc_to_robot)
    (part,) = ledger.snapshot(SESSION, at(1.0)).parts

    assert [channel.name for channel in part.channels] == names
    assert len(part.references) == 64  # a nominal and a rate each
    assert _sc_refs(part) == {
        (name, None, slot, "measured") for name in names for slot in ("nominal", "rate")
    }
    every = sorted((f"rule{n:02}", f"rule{n:02}.{k:03}") for n in range(20) for k in range(8))
    assert [(row.rule_id, row.name) for row in part.unmet] == every[:128]
    assert part.truncated is True


def test_channels_references_and_drops_past_their_caps_are_cut_too() -> None:
    names = [f"a{n:03}" for n in range(100)]
    window = _sc_window(
        {name: _sc_series() for name in names}, bands={name: _sc_band() for name in names}
    )
    ledger = CheckLedger()
    for name in names:
        ledger.note_dropped(PART, name, "off_unit")

    ledger.assess(window.graph, {PART: window}, (), _sc_to_robot)
    (part,) = ledger.snapshot(SESSION, at(1.0)).parts

    assert [channel.name for channel in part.channels] == names[:64]
    assert len(part.references) == 128
    assert [ref.channel for ref in part.references] == sorted(names * 2)[:128]
    assert part.dropped.off_unit == names[:32] and part.dropped.future == []
    assert part.truncated is True


def test_a_long_name_or_need_is_cut_not_refused() -> None:
    """A 300-character channel name, need and place to state it are shortened to what the wire
    allows; an empty name, which the wire cannot carry at all, is left out."""
    long = "c" * 300
    window = _sc_window({long: _sc_series(), "": _sc_series()}, bands={long: _sc_band()})
    rule = _ScRule("r" * 300, Needs(facts=(FactNeed(name="n" * 300, set_in="s" * 400),)))
    ledger = CheckLedger()
    ledger.note_dropped(PART, long, "future")

    ledger.assess(window.graph, {PART: window}, (rule,), _sc_to_robot)
    (part,) = ledger.snapshot(SESSION, at(1.0)).parts

    assert [channel.name for channel in part.channels] == ["c" * 128]
    assert {ref.channel for ref in part.references} == {"c" * 128}
    (row,) = part.unmet
    assert (len(row.rule_id), len(row.name), len(row.set_in or ""), len(row.text)) == (
        128,
        160,
        300,
        400,
    )
    assert part.dropped.future == ["c" * 128]
    assert part.truncated is False  # a shortened string is not a cut list


def test_more_than_sixty_four_parts_gives_sixty_four_and_says_so() -> None:
    parts = [uuid.UUID(int=1000 + n) for n in range(70)]
    samples = {"servo3.position": _sc_series()}
    windows = {part: _sc_window(samples, part=part) for part in parts}
    ledger = CheckLedger()

    ledger.assess(windows[parts[0]].graph, windows, (), _sc_to_robot)
    checks = ledger.snapshot(SESSION, at(1.0))

    assert [part.part_id for part in checks.parts] == sorted(parts, key=str)[:64]
    assert checks.truncated is True


def test_inputs_the_wire_cannot_carry_never_raise() -> None:
    """A rule with no id, a need with no name and a clock with no zone are a rule's and a
    caller's mistakes, never a reason to stop: the rows that can be shown are."""
    window = _sc_window({"servo3.position": _sc_series()})
    rules = (
        _ScRule("", Needs(channels=("voltage",))),
        _ScRule("nameless", Needs(facts=(FactNeed(name="", set_in="nowhere"),))),
        _sc_wanting(1),
    )
    ledger = CheckLedger()

    ledger.assess(window.graph, {PART: window}, rules, _sc_to_robot)
    checks = ledger.snapshot(SESSION, datetime(2026, 10, 25, 12))  # noqa: DTZ001 - the mistake

    (part,) = checks.parts
    assert [row.rule_id for row in part.unmet] == ["wanting"]
    assert part.set_aside == 1  # the nameless rule reads a voltage the part has no channel of
    assert checks.assessed_at is not None and checks.assessed_at.utcoffset() is not None


# ---------------------------------------------------------------------------- what a viewer sees


def test_visible_checks_leave_out_hidden_parts_and_parts_of_a_hidden_root() -> None:
    shown, hidden, rooted = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    hidden_root = uuid.uuid4()
    checks = SessionChecks(
        session_id=SESSION,
        parts=[
            PartCheck(part_id=shown, root_id=ROBOT),
            PartCheck(part_id=hidden, root_id=ROBOT),
            PartCheck(part_id=rooted, root_id=hidden_root),
        ],
        assessed_at=at(1.0),
        truncated=True,
    )

    seen = visible_checks(checks, {hidden, hidden_root})

    assert [part.part_id for part in seen.parts] == [shown]
    assert (seen.session_id, seen.assessed_at, seen.truncated) == (SESSION, at(1.0), True)
    assert visible_checks(checks, frozenset()) == checks
    assert len(checks.parts) == 3  # the stored checks are not changed


# ---------------------------------------------------------------------------- missing_signals


async def _sc_project(db: AsyncSession) -> uuid.UUID:
    team = Team(name="checks")
    db.add(team)
    await db.flush()
    project = Project(team_id=team.id, name="checks")
    db.add(project)
    await db.flush()
    return project.id


async def _sc_entity(db: AsyncSession, project: uuid.UUID, kind: str, name: str) -> GraphEntity:
    entity = GraphEntity(
        project_id=project,
        kind=kind,
        domain=Domain.PROJECT if kind == kinds.PHYSICAL_ROBOT else Domain.ELECTRICAL,
        origin="manual",
        name=name,
        attrs={"fake": True},
    )
    db.add(entity)
    await db.flush()
    return entity


async def test_write_missing_signals_writes_a_robot_under_the_project_lock(
    db: AsyncSession,
) -> None:
    """A robot root's `attrs.missing_signals` (attrs reassigned, the version bumped, its other
    attrs kept), the project lock taken first; the same list again writes nothing."""
    project = await _sc_project(db)
    robot = await _sc_entity(db, project, kinds.PHYSICAL_ROBOT, "arm")
    version, locked = robot.version, list[tuple[uuid.UUID, Any]]()

    async def lock(session: AsyncSession, project_id: uuid.UUID) -> None:
        locked.append((project_id, robot.attrs.get("missing_signals")))
        await lock_project(session, project_id)

    lines = ["servo: current channel", "servo: voltage channel"]
    wrote = await write_missing_signals(db, project, robot.id, lines, lock=lock)
    again = await write_missing_signals(db, project, robot.id, list(lines), lock=lock)

    assert (wrote, again) == (True, False)
    assert locked == [(project, None), (project, lines)]  # locked before it read or wrote
    assert robot.attrs == {"fake": True, "missing_signals": lines}
    assert robot.version == version + 1


async def test_write_missing_signals_takes_the_project_lock_itself(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = await _sc_project(db)
    robot = await _sc_entity(db, project, kinds.PHYSICAL_ROBOT, "arm")
    locked: list[uuid.UUID] = []

    async def lock(session: AsyncSession, project_id: uuid.UUID) -> None:
        locked.append(project_id)
        await lock_project(session, project_id)

    monkeypatch.setattr("solus_api.livebench.findings.session_checks.lock_project", lock)

    assert await write_missing_signals(db, project, robot.id, ["servo: current channel"]) is True
    assert locked == [project]


async def test_write_missing_signals_writes_nothing_on_a_part_root_or_a_robot_that_is_gone(
    db: AsyncSession,
) -> None:
    """A part bound on its own is its own root and has no `missing_signals` (its checks are the
    structured list); a robot that is deleted, unknown or another project's is not written."""
    project, elsewhere = await _sc_project(db), await _sc_project(db)
    part = await _sc_entity(db, project, kinds.PART, "lone board")
    deleted = await _sc_entity(db, project, kinds.PHYSICAL_ROBOT, "gone")
    foreign = await _sc_entity(db, elsewhere, kinds.PHYSICAL_ROBOT, "theirs")
    deleted.deleted_at = at(0.0)
    await db.flush()
    before = {
        entity.id: (dict(entity.attrs), entity.version) for entity in (part, deleted, foreign)
    }
    lines = ["lone board: current channel"]

    for root in (part.id, deleted.id, foreign.id, uuid.uuid4()):
        assert await write_missing_signals(db, project, root, lines) is False

    for entity in (part, deleted, foreign):
        await db.refresh(entity)
        assert (dict(entity.attrs), entity.version) == before[entity.id]


def test_the_ledger_takes_any_sequence_of_rules() -> None:
    """The evaluator hands its own tuple of rules; a list works as well."""
    window = _sc_window({"servo3.position": _sc_series()})
    rules: Sequence[_ScRule] = [_sc_wanting(1)]
    ledger = CheckLedger()

    ledger.assess(window.graph, {PART: window}, rules, _sc_to_robot)

    assert ledger.missing_lines(ROBOT) == [f"{PART_NAME}: wanting.000 (set it in nowhere)"]


# ---------------------------------------------------------------------------- under the evaluator
#
# The ledger as the window evaluator drives it, on the fake arm in the real database (the
# fixtures of `test_window_evaluator.py`; kept here so that file stays inside its H9 budget).


class _ScBrokenLedger(CheckLedger):
    """A ledger with a bug: every assessment raises."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def assess(self, *args: Any, **kwargs: Any) -> None:
        self.calls += 1
        raise RuntimeError("the ledger has a bug")


async def test_a_ledger_failure_is_logged_once_and_judging_goes_on(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    """What a session's checks show is display, never the detector's to fail on. A ledger whose
    assessment raises is logged once a session and every tick still raises its finding; so is a
    session whose `checks` slot raises (a view with no `roots`: told under its robot)."""
    maker = _maker(engine)
    project, arm = await _arm(maker)
    servo = arm.parts[2]
    buffer, broken, heard = _CountingBuffer(), _ScBrokenLedger(), _Heard()
    await _stall(buffer, project, arm, 3, start=0.0, seconds=1.5)
    view = _session_view(project, arm, {servo: _streams(3)})
    evaluator = _evaluator(maker, buffer, ledger=broken)
    caplog.set_level(logging.WARNING, logger=_LOGGER)

    first = await evaluator.tick(view)
    await _stall(buffer, project, arm, 3, start=1.5, seconds=1.0)
    second = await evaluator.tick(view)

    def refuse(checks: Any) -> None:
        raise RuntimeError("the session is gone")

    other = SessionView(project, uuid.uuid4(), arm.robot, None, {servo: _streams(3)}, checks=refuse)
    third = await _evaluator(maker, buffer, on_raised=heard).tick(other)

    (stall,) = await _session_findings(maker, project, view)
    assert first == second == [stall.id] and stall.attrs["count"] == 2
    assert broken.calls >= 2
    (told,) = await _session_findings(maker, project, other)
    assert third == [told.id] and heard.told == [(arm.robot, third)]
    failed = [r for r in caplog.records if "check ledger failed" in r.getMessage()]
    assert len(failed) == 2 and all(record.exc_info is not None for record in failed)  # once each
    assert str(view.session_id) in failed[0].getMessage()
    assert str(other.session_id) in failed[1].getMessage()


async def test_missing_signals_go_to_robot_roots_and_the_checks_to_the_session(
    engine: AsyncEngine,
) -> None:
    """A robot root gets its parts' `<part>: <need>` lines and nothing of another root's; a part
    root gets no attrs write. The session's `checks` slot receives the structured list of every
    part (a dropped channel included) after the first assessment, and again only on a change."""
    maker = _maker(engine)
    project, arm = await _arm(maker)
    bare = await _bare_part(maker, project)
    lone = await _bare_part(maker, project, name="lone board")
    version = (await _entity_row(maker, lone)).version
    buffer = _CountingBuffer()
    await _feed(buffer, project, bare, "bare.position", None, [10.0] * 20, start=0.0)
    await _feed(buffer, project, lone, "lone.position", "deg", [10.0] * 20, start=0.0)
    await buffer.append(project, lone, "lone.position", WALL + timedelta(days=1), 9.0, unit="deg")
    parts = {bare: {"bare.position": _event_time(0)}, lone: {"lone.position": _event_time(0)}}
    received: list[SessionChecks] = []
    view = SessionView(
        project,
        uuid.uuid4(),
        arm.robot,
        None,
        parts,
        roots={bare: arm.robot, lone: lone},
        checks=received.append,
    )
    evaluator = _evaluator(maker, buffer)

    first = await evaluator.tick(view)
    second = await evaluator.tick(view)  # nothing grew

    assert first == second == []
    missing = (await _entity_row(maker, arm.robot)).attrs["missing_signals"]
    assert missing and all(line.startswith("bare servo: ") for line in missing)
    part = await _entity_row(maker, lone)
    assert "missing_signals" not in part.attrs and part.version == version
    (checks,) = received
    assert isinstance(checks, SessionChecks)
    assert (checks.session_id, checks.assessed_at) == (view.session_id, WALL)
    by_part = {check.part_id: check for check in checks.parts}
    assert {part_id: check.root_id for part_id, check in by_part.items()} == {
        bare: arm.robot,
        lone: lone,
    }
    alone = by_part[lone]
    assert [(channel.name, channel.unit) for channel in alone.channels] == [
        ("lone.position", "deg")
    ]
    assert alone.dropped.future == ["lone.position"] and alone.dropped.off_unit == []
    assert "commanded_position channel" in {row.text for row in alone.unmet}
    assert alone.references == []  # nothing states a bound for it


class _ScSkipBrokenLedger(CheckLedger):
    """A ledger with a bug: every skip it is told of raises."""

    def note_skipped(self, part_id: uuid.UUID) -> None:
        raise RuntimeError("the ledger has a bug")


async def test_the_rule_runs_the_cpu_budget_skips_are_the_parts_rules_skipped(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    """Three rules of 30 ms on a 20 ms budget: one runs and two are skipped a tick, and the part's
    checks say so. A ledger that fails to count them is logged once and the tick goes on."""
    maker = _maker(engine)
    project, arm = await _arm(maker)
    servo = arm.parts[2]
    buffer = _CountingBuffer()
    await _stall(buffer, project, arm, 3, start=0.0, seconds=1.0)
    received: list[SessionChecks] = []
    parts = {servo: _streams(3)}
    view = SessionView(project, uuid.uuid4(), arm.robot, None, parts, checks=received.append)
    budget: dict[str, Any] = {"cpu_budget_ms": 20, "cpu_budget_ms_per_part": 0}
    caplog.set_level(logging.WARNING, logger=_LOGGER)

    slow = [_Counted(f"slow {index}", cost=0.03) for index in range(3)]
    await _evaluator(maker, buffer, rules=slow, **budget).tick(view)
    broken = _ScSkipBrokenLedger()
    other = SessionView(project, uuid.uuid4(), arm.robot, None, parts, checks=received.append)
    await _evaluator(maker, buffer, rules=slow, **budget, ledger=broken).tick(other)

    first, second = received
    (part,) = (check for check in first.parts if check.part_id == servo)
    assert part.rules_skipped == 2
    assert all(check.rules_skipped == 0 for check in first.parts if check.part_id != servo)
    assert all(check.rules_skipped == 0 for check in second.parts)  # counted by nobody
    assert [rule.runs for rule in slow] == [2, 0, 0]  # the second (fresh) evaluator judged too
    failed = [r for r in caplog.records if "check ledger failed" in r.getMessage()]
    assert len(failed) == 1 and str(other.session_id) in failed[0].getMessage()
