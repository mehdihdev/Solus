"""SOLUSDEV-330 P5 review round 2 (R9 to R11): `SessionClocks.add_stamps`, who stamps a device
that joins a session after its start (bench-sessions.md §14 "Who stamps", LM2, LM5).

A widened session's new device refs are stamped as the start stamps them: a ref not held yet is
added (at most `MAX_STAMPS` in all), a held ref keeps its entry, and a device whose segment began
keeps its `stamped_by` until its next segment. Pure: synthetic arrivals, no wall clock.
"""

from __future__ import annotations

from solus_api.livebench.bench_session_index import MAX_STAMPS
from solus_api.livebench.session_clock import SessionClocks
from solus_api.livebench.session_link_types import SessionLinkClock
from test_session_clock import HOST_US, _tsc_arrival, _tsc_clocks, _tsc_packet

_SCS_A = "usb:CAM-A"
_SCS_B = "usb:CAM-B"
_SCS_LATENCY_US = 2_000


def _scs_feed(clocks: SessionClocks, device: str, t_us: int, seq: int) -> None:
    """One wall-basis packet of `device`, stamped 2 ms before it arrives `t_us` in."""
    packet = _tsc_packet(device, HOST_US + t_us - _SCS_LATENCY_US, seq)
    clocks.place(packet, _tsc_arrival(t_us), source=device)


def _scs_clock(clocks: SessionClocks, device: str) -> SessionLinkClock:
    facts = clocks.facts([device])
    assert facts is not None and facts.clock is not None
    return facts.clock


def _scs_read(clocks: SessionClocks, device: str) -> tuple[str, str]:
    clock = _scs_clock(clocks, device)
    return clock.stamped_by, clock.state


def test_a_device_that_joins_after_its_ref_was_added_reads_host() -> None:
    clocks = _tsc_clocks(stamps={_SCS_A: "host"})
    _scs_feed(clocks, _SCS_A, 0, 0)

    clocks.add_stamps({_SCS_A: "host", _SCS_B: "host"})
    _scs_feed(clocks, _SCS_B, 10_000, 0)

    assert _scs_read(clocks, _SCS_A) == ("host", "host")
    assert _scs_read(clocks, _SCS_B) == ("host", "host")
    rows = {row.device_id: row.stamped_by for row in clocks.run_rows()}
    assert rows == {_SCS_A: "host", _SCS_B: "host"}


def test_a_device_with_no_ref_reads_unknown_as_before() -> None:
    clocks = _tsc_clocks(stamps={_SCS_A: "host"})

    _scs_feed(clocks, _SCS_B, 0, 0)

    assert _scs_read(clocks, _SCS_B) == ("unknown", "as_sent")


def test_a_held_ref_keeps_its_entry() -> None:
    clocks = _tsc_clocks(stamps={_SCS_A: "device"})

    clocks.add_stamps({_SCS_A: "host"})
    _scs_feed(clocks, _SCS_A, 0, 0)

    assert _scs_read(clocks, _SCS_A) == ("device", "as_sent")


def test_a_device_whose_segment_began_keeps_its_stamper_until_its_next_segment() -> None:
    clocks = _tsc_clocks(stamps={})
    _scs_feed(clocks, _SCS_B, 0, 0)

    clocks.add_stamps({_SCS_B: "host"})
    _scs_feed(clocks, _SCS_B, 10_000, 1)

    assert _scs_read(clocks, _SCS_B) == ("unknown", "as_sent")


def test_the_added_refs_stop_at_max_stamps_in_all() -> None:
    held = {f"usb:HELD-{n:03d}": "host" for n in range(MAX_STAMPS - 1)}
    clocks = _tsc_clocks(stamps=held)

    clocks.add_stamps({"usb:NEW-1": "host", "usb:NEW-2": "host", "usb:NEW-3": "host"})
    for n, device in enumerate(("usb:NEW-1", "usb:NEW-2", "usb:NEW-3")):
        _scs_feed(clocks, device, n * 10_000, 0)

    assert _scs_read(clocks, "usb:NEW-1") == ("host", "host")
    assert _scs_read(clocks, "usb:NEW-2") == ("unknown", "as_sent")
    assert _scs_read(clocks, "usb:NEW-3") == ("unknown", "as_sent")


def test_adding_nothing_changes_nothing() -> None:
    clocks = _tsc_clocks(stamps={_SCS_A: "host"})

    clocks.add_stamps({})
    _scs_feed(clocks, _SCS_A, 0, 0)

    assert _scs_read(clocks, _SCS_A) == ("host", "host")
