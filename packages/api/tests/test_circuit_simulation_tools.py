"""SOLUSDEV-341 (ADR-048 item 8): SOL's side of the circuit simulation: the run recorded on the
graph, the chart, and what a companion's untrusted answer may never do."""

from __future__ import annotations

import json
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest
from solus_api.agent import prompt
from solus_api.agent.diagram.svg import MAX_SVG_BYTES
from solus_api.agent.diagram.waveforms import Run, quantity, render_waveforms
from solus_api.agent.stream import AgentEvent
from solus_api.agent.tools.circuit_simulation import SHOW_SIMULATION, circuit_tools
from solus_api.agent.tools.shapes import ToolDescriptor, ToolResult
from solus_api.agent.tools.tool import InProcessTool, Tool, ToolException
from solus_api.graph import kinds
from solus_api.graph.live import LiveHub
from solus_api.models import (
    Artifact,
    Domain,
    GraphEntity,
    Project,
    SolMode,
    Source,
    SourceType,
    Team,
    TeamKind,
    User,
)
from solus_api.storage import LocalArtifactStore
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

DESIGN = "/home/x/work/divider/divider.kicad_pro"
HOSTILE = '</text><script>alert("x")</script>&"\u202e\x07'


def answer(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "schematic_path": "divider/divider.kicad_sch",
        "status": "fail",
        "engine": "ltspice",
        "scope": "schematic",
        "checks": [
            {
                "name": "output level",
                "status": "fail",
                "measure": "voltage_final",
                "net": "/OUT",
                "unit": "V",
                "value": 2.5,
                "min": 3.2,
                "max": 3.4,
            },
            {
                "name": "input current",
                "status": "pass",
                "measure": "current_max",
                "reference": "R1",
                "unit": "A",
                "value": 0.0005,
                "max": 0.001,
            },
            {
                "name": "sensor",
                "status": "not_simulated",
                "measure": "voltage_final",
                "unit": "V",
                "why": "U1 has no model",
            },
        ],
        "not_simulated": [{"reference": "U1", "why": "no model"}],
        "waiting_for": [],
        "unrouted_nets": [],
        "leaves_out": "temperature",
    }
    return base | changes


def trace(**changes: Any) -> dict[str, Any]:
    wave = [[n / 1e5, 2.5 * min(n / 20, 1)] for n in range(100)]
    amps = [[t, v / 5000] for t, v in wave]
    return {
        "from_s": 0.0,
        "to_s": 1e-3,
        "series": [
            {"label": "/OUT", "unit": "V", "checks": ["output level"], "points": wave},
            {"label": "R1", "unit": "A", "checks": ["input current"], "points": amps},
        ],
    } | changes


class Companion:
    def __init__(self, reply: dict[str, Any] | ToolException) -> None:
        self.reply = reply
        self.calls: list[dict[str, Any]] = []

    def tool(self) -> Tool:
        async def handler(args: dict[str, Any]) -> dict[str, Any]:
            self.calls.append(args)
            if isinstance(self.reply, ToolException):
                raise self.reply
            if args.get("include_trace"):
                return {**self.reply, "trace": self.reply.get("trace", trace())}
            return self.reply

        return InProcessTool(
            ToolDescriptor(
                name="kicad.simulate_circuit",
                description="simulate",
                params={
                    "type": "object",
                    "properties": {
                        "schematic_path": {"type": "string"},
                        "include_trace": {"type": "boolean"},
                    },
                },
                returns={"type": "object"},
            ),
            handler,
        )


class World:
    def __init__(self, engine: AsyncEngine, tmp_path: Path) -> None:
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)
        self.store = LocalArtifactStore(str(tmp_path))
        self.user = uuid.uuid4()
        self.project = uuid.uuid4()
        self.source = uuid.uuid4()
        self.net = uuid.uuid4()

    async def seed(self, project_path: str | None = DESIGN) -> None:
        async with self.sessions() as session:
            team = uuid.uuid4()
            session.add(
                User(
                    id=self.user, supabase_user_id=str(self.user), email=f"{self.user}@example.com"
                )
            )
            await session.flush()
            session.add(Team(id=team, name="t", kind=TeamKind.COLLABORATIVE))
            await session.flush()
            session.add(Project(id=self.project, team_id=team, name="p"))
            await session.flush()
            config = {} if project_path is None else {"project_path": project_path}
            session.add(
                Source(
                    id=self.source,
                    project_id=self.project,
                    team_id=team,
                    type=SourceType.KICAD,
                    name="divider",
                    config=config,
                )
            )
            await session.flush()
            session.add(
                GraphEntity(
                    id=self.net,
                    project_id=self.project,
                    source_id=self.source,
                    kind="net",
                    domain=Domain.ELECTRICAL,
                    name="/OUT",
                    attrs={},
                )
            )
            await session.commit()

    def tools(self, companion: Companion, *, store: bool = True) -> dict[str, Tool]:
        built = circuit_tools(
            companion.tool(),
            self.sessions,
            self.project,
            self.user,
            hub=LiveHub(),
            store=self.store if store else None,
        )
        return {tool.descriptor.name: tool for tool in built}

    async def results(self) -> list[GraphEntity]:
        async with self.sessions() as session:
            found = await session.scalars(
                select(GraphEntity).where(GraphEntity.kind == kinds.SIM_RESULT)
            )
            return list(found)


@pytest.fixture
async def world(engine: AsyncEngine, tmp_path: Path) -> World:
    return World(engine, tmp_path)


SIMULATE = "kicad.simulate_circuit"
ARGS = {"schematic_path": "divider/divider.kicad_sch"}


# ── recording ───────────────────────────────────────────────────────────────────────────────


async def test_a_run_on_a_synced_design_is_recorded_on_the_checked_net(world: World) -> None:
    await world.seed()
    value = await world.tools(Companion(answer()))[SIMULATE].invoke(ARGS)
    assert value == answer()
    (row,) = await world.results()
    assert row.project_id == world.project
    assert row.attrs["subject_id"] == str(world.net)
    assert row.attrs["rung"] == 3
    assert row.attrs["values"] == {"voltage_final": {"value": 2.5, "unit": "V"}}
    assert row.attrs["provenance"]["solver"] == "ltspice"
    assert row.attrs["provenance"]["leaves_out"] == ["temperature", "U1: no model"]


@pytest.mark.parametrize("path", [None, "/home/x/work/other/other.kicad_pro"])
async def test_a_design_that_is_no_source_records_nothing(world: World, path: str | None) -> None:
    await world.seed(path)
    assert await world.tools(Companion(answer()))[SIMULATE].invoke(ARGS) == answer()
    assert await world.results() == []


async def test_a_tried_value_is_never_recorded_as_the_designs_own(world: World) -> None:
    await world.seed()
    tried = {**ARGS, "bench": {"values": {"R1": "1k"}}}
    assert await world.tools(Companion(answer()))[SIMULATE].invoke(tried) == answer()
    assert await world.results() == []


async def test_another_projects_design_of_the_same_name_is_never_written(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    ours, theirs = World(engine, tmp_path / "a"), World(engine, tmp_path / "b")
    await ours.seed(None)
    await theirs.seed()
    await ours.tools(Companion(answer()))[SIMULATE].invoke(ARGS)
    assert await ours.results() == []


async def test_a_run_that_cannot_be_recorded_still_answers(world: World) -> None:
    await world.seed()
    odd = answer(leaves_out=[" "], not_simulated="nonsense")
    assert await world.tools(Companion(odd))[SIMULATE].invoke(ARGS) == odd
    assert await world.results() == []


async def test_sol_is_never_offered_or_given_the_samples(world: World) -> None:
    companion = Companion(answer())
    tool = world.tools(companion)[SIMULATE]
    assert set(tool.descriptor.params["properties"]) == {"schematic_path"}
    assert "trace" not in await tool.invoke({**ARGS, "include_trace": True})
    assert companion.calls == [ARGS]


# ── the chart ───────────────────────────────────────────────────────────────────────────────


async def test_the_chart_is_an_artifact_of_the_project_and_streams_as_one(world: World) -> None:
    await world.seed()
    companion = Companion(answer())
    value = await world.tools(companion)[SHOW_SIMULATION].invoke(ARGS)
    assert companion.calls[0]["include_trace"] is True
    assert value["summary"] == "1 of 3 checks pass in LTspice, schematic."
    assert value["title"] == "Simulation of divider"
    assert "points" not in json.dumps(value)
    async with world.sessions() as session:
        row = await session.scalar(select(Artifact))
    assert row is not None
    assert (row.project_id, row.media_type) == (world.project, "image/svg+xml")
    event = AgentEvent.artifact_from_result(SHOW_SIMULATION, ToolResult.success("c", value))
    assert event is not None and event.data["artifact_id"] == str(row.id)


async def test_without_a_store_there_is_no_chart_tool(world: World) -> None:
    assert set(world.tools(Companion(answer()), store=False)) == {SIMULATE}


async def test_show_it_means_the_design_simulated_last_by_this_person(world: World) -> None:
    # Live 2026-12-23: past paths are redacted, so SOL could not name the design to show.
    await world.seed()
    companion = Companion(answer())
    tools = world.tools(companion)
    with pytest.raises(ToolException, match="list_projects"):
        await tools[SHOW_SIMULATION].invoke({})
    assert companion.calls == []
    await tools["kicad.simulate_circuit"].invoke({"schematic_path": "a/a.kicad_sch"})
    await tools[SHOW_SIMULATION].invoke({})
    assert companion.calls[-1]["schematic_path"] == "a/a.kicad_sch"
    for other in ("user", "project"):
        mine = getattr(world, other)
        setattr(world, other, uuid.uuid4())
        with pytest.raises(ToolException, match="list_projects"):
            await world.tools(companion)[SHOW_SIMULATION].invoke({})
        setattr(world, other, mine)


async def test_a_design_never_simulated_says_so(world: World) -> None:
    refusal = ToolException("invalid_bench: bench is needed: none was run on this design")
    with pytest.raises(ToolException, match="none was run"):
        await world.tools(Companion(refusal))[SHOW_SIMULATION].invoke(ARGS)


async def test_nothing_simulated_is_a_reason_not_an_empty_chart(world: World) -> None:
    with pytest.raises(ToolException, match="U1 has no model"):
        await world.tools(Companion(answer(trace=None)))[SHOW_SIMULATION].invoke(ARGS)


@pytest.mark.parametrize(
    "bad",
    [
        {"series": []},
        {"series": [{"label": "x", "unit": "V", "points": [[0, float("nan")], [1, 1]]}]},
        {"series": [{"label": "x", "unit": "V", "points": [[0, 1]] * 2001}]},
        {"series": [{"label": "x", "unit": "<b>", "points": [[0, 1], [1, 1]]}]},
        {"to_s": 0.0},
        {"series": [{"label": "x", "unit": "V", "points": [[0, -1.7e308], [1, 1.7e308]]}]},
        {"from_s": -1.7e308, "to_s": 1.7e308},
    ],
)
async def test_a_malformed_trace_draws_nothing(world: World, bad: dict[str, Any]) -> None:
    with pytest.raises(ToolException, match="could not be read"):
        await world.tools(Companion(answer(trace=trace(**bad))))[SHOW_SIMULATION].invoke(ARGS)


def texts(svg: str) -> list[str]:
    return ["".join(node.itertext()) for node in ET.fromstring(svg).iter() if "text" in node.tag]


def test_the_chart_states_the_engine_the_verdicts_and_the_limits() -> None:
    shown = texts(render_waveforms(Run.model_validate(answer(trace=trace()))))
    assert "divider/divider.kicad_sch · LTspice · schematic" in shown
    assert "Fail: output level (2.5 V, wanted 3.2 V to 3.4 V)" in shown
    assert "Pass: input current (500 µA, wanted at most 1 mA)" in shown
    assert "Not simulated: sensor (U1 has no model)" in shown
    assert "Left out, no model: U1" in shown
    assert {"min 3.2", "max 3.4", "✕", "✓"} <= set(shown)


def test_hostile_names_stay_text_and_the_file_stays_small() -> None:
    series = [
        {"label": HOSTILE, "unit": "V", "checks": [HOSTILE], "points": [[n, n] for n in range(700)]}
    ] * 8
    checks = [{"name": HOSTILE, "status": "pass", "measure": "x", "unit": "V", "value": 1}] * 24
    run = answer(
        schematic_path=HOSTILE,
        checks=checks,
        trace={"from_s": 0, "to_s": 700, "series": series},
    )
    svg = render_waveforms(Run.model_validate(run))
    tags = {node.tag.split("}")[1] for node in ET.fromstring(svg).iter()}
    assert tags == {"svg", "style", "rect", "text", "line", "polyline"}
    assert "\u202e" not in svg and "\x07" not in svg
    assert len(svg.encode()) < MAX_SVG_BYTES


def test_a_flat_line_and_a_flat_zero_still_draw() -> None:
    for level in (0.0, 3.3, -5.0):
        series = [{"label": "a", "unit": "V", "points": [[0, level], [1, level]]}]
        ET.fromstring(
            render_waveforms(
                Run.model_validate(
                    answer(checks=[], trace={"from_s": 0, "to_s": 1, "series": series})
                )
            )
        )


@pytest.mark.parametrize(
    "value,unit,shown",
    [(0, "V", "0 V"), (3.3, "V", "3.3 V"), (0.0005, "A", "500 µA"), (-0.02, "V", "-20 mV")],
)
def test_quantities_read_as_an_engineer_writes_them(value: float, unit: str, shown: str) -> None:
    assert quantity(value, unit) == shown


# ── the prompt ──────────────────────────────────────────────────────────────────────────────


def test_the_circuit_note_appears_only_where_the_tool_is() -> None:
    assert prompt.CIRCUIT_NOTE in prompt.system_prompt(SolMode.GUIDE, circuit=True)
    assert prompt.CIRCUIT_NOTE not in prompt.system_prompt(SolMode.GUIDE)
