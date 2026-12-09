# Footage compositor (brand/demo)

`brand/demo/compose.py` holds the primitives and `compose_act12.py` is a full story cut built on them. For a new video, create a new `compose_<name>.py` that does `import compose as c`. Leave `compose.py` stable, because other cuts import it.

Contents: model · primitives · story-cut building blocks · a minimal new cut · audio · performance · gotchas

## The model

- The canvas is a float32 BGR array (1920×1080). Each frame starts from `background()`: near-black `#05070b` with a soft blue glow above the top edge.
- A **shot** is any object with `dur` and `frame(t, canvas)`, where `t` is shot-local seconds. The render loop places shots on the global timeline with overlaps, so one shot's exit crossfades into the next one's entrance.
- Everything is a pure function of `t`: no state carries between frames except the forward-only video readers. That is why you can render any single frame for a preview.
- Sources are read by `Clip(name, start)`. It runs one ffmpeg process per clip, reads forward only, and holds the last frame after the end. A backward jump needs a new `Clip`, which `Remap` handles for you.

## Primitives (compose.py)

| Name                                                                                  | Purpose                                                                                                                                                                                                                                                           |
| ------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `prog(t, a, b)`                                                                       | 0→1 over [a, b], clamped. The building block of every animation.                                                                                                                                                                                                  |
| `ease_io` (cubic in-out), `ease_out` (quint out)                                      | `ease_io` for camera moves and swaps; `ease_out` for things arriving (fast start, long soft landing).                                                                                                                                                             |
| `lerp`, `lerp_r`, `scale_about(rect, s)`                                              | Interpolate numbers and rects; scale a rect about its centre.                                                                                                                                                                                                     |
| `view(cx, cy, h)`                                                                     | A 16:9 source window of height `h` centred on (cx, cy), clamped inside the frame. Smaller `h` means a tighter zoom.                                                                                                                                               |
| `FULL` = (213.33, 190, 1493.33, 840)                                                  | The single-card position: 16:9, leaving room above for labels.                                                                                                                                                                                                    |
| `CAM_SQ`, `SCR_SPLIT`, `cam_src()`                                                    | The split layout: a square camera card beside a 16:9 screen card; `cam_src` cover-crops while the aspect morphs.                                                                                                                                                  |
| `Card(img, dst, src, op, hl, hl_a, radius, note, extra)` and `draw_card`              | Warps a source window onto a rounded card with a soft analytic shadow and a hairline border. The optional highlight dims everything outside `hl` by 50%, then draws a blue glow, a stroke and a callout pill (`note`). `extra` adds more highlight boxes at once. |
| `draw_note`                                                                           | Draws the callout pill. It sits right of the highlight, else left, else below, else inside, and rises 10 px as it fades in.                                                                                                                                       |
| `text_patch(text, font, size)` and `draw_text(canvas, patch, color, x, y, a, center)` | Text, rendered once and cached, placed sub-pixel by an affine warp so it can glide without stepping.                                                                                                                                                              |
| `Labels(section, captions)` and `draw_labels`                                         | The mono small section label (y=86, `ACCENT_SOFT`) over a 42 px caption (y=116). Captions change at given times and rise and fade.                                                                                                                                |
| `enter_exit(t, dur)`                                                                  | Shot-level opacity and scale: rises in from 0.965, settles out to 0.985.                                                                                                                                                                                          |
| `crossfade(first, second, x)`                                                         | Blends two sources, reading only the one or ones visible.                                                                                                                                                                                                         |
| `draw_orb(canvas, cx, cy, r, a)`                                                      | The SOL orb: off-centre highlight `#dbe9ff → #8fbcff → #4c8dff` plus glow.                                                                                                                                                                                        |
| `EndCard`                                                                             | The orb grows in, then "Solus" and then "solusforge.com" rise in, then everything fades.                                                                                                                                                                          |

Masks are signed-distance fields (`sdf_box`), so rounded corners, strokes and glows are anti-aliased at any sub-pixel position. Never draw with integer-rect `cv2.rectangle` on the canvas, because it shimmers during moves.

## Story-cut building blocks (compose_act12.py)

Copy these into a new cut, or import them, since `compose_act12` is importable.

- **`Piece(t0, src, speed, xf)`** is one run of a source: from shot time `t0`, play source time `src` onward at `speed`, crossfading for `xf` seconds from the previous piece. A jump in source time therefore reads as a soft page change rather than a hard cut.
- **`timeline(segments, gaps)`** takes `(src_start, src_end, speed)` segments and lays them back to back. It returns `(pieces, starts, end)`. Name the starts list after the shot (`U`, `K`, `C`) and anchor everything to it: `U[3] + 0.4`. `gaps` steps over known glitches inside a segment, such as a reload blip, with a 0.15 s crossfade.
- **`Remap(take, pieces)`** gives each piece its own `Clip`. `at(t)` returns the right frame, crossfaded at piece boundaries.
- **`camera(moves, t)`**: `moves` is a list of `(a, b, view)`. Each one eases from wherever the camera was to `view` over [a, b]. Start the list from `FULL_SRC`. To pull out to the whole screen, move to `FULL_SRC`.
- **`Beat(a, b, rect, note, extra)`** and `beat_at`: a highlight visible over [a, b], eased in for 0.6 s and out for 0.4 s. `rect` is in _source_ pixels, so it stays on target while the camera moves.
- **`Step`** is a shot class you configure with class attributes: `dur`, `title` (caption changes), `index` ("2 / 4"), `active` and `done` (tracker state), `take`, `pieces`, `moves`, `beats`, and `first`/`last`. Steps in a sequence keep the card in place and crossfade their content for `STEP_XF` = 0.7 s. Only the first step rises in and only the last settles out.
- **`draw_tracker`** is the "CAD · Electronics · Code" progress row at the right, above the card. A step is pending (grey), active (white with a blue dot) or done (soft blue).
- **`Intro`** is a left-aligned title and subtitle where the card's left edge will be, so the eye is already in place when the card arrives.

## A minimal new cut

```python
import compose as c
from compose_act12 import Step, Beat, timeline, Intro
from compose import view, FULL_SRC

PIECES, T, END = timeline([
    (4.0, 7.0, 0.8),     # 0: the prompt, readable
    (8.0, 60.0, 15.0),   # 1: the agent works, fast
    (61.0, 64.0, 1.0),   # 2: the result, held
], [])

class Build(Step):
    first = last = True
    dur = END + 0.4
    title = [(0.75, "SOL builds the bracket")]
    index, active, done = "1 / 1", -1, 0
    take = "my-take.mov"          # in brand/demo/raw/, normalised with cut_source.py
    pieces = PIECES
    moves = [(0.2, 1.3, view(600, 860, 430)), (T[1], T[1] + 1.0, FULL_SRC),
             (T[2] - 0.3, T[2] + 0.7, view(1300, 520, 520))]
    beats = [Beat(0.6, T[1] - 0.3, (478, 930, 255, 140), "Make me a bracket"),
             Beat(T[2] + 0.4, END - 0.3, (1100, 300, 500, 450), "Built, checked, done")]
```

Then copy `main()` from `compose_act12.py`. Set your shot list, the overlaps between shots (0.5 after an intro, `STEP_XF` between steps, `c.OVERLAP` before the end card) and a **new output filename**.

When `STORY` or `STEPS` differ, either pass them in or copy `Step` and `draw_tracker` into the new file. Don't edit `compose_act12.py` for an unrelated video.

## Audio

- Music bed: "Brainiac" (Mixkit, free licence), `brand/motion/audio/brainiac-mixkit-167.mp3`, 106 s, at **-21 dB** under a demo. It fades in over 1.5 s and out over the last 3 s.
- Cuts longer than the track: play 0–80 s, then `acrossfade=d=3` back to the 40 s mark (the filter graph is at the end of `compose_act12.main`). For short pieces, start where the music is already moving (`MUSIC_START = 42.5`) rather than at the track intro.
- Video is encoded first (`libx264 -crf 15 -preset medium yuv420p`), then muxed with `-c:v copy` and `aac 192k` and `+faststart`.
- Demo cuts have no UI sound effects. The motion piece synthesises them; see motion-html.md.

## Performance

About 4–5× slower than real time at 1080p60 (a 140 s cut takes about 10 minutes). Run full renders in the background with output to a log file, and preview with stills. The costs are `draw_card` warps and SDF masks over large bboxes, so keep highlight and glow regions tight.

## Gotchas

- `Clip` assumes the source matches the canvas exactly in size and fps. A 30 fps or 2560-wide source plays at the wrong speed or crashes on reshape, so normalise first with `cut_source.py`.
- `W, H` are module constants in `compose.py`. A vertical reel needs a copy with `W, H = 1080, 1920` and a new `FULL` and `view()` aspect (see formats.md). Do not change the shared module in place.
- A source time past the end of the clip holds the last frame silently. If a shot freezes, check the segment ends against `ffprobe` durations.
- When two beats overlap in time, `beat_at` returns the first one. Leave at least 0.3 s between `b` of one beat and `a` of the next.
- Caption changes inside a step: the outgoing caption fades out over 0.25 s from the next one's start time. Space them at least about 2.5 s apart so each can be read.
- `FONTS` must contain `plex-sans-latin-{400,500,600}.ttf` and `plex-mono-latin-400.ttf`. `setup_env.sh` makes them.
