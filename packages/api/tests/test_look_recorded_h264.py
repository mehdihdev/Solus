"""A recording's H.264 video looked at through the cached decoder (SOLUSDEV-330 P7-23, 1.18-1.20).

With no binary named (the default) `create_app()`'s scheduler's decoder is the cached decoder in
front of a child decoder that answers `unavailable`: a look answers `h264_unavailable` with no
model call and no child. The real-binary cases (P7 spec B3, B7) read the binary's path from
`SOLUS_LIVE_LOOK_DECODER_BIN` and hand it to the code themselves; the child is only ever started
by the product's own `ChildStillDecoder`. The video is P7-22's fixture (`fixtures/looks`), twice
over: 6 s at 15 fps, a key unit each second. No model call leaves the replay adapter."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Final

import pytest
from fastapi import FastAPI
from PIL import Image, ImageStat
from solus_api.core.config import Settings
from solus_api.graph import kinds
from solus_api.livebench.looks import still_decoder
from solus_api.livebench.looks.decoded_cache import CachedDecoder, DecodedCache, DecodedKey
from solus_api.livebench.looks.look_types import (
    LOOK_WORDS,
    DecodeAnswer,
    DecodedStill,
    DecodeRefusal,
    DecodeRequest,
    DecodeScope,
    StillDecoder,
)
from solus_api.livebench.looks.still_decoder import ChildStillDecoder
from solus_api.livebench.media_units import AccessUnit, pack_unit, parse_unit
from solus_api.livebench.recordings.sensor_segments import SensorSegmentWriter
from solus_api.livebench.runs.models import RunManifest, SensorReference
from solus_api.livebench.runs.recording_budget import RecordingBudget
from solus_api.livebench.runs.recording_types import SensorSegment
from solus_api.livebench.session_stream_types import MEDIA_CODEC, MEDIA_PRODUCER
from solus_api.main import create_app
from solus_api.services.artifacts import RUN_SENSOR_TOOL, create_artifact
from sqlalchemy.ext.asyncio import AsyncEngine
from test_look_recorded import _tlrc_look, _tlrc_us
from test_look_scheduler import _TlscRig, tlsc
from test_recorded_run_reader import _TRD_SERVO_A, _TRD_START, _trd_entity, _trd_packet
from test_run_file_routes import _trf_manifest, _trf_save
from test_run_subject import _hide
from test_video_frames import _tvf_segment, _tvf_video

__all__ = ["tlsc"]  # the rig's fixture, used by name

_TLRH_FIXTURE: Final = Path(__file__).parent / "fixtures" / "looks" / "camera_units.json"
_TLRH_LIVE_ENV: Final = "SOLUS_LIVE_LOOK_DECODER_BIN"
_TLRH_NO_BINARY: Final = "no decoder binary: SOLUS_LIVE_LOOK_DECODER_BIN is unset or names no file"
_TLRH_P5_DEVICE: Final = "usb:TLRH-CAMERA-0001"
_TLRH_BAG_DEVICE: Final = "/camera/h264"
_TLRH_FRAME_US: Final = 66_667  # 15 fps, as the fixture
_TLRH_AT_MS: Final = 2500  # wants 1.5 s, 2.5 s and 3.5 s: frames 22, 37 and 52
_TLRH_FRAMES: Final = (22, 37, 52)
_TLRH_FIRST_UNIT: Final = 15  # the key unit at 1 s, the last at or before 1.5 s
_TLRH_SPREAD_US: Final = 1_000_000
_TLRH_LUMA_SLACK: Final = 8
_TLRH_TIMEOUT_S: Final = 60


@dataclass
class _TlrhSpy:
    """The decoder the cache calls, watched: every request it is given and every answer."""

    inner: StillDecoder
    asked: list[DecodeRequest] = field(default_factory=list)
    answers: list[DecodeAnswer] = field(default_factory=list)

    async def decode(self, request: DecodeRequest) -> DecodeAnswer:
        self.asked.append(request)
        answer = await self.inner.decode(request)
        self.answers.append(answer)
        return answer


class _TlrhCache(DecodedCache):
    """The cache, its every read kept."""

    def __init__(self) -> None:
        super().__init__()
        self.read: list[DecodedKey] = []

    def get(self, key: DecodedKey) -> DecodedStill | None:
        self.read.append(key)
        return super().get(key)


@dataclass(frozen=True)
class _TlrhRun:
    run_id: uuid.UUID
    camera: uuid.UUID
    artifact: uuid.UUID
    units: int


@pytest.fixture
def tlrh_binary() -> Path:
    named = os.environ.get(_TLRH_LIVE_ENV, "").strip()
    binary = Path(named)
    if not named or not binary.is_file() or not os.access(binary, os.X_OK):
        pytest.skip(_TLRH_NO_BINARY)
    return binary


@pytest.fixture
def tlrh_children(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Every child the product's decoder starts (its binary), counted; it still starts."""
    started: list[Path] = []
    start = still_decoder._sd_start

    async def counted(argv: Any, work: Any, binary: Path) -> Any:
        started.append(binary)
        return await start(argv, work, binary)

    monkeypatch.setattr(still_decoder, "_sd_start", counted)
    return started


def _tlrh_fixture_units(*, start_us: int | None = None, times: int = 1) -> list[AccessUnit]:
    """The fixture's units `times` over, re-timed from `start_us` (else their own times)."""
    data = json.loads(_TLRH_FIXTURE.read_text())["units"] * times
    first = data[0]["capture_us"] if start_us is None else start_us
    return [
        parse_unit(pack_unit(AccessUnit(
            key=unit["key"], capture_us=first + i * _TLRH_FRAME_US,
            payload=base64.b64decode(unit["payload_b64"]), nal_types=(),
        )))
        for i, unit in enumerate(data)
    ]  # fmt: skip


def _tlrh_p5_segment(units: list[AccessUnit]) -> tuple[bytes, SensorSegment]:
    """As P5's live capture stores a camera: its own codec and producer."""
    data = _tvf_segment([_tvf_video(unit, _TLRH_P5_DEVICE) for unit in units])
    segment = SensorSegment(
        from_at=_TRD_START, to_at=_TRD_START + timedelta(microseconds=len(units) * _TLRH_FRAME_US),
        codec=MEDIA_CODEC, producer=MEDIA_PRODUCER, width=160, height=96, frame_count=len(units),
    )  # fmt: skip
    return data, segment


def _tlrh_bag_segment(units: list[AccessUnit], out: Path) -> tuple[bytes, SensorSegment]:
    """As P6's import passes a bag's H.264 channel through: its own writer, `avc1.` from the SPS."""
    writer = SensorSegmentWriter(out, uuid.uuid4(), budget=RecordingBudget())
    assert all(writer.put_video(_TLRH_BAG_DEVICE, u.capture_us, u.payload) for u in units)
    (row,) = writer.close().sensors
    assert row.sensor.codec.startswith("avc1.") and row.sensor.codec != MEDIA_CODEC
    return (out / row.segment.file).read_bytes(), row.sensor


async def _tlrh_run(rig: _TlscRig, tmp_path: Path, *, bag: bool = False) -> _TlrhRun:
    """Alice's recorded run of one H.264 camera (the fixture twice over) and an elbow."""
    units = _tlrh_fixture_units(start_us=_tlrc_us(_TRD_START), times=2)
    device = _TLRH_BAG_DEVICE if bag else _TLRH_P5_DEVICE
    data, segment = _tlrh_bag_segment(units, tmp_path / "bag") if bag else _tlrh_p5_segment(units)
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
        row = SensorReference(artifact_id=artifact.id, timestamp=_TRD_START, kind="camera",
                              device_id=device, segment=segment)  # fmt: skip
        parts = [(camera, "h264 camera", device), (elbow, "elbow", _TRD_SERVO_A)]
        packets = [_trd_packet(_TRD_SERVO_A, ms) for ms in (0, _TLRH_AT_MS)]
        stated = _trf_manifest(robot, parts, []).model_dump(mode="json")
        manifest = RunManifest.model_validate(
            {**stated, "sensors": [row.model_dump(mode="json")],
             "packets": [packet.model_dump(mode="json") for packet in packets]}
        )  # fmt: skip
        run = await _trf_save(db, rig.app, rig.team, manifest)
        await db.commit()
        return _TlrhRun(run, camera, artifact.id, len(units))


def _tlrh_attach(rig: _TlscRig, decoder: StillDecoder) -> None:
    """The rig's scheduler, given `decoder` as `main.py` gives the app's its own."""
    rig.scheduler.attach(
        manager=rig.manager, media=rig.app.state.bench_media, broker=rig.broker,
        artifacts=rig.app.state.artifact_store, captures=None, decoder=decoder,
    )  # fmt: skip


def _tlrh_real(rig: _TlscRig, binary: Path, spool: Path) -> tuple[_TlrhSpy, _TlrhCache]:
    spy, cache = _TlrhSpy(ChildStillDecoder(binary, spool, dev=False)), _TlrhCache()
    _tlrh_attach(rig, CachedDecoder(spy, cache))
    return spy, cache


async def _tlrh_look(rig: _TlscRig, run: uuid.UUID, **more: Any) -> dict[str, Any]:
    async with asyncio.timeout(_TLRH_TIMEOUT_S):
        return await _tlrc_look(rig, run, _TLRH_AT_MS, **more)


def _tlrh_luma(still: DecodedStill) -> float:
    with Image.open(io.BytesIO(still.jpeg)) as image:
        return float(ImageStat.Stat(image.convert("L")).mean[0])


def _tlrh_request(units: list[AccessUnit], frames: tuple[int, ...]) -> DecodeRequest:
    scope = DecodeScope(uuid.UUID(int=1), uuid.UUID(int=2), uuid.UUID(int=3))
    want = tuple(units[frame].capture_us + 10 for frame in frames)
    return DecodeRequest(scope, tuple(units), want, 640, 360)


@pytest.fixture
async def tlrh_made(
    settings: Settings, engine: AsyncEngine, tmp_path: Path, tlrh_binary: Path
) -> AsyncIterator[FastAPI]:
    """`create_app()` on settings that name the binary and a spool of the test's own."""
    named = {"bench_look_decoder_bin": tlrh_binary, "bench_recording_spool_dir": tmp_path / "spool"}
    made = create_app(settings=settings.model_copy(update=named), engine=engine)
    try:
        yield made
    finally:
        await made.state.write_ups.aclose()
        await made.state.hardware_connections.aclose()


# --- no binary: the default ---------------------------------------------------------------------


async def test_with_no_binary_create_app_s_cached_decoder_answers_unavailable_and_starts_nothing(
    app: FastAPI, tlrh_children: list[Path]
) -> None:
    decoder = app.state.bench_looks.decoder
    assert isinstance(decoder, CachedDecoder)

    answer = await decoder.decode(_tlrh_request(_tlrh_fixture_units(), (5, 22, 40)))

    assert answer == DecodeRefusal("unavailable") and tlrh_children == []


async def test_with_no_binary_an_h264_look_answers_h264_unavailable_with_no_call_and_no_child(
    tlsc: _TlscRig, tmp_path: Path, tlrh_children: list[Path]
) -> None:
    run = await _tlrh_run(tlsc, tmp_path)
    _tlrh_attach(tlsc, tlsc.app.state.bench_looks.decoder)  # create_app()'s, as it was made

    value = await _tlrh_look(tlsc, run.run_id)

    assert value["looked"] is False and value["note"] == LOOK_WORDS["h264_unavailable"]
    assert tlsc.gateway.calls == [] and tlsc.adapter.sent == [] and tlrh_children == []


# --- a real binary (Solus's build, named by SOLUS_LIVE_LOOK_DECODER_BIN) -----------------------


@pytest.mark.parametrize("bag", [False, True], ids=["p5_capture", "bag_pass_through"])
async def test_a_look_decodes_three_times_from_the_key_unit_before_and_the_next_reads_the_cache(
    tlsc: _TlscRig, tmp_path: Path, tlrh_binary: Path, tlrh_children: list[Path], bag: bool
) -> None:
    run = await _tlrh_run(tlsc, tmp_path, bag=bag)
    spy, _ = _tlrh_real(tlsc, tlrh_binary, tmp_path / "spool")

    value = await _tlrh_look(tlsc, run.run_id)

    assert value["looked"] is True and value["stills"] == 3, value
    assert len(tlsc.adapter.sent) == 1 and len(tlsc.adapter.sent[0].images) == 3
    (asked,), (answer,) = spy.asked, spy.answers
    at_us = _tlrc_us(_TRD_START) + _TLRH_AT_MS * 1000
    assert asked.want_us == (at_us - _TLRH_SPREAD_US, at_us, at_us + _TLRH_SPREAD_US)
    assert asked.scope == DecodeScope(tlsc.alice_id, run.run_id, run.artifact)
    first = _tlrc_us(_TRD_START) + _TLRH_FIRST_UNIT * _TLRH_FRAME_US
    assert asked.units[0].key and asked.units[0].capture_us == first  # the key unit at 1 s
    last = _tlrc_us(_TRD_START) + _TLRH_FRAMES[-1] * _TLRH_FRAME_US
    assert asked.units[-1].capture_us == last and len(asked.units) == 38 < run.units
    assert isinstance(answer, tuple) and [s.at_us for s in answer] == list(asked.want_us)
    for still, frame in zip(answer, _TLRH_FRAMES, strict=True):
        assert still.width <= 640 and still.height <= 360
        luma = 4 * (frame % 45) * 255 / 219  # the fixture's frame, full range
        assert abs(_tlrh_luma(still) - luma) <= _TLRH_LUMA_SLACK, frame
    started = len(tlrh_children)
    assert started >= 1

    await tlsc.clock.advance(6)  # the guards' spacing
    again = await _tlrh_look(tlsc, run.run_id)

    assert again["looked"] is True and again["stills"] == 3, again
    assert len(spy.asked) == 1 and len(tlrh_children) == started  # the cache's, no child
    assert len(tlsc.adapter.sent) == 2 and len(tlsc.adapter.sent[1].images) == 3


async def test_a_teammate_with_the_camera_hidden_never_reads_the_onboarder_s_cached_stills(
    tlsc: _TlscRig, tmp_path: Path, tlrh_binary: Path, tlrh_children: list[Path]
) -> None:
    run = await _tlrh_run(tlsc, tmp_path)
    spy, cache = _tlrh_real(tlsc, tlrh_binary, tmp_path / "spool")
    assert (await _tlrh_look(tlsc, run.run_id))["looked"] is True
    async with tlsc.maker() as db:
        await _hide(db, tlsc.alice_id, run.camera)  # the onboarder's alone
    read, started = len(cache.read), len(tlrh_children)

    value = await _tlrh_look(tlsc, run.run_id, user=tlsc.bob_id)

    assert value["looked"] is False and value["note"] == LOOK_WORDS["no_picture"], value
    assert cache.read[read:] == [] and len(spy.asked) == 1 and len(tlrh_children) == started
    assert len(tlsc.adapter.sent) == 1

    await tlsc.clock.advance(6)
    mine = await _tlrh_look(tlsc, run.run_id)

    assert mine["looked"] is True and mine["stills"] == 3 and len(spy.asked) == 1
    assert {key.viewer_id for key in cache.read} == {tlsc.alice_id}


async def test_a_teammate_who_sees_the_camera_is_decoded_for_never_answered_from_the_cache(
    tlsc: _TlscRig, tmp_path: Path, tlrh_binary: Path, tlrh_children: list[Path]
) -> None:
    run = await _tlrh_run(tlsc, tmp_path)
    spy, _ = _tlrh_real(tlsc, tlrh_binary, tmp_path / "spool")
    assert (await _tlrh_look(tlsc, run.run_id))["looked"] is True

    value = await _tlrh_look(tlsc, run.run_id, user=tlsc.bob_id)

    assert value["looked"] is True and value["stills"] == 3, value
    assert [a.scope.viewer_id for a in spy.asked] == [tlsc.alice_id, tlsc.bob_id]
    assert spy.asked[1].want_us == spy.asked[0].want_us


async def test_create_app_s_scheduler_decodes_through_its_cache_on_the_named_binary(
    tlrh_made: FastAPI, tmp_path: Path, tlrh_binary: Path, tlrh_children: list[Path]
) -> None:
    decoder = tlrh_made.state.bench_looks.decoder
    assert isinstance(decoder, CachedDecoder)
    request = _tlrh_request(_tlrh_fixture_units(), (5, 22, 40))

    async with asyncio.timeout(_TLRH_TIMEOUT_S):
        answer = await decoder.decode(request)
    started = len(tlrh_children)
    async with asyncio.timeout(_TLRH_TIMEOUT_S):
        again = await decoder.decode(request)

    assert isinstance(answer, tuple) and [s.at_us for s in answer] == list(request.want_us)
    assert again == answer and started >= 1 and len(tlrh_children) == started
    assert set(tlrh_children) == {tlrh_binary}
    assert (tmp_path / "spool" / "looks").is_dir()  # the runs' spool, as main.py hands it
