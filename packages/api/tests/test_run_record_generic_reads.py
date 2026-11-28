"""SOLUSDEV-330 P5b (card P5B-01): a bench run's stored fields are read only through the run routes.

The generic graph reads (`GET /entities`, `GET /entities/{id}`, `GET /graph`, SOL's `get_entity`
and the graph context) answer a `bench_run` with its `summary` cut to six public keys and no
other attr, for every viewer, its recorder included (docs/api/bench-runs.md, "Per viewer", "A
run record in the generic graph reads"). A machine's owner-only rule and every other kind are
unchanged; the stored record keeps every key."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from conftest import BOB, add_member, create_project, create_team, me
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.agent.tools import ToolCall, ToolRegistry, build_get_entity_tool
from solus_api.graph import kinds
from solus_api.graph.neighborhood import Neighborhood, model_facing_attrs, to_graph_context
from solus_api.graph.read_scope import (
    RUN_PUBLIC_SUMMARY,
    GraphReadScope,
    bind_scope,
    public_run_attrs,
)
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunManifest, RunSummary
from solus_api.livebench.runs.recording_types import (
    RunRecording,
    RunWriteUp,
    WriteUpBlocks,
    WriteUpLine,
)
from solus_api.models import Domain, GraphEntity, utcnow
from solus_api.schemas import serialize_entity
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

#: every key a run's stored record holds that a generic read must not answer
_RRG_WITHHELD = (
    "recording",
    "write_up",
    "sensor_ids",
    "manifest_ids",
    "subject_ids",
    "subject_roots",
    "subject_key",
    "recorded_by",
    "created_by",
    "checkpoint_id",
)
_RRG_SUMMARY = {
    "id": "6f1e0c2a-0000-4000-8000-000000000001",
    "name": "Sweep",
    "origin": "live",
    "status": "completed",
    "started_at": "2026-11-22T10:00:00Z",
    "ended_at": "2026-11-22T10:01:00Z",
    "robot_id": "6f1e0c2a-0000-4000-8000-000000000002",
    "subject": {"kind": "robot", "part_ids": ["6f1e0c2a-0000-4000-8000-000000000003"]},
    "packet_count": 40,
    "drop_count": 2,
    "artifact_id": "6f1e0c2a-0000-4000-8000-000000000004",
}


def _rrg_record_attrs() -> dict[str, Any]:
    return {
        "summary": dict(_RRG_SUMMARY),
        "recording": {"mode": "full", "sensor_bytes": 512},
        "write_up": {"state": "written"},
        "sensor_ids": ["6f1e0c2a-0000-4000-8000-000000000005"],
        "manifest_ids": ["6f1e0c2a-0000-4000-8000-000000000006"],
        "subject_ids": ["6f1e0c2a-0000-4000-8000-000000000003"],
        "subject_roots": ["6f1e0c2a-0000-4000-8000-000000000002"],
        "subject_key": "robot:6f1e0c2a",
        "recorded_by": "6f1e0c2a-0000-4000-8000-000000000007",
        "real_sessions": True,
        "recorder_only": True,
        "checkpoint_id": "6f1e0c2a-0000-4000-8000-000000000008",
        "in_graph": True,
    }


def _rrg_public(summary: dict[str, Any]) -> dict[str, Any]:
    return {"summary": {key: summary[key] for key in RUN_PUBLIC_SUMMARY if key in summary}}


def _rrg_entity(kind: str, attrs: dict[str, Any]) -> GraphEntity:
    return GraphEntity(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        kind=kind,
        domain=Domain.PROJECT,
        origin="system",
        name="r",
        attrs=attrs,
    )


# ------------------------------------------------------------------ the pure rule


def test_the_public_summary_is_the_six_keys() -> None:
    assert RUN_PUBLIC_SUMMARY == ("id", "name", "origin", "status", "started_at", "ended_at")


def test_a_run_answers_only_its_summarys_six_keys() -> None:
    attrs = _rrg_record_attrs()

    public = public_run_attrs(attrs)

    assert public == {"summary": {key: _RRG_SUMMARY[key] for key in RUN_PUBLIC_SUMMARY}}
    assert attrs == _rrg_record_attrs()  # the stored attrs are not touched


def test_a_summary_key_the_record_lacks_stays_absent() -> None:
    public = public_run_attrs({"summary": {"id": "x", "status": "running", "packet_count": 3}})

    assert public == {"summary": {"id": "x", "status": "running"}}


def test_a_malformed_record_answers_nothing_and_does_not_raise() -> None:
    assert public_run_attrs({}) == {}
    assert public_run_attrs({"recording": {"mode": "full"}}) == {}
    assert public_run_attrs({"summary": None, "write_up": {}}) == {}
    assert public_run_attrs({"summary": ["id", "name"]}) == {}
    assert public_run_attrs({"summary": "Sweep"}) == {}


def test_the_model_facing_attrs_of_a_run_are_the_public_ones() -> None:
    assert model_facing_attrs(kinds.BENCH_RUN, _rrg_record_attrs()) == _rrg_public(_RRG_SUMMARY)


def test_a_machines_model_facing_rule_is_unchanged() -> None:
    attrs = {"hostname": "box", "recent_commands": [{"command": "ls"}], "devices": [], "x": 1}

    assert model_facing_attrs(kinds.MACHINE, attrs) == {"hostname": "box", "x": 1}


def test_another_kinds_attrs_are_untouched_whatever_their_keys() -> None:
    attrs = {"recording": {"a": 1}, "write_up": "w", "summary": {"packet_count": 3}, "pins": 8}

    assert model_facing_attrs(kinds.PART, attrs) == attrs
    assert serialize_entity(_rrg_entity(kinds.PART, attrs))["properties"] == attrs


def test_the_entity_serializer_answers_a_run_with_the_public_attrs_only() -> None:
    entity = _rrg_entity(kinds.BENCH_RUN, _rrg_record_attrs())

    assert serialize_entity(entity)["properties"] == _rrg_public(_RRG_SUMMARY)
    assert entity.attrs == _rrg_record_attrs()


def test_the_entity_serializer_answers_a_malformed_run_with_nothing() -> None:
    entity = _rrg_entity(kinds.BENCH_RUN, {"recording": {"mode": "full"}})

    assert serialize_entity(entity)["properties"] == {}


def test_the_entity_serializer_keeps_a_machines_owner_only_rule() -> None:
    attrs = {"hostname": "box", "owner_user_id": str(uuid.uuid4()), "dismissed": ["d"]}
    entity = _rrg_entity(kinds.MACHINE, attrs)

    assert serialize_entity(entity)["properties"] == {
        "hostname": "box",
        "owner_user_id": attrs["owner_user_id"],
    }


def test_the_graph_context_answers_a_run_with_the_public_attrs_only() -> None:
    run = _rrg_entity(kinds.BENCH_RUN, _rrg_record_attrs())
    part = _rrg_entity(kinds.PART, {"recording": {"a": 1}})

    context = to_graph_context(Neighborhood(entities=[run, part], edges=[], truncated=False))

    by_kind = {entity.kind: entity.attrs for entity in context.entities}
    assert by_kind[kinds.BENCH_RUN] == _rrg_public(_RRG_SUMMARY)
    assert by_kind[kinds.PART] == {"recording": {"a": 1}}


# ------------------------------------------------------------------ the routes and SOL's read


class _RrgRig:
    def __init__(self, project: str, alice: uuid.UUID, bob: uuid.UUID, run: uuid.UUID) -> None:
        self.project, self.alice, self.bob, self.run = project, alice, bob, run

    @property
    def project_id(self) -> uuid.UUID:
        return uuid.UUID(self.project)

    def url(self, *parts: str) -> str:
        return "/".join((f"/api/v1/projects/{self.project}", *parts))


def _rrg_write_up() -> RunWriteUp:
    return RunWriteUp(
        state="written",
        sol_mode="expert",
        generated_at=utcnow(),
        model_made=False,
        plan_digest="a" * 64,
        blocks=WriteUpBlocks(what_happened=[WriteUpLine(text="arm: 2 signals.")], findings=[]),
    )


async def _rrg_run(db: AsyncSession, app: FastAPI, project: uuid.UUID, alice: uuid.UUID) -> Any:
    """A finished run of a robot in the graph, recorded by Alice, saved as a capture saves it,
    with its recording and its write-up."""
    robot = GraphEntity(
        project_id=project,
        kind=kinds.PHYSICAL_ROBOT,
        domain=Domain.ELECTRICAL,
        origin="manual",
        name="arm",
    )
    db.add(robot)
    await db.flush()
    started = utcnow() - timedelta(minutes=1)
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=robot.id,
        name="Sweep",
        origin="live",
        status="completed",
        started_at=started,
        ended_at=started + timedelta(seconds=30),
    )
    record = run_store.new_record(project, info, alice)
    db.add(record)
    await db.flush()
    await run_store.save(
        db,
        app.state.artifact_store,
        record,
        info,
        RunManifest(robot_id=robot.id, started_at=started),
        alice,
        final=True,
        recording=RunRecording(mode="full", bytes=4096, written=40, sensor_bytes=512),
        write_up=_rrg_write_up(),
    )
    await db.commit()
    return info


async def _rrg_rig(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> _RrgRig:
    alice = uuid.UUID((await me(client, alice_headers))["id"])
    bob = uuid.UUID((await me(client, bob_headers))["id"])
    team = await create_team(client, alice_headers)
    project = await create_project(client, alice_headers, team["id"])
    await add_member(client, alice_headers, bob_headers, BOB, team["id"])
    info = await _rrg_run(db, app, uuid.UUID(project["id"]), alice)
    return _RrgRig(project["id"], alice, bob, info.id)


async def _rrg_stored(db: AsyncSession, run: uuid.UUID) -> dict[str, Any]:
    row = await db.scalar(
        select(GraphEntity.attrs)
        .where(GraphEntity.id == run)
        .execution_options(populate_existing=True)
    )
    assert isinstance(row, dict)
    return row


async def _rrg_get(client: AsyncClient, url: str, headers: dict[str, str]) -> Any:
    response = await client.get(url, headers=headers, params=None)
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def _rrg_sol(
    engine: AsyncEngine, rig: _RrgRig, viewer: uuid.UUID, entity: uuid.UUID
) -> dict[str, Any]:
    registry = ToolRegistry()
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    registry.register(build_get_entity_tool(sessions, rig.project_id))
    with bind_scope(GraphReadScope(rig.project_id, viewer_id=viewer)):
        result = await registry.invoke(ToolCall(tool="get_entity", args={"entity_id": str(entity)}))
    assert result.ok is True and result.value is not None, result
    attrs: dict[str, Any] = result.value["attrs"]
    return attrs


async def _rrg_generic_reads(
    client: AsyncClient,
    engine: AsyncEngine,
    rig: _RrgRig,
    headers: dict[str, str],
    viewer: uuid.UUID,
) -> list[dict[str, Any]]:
    """The run's attrs as each generic read answers them to one viewer."""
    run = str(rig.run)
    listed = await _rrg_get(client, rig.url("entities") + "?type=bench_run", headers)
    detail = await _rrg_get(client, rig.url("entities", run), headers)
    graph = await _rrg_get(client, rig.url("graph") + f"?root={run}&depth=0", headers)
    return [
        next(row["properties"] for row in listed if row["id"] == run),
        detail["properties"],
        next(row["properties"] for row in graph["entities"] if row["id"] == run),
        await _rrg_sol(engine, rig, viewer, rig.run),
    ]


async def test_every_generic_read_answers_a_run_with_its_public_summary_to_every_viewer(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    rig = await _rrg_rig(client, app, db, alice_headers, bob_headers)
    stored = await _rrg_stored(db, rig.run)
    expected = _rrg_public(stored["summary"])
    assert expected["summary"]["name"] == "Sweep" and len(expected["summary"]) == 6

    for headers, viewer in ((alice_headers, rig.alice), (bob_headers, rig.bob)):
        reads = await _rrg_generic_reads(client, engine, rig, headers, viewer)

        assert reads == [expected] * 4
        for attrs in reads:
            assert not set(_RRG_WITHHELD) & set(attrs)
    assert {"recording", "write_up", "sensor_ids", "recorded_by"} <= set(stored)
    assert await _rrg_stored(db, rig.run) == stored  # nothing is migrated or rewritten


async def test_the_run_routes_still_answer_the_run_whole(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    rig = await _rrg_rig(client, app, db, alice_headers, bob_headers)

    for headers in (alice_headers, bob_headers):
        detail = await _rrg_get(client, rig.url("bench", "runs", str(rig.run)), headers)

        assert detail["recording"]["bytes"] == 4096
        assert detail["write_up"]["blocks"]["what_happened"][0]["text"] == "arm: 2 signals."
        listed = await _rrg_get(client, rig.url("bench", "runs"), headers)
        assert str(rig.run) in {row["id"] for row in listed["runs"]}


async def test_a_malformed_run_record_answers_empty_attrs_and_no_error(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    rig = await _rrg_rig(client, app, db, alice_headers, bob_headers)
    broken = GraphEntity(
        project_id=rig.project_id,
        kind=kinds.BENCH_RUN,
        domain=Domain.PROJECT,
        origin="system",
        name="broken",
        attrs={"recording": {"mode": "full"}, "write_up": {"state": "written"}},
    )
    db.add(broken)
    await db.commit()

    for headers, viewer in ((alice_headers, rig.alice), (bob_headers, rig.bob)):
        detail = await _rrg_get(client, rig.url("entities", str(broken.id)), headers)

        assert detail["properties"] == {}
        assert await _rrg_sol(engine, rig, viewer, broken.id) == {}
