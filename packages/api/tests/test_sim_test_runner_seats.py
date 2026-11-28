"""Who closes a session a saved test opened (SOLUSDEV-330 P9 review round 3, findings 2, 3, 5, 6).

The close is decided from the in-memory seats (`sim_test_attached`), in the same event-loop step
as the attach and the decision: two judges that overlap close a session exactly once; a test that
attached and has not stored its mark yet keeps it open through another start's undo; a session
being closed is attached to by no test and no person; an expired test that is never judged keeps
no session open."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.bench_session_service import close_bench_session
from solus_api.livebench.bench_subject_types import BenchActor
from solus_api.livebench.sim_tests import sim_test_runner
from solus_api.livebench.sim_tests.sim_test_runner import CHANGED_WHILE_STARTING, judge_test_run
from solus_api.livebench.sim_tests.sim_test_store import mark_running, write_result
from solus_api.models import User
from solus_api.simulation.sessions_ledger import SessionsLedger
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_sim_test_runner import (
    Maker,
    TstrBench,
    TstrWorld,
    tstr_events,
    tstr_open_own,
    tstr_owned_world,
    tstr_refused,
    tstr_save,
    tstr_seed,
    tstr_spec,
    tstr_start,
    tstr_stored,
)

_TR3_WAIT = 30.0


@pytest.fixture
def tr3_maker(engine: AsyncEngine) -> Maker:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def tr3_world(tr3_maker: Maker) -> TstrWorld:
    return await tstr_seed(tr3_maker)


@pytest.fixture
def tr3_ledger(tr3_maker: Maker) -> SessionsLedger:
    return SessionsLedger(tr3_maker)


@pytest.fixture
async def tr3_bench(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[TstrBench]:
    made = TstrBench()
    monkeypatch.setattr(sim_test_runner, "start_recording", made.recorder.start)
    monkeypatch.setattr(sim_test_runner, "stop_recording", made.recorder.stop)
    try:
        yield made
    finally:
        await made.manager.aclose_all()


class _Tr3Closes:
    """`close_bench_session` as the runner calls it, counted, and held at a gate when asked."""

    def __init__(self) -> None:
        self.calls: list[uuid.UUID] = []
        self.hold = False
        self.reached, self.release = asyncio.Event(), asyncio.Event()

    async def close(self, deps: Any, db: Any, actor: BenchActor, session_id: uuid.UUID) -> Any:
        self.calls.append(session_id)
        if self.hold:
            self.reached.set()
            await self.release.wait()
        return await close_bench_session(deps, db, actor, session_id)


def _tr3_gate(act: Callable[..., Awaitable[Any]], wanted: Callable[..., bool]) -> Any:
    """`act`, held at its start for the calls `wanted` picks until the test releases it."""
    reached, release = asyncio.Event(), asyncio.Event()

    async def gated(*args: Any, **kwargs: Any) -> Any:
        if wanted(*args, **kwargs):
            reached.set()
            await release.wait()
        return await act(*args, **kwargs)

    gated.reached, gated.release = reached, release  # type: ignore[attr-defined]
    return gated


async def _tr3_judge(
    maker: Maker, bench: TstrBench, world: TstrWorld, entry_id: uuid.UUID, at: datetime
) -> dict[str, Any]:
    async def no_sleep(seconds: float) -> None:
        return None

    async with maker() as db:
        user = await db.get(User, world.member)
        assert user is not None
        actor = BenchActor(project_id=world.project, team_id=world.team, user=user, via="sol")
        with bind_scope(GraphReadScope(world.project, viewer_id=world.member)):
            return await judge_test_run(
                bench.deps, db, actor, entry_id, clock=lambda: at, sleep=no_sleep
            )


async def _tr3_expired_then_attached(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    """A opened S an hour ago and recorded it (its mark has expired); B then attached to S and
    is running. Answers A's entry, B's entry, S and A's recording."""
    await tstr_owned_world(ledger, world, world.member)
    first = await tstr_save(maker, world, tstr_spec([world.arm]))
    long_ago = datetime.now(UTC) - timedelta(hours=1)
    started = await tstr_start(maker, bench, ledger, world, first, clock=lambda: long_ago)
    second = await tstr_save(maker, world, tstr_spec([world.wrist]), name="Wrist check")
    attached = await tstr_start(maker, bench, ledger, world, second)
    assert attached["session_id"] == started["session_id"]
    return first, second, uuid.UUID(started["session_id"]), uuid.UUID(started["run_id"])


async def _tr3_ended_once(
    maker: Maker, bench: TstrBench, world: TstrWorld, session_id: uuid.UUID, closes: _Tr3Closes
) -> None:
    assert bench.manager.get(world.project, session_id).status == "ended"
    assert closes.calls == [session_id]
    stopped = await tstr_events(maker, world.project, "bench.session_stopped")
    assert [event["session_id"] for event in stopped] == [str(session_id)]


async def test_two_judges_overlapping_while_the_first_stops_its_recording_close_once(
    tr3_maker: Maker,
    tr3_bench: TstrBench,
    tr3_ledger: SessionsLedger,
    tr3_world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding 2, the first order: A is judged late and waits in its recording's stop; B is
    judged meanwhile. The session is closed once."""
    maker, bench, world = tr3_maker, tr3_bench, tr3_world
    first, second, session_id, first_run = await _tr3_expired_then_attached(
        maker, bench, tr3_ledger, world
    )
    closes = _Tr3Closes()
    monkeypatch.setattr(sim_test_runner, "close_bench_session", closes.close)
    stop = _tr3_gate(bench.recorder.stop, lambda *a, **k: k.get("run_id") == first_run)
    monkeypatch.setattr(sim_test_runner, "stop_recording", stop)

    now = datetime.now(UTC)
    a_task = asyncio.ensure_future(_tr3_judge(maker, bench, world, first, now))
    try:
        await asyncio.wait_for(stop.reached.wait(), _TR3_WAIT)
        later = now + timedelta(hours=1)  # B's mark has expired too: B is judged not_finished
        await asyncio.wait_for(_tr3_judge(maker, bench, world, second, later), _TR3_WAIT)
    finally:
        stop.release.set()
        await asyncio.wait_for(asyncio.gather(a_task, return_exceptions=True), _TR3_WAIT)

    assert a_task.result()["reason"] == "not_finished"
    await _tr3_ended_once(maker, bench, world, session_id, closes)
    assert bench.recorder.stopped == [{"run_id": first_run}]


async def test_two_judges_overlapping_while_the_second_stores_its_result_close_once(
    tr3_maker: Maker,
    tr3_bench: TstrBench,
    tr3_ledger: SessionsLedger,
    tr3_world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding 2, the other order: B's judge has ended its cleanup and waits to store its
    result (its mark still stored) while A is judged late. The session is closed once."""
    maker, bench, world = tr3_maker, tr3_bench, tr3_world
    first, second, session_id, _ = await _tr3_expired_then_attached(maker, bench, tr3_ledger, world)
    closes = _Tr3Closes()
    monkeypatch.setattr(sim_test_runner, "close_bench_session", closes.close)

    def of_second(*args: Any, **kwargs: Any) -> bool:
        return second in args or any(
            getattr(getattr(a, "entry", None), "id", None) == second for a in args
        )

    write = _tr3_gate(write_result, of_second)
    monkeypatch.setattr(sim_test_runner, "write_result", write)

    now = datetime.now(UTC)
    b_task = asyncio.ensure_future(
        _tr3_judge(maker, bench, world, second, now + timedelta(hours=1))
    )
    try:
        await asyncio.wait_for(write.reached.wait(), _TR3_WAIT)
        await asyncio.wait_for(_tr3_judge(maker, bench, world, first, now), _TR3_WAIT)
    finally:
        write.release.set()
        await asyncio.wait_for(asyncio.gather(b_task, return_exceptions=True), _TR3_WAIT)

    assert b_task.result()["reason"] == "not_finished"
    await _tr3_ended_once(maker, bench, world, session_id, closes)


async def test_an_undo_leaves_a_session_a_test_attached_to_and_has_not_marked_yet(
    tr3_maker: Maker,
    tr3_bench: TstrBench,
    tr3_ledger: SessionsLedger,
    tr3_world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding 3: X opens S and records it; Y attaches to S and waits before its claim (no mark
    stored); X then fails and undoes. S stays open for Y, and Y's end closes it."""
    maker, bench, world = tr3_maker, tr3_bench, tr3_world
    await tstr_owned_world(tr3_ledger, world, world.member)
    x_entry = await tstr_save(maker, world, tstr_spec([world.arm]))
    y_entry = await tstr_save(maker, world, tstr_spec([world.wrist]), name="Wrist check")
    x_claim = _tr3_gate(sim_test_runner._StrStart.claim, lambda self, *a: self.entry_id == x_entry)
    y_claim = _tr3_gate(x_claim, lambda self, *a: self.entry_id == y_entry)
    monkeypatch.setattr(sim_test_runner._StrStart, "claim", y_claim)
    plain_mark = mark_running

    async def x_changed(db: Any, project: Any, entry_id: uuid.UUID, *rest: Any) -> Any:
        if entry_id == x_entry:
            raise APIError(409, "conflict", CHANGED_WHILE_STARTING)
        return await plain_mark(db, project, entry_id, *rest)

    monkeypatch.setattr(sim_test_runner, "mark_running", x_changed)
    x_task = asyncio.ensure_future(tstr_start(maker, bench, tr3_ledger, world, x_entry))
    y_task: asyncio.Future[Any] | None = None
    try:
        await asyncio.wait_for(x_claim.reached.wait(), _TR3_WAIT)  # X waits at its claim
        y_task = asyncio.ensure_future(tstr_start(maker, bench, tr3_ledger, world, y_entry))
        await asyncio.wait_for(y_claim.reached.wait(), _TR3_WAIT)  # Y attached, no mark yet
        [session_id] = bench.active(world.project)
        x_claim.release.set()  # X claims, is refused at its mark and undoes, Y still unmarked
        refused = await asyncio.wait_for(tstr_refused(x_task), _TR3_WAIT)
        assert refused.message == CHANGED_WHILE_STARTING
        assert bench.manager.get(world.project, session_id).status == "active"
    finally:
        x_claim.release.set()
        y_claim.release.set()
        tasks = [x_task, *([y_task] if y_task is not None else [])]
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), _TR3_WAIT)

    assert y_task is not None and y_task.result()["session_id"] == str(session_id)
    assert bench.manager.get(world.project, session_id).status == "active"
    y_mark = (await tstr_stored(maker, world, y_entry)).running
    assert y_mark is not None
    await _tr3_judge(maker, bench, world, y_entry, y_mark.expires_at + timedelta(seconds=1))
    assert bench.manager.get(world.project, session_id).status == "ended"


async def _tr3_closing(
    maker: Maker,
    bench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[asyncio.Future[Any], uuid.UUID, _Tr3Closes]:
    """A test opened S and is judged; its close of S is held at the gate (decided, not done)."""
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    long_ago = datetime.now(UTC) - timedelta(hours=1)
    started = await tstr_start(maker, bench, ledger, world, entry_id, clock=lambda: long_ago)
    closes = _Tr3Closes()
    closes.hold = True
    monkeypatch.setattr(sim_test_runner, "close_bench_session", closes.close)
    judge = asyncio.ensure_future(_tr3_judge(maker, bench, world, entry_id, datetime.now(UTC)))
    await asyncio.wait_for(closes.reached.wait(), _TR3_WAIT)
    return judge, uuid.UUID(started["session_id"]), closes


async def test_a_test_starting_while_its_session_is_being_closed_gets_its_own_session(
    tr3_maker: Maker,
    tr3_bench: TstrBench,
    tr3_ledger: SessionsLedger,
    tr3_world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    maker, bench, world = tr3_maker, tr3_bench, tr3_world
    judge, closing, closes = await _tr3_closing(maker, bench, tr3_ledger, world, monkeypatch)
    try:
        other = await tstr_save(maker, world, tstr_spec([world.wrist]), name="Wrist check")
        answer = await asyncio.wait_for(
            tstr_start(maker, bench, tr3_ledger, world, other), _TR3_WAIT
        )
    finally:
        closes.release.set()
        await asyncio.wait_for(asyncio.gather(judge, return_exceptions=True), _TR3_WAIT)

    own = uuid.UUID(answer["session_id"])
    assert own != closing
    assert bench.manager.get(world.project, closing).status == "ended"
    assert bench.manager.get(world.project, own).status == "active"


async def test_a_persons_open_while_a_test_closes_the_session_gets_a_session_left_open(
    tr3_maker: Maker,
    tr3_bench: TstrBench,
    tr3_ledger: SessionsLedger,
    tr3_world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A person's open after the close was decided does not attach to the closing session, so
    the close never ends a session a person holds."""
    maker, bench, world = tr3_maker, tr3_bench, tr3_world
    judge, closing, closes = await _tr3_closing(maker, bench, tr3_ledger, world, monkeypatch)
    try:
        person = await asyncio.wait_for(tstr_open_own(maker, bench, world), _TR3_WAIT)
    finally:
        closes.release.set()
        await asyncio.wait_for(asyncio.gather(judge, return_exceptions=True), _TR3_WAIT)

    assert person.id != closing
    assert bench.manager.get(world.project, closing).status == "ended"
    assert bench.manager.get(world.project, person.id).status == "active"


async def test_an_expired_test_never_judged_keeps_no_session_open_after_the_last_live_one(
    tr3_maker: Maker,
    tr3_bench: TstrBench,
    tr3_ledger: SessionsLedger,
    tr3_world: TstrWorld,
) -> None:
    """A opened S and expired, and nobody ever judges it; B attached and is judged: S, which a
    test opened and no person attached to, is closed at B's end."""
    maker, bench, world = tr3_maker, tr3_bench, tr3_world
    _, second, session_id, _ = await _tr3_expired_then_attached(maker, bench, tr3_ledger, world)

    later = datetime.now(UTC) + timedelta(hours=1)
    await _tr3_judge(maker, bench, world, second, later)

    assert bench.manager.get(world.project, session_id).status == "ended"
