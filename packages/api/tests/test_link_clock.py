"""The robot link's clock: the offset from eight pings, refined by echoes (P10-09; spec 1.8).

`robot_ahead` has the sign of `RemoteHost.clock` (robot minus laptop); `link_offset_us` has the
session clock's (host minus device), so a packet the robot stamped at `t` is placed at
`t + link_offset_us`. Never from a single sample; echoes move it at most 10 ms a second (R11);
a robot that lies about time moves its own devices on the axis only within a day
(`LINK_OFFSET_MAX_US`) and the slew. The view is live; nothing is written anywhere.
"""

from __future__ import annotations

import ast
import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from robot_link_peer import PEER_NONCE, PEER_SHA, RobotLinkPeer, default_peer_script
from solus_api.livebench.bench_session_index import LINK_OFFSET_MAX_US
from solus_api.livebench.robot_link import link_transport
from solus_api.livebench.robot_link.link_control import ClockSample, LinkAsk, LinkControl
from solus_api.livebench.robot_link.link_receive import ReceiveChannel, ReleasedUnit
from solus_api.livebench.robot_link.link_transport import LinkClock, LinkTimers, LinkTransport
from solus_api.livebench.robot_link.link_types import PINGS, WantTopic

WAIT_S = 5.0
MS = 1_000_000  # ns
AHEAD_NS = 300 * MS
BEHIND_NS = -2 * 3600 * 1000 * MS
JOINTS = WantTopic(
    c=0, topic="/arm/joints", type="demo_msgs/msg/Joints", kind="numbers", rate_hz=50
)


class _PeerProcess:
    def __init__(
        self, peer: RobotLinkPeer, stdout: asyncio.StreamReader, stdin: asyncio.StreamWriter
    ) -> None:
        self.peer = peer
        self.stdout = stdout
        self.stdin = stdin

    async def wait(self) -> object:
        return await self.peer.wait_ended(WAIT_S * 4)

    def kill_group(self) -> None:
        return None


@asynccontextmanager
async def _lkt_control(ahead_ns: int) -> AsyncIterator[LinkControl]:
    async with RobotLinkPeer(default_peer_script(clock_ahead_ns=ahead_ns)) as peer:
        reader, writer = await peer.laptop_streams()
        control = LinkControl(
            _PeerProcess(peer, reader, writer), nonce=PEER_NONCE, sha=PEER_SHA, grace_s=0.2
        )
        try:
            await control.start()
            yield control
        finally:
            await control.aclose()


@asynccontextmanager
async def _lkt_transport(
    ahead_ns: int, arrivals: list[tuple[ReleasedUnit, int]], **kwargs: Any
) -> AsyncIterator[tuple[RobotLinkPeer, LinkTransport]]:
    async def direct(port: int) -> tuple[str, int]:
        return ("127.0.0.1", port)

    def arrived(units: list[ReleasedUnit]) -> None:
        now_us = time.time_ns() // 1000
        arrivals.extend((unit, now_us) for unit in units)

    async with RobotLinkPeer(default_peer_script(clock_ahead_ns=ahead_ns)) as peer:
        reader, writer = await peer.laptop_streams()
        control = LinkControl(
            _PeerProcess(peer, reader, writer), nonce=PEER_NONCE, sha=PEER_SHA, grace_s=0.2
        )
        transport = LinkTransport(control, udp_target=direct, on_units=arrived, **kwargs)
        try:
            await transport.start(LinkAsk(want=(JOINTS,)), {0: ReceiveChannel("ros", 200)})
            await asyncio.sleep(0.05)  # P10-08's link bucket starts EMPTY: let it fill
            yield peer, transport
        finally:
            await transport.aclose()


def _lkt_rtt(samples: list[ClockSample]) -> int:
    return min((s.t4 - s.t1) - (s.t3 - s.t2) for s in samples)


def _lkt_echo(t1: int, ahead_ns: int, rtt_ns: int) -> ClockSample:
    """An echo a robot `ahead_ns` ahead answers after `rtt_ns` of round trip (no hold)."""
    t2 = t1 + rtt_ns // 2 + ahead_ns
    return ClockSample(t1, t2, t2, t1 + rtt_ns)


def _lkt_started(ahead_ns: int, now: float = 100.0) -> LinkClock:
    clock = LinkClock()
    clock.start([_lkt_echo(i * MS, ahead_ns, 2 * MS + i) for i in range(PINGS)], now)
    return clock


# --- the eight pings -----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("ahead_ns", "offset_us"),
    [(AHEAD_NS, -300_000), (BEHIND_NS, 7_200_000_000)],
    ids=["robot_300ms_ahead", "robot_2h_behind"],
)
async def test_eight_pings_give_robot_ahead_and_the_session_offset_with_their_signs(
    ahead_ns: int, offset_us: int
) -> None:
    async with _lkt_control(ahead_ns) as control:
        samples = await control.pings()
    clock = LinkClock()
    clock.start(samples, time.monotonic())
    rtt = _lkt_rtt(samples)
    assert len(samples) == PINGS and clock.method == "ssh-rtt8"
    assert clock.robot_ahead_ns is not None and clock.link_offset_us is not None
    assert abs(clock.robot_ahead_ns - ahead_ns) <= rtt // 2 + 1
    assert abs(clock.link_offset_us - offset_us) <= rtt // 2000 + 1


async def test_a_packet_the_robot_stamps_at_t_maps_to_the_laptops_time_within_the_round_trip() -> (
    None
):
    arrivals: list[tuple[ReleasedUnit, int]] = []
    async with _lkt_transport(AHEAD_NS, arrivals, ssh_only=True) as (peer, transport):
        for _ in range(3):
            await peer.send_unit(0, peer.script.units["numbers"])
        async with asyncio.timeout(WAIT_S):
            while len(arrivals) < 3:
                await asyncio.sleep(0.01)
        offset = transport.link_offset_us
    assert offset is not None and abs(offset + 300_000) <= 20_000
    for unit, arrival_us in arrivals:
        placed = unit.producer_us + offset
        assert abs(placed - arrival_us) <= 20_000  # the round trip on loopback, with slack
        assert abs(unit.producer_us - arrival_us - 300_000) <= 20_000  # the robot's own clock


def test_fewer_than_two_samples_never_set_the_clock() -> None:
    clock = LinkClock()
    clock.start([_lkt_echo(0, AHEAD_NS, 2 * MS)], 1.0)
    assert clock.robot_ahead_ns is None and clock.link_offset_us is None and clock.method is None
    bad = ClockSample(10 * MS, 0, 0, 5 * MS)  # the laptop received before it sent
    clock.start([bad, bad, _lkt_echo(0, AHEAD_NS, 2 * MS)], 1.0)
    assert clock.robot_ahead_ns is None


# --- the echoes ------------------------------------------------------------------------------
def test_one_echo_alone_never_moves_the_clock() -> None:
    clock = _lkt_started(0)
    clock.refine(_lkt_echo(0, 50 * MS, MS), 110.0)
    assert clock.robot_ahead_ns == 0 and clock.method == "ssh-rtt8"


def test_echoes_move_it_toward_the_best_round_trip_at_most_10_ms_a_second() -> None:
    clock = _lkt_started(0)
    clock.refine(_lkt_echo(0, 50 * MS, 3 * MS), 100.5)
    clock.refine(_lkt_echo(0, 50 * MS, MS), 101.0)
    assert clock.robot_ahead_ns == 10 * MS and clock.method == "udp-echo"  # 1 s since the start
    clock.refine(_lkt_echo(0, 50 * MS, MS), 103.0)
    assert clock.robot_ahead_ns == 30 * MS
    clock.refine(_lkt_echo(0, 50 * MS, MS), 199.5)  # the window aged out: one sample again
    assert clock.robot_ahead_ns == 30 * MS
    clock.refine(_lkt_echo(0, 50 * MS, MS), 200.0)
    assert clock.robot_ahead_ns == 50 * MS  # reached, never past
    assert clock.link_offset_us == -50_000


def test_the_window_keeps_ten_seconds_and_follows_the_minimum_round_trip() -> None:
    clock = _lkt_started(0)
    clock.refine(_lkt_echo(0, -40 * MS, MS // 2), 101.0)  # the best round trip, then aged out
    clock.refine(_lkt_echo(0, 30 * MS, 4 * MS), 101.5)
    assert clock.robot_ahead_ns == -15 * MS  # 1.5 s of slew toward the best round trip
    clock.refine(_lkt_echo(0, 30 * MS, 4 * MS), 112.0)
    clock.refine(_lkt_echo(0, 30 * MS, 3 * MS), 113.0)
    assert clock.robot_ahead_ns == 30 * MS


def test_a_lying_robot_moves_its_devices_only_within_a_day_and_the_slew() -> None:
    three_days = 3 * 86_400 * 1000 * MS
    clock = _lkt_started(three_days)
    assert clock.link_offset_us == -LINK_OFFSET_MAX_US
    clock = _lkt_started(0)
    for step in range(1, 6):
        clock.refine(_lkt_echo(0, 3600 * 1000 * MS, MS), 100.0 + step)
    assert clock.robot_ahead_ns == 50 * MS  # an hour claimed, five seconds of slew given
    for bad in (ClockSample(0, 5, 4, MS), ClockSample(0, 0, 0, 30 * 1000 * MS)):
        clock.refine(bad, 106.0)  # the robot sent before it received; a round trip of 30 s
    assert clock.robot_ahead_ns == 50 * MS


def test_the_offset_view_is_live() -> None:
    clock = _lkt_started(0)
    before = clock.link_offset_us
    clock.refine(_lkt_echo(0, 20 * MS, MS), 101.0)
    clock.refine(_lkt_echo(0, 20 * MS, MS), 102.0)
    assert (before, clock.link_offset_us) == (0, -20_000)


async def test_echoes_over_the_link_refine_the_live_offset_and_write_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    timers = LinkTimers(echo_every_s=0.1)
    async with _lkt_transport(AHEAD_NS, [], timers=timers) as (_peer, transport):
        async with asyncio.timeout(WAIT_S):
            while transport.clock.method != "udp-echo":
                await asyncio.sleep(0.02)
        offset = transport.link_offset_us
        assert offset == transport.clock.link_offset_us
        assert offset is not None and abs(offset + 300_000) <= 20_000
    assert list(tmp_path.iterdir()) == []


def test_the_transport_imports_no_store_and_opens_no_file() -> None:
    source = Path(link_transport.__file__).read_text("utf-8")
    tree = ast.parse(source)
    modules = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    modules |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not any(
        m.startswith(("solus_api.core", "solus_api.graph", "sqlalchemy")) for m in modules
    )
    calls = {
        n.func.id
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    assert "open" not in calls
