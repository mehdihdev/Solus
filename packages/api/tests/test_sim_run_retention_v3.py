"""SOLUSDEV-330 P4-20: sim-run retention of a run recorded from P4 (docs/api/bench-runs.md,
"Retention").

A pruned sim run loses every segment and sensor file its record lists (`recording.segments`,
`sensor_ids`): their rows soft-deleted and no longer retained in the commit that stamps the
record, their bytes deleted after it. The `.solus` document it was filed as before P4 is removed
(`solus_config.delete_entry`). A real session is never pruned; a pinned or a baseline sim run
keeps all of it."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunManifest, RunSummary, SensorReference, SimRunInfo
from solus_api.livebench.runs.recording_types import RecordingSegment, RunRecording
from solus_api.livebench.runs.sim_run_retention import PruneReport, prune_sim_runs
from solus_api.models import Artifact, GraphEntity, SolusEntry, SolusSection
from solus_api.services.artifacts import RECORDING_TOOL, RUN_SENSOR_TOOL, create_artifact
from solus_api.services.solus_config import add_artifact_entry
from solus_api.storage import LocalArtifactStore
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_sim_run_retention import NOW, OLD, Maker, _setup

_TSR_BYTES = b"run file bytes"


@dataclass(frozen=True)
class _TsrRun:
    run: uuid.UUID
    files: tuple[uuid.UUID, ...]  # the two segments, then the camera frame
    document: uuid.UUID | None  # the `.solus` entry it was filed as before P4


async def _tsr_file(
    db: AsyncSession, store: LocalArtifactStore, project: uuid.UUID, user: uuid.UUID, tool: str
) -> uuid.UUID:
    artifact = await create_artifact(
        db,
        store,
        project_id=project,
        created_by=user,
        data=_TSR_BYTES,
        media_type="application/octet-stream",
        source_tool=tool,
        tool_call_id=None,
    )
    artifact.retained = True
    await db.commit()
    return artifact.id


def _tsr_segments(ids: list[uuid.UUID], start: Any) -> RunRecording:
    rows = [
        RecordingSegment(
            artifact_id=artifact,
            index=index,
            from_at=start,
            to_at=OLD,
            message_count=10,
            bytes=len(_TSR_BYTES),
        )
        for index, artifact in enumerate(ids)
    ]
    return RunRecording(mode="full", segments=rows, bytes=2 * len(_TSR_BYTES), written=20)


def _tsr_info(robot: uuid.UUID, origin: str, start: Any) -> RunSummary:
    return RunSummary.model_validate(
        {
            "id": uuid.uuid4(),
            "robot_id": robot,
            "name": f"{origin} session",
            "origin": origin,
            "status": "completed",
            "started_at": start,
            "ended_at": OLD,
        }
    )


async def _tsr_run(
    db: AsyncSession,
    store: LocalArtifactStore,
    project: uuid.UUID,
    user: uuid.UUID,
    *,
    origin: str = "sim",
    filed: bool = False,
    **flags: Any,
) -> _TsrRun:
    """A run ended 40 days ago with two full-rate segments and one camera frame, saved as a
    capture saves it; `filed`: its final manifest is also a `.solus` document, as a run finished
    before P4 was filed; `flags` stamped like `POST …/pin` and `…/baseline` do."""
    start, robot = OLD - timedelta(minutes=1), uuid.uuid4()
    segments = [await _tsr_file(db, store, project, user, RECORDING_TOOL) for _ in range(2)]
    # a recorded camera file, as `run_video_filing` keeps it (an import's is an unkept upload)
    sensor = await _tsr_file(db, store, project, user, RUN_SENSOR_TOOL)
    info = _tsr_info(robot, origin, start)
    frame = SensorReference(artifact_id=sensor, timestamp=start, kind="camera", device_id="cam/0")
    sim = SimRunInfo(provider="simulator", scene_ref="demo.sdf") if origin == "sim" else None
    manifest = RunManifest(robot_id=robot, started_at=start, sim=sim, sensors=[frame])
    entity = run_store.new_record(project, info, user)
    db.add(entity)
    await db.flush()
    recording = _tsr_segments(segments, start)
    await run_store.save(db, store, entity, info, manifest, user, final=True, recording=recording)
    document = None
    if filed:
        assert info.artifact_id is not None
        entry = await add_artifact_entry(
            db,
            project,
            SolusSection.DOCUMENTATION,
            subsection="guides",
            artifact_id=info.artifact_id,
            name=f"{info.name}.bench-run.json",
            created_by=user,
        )
        document = entry.id
    entity.attrs = {**entity.attrs, **flags}
    await db.commit()
    return _TsrRun(entity.id, (*segments, sensor), document)


async def _tsr_state(db: AsyncSession, store: LocalArtifactStore, artifact_id: uuid.UUID) -> str:
    """`deleted`: the row soft-deleted, no longer retained and its bytes gone; `live`: none of
    that; anything in between is a bug."""
    artifact = await db.get(Artifact, artifact_id, populate_existing=True)
    assert artifact is not None
    gone = (artifact.deleted_at is not None, not artifact.retained)
    bytes_gone = not (store.root / str(artifact_id)).exists()
    assert gone in {(True, True), (False, False)} and gone[0] == bytes_gone, (artifact_id, gone)
    return "deleted" if bytes_gone else "live"


async def _tsr_document(db: AsyncSession, entry_id: uuid.UUID) -> str:
    """`deleted` when the entry and its document node are both gone, `live` when neither is."""
    entry = await db.get(SolusEntry, entry_id, populate_existing=True)
    assert entry is not None and entry.entity_id is not None
    node = await db.get(GraphEntity, entry.entity_id, populate_existing=True)
    assert node is not None
    assert (entry.deleted_at is None) == (node.deleted_at is None), entry_id
    return "live" if entry.deleted_at is None else "deleted"


def _tsr_spy_deletes(
    monkeypatch: pytest.MonkeyPatch, maker: Maker, store: LocalArtifactStore
) -> dict[str, bool]:
    """Every key `store.delete` is called with, mapped to whether its row read as soft-deleted
    from another session at that moment (committed)."""
    seen: dict[str, bool] = {}
    real = store.delete

    async def spy(key: str) -> None:
        async with maker() as other:
            row = await other.get(Artifact, uuid.UUID(key))
            seen[key] = row is not None and row.deleted_at is not None
        await real(key)

    monkeypatch.setattr(store, "delete", spy)
    return seen


async def test_a_pruned_sim_run_loses_its_segments_sensor_file_and_filed_document(
    engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    maker, project, user = await _setup(engine)
    store = LocalArtifactStore(str(tmp_path))
    async with maker() as db:
        pruned = await _tsr_run(db, store, project, user, filed=True)
    seen = _tsr_spy_deletes(monkeypatch, maker, store)

    async with maker() as db:
        report = await prune_sim_runs(db, store, now=NOW, keep_newest=0)

    assert report == PruneReport(deleted=1, kept=0)
    async with maker() as db:
        for artifact_id in pruned.files:
            assert await _tsr_state(db, store, artifact_id) == "deleted"
        assert pruned.document is not None
        assert await _tsr_document(db, pruned.document) == "deleted"
        record = await db.get(GraphEntity, pruned.run)
        assert record is not None and record.deleted_at is None
        assert record.attrs["payload_deleted_at"] == NOW.isoformat()
    # every file's bytes went after the commit that soft-deleted its row
    assert {str(artifact_id) for artifact_id in pruned.files} <= set(seen)
    assert all(seen[str(artifact_id)] for artifact_id in pruned.files), seen


async def test_a_real_session_is_never_pruned(engine: AsyncEngine, tmp_path: Path) -> None:
    maker, project, user = await _setup(engine)
    store = LocalArtifactStore(str(tmp_path))
    async with maker() as db:
        real = await _tsr_run(db, store, project, user, origin="live", filed=True)

    async with maker() as db:
        assert await prune_sim_runs(db, store, now=NOW, keep_newest=0) == PruneReport(0, 0)

    async with maker() as db:
        for artifact_id in real.files:
            assert await _tsr_state(db, store, artifact_id) == "live"
        assert real.document is not None
        assert await _tsr_document(db, real.document) == "live"


async def test_a_pinned_or_baseline_sim_run_keeps_its_files(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    maker, project, user = await _setup(engine)
    store = LocalArtifactStore(str(tmp_path))
    async with maker() as db:
        pinned = await _tsr_run(db, store, project, user, filed=True, pinned=True)
        baseline = await _tsr_run(db, store, project, user, filed=True, baseline=True)

    async with maker() as db:
        assert await prune_sim_runs(db, store, now=NOW, keep_newest=0) == PruneReport(0, 2)

    async with maker() as db:
        for kept in (pinned, baseline):
            for artifact_id in kept.files:
                assert await _tsr_state(db, store, artifact_id) == "live"
            assert kept.document is not None
            assert await _tsr_document(db, kept.document) == "live"
