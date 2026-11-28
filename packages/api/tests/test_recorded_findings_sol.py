"""SOLUSDEV-330 P6-26 (1.14a): SOL's live turn context holds no recording's finding. Tool by tool,
over the scripted provider: the bench block (and its pinned finding), a finding bench notice, the
findings layer and its HARD routing, the deterministic findings, the project card's counts, the
graph layer's neighbourhood, search, `get_entity`, retrieval, impact, linking, a turn's focus ids,
citations and a whole live turn's assembled prompt. Reads that name the finding answer it: a turn
that names it is admitted and `get_finding` reads it."""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any, NamedTuple

import pytest
from solus_api.agent import bench_context, runtime
from solus_api.agent.bench_context import load_bench_context
from solus_api.agent.context import Context, build_context
from solus_api.agent.deterministic_facts import GraphFactSources
from solus_api.agent.interfaces import EntityRead
from solus_api.agent.project_card import ProjectCardCache
from solus_api.agent.reason import verified_citations
from solus_api.agent.sol_anchors import require_turn_targets, visible_entity_ids
from solus_api.agent.solus_layer import _solus_reads, finding_sections
from solus_api.agent.tools import ToolCall, ToolErrorCode, ToolRegistry, build_get_entity_tool
from solus_api.agent.tools.finding_tools import register_finding_tools
from solus_api.agent.tools.search_tools import register_search_tools
from solus_api.checkers.interface import Severity
from solus_api.connectors.httpcache import InMemoryCacheStore
from solus_api.connectors.registry import build_registry
from solus_api.core.config import Settings
from solus_api.graph.findings import FindingSpec, raise_finding
from solus_api.graph.neighborhood import load_neighborhood
from solus_api.graph.recorded_findings import RECORDED_KEY
from solus_api.impact.engine import _load_focus
from solus_api.linking.linker import _lookup_pairs
from solus_api.models import Domain, GraphEntity
from solus_api.rag.retrieval import _entity_scope
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_bench_context import (
    _BCX_ALICE,
    _bcx_deps,
    _bcx_project,
    _bcx_raised,
    _bcx_rig,
    _bcx_started,
)
from test_project_card import _inputs
from test_sol_bench_notice import _BN_NOT_HERE, _BnBench
from test_sol_bench_notice import bench as bench  # the notice route's own fixture
from test_sol_reasoner import _ctx, _run, _ScriptedModel
from test_solus_layer import _part, _project, _ScopedGraph

_TRFS_RULE = "sensor_out_of_range"
_TRFS_LIVE = "Live chatter on the elbow servo"
_TRFS_REC = "Recorded wobble on the elbow servo"
Maker = async_sessionmaker[AsyncSession]


class _TrfsWorld(NamedTuple):
    maker: Maker
    project: uuid.UUID
    part: GraphEntity
    live: GraphEntity | None
    recorded: GraphEntity


def _trfs_evidence(run: uuid.UUID, part: uuid.UUID) -> dict[str, Any]:
    """The evidence P6-03's evaluator writes for a recorded view of run `run`."""
    return {RECORDED_KEY: True, "session_id": str(run), "robot_id": str(part)}


async def _trfs_raise(
    db: AsyncSession, project: uuid.UUID, part: uuid.UUID, headline: str, recorded: bool
) -> GraphEntity:
    bucket = uuid.uuid4()
    evidence = _trfs_evidence(bucket, part) if recorded else {"session_id": str(bucket)}
    spec = FindingSpec(
        rule_id=_TRFS_RULE,
        severity=Severity.WARNING,
        source="observer",
        headline=headline,
        subjects=[part],
        evidence=evidence,
        domain=Domain.ELECTRICAL,
        bucket=str(bucket),
    )
    return await raise_finding(db, project, spec)


async def _trfs_world(engine: AsyncEngine, *, live: bool = True) -> _TrfsWorld:
    maker = async_sessionmaker(engine, expire_on_commit=False)
    project = await _project(maker)
    async with maker() as db:
        part = await _part(db, project, "elbow servo")
        live_row = await _trfs_raise(db, project, part.id, _TRFS_LIVE, False) if live else None
        recorded = await _trfs_raise(db, project, part.id, _TRFS_REC, True)
        await db.commit()
    return _TrfsWorld(maker, project, part, live_row, recorded)


def _trfs_live(world: _TrfsWorld) -> GraphEntity:
    assert world.live is not None
    return world.live


async def _trfs_invoke(registry: ToolRegistry, tool: str, **args: Any) -> Any:
    return await registry.invoke(ToolCall(tool=tool, args=args))


# ------------------------------------------------------------------ the live bench


async def test_the_bench_block_lists_the_live_finding_and_no_recorded_pin(db: AsyncSession) -> None:
    project = await _bcx_project(db)
    robot, parts = await _bcx_rig(db, project, 1)
    deps = _bcx_deps({})
    await _bcx_started(deps, project, robot, _BCX_ALICE)
    live = await _bcx_raised(db, project, parts, headline=_TRFS_LIVE)
    recorded = (await _trfs_raise(db, project, parts[0], _TRFS_REC, True)).id
    await db.commit()

    block = await load_bench_context(db, deps, project, _BCX_ALICE)
    pinned = await load_bench_context(db, deps, project, _BCX_ALICE, pinned=recorded)

    for context in (block, pinned):
        assert [finding.id for finding in context.findings] == [live]
        assert _TRFS_REC not in context.model_dump_json()
    assert await bench_context._bcx_pinned_row(db, project, recorded) is None
    assert await bench_context._bcx_pinned_row(db, project, live) is not None


async def test_a_finding_notice_naming_it_is_the_not_on_the_bench_422(bench: _BnBench) -> None:
    part = bench.arm.parts[0]
    recorded = await bench.finding(
        [part], _TRFS_RULE, _TRFS_REC, evidence=_trfs_evidence(uuid.uuid4(), part)
    )
    live = await bench.finding([part], "r.live", _TRFS_LIVE)

    refused = await bench.post("finding", recorded)

    assert refused.status_code == 422 and refused.json() == _BN_NOT_HERE
    assert bench.told.prompts == []
    assert (await bench.post("finding", live)).status_code == 200
    assert _TRFS_REC not in repr(bench.told.prompts)


# ------------------------------------------------------------------ SOL's context layers


async def test_the_findings_layer_and_its_routing_leave_it_out(engine: AsyncEngine) -> None:
    for live in (True, False):
        world = await _trfs_world(engine, live=live)
        reads = await _solus_reads(
            world.maker,
            world.project,
            query="elbow servo",
            scoped_ids=frozenset({world.part.id}),
            search_limit=5,
            environment_question=False,
        )
        assert reads is not None
        scoped = [EntityRead(id=world.part.id, kind="component", domain="electrical", name="e")]
        texts = " ".join(section.text for section in finding_sections(reads, scoped))
        assert _TRFS_REC not in texts and (_TRFS_LIVE in texts) is live
        assert [row.id for row in reads.findings] == ([_trfs_live(world).id] if live else [])
        assert reads.finding_in_scope is live  # a recorded warning alone routes nothing


async def test_the_deterministic_findings_have_none(engine: AsyncEngine) -> None:
    world = await _trfs_world(engine, live=False)
    page = await GraphFactSources(world.maker, world.project, uuid.uuid4()).findings(world.part.id)
    assert page.rows == () and page.more is False  # "No open findings on elbow servo"


async def test_the_project_cards_counts_leave_it_out(
    engine: AsyncEngine, settings: Settings
) -> None:
    world = await _trfs_world(engine)
    async with world.maker() as db:
        inputs = await _inputs(
            db,
            world.project,
            uuid.uuid4(),
            cache=ProjectCardCache(InMemoryCacheStore()),
            connectors=build_registry(settings),
        )
    assert dict(inputs.findings) == {"warning": 1}


async def test_the_graph_layers_neighbourhood_leaves_it_out(engine: AsyncEngine) -> None:
    world = await _trfs_world(engine)
    async with world.maker() as db:
        hood = await load_neighborhood(db, world.project, roots=[world.part.id], depth=2)
    held = {row.id for row in hood.entities} | {edge.src_id for edge in hood.edges}
    assert _trfs_live(world).id in held and world.recorded.id not in held


async def test_search_and_get_entity_never_answer_it(engine: AsyncEngine) -> None:
    world = await _trfs_world(engine)
    registry = ToolRegistry()
    register_search_tools(registry, world.maker, world.project)
    registry.register(build_get_entity_tool(world.maker, world.project))

    searched = await _trfs_invoke(registry, "search_workspace", q=_TRFS_REC)
    assert searched.ok and str(world.recorded.id) not in repr(searched.value)
    missing = await _trfs_invoke(registry, "get_entity", entity_id=str(world.recorded.id))
    assert missing.ok is False and missing.error.code is ToolErrorCode.NOT_FOUND
    found = await _trfs_invoke(registry, "get_entity", entity_id=str(_trfs_live(world).id))
    assert found.ok


async def test_retrieval_impact_and_linking_never_reach_it(engine: AsyncEngine) -> None:
    world = await _trfs_world(engine)
    live = _trfs_live(world)
    async with world.maker() as db:
        for row, ref in ((live, "live-ref"), (world.recorded, "recorded-ref")):
            stored = await db.get(GraphEntity, row.id)
            assert stored is not None
            stored.source_connector, stored.external_ref = "github", ref
        await db.commit()
        retrievable = set(
            await db.scalars(select(GraphEntity.id).where(*_entity_scope(world.project, None)))
        )
        assert live.id in retrievable and world.recorded.id not in retrievable
        with pytest.raises(ValueError):
            await _load_focus(db, world.project, world.recorded.id)
        assert (await _load_focus(db, world.project, live.id)).id == live.id
        pairs = await _lookup_pairs(
            db, world.project, {("github", "live-ref"), ("github", "recorded-ref")}
        )
    assert {pair: row.id for pair, row in pairs.items() if row} == {("github", "live-ref"): live.id}


async def test_a_turns_focus_drops_it_and_a_turn_naming_it_is_admitted(
    engine: AsyncEngine,
) -> None:
    world = await _trfs_world(engine)
    live = _trfs_live(world)
    async with world.maker() as db:
        kept = await visible_entity_ids(db, world.project, [world.recorded.id, live.id])
        assert kept == {live.id}
        await require_turn_targets(db, world.project, finding_id=world.recorded.id, robot_id=None)


async def test_get_finding_answers_it_by_id(engine: AsyncEngine) -> None:
    world = await _trfs_world(engine)
    registry = ToolRegistry()
    register_finding_tools(registry, world.maker, world.project)
    result = await _trfs_invoke(registry, "get_finding", finding_id=str(world.recorded.id))
    assert result.ok and _TRFS_REC in str(result.value["text"])


async def test_a_whole_live_turn_holds_neither_its_id_nor_its_headline(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runtime builds a turn with the part in scope: its assembled prompt holds the live
    finding and nothing of the recorded one, and a reply citing the recorded id keeps no
    verified citation (no pill, no hand-off)."""
    world = await _trfs_world(engine)
    live = _trfs_live(world)
    packs: list[Context] = []

    async def packed(*args: Any, **kw: Any) -> Context:
        context = await build_context(*args, **kw)
        packs.append(context)
        return context

    monkeypatch.setattr(runtime, "build_context", packed)
    model = _ScriptedModel()
    ctx = replace(await _ctx(engine, "hi"), project_id=world.project)
    await _run(model, replace(ctx, systems=_ScopedGraph(world.part)))

    prompt = repr(model.seen)
    assert _TRFS_LIVE in prompt and str(live.id) in prompt
    assert _TRFS_REC not in prompt and str(world.recorded.id) not in prompt
    (context,) = packs
    reply = f"See [finding:{world.recorded.id}] and [finding:{live.id}]."
    assert verified_citations(reply, context) == (f"[finding:{live.id}]",)
