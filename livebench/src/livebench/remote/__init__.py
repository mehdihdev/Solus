"""Robot-computer (SSH) facade, FROZEN for the API (reached only as `local.hosts()`).

Every function BLOCKS (the API calls it through asyncio.to_thread) and takes `home` (None is
Path.home()). `target` is {brain_id, host, user, port}; a malformed one is HostError("refused").
Every failure is a HostError: an `outcome` and a fixed Solus sentence, never ssh's stderr.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from solus_contracts.ssh_known_hosts import HostKeyPin, fingerprint

from livebench.deploy.host_keys import HostError as SshError
from livebench.deploy.host_keys import pin_host, pinned_line
from livebench.deploy.ssh import HostTarget, SshRunner
from livebench.deploy.ssh_discovery import find_hosts as _find_hosts
from livebench.deploy.ssh_survey import (
    RosEnv,
    parse_state,
    parse_survey,
    restart_payload,
    script,
    state_payload,
)
from livebench.remote import host as _host
from livebench.remote.host import RemoteHost
from livebench.remote.host import RemoteHostError as HostError

log = logging.getLogger(__name__)

__all__ = [
    "HostError",
    "RemoteHost",
    "close_all",
    "find_hosts",
    "host",
    "install_agent",
    "pin",
    "pinned",
    "probe",
    "restart_unit",
    "scan_key",
    "survey",
    "unit_state",
]

Target = dict[str, Any]
_SH = ["/bin/sh", "-s"]
_hosts: dict[str, tuple[RemoteHost, tuple[Any, ...]]] = {}
_hosts_lock = threading.Lock()


def _home(home: Path | None) -> Path:
    return home or Path.home()


def _target(target: Target) -> HostTarget:
    try:
        return HostTarget(
            brain_id=target["brain_id"],
            host=target["host"],
            user=target["user"],
            port=target["port"],
        )
    except (KeyError, TypeError, ValueError):
        raise HostError("refused") from None


def _run(target: Target, fingerprint: str, stdin: bytes, home: Path | None) -> tuple[int, bytes]:
    """`/bin/sh -s` on the robot with `stdin` as its script."""
    runner = SshRunner(home=_home(home))
    try:
        return runner.run(_target(target), _SH, expected_fingerprint=fingerprint, stdin=stdin)
    except SshError as error:
        raise _host.ssh_error(error.code) from None


def find_hosts(*, named: str | None, home: Path | None = None) -> list[dict[str, Any]]:
    config = _home(home) / ".ssh" / "config"
    found = _find_hosts([named] if named else None, ssh_config=config)
    return [
        {
            "source": c.source,
            "host": c.host,
            "user": c.user,
            "port": c.port,
            "label": c.alias or c.host,
            "address": c.address,
            "note": c.note,
        }
        for c in found.candidates
    ]


def scan_key(host: str, port: int, *, home: Path | None = None) -> dict[str, str]:
    try:
        key_type, key = SshRunner(home=_home(home)).keyscan(host, port)
    except SshError as error:
        raise _host.ssh_error(error.code) from None
    except ValueError:
        raise HostError("refused") from None
    return {"key_type": key_type, "key": key, "fingerprint": fingerprint(key)}


def pinned(brain_id: str, *, home: Path | None = None) -> dict[str, str] | None:
    try:
        found = pinned_line(_home(home), brain_id)
    except SshError as error:
        raise _host.ssh_error(error.code) from None
    return (
        None
        if found is None
        else {"key_type": found.key_type, "fingerprint": fingerprint(found.key)}
    )


def pin(
    brain_id: str, key_type: str, key: str, *, replaces: str | None, home: Path | None = None
) -> None:
    """Add the pin an approved card names. A brain id names one key for life (Q2 revision), so
    `replaces` is accepted for the frozen shape and changes nothing: another key there refuses."""
    try:
        pin_host(_home(home), HostKeyPin(brain_id, key_type, key))
    except SshError as error:
        raise _host.ssh_error(error.code) from None
    except ValueError:
        raise HostError("refused") from None


def probe(target: Target, fingerprint: str, *, home: Path | None = None) -> None:
    """Connect once with the pinned key and run nothing but `exit 0`."""
    code, _ = _run(target, fingerprint, b"exit 0\n", home)
    if code != 0:
        raise HostError("refused")


def survey(
    target: Target,
    fingerprint: str,
    items: list[str],
    ros: dict[str, Any],
    *,
    home: Path | None = None,
) -> dict[str, Any]:
    try:
        text = script(items, RosEnv(ros.get("domain_id"), ros.get("rmw"), ros.get("distro")))
    except (ValueError, AttributeError):
        raise HostError("refused") from None
    _, out = _run(target, fingerprint, text.encode(), home)
    return parse_survey(out, items)


def install_agent(target: Target, fingerprint: str, *, home: Path | None = None) -> dict[str, Any]:
    return host(target, fingerprint, home=home).install_agent()


def host(target: Target, fingerprint: str, *, home: Path | None = None) -> RemoteHost:
    """The one RemoteHost of this brain id in this process (replaced when its target, key or
    home changed, the old one closed)."""
    checked = _target(target)
    ident = (checked, fingerprint, _home(home))
    with _hosts_lock:
        held = _hosts.get(checked.brain_id)
        if held is not None and held[1] == ident:
            return held[0]
        made = RemoteHost(checked, fingerprint, home=_home(home))
        _hosts[checked.brain_id] = (made, ident)
    if held is not None:
        _closed(held[0].retire, checked.brain_id)  # outside the lock: never blocks other brains
    return made


def _closed(close: Callable[[], None], brain_id: str) -> None:
    """Run one host's teardown; a failure is logged, never raised: the caller's own work (the
    other hosts of a shutdown, the replacement for a new key) goes on."""
    try:
        close()
    except Exception:  # noqa: BLE001 — teardown must not strand what follows it
        log.warning("closing a robot computer's relay failed brain=%s", brain_id, exc_info=True)


def close_all() -> None:
    """Close every host's relay (shutdown, tests)."""
    with _hosts_lock:
        held = list(_hosts.items())
        _hosts.clear()
    for brain_id, (made, _) in held:
        _closed(made.close, brain_id)


def restart_unit(
    target: Target, fingerprint: str, unit: str, *, home: Path | None = None
) -> dict[str, Any]:
    """`systemctl --user restart` of one unit, then its state and last log lines."""
    try:
        restart, state = restart_payload(unit), state_payload(unit, user=True)
    except ValueError:
        raise HostError("refused") from None
    code, _ = _run(target, fingerprint, restart, home)
    _, out = _run(target, fingerprint, state, home)
    active, log = parse_state(out)
    return {"exit": code, "active": active, "log": log}


def unit_state(
    target: Target, fingerprint: str, unit: str, scope: str, *, home: Path | None = None
) -> dict[str, Any]:
    if scope not in ("user", "system"):
        raise HostError("refused")
    try:
        payload = state_payload(unit, user=scope == "user")
    except ValueError:
        raise HostError("refused") from None
    _, out = _run(target, fingerprint, payload, home)
    active, log = parse_state(out)
    return {"active": active, "log": log}
