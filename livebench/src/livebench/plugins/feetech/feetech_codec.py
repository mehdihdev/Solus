"""Feetech STS/SCS wire codec and the one-request-outstanding bus exchange.

Protocol (Dynamixel-1.0 style): frame `FF FF id len instr params… chk`, chk =
`~sum(id..params) & 0xFF`; a status reply is `FF FF id len err params… chk`. Protocol version 0
(STS/SMS) carries 16-bit words little-endian, version 1 (SCS) big-endian — the only difference
this codec knows about. Golden frames pinned in the tests were captured live from an SO-10x arm.

Device replies are untrusted input (§7): reads are bounded to the reply size, checksums verified,
error-flagged replies discarded; a malformed reply is `None`, never an exception.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final, Literal, Protocol

from livebench.hardware.bus_ops import ReplyClass
from livebench.plugins.feetech.feetech_definitions import (
    CONTROL_TABLE_BY_PROTOCOL,
    DEFAULT_CANDIDATE_IDS,
    FEETECH_MODELS,
    HOMING_OFFSET_MAX,
    HOMING_OFFSET_SIGN_BIT,
    MAX_SERVO_ID,
    PRESENT_POSITION_SIGN_BIT,
    FeetechRegister,
)

logger = logging.getLogger(__name__)

_HEADER: Final = b"\xff\xff"
_INSTR_PING: Final = 0x01
_INSTR_READ: Final = 0x02
_INSTR_WRITE: Final = 0x03
#: header(2) + id + len + err + chk — a status reply carrying no params.
_STATUS_OVERHEAD: Final = 6
_BROADCAST_ID: Final = 254
_LISTEN_READ_MAX: Final = 64
#: (address, data length) of the five STS motion writes a routine may send (spec 1.4).
_MOTION_WRITES: Final = frozenset(
    (CONTROL_TABLE_BY_PROTOCOL[0][name].address, CONTROL_TABLE_BY_PROTOCOL[0][name].size)
    for name in ("Torque_Enable", "Acceleration", "Goal_Position", "Goal_Speed", "Torque_Limit")
)


def _one_whole_frame(frame: bytes) -> bool:
    """Exactly one checksummed `FF FF id len instr params… chk` frame, nothing before or after."""
    if len(frame) < _STATUS_OVERHEAD or frame[:2] != _HEADER or len(frame) != frame[3] + 4:
        return False
    return frame[-1] == ~sum(frame[2:-1]) & 0xFF


def is_listen_request(frame: bytes) -> bool:
    """A listen-only session's frame: one PING, or one READ of 1..64 bytes, to one servo."""
    if not _one_whole_frame(frame) or frame[2] > MAX_SERVO_ID:
        return False
    if frame[4] == _INSTR_PING:
        return frame[3] == 2
    return frame[4] == _INSTR_READ and frame[3] == 4 and 1 <= frame[6] <= _LISTEN_READ_MAX


def is_motion_write(frame: bytes, ids: frozenset[int]) -> bool:
    """A routine's frame: one WRITE of one motion register to one of `ids`; torque on only."""
    if not _one_whole_frame(frame) or frame[4] != _INSTR_WRITE or frame[2] == _BROADCAST_ID:
        return False
    if frame[2] not in ids or (frame[5], frame[3] - 3) not in _MOTION_WRITES:
        return False
    return frame[5] != CONTROL_TABLE_BY_PROTOCOL[0]["Torque_Enable"].address or frame[6] == 1


class FeetechBusPort(Protocol):
    """The request-response slice of a port (`BusPortAdapter`, or a test fake)."""

    def write(self, data: bytes) -> int | None: ...

    def read(self, size: int) -> bytes: ...

    def reset_input_buffer(self) -> None: ...

    def close(self) -> None: ...


@dataclass(frozen=True)
class FeetechCodec:
    """Frames in, params out, for one protocol version (word order + control table)."""

    protocol_version: int = 0

    @property
    def table(self) -> dict[str, FeetechRegister]:
        return CONTROL_TABLE_BY_PROTOCOL[self.protocol_version]

    @property
    def _byteorder(self) -> Literal["big", "little"]:
        return "big" if self.protocol_version == 1 else "little"

    def word(self, value: int) -> bytes:
        return (value & 0xFFFF).to_bytes(2, self._byteorder)

    @staticmethod
    def homing_offset(raw: int) -> int:
        """Signed Homing_Offset from its sign-magnitude register value."""
        magnitude = raw & (HOMING_OFFSET_SIGN_BIT - 1)
        return -magnitude if raw & HOMING_OFFSET_SIGN_BIT else magnitude

    def unword(self, data: bytes) -> int:
        return int.from_bytes(data[:2], self._byteorder)

    @staticmethod
    def frame(servo_id: int, instruction: int, params: bytes = b"") -> bytes:
        body = bytes([servo_id, len(params) + 2, instruction, *params])
        return _HEADER + body + bytes([~sum(body) & 0xFF])

    def ping(self, servo_id: int) -> bytes:
        return self.frame(servo_id, _INSTR_PING)

    def read(self, servo_id: int, register: FeetechRegister) -> bytes:
        return self.frame(servo_id, _INSTR_READ, bytes([register.address, register.size]))

    def write(self, servo_id: int, register: FeetechRegister, value: int) -> bytes:
        payload = self.word(value) if register.size == 2 else bytes([value & 0xFF])
        return self.frame(servo_id, _INSTR_WRITE, bytes([register.address]) + payload)

    def read_position(self, servo_id: int) -> bytes:
        return self.read(servo_id, self.table["Present_Position"])

    def read_model(self, servo_id: int) -> bytes:
        return self.read(servo_id, self.table["Model_Number"])

    def write_goal_position(self, servo_id: int, ticks: int) -> bytes:
        return self.write(servo_id, self.table["Goal_Position"], ticks)

    def write_torque(self, servo_id: int, *, enabled: bool) -> bytes:
        return self.write(servo_id, self.table["Torque_Enable"], int(enabled))

    @staticmethod
    def encode_offset(value: int) -> int:
        """Homing_Offset register value (bit 11 sign-magnitude) for a signed offset."""
        if abs(value) > HOMING_OFFSET_MAX:
            raise ValueError(f"a homing offset is within +-{HOMING_OFFSET_MAX}; {value} is not")
        return abs(value) | (HOMING_OFFSET_SIGN_BIT if value < 0 else 0)

    def decode_position(self, raw: int) -> int:
        """Present_Position is sign-magnitude (bit 15) on protocol 0; protocol 1 reads it plain."""
        if self.protocol_version == 1:
            return raw
        magnitude = raw & ((1 << PRESENT_POSITION_SIGN_BIT) - 1)
        return -magnitude if raw >> PRESENT_POSITION_SIGN_BIT & 1 else magnitude

    @staticmethod
    def classify_reply(data: bytes, *, servo_id: int) -> tuple[ReplyClass, bytes | None]:
        """How `data` answers a request to `servo_id`, with its status params when it parses.

        clean: a valid reply with error byte 0. error_flagged: valid, error byte set (params kept,
        the byte logged at debug). garbled: this id's header with a bad checksum or cut short.
        silent: nothing that names this id. A header with no valid frame behind it counts as
        garbled too (overlapping replies lose their ids). A valid reply later beats earlier junk."""
        marker = _HEADER + bytes([servo_id])
        i = data.find(marker)
        seen = False
        while i != -1:
            seen = True
            length = data[i + 3] if len(data) > i + 3 else 0
            end = i + 4 + length
            if length >= 2 and len(data) >= end:
                body = data[i + 2 : end - 1]
                if (~sum(body) & 0xFF) == data[end - 1]:
                    error = data[i + 4]
                    if error == 0:
                        return "clean", bytes(data[i + 5 : end - 1])
                    logger.debug("servo %d flags hardware error 0x%02x", servo_id, error)
                    return "error_flagged", bytes(data[i + 5 : end - 1])
            i = data.find(marker, i + 1)
        if seen or (data[:2] == _HEADER and not FeetechCodec._valid_frame(data)):
            return "garbled", None  # a header with nothing valid behind it: overlapping replies
        return "silent", None

    @staticmethod
    def _valid_frame(data: bytes) -> bool:
        """A whole status frame, for whichever id, starts `data`."""
        length = data[3] if len(data) > 3 else 0
        end = 4 + length
        return (
            length >= 2 and len(data) >= end and (~sum(data[2 : end - 1]) & 0xFF) == data[end - 1]
        )

    @staticmethod
    def parse_reply(data: bytes, *, servo_id: int) -> bytes | None:
        """Status params from `data`, or None: junk is skipped; a bad checksum, another servo's
        reply or a reply flagging a hardware error gives None."""
        reply, params = FeetechCodec.classify_reply(data, servo_id=servo_id)
        return params if reply == "clean" else None

    @staticmethod
    def ticks_to_degrees(ticks: int, *, ticks_per_rev: int, center: int) -> float:
        return (ticks - center) * 360.0 / ticks_per_rev

    @staticmethod
    def degrees_to_ticks(degrees: float, *, ticks_per_rev: int, center: int) -> int:
        """Inverse of `ticks_to_degrees`, clamped into the register range — a wild command can
        only ever pin at an end stop, never wrap or overflow."""
        ticks = round(degrees * ticks_per_rev / 360.0 + center)
        return min(max(ticks, 0), ticks_per_rev - 1)


@dataclass(frozen=True)
class FeetechServo:
    """One discovered servo: bus presence is truth; the model is evidence."""

    servo_id: int
    model_number: int | None

    @property
    def part_number(self) -> str | None:
        return None if self.model_number is None else FEETECH_MODELS.get(self.model_number)


class FeetechBus:
    """One master on one half-duplex bus: a single request outstanding, ever."""

    def __init__(self, port: FeetechBusPort, codec: FeetechCodec | None = None) -> None:
        self._port = port
        self.codec = codec or FeetechCodec()
        #: The polling sweep and teleop/bus-op writes run on different threads; each exchange
        #: is atomic.
        self._lock = threading.Lock()

    def exchange(
        self, servo_id: int, frame: bytes, reply_len: int
    ) -> tuple[ReplyClass, bytes | None]:
        """Flush BEFORE asking: the bus is strictly request-response, so anything already queued
        (noise, a stale frame from a prior slip) is by definition not the answer to THIS
        request — accepting it would serve seconds-old positions as fresh readings."""
        with self._lock:
            self._port.reset_input_buffer()
            self._port.write(frame)
            data = self._port.read(reply_len)
        return self.codec.classify_reply(data, servo_id=servo_id)

    def transact(self, servo_id: int, frame: bytes, reply_len: int) -> bytes | None:
        reply, params = self.exchange(servo_id, frame, reply_len)
        return params if reply == "clean" else None

    def ping(self, servo_id: int) -> bool:
        return self.transact(servo_id, self.codec.ping(servo_id), _STATUS_OVERHEAD) is not None

    def ping_class(self, servo_id: int) -> ReplyClass:
        return self.exchange(servo_id, self.codec.ping(servo_id), _STATUS_OVERHEAD)[0]

    def read_register(self, servo_id: int, name: str) -> int | None:
        """One control-table register as an int, or None (silent servo, bad reply)."""
        register = self.codec.table[name]
        reply_len = _STATUS_OVERHEAD + register.size
        params = self.transact(servo_id, self.codec.read(servo_id, register), reply_len)
        if params is None or len(params) < register.size:
            return None
        raw = self.codec.unword(params) if register.size == 2 else params[0]
        return self.codec.decode_position(raw) if name == "Present_Position" else raw

    def write_register(self, servo_id: int, name: str, raw: int) -> ReplyClass:
        """Write one register; the class of the ack. Silence is not failure (Response_Status_Level
        0 sends no ack), so callers verify by reading back. Broadcast and values the register
        cannot hold are refused before any frame."""
        register = self.codec.table[name]
        if servo_id == _BROADCAST_ID:
            raise ValueError("id 254 is broadcast: a write there reaches every servo")
        if not 0 <= raw < 1 << (8 * register.size):
            raise ValueError(f"{name} cannot hold {raw}")
        frame = self.codec.write(servo_id, register, raw)
        return self.exchange(servo_id, frame, _STATUS_OVERHEAD)[0]

    def read_window(self, servo_id: int, name: str, window: int) -> bytes:
        """The raw bytes of a `window`-reply listen after one read: more than one reply's worth
        means more than one servo answered (the collision probe)."""
        register = self.codec.table[name]
        reply_len = _STATUS_OVERHEAD + register.size
        with self._lock:
            self._port.reset_input_buffer()
            self._port.write(self.codec.read(servo_id, register))
            return self._port.read(reply_len * window)

    def sweep(
        self,
        candidate_ids: Iterable[int] = DEFAULT_CANDIDATE_IDS,
        *,
        deadline: float | None = None,
    ) -> tuple[list[FeetechServo], list[int]]:
        """Clean responders with their model register, plus the ids that answered garbled
        (several servos at one id), in scan order, until `deadline` (`time.monotonic`)."""
        servos: list[FeetechServo] = []
        garbled: list[int] = []
        for servo_id in candidate_ids:
            if deadline is not None and time.monotonic() > deadline:
                break
            reply = self.ping_class(servo_id)
            if reply == "clean":
                servos.append(FeetechServo(servo_id, self.read_register(servo_id, "Model_Number")))
            elif reply == "garbled":
                garbled.append(servo_id)
        return servos, garbled

    def discover(
        self,
        candidate_ids: Iterable[int] = DEFAULT_CANDIDATE_IDS,
        *,
        deadline: float | None = None,
    ) -> list[FeetechServo]:
        """Ping-responders plus their model register, in scan order, until `deadline`
        (`time.monotonic`). A servo whose model read fails is still discovered."""
        return self.sweep(candidate_ids, deadline=deadline)[0]

    def discover_ids(self, candidate_ids: Iterable[int] = DEFAULT_CANDIDATE_IDS) -> list[int]:
        return [servo.servo_id for servo in self.discover(candidate_ids)]

    def close(self) -> None:
        self._port.close()
