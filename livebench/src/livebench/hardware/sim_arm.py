"""A simulated six-servo arm (SOLUSDEV-326 FU-D), for developers with no arm on the desk.

It is one plug-in device in the local runner's list and opens through the ordinary USB-serial
transport (serial owner and all), so the driver, bus ops and motion ops run on it unchanged. A
background thread advances it in real time. The wire is the servo bus the drivers speak: ping,
read and write frames, each servo keeping a memory image and a persistent EEPROM image (writes to
5..39 persist only while Lock reads 0). Registers are the published addresses the driver's own
table names; Speed 0 means unlimited. Wiring it in is `install`, gated by the API (dev-only).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from solus_api.hardware.config import TransportBinding, TransportKind
from solus_api.hardware.sim_arm import SIM_SERIAL

from livebench.hardware.channel import Opener
from livebench.hardware.usb_serial import open_usb_serial

logger = logging.getLogger(__name__)

__all__ = ["SIM_SERIAL", "SIM_SERVO_IDS", "SimArm", "install"]

SIM_SERVO_IDS: Final = (1, 2, 3, 4, 5, 6)
_PATH: Final = "sim://arm-1"
_TICK_S: Final = 0.02
_MODEL: Final = 777
_MID: Final = 2047
_BAUDS: Final = (1_000_000, 500_000, 250_000, 128_000, 115_200, 76_800, 57_600, 38_400)
_READ, _WRITE, _BROADCAST = 0x02, 0x03, 254
_ID, _BAUD, _LEVEL, _MIN, _MAX, _LOCK = 5, 6, 8, 9, 11, 55
_TORQUE, _GOAL, _SPEED, _LIMIT, _POSITION = 40, 42, 46, 48, 56
_EEPROM_END, _FULL_LIMIT = 40, 1000


def _reply(servo_id: int, params: bytes = b"") -> bytes:
    body = bytes([servo_id, len(params) + 2, 0, *params])
    return b"\xff\xff" + body + bytes([~sum(body) & 0xFF])


@dataclass
class _Servo:
    servo_id: int
    mem: bytearray = field(default_factory=lambda: bytearray(256))
    eeprom: dict[int, int] = field(default_factory=dict)
    exact: float = float(_MID)

    def __post_init__(self) -> None:
        self.eeprom = {3: _MODEL & 0xFF, 4: _MODEL >> 8, _ID: self.servo_id, _BAUD: 0, _LEVEL: 1}
        self.eeprom |= {_MIN: 0, _MIN + 1: 0, _MAX: 0xFF, _MAX + 1: 0x0F}
        for address, value in self.eeprom.items():
            self.mem[address] = value
        self.mem[_LOCK] = 1
        self.put(_LIMIT, _FULL_LIMIT, 2)
        self.put(_POSITION, _MID, 2)
        self.put(_GOAL, _MID, 2)

    def get(self, address: int, size: int = 1) -> int:
        return int.from_bytes(self.mem[address : address + size], "little")

    def put(self, address: int, value: int, size: int = 1) -> None:
        self.mem[address : address + size] = (value & ((1 << 8 * size) - 1)).to_bytes(
            size, "little"
        )

    def write(self, address: int, data: bytes) -> None:
        for i, byte in enumerate(data):
            self.mem[address + i] = byte
            if address + i < _EEPROM_END and self.mem[_LOCK] == 0:
                self.eeprom[address + i] = byte

    def advance(self, dt: float) -> None:
        """Move toward Goal_Position at Goal_Speed ticks/s (0 = at once); torque on, limit > 0."""
        if self.get(_TORQUE) != 1 or self.get(_LIMIT, 2) == 0:
            return
        gap = self.get(_GOAL, 2) - self.exact
        speed = self.get(_SPEED, 2)
        step = gap if speed == 0 else max(-speed * dt, min(speed * dt, gap))
        self.exact += step
        self.put(_POSITION, round(self.exact), 2)


class SimPort:
    """The slice of a serial port the transport drives, over the arm's one bus."""

    def __init__(self, arm: SimArm, baud: int, timeout_s: float) -> None:
        self._arm, self._timeout_s = arm, timeout_s
        self.port = _PATH
        self.baudrate = baud

    @property
    def baudrate(self) -> int:
        return self._arm.baud

    @baudrate.setter
    def baudrate(self, value: int) -> None:
        self._arm.baud = value

    def write(self, data: bytes, /) -> int:
        self._arm.send(data)
        return len(data)

    def read(self, size: int = 1, /) -> bytes:
        data = self._arm.take(size)
        if not data:
            time.sleep(self._timeout_s)  # silence costs the timeout, as on a real port
        return data

    def readline(self, size: int | None = -1, /) -> bytes:
        return self.read(1 if not size or size < 0 else size)

    def reset_input_buffer(self) -> None:
        self._arm.take(1 << 16)

    def close(self) -> None:
        return None


class SimArm:
    """Six servos on one bus. State outlives any one open of the port, as a real arm does."""

    def __init__(self) -> None:
        self.baud = _BAUDS[0]
        self._servos = [_Servo(i) for i in SIM_SERVO_IDS]
        self._pending = b""
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._undo: list[Callable[[], None]] = []

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def open_port(self, path: str, baud: int, *, timeout: float = 0.05, **_: Any) -> SimPort:
        return SimPort(self, baud, timeout)

    def tick(self, dt: float) -> None:
        with self._lock:
            for servo in self._servos:
                servo.advance(dt)

    def send(self, data: bytes) -> None:
        with self._lock:
            self._pending += self._respond(data)

    def take(self, size: int) -> bytes:
        with self._lock:
            out, self._pending = self._pending[:size], self._pending[size:]
            return out

    def _respond(self, data: bytes) -> bytes:
        if len(data) < 6 or data[:2] != b"\xff\xff" or (~sum(data[2:-1]) & 0xFF) != data[-1]:
            return b""
        servo_id, instruction, params = data[2], data[4], data[5:-1]
        listening = [s for s in self._servos if _BAUDS[s.mem[_BAUD]] == self.baud]
        if servo_id == _BROADCAST:
            if instruction == _WRITE:
                for servo in listening:
                    servo.write(params[0], params[1:])
            return b""
        target = next((s for s in listening if s.get(_ID) == servo_id), None)
        if target is None:
            return b""
        if instruction == _READ:
            return _reply(servo_id, bytes(target.mem[params[0] : params[0] + params[1]]))
        if instruction == _WRITE:
            target.write(params[0], params[1:])
            if target.mem[_LEVEL] == 0:
                return b""
        return _reply(servo_id)  # an ID write acks with the old id, as the real servos do

    def _run(self) -> None:
        last = time.monotonic()
        while not self._stop.wait(_TICK_S):
            now = time.monotonic()
            self.tick(now - last)
            last = now

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="sim-arm", daemon=True)
        self._thread.start()

    def remove(self) -> None:
        """Stop the clock and put the runner and the transport back as they were."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        for undo in reversed(self._undo):
            undo()
        self._undo.clear()


def _device() -> Any:
    from livebench.local import LocalDevice
    from livebench.recognition.passive import identify_port

    identity = identify_port(device=_PATH, vid=0x1A86, pid=0x55D3, serial=SIM_SERIAL)
    return LocalDevice(identity=identity, by_id_path=None, ambiguous=False)


def install(local: Any, registries: Any, *, start_thread: bool = True) -> SimArm:
    """Register the arm: one more device in `local.list_devices`, and its serial opens the
    simulator through the USB-serial transport (any other serial opens as before)."""
    arm = SimArm()
    listed = local.list_devices
    local.list_devices = lambda **kw: [*listed(**kw), _device()]
    arm._undo.append(lambda: setattr(local, "list_devices", listed))  # noqa: SLF001

    def around(original: Opener) -> Opener:
        def open_sim_or_real(binding: TransportBinding, params: Mapping[str, Any]) -> Any:
            if binding.binding != SIM_SERIAL:
                return original(binding, params)
            return open_usb_serial(
                binding, params, opener=arm.open_port, resolver=lambda *a, **k: _PATH
            )

        return open_sim_or_real

    arm._undo.append(registries.transports.wrap(TransportKind.USB_SERIAL, around))  # noqa: SLF001
    if start_thread:
        arm.start()
    logger.info("simulated arm registered as %s", SIM_SERIAL)
    return arm
