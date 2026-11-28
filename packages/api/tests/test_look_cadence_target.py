"""SOLUSDEV-330 (fix lane W2): `look_live.cadence_target`, the session a test's cadence arms, on
fakes (no database, no device): each way it answers the session itself, and the subject's root
when the session names no robot."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any, cast

from solus_api.livebench.bench_subject_types import BenchSubject
from solus_api.livebench.local_media import LOCAL_MEDIA
from solus_api.livebench.looks.look_live import cadence_refs, cadence_target
from solus_api.livebench.sessions import SessionNotFoundError

_TLCT_PROJECT = uuid.UUID(int=0x7C7)
_TLCT_OWNER, _TLCT_MATE, _TLCT_ROBOT = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def _tlct_session(provider: str, **kw: Any) -> SimpleNamespace:
    base = {"id": uuid.uuid4(), "mode": "real", "provider": provider, "status": "active"}
    return SimpleNamespace(
        **{"robot_entity_id": None, "subject": None, "part_ids": [], "device": None, **base, **kw}
    )


class _TlctManager:
    def __init__(self, *rows: tuple[SimpleNamespace, uuid.UUID | None]) -> None:
        self.rows = {row.id: (row, owner) for row, owner in rows}

    def _of(self, session_id: uuid.UUID) -> tuple[SimpleNamespace, uuid.UUID | None]:
        if session_id not in self.rows:
            raise SessionNotFoundError(str(session_id))
        return self.rows[session_id]

    def get(self, project_id: uuid.UUID, session_id: uuid.UUID) -> SimpleNamespace:
        return self._of(session_id)[0]

    def owner_of(self, project_id: uuid.UUID, session_id: uuid.UUID) -> uuid.UUID | None:
        return self._of(session_id)[1]

    def list(self, project_id: uuid.UUID, *, status: str = "") -> list[SimpleNamespace]:
        return [row for row, _ in self.rows.values()]


def _tlct_rig(bus_owner: uuid.UUID | None, **bus: Any) -> tuple[Any, Any, uuid.UUID, uuid.UUID]:
    camera = uuid.uuid4()
    subject = BenchSubject(kind="robot", root_id=_TLCT_ROBOT, name="cam", part_ids=[camera])
    cam = _tlct_session(LOCAL_MEDIA, robot_entity_id=_TLCT_ROBOT, subject=subject)
    row = _tlct_session("serial", **bus)
    conn = SimpleNamespace(cameras={camera: "usb:CAM"}, closed=False)
    media = SimpleNamespace(get=lambda project, session: conn if session == cam.id else None)
    manager = _TlctManager((cam, _TLCT_OWNER), (row, bus_owner))
    return cast(Any, manager), cast(Any, media), cam.id, row.id


def test_a_bus_session_whose_subject_names_the_robot_maps_to_its_owners_camera() -> None:
    subject = BenchSubject(kind="robot", root_id=_TLCT_ROBOT, name="bus")
    manager, media, cam, bus = _tlct_rig(_TLCT_OWNER, subject=subject)
    assert cadence_target(manager, media, _TLCT_PROJECT, bus) == cam


def test_each_session_with_no_owned_camera_of_its_robot_is_itself() -> None:
    manager, media, cam, bus = _tlct_rig(None, robot_entity_id=_TLCT_ROBOT)  # ownerless
    assert cadence_target(manager, media, _TLCT_PROJECT, bus) == bus
    assert cadence_target(manager, media, _TLCT_PROJECT, cam) == cam  # a camera session: itself
    unknown = uuid.uuid4()
    assert cadence_target(manager, media, _TLCT_PROJECT, unknown) == unknown
    assert cadence_target(None, media, _TLCT_PROJECT, bus) == bus  # nothing attached yet
    manager, media, _, bus = _tlct_rig(_TLCT_OWNER)  # a session of no robot
    assert cadence_target(manager, media, _TLCT_PROJECT, bus) == bus
    manager, media, _, bus = _tlct_rig(_TLCT_MATE, robot_entity_id=_TLCT_ROBOT)  # not the owner's
    assert cadence_target(manager, media, _TLCT_PROJECT, bus) == bus
    manager, media, _, sim = _tlct_rig(_TLCT_OWNER, robot_entity_id=_TLCT_ROBOT, mode="sim")
    assert cadence_target(manager, media, _TLCT_PROJECT, sim) == sim


def test_cadence_refs_are_the_sessions_device_ref_and_nothing_when_unreadable() -> None:
    manager, _, cam, bus = _tlct_rig(_TLCT_OWNER, device={"device_ref": "usb:BUS"})
    assert cadence_refs(manager, _TLCT_PROJECT, bus) == frozenset({"usb:BUS"})
    assert cadence_refs(manager, _TLCT_PROJECT, cam) == frozenset()  # no device field
    assert cadence_refs(manager, _TLCT_PROJECT, uuid.uuid4()) == frozenset()  # ended, evicted
    assert cadence_refs(None, _TLCT_PROJECT, bus) == frozenset()  # nothing attached yet
    for device in (None, {}, {"device_ref": ""}, {"device_ref": 7}):
        manager, _, _, bus = _tlct_rig(_TLCT_OWNER, device=device)
        assert cadence_refs(manager, _TLCT_PROJECT, bus) == frozenset()
