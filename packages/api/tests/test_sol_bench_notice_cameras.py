"""SOLUSDEV-330 P5-18: the stopped notice counts cameras (P5 spec 1.16).

The first sentence of the stopped notice's preset names the cameras after the parts, from the
`camera` sensor rows of the manifest as the reader may read it: distinct devices, so a camera
hidden from the reader or a key that is its recorder's alone is not counted. The same words in
both SOL modes, and no model call. The REAL `LlmRunner` runs against a scripted model whose
calls are counted (the rig of `test_sol_bench_notice_write_up`).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import timedelta
from typing import Literal

from solus_api.graph import kinds
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import (
    PartEvidence,
    RunManifest,
    RunSummary,
    SensorReference,
)
from solus_api.models import SolMode
from solus_api.services.artifacts import create_artifact
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_run_tools import _brt_entity
from test_run_subject import _hide
from test_sol_bench_notice_write_up import _TNW_SAVED, _tnw_said, _TnwRig
from test_sol_bench_notice_write_up import tnw as tnw
from test_write_up import (
    _TWU_START,
    _twu_mode,
    _twu_overview,
    _twu_part,
    _twu_subject,
    _TwuRig,
)
from test_write_up import twu as twu

_Sensor = tuple[str, Literal["camera", "lidar"]]
_TNC_CAM_A: _Sensor = ("usb:CAMA", "camera")
_TNC_CAM_B: _Sensor = ("usb:CAMB", "camera")
_TNC_LIDAR: _Sensor = ("usb:ELBOW", "lidar")


async def _tnc_sensor(
    rig: _TwuRig, db: AsyncSession, device: str, kind: Literal["camera", "lidar"]
) -> SensorReference:
    """A sensor row of `device`, its file stored as a run's sensor file is before it is listed."""
    artifact = await create_artifact(
        db,
        rig.artifacts,
        project_id=rig.project,
        created_by=rig.alice,
        data=b"fixture sensor file",
        media_type="application/octet-stream",
        source_tool=None,
        tool_call_id=None,
    )
    return SensorReference(
        artifact_id=artifact.id, timestamp=_TWU_START, kind=kind, device_id=device
    )


async def _tnc_file(
    rig: _TwuRig,
    db: AsyncSession,
    parts: Sequence[PartEvidence],
    sensors: Sequence[_Sensor],
    *,
    robot: uuid.UUID | None = None,
    real: bool = False,
) -> uuid.UUID:
    """A completed run of `parts` filed as a capture files it, listing a sensor row for each of
    `sensors` (device, kind); `real`: a recording of a real session (unmapped devices private)."""
    subject = _twu_subject(parts, robot)
    info = RunSummary.model_validate(
        {
            "id": uuid.uuid4(),
            "robot_id": robot,
            "subject": subject,
            "name": "Session with cameras",
            "origin": "live",
            "status": "completed",
            "started_at": _TWU_START,
            "ended_at": _TWU_START + timedelta(seconds=30),
        }
    )
    rows = [await _tnc_sensor(rig, db, device, kind) for device, kind in sensors]
    manifest = RunManifest.model_validate(
        {
            "robot_id": robot,
            "subject": subject,
            "started_at": _TWU_START,
            "parts": [part.model_dump() for part in parts],
            "devices": [part.device_id for part in parts],
            "overview_bucket_ms": 100,
            "overview": [row.model_dump() for row in _twu_overview(parts, 0)],
            "sensors": [row.model_dump() for row in rows],
        }
    )
    record = run_store.new_record(rig.project, info, rig.alice, real=real)
    db.add(record)
    await db.flush()
    await run_store.save(db, rig.artifacts, record, info, manifest, rig.alice, final=True)
    return info.id


async def _tnc_said(tnw: _TnwRig, run_id: uuid.UUID, who: str = "alice") -> str:
    """The stopped notice's one answer for `who`, written up first as Alice."""
    await tnw.written(run_id)
    return _tnw_said(await tnw.post("stopped", run_id, who))


async def test_a_run_with_two_cameras_says_two_cameras(tnw: _TnwRig) -> None:
    rig, db = tnw.rig, tnw.db
    parts = [await _twu_part(rig, db, name, device) for name, device in
             (("elbow", "usb:ELBOW"), ("cam a", "usb:CAMA"), ("cam b", "usb:CAMB"))]  # fmt: skip
    run_id = await _tnc_file(rig, db, parts, [_TNC_CAM_A, _TNC_CAM_B])

    said = await _tnc_said(tnw, run_id)

    assert said.startswith(_TNW_SAVED.format(parts="3 parts, 2 cameras") + "\n\n")
    assert tnw.model.calls == 0


async def test_a_run_with_one_camera_says_one_camera_and_counts_no_lidar(tnw: _TnwRig) -> None:
    rig, db = tnw.rig, tnw.db
    parts = [
        await _twu_part(rig, db, "elbow", "usb:ELBOW"),
        await _twu_part(rig, db, "cam a", "usb:CAMA"),
    ]
    run_id = await _tnc_file(rig, db, parts, [_TNC_CAM_A, _TNC_LIDAR])

    said = await _tnc_said(tnw, run_id)

    assert said.startswith(_TNW_SAVED.format(parts="2 parts, 1 camera") + "\n\n")
    assert tnw.model.calls == 0


async def test_one_camera_with_two_rows_is_one_camera(tnw: _TnwRig) -> None:
    rig, db = tnw.rig, tnw.db
    parts = [await _twu_part(rig, db, "cam a", "usb:CAMA")]
    run_id = await _tnc_file(rig, db, parts, [_TNC_CAM_A, _TNC_CAM_A])

    said = await _tnc_said(tnw, run_id)

    assert said.startswith(_TNW_SAVED.format(parts="1 part, 1 camera") + "\n\n")


async def test_a_run_with_no_camera_keeps_its_words(tnw: _TnwRig) -> None:
    rig, db = tnw.rig, tnw.db
    parts = [await _twu_part(rig, db, "elbow", "usb:ELBOW")]
    run_id = await _tnc_file(rig, db, parts, [])

    said = await _tnc_said(tnw, run_id)

    assert said.startswith(_TNW_SAVED.format(parts="1 part") + "\n\n")
    assert "camera" not in said.split("\n\n")[0]
    assert tnw.model.calls == 0


async def test_a_teammate_who_cannot_see_a_camera_reads_it_uncounted(tnw: _TnwRig) -> None:
    rig, db = tnw.rig, tnw.db
    robot = await _brt_entity(db, rig.project, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _twu_part(rig, db, "elbow", "arm/elbow")
    seen = await _twu_part(rig, db, "cam a", "usb:CAMA")
    secret = await _twu_part(rig, db, "cam b", "usb:CAMB")
    await _hide(db, rig.alice, secret.entity_id)
    run_id = await _tnc_file(rig, db, [elbow, seen, secret], [_TNC_CAM_A, _TNC_CAM_B], robot=robot)

    hers = await _tnc_said(tnw, run_id)
    his = _tnw_said(await tnw.post("stopped", run_id, "bob"))

    assert hers.startswith(_TNW_SAVED.format(parts="3 parts, 2 cameras") + "\n\n")
    assert his.startswith(_TNW_SAVED.format(parts="2 parts, 1 camera") + "\n\n")
    assert tnw.model.calls == 0


async def test_a_camera_key_that_is_the_recorders_alone_is_counted_for_the_recorder_only(
    tnw: _TnwRig,
) -> None:
    """A device that is none of the run's parts', in a recording of a real session, is read by
    its recorder alone (bench-runs.md, "Per viewer")."""
    rig, db = tnw.rig, tnw.db
    parts = [await _twu_part(rig, db, "elbow", "usb:ELBOW")]
    run_id = await _tnc_file(rig, db, parts, [("usb:STRAY", "camera")], real=True)

    hers = await _tnc_said(tnw, run_id)
    his = _tnw_said(await tnw.post("stopped", run_id, "bob"))

    assert hers.startswith(_TNW_SAVED.format(parts="1 part, 1 camera") + "\n\n")
    assert his.startswith(_TNW_SAVED.format(parts="1 part") + "\n\n")


async def test_guide_and_expert_readers_read_the_same_camera_sentence(tnw: _TnwRig) -> None:
    rig, db = tnw.rig, tnw.db
    await _twu_mode(db, rig.alice, SolMode.EXPERT)
    await _twu_mode(db, rig.bob, SolMode.GUIDE)
    parts = [
        await _twu_part(rig, db, "elbow", "usb:ELBOW"),
        await _twu_part(rig, db, "cam a", "usb:CAMA"),
    ]
    run_id = await _tnc_file(rig, db, parts, [_TNC_CAM_A])

    expert = await _tnc_said(tnw, run_id)
    guide = _tnw_said(await tnw.post("stopped", run_id, "bob"))

    saved = _TNW_SAVED.format(parts="2 parts, 1 camera")
    assert expert.split("\n\n")[0] == guide.split("\n\n")[0] == saved
    assert guide != expert
    assert tnw.model.calls == 0
