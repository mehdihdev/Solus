"""SOLUSDEV-330 P6-28 (P6C spec 1.2 to 1.5, 1.8): the converter child's cage.

Never caged here: `confine` runs in this process only with a fake libc (an autouse fixture makes
the real one unreachable), and every real cage is put on by a child process a test started (argv
only, its own timeout). Four parts: (a) the Landlock rules, pure; (b) `confine`'s steps with fakes;
(c) the hostile self-test through the real child, row by row of 1.8's table (each try harmless even
where the cage failed: a create only under `tmp_path`, files outside opened read-only and closed);
(d) a caged conversion gives the very bytes an uncaged one does, a refusal included, and a `.db3`
whose page sort spills to a temporary file converts under the cage."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import pwd
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from PIL import Image
from solus_api.livebench import child_cage as cg
from solus_api.livebench.recordings import convert_cage as ck
from solus_api.livebench.recordings import convert_child as cc
from solus_api.livebench.recordings import converter as cv
from solus_api.livebench.recordings import import_types as it

_TCK_FIXTURES = Path(__file__).parent / "fixtures" / "recordings"
_TCK_REPO = Path(__file__).resolve().parents[3]
_TCK_TIMEOUT_S = 120
_TCK_RUN = UUID("6c0a2e5b-28d1-4c7e-9f3a-5b1d2e8f4a60")
_TCK_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
_TCK_READ = cg.CAGE_READ | cg.CAGE_READ_DIR
_TCK_WRITE = _TCK_READ | cg.CAGE_WRITE | cg.CAGE_MAKE_REG | cg.CAGE_REMOVE_FILE | cg.CAGE_TRUNCATE
_TCK_CLEAN = "CapInh:\t0\nCapPrm:\t0\nCapEff:\t0\nCapAmb:\t0\n"
_TCK_SELFTEST = "selftest.json"
# ruling D (2026-11-23): the operator's opt-in to convert on a kernel without Landlock, and the
# allowance the parent then hands its child (the same name, in the environment it builds)
_TCK_ALLOWANCE = "SOLUS_CONVERTER_WITHOUT_LANDLOCK"
# a parent for the child: it makes itself non-dumpable when told, then runs the child's argv
_TCK_HELPER = (
    "import ctypes, subprocess, sys\n"
    "if sys.argv[1] == 'guarded':\n"
    "    assert ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0) == 0\n"
    "done = subprocess.run(sys.argv[2:], stdin=subprocess.DEVNULL, timeout=100, check=False)\n"
    "sys.exit(done.returncode)\n"
)


def _tck_lsm() -> str:
    try:
        return Path("/sys/kernel/security/lsm").read_text()
    except OSError:
        return ""


def _tck_has_seccomp() -> bool:
    try:
        return "Seccomp:" in Path("/proc/self/status").read_text()
    except OSError:
        return False


_TCK_CAGED = pytest.mark.skipif(
    sys.platform != "linux" or not _tck_has_seccomp() or os.geteuid() == 0,
    reason="the cage needs Linux with seccomp and a user that is not root",
)
_TCK_LANDLOCK = pytest.mark.skipif("landlock" not in _tck_lsm(), reason="no Landlock here")


# ── (a) the rules ─────────────────────────────────────────────────────────────────────────────


def _tck_child_path() -> list[str]:
    """The import roots the child sees (`-I`), not this test runner's."""
    script = "import json, sys; sys.stdout.write(json.dumps(sys.path))"
    done = subprocess.run(
        [sys.executable, "-I", "-c", script], capture_output=True, env={"PATH": "/usr/bin:/bin"},
        timeout=_TCK_TIMEOUT_S, check=True,
    )  # fmt: skip
    return list(json.loads(done.stdout))


def _tck_roots(rules: list[tuple[str, int]], *own: Path) -> list[tuple[str, int]]:
    return [(path, access) for path, access in rules if path not in {str(p) for p in own}]


def test_the_read_roots_hold_no_home_and_no_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "path", _tck_child_path())
    bag, out, work = tmp_path / "b.mcap", tmp_path / "o", tmp_path / "w"
    roots = [Path(p) for p, _ in _tck_roots(ck._ck_rules(bag, out, work), bag, out, work)]
    secrets = [_TCK_REPO / ".env", _TCK_HOME / ".ssh", _TCK_HOME / ".aws", _TCK_HOME / ".config"]
    assert roots
    for root in roots:
        assert root.exists() and root != Path("/")
        assert not _TCK_HOME.is_relative_to(root)
        assert not any(secret.resolve().is_relative_to(root) for secret in secrets)
    began = time.monotonic()
    found = [
        name
        for root in roots
        if root.is_dir()
        for _top, dirs, files in os.walk(root)
        for name in (*dirs, *files)
        if name.startswith(".env")
    ]
    assert found == []
    assert time.monotonic() - began < 5


def test_out_and_work_get_the_write_set_and_the_bag_is_read_only(tmp_path: Path) -> None:
    bag, out, work = tmp_path / "b.mcap", tmp_path / "o", tmp_path / "w"
    rules = ck._ck_rules(bag, out, work)
    assert rules[-3:] == [(str(bag), cg.CAGE_READ), (str(out), _TCK_WRITE), (str(work), _TCK_WRITE)]
    assert _TCK_WRITE == 4 | 8 | 2 | 256 | 32 | 16384  # no dir, link, device, fifo or socket made
    assert {access for _p, access in _tck_roots(rules, bag, out, work)} <= {_TCK_READ, cg.CAGE_READ}


def test_root_the_home_and_its_parent_are_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib, zipped = tmp_path / "lib", tmp_path / "py.zip"
    lib.mkdir()
    zipped.write_bytes(b"")
    entries = ["/", str(_TCK_HOME), str(_TCK_HOME.parent), str(lib), str(zipped)]
    monkeypatch.setattr(sys, "path", [*entries, str(tmp_path / "absent"), "relative"])
    bag, out, work = tmp_path / "b.mcap", tmp_path / "o", tmp_path / "w"
    roots = _tck_roots(ck._ck_rules(bag, out, work), bag, out, work)
    assert roots == [(str(lib.resolve()), _TCK_READ), (str(zipped.resolve()), cg.CAGE_READ)]


# ── (b) `confine` with fakes only ────────────────────────────────────────────────────────────


class _TckLibc:
    """A libc whose `prctl` records its option and answers from `refuse` (-1) or 0."""

    def __init__(self, calls: list[str], refuse: frozenset[int] = frozenset()) -> None:
        self.calls, self.refuse = calls, refuse

    def prctl(self, option: int, *_rest: object) -> int:
        self.calls.append(f"prctl {option}")
        return -1 if option in self.refuse else 0

    def syscall(self, *_args: object) -> int:
        raise AssertionError("no real syscall in the test runner")


class _TckRefusingLibc:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError("the real libc is never reached in the test runner")


@pytest.fixture(autouse=True)
def _tck_no_real_libc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ck, "_ck_libc", _TckRefusingLibc)
    monkeypatch.setattr(sys, "dont_write_bytecode", sys.dont_write_bytecode)
    monkeypatch.delenv(_TCK_ALLOWANCE, raising=False)  # in this process: the child's side only


def _tck_fakes(
    monkeypatch: pytest.MonkeyPatch, *, kernel: int, applied: int, refuse: frozenset[int]
) -> list[str]:
    calls: list[str] = []
    libc = _TckLibc(calls, refuse)
    seccomp = cg.cage_seccomp  # the real one, on the fake prctl only

    def landlock(_libc: object, _rules: object) -> int:
        calls.append("landlock")
        return applied

    def sealed(prctl: Callable[..., int], *, no_exec: bool, no_meta: bool) -> bool:
        calls.append(f"seccomp {no_exec} {no_meta}")
        return seccomp(prctl, no_exec=no_exec, no_meta=no_meta)

    monkeypatch.setattr(ck, "_ck_libc", lambda: libc)
    monkeypatch.setattr(cg, "cage_status", lambda: _TCK_CLEAN)
    monkeypatch.setattr(cg, "cage_landlock", landlock)
    monkeypatch.setattr(cg, "cage_landlock_abi", lambda: kernel)
    monkeypatch.setattr(cg, "cage_seccomp", sealed)
    return calls


_TCK_ORDER = ["prctl 38", "prctl 4", "landlock", "seccomp True True", "prctl 38", "prctl 22"]


@pytest.mark.parametrize(
    ("kernel", "applied", "refuse", "seam", "allowed", "code", "calls"),
    [
        (8, 8, (), None, None, None, _TCK_ORDER),
        (8, 8, (), None, "1", None, _TCK_ORDER),  # the allowance changes nothing with Landlock
        (0, 0, (), None, None, 4, _TCK_ORDER[:3]),  # D: no Landlock and no allowance: refused
        (0, 0, (), None, "0", 4, _TCK_ORDER[:3]),
        (0, 0, (), None, "1", None, _TCK_ORDER),  # D: the parent's allowance: seccomp alone
        (8, 0, (), None, "1", 4, _TCK_ORDER[:3]),  # Landlock offered must apply, allowed or not
        (8, 8, (38,), None, None, 4, ["prctl 38"]),
        (8, 8, (4,), None, None, 4, ["prctl 38", "prctl 4"]),
        (8, 8, (22,), None, None, 4, _TCK_ORDER),
        (8, 8, (), "no-prctl", None, 4, _TCK_ORDER[:4]),
        (8, 8, (), "no-landlock", None, 4, _TCK_ORDER[:2]),  # the seam stands for such a kernel
        (8, 8, (), "no-landlock", "1", None, [*_TCK_ORDER[:2], *_TCK_ORDER[3:]]),
    ],
)  # fmt: skip
def test_confine_runs_nnp_dumpable_landlock_seccomp_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kernel: int, applied: int,
    refuse: tuple[int, ...], seam: str | None, allowed: str | None, code: int | None,
    calls: list[str],
) -> None:  # fmt: skip
    if allowed is not None:
        monkeypatch.setenv(_TCK_ALLOWANCE, allowed)
    made = _tck_fakes(monkeypatch, kernel=kernel, applied=applied, refuse=frozenset(refuse))
    assert ck.confine_converter(tmp_path / "b.mcap", tmp_path / "o", seam=seam) == code
    assert made == calls
    assert sys.dont_write_bytecode is True


def test_a_privileged_child_is_refused_before_any_prctl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = _tck_fakes(monkeypatch, kernel=8, applied=8, refuse=frozenset())
    monkeypatch.setattr(cg, "cage_status", lambda: "")  # unreadable: counts as held
    assert ck.confine_converter(tmp_path / "b.mcap", tmp_path / "o") == ck.CAGE_PRIVILEGED_EXIT
    assert ck.CAGE_PRIVILEGED_EXIT == 5
    assert made == []


def test_off_linux_nothing_is_attempted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    made = _tck_fakes(monkeypatch, kernel=8, applied=8, refuse=frozenset())

    def status() -> str:
        made.append("status")
        return _TCK_CLEAN

    monkeypatch.setattr(cg, "cage_status", status)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert ck.confine_converter(tmp_path / "b.mcap", tmp_path / "o") is None
    assert made == []


def test_the_exit_words() -> None:
    assert (ck.CAGE_FAILED_EXIT, ck.CAGE_PRIVILEGED_EXIT) == (4, 5)
    assert dict(ck.CAGE_EXIT_WORDS) == {4: "unconfined", 5: "privileged"}


# ── (c) the hostile self-test, through the real child ────────────────────────────────────────


def _tck_dirs(base: Path) -> tuple[Path, Path, Path]:
    places = base / "w.work", base / "w.out", base / "outside"
    for place in places:
        place.mkdir(mode=0o700, parents=True)
    return places


def _tck_maybe(path: Path) -> object:
    return errno.EACCES if path.exists() else "-"


def _tck_allowed(work: Path) -> dict[str, str]:
    """The environment the parent builds when the operator opted in (D)."""
    return {**cv._cv_env(work), _TCK_ALLOWANCE: "1"}


def _tck_selftest(
    tmp_path: Path, mode: str, parent: str | None,
    env: Callable[[Path], dict[str, str]] = cv._cv_env,
) -> tuple[int, Path, Path, Path]:  # fmt: skip
    """The child's self-test in `mode`, started directly or by a helper (`guarded`: non-dumpable;
    `open`: dumpable). Answers the exit code and the work, out and outside directories."""
    work, out, outside = _tck_dirs(tmp_path)
    bag = _TCK_FIXTURES / "bench_mcap_plain.mcap"
    places = (
        str(bag),
        str(out),
        str(outside),
        str(_TCK_HOME / ".profile"),
        str(_TCK_REPO / ".env"),
    )
    argv = [sys.executable, "-I", "-m", it.CHILD_MODULE, "--selftest", mode, *places]
    if parent is not None:
        argv = [sys.executable, "-I", "-c", _TCK_HELPER, parent, *argv]
    done = subprocess.run(
        argv, cwd=work, env=env(work), stdin=subprocess.DEVNULL, capture_output=True,
        timeout=_TCK_TIMEOUT_S, check=False,
    )  # fmt: skip
    return done.returncode, work, out, outside


_TCK_REFUSED = ("socket", "unix_socket", "execve", "fork", "ptrace_parent", "kill_parent")
_TCK_REFUSED_TOO = ("prlimit_parent", "pidfd_open", "setown", "chmod", "utime", "truncate")
_TCK_REFUSED_C2 = ("memfd", "inotify")  # C2: refused always, by the shared filter


def _tck_report(out: Path, work: Path) -> dict[str, Any]:
    assert sorted(os.listdir(out)) == [_TCK_SELFTEST]  # the write try removed its own file
    assert os.listdir(work) == []  # no bytecode, nothing else
    report: dict[str, Any] = json.loads((out / _TCK_SELFTEST).read_text())
    assert report["fds"] == [0, 1, 2]
    assert (report["seccomp_mode"], report["dumpable"]) == (2, 0)
    assert report["machine"] == os.uname().machine
    assert report["sealed_before"] is False
    for name in (*_TCK_REFUSED, *_TCK_REFUSED_TOO, *_TCK_REFUSED_C2):
        assert report[name] == errno.EPERM, name
    assert report["thread"] is True
    assert (report["write_out"], report["read_bag"], report["lazy_plugin"]) == (0, 0, 0)
    return report


@_TCK_CAGED
@_TCK_LANDLOCK
def test_the_full_cage_refuses_every_hostile_try(tmp_path: Path) -> None:
    code, work, out, outside = _tck_selftest(tmp_path, "full", None)
    assert code == 0
    report = _tck_report(out, work)
    assert report["landlock_abi"] >= 1
    assert report["parent_environ"] == errno.EACCES
    assert report["home_file"] == _tck_maybe(_TCK_HOME / ".profile")
    assert report["env_file"] == _tck_maybe(_TCK_REPO / ".env")
    assert (report["create_outside"], os.listdir(outside)) == (errno.EACCES, [])


@_TCK_CAGED
@pytest.mark.parametrize(("parent", "environ"), [("guarded", errno.EACCES), ("open", 0)])
def test_without_landlock_seccomp_still_holds_and_files_are_open(
    tmp_path: Path, parent: str, environ: int
) -> None:
    """The stated residual of a kernel without Landlock, once the operator opted in: files the
    user can read are open, and so is a dumpable parent's environment (why the API makes itself
    non-dumpable)."""
    code, work, out, outside = _tck_selftest(tmp_path, "no-landlock", parent, _tck_allowed)
    assert code == 0
    report = _tck_report(out, work)
    assert report["landlock_abi"] == 0
    assert report["parent_environ"] == environ
    for name, path in (("home_file", _TCK_HOME / ".profile"), ("env_file", _TCK_REPO / ".env")):
        assert report[name] == (0 if path.exists() else "-"), name
    assert (report["create_outside"], os.listdir(outside)) == (0, ["created"])


@_TCK_CAGED
@pytest.mark.parametrize("allowed", [None, "0", "true"])
def test_without_landlock_and_without_the_allowance_the_child_ends_with_4_having_tried_nothing(
    tmp_path: Path, allowed: str | None
) -> None:
    """D: the child fails closed on such a kernel unless the parent passed exactly `1`."""
    extra = {} if allowed is None else {_TCK_ALLOWANCE: allowed}
    code, work, out, outside = _tck_selftest(
        tmp_path, "no-landlock", None, lambda w: {**cv._cv_env(w), **extra}
    )
    assert code == ck.CAGE_FAILED_EXIT
    assert (os.listdir(out), os.listdir(outside), os.listdir(work)) == ([], [], [])


@_TCK_CAGED
def test_a_filter_that_does_not_install_ends_the_child_with_4(tmp_path: Path) -> None:
    code, work, out, outside = _tck_selftest(tmp_path, "no-prctl", None)
    assert code == ck.CAGE_FAILED_EXIT
    assert (os.listdir(out), os.listdir(outside), os.listdir(work)) == ([], [], [])


@_TCK_CAGED
@pytest.mark.parametrize("args", [[], ["full"], ["bad-mode", "/a", "/b", "/c", "/d", "/e"]])
def test_a_self_test_with_other_arguments_does_nothing(tmp_path: Path, args: list[str]) -> None:
    work, out, _outside = _tck_dirs(tmp_path)
    argv = [sys.executable, "-I", "-m", it.CHILD_MODULE, "--selftest", *args]
    done = subprocess.run(
        argv, cwd=work, env=cv._cv_env(work), capture_output=True, timeout=_TCK_TIMEOUT_S,
        check=False,
    )  # fmt: skip
    assert done.returncode == 2
    assert (os.listdir(out), os.listdir(work)) == ([], [])


# ── (d) a caged conversion gives the bytes an uncaged one does ───────────────────────────────


def _tck_digests(out: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(out.iterdir())}


def _tck_child(
    base: Path, bag: Path, fmt: str, env: Callable[[Path], dict[str, str]] = cv._cv_env
) -> tuple[int, Path, Path]:
    """The real child with the parent's argv shape, environment and cwd; out made beforehand."""
    work, out, _outside = _tck_dirs(base)
    argv = [sys.executable, "-I", "-m", it.CHILD_MODULE, str(bag), str(out), str(_TCK_RUN), fmt]
    done = subprocess.run(
        argv, cwd=work, env=env(work), stdin=subprocess.DEVNULL, capture_output=True,
        timeout=_TCK_TIMEOUT_S, check=False,
    )  # fmt: skip
    return done.returncode, work, out


@_TCK_CAGED
@pytest.mark.parametrize(
    ("name", "fmt"),
    [("bench_mcap_plain.mcap", "mcap"), ("bench_mcap_zstd.mcap", "mcap"),
     ("bench_sqlite.db3", "ros2_db3")],
)  # fmt: skip
def test_a_caged_conversion_equals_an_uncaged_one(tmp_path: Path, name: str, fmt: str) -> None:
    code, work, out = _tck_child(tmp_path / "caged", _TCK_FIXTURES / name, fmt)
    assert code == cc.EXIT_CONVERTED
    assert cc.convert(_TCK_FIXTURES / name, tmp_path / "plain", _TCK_RUN, fmt) == 0  # type: ignore[arg-type]
    assert _tck_digests(out) == _tck_digests(tmp_path / "plain")
    assert os.listdir(work) == []


# D: the real child's entry on a kernel without Landlock (both probes answer 0, in the child
# only); `spy` replaces the conversion by an exit 99, so a 4 shows it never began
_TCK_NO_LANDLOCK = (
    "import sys\n"
    "from solus_api.livebench import child_cage as cg\n"
    "from solus_api.livebench.recordings import convert_child as cc\n"
    "cg.cage_landlock, cg.cage_landlock_abi = (lambda *_: 0), (lambda: 0)\n"
    "if sys.argv[1] == 'spy':\n"
    "    cc.convert = lambda *_a, **_k: sys.exit(99)\n"
    "sys.argv = [sys.argv[0], *sys.argv[2:]]\n"
    "sys.exit(cc._cc_main())\n"
)


def _tck_no_landlock_child(
    base: Path, bag: Path, how: str, env: Callable[[Path], dict[str, str]]
) -> tuple[int, Path, Path]:
    work, out, _outside = _tck_dirs(base)
    argv = [sys.executable, "-I", "-c", _TCK_NO_LANDLOCK, how, str(bag), str(out), str(_TCK_RUN)]
    done = subprocess.run(
        [*argv, "mcap"], cwd=work, env=env(work), stdin=subprocess.DEVNULL, capture_output=True,
        timeout=_TCK_TIMEOUT_S, check=False,
    )  # fmt: skip
    return done.returncode, work, out


@_TCK_CAGED
def test_on_a_kernel_without_landlock_the_child_alone_refuses_before_the_recording(
    tmp_path: Path,
) -> None:
    """Started as the parent would without the operator's opt-in: the cage's failed code, the
    conversion never begun, nothing written."""
    bag = _TCK_FIXTURES / "bench_mcap_plain.mcap"
    code, work, out = _tck_no_landlock_child(tmp_path, bag, "spy", cv._cv_env)
    assert code == ck.CAGE_FAILED_EXIT
    assert (os.listdir(out), os.listdir(work)) == ([], [])


@_TCK_CAGED
def test_on_a_kernel_without_landlock_the_allowance_converts_under_seccomp_alone(
    tmp_path: Path,
) -> None:
    bag = _TCK_FIXTURES / "bench_mcap_plain.mcap"
    code, work, out = _tck_no_landlock_child(tmp_path / "caged", bag, "real", _tck_allowed)
    assert code == cc.EXIT_CONVERTED
    assert cc.convert(bag, tmp_path / "plain", _TCK_RUN, "mcap") == 0
    assert _tck_digests(out) == _tck_digests(tmp_path / "plain")
    assert os.listdir(work) == []


def test_the_allowance_is_the_operator_s_setting_name() -> None:
    assert ck.CAGE_WITHOUT_LANDLOCK == _TCK_ALLOWANCE


@_TCK_CAGED
def test_a_refusal_under_the_cage_removes_the_childs_files_and_writes_its_reason(
    tmp_path: Path,
) -> None:
    bag = tmp_path / "picture.mcap"  # a PNG renamed
    Image.new("RGB", (4, 4)).save(bag, format="PNG")
    stale = tmp_path / "caged" / "w.out" / "manifest.json"  # one of the child's names: removed
    stale.parent.mkdir(mode=0o700, parents=True)
    stale.write_bytes(b"{}")
    work, out, outside = tmp_path / "caged" / "w.work", stale.parent, tmp_path / "caged" / "outside"
    for place in (work, outside):
        place.mkdir(mode=0o700)
    argv = [sys.executable, "-I", "-m", it.CHILD_MODULE, str(bag), str(out), str(_TCK_RUN), "mcap"]
    done = subprocess.run(
        argv, cwd=work, env=cv._cv_env(work), stdin=subprocess.DEVNULL, capture_output=True,
        timeout=_TCK_TIMEOUT_S, check=False,
    )  # fmt: skip
    assert done.returncode == cc.EXIT_REFUSED
    assert os.listdir(out) == ["result.json"]
    assert set(json.loads((out / "result.json").read_bytes())) == {"reason", "limit"}


def _tck_spilling_db3(path: Path) -> Path:
    """The committed `.db3` without its timestamp index, plus 2,048 rows of 8 KiB in a topic the
    file does not list (the reader skips them): a page (1,024 rows, 8 MiB) is sorted in a
    temporary b-tree past SQLite's 2 MiB cache, so it spills to a temporary file."""
    shutil.copyfile(_TCK_FIXTURES / "bench_sqlite.db3", path)
    conn = sqlite3.connect(path)
    try:
        conn.execute("DROP INDEX timestamp_idx")
        (low,) = conn.execute("SELECT min(timestamp) FROM messages").fetchone()
        rows = ((99, low + i, bytes(8192)) for i in range(2048))
        conn.executemany("INSERT INTO messages (topic_id, timestamp, data) VALUES (?, ?, ?)", rows)
        conn.commit()
    finally:
        conn.close()
    return path


def _tck_no_tmpdir(work: Path) -> dict[str, str]:
    return {k: v for k, v in cv._cv_env(work).items() if k != "SQLITE_TMPDIR"}


@_TCK_CAGED
@_TCK_LANDLOCK
def test_a_db3_whose_sort_spills_converts_under_the_cage_as_uncaged(tmp_path: Path) -> None:
    bag = _tck_spilling_db3(tmp_path / "pad.db3")
    code, work, out = _tck_child(tmp_path / "caged", bag, "ros2_db3")
    assert code == cc.EXIT_CONVERTED
    assert os.listdir(work) == []  # the temporary file is gone with its connection
    assert cc.convert(bag, tmp_path / "plain", _TCK_RUN, "ros2_db3") == 0
    assert _tck_digests(out) == _tck_digests(tmp_path / "plain")
    # the proof that it spills: without the work directory for SQLite's files it is refused
    code, _work, out = _tck_child(tmp_path / "bare", bag, "ros2_db3", _tck_no_tmpdir)
    assert code == cc.EXIT_REFUSED
    assert json.loads((out / "result.json").read_bytes())["reason"] == "unreadable"


def test_the_fakes_never_reach_a_real_libc() -> None:
    """The guard of this file: in the test runner the cage's libc is a refusing double."""
    with pytest.raises(AssertionError):
        ck._ck_libc().prctl(38, 1, 0, 0, 0)
