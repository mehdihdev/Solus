"""SOLUSDEV-330 P6-26 (1.14a, decision 37 "Recording view only"): a recording's findings are read
only by a read that names the recording. The rule (`graph/recorded_findings.py`) is applied at the
two shared reads (`list_findings` / `count_findings_by_severity`,
`GraphReadScope.entity_predicate`), the by-id reads still answer it, and Resolve refuses it before
any write.

Each case raises, through the real `raise_finding`, a recorded finding with the evidence P6-03's
evaluator writes (`recorded: true`, the run's id as `session_id`, the part as `robot_id`, the run's
id as bucket) beside a LIVE finding of the same rule on the same part with a live session's id."""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fixtures.fake_arm import seed_fake_arm
from solus_api.checkers.interface import Severity
from solus_api.connectors.httpcache import InMemoryCacheStore
from solus_api.core.errors import APIError
from solus_api.graph import findings as findings_module
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.findings import (
    FindingStatus,
    acknowledge_finding,
    count_findings_by_severity,
    dismiss_finding,
    list_findings,
    load_finding,
    raise_finding,
    resolve_finding,
)
from solus_api.graph.read_scope import GraphReadScope
from solus_api.graph.recorded_findings import (
    RECORDED_KEY,
    RECORDED_RESOLVE_REFUSED,
    is_recorded_finding,
)
from solus_api.livebench.bench_router import BenchEventRing
from solus_api.livebench.findings.envelopes import EnvelopeCache
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.findings.window_evaluator import WindowEvaluator
from solus_api.livebench.runs.models import RunManifest
from solus_api.livebench.runs.snapshot import validate_references
from solus_api.livebench.session_view_types import SessionView
from solus_api.models import Activity, GraphEdge, GraphEntity, SolusEntry, utcnow
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_findings import _finding_spec
from test_runs_findings import _arm, _run_finding
from test_session_view_types import (
    _TSVT_CHANNEL,
    _TSVT_T0,
    _TSVT_WALL,
    _tsvt_feed,
    _tsvt_raised,
)
from test_solus_layer import _project

_TRCF_RULE = "sensor_out_of_range"
_TRCF_STATUSES: tuple[FindingStatus, ...] = ("open", "acknowledged", "dismissed", "resolved")
_TRCF_API = Path(__file__).resolve().parents[1]


class _TrcfPair(NamedTuple):
    project: uuid.UUID
    user: uuid.UUID
    robot: GraphEntity
    part: GraphEntity
    run: uuid.UUID
    live: GraphEntity
    recorded: GraphEntity


async def _trcf_recorded(
    db: AsyncSession, project: uuid.UUID, part: GraphEntity, run: uuid.UUID, **over: Any
) -> GraphEntity:
    """A finding as the evaluator raises it for a recorded view of run `run`."""
    evidence = {RECORDED_KEY: True, "session_id": str(run), "robot_id": str(part.id)}
    spec = _finding_spec(
        [part.id],
        **{
            "rule_id": _TRCF_RULE,
            "source": "observer",
            "headline": f"recorded {_TRCF_RULE} on {part.name}",
            "evidence": evidence,
            "bucket": str(run),
            **over,
        },
    )
    return await raise_finding(db, project, spec)


async def _trcf_live(
    db: AsyncSession, project: uuid.UUID, robot: GraphEntity, part: GraphEntity, session: uuid.UUID
) -> GraphEntity:
    spec = _finding_spec(
        [part.id],
        rule_id=_TRCF_RULE,
        source="observer",
        headline=f"live {_TRCF_RULE} on {part.name}",
        evidence={"session_id": str(session), "robot_id": str(robot.id)},
        bucket=str(session),
    )
    return await raise_finding(db, project, spec)


async def _trcf_pair(db: AsyncSession) -> _TrcfPair:
    project, user, robot, part = await _arm(db)
    run = uuid.uuid4()
    live = await _trcf_live(db, project, robot, part, uuid.uuid4())
    recorded = await _trcf_recorded(db, project, part, run)
    await db.commit()
    return _TrcfPair(project, user, robot, part, run, live, recorded)


async def _trcf_listed(db: AsyncSession, project: uuid.UUID, **filters: Any) -> set[uuid.UUID]:
    rows, _meta = await list_findings(db, project, **filters)
    return {row.id for row in rows}


async def _trcf_kept(db: AsyncSession, project: uuid.UUID, **flags: bool) -> set[uuid.UUID]:
    predicate = GraphReadScope(project, viewer_id=uuid.uuid4()).entity_predicate(**flags)
    return set(await db.scalars(select(GraphEntity.id).where(predicate)))


async def _trcf_count(db: AsyncSession, model: Any, project: uuid.UUID) -> int:
    found: int = await db.scalar(select(func.count()).where(model.project_id == project)) or 0
    return found


# ------------------------------------------------------------------ the key and the Python test


async def test_recorded_key_is_the_evaluators(engine: AsyncEngine) -> None:
    """A real evaluator tick over a recorded view: the key it writes is the one the rule reads,
    and the finding it raised is read only by a read that names its run."""
    maker = async_sessionmaker(engine, expire_on_commit=False)
    project = await _project(maker)
    async with maker() as db:
        arm = await seed_fake_arm(db, project, user_id=None)
        await db.commit()
    servo = arm.parts[2]
    buffer = InMemoryTelemetryBuffer(capacity=4096)
    await _tsvt_feed(buffer, project, servo)
    parts = {servo: {_TSVT_CHANNEL: _TSVT_T0}}
    view = SessionView(project, uuid.uuid4(), arm.robot, None, parts, recorded=True)
    evaluator = WindowEvaluator(
        buffer,
        maker,
        EnvelopeCache(InMemoryCacheStore()),
        SIGNAL_RULES,
        BenchEventRing(),
        cpu_budget_ms=1e9,
        cpu_budget_ms_per_part=1e9,
        now=lambda: _TSVT_WALL,
    )

    await evaluator.tick(view)

    (row,) = await _tsvt_raised(maker, view)
    assert row.attrs["evidence"][RECORDED_KEY] is True and is_recorded_finding(row.attrs)
    async with maker() as db:
        assert row.id not in await _trcf_listed(db, project)
        assert await _trcf_listed(db, project, run=view.session_id) == {row.id}
        assert row.id not in await _trcf_kept(db, project)


@pytest.mark.parametrize(
    "attrs",
    [
        None,
        {},
        {"evidence": None},
        {"evidence": {}},
        {"evidence": {"recorded": False}},
        {"evidence": {"recorded": "true"}},
        {"evidence": {"recorded": 1}},
        {"evidence": ["recorded"]},
        {"evidence": "recorded"},
    ],
)
def test_is_recorded_finding_is_false_but_for_the_boolean(attrs: dict[str, Any] | None) -> None:
    assert is_recorded_finding(attrs) is False


def test_is_recorded_finding_is_true_for_the_boolean() -> None:
    assert is_recorded_finding({"evidence": {"recorded": True, "session_id": "x"}}) is True


async def test_a_string_true_is_listed_and_kept_the_sql_and_the_python_agree(
    db: AsyncSession,
) -> None:
    project, _user, _robot, part = await _arm(db)
    stringy = await _trcf_recorded(
        db, project, part, uuid.uuid4(), evidence={RECORDED_KEY: "true", "session_id": "s"}
    )
    await db.commit()
    assert not is_recorded_finding(stringy.attrs)
    assert stringy.id in await _trcf_listed(db, project)
    assert stringy.id in await _trcf_kept(db, project)


# ------------------------------------------------------------------ the findings reads


async def test_list_findings_leaves_it_out_for_each_status(db: AsyncSession) -> None:
    pair = await _trcf_pair(db)
    for status in _TRCF_STATUSES:
        for row in (pair.live, pair.recorded):
            row.attrs = {**row.attrs, "status": status}
        await db.commit()
        assert await _trcf_listed(db, pair.project, status=status) == {pair.live.id}, status


async def test_list_findings_leaves_it_out_for_each_filter(db: AsyncSession) -> None:
    pair = await _trcf_pair(db)
    filters: list[dict[str, Any]] = [
        {},
        {"severity": "warning"},
        {"severities": ["warning", "critical"]},
        {"subject": pair.part.id},
        {"subjects": [pair.part.id]},
        {"robot": pair.robot.id},
    ]
    for used in filters:
        assert await _trcf_listed(db, pair.project, **used) == {pair.live.id}, used


async def test_list_findings_pages_over_it_without_a_gap(db: AsyncSession) -> None:
    project, _user, robot, part = await _arm(db)
    first = await _trcf_live(db, project, robot, part, uuid.uuid4())
    await db.commit()
    await _trcf_recorded(db, project, part, uuid.uuid4())
    await db.commit()
    last = await _trcf_live(db, project, robot, part, uuid.uuid4())
    await db.commit()

    page, meta = await list_findings(db, project, limit=1)
    rest, end = await list_findings(db, project, limit=1, cursor=meta["next_cursor"])

    assert [row.id for row in page + rest] == [last.id, first.id]
    assert end["next_cursor"] is None


async def test_count_findings_by_severity_does_not_count_it(db: AsyncSession) -> None:
    pair = await _trcf_pair(db)
    await _trcf_recorded(db, pair.project, pair.part, uuid.uuid4(), severity=Severity.CRITICAL)
    await db.commit()
    assert await count_findings_by_severity(db, pair.project) == {"warning": 1}


async def test_a_run_lists_exactly_its_own_recorded_findings(db: AsyncSession) -> None:
    pair = await _trcf_pair(db)
    other_run = uuid.uuid4()
    other = await _trcf_recorded(db, pair.project, pair.part, other_run)
    await db.commit()
    live_session = uuid.UUID(pair.live.attrs["evidence"]["session_id"])

    assert await _trcf_listed(db, pair.project, run=pair.run) == {pair.recorded.id}
    assert await _trcf_listed(db, pair.project, run=other_run) == {other.id}
    assert await _trcf_listed(db, pair.project, run=live_session) == set()
    assert await _trcf_listed(db, pair.project, run=uuid.uuid4()) == set()


async def test_a_recorded_raise_never_moves_the_live_row(db: AsyncSession) -> None:
    pair = await _trcf_pair(db)
    before = dict(pair.live.attrs)
    await _trcf_recorded(db, pair.project, pair.part, pair.run)
    await db.commit()
    await db.refresh(pair.live)
    await db.refresh(pair.recorded)

    assert pair.live.id != pair.recorded.id
    assert pair.live.canonical_key != pair.recorded.canonical_key
    assert (pair.live.attrs["count"], pair.live.attrs["status"]) == (1, "open")
    assert pair.live.attrs["last_seen"] == before["last_seen"]
    assert pair.recorded.attrs["count"] == 2


# ------------------------------------------------------------------ the graph-node scope


async def test_entity_predicate_leaves_it_out_unless_include_recorded(db: AsyncSession) -> None:
    pair = await _trcf_pair(db)
    ordinary = {pair.robot.id, pair.part.id, pair.live.id}

    kept = await _trcf_kept(db, pair.project)
    assert ordinary <= kept and pair.recorded.id not in kept
    assert pair.recorded.id not in await _trcf_kept(db, pair.project, include_hidden=True)
    assert {pair.recorded.id, *ordinary} <= await _trcf_kept(
        db, pair.project, include_recorded=True
    )
    system = GraphReadScope(pair.project).entity_predicate()
    assert pair.recorded.id not in set(await db.scalars(select(GraphEntity.id).where(system)))


async def test_edge_predicate_leaves_out_its_observed_edges(db: AsyncSession) -> None:
    pair = await _trcf_pair(db)
    predicate = GraphReadScope(pair.project, viewer_id=uuid.uuid4()).edge_predicate()
    sources = set(
        await db.scalars(
            select(GraphEdge.src_id).where(predicate, GraphEdge.relation_type == "observed")
        )
    )
    assert sources == {pair.live.id}


# ------------------------------------------------------------------ by id and the writers


async def test_by_id_reads_dismiss_and_acknowledge_answer_it_and_it_stays_unlisted(
    db: AsyncSession,
) -> None:
    pair = await _trcf_pair(db)
    other = await _trcf_recorded(db, pair.project, pair.part, uuid.uuid4())
    assert (await load_finding(db, pair.project, pair.recorded.id)).id == pair.recorded.id

    await dismiss_finding(db, pair.project, pair.recorded.id, pair.user)
    await acknowledge_finding(db, pair.project, other.id, pair.user)
    await db.commit()

    assert (pair.recorded.attrs["status"], other.attrs["status"]) == ("dismissed", "acknowledged")
    for status in _TRCF_STATUSES:
        assert await _trcf_listed(db, pair.project, status=status) <= {pair.live.id}


async def _trcf_side_effects(db: AsyncSession, pair: _TrcfPair) -> tuple[int, int, int]:
    fixed = await db.scalar(
        select(func.count()).where(
            GraphEdge.project_id == pair.project, GraphEdge.relation_type == "fixed_by"
        )
    )
    entries = await _trcf_count(db, SolusEntry, pair.project)
    return entries, await _trcf_count(db, Activity, pair.project), fixed or 0


async def test_resolve_refuses_it_and_writes_nothing(db: AsyncSession) -> None:
    pair = await _trcf_pair(db)
    before = await _trcf_side_effects(db, pair)
    attrs, version = dict(pair.recorded.attrs), pair.recorded.version

    for fix_ref in (None, pair.part.id):
        with pytest.raises(APIError) as refused:
            await resolve_finding(db, pair.project, pair.recorded.id, pair.user, "x", fix_ref)
        assert (refused.value.status_code, refused.value.code) == (409, "conflict")
        assert refused.value.message == RECORDED_RESOLVE_REFUSED
        await db.commit()

    await db.refresh(pair.recorded)
    assert (pair.recorded.attrs, pair.recorded.version) == (attrs, version)
    assert await _trcf_side_effects(db, pair) == before


async def test_resolve_of_the_live_finding_still_files_its_entry_and_activity(
    db: AsyncSession,
) -> None:
    pair = await _trcf_pair(db)
    entries, activity, _fixed = await _trcf_side_effects(db, pair)
    entry, _edge = await resolve_finding(db, pair.project, pair.live.id, pair.user, "fixed", None)
    await db.commit()

    assert pair.live.attrs["status"] == "resolved" and entry.id is not None
    assert (await _trcf_side_effects(db, pair))[:2] == (entries + 1, activity + 1)
    kinds_filed = await db.scalars(select(Activity.type).where(Activity.project_id == pair.project))
    assert "finding.resolved" in set(kinds_filed)


async def test_a_recorded_reraise_follows_the_cooldown_and_stays_unlisted(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Judging the same part again: an expired dismissal reopens, one inside its cool-down and
    an acknowledged row keep their status, and in every case the row is in no list."""
    pair = await _trcf_pair(db)
    runs = (pair.run, uuid.uuid4(), uuid.uuid4())
    expired, cooling = pair.recorded, await _trcf_recorded(db, pair.project, pair.part, runs[1])
    acked = await _trcf_recorded(db, pair.project, pair.part, runs[2])
    await dismiss_finding(db, pair.project, expired.id, pair.user, cooldown_hours=1)
    await dismiss_finding(db, pair.project, cooling.id, pair.user, cooldown_hours=48)
    await acknowledge_finding(db, pair.project, acked.id, pair.user)
    await db.commit()
    later = utcnow() + timedelta(hours=3)
    monkeypatch.setattr(findings_module, "utcnow", lambda: later)

    for run in runs:
        await _trcf_recorded(db, pair.project, pair.part, run)
    await db.commit()

    said = [row.attrs["status"] for row in (expired, cooling, acked)]
    assert said == ["open", "dismissed", "acknowledged"]
    for status in _TRCF_STATUSES:
        assert await _trcf_listed(db, pair.project, status=status) <= {pair.live.id}


async def test_validate_references_accepts_a_manifest_naming_it(db: AsyncSession) -> None:
    pair = await _trcf_pair(db)
    item = _run_finding(_TRCF_RULE, [pair.part.id]).model_copy(
        update={"finding_id": pair.recorded.id}
    )
    manifest = RunManifest(robot_id=pair.robot.id, started_at=_TSVT_T0, findings=[item])
    await validate_references(db, pair.project, manifest)


def test_no_migration_one_head() -> None:
    """The rule needs no column, index or table: the tree keeps one head and no migration names
    the rule (other cards' migrations may move the head itself)."""
    config = Config(str(_TRCF_API / "alembic.ini"))
    config.set_main_option("script_location", str(_TRCF_API / "migrations"))
    assert len(ScriptDirectory.from_config(config).get_heads()) == 1
    for path in (_TRCF_API / "migrations").rglob("*.py"):
        assert "recorded_finding" not in path.read_text(encoding="utf-8"), path
