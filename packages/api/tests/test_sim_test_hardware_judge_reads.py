"""SOLUSDEV-330 P9H amendment H9: the hardware judge's reads after review round 1, on the rig of
`test_sim_test_hardware_judge.py`.

(a) the findings window ENDS at the Run's end plus the settle (by `first_seen`); (b) the test's
card is matched exactly in SQL and its Run is the EARLIEST matching one filed since the start, so
newer cards and Runs never push the test's own out; (c) no project lock is held while a manifest
is loaded; (d) a manifest is loaded once per judge call; (e) an unreadable candidate that becomes
readable is checked to be the test's; (f) no wait sleeps inside a transaction. Nothing moves; the
clock and the sleep are fakes.
"""

# ruff: noqa: F401, F811 — the rigs' fixtures are imported into this namespace for pytest to find

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hardware_host_rig import hc_identity, hc_room
from solus_api.agent.tools.tool import ToolException
from solus_api.graph import kinds
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.bench_subject_types import BenchActor
from solus_api.livebench.runs import store as runs_store
from solus_api.livebench.runs.models import RoutineRecord, RunManifest, RunSummary
from solus_api.livebench.sim_tests import sim_test_hardware as sth
from solus_api.livebench.sim_tests import sim_test_runner as runner
from solus_api.models import ConfirmationStatus, GraphEntity, User, utcnow
from solus_api.services.solus_graph import lock_project
from sqlalchemy import select, text
from test_hardware_run_routine import _clean_registry
from test_sim_test_hardware import spies, tsth_save, tsth_start, tsth_trajectory
from test_sim_test_hardware_judge import (
    TshjBench,
    TshjTime,
    jb,
    tshj_card,
    tshj_close,
    tshj_file,
    tshj_finding,
    tshj_judge,
    tshj_reason,
    tshj_record,
    tshj_refused,
    tshj_started,
)

_S = ConfirmationStatus


# ----------------------------------------------------------------------------- helpers
def tshjr_other(args: dict[str, Any], n: int) -> dict[str, Any]:
    """Another routine's call: the same sweep to another upper bound."""
    return {**args, "sweep": {**args["sweep"], "upper": 10.0 + n}}


async def tshjr_filed_at(jb: TshjBench, run_id: uuid.UUID, at: datetime) -> None:
    async with jb.b.maker() as db:
        entity = await db.get(GraphEntity, run_id)
        assert entity is not None
        entity.created_at = at
        await db.commit()


async def tshjr_run(
    jb: TshjBench, args: dict[str, Any], card: uuid.UUID, at: datetime, end: str = "done"
) -> uuid.UUID:
    """A routine Run of `card`'s call, filed at `at` and closed with `end`."""
    run_id = await tshj_file(jb, tshj_record(jb, args, card))
    await tshjr_filed_at(jb, run_id, at)
    await tshj_close(jb, run_id, end)
    return run_id


async def tshjr_ended(jb: TshjBench, run_id: uuid.UUID) -> datetime:
    async with jb.b.maker() as db:
        entity = await db.get(GraphEntity, run_id)
        assert entity is not None
        ended = runs_store.summary(entity).ended_at
        assert ended is not None
        return ended


async def tshjr_seen(jb: TshjBench, first: datetime, last: datetime) -> None:
    """The project's one finding stamped as first raised at `first`, last at `last`."""
    async with jb.b.maker() as db:
        row = await db.scalar(select(GraphEntity).where(
            GraphEntity.project_id == jb.project, GraphEntity.kind == kinds.FINDING))  # fmt: skip
        assert row is not None
        stamps = {"first_seen": first.astimezone(UTC).isoformat(),
                  "last_seen": last.astimezone(UTC).isoformat()}  # fmt: skip
        row.attrs = {**row.attrs, **stamps}
        await db.commit()


async def tshjr_fill(
    jb: TshjBench, run_id: uuid.UUID, routine: RoutineRecord, end: str | None
) -> None:
    """A Run with no checkpoint gets its first one, closed: as another process saves it."""
    owner = jb.b.w.owner.id
    async with jb.b.maker() as db:
        entity = await db.get(GraphEntity, run_id)
        assert entity is not None
        closed = {**entity.attrs["summary"], "status": "completed", "ended_at": utcnow()}
        info = RunSummary.model_validate(closed)
        ended = routine.model_copy(update={"end_reason": end})
        manifest = RunManifest(robot_id=info.robot_id, started_at=info.started_at, routine=ended)
        await runs_store.save(db, jb.artifacts, entity, info, manifest, owner, final=False)
        await db.commit()


async def tshjr_idle(
    jb: TshjBench, entry: uuid.UUID, time: TshjTime
) -> tuple[dict[str, Any] | str, list[bool]]:
    """The judge as `tshj_judge` runs it; each sleep records whether its session was inside a
    transaction."""
    held: list[bool] = []
    async with jb.b.maker() as db:
        member = await db.get(User, jb.b.w.owner.id)
        assert member is not None
        actor = BenchActor(project_id=jb.project, team_id=jb.b.w.project.team_id, user=member,
                           via="sol")  # fmt: skip

        async def sleep(seconds: float) -> None:
            held.append(db.in_transaction())
            await time.sleep(seconds)

        with bind_scope(GraphReadScope(jb.project, viewer_id=member.id)):
            try:
                answer: dict[str, Any] | str = await runner.judge_test_run(
                    jb.deps, db, actor, entry, clock=time.now, sleep=sleep
                )
            except ToolException as exc:
                answer = exc.message
    return answer, held


def tshjr_count_loads(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    loads: list[uuid.UUID] = []
    load = runs_store.load

    async def counted(db: Any, store: Any, entity: GraphEntity, *rest: Any) -> RunManifest:
        loads.append(entity.id)
        return await load(db, store, entity, *rest)

    monkeypatch.setattr(runs_store, "load", counted)
    return loads


# ----------------------------------------------------------------------------- (a) the window ends
@pytest.mark.parametrize(
    ("first", "last", "verdict"),
    [(runner.JUDGE_SETTLE_SECONDS + 5.0, None, "passed"), (0.0, 20.0, "failed"),
     (2.0, None, "failed")],
    ids=["after_the_settle", "inside_and_still_firing", "inside_the_settle"],
)  # fmt: skip
async def test_a_finding_counts_only_when_first_seen_by_the_runs_end_plus_the_settle(
    jb: TshjBench, first: float, last: float | None, verdict: str
) -> None:
    start = utcnow() - timedelta(seconds=60)
    entry, started = await tshj_started(jb, at=start)
    args = started["next_args"]
    card = await tshj_card(
        jb, args, _S.APPROVED, created=start, decided=start + timedelta(seconds=1)
    )
    run_id = await tshjr_run(jb, args, card, start + timedelta(seconds=2))
    ended = await tshjr_ended(jb, run_id)
    await tshj_finding(jb)
    seen = ended + timedelta(seconds=first)
    await tshjr_seen(jb, seen, ended + timedelta(seconds=last) if last is not None else seen)
    answer = await tshj_judge(jb, entry, TshjTime(at=ended + timedelta(seconds=60)))
    assert (answer["verdict"], answer["run_id"]) == (verdict, str(run_id))


# ----------------------------------------------------------------------------- (b) the reads
async def test_newer_cards_and_runs_of_other_routines_never_push_the_tests_own_out(
    jb: TshjBench,
) -> None:
    start = utcnow() - timedelta(seconds=120)
    entry, started = await tshj_started(jb, at=start)
    args = started["next_args"]
    card = await tshj_card(
        jb, args, _S.APPROVED, created=start, decided=start + timedelta(seconds=1)
    )
    run_id = await tshjr_run(jb, args, card, start + timedelta(seconds=2))
    for n in range(70):  # newer cards of the same call on another robot, or of another member
        elsewhere = {**args, "robot_id": str(uuid.uuid4())} if n % 2 else args
        await tshj_card(jb, elsewhere, _S.PENDING, created=start + timedelta(seconds=3 + n / 10),
                        user=jb.b.w.mate if n % 2 == 0 else None)  # fmt: skip
    for n in range(8):  # newer cards of the same robot and member, other calls
        await tshj_card(jb, tshjr_other(args, n), _S.REJECTED,
                        created=start + timedelta(seconds=10 + n))  # fmt: skip
    for n in range(sth.HW_RUNS_READ):
        theirs = tshjr_other(args, 100 + n)
        other = await tshj_card(jb, theirs, _S.APPROVED, created=start + timedelta(seconds=30 + n),
                                decided=start + timedelta(seconds=30 + n))  # fmt: skip
        await tshjr_run(jb, theirs, other, start + timedelta(seconds=40 + n))
    answer = await tshj_judge(jb, entry, TshjTime())
    assert tshj_reason(answer) == ("passed", None) and answer["run_id"] == str(run_id)


async def test_the_card_matches_by_value_not_by_text(jb: TshjBench) -> None:
    start = utcnow() - timedelta(seconds=60)
    entry, started = await tshj_started(jb, at=start)
    args = started["next_args"]
    stored = {**args, "robot_id": args["robot_id"].upper(), "duration_s": int(args["duration_s"])}
    card = await tshj_card(jb, stored, _S.APPROVED, created=start,
                           decided=start + timedelta(seconds=1))  # fmt: skip
    run_id = await tshjr_run(jb, args, card, start + timedelta(seconds=2))
    answer = await tshj_judge(jb, entry, TshjTime())
    assert tshj_reason(answer) == ("passed", None) and answer["run_id"] == str(run_id)


async def test_a_card_with_positions_reordered_and_joints_recased_is_the_tests_by_its_digest(
    jb: TshjBench,
) -> None:
    first, second = jb.b.parts[0].id, jb.b.parts[1].id
    points = [(0.0, {first: 0.0, second: 0.0}), (1.0, {first: 0.1, second: -0.1})]
    entry = await tsth_save(jb.b, tsth_trajectory([first, second], points))
    start = utcnow() - timedelta(seconds=60)
    started = await tsth_start(jb.b, entry, at=start)
    args = started["next_args"]
    turned = [{**point, "positions": [{**row, "joint": row["joint"].upper()}
                                      for row in reversed(point["positions"])]}
              for point in args["waypoints"]]  # fmt: skip
    copied = {**args, "waypoints": turned}  # the same call by the digest's rule (spec 1.4)
    assert copied != args
    card = await tshj_card(jb, copied, _S.APPROVED, created=start,
                           decided=start + timedelta(seconds=1))  # fmt: skip
    joints = [{"part_id": str(part), "bound": "request"} for part in (first, second)]
    record = RoutineRecord(
        kind="joint_trajectory", args={k: v for k, v in copied.items() if k != "robot_id"},
        bounds={"duration_s": args["duration_s"], "joints": joints}, torque_limit_fraction=0.5,
        approver_id=jb.b.w.owner.id, confirmation_id=str(card),
    )  # fmt: skip
    run_id = await tshj_file(jb, record)
    await tshjr_filed_at(jb, run_id, start + timedelta(seconds=2))
    await tshj_close(jb, run_id, "done")
    answer = await tshj_judge(jb, entry, TshjTime())
    assert tshj_reason(answer) == ("passed", None) and answer["run_id"] == str(run_id)


async def test_runs_filed_between_the_start_and_the_approval_never_push_the_tests_out(
    jb: TshjBench,
) -> None:
    start = utcnow() - timedelta(seconds=60)
    entry, started = await tshj_started(jb, at=start)
    args = started["next_args"]
    for n in range(sth.HW_RUNS_READ):  # the member's own recordings while the card waited
        recording = await tshj_file(jb, None, status="completed")
        await tshjr_filed_at(jb, recording, start + timedelta(seconds=2 + n))
    decided = start + timedelta(seconds=20)
    card = await tshj_card(jb, args, _S.APPROVED, created=start, decided=decided)
    run_id = await tshjr_run(jb, args, card, decided + timedelta(seconds=1))
    answer = await tshj_judge(jb, entry, TshjTime())
    assert tshj_reason(answer) == ("passed", None) and answer["run_id"] == str(run_id)


async def test_a_rerun_with_an_earlier_approved_card_still_reads_from_this_approval(
    jb: TshjBench,
) -> None:
    start = utcnow() - timedelta(seconds=60)
    entry, started = await tshj_started(jb, at=start)
    args = started["next_args"]
    earlier = await tshj_card(jb, args, _S.APPROVED, created=start - timedelta(seconds=600),
                              decided=start - timedelta(seconds=590))  # fmt: skip
    await tshjr_run(jb, args, earlier, start - timedelta(seconds=589))
    for n in range(sth.HW_RUNS_READ):  # the member's own recordings while the new card waited
        recording = await tshj_file(jb, None, status="completed")
        await tshjr_filed_at(jb, recording, start + timedelta(seconds=2 + n))
    decided = start + timedelta(seconds=20)
    card = await tshj_card(jb, args, _S.APPROVED, created=start, decided=decided)
    run_id = await tshjr_run(jb, args, card, decided + timedelta(seconds=1))
    answer = await tshj_judge(jb, entry, TshjTime())
    assert tshj_reason(answer) == ("passed", None) and answer["run_id"] == str(run_id)


@pytest.mark.parametrize(("before", "found"), [(10.0, False), (2.0, True)])
async def test_a_run_filed_before_the_approval_counts_only_within_the_allowance(
    jb: TshjBench, before: float, found: bool
) -> None:
    start = utcnow() - timedelta(seconds=60)
    entry, started = await tshj_started(jb, at=start)
    args = started["next_args"]
    decided = start + timedelta(seconds=30)
    card = await tshj_card(jb, args, _S.APPROVED, created=start, decided=decided)
    run_id = await tshjr_run(jb, args, card, decided - timedelta(seconds=before))
    answer = await tshj_judge(jb, entry, TshjTime())
    expected = (("passed", None), str(run_id)) if found else (("not_judged", "not_started"), None)
    assert (tshj_reason(answer), answer["run_id"]) == expected
    assert sth.HW_DECIDED_SLACK_SECONDS == 5.0


async def test_a_run_of_the_same_routine_filed_before_the_start_is_not_the_tests(
    jb: TshjBench,
) -> None:
    start = utcnow() - timedelta(seconds=60)
    entry, started = await tshj_started(jb, at=start)
    args = started["next_args"]
    card = await tshj_card(jb, args, _S.APPROVED, created=start - timedelta(seconds=20),
                           decided=start - timedelta(seconds=10))  # fmt: skip
    await tshjr_run(jb, args, card, start - timedelta(seconds=5))
    answer = await tshj_judge(jb, entry, TshjTime())
    assert tshj_reason(answer) == ("not_judged", "not_started") and answer["run_id"] is None


async def test_a_card_approved_after_the_mark_expired_has_its_run_judged(jb: TshjBench) -> None:
    now = utcnow()
    start = now - timedelta(seconds=400)
    entry, started = await tshj_started(jb, at=start)
    args = started["next_args"]
    card = await tshj_card(jb, args, _S.APPROVED, created=start + timedelta(seconds=1),
                           decided=now - timedelta(seconds=20))  # fmt: skip
    run_id = await tshjr_run(jb, args, card, now - timedelta(seconds=19))
    answer = await tshj_judge(jb, entry, TshjTime(at=now))
    assert tshj_reason(answer) == ("passed", None) and answer["run_id"] == str(run_id)


async def test_of_two_matching_runs_the_earliest_is_the_tests(jb: TshjBench) -> None:
    start = utcnow() - timedelta(seconds=60)
    entry, started = await tshj_started(jb, at=start)
    args = started["next_args"]
    card = await tshj_card(
        jb, args, _S.APPROVED, created=start, decided=start + timedelta(seconds=1)
    )
    first = await tshjr_run(jb, args, card, start + timedelta(seconds=2), "stopped")
    await tshjr_run(jb, args, card, start + timedelta(seconds=3), "done")
    answer = await tshj_judge(jb, entry, TshjTime())
    assert tshj_reason(answer) == ("not_judged", "routine_ended")
    assert (answer["run_id"], answer["routine_end"]) == (str(first), "stopped")


# ----------------------------------------------------------------------------- (c) the lock
async def test_no_project_lock_is_held_while_a_manifest_is_loaded(
    jb: TshjBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = utcnow() - timedelta(seconds=60)
    entry, started = await tshj_started(jb, at=start)
    args = started["next_args"]
    card = await tshj_card(
        jb, args, _S.APPROVED, created=start, decided=start + timedelta(seconds=1)
    )
    run_id = await tshjr_run(jb, args, card, start + timedelta(seconds=2))
    taken: list[uuid.UUID] = []
    load = runs_store.load

    async def locking(db: Any, store: Any, entity: GraphEntity, *rest: Any) -> RunManifest:
        async with jb.b.maker() as other:  # the routine's own final save, as it takes the lock
            await other.execute(text("SET LOCAL lock_timeout = '2s'"))
            await lock_project(other, jb.project)
            taken.append(entity.id)
            await other.rollback()
        return await load(db, store, entity, *rest)

    monkeypatch.setattr(runs_store, "load", locking)
    answer = await tshj_judge(jb, entry, TshjTime())
    assert tshj_reason(answer) == ("passed", None) and taken[0] == run_id


# ----------------------------------------------------------------------------- (d) one load per Run
async def test_the_filing_poll_loads_each_finished_run_once(
    jb: TshjBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = utcnow()
    start = now - timedelta(seconds=60)
    entry, started = await tshj_started(jb, at=start)
    args = started["next_args"]
    await tshj_card(jb, args, _S.APPROVED, created=start, decided=now - timedelta(seconds=5))
    for n in range(sth.HW_RUNS_READ):
        theirs = tshjr_other(args, n)
        other = await tshj_card(jb, theirs, _S.APPROVED, created=start + timedelta(seconds=n),
                                decided=start + timedelta(seconds=n))  # fmt: skip
        await tshjr_run(jb, theirs, other, now - timedelta(seconds=4 - n))  # after the approval
    loads = tshjr_count_loads(monkeypatch)
    time = TshjTime(at=now)
    assert await tshj_refused(jb, entry, time) == runner.NOT_YET
    assert sum(time.slept) == sth.HW_WAIT_SECONDS
    assert len(loads) == sth.HW_RUNS_READ == len(set(loads))


# ----------------------------------------------------------------------------- (e) unreadable
@pytest.mark.parametrize(
    ("own", "expected"),
    [(False, ("not_judged", "other_routine")), (True, ("not_judged", "routine_ended"))],
)
async def test_an_unreadable_candidate_that_becomes_readable_is_checked_to_be_the_tests(
    jb: TshjBench, own: bool, expected: tuple[str, str | None]
) -> None:
    start = utcnow() - timedelta(seconds=60)
    entry, started = await tshj_started(jb, at=start)
    args = started["next_args"]
    card = await tshj_card(
        jb, args, _S.APPROVED, created=start, decided=start + timedelta(seconds=1)
    )
    run_id = await tshj_file(jb, None, checkpoint=False)  # running, held by another process
    theirs = tshjr_other(args, 0)
    record = tshj_record(jb, args, card) if own else tshj_record(jb, theirs, uuid.uuid4())

    async def saved() -> None:
        await tshjr_fill(jb, run_id, record, "stopped" if own else "done")

    answer = await tshj_judge(jb, entry, TshjTime(hooks={1: saved}))
    assert tshj_reason(answer) == expected
    assert answer["run_id"] == (str(run_id) if own else None)


# ----------------------------------------------------------------------------- (f) no open read
@pytest.mark.parametrize("case", ["running", "filing"])
async def test_no_wait_of_the_judge_sleeps_inside_a_transaction(jb: TshjBench, case: str) -> None:
    now = utcnow()
    start = now - timedelta(seconds=60)
    entry, started = await tshj_started(jb, at=start)
    args = started["next_args"]
    decided = start + timedelta(seconds=1) if case == "running" else now - timedelta(seconds=5)
    card = await tshj_card(jb, args, _S.APPROVED, created=start, decided=decided)
    if case == "running":  # a Run another process holds, recently saved: polled
        await tshj_file(jb, tshj_record(jb, args, card))
    answer, held = await tshjr_idle(jb, entry, TshjTime(at=now))
    expected = sth.HW_STILL_FILING if case == "running" else runner.NOT_YET
    assert answer == expected and len(held) == sth.HW_WAIT_SECONDS / sth.HW_POLL_SECONDS
    assert not any(held)
