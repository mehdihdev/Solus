"""The streamer's sources: the telemetry-library port, CAN read-only, the part (P10-04; 1.7, 1.9).

The library port is a real UDP socket on 127.0.0.1 (port 0 found first, closed by the test) or a
fake one where the test needs a foreign source address. CAN runs on an injected socket factory
(there is no CAN interface here) whose socket fails the test if anything is ever sent on it;
the law's AST rule proves no send call exists on the CAN path. Budgets run on a fake clock.
"""

from __future__ import annotations

import json
import socket
import struct
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import lb_stream_children_test as lb_children
import pytest
from lb_stream_children_test import JAZZY, _ch_run, _ChHost, _ChLink, _ChProc
from lb_stream_law_test import _law_violations
from lb_stream_streamer_test import OPEN
from livebench.stream.robot import children, ros_reader, sources
from solus_api.livebench.robot_link.link_types import StreamerDefs, StreamerOffered

ROBOT_DIR = Path(sources.__file__).resolve().parent
# the reader's spies and the scratch home, shared with the children's tests (fixtures by name)
spawned, killed, ch_home = lb_children.spawned, lb_children.killed, lb_children.ch_home


class _SoClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class _SoFakeSocket:
    """A datagram socket the test fills; sending on it fails the test."""

    def __init__(self, family: int = socket.AF_INET, *_args: Any) -> None:
        self.family = family
        self.queue: list[tuple[bytes, Any]] = []
        self.bound: Any = None
        self.options: list[tuple[int, int, int]] = []
        self.closed = False
        self.fail: OSError | None = None

    def bind(self, address: Any) -> None:
        self.bound = address

    def setsockopt(self, level: int, name: int, value: int) -> None:
        self.options.append((level, name, value))

    def setblocking(self, _flag: bool) -> None:
        return None

    def fileno(self) -> int:
        return 999

    def recvfrom(self, _size: int) -> tuple[bytes, Any]:
        if self.fail is not None:
            raise self.fail
        if not self.queue:
            raise BlockingIOError
        return self.queue.pop(0)

    def recv(self, size: int) -> bytes:
        return self.recvfrom(size)[0]

    def send(self, *_args: Any) -> int:
        raise AssertionError("a source sent on its socket")

    sendto = sendall = send

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def free_port() -> Iterator[int]:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("127.0.0.1", 0))
    port = int(probe.getsockname()[1])
    probe.close()
    yield port


def _so_lib(link: _ChLink, clock: _SoClock, fake: _SoFakeSocket) -> sources.LibPort:
    return sources.LibPort(5, 40_000, link, clock, lambda: 7_000_000, lambda *a: fake)


def _so_line(device_id: Any = "arm", pad: int = 0) -> bytes:
    line = {"schema_version": 1, "device_id": device_id, "ts_us": 1, "values": {"a": 1.0}}
    if pad:
        line["units"] = {"a": "x" * pad}
    return json.dumps(line).encode() + b"\n"


# --- the telemetry library's port ------------------------------------------------------------


def test_the_library_port_binds_loopback_and_forwards_a_line_renamed(free_port: int) -> None:
    link = _ChLink()
    lib = sources.LibPort(5, free_port, link, _SoClock(), lambda: 7_000_000)
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        assert lib.sock.getsockname() == ("127.0.0.1", free_port)
        sender.sendto(_so_line(), ("127.0.0.1", free_port))
        for _ in range(100):
            lib.ready()
            if link.units:
                break
        ((channel, seq, producer_us, unit, flags),) = link.units
        assert (channel, seq, producer_us, flags) == (5, 0, 7_000_000, 0)
        assert json.loads(unit)["device_id"] == "/solus/lib/arm" and unit.endswith(b"\n")
    finally:
        sender.close()
        lib.close()
    assert lib.fileno() is None


def test_a_busy_port_is_refused(free_port: int) -> None:
    holder = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    holder.bind(("127.0.0.1", free_port))
    try:
        with pytest.raises(sources.SourceRefusedError) as refused:
            sources.LibPort(5, free_port, _ChLink(), _SoClock(), lambda: 0)
        assert refused.value.word == "port_busy"
    finally:
        holder.close()


@pytest.mark.parametrize(
    "datagram",
    [b"x" * (64 * 1024 + 1), b"[1]\n", b"{not json\n", b'{"device_id": NaN}\n',
     b'{"device_id": 3}\n', _so_line("bad name"), _so_line("a" * 501), b"\xff\xfe\n"],
)  # fmt: skip
def test_a_bad_line_is_dropped_and_counted(datagram: bytes) -> None:
    fake, link = _SoFakeSocket(), _ChLink()
    lib = _so_lib(link, _SoClock(), fake)
    fake.queue = [(datagram, ("127.0.0.1", 5000)), (_so_line(), ("127.0.0.1", 5000))]
    lib.ready()
    assert lib.refused == 1 and len(link.units) == 1
    assert json.loads(link.units[0][3])["device_id"] == "/solus/lib/arm"


def test_a_datagram_from_another_address_is_dropped() -> None:
    fake, link = _SoFakeSocket(), _ChLink()
    lib = _so_lib(link, _SoClock(), fake)
    fake.queue = [(_so_line(), ("10.0.0.5", 5000)), (_so_line(), ("127.0.0.2", 5000))]
    lib.ready()
    assert lib.refused == 2 and link.units == []
    assert fake.bound == ("127.0.0.1", 40_000)


def test_a_thousand_lines_in_a_second_forward_at_most_the_agreed_rate() -> None:
    fake, link, clock = _SoFakeSocket(), _ChLink(), _SoClock()
    lib = _so_lib(link, clock, fake)
    for i in range(1000):
        clock.now = 100.0 + i * 0.000_999
        fake.queue.append((_so_line(), ("127.0.0.1", 5000)))
        lib.ready()
    assert len(link.units) == sources.LIB_LINES_PER_S == 200
    assert link.drops["budget"] == 800 and link.ended is None


def test_big_lines_forward_at_most_the_agreed_bytes() -> None:
    fake, link, clock = _SoFakeSocket(), _ChLink(), _SoClock()
    lib = _so_lib(link, clock, fake)
    line = _so_line(pad=4000)
    for i in range(150):
        clock.now = 100.0 + i * 0.006
        fake.queue.append((line, ("127.0.0.1", 5000)))
        lib.ready()
    assert sum(len(u[3]) for u in link.units) <= sources.LIB_BYTES_PER_S
    assert len(link.units) == sources.LIB_BYTES_PER_S // len(link.units[0][3])
    assert link.drops["budget"] == 150 - len(link.units)


def test_a_failing_library_socket_ends_only_that_source() -> None:
    fake = _SoFakeSocket()
    lib = _so_lib(_ChLink(), _SoClock(), fake)
    fake.fail = OSError("gone")
    lib.ready()
    assert lib.ended == "died" and fake.closed and lib.fileno() is None


# --- CAN, read only --------------------------------------------------------------------------


def _so_classic(can_id: int, data: bytes) -> bytes:
    return struct.pack("=IB3x", can_id, len(data)) + data.ljust(8, b"\x00")


def _so_fd(can_id: int, length: int, flags: int = 1) -> bytes:
    return struct.pack("=IBB2x", can_id, length, flags) + bytes(64)


class _SoCanMaker:
    def __init__(self) -> None:
        self.made: list[_SoFakeSocket] = []
        self.calls: list[tuple[int, ...]] = []

    def __call__(self, *args: int) -> _SoFakeSocket:
        self.calls.append(args)
        self.made.append(_SoFakeSocket(*args))
        return self.made[-1]


def _so_can(link: _ChLink, clock: _SoClock, maker: _SoCanMaker) -> sources.CanReader:
    return sources.CanReader(4, "vcan0", link, clock, lambda: 9_000, maker)


def _so_batches(link: _ChLink) -> list[list[tuple[int, int, int, bytes]]]:
    out = []
    for _c, _seq, _us, unit, _flags in link.units:
        frames, at = [], 0
        while at < len(unit):
            can_id, length, flags = struct.unpack_from(">IBB", unit, at)
            frames.append((can_id, length, flags, unit[at + 6 : at + 6 + length]))
            at += 6 + length
        out.append(frames)
    return out


def test_can_is_opened_raw_bound_to_its_interface_and_never_sent_on() -> None:
    maker, link = _SoCanMaker(), _ChLink()
    can = _so_can(link, _SoClock(), maker)
    assert maker.calls == [(socket.PF_CAN, socket.SOCK_RAW, socket.CAN_RAW)]
    assert maker.made[0].bound == ("vcan0",)
    assert (socket.SOL_CAN_RAW, socket.CAN_RAW_FD_FRAMES, 1) in maker.made[0].options
    can.close()
    assert maker.made[0].closed


@pytest.mark.parametrize("iface", ["eth0", "can1234", "can0;x", "vcan", ""])
def test_an_interface_name_outside_the_grammar_is_refused(iface: str) -> None:
    maker = _SoCanMaker()
    with pytest.raises(sources.SourceRefusedError) as refused:
        sources.CanReader(4, iface, _ChLink(), _SoClock(), lambda: 0, maker)
    assert refused.value.word == "can_iface" and maker.calls == []


def test_frames_are_batched_up_to_32_a_datagram() -> None:
    maker, link = _SoCanMaker(), _ChLink()
    can = _so_can(link, _SoClock(), maker)
    maker.made[0].queue = [(_so_classic(0x100 + i, bytes([i]) * 3), None) for i in range(70)]
    while maker.made[0].queue:
        can.ready()
    batches = _so_batches(link)
    assert [len(b) for b in batches] == [32, 32, 6]
    assert batches[0][1] == (0x101, 3, 0, b"\x01\x01\x01")
    assert [u[1] for u in link.units] == [0, 1, 2] and {u[2] for u in link.units} == {9_000}


def test_fd_frames_fill_a_datagram_without_fragmenting_it() -> None:
    maker, link = _SoCanMaker(), _ChLink()
    can = _so_can(link, _SoClock(), maker)
    maker.made[0].queue = [(_so_fd(0x7FF, 64), None) for _ in range(20)]
    can.ready()
    batches = _so_batches(link)
    assert [len(b) for b in batches] == [16, 4]
    assert all(len(u[3]) <= sources.PAYLOAD_MAX for u in link.units)
    assert batches[0][0][:3] == (0x7FF, 64, 1 | 4)  # the kernel's flags and FD


@pytest.mark.parametrize("frame", [_so_fd(1, 65), struct.pack("=IB3x", 1, 9) + bytes(8), bytes(20)])
def test_a_frame_past_its_length_or_of_another_size_is_refused(frame: bytes) -> None:
    maker, link = _SoCanMaker(), _ChLink()
    can = _so_can(link, _SoClock(), maker)
    maker.made[0].queue = [(frame, None), (_so_classic(1, b"ok"), None)]
    can.ready()
    assert can.refused == 1 and [len(b) for b in _so_batches(link)] == [1]


def test_can_sends_at_most_its_agreed_datagrams_a_second() -> None:
    maker, link, clock = _SoCanMaker(), _ChLink(), _SoClock()
    can = _so_can(link, clock, maker)
    for i in range(600):
        clock.now = 100.0 + i * 0.0016
        maker.made[0].queue.append((_so_classic(1, b"x"), None))
        can.ready()
    assert len(link.units) == sources.CAN_DATAGRAMS_PER_S == 500
    assert link.drops["budget"] == 100 and link.ended is None


def test_can_sends_at_most_its_agreed_bytes_a_second(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources, "CAN_BYTES_PER_S", 10_000)
    maker, link, clock = _SoCanMaker(), _ChLink(), _SoClock()
    can = _so_can(link, clock, maker)
    for i in range(20):
        clock.now = 100.0 + i * 0.01
        maker.made[0].queue = [(_so_fd(1, 64), None) for _ in range(16)]
        can.ready()
    assert sum(len(u[3]) for u in link.units) <= 10_000
    assert link.drops["budget"] == 20 - len(link.units) > 0


def test_no_send_call_exists_on_the_can_path() -> None:
    text = (ROBOT_DIR / "sources.py").read_text()
    assert _law_violations("sources.py", text) == []
    offender = (
        "\nclass _Offender:\n    def f(self, make):\n"
        "        self.sock = make(socket.PF_CAN, socket.SOCK_RAW, socket.CAN_RAW)\n"
        "        self.sock.send(b'')\n"
    )
    assert "can_send" in _law_violations("sources.py", text + offender)


def test_a_can_socket_that_fails_ends_only_that_source() -> None:
    maker = _SoCanMaker()
    can = _so_can(_ChLink(), _SoClock(), maker)
    maker.made[0].fail = OSError("down")
    can.ready()
    assert can.ended == "died" and maker.made[0].closed and can.fileno() is None


def test_the_hello_lists_the_can_interfaces_present(tmp_path: Path) -> None:
    for name in ("can0", "vcan1", "eth0", "slcan12", "can1234", "lo"):
        (tmp_path / name).mkdir()
    assert sources.can_interfaces(str(tmp_path)) == ["can0", "slcan12", "vcan1"]
    assert sources.can_interfaces(str(tmp_path / "absent")) == []


# --- the part ---------------------------------------------------------------------------------


def _so_part(home: Path) -> tuple[sources.SourcesPart, _SoCanMaker]:
    part = sources.SourcesPart(_ChHost(home))
    maker = _SoCanMaker()
    part.make_socket = maker
    part.net_dir = str(home / "net")
    return part, maker


def test_the_part_answers_offer_and_defs_in_the_laptops_shapes(
    spawned: list[_ChProc], killed: list[Any], ch_home: Path
) -> None:
    _ChProc.script = [(ros_reader.RECORD_TOPICS, json.dumps({
        "topics": [["/joint_states", ["sensor_msgs/msg/JointState"], 1]], "ws": False,
    }).encode())]  # fmt: skip
    part, _maker = _so_part(ch_home)
    offered = part.answer({"op": "offer", "ros": JAZZY})
    StreamerOffered.model_validate(offered)
    assert offered["topics"][0]["topic"] == "/joint_states"
    for name, text in (("sensor_msgs/msg/JointState", "string[] name\n"), ("pkg/msg/X", None)):
        body = json.dumps({"type": name, "text": text}).encode()
        spawned[0].emit(ros_reader.RECORD_DEFINITION, body)
    defs = part.answer({"op": "defs", "types": ["sensor_msgs/msg/JointState", "pkg/msg/X"]})
    StreamerDefs.model_validate(defs)
    assert defs["defs"] == [
        {"type": "sensor_msgs/msg/JointState", "text": "string[] name\n"},
        {"type": "pkg/msg/X", "text": None},
    ]
    assert [line["op"] for line in spawned[0].heard()[0]] == ["topics", "defs"]
    part.close()


def test_a_reader_that_does_not_answer_is_ended_hung_and_the_offer_is_empty(
    spawned: list[_ChProc], killed: list[Any], ch_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sources, "OFFER_WAIT_S", 0.05)
    part, _maker = _so_part(ch_home)
    offered = part.answer({"op": "offer", "ros": JAZZY})
    assert offered == {"op": "offered", "topics": [], "refused": [], "workspace_used": False}
    assert part.reader is not None and part.reader.ended == "hung"
    defs = part.answer({"op": "defs", "types": ["pkg/msg/X"]})
    assert defs == {"op": "defs", "defs": [{"type": "pkg/msg/X", "text": None}]}
    part.close()


def test_a_refused_substitution_answers_an_empty_offer(
    spawned: list[_ChProc], ch_home: Path
) -> None:
    part, _maker = _so_part(ch_home)
    offered = part.answer({"op": "offer", "ros": {**JAZZY, "workspace": "/a/../b"}})
    assert offered["topics"] == [] and spawned == []


def test_open_takes_its_channels_and_refuses_what_it_cannot_open(
    spawned: list[_ChProc], ch_home: Path, free_port: int
) -> None:
    part, maker = _so_part(ch_home)
    want = [
        {"c": 1, "topic": "/a", "type": "pkg/msg/A", "kind": "numbers", "rate_hz": 5},
        {"c": 2, "topic": "/v", "type": "pkg/msg/V", "kind": "video", "rate_hz": 5},
    ]
    req = {**OPEN, "want": want, "can": [{"c": 3, "iface": "vcan0"}],
           "lib": {"c": 4, "port": free_port}}  # fmt: skip
    got = part.opened(req, _ChLink(), _ch_run(ch_home))
    assert got["video"] == [] and sorted(got["taken"]) == [3, 4]
    assert got["refused"] == [{"c": 1, "reason": "no_offer"}]  # no offer: no reader
    assert spawned == [] and len(part.fds()) == 2
    part.unlink()
    assert maker.made[0].closed and part.fds() == [] and part.lib is None


def test_every_stop_path_closes_can(spawned: list[_ChProc], ch_home: Path) -> None:
    part, maker = _so_part(ch_home)
    req = {**OPEN, "can": [{"c": 3, "iface": "vcan0"}, {"c": 5, "iface": "can1"}]}
    part.opened(req, _ChLink(), _ch_run(ch_home))
    part.opened(req, _ChLink(), _ch_run(ch_home))  # a new open ends the old sources
    assert [s.closed for s in maker.made] == [True, True, False, False]
    part.close()
    assert all(s.closed for s in maker.made)


def test_the_part_reads_only_its_own_descriptors(spawned: list[_ChProc], ch_home: Path) -> None:
    part, maker = _so_part(ch_home)
    link = _ChLink()
    part.opened({**OPEN, "can": [{"c": 3, "iface": "vcan0"}]}, link, _ch_run(ch_home))
    maker.made[0].queue = [(_so_classic(1, b"x"), None)]
    part.ready(12345)
    assert link.units == []
    part.ready(999)
    assert len(link.units) == 1 and part.counters() == {}
    part.close()


def test_the_facts_are_the_can_interfaces(ch_home: Path) -> None:
    part, _maker = _so_part(ch_home)
    (ch_home / "net" / "can0").mkdir(parents=True)
    assert part.facts() == {"can": ["can0"]}
    assert set(part.ops) == {"offer", "defs"}
    assert sources.stream_part(_ChHost(ch_home)).ops == part.ops


def test_sources_keeps_its_row_of_the_law() -> None:
    text = (ROBOT_DIR / "sources.py").read_text()
    assert _law_violations("sources.py", text) == []
    bad = "\ns = socket.socket()\ns.bind(('0.0.0.0', 9))\n"
    assert "socket: a bind address that is not loopback" in _law_violations(
        "sources.py", text + bad
    )
    assert children.STOP_WAIT_S == 2.0
