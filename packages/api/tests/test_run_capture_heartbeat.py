"""SOLUSDEV-330 P4 review round 3, U1.1: a heartbeat no lock holds up (docs/api/bench-runs.md,
"The final save").

While this process holds a capture (from Record until it leaves `active`, a pending final save
and its retries included) the record's `updated_at` is stamped every checkpoint interval by its
own short committed write, so another API process never judges the run lost while it is held:

- a segment whose bytes take longer than the lost age to store holds neither the capture's lock
  nor the record's row lock meanwhile, and the run stays live elsewhere (the detail reads
  `running`, a pin answers 409 `run_active`, the restart sweep keeps its files);
- a final save waiting for its last upload, or a failed final save waiting for its retry, keeps
  the record fresh;
- once the capture leaves (a failed checkpoint, K4), the stamp stops and the run goes stale.

The lost age is patched small; "another process" is a second capture manager over the same
database that does not hold the run.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Final
from uuid import UUID

import pytest
from httpx import AsyncClient
from solus_api.livebench.runs import capture as capture_module
from solus_api.livebench.runs import run_recorder, store
from solus_api.livebench.runs.capture import RunCaptureManager
from solus_api.livebench.runs.models import RunFinding
from solus_api.livebench.runs.run_recording_service import _sweep_leftovers
from solus_api.models import GraphEntity
from solus_api.storage import ArtifactStore
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_capture_v3 import (
    _tcv_feed,
    _tcv_manager,
    _tcv_record,
    _tcv_recording,
    _tcv_start,
    _tcv_until,
)
from test_run_file_routes import _trf_code
from test_run_recording_service import _RrsRig
from test_run_recording_service import rig as rig
from test_run_spool_at_record import _trsr_file

#: the lost age as these tests patch it, the checkpoint interval, and a hold past the lost age
#: (20 intervals of margin, so a loaded machine's stall is not mistaken for a stale record)
_TCH_LOST: Final = 2.0
_TCH_EVERY: Final = 0.1
_TCH_HOLD: Final = 3.0
_TCH_MCAP: Final = b"\x89MCAP"  # a segment's first bytes


class _TchHeldStore:
    """The app's artifact store with a segment's put held at `gate` once its bytes are stored."""

    def __init__(self, inner: ArtifactStore) -> None:
        self.inner = inner
        self.backend = inner.backend
        self.entered, self.gate = asyncio.Event(), asyncio.Event()

    async def put(self, key: str, data: bytes) -> None:
        await self.inner.put(key, data)
        if data.startswith(_TCH_MCAP):
            self.entered.set()
            await self.gate.wait()

    async def get(self, key: str) -> bytes:
        return await self.inner.get(key)

    async def delete(self, key: str) -> None:
        await self.inner.delete(key)


def _tch_held_manager(rig: _RrsRig, held: _TchHeldStore, spool: Path) -> RunCaptureManager:
    return RunCaptureManager(
        rig.maker, held, rig.manager, checkpoint_seconds=_TCH_EVERY, spool_dir=spool
    )


async def _tch_row_free(rig: _RrsRig, run_id: UUID) -> bool:
    """Whether nothing holds the record's row lock right now (`FOR UPDATE NOWAIT`)."""
    async with rig.maker() as fresh:
        try:
            query = select(GraphEntity.id).where(GraphEntity.id == run_id)
            await fresh.execute(query.with_for_update(nowait=True))
        except DBAPIError:
            return False
        finally:
            await fresh.rollback()
    return True


async def _tch_alive_elsewhere(rig: _RrsRig, db: AsyncSession, run_id: UUID, spool: Path) -> bool:
    """Whether a second manager over the same database judges the held run not lost."""
    record = await _tcv_record(db, run_id)
    other = _tcv_manager(rig, spool)
    return not other.lost(run_id, store.summary(record).status, record.updated_at)


async def test_an_upload_held_past_the_lost_age_leaves_the_run_live_for_another_process(
    rig: _RrsRig,
    db: AsyncSession,
    client: AsyncClient,
    alice_headers: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(capture_module, "LOST_AFTER_SECONDS", _TCH_LOST)
    monkeypatch.setattr(run_recorder, "SEGMENT_MAX_BYTES", 1)  # each packet closes a segment
    held = _TchHeldStore(rig.captures.artifacts)
    manager = _tch_held_manager(rig, held, tmp_path / "spool")
    run, session_id = await _tcv_start(rig, db, manager)
    _tcv_feed(manager, rig, session_id, 2)  # the second packet closes segment 0
    await asyncio.wait_for(held.entered.wait(), timeout=10)
    capture = manager.active[run.id]
    locked, row_free = [], []
    for _ in range(int(_TCH_HOLD / _TCH_EVERY)):  # the put stays held past the lost age
        locked.append(capture.lock.locked())
        row_free.append(await _tch_row_free(rig, run.id))
        await asyncio.sleep(_TCH_EVERY)

    alive = await _tch_alive_elsewhere(rig, db, run.id, tmp_path / "other")
    url = rig.team.url("bench", "runs", str(run.id))
    detail = await client.get(url, headers=alice_headers)
    pinned = await client.post(f"{url}/pin", headers=alice_headers)
    sweeper_spool = tmp_path / "sweeper"
    sweeper_spool.mkdir(mode=0o700)
    leftover = _trsr_file(sweeper_spool, run.id, aged=True)
    async with rig.maker() as fresh:
        await _sweep_leftovers(fresh, _tcv_manager(rig, sweeper_spool))

    assert alive
    assert detail.status_code == 200 and detail.json()["data"]["summary"]["status"] == "running"
    assert _trf_code(pinned) == (409, "run_active")
    assert leftover.exists()
    # the bytes are stored outside the capture's lock and the record's row lock
    assert not all(locked) and any(row_free)
    held.gate.set()
    stopped = await rig.stop(run_id=run.id, deps=replace(rig.deps, captures=manager))
    recording = await _tcv_recording(db, run.id)
    assert stopped.status == "completed"
    assert (recording.written, recording.dropped, len(recording.segments)) == (2, 0, 2)
    await manager.aclose()


async def test_a_final_save_waiting_for_its_last_upload_keeps_the_record_fresh(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(capture_module, "LOST_AFTER_SECONDS", _TCH_LOST)
    held = _TchHeldStore(rig.captures.artifacts)
    manager = _tch_held_manager(rig, held, tmp_path / "spool")
    run, session_id = await _tcv_start(rig, db, manager)
    _tcv_feed(manager, rig, session_id, 3)
    await rig.manager.stop(rig.project, session_id)  # the loop finalises the run itself
    await asyncio.wait_for(held.entered.wait(), timeout=10)  # its last segment's put, held
    await asyncio.sleep(_TCH_HOLD)

    assert manager.contains(run.id)
    assert await _tch_alive_elsewhere(rig, db, run.id, tmp_path / "other")
    held.gate.set()
    await _tcv_until(lambda: not manager.contains(run.id))
    assert store.summary(await _tcv_record(db, run.id)).status == "interrupted"
    await manager.aclose()


async def test_a_failed_final_save_waiting_for_its_retry_keeps_the_record_fresh(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(capture_module, "LOST_AFTER_SECONDS", _TCH_LOST)
    manager = _tcv_manager(rig, tmp_path / "spool", every=_TCH_EVERY)
    run, session_id = await _tcv_start(rig, db, manager)
    _tcv_feed(manager, rig, session_id, 3)
    saved, failed = store.save, list[bool]()

    async def once(*args: object, **kwargs: object) -> None:
        if kwargs["final"] and not failed:
            failed.append(True)
            raise RuntimeError("commit failed")
        await saved(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(store, "save", once)
    with pytest.raises(RuntimeError):
        await manager.stop(run.id)
    await asyncio.sleep(_TCH_HOLD)  # K3: the capture waits for the next Stop

    assert manager.contains(run.id)
    assert await _tch_alive_elsewhere(rig, db, run.id, tmp_path / "other")
    stopped = await manager.stop(run.id)
    assert stopped is not None and stopped.status == "completed"
    await manager.aclose()


async def test_the_stamp_stops_once_the_capture_leaves(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(capture_module, "LOST_AFTER_SECONDS", _TCH_LOST)
    manager = _tcv_manager(rig, tmp_path / "spool", every=_TCH_EVERY)
    run, _ = await _tcv_start(rig, db, manager)

    async def broken(*args: object) -> list[RunFinding]:
        raise RuntimeError("graph went away")

    monkeypatch.setattr(capture_module, "findings_during", broken)
    await _tcv_until(lambda: not manager.contains(run.id))  # K4: the record stays running
    await asyncio.sleep(3 * _TCH_EVERY)  # a stamp already in flight lands
    first = (await _tcv_record(db, run.id)).updated_at
    await asyncio.sleep(_TCH_HOLD)

    record = await _tcv_record(db, run.id)
    assert store.summary(record).status == "running"
    assert record.updated_at == first
    assert not await _tch_alive_elsewhere(rig, db, run.id, tmp_path / "other")
    await manager.aclose()
