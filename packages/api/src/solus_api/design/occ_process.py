"""The local OpenCascade work in a worker process (SOLUSDEV-331 live finding).

Reading and building a large Part Studio export (the SO-101 gripper studio: 103 parts) holds the
GIL for tens of seconds. In a thread that froze the API's event loop: every other request, every
tenant's, waited, and the health check failed. Here each job runs in its own spawn-started
process instead, so the loop stays responsive. A hung build times out (`OccWorkerError
("timeout")`) and a crashed worker (an OCC segfault on a hostile export) is `"crashed"`; either
way only that job's process is stopped. `max_workers` bounds how much CPU this API process gives
to previews at once.

Only plain, picklable values cross the boundary: STEP text and the validated plan in; part
descriptions, or `LocalBuild`'s fields as dicts, out (rebuilt as immutable mappings here).
`StepError` and `DesignOpFailedError` cross intact for the callers' existing refusal mapping.
"""

from __future__ import annotations

import asyncio
import logging
import multiprocessing
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any, Final, TypeVar, cast

from solus_contracts.design.models import DesignPlan

from solus_api.design.types import LocalBuild

logger = logging.getLogger(__name__)

MAX_WORKERS: Final = 2
TIMEOUT_SECONDS: Final = 120.0

T = TypeVar("T")


class OccWorkerError(RuntimeError):
    """The worker did not answer: `timeout` or `crashed`. A fixed code, never content."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _child(conn: Any, fn: Callable[..., Any], args: tuple[Any, ...]) -> None:
    """Worker body: run `fn`, send `(True, result)` or `(False, exception)` and exit."""
    try:
        reply: tuple[bool, Any] = (True, fn(*args))
    except BaseException as error:  # noqa: BLE001 — every failure crosses back as a value
        reply = (False, error)
    try:
        conn.send(reply)
    except Exception:  # noqa: BLE001 — an unpicklable result or error is a fixed code
        conn.send((False, OccWorkerError("unpicklable")))
    finally:
        conn.close()


def _receive(conn: Any) -> tuple[bool, Any]:
    try:
        reply: tuple[bool, Any] = conn.recv()
    except (EOFError, OSError):
        return (False, OccWorkerError("crashed"))
    return reply


class OccPool:
    """One spawn-started process per job, at most `max_workers` at once.

    Each job is isolated (security review of c80172cd): its timeout starts when its own process
    starts, not while it waits for a slot, and a timeout or crash kills only that process, so
    one caller's hostile export can never cancel another caller's preview."""

    def __init__(
        self, *, max_workers: int = MAX_WORKERS, timeout_seconds: float = TIMEOUT_SECONDS
    ) -> None:
        self._max_workers = max_workers
        self._timeout = timeout_seconds
        self._slots: dict[asyncio.AbstractEventLoop, asyncio.Semaphore] = {}
        self._live: set[Any] = set()

    def _slot(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if loop not in self._slots:
            self._slots = {loop: asyncio.Semaphore(self._max_workers)}
        return self._slots[loop]

    async def run(self, fn: Callable[..., T], *args: Any) -> T:
        async with self._slot():
            ok, value = await self._run_one(fn, args)
        if not ok:
            raise value
        return cast(T, value)

    async def _run_one(self, fn: Callable[..., Any], args: tuple[Any, ...]) -> tuple[bool, Any]:
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(target=_child, args=(sender, fn, args), daemon=True)
        process.start()
        sender.close()
        self._live.add(process)
        try:
            reply = await asyncio.wait_for(asyncio.to_thread(_receive, receiver), self._timeout)
        except TimeoutError:
            logger.warning("local CAD preview timed out; its worker was stopped")
            return (False, OccWorkerError("timeout"))
        finally:
            process.kill()
            await asyncio.to_thread(process.join, 5)
            self._live.discard(process)
            receiver.close()
        if not reply[0] and isinstance(reply[1], OccWorkerError):
            logger.warning("local CAD preview worker stopped: %s", reply[1].code)
        return reply

    def reset(self) -> None:
        """Stop every live worker now (shutdown and tests)."""
        for process in list(self._live):
            process.kill()
        self._live.clear()


OCC: Final = OccPool()


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return type(value)(_plain(item) for item in value)
    return value


def _describe(step_text: str) -> list[dict[str, Any]]:
    from solus_api.design.occ_inspect import inspect_parts

    return inspect_parts(step_text)


def _build(plan: DesignPlan, studio: str, assembly: str | None) -> dict[str, Any]:
    from solus_api.design.occ_build import build_local

    local = build_local(plan, studio, assembly)
    return {
        "metrics": _plain(local.metrics),
        "warnings": local.warnings,
        "anchors": dict(local.anchors),
        "frames": dict(local.frames),
        "mate_moves": local.mate_moves,
    }


async def describe_in_process(step_text: str, *, pool: OccPool = OCC) -> list[dict[str, Any]]:
    """`occ_inspect.inspect_parts` in a worker process."""
    return await pool.run(_describe, step_text)


async def build_local_in_process(
    plan: DesignPlan, studio: str, assembly: str | None, *, pool: OccPool = OCC
) -> LocalBuild:
    """`occ_build.build_local` in a worker process, rebuilt as an immutable `LocalBuild`."""
    fields = await pool.run(_build, plan, studio, assembly)
    return LocalBuild(
        metrics=MappingProxyType(fields["metrics"]),
        warnings=tuple(fields["warnings"]),
        anchors=MappingProxyType(fields["anchors"]),
        frames=MappingProxyType(fields["frames"]),
        mate_moves=tuple(fields["mate_moves"]),
    )


__all__ = [
    "OCC",
    "OccPool",
    "OccWorkerError",
    "build_local_in_process",
    "describe_in_process",
]
