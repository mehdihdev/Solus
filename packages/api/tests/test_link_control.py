"""The laptop's control client of a robot link (P10-09; spec 1.5, 1.7, 1.8 "Ending", 1.4).

Every line from the robot is untrusted: the hello is read after bounded login noise and before
the laptop writes a byte, every record passes its strict model, the J records pass a token
bucket before parsing (large ones parsed off the loop), and a line off its model ends the link
with a fixed word. The session key goes straight into the key derivation and is never seen in
a log, an exception or a `repr`. Every end path closes stdin, kills the group after the grace,
and every task the client started is ended. The robot is the P10-10 peer over OS pipes, or a
bare pair of pipes where the test must write exactly what a robot writes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import threading
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from robot_link_peer import (
    PEER_NONCE,
    PEER_SHA,
    VECTOR_DERIVATION,
    RobotLinkPeer,
    default_peer_script,
)
from solus_api.core.logging import _ConsoleFormatter
from solus_api.livebench.robot_link import link_control, link_keys
from solus_api.livebench.robot_link.link_control import (
    END_GRACE_S,
    LinkAsk,
    LinkControl,
    LinkEndedError,
)
from solus_api.livebench.robot_link.link_keys import LinkDirection, LinkKeys, ReplayWindow
from solus_api.livebench.robot_link.link_types import (
    CONTROL_LINE_MAX,
    HEARTBEAT_EVERY_S,
    LINK_PROTO,
    PINGS,
    LinkSignal,
    StreamerCounters,
    StreamerPong,
    WantTopic,
)
from solus_api.livebench.robot_link.link_wire import (
    DatagramType,
    RecordKind,
    open_datagram,
    pack_record,
    read_record,
)

WAIT_S = 5.0
GRACE_S = 0.2
VECTOR_KEY = VECTOR_DERIVATION["session_key"]
VECTOR_LINK = VECTOR_DERIVATION["link_id"]
VECTOR_SALT = VECTOR_DERIVATION["laptop_salt"]
SECRETS = (VECTOR_KEY, VECTOR_SALT, VECTOR_DERIVATION["k_r2l"], VECTOR_DERIVATION["k_l2r"])
JOINTS = WantTopic(
    c=0, topic="/arm/joints", type="demo_msgs/msg/Joints", kind="numbers", rate_hz=50
)
COUNTERS: dict[str, Any] = {
    "op": "counters", "sent": 0, "sent_udp": 0, "sent_ssh": 0,
    "drops": {"queue": 0, "budget": 0, "reader": 0},
    "rec": {"state": "off", "run": None, "bytes": 0, "reason": None}, "enc": [],
}  # fmt: skip


# --- the processes the client drives ---------------------------------------------------------
class _PeerProcess:
    """The peer's pipes as the ssh process: `wait` ends when the peer ended; kills are counted."""

    def __init__(
        self, peer: RobotLinkPeer, stdout: asyncio.StreamReader, stdin: asyncio.StreamWriter
    ) -> None:
        self.peer = peer
        self.stdout = stdout
        self.stdin = stdin
        self.kills: list[float] = []

    async def wait(self) -> object:
        return await self.peer.wait_ended(WAIT_S * 4)

    def kill_group(self) -> None:
        self.kills.append(time.monotonic())


class _PipeRobot:
    """A robot made of two OS pipes: the test writes its stdout and reads what the laptop wrote."""

    def __init__(self) -> None:
        self.kills: list[float] = []
        self.exited = asyncio.Event()
        self._transports: list[asyncio.BaseTransport] = []

    async def start(self) -> None:
        out_r, out_w = os.pipe()
        in_r, in_w = os.pipe()
        self.stdout = await self._reader(out_r)
        self.stdin = await self._writer(in_w)
        self.robot_in = await self._reader(in_r)
        self.robot_out = await self._writer(out_w)

    async def _reader(self, fd: int) -> asyncio.StreamReader:
        reader = asyncio.StreamReader(limit=CONTROL_LINE_MAX + 64)
        loop = asyncio.get_running_loop()
        pipe = open(fd, "rb", buffering=0)  # noqa: SIM115 - the transport owns and closes it
        transport, _ = await loop.connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(reader), pipe
        )
        self._transports.append(transport)
        return reader

    async def _writer(self, fd: int) -> asyncio.StreamWriter:
        loop = asyncio.get_running_loop()
        protocol = asyncio.StreamReaderProtocol(asyncio.StreamReader())
        pipe = open(fd, "wb", buffering=0)  # noqa: SIM115 - the transport owns and closes it
        transport, _ = await loop.connect_write_pipe(lambda: protocol, pipe)
        self._transports.append(transport)
        return asyncio.StreamWriter(transport, protocol, None, loop)

    async def wait(self) -> object:
        return await self.exited.wait()

    def kill_group(self) -> None:
        self.kills.append(time.monotonic())

    async def say(self, data: bytes) -> None:
        self.robot_out.write(data)
        await asyncio.wait_for(self.robot_out.drain(), WAIT_S)

    async def aclose(self) -> None:
        for transport in self._transports:
            if not isinstance(transport, asyncio.WriteTransport):
                transport.close()
            elif transport.get_write_buffer_size() or not transport.is_closing():
                transport.abort()  # a closing transport with data left would wait forever
        await asyncio.sleep(0)


class _FakeTime:
    """A clock the client's sleeps move. A heartbeat-long sleep waits for the test's `beat()`."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []
        self._beats = asyncio.Semaphore(0)

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        if seconds >= HEARTBEAT_EVERY_S:
            await self._beats.acquire()
        self.now += seconds
        await asyncio.sleep(0)

    def beat(self) -> None:
        self._beats.release()


def _lct_hello(nonce: str = PEER_NONCE, sha: str = PEER_SHA) -> bytes:
    body = {
        "v": 1, "sha": sha, "mode": "link", "py": [3, 12, 3], "time_ns": time.time_ns(),
        "mono_ns": time.monotonic_ns(), "cipher": "chacha20poly1305", "distros": [],
        "encoders": {"h264": None, "vp8": False, "jpeg": False}, "cams": [], "can": [],
        "disk_free": 0, "rec_used": 0, "leftovers": [],
    }  # fmt: skip
    return f"{LINK_PROTO} {nonce} {json.dumps(body)}\n".encode()


def _lct_big_counters() -> bytes:
    """A VALID counters line of exactly `CONTROL_LINE_MAX` bytes (JSON whitespace pads it)."""
    body = json.dumps(COUNTERS).encode()
    return pack_record(RecordKind.JSON, body[:-1] + b" " * (CONTROL_LINE_MAX - len(body)) + b"}")


@asynccontextmanager
async def _lct_link(
    **changes: Any,
) -> AsyncIterator[tuple[RobotLinkPeer, LinkControl, _PeerProcess]]:
    sha = changes.pop("launched_sha", PEER_SHA)
    nonce = changes.pop("launched_nonce", PEER_NONCE)
    extra = {k: changes.pop(k) for k in ("clock", "sleep") if k in changes}
    async with RobotLinkPeer(default_peer_script(**changes)) as peer:
        reader, writer = await peer.laptop_streams()
        process = _PeerProcess(peer, reader, writer)
        control = LinkControl(process, nonce=nonce, sha=sha, grace_s=GRACE_S, **extra)
        try:
            yield peer, control, process
        finally:
            await control.aclose()


@asynccontextmanager
async def _lct_pipes(**kwargs: Any) -> AsyncIterator[tuple[_PipeRobot, LinkControl]]:
    robot = _PipeRobot()
    await robot.start()
    control = LinkControl(robot, nonce=PEER_NONCE, sha=PEER_SHA, grace_s=GRACE_S, **kwargs)
    try:
        yield robot, control
    finally:
        await control.aclose()
        await robot.aclose()


async def _lct_ended(control: LinkControl) -> str:
    return await asyncio.wait_for(control.wait_ended(), WAIT_S)


# --- the hello ---------------------------------------------------------------------------------
async def test_the_hello_after_noise_is_read_and_nothing_is_written_before_it() -> None:
    async with _lct_pipes() as (robot, control):
        starting = asyncio.create_task(control.start())
        await robot.say(b"Welcome to the robot\nlast login: never\n")
        with pytest.raises(TimeoutError):  # nothing reached the robot's stdin before the hello
            await asyncio.wait_for(robot.robot_in.read(1), 0.2)
        assert not starting.done()
        await robot.say(_lct_hello())
        hello = await asyncio.wait_for(starting, WAIT_S)
    assert hello.sha == PEER_SHA and hello.cipher == "chacha20poly1305"


async def test_the_peers_hello_after_its_noise_starts_the_link() -> None:
    async with _lct_link(noise=b"motd line one\nmotd line two\n") as (_peer, control, _process):
        hello = await control.start()
        assert control.hello == hello and hello.mode == "link"
        assert control.ended is None


async def test_a_hello_with_another_nonce_ends_the_link_protocol() -> None:
    async with _lct_link(launched_nonce="00" * 16) as (_peer, control, process):
        with pytest.raises(LinkEndedError) as raised:
            await control.start()
        assert raised.value.reason == "protocol" and str(raised.value) == "protocol"
        assert control.ended == "protocol" and process.kills


async def test_a_hello_of_another_streamer_ends_the_link_streamer_mismatch() -> None:
    async with _lct_link(sha="ab" * 32) as (_peer, control, _process):
        with pytest.raises(LinkEndedError) as raised:
            await control.start()
    assert raised.value.reason == "streamer_mismatch"


async def test_a_hello_in_another_mode_than_launched_ends_the_link() -> None:
    async with _lct_link(mode="pull") as (_peer, control, _process):
        with pytest.raises(LinkEndedError) as raised:
            await control.start()
    assert raised.value.reason == "protocol"


async def test_a_hello_after_more_than_64_kib_of_noise_ends_the_link() -> None:
    noise = (b"n" * 1023 + b"\n") * 65
    async with _lct_link(noise=noise) as (_peer, control, _process):
        with pytest.raises(LinkEndedError) as raised:
            await control.start()
    assert raised.value.reason == "protocol"


async def test_a_hello_that_never_comes_ends_the_link_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(link_control, "HANDSHAKE_S", 0.2)
    async with _lct_pipes() as (robot, control):
        with pytest.raises(LinkEndedError) as raised:
            await control.start()
        assert raised.value.reason == "timeout" and robot.kills


# --- every robot line through its strict model ---------------------------------------------
@pytest.mark.parametrize(
    "line",
    [
        {**COUNTERS, "pad": "x"},  # an extra key
        {**COUNTERS, "enc": [{"c": 0, "cpu_pct": 1.0, "fps": 1.0}] * 5},  # a list past its bound
        {"op": "rec_list", "run": "5011d0c0-ffee-4042-8000-00000000f00d", "complete": True,
         "segments": [{"name": "../x", "size": 1, "sha256": "ab" * 32}]},  # a name off grammar
        {"op": "offered", "topics": [{"topic": "/a b", "type": "t/msg/T", "pubs": 1}],
         "refused": [], "workspace_used": False},  # a topic off its grammar
        {"op": "launch_rockets"},  # no such line
    ],
    ids=["extra_key", "list_past_bound", "segment_name", "topic_name", "unknown_op"],
)  # fmt: skip
async def test_a_robot_line_off_its_model_ends_the_link_protocol(line: dict[str, Any]) -> None:
    async with _lct_link() as (peer, control, _process):
        await control.start()
        await peer.send_line(line)
        assert await _lct_ended(control) == "protocol"


async def test_a_record_of_an_unknown_kind_ends_the_link_protocol() -> None:
    async with _lct_pipes() as (robot, control):
        starting = asyncio.create_task(control.start())
        await robot.say(_lct_hello() + b"Z\x00\x00\x00\x01x")
        await asyncio.wait_for(starting, WAIT_S)
        assert await _lct_ended(control) == "protocol"


async def test_a_stream_that_ends_inside_a_record_or_between_records_is_eof() -> None:
    """P10 record defect 4: a cut ssh connection is the channel's end (`eof`), wherever it falls;
    never `protocol` (which a pull reads as the robot's refusal)."""
    async with _lct_pipes() as (robot, control):
        starting = asyncio.create_task(control.start())
        await robot.say(_lct_hello() + pack_record(RecordKind.JSON, b"{}")[:4])
        await asyncio.wait_for(starting, WAIT_S)
        robot.robot_out.close()
        assert await _lct_ended(control) == "eof"
    async with _lct_link() as (peer, control, _process):
        await control.start()
        await peer.drop_channel()
        assert await _lct_ended(control) == "eof"


async def test_an_answer_no_one_asked_for_is_dropped_and_counted() -> None:
    async with _lct_link() as (peer, control, _process):
        await control.start()
        await peer.send_line({"op": "pong", "time_ns": 1})
        async with asyncio.timeout(WAIT_S):
            while not control.unsolicited:
                await asyncio.sleep(0.005)
        pong = await control.ask(LinkSignal(op="ping"), StreamerPong)
        assert pong.op == "pong" and control.unsolicited == 1 and control.ended is None


async def test_pings_answer_eight_samples_in_laptop_and_robot_time() -> None:
    async with _lct_link() as (_peer, control, _process):
        await control.start()
        samples = await control.pings()
    assert len(samples) == PINGS
    assert all(s.t1 <= s.t4 and s.t2 == s.t3 for s in samples)


# --- the key exchange ------------------------------------------------------------------------
def _lct_known_randoms(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    asked: list[int] = []

    def token_bytes(n: int | None = None) -> bytes:
        asked.append(n or 0)
        return bytes.fromhex(VECTOR_LINK if n == 8 else VECTOR_SALT)

    monkeypatch.setattr(secrets, "token_bytes", token_bytes)
    return asked


async def test_open_carries_link_id_and_salt_from_secrets_and_keys_derive_from_the_session_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _lct_known_randoms(monkeypatch)
    derived: list[tuple[bytes, bytes, bytes]] = []
    real = link_keys.derive_link_keys

    def spy(key: bytes | bytearray, link_id: bytes, salt: bytes | bytearray) -> LinkKeys:
        if isinstance(key, bytearray):  # the laptop's call (the peer derives from bytes)
            derived.append((bytes(key), bytes(link_id), bytes(salt)))
        return real(key, link_id, salt)

    monkeypatch.setattr(link_keys, "derive_link_keys", spy)
    got: list[tuple[bytes, bool]] = []
    async with _lct_link() as (peer, control, _process):
        control.on_datagram = lambda body, plain: got.append((body, plain))
        await control.start()
        opened = await control.open_link(LinkAsk(want=(JOINTS,)), "ssh")
        line = await peer.wait_line("open", WAIT_S)
        await peer.stream_script()
        async with asyncio.timeout(WAIT_S):
            while not got:
                await asyncio.sleep(0.01)
        assert opened.keys is not None
        sealed = open_datagram(opened.keys, LinkDirection.R2L, opened.link_id, ReplayWindow(),
                               got[0][0])  # fmt: skip
    assert asked == [8, 32]
    assert line.op == "open" and (line.link_id, line.laptop_salt) == (VECTOR_LINK, VECTOR_SALT)
    assert line.carrier == "ssh" and opened.udp_port is None
    assert derived == [(bytes.fromhex(VECTOR_KEY), bytes.fromhex(VECTOR_LINK),
                        bytes.fromhex(VECTOR_SALT))]  # fmt: skip
    assert sealed.outer.type is DatagramType.DATA and got[0][1] is False


async def test_open_draws_new_randoms_for_each_link() -> None:
    lines = []
    for _ in range(2):
        async with _lct_link() as (peer, control, _process):
            await control.start()
            await control.open_link(LinkAsk(want=(JOINTS,)), "udp")
            lines.append(await peer.wait_line("open", WAIT_S))
    ids = {(line.link_id, line.laptop_salt) for line in lines if line.op == "open"}
    assert len(ids) == 2 and (VECTOR_LINK, VECTOR_SALT) not in ids


async def test_a_robot_without_a_cipher_gives_no_keys_and_plain_records_flagged() -> None:
    got: list[tuple[bytes, bool]] = []
    async with _lct_link(cipher="none") as (peer, control, _process):
        control.on_datagram = lambda body, plain: got.append((body, plain))
        await control.start()
        opened = await control.open_link(LinkAsk(want=(JOINTS,)), "ssh")
        await peer.stream_script()
        async with asyncio.timeout(WAIT_S):
            while not got:
                await asyncio.sleep(0.01)
    assert opened.keys is None and got[0][1] is True


async def test_a_udp_port_on_an_ssh_open_ends_the_link_protocol() -> None:
    def tamper(line: dict[str, Any]) -> dict[str, Any]:
        return {**line, "udp_port": 40000} if line["op"] == "opened" else line

    async with _lct_link(tamper=tamper) as (_peer, control, _process):
        await control.start()
        with pytest.raises(LinkEndedError) as raised:
            await control.open_link(LinkAsk(want=(JOINTS,)), "ssh")
    assert raised.value.reason == "protocol"


async def test_the_key_bytes_appear_in_no_log_exception_or_repr(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    _lct_known_randoms(monkeypatch)
    texts: list[str] = []
    async with _lct_link() as (peer, control, _process):
        await control.start()
        opened = await control.open_link(LinkAsk(want=(JOINTS,)), "udp")
        texts += [repr(control), repr(opened), repr(opened.keys), str(opened)]
        await peer.send_line({"op": "opened", "session_key": VECTOR_KEY, "extra": 1})
        assert await _lct_ended(control) == "protocol"
        with pytest.raises(LinkEndedError) as raised:
            await control.ask(LinkSignal(op="ping"), StreamerPong)
        texts += [str(raised.value), repr(raised.value)]
    texts.append(caplog.text)
    for secret in SECRETS:
        assert all(secret not in text and str(bytes.fromhex(secret)) not in text for text in texts)


# --- the budget of J records ---------------------------------------------------------------
async def test_a_flood_of_one_mib_records_ends_over_budget_off_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parsed_off_loop: list[bool] = []
    real = link_control._lc_parse

    def spy(body: bytes) -> Any:
        parsed_off_loop.append(threading.current_thread() is not threading.main_thread())
        return real(body)

    monkeypatch.setattr(link_control, "_lc_parse", spy)
    fake = _FakeTime()
    lags: list[float] = []

    async def probe() -> None:
        while True:
            start = time.perf_counter()
            await asyncio.sleep(0.005)
            lags.append(time.perf_counter() - start - 0.005)

    record = _lct_big_counters()

    async def flood(robot: _PipeRobot) -> None:
        await robot.say(_lct_hello())
        for _ in range(200):
            await robot.say(record)

    async with _lct_pipes(clock=fake.clock, sleep=fake.sleep) as (robot, control):
        tasks = [asyncio.create_task(probe()), asyncio.create_task(flood(robot))]
        try:
            await asyncio.wait_for(control.start(), WAIT_S)
            assert await asyncio.wait_for(control.wait_ended(), 30.0) == "over_budget"
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    assert 8 <= len(parsed_off_loop) < 200 and all(parsed_off_loop)
    assert fake.now - 1000.0 >= 5.0  # throttled for EXCESS_END_S of the fake clock first
    assert max(lags) < 0.05


async def test_a_record_inside_the_budget_is_parsed_on_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    where: list[bool] = []
    real = link_control._lc_parse

    def spy(body: bytes) -> Any:
        where.append(threading.current_thread() is threading.main_thread())
        return real(body)

    monkeypatch.setattr(link_control, "_lc_parse", spy)
    async with _lct_link() as (_peer, control, _process):
        await control.start()
        await control.ask(LinkSignal(op="ping"), StreamerPong)
    assert where == [True]


# --- heartbeat, counters, error ----------------------------------------------------------------
async def test_hb_is_sent_every_two_seconds() -> None:
    fake = _FakeTime()
    async with _lct_link(clock=fake.clock, sleep=fake.sleep) as (peer, control, _process):
        await control.start()
        for beats in range(1, 4):
            fake.beat()
            await peer.wait_stat("hb", beats, WAIT_S)
        assert fake.slept == [HEARTBEAT_EVERY_S] * 4  # the fourth waits for the test
        assert control.ended is None


async def test_counters_keep_the_link_and_feed_the_fallback_rule() -> None:
    fake = _FakeTime()
    seen: list[StreamerCounters] = []
    async with _lct_link(clock=fake.clock, sleep=fake.sleep) as (peer, control, _process):
        control.on_counters = seen.append
        await control.start()
        for beats in range(1, 11):  # 20 s of the fake clock, counters every beat
            await peer.send_counters()
            async with asyncio.timeout(WAIT_S):
                while len(seen) < beats:
                    await asyncio.sleep(0.005)
            fake.beat()
            await peer.wait_stat("hb", beats, WAIT_S)
        assert control.ended is None and control.last_counters == seen[-1]


async def test_counters_silent_for_fifteen_seconds_end_the_link_heartbeat() -> None:
    fake = _FakeTime()
    async with _lct_link(clock=fake.clock, sleep=fake.sleep) as (_peer, control, process):
        await control.start()
        for _ in range(8):
            fake.beat()
        assert await _lct_ended(control) == "heartbeat"
        assert process.kills


async def test_an_error_line_ends_the_link_with_its_code() -> None:
    async with _lct_link() as (peer, control, _process):
        await control.start()
        await peer.send_error("disk_full")
        assert await _lct_ended(control) == "robot_error"
        assert control.robot_code == "disk_full"


# --- every end path ends what the client started ---------------------------------------------
async def test_aclose_says_bye_closes_stdin_and_kills_the_group_after_the_grace() -> None:
    assert END_GRACE_S == 3.0
    async with _lct_link() as (peer, control, process):
        await control.start()
        await control.aclose()
        assert control.ended == "closed" and process.stdin.is_closing()
        assert process.kills and peer.end_reason == "bye"
        assert await peer.wait_line("bye", WAIT_S)


async def test_a_process_that_does_not_exit_is_killed_after_the_grace() -> None:
    async with _lct_pipes() as (robot, control):
        starting = asyncio.create_task(control.start())
        await robot.say(_lct_hello())
        await asyncio.wait_for(starting, WAIT_S)
        began = time.monotonic()
        await control.aclose()
        assert robot.kills and robot.kills[0] - began >= GRACE_S
        kind, body = await asyncio.wait_for(read_record(robot.robot_in), WAIT_S)
        assert kind is RecordKind.JSON and json.loads(body) == {"op": "bye"}


async def test_an_ask_waiting_when_the_link_ends_raises_its_word_and_later_asks_too() -> None:
    async with _lct_link() as (peer, control, process):
        await control.start()
        asking = asyncio.create_task(control.ask(LinkSignal(op="ping"), StreamerPong, 30.0))
        await peer.send_line({"op": "error", "code": "gone"})
        with pytest.raises(LinkEndedError) as raised:
            await asyncio.wait_for(asking, WAIT_S)
        assert raised.value.reason == "robot_error"
        with pytest.raises(LinkEndedError):
            await control.ask(LinkSignal(op="ping"), StreamerPong)
        await control.wait_ended()
        assert process.stdin.is_closing() and process.kills
        assert all(task.done() for task in control.tasks)


async def test_the_end_lines_carry_the_word_and_the_error_type_through_the_sink(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=link_control.__name__)

    async def broken_hook() -> None:
        raise RuntimeError("a hook's secret-text")

    async with _lct_link() as (_peer, control, _process):
        await control.start()
        control.on_end = broken_hook
        control.end("bye")
        assert await _lct_ended(control) == "bye"
    sink = _ConsoleFormatter()
    said = [json.loads(sink.format(r))["message"] for r in caplog.records]
    ends = [m for m in said if m.startswith(("robot_link.control_end", "robot_link.end_hook"))]
    assert ends == [
        "robot_link.control_end: reason=bye",
        "robot_link.end_hook_failed: error=RuntimeError",
    ]
    assert "secret-text" not in caplog.text


async def test_an_answer_to_an_ask_that_just_timed_out_never_kills_the_reader() -> None:
    """The ask's future is cancelled but still queued (its `finally` has not run): the answer
    goes to the next live ask, and the reader goes on."""
    async with _lct_pipes() as (robot, control):
        starting = asyncio.create_task(control.start())
        await robot.say(_lct_hello())
        await asyncio.wait_for(starting, WAIT_S)
        loop = asyncio.get_running_loop()
        dead, live = loop.create_future(), loop.create_future()
        dead.cancel()
        control._pending["pong"] = deque([dead, live])
        pong = json.dumps({"op": "pong", "time_ns": 7}).encode()
        await robot.say(pack_record(RecordKind.JSON, pong))
        got = await asyncio.wait_for(live, WAIT_S)
        assert isinstance(got, StreamerPong) and got.time_ns == 7
        await robot.say(pack_record(RecordKind.JSON, pong))  # the reader still reads
        async with asyncio.timeout(WAIT_S):
            while not control.unsolicited:
                await asyncio.sleep(0.005)
        assert control.unsolicited == 1 and control.ended is None
