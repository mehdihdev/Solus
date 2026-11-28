"""SOLUSDEV-330 P7-12: model calls and looks on `BenchSessionOut` (P7 spec 1.12; decisions 17, 34).

`present_session` answers a session's `model_calls` (per `ModelCallKind`) and, for an active
`local_media` session, `looks` (`SessionLooksOut`) only to the session's owner (`mine`): every
other viewer, a teammate or anyone on a session nobody owns, reads `{}` and None, since a count of
looks would tell a teammate that SOL looked at a camera that may be hidden from them. Another
team never reaches the session at all. Only the answers built through `_presented` carry them
(the REST session reads and the local media start); `bench.start_session` and
`bench.list_sessions` build their own hand-picked rows and do not change.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from typing import Any, Final
from unittest.mock import Mock

import pytest
from conftest import bearer
from fastapi import FastAPI
from httpx import Response
from solus_api.agent.tools.bench_session_tools import register_bench_session_tools
from solus_api.agent.tools.bench_tool_types import LIST_SESSIONS, START_SESSION
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.livebench.bench_subjects import bench_deps_of, present_session
from solus_api.livebench.local_media import LOCAL_MEDIA
from solus_api.livebench.looks.look_guards import LookGuards
from solus_api.livebench.looks.look_scheduler import LookScheduler
from solus_api.livebench.looks.look_types import LOOK_SESSION_CAP, LookResult, SessionLooksOut
from solus_api.livebench.looks.still_broker import StillBroker
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_bench_session_tools import _bst_ok, _bst_twin, _BstRig
from test_bench_session_tools import bst as bst
from test_look_routes import _tlr_build, _TlrRig
from test_run_file_routes_access import _tra_own_team
from test_sessions import FakeConn, _start

#: Minted at import, so it must outlive the whole test session (a full run can pass the hour).
_TSLW_DANA = bearer(
    sub="00000000-0000-0000-0000-00000000d712",
    email="dana.lookswire@example.com",
    expires_in=86_400,
)
_TSLW_COUNTED: Final = {"look": 2, "narrator": 1}
#: what `bench.start_session` answers, and nothing more (docs/api/bench-tools.md §3)
_TSLW_START_KEYS: Final = {"session_id", "attached", "subject", "parts", "restarted", "more"}


@dataclass(frozen=True)
class _TslwBench:
    """The look routes' rig, with a scheduler whose guards the test holds."""

    rig: _TlrRig
    guards: LookGuards

    @property
    def team_id(self) -> uuid.UUID:
        return uuid.UUID(self.rig.team.team)

    async def read(self, session: uuid.UUID, headers: dict[str, str]) -> Response:
        url = self.rig.team.url("bench", "sessions", str(session))
        return await self.rig.client.get(url, headers=headers)

    async def listed(self, session: uuid.UUID, headers: dict[str, str]) -> dict[str, Any]:
        response = await self.rig.client.get(
            self.rig.team.url("bench", "sessions"), headers=headers
        )
        assert response.status_code == 200, response.text
        (row,) = [row for row in response.json()["data"] if row["id"] == str(session)]
        return dict(row)

    async def start(self, headers: dict[str, str]) -> Response:
        body = {
            "mode": "real",
            "config": {"provider": LOCAL_MEDIA, "part_ids": [str(self.rig.camera)]},
        }
        url = self.rig.team.url("bench", "sessions")
        return await self.rig.client.post(url, headers=headers, json=body)

    def counted(self, session: uuid.UUID) -> None:
        """Two looks counted on the session's guards and ledger, and one narrator call."""
        manager, project = self.rig.manager, self.rig.project
        for _ in range(_TSLW_COUNTED["look"]):
            admitted = self.guards.admit(
                bucket=session, user_id=self.rig.team.alice_id, team_id=self.team_id,
                scheduled=False,
            )  # fmt: skip
            assert admitted is None
            self.guards.finish(bucket=session, result=LookResult("looked", None, None, 1, True))
            manager.note_model_call(project, session, "look")
        manager.note_model_call(project, session, "narrator")


@pytest.fixture
async def tslw(
    client: Any,
    db: AsyncSession,
    app: FastAPI,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[_TslwBench]:
    rig = await _tlr_build(client, db, app, engine, alice_headers, bob_headers, monkeypatch)
    await rig.scheduler.aclose()
    guards = LookGuards()
    maker = async_sessionmaker(engine, expire_on_commit=False)
    scheduler = LookScheduler(Mock(), maker, InMemoryTelemetryBuffer(), guards)
    scheduler.attach(
        manager=rig.manager, media=app.state.bench_media, broker=StillBroker(),
        artifacts=app.state.artifact_store, captures=None,
    )  # fmt: skip
    monkeypatch.setattr(app.state, "bench_looks", scheduler, raising=False)
    try:
        yield _TslwBench(replace(rig, scheduler=scheduler), guards)
    finally:
        await scheduler.aclose()
        await rig.manager.aclose_all()


async def _tslw_session(bench: _TslwBench) -> uuid.UUID:
    return await bench.rig.started(bench.rig.alice)


def _tslw_looks(data: dict[str, Any], used: int) -> None:
    looks = data["looks"]
    assert looks is not None, data
    assert (looks["used"], looks["cap"], looks["cadence_s"]) == (used, LOOK_SESSION_CAP, 5)
    assert LOOK_SESSION_CAP == 40
    assert looks["test_running"] is False and looks["in_flight"] is None
    assert looks["watching"] is None and looks["note"] is None


# ---------------------------------------------------------------- the owner


async def test_the_owner_reads_the_model_calls_and_the_looks_on_both_session_reads(
    tslw: _TslwBench,
) -> None:
    session = await _tslw_session(tslw)
    tslw.counted(session)

    one = await tslw.read(session, tslw.rig.alice)
    row = await tslw.listed(session, tslw.rig.alice)

    assert one.status_code == 200, one.text
    for data in (one.json()["data"], row):
        assert data["mine"] is True
        assert data["model_calls"] == _TSLW_COUNTED
        _tslw_looks(data, used=2)


async def test_a_session_started_before_any_look_reads_no_calls(tslw: _TslwBench) -> None:
    session = await _tslw_session(tslw)

    data = (await tslw.read(session, tslw.rig.alice)).json()["data"]

    assert data["model_calls"] == {}
    _tslw_looks(data, used=0)


async def test_the_local_media_start_and_its_attach_answer_the_same_fields(
    tslw: _TslwBench,
) -> None:
    first = await tslw.start(tslw.rig.alice)
    assert first.status_code in (200, 201), first.text
    started = first.json()["data"]
    session = uuid.UUID(started["id"])
    tslw.counted(session)

    again = await tslw.start(tslw.rig.alice)

    assert started["model_calls"] == {}
    _tslw_looks(started, used=0)
    assert again.status_code in (200, 201), again.text
    attached = again.json()["data"]
    assert attached["id"] == str(session)
    assert attached["model_calls"] == _TSLW_COUNTED
    _tslw_looks(attached, used=2)


async def test_a_serial_session_reads_no_looks_and_its_owner_reads_its_calls(
    tslw: _TslwBench,
) -> None:
    serial = await _start(
        tslw.rig.manager, tslw.rig.project, FakeConn(), mode="real", provider="serial",
        owner_user_id=tslw.rig.team.alice_id,
    )  # fmt: skip
    tslw.rig.manager.note_model_call(tslw.rig.project, serial.id, "narrator")

    response = await tslw.read(serial.id, tslw.rig.alice)

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["model_calls"] == {"narrator": 1}
    assert data["looks"] is None


async def test_an_ended_camera_session_reads_no_looks_but_keeps_its_calls(
    tslw: _TslwBench,
) -> None:
    session = await _tslw_session(tslw)
    tslw.counted(session)
    await tslw.rig.manager.stop(tslw.rig.project, session)

    data = (await tslw.read(session, tslw.rig.alice)).json()["data"]

    assert data["status"] == "ended"
    assert data["model_calls"] == _TSLW_COUNTED
    assert data["looks"] is None


async def test_an_api_with_no_scheduler_answers_the_calls_and_no_looks(
    tslw: _TslwBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await _tslw_session(tslw)
    tslw.counted(session)
    monkeypatch.setattr(tslw.rig.app.state, "bench_looks", None)

    data = (await tslw.read(session, tslw.rig.alice)).json()["data"]

    assert data["model_calls"] == _TSLW_COUNTED
    assert data["looks"] is None


# ---------------------------------------------------------------- everyone else


async def test_a_teammate_reads_no_calls_and_no_looks_for_the_same_session(
    tslw: _TslwBench,
) -> None:
    session = await _tslw_session(tslw)
    tslw.counted(session)

    one = await tslw.read(session, tslw.rig.bob)
    row = await tslw.listed(session, tslw.rig.bob)
    owners = (await tslw.read(session, tslw.rig.alice)).json()["data"]

    assert one.status_code == 200, one.text
    for data in (one.json()["data"], row):
        assert data["mine"] is False
        assert data["model_calls"] == {}
        assert data["looks"] is None
    assert owners["model_calls"] == _TSLW_COUNTED  # the teammate's read changed nothing


async def test_another_team_never_reaches_the_session_nor_its_counts(tslw: _TslwBench) -> None:
    session = await _tslw_session(tslw)
    tslw.counted(session)
    team_b = await _tra_own_team(tslw.rig.client, _TSLW_DANA, "Team B wire")

    on_a = await tslw.read(session, _TSLW_DANA)
    on_b = await tslw.rig.client.get(
        team_b.url("bench", "sessions", str(session)), headers=_TSLW_DANA
    )
    listed_b = await tslw.rig.client.get(team_b.url("bench", "sessions"), headers=_TSLW_DANA)

    assert (on_a.status_code, on_b.status_code) == (404, 404)
    for response in (on_a, on_b):
        assert "model_calls" not in response.text and "looks" not in response.text
    assert listed_b.status_code == 200 and listed_b.json()["data"] == []


# ---------------------------------------------------------------- present_session


async def test_present_session_answers_the_counts_to_the_owner_only(tslw: _TslwBench) -> None:
    session = await _tslw_session(tslw)
    record = tslw.rig.manager.get(tslw.rig.project, session)
    looks = SessionLooksOut(used=1, cap=LOOK_SESSION_CAP, cadence_s=5, test_running=False)
    alice, bob = tslw.rig.team.alice_id, uuid.UUID(tslw.rig.team.bob["id"])

    def shown(viewer: uuid.UUID, owner: uuid.UUID | None) -> tuple[dict[str, int], Any]:
        out = present_session(
            record, viewer_id=viewer, owner_id=owner, recording=None,
            model_calls={"look": 1}, looks=looks,
        )  # fmt: skip
        return out.model_calls, out.looks

    assert shown(alice, alice) == ({"look": 1}, looks)
    assert shown(bob, alice) == ({}, None)
    assert shown(alice, None) == ({}, None)  # a session nobody owns is nobody's
    assert (record.model_calls, record.looks) == ({}, None)  # the record given is not touched
    bare = present_session(record, viewer_id=alice, owner_id=alice, recording=None)
    assert (bare.model_calls, bare.looks) == ({}, None)


# ---------------------------------------------------------------- the tools' rows


async def test_bench_list_sessions_rows_do_not_carry_the_counts(tslw: _TslwBench) -> None:
    session = await _tslw_session(tslw)
    tslw.counted(session)
    registry = ToolRegistry()
    maker = async_sessionmaker(tslw.rig.app.state.engine, expire_on_commit=False)
    register_bench_session_tools(
        registry, maker, tslw.rig.project, user_id=tslw.rig.team.alice_id,
        deps=bench_deps_of(tslw.rig.app.state),
    )  # fmt: skip

    listed = _bst_ok(await registry.invoke(ToolCall(tool=LIST_SESSIONS, args={})))

    (row,) = [row for row in listed["sessions"] if row["session_id"] == str(session)]
    assert row["mine"] is True
    assert "model_calls" not in row and "looks" not in row


async def test_bench_start_session_answers_its_row_unchanged(
    bst: _BstRig, db: AsyncSession
) -> None:
    twin = await _bst_twin(db, bst.project)
    first = _bst_ok(await bst.call(bst.alice, START_SESSION, {"part_ids": [str(twin.left)]}))
    bst.manager.note_model_call(bst.project, uuid.UUID(first["session_id"]), "narrator")

    again = _bst_ok(await bst.call(bst.alice, START_SESSION, {"part_ids": [str(twin.mid)]}))

    assert set(first) == set(again) == _TSLW_START_KEYS
    assert again["attached"] is True and again["session_id"] == first["session_id"]
