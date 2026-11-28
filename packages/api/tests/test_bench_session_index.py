"""SOLUSDEV-330 P1: the pure answers `SessionManager` gives over its session records — who
holds a board, who owns a still-unresolved device, a session's owner and roots — and what a
widen changes. No manager, no connection: plain records in, answers out."""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
from solus_api.connectors.live import LiveStatus
from solus_api.livebench import bench_session_index as index
from solus_api.livebench.bench_subject_types import MAX_SUBJECT_PARTS, BenchSubject

ENDED = datetime(2026, 1, 1, tzinfo=UTC)


@dataclass
class _BsiLink:
    """A connection double: only the link status the index asks for."""

    link: LiveStatus = LiveStatus.CONNECTED
    device_facts: Any = None  # what a connection declares about its devices, per fact table

    def status(self) -> LiveStatus:
        return self.link


@dataclass
class _BsiSession:
    """A session record double: only the fields the index reads."""

    owner_user_id: uuid.UUID | None = None
    device_refs: frozenset[str] = frozenset()
    conn: _BsiLink | None = field(default_factory=_BsiLink)  # None while the session is starting
    ended_at: datetime | None = None
    roots: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)
    raw_devices: dict[str, None] = field(default_factory=dict)
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    device: dict[str, Any] | None = None
    mode: str = "real"
    provider: str = "fake"  # the protocol's field; only a sim session's ingest reads it
    device_ids: dict[str, None] = field(default_factory=dict)
    resolved_devices: dict[str, None] = field(default_factory=dict)


def test_known_resolved_is_a_device_the_session_ingested_as_resolved() -> None:
    """What the tap asks before an ingest (§6): a device the session ingested as resolved and
    does not remember as unresolved. Being listed says nothing either way: the list is capped,
    so a device the session cannot list is still known, and a listed one may never have
    resolved."""
    session = _BsiSession(
        device_ids={"arm/1": None, "serial:a": None, "serial:new": None},
        resolved_devices={"arm/1": None, "arm/unlisted": None, "serial:back": None},
        raw_devices={"serial:a": None, "serial:back": None},
    )

    assert index.known_resolved(session, "arm/1") is True
    assert index.known_resolved(session, "arm/unlisted") is True
    assert index.known_resolved(session, "serial:a") is False
    assert index.known_resolved(session, "serial:new") is False  # listed, never resolved
    assert index.known_resolved(session, "serial:back") is False  # remembered since
    assert index.known_resolved(_BsiSession(), "arm/1") is False


def test_presentable_is_a_display_entry_a_configured_channel_could_declare() -> None:
    """The `channel_display` entries the manager passes on: a display, a range, or both, as a
    configured channel validates them. Anything else is dropped."""
    angle = {"display": "angle", "range": {"min": -90.0, "max": 90.0}}

    assert index.presentable(angle) is True
    assert index.presentable({"display": "angle"}) is True
    assert index.presentable({"range": {"min": 0.0, "max": 1.0}}) is True
    assert index.presentable({}) is False
    assert index.presentable({"display": "angle", "unit": "deg"}) is False  # not presentation
    assert index.presentable({"display": "no such display"}) is False
    assert index.presentable("angle") is False


def test_declared_reads_one_fact_table_for_a_device_the_sessions_list() -> None:
    """Malformed entries are dropped, a name two sessions disagree on is left out, and a
    session that is starting, or does not list the device, declares nothing."""
    listed = {"arm/1": None}

    def session(table: Any, **fields: Any) -> _BsiSession:
        link = _BsiLink(device_facts={"channel_roles": {"arm/1": table}})
        return _BsiSession(conn=link, device_ids=dict(listed), **fields)

    first = session({"amps": "primary", "volts": "primary", "bad": 3, 7: "primary"})
    second = session({"amps": "primary", "volts": "diagnostic"})
    elsewhere = _BsiSession(conn=_BsiLink(device_facts={"channel_roles": {"arm/1": {"x": "a"}}}))
    starting = _BsiSession(conn=None, device_ids=dict(listed))
    bare = _BsiSession(conn=_BsiLink(device_facts="no table"), device_ids=dict(listed))

    def read(*sessions: _BsiSession, device: str = "arm/1") -> dict[str, Any]:
        return index.declared(sessions, device, "channel_roles", lambda role: role == "primary")

    assert read(first) == {"amps": "primary", "volts": "primary"}
    assert read(first, second, elsewhere, starting) == {"amps": "primary"}
    assert read(first, bare) == {}  # a session that declares nothing agrees on no name
    assert read(elsewhere, starting) == {}
    assert read(first, device="arm/2") == {}
    assert index.declared([], "arm/1", "channel_roles", bool) == {}


def test_stamps_of_keeps_the_valid_entries_of_a_connections_stamps_fact() -> None:
    """SOLUSDEV-330 P3: who stamps each board's data, as its connection declares it. Device
    input is untrusted: a key must be a 1 to 512 character string and a value one of the
    three words; at most 64 entries are kept."""
    table: dict[Any, Any] = {
        "usb:A": "host",
        "usb:B": "device",
        "usb:C": "per_packet",
        "usb:D": "unknown",  # the registry's undeclared word is no entry
        "usb:E": "sometimes",
        "": "host",
        "x" * 513: "host",
        7: "host",
        "usb:F": ["host"],
    }
    link = _BsiLink(device_facts={"stamps": table, "channel_roles": {}})
    assert index.stamps_of(link) == {"usb:A": "host", "usb:B": "device", "usb:C": "per_packet"}
    many = _BsiLink(device_facts={"stamps": {f"usb:{n:03}": "host" for n in range(100)}})
    kept = index.stamps_of(many)
    assert len(kept) == 64
    assert list(kept) == [f"usb:{n:03}" for n in range(64)]


@pytest.mark.parametrize("facts", [None, "no table", {}, {"stamps": "host"}, {"stamps": None}])
def test_stamps_of_reads_nothing_for_a_connection_with_no_stamps_table(facts: Any) -> None:
    assert index.stamps_of(_BsiLink(device_facts=facts)) == {}
    assert index.stamps_of(object()) == {}  # a connection with no facts at all


def test_raw_full_is_a_real_session_at_its_cap_asked_about_one_more_device() -> None:
    """The cap on remembered unresolved devices fails closed (§6): a device the session already
    remembers is never one more, and a sim session keeps none, so it is never full."""
    held = {"serial:a": None, "serial:b": None}
    real = _BsiSession(raw_devices=dict(held))

    assert index.raw_full(real, "serial:c", 2) is True
    assert index.raw_full(real, "serial:c", 1) is True  # past the cap is still full
    assert index.raw_full(real, "serial:a", 2) is False
    assert index.raw_full(real, "serial:c", 3) is False
    assert index.raw_full(_BsiSession(), "serial:c", 0) is True
    assert index.raw_full(_BsiSession(raw_devices=dict(held), mode="sim"), "serial:c", 2) is False
    assert real.raw_devices == held  # nothing given is changed


def test_holders_are_the_callers_open_sessions_with_the_asked_refs_they_hold() -> None:
    me, mate = uuid.uuid4(), uuid.uuid4()
    mine = _BsiSession(me, frozenset({"usb:A", "usb:B"}))
    second = _BsiSession(me, frozenset({"usb:C"}))
    sessions = [
        mine,
        _BsiSession(mate, frozenset({"usb:D"})),
        _BsiSession(None, frozenset({"usb:E"})),
        _BsiSession(me, frozenset({"usb:F"}), conn=None),  # still starting
        _BsiSession(me, frozenset({"usb:G"}), ended_at=ENDED),
        _BsiSession(me),  # opened no board
        second,
    ]
    asked = ["usb:A", "usb:C", "usb:D", "usb:E", "usb:F", "usb:G", "usb:Z"]

    assert index.holders(sessions, me, asked) == [
        (mine.id, frozenset({"usb:A"})),
        (second.id, frozenset({"usb:C"})),
    ]
    assert index.holders(sessions, mate, asked) == [(sessions[1].id, frozenset({"usb:D"}))]
    assert index.holders(sessions, me, ["usb:Z"]) == []
    assert index.holders(sessions, me, []) == []
    assert index.holders([], me, asked) == []
    assert index.holders(sessions, uuid.uuid4(), asked) == []


@pytest.mark.parametrize("link", [LiveStatus.CONNECTED, LiveStatus.STREAMING])
def test_holders_leaves_out_a_session_whose_link_is_down(link: LiveStatus) -> None:
    """A dead session holds nothing: its pump has finished, so no board is open behind it."""
    me = uuid.uuid4()
    dead = _BsiSession(me, frozenset({"usb:A"}), conn=_BsiLink(LiveStatus.DISCONNECTED))
    live = _BsiSession(me, frozenset({"usb:A", "usb:B"}), conn=_BsiLink(link))

    assert index.holders([dead, live], me, ["usb:A"]) == [(live.id, frozenset({"usb:A"}))]
    assert index.holders([dead], me, ["usb:A"]) == []


def test_holders_leaves_out_a_brain_the_session_could_not_open() -> None:
    """A brain listed as unreachable was never opened, so the session does not hold it."""
    me = uuid.uuid4()
    unreachable = [
        {"device_ref": "usb:B", "error": "No such device"},
        {"device_ref": None, "error": "This brain has no device"},  # a brain with no ref
        "not a row",
    ]
    half = _BsiSession(me, frozenset({"usb:A", "usb:B"}), device={"unreachable": unreachable})
    odd = _BsiSession(me, frozenset({"usb:C"}), device={"unreachable": "usb:C"})  # no list
    plain = _BsiSession(me, frozenset({"usb:D"}), device={"device_ref": "usb:D"})

    assert index.holders([half, odd, plain], me, ["usb:A", "usb:B", "usb:C", "usb:D"]) == [
        (half.id, frozenset({"usb:A"})),
        (odd.id, frozenset({"usb:C"})),
        (plain.id, frozenset({"usb:D"})),
    ]
    assert index.holders([half], me, ["usb:B"]) == []
    assert half.device == {"unreachable": unreachable}  # nothing given is changed


def test_widened_with_no_picks_takes_everything() -> None:
    """`part_ids` None is a start that picked nothing: the filter is cleared and a `parts`
    subject becomes its whole robot."""
    robot, part = uuid.uuid4(), uuid.uuid4()
    picked = BenchSubject(kind="parts", root_id=robot, name="Arm", part_ids=[part])
    whole = BenchSubject(kind="robot", root_id=robot, name="Arm")
    lone = BenchSubject(kind="part", root_id=part, name="Board")
    only = {part}

    assert index.widened(only, picked, None) == (None, whole)
    assert index.widened(only, None, None) == (None, None)
    assert index.widened(None, whole, None) == (None, whole)
    assert index.widened(None, lone, None) == (None, lone)
    assert only == {part} and picked.part_ids == [part]  # nothing given is changed
    assert index.widened(only, picked, []) == (only, picked)  # no parts carried: a no-op


def test_raw_device_owners_names_each_unresolved_device_under_its_sessions_owner() -> None:
    owner, later = uuid.uuid4(), uuid.uuid4()
    sessions = [
        _BsiSession(owner, raw_devices={"serial:a": None, "serial:b": None}),
        _BsiSession(None, raw_devices={"serial:c": None}),
        _BsiSession(later, raw_devices={"serial:b": None}),  # the later record wins a device
        _BsiSession(owner),
    ]

    assert index.raw_device_owners(sessions) == {
        "serial:a": owner,
        "serial:b": later,
        "serial:c": None,
    }
    assert index.raw_device_owners([]) == {}


def test_owner_of_and_roots_of_read_one_record_and_hand_back_a_copy() -> None:
    owner, part, robot = (uuid.uuid4() for _ in range(3))
    session = _BsiSession(owner, roots={part: robot})

    assert index.owner_of(session) == owner
    assert index.owner_of(_BsiSession()) is None
    roots = index.roots_of(session)
    assert roots == {part: robot}
    roots[uuid.uuid4()] = robot
    assert session.roots == {part: robot}  # the record's own mapping is not the caller's


def test_widened_adds_new_picks_to_the_filter_and_to_the_subject_in_order() -> None:
    robot, first, second, third = (uuid.uuid4() for _ in range(4))
    subject = BenchSubject(kind="parts", root_id=robot, name="Arm", part_ids=[first])
    only = {first}

    wider_only, wider_subject = index.widened(only, subject, [second, first, third, second])

    assert wider_only == {first, second, third}
    assert wider_subject is not None and wider_subject.part_ids == [first, second, third]
    assert wider_subject.model_copy(update={"part_ids": [first]}) == subject
    assert only == {first} and subject.part_ids == [first]  # nothing given is changed


def test_widened_leaves_what_already_takes_everything_as_it_is() -> None:
    robot, part = uuid.uuid4(), uuid.uuid4()
    whole = BenchSubject(kind="robot", root_id=robot, name="Arm")

    assert index.widened(None, whole, [part]) == (None, whole)
    assert index.widened(None, None, [part]) == (None, None)
    assert index.widened({robot}, None, [part]) == ({robot, part}, None)
    assert index.widened({robot}, whole, [part]) == ({robot, part}, whole)


def test_widened_refuses_to_pass_the_part_cap() -> None:
    held = [uuid.uuid4() for _ in range(MAX_SUBJECT_PARTS - 1)]
    subject = BenchSubject(kind="parts", name="Arm", part_ids=held)

    only, wider = index.widened(set(held), subject, [uuid.uuid4()])  # exactly the cap is fine
    assert only is not None and len(only) == MAX_SUBJECT_PARTS
    assert wider is not None and len(wider.part_ids) == MAX_SUBJECT_PARTS

    with pytest.raises(ValueError):
        index.widened(set(held), subject, [uuid.uuid4(), uuid.uuid4()])
    with pytest.raises(ValueError):  # a filter with no subject is held to the same cap
        index.widened(set(held), None, [uuid.uuid4(), uuid.uuid4()])
    assert index.widened(set(held), subject, held[:3]) == (set(held), subject)  # nothing new


def test_state_of_is_ended_then_starting_then_the_links_own_status() -> None:
    """A record's `status` and `link` (SOLUSDEV-330 P2): an ended session reads disconnected
    whatever its connection says, a starting one has no connection yet, an active one reads
    its connection's link."""
    streaming = _BsiLink(LiveStatus.STREAMING)

    assert index.state_of(_BsiSession(conn=streaming)) == ("active", "streaming")
    assert index.state_of(_BsiSession(conn=None)) == ("starting", "disconnected")
    ended = _BsiSession(conn=streaming, ended_at=ENDED)
    assert index.state_of(ended) == ("ended", "disconnected")
