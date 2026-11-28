"""SOLUSDEV-330 P4-11: what a run's save writes (P4 spec 1.3, 1.8; decision 22).

A finished run is no longer filed into `.solus`: the final save still names its manifest
(`artifact_id`), so a full guides section never stops a run. A save states the recording's
`recording`, the manifest's `sensor_ids` and `recorded_count`, and the next save carries what it
is not given, the stored write-up too. A commit that fails after the manifest's bytes are stored
leaves no blob without a row. The read side's `recording_mode` comes from the record's
`recording` and is never stored in the summary."""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs import store_saving
from solus_api.livebench.runs.models import RunManifest, RunSummary, SensorReference
from solus_api.livebench.runs.recording_types import (
    RecordingSegment,
    RunRecording,
    RunWriteUp,
    WriteUpBlocks,
    WriteUpLine,
)
from solus_api.models import (
    Artifact,
    GraphEntity,
    SolusEntry,
    SolusEntryKind,
    SolusSection,
    utcnow,
)
from solus_api.services.artifacts import (
    RECORDING_TOOL,
    create_artifact,
    sweep_expired_artifacts,
)
from solus_api.services.solus_config import MAX_ENTRIES_PER_SECTION
from solus_api.storage import LocalArtifactStore
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_subject import _RS_START, _attrs, _project_of, _rs_summary, _saved

_TSS_BYTES = b"segment bytes"


def _tss_manifest(info: RunSummary, **fields: Any) -> RunManifest:
    return RunManifest(robot_id=info.robot_id, subject=info.subject, started_at=_RS_START, **fields)


def _tss_recording(**fields: Any) -> RunRecording:
    segment = RecordingSegment(
        artifact_id=uuid.uuid4(),
        index=0,
        from_at=_RS_START,
        to_at=_RS_START + timedelta(seconds=5),
        message_count=40,
        bytes=4096,
    )
    base: dict[str, Any] = {"mode": "full", "segments": [segment], "bytes": 4096, "written": 40}
    return RunRecording.model_validate({**base, **fields})


def _tss_write_up(text: str) -> RunWriteUp:
    line = WriteUpLine(text=text)
    return RunWriteUp(
        state="written",
        sol_mode="expert",
        generated_at=_RS_START,
        model_made=False,
        plan_digest="a" * 64,
        blocks=WriteUpBlocks(what_happened=[line], findings=[]),
    )


async def _tss_guides(db: AsyncSession, project: uuid.UUID) -> int:
    count = await db.scalar(
        select(func.count())
        .select_from(SolusEntry)
        .where(
            SolusEntry.project_id == project,
            SolusEntry.section == SolusSection.DOCUMENTATION,
            SolusEntry.deleted_at.is_(None),
        )
    )
    return int(count or 0)


def _tss_objects(app: FastAPI) -> set[str]:
    store = app.state.artifact_store
    assert isinstance(store, LocalArtifactStore)
    return {path.name for path in store.root.iterdir()}


async def _tss_sensor(db: AsyncSession, app: FastAPI, project: uuid.UUID, user: uuid.UUID) -> str:
    artifact = await create_artifact(
        db,
        app.state.artifact_store,
        project_id=project,
        created_by=user,
        data=b"frame",
        media_type="image/jpeg",
        source_tool=None,
        tool_call_id=None,
    )
    await db.commit()
    return str(artifact.id)


async def test_a_final_save_files_no_solus_entry_and_names_its_manifest(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project, alice = await _project_of(client, alice_headers)
    info = _rs_summary(status="running")
    record = await _saved(db, app, project, alice, info, final=False)
    before = await _tss_guides(db, project)

    info.status = "completed"
    await run_store.save(
        db, app.state.artifact_store, record, info, _tss_manifest(info), alice, final=True
    )

    attrs = await _attrs(db, info.id)
    assert info.artifact_id is not None
    assert attrs["summary"]["artifact_id"] == attrs["checkpoint_id"] == str(info.artifact_id)
    assert await _tss_guides(db, project) == before
    filed = await db.scalars(select(SolusEntry).where(SolusEntry.artifact_id == info.artifact_id))
    assert filed.first() is None
    retained = await db.get(Artifact, info.artifact_id, populate_existing=True)
    assert retained is not None and retained.retained is True


async def test_a_run_still_stops_and_reads_with_the_guides_section_full(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    """P2's failure: a full guides section made the final save raise, so the run never stopped."""
    project, alice = await _project_of(client, alice_headers)
    db.add_all(
        SolusEntry(
            project_id=project,
            section=SolusSection.DOCUMENTATION,
            subsection="guides",
            kind=SolusEntryKind.TEXT,
            text=f"note {n}",
            created_by=alice,
        )
        for n in range(MAX_ENTRIES_PER_SECTION)
    )
    await db.commit()
    info = _rs_summary(status="running")
    record = await _saved(db, app, project, alice, info, final=False)

    info.status = "completed"
    await run_store.save(
        db, app.state.artifact_store, record, info, _tss_manifest(info), alice, final=True
    )

    entity = await db.get(GraphEntity, info.id, populate_existing=True)
    assert entity is not None and entity.attrs["summary"]["status"] == "completed"
    loaded = await run_store.load(db, app.state.artifact_store, entity, alice, 3600)
    assert loaded.started_at == _RS_START
    assert await _tss_guides(db, project) == MAX_ENTRIES_PER_SECTION


async def test_a_save_that_fails_before_its_commit_leaves_no_blob(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    project, alice = await _project_of(client, alice_headers)
    info = _rs_summary(status="running")
    record = await _saved(db, app, project, alice, info, final=False)
    old_checkpoint = record.attrs["checkpoint_id"]
    before = _tss_objects(app)

    # every flush fails, so the save fails at its first (the new manifest row's): after the
    # bytes are stored and before the COMMIT. Nothing applied, so the bytes go (a failure of the
    # COMMIT itself keeps them: test_store_saving.py)
    async def refused(*_: object, **__: object) -> None:
        raise RuntimeError("database went away")

    store, stored = app.state.artifact_store, []
    put = store.put

    async def seen(key: str, data: bytes) -> None:
        stored.append(key)
        await put(key, data)

    monkeypatch.setattr(store, "put", seen)
    monkeypatch.setattr(db, "flush", refused)
    with pytest.raises(RuntimeError, match="went away"):
        await run_store.save(db, store, record, info, _tss_manifest(info), alice, final=False)
    assert len(stored) == 1 and stored[0] not in before  # a byte WAS stored before the failure
    assert _tss_objects(app) == before
    assert old_checkpoint in before  # the checkpoint the record still names is kept

    async def stuck(key: str) -> None:
        raise OSError("disk is read-only")

    monkeypatch.setattr(store, "delete", stuck)
    caplog.set_level(logging.WARNING, logger=store_saving.__name__)
    with pytest.raises(RuntimeError, match="went away"):
        await run_store.save(db, store, record, info, _tss_manifest(info), alice, final=True)
    assert "new run manifest cleanup failed" in caplog.text
    assert str(info.id) in caplog.text


async def test_the_recording_the_sensors_and_the_recorded_count_are_written_and_carried(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project, alice = await _project_of(client, alice_headers)
    sensor = await _tss_sensor(db, app, project, alice)
    info = _rs_summary(status="running")
    record = await _saved(db, app, project, alice, info, final=False)
    references = [
        SensorReference(
            artifact_id=uuid.UUID(sensor), timestamp=_RS_START, kind="camera", device_id="cam/0"
        )
    ]
    manifest = _tss_manifest(info, sensors=references)
    recording = _tss_recording(dropped=3)
    store = app.state.artifact_store

    await run_store.save(
        db,
        store,
        record,
        info,
        manifest,
        alice,
        final=False,
        recording=recording,
        recorded_count=42,
    )
    attrs = await _attrs(db, info.id)
    assert attrs["recording"] == recording.model_dump(mode="json")
    assert attrs["sensor_ids"] == [sensor]
    assert attrs["summary"]["recorded_count"] == 42

    # the next checkpoint is given no recording: it carries the one the record holds
    await run_store.save(db, store, record, info, _tss_manifest(info), alice, final=False)
    attrs = await _attrs(db, info.id)
    assert attrs["recording"] == recording.model_dump(mode="json")
    assert attrs["sensor_ids"] == []
    assert attrs["summary"]["recorded_count"] == 42

    finished = _tss_recording(dropped=3, stopped_at=_RS_START, stop_reason="session_cap")
    await run_store.save(
        db, store, record, info, manifest, alice, final=True, recording=finished, recorded_count=50
    )
    attrs = await _attrs(db, info.id)
    assert attrs["recording"] == finished.model_dump(mode="json")
    assert (attrs["sensor_ids"], attrs["summary"]["recorded_count"]) == ([sensor], 50)


async def test_a_run_saved_with_no_recorder_states_no_recording(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project, alice = await _project_of(client, alice_headers)
    info = _rs_summary(status="running")
    await _saved(db, app, project, alice, info, final=True)

    attrs = await _attrs(db, info.id)
    assert "recording" not in attrs and "write_up" not in attrs
    assert attrs["sensor_ids"] == []
    assert attrs["summary"]["recorded_count"] is None


async def test_a_final_save_writes_the_write_up_and_the_next_save_carries_it(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project, alice = await _project_of(client, alice_headers)
    info = _rs_summary(status="running")
    record = await _saved(db, app, project, alice, info, final=False)
    store = app.state.artifact_store
    first, second = _tss_write_up("Board: 2 signals recorded."), _tss_write_up("No findings.")

    with pytest.raises(ValueError, match="final save"):
        await run_store.save(
            db, store, record, info, _tss_manifest(info), alice, final=False, write_up=first
        )
    await db.rollback()
    assert "write_up" not in await _attrs(db, info.id)

    info.status = "completed"
    await run_store.save(
        db, store, record, info, _tss_manifest(info), alice, final=True, write_up=first
    )
    assert (await _attrs(db, info.id))["write_up"] == first.model_dump(mode="json")
    await run_store.save(db, store, record, info, _tss_manifest(info), alice, final=True)
    assert (await _attrs(db, info.id))["write_up"] == first.model_dump(mode="json")
    await run_store.save(
        db, store, record, info, _tss_manifest(info), alice, final=True, write_up=second
    )
    assert (await _attrs(db, info.id))["write_up"] == second.model_dump(mode="json")


async def test_the_ttl_sweep_never_deletes_a_retained_segment(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project, alice = await _project_of(client, alice_headers)
    store = app.state.artifact_store
    rows: list[Artifact] = []
    for retained in (True, False):
        artifact = await create_artifact(
            db,
            store,
            project_id=project,
            created_by=alice,
            data=_TSS_BYTES,
            media_type="application/x-mcap",
            source_tool=RECORDING_TOOL,
            tool_call_id=None,
        )
        artifact.retained = retained
        artifact.created_at = utcnow() - timedelta(days=30)
        rows.append(artifact)
    await db.commit()
    segment, stray = rows

    await sweep_expired_artifacts(db, store, ttl_seconds=3600)

    kept = await db.get(Artifact, segment.id, populate_existing=True)
    assert kept is not None and kept.deleted_at is None
    assert await store.get(str(segment.id)) == _TSS_BYTES
    swept = await db.get(Artifact, stray.id, populate_existing=True)
    assert swept is not None and swept.deleted_at is not None


async def test_recording_mode_reads_the_records_recording_and_is_never_stored(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project, alice = await _project_of(client, alice_headers)
    info = _rs_summary(status="running")
    record = await _saved(db, app, project, alice, info, final=False)
    assert run_store.summary(record).recording_mode is None  # a run saved before P4
    assert run_store.recording_mode_of(record) is None

    overview = _tss_recording(mode="overview_only", overview_only_reason="project_cap")
    read = run_store.summary(record).model_copy(update={"recording_mode": "full"})
    await run_store.save(
        db,
        app.state.artifact_store,
        record,
        read,
        _tss_manifest(info),
        alice,
        final=False,
        recording=overview,
    )

    attrs = await _attrs(db, info.id)
    assert "recording_mode" not in attrs["summary"]
    assert "recording_mode" in run_store.FLAGS
    assert run_store.recording_mode_of(record) == "overview_only"
    assert run_store.summary(record).recording_mode == "overview_only"
    for odd in ({"mode": "partial"}, "full", None):
        stray = GraphEntity(attrs={**attrs, "recording": odd})
        assert run_store.recording_mode_of(stray) is None
