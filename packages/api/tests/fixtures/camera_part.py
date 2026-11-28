"""SOLUSDEV-330 P5-11 (P5 spec 6.A1, ruling 5): a camera part for tests and the dev proof.

A part whose config declares a `frame` channel drawn as `video` and the four measure channels
the app computes (1.8), and whose identity states one `usb_serial` binding, so its device key
(`external_ref`, the identity the resolver answers) is `usb:<binding>`. Test and dev data only:
the binding never matches a real port. Every leaf the user stated is recorded `{by: "user"}`.

In the graph it is made through `POST /hardware/entities` with the member's token (pass an
`AsyncClient` and the member's headers); out of the graph through
`ReviewedHardwareOperations.create(in_graph=False)` (pass an `AsyncSession` and the onboarder's
user id), because the route always creates in the graph.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any, Final

from httpx import AsyncClient
from solus_api.hardware.operations import HardwareEntityCreate, ReviewedHardwareOperations
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession

DEFAULT_BINDING: Final = "BENCH-FIXTURE-CAMERA-0001"
#: (name, unit, display) of each channel the fixture camera declares
CAMERA_CHANNELS: Final = (
    ("frame", None, "video"),
    ("frame_rate", "Hz", "plot"),
    ("brightness", "%", "plot"),
    ("frame_signature", "id", "plot"),
    ("scene_change", "%", "plot"),
)
_FCP_BY_USER: Final = {"by": "user"}


def _fcp_channel(name: str, unit: str | None, display: str) -> dict[str, Any]:
    channel: dict[str, Any] = {"name": name, "display": display}
    return channel if unit is None else {**channel, "unit": unit}


def _fcp_body(name: str, binding: str, parent_id: uuid.UUID | None) -> dict[str, Any]:
    """The create body: the camera's channels and its one brain, every leaf the user's."""
    config = {
        "schema_version": 2,
        "component": {"telemetry": [_fcp_channel(*row) for row in CAMERA_CHANNELS]},
        "identity": [{"kind": "host", "binding": {"kind": "usb_serial", "binding": binding}}],
        "provenance": {"component": _FCP_BY_USER, "identity": _FCP_BY_USER},
    }
    body: dict[str, Any] = {"kind": "part", "name": name, "config": config}
    return body if parent_id is None else {**body, "parent_id": str(parent_id)}


async def _fcp_by_route(
    client: AsyncClient, project: uuid.UUID, headers: Mapping[str, str], body: dict[str, Any]
) -> uuid.UUID:
    response = await client.post(
        f"/api/v1/projects/{project}/hardware/entities",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json=body,
    )
    assert response.status_code == 201, response.text
    return uuid.UUID(str(response.json()["data"]["entity"]["id"]))


async def _fcp_out_of_graph(
    db: AsyncSession, project: uuid.UUID, user_id: uuid.UUID, body: dict[str, Any]
) -> uuid.UUID:
    operations = ReviewedHardwareOperations(db, project, user_id)
    created, _ = await operations.create(
        uuid.uuid4(),
        HardwareEntityCreate.model_validate(body),
        in_graph=False,
        onboarded_by=user_id,
    )
    await db.commit()
    return uuid.UUID(str(created["entity"]["id"]))


async def _fcp_listed_key(
    client: AsyncClient, project: uuid.UUID, headers: Mapping[str, str], part_id: uuid.UUID
) -> str:
    """The part's one device key as the part views list it to the member."""
    response = await client.get(f"/api/v1/projects/{project}/bench/part-views", headers=headers)
    assert response.status_code == 200, response.text
    (row,) = [row for row in response.json()["data"]["parts"] if row["entity_id"] == str(part_id)]
    (key,) = row["device_keys"]
    return str(key)


async def camera_part(
    client_or_session: AsyncClient | AsyncSession,
    project: uuid.UUID | str,
    user: Mapping[str, str] | uuid.UUID,
    *,
    name: str = "bench_cam",
    in_graph: bool = True,
    binding: str = DEFAULT_BINDING,
    parent_id: uuid.UUID | None = None,
) -> tuple[uuid.UUID, str]:
    """A camera part; answers its id and its device key (`usb:<binding>`). With a client,
    `user` is the member's headers and the part is in the graph; with a session, `user` is the
    onboarder's id and `in_graph` is as given."""
    project_id, body = uuid.UUID(str(project)), _fcp_body(name, binding, parent_id)
    expected = f"usb:{binding}"
    if isinstance(client_or_session, AsyncClient):
        assert in_graph and isinstance(user, Mapping), "the route creates in the graph only"
        part_id = await _fcp_by_route(client_or_session, project_id, user, body)
        assert await _fcp_listed_key(client_or_session, project_id, user, part_id) == expected
        return part_id, expected
    assert isinstance(user, uuid.UUID)
    if in_graph:
        operations = ReviewedHardwareOperations(client_or_session, project_id, user)
        created, _ = await operations.create(
            uuid.uuid4(), HardwareEntityCreate.model_validate(body)
        )
        await client_or_session.commit()
        part_id = uuid.UUID(str(created["entity"]["id"]))
    else:
        part_id = await _fcp_out_of_graph(client_or_session, project_id, user, body)
    entity = await client_or_session.get(GraphEntity, part_id, populate_existing=True)
    assert entity is not None and entity.external_ref == expected  # what the part views list
    return part_id, expected
