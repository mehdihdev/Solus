"""The loopback XML-RPC client for the Solus FreeCAD add-on (docs/api/freecad-development.md s4).

One JSON string in, one JSON string out, bounded request and response, a deadline per method and
a one-time `solus.hello` handshake. Auth is mutual and the token never crosses the socket
(`ops/rpc_auth.py`): every call first asks the listener to prove it holds the token and is bound
to the port we dialled, and only then sends the signed request; an unsigned or mis-signed reply is
refused. Every failure is a typed `FreeCADToolError` with a fixed explanation; the add-on's own
message text and the token are never echoed or logged.
"""

from __future__ import annotations

import http.client
import json
import logging
import re
import threading
import xmlrpc.client
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Final, NoReturn

from ..ops import rpc_auth
from .errors import EXPLANATIONS, FreeCADToolError, invalid

LOG: Final = logging.getLogger("solus.freecad.client")

HOST: Final = "127.0.0.1"
RPC_PATH: Final = "/RPC2"
PROTOCOL_VERSION: Final = 2
HELLO: Final = "solus.hello"
MAX_REQUEST_BYTES: Final = 256 * 1024
MAX_RESPONSE_BYTES: Final = 4 * 1024 * 1024
DEFAULT_DEADLINE_SECONDS: Final = 15.0
DEADLINE_SLACK_SECONDS: Final = 5.0
MIN_DEADLINE_SECONDS: Final = 0.1
METHOD_DEADLINES: Final[dict[str, float]] = {
    "solus.inspect_step": 60.0,
    "solus.export_document": 60.0,
    "solus.get_view": 30.0,
    "solus.build": 120.0,
}
_TOKEN: Final = re.compile(r"^[A-Za-z0-9_.~+/=-]{1,512}$")
_HTTP_OK: Final = 200
_HTTP_UNAUTHORIZED: Final = 401


@dataclass(frozen=True)
class AddonEndpoint:
    """Where the add-on listens. The token is never part of the repr."""

    port: int
    token: str = field(repr=False)


def endpoint_from_env(env: Mapping[str, str]) -> AddonEndpoint | None:
    """The companion-delivered port and token, or None when either is missing or malformed."""
    port_text = env.get("SOLUS_FREECAD_RPC_PORT", "")
    token = env.get("SOLUS_FREECAD_RPC_TOKEN", "")
    if not (port_text.isascii() and port_text.isdigit()) or _TOKEN.match(token) is None:
        return None
    port = int(port_text)
    return AddonEndpoint(port=port, token=token) if 0 < port < 65536 else None


def unavailable(reason: str) -> FreeCADToolError:
    return FreeCADToolError("addon_unavailable", {"reason": reason})


def _protocol_mismatch() -> FreeCADToolError:
    return unavailable("protocol_mismatch")


def _reject_constant(_name: str) -> NoReturn:
    raise ValueError("non-finite number")


class AddonClient:
    """Blocking client; safe to share across threads (one connection per call)."""

    def __init__(
        self,
        endpoint: AddonEndpoint | None,
        *,
        deadline_slack_seconds: float = DEADLINE_SLACK_SECONDS,
    ) -> None:
        self._endpoint = endpoint
        self._slack = deadline_slack_seconds
        self._lock = threading.Lock()
        self._hello: dict[str, Any] | None = None

    def __repr__(self) -> str:
        return f"AddonClient(configured={self._endpoint is not None})"

    def handshake(self) -> dict[str, Any]:
        """`solus.hello` once; refuses a protocol version this fork does not speak."""
        endpoint = self._require_endpoint()
        with self._lock:
            if self._hello is None:
                hello = self._exchange(endpoint, HELLO, self._encode({}))
                if hello.get("protocol_version") != PROTOCOL_VERSION or isinstance(
                    hello.get("protocol_version"), bool
                ):
                    raise _protocol_mismatch()
                self._hello = hello
            return self._hello

    def call(self, method: str, params: Mapping[str, Any]) -> dict[str, Any]:
        endpoint = self._require_endpoint()
        payload = self._encode(params)
        if method == HELLO:
            return self.handshake()
        self.handshake()
        return self._exchange(endpoint, method, payload)

    def _require_endpoint(self) -> AddonEndpoint:
        if self._endpoint is None:
            raise unavailable("not_running")
        return self._endpoint

    @staticmethod
    def _encode(params: Mapping[str, Any]) -> str:
        try:
            text = json.dumps(params, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError):
            raise invalid("$", "bad_value") from None
        if len(text.encode()) > MAX_REQUEST_BYTES:
            raise invalid("$", "plan_too_large")
        return text

    def _deadline(self, method: str) -> float:
        base = METHOD_DEADLINES.get(method, DEFAULT_DEADLINE_SECONDS)
        return max(base + self._slack, MIN_DEADLINE_SECONDS)

    def _exchange(self, endpoint: AddonEndpoint, method: str, payload: str) -> dict[str, Any]:
        body = xmlrpc.client.dumps((payload,), method).encode()
        raw = self._post(endpoint, method, body)
        return _decode(raw)

    def _challenge(self, endpoint: AddonEndpoint) -> str:
        """The listener's one-time nonce, once it has proved it holds the token on this port."""
        client_nonce = rpc_auth.new_nonce()
        headers = {rpc_auth.HEADER_CLIENT_NONCE: client_nonce}
        with _connection(endpoint, DEFAULT_DEADLINE_SECONDS) as connection:
            connection.request("POST", rpc_auth.CHALLENGE_PATH, body=b"", headers=headers)
            response = connection.getresponse()
            if response.status != _HTTP_OK:
                raise _protocol_mismatch()
            server_nonce = response.getheader(rpc_auth.HEADER_SERVER_NONCE)
            proof = response.getheader(rpc_auth.HEADER_PROOF)
        if not rpc_auth.is_nonce(server_nonce):
            raise _protocol_mismatch()
        expected = rpc_auth.server_proof(
            endpoint.token, endpoint.port, client_nonce, str(server_nonce)
        )
        if not rpc_auth.matches(proof, expected):
            LOG.warning("the listener on the add-on port did not prove the token; not sending")
            raise unavailable("unauthorized")
        return str(server_nonce)

    def _post(self, endpoint: AddonEndpoint, method: str, body: bytes) -> bytes:
        try:
            nonce = self._challenge(endpoint)
            headers = {
                "Content-Type": "text/xml",
                rpc_auth.HEADER_SERVER_NONCE: nonce,
                rpc_auth.HEADER_REQUEST_MAC: rpc_auth.request_mac(
                    endpoint.token, endpoint.port, nonce, body
                ),
            }
            with _connection(endpoint, self._deadline(method)) as connection:
                connection.request("POST", RPC_PATH, body=body, headers=headers)
                response = connection.getresponse()
                if response.status == _HTTP_UNAUTHORIZED:
                    raise unavailable("unauthorized")
                if response.status != _HTTP_OK:
                    raise _protocol_mismatch()
                data = response.read(MAX_RESPONSE_BYTES + 1)
                reply_mac = response.getheader(rpc_auth.HEADER_REPLY_MAC)
        except TimeoutError:
            raise unavailable("timeout") from None
        except http.client.HTTPException:
            raise _protocol_mismatch() from None
        except OSError:
            raise unavailable("not_running") from None
        if len(data) > MAX_RESPONSE_BYTES:
            raise FreeCADToolError("op_failed", {"reason": "response_too_large"})
        expected = rpc_auth.reply_mac(endpoint.token, endpoint.port, nonce, data)
        if not rpc_auth.matches(reply_mac, expected):
            LOG.warning("add-on reply to %s was not signed with the token; discarded", method)
            raise unavailable("unauthorized")
        LOG.debug("add-on call %s ok", method)
        return data


@contextmanager
def _connection(endpoint: AddonEndpoint, timeout: float) -> Iterator[http.client.HTTPConnection]:
    connection = http.client.HTTPConnection(HOST, endpoint.port, timeout=timeout)
    try:
        yield connection
    finally:
        connection.close()


def _decode(raw: bytes) -> dict[str, Any]:
    """The add-on's JSON envelope: the result object, or the typed error it carries."""
    try:
        params, _method = xmlrpc.client.loads(raw)
    except Exception:
        # A Fault (-32601: an add-on lacking the method) or a malformed body: not our protocol.
        raise _protocol_mismatch() from None
    if len(params) != 1 or not isinstance(params[0], str):
        raise _protocol_mismatch()
    try:
        envelope = json.loads(params[0], parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise _protocol_mismatch() from None
    if not isinstance(envelope, dict) or not isinstance(envelope.get("ok"), bool):
        raise _protocol_mismatch()
    if envelope["ok"]:
        result = envelope.get("result")
        if not isinstance(result, dict):
            raise _protocol_mismatch()
        return result
    raise _remote_error(envelope.get("error"))


def _remote_error(error: Any) -> FreeCADToolError:
    if not isinstance(error, dict):
        raise _protocol_mismatch()
    code = error.get("code")
    if not isinstance(code, str) or code not in EXPLANATIONS:
        return FreeCADToolError("op_failed", {"reason": "addon_error"})
    details = error.get("details")
    return FreeCADToolError(code, details if isinstance(details, dict) else {})
