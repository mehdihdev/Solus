"""SOLUSDEV-330 P6-15, review round 1: how a job ends and what its runner's tasks carry.

The runner's tasks start in a clean context (no request's bound graph scope outlives it); a job
cancelled after it is `done` stays `done`; one cancelled while filing names a run only when one
was filed; the converter's run id is logged with the import id before the child starts; and an
import's judging and a re-judge of the same run never overlap."""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from collections import Counter
from collections.abc import Collection
from pathlib import Path
from typing import Any

import pytest
import test_import_jobs as tij
from solus_api.graph.read_scope import GraphReadScope, bind_scope, current_scope
from solus_api.livebench.recordings import import_filing, recording_judge
from solus_api.livebench.recordings import import_jobs as ij
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings.converter import Converted, ImportFailure
from solus_api.livebench.recordings.recording_judge import JudgeOutcome
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store as run_store
from test_import_jobs import _TijConverter, _TijDoubles, _TijMake, _TijMaker
from test_in_graph import _Team

# The fixtures of the runner's own tests, shared by name.
team, spool, maker, make, doubles = tij.team, tij.spool, tij.maker, tij.make, tij.doubles
_TIJE_WAIT_S = 120.0


async def _tije_until(predicate: Any) -> None:
    async with asyncio.timeout(_TIJE_WAIT_S):
        while not predicate():
            await asyncio.sleep(0.01)


async def _tije_events(maker: _TijMaker, event_type: str, count: int) -> list[dict[str, Any]]:
    async with asyncio.timeout(_TIJE_WAIT_S):
        while len(events := await tij._tij_events(maker, event_type)) < count:
            await asyncio.sleep(0.02)
    return events


# ── finding 5: a clean context for the runner's tasks ─────────────────────────────────────────


async def test_the_runner_s_tasks_never_carry_the_scope_of_the_request_that_started_them(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Both queues start inside a request that bound Alice's view; each job reads as nobody."""
    seen: list[tuple[str, uuid.UUID | None]] = []
    inner = _TijConverter()

    async def converter(bag: Path, **kwargs: Any) -> Converted | ImportFailure:
        seen.append(("import", current_scope(team.project_id).viewer_id))
        return await inner(bag, **kwargs)

    async def refile(*_: Any, **__: Any) -> bool:
        seen.append(("rejudge", current_scope(team.project_id).viewer_id))
        return False

    monkeypatch.setattr(ij, "refile_mapping", refile)
    imports = make(converter)
    with bind_scope(GraphReadScope(team.project_id, viewer_id=team.alice_id)):
        import_id = tij._tij_queue(imports, team, spool)
        assert tij._tij_rejudge(imports, team, uuid.uuid4())
    assert (await tij._tij_until(imports, team, import_id)).state == "done"
    await _tije_until(lambda: len(seen) == 2)
    assert sorted(seen) == [("import", None), ("rejudge", None)]


# ── finding 11: a cancellation after `done`, and one while filing ─────────────────────────────


async def test_a_job_cancelled_after_it_is_done_stays_done_and_its_imported_event_is_kept(
    make: _TijMake, maker: _TijMaker, team: _Team, spool: Path, doubles: _TijDoubles,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    imports = make(_TijConverter())
    real, reached, gate = imports._emit, asyncio.Event(), asyncio.Event()

    async def emit(who: Any, event_type: str, payload: dict[str, Any]) -> None:
        if event_type == "bench.recording_imported":
            reached.set()
            await gate.wait()
        await real(who, event_type, payload)

    monkeypatch.setattr(imports, "_emit", emit)
    import_id = tij._tij_queue(imports, team, spool)
    async with asyncio.timeout(_TIJE_WAIT_S):
        await reached.wait()
    await imports.aclose()
    gate.set()
    job = imports.read(team.project_id, team.alice_id, import_id)
    assert job is not None and (job.state, job.reason) == ("done", None)
    (imported,) = await _tije_events(maker, "bench.recording_imported", 1)
    assert imported["run_id"] == str(job.run_id)
    assert await tij._tij_events(maker, "bench.recording_import_failed") == []
    tij._tij_gone(spool, import_id)


@pytest.mark.parametrize("filed", [False, True])
async def test_a_job_cancelled_while_filing_names_a_run_only_when_one_was_filed(
    make: _TijMake, maker: _TijMaker, team: _Team, spool: Path,
    monkeypatch: pytest.MonkeyPatch, filed: bool,
) -> None:  # fmt: skip
    """Shutdown during `filing`: `interrupted` at stage `filing`. Its run id is kept (job and
    failed event) when the filing committed a run, and is None when nothing was filed."""
    reached = asyncio.Event()

    async def held(*args: Any, **kwargs: Any) -> import_filing.FiledRun:
        if filed:
            await import_filing.file_recording(*args, **kwargs)
        reached.set()
        await asyncio.Event().wait()
        raise AssertionError("a held filing never ends by itself")

    monkeypatch.setattr(ij, "file_recording", held)
    imports = make() if filed else make(_TijConverter())  # a real run only where one is filed
    import_id = tij._tij_queue(imports, team, spool, real=filed)
    async with asyncio.timeout(_TIJE_WAIT_S):
        await reached.wait()
    await imports.aclose()
    job = imports.read(team.project_id, team.alice_id, import_id)
    assert job is not None and (job.state, job.reason) == ("failed", "interrupted")
    runs = [entity.id for entity in await tij._tij_runs(maker, team)]
    assert runs == ([job.run_id] if filed else []) and (job.run_id is not None) is filed
    (failed,) = await tij._tij_events(maker, "bench.recording_import_failed", 1)
    assert failed["stage"] == "filing"
    assert failed["run_id"] == (str(job.run_id) if filed else None)
    tij._tij_gone(spool, import_id)
    if filed and job.run_id is not None:  # round 2, findings 5 and 12: never `pending` for good
        async with maker() as db:
            entity = await run_store.record(db, team.project_id, job.run_id)
        source = rt.RunRecording.model_validate(entity.attrs[run_store.RECORDING]).source
        assert source is not None and source.judged == "failed"


# ── finding 12: the converter's run id is logged with the import id ───────────────────────────


async def test_a_failed_conversion_can_be_traced_from_its_import_to_the_converter_s_run_id(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    converter = _TijConverter(ImportFailure("converter_failed"))
    imports = make(converter)
    with caplog.at_level(logging.INFO, logger=ij.logger.name):
        import_id = tij._tij_queue(imports, team, spool)
        job = await tij._tij_until(imports, team, import_id)
    assert (job.state, job.reason, job.run_id) == ("failed", "converter_failed", None)
    (run_id,) = converter.calls
    lines = [r.getMessage() for r in caplog.records if r.name == ij.logger.name]
    converting = f"recording import converting: import={import_id} run={run_id}"
    failed = (
        f"recording import failed: import={import_id} run=None reason=converter_failed"
        " limit=None stage=converting"
    )
    assert converting in lines and failed in lines
    assert lines.index(converting) < lines.index(failed)
    assert lines[0] == "recording import spool swept: count=0 held=True"


# ── finding 19: one judging of a run at a time ────────────────────────────────────────────────


class _TijeJudges:
    """A judge double: it holds every run but `free` until `gate`, and counts who is inside."""

    def __init__(self, free: uuid.UUID) -> None:
        self.free, self.gate = free, asyncio.Event()
        self.entered: list[uuid.UUID] = []
        self.running: Counter[uuid.UUID] = Counter()
        self.most: Counter[uuid.UUID] = Counter()

    async def __call__(
        self, *_: Any, run_id: uuid.UUID, part_ids: Collection[uuid.UUID] | None = None, **__: Any
    ) -> JudgeOutcome:
        self.entered.append(run_id)
        self.running[run_id] += 1
        self.most[run_id] = max(self.most[run_id], self.running[run_id])
        try:
            if run_id != self.free:
                await self.gate.wait()
            return JudgeOutcome(findings=0, parts=1, failed=False)
        finally:
            self.running[run_id] -= 1


async def test_an_import_s_judging_and_a_rejudge_of_its_run_never_overlap(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """A mapping approved while the import's judging runs waits for it (its refile too); a
    re-judge of another run, queued AFTER it, does not (round 2, finding 15); nothing is kept
    per run once both have ended."""
    other = uuid.uuid4()
    judges = _TijeJudges(free=other)
    monkeypatch.setattr(ij, "judge_recording", judges)
    imports = make(_TijConverter())
    import_id = tij._tij_queue(imports, team, spool)
    job = await tij._tij_until(imports, team, import_id, {"judging"})
    run_id = job.run_id
    assert run_id is not None
    assert tij._tij_rejudge(imports, team, run_id) and tij._tij_rejudge(imports, team, other)
    await _tije_until(lambda: other in judges.entered and not judges.running[other])
    assert judges.entered.count(run_id) == 1 and not judges.gate.is_set()
    assert ("refile", run_id) not in doubles.calls  # the deferred order waits whole
    judges.gate.set()
    assert (await tij._tij_until(imports, team, import_id)).state == "done"
    await _tije_until(lambda: judges.entered.count(run_id) == 2 and not judges.running[run_id])
    assert judges.most[run_id] == 1
    await _tije_until(lambda: not imports._judging)


async def test_orders_deferred_behind_a_held_run_stay_bounded_never_spin_and_are_dropped_logged(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles,
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """Round 2, finding 15: 16 orders for a run whose import is judging are all deferred; the
    17th is refused; the drain sleeps (no look at the list without a wake) and `aclose` drops
    the 16, logged."""
    judges = _TijeJudges(free=uuid.uuid4())
    monkeypatch.setattr(ij, "judge_recording", judges)
    imports = make(_TijConverter())
    job = await tij._tij_until(imports, team, tij._tij_queue(imports, team, spool), {"judging"})
    assert job.run_id is not None
    looks = Counter[str]()
    runnable = imports._runnable

    def counted() -> Any:
        looks["n"] += 1
        return runnable()

    monkeypatch.setattr(imports, "_runnable", counted)
    held = [tij._tij_rejudge(imports, team, job.run_id) for _ in range(it.IMPORT_REJUDGE_QUEUE_MAX)]
    assert all(held) and tij._tij_rejudge(imports, team, uuid.uuid4()) is False
    await _tije_until(lambda: looks["n"] >= 1)
    seen = looks["n"]
    for _ in range(50):
        await asyncio.sleep(0)
    assert looks["n"] == seen and ("refile", job.run_id) not in doubles.calls
    with caplog.at_level(logging.WARNING, logger=ij.logger.name):
        await imports.aclose()
    dropped = [r.getMessage() for r in caplog.records if "dropped at shutdown" in r.getMessage()]
    count = it.IMPORT_REJUDGE_QUEUE_MAX
    assert dropped == [f"recording re-judges dropped at shutdown: count={count}"]


# ── the runner's outer bound on a judging: a backstop past the judge's own bound ──────────────

#: the bounds of the next two tests, as the real ones at 1/1000 scale (the judge's 900 s is 0.9 s)
_TIJE_SCALE = 1000


def _tije_scaled(monkeypatch: pytest.MonkeyPatch) -> float:
    wall = it.JUDGE_WALL_SECONDS / _TIJE_SCALE
    monkeypatch.setattr(it, "JUDGE_WALL_SECONDS", wall)
    monkeypatch.setattr(ij, "_IJ_JUDGE_GRACE_SECONDS", ij._IJ_JUDGE_GRACE_SECONDS / _TIJE_SCALE)
    return wall


@pytest.mark.parametrize("save", ["slow", "endless"])
async def test_a_final_save_past_the_judge_s_bound_is_waited_for_and_an_endless_one_is_cut(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles,
    monkeypatch: pytest.MonkeyPatch, save: str,
) -> None:  # fmt: skip
    """The judge's own bound covers its read and drive; its read-back and final save come after.
    A drive that ends inside its bound and a save that takes 100 s (scaled) ends `done`; a save
    that never ends is cut by the runner's backstop and the job fails `timed_out`."""
    wall = _tije_scaled(monkeypatch)

    async def judge(*_: Any, **__: Any) -> JudgeOutcome:
        await asyncio.sleep(wall * 0.95)  # the drive, inside its bound
        await asyncio.sleep(100 / _TIJE_SCALE if save == "slow" else 3600)  # the final save
        return JudgeOutcome(findings=1, parts=1, failed=False)

    monkeypatch.setattr(ij, "judge_recording", judge)
    imports = make(_TijConverter())
    job = await tij._tij_until(imports, team, tij._tij_queue(imports, team, spool))
    expected = ("done", None) if save == "slow" else ("failed", "timed_out")
    assert (job.state, job.reason) == expected


async def test_the_backstop_ends_a_real_judging_whose_saves_all_hang_and_frees_the_queue(
    make: _TijMake, team: _Team, spool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 2, findings 6 and 7: the real judge's `done` save hangs, and so does its failed
    mark's on the backstop's cancellation. The mark is given up at its bound, the job fails
    `timed_out`, the run's judging lock is gone, and the next job still runs."""
    save = run_store.save

    async def hung(*args: Any, **kwargs: Any) -> None:
        if kwargs["recording"].source.judged in {"done", "failed"}:
            await asyncio.Event().wait()
        await save(*args, **kwargs)

    monkeypatch.setattr(run_store, "save", hung)
    monkeypatch.setattr(it, "JUDGE_WALL_SECONDS", 2.0)  # the plan, and no part to drive
    monkeypatch.setattr(ij, "_IJ_JUDGE_GRACE_SECONDS", 0.2)
    monkeypatch.setattr(recording_judge, "_RJ_MARK_SECONDS", 0.5)
    imports = make()
    first = tij._tij_queue(imports, team, spool, real=True)
    job = await tij._tij_until(imports, team, first)
    assert (job.state, job.reason) == ("failed", "timed_out")
    assert not imports._judging
    second = await tij._tij_until(imports, team, tij._tij_queue(imports, team, spool, real=True))
    assert (second.state, second.reason) == ("failed", "timed_out")


@pytest.mark.parametrize(
    ("timed_out", "late", "reason"),
    [(False, True, "converter_failed"), (True, False, "timed_out")],
)
async def test_a_failed_judging_s_reason_comes_from_the_judge_s_flag_never_from_elapsed_time(
    make: _TijMake, maker: _TijMaker, team: _Team, spool: Path, doubles: _TijDoubles,
    monkeypatch: pytest.MonkeyPatch, timed_out: bool, late: bool, reason: str,
) -> None:  # fmt: skip
    """Round 2, findings 13 and 14: a judging that failed for another reason past the judge's
    bound is not `timed_out`; one whose own bound fired is, however soon it answered."""
    wall = 0.05
    monkeypatch.setattr(it, "JUDGE_WALL_SECONDS", wall)

    async def judge(*_: Any, **__: Any) -> JudgeOutcome:
        if late:
            await asyncio.sleep(wall * 4)  # past the judge's bound, far inside the backstop
        return JudgeOutcome(findings=0, parts=0, failed=True, timed_out=timed_out)

    monkeypatch.setattr(ij, "judge_recording", judge)
    imports = make(_TijConverter())
    job = await tij._tij_until(imports, team, tij._tij_queue(imports, team, spool))
    assert (job.state, job.reason) == ("failed", reason)
    (failed,) = await _tije_events(maker, "bench.recording_import_failed", 1)
    assert (failed["stage"], failed["reason"]) == ("judging", reason)


# ── finding 2's runner side: a shutdown while judging leaves the run judged `failed` ──────────


async def test_aclose_while_judging_fails_the_job_interrupted_and_the_run_is_judged_failed(
    make: _TijMake, maker: _TijMaker, team: _Team, spool: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    reached = asyncio.Event()

    async def held(*_: Any) -> None:
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(recording_judge, "_rj_judge", held)
    imports = make()
    import_id = tij._tij_queue(imports, team, spool, real=True)
    async with asyncio.timeout(_TIJE_WAIT_S):
        await reached.wait()
    await imports.aclose()
    job = imports.read(team.project_id, team.alice_id, import_id)
    assert job is not None and (job.state, job.reason) == ("failed", "interrupted")
    assert job.run_id is not None
    (failed,) = await tij._tij_events(maker, "bench.recording_import_failed", 1)
    assert (failed["stage"], failed["run_id"]) == ("judging", str(job.run_id))
    async with maker() as db:
        entity = await run_store.record(db, team.project_id, job.run_id)
    source = rt.RunRecording.model_validate(entity.attrs[run_store.RECORDING]).source
    assert source is not None and source.judged == "failed"
    tij._tij_gone(spool, import_id)


# ── P6 round 8 finding A: a spool path that could not be removed names its import ──────────────

_TIJE_OURS = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"  # a job's path: the canonical spelling
_TIJE_HEX, _TIJE_UPPER = (
    "12345678-1234-5678-1234-567812345678",
    "ABCDEF01-2345-6789-ABCD-EF0123456789",
)
_TIJE_STRAY = (
    "evil name=1 run=2.bag",
    f"{uuid.UUID(int=7)}.txt",
    # spellings `uuid.UUID` also takes: none is a job's path, each is a stray name
    f"{{{_TIJE_HEX}}}.bag",
    f"urn:uuid:{_TIJE_HEX}.work",
    f"{_TIJE_HEX.replace('-', '')}.out",
    f"{_TIJE_UPPER}.bag",
    f" {_TIJE_HEX}.bag",
)
#: No part of a stray name, at any level, on any logger (compared without case).
_TIJE_FORBIDDEN = (
    "evil", "name=1", "run=2", ".txt", str(uuid.UUID(int=7)), "12345678", "urn:", "abcdef01"
)  # fmt: skip


def _tije_failing_tree(monkeypatch: pytest.MonkeyPatch, suffix: str, left: int | None) -> None:
    """`_ij_tree` fails for every path ending in `suffix`: raises (left None) or leaves `left`."""
    real = ij._ij_tree

    def tree(name: str | Path, dir_fd: int | None, depth: int) -> int:
        if not str(name).endswith(suffix):
            return real(name, dir_fd, depth)
        if left is None:
            raise PermissionError(13, "refused")
        return left

    monkeypatch.setattr(ij, "_ij_tree", tree)


def _tije_lines(caplog: pytest.LogCaptureFixture, words: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if words in r.getMessage()]


@pytest.mark.parametrize(
    ("left", "line"),
    [(None, "path not removed: import={} path=bag error=PermissionError"),
     (2, "path left: import={} path=bag left=2")],
)  # fmt: skip
async def test_a_job_s_path_that_could_not_be_removed_is_logged_with_its_import_and_suffix(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles,
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, left: int | None, line: str,
) -> None:  # fmt: skip
    _tije_failing_tree(monkeypatch, ".bag", left)
    imports = make(_TijConverter())
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger=ij.logger.name):
        import_id = tij._tij_queue(imports, team, spool)
        assert (await tij._tij_until(imports, team, import_id)).state == "done"
    lines = set(_tije_lines(caplog, "recording import path"))  # a cleanup may run twice
    assert lines == {"recording import " + line.format(import_id)}


@pytest.mark.parametrize(
    ("left", "words"),
    [(None, "path not removed: import={} path={} error=PermissionError"),
     (3, "path left: import={} path={} left=3")],
)  # fmt: skip
def test_the_sweep_names_an_import_s_path_and_never_a_stray_name(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch,
    left: int | None, words: str,
) -> None:  # fmt: skip
    for name in (f"{_TIJE_OURS}.bag", *_TIJE_STRAY):
        (tmp_path / name).write_bytes(b"x")
    _tije_failing_tree(monkeypatch, "", left)
    caplog.clear()
    with caplog.at_level(logging.DEBUG):  # every logger, every level
        swept, lock = ij._ij_sweep(tmp_path, time.time() + it.CHILD_WALL_SECONDS + 60)
    assert lock is not None
    os.close(lock)
    assert swept == len(_TIJE_STRAY)  # `<uuid>.txt` is not a job's path: never swept
    lines = _tije_lines(caplog, "recording import path")
    pairs = [(_TIJE_OURS, "bag")] + [("-", "-")] * (len(_TIJE_STRAY) - 1)
    assert sorted(lines) == sorted("recording import " + words.format(*p) for p in pairs)
    every = [r.getMessage().lower() for r in caplog.records]
    assert [w for w in _TIJE_FORBIDDEN if any(w in message for message in every)] == []
