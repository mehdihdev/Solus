"""Launching, installing and probing Live Bench's streamer on a robot computer (P10-07; 1.5).

Only through onboarding's pinned `SshRunner` and its constant forms: the launch is `/bin/sh -s`
and ONE line from a fixed template (`launch_line`: a validated digest, a `secrets` nonce, the
mode); the installer and the probe are stdin scripts on `/usr/bin/python3 -I -S -`. Nothing is
written after the launch line until the hello was read (sh reads ahead on stdin). ssh's stderr is
drained (64 KiB kept, to classify an exit) and never logged; failures are one word or onboarding's
`RemoteHostError`. Every function blocks: the API calls them through `asyncio.to_thread`."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import secrets
import select
import signal
import subprocess
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any, Final, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from livebench.deploy.host_keys import HostError as SshError
from livebench.deploy.ssh import MAX_STDERR, HostTarget, SshRunner, classify
from livebench.remote.errors import RemoteHostError, ssh_error
from livebench.stream.build import StreamerBuild, build_streamer, probe_stdin
from livebench.stream.robot import wire as robot_wire
from livebench.stream.robot.probe import EXIT_PYTHON_OLD

log = logging.getLogger(__name__)

STREAM_SHELL: Final = ("/bin/sh", "-s")  # the start (K6's first constant shell)
STREAM_PYTHON: Final = ("/usr/bin/python3", "-I", "-S", "-")  # the installer and the probe
LINK_PROTO: Final = "SOLUS-STREAM/1"
PREAMBLE_MAX: Final = 64 * 1024  # login-shell noise tolerated before the hello
HELLO_MAX: Final = 64 * 1024  # the hello line itself
HELLO_S, INSTALL_S, PROBE_RUN_S, END_S, EXIT_WAIT_S = 20.0, 60.0, 30.0, 3.0, 3.0
PROBE_OUT_MAX: Final = 64 * 1024
_SP_SHA: Final = re.compile(r"[0-9a-f]{64}\Z")
_SP_NONCE: Final = re.compile(r"[0-9a-f]{32}\Z")
_SP_MODES: Final = ("link", "pull")
_SP_EXITS: Final = {3: "streamer_mismatch", 5: "refused"}  # entry.py's digest and root exits
_SP_INSTALL_EXITS: Final = {10: "refused", 11: "streamer_mismatch", 12: "install_failed"}
_SP_BYE: Final = robot_wire.wire_record(robot_wire.KIND_JSON, b'{"op":"bye"}')
_SP_CAM: Final = r"^/dev/video[0-9]{1,2}$"
_SP_CAN: Final = r"^(can|vcan|slcan)[0-9]{1,3}$"


class StreamerStartError(Exception):
    """Why a streamer did not start or answer, as one word: never ssh's text, a path or a user."""

    def __init__(self, outcome: str) -> None:
        super().__init__(outcome)
        self.outcome = outcome


class StreamRunner(Protocol):
    """The slice of onboarding's `SshRunner` used here (a fake in tests)."""

    def spawn(
        self, target: HostTarget, remote_words: Sequence[str], *, expected_fingerprint: str
    ) -> Any: ...

    def run(
        self, target: HostTarget, remote_words: Sequence[str], *, expected_fingerprint: str,
        stdin: bytes | None = None, timeout: float = 60.0,
    ) -> tuple[int, bytes]: ...  # fmt: skip


class _SpEncoders(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    h264: Literal["hardware", "x264"] | None
    vp8: bool
    jpeg: bool


class ProbedFacts(BaseModel):
    """What the probe answers (the hello's facts), checked before anything uses them."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    v: Literal[1]
    py: list[Annotated[int, Field(ge=0, le=999)]] = Field(min_length=3, max_length=3)
    cipher: Literal["chacha20poly1305", "none"]
    distros: list[Literal["humble", "iron", "jazzy", "kilted", "rolling"]] = Field(max_length=5)
    encoders: _SpEncoders
    cams: list[Annotated[str, Field(pattern=_SP_CAM)]] = Field(max_length=16)
    can: list[Annotated[str, Field(pattern=_SP_CAN)]] = Field(max_length=8)
    disk_free: int = Field(ge=0)


def launch_line(sha: str, nonce: str, mode: str) -> bytes:
    """The one line `/bin/sh -s` reads: a fixed template with three validated substitutions."""
    if not (_SP_SHA.match(sha) and _SP_NONCE.match(nonce) and mode in _SP_MODES):
        raise ValueError("the streamer's digest, nonce or mode is off its grammar")
    path = f'"$HOME/.solus/stream/{sha}.pyz"'
    return f"exec /usr/bin/python3 -I -S -B {path} {nonce} {mode}\n".encode("ascii")


def _sp_target(target: Mapping[str, Any]) -> HostTarget:
    try:  # HostTarget checks each field's grammar
        return HostTarget(*(target[key] for key in ("brain_id", "host", "user", "port")))
    except (KeyError, TypeError, ValueError):
        raise RemoteHostError("refused") from None


def _sp_runner(runner: StreamRunner | None, home: Path | None) -> StreamRunner:
    return runner if runner is not None else SshRunner(home=home or Path.home())


def _sp_drain(stream: Any, into: bytearray) -> None:
    """Read ssh's stderr to its end; keep at most `MAX_STDERR` bytes (the rest is dropped)."""
    read = stream.read1 if hasattr(stream, "read1") else stream.read
    with contextlib.suppress(OSError, ValueError):
        while chunk := read(65536):
            into += chunk[: max(0, MAX_STDERR - len(into))]
        stream.close()  # ssh's stderr ended: its descriptor is not left open


def _sp_hello(body: bytes, sha: str, mode: str) -> dict[str, Any]:
    try:
        hello = json.loads(body)
    except (ValueError, RecursionError):
        raise StreamerStartError("protocol") from None
    if not isinstance(hello, dict) or hello.get("v") != 1:
        raise StreamerStartError("protocol")
    if hello.get("sha") != sha:
        raise StreamerStartError("streamer_mismatch")
    if hello.get("mode") != mode:
        raise StreamerStartError("protocol")
    return hello


class StreamerProcess:
    """One launched streamer: its ssh process (the caller owns it), the nonce and digest it was
    started with, and ssh's stderr drained. `read_hello` is the blocking hand-off; the API's
    link reads the hello itself from `proc.stdout` and writes only after it."""

    def __init__(self, proc: Any, target: HostTarget, *, sha: str, nonce: str, mode: str) -> None:
        self.proc, self.sha, self.nonce, self.mode = proc, sha, nonce, mode
        self.hello: dict[str, Any] | None = None
        self._target = target
        self._buf, self._err = bytearray(), bytearray()
        self._drain = threading.Thread(target=_sp_drain, args=(proc.stderr, self._err))
        self._drain.daemon = True
        self._drain.start()

    def _launch(self, line: bytes) -> None:
        try:
            self.proc.stdin.write(line)
            self.proc.stdin.flush()
        except OSError:
            self.end()
            raise StreamerStartError("protocol") from None

    def read_hello(self, timeout: float = HELLO_S) -> dict[str, Any]:
        """The hello, after at most 64 KiB of login noise. Any failure ends the process."""
        try:
            body = self._hello_body(time.monotonic() + timeout)
            self.hello = _sp_hello(body, self.sha, self.mode)
        except EOFError:
            failure = self.exit_error()
            self._failed(failure)
            raise failure from None
        except StreamerStartError as error:
            self._failed(error)
            raise
        return self.hello

    def _failed(self, error: Exception) -> None:
        word = getattr(error, "outcome", "protocol")
        log.info("streamer start failed: %s brain=%s", word, self._target.brain_id)
        self.end()

    def _hello_body(self, deadline: float) -> bytes:
        mine, skipped = f"{LINK_PROTO} {self.nonce} ".encode("ascii"), 0
        while not (line := self._line(deadline, PREAMBLE_MAX - skipped + HELLO_MAX)).startswith(
            mine
        ):
            skipped += len(line) + 1
            if line.startswith(f"{LINK_PROTO} ".encode()) or skipped > PREAMBLE_MAX:
                raise StreamerStartError("protocol")  # another nonce, or too much noise
        return line[len(mine) :]

    def _line(self, deadline: float, limit: int) -> bytes:
        fd = self.proc.stdout.fileno()
        while (end := self._buf.find(b"\n")) < 0:
            if len(self._buf) > limit:
                raise StreamerStartError("protocol")
            left = deadline - time.monotonic()
            if left <= 0:
                raise StreamerStartError("timeout")
            poller = select.poll()
            poller.register(fd, select.POLLIN)
            if not poller.poll(left * 1000):
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                raise EOFError
            self._buf += chunk
        if end > limit:
            raise StreamerStartError("protocol")
        line = bytes(self._buf[:end])
        del self._buf[: end + 1]
        return line

    def exit_error(self) -> Exception:
        """Why the process ended before its hello, from its exit and ssh's kept stderr."""
        try:
            code = self.proc.wait(timeout=EXIT_WAIT_S)
        except subprocess.TimeoutExpired:
            return StreamerStartError("protocol")
        self._drain.join(1.0)
        text = bytes(self._err).decode(errors="replace")
        if code == 255:
            verdict = classify(255, text, user=self._target.user, host=self._target.host)
            return ssh_error(verdict or "ssh_failed")
        if code == 2 and "can't open file" in text:  # python3 named a file that is not there
            return StreamerStartError("streamer_missing")
        return StreamerStartError(_SP_EXITS.get(code, "protocol"))

    def write(self, data: bytes) -> None:
        """A record to the streamer: refused until its hello was read."""
        if self.hello is None:
            raise StreamerStartError("protocol")
        try:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
        except OSError:
            raise StreamerStartError("protocol") from None

    def bye(self) -> None:
        self.write(_SP_BYE)

    def end(self, grace: float = END_S) -> None:
        """Close its stdin (the streamer's end of input), wait `grace`, then kill its group."""
        with contextlib.suppress(OSError):
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            self.kill_group()
        with contextlib.suppress(OSError):
            self.proc.stdout.close()

    def kill_group(self) -> None:
        if self.proc.poll() is None:  # not reaped: its group is still its own
            with contextlib.suppress(OSError):
                os.killpg(self.proc.pid, signal.SIGKILL)
        self.proc.wait()


def spawn_streamer(
    target: Mapping[str, Any], fingerprint: str, sha: str, mode: str = "link", *,
    home: Path | None = None, runner: StreamRunner | None = None,
) -> StreamerProcess:  # fmt: skip
    """ssh to the brain with `/bin/sh -s` and write the launch line; nothing more is written."""
    checked, nonce = _sp_target(target), secrets.token_hex(16)
    line = launch_line(sha, nonce, mode)
    try:
        proc = _sp_runner(runner, home).spawn(
            checked, STREAM_SHELL, expected_fingerprint=fingerprint
        )
    except SshError as error:
        raise ssh_error(error.code) from None
    started = StreamerProcess(proc, checked, sha=sha, nonce=nonce, mode=mode)
    started._launch(line)
    return started


def _sp_run(
    target: Mapping[str, Any], fingerprint: str, stdin: bytes, timeout: float, runner: StreamRunner
) -> tuple[int, bytes]:
    checked = _sp_target(target)
    try:
        return runner.run(
            checked, STREAM_PYTHON, expected_fingerprint=fingerprint, stdin=stdin, timeout=timeout
        )
    except SshError as error:
        raise ssh_error(error.code) from None


def install_streamer(
    target: Mapping[str, Any], fingerprint: str, *, home: Path | None = None,
    runner: StreamRunner | None = None, built: StreamerBuild | None = None,
) -> dict[str, Any]:  # fmt: skip
    """Write `~/.solus/stream/<sha256>.pyz` on the robot computer through the installer."""
    made = built or build_streamer()
    stdin = made.installer_stdin
    code, _ = _sp_run(target, fingerprint, stdin, INSTALL_S, _sp_runner(runner, home))
    if code != 0:
        outcome = _SP_INSTALL_EXITS.get(code, "install_failed")
        log.info("streamer install failed: %s brain=%s", outcome, target.get("brain_id"))
        raise StreamerStartError(outcome)
    return {"sha256": made.sha256, "bytes": len(made.pyz)}


def probe_streamer(
    target: Mapping[str, Any], fingerprint: str, *, home: Path | None = None,
    runner: StreamRunner | None = None,
) -> dict[str, Any]:  # fmt: skip
    """The robot computer's facts from the probe script; it leaves nothing behind there."""
    code, out = _sp_run(target, fingerprint, probe_stdin(), PROBE_RUN_S, _sp_runner(runner, home))
    if code == EXIT_PYTHON_OLD and out.strip() == b"python_old":
        raise StreamerStartError("python_old")
    try:
        if code != 0 or len(out) > PROBE_OUT_MAX:
            raise StreamerStartError("protocol")
        return ProbedFacts.model_validate_json(out).model_dump()
    except (StreamerStartError, ValidationError):
        log.info("streamer probe refused: protocol brain=%s", target.get("brain_id"))
        raise StreamerStartError("protocol") from None
