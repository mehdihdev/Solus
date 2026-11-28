"""SOLUSDEV-330 P5 review round 1, entry 13: who reads a run's video totals.

The five `sensor_*` fields of a run's `recording` are its totals over every stream: also a stream
that has no listed row yet (its drops, gaps and stop). So a reader reads them as stored only when
nothing of the run is withheld from them: every part, every device and every sensor row the
stored manifest holds (`run_visibility.video_whole`). The capture lists a camera's device among
the run's devices as soon as its stream asks for a sink, so a camera with no row and no packet is
a device of the run at the next checkpoint. A reader from whom it is withheld reads no total of a
run recorded before P5b (no per-camera share, the pure cases below), and, from P5b, only the
totals of the cameras whose rows they see (the route case; test_viewer_video_totals.py).
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from solus_api.livebench.runs import capture as capture_module
from solus_api.livebench.runs.models import PartEvidence, RunManifest, SensorReference
from solus_api.livebench.runs.recording_types import RunRecording
from solus_api.livebench.runs.run_visibility import recording_seen, video_whole, without_hidden
from solus_api.models import utcnow
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_capture_v3 import _TCV_REF, _tcv_recording
from test_run_recorder_video import _TRV2_CAMERA, _trv2_keys, _trv2_run, _trv2_sink, _trv2_stream
from test_run_recording_service import _loaded, _RrsRig
from test_run_recording_service import rig as rig
from test_run_video_recorder import _trvr_unit

_TRVR_SHOWN = "usb:TRVR-CAMERA-SHOWN"
_TRVR_HIDDEN = "usb:TRVR-CAMERA-HIDDEN"
_TRVR_FILLED = RunRecording(
    mode="full", bytes=7, sensor_bytes=9, sensor_dropped=2, sensor_stop_reason="session_cap"
)


def _trvr_manifest(*, hidden_part: uuid.UUID | None = None) -> RunManifest:
    """Camera X's part and row; camera Y a device of the run with no row: the recorder's alone,
    or (`hidden_part`) a part's."""
    shown, start = uuid.uuid4(), utcnow()
    parts = [PartEvidence.model_construct(entity_id=shown, device_id=_TRVR_SHOWN)]
    if hidden_part is not None:
        parts.append(PartEvidence.model_construct(entity_id=hidden_part, device_id=_TRVR_HIDDEN))
    row = SensorReference(
        artifact_id=uuid.uuid4(), timestamp=start, kind="camera", device_id=_TRVR_SHOWN
    )
    return RunManifest(robot_id=uuid.uuid4(), started_at=start).model_copy(
        update={"parts": parts, "sensors": [row], "devices": [_TRVR_SHOWN, _TRVR_HIDDEN]}
    )


def _trvr_defaults(recording: RunRecording | None) -> bool:
    blank = RunRecording(mode="full", bytes=7)
    return recording == blank


# ── the rule ─────────────────────────────────────────────────────────────────────────────────


def test_a_reader_from_whom_a_rowless_recorder_only_camera_is_withheld_reads_no_total() -> None:
    stored = _trvr_manifest()

    seen = without_hidden(stored, frozenset(), frozenset({_TRVR_HIDDEN}))

    assert [row.device_id for row in seen.sensors] == [_TRVR_SHOWN]  # every camera row is shown
    assert not video_whole(stored, seen)
    assert _trvr_defaults(recording_seen(_TRVR_FILLED, video_whole(stored, seen)))


def test_a_reader_from_whom_a_rowless_cameras_part_is_hidden_reads_no_total() -> None:
    part = uuid.uuid4()
    stored = _trvr_manifest(hidden_part=part)

    seen = without_hidden(stored, frozenset({part}))

    assert len(seen.sensors) == len(stored.sensors) and not video_whole(stored, seen)
    assert _trvr_defaults(recording_seen(_TRVR_FILLED, video_whole(stored, seen)))


def test_a_reader_from_whom_nothing_is_withheld_reads_the_totals() -> None:
    stored = _trvr_manifest(hidden_part=uuid.uuid4())

    seen = without_hidden(stored, frozenset())

    assert video_whole(stored, seen)
    assert recording_seen(_TRVR_FILLED, video_whole(stored, seen)) == _TRVR_FILLED


def test_a_withheld_part_with_no_device_left_still_withholds_the_totals() -> None:
    """A hidden part is withheld even when its device is no camera and lists nothing else."""
    part = uuid.uuid4()
    extra = PartEvidence.model_construct(entity_id=part, device_id="usb:TRVR-NO-CAMERA")
    stored = _trvr_manifest()
    stored = stored.model_copy(update={"parts": [*stored.parts, extra]})

    assert not video_whole(stored, without_hidden(stored, frozenset({part})))


# ── the capture lists a camera's device ──────────────────────────────────────────────────────


async def test_a_camera_whose_spool_is_refused_is_a_device_of_the_run_at_the_next_checkpoint(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    spool = tmp_path / "spool"
    manager, capture, session_id = await _trv2_run(rig, db, spool)
    real = tmp_path / "real"
    spool.rename(real)
    spool.symlink_to(real)  # the writer's claim refuses a linked spool

    assert manager.video_sink(session_id, _trv2_stream()) is None
    await manager.persist(capture, final=False)

    assert _TRV2_CAMERA in (await _loaded(db, rig, capture.info.id)).devices
    await manager.aclose()


async def test_a_camera_with_no_row_and_no_packet_is_a_device_of_the_run_at_the_next_checkpoint(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")

    _trv2_sink(manager, session_id)
    await manager.persist(capture, final=False)

    loaded = await _loaded(db, rig, capture.info.id)
    assert _TRV2_CAMERA in loaded.devices and loaded.sensors == []
    await manager.aclose()


async def test_a_camera_whose_device_cannot_be_listed_gets_no_sink(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A device the run cannot list is one no reader could be denied: its video is not taken,
    so none of it reaches a total (fail closed)."""
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    monkeypatch.setattr(capture_module, "MAX_RECORDING_DEVICES", len(capture.devices))

    assert manager.video_sink(session_id, _trv2_stream()) is None
    assert _TRV2_CAMERA not in capture.devices
    await manager.aclose()


# ── the route ────────────────────────────────────────────────────────────────────────────────


async def test_a_teammate_reads_only_the_visible_cameras_totals_while_the_recorders_own_has_no_row(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str], bob_headers: dict[str, str],
) -> None:  # fmt: skip
    """The board's key is a part of the run: its camera files rows the teammate reads. The other
    camera's key is the recorder's alone and files no row (it sends no key unit): its dropped unit
    is in the run totals and in its own share, so the teammate reads the board camera's bytes and
    none of that drop."""
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    _trv2_keys(_trv2_sink(manager, session_id, device=_TCV_REF), 2)
    assert _trv2_sink(manager, session_id).put(_trvr_unit(utcnow(), key=False))
    await manager.stop(capture.info.id)
    url = rig.team.url("bench", "runs", str(capture.info.id))

    hers = (await client.get(url, headers=alice_headers)).json()["data"]
    his = (await client.get(url, headers=bob_headers)).json()["data"]

    assert (await _tcv_recording(db, capture.info.id)).sensor_dropped == 1
    assert [row["device_id"] for row in hers["manifest"]["sensors"]] == [_TCV_REF]
    assert hers["recording"]["sensor_dropped"] == 1 and hers["recording"]["sensor_bytes"] > 0
    assert [row["device_id"] for row in his["manifest"]["sensors"]] == [_TCV_REF]
    seen = his["recording"]
    assert seen["sensor_bytes"] == hers["recording"]["sensor_bytes"] > 0  # only the board files
    assert (seen["sensor_dropped"], seen["sensor_gaps"]) == (0, [])
    assert (seen["sensor_stopped_at"], seen["sensor_stop_reason"]) == (None, None)
