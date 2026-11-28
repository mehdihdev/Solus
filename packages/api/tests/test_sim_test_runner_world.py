"""Which world a test runs in (SOLUSDEV-330 P9-11 start step 6; P9 review finding 14).

Among the member's own live worlds Solus started, the first whose provider the bench can stream.
`NO_STREAM` only when the member owns worlds and none can stream; `NEED_WORLD` when they own
none; a teammate's world refuses as before."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from solus_api.livebench.sim_tests import sim_test_runner
from solus_api.livebench.sim_tests.sim_test_runner import NO_STREAM
from solus_api.simulation.sessions_ledger import SessionsLedger
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_sim_test_runner import (
    NO_STREAM_PROVIDER,
    PROVIDER,
    SCENE_REF,
    WORLD,
    Maker,
    TstrBench,
    TstrWorld,
    tstr_nothing_opened,
    tstr_refused,
    tstr_save,
    tstr_seed,
    tstr_spec,
    tstr_start,
    tstr_stored,
)


@pytest.fixture
def maker(engine: AsyncEngine) -> Maker:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def world(maker: Maker) -> TstrWorld:
    return await tstr_seed(maker)


@pytest.fixture
def ledger(maker: Maker) -> SessionsLedger:
    return SessionsLedger(maker)


@pytest.fixture
async def bench(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[TstrBench]:
    made = TstrBench()
    monkeypatch.setattr(sim_test_runner, "start_recording", made.recorder.start)
    monkeypatch.setattr(sim_test_runner, "stop_recording", made.recorder.stop)
    try:
        yield made
    finally:
        await made.manager.aclose_all()


async def tstrw_owned(
    ledger: SessionsLedger, world: TstrWorld, provider: str, session_id: str
) -> None:
    await ledger.record_owned_start(
        project_id=world.project,
        provider=provider,
        session_id=session_id,
        call_id=None,
        scene_ref=SCENE_REF,
        created_by=world.member,
        scene_name=WORLD,
    )


async def test_an_older_world_the_bench_cannot_stream_does_not_hide_one_it_can(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    await tstrw_owned(ledger, world, NO_STREAM_PROVIDER, "older-0001")
    await tstrw_owned(ledger, world, PROVIDER, "newer-0002")
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    started_at = datetime.now(UTC) - timedelta(seconds=1)

    answer = await tstr_start(maker, bench, ledger, world, entry_id, clock=lambda: started_at)

    assert answer["next_tool"] == f"{PROVIDER}.run_routine"
    assert answer["next_args"]["session_id"] == "newer-0002"
    running = (await tstr_stored(maker, world, entry_id)).running
    assert running is not None and running.provider == PROVIDER


async def test_only_worlds_the_bench_cannot_stream_answer_no_stream(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    await tstrw_owned(ledger, world, NO_STREAM_PROVIDER, "older-0001")
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))

    refused = await tstr_refused(tstr_start(maker, bench, ledger, world, entry_id))

    assert refused.message == NO_STREAM
    tstr_nothing_opened(bench, world)
