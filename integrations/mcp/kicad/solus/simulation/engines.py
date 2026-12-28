"""The two simulators on the user's machine: LTspice, and the ngspice inside KiCad (ADR-048).

Both run from a fixed place with a fixed argument list, never a shell, in a private directory with
an environment that holds only that directory. What they write is parsed as untrusted bytes.
"""

import ctypes
import functools
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
from array import array
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from solus.cli_detect import detect_kicad_cli
from solus.simulation.circuit import Vector

MAX_WAVE_BYTES = 256 * 1024 * 1024
MAX_POINTS = 2_000_000
#: An engine holding more than this is stopped. A bounded deck needs a fraction of it.
MAX_MEMORY_BYTES = 2 * 1024**3
_LOOK_EVERY_S = 0.2
_MAX_HEADER_BYTES = 256 * 1024
_CHILD = Path(__file__).with_name("ngspice_child.py")

_LTSPICE = {
    "darwin": ("/Applications/LTspice.app/Contents/MacOS/LTspice",),
    "win32": (
        r"C:\Program Files\ADI\LTspice\LTspice.exe",
        r"C:\Program Files\LTC\LTspiceXVII\XVIIx64.exe",
    ),
}
_NGSPICE_BESIDE_CLI = {
    "darwin": ("../Frameworks/libngspice.0.dylib",),
    "win32": ("ngspice.dll",),
}
_NGSPICE_SYSTEM = {
    "linux": (
        "/usr/lib/x86_64-linux-gnu/libngspice.so.0",
        "/usr/lib/aarch64-linux-gnu/libngspice.so.0",
        "/usr/lib64/libngspice.so.0",
        "/usr/lib/libngspice.so.0",
    )
}


class EngineError(Exception):
    """An engine did not return waveforms. Carries a fixed reason, never the engine's text."""


@dataclass(frozen=True)
class Waves:
    time: "array[float]"
    vectors: dict[Vector, "array[float]"]


def _trusted(candidate: Path) -> str | None:
    """An existing regular file outside the untrusted project workspace."""
    path = Path(os.path.realpath(candidate))
    if not path.is_file():
        return None
    workspace = os.environ.get("SOLUS_MCP_WORKSPACE", "")
    if workspace and path.is_relative_to(os.path.realpath(workspace)):
        return None
    return str(path)


@functools.cache
def ltspice_path() -> str | None:
    found = (_trusted(Path(path)) for path in _LTSPICE.get(sys.platform, ()))
    return next((path for path in found if path), None)


@functools.cache
def ngspice_path() -> str | None:
    """The library KiCad itself simulates with. A Flatpak KiCad keeps its own out of reach."""
    candidates = [Path(path) for path in _NGSPICE_SYSTEM.get(sys.platform, ())]
    cli = detect_kicad_cli()
    if cli is not None:
        beside = Path(os.path.realpath(cli)).parent
        candidates += [beside / path for path in _NGSPICE_BESIDE_CLI.get(sys.platform, ())]
    if sys.platform == "darwin":
        bundle = Path("/Applications/KiCad/KiCad.app/Contents/Frameworks/libngspice.0.dylib")
        candidates.append(bundle)
    return next((path for path in map(_trusted, candidates) if path), None)


def _environment(private: Path) -> dict[str, str]:
    base = {"HOME": str(private), "TMPDIR": str(private), "TEMP": str(private), "TMP": str(private)}
    root = os.environ.get("SYSTEMROOT")
    return {**base, "USERPROFILE": str(private), "SYSTEMROOT": root} if root else base


def _memory_bytes(pid: int) -> int:
    """What a child holds now, by the system's own count; 0 when it has ended or cannot be read.
    ponytail: not read on Windows, where only the clock bounds an engine; a job object is the
    upgrade when Solus supports KiCad there."""
    system: str = sys.platform
    if system == "linux":
        try:
            pages = Path(f"/proc/{pid}/statm").read_text("ascii").split()[1]
        except (OSError, IndexError):
            return 0
        return int(pages) * os.sysconf("SC_PAGE_SIZE")
    if system == "darwin":
        # proc_taskinfo: 96 bytes, the resident size second.
        info = ctypes.create_string_buffer(96)
        read = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo(
            pid, 4, ctypes.c_uint64(0), info, 96
        )
        return int(struct.unpack_from("=QQ", info)[1]) if read == 96 else 0
    return 0


def _launch(argv: list[str], private: Path, timeout: float) -> bytes:
    """The engine's output, or `EngineError`: neither CLI limits its own time or memory."""
    try:
        engine = subprocess.Popen(  # noqa: S603 - fixed argv, trusted path, never a shell
            argv,
            cwd=private,
            env=_environment(private),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        raise EngineError("did_not_start") from None
    ends = time.monotonic() + timeout
    with engine:
        try:
            while True:
                try:
                    left = max(ends - time.monotonic(), 0.0)
                    printed, _ = engine.communicate(timeout=min(_LOOK_EVERY_S, left))
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= ends:
                        raise EngineError("timed_out") from None
                    if _memory_bytes(engine.pid) > MAX_MEMORY_BYTES:
                        raise EngineError("used_too_much_memory") from None
        except BaseException:
            engine.kill()
            raise
    if engine.returncode != 0:
        raise EngineError("did_not_converge")
    return printed


def _read_capped(path: Path) -> bytes:
    try:
        if path.is_symlink() or path.stat().st_size > MAX_WAVE_BYTES:
            raise EngineError("unreadable_output")
        return path.read_bytes()
    except OSError:
        raise EngineError("no_output") from None


def _run_ltspice(path: str, deck: Path, vectors: list[Vector], timeout: float) -> Waves:
    # LTspice makes a file of every operating point too; both stay in the private directory.
    _launch([path, "-b", str(deck)], deck.parent, timeout)
    return parse_raw(_read_capped(deck.with_suffix(".raw")), vectors)


def _run_ngspice(path: str, deck: Path, vectors: list[Vector], timeout: float) -> Waves:
    output = deck.with_suffix(".bin")
    names = [name if kind == "v" else f"{name.lower()}#branch" for kind, name in vectors]
    argv = [sys.executable, "-I", str(_CHILD), path, str(deck), str(output)]
    printed = _launch([*argv, str(int(timeout) + 1), *names], deck.parent, timeout)
    data = _read_capped(output)
    # The library prints too; the child's own line is the last.
    last = printed.split()[-1:] or [b""]
    points = int(last[0]) if last[0].isdigit() and len(last[0]) < 9 else 0
    if not 2 <= points <= MAX_POINTS or len(data) != points * 8 * (len(vectors) + 1):
        raise EngineError("unreadable_output")
    size = points * 8
    columns = [array("d", data[start : start + size]) for start in range(0, len(data), size)]
    return Waves(columns[0], dict(zip(vectors, columns[1:], strict=True)))


def parse_raw(data: bytes, vectors: list[Vector]) -> Waves:
    """LTspice's binary waveform file: a UTF-16 header, then a double time and floats per point."""
    marker = "Binary:\n".encode("utf-16-le")
    end = data.find(marker, 0, _MAX_HEADER_BYTES)
    if end < 0:
        raise EngineError("unreadable_output")
    header = data[:end].decode("utf-16-le", errors="replace")
    flags = re.search(r"^Flags: (.*)$", header, re.MULTILINE)
    wide = re.search(r"^No\. Variables:\s*(\d{1,9})", header, re.MULTILINE)
    long = re.search(r"^No\. Points:\s*(\d{1,9})", header, re.MULTILINE)
    if flags is None or "real" not in flags[1] or wide is None or long is None:
        raise EngineError("unreadable_output")
    width, points = int(wide[1]), int(long[1])
    listed = re.findall(r"^\t(\d{1,6})\t(\S+)\t", header, re.MULTILINE)
    position = {name.lower(): int(index) for index, name in listed}
    cell = "d" if "double" in flags[1] else "f"
    if not 2 <= width <= 4096 or not 2 <= points <= MAX_POINTS:
        raise EngineError("unreadable_output")
    row = struct.Struct("<d" + cell * (width - 1))
    body = memoryview(data)[end + len(marker) :]
    if len(body) < row.size * points:
        raise EngineError("unreadable_output")
    wanted = [position.get(f"{kind}({name.lower()})", 0) for kind, name in vectors]
    if not all(0 < index < width for index in wanted):
        raise EngineError("unreadable_output")
    columns = [array("d") for _ in vectors]
    time = array("d")
    for cells in row.iter_unpack(body[: row.size * points]):
        time.append(abs(cells[0]))  # LTspice marks a compressed point with a negative time
        for column, index in zip(columns, wanted, strict=True):
            column.append(cells[index])
    return Waves(time, dict(zip(vectors, columns, strict=True)))


type _Runner = Callable[[str, Path, list[Vector], float], Waves]
_ENGINES: dict[str, tuple[Callable[[], str | None], _Runner]] = {
    "ltspice": (ltspice_path, _run_ltspice),
    "ngspice": (ngspice_path, _run_ngspice),
}
PREFERENCE = tuple(_ENGINES)


def installed() -> tuple[str, ...]:
    """The engines here, LTspice first."""
    return tuple(name for name, (find, _) in _ENGINES.items() if find() is not None)


def run_deck(engine: str, deck: str, vectors: list[Vector], timeout: float) -> Waves:
    """The waveforms, or `EngineError`."""
    find, runner = _ENGINES[engine]
    path = find()
    if path is None:
        raise EngineError("not_installed")
    with tempfile.TemporaryDirectory(prefix="solus-sim-") as directory:
        file = Path(os.path.realpath(directory)) / "deck.cir"
        file.write_text(deck, "ascii")
        waves = runner(path, file, vectors, timeout)
    if not all(all(map(math.isfinite, wave)) for wave in waves.vectors.values()):
        raise EngineError("unreadable_output")
    return waves
