"""SOLUSDEV-330 P6 review round 5, finding 4: an import's filing never deletes what a COMMIT may
have applied.

`store.save` marks the failure that ended it while its COMMIT was in flight
(`store_saving.kept_in_doubt`). The filing then drops nothing (every segment, every sensor file
and the manifest stay, so an applied commit's run loads), logs once in fixed words with the run
and project ids, and ends as it does today (`filing_failed`, or the cancellation raised again).
A save that failed before its COMMIT, and a filing that failed before its save, still drop every
stored byte. Round 7, finding 5: each line is read as the app's one console sink writes it.
Every wait in this file is bounded."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any

import pytest
import test_import_filing as tif
from solus_api.core.logging import _ConsoleFormatter
from solus_api.livebench.recordings import converter as cv
from solus_api.livebench.recordings import import_filing as fil
from solus_api.livebench.recordings.import_filing import FilingRefusedError
from solus_api.livebench.runs import store as run_store
from solus_api.services.artifacts import CAPTURE_TOOL, RECORDING_TOOL, RUN_SENSOR_TOOL

# The fixtures of the filing's own tests, shared by name.
converted, world = tif.converted, tif.world
_TifWorld = tif._TifWorld
_TX4_WAIT_S = 60.0
_TX4_IN_DOUBT = "recording filing in doubt, bytes kept"
_TX4_CLEANUP = "recording filing cleanup failed"


def _tx4_said(record: logging.LogRecord) -> tuple[str, dict[str, str]]:
    """What the app's one console sink writes of `record` (round 7, finding 5: it drops every
    `extra`): the message's fixed words and its `key=value` pairs."""
    message = json.loads(_ConsoleFormatter().format(record))["message"]
    words, _, pairs = str(message).partition(": ")
    return words, dict(pair.split("=", 1) for pair in pairs.split(" ") if pair)


def _tx4_lines(caplog: pytest.LogCaptureFixture, words: str) -> list[dict[str, str]]:
    """The pairs of every captured line whose fixed words are `words`, as the sink writes them."""
    said = [_tx4_said(record) for record in caplog.records]
    return [pairs for spoken, pairs in said if spoken == words]


def _tx4_commit_applied(monkeypatch: pytest.MonkeyPatch, then: str) -> list[asyncio.Task[Any]]:
    """The filing's save: its COMMIT applies, then the reply is lost (`then="lost"`, a connection
    error) or the task is held there for a cancel (`then="held"`; the task is returned)."""
    held: list[asyncio.Task[Any]] = []
    save = run_store.save

    async def applied(session: Any, *args: Any, **kwargs: Any) -> None:
        commit = session.commit

        async def applied_then() -> None:
            await commit()
            if then == "lost":
                raise ConnectionResetError("reply lost")
            task = asyncio.current_task()
            assert task is not None
            held.append(task)
            await asyncio.Event().wait()  # released only by the test's cancel

        session.commit = applied_then
        await save(session, *args, **kwargs)

    monkeypatch.setattr(run_store, "save", applied)
    return held


async def _tx4_kept(world: _TifWorld, run_id: uuid.UUID, caplog: pytest.LogCaptureFixture) -> None:
    """Nothing was deleted; the run loads (its manifest opens), every row it names is retained
    and holds its bytes; one in-doubt line with the ids only."""
    assert world.store.puts and world.store.deletes == []
    assert world.store.left() == set(world.store.puts)
    assert (await world.manifest(run_id)).started_at is not None
    rows = await world.rows(RECORDING_TOOL, RUN_SENSOR_TOOL, CAPTURE_TOOL)
    assert rows and all(row.retained and row.deleted_at is None for row in rows)
    assert {str(row.id) for row in rows} <= world.store.left()
    lines = _tx4_lines(caplog, _TX4_IN_DOUBT)
    assert len(lines) == 1
    assert (lines[0]["run"], lines[0]["project"]) == (str(run_id), str(world.pid))
    # round 6, finding 6: the line names every key kept, so a row-less blob can be found
    assert lines[0]["keys"].split(",") == list(world.store.puts)
    assert lines[0]["n"] == str(len(world.store.puts))


async def test_a_filing_whose_commit_applied_then_raised_keeps_every_byte_and_the_run_loads(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted], monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    run_id, answer = converted
    _tx4_commit_applied(monkeypatch, "lost")
    with caplog.at_level(logging.INFO, logger=fil.__name__):
        with pytest.raises(FilingRefusedError) as refused:
            await asyncio.wait_for(world.file(answer, run_id=run_id), _TX4_WAIT_S)
    assert refused.value.failure.reason == "filing_failed"  # the job's outcome, as today
    assert refused.value.in_doubt  # round 6, finding 1: the runner then looks for the run
    await _tx4_kept(world, run_id, caplog)


async def test_a_filing_cancelled_inside_a_commit_that_applied_keeps_every_byte(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted], monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """A shutdown: the filing and the save's own task are both cancelled, the save's inside its
    COMMIT (which applied). The cancellation is raised again, as today."""
    run_id, answer = converted
    held = _tx4_commit_applied(monkeypatch, "held")
    with caplog.at_level(logging.INFO, logger=fil.__name__):
        filing = asyncio.create_task(world.file(answer, run_id=run_id))
        async with asyncio.timeout(_TX4_WAIT_S):
            while not held:
                await asyncio.sleep(0.01)
            filing.cancel()
            held[0].cancel()
            with pytest.raises(asyncio.CancelledError):
                await filing
    await _tx4_kept(world, run_id, caplog)


async def _tx4_dropped(world: _TifWorld, answer: cv.Converted, run_id: uuid.UUID) -> None:
    """`filing_failed`, and nothing left: no run, no row, no stored byte."""
    with pytest.raises(FilingRefusedError) as refused:
        await asyncio.wait_for(world.file(answer, run_id=run_id), _TX4_WAIT_S)
    assert refused.value.failure.reason == "filing_failed" and not refused.value.in_doubt
    assert world.store.puts and world.store.left() == set()
    assert await world.runs() == 0
    assert await world.rows(RECORDING_TOOL, RUN_SENSOR_TOOL, CAPTURE_TOOL) == []


async def test_a_filing_whose_save_fails_at_its_flush_before_the_commit_drops_every_byte(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, answer = converted
    retired, retire, save = asyncio.Event(), run_store._retire_checkpoint, run_store.save

    async def seen(*args: Any) -> None:
        await retire(*args)
        retired.set()

    async def failing_flush(session: Any, *args: Any, **kwargs: Any) -> None:
        flush = session.flush

        async def flushing(*a: Any, **k: Any) -> None:
            if retired.is_set():
                raise ConnectionResetError("flush")
            await flush(*a, **k)

        session.flush = flushing
        await save(session, *args, **kwargs)

    monkeypatch.setattr(run_store, "_retire_checkpoint", seen)
    monkeypatch.setattr(run_store, "save", failing_flush)
    await _tx4_dropped(world, answer, run_id)
    assert retired.is_set()


async def test_a_filing_whose_segment_put_fails_before_the_save_drops_every_byte(
    world: _TifWorld, converted: tuple[uuid.UUID, cv.Converted], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, answer = converted
    put = world.store.put

    async def second_fails(key: str, data: bytes) -> None:
        if world.store.puts:
            raise RuntimeError("the store went away")
        await put(key, data)

    monkeypatch.setattr(world.store, "put", second_fails)
    await _tx4_dropped(world, answer, run_id)


async def test_a_kept_in_doubt_filing_of_130_keys_logs_three_lines_naming_each_key_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Round 6, finding 6: at most 64 keys a line, each line with the ids, its chunk number, the
    chunk count and the total; nothing but ids and counts. Nothing is deleted."""
    deleted: list[str] = []

    class _Tx6Store:
        backend = "local"

        async def delete(self, key: str) -> None:
            deleted.append(key)

    tap = fil._IfTap(_Tx6Store())  # type: ignore[arg-type]
    keys = [str(uuid.uuid4()) for _ in range(130)]
    tap.keys, tap.saving, tap.in_doubt = tuple(keys), True, True
    run_id, project_id = uuid.uuid4(), uuid.uuid4()
    with caplog.at_level(logging.INFO, logger=fil.__name__):
        await asyncio.wait_for(fil._if_drop_unless_kept(tap, run_id, project_id), _TX4_WAIT_S)

    lines = _tx4_lines(caplog, _TX4_IN_DOUBT)  # formatted through the production sink
    assert deleted == [] and len(lines) == 3
    named = [key for line in lines for key in line["keys"].split(",")]
    assert named == keys and [len(line["keys"].split(",")) for line in lines] == [64, 64, 2]
    for number, line in enumerate(lines, start=1):
        ids = {"run": str(run_id), "project": str(project_id)}
        assert line == {**ids, "chunk": str(number), "of": "3", "n": "130", "keys": line["keys"]}


async def test_a_failed_cleanup_delete_names_its_artifact_in_the_line_the_sink_writes(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Round 7, finding 5: the key a failed delete leaves is in the formatted message, with the
    run id and the error's type name; the summary line counts every key."""

    class _Tx7Store:
        backend = "local"

        async def delete(self, key: str) -> None:
            raise OSError("the store went away")

    tap = fil._IfTap(_Tx7Store())  # type: ignore[arg-type]
    keys = [str(uuid.uuid4()) for _ in range(2)]
    tap.keys, run_id = tuple(keys), uuid.uuid4()
    with caplog.at_level(logging.INFO, logger=fil.__name__):
        await asyncio.wait_for(fil._if_drop(tap, run_id), _TX4_WAIT_S)

    lines = _tx4_lines(caplog, _TX4_CLEANUP)
    assert lines == [{"run": str(run_id), "artifact": key, "error": "OSError"} for key in keys]
    assert _tx4_lines(caplog, "recording filing bytes removed") == [{"run": str(run_id), "n": "2"}]
