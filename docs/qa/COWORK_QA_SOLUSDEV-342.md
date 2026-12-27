# Cowork QA: SOLUSDEV-342, the app no longer freezes at launch

The keyboard hook behind double-tap Ctrl could freeze Solus before its window appeared. It now runs on its
own thread. Test on macOS first (that is where it froze), then Windows and Linux X11 if available.

**Setup:** Solus built from this branch; one signed-in account; on macOS, Accessibility granted to Solus (in
development, to the terminal that runs `pnpm dev:all`). Settings → SOL → hotkeys on.

## Launch

- [ ] 1. Quit and open Solus 10 times. Expected: the window appears within a few seconds every time.
- [ ] 2. Developers: `pnpm --filter @solus/desktop check:launch`. Expected: `20/20 launches ok`.

## Hotkeys

- [ ] 3. From another app, double-tap Ctrl. Expected: the SOL window opens. Double-tap again: it hides.
- [ ] 4. Hold Ctrl and draw a circle. Expected: SOL opens focused on that region.
- [ ] 5. Press Ctrl+C in another app. Expected: it copies as usual and SOL does not open.
- [ ] 6. Type quickly for a minute in another app. Expected: no lag and no lost keys.
- [ ] 7. Turn hotkeys off in Settings and double-tap Ctrl. Expected: nothing. Turn them on: it works again, and
     one double-tap opens SOL once.
- [ ] 8. Sleep the machine, wake and unlock it, double-tap Ctrl. Expected: SOL opens.

## Failure paths

- [ ] 9. macOS: remove Accessibility and relaunch. Expected: the window opens, the status asks for the
     permission, and Cmd+Shift+Space still opens SOL. Grant it again: double-tap works without a relaunch.
- [ ] 10. Linux Wayland or Linux arm64: launch. Expected: the window opens and the status names Ctrl+Shift+C.

## Quit

- [ ] 11. Quit right after launch, and again after using the hotkeys. Expected: Solus closes within about 5 s
      and leaves no Solus process running.
