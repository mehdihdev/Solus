"""SOL's side of the companion's circuit simulation (SOLUSDEV-341, ADR-048 item 8).

- `kicad.simulate_circuit` runs on the person's machine. Here its verdicts are also recorded on
  the graph, when the design is one of the project's synced sources. Recording never changes the
  answer: a run that cannot be recorded is a log line.
- `show_simulation` runs the design's last test bench again, and draws it into the chat.

Neither asks for a card: the only writes are the simulation's own graph facts and one TTL artifact,
as `make_diagram`'s. Scope is bound here by Solus code; everything the companion answers is
untrusted and validated before it is used.
"""

from __future__ import annotations

import logging
import uuid
from collections import OrderedDict, defaultdict
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Final

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.diagram.waveforms import Run, render_waveforms
from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
from solus_api.agent.tools.tool import InProcessTool, Tool, ToolException
from solus_api.models import GraphEntity, Source, SourceType
from solus_api.services.artifacts import create_artifact
from solus_api.simulation.sim_capability import SimInput, SimProvenance, SimResult, SimValue
from solus_api.simulation.sim_facts import record_sim_result
from solus_api.storage import ArtifactStore

if TYPE_CHECKING:
    from solus_api.graph.live import LiveHub

logger = logging.getLogger("solus.agent.circuit_simulation")

SIMULATE_CIRCUIT: Final = "kicad.simulate_circuit"
SHOW_SIMULATION: Final = "show_simulation"
#: Local headless jobs (docs/api/simulation.md §1).
_RUNG: Final = 3
#: A bench names at most this many checks, so at most this many subjects are recorded.
_MAX_CHECKS: Final = 24

SHOW_SIMULATION_DESCRIPTOR = ToolDescriptor(
    name=SHOW_SIMULATION,
    description=(
        "Show the person a circuit's simulation as a chart in the chat: each checked signal over "
        "time, its limits, and whether it passed. It runs the design's last simulate_circuit test "
        "bench again on the file as it is now, so simulate the design first. Use it when they ask "
        "to see the simulation; do not describe the picture from memory."
    ),
    params={
        "type": "object",
        "properties": {
            "schematic_path": {
                "type": "string",
                "minLength": 1,
                "maxLength": 1024,
                "description": "Leave out for the design simulated last.",
            },
            "include_board": {
                "type": "boolean",
                "default": False,
                "description": "Add the trace resistance of the routed board.",
            },
        },
        "additionalProperties": False,
    },
    returns={
        "type": "object",
        "properties": {
            "artifact_id": {"type": "string", "format": "uuid"},
            "uri": {"type": "string"},
            "media_type": {"type": "string"},
            "title": {"type": "string"},
            "summary": {"type": "string"},
            "status": {"type": "string"},
            "engine": {"type": "string"},
            "checks": {"type": "array", "items": {"type": "object"}},
        },
        "required": ["artifact_id", "uri", "media_type", "title", "summary", "status", "checks"],
        "additionalProperties": False,
    },
    timeout_seconds=90.0,  # as the allowlist gives simulate_circuit
)


#: Each person's last simulated design in a project: paths are redacted from past turns, so SOL
#: cannot name it when they ask to see it later. ponytail: this process only; after a restart SOL
#: is told to find the design and simulate it again.
_LAST: OrderedDict[tuple[uuid.UUID, uuid.UUID], str] = OrderedDict()
_LAST_KEPT: Final = 1000


def _remember(project_id: uuid.UUID, user_id: uuid.UUID, path: object) -> None:
    if not isinstance(path, str):
        return
    _LAST[(project_id, user_id)] = path
    _LAST.move_to_end((project_id, user_id))
    while len(_LAST) > _LAST_KEPT:
        _LAST.popitem(last=False)


def last_simulated(project_id: uuid.UUID, user_id: uuid.UUID) -> str | None:
    """The schematic this person simulated last in the project, while this process has run."""
    return _LAST.get((project_id, user_id))


def _without_trace(descriptor: ToolDescriptor) -> ToolDescriptor:
    """The tool as SOL is offered it: samples are for the chart, never for the prompt."""
    properties = descriptor.params.get("properties")
    if not isinstance(properties, dict):
        return descriptor
    kept = {name: spec for name, spec in properties.items() if name != "include_trace"}
    return descriptor.model_copy(update={"params": {**descriptor.params, "properties": kept}})


async def _source_of(session: AsyncSession, project_id: uuid.UUID, path: str) -> uuid.UUID | None:
    """The project's one KiCad source whose configured project file is the design at `path`, a
    workspace-relative schematic path. None when no source, or more than one, answers to it."""
    parts = PurePosixPath(path).with_suffix("").parts
    rows = await session.scalars(
        select(Source).where(Source.project_id == project_id, Source.type == SourceType.KICAD)
    )
    found = []
    for source in rows:
        held = source.config.get("project_path")
        if isinstance(held, str) and held:
            design = PurePosixPath(held.replace("\\", "/")).with_suffix("").parts
            if design[-len(parts) :] == parts:
                found.append(source.id)
    return found[0] if len(found) == 1 else None


def _checks_by_subject(answer: dict[str, Any]) -> dict[tuple[str, str], dict[str, SimValue]]:
    """(entity kind, name) → its computed quantities. The first check of a quantity stands."""
    found: dict[tuple[str, str], dict[str, SimValue]] = defaultdict(dict)
    rows = answer.get("checks")
    for row in rows[:_MAX_CHECKS] if isinstance(rows, list) else ():
        if not isinstance(row, dict) or row.get("status") not in ("pass", "fail"):
            continue
        value, measure = row.get("value"), row.get("measure")
        subject = next(
            (
                (kind, name)
                for key, kind in (("reference", "component"), ("net", "net"))
                if isinstance(name := row.get(key), str) and name
            ),
            None,
        )
        if subject is None or not isinstance(measure, str) or not isinstance(value, int | float):
            continue
        found[subject].setdefault(measure, SimValue(value=value, unit=row.get("unit")))
    return dict(found)


def _provenance(args: dict[str, Any], answer: dict[str, Any]) -> SimProvenance:
    left_out = answer.get("leaves_out")
    reasons = [left_out] if isinstance(left_out, str) else left_out
    unmodelled = [
        f"{row['reference']}: no model"
        for row in answer.get("not_simulated") or []
        if isinstance(row, dict) and isinstance(row.get("reference"), str)
    ]
    return SimProvenance(
        solver=str(answer.get("engine")),
        inputs={
            "schematic": SimInput(value=answer.get("schematic_path"), source="known"),
            "scope": SimInput(value=answer.get("scope"), source="known"),
            "test_bench": SimInput(value=args.get("bench") or "the last one run", source="assumed"),
        },
        leaves_out=(*(reasons or []), *unmodelled),
    )


async def _record(
    args: dict[str, Any],
    answer: dict[str, Any],
    sessions: async_sessionmaker[AsyncSession],
    hub: LiveHub,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
) -> int:
    """Each checked net or part's values, on its own entity. The number of entities recorded."""
    subjects = _checks_by_subject(answer)
    path = answer.get("schematic_path")
    if not subjects or not isinstance(path, str):
        return 0
    provenance = _provenance(args, answer)
    async with sessions() as session:
        source_id = await _source_of(session, project_id, path)
        if source_id is None:
            return 0
        rows = await session.execute(
            select(GraphEntity.kind, GraphEntity.name, GraphEntity.id).where(
                GraphEntity.project_id == project_id,
                GraphEntity.source_id == source_id,
                GraphEntity.deleted_at.is_(None),
                GraphEntity.kind.in_({kind for kind, _ in subjects}),
                GraphEntity.name.in_({name for _, name in subjects}),
            )
        )
        ids = {(kind, name): entity_id for kind, name, entity_id in rows}
    held = [(ids[key], values) for key, values in subjects.items() if key in ids]
    for subject_id, values in held:
        await record_sim_result(
            sessions,
            hub,
            project_id=project_id,
            subject_id=subject_id,
            rung=_RUNG,
            result=SimResult(values=values, provenance=provenance),
            created_by=user_id,
        )
    return len(held)


def _simulate_tool(
    tool: Tool,
    sessions: async_sessionmaker[AsyncSession],
    hub: LiveHub | None,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
) -> Tool:
    async def handler(args: dict[str, Any]) -> dict[str, Any]:
        asked = {name: value for name, value in args.items() if name != "include_trace"}
        answer = await tool.invoke(asked)
        _remember(project_id, user_id, asked.get("schematic_path"))
        bench = asked.get("bench")
        # A value only being tried is not the design's: its verdict is never the design's either.
        tried = isinstance(bench, dict) and bool(bench.get("values"))
        if hub is not None and not tried:
            try:
                await _record(asked, answer, sessions, hub, project_id, user_id)
            except Exception:  # noqa: BLE001 - the verdict stands whether or not it is recorded
                logger.warning(
                    "circuit simulation not recorded project=%s", project_id, exc_info=True
                )
        return answer

    return InProcessTool(_without_trace(tool.descriptor), handler)


def _drawn(answer: dict[str, Any]) -> tuple[Run, str]:
    try:
        run = Run.model_validate(answer)
        if run.trace is None:
            reasons = "; ".join(f"{c.name}: {c.why}" for c in run.checks if c.why)
            raise ToolException(
                f"Nothing to draw: no check could be simulated. {reasons}"[:800],
                code=ToolErrorCode.TOOL_ERROR,
            )
        return run, render_waveforms(run)
    except (ValidationError, ValueError):
        raise ToolException(
            "The simulation's waveforms could not be read", code=ToolErrorCode.TOOL_ERROR
        ) from None


def _show_tool(
    tool: Tool,
    sessions: async_sessionmaker[AsyncSession],
    store: ArtifactStore,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
) -> Tool:
    async def handler(args: dict[str, Any]) -> dict[str, Any]:
        path = args.get("schematic_path") or last_simulated(project_id, user_id)
        if path is None:
            raise ToolException(
                "No design was simulated lately: find it with kicad.list_projects, run "
                "simulate_circuit on its schematic, then show it",
                code=ToolErrorCode.INVALID_ARGS,
            )
        answer = await tool.invoke(
            {
                "schematic_path": path,
                "include_board": bool(args.get("include_board", False)),
                "include_trace": True,
            }
        )
        run, svg = _drawn(answer)
        async with sessions() as session:
            artifact = await create_artifact(
                session,
                store,
                project_id=project_id,
                created_by=user_id,
                data=svg.encode(),
                media_type="image/svg+xml",
                source_tool=SHOW_SIMULATION,
                tool_call_id=None,
            )
            await session.commit()
        passed = sum(check.status == "pass" for check in run.checks)
        checks = [
            check.model_dump(by_alias=True, exclude_none=True, include=_CHECK_FIELDS)
            for check in run.checks
        ]
        return {
            "artifact_id": str(artifact.id),
            "uri": artifact.uri,
            "media_type": artifact.media_type,
            "title": f"Simulation of {PurePosixPath(run.schematic_path).stem}"[:120],
            "summary": f"{passed} of {len(run.checks)} checks pass in {run.engine_name}, "
            f"{run.scope}.",
            "status": run.status,
            "engine": run.engine or "",
            "checks": checks,
        }

    return InProcessTool(SHOW_SIMULATION_DESCRIPTOR, handler)


_CHECK_FIELDS: Final = {"name", "status", "value", "unit", "why"}


def circuit_tools(
    tool: Tool,
    sessions: async_sessionmaker[AsyncSession],
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    hub: LiveHub | None,
    store: ArtifactStore | None,
) -> list[Tool]:
    """What SOL is offered for the companion's `simulate_circuit`: the tool itself, recorded, and
    the chart where there is a store to keep it in."""
    simulate = _simulate_tool(tool, sessions, hub, project_id, user_id)
    if store is None:
        return [simulate]
    return [simulate, _show_tool(tool, sessions, store, project_id, user_id)]
