#!/usr/bin/env python3
"""Find *when things happen* in a long screen recording, without watching it.

Samples the video at low resolution, diffs consecutive samples inside named regions,
and prints the moments where a region changed. Use it to locate the interesting
seconds of a 2-hour take (a model updating in a CAD viewport, a chat answer arriving,
a dialog popping) before you look at contact sheets of just those moments.

  activity_scan.py VIDEO --region model=0.40,0.10,0.99,0.93 --region chat=0.03,0.10,0.37,0.93
  activity_scan.py VIDEO --every 1 --threshold 0.02 --start 600 --end 900

Regions are fractions of the frame: name=x0,y0,x1,y1. With no --region the whole frame
is one region. Output: one line per sample where any region's changed-pixel fraction
exceeds --threshold, plus "quiet" runs collapsed, so long idle stretches are obvious.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess

import numpy as np

SW, SH = 192, 108  # analysis resolution: plenty to see UI changes, ~free to decode


def _bin(name: str) -> str:
    found = shutil.which(name)
    if found is None:
        raise SystemExit(f"{name} not found on PATH (brew install ffmpeg)")
    return found


FFMPEG = _bin("ffmpeg")


def parse_region(s: str) -> tuple[str, tuple[float, float, float, float]]:
    name, box = s.split("=", 1)
    x0, y0, x1, y1 = (float(v) for v in box.split(","))
    return name, (x0, y0, x1, y1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--region", action="append", type=parse_region, default=[])
    ap.add_argument("--every", type=float, default=2.0, help="seconds between samples")
    ap.add_argument("--threshold", type=float, default=0.01, help="changed-pixel fraction")
    ap.add_argument("--pixel", type=int, default=12, help="per-pixel grey change that counts")
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--end", type=float)
    a = ap.parse_args()
    regions = a.region or [("frame", (0.0, 0.0, 1.0, 1.0))]

    argv = [FFMPEG, "-v", "error", "-ss", f"{a.start}"]
    if a.end is not None:
        argv += ["-t", f"{a.end - a.start}"]
    argv += [
        "-i",
        a.video,
        "-vf",
        f"fps=1/{a.every},scale={SW}:{SH},format=gray",
        "-f",
        "rawvideo",
        "-",
    ]
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE)  # noqa: S603 - argv list, no shell

    def crop(f: np.ndarray, box: tuple[float, float, float, float]) -> np.ndarray:
        x0, y0, x1, y1 = box
        return f[int(y0 * SH) : int(y1 * SH), int(x0 * SW) : int(x1 * SW)]

    prev: np.ndarray | None = None
    i, quiet_from = 0, None
    assert proc.stdout is not None
    while True:
        buf = proc.stdout.read(SW * SH)
        if len(buf) < SW * SH:
            break
        f = np.frombuffer(buf, np.uint8).reshape(SH, SW).astype(np.int16)
        t = a.start + i * a.every
        if prev is not None:
            scores = {
                n: float((np.abs(crop(f, b) - crop(prev, b)) > a.pixel).mean()) for n, b in regions
            }
            if max(scores.values()) > a.threshold:
                if quiet_from is not None:
                    print(f"   ... quiet {quiet_from:.0f}-{t - a.every:.0f}s")
                    quiet_from = None
                cols = "  ".join(f"{n}={v:.3f}" for n, v in scores.items())
                print(f"{int(t // 60):3d}:{t % 60:04.1f}  ({t:7.1f}s)  {cols}")
            elif quiet_from is None:
                quiet_from = t
        prev, i = f, i + 1
    proc.wait()


if __name__ == "__main__":
    main()
