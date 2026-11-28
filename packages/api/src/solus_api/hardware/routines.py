"""Routine registry core (SOLUSDEV-326 P8-T6): one running motion per person and per adapter.

Mirrors guided.py. Vendor-free and database-free: it holds a `RunningMotion` (a thread-backed
driver loop started through the `local` facade) and calls back for everything with a side effect
(park the running row, settle it, ask whether the conversation lives, ask whether findings are
severe, count a project's active runs). The API never imports livebench, so nothing here does.

A motion ends itself (state "ended" with a reason: done, stream_gap, tracking, uncertain,
prepare_failed, session_ended, or stopped) or the registry ends it (stopped, finding, timeout,
restart, conversation_deleted). Either way `on_end` runs exactly once.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from solus_api.hardware import guided

log = logging.getLogger(__name__)

POLL_S = 0.1
TIMER_S = 1.0
GRACE_S = 10.0  # past duration_s + this, the registry ends the routine itself
JOIN_S = 2.0
MAX_ACTIVE_RUNS = 4
END_REASONS = frozenset(
    {
        "done", "stopped", "finding", "stream_gap", "tracking", "uncertain", "prepare_failed",
        "session_ended", "timeout", "restart", "conversation_deleted", "start_drift", "slow_link",
    }
)  # fmt: skip
#: What a Run manifest's `routine.end_reason` may say: an end reason, or a start that never moved.
MANIFEST_END_REASONS = END_REASONS | {"not_started"}
PERSON_BUSY_WORDS = "You already have a routine running. Stop it first."
ADAPTER_BUSY_WORDS = "A routine is already running on this adapter. Stop it first."
RUNS_FULL_WORDS = "Four runs are already active. Stop one first."
BUS_BUSY_WORDS = "The adapter is busy with another write: try again in a moment."
STOPPED_WORDS = "The routine was stopped before it started."


class RoutineRefused(Exception):  # noqa: N818 - words are the message
    def __init__(self, words: str) -> None:
        super().__init__(words)
        self.words = words


class RunningMotion(Protocol):
    """A started motion (blocking methods; the registry calls them off-loop).

    `status()` returns a mapping shaped like livebench.hardware.motion.MotionStatusWire: the keys
    used are `state` ("preparing" | "moving" | "holding" | "ended"), `reason` (set once ended),
    `elapsed_s`, `total_s`. `stop` is idempotent and thread-safe; `join` waits for the thread,
    including its hold.
    """

    def status(self) -> Mapping[str, Any]: ...
    def stop(self, reason: str) -> None: ...
    def join(self, timeout: float | None = None) -> None: ...


class RoutineCallbacks(Protocol):
    async def park(self, op: RoutineOperation) -> tuple[str, datetime]:
        """Park the running row; returns (confirmation id, expires_at)."""
        ...

    async def on_end(self, op: RoutineOperation, reason: str, detail: str | None) -> None: ...
    async def still_wanted(self, op: RoutineOperation) -> bool: ...
    async def is_severe(self, op: RoutineOperation, ids: Collection[Any]) -> bool:
        """Is any of these findings a warning or worse (the caller's DB lookup)."""
        ...

    async def active_runs(self, project_id: uuid.UUID | str, run_id: str) -> int:
        """Active runs in the project, not counting `run_id` (the routine's own, started first)."""
        ...


@dataclass
class RoutineOperation:
    handle: RunningMotion | None
    plan: Mapping[str, Any]
    project_id: uuid.UUID | str
    user_id: uuid.UUID | str
    conversation_id: uuid.UUID | str
    robot_id: uuid.UUID | str
    device_ref: str
    run_id: str
    callbacks: RoutineCallbacks
    started_at: datetime
    duration_s: float
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    row: tuple[str, datetime] | None = None  # (confirmation id, expires_at)
    ended: str | None = None
    cancelled: bool = False  # stopped while only reserved: attach must not park or move
    detail: str | None = None
    status: dict[str, Any] | None = None
    poll_task: asyncio.Task[None] | None = None


def _status_wire(raw: Mapping[str, Any]) -> dict[str, Any]:
    elapsed, total = float(raw["elapsed_s"]), float(raw["total_s"])
    return {
        "line": f"Moving: {elapsed:.1f} s of {total:.1f} s",
        "ok": raw["state"] == "ended",
        "done": round(elapsed * 10),
        "total": round(total * 10),
    }


class RoutineRegistry:
    # ponytail: one local API process holds routines in memory; ceiling = a multi-worker API.
    def __init__(self, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or (lambda: datetime.now(UTC))
        self._ops: dict[str, RoutineOperation] = {}
        self._reserved: dict[str, RoutineOperation] = {}
        self._bus_holds: dict[str, int] = {}
        self._project_locks: dict[str, asyncio.Lock] = {}
        self._timer: asyncio.Task[None] | None = None
        self._ending: dict[str, tuple[RoutineOperation, asyncio.Future[None]]] = {}

    # ---- lookup

    def ending(
        self, run_id: str | None = None, project_id: str | None = None
    ) -> dict[asyncio.Future[None], str]:
        """The stops in flight (popped, joining or in `on_end`), each with its Run: all, or one
        Run of one project. A future resolves when its stop is over, however it ended."""
        return {
            done: op.run_id
            for op, done in self._ending.values()
            if run_id is None or (op.run_id == run_id and str(op.project_id) == project_id)
        }

    def get(self, operation_id: str) -> RoutineOperation | None:
        return self._ops.get(operation_id)

    def by_confirmation(self, confirmation_id: str) -> RoutineOperation | None:
        return next((o for o in self._ops.values() if o.row and o.row[0] == confirmation_id), None)

    def running_on(self, device_ref: str) -> bool:
        """A routine is moving (or about to move) this adapter: other bus users refuse."""
        ops = (*self._ops.values(), *self._reserved.values())
        return any(o.device_ref == device_ref for o in ops)

    def by_run(self, run_id: str, project_id: str) -> list[RoutineOperation]:
        """The project's routines that filed this Run (a Run's own Stop stops them)."""
        ops = (*self._ops.values(), *self._reserved.values())
        return [o for o in ops if o.run_id == run_id and str(o.project_id) == project_id]

    def hold_bus(self, device_ref: str) -> Callable[[], None]:
        """Take the adapter for a non-routine bus user, synchronously (before its first await).

        Refused while a routine runs or is reserved; while held, `reserve` refuses. Returns an
        idempotent release: call it in a `finally`.
        """
        if self.running_on(device_ref):
            raise RoutineRefused(guided.ROUTINE_MOVING_WORDS)
        self._bus_holds[device_ref] = self._bus_holds.get(device_ref, 0) + 1
        released = False

        def release() -> None:
            nonlocal released
            if released:
                return
            released = True
            if self._bus_holds[device_ref] <= 1:
                del self._bus_holds[device_ref]
            else:
                self._bus_holds[device_ref] -= 1

        return release

    def status(self, operation_id: str) -> dict[str, Any] | None:
        op = self._ops.get(operation_id)
        return None if op is None or op.status is None else dict(op.status)

    # ---- lifecycle

    async def reserve(
        self,
        plan: Mapping[str, Any],
        *,
        project_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conversation_id: uuid.UUID | str,
        robot_id: uuid.UUID | str,
        device_ref: str,
        run_id: str,
        callbacks: RoutineCallbacks,
    ) -> RoutineOperation:
        """Admit a routine BEFORE anything moves: every refusal is raised here and writes nothing.

        The reservation blocks the person and the adapter until `attach` or `release`.
        """
        op = RoutineOperation(
            None, plan, project_id, user_id, conversation_id, robot_id, device_ref, run_id,
            callbacks, self._clock(), float(plan["duration_s"]),
        )  # fmt: skip
        async with self._project_locks.setdefault(str(project_id), asyncio.Lock()):
            if await callbacks.active_runs(project_id, run_id) >= MAX_ACTIVE_RUNS:
                raise RoutineRefused(RUNS_FULL_WORDS)
            self._admit(op)  # sync from check to insert: no race across projects
            self._reserved[op.id] = op
        return op

    async def start(
        self, handle: RunningMotion, plan: Mapping[str, Any], **kw: Any
    ) -> RoutineOperation:
        """Reserve then attach an already-started motion (for callers that start it themselves)."""
        return await self.attach(await self.reserve(plan, **kw), handle)

    def release(self, op: RoutineOperation) -> None:
        """Drop a reservation whose motion never started (idempotent)."""
        self._reserved.pop(op.id, None)

    async def attach(self, op: RoutineOperation, handle: RunningMotion) -> RoutineOperation:
        """Register the started motion on its reservation. On failure the motion is stopped."""
        op.handle = handle
        if op.cancelled:  # a Run Stop landed in the reservation window
            self.release(op)
            self._halt(handle, "stopped")
            await asyncio.to_thread(self._join, handle)
            raise RoutineRefused(STOPPED_WORDS)
        try:
            op.row = await op.callbacks.park(op)
        except BaseException:
            self.release(op)
            self._halt(handle, "stopped")
            await asyncio.to_thread(self._join, handle)
            raise
        self._ops[op.id] = op
        self._reserved.pop(op.id, None)
        if op.cancelled:  # a Stop landed while the card parked: stopped as any stop is
            await self.stop(op.id, "stopped")  # type: ignore[unreachable]  # set during `park`
            raise RoutineRefused(STOPPED_WORDS)
        op.status = _status_wire({"elapsed_s": 0.0, "total_s": op.duration_s, "state": "preparing"})
        op.poll_task = asyncio.create_task(self._poll(op))
        if self._timer is None or self._timer.done():
            self._timer = asyncio.create_task(self._timer_loop())
        return op

    def _admit(self, op: RoutineOperation) -> None:
        if self._bus_holds.get(op.device_ref):
            raise RoutineRefused(BUS_BUSY_WORDS)
        held = [*self._ops.values(), *self._reserved.values()]
        if any(o.user_id == op.user_id for o in held):
            raise RoutineRefused(PERSON_BUSY_WORDS)
        if any(o.device_ref == op.device_ref for o in held):
            raise RoutineRefused(ADAPTER_BUSY_WORDS)
        # ponytail: guided has no public holder lookup yet; read its table like P7's router does
        if any(o.device_ref == op.device_ref for o in guided.OPERATIONS._ops.values()):  # noqa: SLF001
            raise RoutineRefused(guided.BUSY_WORDS)

    @staticmethod
    def _halt(handle: RunningMotion, reason: str) -> None:
        """Stop on the loop (a flag under a lock): Stop latency never waits on a thread pool."""
        try:
            handle.stop(reason)
        except Exception:
            log.exception("routine handle stop failed", extra={"reason": reason})

    @staticmethod
    def _join(handle: RunningMotion) -> None:
        try:
            handle.join(JOIN_S)
        except Exception:
            log.exception("routine handle join failed")

    async def stop(self, operation_id: str, reason: str, detail: str | None = None) -> None:
        """Idempotent: the first caller ends it, stops and joins the motion, then on_end once."""
        op = self._ops.pop(operation_id, None)
        if op is None:
            if (reserved := self._reserved.get(operation_id)) is not None:
                reserved.cancelled = (
                    True  # stays reserved until its start returns and attach ends it
                )
                if reserved.handle is not None:  # Y6: parking; halt now, attach joins and ends
                    self._halt(reserved.handle, reason)
            return
        self._ending[op.id] = (op, asyncio.get_running_loop().create_future())
        try:
            op.ended, op.detail = reason, detail
            if op.poll_task is not None and op.poll_task is not asyncio.current_task():
                op.poll_task.cancel()
            if op.handle is not None:
                self._halt(op.handle, reason)
                await asyncio.to_thread(self._join, op.handle)
            try:
                await op.callbacks.on_end(op, reason, detail)
            except Exception:
                log.exception("routine on_end failed", extra={"operation_id": op.id})
        finally:
            if not (done := self._ending.pop(op.id)[1]).done():  # a waiter may have cancelled it
                done.set_result(None)

    async def end_all(self, reason: str) -> None:
        await asyncio.gather(*(self.stop(op_id, reason) for op_id in list(self._ops)))
        if self._timer is not None:
            self._timer.cancel()

    async def on_raised(
        self, project_id: uuid.UUID | str, robot_id: uuid.UUID | str, ids: Collection[Any]
    ) -> None:
        """Findings fan-out listener: a warning or worse on the routine's robot stops it."""
        if not ids:
            return
        for op in [o for o in self._ops.values() if o.project_id == project_id]:
            if op.robot_id == robot_id and await op.callbacks.is_severe(op, ids):
                await self.stop(op.id, "finding")

    # ---- poll and timer

    async def poll_once(self, op: RoutineOperation) -> None:
        try:
            assert op.handle is not None  # polled ops are attached  # noqa: S101
            raw = await asyncio.to_thread(op.handle.status)
            wire = _status_wire(raw)
        except Exception:
            log.warning(
                "routine poll lost the motion", extra={"operation_id": op.id}, exc_info=True
            )
            await self.stop(op.id, "session_ended")
            return
        if op.ended is not None:
            return
        op.status = wire
        if raw["state"] == "ended":
            await self.stop(op.id, raw.get("reason") or "session_ended")

    async def _poll(self, op: RoutineOperation) -> None:
        while op.ended is None:
            await self.poll_once(op)
            await asyncio.sleep(POLL_S)

    async def sweep(self) -> None:
        now = self._clock()
        for op in list(self._ops.values()):
            try:
                if now >= op.started_at + timedelta(seconds=op.duration_s + GRACE_S):
                    await self.stop(op.id, "timeout")
                elif not await op.callbacks.still_wanted(op):
                    await self.stop(op.id, "conversation_deleted")
            except Exception:
                log.exception("routine sweep failed for one op", extra={"operation_id": op.id})

    async def _timer_loop(self) -> None:
        while self._ops:
            await asyncio.sleep(TIMER_S)
            try:
                await self.sweep()
            except Exception:
                log.exception("routine timer sweep failed")


ROUTINES = RoutineRegistry()
