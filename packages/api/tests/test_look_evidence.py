"""SOLUSDEV-330 P7-06: the look's warning, its stills and its note (P7 spec 1.9, 1.10).

`keep_look` keeps a `raised` look as ONE bounded warning (`sol_look`, `source "sol"`, the fixed
headline) through `raise_finding`, with at most 3 stills and one note stored as owned, retained
artifacts whose `tool_call_id` is the bucket. The model's words are in the note only; the
finding's evidence holds ids and times. A dismissal sticks; a second raise bumps the count and
stores nothing; a full bucket keeps the note and no still; a failure writes nothing and leaves no
bytes behind; `keep_look` never raises."""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from solus_api.graph import kinds
from solus_api.graph.findings import dismiss_finding
from solus_api.livebench.looks.look_evidence import keep_look
from solus_api.livebench.looks.look_types import (
    LOOK_BUCKET_MAX_BYTES,
    LOOK_HEADLINE,
    LOOK_NOTE_MAX_BYTES,
    LookConcern,
    LookOutcome,
    LookRequest,
    LookResult,
    LookStill,
    OfferedPart,
)
from solus_api.models import Artifact, Domain, GraphEntity
from solus_api.services.artifacts import LOOK_NOTE_TOOL, LOOK_STILL_TOOL, add_artifact_row
from solus_api.storage.artifact_store import LocalArtifactStore
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _Team, _team

_TLE_MOMENT = datetime(2026, 11, 22, 10, 0, 0, tzinfo=UTC)
_TLE_SEES = "A belt hangs loose near the wrist"
_TLE_WHAT = "Check the wrist belt tension"
_TLE_CAMERA_NAME = "wrist_cam secret name"
_TLE_MOTOR_NAME = "elbow motor secret name"
_TLE_BASE_KEYS = {
    "look_id",
    "robot_id",
    "session_id",
    "window_start",
    "window_end",
    "camera_id",
    "trigger",
    "still_ids",
    "note_id",
}
_TLE_NOTE_KEYS = [
    "version",
    "look_id",
    "finding_id",
    "run_id",
    "camera_id",
    "trigger",
    "at",
    "sees",
    "what",
    "stills",
    "offered_ids",
    "scan_device",
    "asked_by",
    "asked",
]


@dataclass(frozen=True)
class _TleBench:
    """Alice's project with a robot, two cameras and a motor; Bob is her teammate."""

    team: _Team
    robot: uuid.UUID
    camera: uuid.UUID
    other_camera: uuid.UUID
    motor: uuid.UUID
    store: LocalArtifactStore


async def _tle_part(
    db: AsyncSession, project: uuid.UUID, kind: str, domain: Domain, name: str
) -> uuid.UUID:
    row = GraphEntity(project_id=project, kind=kind, domain=domain, name=name)
    db.add(row)
    await db.flush()
    return row.id


async def _tle_bench(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    tmp_path: Path,
) -> _TleBench:
    team = await _team(client, alice_headers, bob_headers)
    project = team.project_id
    robot = await _tle_part(db, project, "physical_robot", Domain.MECHANICAL, "Fixture robot")
    camera = await _tle_part(db, project, "camera", Domain.ELECTRICAL, _TLE_CAMERA_NAME)
    other = await _tle_part(db, project, "camera", Domain.ELECTRICAL, "base_cam")
    motor = await _tle_part(db, project, "motor", Domain.MECHANICAL, _TLE_MOTOR_NAME)
    await db.commit()
    store = LocalArtifactStore(str(tmp_path / "looks"))
    return _TleBench(team, robot, camera, other, motor, store)


def _tle_still(index: int) -> LookStill:
    at_us = int(_TLE_MOMENT.timestamp() * 1_000_000) + index * 100_000
    return LookStill(
        at_us=at_us, jpeg=b"\xff\xd8still" + bytes([index]) * 1000, width=640, height=360
    )


def _tle_request(
    bench: _TleBench, bucket: uuid.UUID, *, camera: uuid.UUID | None = None, **over: Any
) -> LookRequest:
    cam = OfferedPart("P1", camera or bench.camera, _TLE_CAMERA_NAME)
    motor = OfferedPart("P2", bench.motor, _TLE_MOTOR_NAME)
    request = LookRequest(
        project_id=bench.team.project_id,
        team_id=uuid.UUID(bench.team.team),
        billed_user=bench.team.alice_id,
        bucket=bucket,
        recorded=False,
        recording_run=None,
        camera=cam,
        offered=(cam, motor),
        moment=_TLE_MOMENT,
        stills=tuple(_tle_still(i) for i in range(3)),
        numbers={"P2": {"current_a": (12.375, "A", 40)}},
        scan=None,
        question=None,
        trigger="finding",
        root_id=bench.robot,
    )
    return replace(request, **over)


def _tle_raised(label: str = "P2") -> LookResult:
    return LookResult("raised", _TLE_SEES, LookConcern(part=label, what=_TLE_WHAT), 3, True)


async def _tle_findings(db: AsyncSession, project: uuid.UUID) -> list[GraphEntity]:
    rows = await db.scalars(
        select(GraphEntity)
        .where(GraphEntity.project_id == project, GraphEntity.kind == kinds.FINDING)
        .execution_options(populate_existing=True)
    )
    return [row for row in rows if row.attrs.get("rule_id") == "sol_look"]


async def _tle_artifacts(db: AsyncSession, project: uuid.UUID) -> list[Artifact]:
    rows = await db.scalars(
        select(Artifact)
        .where(
            Artifact.project_id == project,
            Artifact.source_tool.in_((LOOK_STILL_TOOL, LOOK_NOTE_TOOL)),
        )
        .order_by(Artifact.id)
        .execution_options(populate_existing=True)
    )
    return list(rows)


async def _tle_note(bench: _TleBench, finding: GraphEntity) -> dict[str, Any]:
    raw = await bench.store.get(finding.attrs["evidence"]["note_id"])
    assert len(raw) <= LOOK_NOTE_MAX_BYTES
    note: dict[str, Any] = json.loads(raw)
    return note


async def _tle_kept(
    db: AsyncSession, bench: _TleBench, request: LookRequest, result: LookResult | None = None
) -> uuid.UUID:
    finding_id = await keep_look(
        db, bench.store, request, result or _tle_raised(), look_id=uuid.uuid4()
    )
    assert finding_id is not None
    return finding_id


@pytest.fixture
async def bench(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    tmp_path: Path,
) -> _TleBench:
    return await _tle_bench(client, db, alice_headers, bob_headers, tmp_path)


async def test_a_raised_look_writes_exactly_one_warning_on_the_concern_part(
    db: AsyncSession, bench: _TleBench
) -> None:
    session, look = uuid.uuid4(), uuid.uuid4()
    request = _tle_request(bench, session)

    finding_id = await keep_look(db, bench.store, request, _tle_raised(), look_id=look)

    [row] = await _tle_findings(db, bench.team.project_id)
    assert row.id == finding_id
    attrs = row.attrs
    assert (attrs["rule_id"], attrs["severity"], attrs["source"]) == ("sol_look", "warning", "sol")
    assert attrs["headline"] == LOOK_HEADLINE and attrs["explanation"] == ""
    assert attrs["subjects"] == [str(bench.motor)]
    assert row.domain == Domain.MECHANICAL
    evidence = attrs["evidence"]
    assert set(evidence) == _TLE_BASE_KEYS
    assert evidence["look_id"] == str(look) and evidence["trigger"] == "finding"
    assert evidence["robot_id"] == str(bench.robot) and evidence["session_id"] == str(session)
    assert uuid.UUID(evidence["camera_id"]) == bench.camera
    assert evidence["window_start"] == (_TLE_MOMENT - timedelta(seconds=1)).isoformat()
    assert evidence["window_end"] == (_TLE_MOMENT + timedelta(seconds=1)).isoformat()
    assert len(evidence["still_ids"]) == 3
    written = json.dumps(attrs)
    for word in (_TLE_SEES, _TLE_WHAT, _TLE_CAMERA_NAME, _TLE_MOTOR_NAME, "12.375", "current_a"):
        assert word not in written
    recorded = pytest.importorskip("solus_api.graph.recorded_findings")
    assert recorded.is_recorded_finding(attrs) is False


async def test_the_bucket_names_the_session_and_the_camera(
    db: AsyncSession, bench: _TleBench
) -> None:
    session = uuid.uuid4()

    await _tle_kept(db, bench, _tle_request(bench, session))

    [row] = await _tle_findings(db, bench.team.project_id)
    rebuilt = await keep_look(
        db, bench.store, _tle_request(bench, session), _tle_raised(), look_id=uuid.uuid4()
    )
    assert rebuilt == row.id  # the same key: the bucket is f"{session}:{camera}"
    assert len(f"{session}:{bench.camera}") == 73


async def test_the_stills_and_the_note_are_owned_retained_artifacts(
    db: AsyncSession, bench: _TleBench
) -> None:
    session, look = uuid.uuid4(), uuid.uuid4()
    request = _tle_request(bench, session)

    finding_id = await keep_look(db, bench.store, request, _tle_raised(), look_id=look)

    [row] = await _tle_findings(db, bench.team.project_id)
    evidence = row.attrs["evidence"]
    artifacts = {a.id: a for a in await _tle_artifacts(db, bench.team.project_id)}
    assert len(artifacts) == 4
    for still_id, still in zip(evidence["still_ids"], request.stills, strict=True):
        kept = artifacts[uuid.UUID(still_id)]
        assert (kept.source_tool, kept.media_type) == (LOOK_STILL_TOOL, "image/jpeg")
        assert await bench.store.get(still_id) == still.jpeg
    note_row = artifacts[uuid.UUID(evidence["note_id"])]
    assert (note_row.source_tool, note_row.media_type) == (LOOK_NOTE_TOOL, "application/json")
    for kept in artifacts.values():
        assert kept.retained is True and kept.tool_call_id == str(session)
        assert kept.created_by == bench.team.alice_id
    note = await _tle_note(bench, row)
    assert note_row.size_bytes == len(await bench.store.get(evidence["note_id"]))
    assert list(note) == _TLE_NOTE_KEYS
    assert note["version"] == 1 and note["look_id"] == str(look)
    assert note["finding_id"] == str(finding_id) and note["run_id"] is None
    assert note["camera_id"] == str(bench.camera) and note["trigger"] == "finding"
    assert note["at"] == _TLE_MOMENT.isoformat()
    assert (note["sees"], note["what"]) == (_TLE_SEES, _TLE_WHAT)
    assert [s["artifact_id"] for s in note["stills"]] == evidence["still_ids"]
    first = note["stills"][0]
    assert (first["width"], first["height"]) == (640, 360)
    assert first["at"] == _TLE_MOMENT.isoformat()


async def test_a_teammate_reads_no_camera_among_the_subjects(
    client: AsyncClient, db: AsyncSession, bench: _TleBench, bob_headers: dict[str, str]
) -> None:
    finding_id = await _tle_kept(db, bench, _tle_request(bench, uuid.uuid4()))

    read = await client.get(bench.team.url("findings", str(finding_id)), headers=bob_headers)

    assert read.status_code == 200, read.text
    data = read.json()["data"]
    assert [s["id"] for s in data["subject_entities"]] == [str(bench.motor)]
    assert _TLE_CAMERA_NAME not in read.text
    assert _TLE_SEES not in read.text and _TLE_WHAT not in read.text


async def test_the_camera_is_a_subject_only_when_it_is_the_concern(
    db: AsyncSession, bench: _TleBench
) -> None:
    await _tle_kept(db, bench, _tle_request(bench, uuid.uuid4()), _tle_raised("P1"))

    [row] = await _tle_findings(db, bench.team.project_id)
    assert row.attrs["subjects"] == [str(bench.camera)]
    assert row.domain == Domain.ELECTRICAL


async def test_a_live_look_while_its_session_records_names_the_run(
    db: AsyncSession, bench: _TleBench
) -> None:
    run = uuid.uuid4()
    request = _tle_request(bench, uuid.uuid4(), recording_run=run)

    await _tle_kept(db, bench, request)

    [row] = await _tle_findings(db, bench.team.project_id)
    evidence = row.attrs["evidence"]
    assert set(evidence) == _TLE_BASE_KEYS | {"run_id"}
    assert evidence["run_id"] == str(run) and "recorded" not in evidence
    assert (await _tle_note(bench, row))["run_id"] == str(run)


async def test_a_recorded_looks_evidence_note_and_stills_name_the_run(
    db: AsyncSession, bench: _TleBench
) -> None:
    """What names the run (the filing into the run is test_look_recorded's); the bucket carries
    the asker, so a teammate's look on the same camera and part is its own row (B13 (b))."""
    run = uuid.uuid4()
    request = _tle_request(bench, run, recorded=True)

    first = await _tle_kept(db, bench, request)
    bob = uuid.UUID(bench.team.bob["id"])
    his = await _tle_kept(db, bench, replace(request, billed_user=bob))

    rows = {r.id: r for r in await _tle_findings(db, bench.team.project_id)}
    assert set(rows) == {first, his} and rows[first].attrs["count"] == 1
    row = rows[first]
    evidence = row.attrs["evidence"]
    assert set(evidence) == _TLE_BASE_KEYS | {"run_id", "recorded"}
    assert evidence["run_id"] == str(run) and evidence["recorded"] is True
    assert evidence["session_id"] == str(run)
    assert (await _tle_note(bench, row))["run_id"] == str(run)
    assert {a.tool_call_id for a in await _tle_artifacts(db, bench.team.project_id)} == {str(run)}
    recorded = pytest.importorskip("solus_api.graph.recorded_findings")
    assert recorded.is_recorded_finding(row.attrs) is True


async def test_two_cameras_concerns_on_one_part_in_one_session_are_two_rows(
    db: AsyncSession, bench: _TleBench
) -> None:
    session = uuid.uuid4()

    first = await _tle_kept(db, bench, _tle_request(bench, session))
    second = await _tle_kept(db, bench, _tle_request(bench, session, camera=bench.other_camera))

    assert first != second
    rows = await _tle_findings(db, bench.team.project_id)
    assert {r.attrs["evidence"]["camera_id"] for r in rows} == {
        str(bench.camera),
        str(bench.other_camera),
    }


async def test_another_bucket_is_another_row(db: AsyncSession, bench: _TleBench) -> None:
    first = await _tle_kept(db, bench, _tle_request(bench, uuid.uuid4()))
    second = await _tle_kept(db, bench, _tle_request(bench, uuid.uuid4()))

    assert first != second
    assert len(await _tle_findings(db, bench.team.project_id)) == 2


async def test_a_second_raise_bumps_the_count_and_stores_nothing(
    db: AsyncSession, bench: _TleBench
) -> None:
    session = uuid.uuid4()
    first = await _tle_kept(db, bench, _tle_request(bench, session))
    [row] = await _tle_findings(db, bench.team.project_id)
    kept = (row.attrs["evidence"]["still_ids"], row.attrs["evidence"]["note_id"])
    look = uuid.uuid4()

    again = await keep_look(
        db, bench.store, _tle_request(bench, session), _tle_raised(), look_id=look
    )

    assert again == first
    [row] = await _tle_findings(db, bench.team.project_id)
    assert row.attrs["count"] == 2
    evidence = row.attrs["evidence"]
    assert (evidence["still_ids"], evidence["note_id"]) == kept
    assert evidence["look_id"] == str(look)
    assert len(await _tle_artifacts(db, bench.team.project_id)) == 4


async def test_a_dismissed_look_finding_is_not_reopened(db: AsyncSession, bench: _TleBench) -> None:
    session = uuid.uuid4()
    first = await _tle_kept(db, bench, _tle_request(bench, session))
    await dismiss_finding(db, bench.team.project_id, first, bench.team.alice_id, cooldown_hours=0)
    await db.commit()

    again = await keep_look(
        db, bench.store, _tle_request(bench, session), _tle_raised(), look_id=uuid.uuid4()
    )

    assert again is None
    [row] = await _tle_findings(db, bench.team.project_id)
    assert row.attrs["status"] == "dismissed" and row.attrs["count"] == 1
    assert len(await _tle_artifacts(db, bench.team.project_id)) == 4


async def _tle_fill(db: AsyncSession, bench: _TleBench, bucket: uuid.UUID, size: int) -> None:
    """A row of `size` bytes in the bucket, as an earlier look's still would be."""
    await add_artifact_row(
        db,
        bench.store,
        uuid.uuid4(),
        project_id=bench.team.project_id,
        created_by=bench.team.alice_id,
        size_bytes=size,
        media_type="image/jpeg",
        source_tool=LOOK_STILL_TOOL,
        tool_call_id=str(bucket),
    )
    await db.commit()


async def test_a_full_bucket_keeps_the_note_and_no_still(
    db: AsyncSession, bench: _TleBench
) -> None:
    session = uuid.uuid4()
    await _tle_fill(db, bench, session, LOOK_BUCKET_MAX_BYTES)

    await _tle_kept(db, bench, _tle_request(bench, session))

    [row] = await _tle_findings(db, bench.team.project_id)
    assert row.attrs["evidence"]["still_ids"] == []
    assert (await _tle_note(bench, row))["stills"] == []
    kinds_kept = [a.source_tool or "" for a in await _tle_artifacts(db, bench.team.project_id)]
    assert sorted(kinds_kept) == sorted([LOOK_STILL_TOOL, LOOK_NOTE_TOOL])


async def test_stills_are_dropped_from_the_last_first(db: AsyncSession, bench: _TleBench) -> None:
    session = uuid.uuid4()
    request = _tle_request(bench, session)
    one = len(request.stills[0].jpeg)
    await _tle_fill(
        db, bench, session, LOOK_BUCKET_MAX_BYTES - LOOK_NOTE_MAX_BYTES - one - one // 2
    )

    await _tle_kept(db, bench, request)

    [row] = await _tle_findings(db, bench.team.project_id)
    [still_id] = row.attrs["evidence"]["still_ids"]
    assert await bench.store.get(still_id) == request.stills[0].jpeg


async def test_another_buckets_bytes_do_not_count(db: AsyncSession, bench: _TleBench) -> None:
    await _tle_fill(db, bench, uuid.uuid4(), LOOK_BUCKET_MAX_BYTES)

    await _tle_kept(db, bench, _tle_request(bench, uuid.uuid4()))

    [row] = await _tle_findings(db, bench.team.project_id)
    assert len(row.attrs["evidence"]["still_ids"]) == 3


class _TleFailingStore:
    """The bench's store, failing its `fail_at`-th put; it records what it was told to delete."""

    def __init__(self, inner: LocalArtifactStore, fail_at: int) -> None:
        self.backend = inner.backend
        self.inner, self.fail_at = inner, fail_at
        self.puts: list[str] = []
        self.deleted: list[str] = []

    async def put(self, key: str, data: bytes) -> None:
        if len(self.puts) + 1 == self.fail_at:
            raise OSError("disk full")
        self.puts.append(key)
        await self.inner.put(key, data)

    async def get(self, key: str) -> bytes:
        return await self.inner.get(key)

    async def delete(self, key: str) -> None:
        self.deleted.append(key)
        await self.inner.delete(key)


@pytest.mark.parametrize("fail_at", [2, 4])
async def test_a_store_failure_deletes_the_bytes_and_writes_nothing(
    db: AsyncSession, bench: _TleBench, fail_at: int
) -> None:
    """At the second still, and at the note's one write after the raise (the fourth put)."""
    store = _TleFailingStore(bench.store, fail_at)

    kept = await keep_look(
        db, store, _tle_request(bench, uuid.uuid4()), _tle_raised(), look_id=uuid.uuid4()
    )

    assert kept is None
    assert store.puts and sorted(set(store.deleted)) == sorted(set(store.puts))
    assert list(Path(bench.store.root).iterdir()) == []
    assert await _tle_findings(db, bench.team.project_id) == []
    assert await _tle_artifacts(db, bench.team.project_id) == []


@pytest.mark.parametrize("outcome", ["looked", "unreadable", "failed", "timed_out"])
async def test_a_look_that_raised_nothing_writes_nothing(
    db: AsyncSession, bench: _TleBench, outcome: LookOutcome
) -> None:
    result = LookResult(outcome, _TLE_SEES if outcome == "looked" else None, None, 3, True)

    kept = await keep_look(
        db, bench.store, _tle_request(bench, uuid.uuid4()), result, look_id=uuid.uuid4()
    )

    assert kept is None
    assert await _tle_findings(db, bench.team.project_id) == []
    assert await _tle_artifacts(db, bench.team.project_id) == []


async def test_a_concern_label_not_offered_writes_nothing(
    db: AsyncSession, bench: _TleBench, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    look = uuid.uuid4()

    kept = await keep_look(
        db, bench.store, _tle_request(bench, uuid.uuid4()), _tle_raised("P5"), look_id=look
    )

    assert kept is None
    assert await _tle_findings(db, bench.team.project_id) == []
    assert await _tle_artifacts(db, bench.team.project_id) == []
    assert any(str(look) in r.getMessage() for r in caplog.records)
    assert not any(_TLE_WHAT in r.getMessage() for r in caplog.records)


async def test_keep_look_never_raises(
    db: AsyncSession, bench: _TleBench, caplog: pytest.LogCaptureFixture
) -> None:
    """An unknown project, and a concern part deleted under the look: logged, nothing kept."""
    caplog.set_level(logging.INFO)
    unknown = _tle_request(bench, uuid.uuid4(), project_id=uuid.uuid4())

    assert await keep_look(db, bench.store, unknown, _tle_raised(), look_id=uuid.uuid4()) is None

    motor = await db.get(GraphEntity, bench.motor)
    assert motor is not None
    motor.deleted_at = _TLE_MOMENT
    await db.commit()
    gone = _tle_request(bench, uuid.uuid4())
    assert await keep_look(db, bench.store, gone, _tle_raised(), look_id=uuid.uuid4()) is None
    assert await _tle_findings(db, bench.team.project_id) == []
    assert await _tle_artifacts(db, bench.team.project_id) == []
    assert list(Path(bench.store.root).iterdir()) == []
    assert not any(_TLE_SEES in r.getMessage() for r in caplog.records)
