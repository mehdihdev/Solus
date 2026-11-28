"""A robot computer reached over SSH, as one channel (SOLUSDEV-326 P6-T5; ADR-034 amendment).

`RemoteHost` runs the relay agent (`relay/relay.py`) through the pinned SSH runner and speaks
its protocol: a hello line `SOLUS-RELAY/1 <nonce> <json>` after at most 64 KiB of login-shell
noise, then one JSON request line, one reply line, strictly in order. One lock covers the
process, the pipes and the pipelined acks. Every request has a deadline and every line a cap.
ANY desync (bad JSON, a wrong id, an oversize line, EOF, a deadline) kills the relay's whole
process group and turns every port handle into a dead port, as `serial_owner._GonePort` does:
reads and writes raise OSError(EIO), as pyserial does on a vanished port (a b"" would be a
timeout tick to a reader, which would spin on it forever). The next call respawns the relay.

The relay is the robot's code, so its replies are untrusted: `_clean` checks each op's reply
shape and size inside `_request`, and any failure is a desync (the relay is killed). Robot text
is bounded and never put into an exception message.

`RemotePort` is a `serial_owner.RawPort` WITHOUT `fileno` (a fileno would make `_clear_hupcl`
run termios on a laptop fd); the relay cleared HUPCL on the real node when it opened it. Drivers
and interrogators run on the laptop over it, through this host's own `Registries`.

ssh's stderr never leaves this module and `deploy/ssh.py`: outcomes are codes, `RemoteHostError`
(exported as `livebench.remote.HostError`) carries one fixed Solus sentence each, and the logs
name the brain id only.
"""

from __future__ import annotations

import base64
import collections
import contextlib
import errno
import json
import logging
import os
import re
import secrets
import select
import signal
import statistics
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

from livebench import local
from livebench.deploy.host_keys import HostError as SshError
from livebench.deploy.ssh import MAX_STDERR, HostTarget, SshRunner, _drain, classify
from livebench.hardware.channel import TransportRegistry
from livebench.hardware.detection import enumerate_devices
from livebench.hardware.registries import Registries, default_registries
from livebench.hardware.serial_owner import FRESH_PLUG_S, SerialOwner
from livebench.hardware.serial_owner import current_claimant as _claimant
from livebench.hardware.usb_serial import register_usb_serial
from livebench.recognition.passive import PortIdentity, identify_port
from livebench.remote.build import build_agent
from livebench.remote.errors import _SENTENCES, RemoteHostError, ssh_error
from livebench.remote.errors import relay_refusal as _relay_refusal
from livebench.remote.relay.relay import MAX_IO, MAX_LINE, MAX_WAIT, PROTO, READ_MAX
from livebench.remote.replies import FIND_MAX, _now_ns
from livebench.remote.replies import clean as _clean

# the names importers use: the host module keeps exporting what it exported before the split
__all__ = ["_SENTENCES", "RemoteHost", "RemoteHostError", "RemotePort", "ssh_error"]

log = logging.getLogger(__name__)

PREAMBLE_MAX: Final = 64 * 1024  # login-shell noise tolerated before the hello
LINE_MAX: Final = MAX_LINE + 4096  # a reply line (base64 of READ_MAX bytes) must fit
HANDSHAKE_S: Final = 20.0
REQUEST_S: Final = 10.0  # a quick request's whole deadline; a read adds its own wait
SLOW_S: Final = 30.0  # file reads and writes, the code scan
INSTALL_S: Final = 60.0
PINGS: Final = 8
LATE_S: Final = 0.5  # a write the relay reads later than this after it was sent is dropped (P12)
PIPELINE_MAX: Final = 64  # unacknowledged pipelined requests before one is waited for
FIND_DEPTH = 3
_PYTHON: Final = ["/usr/bin/python3", "-I", "-S"]
_EXIT_HASH, _EXIT_ROOT = 3, 5  # relay.py's EXIT_HASH, EXIT_ROOT

#: The longest any call waits for the host's lock behind another call. Past it the call is a
#: `timeout` and sent nothing, so a caller's own timeout never cuts a call that is still queued.
LOCK_WAIT_S: Final = 5.0
HANDOVER_S: Final = 0.01  # a slice loop sleeps this when another request waits for the lock
SLICE_S: Final = 0.25  # one remote read's longest wait: a longer read is looped, so the lock frees
_CODE: Final = re.compile(r"[a-z0-9_]{1,32}")


class _RefusedError(Exception):
    """The relay answered {ok: false}: the request failed, the link is fine."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _DeadPortError(Exception):
    """The relay this handle belonged to is gone."""


def _nonce() -> str:
    return secrets.token_hex(16)


def _encode_data(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _ready(fd: int, event: int, left: float) -> bool:
    """Is `fd` ready, within `left` seconds? poll(), not select(): select raises for fds >= 1024."""
    poller = select.poll()
    poller.register(fd, event)
    return bool(poller.poll(left * 1000))


class RemotePort:
    """One serial port on the robot computer, opened by the relay. Valid for one relay session:
    when the session ends every call degrades as an unplugged port does."""

    def __init__(
        self, host: RemoteHost, gen: int, handle: int, path: str, baud: int, timeout: float | None
    ) -> None:
        self._host, self._gen, self._handle = host, gen, handle
        self._baud, self._timeout = baud, timeout
        self.late_s = LATE_S if _claimant().purpose in ("session", "bus_operation") else None
        self._closed = False
        self.port = path  # HeldPort names a line reader's topic by it

    def _call(self, op: str, timeout: float, **args: Any) -> dict[str, Any]:
        return self._host._port_call(self._gen, op, timeout, h=self._handle, **args)

    def _wait(self) -> float:
        return MAX_WAIT if self._timeout is None else min(max(self._timeout, 0.0), MAX_WAIT)

    def _gather(self, op: str, limit: int, key: str) -> bytes:
        """What the robot sent within this port's timeout, asked for in SLICE_S round trips so
        the host's one lock is free between them (a queued request is handed the lock between
        slices, so it waits one slice; a port call itself gives up after LOCK_WAIT_S behind a long
        file call and the port reads as gone)."""
        end = time.monotonic() + self._wait()
        out: bytes = b""
        try:
            while True:
                wait = max(0.0, min(SLICE_S, end - time.monotonic()))
                args = {key: limit - len(out), "t": wait, "h": self._handle}
                out += self._host._port_call(self._gen, op, wait + REQUEST_S, **args)["data"]
                if len(out) >= limit or out.endswith(b"\n") and op == "readline":
                    return out
                if time.monotonic() >= end:
                    return out
                if self._host._waiting:  # a Lock is not fair: let the queued request take it
                    time.sleep(HANDOVER_S)
        except (_DeadPortError, RemoteHostError):
            raise OSError(errno.EIO, "the remote port is gone") from None

    @property
    def baudrate(self) -> int:
        return self._baud

    @baudrate.setter
    def baudrate(self, baud: int) -> None:
        try:
            self._call("baud", REQUEST_S, rate=baud)
        except (_DeadPortError, RemoteHostError):
            raise OSError(errno.EIO, "the remote port is gone") from None
        self._baud = baud

    def read(self, size: int = 1, /) -> bytes:
        # ponytail: one round trip answers at most MAX_IO bytes; a caller asking for more gets
        # the first MAX_IO (every driver reads 4 KiB or less).
        return self._gather("read", min(size, MAX_IO), "n") if size > 0 else b""

    def readline(self, size: int | None = -1, /) -> bytes:
        return self._gather(
            "readline", MAX_IO if size is None or size < 1 else min(size, MAX_IO), "max"
        )

    def write(self, data: bytes, /) -> int | None:
        """Sent without waiting for its ack; a failure surfaces at the next blocking call."""
        try:
            for start in range(0, len(data), MAX_IO):
                chunk = data[start : start + MAX_IO]
                args = {"h": self._handle, "data": _encode_data(chunk)}
                robot_ns = time.monotonic_ns() + self._host._mono_offset_ns  # the robot's clock now
                late = {} if self.late_s is None else {"until": robot_ns + int(self.late_s * 1e9)}
                self._host._pipeline(self._gen, "write", **args, **late)
        except (_DeadPortError, RemoteHostError):
            raise OSError(errno.EIO, "the remote port is gone") from None
        return len(data)

    def flush(self) -> None:
        try:
            self._host._pipeline(self._gen, "flush", h=self._handle)
        except (_DeadPortError, RemoteHostError):
            raise OSError(errno.EIO, "the remote port is gone") from None

    def reset_input_buffer(self) -> None:
        """Drop what the relay and the kernel hold: a zero-wait read whose reply is discarded
        (the relay has no flush-input op); pipelined, so it costs no round trip."""
        try:
            self._host._pipeline(self._gen, "read", h=self._handle, n=MAX_IO, t=0)
        except (_DeadPortError, RemoteHostError):
            pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._call("close", REQUEST_S)
        except RemoteHostError as exc:
            if exc.outcome == "timeout":  # never sent: the relay still holds the node
                with self._host._closing_lock:  # the drain swaps the list under it too
                    self._host._owed.append((self._gen, self._handle))
        except (_DeadPortError, OSError):
            pass  # a gone port has nothing to close


class RemoteHost:
    """One robot computer's relay channel. Thread-safe: one lock, one request in flight."""

    def __init__(
        self,
        target: HostTarget,
        fingerprint: str,
        *,
        home: Path | None = None,
        runner: SshRunner | None = None,
    ) -> None:
        self.target, self.fingerprint = target, fingerprint
        self._runner = runner or SshRunner(home=home or Path.home())
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._buf = bytearray()
        self._err = bytearray()
        self._err_thread: threading.Thread | None = None
        self._eof = False
        self._gen = 0
        self._next_id = 0
        self._pending: collections.deque[tuple[int, int]] = collections.deque()  # (id, handle)
        self._failed: set[int] = set()  # handles whose pipelined request failed, each told once
        self._counted: dict[int, int] = {}  # a pipelined read's id -> its handle (an input reset)
        self._discards: collections.Counter[tuple[int, int]] = collections.Counter()  # (gen, h)
        self._opened: dict[str, tuple[int, int]] = {}  # port path -> its (gen, handle) last open
        self._retired = False  # host() replaced this object: it starts no more relays
        self._closing = 0  # closes in progress: no request starts or continues while > 0
        self._closing_lock = threading.Lock()
        self._owed: list[tuple[int, int]] = []  # (gen, handle) closes the lock wait cut off
        self._waiting = 0  # requests queued for the lock (read to hand it over between slices)
        self._hello: dict[str, Any] = {}
        self._quiet: dict[str, Any] = {}  # port path -> the node the relay cleared HUPCL on
        self.owner = SerialOwner(names_local_programs=False)  # its ports are the robot's, not ours
        shared = default_registries()
        transports = TransportRegistry()
        register_usb_serial(transports, opener=self._open, resolver=self._resolve, owner=self.owner)
        self.registries = Registries(
            transports, shared.drivers, shared.interrogators, shared.repo_parsers
        )

    # ---- the process

    def retire(self) -> None:
        """The facade replaced this host: end its relay and refuse any further call."""
        self._retired = True
        self.close()

    def _ensure(self) -> None:
        if self._retired:
            raise RemoteHostError("refused")
        if self._proc is not None and self._proc.poll() is not None:
            self._kill()  # the relay ended (idle exit, a crash): start another
        if self._proc is None:
            self._spawn()

    def _spawn(self) -> None:
        agent = build_agent()
        nonce = _nonce()
        words = [*_PYTHON, "-B", f"~/.solus/agent/{agent.sha256}.pyz", nonce]
        try:
            proc = self._runner.spawn(self.target, words, expected_fingerprint=self.fingerprint)
        except SshError as exc:
            raise ssh_error(exc.code) from None
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        os.set_blocking(proc.stdin.fileno(), False)
        self._proc, self._buf, self._err, self._eof = proc, bytearray(), bytearray(), False
        self._err_thread = threading.Thread(
            target=_drain, args=(proc.stderr, MAX_STDERR, self._err), daemon=True
        )
        self._err_thread.start()
        self._gen += 1
        self._pending.clear()
        self._failed, self._quiet = set(), {}
        self._opened, self._discards = {}, collections.Counter()  # the stray counts are per relay
        try:
            self._hello = self._read_hello(nonce, agent.sha256)
            self._mono_offset_ns: int = self._hello["mono_ns"] - time.monotonic_ns()  # robot - us
        except Exception as exc:  # anything else (a ValueError, say) must not leave the ssh up
            outcome = exc.outcome if isinstance(exc, RemoteHostError) else "protocol"
            outcome = self._exit_outcome() if self._eof else outcome
            self._kill()
            log.info("relay handshake failed: %s brain=%s", outcome, self.target.brain_id)
            raise RemoteHostError(outcome) from None

    def _kill(self) -> None:
        """End the relay's whole process group; every handle of this session is dead after."""
        proc = self._proc
        self._proc = None
        self._gen += 1
        self._pending.clear()
        self._failed, self._quiet, self._counted = set(), {}, {}
        self._opened, self._discards = {}, collections.Counter()
        with self._closing_lock:
            self._owed.clear()  # the session they belonged to is over
        if proc is None:
            return
        if proc.poll() is None:  # a reaped leader's pid may be someone else's group by now
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
        proc.wait()

    def _exit_outcome(self) -> str:
        """Why the relay ended before its hello, from ssh's exit and stderr (which stay here)."""
        proc = self._proc
        assert proc is not None
        try:
            code = proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            return "protocol"
        if self._err_thread is not None:
            self._err_thread.join(1)
        text = bytes(self._err).decode(errors="replace")
        if code == 255:
            verdict = classify(255, text, user=self.target.user, host=self.target.host)
            return ssh_error(verdict or "ssh_failed").outcome
        if code == 2 and "can't open file" in text:  # python3 -B <the missing .pyz>
            return "agent_missing"
        return {_EXIT_HASH: "agent_mismatch", _EXIT_ROOT: "refused"}.get(code, "protocol")

    # ---- the wire

    def _line(self, deadline: float, limit: int = LINE_MAX) -> bytes:
        assert self._proc is not None and self._proc.stdout is not None
        fd = self._proc.stdout.fileno()
        while True:
            end = self._buf.find(b"\n")
            if end >= 0:
                if end > limit:
                    raise RemoteHostError("protocol")
                line = bytes(self._buf[:end])
                del self._buf[: end + 1]
                return line
            if len(self._buf) > limit:
                raise RemoteHostError("protocol")
            left = deadline - time.monotonic()
            if left <= 0:
                raise RemoteHostError("timeout")
            if not _ready(fd, select.POLLIN, left):
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                self._eof = True
                raise RemoteHostError("protocol")
            self._buf += chunk

    def _send(self, data: bytes, deadline: float) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        fd = self._proc.stdin.fileno()
        view = memoryview(data)
        while view:
            left = deadline - time.monotonic()
            if left <= 0:
                raise RemoteHostError("timeout")
            if not _ready(fd, select.POLLOUT, left):
                continue
            try:
                view = view[os.write(fd, view[:65536]) :]
            except BlockingIOError:
                continue
            except OSError:
                raise RemoteHostError("protocol") from None

    def _read_hello(self, nonce: str, sha: str) -> dict[str, Any]:
        deadline = time.monotonic() + HANDSHAKE_S
        prefix = f"{PROTO} {nonce} ".encode()
        skipped = 0
        while not (line := self._line(deadline, PREAMBLE_MAX - skipped)).startswith(prefix):
            skipped += len(line) + 1
            if skipped > PREAMBLE_MAX:
                raise RemoteHostError("protocol")
        try:
            info = json.loads(line[len(prefix) :])
        except (ValueError, RecursionError):
            raise RemoteHostError("protocol") from None
        py = info.get("py") if isinstance(info, dict) else None
        valid = (
            isinstance(info, dict)
            and info.get("v") == 1
            and isinstance(info.get("sha"), str)
            and isinstance(py, list)
            and len(py) == 3
            and all(type(n) is int and 0 <= n <= 999 for n in py)
            and all(type(info.get(k)) is int for k in ("time_ns", "mono_ns"))
        )
        if not valid:
            raise RemoteHostError("protocol")
        if info["sha"] != sha:
            raise RemoteHostError("agent_mismatch")
        return info  # type: ignore[no-any-return]

    def _send_request(self, op: str, args: dict[str, Any], deadline: float) -> int:
        self._next_id += 1
        body = {"id": self._next_id, "op": op, **args}
        self._send(json.dumps(body, separators=(",", ":")).encode("ascii") + b"\n", deadline)
        return self._next_id

    def _reply(self, rid: int, deadline: float) -> dict[str, Any]:
        try:
            reply = json.loads(self._line(deadline))
        except (ValueError, RecursionError):
            raise RemoteHostError("protocol") from None
        if not isinstance(reply, dict) or type(reply.get("id")) is not int or reply["id"] != rid:
            raise RemoteHostError("protocol")
        error = reply.get("error")
        if type(reply.get("ok")) is not bool or (
            not reply["ok"] and not (isinstance(error, str) and _CODE.fullmatch(error))
        ):
            raise RemoteHostError("protocol")
        if (handle := self._counted.pop(rid, None)) is not None and reply["ok"]:
            self._discards[(self._gen, handle)] += len(_clean("read", reply, {"n": MAX_IO})["data"])
        return reply

    def _reap(self, deadline: float) -> None:
        """Read the acks of the pipelined requests, in order; the first failure is kept."""
        while self._pending:
            rid, handle = self._pending.popleft()
            if not self._reply(rid, deadline)["ok"]:
                self._failed.add(handle)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """The per-host lock for a REQUEST, waited for at most LOCK_WAIT_S (the existing `timeout`
        outcome). A host being closed or retired refuses, before and after the wait; teardown
        (`close`) takes `self._lock` itself and never gives up."""
        if self._closing or self._retired:
            raise RemoteHostError("refused")
        self._waiting += 1  # ponytail: a racy count is enough, it only gates a 10 ms sleep
        try:
            got = self._lock.acquire(timeout=LOCK_WAIT_S)
        finally:
            self._waiting -= 1
        if not got:
            raise RemoteHostError("timeout")
        try:
            if self._closing or self._retired:
                raise RemoteHostError("refused")
            yield
        finally:
            self._lock.release()

    def _desync(self, exc: Exception) -> RemoteHostError:
        """Any failure of the wire or of a reply's shape ends the relay (lock held)."""
        outcome = exc.outcome if isinstance(exc, RemoteHostError) else "protocol"
        log.info("relay desync: %s brain=%s", outcome, self.target.brain_id)
        self._kill()
        return exc if isinstance(exc, RemoteHostError) else RemoteHostError("protocol")

    def _request(self, op: str, timeout: float, **args: Any) -> dict[str, Any]:
        """One request and its reply (lock held, relay up). A desync kills the relay."""
        with self._closing_lock:
            owed, self._owed = self._owed, []  # closes a port's lock wait cut off go first
        for gen, handle in owed:
            if gen == self._gen:
                with contextlib.suppress(_RefusedError):
                    self._request("close", REQUEST_S, h=handle)
        deadline = time.monotonic() + timeout
        try:
            rid = self._send_request(op, args, deadline)
            self._reap(deadline)
            reply = self._reply(rid, deadline)
            if reply["ok"]:
                reply = _clean(op, reply, args)
        except Exception as exc:
            raise self._desync(exc) from None
        if not reply["ok"]:
            raise _RefusedError(reply["error"])
        return reply

    def _call(self, op: str, timeout: float | None = None, **args: Any) -> dict[str, Any]:
        """A request from a host-level method: connects first, failures are RemoteHostError."""
        with self._locked():
            self._ensure()
            try:
                return self._request(op, REQUEST_S if timeout is None else timeout, **args)
            except _RefusedError as refused:
                raise _relay_refusal(refused.code) from None

    def _alive(self, gen: int) -> None:
        if gen != self._gen or self._proc is None:
            raise _DeadPortError
        if self._proc.poll() is not None:
            self._kill()
            raise _DeadPortError

    def _port_call(self, gen: int, op: str, timeout: float, **args: Any) -> dict[str, Any]:
        with self._locked():
            self._alive(gen)
            try:
                reply = self._request(op, timeout, **args)
            except _RefusedError:
                raise OSError(errno.EIO, f"the relay refused {op}") from None
            failed = args.get("h") in self._failed
            self._failed.discard(args.get("h", -1))  # only this port's own failure is told here
        if failed:
            raise OSError(errno.EIO, "a pipelined request of this port failed")
        return reply

    def _pipeline(self, gen: int, op: str, **args: Any) -> None:
        """Send without waiting; the next blocking call reads the ack and raises a failure."""
        with self._locked():
            self._alive(gen)
            deadline = time.monotonic() + REQUEST_S
            try:
                if len(self._pending) >= PIPELINE_MAX:
                    self._reap(deadline)
                self._pending.append((self._send_request(op, args, deadline), args["h"]))
                self._counted.update({self._next_id: args["h"]} if op == "read" else {})  # a reset
            except Exception as exc:
                raise self._desync(exc) from None

    # ---- the serial transport

    def _open(
        self,
        path: str,
        baud: int,
        *,
        timeout: float | None = None,
        write_timeout: float | None = None,
        exclusive: bool = True,
    ) -> RemotePort:
        """pyserial.Serial's seat in `register_usb_serial`: the relay opens the node (raw, HUPCL
        cleared, flock held) and a busy node is EBUSY, which the serial owner turns into
        DeviceBusyError."""
        with self._locked():
            self._ensure()
            gen = self._gen
            try:
                opened = self._request("open", REQUEST_S, path=path)
            except _RefusedError as refused:
                code = {"busy": errno.EBUSY, "ebusy": errno.EBUSY, "not_listed": errno.ENOENT}.get(
                    refused.code
                )
                raise OSError(code or errno.EIO, "the relay refused open") from None
            handle = opened.get("h")
            if type(handle) is not int:
                raise self._desync(RemoteHostError("protocol")) from None
            self._quiet[path] = opened.get("node")
            try:
                self._request("baud", REQUEST_S, h=handle, rate=baud)
            except _RefusedError:
                with contextlib.suppress(_RefusedError):
                    self._request("close", REQUEST_S, h=handle)
                raise OSError(errno.EIO, "the relay refused the rate") from None
            self._discards[(gen, handle)], self._opened[path] = 0, (gen, handle)
            return RemotePort(self, gen, handle, path, baud, timeout)

    def _ports(self) -> list[dict[str, Any]]:
        ports: list[dict[str, Any]] = self._call("list")["ports"]
        return ports

    def _identities(self, ports: list[dict[str, Any]]) -> list[PortIdentity]:
        qualifier = self.target.brain_id[:8]  # the first 8 hex of the brain id
        found: list[PortIdentity] = []
        for p in ports:
            location = p.get("location")
            found.append(
                identify_port(
                    device=p["path"],
                    vid=int(p["vid"], 16),
                    pid=int(p["pid"], 16),
                    serial=p.get("serial"),
                    location=f"{qualifier}.{location}" if location else None,
                )
            )
        return found

    def _devices(self, ports: list[dict[str, Any]]) -> list[local.LocalDevice]:
        # by_id={}: the relay opens only the node path it listed, never an alias
        return local.list_devices(identities=self._identities(ports), by_id={})

    def list_devices(self) -> list[local.LocalDevice]:
        return self._devices(self._ports())

    def _resolve(self, serial_number: str | None, **kwargs: Any) -> str:
        identities = self._identities(self._ports())
        return local.resolve_serial_device(serial_number, identities=identities, by_id={}, **kwargs)

    def detect_devices(self) -> list[dict[str, Any]]:
        return local.detect_devices(list_devices=self.list_devices)

    def propose_device(self, device_ref: str, **options: Any) -> dict[str, Any] | None:
        return local.propose_device(
            device_ref, list_devices=self.list_devices, registries=self.registries, **options
        )

    def listen_restarts(self, device_ref: str) -> bool:
        """Would listening open the port and restart a running board? From relay data only (no
        stat, no owner): the node the relay cleared HUPCL on this session, or a board connected
        under FRESH_PLUG_S ago, keeps DTR; anything else may restart."""
        ports = self._ports()
        devices = enumerate_devices(list_devices=lambda: self._devices(ports))
        device = next((d for d in devices if d.device_ref == device_ref), None)
        row = next((p for p in ports if device and p.get("path") == device.last_seen_path), None)
        if row is None:
            return False
        with self._locked():
            quiet = self._quiet.get(row["path"])
        if quiet is not None and row.get("node") == quiet:
            return False
        connected = row.get("connected_ms")
        return not (connected and connected[0] / 1000 < FRESH_PLUG_S)

    # ---- the channel's own facts

    def handshake(self) -> dict[str, Any]:
        with self._locked():
            self._ensure()
            return {"sha256": self._hello["sha"], "python": ".".join(map(str, self._hello["py"]))}

    def _ping(self) -> dict[str, Any]:
        return self._call("ping")

    def clock(self) -> dict[str, float]:
        """The robot's clock against this laptop's: offset = robot time minus the midpoint of the
        min-round-trip sample, jitter = the population stdev of the offsets, both in ms."""
        samples: list[tuple[int, float]] = []
        for _ in range(PINGS):
            start = _now_ns()
            robot = self._ping()["time_ns"]
            end = _now_ns()
            samples.append((end - start, robot - (start + end) / 2))
        best = min(samples, key=lambda s: s[0])
        return {
            "offset_ms": round(best[1] / 1e6, 3),
            "jitter_ms": round(statistics.pstdev(o for _, o in samples) / 1e6, 3),
        }

    def mono_clock(self) -> dict[str, float]:
        """PINGS round trips in ms; the largest robot-minus-end is kept: the relay read its clock
        before `end`, so the offset (robot monotonic minus ours) may only err early (P12)."""
        samples: list[tuple[int, int]] = []
        for _ in range(PINGS):
            start, robot, end = time.monotonic_ns(), self._ping()["mono_ns"], time.monotonic_ns()
            samples.append((end - start, robot - end))
        self._mono_offset_ns = max(offset for _, offset in samples)
        trips = [trip for trip, _ in samples]
        return {"slowest_ms": round(max(trips) / 1e6, 1), "best_ms": round(min(trips) / 1e6, 1)}

    def discarded(self, path: str) -> int:
        """The bytes input resets dropped on the port this relay last opened at `path` (0 for
        another relay's port); the ask clears them."""
        with self._lock:
            return self._discards.pop(self._opened.get(path, (-1, -1)), 0)

    def settle(self) -> None:
        """Read every pipelined reply now, so each input reset's count is in before a change."""
        with self._locked():
            try:
                self._reap(time.monotonic() + REQUEST_S)
            except Exception as exc:
                raise self._desync(exc) from None

    def install_agent(self) -> dict[str, Any]:
        agent = build_agent()
        with self._locked():
            self._kill()  # the new session starts on the file just installed
        try:
            code, _ = self._runner.run(
                self.target,
                [*_PYTHON, "-"],
                expected_fingerprint=self.fingerprint,
                stdin=agent.installer_stdin,
                timeout=INSTALL_S,
            )
        except SshError as exc:
            raise ssh_error(exc.code) from None
        if code != 0:
            raise RemoteHostError("refused")
        return {**self.handshake(), "clock": self.clock()}

    # ---- files and code

    def stat_dir(self, path: str) -> dict[str, Any]:
        """{realpath, holds_home}: holds_home is True when the folder's real path is the login's
        real home folder or contains it (the relay knows its own home; path patterns do not)."""
        reply = self._call("fs_stat", path=path)
        if not reply.get("dir"):
            raise RemoteHostError("not_found")
        return {"realpath": reply["realpath"], "holds_home": reply["holds_home"]}

    def read_file(self, root: str, rel: str, *, max_bytes: int) -> dict[str, Any]:
        reply = self._call("fs_read", SLOW_S, root=root, rel=rel, max=max_bytes)
        return {"data": reply["data"], "sha256": reply["sha256"], "size": len(reply["data"])}

    def write_file(self, root: str, rel: str, data: bytes, *, expect_sha256: str) -> dict[str, str]:
        if len(data) > READ_MAX:  # its request line would pass the relay's cap
            raise RemoteHostError("refused")
        reply = self._call(
            "fs_write",
            SLOW_S,
            root=root,
            rel=rel,
            data=_encode_data(data),
            expect_sha256=expect_sha256,
        )
        return {"sha256": reply["sha256"], "backup": reply["backup"]}

    def find_code(self, roots: list[str]) -> list[dict[str, Any]]:
        reply = self._call("find_code", SLOW_S, roots=roots, depth=FIND_DEPTH, max=FIND_MAX)
        found: list[dict[str, Any]] = reply["found"]
        return found

    def close(self) -> None:
        """End the relay and refuse requests meanwhile. Never gives up: the process group is
        killed first without the lock (so the request holding it gets EOF and ends), then the
        session is reaped under the lock."""
        with self._closing_lock:
            self._closing += 1
        try:
            proc = self._proc
            if proc is not None and proc.poll() is None:
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, signal.SIGKILL)
            with self._lock:
                self._kill()
        finally:
            with self._closing_lock:
                self._closing -= 1
