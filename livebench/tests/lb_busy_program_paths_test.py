"""SOLUSDEV-326 FU-F: every path that opens a serial port and knows its tty names the program of
this user holding it (fake /proc, no real port); a path that knows none keeps the fallback.

Paths that name it: the USB-serial transport open (which every propose, confirm-time and
re-interrogation open goes through), a robot connection, and the presence flash."""

from __future__ import annotations

import errno
import fcntl
import functools
import os
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from livebench.hardware.channel import TransportRegistry
from livebench.hardware.detection import interrogate_device
from livebench.hardware.driver import DriverRegistry
from livebench.hardware.interrogator import InterrogatorRegistry
from livebench.hardware.port_holder import holding_program
from livebench.hardware.registries import Registries
from livebench.hardware.serial_owner import Claimant, SerialOwner
from livebench.hardware.usb_serial import open_usb_serial, register_usb_serial
from livebench.plugins.arduino.presence_provider import LocalPresenceProvider
from livebench.recognition.passive import identify_port
from livebench.telemetry.robot import SerialRobotConnection
from solus_api.hardware.config import TransportBinding, TransportKind
from solus_api.livebench.sessions import DeviceBusyError

FALLBACK = (
    "Another program is using this port. Close it (for example a serial monitor), then try again."
)
NAMED = "screen is using this port. Close it, then try again."


def _screen_holds(root: Path, tty: str) -> Callable[[str], str | None]:
    """The lookup `holding_program` makes over a /proc where pid 4242 (`screen`, this user's)
    holds `tty`."""
    fds = root / "4242" / "fd"
    fds.mkdir(parents=True)
    (fds / "3").symlink_to(tty)
    (root / "4242" / "comm").write_text("screen\n")
    return functools.partial(
        holding_program, proc_root=root, platform="linux", owner_of=lambda _: os.getuid()
    )


def _ebusy(*_a: Any, **_k: Any) -> Any:
    raise OSError(errno.EBUSY, "busy")


def _usb_identity() -> TransportBinding:
    return TransportBinding(kind=TransportKind.USB_SERIAL, binding="S1", vid=0x1A86, pid=0x55D3)


def _patched_owner_lookup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tty: str, where: str
) -> None:
    monkeypatch.setattr(where, _screen_holds(tmp_path / "proc", tty))


def test_the_usb_serial_open_names_the_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty = str(tmp_path / "ttyFAKE0")
    _patched_owner_lookup(
        monkeypatch, tmp_path, tty, "livebench.hardware.serial_owner.holding_program"
    )
    with pytest.raises(DeviceBusyError) as busy:
        open_usb_serial(
            _usb_identity(),
            {},
            opener=_ebusy,
            resolver=lambda *_a, **_k: tty,
            owner=SerialOwner(),
        )
    assert str(busy.value) == NAMED and busy.value.program == "screen"


def test_propose_and_reinterrogation_open_through_it_and_name_the_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`propose_device` and every re-interrogation call `interrogate_device`, which opens the
    transport registered here (the production registration with a fake opener and /proc)."""
    tty = str(tmp_path / "ttyFAKE1")
    _patched_owner_lookup(
        monkeypatch, tmp_path, tty, "livebench.hardware.serial_owner.holding_program"
    )
    transports = TransportRegistry()
    register_usb_serial(
        transports, opener=_ebusy, resolver=lambda *_a, **_k: tty, owner=SerialOwner()
    )
    registries = Registries(transports, DriverRegistry(), InterrogatorRegistry())
    with pytest.raises(DeviceBusyError) as busy:
        interrogate_device(_usb_identity(), registries=registries, scope="p", member="m")
    assert str(busy.value) == NAMED


def test_a_robot_connection_names_the_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty = str(tmp_path / "ttyFAKE2")
    _patched_owner_lookup(
        monkeypatch, tmp_path, tty, "livebench.hardware.serial_owner.holding_program"
    )
    with pytest.raises(DeviceBusyError) as busy:
        SerialRobotConnection.open(tty, opener=_ebusy, owner=SerialOwner())
    assert str(busy.value) == NAMED


def test_an_open_with_no_known_path_keeps_the_fallback() -> None:
    with pytest.raises(DeviceBusyError) as busy:
        SerialOwner().hold("usb:S1", Claimant("session"), _ebusy)
    assert busy.value.program is None and str(busy.value) == FALLBACK


async def test_the_presence_flash_names_the_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    port = tmp_path / "ttyUSB0"
    port.write_bytes(b"")
    binary = tmp_path / "arduino-cli"
    binary.write_text("fixture")
    binary.chmod(0o700)
    identity = identify_port(device=str(port), vid=0x1A86, pid=0x7523, serial=None, location="3-1")
    provider = LocalPresenceProvider(
        binary=str(binary),
        library=tmp_path,
        enumerate_ports=lambda: [identity],
        owner=SerialOwner(),
    )
    _patched_owner_lookup(
        monkeypatch,
        tmp_path,
        str(port),
        "livebench.plugins.arduino.presence_provider.holding_program",
    )
    target = provider.snapshot("port-3-1", "uno_avr")
    with open(target["path"], "rb") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(DeviceBusyError) as busy:
            await provider.upload(target, "uno_avr", b":00000001FF\n")
    assert str(busy.value) == NAMED


def test_a_robot_computers_owner_never_names_a_local_program(monkeypatch: Any) -> None:
    """A relay's port path is on the robot computer; this machine's /proc says nothing about it."""
    import errno

    from livebench.hardware import serial_owner as owner_module
    from livebench.hardware.serial_owner import Claimant, SerialOwner

    monkeypatch.setattr(owner_module, "holding_program", lambda path: "minicom")

    def busy() -> Any:
        raise OSError(errno.EBUSY, "busy")

    local, remote = SerialOwner(), SerialOwner(names_local_programs=False)
    who = Claimant.of("interrogation", uuid.uuid4(), uuid.uuid4())
    for owner, named in ((local, True), (remote, False)):
        try:
            owner.hold("usb:X", who, busy, path="/dev/ttyUSB0")
        except Exception as exc:  # noqa: BLE001 - the busy error is the assertion
            assert ("minicom" in str(exc)) is named, str(exc)
        else:
            raise AssertionError("not busy")
