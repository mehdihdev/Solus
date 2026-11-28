"""SOLUSDEV-330 P3 review fix S1.1: the axis follows the host across a suspend or a clock step.

Rule R17 ("a host step"): `SessionClocks.arrival()` reads the monotonic clock, then the wall
clock, on every call; when the wall and the axis (the wall anchor plus the monotonic time since
the monotonic anchor) disagree by more than `AXIS_STEP_US`, either way, the session re-anchors on
this reading and starts a new epoch. A device whose segment began in an older epoch, on a basis
that is not `wall`, starts a new segment at its next packet: an open hold settles first on the old
axis, the last placed time is cleared, the basis is decided again. A step alone is not a reset;
a restart seen at that packet is (S3.1). A `wall` device keeps its basis across a step (S3.2). A
hold's age is measured on the monotonic clock (S3.4).

The host here is a pair of clocks the test moves apart (`_TcsHost`); every arrival comes from
`SessionClocks.arrival()`.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import timedelta

import pytest
from solus_api.livebench.session_clock import SessionClocks
from solus_api.livebench.session_clock_types import (
    AXIS_STEP_US,
    Arrival,
    ArrivalClock,
    ClockedPacket,
)
from solus_api.livebench.session_link_stats import LinkStats
from test_session_clock import (
    DEV,
    EPOCH,
    HOST_US,
    MONO0_NS,
    ONE_US,
    SRC,
    Sample,
    _tsc_axis,
    _tsc_clocks,
    _tsc_flat,
    _tsc_packet,
    _tsc_placed_us,
    _tsc_row,
    _tsc_samples,
)

HOUR_US = 3_600_000_000
HOST_DEV = "usb:H"


class _TcsHost:
    """A host's wall and monotonic clocks: `run` moves both, `step` the wall alone (a suspend,
    a manual change or an NTP step)."""

    def __init__(self) -> None:
        self.wall_us = HOST_US
        self.mono_ns = MONO0_NS
        self.clock = ArrivalClock(wall_ns=lambda: self.wall_us * 1000, mono_ns=lambda: self.mono_ns)

    def run_to(self, t_us: int, *, stepped_us: int = 0) -> None:
        """Both clocks at `t_us` µs since the start; the wall `stepped_us` off besides."""
        self.mono_ns = MONO0_NS + t_us * 1000
        self.wall_us = HOST_US + t_us + stepped_us


def _tcs_feed(
    clocks: SessionClocks,
    host: _TcsHost,
    samples: Iterable[Sample],
    *,
    stepped_us: int = 0,
    device: str = DEV,
    source: str = SRC,
) -> list[list[ClockedPacket]]:
    """Each sample arrives at its host time, stamped by `clocks.arrival()`."""
    out: list[list[ClockedPacket]] = []
    for t, producer, seq in samples:
        host.run_to(t, stepped_us=stepped_us)
        out.append(
            clocks.place(_tsc_packet(device, producer, seq), clocks.arrival(), source=source)
        )
    return out


def _tcs_session(stamps: dict[str, str] | None = None) -> tuple[_TcsHost, SessionClocks]:
    host = _TcsHost()
    return host, SessionClocks(host.clock, moves=True, stamps=stamps)


# --- (a) the axis follows the monotonic clock while the wall agrees within 1 s -------------


def test_the_axis_follows_the_monotonic_clock_while_the_wall_agrees_within_1s() -> None:
    host, clocks = _tcs_session()
    host.run_to(2_000, stepped_us=900_000)  # the wall 0.9 s ahead: no re-anchor
    assert clocks.arrival().wall_us == HOST_US + 2_000
    host.run_to(3_000, stepped_us=-AXIS_STEP_US)  # exactly 1 s behind: still none
    assert clocks.arrival().wall_us == HOST_US + 3_000
    assert clocks.mono_s() == pytest.approx((MONO0_NS + 3_000_000) / 1e9)


def test_a_wall_more_than_1s_off_the_axis_re_anchors_on_this_reading() -> None:
    host, clocks = _tcs_session()
    host.run_to(4_000, stepped_us=AXIS_STEP_US + 1)
    arrival = clocks.arrival()
    assert arrival.wall_us == host.wall_us and arrival.mono_ns == host.mono_ns
    host.run_to(5_000, stepped_us=AXIS_STEP_US + 1)  # the axis now runs from the new anchor
    assert clocks.arrival().wall_us == host.wall_us


def test_a_re_anchor_is_logged_info_the_first_time_and_debug_after(
    caplog: pytest.LogCaptureFixture,
) -> None:
    host, clocks = _tcs_session()
    with caplog.at_level(logging.DEBUG, logger="solus_api.livebench.session_clock"):
        host.run_to(1_000, stepped_us=HOUR_US)
        clocks.arrival()
        host.run_to(2_000, stepped_us=HOUR_US - 30_000_000)
        clocks.arrival()
    lines = [r for r in caplog.records if "re-anchored" in r.getMessage()]
    assert [(r.levelno, r.getMessage()) for r in lines] == [
        (logging.INFO, f"session clock re-anchored: step_us={HOUR_US} steps=1"),
        (logging.DEBUG, "session clock re-anchored: step_us=-30000000 steps=2"),
    ]


# --- (b) a suspend ------------------------------------------------------------------------------


def test_a_suspend_re_anchors_and_an_aligned_device_holds_again_with_no_reset() -> None:
    host, clocks = _tcs_session()
    before = _tsc_flat(_tcs_feed(clocks, host, _tsc_samples(300)))
    assert _tsc_row(clocks).offset_us is not None
    # the host slept 1 h: the wall moved on, the monotonic clock stood; the board ran on
    after = _tsc_samples(200, t0_us=3_000_000, producer0_us=5_000_000 + 3_000_000 + HOUR_US)
    after = [(t, p, None if seq is None else seq + 300) for t, p, seq in after]
    returns = _tcs_feed(clocks, host, after, stepped_us=HOUR_US)
    assert returns[0] == []  # it holds again
    items = _tsc_flat(returns)
    assert len(items) == 200
    assert not any(item.restart for item in before + items)
    lags = [item.arrival.wall_us - _tsc_placed_us(item) for item in items]
    assert -1 <= min(lags) and max(lags) <= 5_000  # within its jitter of the new axis
    assert items[0].arrival.wall_us == HOST_US + HOUR_US + after[0][0]
    row = _tsc_row(clocks)
    assert (row.resets, row.wraps, row.basis) == (0, 0, "since_boot")
    assert len(row.segments) == 2


# --- (c) a step back -----------------------------------------------------------------------------


def test_a_step_back_re_anchors_and_placed_times_follow_the_new_axis() -> None:
    host, clocks = _tcs_session()
    before = _tsc_flat(_tcs_feed(clocks, host, _tsc_samples(300)))
    last_before = _tsc_placed_us(before[-1])
    after = _tsc_samples(200, t0_us=3_000_000, producer0_us=8_000_000, seq0=300)
    items = _tsc_flat(_tcs_feed(clocks, host, after, stepped_us=-30_000_000))
    assert len(items) == 200
    assert _tsc_placed_us(items[0]) < last_before - 20_000_000  # not last placed + 1 µs
    assert max(_tsc_axis(items)) <= 5_000
    assert _tsc_row(clocks).resets == 0


# --- (d) a host-stamped wall source ------------------------------------------------------------


def _tcs_host_samples(n: int, t0_us: int, stepped_us: int, seq0: int) -> list[Sample]:
    """A host-stamped source: each packet dated by the host's wall, 1 ms before it arrives."""
    return [
        (t0_us + i * 10_000, HOST_US + stepped_us + t0_us + i * 10_000 - 1_000, seq0 + i)
        for i in range(n)
    ]


def test_a_host_stamped_wall_source_after_a_step_stays_as_sent_on_basis_wall() -> None:
    host, clocks = _tcs_session(stamps={HOST_DEV: "host", "usb:N": "host"})
    _tcs_feed(clocks, host, _tcs_host_samples(50, 0, 0, 0), device=HOST_DEV, source=HOST_DEV)
    stepped = [
        *_tcs_host_samples(20, 1_000_000, HOUR_US, 50),
        *_tcs_host_samples(20, 1_200_000, HOUR_US, 0),  # and its seq restarts after the step
    ]
    items = _tsc_flat(_tcs_feed(clocks, host, stepped, stepped_us=HOUR_US, device=HOST_DEV))
    fresh = _tcs_host_samples(5, 1_500_000, HOUR_US, 0)
    items += _tsc_flat(_tcs_feed(clocks, host, fresh, stepped_us=HOUR_US, device="usb:N"))
    assert len(items) == 45 and all(item.offset is None for item in items)
    assert clocks.held() == 0
    for device in (HOST_DEV, "usb:N"):
        facts = clocks.facts([device])
        assert facts is not None and facts.clock is not None
        assert (facts.clock.basis, facts.clock.state) == ("wall", "host")
        assert facts.delay_ms == 1.0


# --- (e) a hold open at the step -----------------------------------------------------------------


def test_a_hold_open_at_the_step_settles_on_the_old_axis_first() -> None:
    host, clocks = _tcs_session()
    held = _tsc_samples(3)
    assert _tcs_feed(clocks, host, held) == [[], [], []]
    nxt = (40_000, 5_040_000, 3)
    (released,) = _tcs_feed(clocks, host, [nxt], stepped_us=HOUR_US)
    assert [item.packet.seq for item in released] == [0, 1, 2]
    for item, (t, _, _) in zip(released, held, strict=True):
        assert item.arrival.wall_us == HOST_US + t  # stamped on the old axis
        assert not item.restart
    assert max(_tsc_axis(released)) <= 5_000  # and placed there
    assert clocks.held() == 1  # this packet starts the new segment's hold
    facts = clocks.facts([DEV])
    assert facts is not None and facts.clock is not None
    assert facts.clock.state == "estimating" and facts.resets == 0


def _tcs_links(items: Iterable[ClockedPacket]) -> dict[str, object]:
    """The link row the items give, each noted as the tap notes it (resolved, `restart`)."""
    links = LinkStats([SRC])
    for item in items:
        at = item.arrival
        links.note(
            item.packet.device_id,
            item.packet.seq,
            at.mono_s,
            at.wall,
            resolved=True,
            restart=item.restart,
        )
    (row,) = links.rows([SRC], 0.0, sim=False)
    return row


# --- S3.1 a restart is still a restart at a host step ---------------------------------------------


@pytest.mark.parametrize(
    ("seq0", "producer0_us"),
    [(0, 200_000), (30, 300_000)],
    ids=["seq-below-16", "seq-fell-back-with-its-time-far-back"],
)
def test_a_restart_first_seen_after_a_suspend_is_a_reset_and_re_bases_the_link_counters(
    seq0: int, producer0_us: int
) -> None:
    host, clocks = _tcs_session()
    before = _tsc_flat(_tcs_feed(clocks, host, _tsc_samples(500)))  # seq 0..499 at 100 Hz
    restart = _tsc_samples(300, t0_us=5_000_000, producer0_us=producer0_us, seq0=seq0)
    returns = _tcs_feed(clocks, host, restart, stepped_us=HOUR_US)  # it reset in the suspend
    assert returns[0] == []  # it holds again
    items = _tsc_flat(returns)
    assert len(items) == 300
    assert [item.packet.seq for item in items if item.restart] == [seq0]
    lags = [item.arrival.wall_us - _tsc_placed_us(item) for item in items]
    assert -1 <= min(lags) and max(lags) <= 5_000  # its placed times track its arrivals
    facts = clocks.facts([DEV])
    assert facts is not None and facts.resets == 1
    assert _tsc_row(clocks).resets == 1
    row = _tcs_links(before + items)
    assert (row["out_of_order"], row["dropped"]) == (0, 0)


def test_a_step_whose_seq_continues_or_comes_a_little_late_is_no_reset() -> None:
    host, clocks = _tcs_session()
    samples = _tsc_samples(500)
    before = _tsc_flat(_tcs_feed(clocks, host, samples))
    _, p_last, _ = samples[-1]
    late = (5_000_000, p_last - 10_000, 498)  # one seq lower, 10 ms back: out of order
    after = _tsc_samples(100, t0_us=5_010_000, producer0_us=p_last + 10_000, seq0=500)
    items = _tsc_flat(_tcs_feed(clocks, host, [late, *after], stepped_us=HOUR_US))
    assert not any(item.restart for item in items)
    assert _tsc_row(clocks).resets == 0
    assert _tcs_links(before + items)["dropped"] == 0


# --- S3.2 a host step never re-decides a wall source ---------------------------------------------


@pytest.mark.parametrize("step_us", [-30_000_000, HOUR_US], ids=["back-30s", "ahead-1h"])
def test_a_host_stamped_packet_stamped_before_a_step_does_not_move_its_wall_source(
    step_us: int,
) -> None:
    host, clocks = _tcs_session(stamps={HOST_DEV: "host"})
    _tcs_feed(clocks, host, _tsc_samples(300))  # a since-boot board, aligned
    _tcs_feed(
        clocks, host, _tcs_host_samples(50, 3_100_000, 0, 0), device=HOST_DEV, source=HOST_DEV
    )
    stale = (3_700_000, HOST_US + 3_700_000 - 1_000, 50)  # stamped before the step, read after
    fresh = _tcs_host_samples(30, 3_710_000, step_us, 51)
    items = _tsc_flat(
        _tcs_feed(
            clocks, host, [stale, *fresh], stepped_us=step_us, device=HOST_DEV, source=HOST_DEV
        )
    )
    assert len(items) == 31 and all(item.offset is None for item in items)
    assert not any(item.restart for item in items)
    assert [item.packet.timestamp for item in items] == [
        EPOCH + p * ONE_US for _, p, _ in [stale, *fresh]
    ]  # as sent
    facts = clocks.facts([HOST_DEV])
    assert facts is not None and facts.clock is not None
    clock = facts.clock
    assert (clock.basis, clock.state, clock.stamped_by) == ("wall", "host", "host")
    assert (facts.resets, facts.delay_ms) == (0, 1.0)  # its delay reads the new axis
    assert _tsc_row(clocks, HOST_DEV).basis == "wall"
    assert clocks.held() == 0
    (moved,) = _tcs_feed(clocks, host, [(4_000_000, 9_000_000, 300)], stepped_us=step_us)
    assert moved == []  # the moved board in the same session holds again
    board = clocks.facts([DEV])
    assert board is not None and board.clock is not None and board.clock.state == "estimating"


# --- S3.4 a hold's age is measured on the monotonic clock ----------------------------------------

OTHER = "usb:BOARD-0001/other"


def test_after_a_step_back_another_packet_2s_monotonic_after_a_hold_settles_it() -> None:
    host, clocks = _tcs_session()
    assert _tcs_feed(clocks, host, [(0, 5_000_000, 0)]) == [[]]  # held
    (out,) = _tcs_feed(
        clocks, host, [(2_000_100, 9_000_000, 0)], stepped_us=-30_000_000, device=OTHER
    )
    assert [(item.packet.device_id, item.packet.seq) for item in out] == [(DEV, 0)]
    assert out[0].arrival.wall_us == HOST_US  # placed on the old axis, where it was stamped
    assert clocks.held() == 1  # the other device's own hold


def test_after_a_suspend_a_hold_only_300ms_old_is_not_due() -> None:
    host, clocks = _tcs_session()
    assert _tcs_feed(clocks, host, [(0, 5_000_000, 0)]) == [[]]
    out = _tcs_feed(clocks, host, [(300_000, 9_000_000, 0)], stepped_us=HOUR_US, device=OTHER)
    assert out == [[]]
    assert clocks.held() == 2


def test_a_holds_span_is_measured_on_the_monotonic_clock() -> None:
    """Eight packets over 0.5 s of the monotonic clock settle, though their axis readings
    (arrivals a test builds by hand) span far less."""
    clocks = _tsc_clocks()
    returns = [
        clocks.place(
            _tsc_packet(DEV, 5_000_000 + i * 70_000, i),
            Arrival(HOST_US + i * 1_000, MONO0_NS + i * 72_000_000),
            source=SRC,
        )
        for i in range(8)
    ]
    assert returns[:7] == [[]] * 7
    assert [item.packet.seq for item in returns[7]] == list(range(8))


def test_an_arrival_stamped_before_a_re_anchor_stays_in_its_devices_segment() -> None:
    """Another link's arrival re-anchored between this packet's stamp and its placement: the
    packet is on the old axis, so it does not start the device's new segment."""
    host, clocks = _tcs_session()
    _tcs_feed(clocks, host, _tsc_samples(300))
    host.run_to(3_000_000)
    stale = clocks.arrival()
    host.run_to(3_000_100, stepped_us=HOUR_US)
    clocks.arrival()  # another link's packet re-anchors
    (item,) = clocks.place(_tsc_packet(DEV, 8_000_000, 300), stale, source=SRC)
    assert item.offset is not None
    placed = EPOCH + _tsc_placed_us(item) * ONE_US
    assert stale.wall - timedelta(milliseconds=5) <= placed <= stale.wall
    assert clocks.held() == 0
