"""SOLUSDEV-330 P10 review round 5 — one device id, one computer of a session: the first link of
a session to fold a telemetry-library id owns it; another link's line of that id is refused at
that link before it is ingested (counted in its row's `rejected`, one log line per link and id),
so the skip of the computer that owns it still claims it, and a robot copy's rows of an id its
link did not own are not filed into the run's overview."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.robot_link import link_recording as lr
from solus_api.livebench.robot_link.link_connection import RobotLinkConnection, RobotLinkSetup
from solus_api.livebench.robot_link.link_record_claims import LinkClaims

X, Y, Z = "/solus/lib/imu", "/solus/lib/leg", "/solus/lib/arm"
JOINTS = "/arm/joints"
_LO_AT = datetime(2026, 11, 25, 9, 0, tzinfo=UTC)
_LO_LOGGER = "solus_api.livebench.robot_link.link_connection"


def _lo_link(ref: str) -> RobotLinkConnection:
    """A link never started: its fold, its queue and its row are what the tests read."""
    decoder = SimpleNamespace(stats=SimpleNamespace(reason=None))
    setup = RobotLinkSetup(
        brain_id=uuid.uuid4(), brain_ref=ref, nonce="n", sha="s", planner=cast(Any, None),
        decoder_factory=lambda _d, _t: cast(Any, decoder),
    )  # fmt: skip

    async def target(port: int) -> tuple[str, int]:
        return ("127.0.0.1", port)

    process = SimpleNamespace(stdout=None, stdin=None)
    return RobotLinkConnection(cast(Any, process), setup, udp_target=target)


def _lo_send(link: RobotLinkConnection, *devices: str, alias: bool = False) -> None:
    for device in devices:
        packet = TelemetryPacket(device_id=device, timestamp=_LO_AT, values={"q": 1.0})
        link._emit(packet, alias=alias)


def _lo_queued(link: RobotLinkConnection) -> list[str]:
    return [packet.device_id for packet in link._queue._queue]  # type: ignore[attr-defined]


def _lo_tap() -> Any:
    async def tap(packet: TelemetryPacket) -> list[TelemetryPacket]:
        return [packet]

    return tap


def _lo_refusals(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("robot link line")]


async def test_the_first_link_of_a_session_to_fold_a_library_id_owns_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    a, b = _lo_link("ssh:a"), _lo_link("ssh:b")
    a.tap = b.tap = _lo_tap()  # `BrainsConnection` gives each computer the session's one tap
    caplog.set_level(logging.INFO, logger=_LO_LOGGER)

    _lo_send(a, X, Z)
    _lo_send(b, X, X, Y, X, Z)
    _lo_send(a, X)

    assert _lo_queued(a) == [X, Z, X] and _lo_queued(b) == [Y]
    assert set(a.device_facts["folds"]) == {X, Z} and set(b.device_facts["folds"]) == {Y}
    assert b.device_facts["link"]["ssh:b"].rejected == 4  # the computer's row shows them
    assert b._tally().rejected == 4 and b.counts.packets == 1
    assert a.device_facts["link"]["ssh:a"].rejected == 0
    assert b.unowned_lib == frozenset({X, Z}) and a.unowned_lib == frozenset()
    said = f"robot link line refused: reason=owned_elsewhere brain={b._brain} owner={a._brain}"
    assert _lo_refusals(caplog) == [said, said]  # one line per (link, id), never per packet


async def test_another_session_and_a_ros_topic_are_not_refused() -> None:
    a, b, c = _lo_link("ssh:a"), _lo_link("ssh:b"), _lo_link("ssh:c")
    a.tap = b.tap = _lo_tap()
    c.tap = _lo_tap()  # another session's tap

    _lo_send(a, X)
    _lo_send(c, X)
    _lo_send(a, JOINTS, alias=True)
    _lo_send(b, JOINTS, alias=True)  # topics are planned one computer a session, not refused here

    assert _lo_queued(c) == [X] and X in c.device_facts["folds"]
    assert _lo_queued(b) == [JOINTS] and b.unowned_lib == frozenset()


async def test_ids_folded_before_the_session_tapped_are_settled_when_it_does(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Lines arrive between a link's start and the session's tap: the first computer given the
    tap keeps an id both folded; the other's fold is undone and its queued lines refused."""
    a, b = _lo_link("ssh:a"), _lo_link("ssh:b")
    caplog.set_level(logging.INFO, logger=_LO_LOGGER)
    _lo_send(b, X, Y, X)
    _lo_send(a, X)

    tap = _lo_tap()
    a.tap = tap
    b.tap = tap

    assert _lo_queued(a) == [X] and _lo_queued(b) == [Y]
    assert set(b.device_facts["folds"]) == {Y} and b.unowned_lib == frozenset({X})
    assert b.device_facts["link"]["ssh:b"].rejected == 2 and b.counts.packets == 1
    assert len(_lo_refusals(caplog)) == 1
    _lo_send(b, X)
    assert _lo_queued(b) == [Y] and b.device_facts["link"]["ssh:b"].rejected == 3


async def test_the_skip_of_the_computer_that_owns_an_id_still_claims_it() -> None:
    a, b = _lo_link("ssh:a"), _lo_link("ssh:b")
    a.tap = b.tap = _lo_tap()
    _lo_send(a, X)
    _lo_send(b, X, Y)
    conn = SimpleNamespace(links=lambda: (a, b))
    owner, other = LinkClaims(a), LinkClaims(b)
    owner.held((uuid.uuid4(), conn))
    other.held((uuid.uuid4(), conn))

    assert owner(X) and not other(X) and other(Y)  # its robot copy holds the only lines of X
    assert other.refused() == frozenset({X}) and owner.refused() == frozenset()


class _LoPulls:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def session_of(self, project_id: uuid.UUID, link: Any) -> None:
        return None

    def capped(self, *args: Any) -> None:
        raise AssertionError("no cap")

    def handed(self, run_id: uuid.UUID, **kw: Any) -> None:
        self.calls.append({"run_id": run_id, **kw})


async def test_the_hand_over_carries_the_ids_the_link_did_not_own() -> None:
    a, b = _lo_link("ssh:a"), _lo_link("ssh:b")
    a.tap = b.tap = _lo_tap()
    _lo_send(a, X)
    _lo_send(b, X)

    async def record_stop(_run_id: uuid.UUID) -> Any:
        return SimpleNamespace(stopped=None)

    cast(Any, b).send_record_stop = record_stop
    pulls = _LoPulls()
    recording = lr.LinkRecording(cast(Any, pulls), b, user_id=uuid.uuid4(),
                                 project_id=uuid.uuid4(), brain_id=b._brain)  # fmt: skip
    run_id, recording._robot = uuid.uuid4(), True  # the robot took `record`
    recorder = SimpleNamespace(skip_devices=lambda *_a: None, lose_skipped=lambda *_a: None)
    try:
        await recording._stopped(run_id, recorder, True, [])
    finally:
        await recording.aclose()

    assert pulls.calls == [{"run_id": run_id, "offset_us": 0, "brain_id": b._brain,
                            "foreign": frozenset({X})}]  # fmt: skip


async def test_robot_pulls_keeps_the_foreign_ids_on_the_run_s_target(tmp_path: Path) -> None:
    pulls = lr.RobotPulls(cast(Any, None), object(), SimpleNamespace(spool_dir=tmp_path),
                          object(), conversions=None, ttl_seconds=1, filing=object())  # fmt: skip
    run_id, brain = uuid.uuid4(), uuid.uuid4()
    pulls.expect(run_id, uuid.uuid4(), uuid.uuid4(), brain)
    pulls.handed(run_id, offset_us=7, brain_id=brain, foreign=frozenset({X}))
    run = pulls._runs[run_id]
    if run.timer is not None:
        run.timer.cancel()
    assert (run.target.offset_us, run.target.foreign) == (7, frozenset({X}))
