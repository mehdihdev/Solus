"""SOLUSDEV-330 P10-19: a pulled robot segment filed into its finished run (P10 spec 1.12 "The
merge", K14). Segments the robot's own recorder writes go through P6's REAL converter, then the
seam `import_filing` uses to change a saved run: the run gains the converted segments after its
own, its robot devices' overview rows take the copy, `filled_gaps`/`filled_ms` count the merged
spans the copy filled. Nothing is judged; a failed save or a changed file leaves no byte."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import hashlib
import json
import os
import uuid
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from livebench.stream.robot import recorder as robot_recorder
from livebench.stream.robot import ros_reader
from solus_api.graph import findings as graph_findings
from solus_api.graph.codec import encode_json
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.recordings import converter as cv
from solus_api.livebench.robot_link import pull_filing as pf
from solus_api.livebench.robot_link.link_control import LinkEndedError
from solus_api.livebench.robot_link.pull_client import PulledSegment
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import PartEvidence, RunManifest, RunSubject, RunSummary
from solus_api.livebench.runs.run_overview import OverviewBuilder
from solus_api.models import (
    Artifact,
    DataEvent,
    Domain,
    GraphEdge,
    GraphEntity,
    Project,
    Team,
    User,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_import_filing import _TifStore

T0 = datetime(2026, 11, 24, 9, 0, tzinfo=UTC)
ARM, LEG, HID = "/solus/lib/arm", "/solus/lib/leg", "/solus/lib/hid"
BOARD = "/solus/lib/board"  # a run part the robot does not hold (the laptop's serial board)
_TPF_STEP_MS = 20
_TPF_SECONDS = 3
_TPF_TTL = 3600
type Maker = async_sessionmaker[AsyncSession]
type Hole = tuple[float, float]  # seconds from T0 the live run lost, [from, to)


def tpf_packets(device: str, hole: Hole | None = None) -> list[TelemetryPacket]:
    """A device every 20 ms over 3 s from T0, less the packets in `hole`."""
    packets = []
    for n in range(_TPF_SECONDS * 1000 // _TPF_STEP_MS):
        at = n * _TPF_STEP_MS / 1000
        if hole is None or not hole[0] <= at < hole[1]:
            stamp = T0 + timedelta(milliseconds=n * _TPF_STEP_MS)
            packets.append(TelemetryPacket(device_id=device, timestamp=stamp, values={"q": at}))
    return packets


def tpf_segment(path: Path, devices: tuple[str, ...], shift_ms: int = 0) -> PulledSegment:
    """One robot segment, written by the streamer's own recorder: library lines of `devices`,
    stamped `shift_ms` later (another segment of the same devices)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    segment = robot_recorder.RobotMcapSegment(fd, 0.0)
    for device in devices:
        for packet in tpf_packets(device):
            at = packet.timestamp + timedelta(milliseconds=shift_ms)
            ns = int(at.timestamp() * 1_000_000) * 1000
            data = encode_json(packet).encode()
            assert segment.add(robot_recorder.LIB_SCHEMA, device, "json", ns, data)
    segment.close()
    os.close(fd)
    data = path.read_bytes()
    return PulledSegment(
        uuid.uuid4(), path.name, path, len(data), hashlib.sha256(data).hexdigest(), 0
    )


@dataclasses.dataclass
class World:
    maker: Maker
    store: _TifStore
    project_id: uuid.UUID
    recorder_id: uuid.UUID
    run_id: uuid.UUID
    brain_id: uuid.UUID
    spool: Path

    def target(self, offset_us: int = 0) -> pf.PullTarget:
        return pf.PullTarget(
            self.project_id, self.run_id, self.recorder_id, self.brain_id, offset_us
        )

    async def entity(self) -> GraphEntity:
        async with self.maker() as session:
            return await run_store.record(session, self.project_id, self.run_id)

    async def manifest(self) -> RunManifest:
        async with self.maker() as session:
            entity = await run_store.record(session, self.project_id, self.run_id)
            return await run_store.load(session, self.store, entity, self.recorder_id, _TPF_TTL)

    async def recording(self) -> rt.RunRecording:
        return rt.RunRecording.model_validate((await self.entity()).attrs[run_store.RECORDING])


def tpf_overview(holes: Mapping[str, Hole | None]) -> OverviewBuilder:
    builder = OverviewBuilder(T0, now=lambda: T0 + timedelta(hours=1))
    for device, hole in holes.items():
        for packet in tpf_packets(device, hole):
            builder.add(packet)
    return builder


async def tpf_run(
    maker: Maker, store: Any, project_id: uuid.UUID, recorder_id: uuid.UUID,
    parts: list[PartEvidence], holes: Mapping[str, Hole | None], *,
    robot_id: uuid.UUID | None = None,
) -> uuid.UUID:  # fmt: skip
    """A finished live run of a real session: one segment of its own, its live overview."""
    run_id, builder = uuid.uuid4(), tpf_overview(holes)
    part_ids = sorted(part.entity_id for part in parts)
    subject = RunSubject(kind="robot" if robot_id else "parts", root_id=robot_id, part_ids=part_ids)
    info = RunSummary(
        id=run_id, robot_id=robot_id, subject=subject, name="Run", origin="live",
        status="completed", started_at=T0, ended_at=T0 + timedelta(seconds=3),
        session_ids=[uuid.uuid4()],
    )  # fmt: skip
    own = rt.RecordingSegment(
        artifact_id=uuid.uuid4(), index=0, from_at=T0, to_at=T0 + timedelta(seconds=3),
        message_count=10, bytes=100,
    )  # fmt: skip
    manifest = RunManifest(
        robot_id=robot_id, subject=subject, started_at=T0, parts=parts, devices=list(holes),
        overview_bucket_ms=builder.bucket_ms, overview=builder.rows(), segments=[own],
    )  # fmt: skip
    recording = rt.RunRecording(mode="full", segments=[own], bytes=100, written=10)
    async with maker() as session:
        entity = run_store.new_record(project_id, info, recorder_id, real=True)
        session.add(entity)
        await session.flush()
        await run_store.save(
            session, store, entity, info, manifest, recorder_id, final=True, recording=recording
        )
    return run_id


async def tpf_project(db: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
    user = User(
        supabase_user_id=str(uuid.uuid4()), email=f"{uuid.uuid4()}@example.test",
        data_collection_consent=True,
    )  # fmt: skip
    team = Team(name="Pulls")
    db.add_all([user, team])
    await db.flush()
    project = Project(team_id=team.id, name="Pulls", created_by=user.id)
    db.add(project)
    await db.commit()
    return project.id, user.id


async def tpf_entity(db: AsyncSession, project_id: uuid.UUID, kind: str, name: str) -> GraphEntity:
    row = GraphEntity(project_id=project_id, domain=Domain.PROJECT, kind=kind, origin="manual",
                      name=name)  # fmt: skip
    db.add(row)
    await db.flush()
    return row


async def tpf_arm(db: AsyncSession, project_id: uuid.UUID) -> tuple[list[PartEvidence], uuid.UUID]:
    """The robot, and the arm part it holds that the live run resolved `ARM` to; every other
    device stays unresolved. Also a board the robot does not hold (`BOARD`, the laptop's)."""
    robot = await tpf_entity(db, project_id, "physical_robot", "Robot")
    arm = await tpf_entity(db, project_id, "part", "Arm")
    board = await tpf_entity(db, project_id, "part", "Board")
    db.add(
        GraphEdge(
            project_id=project_id, src_id=robot.id, dst_id=arm.id, relation_type="contains",
            domain_pair="project<->project", origin="manual", created_at=T0 - timedelta(days=1),
        )
    )  # fmt: skip
    await db.commit()
    parts = [
        PartEvidence(entity_id=arm.id, name="Arm", device_id=ARM),
        PartEvidence(entity_id=board.id, name="Board", device_id=BOARD),
    ]
    return parts, robot.id


@pytest.fixture
async def world(db: AsyncSession, engine: AsyncEngine, tmp_path: Path) -> World:
    project_id, user_id = await tpf_project(db)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    store = _TifStore(tmp_path / "artifacts")
    holes: dict[str, Hole | None] = {ARM: (1.0, 2.0), LEG: (1.0, 2.0), BOARD: None}
    parts, robot_id = await tpf_arm(db, project_id)
    run_id = await tpf_run(maker, store, project_id, user_id, parts, holes, robot_id=robot_id)
    spool = tmp_path / "spool"
    spool.mkdir(mode=0o700)
    return World(maker, store, project_id, user_id, run_id, uuid.uuid4(), spool)


def tpf_filing(world: World, conversions: Any = None) -> pf.PullFiling:
    return pf.PullFiling(
        world.maker, world.store, conversions or pf.OneConversion(), spool=world.spool,
        ttl_seconds=_TPF_TTL,
    )  # fmt: skip


def tpf_robot(world: World) -> Callable[[int, int], rt.RobotPullOut]:
    def robot_at(gaps: int, ms: int) -> rt.RobotPullOut:
        return rt.RobotPullOut(
            brain_id=world.brain_id, state="filing", bytes_done=1, bytes_total=1,
            segments_done=1, segments_total=1, stopped_reason=None, filled_ms=ms,
            filled_gaps=gaps, updated_at=datetime.now(UTC),
        )  # fmt: skip

    return robot_at


class Confirms:
    """`rec_done`: what the record held when the filer confirmed."""

    def __init__(self, world: World) -> None:
        self.world, self.held = world, list[int]()

    def __call__(self) -> Callable[[], Awaitable[None]]:
        async def confirm() -> None:
            self.held.append(len((await self.world.recording()).segments))

        return confirm


async def tpf_file(world: World, path: Path, devices: tuple[str, ...], **kw: Any) -> Confirms:
    confirms, pulled = Confirms(world), tpf_segment(path, devices)
    pulled = dataclasses.replace(pulled, run_id=world.run_id)
    filing = kw.pop("filing", None) or tpf_filing(world)
    await filing.file(world.target(kw.pop("offset_us", 0)), pulled, confirms(), tpf_robot(world))
    return confirms


# ── the merge ─────────────────────────────────────────────────────────────────────────────────


async def test_a_segment_files_its_converted_rows_after_the_run_s_own(
    world: World, tmp_path: Path
) -> None:
    confirms = await tpf_file(world, tmp_path / "000000.mcap", (ARM, LEG))

    recording, manifest = await world.recording(), await world.manifest()
    assert [s.index for s in recording.segments] == [0, 1]
    assert [s.index for s in manifest.segments] == [0, 1]
    added = recording.segments[1]
    assert recording.bytes == 100 + added.bytes and recording.written == 10 + added.message_count
    assert added.message_count == 2 * len(tpf_packets(ARM))
    assert await world.store.get(str(added.artifact_id))  # the converted bytes are stored
    rows = {(row.device_id, row.signal): row for row in manifest.overview}
    assert rows[(ARM, "q")].count == len(tpf_packets(ARM))  # the copy's count replaces the live
    assert all(v is not None for v in rows[(ARM, "q")].lo)  # the live hole is filled
    robot = recording.robot
    assert robot is not None and robot.state == "filing"
    assert (robot.filled_gaps, robot.filled_ms) == (1, 1000)  # one second on two devices: one gap
    assert confirms.held == [2]  # rec_done only once the record holds the segment


async def test_two_disjoint_lost_spans_are_two_gaps(
    db: AsyncSession, engine: AsyncEngine, tmp_path: Path
) -> None:
    project_id, user_id = await tpf_project(db)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    store = _TifStore(tmp_path / "artifacts")
    parts, robot_id = await tpf_arm(db, project_id)
    run_id = await tpf_run(
        maker, store, project_id, user_id, parts, {ARM: (0.5, 1.0), LEG: (2.0, 2.5)},
        robot_id=robot_id,
    )  # fmt: skip
    (tmp_path / "spool").mkdir()
    world = World(maker, store, project_id, user_id, run_id, uuid.uuid4(), tmp_path / "spool")

    await tpf_file(world, tmp_path / "000000.mcap", (ARM, LEG))

    robot = (await world.recording()).robot
    assert robot is not None and (robot.filled_gaps, robot.filled_ms) == (2, 1000)


def tpf_video_segment(path: Path, topic: str) -> PulledSegment:
    """One robot segment of a camera's H.264 units, packed as the robot's recorder packs them."""
    units = json.loads((Path(__file__).parent / "fixtures/looks/camera_units.json").read_text())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    segment = robot_recorder.RobotMcapSegment(fd, 0.0)
    start_us = int(T0.timestamp() * 1_000_000)
    for n, unit in enumerate(units["units"]):
        at_us = start_us + n * 66_667
        packed = ros_reader.pack_compressed_image(
            at_us, "h264", base64.b64decode(unit["payload_b64"])
        )
        encoding = ros_reader.MESSAGE_ENCODING
        assert segment.add(robot_recorder.VIDEO_SCHEMA, topic, encoding, at_us * 1000, packed)
    segment.close()
    os.close(fd)
    data = path.read_bytes()
    return PulledSegment(
        uuid.uuid4(), path.name, path, len(data), hashlib.sha256(data).hexdigest(), 0
    )


async def test_a_camera_of_the_copy_is_filed_as_a_recording_sensor_row(
    world: World, tmp_path: Path
) -> None:
    pulled = tpf_video_segment(tmp_path / "000000.mcap", "/cam/image/compressed")
    pulled = dataclasses.replace(pulled, run_id=world.run_id)
    confirms = Confirms(world)
    target = world.target(2_000_000)
    await tpf_filing(world).file(target, pulled, confirms(), tpf_robot(world))

    manifest = await world.manifest()
    (row,) = manifest.sensors
    assert row.kind == "camera" and row.segment is not None
    assert row.segment.producer == "recording" and row.segment.frame_count == 45
    assert row.timestamp >= T0 + timedelta(seconds=2)  # moved by the brain's offset
    assert row.segment.from_at >= T0 + timedelta(seconds=2)
    stored = await world.store.get(str(row.artifact_id))  # the sensor bytes are stored
    recording = await world.recording()
    assert stored and recording.sensor_bytes == len(stored)
    assert confirms.held == [1]  # no telemetry segment: the record's own one


def test_the_filled_count_is_stored_as_its_bound_past_it() -> None:
    spaced = range(0, 2 * (rt.ROBOT_FILLED_GAPS + 5), 2)  # one bucket apart: every one a gap
    assert pf.filled_spans(spaced, 100) == (rt.ROBOT_FILLED_GAPS, 100 * (rt.ROBOT_FILLED_GAPS + 5))
    assert pf.filled_spans([3, 4, 5, 9], 50) == (2, 200)
    assert pf.filled_spans([], 100) == (0, 0)


async def test_the_segment_times_move_by_the_brain_s_offset_and_the_bytes_stay_as_recorded(
    world: World, tmp_path: Path
) -> None:
    seen: list[cv.Converted] = []

    async def keep(bag: Path, **kw: Any) -> Any:
        answer = await cv.run_converter(bag, **kw)
        assert isinstance(answer, cv.Converted)
        seen.append(answer)
        return answer

    filing = tpf_filing(world, pf.OneConversion(keep))
    await tpf_file(world, tmp_path / "000000.mcap", (ARM,), filing=filing, offset_us=2_000_000)

    stated = seen[0].result.segments[0]
    added = (await world.recording()).segments[1]
    assert added.from_at == stated.from_at + timedelta(seconds=2)
    assert added.to_at == stated.to_at + timedelta(seconds=2)
    data = await world.store.get(str(added.artifact_id))
    assert hashlib.sha256(data).hexdigest() == seen[0].digests[stated.file]


async def test_a_second_filer_of_the_run_waits_and_appends_after_the_first(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inside, most, real_save = [0], [0], run_store.save

    async def counted(*args: Any, **kw: Any) -> None:
        inside[0] += 1
        most[0] = max(most[0], inside[0])
        try:
            await real_save(*args, **kw)
        finally:
            inside[0] -= 1

    monkeypatch.setattr(run_store, "save", counted)
    filing = tpf_filing(world)
    await asyncio.gather(
        tpf_file(world, tmp_path / "000000.mcap", (ARM,), filing=filing),
        tpf_file(world, tmp_path / "000001.mcap", (LEG,), filing=filing),
    )
    assert [s.index for s in (await world.recording()).segments] == [0, 1, 2]
    assert [s.index for s in (await world.manifest()).segments] == [0, 1, 2]
    assert most[0] == 1


async def test_a_save_that_fails_leaves_no_stored_segment_bytes(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def failing(*args: Any, **kw: Any) -> None:
        raise RuntimeError("save failed")

    before = world.store.left()
    monkeypatch.setattr(run_store, "save", failing)
    with pytest.raises(pf.PullFilingError):
        await tpf_file(world, tmp_path / "000000.mcap", (ARM,))
    assert world.store.left() == before
    assert len((await world.recording()).segments) == 1


async def test_a_file_changed_after_validation_is_refused(world: World, tmp_path: Path) -> None:
    async def tamper(bag: Path, **kw: Any) -> Any:
        answer = await cv.run_converter(bag, **kw)
        assert isinstance(answer, cv.Converted)
        with (answer.out_dir / answer.result.segments[0].file).open("ab") as out:
            out.write(b"\0")
        return answer

    before, confirms = world.store.left(), Confirms(world)
    pulled = dataclasses.replace(tpf_segment(tmp_path / "000000.mcap", (ARM,)), run_id=world.run_id)
    filing = tpf_filing(world, pf.OneConversion(tamper))
    with pytest.raises(pf.PullFilingError) as refused:
        await filing.file(world.target(), pulled, confirms(), tpf_robot(world))
    assert refused.value.word == "converter_failed"
    assert world.store.left() == before and confirms.held == []
    assert len((await world.recording()).segments) == 1


async def test_a_refused_conversion_files_nothing(world: World, tmp_path: Path) -> None:
    path = tmp_path / "000000.mcap"
    path.write_bytes(b"not a recording" * 10)
    data = path.read_bytes()
    pulled = PulledSegment(world.run_id, path.name, path, len(data), "0" * 64, 0)
    before, confirms = world.store.left(), Confirms(world)
    with pytest.raises(pf.PullFilingError):
        await tpf_filing(world).file(world.target(), pulled, confirms(), tpf_robot(world))
    assert world.store.left() == before and confirms.held == []


# ── one filing a segment, decided by what the run holds (K34 a) ──────────────────────────────
async def _tpf_lost() -> None:
    """`rec_done` never answered: the pull was cancelled, or the link dropped, after the COMMIT."""
    raise LinkEndedError("closed")


async def test_a_segment_filed_before_its_rec_done_is_never_filed_a_second_time(
    world: World, tmp_path: Path
) -> None:
    pulled = tpf_segment(tmp_path / "000000.mcap", (ARM, LEG))
    pulled = dataclasses.replace(pulled, run_id=world.run_id)
    with pytest.raises(LinkEndedError):
        await tpf_filing(world).file(world.target(), pulled, _tpf_lost, tpf_robot(world))
    first, held, stored = await world.recording(), await world.manifest(), world.store.left()
    assert len(first.segments) == 2 and first.robot is not None

    confirms = Confirms(world)  # the person's later Pull: a new filer, at a new offset
    target = world.target(1_000_000)
    robot = await tpf_filing(world).file(target, pulled, confirms(), tpf_robot(world))

    again, manifest = await world.recording(), await world.manifest()
    assert again.segments == first.segments
    assert (again.bytes, again.written) == (first.bytes, first.written)
    assert (manifest.segments, manifest.overview) == (held.segments, held.overview)
    assert world.store.left() == stored  # nothing stored again, the filed bytes kept
    assert confirms.held == [2]  # `rec_done` still sent: the robot removes its copy
    assert (robot.filled_gaps, robot.filled_ms) == (0, 0)  # this pull filed nothing new


def tpf_resumed(world: World, base: rt.RobotPullOut) -> Callable[[int, int], rt.RobotPullOut]:
    """`LinkRecording._file`'s `robot_at`: what this pull filed plus the stored copy's counts."""

    def robot_at(gaps: int, ms: int) -> rt.RobotPullOut:
        return tpf_robot(world)(gaps + base.filled_gaps, ms + base.filled_ms)

    return robot_at


async def test_a_resumed_pull_meeting_a_held_segment_counts_its_fill_once(
    world: World, tmp_path: Path
) -> None:
    pulled = dataclasses.replace(tpf_segment(tmp_path / "0.mcap", (ARM, LEG)), run_id=world.run_id)
    with pytest.raises(LinkEndedError):
        await tpf_filing(world).file(world.target(), pulled, _tpf_lost, tpf_robot(world))
    base = (await world.recording()).robot
    assert base is not None and (base.filled_gaps, base.filled_ms) == (1, 1000)

    filing, robot_at = tpf_filing(world), tpf_resumed(world, base)  # the person's Pull
    robot = await filing.file(world.target(), pulled, Confirms(world)(), robot_at)

    assert (robot.filled_gaps, robot.filled_ms) == (1, 1000)


async def test_a_resumed_pull_adds_only_what_it_files_after_a_held_segment(
    db: AsyncSession, engine: AsyncEngine, tmp_path: Path
) -> None:
    project_id, user_id = await tpf_project(db)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    store = _TifStore(tmp_path / "artifacts")
    parts, robot_id = await tpf_arm(db, project_id)
    holes: dict[str, Hole | None] = {ARM: (0.5, 1.0), LEG: (2.0, 2.5)}
    run_id = await tpf_run(maker, store, project_id, user_id, parts, holes, robot_id=robot_id)
    (tmp_path / "spool").mkdir()
    world = World(maker, store, project_id, user_id, run_id, uuid.uuid4(), tmp_path / "spool")
    arm = dataclasses.replace(tpf_segment(tmp_path / "0.mcap", (ARM,)), run_id=run_id)
    leg = dataclasses.replace(tpf_segment(tmp_path / "1.mcap", (LEG,)), run_id=run_id)
    with pytest.raises(LinkEndedError):
        await tpf_filing(world).file(world.target(), arm, _tpf_lost, tpf_robot(world))
    base = (await world.recording()).robot
    assert base is not None and (base.filled_gaps, base.filled_ms) == (1, 500)

    filing, robot_at = tpf_filing(world), tpf_resumed(world, base)
    held = await filing.file(world.target(), arm, Confirms(world)(), robot_at)
    robot = await filing.file(world.target(), leg, Confirms(world)(), robot_at)

    assert (held.filled_gaps, held.filled_ms) == (1, 500)
    assert (robot.filled_gaps, robot.filled_ms) == (2, 1000)


@pytest.mark.parametrize("pulls", ["one", "resumed", "removed"])
async def test_a_row_s_count_is_every_filed_segment_s_whatever_the_pulls(
    world: World, tmp_path: Path, pulls: str
) -> None:
    """The copy's count replaces the live one once, then adds: in one pull, in a resumed one (a
    new filer, as after a restart) and when the robot removed what the cut pull filed."""
    first, second = (
        dataclasses.replace(tpf_segment(tmp_path / f"{n}.mcap", (ARM,), n), run_id=world.run_id)
        for n in (0, 1)
    )  # fmt: skip
    filing = tpf_filing(world)
    if pulls == "one":
        await filing.file(world.target(), first, Confirms(world)(), tpf_robot(world))
    else:
        with pytest.raises(LinkEndedError):
            await filing.file(world.target(), first, _tpf_lost, tpf_robot(world))
        filing = tpf_filing(world)
    if pulls == "resumed":  # the robot still holds the cut pull's segment: held, skipped
        await filing.file(world.target(), first, Confirms(world)(), tpf_robot(world))
    await filing.file(world.target(), second, Confirms(world)(), tpf_robot(world))

    rows = {(row.device_id, row.signal): row.count for row in (await world.manifest()).overview}
    assert rows[(ARM, "q")] == 2 * len(tpf_packets(ARM))


async def test_a_camera_segment_filed_before_its_rec_done_is_never_filed_a_second_time(
    world: World, tmp_path: Path
) -> None:
    pulled = tpf_video_segment(tmp_path / "000000.mcap", "/cam/image/compressed")
    pulled = dataclasses.replace(pulled, run_id=world.run_id)
    with pytest.raises(LinkEndedError):
        await tpf_filing(world).file(world.target(), pulled, _tpf_lost, tpf_robot(world))
    first, sensors = await world.recording(), (await world.manifest()).sensors
    stored = world.store.left()

    await tpf_filing(world).file(world.target(), pulled, Confirms(world)(), tpf_robot(world))

    assert len(sensors) == 1 and (await world.manifest()).sensors == sensors
    assert (await world.recording()).sensor_bytes == first.sensor_bytes
    assert world.store.left() == stored


async def test_a_library_id_the_link_did_not_own_leaves_the_overview_untouched(
    world: World, tmp_path: Path
) -> None:
    """Review round 5: the holding computer's link was refused `LEG` (another computer of the
    session owns it) and `HID`: the copy's rows of both are not filed into the overview (the
    live row keeps its count and its hole, no row is added, neither is marked); `ARM` is."""
    live = {(row.device_id, row.signal): row for row in (await world.manifest()).overview}
    pulled = tpf_segment(tmp_path / "000000.mcap", (ARM, LEG, HID))
    pulled = dataclasses.replace(pulled, run_id=world.run_id)
    target = dataclasses.replace(world.target(), foreign=frozenset({LEG, HID}))

    await tpf_filing(world).file(target, pulled, Confirms(world)(), tpf_robot(world))

    rows = {(row.device_id, row.signal): row for row in (await world.manifest()).overview}
    assert rows[(LEG, "q")] == live[(LEG, "q")] and (HID, "q") not in rows
    assert rows[(ARM, "q")].count == len(tpf_packets(ARM))
    marks = (await world.recording()).robot_rows or []
    assert pf._pf_mark((ARM, "q")) in marks and pf._pf_mark((LEG, "q")) not in marks


async def test_a_copy_the_run_came_to_hold_meanwhile_is_not_merged_again(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The commit decides under the project's lock, after a look before storing missed it."""
    pulled = tpf_segment(tmp_path / "000000.mcap", (ARM,))
    pulled = dataclasses.replace(pulled, run_id=world.run_id)
    await tpf_filing(world).file(world.target(), pulled, Confirms(world)(), tpf_robot(world))
    first = await world.recording()

    async def missed(*_args: Any) -> bool:
        return False

    monkeypatch.setattr(pf.PullFiling, "_holds", missed, raising=False)
    confirms = Confirms(world)
    await tpf_filing(world).file(world.target(), pulled, confirms(), tpf_robot(world))

    again = await world.recording()
    assert again.segments == first.segments and again.bytes == first.bytes
    assert await world.store.get(str(first.segments[1].artifact_id))  # the run's bytes stay
    assert confirms.held == [2]


# ── only the robot's own devices (K34 b; K28's allow-list) ────────────────────────────────────
async def _tpf_rows(world: World) -> int:
    async with world.maker() as session:
        of_project = select(func.count()).where(Artifact.project_id == world.project_id)
        return int(await session.scalar(of_project) or 0)


@pytest.mark.parametrize("camera", [False, True])
async def test_a_copy_naming_a_part_its_robot_does_not_hold_is_refused_and_files_nothing(
    world: World, tmp_path: Path, camera: bool
) -> None:
    path, asked = tmp_path / "000000.mcap", list[int]()
    pulled = tpf_video_segment(path, BOARD) if camera else tpf_segment(path, (ARM, BOARD))
    pulled = dataclasses.replace(pulled, run_id=world.run_id)
    held, before, rows = await world.manifest(), world.store.left(), await _tpf_rows(world)
    confirms, robot = Confirms(world), tpf_robot(world)

    def robot_at(gaps: int, ms: int) -> rt.RobotPullOut:
        asked.append(gaps)
        return robot(gaps, ms)

    with pytest.raises(pf.PullFilingError) as refused:
        await tpf_filing(world).file(world.target(), pulled, confirms(), robot_at)

    assert refused.value.check == "foreign_device"
    assert refused.value.word == "converter_failed"
    manifest = await world.manifest()
    assert (manifest.segments, manifest.devices) == (held.segments, held.devices)
    assert (manifest.overview, manifest.sensors) == (held.overview, held.sensors)
    assert world.store.left() == before and await _tpf_rows(world) == rows
    assert confirms.held == [] and asked == []


async def tpf_rehome(world: World, *, delete: bool, at: datetime | None = None) -> None:
    """After the run: ARM is deleted, or moved onto another robot; or (`at`) a part the robot
    did not hold while the run ran (BOARD) is moved onto it at `at`."""
    now = datetime.now(UTC)
    async with world.maker() as session:
        mine = GraphEntity.project_id == world.project_id
        arm = await session.scalar(select(GraphEntity).where(mine, GraphEntity.name == "Arm"))
        board = await session.scalar(select(GraphEntity).where(mine, GraphEntity.name == "Board"))
        assert arm is not None and board is not None
        edge = await session.scalar(select(GraphEdge).where(GraphEdge.dst_id == arm.id))
        assert edge is not None
        if at is not None:
            session.add(GraphEdge(
                project_id=world.project_id, src_id=edge.src_id, dst_id=board.id,
                relation_type="contains", domain_pair="project<->project", origin="manual",
                created_at=at,
            ))  # fmt: skip
        elif delete:
            arm.deleted_at = edge.deleted_at = now
        else:
            other = await tpf_entity(session, world.project_id, "physical_robot", "Other")
            edge.deleted_at = now
            session.add(GraphEdge(
                project_id=world.project_id, src_id=other.id, dst_id=arm.id,
                relation_type="contains", domain_pair="project<->project", origin="manual",
            ))  # fmt: skip
        await session.commit()


@pytest.mark.parametrize("delete", [True, False])
async def test_a_part_deleted_or_moved_since_the_run_never_refuses_its_robot_s_copy(
    world: World, tmp_path: Path, delete: bool
) -> None:
    """K34(b), ruled: judged against the parts the run's robot held while it ran."""
    await tpf_rehome(world, delete=delete)

    confirms = await tpf_file(world, tmp_path / "000000.mcap", (ARM, LEG))

    manifest = await world.manifest()
    assert [s.index for s in manifest.segments] == [0, 1] and ARM in manifest.devices
    assert confirms.held == [2]


async def test_a_part_its_robot_came_to_hold_after_the_run_is_still_refused(
    world: World, tmp_path: Path
) -> None:
    await tpf_rehome(world, delete=False, at=T0 + timedelta(hours=1))

    with pytest.raises(pf.PullFilingError) as refused:
        await tpf_file(world, tmp_path / "000000.mcap", (ARM, BOARD))

    assert refused.value.check == "foreign_device"


async def test_a_copy_of_a_part_of_a_run_without_a_robot_is_refused(
    db: AsyncSession, engine: AsyncEngine, tmp_path: Path
) -> None:
    """No robot named: no part is the robot's own, so the allow-list fails closed."""
    project_id, user_id = await tpf_project(db)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    store = _TifStore(tmp_path / "artifacts")
    parts, _robot = await tpf_arm(db, project_id)
    run_id = await tpf_run(maker, store, project_id, user_id, parts, {ARM: None})
    (tmp_path / "spool").mkdir()
    world = World(maker, store, project_id, user_id, run_id, uuid.uuid4(), tmp_path / "spool")
    with pytest.raises(pf.PullFilingError) as refused:
        await tpf_file(world, tmp_path / "000000.mcap", (ARM,))
    assert refused.value.check == "foreign_device"
    await tpf_file(world, tmp_path / "000001.mcap", (LEG,))  # an unresolved device files
    assert [s.index for s in (await world.recording()).segments] == [0, 1]


async def test_live_findings_stay_as_raised_and_nothing_is_judged(
    world: World, tmp_path: Path, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    finding = GraphEntity(
        project_id=world.project_id, domain=Domain.PROJECT, kind="finding", origin="system",
        name="live finding",
    )  # fmt: skip
    db.add(finding)
    await db.commit()

    async def judged(*args: Any, **kw: Any) -> None:
        raise AssertionError("a pulled recording is never judged")

    monkeypatch.setattr(graph_findings, "raise_finding", judged)
    of_project = select(GraphEntity.id).where(
        GraphEntity.project_id == world.project_id, GraphEntity.kind == "finding"
    )
    before = set(await db.scalars(of_project))
    held = (await world.manifest()).findings

    await tpf_file(world, tmp_path / "000000.mcap", (ARM,))

    assert set(await db.scalars(of_project)) == before == {finding.id}
    assert (await world.manifest()).findings == held


async def test_one_conversion_a_process_a_pull_waits_behind_an_import() -> None:
    order: list[str] = []
    entered, release = asyncio.Event(), asyncio.Event()

    async def convert(bag: Path, **kw: Any) -> Any:
        order.append(f"start {bag.name}")
        if bag.name == "import":
            entered.set()
            await release.wait()
        order.append(f"end {bag.name}")
        return cv.ImportFailure("converter_failed")

    one = pf.OneConversion(convert)
    args: dict[str, Any] = {"run_id": uuid.uuid4(), "format": "mcap"}
    importing = asyncio.create_task(one(Path("import"), work=Path("w1"), out=Path("o1"), **args))
    await asyncio.wait_for(entered.wait(), 5)
    pulling = asyncio.create_task(one(Path("pull"), work=Path("w2"), out=Path("o2"), **args))
    await asyncio.sleep(0)
    assert order == ["start import"]
    release.set()
    await asyncio.wait_for(asyncio.gather(importing, pulling), 5)
    assert order == ["start import", "end import", "start pull", "end pull"]


# ── the pull's state on the record ─────────────────────────────────────────────────────────────


async def test_a_state_change_is_written_and_its_event_emitted_progress_only_written(
    world: World, db: AsyncSession
) -> None:
    filing = tpf_filing(world)
    robot = tpf_robot(world)(0, 0).model_copy(update={"state": "pulling"})
    await filing.write_state(world.target(), robot, changed=True)
    await filing.write_state(
        world.target(), robot.model_copy(update={"bytes_done": 7}), changed=False
    )

    recording = await world.recording()
    assert recording.robot is not None and recording.robot.bytes_done == 7
    assert [s.index for s in recording.segments] == [0]  # the rest of the recording is kept
    events = list(
        await db.scalars(
            select(DataEvent).where(
                DataEvent.event_type == "bench.robot_recording_pull",
                DataEvent.project_id == world.project_id,
            )
        )
    )
    assert len(events) == 1
    assert events[0].payload == {
        "run_id": str(world.run_id), "brain_id": str(world.brain_id), "state": "pulling",
        "bytes_done": 1, "bytes_total": 1, "stopped_reason": None,
    }  # fmt: skip


async def test_a_state_for_a_run_that_is_gone_is_logged_never_raised(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    of_project = select(func.count()).where(GraphEntity.project_id == world.project_id)
    async with world.maker() as session:
        before = await session.scalar(of_project)
    gone = dataclasses.replace(world.target(), run_id=uuid.uuid4())
    await tpf_filing(world).write_state(gone, tpf_robot(world)(0, 0), changed=True)
    async with world.maker() as session:
        assert await session.scalar(of_project) == before
    said = [r.getMessage() for r in caplog.records if r.name == pf.__name__]
    assert said == [f"robot pull state not written: run={gone.run_id} state=filing error=APIError"]
