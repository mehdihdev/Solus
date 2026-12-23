"""Runs one Solus deck through KiCad's ngspice library, alone in a short-lived process (ADR-048).

`python -I ngspice_child.py LIBRARY DECK OUTPUT CPU_SECONDS VECTOR...`. The vectors land in OUTPUT
as doubles, one whole vector after another; stdout carries the number of points. Imports nothing
of Solus, so a crash in the library takes only this process with it.
"""

import ctypes as c
import sys
from pathlib import Path

MAX_OUTPUT_BYTES = 256 * 1024 * 1024


class _Info(c.Structure):
    _fields_ = [
        ("name", c.c_char_p),
        ("type", c.c_int),
        ("flags", c.c_short),
        ("real", c.POINTER(c.c_double)),
        ("complex", c.c_void_p),
        ("length", c.c_int),
    ]


def _limit(cpu_seconds: int) -> None:
    try:
        import resource
    except ImportError:  # Windows: the parent's wall clock is the only bound
        return
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT_BYTES, MAX_OUTPUT_BYTES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def main() -> int:
    library, deck, output, cpu_seconds, *vectors = sys.argv[1:]
    _limit(int(cpu_seconds))
    spice = c.CDLL(library)
    on_text = c.CFUNCTYPE(c.c_int, c.c_char_p, c.c_int, c.c_void_p)(lambda *_: 0)
    on_exit = c.CFUNCTYPE(c.c_int, c.c_int, c.c_bool, c.c_bool, c.c_int, c.c_void_p)(lambda *_: 0)
    if spice.ngSpice_Init(on_text, on_text, on_exit, None, None, None, None):
        return 2
    lines = Path(deck).read_text("ascii").splitlines()
    if spice.ngSpice_Circ((c.c_char_p * (len(lines) + 1))(*map(str.encode, lines), None)):
        return 3
    if spice.ngSpice_Command(b"run"):
        return 4
    spice.ngGet_Vec_Info.restype = c.POINTER(_Info)
    points = 0
    with Path(output).open("wb") as out:
        for vector in ("time", *vectors):
            # The library reuses one static record, so each vector is copied out before the next.
            found = spice.ngGet_Vec_Info(vector.encode())
            if not found or not found.contents.real:
                return 5
            points = points or found.contents.length
            if found.contents.length != points:
                return 6
            out.write(c.string_at(found.contents.real, points * c.sizeof(c.c_double)))
    print(points)
    return 0


if __name__ == "__main__":
    sys.exit(main())
