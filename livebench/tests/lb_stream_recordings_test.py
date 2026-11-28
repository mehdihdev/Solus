"""The robot's recordings ops: list, ranged reads, done, delete, leftovers (P10-06; 1.7, 1.12).

`rec_list` names only segments of the grammar (regular files, no link) with their size and
SHA-256; `rec_read` answers exactly the asked range and its digest, and refuses any name, run,
offset or count outside its bounds (the streamer then ends with that word); `rec_done` removes
a segment only on a digest match, the run folder after its last; `rec_delete` removes one run
folder and nothing else. The hello lists at most 64 leftovers, oldest first. Nothing is ever
removed on its own, and a whole fake session writes nothing outside `~/.solus/stream/` and
`~/.solus/recordings/<run>/`. Every answer is checked by the laptop's own strict model.
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import socket
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from lb_stream_law_test import ROBOT_DIR, _law_violations
from lb_stream_streamer_test import OPEN, _StLaptop
from livebench.stream.robot import recordings, wire
from pydantic import TypeAdapter
from solus_api.livebench.robot_link.link_types import (
    HelloLeftover,
    StreamerHello,
    StreamerRecData,
    StreamerRecDeleted,
    StreamerRecDone,
    StreamerRecList,
    StreamerRecorded,
    StreamerRecording,
)

RUN = "6f1c3c1e-0d6a-4b8e-9a51-1f00c0ffee01"
OTHER = "6f1c3c1e-0d6a-4b8e-9a51-1f00c0ffee02"
SEG0 = bytes(range(256)) * 300
SEG1 = b"\x01\x02" * 5000
LEFTOVERS = TypeAdapter(list[HelloLeftover])


def _rst_valid(model: Any, obj: Any) -> Any:
    """`obj` as the laptop reads it: its JSON through the strict model."""
    return model.model_validate_json(json.dumps(obj))


def _rst_sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _rst_run(
    home: Path, run: str, segments: dict[str, bytes], complete: bool = True, started: int = 5
) -> Path:
    """A run folder as the recorder leaves one: meta first, segments, the end mark if done."""
    folder = home / ".solus" / "recordings" / run
    folder.mkdir(parents=True, mode=0o700)
    os.chmod(folder.parent, 0o700)
    meta = {"v": 1, "run": run, "started_us": started, "link_id": "5011d0c0ffee0042"}
    (folder / "meta.json").write_text(json.dumps(meta))
    for name, data in segments.items():
        (folder / name).write_bytes(data)
    if complete:
        (folder / "done.json").write_text(json.dumps({"v": 1, "run": run}))
    for path in folder.iterdir():
        os.chmod(path, 0o600)
    return folder


def _rst_files(home: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(home)): p.read_bytes() if p.is_file() and not p.is_symlink() else b""
        for p in sorted(home.rglob("*"))
    }


@pytest.fixture
def rs_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / ".solus" / "stream").mkdir(parents=True, mode=0o700)
    os.chmod(home / ".solus", 0o700)
    monkeypatch.setenv("HOME", str(home))
    return home


@pytest.fixture
def rs_part(rs_home: Path) -> Any:
    return recordings.stream_part(SimpleNamespace(home=str(rs_home), parts=[]))


def _rst_read(part: Any, name: str, offset: int, n: int, run: str = RUN) -> dict[str, Any]:
    req = {"op": "rec_read", "run": run, "name": name, "offset": offset, "n": n}
    return dict(part.answer(req))


# --- rec_list ---------------------------------------------------------------------------------


def test_rec_list_names_only_segments_of_the_grammar_with_size_and_digest(
    rs_home: Path, rs_part: Any, tmp_path: Path
) -> None:
    folder = _rst_run(rs_home, RUN, {"000000.mcap": SEG0, "000001.mcap": SEG1})
    for odd in ("000002.MCAP", "x.mcap", "0000003.mcap", "notes.txt"):
        (folder / odd).write_bytes(b"odd")
    (folder / "000004.mcap").mkdir()
    outside = tmp_path / "outside"
    outside.write_bytes(b"secret")
    (folder / "000005.mcap").symlink_to(outside)
    got = _rst_valid(StreamerRecList, rs_part.answer({"op": "rec_list", "run": RUN}))
    assert [(s.name, s.size, s.sha256) for s in got.segments] == [
        ("000000.mcap", len(SEG0), _rst_sha(SEG0)), ("000001.mcap", len(SEG1), _rst_sha(SEG1)),
    ]  # fmt: skip
    assert got.complete and str(got.run) == RUN


@pytest.mark.parametrize("case", ["no_end_mark", "an_open_segment"])
def test_rec_list_says_incomplete(rs_home: Path, rs_part: Any, case: str) -> None:
    folder = _rst_run(rs_home, RUN, {"000000.mcap": SEG0}, complete=case == "an_open_segment")
    if case == "an_open_segment":
        (folder / "000001.open").write_bytes(b"\x89MCAP0\r\n")
    got = rs_part.answer({"op": "rec_list", "run": RUN})
    assert got["complete"] is False and len(got["segments"]) == 1


def test_rec_list_of_a_run_the_robot_does_not_hold_is_empty(rs_part: Any) -> None:
    got = _rst_valid(StreamerRecList, rs_part.answer({"op": "rec_list", "run": RUN}))
    assert got.segments == [] and not got.complete


# --- rec_read ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("offset", "n"), [(0, 1000), (1000, 4096), (len(SEG0) - 10, 4096)])
def test_rec_read_answers_exactly_the_range_and_its_digest(
    rs_home: Path, rs_part: Any, offset: int, n: int
) -> None:
    _rst_run(rs_home, RUN, {"000000.mcap": SEG0})
    got = _rst_valid(StreamerRecData, _rst_read(rs_part, "000000.mcap", offset, n))
    data = base64.b64decode(got.data, validate=True)
    assert data == SEG0[offset : offset + n]
    assert got.sha256 == _rst_sha(data) and (got.name, got.offset) == ("000000.mcap", offset)


def test_rec_read_takes_the_largest_range(rs_home: Path, rs_part: Any) -> None:
    big = os.urandom(recordings.REC_READ_MAX + 10)
    _rst_run(rs_home, RUN, {"000000.mcap": big})
    got = _rst_read(rs_part, "000000.mcap", 0, recordings.REC_READ_MAX)
    assert base64.b64decode(got["data"]) == big[: recordings.REC_READ_MAX]
    _rst_valid(StreamerRecData, got)


_RS_REFUSED = [
    ("offset past the size", RUN, "000000.mcap", len(SEG0) + 1, 10),
    ("n zero", RUN, "000000.mcap", 0, 0),
    ("n past the most", RUN, "000000.mcap", 0, 512 * 1024 + 1),
    ("a parent name", RUN, "../x", 0, 10),
    ("an absolute name", RUN, "/etc/passwd", 0, 10),
    ("an upper-case name", RUN, "000001.MCAP", 0, 10),
    ("a symlink in the folder", RUN, "000002.mcap", 0, 10),
    ("another run's segment", OTHER, "000001.mcap", 0, 10),
    ("a run that is not a uuid", "../../stream", "000000.mcap", 0, 10),
    ("a negative offset", RUN, "000000.mcap", -1, 10),
]


@pytest.mark.parametrize(
    ("case", "run", "name", "offset", "n"), _RS_REFUSED, ids=[c[0] for c in _RS_REFUSED]
)
def test_rec_read_refuses(
    rs_home: Path, rs_part: Any, tmp_path: Path, case: str, run: str, name: str, offset: int,
    n: int,
) -> None:  # fmt: skip
    folder = _rst_run(rs_home, RUN, {"000000.mcap": SEG0, "000001.mcap": SEG1})
    _rst_run(rs_home, OTHER, {"000000.mcap": SEG0})
    outside = tmp_path / "outside"
    outside.write_bytes(b"secret" * 10)
    (folder / "000002.mcap").symlink_to(outside)
    with pytest.raises(recordings.RecordingRefusedError) as refused:
        _rst_read(rs_part, name, offset, n, run)
    assert refused.value.word.isidentifier() and len(refused.value.word) <= 32


# --- rec_done and rec_delete ------------------------------------------------------------------


def test_rec_done_removes_only_on_a_digest_match_and_the_folder_after_its_last(
    rs_home: Path, rs_part: Any
) -> None:
    folder = _rst_run(rs_home, RUN, {"000000.mcap": SEG0, "000001.mcap": SEG1})

    def done(name: str, sha: str) -> bool:
        req = {"op": "rec_done", "run": RUN, "name": name, "sha256": sha}
        return bool(_rst_valid(StreamerRecDone, rs_part.answer(req)).removed)

    assert done("000000.mcap", _rst_sha(SEG1)) is False
    assert (folder / "000000.mcap").read_bytes() == SEG0
    assert done("000000.mcap", _rst_sha(SEG0)) is True
    assert not (folder / "000000.mcap").exists() and folder.exists()
    assert done("000000.mcap", _rst_sha(SEG0)) is False
    assert done("000001.mcap", _rst_sha(SEG1)) is True
    assert not folder.exists() and folder.parent.exists()


def test_rec_done_keeps_a_crashed_runs_open_segment_and_its_folder(
    rs_home: Path, rs_part: Any
) -> None:
    """A segment that was never copied is never deleted: only the person's Delete removes it."""
    segments = {f"00000{i}.mcap": bytes([i]) * 100 for i in range(3)}
    folder = _rst_run(rs_home, RUN, {**segments, "000003.open": b"unfinished"}, complete=False)
    listed = _rst_valid(StreamerRecList, rs_part.answer({"op": "rec_list", "run": RUN}))
    assert [s.name for s in listed.segments] == sorted(segments) and listed.complete is False
    for name, data in segments.items():
        req = {"op": "rec_done", "run": RUN, "name": name, "sha256": _rst_sha(data)}
        assert rs_part.answer(req)["removed"] is True
    assert (folder / "000003.open").read_bytes() == b"unfinished"
    assert (folder / "meta.json").exists()
    (row,) = LEFTOVERS.validate_json(json.dumps(rs_part.facts()["leftovers"]))
    assert (str(row.run), row.segments, row.complete) == (RUN, 0, False)
    gone = _rst_valid(StreamerRecDeleted, rs_part.answer({"op": "rec_delete", "run": RUN}))
    assert gone.removed == 1 and not folder.exists()  # the open segment (P10 live defect 4)


def test_rec_delete_of_a_crashed_run_counts_its_open_segment_with_the_closed_ones(
    rs_home: Path, rs_part: Any
) -> None:
    segments = {"000000.mcap": b"a" * 10, "000001.mcap": b"b" * 10, "000002.open": b"c"}
    folder = _rst_run(rs_home, RUN, segments, complete=False)
    gone = _rst_valid(StreamerRecDeleted, rs_part.answer({"op": "rec_delete", "run": RUN}))
    assert gone.removed == 3 and not folder.exists()


def test_rec_delete_counts_a_segment_closed_halfway_once(
    rs_home: Path, rs_part: Any, tmp_path: Path
) -> None:
    """A crash between the close's link and its unlink leaves two names of one file."""
    folder = _rst_run(rs_home, RUN, {"000000.mcap": SEG0, "000001.open": b"c"}, complete=False)
    os.link(folder / "000001.open", folder / "000001.mcap")
    outside = tmp_path / "outside"
    outside.write_bytes(b"secret")
    (folder / "000002.mcap").symlink_to(outside)
    gone = _rst_valid(StreamerRecDeleted, rs_part.answer({"op": "rec_delete", "run": RUN}))
    assert gone.removed == 2 and not folder.exists() and outside.read_bytes() == b"secret"


def test_rec_done_keeps_the_folder_of_a_run_that_still_records(rs_home: Path, rs_part: Any) -> None:
    folder = _rst_run(rs_home, RUN, {"000000.mcap": SEG0}, complete=False)
    (folder / ".lock").write_bytes(b"")
    held = os.open(folder / ".lock", os.O_RDONLY)
    try:
        fcntl.flock(held, fcntl.LOCK_EX)
        req = {"op": "rec_done", "run": RUN, "name": "000000.mcap", "sha256": _rst_sha(SEG0)}
        assert rs_part.answer(req)["removed"] is True
        assert folder.exists() and (folder / "meta.json").exists()
        gone = _rst_valid(StreamerRecDeleted, rs_part.answer({"op": "rec_delete", "run": RUN}))
        assert gone.removed == 0 and folder.exists()
    finally:
        os.close(held)


def test_rec_delete_removes_one_run_folder_and_nothing_else(
    rs_home: Path, rs_part: Any, tmp_path: Path
) -> None:
    folder = _rst_run(rs_home, RUN, {"000000.mcap": SEG0, "000001.mcap": SEG1}, complete=False)
    (folder / "000002.open").write_bytes(b"part")
    outside = tmp_path / "outside"
    outside.write_bytes(b"secret")
    (folder / "000003.mcap").symlink_to(outside)
    _rst_run(rs_home, OTHER, {"000000.mcap": SEG1})
    before = {k: v for k, v in _rst_files(rs_home).items() if RUN not in k}
    got = _rst_valid(StreamerRecDeleted, rs_part.answer({"op": "rec_delete", "run": RUN}))
    assert got.removed == 3 and str(got.run) == RUN  # two closed, the open one; never the link
    assert not folder.exists() and outside.read_bytes() == b"secret"
    assert _rst_files(rs_home) == before
    again = rs_part.answer({"op": "rec_delete", "run": RUN})
    assert again == {"op": "rec_deleted", "run": RUN, "removed": 0}


def test_a_run_folder_that_is_a_symlink_is_neither_read_nor_deleted(
    rs_home: Path, rs_part: Any, tmp_path: Path
) -> None:
    _rst_run(rs_home, OTHER, {"000000.mcap": SEG0})
    elsewhere = _rst_run(tmp_path, RUN, {"000000.mcap": SEG0})
    (rs_home / ".solus" / "recordings" / RUN).symlink_to(elsewhere)
    with pytest.raises(recordings.RecordingRefusedError):
        _rst_read(rs_part, "000000.mcap", 0, 10)
    assert rs_part.answer({"op": "rec_list", "run": RUN})["segments"] == []
    assert rs_part.answer({"op": "rec_delete", "run": RUN})["removed"] == 0
    assert (elsewhere / "000000.mcap").read_bytes() == SEG0


# --- leftovers --------------------------------------------------------------------------------


def test_leftovers_at_start_list_at_most_64_oldest_first(rs_home: Path, rs_part: Any) -> None:
    for i in range(70):
        run = f"00000000-0000-4000-8000-{i:012x}"
        segments = {"000000.mcap": b"x" * (i + 1)}
        _rst_run(rs_home, run, segments, complete=i % 2 == 0, started=1_000_000 - i)
    facts = rs_part.facts()
    listed = LEFTOVERS.validate_json(json.dumps(facts["leftovers"]))
    assert len(listed) == recordings.LEFTOVERS_MAX == 64
    assert [x.started_us for x in listed] == sorted(x.started_us for x in listed)
    assert listed[0].started_us == 1_000_000 - 69 and not listed[0].complete
    root = rs_home / ".solus" / "recordings"
    held = sum(p.stat().st_size for p in (root / str(listed[1].run)).iterdir())
    assert listed[1].complete and (listed[1].segments, listed[1].bytes) == (1, held)
    assert facts["rec_used"] == sum(p.stat().st_size for p in root.rglob("*") if p.is_file())


def test_no_recordings_folder_means_no_leftovers(rs_part: Any) -> None:
    assert rs_part.facts() == {"rec_used": 0, "leftovers": []}


def test_nothing_is_ever_removed_on_its_own(rs_home: Path) -> None:
    _rst_run(rs_home, RUN, {"000000.mcap": SEG0}, complete=False)
    _rst_run(rs_home, OTHER, {"000000.mcap": SEG1})
    before = _rst_files(rs_home)
    for _ in range(2):  # two starts, each with its hello
        part = recordings.stream_part(SimpleNamespace(home=str(rs_home), parts=[]))
        assert len(part.facts()["leftovers"]) == 2
        part.close()
    peer = _StLaptop("pull")
    try:
        hello = _rst_valid(StreamerHello, peer.hello())
        assert {str(x.run) for x in hello.leftovers} == {RUN, OTHER}
        peer.send({"op": "bye"})
        assert peer.wait() == 0
    finally:
        peer.finish()
    assert _rst_files(rs_home) == before


# --- through the streamer ---------------------------------------------------------------------


@pytest.fixture
def rs_peer(rs_home: Path) -> Iterator[_StLaptop]:
    peer = _StLaptop("pull")
    yield peer
    peer.finish()


def test_a_pull_reads_a_segment_through_the_streamer(rs_home: Path, rs_peer: _StLaptop) -> None:
    _rst_run(rs_home, RUN, {"000000.mcap": SEG0})
    rs_peer.hello()
    rs_peer.send({"op": "rec_list", "run": RUN})
    listed = _rst_valid(StreamerRecList, rs_peer.line())
    rs_peer.send({"op": "rec_read", "run": RUN, "name": "000000.mcap", "offset": 0, "n": 4096})
    got = _rst_valid(StreamerRecData, rs_peer.line())
    assert base64.b64decode(got.data) == SEG0[:4096]
    sha = listed.segments[0].sha256
    rs_peer.send({"op": "rec_done", "run": RUN, "name": "000000.mcap", "sha256": sha})
    assert rs_peer.line()["removed"] is True
    assert not (rs_home / ".solus" / "recordings" / RUN).exists()


def test_a_refused_read_ends_the_streamer_with_its_word(
    rs_home: Path, rs_peer: _StLaptop, tmp_path: Path
) -> None:
    folder = _rst_run(rs_home, RUN, {"000000.mcap": SEG0})
    outside = tmp_path / "outside"
    outside.write_bytes(b"secret" * 10)
    (folder / "000001.mcap").symlink_to(outside)
    rs_peer.hello()
    rs_peer.send({"op": "rec_read", "run": RUN, "name": "000001.mcap", "offset": 0, "n": 10})
    error = rs_peer.line()
    assert error["op"] == "error" and error["code"] == "no_segment"
    assert rs_peer.wait() == 4
    assert b"secret" not in rs_peer.raw


def _rst_counters(peer: _StLaptop, seconds: float) -> dict[str, Any]:
    """The next counters line whose recording holds bytes."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        got = peer.record(max(0.1, end - time.monotonic()))
        if got is None or got[0] != wire.KIND_JSON:
            continue
        line = json.loads(got[1])
        if line["op"] == "counters" and line["rec"]["bytes"] > 0:
            return dict(line)
    raise AssertionError("the recording never held a byte")


def _rst_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_a_fake_session_writes_only_under_stream_and_its_run_folder(rs_home: Path) -> None:
    port = _rst_port()
    peer = _StLaptop("link")
    try:
        peer.hello()
        peer.send({**OPEN, "carrier": "ssh", "lib": {"c": 7, "port": port}})
        assert peer.line()["op"] == "opened"
        peer.send({"op": "record", "run": RUN})
        assert _rst_valid(StreamerRecording, peer.line()).ok
        line = b'{"device_id":"arm","timestamp":1.0,"values":{"v":1.5}}'
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as user_code:
            for _ in range(3):
                user_code.sendto(line, ("127.0.0.1", port))
        _rst_counters(peer, 5.0)
        peer.send({"op": "record_stop", "run": RUN})
        assert _rst_valid(StreamerRecorded, peer.line()).segments == 1
        peer.send({"op": "bye"})
        assert peer.wait() == 0
    finally:
        peer.finish()
    allowed = (".solus/stream", f".solus/recordings/{RUN}")
    for path in rs_home.rglob("*"):
        rel = str(path.relative_to(rs_home))
        assert rel in {".solus", ".solus/recordings"} or rel.startswith(allowed), rel
    assert (rs_home / ".solus" / "recordings" / RUN / "000000.mcap").is_file()


def test_recordings_keeps_its_row_of_the_law() -> None:
    text = (ROBOT_DIR / "recordings.py").read_text()
    assert _law_violations("recordings.py", text) == []
    assert "import: socket" in _law_violations("recordings.py", text + "\nimport socket\n")
