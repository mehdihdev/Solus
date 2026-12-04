#!/usr/bin/env python3
"""Solus demo v2 — camera and Solus side by side on the brand canvas.

Every frame is a pure function of time: cards, zooms and highlights are eased
rectangles drawn with sub-pixel affine warps and analytic (SDF) masks, so motion
stays fluid at 60 fps. Sources are the takes in raw/ (all 1920x1080 @ 60 fps).

Deps (not repo deps): numpy, opencv-python-headless, pillow, and ffmpeg on PATH.
Usage: FONTS=<dir with plex-*.ttf> python compose.py   -> solus-demo.mp4
"""

from __future__ import annotations

import math
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

import cv2  # type: ignore[import-not-found]
import numpy as np
from PIL import Image, ImageDraw, ImageFont

FPS, W, H = 60, 1920, 1080
HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(HERE, "raw")
BUILD = os.path.join(HERE, "build")
FONTS = os.environ["FONTS"]
MUSIC = os.path.join(HERE, "..", "motion", "audio", "brainiac-mixkit-167.mp3")
MUSIC_START, MUSIC_DB = 42.5, -21  # track is 106.4 s; 42.5 leaves room for the full cut
OVERLAP = 0.5  # seconds each shot's exit shares with the next shot's entrance
FFMPEG = "/opt/homebrew/bin/ffmpeg"  # pinned binary (CLAUDE.md §7)

BG = np.array([11, 7, 5], np.float32)  # #05070b (BGR)
ACCENT = np.array([255, 141, 76], np.float32)  # #4c8dff
ACCENT_SOFT = np.array([255, 188, 143], np.float32)  # #8fbcff
WHITE = np.array([255, 255, 255], np.float32)

Rect = tuple[float, float, float, float]  # x, y, w, h


# ----------------------------------------------------------------- easing


def clamp(x: float, a: float = 0.0, b: float = 1.0) -> float:
    return max(a, min(b, x))


def prog(t: float, a: float, b: float) -> float:
    return clamp((t - a) / (b - a))


def ease_io(x: float) -> float:  # cubic in-out
    return 4 * x**3 if x < 0.5 else 1 - (-2 * x + 2) ** 3 / 2


def ease_out(x: float) -> float:  # quint out: quick start, long soft landing
    return 1 - (1 - x) ** 5


def lerp(a: float, b: float, x: float) -> float:
    return a + (b - a) * x


def lerp_r(r0: Rect, r1: Rect, x: float) -> Rect:
    return tuple(lerp(a, b, x) for a, b in zip(r0, r1, strict=True))  # type: ignore[return-value]


def scale_about(r: Rect, s: float) -> Rect:
    x, y, w, h = r
    return (x + w * (1 - s) / 2, y + h * (1 - s) / 2, w * s, h * s)


def view(cx: float, cy: float, h: float) -> Rect:
    """A 16:9 source window centred on (cx, cy), kept inside the frame."""
    w = h * 16 / 9
    return (clamp(cx - w / 2, 0, W - w), clamp(cy - h / 2, 0, H - h), w, h)


FULL_SRC: Rect = (0, 0, W, H)
FULL: Rect = (213.33, 190, 1493.33, 840)  # single card
CAM_SQ: Rect = (120, 315, 590, 590)  # split: camera square
SCR_SPLIT: Rect = (750, 315, 1050, 590.625)  # split: screen 16:9


def cam_src(dst: Rect, cx_full: float = 960, cx_sq: float = 540) -> Rect:
    """Cover-crop of a camera frame for a card whose aspect morphs 16:9 -> 1:1."""
    aspect = dst[2] / dst[3]
    w = H * aspect
    x = lerp(cx_sq, cx_full, (aspect - 1) / (16 / 9 - 1)) - w / 2
    return (clamp(x, 0, W - w), 0, w, H)


# ----------------------------------------------------------------- sources


class Clip:
    """Forward-only frame reader; asking for a time past the end holds the last frame."""

    def __init__(self, name: str, start: float = 0.0) -> None:
        self.start = start
        self.proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
            [
                FFMPEG,
                "-v",
                "error",
                "-ss",
                f"{start}",
                "-i",
                os.path.join(RAW, name),
                "-f",
                "rawvideo",
                "-pix_fmt",
                "bgr24",
                "-",
            ],
            stdout=subprocess.PIPE,
        )
        self.idx, self.eof = -1, False
        self.frame: np.ndarray | None = None

    def at(self, src_t: float) -> np.ndarray:
        want = max(0, round((src_t - self.start) * FPS))
        while self.idx < want and not self.eof:
            buf = self.proc.stdout.read(W * H * 3)  # type: ignore[union-attr]
            if len(buf) < W * H * 3:
                self.eof = True
                break
            self.frame = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
            self.idx += 1
        if self.frame is None:
            raise RuntimeError("clip produced no frames")
        return self.frame


def crossfade(
    first: Callable[[], np.ndarray], second: Callable[[], np.ndarray], x: float
) -> np.ndarray:
    """Blend two sources; only reads the one(s) actually visible."""
    if x <= 0:
        return first()
    if x >= 1:
        return second()
    return np.asarray(cv2.addWeighted(first(), 1 - x, second(), x, 0))


# ----------------------------------------------------------------- drawing


def sdf_box(bx: int, by: int, bw: int, bh: int, r: Rect, rad: float) -> np.ndarray:
    """Signed distance to a rounded rect, sampled on pixel centres of a bbox."""
    x, y, w, h = r
    xs = np.arange(bw, dtype=np.float32) + bx + 0.5 - (x + w / 2)
    ys = np.arange(bh, dtype=np.float32) + by + 0.5 - (y + h / 2)
    qx = (np.abs(xs) - (w / 2 - rad))[None, :]
    qy = (np.abs(ys) - (h / 2 - rad))[:, None]
    out = np.sqrt(np.maximum(qx, 0) ** 2 + np.maximum(qy, 0) ** 2)
    return np.asarray(out + np.minimum(np.maximum(qx, qy), 0) - rad, np.float32)


def bbox(r: Rect, pad: float) -> tuple[int, int, int, int]:
    x0, y0 = max(0, int(math.floor(r[0] - pad))), max(0, int(math.floor(r[1] - pad)))
    x1 = min(W, int(math.ceil(r[0] + r[2] + pad)))
    y1 = min(H, int(math.ceil(r[1] + r[3] + pad)))
    return x0, y0, x1 - x0, y1 - y0


def smoothstep(a: float, b: float, x: np.ndarray) -> np.ndarray:
    u = np.clip((x - a) / (b - a), 0, 1)
    return u * u * (3 - 2 * u)


@dataclass
class Card:
    img: np.ndarray
    dst: Rect  # where the card sits on the canvas
    src: Rect  # which part of the source fills it (same aspect as dst)
    op: float = 1.0
    hl: Rect | None = None  # highlight, in source coordinates
    hl_a: float = 0.0
    radius: float = 22.0
    note: str | None = None  # short callout beside the highlight
    #: further highlights shown with the first, each with an optional callout
    extra: tuple[tuple[Rect, str | None], ...] = ()


def draw_card(canvas: np.ndarray, c: Card) -> None:
    if c.op <= 0.002:
        return
    x, y, w, h = c.dst
    sx, sy, sw, sh = c.src
    s = w / sw

    # Soft drop shadow (analytic, offset down).
    shadow_r = (x, y + 22, w, h)
    bx, by, bw, bh = bbox(shadow_r, 70)
    d = sdf_box(bx, by, bw, bh, shadow_r, c.radius + 10)
    sa = (1 - smoothstep(-30, 60, d)) * 0.55 * c.op
    region = canvas[by : by + bh, bx : bx + bw]
    region *= (1 - sa)[..., None]

    # The card itself: sub-pixel warp of the source window into the card rect.
    bx, by, bw, bh = bbox(c.dst, 2)
    m = np.array([[s, 0, x - sx * s - bx], [0, s, y - sy * s - by]], np.float32)
    flags = cv2.INTER_AREA if s < 0.999 else cv2.INTER_CUBIC
    if s < 0.999:  # pre-shrink for clean downsampling, then fine-place with a warp
        small = cv2.resize(c.img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        m = np.array([[1, 0, x - sx * s - bx], [0, 1, y - sy * s - by]], np.float32)
        warped = cv2.warpAffine(small, m, (bw, bh), flags=cv2.INTER_LINEAR)
    else:
        warped = cv2.warpAffine(c.img, m, (bw, bh), flags=flags)
    warped = warped.astype(np.float32)
    d = sdf_box(bx, by, bw, bh, c.dst, c.radius)
    a = np.clip(0.5 - d, 0, 1)

    hl_d = None
    marks: list[tuple[Rect, str | None]] = []
    if c.hl is not None and c.hl_a > 0.002:
        for (hx, hy, hw, hh), text in ((c.hl, c.note), *c.extra):
            marks.append(((x + (hx - sx) * s, y + (hy - sy) * s, hw * s, hh * s), text))
        union = np.minimum.reduce([sdf_box(bx, by, bw, bh, hr, 12) for hr, _ in marks])
        hl_d = union
        inside = np.clip(0.5 - union, 0, 1)
        warped *= (1 - 0.5 * c.hl_a * (1 - inside))[..., None]  # dim the rest

    region = canvas[by : by + bh, bx : bx + bw]
    ca = (a * c.op)[..., None]
    region[:] = region * (1 - ca) + warped * ca

    # Hairline border so the card reads against the canvas.
    ring = (np.clip(0.5 - d, 0, 1) - np.clip(-0.5 - d, 0, 1)) * 0.10 * c.op
    region[:] = region * (1 - ring[..., None]) + WHITE * ring[..., None]

    if hl_d is not None:
        glow = np.where(hl_d > 0, np.exp(-hl_d / 14), 0) * 0.45
        stroke = np.clip(1.6 - np.abs(hl_d), 0, 1)
        ga = (np.maximum(glow, stroke) * a * c.op * c.hl_a)[..., None]
        region[:] = region * (1 - ga) + ACCENT * ga
        for hr, text in marks:
            if text:
                draw_note(canvas, text, hr, c.dst, c.op * c.hl_a)


NOTE_BG = np.array([30, 18, 12], np.float32)  # #0c121e (BGR)


def draw_note(canvas: np.ndarray, text: str, hr: Rect, card: Rect, a: float) -> None:
    """A small pill beside the highlight: right, else left, else below, else inside."""
    patch = text_patch(text, "plex-sans-latin-500.ttf", 24)
    pw, ph, gap, m = patch.shape[1] + 52, 48.0, 18.0, 18.0
    hx, hy, hw, hh = hr
    cx, cy, cw, ch = card
    top = clamp(hy + 14, cy + m, cy + ch - m - ph)
    spots = [
        (hx + hw + gap, top, hx + hw + gap + pw <= cx + cw - m),
        (hx - gap - pw, top, hx - gap - pw >= cx + m),
        (hx + 14, hy + hh + gap, hy + hh + gap + ph <= cy + ch - m),
    ]
    x, y = next(((sx, sy) for sx, sy, ok in spots if ok), (hx + 18, hy + hh - ph - 18))
    x = clamp(x, cx + m, cx + cw - m - pw)
    y += (1 - a) * 10  # rises into place as it fades in
    pill = (x, y, pw, ph)
    bx, by, bw, bh = bbox(pill, 2)
    d = sdf_box(bx, by, bw, bh, pill, ph / 2)
    fill = (np.clip(0.5 - d, 0, 1) * 0.94 * a)[..., None]
    ring = ((np.clip(0.5 - d, 0, 1) - np.clip(-0.9 - d, 0, 1)) * 0.85 * a)[..., None]
    region = canvas[by : by + bh, bx : bx + bw]
    region[:] = region * (1 - fill) + NOTE_BG * fill
    region[:] = region * (1 - ring) + ACCENT * ring
    dot = (x + 20, y + ph / 2 - 4, 8.0, 8.0)
    bx, by, bw, bh = bbox(dot, 2)
    da = (np.clip(0.5 - sdf_box(bx, by, bw, bh, dot, 4), 0, 1) * a)[..., None]
    region = canvas[by : by + bh, bx : bx + bw]
    region[:] = region * (1 - da) + ACCENT_SOFT * da
    draw_text(canvas, patch, WHITE, x + 36, y + 8, a)


@lru_cache(maxsize=64)
def text_patch(text: str, font: str, size: int) -> np.ndarray:
    f = ImageFont.truetype(os.path.join(FONTS, font), size)
    left, top, right, bottom = f.getbbox(text)
    img = Image.new("L", (int(right - left) + 8, int(bottom - top) + 8 + size // 3), 0)
    ImageDraw.Draw(img).text((4 - left, 4 - top), text, font=f, fill=255)
    return np.asarray(img, np.float32) / 255


def draw_text(
    canvas: np.ndarray,
    patch: np.ndarray,
    color: np.ndarray,
    x: float,
    y: float,
    a: float,
    center: bool = False,
) -> None:
    if a <= 0.002:
        return
    ph, pw = patch.shape
    if center:
        x -= pw / 2
    ix, iy = int(math.floor(x)), int(math.floor(y))
    m = np.array([[1, 0, x - ix], [0, 1, y - iy]], np.float32)
    p = cv2.warpAffine(patch, m, (pw, ph), flags=cv2.INTER_LINEAR)
    x0, y0, x1, y1 = max(ix, 0), max(iy, 0), min(ix + pw, W), min(iy + ph, H)
    p = p[y0 - iy : y1 - iy, x0 - ix : x1 - ix][..., None] * a
    region = canvas[y0:y1, x0:x1]
    region[:] = region * (1 - p) + color * p


def background() -> np.ndarray:
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    glow = np.exp(-(((xx - W / 2) / 1000) ** 2 + ((yy + 260) / 560) ** 2))[..., None]
    return np.asarray(BG + glow * (ACCENT - BG) * 0.16, np.float32)


@dataclass
class Labels:
    section: str
    captions: list[tuple[float, str]]  # (start time, text)


def draw_labels(canvas: np.ndarray, lab: Labels, t: float, x: float, a: float) -> None:
    draw_text(canvas, text_patch(lab.section, "plex-mono-latin-400.ttf", 21), ACCENT_SOFT, x, 86, a)
    for i, (start, text) in enumerate(lab.captions):
        end = lab.captions[i + 1][0] if i + 1 < len(lab.captions) else 1e9
        k_in = ease_out(prog(t, start + 0.15, start + 0.75))
        k_out = ease_io(prog(t, end, end + 0.25))
        ca = k_in * (1 - k_out) * a
        dy = (1 - k_in) * 14 - k_out * 8
        draw_text(canvas, text_patch(text, "plex-sans-latin-500.ttf", 42), WHITE, x, 116 + dy, ca)


# ----------------------------------------------------------------- shots


class Shot(Protocol):
    dur: float

    def frame(self, t: float, canvas: np.ndarray) -> None: ...


def enter_exit(t: float, dur: float) -> tuple[float, float]:
    """Shot-level opacity and scale: soft rise in, gentle settle out."""
    e = ease_out(prog(t, 0.0, 0.8))
    x = ease_io(prog(t, dur - 0.55, dur))
    return e * (1 - x), lerp(0.965, 1, e) * lerp(1, 0.985, x)


class Onboarding:
    dur = 11.0
    labels = Labels("01", [(0.3, "Robot Onboarding")])

    def __init__(self) -> None:
        self.cam = Clip("1a-cam-plug-lerobot.mov", 18.5)  # plug-in at ~20–23 s
        self.cam_after = Clip("1a-cam-plug-lerobot.mov", 49.0)  # sharp, settled
        self.scr = Clip("1b-screen-lerobot.mov", 0.0)

    def frame(self, t: float, canvas: np.ndarray) -> None:
        op, sc = enter_exit(t, self.dur)
        m = ease_io(prog(t, 4.6, 5.9))
        dst = scale_about(lerp_r(FULL, CAM_SQ, m), sc)
        xf = ease_io(prog(t, 4.8, 5.7))  # swap to the settled take during the move
        img = crossfade(
            lambda: self.cam.at(18.5 + t), lambda: self.cam_after.at(49.0 + max(0.0, t - 4.8)), xf
        )
        draw_card(canvas, Card(img, dst, cam_src(dst), op))

        e2 = ease_out(prog(t, 5.5, 6.6))
        if e2 > 0:
            sdst = scale_about(SCR_SPLIT, sc)
            sdst = (sdst[0] + (1 - e2) * 70, *sdst[1:])
            z = ease_io(prog(t, 6.8, 8.0))
            src = lerp_r(FULL_SRC, view(900, 560, 640), z)
            card = Card(
                self.scr.at(0.2 + max(0.0, t - 5.1) * 0.5),
                sdst,
                src,
                op * e2,
                hl=(512, 392, 705, 385),
                hl_a=ease_out(prog(t, 7.7, 8.4)),
                note="Arm and motors found",
            )
            draw_card(canvas, card)
        draw_labels(canvas, self.labels, t, lerp(FULL[0], CAM_SQ[0], m), op)


class Electronics:
    dur = 14.5
    labels = Labels("02", [(0.3, "SOL Agentic Building")])
    SOL_PANEL: Rect = (990, 374, 270, 608)
    KICAD: Rect = (786, 411, 904, 615)

    def __init__(self) -> None:
        self.scr = Clip("3-screen-kicad.mov", 12.5)

    @staticmethod
    def src_time(t: float) -> float:
        if t < 3.0:  # prompt on screen; the panel is still until 13.6 s
            return 12.5 + min(t, 1.1)
        if t < 7.483:  # SOL thinking, 6x
            return 13.6 + (t - 3.0) * 6
        if t < 9.983:  # KiCad opening, 2x
            return 40.5 + (t - 7.483) * 2
        return 45.5 + (t - 9.983)

    def frame(self, t: float, canvas: np.ndarray) -> None:
        op, sc = enter_exit(t, self.dur)
        z1 = ease_io(prog(t, 0.5, 1.8))
        z2 = ease_io(prog(t, 9.4, 10.8))
        z3 = ease_io(prog(t, 10.8, 14.5))
        v1, v2, v3 = view(1125, 680, 720), view(1238, 718, 650), view(1238, 705, 590)
        src = lerp_r(lerp_r(lerp_r(FULL_SRC, v1, z1), v2, z2), v3, z3)
        # The highlight leaves the SOL panel as KiCad pops up over it, and returns on KiCad.
        if t < 9.0:
            hl, note = self.SOL_PANEL, "SOL plans the wiring"
            hl_a = ease_out(prog(t, 1.4, 2.1)) * (1 - ease_io(prog(t, 8.4, 8.8)))
        else:
            hl, note = self.KICAD, "Drawn into the schematic"
            hl_a = ease_out(prog(t, 10.7, 11.4))
        img = self.scr.at(self.src_time(t))
        card = Card(img, scale_about(FULL, sc), src, op, hl, hl_a, note=note)
        draw_card(canvas, card)
        draw_labels(canvas, self.labels, t, FULL[0], op)


class NewHardware:
    dur = 17.5
    labels = Labels("03", [(0.3, "Adding Custom Hardware to Project")])
    TOAST: Rect = (1296, 280, 290, 92)
    HW_CARD: Rect = (560, 364, 716, 118)

    def __init__(self) -> None:
        self.fsr = Clip("4a-cam-fsr-on-gripper.mov", 1.5)
        self.uno = Clip("4b-cam-plug-arduino.mov", 1.0)  # LED on at 5.0 s
        self.scr = Clip("5-screen-arduino-take1.mov", 4.5)  # toast at 8.0 s

    @staticmethod
    def scr_time(t: float) -> float:  # LED (t=10.0) lands on the toast (8.0 s)
        if t < 12.6:  # toast, then the Open Hardware click at 10.6 s
            return 8.0 + (t - 10.0)
        # Cut straight to the Hardware page as the detected card fades in (20.8 s),
        # skipping 10.6-20.8 s: a "Plug in your hardware" state that is a known bug.
        return min(20.8 + (t - 12.6), 21.7)

    def frame(self, t: float, canvas: np.ndarray) -> None:
        op, sc = enter_exit(t, self.dur)
        m = ease_io(prog(t, 6.3, 7.6))
        dst = scale_about(lerp_r(FULL, CAM_SQ, m), sc)
        xf = ease_io(prog(t, 5.6, 6.4))
        img = crossfade(
            lambda: self.fsr.at(1.5 + t * 3), lambda: self.uno.at(max(1.0, 1.0 + (t - 6.0))), xf
        )
        draw_card(canvas, Card(img, dst, cam_src(dst), op))

        e2 = ease_out(prog(t, 7.1, 8.2))
        if e2 > 0:
            sdst = scale_about(SCR_SPLIT, sc)
            sdst = (sdst[0] + (1 - e2) * 70, *sdst[1:])
            zt = ease_io(prog(t, 10.3, 11.5))
            zc = ease_io(prog(t, 12.7, 14.0))
            src = lerp_r(lerp_r(FULL_SRC, view(1180, 420, 520), zt), view(920, 470, 560), zc)
            toast_a = ease_out(prog(t, 10.8, 11.4)) * (1 - ease_io(prog(t, 12.3, 12.8)))
            card_a = ease_out(prog(t, 13.9, 14.6))
            if t < 13:
                hl, hl_a, note = self.TOAST, toast_a, "USB device plugged in"
            else:
                hl, hl_a, note = self.HW_CARD, card_a, "Arduino Uno R3 recognised"
            img = self.scr.at(self.scr_time(t))
            draw_card(canvas, Card(img, sdst, src, op * e2, hl, hl_a, note=note))
        draw_labels(canvas, self.labels, t, lerp(FULL[0], CAM_SQ[0], m), op)


class Coding:
    dur = 15.5
    labels = Labels("04", [(0.3, "SOL Agentic Coding")])
    SOL_PANEL: Rect = (898, 320, 264, 598)
    VSCODE: Rect = (830, 106, 1050, 810)

    def __init__(self) -> None:
        self.scr = Clip("6-screen-coding.mov", 2.9)

    @staticmethod
    def src_time(t: float) -> float:
        if t < 2.0:  # prompt sent at ~3.5 s
            return 2.9 + t * 0.75
        if t < 6.8:  # SOL reading the repo and writing files, ~10x
            return 4.4 + (t - 2.0) * 9.7
        if t < 8.55:  # easing into the answer, 2x
            return 51.0 + (t - 6.8) * 2
        if t < 10.5:  # "Added and verified three starter files", real time
            return 54.5 + (t - 8.55)
        return 56.45 + (t - 10.5) * 1.5  # VS Code shows the new files

    def frame(self, t: float, canvas: np.ndarray) -> None:
        op, sc = enter_exit(t, self.dur)
        z1 = ease_io(prog(t, 0.4, 1.7))
        z2 = ease_io(prog(t, 7.6, 9.0))
        z3 = ease_io(prog(t, 10.9, 12.4))
        v1, v2, v3 = view(1030, 615, 700), view(1018, 590, 560), view(1355, 510, 840)
        src = lerp_r(lerp_r(lerp_r(FULL_SRC, v1, z1), v2, z2), v3, z3)
        if t < 11.0:
            hl = self.SOL_PANEL
            note = "SOL reads the repo and writes the code"
            hl_a = ease_out(prog(t, 1.2, 1.9)) * (1 - ease_io(prog(t, 10.6, 11.0)))
        else:
            hl, note = self.VSCODE, "New files, ready in VS Code"
            hl_a = ease_out(prog(t, 12.0, 12.7))
        img = self.scr.at(self.src_time(t))
        card = Card(img, scale_about(FULL, sc), src, op, hl, hl_a, note=note)
        draw_card(canvas, card)
        draw_labels(canvas, self.labels, t, FULL[0], op)


class EndCard:
    dur = 4.2

    def frame(self, t: float, canvas: np.ndarray) -> None:
        out = 1 - ease_io(prog(t, 3.4, 4.2))
        r = 46 * ease_out(prog(t, 0.0, 1.0))
        if r > 0.5:
            draw_orb(canvas, 960, 455, r, out)
        k1, k2 = ease_out(prog(t, 0.35, 1.2)), ease_out(prog(t, 0.6, 1.45))
        draw_text(
            canvas,
            text_patch("Solus", "plex-sans-latin-600.ttf", 96),
            WHITE,
            960,
            548 + (1 - k1) * 16,
            k1 * out,
            center=True,
        )
        draw_text(
            canvas,
            text_patch("solusforge.com", "plex-mono-latin-400.ttf", 30),
            ACCENT_SOFT,
            960,
            680 + (1 - k2) * 12,
            k2 * out,
            center=True,
        )


def draw_orb(canvas: np.ndarray, cx: float, cy: float, r: float, a: float) -> None:
    """The SOL orb: off-centre highlight #dbe9ff → #8fbcff → #4c8dff plus a soft glow."""
    bx, by, bw, bh = bbox((cx - r, cy - r, 2 * r, 2 * r), r * 1.6)
    xs = np.arange(bw, dtype=np.float32)[None, :] + bx + 0.5
    ys = np.arange(bh, dtype=np.float32)[:, None] + by + 0.5
    dist = np.sqrt((xs - cx) ** 2 + (ys - cy) ** 2)
    hd = np.sqrt((xs - (cx - 0.32 * r)) ** 2 + (ys - (cy - 0.36 * r)) ** 2) / (1.35 * r)
    hi, mid = np.array([255, 233, 219], np.float32), ACCENT_SOFT
    u = np.clip(hd, 0, 1)[..., None]
    col = np.where(
        u < 0.45, hi + (mid - hi) * (u / 0.45), mid + (ACCENT - mid) * ((u - 0.45) / 0.55)
    )
    disc = np.clip(r - dist + 0.5, 0, 1)
    glow = np.exp(-np.maximum(dist - r * 0.6, 0) / (r * 0.55)) * 0.55
    region = canvas[by : by + bh, bx : bx + bw]
    ga = (glow * (1 - disc) * a)[..., None]
    region[:] = region * (1 - ga) + ACCENT * ga
    da = (disc * a)[..., None]
    region[:] = region * (1 - da) + col * da


# ----------------------------------------------------------------- render


def main() -> None:
    os.makedirs(BUILD, exist_ok=True)
    video = os.path.join(BUILD, "v2-video.mp4")
    enc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
        [
            FFMPEG,
            "-v",
            "error",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{W}x{H}",
            "-r",
            str(FPS),
            "-i",
            "-",
            "-c:v",
            "libx264",
            "-crf",
            "15",
            "-preset",
            "medium",
            "-pix_fmt",
            "yuv420p",
            video,
        ],
        stdin=subprocess.PIPE,
    )
    bg = background()
    # Consecutive shots overlap so each one's exit crossfades into the next one's entrance.
    shots: list[Shot] = [Onboarding(), Electronics(), NewHardware(), Coding(), EndCard()]
    starts: list[float] = []
    at = 0.0
    for shot in shots:
        starts.append(at)
        at += shot.dur - OVERLAP
    total = at + OVERLAP
    for n in range(round(total * FPS)):
        t = n / FPS
        canvas = bg.copy()
        for shot, start in zip(shots, starts, strict=True):
            if start <= t < start + shot.dur:
                shot.frame(t - start, canvas)
        enc.stdin.write(np.clip(canvas + 0.5, 0, 255).astype(np.uint8).tobytes())  # type: ignore[union-attr]
        if n % (5 * FPS) == 0:
            print(f"{t:.0f}s / {total:.1f}s", flush=True)
    enc.stdin.close()  # type: ignore[union-attr]
    enc.wait()

    fade_out = total - 3.0
    subprocess.run(  # noqa: S603 - fixed argv, no shell
        [
            FFMPEG,
            "-v",
            "error",
            "-y",
            "-i",
            video,
            "-ss",
            str(MUSIC_START),
            "-i",
            MUSIC,
            "-filter_complex",
            f"[1:a]atrim=0:{total},asetpts=PTS-STARTPTS,volume={MUSIC_DB}dB,"
            f"afade=t=in:d=1.5,afade=t=out:st={fade_out}:d=3[a]",
            "-map",
            "0:v",
            "-map",
            "[a]",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
            "-movflags",
            "+faststart",
            os.path.join(HERE, "solus-demo.mp4"),
        ],
        check=True,
    )
    print(f"solus-demo.mp4  {total:.1f}s")


if __name__ == "__main__":
    main()
