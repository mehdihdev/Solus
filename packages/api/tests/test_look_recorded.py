"""SOLUSDEV-330 P7-20 (P7 spec 1.18; docs/api/bench-runs.md, "Looks at a recording"): a recorded
look's input, and its finding filed into the run.

The committed sqlite fixture goes through the real converter (P6-11) and the filing (P6-13) as
Alice, its camera part mapped by its alias, the arm's joint and the lidar by their references.
A P5-style run with an H.264 camera segment is saved as P5's tests save one. The look itself is
the scheduler's (`look_recording`) on the replay adapter: no network, no real model.
"""

from __future__ import annotations

import json
import math
import struct
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final

import pytest
from httpx import AsyncClient
from solus_api.agent.tools.bench_tool_types import LOOK
from solus_api.graph import kinds
from solus_api.graph.findings import list_findings
from solus_api.hardware.config import PartConfig, PartLimits, TelemetryChannel
from solus_api.livebench.looks.look_recorded import (
    file_look_finding,
    recorded_look_request,
    scan_numbers,
)
from solus_api.livebench.looks.look_types import (
    LOOK_WORDS,
    NO_DECODER,
    DecodedStill,
    DecodeRefusal,
    DecodeRequest,
    DecodeScope,
    LookRequest,
)
from solus_api.livebench.media_units import AccessUnit, pack_unit, parse_unit
from solus_api.livebench.recordings.recording_mapping import ROS2_ALIAS_TAG
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunManifest, SensorReference
from solus_api.livebench.runs.recording_types import SensorSegment
from solus_api.livebench.runs.sensor_frames import ScanRecord
from solus_api.livebench.session_stream_types import MEDIA_CODEC, MEDIA_PRODUCER
from solus_api.models import GraphEdge, GraphEntity
from solus_api.services.artifacts import RUN_SENSOR_TOOL, create_artifact
from test_bench_look_tools import _tblt_call, _tblt_deps, _tblt_value
from test_look_scheduler import _tlsc_jpeg, _TlscRig, tlsc
from test_recorded_run_reader import _TRD_SERVO_A, _TRD_START, _trd_entity, _trd_packet
from test_recording_judge import _trj_file, _trj_part, _TrjEdit
from test_run_file_routes import _trf_manifest, _trf_save
from test_run_subject import _hide
from test_video_frames import _TVF_DELTA, _TVF_KEY, _tvf_segment, _tvf_video

__all__ = ["tlsc"]  # the rig's fixture, used here by name

_TLRC_CAMERA: Final = "/camera/image_raw"
_TLRC_COMPRESSED: Final = "/camera/image/compressed"
_TLRC_JOINT: Final = "/joint_states/arm"
_TLRC_LIDAR: Final = "/scan"
_TLRC_FROZEN_MS: Final = 6000  # inside the fixture's frozen stretch (4 s to 8 s)
_TLRC_SPREAD_US: Final = 1_000_000
_TLRC_TTL: Final = 3600
_TLRC_VIDEO: Final = "usb:TLRC-CAMERA-0001"
_TLRC_VIDEO_AT_MS: Final = 3000
_TLRC_CONCERN: Final = json.dumps(
    {"sees": "The picture does not change.", "concern": {"part": "P1", "what": "Frozen picture."}}
)
_TLRC_QUESTION: Final = "is the picture frozen here?"


@dataclass(frozen=True)
class _TlrcWorld:
    """Alice's filed recording of the fixture in the rig's project, and its mapped parts."""

    rig: _TlscRig
    camera: uuid.UUID
    arm: uuid.UUID
    lidar: uuid.UUID
    run_id: uuid.UUID
    started_at: datetime
    second_camera: uuid.UUID | None = None


@dataclass
class _TlrcDecoder:
    """A decoder double: it answers `answer` and keeps every request (no child starts)."""

    answer: Any
    asked: list[DecodeRequest] = field(default_factory=list)

    async def decode(self, request: DecodeRequest) -> Any:
        self.asked.append(request)
        return self.answer


def _tlrc_alias(device: str) -> dict[str, Any]:
    return {"sim_aliases": [{"provider": ROS2_ALIAS_TAG, "device_id": device}]}


async def _tlrc_world(
    rig: _TlscRig, tmp_path: Path, *, edit: _TrjEdit | None = None, joint: str = _TLRC_JOINT,
    joint_name: str = "Arm joint", second_camera: bool = False,
) -> _TlrcWorld:  # fmt: skip
    """The fixture converted and filed by Alice, its camera, arm joint and lidar mapped, each
    on one robot (the run's root, so hiding a part hides the part, not the run)."""
    config = PartConfig(
        telemetry=[TelemetryChannel(name="position", unit="rad")],
        limits=PartLimits(values={"position_min": -0.5, "position_max": 2.0}),
    )
    async with rig.maker() as db:
        arm = await _trj_part(db, rig.team, joint_name, config, external_ref=joint)
        camera = await _trj_part(
            db, rig.team, "Hidden camera", None, attrs=_tlrc_alias(_TLRC_CAMERA)
        )
        lidar = await _trj_part(db, rig.team, "Lidar", None, external_ref=_TLRC_LIDAR)
        parts = [arm, camera, lidar]
        if second_camera:
            alias = _tlrc_alias(_TLRC_COMPRESSED)
            parts.append(await _trj_part(db, rig.team, "Shared camera", None, attrs=alias))
        robot = await _trj_part(db, rig.team, "Bench robot", None)
        robot.kind = kinds.PHYSICAL_ROBOT
        db.add_all(
            GraphEdge(project_id=rig.project, src_id=robot.id, dst_id=part.id,
                      relation_type="contains", domain_pair="project<->project", origin="manual")
            for part in parts
        )  # fmt: skip
        await db.commit()
    second = parts[3].id if second_camera else None
    run_id = await _trj_file(rig.app, rig.maker, rig.team, tmp_path, edit)
    entity = await _tlrc_entity(rig, run_id)
    started = run_store.summary(entity).started_at
    return _TlrcWorld(rig, camera.id, arm.id, lidar.id, run_id, started, second)


async def _tlrc_entity(rig: _TlscRig, run_id: uuid.UUID) -> GraphEntity:
    async with rig.maker() as db:
        entity = await db.get(GraphEntity, run_id, populate_existing=True)
        assert entity is not None
        return entity


async def _tlrc_stored(rig: _TlscRig, run_id: uuid.UUID) -> RunManifest:
    async with rig.maker() as db:
        entity = await _tlrc_entity(rig, run_id)
        store = rig.app.state.artifact_store
        return await run_store.load(db, store, entity, rig.alice_id, _TLRC_TTL)


async def _tlrc_request(
    rig: _TlscRig, run_id: uuid.UUID, at_ms: int, *, viewer: uuid.UUID | None = None,
    part_id: uuid.UUID | None = None, decoder: Any = NO_DECODER, question: str | None = None,
) -> LookRequest | str:  # fmt: skip
    async with rig.maker() as db:
        return await recorded_look_request(
            db, rig.app.state.artifact_store, project_id=rig.project, team_id=rig.team_id,
            viewer_id=viewer or rig.alice_id, run_id=run_id, at_ms=at_ms, part_id=part_id,
            question=question, decoder=decoder, ttl=_TLRC_TTL,
        )  # fmt: skip


async def _tlrc_look(
    rig: _TlscRig, run_id: uuid.UUID, at_ms: int, *, user: uuid.UUID | None = None,
    project: uuid.UUID | None = None, **more: Any,
) -> dict[str, Any]:  # fmt: skip
    """`bench.look {run_id, at_ms, ...}` through the registry as `user` in `project` (Alice in
    the rig's), with the bench's captures."""
    deps = _tblt_deps(rig, captures=rig.app.state.bench_runs)
    args = {"run_id": str(run_id), "at_ms": at_ms, **more}
    called = await _tblt_call(rig, LOOK, args, user=user, deps=deps, project=project)
    return _tblt_value(called)


async def _tlrc_rows(rig: _TlscRig, run_id: uuid.UUID) -> list[GraphEntity]:
    async with rig.maker() as db:
        rows, _ = await list_findings(db, rig.project, status="open", run=run_id, limit=50)
        return list(rows)


def _tlrc_us(at: datetime) -> int:
    return (at - datetime(1970, 1, 1, tzinfo=at.tzinfo)) // timedelta(microseconds=1)


# ---------------------------------------------------------------------------- scan_numbers


def _tlrc_polar(angle_min: float, step: float, ranges: list[float]) -> ScanRecord:
    head = struct.pack("<ffI", angle_min, step, len(ranges))
    return ScanRecord(0, head + struct.pack(f"<{len(ranges)}f", *ranges))


def test_scan_numbers_reads_the_closest_return_its_bearing_and_12_sectors() -> None:
    scan = _tlrc_polar(0.0, math.pi / 2, [2.0, 0.5, math.nan, 3.0])

    numbers = scan_numbers(scan)

    assert numbers.closest_m == pytest.approx(0.5)
    assert numbers.bearing_deg == pytest.approx(90.0)
    expected: list[float | None] = [None] * 12
    expected[0], expected[3], expected[9] = 2.0, 0.5, 3.0
    assert [None if s is None else pytest.approx(s) for s in numbers.sectors_m] == expected


def test_a_scan_of_only_nan_returns_reads_no_closest_and_empty_sectors() -> None:
    numbers = scan_numbers(_tlrc_polar(-math.pi, 0.01, [math.nan] * 8))

    assert (numbers.closest_m, numbers.bearing_deg) == (None, None)
    assert numbers.sectors_m == (None,) * 12


def test_a_points_scan_reads_its_planar_bearing() -> None:
    message = struct.pack("<I", 2) + struct.pack("<6f", 0.0, -1.0, 0.0, 4.0, 0.0, 0.0)

    numbers = scan_numbers(ScanRecord(0, message), kind=2)

    assert numbers.closest_m == pytest.approx(1.0)
    assert numbers.bearing_deg == pytest.approx(-90.0)
    assert numbers.sectors_m[9] == pytest.approx(1.0)
    assert numbers.sectors_m[0] == pytest.approx(4.0)


def test_a_cut_scan_message_reads_as_no_scan_numbers_never_raises() -> None:
    numbers = scan_numbers(ScanRecord(0, b"\x00\x00"))

    assert (numbers.closest_m, numbers.bearing_deg, numbers.sectors_m) == (None, None, (None,) * 12)


# ---------------------------------------------------------------------------- a converted run


async def test_the_frozen_moment_offers_the_camera_first_three_stills_the_scan_and_the_numbers(
    tlsc: _TlscRig, tmp_path: Path
) -> None:
    world = await _tlrc_world(tlsc, tmp_path)

    request = await _tlrc_request(tlsc, world.run_id, _TLRC_FROZEN_MS, question=_TLRC_QUESTION)

    assert isinstance(request, LookRequest), request
    at = world.started_at + timedelta(milliseconds=_TLRC_FROZEN_MS)
    assert request.moment == at and request.recorded and request.recording_run is None
    assert request.bucket == world.run_id and request.billed_user == tlsc.alice_id
    assert request.camera.label == "P1" and request.camera.part_id == world.camera
    assert request.offered[0] == request.camera and len(request.offered) <= 8
    labels = {part.part_id: part.label for part in request.offered}
    assert world.arm in labels and request.root_id == world.camera
    targets = (_tlrc_us(at) - _TLRC_SPREAD_US, _tlrc_us(at), _tlrc_us(at) + _TLRC_SPREAD_US)
    assert len(request.stills) == 3
    for still, target in zip(request.stills, targets, strict=True):
        # the fixture's 5 Hz camera, its pictures read within [at - 1 s, at + 1 s] only
        assert abs(still.at_us - target) <= 250_000
        assert still.jpeg.startswith(b"\xff\xd8") and still.width <= 640 and still.height <= 360
    assert request.scan is not None and request.scan.closest_m is not None
    assert 0.12 <= request.scan.closest_m <= 12.0 and len(request.scan.sectors_m) == 12
    value, unit, age_ms = request.numbers[labels[world.arm]]["position"]
    assert abs(value - 0.75) < 0.15 and age_ms == 0  # the arm sweeps 1.5 rad in 12 s
    assert request.question == _TLRC_QUESTION and request.trigger == "asked"


async def test_a_moment_past_the_run_s_end_is_no_picture(tlsc: _TlscRig, tmp_path: Path) -> None:
    world = await _tlrc_world(tlsc, tmp_path)

    assert await _tlrc_request(tlsc, world.run_id, 600_000) == "no_picture"


async def test_a_run_with_no_camera_row_is_no_picture(tlsc: _TlscRig) -> None:
    async with tlsc.maker() as db:
        robot = await _trd_entity(db, tlsc.project, "arm", kinds.PHYSICAL_ROBOT)
        elbow = await _trd_entity(db, tlsc.project, "elbow", kinds.PART)
        manifest = _trf_manifest(robot, [(elbow, "elbow", _TRD_SERVO_A)], [])
        run = await _trf_save(db, tlsc.app, tlsc.team, manifest)
        await db.commit()

    assert await _tlrc_request(tlsc, run, 1000) == "no_picture"
    assert await _tlrc_request(tlsc, uuid.uuid4(), 1000) == "not_found"


# ---------------------------------------------------------------------------- an H.264 run


def _tlrc_unit(ms: int) -> AccessUnit:
    key = ms % 1000 == 0
    capture_us = _tlrc_us(_TRD_START) + ms * 1000
    unit = AccessUnit(key=key, capture_us=capture_us, payload=_TVF_KEY if key else _TVF_DELTA,
                      nal_types=())  # fmt: skip
    return parse_unit(pack_unit(unit))


async def _tlrc_h264_run(rig: _TlscRig) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    """A recorded run of one H.264 camera (a key unit each second, 0 to 5 s) and an elbow whose
    samples start 1.5 s before `started_at`: its id, the camera, the elbow, the segment's id."""
    units = [_tlrc_unit(ms) for ms in range(0, 5001, 100)]
    data = _tvf_segment([_tvf_video(unit, _TLRC_VIDEO) for unit in units])
    async with rig.maker() as db:
        robot = await _trd_entity(db, rig.project, "rig", kinds.PHYSICAL_ROBOT)
        camera = await _trd_entity(db, rig.project, "h264 camera", kinds.PART)
        elbow = await _trd_entity(db, rig.project, "elbow", kinds.PART)
        artifact = await create_artifact(
            db, rig.app.state.artifact_store, project_id=rig.project, created_by=rig.alice_id,
            data=data, media_type="application/x-mcap", source_tool=RUN_SENSOR_TOOL,
            tool_call_id=None,
        )  # fmt: skip
        artifact.retained = True
        segment = SensorSegment(
            from_at=_TRD_START, to_at=_TRD_START + timedelta(seconds=5), codec=MEDIA_CODEC,
            producer=MEDIA_PRODUCER, width=640, height=360, frame_count=len(units),
        )  # fmt: skip
        row = SensorReference(artifact_id=artifact.id, timestamp=_TRD_START, kind="camera",
                              device_id=_TLRC_VIDEO, segment=segment)  # fmt: skip
        parts = [(camera, "h264 camera", _TLRC_VIDEO), (elbow, "elbow", _TRD_SERVO_A)]
        packets = [_trd_packet(_TRD_SERVO_A, -1500), _trd_packet(_TRD_SERVO_A, _TLRC_VIDEO_AT_MS)]
        stated = _trf_manifest(robot, parts, []).model_dump(mode="json")
        manifest = RunManifest.model_validate(
            {**stated, "sensors": [row.model_dump(mode="json")],
             "packets": [packet.model_dump(mode="json") for packet in packets]}
        )  # fmt: skip
        run = await _trf_save(db, rig.app, rig.team, manifest)
        await db.commit()
        return run, camera, elbow, artifact.id


async def test_an_h264_run_with_no_decoder_answers_h264_unavailable_with_no_call(
    tlsc: _TlscRig,
) -> None:
    run, _, _, _ = await _tlrc_h264_run(tlsc)

    assert tlsc.scheduler.decoder is NO_DECODER
    assert await _tlrc_request(tlsc, run, _TLRC_VIDEO_AT_MS) == "h264_unavailable"
    value = await _tlrc_look(tlsc, run, _TLRC_VIDEO_AT_MS)

    assert value["looked"] is False and value["note"] == LOOK_WORDS["h264_unavailable"]
    assert tlsc.gateway.calls == [] and tlsc.adapter.sent == []


async def test_the_decoder_is_asked_from_the_key_unit_to_the_latest_wanted_time(
    tlsc: _TlscRig,
) -> None:
    run, camera, elbow, artifact = await _tlrc_h264_run(tlsc)
    at_us = _tlrc_us(_TRD_START) + _TLRC_VIDEO_AT_MS * 1000
    want = (at_us - _TLRC_SPREAD_US, at_us, at_us + _TLRC_SPREAD_US)
    stills = tuple(DecodedStill(t, _tlsc_jpeg((320, 180)), 320, 180) for t in want)
    decoder = _TlrcDecoder(stills)

    request = await _tlrc_request(tlsc, run, _TLRC_VIDEO_AT_MS, decoder=decoder)

    (asked,) = decoder.asked
    assert asked.scope == DecodeScope(tlsc.alice_id, run, artifact)
    assert asked.want_us == want and (asked.max_width, asked.max_height) == (640, 360)
    assert asked.units[0].key and asked.units[0].capture_us == want[0]  # the key unit at 2 s
    assert all(unit.capture_us <= want[-1] for unit in asked.units)
    assert asked.units[-1].capture_us == want[-1] and len(asked.units) == 21
    assert isinstance(request, LookRequest), request
    assert [s.at_us for s in request.stills] == list(want) and request.camera.part_id == camera
    assert request.root_id != camera  # the run's robot
    labels = {part.part_id: part.label for part in request.offered}
    # the window counts from the recorded origin, 1.5 s before started_at: no 1.5 s offset
    assert request.numbers[labels[elbow]]["position"] == (30.0, "deg", 0)


@pytest.mark.parametrize(
    ("reason", "outcome"),
    [
        ("unavailable", "h264_unavailable"),
        ("too_long", "no_picture"),
        ("timed_out", "no_picture"),
        ("failed", "no_picture"),
        ("refused_output", "no_picture"),
    ],
)
async def test_each_decoder_refusal_is_its_outcome_with_no_call(
    tlsc: _TlscRig, reason: Any, outcome: str
) -> None:
    run, _, _, _ = await _tlrc_h264_run(tlsc)

    answer = await _tlrc_request(
        tlsc, run, _TLRC_VIDEO_AT_MS, decoder=_TlrcDecoder(DecodeRefusal(reason))
    )

    assert answer == outcome and tlsc.adapter.sent == []


# ---------------------------------------------------------------------------- the tool's look


def _tlrc_rows_of(manifest: RunManifest, device: str, part: uuid.UUID) -> str:
    """Every stored row of one part, as JSON: its part row, its sensors and its packets."""
    rows = {
        "parts": [p.model_dump(mode="json") for p in manifest.parts if p.entity_id == part],
        "sensors": [s.model_dump(mode="json") for s in manifest.sensors if s.device_id == device],
        "packets": [p.model_dump(mode="json") for p in manifest.packets if p.device_id == device],
    }
    return json.dumps(rows, sort_keys=True)


async def test_the_recorder_s_look_is_counted_and_its_finding_filed_into_the_run(
    tlsc: _TlscRig, tmp_path: Path, client: AsyncClient
) -> None:
    world = await _tlrc_world(tlsc, tmp_path)
    async with tlsc.maker() as db:
        await _hide(db, tlsc.alice_id, world.lidar)  # the recorder's alone
    before = await _tlrc_entity(tlsc, world.run_id)
    lidar_rows = _tlrc_rows_of(await _tlrc_stored(tlsc, world.run_id), _TLRC_LIDAR, world.lidar)
    tlsc.adapter.answer = _TLRC_CONCERN

    value = await _tlrc_look(tlsc, world.run_id, _TLRC_FROZEN_MS, question=_TLRC_QUESTION)

    assert value["looked"] is True and value["note"] == LOOK_WORDS["raised"]
    assert value["stills"] == 3
    assert len(tlsc.adapter.sent) == 1 and len(tlsc.adapter.sent[0].images) == 3
    (row,) = await _tlrc_rows(tlsc, world.run_id)
    assert value["finding_id"] == str(row.id)  # B9: the answer names the finding it raised
    evidence = row.attrs["evidence"]
    assert row.attrs["rule_id"] == "sol_look" and evidence["recorded"] is True
    assert evidence["session_id"] == evidence["run_id"] == str(world.run_id)
    after = await _tlrc_entity(tlsc, world.run_id)
    assert after.attrs["model_calls"]["look"] == 1
    for key in ("created_by", "recorded_by"):
        assert after.attrs.get(key) == before.attrs.get(key)
    stored = await _tlrc_stored(tlsc, world.run_id)
    (filed,) = [f for f in stored.findings if f.finding_id == row.id]
    at = world.started_at + timedelta(milliseconds=_TLRC_FROZEN_MS)
    assert filed.occurrences and filed.occurrences[0].from_at <= at <= filed.occurrences[0].to_at
    assert _tlrc_rows_of(stored, _TLRC_LIDAR, world.lidar) == lidar_rows
    detail = await client.get(tlsc.team.url("bench", "runs", str(world.run_id)), headers=tlsc.alice)
    body = detail.json().get("data", detail.json())
    assert str(row.id) in [f["finding_id"] for f in body["manifest"]["findings"]]

    await tlsc.clock.advance(6)  # the guards' spacing
    again = await _tlrc_look(tlsc, world.run_id, _TLRC_FROZEN_MS)

    assert again["note"] == LOOK_WORDS["raised"]
    (bumped,) = await _tlrc_rows(tlsc, world.run_id)
    assert bumped.id == row.id and bumped.attrs["count"] == 2
    kept = [f for f in (await _tlrc_stored(tlsc, world.run_id)).findings if f.finding_id == row.id]
    assert len(kept) == 1 and kept[0].count == 2
    assert (await _tlrc_entity(tlsc, world.run_id)).attrs["model_calls"]["look"] == 2


async def test_a_teammate_s_look_raises_its_own_finding_and_saves_nothing(
    tlsc: _TlscRig, tmp_path: Path, client: AsyncClient
) -> None:
    world = await _tlrc_world(tlsc, tmp_path)
    before = await _tlrc_entity(tlsc, world.run_id)
    stored = (await _tlrc_stored(tlsc, world.run_id)).model_dump_json()
    tlsc.adapter.answer = _TLRC_CONCERN

    value = await _tlrc_look(tlsc, world.run_id, _TLRC_FROZEN_MS, user=tlsc.bob_id)

    assert value["looked"] is True and value["note"] == LOOK_WORDS["raised"]
    (row,) = await _tlrc_rows(tlsc, world.run_id)
    evidence = row.attrs["evidence"]
    assert evidence["recorded"] is True and evidence["run_id"] == str(world.run_id)
    after = await _tlrc_entity(tlsc, world.run_id)
    assert after.attrs["model_calls"] == {**before.attrs.get("model_calls", {}), "look": 1}
    unchanged = {k: v for k, v in after.attrs.items() if k != "model_calls"}
    assert unchanged == {k: v for k, v in before.attrs.items() if k != "model_calls"}
    assert (await _tlrc_stored(tlsc, world.run_id)).model_dump_json() == stored
    assert tlsc.guards.used((world.run_id, tlsc.bob_id)) == 1
    assert tlsc.guards.used((world.run_id, tlsc.alice_id)) == 0
    for headers in (tlsc.alice, tlsc.bob):
        listed = await client.get(tlsc.team.url("findings"), headers=headers)
        assert listed.status_code == 200, listed.text
        assert str(row.id) not in listed.text


async def test_filing_refuses_anyone_but_the_recorder_and_leaves_the_run(
    tlsc: _TlscRig, tmp_path: Path
) -> None:
    world = await _tlrc_world(tlsc, tmp_path)
    tlsc.adapter.answer = _TLRC_CONCERN
    await _tlrc_look(tlsc, world.run_id, _TLRC_FROZEN_MS, user=tlsc.bob_id)
    (row,) = await _tlrc_rows(tlsc, world.run_id)
    before = await _tlrc_entity(tlsc, world.run_id)

    async with tlsc.maker() as db:
        filed = await file_look_finding(
            db, tlsc.app.state.artifact_store, project_id=tlsc.project, run_id=world.run_id,
            finding_id=row.id, asker=tlsc.bob_id, ttl=_TLRC_TTL,
        )  # fmt: skip

    assert filed is False
    assert (await _tlrc_entity(tlsc, world.run_id)).attrs == before.attrs

    async with tlsc.maker() as db:
        unknown = await file_look_finding(
            db, tlsc.app.state.artifact_store, project_id=tlsc.project, run_id=world.run_id,
            finding_id=uuid.uuid4(), asker=tlsc.alice_id, ttl=_TLRC_TTL,
        )  # fmt: skip

    assert unknown is False
