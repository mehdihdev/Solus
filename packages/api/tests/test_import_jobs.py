"""SOLUSDEV-330 P6-15: the job runner of recordings opened from a file (P6 spec 1.6, C2, C7, C8).

A converter double stands in for the child where the test is about the queue; the committed
fixture goes through the real converter and the real filing where the test is about a run."""

from __future__ import annotations

import asyncio
import fcntl
import logging
import os
import shutil
import time
import uuid
from collections.abc import AsyncIterator, Callable, Collection
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.recordings import import_jobs as ij
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings import recording_judge
from solus_api.livebench.recordings.converter import Converted, ImportFailure, run_converter
from solus_api.livebench.recordings.import_filing import FiledRun, FilingRefusedError
from solus_api.livebench.recordings.recording_judge import JudgeOutcome
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunManifest
from solus_api.models import DataEvent, GraphEntity, Membership, Role, utcnow
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_in_graph import _Team, _team

_TIJ_FIXTURE = Path(__file__).parent / "fixtures" / "recordings" / "bench_sqlite.db3"
_TIJ_SMALL = it.MCAP_MAGIC + bytes(64)
_TIJ_WAIT_S = 120.0
_TIJ_ENDED = frozenset({"done", "failed"})
type _TijMaker = async_sessionmaker[AsyncSession]
type _TijMake = Callable[..., ij.RecordingImports]


class _TijConverter:
    """A converter double: it makes `work` and `out` as the real one does, leaves behind what a
    child might (`mess`), waits for `gate` and answers `answer` (else a converted run)."""

    def __init__(
        self, answer: ImportFailure | None = None, *, gate: asyncio.Event | None = None,
        mess: bool = False,
    ) -> None:  # fmt: skip
        self.answer, self.gate, self.mess = answer, gate, mess
        self.calls: list[uuid.UUID] = []
        self.running = self.most = 0

    async def __call__(
        self, bag: Path, *, run_id: uuid.UUID, format: it.BagFormat, work: Path, out: Path
    ) -> Converted | ImportFailure:
        self.calls.append(run_id)
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            work.mkdir(mode=0o700, exist_ok=True)
            os.mkdir(out, 0o700)
            (work / "stderr.txt").write_bytes(b"")
            if self.mess:
                _tij_mess(work, out)
            if self.gate is not None:
                await self.gate.wait()
            return self.answer if self.answer is not None else _tij_converted(out)
        finally:
            self.running -= 1


def _tij_mess(work: Path, out: Path) -> None:
    """What a hostile child could leave: an unreadable nest, `out` renamed into `work`, a link
    where `out` was and a link in `work`, both to a file outside, and `work` unreadable."""
    outside = work.parent.parent / "outside"
    deep = out / "a" / "b"
    deep.mkdir(parents=True)
    (deep / "segment.mcap").write_bytes(b"x")
    os.chmod(out / "a", 0o000)
    os.rename(out, work / "moved")
    os.chmod(work / "moved", 0o000)
    os.symlink(outside, out)
    os.symlink(outside / "keep.txt", work / "link")
    os.chmod(work, 0o300)


def _tij_converted(out: Path) -> Converted:
    now = utcnow()
    result = it.ConvertResult(
        format="ros2_db3", started_at=now, ended_at=now + timedelta(seconds=2), rebased=False,
        channels=[], channels_cut=0, names_refused=0, messages_read=0, messages_late=0,
        segments=[], sensors=[], written=0, dropped=0, gaps=[], stop=None, stopped_at=None,
        sensor_devices=None,
    )  # fmt: skip
    return Converted(result=result, manifest=RunManifest.model_construct(), out_dir=out, digests={})


class _TijDoubles:
    """Doubles of the filing, the judge and the re-filing, recording their calls in order."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, uuid.UUID]] = []
        self.parts: list[Collection[uuid.UUID] | None] = []
        self.filing: FilingRefusedError | None = None
        self.outcome = JudgeOutcome(findings=2, parts=1, failed=False)
        self.judge_gate: asyncio.Event | None = None
        self.judge_raises = False
        self.refiled = True

    async def file(self, *_: Any, run_id: uuid.UUID, **__: Any) -> FiledRun:
        self.calls.append(("file", run_id))
        if self.filing is not None:
            raise self.filing
        return FiledRun(run_id=run_id, mapped=1, channels=3)

    async def judge(
        self, *_: Any, run_id: uuid.UUID, part_ids: Collection[uuid.UUID] | None = None, **__: Any
    ) -> JudgeOutcome:
        self.calls.append(("judge", run_id))
        self.parts.append(part_ids)
        if self.judge_gate is not None:
            await self.judge_gate.wait()
        if self.judge_raises:
            raise RuntimeError("a judge double that raises")
        return self.outcome

    async def refile(self, *_: Any, run_id: uuid.UUID, **__: Any) -> bool:
        self.calls.append(("refile", run_id))
        return self.refiled


@pytest.fixture
async def team(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _Team:
    made = await _team(client, alice_headers, bob_headers)
    for headers in (alice_headers, bob_headers):
        consent = await client.patch(
            "/api/v1/users/me/settings", json={"data_collection_consent": True}, headers=headers
        )
        assert consent.status_code == 200, consent.text
    return made


@pytest.fixture
def spool(tmp_path: Path) -> Path:
    path = tmp_path / "imports"
    path.mkdir(mode=0o700)
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "keep.txt").write_bytes(b"keep")
    return path


@pytest.fixture
def maker(engine: AsyncEngine) -> _TijMaker:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def make(app: FastAPI, maker: _TijMaker, spool: Path) -> AsyncIterator[_TijMake]:
    """Runners on the test's spool, each closed by the test that made it."""
    made: list[ij.RecordingImports] = []
    settings = app.state.settings.model_copy(update={"bench_recording_import_spool_dir": spool})

    def build(converter: Any = run_converter, now: Callable[[], datetime] = utcnow) -> Any:
        state = app.state
        imports = ij.RecordingImports(
            maker, state.artifact_store, state.envelope_cache, settings, converter=converter,
            now=now,
        )  # fmt: skip
        made.append(imports)
        return imports

    yield build
    for imports in made:
        await imports.aclose()


@pytest.fixture
def doubles(monkeypatch: pytest.MonkeyPatch) -> _TijDoubles:
    held = _TijDoubles()
    monkeypatch.setattr(ij, "file_recording", held.file)
    monkeypatch.setattr(ij, "judge_recording", held.judge)
    monkeypatch.setattr(ij, "refile_mapping", held.refile)
    return held


def _tij_queue(
    imports: ij.RecordingImports, team: _Team, spool: Path, *, user: uuid.UUID | None = None,
    robot_id: uuid.UUID | None = None, real: bool = False,
) -> uuid.UUID:  # fmt: skip
    """What the upload route does once a body is spooled: reserve, write `<id>.bag`, queue."""
    who = user or team.alice_id
    slot = imports.reserve(who)
    assert isinstance(slot, ij.ImportSlot), slot
    import_id = uuid.uuid4()
    bag = spool / f"{import_id}.bag"
    if real:
        shutil.copyfile(_TIJ_FIXTURE, bag)
    else:
        bag.write_bytes(_TIJ_SMALL)
    now = utcnow()
    job = it.ImportJobOut(
        import_id=import_id, state="queued", name="bench_sqlite.db3",
        format="ros2_db3" if real else "mcap", bytes=bag.stat().st_size, created_at=now,
        updated_at=now,
    )  # fmt: skip
    imports.queue(
        slot, job, spool_file=bag, project_id=team.project_id, team_id=uuid.UUID(team.team),
        user_id=who, robot_id=robot_id,
    )  # fmt: skip
    return import_id


async def _tij_until(
    imports: ij.RecordingImports, team: _Team, import_id: uuid.UUID,
    states: Collection[str] = _TIJ_ENDED, user: uuid.UUID | None = None,
) -> it.ImportJobOut:  # fmt: skip
    async with asyncio.timeout(_TIJ_WAIT_S):
        while True:
            job = imports.read(team.project_id, user or team.alice_id, import_id)
            if job is not None and job.state in states:
                return job
            await asyncio.sleep(0.01)


def _tij_paths(spool: Path, import_id: uuid.UUID) -> list[Path]:
    return [spool / f"{import_id}{suffix}" for suffix in (".part", ".bag", ".work", ".out")]


def _tij_gone(spool: Path, import_id: uuid.UUID) -> None:
    left = [path.name for path in _tij_paths(spool, import_id) if os.path.lexists(path)]
    assert left == []
    assert (spool.parent / "outside" / "keep.txt").read_bytes() == b"keep"


async def _tij_events(maker: _TijMaker, event_type: str, count: int = 0) -> list[dict[str, Any]]:
    """The stored events of one type. A job states its end BEFORE it stores the end's event, so a
    test that expects events names how many (`count`) and this waits for them (bounded)."""
    async with asyncio.timeout(_TIJ_WAIT_S):
        while True:
            async with maker() as db:
                rows = await db.scalars(select(DataEvent).where(DataEvent.event_type == event_type))
                found = [dict(row.payload) for row in rows]
            if len(found) >= count:
                return found
            await asyncio.sleep(0.01)


async def _tij_runs(maker: _TijMaker, team: _Team) -> list[GraphEntity]:
    async with maker() as db:
        rows = await db.scalars(
            select(GraphEntity).where(
                GraphEntity.project_id == team.project_id, GraphEntity.kind == run_store.RUN_KIND
            )
        )
        return list(rows)


# ── the queue ─────────────────────────────────────────────────────────────────────────────────


async def test_one_conversion_runs_at_a_time_and_the_second_waits_queued(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles
) -> None:
    gate = asyncio.Event()
    converter = _TijConverter(gate=gate)
    imports = make(converter)
    bob = uuid.UUID(team.bob["id"])
    first = _tij_queue(imports, team, spool)
    second = _tij_queue(imports, team, spool, user=bob)
    await _tij_until(imports, team, first, {"converting"})
    await asyncio.sleep(0.05)
    waiting = imports.read(team.project_id, bob, second)
    assert waiting is not None and waiting.state == "queued"
    gate.set()
    assert (await _tij_until(imports, team, first)).state == "done"
    assert (await _tij_until(imports, team, second, user=bob)).state == "done"
    assert converter.most == 1 and len(converter.calls) == 2


async def test_a_done_job_names_its_run_and_its_events_carry_ids_words_and_counts(
    make: _TijMake, maker: _TijMaker, team: _Team, spool: Path, doubles: _TijDoubles
) -> None:
    imports = make(_TijConverter())
    import_id = _tij_queue(imports, team, spool)
    job = await _tij_until(imports, team, import_id)
    assert job.state == "done" and job.reason is None and job.run_id is not None
    assert [name for name, _ in doubles.calls] == ["file", "judge"]
    assert doubles.parts == [None]
    (imported,) = await _tij_events(maker, "bench.recording_imported", 1)
    assert imported == {
        "import_id": str(import_id), "run_id": str(job.run_id), "format": "mcap", "channels": 3,
        "mapped": 1, "findings": 2, "duration_ms": 2000,
    }  # fmt: skip
    (judged,) = await _tij_events(maker, "bench.recording_judged", 1)
    assert judged == {
        "run_id": str(job.run_id),
        "parts": 1,
        "findings": 2,
        "pass": "import",
        "failed": False,
    }


async def test_a_failed_conversion_is_failed_with_its_reason_and_its_event(
    make: _TijMake, maker: _TijMaker, team: _Team, spool: Path, doubles: _TijDoubles
) -> None:
    imports = make(_TijConverter(ImportFailure("limit_exceeded", "chunks")))
    import_id = _tij_queue(imports, team, spool)
    job = await _tij_until(imports, team, import_id)
    assert (job.state, job.reason, job.limit, job.run_id) == (
        "failed",
        "limit_exceeded",
        "chunks",
        None,
    )
    assert doubles.calls == []
    assert await _tij_events(maker, "bench.recording_import_failed", 1) == [
        {
            "import_id": str(import_id),
            "run_id": None,
            "reason": "limit_exceeded",
            "limit": "chunks",
            "stage": "converting",
        }  # fmt: skip
    ]


async def test_a_failure_in_filing_leaves_no_run(
    make: _TijMake, maker: _TijMaker, team: _Team, spool: Path
) -> None:
    imports = make()  # the real converter and the real filing: a robot nobody has is refused
    import_id = _tij_queue(imports, team, spool, real=True, robot_id=uuid.uuid4())
    job = await _tij_until(imports, team, import_id)
    assert (job.state, job.reason, job.run_id) == ("failed", "filing_failed", None)
    assert await _tij_runs(maker, team) == []
    (failed,) = await _tij_events(maker, "bench.recording_import_failed", 1)
    assert failed["stage"] == "filing" and failed["run_id"] is None
    _tij_gone(spool, import_id)


async def test_a_failure_in_judging_keeps_the_run_judged_failed_and_fails_the_job(
    make: _TijMake, maker: _TijMaker, team: _Team, spool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: Any) -> None:
        raise RuntimeError("the judging broke")

    monkeypatch.setattr(recording_judge, "_rj_judge", broken)
    imports = make()
    import_id = _tij_queue(imports, team, spool, real=True)
    job = await _tij_until(imports, team, import_id)
    assert job.state == "failed" and job.reason == "converter_failed" and job.run_id is not None
    async with maker() as db:
        entity = await run_store.record(db, team.project_id, job.run_id)
        source = rt.RunRecording.model_validate(entity.attrs[run_store.RECORDING]).source
    assert source is not None and source.judged == "failed"
    (failed,) = await _tij_events(maker, "bench.recording_import_failed", 1)
    assert failed["stage"] == "judging" and failed["run_id"] == str(job.run_id)
    _tij_gone(spool, import_id)


async def test_a_judge_past_its_wall_bound_fails_the_job_timed_out_with_the_run_kept(
    make: _TijMake, maker: _TijMaker, team: _Team, spool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def sleeper(*_: Any, **__: Any) -> JudgeOutcome:
        await asyncio.sleep(60)
        return JudgeOutcome(findings=0, parts=0, failed=False)

    monkeypatch.setattr(it, "JUDGE_WALL_SECONDS", 0.05)
    monkeypatch.setattr(ij, "_IJ_JUDGE_GRACE_SECONDS", 0.05)
    monkeypatch.setattr(ij, "judge_recording", sleeper)
    imports = make()
    import_id = _tij_queue(imports, team, spool, real=True)
    job = await _tij_until(imports, team, import_id)
    assert (job.state, job.reason) == ("failed", "timed_out")
    assert [entity.id for entity in await _tij_runs(maker, team)] == [job.run_id]
    (failed,) = await _tij_events(maker, "bench.recording_import_failed", 1)
    assert failed["stage"] == "judging" and failed["reason"] == "timed_out"


async def test_aclose_fails_a_running_job_interrupted_and_removes_its_paths(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles
) -> None:
    imports = make(_TijConverter(gate=asyncio.Event(), mess=True))
    bob = uuid.UUID(team.bob["id"])
    running = _tij_queue(imports, team, spool)
    waiting = _tij_queue(imports, team, spool, user=bob)
    await _tij_until(imports, team, running, {"converting"})
    await imports.aclose()
    for import_id, who in ((running, team.alice_id), (waiting, bob)):
        job = imports.read(team.project_id, who, import_id)
        assert job is not None and (job.state, job.reason) == ("failed", "interrupted")
        _tij_gone(spool, import_id)
    assert imports.reserve(team.alice_id) == "queue_full"


@pytest.mark.parametrize("ending", ["done", "converting", "filing", "judging"])
async def test_after_done_and_after_each_failure_the_job_s_four_paths_are_gone(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles, ending: str
) -> None:
    failure = ImportFailure("unreadable") if ending == "converting" else None
    if ending == "filing":
        doubles.filing = FilingRefusedError(ImportFailure("project_cap"))
    if ending == "judging":
        doubles.outcome = JudgeOutcome(findings=0, parts=0, failed=True)
    imports = make(_TijConverter(failure, mess=True))
    import_id = _tij_queue(imports, team, spool)
    job = await _tij_until(imports, team, import_id)
    assert job.state == ("done" if ending == "done" else "failed")
    _tij_gone(spool, import_id)


def test_the_walker_s_chmod_follows_no_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C9: an unreadable directory swapped for a link between the walker's look and its chmod. The
    link's target keeps its mode and its bytes: the chmod follows no link."""
    job, victim = tmp_path / "job.work", tmp_path / "victim"
    (job / "locked").mkdir(parents=True)
    os.chmod(job / "locked", 0o000)
    victim.write_bytes(b"kept")
    os.chmod(victim, 0o600)
    real = os.chmod

    def swapped(name: Any, mode: int, **kwargs: Any) -> None:
        os.rmdir(name, dir_fd=kwargs["dir_fd"])
        os.symlink(victim, name, dir_fd=kwargs["dir_fd"])
        real(name, mode, **kwargs)

    monkeypatch.setattr(os, "chmod", swapped)
    try:
        ij._ij_remove(job)  # never raises: what it could not remove is logged
    finally:
        monkeypatch.undo()
    assert os.stat(victim).st_mode & 0o777 == 0o600
    assert victim.read_bytes() == b"kept"


async def test_the_start_up_sweep_removes_old_entries_and_keeps_young_ones(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles
) -> None:
    old = time.time() - it.CHILD_WALL_SECONDS - 60
    names = ("a.part", "b.bag", "c.work", "d.out", "e.part", "f.work", "g.txt")
    for name in names:
        path = spool / name
        path.mkdir() if name.endswith((".work", ".out")) else path.write_bytes(b"x")
        if name in ("c.work", "d.out"):
            (path / "inner.mcap").write_bytes(b"x")
        if name[0] in "abcdg":
            os.utime(path, (old, old))
    imports = make(_TijConverter())
    import_id = _tij_queue(imports, team, spool)
    assert (await _tij_until(imports, team, import_id)).state == "done"
    assert sorted(os.listdir(spool)) == ["e.part", "f.work", "g.txt"]


async def test_the_start_up_sweep_leaves_a_spool_another_runner_holds(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles
) -> None:
    """C10: the sweep removes by age alone, so one runner sweeps a spool: the one holding its
    lock. With the lock held elsewhere, another process's old-looking file is left alone."""
    old = time.time() - it.CHILD_WALL_SECONDS - 60
    (spool / "a.bag").write_bytes(b"x")
    os.utime(spool / "a.bag", (old, old))
    other = os.open(spool, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        imports = make(_TijConverter())
        import_id = _tij_queue(imports, team, spool)
        assert (await _tij_until(imports, team, import_id)).state == "done"
        assert os.listdir(spool) == ["a.bag"]
    finally:
        os.close(other)


async def test_a_runner_holds_its_spool_s_lock_until_it_closes(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles
) -> None:
    imports = make(_TijConverter())
    import_id = _tij_queue(imports, team, spool)
    assert (await _tij_until(imports, team, import_id)).state == "done"
    probe = os.open(spool, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(BlockingIOError):
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        await imports.aclose()
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(probe)


async def test_ended_jobs_are_forgotten_when_one_is_queued_with_nobody_reading(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles
) -> None:
    """C10: nobody has to read a job for the old ones to be dropped: queueing forgets too."""
    imports = make(_TijConverter(ImportFailure("unreadable")))
    for _ in range(it.IMPORT_JOBS_KEPT + 3):
        import_id = _tij_queue(imports, team, spool, user=uuid.uuid4())
        async with asyncio.timeout(_TIJ_WAIT_S):
            while imports._entries[import_id].job.state not in _TIJ_ENDED:
                await asyncio.sleep(0.01)
    assert len(imports._entries) <= it.IMPORT_JOBS_KEPT + 1


async def test_jobs_are_forgotten_past_64(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles
) -> None:
    imports = make(_TijConverter(ImportFailure("unreadable")))
    kept: list[tuple[uuid.UUID, uuid.UUID]] = []
    for _ in range(it.IMPORT_JOBS_KEPT + 1):
        who = uuid.uuid4()
        import_id = _tij_queue(imports, team, spool, user=who)
        await _tij_until(imports, team, import_id, user=who)
        kept.append((who, import_id))
    (first_who, first), *rest = kept
    assert imports.read(team.project_id, first_who, first) is None
    assert all(imports.read(team.project_id, who, job) is not None for who, job in rest)


async def test_jobs_are_forgotten_an_hour_after_they_end(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles
) -> None:
    clock = [utcnow()]
    imports = make(_TijConverter(), now=lambda: clock[0])
    import_id = _tij_queue(imports, team, spool)
    await _tij_until(imports, team, import_id)
    clock[0] += timedelta(seconds=it.IMPORT_JOB_KEPT_SECONDS - 1)
    assert imports.read(team.project_id, team.alice_id, import_id) is not None
    clock[0] += timedelta(seconds=2)
    assert imports.read(team.project_id, team.alice_id, import_id) is None


async def test_reserve_answers_in_flight_for_a_slot_or_a_job_and_queue_full_at_four(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles
) -> None:
    imports = make(_TijConverter(gate=asyncio.Event()))
    queued = uuid.uuid4()
    _tij_queue(imports, team, spool, user=queued)
    assert imports.reserve(queued) == "in_flight"
    holders = [uuid.uuid4() for _ in range(it.IMPORT_QUEUE_MAX - 1)]
    slots = [imports.reserve(who) for who in holders]
    assert all(isinstance(slot, ij.ImportSlot) for slot in slots)
    assert imports.reserve(holders[0]) == "in_flight"
    assert imports.reserve(uuid.uuid4()) == "queue_full"
    slot = cast(ij.ImportSlot, slots[0])
    imports.release(slot)
    imports.release(slot)
    again = imports.reserve(holders[0])
    assert isinstance(again, ij.ImportSlot)
    assert imports.reserve(uuid.uuid4()) == "queue_full"


# ── re-judges after a mapping ─────────────────────────────────────────────────────────────────


def _tij_rejudge(
    imports: ij.RecordingImports, team: _Team, run_id: uuid.UUID, user: uuid.UUID | None = None
) -> bool:
    return imports.rejudge(
        project_id=team.project_id, user_id=user or team.alice_id, run_id=run_id,
        part_id=uuid.UUID(int=7), device_id="/joint_states/arm",
    )  # fmt: skip


async def _tij_calls(doubles: _TijDoubles, count: int) -> None:
    async with asyncio.timeout(_TIJ_WAIT_S):
        while len(doubles.calls) < count:
            await asyncio.sleep(0.01)


async def test_a_rejudge_refiles_then_judges_that_one_part(
    make: _TijMake, maker: _TijMaker, team: _Team, doubles: _TijDoubles
) -> None:
    imports, run_id = make(_TijConverter()), uuid.uuid4()
    assert _tij_rejudge(imports, team, run_id) is True
    await _tij_calls(doubles, 2)
    assert doubles.calls == [("refile", run_id), ("judge", run_id)]
    assert doubles.parts == [[uuid.UUID(int=7)]]
    await asyncio.sleep(0.05)
    (judged,) = await _tij_events(maker, "bench.recording_judged", 1)
    assert judged == {
        "run_id": str(run_id),
        "parts": 1,
        "findings": 2,
        "pass": "mapping",
        "failed": False,
    }


async def test_a_second_rejudge_of_a_run_waits_behind_the_first_and_imports_do_not_block_it(
    make: _TijMake, team: _Team, spool: Path, doubles: _TijDoubles
) -> None:
    imports, run_id = make(_TijConverter(gate=asyncio.Event())), uuid.uuid4()
    for _ in range(it.IMPORT_QUEUE_MAX):
        _tij_queue(imports, team, spool, user=uuid.uuid4())
    doubles.judge_gate = asyncio.Event()
    assert _tij_rejudge(imports, team, run_id) and _tij_rejudge(imports, team, run_id)
    await _tij_calls(doubles, 2)
    await asyncio.sleep(0.05)
    assert doubles.calls == [("refile", run_id), ("judge", run_id)]
    doubles.judge_gate.set()
    await _tij_calls(doubles, 4)
    assert doubles.calls[2:] == [("refile", run_id), ("judge", run_id)]


async def test_a_rejudge_answers_false_past_16_waiting_and_after_aclose(
    make: _TijMake, team: _Team, doubles: _TijDoubles
) -> None:
    imports = make(_TijConverter())
    doubles.judge_gate = asyncio.Event()
    assert _tij_rejudge(imports, team, uuid.uuid4())
    await _tij_calls(doubles, 2)
    waiting = [
        _tij_rejudge(imports, team, uuid.uuid4()) for _ in range(it.IMPORT_REJUDGE_QUEUE_MAX)
    ]
    assert all(waiting)
    assert _tij_rejudge(imports, team, uuid.uuid4()) is False
    await imports.aclose()
    assert _tij_rejudge(imports, team, uuid.uuid4()) is False


async def test_a_raising_judge_is_logged_and_the_next_rejudge_still_runs(
    make: _TijMake, team: _Team, doubles: _TijDoubles, caplog: pytest.LogCaptureFixture
) -> None:
    imports = make(_TijConverter())
    doubles.judge_raises = True
    first, second = uuid.uuid4(), uuid.uuid4()
    with caplog.at_level(logging.WARNING, logger=ij.logger.name):
        assert _tij_rejudge(imports, team, first) and _tij_rejudge(imports, team, second)
        await _tij_calls(doubles, 4)
        await asyncio.sleep(0.05)
    assert doubles.calls == [
        ("refile", first),
        ("judge", first),
        ("refile", second),
        ("judge", second),
    ]
    assert sum("re-judge failed" in record.getMessage() for record in caplog.records) == 2


async def test_a_rejudge_checks_the_member_when_it_starts(
    make: _TijMake, maker: _TijMaker, team: _Team, doubles: _TijDoubles
) -> None:
    imports = make(_TijConverter())
    bob = uuid.UUID(team.bob["id"])
    first, demoted, stranger, member = (uuid.uuid4() for _ in range(4))
    doubles.judge_gate = asyncio.Event()
    assert _tij_rejudge(imports, team, first)
    await _tij_calls(doubles, 2)
    assert _tij_rejudge(imports, team, demoted, user=bob)  # queued while Bob is a member
    assert _tij_rejudge(imports, team, stranger, user=uuid.uuid4())
    assert _tij_rejudge(imports, team, member)
    async with maker() as db:
        await db.execute(
            update(Membership).where(Membership.user_id == bob).values(role=Role.VIEWER)
        )
        await db.commit()
    doubles.judge_gate.set()
    await _tij_calls(doubles, 4)
    await asyncio.sleep(0.05)
    assert doubles.calls[2:] == [("refile", member), ("judge", member)]


@pytest.mark.parametrize("when", ["start", "filing"])
async def test_an_import_checks_the_member_when_it_starts_and_when_it_files(
    make: _TijMake, maker: _TijMaker, team: _Team, spool: Path, doubles: _TijDoubles, when: str
) -> None:
    """C10: the uploader was a member when the body arrived, and the job runs later. One who is
    no member (or above) any more when the job starts converts nothing; one who stops being one
    while it converts files nothing. Either way: `filing_failed`, no run, no path left."""
    gate, bob = asyncio.Event(), uuid.UUID(team.bob["id"])
    converter = _TijConverter(gate=gate)
    imports = make(converter)
    ahead = _tij_queue(imports, team, spool) if when == "start" else None
    import_id = _tij_queue(imports, team, spool, user=bob)
    if ahead is not None:
        await _tij_until(imports, team, ahead, {"converting"})
    else:
        await _tij_until(imports, team, import_id, {"converting"}, user=bob)
    async with maker() as db:
        await db.execute(
            update(Membership).where(Membership.user_id == bob).values(role=Role.VIEWER)
        )
        await db.commit()
    gate.set()
    job = await _tij_until(imports, team, import_id, user=bob)
    assert (job.state, job.reason, job.run_id) == ("failed", "filing_failed", None)
    if ahead is not None:
        assert (await _tij_until(imports, team, ahead)).state == "done"
    filed = [run_id for word, run_id in doubles.calls if word == "file"]
    assert len(converter.calls) == 1 and filed == (converter.calls if ahead else [])
    _tij_gone(spool, import_id)
    failed = await _tij_events(maker, "bench.recording_import_failed", 1)
    stage = "queued" if ahead else "filing"
    assert [(event["reason"], event["stage"]) for event in failed] == [("filing_failed", stage)]


async def test_a_refused_refile_judges_nothing(
    make: _TijMake, team: _Team, doubles: _TijDoubles
) -> None:
    imports, run_id, after = make(_TijConverter()), uuid.uuid4(), uuid.uuid4()
    doubles.refiled = False
    assert _tij_rejudge(imports, team, run_id) and _tij_rejudge(imports, team, after)
    await _tij_calls(doubles, 2)
    await asyncio.sleep(0.05)
    assert doubles.calls == [("refile", run_id), ("refile", after)]
