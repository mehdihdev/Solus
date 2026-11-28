"""SOLUSDEV-330 P6-14: the offline judging (P6 spec 1.14, 1.14a).

The committed sqlite fixture goes through the real converter (P6-11) and the filing (P6-13): the
camera part answers `/camera/image_raw` by its alias, the arm's joint part `/joint_states/arm` by
its reference with a position limit the recording passes. `judge_recording` feeds the recorded
packets, second by recorded second, through the ONE window evaluator with a recorded view: every
finding is raised by `raise_finding` in the run's bucket, says `recorded: true`, and reaches the
run's manifest at its RECORDED times. A judging makes no model call and tells no one."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import shutil
import sqlite3
import time
import uuid
from collections.abc import Callable, Collection, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, get_args

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph import findings as graph_findings
from solus_api.graph.findings import (
    FindingStatus,
    acknowledge_finding,
    dismiss_finding,
    list_findings,
)
from solus_api.hardware.config import (
    EntityHardwareConfig,
    FieldProvenance,
    PartConfig,
    PartLimits,
    ProvenanceRecord,
    TelemetryChannel,
)
from solus_api.hardware.store import put_entity_config
from solus_api.livebench.findings.window_evaluator import WindowEvaluator
from solus_api.livebench.recordings import converter as cv
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings.import_filing import file_recording
from solus_api.livebench.recordings.recording_judge import JudgeOutcome, judge_recording
from solus_api.livebench.recordings.recording_mapping import ROS2_ALIAS_TAG
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunFinding, RunManifest
from solus_api.models import Domain, GraphEdge, GraphEntity, utcnow
from solus_api.orchestration import gateway
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_in_graph import _Team, _team

_TRJ_FIXTURE = Path(__file__).parent / "fixtures" / "recordings" / "bench_sqlite.db3"
_TRJ_JOINT = "/joint_states/arm"
_TRJ_CAMERA = "/camera/image_raw"
_TRJ_SECOND_NS = 1_000_000_000
_TRJ_DAY_NS = 86_400 * _TRJ_SECOND_NS
_TRJ_LIMIT_RAD = 1.0
type _TrjMaker = async_sessionmaker[AsyncSession]
type _TrjEdit = Callable[[sqlite3.Connection, int], None]


@dataclasses.dataclass(frozen=True)
class _TrjWorld:
    """One team's project (Alice imports), an arm robot holding its joint part, a camera part
    on no robot, and the run the fixture was filed as."""

    app: FastAPI
    maker: _TrjMaker
    team: _Team
    robot: uuid.UUID
    arm: uuid.UUID
    camera: uuid.UUID
    run_id: uuid.UUID

    @property
    def pid(self) -> uuid.UUID:
        return self.team.project_id


def _trj_bag(tmp_path: Path, edit: _TrjEdit | None) -> Path:
    """The sqlite fixture, copied and edited (`edit(connection, first message time in ns)`)."""
    bag = tmp_path / f"{uuid.uuid4()}.db3"
    shutil.copyfile(_TRJ_FIXTURE, bag)
    if edit is not None:
        with contextlib.closing(sqlite3.connect(bag)) as con:
            (first,) = con.execute("SELECT MIN(timestamp) FROM messages").fetchone()
            edit(con, int(first))
            con.commit()
    return bag


def _trj_shift_days(days: int) -> _TrjEdit:
    def edit(con: sqlite3.Connection, _first: int) -> None:
        con.execute("UPDATE messages SET timestamp = timestamp - ?", (days * _TRJ_DAY_NS,))

    return edit


def _trj_silence(topic: str, start_s: int, end_s: int) -> _TrjEdit:
    """No message of `topic` between `start_s` and `end_s` recorded seconds."""

    def edit(con: sqlite3.Connection, first: int) -> None:
        con.execute(
            "DELETE FROM messages WHERE topic_id = (SELECT id FROM topics WHERE name = ?) "
            "AND timestamp BETWEEN ? AND ?",
            (topic, first + start_s * _TRJ_SECOND_NS, first + end_s * _TRJ_SECOND_NS),
        )

    return edit


def _trj_stretch(after_s: int, by_s: int) -> _TrjEdit:
    """Every message after `after_s` recorded seconds moved `by_s` seconds later."""

    def edit(con: sqlite3.Connection, first: int) -> None:
        con.execute(
            "UPDATE messages SET timestamp = timestamp + ? WHERE timestamp > ?",
            (by_s * _TRJ_SECOND_NS, first + after_s * _TRJ_SECOND_NS),
        )

    return edit


async def _trj_part(
    db: AsyncSession, team: _Team, name: str, component: PartConfig | None, **extra: Any
) -> GraphEntity:
    part = GraphEntity(
        project_id=team.project_id, kind="part", domain=Domain.PROJECT, origin="manual",
        name=name, **extra,
    )  # fmt: skip
    db.add(part)
    await db.flush()
    if component is not None:
        provenance = {"component": ProvenanceRecord(by=FieldProvenance.USER)}
        config = EntityHardwareConfig(entity_id=part.id, component=component, provenance=provenance)
        await put_entity_config(
            db, team.project_id, part, config, expected_version=0, created_by=None
        )
    return part


async def _trj_parts(
    db: AsyncSession, team: _Team, brightness: float | None
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """The arm robot, its joint part (a position limit of 1 rad) and the camera part."""
    joint = PartConfig(
        telemetry=[TelemetryChannel(name="position", unit="rad")],
        limits=PartLimits(values={"position_min": -0.5, "position_max": _TRJ_LIMIT_RAD}),
    )
    arm = await _trj_part(db, team, "Arm joint", joint, external_ref=_TRJ_JOINT)
    robot = await _trj_part(db, team, "Arm", None)
    robot.kind = "physical_robot"
    db.add(
        GraphEdge(
            project_id=team.project_id, src_id=robot.id, dst_id=arm.id, relation_type="contains",
            domain_pair="project<->project", origin="manual",
        )
    )  # fmt: skip
    limits = (
        None
        if brightness is None
        else PartConfig(limits=PartLimits(values={"brightness_min_pct": brightness}))
    )
    alias = {"sim_aliases": [{"provider": ROS2_ALIAS_TAG, "device_id": _TRJ_CAMERA}]}
    camera = await _trj_part(db, team, "Camera", limits, attrs=alias)
    await db.commit()
    return robot.id, arm.id, camera.id


async def _trj_file(
    app: FastAPI, maker: _TrjMaker, team: _Team, tmp_path: Path, edit: _TrjEdit | None
) -> uuid.UUID:
    """The (edited) fixture through the real converter and the filing, as Alice."""
    spool = tmp_path / f"imports-{uuid.uuid4()}"
    spool.mkdir(mode=0o700)
    run_id, job = uuid.uuid4(), uuid.uuid4()
    converted = await cv.run_converter(
        _trj_bag(tmp_path, edit), run_id=run_id, format="ros2_db3",
        work=spool / f"{job}.work", out=spool / f"{job}.out",
    )  # fmt: skip
    assert isinstance(converted, cv.Converted), converted
    await file_recording(
        maker, app.state.artifact_store, project_id=team.project_id, user_id=team.alice_id,
        run_id=run_id, name="bench_sqlite.db3", robot_id=None,
        source_bytes=_TRJ_FIXTURE.stat().st_size, converted=converted,
    )  # fmt: skip
    return run_id


async def _trj_world(
    app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path, *,
    brightness: float | None = 25.0, edit: _TrjEdit | None = None, mapped: bool = True,
) -> _TrjWorld:  # fmt: skip
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        if mapped:
            robot, arm, camera = await _trj_parts(db, team, brightness)
        else:
            robot = arm = camera = uuid.uuid4()
    run_id = await _trj_file(app, maker, team, tmp_path, edit)
    return _TrjWorld(app, maker, team, robot, arm, camera, run_id)


async def _trj_judge(
    world: _TrjWorld, part_ids: Collection[uuid.UUID] | None = None
) -> JudgeOutcome:
    state = world.app.state
    return await judge_recording(
        world.maker, state.artifact_store, state.envelope_cache, state.settings,
        project_id=world.pid, user_id=world.team.alice_id, run_id=world.run_id, part_ids=part_ids,
    )  # fmt: skip


async def _trj_rows(world: _TrjWorld, run: uuid.UUID | None = None) -> list[GraphEntity]:
    """Every finding of the run, in every status, by the run (the judge's own read)."""
    rows: list[GraphEntity] = []
    async with world.maker() as session:
        for status in get_args(FindingStatus):
            found, _ = await list_findings(
                session, world.pid, status=status, run=run or world.run_id, limit=500
            )
            rows.extend(found)
    return rows


def _trj_rule(rows: list[GraphEntity], rule: str, subject: uuid.UUID) -> list[GraphEntity]:
    return [
        r for r in rows if r.attrs["rule_id"] == rule and r.attrs["subjects"][0] == str(subject)
    ]


async def _trj_entity(world: _TrjWorld) -> GraphEntity:
    async with world.maker() as session:
        return await run_store.record(session, world.pid, world.run_id)


async def _trj_manifest(world: _TrjWorld) -> RunManifest:
    async with world.maker() as session:
        entity = await run_store.record(session, world.pid, world.run_id)
        return await run_store.load(
            session, world.app.state.artifact_store, entity, world.team.alice_id, 3600
        )


async def _trj_source(world: _TrjWorld) -> rt.RecordingSource:
    entity = await _trj_entity(world)
    source = rt.RunRecording.model_validate(entity.attrs[run_store.RECORDING]).source
    assert source is not None
    return source


def _trj_by_id(manifest: RunManifest) -> dict[uuid.UUID, RunFinding]:
    return {finding.finding_id: finding for finding in manifest.findings}


@contextlib.contextmanager
def _trj_ticks(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[datetime]]:
    """Each tick of every evaluator, counted (the clock it ran at)."""
    seen: list[datetime] = []
    original = WindowEvaluator.tick

    async def counted(self: WindowEvaluator, view: Any) -> list[uuid.UUID]:
        seen.append(self._now())
        return await original(self, view)

    monkeypatch.setattr(WindowEvaluator, "tick", counted)
    yield seen


@pytest.fixture
async def team(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _Team:
    return await _team(client, alice_headers, bob_headers)


@pytest.fixture
async def world(app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path) -> _TrjWorld:
    return await _trj_world(app, engine, team, tmp_path)


# ── what one judging raises ───────────────────────────────────────────────────────────────────


async def test_the_camera_and_the_arm_raise_their_findings_marked_recorded_in_the_run_s_bucket(
    world: _TrjWorld,
) -> None:
    outcome = await _trj_judge(world)
    rows = await _trj_rows(world)
    assert outcome == JudgeOutcome(findings=len(rows), parts=2, failed=False)
    assert len(_trj_rule(rows, "sensor_frozen", world.camera)) == 1  # once, over the stretch
    (dark,) = _trj_rule(rows, "sensor_out_of_range", world.camera)
    assert dark.attrs["evidence"]["quantity"] == "brightness"
    assert len(_trj_rule(rows, "sensor_out_of_range", world.arm)) == 1
    for row in rows:
        evidence = row.attrs["evidence"]
        assert (evidence["recorded"], evidence["session_id"]) == (True, str(world.run_id))
        assert row.attrs["source"] == "observer"


async def test_the_manifest_lists_them_at_their_recorded_times_not_the_wall_clock(
    world: _TrjWorld,
) -> None:
    started_judging = utcnow()
    await _trj_judge(world)
    rows, manifest = await _trj_rows(world), await _trj_manifest(world)
    started = run_store.summary(await _trj_entity(world)).started_at
    held = _trj_by_id(manifest)
    assert set(held) == {row.id for row in rows}
    (frozen,) = _trj_rule(rows, "sensor_frozen", world.camera)
    (dark,) = _trj_rule(rows, "sensor_out_of_range", world.camera)
    stretches = {frozen.id: (3, 9), dark.id: (7, 13)}  # frames 20-39 and 40-59, a window's slack
    for finding_id, (lo, hi) in stretches.items():
        occurrences = held[finding_id].occurrences
        assert occurrences, finding_id
        for occurrence in occurrences:
            assert started + timedelta(seconds=lo) <= occurrence.from_at
            assert occurrence.to_at <= started + timedelta(seconds=hi)
    for finding in held.values():  # the wall clock of the judging
        assert finding.first_seen >= started_judging


async def test_a_recording_made_30_days_ago_still_reaches_the_manifest(
    app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path
) -> None:
    world = await _trj_world(app, engine, team, tmp_path, edit=_trj_shift_days(30))
    started = run_store.summary(await _trj_entity(world)).started_at
    assert started < utcnow() - timedelta(days=29)
    await _trj_judge(world)
    rows, manifest = await _trj_rows(world), await _trj_manifest(world)
    assert rows and set(_trj_by_id(manifest)) == {row.id for row in rows}
    for finding in manifest.findings:
        assert all(o.to_at < started + timedelta(seconds=13) for o in finding.occurrences)


async def test_the_judged_parts_hold_each_part_s_unmet_and_set_aside_counts(
    world: _TrjWorld,
) -> None:
    await _trj_judge(world)
    source = await _trj_source(world)
    assert source.judged == "done"
    judged = {row.part_id: row for row in source.judged_parts}
    assert set(judged) == {world.arm, world.camera}
    assert judged[world.camera].set_aside == 11  # the actuator rules (decision 33)
    assert judged[world.arm].unmet > 0


async def test_a_four_second_silence_raises_stream_gap_at_the_recorded_time(
    app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path
) -> None:
    world = await _trj_world(app, engine, team, tmp_path, edit=_trj_silence("/joint_states", 3, 7))
    await _trj_judge(world)
    started = run_store.summary(await _trj_entity(world)).started_at
    (gap,) = _trj_rule(await _trj_rows(world), "stream_gap", world.arm)
    seen = datetime.fromisoformat(gap.attrs["evidence"]["last_seen_at"])
    assert started + timedelta(seconds=2) <= seen <= started + timedelta(seconds=5)
    (kept,) = [f for f in (await _trj_manifest(world)).findings if f.finding_id == gap.id]
    assert kept.occurrences and kept.occurrences[0].to_at <= started + timedelta(seconds=9)


# ── its bounds ────────────────────────────────────────────────────────────────────────────────


async def _trj_span(world: _TrjWorld, seconds: int) -> None:
    """The stored summary's span set to `seconds` (a run is never filed longer: 1.10)."""
    async with world.maker() as session:
        entity = await run_store.record(session, world.pid, world.run_id)
        summary = dict(entity.attrs["summary"])
        started = datetime.fromisoformat(summary["started_at"])
        summary["ended_at"] = (started + timedelta(seconds=seconds)).isoformat()
        entity.attrs = {**entity.attrs, "summary": summary}
        await session.commit()


async def test_a_stored_span_past_six_hours_is_refused_before_any_tick(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _trj_span(world, it.MAX_RECORDING_SECONDS + 1)
    with _trj_ticks(monkeypatch) as ticks:
        outcome = await _trj_judge(world)
    assert (outcome.failed, ticks) == (True, [])
    assert (await _trj_source(world)).judged == "failed"
    assert await _trj_rows(world) == []


async def test_a_stored_duration_past_six_hours_is_refused_before_any_tick(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with world.maker() as session:
        entity = await run_store.record(session, world.pid, world.run_id)
        held = entity.attrs[run_store.RECORDING]
        over = {**held["source"], "duration_ms": it.MAX_RECORDING_SECONDS * 1000 + 1}
        entity.attrs = {**entity.attrs, run_store.RECORDING: {**held, "source": over}}
        await session.commit()
    with _trj_ticks(monkeypatch) as ticks:
        outcome = await _trj_judge(world)
    assert (outcome.failed, ticks) == (True, [])
    assert await _trj_rows(world) == []


async def test_a_two_hour_recording_with_samples_at_its_ends_judges_in_at_most_7200_ticks(
    app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    world = await _trj_world(app, engine, team, tmp_path, edit=_trj_stretch(6, 7188))
    with _trj_ticks(monkeypatch) as ticks:
        began = time.monotonic()
        outcome = await _trj_judge(world)
        spent = time.monotonic() - began
    assert not outcome.failed and outcome.parts == 2
    assert len(ticks) <= 7_200
    assert ticks == sorted(ticks) and len(set(ticks)) == len(ticks)  # at most one a second
    started = run_store.summary(await _trj_entity(world)).started_at
    assert [started + timedelta(seconds=s) for s in range(1, 7)] == ticks[:6]  # every busy one
    assert ticks[-1] >= started + timedelta(seconds=7_199)
    assert spent < 60, spent
    assert (await _trj_source(world)).judged == "done"
    gaps = _trj_rule(await _trj_rows(world), "stream_gap", world.arm)
    seen = [datetime.fromisoformat(g.attrs["evidence"]["last_seen_at"]) for g in gaps]
    assert seen and all(at < started + timedelta(seconds=8) for at in seen)  # recorded time


async def test_a_judging_past_its_wall_bound_saves_failed_and_keeps_the_run(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(it, "JUDGE_WALL_SECONDS", 1)
    original = WindowEvaluator.tick

    async def slow(self: WindowEvaluator, view: Any) -> list[uuid.UUID]:
        await asyncio.sleep(0.2)
        return await original(self, view)

    monkeypatch.setattr(WindowEvaluator, "tick", slow)
    before = await _trj_manifest(world)
    with caplog.at_level(logging.INFO, logger=judge_recording.__module__):
        outcome = await _trj_judge(world)
    assert outcome.failed
    bound = f"recording judging past its wall bound: project={world.pid} run={world.run_id}"
    assert bound in [record.getMessage() for record in caplog.records]
    assert (await _trj_source(world)).judged == "failed"
    after = await _trj_manifest(world)
    assert (after.segments, after.parts, after.findings) == (before.segments, before.parts, [])


async def test_a_run_with_no_mapped_part_judges_nothing_and_saves_done(
    app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    world = await _trj_world(app, engine, team, tmp_path, mapped=False)
    with _trj_ticks(monkeypatch) as ticks:
        outcome = await _trj_judge(world)
    assert outcome == JudgeOutcome(findings=0, parts=0, failed=False) and ticks == []
    source = await _trj_source(world)
    assert (source.judged, source.judged_parts) == ("done", [])
    assert (await _trj_manifest(world)).findings == []


async def test_a_run_that_is_no_recording_is_refused(
    world: _TrjWorld, caplog: pytest.LogCaptureFixture
) -> None:
    async with world.maker() as session:
        entity = await run_store.record(session, world.pid, world.run_id)
        held = {k: v for k, v in entity.attrs[run_store.RECORDING].items() if k != "source"}
        entity.attrs = {**entity.attrs, run_store.RECORDING: held}
        await session.commit()
    with caplog.at_level(logging.INFO, logger=judge_recording.__module__):
        assert (await _trj_judge(world)).failed
    assert await _trj_rows(world) == []
    ids = f"project={world.pid} run={world.run_id}"
    refused = f"recording judging refused: {ids} reason=not_a_recording"
    assert refused in [record.getMessage() for record in caplog.records]


async def test_part_ids_judges_only_those_parts(
    world: _TrjWorld, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger=judge_recording.__module__):
        outcome = await _trj_judge(world, part_ids={world.arm})
    rows = await _trj_rows(world)
    assert outcome.parts == 1 and rows
    ids = f"project={world.pid} run={world.run_id}"
    judged = f"recording judged: {ids} findings={outcome.findings} parts=1"
    assert judged in [record.getMessage() for record in caplog.records]
    assert {row.attrs["subjects"][0] for row in rows} == {str(world.arm)}
    assert {row.part_id for row in (await _trj_source(world)).judged_parts} == {world.arm}


# ── judging again ─────────────────────────────────────────────────────────────────────────────


async def test_judging_the_same_run_again_bumps_the_counts_and_raises_no_second_row(
    world: _TrjWorld,
) -> None:
    await _trj_judge(world)
    first = {row.id: row.attrs["count"] for row in await _trj_rows(world)}
    await _trj_judge(world)  # a new evaluator, the same rules, subjects and bucket
    again = {row.id: row.attrs["count"] for row in await _trj_rows(world)}
    assert set(again) == set(first)
    assert all(again[key] > first[key] for key in first)
    held = _trj_by_id(await _trj_manifest(world))
    assert {key: held[key].count for key in held} == again


async def _trj_dismiss(world: _TrjWorld, finding: uuid.UUID, ago: timedelta | None) -> None:
    """Alice dismisses it (24 h); `ago`: on a clock that long ago, so the cool-down is over."""
    async with world.maker() as session:
        if ago is None:
            await dismiss_finding(session, world.pid, finding, world.team.alice_id)
        else:
            then = utcnow() - ago
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(graph_findings, "utcnow", lambda: then)
                await dismiss_finding(session, world.pid, finding, world.team.alice_id)
        await session.commit()


async def _trj_open_lists(world: _TrjWorld) -> set[uuid.UUID]:
    """Every finding id any status's list (no run named) answers."""
    seen: set[uuid.UUID] = set()
    async with world.maker() as session:
        for status in get_args(FindingStatus):
            rows, _ = await list_findings(session, world.pid, status=status, limit=500)
            seen |= {row.id for row in rows}
    return seen


async def test_the_repair_re_raise_reopens_an_expired_dismissal_and_keeps_an_acknowledgement(
    world: _TrjWorld,
) -> None:
    await _trj_judge(world)
    rows = await _trj_rows(world)
    (frozen,) = _trj_rule(rows, "sensor_frozen", world.camera)
    (limit,) = _trj_rule(rows, "sensor_out_of_range", world.arm)
    await _trj_dismiss(world, frozen.id, timedelta(days=2))
    async with world.maker() as session:
        await acknowledge_finding(session, world.pid, limit.id, world.team.alice_id)
        await session.commit()
    await _trj_judge(world, part_ids={world.camera, world.arm})
    after = {row.id: row for row in await _trj_rows(world)}
    assert after[frozen.id].attrs["status"] == "open"
    assert after[limit.id].attrs["status"] == "acknowledged"
    for row in (frozen, limit):
        assert after[row.id].attrs["count"] > row.attrs["count"]
    assert not {frozen.id, limit.id} & await _trj_open_lists(world)
    held = _trj_by_id(await _trj_manifest(world))
    for key in (frozen.id, limit.id):
        assert held[key].count == after[key].attrs["count"]
        assert held[key].last_seen == datetime.fromisoformat(after[key].attrs["last_seen"])


async def test_a_dismissal_inside_its_cool_down_stays_dismissed(world: _TrjWorld) -> None:
    await _trj_judge(world)
    (frozen,) = _trj_rule(await _trj_rows(world), "sensor_frozen", world.camera)
    await _trj_dismiss(world, frozen.id, None)
    await _trj_judge(world, part_ids={world.camera})
    (again,) = [row for row in await _trj_rows(world) if row.id == frozen.id]
    assert again.attrs["status"] == "dismissed"
    assert again.attrs["count"] > frozen.attrs["count"]


# ── it tells no one ───────────────────────────────────────────────────────────────────────────


async def test_a_judging_makes_no_model_call_no_notice_and_leaves_the_live_ring_untouched(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def forbidden(provider: str, *_args: Any, **_kwargs: Any) -> Any:
        calls.append(provider)
        raise AssertionError("a judging made a model call")

    monkeypatch.setattr(gateway, "_select_adapter", forbidden)
    told: list[Any] = []
    built = WindowEvaluator.__init__

    def watched(self: WindowEvaluator, *args: Any, **kwargs: Any) -> None:
        told.append(kwargs.get("on_raised"))
        built(self, *args, **kwargs)

    monkeypatch.setattr(WindowEvaluator, "__init__", watched)
    outcome = await _trj_judge(world)
    assert outcome.findings > 0 and calls == [] and told == [None]
    assert world.app.state.bench_events.recent(world.pid, 100) == []
