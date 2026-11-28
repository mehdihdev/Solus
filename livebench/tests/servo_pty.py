"""SOLUSDEV-330 P12-02 (test helper): an emulated servo bus on a pseudo-terminal pair.

`ServoPty` holds the master of an `os.openpty()` pair; the slave is the "adapter" a relay or a
test opens. A thread answers protocol-0 frames (PING, READ, WRITE; a broadcast WRITE) through
`servo_bus_sim.SimServo` memory, so the EEPROM lock rule, Response_Status_Level (ack on or off),
Model_Number 777, two motors at one id (`in_sync`) and the joint model (toward Goal_Position at
Goal_Speed while torque is on) are the simulator's own. Every whole frame in, every reply out and
every foreign frame is logged with the emulator's own monotonic time (seconds since it started).

Faults (each may be set at any time by the test):
- `reply_delay_s`: every reply leaves that long after its request.
- `silent_ids`: a request to one of these ids is carried out but answered by nothing.
- `late_reply_s`: the NEXT reply only leaves that long after its request (past a bus timeout),
  then the fault clears itself (reads back None).
- `garble`: every reply's checksum is wrong.
- `foreign(start_at_s, frame, every_s)`: another master puts `frame` on the bus at that emulator
  time (and every `every_s` after); the servos answer it as any request. A foreign frame that
  fires while a reply is held splits it: the first half of the reply, the foreign frame, then the
  rest at the reply's own time (two masters' bytes interleave).
- `lie(mode, ticks)`: "echo" reads back the last bytes written to each address whatever the
  servo holds; "frozen" reads Present_Position as it was when the lie began; "offset" reads it
  `ticks` off. The servo itself is unchanged.

Garbage is answered by nothing; a frame split across writes is answered once, when whole.
Never opens a real device: the only node is the pty's own slave.
"""

from __future__ import annotations

import os
import select
import threading
import time
import tty
from collections.abc import Callable
from dataclasses import dataclass, replace

from livebench.hardware.channel import Frame
from servo_bus_sim import ServoBusSim, SimServo, sim_status_reply

_READ, _WRITE = 0x02, 0x03
_POSITION, _VOLTAGE, _TEMPERATURE = 56, 62, 63
_SEED_VOLTAGE, _SEED_TEMPERATURE = 74, 30  # 7.4 V, 30 C: what an idle servo reads
_HEADER = b"\xff\xff"
_MAX_LENGTH = 250
_TICK_S = 0.005
_JOIN_S = 2.0
_GARBLE = 0x5A
PTY_LIES = ("echo", "frozen", "offset")


@dataclass(frozen=True)
class LoggedFrame:
    at_s: float  # the emulator's own monotonic clock, seconds since it started
    way: str  # "in" (a master's request), "out" (a servo's reply), "foreign" (another master)
    data: bytes


@dataclass(frozen=True)
class _SpHeld:
    due_s: float
    data: bytes  # what is still to be sent
    whole: bytes  # the reply as logged


@dataclass(frozen=True)
class _SpTimer:
    due_s: float
    every_s: float | None
    action: Callable[[], None]


def _sp_checksum_ok(frame: bytes) -> bool:
    return (~sum(frame[2:-1]) & 0xFF) == frame[-1]


def _sp_split(buf: bytes) -> tuple[list[bytes], bytes]:
    """The whole valid frames at the front of `buf`, and the bytes kept for the next read."""
    frames: list[bytes] = []
    while True:
        start = buf.find(_HEADER)
        if start < 0:
            return frames, buf[-1:] if buf.endswith(b"\xff") else b""
        buf = buf[start:]
        if len(buf) < 4:
            return frames, buf
        if buf[2] == 0xFF or not 2 <= buf[3] <= _MAX_LENGTH:
            buf = buf[1:]
            continue
        end = 4 + buf[3]
        if len(buf) < end:
            return frames, buf
        if _sp_checksum_ok(buf[:end]):
            frames.append(buf[:end])
            buf = buf[end:]
        else:
            buf = buf[1:]


class ServoPty:
    """An emulated servo bus behind a pty slave; see the module docstring."""

    def __init__(self, servos: list[SimServo], *, in_sync: bool = False) -> None:
        self.reply_delay_s = 0.0
        self.silent_ids: set[int] = set()
        self.late_reply_s: float | None = None
        self.garble = False
        self.dropped = 0  # bytes the master could not take (nobody read the slave)
        self._sim = ServoBusSim(servos, in_sync=in_sync)
        self._lock = threading.RLock()
        self._log: list[LoggedFrame] = []
        self._held: list[_SpHeld] = []
        self._timers: list[_SpTimer] = []
        self._written: dict[tuple[int, int], int] = {}
        self._lying: tuple[str, int] | None = None
        self._frozen: dict[int, int] = {}
        self._inbuf = b""
        self._master, self._slave = os.openpty()
        tty.setraw(self._slave)  # no echo, no newline rewriting: bytes pass as they are
        os.set_blocking(self._master, False)
        self.slave_path = os.ttyname(self._slave)
        self._wake_r, self._wake_w = os.pipe()
        self._stop = threading.Event()
        self._t0 = time.monotonic()
        self._last_s = 0.0
        self._seed()
        self._thread = threading.Thread(target=self._run, name="servo-pty", daemon=True)
        self._thread.start()

    # ---- the test's handles

    def now(self) -> float:
        return time.monotonic() - self._t0

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    @property
    def log(self) -> tuple[LoggedFrame, ...]:
        with self._lock:
            return tuple(self._log)

    def frames(self, way: str) -> list[bytes]:
        return [entry.data for entry in self.log if entry.way == way]

    def servo(self, servo_id: int) -> SimServo:
        with self._lock:
            return next(s for s in self._sim.servos if s.current_id == servo_id)

    def power_cycle(self) -> None:
        with self._lock:
            self._sim.power_cycle()
            self._seed()

    def move_by_hand(self, servo_id: int, ticks: int, at_s: float) -> None:
        """Turn every servo at `servo_id` by `ticks` (signed) at emulator time `at_s`."""
        self._at(at_s, None, lambda: self._hand(servo_id, ticks))

    def foreign(self, start_at_s: float, frame: bytes, every_s: float | None = None) -> None:
        if every_s is not None and every_s <= 0:
            raise ValueError("every_s must be positive")
        self._at(start_at_s, every_s, lambda: self._foreign(frame))

    def lie(self, mode: str | None, ticks: int = 0) -> None:
        if mode is not None and mode not in PTY_LIES:
            raise ValueError("unknown lying mode")
        with self._lock:
            self._lying = None if mode is None else (mode, ticks)
            self._frozen = {s.current_id: s.position for s in self._sim.servos}

    def close(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        os.write(self._wake_w, b"x")
        self._thread.join(_JOIN_S)
        for fd in (self._master, self._slave, self._wake_r, self._wake_w):
            os.close(fd)

    def __enter__(self) -> ServoPty:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # ---- the bus thread

    def _run(self) -> None:
        while not self._stop.is_set():
            ready = select.select([self._master, self._wake_r], [], [], _TICK_S)[0]
            data = self._drain() if self._master in ready else b""
            with self._lock:
                self._step(data)

    def _drain(self) -> bytes:
        try:
            return os.read(self._master, 4096)
        except OSError:  # nothing there after all, or the slave side closed
            return b""

    def _step(self, data: bytes) -> None:
        now = self.now()
        self._sim.advance(now - self._last_s)
        self._last_s = now
        self._fire_due(now)
        frames, self._inbuf = _sp_split(self._inbuf + data)
        for frame in frames:
            self._record("in", frame)
            self._answer(frame, now)
        self._release(now)

    def _record(self, way: str, data: bytes) -> None:
        self._log.append(LoggedFrame(self.now(), way, data))

    def _emit(self, data: bytes) -> None:
        try:
            sent = os.write(self._master, data)
        except OSError:
            sent = 0
        self.dropped += len(data) - sent

    def _at(self, at_s: float, every_s: float | None, action: Callable[[], None]) -> None:
        with self._lock:
            self._timers = [*self._timers, _SpTimer(at_s, every_s, action)]
            self._fire_due(self.now())

    def _fire_due(self, now: float) -> None:
        due = [t for t in self._timers if t.due_s <= now]
        again = [replace(t, due_s=t.due_s + t.every_s) for t in due if t.every_s is not None]
        self._timers = [t for t in self._timers if t.due_s > now] + again
        for timer in due:
            timer.action()

    def _release(self, now: float) -> None:
        ready = sorted((h for h in self._held if h.due_s <= now), key=lambda h: h.due_s)
        self._held = [h for h in self._held if h.due_s > now]
        for held in ready:
            self._emit(held.data)
            self._record("out", held.whole)

    def _answer(self, frame: bytes, now: float) -> None:
        reply = self._respond(frame)
        if not reply:
            return
        delay = self.reply_delay_s if self.late_reply_s is None else self.late_reply_s
        self.late_reply_s = None
        self._held = [*self._held, _SpHeld(now + delay, reply, reply)]

    def _respond(self, frame: bytes) -> bytes:
        servo_id, instruction, params = frame[2], frame[4], frame[5:-1]
        if instruction == _WRITE and params:
            for i, byte in enumerate(params[1:]):
                self._written[(servo_id, params[0] + i)] = byte
        reply = self._lie(servo_id, params) if instruction == _READ and len(params) == 2 else None
        if reply is None:
            self._sim.send(Frame(payload=frame))
            got = self._sim.recv()
            reply = got.payload if got else b""
        if not reply or servo_id in self.silent_ids:
            return b""
        return reply[:-1] + bytes([reply[-1] ^ _GARBLE]) if self.garble else reply

    def _lie(self, servo_id: int, params: bytes) -> bytes | None:
        found = [s for s in self._sim.servos if s.connected and s.current_id == servo_id]
        if self._lying is None or len(found) != 1:
            return None
        servo, (address, size), (mode, ticks) = found[0], params, self._lying
        data = bytearray(servo.mem[address : address + size])
        if mode == "echo":
            data = bytearray(
                self._written.get((servo_id, address + i), byte) for i, byte in enumerate(data)
            )
        elif address <= _POSITION and _POSITION + 2 <= address + size:
            shown = self._frozen.get(servo_id, servo.position) if mode == "frozen" else None
            value = shown if shown is not None else servo.position + ticks
            at = _POSITION - address
            data[at : at + 2] = (value & 0xFFFF).to_bytes(2, "little")
        return sim_status_reply(servo.current_id, bytes(data), servo.error)

    def _hand(self, servo_id: int, ticks: int) -> None:
        for servo in self._sim.servos:
            if servo.current_id == servo_id:
                servo.set_position(servo.position + ticks)

    def _foreign(self, frame: bytes) -> None:
        now = self.now()
        lead = next((h for h in self._held if h.due_s > now), None)
        if lead is not None:  # the other master talks over a reply on its way out
            half = len(lead.data) // 2
            self._emit(lead.data[:half])
            self._held = [replace(h, data=h.data[half:]) if h is lead else h for h in self._held]
        self._emit(frame)
        self._record("foreign", frame)
        self._answer(frame, now)

    def _seed(self) -> None:
        for servo in self._sim.servos:
            servo.mem[_VOLTAGE] = _SEED_VOLTAGE
            servo.mem[_TEMPERATURE] = _SEED_TEMPERATURE
