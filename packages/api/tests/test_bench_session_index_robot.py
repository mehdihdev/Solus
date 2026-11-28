"""SOLUSDEV-330 P10-12: the readers of a robot link's device facts (P10 spec 1.10,
docs/api/bench-sessions.md section 17).

A robot link's connection declares, beside `stamps`, its clock offset per source ref, the device
ids that fold under its computer's row, the alias source of its device ids, the parts its
packets may land on (`allowed`) and the facts of its link row. Device facts are untrusted: each
reader answers an empty value on anything malformed or oversize, never a part of a table; the
allowed table fails closed (nothing lands) for a link's device.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from solus_api.livebench import bench_session_index
from solus_api.livebench.bench_session_index import (
    MAX_LINK_FACT_ENTRIES,
    MAX_STAMPS,
    alias_source_of,
    folds_of,
    link_facts_of,
    offsets_of,
)
from solus_api.livebench.robot_link.link_types import LinkRowFacts
from solus_api.livebench.session_link_types import MAX_SESSION_LINKS

_TBR_FP = "a" * 21 + "-" + "B" * 20 + "_"
_TBR_REF = f"ssh:{_TBR_FP}"
_TBR_OTHER = "ssh:" + "c" * 43
_TBR_DAY_US = 86_400_000_000


class _TbrConn:
    """A connection double whose device facts the test sets (or leaves unset)."""

    def __init__(self, facts: object = None, *, unset: bool = False) -> None:
        if not unset:
            self.device_facts = facts


def _tbr_conn(**tables: Any) -> _TbrConn:
    return _TbrConn(dict(tables))


# ---------------------------------------------------------------------------------- offsets


def test_offsets_read_a_links_offset_by_its_ref() -> None:
    conn = _tbr_conn(offsets={_TBR_REF: -300_000, _TBR_OTHER: _TBR_DAY_US})

    assert offsets_of(conn)() == {_TBR_REF: -300_000, _TBR_OTHER: _TBR_DAY_US}


def test_the_offsets_view_reads_the_facts_again_on_each_call() -> None:
    conn = _tbr_conn(offsets={_TBR_REF: -300_000})
    view = offsets_of(conn)

    conn.device_facts = {"offsets": {_TBR_REF: -290_000}}

    assert view() == {_TBR_REF: -290_000}


@pytest.mark.parametrize(
    "facts",
    [
        None,
        "offsets",
        {"offsets": [(_TBR_REF, 1)]},
        {"offsets": {_TBR_REF: "1"}},
        {"offsets": {_TBR_REF: 1.5}},
        {"offsets": {_TBR_REF: True}},
        {"offsets": {_TBR_REF: _TBR_DAY_US + 1}},
        {"offsets": {_TBR_REF: -_TBR_DAY_US - 1}},
        {"offsets": {"usb:BOARD-0001": 1}},
        {"offsets": {"ssh:short": 1}},
        {"offsets": {"ssh:" + "a" * 42 + "+": 1}},
        {"offsets": {_TBR_REF: 1, 7: 1}},
    ],
    ids=[
        "none",
        "not-a-dict",
        "not-a-table",
        "text",
        "float",
        "bool",
        "past-a-day",
        "before-a-day",
        "not-ssh",
        "short-fingerprint",
        "plus-in-fingerprint",
        "int-key",
    ],
)
def test_malformed_offsets_read_empty(facts: object) -> None:
    assert offsets_of(_TbrConn(facts))() == {}


def test_offsets_past_the_link_bound_read_empty() -> None:
    table = {f"ssh:{index:043d}": index for index in range(MAX_SESSION_LINKS + 1)}

    assert offsets_of(_tbr_conn(offsets=table))() == {}
    assert len(offsets_of(_tbr_conn(offsets=dict(list(table.items())[:-1])))()) == 16


def test_a_connection_without_facts_reads_empty_everywhere() -> None:
    conn = _TbrConn(unset=True)

    assert offsets_of(conn)() == {}
    assert folds_of(conn) == {}
    assert alias_source_of(conn, "/joint_states/a") is None
    assert bench_session_index.allowed_of(conn, "/joint_states/a") is None
    assert link_facts_of(conn) == {}


# ------------------------------------------------------------------------------------ folds


def test_folds_read_each_device_id_under_its_computer() -> None:
    folds = {"/joint_states/elbow": _TBR_REF, "/odom": _TBR_REF, "/solus/lib/arm": _TBR_OTHER}

    assert folds_of(_tbr_conn(folds=folds)) == folds


@pytest.mark.parametrize(
    "table",
    [
        "folds",
        {"/odom": "usb:BOARD-0001"},
        {"/odom": 1},
        {"": _TBR_REF},
        {"x" * 513: _TBR_REF},
        {5: _TBR_REF},
    ],
    ids=["not-a-dict", "not-ssh", "int-value", "empty-id", "long-id", "int-id"],
)
def test_malformed_folds_read_empty(table: object) -> None:
    assert folds_of(_tbr_conn(folds=table)) == {}


def test_folds_past_the_shared_cap_read_empty() -> None:
    table = {f"/topic/{index}": _TBR_REF for index in range(MAX_LINK_FACT_ENTRIES + 1)}

    assert MAX_LINK_FACT_ENTRIES == 4096
    assert folds_of(_tbr_conn(folds=table)) == {}
    del table["/topic/0"]
    assert len(folds_of(_tbr_conn(folds=table))) == MAX_LINK_FACT_ENTRIES


def test_300_link_device_ids_all_fold_and_reach_their_refs_one_offset() -> None:
    """More device ids than `MAX_STAMPS`: no stamps table, so none is cut."""
    ids = [f"/robot/topic_{index}" for index in range(300)]
    conn = _tbr_conn(folds=dict.fromkeys(ids, _TBR_REF), offsets={_TBR_REF: -300_000})

    folds, offsets = folds_of(conn), offsets_of(conn)()

    assert len(ids) > MAX_STAMPS and list(folds) == ids
    assert {offsets[folds[device]] for device in ids} == {-300_000}


# ----------------------------------------------------------------------------- alias source


def test_the_alias_source_of_a_link_device_is_ros2() -> None:
    conn = _tbr_conn(alias_source={"/joint_states/elbow": "ros2"})

    assert alias_source_of(conn, "/joint_states/elbow") == "ros2"
    assert alias_source_of(conn, "/odom") is None


@pytest.mark.parametrize(
    "table",
    ["ros2", {"/odom": "mujoco"}, {"/odom": "ROS2"}, {"/odom": None}, {"/odom": 2}],
    ids=["not-a-dict", "another-word", "upper-case", "none", "int"],
)
def test_any_other_alias_source_reads_none(table: object) -> None:
    assert alias_source_of(_tbr_conn(alias_source=table), "/odom") is None


def test_an_alias_source_table_past_the_cap_reads_none() -> None:
    table = {f"/topic/{index}": "ros2" for index in range(MAX_LINK_FACT_ENTRIES + 1)}

    assert alias_source_of(_tbr_conn(alias_source=table), "/topic/1") is None


# ---------------------------------------------------------------------------------- allowed

_TBR_LINKED = "/joint_states/elbow"


def _tbr_allowed(allowed: object, folds: object = None) -> frozenset[uuid.UUID] | None:
    folds = {_TBR_LINKED: _TBR_REF} if folds is None else folds
    found: frozenset[uuid.UUID] | None = bench_session_index.allowed_of(
        _tbr_conn(allowed=allowed, folds=folds), _TBR_LINKED
    )
    return found


def test_no_allowed_table_is_a_laptop_session_unrestricted() -> None:
    folds = {_TBR_LINKED: _TBR_REF}

    assert bench_session_index.allowed_of(_tbr_conn(folds=folds), _TBR_LINKED) is None
    assert bench_session_index.allowed_of(_TbrConn(unset=True), _TBR_LINKED) is None


def test_a_device_no_link_declared_is_unrestricted() -> None:
    conn = _tbr_conn(allowed=[uuid.uuid4()], folds={_TBR_LINKED: _TBR_REF})

    assert bench_session_index.allowed_of(conn, "usb:BOARD-0001") is None


def test_a_link_device_reads_the_allowed_part_ids() -> None:
    first, second = uuid.uuid4(), uuid.uuid4()

    assert _tbr_allowed([first, str(second), first]) == frozenset({first, second})
    assert _tbr_allowed(frozenset({first})) == frozenset({first})
    assert _tbr_allowed([]) == frozenset()


@pytest.mark.parametrize(
    "folds",
    ["not-a-dict", [(_TBR_LINKED, _TBR_REF)], {f"/t/{n}": _TBR_REF for n in range(4097)}],
    ids=["text", "pairs", "past-the-cap"],
)
def test_unreadable_folds_hold_every_device_to_the_allowed_table(folds: object) -> None:
    part = uuid.uuid4()
    conn = _tbr_conn(allowed=[part], folds=folds)

    assert bench_session_index.allowed_of(conn, "usb:BOARD-0001") == frozenset({part})


@pytest.mark.parametrize(
    "table",
    ["not-a-list", ["not-a-uuid"], [7], [None], {"a": 1}, None, 7],
    ids=["text", "not-a-uuid", "int", "none", "dict", "null", "number"],
)
def test_a_malformed_allowed_table_lands_nothing(table: object) -> None:
    assert _tbr_allowed(table) == frozenset()


def test_an_allowed_table_past_the_cap_lands_nothing() -> None:
    parts = [uuid.uuid4() for _ in range(MAX_LINK_FACT_ENTRIES + 1)]

    assert _tbr_allowed(parts) == frozenset()
    assert len(_tbr_allowed(parts[1:]) or ()) == MAX_LINK_FACT_ENTRIES


class _TbrSession:
    def __init__(self, mode: str, conn: object) -> None:
        self.mode, self.provider, self.conn = mode, "mujoco", conn


def test_ingest_link_of_a_sim_session_limits_nothing() -> None:
    conn = _tbr_conn(allowed=[], folds={_TBR_LINKED: _TBR_REF}, alias_source={})
    session: Any = _TbrSession("sim", conn)
    link = bench_session_index.ingest_link(session, _TBR_LINKED)

    assert (link["source"], link["only"]) == ("mujoco", None)
    assert set(link) == {"source", "only"}


def test_ingest_link_of_a_real_session_reads_the_devices_allowed_table() -> None:
    part = uuid.uuid4()
    conn = _tbr_conn(
        allowed=[part], folds={_TBR_LINKED: _TBR_REF}, alias_source={_TBR_LINKED: "ros2"}
    )
    session: Any = _TbrSession("real", conn)
    linked = bench_session_index.ingest_link(session, _TBR_LINKED)
    board = bench_session_index.ingest_link(session, "usb:BOARD-0001")

    assert (linked["source"], linked["only"]) == ("ros2", frozenset({part}))
    assert (board["source"], board["only"]) == (None, None)


# -------------------------------------------------------------------------------- link rows


def test_link_facts_read_each_computers_row_facts() -> None:
    facts: dict[str, Any] = {
        "carrier": "ssh",
        "late": 3,
        "rejected": 2,
        "fallback_reason": "udp_silent",
    }
    kept = LinkRowFacts(carrier="udp", encoders=["x264"])
    conn = _tbr_conn(link={_TBR_REF: facts, _TBR_OTHER: kept})

    assert link_facts_of(conn) == {
        _TBR_REF: LinkRowFacts.model_validate(facts),
        _TBR_OTHER: kept,
    }


@pytest.mark.parametrize(
    "entry",
    [
        {"carrier": "serial"},
        {"carrier": "udp", "fallback_reason": "because"},
        {"carrier": "udp", "encoders": ["h264"]},
        {"carrier": "udp", "encoders": ["x264"] * 5},
        {"carrier": "udp", "late": -1},
        {"carrier": "udp", "error": 301},
        {"carrier": "udp", "extra": 1},
        "udp",
    ],
    ids=[
        "carrier",
        "fallback",
        "encoder-word",
        "five-encoders",
        "negative-count",
        "error-not-text",
        "extra-key",
        "not-a-dict",
    ],
)
def test_a_link_entry_that_fails_link_row_facts_reads_empty_for_that_ref_alone(
    entry: object,
) -> None:
    conn = _tbr_conn(link={_TBR_REF: entry, _TBR_OTHER: {"carrier": "udp"}})

    assert link_facts_of(conn) == {_TBR_OTHER: LinkRowFacts(carrier="udp")}


def test_a_key_not_an_ssh_ref_reads_alone_and_a_table_past_the_bound_reads_empty() -> None:
    many = {f"ssh:{index:043d}": {"carrier": "udp"} for index in range(MAX_SESSION_LINKS + 1)}
    board = {"usb:BOARD-0001": {"carrier": "ssh"}, _TBR_REF: {"carrier": "udp"}}

    assert link_facts_of(_tbr_conn(link=board)) == {_TBR_REF: LinkRowFacts(carrier="udp")}
    assert link_facts_of(_tbr_conn(link=many)) == {}


# ------------------------------------------------- a relayed device's own entry (P12-15, K8)

_TBR_SERVO = "usb:SERVO1"
_TBR_R13 = "Solus only listens to this device: its driver tried to send."


@pytest.mark.parametrize(
    ("entry", "read"),
    [
        ({"carrier": "ssh", "error": _TBR_R13}, True),
        ({"carrier": "udp", "error": _TBR_R13}, False),
        ({"carrier": "ssh", "error": 13}, False),
        ({"carrier": "ssh", "extra": 1}, False),
    ],
    ids=["relayed", "not-ssh", "error-not-text", "extra-key"],
)
def test_a_relayed_ref_reads_only_when_routed_and_never_costs_the_computers_facts(
    entry: object, read: bool
) -> None:
    computer = LinkRowFacts(carrier="udp", late=3)
    conn = _tbr_conn(link={_TBR_REF: computer, _TBR_SERVO: entry})

    routed = link_facts_of(conn, relayed=frozenset({_TBR_SERVO}))

    shown = {_TBR_SERVO: LinkRowFacts(carrier="ssh", error=_TBR_R13)} if read else {}
    assert routed == {_TBR_REF: computer, **shown}
    assert link_facts_of(conn) == {_TBR_REF: computer}  # not one of the session's refs


def test_with_link_facts_gives_a_relayed_entry_to_the_row_of_the_sessions_own_ref() -> None:
    rows: list[dict[str, Any]] = [
        {"source": _TBR_SERVO, "device_ref": _TBR_SERVO, "carrier": "serial", "status": "stale",
         "packets": 1, "resolved": True},
        {"source": "usb:LOOSE1", "device_ref": None, "carrier": None, "status": "stale",
         "packets": 1, "resolved": False},
    ]  # fmt: skip
    entry = {"carrier": "ssh", "error": _TBR_R13}
    conn = _tbr_conn(link={_TBR_SERVO: entry, "usb:LOOSE1": entry})

    shown = bench_session_index.with_link_facts(rows, conn)

    assert (shown[0]["error"], shown[0]["carrier"]) == (_TBR_R13, "ssh")
    assert shown[1] == rows[1]  # a ref the session never named reads nothing
