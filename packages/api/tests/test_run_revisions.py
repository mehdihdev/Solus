"""SOLUSDEV-330 P4-08: the snapshot at Record (spec 1.9, docs/api/bench-tools.md §7, "The
revision rows"): `record_revisions` states, in the recorder's scope, what was on the robot.

- the firmware build: the newest `flashed` presence plan of each brain of the run;
- the code commit and the working copy: each code root a reviewed host edge names above them;
- the CAD revision: each part's linked CAD node's document version;
- the config version: each configuration entry's payload digest.

The graph is seeded through the production writers (`seed_fake_arm`, `write_edge` for edges)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import pytest
from fixtures.fake_arm import DEVICE_REF, FakeArm, seed_fake_arm
from solus_api.graph import kinds
from solus_api.graph.edges import write_edge
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.hardware.topology import HOST_MARKER, MEMBERSHIP, endpoint_id, serving
from solus_api.linking.linker import LINK_ORIGIN, RELATION_SAME_AS
from solus_api.livebench.runs import run_revisions
from solus_api.livebench.runs.models import PartEvidence, RunManifest, RunSubject
from solus_api.livebench.runs.recording_types import RunRevision
from solus_api.livebench.runs.run_revisions import record_revisions
from solus_api.livebench.sessions import BenchSessionOut
from solus_api.models import (
    Domain,
    GraphEntity,
    Project,
    SolusEntry,
    Source,
    SourceStatus,
    SourceType,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_subjects import ALICE_ID, BOB_ID, _sub_hide, _sub_lone, _sub_project, _sub_record

_TRV_START: Final = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)
_TRV_SYNCED: Final = datetime(2026, 11, 18, 17, 30, tzinfo=UTC)
_TRV_SHA: Final = "0123456789abcdef0123456789abcdef01234567"
_TRV_HOSTED: Final = next(kind for kind in SourceType if kind is not SourceType.LOCAL)
_TRV_FLASHED: Final = "flashed by Solus; may have been reflashed since"


def _trv_manifest(
    root: uuid.UUID, parts: Sequence[uuid.UUID], *, lone: bool = False
) -> RunManifest:
    evidence = [
        PartEvidence(entity_id=part, name=f"servo {n}", device_id=f"usb:BOARD-{n:04d}")
        for n, part in enumerate(parts)
    ]
    if lone:
        subject = RunSubject(kind="part", root_id=root, part_ids=[root])
        return RunManifest(subject=subject, started_at=_TRV_START, parts=evidence)
    subject = RunSubject(kind="robot", root_id=root)
    return RunManifest(subject=subject, robot_id=root, started_at=_TRV_START, parts=evidence)


def _trv_session(ref: str | None = DEVICE_REF) -> BenchSessionOut:
    return _sub_record(device={"device_ref": ref} if ref else None)


async def _trv_record(
    db: AsyncSession,
    project: uuid.UUID,
    manifest: RunManifest,
    benches: Sequence[BenchSessionOut] = (),
    viewer: uuid.UUID | None = None,
) -> list[RunRevision]:
    with bind_scope(GraphReadScope(project, viewer_id=viewer)):
        return await record_revisions(db, project, manifest, benches)


def _trv_of(rows: Sequence[RunRevision], what: str) -> list[RunRevision]:
    return [row for row in rows if row.what == what]


async def _trv_arm(db: AsyncSession) -> tuple[uuid.UUID, FakeArm, RunManifest]:
    project = await _sub_project(db)
    arm = await seed_fake_arm(db, project, user_id=None)
    return project, arm, _trv_manifest(arm.robot, arm.parts)


async def _trv_plan(
    db: AsyncSession, project: uuid.UUID, brain: uuid.UUID, status: str, sha: str, at: datetime
) -> None:
    db.add(
        GraphEntity(
            project_id=project,
            kind=kinds.HARDWARE_PRESENCE_PLAN,
            domain=Domain.RUNTIME,
            origin="system",
            name="Prepared presence firmware",
            attrs={"brain_id": str(brain), "status": status, "binary_sha256": sha},
            updated_at=at,
        )
    )
    await db.flush()


async def _trv_code_root(
    db: AsyncSession, project: uuid.UUID, robot: uuid.UUID, brain: uuid.UUID, **source: Any
) -> uuid.UUID:
    """A code root under a source, and the reviewed host above `brain` that names it. `head`
    and `branch` make the source a local clone with its root entity; else `cursor` is hosted."""
    head, branch = source.pop("head", None), source.pop("branch", None)
    project_row = await db.get(Project, project)
    assert project_row is not None
    kind = SourceType.LOCAL if head is not None else _TRV_HOSTED
    row = Source(
        project_id=project,
        team_id=project_row.team_id,
        type=kind,
        name="firmware repository",
        status=SourceStatus.CONNECTED,
        cursor=source.get("cursor", {}),
        last_synced_at=_TRV_SYNCED,
    )
    db.add(row)
    await db.flush()
    root = _trv_node(project, kinds.CODE_FILE, Domain.CODE, "firmware", source_id=row.id)
    host = _trv_node(project, kinds.HARDWARE_BRAIN, Domain.ELECTRICAL, "bench computer")
    host.origin, host.attrs = "manual", {"managed_by": HOST_MARKER, "brain_kind": "host"}
    db.add_all([root, host])
    if head is not None:
        clone = _trv_node(project, "local_clone", Domain.CODE, "checkout", source_id=row.id)
        clone.external_ref, clone.attrs = "clone:", {"head": head, "branch": branch}
        db.add(clone)
    await db.flush()
    attrs = {"managed_by": HOST_MARKER, "robot_id": str(robot), "software_entity_id": str(root.id)}
    await write_edge(
        db,
        project_id=project,
        src_id=robot,
        dst_id=host.id,
        relation_type=MEMBERSHIP,
        origin="manual",
        confidence=1.0,
        evidence=[],
        created_by=None,
        attrs=serving(attrs, {str(brain)}),
        edge_id=uuid.uuid5(robot, f"{HOST_MARKER}:{robot}:{host.id}"),
        managed_by=HOST_MARKER,
    )
    return root.id


def _trv_node(
    project: uuid.UUID, kind: str, domain: Domain, name: str, **fields: Any
) -> GraphEntity:
    return GraphEntity(
        project_id=project, kind=kind, domain=domain, origin="connector", name=name, **fields
    )


async def _trv_cad(
    db: AsyncSession, project: uuid.UUID, part: uuid.UUID, **attrs: Any
) -> uuid.UUID:
    """A CAD node and the matched identity link to `part`."""
    node = _trv_node(project, kinds.PART, Domain.MECHANICAL, "servo bracket")
    node.attrs = {"is_assembly": False, **attrs}
    db.add(node)
    await db.flush()
    await write_edge(
        db,
        project_id=project,
        src_id=node.id,
        dst_id=part,
        relation_type=RELATION_SAME_AS,
        origin=LINK_ORIGIN,
        confidence=0.9,
        evidence=[],
        created_by=None,
        attrs={"matched": True},
    )
    return node.id


# ---------------------------------------------------------------------------- firmware build


async def test_firmware_is_unknown_without_a_flashed_plan_never_from_a_prepared_or_unknown_one(
    db: AsyncSession,
) -> None:
    project, arm, manifest = await _trv_arm(db)
    await _trv_plan(db, project, arm.brain, "prepared", "a" * 64, _TRV_SYNCED)
    await _trv_plan(db, project, arm.brain, "unknown", "b" * 64, _TRV_SYNCED)

    (row,) = _trv_of(await _trv_record(db, project, manifest, [_trv_session()]), "firmware_build")

    assert (row.subject_id, row.state, row.value, row.reason) == (
        arm.brain,
        "unknown",
        None,
        "no producer",
    )


async def test_firmware_is_recorded_from_the_newest_flashed_plan(db: AsyncSession) -> None:
    project, arm, manifest = await _trv_arm(db)
    newer = _TRV_SYNCED + timedelta(hours=1)
    await _trv_plan(db, project, arm.brain, "flashed", "a" * 64, _TRV_SYNCED)
    await _trv_plan(db, project, arm.brain, "flashed", "c" * 64, newer)
    await _trv_plan(db, project, arm.brain, "prepared", "d" * 64, newer + timedelta(hours=1))

    (row,) = _trv_of(await _trv_record(db, project, manifest, [_trv_session()]), "firmware_build")

    assert (row.state, row.value, row.label, row.producer) == (
        "recorded",
        "c" * 64,
        _TRV_FLASHED,
        "presence_plan",
    )
    assert row.as_of == newer and row.subject_name == "fake brain"


async def test_the_robots_brain_is_found_among_its_focus_ids_with_no_session(
    db: AsyncSession,
) -> None:
    project, arm, manifest = await _trv_arm(db)

    rows = _trv_of(await _trv_record(db, project, manifest), "firmware_build")

    assert [row.subject_id for row in rows] == [arm.brain]


async def test_a_lone_parts_brain_is_found_through_its_sessions_device_ref(
    db: AsyncSession,
) -> None:
    project = await _sub_project(db)
    part = await _sub_lone(db, project)
    brain = endpoint_id(project, "usb:BOARD-0001")
    db.add(_trv_node(project, kinds.HARDWARE_BRAIN, Domain.ELECTRICAL, "lone board", id=brain))
    await db.flush()
    await _trv_plan(db, project, brain, "flashed", "e" * 64, _TRV_SYNCED)
    manifest = _trv_manifest(part, [part], lone=True)

    rows = await _trv_record(db, project, manifest, [_trv_session("usb:BOARD-0001")])

    (row,) = _trv_of(rows, "firmware_build")
    assert (row.subject_id, row.value) == (brain, "e" * 64)
    assert (
        _trv_of(await _trv_record(db, project, manifest, [_trv_session(None)]), "firmware_build")
        == []
    )


# ------------------------------------------------------------------- code commit, working copy


async def test_a_hosted_sources_cursor_gives_the_full_sha_and_its_branch_label(
    db: AsyncSession,
) -> None:
    project, arm, manifest = await _trv_arm(db)
    cursor = {"sha": _TRV_SHA, "branch": "main"}
    root = await _trv_code_root(db, project, arm.robot, arm.brain, cursor=cursor)

    rows = await _trv_record(db, project, manifest, [_trv_session()])

    (commit,) = _trv_of(rows, "code_commit")
    assert (commit.subject_id, commit.state, commit.value) == (root, "recorded", _TRV_SHA)
    assert (commit.label, commit.producer, commit.as_of) == (
        "as last synced · main",
        "source_sync",
        _TRV_SYNCED,
    )
    (copy,) = _trv_of(rows, "working_copy")
    assert (copy.subject_id, copy.state, copy.value) == (root, "not_applicable", None)


async def test_a_local_clone_gives_its_roots_head_and_an_unknown_working_copy(
    db: AsyncSession,
) -> None:
    project, arm, manifest = await _trv_arm(db)
    await _trv_code_root(
        db, project, arm.robot, arm.brain, head="0123456789ab", branch="bench-fixes"
    )

    rows = await _trv_record(db, project, manifest, [_trv_session()])

    (commit,) = _trv_of(rows, "code_commit")
    assert (commit.value, commit.label) == ("0123456789ab", "as last synced · bench-fixes")
    (copy,) = _trv_of(rows, "working_copy")
    assert (copy.state, copy.reason) == ("unknown", "no producer")


async def test_no_host_edge_above_the_brains_gives_no_code_row(db: AsyncSession) -> None:
    project, arm, manifest = await _trv_arm(db)
    other = await _sub_lone(db, project, "spare board")
    await _trv_code_root(db, project, arm.robot, other, cursor={"sha": _TRV_SHA})

    rows = await _trv_record(db, project, manifest, [_trv_session()])

    assert _trv_of(rows, "code_commit") == [] and _trv_of(rows, "working_copy") == []


async def test_no_path_or_secret_is_kept_in_a_value_or_a_label(db: AsyncSession) -> None:
    project, arm, manifest = await _trv_arm(db)
    cursor = {"sha": _TRV_SHA, "branch": "/home/x/work", "token": "abc"}
    await _trv_code_root(db, project, arm.robot, arm.brain, cursor=cursor)
    await _trv_cad(db, project, arm.parts[0], observed_microversion="/home/x/cad")

    rows = await _trv_record(db, project, manifest, [_trv_session()])

    (commit,) = _trv_of(rows, "code_commit")
    assert commit.label == "[local path omitted]"
    (cad,) = _trv_of(rows, "cad_revision")
    assert (cad.state, cad.value) == ("unknown", None)
    texts = [text for row in rows for text in (row.value, row.label, row.reason) if text]
    assert not [text for text in texts if "/home" in text or "abc" == text]


# ----------------------------------------------------------------------------- CAD revision


async def test_the_cad_revision_is_the_linked_nodes_document_version(db: AsyncSession) -> None:
    project, arm, manifest = await _trv_arm(db)
    versioned = await _trv_cad(db, project, arm.parts[0], observed_microversion="9f1c2d")
    bare = await _trv_cad(db, project, arm.parts[1])

    rows = {
        row.subject_id: row
        for row in _trv_of(await _trv_record(db, project, manifest), "cad_revision")
    }

    assert set(rows) == {versioned, bare}
    assert (rows[versioned].state, rows[versioned].value, rows[versioned].label) == (
        "recorded",
        "9f1c2d",
        "document version",
    )
    assert (rows[versioned].producer, rows[bare].state, rows[bare].reason) == (
        "cad_sync",
        "unknown",
        "no producer",
    )


# --------------------------------------------------------------------------- config version


async def _trv_entry(db: AsyncSession, part: uuid.UUID) -> SolusEntry:
    entry = await db.scalar(select(SolusEntry).where(SolusEntry.configured_entity_id == part))
    assert entry is not None
    return entry


async def test_the_config_digest_follows_the_payload_not_the_version(db: AsyncSession) -> None:
    project, arm, manifest = await _trv_arm(db)
    part = arm.parts[0]

    def config_of(rows: list[RunRevision]) -> RunRevision:
        return next(row for row in _trv_of(rows, "config_version") if row.subject_id == part)

    first = config_of(await _trv_record(db, project, manifest))
    entry = await _trv_entry(db, part)
    entry.config_version += 1
    await db.flush()
    bumped = config_of(await _trv_record(db, project, manifest))
    entry.payload = {**(entry.payload or {}), "note": "moved"}
    await db.flush()
    moved = config_of(await _trv_record(db, project, manifest))

    assert len(_trv_of(await _trv_record(db, project, manifest), "config_version")) == 6
    assert (first.state, first.producer, first.label) == (
        "recorded",
        "hardware_config",
        "version 1",
    )
    assert first.value is not None and len(first.value) == 64
    assert (bumped.value, bumped.label) == (first.value, "version 2")
    assert moved.value != first.value and moved.label == "version 2"


# ------------------------------------------------------------------------ scope and bounds


async def test_a_hidden_brain_node_or_entry_gives_no_row_for_a_teammate(db: AsyncSession) -> None:
    project, arm, manifest = await _trv_arm(db)
    await _trv_plan(db, project, arm.brain, "flashed", "a" * 64, _TRV_SYNCED)
    node = await _trv_cad(db, project, arm.parts[1], observed_microversion="77")
    await _sub_hide(db, ALICE_ID, arm.brain, node, arm.parts[2])
    await db.flush()

    theirs = await _trv_record(db, project, manifest, [_trv_session()], viewer=BOB_ID)
    hers = await _trv_record(db, project, manifest, [_trv_session()], viewer=ALICE_ID)

    assert _trv_of(theirs, "firmware_build") == [] and _trv_of(theirs, "cad_revision") == []
    assert arm.parts[2] not in {row.subject_id for row in _trv_of(theirs, "config_version")}
    assert [row.subject_id for row in _trv_of(hers, "firmware_build")] == [arm.brain]
    assert [row.subject_id for row in _trv_of(hers, "cad_revision")] == [node]
    assert arm.parts[2] in {row.subject_id for row in _trv_of(hers, "config_version")}


async def test_at_most_max_revisions_rows_are_kept_the_first_ones(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, arm, manifest = await _trv_arm(db)
    whole = await _trv_record(db, project, manifest, [_trv_session()])
    monkeypatch.setattr(run_revisions, "MAX_REVISIONS", 3)

    capped = await _trv_record(db, project, manifest, [_trv_session()])

    assert len(whole) == 7 and capped == whole[:3]
