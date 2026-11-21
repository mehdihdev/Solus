"""ADR-034 (amended 2026-11-15): `~/.solus/ssh/known_hosts`, Solus's own pinned host keys.

The one Layer-1 file that is not JSON: ssh(1) reads it as UserKnownHostsFile, so it is OpenSSH
known_hosts cut down to one line shape, `<brain id> <key type> <base64 key>\\n`, looked up through
`HostKeyAlias=<brain id>`. No markers, hashed or wildcard hosts, ports, comments or blank lines.
Python only: SSH runs only in the local API, which alone reads and writes this file.

A file that breaks any rule is unreadable as a whole (fail closed): every host stops, and nothing
in Solus rewrites it. Public host keys are not secrets; errors never carry file content.
"""

from __future__ import annotations

import base64
import hashlib
import re
import struct
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

SSH_DIRNAME: Final = "ssh"
KNOWN_HOSTS_FILENAME: Final = "known_hosts"
SSH_DIR_MODE: Final = 0o700
KNOWN_HOSTS_FILE_MODE: Final = 0o600
KNOWN_HOSTS_MAX_BYTES: Final = 256 * 1024
KNOWN_HOSTS_MAX_ENTRIES: Final = 256
#: Host key types ssh may be pinned to, each with its key blob's field count after the type
#: name: ed25519 (key), ecdsa (curve, point), rsa (e, n). No DSA, no certificates, no sk keys.
KEY_TYPES: Final = {
    "ssh-ed25519": 1,
    "ecdsa-sha2-nistp256": 2,
    "ecdsa-sha2-nistp384": 2,
    "ecdsa-sha2-nistp521": 2,
    "ssh-rsa": 2,
}
_LINE: Final = re.compile(
    r"(?P<alias>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r" (?P<key_type>[a-z0-9-]{1,32}) (?P<key>[A-Za-z0-9+/]{1,4096}={0,2})"
)


class KnownHostsError(ValueError):
    """The file or a pin breaks this contract. Never carries file content."""


def valid_key(key_type: str, key: str) -> bool:
    """Canonical base64 of length-prefixed strings, the first naming `key_type`."""
    fields = KEY_TYPES.get(key_type)
    try:
        blob = base64.b64decode(key, validate=True)
    except ValueError:
        return False
    if fields is None or base64.b64encode(blob).decode() != key:
        return False
    parts, at = [], 0
    while at + 4 <= len(blob):
        (size,) = struct.unpack_from(">I", blob, at)
        parts.append(blob[at + 4 : at + 4 + size])
        at += 4 + size
    return at == len(blob) and len(parts) == fields + 1 and parts[0] == key_type.encode()


def fingerprint(key: str) -> str:
    """`SHA256:<unpadded base64>`, exactly as `ssh-keygen -l` prints it."""
    digest = hashlib.sha256(base64.b64decode(key)).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


@dataclass(frozen=True)
class HostKeyPin:
    """One pinned host: `alias` is the brain id ssh is given as HostKeyAlias."""

    alias: str
    key_type: str
    key: str

    def __post_init__(self) -> None:
        if not _LINE.fullmatch(self.line()) or not valid_key(self.key_type, self.key):
            raise KnownHostsError("invalid host key pin")

    def line(self) -> str:
        return f"{self.alias} {self.key_type} {self.key}"


def parse_known_hosts(data: bytes) -> dict[str, HostKeyPin]:
    """Every pin by alias, or KnownHostsError for the whole file (fail closed)."""
    if len(data) > KNOWN_HOSTS_MAX_BYTES:
        raise KnownHostsError("known_hosts exceeds the byte limit")
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        raise KnownHostsError("known_hosts is not ASCII") from None
    if text and not text.endswith("\n"):
        raise KnownHostsError("known_hosts must end with a newline")
    pins: dict[str, HostKeyPin] = {}
    for line in text.split("\n")[:-1]:
        match = _LINE.fullmatch(line)
        if match is None:
            raise KnownHostsError("known_hosts line breaks the grammar")
        pin = HostKeyPin(**match.groupdict())
        if pins.setdefault(pin.alias, pin) is not pin:
            raise KnownHostsError("a host is pinned twice")
    if len(pins) > KNOWN_HOSTS_MAX_ENTRIES:
        raise KnownHostsError("too many pinned hosts")
    return pins


def format_known_hosts(pins: Iterable[HostKeyPin]) -> bytes:
    """The bytes a writer renames into place: one line per pin, sorted by alias, re-checked."""
    data = "".join(p.line() + "\n" for p in sorted(pins, key=lambda p: p.alias)).encode("ascii")
    parse_known_hosts(data)
    return data
