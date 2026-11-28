"""SOLUSDEV-330 P10-12: one link row per robot computer (P10 spec 1.9 and 1.10,
docs/api/bench-sessions.md section 7, "A robot computer's row").

Every device id a robot link emits folds under its computer's ref (`ssh:<fp>`), so one row
counts all its channels, resolved and unresolved. The row's carrier and its link counters are
the link's `LinkRowFacts`, applied where the session is presented. A row of any other source
dumps exactly as before.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from solus_api.livebench.bench_session_index import folds_view, with_link_facts
from solus_api.livebench.robot_link.link_types import LinkRowFacts
from solus_api.livebench.session_link_stats import LinkStats

_TLF_REF = "ssh:" + "f" * 43
_TLF_BOARD = "usb:BOARD-0001"
_TLF_AT = datetime(2026, 11, 23, tzinfo=UTC)
#: every key a P2/P3 row dumps, in its order: no P10 key
_TLF_HEAD_KEYS = [
    "source",
    "device_ref",
    "brain_id",
    "label",
    "carrier",
    "status",
    "error",
    "rate_hz",
    "packets",
    "dropped",
    "lost_pct",
    "out_of_order",
    "resets",
    "wraps",
    "delay_ms",
    "last_at",
    "clock",
    "resolved",
]
#: a robot computer's row: the five P10 keys after `resolved` (§7)
_TLF_P10_KEYS = ["late", "rejected", "fallback_reason", "encoders", "via_brain_id"]
_TLF_SENTENCE = "The link to the robot computer was lost."


class _TlfConn:
    def __init__(self, facts: dict[str, Any] | None = None) -> None:
        self.device_facts = facts or {}


def _tlf_stats() -> LinkStats:
    folds = {"/joint_states/elbow": _TLF_REF, "/odom": _TLF_REF, "/scan": _TLF_REF}
    return LinkStats((_TLF_BOARD, _TLF_REF), folds=folds)


def test_a_folded_device_id_answers_its_computers_ref() -> None:
    stats = _tlf_stats()

    assert stats.source_of("/odom") == _TLF_REF
    assert stats.source_of(f"{_TLF_BOARD}/3") == _TLF_BOARD
    assert stats.source_of("/not/folded") == "/not/folded"


def test_a_fold_wins_over_a_ref_the_device_id_extends() -> None:
    stats = LinkStats((_TLF_BOARD,), folds={f"{_TLF_BOARD}/3": _TLF_REF})

    assert stats.source_of(f"{_TLF_BOARD}/3") == _TLF_REF


def test_resolved_and_unresolved_device_ids_of_a_link_make_one_row() -> None:
    stats = _tlf_stats()

    stats.note("/joint_states/elbow", 1, 10.0, _TLF_AT, resolved=True)
    stats.note("/odom", 1, 10.1, _TLF_AT, resolved=False)
    stats.note("/scan", None, 10.2, _TLF_AT, resolved=False)
    rows = stats.rows((_TLF_BOARD, _TLF_REF), 10.3, sim=False)

    assert [(row["source"], row["packets"], row["resolved"]) for row in rows] == [
        (_TLF_REF, 3, True)
    ]
    assert rows[0]["device_ref"] == _TLF_REF


def test_a_link_whose_devices_never_resolved_is_one_unresolved_row() -> None:
    stats = _tlf_stats()

    stats.note("/odom", 1, 10.0, _TLF_AT, resolved=False)
    stats.note("/scan", 1, 10.1, _TLF_AT, resolved=False)
    rows = stats.rows((_TLF_REF,), 10.2, sim=False)

    assert [(row["source"], row["packets"], row["resolved"]) for row in rows] == [
        (_TLF_REF, 2, False)
    ]
    assert rows[0]["device_ref"] is None


def test_a_row_without_facts_dumps_exactly_as_before() -> None:
    stats = LinkStats((_TLF_BOARD,))
    stats.note(f"{_TLF_BOARD}/1", 1, 10.0, _TLF_AT, resolved=True)
    stats.note("raw/1", None, 10.0, _TLF_AT, resolved=False)

    rows = stats.rows((_TLF_BOARD,), 10.1, sim=False)

    assert [list(row) for row in rows] == [_TLF_HEAD_KEYS, _TLF_HEAD_KEYS]
    assert with_link_facts(rows, _TlfConn()) == rows
    assert with_link_facts(rows, object()) == rows


def test_a_links_row_reads_its_facts_and_no_other_row_does() -> None:
    stats = _tlf_stats()
    stats.note("/odom", 1, 10.0, _TLF_AT, resolved=True)
    stats.note(f"{_TLF_BOARD}/1", 1, 10.0, _TLF_AT, resolved=True)
    facts = LinkRowFacts(
        carrier="ssh",
        late=4,
        rejected=2,
        fallback_reason="udp_silent",
        error=_TLF_SENTENCE,
        encoders=["x264", "vp8"],
    )
    rows = stats.rows((_TLF_BOARD, _TLF_REF), 10.1, sim=False)

    shown = with_link_facts(rows, _TlfConn({"link": {_TLF_REF: facts}}))

    by_source = {row["source"]: row for row in shown}
    assert list(by_source[_TLF_REF]) == [*_TLF_HEAD_KEYS, *_TLF_P10_KEYS]
    assert by_source[_TLF_REF]["via_brain_id"] is None
    assert {
        key: by_source[_TLF_REF][key]
        for key in ("carrier", "late", "rejected", "fallback_reason", "error", "encoders")
    } == {
        "carrier": "ssh",
        "late": 4,
        "rejected": 2,
        "fallback_reason": "udp_silent",
        "error": _TLF_SENTENCE,
        "encoders": ["x264", "vp8"],
    }
    assert by_source[_TLF_BOARD] == {row["source"]: row for row in rows}[_TLF_BOARD]
    assert rows[0].get("late") is None  # the rows given are not touched


def test_a_links_row_follows_its_carrier_as_the_facts_change() -> None:
    stats = _tlf_stats()
    stats.note("/odom", 1, 10.0, _TLF_AT, resolved=True)
    rows = stats.rows((_TLF_REF,), 10.1, sim=False)
    conn = _TlfConn({"link": {_TLF_REF: {"carrier": "udp"}}})

    first = with_link_facts(rows, conn)[0]["carrier"]
    conn.device_facts = {"link": {_TLF_REF: {"carrier": "ssh", "fallback_reason": "udp_stopped"}}}
    then = with_link_facts(rows, conn)[0]

    assert (first, then["carrier"], then["fallback_reason"]) == ("udp", "ssh", "udp_stopped")


def test_a_device_the_link_folds_after_the_stats_were_made_counts_in_its_computers_row() -> None:
    conn = _TlfConn({"folds": {}})
    stats = LinkStats((_TLF_REF,), folds=folds_view(conn))
    conn.device_facts = {"folds": {"/odom": _TLF_REF}}  # the link connected: a new table

    stats.note("/odom", 1, 10.0, _TLF_AT, resolved=True)
    stats.note("/odom", 2, 10.1, _TLF_AT, resolved=False)
    rows = stats.rows((_TLF_REF,), 10.2, sim=False)

    assert stats.source_of("/odom") == _TLF_REF
    assert [(row["source"], row["packets"], row["resolved"]) for row in rows] == [
        (_TLF_REF, 2, True)
    ]
    assert rows[0]["device_ref"] == _TLF_REF


def test_the_folds_view_reads_a_table_once_and_fails_empty_when_it_turns_malformed() -> None:
    table = {"/odom": _TLF_REF}
    conn = _TlfConn({"folds": table})
    view = folds_view(conn)

    first = view()
    assert view() is first  # the same table: no copy, no second check
    assert first == table and first is not table
    conn.device_facts = {"folds": {"/odom": "not an ssh ref"}}
    assert view() == {}
    conn.device_facts = {}
    assert view() == {}


def _tlf_brains(*tables: dict[str, str]) -> tuple[Any, list[_TlfConn]]:
    from solus_api.hardware.local_runtime import BrainsConnection

    links = [_TlfConn({"folds": table, "link": {}}) for table in tables]
    return BrainsConnection(links), links  # type: ignore[arg-type]


def test_the_folds_view_of_several_brains_checks_their_tables_once_while_they_stand(
    monkeypatch: Any,
) -> None:
    """W4: a robot of several brains reads one checked table per packet, re-checked only when
    a brain's own folds table changes."""
    from solus_api.livebench import bench_session_index as index

    other = "ssh:" + "e" * 43
    conn, links = _tlf_brains({"/odom": _TLF_REF}, {f"/j/{n}": other for n in range(3000)})
    checks: list[int] = []
    real = index.folds_of
    monkeypatch.setattr(index, "folds_of", lambda c: checks.append(1) or real(c))
    view = folds_view(conn)

    first = view()
    assert all(view() is first for _ in range(50)) and len(checks) == 1
    links[0].device_facts = {"folds": {"/odom": _TLF_REF, "/scan": _TLF_REF}, "link": {}}
    assert view()["/scan"] == _TLF_REF and len(checks) == 2


def test_a_rows_clock_facts_read_the_folds_a_constant_number_of_times() -> None:
    reads: list[int] = []
    folds = {f"/j/{n}": _TLF_REF for n in range(200)}
    stats = LinkStats((_TLF_REF,), folds=lambda: reads.append(1) or folds)
    for n in range(200):
        stats.note(f"/j/{n}", 1, 10.0, _TLF_AT, resolved=True)
    seen: list[list[str]] = []
    clocks: Any = type("Clocks", (), {"facts": lambda self, ids: seen.append(ids)})()
    reads.clear()

    stats.rows((_TLF_REF,), 10.1, sim=False, clocks=clocks)

    assert len(seen[0]) == 200 and len(reads) <= 2
