"""SOLUSDEV-326 P6 (ADR-034 amendment 2026-11-15): the `~/.solus/ssh/known_hosts` grammar.

Python only: SSH runs only in the local API, so there is no TypeScript twin and no shared
fixture. The two keys are throwaway PUBLIC keys; their fingerprints are what `ssh-keygen -lf`
printed for them (OpenSSH 9.6p1).
"""

import pytest
from solus_contracts.ssh_known_hosts import (
    KNOWN_HOSTS_MAX_BYTES,
    HostKeyPin,
    KnownHostsError,
    fingerprint,
    format_known_hosts,
    parse_known_hosts,
)

ED = "AAAAC3NzaC1lZDI1NTE5AAAAIB+Ry4Od7kOQPFhw1Fg9A6KJ6LGyfSMQCunE3zfb8PpN"
EC = (
    "AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBHx6gfcy6WFK0rLp9OUQCJGTPaOcw+NCEfZZ"
    "dVnqUrx7U12BkpMx8jMMqxwS6rT3yEMQy2/zWBX5CBLmVTy1/M8="
)
A = "0b6f1c2e-3d4a-4b5c-8d9e-0f1a2b3c4d5e"
B = "1b6f1c2e-3d4a-4b5c-8d9e-0f1a2b3c4d5e"
GOOD = f"{A} ssh-ed25519 {ED}\n{B} ecdsa-sha2-nistp256 {EC}\n"


def test_pins_round_trip_and_fingerprint_like_ssh_keygen() -> None:
    pins = parse_known_hosts(GOOD.encode())
    assert format_known_hosts(reversed(list(pins.values()))) == GOOD.encode()
    assert fingerprint(ED) == "SHA256:a7QVqQJ0asocsRtIO+xrhlTxmUkjQHw7OtA5y3qy8lM"
    assert fingerprint(EC) == "SHA256:ZXw90sDsDmJS4g46E/0fhPIEugZuLz1PKjB1bNO4k08"
    assert parse_known_hosts(b"") == {}


@pytest.mark.parametrize(
    "text",
    [
        f"|1|c2FsdA==|aGFzaA== ssh-ed25519 {ED}\n",  # hashed host
        f"* ssh-ed25519 {ED}\n",  # wildcard
        f"@cert-authority {A} ssh-ed25519 {ED}\n",  # marker
        f"@revoked {A} ssh-ed25519 {ED}\n",
        f"[{A}]:22 ssh-ed25519 {ED}\n",  # port form
        f"{A},{B} ssh-ed25519 {ED}\n",  # host list
        f"robot.local ssh-ed25519 {ED}\n",  # a hostname, not a brain id
        f"{A.upper()} ssh-ed25519 {ED}\n",
        f"# pinned by Solus\n{A} ssh-ed25519 {ED}\n",
        f"\n{A} ssh-ed25519 {ED}\n",
        f"{A} ssh-ed25519 {ED}\r\n",
        f"{A}\tssh-ed25519 {ED}\n",
        f"{A} ssh-ed25519 {ED} root@robot\n",  # trailing comment
        f"{A} ssh-ed25519 {ED}",  # no final newline
        f"{A} ssh-ed25519 {ED}\n{A} ecdsa-sha2-nistp256 {EC}\n",  # pinned twice
        f"{A} ssh-dss {ED}\n",
        f"{A} ssh-ed25519-cert-v01@openssh.com {ED}\n",
        f"{A} ssh-ed25519 {EC}\n",  # type and blob disagree
        f"{A} ecdsa-sha2-nistp256 {EC[:-2]}9=\n",  # non-canonical base64 of the same bytes
        f"{A} ssh-ed25519 {ED[:-8]}\n",  # truncated blob
        f"{A} ssh-ed25519 {ED}é\n",
    ],
)
def test_one_bad_line_makes_the_whole_file_unreadable(text: str) -> None:
    with pytest.raises(KnownHostsError) as caught:
        parse_known_hosts((GOOD + text).encode())
    assert ED not in str(caught.value) and EC not in str(caught.value)


def test_bounds() -> None:
    with pytest.raises(KnownHostsError):
        parse_known_hosts(b"x" * (KNOWN_HOSTS_MAX_BYTES + 1))
    lines = "".join(f"{i:08x}-3d4a-4b5c-8d9e-0f1a2b3c4d5e ssh-ed25519 {ED}\n" for i in range(257))
    with pytest.raises(KnownHostsError):
        parse_known_hosts(lines.encode())
    with pytest.raises(KnownHostsError):
        HostKeyPin(A, "ssh-ed25519", EC)
