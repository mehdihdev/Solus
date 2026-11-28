"""SOLUSDEV-330 P10-19: while a robot computer records its own devices, the run's recorder skips
their full-rate writing (P10 spec 1.12, 6.B8): a skipped packet is counted in `robot_recorded`,
never a drop or a gap, and still feeds the overview and the sample. `recording_of` finds the run
recording a session in full now, as `video_sink` does."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import test_link_recording as tlr
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.telemetry import IngestedPacket
from solus_api.livebench.robot_link import link_recording as lr
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link.link_offer import LinkChannel
from solus_api.livebench.robot_link.link_record_claims import LinkClaims
from solus_api.livebench.runs import run_recorder as rr
from solus_api.livebench.runs.capture import Capture, RunCaptureManager
from solus_api.livebench.runs.models import RunManifest
from solus_api.livebench.runs.recording_types import RecordingSegment
from solus_api.livebench.runs.recording_writer import SegmentClosed
from solus_api.livebench.runs.run_recorder import RunRecorder
from sqlalchemy.ext.asyncio import AsyncEngine
from test_run_subject import _rs_summary

_TRS_START = datetime(2026, 11, 24, 9, 0, tzinfo=UTC)
_TRS_ROBOT = "/joint_states/arm"
_TRS_LAPTOP = "usb:ARM-0001"
_TRS_LINK, _TRS_OTHER = object(), object()  # two robot links' keys


def _trs_item(at: datetime, device: str, session_id: uuid.UUID | None = None) -> IngestedPacket:
    packet = TelemetryPacket(device_id=device, timestamp=at, values={"q": 1.0}, units={})
    return IngestedPacket(uuid.uuid4(), uuid.uuid4(), packet, None, session_id, None)


class _TrsUploads:
    def __init__(self) -> None:
        self.closed: list[SegmentClosed] = []

    async def __call__(self, closed: SegmentClosed) -> RecordingSegment:
        self.closed.append(closed)
        return RecordingSegment(
            artifact_id=uuid.uuid4(), index=closed.index, from_at=closed.from_at,
            to_at=closed.to_at, message_count=closed.message_count, bytes=closed.bytes,
        )  # fmt: skip


def _trs_recorder(spool: Path, uploads: _TrsUploads) -> RunRecorder:
    return RunRecorder(
        run_id=uuid.uuid4(), project_id=uuid.uuid4(), mode="full", spool_dir=spool,
        upload=uploads, loop=asyncio.get_running_loop(),
    )  # fmt: skip


def _trs_feed(recorder: RunRecorder, count: int) -> None:
    for n in range(count):
        at = _TRS_START + timedelta(milliseconds=10 * n)
        recorder.put(_trs_item(at, _TRS_ROBOT))
        recorder.put(_trs_item(at, _TRS_LAPTOP))


async def test_skipped_devices_are_counted_never_written_never_dropped(tmp_path: Path) -> None:
    recorder = _trs_recorder(tmp_path, _TrsUploads())
    recorder.skip_devices(_TRS_LINK, lambda device_id: device_id == _TRS_ROBOT)

    _trs_feed(recorder, 5)
    recording = await recorder.finish()

    assert recorder.robot_recorded == 5
    assert recording.written == 5  # the laptop's own device only
    assert (recording.dropped, recording.gaps) == (0, [])


async def test_a_cleared_skip_writes_every_device_again(tmp_path: Path) -> None:
    recorder = _trs_recorder(tmp_path, _TrsUploads())
    recorder.skip_devices(_TRS_LINK, lambda device_id: device_id == _TRS_ROBOT)
    _trs_feed(recorder, 2)
    recorder.skip_devices(_TRS_LINK, None)
    _trs_feed(recorder, 3)
    recording = await recorder.finish()

    assert recorder.robot_recorded == 2
    assert recording.written == 2 + 6 and recording.dropped == 0


async def test_a_predicate_that_raises_writes_the_packet(tmp_path: Path) -> None:
    def broken(device_id: str) -> bool:
        raise RuntimeError(device_id)

    recorder = _trs_recorder(tmp_path, _TrsUploads())
    recorder.skip_devices(_TRS_LINK, broken)
    _trs_feed(recorder, 2)
    recording = await recorder.finish()

    assert recorder.robot_recorded == 0
    assert recording.written == 4 and recording.dropped == 0


async def test_a_recorder_with_no_skip_behaves_as_before(tmp_path: Path) -> None:
    recorder = _trs_recorder(tmp_path, _TrsUploads())
    _trs_feed(recorder, 4)
    recording = await recorder.finish()

    assert recorder.robot_recorded == 0
    assert (recording.written, recording.dropped) == (8, 0)


# ── K34 (c): one skip a robot link, and a skip the robot did not keep is a loss ─────────────────

_TRS_ARM, _TRS_GRIPPER = "/arm/joints", "/gripper/state"


def _trs_two_links(recorder: RunRecorder, *, broken_arm: bool = False) -> None:
    def arm(device_id: str) -> bool:
        if broken_arm:
            raise RuntimeError(device_id)
        return device_id == _TRS_ARM

    recorder.skip_devices(_TRS_LINK, arm)
    recorder.skip_devices(_TRS_OTHER, lambda device_id: device_id == _TRS_GRIPPER)


def _trs_put_each(recorder: RunRecorder, *devices: str, at: datetime = _TRS_START) -> None:
    for device in devices:
        recorder.put(_trs_item(at, device))


async def test_a_second_link_s_skip_adds_to_the_first_and_its_clear_leaves_the_first(
    tmp_path: Path,
) -> None:
    recorder = _trs_recorder(tmp_path, _TrsUploads())
    _trs_two_links(recorder)
    _trs_put_each(recorder, _TRS_ARM, _TRS_GRIPPER, _TRS_LAPTOP)
    assert recorder.robot_recorded == 2  # both links' devices: the robots hold them
    recorder.skip_devices(_TRS_OTHER, None)  # the second link fell back, or its run stopped
    _trs_put_each(recorder, _TRS_ARM, _TRS_GRIPPER)
    recording = await recorder.finish()

    assert recorder.robot_recorded == 3  # the first link's skip stands
    assert recording.written == 2 and recording.dropped == 0  # the laptop's, then the gripper


async def test_one_link_s_raising_predicate_never_ends_the_other_link_s_skip(
    tmp_path: Path,
) -> None:
    recorder = _trs_recorder(tmp_path, _TrsUploads())
    _trs_two_links(recorder, broken_arm=True)
    _trs_put_each(recorder, _TRS_ARM, _TRS_GRIPPER)
    recording = await recorder.finish()

    assert recorder.robot_recorded == 1  # the gripper's: its link's own predicate answered
    assert recording.written == 1 and recording.dropped == 0  # the arm's: written, never lost


async def test_packets_skipped_for_a_robot_that_did_not_keep_them_are_a_drop_and_a_gap(
    tmp_path: Path,
) -> None:
    recorder = _trs_recorder(tmp_path, _TrsUploads())
    _trs_two_links(recorder)
    first, last = _TRS_START, _TRS_START + timedelta(seconds=3)
    for at in (first, _TRS_START + timedelta(seconds=1), last):
        _trs_put_each(recorder, _TRS_ARM, _TRS_GRIPPER, at=at)

    assert recorder.lose_skipped(_TRS_LINK) == 3  # its `record` refused: nothing holds them
    recorder.skip_devices(_TRS_LINK, None)
    recording = await recorder.finish()

    assert recorder.robot_recorded == 3  # the other link's, still its robot's
    assert recording.dropped == 3
    assert [(g.from_at, g.to_at, g.count) for g in recording.gaps] == [(first, last, 3)]


async def test_only_what_was_skipped_after_the_robot_last_said_it_records_is_lost(
    tmp_path: Path,
) -> None:
    recorder = _trs_recorder(tmp_path, _TrsUploads())
    _trs_two_links(recorder)
    _trs_put_each(recorder, _TRS_ARM, _TRS_ARM)
    recorder.kept_skipped(_TRS_LINK)  # the robot's counters: still recording
    after = _TRS_START + timedelta(seconds=5)
    _trs_put_each(recorder, _TRS_ARM, at=after)

    assert recorder.lose_skipped(_TRS_LINK) == 1  # then it stopped on a cap
    assert recorder.lose_skipped(_TRS_LINK) == 0  # once
    recording = await recorder.finish()

    assert recorder.robot_recorded == 2 and recording.dropped == 1
    assert [(g.from_at, g.to_at) for g in recording.gaps] == [(after, after)]


async def test_a_robot_that_kept_its_skip_loses_nothing(tmp_path: Path) -> None:
    recorder = _trs_recorder(tmp_path, _TrsUploads())
    _trs_two_links(recorder)
    _trs_put_each(recorder, _TRS_ARM, _TRS_GRIPPER)
    recorder.skip_devices(_TRS_LINK, None)  # the run stopped: the robot holds the rest
    assert recorder.lose_skipped(_TRS_LINK) == 0
    recording = await recorder.finish()

    assert recorder.robot_recorded == 2 and (recording.dropped, recording.gaps) == (0, [])


# ── the same, through a robot link's record poller (`LinkRecording`, the link fakes) ──────────


@pytest.fixture
async def trs_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Any]:
    monkeypatch.setattr(lr, "LRC_POLL_S", 3600.0)  # the test drives every tick
    real = _trs_recorder(tmp_path / "spool", _TrsUploads())
    captures, link = tlr.Captures(tmp_path), tlr.Link(tlr.Recorder())
    captures.link, captures.found = link, (tlr.RUN, real)
    captures.active[tlr.RUN] = SimpleNamespace(user_id=tlr.U)  # the owner's run
    pulls = lr.RobotPulls(cast(Any, None), object(), captures, object(), conversions=None,
                          ttl_seconds=60, filing=tlr.Filing())  # fmt: skip
    yield SimpleNamespace(real=real, captures=captures, link=link, pulls=pulls)
    await pulls.aclose()


def _trs_poller(rig: Any, link: Any) -> Any:
    return rig.pulls.recording_for(link, user_id=tlr.U, project_id=tlr.P, brain_id=tlr.B)


def _trs_placed(device: str, at: datetime) -> IngestedPacket:
    """A packet placed on the session's axis at `at` (its producer's time known)."""
    packet = TelemetryPacket(device_id=device, timestamp=at, values={"q": 1.0}, units={})
    return IngestedPacket(uuid.uuid4(), None, packet, at, None, None)


def _trs_soon(n: int = 0) -> datetime:
    """A time after any robot's start in the test (its `record` answered just now)."""
    return datetime.now(UTC) + timedelta(seconds=60 + n)


def _trs_puts(real: RunRecorder, *devices: str) -> None:
    for n, device in enumerate(devices):
        real.put(_trs_placed(device, _trs_soon(n)))


async def test_what_was_skipped_while_a_refused_record_was_pending_is_a_drop(
    trs_link: Any,
) -> None:
    poller = _trs_poller(trs_link, trs_link.link)
    trs_link.link.ok, trs_link.link.gate = False, asyncio.Event()
    ticking = asyncio.create_task(poller.tick())
    await tlr._tlr_until(lambda: trs_link.link.sent)
    _trs_puts(trs_link.real, "/joint_states", "/joint_states", "/joint_states")
    trs_link.link.gate.set()
    await asyncio.wait_for(ticking, 5)
    await poller.aclose()
    recording = await trs_link.real.finish()
    assert (trs_link.real.robot_recorded, recording.dropped, len(recording.gaps)) == (0, 3, 1)


async def test_after_a_robot_cap_only_what_followed_its_last_counters_is_a_drop(
    trs_link: Any,
) -> None:
    poller, link, real = _trs_poller(trs_link, trs_link.link), trs_link.link, trs_link.real
    await poller.tick()
    _trs_puts(real, "/joint_states", "/joint_states")
    link.recording_state = lt.CounterRec(state="on", run=tlr.RUN, bytes=5, reason=None)
    await poller.tick()  # the robot still records: those two are its
    _trs_puts(real, "/joint_states")
    link.recording_state = lt.CounterRec(state="stopped", run=tlr.RUN, bytes=9, reason="disk")
    await poller.tick()
    _trs_puts(real, "/joint_states")  # written by the laptop from now on
    await poller.aclose()
    recording = await real.finish()
    assert (real.robot_recorded, recording.dropped, recording.written) == (2, 1, 1)


async def test_a_second_robot_link_in_the_run_keeps_its_own_skip(trs_link: Any) -> None:
    first, real = _trs_poller(trs_link, trs_link.link), trs_link.real
    other = tlr.Link(tlr.Recorder(), ok=False)  # its robot refuses `record`
    other._channels = {1: LinkChannel(c=1, payload="ros", topic="/gripper")}
    trs_link.captures.more = (other,)
    second = _trs_poller(trs_link, other)
    await first.tick()
    await second.tick()  # its fall-back ends its own skip only
    _trs_puts(real, "/joint_states", "/gripper")
    await second.aclose()  # and so does its stop
    _trs_puts(real, "/joint_states")
    assert real.robot_recorded == 2
    await first.aclose()
    assert (await real.finish()).dropped == 0


def _trs_capture(recorder: RunRecorder, session_id: uuid.UUID, **fields: Any) -> Capture:
    info = _rs_summary(
        started_at=_TRS_START, session_ids=[str(session_id)], status="running", **fields
    )
    manifest = RunManifest(robot_id=info.robot_id, started_at=info.started_at)
    capture = Capture(uuid.uuid4(), uuid.uuid4(), info, manifest, 0)
    capture.recorder = recorder
    return capture


def _trs_manager(*captures: Capture) -> RunCaptureManager:
    manager = object.__new__(RunCaptureManager)
    manager.active = {capture.info.id: capture for capture in captures}
    return manager


async def test_a_skipped_packet_still_feeds_the_overview_and_the_sample(tmp_path: Path) -> None:
    recorder, session_id = _trs_recorder(tmp_path, _TrsUploads()), uuid.uuid4()
    recorder.skip_devices(_TRS_LINK, lambda device_id: device_id == _TRS_ROBOT)
    capture = _trs_capture(recorder, session_id)
    manager = _trs_manager(capture)

    for n in range(3):
        at = _TRS_START + timedelta(milliseconds=10 * n)
        manager._keep(capture, _trs_item(at, _TRS_ROBOT, session_id))
    recording = await recorder.finish()

    assert {row.device_id for row in capture.overview.rows()} == {_TRS_ROBOT}
    assert {packet.device_id for packet in capture.sample.packets()} == {_TRS_ROBOT}
    assert list(capture.devices) == [_TRS_ROBOT]
    assert recorder.robot_recorded == 3 and recording.written == 0 and recording.dropped == 0


async def test_recording_of_names_the_run_recording_the_session_in_full(tmp_path: Path) -> None:
    recorder, session_id = _trs_recorder(tmp_path, _TrsUploads()), uuid.uuid4()
    capture = _trs_capture(recorder, session_id)
    manager = _trs_manager(capture)

    assert manager.recording_of(session_id) == (capture.info.id, recorder)
    assert manager.recording_of(uuid.uuid4()) is None
    capture.finalizing = True
    assert manager.recording_of(session_id) is None
    capture.finalizing = False
    capture.left.set()
    assert manager.recording_of(session_id) is None
    await recorder.finish()


async def test_recording_of_answers_none_for_a_stopped_or_overview_only_run(
    tmp_path: Path,
) -> None:
    session_id = uuid.uuid4()
    stopped = _trs_capture(_trs_recorder(tmp_path / "a", _TrsUploads()), session_id)
    stopped.info.status = "completed"
    overview = _trs_capture(_trs_recorder(tmp_path / "b", _TrsUploads()), session_id)
    assert overview.recorder is not None
    overview.recorder.mode = "overview_only"
    manager = _trs_manager(stopped, overview)

    assert manager.recording_of(session_id) is None
    for capture in (stopped, overview):
        assert capture.recorder is not None
        await capture.recorder.finish()


# ── review round 3: what the robot did not record is never lost silently (ruling d) ─────────────


async def test_a_skip_from_its_robot_s_start_writes_what_came_before_or_was_never_placed(
    tmp_path: Path,
) -> None:
    recorder, start = _trs_recorder(tmp_path, _TrsUploads()), _TRS_START + timedelta(seconds=10)
    recorder.skip_devices(_TRS_LINK, lambda device_id: device_id == _TRS_ROBOT, start)
    recorder.put(_trs_placed(_TRS_ROBOT, start - timedelta(seconds=1)))  # read before it started
    recorder.put(_trs_item(start + timedelta(seconds=1), _TRS_ROBOT))  # never placed: no compare
    recorder.put(_trs_placed(_TRS_ROBOT, start + timedelta(seconds=1)))  # the robot's
    recording = await recorder.finish()
    assert (recorder.robot_recorded, recording.written, recording.dropped) == (1, 2, 0)


async def test_what_was_skipped_before_the_robot_took_record_is_a_drop(trs_link: Any) -> None:
    poller, link, real = _trs_poller(trs_link, trs_link.link), trs_link.link, trs_link.real
    link.gate = asyncio.Event()
    ticking = asyncio.create_task(poller.tick())
    await tlr._tlr_until(lambda: link.sent)
    _trs_puts(real, "/joint_states", "/joint_states")  # skipped while `record` is on its way
    link.gate.set()
    await asyncio.wait_for(ticking, 5)
    real.put(_trs_placed("/joint_states", datetime.now(UTC) - timedelta(seconds=1)))  # late
    _trs_puts(real, "/joint_states")  # after its start: the robot's
    await poller.aclose()
    recording = await real.finish()
    assert (real.robot_recorded, recording.dropped, recording.written) == (1, 2, 1)
    assert len(recording.gaps) == 1


async def test_a_refusal_learnt_after_the_run_stopped_is_a_drop_in_its_final_state(
    trs_link: Any,
) -> None:
    poller, link, real = _trs_poller(trs_link, trs_link.link), trs_link.link, trs_link.real
    link.ok, link.gate = False, asyncio.Event()
    ticking = asyncio.create_task(poller.tick())
    await tlr._tlr_until(lambda: link.sent)
    _trs_puts(real, "/joint_states", "/joint_states", "/joint_states")
    finishing = asyncio.create_task(real.finish())  # the run's final save, `record` unanswered
    await asyncio.wait({finishing}, timeout=0.5)  # (done at once when it does not wait)
    link.gate.set()  # the robot refuses only now
    recording = await asyncio.wait_for(finishing, 5)
    await asyncio.wait_for(ticking, 5)
    await poller.aclose()
    assert (real.robot_recorded, recording.dropped, len(recording.gaps)) == (0, 3, 1)


async def test_a_record_still_unanswered_past_the_final_save_s_wait_is_a_drop(
    trs_link: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rr, "_RREC_SETTLE_S", 0.05)
    poller, link, real = _trs_poller(trs_link, trs_link.link), trs_link.link, trs_link.real
    link.gate = asyncio.Event()
    ticking = asyncio.create_task(poller.tick())
    await tlr._tlr_until(lambda: link.sent)
    _trs_puts(real, "/joint_states", "/joint_states")
    recording = await asyncio.wait_for(real.finish(), 5)
    link.gate.set()
    await asyncio.wait_for(ticking, 5)
    await poller.aclose()
    assert (real.robot_recorded, recording.dropped, len(recording.gaps)) == (0, 2, 1)


async def test_a_cap_the_robot_reports_at_the_run_s_stop_is_a_drop_and_its_reason(
    trs_link: Any,
) -> None:
    poller, link, real = _trs_poller(trs_link, trs_link.link), trs_link.link, trs_link.real
    await poller.tick()  # `record` taken

    async def capped(run_id: uuid.UUID) -> lt.StreamerRecorded:
        link.sent.append(("record_stop", run_id))
        return lt.StreamerRecorded(
            op="recorded", run=run_id, segments=1, bytes=9, stopped="run_cap"
        )

    link.send_record_stop = capped
    _trs_puts(real, "/joint_states", "/joint_states")  # after its last counters: then the cap
    recording = await asyncio.wait_for(real.finish(), 5)  # the run's final save
    trs_link.captures.found = None
    await poller.tick()  # its stop: the hand-over
    assert (real.robot_recorded, recording.dropped, len(recording.gaps)) == (0, 2, 1)
    assert trs_link.pulls._runs[tlr.RUN].reason == "run_cap"
    assert link.sent.count(("record_stop", tlr.RUN)) == 1
    await poller.aclose()


# ── review round 3: two robot computers in one run, and the library's lines (rulings a, b) ──────

_TRS_BRAIN2 = uuid.UUID(int=8)


def _trs_second(rig: Any, *, topic: str = "/gripper") -> tuple[Any, Any]:
    """A second robot computer's link (its own brain) in the run's session, and its poller."""
    other = tlr.Link(tlr.Recorder())
    other._channels = {1: LinkChannel(c=1, payload="ros", topic=topic)}
    other.transport = SimpleNamespace(link_offset_us=99)
    rig.captures.more = (other,)
    poller = rig.pulls.recording_for(other, user_id=tlr.U, project_id=tlr.P, brain_id=_TRS_BRAIN2)
    return other, poller


async def test_a_second_robot_computer_records_nothing_and_its_devices_stay_on_the_laptop(
    trs_link: Any,
) -> None:
    first, real = _trs_poller(trs_link, trs_link.link), trs_link.real
    other, second = _trs_second(trs_link)
    await first.tick()
    await second.tick()
    _trs_puts(real, "/joint_states", "/gripper")
    assert other.sent == [] and tlr.H264 in other.takers  # its H.264 to the run's sink
    assert real.robot_recorded == 1  # the first computer's only
    trs_link.captures.found = None
    await first.tick()
    await second.tick()
    run = trs_link.pulls._runs[tlr.RUN]
    assert other.sent == [] and (run.target.brain_id, run.target.offset_us) == (tlr.B, 1500)
    await first.aclose()
    await second.aclose()


async def test_a_second_computer_s_stop_never_releases_the_first_s_pending_record(
    trs_link: Any,
) -> None:
    first, link = _trs_poller(trs_link, trs_link.link), trs_link.link
    other, second = _trs_second(trs_link)
    link.gate = asyncio.Event()
    ticking = asyncio.create_task(first.tick())
    await tlr._tlr_until(lambda: link.sent)
    await second.tick()  # the first computer holds the run
    trs_link.captures.found = None
    await second.tick()  # its stop
    assert other.sent == [] and tlr.RUN in trs_link.pulls._runs
    link.gate.set()
    await asyncio.wait_for(ticking, 5)
    assert not trs_link.pulls._runs[tlr.RUN].pending  # the first's copy, taken
    await first.aclose()
    await second.aclose()


async def test_a_link_claims_only_the_library_lines_that_arrived_on_it(trs_link: Any) -> None:
    link, real = trs_link.link, trs_link.real
    link._folds = {"/solus/lib/a": "brain-ref"}  # the link's device table: what arrived on it
    poller = _trs_poller(trs_link, link)
    await poller.tick()
    _trs_puts(real, "/solus/lib/a", "/solus/lib/b")  # `b` came on another computer's link
    assert real.robot_recorded == 1
    assert not LinkClaims(tlr.Link(tlr.Recorder()))("/solus/lib/a")  # no library line on it
    await poller.aclose()


# ── review round 3: shutdown (rulings c) ────────────────────────────────────────────────────────


@pytest.fixture
async def trs_rig(
    engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Any]:
    monkeypatch.setattr(lr, "_LRC_CLOSE_S", 0.05)  # the shutdown's wait, short
    async with tlr.tlr_rig(engine, tmp_path, monkeypatch) as built:
        yield built


async def _trs_forever(*args: Any, **kwargs: Any) -> None:
    await asyncio.Event().wait()


async def test_a_pull_still_filing_past_the_shutdown_wait_ends_left_and_is_written_up(
    trs_rig: Any,
) -> None:
    rig, entered = trs_rig, asyncio.Event()

    async def stuck(*args: Any) -> Any:
        entered.set()
        await _trs_forever()

    rig.filing.file = stuck
    poller = await tlr._tlr_recorded(rig)
    await tlr._tlr_stopped_without_waiting(rig, poller)
    await asyncio.wait_for(entered.wait(), 5)
    await asyncio.wait_for(rig.pulls.aclose(), 5)
    assert rig.filing.states[-1][:2] == ("left", None)
    assert rig.written == [(tlr.P, tlr.RUN)] and rig.pulls._runs == {}
    assert tlr.RUN in rig.filing.forgot and rig.pulls._tasks == set()
    await poller.aclose()


async def test_a_pull_cancelled_before_its_client_was_built_closes_its_control(
    trs_rig: Any,
) -> None:
    rig, entered, closed = trs_rig, asyncio.Event(), list[bool]()
    control = SimpleNamespace(aclose=lambda: _trs_noted(closed))
    rig.pulls._seams = lr.PullSeams(control=lambda *a: _trs_value(control), client=tlr.Client)
    write = rig.filing.write_state

    async def hang(target: Any, robot: Any, *, changed: bool) -> None:
        if robot.state == "pulling":  # the flush between the control's open and its client
            entered.set()
            await _trs_forever()
        await write(target, robot, changed=changed)

    rig.filing.write_state = hang
    poller = await tlr._tlr_recorded(rig)
    rig.captures.found = None
    await poller.tick()
    rig.pulls.after_pull(rig.schedule)(tlr.P, tlr.RUN)
    await asyncio.wait_for(entered.wait(), 5)
    await asyncio.wait_for(rig.pulls.aclose(), 5)
    assert closed == [True] and rig.written == [(tlr.P, tlr.RUN)] and rig.pulls._runs == {}
    assert rig.filing.states[-1][:2] == ("left", None)
    await poller.aclose()


async def _trs_noted(closed: list[bool]) -> None:
    closed.append(True)


async def _trs_value(value: Any) -> Any:
    return value


async def test_a_run_released_while_shutdown_flushes_another_closes_once_without_error(
    trs_link: Any,
) -> None:
    pulls, held, entered, written = trs_link.pulls, asyncio.Event(), asyncio.Event(), list[Any]()
    write = pulls._filing.write_state

    async def slow(target: Any, robot: Any, *, changed: bool) -> None:
        entered.set()
        await held.wait()
        await write(target, robot, changed=changed)

    pulls._filing.write_state = slow
    first, pending = uuid.UUID(int=50), uuid.UUID(int=51)
    pulls.expect(first, tlr.U, tlr.P, tlr.B)
    pulls.recorded(first)  # its robot took `record`; its run not stopped yet
    pulls.expect(pending, tlr.U, tlr.P, tlr.B)  # `record` still on its way
    pulls.after_pull(lambda project_id, run_id: written.append(run_id))(tlr.P, pending)
    closing = asyncio.create_task(pulls.aclose())
    await asyncio.wait_for(entered.wait(), 5)  # the first run's `left`, flushing
    pulls.released(pending)  # the pending `record` is refused meanwhile: written up now
    held.set()
    await asyncio.wait_for(closing, 5)
    assert written == [pending] and pulls._runs == {} and pulls._tasks == set()


# ── review round 4: an id two computers send; a cancel in a final flush, or in a stop ──────────


async def test_an_id_another_computer_also_folds_or_lists_is_written_by_the_laptop(
    trs_link: Any,
) -> None:
    first, link, real = _trs_poller(trs_link, trs_link.link), trs_link.link, trs_link.real
    link._folds = {"/solus/lib/imu": "a", "/solus/lib/own": "a"}
    other, second = _trs_second(trs_link, topic="/joint_states")  # both list the topic
    other._folds = {"/solus/lib/imu": "b"}  # and both send the library id
    await first.tick()
    await second.tick()  # the first computer holds the run: the second records nothing
    _trs_puts(real, "/solus/lib/imu", "/joint_states/arm", "/solus/lib/own")
    assert real.robot_recorded == 1  # only the id no other computer sends
    await first.aclose()
    await second.aclose()
    recording = await real.finish()
    assert (recording.written, recording.dropped) == (2, 0)


async def test_a_pull_cut_in_its_final_flush_still_stores_its_final_state(trs_rig: Any) -> None:
    rig, entered = trs_rig, asyncio.Event()
    write = rig.filing.write_state

    async def hang(target: Any, robot: Any, *, changed: bool) -> None:
        if robot.state == "done" and not entered.is_set():  # the end flush, slow at shutdown
            entered.set()
            await _trs_forever()
        await write(target, robot, changed=changed)

    rig.filing.write_state = hang
    poller = await tlr._tlr_recorded(rig)
    await tlr._tlr_stopped_without_waiting(rig, poller)
    await asyncio.wait_for(entered.wait(), 5)
    await asyncio.wait_for(rig.pulls.aclose(), 5)
    assert rig.filing.states[-1][:2] == ("done", None)
    assert rig.written == [(tlr.P, tlr.RUN)] and rig.pulls._runs == {}
    assert tlr.RUN in rig.filing.forgot and rig.pulls._tasks == set()
    await poller.aclose()


async def test_a_poller_cut_in_its_stop_still_closes_its_sinks_and_hands_over_once(
    trs_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, entered, gate, handed = trs_rig, asyncio.Event(), asyncio.Event(), list[uuid.UUID]()
    poller = await tlr._tlr_recorded(rig)
    rig.link.recording_state = lt.CounterRec(state="stopped", run=tlr.RUN, bytes=5, reason="disk")
    await poller.tick()  # capped: its H.264 to the run's sink
    sent, hand = rig.link.send_record_stop, rig.pulls.handed

    async def held(run_id: uuid.UUID) -> Any:
        entered.set()
        await gate.wait()
        return await sent(run_id)

    def counted(run_id: uuid.UUID, **kw: Any) -> None:
        handed.append(run_id)
        hand(run_id, **kw)

    monkeypatch.setattr(rig.link, "send_record_stop", held)
    monkeypatch.setattr(rig.pulls, "handed", counted)
    poller._task.cancel()
    await asyncio.wait({poller._task})
    rig.captures.found = None
    poller._task = asyncio.create_task(poller.tick())  # the poll's own tick: the run stopped
    await asyncio.wait_for(entered.wait(), 5)  # inside `record_stop`
    closing = asyncio.create_task(poller.aclose())  # the link ends meanwhile
    await tlr._tlr_until(poller._task.done)
    gate.set()
    await asyncio.wait_for(closing, 5)
    assert handed == [tlr.RUN] and rig.captures.sinks[0][1].closed and rig.link.takers == {}
    rig.pulls.after_pull(rig.schedule)(tlr.P, tlr.RUN)
    await asyncio.wait_for(rig.pulls.idle(), 5)
    assert len(rig.spawned) == 1 and rig.written == [(tlr.P, tlr.RUN)] and handed == [tlr.RUN]
