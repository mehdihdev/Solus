"""SOLUSDEV-330 P4 review round 2 (T1.2's heartbeat rule, carried by the orchestrator to SOL's run
tools): `bench.list_runs` and `bench.open_run` read a running record that no capture of this process
holds as interrupted only once its last checkpoint is older than `LOST_AFTER_SECONDS`; a fresher one
is another process's live recording and reads running."""

from __future__ import annotations

import pytest
from solus_api.agent.tools.bench_tool_types import LIST_RUNS, OPEN_RUN
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_run_tools import (  # noqa: F401 — `brt` is a fixture
    _brt_entity,
    _brt_file,
    _brt_ok,
    _brt_part_subject,
    _BrtRig,
    brt,
)
from test_run_lost_heartbeat import stale_checkpoint


@pytest.mark.parametrize(("stale", "status"), [(True, "interrupted"), (False, "running")])
async def test_a_running_run_no_capture_here_holds_is_interrupted_once_its_checkpoint_is_stale(
    brt: _BrtRig,  # noqa: F811
    db: AsyncSession,
    stale: bool,
    status: str,
) -> None:
    lone = await _brt_entity(db, brt.project, "lone board")
    run = await _brt_file(brt, db, subject=_brt_part_subject(lone), status="running")
    if stale:
        await stale_checkpoint(db, run)

    (row,) = [r for r in _brt_ok(await brt.call(brt.alice, LIST_RUNS, {})) if "run_id" in r]
    opened = _brt_ok(await brt.call(brt.alice, OPEN_RUN, {"run_id": str(run)}))[0]

    assert (row["run_id"], row["status"]) == (str(run), status)
    assert opened["status"] == status
