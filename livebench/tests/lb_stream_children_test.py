"""The ROS reader child: its argv, its environment, its records' bounds, its stop (P10-04; 1.5).

No test starts ROS. `subprocess.Popen` is a spy whose process is two real pipes (the reader's
stdin and stdout) with a pid and a `wait` the test scripts; `os.killpg` is a spy. The argv is
held against the golden file `fixtures/stream/reader_argv.json`; the template is parsed by
`/bin/sh -n`. Every reader record the parent refuses ends the reader; a raw image goes only to
its encoder's sink.
"""

from __future__ import annotations

import errno
import json
import os
import signal
import struct
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from lb_stream_law_test import _law_violations
from lb_stream_streamer_test import OPEN, _StLaptop
from livebench.stream.robot import children, ros_reader, sources

FIXTURE = Path(__file__).parent / "fixtures" / "stream" / "reader_argv.json"
ROBOT_DIR = Path(children.__file__).resolve().parent
RUN_HEX = "00112233445566ff"
JAZZY: dict[str, Any] = {
    "distro": "jazzy", "domain": 231, "rmw": "rmw_fastrtps_cpp", "workspace": None,
}  # fmt: skip
CH_PID = 4_194_301  # a pid no test process has


class _ChProc:
    """A spawned reader: real pipes, a pid, and a `wait` the test scripts."""

    script: list[tuple[int, bytes]] = []
    hang = False

    def __init__(self, argv: list[str], **kwargs: Any) -> None:
        self.argv, self.kwargs = list(argv), kwargs
        in_r, in_w = os.pipe()
        out_r, out_w = os.pipe()
        self.stdin = os.fdopen(in_w, "wb", buffering=0)
        self.stdout = os.fdopen(out_r, "rb", buffering=0)
        self.child_in, self.child_out = in_r, out_w
        os.set_blocking(in_r, False)
        self.pid = CH_PID
        self.returncode: int | None = None
        self.waits: list[float | None] = []
        self.folder_at_wait: list[bool] = []
        self.run_dir = argv[8] if len(argv) > 8 else ""
        for kind, body in type(self).script:
            self.emit(kind, body)

    def emit(self, kind: int, body: bytes) -> None:
        os.write(self.child_out, struct.pack(">BI", kind, len(body)) + body)

    def wait(self, timeout: float | None = None) -> int:
        self.waits.append(timeout)
        self.folder_at_wait.append(os.path.isdir(self.run_dir))
        if type(self).hang and len(self.waits) == 1:
            raise subprocess.TimeoutExpired("sh", timeout or 0)
        self.returncode = 0
        return 0

    def poll(self) -> int | None:
        return self.returncode

    def heard(self) -> tuple[list[dict[str, Any]], bool]:
        """The lines the parent wrote to the reader, and whether it closed the reader's stdin."""
        data, closed = b"", False
        while True:
            try:
                chunk = os.read(self.child_in, 65536)
            except BlockingIOError:
                break
            if not chunk:
                closed = True
                break
            data += chunk
        return [json.loads(line) for line in data.splitlines()], closed

    def close(self) -> None:
        for fd in (self.child_in, self.child_out):
            try:
                os.close(fd)
            except OSError:
                continue
        for stream in (self.stdin, self.stdout):
            if not stream.closed:
                stream.close()


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[_ChProc]]:
    made: list[_ChProc] = []

    def spy(argv: list[str], **kwargs: Any) -> _ChProc:
        made.append(_ChProc(argv, **kwargs))
        return made[-1]

    monkeypatch.setattr(subprocess, "Popen", spy)  # `children` calls `subprocess.Popen`
    monkeypatch.setattr(_ChProc, "script", [])
    monkeypatch.setattr(_ChProc, "hang", False)
    yield made
    for proc in made:
        proc.close()


@pytest.fixture
def killed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    calls: list[tuple[int, int]] = []

    def spy(pgid: int, sig: int) -> None:
        calls.append((pgid, sig))
        if pgid != CH_PID:
            raise OSError(errno.ESRCH, "no such group")

    monkeypatch.setattr(os, "killpg", spy)  # `children` calls `os.killpg`
    return calls


@pytest.fixture
def ch_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / ".solus" / "stream" / "run" / RUN_HEX).mkdir(parents=True, mode=0o700)
    return home


def _ch_run(home: Path) -> str:
    return str(home / ".solus" / "stream" / "run" / RUN_HEX)


def _ch_message(index: int, raw: bytes, recv_us: int = 1_000) -> bytes:
    return struct.pack(">Hq", index, recv_us) + raw


def _ch_image(index: int, width: int, height: int, code: int, pixels: bytes) -> bytes:
    return struct.pack(">HqIIB", index, 5_000, width, height, code) + pixels


class _ChLink:
    """The link a source sends on: it keeps every unit and counts drops as `RobotLink` does."""

    def __init__(self) -> None:
        self.drops = {"queue": 0, "budget": 0, "reader": 0}
        self.ended: str | None = None
        self.units: list[tuple[int, int, int, bytes, int]] = []

    def send_unit(
        self, channel: int, seq: int, producer_us: int, unit: bytes, flags: int = 0
    ) -> bool:
        self.units.append((channel, seq, producer_us, unit, flags))
        return True


class _ChHost:
    """The streamer as a part sees it: its home and the run folder it makes."""

    def __init__(self, home: Path) -> None:
        self.home = str(home)
        self.made = 0

    def run_folder(self) -> str:
        self.made += 1
        return _ch_run(Path(self.home))


# --- the argv -------------------------------------------------------------------------------


def _ch_golden(home: Path) -> list[tuple[dict[str, Any], list[str]]]:
    data = json.loads(FIXTURE.read_text())
    swap = {
        "<READER_TEMPLATE>": ros_reader.READER_TEMPLATE, "<READER_CODE>": ros_reader.READER_CODE,
        "<RUN_DIR>": _ch_run(home),
    }  # fmt: skip
    return [(case["ros"], [swap.get(a, a) for a in case["argv"]]) for case in data["cases"]]


def test_the_readers_argv_is_the_golden_one(
    spawned: list[_ChProc], killed: list[Any], ch_home: Path
) -> None:
    for ros, argv in _ch_golden(ch_home):
        child = children.ReaderChild(str(ch_home), ros, _ch_run(ch_home))
        assert spawned[-1].argv == argv
        assert len(argv) == 10 and argv[-1] == ros_reader.READER_CODE
        child.end("done")
    assert len(spawned) == 2


def test_the_template_ends_in_the_one_exec_and_parses_under_sh() -> None:
    lines = [line.strip() for line in ros_reader.READER_TEMPLATE.strip().splitlines()]
    assert lines[-1] == 'exec /usr/bin/python3 -I -B -c "$6" "$PYTHONPATH"'
    done = subprocess.run(  # noqa: S603 - a constant argv, the template only parsed
        ["/bin/sh", "-n", "-c", ros_reader.READER_TEMPLATE], capture_output=True, timeout=10
    )
    assert done.returncode == 0, done.stderr


_CH_REFUSED = [
    ("distro", {**JAZZY, "distro": "foxy"}),
    ("domain", {**JAZZY, "domain": 233}),
    ("domain", {**JAZZY, "domain": "1;x"}),
    ("domain", {**JAZZY, "domain": True}),
    ("rmw", {**JAZZY, "rmw": "rmw_unknown_cpp"}),
    ("workspace", {**JAZZY, "workspace": "ws"}),
    ("workspace", {**JAZZY, "workspace": "/home/u/../ws"}),
    ("workspace", {**JAZZY, "workspace": "/home/u/my ws"}),
    ("workspace", {**JAZZY, "workspace": "/home/u/ws;x"}),
    ("workspace", {**JAZZY, "workspace": "/home/u/$ws"}),
    ("workspace", {**JAZZY, "workspace": "/home/u/ws\nx"}),
    ("workspace", {**JAZZY, "workspace": "/" + "w" * 512}),
]


@pytest.mark.parametrize(("word", "ros"), _CH_REFUSED)
def test_a_bad_substitution_is_refused_before_anything_starts(
    spawned: list[_ChProc], ch_home: Path, word: str, ros: dict[str, Any]
) -> None:
    with pytest.raises(children.ReaderRefusedError) as refused:
        children.ReaderChild(str(ch_home), ros, _ch_run(ch_home))
    assert refused.value.word == word
    assert spawned == []


@pytest.mark.parametrize(
    "run_dir",
    ["/tmp/x", "~/.solus/stream/run/00112233445566ff", ".solus/stream/run/00112233445566ff",
     "{home}/.solus/stream/run", "{home}/.solus/stream/run/00112233445566ff/..",
     "{home}/.solus/stream/run/00112233445566FF", "{home}/.solus/stream/other/00112233445566ff"],
)  # fmt: skip
def test_a_run_dir_outside_the_stream_runs_is_refused(
    spawned: list[_ChProc], ch_home: Path, run_dir: str
) -> None:
    with pytest.raises(children.ReaderRefusedError) as refused:
        children.ReaderChild(str(ch_home), JAZZY, run_dir.replace("{home}", str(ch_home)))
    assert refused.value.word == "run_dir"
    assert spawned == []


def test_the_reader_is_its_own_session_with_closed_fds_and_a_fixed_environment(
    spawned: list[_ChProc], killed: list[Any], ch_home: Path
) -> None:
    child = children.ReaderChild(str(ch_home), JAZZY, _ch_run(ch_home))
    kwargs = spawned[0].kwargs
    assert kwargs["close_fds"] is True and kwargs["start_new_session"] is True
    assert kwargs["stdin"] == subprocess.PIPE and kwargs["stdout"] == subprocess.PIPE
    assert kwargs["stderr"] == subprocess.DEVNULL
    assert kwargs["env"] == {"PATH": "/usr/bin:/bin", "HOME": str(ch_home), "LC_ALL": "C"}
    assert "shell" not in kwargs and "executable" not in kwargs
    child.end("done")


def _ch_offered(topics: int) -> bytes:
    rows = [[f"/robot/t{i:02d}", ["pkg/msg/Num"], 1] for i in range(topics)]
    return json.dumps({"topics": rows, "ws": False}).encode()


def test_no_topic_name_ever_reaches_an_argv(
    spawned: list[_ChProc], killed: list[Any], ch_home: Path
) -> None:
    _ChProc.script = [(ros_reader.RECORD_TOPICS, _ch_offered(40))]
    part = sources.SourcesPart(_ChHost(ch_home))
    offered = part.answer({"op": "offer", "ros": JAZZY})
    assert len(offered["topics"]) == 40
    want = [
        {"c": i, "topic": f"/robot/t{i:02d}", "type": "pkg/msg/Num", "kind": "numbers",
         "rate_hz": 10} for i in range(32)
    ]  # fmt: skip
    images = [
        {"c": 40 + i, "topic": f"/robot/t{32 + i:02d}", "width": 16, "height": 16, "fps": 5}
        for i in range(4)
    ]
    part.unlink()
    part.opened({**OPEN, "want": want, "images": images}, _ChLink(), _ch_run(ch_home))
    lines = [line for proc in spawned for line in proc.heard()[0]]
    asked = {t["topic"] for line in lines if line["op"] == "subscribe" for t in line["topics"]}
    assert len(asked) == 36
    every_argv = " ".join(a for proc in spawned for a in proc.argv)
    assert not any(f"/robot/t{i:02d}" in every_argv for i in range(40))
    part.close()


# --- the stop path --------------------------------------------------------------------------


def test_stop_says_stop_closes_stdin_and_kills_the_group_after_two_seconds(
    spawned: list[_ChProc], killed: list[tuple[int, int]], ch_home: Path
) -> None:
    _ChProc.hang = True
    child = children.ReaderChild(str(ch_home), JAZZY, _ch_run(ch_home))
    child.end("done")
    proc = spawned[0]
    lines, closed = proc.heard()
    assert lines == [{"op": "stop"}] and closed
    assert proc.waits[0] == children.STOP_WAIT_S == 2.0
    assert killed == [(CH_PID, signal.SIGKILL)]
    assert child.ended == "done" and child.fileno() is None
    child.end("again")  # a second end changes nothing
    assert child.ended == "done" and killed == [(CH_PID, signal.SIGKILL)]


def test_a_reader_that_exits_in_time_is_not_killed(
    spawned: list[_ChProc], killed: list[tuple[int, int]], ch_home: Path
) -> None:
    children.ReaderChild(str(ch_home), JAZZY, _ch_run(ch_home)).end("done")
    assert spawned[0].waits == [2.0] and killed == []


def test_the_streamer_stops_the_reader_before_it_removes_the_run_folder(
    spawned: list[_ChProc], killed: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / ".solus" / "stream").mkdir(parents=True, mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SSH_CONNECTION", "127.0.0.1 40000 127.0.0.1 22")
    monkeypatch.setattr(sources, "can_interfaces", lambda _net: [])
    _ChProc.script = [(ros_reader.RECORD_TOPICS, _ch_offered(2))]
    laptop = _StLaptop()
    try:
        laptop.hello()
        laptop.send({"op": "offer", "ros": JAZZY})
        assert len(laptop.line()["topics"]) == 2
        laptop.send({"op": "bye"})
        assert laptop.wait() == 0
    finally:
        laptop.finish()
    proc = spawned[0]
    lines, closed = proc.heard()
    assert [line["op"] for line in lines] == ["topics", "stop"] and closed
    assert proc.folder_at_wait == [True]  # stopped first ...
    assert proc.run_dir.startswith(str(home / ".solus" / "stream" / "run"))
    assert not os.path.exists(proc.run_dir)  # ... then the folder went


# --- the records ----------------------------------------------------------------------------


def _ch_part_with_reader(home: Path, link: _ChLink) -> sources.SourcesPart:
    _ChProc.script = [(ros_reader.RECORD_TOPICS, _ch_offered(2))]
    part = sources.SourcesPart(_ChHost(home))
    part.answer({"op": "offer", "ros": JAZZY})
    part.unlink()
    _ChProc.script = []  # the link's reader has said nothing yet
    want = [{"c": 3, "topic": "/robot/t00", "type": "pkg/msg/Num", "kind": "numbers",
             "rate_hz": 200}]  # fmt: skip
    images = [{"c": 7, "topic": "/robot/t01", "width": 16, "height": 16, "fps": 5}]
    part.opened({**OPEN, "want": want, "images": images}, link, _ch_run(home))
    return part


def _ch_feed(part: sources.SourcesPart, proc: _ChProc, kind: int, body: bytes) -> None:
    proc.emit(kind, body)
    reader = part.reader
    assert reader is not None
    fd = reader.fileno()
    assert fd is not None
    part.ready(fd)


@pytest.mark.parametrize(
    ("kind", "length"),
    [(ros_reader.RECORD_MESSAGE, ros_reader.READER_RECORD_MAX + 1),
     (ros_reader.RECORD_IMAGE, ros_reader.IMAGE_RAW_MAX + 1),
     (ros_reader.RECORD_MESSAGE, 3), (ros_reader.RECORD_IMAGE, 12), (0x99, 4)],
)  # fmt: skip
def test_a_record_past_its_bound_short_or_of_an_unknown_kind_ends_the_reader(
    spawned: list[_ChProc], killed: list[Any], ch_home: Path, kind: int, length: int
) -> None:
    link = _ChLink()
    part = _ch_part_with_reader(ch_home, link)
    proc = spawned[-1]
    os.write(proc.child_out, struct.pack(">BI", kind, length) + b"\x00" * min(length, 16))
    reader = part.reader
    assert reader is not None and reader.fileno() is not None
    part.ready(reader.fileno() or -1)
    assert reader.ended == "malformed" and reader.fileno() is None
    assert link.units == [] and part.fds() == []
    assert {"op": "stop"} in proc.heard()[0]
    part.close()


def test_a_message_for_an_image_subscription_is_malformed(
    spawned: list[_ChProc], killed: list[Any], ch_home: Path
) -> None:
    link = _ChLink()
    part = _ch_part_with_reader(ch_home, link)
    _ch_feed(part, spawned[-1], ros_reader.RECORD_MESSAGE, _ch_message(1, b"raw"))
    assert part.reader is not None and part.reader.ended == "malformed"
    part.close()


def test_a_raw_image_reaches_only_its_encoders_sink(
    spawned: list[_ChProc], killed: list[Any], ch_home: Path
) -> None:
    link = _ChLink()
    part = _ch_part_with_reader(ch_home, link)
    fed: list[tuple[int, str, bytes, Any]] = []
    tapped: list[Any] = []
    part.image_sinks[7] = lambda us, word, data, size: fed.append((us, word, data, size))
    part.taps.append(lambda *a: tapped.append(a))
    pixels = bytes(range(256)) * 3  # 16 x 16 rgb8
    _ch_feed(part, spawned[-1], ros_reader.RECORD_IMAGE, _ch_image(1, 16, 16, 1, pixels))
    assert fed == [(5_000, "rgb8", pixels, (16, 16))]
    assert link.units == [] and tapped == []
    _ch_feed(part, spawned[-1], ros_reader.RECORD_MESSAGE, _ch_message(0, b"\x01\x02"))
    assert [u[0] for u in link.units] == [3] and len(tapped) == 1
    assert part.reader is not None and part.reader.ended is None
    part.close()


def test_an_image_of_another_size_than_asked_reaches_its_encoder_with_its_size(
    spawned: list[_ChProc], killed: list[Any], ch_home: Path
) -> None:
    """P10 live proof defect 1: the encoder starts at the frame's own size (it was dropped)."""
    link = _ChLink()
    part = _ch_part_with_reader(ch_home, link)
    fed: list[Any] = []
    part.image_sinks[7] = lambda *a: fed.append(a)
    _ch_feed(part, spawned[-1], ros_reader.RECORD_IMAGE, _ch_image(1, 32, 16, 3, b"\x00" * 512))
    assert fed == [(5_000, "mono8", b"\x00" * 512, (32, 16))] and link.drops["reader"] == 0
    assert part.reader is not None and part.reader.ended is None
    part.close()


def test_a_reader_that_dies_ends_its_source_not_the_part(
    spawned: list[_ChProc], killed: list[Any], ch_home: Path
) -> None:
    link = _ChLink()
    part = _ch_part_with_reader(ch_home, link)
    os.close(spawned[-1].child_out)
    reader = part.reader
    assert reader is not None
    part.ready(reader.fileno() or -1)
    assert reader.ended == "died" and part.fds() == []
    part.close()


def test_a_flooding_reader_is_ended(
    spawned: list[_ChProc], killed: list[Any], ch_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(children, "READER_RECORDS_PER_S", 5)
    link = _ChLink()
    part = _ch_part_with_reader(ch_home, link)
    for _ in range(8):
        spawned[-1].emit(ros_reader.RECORD_MESSAGE, _ch_message(0, b"x"))
    reader = part.reader
    assert reader is not None
    part.ready(reader.fileno() or -1)
    assert reader.ended == "flood"
    assert len(link.units) <= 5
    part.close()


def test_children_keeps_its_row_of_the_law() -> None:
    text = (ROBOT_DIR / "children.py").read_text()
    assert _law_violations("children.py", text) == []
    assert "shell" in " ".join(
        _law_violations("children.py", text + "\nsubprocess.Popen(['/bin/sh'], shell=True)\n")
    )
