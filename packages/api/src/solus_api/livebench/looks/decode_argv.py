"""SOLUSDEV-330 P7-22 (spec 1.19, 1.22; decision 43): the argv of Solus's decode-only ffmpeg.

The ONE module under `solus_api` that names the program. Its argv is a fixed template; the only
substitutions are validated integers (the frame indices to keep, the still's bounds, the count)
and the binary's absolute path, which comes from the setting `bench_look_decoder_bin` and never
from a recording, a part name or a model. Nothing here starts a process: the sandboxed child
(`decode_child`) execs what this module builds. The parent's half of those substitutions lives
here too: a request's bounds, the frame of each wanted time, and `request.json`."""

from __future__ import annotations

import bisect
import json
import os
import stat
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from solus_api.livebench.looks import look_types as lt
from solus_api.livebench.media_units import AccessUnit

#: The smallest still side asked for (a smaller one is no picture worth a look).
DECODE_MIN_SIDE: Final = 16
#: The tag of Solus's own build (`--extra-version=solus-look`, 1.22): the end of the version word.
SOLUS_BUILD_TAG: Final = "-solus-look"
#: The units the parent writes in the work dir, concatenated in order (Annex-B).
INPUT_NAME: Final = "input.h264"
#: The stills the decode writes in the work dir, in frame order: at most `DECODE_MAX_STILLS`.
OUTPUT_NAMES: Final = tuple(f"out_{i:02d}.jpg" for i in range(1, lt.DECODE_MAX_STILLS + 1))
_DA_PROGRAM: Final = "ffmpeg"
_DA_LINE_MAX: Final = 256
_DA_OUTPUT: Final = "out_%02d.jpg"
_DA_HEAD: Final = (
    "-nostdin", "-hide_banner", "-loglevel", "error", "-threads", "1", "-filter_threads", "1",
    "-protocol_whitelist", "file", "-f", "h264", "-i", INPUT_NAME, "-vf",
)  # fmt: skip
_DA_SCALE: Final = "scale=w={w}:h={h}:force_original_aspect_ratio=decrease"
_DA_TAIL: Final = ("-q:v", "5", "-f", "image2", _DA_OUTPUT)


class DecodeArgvError(ValueError):
    """A substitution that is not what the template takes. Its text names the slot only."""


def _da_int(value: object, low: int, high: int, slot: str) -> int:
    """`value` when it is an int (never a bool, a float or text) within `low..high`."""
    if type(value) is not int or not low <= value <= high:
        raise DecodeArgvError(f"the {slot} is not an integer in {low}..{high}")
    return value


def _da_binary(binary: object) -> str:
    """The binary's path as one argv word: an absolute path, no NUL."""
    if not isinstance(binary, str | Path):
        raise DecodeArgvError("the binary is not a path")
    text = os.fspath(binary)
    if not text or "\x00" in text or not os.path.isabs(text):
        raise DecodeArgvError("the binary is not an absolute path")
    return text


def _da_indices(indices: Sequence[object], count: object) -> tuple[int, ...]:
    """1..3 strictly increasing frame indices below `DECODE_MAX_UNITS`, as many as `count`."""
    wanted = _da_int(count, 1, lt.DECODE_MAX_STILLS, "count")
    if isinstance(indices, str | bytes) or len(indices) != wanted:
        raise DecodeArgvError("the indices are not as many as the count")
    checked = tuple(_da_int(i, 0, lt.DECODE_MAX_UNITS - 1, "index") for i in indices)
    if any(a >= b for a, b in zip(checked, checked[1:], strict=False)):
        raise DecodeArgvError("the indices are not strictly increasing")
    return checked


def decode_argv(
    binary: str | Path, indices: Sequence[int], *, width: int, height: int, count: int
) -> list[str]:
    """The decode argv: read `input.h264` (raw H.264, the file protocol only), keep the frames
    numbered `indices` (decode order from the first key unit), scale each to fit `width` x
    `height`, and write at most `count` JPEGs `out_01.jpg`... in the working directory."""
    path = _da_binary(binary)
    kept = _da_indices(indices, count)
    w = _da_int(width, DECODE_MIN_SIDE, lt.LOOK_STILL_MAX_WIDTH, "width")
    h = _da_int(height, DECODE_MIN_SIDE, lt.LOOK_STILL_MAX_HEIGHT, "height")
    expr = "+".join(f"eq(n\\,{i})" for i in kept)
    graph = f"select='{expr}'," + _DA_SCALE.format(w=w, h=h)
    frames = ("-fps_mode", "passthrough", "-frames:v", str(len(kept)))
    return [path, *_DA_HEAD, graph, *frames, *_DA_TAIL]


def runnable_binary(binary: Path) -> bool:
    """`binary` is an absolute path to a regular file this uid may execute (checked, never run)."""
    if not binary.is_absolute():
        return False
    try:
        return stat.S_ISREG(os.stat(binary).st_mode) and os.access(binary, os.X_OK)
    except OSError:
        return False


def version_argv(binary: str | Path) -> list[str]:
    """The probe's argv: the binary's version text on its stdout."""
    return [_da_binary(binary), "-hide_banner", "-version"]


def is_solus_build(first_line: str) -> bool:
    """Whether a `-version` first line is Solus's build: `ffmpeg version <v>-solus-look ...`."""
    if len(first_line) > _DA_LINE_MAX:
        return False
    words = first_line.split()
    return (
        len(words) >= 3
        and words[:2] == [_DA_PROGRAM, "version"]
        and words[2].endswith(SOLUS_BUILD_TAG)
    )


def request_refusal(request: lt.DecodeRequest) -> lt.DecodeRefusal | None:
    """Before any child (1.19): `too_long` past the units, bytes or span bound; `failed` when
    malformed (no unit, 0 or more than 3 times, unsorted, a size out of bounds); else None."""
    want, units = request.want_us, request.units
    span = want[-1] - want[0] if want else 0
    size = sum(len(unit.payload) for unit in units)
    over = len(units) > lt.DECODE_MAX_UNITS or size > lt.DECODE_MAX_INPUT_BYTES
    if over or span > lt.DECODE_MAX_SPAN_MS * 1000:
        return lt.DecodeRefusal("too_long")
    wide = DECODE_MIN_SIDE <= request.max_width <= lt.LOOK_STILL_MAX_WIDTH
    tall = DECODE_MIN_SIDE <= request.max_height <= lt.LOOK_STILL_MAX_HEIGHT
    counted = bool(units) and 1 <= len(want) <= lt.DECODE_MAX_STILLS and list(want) == sorted(want)
    return None if wide and tall and counted else lt.DecodeRefusal("failed")


def wanted_frames(units: Sequence[AccessUnit], want_us: Sequence[int]) -> tuple[int, ...]:
    """Each wanted time's frame index: the last unit at or before it (the first when none is)."""
    times = [unit.capture_us for unit in units]
    return tuple(max(bisect.bisect_right(times, at) - 1, 0) for at in want_us)


def request_json(mode: str, indices: Sequence[int], width: int, height: int) -> bytes:
    """The `request.json` the parent writes for the child: integers only, but the mode word."""
    request = {"mode": mode, "indices": list(indices), "max_width": width, "max_height": height}
    return json.dumps(request | {"count": len(indices)}).encode()
