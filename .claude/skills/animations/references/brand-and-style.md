# Brand and house style for video

The source of truth for marks and colours is `brand/README.md`. This file covers what matters on screen.

## Canvas and colour (video uses the website look: dark with a blue accent)

| Token          | Hex        | Use                                                                                    |
| -------------- | ---------- | -------------------------------------------------------------------------------------- |
| Canvas         | `#05070b`  | Every frame's background, with a soft blue radial glow above the top edge (16% accent) |
| Accent         | `#4c8dff`  | Highlight stroke and glow, active tracker dot, orb rim                                 |
| Accent soft    | `#8fbcff`  | Section labels, subtitles, URL, done tracker steps                                     |
| Orb highlight  | `#dbe9ff`  | Orb inner highlight (upper-left, ~35%/32%)                                             |
| Note pill fill | `#0c121e`  | Callout pill background, with an accent ring                                           |
| Text           | `#ffffff`  | Captions and titles                                                                    |
| Pending        | ~`#848c96` | Tracker steps not yet reached                                                          |

The four domain colours (software `#62A9FF`, electrical `#E5A43B`/`#e3c25b`, mechanical `#E87FAE`, runtime `#5BCD8C`) tint borders or tags when a piece is about cross-domain work. Use them sparingly. Amber `#E5A43B` is the static brand-mark default, but video has standardised on the blue orb.

Remember that compose.py colours are **BGR** numpy arrays.

## Type

- **IBM Plex Sans** for titles (600), captions (500, 42 px at 1080p) and notes (500, 24 px). **IBM Plex Mono** (400, ~21 px) for the small section label and the URL. The user keeps Plex; do not use the website's Inter.
- The fonts are in `brand/motion/fonts/*.woff2`. Pillow needs `.ttf`, so run `scripts/setup_env.sh`.
- The section label looks like `A CAMERA FOR THE SO-101  ·  2 / 4`: an uppercase story name, then the position. Captions are sentence case.

## Motion feel

- Soft and confident, with no bounce. Things _arrive_ with ease-out (quint) over about 0.6–0.9 s. Camera moves and swaps use cubic in-out over about 1 s. Springs use damping of 0.94 or more.
- Text rises 12–16 px as it fades in, and leaves faster (about 0.25 s) than it arrives.
- Pieces in a sequence crossfade (0.4 s at a jump inside a take, 0.7 s between steps). They do not hard-cut, so a skip reads as a page change.
- The camera lands just _before_ the action, never after it. A zoom that chases the action reads as late.
- Highlight only what the caption names. Dimming the rest to 50% does the pointing, so the stroke can stay thin.

## Copy voice (captions and notes)

- Say what _happened_, from the viewer's side, in plain words: "SOL designs the camera mount" rather than "Agentic CAD generation pipeline".
- Use the screen's own numbers, because they prove it is real: "36 × 36 × 3 mm backplate", "15 routes, 12 vias", "DRC: 0 errors, 0 warnings".
- Notes stay under about 6 words where possible. One idea per highlight.
- SOL is the agent's name: "SOL writes the drivers". Solus is the product: "Solus already knows the whole robot".
- Show recoveries honestly when they make the product look smart: "SOL spots a displaced standoff and fixes it". Never caption a failure as a success.
- End card: orb, "Solus", "solusforge.com". For marketing, a call to action can be added, such as "Join the waitlist". Legal URLs are /privacy-policy, /terms-of-service and /contact.

## Story shapes that have worked

- **Demo (one request, several domains)**: Intro title, then context ("already knows the whole robot"), then one step per domain with a tracker row (CAD, Electronics, Code), then the end card. One card stays on screen and its content crossfades between steps.
- **Motion loop**: one shape morphs through the product story on a bar grid, with acts on the crash cymbals, and the CTA end card is also the loop point.
- **Split shot**: a square camera card of the physical robot beside the screen card, for moments where hardware and software meet (plugging in a board).
