"""SOLUSDEV-330 P9H-04: the judge's waits on hardware (P9H spec 1.6 steps 5 and 6), split from
`test_sim_test_hardware_judge.py` (its rig and helpers) to keep each file under 800 lines.

A Run still running is polled within ONE budget (`HW_WAIT_SECONDS`), a lost one is judged at
once, a late end reason is read again, and the settle after the Run's end counts what the window
evaluator raised meanwhile. The waits of the worst case sum to 13 s. The clock and the sleep are
fakes; every sleep is summed.
"""

# ruff: noqa: F401, F811 — the rigs' fixtures are imported into this namespace for pytest to find

from __future__ import annotations

import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from hardware_host_rig import hc_identity, hc_room
from solus_api.livebench.runs import store as runs_store
from solus_api.livebench.sim_tests import sim_test_hardware as sth
from solus_api.livebench.sim_tests import sim_test_runner as runner
from solus_api.models import GraphEntity, utcnow
from test_hardware_run_routine import _clean_registry
from test_sim_test_hardware import spies
from test_sim_test_hardware_judge import (
    TshjBench,
    TshjTime,
    jb,
    tshj_close,
    tshj_finding,
    tshj_judge,
    tshj_own,
    tshj_reason,
    tshj_refused,
    tshj_started,
    tshj_untouched,
)


async def tshjw_running(
    jb: TshjBench, *, expired: bool = False, active: bool = True
) -> tuple[uuid.UUID, uuid.UUID]:
    """A test started (expired: 400 s ago), SOL's call approved and its Run filed, running; with
    `active` a capture of this process holds it."""
    start = utcnow() - timedelta(seconds=400 if expired else 1)
    entry, started = await tshj_started(jb, at=start)
    run_id = await tshj_own(jb, started["next_args"], start)
    if active:
        async with jb.b.maker() as db:
            entity = await db.get(GraphEntity, run_id)
            assert entity is not None
            manifest = await runs_store.load(db, jb.artifacts, entity, jb.b.w.owner.id, 60)
        jb.b.captures.active[run_id] = SimpleNamespace(manifest=manifest)
    return entry, run_id


# ----------------------------------------------------------------------------- 5. the wait
async def test_a_running_run_that_stops_within_the_budget_is_judged_with_its_end(
    jb: TshjBench,
) -> None:
    entry, run_id = await tshjw_running(jb)

    async def stop() -> None:
        jb.b.captures.active.pop(run_id)
        await tshj_close(jb, run_id, "stopped")

    answer = await tshj_judge(jb, entry, TshjTime(hooks={2: stop}))
    assert tshj_reason(answer) == ("not_judged", "routine_ended")
    assert answer["routine_end"] == "stopped"


async def test_a_run_still_running_at_the_end_of_the_budget(jb: TshjBench) -> None:
    entry, _ = await tshjw_running(jb)
    time = TshjTime()
    assert await tshj_refused(jb, entry, time) == sth.HW_STILL_FILING
    assert sum(time.slept) == sth.HW_WAIT_SECONDS
    await tshj_untouched(jb, entry)


async def test_after_the_mark_expired_a_run_that_never_closed_ended_and_the_waits_sum_to_13(
    jb: TshjBench,
) -> None:
    entry, run_id = await tshjw_running(jb, expired=True)
    time = TshjTime()
    answer = await tshj_judge(jb, entry, time)
    assert tshj_reason(answer) == ("not_judged", "routine_ended")
    assert (answer["routine_end"], answer["run_id"]) == (None, str(run_id))
    assert sum(time.slept) == sth.HW_WAIT_SECONDS + runner.JUDGE_SETTLE_SECONDS == 13.0


@pytest.mark.parametrize(("aged", "lost"), [(31.0, True), (5.0, False)])
async def test_a_run_no_capture_holds_is_lost_only_after_thirty_seconds(
    jb: TshjBench, aged: float, lost: bool
) -> None:
    entry, run_id = await tshjw_running(jb, active=False)
    await tshj_close(jb, run_id, None, status="running", aged=aged)
    time = TshjTime()
    if lost:
        answer = await tshj_judge(jb, entry, time)
        assert tshj_reason(answer) == ("not_judged", "routine_ended")
        assert answer["routine_end"] is None and answer["run_id"] == str(run_id)
    else:
        assert await tshj_refused(jb, entry, time) == sth.HW_STILL_FILING
        assert sum(time.slept) == sth.HW_WAIT_SECONDS


async def test_an_end_reason_written_late_is_read_again(jb: TshjBench) -> None:
    entry, run_id = await tshjw_running(jb, active=False)
    await tshj_close(jb, run_id, None)

    async def late() -> None:  # a session's close files the routine's end after the Run's stop
        await tshj_close(jb, run_id, "done")

    time = TshjTime(hooks={1: late})
    answer = await tshj_judge(jb, entry, time)
    assert tshj_reason(answer) == ("passed", None) and answer["routine_end"] == "done"
    assert time.slept[0] == 1.0


async def test_a_restart_ended_the_routine(jb: TshjBench) -> None:
    entry, run_id = await tshjw_running(jb, active=False)
    await tshj_close(jb, run_id, "restart")
    answer = await tshj_judge(jb, entry, TshjTime())
    assert tshj_reason(answer) == ("not_judged", "routine_ended")
    assert answer["routine_end"] == "restart"


# ----------------------------------------------------------------------------- 6. the settle
async def test_a_finding_raised_just_after_the_runs_end_fails_the_test(jb: TshjBench) -> None:
    entry, run_id = await tshjw_running(jb, active=False)
    await tshj_close(jb, run_id, "done")

    async def raised() -> None:  # the window evaluator's tick, during the settle
        await tshj_finding(jb)

    time = TshjTime(hooks={1: raised})
    answer = await tshj_judge(jb, entry, time)
    assert tshj_reason(answer) == ("failed", None)
    assert 0 < time.slept[0] <= runner.JUDGE_SETTLE_SECONDS
