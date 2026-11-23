"""One holder per serial device in this process (SOLUSDEV-326; docs/architecture/
hardware-onboarding.md "Identity, leases and telemetry").

Busy used to look like silence, and every open reset the board. Every serial open in the local API
process — a session, an interrogation, an upload — now claims its device here first:

- One holder per device ref. Another claim raises `DeviceBusyError` naming the holder only when
  both are one member working in one project, else only "busy": for a teammate's holder (it may
  be on hardware kept out of the graph and hidden from this member; docs/api/hardware.md §1a),
  another project's, and whenever either claim names no project or no member (such a claim is
  nobody's). The one share: an interrogation of a device the same member's session holds in the
  same project listens on that session's port (`PortListener`), a copy of every byte the session
  reads. It never writes onto the session's bus and never re-rates it.
- Every port the owner opens has HUPCL cleared, so its last close no longer drops DTR and the next
  open no longer restarts an auto-reset board (DTR wired to RESET through a capacitor). The FIRST
  open after the board is plugged in still raises DTR once: benign, the board has just powered up.
  The kernel keeps a tty's termios across opens until the device goes away, so a replugged board
  starts with HUPCL set again and its first open clears it again.
- Another program holding the port (pyserial's `exclusive` flock, or TIOCEXCL) is busy too, with
  no holder named.
- Whether an open would restart a running board (`opening_restarts`, P2-T4) is answered with no
  port opened: a held device opens nothing; a node the owner already opened, the same node it
  cleared HUPCL on (device number, inode and change time), keeps DTR asserted; a node whose USB
  device connected less than `FRESH_PLUG_S` ago is a board that has just powered up. The connect
  time is sysfs `power/connected_duration` of the tty's USB device (`_plugged_seconds`), never
  the node's change time, which a chmod renews. Anything else may restart it, and so may a node
  that is not USB or whose connect time cannot be read.
- A hold that fails after its port opened closes the port and frees the device.
- A pause (`SerialOwner.pause`, P5-T9) gives the device to a tool that opens the port itself, an
  upload or a chip read. A free device is reserved. The same member's session in the same
  project is suspended in place: its port is closed under the I/O lock every read and write
  takes, so never under a read in flight; its reads go quiet and its writes fail with EBUSY;
  resume reopens it with HUPCL cleared, with no reconnect. A paused device refuses every claim.
  A reopen that fails leaves a dead port the session closes as it would an unplugged one, and a
  session that closes while paused leaves the device reserved until the resume. The paused port
  has one closer, the pause or the session's own close, never both. After a pause or a presence
  upload nothing vouches for DTR (the tool may have left it low) until the owner reopens the
  port itself: until then `opening_restarts` answers as for a node it never opened.
- A resume reopens the node the session held or nothing. The path was resolved when the session
  was claimed, and a by-id alias of a bridge with no serial number follows whichever identical
  adapter was plugged in last: a path that is gone or leads to another node (device number and
  inode) is not opened, and a reopen that lands on another node is closed. Either leaves the
  dead port, and the session's reconnect resolves the binding again.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import stat
import termios
import threading
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol
from uuid import UUID

from solus_api.livebench.sessions import DeviceBusyError, SerialPurpose

from livebench.hardware.port_holder import holding_program

logger = logging.getLogger(__name__)

#: What a listener keeps of the session's stream, newest bytes first: device input is untrusted
#: and a slow listener must not grow without bound.
LISTEN_BUFFER_BYTES: Final = 64 * 1024
DEFAULT_LISTEN_TIMEOUT_S: Final = 0.1
#: How long a read of a paused port waits before it returns nothing.
PAUSED_READ_S: Final = 0.1
#: How recently a node's USB device may have connected and still be a board that has just powered
#: up, whose reset on open is benign. A knob: the watcher sees a plug-in within about a second.
FRESH_PLUG_S: Final = 15.0
_SYS_TTY: Final = Path("/sys/class/tty")
#: The tty's sysfs device is its port or its USB interface; the USB device that holds the connect
#: time is one or two levels above. Four bounds the walk well short of the host controller.
_USB_PARENT_LEVELS: Final = 4
#: power/connected_duration is decimal milliseconds: 32 bytes is far more than any uptime needs.
_DURATION_BYTES: Final = 32
_BUSY_ERRNOS: Final = frozenset({errno.EBUSY, errno.EAGAIN})
#: A device node's identity for one plug-in: device number, inode and change time. The kernel
#: makes a new node when the device comes back, so a replugged board never matches.
Node = tuple[int, int, int]


@dataclass(frozen=True)
class Claimant:
    """Who opens a serial device: what for, the project it works in (`scope`) and the member it
    works for (`member`, the requesting user)."""

    purpose: SerialPurpose = "session"
    scope: str | None = None
    member: str | None = None

    @classmethod
    def of(cls, purpose: SerialPurpose, project_id: UUID | None, user_id: UUID | None) -> Claimant:
        """`user_id`'s claim in `project_id` (the API's ids); a missing one makes it nobody's."""
        return cls(
            purpose, str(project_id) if project_id else None, str(user_id) if user_id else None
        )

    def _same_member(self, holder: Claimant) -> bool:
        """Both are one named member working in one named project. A claim missing either is
        nobody's: two such claims (say, proposes from two projects) are strangers, and so are two
        members of one project."""
        return (
            self.scope is not None
            and self.member is not None
            and (self.scope, self.member) == (holder.scope, holder.member)
        )

    def listens_to(self, holder: Claimant) -> bool:
        """An interrogation listens on its own member's session in its project, and nothing else."""
        return (
            self.purpose == "interrogation"
            and holder.purpose == "session"
            and self._same_member(holder)
        )

    def refused(self, device_ref: str, holder: Claimant) -> DeviceBusyError:
        """Busy, with the holder named only to the member it works for, in its project."""
        return DeviceBusyError(device_ref, holder.purpose if self._same_member(holder) else None)


_SESSION: Final = Claimant()  # frozen: safe to share as the context variable's default
_CLAIMANT: ContextVar[Claimant] = ContextVar("serial_claimant", default=_SESSION)


@contextlib.contextmanager
def claiming(claimant: Claimant) -> Iterator[None]:
    """Serial opens inside this block, on this thread, claim their device for `claimant`; any
    other open is a session's. The claim rides a context variable, never the open parameters:
    a stored config can never name one, and no channel or proposal ever reports one."""
    token = _CLAIMANT.set(claimant)
    try:
        yield
    finally:
        _CLAIMANT.reset(token)


def current_claimant() -> Claimant:
    return _CLAIMANT.get()


class RawPort(Protocol):
    """The slice of pyserial the owner drives (a fake in tests)."""

    baudrate: int

    def read(self, size: int = 1, /) -> bytes: ...

    def readline(self, size: int | None = -1, /) -> bytes: ...

    def write(self, data: bytes, /) -> int | None: ...

    def reset_input_buffer(self) -> None: ...

    def close(self) -> None: ...


def _quiet_read() -> bytes:
    """What a paused port reads: nothing, after a wait taken outside the I/O lock, so its reader
    never spins and never delays the pause or the resume."""
    time.sleep(PAUSED_READ_S)
    return b""


class _GonePort:
    """What stands in for a paused port (`was`: it keeps that port's rate and path), and what the
    port becomes when it cannot be reopened: every read and write fails as an unplugged
    device's does, so its session closes it, frees the device and reconnects."""

    def __init__(self, was: RawPort | None = None) -> None:
        self.baudrate = was.baudrate if was is not None else 0
        self.port = getattr(was, "port", None)

    def read(self, size: int = 1, /) -> bytes:
        raise OSError(errno.ENODEV, "the port did not reopen after a pause")

    def readline(self, size: int | None = -1, /) -> bytes:
        return self.read()

    def write(self, data: bytes, /) -> int | None:
        self.read()
        return None

    def reset_input_buffer(self) -> None: ...

    def close(self) -> None: ...


class HeldPort:
    """The holder's open port. Every byte it reads is copied to each listener; closing it releases
    the device."""

    def __init__(
        self,
        raw: RawPort,
        claimant: Claimant,
        release: Callable[[HeldPort], None],
        reopen: Callable[[], RawPort] | None = None,
        node: Node | None = None,
    ) -> None:
        self.claimant = claimant
        #: The node HUPCL was cleared on (None: no tty under the port). A resume reopens that
        #: node or nothing: the path may by then lead to another board.
        self._node = node
        #: Who paused this port (`SerialOwner.pause`); None while its bytes flow.
        self.paused_by: Claimant | None = None
        self._raw = raw
        self._release = release
        self._reopen = reopen
        self._lock = threading.Lock()
        #: Held across every raw read and write, and across suspend and resume: the port is
        #: never closed or swapped under a read in flight. Taken before `_lock`, never after.
        self._io = threading.Lock()
        self._listeners: tuple[PortListener, ...] = ()
        self._closed = False

    @property
    def port(self) -> str | None:
        """The path the port was opened at (a line reader names its topic by it)."""
        path = getattr(self._raw, "port", None)
        return path if isinstance(path, str) else None

    @property
    def baudrate(self) -> int:
        return self._raw.baudrate

    @baudrate.setter
    def baudrate(self, baud: int) -> None:
        self._raw.baudrate = baud  # pyserial re-rates the open port in place: no DTR pulse

    def read(self, size: int = 1, /) -> bytes:
        with self._io:
            if self.paused_by is None:
                return self._copied(self._raw.read(size))
        return _quiet_read()

    def readline(self, size: int | None = -1, /) -> bytes:
        with self._io:
            if self.paused_by is None:
                return self._copied(self._raw.readline(size))
        return _quiet_read()

    def write(self, data: bytes, /) -> int | None:
        with self._io:
            if self.paused_by is None:
                return self._raw.write(data)
        raise OSError(errno.EBUSY, "the port is paused for an upload or a chip read")

    def reset_input_buffer(self) -> None:
        with self._io:
            if self.paused_by is None:
                self._raw.reset_input_buffer()

    def close(self) -> None:
        with self._lock:
            listeners, self._listeners, self._closed = self._listeners, (), True
            # Taken with the flag: a pause that got here first left a stand-in, a pause after it
            # closes nothing, and a resume in flight closes what it opens.
            raw = self._raw
        try:
            raw.close()
        finally:
            for listener in listeners:
                listener.end()
            self._release(self)

    def suspend(self) -> None:
        """Close the port for the pause the owner recorded in `paused_by`, and end the listeners.
        Waits for a read in flight; HUPCL is already cleared, so DTR stays asserted. The real
        port goes to exactly one closer, this or `close`, decided under `_lock`: two closers in
        one pyserial close can close a descriptor number another thread has just been given."""
        with self._io:
            with self._lock:
                raw = None if self._closed else self._raw
                if raw is not None:
                    self._raw = _GonePort(raw)
                listeners, self._listeners = self._listeners, ()
            if raw is not None:
                with contextlib.suppress(Exception):  # a port that will not close is gone anyway
                    raw.close()
        for listener in listeners:
            listener.end()

    def resume(self) -> Node | None:
        """Reopen the paused port and let its bytes flow again, naming the node HUPCL was
        cleared on. Never raises: a reopen that fails leaves a dead port (`_GonePort`), which
        the session closes like an unplugged one. A port closed meanwhile stays closed.

        The path is opened only while it still leads to the node the session held (a by-id
        alias of a bridge with no serial number follows whichever adapter was plugged in last),
        and a reopen that lands on another node all the same is closed: either leaves the dead
        port, so the session's reconnect re-resolves the binding."""
        with self._io:
            raw: RawPort = _GonePort()
            node = None
            try:
                if self._reopen is not None and not self._closed and self._leads_to_held_node():
                    raw = self._reopen()
                    node = _clear_hupcl(raw)
                    if not _same_node(self._node, node):  # repointed between the check and the open
                        stranger, raw, node = raw, _GonePort(), None  # dead even if the close fails
                        logger.warning("paused port reopened on another node: closed")
                        stranger.close()
            except Exception as exc:
                logger.warning("paused port did not reopen: %s", type(exc).__name__)
            with self._lock:
                closed = self._closed
                if not closed:
                    self._raw = raw
                    self._node = node or self._node
            if closed:
                with contextlib.suppress(Exception):
                    raw.close()
            self.paused_by = None
            return None if closed else node

    def _leads_to_held_node(self) -> bool:
        """Whether the paused port's path still leads to the node the session held, with nothing
        opened. Unknown (no node, or a port that names no path) passes: the reopen is compared."""
        path = self.port  # the stand-in keeps the paused port's path
        if self._node is None or path is None:
            return True
        try:
            status = os.stat(path)
        except OSError:
            logger.warning("paused port's path is gone: not reopened")
            return False
        if not _same_node(self._node, (status.st_rdev, status.st_ino, status.st_ctime_ns)):
            logger.warning("paused port's path leads to another node: not reopened")
            return False
        return True

    def listen(self, timeout_s: float) -> PortListener:
        listener = PortListener(self, timeout_s)
        with self._lock:
            if self._closed:
                listener.end()
            else:
                self._listeners = (*self._listeners, listener)
        return listener

    def unlisten(self, listener: PortListener) -> None:
        with self._lock:
            self._listeners = tuple(kept for kept in self._listeners if kept is not listener)

    def _copied(self, data: bytes) -> bytes:
        if data:
            for listener in self._listeners:  # a tuple swapped under the lock: reads need none
                listener.feed(data)
        return data


class PortListener:
    """A listen-only view of a session's port: a bounded copy of what the session reads. It never
    writes onto the session's bus and never re-rates its port."""

    def __init__(self, held: HeldPort, timeout_s: float) -> None:
        self._held = held
        self._timeout_s = timeout_s
        self._ready = threading.Condition()
        self._buffer = b""
        self._ended = False

    @property
    def baudrate(self) -> int:
        return self._held.baudrate

    @baudrate.setter
    def baudrate(self, baud: int) -> None:
        """Ignored: the session's rate stays, and reads back unchanged."""

    def feed(self, data: bytes) -> None:
        with self._ready:
            self._buffer = (self._buffer + data)[-LISTEN_BUFFER_BYTES:]
            self._ready.notify_all()

    def end(self) -> None:
        with self._ready:
            self._ended = True
            self._ready.notify_all()

    def read(self, size: int = 1, /) -> bytes:
        with self._ready:
            self._ready.wait_for(lambda: self._buffer or self._ended, self._timeout_s)
            data, self._buffer = self._buffer[:size], self._buffer[size:]
            return data

    def write(self, data: bytes, /) -> int | None:
        raise PermissionError("a listener never writes onto the session's port")

    def reset_input_buffer(self) -> None:
        with self._ready:
            self._buffer = b""

    def close(self) -> None:
        self._held.unlisten(self)


@dataclass(eq=False)
class _Reservation:
    """A claim whose port is still opening, or an upload whose own tool opens the port."""

    claimant: Claimant


class SerialOwner:
    """Device ref → its one holder, for the whole process. Ports open on worker threads; the lock
    is held only to look and to record, never across an open."""

    def __init__(
        self,
        *,
        plugged_s: Callable[[str], float | None] | None = None,
        names_local_programs: bool = True,
    ) -> None:
        #: False for ports on another machine (a robot computer's relay): this machine's
        #: processes say nothing about who holds them, so the busy error never names one.
        self._names_local_programs = names_local_programs
        self._lock = threading.Lock()
        self._holders: dict[str, HeldPort | _Reservation] = {}
        #: Device ref → the node the owner last cleared HUPCL on.
        # ponytail: one entry per device ever opened in this process; never pruned.
        self._quiet: dict[str, Node] = {}
        #: Node path → seconds since its USB device connected (None: not USB, or unreadable).
        self._plugged_s = plugged_s or _plugged_seconds

    def claim(
        self,
        device_ref: str,
        claimant: Claimant,
        open_port: Callable[[], RawPort],
        *,
        timeout_s: float = DEFAULT_LISTEN_TIMEOUT_S,
        path: str | None = None,
    ) -> HeldPort | PortListener:
        """The port `claimant` uses: a listener on its own member's session port for an
        interrogation (reads waiting at most `timeout_s`), else the device held (`hold`)."""
        with self._lock:
            held = self._holders.get(device_ref)
            if (
                isinstance(held, HeldPort)
                and held.paused_by is None  # a paused port refuses every claimant
                and claimant.listens_to(held.claimant)
            ):
                return held.listen(timeout_s)
        return self.hold(device_ref, claimant, open_port, path=path)

    def hold(
        self,
        device_ref: str,
        claimant: Claimant,
        open_port: Callable[[], RawPort],
        *,
        path: str | None = None,
    ) -> HeldPort:
        """Hold the device for `claimant`, opening its port: one holder per device. `path` is the
        tty, when known: another program holding it is then named in the busy error."""
        reservation = self._reserve(device_ref, claimant)
        try:
            raw = open_port()
        except BaseException as exc:
            self._release(device_ref, reservation)
            if isinstance(exc, OSError) and exc.errno in _BUSY_ERRNOS:
                program = holding_program(path) if path and self._names_local_programs else None
                raise DeviceBusyError(
                    device_ref, None, program, another_program=True
                ) from exc  # another program
            raise
        try:
            node = _clear_hupcl(raw)
            held = HeldPort(
                raw, claimant, lambda port: self._release(device_ref, port), open_port, node
            )
            with self._lock:
                self._holders[device_ref] = held
                if node is not None:
                    self._quiet[device_ref] = node
        except BaseException:
            # The port opened but the hold did not complete: nothing may stay held or open.
            with contextlib.suppress(Exception):
                raw.close()
            self._release(device_ref, reservation)
            raise
        return held

    def holder(self, device_ref: str) -> tuple[Claimant, bool] | None:
        """Who holds `device_ref` and whether it is paused; None when free. Read-only."""
        with self._lock:
            held = self._holders.get(device_ref)
            if held is None:
                return None
            if isinstance(held, HeldPort):
                return held.claimant, held.paused_by is not None
            return held.claimant, False

    def opening_restarts(self, device_ref: str, path: str) -> bool:
        """Whether claiming `device_ref`, whose node is at `path`, would open its port and so
        restart a running auto-reset board. Opens nothing (see the module docstring)."""
        with self._lock:
            held = device_ref in self._holders
            quiet = self._quiet.get(device_ref)
        if held:
            return False  # its member's session is listened to; anyone else's claim is busy
        try:
            status = os.stat(path)
        except OSError:
            return False  # not plugged in: the claim finds no port to open
        if (status.st_rdev, status.st_ino, status.st_ctime_ns) == quiet:
            return False  # the node the owner cleared HUPCL on: DTR is still asserted
        # A chmod renews the node's change time, so "just powered up" is judged by when its USB
        # device connected. In the quiet node above a chmod only costs a card: the cautious way.
        plugged = self._plugged_s(path)
        return plugged is None or plugged > FRESH_PLUG_S

    @contextlib.contextmanager
    def holding(self, device_ref: str, claimant: Claimant) -> Iterator[None]:
        """Hold the device with no port of ours — an upload, whose own tool opens the port."""
        reservation = self._reserve(device_ref, claimant)
        try:
            yield
        finally:
            with self._lock:
                self._quiet.pop(device_ref, None)  # the tool may have left DTR low
            self._release(device_ref, reservation)

    def pause(self, device_ref: str, claimant: Claimant) -> Callable[[], None]:
        """Give the device to `claimant`'s own tool (an upload or a chip read; the code fork
        opens the port) and return the resume. Opens nothing. A free device is reserved; the same
        member's unpaused session in the same project is suspended in place and resumed with no
        reconnect; anything else is busy. The resume is idempotent, never raises and may be
        called from any thread."""
        with self._lock:
            holder = self._holders.get(device_ref)
            if holder is None:
                self._holders[device_ref] = _Reservation(claimant)
            elif (
                isinstance(holder, HeldPort)
                and holder.paused_by is None
                and holder.claimant.purpose == "session"
                and claimant._same_member(holder.claimant)
            ):
                holder.paused_by = claimant  # from here its reads and writes leave the port alone
            else:
                raise claimant.refused(device_ref, _held_for(holder))
        session = holder if isinstance(holder, HeldPort) else None
        if session is not None:
            session.suspend()  # outside the lock: it waits for a read in flight
        once = threading.Lock()

        def resume() -> None:
            if not once.acquire(blocking=False):
                return
            node = session.resume() if session is not None else None
            with self._lock:
                current = self._holders.get(device_ref)
                if current is session and node is not None:
                    self._quiet[device_ref] = node
                else:
                    # The tool used the port and the owner did not reopen it (a free device, a
                    # closed session, a failed reopen): nothing vouches for DTR any more.
                    self._quiet.pop(device_ref, None)
                if isinstance(current, _Reservation) and current.claimant is claimant:
                    del self._holders[device_ref]  # nothing was held, or the session closed

        return resume

    def _reserve(self, device_ref: str, claimant: Claimant) -> _Reservation:
        with self._lock:
            holder = self._holders.get(device_ref)
            if holder is not None:
                raise claimant.refused(device_ref, _held_for(holder))
            reservation = self._holders[device_ref] = _Reservation(claimant)
            return reservation

    def _release(self, device_ref: str, holder: HeldPort | _Reservation) -> None:
        with self._lock:
            if self._holders.get(device_ref) is not holder:
                return
            pauser = holder.paused_by if isinstance(holder, HeldPort) else None
            if pauser is None:
                del self._holders[device_ref]
            else:  # a session closed while paused: the pause keeps the device until it resumes
                self._holders[device_ref] = _Reservation(pauser)


def _held_for(holder: HeldPort | _Reservation) -> Claimant:
    """Whose the device is right now: the pause's while a session's port is paused."""
    return getattr(holder, "paused_by", None) or holder.claimant


def _same_node(held: Node | None, found: Node | None) -> bool:
    """Whether `found` is the node a session held: device number and inode only, since a chmod
    renews the change time. No held node (no tty under the port) has nothing to compare; a held
    node and a reopened port that names none cannot be vouched for."""
    return held is None or (found is not None and held[:2] == found[:2])


def _plugged_seconds(path: str, sys_tty: Path = _SYS_TTY) -> float | None:
    """Seconds since the USB device behind the tty node at `path` connected, read from sysfs with
    nothing opened under /dev; None when the node is not a USB tty or its connect time cannot be
    read. `path` may be a by-id link: only the name of the tty it resolves to is used."""
    try:
        device = (sys_tty / os.path.basename(os.path.realpath(path)) / "device").resolve(
            strict=True
        )
        for holder in (device, *list(device.parents)[:_USB_PARENT_LEVELS]):
            raw = _regular_bytes(holder / "power" / "connected_duration")
            if raw is not None:
                milliseconds = int(raw) if len(raw) <= _DURATION_BYTES else -1
                return milliseconds / 1000 if milliseconds >= 0 else None
    except (OSError, ValueError):
        return None
    return None


def _regular_bytes(source: Path) -> bytes | None:
    """The first bytes of `source` (one more than a duration may have, so an oversized value
    shows), or None when it is missing or not a regular file. A link is never followed."""
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        return os.read(fd, _DURATION_BYTES + 1)
    finally:
        os.close(fd)


def _clear_hupcl(port: object) -> Node | None:
    """Keep DTR asserted across the port's last close (see the module docstring), and name the
    node that now holds it. A port with no tty under it (pyserial's `loop://`, a fake) has
    nothing to clear, and a node left unchanged is not named."""
    fileno = getattr(port, "fileno", None)
    if not callable(fileno):
        return None
    try:
        fd = fileno()
        attrs = termios.tcgetattr(fd)
        if attrs[2] & termios.HUPCL:
            attrs[2] &= ~termios.HUPCL
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
        status = os.fstat(fd)
    except (OSError, ValueError, termios.error) as exc:
        logger.debug("HUPCL left unchanged: %s", type(exc).__name__)
        return None
    return status.st_rdev, status.st_ino, status.st_ctime_ns


#: The process-wide owner every serial open in livebench claims through.
SERIAL_OWNER: Final = SerialOwner()
