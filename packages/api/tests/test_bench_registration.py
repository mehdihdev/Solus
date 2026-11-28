"""SOLUSDEV-330 P1-18: where the `bench.*` tools register (ten with P9-10's `bench.save_test`
card beside the baseline card, P7-13's two looking tools with the look scheduler, and P6-17's
`bench.map_channel` card with the recording job runner), what the prompt says about them, and that
the registry the routes build (also on the approval path) carries the bench's deps
(docs/api/bench-tools.md)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from conftest import create_project, create_team, me
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.agent.command_auto import AUTO_TOOLS
from solus_api.agent.command_gate import COMMAND_TOOLS
from solus_api.agent.dynamic_gate import registered_tool
from solus_api.agent.execution_policy import _BRIDGE_SCHEMAS, _ONSHAPE, register_owned_routine
from solus_api.agent.modes import DIRECT_WRITE_TOOLS, ActionMode
from solus_api.agent.prompt import BENCH_NOTE, BENCH_SESSIONS_NOTE, system_prompt
from solus_api.agent.runtime import build_sol_registry
from solus_api.agent.tools.bench_registration import register_bench_tools
from solus_api.agent.tools.bench_tool_types import (
    BENCH_CARDS,
    BENCH_LOOK_TOOLS,
    BENCH_RUN_TOOLS,
    BENCH_SESSION_TOOLS,
    BENCH_TEST_TOOLS,
    LOOK,
    MAP_CHANNEL,
    SAVE_TEST,
    SET_BASELINE,
)
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.graph.live import LiveHub
from solus_api.livebench.bench_subject_types import BenchDeps
from solus_api.livebench.bench_subjects import bench_deps_of
from solus_api.models import SolMode

#: the twelve with no look scheduler and no recording job runner (P6-17's card needs the runner;
#: P9-10's `bench.save_test` needs only the hub; P9-12's `bench.run_test` and P10-17's
#: `bench.install_streamer` the local runner)
_BR_NINE = frozenset((*BENCH_SESSION_TOOLS, *BENCH_RUN_TOOLS, *BENCH_CARDS, *BENCH_TEST_TOOLS)) - {
    MAP_CHANNEL
}
#: with the look scheduler (P7-13): `bench.look` beside the run reads, `bench.watch` beside the
#: session tools; with the job runner (P6-17): `bench.map_channel` beside the baseline card
_BR_NEW_TOOLS = _BR_NINE | frozenset(BENCH_LOOK_TOOLS) | {MAP_CHANNEL}
_BR_READS = frozenset((*BENCH_RUN_TOOLS, LOOK))


class _BrUntouchable:
    """A local runner that records any attribute read: building the tools reads none."""

    def __init__(self) -> None:
        self.touched: list[str] = []

    def __getattr__(self, name: str) -> Any:
        self.touched.append(name)
        raise AttributeError(name)


def _br_deps(
    *, hub: LiveHub | None = None, local: Any | None = None, looks: Any | None = None,
    recordings: Any | None = None,
) -> BenchDeps:  # fmt: skip
    return BenchDeps(
        local=local,
        settings=SimpleNamespace(artifact_ttl_seconds=60),
        manager=MagicMock(),
        captures=MagicMock(),
        artifacts=MagicMock(),
        hub=hub,
        looks=looks,
        recordings=recordings,
    )


def _br_bench_names(registry: ToolRegistry) -> set[str]:
    return {row.name for row in registry.list() if row.name in _BR_NEW_TOOLS}


def _br_registry(**kwargs: Any) -> ToolRegistry:
    return build_sol_registry(MagicMock(), uuid.uuid4(), **kwargs)


# ---------------------------------------------------------------------------- registration


def test_without_the_local_runner_only_the_run_reads_register() -> None:
    registry = _br_registry(user_id=uuid.uuid4(), bench=_br_deps())
    looking = _br_registry(user_id=uuid.uuid4(), bench=_br_deps(looks=MagicMock()))

    assert _br_bench_names(registry) == set(BENCH_RUN_TOOLS)
    assert _br_bench_names(looking) == set(_BR_READS)


def test_with_the_hub_the_baseline_card_registers_too() -> None:
    hub = LiveHub()
    registry = _br_registry(user_id=uuid.uuid4(), bench=_br_deps(hub=hub), graph_hub=hub)

    assert _br_bench_names(registry) == {*BENCH_RUN_TOOLS, SET_BASELINE, SAVE_TEST}


def test_with_the_local_runner_all_fourteen_register_and_none_touches_the_runner() -> None:
    hub = LiveHub()
    local = _BrUntouchable()
    deps = _br_deps(hub=hub, local=local, looks=MagicMock(), recordings=MagicMock())
    registry = _br_registry(
        user_id=uuid.uuid4(), bench=deps, graph_hub=hub, hardware_local=object()
    )
    lookless = _br_registry(
        user_id=uuid.uuid4(), bench=_br_deps(hub=hub, local=local), graph_hub=hub,
        hardware_local=object(),
    )  # fmt: skip
    looking = _br_registry(
        user_id=uuid.uuid4(), bench=_br_deps(hub=hub, local=local, looks=MagicMock()),
        graph_hub=hub, hardware_local=object(),
    )  # fmt: skip

    assert _br_bench_names(registry) == set(_BR_NEW_TOOLS)
    assert len(_BR_NEW_TOOLS) == 15 and len(_BR_NINE) == 12 and SAVE_TEST in _BR_NINE
    assert _br_bench_names(lookless) == set(_BR_NINE)
    assert _br_bench_names(looking) == set(_BR_NEW_TOOLS - {MAP_CHANNEL})  # fourteen
    assert local.touched == []
    assert isinstance(deps.manager, MagicMock) and deps.manager.mock_calls == []
    assert isinstance(deps.captures, MagicMock) and deps.captures.mock_calls == []
    assert isinstance(deps.looks, MagicMock) and deps.looks.mock_calls == []
    assert isinstance(deps.recordings, MagicMock) and deps.recordings.mock_calls == []


@pytest.mark.parametrize("hardware_local", [None, object()], ids=["hosted", "local"])
def test_without_a_person_no_bench_tool_registers(hardware_local: Any | None) -> None:
    hub = LiveHub()
    deps = _br_deps(hub=hub, looks=MagicMock(), recordings=MagicMock())
    registry = _br_registry(bench=deps, graph_hub=hub, hardware_local=hardware_local)

    assert _br_bench_names(registry) == set()


def test_without_bench_deps_nothing_registers() -> None:
    registry = ToolRegistry()
    register_bench_tools(
        registry,
        MagicMock(),
        uuid.uuid4(),
        user_id=uuid.uuid4(),
        deps=None,
        hardware_local=object(),
    )
    assert registry.list() == []
    plain = _br_registry(user_id=uuid.uuid4(), hardware_local=object(), graph_hub=LiveHub())
    assert _br_bench_names(plain) == set()


def test_register_bench_tools_alone_follows_the_same_conditions() -> None:
    hub = LiveHub()
    reads = ToolRegistry()
    looks = MagicMock()
    register_bench_tools(
        reads, MagicMock(), uuid.uuid4(), user_id=uuid.uuid4(), deps=_br_deps(looks=looks),
        hardware_local=None,
    )  # fmt: skip
    full = ToolRegistry()
    register_bench_tools(
        full,
        MagicMock(),
        uuid.uuid4(),
        user_id=uuid.uuid4(),
        deps=_br_deps(hub=hub, looks=looks, recordings=MagicMock()),
        hardware_local=object(),
    )

    assert _br_bench_names(reads) == set(_BR_READS)
    assert _br_bench_names(full) == set(_BR_NEW_TOOLS)


async def test_no_bench_tool_is_on_an_auto_run_list_or_an_owned_routine() -> None:
    hub = LiveHub()
    registry = _br_registry(
        user_id=uuid.uuid4(),
        team_id=uuid.uuid4(),
        bench=_br_deps(hub=hub, looks=MagicMock(), recordings=MagicMock()),
        graph_hub=hub,
        hardware_local=object(),
    )
    lists = (AUTO_TOOLS, _ONSHAPE, set(_BRIDGE_SCHEMAS), DIRECT_WRITE_TOOLS, COMMAND_TOOLS)

    assert not any(_BR_NEW_TOOLS & set(names) for names in lists)
    for name in sorted(_BR_NEW_TOOLS):
        tool = registered_tool(registry, name)
        assert tool is not None, name
        for family in ("onshape", "machine", "command", "bridge"):
            register_owned_routine(tool, family=family)
        assert getattr(tool, "_build_authority", None) is None, name


# ---------------------------------------------------------------------------- the routes' registry


async def _br_spied_project(
    client: AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> tuple[str, list[dict[str, Any]]]:
    from solus_api.agent import runtime

    seen: list[dict[str, Any]] = []
    real = runtime.build_sol_registry

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(runtime, "build_sol_registry", spy)
    await me(client, headers)
    team = await create_team(client, headers)
    project = await create_project(client, headers, team["id"])
    return str(project["id"]), seen


async def test_the_routes_registry_carries_the_bench_deps(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, seen = await _br_spied_project(client, alice_headers, monkeypatch)
    listing = await client.get(f"/api/v1/projects/{project}/sol/tools", headers=alice_headers)

    assert listing.status_code == 200, listing.text
    assert seen and seen[-1]["bench"] == bench_deps_of(app.state)
    names = {tool["name"] for tool in listing.json()["data"]}
    assert set(BENCH_RUN_TOOLS) <= names
    assert SET_BASELINE in names


async def test_the_approval_path_rebuilds_the_registry_with_the_same_bench_deps(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, seen = await _br_spied_project(client, alice_headers, monkeypatch)
    response = await client.post(
        f"/api/v1/projects/{project}/sol/confirmations/{uuid.uuid4()}",
        headers=alice_headers,
        json={"decision": "approve"},
    )

    assert response.status_code in {200, 404}, response.text
    assert seen and seen[-1]["bench"] == bench_deps_of(app.state)


# ---------------------------------------------------------------------------- the prompt


def test_the_bench_note_follows_the_turns_bench_tools() -> None:
    both = system_prompt(SolMode.EXPERT, bench=True, bench_sessions=True, nonce="n0")
    runs = system_prompt(SolMode.EXPERT, bench=True, nonce="n0")
    plain = system_prompt(SolMode.EXPERT, nonce="n0")

    assert BENCH_NOTE in both and BENCH_SESSIONS_NOTE in both
    assert BENCH_NOTE in runs and BENCH_SESSIONS_NOTE not in runs
    assert BENCH_NOTE not in plain and BENCH_SESSIONS_NOTE not in plain
    assert "bench.start_session" not in runs and "bench.start_session" not in plain
    assert both == system_prompt(SolMode.EXPERT, bench=True, bench_sessions=True, nonce="n0")


def test_with_every_action_carded_the_sessions_note_says_listening_runs_at_once() -> None:
    carded = system_prompt(
        SolMode.EXPERT,
        action_mode=ActionMode.DO,
        bench=True,
        bench_sessions=True,
        every_action_carded=True,
        nonce="n0",
    )
    note = carded.lower()

    assert BENCH_NOTE in carded and BENCH_SESSIONS_NOTE in carded
    assert "every action parks a card" in note
    for tool in ("bench.start_session", "bench.stop_session", "bench.record"):
        assert tool in carded
    assert "run at once" in note and "also now, while every other action parks a card" in note
    assert "parks an approval first" in note


def test_the_bench_note_never_promises_a_tool_the_turn_does_not_offer() -> None:
    assert "camera" not in BENCH_NOTE.lower() and "bench.look" not in BENCH_NOTE
    assert "bench.start_session" not in BENCH_NOTE
