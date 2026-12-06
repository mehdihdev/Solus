"""SOLUSDEV-331 live finding: the local OpenCascade work holds the GIL for tens of seconds on a
large Part Studio (the SO-101 gripper studio, 103 parts), so running it in a thread froze the
API's event loop until its health check failed. It runs in a worker process instead: the event
loop stays responsive, a hung build times out, a crashed worker is replaced, and the results and
refusals cross the process boundary intact.
"""

import asyncio
import os
import time
from collections.abc import AsyncIterator
from types import MappingProxyType

import pytest
from occ_fixtures import box, step_of
from solus_api.design.occ_process import (
    OccPool,
    OccWorkerError,
    build_local_in_process,
    describe_in_process,
)
from solus_api.design.occ_step import StepError
from solus_api.design.types import DesignOpFailedError, LocalBuild


def _spin(seconds: float) -> int:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        pass
    return os.getpid()


def _crash() -> None:
    os._exit(3)


def _fail_op() -> None:
    raise DesignOpFailedError("h1", "hole", "hole_off_face", "$.ops[2].positions[1]")


@pytest.fixture
async def pool() -> AsyncIterator[OccPool]:
    occ = OccPool(max_workers=1, timeout_seconds=20.0)
    yield occ
    occ.reset()


async def test_work_runs_in_another_process_and_the_loop_stays_responsive(pool: OccPool) -> None:
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.05)
            ticks += 1

    task = asyncio.create_task(ticker())
    pid = await pool.run(_spin, 1.0)
    task.cancel()

    assert pid != os.getpid()
    assert ticks >= 10


async def test_a_hung_build_times_out_and_the_pool_recovers() -> None:
    occ = OccPool(max_workers=1, timeout_seconds=5.0)
    try:
        await occ.run(_spin, 0.0)  # started: the timeout below measures the hang, not a spawn
        with pytest.raises(OccWorkerError) as raised:
            await occ.run(_spin, 60.0)
        assert raised.value.code == "timeout"
        assert await occ.run(_spin, 0.0) != os.getpid()
    finally:
        occ.reset()


async def test_one_callers_timeout_never_kills_another_callers_job() -> None:
    occ = OccPool(max_workers=2, timeout_seconds=6.0)
    try:
        hung = asyncio.create_task(occ.run(_spin, 60.0))
        await asyncio.sleep(3.0)
        other = asyncio.create_task(occ.run(_spin, 3.5))

        with pytest.raises(OccWorkerError):
            await hung
        assert await other != os.getpid()
    finally:
        occ.reset()


async def test_the_timeout_starts_when_a_job_starts_not_while_it_queues() -> None:
    occ = OccPool(max_workers=1, timeout_seconds=6.0)
    try:
        first = asyncio.create_task(occ.run(_spin, 3.5))
        queued = asyncio.create_task(occ.run(_spin, 3.5))

        assert await first != os.getpid()
        assert await queued != os.getpid()
    finally:
        occ.reset()


async def test_a_crashed_worker_is_replaced(pool: OccPool) -> None:
    with pytest.raises(OccWorkerError) as raised:
        await pool.run(_crash)

    assert raised.value.code == "crashed"
    assert await pool.run(_spin, 0.0) != os.getpid()


async def test_an_op_failure_crosses_the_process_boundary_intact(pool: OccPool) -> None:
    with pytest.raises(DesignOpFailedError) as raised:
        await pool.run(_fail_op)

    error = raised.value
    assert (error.op_id, error.op, error.reason, error.path) == (
        "h1",
        "hole",
        "hole_off_face",
        "$.ops[2].positions[1]",
    )


async def test_describe_in_process_matches_the_inline_description(pool: OccPool) -> None:
    from solus_api.design.occ_inspect import inspect_parts

    step = step_of({"Wrist_Roll": box((0, 0, 0), (40, 30, 12))})

    assert await describe_in_process(step, pool=pool) == inspect_parts(step)


async def test_an_unreadable_export_is_a_step_error(pool: OccPool) -> None:
    with pytest.raises(StepError):
        await describe_in_process("ISO-10303-21; garbage", pool=pool)


async def test_build_local_in_process_returns_an_immutable_local_build(pool: OccPool) -> None:
    from onshape_design_twin import mount_plan

    plan, _ = mount_plan()
    studio = step_of({"Wrist_Roll": box((0, 0, 0), (40, 30, 12))})

    local = await build_local_in_process(plan, studio, None, pool=pool)

    assert isinstance(local, LocalBuild)
    assert isinstance(local.metrics, MappingProxyType)
    assert isinstance(local.anchors, MappingProxyType)
    assert local.metrics["volume_mm3"] > 0
