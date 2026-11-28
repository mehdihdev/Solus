"""SOLUSDEV-330 P2-05: the link counters of a session (docs/api/bench-sessions.md section 7,
`links`). Pure: a fake monotonic clock and fixed wall times in, dumped `SessionLinkOut` rows
out. Device input is untrusted, so the bounds are asserted on the internal tables."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from solus_api.livebench.bench_subjects import present_session
from solus_api.livebench.session_clock_types import LinkClockFacts
from solus_api.livebench.session_link_stats import LinkStats
from solus_api.livebench.session_link_types import (
    MAX_LINK_DEVICE_IDS,
    MAX_LINK_SOURCES,
    MAX_SESSION_LINKS,
    SessionLinkClock,
    SessionLinkOut,
)
from solus_api.livebench.sessions import BenchSessionOut

WALL = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
REF = "/dev/ttyACM0"
_LKS_CLOCK = SessionLinkClock(
    state="aligned",
    basis="since_boot",
    stamped_by="device",
    offset_ms=1_763_467_200_000.25,
    jitter_ms=0.8,
    method="arrival_min",
    measured_at=WALL,
)
_LKS_FACTS = LinkClockFacts(clock=_LKS_CLOCK, delay_ms=2.5, resets=1, wraps=3)


class _LksFakeClocks:
    """A `LinkClockSource` that answers one fixed fact and records the ids each row asks for."""

    def __init__(self, answer: LinkClockFacts | None) -> None:
        self.answer = answer
        self.calls: list[tuple[str, ...]] = []

    def facts(self, device_ids: Sequence[str]) -> LinkClockFacts | None:
        self.calls.append(tuple(device_ids))
        return self.answer


def _lks_feed(
    stats: LinkStats, device_id: str, seqs: list[Any], *, at: float = 0.0, resolved: bool = False
) -> None:
    """One packet per entry of `seqs`, all at monotonic `at`."""
    for seq in seqs:
        stats.note(device_id, seq, at, WALL, resolved=resolved)


def _lks_row(stats: LinkStats, *, refs: frozenset[str] = frozenset(), now: float = 1.0) -> Any:
    rows = stats.rows(refs, now, sim=False)
    assert len(rows) == 1
    return SessionLinkOut.model_validate(rows[0])


def test_a_gap_in_seq_counts_the_packets_that_never_arrived() -> None:
    stats = LinkStats()
    _lks_feed(stats, "servo A", [1, 2, 5])

    row = _lks_row(stats)
    assert (row.packets, row.dropped, row.out_of_order) == (3, 2, 0)
    assert row.lost_pct == 40.0


def test_a_repeated_or_lower_seq_is_out_of_order_and_no_drop() -> None:
    stats = LinkStats()
    _lks_feed(stats, "servo A", [3, 3, 2, 4])

    row = _lks_row(stats)
    assert (row.packets, row.dropped, row.out_of_order, row.lost_pct) == (4, 0, 2, 0.0)


def test_a_source_that_sends_no_seq_reads_no_drops() -> None:
    stats = LinkStats()
    _lks_feed(stats, "servo A", [None, None])

    row = _lks_row(stats)
    assert (row.packets, row.dropped, row.lost_pct, row.out_of_order) == (2, None, None, 0)


def test_device_ids_behind_one_device_ref_make_one_row_and_their_drops_add_up() -> None:
    """Each device id keeps its own last seq: one id's numbers never count as another's gap."""
    stats = LinkStats(frozenset({REF}))
    _lks_feed(stats, f"{REF}/0x68", [1, 3], resolved=True)
    _lks_feed(stats, f"{REF}/0x40", [10, 12], resolved=True)
    _lks_feed(stats, REF, [None], resolved=True)

    row = _lks_row(stats, refs=frozenset({REF}))
    assert (row.source, row.device_ref, row.packets, row.dropped) == (REF, REF, 5, 2)


def test_a_boards_row_counts_only_the_packets_that_resolved() -> None:
    """A packet that resolved to nothing is counted in a row of its own device id (resolved
    false, no device ref, no carrier), never in its board's row: that row is what a teammate
    reads, and its packets, rate, drops, last arrival and status come from resolved packets
    alone, also while the unresolved id is the one still sending."""
    refs = frozenset({REF})
    stats = LinkStats(refs)
    known, stray = f"{REF}/1", f"{REF}/9"
    for tick in range(10):  # 2 Hz from 0.0 to 4.5 s, seq 1 to 10: nothing lost
        at = WALL + timedelta(seconds=tick / 2)
        stats.note(known, tick + 1, tick / 2, at, resolved=True)
    for tick, seq in enumerate([5, 9, 9, 20, 3, 40, 41]):  # gaps and repeats, 6.0 to 9.0 s
        at = WALL + timedelta(seconds=6 + tick / 2)
        stats.note(stray, seq, 6 + tick / 2, at, resolved=False)

    rows = [SessionLinkOut.model_validate(row) for row in stats.rows(refs, 9.0, sim=False)]

    (board,) = [row for row in rows if row.resolved]
    assert (board.source, board.device_ref, board.carrier) == (REF, REF, "serial")
    assert (board.packets, board.dropped, board.lost_pct, board.out_of_order) == (10, 0, 0.0, 0)
    assert board.last_at == WALL + timedelta(seconds=4.5)
    assert (board.status, board.rate_hz) == ("stale", 2 / 5.0)  # second 4 only: two packets
    (other,) = [row for row in rows if not row.resolved]
    assert (other.source, other.device_ref, other.carrier) == (stray, None, None)
    assert (other.packets, other.dropped, other.out_of_order) == (7, 32, 2)
    assert (other.status, other.last_at) == ("connected", WALL + timedelta(seconds=9))


def test_a_teammate_reads_only_the_resolved_packets_of_a_board_and_its_owner_all() -> None:
    """The session record cut for a viewer (`present_session`): ten resolved and seven
    unresolved packets under one device ref read as ten to a teammate, with no unresolved
    count, and as seventeen to the owner."""
    refs = frozenset({REF})
    stats = LinkStats(refs)
    _lks_feed(stats, f"{REF}/1", [None] * 10, resolved=True)
    _lks_feed(stats, f"{REF}/9", [None] * 7)
    owner, teammate = uuid4(), uuid4()
    record = BenchSessionOut(
        id=uuid4(),
        mode="real",
        provider="robot",
        status="active",
        link="connected",
        label="a session",
        created_at=WALL,
        ended_at=None,
        device=None,
        device_ids=[f"{REF}/1", f"{REF}/9"],
        counts={"ingested": 10, "unresolved": 7},
        last_summary=None,
        links=stats.rows(refs, 1.0, sim=False),
    )

    raw = frozenset({f"{REF}/9"})  # what the manager names as the owner's unresolved device
    theirs = present_session(
        record, viewer_id=teammate, owner_id=owner, recording=None, others_raw=raw
    )
    hers = present_session(record, viewer_id=owner, owner_id=owner, recording=None)

    assert [(row["source"], row["packets"]) for row in theirs.links] == [(REF, 10)]
    assert theirs.counts == {"ingested": 10, "unresolved": 0}
    assert f"{REF}/9" not in theirs.model_dump_json()
    assert sum(row["packets"] for row in hers.links) == 17


def test_a_device_id_that_starts_resolving_keeps_its_unresolved_past_out_of_its_row() -> None:
    """One row per source name: once a device id resolves, the row under its name counts only
    its resolved packets, with a seq state of its own (the unresolved packets' last seq is no
    gap of it)."""
    stats = LinkStats()
    _lks_feed(stats, "servo A", [100, 101])
    assert _lks_row(stats).resolved is False

    _lks_feed(stats, "servo A", [205, 206], resolved=True)
    _lks_feed(stats, "servo A", [300])  # resolved once: the row stays the resolved one

    row = _lks_row(stats)
    assert (row.resolved, row.packets, row.dropped, row.out_of_order) == (True, 2, 0, 0)


def test_an_unresolved_packet_named_as_the_device_ref_itself_is_no_row_of_the_board() -> None:
    refs = frozenset({REF})
    stats = LinkStats(refs)
    _lks_feed(stats, REF, [None, None])

    alone = _lks_row(stats, refs=refs)
    assert (alone.source, alone.device_ref, alone.carrier, alone.resolved) == (
        REF,
        None,
        None,
        False,
    )
    _lks_feed(stats, f"{REF}/1", [None], resolved=True)
    board = _lks_row(stats, refs=refs)
    assert (board.device_ref, board.carrier, board.packets, board.resolved) == (
        REF,
        "serial",
        1,
        True,
    )


def test_unresolved_ids_never_take_a_resolved_sources_place() -> None:
    """Unresolved ids are bounded apart: a board flooding ids that resolve to nothing can
    neither keep the session's own device ref from getting a row, nor push a resolved row out
    of the sixteen that are read, nor take the seq state of an id that resolves."""
    refs = frozenset({REF})
    stats = LinkStats(refs)
    for device in range(10_000):
        _lks_feed(stats, f"{REF}/stray {device}", [1, 2, 3])
    _lks_feed(stats, f"{REF}/1", [1, 4], resolved=True)
    _lks_feed(stats, "servo A", [None], resolved=True)

    rows = [SessionLinkOut.model_validate(row) for row in stats.rows(refs, 1.0, sim=False)]

    assert len(rows) == MAX_SESSION_LINKS
    resolved = [(row.source, row.packets, row.dropped) for row in rows if row.resolved]
    assert resolved == [(REF, 2, 2), ("servo A", 1, None)]
    assert [row.packets for row in rows] == sorted((row.packets for row in rows), reverse=True)
    # 64 unresolved ids kept, each its own source, beside the two resolved sources.
    assert (stats.sources_kept, stats.devices_kept) == (MAX_LINK_SOURCES + 2,) * 2


def test_a_device_id_no_ref_matches_is_its_own_source() -> None:
    """A ref matches itself or itself followed by the part separator, never a longer name."""
    refs = frozenset({REF})
    stats = LinkStats(refs)
    _lks_feed(stats, f"{REF}1", [None])
    _lks_feed(stats, "servo A", [None, None])

    rows = [SessionLinkOut.model_validate(row) for row in stats.rows(refs, 1.0, sim=False)]
    assert [(row.source, row.device_ref, row.carrier) for row in rows] == [
        ("servo A", None, None),
        (f"{REF}1", None, None),
    ]


def test_rate_is_the_last_five_whole_seconds_over_five() -> None:
    stats = LinkStats()
    stats.note("servo A", None, 0.0, WALL, resolved=False)
    assert _lks_row(stats, now=0.5).rate_hz is None  # one packet: no rate yet

    for tick in range(1, 60):  # 10 Hz from 0.0 to 5.9 s
        stats.note("servo A", None, tick / 10, WALL, resolved=False)
    _lks_feed(stats, "servo A", [None] * 20, at=5.95)  # a burst in second 5
    assert _lks_row(stats, now=5.99).rate_hz == 10.0  # seconds 0 to 4; 5 is not whole yet
    assert _lks_row(stats, now=6.0).rate_hz == 14.0  # seconds 1 to 5: (40 + 30) / 5
    assert _lks_row(stats, now=20.0).rate_hz == 0.0  # nothing in the last five seconds


def test_status_turns_stale_three_seconds_after_the_last_packet() -> None:
    stats = LinkStats()
    _lks_feed(stats, "servo A", [None], at=10.0)

    assert _lks_row(stats, now=13.0).status == "connected"
    assert _lks_row(stats, now=13.01).status == "stale"


def test_last_at_is_the_wall_clock_arrival_in_utc_never_the_monotonic_one() -> None:
    stats = LinkStats()
    local = timezone(timedelta(hours=5, minutes=30))
    stats.note("servo A", None, 12345.0, WALL, resolved=False)
    later = (WALL + timedelta(seconds=1)).astimezone(local)
    stats.note("servo A", None, 12346.0, later, resolved=True)

    row = _lks_row(stats, now=12346.5)
    assert row.last_at == WALL + timedelta(seconds=1)
    assert row.last_at is not None and row.last_at.utcoffset() == timedelta(0)


def test_carrier_is_sim_for_a_sim_session_and_serial_for_a_matched_ref_of_a_real_one() -> None:
    refs = frozenset({REF})
    stats = LinkStats(refs)
    _lks_feed(stats, f"{REF}/0x68", [None, None], resolved=True)
    _lks_feed(stats, "servo A", [None])

    real = [(row["source"], row["carrier"]) for row in stats.rows(refs, 1.0, sim=False)]
    sim = [(row["source"], row["carrier"]) for row in stats.rows(refs, 1.0, sim=True)]
    assert real == [(REF, "serial"), ("servo A", None)]
    assert sim == [(REF, "sim"), ("servo A", "sim")]


def test_resolved_turns_true_with_the_first_resolved_packet_and_stays() -> None:
    stats = LinkStats()
    _lks_feed(stats, "servo A", [None])
    assert _lks_row(stats).resolved is False

    _lks_feed(stats, "servo A", [None], resolved=True)
    _lks_feed(stats, "servo A", [None])
    assert _lks_row(stats).resolved is True


def test_more_than_sixteen_sources_returns_the_sixteen_busiest() -> None:
    stats = LinkStats()
    for source in range(20):
        _lks_feed(stats, f"servo {source}", [None] * (source + 1))

    rows = stats.rows(frozenset(), 1.0, sim=False)
    assert len(rows) == MAX_SESSION_LINKS
    assert [row["packets"] for row in rows] == list(range(20, 4, -1))


def test_ten_thousand_device_ids_keep_bounded_state_and_every_tracked_packet_counts() -> None:
    """Nothing grows with what a board sends: past 256 ids a source still counts packets and
    rate but keeps no seq state for the new id; past 64 sources a new one is not tracked.
    The same bounds hold, apart, for the ids that resolved to nothing."""
    refs = frozenset({REF})
    stats = LinkStats(refs)
    for device in range(10_000):
        stats.note(f"{REF}/{device}", 1, 0.0, WALL, resolved=True)
    stats.note(f"{REF}/9999", 5, 0.0, WALL, resolved=True)  # an untracked id: no drop
    for device in range(10_000):
        stats.note(f"board {device}", None, 0.0, WALL, resolved=True)

    assert stats.devices_kept <= MAX_LINK_DEVICE_IDS
    assert stats.sources_kept == MAX_LINK_SOURCES
    for device in range(10_000):
        stats.note(f"stray {device}", 1, 0.0, WALL, resolved=False)
    assert stats.devices_kept <= 2 * MAX_LINK_DEVICE_IDS
    assert stats.sources_kept == 2 * MAX_LINK_SOURCES
    rows = [SessionLinkOut.model_validate(row) for row in stats.rows(refs, 1.0, sim=False)]
    assert (rows[0].source, rows[0].packets, rows[0].dropped) == (REF, 10_001, 0)
    assert len(rows) == MAX_SESSION_LINKS and all(row.packets == 1 for row in rows[1:])


def test_a_malformed_seq_never_raises_and_counts_as_none() -> None:
    stats = LinkStats()
    _lks_feed(stats, "servo A", ["7", -1, True, 1.5, object()])

    row = _lks_row(stats)
    assert (row.packets, row.dropped, row.out_of_order) == (5, None, 0)


def test_a_source_longer_than_the_row_allows_is_cut_on_the_row() -> None:
    stats = LinkStats()
    _lks_feed(stats, "x" * 400, [None])

    assert _lks_row(stats).source == "x" * 256


def test_no_packet_lists_no_row() -> None:
    assert LinkStats().rows(frozenset({REF}), 1.0, sim=False) == []


def test_a_restarted_seq_counts_no_drop_and_nothing_out_of_order() -> None:
    """The clock tells the counters a producer restarted (rule R5): the device's last seq is
    cleared before the new one counts, so seq 0 after 300 is neither a drop nor out of order,
    and seq 1 after it is no gap."""
    refs = frozenset({REF})
    stats = LinkStats(refs)
    _lks_feed(stats, f"{REF}/1", [299, 300], resolved=True)
    stats.note(f"{REF}/1", 0, 0.0, WALL, resolved=True, restart=True)
    _lks_feed(stats, f"{REF}/1", [1], resolved=True)
    _lks_feed(stats, "servo A", [300])
    stats.note("servo A", 0, 0.0, WALL, resolved=False, restart=True)
    _lks_feed(stats, "servo A", [1])

    rows = [SessionLinkOut.model_validate(row) for row in stats.rows(refs, 1.0, sim=False)]
    assert [(row.source, row.packets, row.dropped, row.out_of_order) for row in rows] == [
        (REF, 4, 0, 0),
        ("servo A", 3, 0, 0),
    ]


def test_a_restart_while_unresolved_re_bases_the_resolved_seq_too() -> None:
    """S3.5: a part resolves up to seq 5000, stops resolving, restarts while unresolved
    (0..9, the restart flagged) and resolves again from seq 10: its board row reads nothing
    out of order, and the restart note adds no tracked id."""
    refs, part = frozenset({REF}), f"{REF}/2"
    stats = LinkStats(refs)
    _lks_feed(stats, part, list(range(4990, 5001)), resolved=True)
    kept = stats.devices_kept
    stats.note(part, 0, 0.0, WALL, resolved=False, restart=True)
    _lks_feed(stats, part, list(range(1, 10)))
    assert stats.devices_kept == kept + 1  # its unresolved tally only
    _lks_feed(stats, part, list(range(10, 200)), resolved=True)

    board = next(row for row in stats.rows(refs, 1.0, sim=False) if row["source"] == REF)
    assert (board["out_of_order"], board["dropped"]) == (0, 0)


def test_a_restart_never_adds_an_id_to_the_tally_it_does_not_land_in() -> None:
    stats = LinkStats(frozenset({REF}))
    stats.note("servo A", 0, 0.0, WALL, resolved=False, restart=True)
    assert stats.devices_kept == 1


def test_a_seq_that_falls_back_with_no_restart_is_still_out_of_order() -> None:
    stats = LinkStats()
    _lks_feed(stats, "servo A", [300, 0, 1])

    row = _lks_row(stats)
    assert (row.packets, row.dropped, row.out_of_order) == (3, 0, 2)


def test_rows_with_clocks_fill_the_clock_the_delay_the_resets_and_the_wraps() -> None:
    refs = frozenset({REF})
    stats = LinkStats(refs)
    _lks_feed(stats, f"{REF}/1", [1, 2], resolved=True)
    _lks_feed(stats, "servo A", [None])

    rows = stats.rows(refs, 1.0, sim=False, clocks=_LksFakeClocks(_LKS_FACTS))

    for row in rows:
        out = SessionLinkOut.model_validate(row)
        assert (out.clock, out.delay_ms, out.resets, out.wraps) == (_LKS_CLOCK, 2.5, 1, 3)
        assert row["clock"]["measured_at"] == "2026-11-18T12:00:00Z"
        assert list(row["clock"]) == list(SessionLinkClock.model_fields)


def test_a_resolved_row_asks_for_its_resolved_ids_and_an_unresolved_row_for_its_own() -> None:
    """Two ids behind one ref give one call with both; a resolved id no ref matches is its
    own source; an unresolved id asks for itself alone, and a resolved id's unresolved past
    is never asked for under the board."""
    refs = frozenset({REF})
    stats = LinkStats(refs)
    _lks_feed(stats, f"{REF}/9", [None] * 5)
    _lks_feed(stats, f"{REF}/1", [None] * 4, resolved=True)
    _lks_feed(stats, f"{REF}/2", [None] * 3, resolved=True)
    _lks_feed(stats, "servo A", [None] * 2, resolved=True)
    clocks = _LksFakeClocks(_LKS_FACTS)

    stats.rows(refs, 1.0, sim=False, clocks=clocks)

    assert sorted(clocks.calls) == [
        (f"{REF}/1", f"{REF}/2"),
        (f"{REF}/9",),
        ("servo A",),
    ]


def test_a_resolved_row_reads_no_clock_of_an_id_whose_latest_packet_did_not_resolve() -> None:
    """S2.2: an id that resolved, then resolved to nothing (it left the graph), is its owner's
    alone: the board's row no longer asks the clock for it, until it resolves again. Its
    resolved seq state is kept, so the board's counting is as in P2."""
    refs = frozenset({REF})
    stats = LinkStats(refs)
    _lks_feed(stats, f"{REF}/1", [1], resolved=True)
    _lks_feed(stats, f"{REF}/2", [1, 2], resolved=True)
    _lks_feed(stats, f"{REF}/2", [3])  # it left the graph
    clocks = _LksFakeClocks(_LKS_FACTS)

    rows = stats.rows(refs, 1.0, sim=False, clocks=clocks)

    assert sorted(clocks.calls) == [(f"{REF}/1",), (f"{REF}/2",)]  # the board, the id's own row
    _lks_feed(stats, f"{REF}/1", [2], resolved=True)  # another id does not bring it back
    clocks.calls.clear()
    stats.rows(refs, 1.0, sim=False, clocks=clocks)
    assert sorted(clocks.calls) == [(f"{REF}/1",), (f"{REF}/2",)]
    _lks_feed(stats, f"{REF}/2", [4], resolved=True)  # it resolves again
    clocks.calls.clear()
    again = stats.rows(refs, 1.0, sim=False, clocks=clocks)
    assert sorted(clocks.calls) == [(f"{REF}/1", f"{REF}/2"), (f"{REF}/2",)]
    board = [SessionLinkOut.model_validate(r) for r in (*rows, *again) if r["source"] == REF]
    assert [(b.packets, b.dropped, b.out_of_order) for b in board] == [(3, 0, 0), (5, 1, 0)]


def test_a_resolved_row_whose_every_id_stopped_resolving_reads_no_clock() -> None:
    stats = LinkStats()
    _lks_feed(stats, "servo A", [1], resolved=True)
    _lks_feed(stats, "servo A", [2])
    clocks = _LksFakeClocks(_LKS_FACTS)

    (row,) = stats.rows(frozenset(), 1.0, sim=False, clocks=clocks)

    assert clocks.calls == [()]
    assert row["resolved"] is True


def test_a_clock_that_answers_none_leaves_the_p2_defaults() -> None:
    stats = LinkStats()
    _lks_feed(stats, "servo A", [1, 2])
    clocks = _LksFakeClocks(None)

    row = SessionLinkOut.model_validate(stats.rows(frozenset(), 1.0, sim=False, clocks=clocks)[0])

    assert clocks.calls == [("servo A",)]
    assert (row.clock, row.delay_ms, row.resets, row.wraps) == (None, None, 0, 0)


def test_rows_with_no_clocks_are_as_in_p2() -> None:
    refs = frozenset({REF})
    stats = LinkStats(refs)
    _lks_feed(stats, f"{REF}/1", [1, 3], resolved=True)
    _lks_feed(stats, "servo A", [None])

    rows = stats.rows(refs, 1.0, sim=False)

    assert rows == stats.rows(refs, 1.0, sim=False, clocks=None)
    assert [(r["clock"], r["delay_ms"], r["resets"], r["wraps"]) for r in rows] == [
        (None, None, 0, 0)
    ] * 2


def test_source_of_is_public_and_the_longest_ref_wins() -> None:
    stats = LinkStats(frozenset({"usb:A", "usb:A/1"}))

    assert stats.source_of("usb:A/1/x") == "usb:A/1"
    assert stats.source_of("usb:A/1") == "usb:A/1"
    assert stats.source_of("usb:A/2") == "usb:A"
    assert stats.source_of("usb:A") == "usb:A"
    assert stats.source_of("usb:A1") == "usb:A1"
