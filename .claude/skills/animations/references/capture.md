# Capturing takes that cut well

The edit is only as good as the footage. These are lessons from recording Solus demo takes.

## Before recording

- **Reset the scene** so the take starts clean: an empty chat (clear the textarea, or drafts concatenate), no stale approval cards left over from abandoned chats, the CAD or schematic file reset, and the tool zoomed to fit.
- **Lay out the windows on purpose.** Move the Solus Electron window with CDP rather than AppleScript, because osascript usually lacks Accessibility permission. Start the app with `REMOTE_DEBUGGING_PORT=9333` and use `window.moveTo/resizeTo` from the page. Put the tool being driven (Onshape in Firefox, KiCad, VS Code, FreeCAD) on one side and SOL on the other, so a single 16:9 frame holds both.
- Use a dedicated browser tab for the demo document. Account pages and settings are not shown.
- Run dev:all in a Claude terminal-panel tab (it needs Accessibility for live tool driving). Stop it before editing `packages/api`, because any edit kills it mid-take.

## Recording

- `screencapture -v -V <seconds> -R x,y,w,h out.mov` records a region, never the full screen, because the user may be on a call. Use segments of about 120 s for long runs: SIGINT can leave no file, so let each segment finish.
- Prefer short, plain prompts. They read well on screen and give the agent less room to wander.
- Long agent runs are fine, since the edit fast-forwards them. What has to be clean are the _moments_: the prompt as typed, the plan card, each result landing, and the final state.
- Orbit or turn the finished 3D result slowly at the end (isometric view, fit, then a few steps of 15°). It is the best closing shot.
- Note wall-clock times of key events as they happen. They become the `--keep` windows later.

## After recording

- Make a 1080p60 working copy right away (`cut_source.py` with no `--keep`), and contact-sheet it.
- Write a handoff note beside the take: a chapter table (time, what happens), known bad stretches (errors, wrong labels, misleading chat lines), and the moments worth using. Another agent, or a later you, can cut from that note without watching hours of video.
- Originals are tens of GB. Keep them until the cut is approved, then ask before deleting.
