"""SOLUSDEV-330 P1 fixes: what a run record states of its subject
(livebench/runs/store.py; docs/api/bench-runs.md, "The record's attrs").

- `subject_ids` lists the parts the manifest recorded, also for a run whose summary names only
  its robot: a simulated routine and an import. Such a run is then found by one of its parts.
- `subject_roots` keeps every root of a rootless run, one for each part at most (256), so a run
  moves with any of its roots on Add/Remove from graph.
"""

from __future__ import annotations

import logging
import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunManifest, RunSubject, RunSummary
from solus_api.models import User, utcnow
from solus_api.services.artifacts import create_artifact
from solus_api.storage import LocalArtifactStore
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_hardware_router import _hw_project
from test_run_analysis import manifest as _fixture_run
from test_run_subject import _arm as _seeded_arm
from test_run_subject import _attrs
from test_sim_runs import ELBOW, _record, _samples
from test_sim_runs import _arm as _sim_arm


def _rra_rootless(parts: list[uuid.UUID]) -> RunSummary:
    return RunSummary(
        id=uuid.uuid4(),
        subject=RunSubject(kind="parts", part_ids=parts),
        name="Many boards",
        origin="live",
        status="completed",
        started_at=utcnow(),
    )


@pytest.mark.parametrize("count", [65, 256])
def test_a_rootless_run_keeps_a_root_for_every_part(count: int) -> None:
    parts = [uuid.uuid4() for _ in range(count)]

    record = run_store.new_record(
        uuid.uuid4(), _rra_rootless(parts), uuid.uuid4(), roots=sorted(parts)
    )

    assert len(record.attrs["subject_roots"]) == count
    assert set(record.attrs["subject_roots"]) == {str(part) for part in parts}
    assert run_store.MAX_SUBJECT_ROOTS == run_store.MAX_SUBJECT_IDS - 1 == 256


def test_roots_past_the_bound_are_cut_and_the_cut_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    parts = [uuid.uuid4() for _ in range(4)]
    roots = [uuid.uuid4() for _ in range(run_store.MAX_SUBJECT_ROOTS + 1)]
    info = _rra_rootless(parts)

    with caplog.at_level(logging.WARNING, logger=run_store.logger.name):
        record = run_store.new_record(uuid.uuid4(), info, uuid.uuid4(), roots=roots)

    kept = [str(root) for root in roots[: run_store.MAX_SUBJECT_ROOTS]]
    assert record.attrs["subject_roots"] == kept
    assert any(str(info.id) in message for message in caplog.messages)


async def test_a_save_states_the_parts_the_manifest_recorded(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    """A summary that names only its robot (a simulated routine, an import): the record and the
    saved summary take the parts from the manifest, and the run is found by one of them."""
    project = uuid.UUID((await _hw_project(client, alice_headers))[0])
    user = await db.scalar(select(User).where(User.email == "alice@example.com"))
    assert user is not None
    run: RunManifest = _fixture_run()
    assert run.robot_id is not None
    part = run.parts[0].entity_id
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=run.robot_id,
        name="Imported",
        origin="recorded",
        status="completed",
        started_at=run.started_at,
    )
    assert info.subject is not None and info.subject.part_ids == []
    record = run_store.new_record(project, info, user.id)
    db.add(record)
    await db.flush()

    await run_store.save(db, app.state.artifact_store, record, info, run, user.id, final=True)

    attrs = await _attrs(db, info.id)
    assert attrs["subject_ids"] == [str(run.robot_id), str(part)]
    assert attrs["subject_key"] == str(run.robot_id)
    assert attrs["summary"]["subject"]["part_ids"] == [str(part)]
    assert (attrs["summary"]["subject"]["kind"], attrs["summary"]["subject"]["source"]) == (
        "robot",
        "recording",
    )
    for subject in (part, run.robot_id):
        rows, _ = await run_store.list_records(
            db, project, user.id, subject=subject, limit=5, cursor=None
        )
        assert [row.id for row in rows] == [info.id]
    rows, _ = await run_store.list_records(
        db, project, user.id, subject=uuid.uuid4(), limit=5, cursor=None
    )
    assert rows == []


async def test_an_imported_robot_run_is_found_by_its_part(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project = uuid.UUID((await _hw_project(client, alice_headers))[0])
    arm = await _seeded_arm(db, project)
    user = await db.scalar(select(User).where(User.email == "alice@example.com"))
    assert user is not None
    first, second = arm.parts[0], arm.parts[1]
    run = RunManifest.model_validate(
        {
            "robot_id": arm.robot,
            "started_at": utcnow(),
            "parts": [
                {"entity_id": first, "name": "servo 1", "device_id": "fixture/1"},
                {"entity_id": second, "name": "servo 2", "device_id": "fixture/2"},
            ],
        }
    )
    artifact = await create_artifact(
        db,
        app.state.artifact_store,
        project_id=project,
        created_by=user.id,
        data=run.model_dump_json().encode(),
        media_type="application/json",
        source_tool=None,
        tool_call_id=None,
    )
    await db.commit()
    url = f"/api/v1/projects/{project}/bench/runs"
    body = {
        "robot_id": str(arm.robot),
        "artifact_id": str(artifact.id),
        "name": "Imported sweep",
        "origin": "recorded",
    }

    imported = await client.post(f"{url}/import", headers=alice_headers, json=body)

    assert imported.status_code == 201, imported.text
    run_id = imported.json()["data"]["id"]
    for subject in (first, second, arm.robot):
        listed = await client.get(url, headers=alice_headers, params={"subject": str(subject)})
        assert [row["id"] for row in listed.json()["data"]["runs"]] == [run_id], subject
    other = await client.get(url, headers=alice_headers, params={"subject": str(arm.parts[2])})
    assert other.json()["data"]["runs"] == []
    attrs = await _attrs(db, uuid.UUID(run_id))
    assert attrs["subject_ids"] == [str(arm.robot), *sorted(str(part) for part in (first, second))]


async def test_a_sim_routine_run_is_found_by_its_part(engine: AsyncEngine, tmp_path: Path) -> None:
    maker, project, arm, user = await _sim_arm(engine, ("gazebo", ELBOW))
    store = LocalArtifactStore(str(tmp_path / "artifacts"))

    outcome = await _record(
        maker, project, store, user, _samples(ELBOW, "elbow", [0.1, 0.3, 0.48], target=0.5)
    )

    assert outcome.run_id is not None
    elbow = arm.parts[2]
    async with maker() as db:
        attrs = await _attrs(db, outcome.run_id)
        by_part, _ = await run_store.list_records(
            db, project, user, subject=elbow, limit=5, cursor=None
        )
        by_other, _ = await run_store.list_records(
            db, project, user, subject=arm.parts[0], limit=5, cursor=None
        )
    assert attrs["subject_ids"] == [str(arm.robot), str(elbow)]
    assert attrs["subject_key"] == str(arm.robot)
    assert ([row.id for row in by_part], by_other) == ([outcome.run_id], [])
