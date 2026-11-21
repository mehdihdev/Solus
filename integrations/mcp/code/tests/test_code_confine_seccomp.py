"""The confined helper's seccomp filter (docs/api/code-command-execution.md §3.1): a request_key
upcall runs keyutils' helper as root in the host's namespaces and would hand a confined process
the host's DNS, so add_key, request_key and keyctl answer EPERM, any other architecture is
killed, and everything else is allowed. Confined runs only."""

import errno
import json
import os
from pathlib import Path
from typing import Any

import pytest

from code_paths import overlay_module  # isort: skip
from sandbox_fixture import pinned_sandbox_probe, test_writable_roots  # noqa: F401  # isort: skip
from sandbox_fixture import skip_or_fail  # isort: skip

landlock = overlay_module("landlock_exec")
confine = overlay_module("confine")
execute = overlay_module("execute")
plan = overlay_module("plan")
sandbox = overlay_module("sandbox")

KILL = 0x80000000
ERRNO_EPERM = 0x00050000 | errno.EPERM
ALLOW = 0x7FFF0000
KEYS = {"aarch64": (217, 218, 219), "x86_64": (248, 249, 250)}
ARCH = {"aarch64": 0xC00000B7, "x86_64": 0xC000003E}
OTHER_ARCH = 0x40000028  # AUDIT_ARCH_ARM: the 32-bit compatibility personality
OPEN_CALL = 56  # an ordinary call on both machines


def run_filter(program: list[tuple[int, int, int, int]], arch: int, nr: int) -> int:
    """A classic-BPF evaluator for the instructions the filter uses (LD abs, JEQ, JGE, RET)."""
    data, acc, pc = {0: nr, 4: arch}, 0, 0
    while True:
        code, jump_true, jump_false, k = program[pc]
        pc += 1
        if code == 0x20:
            acc = data[k]
        elif code in (0x15, 0x35):
            hit = acc == k if code == 0x15 else acc >= k
            pc += jump_true if hit else jump_false
        elif code == 0x06:
            return k
        else:  # pragma: no cover - an instruction the evaluator does not know
            raise AssertionError(code)


@pytest.mark.parametrize("machine", sorted(KEYS))
def test_the_program_blocks_the_key_calls_and_nothing_else(machine: str) -> None:
    program = landlock.seccomp_program(machine)
    arch = ARCH[machine]
    for nr in KEYS[machine]:
        assert run_filter(program, arch, nr) == ERRNO_EPERM
    for nr in (0, OPEN_CALL, 93, 221, KEYS[machine][0] - 1, KEYS[machine][2] + 1, 1000):
        assert run_filter(program, arch, nr) == ALLOW
    assert run_filter(program, OTHER_ARCH, OPEN_CALL) == KILL
    assert run_filter(program, OTHER_ARCH, KEYS[machine][0]) == KILL
    assert run_filter(program, arch ^ 1, OPEN_CALL) == KILL


def test_x32_calls_are_killed_on_x86_64() -> None:
    program = landlock.seccomp_program("x86_64")
    assert run_filter(program, ARCH["x86_64"], 0x40000000 | 250) == KILL
    assert run_filter(program, ARCH["x86_64"], 0x40000000) == KILL


def test_a_machine_without_numbers_is_refused() -> None:
    with pytest.raises(OSError, match="seccomp"):
        landlock.seccomp_program("riscv64")


HOME_ARGS = ["--home", "/home/u"]


class _Syscalls:
    def abi(self) -> int:
        return 3

    def no_new_privs(self) -> None:
        pass

    def create_ruleset(self, handled: int, scoped: int) -> int:
        return 7

    def add_rule(self, ruleset_fd: int, allowed: int, parent_fd: int) -> None:
        pass

    def restrict_self(self, ruleset_fd: int) -> None:
        pass


def _main(argv: list[str], filter_installer: Any) -> tuple[int, list[str]]:
    order: list[str] = []

    def seccomp() -> None:
        order.append("seccomp")
        filter_installer()

    code = landlock.main(
        argv,
        landlock=landlock.Landlock(_Syscalls()),
        execve=lambda *_args: order.append("exec"),
        detach=lambda: order.append("detach"),
        seccomp=seccomp,
    )
    return code, order


def test_the_filter_goes_in_after_the_keyring_and_right_before_the_exec() -> None:
    code, order = _main(["--new-session-keyring", *HOME_ARGS, "--", "/bin/true"], lambda: None)
    assert code == 0 and order == ["detach", "seccomp", "exec"]


def test_a_filter_that_cannot_be_installed_refuses_the_exec() -> None:
    def failing() -> None:
        raise OSError(errno.EINVAL, "seccomp: Invalid argument")

    code, order = _main(["--new-session-keyring", *HOME_ARGS, "--", "/bin/true"], failing)
    assert code == landlock.EXIT_REFUSED and "exec" not in order


def test_an_approved_run_installs_no_filter() -> None:
    code, order = _main([*HOME_ARGS, "--", "/bin/true"], lambda: None)
    assert code == 0 and order == ["exec"]


# --- the real kernel -----------------------------------------------------------------

PROBE = (
    "import ctypes, errno, json, subprocess, sys\n"
    "libc = ctypes.CDLL(None, use_errno=True)\n"
    "libc.syscall.restype = ctypes.c_long\n"
    "add, request, keyctl = (int(n) for n in sys.argv[1].split(','))\n"
    "def err(result):\n"
    "    return errno.errorcode.get(ctypes.get_errno()) if result < 0 else 'ok'\n"
    "out = {\n"
    "  'request_key': err(libc.syscall(request, b'dns_resolver', b'localhost', b'', -2)),\n"
    "  'keyctl': err(libc.syscall(keyctl, 0, -3, 0)),\n"
    "  'add_key': err(libc.syscall(add, b'user', b'n', b'x', ctypes.c_size_t(1), -3)),\n"
    "  'ls': subprocess.run(['/usr/bin/ls', '/'], capture_output=True).returncode,\n"
    "}\n"
    "print(json.dumps(out))\n"
)


@pytest.fixture
def bwrap() -> None:
    reason = confine.bwrap_unavailable()
    if reason is not None:
        skip_or_fail(f"no bubblewrap confinement on this machine: {reason}")


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    root = tmp_path / "ws"
    root.mkdir()
    return root.resolve()


def _probe(root: Path, *, confined: bool) -> dict[str, Any]:
    machine = os.uname().machine
    if machine not in KEYS:
        pytest.skip("no key syscall numbers for this machine")
    planned = plan.Plan(
        action="exec",
        ok=True,
        argv=["/usr/bin/python3", "-c", PROBE, ",".join(map(str, KEYS[machine]))],
        sandbox=sandbox.probe()[0],
        confine=confined,
        timeout_seconds=30,
    )
    result = execute.execute_plan(root, planned)
    assert result["ok"] is True, result
    seen: dict[str, Any] = json.loads(result["stdout_tail"])
    return seen


@pytest.mark.real_sandbox
def test_real_a_confined_command_cannot_use_the_key_calls(ws: Path, bwrap: None) -> None:
    seen = _probe(ws, confined=True)
    assert seen == {"request_key": "EPERM", "keyctl": "EPERM", "add_key": "EPERM", "ls": 0}


@pytest.mark.real_sandbox
def test_real_a_confined_run_has_a_filter_and_an_approved_one_has_none(
    ws: Path, bwrap: None
) -> None:
    """Read /proc/self/status (no key call: those would touch the runner's own keyring)."""
    for confined, mode in ((True, "2"), (False, "0")):
        planned = plan.Plan(
            action="exec",
            ok=True,
            argv=["/usr/bin/grep", "^Seccomp:", "/proc/self/status"],
            sandbox=sandbox.probe()[0],
            confine=confined,
            timeout_seconds=30,
        )
        result = execute.execute_plan(ws, planned)
        assert result["ok"] is True, result
        assert result["stdout_tail"].split()[-1] == mode
