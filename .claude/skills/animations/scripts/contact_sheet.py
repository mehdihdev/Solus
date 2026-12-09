#!/usr/bin/env python3
"""Contact sheet of a video: one labelled thumbnail per sample time, in a grid.

The fastest way to *see* a long take or a finished render without watching it.

  contact_sheet.py VIDEO OUT.jpg --every 20            # a frame every 20 s, whole video
  contact_sheet.py VIDEO OUT.jpg --times 5 742 2400    # exactly these times
  contact_sheet.py VIDEO OUT.jpg --every 8 --start 2690 --end 3050 --crop 1160:970:760:110

--crop takes ffmpeg's w:h:x:y (in source pixels) to look at one region, e.g. only the app
window. Labels are the source time as m:ss. Needs ffmpeg on PATH and Pillow.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw


def _bin(name: str) -> str:
    found = shutil.which(name)
    if found is None:
        raise SystemExit(f"{name} not found on PATH (brew install ffmpeg)")
    return found


FFMPEG, FFPROBE = _bin("ffmpeg"), _bin("ffprobe")


def duration(video: str) -> float:
    out = subprocess.run(  # noqa: S603 - argv list, no shell
        [FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video],
        check=True,
        capture_output=True,
        text=True,
    )
    return float(out.stdout.strip())


def grab(video: str, t: float, out: Path, width: int, crop: str | None) -> None:
    vf = (f"crop={crop}," if crop else "") + f"scale={width}:-2"
    subprocess.run(  # noqa: S603 - argv list, no shell
        [
            FFMPEG,
            "-v",
            "error",
            "-y",
            "-ss",
            f"{t}",
            "-i",
            video,
            "-frames:v",
            "1",
            "-vf",
            vf,
            "-q:v",
            "3",
            str(out),
        ],
        check=True,
    )


def label(t: float) -> str:
    return f"{int(t // 60)}:{t % 60:04.1f}" if t % 1 else f"{int(t // 60)}:{int(t % 60):02d}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("out")
    ap.add_argument("--every", type=float, help="seconds between samples")
    ap.add_argument("--times", type=float, nargs="+", help="explicit sample times")
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--end", type=float)
    ap.add_argument("--cols", type=int, default=5)
    ap.add_argument("--width", type=int, default=480, help="thumbnail width in px")
    ap.add_argument("--crop", help="ffmpeg crop w:h:x:y before scaling")
    a = ap.parse_args()

    if a.times:
        times = a.times
    else:
        end = a.end if a.end is not None else duration(a.video) - 0.1
        step = a.every or max(1.0, (end - a.start) / 24)
        times, t = [], a.start
        while t <= end:
            times.append(round(t, 3))
            t += step

    with tempfile.TemporaryDirectory() as tmp:
        thumbs = []
        for i, t in enumerate(times):
            p = Path(tmp) / f"{i:04d}.jpg"
            grab(a.video, t, p, a.width, a.crop)
            if p.exists():
                thumbs.append((t, Image.open(p).convert("RGB")))
        if not thumbs:
            raise SystemExit("no frames grabbed (times past the end?)")
        w, h = thumbs[0][1].size
        rows = (len(thumbs) + a.cols - 1) // a.cols
        sheet = Image.new("RGB", (a.cols * w, rows * h))
        d = ImageDraw.Draw(sheet)
        for i, (t, im) in enumerate(thumbs):
            x, y = (i % a.cols) * w, (i // a.cols) * h
            sheet.paste(im.resize((w, h)), (x, y))
            d.rectangle((x, y, x + 74, y + 18), fill=(0, 0, 0))
            d.text((x + 4, y + 3), label(t), fill=(255, 220, 0))
        sheet.save(a.out, quality=88)
    print(f"{a.out}: {len(thumbs)} frames, {a.cols} cols")


if __name__ == "__main__":
    main()
