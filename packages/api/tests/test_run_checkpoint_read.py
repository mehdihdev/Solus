"""SOLUSDEV-330 P4 gate (found by `test_run_capture_heartbeat` failing once under load): a read of
a recording run races its checkpoints.

Each save retires the checkpoint before it (the row in the save's commit, the bytes right after),
so a reader that read the record and then loads the manifest it named finds it gone when a
checkpoint landed in between: the run's detail answered 404 while the run was recording. The one
loader (`run_visibility.load_visible_runs`) reads the record again and loads once more; a run that
is not running, whose manifest cannot have been replaced, still answers its 404.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.runs import run_visibility, store
from solus_api.livebench.runs.models import RunManifest
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_capture_v3 import _tcv_feed, _tcv_manager, _tcv_record, _tcv_start
from test_run_recording_service import _RrsRig
from test_run_recording_service import rig as rig
from test_run_subject import _hide

#: long enough that only the test's own `persist` checkpoints
_TCR_NEVER = 3600.0


async def _tcr_load(
    rig: _RrsRig, db: AsyncSession, record: GraphEntity, viewer: uuid.UUID | None = None
) -> RunManifest:
    """The read of the manifest `record` names, through the one loader, as `viewer` (Alice)."""
    reader = viewer or rig.alice.id
    with bind_scope(GraphReadScope(rig.project, viewer_id=reader)):
        return await run_visibility.load_visible(db, rig.captures.artifacts, record, reader, 3600)


async def test_a_read_that_raced_a_checkpoint_loads_the_manifest_that_replaced_its_own(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    manager = _tcv_manager(rig, tmp_path / "spool", every=_TCR_NEVER)
    run, session_id = await _tcv_start(rig, db, manager)
    record = await _tcv_record(db, run.id)  # the reader has read the record ...
    named = record.attrs["checkpoint_id"]
    _tcv_feed(manager, rig, session_id, 3)

    await manager.persist(manager.active[run.id], final=False)  # ... and a checkpoint lands
    assert record.attrs["checkpoint_id"] == named  # the reader still holds the old name
    manifest = await _tcr_load(rig, db, record)

    assert len(manifest.packets) == 3  # the checkpoint that replaced it, not a 404
    assert record.attrs["checkpoint_id"] != named
    await manager.aclose()


async def test_a_stopped_runs_missing_manifest_is_still_not_found(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    manager = _tcv_manager(rig, tmp_path / "spool", every=_TCR_NEVER)
    run, _ = await _tcv_start(rig, db, manager)
    await manager.stop(run.id)
    record = await _tcv_record(db, run.id)
    assert store.summary(record).status != "running"
    await rig.captures.artifacts.delete(str(uuid.UUID(record.attrs["checkpoint_id"])))

    with pytest.raises(APIError) as gone:
        await _tcr_load(rig, db, record)

    assert (gone.value.status_code, gone.value.code) == (404, "not_found")


async def test_a_running_runs_manifest_that_is_really_gone_is_still_not_found(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No checkpoint replaced it: the record still names the same manifest after the re-read, so
    the 404 stands and the loader does not try again."""
    manager = _tcv_manager(rig, tmp_path / "spool", every=_TCR_NEVER)
    run, _ = await _tcv_start(rig, db, manager)
    record = await _tcv_record(db, run.id)
    await rig.captures.artifacts.delete(str(uuid.UUID(record.attrs["checkpoint_id"])))
    loads: list[object] = []
    real = store.load

    async def counted(*args: object, **kw: object) -> RunManifest:
        loads.append(args[2])
        return await real(*args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(store, "load", counted)

    with pytest.raises(APIError) as gone:
        await _tcr_load(rig, db, record)

    assert (gone.value.status_code, gone.value.code) == (404, "not_found")
    assert len(loads) == 1
    await manager.aclose()


async def test_a_read_that_raced_two_checkpoints_in_a_row_still_loads(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _tcv_manager(rig, tmp_path / "spool", every=_TCR_NEVER)
    run, session_id = await _tcv_start(rig, db, manager)
    record = await _tcv_record(db, run.id)
    capture = manager.active[run.id]
    _tcv_feed(manager, rig, session_id, 2)
    await manager.persist(capture, final=False)  # the first checkpoint the reader missed
    real, calls = store.load, [0]

    async def raced(*args: object, **kw: object) -> RunManifest:
        calls[0] += 1
        if calls[0] == 2:  # a second checkpoint lands between the re-read and the second load
            _tcv_feed(manager, rig, session_id, 2)
            await manager.persist(capture, final=False)
        return await real(*args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(store, "load", raced)

    manifest = await _tcr_load(rig, db, record)

    assert (len(manifest.packets), calls[0]) == (4, 3)
    await manager.aclose()


async def test_a_run_that_became_hidden_during_the_race_is_unknown_to_the_reader(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    """The reader's right to the run is judged again on the record as re-read: a run whose
    hardware its onboarder took out of the graph meanwhile is a 404, not a filtered manifest."""
    manager = _tcv_manager(rig, tmp_path / "spool", every=_TCR_NEVER)
    run, session_id = await _tcv_start(rig, db, manager)
    record = await _tcv_record(db, run.id)  # Bob has read the record while it was visible
    assert run.subject is not None
    async with rig.maker() as other:  # Alice takes her board out of the graph
        await _hide(other, rig.alice.id, *run.subject.part_ids)
    _tcv_feed(manager, rig, session_id, 2)
    await manager.persist(manager.active[run.id], final=False)

    with pytest.raises(APIError) as unknown:
        await _tcr_load(rig, db, record, rig.bob.id)

    assert (unknown.value.status_code, unknown.value.message) == (404, "Run not found")
    await manager.aclose()
