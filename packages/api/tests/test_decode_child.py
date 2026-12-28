"""SOLUSDEV-330 P7-22 (spec 1.19; 6.B31): the decoder's sandboxed child, run for real.

Every case that confines a process starts the child as a subprocess (argv only, its own timeout):
a seccomp filter and a Landlock ruleset are irreversible, so nothing here installs one in the
test runner. Two halves: the self-test (no decoder binary: the child confines itself and probes
its own cage, then execs `/bin/true`) always runs on Linux with seccomp; the decode and probe cases
run the binary named by `SOLUS_LIVE_LOOK_DECODER_BIN` (the tests hand it to the code themselves)."""

import base64
import errno
import hashlib
import io
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest
from PIL import Image, ImageStat
from solus_api.bridge.service import checked_image
from solus_api.livebench import child_cage as cg
from solus_api.livebench.looks import decode_argv as da
from solus_api.livebench.looks import decode_child as dc
from solus_api.livebench.looks.look_types import (
    DECODE_WALL_S,
    DecodedStill,
    DecodeRefusal,
    DecodeRequest,
    DecodeScope,
)
from solus_api.livebench.looks.still_decoder import ChildStillDecoder
from solus_api.livebench.media_units import AccessUnit

_TDC_CHILD = (sys.executable, "-I", "-m", "solus_api.livebench.looks.decode_child")
_TDC_FIXTURE = Path(__file__).parent / "fixtures" / "looks" / "camera_units.json"
_TDC_TIMEOUT_S = 30
_TDC_STAND_IN = "/bin/true"
_TDC_LIVE_ENV = "SOLUS_LIVE_LOOK_DECODER_BIN"
_TDC_NO_BINARY = "no decoder binary: SOLUS_LIVE_LOOK_DECODER_BIN is unset or names no file"
_TDC_WANTED = (5, 22, 40)
_TDC_LUMA_SLACK = 8
_TDC_SEED = 7022
_TDC_LOADED = ("solus_api.core.db", "solus_api.core.config", "asyncpg", "httpx", "anthropic")


def _tdc_has_seccomp() -> bool:
    try:
        return "Seccomp:" in Path("/proc/self/status").read_text()
    except OSError:
        return False


def _tdc_has_landlock() -> bool:
    try:
        return "landlock" in Path("/sys/kernel/security/lsm").read_text()
    except OSError:
        return False


_TDC_SANDBOX = pytest.mark.skipif(
    sys.platform != "linux" or not _tdc_has_seccomp(), reason="no seccomp on this platform"
)
# The filter's program holds this system's own errno values, and installing it needs prctl.
_TDC_LINUX = pytest.mark.skipif(sys.platform != "linux", reason="the filter is built for Linux")
_TDC_NOT_ROOT = pytest.mark.skipif(os.geteuid() == 0, reason="the decoder never runs as root")
_TDC_LANDLOCK = pytest.mark.skipif(
    not _tdc_has_landlock(), reason="this kernel has no Landlock: the decoder refuses to run"
)


def _tdc_env(work: Path) -> dict[str, str]:
    return {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": str(work)}


def _tdc_run(work: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    """The child, argv only, in `work`, ended by its own timeout (subprocess.run kills it)."""
    return subprocess.run(
        [*_TDC_CHILD, *args], cwd=work, env=_tdc_env(work), stdin=subprocess.DEVNULL,
        capture_output=True, timeout=_TDC_TIMEOUT_S, check=False,
    )  # fmt: skip


def _tdc_work(tmp_path: Path) -> Path:
    work = tmp_path / "w.work"
    work.mkdir(mode=0o700)
    return work


def _tdc_units() -> tuple[AccessUnit, ...]:
    data = json.loads(_TDC_FIXTURE.read_text())
    return tuple(
        AccessUnit(
            key=u["key"], capture_us=u["capture_us"],
            payload=base64.b64decode(u["payload_b64"]), nal_types=(),
        )
        for u in data["units"]
    )  # fmt: skip


def _tdc_request(units: tuple[AccessUnit, ...], frames: tuple[int, ...]) -> DecodeRequest:
    scope = DecodeScope(viewer_id=uuid4(), run_id=uuid4(), artifact_id=uuid4())
    want = tuple(units[min(f, len(units) - 1)].capture_us + 10 for f in frames)
    return DecodeRequest(scope=scope, units=units, want_us=want, max_width=640, max_height=360)


# --- the decoder's refusals (its filter and Landlock are `child_cage`'s: test_child_cage.py) ----


@pytest.mark.parametrize(
    ("euid", "abi", "code"),
    [(0, 8, 5), (0, None, 5), (0, 0, 5), (1000, None, 3), (1000, 0, 4), (1000, 1, None),
     (10001, 8, None)],
)  # fmt: skip
def test_the_refusal_is_root_then_no_filter_then_no_landlock(
    euid: int, abi: int | None, code: int | None
) -> None:
    assert dc._dc_refusal(euid, abi) == code
    assert (dc.EXIT_UNCONFINED, dc.EXIT_FILES_OPEN, dc.EXIT_ROOT) == (3, 4, 5)
    assert dict(dc.UNAVAILABLE_EXITS) == {3: "unconfined", 4: "files_open", 5: "root"}


# --- the self-test: the real filter and ruleset, no decoder binary ------------------------------


@_TDC_SANDBOX
@_TDC_NOT_ROOT
@_TDC_LANDLOCK
def test_the_confined_child_can_open_no_socket_start_no_process_and_read_nothing_else(
    tmp_path: Path,
) -> None:
    work = _tdc_work(tmp_path)
    done = _tdc_run(work, "--selftest", str(work), _TDC_STAND_IN)
    assert done.returncode == 0  # its last act: the exec of the stand-in, which exits 0
    report = json.loads((work / dc.SELFTEST_FILE).read_text())
    assert report["fds"] == [0, 1, 2]
    assert report["seccomp"] is True
    assert report["seccomp_line"].split() == ["Seccomp:", "2"]
    assert report["machine"] == os.uname().machine
    assert report["socket"] == errno.EPERM
    assert report["fork"] == errno.EPERM
    assert report["spawn"] != 0
    assert report["thread"] is True


@_TDC_SANDBOX
@_TDC_NOT_ROOT
@_TDC_LANDLOCK
def test_with_landlock_the_child_reads_and_execs_only_its_paths(tmp_path: Path) -> None:
    work = _tdc_work(tmp_path)
    done = _tdc_run(work, "--selftest", str(work), _TDC_STAND_IN)
    report = json.loads((work / dc.SELFTEST_FILE).read_text())
    assert done.returncode == 0
    assert report["landlock_abi"] >= 1
    assert report["environ"] == errno.EACCES  # /proc/<the parent's pid>/environ
    assert report["hostname"] == errno.EACCES
    assert report["shell"] == errno.EACCES


@_TDC_SANDBOX
@_TDC_NOT_ROOT
@_TDC_LANDLOCK
def test_the_confined_child_reaches_no_other_process(tmp_path: Path) -> None:
    """B10 (b): signal 0, a read of a limit and a pidfd of the parent (the test runner) are
    refused; the same calls on the child itself work; no new namespace."""
    work = _tdc_work(tmp_path)
    done = _tdc_run(work, "--selftest", str(work), _TDC_STAND_IN)
    assert done.returncode == 0
    report = json.loads((work / dc.SELFTEST_FILE).read_text())
    for name in ("kill_parent", "prlimit_parent", "pidfd", "unshare", "setown"):
        assert report[name] == errno.EPERM, name
    assert (report["kill_self"], report["prlimit_self"]) == (0, 0)


@_TDC_SANDBOX
@_TDC_NOT_ROOT
def test_without_landlock_the_child_ends_before_any_exec(tmp_path: Path) -> None:
    """B10 (a): `--no-landlock` makes the ruleset report ABI 0, under the real filter: exit 4,
    no `confined.json`, and the stand-in (it would leave a mark beside the work dir) never ran."""
    work, mark = _tdc_work(tmp_path), tmp_path / "ran"
    stand_in = tmp_path / "stand-in"
    stand_in.write_text(f"#!/bin/sh\n: > {mark}\n")
    stand_in.chmod(0o700)
    (work / dc.REQUEST_FILE).write_text(
        json.dumps({"mode": "version", "indices": [], "max_width": 0, "max_height": 0, "count": 0})
    )
    done = _tdc_run(work, "--no-landlock", str(work), str(stand_in))
    assert done.returncode == dc.EXIT_FILES_OPEN
    assert sorted(p.name for p in work.iterdir()) == [dc.REQUEST_FILE]
    assert not mark.exists()


@_TDC_SANDBOX
@_TDC_NOT_ROOT
def test_a_filter_that_does_not_install_ends_the_child_before_any_exec(tmp_path: Path) -> None:
    work = _tdc_work(tmp_path)
    (work / dc.REQUEST_FILE).write_text(
        json.dumps({"mode": "version", "indices": [], "max_width": 0, "max_height": 0, "count": 0})
    )
    done = _tdc_run(work, "--no-prctl", str(work), _TDC_STAND_IN)
    assert done.returncode == dc.EXIT_UNCONFINED
    assert sorted(p.name for p in work.iterdir()) == [dc.REQUEST_FILE]


@_TDC_SANDBOX
@_TDC_NOT_ROOT
@pytest.mark.parametrize("seam", ["--no-prctl", "--no-landlock"])
async def test_the_parent_answers_unavailable_when_the_filter_or_landlock_is_missing(
    tmp_path: Path, seam: str
) -> None:
    decoder = ChildStillDecoder(
        Path(_TDC_STAND_IN), tmp_path / "spool", dev=True, child_argv=(*_TDC_CHILD, seam)
    )
    answer = await decoder.decode(_tdc_request(_tdc_units(), (5,)))
    assert answer == DecodeRefusal("unavailable")


@pytest.mark.parametrize(
    "args",
    [(), ("only-one",), ("relative/work", "/bin/true"), ("/w", "bin/true")],
    ids=["none", "one", "relative-work", "relative-binary"],
)
def test_arguments_that_are_not_two_absolute_paths_are_refused(args: tuple[str, ...]) -> None:
    assert dc._dc_main(list(args)) == dc.EXIT_REFUSED


def test_the_child_s_import_loads_no_database_http_model_or_settings_module() -> None:
    probe = (
        "import json, sys\n"
        "import solus_api.livebench.looks.decode_child\n"
        f"print(json.dumps([m for m in {_TDC_LOADED!r} if m in sys.modules]))\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", probe], capture_output=True, timeout=_TDC_TIMEOUT_S,
        check=True, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    )  # fmt: skip
    assert json.loads(done.stdout) == []


# --- P6-31 (P6C amendment G2): the decoder's filter refuses the metadata group, keeps its exec ---

_TDC_PID = 4242
_TDC_EPERM = 0x00050000 | errno.EPERM
_TDC_ALLOW = 0x7FFF0000
_TDC_EXECVE = {"aarch64": 221, "x86_64": 59}
_TDC_META_NAMES = {
    "aarch64": frozenset({
        "truncate", "fchmod", "fchmodat", "fchmodat2", "fchown", "fchownat", "setxattr",
        "lsetxattr", "fsetxattr", "removexattr", "lremovexattr", "fremovexattr", "setxattrat",
        "removexattrat", "utimensat", "file_setattr",
    }),
}  # fmt: skip
_TDC_META_NAMES["x86_64"] = _TDC_META_NAMES["aarch64"] | {
    "chmod", "chown", "lchown", "utime", "utimes", "futimesat"
}  # fmt: skip
# (instructions, sha256 of repr) for pid 4242: the program without the metadata group (both
# switches off, P6C 1.1's golden as C2 re-recorded it) and the decoder's own with it (C2: the
# memfd, watch and mount-table calls refused always, `file_setattr` in the metadata group)
# (C3a re-recorded both: the truncating read-only open, `openat2` and five inode ioctls, compared
# verdict by verdict in `test_child_cage_open.py`; C4a re-recorded both: mode 3 with O_TRUNC,
# `fallocate` and fifteen ioctl commands, compared in `test_child_cage_round3.py`)
_TDC_BEFORE = {
    "aarch64": (273, "d520ebb437c4346f982fd37832fa8ba1eefc63f0970476a9787c6d36d1192961"),
    "x86_64": (295, "829b5609b3f76cb43c1ce9dd6eb5563a7b8b4c8d718af4f889baa1e7d5de16b2"),
}
_TDC_GOLDEN = {  # C2b: and `listns` refused always
    "aarch64": (305, "8b116e061df7b196f7e44e0e60244e9d76716f45a91406f0f0664aaf4f851e29"),
    "x86_64": (339, "9ca08c5dbcd3ef5b514409301dcae51dcdbf2861f3127276ab8f1d319273fd8c"),
}
# (arg0, arg1) that reach every branch: 0, the pid, another pid (and one with a high word), a
# thread clone; every owner command, a plain one
_TDC_ARGS = (
    (0, 0), (_TDC_PID, 0), (3, 0), ((1 << 32) | _TDC_PID, 0), (0x00010000, 0), (3, 1), (3, 8),
    (3, 10), (3, 15), (3, 0x8901), (3, 0x8902),
)  # fmt: skip
_TDC_TOP_NR = 512
_TDC_MACHINES = ["aarch64", "x86_64"]
Program = tuple[tuple[int, int, int, int], ...]


def _tdc_asked(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, bool]]:
    """The switches each `cage_seccomp` call asks for; none installs anything (the test runner
    is never caged) and no Landlock is ever reached."""
    asked: list[dict[str, bool]] = []

    def recorder(prctl: object, **switches: bool) -> bool:
        asked.append(switches)
        return False

    def no_landlock(*_: object) -> int:
        raise AssertionError("Landlock reached in the test runner")

    monkeypatch.setattr(cg, "cage_seccomp", recorder)
    monkeypatch.setattr(cg, "cage_landlock", no_landlock)
    return asked


def _tdc_decoder_program(machine: str, monkeypatch: pytest.MonkeyPatch, work: Path) -> Program:
    """The filter the decoder's `_dc_confine` asks for, built for `machine` and pid 4242."""
    asked = _tdc_asked(monkeypatch)
    assert dc._dc_confine(_TDC_STAND_IN, str(work), None) is None
    (switches,) = asked
    return cg.cage_program(machine, _TDC_PID, **switches)


def _tdc_verdict(program: Program, nr: int, arch: int, arg0: int = 0, arg1: int = 0) -> int:
    """The action a classic-BPF run of `program` answers for one `seccomp_data`."""
    data = {0: nr, 4: arch, 16: arg0 & 0xFFFFFFFF, 20: arg0 >> 32}
    data |= {24: arg1 & 0xFFFFFFFF, 28: arg1 >> 32, 32: 0, 36: 0}  # C3a: openat's flags, none
    acc, pc = 0, 0
    while (step := program[pc])[0] != 0x06:
        code, jt, jf, k = step
        if code == 0x20:
            acc, pc = data[k], pc + 1
            continue
        hit = acc == k if code == 0x15 else bool(acc & k)
        pc += 1 + (jt if hit else jf)
    return program[pc][3]


def _tdc_digest(program: Program) -> tuple[int, str]:
    return len(program), hashlib.sha256(repr(program).encode()).hexdigest()


@_TDC_LINUX
@pytest.mark.parametrize("machine", _TDC_MACHINES)
def test_the_decoder_s_filter_refuses_every_metadata_name_and_keeps_its_exec(
    machine: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    program = _tdc_decoder_program(machine, monkeypatch, tmp_path)
    audit, meta = cg._CG_AUDIT[machine], cg._CG_META_SYSCALLS[machine]
    assert set(meta) == _TDC_META_NAMES[machine]
    for name, nr in meta.items():
        for arg0, arg1 in _TDC_ARGS:
            assert _tdc_verdict(program, nr, audit, arg0, arg1) == _TDC_EPERM, name
    assert _tdc_verdict(program, _TDC_EXECVE[machine], audit) == _TDC_ALLOW


@_TDC_LINUX
@pytest.mark.parametrize("machine", _TDC_MACHINES)
def test_every_other_verdict_of_the_decoder_s_filter_is_the_one_before(
    machine: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verdict by verdict against the program before P6-31 (pinned by its digest): every number
    below 512 under both architectures (and x32 on x86_64), with arguments that reach every
    branch; only the metadata numbers of this machine's architecture changed."""
    before = cg.cage_program(machine, _TDC_PID, no_exec=False, no_meta=False)
    assert _tdc_digest(before) == _TDC_BEFORE[machine]
    program = _tdc_decoder_program(machine, monkeypatch, tmp_path)
    audit = cg._CG_AUDIT[machine]
    numbers = [*range(_TDC_TOP_NR), *((nr | 0x40000000) for nr in (0, 59, 90, 280))]
    cases = [
        (nr, arch, *args) for nr in numbers for arch in cg._CG_AUDIT.values() for args in _TDC_ARGS
    ]
    changed = {c for c in cases if _tdc_verdict(program, *c) != _tdc_verdict(before, *c)}
    meta = set(cg._CG_META_SYSCALLS[machine].values())
    assert changed == {c for c in cases if c[0] in meta and c[1] == audit}


@_TDC_LINUX
@pytest.mark.parametrize("machine", _TDC_MACHINES)
def test_the_decoder_s_own_filter_is_pinned(
    machine: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    program = _tdc_decoder_program(machine, monkeypatch, tmp_path)
    assert _tdc_digest(program) == _TDC_GOLDEN[machine]


@_TDC_LINUX
def test_the_self_test_asks_for_the_cage_a_decode_asks_for(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked = _tdc_asked(monkeypatch)
    monkeypatch.setattr(cg, "cage_privileged", lambda *_: False)
    monkeypatch.chdir(tmp_path)  # the self-test changes into its work dir; restored after
    assert dc._dc_main(["--selftest", str(tmp_path), _TDC_STAND_IN]) == dc.EXIT_UNCONFINED
    assert dc._dc_confine(_TDC_STAND_IN, str(tmp_path), None) is None
    assert asked == [{"no_exec": False, "no_meta": True}] * 2


@_TDC_SANDBOX
@_TDC_NOT_ROOT
@_TDC_LANDLOCK
def test_the_confined_child_changes_no_mode_and_no_time_but_still_execs(tmp_path: Path) -> None:
    """G2's tries, each harmless unfiltered: its work dir's own mode and times set again."""
    work = _tdc_work(tmp_path)
    done = _tdc_run(work, "--selftest", str(work), _TDC_STAND_IN)
    assert done.returncode == 0  # the stand-in's exec: execve is still allowed
    report = json.loads((work / dc.SELFTEST_FILE).read_text())
    assert (report["chmod"], report["utime"]) == (errno.EPERM, errno.EPERM)
    assert work.stat().st_mode & 0o7777 == 0o700


# --- the real binary ----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def tdc_binary() -> Path:
    named = os.environ.get(_TDC_LIVE_ENV, "").strip()
    binary = Path(named)
    if not named or not binary.is_file() or not os.access(binary, os.X_OK):
        pytest.skip(_TDC_NO_BINARY)
    return binary


def _tdc_luma(still: DecodedStill) -> float:
    with Image.open(io.BytesIO(still.jpeg)) as image:
        return float(ImageStat.Stat(image.convert("L")).mean[0])


@_TDC_SANDBOX
@_TDC_NOT_ROOT
@_TDC_LANDLOCK
async def test_the_wanted_frames_only_decode_as_bounded_jpegs(
    tdc_binary: Path, tmp_path: Path
) -> None:
    decoder = ChildStillDecoder(tdc_binary, tmp_path / "spool", dev=True)
    request = _tdc_request(_tdc_units(), _TDC_WANTED)
    answer = await decoder.decode(request)
    assert isinstance(answer, tuple), answer
    assert [s.at_us for s in answer] == list(request.want_us)
    for still, frame in zip(answer, _TDC_WANTED, strict=True):
        assert checked_image(still.jpeg)[0] == "image/jpeg"
        assert still.width <= 640 and still.height <= 360
        # the fixture's luma 16 + 4n (limited range) is 4n * 255 / 219 in a full-range JPEG
        assert abs(_tdc_luma(still) - 4 * frame * 255 / 219) <= _TDC_LUMA_SLACK, frame
    assert not any((tmp_path / "spool" / "looks").iterdir())


def _tdc_child_decode(work: Path, binary: Path, mode: str) -> subprocess.CompletedProcess[bytes]:
    payload = b"".join(u.payload for u in _tdc_units())
    (work / da.INPUT_NAME).write_bytes(payload)
    request = {"mode": mode, "indices": list(_TDC_WANTED), "max_width": 640, "max_height": 360}
    (work / dc.REQUEST_FILE).write_text(json.dumps(request | {"count": 3}))
    errors = os.open(work / "stderr.txt", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        return subprocess.run(
            [*_TDC_CHILD, str(work), str(binary)], cwd=work, env=_tdc_env(work),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors,
            timeout=_TDC_TIMEOUT_S, check=False,
        )  # fmt: skip
    finally:
        os.close(errors)


@_TDC_SANDBOX
@_TDC_NOT_ROOT
@_TDC_LANDLOCK
def test_the_child_reports_its_confinement_and_writes_only_its_stills(
    tdc_binary: Path, tmp_path: Path
) -> None:
    work = _tdc_work(tmp_path)
    assert _tdc_child_decode(work, tdc_binary, "decode").returncode == 0
    confined = json.loads((work / dc.CONFINED_FILE).read_text())
    assert confined["seccomp"] is True
    assert confined["landlock"] is True and confined["landlock_abi"] >= 1
    made = {p.name for p in work.iterdir()}
    assert made == {
        da.INPUT_NAME,
        dc.REQUEST_FILE,
        "stderr.txt",
        dc.CONFINED_FILE,
        *da.OUTPUT_NAMES,
    }


@_TDC_SANDBOX
@_TDC_NOT_ROOT
@_TDC_LANDLOCK
async def test_the_probe_reads_the_build_its_version_line_names(
    tdc_binary: Path, tmp_path: Path
) -> None:
    work = _tdc_work(tmp_path)
    assert _tdc_child_decode(work, tdc_binary, "version").returncode == 0
    first = (work / dc.VERSION_FILE).read_text(errors="replace").splitlines()[0]
    strict = ChildStillDecoder(tdc_binary, tmp_path / "spool", dev=False)
    answer = await strict.decode(_tdc_request(_tdc_units(), (5,)))
    if da.is_solus_build(first):
        assert isinstance(answer, tuple)
    else:
        assert answer == DecodeRefusal("unavailable")


def _tdc_ue(value: int) -> str:
    code = value + 1
    return "0" * (code.bit_length() - 1) + format(code, "b")


def _tdc_escaped(rbsp: bytes) -> bytes:
    out, zeros = bytearray(), 0
    for byte in rbsp:
        if zeros >= 2 and byte <= 3:
            out.append(3)
            zeros = 0
        out.append(byte)
        zeros = zeros + 1 if byte == 0 else 0
    return bytes(out)


def _tdc_huge_sps(mbs: int) -> bytes:
    """A baseline SPS declaring `mbs` x `mbs` macroblocks."""
    bits = "01000010" + "11000000" + format(30, "08b") + _tdc_ue(0) + _tdc_ue(0) + _tdc_ue(2)
    bits += _tdc_ue(1) + "0" + _tdc_ue(mbs - 1) + _tdc_ue(mbs - 1) + "1" + "1" + "0" + "0" + "1"
    bits += "0" * (-len(bits) % 8)
    rbsp = int(bits, 2).to_bytes(len(bits) // 8, "big")
    return b"\x00\x00\x00\x01\x67" + _tdc_escaped(rbsp)


def _tdc_hostile(case: str) -> tuple[AccessUnit, ...]:
    units = _tdc_units()
    nals = units[0].payload.split(b"\x00\x00\x00\x01")  # '', SPS, PPS, IDR
    head = b"\x00\x00\x00\x01" + nals[1] + b"\x00\x00\x00\x01" + nals[2]
    start = units[0].capture_us
    if case == "truncated":  # cut inside the parameter sets: no picture can decode
        # (a cut inside the IDR's slice data still decodes: error concealment makes a grey
        # still, a valid bounded picture that is checked and re-encoded like any other)
        return (AccessUnit(True, start, head[:12], ()), *units[1:])
    if case == "random":
        noise = random.Random(_TDC_SEED).randbytes(20_000)
        return (AccessUnit(True, start, head + b"\x00\x00\x00\x01\x65" + noise, ()),)
    if case == "huge":
        idr = b"\x00\x00\x00\x01" + nals[2] + b"\x00\x00\x00\x01" + nals[3]
        return (AccessUnit(True, start, _tdc_huge_sps(8000) + idr, ()),)
    deltas = [u.payload for u in units if not u.key]
    return tuple(
        AccessUnit(False, start + i * 66_667, deltas[i % len(deltas)], ()) for i in range(600)
    )


@_TDC_SANDBOX
@_TDC_NOT_ROOT
@_TDC_LANDLOCK
@pytest.mark.parametrize("case", ["truncated", "random", "no_key", "huge"])
async def test_a_hostile_stream_ends_failed_or_refused_within_the_wall(
    tdc_binary: Path, tmp_path: Path, case: str
) -> None:
    units = _tdc_hostile(case)
    decoder = ChildStillDecoder(tdc_binary, tmp_path / "spool", dev=True)
    started = time.monotonic()
    answer = await decoder.decode(_tdc_request(units, (0, min(len(units) - 1, 100))))
    assert time.monotonic() - started < DECODE_WALL_S + 5
    assert answer in (DecodeRefusal("failed"), DecodeRefusal("refused_output")), answer
