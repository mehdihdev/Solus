"""SOLUSDEV-330 P8-31: SOL's `workspace.sync_node` card (agent/tools/workspace_sync_node.py,
spec 1.23, docs/api/bench-tools.md §13).

The tool syncs one node of the Workspace from its source. It is a static card: a call parks and
spends nothing, the card shows the node, its unit, the most calls it may spend and the parts that
use it, and approval replays Solus's own stored arguments. A unit, a source or an estimate that
changed since the card refuses. It reaches the Sync service only through the node sync link, the
same checks and the same enqueue as `POST /entities/{id}/sync`, and never raises: every service
refusal is a typed tool refusal. The CAD connector is the recorded fixture one and no call reaches
any host (the respx router answers 500 and counts). No model is called: these tests drive the
confirmation gate as a turn does, so the scripted provider is called 0 times.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import respx
from fastapi import BackgroundTasks
from solus_api.agent.cards import working_line
from solus_api.agent.command_auto import AUTO_TOOLS
from solus_api.agent.command_gate import COMMAND_TOOLS
from solus_api.agent.confirmations import ParkedCall, decide_confirmation, request_confirmation
from solus_api.agent.dynamic_gate import registered_tool
from solus_api.agent.execution_policy import (
    _BRIDGE_SCHEMAS,
    _ONSHAPE,
    BuildExecutionPolicy,
    register_owned_routine,
)
from solus_api.agent.modes import DIRECT_WRITE_TOOLS, ActionMode, build_mode_dispatch
from solus_api.agent.runtime import build_sol_registry
from solus_api.agent.tools import workspace_sync_node
from solus_api.agent.tools.bench_baseline_card import NEEDS_CARD
from solus_api.agent.tools.hardware_cards import CHANGED
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolError, ToolErrorCode, ToolResult
from solus_api.agent.tools.workspace_sync_node import (
    SYNC_NODE,
    SyncNodeTool,
    register_sync_node,
)
from solus_api.connectors.onshape import OnshapeConnector
from solus_api.contracts.action_gate import Card
from solus_api.core.config import Settings
from solus_api.models import (
    Domain,
    GraphEntity,
    Job,
    JobStatus,
    Role,
    Source,
    SourceStatus,
    Sync,
    ToolConfirmation,
    User,
)
from solus_api.routers import sources
from solus_api.services.node_sync import node_sync_service
from solus_api.services.node_sync.node_sync_enqueue import (
    NodeSyncLink,
    NodeSyncRefused,
    create_node_sync,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_node_sync_service import _tnss_build, _tnss_ctx, _tnss_link, _tnss_registry, _TnssWorld

_TWSN_OTHERS = "This source uses another person's account. Ask them to sync it."
_TWSN_EXHAUSTED = "The API call allowance is used up; this sync waits."
_TWSN_RUNNING = "A sync of this source is already running."
_TWSN_NODE = "dA:e1:p1"
#: The ToolErrorCode members as P8 found them: P8 adds none (a new code is a contract change).
_TWSN_CODES = ["invalid_args", "not_found", "tool_error", "timeout", "unauthorized", "unavailable"]


def _twsn_settings() -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None, supabase_jwt_secret="x" * 40, redis_url=None, sync_inline=True
    )


@dataclass
class _TwsnRig:
    """One API process's sync card for one team's project: the owner of the CAD source's
    account connection and a teammate (`mate`)."""

    world: _TnssWorld
    maker: async_sessionmaker[AsyncSession]
    runs: AsyncMock

    @property
    def project(self) -> uuid.UUID:
        return self.world.project.id

    def node(self, ref: str = _TWSN_NODE) -> str:
        return str(self.world.nodes[ref])

    def link(self, user: User, role: Role = Role.MEMBER) -> NodeSyncLink:
        state = SimpleNamespace(
            connector_registry=_tnss_registry(), redis=None, sessionmaker=None, secret_store=None
        )
        request: Any = SimpleNamespace(app=SimpleNamespace(state=state))
        ctx = _tnss_ctx(self.world, user, role)
        return create_node_sync(request, BackgroundTasks(), _twsn_settings(), ctx)

    def tools(self, user: User, role: Role = Role.MEMBER) -> ToolRegistry:
        registry = ToolRegistry()
        link = self.link(user, role)
        register_sync_node(registry, self.maker, self.project, user_id=user.id, link=link)
        return registry

    async def park(self, user: User, args: dict[str, Any]) -> ParkedCall:
        """One model call through the confirmation gate, as a turn dispatches it."""
        async with self.maker() as session:
            parked = await request_confirmation(
                session, self.tools(user), ToolCall(tool=SYNC_NODE, args=args),
                project_id=self.project, team_id=self.world.team.id, user_id=user.id,
            )  # fmt: skip
            await session.commit()
        assert parked is not None, "workspace.sync_node is a static card: the gate always answers"
        return parked

    async def approve(self, user: User, parked: ParkedCall) -> ToolResult:
        assert parked.confirmation_id is not None, parked.result.error
        async with self.maker() as session:
            result = await decide_confirmation(
                session, self.tools(user), parked.confirmation_id, approve=True,
                project_id=self.project, user_id=user.id,
            )  # fmt: skip
            await session.commit()
        return result


@contextmanager
def twsn_counted() -> Iterator[respx.Router]:
    """Every host answers 500 and is counted; the block must make no call at all."""
    with respx.mock(assert_all_called=False) as router:
        router.route().mock(return_value=httpx.Response(500))
        yield router
    assert len(router.calls) == 0, f"the sync card made {len(router.calls)} call(s)"


async def twsn_build(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, *, legacy: bool = False
) -> _TwsnRig:
    """The P8-29 world (`_tnss_build`) with the sync job itself replaced by a spy."""
    runs = AsyncMock(return_value=None)
    monkeypatch.setattr(sources, "execute_source_sync", runs)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        return _TwsnRig(await _tnss_build(db, legacy=legacy), maker, runs)


def twsn_spy_refusals(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every `connector_budget.refused` the Sync service emits (the event is still written)."""
    from solus_api.services import events

    seen: list[dict[str, Any]] = []

    def record(session: Any, *, event_type: str, payload: Any = None, **rest: Any) -> None:
        if event_type == "connector_budget.refused":
            seen.append(dict(payload or {}))
        events.emit_event(session, event_type=event_type, payload=payload, **rest)

    monkeypatch.setattr(node_sync_service, "emit_event", record)
    return seen


@pytest.fixture
async def twsn(engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_TwsnRig]:
    with twsn_counted():
        yield await twsn_build(engine, monkeypatch)


@pytest.fixture
def twsn_refusals(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    return twsn_spy_refusals(monkeypatch)


# ------------------------------------------------------------------------------- helpers


def twsn_ok(result: ToolResult) -> dict[str, Any]:
    assert result.ok and result.value is not None, result.error
    return result.value


def twsn_error(result: ToolResult) -> ToolError:
    assert not result.ok and result.error is not None, result.value
    return result.error


def twsn_unparked(parked: ParkedCall, code: ToolErrorCode) -> str:
    """Nothing was parked: the call was refused with `code`; its message."""
    error = twsn_error(parked.result)
    assert parked.confirmation_id is None and parked.card is None, error
    assert error.code is code, error
    return error.message


def twsn_card(parked: ParkedCall) -> Card:
    assert parked.confirmation_id is not None and parked.card is not None, parked.result.error
    return Card.model_validate(parked.card)


async def twsn_recorded(db: AsyncSession, project: uuid.UUID) -> tuple[int, int]:
    """(jobs, cards ever parked) in the project."""
    jobs = await db.scalar(select(func.count()).select_from(Job).where(Job.project_id == project))
    cards = await db.scalar(
        select(func.count())
        .select_from(ToolConfirmation)
        .where(ToolConfirmation.project_id == project)
    )
    return int(jobs or 0), int(cards or 0)


async def _twsn_estimate(rig: _TwsnRig, ref: str = _TWSN_NODE) -> int:
    """The estimate the route's own section read gives the owner."""
    from solus_api.graph.read_scope import GraphReadScope, bind_scope

    owner, entity = rig.world.owner, uuid.UUID(rig.node(ref))
    ctx, registry = _tnss_ctx(rig.world, owner), _tnss_registry()
    async with rig.maker() as session:
        with bind_scope(GraphReadScope(rig.project, viewer_id=owner.id)):
            subject = await node_sync_service.node_sync_subject(
                session, ctx, entity, registry=registry
            )
            section = await node_sync_service.sync_section(
                session, ctx, subject, settings=_twsn_settings(), redis=None, registry=registry
            )
    assert section.cost is not None
    return section.cost.estimate


def _twsn_counter(monkeypatch: pytest.MonkeyPatch, status: str, used: int) -> None:
    state = SimpleNamespace(status=status, used=used, allowance=2500)
    monkeypatch.setattr(node_sync_service, "quota_position", AsyncMock(return_value=state))


# ---------------------------------------------------------------------------- registration


def test_it_registers_as_a_static_card_with_its_words() -> None:
    registry, any_id = ToolRegistry(), uuid.uuid4()
    register_sync_node(registry, MagicMock(), any_id, user_id=any_id, link=MagicMock())
    (descriptor,) = registry.list()
    tool = registered_tool(registry, SYNC_NODE)
    stored = getattr(tool, "stored_params", {})
    assert descriptor.name == "workspace.sync_node" and type(tool) is SyncNodeTool
    assert descriptor.requires_confirmation is True
    assert descriptor.consent_summary == (
        "Sync this node from its source, spending the API calls shown"
    )
    assert getattr(tool, "requires_complete_preview", False) is True
    assert getattr(tool, "card_resumes", False) is True
    assert descriptor.params == {
        "type": "object", "additionalProperties": False, "required": ["entity_id"],
        "properties": {"entity_id": descriptor.params["properties"]["entity_id"]},
    }  # fmt: skip
    assert stored["required"] == ["entity_id", "shown"]
    assert sorted(stored["properties"]["shown"]["properties"]) == sorted(
        ["node", "unit", "source", "estimate", "provider", "policy", "rows"]
    )
    assert stored["properties"]["shown"]["additionalProperties"] is False
    assert len(descriptor.description) <= 420
    assert "say what it costs" in descriptor.description
    line = working_line(registry, ToolCall(tool=SYNC_NODE, args={"entity_id": str(any_id)}))
    assert line == "Preparing the node sync to approve"
    text = Path(workspace_sync_node.__file__).read_text(encoding="utf-8")
    assert ".invoke(" not in text  # registry.invoke stays in its sanctioned sites
    assert [word for word in ("onshape", "github", "kicad", "gitlab") if word in text.lower()] == []
    for user, link in ((None, MagicMock()), (any_id, None)):
        bare = ToolRegistry()
        register_sync_node(bare, MagicMock(), any_id, user_id=user, link=link)
        assert bare.list() == []


async def test_the_registry_of_a_person_holds_it_and_no_auto_run_list_does() -> None:
    any_id = uuid.uuid4()
    with_link = build_sol_registry(MagicMock(), any_id, user_id=any_id, node_sync=MagicMock())
    tool = registered_tool(with_link, SYNC_NODE)
    assert type(tool) is SyncNodeTool
    assert (
        registered_tool(build_sol_registry(MagicMock(), any_id, user_id=any_id), SYNC_NODE) is None
    )
    lists = (AUTO_TOOLS, _ONSHAPE, set(_BRIDGE_SCHEMAS), DIRECT_WRITE_TOOLS, COMMAND_TOOLS)
    assert not any(SYNC_NODE in names for names in lists)
    assert tool is not None and getattr(tool, "_build_authority", None) is None
    for family in ("onshape", "machine", "command", "bridge"):
        register_owned_routine(tool, family=family)
    assert getattr(tool, "_build_authority", None) is None
    policy = BuildExecutionPolicy(with_link, ActionMode.DO)
    assert await policy.prepare(ToolCall(tool=SYNC_NODE, args={"entity_id": str(any_id)})) is False


def test_no_tool_error_code_is_added() -> None:
    assert [code.value for code in ToolErrorCode] == _TWSN_CODES


# ------------------------------------------------------------------------------- the card


async def test_the_card_parks_with_its_words_and_rows_and_spends_nothing(
    twsn: _TwsnRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _twsn_counter(monkeypatch, "ok", 12)
    estimate = await _twsn_estimate(twsn)
    parked = await twsn.park(twsn.world.owner, {"entity_id": twsn.node()})
    card = twsn_card(parked)
    assert twsn_error(parked.result).code is ToolErrorCode.UNAUTHORIZED  # waiting, not failed
    assert (card.kind, card.title, card.primary, card.secondary) == (
        "offer", "Sync this node", "Sync", "Not now",
    )  # fmt: skip
    assert card.body == (
        f"`bracket` syncs `Arm document`: up to {estimate} Onshape calls "
        "(12 of 2500 used this year)."
    )
    assert card.more == (
        "Only this node's unit is fetched. What changes for the parts that use it is listed below."
    )
    assert card.receipt == "`bracket` sync queued"
    later = {"before": "not synced yet", "after": "may change"}
    assert parked.preview == [
        {"label": "Node", "before": None, "after": "bracket"},
        {"label": "Syncs", "before": None, "after": "Arm document"},
        {"label": "Estimated calls", "before": None, "after": f"up to {estimate}"},
        {"label": "elbow servo", **later},
        {"label": "secret servo", **later},  # the owner's own part out of the graph
        {"label": "wrist servo", **later},  # a broken link is listed, never dropped
    ]
    assert parked.args["shown"] == {
        "node": "bracket", "unit": "Arm document", "source": "cad", "estimate": estimate,
        "provider": "Onshape", "policy": "tell_me", "rows": parked.preview,
    }  # fmt: skip
    async with twsn.maker() as db:
        assert await twsn_recorded(db, twsn.project) == (0, 1)
    twsn.runs.assert_not_awaited()


async def test_a_free_sources_card_counts_no_calls_and_says_when_it_last_synced(
    twsn: _TwsnRig,
) -> None:
    parked = await twsn.park(twsn.world.mate, {"entity_id": twsn.node("src/main.py")})
    card = twsn_card(parked)
    assert card.body == "`main.py` syncs `firmware`; no API calls are counted."
    assert parked.preview[2:] == [
        {"label": "Estimated calls", "before": None, "after": "none counted"},
    ]  # a code file's links are not CAD links: nothing is listed under Used by
    assert (parked.args["shown"]["estimate"], parked.args["shown"]["provider"]) == (0, "")
    async with twsn.maker() as db:
        cad = twsn.world.cad
        at = datetime.now(UTC) - timedelta(hours=2, minutes=5)
        db.add(
            Sync(
                source_id=cad.id, project_id=cad.project_id, status=JobStatus.SUCCEEDED,
                unit_key="dA", finished_at=at,
            )
        )  # fmt: skip
        await db.commit()
    synced = await twsn.park(twsn.world.owner, {"entity_id": twsn.node()})
    assert {row["before"] for row in synced.preview[3:]} == {"synced 2 hours ago"}


async def test_approval_replays_the_stored_args_through_the_routes_service(
    twsn: _TwsnRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    enqueued: list[dict[str, Any]] = []
    spends: list[uuid.UUID] = []
    real_enqueue, real_spend = sources.enqueue_sync, node_sync_service.refuse_unless_spender

    async def enqueue_spy(*args: Any, **kwargs: Any) -> uuid.UUID:
        enqueued.append(kwargs)
        return await real_enqueue(*args, **kwargs)

    async def spend_spy(session: Any, ctx: Any, source: Source, **kwargs: Any) -> None:
        spends.append(source.id)
        await real_spend(session, ctx, source, **kwargs)

    monkeypatch.setattr(sources, "enqueue_sync", enqueue_spy)
    monkeypatch.setattr(node_sync_service, "refuse_unless_spender", spend_spy)
    owner = twsn.world.owner
    first = await twsn.park(owner, {"entity_id": twsn.node()})
    later = await twsn.park(owner, {"entity_id": twsn.node("dB:e2:p2")})  # the model asks again
    spends.clear()
    answer = twsn_ok(await twsn.approve(owner, first))
    assert [call.get("unit_key") for call in enqueued] == ["dA"]  # the STORED node's unit
    assert spends == [twsn.world.cad.id, twsn.world.cad.id]  # the route's check, then the enqueue's
    async with twsn.maker() as db:
        job = await db.scalar(select(Job).where(Job.project_id == twsn.project))
        pending = await db.get(ToolConfirmation, later.confirmation_id)
    assert job is not None and job.created_by == owner.id
    assert pending is not None and pending.status.value == "pending"
    assert answer == {
        "status": "queued", "job_id": str(job.id), "node": "`bracket`", "unit": "`Arm document`",
        "estimate": first.args["shown"]["estimate"],
    }  # fmt: skip


async def test_a_changed_unit_or_estimate_refuses_with_changed_and_queues_nothing(
    twsn: _TwsnRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = twsn.world.owner
    dearer = await twsn.park(owner, {"entity_id": twsn.node()})
    renamed = await twsn.park(owner, {"entity_id": twsn.node("dA:document")})
    real = OnshapeConnector.estimate_sync_calls
    monkeypatch.setattr(OnshapeConnector, "estimate_sync_calls", lambda s, u, k: real(s, u, k) + 1)
    stale = twsn_error(await twsn.approve(owner, dearer))
    assert (stale.code, stale.message) == (ToolErrorCode.UNAVAILABLE, CHANGED)
    monkeypatch.setattr(OnshapeConnector, "estimate_sync_calls", real)
    async with twsn.maker() as db:
        root = await db.get(GraphEntity, twsn.world.nodes["dA:document"])
        assert root is not None
        root.name = "Arm document v2"
        await db.commit()
    changed = twsn_error(await twsn.approve(owner, renamed))
    assert (changed.code, changed.message) == (ToolErrorCode.UNAVAILABLE, CHANGED)
    shown = {**dearer.args["shown"], "unit": "Base document"}
    direct = await twsn.tools(owner).invoke_stored(
        ToolCall(tool=SYNC_NODE, args={**dearer.args, "shown": shown})
    )
    assert (twsn_error(direct).code, twsn_error(direct).message) == (
        ToolErrorCode.UNAVAILABLE, CHANGED,
    )  # fmt: skip
    async with twsn.maker() as db:
        assert (await twsn_recorded(db, twsn.project))[0] == 0
    twsn.runs.assert_not_awaited()


async def test_an_exhausted_allowance_refuses_with_unavailable_and_never_raises(
    twsn: _TwsnRig, monkeypatch: pytest.MonkeyPatch, twsn_refusals: list[dict[str, Any]]
) -> None:
    owner = twsn.world.owner
    parked = await twsn.park(owner, {"entity_id": twsn.node()})
    _twsn_counter(monkeypatch, "exhausted", 2500)
    late = twsn_error(await twsn.approve(owner, parked))
    assert (late.code, late.message) == (ToolErrorCode.UNAVAILABLE, _TWSN_EXHAUSTED)
    early = await twsn.park(owner, {"entity_id": twsn.node("dB:e2:p2")})
    assert twsn_unparked(early, ToolErrorCode.UNAVAILABLE) == _TWSN_EXHAUSTED
    refused = {"source_id": str(twsn.world.cad.id), "reason": "quota_exhausted"}
    assert twsn_refusals == [refused, refused]  # at approval, and the card refused before park
    async with twsn.maker() as db:
        assert (await twsn_recorded(db, twsn.project))[0] == 0


async def test_a_running_sync_refuses_and_so_does_a_node_used_by_more_than_one_card_lists(
    twsn: _TwsnRig,
) -> None:
    owner = twsn.world.owner
    async with twsn.maker() as db:
        for index in range(21):  # with the owner's three: 24 rows past Node, Syncs and Calls
            part = GraphEntity(
                project_id=twsn.project, kind="part", domain=Domain.ELECTRICAL, origin="manual",
                name=f"part {index:02d}",
            )  # fmt: skip
            db.add(part)
            await db.flush()
            await _tnss_link(db, twsn.world.project, owner, part.id, twsn.world.nodes[_TWSN_NODE])
        await db.commit()
    fits = await twsn.park(owner, {"entity_id": twsn.node()})
    assert len(twsn_card(fits).body) > 0 and len(fits.preview) == 27
    async with twsn.maker() as db:
        extra = GraphEntity(
            project_id=twsn.project, kind="part", domain=Domain.ELECTRICAL, origin="manual",
            name="one more",
        )  # fmt: skip
        db.add(extra)
        await db.flush()
        await _tnss_link(db, twsn.world.project, owner, extra.id, twsn.world.nodes[_TWSN_NODE])
        await db.commit()
    crowded = await twsn.park(owner, {"entity_id": twsn.node("dA:document")})
    message = twsn_unparked(crowded, ToolErrorCode.UNAVAILABLE)
    assert message.startswith("This node is used by 25 parts and one card lists 24")
    async with twsn.maker() as db:
        cad = await db.get(Source, twsn.world.cad.id)
        assert cad is not None
        cad.status = SourceStatus.SYNCING
        await db.commit()
    running = await twsn.park(owner, {"entity_id": twsn.node("dB:e2:p2")})
    assert twsn_unparked(running, ToolErrorCode.UNAVAILABLE) == _TWSN_RUNNING
    async with twsn.maker() as db:
        assert await twsn_recorded(db, twsn.project) == (0, 1)


async def test_a_guide_turn_refuses_it_and_a_direct_call_without_shown_is_unauthorized(
    twsn: _TwsnRig,
) -> None:
    registry = twsn.tools(twsn.world.owner)
    call = ToolCall(tool=SYNC_NODE, args={"entity_id": twsn.node()})
    reached: list[ToolCall] = []

    async def dispatch(sent: ToolCall) -> ToolResult:
        reached.append(sent)
        return await registry.invoke(sent)

    guide = build_mode_dispatch(ActionMode.GUIDE, registry.list(), dispatch, registry=registry)
    explained = twsn_error(await guide(call))
    direct = twsn_error(await registry.invoke(call))
    assert explained.code is ToolErrorCode.UNAUTHORIZED and reached == []
    assert (direct.code, direct.message) == (ToolErrorCode.UNAUTHORIZED, NEEDS_CARD)
    async with twsn.maker() as db:
        assert await twsn_recorded(db, twsn.project) == (0, 0)


async def test_a_model_call_that_carries_shown_or_a_stray_field_fails_schema_validation(
    twsn: _TwsnRig,
) -> None:
    owner = twsn.world.owner
    honest = await twsn.park(owner, {"entity_id": twsn.node()})
    bad: list[dict[str, Any]] = [
        {"entity_id": twsn.node(), "shown": honest.args["shown"]},
        {"entity_id": twsn.node(), "scope": "source"},
        {"entity_id": "not-a-node"},
        {},
    ]
    for args in bad:
        twsn_unparked(await twsn.park(owner, args), ToolErrorCode.INVALID_ARGS)
    async with twsn.maker() as db:
        assert await twsn_recorded(db, twsn.project) == (0, 1)


@pytest.mark.parametrize(
    ("status", "code", "expected", "message"),
    [
        (404, "not_found", "not_found", "This node is not available."),
        (403, "not_connection_owner", "unauthorized", _TWSN_OTHERS),
        (409, "quota_exhausted", "unavailable", _TWSN_EXHAUSTED),
        (409, "sync_in_progress", "unavailable", _TWSN_RUNNING),
        (
            409,
            "not_connected",
            "unavailable",
            "This node's source is not connected; reconnect it to sync.",
        ),
        (403, "forbidden", "unauthorized", "Syncing a node needs the member role on this team."),
        (
            403,
            "revision_view",
            "invalid_args",
            "This node is in a revision view; sync the source it was taken from.",
        ),
        (
            409,
            "unit_not_tracked",
            "unavailable",
            "This node cannot be synced right now. Nothing was fetched.",
        ),
    ],
)
async def test_every_service_refusal_at_approval_is_a_typed_refusal_never_a_raise(
    twsn: _TwsnRig,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    code: str,
    expected: str,
    message: str,
) -> None:
    owner = twsn.world.owner
    parked = await twsn.park(owner, {"entity_id": twsn.node()})
    refusal = NodeSyncRefused(status, code, "a service sentence that is never echoed")
    monkeypatch.setattr(NodeSyncLink, "enqueue", AsyncMock(return_value=refusal))
    error = twsn_error(await twsn.approve(owner, parked))
    expected_message = _TWSN_OTHERS if code == "not_connection_owner" else message
    assert (error.code.value, error.message) == (expected, expected_message)
