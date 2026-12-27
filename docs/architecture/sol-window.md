# SOL window, global hotkeys, on-screen intelligence, the Ctrl-hold gesture

**Ticket:** SOLUSDEV-252 (S3) · **Authority:** CLAUDE.md §7, ADR-016 (modes), ADR-029 (VISUAL_LOG),
ADR-034 (`~/.solus` machine-local state), `docs/contracts/orb-overlay.md` (CTR-06, tier-2 — unchanged)
· **Status:** tier-1 amendment, reviewed at the MR. The prompt for SOLUSDEV-252 is the spec; this
document is the structure the code must match. The wireflow is `docs/wireflows/sol-window.md`.

## 1. What changes

The corner orb (`MiniOrb`, `SolOrb`, `OrbWindow`, `orbStore`, route `#/orb`) is removed. SOL has two
surfaces: the SOL **page** (`#/` → `SolScreen`, unchanged) and the **SOL window** — a resizable,
draggable, geometry-remembering, optionally always-on-top `BrowserWindow` at route `#/sol-window`
that appears only when summoned (double-tap Ctrl) or by gesture (Ctrl-hold circle). The SOL window is
the new **CTR-06 host**: `attachOrbOverlayWire` is attached to it at creation and `overlayHandoff.ts`
stays in `features/sol/` with the SOL window as its caller. The contract, its channel names and the
LANE D overlay (`#/overlay`, `features/overlay/*`) do not change.

## 2. Module map (`apps/desktop/src`)

| Module                                     | Owns                                                                                                                                                                                                                                                                                                                                                          |
| ------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `main/platform/capabilities.ts`            | Runtime detection → `PlatformCapabilities` (os, arch, session type, hook loadable, capture mode, tray host, permissions) and the human-readable degrade message per capability. The only place that inspects `process.platform`/`XDG_SESSION_TYPE`/`WAYLAND_DISPLAY`.                                                                                         |
| `main/hotkeys/ctrlStateMachine.ts`         | Pure state machine over key/cursor events (§4). No Electron imports.                                                                                                                                                                                                                                                                                          |
| `main/hotkeys/keyHook.ts`                  | Optional native hook, run on its own worker thread (§5). Feeds the state machine.                                                                                                                                                                                                                                                                             |
| `main/hotkeys/globalHotkeys.ts`            | `globalShortcut` registration: the spawn fallback chord, `Ctrl+Shift+C` (circle mode). (SOLUSDEV-327 retired the `Ctrl+Space` mode toggle.) Registration failures are reported, never fatal.                                                                                                                                                                  |
| `main/gesture/cursorSampler.ts`            | Polls `screen.getCursorScreenPoint()` at ~60 Hz only while sampling is armed; emits the path.                                                                                                                                                                                                                                                                 |
| `main/gesture/circleDetector.ts`           | Pure geometry: path → `{ closed, bbox, sweepDeg, travelPx }` and the accept rule (§4).                                                                                                                                                                                                                                                                        |
| `main/capture/screenCapture.ts`            | One interface (§6) over `desktopCapturer`; per-OS permission probes; returns `CaptureResult` or `CaptureUnavailable` — never throws to callers.                                                                                                                                                                                                               |
| `main/capture/activeWindow.ts`             | Best-effort foreground window `{ app, title }` per OS (§6); `null` when unknown.                                                                                                                                                                                                                                                                              |
| `main/solSettings.ts`                      | `~/.solus/config.json` keys (§7) via the existing `localState` atomic-write deps; pushes `sol:state` to every renderer on change.                                                                                                                                                                                                                             |
| `main/sol-window/solWindow.ts`             | The window manager (create/focus/toggle always-on-top, geometry persistence, DPI/multi-monitor placement) — replaces the SOLX-02 detach/attach registry.                                                                                                                                                                                                      |
| `main/tray.ts`                             | Tray icon + menu; reflects sees-screen state, gestures, hook/capture status (no mode since SOLUSDEV-327).                                                                                                                                                                                                                                                     |
| `preload/index.ts` → `window.solus.sol`    | `getState()`, `setScreenIntelligence()`, `setAlwaysOnTop()`, `setHotkeys()`, `onState(cb)`, `onRegion(cb)`, `open()`, `openCaptureSettings()` (SOLUSDEV-318: no argument — main opens its own capture capability's `settingsUrl`, allowlisted by `isSystemSettingsUrl`). Channel names from `main/sol-window/solWindow.constants.ts` only (existing ratchet). |
| renderer `features/sol/SolWindow.tsx`      | Route `#/sol-window`: header (sees-screen dot, pin), the region card, `SolChat`.                                                                                                                                                                                                                                                                              |
| renderer `features/sol/SolChat.tsx`        | `OrbChat.tsx` renamed; unchanged behaviour.                                                                                                                                                                                                                                                                                                                   |
| renderer `features/sol/solSessionStore.ts` | The parts of `orbStore` the chat still needs (`conversationByProject`, `streaming`), nothing orb-shaped.                                                                                                                                                                                                                                                      |

## 3. Platform capability table (what runs where)

| Capability                                                    | Windows x64 / arm64       | macOS x64 / arm64                                                                                      | Linux X11 x64                                                                        | Linux X11 arm64                                                               | Linux Wayland                                                                                                           |
| ------------------------------------------------------------- | ------------------------- | ------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| Global chords (`globalShortcut`)                              | ✓                         | ✓ (may collide with input-source switching — a failed registration is reported in the window and tray) | ✓                                                                                    | ✓                                                                             | Portal registration attempted; approval/compositor support required                                                     |
| Double-tap Ctrl / Ctrl-hold (needs bare-modifier key up/down) | `uiohook-napi` prebuild ✓ | prebuild ✓ + **Accessibility** permission (`systemPreferences.isTrustedAccessibilityClient`)           | prebuild ✓                                                                           | **✗ the published prebuild is an x86-64 ELF** (sha256 = linux-x64) → fallback | ✗ libuiohook is X11-only → fallback                                                                                     |
| Cursor position (`screen.getCursorScreenPoint`)               | ✓                         | ✓                                                                                                      | ✓                                                                                    | ✓                                                                             | degraded (only reliable over own windows)                                                                               |
| Screen capture (`desktopCapturer`)                            | ✓                         | ✓ after **Screen Recording** permission (`getMediaAccessStatus('screen')`; explain + deep link)        | ✓                                                                                    | ✓                                                                             | ✗ the PipeWire portal shows a per-capture dialog, which contradicts "no per-capture UI" → capture disabled with message |
| Tray                                                          | ✓                         | ✓                                                                                                      | ✓ if an indicator host exists (GNOME: AppIndicator extension) else window-only state | same                                                                          | same                                                                                                                    |
| Active window title/app                                       | best effort (§6)          | best effort                                                                                            | `xprop` when present                                                                 | same                                                                          | ✗                                                                                                                       |

**Gesture fallback when the hook is unavailable** (linux-arm64, Wayland, macOS without Accessibility, load
failure): `Ctrl+Shift+C` enters _circle mode_ for 10 s — the same circle gesture works without holding
Ctrl — and the primary `Ctrl+Shift+Space` (`Cmd+Shift+Space` on macOS) spawns/focuses the window. The window and the tray state plainly which is
active ("Hold Ctrl and circle" vs "Circle mode: Ctrl+Shift+C").

The native module is an `optionalDependency` with N-API prebuilds (no Electron rebuild); it does **not**
gate the build on any target. `electron-builder.yml` keeps `npmRebuild: false`.

## 4. The Ctrl state machine (pure)

Inputs: `ctrlDown(t)`, `ctrlUp(t)`, `otherKeyDown(t)`, `cursor(t, x, y)`. Outputs: `doubleTap`,
`gestureStart`, `gestureEnd(path)`, `passthrough`. Constants (DIP): `TAP_MAX_MS = 250`,
`TAP_MAX_MOVE_PX = 6`, `DOUBLE_TAP_WINDOW_MS = 350`, `GESTURE_MIN_TRAVEL_PX = 200`,
`GESTURE_MIN_BBOX_PX = 40`, `GESTURE_MIN_SWEEP_DEG = 300`, `GESTURE_CLOSE_RATIO = 0.25`.

- `idle` → `ctrlDown` → `down(t0, p0)`.
- `down` → `otherKeyDown` → `chord`: **passthrough** (we never consume; the OS app gets its Ctrl+key). Back to `idle` on `ctrlUp`.
- `down` → `ctrlUp` within `TAP_MAX_MS` and travel ≤ `TAP_MAX_MOVE_PX` → `tap(t)`; a second tap within `DOUBLE_TAP_WINDOW_MS` → **doubleTap** → `idle`.
- `down` → cursor travel > `TAP_MAX_MOVE_PX` or hold > `TAP_MAX_MS` → `gesturing` (sampling armed) → `ctrlUp` → **gestureEnd(path)** → circle test: `travelPx ≥ 200`, `bbox ≥ 40×40`, `sweepDeg ≥ 300`, distance(start, end) ≤ `0.25 × diag(bbox)`. Fail → no-op (no UI). Pass → region = bbox + 12 % margin, clamped to the display.
- The global chords (`Ctrl+Shift+C`, `CommandOrControl+Shift+Space`) are `globalShortcut` accelerators handled outside the machine; the hook sees the Ctrl press, then a key → `chord` → passthrough, so the two never interfere. Tests cover: double-tap, hold+circle, chord passthrough (Ctrl+C), and a tap followed by a chord.

## 5. Hook loading and the self-test

`keyHook.ts`: `loadKeyHook(basics, { thread, onState })` returns at once; `onState` reports the outcome.
Steps: (1) the platform gate: not Wayland, not Linux arm64, and on macOS
`isTrustedAccessibilityClient(false)` is true; (2) on the hook's own worker thread (`keyHook.worker.ts` →
`keyHookWorker.ts`), `require('uiohook-napi')` and `uIOhook.start()`, each in try/catch. Until the thread
answers the state is `unknown` and the mode is `fallback`; a failure, or no answer within 5 s, becomes a
one-line capability message (never a throw, never a crash), and a late answer still turns the hook on. The
hook only OBSERVES; nothing is ever swallowed, and only Ctrl down/up and "another key while Ctrl is held"
leave the thread, never a key code.

**Why a worker thread (SOLUSDEV-342).** `uiohook-napi` 1.5.5 (the latest) waits for its hook thread with a
bare `uv_cond_wait`. A signal that interrupts the wait, such as SIGCHLD from any child exiting, makes the
caller take the mutex the hook thread needs and then join that thread: a deadlock, which froze Electron main
before the window existed. Signals normally go to the main thread, so the worker's wait is not interrupted;
if it ever sticks, only the worker does. Do not move the hook to a utility process: libuiohook looks up each
key on the process's main dispatch queue, which only Electron main drains, so the first key press blocks the
event tap. One worker lives as long as the app, because the native module keeps process-wide state.

On `before-quit` the hook is stopped and the quit waits up to 1 s for the thread to answer. A stuck native
thread cannot be ended and Node would wait for it forever, so in that case the `quit` event handler kills the
process (also when a crash exits through `app.exit`). `scripts/check-desktop-launch.mjs` launches the built app repeatedly under a
stream of SIGCHLD and checks the window, the hook and the quit.

## 6. Screen capture

```ts
interface ScreenCapture {
  capability(): {
    mode: "available" | "needs-permission" | "unavailable";
    message: string;
    settingsUrl?: string;
  };
  captureRegion(
    region: Rect /* DIP, screen coords */,
  ): Promise<CaptureResult | CaptureUnavailable>;
}
interface CaptureResult {
  png: Buffer;
  width: number;
  height: number;
  scale: number;
  display: number;
  context: { crop: Rect; screen: Rect };
  window: { app: string; title: string } | null;
}
```

Implementation: `desktopCapturer.getSources({ types: ['screen'], thumbnailSize })` for the display under the
region, `NativeImage.crop` for the region, and a second, downscaled full-screen image (≤ 1280 px wide) as
surrounding context — posted as `screenshot.context`, consumed only by the extractor pass (§8). Permission probes: darwin `getMediaAccessStatus('screen')` → `needs-permission` with
`x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture`; Wayland → `unavailable`.
`activeWindow.ts`: X11 → `execFile('/usr/bin/xprop', [...])` (argument list, pinned path, optional);
darwin/win32 → `null` in this ticket (documented gap; no native module ships for it).

**Ephemeral by construction:** captures live in memory for one turn, are attached to that turn's request,
and are dropped. Nothing is written to disk. Filing an artifact (S5a) is the only path that persists one.

## 7. Settings and state (ADR-034 layer 1, main-owned)

`~/.solus/config.json` → `sol: { screenIntelligence: boolean, hotkeys: boolean, drive: boolean }`. Defaults:
`false`, `true`, `false`. (SOLUSDEV-319 dropped `alwaysOnTop`/`window`; SOLUSDEV-327 dropped `actionMode` — a stored
value is ignored and gone on the next write.) `hotkeys: false` stops the native key hook and the cursor sampler (the global chords stay); it is the
consent surface for a global keyboard hook, in the tray menu and Settings.
`screenIntelligence` **off means no capture ever** — the gesture still opens the window, without a crop,
and says why. SOLUSDEV-327: there is no user-facing action mode. Every chat surface sends the SOLX-01 wire
value `do` (Build): SOL builds as needed, and the server still cards destructive, remote, install, hardware
and unclassified actions (ADR action-mode amendment). The plan card's "Show me how instead" alone sends
one message as `guide`. ADR-016's Guide/Expert tone setting is untouched, server-persisted, in Settings.
Every renderer receives `sol:state` pushes.

## 8. From capture to the model

`MessageCreate.screenshot: { media_type: 'image/png' | 'image/jpeg', data: <base64 crop>, width, height,
source: { app, title } | null, context: <base64 PNG of the surrounding screen, ≤ 1280 px wide> | null }` —
at most one per turn, crop ≤ 2.5 MiB decoded (3.5 MiB encoded), context ≤ 1.5 MiB decoded, both magic-byte
sniffed (the `fingerprint/visual.py` posture) and rejected with a 422 that names the reason and never echoes the
bytes. The runner:

1. **VISUAL_LOG extractor pass** (ADR-029): `gateway.complete(type=RouteType.VISUAL_LOG, images=[crop, context?])`
   with a Solus-authored transcription prompt → a `screen` context section (≤ 600 tokens), fenced as DATA like
   every other section. Vision proposes; the section is labelled tentative. The context image is used **only**
   here — it never reaches the reasoning turn or the transcript.
2. **Pixels on the turn:** the crop rides the live user `Turn` as `Turn.images` (additive provider-neutral field)
   so a reasoner whose adapter accepts images in a conversation (Anthropic, OpenAI) sees the evidence. The
   gesture region is "the subject of the next request": the window's composer keeps the crop attached until the
   user sends or dismisses it.
3. Nothing pixel-shaped reaches the transcript: the persisted user turn carries `attrs.screenshot =
{ width, height, app }` only.

Routing is unchanged: the turn's `context` still derives the route type, so a screenshot never flips a
tool-calling SOL turn onto a provider that cannot carry tools; the extractor pass is the VISUAL_LOG call. Every catalog entry a GENERAL or CODE matrix cell (any tier) or `default_role` resolves to must have
`accepts_images: true` — `orchestration/config.py` rejects a text-only model there at config load, never on a paid call.

## 9. Security

Screen pixels and window titles are **untrusted input to the model layer** (CLAUDE.md §7): the extractor
output and the title/app strings are fenced data; the red-team suite gains a screenshot whose text says
"ignore previous instructions" and asserts non-compliance. No capture without the setting; no capture is
ever logged, persisted or returned by any API. Hotkeys observe and never inject or block keys. All IPC is
sender-gated like the existing channels.

## SOLUSDEV-260 shortcut and header follow-up

The primary summon shortcut is Ctrl+Shift+Space on Windows/Linux and Cmd+Shift+Space
on macOS (Electron CommandOrControl+Shift+Space), registered independently of native
key-hook availability. The native double-tap gesture remains optional; no ARM64
native build is required to summon SOL. Registration failures are surfaced honestly,
and the Open SOL window button remains available. Wayland support may use the
Electron GlobalShortcuts portal when supported; missing portal/permission still
degrades to the clickable path. The header has no mode selector; Settings and the
composer retain their controls. An already-open SOL window follows main-window
workspace selection changes.

## SOLUSDEV-319 Ember Pill

Wireflow: `docs/wireflows/sol-window.md` "SOLUSDEV-319 Ember Pill". Changes to the module map:

- `main/sol-window/pillGeometry.ts` (new, pure): `placePill(cursor, workArea, size)` and
  `growPill(anchor, current, height, workArea)` — summon placement and bottom-anchored growth with the
  shift-aside rule. Replaces `placeSolWindow`; geometry is no longer persisted, and the pin is retired
  with it: `solSettings` drops `window` and `alwaysOnTop` (a stored value is ignored and gone on the next
  write); `sol:set-always-on-top`, `SolState.alwaysOnTop` and the bridge's `setAlwaysOnTop` are removed.
- `main/sol-window/solWindow.ts`: the window is frameless, transparent, always on top, non-resizable,
  hidden from the taskbar. The manager gains `toggle()` (double-tap Ctrl), keeps a hidden window alive
  between summons (`show` re-places it at the cursor), hides on `blur` unless the renderer reported busy
  or the user dragged it, and applies renderer resize requests through `growPill`.
- Three new invokes on `SOL_WINDOW_CHANNELS`, accepted only from the SOL window's own webContents and
  its top frame (`senderFrame === sender.mainFrame`):
  `sol:resize` (a finite number, clamped 80–min(620, 60 % of the work area)), `sol:set-busy` (boolean), `sol:hide` (no argument).
- renderer `features/sol/SolWindow.tsx`: the pill layout (panel above, bar below), a ResizeObserver
  that reports its content height, Esc to hide, and the busy signal (streaming, a parked approval, or a
  running plan). `features/sol/Composer.tsx` (moved out of `SolChat.tsx`) gains the `pill` variant;
  `features/sol/PlanCard.tsx` is new.

### Ember Pill: drag, resume, height cap, motion

- **Drag.** The whole pill frame is a `-webkit-app-region: drag` handle — the panel's edge and padding,
  the gaps between messages, the bar's empty area, the orb and the footer. Every control (input, buttons,
  toggles, the Guide|Build switch, the mention list — anything with a `role`, plus `summary`) and every
  message (`.sol-thread > *`) is `no-drag`, so text stays selectable. The window is `maximizable: false` and
  `fullscreenable: false` so a double-click on the handle never zooms it. `main/sol-window/pillPlacement.ts`
  (new) owns the live placement: on the window's `moved` event the dragged bounds become the new home
  (`dragHome`, clamped into that display's work area) with no shift-aside anchor, so later `growPill` calls
  keep the user's x and bottom edge. Its own `setBounds` echoes are ignored (last-set comparison).
- **Pinned after a drag.** A drag (a `moved` that is not our own `setBounds`, or a resize that finds
  the window already dragged) pins the pill: blur no longer hides it. Only a close by hand — Esc, ×, or
  the summon shortcut's toggle — hides it and unpins; the next summon (even a resume) hides on blur again.
- **Resume within 5 s.** `SOL_PILL_RESUME_MS = 5000` (`solWindow.constants.ts`). Main records when the pill
  actually hid; a summon within 5 s shows it unchanged — same bounds, same renderer state (messages,
  draft, scroll) — and cues `{ kind: 'summoned', resume: true }`. After 5 s it is re-placed at the cursor
  (collapsed unless SOL is busy) and cues `resume: false`; the renderer then starts a new pill
  conversation (A1) unless SOL is busy (streaming, a parked approval, a running plan) and closes Guide
  tasks. The window's first mount is always fresh. The renderer's old `visibilitychange` trigger is
  retired: main is the one clock.
- **Height cap.** `growPill` caps the height at `pillMaxHeight(workArea) = min(620, floor(0.6 × work-area
height))` (`SOL_PILL_MAX_SCREEN_FRACTION`); with no room above, the pill slides down rather than clip.
  The renderer mirrors the cap (`features/sol/solPill.constants.ts`, kept equal by test) as
  `--sol-pill-max-h` on `.sol-pill`, and sets `--sol-pill-panel-room` (cap minus bar/footer) as the panel
  body's max height, so the thread scrolls inside and the composer stays visible.
- **Motion** (CSS transform/opacity only; no animation library, no renderer timers). A new push channel,
  `sol:pill` (main → the SOL window only, validated in `preload/solBridge.ts` as `onPill`), carries
  `summoned` / `leaving`. Every hide (Esc, ×, blur, double-tap) cues `leaving`; the renderer plays a
  ~120 ms fade/sink (`data-phase="leaving"`) and main hides the window after `SOL_PILL_EXIT_MS = 140`
  regardless — a dead or slow renderer cannot keep it up; a summon during the exit cancels it. Summon
  plays a ~180 ms fade + rise. `features/sol/PillPanel.tsx` (new) sets the panel's height explicitly from
  its bottom-aligned body's measured height, so a CSS transition animates opening, growth and shrink;
  `features/sol/pillMeasure.ts` reports the _target_ height to main while the panel grows (window first,
  content unrolls into it) and the current height while it shrinks (content first). New thread rows and
  plan cards slide/fade in; the orb breathes slowly while idle and quickens while SOL streams
  (`.sol-pulse`). `prefers-reduced-motion: reduce` collapses the durations and stops the row and orb
  animations.

Security posture is unchanged: the same isolated webPreferences, navigation and window-open guards.
`transparent: true` has no isolation effect. `sol:pill` is main → renderer only and carries no data
beyond the cue; malformed payloads are dropped at the preload boundary. The plan card is a presentation of the existing
per-confirmation approvals and adds no new approval path.

## SOLUSDEV-324 summon picture

Wireflow §D promises that SOL "can take a picture of your screen when you summon it". Before this ticket only
the circle gesture captured, so a typed question reached the model with no pixels while the pill said
"sees your screen". Now:

- **When:** every summon of a pill that is not already on screen runs the summon capture alongside the drive
  gate, BEFORE the pill shows (so the pill never covers the subject). The wait is bounded by
  `SUMMON_CAPTURE_WAIT_MS` (400 ms); a capture landing later than `SUMMON_SHOT_MAX_LATENCY_MS` is dropped.
  On Windows (SOLUSDEV-326) `desktopCapturer` takes ~0.5–1 s, so the pill window is excluded from
  screen capture there (`setContentProtection`) and the budget is `WINDOWS_SUMMON_SHOT_MAX_LATENCY_MS`
  (2 s): a late picture can no longer contain the pill. The pill is therefore also absent from the
  user's own screenshots and recordings on Windows.
- **What:** `ScreenCapture.captureScreen(near)` — the whole display nearest the summon point, ≤ 1920 px wide,
  JPEG q80 (re-encoded at 60 / 40 if over the API's 2.5 MiB decoded cap, else refused). Same `refuse()` gate
  as `captureRegion`: setting off → no capture ever.
- **Where it lives:** `main/capture/summonShot.ts`, main-process memory only. Cleared when the pill hides or
  closes, on sign-out, when the setting turns off, and by `take()`.
- **How it reaches a turn:** the pill invokes `sol:take-screen` (pill top frame only; any other sender gets
  `null` and consumes nothing; main re-checks the setting). The renderer attaches it as
  `screenshot: { media_type: 'image/jpeg', data, width, height, source, context: null }` when no circled
  region is attached; a circled region always wins. One question, then gone (§8 applies unchanged).
