#!/usr/bin/env python3
"""Render a few frames of one shot of a compositor script, without a full render.

A full render of a 2-minute cut takes ~10 minutes; stills of the shot you are tuning take
seconds. Use this to check framing (camera views), highlight boxes and caption placement.

  FONTS=<dir> preview_stills.py <compositor dir> <module> <ShotClass> OUT.jpg 1.0 5.4 9.3 ...

Example (run from anywhere):
  FONTS=$S/fonts $S/venv/bin/python preview_stills.py brand/demo compose_act12 CadBuilding \
      $S/pv.jpg 1 6 12 18

Times are shot-local seconds. With no times, eight evenly spaced ones are used.
Stills are tiled 2-up at 960x540 with the time burned in.
"""

from __future__ import annotations

import importlib
import os
import sys

import cv2  # type: ignore[import-not-found]
import numpy as np


def main() -> None:
    if len(sys.argv) < 5:
        raise SystemExit(__doc__)
    root, module, cls, out, *ts = sys.argv[1:]
    sys.path.insert(0, os.path.abspath(root))
    os.chdir(root)
    mod = importlib.import_module(module)
    base = importlib.import_module("compose") if module != "compose" else mod
    shot = getattr(mod, cls)()
    times = [float(t) for t in ts] or [shot.dur * (i + 0.5) / 8 for i in range(8)]
    bg = base.background()

    tiles = []
    for t in times:
        canvas = bg.copy()
        shot.frame(t, canvas)
        f = np.clip(canvas + 0.5, 0, 255).astype(np.uint8)
        f = cv2.resize(f, (960, int(960 * f.shape[0] / f.shape[1])), interpolation=cv2.INTER_AREA)
        cv2.rectangle(f, (0, 0), (110, 30), (0, 0, 0), -1)
        cv2.putText(f, f"{t:.2f}s", (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 220, 255), 2)
        tiles.append(f)
    if len(tiles) % 2:
        tiles.append(np.zeros_like(tiles[0]))
    rows = [np.hstack(tiles[i : i + 2]) for i in range(0, len(tiles), 2)]
    cv2.imwrite(out, np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 88])
    print(f"{out}: {cls} dur={shot.dur:.2f}s, {len(times)} stills")


if __name__ == "__main__":
    main()
