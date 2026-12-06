"""The local OpenCascade work in a worker process (SOLUSDEV-331 live finding).

Reading and building a large Part Studio export (the SO-101 gripper studio: 103 parts) holds the
GIL for tens of seconds. In a thread that froze the API's event loop: every other request, every
tenant's, waited, and the health check failed. Here it runs in a small spawn-started process
pool instead, so the loop stays responsive. A hung build times out (`OccWorkerError("timeout")`)
and a crashed worker (an OCC segfault on a hostile export) is replaced (`"crashed"`); both reset
the pool. `max_workers` also bounds how much CPU this API process gives to previews at once.

Only plain, picklable values cross the boundary: STEP text and the validated plan in; part
descriptions, or `LocalBuild`'s fields as dicts, out (rebuilt as immutable mappings here).
`StepError` and `DesignOpFailedError` cross intact for the callers' existing refusal mapping.
"""

from __future__ import annotations

import asyncio
import logging
import multiprocessing
from collections.abc import Callable, Mapping
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from types import MappingProxyType
from typing import Any, Final, TypeVar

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


class OccPool:
    """A lazily started spawn process pool with a per-call timeout and crash recovery."""

    def __init__(
        self, *, max_workers: int = MAX_WORKERS, timeout_seconds: float = TIMEOUT_SECONDS
    ) -> None:
        self._max_workers = max_workers
        self._timeout = timeout_seconds
        self._pool: ProcessPoolExecutor | None = None

    def _executor(self) -> ProcessPoolExecutor:
        if self._pool is None:
            self._pool = ProcessPoolExecutor(
                max_workers=self._max_workers, mp_context=multiprocessing.get_context("spawn")
            )
        return self._pool

    async def run(self, fn: Callable[..., T], *args: Any) -> T:
        future = asyncio.get_running_loop().run_in_executor(self._executor(), fn, *args)
        try:
            return await asyncio.wait_for(future, self._timeout)
        except TimeoutError:
            logger.warning("local CAD preview timed out; worker pool reset")
            self.reset()
            raise OccWorkerError("timeout") from None
        except BrokenProcessPool:
            logger.warning("local CAD preview worker crashed; worker pool reset")
            self.reset()
            raise OccWorkerError("crashed") from None

    def reset(self) -> None:
        """Stop every worker now (a hung OCC call ignores cancellation); the next run restarts."""
        pool, self._pool = self._pool, None
        if pool is None:
            return
        for process in list(getattr(pool, "_processes", {}).values()):
            process.kill()
        pool.shutdown(wait=False, cancel_futures=True)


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
