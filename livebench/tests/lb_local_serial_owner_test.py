"""SOLUSDEV-326: the serial owner's key for the legacy line reader — the device ref of the
board, never the tty path, so an upload reservation and a path-picked session see each other."""

import asyncio
import functools
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import serial
from livebench.hardware.serial_owner import Claimant, SerialOwner
from livebench.recognition.passive import identify_port
from livebench.telemetry import robot
from livebench.telemetry.stream_live import PacketStreamLiveConnection
from solus_api.agent.interfaces import TelemetryWindow
from solus_api.livebench.sessions import DeviceBusyError

from livebench import local

WITH_SERIAL = identify_port(device="/dev/fake-serial", vid=0x16C0, pid=0x0483, serial="TN99")
UNBOUND = identify_port(device="/dev/fake-unbound", vid=0x1A86, pid=0x7523, serial=None)
AT_PORT = identify_port(
    device="/dev/fake-board", vid=0x1A86, pid=0x7523, serial=None, location="3-1.2"
)


async def test_a_legacy_serial_session_claims_the_device_under_its_device_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The legacy line reader holds the device under the key every other open of it uses, for
    the requesting member of the project."""
    opened: list[dict[str, Any]] = []

    def fake_open(device: str, baud: int, **kwargs: Any) -> None:
        opened.append({"device": device, "baud": baud, **kwargs})

    monkeypatch.setattr(robot.SerialRobotConnection, "open", fake_open)
    monkeypatch.setattr(local, "resolve_serial_device", lambda serial, **_: "/dev/serial/by-id/x")
    project, member = uuid4(), uuid4()
    await local.open_serial("5B42135040", project_id=project, user_id=member, baud=9600)
    assert opened == [
        {
            "device": "/dev/serial/by-id/x",
            "baud": 9600,
            "project_id": project,
            "user_id": member,
            "device_ref": "usb:5B42135040",
        }
    ]


async def test_a_confirmed_path_pick_claims_the_device_under_its_enumerated_ref(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A pick by path is keyed like every other open of that device: by its USB serial, else its
    port position, whether the path picked is the node or a by-id link to it. Only a device the
    enumeration cannot bind (not USB, or no serial and no position) is keyed by its path."""
    node, link = tmp_path / "ttyFAKE0", tmp_path / "by-id-link"
    node.touch()
    link.symlink_to(node)
    at_port = replace(AT_PORT, device=str(node))
    refs: list[str | None] = []
    monkeypatch.setattr(
        robot.SerialRobotConnection, "open", lambda *_, **kwargs: refs.append(kwargs["device_ref"])
    )
    monkeypatch.setattr(local, "resolve_serial_device", lambda _, **kw: kw["confirmed_device_path"])
    monkeypatch.setattr(local, "enumerate_usb_serial", lambda: [at_port, WITH_SERIAL, UNBOUND])
    for path in (str(node), str(link), "/dev/fake-serial", "/dev/fake-unbound", "/dev/fake-gpio"):
        await local.open_serial(None, project_id=uuid4(), confirmed_device_path=path)
    assert refs == ["usb:port-3-1.2", "usb:port-3-1.2", "usb:TN99", None, None]


async def test_a_reservation_and_a_path_picked_legacy_session_refuse_each_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The point of the key: an upload reserved under `usb:port-…` sees a legacy session that
    was opened by tty path on the same board, and that session's open sees the reservation."""
    owner, project, member = SerialOwner(), uuid4(), uuid4()
    upload = Claimant("upload", str(project), str(member))

    def opener(device: str, baud: int, **_: Any) -> serial.Serial:
        return serial.serial_for_url("loop://", baud, timeout=0.05)

    real_open = robot.SerialRobotConnection.open
    monkeypatch.setattr(
        robot.SerialRobotConnection,
        "open",
        functools.partial(real_open, opener=opener, owner=owner),
    )
    monkeypatch.setattr(local, "resolve_serial_device", lambda _, **kw: kw["confirmed_device_path"])
    monkeypatch.setattr(local, "enumerate_usb_serial", lambda: [AT_PORT])

    async def pick() -> PacketStreamLiveConnection:
        return await local.open_serial(
            None, project_id=project, user_id=member, confirmed_device_path="/dev/fake-board"
        )

    with owner.holding("usb:port-3-1.2", upload):
        with pytest.raises(DeviceBusyError) as busy:
            await pick()
        assert busy.value.holder == "upload"

    conn = await pick()
    handle = await conn.subscribe(TelemetryWindow(duration_seconds=1.0))
    try:
        for _ in range(300):  # the session's reader takes the port on its first read
            await asyncio.sleep(0.01)  # never slept on inside the hold: that starves the reader
            try:
                with owner.holding("usb:port-3-1.2", upload):
                    pass
            except DeviceBusyError as refused:
                assert refused.holder == "session"
                break
        else:
            pytest.fail("the legacy session never held the board under its device ref")
    finally:
        await conn.unsubscribe(handle)
        await conn.aclose()
