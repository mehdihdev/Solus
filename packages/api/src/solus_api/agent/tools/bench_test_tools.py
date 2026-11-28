"""SOLUSDEV-330 P9-12: `bench.run_test`, SOL's tool that runs a saved test in simulation (P9
spec 1.9, docs/api/bench-tools.md).

Two steps of one tool, both the runner's (`livebench/sim_tests/sim_test_runner.py`): `start` opens
a listening session in the member's own world Solus started (or uses the member's own session on
it) and answers the routine call SOL makes next, from the STORED routine; `judge` filters the
findings the bench's checks raised in that session into the verdict stored on the test. The tool
calls no other tool, parks no card (a simulation SOL starts itself needs none), and moves nothing:
a test on hardware answers the exact `hardware.run_routine` call; the person approves that tool's
own card (`livebench/sim_tests/sim_test_hardware.py`). Every step runs as the
requesting member, with the member's read scope bound, so a test, a scene or a part the member
cannot see answers as an unknown one. A Guide turn refuses both steps (the runner's own check).
Registered only with a local runner, for a person (`bench_registration.py`).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, ClassVar, Final

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.cards import single_line
from solus_api.agent.tools.bench_baseline_card import PROJECT_GONE
from solus_api.agent.tools.bench_run_tools import _UUID
from solus_api.agent.tools.bench_tool_types import RUN_TEST
from solus_api.agent.tools.hardware_onboarding import _HardwareRead, _tool_refusal
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import bind_scope
from solus_api.livebench.bench_subject_types import BenchActor, BenchDeps
from solus_api.livebench.sim_tests.sim_test_hardware import HW_ROUTINES_OFF, start_on_hardware
from solus_api.livebench.sim_tests.sim_test_runner import judge_test_run, start_test
from solus_api.models import Project, User
from solus_api.simulation.sessions_ledger import SessionsLedger

logger = logging.getLogger("solus.agent.tools.bench_test_tools")

_MESSAGE: Final = 300  # a service's refusal, on one line


class RunTest(_HardwareRead):
    """`bench.run_test`, as the member, over the bench's services (the module docstring)."""

    name = RUN_TEST
    description = (
        "Run a saved test (test_id, from the Simulation panel or bench.save_test). where sim: in "
        "a world Solus started for this person; step start opens a bench session on it (or uses "
        "this person's own one on that world). where hardware: in this person's own live session "
        "of the robot. start answers the exact routine call to make next; make it, then call step "
        "judge, which reads only the findings the bench's checks raised in that session and "
        "stores the verdict on the test."
    )
    params: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["test_id"],
        "properties": {
            "test_id": _UUID,
            "step": {"enum": ["start", "judge"]},
            "where": {"enum": ["sim", "hardware"]},
        },
    }

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], project_id: uuid.UUID,
        user_id: uuid.UUID, deps: BenchDeps, *, routines: bool = False,
    ) -> None:  # fmt: skip
        super().__init__(sessions, project_id, user_id, deps.local)
        self.deps, self.routines = deps, routines

    def working(self, args: dict[str, Any]) -> str:
        if args.get("step") == "judge":
            return "Judging the test"
        if args.get("where") == "hardware":
            return "Starting the test on hardware"
        return "Starting the test in sim"

    @asynccontextmanager
    async def _acting(self) -> AsyncIterator[tuple[AsyncSession, BenchActor]]:
        """The tool's own database session and the member as a `sol` actor (their user and team
        read here), with the member's read scope bound for the block."""
        async with self.sessions() as session:
            user = await session.get(User, self.user_id)
            project = await session.get(Project, self.project_id)
            if user is None or project is None:
                raise ToolException(PROJECT_GONE, code=ToolErrorCode.NOT_FOUND)
            actor = BenchActor(
                project_id=self.project_id, team_id=project.team_id, user=user, via="sol"
            )
            with bind_scope(self.scope()):
                yield session, actor

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        """Start or judge, as the member. A hardware start where no routine tool is registered
        refuses before any read; judge reads the stored mark, whatever `where` says. The runner's
        own refusals pass as they are; a service's refusal is one line; anything else is logged by
        class name with ids and left to the registry's generic answer."""
        entry_id, step = uuid.UUID(args["test_id"]), args.get("step", "start")
        hardware = step == "start" and args.get("where") == "hardware"
        if hardware and not self.routines:
            raise ToolException(HW_ROUTINES_OFF, code=ToolErrorCode.UNAVAILABLE)
        try:
            async with self._acting() as (session, actor):
                if step == "judge":
                    return await judge_test_run(self.deps, session, actor, entry_id)
                if hardware:
                    return await start_on_hardware(self.deps, session, actor, entry_id)
                ledger = SessionsLedger(self.sessions)
                return await start_test(self.deps, session, actor, ledger, entry_id)
        except ToolException:
            raise
        except APIError as exc:
            refused = _tool_refusal(exc)
            raise ToolException(single_line(refused.message, _MESSAGE), code=refused.code) from None
        except Exception as exc:
            logger.warning(
                "bench.run_test failed project_id=%s entry_id=%s user_id=%s step=%s error=%s",
                self.project_id, entry_id, self.user_id, step, type(exc).__name__,
            )  # fmt: skip
            raise


def register_bench_test_tools(
    registry: ToolRegistry, sessions: async_sessionmaker[AsyncSession], project_id: uuid.UUID,
    *, user_id: uuid.UUID, deps: BenchDeps, routines: bool = False,
) -> None:  # fmt: skip
    """`bench.run_test`, as `user_id` in `project_id`; the caller registers it only with a local
    runner, and passes `routines` where `hardware.run_routine` is registered. Building it calls
    nothing on the local runner."""
    registry.register(RunTest(sessions, project_id, user_id, deps, routines=routines))


__all__ = ["RunTest", "register_bench_test_tools"]
