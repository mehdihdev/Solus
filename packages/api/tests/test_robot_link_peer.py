"""The fake robot computer of the robot link's tests (P10-10; spec 1.3, 1.4, 1.7, 1.8, 1.17).

The peer speaks every control message of 1.7 with the real wire and keys of P10-02, from a
script whose numbers, video units, scans and recordings come from fixtures, and misbehaves on
request. These tests drive it as the laptop would: records over its pipes, datagrams over a
connected loopback socket. Every peer is closed by its `async with`; every socket in `finally`.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import socket
import time
import zlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from robot_link_peer import (
    PEER_NONCE,
    PEER_SHA,
    VECTOR_DERIVATION,
    PeerSegment,
    RobotLinkPeer,
    default_peer_script,
)
from solus_api.livebench.robot_link.link_keys import (
    LinkDirection,
    LinkKeys,
    ReplayWindow,
    SendCounter,
    derive_link_keys,
)
from solus_api.livebench.robot_link.link_types import (
    CONTROL_RECORDS_PER_S,
    DATAGRAM_MAX,
    LINK_PROTO,
    RECV_BUFFER,
    STREAMER_LINE,
    LinkOpen,
    LinkRefusalError,
    StreamerHello,
    StreamerLine,
    WantCamera,
    WantCan,
    WantTopic,
)
from solus_api.livebench.robot_link.link_wire import (
    CONTROL_CHANNEL,
    FLAG_KEY_UNIT,
    FLAG_ZLIB,
    Datagram,
    DatagramSender,
    DatagramType,
    InnerHeader,
    RecordKind,
    open_datagram,
    open_plain,
    pack_echo,
    pack_hello,
    pack_record,
    read_record,
    unpack_echo_reply,
)

WAIT_S = 5.0
LINK_ID = VECTOR_DERIVATION["link_id"]
SALT = VECTOR_DERIVATION["laptop_salt"]
RUN = UUID("5011d0c0-ffee-4042-8000-000000000001")
VECTORS = Path(__file__).parent / "fixtures" / "robot_link" / "wire_vectors.json"


def _rpt_vector(name: str) -> dict[str, Any]:
    cases = json.loads(VECTORS.read_text())["cases"]
    found: dict[str, Any] = next(c for c in cases if c["name"] == name)
    return found


def _rpt_keys() -> LinkKeys:
    key = bytes.fromhex(VECTOR_DERIVATION["session_key"])
    return derive_link_keys(key, bytes.fromhex(LINK_ID), bytes.fromhex(SALT))


def _rpt_open_line(carrier: str = "udp") -> LinkOpen:
    joints = WantTopic(
        c=0, topic="/arm/joints", type="demo_msgs/msg/Joints", kind="numbers", rate_hz=50
    )
    scan = WantTopic(c=6, topic="/scan", type="demo_msgs/msg/Scan", kind="scan", rate_hz=10)
    return LinkOpen(
        link_id=LINK_ID,
        laptop_salt=SALT,
        carrier=carrier,  # type: ignore[arg-type]
        want=[joints, scan],
        cams=[WantCamera(c=5, dev="/dev/video0", width=640, height=480, fps=30)],
        can=[WantCan(c=9, iface="vcan0")],
    )


class _RptLaptop:
    """The laptop's end of the peer's pipes: records out, records in, each read bounded."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer

    async def hello(self) -> tuple[str, StreamerHello]:
        while True:
            line = await asyncio.wait_for(self.reader.readline(), WAIT_S)
            if line.startswith(LINK_PROTO.encode() + b" "):
                _proto, nonce, body = line.decode().rstrip("\n").split(" ", 2)
                return nonce, StreamerHello.model_validate_json(body)
            assert line, "the peer ended before its hello"

    async def send(self, line: dict[str, Any] | LinkOpen) -> None:
        body = line.model_dump_json() if isinstance(line, LinkOpen) else json.dumps(line)
        self.writer.write(pack_record(RecordKind.JSON, body.encode()))
        await asyncio.wait_for(self.writer.drain(), WAIT_S)

    async def record(self) -> tuple[RecordKind, bytes]:
        return await asyncio.wait_for(read_record(self.reader), WAIT_S)

    async def answer(self) -> StreamerLine:
        kind, body = await self.record()
        assert kind is RecordKind.JSON
        return STREAMER_LINE.validate_json(body)

    async def raw_answer(self) -> dict[str, Any]:
        kind, body = await self.record()
        assert kind is RecordKind.JSON
        found: dict[str, Any] = json.loads(body)
        return found

    async def eof(self) -> bool:
        return await asyncio.wait_for(self.reader.read(1), WAIT_S) == b""


@asynccontextmanager
async def _rpt_link(**changes: Any) -> AsyncIterator[tuple[RobotLinkPeer, _RptLaptop]]:
    async with RobotLinkPeer(default_peer_script(**changes)) as peer:
        reader, writer = await peer.laptop_streams()
        yield peer, _RptLaptop(reader, writer)


async def _rpt_opened(laptop: _RptLaptop, carrier: str = "udp") -> StreamerLine:
    await laptop.hello()
    await laptop.send(_rpt_open_line(carrier))
    return await laptop.answer()


def _rpt_udp_socket(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    sock.connect(("127.0.0.1", port))
    return sock


async def _rpt_recv(sock: socket.socket, timeout: float = WAIT_S) -> bytes:
    loop = asyncio.get_running_loop()
    return await asyncio.wait_for(loop.sock_recv(sock, RECV_BUFFER), timeout)


def _rpt_hello(sender: DatagramSender, port: int) -> bytes:
    payload = pack_hello(time.monotonic_ns(), port)
    return sender.datagram(DatagramType.HELLO, InnerHeader(CONTROL_CHANNEL), payload)


def _rpt_open_r2l(keys: LinkKeys, window: ReplayWindow, data: bytes) -> Datagram:
    return open_datagram(keys, LinkDirection.R2L, bytes.fromhex(LINK_ID), window, data)


async def _rpt_udp_ready(peer: RobotLinkPeer, sock: socket.socket) -> tuple[LinkKeys, ReplayWindow]:
    keys, window = _rpt_keys(), ReplayWindow()
    sender = DatagramSender(LinkDirection.L2R, bytes.fromhex(LINK_ID), keys)
    sock.send(_rpt_hello(sender, sock.getsockname()[1]))
    ack = _rpt_open_r2l(keys, window, await _rpt_recv(sock))
    assert ack.outer.type is DatagramType.ACK
    await peer.wait_udp_ready(WAIT_S)
    return keys, window


async def _rpt_read_segment(laptop: _RptLaptop, run: UUID, name: str, size: int) -> bytes:
    held = b""
    while len(held) < size:
        ask = {
            "op": "rec_read",
            "run": str(run),
            "name": name,
            "offset": len(held),
            "n": 512 * 1024,
        }
        await laptop.send(ask)
        part = await laptop.answer()
        assert part.op == "rec_data" and part.offset == len(held)
        data = base64.b64decode(part.data)
        assert hashlib.sha256(data).hexdigest() == part.sha256
        held += data
    return held


# --- the hello and every control answer ------------------------------------------------------
async def test_the_hello_follows_noise_with_the_nonce_and_lists_the_fixture_recordings() -> None:
    async with _rpt_link(noise=b"Welcome to the robot\nlast login: never\n") as (_peer, laptop):
        nonce, hello = await laptop.hello()
    assert nonce == PEER_NONCE
    assert hello.sha == PEER_SHA and hello.mode == "link" and hello.cipher == "chacha20poly1305"
    (left,) = hello.leftovers
    assert left.segments == 3 and left.complete
    assert left.bytes == sum(len(s.data) for s in default_peer_script().recordings[left.run])


async def test_the_hello_takes_overrides_and_pull_mode() -> None:
    async with _rpt_link(mode="pull", hello={"sha": "00" * 32, "extra": 1}) as (_peer, laptop):
        line = await asyncio.wait_for(laptop.reader.readline(), WAIT_S)
    body = json.loads(line.decode().split(" ", 2)[2])
    assert body["mode"] == "pull" and body["sha"] == "00" * 32 and body["extra"] == 1


async def test_offer_defs_open_ping_and_carrier_answers_pass_the_strict_models() -> None:
    ros = {"distro": "jazzy", "domain": 7, "rmw": None, "workspace": "/ws"}
    async with _rpt_link(clock_ahead_ns=300_000_000) as (peer, laptop):
        await laptop.hello()
        await laptop.send({"op": "offer", "ros": ros})
        offered = await laptop.answer()
        await laptop.send({"op": "defs", "types": ["demo_msgs/msg/Joints", "demo_msgs/msg/None"]})
        defs = await laptop.answer()
        await laptop.send(_rpt_open_line())
        opened = await laptop.answer()
        await laptop.send({"op": "hb"})
        before = time.time_ns()
        await laptop.send({"op": "ping"})
        pong = await laptop.answer()
        await laptop.send({"op": "carrier", "to": "ssh"})
        carrier = await laptop.answer()
        assert peer.stats.hb == 1 and peer.carrier == "ssh"
    assert offered.op == "offered" and offered.workspace_used and offered.topics
    assert defs.op == "defs" and [d.text is None for d in defs.defs] == [False, True]
    assert opened.op == "opened" and opened.session_key == VECTOR_DERIVATION["session_key"]
    assert opened.udp_port is not None and [v.c for v in opened.video] == [5]
    assert pong.op == "pong" and pong.time_ns - before >= 300_000_000
    assert carrier.op == "carrier" and carrier.to == "ssh"


async def test_recording_answers_and_counters_pass_the_strict_models() -> None:
    async with _rpt_link() as (peer, laptop):
        await _rpt_opened(laptop)
        await laptop.send({"op": "record", "run": str(RUN)})
        recording = await laptop.answer()
        await laptop.send({"op": "record", "run": str(RUN)})
        busy = await laptop.answer()
        await peer.send_counters()
        counters = await laptop.answer()
        await laptop.send({"op": "record_stop", "run": str(RUN)})
        recorded = await laptop.answer()
    assert recording.op == "recording" and recording.ok and recording.reason is None
    assert busy.op == "recording" and not busy.ok and busy.reason == "busy"
    assert counters.op == "counters" and counters.rec.state == "on" and counters.rec.run == RUN
    assert [e.c for e in counters.enc] == [5]
    assert recorded.op == "recorded" and recorded.run == RUN and recorded.stopped is None


async def test_a_scripted_refusal_answers_recording_not_ok() -> None:
    async with _rpt_link(record_refusal="disk") as (_peer, laptop):
        await _rpt_opened(laptop)
        await laptop.send({"op": "record", "run": str(RUN)})
        recording = await laptop.answer()
    assert recording.op == "recording" and not recording.ok and recording.reason == "disk"


async def test_a_run_is_listed_read_whole_and_removed_segment_by_segment() -> None:
    async with _rpt_link(mode="pull") as (peer, laptop):
        run, segments = next(iter(peer.script.recordings.items()))
        await laptop.hello()
        await laptop.send({"op": "rec_list", "run": str(run)})
        listed = await laptop.answer()
        assert listed.op == "rec_list" and listed.complete
        for seg, expect in zip(listed.segments, segments, strict=True):
            data = await _rpt_read_segment(laptop, run, seg.name, seg.size)
            assert data == expect.data and hashlib.sha256(data).hexdigest() == seg.sha256
            done = {"op": "rec_done", "run": str(run), "name": seg.name, "sha256": seg.sha256}
            await laptop.send(done)
            answer = await laptop.answer()
            assert answer.op == "rec_done" and answer.removed
        await laptop.send({"op": "rec_list", "run": str(run)})
        after = await laptop.answer()
    assert after.op == "rec_list" and after.segments == []


async def test_rec_done_with_another_digest_keeps_the_segment_and_rec_delete_removes_the_run() -> (
    None
):
    async with _rpt_link(mode="pull") as (peer, laptop):
        run = next(iter(peer.script.recordings))
        await laptop.hello()
        done = {"op": "rec_done", "run": str(run), "name": "000000.mcap", "sha256": "0" * 64}
        await laptop.send(done)
        kept = await laptop.answer()
        await laptop.send({"op": "rec_delete", "run": str(run)})
        deleted = await laptop.answer()
    assert kept.op == "rec_done" and not kept.removed
    assert deleted.op == "rec_deleted" and deleted.removed == 3


# --- hostile recordings ----------------------------------------------------------------------
@pytest.mark.parametrize("hostile", ["parent_name", "size_lies", "digest_lies"])
async def test_a_hostile_rec_list_lies_as_asked(hostile: str) -> None:
    async with _rpt_link(mode="pull", hostile_rec=hostile) as (peer, laptop):
        run, segments = next(iter(peer.script.recordings.items()))
        await laptop.hello()
        await laptop.send({"op": "rec_list", "run": str(run)})
        listed = await laptop.raw_answer()
    first, real = listed["segments"][0], segments[0].data
    if hostile == "parent_name":
        assert first["name"] == "../x"
        with pytest.raises(ValueError):
            STREAMER_LINE.validate_json(json.dumps(listed))
    elif hostile == "size_lies":
        assert first["size"] != len(real)
    else:
        assert first["sha256"] != hashlib.sha256(real).hexdigest()


@pytest.mark.parametrize("hostile", ["data_longer", "data_digest_lies"])
async def test_a_hostile_rec_data_lies_as_asked(hostile: str) -> None:
    ask = {"op": "rec_read", "name": "000000.mcap", "offset": 0, "n": 100}
    async with _rpt_link(mode="pull", hostile_rec=hostile) as (peer, laptop):
        run = next(iter(peer.script.recordings))
        await laptop.hello()
        await laptop.send({**ask, "run": str(run)})
        part = await laptop.answer()
    assert part.op == "rec_data"
    data = base64.b64decode(part.data)
    if hostile == "data_longer":
        assert len(data) > 100
    else:
        assert hashlib.sha256(data).hexdigest() != part.sha256


async def test_the_peer_drops_the_channel_at_the_scripted_offset() -> None:
    ask = {"op": "rec_read", "name": "000000.mcap", "offset": 0, "n": 4096}
    async with _rpt_link(mode="pull", cut_rec_at=1000) as (peer, laptop):
        run = next(iter(peer.script.recordings))
        await laptop.hello()
        await laptop.send({**ask, "run": str(run)})
        part = await laptop.answer()
        assert part.op == "rec_data" and len(base64.b64decode(part.data)) == 1000
        assert await laptop.eof()
        assert await peer.wait_ended(WAIT_S) == "dropped"


async def test_a_segment_the_robot_does_not_hold_answers_an_error_and_ends() -> None:
    ask = {"op": "rec_read", "run": str(RUN), "name": "000009.mcap", "offset": 0, "n": 1}
    async with _rpt_link(mode="pull") as (peer, laptop):
        await laptop.hello()
        await laptop.send(ask)
        error = await laptop.answer()
        assert error.op == "error" and error.code == "no_segment"
        assert await laptop.eof() and await peer.wait_ended(WAIT_S) == "error"


# --- ends --------------------------------------------------------------------------------------
async def test_a_laptop_line_off_its_model_gets_an_error_and_the_peer_ends() -> None:
    async with _rpt_link() as (peer, laptop):
        await laptop.hello()
        await laptop.send({"op": "ping", "extra": 1})
        error = await laptop.answer()
        assert error.op == "error" and error.code == "protocol"
        assert await laptop.eof() and await peer.wait_ended(WAIT_S) == "protocol"


async def test_bye_ends_the_peer_and_the_laptop_reads_eof() -> None:
    async with _rpt_link() as (peer, laptop):
        await _rpt_opened(laptop)
        await laptop.send({"op": "bye"})
        assert await peer.wait_ended(WAIT_S) == "bye"
        assert await laptop.eof()
        assert (await peer.wait_line("bye", WAIT_S)).op == "bye"


async def test_send_error_writes_its_code_then_ends() -> None:
    async with _rpt_link() as (peer, laptop):
        await laptop.hello()
        await peer.send_error("disk")
        error = await laptop.answer()
        assert error.op == "error" and error.code == "disk" and await laptop.eof()


async def test_the_run_limit_ends_a_forgotten_peer() -> None:
    async with _rpt_link(run_limit_s=0.05) as (peer, laptop):
        await laptop.hello()
        assert await peer.wait_ended(WAIT_S) == "run_limit"
        assert await laptop.eof()


async def test_aclose_closes_the_udp_socket_and_is_idempotent() -> None:
    async with _rpt_link() as (peer, laptop):
        opened = await _rpt_opened(laptop)
        assert opened.op == "opened" and opened.udp_port is not None
    await peer.aclose()
    assert peer.end_reason == "closed" and peer.udp_closed


# --- datagrams ---------------------------------------------------------------------------------
async def test_an_authenticated_hello_from_the_sealed_port_is_acked_and_data_follows() -> None:
    async with _rpt_link() as (peer, laptop):
        opened = await _rpt_opened(laptop)
        assert opened.op == "opened" and opened.udp_port is not None
        sock = _rpt_udp_socket(opened.udp_port)
        try:
            keys, window = await _rpt_udp_ready(peer, sock)
            assert await peer.stream_script() == 4
            got = [_rpt_open_r2l(keys, window, await _rpt_recv(sock)) for _ in range(4)]
            # the hello took the laptop's counter 1: the echo goes on from 2
            echo = DatagramSender(LinkDirection.L2R, bytes.fromhex(LINK_ID), keys, SendCounter(2))
            payload = pack_echo(7)
            sock.send(echo.datagram(DatagramType.ECHO, InnerHeader(CONTROL_CHANNEL), payload))
            reply = _rpt_open_r2l(keys, window, await _rpt_recv(sock))
        finally:
            sock.close()
    by_channel = {d.inner.channel: d for d in got}
    assert sorted(by_channel) == [0, 5, 6, 9]
    assert by_channel[0].payload == bytes.fromhex(_rpt_vector("data_numbers")["payload"])
    assert by_channel[5].inner.flags == FLAG_KEY_UNIT
    assert by_channel[6].inner.flags == FLAG_ZLIB and zlib.decompress(by_channel[6].payload)
    assert reply.outer.type is DatagramType.ECHO_REPLY
    assert unpack_echo_reply(reply.payload)[0] == 7
    assert peer.stats.sent_udp == 6 and peer.stats.acks == 1


async def test_a_hello_sealing_another_port_gets_no_ack_and_is_counted() -> None:
    async with _rpt_link() as (peer, laptop):
        opened = await _rpt_opened(laptop)
        assert opened.op == "opened" and opened.udp_port is not None
        sock = _rpt_udp_socket(opened.udp_port)
        try:
            keys, window = _rpt_keys(), ReplayWindow()
            sender = DatagramSender(LinkDirection.L2R, bytes.fromhex(LINK_ID), keys)
            port = sock.getsockname()[1]
            sock.send(_rpt_hello(sender, port + 1 if port < 65_535 else port - 1))
            sock.send(_rpt_hello(sender, port))
            ack = _rpt_open_r2l(keys, window, await _rpt_recv(sock))
        finally:
            sock.close()
    assert ack.outer.counter == 1 and peer.stats.drops_port == 1 and peer.stats.acks == 1


async def test_a_datagram_from_another_host_than_the_ssh_client_is_rejected() -> None:
    async with _rpt_link(laptop_host="127.0.0.3") as (peer, laptop):
        opened = await _rpt_opened(laptop)
        assert opened.op == "opened" and opened.udp_port is not None
        sock = _rpt_udp_socket(opened.udp_port)
        try:
            sender = DatagramSender(LinkDirection.L2R, bytes.fromhex(LINK_ID), _rpt_keys())
            sock.send(_rpt_hello(sender, sock.getsockname()[1]))
            await peer.wait_stat("rejected", 1, WAIT_S)
        finally:
            sock.close()
    assert peer.stats.acks == 0


async def test_data_before_the_first_hello_is_dropped_not_sent() -> None:
    async with _rpt_link() as (peer, laptop):
        await _rpt_opened(laptop)
        assert await peer.send_unit(0, b"\x01\x02") == 1
    assert peer.stats.drops_queue == 1 and peer.stats.sent == 0


async def test_the_first_data_datagram_on_ssh_equals_the_golden_vector() -> None:
    case = _rpt_vector("data_numbers")
    async with _rpt_link() as (peer, laptop):
        await _rpt_opened(laptop, "ssh")
        payload = bytes.fromhex(case["payload"])
        await peer.send_unit(0, payload, producer_us=case["inner"]["producer_us"])
        kind, body = await laptop.record()
    assert kind is RecordKind.DATAGRAM and body == bytes.fromhex(case["datagram_hex"])


async def test_a_robot_without_a_cipher_sends_plain_records_and_opens_no_udp() -> None:
    async with _rpt_link(cipher="none") as (peer, laptop):
        opened = await _rpt_opened(laptop)
        await peer.stream_script()
        records = [await laptop.record() for _ in range(4)]
    assert opened.op == "opened" and opened.udp_port is None and peer.udp_closed
    assert {kind for kind, _ in records} == {RecordKind.PLAIN}
    window, link_id = ReplayWindow(), bytes.fromhex(LINK_ID)
    plain = [open_plain(LinkDirection.R2L, link_id, window, body) for _, body in records]
    assert sorted(d.inner.channel for d in plain) == [0, 5, 6, 9]


async def test_a_large_unit_is_fragmented_and_an_incomplete_one_never_completes() -> None:
    keys, window = _rpt_keys(), ReplayWindow()
    async with _rpt_link() as (peer, laptop):
        await _rpt_opened(laptop, "ssh")
        await peer.send_unit(5, bytes(3000), flags=FLAG_KEY_UNIT)
        await peer.send_incomplete(5, 4)
        got = [_rpt_open_r2l(keys, window, (await laptop.record())[1]).inner for _ in range(6)]
    assert [(i.channel_seq, i.frag_index, i.frag_count) for i in got] == [
        (0, 0, 3), (0, 1, 3), (0, 2, 3), (1, 0, 4), (1, 1, 4), (1, 2, 4),
    ]  # fmt: skip


async def test_a_burst_sends_a_channel_past_its_agreed_rate() -> None:
    keys, window = _rpt_keys(), ReplayWindow()
    async with _rpt_link() as (peer, laptop):
        await _rpt_opened(laptop, "ssh")
        assert await peer.burst(0, 120) == 120
        records = [(await laptop.record())[1] for _ in range(120)]
    seqs = [_rpt_open_r2l(keys, window, body).inner.channel_seq for body in records]
    assert seqs == list(range(120))


# --- misbehaviour ------------------------------------------------------------------------------
async def test_a_wrong_key_seals_what_the_issued_key_cannot_open() -> None:
    async with _rpt_link(wrong_key=True) as (peer, laptop):
        await _rpt_opened(laptop, "ssh")
        await peer.send_unit(0, b"\x01")
        _kind, body = await laptop.record()
    with pytest.raises(LinkRefusalError) as refused:
        _rpt_open_r2l(_rpt_keys(), ReplayWindow(), body)
    assert refused.value.reason == "tag"


async def test_replayed_and_forged_datagrams_are_refused_and_move_nothing() -> None:
    keys, window = _rpt_keys(), ReplayWindow()
    async with _rpt_link() as (peer, laptop):
        await _rpt_opened(laptop, "ssh")
        await peer.send_unit(0, b"\x01")
        await peer.send_unit(0, b"\x02")
        good = [(await laptop.record())[1] for _ in range(2)]
        assert await peer.replay(2) == 2
        assert await peer.forge(2) == 2
        bad = [(await laptop.record())[1] for _ in range(4)]
        await peer.send_unit(0, b"\x03")
        after = (await laptop.record())[1]
    assert [_rpt_open_r2l(keys, window, d).payload for d in good] == [b"\x01", b"\x02"]
    reasons = []
    for data in bad:
        with pytest.raises(LinkRefusalError) as refused:
            _rpt_open_r2l(keys, window, data)
        reasons.append(refused.value.reason)
    assert reasons == ["replay", "replay", "tag", "tag"]
    assert _rpt_open_r2l(keys, window, after).payload == b"\x03"


async def test_a_flood_and_an_oversize_datagram_reach_the_laptop_and_are_refused() -> None:
    async with _rpt_link() as (peer, laptop):
        opened = await _rpt_opened(laptop)
        assert opened.op == "opened" and opened.udp_port is not None
        sock = _rpt_udp_socket(opened.udp_port)
        try:
            keys, window = await _rpt_udp_ready(peer, sock)
            assert await peer.flood(50) == 50
            flood = [await _rpt_recv(sock) for _ in range(50)]
            await peer.send_oversize()
            oversize = await _rpt_recv(sock)
        finally:
            sock.close()
    assert len(oversize) == DATAGRAM_MAX + 1
    for data in [*flood, oversize]:
        with pytest.raises(LinkRefusalError):
            _rpt_open_r2l(keys, window, data)


async def test_the_flood_is_the_same_bytes_for_the_same_seed() -> None:
    async def flood_bytes() -> list[bytes]:
        async with _rpt_link(seed=11) as (peer, laptop):
            await _rpt_opened(laptop, "ssh")
            await peer.flood(3)
            return [(await laptop.record())[1] for _ in range(3)]

    assert await flood_bytes() == await flood_bytes()


async def test_control_records_of_one_mib_stream_past_the_records_budget() -> None:
    count = CONTROL_RECORDS_PER_S + 1
    async with _rpt_link() as (peer, laptop):
        await laptop.hello()
        sending = asyncio.create_task(peer.flood_control(count))
        try:
            sizes = [len((await laptop.record())[1]) for _ in range(count)]
        finally:
            await asyncio.wait_for(sending, WAIT_S)
    assert sizes == [1024 * 1024] * count


# --- the default script's fixtures ---------------------------------------------------------------
def test_the_default_script_takes_its_units_and_recordings_from_fixtures() -> None:
    script = default_peer_script()
    assert script.units["numbers"] == bytes.fromhex(_rpt_vector("data_numbers")["payload"])
    assert script.units["video"] == bytes.fromhex(_rpt_vector("key_unit")["payload"])
    assert script.units["scan"] == bytes.fromhex(_rpt_vector("compressed_scan")["payload"])
    mcap_path = Path(__file__).parent / "fixtures" / "recordings" / "bench_mcap_plain.mcap"
    (segments,) = script.recordings.values()
    assert b"".join(s.data for s in segments) == mcap_path.read_bytes()
    assert [s.name for s in segments] == ["000000.mcap", "000001.mcap", "000002.mcap"]
    assert "data=" not in repr(PeerSegment("000000.mcap", b"x"))


def test_no_product_module_imports_the_peer() -> None:
    root = Path(__file__).resolve().parents[3]
    trees = [root / "packages" / "api" / "src", root / "livebench" / "src"]
    found = [p for t in trees for p in t.rglob("*.py") if "robot_link_peer" in p.read_text("utf-8")]
    assert found == []
