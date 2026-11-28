"""Listening to a servo bus behind a robot computer (SOLUSDEV-330 P12-10, spec 1.10).

Only the driver's listen frames, and under a routine's live permit its motion writes for those ids,
leave (the driver's checks decide; nothing here parses a frame). Anything else ends the device with
R13; a byte nobody asked for, with R6. No host, user, path or frame is held or logged.
"""

from __future__ import annotations

import collections
import dataclasses
import errno
import itertools
import logging
import math
import threading
import time
from collections.abc import Callable
from typing import Any, Final, Literal, Protocol, TypedDict, cast

from solus_api.hardware.config import HardwareConfig

from livebench.hardware.channel import Channel, Frame
from livebench.hardware.driver import DriverRegistry
from livebench.stream.routed_bus import SEND_MAX, GuardedChannel

log = logging.getLogger(__name__)

OFFSET_EVERY_S: Final = 30.0  # a relayed servo session re-learns the robot's clock this often
RELAYED_POLL_HZ: Final = 10.0  # the sweep cap of a relayed bus whose driver has `poll_hz`
RING: Final = 64  # exchange times kept per class (read, write) per session
GATE_LISTEN_ONLY: Final = "Solus only listens to this device: its driver tried to send."  # R13
#: R6, a session's form: a byte nobody asked for.
GATE_NOT_QUIET: Final = (
    "Another program is talking on this bus on the robot computer: stop it there first."
)
_RBG_BUSY_S: Final = 1.0  # the busy window
_RBG_BUSY_KEEP: Final = 4096  # exchanges a busy window holds at most
_RBG_MS_PER_BUSY_S: Final = 100.0  # busy seconds in the last 1 s -> ms of one 10 Hz tick
_RBG_TIMER_ENDED: Final = "relayed session offset timer ended: a clock ping failed"
_RBG_ENDED: Final = "relayed servo session ended: reason=%s"  # listen_only | not_quiet

_RbgKind = Literal["read", "write", "late"]
_RbgKey = tuple[str, str]  # (the robot computer's brain id, the device ref)


class GateHeldBackError(OSError):
    """A motion frame admitted, then held back after its wait (a Stop, its permit's end): it was
    never sent."""


class GateHost(Protocol):  # onboarding's `RemoteHost`; `target.brain_id` names the computer
    target: Any

    def mono_clock(self) -> dict[str, float]: ...
    def discarded(self, path: str) -> int: ...


class RelayedStats(TypedDict):
    reads_ms: tuple[float, ...]
    writes_ms: tuple[float, ...]
    others_ms: float


@dataclasses.dataclass(frozen=True)
class _RbgPermit:
    token: int
    ids: frozenset[int]
    until: float
    ended: bool = False


_RBG_LOCK: Final = threading.Lock()
_RBG_TOKENS: Final = itertools.count(1)
_RBG_PERMITS: dict[_RbgKey, _RbgPermit] = {}  # one per device: the live one or the last
_RBG_GATED: dict[_RbgKey, GatedListen] = {}  # the open gated session per device


def grant_motion(brain_id: str, device_ref: str, ids: frozenset[int], seconds: float) -> int:
    """A routine's permit for `ids` until monotonic + `seconds`, replacing the device's last."""
    if not ids or not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("a permit names at least one motor and a positive, finite duration")
    with _RBG_LOCK:
        token = next(_RBG_TOKENS)
        _RBG_PERMITS[(brain_id, device_ref)] = _RbgPermit(token, ids, time.monotonic() + seconds)
    log.info("motion permit granted: token=%s motors=%s", token, len(ids))
    return token


def revoke_motion(token: int) -> None:
    """End the permit `token` names; a token a newer grant replaced (or unknown) is inert."""
    with _RBG_LOCK:
        key = next((k for k, p in _RBG_PERMITS.items() if p.token == token), None)
        if key is not None:
            _RBG_PERMITS[key] = dataclasses.replace(_RBG_PERMITS[key], ended=True)


def gated(brain_id: str, device_ref: str) -> GatedListen | None:
    with _RBG_LOCK:
        return _RBG_GATED.get((brain_id, device_ref))


def strayed(brain_id: str, device_ref: str) -> bool:
    """Has the open session on that device thrown away a byte nobody asked for (sticky)?"""
    channel = gated(brain_id, device_ref)
    return channel is not None and channel.strayed()


def relayed_stats(brain_id: str, device_ref: str) -> RelayedStats:
    """The device's rings, and the other sessions' busy time on the same computer (spec 1.2)."""
    with _RBG_LOCK:
        sessions = dict(_RBG_GATED)
    now, own = time.monotonic(), sessions.pop((brain_id, device_ref), None)
    others = sum(c.busy_s(now) for (brain, _), c in sessions.items() if brain == brain_id)
    reads, writes = own.rings() if own is not None else ((), ())
    return {"reads_ms": reads, "writes_ms": writes, "others_ms": others * _RBG_MS_PER_BUSY_S}


def _rbg_live(permit: _RbgPermit) -> bool:
    return not permit.ended and time.monotonic() < permit.until


def _rbg_check(check: Callable[[], bool]) -> bool:  # only True passes; a raise passes nothing
    try:
        return check() is True
    except Exception:  # noqa: BLE001 - a driver's faulty check sends nothing
        return False


class GatedListen:
    """A relayed servo bus's channel over P12-06's guard: the gate, the rings, the offset timer.
    BLOCKING open: the guard listens QUIET_S first (`OSError(EPROTO)` on a byte)."""

    def __init__(self, inner: Channel, host: GateHost, *, listen: Callable[[bytes], bool] | None,
                 motion: Callable[[bytes, frozenset[int]], bool] | None = None,
                 on_end: Callable[[], None] | None = None) -> None:  # fmt: skip
        self._guard = GuardedChannel(inner, cast("Any", host))  # it uses `discarded` alone
        self._host, self._listen, self._motion, self._on_end = host, listen, motion, on_end
        self.kind, self.identity, self.refused_send = inner.kind, inner.identity, False
        self.key: _RbgKey = (host.target.brain_id, inner.identity.device_ref)
        self.ended_with: str | None = None
        self._lock, self._stop = threading.Lock(), threading.Event()
        self._rings = (collections.deque[float](maxlen=RING), collections.deque[float](maxlen=RING))
        self._busy = collections.deque[tuple[float, float]](maxlen=_RBG_BUSY_KEEP)
        self._open: tuple[_RbgKind, float, float | None] | None = None  # kind, sent, last byte
        self._count, self._paused_until = 0, 0.0
        self._stops = 0  # the routine Stops heard (`note_stop`)
        self._timer = threading.Thread(target=self._keep, name="relayed-offset", daemon=True)
        self._timer.start()
        with _RBG_LOCK:
            _RBG_GATED[self.key] = self
            _RBG_PERMITS.pop(self.key, None)  # a permit of an earlier session ends with it

    @property
    def serial_owner(self) -> Any:
        """The robot computer's serial owner: a servo driver registers its motion ops under it."""
        return getattr(self._host, "owner", None)

    @property
    def guard(self) -> GuardedChannel:
        """The guarded channel under the gate (a routine's writes take its change steps)."""
        return self._guard

    def send(self, frame: Frame) -> None:
        stops = self._stops  # a Stop after this instant holds a waiting motion frame back
        while (left := self._paused_until - time.monotonic()) > 0 and not self._stop.is_set():
            self._stop.wait(left)  # pause_sends
        kind, token = self._admit(frame.payload)
        with self._lock:
            self._finish()
            self._open = (kind, time.monotonic(), None)
        try:
            self._guard.send(frame, last_check=lambda: self._again(kind, token, stops))
        except OSError as error:  # only the guard's stray refusal is EPROTO (a change step's)
            if error.errno == errno.EPROTO:
                self._end(GATE_NOT_QUIET)
            raise

    def _admit(self, payload: bytes) -> tuple[_RbgKind, int]:
        if self.ended_with is not None:
            raise OSError(errno.EPERM, self.ended_with)
        if self.strayed():
            self._end(GATE_NOT_QUIET)
            raise OSError(errno.EPROTO, GATE_NOT_QUIET)
        kind, token = self._kind(payload)
        if kind is None:
            self._end(GATE_LISTEN_ONLY)
        if kind is None or kind == "late":
            raise OSError(errno.EPERM, GATE_LISTEN_ONLY)
        return kind, token

    def _kind(self, payload: bytes) -> tuple[_RbgKind | None, int]:  # and the permit's token
        listen, motion = self._listen, self._motion
        if len(payload) > SEND_MAX:
            return None, 0
        if listen is not None and _rbg_check(lambda: listen(payload)):
            return "read", 0
        with _RBG_LOCK:
            permit = _RBG_PERMITS.get(self.key)
        if motion is None or permit is None or not _rbg_check(lambda: motion(payload, permit.ids)):
            return None, 0
        return ("write" if _rbg_live(permit) else "late"), permit.token

    def _again(self, kind: _RbgKind, token: int, stops: int) -> None:
        """After the guard's waits, just before the bytes leave: nothing after the gate's end;
        a motion frame not after a Stop or the end of the permit it was admitted under."""
        if self.ended_with is not None:
            raise OSError(errno.EPERM, self.ended_with)
        with _RBG_LOCK:
            permit = _RBG_PERMITS.get(self.key)
        if kind != "write" or (
            permit is not None and permit.token == token and _rbg_live(permit)
            and self._stops == stops
        ):  # fmt: skip
            return
        with self._lock:
            self._open = None  # nothing left: no exchange to time
        log.info("motion frame held back after a wait: token=%s", token)
        raise GateHeldBackError(errno.EPERM, GATE_LISTEN_ONLY)  # as one after its permit ended

    def note_stop(self) -> None:
        """A routine's Stop: a motion frame already waiting in `send` never leaves."""
        with self._lock:
            self._stops += 1

    def _end(self, words: str) -> None:
        with self._lock:
            first, self.refused_send = self.ended_with is None, True
            self.ended_with = self.ended_with or words
        if first:
            log.warning(_RBG_ENDED, "not_quiet" if words == GATE_NOT_QUIET else "listen_only")
            if self._on_end is not None:
                self._on_end()

    def strayed(self) -> bool:  # the guard's sticky count, the host's new discards folded in
        return self._guard.strayed()

    def recv(self, max_bytes: int = 4096) -> Frame | None:
        frame = self._guard.recv(max_bytes)
        if frame is not None:
            with self._lock:
                if self._open is not None:  # its first reply byte completes the exchange
                    self._count += self._open[2] is None
                    self._open = (self._open[0], self._open[1], time.monotonic())
        return frame

    def _finish(self) -> None:  # held: `_lock`; the exchange in flight, send -> last reply
        opened, self._open = self._open, None
        if opened is not None and opened[2] is not None:
            took = opened[2] - opened[1]
            self._rings[opened[0] == "write"].append(took * 1000.0)
            self._busy.append((opened[2], took))

    def rings(self) -> tuple[tuple[float, ...], tuple[float, ...]]:
        with self._lock:
            return tuple(self._rings[0]), tuple(self._rings[1])

    def busy_s(self, now: float) -> float:  # exchange seconds inside the last `_RBG_BUSY_S`
        start = now - _RBG_BUSY_S
        with self._lock:
            return sum(min(took, end - start) for end, took in self._busy if end > start)

    def exchanges(self) -> int:
        with self._lock:
            return self._count

    def pause_sends(self, seconds: float) -> int:  # sends wait `seconds`; the exchange count
        with self._lock:
            self._paused_until = max(self._paused_until, time.monotonic() + seconds)
            return self._count

    def flush_input(self) -> None:
        with self._lock:
            self._finish()
        self._guard.flush_input()

    def _keep(self) -> None:
        while not self._stop.wait(OFFSET_EVERY_S):
            try:
                self._host.mono_clock()
            except Exception:
                log.warning(_RBG_TIMER_ENDED)
                return

    def close(self) -> None:  # idempotent: the timer, the registry, then the guard (once)
        """Never waits for the timer: a ping stalled on the robot computer ends on its own (the
        daemon timer sees `_stop` after it, and `_keep` takes a late failure)."""
        with self._lock:
            self._finish()
        self._stop.set()
        with _RBG_LOCK:
            if _RBG_GATED.get(self.key) is self:
                del _RBG_GATED[self.key]
        self._guard.close()


class RelayedGate:
    """One relayed servo device's open: its capped config and the opener's wrap."""

    def __init__(self, host: GateHost, drivers: DriverRegistry, config: HardwareConfig, *,
                 on_refused: Callable[[], None] | None = None) -> None:  # fmt: skip
        if config.protocol is None:
            raise ValueError("the device's config needs a protocol before it opens")
        driver_id, self._host, self._on_refused = config.protocol.driver_id, host, on_refused
        self._listen = drivers.listen_frames(driver_id)
        self._motion = drivers.motion_frames(driver_id)
        self.config, self.not_quiet = _rbg_capped(drivers, config), False

    def wrap(self, inner: Channel) -> GatedListen:  # a byte before the open: `not_quiet` (R6)
        try:
            return GatedListen(inner, self._host, listen=self._listen, motion=self._motion,
                               on_end=self._on_refused)  # fmt: skip
        except OSError as error:
            self.not_quiet = self.not_quiet or error.errno == errno.EPROTO
            raise


def _rbg_capped(drivers: DriverRegistry, config: HardwareConfig) -> HardwareConfig:  # poll_hz
    """Fails closed: a rate that is not a finite positive number (a string the driver would
    coerce, a missing one, a bool) is read as the cap, never as unlimited."""
    protocol = config.protocol
    assert protocol is not None  # checked by the caller
    if "poll_hz" not in drivers.get(protocol.driver_id).params_model.model_fields:
        return config  # no rate to cap
    params = {**protocol.params, "poll_hz": _rbg_rate(protocol.params.get("poll_hz"))}
    return config.model_copy(update={"protocol": protocol.model_copy(update={"params": params})})


def _rbg_rate(given: object) -> float:  # a finite positive number, capped; anything else: the cap
    """Compared before any `float()`: an int past a float's range compares exactly and never
    raises; NaN, infinities, zero, negatives and anything above the cap read as the cap."""
    if isinstance(given, bool) or not isinstance(given, int | float):
        return RELAYED_POLL_HZ
    return float(given) if 0 < given <= RELAYED_POLL_HZ else RELAYED_POLL_HZ
