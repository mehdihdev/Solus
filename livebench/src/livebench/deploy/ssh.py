"""The ONE pinned SSH argv builder and runner (ADR-034 amendment; P6-T2).

Every robot-computer ssh call is built here: the host key comes only from Solus's own
`~/.solus/ssh/known_hosts` line for the brain id, copied alone into a temporary file; nothing
variable reaches the robot's login shell (remote words are constants, data travels on stdin).
Raw ssh stderr NEVER leaves this module: results, exceptions and logs carry an outcome code
and the brain id only.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import signal
import socket
import subprocess
import threading
import time
import uuid
import weakref
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final

from solus_contracts.ssh_known_hosts import HostKeyPin, fingerprint, valid_key

from livebench.deploy.host_keys import HostError, pinned_line

log = logging.getLogger(__name__)

_PINNED_DIRS: Final = (Path("/usr/bin"), Path("/bin"))
_LABEL: Final = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")
_USER: Final = re.compile(r"[a-z_][a-z0-9_.-]{0,31}\Z")
_PYTHON: Final = ["/usr/bin/python3", "-I", "-S"]
# `~/` is constant text the login shell expands: the agent is found from home, not from wherever
# the login's startup files leave the session
_AGENT_WORDS: Final = re.compile(r"~/\.solus/agent/[0-9a-f]{64}\.pyz\Z")
_NONCE: Final = re.compile(r"[0-9a-f]{32}\Z")
_SAFE_PATH: Final = re.compile(r"[A-Za-z0-9/._-]+\Z")  # ssh expands % and ${ENV}, splits on space
MAX_STDOUT: Final = 1024 * 1024
MAX_STDERR: Final = 64 * 1024
_KEY_ORDER: Final = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384",
                     "ecdsa-sha2-nistp521", "ssh-rsa")  # fmt: skip
_POLL_SECONDS: Final = 0.05
# ssh prints the server's own words on lines that start so: a disconnect text, an offer, a version
_SERVER_TEXT: Final = (
    "Received disconnect from",
    "Unable to negotiate with",
    "Bad remote protocol version identification",
    "kex_exchange_identification:",
)
# ssh's own lines never hold these; peer text can (a disconnect message is 400 bytes of anything)
_NOT_PLAIN: Final = re.compile("[\x00-\x08\x0a-\x1f\x7f\x85\u2028\u2029]")
#: OpenSSH 9.6 wording, matched case-sensitively on CRLF-normalised stderr, first match wins.
_UNREACHABLE: Final = (
    "Connection refused", "timed out", "No route to host", "Network is unreachable",
    "Could not resolve hostname", "Name or service not known",
    "Temporary failure in name resolution", "Connection closed by", "kex_exchange_identification",
)  # fmt: skip


def _valid_host(host: str) -> bool:
    if not host or host.startswith("-") or "%" in host:
        return False
    try:
        return not ipaddress.ip_address(host).is_unspecified
    except ValueError:
        pass
    try:  # ssh itself reads 010.0.0.1, 127.1, 2130706433 and 0x7f.1 as other addresses
        socket.inet_aton(host)
        return False
    except OSError:
        pass
    return len(host) <= 253 and all(_LABEL.fullmatch(label) for label in host.split("."))


@dataclass(frozen=True)
class HostTarget:
    brain_id: str
    host: str
    user: str
    port: int = 22

    def __post_init__(self) -> None:
        try:
            canonical = str(uuid.UUID(self.brain_id)) == self.brain_id
        except (ValueError, AttributeError):
            canonical = False
        port_ok = isinstance(self.port, int) and not isinstance(self.port, bool)
        if not (
            canonical
            and _valid_host(self.host)
            and _USER.fullmatch(self.user)
            and port_ok
            and 1 <= self.port <= 65535
        ):
            raise ValueError("invalid host target")


def common_options(known_hosts_copy: Path) -> list[str]:
    if not _SAFE_PATH.fullmatch(str(known_hosts_copy)):
        raise ValueError("known_hosts copy path is not plain")
    options = [
        "BatchMode=yes", "StrictHostKeyChecking=yes", f"UserKnownHostsFile={known_hosts_copy}",
        "GlobalKnownHostsFile=/dev/null", "UpdateHostKeys=no", "CheckHostIP=no",
        "PreferredAuthentications=publickey", "PasswordAuthentication=no",
        "KbdInteractiveAuthentication=no", "ForwardAgent=no", "ForwardX11=no",
        "ClearAllForwardings=yes", "PermitLocalCommand=no", "ProxyCommand=none",
        "ControlMaster=no", "ControlPath=none", "LogLevel=ERROR", "ConnectTimeout=10",
        "ServerAliveInterval=10", "ServerAliveCountMax=3",
    ]  # fmt: skip
    return [word for option in options for word in ("-o", option)]


def host_key_algorithms(key_type: str) -> str:
    return "rsa-sha2-512,rsa-sha2-256" if key_type == "ssh-rsa" else key_type


def pinned_argv(
    target: HostTarget,
    pin: HostKeyPin,
    known_hosts_copy: Path,
    remote_words: Sequence[str],
    *,
    binary: str,
) -> list[str]:
    return [
        binary, "-F", "/dev/null", "-T", "-e", "none", *common_options(known_hosts_copy),
        "-o", f"HostKeyAlias={target.brain_id}",
        "-o", f"HostKeyAlgorithms={host_key_algorithms(pin.key_type)}",
        "-p", str(target.port), "-l", target.user, "--", target.host, *remote_words,
    ]  # fmt: skip


def _check_words(words: Sequence[str]) -> list[str]:
    """Remote words are constants Solus picks: ssh hands them to the robot's login shell."""
    w = list(words)
    if w in (["/bin/sh", "-s"], [*_PYTHON, "-"]):
        return w
    if (
        len(w) == 6
        and w[:4] == [*_PYTHON, "-B"]
        and _AGENT_WORDS.match(w[4])
        and _NONCE.match(w[5])
    ):
        return w
    raise ValueError("remote words are not one of Solus's constants")


def pinned_binary(name: str, search: Sequence[Path] = _PINNED_DIRS) -> str:
    for base in search:
        candidate = base / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            actual = candidate.resolve()
            if actual.parent in _PINNED_DIRS:
                return str(actual)
    raise HostError("ssh_unavailable")


def classify(
    exit_code: int, stderr: str, *, user: str | None = None, host: str | None = None
) -> str | None:
    """The outcome class of an ssh run, or None when the exit is the remote command's own.

    What a FAILED ssh run printed is a hint for wording, never proof about the server: no caller
    may base an identity decision on it. Lines are split on "\\n" only (after CRLF
    normalisation), once, for the cut and for every match. The text is cut at the first line
    that can carry peer-chosen text at ssh's `LogLevel=ERROR`: one that starts with
    `Received disconnect from` (the server's 400-byte message), `Unable to negotiate with`
    (the server's offer), `Bad remote protocol version identification` or
    `kex_exchange_identification:` (the server's version line), or one holding a control
    character other than a tab (0x00-0x1f, 0x7f, NEL, U+2028, U+2029), which ssh's own
    lines never hold. The server's auth banner is INFO level and never printed; "Connection
    closed by" and "... reset by" carry only the host. `host_key_changed` and `auth_refused`
    come only from before the cut (plus the fixed words of an `Unable to negotiate` line before
    ". Their offer:"); `auth_refused` needs a line that starts `<user>@<host>: Permission denied (`
    for the user and host this run was started with (host lowercased, as ssh prints it; none
    given: never). `Remote:` and `banner line` are debug level, never printed. Stderr after a
    successful login is the remote command's own text, so a run can be forged by it.
    `too_many_keys` and `unreachable` may come from anywhere (harmless words).

    Recorded against the real OpenSSH 9.6 client (2026-11-21, tests/fixtures/openssh): ssh passes
    CR and LF in a disconnect text through and writes every other control byte as octal text; it
    prints `Unable to negotiate with` at INFO level only, so at this runner's `LogLevel=ERROR` a
    refused offer (a server that no longer offers the pinned key's type among them) ends with
    exit 255 and no text at all, which reads as `ssh_failed`."""
    if exit_code != 255:
        return None
    text = stderr.replace("\r\n", "\n")
    lines = text.split("\n")
    cut = next(
        (i for i, ln in enumerate(lines) if ln.startswith(_SERVER_TEXT) or _NOT_PLAIN.search(ln)),
        len(lines),
    )
    own = "\n".join(lines[:cut])
    # the fixed words of a negotiation failure sit before ". Their offer:", the server's list after
    negotiation = lines[cut].partition(". Their offer:")[0] if cut < len(lines) else ""
    if (
        "REMOTE HOST IDENTIFICATION HAS CHANGED" in own
        or "Host key verification failed." in own
        or (
            negotiation.startswith("Unable to negotiate with")
            and "no matching host key type found" in negotiation
        )
    ):
        return "host_key_changed"
    verdict = f"{user}@{host.lower()}: Permission denied (" if user and host else None
    if verdict and any(ln.startswith(verdict) for ln in lines[:cut]):
        return "auth_refused"
    if "Too many authentication failures" in text:
        return "too_many_keys"
    if any(marker in text for marker in _UNREACHABLE):
        return "unreachable"
    return "ssh_failed"


def _drain(stream: object, limit: int, into: bytearray) -> None:
    read = stream.read1 if hasattr(stream, "read1") else stream.read  # type: ignore[attr-defined]
    while chunk := read(65536):
        into += chunk[: max(0, limit - len(into))]  # past the cap: still drained, dropped


def _feed(process: subprocess.Popen[bytes], data: bytes) -> None:
    try:
        assert process.stdin is not None
        process.stdin.write(data)
    except OSError:
        pass  # the remote closed early; its exit tells the story
    finally:
        try:
            process.stdin.close()  # type: ignore[union-attr]
        except OSError:
            pass


def _killpg(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


class SshRunner:
    def __init__(self, home: Path | None = None, bin_dir: Path | None = None) -> None:
        self.home = home or Path.home()
        self._bin_dir = bin_dir  # tests only

    def _binary(self, name: str) -> str:
        return str(self._bin_dir / name) if self._bin_dir else pinned_binary(name)

    def _env(self) -> dict[str, str]:
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "LC_ALL": "C"}
        if "SSH_AUTH_SOCK" in os.environ:
            env["SSH_AUTH_SOCK"] = os.environ["SSH_AUTH_SOCK"]
        return env

    def _prepare(
        self, target: HostTarget, words: Sequence[str], expected_fingerprint: str
    ) -> tuple[TemporaryDirectory[str], list[str]]:
        words = _check_words(words)
        pin = pinned_line(self.home, target.brain_id)  # fails closed
        if pin is None:
            raise HostError("not_pinned")
        if fingerprint(pin.key) != expected_fingerprint:  # the brain's recorded consent
            log.warning("ssh refused: host_key_changed brain=%s", target.brain_id)
            raise HostError("host_key_changed")
        binary = self._binary("ssh")
        directory = TemporaryDirectory(prefix="solus-ssh-")
        try:
            copy = Path(directory.name) / "known_hosts"
            copy.write_text(pin.line() + "\n")
            return directory, pinned_argv(target, pin, copy, words, binary=binary)
        except BaseException as error:
            directory.cleanup()
            if isinstance(error, OSError):
                raise HostError("ssh_unavailable") from None
            raise

    @staticmethod
    def _popen(
        directory: TemporaryDirectory[str], argv: list[str], env: dict[str, str], stdin: int
    ) -> subprocess.Popen[bytes]:
        try:
            return subprocess.Popen(  # noqa: S603 - pinned binary, constant words
                argv, env=env, start_new_session=True, stdin=stdin,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )  # fmt: skip
        except OSError:
            directory.cleanup()
            raise HostError("ssh_unavailable") from None

    def run(
        self,
        target: HostTarget,
        remote_words: Sequence[str],
        *,
        expected_fingerprint: str,
        stdin: bytes | None = None,
        timeout: float = 60.0,
        cancel: threading.Event | None = None,
    ) -> tuple[int, bytes]:
        """(exit, stdout) of the remote command; HostError for every ssh-level outcome.
        stderr is read only to classify the outcome and never leaves this method."""
        directory, argv = self._prepare(target, remote_words, expected_fingerprint)
        with directory:
            process = self._popen(
                directory,
                argv,
                self._env(),
                subprocess.DEVNULL if stdin is None else subprocess.PIPE,
            )
            out, err = bytearray(), bytearray()
            threads = [
                threading.Thread(target=_drain, args=(process.stdout, MAX_STDOUT, out)),
                threading.Thread(target=_drain, args=(process.stderr, MAX_STDERR, err)),
            ]
            if stdin is not None:
                threads.append(threading.Thread(target=_feed, args=(process, stdin)))
            for thread in threads:
                thread.daemon = True
                thread.start()
            deadline = time.monotonic() + timeout
            try:
                while process.poll() is None:
                    stop = "cancelled" if cancel is not None and cancel.is_set() else None
                    if stop or time.monotonic() > deadline:
                        _killpg(process)
                        raise HostError(stop or "timeout")
                    time.sleep(_POLL_SECONDS)
            finally:
                if process.poll() is None:
                    _killpg(process)
                for thread in threads:
                    thread.join(5)
        code = process.returncode
        outcome = (
            "ssh_failed"
            if code < 0
            else classify(code, err.decode(errors="replace"), user=target.user, host=target.host)
        )
        log.info("ssh outcome=%s brain=%s", outcome or "remote_exit", target.brain_id)
        if outcome:
            raise HostError(outcome)
        return code, bytes(out)

    def spawn(
        self, target: HostTarget, remote_words: Sequence[str], *, expected_fingerprint: str
    ) -> subprocess.Popen[bytes]:
        """The same argv and env for the long-lived relay channel; the caller owns the process."""
        directory, argv = self._prepare(target, remote_words, expected_fingerprint)
        process = self._popen(directory, argv, self._env(), subprocess.PIPE)
        weakref.finalize(process, directory.cleanup)  # ssh reads its pin at connect, then it can go
        return process

    def keyscan(self, host: str, port: int = 22) -> tuple[str, str]:
        """(key type, base64 key) of the robot computer's best host key, never hashed."""
        HostTarget(str(uuid.UUID(int=0)), host, "u", port)  # validates host and port
        argv = [self._binary("ssh-keyscan"), "-T", "5", "-t", "ed25519,ecdsa,rsa",
                "-p", str(port), "--", host]  # fmt: skip
        try:
            done = subprocess.run(  # noqa: S603 - pinned binary, validated host
                argv, env=self._env(), stdin=subprocess.DEVNULL, capture_output=True,
                timeout=30, start_new_session=True, check=False,
            )  # fmt: skip
        except (OSError, subprocess.TimeoutExpired):
            raise HostError("unreachable") from None
        found: dict[str, str] = {}
        for line in done.stdout[:MAX_STDOUT].decode(errors="replace").split("\n"):
            parts = line.split(" ")
            if len(parts) == 3 and not line.startswith("#") and valid_key(parts[1], parts[2]):
                found.setdefault(parts[1], parts[2])
        for key_type in _KEY_ORDER:
            if key_type in found:
                return key_type, found[key_type]
        raise HostError("no_host_key")
