#!/usr/bin/env python3
"""Solus demo, Acts 1-2 (SO-101) as one story: "Installing a Camera on the SO-101 using Solus."

Solus already holds the whole robot as one graph; from one request SOL designs the
camera mount in Onshape, wires the sensors in KiCad and writes the drivers. One card
stays on screen and crossfades between steps; a tracker shows CAD -> Electronics -> Code.
Same house style and primitives as compose.py.

Sources (raw/, git-ignored, 1920x1080 @ 60 fps, made from act1/raw and act2/raw):
  a1-screen-graph.mov, a2-screen-onshape.mov, a2-screen-kicad.mov, a2-screen-code.mov
Usage: FONTS=<dir with plex-*.ttf> python compose_act12.py   -> demo-acts1-2.mp4
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, replace

import compose as c  # type: ignore[import-not-found]
import numpy as np
from compose import (
    FULL,
    FULL_SRC,
    Card,
    Labels,
    Rect,
    draw_card,
    draw_labels,
    draw_text,
    text_patch,
    view,
)

XF = 0.4  # crossfade at a jump in source time, so a skip reads like a page load
STEP_XF = 0.7  # how long one step's card crossfades into the next
STORY = "A CAMERA FOR THE SO-101"
STEPS = ("CAD", "Electronics", "Code")
GREY = np.array([150, 140, 132], np.float32)


@dataclass(frozen=True)
class Piece:
    t0: float  # shot time where this piece starts
    src: float  # source time at t0
    speed: float  # source seconds per shot second
    xf: float = XF  # crossfade from the previous piece


def skipping(
    t0: float, s0: float, s1: float, speed: float, gaps: list[tuple[float, float]]
) -> list[Piece]:
    """Play source s0..s1 at `speed` from shot time t0, stepping over each source gap
    (a reload blip) with a short crossfade, so what landed reads as appearing in place."""
    pieces, t, src = [Piece(t0, s0, speed)], t0, s0
    for a, b in gaps:
        if not s0 < a - 1.6 < s1:
            continue
        t += (a - 1.6 - src) / speed  # the revert dialog shows ~1.5 s before the reload
        src = b + 0.3
        pieces.append(Piece(t, src, speed, xf=0.15))
    return pieces


def timeline(
    segments: list[tuple[float, float, float]], gaps: list[tuple[float, float]]
) -> tuple[list[Piece], list[float], float]:
    """Chain (source start, source end, speed) segments back to back, stepping over gaps.
    Returns the pieces, each segment's shot start time, and the total length."""
    pieces: list[Piece] = []
    starts: list[float] = []
    t = 0.0
    for s0, s1, speed in segments:
        starts.append(t)
        run = skipping(t, s0, s1, speed, gaps)
        pieces += run
        t = run[-1].t0 + (s1 - run[-1].src) / speed
    return pieces, starts, t


class Remap:
    """Piecewise time remap over one take. Each piece has its own forward-only reader,
    so a forward jump is a crossfade from the held end of one piece into the next."""

    def __init__(self, name: str, pieces: list[Piece]) -> None:
        self.pieces = pieces
        self.clips = [c.Clip(name, p.src) for p in pieces]

    def _index(self, t: float) -> int:
        return max(i for i, p in enumerate(self.pieces) if p.t0 <= t or i == 0)

    def src(self, i: int, t: float) -> float:
        p = self.pieces[i]
        end = self.pieces[i + 1].t0 if i + 1 < len(self.pieces) else 1e9
        return p.src + (min(t, end) - p.t0) * p.speed

    def at(self, t: float) -> np.ndarray:
        i = self._index(t)
        p = self.pieces[i]
        cur = self.clips[i].at(self.src(i, max(t, p.t0)))
        if i == 0 or t - p.t0 >= p.xf:
            return np.asarray(cur)
        prev = self.clips[i - 1].at(self.src(i - 1, p.t0))
        x = c.ease_io((t - p.t0) / p.xf)
        return np.asarray(c.cv2.addWeighted(prev, 1 - x, cur, x, 0))


@dataclass(frozen=True)
class Beat:
    """One highlight, visible from a to b (eased in and out), with its callout."""

    a: float
    b: float
    rect: Rect
    note: str
    #: further highlights shown at the same time, each with an optional callout
    extra: tuple[tuple[Rect, str | None], ...] = ()


def beat_at(beats: list[Beat], t: float) -> tuple[Beat | None, float]:
    for bt in beats:
        if bt.a - 0.1 <= t <= bt.b + 0.45:
            rise = c.ease_out(c.prog(t, bt.a, bt.a + 0.6))
            return bt, rise * (1 - c.ease_io(c.prog(t, bt.b, bt.b + 0.4)))
    return None, 0.0


def camera(moves: list[tuple[float, float, Rect]], t: float) -> Rect:
    """Chained eased moves: each (start, end, target view) eases from the previous view."""
    src = FULL_SRC
    for a, b, target in moves:
        src = c.lerp_r(src, target, c.ease_io(c.prog(t, a, b)))
    return src


def step_op(t: float, dur: float, first: bool, last: bool) -> tuple[float, float]:
    """Opacity and scale. The story's first card rises in and its last settles out; between
    steps the card stays put and its content crossfades."""
    if first:
        e = c.ease_out(c.prog(t, 0.0, 0.9))
        op_in, sc_in = e, c.lerp(0.965, 1, e)
    else:
        op_in, sc_in = c.ease_io(c.prog(t, 0.0, STEP_XF)), 1.0
    if last:
        x = c.ease_io(c.prog(t, dur - 0.55, dur))
        return op_in * (1 - x), sc_in * c.lerp(1, 0.985, x)
    return op_in, sc_in


def draw_tracker(canvas: np.ndarray, active: int, done: int, a: float) -> None:
    """CAD -> Electronics -> Code, right-aligned above the card: done, active, pending."""
    if a <= 0.002:
        return
    right, y = FULL[0] + FULL[2], 118.0
    patches = [text_patch(s, "plex-sans-latin-500.ttf", 24) for s in STEPS]
    widths = [p.shape[1] + 26 for p in patches]
    x = right - sum(widths) - 28 * (len(STEPS) - 1)
    for i, (patch, w) in enumerate(zip(patches, widths, strict=True)):
        color = c.WHITE if i == active else (c.ACCENT_SOFT if i < done else GREY)
        dot_color = c.ACCENT if i == active else (c.ACCENT_SOFT if i < done else GREY)
        dot = (x + 2, y + 13, 10.0, 10.0)
        bx, by, bw, bh = c.bbox(dot, 2)
        da = (np.clip(0.5 - c.sdf_box(bx, by, bw, bh, dot, 5), 0, 1) * a)[..., None]
        region = canvas[by : by + bh, bx : bx + bw]
        region[:] = region * (1 - da) + dot_color * da
        draw_text(canvas, patch, color, x + 22, y, a)
        x += w + 28


class Intro:
    """Left-aligned title on the canvas, where the card's left edge will sit."""

    dur = 3.4

    def frame(self, t: float, canvas: np.ndarray) -> None:
        k1 = c.ease_out(c.prog(t, 0.2, 1.1))
        k2 = c.ease_out(c.prog(t, 0.55, 1.4))
        out = 1 - c.ease_io(c.prog(t, self.dur - 0.7, self.dur))
        title = text_patch("Solus Agentic Demo", "plex-sans-latin-600.ttf", 84)
        sub = text_patch(
            "Installing a Camera on the SO-101 using Solus", "plex-sans-latin-400.ttf", 40
        )
        x = FULL[0]
        draw_text(canvas, title, c.WHITE, x, 430 + (1 - k1) * 16, k1 * out)
        draw_text(canvas, sub, c.ACCENT_SOFT, x + 2, 548 + (1 - k2) * 12, k2 * out)


class Step:
    """One step of the story: a card of one take with a camera path and highlight beats."""

    dur: float
    title: list[tuple[float, str]]
    index: str  # e.g. "2 / 4"
    active: int  # which tracker step is in progress (-1 for none)
    done: int  # how many tracker steps are complete
    take: str
    pieces: list[Piece]
    moves: list[tuple[float, float, Rect]]
    beats: list[Beat]
    first = False
    last = False

    def __init__(self) -> None:
        self.remap = Remap(self.take, self.pieces)
        self.labels = Labels(f"{STORY}  ·  {self.index}", self.title)

    def frame(self, t: float, canvas: np.ndarray) -> None:
        op, sc = step_op(t, self.dur, self.first, self.last)
        bt, hl_a = beat_at(self.beats, t)
        src = camera(self.moves, t)
        dst = c.scale_about(FULL, sc)
        card = Card(self.remap.at(t), dst, src, op, bt and bt.rect, hl_a, note=bt and bt.note)
        draw_card(canvas, replace(card, extra=bt.extra) if bt else card)
        # The outgoing title clears before the incoming one rises, so they never overlap.
        leave = 0.0 if self.last else c.ease_io(c.prog(t, self.dur - STEP_XF, self.dur - 0.3))
        arrive = 1.0 if self.first else c.ease_out(c.prog(t, 0.45, 1.0))
        draw_labels(canvas, self.labels, t, FULL[0], op * arrive * (1 - leave))
        draw_tracker(canvas, self.active, self.done, op)


class ProjectGraph(Step):
    first = True
    dur = 17.2
    title = [(0.3, "Solus already knows the whole robot")]
    index, active, done = "1 / 4", -1, 0
    take = "a1-screen-graph.mov"
    SOURCES: Rect = (866, 226, 398, 204)  # the GitHub, KiCad and Onshape rows
    pieces = [
        Piece(0.0, 1.0, 0.45),  # Home, the SO-101 project open (held while we read it)
        Piece(5.6, 10.0, 1.0),  # the workspace graph
        Piece(9.4, 23.6, 1.0),  # inside the Onshape assembly
        Piece(12.4, 36.2, 1.0),  # the LeRobot code and its dependencies
        Piece(15.0, 50.6, 1.0),  # back out to the whole graph
    ]
    moves = [
        (0.4, 1.8, view(1065, 330, 560)),  # a partial zoom so the sources read
        (5.8, 7.1, view(720, 560, 940)),
        (9.4, 10.6, view(850, 560, 900)),
        (15.0, 16.2, view(720, 560, 940)),
    ]
    beats = [
        Beat(1.4, 5.2, SOURCES, "Solus integrates directly into your existing workflow"),
        Beat(6.8, 9.0, (90, 105, 1260, 915), "CAD, code and both arms, linked"),
        Beat(10.2, 12.1, (400, 160, 900, 560), "Every part from Onshape"),
        Beat(13.0, 14.2, (330, 150, 960, 520), "The LeRobot code it runs"),
    ]


class CadBuilding(Step):
    dur = 39.3
    title = [(0.75, "SOL designs the camera mount"), (14.4, "SOL fastens it to the wrist")]
    index, active, done = "2 / 4", 0, 0
    # part studio half 0-165.5 (shown through the chat only), assembly half from 165.5
    take = "a2-screen-onshape.mov"
    pieces = [
        Piece(0.0, 165.5, 3.0),  # before: the gripper assembly orbit
        Piece(4.0, 17.5, 1.0),  # the request arrives
        Piece(6.5, 20.0, 13.0),  # SOL plans
        Piece(9.3, 57.0, 3.0),  # the first review card
        Piece(11.8, 95.0, 1.0),  # straight to the result: the Wrist Sensor Bracket is created
        Piece(14.3, 181.5, 1.0),  # second request: into the assembly
        Piece(16.3, 183.5, 16.5),
        Piece(18.8, 224.0, 1.5),  # the insert lands
        Piece(21.8, 231.0, 1.0),  # aligned where it was designed
        Piece(24.3, 236.0, 26.0),  # hole connectors on bracket and wrist block
        Piece(27.3, 315.0, 1.0),  # the fastened mate lands
        Piece(31.8, 320.0, 1.0),  # the clearance result
        Piece(34.3, 357.0, 2.0),  # after: the assembly orbit
    ]
    MODEL: Rect = (1150, 250, 760, 600)
    CHAT = view(540, 430, 620)  # the chat and Onshape's feature list, never the Part Studio model
    moves = [
        (0.2, 1.4, view(1500, 610, 720)),
        (3.8, 5.0, CHAT),
        (18.4, 19.4, view(1450, 620, 720)),
        (27.0, 28.0, view(1300, 700, 700)),
        (31.6, 32.6, view(450, 760, 380)),
        (34.1, 35.1, view(1500, 610, 720)),
    ]
    beats = [
        Beat(1.2, 3.6, MODEL, "Before: the bare wrist"),
        Beat(4.8, 9.0, (322, 125, 272, 130), "One request to SOL"),
        Beat(
            12.1,
            14.0,
            (265, 480, 340, 130),
            "SOL designs the bracket",
            (((930, 403, 145, 26), None),),
        ),
        Beat(14.8, 16.2, (322, 125, 272, 130), "Into the gripper assembly"),
        Beat(19.4, 21.6, (1170, 680, 580, 250), "Inserted"),
        Beat(
            28.4,
            31.4,
            (1080, 430, 340, 250),
            "Placed where it was designed",
            (((1300, 685, 75, 72), None), ((940, 883, 135, 24), "Fastened to the wrist block")),
        ),
        Beat(32.4, 34.0, (268, 770, 320, 70), "Clears both fingers"),
        Beat(35.4, 38.4, (1150, 380, 760, 560), "After: fastened on the wrist"),
    ]


#: Source spans where KiCad reloads after a write, found frame by frame; the revert
#: dialog shows ~1.5 s before each. Each new part or label is in place when its span ends.
KICAD_BLIPS = [
    (60.4, 61.2),
    (114.0, 114.8),
    (167.8, 168.4),
    (230.0, 230.6),
    (263.2, 264.0),
    (296.8, 297.4),
    (330.2, 330.8),
    (363.8, 364.4),
    (397.0, 397.8),
    (430.4, 431.2),
    (467.8, 468.4),
    (501.2, 502.0),
    (534.6, 535.4),
    (576.2, 577.0),
    (609.6, 610.4),
]
#: a2-screen-kicad.mov = the wiring take to 612.5, then the ERC clip.
ERC_CLIP = 612.5
KICAD_PIECES, K, KICAD_END = timeline(
    [
        (3.6, 6.0, 0.5),  # 0: "Add three 4-pin connectors ..."
        (6.5, 58.0, 15.0),  # 1: SOL plans the parts
        (59.0, 166.0, 16.0),  # 2: J1 and J2 land
        (168.6, 171.6, 1.0),  # 3: J3 lands, held so it reads
        (192.0, 194.6, 1.0),  # 4: "Wire each J1 pin straight across ..."
        (195.5, 609.4, 80.0),  # 5: four wires, then eight labels land
        (610.6, 612.4, 1.0),  # 6: the finished harness
        (ERC_CLIP + 11.5, ERC_CLIP + 16.5, 1.0),  # 7: "Run ERC on ..." and the pass
    ],
    KICAD_BLIPS,
)


class ElectricalBuilding(Step):
    dur = KICAD_END + 0.4
    title = [(0.75, "SOL wires the sensors to the Jetson")]
    index, active, done = "3 / 4", 1, 1
    take = "a2-screen-kicad.mov"
    pieces = KICAD_PIECES
    PROMPT_VIEW = view(470, 810, 420)
    KICAD_VIEW = view(1450, 545, 1000)
    HARNESS: Rect = (1150, 310, 470, 200)
    moves = [
        (0.2, 1.3, PROMPT_VIEW),
        (K[1], K[1] + 1.0, view(470, 560, 800)),
        (K[2] - 0.2, K[2] + 1.0, KICAD_VIEW),
        (K[4] - 0.3, K[4] + 0.7, PROMPT_VIEW),
        (K[5], K[5] + 1.0, KICAD_VIEW),
        (K[7] - 0.3, K[7] + 0.7, view(460, 845, 300)),
    ]
    beats = [
        Beat(0.6, K[1] - 0.3, (250, 930, 430, 75), "Adding electrical wiring for connectors"),
        Beat(K[1] + 0.6, K[2] - 0.4, (265, 100, 420, 800), "SOL plans the parts"),
        Beat(K[3] + 0.3, K[4] - 0.5, (1000, 230, 900, 700), "Connectors placed"),
        Beat(K[4] + 0.4, K[5] - 0.2, (250, 930, 430, 75), "Wire and label the I2C bus"),
        Beat(K[6] - 0.2, K[7] - 0.4, HARNESS, "Wired and labelled"),
        Beat(K[7] + 0.8, K[7] + 2.2, (418, 700, 252, 30), "Run ERC"),
        Beat(K[7] + 2.6, KICAD_END - 0.3, (270, 790, 380, 115), "Checked: ERC passes"),
    ]


CODE_PIECES, C, CODE_END = timeline(
    [
        (3.4, 5.3, 0.6),  # 0: "Create a new file ... wrist_sensors.py ..."
        (6.0, 47.0, 14.0),  # 1: SOL writes the drivers
        (73.0, 77.5, 1.0),  # 2: VS Code opens the new file; SOL's answer beside it
        (78.4, 80.6, 0.8),  # 3: "Now create examples/so101_wrist_sensors.py ..."
        (81.0, 123.0, 15.0),  # 4: SOL writes the example
        (156.0, 162.4, 1.0),  # 5: VS Code opens the example
    ],
    [],
)


class Coding(Step):
    """SOL on the left, VS Code on the right, both always in view."""

    last = True
    dur = CODE_END + 0.4
    title = [(0.75, "SOL writes the sensor drivers")]
    index, active, done = "4 / 4", 2, 2
    take = "a2-screen-code.mov"
    pieces = CODE_PIECES
    PROMPT: Rect = (255, 905, 430, 95)
    CHAT: Rect = (260, 100, 435, 890)
    EDITOR: Rect = (1285, 70, 630, 930)
    PROMPT_VIEW = view(480, 860, 700)
    moves = [
        (0.2, 1.2, PROMPT_VIEW),
        (C[1], C[1] + 1.0, FULL_SRC),
        (C[3] - 0.3, C[3] + 0.7, PROMPT_VIEW),
        (C[4], C[4] + 1.0, FULL_SRC),
    ]
    beats = [
        Beat(0.6, C[1] - 0.3, PROMPT, "Write the sensor drivers"),
        Beat(C[1] + 0.6, C[2] - 0.3, CHAT, "SOL writes the file"),
        Beat(C[2] + 0.4, C[2] + 2.1, EDITOR, "Custom code to add the camera to LeRobot"),
        Beat(C[2] + 2.5, C[3] - 0.3, (265, 255, 440, 175), "VL53L1X and MPU-6050 drivers"),
        Beat(C[3] + 0.4, C[4] - 0.2, PROMPT, "Add an example script"),
        Beat(C[4] + 0.6, C[5] - 0.3, CHAT, "SOL writes the example"),
        Beat(C[5] + 0.4, C[5] + 3.0, EDITOR, "The example, ready to run"),
        Beat(
            C[5] + 3.4,
            CODE_END - 0.3,
            (265, 565, 440, 225),
            "Gives the run command and the libraries it needs",
        ),
    ]


def ffmpeg(args: list[str]) -> list[str]:
    return [c.FFMPEG, "-v", "error", "-y", *args]


def main() -> None:
    os.makedirs(c.BUILD, exist_ok=True)
    video = os.path.join(c.BUILD, "acts12-video.mp4")
    raw_in = ["-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{c.W}x{c.H}", "-r", str(c.FPS)]
    x264 = ["-c:v", "libx264", "-crf", "15", "-preset", "medium", "-pix_fmt", "yuv420p"]
    enc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
        ffmpeg([*raw_in, "-i", "-", *x264, video]), stdin=subprocess.PIPE
    )
    bg = c.background()
    shots: list[c.Shot] = [
        Intro(),
        ProjectGraph(),
        CadBuilding(),
        ElectricalBuilding(),
        Coding(),
        c.EndCard(),
    ]
    overlaps = [0.5, STEP_XF, STEP_XF, STEP_XF, c.OVERLAP]
    starts, at = [], 0.0
    for i, shot in enumerate(shots):
        starts.append(at)
        at += shot.dur - (overlaps[i] if i < len(overlaps) else 0.0)
    total = starts[-1] + shots[-1].dur
    for n in range(round(total * c.FPS)):
        t = n / c.FPS
        canvas = bg.copy()
        for shot, start in zip(shots, starts, strict=True):
            if start <= t < start + shot.dur:
                shot.frame(t - start, canvas)
        frame = np.clip(canvas + 0.5, 0, 255).astype(np.uint8)
        enc.stdin.write(frame.tobytes())  # type: ignore[union-attr]
        if n % (5 * c.FPS) == 0:
            print(f"{t:.0f}s / {total:.1f}s", flush=True)
    enc.stdin.close()  # type: ignore[union-attr]
    enc.wait()
    # The 106 s track is shorter than the cut: play 0-80 s, then crossfade back to 40 s.
    mix = (
        "[1:a]atrim=0:80,asetpts=PTS-STARTPTS[a1];"
        "[2:a]atrim=40,asetpts=PTS-STARTPTS[a2];"
        "[a1][a2]acrossfade=d=3[m];"
        f"[m]atrim=0:{total},asetpts=PTS-STARTPTS,volume={c.MUSIC_DB}dB,"
        f"afade=t=in:d=1.5,afade=t=out:st={total - 3.0}:d=3[a]"
    )
    out = os.path.join(c.HERE, "demo-acts1-2.mp4")
    audio = ["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out]
    subprocess.run(  # noqa: S603 - fixed argv, no shell
        ffmpeg(
            [
                *("-i", video, "-i", c.MUSIC, "-i", c.MUSIC),
                *("-filter_complex", mix, "-map", "0:v", "-map", "[a]", "-c:v", "copy"),
                *audio,
            ]
        ),
        check=True,
    )
    print(f"demo-acts1-2.mp4  {total:.1f}s")


if __name__ == "__main__":
    main()
