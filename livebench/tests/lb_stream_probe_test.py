"""P10-07: the streamer probe (spec 1.5 children 3, 1.18; docs/contracts/local-state.md).

The probe is a stdin script (`probe.py`, the definitions module's text and one `probe_main()`
line) run as `/usr/bin/python3 -I -S -`: it answers the hello's facts as one JSON line and leaves
nothing behind. Every test points the definitions at fake encoder binaries in a scratch folder,
so no real encoder runs; a scratch HOME and a scratch TMPDIR are walked before and after.
"""

from __future__ import annotations

import ast
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from subprocess import TimeoutExpired

import pytest
from lb_stream_law_test import _law_violations
from livebench.definitions import stream_encoders
from livebench.stream import build
from livebench.stream.robot import encoders, probe

import livebench

LIVEBENCH = Path(livebench.__file__).resolve().parent
PROBE_PY = LIVEBENCH / "stream" / "robot" / "probe.py"
DEFINITIONS = LIVEBENCH / "definitions" / "stream_encoders.py"
FACT_KEYS = {"v", "py", "cipher", "distros", "encoders", "cams", "can", "disk_free"}
INSPECT = """#!/bin/sh
( : > "$GST_REGISTRY" ) 2>/dev/null
case "$1" in
  x264enc|jpegenc) exit 0 ;;
  nvv4l2h264enc) @inspect@ ;;
esac
exit 1
"""
HANG = 'echo $$ >> "{pid}"; exec sleep 30'
# the trials (K34 a): each fake encoder's answer to its own trial argv, by its element or library
LAUNCH = """#!/bin/sh
case " $* " in
  *" nvv4l2h264enc "*) @nvv4l2h264enc@ ;;
  *" x264enc "*) @x264enc@ ;;
esac
exit 1
"""
LISTER = """#!/bin/sh
if [ "$2" = "-encoders" ]; then
  printf ' V....D libvpx               libvpx VP8\\n V....D mjpeg    MJPEG\\n'
  exit 0
fi
case " $* " in
  *" libvpx "*) @libvpx@ ;;
esac
exit 1
"""
_PT_AUD, _PT_SPS, _PT_PPS = (
    r"\000\000\000\001\011\020",
    r"\000\000\000\001\147\102",
    r"\000\000\001\150\316",
)
_PT_IDR, _PT_DELTA = r"\000\000\000\001\145\210", r"\000\000\000\001\101\232"
_PT_IVF = r"DKIF\000\000\040\000VP80" + r"\000" * 20 + r"\003\000\000\000" + r"\000" * 8
_PT_KEY = _PT_AUD + _PT_SPS + _PT_PPS + _PT_IDR


def _pt_says(octal: str, code: int = 0) -> str:
    """A fake encoder's trial: these bytes on stdout, then this exit code."""
    return f"printf '{octal}'; exit {code}"


GOOD_H264 = _pt_says(_PT_KEY + _PT_AUD + _PT_DELTA)
GOOD_IVF = _pt_says(_PT_IVF + r"\020\002\000")
FAILS = {
    "exits_non_zero": _pt_says(_PT_KEY, 1),
    "no_delimiter": _pt_says(_PT_SPS + _PT_PPS + _PT_IDR),
    "idr_without_sps_pps": _pt_says(_PT_AUD + _PT_IDR),
    "a_delta_first": _pt_says(_PT_AUD + _PT_DELTA + _PT_KEY),
    "a_later_idr_without_sps_pps": _pt_says(_PT_KEY + _PT_AUD + _PT_IDR),
    "nothing": "exit 0",
}
TRIALS_OK = {
    "inspect": "exit 1",
    "nvv4l2h264enc": "exit 1",
    "x264enc": GOOD_H264,
    "libvpx": GOOD_IVF,
}


def _pt_fakes(
    where: Path, slow_pid: Path | None = None, answers: dict[str, str] | None = None
) -> dict[str, str]:
    """The fake inspect, launch and list binaries; with `slow_pid` the hardware check hangs;
    `answers` replace the defaults (`inspect` for the hardware element, a trial per name)."""
    where.mkdir()
    shells = {**TRIALS_OK, **(answers or {})}
    if slow_pid is not None:
        shells["inspect"] = HANG.format(pid=slow_pid)
    made = {}
    for name, text in (("inspect", INSPECT), ("launch", LAUNCH), ("lister", LISTER)):
        for key, shell in shells.items():
            text = text.replace(f"@{key}@", shell)
        path = where / name
        path.write_text(text)
        path.chmod(0o700)
        made[name] = str(path)
    return made


def _pt_definitions(where: Path, fakes: dict[str, str]) -> Path:
    text = DEFINITIONS.read_text(encoding="utf-8")
    text = text.replace('"/usr/bin/gst-inspect-1.0"', repr(fakes["inspect"]))
    text = text.replace('"/usr/bin/gst-launch-1.0"', repr(fakes["launch"]))
    text = text.replace('"/usr/bin/ffmpeg"', repr(fakes["lister"]))
    path = where / "stream_encoders.py"
    path.write_text(text)
    return path


def _pt_walk(*roots: Path) -> set[str]:
    return {str(Path(d) / n) for root in roots for d, ds, fs in os.walk(root) for n in ds + fs}


@pytest.fixture
def fakes(tmp_path: Path) -> dict[str, str]:
    return _pt_fakes(tmp_path / "bin")


@pytest.fixture
def scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    temp = tmp_path / "tmp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    return temp


def _pt_patch(monkeypatch: pytest.MonkeyPatch, fakes: dict[str, str]) -> None:
    binaries = (
        ("GST_INSPECT", fakes["inspect"]), ("GST_LAUNCH", fakes["launch"]),
        ("AV_LAUNCH", fakes["lister"]),
    )  # fmt: skip
    for name, value in binaries:
        monkeypatch.setattr(probe, name, value, raising=False)
    for name in ("AV_LIST", "PROBE_ORDER", "STILL_ENCODERS", "HEADS", "TRIAL_SOURCES", "ENCODE",
                 "TRIAL_VALUES"):  # fmt: skip
        monkeypatch.setattr(probe, name, getattr(stream_encoders, name), raising=False)


def _pt_encoders(where: Path, monkeypatch: pytest.MonkeyPatch, **answers: str) -> object:
    _pt_patch(monkeypatch, _pt_fakes(where, answers=answers))
    return probe.probe_facts()["encoders"]


@pytest.mark.parametrize("fails", sorted(FAILS))
def test_an_installed_hardware_encoder_that_fails_its_trial_is_not_named(
    tmp_path: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    """K34 (a): the card's word is the encoder the streamer's trial would choose: x264 here."""
    answers = {"inspect": "exit 0", "nvv4l2h264enc": FAILS[fails]}
    encoders = _pt_encoders(tmp_path / "bin", monkeypatch, **answers)
    assert encoders == {"h264": "x264", "vp8": True, "jpeg": True}
    assert list(scratch.iterdir()) == []


def test_a_hardware_encoder_that_passes_its_trial_is_named(
    tmp_path: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = {"inspect": "exit 0", "nvv4l2h264enc": GOOD_H264}
    encoders = _pt_encoders(tmp_path / "bin", monkeypatch, **answers)
    assert encoders == {"h264": "hardware", "vp8": True, "jpeg": True}


def test_vp8_is_the_word_when_only_its_trial_passes(
    tmp_path: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = {"inspect": "exit 0", "nvv4l2h264enc": "exit 1", "x264enc": FAILS["nothing"]}
    encoders = _pt_encoders(tmp_path / "bin", monkeypatch, **answers)
    assert encoders == {"h264": None, "vp8": True, "jpeg": True}  # ffmpeg's mjpeg: stills


@pytest.mark.parametrize(
    "libvpx",
    ["exit 1", _pt_says(_PT_IVF + r"\021\002\000"), _pt_says(r"RIFF" + r"\000" * 40)],
    ids=["exits_non_zero", "a_delta_first", "not_ivf"],
)
def test_no_word_when_every_trial_fails(
    tmp_path: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch, libvpx: str
) -> None:
    """A present VP8 library that failed its trial is not offered: the card says numbers only."""
    answers = {"x264enc": "exit 1", "libvpx": libvpx}
    encoders = _pt_encoders(tmp_path / "bin", monkeypatch, **answers)
    assert encoders == {"h264": None, "vp8": False, "jpeg": False}
    assert list(scratch.iterdir()) == []


def test_trials_that_hang_are_killed_and_the_probe_ends_by_its_total(
    tmp_path: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pids = tmp_path / "trials.pid"
    hang = HANG.format(pid=pids)
    answers = {"inspect": "exit 0", "nvv4l2h264enc": hang, "x264enc": hang, "libvpx": hang}
    _pt_patch(monkeypatch, _pt_fakes(tmp_path / "bin", answers=answers))
    monkeypatch.setattr(probe, "TRIAL_S", 0.4)
    started = time.monotonic()
    first = probe.probe_facts()["encoders"]
    assert time.monotonic() - started < 3.0
    monkeypatch.setattr(probe, "PROBE_TOTAL_S", 1.0)
    monkeypatch.setattr(probe, "TRIAL_S", 5.0)
    started = time.monotonic()
    second = probe.probe_facts()["encoders"]
    assert time.monotonic() - started < 2.5  # the total, not the trial's own 5 s
    assert first == second == {"h264": None, "vp8": False, "jpeg": False}
    assert list(scratch.iterdir()) == []
    hung = [int(line) for line in pids.read_text().split()]
    assert len(hung) == 4  # three trials, then one cut by the total
    for pid in hung:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)  # killed with its group and reaped


def test_the_probe_keeps_its_row_of_the_streamer_law() -> None:
    assert _law_violations("probe.py", PROBE_PY.read_text(encoding="utf-8")) == []


def test_an_older_python_reads_the_probe_far_enough_to_refuse() -> None:
    tree = ast.parse(PROBE_PY.read_text(encoding="utf-8"), feature_version=(3, 5))
    for node in ast.walk(tree):
        assert not isinstance(node, ast.JoinedStr | ast.NamedExpr | ast.AnnAssign)
        assert getattr(node, "returns", None) is None
        assert not (isinstance(node, ast.arg) and node.annotation is not None)
        assert not (isinstance(node, ast.ImportFrom) and node.module == "__future__")
        assert not (isinstance(node, ast.arguments) and node.posonlyargs)


def test_the_stdin_script_answers_the_facts_and_leaves_nothing_behind(
    tmp_path: Path, fakes: dict[str, str]
) -> None:
    home, temp = tmp_path / "home", tmp_path / "tmp"
    home.mkdir()
    temp.mkdir()
    (home / "mine.txt").write_text("kept")
    before = _pt_walk(home, temp)
    stdin = build.probe_stdin(definitions=_pt_definitions(tmp_path, fakes))
    started = time.monotonic()
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-"],
        input=stdin,
        capture_output=True,
        env={"HOME": str(home), "TMPDIR": str(temp), "PATH": "/usr/bin:/bin"},
        check=False,
        timeout=30,
    )
    assert time.monotonic() - started <= 10.0
    assert done.returncode == 0, done.stderr[-2000:]
    assert _pt_walk(home, temp) == before
    facts = json.loads(done.stdout)
    assert done.stdout.count(b"\n") == 1 and set(facts) == FACT_KEYS
    assert facts["encoders"] == {"h264": "x264", "vp8": True, "jpeg": True}
    assert facts["py"] == list(sys.version_info[:3]) and facts["v"] == 1
    assert facts["cipher"] in ("chacha20poly1305", "none")
    assert all(cam.startswith("/dev/video") for cam in facts["cams"])
    assert isinstance(facts["disk_free"], int) and facts["disk_free"] >= 0


def test_a_check_that_hangs_is_killed_and_its_folder_removed(
    tmp_path: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "slow.pid"
    _pt_patch(monkeypatch, _pt_fakes(tmp_path / "slow-bin", slow_pid=pid_file))
    monkeypatch.setattr(probe, "PROBE_CHECK_S", 0.5)
    started = time.monotonic()
    facts = probe.probe_facts()
    assert time.monotonic() - started < 5.0
    assert facts["encoders"] == {"h264": "x264", "vp8": True, "jpeg": True}
    assert list(scratch.iterdir()) == []
    slow = int(pid_file.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(slow, 0)  # killed with its group and reaped


def test_a_missing_encoder_binary_is_an_absent_encoder(
    tmp_path: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = {name: str(tmp_path / f"no-{name}") for name in ("inspect", "launch", "lister")}
    _pt_patch(monkeypatch, gone)
    facts = probe.probe_facts()
    assert facts["encoders"] == {"h264": None, "vp8": False, "jpeg": False}
    assert list(scratch.iterdir()) == []


def test_an_older_python_is_refused_with_one_word(
    scratch: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(probe, "PROBE_PYTHON_MIN", (99, 0))
    with pytest.raises(SystemExit) as ended:
        probe.probe_main()
    assert ended.value.code == probe.EXIT_PYTHON_OLD
    assert capsys.readouterr().out == "python_old\n"
    assert list(scratch.iterdir()) == []


def test_a_cipher_library_the_user_owns_is_not_trusted(tmp_path: Path) -> None:
    base = tmp_path / "dist-packages"
    (base / "cryptography" / "hazmat" / "primitives" / "ciphers").mkdir(parents=True)
    (base / "cryptography" / "hazmat" / "primitives" / "ciphers" / "aead.py").write_text("")
    assert probe.probe_cipher([str(base)]) == "none"
    assert probe.probe_cipher([str(tmp_path / "absent")]) == "none"


def test_a_root_owned_system_cipher_library_is_found_when_this_computer_has_one() -> None:
    base = "/usr/lib/python3/dist-packages"
    aead = Path(base) / "cryptography" / "hazmat" / "primitives" / "ciphers" / "aead.py"
    if not aead.is_file() or Path(base).stat().st_uid != 0:
        pytest.skip("no system cipher library on this computer")
    assert probe.probe_cipher([base]) == "chacha20poly1305"


# a GStreamer binary that rescans its plugins (slower than a trial's limit) unless its registry
# file already exists, and writes that file when it can: a warm cache makes later checks fast
_PT_SCAN = '[ -e "$GST_REGISTRY" ] || { sleep 0.6; ( : > "$GST_REGISTRY" ) 2>/dev/null; }'
COLD_INSPECT = f"""#!/bin/sh
{_PT_SCAN}
case "$1" in
  nvv4l2h264enc|x264enc|jpegenc) exit 0 ;;
esac
exit 1
"""
COLD_LAUNCH = f"""#!/bin/sh
{_PT_SCAN}
{GOOD_H264}
"""


def test_the_probe_and_the_streamer_choose_alike_on_a_slow_plugin_scan(
    tmp_path: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ruling (a) of finding 16: the probe trials each encoder cold, as the streamer does (its
    registry can never be written), so the card never names an encoder the streamer refuses."""
    fakes = _pt_fakes(tmp_path / "bin")
    for name, text in (("inspect", COLD_INSPECT), ("launch", COLD_LAUNCH)):
        Path(fakes[name]).write_text(text)
    _pt_patch(monkeypatch, fakes)
    for module, name, value in (
        (stream_encoders, "GST_INSPECT", fakes["inspect"]),
        (stream_encoders, "GST_LAUNCH", fakes["launch"]),
        (stream_encoders, "AV_LAUNCH", fakes["lister"]),
        (probe, "TRIAL_S", 0.3),
        (encoders, "TRIAL_S", 0.3),
    ):
        monkeypatch.setattr(module, name, value)
    card = probe.probe_facts()["encoders"]
    streamer = encoders.probe_encoders()[1]
    assert card == streamer == {"h264": None, "vp8": True, "jpeg": True}
    assert list(scratch.iterdir()) == []


def test_the_probe_keeps_the_streamer_s_limits() -> None:
    """Finding 16: an inspect the streamer waits for is one the probe waits for too."""
    pairs = ((probe.PROBE_CHECK_S, encoders.PROBE_S), (probe.TRIAL_S, encoders.TRIAL_S),
             (probe.PROBE_TOTAL_S, encoders.PROBE_TOTAL_S))  # fmt: skip
    assert all(mine == theirs for mine, theirs in pairs), pairs


class _PtStuck:
    """A killed check the kernel never lets go of: every wait passes its timeout."""

    pid = 2**22 + 7  # never a real process: the killpg double records it

    def __init__(self) -> None:
        self.timeouts: list[float | None] = []

    def wait(self, timeout: float | None = None) -> int:
        self.timeouts.append(timeout)
        raise TimeoutExpired("check", timeout or 0.0)


def test_a_killed_check_that_is_never_reaped_does_not_hold_the_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding 17: after the kill the probe waits at most `KILL_WAIT_S`, then moves on."""
    kills: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: kills.append((pid, sig)))
    stuck = _PtStuck()
    assert probe._pr_finish(stuck, time.monotonic()) is None  # type: ignore[arg-type]
    assert kills == [(_PtStuck.pid, signal.SIGKILL)]
    assert len(stuck.timeouts) == 2 and stuck.timeouts[1] == probe.KILL_WAIT_S
    assert 0 < probe.KILL_WAIT_S <= encoders.STOP_WAIT_S
