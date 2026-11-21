"""SOLUSDEV-326 — what the Linux sandbox leaves a command on a device node
(docs/api/code-command-execution.md §3): the serial residual per Landlock ABI and the
REAL Landlock behaviour, proven on a pseudo-terminal — never a serial node."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from code_paths import overlay_module  # isort: skip
from sandbox_fixture import pinned_sandbox_probe, test_writable_roots  # noqa: F401  # isort: skip

sandbox = overlay_module("sandbox")

OPEN_GAP = "serial ports: a read-only open resets an auto-reset board and reads its bytes"
HANGUP_GAP = "serial ports: a command exiting with a port as controlling terminal hangs it up"
IOCTL_GAP = "serial ports: ioctls on a read-only open inject bytes, stop output and lock others out"
HOLD_GAP = (
    "serial ports: a held read-only open or its flock keeps Live Bench and uploads off the port"
)
IPC_GAP = "user-session IPC (systemd/D-Bus, docker, tmux) not blocked: starts unsandboxed processes"


def test_linux_limitations_name_the_serial_residual_per_abi() -> None:
    """SOLUSDEV-326 P5-T5b: from ABI 5 device ioctls are refused, which leaves the
    read-only open, the lock-out by holding it (or its flock, which is no ioctl) and
    the controlling-terminal hang-up; below 5 the ioctl entry stays. One short card
    row each."""
    for abi in (1, 4, 5, 6, 8):
        gaps = [g for g in sandbox.limitations(f"landlock-abi{abi}") if g.startswith("serial")]
        ioctl = [IOCTL_GAP] if abi < 5 else []
        assert gaps == [OPEN_GAP, HOLD_GAP, *ioctl, HANGUP_GAP]
        assert all(len(gap) <= 90 for gap in gaps)
    assert not any("serial" in gap for gap in sandbox.limitations("sandbox-exec"))


def test_linux_limitations_name_the_user_session_ipc_escape_on_every_abi() -> None:
    """Landlock does not confine a connect to the user bus, the docker socket or a tmux
    server, and each of them starts processes outside the sandbox — so no serial row
    may read as a boundary. The row stays until the helper hides those sockets."""
    assert len(IPC_GAP) <= 90
    for abi in (1, 4, 5, 6, 8):
        assert IPC_GAP in sandbox.limitations(f"landlock-abi{abi}")
    assert "launchd job submission not blocked" in sandbox.limitations("sandbox-exec")


def _landlock_abi() -> int:
    kind = sandbox.probe()[0] or ""
    tail = kind.rsplit("abi", 1)[-1]
    return int(tail) if kind.startswith("landlock") and tail.isdigit() else 0


#: Linux asm-generic request numbers (x86_64 and aarch64); `termios` lacks TIOCSBRK.
DEVICE_IOCTLS = {
    "TCGETS": 0x5401,
    "TCSETS": 0x5402,
    "TCXONC": 0x540A,
    "TIOCEXCL": 0x540C,
    "TIOCSCTTY": 0x540E,
    "TIOCSTI": 0x5412,
    "TIOCMSET": 0x5418,
    "TIOCSBRK": 0x5427,
}
IOCTL_PROBE = (
    "import errno, fcntl, os, sys\n"
    "fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOCTTY)\n"
    "print('opened')\n"
    f"for name, request in {sorted(DEVICE_IOCTLS.items())!r}:\n"
    "    try:\n"
    "        fcntl.ioctl(fd, request, b'!' * 64)\n"
    "        print(name, 'accepted')\n"
    "    except OSError as exc:\n"
    "        print(name, errno.errorcode[exc.errno])\n"
    "print('null-is-a-tty', open('/dev/null').isatty())\n"
)


def _run_device_probe(tmp_path: Path, code: str, *args: str) -> "subprocess.CompletedProcess[str]":
    workspace, home = tmp_path / "ws", tmp_path / "home"
    workspace.mkdir()
    home.mkdir()
    argv = sandbox.wrap(
        sandbox.probe()[0],
        [sys.executable, "-c", code, *args],
        workspace=workspace,
        home=home,
        tmpdir=workspace,
    )
    return subprocess.run(  # noqa: S603 - the sandbox's own argv
        argv,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        start_new_session=True,
    )


@pytest.mark.real_sandbox
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Landlock is Linux-only")
def test_real_landlock_refuses_every_ioctl_on_a_device_opened_after_restriction(
    tmp_path: Path,
) -> None:
    """A pseudo-terminal stands in for a serial node (never a real one). On ABI >= 5 the
    read-only open still succeeds (the recorded residual) and every ioctl on it is
    refused before the terminal driver sees it: no line-settings change (TCSETS), no
    flow-control byte or output stop (TCXONC), no modem lines (TIOCMSET), no break, no
    exclusive lock-out, no injected input (TIOCSTI), no controlling terminal (TIOCSCTTY)."""
    import termios

    if _landlock_abi() < 5:
        pytest.skip("device ioctls are handled from Landlock ABI 5")
    master, slave = os.openpty()
    try:
        before = termios.tcgetattr(slave)
        done = _run_device_probe(tmp_path, IOCTL_PROBE, os.ttyname(slave))
        lines = done.stdout.splitlines()
        assert lines[0] == "opened" and lines[-1] == "null-is-a-tty False", done.stderr
        refused = dict(line.split() for line in lines[1:-1])
        assert set(refused) == set(DEVICE_IOCTLS)
        assert set(refused.values()) <= {"EACCES", "EPERM"}, refused
        os.set_blocking(master, False)
        with pytest.raises(BlockingIOError):
            os.read(master, 64)
        assert termios.tcgetattr(slave) == before
        # Not exclusive: this unprivileged process can still open it.
        os.close(os.open(os.ttyname(slave), os.O_RDWR | os.O_NOCTTY))
    finally:
        os.close(master)
        os.close(slave)


HOLD_PROBE = (
    "import fcntl, os, sys\n"
    "fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOCTTY)\n"
    "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
    "print('locked', flush=True)\n"
    "sys.stdin.read()\n"
)


@pytest.mark.real_sandbox
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Landlock is Linux-only")
def test_real_landlock_does_not_stop_a_read_only_holder_locking_others_out(
    tmp_path: Path,
) -> None:
    """The residual HOLD_GAP records, on a pseudo-terminal (never a serial node): flock
    is not an ioctl and Landlock does not mediate it, so on every ABI a sandboxed
    command's read-only open takes the exclusive lock the serial owners use (pyserial
    `exclusive=True`) — a read-write opener outside is 'busy' until the command ends."""
    import fcntl

    workspace, home = tmp_path / "ws", tmp_path / "home"
    workspace.mkdir()
    home.mkdir()
    master, slave = os.openpty()
    argv = sandbox.wrap(
        sandbox.probe()[0],
        [sys.executable, "-c", HOLD_PROBE, os.ttyname(slave)],
        workspace=workspace,
        home=home,
        tmpdir=workspace,
    )
    holder = subprocess.Popen(  # noqa: S603 - the sandbox's own argv
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        assert holder.stdout is not None and holder.stderr is not None
        assert holder.stdout.readline() == "locked\n", holder.stderr.read()
        owner = os.open(os.ttyname(slave), os.O_RDWR | os.O_NOCTTY)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            holder.communicate("", timeout=30)
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)  # released with the command
        finally:
            os.close(owner)
    finally:
        holder.kill()
        holder.wait(timeout=30)
        os.close(master)
        os.close(slave)


@pytest.mark.real_sandbox
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Landlock is Linux-only")
def test_real_landlock_keeps_the_ioctls_of_the_inherited_terminal(tmp_path: Path) -> None:
    """Descriptors opened before restriction are not checked: a process_start program
    (spawned exactly as the server does, the pty slave as fds 0-2) still sees a terminal,
    reads its window size and switches it to raw mode and back."""
    import time

    process_os = overlay_module("process_os")
    workspace, home = tmp_path / "ws", tmp_path / "home"
    workspace.mkdir()
    home.mkdir()
    code = (
        "import os, termios, tty\n"
        "saved = termios.tcgetattr(0)\n"
        "tty.setraw(0)\n"
        "termios.tcsetattr(0, termios.TCSANOW, saved)\n"
        "print(os.isatty(0), os.isatty(1), os.isatty(2), os.get_terminal_size(1), flush=True)\n"
    )
    argv = sandbox.wrap(
        sandbox.probe()[0],
        [sys.executable, "-c", code],
        workspace=workspace,
        home=home,
        tmpdir=workspace,
    )
    child, master = process_os.default_pty_spawn(argv, workspace, {"PATH": "/usr/bin:/bin"})
    received = b""
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and b"\n" not in received:
            try:
                received += os.read(master, 4096)
            except BlockingIOError:
                time.sleep(0.02)
            except OSError:
                break
        child.wait(timeout=20)
    finally:
        os.close(master)
    assert b"True True True os.terminal_size(columns=120, lines=24)" in received, received


@pytest.mark.real_sandbox
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Landlock is Linux-only")
def test_real_landlock_gives_no_write_handle_on_an_ungranted_character_device(
    tmp_path: Path,
) -> None:
    """A pseudo-terminal stands in for a serial node (never a real one): like
    /dev/ttyUSB0 it is a character device outside the grants. Spawned as
    execute._spawn does (a session leader with no controlling terminal): both write
    opens are refused; the read-only open (the recorded residual) makes the device
    the controlling terminal, and /dev/tty must not reopen it for writing."""
    kind = sandbox.probe()[0]
    workspace, home = tmp_path / "ws", tmp_path / "home"
    workspace.mkdir()
    home.mkdir()
    master, slave = os.openpty()
    try:
        code = (
            "import os, sys\n"
            "for flag in (os.O_RDWR, os.O_WRONLY):\n"
            "    try:\n"
            "        os.close(os.open(sys.argv[1], flag | os.O_NOCTTY))\n"
            "        print('opened')\n"
            "    except PermissionError:\n"
            "        print('denied')\n"
            "held = os.open(sys.argv[1], os.O_RDONLY)\n"  # no O_NOCTTY: becomes the ctty
            "print('opened')\n"
            "try:\n"
            "    os.write(os.open('/dev/tty', os.O_RDWR), b'reached the port')\n"
            "    print('tty-opened')\n"
            "except PermissionError:\n"
            "    print('tty-denied')\n"
        )
        argv = sandbox.wrap(
            kind,
            [sys.executable, "-c", code, os.ttyname(slave)],
            workspace=workspace,
            home=home,
            tmpdir=workspace,
        )
        done = subprocess.run(  # noqa: S603 - the sandbox's own argv
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            start_new_session=True,
        )
        os.set_blocking(master, False)
        with pytest.raises(BlockingIOError):
            os.read(master, 64)
    finally:
        os.close(master)
        os.close(slave)
    assert done.stdout.split() == ["denied", "denied", "opened", "tty-denied"], done.stderr
