---
name: animations
description: How Solus makes videos and motion: product demo cuts built from screen recordings, brand motion pieces, reels and teasers, end cards, launch clips, and any animated or edited video for the brand. It covers the house compositor (brand/demo/compose.py: cards, eased camera zooms, highlight boxes with callout pills, captions, step tracker, music bed), the HTML seek(t) motion pipeline (brand/motion: springs, beat-synced cuts, subframe motion blur), cutting and blurring raw takes, finding the good moments in hours of footage, and checking a render before delivery. Use it whenever the user asks to make, cut, edit, re-cut, trim, speed up, caption, zoom, animate or render a video, demo, reel, short, teaser, showcase, promo, GIF or end card, swap footage into an existing cut, or work in brand/demo or brand/motion, even if they don't say "animation".
---

# Animations and video for Solus

Solus videos are built in code, not in an editor timeline. Every frame is a **pure function of time**. This makes renders reproducible and lets you tune one shot without touching the rest, and it means the same look carries from a 2-minute product demo to a 15-second reel.

There are two engines. Pick one before anything else:

| You have…                                                                                 | Engine                                                  | Lives in                                                                | Reference                          |
| ----------------------------------------------------------------------------------------- | ------------------------------------------------------- | ----------------------------------------------------------------------- | ---------------------------------- |
| Real footage: screen recordings, camera takes, app captures                               | **Footage compositor** (Python, numpy and OpenCV)       | `brand/demo/compose.py` (primitives) and `compose_act12.py` (story cut) | `references/footage-compositor.md` |
| No footage: the story is drawn (UI mock-ups, the orb, kinetic type, a logo sting, a loop) | **HTML motion** (`seek(t)` page rendered by Playwright) | `brand/motion/showcase.html` and `tools/`                               | `references/motion-html.md`        |

They mix well. For example, a reel can open on a footage cut and close on a motion-piece end card. Render both at 60 fps on the same canvas colour and join them with ffmpeg.

Read `references/brand-and-style.md` before you write captions or choose motion timings, because it is what makes a cut look like Solus. For a vertical, square or short piece, also read `references/formats.md`.

## Rules the user has set (they hold across every video)

- **Never overwrite a delivered video.** A re-cut goes to a new filename, such as `demo-acts1-2-onshape.mp4` next to `demo-acts1-2.mp4`. Change the output path in the script _before_ rendering. Copy the old file aside if there is any doubt.
- **Never show what isn't true.** Leave out chat lines where SOL says something wrong or misleading, mislabelled UI (a "DRIVING KICAD" strip during an Onshape run), and failed attempts presented as success. Frame around them, cut past them, or keep the camera on the part of the screen that is honest. A demo that is caught lying costs more than a shorter demo.
- **Privacy:** blur browser tab and bookmark bars, email addresses, personal names, account menus and other windows before compositing (see `scripts/cut_source.py --blur`). Do not record the screen while the user is using it, and record a region rather than the full screen (they may be on a call).
- **Brand:** IBM Plex (not Inter). Motion has no bounce: springs are critically damped, ease curves are soft. The website is **solusforge.com**, never solus.dev.
- **Raw footage is huge.** Keep the normalised sources (`brand/demo/raw/`, git-ignored) so the cut can be re-rendered. Delete multi-GB originals only when the user asks, and say how much space was freed.
- Do not commit video or scripts unless asked. The motion piece's MP3/MP4 are the exception: the user wants those in git.

## Workflow

### 1. Pin the story before you touch footage

Write the beats as one line each: what the viewer should _believe_ after each one ("Solus already knows the whole robot", "SOL designs the camera mount"). Fix the length (demo 1–2.5 min; reel 15–45 s; loop 10–30 s) and the aspect ratio. A shot that doesn't serve a beat gets cut, however hard it was to record.

### 2. Get sources into a known shape

Normalise every take to the canvas size, at 60 fps, before compositing. The compositor's `Clip` assumes 1920×1080 at 60 fps and reads frames by index.

```bash
S=<session scratchpad>; K=.claude/skills/animations/scripts
bash $K/setup_env.sh $S            # venv with numpy/opencv/pillow + Plex .ttf fonts in $S/fonts
```

For a long take, cut it down to the windows you need and blur private bars in the same pass:

```bash
$S/venv/bin/python $K/cut_source.py raw.mp4 brand/demo/raw/<name>.mov \
  --keep 3-10 624-747 2178-2304 --blur 760:28:1160:82
```

The script prints a `WINDOWS` list and a `src_time()` helper. Paste them into the compositor so shot timings stay written as _raw-take_ times. That keeps them readable against handoff notes and chapter tables.

### 3. Find the moments, don't watch the take

A recording of an agent building something can run two hours, and the story needs perhaps 40 seconds of it.

1. `activity_scan.py VIDEO --region model=… --region chat=…` lists the times when each region changed. Name the regions after what matters: the CAD viewport, the chat, the editor.
2. `contact_sheet.py VIDEO out.jpg --every 20` shows the whole take. Narrow down with `--start/--end --every 4`, then `--times` with exact candidates. Use `--crop` to read small UI text.
3. Look at the sheets (Read the jpg). Write down for each beat: the _source_ time where it is settled and readable, and the box (in source pixels) that deserves a highlight.

If someone handed you notes (a chapter table, `*_HANDOFF.md`), trust their chapters for _where_ to look, but check each moment on a sheet before you use it.

### 4. Write the timeline in code

Use the footage compositor's building blocks. The full API is in `references/footage-compositor.md`.

- `timeline([(src_start, src_end, speed), …])` lays segments end to end and returns the shot time each one starts at (`U[i]`). Use these to anchor camera moves and highlights. Never hard-code shot seconds that shift whenever a segment changes.
- Speed: hold readable moments at 0.8–1×. Fast-forward work in progress at 10–50×, so the viewer sees the work happen without having to read it.
- Camera: `view(cx, cy, h)` sets a 16:9 source window. Moves are about 1 s eases, and land just _before_ the thing appears.
- `Beat(a, b, rect, note)` adds a highlight and its callout pill. One idea per beat. Keep the note under ~6 words, with numbers when the screen has them ("36 × 36 × 3 mm backplate").

### 5. Preview stills, then render

```bash
FONTS=$S/fonts $S/venv/bin/python $K/preview_stills.py brand/demo compose_act12 <ShotClass> $S/pv.jpg 1 6 12 18
```

Stills take seconds, while a full render takes about 10 minutes for a 2-minute cut. Iterate on framing, highlight boxes and caption overlap with stills. Then run the full render in the background:

```bash
cd brand/demo && FONTS=$S/fonts $S/venv/bin/python compose_act12.py > $S/render.log 2>&1
```

"Broken pipe" and "Error muxing a packet" lines from ffmpeg are reader-teardown noise, not a failure; check the exit code and the output file instead. If the compositor lives outside `brand/demo`, set `PYTHONPATH=brand/demo` so `import compose` resolves.

### 6. Verify the file, not the script

- `ffprobe` the output: duration, 1920×1080, 60 fps, h264 and aac.
- Make a `contact_sheet.py` of the finished video across the changed section, every 2–3 s. Check that no highlight sits on the wrong thing, that captions don't collide, that nothing private or untrue is visible, and that the cut points don't flash.
- Confirm the previous deliverable is untouched (`ls -l` timestamp).
- Send the video to the user with a one-line caption saying what changed and how long it now runs.

### 7. Clean up when asked

Delete scratch frames and sheets freely. Delete original recordings only with a clear yes, and keep the normalised sources unless the user says otherwise. Report the space freed.

## Bundled scripts

| Script                       | What it does                                                                                                                                               |
| ---------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `scripts/setup_env.sh <dir>` | Creates a venv with numpy, opencv, pillow and fonttools, and converts the brand's Plex woff2 files to `.ttf` for Pillow. Prints the `FONTS=` value to use. |
| `scripts/contact_sheet.py`   | Builds a labelled thumbnail grid of a video, by interval or at exact times, optionally cropped.                                                            |
| `scripts/activity_scan.py`   | Lists the times when named screen regions change, so you can find events in long takes.                                                                    |
| `scripts/cut_source.py`      | Keeps time windows, normalises to WxH at 60 fps, blurs boxes, and prints the `WINDOWS`/`src_time` helper.                                                  |
| `scripts/preview_stills.py`  | Renders stills of one compositor shot at given times, without a full render.                                                                               |

The other references: `references/capture.md` covers recording new takes (window placement over CDP, region capture, what makes footage cuttable), and `references/formats.md` covers reels, square and vertical formats, safe areas and audio.
