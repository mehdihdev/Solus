"""SOLUSDEV-330 P6-13: a converted recording filed as one recorded run (P6 spec 1.12, C1(d)).

The committed mcap fixture goes through the real converter (P6-11), then `file_recording`: the
channels resolve to the importer's parts (P6-12), every output file is stored from bytes whose
SHA-256 is the one the converter validated, and one transaction files the rows, the record and
the final save. A refusal stores nothing; `refile_mapping` adds one mapping to a filed run."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest
from solus_api.livebench.recordings import converter as cv
from solus_api.livebench.recordings import import_filing as fil
from solus_api.livebench.recordings.import_filing import (
    FiledRun,
    FilingRefusedError,
    file_recording,
    refile_mapping,
)
from solus_api.livebench.recordings.import_types import RecordingChannel
from solus_api.livebench.recordings.recording_mapping import ROS2_ALIAS_TAG
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.capture import run_finding_of
from solus_api.livebench.runs.models import (
    MAX_BYTES,
    MAX_PACKETS,
    MAX_RUN_FINDINGS,
    RunFinding,
    RunManifest,
    RunSubject,
    RunSummary,
    SensorReference,
    encode_manifest,
)
from solus_api.livebench.runs.run_recorder import recording_bytes_used
from solus_api.models import Artifact, Domain, GraphEdge, GraphEntity, Project, Team, User
from solus_api.services.artifacts import (
    CAPTURE_TOOL,
    RECORDING_TOOL,
    RUN_SENSOR_TOOL,
    add_artifact_row,
)
from solus_api.storage import LocalArtifactStore
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

_TIF_FIXTURE = Path(__file__).parent / "fixtures" / "recordings" / "bench_mcap_plain.mcap"
_TIF_JOINT = "/joint_states/arm"
_TIF_CAMERA = "/camera/image_raw"
_TIF_SCAN = "/scan"
_TIF_IMU = "/imu/data"
_TIF_TTL = 3600
_TIF_SOURCE_BYTES = 1_377_584
type _TifMaker = async_sessionmaker[AsyncSession]


class _TifStore:
    """A local artifact store that counts every key it was asked to keep and to remove."""

    def __init__(self, root: Path) -> None:
        self._inner = LocalArtifactStore(str(root))
        self.backend = self._inner.backend
        self.puts: list[str] = []
        self.deletes: list[str] = []

    async def put(self, key: str, data: bytes) -> None:
        self.puts.append(key)
        await self._inner.put(key, data)

    async def get(self, key: str) -> bytes:
        return await self._inner.get(key)

    async def delete(self, key: str) -> None:
        self.deletes.append(key)
        await self._inner.delete(key)

    def left(self) -> set[str]:
        return set(self.puts) - set(self.deletes)


@dataclasses.dataclass
class _TifWorld:
    """One project and its importer; an arm whose joint part answers `/joint_states/arm`, a
    camera part with the `ros2` alias `/camera/image_raw` (its own root), a free scanner part."""

    db: AsyncSession
    maker: _TifMaker
    store: _TifStore
    project: Project
    user: User
    parts: dict[str, GraphEntity] = dataclasses.field(default_factory=dict)

    @property
    def pid(self) -> uuid.UUID:
        return self.project.id

    async def entity(self, name: str, *, kind: str = "part", **extra: Any) -> GraphEntity:
        row = GraphEntity(
            project_id=self.pid, domain=Domain.PROJECT, kind=kind, origin="manual", name=name,
            **extra,
        )  # fmt: skip
        self.db.add(row)
        await self.db.flush()
        self.parts[name] = row
        return row

    async def robot(self, name: str, *parts: GraphEntity) -> GraphEntity:
        robot = await self.entity(name, kind="physical_robot")
        for part in parts:
            self.db.add(
                GraphEdge(
                    project_id=self.pid, src_id=robot.id, dst_id=part.id,
                    relation_type="contains", domain_pair="project<->project", origin="manual",
                )
            )  # fmt: skip
        await self.db.flush()
        return robot

    async def file(
        self, converted: cv.Converted, *, robot_id: uuid.UUID | None = None, run_id: uuid.UUID
    ) -> FiledRun:
        return await file_recording(
            self.maker, self.store, project_id=self.pid, user_id=self.user.id, run_id=run_id,
            name="bench_mcap_plain.mcap", robot_id=robot_id, source_bytes=_TIF_SOURCE_BYTES,
            converted=converted,
        )  # fmt: skip

    async def record(self, run_id: uuid.UUID) -> GraphEntity:
        async with self.maker() as session:
            return await run_store.record(session, self.pid, run_id)

    async def manifest(self, run_id: uuid.UUID) -> RunManifest:
        async with self.maker() as session:
            entity = await run_store.record(session, self.pid, run_id)
            return await run_store.load(session, self.store, entity, self.user.id, _TIF_TTL)

    async def rows(self, *tools: str) -> list[Artifact]:
        async with self.maker() as session:
            stmt = select(Artifact).where(
                Artifact.project_id == self.pid, Artifact.source_tool.in_(tools)
            )
            return list(await session.scalars(stmt))

    async def runs(self) -> int:
        async with self.maker() as session:
            stmt = select(func.count()).where(
                GraphEntity.project_id == self.pid, GraphEntity.kind == run_store.RUN_KIND
            )
            return int(await session.scalar(stmt) or 0)


async def _tif_world(
    db: AsyncSession, engine: AsyncEngine, root: Path, *, parts: bool
) -> _TifWorld:
    user = User(supabase_user_id=str(uuid.uuid4()), email=f"{uuid.uuid4()}@example.test")
    team = Team(name="Filing")
    db.add_all([user, team])
    await db.flush()
    project = Project(team_id=team.id, name="Filing", created_by=user.id)
    db.add(project)
    await db.flush()
    maker = async_sessionmaker(engine, expire_on_commit=False)
    world = _TifWorld(db, maker, _TifStore(root / "artifacts"), project, user)
    if parts:
        joint = await world.entity("Arm joint", external_ref=_TIF_JOINT)
        await world.robot("Arm", joint)
        alias = {"sim_aliases": [{"provider": ROS2_ALIAS_TAG, "device_id": _TIF_CAMERA}]}
        await world.entity("Camera", attrs=alias)
        await world.entity("Scanner")
    await db.commit()
    return world


async def _tif_convert(tmp_path: Path) -> tuple[uuid.UUID, cv.Converted]:
    """The plain fixture through the real converter, in a private spool of this test."""
    spool = tmp_path / "imports"
    spool.mkdir(mode=0o700)
    run_id, job = uuid.uuid4(), uuid.uuid4()
    answer = await cv.run_converter(
        _TIF_FIXTURE, run_id=run_id, format="mcap", work=spool / f"{job}.work",
        out=spool / f"{job}.out",
    )  # fmt: skip
    assert isinstance(answer, cv.Converted), answer
    return run_id, answer


@pytest.fixture
async def converted(tmp_path: Path) -> AsyncIterator[tuple[uuid.UUID, cv.Converted]]:
    yield await _tif_convert(tmp_path)


@pytest.fixture
async def world(db: AsyncSession, engine: AsyncEngine, tmp_path: Path) -> _TifWorld:
    return await _tif_world(db, engine, tmp_path, parts=True)


def _tif_files(converted: cv.Converted) -> list[str]:
    result = converted.result
    return [s.file for s in result.segments] + [s.segment.file for s in result.sensors]


def _tif_recording(entity: GraphEntity) -> rt.RunRecording:
    return rt.RunRecording.model_validate(entity.attrs[run_store.RECORDING])


def _tif_source(entity: GraphEntity) -> rt.RecordingSource:
    source = _tif_recording(entity).source
    assert source is not None
    return source


async def _tif_refused(
    world: _TifWorld, converted: cv.Converted, run_id: uuid.UUID,
    robot_id: uuid.UUID | None = None,
) -> str:  # fmt: skip
    """The filing is refused and leaves nothing: no row, no record, no stored byte."""
    with pytest.raises(FilingRefusedError) as refused:
        await world.file(converted, robot_id=robot_id, run_id=run_id)
    assert await world.rows(RECORDING_TOOL, RUN_SENSOR_TOOL, CAPTURE_TOOL) == []
    assert await world.runs() == 0
    assert world.store.left() == set()
    return refused.value.failure.reason


def _tif_said(caplog: pytest.LogCaptureFixture, words: str) -> list[str]:
    """Round 7, finding 5: the `key=value` part of each captured line of these fixed words (the
    context is in the message: the app's console sink drops `extra`)."""
    said = [record.getMessage().partition(": ") for record in caplog.records]
    return [pairs for spoken, _, pairs in said if spoken == words]


# ── the run ───────────────────────────────────────────────────────────────────────────────────


async def test_a_recording_files_one_recorded_run_of_its_mapped_parts(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted], caplog: pytest.LogCaptureFixture
) -> None:
    run_id, answer = converted
    joint, camera = world.parts["Arm joint"], world.parts["Camera"]
    with caplog.at_level(logging.INFO, logger=fil.__name__):
        filed = await world.file(answer, run_id=run_id)
    assert filed == FiledRun(run_id=run_id, mapped=2, channels=len(answer.result.channels))
    of = len(answer.result.channels)
    assert _tif_said(caplog, "recording filed") == [
        f"run={run_id} project={world.pid} mapped=2 of={of}"
    ]
    entity = await world.record(run_id)
    info = run_store.summary(entity)
    assert (info.origin, info.status, info.robot_id, info.session_ids) == (
        "recorded", "completed", None, [],
    )  # fmt: skip
    assert info.subject is not None and info.subject.kind == "recording"
    assert info.subject.part_ids == sorted([joint.id, camera.id])
    assert info.name == "bench_mcap_plain"
    arm = world.parts["Arm"]
    assert set(entity.attrs["subject_roots"]) == {str(arm.id), str(camera.id)}
    assert entity.attrs[run_store.REAL_SESSIONS] is True
    manifest = await world.manifest(run_id)
    evidence = {(p.entity_id, p.device_id, p.name) for p in manifest.parts}
    assert evidence == {(joint.id, _TIF_JOINT, "Arm joint"), (camera.id, _TIF_CAMERA, "Camera")}
    source = _tif_source(entity)
    mapped = {c.device_id: c.part_id for c in source.channels if c.part_id is not None}
    assert mapped == {_TIF_JOINT: joint.id, _TIF_CAMERA: camera.id}
    assert source.file_name == "bench_mcap_plain.mcap" and source.bytes == _TIF_SOURCE_BYTES


async def test_every_segment_is_a_retained_row_of_its_tool_and_holds_the_validated_bytes(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted]
) -> None:
    run_id, answer = converted
    await world.file(answer, run_id=run_id)
    entity = await world.record(run_id)
    recording, manifest = _tif_recording(entity), await world.manifest(run_id)
    telemetry = {row.id: row for row in await world.rows(RECORDING_TOOL)}
    sensors = {row.id: row for row in await world.rows(RUN_SENSOR_TOOL)}
    assert {s.artifact_id for s in recording.segments} == set(telemetry)
    assert [s.artifact_id for s in manifest.segments] == [s.artifact_id for s in recording.segments]
    assert set(entity.attrs[run_store.SENSOR_IDS]) == {str(key) for key in sensors}
    assert {s.artifact_id for s in manifest.sensors} == set(sensors)
    assert all(row.retained is True for row in [*telemetry.values(), *sensors.values()])
    assert {s.kind for s in manifest.sensors} == {"camera", "lidar"}
    assert all(s.segment is not None for s in manifest.sensors)
    assert recording.sensor_bytes == sum(row.size_bytes or 0 for row in sensors.values())
    assert recording.bytes == sum(row.size_bytes or 0 for row in telemetry.values())
    assert recording.sensor_devices is not None
    assert sorted(d.device_id for d in recording.sensor_devices) == sorted(
        {s.device_id for s in manifest.sensors}
    )
    stored = {
        hashlib.sha256(await world.store.get(str(key))).hexdigest()
        for key in [*telemetry, *sensors]
    }
    assert stored == {answer.digests[file] for file in _tif_files(answer)}


async def test_the_project_cap_grows_by_the_run_s_bytes_and_sensor_bytes(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted]
) -> None:
    run_id, answer = converted
    async with world.maker() as session:
        before = await recording_bytes_used(session, world.pid)
    await world.file(answer, run_id=run_id)
    recording = _tif_recording(await world.record(run_id))
    async with world.maker() as session:
        after = await recording_bytes_used(session, world.pid)
    assert after - before == recording.bytes + recording.sensor_bytes > 0


async def test_with_a_robot_the_subject_is_the_robot_s_and_another_robot_s_part_stays_unmapped(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted]
) -> None:
    run_id, answer = converted
    arm, joint = world.parts["Arm"], world.parts["Arm joint"]
    filed = await world.file(answer, robot_id=arm.id, run_id=run_id)
    entity = await world.record(run_id)
    info = run_store.summary(entity)
    assert filed.mapped == 1 and info.robot_id == arm.id
    assert info.subject is not None
    assert (info.subject.kind, info.subject.root_id, info.subject.part_ids) == (
        "robot", arm.id, [joint.id],
    )  # fmt: skip
    assert entity.attrs["subject_roots"] == [str(arm.id)]
    mapped = [c.device_id for c in _tif_source(entity).channels if c.part_id is not None]
    assert mapped == [_TIF_JOINT]


async def test_a_robot_less_recording_with_no_mapped_part_files_and_saves(
    db: AsyncSession, engine: AsyncEngine, tmp_path: Path,
    converted: tuple[uuid.UUID, cv.Converted],
) -> None:  # fmt: skip
    world = await _tif_world(db, engine, tmp_path, parts=False)
    run_id, answer = converted
    filed = await world.file(answer, run_id=run_id)
    info = run_store.summary(await world.record(run_id))
    assert filed.mapped == 0
    assert info.subject is not None and info.robot_id is None
    assert (info.subject.kind, info.subject.part_ids) == ("recording", [])
    assert (await world.manifest(run_id)).parts == []


async def test_a_bad_file_name_falls_back_to_a_recording_name_of_its_date(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted]
) -> None:
    run_id, answer = converted
    long_name = "r" * 130 + ".mcap"
    await file_recording(
        world.maker, world.store, project_id=world.pid, user_id=world.user.id, run_id=run_id,
        name=long_name, robot_id=None, source_bytes=_TIF_SOURCE_BYTES, converted=answer,
    )  # fmt: skip
    info = run_store.summary(await world.record(run_id))
    assert info.name == f"Recording {answer.result.started_at.date().isoformat()}"


# ── the run finding helper (1.14: why the judge passes its own now) ─────────────────────────


def _tif_finding(run_id: uuid.UUID, seen: datetime) -> GraphEntity:
    attrs = {
        "rule_id": "sensor_frozen", "severity": "warning", "count": 1,
        "first_seen": seen.isoformat(), "last_seen": seen.isoformat(),
        "headline": "Camera frozen", "subjects": [str(uuid.uuid4())],
        "evidence": {"session_id": str(run_id), "recorded": True},
    }  # fmt: skip
    return GraphEntity(id=uuid.uuid4(), kind="finding", name="Camera frozen", attrs=attrs)


def test_run_finding_of_keeps_a_recording_s_finding_with_now_and_drops_it_at_the_recorded_end() -> (
    None
):
    run_id, now = uuid.uuid4(), datetime.now(UTC)
    started = now - timedelta(days=30)
    info = RunSummary(
        id=run_id, subject=RunSubject(kind="recording", source="recording"), name="Old bag",
        origin="recorded", status="completed", started_at=started,
        ended_at=started + timedelta(seconds=12), session_ids=[run_id],
    )  # fmt: skip
    row = _tif_finding(run_id, now)
    kept = run_finding_of(row, info, now)
    assert isinstance(kept, RunFinding) and kept.finding_id == row.id
    assert info.ended_at is not None
    assert run_finding_of(row, info, info.ended_at) is None


# ── refusals: nothing filed ──────────────────────────────────────────────────────────────────


async def test_a_project_at_its_cap_refuses_project_cap_and_stores_nothing(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted], monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    run_id, answer = converted
    held = GraphEntity(
        project_id=world.pid, domain=Domain.PROJECT, kind=run_store.RUN_KIND, origin="system",
        name="Earlier", attrs={run_store.RECORDING: {"bytes": 1000, "sensor_bytes": 24}},
    )  # fmt: skip
    world.db.add(held)
    await world.db.commit()
    monkeypatch.setattr(rt, "PROJECT_RECORDING_CAP", 1024)
    with caplog.at_level(logging.INFO, logger=fil.__name__):
        with pytest.raises(FilingRefusedError) as refused:
            await world.file(answer, run_id=run_id)
    assert refused.value.failure == cv.ImportFailure("project_cap")
    assert _tif_said(caplog, "recording filing at the project cap") == [f"run={run_id}"]
    n = len(world.store.puts)
    assert _tif_said(caplog, "recording filing bytes removed") == [f"run={run_id} n={n}"]
    assert await world.rows(RECORDING_TOOL, RUN_SENSOR_TOOL, CAPTURE_TOOL) == []
    assert await world.runs() == 1  # the earlier one only
    assert world.store.puts and world.store.left() == set()


async def test_a_failing_third_artifact_row_rolls_back_and_deletes_every_stored_byte(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted], monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    run_id, answer = converted
    real, calls = add_artifact_row, []

    async def third_fails(*args: Any, **kwargs: Any) -> Artifact:
        calls.append(1)
        if len(calls) == 3:
            raise RuntimeError("the database went away")
        return await real(*args, **kwargs)

    monkeypatch.setattr("solus_api.services.artifacts.add_artifact_row", third_fails)
    with caplog.at_level(logging.INFO, logger=fil.__name__):
        assert await _tif_refused(world, answer, run_id) == "filing_failed"
    assert len(calls) == 3 and world.store.puts
    failed = f"run={run_id} project={world.pid} error=RuntimeError"
    assert _tif_said(caplog, "recording filing failed") == [failed]


# ── C6(a): the run's robot is checked again at filing, before any byte is stored ───────────────


async def _tif_robot_refused(
    world: _TifWorld, converted: cv.Converted, run_id: uuid.UUID, robot_id: uuid.UUID
) -> str:
    """Refused for its robot: nothing filed, and not one byte was ever put."""
    reason = await _tif_refused(world, converted, run_id, robot_id)
    assert world.store.puts == []
    return reason


async def test_an_unknown_robot_id_is_refused_before_any_byte_is_stored(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted], caplog: pytest.LogCaptureFixture
) -> None:
    run_id, answer = converted
    unknown = uuid.uuid4()
    with caplog.at_level(logging.WARNING):
        assert await _tif_robot_refused(world, answer, run_id, unknown) == "filing_failed"
    refusals = [r.getMessage() for r in caplog.records if "reason=robot" in r.getMessage()]
    assert refusals == [
        f"recording filing refused: run={run_id} project={world.pid} robot={unknown} reason=robot"
    ]


async def test_a_live_part_id_given_as_the_robot_is_refused(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted]
) -> None:
    run_id, answer = converted
    joint = world.parts["Arm joint"]
    assert await _tif_robot_refused(world, answer, run_id, joint.id) == "filing_failed"


async def test_a_robot_of_another_project_is_refused(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted]
) -> None:
    run_id, answer = converted
    other = Project(team_id=world.project.team_id, name="Other", created_by=world.user.id)
    world.db.add(other)
    await world.db.flush()
    robot = GraphEntity(
        project_id=other.id, domain=Domain.PROJECT, kind="physical_robot", origin="manual",
        name="Their arm",
    )  # fmt: skip
    world.db.add(robot)
    await world.db.commit()
    assert await _tif_robot_refused(world, answer, run_id, robot.id) == "filing_failed"


async def test_a_robot_deleted_after_the_converter_answered_is_refused(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted]
) -> None:
    run_id, answer = converted  # the converter has answered
    arm = world.parts["Arm"]
    arm.deleted_at = datetime.now(UTC)
    await world.db.commit()
    assert await _tif_robot_refused(world, answer, run_id, arm.id) == "filing_failed"


# ── C1(d): only the bytes the converter validated are filed ─────────────────────────────────


async def test_a_segment_rewritten_after_validation_is_refused_and_nothing_is_filed(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted], caplog: pytest.LogCaptureFixture
) -> None:
    run_id, answer = converted
    last = answer.out_dir / _tif_files(answer)[-1]
    data = bytearray(last.read_bytes())
    data[-1] ^= 0xFF
    last.write_bytes(bytes(data))  # same size, other bytes: what a left-behind process may do
    with caplog.at_level(logging.WARNING):
        assert await _tif_refused(world, answer, run_id) == "converter_failed"
    assert world.store.puts  # the earlier files were stored, then removed again
    said = [r.getMessage() for r in caplog.records]  # the run and the check, never the file name
    assert f"recording file refused at filing: run={run_id} check=digest" in said


async def test_a_segment_swapped_for_a_symlink_is_refused(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted], tmp_path: Path
) -> None:
    run_id, answer = converted
    target = answer.out_dir / _tif_files(answer)[0]
    elsewhere = tmp_path / "same-bytes.mcap"
    elsewhere.write_bytes(target.read_bytes())
    target.unlink()
    target.symlink_to(elsewhere)
    assert await _tif_refused(world, answer, run_id) == "converter_failed"


async def test_a_file_the_digests_do_not_name_is_never_read(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, answer = converted
    unnamed = _tif_files(answer)[-1]
    kept = {name: digest for name, digest in answer.digests.items() if name != unnamed}
    answer = dataclasses.replace(answer, digests=MappingProxyType(kept))
    opened: list[str] = []
    real_open: Callable[..., int] = os.open

    def spy(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        opened.append(os.fspath(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", spy)
    assert await _tif_refused(world, answer, run_id) == "converter_failed"
    assert not any(name.endswith(unnamed) for name in opened)


# ── bounds ───────────────────────────────────────────────────────────────────────────────────


def _tif_packets(started: datetime) -> list[dict[str, Any]]:
    """A sample of at least 4 MiB of packets, in at most MAX_PACKETS of them."""
    values = {f"s{index:02d}": 1234.5678 + index for index in range(48)}
    one = {"device_id": "/joint_states/arm", "timestamp": started.isoformat(), "values": values}
    count = min(MAX_PACKETS, -(-4 * 1024 * 1024 // len(json.dumps(one, separators=(",", ":")))))
    return [
        {**one, "timestamp": (started + timedelta(milliseconds=i)).isoformat()}
        for i in range(count)
    ]


def _tif_big_finding(index: int, at: datetime) -> dict[str, Any]:
    cause = {"kind": "k" * 64, "evidence_for": ["f" * 240] * 4, "evidence_against": ["a" * 240] * 4}
    windows = [{"from_at": at.isoformat(), "to_at": at.isoformat()}] * rt.MAX_OCCURRENCES
    return {
        "finding_id": str(uuid.uuid4()), "rule_id": f"rule_{index:03d}" + "r" * 120,
        "subjects": [str(uuid.uuid4()) for _ in range(64)], "severity": "critical",
        "count": 10**9, "first_seen": at.isoformat(), "last_seen": at.isoformat(),
        "headline": "h" * 512, "occurrences": windows, "causes": [cause] * rt.MAX_FINDING_CAUSES,
    }  # fmt: skip


async def test_the_worst_manifest_a_recording_files_still_encodes_within_8_mib(
    converted: tuple[uuid.UUID, cv.Converted],
) -> None:
    _, answer = converted
    at = answer.result.started_at
    segment = rt.SensorSegment(
        from_at=at, to_at=at, codec="image/jpeg", producer="recording", width=640, height=360,
        frame_count=10**9,
    )  # fmt: skip
    sensors = [
        SensorReference(
            artifact_id=uuid.uuid4(), timestamp=at, kind="camera",
            device_id=f"/c{index:04d}" + "d" * 506, segment=segment,
        )
        for index in range(1024)
    ]  # fmt: skip
    worst = RunManifest.model_validate(
        {
            **answer.manifest.model_dump(mode="json"),
            "packets": _tif_packets(at),
            "sensors": [s.model_dump(mode="json") for s in sensors],
            "findings": [_tif_big_finding(index, at) for index in range(MAX_RUN_FINDINGS)],
        }
    )
    sample = len(
        RunManifest(started_at=at, subject=worst.subject, packets=worst.packets).model_dump_json()
    )
    assert sample >= 4 * 1024 * 1024 - 1024
    assert len(encode_manifest(worst)) <= MAX_BYTES


def _tif_long_channels() -> list[RecordingChannel]:
    signals = [f"s{index:03d}" + "a" * 124 for index in range(rt.MAX_NUMERIC_LEAVES)]
    return [
        RecordingChannel(
            device_id=f"/t{index:03d}/" + "j" * 500, topic=f"/t{index:03d}" + "x" * 250,
            type="pkg/msg/" + "T" * 120, kind="scalar", count=1, signals=signals,
        )
        for index in range(rt.MAX_RECORDING_CHANNELS)
    ]  # fmt: skip


async def test_a_source_of_256_long_channels_is_cut_to_256_kib_and_counts_the_cut(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted], caplog: pytest.LogCaptureFixture
) -> None:
    run_id, answer = converted
    channels = _tif_long_channels()
    result = answer.result.model_copy(update={"channels": channels, "channels_cut": 3})
    with caplog.at_level(logging.INFO, logger=fil.__name__):
        await world.file(dataclasses.replace(answer, result=result), run_id=run_id)
    source = _tif_source(await world.record(run_id))
    cut = f"kept={len(source.channels)} of={len(channels)}"
    assert _tif_said(caplog, "recording source cut") == [cut]
    assert len(source.model_dump_json().encode()) <= fil.SOURCE_MAX_BYTES
    assert 0 < len(source.channels) < len(channels)
    assert source.channels == channels[: len(source.channels)]
    assert source.channels_cut == 3 + len(channels) - len(source.channels)


# ── refile_mapping ───────────────────────────────────────────────────────────────────────────


async def _tif_refile(world: _TifWorld, run_id: uuid.UUID, part: str, device: str) -> bool:
    return await refile_mapping(
        world.maker, world.store, project_id=world.pid, user_id=world.user.id, run_id=run_id,
        part_id=world.parts[part].id, device_id=device,
    )  # fmt: skip


async def test_refile_mapping_adds_one_part_evidence_and_keeps_the_recording(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted], caplog: pytest.LogCaptureFixture
) -> None:
    run_id, answer = converted
    await world.file(answer, run_id=run_id)
    before = await world.record(run_id)
    scanner = world.parts["Scanner"]
    assert await _tif_refile(world, run_id, "Scanner", _TIF_SCAN) is True
    after = await world.record(run_id)
    manifest = await world.manifest(run_id)
    assert (scanner.id, _TIF_SCAN) in {(p.entity_id, p.device_id) for p in manifest.parts}
    assert len(manifest.parts) == 3
    source = _tif_source(after)
    assert {c.device_id: c.part_id for c in source.channels}[_TIF_SCAN] == scanner.id
    assert str(scanner.id) in after.attrs["subject_roots"]
    assert _tif_recording(after).segments == _tif_recording(before).segments
    info = run_store.summary(after)
    assert info.subject is not None and scanner.id in info.subject.part_ids
    assert after.attrs[run_store.REAL_SESSIONS] is True
    # the same approval again: already done, nothing written
    caplog.clear()  # the first refile's line is captured too when a session's root level is INFO
    with caplog.at_level(logging.INFO, logger=fil.__name__):
        assert await _tif_refile(world, run_id, "Scanner", _TIF_SCAN) is True
    assert (await world.record(run_id)).attrs["checkpoint_id"] == after.attrs["checkpoint_id"]
    ids = f"project={world.pid} run={run_id} part={scanner.id}"
    assert _tif_said(caplog, "recording mapping refiled") == [f"{ids} outcome=done"]


async def test_refile_mapping_refuses_and_writes_nothing_when_its_checks_no_longer_hold(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted], caplog: pytest.LogCaptureFixture
) -> None:
    run_id, answer = converted
    spare = await world.entity("Spare")
    await world.db.commit()
    await world.file(answer, run_id=run_id)
    held = (await world.record(run_id)).attrs["checkpoint_id"]
    with caplog.at_level(logging.INFO, logger=fil.__name__):
        assert await _tif_refile(world, run_id, "Arm joint", _TIF_IMU) is False  # holds a channel
    joint = world.parts["Arm joint"].id
    said = f"project={world.pid} run={run_id} part={joint} reason=evidence"
    assert _tif_said(caplog, "recording mapping not refiled") == [said]
    assert await _tif_refile(world, run_id, "Spare", _TIF_JOINT) is False  # device is mapped
    assert await _tif_refile(world, run_id, "Spare", "/no/such/device") is False
    spare.deleted_at = datetime.now(UTC)
    await world.db.commit()
    assert await _tif_refile(world, run_id, "Spare", _TIF_IMU) is False  # not map_target's
    assert await _tif_refile(world, uuid.uuid4(), "Scanner", _TIF_SCAN) is False  # no run
    assert (await world.record(run_id)).attrs["checkpoint_id"] == held
