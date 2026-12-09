"""SOLUSDEV-331 T7a: SOL's self-check look at a FreeCAD design (`render_view` through
`agent/vision/renderers.py`).

The picture is `freecad.get_view` run by the person's own companion (never offered to the model),
its one PNG artifact read once. The call is `{document, view}`, not KiCad's `{project_path}`: the
document is named by the source, and the camera (isometric, front, top, right ...) by the view.
"""

from __future__ import annotations

import asyncio
import io
import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image
from solus_api.agent.modes import ActionMode
from solus_api.agent.tools import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolDescriptor, ToolResult
from solus_api.agent.turn_budget import TurnBudget
from solus_api.agent.turn_context import with_perception, with_turn
from solus_api.agent.turn_limits import turn_limits
from solus_api.agent.vision.render_view import register_render_view_tool
from solus_api.agent.vision.renderers import (
    RenderPlan,
    RenderRefusedError,
    ViewSpec,
)
from solus_api.bridge.allowlist import BridgeToolSpec
from solus_api.bridge.registry import BridgeSession, InMemoryBridgeSessionRegistry
from solus_api.bridge.service import checked_image, ingest_result
from solus_api.connectors.contracts import Capability
from solus_api.connectors.freecad_acquire import RenderingFreecadConnector
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.graph import kinds
from solus_api.models import Artifact, SourceType
from solus_api.orchestration import gateway
from solus_api.services.artifacts import create_artifact
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine
from test_renderers import (
    _entity_read,
    _member,
    _render_scope,
    _renderers,
    _RenderScope,
    _source,
    _sourced,
)

TOOL = "freecad.get_view"
PATH = "/home/e/cad/WristMount.FCStd"


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (320, 240), (180, 190, 200)).save(out, format="PNG")
    return out.getvalue()


def _bridge(
    scope: _RenderScope,
    *,
    flagged: bool,
    sent: list[str],
    answer: bool = True,
    user_id: uuid.UUID | None = None,
    registry: InMemoryBridgeSessionRegistry | None = None,
) -> InMemoryBridgeSessionRegistry:
    spec = BridgeToolSpec(
        server="freecad",
        remote_name="get_view",
        descriptor=ToolDescriptor(
            name=TOOL, description="view", params={"type": "object"}, returns={}
        ),
        returns_image=flagged,
    )
    registry = registry or InMemoryBridgeSessionRegistry()
    holder: dict[str, BridgeSession] = {}

    async def send(frame: str) -> None:
        sent.append(frame)
        if answer:
            data = json.loads(frame)["data"]
            asyncio.get_running_loop().create_task(_companion(scope, holder["live"], data))

    async def close(code: int) -> None:
        return None

    live = BridgeSession(
        session_id=uuid.uuid4().hex,
        user_id=user_id or scope.user_id,
        team_id=scope.team_id,
        project_id=scope.project_id,
        companion_instance_id="i-1",
        companion_version="0.1.0",
        protocol_version=1,
        connected_at=datetime.now(UTC),
        token_exp=datetime.now(UTC),
        inventory=(spec,),
        send=send,
        close=close,
        max_inflight=4,
    )
    holder["live"] = live
    registry.bind(live)
    return registry


async def _companion(scope: _RenderScope, live: BridgeSession, call: dict[str, Any]) -> None:
    """The fork and companion: upload the PNG as this call's artifact, answer with its ref."""
    png = _png()
    async with scope.maker() as db:
        artifact = await create_artifact(
            db,
            scope.store,
            project_id=scope.project_id,
            created_by=live.user_id,
            data=png,
            media_type="image/png",
            source_tool=call["tool"],
            tool_call_id=call["call_id"],
        )
        await db.commit()
    ref = {
        "artifact_id": str(artifact.id),
        "uri": artifact.uri,
        "media_type": "image/png",
        "storage": "local",
        "size_bytes": len(png),
    }
    value = {
        "document": "WristMount",
        "view": "x",
        "width_px": 320,
        "height_px": 240,
        "artifact_ref": ref,
    }
    ingest_result(live, ToolResult.success(call["call_id"], value))


async def _plan(scope: _RenderScope, **config: Any) -> RenderPlan:
    source = await _source(scope, SourceType.FREECAD, config={"project_path": PATH, **config})
    return RenderPlan(
        renderer="freecad",
        revision="freecad:r1",
        labelled=(),
        tools=dict(RenderingFreecadConnector.render_tools),
        source_id=source.id,
        arguments=RenderingFreecadConnector.render_arguments,
    )


def _sent_args(sent: list[str]) -> dict[str, Any]:
    (frame,) = sent
    call = json.loads(frame)["data"]
    assert call["tool"] == TOOL
    args: dict[str, Any] = call["args"]
    return args


@pytest.mark.parametrize(
    ("view", "camera"),
    [
        (ViewSpec("iso"), "isometric"),
        (ViewSpec("sheet"), "isometric"),
        (ViewSpec("bounds"), "isometric"),
        (ViewSpec("face", "front"), "front"),
        (ViewSpec("face", "top"), "top"),
        (ViewSpec("face", "right"), "right"),
        (ViewSpec("face", "bottom"), "bottom"),
        (ViewSpec("face", "diagonal"), "isometric"),
    ],
)
async def test_the_view_picks_the_camera_and_the_source_names_the_document(
    engine: AsyncEngine, tmp_path: Path, view: ViewSpec, camera: str
) -> None:
    scope = await _render_scope(engine, tmp_path)
    sent: list[str] = []
    drawer = _renderers(scope, bridge=_bridge(scope, flagged=True, sent=sent))

    render = await drawer.render(await _plan(scope), view)

    assert _sent_args(sent) == {"document": "WristMount", "view": camera}  # never a path
    assert checked_image(render.png)[1:] == (320, 240) and render.boxes == {}


async def test_an_explicit_document_name_wins_over_the_file_name(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    scope = await _render_scope(engine, tmp_path)
    sent: list[str] = []
    drawer = _renderers(scope, bridge=_bridge(scope, flagged=True, sent=sent))

    await drawer.render(await _plan(scope, document="Bracket"), ViewSpec("iso"))

    assert _sent_args(sent)["document"] == "Bracket"


async def test_the_picture_is_read_once(engine: AsyncEngine, tmp_path: Path) -> None:
    scope = await _render_scope(engine, tmp_path)
    drawer = _renderers(scope, bridge=_bridge(scope, flagged=True, sent=[]))

    await drawer.render(await _plan(scope), ViewSpec("iso"))

    async with scope.maker() as db:
        rows = list(await db.scalars(select(Artifact).where(Artifact.source_tool == TOOL)))
    assert len(rows) == 1 and rows[0].deleted_at is not None


@pytest.mark.parametrize(
    ("config", "why"),
    [({"project_path": "/x/9lives.FCStd"}, "document"), ({"document": "no good"}, "document")],
)
async def test_a_source_with_no_valid_document_name_is_refused_and_never_called(
    engine: AsyncEngine, tmp_path: Path, config: dict[str, Any], why: str
) -> None:
    scope = await _render_scope(engine, tmp_path)
    sent: list[str] = []
    drawer = _renderers(scope, bridge=_bridge(scope, flagged=True, sent=sent))
    plan = await _plan(scope, **config)

    with pytest.raises(RenderRefusedError, match=why):
        await drawer.render(plan, ViewSpec("iso"))

    assert sent == []


async def test_an_unflagged_tool_or_a_missing_companion_is_refused(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    scope = await _render_scope(engine, tmp_path)
    plan = await _plan(scope)
    sent: list[str] = []
    cases = [
        (_bridge(scope, flagged=False, sent=sent), "does not offer"),
        (InMemoryBridgeSessionRegistry(), "no companion is connected"),
    ]
    for bridge, why in cases:
        with pytest.raises(RenderRefusedError, match=why):
            await _renderers(scope, bridge=bridge).render(plan, ViewSpec("iso"))
    assert sent == []


async def test_a_failed_get_view_is_a_refusal_with_no_picture(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    """Headless FreeCAD answers `addon_unavailable`/`gui_required`: honest refusal, not a guess."""
    scope = await _render_scope(engine, tmp_path)
    sent: list[str] = []
    bridge = _bridge(scope, flagged=True, sent=sent, answer=False)
    (live,) = [bridge.get(scope.user_id, scope.team_id, scope.project_id)]
    assert live is not None

    async def fail() -> None:
        while not sent:
            await asyncio.sleep(0.005)
        call_id = json.loads(sent[0])["data"]["call_id"]
        error = {"code": "unavailable", "message": "gui_required", "retryable": False}
        failure = {"call_id": call_id, "ok": False, "error": error}
        ingest_result(live, ToolResult.model_validate(failure))

    task = asyncio.create_task(fail())
    try:
        with pytest.raises(RenderRefusedError, match="could not export"):
            await _renderers(scope, bridge=bridge).render(await _plan(scope), ViewSpec("iso"))
    finally:
        task.cancel()


async def test_a_freecad_source_row_plans_its_own_drawing_through_the_real_path(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    scope = await _render_scope(engine, tmp_path)
    source = await _source(scope, SourceType.FREECAD, config={"project_path": PATH})
    part = await _sourced(scope, source, kinds.PART, "WristMount")
    async with scope.maker() as db:
        plan = await _renderers(scope).plan(db, await _entity_read(scope, part))

    assert plan is not None and plan.renderer == "freecad" and plan.sheets and plan.cameras
    assert plan.source_id == source.id
    assert plan.tools["iso"] == plan.tools["face"] == TOOL
    assert plan.arguments is RenderingFreecadConnector.render_arguments
    assert "freecad" in scope.connectors.providers_of(Capability.RENDER)


async def test_a_scanned_freecad_project_draws_through_the_source_linked_to_its_file(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    scope = await _render_scope(engine, tmp_path)
    local = await _source(scope, SourceType.LOCAL, config={})
    scanned = await _sourced(
        scope, local, "freecad_project", "mount", project_file="cad/WristMount.FCStd"
    )
    await _source(scope, SourceType.FREECAD, config={"project_path": "cad/Other.FCStd"})
    linked = await _source(
        scope, SourceType.FREECAD, config={"project_path": "cad/WristMount.FCStd"}
    )
    async with scope.maker() as db:
        plan = await _renderers(scope).plan(db, await _entity_read(scope, scanned))

    assert plan is not None and (plan.renderer, plan.source_id) == ("freecad", linked.id)
    assert plan.labelled[0].id == scanned


async def test_the_face_a_question_names_reaches_freecad_and_each_person_gets_their_own_look(
    engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SOL's camera choice is honoured (a named face, not the sheet default), and the look of a
    companion-drawn view is its person's own working copy, so a teammate never reads it."""
    scope = await _render_scope(engine, tmp_path)
    member = await _member(scope)
    source = await _source(scope, SourceType.FREECAD, config={"project_path": PATH})
    part = str(await _sourced(scope, source, kinds.PART, "WristMount"))
    sent: list[str] = []
    bridge = _bridge(scope, flagged=True, sent=sent)
    _bridge(scope, flagged=True, sent=sent, user_id=member, registry=bridge)

    async def complete(query: str, **kwargs: Any) -> Any:
        return SimpleNamespace(text="A front view of the mount.")

    monkeypatch.setattr(gateway, "complete", complete)
    cached: list[bool] = []
    for asker in (scope.user_id, member, scope.user_id):
        registry = ToolRegistry()
        register_render_view_tool(
            registry,
            scope.maker,
            scope.project_id,
            user_id=asker,
            team_id=scope.team_id,
            secret_store=InMemorySecretStore(),
            artifact_store=scope.store,
            artifact_ttl_seconds=3600,
            connectors=scope.connectors,
            bridge=bridge,
        )
        dispatch = with_perception(
            with_turn(registry.invoke, uuid.uuid4(), uuid.uuid4()),
            TurnBudget(replace(turn_limits(ActionMode.GUIDE), max_model_calls=6)),
            connectivity=False,
            counting=False,
        )
        result = await dispatch(
            ToolCall(
                tool="render_view",
                args={"entity_id": part, "question": "What is on the front face?"},
            )
        )
        assert result.ok, result.error
        assert (result.value or {})["view"] == "face:front"
        cached.append(bool((result.value or {})["cached"]))

    assert cached == [False, False, True]
    assert [json.loads(frame)["data"]["args"] for frame in sent] == [
        {"document": "WristMount", "view": "front"}
    ] * 2
