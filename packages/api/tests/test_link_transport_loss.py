"""SOLUSDEV-330 P10 (record defect 2, the API half): a robot computer's link row counts its loss.

The robot's `counters` line says how many datagrams it sent (`sent`, every carrier, since the
link opened); the laptop counts the datagrams it verified. At each counters line the laptop
takes both at once, and the row's `lost_pct` is the share sent that never verified (cumulative,
as every other link row's): null until the first counters line or while nothing was sent; never
below 0 (a datagram verified before the line that counted it)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from solus_api.livebench.bench_session_index import link_facts_of
from solus_api.livebench.robot_link.link_transport import LinkTransport
from solus_api.livebench.robot_link.link_types import StreamerCounters
from solus_api.livebench.session_link_types import RobotLinkRowOut

_TLL_REF = "ssh:" + "A" * 43


async def _tll_target(port: int) -> tuple[str, int]:
    return "127.0.0.1", port


def _tll_transport() -> tuple[LinkTransport, SimpleNamespace]:
    counts = SimpleNamespace(verified=0, late=0, rejected=0)
    transport = LinkTransport(SimpleNamespace(ended=None), udp_target=_tll_target)  # type: ignore[arg-type]
    transport._receiver = SimpleNamespace(counters=counts)  # type: ignore[assignment]
    return transport, counts


def _tll_counters(sent: int) -> StreamerCounters:
    return StreamerCounters.model_validate({
        "op": "counters", "sent": sent, "sent_udp": sent, "sent_ssh": 0,
        "drops": {"queue": 0, "budget": 0, "reader": 0},
        "rec": {"state": "off", "run": None, "bytes": 0, "reason": None}, "enc": [],
    })  # fmt: skip


def test_the_row_counts_the_share_sent_that_never_verified() -> None:
    transport, counts = _tll_transport()
    assert transport.row_facts().lost_pct is None  # no counters yet: not counted
    counts.verified = 950
    transport._on_counters(_tll_counters(1000))
    assert transport.row_facts().lost_pct == 5.0
    counts.verified = 1100  # more arrive before the next line: the share stands as taken
    assert transport.row_facts().lost_pct == 5.0
    counts.verified = 16065 - 833
    transport._on_counters(_tll_counters(16065))
    assert transport.row_facts().lost_pct == 5.19


def test_nothing_sent_is_not_counted_and_a_lead_is_no_loss() -> None:
    transport, counts = _tll_transport()
    transport._on_counters(_tll_counters(0))
    assert transport.row_facts().lost_pct is None
    counts.verified = 12
    transport._on_counters(_tll_counters(10))
    assert transport.row_facts().lost_pct == 0.0


def test_the_session_row_of_the_robot_computer_carries_it() -> None:
    transport, counts = _tll_transport()
    counts.verified = 95
    transport._on_counters(_tll_counters(100))
    facts = link_facts_of(SimpleNamespace(device_facts={"link": {_TLL_REF: transport.row_facts()}}))
    row: dict[str, Any] = {"source": _TLL_REF, "device_ref": _TLL_REF, "status": "connected",
                           "packets": 10, "lost_pct": None}  # fmt: skip
    merged = RobotLinkRowOut.model_validate({**row, **facts[_TLL_REF].model_dump()})
    assert merged.lost_pct == 5.0


class _TllSshReceiver:
    """A receiver that verifies every datagram fed to it, on whichever carrier."""

    def __init__(self) -> None:
        self.counters = SimpleNamespace(verified=0, late=0, rejected=0)
        self.carriers: list[str] = []
        self.ended = None

    def feed(self, data: bytes, carrier: str, now: float, *, plain: bool = False) -> list[Any]:
        self.carriers.append(carrier)
        self.counters.verified += 1
        return []


def test_datagrams_carried_over_ssh_count_as_verified_so_ssh_fallback_is_no_loss() -> None:
    """L3 (pins what holds): the robot's `sent` counts both carriers since this link opened; the
    laptop's `verified` counts what its receiver admits from both, SSH records included."""
    control = SimpleNamespace(ended=None)
    transport = LinkTransport(control, udp_target=_tll_target)  # type: ignore[arg-type]
    receiver = _TllSshReceiver()
    transport._receiver = receiver  # type: ignore[assignment]
    for _ in range(40):
        control.on_datagram(b"sealed", False)
    on_ssh = _tll_counters(40).model_copy(update={"sent_udp": 0, "sent_ssh": 40})
    transport._on_counters(on_ssh)
    assert receiver.carriers == ["ssh"] * 40
    assert transport.row_facts().lost_pct == 0.0
