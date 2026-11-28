"""SOLUSDEV-330 P5b-04: a viewer reads the video totals of the cameras they see (decision 34).

A viewer from whom nothing of the run is withheld reads the five stored `sensor_*` totals. Any
other viewer reads them computed from the record's per-camera share, counting only the entries
whose device has a `camera` row in their visible manifest: bytes and drops summed, gaps merged by
the run totals' rule, the stop the earliest of those cameras', and a `segment_limit` stop left
out when any entry is not counted. No share (a run from before P5b) or no camera row: the
defaults. The share itself is answered by no route, no SOL tool and no write-up
(docs/api/bench-runs.md, "Who reads them"). No camera, no device: synthetic units.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from solus_api.agent.tools import ToolCall, ToolRegistry, build_get_entity_tool
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.runs.models import PartEvidence, RunManifest, SensorReference
from solus_api.livebench.runs.recording_types import (
    RunRecording,
    SegmentGap,
    SensorDeviceTotals,
    StopReason,
)
from solus_api.livebench.runs.run_visibility import (
    recording_seen,
    video_sight,
    video_whole,
    without_hidden,
)
from solus_api.livebench.runs.video_device_totals import seen_video_totals
from solus_api.livebench.runs.write_up_plan import plan_write_up
from solus_api.models import utcnow
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_capture_v3 import _TCV_REF, _tcv_recording
from test_run_recorder_video import _TRV2_CAMERA, _trv2_keys, _trv2_run, _trv2_sink
from test_run_recording_service import _RrsRig
from test_run_recording_service import rig as rig
from test_run_video_recorder import _trvr_unit

_VVT_A, _VVT_B, _VVT_C, _VVT_D = (f"usb:VVT-CAMERA-{n}" for n in "ABCD")
_VVT_BOARD = "usb:VVT-BOARD"
_VVT_T0 = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
_VVT_DEFAULTS: tuple[Any, ...] = (0, 0, [], None, None)
#: the keys a run's `recording` has had since P5, for every viewer
_VVT_KEYS = {
    "mode", "segments", "gaps", "bytes", "written", "dropped", "stopped_at", "stop_reason",
    "overview_only_reason", "sensor_bytes", "sensor_dropped", "sensor_gaps",
    "sensor_stopped_at", "sensor_stop_reason",
}  # fmt: skip


def _vvt_at(seconds: float) -> datetime:
    return _VVT_T0 + timedelta(seconds=seconds)


def _vvt_gap(seconds: float, to: float | None = None, count: int = 1) -> SegmentGap:
    return SegmentGap(from_at=_vvt_at(seconds), to_at=_vvt_at(to or seconds), count=count)


def _vvt_entry(
    device: str,
    size: int = 0,
    dropped: int = 0,
    gaps: list[SegmentGap] | None = None,
    stop: tuple[float, StopReason] | None = None,
) -> SensorDeviceTotals:
    at, reason = (None, None) if stop is None else (_vvt_at(stop[0]), stop[1])
    return SensorDeviceTotals(
        device_id=device, bytes=size, dropped=dropped, gaps=gaps or [], stopped_at=at,
        stop_reason=reason,
    )  # fmt: skip


def _vvt_recording(*entries: SensorDeviceTotals) -> RunRecording:
    """A full run's recording with `entries` as its share and the run totals they sum to (its
    stop the run's first; its gaps every entry's, as stored)."""
    stops = [(e.stopped_at, e.stop_reason) for e in entries if e.stopped_at is not None]
    at, reason = min(stops, key=lambda stop: stop[0], default=(None, None))
    return RunRecording(
        mode="full", bytes=7, sensor_bytes=sum(e.bytes for e in entries),
        sensor_dropped=sum(e.dropped for e in entries),
        sensor_gaps=[gap for e in entries for gap in e.gaps][:64], sensor_stopped_at=at,
        sensor_stop_reason=reason, sensor_devices=list(entries),
    )  # fmt: skip


def _vvt_manifest(
    cameras: dict[str, uuid.UUID | None], *, rowless: tuple[str, ...] = (), board: bool = False
) -> tuple[RunManifest, dict[str, uuid.UUID]]:
    """A run of `cameras` (a device to its part, or None: the recorder's alone), each with a
    `camera` row but the `rowless` ones, and (`board`) a part that is no camera. Its parts by
    device."""
    parts = {device: part for device, part in cameras.items() if part is not None}
    if board:
        parts = {**parts, _VVT_BOARD: uuid.uuid4()}
    rows = [
        SensorReference(artifact_id=uuid.uuid4(), timestamp=_VVT_T0, kind="camera", device_id=d)
        for d in cameras
        if d not in rowless
    ]
    evidence = [PartEvidence.model_construct(entity_id=p, device_id=d) for d, p in parts.items()]
    manifest = RunManifest(robot_id=uuid.uuid4(), started_at=_VVT_T0).model_copy(
        update={"parts": evidence, "sensors": rows, "devices": [*cameras, *parts]}
    )
    return manifest, parts


def _vvt_seen(
    recording: RunRecording,
    stored: RunManifest,
    hidden: frozenset[uuid.UUID] = frozenset(),
    devices: frozenset[str] = frozenset(),
) -> RunRecording:
    seen = recording_seen(recording, video_sight(stored, without_hidden(stored, hidden, devices)))
    assert seen is not None and seen.sensor_devices is None
    assert set(seen.model_dump(mode="json")) == _VVT_KEYS
    return seen


def _vvt_five(recording: RunRecording) -> tuple[Any, ...]:
    return (
        recording.sensor_bytes,
        recording.sensor_dropped,
        recording.sensor_gaps,
        recording.sensor_stopped_at,
        recording.sensor_stop_reason,
    )


def _vvt_own(entry: SensorDeviceTotals) -> tuple[Any, ...]:
    return (entry.bytes, entry.dropped, entry.gaps, entry.stopped_at, entry.stop_reason)


# ── the computation ──────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("by", ["part", "recorder_only"])
def test_a_viewer_shown_one_camera_of_two_reads_that_cameras_own_totals(by: str) -> None:
    shown = _vvt_entry(_VVT_A, 100, 2, [_vvt_gap(1, 2, 2)], (5, "writer_failed"))
    hidden = _vvt_entry(_VVT_B, 900, 5, [_vvt_gap(1.5, count=5)], (3, "session_cap"))
    secret = uuid.uuid4() if by == "part" else None
    stored, parts = _vvt_manifest({_VVT_A: uuid.uuid4(), _VVT_B: secret})
    withheld: tuple[frozenset[uuid.UUID], frozenset[str]] = (frozenset(), frozenset({_VVT_B}))
    if secret is not None:
        withheld = (frozenset({secret}), frozenset())

    seen = _vvt_seen(_vvt_recording(shown, hidden), stored, *withheld)

    assert _vvt_five(seen) == _vvt_own(shown)
    lone, lone_parts = _vvt_manifest({_VVT_A: parts[_VVT_A]}, board=True)
    alone = _vvt_seen(_vvt_recording(shown), lone, frozenset({lone_parts[_VVT_BOARD]}))
    assert _vvt_five(seen) == _vvt_five(alone)  # nothing of the hidden camera's share in it
    assert (seen.mode, seen.bytes) == ("full", 7)  # the telemetry is the run's, as before


def test_a_viewer_from_whom_only_a_part_that_is_no_camera_is_hidden_reads_the_cameras_sum() -> None:
    a = _vvt_entry(_VVT_A, 100, 1, [_vvt_gap(1)], (9, "writer_failed"))
    b = _vvt_entry(_VVT_B, 40, 3, [_vvt_gap(5, count=3)], (6, "session_cap"))
    stored, parts = _vvt_manifest({_VVT_A: uuid.uuid4(), _VVT_B: uuid.uuid4()}, board=True)
    seen_manifest = without_hidden(stored, frozenset({parts[_VVT_BOARD]}))
    assert not video_whole(stored, seen_manifest)

    seen = _vvt_seen(_vvt_recording(a, b), stored, frozenset({parts[_VVT_BOARD]}))

    assert _vvt_five(seen) == (140, 4, [*a.gaps, *b.gaps], _vvt_at(6), "session_cap")


def test_one_cameras_gaps_read_exactly_its_own_with_only_a_board_hidden() -> None:
    a = _vvt_entry(_VVT_A, 10, 4, [_vvt_gap(1, count=2), _vvt_gap(4, 5, 2)])
    stored, parts = _vvt_manifest({_VVT_A: uuid.uuid4()}, board=True)

    seen = _vvt_seen(_vvt_recording(a), stored, frozenset({parts[_VVT_BOARD]}))

    assert seen.sensor_gaps == a.gaps


@pytest.mark.parametrize("rowless", [False, True])
def test_a_viewer_who_sees_no_camera_row_reads_the_defaults(rowless: bool) -> None:
    """The one camera hidden; or (`rowless`) the camera the viewer may see has no listed row:
    its drops are not theirs to read (the desktop draws no video without a row)."""
    secret = uuid.uuid4()
    hidden = _vvt_entry(_VVT_A, 500, 1, [_vvt_gap(1)], (2, "writer_failed"))
    entries = [hidden]
    cameras: dict[str, uuid.UUID | None] = {_VVT_A: secret}
    if rowless:
        entries.append(_vvt_entry(_VVT_B, 0, 3, [_vvt_gap(3, count=3)], (4, "writer_failed")))
        cameras[_VVT_B] = uuid.uuid4()
    stored, _ = _vvt_manifest(cameras, rowless=(_VVT_B,))

    seen = _vvt_seen(_vvt_recording(*entries), stored, frozenset({secret}))

    assert _vvt_five(seen) == _VVT_DEFAULTS


def test_a_run_with_no_share_reads_the_defaults_for_a_partial_viewer() -> None:
    recording = _vvt_recording(_vvt_entry(_VVT_A, 100, 2)).model_copy(
        update={"sensor_devices": None}
    )
    stored, parts = _vvt_manifest({_VVT_A: uuid.uuid4()}, board=True)

    seen = _vvt_seen(recording, stored, frozenset({parts[_VVT_BOARD]}))

    assert _vvt_five(seen) == _VVT_DEFAULTS and seen.bytes == 7


def test_an_empty_share_reads_the_defaults_with_a_list() -> None:
    recording = RunRecording(mode="full", sensor_devices=[])
    stored, parts = _vvt_manifest({_VVT_A: uuid.uuid4()}, board=True)

    seen = _vvt_seen(recording, stored, frozenset({parts[_VVT_BOARD]}))

    assert _vvt_five(seen) == _VVT_DEFAULTS and isinstance(seen.sensor_gaps, list)
    assert seen_video_totals([], frozenset({_VVT_A}))["sensor_gaps"] == []


def test_a_segment_limit_stop_is_left_out_when_any_entry_is_withheld() -> None:
    a = _vvt_entry(_VVT_A, 100, 2, [_vvt_gap(8, count=2)], (7, "segment_limit"))
    b = _vvt_entry(_VVT_B, 900)
    secret = uuid.uuid4()
    stored, _ = _vvt_manifest({_VVT_A: uuid.uuid4(), _VVT_B: secret})

    seen = _vvt_seen(_vvt_recording(a, b), stored, frozenset({secret}))

    assert _vvt_five(seen) == (100, 2, a.gaps, None, None)  # its drops and gaps still count


def test_a_segment_limit_stop_is_left_out_while_an_entry_has_no_row() -> None:
    """Camera B is shown to the viewer but has no listed row; the viewer is partial because of
    the board alone. B counts for nothing (not its drop either), and A's `segment_limit` stop is
    left out because B is not counted."""
    a = _vvt_entry(_VVT_A, 100, 0, None, (7, "segment_limit"))
    cameras: dict[str, uuid.UUID | None] = {_VVT_A: uuid.uuid4(), _VVT_B: uuid.uuid4()}
    stored, parts = _vvt_manifest(cameras, rowless=(_VVT_B,), board=True)
    entries = (a, _vvt_entry(_VVT_B, 0, 1))
    hidden = frozenset({parts[_VVT_BOARD]})

    assert _vvt_five(_vvt_seen(_vvt_recording(*entries), stored, hidden)) == (
        100,
        0,
        [],
        None,
        None,
    )


def test_a_segment_limit_stop_is_kept_when_no_entry_is_withheld() -> None:
    a = _vvt_entry(_VVT_A, 100, 0, None, (7, "segment_limit"))
    stored, parts = _vvt_manifest({_VVT_A: uuid.uuid4()}, board=True)

    seen = _vvt_seen(_vvt_recording(a), stored, frozenset({parts[_VVT_BOARD]}))

    assert (seen.sensor_stopped_at, seen.sensor_stop_reason) == (_vvt_at(7), "segment_limit")


@pytest.mark.parametrize(
    ("withheld", "expected"),
    [(True, (3, "session_cap")), (False, (1, "segment_limit"))],
)
def test_the_earliest_remaining_stop_wins(
    withheld: bool, expected: tuple[float, StopReason]
) -> None:
    entries = [
        _vvt_entry(_VVT_A, 1, stop=(1, "segment_limit")),
        _vvt_entry(_VVT_B, 1, stop=(5, "writer_failed")),
        _vvt_entry(_VVT_C, 1, stop=(3, "session_cap")),
    ]
    cameras: dict[str, uuid.UUID | None] = {d: uuid.uuid4() for d in (_VVT_A, _VVT_B, _VVT_C)}
    if withheld:
        entries.append(_vvt_entry(_VVT_D, 1, stop=(0.5, "interrupted")))
        cameras[_VVT_D] = None
    stored, parts = _vvt_manifest(cameras, board=True)

    seen = _vvt_seen(
        _vvt_recording(*entries), stored, frozenset({parts[_VVT_BOARD]}), frozenset({_VVT_D})
    )

    assert (seen.sensor_stopped_at, seen.sensor_stop_reason) == (_vvt_at(expected[0]), expected[1])


def test_the_seen_cameras_gaps_merge_in_time_order_within_a_second() -> None:
    a = _vvt_entry(_VVT_A, 1, 3, [_vvt_gap(0, count=1), _vvt_gap(9, count=2)])
    b = _vvt_entry(_VVT_B, 1, 4, [_vvt_gap(0.5, 1.2, 4)])
    stored, parts = _vvt_manifest({_VVT_A: uuid.uuid4(), _VVT_B: uuid.uuid4()}, board=True)

    seen = _vvt_seen(_vvt_recording(a, b), stored, frozenset({parts[_VVT_BOARD]}))

    assert seen.sensor_gaps == [_vvt_gap(0, 1.2, 5), _vvt_gap(9, count=2)]


def test_the_seen_cameras_gaps_are_at_most_64_the_last_taking_in_the_rest() -> None:
    devices = [f"usb:VVT-MANY-{n}" for n in range(5)]
    entries = [
        _vvt_entry(d, 1, 16, [_vvt_gap(10 * (5 * k + n)) for k in range(16)])
        for n, d in enumerate(devices)
    ]  # 80 gaps 10 s apart, the cameras' interleaved

    totals = seen_video_totals(entries, frozenset(devices))

    gaps = totals["sensor_gaps"]
    assert len(gaps) == 64 and sum(gap.count for gap in gaps) == 80
    assert [gap.from_at for gap in gaps[:63]] == [_vvt_at(10 * n) for n in range(63)]
    assert (gaps[-1].from_at, gaps[-1].to_at) == (_vvt_at(630), _vvt_at(790))


def test_a_whole_viewer_reads_the_stored_totals_and_never_the_share() -> None:
    recording = _vvt_recording(_vvt_entry(_VVT_A, 100, 2, None, (7, "segment_limit")))
    stored, _ = _vvt_manifest({_VVT_A: uuid.uuid4()})

    seen = _vvt_seen(recording, stored)

    assert seen == recording.model_copy(update={"sensor_devices": None})
    assert recording_seen(recording, True) == seen  # a reader's bare `video_whole` too
    assert _vvt_five(_vvt_ok(recording_seen(recording, False))) == _VVT_DEFAULTS
    assert recording_seen(None, video_sight(stored, stored)) is None


def _vvt_ok(recording: RunRecording | None) -> RunRecording:
    assert recording is not None
    return recording


def test_a_write_up_plan_is_the_same_with_or_without_the_share() -> None:
    entries = (_vvt_entry(_VVT_A, 9, 1, [_vvt_gap(1)], (2, "segment_limit")),)
    stored, _ = _vvt_manifest({_VVT_A: None})  # no part: the plan reads the recording alone
    recording = _vvt_recording(*entries)
    kw: dict[str, Any] = {"names": {}, "earlier_id": None, "earlier_name": None}

    with_share = plan_write_up(stored, recording, comparison=None, changes=None, **kw)
    bare = recording.model_copy(update={"sensor_devices": None})

    assert with_share == plan_write_up(stored, bare, comparison=None, changes=None, **kw)
    assert "sensor_devices" not in repr(with_share)


# ── the routes ───────────────────────────────────────────────────────────────────────────────


async def _vvt_reads(
    rig: _RrsRig, client: AsyncClient, run_id: uuid.UUID, headers: dict[str, str]
) -> list[str]:
    """Every route answer about the run a viewer reads, as text: the detail, the list and the
    generic entity read."""
    urls = [
        rig.team.url("bench", "runs", str(run_id)),
        rig.team.url("bench", "runs"),
        rig.team.url("entities", str(run_id)),
    ]
    answers = [await client.get(url, headers=headers) for url in urls]
    assert [answer.status_code for answer in answers] == [200, 200, 200]
    return [answer.text for answer in answers]


async def _vvt_tool(rig: _RrsRig, run_id: uuid.UUID, viewer: uuid.UUID) -> str:
    """SOL's `get_entity` of the run for `viewer`: the tool that carries a run's attrs to a
    model (`model_facing_attrs`), as text. Its attrs hold no `recording`."""
    registry = ToolRegistry()
    registry.register(build_get_entity_tool(rig.maker, rig.project))
    with bind_scope(GraphReadScope(rig.project, viewer_id=viewer)):
        result = await registry.invoke(ToolCall(tool="get_entity", args={"entity_id": str(run_id)}))
    assert result.ok is True and result.value is not None, result
    assert "recording" not in result.value["attrs"]
    return json.dumps(result.value, default=str)


async def test_the_recorder_reads_the_totals_whole_and_a_teammate_reads_his_cameras(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str], bob_headers: dict[str, str],
) -> None:  # fmt: skip
    """The board's camera is a part of the run; the other camera is the recorder's alone, with
    a drop of its own: the teammate reads the board camera's own share and nothing of it."""
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    _trv2_keys(_trv2_sink(manager, session_id, device=_TCV_REF), 2)
    _trv2_keys(_trv2_sink(manager, session_id), 2)
    assert _trv2_sink(manager, session_id).put(_trvr_unit(utcnow(), key=False))
    await manager.stop(capture.info.id)
    url = rig.team.url("bench", "runs", str(capture.info.id))

    hers = (await client.get(url, headers=alice_headers)).json()["data"]["recording"]
    his = (await client.get(url, headers=bob_headers)).json()["data"]["recording"]

    stored = await _tcv_recording(db, capture.info.id)
    share = {entry.device_id: entry for entry in stored.sensor_devices or []}
    assert set(share) == {_TCV_REF, _TRV2_CAMERA} and share[_TRV2_CAMERA].dropped == 1
    assert set(hers) == set(his) == _VVT_KEYS
    whole = stored.model_copy(update={"sensor_devices": None}).model_dump(mode="json")
    assert hers == whole
    board = RunRecording(mode="full").model_copy(update=_vvt_named(share[_TCV_REF]))
    assert _vvt_five(RunRecording.model_validate(his)) == _vvt_five(board)
    assert 0 < his["sensor_bytes"] < hers["sensor_bytes"] and his["sensor_dropped"] == 0
    for text in await _vvt_reads(rig, client, capture.info.id, bob_headers):
        assert "sensor_devices" not in text and _TRV2_CAMERA not in text
    for text in await _vvt_reads(rig, client, capture.info.id, alice_headers):
        assert "sensor_devices" not in text
    for viewer in (rig.alice.id, rig.bob.id):
        text = await _vvt_tool(rig, capture.info.id, viewer)
        assert "sensor_devices" not in text and _TRV2_CAMERA not in text


def _vvt_named(entry: SensorDeviceTotals) -> dict[str, Any]:
    return dict(zip(_VVT_KEYS_FIVE, _vvt_own(entry), strict=True))


_VVT_KEYS_FIVE = (
    "sensor_bytes",
    "sensor_dropped",
    "sensor_gaps",
    "sensor_stopped_at",
    "sensor_stop_reason",
)


async def test_a_teammate_from_whom_nothing_is_hidden_reads_what_the_recorder_reads(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str], bob_headers: dict[str, str],
) -> None:  # fmt: skip
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    sink = _trv2_sink(manager, session_id, device=_TCV_REF)
    _trv2_keys(sink, 2)
    assert sink.put(_trvr_unit(utcnow(), key=False))  # no key unit yet: dropped
    await manager.stop(capture.info.id)
    url = rig.team.url("bench", "runs", str(capture.info.id))

    hers = (await client.get(url, headers=alice_headers)).json()["data"]["recording"]
    his = (await client.get(url, headers=bob_headers)).json()["data"]["recording"]

    stored = await _tcv_recording(db, capture.info.id)
    assert stored.sensor_devices is not None and stored.sensor_bytes > 0
    assert his == hers == stored.model_copy(update={"sensor_devices": None}).model_dump(mode="json")
    assert set(his) == _VVT_KEYS
    for text in await _vvt_reads(rig, client, capture.info.id, bob_headers):
        assert "sensor_devices" not in text
