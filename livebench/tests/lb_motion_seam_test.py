"""The motion seam: a port is handed out only to the holder's own session, unpaused."""

from typing import Any
from uuid import uuid4

import pytest
import serial
from livebench.hardware.bus_ops import BusRefused
from livebench.hardware.motion import MotionPorts
from livebench.hardware.serial_owner import Claimant, HeldPort, SerialOwner

REF = "usb:MOTION1"
PROJECT, USER = uuid4(), uuid4()


class FakeOps:
    closed = False

    def close(self) -> None:
        self.closed = True


def _fake() -> Any:
    return FakeOps()


def _loop() -> serial.Serial:
    return serial.serial_for_url("loop://", 115200, timeout=0.05)


def _setup(purpose: Any = "session") -> tuple[SerialOwner, HeldPort, MotionPorts]:
    owner = SerialOwner()
    held = owner.hold(REF, Claimant.of(purpose, PROJECT, USER), _loop)
    return owner, held, MotionPorts(owner=owner)


def _port_refused(ports: MotionPorts, **kw: Any) -> BusRefused:
    args: dict[str, Any] = {"device_ref": REF, "project_id": PROJECT, "user_id": USER} | kw
    with pytest.raises(BusRefused) as raised:
        ports.port_for(**args)
    return raised.value


def test_the_callers_own_session_gets_the_registered_ops() -> None:
    _, held, ports = _setup()
    ops: Any = FakeOps()
    ports.register(REF, ops)
    assert ports.port_for(REF, PROJECT, USER) is ops
    held.close()


def test_unknown_device_is_not_here() -> None:
    assert _port_refused(MotionPorts(owner=SerialOwner())).reason == "not_here"


def test_a_session_without_registered_ops_is_not_here() -> None:
    _, held, ports = _setup()
    assert _port_refused(ports).reason == "not_here"
    held.close()


def test_another_members_session_is_refused() -> None:
    _, held, ports = _setup()
    ports.register(REF, _fake())
    assert _port_refused(ports, user_id=uuid4()).reason == "not_here"
    assert _port_refused(ports, project_id=uuid4()).reason == "not_here"
    held.close()


@pytest.mark.parametrize("purpose", ["interrogation", "bus_operation"])
def test_a_non_session_holder_is_refused(purpose: str) -> None:
    _, held, ports = _setup(purpose)
    ports.register(REF, _fake())
    assert _port_refused(ports).reason == "not_here"
    held.close()


def test_a_paused_port_is_a_precondition_failure() -> None:
    owner, held, ports = _setup()
    ports.register(REF, _fake())
    resume = owner.pause(REF, Claimant.of("session", PROJECT, USER))
    assert _port_refused(ports).reason == "precondition"
    resume()
    held.close()


def test_a_newer_registration_closes_the_older_and_stale_unregister_is_inert() -> None:
    _, held, ports = _setup()
    old: Any = FakeOps()
    new: Any = FakeOps()
    old_token = ports.register(REF, old)
    ports.register(REF, new)
    assert old.closed and not new.closed
    ports.unregister(old_token)
    assert ports.port_for(REF, PROJECT, USER) is new
    held.close()


def test_unregister_removes_the_ops() -> None:
    _, held, ports = _setup()
    token = ports.register(REF, _fake())
    ports.unregister(token)
    assert _port_refused(ports).reason == "not_here"
    held.close()


def test_the_same_ref_under_two_owners_never_crosses() -> None:
    """This computer and a robot computer can each hold an adapter with one USB serial (clone
    adapters share serials): each registration is its own serial owner's, so one never closes
    or answers for the other (SOLUSDEV-330 P12, the commit check on f129e932)."""
    _, held_here, ports = _setup()
    there = SerialOwner()
    held_there = there.hold(REF, Claimant.of("session", PROJECT, USER), _loop)
    mine: Any = FakeOps()
    theirs: Any = FakeOps()
    ports.register(REF, mine)
    ports.register(REF, theirs, owner=there)
    assert not mine.closed and not theirs.closed
    assert ports.port_for(REF, PROJECT, USER) is mine
    assert ports.port_for(REF, PROJECT, USER, owner=there) is theirs
    held_there.close()
    held_here.close()


def test_a_ref_registered_only_under_another_owner_is_not_here() -> None:
    _, held, ports = _setup()
    elsewhere: Any = FakeOps()
    ports.register(REF, elsewhere, owner=SerialOwner())
    assert _port_refused(ports).reason == "not_here"
    held.close()
