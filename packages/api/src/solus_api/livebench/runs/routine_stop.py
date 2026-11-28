"""SOLUSDEV-330 M2-01 (amendment H1): stopping a Run first stops the hardware routine that filed
it, in one place: `run_recording_service.stop_recording` calls this before it reads the Run, for
every stop that is not the routine's own end (the Stop route, SOL's `bench.record` stop and
`bench.stop_session`, a lost run's close). So the last seconds of motion are recorded and the
routine's `end_reason` is written by its own end (`service.stop_run`).

The registry's `stop` halts the motion, joins its runner (`routines.JOIN_S`) and awaits the
routine's `on_end`, which files the Run on another database connection: a caller holds neither
the project's row lock nor the Run record's when it calls this.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from sqlalchemy import or_, select

from solus_api.livebench.runs.store import RUN_KIND
from solus_api.models import GraphEntity

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from solus_api.hardware.routines import RoutineRegistry
    from solus_api.livebench.runs.capture import RunCaptureManager

logger = logging.getLogger(__name__)

_FAILED: Final = "stopping a run's routine failed run=%s"
_PAST_WAIT: Final = "a run's routine stop still running past the wait run=%s"
#: Y2: the registry stops under way, by Run. A stop a cancelled caller left is not collected,
#: and the next stopper of that Run waits for it: the registry no longer lists its routine.
_ENDING: Final[dict[str, set[asyncio.Future[Any]]]] = {}
#: How long a stopper (or the shutdown) waits for a stop still in flight: the registry's join
#: (`routines.JOIN_S`, 2 s) plus the routine's own end (its running row, its outcome turn and the
#: Run's filing, all database work), with room. Past it the stopper goes on, as before Y2.
IN_FLIGHT_WAIT_S: Final = 10.0
#: (project, session) of the closes under way: of concurrent closes one ends the session and
#: emits; the others wait for it (its routine stop first, M2-03b) at most `FIRST_STOP_WAIT_S`.
_STOPPING: Final[dict[tuple[UUID, UUID], asyncio.Future[None]]] = {}
FIRST_STOP_WAIT_S: Final = 30.0  # past the routine's own join (`routines.JOIN_S`) and its filing


@asynccontextmanager
async def close_claim(
    db: AsyncSession, key: tuple[UUID, UUID], ended: Callable[[], bool]
) -> AsyncIterator[bool]:
    """Whether this close ends the session `key`: it then holds the claim until the block exits.
    A waiter commits its read-only transaction (no connection held while it waits), waits for
    the claim's holder (bounded), then decides again as a first close does (Y1b): a first close
    cancelled before it ended the session leaves the ending, and the one event, to a waiter."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + FIRST_STOP_WAIT_S
    while (first := _STOPPING.get(key)) is not None and (left := deadline - loop.time()) > 0:
        await db.commit()  # nothing was written; `expire_on_commit=False` keeps what was read
        await asyncio.wait({first}, timeout=left)
    ends = not ended() and key not in _STOPPING  # from this check to the claim, no await
    if ends:
        _STOPPING[key] = loop.create_future()
    try:
        yield ends
    finally:
        if ends:
            _STOPPING.pop(key).set_result(None)


async def stop_routines_of(run_id: UUID, project_id: UUID) -> int:
    """Stop, as `stopped`, every routine of `project_id` that filed `run_id`; how many stopped.
    A registry that fails is logged in fixed words and never stops the Run's own stop."""
    # imported here: the registry's module is onboarding's, and no import cycle is opened
    from solus_api.hardware.routines import ROUTINES

    run, project = str(run_id), str(project_id)
    # Y5: one bound for both waits of this call, and a Run's late line said once
    until, said = asyncio.get_running_loop().time() + IN_FLIGHT_WAIT_S, set[str]()
    # Y2/Y3: a stop of this Run still in flight, whoever started it, ends first (its reason files)
    await _settled(_in_flight(run, project), until, said)
    try:
        ops = ROUTINES.by_run(run, project)
    except Exception:
        logger.exception(_FAILED, run_id)
        return 0
    stopped = 0
    for op in ops:
        # Y1: shielded. The registry pops the routine before it joins and runs `on_end`, so a
        # cancelled caller (a tool timeout, a cancelled close) lets that stop finish as its own
        # task (kept in `_ENDING` until done) and is itself cancelled: not counted as stopped.
        ending = _held(run, asyncio.ensure_future(_stop_one(ROUTINES, op.id, run, project)))
        try:
            stopped += await asyncio.shield(ending)
        except Exception:
            logger.exception(_FAILED, run_id)
    # Y4: another origin's stop whose task ran before this module's (it popped the routine first)
    # is in flight until its end is over, so its reason files first
    await _settled(_in_flight(run, project), until, said)
    if stopped:
        logger.info("routines stopped with their run run=%s count=%s", run_id, stopped)
    return stopped


async def _stop_one(registry: RoutineRegistry, op_id: str, run: str, project: str) -> bool:
    """Stop `op_id` as `stopped`; whether this call took it (Y4): still listed when this task
    runs, its stop pops it (or cancels its reservation) before its first await. Else another
    origin's stop won and this one finds nothing: not counted."""
    took = any(op.id == op_id for op in registry.by_run(run, project))
    await registry.stop(op_id, "stopped")
    return took


def _held(run: str, ending: asyncio.Future[bool]) -> asyncio.Future[bool]:
    """Keep `ending` under its Run until it is done."""
    _ENDING.setdefault(run, set()).add(ending)

    def done(_: asyncio.Future[bool]) -> None:
        held = _ENDING.get(run, set())
        held.discard(ending)
        if not held:
            _ENDING.pop(run, None)

    ending.add_done_callback(done)
    return ending


def _in_flight(
    run: str | None = None, project: str | None = None
) -> dict[asyncio.Future[Any], str]:
    """The routine stops in flight, each with its Run (all, or one Run of one project): this
    module's (`_ENDING`) and the registry's, whoever started them (Y3: a finding, the card's
    Stop, the timeout sweep, the routine's own end)."""
    from solus_api.hardware.routines import ROUTINES

    pending = {e: r for r, held in _ENDING.items() if run in (None, r) for e in held}
    return pending | ROUTINES.ending(run, project)


async def _settled(
    pending: dict[asyncio.Future[Any], str],
    until: float | None = None,
    said: set[str] | None = None,
) -> None:
    """Wait for `pending` until the loop time `until` (default `IN_FLIGHT_WAIT_S` from now), never
    cancelling them (a cancelled waiter is cancelled; they run on); past it, each late one's Run
    not yet in `said` is named in fixed words and added to it."""
    if not pending:
        return
    now, said = asyncio.get_running_loop().time(), set() if said is None else said
    left = max(0.0, (now + IN_FLIGHT_WAIT_S if until is None else until) - now)
    _, late = await asyncio.wait(set(pending), timeout=left)
    for run in sorted({pending[ending] for ending in late} - said):
        said.add(run)
        logger.warning(_PAST_WAIT, run)


async def drain_routine_stops() -> None:
    """At the API's shutdown, before the hardware connections close: the routine stops still in
    flight, whoever started them, end (each files its Run with its reason), at most
    `IN_FLIGHT_WAIT_S` in all."""
    await _settled(_in_flight())


async def _runs_recording(db: AsyncSession, project_id: UUID, session_id: UUID) -> list[UUID]:
    """The project's Run records still `running` that name `session_id` (no lock taken)."""
    summary, named = GraphEntity.attrs["summary"], str(session_id)
    found = await db.scalars(
        select(GraphEntity.id).where(
            GraphEntity.project_id == project_id,
            GraphEntity.kind == RUN_KIND,
            GraphEntity.origin == "system",
            GraphEntity.deleted_at.is_(None),
            summary["status"].astext == "running",
            or_(summary["session_id"].astext == named, summary["session_ids"].contains([named])),
        )
    )
    return list(found)


async def stop_session_routines(
    captures: RunCaptureManager | None,
    project_id: UUID,
    session_id: UUID,
    db: AsyncSession | None = None,
) -> int:
    """M2-03 (H1b): a session's close stops, as `stopped`, the routines of the running Run that
    records `session_id` (one at most: a recorded session refuses a second), as stopping that Run
    would; how many stopped. Called by `close_bench_session` before the session ends, with no
    lock held; never raises. The registry keeps it to `project_id`'s routines.

    Y1 (finding 2): a Run whose capture left the manager (a failed checkpoint) while its routine
    moves is found, given `db`, by one read of the project's running Runs naming the session, in
    a savepoint so a failed read (logged in fixed words, answers 0) leaves the close's own work."""
    # imported here, as the registry is above: no import cycle is opened
    from solus_api.livebench.bench_subjects import recording_of

    recording = recording_of(captures, session_id)
    if recording is not None:
        return await stop_routines_of(recording.run_id, project_id)
    if db is None:
        return 0
    try:
        async with db.begin_nested():
            run_ids = await _runs_recording(db, project_id, session_id)
    except Exception:
        logger.exception("reading a session's running run failed session=%s", session_id)
        return 0
    return sum([await stop_routines_of(run_id, project_id) for run_id in run_ids])
