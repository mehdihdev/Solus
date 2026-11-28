"""SOLUSDEV-330 P9-08 — `GET /api/v1/projects/{project_id}/bench/simulation` (spec 1.11,
docs/api/simulation.md section 8a): the Simulation panel's read, for the caller only.

The caller's scene nodes in their own scope, the project's live world SOL owns, the local runner
and, only when the caller's companion holds a session, their simulators and scene files through
their OWN probe and list tools (built as `routers/isaac_connection.py` builds them), under one
wall. It starts, opens and stops nothing. Companion results are untrusted data: only plain
root-relative paths are kept, ownership claims are ignored, and only counts are logged. The one
P9 server file that names the companion's tools (6.B15).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Mapping, Sequence
from functools import partial
from typing import Any, Final, NamedTuple

from fastapi import APIRouter, Depends, Request
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api import deps
from solus_api.agent.runtime import _owned_gazebo_tools, _owned_isaac_tools
from solus_api.agent.tools.gazebo_models import RelPath
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.sim_available import SimAvailability
from solus_api.agent.tools.tool import Tool, ToolException
from solus_api.bridge.registry import BridgeSessionRegistry
from solus_api.core.config import Settings
from solus_api.core.responses import envelope
from solus_api.extensions.ratelimit import get_or_create_limiter, rate_limited_response
from solus_api.graph.read_scope import bind_scope, resolve_scope
from solus_api.livebench import sim_panel_types as panel
from solus_api.livebench.bench_router import get_bench_local
from solus_api.livebench.sim_panel_types import MAX_FILE_ROWS
from solus_api.livebench.sim_scenes import scene_nodes
from solus_api.models import Role
from solus_api.services.events import emit_event
from solus_api.simulation.sessions_ledger import SessionsLedger

logger = logging.getLogger("solus.routers.bench_simulation")

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/bench", dependencies=[Depends(deps.require_verified)]
)

#: The companion's whole share of one read.
READ_WALL_SECONDS: Final = 8.0
#: `sim.available` rows that run no scene.
NOT_SCENE_SIMULATORS: Final = ("calculators", "ngspice")
_READS_PER_WINDOW: Final = 20
_WINDOW_SECONDS: Final = 60
#: A path component longer than a plain name is refused (the tools' own name bound).
_COMPONENT_MAX_CHARS: Final = 64
_REL_PATH: Final = TypeAdapter(RelPath)
#: One list tool's answer, as untrusted data: (provider, its rows, its claimed root count).
_Listing = tuple[str, tuple[object, ...], object]


class _BsimReads(NamedTuple):
    """One companion provider's read tools: its probe, its list tool and the list's key."""

    probe: str
    listing: str
    key: str


#: The providers read off the person's machine, and their read tools. Every other
#: `sim.available` row is one this deployment runs itself (`on_server`).
_COMPANION: Final = {
    "gazebo": _BsimReads("gazebo.probe", "gazebo.list_worlds", "worlds"),
    "isaac": _BsimReads("isaac.probe", "isaac.list_stages", "stages"),
}


class _BsimDeps(NamedTuple):
    bridge: BridgeSessionRegistry
    sessionmaker: async_sessionmaker[AsyncSession]
    settings: Settings
    ledger: SessionsLedger


@router.get("/simulation", response_model=panel.BenchSimulationEnvelope)
async def read_bench_simulation(
    request: Request,
    ctx: deps.ProjectCtx,
    session: deps.SessionDep,
    bridge: deps.BridgeSessionsDep,
    sessionmaker: deps.SessionMakerDep,
    settings: deps.SettingsDep,
) -> Any:
    deps.require_role(ctx, Role.MEMBER)
    limiter = get_or_create_limiter(request.app.state, "bench_simulation_limiter", _WINDOW_SECONDS)
    if limiter.bump(f"{ctx.user.id}:{ctx.project.id}") > _READS_PER_WINDOW:
        await _bsim_limited(session, ctx)
        return rate_limited_response("Too many simulation reads; wait a minute", _WINDOW_SECONDS)
    ledger = SessionsLedger(sessionmaker)
    scope = await resolve_scope(session, ctx.project.id, ctx.user.id)
    with bind_scope(scope):  # the caller's own scope, bound here
        nodes, scenes_more = await scene_nodes(session, ctx.project.id)
    companion = await _bsim_companion(ctx, _BsimDeps(bridge, sessionmaker, settings, ledger))
    out = panel.BenchSimulationOut(
        **companion,
        runner=get_bench_local(request) is not None,
        scenes=[panel.SceneRow.of(node) for node in nodes],
        scenes_more=scenes_more,
        owned_world=await _bsim_owned_world(ledger, ctx),
    )
    logger.info(
        "simulation read project=%s user=%s companion=%s scenes=%d files=%d more=%d dropped=%d",
        *(ctx.project.id, ctx.user.id, out.companion, len(out.scenes), len(out.files)),
        *(out.files_more, out.files_dropped),
    )
    return envelope(out.model_dump(mode="json"))


async def _bsim_limited(session: AsyncSession, ctx: deps.ProjectCtx) -> None:
    """ADR-011 / §7: a budget hit feeds abuse detection; persisted, as the 429 is returned."""
    logger.info("simulation read rate limited project=%s user=%s", ctx.project.id, ctx.user.id)
    emit_event(
        session,
        user=ctx.user,
        event_type="rate_limit.exceeded",
        team_id=ctx.team.id,
        project_id=ctx.project.id,
        payload={"budget": "bench_simulation", "retry_after_seconds": _WINDOW_SECONDS},
    )
    await session.commit()


async def _bsim_owned_world(
    ledger: SessionsLedger, ctx: deps.ProjectCtx
) -> panel.OwnedWorld | None:
    live = [r for r in await ledger.running(project_id=ctx.project.id) if r.owner == "sol"]
    if not live:
        return None
    return panel.OwnedWorld(provider=live[0].provider, yours=live[0].created_by == ctx.user.id)


async def _bsim_companion(ctx: deps.ProjectCtx, held: _BsimDeps) -> dict[str, Any]:
    """The companion's share of the answer: its state, the simulators and the scene files."""
    availability = partial(
        SimAvailability, held.sessionmaker, ctx.project.id, user_id=ctx.user.id, ledger=held.ledger
    )
    offline = partial(_bsim_offline, availability(registry=ToolRegistry(), settings=held.settings))
    if held.bridge.get(ctx.user.id, ctx.team.id, ctx.project.id) is None:
        return await offline("not_connected")
    reads = _bsim_read_tools(ctx, held)
    probes = availability(registry=_bsim_probes(reads), settings=held.settings)
    try:
        answer, listings = await asyncio.wait_for(
            asyncio.gather(probes.handler({}), _bsim_listings(ctx.project.id, reads)),
            READ_WALL_SECONDS,
        )
    except TimeoutError:
        logger.info("simulation read timed out project=%s user=%s", ctx.project.id, ctx.user.id)
        return await offline("timed_out")
    return {"companion": "connected", **_bsim_simulators(answer), **_bsim_files(listings)}


async def _bsim_offline(availability: SimAvailability, state: str) -> dict[str, Any]:
    """No companion share: the simulators over an empty registry, whose rows say it is offline."""
    files = {"files": [], "files_more": 0, "files_dropped": 0, "roots": None}
    return {"companion": state, **_bsim_simulators(await availability.handler({})), **files}


def _bsim_read_tools(ctx: deps.ProjectCtx, held: _BsimDeps) -> dict[str, Tool]:
    """The caller's owned probe and list tools only; every other owned tool is left behind."""
    ids = (held.sessionmaker, ctx.project.id, held.bridge, ctx.user.id, ctx.team.id)
    cap = held.settings.bridge_tool_call_max_bytes
    owned = [*_owned_gazebo_tools(*ids, cap, artifact_store=None), *_owned_isaac_tools(*ids, cap)]
    wanted = {name for spec in _COMPANION.values() for name in (spec.probe, spec.listing)}
    return {tool.descriptor.name: tool for tool in owned if tool.descriptor.name in wanted}


def _bsim_probes(reads: Mapping[str, Tool]) -> ToolRegistry:
    registry = ToolRegistry()
    for name in (spec.probe for spec in _COMPANION.values() if spec.probe in reads):
        registry.register(reads[name])
    return registry


async def _bsim_listings(project_id: uuid.UUID, reads: Mapping[str, Tool]) -> list[_Listing]:
    calls = [
        _bsim_list(project_id, provider, spec, reads[spec.listing])
        for provider, spec in _COMPANION.items()
        if spec.listing in reads
    ]
    return [listing for listing in await asyncio.gather(*calls) if listing is not None]


async def _bsim_list(
    project_id: uuid.UUID, provider: str, spec: _BsimReads, tool: Tool
) -> _Listing | None:
    try:
        result: object = await tool.invoke({})
    except ToolException as exc:  # by code only: the message can carry companion text (§7)
        code = exc.code.value
        logger.info("simulation list failed project=%s %s code=%s", project_id, provider, code)
        return None
    if not isinstance(result, Mapping):
        return provider, (), None
    rows = result.get(spec.key)
    return provider, tuple(rows) if isinstance(rows, list) else (), result.get("roots")


def _bsim_files(listings: Sequence[_Listing]) -> dict[str, Any]:
    refs = [(provider, _bsim_ref(row)) for provider, rows, _ in listings for row in rows]
    kept = [{"provider": provider, "ref": ref} for provider, ref in refs if ref is not None]
    roots = [n for _, _, n in listings if type(n) is int and n >= 0]
    return {
        "files": kept[:MAX_FILE_ROWS],
        "files_more": max(0, len(kept) - MAX_FILE_ROWS),
        "files_dropped": len(refs) - len(kept),
        "roots": max(roots) if roots else None,
    }


def _bsim_ref(row: object) -> str | None:
    """The row's path when it is a plain root-relative path (`RelPath`, each component at most
    64 characters); None for anything else. Every other key of the row is ignored."""
    path = row.get("path") if isinstance(row, Mapping) else None
    if not isinstance(path, str):
        return None
    try:
        _REL_PATH.validate_python(path, strict=True)
    except ValidationError:
        return None
    return path if all(len(part) <= _COMPONENT_MAX_CHARS for part in path.split("/")) else None


def _bsim_simulators(answer: Mapping[str, Any]) -> dict[str, Any]:
    rows = [row for row in answer["providers"] if row["provider"] not in NOT_SCENE_SIMULATORS]
    simulators = [panel.SimulatorRow.of(r, on_server=r["provider"] not in _COMPANION) for r in rows]
    return {"simulators": simulators[: panel.MAX_SIMULATOR_ROWS]}
