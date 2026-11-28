"""SOLUSDEV-330 P6 review round 6, findings 1 and 7 (the job runner's side).

An import whose filing COMMIT applied and then raised keeps its bytes and its run exists. The
runner then does what it does for a filing cancelled after its commit: it checks that the run
was filed, marks it judged `failed`, and ends the job `filing_failed` at stage `filing` WITH its
run id (never a run left `pending`). A COMMIT that raised without applying leaves no run: the job
carries no run id. A filing that failed before its save is as before
(`test_import_jobs.py::test_a_failure_in_filing_leaves_no_run`). Every wait is bounded."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

import pytest
import test_import_jobs as tij
from solus_api.livebench.recordings import import_jobs as ij
from solus_api.livebench.recordings.converter import ImportFailure
from solus_api.livebench.recordings.import_filing import FilingRefusedError
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store as run_store
from test_import_jobs import _TijDoubles, _TijMake, _TijMaker
from test_in_graph import _Team

# The fixtures of the runner's own tests, shared by name.
team, spool, maker, make, doubles = tij.team, tij.spool, tij.maker, tij.make, tij.doubles


def _tx6_filing_commit_raises(monkeypatch: pytest.MonkeyPatch, applied: bool) -> None:
    """The filing's final save (the first save of the import): its COMMIT applies (or is rolled
    back), then the reply is lost."""
    save, calls = run_store.save, []

    async def lost(session: Any, *args: Any, **kwargs: Any) -> None:
        calls.append(1)
        if len(calls) == 1:
            commit = session.commit

            async def reply_lost() -> None:
                await (commit() if applied else session.rollback())
                raise ConnectionResetError("reply lost")

            session.commit = reply_lost
        await save(session, *args, **kwargs)

    monkeypatch.setattr(run_store, "save", lost)


async def _tx6_failed_event(maker: _TijMaker) -> dict[str, Any]:
    (failed,) = await tij._tij_events(maker, "bench.recording_import_failed", 1)
    return failed


async def test_a_filing_commit_that_applied_then_raised_names_its_run_judged_failed(
    make: _TijMake, maker: _TijMaker, team: _Team, spool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tx6_filing_commit_raises(monkeypatch, applied=True)
    imports = make()
    artifacts, deleted, put_keys = imports._artifacts, [], []
    delete, put = artifacts.delete, artifacts.put

    async def seen(key: str) -> None:
        deleted.append(key)
        await delete(key)

    async def kept(key: str, data: bytes) -> None:
        put_keys.append(key)
        await put(key, data)

    monkeypatch.setattr(artifacts, "delete", seen)
    monkeypatch.setattr(artifacts, "put", kept)
    import_id = tij._tij_queue(imports, team, spool, real=True)
    job = await tij._tij_until(imports, team, import_id)

    assert (job.state, job.reason) == ("failed", "filing_failed") and job.run_id is not None
    (run,) = await tij._tij_runs(maker, team)
    assert run.id == job.run_id
    async with maker() as db:
        entity = await run_store.record(db, team.project_id, job.run_id)
        recording = rt.RunRecording.model_validate(entity.attrs[run_store.RECORDING])
    assert recording.source is not None and recording.source.judged == "failed"
    failed = await _tx6_failed_event(maker)
    assert (failed["stage"], failed["run_id"]) == ("filing", str(job.run_id))
    assert await tij._tij_events(maker, "bench.recording_judged") == []
    # review round 7, finding 4: the filing's own bytes stay. The puts in order: the filing's
    # segments and sensor files, the filing's manifest, then the failed mark's manifest (the
    # run's checkpoint now). The mark's save retires the filing's manifest (its bytes go after
    # that commit); no other key, and no segment or sensor key, was deleted.
    *stored, filing_manifest, checkpoint = put_keys
    assert checkpoint == entity.attrs["checkpoint_id"] and len(stored) >= 2
    assert set(deleted) <= {filing_manifest} and set(deleted).isdisjoint(stored)
    tij._tij_gone(spool, import_id)


async def test_a_filing_commit_that_raised_without_applying_names_no_run(
    make: _TijMake, maker: _TijMaker, team: _Team, spool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tx6_filing_commit_raises(monkeypatch, applied=False)
    imports = make()
    import_id = tij._tij_queue(imports, team, spool, real=True)
    job = await tij._tij_until(imports, team, import_id)

    assert (job.state, job.reason, job.run_id) == ("failed", "filing_failed", None)
    assert await tij._tij_runs(maker, team) == []
    failed = await _tx6_failed_event(maker)
    assert (failed["stage"], failed["run_id"]) == ("filing", None)
    tij._tij_gone(spool, import_id)


async def _tx7_filed_run(doubles: _TijDoubles) -> uuid.UUID:
    """The run id the runner gave its filing (the filing double's call)."""
    await tij._tij_calls(doubles, 1)
    ((word, run_id),) = doubles.calls[:1]
    assert word == "file"
    return run_id


async def test_a_rejudge_order_meets_no_in_doubt_failed_mark_it_runs_after_the_mark_ended(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Review round 7, finding 2: the in-doubt filing's run exists, and its failed mark holds the
    run's judging turn. A re-judge order queued for that run while the mark decides is deferred
    (never refiled or judged meanwhile) and runs once the mark ended."""
    doubles.filing = FilingRefusedError(ImportFailure("filing_failed"), in_doubt=True)
    gate = asyncio.Event()

    async def filed(self: ij.RecordingImports, entry: Any, run_id: uuid.UUID) -> bool:
        return True  # the COMMIT applied: the run exists

    async def mark(*_: Any, run_id: uuid.UUID, **__: Any) -> None:
        doubles.calls.append(("mark", run_id))
        await gate.wait()
        doubles.calls.append(("marked", run_id))

    monkeypatch.setattr(ij.RecordingImports, "_filed", filed)
    monkeypatch.setattr(ij, "mark_judged_failed", mark)
    imports = make(tij._TijConverter())
    import_id = tij._tij_queue(imports, team, spool)
    run_id, other = await _tx7_filed_run(doubles), uuid.uuid4()
    await tij._tij_calls(doubles, 2)  # the mark is deciding
    # the drain runs the oldest runnable order: the run's order first, unless it is deferred
    assert tij._tij_rejudge(imports, team, run_id) and tij._tij_rejudge(imports, team, other)
    await tij._tij_calls(doubles, 4)
    assert doubles.calls == [
        ("file", run_id),
        ("mark", run_id),
        ("refile", other),
        ("judge", other),
    ]
    assert imports.pending_part(run_id, uuid.UUID(int=7))  # deferred behind the run's turn
    gate.set()
    await tij._tij_calls(doubles, 7)
    assert doubles.calls[4:] == [("marked", run_id), ("refile", run_id), ("judge", run_id)]
    job = await tij._tij_until(imports, team, import_id)
    assert (job.state, job.reason, job.run_id) == ("failed", "filing_failed", run_id)


async def test_an_in_doubt_filing_that_left_no_run_marks_nothing_and_blocks_no_order(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The COMMIT did not apply (`_filed` finds no run): no mark; an order for that id runs."""
    doubles.filing = FilingRefusedError(ImportFailure("filing_failed"), in_doubt=True)

    async def mark(*_: Any, run_id: uuid.UUID, **__: Any) -> None:
        doubles.calls.append(("mark", run_id))

    monkeypatch.setattr(ij, "mark_judged_failed", mark)
    imports = make(tij._TijConverter())
    import_id = tij._tij_queue(imports, team, spool)
    run_id = await _tx7_filed_run(doubles)
    job = await tij._tij_until(imports, team, import_id)
    assert (job.state, job.reason, job.run_id) == ("failed", "filing_failed", None)
    assert tij._tij_rejudge(imports, team, run_id)
    await tij._tij_calls(doubles, 3)
    assert doubles.calls == [("file", run_id), ("refile", run_id), ("judge", run_id)]
