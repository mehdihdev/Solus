"""SOLUSDEV-330 P6-13: a recording with no part mapped to it is never a baseline (P6 spec 1.12).

Its subject hashes the empty part list, so `plan_baseline` refuses it before it reads the
manifest: `409 nothing_to_baseline`, through the route and through `bench.set_baseline`. A
recording with a mapped part plans as any run; a live run is unchanged."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.recordings.import_filing import file_recording
from solus_api.livebench.recordings.recording_mapping import ROS2_ALIAS_TAG
from solus_api.models import Domain, GraphEntity, User
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_baseline_setting import _bls_part_subject, _bls_plan, _bls_values, _BlsChannels
from test_bench_baseline_card import _bbc_unparked, _BbcRig
from test_import_filing import _tif_convert
from test_in_graph import _team

_TRBR_MESSAGE = "A recording with no part mapped to it cannot be a baseline."
_TRBR_CAMERA = "/camera/image_raw"


@pytest.fixture
async def rig(
    client: AsyncClient, app: FastAPI, db: AsyncSession, engine: AsyncEngine,
    alice_headers: dict[str, str], bob_headers: dict[str, str],
) -> _BbcRig:  # fmt: skip
    team = await _team(client, alice_headers, bob_headers)
    await db.execute(update(User).values(data_collection_consent=True))
    await db.commit()
    owner = await db.get(User, team.alice_id, populate_existing=True)
    assert owner is not None
    return _BbcRig(team, async_sessionmaker(engine, expire_on_commit=False), app, owner)


async def _trbr_filed(rig: _BbcRig, tmp_path: Path) -> uuid.UUID:
    """The plain fixture converted and filed by Alice, with no robot."""
    run_id, converted = await _tif_convert(tmp_path)
    await file_recording(
        rig.maker, rig.app.state.artifact_store, project_id=rig.project, user_id=rig.alice,
        run_id=run_id, name="bench_mcap_plain.mcap", robot_id=None, source_bytes=1_377_584,
        converted=converted,
    )  # fmt: skip
    return run_id


def _trbr_url(rig: _BbcRig, run_id: uuid.UUID) -> str:
    return f"/api/v1/projects/{rig.project}/bench/runs/{run_id}/baseline"


async def test_a_recording_with_no_mapped_part_is_refused_through_the_route(
    rig: _BbcRig, client: AsyncClient, alice_headers: dict[str, str], tmp_path: Path
) -> None:
    run_id = await _trbr_filed(rig, tmp_path)
    refused = await client.post(_trbr_url(rig, run_id), headers=alice_headers)
    assert refused.status_code == 409, refused.text
    error = refused.json()["error"]
    assert (error["code"], error["message"]) == ("nothing_to_baseline", _TRBR_MESSAGE)


async def test_a_recording_with_no_mapped_part_is_refused_by_set_baseline_before_a_card(
    rig: _BbcRig, tmp_path: Path
) -> None:
    run_id = await _trbr_filed(rig, tmp_path)
    parked = await rig.park(rig.alice, {"run_id": str(run_id)})
    assert _bbc_unparked(parked, ToolErrorCode.UNAVAILABLE) == _TRBR_MESSAGE


async def test_the_refusal_comes_before_any_read_of_the_manifest(
    rig: _BbcRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = await _trbr_filed(rig, tmp_path)

    async def never(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the manifest was read")

    monkeypatch.setattr("solus_api.livebench.runs.store.load", never)
    with (
        bind_scope(GraphReadScope(rig.project, viewer_id=rig.alice)),
        pytest.raises(APIError) as refused,
    ):
        await _bls_plan(db, rig.app, rig.project, rig.alice, run_id)
    assert (refused.value.status_code, refused.value.code) == (409, "nothing_to_baseline")


async def test_a_recording_with_a_mapped_part_plans_as_any_run(
    rig: _BbcRig, db: AsyncSession, tmp_path: Path
) -> None:
    alias = {"sim_aliases": [{"provider": ROS2_ALIAS_TAG, "device_id": _TRBR_CAMERA}]}
    camera = GraphEntity(
        project_id=rig.project, kind=kinds.PART, domain=Domain.PROJECT, origin="manual",
        name="Camera", attrs=alias,
    )  # fmt: skip
    db.add(camera)
    await db.commit()
    run_id = await _trbr_filed(rig, tmp_path)
    with bind_scope(GraphReadScope(rig.project, viewer_id=rig.alice)):
        plan = await _bls_plan(db, rig.app, rig.project, rig.alice, run_id)
    assert [part.part_id for part in plan.parts] == [camera.id]
    assert plan.run.id == run_id


async def test_a_live_run_is_unchanged(rig: _BbcRig, db: AsyncSession) -> None:
    part = GraphEntity(
        project_id=rig.project, kind=kinds.PART, domain=Domain.ELECTRICAL, origin="manual",
        name="Lone board",
    )  # fmt: skip
    db.add(part)
    await db.commit()
    channels: _BlsChannels = {"a0": (["V"], _bls_values(25))}
    info = await rig.recorded(db, _bls_part_subject(part.id), {part.id: ("usb:LONE", channels)})
    with bind_scope(GraphReadScope(rig.project, viewer_id=rig.alice)):
        plan = await _bls_plan(db, rig.app, rig.project, rig.alice, info.id)
    assert [one.part_id for one in plan.parts] == [part.id]
