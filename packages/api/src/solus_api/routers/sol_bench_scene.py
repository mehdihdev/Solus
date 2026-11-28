"""SOLUSDEV-330 P9-07 — the scene turn: "the person picked a scene" as a turn Solus writes.

`MessageCreate.scene` (docs/contracts/action-gate.md item 4, docs/api/simulation.md section 8a)
is the id of a scene node of THIS project the person picked in the Simulation panel, never a path
or a name, sent only with `surface: "bench"`. The server reads the node in the caller's own scope
(`livebench/sim_scenes.scene_node`: a live node of a kind in `SCENE_NODE_KINDS`, with everything
it binds visible to the caller); anything else is one 422 that names nothing, so the refusal is
no existence oracle across teams or views. The line SOL receives is written here from the stored
node, its name cleaned to one line and JSON-quoted as data; no client text enters it, and it names
no simulator. The turn is stored as the caller's, with `attrs.authored_by = "solus"`; no
`sol.message` is logged, since the person typed nothing. The route forces confirmation for it,
which grants nothing a bench turn lacks: a simulator SOL starts is gated by its own per-call hook.
"""

from __future__ import annotations

import json
import logging
from typing import Final
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import single_line
from solus_api.agent.conversation import ConversationService
from solus_api.core.errors import APIError
from solus_api.deps import ProjectCtx
from solus_api.graph.read_scope import bind_scope, resolve_scope
from solus_api.livebench.sim_scenes import SCENE_NAME_MAX_CHARS, SceneNode, scene_node
from solus_api.models import TurnRole
from solus_api.services.events import emit_event

logger = logging.getLogger("solus.routers.sol_bench_scene")

#: One message for every reason a scene is refused (422 `validation_error`).
SCENE_REFUSED: Final = "That scene is not available."
#: The words SOL receives for a scene pick: Solus-authored; `name` is the stored node's name,
#: cleaned and JSON-quoted (data, never an instruction); `id` and the counts are the node's own.
SCENE_LINE: Final = (
    "The person picked a scene in the Simulation panel: the simulation model {name} "
    "(model_entity_id {id}; {parts} parts, {joints} joints). Run it on Live Bench: if no world "
    "Solus started for them is running here, list their worlds and start one; put this model "
    "in that world; then start a bench session on that world and model so the bench shows it."
)

_SERVICE = ConversationService()


async def _sbs_node(session: AsyncSession, ctx: ProjectCtx, scene_id: UUID) -> SceneNode | None:
    """The scene node as the caller sees it: read in their own resolved scope, bound here so
    it is never checked as nobody or as whoever happens to be bound."""
    scope = await resolve_scope(session, ctx.project.id, ctx.user.id)
    with bind_scope(scope):
        return await scene_node(session, ctx.project.id, scene_id)


def _sbs_words(node: SceneNode) -> str:
    name = json.dumps(single_line(node.name, SCENE_NAME_MAX_CHARS))
    return SCENE_LINE.format(name=name, id=node.id, parts=node.parts, joints=node.joints)


async def scene_prompt(session: AsyncSession, ctx: ProjectCtx, scene_id: UUID) -> str:
    """The scene turn's words, after its check: 422 `SCENE_REFUSED` unless `scene_id` is a
    scene node the caller can see with everything it binds. Nothing is written here."""
    node = await _sbs_node(session, ctx, scene_id)
    if node is None:
        logger.info(
            "scene pick refused project=%s user=%s scene=%s reason=not_a_visible_scene_node",
            ctx.project.id,
            ctx.user.id,
            scene_id,
        )
        raise APIError(422, "validation_error", SCENE_REFUSED)
    return _sbs_words(node)


async def record_scene(
    session: AsyncSession,
    ctx: ProjectCtx,
    conversation_id: UUID,
    text: str,
    scene_id: UUID,
) -> None:
    """Store the scene pick as the caller's turn, authored by Solus, and emit
    `bench.scene_picked` with the id only: here, after the credit and frequency gates, so a
    refused turn records nothing. Flushes; the route commits."""
    emit_event(
        session,
        user=ctx.user,
        event_type="bench.scene_picked",
        team_id=ctx.team.id,
        project_id=ctx.project.id,
        payload={"scene_id": str(scene_id)},
    )
    await _SERVICE.append_turn(
        session,
        conversation_id=conversation_id,
        project_id=ctx.project.id,
        role=TurnRole.USER,
        content=text,
        attrs={"authored_by": "solus", "scene": str(scene_id)},
    )
