"""Guided runtime core (SOLUSDEV-326 P7-T6): one running operation walks a plan, one step at a time.

Vendor-free: it speaks only the BusHandle wire shapes (livebench/hardware/bus_ops.py). No database,
no cards, no agents; the caller (T8) supplies callbacks that park cards and write rows. Indices are
0-based. A press re-runs the step's check fresh and performs only the step's stored write. The
poll loop reads and never writes. Errors from a handle are told apart by shape (BusUncertain has
`may_have_changed`, BusRefused has `reason` and `words`) because the API never imports livebench.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, NoReturn, Protocol

from solus_api.hardware.guided_plan import GuidedPlan, GuidedStep, StepWrite

log = logging.getLogger(__name__)

POLL_S = 1.0
RANGE_POLL_S = 0.1
TIMER_S = 5.0
STEP_DEADLINE_S = 10.0
HARD_CAP_S = 3600.0
READINGS_KEEP_S = 1800.0
READINGS_MAX = 16
LIMP_LINE = "The arm is now limp: support it."
BUSY_WORDS = "Finish or stop your running guided steps first."
ROUTINE_MOVING_WORDS = "A routine is moving this arm: press Stop first. Nothing was written."
OVER_WORDS = "These guided steps are over (Solus restarted, or they ended). Nothing was written."
GONE_WORDS = "The adapter went away. Nothing more was written."
MISMATCH_WORDS = "That is not the current step, so the guided steps ended. Nothing was written."
UNKNOWN_FAILURE_WORDS = "The motors did not answer, so the guided steps ended."
WRITE_UNKNOWN_WORDS = "The write did not confirm in time and may have landed. It was not retried."
WROTE_THEN_ENDED_WORDS = "The step's write confirmed, then the guided steps ended."
_PRESS_BACKSTOP = timedelta(seconds=HARD_CAP_S + STEP_DEADLINE_S)  # a hung press ends after this


def routine_moving(device_ref: str) -> bool:
    """Is a motion routine running on this adapter? Every other bus user asks before it opens."""
    from solus_api.hardware.routines import ROUTINES  # lazy: routines imports this module

    return ROUTINES.running_on(device_ref)


class OperationOver(Exception):  # noqa: N818 - words are the message
    def __init__(self) -> None:
        super().__init__(OVER_WORDS)
        self.words = OVER_WORDS


class StartRefused(Exception):  # noqa: N818
    def __init__(self, words: str = BUSY_WORDS) -> None:
        super().__init__(words)
        self.words = words


class StepEnded(Exception):  # noqa: N818 - raised after the operation already ended
    def __init__(self, reason: str, words: str, *, wrote: bool = False) -> None:
        super().__init__(words)
        self.reason = reason
        self.words = words
        self.wrote = wrote  # the step's write confirmed before the operation ended


@dataclass(frozen=True)
class StepAdvanced:
    step: int


@dataclass(frozen=True)
class StepRepeat:
    line: str


@dataclass(frozen=True)
class StepDone:
    receipt: str


@dataclass(frozen=True)
class KeptReadings:
    """Calibration readings and where they came from: only that project's, that adapter's."""

    user_id: uuid.UUID | str
    project_id: uuid.UUID | str
    device_ref: str
    until: datetime
    at: datetime
    values: dict[str, Any]


class GuidedCallbacks(Protocol):
    async def park(self, op: GuidedOperation, index: int) -> tuple[str, datetime]: ...
    async def on_end(self, op: GuidedOperation, reason: str, detail: str | None) -> None: ...
    async def still_wanted(self, op: GuidedOperation) -> bool: ...


@dataclass
class GuidedOperation:
    plan: GuidedPlan
    handle: Any
    project_id: uuid.UUID | str
    user_id: uuid.UUID | str
    conversation_id: uuid.UUID | str
    device_ref: str
    callbacks: GuidedCallbacks
    approved_at: datetime
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    current: int = 0
    ended: str | None = None
    detail: str | None = None
    wrote_steps: int = 0  # steps whose write went through, for a Stop's words
    limp: bool = False  # a torque-off write was issued: the ended outcome says so
    robot_id: str | None = None  # the robot the adapter is bound to, when it is bound
    row: tuple[int, str, datetime] | None = None
    status: dict[str, Any] | None = None
    status_changes: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    poll_task: asyncio.Task[None] | None = None

    @property
    def step(self) -> GuidedStep:
        return self.plan.steps[self.current]


def _clock_now() -> datetime:
    return datetime.now(UTC)


def _error_shape(exc: BaseException) -> str:
    if hasattr(exc, "may_have_changed"):
        return "uncertain"
    if hasattr(exc, "reason") and hasattr(exc, "words"):
        return "refused"
    return "other"


def _end_reason(exc: BaseException) -> tuple[str, str]:
    reason = {"uncertain": "uncertain", "refused": "check_failed"}.get(
        _error_shape(exc), "mismatch"
    )
    return reason, getattr(exc, "words", UNKNOWN_FAILURE_WORDS)


class GuidedRegistry:
    # ponytail: one local API process holds operations in memory; ceiling = a multi-worker API.
    def __init__(self, clock: Callable[[], datetime] = _clock_now) -> None:
        self._clock = clock
        self._ops: dict[str, GuidedOperation] = {}
        self._readings: OrderedDict[str, KeptReadings] = OrderedDict()
        self._timer: asyncio.Task[None] | None = None

    # ---- lifecycle

    async def start(
        self,
        plan: GuidedPlan,
        handle: Any,
        *,
        project_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conversation_id: uuid.UUID | str,
        device_ref: str,
        callbacks: GuidedCallbacks,
        robot_id: str | None = None,
    ) -> GuidedOperation:
        if any(o.user_id == user_id or o.device_ref == device_ref for o in self._ops.values()):
            raise StartRefused
        if routine_moving(device_ref):
            raise StartRefused(ROUTINE_MOVING_WORDS)
        op = GuidedOperation(
            plan,
            handle,
            project_id,
            user_id,
            conversation_id,
            device_ref,
            callbacks,
            self._clock(),
            robot_id=robot_id,
        )
        self._ops[op.id] = op
        try:
            cid, expires = await callbacks.park(op, 0)
        except BaseException:
            await self.end(op.id, "mismatch", pressed=True)
            raise
        self.parked(op.id, 0, cid, expires)
        op.poll_task = asyncio.create_task(self._poll(op))
        if self._timer is None or self._timer.done():
            self._timer = asyncio.create_task(self._timer_loop())
        return op

    async def end(
        self, operation_id: str, reason: str, detail: str | None = None, *, pressed: bool = False
    ) -> None:
        """Idempotent. `pressed` = a press reports the end, so on_end stays quiet."""
        op = self._ops.pop(operation_id, None)
        if op is None:
            return
        op.ended = reason
        if op.limp:
            detail = f"{detail} {LIMP_LINE}" if detail else LIMP_LINE
        op.detail = detail
        if op.poll_task is not None and op.poll_task is not asyncio.current_task():
            op.poll_task.cancel()
        try:
            await asyncio.to_thread(op.handle.close)
        except Exception:
            log.exception("guided close failed", extra={"operation_id": op.id})
        if not pressed:
            try:
                await op.callbacks.on_end(op, reason, detail)
            except Exception:
                log.exception("guided on_end failed", extra={"operation_id": op.id})

    async def end_all(self, reason: str) -> None:
        await asyncio.gather(*(self.end(op_id, reason) for op_id in list(self._ops)))
        if self._timer is not None:
            self._timer.cancel()

    def parked(
        self, operation_id: str, step: int, confirmation_id: str, expires_at: datetime
    ) -> None:
        op = self._ops.get(operation_id)
        if op is not None:
            op.row = (step, confirmation_id, expires_at)

    # ---- the press

    async def advance(
        self, operation_id: str, step: int, *, user_id: uuid.UUID | str
    ) -> StepAdvanced | StepRepeat | StepDone:
        op = self._ops.get(operation_id)
        if op is None or op.user_id != user_id:
            raise OperationOver
        async with op.lock:
            self._alive(op)
            if step != op.current:
                await self._finish(op, "mismatch", MISMATCH_WORDS)
            spec = op.step
            sole: int | None = None
            if spec.check is not None:
                res = await self._call(op, op.handle.check, spec.check.name, spec.check.params)
                self._alive(op)
                if not res["ok"]:
                    if spec.write is None:  # a recording step repeats; only a writing step ends
                        return StepRepeat(res["line"])
                    await self._finish(op, "check_failed", res["line"])
                if spec.check.name == "exactly_one_responder":  # this press's answer, not a poll's
                    sole = res["responders"][0]["id"]
            if spec.record is not None:
                ids = [m[1] for m in op.plan.motors]
                await self._call(op, op.handle.record, spec.record, ids)
                self._alive(op)
            if spec.write is not None:
                await self._write(op, spec.write, sole)
                if op.ended is not None:  # ended while the write was in flight: it confirmed
                    said = f"{WROTE_THEN_ENDED_WORDS} {op.detail or ''}".rstrip()
                    raise StepEnded(op.ended, said, wrote=True)
                op.wrote_steps += 1
            return await self._next(op)

    async def _next(self, op: GuidedOperation) -> StepAdvanced | StepDone:
        if op.current == len(op.plan.steps) - 1:
            if op.plan.calibrates:
                values = await self._call(op, op.handle.calibration)
                self._keep_readings(op, values)
            await self.end(op.id, "done", op.plan.receipt, pressed=True)
            return StepDone(op.plan.receipt)
        op.current += 1
        op.status = None
        try:
            cid, expires = await op.callbacks.park(op, op.current)
        except BaseException:
            await self.end(op.id, "mismatch", pressed=True)
            raise
        if op.ended is not None:  # the poll ended the operation while the row was being parked
            op.row = (op.current, cid, expires)
            await self._expire_row(op)
            raise OperationOver
        self.parked(op.id, op.current, cid, expires)
        return StepAdvanced(op.current)

    async def _expire_row(self, op: GuidedOperation) -> None:
        try:
            await op.callbacks.on_end(op, op.ended or "mismatch", op.detail)
        except Exception:
            log.exception("guided on_end failed", extra={"operation_id": op.id})

    def _alive(self, op: GuidedOperation) -> None:
        if op.ended is not None:
            raise OperationOver

    async def _finish(self, op: GuidedOperation, reason: str, words: str) -> NoReturn:
        other = op.ended is not None  # ended by someone else first: this press's words lead
        await self.end(op.id, reason, words, pressed=True)
        said = f"{words} {op.detail or ''}".rstrip() if other else op.detail or words
        raise StepEnded(reason, said)

    async def _call(self, op: GuidedOperation, fn: Callable[..., Any], *args: Any) -> Any:
        try:
            return await asyncio.to_thread(fn, *args)
        except Exception as exc:  # shape-matched, see module doc
            reason, words = _end_reason(exc)
            await self._finish(op, reason, words)

    async def _write(self, op: GuidedOperation, write: StepWrite, sole: int | None) -> None:
        if write.field == "torque_enable":
            op.limp = True  # before the frame goes out: even an uncertain write may have landed
        task = asyncio.ensure_future(self._do_writes(op, write, sole))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())  # never "unretrieved"
        try:
            await asyncio.wait_for(asyncio.shield(task), STEP_DEADLINE_S)
        except TimeoutError:
            await self._finish(op, "uncertain", WRITE_UNKNOWN_WORDS)
        except asyncio.CancelledError:  # the press was cancelled mid-write: it may have landed
            ending = asyncio.shield(self.end(op.id, "uncertain", WRITE_UNKNOWN_WORDS))
            await asyncio.wait([ending], timeout=STEP_DEADLINE_S)  # bounded; never raises
            raise
        except Exception as exc:
            reason, words = _end_reason(exc)
            await self._finish(op, reason, words)

    async def _do_writes(self, op: GuidedOperation, write: StepWrite, sole: int | None) -> None:
        targets = [sole] if write.targets == "sole" else list(write.targets)
        for target in targets:
            await asyncio.to_thread(op.handle.write, target, write.field, write.value)

    # ---- readings and status

    def _keep_readings(self, op: GuidedOperation, values: dict[str, Any]) -> None:
        now = self._clock()
        until = now + timedelta(seconds=READINGS_KEEP_S)
        self._readings[op.id] = KeptReadings(
            op.user_id, op.project_id, op.device_ref, until, now, values
        )
        while len(self._readings) > READINGS_MAX:
            self._readings.popitem(last=False)

    def readings(self, operation_id: str, user_id: uuid.UUID | str) -> KeptReadings | None:
        kept = self._readings.get(operation_id)
        if kept is None or kept.user_id != user_id:
            return None
        if kept.until <= self._clock():
            del self._readings[operation_id]
            return None
        return kept

    def discard(self, operation_id: str) -> None:
        """Readings are good for one save."""
        self._readings.pop(operation_id, None)

    def status(self, operation_id: str, step: int) -> dict[str, Any] | None:
        op = self._ops.get(operation_id)
        if op is None or op.current != step or op.status is None:
            return None
        return dict(op.status)

    # ---- poll and timer

    async def poll_once(self, op: GuidedOperation) -> None:
        """Read the current step's check and keep its line when it changed. Never writes."""
        check, step = op.step.check, op.current
        if check is None or op.ended is not None:
            return
        try:
            res = await asyncio.to_thread(op.handle.check, check.name, check.params)
        except Exception:
            log.warning(
                "guided poll lost the adapter", extra={"operation_id": op.id}, exc_info=True
            )
            if op.lock.locked():  # a press is in flight: it reports the end, with its own words
                return
            await self.end(op.id, "mismatch", GONE_WORDS)
            return
        new = {"line": res["line"], "ok": res["ok"], "done": res["done"], "total": res["total"]}
        if op.ended is None and op.current == step and new != op.status:
            op.status = new
            op.status_changes += 1

    async def _poll(self, op: GuidedOperation) -> None:
        while op.ended is None:
            check = op.step.check
            await self.poll_once(op)
            await asyncio.sleep(RANGE_POLL_S if check and check.name == "joint_moved" else POLL_S)

    async def sweep(self) -> None:
        now = self._clock()
        for op in list(self._ops.values()):
            if op.lock.locked() and now < op.approved_at + _PRESS_BACKSTOP:
                continue  # a press is in flight: it reports its own end, as `poll_once` leaves it
            row = op.row
            late = row is not None and row[0] == op.current and now >= row[2]
            if late or now >= op.approved_at + timedelta(seconds=HARD_CAP_S):
                await self.end(op.id, "timeout")
            elif not await op.callbacks.still_wanted(op):
                await self.end(op.id, "conversation_deleted")

    async def _timer_loop(self) -> None:
        while self._ops:
            await asyncio.sleep(TIMER_S)
            try:
                await self.sweep()
            except Exception:
                log.exception("guided timer sweep failed")


OPERATIONS = GuidedRegistry()
