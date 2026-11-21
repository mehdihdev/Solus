"""Why a robot computer could not be used: the outcome codes and their fixed Solus sentences
(split out of host.py, SOLUSDEV-326 P6 phase review; a pure move)."""

from __future__ import annotations

from typing import Final

_SENTENCES: Final = {
    "host_keys_unreadable": "Solus cannot read its saved robot host keys, so it connects to "
    "no robot computer.",
    "host_key_changed": "The robot computer's host key is not the one you trusted, so Solus "
    "stopped.",
    "auth_refused": "The robot computer refused the login; check that your SSH key is loaded "
    "in your SSH agent.",
    "too_many_keys": "The robot computer refused the login after too many SSH keys were offered.",
    "unreachable": "Solus could not reach the robot computer over SSH.",
    "agent_missing": "The Solus helper is not installed on the robot computer yet.",
    "agent_mismatch": "The Solus helper on the robot computer is not the expected version.",
    "busy": "That device is in use by another program on the robot computer.",
    "not_found": "That file, folder or device is not on the robot computer.",
    "refused": "The robot computer refused the request.",
    "protocol": "The Solus helper on the robot computer answered unexpectedly, so Solus closed "
    "the connection.",
    "timeout": "The robot computer took too long to answer.",
}
#: ssh.py's outcome codes that have no outcome of their own here.
_SSH_OUTCOME: Final = {
    "ssh_failed": "unreachable",
    "ssh_unavailable": "unreachable",
    "no_host_key": "unreachable",
    "cancelled": "timeout",
    "not_pinned": "refused",
    "pin_conflict": "refused",
    "too_many_pins": "refused",
}
_NOT_FOUND: Final = frozenset({"enoent", "enotdir", "not_listed"})


class RemoteHostError(Exception):
    """Why a robot computer could not be used: an `outcome` and a fixed Solus sentence. Never
    ssh's stderr, a path or a user name."""

    def __init__(self, outcome: str) -> None:
        if outcome not in _SENTENCES:
            raise ValueError("unknown host outcome")
        super().__init__(_SENTENCES[outcome])
        self.outcome = outcome


def ssh_error(code: str) -> RemoteHostError:
    """The RemoteHostError for an ssh.py / host_keys.py outcome code."""
    return RemoteHostError(_SSH_OUTCOME.get(code, code))


def relay_refusal(code: str) -> RemoteHostError:
    if code == "busy":
        return RemoteHostError("busy")
    return RemoteHostError("not_found" if code in _NOT_FOUND else "refused")


def bad() -> RemoteHostError:
    return RemoteHostError("protocol")
