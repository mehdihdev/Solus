"""SOLUSDEV-330 P9-08 — the companion's part of `GET /bench/simulation` (spec 1.11).

With a bridge session, the route reads the caller's simulators and scene files through their own
READ tools (here fakes standing in for the owned wrappers), under one wall. Companion results are
untrusted data: bad paths are dropped and counted, rows past 500 are counted, ownership claims are
ignored, a hung tool ends the companion's share at the wall, a failing list tool answers no files
for its provider only, and nothing of a result is logged. No writer is reachable from the module,
and `sim.available` answers for itself exactly as it did.
"""

from __future__ import annotations

import ast
import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from conftest import BOB, add_member, create_project, create_team, me
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.agent.tools import ToolRegistry
from solus_api.agent.tools.gazebo_models import WRITERS as GAZEBO_WRITERS
from solus_api.agent.tools.isaac_models import PUBLIC_MODELS as ISAAC_TOOLS
from solus_api.agent.tools.isaac_models import READ_ONLY as ISAAC_READS
from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
from solus_api.agent.tools.sim_available import SimAvailability
from solus_api.agent.tools.tool import InProcessTool, ToolException
from solus_api.bridge.registry import BridgeSession
from solus_api.livebench.sim_panel_types import MAX_FILE_ROWS
from solus_api.routers import bench_simulation
from solus_api.simulation.sessions_ledger import SessionsLedger
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

_TBSC_EMPTY_ARGS = {"type": "object", "properties": {}, "additionalProperties": False}
_TBSC_OFFLINE = "The companion is offline (bridge offline)."
_TBSC_HANG = object()
_TBSC_READS = ("gazebo.probe", "gazebo.list_worlds", "isaac.probe", "isaac.list_stages")
_TBSC_WRITERS = ("gazebo.open_world", "gazebo.spawn", "isaac.start", "isaac.open_stage")


@dataclass
class _TbscFork:
    """Fake owned tools: each answers from `answers` (a value, an exception, or a hang)."""

    answers: dict[str, Any] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)

    def tool(self, name: str) -> InProcessTool:
        async def handler(_args: dict[str, Any]) -> Any:
            self.calls.append(name)
            answer = self.answers.get(name, {"ok": True})
            if isinstance(answer, BaseException):
                raise answer
            if answer is _TBSC_HANG:
                await asyncio.Event().wait()
            return answer

        descriptor = ToolDescriptor(
            name=name, description="fake", params=_TBSC_EMPTY_ARGS, returns={}
        )
        return InProcessTool(descriptor, handler)

    def tools(self, server: str) -> list[InProcessTool]:
        names = [n for n in (*_TBSC_READS, *_TBSC_WRITERS) if n.startswith(server + ".")]
        return [self.tool(n) for n in names]


@dataclass(frozen=True)
class _TbscSetup:
    route: str
    team: str
    project: uuid.UUID
    alice: uuid.UUID
    fork: _TbscFork
    maker: async_sessionmaker[AsyncSession]


def _tbsc_builder(fork: _TbscFork, server: str, scope: tuple[uuid.UUID, ...]) -> Any:
    def build(
        _maker: Any,
        project_id: uuid.UUID,
        _bridge: Any,
        user_id: uuid.UUID,
        team_id: uuid.UUID,
        _cap: int,
        **_kwargs: Any,
    ) -> list[InProcessTool]:
        assert (user_id, team_id, project_id) == scope
        return fork.tools(server)

    return build


async def _tbsc_setup(
    client: AsyncClient,
    headers: dict[str, str],
    app: FastAPI,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    answers: dict[str, Any],
) -> _TbscSetup:
    user = await me(client, headers)
    team = await create_team(client, headers, "Companion team")
    project = await create_project(client, headers, team["id"], "Companion")
    scope = (uuid.UUID(user["id"]), uuid.UUID(team["id"]), uuid.UUID(project["id"]))
    current = SimpleNamespace(
        scope=scope, session_id="companion-1", token_exp=datetime.now(UTC) + timedelta(seconds=60)
    )
    app.state.bridge_sessions.bind(cast(BridgeSession, current))
    fork = _TbscFork(answers=answers)
    for server in ("gazebo", "isaac"):
        builder = _tbsc_builder(fork, server, scope)
        monkeypatch.setattr(bench_simulation, f"_owned_{server}_tools", builder)
    return _TbscSetup(
        route=f"/api/v1/projects/{project['id']}/bench/simulation",
        team=team["id"],
        project=scope[2],
        alice=scope[0],
        fork=fork,
        maker=async_sessionmaker(engine, expire_on_commit=False),
    )


async def _tbsc_read(client: AsyncClient, setup: _TbscSetup, headers: dict[str, str]) -> Any:
    response = await client.get(setup.route, headers=headers)
    assert response.status_code == 200, response.text
    assert not set(setup.fork.calls) & set(_TBSC_WRITERS)
    return response.json()["data"]


def _tbsc_worlds(*paths: Any, roots: Any = 1) -> dict[str, Any]:
    return {"ok": True, "roots": roots, "worlds": [{"path": p} for p in paths], "running": []}


def _tbsc_stages(*paths: Any, roots: Any = 1) -> dict[str, Any]:
    return {"ok": True, "roots": roots, "stages": [{"path": p} for p in paths]}


def _tbsc_availability(setup: _TbscSetup) -> SimAvailability:
    registry = ToolRegistry()
    for name in ("gazebo.probe", "isaac.probe"):
        registry.register(setup.fork.tool(name))
    return SimAvailability(
        setup.maker,
        setup.project,
        user_id=setup.alice,
        settings=None,
        registry=registry,
        ledger=SessionsLedger(setup.maker),
    )


def test_the_bounds_are_the_specs() -> None:
    assert bench_simulation.READ_WALL_SECONDS == 8.0
    assert bench_simulation.NOT_SCENE_SIMULATORS == ("calculators", "ngspice")
    assert MAX_FILE_ROWS == 500


async def test_probe_rows_come_through_sim_available_unchanged_in_meaning(
    client: AsyncClient,
    alice_headers: dict[str, str],
    app: FastAPI,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = {
        "gazebo.probe": {"ok": True, "families": [], "capabilities": {"physics": "x"}},
        "isaac.probe": {"available": True, "version": "4.5.0"},
    }
    setup = await _tbsc_setup(client, alice_headers, app, engine, monkeypatch, answers)

    data = await _tbsc_read(client, setup, alice_headers)
    direct = (await _tbsc_availability(setup).handler({}))["providers"]

    assert data["companion"] == "connected"
    expected = [
        {
            "provider": row["provider"],
            "on_server": row["provider"] not in ("gazebo", "isaac"),
            "installed": row["installed"],
            "version": row["version"],
            "connected": row["connected"],
            "runnable": row["runnable_here"],
            "owned_running": row["running_sessions"]["owned"],
            "attached_running": row["running_sessions"]["attached"],
            "reason": row["reason"],
        }
        for row in direct
        if row["provider"] not in ("calculators", "ngspice")
    ]
    assert data["simulators"] == expected
    rows = {row["provider"]: row for row in data["simulators"]}
    assert rows["gazebo"]["connected"] is True and rows["isaac"]["connected"] is True
    assert rows["isaac"]["installed"] is True and rows["isaac"]["version"] == "4.5.0"
    assert "capabilities" not in str(data)


async def test_an_empty_version_from_the_companion_is_null_on_the_panel(
    client: AsyncClient,
    alice_headers: dict[str, str],
    app: FastAPI,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Untrusted companion input is normalised at the boundary: an empty version is none, as one
    past the bound is (the desktop's decode refuses an empty text and would drop the panel)."""
    answers = {
        "gazebo.probe": {"ok": True, "families": [], "capabilities": {}},
        "isaac.probe": {"available": True, "version": ""},
    }
    setup = await _tbsc_setup(client, alice_headers, app, engine, monkeypatch, answers)

    data = await _tbsc_read(client, setup, alice_headers)

    rows = {row["provider"]: row for row in data["simulators"]}
    assert rows["isaac"]["installed"] is True and rows["isaac"]["version"] is None
    assert all(row["version"] != "" for row in data["simulators"])


async def test_the_list_tools_paths_are_listed(
    client: AsyncClient,
    alice_headers: dict[str, str],
    app: FastAPI,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = {
        "gazebo.list_worlds": _tbsc_worlds("worlds/arena.sdf", "lab/v1.2/floor.world", roots=2),
        "isaac.list_stages": _tbsc_stages("stages/cell.usd", roots=1),
    }
    setup = await _tbsc_setup(client, alice_headers, app, engine, monkeypatch, answers)

    data = await _tbsc_read(client, setup, alice_headers)

    assert data["files"] == [
        {"provider": "gazebo", "ref": "worlds/arena.sdf"},
        {"provider": "gazebo", "ref": "lab/v1.2/floor.world"},
        {"provider": "isaac", "ref": "stages/cell.usd"},
    ]
    assert (data["files_more"], data["files_dropped"]) == (0, 0)
    assert data["roots"] == 2
    assert sorted(setup.fork.calls) == sorted(_TBSC_READS)


async def test_a_path_that_is_not_a_plain_relative_path_is_dropped_and_counted(
    client: AsyncClient,
    alice_headers: dict[str, str],
    app: FastAPI,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sixteen = "/".join(["d"] * 15) + "/w.sdf"
    longest = "x" * 60 + ".usd"  # one component of exactly 64 characters
    bad = (
        "../up.sdf",
        "/abs/w.sdf",
        ".hidden.sdf",
        "/".join(["d"] * 16) + "/w.sdf",
        "x" * 65 + "/w.sdf",
        "my world.sdf",
        "a\x00.sdf",
        42,
    )
    answers = {"gazebo.list_worlds": _tbsc_worlds(sixteen, *bad, "x" * 64 + "/w.sdf")}
    answers["isaac.list_stages"] = _tbsc_stages(longest, roots="three")
    setup = await _tbsc_setup(client, alice_headers, app, engine, monkeypatch, answers)

    data = await _tbsc_read(client, setup, alice_headers)

    assert [row["ref"] for row in data["files"]] == [sixteen, "x" * 64 + "/w.sdf", longest]
    assert data["files_dropped"] == len(bad)
    assert data["roots"] == 1


async def test_rows_past_500_are_counted(
    client: AsyncClient,
    alice_headers: dict[str, str],
    app: FastAPI,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = {"gazebo.list_worlds": _tbsc_worlds(*(f"w/{i}.sdf" for i in range(600)))}
    setup = await _tbsc_setup(client, alice_headers, app, engine, monkeypatch, answers)

    data = await _tbsc_read(client, setup, alice_headers)

    assert len(data["files"]) == 500 and data["files"][-1]["ref"] == "w/499.sdf"
    assert (data["files_more"], data["files_dropped"]) == (100, 0)


async def test_a_result_claiming_ownership_changes_nothing(
    client: AsyncClient,
    alice_headers: dict[str, str],
    app: FastAPI,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    claim = {"owned": True, "owner": "sol"}
    worlds = {**_tbsc_worlds(), **claim, "worlds": [{"path": "w.sdf", **claim}]}
    answers = {"gazebo.list_worlds": worlds, "gazebo.probe": {"ok": True, **claim}}
    setup = await _tbsc_setup(client, alice_headers, app, engine, monkeypatch, answers)

    data = await _tbsc_read(client, setup, alice_headers)

    assert data["files"] == [{"provider": "gazebo", "ref": "w.sdf"}]
    assert data["owned_world"] is None
    rows = {row["provider"]: row for row in data["simulators"]}
    assert (rows["gazebo"]["owned_running"], rows["gazebo"]["attached_running"]) == (0, 0)


async def test_a_hung_tool_ends_the_companions_share_at_the_wall(
    client: AsyncClient,
    alice_headers: dict[str, str],
    app: FastAPI,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = {"gazebo.list_worlds": _TBSC_HANG, "isaac.list_stages": _tbsc_stages("s.usd")}
    setup = await _tbsc_setup(client, alice_headers, app, engine, monkeypatch, answers)
    monkeypatch.setattr(bench_simulation, "READ_WALL_SECONDS", 0.2)

    started = time.monotonic()
    data = await _tbsc_read(client, setup, alice_headers)

    assert time.monotonic() - started < 8.5
    assert data["companion"] == "timed_out"
    assert (data["files"], data["files_more"], data["roots"]) == ([], 0, None)
    rows = {row["provider"]: row for row in data["simulators"]}
    for provider in ("gazebo", "isaac"):
        assert rows[provider]["connected"] is False
        assert rows[provider]["reason"] == _TBSC_OFFLINE


@pytest.mark.parametrize("failing", [("isaac.list_stages",), ("gazebo.list_worlds",)])
async def test_a_failing_list_tool_answers_no_files_for_its_provider_only(
    client: AsyncClient,
    alice_headers: dict[str, str],
    app: FastAPI,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    failing: tuple[str, ...],
) -> None:
    answers: dict[str, Any] = {
        "gazebo.list_worlds": _tbsc_worlds("w.sdf"),
        "isaac.list_stages": _tbsc_stages("s.usd"),
    }
    for name in failing:
        answers[name] = ToolException("no roots", code=ToolErrorCode.UNAVAILABLE)
    setup = await _tbsc_setup(client, alice_headers, app, engine, monkeypatch, answers)

    data = await _tbsc_read(client, setup, alice_headers)

    assert data["companion"] == "connected"
    left = {"gazebo.list_worlds": "isaac", "isaac.list_stages": "gazebo"}[failing[0]]
    assert [row["provider"] for row in data["files"]] == [left]
    assert data["files_dropped"] == 0


async def test_nothing_of_a_result_is_logged(
    client: AsyncClient,
    alice_headers: dict[str, str],
    app: FastAPI,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    answers = {
        "gazebo.probe": {"ok": True, "families": [{"name": "SECRETFAMILY"}]},
        "gazebo.list_worlds": _tbsc_worlds("SECRETWORLD.sdf", "../SECRETBAD.sdf"),
        "isaac.probe": ToolException("SECRETPROBE", code=ToolErrorCode.UNAVAILABLE),
        "isaac.list_stages": ToolException("SECRETSTAGE", code=ToolErrorCode.UNAVAILABLE),
    }
    setup = await _tbsc_setup(client, alice_headers, app, engine, monkeypatch, answers)
    caplog.set_level(logging.DEBUG)

    data = await _tbsc_read(client, setup, alice_headers)

    assert data["files"] == [{"provider": "gazebo", "ref": "SECRETWORLD.sdf"}]
    assert "SECRET" not in caplog.text
    assert any(str(setup.project) in record.getMessage() for record in caplog.records)


def test_only_read_tools_are_reachable_from_the_module() -> None:
    source = Path(bench_simulation.__file__).read_text()
    tree = ast.parse(source)
    writers = set(GAZEBO_WRITERS) | (set(ISAAC_TOOLS) - set(ISAAC_READS))
    named = {f"{server}.{w}" for server in ("gazebo", "isaac") for w in writers} | writers
    strings = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)}
    assert not strings & named
    attributes = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute)]
    assert not [a for a in attributes if a.attr == "invoke_stored"]
    invoked = [a.value for a in attributes if a.attr == "invoke"]
    assert all(not (isinstance(v, ast.Name) and "registry" in v.id) for v in invoked)
    assert "invoke_stored" not in source and "registry.invoke" not in source


async def test_sim_availables_own_answer_is_unchanged_by_the_read(
    client: AsyncClient,
    alice_headers: dict[str, str],
    app: FastAPI,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = {"gazebo.probe": {"ok": True}, "isaac.probe": {"available": True}}
    setup = await _tbsc_setup(client, alice_headers, app, engine, monkeypatch, answers)
    tool = _tbsc_availability(setup)
    before = (tool.descriptor, await tool.handler({}))

    await _tbsc_read(client, setup, alice_headers)

    assert (tool.descriptor, await tool.handler({})) == before
    assert any(row.get("capabilities") is not None for row in before[1]["providers"])


async def test_a_teammate_never_reaches_the_members_companion(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    app: FastAPI,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = {"gazebo.list_worlds": _tbsc_worlds("alice-only.sdf")}
    setup = await _tbsc_setup(client, alice_headers, app, engine, monkeypatch, answers)
    await me(client, bob_headers)
    await add_member(client, alice_headers, bob_headers, BOB, setup.team, role="member")

    data = await _tbsc_read(client, setup, bob_headers)

    assert data["companion"] == "not_connected" and data["files"] == []
    assert setup.fork.calls == []
