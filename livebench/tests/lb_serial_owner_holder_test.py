"""SerialOwner.holder: a read-only look at who holds a device and whether it is paused."""

import serial
from livebench.hardware.serial_owner import Claimant, SerialOwner

REF = "usb:HOLDER1"
SESSION = Claimant("session", "project-a", "alice")


def _loop() -> serial.Serial:
    return serial.serial_for_url("loop://", 115200, timeout=0.05)


def test_a_free_device_has_no_holder() -> None:
    assert SerialOwner().holder(REF) is None


def test_a_held_device_names_its_claimant_unpaused() -> None:
    owner = SerialOwner()
    held = owner.hold(REF, SESSION, _loop)
    assert owner.holder(REF) == (SESSION, False)
    held.close()
    assert owner.holder(REF) is None


def test_a_paused_session_reports_paused() -> None:
    owner = SerialOwner()
    held = owner.hold(REF, SESSION, _loop)
    resume = owner.pause(REF, SESSION)
    assert owner.holder(REF) == (SESSION, True)
    resume()
    assert owner.holder(REF) == (SESSION, False)
    held.close()


def test_a_reservation_is_a_holder() -> None:
    owner = SerialOwner()
    upload = Claimant("upload", "project-a", "alice")
    with owner.holding(REF, upload):
        assert owner.holder(REF) == (upload, False)
