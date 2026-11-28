"""SOLUSDEV-330 P1 fixes: the generic artifact routes never give a viewer more of a run than the
run routes do (services/artifacts.py `hidden_with_owner`, livebench/runs/run_visibility.py
`raw_manifest_withheld`; docs/api/bench-runs.md "Per viewer", docs/api/hardware.md §1a).

`GET /artifacts/{id}` and its `/content` serve a run's saved manifest as it is stored: nothing
can be left out of it. So the raw manifest, a checkpoint or the filed one, is the 404 of an
unknown artifact for a viewer whenever the run routes would refuse the run or leave something
out of it for them, and whenever the record cannot tell (fail closed). The run stays readable
through the run routes. With nothing hidden, a teammate still downloads a run they may read.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.read_scope import GraphReadScope, bind_scope, system_view
from solus_api.livebench.runs import run_visibility
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import PartEvidence, RevisionSnapshot, RunManifest, RunSummary
from solus_api.models import Artifact, GraphEntity, SolusEntry
from solus_api.services.artifacts import RECORDING_TOOL, RUN_SENSOR_TOOL, create_artifact
from solus_api.services.solus_config import get_entry
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_run_tools import (
    _BRT_START,
    _brt_config,
    _brt_entity,
    _brt_finding,
    _brt_part,
    _brt_robot_subject,
    _BrtRig,
)
from test_bench_run_tools import brt as brt
from test_run_subject import _hide

_RMA_FINALS = pytest.mark.parametrize("final", [False, True], ids=["checkpoint", "filed"])


async def _rma_saved(
    rig: _BrtRig,
    db: AsyncSession,
    *,
    final: bool,
    subject: dict[str, Any],
    parts: Sequence[PartEvidence] = (),
    snapshots: Sequence[RevisionSnapshot] = (),
    findings: Sequence[Any] = (),
    packets: Sequence[dict[str, Any]] = (),
    roots: Sequence[uuid.UUID] = (),
    real: bool = False,
    only_for: uuid.UUID | None = None,
) -> tuple[uuid.UUID, str]:
    """A run Alice recorded, saved through the store as a capture saves it: a checkpoint, or
    (`final`) the filed manifest. Answers the run and the artifact its manifest is saved as."""
    robot = subject["root_id"] if subject["kind"] == "robot" else None
    info = RunSummary.model_validate(
        {
            "id": uuid.uuid4(),
            "robot_id": robot,
            "subject": subject,
            "name": "Bench run",
            "origin": "live",
            "status": "completed" if final else "running",
            "started_at": _BRT_START,
            "ended_at": _BRT_START + timedelta(seconds=30) if final else None,
        }
    )
    manifest = RunManifest.model_validate(
        {
            "robot_id": robot,
            "subject": subject,
            "started_at": _BRT_START,
            "parts": [part.model_dump() for part in parts],
            "snapshots": [snap.model_dump() for snap in snapshots],
            "findings": [finding.model_dump() for finding in findings],
            "packets": list(packets),
        }
    )
    record = run_store.new_record(
        rig.project, info, rig.alice, roots=roots, real=real, only_for=only_for
    )
    db.add(record)
    await db.flush()
    await run_store.save(db, rig.artifacts, record, info, manifest, rig.alice, final=final)
    return info.id, str(record.attrs["checkpoint_id"])


async def _rma_statuses(
    client: AsyncClient, rig: _BrtRig, headers: dict[str, str], artifact: str
) -> list[int]:
    """The statuses of the artifact's metadata and content routes for one caller."""
    return [
        (await client.get(rig.team.url("artifacts", *path), headers=headers)).status_code
        for path in ((artifact,), (artifact, "content"))
    ]


async def _rma_detail(
    client: AsyncClient, rig: _BrtRig, headers: dict[str, str], run: uuid.UUID
) -> int:
    url = rig.team.url("bench", "runs", str(run))
    return (await client.get(url, headers=headers)).status_code


async def _rma_strip(db: AsyncSession, run: uuid.UUID, *keys: str) -> None:
    """The record as one saved before it stated `keys`."""
    record = await db.get(GraphEntity, run, populate_existing=True)
    assert record is not None
    record.attrs = {key: held for key, held in record.attrs.items() if key not in keys}
    await db.commit()


def _rma_packet(device: str) -> dict[str, Any]:
    return {"device_id": device, "timestamp": _BRT_START, "values": {"x": 1.0}}


@_RMA_FINALS
async def test_a_teammate_downloads_a_run_with_nothing_hidden(
    client: AsyncClient,
    brt: _BrtRig,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    final: bool,
) -> None:
    robot = await _brt_entity(db, brt.project, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _brt_entity(db, brt.project, "elbow")
    parts = [_brt_part(elbow, "elbow", "arm/elbow")]
    _, artifact = await _rma_saved(
        brt,
        db,
        final=final,
        subject=_brt_robot_subject(robot, parts),
        parts=parts,
        snapshots=[_brt_config(elbow, "1")],
        findings=[_brt_finding(elbow)],
        packets=[_rma_packet("arm/elbow")],
        real=True,
    )

    assert await _rma_statuses(client, brt, alice_headers, artifact) == [200, 200]
    assert await _rma_statuses(client, brt, bob_headers, artifact) == [200, 200]


@_RMA_FINALS
async def test_a_run_the_store_refuses_is_no_artifact_either(
    client: AsyncClient,
    brt: _BrtRig,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    final: bool,
) -> None:
    """A run of a board its onboarder keeps out of the graph, and a run that is one member's
    alone (`only_for`): the saved manifest is theirs alone. Then a rootless run of two boards,
    one kept out of the graph by each member. The record's flags are one member's, but nobody
    sees every root: no run route answers either of them, and neither does the saved manifest."""
    hers = await _brt_entity(db, brt.project, "her board")
    his = await _brt_entity(db, brt.project, "his board")
    parts = [_brt_part(hers, "her board", "usb:HERS"), _brt_part(his, "his board", "usb:HIS")]
    subject = {"kind": "parts", "part_ids": [str(hers), str(his)]}
    await _hide(db, brt.alice, hers)
    lone = {"kind": "part", "root_id": str(hers), "part_ids": [str(hers)]}
    _, of_hers = await _rma_saved(brt, db, final=final, subject=lone, parts=parts[:1])
    his_alone = {"kind": "part", "root_id": str(his), "part_ids": [str(his)]}
    _, for_her = await _rma_saved(
        brt, db, final=final, subject=his_alone, parts=parts[1:], only_for=brt.alice
    )
    for artifact in (of_hers, for_her):
        assert await _rma_statuses(client, brt, alice_headers, artifact) == [200, 200]
        assert await _rma_statuses(client, brt, bob_headers, artifact) == [404, 404]

    run, artifact = await _rma_saved(
        brt, db, final=final, subject=subject, parts=parts, roots=[hers, his]
    )
    await _hide(db, brt.bob, his)

    for headers in (alice_headers, bob_headers):
        assert await _rma_detail(client, brt, headers, run) == 404
        assert await _rma_statuses(client, brt, headers, artifact) == [404, 404]
    with system_view():  # the system view still sees all
        async with brt.maker() as fresh:
            record = await fresh.get(GraphEntity, run)
            assert record is not None
            assert await run_visibility.raw_manifest_withheld(fresh, record) is False


@_RMA_FINALS
async def test_a_visible_run_that_names_hidden_hardware_is_not_downloaded_raw(
    client: AsyncClient,
    brt: _BrtRig,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    final: bool,
) -> None:
    """A robot run in the graph that recorded a part since kept out of the graph. Bob reads the
    run through its route, without the part; the saved manifest would name it, so it is 404
    for him. So is a run that only snapshots hidden hardware (an entity that is no part of it)."""
    robot = await _brt_entity(db, brt.project, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _brt_entity(db, brt.project, "elbow")
    secret = await _brt_entity(db, brt.project, "secret gripper")
    bracket = await _brt_entity(db, brt.project, "secret bracket", kinds.COMPONENT)
    await _hide(db, brt.alice, secret, bracket)
    shown = [_brt_part(elbow, "elbow", "arm/elbow")]
    both = [*shown, _brt_part(secret, "grip", "arm/grip")]
    recorded, with_part = await _rma_saved(
        brt, db, final=final, subject=_brt_robot_subject(robot, both), parts=both
    )
    snapshotted, with_snapshot = await _rma_saved(
        brt,
        db,
        final=final,
        subject=_brt_robot_subject(robot, shown),
        parts=shown,
        snapshots=[_brt_config(bracket, "1")],
    )
    blamed, with_finding = await _rma_saved(
        brt,
        db,
        final=final,
        subject=_brt_robot_subject(robot, shown),
        parts=shown,
        findings=[_brt_finding(bracket)],
    )

    for run, artifact in ((recorded, with_part), (snapshotted, with_snapshot)):
        assert await _rma_detail(client, brt, bob_headers, run) == 200
        assert await _rma_statuses(client, brt, bob_headers, artifact) == [404, 404]
        assert await _rma_statuses(client, brt, alice_headers, artifact) == [200, 200]
    assert await _rma_detail(client, brt, bob_headers, blamed) == 200
    assert await _rma_statuses(client, brt, bob_headers, with_finding) == [404, 404]
    assert await _rma_statuses(client, brt, alice_headers, with_finding) == [200, 200]


@_RMA_FINALS
async def test_a_manifest_withheld_from_a_reader_is_not_theirs_to_file(
    client: AsyncClient,
    brt: _BrtRig,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    final: bool,
) -> None:
    """The merge of main's filing by id (SOLUSDEV-326 P4): filing follows the artifact routes'
    own rule. Bob reads the run, but its saved manifest names a part hidden from him, so filing
    it into `.solus` by id is the 404 of an unknown artifact and writes nothing. Alice, its
    recorder, files it."""
    robot = await _brt_entity(db, brt.project, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _brt_entity(db, brt.project, "elbow")
    secret = await _brt_entity(db, brt.project, "secret gripper")
    await _hide(db, brt.alice, secret)
    both = [_brt_part(elbow, "elbow", "arm/elbow"), _brt_part(secret, "grip", "arm/grip")]
    run, artifact = await _rma_saved(
        brt, db, final=final, subject=_brt_robot_subject(robot, both), parts=both
    )
    url = brt.team.url("solus", "documentation", "entries")
    body = {"kind": "artifact", "artifact_id": artifact, "name": "run", "subsection": "guides"}

    assert await _rma_detail(client, brt, bob_headers, run) == 200  # he reads the run itself
    refused = await client.post(url, headers=bob_headers, json=body)
    assert refused.status_code == 404, refused.text
    listed = await client.get(brt.team.url("solus"), headers=alice_headers)
    assert artifact not in listed.text  # nothing was written
    filed = await client.post(url, headers=alice_headers, json=body)
    assert filed.status_code == 201, filed.text


@_RMA_FINALS
async def test_a_copy_of_a_withheld_manifest_is_neither_read_nor_deleted_by_the_reader(
    client: AsyncClient,
    brt: _BrtRig,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    final: bool,
) -> None:
    """Merge review M6 (hardware.md §1a): Alice files her run's manifest. Bob reads the run, but
    the manifest names a part hidden from him: the copy is listed to him by name and size (it is
    as visible as the run), yet reading or deleting that entry is the 404 of an unknown entry,
    and his delete destroys nothing. The manifest still reads for Alice."""
    robot = await _brt_entity(db, brt.project, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _brt_entity(db, brt.project, "elbow")
    secret = await _brt_entity(db, brt.project, "secret gripper")
    await _hide(db, brt.alice, secret)
    both = [_brt_part(elbow, "elbow", "arm/elbow"), _brt_part(secret, "grip", "arm/grip")]
    run, artifact = await _rma_saved(
        brt, db, final=final, subject=_brt_robot_subject(robot, both), parts=both
    )
    body = {"kind": "artifact", "artifact_id": artifact, "name": "run", "subsection": "guides"}
    filed = await client.post(
        brt.team.url("solus", "documentation", "entries"), headers=alice_headers, json=body
    )
    assert filed.status_code == 201, filed.text
    copy = filed.json()["data"]["id"]
    entry_url = brt.team.url("solus", "entries", copy)

    async def entry_for(viewer: uuid.UUID) -> int:
        with bind_scope(GraphReadScope(brt.project, viewer_id=viewer)):
            async with brt.maker() as fresh:
                try:
                    await get_entry(fresh, brt.project, uuid.UUID(copy))
                except APIError as error:
                    return error.status_code
        return 200

    assert await _rma_detail(client, brt, bob_headers, run) == 200  # he reads the run itself
    listed = await client.get(brt.team.url("solus"), headers=bob_headers)
    assert copy in listed.text  # the residual: listed to those who see the run
    edited = await client.patch(entry_url, headers=bob_headers, json={"text": "x"})
    deleted = await client.delete(entry_url, headers=bob_headers)

    assert (edited.status_code, deleted.status_code) == (404, 404), deleted.text
    assert deleted.json()["error"]["code"] == "not_found"
    assert (await entry_for(brt.bob), await entry_for(brt.alice)) == (404, 200)
    kept = await db.get(Artifact, uuid.UUID(artifact), populate_existing=True)
    assert kept is not None and kept.deleted_at is None
    assert await _rma_statuses(client, brt, alice_headers, artifact) == [200, 200]


@_RMA_FINALS
async def test_deleting_a_filed_copy_of_a_manifest_keeps_the_runs_manifest(
    client: AsyncClient,
    brt: _BrtRig,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    final: bool,
) -> None:
    """P5b review round 1 (#4, ruling R3.1): Bob reads the whole run (nothing hidden), files its
    saved manifest into `.solus` by id and deletes that entry. Only the entry, its node and its
    edges go: the manifest is the run's own (it has an owner), so its row and bytes stay, and
    the run still answers for the whole team."""
    robot = await _brt_entity(db, brt.project, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _brt_entity(db, brt.project, "elbow")
    parts = [_brt_part(elbow, "elbow", "arm/elbow")]
    run, artifact = await _rma_saved(
        brt,
        db,
        final=final,
        subject=_brt_robot_subject(robot, parts),
        parts=parts,
        packets=[_rma_packet("arm/elbow")],
        real=True,
    )
    held = await brt.artifacts.get(artifact)
    body = {"kind": "artifact", "artifact_id": artifact, "name": "run", "subsection": "guides"}
    filed = await client.post(
        brt.team.url("solus", "documentation", "entries"), headers=bob_headers, json=body
    )
    assert filed.status_code == 201, filed.text
    copy = filed.json()["data"]
    entry_url = brt.team.url("solus", "entries", copy["id"])

    deleted = await client.delete(entry_url, headers=bob_headers)

    assert deleted.status_code == 204, deleted.text
    assert (await client.delete(entry_url, headers=bob_headers)).status_code == 404
    listed = await client.get(brt.team.url("solus"), headers=alice_headers)
    assert copy["id"] not in listed.text
    node = await db.get(GraphEntity, uuid.UUID(copy["entity_id"]), populate_existing=True)
    assert node is not None and node.deleted_at is not None
    kept = await db.get(Artifact, uuid.UUID(artifact), populate_existing=True)
    assert kept is not None and (kept.deleted_at, kept.retained) == (None, True)
    assert await brt.artifacts.get(artifact) == held
    for headers in (alice_headers, bob_headers):
        assert await _rma_detail(client, brt, headers, run) == 200
        assert await _rma_statuses(client, brt, headers, artifact) == [200, 200]


@pytest.mark.parametrize("tool", [RECORDING_TOOL, RUN_SENSOR_TOOL], ids=["segment", "sensor"])
async def test_nobody_files_a_runs_own_file_by_id(
    client: AsyncClient,
    brt: _BrtRig,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    tool: str,
) -> None:
    """Merge review ruling G1.2: a run's own file (a full-rate segment, a sensor or video file)
    is read through the run's routes only, so filing it into `.solus` by id is the 404 of an
    unknown artifact for every member, its creator included, and writes no entry. Otherwise a
    member could file it and then delete the entry, which deletes the file."""
    held = await create_artifact(
        db,
        brt.artifacts,
        project_id=brt.project,
        created_by=brt.alice,
        data=b"a run's own bytes",
        media_type="application/octet-stream",
        source_tool=tool,
        tool_call_id=None,
    )
    await db.commit()
    url = brt.team.url("solus", "documentation", "entries")
    body = {"kind": "artifact", "artifact_id": str(held.id), "name": "f", "subsection": "guides"}

    answers = [await client.post(url, headers=h, json=body) for h in (alice_headers, bob_headers)]

    assert [answer.status_code for answer in answers] == [404, 404], answers[0].text
    assert {answer.json()["error"]["code"] for answer in answers} == {"not_found"}
    entries = select(SolusEntry.id).where(SolusEntry.artifact_id == held.id)
    assert list(await db.scalars(entries)) == []
    row = await db.get(Artifact, held.id, populate_existing=True)
    assert row is not None and row.retained is False and row.deleted_at is None


def _rma_wiring(board: uuid.UUID, *wired: str) -> RevisionSnapshot:
    """The board's accepted configuration as a run keeps it (hardware/config.py): one bus row
    for each part id in `wired`, written as given."""
    rows = [
        {"protocol": "i2c", "address": str(0x40 + place), "part_entity_id": part}
        for place, part in enumerate(wired)
    ]
    return RevisionSnapshot(
        entity_id=board,
        kind="hardware_config",
        name="Accepted hardware configuration",
        revision="1",
        data=json.dumps({"schema_version": 2, "entity_id": str(board), "bus_map": rows}),
    )


@_RMA_FINALS
async def test_a_part_wired_only_in_a_kept_snapshots_data_keeps_the_manifest_from_the_download(
    client: AsyncClient,
    brt: _BrtRig,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    final: bool,
) -> None:
    """Alice records only the board of a robot. The board's kept configuration wires a sensor
    that is no part of the run and has no snapshot of its own, since kept out of the graph. Bob
    reads the run through its route without the sensor's bus row; the saved manifest would
    answer him that row, so it is 404 for him."""
    robot = await _brt_entity(db, brt.project, "arm", kinds.PHYSICAL_ROBOT)
    board = await _brt_entity(db, brt.project, "board")
    sensor = await _brt_entity(db, brt.project, "secret sensor")
    await _hide(db, brt.alice, sensor)
    parts = [_brt_part(board, "board", "usb:BOARD")]
    run, artifact = await _rma_saved(
        brt,
        db,
        final=final,
        subject={"kind": "parts", "part_ids": [str(board)]},
        parts=parts,
        snapshots=[_rma_wiring(board, str(sensor))],
        roots=[robot],
    )

    url = brt.team.url("bench", "runs", str(run))
    his = await client.get(url, headers=bob_headers)
    hers = await client.get(url, headers=alice_headers)

    assert his.status_code == 200
    assert str(sensor) not in his.text  # the run route leaves the sensor's row out
    assert str(sensor) in hers.text
    assert await _rma_statuses(client, brt, bob_headers, artifact) == [404, 404]
    assert await _rma_statuses(client, brt, alice_headers, artifact) == [200, 200]


async def test_a_record_lists_the_ids_its_snapshots_data_names(
    client: AsyncClient,
    brt: _BrtRig,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """`manifest_ids` lists every id a snapshot's data names, as the run routes find them (in
    any letter case, each once), counted toward the cap: a manifest whose data names more than
    the cap states none, and is withheld while anything in the project is hidden from the
    viewer."""
    board = await _brt_entity(db, brt.project, "board")
    sensor = await _brt_entity(db, brt.project, "sensor")
    subject = {"kind": "part", "root_id": str(board), "part_ids": [str(board)]}
    parts = [_brt_part(board, "board", "usb:BOARD")]
    wired = [str(sensor).upper(), str(sensor)]
    few, _ = await _rma_saved(
        brt, db, final=False, subject=subject, parts=parts, snapshots=[_rma_wiring(board, *wired)]
    )
    crowd = [str(uuid.uuid4()) for _ in range(run_store.MAX_MANIFEST_IDS)]
    halves = [_rma_wiring(board, *crowd[:512]), _rma_wiring(board, *crowd[512:])]
    many, artifact = await _rma_saved(
        brt, db, final=False, subject=subject, parts=parts, snapshots=halves
    )
    await _hide(db, brt.alice, await _brt_entity(db, brt.project, "a board on another bench"))

    listed = await db.get(GraphEntity, few, populate_existing=True)
    unlisted = await db.get(GraphEntity, many, populate_existing=True)
    assert listed is not None and unlisted is not None
    assert listed.attrs["manifest_ids"] == [str(board), str(sensor)]
    assert "manifest_ids" not in unlisted.attrs
    assert await _rma_detail(client, brt, bob_headers, many) == 200
    assert await _rma_statuses(client, brt, bob_headers, artifact) == [404, 404]
    assert await _rma_statuses(client, brt, alice_headers, artifact) == [200, 200]


@_RMA_FINALS
async def test_a_record_that_does_not_list_its_manifest_fails_closed(
    client: AsyncClient,
    brt: _BrtRig,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    final: bool,
) -> None:
    """A run saved before records listed what their manifest names. While nothing in the
    project is hidden from Bob he downloads it; once anything is, the record cannot tell
    whether the manifest names it, so the raw manifest is 404 for him."""
    robot = await _brt_entity(db, brt.project, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _brt_entity(db, brt.project, "elbow")
    parts = [_brt_part(elbow, "elbow", "arm/elbow")]
    run, artifact = await _rma_saved(
        brt, db, final=final, subject=_brt_robot_subject(robot, parts), parts=parts
    )
    await _rma_strip(db, run, "manifest_ids")

    assert await _rma_statuses(client, brt, bob_headers, artifact) == [200, 200]
    elsewhere = await _brt_entity(db, brt.project, "a board on another bench")
    await _hide(db, brt.alice, elsewhere)

    assert await _rma_detail(client, brt, bob_headers, run) == 200
    assert await _rma_statuses(client, brt, bob_headers, artifact) == [404, 404]
    assert await _rma_statuses(client, brt, alice_headers, artifact) == [200, 200]


@_RMA_FINALS
async def test_a_manifest_with_packets_only_its_recorder_may_read_is_the_recorders_download(
    client: AsyncClient,
    brt: _BrtRig,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    final: bool,
) -> None:
    """A recording of a real session that holds packets of a device that is none of its
    parts'. The record's marker says so: the raw manifest is its recorder's alone. A record
    saved before the marker is taken to hold them; one that names no recorder is nobody's."""
    robot = await _brt_entity(db, brt.project, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _brt_entity(db, brt.project, "elbow")
    parts = [_brt_part(elbow, "elbow", "arm/elbow")]
    packets = [_rma_packet("arm/elbow"), _rma_packet("usb:UNRESOLVED")]
    run, artifact = await _rma_saved(
        brt,
        db,
        final=final,
        subject=_brt_robot_subject(robot, parts),
        parts=parts,
        packets=packets,
        real=True,
    )

    async def statuses() -> tuple[list[int], list[int]]:
        hers = await _rma_statuses(client, brt, alice_headers, artifact)
        return hers, await _rma_statuses(client, brt, bob_headers, artifact)

    marked = await statuses()
    await _rma_strip(db, run, "recorder_only")
    unmarked = await statuses()
    await _rma_strip(db, run, "recorded_by")
    nobody = await statuses()
    # a recording saved before records said they recorded a real session keeps its old rule
    await _rma_strip(db, run, "real_sessions")
    older = await statuses()

    assert await _rma_detail(client, brt, bob_headers, run) == 200
    assert marked == ([200, 200], [404, 404])
    assert unmarked == ([200, 200], [404, 404])
    assert nobody == ([404, 404], [404, 404])
    assert older == ([200, 200], [200, 200])


async def test_the_runs_own_readers_still_load_a_manifest_withheld_from_the_artifact_routes(
    brt: _BrtRig, db: AsyncSession
) -> None:
    """`store.load` reads the stored manifest for a caller who read the record: the artifact
    rule is for the generic routes, so the run's loader still filters, and never 404s."""
    robot = await _brt_entity(db, brt.project, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _brt_entity(db, brt.project, "elbow")
    secret = await _brt_entity(db, brt.project, "secret gripper")
    await _hide(db, brt.alice, secret)
    parts = [_brt_part(elbow, "elbow", "arm/elbow"), _brt_part(secret, "grip", "arm/grip")]
    run, _ = await _rma_saved(
        brt, db, final=True, subject=_brt_robot_subject(robot, parts), parts=parts
    )

    with bind_scope(GraphReadScope(brt.project, viewer_id=brt.bob)):
        record = await run_store.record(db, brt.project, run)
        withheld = await run_visibility.raw_manifest_withheld(db, record)
        stored = await run_store.load(db, brt.artifacts, record, brt.bob, 3600)
        read = await run_visibility.load_visible(db, brt.artifacts, record, brt.bob, 3600)

    assert withheld is True
    assert len(stored.parts) == 2  # the stored manifest, whole
    assert [part.name for part in read.parts] == ["elbow"]
