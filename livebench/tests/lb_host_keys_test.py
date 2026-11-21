"""Solus's own `~/.solus/ssh/known_hosts` (P6-T2): fail-closed reads, one add-only write."""

import stat
from pathlib import Path

import pytest
from livebench.deploy.host_keys import HostError, pin_host, pinned_line, read_pins
from solus_contracts.ssh_known_hosts import HostKeyPin

ED = "AAAAC3NzaC1lZDI1NTE5AAAAIB+Ry4Od7kOQPFhw1Fg9A6KJ6LGyfSMQCunE3zfb8PpN"
EC = (
    "AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBHx6gfcy6WFK0rLp9OUQCJGTPaOcw+NCEfZZ"
    "dVnqUrx7U12BkpMx8jMMqxwS6rT3yEMQy2/zWBX5CBLmVTy1/M8="
)
A = "0b6f1c2e-3d4a-4b5c-8d9e-0f1a2b3c4d5e"
B = "1" + A[1:]


def test_first_pin_modes_and_add_only(tmp_path: Path) -> None:
    assert read_pins(tmp_path) == {} and pinned_line(tmp_path, A) is None
    pin_host(tmp_path, HostKeyPin(A, "ssh-ed25519", ED))
    f = tmp_path / ".solus/ssh/known_hosts"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert stat.S_IMODE(f.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(f.parent.parent.stat().st_mode) == 0o700
    assert f.read_text() == f"{A} ssh-ed25519 {ED}\n"
    with pytest.raises(HostError) as conflict:  # a brain id names one key for life
        pin_host(tmp_path, HostKeyPin(A, "ecdsa-sha2-nistp256", EC))
    assert conflict.value.code == "pin_conflict"
    assert f.read_text() == f"{A} ssh-ed25519 {ED}\n"
    before = f.stat().st_ino
    pin_host(tmp_path, HostKeyPin(A, "ssh-ed25519", ED))  # the same card approved twice
    assert f.stat().st_ino == before  # wrote nothing
    pin_host(tmp_path, HostKeyPin(B, "ecdsa-sha2-nistp256", EC))  # a new key is a new computer
    assert {a: p.key for a, p in read_pins(tmp_path).items()} == {A: ED, B: EC}
    assert pinned_line(tmp_path, B) == HostKeyPin(B, "ecdsa-sha2-nistp256", EC)
    assert sorted(p.name for p in f.parent.iterdir()) == ["known_hosts"]


@pytest.mark.parametrize("damage", ["loose file", "loose dir", "symlink", "bad line"])
def test_fail_closed_and_never_repaired(tmp_path: Path, damage: str) -> None:
    pin_host(tmp_path, HostKeyPin(A, "ssh-ed25519", ED))
    f = tmp_path / ".solus/ssh/known_hosts"
    if damage == "loose file":
        f.chmod(0o644)
    elif damage == "loose dir":
        f.parent.chmod(0o755)
    elif damage == "symlink":
        real = tmp_path / "elsewhere"
        real.write_bytes(f.read_bytes())
        real.chmod(0o600)
        f.unlink()
        f.symlink_to(real)
    else:
        f.write_text(f"{A} ssh-ed25519 {ED} comment\n")
    before = f.read_bytes() if damage != "symlink" else None
    for read in (lambda: read_pins(tmp_path), lambda: pinned_line(tmp_path, A)):
        with pytest.raises(HostError) as unreadable:
            read()
        assert unreadable.value.code == "host_keys_unreadable"
    if damage in ("loose file", "loose dir", "symlink", "bad line"):
        with pytest.raises(HostError):  # the writer refuses too: nothing is repaired
            pin_host(tmp_path, HostKeyPin(B, "ecdsa-sha2-nistp256", EC))
        if before is not None:
            assert f.read_bytes() == before


def test_a_257th_pin_has_its_own_code_and_changes_nothing(tmp_path: Path) -> None:
    pins = [HostKeyPin(f"00000000-0000-4000-8000-{n:012x}", "ssh-ed25519", ED) for n in range(256)]
    for pin in pins:
        pin_host(tmp_path, pin)
    f = tmp_path / ".solus/ssh/known_hosts"
    before = f.read_bytes()
    with pytest.raises(HostError) as full:
        pin_host(tmp_path, HostKeyPin(A, "ssh-ed25519", ED))
    assert full.value.code == "too_many_pins" and f.read_bytes() == before
