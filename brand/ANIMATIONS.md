# Animations and video

How Solus videos are made (demo cuts from screen recordings, brand motion pieces, reels, end cards) is captured as a Claude Code skill:

- **Skill:** [`.claude/skills/animations/SKILL.md`](../.claude/skills/animations/SKILL.md). It covers the workflow, the user's standing rules, and the bundled scripts.
- **Footage compositor:** [`brand/demo/compose.py`](demo/compose.py) (primitives) and [`compose_act12.py`](demo/compose_act12.py) (a full story cut). The API is in [`references/footage-compositor.md`](../.claude/skills/animations/references/footage-compositor.md).
- **HTML motion pipeline:** [`brand/motion/`](motion/README.md). The guide is [`references/motion-html.md`](../.claude/skills/animations/references/motion-html.md).
- **Look and voice:** [`references/brand-and-style.md`](../.claude/skills/animations/references/brand-and-style.md).
- **Recording new takes:** [`references/capture.md`](../.claude/skills/animations/references/capture.md).
- **Reels, square and loops:** [`references/formats.md`](../.claude/skills/animations/references/formats.md).

Quick start:

```bash
S=<scratch dir>; K=.claude/skills/animations/scripts
bash $K/setup_env.sh $S                                   # venv + Plex .ttf fonts
$S/venv/bin/python $K/contact_sheet.py take.mov $S/sheet.jpg --every 20
$S/venv/bin/python $K/cut_source.py take.mov brand/demo/raw/my-take.mov --keep 10-40 300-330
cd brand/demo && FONTS=$S/fonts $S/venv/bin/python compose_<name>.py
```
