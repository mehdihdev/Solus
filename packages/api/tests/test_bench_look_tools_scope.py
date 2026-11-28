"""SOLUSDEV-330 P7-13 (P7 spec 1.14; decision 17): who `bench.look` and `bench.watch` answer.

The tools execute as the member asking: a teammate's live look at the owner's camera is
`owner_only` and the owner's app is never asked; another team's session, run and finding ids, a
finding about a camera hidden from the asker and another person's watch all answer `not_found`
alike, with no word of what they hold. Registration follows 1.14: `bench.look` beside the run
reads for any person with the look scheduler and the artifact store; `bench.watch` only with the
local runner.
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from conftest import create_project, create_team
from solus_api.agent.runtime import build_sol_registry
from solus_api.agent.tools.bench_registration import register_bench_tools
from solus_api.agent.tools.bench_tool_types import BENCH_LOOK_TOOLS, LOOK, WATCH
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.livebench.bench_subject_types import BenchDeps
from solus_api.livebench.looks.look_types import LOOK_WORDS
from test_bench_look_tools import _tblt_call, _tblt_value
from test_look_notes import _TLN_SEES, _TLN_WHAT, _tln_live, _tln_run, _TlnBench, _TlnSpy
from test_look_scheduler import _TlscRig, tlsc
from test_run_subject import _hide

__all__ = ["tlsc"]  # the rig's fixture, used here by name

_TBLTS_NOT_FOUND = {
    "looked": False, "at": None, "stills": 0, "sees": None, "finding_id": None,
    "note": LOOK_WORDS["not_found"],
}  # fmt: skip


def _tblts_bench(rig: _TlscRig) -> _TlnBench:
    store = _TlnSpy(rig.app.state.artifact_store)
    return _TlnBench(rig.team, rig.robot, rig.cam1, rig.encoder, store)


async def _tblts_other_team(rig: _TlscRig) -> uuid.UUID:
    """Bob's own team and project, where Alice is no member."""
    team = await create_team(rig.client, rig.bob, name="Other Team")
    project = await create_project(rig.client, rig.bob, team["id"])
    return uuid.UUID(project["id"])


async def _tblts_as_other_team(
    rig: _TlscRig, project: uuid.UUID, tool: str, args: dict[str, Any]
) -> dict[str, Any]:
    """Bob, in his own team's project, asking for ids of Alice's team."""
    return _tblt_value(await _tblt_call(rig, tool, args, user=rig.bob_id, project=project))


# ---------------------------------------------------------------------------- the owner's camera


async def test_a_teammates_live_look_is_owner_only_and_the_owners_app_is_never_asked(
    tlsc: _TlscRig,
) -> None:
    session = await tlsc.started(tlsc.alice, tlsc.cam1)

    value = _tblt_value(
        await _tblt_call(tlsc, LOOK, {"session_id": str(session)}, user=tlsc.bob_id)
    )
    watched = _tblt_value(
        await _tblt_call(tlsc, WATCH, {"session_id": str(session), "seconds": 10}, user=tlsc.bob_id)
    )

    assert value["looked"] is False and value["note"] == LOOK_WORDS["owner_only"]
    assert watched["watch_id"] is None and watched["note"] == LOOK_WORDS["owner_only"]
    assert tlsc.broker.asks == [] and tlsc.gateway.calls == [] and tlsc.calls(session) == {}


async def test_another_teams_session_run_and_finding_ids_are_not_found(tlsc: _TlscRig) -> None:
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    bench = _tblts_bench(tlsc)
    async with tlsc.maker() as db:
        look = await _tln_live(db, bench)
        run = await _tln_run(db, tlsc.app, bench)
    theirs = await _tblts_other_team(tlsc)

    asks: list[tuple[str, dict[str, Any]]] = [
        (LOOK, {"session_id": str(session)}),
        (LOOK, {"run_id": str(run), "at_ms": 0}),
        (LOOK, {"finding_id": str(look.finding)}),
    ]
    for tool, args in asks:
        assert await _tblts_as_other_team(tlsc, theirs, tool, args) == _TBLTS_NOT_FOUND, args
    started = await _tblts_as_other_team(
        tlsc, theirs, WATCH, {"session_id": str(session), "seconds": 10}
    )
    assert started["watch_id"] is None and started["note"] == LOOK_WORDS["not_found"]
    assert tlsc.broker.asks == [] and tlsc.gateway.calls == []


async def test_a_finding_about_a_camera_hidden_from_the_asker_is_not_found_and_says_nothing(
    tlsc: _TlscRig,
) -> None:
    bench = _tblts_bench(tlsc)
    async with tlsc.maker() as db:
        look = await _tln_live(db, bench)
        mine = _tblt_value(await _tblt_call(tlsc, LOOK, {"finding_id": str(look.finding)}))
        await _hide(db, tlsc.alice_id, tlsc.cam1)

    value = _tblt_value(
        await _tblt_call(tlsc, LOOK, {"finding_id": str(look.finding)}, user=tlsc.bob_id)
    )

    assert mine["sees"] == _TLN_SEES  # the onboarder still reads it
    assert value == _TBLTS_NOT_FOUND
    text = json.dumps(value)
    assert _TLN_SEES not in text and _TLN_WHAT not in text and str(look.finding) not in text


async def test_another_persons_watch_is_not_found(tlsc: _TlscRig) -> None:
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    started = _tblt_value(
        await _tblt_call(tlsc, WATCH, {"session_id": str(session), "seconds": 10})
    )
    status = {"watch_id": started["watch_id"]}

    theirs = _tblt_value(await _tblt_call(tlsc, WATCH, status, user=tlsc.bob_id))
    unknown = _tblt_value(await _tblt_call(tlsc, WATCH, {"watch_id": str(uuid.uuid4())}))

    for value in (theirs, unknown):
        assert value["running"] is False and value["looks"] == 0 and value["sees"] == []
        assert value["note"] == LOOK_WORDS["not_found"]
    assert _tblt_value(await _tblt_call(tlsc, WATCH, status))["running"] is True


# ---------------------------------------------------------------------------- registration


def _tblts_deps(**over: Any) -> BenchDeps:
    values: dict[str, Any] = {
        "local": None, "settings": SimpleNamespace(artifact_ttl_seconds=60, app_env="dev"),
        "manager": MagicMock(), "captures": MagicMock(), "artifacts": MagicMock(), "hub": None,
        "looks": MagicMock(),
    }  # fmt: skip
    return BenchDeps(**{**values, **over})


def _tblts_names(deps: BenchDeps, hardware_local: Any | None) -> set[str]:
    registry = ToolRegistry()
    register_bench_tools(
        registry, MagicMock(), uuid.uuid4(), user_id=uuid.uuid4(), deps=deps,
        hardware_local=hardware_local,
    )  # fmt: skip
    return {row.name for row in registry.list() if row.name in BENCH_LOOK_TOOLS}


def test_look_registers_for_any_person_and_watch_only_with_the_local_runner() -> None:
    deps = _tblts_deps()

    assert _tblts_names(deps, None) == {LOOK}
    assert _tblts_names(deps, object()) == {LOOK, WATCH}
    assert isinstance(deps.looks, MagicMock) and deps.looks.mock_calls == []


@pytest.mark.parametrize("hardware_local", [None, object()], ids=["hosted", "local"])
def test_without_the_looks_neither_registers(hardware_local: Any | None) -> None:
    assert _tblts_names(_tblts_deps(looks=None), hardware_local) == set()


def test_without_the_artifact_store_no_look_registers() -> None:
    assert _tblts_names(_tblts_deps(artifacts=None), None) == set()
    assert _tblts_names(_tblts_deps(artifacts=None), object()) == {WATCH}


def test_without_a_person_neither_registers() -> None:
    registry = build_sol_registry(MagicMock(), uuid.uuid4(), bench=_tblts_deps())
    assert {row.name for row in registry.list()} & set(BENCH_LOOK_TOOLS) == set()
