"""SOLUSDEV-330 P1: the answers `SessionManager` gives over its session records — who holds a
board, who owns a still-unresolved device, a session's owner and roots — and what a widen
changes. Pure functions: records in, answers out, nothing given is changed. The manager owns
the records and delegates here in one line each, which keeps `sessions.py` inside its line
budget (docs/api/bench-sessions.md §4 and §6)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from collections.abc import Set as AbstractSet
from datetime import datetime
from functools import partial
from itertools import islice
from typing import Any, Final, Literal, Protocol, TypedDict, cast
from uuid import UUID

from pydantic import ValidationError

from solus_api.connectors.live import LiveStatus
from solus_api.hardware.config import TelemetryChannel
from solus_api.livebench.bench_subject_types import MAX_SUBJECT_PARTS, BenchSubject
from solus_api.livebench.robot_link.link_types import LinkRowFacts
from solus_api.livebench.session_link_types import (
    MAX_SESSION_LINKS,
    LinkCarrier,
    RobotLinkRowOut,
)
from solus_api.livebench.session_stream_types import MAX_SESSION_STREAM_ROWS, SessionStreamOut


class LinkedConnection(Protocol):
    """The one thing these answers ask of a session's connection: whether its link is up."""

    def status(self) -> LiveStatus: ...


class IndexedSession(Protocol):
    """The fields of a session record these answers read."""

    @property
    def id(self) -> UUID: ...

    @property
    def owner_user_id(self) -> UUID | None: ...

    @property
    def conn(self) -> LinkedConnection | None: ...  # None while the session is starting

    @property
    def ended_at(self) -> datetime | None: ...

    @property
    def device(self) -> Mapping[str, Any] | None: ...  # its `unreachable` rows: brains not opened

    @property
    def device_refs(self) -> frozenset[str]: ...

    @property
    def roots(self) -> Mapping[UUID, UUID]: ...

    @property
    def raw_devices(self) -> Mapping[str, None]: ...

    @property
    def mode(self) -> str: ...  # "sim" or "real"

    @property
    def provider(self) -> str: ...  # a sim session's provider tag is its ingest source

    @property
    def device_ids(self) -> Mapping[str, None]: ...  # the devices the session lists

    @property
    def resolved_devices(self) -> Mapping[str, None]: ...  # those it ingested as resolved


def _open_refs(session: IndexedSession) -> frozenset[str]:
    """The boards the session has open now: none while it starts, once it ended, or once its
    link is down (its pump has finished, what the manager's sweep ends); else the boards it
    set out to open, less each one its device record lists as unreachable (never opened) and
    each robot computer whose link has ended (`down_refs`, SOLUSDEV-330 P10: a link does not
    reconnect itself, so a new start reopens it)."""
    conn = session.conn
    if conn is None or session.ended_at is not None or conn.status() is LiveStatus.DISCONNECTED:
        return frozenset()
    rows = (session.device or {}).get("unreachable")
    rows = rows if isinstance(rows, list) else []
    never = {row.get("device_ref") for row in rows if isinstance(row, Mapping)}
    return session.device_refs - never - _down_refs(conn)


def _down_refs(conn: object) -> frozenset[str]:
    """The connection's ended links' computers, duck-typed; anything malformed reads none."""
    down = getattr(conn, "down_refs", None)
    refs = down() if callable(down) else None
    return refs if isinstance(refs, frozenset) else frozenset()


def holders(
    sessions: Iterable[IndexedSession], user_id: UUID, device_refs: Iterable[str]
) -> list[tuple[UUID, frozenset[str]]]:
    """The caller's own ACTIVE sessions that have one of `device_refs` open now, in the order
    given, each with the asked refs it holds. A starting or ended session is no holder, nor is
    one whose link is down, nor is anyone else's: a start attaches only to its caller's
    sessions. A brain the session could not open is not held."""
    asked = frozenset(device_refs)
    held = [
        (session.id, _open_refs(session) & asked)
        for session in sessions
        if session.owner_user_id == user_id
    ]
    return [(session_id, refs) for session_id, refs in held if refs]


def raw_device_owners(sessions: Iterable[IndexedSession]) -> dict[str, UUID | None]:
    """Every device that still resolves to nothing → the owner of the session streaming it.
    Only a real session remembers such devices; once one resolves in a real session, the
    manager drops it from every session given here. Where two records saw a device, the later
    one given wins."""
    return {device: session.owner_user_id for session in sessions for device in session.raw_devices}


def raw_full(session: IndexedSession, device_id: str, kept: int) -> bool:
    """Whether a real session already remembers `kept` unresolved devices and `device_id` is
    not one of them. A packet of it that resolves to nothing is then refused: a device the
    session cannot remember would be shown on every read (§6), so the cap fails closed."""
    remembered = session.raw_devices
    return session.mode == "real" and len(remembered) >= kept and device_id not in remembered


def known_resolved(session: IndexedSession, device_id: str) -> bool:
    """Whether the session knows the device as resolved: it ingested it as resolved and does
    not remember it as unresolved. Listing it says nothing: `device_ids` is capped, and a part
    the session has no room to list still resolves. A device it has not seen, or that is past
    the resolved devices it keeps, is not known (§6): the tap remembers such a device before
    its packet is ingested, so the order fails closed."""
    return device_id in session.resolved_devices and device_id not in session.raw_devices


def presentable(value: object) -> bool:
    """A `channel_display` entry a configured channel could have declared."""
    if not isinstance(value, dict) or not value or not set(value) <= {"display", "range"}:
        return False
    try:
        TelemetryChannel.model_validate({"name": "channel", **value})
    except ValidationError:
        return False
    return True


def declared(
    sessions: Iterable[IndexedSession], device_id: str, fact: str, valid: Callable[[Any], bool]
) -> dict[str, Any]:
    """One device-fact table's entries (`channel_roles`, `channel_display`) for a device the
    given sessions list, as their connections declare it: malformed entries dropped, a name two
    sessions disagree on left out. A session that is still starting declares nothing."""
    candidates: list[dict[str, Any]] = []
    for session in sessions:
        if session.conn is None or device_id not in session.device_ids:
            continue
        facts = getattr(session.conn, "device_facts", None)
        table = facts.get(fact) if isinstance(facts, dict) else None
        found = table.get(device_id) if isinstance(table, dict) else None
        candidates.append(
            {name: value for name, value in found.items() if isinstance(name, str) and valid(value)}
            if isinstance(found, dict)
            else {}
        )
    if not candidates:
        return {}
    return {
        name: value
        for name, value in candidates[0].items()
        if all(other.get(name) == value for other in candidates[1:])
    }


#: SOLUSDEV-330 P3: the entries of a connection's `stamps` fact a session's clock reads
MAX_STAMPS: Final = 64
_STAMPS_REF_CHARS: Final = 512
_STAMPS_WORDS: Final = frozenset({"host", "device", "per_packet"})


def stamps_of(conn: object) -> dict[str, str]:
    """Who stamps each board's data, as the connection's `device_facts["stamps"]` declares it
    (device ref → `host`, `device` or `per_packet`): at most `MAX_STAMPS` entries whose key is
    a 1 to 512 character string and whose value is one of the three words; anything else
    reads `{}`. Device facts are untrusted, so they are read with `getattr` and bounded."""
    facts = getattr(conn, "device_facts", None)
    table = facts.get("stamps") if isinstance(facts, dict) else None
    if not isinstance(table, dict):
        return {}
    valid = ((ref, word) for ref, word in table.items() if _stamps_entry(ref, word))
    return dict(islice(valid, MAX_STAMPS))


def _stamps_entry(ref: object, word: object) -> bool:
    if not isinstance(ref, str) or not 1 <= len(ref) <= _STAMPS_REF_CHARS:
        return False
    return isinstance(word, str) and word in _STAMPS_WORDS


#: SOLUSDEV-330 P10: a robot link's device-fact tables (spec 1.10): `folds`, `alias_source` and
#: `allowed` hold at most this many entries each; `offsets` and `link` one per link of a session
MAX_LINK_FACT_ENTRIES: Final = 4096
#: a link's offset (host minus robot, µs) is within a day either way
LINK_OFFSET_MAX_US: Final = 86_400_000_000
#: a robot computer's device ref: `ssh:` and its host key's unpadded base64url SHA-256
_SSH_REF: Final = re.compile(r"ssh:[A-Za-z0-9_-]{43}")
_ALIAS_SOURCES: Final = frozenset({"ros2"})
_DEVICE_ID_CHARS: Final = 512


def _fact_table(conn: object, name: str, kind: type[Any] | tuple[type[Any], ...], cap: int) -> Any:
    """One device-fact table of the connection's, when it is a `kind` of at most `cap`
    entries; else None. Device facts are untrusted: read with `getattr`, never trusted."""
    facts = getattr(conn, "device_facts", None)
    table = facts.get(name) if isinstance(facts, dict) else None
    return table if isinstance(table, kind) and len(table) <= cap else None


def _is_ssh_ref(ref: object) -> bool:
    return isinstance(ref, str) and _SSH_REF.fullmatch(ref) is not None


def _is_offset(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    return abs(value) <= LINK_OFFSET_MAX_US


def _read_offsets(conn: object) -> dict[str, int]:
    table = _fact_table(conn, "offsets", dict, MAX_SESSION_LINKS)
    if table is None or not all(_is_ssh_ref(k) and _is_offset(v) for k, v in table.items()):
        return {}
    return dict(table)


def offsets_of(conn: object) -> Callable[[], Mapping[str, int]]:
    """A view of a robot link's clock offsets (source ref → host minus robot, µs) that reads
    `device_facts["offsets"]` again at each call, so the session clock follows the link's
    refined offset. Keys are `ssh:` refs, at most `MAX_SESSION_LINKS`, values ints within a day;
    anything else reads `{}`."""
    return partial(_read_offsets, conn)


def _is_device_id(device_id: object) -> bool:
    return isinstance(device_id, str) and 1 <= len(device_id) <= _DEVICE_ID_CHARS


def folds_of(conn: object) -> Mapping[str, str]:
    """Each device id a robot link emits → its computer's `ssh:` ref, at most
    `MAX_LINK_FACT_ENTRIES`; anything malformed reads `{}`."""
    table = _fact_table(conn, "folds", dict, MAX_LINK_FACT_ENTRIES)
    if table is None or not all(_is_device_id(k) and _is_ssh_ref(v) for k, v in table.items()):
        return {}
    return dict(table)


def folds_view(conn: object) -> Callable[[], Mapping[str, str]]:
    """`folds_of(conn)` read live (a link sets a new table as it folds devices in): the same
    table of the same size answers its kept checked copy, no copy or check per packet."""
    seen: list[Any] = [None, -1, {}]  # the raw table, its size, its checked copy

    def read() -> Mapping[str, str]:
        table = _fact_table(conn, "folds", dict, MAX_LINK_FACT_ENTRIES)  # None: reads `{}`
        size = -1 if table is None else len(table)
        if size < 0 or table is not seen[0] or size != seen[1]:
            seen[:] = [table, size, folds_of(conn)]
        return cast("Mapping[str, str]", seen[2])

    return read


def alias_source_of(conn: object, device_id: str) -> str | None:
    """The alias source a device id resolves under (`ros2`, a robot link's), else None. Read
    for every packet: one lookup in a table of at most `MAX_LINK_FACT_ENTRIES`."""
    table = _fact_table(conn, "alias_source", dict, MAX_LINK_FACT_ENTRIES)
    word = table.get(device_id) if table is not None else None
    return word if isinstance(word, str) and word in _ALIAS_SOURCES else None


def _part_id(value: object) -> UUID | None:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(value) if isinstance(value, str) else None
    except ValueError:
        return None


def allowed_of(conn: object, device_id: str) -> frozenset[UUID] | None:
    """The only parts `device_id`'s packet may land on, or None (unrestricted). None when the
    connection declares no `allowed` table (no robot link: a laptop session, as before P10) or
    when its `folds` table reads and does not hold the device (a laptop board beside the
    computer). Otherwise (a link's device, or `folds` malformed or past its cap) the `allowed`
    part ids; a table not a list/tuple/set/frozenset, holding anything not a part id, or past
    `MAX_LINK_FACT_ENTRIES` lands nothing: every bound fails closed."""
    facts = getattr(conn, "device_facts", None)
    if not isinstance(facts, dict) or "allowed" not in facts:
        return None
    folds = _fact_table(conn, "folds", dict, MAX_LINK_FACT_ENTRIES)
    if folds is not None and device_id not in folds:
        return None
    table = _fact_table(conn, "allowed", (list, tuple, set, frozenset), MAX_LINK_FACT_ENTRIES)
    parts = [_part_id(value) for value in table or ()]
    if table is None or any(part is None for part in parts):
        return frozenset()
    return frozenset(part for part in parts if part is not None)


def link_facts_of(
    conn: object, relayed: frozenset[str] = frozenset()
) -> Mapping[str, LinkRowFacts]:
    """Each robot link's row facts by its computer's `ssh:` ref, and (P12-15) a relayed device's
    by its own ref when that ref is in `relayed` (the session's refs) and its carrier is `ssh`
    (a board behind a computer); at most `MAX_SESSION_LINKS` entries, else `{}`. Each entry is
    read alone: one that fails `LinkRowFacts`, or a key neither, reads nothing for that key."""
    table = _fact_table(conn, "link", dict, MAX_SESSION_LINKS)
    if table is None:
        return {}
    read = ((ref, _link_entry(ref, facts, relayed)) for ref, facts in table.items())
    return {ref: facts for ref, facts in read if facts is not None}


def _link_entry(ref: object, facts: object, relayed: frozenset[str]) -> LinkRowFacts | None:
    if not (_is_ssh_ref(ref) or ref in relayed):
        return None
    try:
        entry = LinkRowFacts.model_validate(facts)
    except ValidationError:
        return None
    return entry if _is_ssh_ref(ref) or entry.carrier == "ssh" else None


class IngestLink(TypedDict):
    """What a session's ingest is given for one packet (`TelemetryPlumbing.ingest`'s keywords):
    the alias source it resolves under and the only parts it may land on (None: any)."""

    source: str | None
    only: frozenset[UUID] | None


def ingest_link(session: IndexedSession, device_id: str) -> IngestLink:
    """A sim session's packet resolves under its provider tag and lands anywhere, as before
    P10; a real session's under its connection's alias source for the device (a robot link's
    `ros2`, else None) and only on the parts `allowed_of` answers (a link's robot's own)."""
    if session.mode == "sim":
        return {"source": session.provider, "only": None}
    conn = session.conn
    return {"source": alias_source_of(conn, device_id), "only": allowed_of(conn, device_id)}


def with_link_facts(rows: list[dict[str, Any]], conn: object) -> list[dict[str, Any]]:
    """Dumped link rows, each robot computer's row with its link's facts (carrier, `late`,
    `rejected`, `fallback_reason`, `error`, `encoders`) read now, as a `RobotLinkRowOut`; every
    other row as given; a relayed device's row (P12-15) only when the row names it as one of the
    session's refs (`device_ref`). The rows given are not changed."""
    refs = frozenset(ref for row in rows if isinstance(ref := row.get("device_ref"), str))
    links = link_facts_of(conn, refs)
    if not links:
        return rows
    return [
        _robot_row(row, links[row["source"]]) if row.get("source") in links else row for row in rows
    ]


def _robot_row(row: dict[str, Any], facts: LinkRowFacts) -> dict[str, Any]:
    merged = {**row, **facts.model_dump()}
    return RobotLinkRowOut.model_validate(merged).model_dump(mode="json")


#: SOLUSDEV-330 P5: the providers whose link rows name a carrier of their own (LM5)
_CARRIERS: Final[dict[str, LinkCarrier]] = {"local_media": "local"}


def carrier_of(provider: str) -> LinkCarrier | None:
    """The carrier a provider's link rows read: `local` for `local_media` (this computer's
    cameras), else None (a row's carrier is then read from the row, as before)."""
    return _CARRIERS.get(provider)


def streams_of(conn: object) -> list[SessionStreamOut]:
    """A connection's stream rows, duck-typed like `stamps_of` (it never imports the provider):
    `conn.streams.rows()` when that answers a list of at most `MAX_SESSION_STREAM_ROWS`
    `SessionStreamOut`, every item checked; anything else reads `[]`."""
    rows = getattr(getattr(conn, "streams", None), "rows", None)
    if not callable(rows):
        return []
    answer = rows()
    if not isinstance(answer, list) or len(answer) > MAX_SESSION_STREAM_ROWS:
        return []
    if not all(isinstance(row, SessionStreamOut) for row in answer):
        return []
    return list(answer)


def state_of(session: IndexedSession) -> tuple[Literal["starting", "active", "ended"], str]:
    """A record's `status` and `link`: an ended session reads disconnected whatever its
    connection says, a starting one has no connection yet, an active one reads its link."""
    if session.ended_at is not None:
        return "ended", LiveStatus.DISCONNECTED.value
    if session.conn is None:
        return "starting", LiveStatus.DISCONNECTED.value
    return "active", session.conn.status().value


def owner_of(session: IndexedSession) -> UUID | None:
    """The member who started the session; None for one nobody owns."""
    return session.owner_user_id


def roots_of(session: IndexedSession) -> dict[UUID, UUID]:
    """Each resolved part of the session → the root it is judged under (a copy)."""
    return dict(session.roots)


def widened(
    only_parts: AbstractSet[UUID] | None,
    subject: BenchSubject | None,
    part_ids: Iterable[UUID] | None,
) -> tuple[set[UUID] | None, BenchSubject | None]:
    """A session's ingest filter and subject after `part_ids` are picked too. No filter, and a
    subject with no picks, already take everything and stay as they are. `part_ids` None is a
    start that picked nothing, so it takes everything: the filter is cleared and a `parts`
    subject becomes its whole robot. Raises `ValueError` when either would pass
    `MAX_SUBJECT_PARTS`."""
    if part_ids is None:
        if subject is None or subject.kind != "parts":
            return None, subject
        return None, subject.model_copy(update={"kind": "robot", "part_ids": []})
    added = list(dict.fromkeys(part_ids))
    only = None if only_parts is None else {*only_parts, *added}
    if subject is not None and subject.part_ids:
        picked = [*subject.part_ids, *(part for part in added if part not in subject.part_ids)]
        subject = subject.model_copy(update={"part_ids": picked})
    if max(len(only or ()), len(subject.part_ids) if subject else 0) > MAX_SUBJECT_PARTS:
        raise ValueError(f"a session holds at most {MAX_SUBJECT_PARTS} picked parts")
    return only, subject
