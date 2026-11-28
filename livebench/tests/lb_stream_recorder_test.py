"""The robot's own recording: the stdlib MCAP writer, its segments and its caps (P10-06; 1.12).

A run written by the recorder (raw ROS messages from the reader's tap, H.264 units teed from the
link as packed video messages, telemetry-library lines) is read back whole by the `mcap` library
(CRCs checked) and by P6's `bounded_mcap`, the reader the laptop's converter uses. Segments are
cut at 60 s and before a message would pass the segment size (patched to 64 KiB here); a writer
abandoned mid-segment leaves its closed segments readable and its run incomplete; the run cap,
the total cap and the free-disk floor each refuse `record` and stop a running recording at its
next segment. Files are 0600 in 0700 folders, created exclusively, never through a symlink.
"""

from __future__ import annotations

import json
import os
import stat
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from lb_stream_law_test import ROBOT_DIR, _law_violations
from lb_stream_streamer_test import _StLaptop
from livebench.stream.robot import recorder, recordings, ros_reader
from mcap.reader import make_reader
from mcap.stream_reader import StreamReader
from solus_api.livebench.recordings.bounded_mcap import BoundedMcap
from solus_api.livebench.robot_link.link_types import (
    CounterRec,
    StreamerRecList,
    StreamerRecorded,
    StreamerRecording,
)

RUN = "6f1c3c1e-0d6a-4b8e-9a51-1f00c0ffee01"
OTHER = "6f1c3c1e-0d6a-4b8e-9a51-1f00c0ffee02"
THIRD = "00000000-0000-4000-8000-00000000000a"
LINK_HEX = "5011d0c0ffee0042"
FLOAT, TEXT = "std_msgs/msg/Float64", "std_msgs/msg/String"
DEFS = {"op": "defs", "defs": [
    {"type": FLOAT, "text": "float64 data\n"}, {"type": TEXT, "text": "string data\n"},
]}  # fmt: skip
OPEN: dict[str, Any] = {
    "op": "open", "link_id": LINK_HEX, "laptop_salt": "0" * 64, "carrier": "ssh",
    "want": [
        {"c": 1, "topic": "/joint", "type": FLOAT, "kind": "numbers", "rate_hz": 10},
        {"c": 4, "topic": "/note", "type": TEXT, "kind": "numbers", "rate_hz": 10},
    ],
    "cams": [{"c": 2, "dev": "/dev/video0", "width": 640, "height": 480, "fps": 30}],
    "images": [{"c": 5, "topic": "/cam/image", "width": 640, "height": 480, "fps": 30}],
    "can": [], "lib": {"c": 3, "port": 9000},
}  # fmt: skip
UNIT_KEY = b"\x00\x00\x00\x01\x09\xf0\x00\x00\x00\x01\x67\x42\x00\x1f" + b"\x65" * 40
UNIT_DELTA = b"\x00\x00\x00\x01\x09\x30\x00\x00\x00\x01\x41" + b"\x9a" * 30
STILL = b"\xff\xd8\xff\xe0" + b"\x00" * 20 + b"\xff\xd9"
LIB_LINE = b'{"device_id":"/solus/lib/arm","timestamp":1.0,"values":{"v":1.5}}\n'
BIG_FREE = 64 * 1024 * 1024 * 1024


def _rct_valid(model: Any, obj: Any) -> Any:
    """`obj` as the laptop reads it: its JSON through the strict model."""
    return model.model_validate_json(json.dumps(obj))


def _rct_float(value: float) -> bytes:
    return b"\x00\x01\x00\x00" + struct.pack("<d", value)


def _rct_text(size: int) -> bytes:
    return b"\x00\x01\x00\x00" + struct.pack("<I", size + 1) + b"x" * size + b"\x00"


class _RctLink:
    """The link as the parts see it: `send_unit` and its drops."""

    def __init__(self) -> None:
        self.units: list[tuple[int, int, int, bytes, int]] = []
        self.drops = {"queue": 0, "budget": 0, "reader": 0}

    def send_unit(
        self, channel: int, seq: int, producer_us: int, unit: bytes, flags: int = 0
    ) -> bool:
        self.units.append((channel, seq, producer_us, unit, flags))
        return True


class _RctSources:
    """The sources part's seam the recorder uses: the reader's message taps."""

    ops: frozenset[str] = frozenset()

    def __init__(self) -> None:
        self.taps: list[Any] = []
        self.image_sinks: dict[int, Any] = {}


class _RctClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _RctRig:
    """One recorder part on a scratch `HOME`, with fake sources, encoder choice and link."""

    def __init__(self, home: Path, word: str = "x264") -> None:
        self.home, self.link, self.sources = home, _RctLink(), _RctSources()
        self.encoders = SimpleNamespace(choice=SimpleNamespace(word=word), ops=frozenset())
        self.host = SimpleNamespace(home=str(home), parts=[self.sources, self.encoders])
        self.part = recorder.stream_part(self.host)
        self.host.parts.append(self.part)
        self.clock = _RctClock()
        self.part.clock = self.clock
        self.us = 1_700_000_000_000_000

    def open(self) -> None:
        self.part.heard(DEFS)
        got = self.part.opened(OPEN, self.link, str(self.home / "rundir"))
        assert got == {"video": [], "taken": [], "refused": []}

    def ask(self, op: str, run: str = RUN) -> dict[str, Any]:
        return dict(self.part.answer({"op": op, "run": run}))

    def message(self, topic: str = "/joint", type_: str = FLOAT, raw: bytes | None = None) -> None:
        self.us += 1000
        for tap in self.sources.taps:
            tap(topic, type_, self.us, _rct_float(1.5) if raw is None else raw)

    def unit(self, c: int, unit: bytes, flags: int = 0) -> None:
        self.us += 1000
        self.link.send_unit(c, 0, self.us, unit, flags)

    def run_dir(self, run: str = RUN) -> Path:
        return self.home / ".solus" / "recordings" / run

    def listed(self, run: str = RUN) -> dict[str, Any]:
        return dict(recordings.stream_part(self.host).answer({"op": "rec_list", "run": run}))


def _rct_segments(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.name.endswith(".mcap"))


def _rct_bounded(path: Path) -> list[tuple[str, bytes]]:
    bag = BoundedMcap(path)
    assert bag.profile == "ros2"
    return [(bag.channels[m.channel_id].topic, m.data) for m in bag.messages()]


def _rct_used(home: Path) -> int:
    root = home / ".solus" / "recordings"
    return sum(p.lstat().st_size for p in root.rglob("*") if p.is_file())


def _rct_crash(folder: Path) -> None:
    """A writer killed mid-segment: every descriptor this process holds inside `folder` closes
    with nothing finished (no footer, no rename, no orderly unlock)."""
    for name in os.listdir("/proc/self/fd"):
        try:
            target = os.readlink(f"/proc/self/fd/{name}")
        except OSError:
            continue
        if target.startswith(str(folder)):
            os.close(int(name))


@pytest.fixture
def rc_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / ".solus" / "stream").mkdir(parents=True, mode=0o700)
    os.chmod(home / ".solus", 0o700)
    monkeypatch.setenv("HOME", str(home))
    free = SimpleNamespace(f_bavail=BIG_FREE // 4096, f_frsize=4096)
    monkeypatch.setattr(os, "statvfs", lambda _path: free)
    return home


@pytest.fixture
def rc_rig(rc_home: Path) -> _RctRig:
    made = _RctRig(rc_home)
    made.open()
    return made


@pytest.fixture
def rc_small(monkeypatch: pytest.MonkeyPatch) -> int:
    size = 64 * 1024
    monkeypatch.setattr(recorder, "ROBOT_SEGMENT_BYTES", size)
    monkeypatch.setattr(recorder, "ROBOT_SEGMENT_MAX", size)
    return size


# --- a run read back --------------------------------------------------------------------------


def test_a_run_reads_back_whole_in_the_mcap_library_and_in_p6s_bounded_reader(
    rc_rig: _RctRig,
) -> None:
    assert _rct_valid(StreamerRecording, rc_rig.ask("record")).ok
    rc_rig.message(raw=_rct_float(0.5))
    first_us = rc_rig.us
    rc_rig.unit(2, UNIT_KEY, 1)
    video_us = rc_rig.us
    rc_rig.unit(2, STILL)  # a still shares the camera's channel: never recorded
    rc_rig.message(raw=_rct_float(1.5))
    rc_rig.unit(5, UNIT_DELTA)
    rc_rig.unit(3, LIB_LINE)
    rc_rig.message("/note", TEXT, _rct_text(20))
    rc_rig.unit(1, b"decimated")  # a numbers unit on the link: the tap already recorded it
    done = _rct_valid(StreamerRecorded, rc_rig.ask("record_stop"))
    assert (done.segments, done.stopped) == (1, None)
    path = rc_rig.run_dir() / "000000.mcap"
    assert done.bytes == path.stat().st_size
    got = _rct_bounded(path)
    assert [topic for topic, _ in got] == [
        "/joint", "/dev/video0", "/joint", "/cam/image", "/solus/lib/arm", "/note",
    ]  # fmt: skip
    assert got[0][1] == _rct_float(0.5) and got[5][1] == _rct_text(20)
    assert got[1][1] == ros_reader.pack_compressed_image(video_us, "h264", UNIT_KEY)
    assert got[4][1] == LIB_LINE.rstrip(b"\n")
    bag = BoundedMcap(path)
    named = {c.topic: bag.schemas[c.schema_id] for c in bag.channels.values()}
    assert named["/joint"].name == FLOAT and named["/joint"].data == b"float64 data\n"
    assert named["/joint"].encoding == ros_reader.SCHEMA_ENCODING
    assert named["/dev/video0"].name == ros_reader.VIDEO_SCHEMA_NAME
    assert named["/dev/video0"].data == ros_reader.VIDEO_SCHEMA_TEXT.encode()
    lib = named["/solus/lib/arm"]
    assert (lib.name, lib.encoding, lib.data) == ("solus.TelemetryPacket", "jsonschema", b"{}")
    encodings = {c.topic: c.message_encoding for c in bag.channels.values()}
    assert encodings["/joint"] == ros_reader.MESSAGE_ENCODING
    assert encodings["/solus/lib/arm"] == "json"
    with path.open("rb") as f:
        library = [(ch.topic, m.data, m.log_time) for _, ch, m in make_reader(f).iter_messages()]
    assert [(t, d) for t, d, _ in library] == got
    assert library[0][2] == first_us * 1000
    with path.open("rb") as f:  # every CRC the writer wrote is checked
        records = list(StreamReader(f, validate_crcs=True).records)
    assert type(records[-1]).__name__ == "Footer" and getattr(records[-1], "summary_crc", 0) != 0


def test_meta_json_comes_first_and_files_and_folders_are_private(rc_rig: _RctRig) -> None:
    rc_rig.ask("record")
    folder = rc_rig.run_dir()
    assert sorted(p.name for p in folder.iterdir() if not p.name.startswith(".")) == ["meta.json"]
    meta = json.loads((folder / "meta.json").read_text())
    assert meta == {"v": 1, "run": RUN, "started_us": meta["started_us"], "link_id": LINK_HEX}
    assert type(meta["started_us"]) is int and meta["started_us"] > 0
    rc_rig.message()
    rc_rig.ask("record_stop")
    for path in [folder.parent, folder]:
        assert stat.S_IMODE(path.lstat().st_mode) == 0o700
    for path in folder.iterdir():
        assert stat.S_ISREG(path.lstat().st_mode) and stat.S_IMODE(path.lstat().st_mode) == 0o600


def test_nothing_is_recorded_before_record_or_after_record_stop(rc_rig: _RctRig) -> None:
    rc_rig.message()
    rc_rig.unit(2, UNIT_KEY, 1)
    assert not rc_rig.run_dir().exists()
    rc_rig.ask("record")
    rc_rig.message()
    rc_rig.ask("record_stop")
    rc_rig.message()
    rc_rig.unit(3, LIB_LINE)
    assert len(_rct_bounded(rc_rig.run_dir() / "000000.mcap")) == 1
    off = {"state": "off", "run": None, "bytes": 0, "reason": None}
    assert rc_rig.part.counters() == {"rec": off}


def test_vp8_video_is_not_recorded(rc_home: Path) -> None:
    made = _RctRig(rc_home, "vp8")
    made.open()
    made.ask("record")
    made.unit(2, b"\x10\x02\x00\x9d\x01\x2a" + b"\x00" * 20, 1)
    made.message()
    made.ask("record_stop")
    assert [t for t, _ in _rct_bounded(made.run_dir() / "000000.mcap")] == ["/joint"]


# --- segments ---------------------------------------------------------------------------------


def test_a_segment_is_cut_at_sixty_seconds(rc_rig: _RctRig) -> None:
    rc_rig.ask("record")
    rc_rig.message()
    rc_rig.clock.now += recorder.SEGMENT_SECONDS - 1
    rc_rig.part.counters()
    assert _rct_segments(rc_rig.run_dir()) == []
    rc_rig.clock.now += 1
    rc_rig.part.counters()  # the once-a-second tick closes a segment that is 60 s old
    assert _rct_segments(rc_rig.run_dir()) == ["000000.mcap"]
    rc_rig.message()
    rc_rig.clock.now += recorder.SEGMENT_SECONDS
    rc_rig.message()  # a message finds its segment 60 s old: it goes to the next one
    rc_rig.ask("record_stop")
    names = _rct_segments(rc_rig.run_dir())
    assert names == ["000000.mcap", "000001.mcap", "000002.mcap"]
    assert [len(_rct_bounded(rc_rig.run_dir() / n)) for n in names] == [1, 1, 1]


def test_a_segment_is_cut_before_a_message_would_pass_the_patched_size(
    rc_rig: _RctRig, rc_small: int
) -> None:
    rc_rig.ask("record")
    for _ in range(20):
        rc_rig.message("/note", TEXT, _rct_text(10 * 1024))
    rc_rig.ask("record_stop")
    names = _rct_segments(rc_rig.run_dir())
    assert len(names) >= 3
    sizes = [(rc_rig.run_dir() / n).stat().st_size for n in names]
    assert all(size <= rc_small for size in sizes)
    assert sum(len(_rct_bounded(rc_rig.run_dir() / n)) for n in names) == 20
    assert sizes[0] + 10 * 1024 > rc_small  # the cut came before the message that would pass


def test_a_message_bigger_than_a_segment_is_written_alone(rc_rig: _RctRig, rc_small: int) -> None:
    rc_rig.ask("record")
    rc_rig.message()
    rc_rig.message("/note", TEXT, _rct_text(rc_small))
    rc_rig.message()
    rc_rig.ask("record_stop")
    names = _rct_segments(rc_rig.run_dir())
    assert [len(_rct_bounded(rc_rig.run_dir() / n)) for n in names] == [1, 1, 1]


def test_a_crash_mid_segment_leaves_earlier_segments_readable_and_the_run_incomplete(
    rc_rig: _RctRig,
) -> None:
    rc_rig.ask("record")
    rc_rig.message()
    rc_rig.clock.now += recorder.SEGMENT_SECONDS
    rc_rig.part.counters()
    rc_rig.message()
    rc_rig.message()
    folder = rc_rig.run_dir()
    _rct_crash(folder)
    listed = _rct_valid(StreamerRecList, rc_rig.listed())
    assert [s.name for s in listed.segments] == ["000000.mcap"] and not listed.complete
    assert len(_rct_bounded(folder / "000000.mcap")) == 1
    assert "000001.open" in os.listdir(folder)  # the open one, never listed


def test_a_link_end_closes_the_open_segment_and_a_new_record_resumes(rc_rig: _RctRig) -> None:
    rc_rig.ask("record")
    rc_rig.message()
    rc_rig.part.unlink()
    assert _rct_segments(rc_rig.run_dir()) == ["000000.mcap"]
    assert rc_rig.part.counters()["rec"]["state"] == "off"
    assert rc_rig.listed()["complete"] is False
    rc_rig.open()
    assert rc_rig.ask("record")["ok"]
    rc_rig.message()
    done = _rct_valid(StreamerRecorded, rc_rig.ask("record_stop"))
    assert _rct_segments(rc_rig.run_dir()) == ["000000.mcap", "000001.mcap"]
    assert done.segments == 2 and rc_rig.listed()["complete"] is True


def test_a_second_run_while_one_records_is_busy(rc_rig: _RctRig) -> None:
    rc_rig.ask("record")
    got = _rct_valid(StreamerRecording, rc_rig.ask("record", OTHER))
    assert (got.ok, got.reason) == (False, "busy")
    assert not rc_rig.run_dir(OTHER).exists()
    assert rc_rig.ask("record")["ok"]  # the same run again: still recording


def test_a_finished_run_is_not_recorded_again(rc_rig: _RctRig) -> None:
    rc_rig.ask("record")
    rc_rig.message()
    rc_rig.ask("record_stop")
    assert rc_rig.ask("record") == {"op": "recording", "run": RUN, "ok": False, "reason": "busy"}


def test_the_counters_say_the_recordings_state(rc_rig: _RctRig) -> None:
    assert _rct_valid(CounterRec, rc_rig.part.counters()["rec"]).state == "off"
    rc_rig.ask("record")
    rc_rig.message()
    on = _rct_valid(CounterRec, rc_rig.part.counters()["rec"])
    assert (on.state, str(on.run), on.reason) == ("on", RUN, None) and on.bytes > 0


# --- caps -------------------------------------------------------------------------------------


def _rct_two_runs(rig: _RctRig) -> None:
    for run in (THIRD, OTHER):
        rig.ask("record", run)
        rig.message("/note", TEXT, _rct_text(4096))
        rig.ask("record_stop", run)


@pytest.mark.parametrize("reason", ["run_cap", "total_cap", "disk"])
def test_each_cap_refuses_record(
    rc_rig: _RctRig, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    room = recorder.ROBOT_SEGMENT_MAX
    if reason == "run_cap":
        monkeypatch.setattr(recorder, "ROBOT_RUN_CAP", room - 1)
    elif reason == "total_cap":
        _rct_two_runs(rc_rig)
        monkeypatch.setattr(recorder, "ROBOT_TOTAL_CAP", _rct_used(rc_rig.home) + room - 1)
    else:
        free = SimpleNamespace(f_bavail=recorder.ROBOT_FREE_FLOOR + room - 1, f_frsize=1)
        monkeypatch.setattr(os, "statvfs", lambda _path: free)
    got = _rct_valid(StreamerRecording, rc_rig.ask("record"))
    assert (got.ok, got.reason) == (False, reason)
    assert not rc_rig.run_dir().exists()
    rc_rig.message()
    assert rc_rig.part.counters()["rec"]["state"] == "off"


@pytest.mark.parametrize("reason", ["run_cap", "total_cap", "disk"])
def test_each_cap_stops_a_running_recording_at_its_next_segment(
    rc_rig: _RctRig, rc_small: int, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    if reason == "total_cap":
        _rct_two_runs(rc_rig)
    assert rc_rig.ask("record")["ok"]
    rc_rig.message("/note", TEXT, _rct_text(40 * 1024))
    used = _rct_used(rc_rig.home)
    if reason == "run_cap":
        monkeypatch.setattr(recorder, "ROBOT_RUN_CAP", rc_small + rc_small // 2)
    elif reason == "total_cap":
        monkeypatch.setattr(recorder, "ROBOT_TOTAL_CAP", used + rc_small // 2)
    else:
        free = SimpleNamespace(f_bavail=recorder.ROBOT_FREE_FLOOR + rc_small // 2, f_frsize=1)
        monkeypatch.setattr(os, "statvfs", lambda _path: free)
    for _ in range(4):
        rc_rig.message("/note", TEXT, _rct_text(40 * 1024))
    rec = _rct_valid(CounterRec, rc_rig.part.counters()["rec"])
    assert (rec.state, rec.reason) == ("stopped", reason)
    done = _rct_valid(StreamerRecorded, rc_rig.ask("record_stop"))
    assert (done.segments, done.stopped) == (1, reason)
    assert _rct_segments(rc_rig.run_dir()) == ["000000.mcap"]
    assert len(_rct_bounded(rc_rig.run_dir() / "000000.mcap")) == 1


# --- no symlink is followed -------------------------------------------------------------------


@pytest.mark.parametrize("name", ["000001.open", "000001.mcap", "000000.mcap"])
def test_a_planted_symlink_at_a_segment_name_is_refused(
    rc_rig: _RctRig, tmp_path: Path, name: str
) -> None:
    victim = tmp_path / "victim"
    victim.write_bytes(b"untouched")
    rc_rig.ask("record")
    rc_rig.message()
    (rc_rig.run_dir() / name).symlink_to(victim)
    rc_rig.clock.now += recorder.SEGMENT_SECONDS
    rc_rig.message()  # the cut: the closed segment's name, then the next one's
    rc_rig.message()
    rec = rc_rig.part.counters()["rec"]
    assert (rec["state"], rec["reason"]) == ("stopped", "disk")
    rc_rig.ask("record_stop")
    assert victim.read_bytes() == b"untouched"
    assert (rc_rig.run_dir() / name).is_symlink()
    assert all(s["name"] != name for s in rc_rig.listed()["segments"])


def test_a_planted_symlink_at_the_recordings_folder_is_refused(
    rc_home: Path, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    (rc_home / ".solus" / "recordings").symlink_to(elsewhere)
    made = _RctRig(rc_home)
    made.open()
    assert made.ask("record") == {"op": "recording", "run": RUN, "ok": False, "reason": "disk"}
    assert list(elsewhere.iterdir()) == []


def test_the_part_is_wired_by_the_streamers_seam(rc_home: Path) -> None:
    made = _RctRig(rc_home)
    assert made.part.ops == frozenset({"record", "record_stop"})
    assert made.part.facts() == {} and made.part.fds() == []
    made.part.ready(0)
    made.part.close()


def test_the_streamer_hands_its_defs_answer_to_the_recorder(
    rc_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, Any]] = []
    real = recorder.RobotRecorder.heard

    def spy(self: Any, answer: dict[str, Any]) -> None:
        seen.append(answer)
        real(self, answer)

    monkeypatch.setattr(recorder.RobotRecorder, "heard", spy)
    peer = _StLaptop("link")
    try:
        peer.hello()
        peer.send({"op": "defs", "types": [FLOAT]})
        assert peer.line()["op"] == "defs"
        peer.send({"op": "bye"})
        assert peer.wait() == 0
    finally:
        peer.finish()
    assert [a["op"] for a in seen] == ["defs"]


def test_recorder_keeps_its_row_of_the_law() -> None:
    text = (ROBOT_DIR / "recorder.py").read_text()
    assert _law_violations("recorder.py", text) == []
    assert "ros_word" in _law_violations("recorder.py", text + "\nWORD = 'cdr'\n")
