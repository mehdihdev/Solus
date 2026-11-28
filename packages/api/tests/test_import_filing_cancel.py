"""SOLUSDEV-330 P6-13, review round 1: a filing cancelled (the API shutting down) leaves no stored
byte without a row. Before the final save began nothing is committed and every byte is removed;
once it began, the cancellation waits for the save's own outcome: a save that fails removes every
byte, one that commits keeps the run, its rows and every byte. The cancellation is raised after."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

import pytest
import test_import_filing as tif
from solus_api.livebench.recordings import converter as cv
from solus_api.livebench.recordings import import_filing as fil
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store as run_store
from solus_api.services import solus_graph
from solus_api.services.artifacts import CAPTURE_TOOL, RECORDING_TOOL, RUN_SENSOR_TOOL

# The fixtures of the filing's own tests, shared by name.
converted, world = tif.converted, tif.world
_TifWorld = tif._TifWorld
_TIFC_WAIT_S = 60.0


@pytest.mark.parametrize("when", ["lock", "save_fails", "save_commits"])
async def test_a_filing_cancelled_leaves_no_byte_without_its_row(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted], monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path, when: str,
) -> None:  # fmt: skip
    """`lock`: cancelled while waiting for the project's lock (the final save not begun).
    `save_fails` / `save_commits`: cancelled inside the final save, which then fails / commits."""
    run_id, answer = converted
    reached, gate = asyncio.Event(), asyncio.Event()
    real_lock, real_save = solus_graph.lock_project, run_store.save

    async def lock(*args: Any) -> None:
        if when == "lock":
            reached.set()
            await gate.wait()
        await real_lock(*args)

    async def save(*args: Any, **kwargs: Any) -> None:
        reached.set()
        await gate.wait()
        if when == "save_fails":
            raise RuntimeError("the database went away")
        await real_save(*args, **kwargs)

    monkeypatch.setattr(f"{fil.__name__}.lock_project", lock)
    monkeypatch.setattr(run_store, "save", save)
    filing = asyncio.create_task(world.file(answer, run_id=run_id))
    async with asyncio.timeout(_TIFC_WAIT_S):
        await reached.wait()
        filing.cancel()
        await asyncio.sleep(0)
        gate.set()
        with pytest.raises(asyncio.CancelledError):
            await filing
    rows = await world.rows(RECORDING_TOOL, RUN_SENSOR_TOOL, CAPTURE_TOOL)
    if when == "save_commits":
        assert await world.runs() == 1 and rows
        assert world.store.puts and world.store.deletes == []
        assert (await world.record(run_id)).id == run_id
        return
    assert await world.runs() == 0 and rows == []
    assert world.store.puts and world.store.left() == set()


@pytest.mark.parametrize("ending", ["save_fails", "project_cap"])
async def test_a_cancel_landing_during_a_failed_filing_s_drop_still_deletes_every_stored_key(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted], monkeypatch: pytest.MonkeyPatch,
    ending: str,
) -> None:  # fmt: skip
    """Review round 7, finding 3: the filing failed before its COMMIT (`save_fails`: the
    `except Exception` branch; `project_cap`: the `FilingRefusedError` branch), and a shutdown's
    cancel lands while its bytes are being dropped (the second delete is held). The drop finishes
    every key; the cancellation is raised after."""
    run_id, answer = converted
    reached, gate, delete = asyncio.Event(), asyncio.Event(), world.store.delete

    async def held_delete(key: str) -> None:
        if world.store.deletes:  # the second delete waits for the test
            reached.set()
            await gate.wait()
        await delete(key)

    async def failing_save(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(world.store, "delete", held_delete)
    if ending == "save_fails":
        monkeypatch.setattr(run_store, "save", failing_save)
    else:
        monkeypatch.setattr(rt, "PROJECT_RECORDING_CAP", 0)
    filing = asyncio.create_task(world.file(answer, run_id=run_id))
    async with asyncio.timeout(_TIFC_WAIT_S):
        await reached.wait()
        filing.cancel()
        await asyncio.sleep(0)
        gate.set()
        with pytest.raises(asyncio.CancelledError):
            await filing
    assert len(world.store.puts) > 2 and world.store.left() == set()
    assert await world.runs() == 0
