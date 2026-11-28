"""SOLUSDEV-330 P2-05: a session's link counters (docs/api/bench-sessions.md section 7, `links`).

The tap notes every packet the session admits; a record reads one `SessionLinkOut` row per
source. The source of a packet that resolved is the session's device ref its device id equals
or extends with the part separator, else the device id itself; a packet that resolved to
nothing is counted under its own device id, apart, so a board's row holds only what resolved
(an unresolved device is its session owner's alone). Device input is untrusted (§7): at most
`MAX_LINK_SOURCES` sources and `MAX_LINK_DEVICE_IDS` device ids keep state for each of the two,
the rate lives in whole-second buckets, and a malformed `seq` counts as none. Nothing grows
with what a board sends. P3 adds the clock facts to the same rows: `rows` reads `clock`,
`delay_ms`, `resets` and `wraps` from the session's clock (a `LinkClockSource`), and a
`note(..., restart=True)` clears a device's last seq where that clock saw its producer restart.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from math import floor
from typing import Any, Final, NamedTuple

from solus_api.hardware.config import PART_SEPARATOR
from solus_api.livebench.session_clock_types import LinkClockFacts, LinkClockSource
from solus_api.livebench.session_link_types import (
    MAX_LINK_DEVICE_IDS,
    MAX_LINK_SOURCES,
    MAX_SESSION_LINKS,
    LinkCarrier,
    SessionLinkOut,
)

#: whole seconds the rate is averaged over
RATE_SECONDS: Final = 5
#: a source whose newest packet is older than this reads stale
STALE_AFTER_SECONDS: Final = 3.0
_LKS_SOURCE_CHARS: Final = 256  # SessionLinkOut.source


@dataclass
class _LksSource:
    """What one source has sent: counts, the newest arrival, and packets per whole second."""

    packets: int = 0
    last_mono: float = 0.0
    last_wall: datetime | None = None
    resolved: bool = False
    sequenced: bool = False  # a packet carried a seq
    dropped: int = 0
    out_of_order: int = 0
    #: [second, packets] for the newest seconds: the current one and the `RATE_SECONDS` before it
    seconds: deque[list[int]] = field(default_factory=lambda: deque(maxlen=RATE_SECONDS + 1))

    def count(self, at_mono: float, at_wall: datetime, resolved: bool) -> None:
        self.packets += 1
        self.last_mono, self.last_wall = at_mono, at_wall
        self.resolved = self.resolved or resolved
        second = floor(at_mono)
        if self.seconds and self.seconds[-1][0] >= second:  # a clock that steps back stays put
            self.seconds[-1][1] += 1
        else:
            self.seconds.append([second, 1])

    def sequence(self, last: int | None, seq: int) -> int:
        """Count `seq` against the device's last one; the device's last seq after it."""
        self.sequenced = True
        if last is None:
            return seq
        if seq <= last:
            self.out_of_order += 1
            return last
        self.dropped += seq - last - 1
        return seq

    def rate(self, now_mono: float) -> float | None:
        """Packets in the last `RATE_SECONDS` whole seconds over that span; None before two."""
        if self.packets < 2:
            return None
        current = floor(now_mono)
        whole = (n for second, n in self.seconds if current - RATE_SECONDS <= second < current)
        return sum(whole) / float(RATE_SECONDS)


class _LksArrival(NamedTuple):
    """When one packet arrived (monotonic, and aware UTC) and whether it resolved to a part."""

    mono: float
    wall: datetime
    resolved: bool


def _lks_clean_seq(seq: object) -> int | None:
    """A usable seq, or None for a malformed one (a bool, a negative, anything not an int)."""
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
        return None
    return seq


def _lks_utc(at_wall: datetime) -> datetime:
    """The arrival as aware UTC; a naive time is taken as UTC already."""
    return at_wall.replace(tzinfo=UTC) if at_wall.tzinfo is None else at_wall.astimezone(UTC)


class _LksTally:
    """The bounded counters of one sort of packet (those that resolved, or those that did
    not): its sources, and the last seq of its device ids."""

    def __init__(self) -> None:
        self.sources: dict[str, _LksSource] = {}
        self.seqs: dict[str, int | None] = {}  # device id → its last seq

    def note(
        self, key: str, device_id: str, seq: int | None, at: _LksArrival, *, restart: bool
    ) -> None:
        """Count one packet under the source `key`. A packet of a new source past the source
        cap is not tracked; a new device id past the id cap counts in its source, with no seq.
        `restart`: the device's last seq is cleared before `seq` counts."""
        source = self.sources.get(key)
        if source is None:
            if len(self.sources) >= MAX_LINK_SOURCES:
                return
            source = self.sources[key] = _LksSource()
        source.count(at.mono, at.wall, at.resolved)
        if device_id not in self.seqs and len(self.seqs) >= MAX_LINK_DEVICE_IDS:
            return
        last = None if restart else self.seqs.get(device_id)
        self.seqs[device_id] = last
        clean = _lks_clean_seq(seq)
        if clean is not None:
            self.seqs[device_id] = source.sequence(last, clean)


def _lks_busiest(sources: Iterable[tuple[str, _LksSource]]) -> list[tuple[str, _LksSource]]:
    return sorted(sources, key=lambda item: -item[1].packets)


class LinkStats:
    """The bounded link counters of one session: `note` each admitted packet, read `rows`.

    Packets that resolved and packets that resolved to nothing are counted apart, each under
    its own bounds: a row that says `resolved` holds nothing of an unresolved packet (it is
    what a viewer who is not the session's owner reads), and unresolved ids can take neither a
    resolved source's place nor its seq state."""

    def __init__(
        self,
        refs: Collection[str] = (),
        *,
        carrier: LinkCarrier | None = None,
        folds: Mapping[str, str] | Callable[[], Mapping[str, str]] | None = None,
    ) -> None:
        self._refs = tuple(sorted(refs, key=len, reverse=True))  # the longest ref matches first
        #: SOLUSDEV-330 P5: the session's own carrier (`local` for this computer's cameras)
        self._carrier = carrier
        #: SOLUSDEV-330 P10: a robot link's device ids → its computer's ref (one row a computer,
        #: its resolved and unresolved channels counted together, as decided in spec 1.9), read
        #: at each use when a callable (a link folds its devices in after it connects)
        fixed: Mapping[str, str] = {} if callable(folds) else dict(folds or {})
        self._read_folds = folds if callable(folds) else lambda: fixed
        self._resolved = _LksTally()
        self._unresolved = _LksTally()
        #: resolved ids whose latest packet resolved to nothing: their clock is the owner's
        #: alone (bounded: only ids of the resolved tally enter)
        self._gone: set[str] = set()

    @property
    def sources_kept(self) -> int:
        return len(self._resolved.sources) + len(self._unresolved.sources)

    @property
    def devices_kept(self) -> int:
        return len(self._resolved.seqs) + len(self._unresolved.seqs)

    def source_of(self, device_id: str) -> str:
        """The computer a robot link folds `device_id` under; else the session's device ref
        `device_id` equals or extends with the part separator (the longest one), else the
        device id itself."""
        return self._source_in(self._read_folds(), device_id)

    def _source_in(self, folds: Mapping[str, str], device_id: str) -> str:
        folded = folds.get(device_id)
        if folded is not None:
            return folded
        for ref in self._refs:
            if device_id == ref or device_id.startswith(f"{ref}{PART_SEPARATOR}"):
                return ref
        return device_id

    def note(
        self,
        device_id: str,
        seq: int | None,
        at_mono: float,
        at_wall: datetime,
        *,
        resolved: bool,
        restart: bool = False,
    ) -> None:
        """Count one packet the session admitted: one that resolved in its source's row, one
        that resolved to nothing in a row of its own device id (`_LksTally.note` has the caps).
        `restart`: the session's clock saw the device's producer restart here (rule R5), so its
        last seq is cleared first, in both tallies (S3.5: it may resolve again after it
        restarted unresolved; no id is added), and the restarted counter is neither out of
        order nor a drop. A robot link's device id counts in its computer's row either way (P10):
        the row reads `resolved` once one of its packets resolved."""
        at = _LksArrival(at_mono, _lks_utc(at_wall), resolved)
        if restart:
            for tally in (self._resolved, self._unresolved):
                if device_id in tally.seqs:
                    tally.seqs[device_id] = None
        folded = self._read_folds().get(device_id)
        if folded is not None:
            self._resolved.note(folded, device_id, seq, at, restart=restart)
        elif resolved:
            self._gone.discard(device_id)
            self._resolved.note(self.source_of(device_id), device_id, seq, at, restart=restart)
        else:
            if device_id in self._resolved.seqs:
                self._gone.add(device_id)
            self._unresolved.note(device_id, device_id, seq, at, restart=restart)

    def rows(
        self,
        device_refs: Collection[str],
        now_mono: float,
        *,
        sim: bool,
        clocks: LinkClockSource | None = None,
    ) -> list[dict[str, Any]]:
        """At most `MAX_SESSION_LINKS` dumped `SessionLinkOut` rows, the busiest first: the
        busiest resolved sources, then, in the room they leave, the busiest unresolved device
        ids. One row per source name: an unresolved id named as a resolved source has no row.
        With `clocks`, each row reads its clock facts for the device ids behind it."""
        known = self._resolved.sources
        kept = _lks_busiest(known.items())[:MAX_SESSION_LINKS]
        others = (item for item in self._unresolved.sources.items() if item[0] not in known)
        kept += _lks_busiest(others)[: MAX_SESSION_LINKS - len(kept)]
        return [
            _lks_link_row(
                key,
                source,
                source.resolved and key in device_refs,
                now_mono,
                sim=sim,
                facts=None if clocks is None else clocks.facts(self._clock_ids(key, source)),
                carrier=self._carrier,
            )
            for key, source in _lks_busiest(kept)
        ]

    def _clock_ids(self, key: str, source: _LksSource) -> list[str]:
        """The device ids a row's clock facts are read for: for a resolved row, the resolved
        tally's tracked ids under its source whose latest packet resolved; for an unresolved
        row, its own device id; for a robot computer's row, every tracked id folded under it."""
        folds = self._read_folds()  # W4: read once for the row, not once per device
        if not source.resolved and key not in folds.values():
            return [key]
        tracked = (device for device in self._resolved.seqs if device not in self._gone)
        return [device for device in tracked if self._source_in(folds, device) == key]


def _lks_clock_fields(facts: LinkClockFacts | None) -> dict[str, Any]:
    """A row's clock fields from its facts; none (the P2 defaults) with no facts."""
    if facts is None:
        return {}
    return {
        "clock": facts.clock,
        "delay_ms": facts.delay_ms,
        "resets": facts.resets,
        "wraps": facts.wraps,
    }


def _lks_link_row(
    key: str,
    source: _LksSource,
    is_ref: bool,
    now_mono: float,
    *,
    sim: bool,
    facts: LinkClockFacts | None = None,
    carrier: LinkCarrier | None = None,
) -> dict[str, Any]:
    dropped = source.dropped if source.sequenced else None
    lost = None if dropped is None else round(100 * dropped / (dropped + source.packets), 2)
    connected = now_mono - source.last_mono <= STALE_AFTER_SECONDS
    row = SessionLinkOut(
        source=key[:_LKS_SOURCE_CHARS],
        device_ref=key if is_ref else None,
        carrier=carrier or ("sim" if sim else ("serial" if is_ref else None)),
        status="connected" if connected else "stale",
        rate_hz=source.rate(now_mono),
        packets=source.packets,
        dropped=dropped,
        lost_pct=lost,
        out_of_order=source.out_of_order,
        last_at=source.last_wall,
        resolved=source.resolved,
        **_lks_clock_fields(facts),
    )
    return row.model_dump(mode="json")
