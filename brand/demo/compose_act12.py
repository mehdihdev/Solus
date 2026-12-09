#!/usr/bin/env python3
"""Solus demo, Acts 1-2 (SO-101) as one story: "Installing a Camera on the SO-101 using Solus."

Solus already holds the whole robot as one graph; from one request SOL designs the
camera mount by driving Onshape, lays out the camera adapter board in KiCad and writes
the drivers. One card stays on screen and crossfades between steps; a tracker shows
CAD -> Electronics -> Code.
Same house style and primitives as compose.py.

Sources (raw/, git-ignored, 1920x1080 @ 60 fps, made from act1/raw and act2/raw):
  a1-screen-graph.mov, a2-screen-onshape-ui.mov, a2-screen-pcb.mov, a2-screen-code.mov
Usage: FONTS=<dir with plex-*.ttf> python compose_act12.py   -> demo-acts1-2-onshape.mp4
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


#: a2-screen-onshape-ui.mov = SOL driving Onshape's own UI to build the wrist camera mount,
#: cut from act2/raw/act2_onshape_raw_v4_1080.mp4: these windows of it, joined in order, at
#: 60 fps, with Firefox's tab and bookmark bars blurred. ui() maps a time in that mp4 into it.
UI_WINDOWS = [(3, 10), (624, 747), (2178, 2304), (2398, 2405), (2720, 3047), (4438, 4522),
              (4588, 4644), (4678, 4686), (6096, 6182)]


def ui(t: float) -> float:
    at = 0.0
    for a, b in UI_WINDOWS:
        if a <= t <= b:
            return at + t - a
        at += b - a
    raise ValueError(t)


CAD_PIECES, U, CAD_END = timeline(
    [
        (ui(5.0), ui(8.0), 1.0),  # 0: SOL's plan for the mount, Run pressed
        (ui(626.0), ui(742.0), 24.0),  # 1: SOL drives Onshape: sketch, extrude
        (ui(742.0), ui(745.0), 1.0),  # 2: the 3 mm backplate
        (ui(2180.0), ui(2302.0), 30.0),  # 3: the standoff circles, dimensioned
        (ui(2400.0), ui(2402.5), 1.0),  # 4: the dimensioned sketch
        (ui(2722.0), ui(2790.0), 12.0),  # 5: the standoffs extruded
        (ui(2800.0), ui(3045.0), 50.0),  # 6: the M2 holes
        (ui(4440.0), ui(4520.0), 20.0),  # 7: SOL fixes the displaced standoff
        (ui(4590.0), ui(4642.0), 13.0),  # 8: the two M3 holes
        (ui(4680.0), ui(4683.0), 1.0),  # 9: "completed all 10 planned operations"
        (ui(6098.0), ui(6180.0), 12.0),  # 10: the finished part, isometric
    ],
    [],
)


class CadBuilding(Step):
    dur = CAD_END + 0.4
    title = [(0.75, "SOL designs the camera mount"), (U[10] - 0.2, "Built in Onshape, by SOL")]
    index, active, done = "2 / 4", 0, 0
    take = "a2-screen-onshape-ui.mov"
    pieces = CAD_PIECES
    PLAN_VIEW = view(540, 450, 380)
    ONSHAPE = view(1340, 596, 650)  # Onshape only, below Firefox's bars
    DONE_VIEW = view(530, 560, 380)
    FINAL_VIEW = view(1370, 500, 440)
    moves = [
        (0.2, 1.3, PLAN_VIEW),
        (U[1] - 0.3, U[1] + 0.7, ONSHAPE),
        (U[9] - 0.3, U[9] + 0.7, DONE_VIEW),
        (U[10] - 0.3, U[10] + 0.7, FINAL_VIEW),
    ]
    beats = [
        Beat(0.6, U[1] - 0.3, (345, 290, 390, 320), "SOL plans the mount, then drives Onshape"),
        Beat(U[2] + 0.4, U[3] - 0.2, (1380, 420, 260, 320), "36 × 36 × 3 mm backplate"),
        Beat(
            U[4] + 0.2, U[5] - 0.2, (1180, 330, 560, 480), "Four Ø7 mm standoffs on a 27 mm square"
        ),
        Beat(
            U[6] + 0.3,
            U[7] - 0.2,
            (1180, 330, 560, 480),
            "M2 holes for the 32 × 32 mm camera board",
        ),
        Beat(
            U[7] + 0.3,
            U[8] - 0.2,
            (1140, 420, 660, 480),
            "SOL spots a displaced standoff and fixes it",
        ),
        Beat(
            U[8] + 0.3, U[9] - 0.2, (1335, 520, 195, 195), "Two M3 holes to mount it on the wrist"
        ),
        Beat(U[9] + 0.4, U[10] - 0.3, (330, 515, 380, 70), "All 10 operations done"),
    ]


#: a2-screen-pcb.mov = one live take in KiCad's PCB Editor (act2/raw/pcb/act2_pcb_raw_1.mov):
#: SOL lays out, routes and pours the camera adapter board, then shows it in 3D in the chat.
#: Each write lands right after KiCad's revert prompt; the cuts step over those prompts.
PCB_PIECES, K, PCB_END = timeline(
    [
        (4.4, 7.3, 0.8),  # 0: "Lay out camera-adapter ... from its schematic ..."
        (8.0, 45.0, 16.0),  # 1: SOL plans; the sync card
        (49.8, 51.5, 1.0),  # 2: the footprints arrive from the schematic
        (51.5, 84.0, 16.0),  # 3: the outline card
        (87.5, 89.5, 1.0),  # 4: 32 x 32 mm outline and M2 holes, zoomed to the board
        (89.5, 122.5, 16.0),  # 5: the placement card
        (126.0, 129.0, 1.0),  # 6: placed, J1 on the back
        (151.6, 154.0, 0.8),  # 7: "Now route it with 0.15 mm tracks ..."
        (154.5, 182.0, 14.0),  # 8: SOL plans 15 routes
        (413.5, 416.0, 1.0),  # 9: the routes land, with their vias
        (416.0, 452.0, 12.0),  # 10: the front GND pour lands
        (461.0, 464.0, 1.0),  # 11: both GND pours
        (480.0, 482.8, 1.0),  # 12: DRC: 0 errors, 0 warnings
        (822.5, 825.0, 0.8),  # 13: "Show me the camera-adapter board as a 3D render."
        (825.5, 845.5, 10.0),  # 14: SOL renders it
        (846.0, 849.0, 1.0),  # 15: the render, in the chat
        (866.0, 875.0, 3.0),  # 16: a click exports KiCad's 3D model
        (910.0, 921.0, 2.2),  # 17: the first turn of the board
    ],
    [],
)


class ElectricalBuilding(Step):
    dur = PCB_END + 0.4
    title = [
        (0.75, "SOL lays out the camera adapter board"),
        (K[7] + 0.2, "SOL routes and pours it"),
        (K[13] + 0.2, "Turn it in 3D, right in the chat"),
    ]
    index, active, done = "3 / 4", 1, 1
    take = "a2-screen-pcb.mov"
    pieces = PCB_PIECES
    PROMPT: Rect = (478, 930, 255, 140)
    PROMPT_VIEW = view(610, 865, 430)
    BOARD_VIEW = view(1180, 540, 960)  # SOL's chat beside the whole board
    CHAT_TOP = view(612, 330, 520)
    VIEWER_VIEW = view(570, 555, 660)
    moves = [
        (0.2, 1.3, PROMPT_VIEW),
        (K[1], K[1] + 1.0, FULL_SRC),
        (K[4] - 0.2, K[4] + 0.8, BOARD_VIEW),
        (K[7] - 0.3, K[7] + 0.7, PROMPT_VIEW),
        (K[8], K[8] + 1.0, BOARD_VIEW),
        (K[12] - 0.3, K[12] + 0.7, CHAT_TOP),
        (K[13] - 0.3, K[13] + 0.7, PROMPT_VIEW),
        (K[15] - 0.3, K[15] + 0.7, CHAT_TOP),
        (K[16] + 0.3, K[16] + 1.3, VIEWER_VIEW),
    ]
    beats = [
        Beat(0.6, K[1] - 0.3, PROMPT, "Lay out the board from its schematic"),
        Beat(K[4] + 0.7, K[5] - 0.1, (790, 60, 970, 980), "32 × 32 mm outline, M2 holes"),
        Beat(
            K[6] + 0.5,
            K[7] - 0.4,
            (1000, 90, 470, 240),
            "J1 on the back, J2 on the front",
        ),
        Beat(K[7] + 0.4, K[8] - 0.2, PROMPT, "Route it, pour GND, run DRC"),
        Beat(K[9] + 0.2, K[10] - 0.1, (1020, 300, 640, 440), "15 routes, 12 vias"),
        Beat(K[11] + 0.3, K[12] - 0.3, (790, 60, 970, 980), "GND poured on both layers"),
        Beat(K[12] + 0.3, K[13] - 0.3, (476, 244, 262, 42), "DRC: 0 errors, 0 warnings"),
        Beat(K[13] + 0.4, K[14] - 0.2, PROMPT, "Show it in 3D"),
        Beat(K[15] + 0.6, K[16] - 0.1, (490, 222, 222, 176), "KiCad's render, in the chat"),
        Beat(
            K[16] + 2.2,
            PCB_END - 0.3,
            (10, 262, 722, 590),
            "SOL generates a detailed 3D Model to seamlessly integrate into CAD & simulation "
            "domains",
        ),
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
    out = os.path.join(c.HERE, "demo-acts1-2-onshape.mp4")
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
    print(f"demo-acts1-2-onshape.mp4  {total:.1f}s")


if __name__ == "__main__":
    main()
