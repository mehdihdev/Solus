"""AUTHORED servo-bus simulator (SOLUSDEV-326 P7-T2): a fake port speaking the Feetech STS wire.

Not a recording: written from the vendor memory map and checked against the RECORDED goldens
in fixtures/servo_bus/. It sits behind the `Channel` seam, so `FeetechBus` and the bus ops drive
it as they drive a real port. Each servo keeps a live memory image plus the persistent EEPROM:
a write to addresses 5..39 reaches the persistent image only while Lock (55) reads 0, so
`power_cycle()` reverts what was written under Lock 1 and resets RAM. Wire conventions:

- Two servos at one id collide. `in_sync=True` makes their replies start together: identical
  bytes look like one servo, differing bytes OR together; otherwise the second reply lands one
  byte late and the bus carries garbage.
- An ID write acks with the old id (`ack_id="old"`) or the new one (`ack_id="new"`).
- Response_Status_Level 0 sends no ack for a write; ping and read still answer.
- `strict_frames` (a set of request frames) fails the test on any other frame.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from livebench.hardware.channel import Frame
from solus_api.hardware.config import TransportBinding, TransportKind

_READ, _WRITE = 0x02, 0x03
_BROADCAST = 254
_ID, _BAUD, _LEVEL = 5, 6, 8
_LOCK, _POSITION = 55, 56
# AUTHORED motion registers: the vendor's published STS addresses (LeRobot table), unverified on
# a real servo until P10. Speed 0 and Acceleration 0 mean "unlimited"; Solus never writes them.
_TORQUE, _ACCEL, _GOAL, _SPEED, _TORQUE_LIMIT = 40, 41, 42, 46, 48
_FULL_TORQUE_LIMIT = 1000
_MIN, _MAX, _EEPROM_END = 9, 11, 40
_BAUDS = (1_000_000, 500_000, 250_000, 128_000, 115_200, 76_800, 57_600, 38_400)


def sim_status_reply(servo_id: int, params: bytes = b"", error: int = 0) -> bytes:
    body = bytes([servo_id, len(params) + 2, error, *params])
    return b"\xff\xff" + body + bytes([~sum(body) & 0xFF])


@dataclass
class SimServo:
    servo_id: int
    model: int = 777
    baud_index: int = 0
    position: int = 2047
    error: int = 0
    connected: bool = True
    ack_id: str = "old"
    stuck: set[int] = field(default_factory=set)  # addresses that ack a write but ignore it
    eeprom: dict[int, int] = field(default_factory=dict)  # the persistent image
    mem: bytearray = field(default_factory=lambda: bytearray(256))
    _exact: float = field(default=0.0, init=False, repr=False)  # position between whole ticks

    def __post_init__(self) -> None:
        self.eeprom = {
            3: self.model & 0xFF,
            4: self.model >> 8,
            _ID: self.servo_id,
            _BAUD: self.baud_index,
            _LEVEL: 1,
            _MIN: 0,
            _MIN + 1: 0,
            _MAX: 0xFF,
            _MAX + 1: 0x0F,
        }
        self.power_cycle()

    def power_cycle(self) -> None:
        """EEPROM as persisted; RAM back to power-on (torque off, Lock 1)."""
        self.mem = bytearray(256)
        for address, value in self.eeprom.items():
            self.mem[address] = value
        self.mem[_LOCK] = 1
        self.mem[_TORQUE_LIMIT : _TORQUE_LIMIT + 2] = _FULL_TORQUE_LIMIT.to_bytes(2, "little")
        self.set_position(self.position)
        self.mem[_GOAL : _GOAL + 2] = self.mem[_POSITION : _POSITION + 2]  # goal at the pose

    @property
    def current_id(self) -> int:
        return self.mem[_ID]

    def set_position(self, ticks: int) -> None:
        self.position = ticks
        self._exact = float(ticks)
        self.mem[_POSITION : _POSITION + 2] = (ticks & 0xFFFF).to_bytes(2, "little")

    def advance(self, dt: float) -> None:
        """Move `dt` seconds toward Goal_Position at Goal_Speed ticks/s (0 = at once), only with
        torque on and a non-zero torque limit. Acceleration is not modelled."""
        if not self.connected or self.get(_TORQUE) != 1 or self.get(_TORQUE_LIMIT, 2) == 0:
            return
        gap = self.get(_GOAL, 2) - self._exact
        speed = self.get(_SPEED, 2)
        step = gap if speed == 0 else max(-speed * dt, min(speed * dt, gap))
        exact = self._exact + step
        self.set_position(round(exact))
        self._exact = exact

    def get(self, address: int, size: int = 1) -> int:
        return int.from_bytes(self.mem[address : address + size], "little")

    def poke(self, address: int, value: int, size: int = 1) -> None:
        """Test setup: set memory (and the persistent image for EEPROM) directly."""
        for i, byte in enumerate(value.to_bytes(size, "little")):
            self.mem[address + i] = byte
            if address + i < _EEPROM_END:
                self.eeprom[address + i] = byte

    def write(self, address: int, data: bytes) -> None:
        for i, byte in enumerate(data):
            at = address + i
            if at in self.stuck:
                continue
            self.mem[at] = byte
            if at < _EEPROM_END and self.mem[_LOCK] == 0:
                self.eeprom[at] = byte


class ServoBusSim:
    """A `Channel` over simulated servos, one request outstanding at a time."""

    kind = TransportKind.USB_SERIAL

    def __init__(
        self,
        servos: list[SimServo],
        *,
        port_baud: int = 1_000_000,
        in_sync: bool = False,
        strict_frames: set[bytes] | None = None,
        binding: str = "SIM0000001",
    ) -> None:
        self.servos = servos
        self.port_baud = port_baud
        self.in_sync = in_sync
        self.strict_frames = strict_frames
        self.identity = TransportBinding(kind=TransportKind.USB_SERIAL, binding=binding)
        self.params: dict[str, object] = {"baud": port_baud, "timeout_s": 0.05}
        self.transcript: list[tuple[bytes, bytes]] = []
        self._pending = b""
        self.closed = False

    def power_cycle(self) -> None:
        for servo in self.servos:
            servo.power_cycle()

    def advance(self, dt: float) -> None:
        for servo in self.servos:
            servo.advance(dt)

    def frames(self, instruction: int) -> list[bytes]:
        """Every request frame of one instruction type, in order."""
        return [req for req, _ in self.transcript if req[4] == instruction]

    def _listening(self) -> list[SimServo]:
        return [s for s in self.servos if s.connected and _BAUDS[s.baud_index] == self.port_baud]

    @staticmethod
    def _answer(servo: SimServo, instruction: int, params: bytes) -> bytes:
        if instruction == _READ:
            data = bytes(servo.mem[params[0] : params[0] + params[1]])
            return sim_status_reply(servo.current_id, data, servo.error)
        before = servo.current_id
        if instruction == _WRITE:
            servo.write(params[0], params[1:])
            if servo.mem[_LEVEL] == 0:
                return b""
        ack = servo.current_id if servo.ack_id == "new" else before
        return sim_status_reply(ack, b"", servo.error)

    def send(self, frame: Frame) -> None:
        data = frame.payload
        if self.strict_frames is not None and data not in self.strict_frames:
            raise AssertionError(f"unplanned frame {data.hex()}")
        reply = self._respond(data)
        self.transcript.append((data, reply))
        self._pending += reply

    def _respond(self, data: bytes) -> bytes:
        if len(data) < 6 or data[:2] != b"\xff\xff" or (~sum(data[2:-1]) & 0xFF) != data[-1]:
            return b""
        servo_id, instruction, params = data[2], data[4], data[5:-1]
        if servo_id == _BROADCAST:
            if instruction == _WRITE:
                for servo in self._listening():
                    servo.write(params[0], params[1:])
            return b""
        servos = [s for s in self._listening() if s.current_id == servo_id]
        replies = [self._answer(s, instruction, params) for s in servos]
        if len(replies) < 2 or (self.in_sync and len(set(replies)) == 1):
            return replies[0] if replies else b""
        # in step, differing bytes still OR on the wire; otherwise the second lands a byte late
        late = replies[1] if self.in_sync else b"\x00" + replies[1]
        merged = bytearray(max(len(replies[0]), len(late)))
        for source in (replies[0], late):
            for i, byte in enumerate(source):
                merged[i] |= byte
        return bytes(merged)

    def recv(self, max_bytes: int = 4096) -> Frame | None:
        out, self._pending = self._pending[:max_bytes], self._pending[max_bytes:]
        return Frame(payload=out) if out else None

    def flush_input(self) -> None:
        self._pending = b""

    def close(self) -> None:
        self.closed = True
