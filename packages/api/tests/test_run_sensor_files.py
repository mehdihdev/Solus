"""SOLUSDEV-330 P4-20 security addition: a run's sensor files (docs/api/bench-runs.md, "A run's
files"; docs/api/artifacts.md).

An import names only the importer's own uploads that no run lists: a teammate's upload, or a
file a run already lists, is the 404 of an unknown artifact before anything is saved. A saved
sensor file is marked durably (`source_tool` `bench.run_sensor`), so the generic routes refuse
it from the artifact itself, whatever its run's attrs say later and after the run is deleted;
no upload may claim that tool. A file a run listed without the marker (a run saved before P4)
reads on the generic routes as on main."""

from __future__ import annotations

import io
import json
import uuid
from typing import Any

from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.models import Artifact, GraphEntity, utcnow
from solus_api.services.artifacts import RUN_SENSOR_TOOL
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_router import _robot
from test_in_graph import _Team, _team
from test_run_analysis import manifest as _trs_fixture

_TRS_FRAME = b"camera frame bytes"


async def _trs_upload(
    client: AsyncClient,
    team: _Team,
    headers: dict[str, str],
    data: bytes = _TRS_FRAME,
    **form: str,
) -> Any:
    return await client.post(
        team.url("artifacts"),
        data={"media_type": "image/jpeg", **form},
        files={"file": ("frame.jpg", io.BytesIO(data), "application/octet-stream")},
        headers=headers,
    )


async def _trs_uploaded(
    client: AsyncClient, team: _Team, headers: dict[str, str], data: bytes = _TRS_FRAME
) -> str:
    response = await _trs_upload(client, team, headers, data)
    assert response.status_code == 201, response.text
    artifact_id: str = response.json()["data"]["artifact_id"]
    return artifact_id


def _trs_manifest(robot: str, frame: str) -> bytes:
    """The fixture run of `robot`, with no part and one camera frame: `frame`."""
    data: dict[str, Any] = _trs_fixture().model_dump(mode="json", exclude={"subject"})
    reference = {
        "artifact_id": frame,
        "timestamp": data["started_at"],
        "kind": "camera",
        "device_id": "fixture/cam",
    }
    return json.dumps({**data, "robot_id": robot, "parts": [], "sensors": [reference]}).encode()


class _TrsBench:
    """Alice and Bob in one team's project with one robot."""

    def __init__(self, team: _Team, robot: str) -> None:
        self.team, self.robot = team, robot

    def runs(self, *parts: str) -> str:
        return self.team.url("bench", "runs", *parts)


async def _trs_bench(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _TrsBench:
    team = await _team(client, alice_headers, bob_headers)
    robot = await _robot(client, alice_headers, team.project)
    return _TrsBench(team, robot["id"])


async def _trs_import(
    client: AsyncClient, bench: _TrsBench, headers: dict[str, str], frame: str
) -> Any:
    """The member of `headers` uploads a manifest naming `frame` and imports it."""
    upload = await _trs_uploaded(client, bench.team, headers, _trs_manifest(bench.robot, frame))
    body = {
        "robot_id": bench.robot,
        "artifact_id": upload,
        "name": "Imported",
        "origin": "recorded",
    }
    return await client.post(bench.runs("import"), headers=headers, json=body)


async def _trs_codes(
    client: AsyncClient, team: _Team, artifact_id: str, *headers: dict[str, str]
) -> list[list[int]]:
    """The generic metadata and content routes' status codes, per member."""
    url = team.url("artifacts", artifact_id)
    return [
        [(await client.get(path, headers=member)).status_code for path in (url, f"{url}/content")]
        for member in headers
    ]


async def _trs_runs(client: AsyncClient, bench: _TrsBench, headers: dict[str, str]) -> list[str]:
    listing = await client.get(bench.runs(), headers=headers)
    assert listing.status_code == 200, listing.text
    return [run["id"] for run in listing.json()["data"]["runs"]]


def _trs_refused(response: Any) -> None:
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "not_found"


async def test_an_import_naming_a_teammates_upload_is_refused(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """Bob's import naming Alice's frame saves nothing; the frame stays hers, readable to her on
    the generic routes, unretained and unmarked."""
    bench = await _trs_bench(client, alice_headers, bob_headers)
    frame = await _trs_uploaded(client, bench.team, alice_headers)

    _trs_refused(await _trs_import(client, bench, bob_headers, frame))

    assert await _trs_runs(client, bench, alice_headers) == []
    assert await _trs_runs(client, bench, bob_headers) == []
    assert await _trs_codes(client, bench.team, frame, alice_headers) == [[200, 200]]
    row = await db.get(Artifact, uuid.UUID(frame), populate_existing=True)
    assert row is not None and row.retained is False and row.source_tool is None


async def test_a_second_import_naming_a_file_a_run_lists_is_refused(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    bench = await _trs_bench(client, alice_headers, bob_headers)
    frame = await _trs_uploaded(client, bench.team, alice_headers)
    first = await _trs_import(client, bench, alice_headers, frame)
    assert first.status_code == 201, first.text

    _trs_refused(await _trs_import(client, bench, alice_headers, frame))

    assert await _trs_runs(client, bench, alice_headers) == [first.json()["data"]["id"]]


async def test_the_importers_own_upload_is_accepted_and_marked_a_run_sensor(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """Marked `bench.run_sensor` and retained: the generic routes refuse it to both members, the
    run's own sensor route serves it."""
    bench = await _trs_bench(client, alice_headers, bob_headers)
    frame = await _trs_uploaded(client, bench.team, alice_headers)

    imported = await _trs_import(client, bench, alice_headers, frame)

    assert imported.status_code == 201, imported.text
    row = await db.get(Artifact, uuid.UUID(frame), populate_existing=True)
    assert row is not None and row.retained is True and row.source_tool == RUN_SENSOR_TOOL
    codes = await _trs_codes(client, bench.team, frame, alice_headers, bob_headers)
    assert codes == [[404, 404]] * 2
    run = imported.json()["data"]["id"]
    served = await client.get(bench.runs(run, "sensors", frame), headers=alice_headers)
    assert served.status_code == 200, served.text
    assert served.content == _TRS_FRAME


async def test_a_sensor_file_stays_unknown_after_its_runs_attrs_change_or_it_is_deleted(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    bench = await _trs_bench(client, alice_headers, bob_headers)
    frame = await _trs_uploaded(client, bench.team, alice_headers)
    imported = await _trs_import(client, bench, alice_headers, frame)
    assert imported.status_code == 201, imported.text
    record = await db.get(GraphEntity, uuid.UUID(imported.json()["data"]["id"]))
    assert record is not None

    record.attrs = {**record.attrs, "sensor_ids": []}
    await db.commit()
    codes = await _trs_codes(client, bench.team, frame, alice_headers, bob_headers)
    assert codes == [[404, 404]] * 2

    record.deleted_at = utcnow()
    await db.commit()
    codes = await _trs_codes(client, bench.team, frame, alice_headers, bob_headers)
    assert codes == [[404, 404]] * 2


async def test_an_upload_claiming_the_run_sensor_tool_is_refused(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> None:
    team = await _team(client, alice_headers, bob_headers)

    refused = await _trs_upload(client, team, bob_headers, source_tool=RUN_SENSOR_TOOL)

    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "validation_error"
    assert "reserved" in refused.json()["error"]["message"]


async def test_a_file_a_run_lists_without_the_marker_reads_as_on_main(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """The stated residual: a run saved before P4 never marked its sensor files, and the generic
    routes no longer look a file up among the runs, so its members read it as before."""
    bench = await _trs_bench(client, alice_headers, bob_headers)
    frame = await _trs_uploaded(client, bench.team, alice_headers)
    imported = await _trs_import(client, bench, alice_headers, frame)
    assert imported.status_code == 201, imported.text
    row = await db.get(Artifact, uuid.UUID(frame), populate_existing=True)
    assert row is not None
    row.source_tool = None  # as a run saved before P4 left it
    await db.commit()

    codes = await _trs_codes(client, bench.team, frame, alice_headers, bob_headers)
    assert codes == [[200, 200]] * 2
    # a live run still lists it: an import naming it is refused all the same
    _trs_refused(await _trs_import(client, bench, alice_headers, frame))
    assert await _trs_runs(client, bench, alice_headers) == [imported.json()["data"]["id"]]
