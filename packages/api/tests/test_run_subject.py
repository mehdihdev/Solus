"""SOLUSDEV-330 P1-09: what a run is of (its subject), in the models, the snapshot and the store
(docs/api/bench-runs.md, "The run's subject" to "The record's attrs").

A run stored before P1 names a robot and no subject: it still loads, and the subject is derived.
Every graph read here is the caller's: `bind_scope` stands for the member a route or a tool
bound, and an unbound scope hides nothing."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from conftest import me
from fastapi import FastAPI
from fixtures.fake_arm import DEVICE_REF, FakeArm, seed_fake_arm
from httpx import AsyncClient
from pydantic import ValidationError
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.hardware.config import (
    EntityHardwareConfig,
    FieldProvenance,
    PartConfig,
    ProvenanceRecord,
    TelemetryChannel,
)
from solus_api.hardware.store import put_entity_config
from solus_api.livebench.bench_subject_types import BenchSubject
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunManifest, RunSubject, RunSummary
from solus_api.livebench.runs.snapshot import (
    snapshot_subject,
    subject_of_sessions,
    validate_references,
)
from solus_api.livebench.sessions import BenchSessionOut
from solus_api.models import Domain, GraphEntity, SolusEntry
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_router import _hw_project

_RS_START = datetime(2026, 11, 3, 10, 0, tzinfo=UTC)
_RS_LONE_REF = "usb:LONE-BOARD-0001"


def _rs_old_summary(**fields: Any) -> dict[str, Any]:
    """A summary as a record stored before P1 holds it: no `subject`, no `session_ids`."""
    return {
        "id": str(uuid.uuid4()),
        "robot_id": str(uuid.uuid4()),
        "session_id": None,
        "name": "a run",
        "origin": "live",
        "status": "completed",
        "started_at": _RS_START.isoformat(),
        "ended_at": None,
        "packet_count": 0,
        "drop_count": 0,
        "artifact_id": None,
        **fields,
    }


def _rs_old_manifest(robot: uuid.UUID, *parts: uuid.UUID, **fields: Any) -> dict[str, Any]:
    """A manifest as an artifact stored before P1 holds it: a robot and no `subject`."""
    return {
        "schema_version": 1,
        "robot_id": str(robot),
        "started_at": _RS_START.isoformat(),
        "parts": [
            {"entity_id": str(part), "name": f"part {n}", "device_id": f"arm/{n}"}
            for n, part in enumerate(parts)
        ],
        **fields,
    }


def _rs_summary(**fields: Any) -> RunSummary:
    base = _rs_old_summary()
    if "subject" in fields and "robot_id" not in fields:
        base.pop("robot_id")
    return RunSummary.model_validate({**base, **fields})


def _rs_bench(**fields: Any) -> BenchSessionOut:
    """One session record as the manager hands it out."""
    base: dict[str, Any] = {
        "id": uuid.uuid4(),
        "mode": "real",
        "provider": "robot",
        "status": "active",
        "link": "connected",
        "label": "a session",
        "created_at": _RS_START,
        "ended_at": None,
        "device": None,
        "device_ids": [],
        "counts": {"ingested": 0, "unresolved": 0},
        "last_summary": None,
    }
    return BenchSessionOut(**{**base, **fields})


def _rs_part_bench(part: uuid.UUID, *, resolved: bool = True) -> BenchSessionOut:
    return _rs_bench(
        provider="hardware",
        subject=BenchSubject(kind="part", root_id=part, name="lone board"),
        robot_entity_id=part,
        part_ids=[part] if resolved else [],
    )


def _rs_rootless_key(*parts: uuid.UUID) -> str:
    return hashlib.sha256(",".join(sorted(str(part) for part in parts)).encode()).hexdigest()


# ------------------------------------------------------------------------------ loading


def test_an_old_summary_loads_and_gains_the_derived_robot_subject() -> None:
    robot, session = uuid.uuid4(), uuid.uuid4()

    info = RunSummary.model_validate(_rs_old_summary(robot_id=str(robot), session_id=str(session)))

    assert info.subject == RunSubject(kind="robot", root_id=robot, part_ids=[], source="live")
    assert (info.robot_id, info.session_id, info.session_ids) == (robot, session, [session])


@pytest.mark.parametrize(
    ("origin", "source"),
    [("live", "live"), ("synthetic", "live"), ("sim", "sim_session"), ("recorded", "recording")],
)
def test_an_old_summarys_source_comes_from_its_origin(origin: str, source: str) -> None:
    info = RunSummary.model_validate(_rs_old_summary(origin=origin))

    assert info.subject is not None and info.subject.source == source


def test_an_old_manifest_loads_and_its_derived_subject_lists_its_parts() -> None:
    robot, first, second = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    manifest = RunManifest.model_validate(_rs_old_manifest(robot, first, second))

    assert manifest.subject == RunSubject(
        kind="robot", root_id=robot, part_ids=sorted([first, second]), source="live"
    )
    assert manifest.robot_id == robot


def test_an_old_sim_manifest_derives_a_sim_session_source() -> None:
    manifest = RunManifest.model_validate(
        _rs_old_manifest(uuid.uuid4(), sim={"provider": "a simulator"})
    )

    assert manifest.subject is not None and manifest.subject.source == "sim_session"


def test_a_manifest_built_from_models_derives_the_same_subject() -> None:
    robot, part = uuid.uuid4(), uuid.uuid4()
    loaded = RunManifest.model_validate(_rs_old_manifest(robot, part))

    built = RunManifest(robot_id=robot, started_at=_RS_START, parts=loaded.parts)

    assert built.subject == loaded.subject
    assert built.subject is not None and built.subject.part_ids == [part]


def test_a_run_that_names_neither_a_subject_nor_a_robot_is_refused() -> None:
    summary = _rs_old_summary()
    summary.pop("robot_id")
    manifest = _rs_old_manifest(uuid.uuid4())
    manifest.pop("robot_id")

    with pytest.raises(ValidationError):
        RunSummary.model_validate(summary)
    with pytest.raises(ValidationError):
        RunManifest.model_validate(manifest)
    with pytest.raises(ValidationError):
        RunSummary.model_validate(_rs_old_summary(robot_id=None))


def test_a_robot_subject_fills_the_robot_id_and_refuses_another() -> None:
    robot = uuid.uuid4()
    subject = {"kind": "robot", "root_id": str(robot)}

    assert _rs_summary(subject=subject).robot_id == robot
    assert _rs_summary(subject=subject, robot_id=str(robot)).robot_id == robot
    manifest = _rs_old_manifest(robot, subject=subject)
    manifest.pop("robot_id")
    assert RunManifest.model_validate(manifest).robot_id == robot
    with pytest.raises(ValidationError):
        _rs_summary(subject=subject, robot_id=str(uuid.uuid4()))
    with pytest.raises(ValidationError):
        RunManifest.model_validate(_rs_old_manifest(uuid.uuid4(), subject=subject))


def test_a_part_subject_never_carries_a_robot_id() -> None:
    part = uuid.uuid4()
    subject = {"kind": "part", "root_id": str(part), "part_ids": [str(part)]}

    info = _rs_summary(subject=subject)
    assert (info.robot_id, info.subject) == (
        None,
        RunSubject(kind="part", root_id=part, part_ids=[part]),
    )
    with pytest.raises(ValidationError):
        _rs_summary(subject=subject, robot_id=str(uuid.uuid4()))
    with pytest.raises(ValidationError):
        RunManifest.model_validate(_rs_old_manifest(uuid.uuid4(), subject=subject))
    with pytest.raises(ValidationError):
        _rs_summary(subject={"kind": "parts", "part_ids": [str(part)]}, robot_id=str(part))


@pytest.mark.parametrize(
    "subject",
    [
        {"kind": "part", "root_id": str(uuid.UUID(int=7))},
        {"kind": "part", "root_id": str(uuid.UUID(int=7)), "part_ids": [str(uuid.UUID(int=8))]},
        {
            "kind": "part",
            "root_id": str(uuid.UUID(int=7)),
            "part_ids": [str(uuid.UUID(int=7)), str(uuid.UUID(int=8))],
        },
        {"kind": "part", "part_ids": [str(uuid.UUID(int=7))]},
        {"kind": "parts", "root_id": str(uuid.UUID(int=7))},
        {"kind": "parts"},
        {"kind": "device", "part_ids": [str(uuid.UUID(int=7))]},
        {"kind": "parts", "part_ids": [str(uuid.UUID(int=7))], "surprise": True},
        {"kind": "parts", "part_ids": [str(uuid.UUID(int=n)) for n in range(1, 258)]},
    ],
)
def test_a_subject_that_does_not_state_its_parts_as_its_kind_must_is_refused(
    subject: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        RunSubject.model_validate(subject)
    with pytest.raises(ValidationError):
        _rs_summary(subject=subject)


def test_a_subjects_part_ids_are_kept_sorted() -> None:
    low, high = uuid.UUID(int=1), uuid.UUID(int=2)

    subject = RunSubject(kind="parts", part_ids=[high, low])

    assert (subject.part_ids, subject.root_id, subject.source) == ([low, high], None, "live")


def test_session_id_and_session_ids_stay_consistent() -> None:
    first, second = uuid.uuid4(), uuid.uuid4()

    none = _rs_summary()
    assert (none.session_id, none.session_ids) == (None, [])
    one = _rs_summary(session_id=str(first))
    assert (one.session_id, one.session_ids) == (first, [first])
    filled = _rs_summary(session_ids=[str(first), str(second)])
    assert (filled.session_id, filled.session_ids) == (first, [first, second])
    both = _rs_summary(session_id=str(first), session_ids=[str(first), str(second)])
    assert (both.session_id, both.session_ids) == (first, [first, second])
    with pytest.raises(ValidationError):
        _rs_summary(session_id=str(second), session_ids=[str(first), str(second)])
    with pytest.raises(ValidationError):
        _rs_summary(session_id=str(first), session_ids=[])
    with pytest.raises(ValidationError):
        _rs_summary(session_ids=[str(uuid.uuid4()) for _ in range(5)])


def test_a_dumped_run_loads_back_as_it_was() -> None:
    part = uuid.uuid4()
    stated = _rs_summary(
        subject={"kind": "part", "root_id": str(part), "part_ids": [str(part)]},
        session_ids=[str(uuid.uuid4())],
    )
    derived = RunSummary.model_validate(_rs_old_summary(origin="recorded"))
    manifest = RunManifest.model_validate(_rs_old_manifest(uuid.uuid4(), uuid.uuid4()))

    for info in (stated, derived):
        assert RunSummary.model_validate(info.model_dump(mode="json")) == info
    assert RunManifest.model_validate_json(manifest.model_dump_json()) == manifest


# --------------------------------------------------------------------------- assignment


@pytest.mark.parametrize("stated", [False, True])
def test_assigning_a_field_keeps_the_subject_and_changes_nothing_else(stated: bool) -> None:
    part = uuid.uuid4()
    info = (
        _rs_summary(
            status="running",
            subject={
                "kind": "parts",
                "part_ids": [str(part)],
                "source": "sim_session",
            },
            session_ids=[str(uuid.uuid4()), str(uuid.uuid4())],
        )
        if stated
        else RunSummary.model_validate(_rs_old_summary(status="running", origin="recorded"))
    )
    before = info.model_dump(mode="json")

    info.status = "completed"
    info.packet_count = 12

    assert info.model_dump(mode="json") == {**before, "status": "completed", "packet_count": 12}


def test_assigning_on_a_manifest_keeps_its_subject() -> None:
    robot, part = uuid.uuid4(), uuid.uuid4()
    derived = RunManifest.model_validate(_rs_old_manifest(robot, part))
    stated = RunManifest.model_validate(
        {
            **_rs_old_manifest(robot),
            "robot_id": None,
            "subject": {"kind": "part", "root_id": str(part), "part_ids": [str(part)]},
        }
    )

    for manifest in (derived, stated):
        before = manifest.model_dump(mode="json")
        manifest.findings = []
        manifest.packets = []
        assert manifest.model_dump(mode="json") == before


def test_assigning_a_robot_id_moves_a_robot_subjects_root_with_it() -> None:
    """The existing run tests build a manifest and then name the robot: the two stay one fact,
    and the dump still loads."""
    part, robot = uuid.uuid4(), uuid.uuid4()
    derived = RunManifest.model_validate(_rs_old_manifest(uuid.uuid4(), part))
    stated = _rs_summary(
        subject={"kind": "robot", "root_id": str(uuid.uuid4()), "source": "sim_session"}
    )

    derived.robot_id = robot
    stated.robot_id = robot

    assert derived.subject == RunSubject(kind="robot", root_id=robot, part_ids=[part])
    assert stated.subject == RunSubject(kind="robot", root_id=robot, source="sim_session")
    assert RunManifest.model_validate_json(derived.model_dump_json()) == derived
    assert RunSummary.model_validate(stated.model_dump(mode="json")) == stated


def test_assigning_a_subject_sets_the_robot_id_it_states() -> None:
    robot, part = uuid.uuid4(), uuid.uuid4()
    info = RunSummary.model_validate(_rs_old_summary())

    info.subject = RunSubject(kind="robot", root_id=robot)
    assert info.model_dump(include={"robot_id"}) == {"robot_id": robot}
    info.subject = RunSubject(kind="part", root_id=part, part_ids=[part])
    assert info.model_dump(include={"robot_id"}) == {"robot_id": None}
    assert RunSummary.model_validate(info.model_dump(mode="json")) == info


def test_an_assignment_that_breaks_the_subject_is_refused_and_changes_nothing() -> None:
    part = uuid.uuid4()
    info = _rs_summary(subject={"kind": "part", "root_id": str(part), "part_ids": [str(part)]})
    manifest = RunManifest.model_validate(_rs_old_manifest(uuid.uuid4()))
    before = (info.model_dump(mode="json"), manifest.model_dump(mode="json"))

    with pytest.raises(ValidationError):
        info.robot_id = uuid.uuid4()  # a part run has no robot
    for run in (info, manifest):
        with pytest.raises(ValidationError):
            run.subject = None
    with pytest.raises(ValidationError):
        manifest.robot_id = "not an id"  # type: ignore[assignment]
    with pytest.raises(ValidationError):
        manifest.robot_id = None  # a robot run names its robot

    assert (info.model_dump(mode="json"), manifest.model_dump(mode="json")) == before


def test_assigning_session_ids_moves_the_session_id_and_another_session_id_is_refused() -> None:
    first, second = uuid.uuid4(), uuid.uuid4()
    info = _rs_summary(session_id=str(first))

    info.session_ids = [second, first]
    assert (info.session_id, info.session_ids) == (second, [second, first])
    for other in (first, None):
        with pytest.raises(ValidationError):
            info.session_id = other
    assert (info.session_id, info.session_ids) == (second, [second, first])
    info.session_ids = []
    assert (info.session_id, info.session_ids) == (None, [])


# ------------------------------------------------------------------- subject_of_sessions


def test_one_robot_session_gives_a_robot_subject() -> None:
    robot, part = uuid.uuid4(), uuid.uuid4()
    stated = _rs_bench(
        subject=BenchSubject(kind="robot", root_id=robot, name="arm"),
        robot_entity_id=robot,
        part_ids=[part],
    )
    before_p1 = _rs_bench(robot_entity_id=robot)

    for bench in (stated, before_p1):
        assert subject_of_sessions([bench]) == RunSubject(kind="robot", root_id=robot)


def test_one_lone_part_session_gives_a_part_subject() -> None:
    part = uuid.uuid4()

    for resolved in (True, False):
        subject = subject_of_sessions([_rs_part_bench(part, resolved=resolved)])
        assert subject == RunSubject(kind="part", root_id=part, part_ids=[part])


def test_a_parts_session_gives_parts_with_the_robot_as_root() -> None:
    robot, first, second = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    bench = _rs_bench(
        provider="parts",
        subject=BenchSubject(kind="parts", root_id=robot, name="arm", part_ids=[first, second]),
        robot_entity_id=robot,
        part_ids=[second],
    )

    # the recorded parts are the ones that resolved, not every picked one
    assert subject_of_sessions([bench]) == RunSubject(
        kind="parts", root_id=robot, part_ids=[second]
    )


def test_two_sessions_of_two_roots_give_parts_with_no_root() -> None:
    first, second = uuid.uuid4(), uuid.uuid4()

    subject = subject_of_sessions([_rs_part_bench(first), _rs_part_bench(second)])

    assert subject == RunSubject(kind="parts", root_id=None, part_ids=sorted([first, second]))


def test_two_sessions_of_one_robot_keep_the_robot_as_root() -> None:
    robot, first, second = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    def picked(part: uuid.UUID) -> BenchSessionOut:
        return _rs_bench(
            provider="parts",
            subject=BenchSubject(kind="parts", root_id=robot, name="arm", part_ids=[part]),
            robot_entity_id=robot,
            part_ids=[part],
        )

    whole = _rs_bench(
        subject=BenchSubject(kind="robot", root_id=robot, name="arm"), robot_entity_id=robot
    )

    assert subject_of_sessions([picked(first), picked(second)]) == RunSubject(
        kind="parts", root_id=robot, part_ids=sorted([first, second])
    )
    assert subject_of_sessions([picked(first), whole]) == RunSubject(kind="robot", root_id=robot)


def test_a_sim_session_gives_the_sim_session_source() -> None:
    robot, part = uuid.uuid4(), uuid.uuid4()
    adopted = _rs_bench(
        mode="sim",
        provider="a simulator",
        subject=BenchSubject(kind="scene", name="a scene"),
        robot_entity_id=robot,
    )

    assert subject_of_sessions([adopted]) == RunSubject(
        kind="robot", root_id=robot, source="sim_session"
    )
    mixed = subject_of_sessions([_rs_part_bench(part), adopted])
    assert (mixed.kind, mixed.root_id, mixed.source) == ("parts", None, "sim_session")


def test_a_raw_device_session_gives_the_parts_it_resolved() -> None:
    part = uuid.uuid4()
    device = _rs_bench(
        provider="serial", subject=BenchSubject(kind="device", name="a board"), part_ids=[part]
    )

    assert subject_of_sessions([device]) == RunSubject(kind="parts", part_ids=[part])


def test_sessions_with_nothing_to_name_are_nothing_to_record() -> None:
    device = _rs_bench(provider="serial", subject=BenchSubject(kind="device", name="a board"))

    for benches in ([], [device], [device, device]):
        with pytest.raises(APIError) as refused:
            subject_of_sessions(benches)
        assert (refused.value.status_code, refused.value.code) == (409, "nothing_to_record")


# ----------------------------------------------------------------------- snapshot_subject


async def _project_of(client: AsyncClient, headers: dict[str, str]) -> tuple[uuid.UUID, uuid.UUID]:
    """A project and the member who made it."""
    project, _ = await _hw_project(client, headers)
    return uuid.UUID(project), uuid.UUID((await me(client, headers))["id"])


async def _lone_part(
    db: AsyncSession, project: uuid.UUID, name: str = "lone board", ref: str = _RS_LONE_REF
) -> GraphEntity:
    """A part on no robot, with its own config: one position channel."""
    part = GraphEntity(
        project_id=project,
        kind=kinds.PART,
        domain=Domain.ELECTRICAL,
        origin="manual",
        name=name,
        external_ref=ref,
    )
    db.add(part)
    await db.flush()
    await put_entity_config(
        db,
        project,
        part,
        EntityHardwareConfig(
            entity_id=part.id,
            component=PartConfig(telemetry=[TelemetryChannel(name="board.position", unit="deg")]),
            provenance={"component": ProvenanceRecord(by=FieldProvenance.USER)},
        ),
        expected_version=0,
        created_by=None,
    )
    await db.commit()
    return part


async def _arm(db: AsyncSession, project: uuid.UUID) -> FakeArm:
    arm = await seed_fake_arm(db, project, user_id=None)
    await db.commit()
    return arm


async def _hide(db: AsyncSession, onboarder: uuid.UUID, *ids: uuid.UUID) -> None:
    """Keep hardware out of the graph: its onboarder's alone (docs/api/hardware.md §1a)."""
    for entity_id in ids:
        row = await db.get(GraphEntity, entity_id, populate_existing=True)
        assert row is not None
        row.attrs = {**row.attrs, **visibility_attrs(in_graph=False, onboarded_by=onboarder)}
    await db.commit()


async def test_snapshot_subject_for_a_lone_part_is_its_evidence_and_its_config(
    client: AsyncClient, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project, _ = await _project_of(client, alice_headers)
    part = await _lone_part(db, project)
    bench = _rs_part_bench(part.id)

    manifest = await snapshot_subject(db, project, subject_of_sessions([bench]), [bench])

    assert manifest.robot_id is None
    assert manifest.subject == RunSubject(kind="part", root_id=part.id, part_ids=[part.id])
    (evidence,) = manifest.parts
    assert (evidence.entity_id, evidence.name, evidence.device_id) == (
        part.id,
        "lone board",
        _RS_LONE_REF,
    )
    assert (evidence.position_signal, evidence.position_unit) == ("board.position", "deg")
    assert sorted((item.entity_id, item.kind) for item in manifest.snapshots) == [
        (part.id, "hardware_config"),
        (part.id, "part"),
    ]


async def test_a_subject_part_another_part_resolved_on_the_sessions_is_not_found(
    client: AsyncClient, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project, _ = await _project_of(client, alice_headers)
    part = await _lone_part(db, project)
    other = await _lone_part(db, project, "another board", "usb:LONE-BOARD-0002")
    subject = RunSubject(kind="part", root_id=part.id, part_ids=[part.id])

    with pytest.raises(APIError) as refused:
        await snapshot_subject(db, project, subject, [_rs_part_bench(other.id)])
    assert (refused.value.status_code, refused.value.code) == (404, "not_found")


async def test_a_part_subject_over_sessions_that_resolved_nothing_is_nothing_to_record(
    client: AsyncClient, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project, _ = await _project_of(client, alice_headers)
    part = await _lone_part(db, project)
    subject = RunSubject(kind="part", root_id=part.id, part_ids=[part.id])

    for benches in ([_rs_part_bench(part.id, resolved=False)], []):
        with pytest.raises(APIError) as refused:
            await snapshot_subject(db, project, subject, benches)
        assert (refused.value.status_code, refused.value.code) == (409, "nothing_to_record")


async def test_a_robot_snapshot_lists_the_robots_parts_as_its_subject(
    client: AsyncClient, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project, _ = await _project_of(client, alice_headers)
    arm = await _arm(db, project)
    subject = RunSubject(kind="robot", root_id=arm.robot, source="sim_session")
    stray = _rs_bench(robot_entity_id=arm.robot, device={"device_ref": "usb:SOMETHING-ELSE"})
    matching = _rs_bench(robot_entity_id=arm.robot, device={"device_ref": DEVICE_REF})

    manifest = await snapshot_subject(db, project, subject, [stray, matching])

    assert manifest.robot_id == arm.robot
    recorded = sorted(part.entity_id for part in manifest.parts)
    assert recorded == sorted(arm.parts)
    assert manifest.subject == RunSubject(
        kind="robot", root_id=arm.robot, part_ids=recorded, source="sim_session"
    )
    with pytest.raises(APIError) as refused:
        await snapshot_subject(db, project, subject, [stray])
    assert refused.value.status_code == 404


async def test_a_parts_snapshot_lists_exactly_the_recorded_parts(
    client: AsyncClient, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project, _ = await _project_of(client, alice_headers)
    arm = await _arm(db, project)
    picked = sorted([arm.parts[0], arm.parts[2]])
    bench = _rs_bench(
        provider="parts",
        subject=BenchSubject(kind="parts", root_id=arm.robot, name="arm", part_ids=picked),
        robot_entity_id=arm.robot,
        part_ids=picked,
    )

    manifest = await snapshot_subject(db, project, subject_of_sessions([bench]), [bench])

    assert manifest.robot_id is None
    assert manifest.subject == RunSubject(kind="parts", root_id=arm.robot, part_ids=picked)
    assert sorted(part.entity_id for part in manifest.parts) == picked
    by_id = {part.entity_id: part for part in manifest.parts}
    assert by_id[arm.parts[0]].position_signal == "servo1.position"
    assert by_id[arm.parts[2]].current_signal == "servo3.current"
    configs = {item.entity_id for item in manifest.snapshots if item.kind == "hardware_config"}
    assert configs == set(picked)


async def test_a_snapshot_never_reads_a_part_the_caller_cannot_see(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    project, alice = await _project_of(client, alice_headers)
    elsewhere, bob = await _project_of(client, bob_headers)
    part = await _lone_part(db, project)
    await _hide(db, alice, part.id)
    bench = _rs_part_bench(part.id)
    subject = subject_of_sessions([bench])

    with bind_scope(GraphReadScope(project, viewer_id=alice)):
        assert (await snapshot_subject(db, project, subject, [bench])).parts
    with bind_scope(GraphReadScope(project, viewer_id=bob)), pytest.raises(APIError) as hidden:
        await snapshot_subject(db, project, subject, [bench])
    assert (hidden.value.status_code, hidden.value.code) == (404, "not_found")
    with pytest.raises(APIError) as foreign:  # another team's project never reads this part
        await snapshot_subject(db, elsewhere, subject, [bench])
    assert (foreign.value.status_code, foreign.value.code) == (404, "not_found")


async def test_an_import_needs_a_robot(
    client: AsyncClient, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project, _ = await _project_of(client, alice_headers)
    part = await _lone_part(db, project)
    manifest = RunManifest(
        subject=RunSubject(kind="part", root_id=part.id, part_ids=[part.id]),
        started_at=_RS_START,
    )

    with pytest.raises(APIError) as refused:
        await validate_references(db, project, manifest)

    assert (refused.value.status_code, refused.value.code) == (422, "validation_error")


# ---------------------------------------------------------------------------------- store


async def _saved(
    db: AsyncSession,
    app: FastAPI,
    project: uuid.UUID,
    user: uuid.UUID,
    info: RunSummary,
    *,
    final: bool,
    roots: tuple[uuid.UUID, ...] = (),
) -> GraphEntity:
    """A run's record, saved once as a capture saves it."""
    record = run_store.new_record(project, info, user, roots=roots)
    db.add(record)
    await db.flush()
    manifest = RunManifest(robot_id=info.robot_id, subject=info.subject, started_at=_RS_START)
    await run_store.save(db, app.state.artifact_store, record, info, manifest, user, final=final)
    return record


async def _attrs(db: AsyncSession, run_id: uuid.UUID) -> dict[str, Any]:
    row = await db.get(GraphEntity, run_id, populate_existing=True)
    assert row is not None
    return dict(row.attrs)


def test_subject_ids_are_the_root_then_the_parts_each_once() -> None:
    robot, first, second = uuid.UUID(int=9), uuid.UUID(int=1), uuid.UUID(int=2)

    rooted = RunSubject(kind="robot", root_id=robot, part_ids=[second, first])
    assert run_store.subject_ids(rooted) == [str(robot), str(first), str(second)]
    assert run_store.subject_key(rooted) == str(robot)
    lone = RunSubject(kind="part", root_id=first, part_ids=[first])
    assert run_store.subject_ids(lone) == [str(first)]
    assert run_store.subject_key(lone) == str(first)
    rootless = RunSubject(kind="parts", part_ids=[second, first])
    assert run_store.subject_ids(rootless) == [str(first), str(second)]
    assert run_store.subject_key(rootless) == _rs_rootless_key(first, second)
    assert len(run_store.subject_key(rootless)) == 64


async def test_a_save_writes_the_subject_attrs_and_the_next_checkpoint_keeps_them(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project, alice = await _project_of(client, alice_headers)
    robot, first, second = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    parts = sorted([first, second])
    rooted = _rs_summary(
        status="running",
        subject={"kind": "robot", "root_id": str(robot), "part_ids": [str(p) for p in parts]},
    )
    rootless = _rs_summary(
        status="running", subject={"kind": "parts", "part_ids": [str(p) for p in parts]}
    )
    expected = {
        rooted.id: {
            "subject_ids": [str(robot), *(str(p) for p in parts)],
            "subject_roots": [str(robot)],
            "subject_key": str(robot),
        },
        rootless.id: {
            "subject_ids": [str(p) for p in parts],
            "subject_roots": [str(second), str(first)],
            "subject_key": _rs_rootless_key(first, second),
        },
    }

    def stated(attrs: dict[str, Any]) -> dict[str, Any]:
        return {key: attrs[key] for key in ("subject_ids", "subject_roots", "subject_key")}

    for info, roots in ((rooted, ()), (rootless, (second, first, second))):
        created = run_store.new_record(project, info, alice, roots=roots)
        assert stated(created.attrs) == expected[info.id]
        record = await _saved(db, app, project, alice, info, final=False, roots=roots)
        assert stated(await _attrs(db, info.id)) == expected[info.id]
        manifest = RunManifest(robot_id=info.robot_id, subject=info.subject, started_at=_RS_START)
        for final in (False, True):  # the next checkpoint, then the final save
            await run_store.save(
                db, app.state.artifact_store, record, info, manifest, alice, final=final
            )
            assert stated(await _attrs(db, info.id)) == expected[info.id]
    assert len(expected[rootless.id]["subject_key"]) == 64


async def test_a_final_save_adds_the_ledger_onto_the_counts_the_record_holds(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project, alice = await _project_of(client, alice_headers)
    info = _rs_summary(status="running")
    record = await _saved(db, app, project, alice, info, final=False)
    manifest = RunManifest(robot_id=info.robot_id, started_at=_RS_START)
    store = app.state.artifact_store
    assert "model_calls" not in await _attrs(db, info.id)

    await run_store.count_run_call(db, project, info.id, "summary")
    await db.commit()
    assert (await _attrs(db, info.id))["model_calls"] == {"summary": 1}

    ledger = {"model_calls": {"narrator": 2, "summary": 1}}
    await run_store.save(db, store, record, info, manifest, alice, final=False, extra_attrs=ledger)
    # a checkpoint keeps the counts and adds nothing: only the final save states the ledger
    assert (await _attrs(db, info.id))["model_calls"] == {"summary": 1}
    await run_store.count_run_call(db, project, info.id, "summary")
    await db.commit()

    await run_store.save(db, store, record, info, manifest, alice, final=True, extra_attrs=ledger)
    assert (await _attrs(db, info.id))["model_calls"] == {"summary": 3, "narrator": 2}
    await run_store.count_run_call(db, project, info.id, "summary")
    await db.commit()
    assert (await _attrs(db, info.id))["model_calls"] == {"summary": 4, "narrator": 2}


async def test_counting_a_call_is_refused_for_an_unknown_kind_and_a_run_out_of_reach(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    project, alice = await _project_of(client, alice_headers)
    elsewhere, _ = await _project_of(client, bob_headers)
    info = _rs_summary()
    await _saved(db, app, project, alice, info, final=False)

    with pytest.raises(ValueError, match="model call kind"):
        await run_store.count_run_call(db, project, info.id, "telepathy")
    for where, run_id in ((elsewhere, info.id), (project, uuid.uuid4())):
        with pytest.raises(APIError) as refused:
            await run_store.count_run_call(db, where, run_id, "summary")
        assert refused.value.status_code == 404
    assert "model_calls" not in await _attrs(db, info.id)


def test_a_detail_answers_one_subject_on_both_halves() -> None:
    robot, part = uuid.uuid4(), uuid.uuid4()
    # a legacy imported run: the summary alone derives `recording`, the manifest alone `live`
    info = RunSummary.model_validate(_rs_old_summary(robot_id=str(robot), origin="recorded"))
    manifest = RunManifest.model_validate(_rs_old_manifest(robot, part))
    one = {
        "kind": "robot",
        "root_id": str(robot),
        "part_ids": [str(part)],
        "source": "recording",
    }

    assert run_store.one_subject(info, manifest) == RunSubject.model_validate(one)
    detail = run_store.detail(info, manifest)
    assert detail["summary"]["subject"] == detail["manifest"]["subject"] == one
    assert detail["summary"]["robot_id"] == detail["manifest"]["robot_id"] == str(robot)
    # neither model was touched to say so
    assert info.subject is not None and info.subject.part_ids == []
    assert manifest.subject is not None and manifest.subject.source == "live"


def test_a_detail_of_a_part_run_keeps_the_flags_of_the_read() -> None:
    part = uuid.uuid4()
    subject = {"kind": "part", "root_id": str(part), "part_ids": [str(part)]}
    info = run_store.RunRead.model_validate(
        {**_rs_summary(subject=subject).model_dump(mode="json"), "baseline": True}
    )
    manifest = RunManifest(subject=info.subject, started_at=_RS_START)

    detail = run_store.detail(info, manifest)

    assert detail["summary"]["subject"] == detail["manifest"]["subject"]
    assert detail["summary"]["subject"]["part_ids"] == [str(part)]
    assert (detail["summary"]["baseline"], detail["summary"]["robot_id"]) == (True, None)


async def test_a_lone_hidden_parts_run_takes_the_parts_visibility(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    project, alice = await _project_of(client, alice_headers)
    _, bob = await _project_of(client, bob_headers)
    part = await _lone_part(db, project)
    await _hide(db, alice, part.id)
    hidden = {"in_graph": False, "onboarded_by": str(alice)}
    info = _rs_summary(
        subject={"kind": "part", "root_id": str(part.id), "part_ids": [str(part.id)]}
    )

    for final in (False, True):
        info = info.model_copy(update={"id": uuid.uuid4()})
        await _saved(db, app, project, alice, info, final=final)
        attrs = await _attrs(db, info.id)
        assert {key: attrs.get(key) for key in hidden} == hidden
        with bind_scope(GraphReadScope(project, viewer_id=alice)):
            assert (await run_store.record(db, project, info.id)).id == info.id
        with bind_scope(GraphReadScope(project, viewer_id=bob)), pytest.raises(APIError) as no:
            await run_store.record(db, project, info.id)
        assert no.value.status_code == 404
    # SOLUSDEV-330 P4 (decision 22): no `.solus` document; the record's flags are the run's own
    filed = await db.scalars(select(SolusEntry).where(SolusEntry.artifact_id == info.artifact_id))
    assert info.artifact_id is not None and filed.first() is None


async def test_a_rootless_run_is_hidden_while_one_of_its_roots_is(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project, alice = await _project_of(client, alice_headers)
    shown = await _lone_part(db, project)
    kept = await _lone_part(db, project, "another board", "usb:LONE-BOARD-0002")
    roots = (shown.id, kept.id)
    subject = {"kind": "parts", "part_ids": [str(part) for part in sorted(roots)]}

    in_graph = _rs_summary(subject=subject)
    await _saved(db, app, project, alice, in_graph, final=True, roots=roots)
    assert "in_graph" not in await _attrs(db, in_graph.id)

    await _hide(db, alice, kept.id)
    hidden = _rs_summary(subject=subject)
    record = await _saved(db, app, project, alice, hidden, final=False, roots=roots)
    flags = {"in_graph": False, "onboarded_by": str(alice)}
    assert {key: (await _attrs(db, hidden.id)).get(key) for key in flags} == flags
    # the next save reads the roots the record holds, not ones handed in again
    manifest = RunManifest(subject=hidden.subject, started_at=_RS_START)
    await run_store.save(db, app.state.artifact_store, record, hidden, manifest, alice, final=True)
    assert {key: (await _attrs(db, hidden.id)).get(key) for key in flags} == flags


def _rs_record(
    project: uuid.UUID, at: int, *, legacy: bool = False, marked: bool = False, **fields: Any
) -> GraphEntity:
    """A stored run `at` seconds after the start. `legacy`: as a record written before P1."""
    info = _rs_summary(**fields)
    row = run_store.new_record(project, info, uuid.uuid4())
    row.created_at = _RS_START + timedelta(seconds=at)
    row.updated_at = row.created_at
    attrs = {**row.attrs, "checkpoint_id": str(uuid.uuid4())}
    if legacy:
        attrs = {key: value for key, value in attrs.items() if not key.startswith("subject_")}
        attrs["summary"] = {
            key: value
            for key, value in attrs["summary"].items()
            if key not in ("subject", "session_ids")
        }
    row.attrs = {**attrs, **({"baseline": True} if marked else {})}
    return row


async def test_baseline_for_finds_a_run_by_its_subject_key_and_a_legacy_run_by_its_robot(
    client: AsyncClient, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project, _ = await _project_of(client, alice_headers)
    part, robot, old_robot = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    of_part = {"kind": "part", "root_id": str(part), "part_ids": [str(part)]}
    part_run = _rs_record(project, 1, marked=True, subject=of_part)
    unmarked = _rs_record(project, 2, subject=of_part)
    robot_run = _rs_record(project, 3, marked=True, robot_id=str(robot))
    legacy = _rs_record(project, 4, legacy=True, marked=True, robot_id=str(old_robot))
    # a run of several parts is not the baseline of one of them
    among = _rs_record(
        project, 5, marked=True, subject={"kind": "parts", "part_ids": [str(uuid.uuid4())]}
    )
    db.add_all([part_run, unmarked, robot_run, legacy, among])
    await db.commit()
    assert "subject_key" not in legacy.attrs and "subject" not in legacy.attrs["summary"]

    async def found(root: uuid.UUID) -> uuid.UUID | None:
        run = await run_store.baseline_for(db, project, root)
        return run.id if run is not None else None

    assert await found(part) == part_run.id
    assert await found(robot) == robot_run.id
    assert await found(old_robot) == legacy.id
    stated = run_store.summary(among).subject
    assert stated is not None and await found(stated.part_ids[0]) is None
    assert await found(uuid.uuid4()) is None


async def test_list_records_filters_by_subject_newest_first_with_the_cursor(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    project, alice = await _project_of(client, alice_headers)
    elsewhere, bob = await _project_of(client, bob_headers)
    robot, part, lone, old_robot = (uuid.uuid4() for _ in range(4))
    of_robot = {"kind": "robot", "root_id": str(robot), "part_ids": [str(part)]}
    of_lone = {"kind": "part", "root_id": str(lone), "part_ids": [str(lone)]}
    rows = {
        "robot_old": _rs_record(project, 1, subject=of_robot),
        "robot_new": _rs_record(project, 2, subject=of_robot),
        "lone": _rs_record(project, 3, subject=of_lone),
        "legacy": _rs_record(project, 4, legacy=True, robot_id=str(old_robot)),
        "hidden": _rs_record(project, 5, subject=of_robot),
        "among": _rs_record(
            project, 6, subject={"kind": "parts", "part_ids": [str(part), str(uuid.uuid4())]}
        ),
        "foreign": _rs_record(elsewhere, 7, subject=of_robot),
    }
    rows["hidden"].attrs = {
        **rows["hidden"].attrs,
        **visibility_attrs(in_graph=False, onboarded_by=alice),
    }
    db.add_all(rows.values())
    await db.commit()
    names = {row.id: name for name, row in rows.items()}

    async def listed(viewer: uuid.UUID, subject: uuid.UUID | None, **page: Any) -> Any:
        wanted = {"limit": 20, "cursor": None, **page}
        found, cursor = await run_store.list_records(db, project, viewer, subject=subject, **wanted)
        return [names[row.id] for row in found], cursor

    everything = ["among", "hidden", "legacy", "lone", "robot_new", "robot_old"]
    assert await listed(alice, None) == (everything, None)
    assert await listed(bob, None) == ([n for n in everything if n != "hidden"], None)
    # a robot run is found by its robot and by each of its recorded parts
    assert await listed(alice, robot) == (["hidden", "robot_new", "robot_old"], None)
    assert await listed(bob, robot) == (["robot_new", "robot_old"], None)
    assert await listed(bob, part) == (["among", "robot_new", "robot_old"], None)
    assert await listed(bob, lone) == (["lone"], None)
    # a run stored before P1 is found by its robot only
    assert await listed(bob, old_robot) == (["legacy"], None)
    assert await listed(bob, uuid.uuid4()) == ([], None)

    first, cursor = await listed(bob, part, limit=2)
    assert first == ["among", "robot_new"] and cursor == str(rows["robot_new"].id)
    assert await listed(bob, part, limit=2, cursor=uuid.UUID(cursor)) == (["robot_old"], None)
    with (
        bind_scope(GraphReadScope(project, viewer_id=bob)),
        pytest.raises(APIError) as refused,
    ):  # a cursor names a run the caller can read, in this project
        await listed(bob, None, cursor=rows["hidden"].id)
    assert refused.value.status_code == 404
    with pytest.raises(APIError):
        await listed(bob, None, cursor=rows["foreign"].id)
