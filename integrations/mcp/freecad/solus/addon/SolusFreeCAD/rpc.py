"""The add-on's loopback XML-RPC listener (ADR-045, docs/api/freecad-development.md section 4).

Standard library only (no FreeCAD, no Qt), so it is unit-tested under plain Python. It:

- binds `127.0.0.1` and nothing else, on the first free port of 9886..9895;
- refuses requests a web page could have sent (Origin header, non-loopback Host, non-XML type);
- authenticates both ways without the token ever crossing the socket (`ops/rpc_auth.py`): a
  challenge proves this listener holds the token and is bound to this port, then each call is
  signed with that challenge's one-time nonce and the reply is signed back;
- dispatches through a fixed table of typed methods. It does not use `SimpleXMLRPCServer`, so there
  is no `system.*` introspection, no dotted-name lookup and no attribute access: a method that is
  not in the table does not exist;
- bounds every request (body, parameter) and never puts an internal error message on the wire.

Each method takes ONE string parameter (a JSON object) and returns one string (a JSON envelope).
"""

from __future__ import annotations

import http.server
import ipaddress
import json
import os
import queue
import re
import stat
import threading
import time
import xmlrpc.client
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from . import protocol
from ._ops import rpc_auth

LOOPBACK_HOST = "127.0.0.1"
DEFAULT_PORTS = tuple(range(9886, 9896))
MIN_TOKEN_CHARS = 32
RPC_PATH = "/RPC2"
FAULT_PARSE = -32700
FAULT_NO_METHOD = -32601
FAULT_BAD_PARAMS = -32602
SOCKET_TIMEOUT_S = 30.0
DEFAULT_GRACE_S = 2.0
DEFAULT_MAX_PENDING = 16
STATE_DIR = Path.home() / ".solus" / "freecad"
#: A challenge's nonce must be used within this long, once; at most this many are outstanding.
CHALLENGE_TTL_S = 30.0
MAX_OUTSTANDING_CHALLENGES = 64

_XML_TYPES = frozenset({"text/xml", "application/xml"})
_METHOD_NAME = re.compile(r"^solus\.[a-z][a-z_]{0,40}$")
_FORBIDDEN_NAME_PARTS = ("exec", "eval", "macro", "compile", "import")

Handler = Callable[[dict[str, Any], protocol.Deadline], dict[str, Any]]
Logger = Callable[[str], None]


@dataclass(frozen=True)
class MethodSpec:
    """One RPC method: typed handler, deadline, and whether it must run on the GUI thread."""

    handler: Handler
    timeout_s: float
    on_gui: bool = True


class TokenError(Exception):
    """The token file is missing, too short, a symlink, or readable by other users."""


class Challenges:
    """Outstanding one-time server nonces. Oldest is dropped past the cap; expired ones never
    validate. Thread safe (one per server)."""

    def __init__(
        self,
        *,
        ttl_s: float = CHALLENGE_TTL_S,
        cap: int = MAX_OUTSTANDING_CHALLENGES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_s, self._cap, self._clock = ttl_s, cap, clock
        self._issued: dict[str, float] = {}
        self._lock = threading.Lock()

    def issue(self) -> str:
        nonce: str = rpc_auth.new_nonce()
        with self._lock:
            while len(self._issued) >= self._cap:
                del self._issued[next(iter(self._issued))]
            self._issued[nonce] = self._clock() + self._ttl_s
        return nonce

    def consume(self, nonce: str) -> bool:
        with self._lock:
            expiry = self._issued.pop(nonce, None)
        return expiry is not None and self._clock() <= expiry


MAX_TOKEN_FILE_BYTES = 4096


def load_token(state_dir: Path = STATE_DIR) -> str:
    """Read `rpc-token` (mode 0600, written by the companion's install). Never logs the value."""
    path = state_dir / "rpc-token"
    try:
        # O_NOFOLLOW + fstat: the checks and the read are on the SAME file, so a symlink swapped
        # in after a check is never followed (Phase 4 finding).
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        raise TokenError("token file missing") from None
    except OSError:
        raise TokenError("token file must be a regular file") from None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise TokenError("token file must be a regular file")
        if os.name == "posix" and info.st_mode & 0o077:
            raise TokenError("token file must not be readable by group or others")
        raw = handle.read(MAX_TOKEN_FILE_BYTES + 1)
    if len(raw) > MAX_TOKEN_FILE_BYTES:
        raise TokenError("token file too large")
    token = raw.decode("utf-8", "replace").strip()
    if len(token) < MIN_TOKEN_CHARS:
        raise TokenError("token too short")
    return token


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-finite number {name}")


def parse_params(text: str) -> dict[str, Any]:
    """The method parameter: a JSON object, NaN and Infinity refused."""
    try:
        value = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise protocol.AddonError(protocol.CODE_INVALID_PLAN, {"issues": []}) from None
    if not isinstance(value, dict):
        raise protocol.AddonError(protocol.CODE_INVALID_PLAN, {"issues": []})
    return value


# --- dispatch onto the GUI thread ----------------------------------------------------------


class Dispatcher(Protocol):
    def submit(
        self, fn: Callable[[protocol.Deadline], dict[str, Any]], timeout_s: float
    ) -> Any: ...


class InlineDispatcher:
    """Runs a call on the calling (server) thread. For headless use and tests."""

    def submit(self, fn: Callable[[protocol.Deadline], dict[str, Any]], timeout_s: float) -> Any:
        return fn(protocol.Deadline.after(timeout_s))


class Task:
    """One queued call with a lock-guarded state machine: queued -> running -> done, or
    queued -> cancelled. Only a QUEUED task can be cancelled, and a cancelled task never starts, so
    a caller that was told "failed" can never have its call run afterwards."""

    QUEUED, RUNNING, DONE, CANCELLED = "queued", "running", "done", "cancelled"

    def __init__(self, fn: Callable[[protocol.Deadline], dict[str, Any]], timeout_s: float) -> None:
        self.fn = fn
        self.deadline = protocol.Deadline.after(timeout_s)
        self.done = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None
        self._lock = threading.Lock()
        self._state = self.QUEUED

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    def try_start(self) -> bool:
        with self._lock:
            if self._state != self.QUEUED:
                return False
            self._state = self.RUNNING
            return True

    def try_cancel(self) -> bool:
        with self._lock:
            if self._state != self.QUEUED:
                return False
            self._state = self.CANCELLED
            return True

    def finish(self) -> None:
        with self._lock:
            self._state = self.DONE
        self.done.set()


class GuiDispatcher:
    """Hands calls from server threads to the GUI thread, one at a time, with a deadline.

    `submit` (server thread) queues the task, calls `wake` and waits. `pump` (GUI thread, from a
    Qt timer or signal) runs queued tasks. A task whose caller gave up is cancelled and skipped; a
    task already running past its deadline is aborted by the executor's own deadline checks.
    """

    def __init__(
        self,
        wake: Callable[[], None] | None = None,
        *,
        max_pending: int = DEFAULT_MAX_PENDING,
        grace_s: float = DEFAULT_GRACE_S,
    ) -> None:
        self._queue: queue.Queue[Task] = queue.Queue()
        self._wake = wake
        self._max_pending = max_pending
        self._grace_s = grace_s
        self._has_work = threading.Event()
        self._busy = False

    @property
    def busy(self) -> bool:
        return self._busy

    def wait_for_work(self, timeout: float) -> bool:
        return self._has_work.wait(timeout)

    def submit(self, fn: Callable[[protocol.Deadline], dict[str, Any]], timeout_s: float) -> Any:
        if self._queue.qsize() >= self._max_pending:
            raise protocol.op_failed(protocol.REASON_RPC_TIMEOUT)
        task = Task(fn, timeout_s)
        self._queue.put(task)
        self._has_work.set()
        if self._wake is not None:
            self._wake()
        if not task.done.wait(timeout_s + self._grace_s):
            if task.try_cancel():
                raise protocol.op_failed(protocol.REASON_RPC_TIMEOUT)
            if not task.done.wait(0.0):
                # Already running: the outcome is unknown, never "not committed".
                raise protocol.outcome_unknown()
        if task.error is not None:
            raise task.error
        return task.result

    def pump(self, max_tasks: int = 4) -> int:
        """Run up to `max_tasks` queued tasks. Call from the GUI thread only."""
        ran = 0
        while ran < max_tasks:
            try:
                task = self._queue.get_nowait()
            except queue.Empty:
                self._has_work.clear()
                break
            if not task.try_start():
                continue
            self._run(task)
            ran += 1
        return ran

    def _run(self, task: Task) -> None:
        self._busy = True
        try:
            task.result = task.fn(task.deadline)
        except BaseException as error:  # noqa: BLE001 - relayed to the waiting server thread
            task.error = error
        finally:
            self._busy = False
            task.finish()


# --- HTTP ----------------------------------------------------------------------------------


def _host_name(header: str) -> str:
    host = header.strip().lower()
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    return host.rsplit(":", 1)[0].rstrip(".") if ":" in host else host.rstrip(".")


def is_loopback_name(name: str) -> bool:
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


class _Handler(http.server.BaseHTTPRequestHandler):
    server_version = "SolusFreeCAD"
    sys_version = ""
    timeout = SOCKET_TIMEOUT_S

    @property
    def owner(self) -> RpcServer:
        return self.server.owner  # type: ignore[attr-defined, no-any-return]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return None

    def _refuse(self, status: int) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    def _web_gate(self) -> int | None:
        """Refusals for anything a web page or another host could have sent."""
        if self.path not in (RPC_PATH, rpc_auth.CHALLENGE_PATH):
            return 404
        if not ipaddress.ip_address(self.client_address[0]).is_loopback:
            return 403
        if self.headers.get("Origin") is not None:
            return 403
        if not is_loopback_name(_host_name(self.headers.get("Host", ""))):
            return 403
        return None

    def _call_gate(self) -> tuple[int | None, str]:
        """The status to refuse a call with (or None) and its server nonce. The nonce is checked
        and spent before any body is read, so an unauthenticated caller learns nothing."""
        nonce = self.headers.get(rpc_auth.HEADER_SERVER_NONCE)
        if not rpc_auth.is_nonce(nonce) or not self.owner.challenges.consume(str(nonce)):
            return 401, ""
        media = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        return (None if media in _XML_TYPES else 415), str(nonce)

    def _challenge(self) -> None:
        client_nonce = self.headers.get(rpc_auth.HEADER_CLIENT_NONCE)
        if not rpc_auth.is_nonce(client_nonce):
            return self._refuse(400)
        server_nonce = self.owner.challenges.issue()
        proof = rpc_auth.server_proof(
            self.owner.token, self.owner.port, str(client_nonce), server_nonce
        )
        self.send_response(200)
        self.send_header(rpc_auth.HEADER_SERVER_NONCE, server_nonce)
        self.send_header(rpc_auth.HEADER_PROOF, proof)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()
        return None

    def _body(self) -> bytes | int:
        raw = self.headers.get("Content-Length")
        if raw is None or not raw.isdigit():
            return 411
        length = int(raw)
        if length > protocol.MAX_REQUEST_BODY_BYTES:
            return 413
        return self.rfile.read(length)

    def do_POST(self) -> None:  # noqa: N802
        refusal = self._web_gate()
        if refusal is not None:
            return self._refuse(refusal)
        if self.path == rpc_auth.CHALLENGE_PATH:
            return self._challenge()
        refusal, nonce = self._call_gate()
        if refusal is not None:
            return self._refuse(refusal)
        body = self._body()
        if isinstance(body, int):
            return self._refuse(body)
        owner = self.owner
        expected = rpc_auth.request_mac(owner.token, owner.port, nonce, body)
        if not rpc_auth.matches(self.headers.get(rpc_auth.HEADER_REQUEST_MAC), expected):
            return self._refuse(401)
        payload = owner.handle_xml(body)
        self.send_response(200)
        self.send_header(
            rpc_auth.HEADER_REPLY_MAC, rpc_auth.reply_mac(owner.token, owner.port, nonce, payload)
        )
        self.send_header("Content-Type", "text/xml")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)
        return None

    def do_GET(self) -> None:  # noqa: N802
        self._refuse(405)


class _HttpServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    owner: RpcServer


def _fault(code: int, text: str) -> bytes:
    return xmlrpc.client.dumps(xmlrpc.client.Fault(code, text), methodresponse=True).encode()


class RpcServer:
    """The listener plus its fixed method table. `start()` returns the bound port."""

    def __init__(
        self,
        methods: Mapping[str, MethodSpec],
        token: str,
        dispatcher: Dispatcher,
        *,
        host: str = LOOPBACK_HOST,
        ports: Iterable[int] = DEFAULT_PORTS,
        state_dir: Path | None = None,
        log: Logger | None = None,
    ) -> None:
        if host != LOOPBACK_HOST:
            raise ValueError("the add-on binds 127.0.0.1 only")
        for name in methods:
            if not _METHOD_NAME.match(name) or any(p in name for p in _FORBIDDEN_NAME_PARTS):
                raise ValueError(f"method name not allowed: {name!r}")
        self.token = token
        self.challenges = Challenges()
        self.log: Logger = log or (lambda _message: None)
        self._methods = dict(methods)
        self._dispatcher = dispatcher
        self._ports = tuple(ports)
        self._state_dir = state_dir
        self._httpd: _HttpServer | None = None
        self._thread: threading.Thread | None = None
        self.bound_host = host
        self.port = 0

    # --- lifecycle ---
    def start(self) -> int:
        httpd = self._bind()
        httpd.owner = self
        self._httpd = httpd
        self.bound_host, self.port = httpd.server_address[0], httpd.server_address[1]  # type: ignore[assignment]
        self._thread = threading.Thread(
            target=httpd.serve_forever, args=(0.05,), name="solus-rpc", daemon=True
        )
        self._thread.start()
        self._record_port()
        return self.port

    def _bind(self) -> _HttpServer:
        last: OSError | None = None
        for port in self._ports:
            try:
                return _HttpServer((LOOPBACK_HOST, port), _Handler)
            except OSError as error:
                last = error
        raise last or OSError("no port configured")

    def stop(self) -> None:
        httpd, self._httpd = self._httpd, None
        if httpd is None:
            return
        httpd.shutdown()
        httpd.server_close()
        if self._state_dir is not None:
            (self._state_dir / "rpc-port").unlink(missing_ok=True)

    def _record_port(self) -> None:
        if self._state_dir is None:
            return
        self._state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self._state_dir / "rpc-port", flags, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(f"{self.port}\n")

    @property
    def method_names(self) -> list[str]:
        return sorted(self._methods)

    # --- request handling ---
    def handle_xml(self, body: bytes) -> bytes:
        try:
            params, method = xmlrpc.client.loads(body, use_builtin_types=True)
        except Exception:  # noqa: BLE001 - any malformed XML is a parse fault, never a crash
            return _fault(FAULT_PARSE, "parse error")
        spec = self._methods.get(method or "")
        if spec is None or method is None:
            return _fault(FAULT_NO_METHOD, "unknown method")
        if len(params) != 1 or not isinstance(params[0], str):
            return _fault(FAULT_BAD_PARAMS, "exactly one string parameter")
        if len(params[0].encode("utf-8")) > protocol.MAX_PARAM_BYTES:
            return _fault(FAULT_BAD_PARAMS, "parameter too large")
        envelope = self._invoke(method, spec, params[0])
        return xmlrpc.client.dumps((envelope,), methodresponse=True).encode()

    def _invoke(self, method: str, spec: MethodSpec, text: str) -> str:
        try:
            arguments = parse_params(text)
            if spec.on_gui:
                result = self._dispatcher.submit(
                    lambda deadline: spec.handler(arguments, deadline), spec.timeout_s
                )
            else:
                result = spec.handler(arguments, protocol.Deadline.after(spec.timeout_s))
            return protocol.ok_envelope(result)
        except protocol.AddonError as error:
            return protocol.error_envelope(error)
        except Exception as error:  # noqa: BLE001 - never leak the message to the caller
            self.log(f"internal error in {method}: {type(error).__name__}: {error}")
            return protocol.error_envelope(protocol.op_failed("invalid_shape"))
