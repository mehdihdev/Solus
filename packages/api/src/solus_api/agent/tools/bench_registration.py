"""SOLUSDEV-330 P1-18: where SOL's `bench.*` tools register (docs/api/bench-tools.md).

One entry point, called by `agent/runtime.build_sol_registry` for a person: the four run reads
whenever the bench's deps are bound (they guard on the run captures and the artifact store
themselves), the baseline card (it guards on the hub and the artifact store), and the four session
tools only where this API may reach the machine's devices — the same condition as the hardware
reads. With the look scheduler (P7-13), `bench.look` beside the run reads (with the artifact
store) and `bench.watch` beside the session tools. With the recording job runner (P6-17),
`bench.map_channel` beside the baseline card. With the hub (P9-10), `bench.save_test` beside the
baseline card, with or without a local runner: it saves a test and moves no hardware. With the
local runner (P9-12), `bench.run_test` beside the session tools: it runs a test in sim, and on
hardware where `hardware.run_routine` is registered. With the local runner (P10-17),
`bench.install_streamer` beside the session tools: it installs on a robot computer the person
connected through this machine. Building any of them calls nothing on the local runner.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any

from solus_api.agent.tools.bench_baseline_card import register_bench_baseline_card
from solus_api.agent.tools.bench_look_tools import (
    register_bench_look_tool,
    register_bench_watch_tool,
)
from solus_api.agent.tools.bench_map_channel import register_bench_map_channel
from solus_api.agent.tools.bench_run_tools import register_bench_run_tools
from solus_api.agent.tools.bench_save_card import register_bench_save_card
from solus_api.agent.tools.bench_session_tools import register_bench_session_tools
from solus_api.agent.tools.bench_streamer_card import register_bench_streamer_card
from solus_api.agent.tools.bench_test_tools import register_bench_test_tools
from solus_api.agent.tools.hardware_bus_names import RUN_ROUTINE

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from solus_api.agent.tools.registry import ToolRegistry
    from solus_api.livebench.bench_subject_types import BenchDeps

logger = logging.getLogger("solus.agent.tools.bench_registration")


def register_bench_tools(
    registry: ToolRegistry,
    sessions: async_sessionmaker[AsyncSession],
    project_id: uuid.UUID,
    *,
    user_id: uuid.UUID,
    deps: BenchDeps | None,
    hardware_local: Any | None,
) -> None:
    """The bench family, as `user_id` in `project_id`. Nothing without the bench's deps; the
    session tools only with a local runner (`hardware_local`, already filtered by the caller)."""
    if deps is None:
        return
    register_bench_run_tools(registry, sessions, project_id, user_id=user_id, deps=deps)
    register_bench_look_tool(registry, sessions, project_id, user_id=user_id, deps=deps)
    register_bench_baseline_card(registry, sessions, project_id, user_id=user_id, deps=deps)
    register_bench_map_channel(registry, sessions, project_id, user_id=user_id, deps=deps)
    register_bench_save_card(registry, sessions, project_id, user_id=user_id, deps=deps)
    if hardware_local is not None:
        register_bench_session_tools(registry, sessions, project_id, user_id=user_id, deps=deps)
        register_bench_watch_tool(registry, sessions, project_id, user_id=user_id, deps=deps)
        register_bench_streamer_card(
            registry, sessions, project_id, user_id=user_id, local=hardware_local
        )
        # the hardware family registers first (runtime.py): a test runs on hardware only here
        routines = any(tool.descriptor.name == RUN_ROUTINE for tool in registry.tools())
        register_bench_test_tools(
            registry, sessions, project_id, user_id=user_id, deps=deps, routines=routines
        )
    logger.debug(
        "bench tools registered project=%s sessions=%s",
        project_id,
        hardware_local is not None,
    )


__all__ = ["register_bench_tools"]
