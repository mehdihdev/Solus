"""SOLUSDEV-326 P7-T11 (Q19): adding a robot from a repo config writes no empty calibration, and
adding the same device again keeps a calibration the person saved (provenance user, owner solus)."""

# ruff: noqa: F401, F811 — the detect fixture is imported into this namespace for pytest to find

from __future__ import annotations

import uuid
from typing import Any

from httpx import AsyncClient
from solus_api.hardware.config import (
    EntityHardwareConfig,
    FieldProvenance,
    PartCalibration,
    PartConfig,
    ProvenanceRecord,
)
from solus_api.hardware.store import put_entity_config, read_entity_config
from solus_api.models import GraphEntity
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_detect import (
    DEVICE_REF,
    _confirm_body,
    _detect_project,
    _detect_url,
    _DetectLocal,
    _wire_proposal,
    detect_local,
)

SAVED = PartCalibration(
    values={"homing_offset": -7, "range_min": 100, "range_max": 3900, "drive_mode": 0},
    source="solus:calibration/op1",
    owner="solus",
)


def _empty_calibration_proposal() -> dict[str, Any]:
    """One repo config that names the parts and their mode but carries no calibration values."""
    proposal = _wire_proposal(repo_matches=1)
    for part in proposal["repo_matches"][0]["parts"]:
        part["calibration"] = {}
        part["calibration_source"] = None
    proposal["repo_matches"][0]["calibration_source"] = None
    proposal["calibration_source"] = None
    return proposal


async def _confirmed(
    client: AsyncClient, headers: dict[str, str], local: _DetectLocal
) -> tuple[str, str, list[str]]:
    project_id, _ = await _detect_project(client, headers)
    local.proposal = _empty_calibration_proposal()
    resp = await client.post(
        _detect_url(project_id, "detected", DEVICE_REF, "confirm"),
        headers=headers,
        json=_confirm_body(),
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()["data"]
    return project_id, data["robot"]["id"], [str(p) for p in data["part_ids"]]


async def _runtime_parts(
    client: AsyncClient, headers: dict[str, str], project_id: str, robot_id: str
) -> dict[str, Any]:
    resp = await client.get(_detect_url(project_id, "robots", robot_id, "config"), headers=headers)
    parts: dict[str, Any] = resp.json()["data"]["config"]["parts"]
    return parts


async def test_adding_from_a_repo_config_with_no_calibration_values_writes_none(
    client: AsyncClient, alice_headers: dict[str, str], detect_local: _DetectLocal
) -> None:
    project_id, robot_id, part_ids = await _confirmed(client, alice_headers, detect_local)
    parts = await _runtime_parts(client, alice_headers, project_id, robot_id)
    assert len(parts) == len(part_ids) == 2
    assert all(part.get("calibration") is None for part in parts.values())


async def test_adding_the_same_device_again_keeps_a_saved_calibration(
    client: AsyncClient,
    alice_headers: dict[str, str],
    detect_local: _DetectLocal,
    db: AsyncSession,
) -> None:
    project_id, robot_id, part_ids = await _confirmed(client, alice_headers, detect_local)
    part = await db.get(GraphEntity, uuid.UUID(part_ids[0]))
    assert part is not None
    entry, config = await read_entity_config(db, uuid.UUID(project_id), part.id)
    version = entry.config_version if entry else 0
    document = config or EntityHardwareConfig(entity_id=part.id)
    user = ProvenanceRecord(by=FieldProvenance.USER, source=SAVED.source)
    await put_entity_config(
        db,
        uuid.UUID(project_id),
        part,
        EntityHardwareConfig.model_validate(
            document.model_copy(
                update={
                    "component": (document.component or PartConfig()).model_copy(
                        update={"calibration": SAVED}
                    ),
                    "provenance": {
                        **document.provenance,
                        "component.calibration": user,
                        "component.lifecycle": user,
                    },
                }
            ).model_dump(mode="json")
        ),
        expected_version=version,
        created_by=None,
    )
    await db.commit()

    again = await client.post(
        _detect_url(project_id, "detected", DEVICE_REF, "confirm"),
        headers=alice_headers,
        json=_confirm_body(target={"kind": "existing", "robot_id": robot_id}),
    )
    assert again.status_code == 409, again.text  # already part of this robot: nothing is added

    parts = await _runtime_parts(client, alice_headers, project_id, robot_id)
    kept = parts[part_ids[0]]["calibration"]
    assert kept["values"]["range_min"] == 100 and kept["owner"] == "solus"
    assert kept["source"] == "solus:calibration/op1"
    others = await db.scalars(select(GraphEntity).where(GraphEntity.id == part.id))
    assert others.one().deleted_at is None
