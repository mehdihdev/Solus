"""SOLUSDEV-331 T7a: `design.brief` carries the user's SOL mode as a framing hint only.

The brief's data is mode-neutral (same entities, unknowns and provenance in Guide and Expert);
only `explain_as` differs, so the model's explanation respects ADR-016 without the facts moving.
"""

import uuid
from typing import Any

import pytest
from solus_api.agent.tools import ToolCall, ToolRegistry
from solus_api.agent.tools.design_brief import DESIGN_BRIEF_DESCRIPTOR, build_design_brief_tool
from solus_api.models import Domain, GraphEntity, Membership, Project, Role, SolMode, Team, User
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

INTENT = "wrist camera mount for the SO-101, 32x32 mm UVC camera"


async def _project(db: AsyncSession) -> Project:
    user = User(supabase_user_id=f"sub-{uuid.uuid4().hex[:8]}", email="m@ex.com")
    team = Team(name="m")
    db.add_all([user, team])
    await db.flush()
    db.add(Membership(team_id=team.id, user_id=user.id, role=Role.OWNER))
    project = Project(team_id=team.id, name="m", created_by=user.id)
    db.add(project)
    await db.flush()
    db.add(
        GraphEntity(
            project_id=project.id,
            kind="part",
            domain=Domain.MECHANICAL,
            name="SO-101 Wrist Roll",
            attrs={"width_mm": 40.0},
        )
    )
    await db.commit()
    return project


async def _run(engine: AsyncEngine, project: Project, **kwargs: Any) -> dict[str, Any]:
    registry = ToolRegistry()
    registry.register(
        build_design_brief_tool(
            async_sessionmaker(engine, expire_on_commit=False), project.id, **kwargs
        )
    )
    result = await registry.invoke(ToolCall(tool="design.brief", args={"intent": INTENT}))
    assert result.ok is True, result.error
    assert result.value is not None
    return result.value


async def test_guide_and_expert_differ_only_in_explain_as(
    db: AsyncSession, engine: AsyncEngine
) -> None:
    project = await _project(db)

    guide = await _run(engine, project, sol_mode=SolMode.GUIDE)
    expert = await _run(engine, project, sol_mode=SolMode.EXPERT)

    assert guide["explain_as"] != expert["explain_as"]
    assert {k: v for k, v in guide.items() if k != "explain_as"} == {
        k: v for k, v in expert.items() if k != "explain_as"
    }
    assert "teach" in guide["explain_as"].lower()
    assert "unknown" in expert["explain_as"].lower()
    assert len(guide["explain_as"]) < 400 and len(expert["explain_as"]) < 400


async def test_the_default_mode_is_guide_the_safe_framing(
    db: AsyncSession, engine: AsyncEngine
) -> None:
    project = await _project(db)

    assert (await _run(engine, project))["explain_as"] == (
        await _run(engine, project, sol_mode=SolMode.GUIDE)
    )["explain_as"]


@pytest.mark.parametrize("bogus", ["expert", "EXPERT", None, 7])
def test_the_mode_is_taken_from_solus_code_not_a_string(bogus: Any) -> None:
    with pytest.raises(TypeError):
        build_design_brief_tool(None, uuid.uuid4(), sol_mode=bogus)  # type: ignore[arg-type]


def test_the_model_cannot_pick_the_mode() -> None:
    assert "mode" not in DESIGN_BRIEF_DESCRIPTOR.params["properties"]
    assert "explain_as" in DESIGN_BRIEF_DESCRIPTOR.returns["properties"]


def test_the_builtin_assembly_passes_the_mode_through() -> None:
    import inspect

    from solus_api.agent.tools.builtin import build_builtin_tools

    param = inspect.signature(build_builtin_tools).parameters["sol_mode"]
    assert param.default is SolMode.GUIDE and param.kind is param.KEYWORD_ONLY
