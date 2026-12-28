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

---

# Cowork QA: SOLUSDEV-342, production API and the installed app

The installed app now loads from `app://solus` instead of a file address, so the production API can accept it.

**Setup:** an installed (packaged) Solus built with the production settings; the production API deployed; one
account; the browser or terminal to open `https://api.solusforge.com/readyz`.

## Production API

- [ ] 12. Open `https://api.solusforge.com/readyz`. Expected: `database: ok`, `redis: configured`,
      `live_fanout: redis`. On a new database `extension_catalog` is `pending`; that is expected.
- [ ] 13. Open `http://api.solusforge.com/healthz`. Expected: it redirects to https.

## Installed app

- [ ] 14. Open the app. Expected: fonts, icons and layout are complete; nothing is blank.
- [ ] 15. Sign in, quit, reopen. Expected: still signed in. Someone who had an older installed build signs in once
      more and finds local display preferences reset.
- [ ] 16. Open Home, a project, Billing and Team. Expected: real data, never "Solus can't reach its API".
- [ ] 17. Send SOL a message. Expected: the reply streams in.
- [ ] 18. Open the SOL window with double-tap Ctrl, draw a circle for the overlay, and open an extension in its own
      window. Expected: each one shows its content.
- [ ] 19. Open a PDF in chat, and start the camera on Live Bench. Expected: both work.
- [ ] 20. Disconnect the network, use the app, reconnect. Expected: an offline message, then it recovers.
