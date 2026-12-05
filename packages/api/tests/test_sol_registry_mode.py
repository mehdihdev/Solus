"""SOLUSDEV-331 T7c: the requesting user's SOL mode reaches `design.brief` through the registry.

`build_sol_registry` takes the mode from Solus code (the user's setting), defaults to Guide, and
the model has no argument to change it.
"""

import uuid
from typing import Any

import pytest
from solus_api.agent.feeds import DbSolSystems
from solus_api.agent.runtime import build_sol_registry
from solus_api.agent.tools import ToolCall
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.resolver import DbEntityResolver
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.models import Membership, Project, Role, SolMode, Team, User
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker


async def _project(db: AsyncSession) -> Project:
    user = User(supabase_user_id=f"sub-{uuid.uuid4().hex[:8]}", email="m@ex.com")
    team = Team(name="m")
    db.add_all([user, team])
    await db.flush()
    db.add(Membership(team_id=team.id, user_id=user.id, role=Role.OWNER))
    project = Project(team_id=team.id, name="m", created_by=user.id)
    db.add(project)
    await db.commit()
    return project


async def _explain_as(engine: AsyncEngine, project: Project, **kwargs: Any) -> str:
    maker = async_sessionmaker(engine, expire_on_commit=False)
    systems = DbSolSystems(
        maker, TelemetryPlumbing(InMemoryTelemetryBuffer(), DbEntityResolver(maker))
    )
    registry = build_sol_registry(maker, project.id, systems=systems, **kwargs)
    result = await registry.invoke(
        ToolCall(tool="design.brief", args={"intent": "wrist camera mount"})
    )
    assert result.ok is True, result.error
    assert isinstance(result.value, dict)
    return str(result.value["explain_as"])


async def test_an_expert_users_registry_gets_the_expert_framing(
    db: AsyncSession, engine: AsyncEngine
) -> None:
    project = await _project(db)

    guide = await _explain_as(engine, project, sol_mode=SolMode.GUIDE)
    expert = await _explain_as(engine, project, sol_mode=SolMode.EXPERT)

    assert expert != guide and "unknown" in expert.lower() and "teach" in guide.lower()


async def test_the_registry_defaults_to_guide(db: AsyncSession, engine: AsyncEngine) -> None:
    project = await _project(db)

    assert await _explain_as(engine, project) == await _explain_as(
        engine, project, sol_mode=SolMode.GUIDE
    )


@pytest.mark.parametrize("bogus", ["expert", None])
async def test_a_mode_that_is_not_a_solmode_is_refused(
    db: AsyncSession, engine: AsyncEngine, bogus: Any
) -> None:
    project = await _project(db)

    with pytest.raises(TypeError):
        await _explain_as(engine, project, sol_mode=bogus)
