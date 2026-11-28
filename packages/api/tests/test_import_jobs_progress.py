"""SOLUSDEV-330 P6 review round 3, findings 2 and 3 (the job runner's side).

Finding 2: the runner's backstop that fires once the judge's `done` save committed answers the
judging that committed (the judge's `JudgeProgress`): the job ends `done`, and
`bench.recording_judged` says `failed: false` with the findings saved. A backstop before that
commit still fails the job `timed_out`.

Finding 3: `pending_part(run_id, part_id)` is True while a re-judge order for that run and part
is queued, deferred or running, and False once it ended (or for any other run or part)."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

import pytest
import test_import_jobs as tij
from solus_api.livebench.recordings import import_jobs as ij
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings import recording_judge as rj
from solus_api.livebench.recordings.recording_judge import JudgeOutcome
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store as run_store
from test_import_jobs import _TijConverter, _TijDoubles, _TijMake, _TijMaker
from test_in_graph import _Team

# The fixtures of the runner's own tests, shared by name.
team, spool, maker, make, doubles = tij.team, tij.spool, tij.maker, tij.make, tij.doubles
_TX2_WAIT_S = 120.0  # every wait in this file is bounded
_TX2_PART = uuid.UUID(int=7)  # the part `tij._tij_rejudge` orders
_TX4_YIELDS = 20  # loop turns the failed mark yields once the backstop fired


async def _tx2_until(predicate: Any) -> None:
    async with asyncio.timeout(_TX2_WAIT_S):
        while not predicate():
            await asyncio.sleep(0.01)


def _tx2_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    """The judge's 900 s as 2 s and the runner's 300 s grace as 0.2 s."""
    monkeypatch.setattr(it, "JUDGE_WALL_SECONDS", 2.0)
    monkeypatch.setattr(ij, "_IJ_JUDGE_GRACE_SECONDS", 0.2)


async def _tx2_judged_once(maker: _TijMaker) -> dict[str, Any]:
    async with asyncio.timeout(_TX2_WAIT_S):
        while not (judged := await tij._tij_events(maker, "bench.recording_judged")):
            await asyncio.sleep(0.02)
    (only,) = judged
    return only


class _Tx3Asyncio:
    """`asyncio` as `import_jobs` sees it, but each `timeout` it makes is kept, so a test can fire
    the runner's backstop (its only `asyncio.timeout`) at a point of its choosing."""

    def __init__(self) -> None:
        self.timeouts: list[asyncio.Timeout] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)

    def timeout(self, delay: float | None) -> asyncio.Timeout:
        made = asyncio.timeout(delay)
        self.timeouts.append(made)
        return made

    def fire_backstop(self) -> None:
        (backstop,) = self.timeouts
        backstop.reschedule(asyncio.get_running_loop().time())


@pytest.mark.parametrize("committed", [True, False])
async def test_a_backstop_after_the_done_commit_answers_the_judging_that_committed(
    make: _TijMake, maker: _TijMaker, team: _Team, spool: Path, doubles: _TijDoubles,
    monkeypatch: pytest.MonkeyPatch, committed: bool,
) -> None:  # fmt: skip
    """A judge double that commits (or not) and then never returns: the backstop cuts it."""
    _tx2_bounds(monkeypatch)

    async def judge(*_: Any, progress: Any = None, **__: Any) -> JudgeOutcome:
        if committed:
            progress.saved, progress.findings, progress.parts = True, 3, 2
        await asyncio.Event().wait()  # released only by the runner's backstop
        raise AssertionError("unreachable")

    monkeypatch.setattr(ij, "judge_recording", judge)
    imports = make(_TijConverter())
    job = await tij._tij_until(imports, team, tij._tij_queue(imports, team, spool))

    judged = await _tx2_judged_once(maker)
    failed = await tij._tij_events(maker, "bench.recording_import_failed", 0 if committed else 1)
    if committed:
        assert (job.state, job.reason) == ("done", None) and failed == []
        assert (judged["failed"], judged["findings"], judged["parts"]) == (False, 3, 2)
    else:
        assert (job.state, job.reason) == ("failed", "timed_out") and len(failed) == 1
        assert (judged["failed"], judged["findings"]) == (True, 0)


async def test_a_real_judging_whose_old_manifest_delete_hangs_past_the_backstop_ends_done(
    make: _TijMake, maker: _TijMaker, team: _Team, spool: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The `done` save commits, then deletes the filed manifest's bytes on a store that hangs:
    the backstop fires, the run is `done`, and so are the job and its event. Round 4, finding 5:
    no wall clock decides the order. The real bounds stay; the held delete (reached only after
    the `done` commit) fires the runner's backstop itself."""
    shim = _Tx3Asyncio()
    monkeypatch.setattr(ij, "asyncio", shim)
    old: list[str] = []
    save = run_store.save

    async def seen(*args: Any, **kwargs: Any) -> Any:
        if kwargs["recording"].source.judged == "done":
            old.append(str(args[2].attrs["checkpoint_id"]))
        return await save(*args, **kwargs)

    imports = make()
    artifacts = imports._artifacts
    delete = artifacts.delete

    async def held(key: str) -> None:
        if key in old:
            shim.fire_backstop()  # the `done` commit is behind us: now the backstop fires
            await asyncio.Event().wait()  # released only by the runner's backstop
        await delete(key)

    monkeypatch.setattr(run_store, "save", seen)
    monkeypatch.setattr(artifacts, "delete", held)
    job = await tij._tij_until(imports, team, tij._tij_queue(imports, team, spool, real=True))

    assert old and (job.state, job.reason) == ("done", None)
    judged = await _tx2_judged_once(maker)
    assert judged["failed"] is False
    assert await tij._tij_events(maker, "bench.recording_import_failed") == []
    async with maker() as db:
        entity = await run_store.record(db, team.project_id, job.run_id)  # type: ignore[arg-type]
    source = rt.RunRecording.model_validate(entity.attrs[run_store.RECORDING]).source
    assert source is not None and source.judged == "done"


def _tx4_done_commit_raises(monkeypatch: pytest.MonkeyPatch, applied: bool) -> None:
    """The real judge's `done` save: its COMMIT applies (or not), then the reply is lost. Its
    commit listener never runs (the reply was lost), so only the failed mark can decide."""
    monkeypatch.setattr(rj._RjState, "committed", lambda _self, _session: None)
    save = run_store.save

    async def lost(*args: Any, **kwargs: Any) -> Any:
        if kwargs["recording"].source.judged == "done":
            session = args[0]
            commit = session.commit

            async def reply_lost() -> None:
                await (commit() if applied else session.rollback())
                raise ConnectionResetError("reply lost")

            session.commit = reply_lost
        return await save(*args, **kwargs)

    monkeypatch.setattr(run_store, "save", lost)


def _tx4_mark_deciding(monkeypatch: pytest.MonkeyPatch, shim: _Tx3Asyncio) -> list[bool]:
    """The failed mark, as it starts deciding, fires the runner's backstop and goes on only once
    the backstop's cancel was delivered (bounded): the runner must still read what it decides."""
    decided, committed = [], rj._rj_committed

    async def deciding(*args: Any) -> bool:
        shim.fire_backstop()
        async with asyncio.timeout(_TX2_WAIT_S):
            while not shim.timeouts[0].expired():
                await asyncio.sleep(0)
        for _ in range(_TX4_YIELDS):  # the cancel reaches the runner's task meanwhile
            await asyncio.sleep(0)
        decided.append(await committed(*args))
        return decided[-1]

    monkeypatch.setattr(rj, "_rj_committed", deciding)
    return decided


@pytest.mark.parametrize("applied", [True, False])
async def test_a_backstop_landing_while_the_failed_mark_decides_agrees_with_the_run(
    make: _TijMake, maker: _TijMaker, team: _Team, spool: Path,
    monkeypatch: pytest.MonkeyPatch, applied: bool,
) -> None:  # fmt: skip
    """Round 5, finding 2: the `done` save's COMMIT raised (applied or not), the failed mark is
    deciding, the runner's backstop fires. The job, its event and the run say the same thing."""
    shim = _Tx3Asyncio()
    monkeypatch.setattr(ij, "asyncio", shim)
    _tx4_done_commit_raises(monkeypatch, applied)
    decided = _tx4_mark_deciding(monkeypatch, shim)
    imports = make()
    job = await tij._tij_until(imports, team, tij._tij_queue(imports, team, spool, real=True))

    judged = await _tx2_judged_once(maker)
    async with maker() as db:
        entity = await run_store.record(db, team.project_id, job.run_id)  # type: ignore[arg-type]
    source = rt.RunRecording.model_validate(entity.attrs[run_store.RECORDING]).source
    assert decided == [applied] and source is not None
    if applied:
        assert (job.state, job.reason, judged["failed"], source.judged) == (
            "done", None, False, "done")  # fmt: skip
    else:
        assert (job.state, job.reason, judged["failed"], source.judged) == (
            "failed", "timed_out", True, "failed")  # fmt: skip


async def test_a_part_is_pending_while_its_order_is_queued_or_running_and_not_after(
    make: _TijMake, team: _Team, doubles: _TijDoubles
) -> None:
    imports, run_id, gate = make(_TijConverter()), uuid.uuid4(), asyncio.Event()
    doubles.judge_gate = gate
    assert imports.pending_part(run_id, _TX2_PART) is False

    assert tij._tij_rejudge(imports, team, run_id)
    assert imports.pending_part(run_id, _TX2_PART) is True  # queued
    assert imports.pending_part(run_id, uuid.uuid4()) is False
    assert imports.pending_part(uuid.uuid4(), _TX2_PART) is False
    await _tx2_until(lambda: ("judge", run_id) in doubles.calls)
    assert imports.pending_part(run_id, _TX2_PART) is True  # running
    gate.set()
    await _tx2_until(lambda: not imports.pending_part(run_id, _TX2_PART))


async def test_an_order_whose_refile_is_refused_is_pending_no_more(
    make: _TijMake, team: _Team, doubles: _TijDoubles
) -> None:
    imports, run_id = make(_TijConverter()), uuid.uuid4()
    doubles.refiled = False
    assert tij._tij_rejudge(imports, team, run_id)
    await _tx2_until(lambda: ("refile", run_id) in doubles.calls)
    await _tx2_until(lambda: not imports.pending_part(run_id, _TX2_PART))
