"""The routed facade (SOLUSDEV-330 P12-06): a servo bus behind a robot computer, held from here.

`RoutedLocal(local, host)` answers like `livebench.local` (every name it does not define is the
local module's) but opens a bus through `host`'s relay: `bus_hold.open_bus` itself, over a fresh
registry whose one opener wraps the host's USB-serial channel in a `GuardedChannel`. The laptop's
driver, checks and lock run as on this machine; the relay only carries the bytes.

The guard listens `QUIET_S` before anything is sent (the quiet probe), keeps a sticky count of
the bytes the input resets threw away, and refuses a send after one, or one over `SEND_MAX`
bytes, before anything leaves. While a change step is open every send first settles the host's
pipelined resets, so a byte thrown away just before a change frame stops that frame; a read step
lets its sends pass and is judged when it ends, so the driver can find two motors at one ID (its
own collision verdict: those bytes were its motors', not another program's). A `RoutedHandle`
turns what went wrong into the words of the hardware API doc's "Behind a robot computer" and
keeps the robot's clock offset fresh while it is held. Nothing here holds or logs a label, a
host, a user, a path or a delay.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol, TypeVar, cast

from solus_api.hardware.config import TransportBinding, TransportKind
from solus_api.livebench.sessions import DeviceBusyError

from livebench.hardware import bus_hold
from livebench.hardware.bus_checks import _COLLIDED
from livebench.hardware.bus_ops import (
    BusHandle,
    BusRefused,
    BusUncertain,
    CalibrationValues,
    CheckWire,
    RefusalReason,
    WriteWire,
)
from livebench.hardware.channel import (
    Channel,
    Frame,
    TransportRegistry,
    TransportUnavailableError,
)
from livebench.hardware.registries import Registries
from livebench.remote.errors import RemoteHostError

if TYPE_CHECKING:
    from livebench.remote.host import RemoteHost

log = logging.getLogger(__name__)

SEND_MAX: Final = 256  # one send on a write-capable relayed channel, in bytes
QUIET_S: Final = 0.25  # the quiet probe's listen before anything is sent
RELAY_DELAY_MAX_MS: Final = 100  # a write's (and a routine's) slowest of 8 pings
KEEPALIVE_S: Final = 20.0  # a held routed handle re-learns the robot's clock this often
_RB2_JOIN_S: Final = 10.0  # close waits this long for a keepalive ping in flight

_RB2_GONE: Final = "The adapter is no longer connected."
_RB2_STOPPED: Final = "The adapter stopped answering."
_RB2_NOT_QUIET: Final = (
    "Another program is talking on this bus on the robot computer: stop it there first."
)
_RB2_STRAY_WRITE: Final = (
    "Another program started talking on this bus on the robot computer during the write: "
    "it may have landed."
)
# the plugins' unlocked sentence, held equal to theirs by a test (shared code imports no plugin)
_RB2_LEFT_UNLOCKED: Final = " The motor's memory may be left unlocked; power-cycle it."
# the plugins' collision sentence (several motors at one ID), held equal to theirs by a test
_RB2_SHARED_ID: Final = "Several motors answer at this ID."
_RB2_IN_USE: Final = "That device is in use by another program on the robot computer."
_RB2_LINK_LOST: Final = "The adapter stopped answering during the write: it may have landed."
_RB2_LANDED: Final = " If it landed, it reached the robot computer within 0.5 s of being sent."
_RB2_BUSY: Final = cast("RefusalReason", "busy")  # the facade's own reason (R7)
_RB2_KEEPALIVE_ENDED: Final = "routed bus keepalive ended: a clock ping failed"
# a check's own collision verdicts (the vendor-free checks' words): several motors at one ID
_RB2_COLLIDED: Final = (_COLLIDED, "Two motors share ID")

_Rb2T = TypeVar("_Rb2T")
_Rb2Step = Literal["read", "change"]


def _rb2_listen(inner: Channel) -> None:
    """The quiet probe: read until QUIET_S has passed; any byte means another master talks."""
    end = time.monotonic() + QUIET_S
    while True:
        if inner.recv() is not None:
            raise OSError(errno.EPROTO, "not quiet")
        if time.monotonic() >= end:
            return


def _rb2_collided(result: object) -> bool:
    """Is this check's answer the driver's own finding of several motors at one ID?"""
    line = result.get("line") if isinstance(result, dict) else None
    return isinstance(line, str) and any(words in line for words in _RB2_COLLIDED)


class _Rb2Held(BusHandle, Protocol):
    """`bus_hold`'s handle: a `BusHandle` that also answers `calibration_blocker`."""

    def calibration_blocker(self, servo_id: int) -> str | None: ...


class GuardedChannel:
    """A relayed `Channel` that was quiet when opened and refuses a send after a stray byte."""

    def __init__(self, inner: Channel, host: RemoteHost) -> None:
        self._inner, self._host = inner, host
        self.kind, self.identity = inner.kind, inner.identity
        self.path = inner.identity.last_seen_path or ""
        self.stray = 0  # sticky: the bytes input resets threw away since the open
        self._lock = threading.Lock()
        self._closed = False
        self._step: _Rb2Step | None = None  # the open step of the handle, if any
        try:
            _rb2_listen(inner)
        except BaseException:
            inner.close()
            raise

    def strayed(self) -> bool:
        """Fold the host's new discarded count into `stray`; True once any byte was thrown away."""
        with self._lock:
            self.stray += self._host.discarded(self.path)
            return self.stray > 0

    @contextlib.contextmanager
    def step(self, kind: _Rb2Step) -> Iterator[int]:
        """One step of the handle; yields the sticky count before it (what `forgive` restores)."""
        self.strayed()
        self._step = kind
        try:
            yield self.stray
        finally:
            self._step = None

    def forgive(self, before: int) -> None:
        """The step's thrown-away bytes were its own motors' (the driver found a collision):
        drain what they left, then drop them from the sticky count."""
        with contextlib.suppress(OSError):
            self._inner.flush_input()
            self._settle()
        with self._lock:
            self._host.discarded(self.path)
            self.stray = before

    def _settle(self) -> None:
        try:
            self._host.settle()
        except RemoteHostError:
            raise OSError(errno.EIO, "the relay is gone") from None

    def send(self, frame: Frame, *, last_check: Callable[[], None] | None = None) -> None:
        """`last_check` (a gate's) runs after every wait, just before the bytes leave: a raise
        there sends nothing, and the relay's deadline counts from the write that follows it."""
        if self._step == "change":  # every reset's count is in before a change frame can go
            self._settle()
        if self._step != "read" and self.strayed():
            raise OSError(errno.EPROTO, "stray bytes")
        if len(frame.payload) > SEND_MAX:
            raise OSError(errno.EMSGSIZE, "too long")
        if last_check is not None:
            last_check()
        self._inner.send(frame)

    def recv(self, max_bytes: int = 4096) -> Frame | None:
        return self._inner.recv(max_bytes)

    def flush_input(self) -> None:
        self._inner.flush_input()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._inner.close()


class RoutedHandle:
    """A `BusHandle` held through a relay: the same methods, the routed words, a keepalive."""

    routed = True

    def relay_delay(self) -> dict[str, int]:
        """The slowest of 8 pings to this handle's relay, in whole ms (it re-learns the offset)."""
        return {"slowest_ms": round(self._host.mono_clock()["slowest_ms"])}

    def __init__(self, handle: BusHandle, host: RemoteHost, channel: GuardedChannel) -> None:
        self.device_ref = handle.device_ref
        self._handle = cast("_Rb2Held", handle)  # bus_hold's handle has calibration_blocker too
        self._host, self.channel = host, channel
        self._stop = threading.Event()
        self._close_lock = threading.Lock()
        #: One step at a time on this handle, held across the step and its call: a status poll
        #: on one thread never opens its read step inside a press's change step on another.
        self._step_lock = threading.RLock()
        self._closed = False
        self._keepalive = threading.Thread(
            target=self._keep, name="routed-bus-keepalive", daemon=True
        )
        self._keepalive.start()

    def strayed(self) -> bool:
        return self.channel.strayed()

    # ---- read-only steps: never "may have landed"

    def rules(self) -> dict[str, dict[str, object]]:
        return self._read(self._handle.rules)

    def check(self, name: str, params: dict[str, object]) -> CheckWire:
        return self._read(lambda: self._handle.check(name, params), _rb2_collided)

    def record(self, kind: Literal["middle", "range"], ids: Sequence[int]) -> dict[str, object]:
        return self._read(lambda: self._handle.record(kind, ids))

    def calibration(self) -> dict[str, CalibrationValues]:
        return self._read(self._handle.calibration)

    def calibration_blocker(self, servo_id: int) -> str | None:
        return self._read(lambda: self._handle.calibration_blocker(servo_id))

    def _read(
        self, call: Callable[[], _Rb2T], collided: Callable[[object], bool] | None = None
    ) -> _Rb2T:
        """A read step: its sends pass a stray byte; a stray is judged when it ends, unless the
        driver's own answer is a collision (then the bytes were its motors')."""
        with self._step_lock, self.channel.step("read") as before:
            try:
                result = call()
            except Exception as exc:
                refusal = self._read_refusal(exc)
                if refusal is None:
                    raise
                raise refusal from exc
            if collided is not None and collided(result):
                self.channel.forgive(before)
            elif self.strayed():
                raise BusRefused("precondition", _RB2_NOT_QUIET)
            return result

    def _read_refusal(self, exc: Exception) -> BusRefused | None:
        if self.strayed():
            return BusRefused("precondition", _RB2_NOT_QUIET)
        if isinstance(exc, OSError):
            return BusRefused("not_here", _RB2_STOPPED)
        return None

    # ---- the change steps

    def write(self, servo_id: int | None, field: str, value: int) -> WriteWire:
        return self._change(lambda: self._handle.write(servo_id, field, value), servo_id)

    def apply_calibration(self, servo_id: int, values: CalibrationValues) -> WriteWire:
        return self._change(lambda: self._handle.apply_calibration(servo_id, values), servo_id)

    def _change(self, call: Callable[[], WriteWire], servo_id: int | None) -> WriteWire:
        """A change step, one at a time on this handle. An R6 before any change frame is asked
        again as a read: two motors at `servo_id` read the driver's words, not R6."""
        with self._step_lock:
            try:
                with self.channel.step("change") as before:
                    return self._changed(call, before)
            except BusRefused as refused:
                if refused.words != _RB2_NOT_QUIET or not self._shared_id(servo_id, before):
                    raise
                raise BusRefused("collision", _RB2_SHARED_ID) from refused

    def _changed(self, call: Callable[[], WriteWire], before: int) -> WriteWire:
        try:
            return call()
        except (BusRefused, BusUncertain, OSError) as exc:
            if isinstance(exc, BusRefused) and exc.reason == "collision":
                self.channel.forgive(before)  # the driver's own verdict and words
                raise
            refusal = self._change_refusal(exc)
            if refusal is None:
                raise
            raise refusal from exc

    def _shared_id(self, servo_id: int | None, before: int) -> bool:
        """Do several motors answer at `servo_id`? Then the bytes the change step's guard
        counted were theirs: drop them back to `before` (the change step's)."""
        if servo_id is None:
            return False
        with self.channel.step("read"):
            try:
                found = self._handle.check("exactly_one_responder", {"ids": [servo_id]})
            except (BusRefused, BusUncertain, OSError):
                return False
        if not _rb2_collided(found):
            return False
        self.channel.forgive(before)
        return True

    def _change_refusal(self, exc: Exception) -> Exception | None:
        """A refusal (before any change frame) or the routed "may have landed" words."""
        if isinstance(exc, BusRefused):
            return BusRefused("precondition", _RB2_NOT_QUIET) if self.strayed() else None
        if isinstance(exc, BusUncertain):
            if self.strayed():
                unlocked = _RB2_LEFT_UNLOCKED if "lock" in exc.may_have_changed else ""
                return BusUncertain(_RB2_STRAY_WRITE + unlocked, ("stray", *exc.may_have_changed))
            return BusUncertain(exc.words + _RB2_LANDED, exc.may_have_changed)
        return BusUncertain(_RB2_LINK_LOST + _RB2_LANDED, ("unknown",))

    # ---- the keepalive and the close

    def _keep(self) -> None:
        while not self._stop.wait(KEEPALIVE_S):
            try:
                self._host.mono_clock()
            except Exception:
                log.warning(_RB2_KEEPALIVE_ENDED)
                return

    def close(self) -> None:
        """Idempotent: the keepalive stops first, then the handle closes once."""
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        self._stop.set()
        self._keepalive.join(_RB2_JOIN_S)
        self._handle.close()


def _rb2_open_refusal(exc: Exception) -> BusRefused | None:
    """The routed words for what stopped an open (no change frame was sent), or None."""
    if isinstance(exc, RemoteHostError):
        return BusRefused("not_here", str(exc))
    if isinstance(exc, DeviceBusyError):
        return BusRefused(_RB2_BUSY, _RB2_IN_USE) if exc.holder is None else None
    cause = exc.__cause__
    if isinstance(cause, RemoteHostError):
        return BusRefused("not_here", str(cause))
    if isinstance(cause, OSError) and cause.errno == errno.EPROTO:
        return BusRefused("precondition", _RB2_NOT_QUIET)
    if isinstance(cause, OSError):
        return BusRefused("not_here", _RB2_GONE)
    return None


class RoutedLocal:
    """`livebench.local` for a bus behind `host`: `relay_delay` and `open_bus` are its own."""

    def __init__(self, local: Any, host: RemoteHost) -> None:
        self._local, self._host = local, host

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_local"), name)

    def relay_delay(self, device_ref: str) -> dict[str, int]:
        """The slowest of the host's 8 pings, in whole ms; `RemoteHostError` passes raw."""
        if not any(d.get("device_ref") == device_ref for d in self._host.detect_devices()):
            raise BusRefused("not_here", _RB2_GONE)
        return {"slowest_ms": round(self._host.mono_clock()["slowest_ms"])}

    def live_ticks(self, device_ref: str, **who: Any) -> dict[int, int] | None:  # P12-11
        from livebench.stream import routed_motion

        return routed_motion.routed_live_ticks(self._host, device_ref, **who)

    def fit(self, device_ref: str, joints: int, motors: int) -> dict[str, float]:
        from livebench.stream import routed_motion

        return routed_motion.routed_fit(self._host.target.brain_id, device_ref, joints, motors)

    def start_routine(self, device_ref: str, plan_wire: Mapping[str, Any], **who: Any) -> Any:
        from livebench.stream import routed_motion

        return routed_motion.start_routed_routine(self._host, device_ref, plan_wire, **who)

    def open_bus(
        self,
        device_ref: str,
        driver_id: str,
        params: Mapping[str, Any],
        *,
        project_id: Any,
        user_id: Any,
    ) -> RoutedHandle:
        """`bus_hold.open_bus` through the relay. BLOCKING (the probe listens QUIET_S)."""
        made: list[GuardedChannel] = []
        try:
            handle = bus_hold.open_bus(
                device_ref,
                driver_id,
                params,
                project_id=project_id,
                user_id=user_id,
                registries=self._guarded(made),
                list_devices=self._host.list_devices,
            )
        except (RemoteHostError, TransportUnavailableError, DeviceBusyError) as exc:
            refusal = _rb2_open_refusal(exc)
            if refusal is None:
                raise
            log.info("routed bus open refused: reason=%s", refusal.reason)
            raise refusal from None
        return RoutedHandle(handle, self._host, made[-1])

    def _guarded(self, made: list[GuardedChannel]) -> Registries:
        """The host's registries with one opener: its USB serial channel, guarded."""
        host, shared = self._host, self._host.registries

        def open_guarded(binding: TransportBinding, params: Mapping[str, Any]) -> Channel:
            channel = GuardedChannel(shared.transports.open(binding, params), host)
            made.append(channel)
            return channel

        transports = TransportRegistry()
        transports.register(TransportKind.USB_SERIAL, open_guarded)
        return Registries(transports, shared.drivers, shared.interrogators, shared.repo_parsers)
