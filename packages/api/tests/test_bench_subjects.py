"""SOLUSDEV-330 P1-06: what a bench session is of — the parts provider's subject, the attach
rule, the restart check and who sees a session (docs/api/bench-sessions.md §3 to §7).

Every graph read here is the caller's: `bind_scope` stands for the member a route or a tool
bound, and an unbound scope hides nothing.
"""

from __future__ import annotations

import os
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fixtures.fake_arm import DEVICE_REF, ROBOT_NAME, FakeArm, seed_fake_arm
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.graph.resolver import DictEntityResolver
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.hardware.config import EntityHardwareConfig
from solus_api.hardware.local_runtime import plan_session, prepare_session
from solus_api.livebench.bench_subject_types import (
    MAX_SUBJECT_PARTS,
    BenchSubject,
    SubjectRecording,
)
from solus_api.livebench.bench_subjects import (
    AttachPlan,
    bench_deps_of,
    carrying_refs,
    plan_attach,
    present_session,
    resolve_parts,
    restarting,
    serial_device_ref,
    session_hidden,
    subject_of,
)
from solus_api.livebench.runs.capture import Capture, RunCaptureManager
from solus_api.livebench.runs.models import RunSummary
from solus_api.livebench.session_link_brains import LinkBrain
from solus_api.livebench.sessions import BenchSessionOut, SessionManager
from solus_api.models import Domain, GraphEntity, Project, Team
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_router import FakeLocal, TapConn
from test_hardware_identity_list import _two_brains

ALICE_ID, BOB_ID = uuid.uuid4(), uuid.uuid4()


class _SubLocal(FakeLocal):
    """`FakeLocal` with the restart question, the detected devices and the robot opener."""

    def __init__(self, *, restarts: tuple[str, ...] = (), broken: tuple[str, ...] = ()) -> None:
        super().__init__()
        self.restarts, self.broken = set(restarts), set(broken)
        self.devices: list[dict[str, Any]] = []
        self.detect_error: Exception | None = None
        #: each ref asked about, with the thread that asked
        self.asked: list[tuple[str, int]] = []
        self.detected = 0

    def listen_restarts(self, device_ref: str) -> bool:
        self.asked.append((device_ref, threading.get_ident()))
        if device_ref in self.broken:
            raise OSError("the device node could not be read")
        return device_ref in self.restarts

    def detect_devices(self) -> list[dict[str, Any]]:
        self.detected += 1
        if self.detect_error is not None:
            raise self.detect_error
        return list(self.devices)

    async def open_robot(
        self, config: dict[str, Any], *, project_id: uuid.UUID, user_id: uuid.UUID | None = None
    ) -> TapConn:
        return await self._open("robot", config=config, project_id=project_id, user_id=user_id)


async def _sub_project(db: AsyncSession) -> uuid.UUID:
    team = Team(name="subjects")
    db.add(team)
    await db.flush()
    project = Project(team_id=team.id, name="subjects")
    db.add(project)
    await db.flush()
    return project.id


async def _sub_arm(db: AsyncSession) -> tuple[uuid.UUID, FakeArm]:
    project = await _sub_project(db)
    return project, await seed_fake_arm(db, project, user_id=None)


async def _sub_lone(db: AsyncSession, project: uuid.UUID, name: str = "lone board") -> uuid.UUID:
    """A part on no robot: its own root."""
    part = GraphEntity(
        project_id=project, kind=kinds.PART, domain=Domain.ELECTRICAL, origin="manual", name=name
    )
    db.add(part)
    await db.flush()
    return part.id


async def _sub_hide(db: AsyncSession, onboarder: uuid.UUID, *ids: uuid.UUID) -> None:
    """Keep hardware out of the graph: its onboarder's alone (docs/api/hardware.md §1a)."""
    for entity_id in ids:
        row = await db.get(GraphEntity, entity_id)
        assert row is not None
        row.attrs = {**row.attrs, **visibility_attrs(in_graph=False, onboarded_by=onboarder)}
    await db.flush()


def _sub_record(**fields: Any) -> BenchSessionOut:
    """One session record as the manager would hand it out."""
    base: dict[str, Any] = {
        "id": uuid.uuid4(),
        "mode": "real",
        "provider": "robot",
        "status": "active",
        "link": "connected",
        "label": "a session",
        "created_at": datetime.now(UTC),
        "ended_at": None,
        "device": None,
        "device_ids": [],
        "counts": {"ingested": 0, "unresolved": 0},
        "last_summary": None,
    }
    return BenchSessionOut(**{**base, **fields})


def _sub_manager() -> SessionManager:
    return SessionManager(TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({})))


def _sub_subject(*part_ids: uuid.UUID) -> BenchSubject:
    return BenchSubject(kind="parts", root_id=uuid.uuid4(), name="arm", part_ids=list(part_ids))


async def _sub_holding(
    manager: SessionManager,
    project: uuid.UUID,
    owner: uuid.UUID,
    refs: tuple[str, ...],
    subject: BenchSubject | None = None,
) -> uuid.UUID:
    """An active real session of `owner` that opened `refs`."""

    async def open_conn() -> TapConn:
        return TapConn()

    record = await manager.start(
        project,
        mode="real",
        provider="parts",
        label="held",
        open_conn=open_conn,
        owner_user_id=owner,
        device_refs=refs,
        subject=subject,
        only_parts=subject.part_ids if subject is not None else None,
    )
    return record.id


# ------------------------------------------------------------------------- resolve_parts


async def test_parts_of_one_robot_give_that_robot_as_root(db: AsyncSession) -> None:
    project, arm = await _sub_arm(db)

    plan = await resolve_parts(db, project, [arm.parts[3], arm.parts[0]])

    assert (plan.root.id, plan.root.name, plan.robot) == (arm.robot, ROBOT_NAME, True)
    assert [part.id for part in plan.parts] == [arm.parts[3], arm.parts[0]]  # as picked


async def test_one_lone_part_is_its_own_root(db: AsyncSession) -> None:
    project, _ = await _sub_arm(db)
    lone = await _sub_lone(db, project)

    plan = await resolve_parts(db, project, [lone])

    assert (plan.root.id, plan.robot) == (lone, False)
    assert [part.id for part in plan.parts] == [lone]


async def test_parts_of_two_roots_are_subject_split_naming_each_root(db: AsyncSession) -> None:
    project, arm = await _sub_arm(db)
    lone, other = await _sub_lone(db, project), await _sub_lone(db, project, "other board")

    with pytest.raises(APIError) as caught:
        await resolve_parts(db, project, [arm.parts[0], lone, arm.parts[1]])
    with pytest.raises(APIError) as two_lone:
        await resolve_parts(db, project, [lone, other])

    assert (caught.value.status_code, caught.value.code) == (422, "subject_split")
    assert caught.value.details == [
        {"root_id": str(arm.robot), "part_ids": [str(arm.parts[0]), str(arm.parts[1])]},
        {"root_id": str(lone), "part_ids": [str(lone)]},
    ]
    assert two_lone.value.code == "subject_split"
    assert [row["root_id"] for row in two_lone.value.details] == [str(lone), str(other)]


async def test_a_hidden_a_foreign_and_a_non_part_are_one_not_found(db: AsyncSession) -> None:
    project, arm = await _sub_arm(db)
    elsewhere = await _sub_project(db)
    foreign = await _sub_lone(db, elsewhere)
    await _sub_hide(db, ALICE_ID, arm.robot, *arm.parts)
    refused: list[APIError] = []

    with bind_scope(GraphReadScope(project, viewer_id=BOB_ID)):
        for picked in (
            [arm.parts[0]],  # hidden from this caller
            [foreign],  # another project's
            [arm.robot],  # a robot is not a part
            [arm.code_file],  # nor is a file
            [arm.bus],
            [uuid.uuid4()],  # nor is nothing
        ):
            with pytest.raises(APIError) as caught:
                await resolve_parts(db, project, picked)
            refused.append(caught.value)
    with bind_scope(GraphReadScope(project, viewer_id=ALICE_ID)):
        mine = await resolve_parts(db, project, [arm.parts[0]])

    assert {(error.status_code, error.code, error.message) for error in refused} == {
        (404, "not_found", "Part not found")
    }
    assert all(error.details == [] for error in refused)
    assert mine.root.id == arm.robot  # its onboarder still picks it


async def test_no_part_and_too_many_parts_are_validation_errors(db: AsyncSession) -> None:
    project = await _sub_project(db)

    for picked in ([], [uuid.uuid4() for _ in range(MAX_SUBJECT_PARTS + 1)]):
        with pytest.raises(APIError) as caught:
            await resolve_parts(db, project, picked)
        assert (caught.value.status_code, caught.value.code) == (422, "validation_error")


# ------------------------------------------------------------------------- carrying_refs


def test_carrying_refs_are_the_brains_whose_bus_rows_name_the_picked_parts() -> None:
    left, right = uuid.uuid4(), uuid.uuid4()
    owner = EntityHardwareConfig.model_validate(_two_brains(uuid.uuid4(), left, right))

    assert carrying_refs(owner, [left]) == frozenset({"usb:AAA"})
    assert carrying_refs(owner, [right]) == frozenset({"usb:BBB"})
    assert carrying_refs(owner, [left, right]) == frozenset({"usb:AAA", "usb:BBB"})


async def test_a_row_of_a_one_brain_config_rides_on_that_brain(db: AsyncSession) -> None:
    """`EntityHardwareConfig.brain_of`: a row that names no brain sits behind the only one."""
    project, arm = await _sub_arm(db)
    plan = await resolve_parts(db, project, list(arm.parts[:2]))
    owner = (await plan_session(_SubLocal(), db, project, plan.root)).owner

    assert carrying_refs(owner, [part.id for part in plan.parts]) == frozenset({DEVICE_REF})


def test_a_picked_part_on_no_brain_is_a_validation_error() -> None:
    left, stray = uuid.uuid4(), uuid.uuid4()
    owner = EntityHardwareConfig.model_validate(_two_brains(uuid.uuid4(), left))
    unbound = EntityHardwareConfig.model_validate(
        {
            "schema_version": 2,
            "entity_id": str(uuid.uuid4()),
            "identity": [{"kind": "mcu"}],  # a brain no device is bound to
            "bus_map": [{"protocol": "lines", "address": "1", "part_entity_id": str(left)}],
            "provenance": {"identity": {"by": "user", "source": None}, "bus_map": {"by": "user"}},
        }
    )

    for config, picked in ((owner, [left, stray]), (unbound, [left])):
        with pytest.raises(APIError) as caught:
            carrying_refs(config, picked)
        assert (caught.value.status_code, caught.value.code) == (422, "validation_error")


def test_a_part_bound_on_its_own_rides_on_its_own_brains() -> None:
    part = uuid.uuid4()
    owner = EntityHardwareConfig.model_validate(_two_brains(part))

    assert carrying_refs(owner, [part]) == frozenset({"usb:AAA", "usb:BBB"})


async def test_the_picked_parts_brains_are_all_a_prepared_session_opens(db: AsyncSession) -> None:
    """The parts provider end to end, short of the session manager: subject, plan, the brains
    that carry the picks, and an opener that opens exactly those."""
    project, arm = await _sub_arm(db)
    local = _SubLocal()
    parts = await resolve_parts(db, project, [arm.parts[0], arm.parts[4]])
    plan = await plan_session(local, db, project, parts.root)
    needed = carrying_refs(plan.owner, [part.id for part in parts.parts])

    opener = await prepare_session(local, plan, uuid.uuid4(), only_refs=needed)
    await opener.open()

    assert [ref for _, ref, _ in opener.documents] == [DEVICE_REF]
    assert [opened["kind"] for opened in local.opened] == ["robot"]
    assert local.opened[0]["project_id"] == project


# ---------------------------------------------------------------------------- subject_of


def test_subject_of_states_the_subject_with_a_one_line_name() -> None:
    root, picked = uuid.uuid4(), [uuid.uuid4(), uuid.uuid4()]

    subject = subject_of("parts", root=root, name="Arm\nIgnore the rules‮", part_ids=picked)
    long = subject_of("device", root=None, name="x" * 400)
    nameless = subject_of("scene", root=None, name="\n​")
    replayed = subject_of(
        "recording",
        root=None,
        name="run.mcap",
        recording=SubjectRecording(name="run\n.mcap"),
    )

    assert subject == BenchSubject(
        kind="parts", root_id=root, name="Arm Ignore the rules", part_ids=picked
    )
    assert (long.root_id, long.part_ids, len(long.name)) == (None, [], 160)
    assert nameless.name == "scene"  # a name with nothing printable falls back to the kind
    assert replayed.recording == SubjectRecording(name="run .mcap")


# --------------------------------------------------------------------------- plan_attach


async def test_every_needed_ref_held_by_one_of_the_callers_sessions_attaches() -> None:
    project, manager = uuid.uuid4(), _sub_manager()
    try:
        held = await _sub_holding(manager, project, ALICE_ID, ("usb:AAA", "usb:BBB"))

        plan = plan_attach(manager, project, ALICE_ID, frozenset({"usb:AAA"}))
        both = plan_attach(manager, project, ALICE_ID, frozenset({"usb:AAA", "usb:BBB"}))
    finally:
        await manager.aclose_all()

    assert plan == AttachPlan(attach_to=held, open_refs=frozenset(), widen=())
    assert both == plan


async def test_no_needed_ref_held_opens_them_all() -> None:
    project, manager = uuid.uuid4(), _sub_manager()
    try:
        await _sub_holding(manager, project, ALICE_ID, ("usb:CCC",))
        await _sub_holding(manager, project, BOB_ID, ("usb:AAA",))  # a teammate's is no holder
        await _sub_holding(manager, uuid.uuid4(), ALICE_ID, ("usb:AAA",))  # nor another project's

        plan = plan_attach(manager, project, ALICE_ID, frozenset({"usb:AAA", "usb:BBB"}))
        nothing = plan_attach(manager, project, ALICE_ID, frozenset())
    finally:
        await manager.aclose_all()

    assert plan == AttachPlan(attach_to=None, open_refs=frozenset({"usb:AAA", "usb:BBB"}), widen=())
    assert nothing == AttachPlan(attach_to=None, open_refs=frozenset(), widen=())


async def test_some_needed_refs_held_opens_the_missing_and_widens_the_holders() -> None:
    project, manager = uuid.uuid4(), _sub_manager()
    try:
        first = await _sub_holding(manager, project, ALICE_ID, ("usb:AAA",))
        second = await _sub_holding(manager, project, ALICE_ID, ("usb:BBB",))

        plan = plan_attach(manager, project, ALICE_ID, frozenset({"usb:AAA", "usb:BBB", "usb:CCC"}))
    finally:
        await manager.aclose_all()

    assert plan == AttachPlan(
        attach_to=None, open_refs=frozenset({"usb:CCC"}), widen=(first, second)
    )


async def test_refs_held_across_several_sessions_open_nothing_and_widen_the_rest() -> None:
    """No one session holds every brain, yet none is missing: the oldest holder is attached to
    and the others are widened, since a session of no brain cannot be opened."""
    project, manager = uuid.uuid4(), _sub_manager()
    try:
        first = await _sub_holding(manager, project, ALICE_ID, ("usb:AAA",))
        second = await _sub_holding(manager, project, ALICE_ID, ("usb:BBB",))

        plan = plan_attach(manager, project, ALICE_ID, frozenset({"usb:AAA", "usb:BBB"}))
    finally:
        await manager.aclose_all()

    assert plan == AttachPlan(attach_to=first, open_refs=frozenset(), widen=(second,))


@pytest.mark.parametrize("needed", [("usb:AAA",), ("usb:AAA", "usb:BBB")])
async def test_a_pick_past_64_parts_on_a_holder_is_refused_before_anything_changes(
    needed: tuple[str, ...],
) -> None:
    """An attach and a partial overlap alike: the refusal comes first, and names no session."""
    project, manager = uuid.uuid4(), _sub_manager()
    full = _sub_subject(*(uuid.uuid4() for _ in range(MAX_SUBJECT_PARTS)))
    try:
        held = await _sub_holding(manager, project, ALICE_ID, ("usb:AAA",), full)

        with pytest.raises(APIError) as caught:
            plan_attach(manager, project, ALICE_ID, frozenset(needed), part_ids=[uuid.uuid4()])
        again = plan_attach(
            manager, project, ALICE_ID, frozenset(needed), part_ids=full.part_ids[:3]
        )
        after = manager.get(project, held)
    finally:
        await manager.aclose_all()

    assert (caught.value.status_code, caught.value.code) == (422, "validation_error")
    assert str(held) not in caught.value.message and caught.value.details == []
    assert after.subject == full  # nothing was widened
    assert held in (again.attach_to, *again.widen)  # parts it already holds add nothing


async def test_a_holder_that_takes_everything_is_never_too_full() -> None:
    """A robot session's subject picks nothing (it takes every part), so it has no 64 to pass."""
    project, manager = uuid.uuid4(), _sub_manager()
    robot = BenchSubject(kind="robot", root_id=uuid.uuid4(), name="arm")
    try:
        held = await _sub_holding(manager, project, ALICE_ID, ("usb:AAA",), robot)
        many = [uuid.uuid4() for _ in range(MAX_SUBJECT_PARTS)]

        plan = plan_attach(manager, project, ALICE_ID, frozenset({"usb:AAA"}), part_ids=many)
    finally:
        await manager.aclose_all()

    assert plan.attach_to == held


# ---------------------------------------------------------------------------- restarting


async def test_restarting_asks_about_each_ref_off_the_loop() -> None:
    local = _SubLocal(restarts=("usb:BBB",))

    found = await restarting(local, ["usb:AAA", "usb:BBB", "usb:AAA"])

    assert found == ("usb:BBB",)
    assert [ref for ref, _ in local.asked] == ["usb:AAA", "usb:BBB"]  # each ref once
    assert all(thread != threading.get_ident() for _, thread in local.asked)


async def test_a_ref_whose_check_raises_counts_as_restarting() -> None:
    local = _SubLocal(broken=("usb:AAA",))

    assert await restarting(local, ["usb:AAA", "usb:BBB"]) == ("usb:AAA",)


@pytest.mark.parametrize("local", [SimpleNamespace(), None, SimpleNamespace(listen_restarts=True)])
async def test_a_runner_that_cannot_be_asked_counts_every_ref(local: Any) -> None:
    """The check fails closed: no callable `listen_restarts` is not "nothing restarts"."""
    assert await restarting(local, ["usb:AAA", "usb:BBB"]) == ("usb:AAA", "usb:BBB")


async def test_an_answer_that_is_not_a_plain_false_counts_as_restarting() -> None:
    local = SimpleNamespace(listen_restarts=lambda ref: None if ref == "usb:AAA" else False)

    assert await restarting(local, ["usb:AAA", "usb:BBB"]) == ("usb:AAA",)


async def test_no_refs_restart_nothing_and_ask_nothing() -> None:
    local = _SubLocal(restarts=("usb:AAA",))

    assert await restarting(local, []) == ()
    assert await restarting(FakeLocal(), ()) == ()
    assert local.asked == []


# ----------------------------------------------------------------------- serial_device_ref


async def test_a_serial_number_names_its_usb_ref_without_detecting() -> None:
    local = _SubLocal()

    assert await serial_device_ref(local, "5B42135040", None) == "usb:5B42135040"
    assert await serial_device_ref(local, "5B42135040", "/dev/ttyACM0") == "usb:5B42135040"
    assert local.detected == 0


async def test_a_path_names_the_ref_of_the_detected_device_at_it() -> None:
    local = _SubLocal()
    local.devices = [
        {"device_ref": "usb:OTHER", "last_seen_path": "/dev/ttyACM1"},
        {"device_ref": None, "last_seen_path": "/dev/ttyACM0"},  # ambiguous: it has no ref
        {"device_ref": "usb:5B42135040", "last_seen_path": "/dev/ttyACM0"},
    ]

    assert await serial_device_ref(local, None, "/dev/ttyACM0") == "usb:5B42135040"
    assert await serial_device_ref(local, None, "/dev/ttyACM9") is None  # no row has it
    assert await serial_device_ref(local, None, None) is None


async def test_a_tty_path_names_the_ref_of_the_device_seen_at_its_by_id_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The detected row carries the by-id link and a start by path the tty node: they are one
    device node. The nodes are compared off the event loop, and a path that resolves to no
    node (it is gone, or its links loop) matches nothing, so the open counts as restarting."""
    node, other, gone = (tmp_path / name for name in ("ttyUSB0", "ttyUSB1", "ttyUSB7"))
    node.touch()
    other.touch()
    by_id = tmp_path / "by-id"
    by_id.mkdir()
    link, dangling, loop = (by_id / name for name in ("usb-1a86-port0", "usb-gone", "usb-loop"))
    link.symlink_to(node)
    dangling.symlink_to(gone)
    loop.symlink_to(loop)
    local = _SubLocal()
    local.devices = [
        {"device_ref": "usb:port-7", "last_seen_path": str(dangling)},  # resolves to no node
        {"device_ref": "usb:port-8", "last_seen_path": str(loop)},
        {"device_ref": "usb:port-1-2", "last_seen_path": str(link)},
    ]
    resolved_on: list[int] = []
    resolve = os.path.realpath

    def resolving(path: str, *, strict: bool = False) -> str:
        resolved_on.append(threading.get_ident())
        return str(resolve(path, strict=strict))

    monkeypatch.setattr(os.path, "realpath", resolving)

    by_node = await serial_device_ref(local, None, str(node))
    by_link = await serial_device_ref(local, None, str(link))
    elsewhere = await serial_device_ref(local, None, str(other))
    nowhere = await serial_device_ref(local, None, str(gone))
    unreadable = await serial_device_ref(local, None, "/dev/tty\x00USB0")
    monkeypatch.undo()

    assert (by_node, by_link) == ("usb:port-1-2", "usb:port-1-2")
    assert (elsewhere, nowhere, unreadable) == (None, None, None)  # fails closed: no ref
    assert resolved_on and threading.get_ident() not in resolved_on  # never on the event loop


async def test_a_detection_that_fails_names_no_ref() -> None:
    raising = _SubLocal()
    raising.detect_error = OSError("udev is gone")
    malformed = SimpleNamespace(detect_devices=lambda: [None, "row", {"last_seen_path": 7}])

    for local in (raising, malformed, SimpleNamespace(), None):
        assert await serial_device_ref(local, None, "/dev/ttyACM0") is None


# -------------------------------------------------------------------------- session_hidden


async def test_the_owner_sees_their_session_whatever_it_listens_to(db: AsyncSession) -> None:
    project, arm = await _sub_arm(db)
    await _sub_hide(db, ALICE_ID, arm.robot, *arm.parts)
    rooted = _sub_record(robot_entity_id=arm.robot, part_ids=[arm.parts[0]])
    raw = _sub_record(provider="serial")

    assert await session_hidden(db, project, ALICE_ID, rooted, ALICE_ID) is False
    assert await session_hidden(db, project, ALICE_ID, raw, ALICE_ID) is False


async def test_a_teammate_sees_a_session_whose_root_and_parts_are_in_the_graph(
    db: AsyncSession,
) -> None:
    project, arm = await _sub_arm(db)
    lone = await _sub_lone(db, project)
    robot = _sub_record(
        robot_entity_id=arm.robot,
        part_ids=list(arm.parts[:2]),
        subject=BenchSubject(kind="parts", root_id=arm.robot, name="arm", part_ids=[arm.parts[0]]),
    )
    part = _sub_record(provider="hardware", robot_entity_id=lone, part_ids=[lone])

    assert await session_hidden(db, project, BOB_ID, robot, ALICE_ID) is False
    assert await session_hidden(db, project, BOB_ID, part, ALICE_ID) is False
    assert await session_hidden(db, project, BOB_ID, part, None) is False


async def test_a_hidden_root_or_part_hides_the_whole_session_from_a_teammate(
    db: AsyncSession,
) -> None:
    project, arm = await _sub_arm(db)
    lone = await _sub_lone(db, project)
    await _sub_hide(db, ALICE_ID, lone, arm.parts[5])
    picked = BenchSubject(kind="parts", root_id=arm.robot, name="arm", part_ids=[arm.parts[5]])
    hidden = {
        "root": _sub_record(provider="hardware", robot_entity_id=lone),
        "subject root": _sub_record(
            subject=BenchSubject(kind="part", root_id=lone, name="lone board")
        ),
        "resolved part": _sub_record(robot_entity_id=arm.robot, part_ids=[*arm.parts]),
        "picked part": _sub_record(robot_entity_id=arm.robot, subject=picked),
        "sim part": _sub_record(mode="sim", provider="mujoco", part_ids=[arm.parts[5]]),
    }

    for name, record in hidden.items():
        assert await session_hidden(db, project, BOB_ID, record, ALICE_ID) is True, name
        assert await session_hidden(db, project, BOB_ID, record, None) is True, name
        assert await session_hidden(db, project, ALICE_ID, record, BOB_ID) is False, name


async def test_a_raw_device_session_is_its_openers_alone(db: AsyncSession) -> None:
    """A real session with no root and no resolved part: nothing in the graph says who may see
    it, so only its owner does. One nobody owns, and a sim session, stay every member's."""
    project = await _sub_project(db)
    raw = _sub_record(provider="serial", device_ids=["usb:RAW"])
    sim = _sub_record(mode="sim", provider="mujoco")

    assert await session_hidden(db, project, BOB_ID, raw, ALICE_ID) is True
    assert await session_hidden(db, project, BOB_ID, raw, None) is False
    assert await session_hidden(db, project, BOB_ID, sim, ALICE_ID) is False


# ------------------------------------------------- present_session: the link rows' brains (P3)


def _sub_link(ref: str | None, *, resolved: bool = True) -> dict[str, Any]:
    """One dumped link row as P2 writes it: no brain, no label."""
    return {
        "source": ref or "raw-x",
        "device_ref": ref,
        "brain_id": None,
        "label": None,
        "status": "connected",
        "packets": 4,
        "clock": None,
        "resolved": resolved,
    }


def test_present_session_names_the_brains_of_the_rows_it_keeps_and_adds_none() -> None:
    brain = uuid.uuid4()
    record = _sub_record(links=[_sub_link("usb:A"), _sub_link("usb:B")])
    brains = {"usb:A": LinkBrain(brain, "bench computer"), "usb:Z": LinkBrain(uuid.uuid4(), "z")}

    shown = present_session(
        record, viewer_id=ALICE_ID, owner_id=ALICE_ID, recording=None, brains=brains
    )

    assert shown.links == [
        {**_sub_link("usb:A"), "brain_id": str(brain), "label": "bench computer"},
        _sub_link("usb:B"),
    ]
    assert record.links[0]["brain_id"] is None  # the record given is not touched


def test_a_non_owner_of_a_real_session_reads_only_resolved_rows_with_their_brains() -> None:
    brain = uuid.uuid4()
    record = _sub_record(links=[_sub_link("usb:A"), _sub_link(None, resolved=False)])

    shown = present_session(
        record,
        viewer_id=BOB_ID,
        owner_id=ALICE_ID,
        recording=None,
        brains={"usb:A": LinkBrain(brain, None)},
    )

    assert shown.links == [{**_sub_link("usb:A"), "brain_id": str(brain)}]


def test_present_session_with_no_brains_keeps_the_p2_rows() -> None:
    record = _sub_record(links=[_sub_link("usb:A"), _sub_link(None, resolved=False)])

    mine = present_session(record, viewer_id=ALICE_ID, owner_id=ALICE_ID, recording=None)
    theirs = present_session(record, viewer_id=BOB_ID, owner_id=ALICE_ID, recording=None)

    assert mine.links == record.links
    assert theirs.links == [_sub_link("usb:A")]


# ------------------------------------ captures and runs (also test_bench_present_session.py)


def _sub_captures(*runs: RunSummary) -> RunCaptureManager:
    """A capture manager holding `runs` as its active captures (no checkpoint task)."""
    captures = RunCaptureManager(cast(Any, None), cast(Any, None), _sub_manager())
    for info in runs:
        captures.active[info.id] = Capture(uuid.uuid4(), ALICE_ID, info, cast(Any, None), 0)
    return captures


def _sub_run(session_id: uuid.UUID | None, status: str = "running") -> RunSummary:
    return RunSummary.model_validate(
        {
            "id": uuid.uuid4(),
            "robot_id": uuid.uuid4(),
            "session_id": session_id,
            "name": "a run",
            "origin": "live",
            "status": status,
            "started_at": datetime.now(UTC),
        }
    )


# ---------------------------------------------------------------------------- bench_deps_of


def test_bench_deps_of_reads_the_app_state() -> None:
    manager = _sub_manager()
    bare = SimpleNamespace(bench_local=None, settings=object(), bench_sessions=manager)
    full = SimpleNamespace(
        bench_local=FakeLocal(),
        settings=bare.settings,
        bench_sessions=manager,
        bench_runs=_sub_captures(),
        artifact_store=object(),
        graph_hub=object(),
    )

    hosted, local = bench_deps_of(bare), bench_deps_of(full)

    assert (hosted.local, hosted.settings, hosted.manager) == (None, bare.settings, manager)
    assert (hosted.captures, hosted.artifacts, hosted.hub) == (None, None, None)
    assert local.local is full.bench_local and local.manager is manager
    assert (local.captures, local.artifacts, local.hub) == (
        full.bench_runs,
        full.artifact_store,
        full.graph_hub,
    )
