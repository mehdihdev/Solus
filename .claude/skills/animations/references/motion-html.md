# HTML motion pieces (brand/motion)

Use this engine when there is no footage: UI drawn as HTML and CSS, the orb, kinetic type, a loop for the website, or a logo sting. The reference build is `brand/motion/showcase.html`, which produces `solus-showcase.mp4` (28.48 s loop, 14 bars at 118 BPM). Read its README for the act-by-act breakdown.

## The one rule: `seek(t)` is the only renderer

The page exposes `window.seek(t)` and `window.SHOWCASE` (`{P, T, FRAMES, FPS, CUES}`). `seek` sets every style as a pure function of `t`. There are **no CSS transitions, no timers and no state between frames.** That is what makes it possible to:

- render any frame in any order, across parallel browser pages;
- render subframes for motion blur;
- make a loop exact (frame N equals frame 0).

URL modes: `showcase.html?play` (real-time loop), `?t=12.5` (frozen frame), `?debug` (bar.beat readout).

## Motion vocabulary

- **Closed-form springs**, `step(t, {r, d})`: the step response of a damped spring, where `r` is response time and `d` is damping. House damping is **0.94–1.0**, which gives no visible overshoot. The user does not want bounce. Presets in `SP`: `morph`, `snap`, `lead`, `trail`, `cam`, `move`, `drag`, `fadeIn`, `fadeOut`, `count`, `slow`, `release`.
- **`track(v0, [[t, value, spring], …])`**: a value that changes target many times is the _sum_ of one spring per change, so it stays pure in `t` and a retarget mid-flight is smooth.
- **`liquid(v0, [[t, left, right], …])`**: an indicator (toggle knob, tab underline, segmented control) whose two edges ride separate springs. The leading edge is faster than the trailing one, so the pill stretches in the direction of travel.
- **`vis(t, tIn, tOut)`** for fade windows; **`pulse(t, t0)`** for press feedback.
- **One shape**: the orb is a single keyframed rect (x, y, w, h, radius, fill) that morphs into each UI panel and back. It never cuts. The camera (`cam.x/y/s`) is a separate track.
- **Direct manipulation**: a dragged control's value is computed from the cursor while it is held, and springs back from wherever it was released.
- **Seamless loop**: the final state is offset by a multiple of the background dot grid (`HOME` = 1360, 280 on a 40 px grid), so the last frame matches the first, including cursor position and speed.

## Music-first timing

1. `python3 tools/beatgrid.py` builds a spectral-flux onset envelope, finds tempo and phase with a comb search, and takes downbeats from the >5 kHz crash cymbals. It writes `audio/beatgrid.json` and a loop `audio/loop.wav`.
2. In the page, `B(bar, beat)` converts musical time to seconds. Put act changes on crashes (bars 1, 5, 9) and UI events on beats.

## Pipeline

```bash
cd brand/motion
python3 tools/beatgrid.py            # tempo + crash-aligned loop
node tools/render.mjs beats          # one still per beat + render/beats-sheet.png (review this first)
node tools/render.mjs cues           # the page's CUES -> audio/cues.json
node tools/render.mjs frames 6       # 4 subframes per frame, 6 pages in parallel -> render/sub/*.jpg
python3 tools/mix.py                 # synthesised UI sounds at measured peaks -> audio/mix.wav
python3 tools/encode.py              # tmix 4-subframe motion blur + mux -> solus-showcase.mp4
```

The full pipeline takes about 2 minutes. `render.mjs` needs `playwright-core`, which is deliberately not a repo dependency. Run `npm i playwright-core` in the scratchpad, set `PW_CORE=<dir>/node_modules/playwright-core`, and it uses Playwright's cached headless Chromium (override that with `CHROMIUM`).

- **Motion blur**: subframes are centred on the frame time (shutter ±3/8 frame). `encode.py` averages each run of 4 with `tmix` and keeps every fourth frame. It encodes with `-tune animation -crf 15`.
- **Sound**: `mix.py` synthesises click, release and pop sounds with numpy using a fixed seed, so the mix is reproducible. It places each sound by its _measured peak_, not its start, and wraps sounds across the loop seam. Music sits at 0.8 and SFX at 0.42.

## Making a new piece

Copy `showcase.html` and the tools into a new folder under `brand/motion/` (or `brand/<piece>/`). Keep the spring, `track`, `liquid`, `vis` and `B` helpers, and replace the acts. Review `render.mjs beats` stills before rendering frames, because they are cheap and catch most layout problems. For a reel, set the page's stage to 1080×1920 and adjust `render.mjs`'s viewport (see formats.md).

## Iteration history worth knowing (user feedback on v1–v4)

- A light canvas was rejected as "too contrasty". Use the site's near-black `#05070b` with a blue glow at the top.
- A flat orb was rejected. Use the gradient orb with its glow.
- A full-screen navy takeover for the call to action was rejected. Put the CTA on the normal canvas.
- A boxy morph back to the orb was rejected. Grow the orb from a point.
- The music does an equal-power fade under the end card.
