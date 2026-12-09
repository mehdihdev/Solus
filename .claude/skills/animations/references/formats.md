# Formats: demo, reel, square, loop

| Format                   | Canvas                  | Length    | Notes                                                                    |
| ------------------------ | ----------------------- | --------- | ------------------------------------------------------------------------ |
| Product demo             | 1920×1080, 60 fps       | 1–2.5 min | One card at `FULL`, labels above it, tracker on the right, end card      |
| Website loop             | 1920×1080, 60 fps       | 10–30 s   | HTML engine; the last frame must equal the first; music loop cut on bars |
| Reel / Short / TikTok    | 1080×1920, 30 or 60 fps | 15–45 s   | Hook in the first 1.5 s; captions burned in; works with the sound off    |
| Square (LinkedIn/X feed) | 1080×1080               | 20–60 s   | Card fills the width; the title sits above the card                      |
| Teaser / sting           | either                  | 5–10 s    | Orb, then a one-line claim, then the URL                                 |

## Vertical and square with the footage compositor

`compose.py` fixes `W, H = 1920, 1080` at module level, and `Clip` reads frames of exactly that size. For another canvas:

1. Keep the _sources_ at 1920×1080, since screen takes are landscape. Create the new canvas in a copy of the drawing module (for example `compose_vertical.py`) with `W, H = 1080, 1920`, and keep a separate `SRC_W, SRC_H = 1920, 1080` for `Clip` and `view()` clamping.
2. A landscape screen in a portrait frame only reads when it is **zoomed**. Make the card full-width (about 1000 px wide) and choose a `view()` aspect that matches the card. For a 4:5 card use `view(cx, cy, h)` with `w = h * 4/5`. Pan between regions of interest instead of showing the whole screen.
3. Stack vertically: caption at the top (larger, 56–64 px, at most 2 lines), the card in the middle, the progress tracker or an extra note underneath.
4. **Safe areas** for platform UI: keep text out of the top 220 px and the bottom 380 px at 1080×1920, and away from the right 120 px where like and comment buttons sit.

## Vertical with the HTML engine

Set the stage element and `render.mjs`'s `viewport` to 1080×1920, and lay the UI out for portrait. The rest of the pipeline is unchanged.

## Reel-specific craft

- Open on the result or the most surprising frame, then show how it happened. Don't build up to the payoff.
- About 1 beat (caption change) every 2–3 s. Assume the sound is off: captions carry the story, and the music is mood.
- The end card is shorter (about 2.5 s): orb plus "solusforge.com".
- Export h264 high profile, yuv420p, `+faststart`, AAC 192k, under about 100 MB.

## Joining pieces from both engines

Render each piece at the same size and fps on the same canvas colour, then:

```bash
ffmpeg -i a.mp4 -i b.mp4 -filter_complex "[0:v][1:v]xfade=transition=fade:duration=0.5:offset=<a_dur-0.5>[v]" -map "[v]" -c:v libx264 -crf 15 -pix_fmt yuv420p out_video.mp4
```

Add the music in a final mux, so one bed runs across the join.
