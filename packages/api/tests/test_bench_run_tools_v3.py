"""SOLUSDEV-330 P4-15: SOL's run tools over a recorded session (P4 spec 1.12, 1.13).

`bench.open_run` builds its reader in `reading()` with the turn's session, so a window of a run
with segments reads the full-rate recording through the system-view fetch, as the member. Its
summary carries `recorded_count` and the shown write-up's `what_happened` lines (a line about a
part hidden from the member is dropped). A run of hardware hidden from a teammate is a refusal,
and nothing is fetched. `bench.what_changed` lists the revision rows and the grouped
`not_recorded`. The two descriptions of 1.13 read exactly as written.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.agent.tools import bench_run_tools
from solus_api.agent.tools.bench_run_tools import register_bench_run_tools
from solus_api.agent.tools.bench_tool_types import OPEN_RUN, WHAT_CHANGED
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.graph import kinds
from solus_api.graph.read_scope import current_scope
from solus_api.livebench.bench_subject_types import BenchDeps
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs import write_up_plan
from solus_api.livebench.runs.models import RunManifest, RunSummary
from solus_api.livebench.runs.recording_types import (
    RunRecording,
    RunRevision,
    RunWriteUp,
    WriteUpBlocks,
    WriteUpLine,
)
from solus_api.livebench.runs.run_signal_reader import SegmentFetch, segment_fetcher
from solus_api.models import utcnow
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_bench_run_tools import (
    _brt_code,
    _brt_deps,
    _brt_entity,
    _brt_keyed,
    _brt_ok,
    _BrtRig,
)
from test_in_graph import _team
from test_recorded_run_reader import (
    _TRD_START,
    _trd_ramp,
    _trd_row,
    _trd_segment,
    _trd_segment_artifact,
)
from test_run_subject import _hide

_TBT_ELBOW, _TBT_GRIP = "servo A", "servo B"
_TBT_OPEN = (
    "The detail is read from the full-rate recording when the run kept one, else from its sample."
)
_TBT_CHANGED = (
    "It reports firmware builds, code commits, CAD revisions, config versions, entity revisions "
    "with the data keys that changed, parts added and removed and device ids, and only what both "
    "runs recorded. Everything else is listed under not_recorded: say it was not recorded, never "
    "that it did not change."
)


@pytest.fixture
async def tbt(
    client: AsyncClient,
    app: FastAPI,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> AsyncIterator[_BrtRig]:
    team = await _team(client, alice_headers, bob_headers)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    yield _BrtRig(team, maker, _brt_deps(app, maker), app.state.artifact_store)


class _TbtFetches:
    """`segment_fetcher` as the tools call it: each fetch is kept with the member it was built
    for, the viewer bound when it ran and whether its session was still open."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.seen: list[tuple[uuid.UUID, uuid.UUID | None, bool]] = []
        real = segment_fetcher

        def spy(
            session: AsyncSession,
            artifacts: Any,
            record: Any,
            *,
            user_id: uuid.UUID,
            ttl_seconds: int,
        ) -> SegmentFetch:
            fetch = real(session, artifacts, record, user_id=user_id, ttl_seconds=ttl_seconds)

            async def fetched(project_id: uuid.UUID, artifact_id: uuid.UUID) -> bytes:
                viewer = current_scope(project_id).viewer_id
                self.seen.append((user_id, viewer, session.is_active))
                return await fetch(project_id, artifact_id)

            return fetched

        monkeypatch.setattr(bench_run_tools, "segment_fetcher", spy)


def _tbt_write_up(lines: Sequence[tuple[str, list[uuid.UUID]]]) -> RunWriteUp:
    happened = [WriteUpLine(text=text, part_ids=parts) for text, parts in lines]
    return RunWriteUp(
        state="written",
        sol_mode="expert",
        generated_at=utcnow(),
        model_made=False,
        plan_digest="0" * 64,
        blocks=WriteUpBlocks(what_happened=happened, findings=[]),
    )


async def _tbt_file(
    rig: _BrtRig,
    db: AsyncSession,
    app: FastAPI,
    parts: dict[uuid.UUID, str],
    *,
    robot: uuid.UUID | None = None,
    revisions: Sequence[RunRevision] = (),
    write_up: RunWriteUp | None = None,
    at: int = 0,
    signals: int = 0,
    stopped_ms: int | None = None,
) -> uuid.UUID:
    """A finished live run of Alice's, recorded from P4: every packet of `parts`' devices in one
    segment, a sample of one packet in ten, its recording and write-up on the record. With
    `signals` each packet carries that many more channels; with `stopped_ms` the recording
    stopped at the session cap then."""
    started = _TRD_START + timedelta(minutes=at)
    full = [p for device in parts.values() for p in _trd_ramp(device, 0, 10_000, 10)]
    extra = {f"s{i:02d}": float(i) for i in range(signals)}
    full = [p.model_copy(update={"values": {**p.values, **extra}}) for p in full]
    full = [p.model_copy(update={"timestamp": p.timestamp + timedelta(minutes=at)}) for p in full]
    data = _trd_segment(full)
    artifact = await _trd_segment_artifact(db, app, rig.project, rig.alice, data)
    row, _ = _trd_row(full, 0, artifact)
    part_ids = [str(part) for part in parts]
    subject: dict[str, Any] = (
        {"kind": "robot", "root_id": str(robot), "part_ids": part_ids}
        if robot is not None
        else {"kind": "part", "root_id": part_ids[0], "part_ids": part_ids}
    )
    manifest = RunManifest.model_validate(
        {
            "robot_id": str(robot) if robot is not None else None,
            "subject": subject,
            "started_at": started,
            "parts": [
                {"entity_id": str(part), "name": name, "device_id": name}
                for part, name in parts.items()
            ],
            "packets": [packet.model_dump() for packet in full[::10]],
            "devices": list(parts.values()),
            "sample_cell_ms": 100,
            "segments": [row.model_dump()],
            "revisions": [revision.model_dump() for revision in revisions],
        }
    )
    info = RunSummary.model_validate(
        {
            "id": uuid.uuid4(),
            "robot_id": str(robot) if robot is not None else None,
            "subject": subject,
            "name": f"Session {at}",
            "origin": "live",
            "status": "completed",
            "started_at": started,
            "ended_at": started + timedelta(seconds=10),
        }
    )
    record = run_store.new_record(rig.project, info, rig.alice, real=True)
    record.created_at = started
    db.add(record)
    await db.flush()
    stopped = None if stopped_ms is None else started + timedelta(milliseconds=stopped_ms)
    recording = RunRecording(
        mode="full",
        segments=[row],
        bytes=len(data),
        written=len(full),
        stopped_at=stopped,
        stop_reason=None if stopped is None else "session_cap",
    )
    await run_store.save(
        db,
        rig.artifacts,
        record,
        info,
        manifest,
        rig.alice,
        final=True,
        recording=recording,
        recorded_count=len(full),
        write_up=write_up,
    )
    return info.id


async def test_open_run_with_part_ids_reads_the_recording_in_the_turns_session(
    tbt: _BrtRig, db: AsyncSession, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetches = _TbtFetches(monkeypatch)
    elbow = await _brt_entity(db, tbt.project, "elbow")
    run_id = await _tbt_file(tbt, db, app, {elbow: _TBT_ELBOW})

    asked = {"run_id": str(run_id), "part_ids": [str(elbow)], "from_ms": 1000, "to_ms": 2000}
    rows = _brt_ok(await tbt.call(tbt.alice, OPEN_RUN, {**asked, "points": 10}))

    head, series = rows[0], rows[1]
    assert (head["source"], head["truncated"], head["series"]) == ("recording", False, 1)
    assert series["part_id"] == str(elbow) and series["device_id"] == _TBT_ELBOW
    # every 10 ms sample of the second: the sample keeps one packet in ten
    assert (series["lo"][0], series["hi"][-1]) == (10.0, 20.0)
    assert fetches.seen == [(tbt.alice, tbt.alice, True)]


async def test_open_run_coarsens_what_it_read_once_never_fetching_a_segment_again(
    tbt: _BrtRig, db: AsyncSession, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Twelve channels at 200 points overflow the answer, so the tool coarsens step by step;
    the one segment is fetched once whatever the steps (S3.7)."""
    fetches = _TbtFetches(monkeypatch)
    elbow = await _brt_entity(db, tbt.project, "elbow")
    run_id = await _tbt_file(tbt, db, app, {elbow: _TBT_ELBOW}, signals=11)
    asked = {"run_id": str(run_id), "part_ids": [str(elbow)], "from_ms": 0, "to_ms": 9990}

    rows = _brt_ok(await tbt.call(tbt.alice, OPEN_RUN, {**asked, "points": 200}))

    head = rows[0]
    assert (head["source"], head["series"], head["more"]) == ("recording", 12, 0)
    assert head["bucket_ms"] > 50  # coarser than the 200 points asked
    assert fetches.seen == [(tbt.alice, tbt.alice, True)]


async def test_open_run_says_a_window_past_the_session_caps_stop_was_cut(
    tbt: _BrtRig, db: AsyncSession, app: FastAPI
) -> None:
    elbow = await _brt_entity(db, tbt.project, "elbow")
    run_id = await _tbt_file(tbt, db, app, {elbow: _TBT_ELBOW}, stopped_ms=5000)
    asked = {"run_id": str(run_id), "part_ids": [str(elbow)], "points": 10}

    after = _brt_ok(await tbt.call(tbt.alice, OPEN_RUN, {**asked, "from_ms": 6000}))[0]
    before = _brt_ok(await tbt.call(tbt.alice, OPEN_RUN, {**asked, "from_ms": 1000, "to_ms": 4000}))

    assert after["truncated"] is True
    assert before[0]["truncated"] is False


@pytest.mark.parametrize(
    "far", [{"from_ms": 2**53 - 1}, {"from_ms": 1000, "to_ms": 2**53 - 1}], ids=["from", "to"]
)
async def test_open_run_with_a_huge_offset_answers_and_never_raises(
    tbt: _BrtRig, db: AsyncSession, app: FastAPI, far: dict[str, int]
) -> None:
    elbow = await _brt_entity(db, tbt.project, "elbow")
    run_id = await _tbt_file(tbt, db, app, {elbow: _TBT_ELBOW})

    asked = {"run_id": str(run_id), "part_ids": [str(elbow)], "points": 10, **far}
    head = _brt_ok(await tbt.call(tbt.alice, OPEN_RUN, asked))[0]

    assert head["source"] == "recording"
    assert head["series"] == (1 if far["from_ms"] == 1000 else 0)


async def test_open_runs_summary_carries_the_recorded_count_and_the_shown_write_up(
    tbt: _BrtRig, db: AsyncSession, app: FastAPI
) -> None:
    """A robot's run of the elbow and a gripper Alice keeps out of the graph: Bob reads the run
    without the line about the gripper; Alice reads every line."""
    robot = await _brt_entity(db, tbt.project, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _brt_entity(db, tbt.project, "elbow")
    grip = await _brt_entity(db, tbt.project, "gripper")
    await _hide(db, tbt.alice, grip)
    write_up = _tbt_write_up(
        [
            ("elbow: 1 signals recorded.", [elbow]),
            ("gripper: 1 signals recorded.", [grip]),
            ("12 samples were not recorded at full rate.", []),
        ]
    )
    parts = {elbow: _TBT_ELBOW, grip: _TBT_GRIP}
    run_id = await _tbt_file(tbt, db, app, parts, robot=robot, write_up=write_up)

    hers = _brt_ok(await tbt.call(tbt.alice, OPEN_RUN, {"run_id": str(run_id)}))[0]
    his = _brt_ok(await tbt.call(tbt.bob, OPEN_RUN, {"run_id": str(run_id)}))[0]

    assert hers["recorded_count"] == his["recorded_count"] == 2000
    # Both readers are in Guide mode (the default) and the stored write-up was written in
    # Expert mode: each reads it with the block's Guide line (P4 review round 1, S4.4/S5.2).
    guide = write_up_plan.GUIDE_LINES["what_happened"]
    assert hers["what_happened"] == [
        *(line.text for line in write_up.blocks.what_happened),
        guide,
    ]
    assert his["what_happened"] == [
        "elbow: 1 signals recorded.",
        "12 samples were not recorded at full rate.",
        guide,
    ]
    assert "gripper" not in str(his)


async def test_a_hidden_recording_is_a_refusal_for_a_teammate_and_nothing_is_fetched(
    tbt: _BrtRig, db: AsyncSession, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetches = _TbtFetches(monkeypatch)
    grip = await _brt_entity(db, tbt.project, "gripper")
    await _hide(db, tbt.alice, grip)
    run_id = await _tbt_file(tbt, db, app, {grip: _TBT_GRIP})
    asked = {"run_id": str(run_id), "part_ids": [str(grip)], "from_ms": 1000}

    result = await tbt.call(tbt.bob, OPEN_RUN, asked)

    assert _brt_code(result) == ToolErrorCode.NOT_FOUND
    assert fetches.seen == []
    assert _brt_ok(await tbt.call(tbt.alice, OPEN_RUN, asked))[0]["source"] == "recording"


def _tbt_revision(subject: uuid.UUID, what: str, value: str | None) -> RunRevision:
    state = "recorded" if value is not None else "unknown"
    fields = {"value": value} if value is not None else {"reason": "no producer"}
    return RunRevision.model_validate(
        {"what": what, "subject_id": subject, "subject_name": "brain", "state": state, **fields}
    )


async def test_what_changed_lists_the_revision_rows_and_the_grouped_not_recorded(
    tbt: _BrtRig, db: AsyncSession, app: FastAPI
) -> None:
    elbow = await _brt_entity(db, tbt.project, "elbow")
    brain = uuid.uuid4()
    runs = [
        await _tbt_file(
            tbt,
            db,
            app,
            {elbow: _TBT_ELBOW},
            revisions=[
                _tbt_revision(brain, "firmware_build", build),
                _tbt_revision(brain, "code_commit", None),
            ],
            at=at,
        )
        for at, build in enumerate(("a" * 64, "b" * 64))
    ]

    asked = {"run_id": str(runs[0]), "other_run_id": str(runs[1])}
    rows = _brt_ok(await tbt.call(tbt.bob, WHAT_CHANGED, asked))

    (changed,) = _brt_keyed(rows, "revisions")["items"]
    assert (changed["what"], changed["before"], changed["after"]) == (
        "firmware_build",
        "a" * 64,
        "b" * 64,
    )
    assert rows[0]["counts"]["revisions"] == 1
    grouped = {item["what"]: item for item in _brt_keyed(rows, "not_recorded")["items"]}
    assert grouped["code commit"]["count"] == 1 and grouped["code commit"]["names"] == ["brain"]
    assert grouped["swapped parts"]["count"] == 1
    assert "firmware build" not in grouped  # both runs recorded it (S4.1): it changed, it is told


def test_the_two_descriptions_read_as_written() -> None:
    described = _tbt_descriptions()
    assert _TBT_OPEN in described[OPEN_RUN]
    assert "not full-rate data for now" not in described[OPEN_RUN]
    assert _TBT_CHANGED in described[WHAT_CHANGED]
    assert "always are" not in described[WHAT_CHANGED]


def _tbt_descriptions() -> dict[str, str]:
    """Each run tool's description, registered as a turn registers them."""
    registry = ToolRegistry()
    deps = BenchDeps(
        local=None,
        settings=SimpleNamespace(artifact_ttl_seconds=60),
        manager=MagicMock(),
        captures=MagicMock(),
        artifacts=MagicMock(),
        hub=None,
    )
    register_bench_run_tools(registry, MagicMock(), uuid.uuid4(), user_id=uuid.uuid4(), deps=deps)
    return {tool.name: tool.description for tool in registry.list()}
