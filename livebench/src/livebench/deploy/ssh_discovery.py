"""Where might a robot computer be? Candidates come from THIS machine only; nothing is connected.

Sources: a local :22 listener (/proc/net/tcp*), mDNS (avahi-browse, if installed), complete ARP
entries, a cut-down read of ~/.ssh/config and hosts the person named. Every text field is
untrusted LAN text: printable ASCII, one line, at most 64 characters, else the row is dropped.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

from livebench.deploy.ssh import _USER, _valid_host

log = logging.getLogger(__name__)

AVAHI: Final = Path("/usr/bin/avahi-browse")
AVAHI_TIMEOUT: Final = 3.0
MAX_TEXT: Final = 64
MAX_READ: Final = 256 * 1024
PROC_READ: Final = 4 * 1024 * 1024  # kernel files are ours, not untrusted: just bigger
MAX_CANDIDATES: Final = 256
MAX_LAN: Final = 64  # per LAN source (mdns, arp)
MAX_NAMED: Final = 8
JUMP_NOTE: Final = "jump hosts are not supported"
_MAC: Final = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}\Z", re.IGNORECASE)
_ALIAS: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")  # no wildcard, %, $ or quote
_KEYWORD: Final = re.compile(r"\s*([A-Za-z]+)\s*(?:=|\s)\s*(.*)")
_LISTEN: Final = "0A"
_SSH_PORT_HEX: Final = "0016"
#: any address, loopback, and IPv4-mapped loopback (32-bit words little-endian) on tcp6
_ANY6: Final = "0" * 32
_LOOP6: Final = ("0" * 24 + "01000000", "0" * 16 + "FFFF0000" + "0100007F")


@dataclass(frozen=True)
class Candidate:
    host: str
    source: str  # loopback | mdns | arp | ssh_config | named
    port: int = 22
    address: str | None = None
    mac: str | None = None
    user: str | None = None
    alias: str | None = None
    note: str | None = None


@dataclass(frozen=True)
class HostSearch:
    candidates: tuple[Candidate, ...]
    skipped: tuple[str, ...]  # what was left out, and why


def _text(value: str | None) -> str | None:
    if value is None or not value or len(value) > MAX_TEXT:
        return None
    return value if value.isascii() and value.isprintable() else None


def _host(value: str | None) -> str | None:
    text = _text(value)
    return text if text is not None and _valid_host(text) else None


def _address(value: str | None) -> str | None:
    text = _text(value)
    if text is None:
        return None
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    return None if "%" in text or address.is_unspecified else str(address)


def _port(value: str | int | None) -> int | None:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if 1 <= number <= 65535 else None


def _read(path: Path, limit: int = MAX_READ) -> str | None:
    try:
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
    except OSError:
        return None
    return None if len(data) > limit else data.decode("ascii", "replace")


def _loopback(proc: Path) -> list[Candidate]:
    for name in ("tcp", "tcp6"):
        for line in (_read(proc / "net" / name, PROC_READ) or "").splitlines()[1:]:
            fields = line.split()
            if len(fields) < 4 or fields[3] != _LISTEN or ":" not in fields[1]:
                continue
            address, _, port = fields[1].partition(":")
            if port.upper() != _SSH_PORT_HEX:
                continue
            address = address.upper()
            local = address == "00000000" or address.endswith("7F") and len(address) == 8
            if name == "tcp6":
                local = address == _ANY6 or address in _LOOP6
            if local:
                return [Candidate("localhost", "loopback", 22, "127.0.0.1")]
    return []


def _arp(proc: Path) -> list[Candidate]:
    rows = []
    for line in (_read(proc / "net" / "arp", PROC_READ) or "").splitlines()[1:]:
        fields = line.split()
        if len(fields) < 4 or fields[2] != "0x2":
            continue
        address, mac = _address(fields[0]), _text(fields[3])
        if address and mac and _MAC.fullmatch(mac):
            rows.append(Candidate(address, "arp", 22, address, mac.lower()))
    return rows


def _mdns(binary: Path, timeout: float) -> list[Candidate]:
    argv = [str(binary), "-t", "-p", "-r", "-k", "_ssh._tcp"]
    try:
        done = subprocess.run(  # noqa: S603 - pinned binary, constant arguments
            argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
            start_new_session=True, check=False, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        )  # fmt: skip
        out = done.stdout
    except subprocess.TimeoutExpired as hung:
        out = hung.stdout or b""  # keep the rows it printed before one resolve hung
    except OSError:
        return []
    rows = []
    for line in out[:MAX_READ].decode("ascii", "replace").splitlines():
        fields = line.split(";")
        if len(fields) < 9 or fields[0] != "=":
            continue
        host, address, port = _host(fields[6]), _address(fields[7]), _port(fields[8])
        if host and address and port:
            rows.append(Candidate(host, "mdns", port, address))
    return rows


def _keyword(line: str) -> tuple[str, str]:
    found = _KEYWORD.match(line)
    return (found.group(1).lower(), found.group(2).strip()) if found else ("", "")


def _exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:
        return True  # cannot tell: report it as unreadable


def _jumps(props: dict[str, str]) -> bool:
    return any(props.get(k, "none").lower() != "none" for k in ("proxyjump", "proxycommand"))


def _config(path: Path) -> tuple[list[Candidate], list[str]]:
    text = _read(path)
    if text is None:
        return [], [f"ssh_config: {path.name} unreadable or too large"] if _exists(path) else []
    found: list[Candidate] = []
    skipped: list[str] = []
    names: list[str] = []
    props: dict[str, str] = {}
    state = {"skip": False, "wild_jump": False}

    def close() -> None:
        # ssh applies a proxy set under Host *, Host *.lab, the global section or Match too
        generic = state["skip"] or not names or not all(_ALIAS.fullmatch(n) for n in names)
        state["wild_jump"] = state["wild_jump"] or (generic and _jumps(props))
        if not state["skip"]:
            found.extend(_block(names, props))

    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, value = _keyword(line)
        if key in ("host", "match"):
            close()
            names, props, state["skip"] = [], {}, key == "match"
            if key == "host":
                names = value.split()
            else:
                skipped.append("ssh_config: Match block skipped")
        elif key == "include":
            state["skip"] = True
            skipped.append("ssh_config: block with Include skipped")
        else:
            props.setdefault(key, value)
    close()
    if state["wild_jump"]:
        found = [replace(c, note=JUMP_NOTE) for c in found]
    return found, skipped


def _block(names: list[str], props: dict[str, str]) -> list[Candidate]:
    jump = _jumps(props)
    user = props.get("user")
    user = _text(user) if user and _USER.fullmatch(user) else None
    port = _port(props.get("port", 22)) or 22
    rows = []
    for alias in names:
        if not _ALIAS.fullmatch(alias) or _text(alias) is None:
            continue
        host = _host(props.get("hostname", alias))
        if host:
            rows.append(
                Candidate(
                    host, "ssh_config", port, None, None, user, alias, JUMP_NOTE if jump else None
                )
            )
    return rows


def find_hosts(
    named: list[str] | None = None,
    *,
    proc: Path = Path("/proc"),
    avahi: Path = AVAHI,
    avahi_timeout: float = AVAHI_TIMEOUT,
    ssh_config: Path | None = None,
) -> HostSearch:
    config, skipped = _config(ssh_config or Path.home() / ".ssh" / "config")
    given = []
    for name in (named or [])[:MAX_NAMED]:
        host = _host(name)
        if host:
            given.append(Candidate(host, "named"))
        else:
            skipped.append("named host refused: not a plain host name or address")
    if len(named or []) > MAX_NAMED:
        skipped.append(f"named hosts cut: only the first {MAX_NAMED} are used")
    lan = {"mdns": _mdns(avahi, avahi_timeout), "arp": _arp(proc)}
    for source, rows in lan.items():
        if len(rows) > MAX_LAN:
            skipped.append(f"{source} candidates cut: only the first {MAX_LAN} are listed")
            lan[source] = rows[:MAX_LAN]
    seen: set[tuple[str, str, str | None, int, str | None]] = set()
    unique = []
    # the person's own hosts first, then this machine, then whatever the LAN advertises
    for c in [*given, *_loopback(proc), *config, *lan["arp"], *lan["mdns"]]:
        key = (c.source, c.host, c.address, c.port, c.alias)
        if key not in seen:
            seen.add(key)
            unique.append(c)
    if len(unique) > MAX_CANDIDATES:
        skipped.append(f"candidates cut: only the first {MAX_CANDIDATES} are listed")
    return HostSearch(tuple(unique[:MAX_CANDIDATES]), tuple(skipped))
