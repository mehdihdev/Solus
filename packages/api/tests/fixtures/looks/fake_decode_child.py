"""SOLUSDEV-330 P7-22: a stand-in for the decoder's child, for `tests/test_still_decoder.py`.

Run as `python -I fake_decode_child.py <behaviour> <work> <binary>` (the parent appends the work
dir and the binary to its `child_argv`). It confines nothing and never runs the binary: it acts out
what a child (or a decoder taken over by a hostile recording) could leave in the work dir."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

_FDC_SOLUS = "ffmpeg version 7.1.3-solus-look Copyright (c) 2000-2025 the FFmpeg developers\n"
_FDC_OTHER = "ffmpeg version 6.1.1-3ubuntu5 Copyright (c) 2000-2023 the FFmpeg developers\n"
_FDC_CONFINED: dict[str, int | bool] = {"seccomp": True, "landlock": True, "landlock_abi": 8}
FDC_STDERR_MARK = "stderr-mark-7022-never-logged"
FDC_HUGE = int("7" * 250)  # 250 digits: `confined.json` passes its 256-byte bound
FDC_LARGE = int("7" * 200)  # 200 digits: within the bound
_FDC_REPORTS: dict[str, dict[str, int | bool]] = {
    "landlock_false": {"landlock": False},
    "abi0": {"landlock_abi": 0},
    "abi65": {"landlock_abi": 65},
    "abi_true": {"landlock_abi": True},
    "abi_huge": {"landlock_abi": FDC_HUGE},
    "abi_large": {"landlock_abi": FDC_LARGE},
}
_FDC_SLOW_S = 1.0


def _fdc_jpeg(path: Path, size: tuple[int, int] = (64, 36), level: int = 128) -> None:
    Image.new("RGB", size, (level, level, level)).save(path, "JPEG", quality=80)


def _fdc_version(work: Path, behaviour: str) -> int:
    with (work.parent.parent / "probes.log").open("a") as probes:  # the spool, outside the work dir
        probes.write("probe\n")
    if behaviour == "probe_fail":
        return 1
    (work / "confined.json").write_text(json.dumps(_FDC_CONFINED))
    (work / "version.txt").write_text(_FDC_OTHER if behaviour == "dev" else _FDC_SOLUS)
    return 0


def _fdc_outputs(work: Path, count: int) -> None:
    for i in range(1, count + 1):
        _fdc_jpeg(work / f"out_{i:02d}.jpg", level=40 * i)


def _fdc_hostile(work: Path, behaviour: str) -> None:
    """What lands beside (or instead of) well-formed stills."""
    first = work / "out_01.jpg"
    if behaviour == "fourth":
        _fdc_jpeg(work / "out_04.jpg")
    elif behaviour == "big":
        first.unlink()
        first.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * (200 * 1024))
    elif behaviour == "png":
        first.unlink()
        Image.new("RGB", (64, 36)).save(first, "PNG")
    elif behaviour == "wide":
        first.unlink()
        _fdc_jpeg(first, size=(2000, 1200))
    elif behaviour == "symlink":
        first.unlink()
        first.symlink_to(work / "request.json")
    elif behaviour == "dotted":
        (work / "..x").write_bytes(b"x")
    elif behaviour == "unknown":
        (work / "notes.txt").write_bytes(b"x")
    elif behaviour == "deep":
        _fdc_deep(work)


def _fdc_deep(work: Path) -> None:
    deep = work / "d"
    for _ in range(100):
        deep = deep / "d"
    deep.mkdir(parents=True)
    locked = work / "locked"
    (locked / "inner").mkdir(parents=True)
    (locked / "inner" / "f").write_bytes(b"x")
    locked.chmod(0)


def _fdc_slow(work: Path, count: int) -> int:
    """Alive for a second, its pid file in `<spool>/alive/` meanwhile (the test counts them)."""
    alive = work.parent.parent / "alive" / str(os.getpid())
    alive.write_text("")
    try:
        time.sleep(_FDC_SLOW_S)
        (work / "confined.json").write_text(json.dumps(_FDC_CONFINED))
        _fdc_outputs(work, count)
    finally:
        alive.unlink()
    return 0


def _fdc_decode(work: Path, behaviour: str, count: int) -> int:
    if behaviour == "unconfined":
        return 3
    if behaviour.startswith("exit"):  # exit<N>: that code, no confined.json
        return int(behaviour.removeprefix("exit"))
    if behaviour == "slow":
        return _fdc_slow(work, count)
    if behaviour in _FDC_REPORTS:
        (work / "confined.json").write_text(json.dumps(_FDC_CONFINED | _FDC_REPORTS[behaviour]))
        _fdc_outputs(work, count)
        return 0
    sys.stderr.write(FDC_STDERR_MARK + "\n")
    if behaviour == "sleep":
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        (work.parent.parent / "grandchild.pid").write_text(str(sleeper.pid))
        time.sleep(60)
    if behaviour == "fill":
        (work / "out_01.jpg").write_bytes(b"\xff\xd8\xff" + b"\x00" * (1024 * 1024))
        time.sleep(60)
    if behaviour != "no_confined":
        (work / "confined.json").write_text(json.dumps(_FDC_CONFINED))
    if behaviour != "no_output":
        _fdc_outputs(work, count)
    _fdc_hostile(work, behaviour)
    return 0


def _fdc_main() -> int:
    behaviour, work = sys.argv[1], Path(sys.argv[2])
    request = json.loads((work / "request.json").read_text())
    if request["mode"] == "version":
        return _fdc_version(work, behaviour)
    return _fdc_decode(work, behaviour, request["count"])


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(_fdc_main())
