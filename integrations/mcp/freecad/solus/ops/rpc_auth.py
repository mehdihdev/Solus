"""Mutual authentication for the add-on RPC (docs/api/freecad-development.md section 4).

The shared token never crosses the socket. Each call is two loopback requests:

1. challenge: the client sends a fresh nonce; the add-on answers with its own one-time nonce and
   a proof over both nonces and the port it is bound to. A listener without the token cannot
   prove; one that relays to the real add-on on another port proves the wrong port.
2. call: the client signs the request body with the add-on's nonce; the add-on signs its reply
   with the same nonce. The nonce is single use, so nothing can be replayed.

Shared by the fork's client and the add-on (this package ships inside the add-on as `ops/`).
Standard library only.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets

__all__ = [
    "CHALLENGE_PATH",
    "HEADER_CLIENT_NONCE",
    "HEADER_PROOF",
    "HEADER_REPLY_MAC",
    "HEADER_REQUEST_MAC",
    "HEADER_SERVER_NONCE",
    "is_nonce",
    "matches",
    "new_nonce",
    "reply_mac",
    "request_mac",
    "server_proof",
]

CHALLENGE_PATH = "/RPC2/challenge"
HEADER_CLIENT_NONCE = "X-Solus-Client-Nonce"
HEADER_SERVER_NONCE = "X-Solus-Server-Nonce"
HEADER_PROOF = "X-Solus-Proof"
HEADER_REQUEST_MAC = "X-Solus-Request-Mac"
HEADER_REPLY_MAC = "X-Solus-Reply-Mac"

_DOMAIN = "solus-freecad-rpc/2"
_NONCE_BYTES = 16
_NONCE = re.compile(rf"^[0-9a-f]{{{_NONCE_BYTES * 2}}}$")


def new_nonce() -> str:
    return secrets.token_hex(_NONCE_BYTES)


def is_nonce(value: object) -> bool:
    return isinstance(value, str) and _NONCE.match(value) is not None


def _mac(token: str, role: str, port: int, *parts: str) -> str:
    message = "\n".join((_DOMAIN, role, str(port), *parts)).encode("utf-8")
    return hmac.new(token.encode("utf-8"), message, hashlib.sha256).hexdigest()


def _digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def server_proof(token: str, port: int, client_nonce: str, server_nonce: str) -> str:
    """The add-on's proof that it holds the token and is the listener on `port`."""
    return _mac(token, "proof", port, client_nonce, server_nonce)


def request_mac(token: str, port: int, server_nonce: str, body: bytes) -> str:
    return _mac(token, "request", port, server_nonce, _digest(body))


def reply_mac(token: str, port: int, server_nonce: str, body: bytes) -> str:
    return _mac(token, "reply", port, server_nonce, _digest(body))


def matches(supplied: str | None, expected: str) -> bool:
    """Constant-time comparison; a missing value never matches."""
    if supplied is None:
        return False
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))
