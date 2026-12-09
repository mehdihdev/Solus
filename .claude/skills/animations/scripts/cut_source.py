#!/usr/bin/env python3
"""Turn a long raw take into a compositor source: keep only the windows you need, join
them, normalise to the canvas size at 60 fps, and blur anything private.

  cut_source.py RAW OUT.mov --keep 3-10 624-747 2178-2304 \
      --blur 760:28:1160:82              # x:y:w:h in OUTPUT pixels (e.g. browser tab/bookmark bars)

Writes OUT.mov plus OUT.mov.windows.json (the kept windows). In the compositor, map a time
you noted in the raw take into the cut source with `src_time(raw_t, windows)` (printed
below as a ready-to-paste helper) so shot timings stay readable as raw-take times.

Without --keep the whole take is normalised. Scale is cover-fit then centre-cropped to
--size (default 1920x1080). -crf 14..18 keeps UI text crisp; the compositor re-encodes anyway.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess


def _bin(name: str) -> str:
    found = shutil.which(name)
    if found is None:
        raise SystemExit(f"{name} not found on PATH (brew install ffmpeg)")
    return found


FFMPEG = _bin("ffmpeg")


def window(s: str) -> tuple[float, float]:
    a, b = s.split("-", 1)
    return float(a), float(b)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("raw")
    ap.add_argument("out")
    ap.add_argument("--keep", nargs="*", type=window, default=[])
    ap.add_argument("--blur", action="append", default=[], help="x:y:w:h, repeatable")
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--fps", type=int, default=60)
    ap.add_argument("--crf", type=int, default=16)
    a = ap.parse_args()
    w, h = (int(v) for v in a.size.split("x"))

    argv = [FFMPEG, "-v", "error", "-y"]
    wins = a.keep or [(0.0, -1.0)]
    for s, e in wins:
        argv += ["-ss", f"{s}"] + (["-t", f"{e - s}"] if e > s else []) + ["-i", a.raw]
    norm = (
        f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={w}:{h},fps={a.fps},setpts=PTS-STARTPTS"
    )
    g = "".join(f"[{i}:v]{norm}[v{i}];" for i in range(len(wins)))
    g += "".join(f"[v{i}]" for i in range(len(wins))) + f"concat=n={len(wins)}:v=1:a=0[c0]"
    last = "c0"
    for k, box in enumerate(a.blur):
        x, y, bw, bh = box.split(":")
        g += (
            f";[{last}]split[m{k}][b{k}];[b{k}]crop={bw}:{bh}:{x}:{y},boxblur=14:3[bl{k}];"
            f"[m{k}][bl{k}]overlay={x}:{y}[c{k + 1}]"
        )
        last = f"c{k + 1}"
    argv += [
        "-filter_complex",
        g,
        "-map",
        f"[{last}]",
        "-an",
        "-c:v",
        "libx264",
        "-crf",
        str(a.crf),
        "-preset",
        "fast",
        "-g",
        "30",
        "-pix_fmt",
        "yuv420p",
        a.out,
    ]
    subprocess.run(argv, check=True)  # noqa: S603 - argv list, no shell

    if a.keep:
        with open(a.out + ".windows.json", "w") as f:
            json.dump(a.keep, f)
        print(f"{a.out}: {len(a.keep)} windows, {sum(e - s for s, e in a.keep):.1f}s")
        print(
            "paste into the compositor:\n"
            f"WINDOWS = {[(s, e) for s, e in a.keep]}\n"
            "def src_time(t):  # raw-take time -> time in the cut source\n"
            "    at = 0.0\n"
            "    for a, b in WINDOWS:\n"
            "        if a <= t <= b:\n"
            "            return at + t - a\n"
            "        at += b - a\n"
            "    raise ValueError(t)"
        )
    else:
        print(a.out)


if __name__ == "__main__":
    main()
