# Wireflow — SOL Sidebar (SOLUSDEV-327)

A third SOL surface, between the pill (its own window, over any app) and the SOL page
(`MainScreen 'sol'`): a panel docked to the right of the current Solus screen, so the person
can work with SOL beside what they are looking at without leaving it. Design canvas:
Claude Design "SOL Sidebar" (2026-11-15) — boards _Prototype_, _States_, _Motion_, _Surfaces_.
Drawn in the Solus tokens (dark by default, follows the person's theme and accent).

```
| rail | current screen (reflows)                     | SOL sidebar (360px, 320–480) |
```

## 1. Where it lives

- Every shell route except the SOL page itself: Home, Workspace, the widgets view (counted as the
  Workspace, §6), Hardware, Live Bench, Store, Billing, Settings, an alert, an extension page. On
  the SOL page the sidebar is not rendered — the page already is SOL — and the topbar toggle is
  hidden.
- **One conversation per project, shared by all three surfaces.** The sidebar drives the same
  per-project chat session as the page (`useSolChat(projectId)`, `solChatStore`): moving between
  sidebar, page and pill never starts a new chat, and a streaming reply keeps streaming across a
  screen change or a close.
- Without an open project the sidebar shows the chat surface's existing "Open a project…" note.

## 2. Opening and closing

- **SOL toggle** in the menu bar's right cluster, before the bridge pill: the SOL orb, `SOL` and
  the shortcut hint (`⌘J` on macOS, `Ctrl J` elsewhere). `aria-pressed` reflects the sidebar's
  state on the current screen; its orb mirrors the sidebar orb (breathes idle, quickens while SOL
  works — also while the sidebar is closed).
- **⌘J / Ctrl J** toggles it from anywhere in the shell (a renderer keydown listener, like ⌘K —
  never a global OS hotkey; never with Shift or Alt; never mid-IME-composition). On the SOL page
  the chord does nothing.
- **Escape** inside the sidebar closes it unless a popover inside it (the `@` picker, the attach
  menu) is open and consumes the key first.
- **It follows the person.** One open/closed state for the whole shell: open it on the Workspace
  and it stays open on the Bench, Home, Settings… — the tag, greeting and placeholder re-scope to
  each screen, with no re-opening motion. On the SOL page it is hidden (not closed): leaving the
  SOL page brings it back. Remembered on this machine (`localStorage`, best effort). First run:
  closed.
- **A page action that hands a question to SOL opens the sidebar** (the robot panel's
  Recalibrate, via `button`); when it is already open nothing changes.
- Opening moves focus into the composer; closing returns focus to the toggle.

## 3. The panel

- **Header (44px):** the SOL orb, `SOL`, and a mono **context tag** naming the scope SOL is
  given — the screen in caps, and on the Workspace the focused node's name when one is focused
  (`WORKSPACE · imu`), else just the screen (`HOME`); on Live Bench it is
  `LIVE BENCH · sees the bench` (§6). The tag is a label only: it
  is built from the route name and the focused entity's display name (capped at 32 characters),
  never from ingested free text beyond that name. Then three icon buttons:
  - **Pop out to the pill** (Electron only — hidden where there is no SOL window bridge): closes
    the sidebar and opens the SOL window, which already holds the thread.
  - **Open in the SOL page** (⤢): the panel morphs to fill the screen, then the shell navigates
    to the SOL page on the same conversation. The sidebar closes (it does not reappear when the
    person leaves the SOL page).
  - **Close** (×).
- **Chat switcher (40px row under the header; shown when a project is open):** the open chat's
  title (one line, ellipsised; `New chat` before the first send) with a ▾, and a **+** that
  starts a new chat. Clicking the title (or ↓ on it) drops a list over the thread: a **Search
  chats** field (focused on open, filters titles as you type), a **New chat** row, then this
  project's chats grouped TODAY / THIS WEEK / EARLIER exactly as on the SOL page, each with its
  relative time and a check on the open one. ↑/↓ move, ↵ opens, Esc closes the list only (the
  sidebar stays open) and returns focus to the title; a press outside or tabbing away closes it.
  Footer: key hints and **All chats**, which expands to the SOL page (rename / delete live
  there). Picking a chat or New chat uses the shared chat session, so the SOL page and the pill
  follow. The list refreshes each time it opens. States: loading (spinner), offline (`Chats
unavailable — offline.`), none yet (`No chats yet. Ask SOL anything to start one.`), no match
  (`No chats match.`). **Fit:** the list sits inside the panel 8px from each side, so its width
  follows the panel (320–480px); its height stops above the composer at any window height (at
  most 460px) and the rows scroll inside it — it is never clipped by the window.
- **Thread:** the shared `SolChat` surface in its `sidebar` layout — the page's message rendering
  (markdown, Thinking block, confirmation cards, plan cards, reasoning block, citation chips that
  open the surface they name), tightened for 360px. Citation chips behave as on the page
  (`[entity:id]` focuses the node in the Workspace, `[finding:id]` opens the finding in the
  bench's `Findings` dialog, live-bench.md §10, a `.solus` entry opens its node).
- **Empty state (context greeting):** when the conversation has no messages yet, SOL's first line
  names the screen it sits on, and up to three **suggestion chips** offer starting questions for
  that screen. A chip sends its text as the person's message. Greetings and chips are
  Solus-authored constants per screen (§6); screens without their own get a plain greeting naming
  the screen.
- **Composer:** input, `@` picker and Send only — no preferences row, like every SOL surface
  (sol-page.md: Build, auto-routed, no forced confirmation).
  Short per-screen placeholder so it fits one line at 320px (`Ask about the workspace`,
  Live Bench `Ask SOL about anything on the bench`, Hardware `Ask SOL, or tell it what you have`, generic
  `Ask SOL anything`). Sends from the sidebar carry the Workspace
  focus and the chat's pinned nodes exactly as the page does (`focus`, `pins`).
- **Proactive notes** (SOL speaking first, with actions under the note): the panel renders any
  SOL message the session holds. This ticket adds no proactive trigger of its own; Live Bench's
  is the bench notice (below, "On Live Bench"). An offer under a message is an `ask_user` card or
  a parked confirmation in the thread, never a free-standing button.
- **Width:** drag the left edge between 320 and 480px; the dragged width is remembered (same
  storage as §2). Keyboard: the resize handle is a focusable `separator` — ←/→ step 16px.
  **Until the person sizes it** (SOLUSDEV-328), the panel takes 22% of the window, held to
  360–480px: 360 up to a ~1640px window, 422 at 1920, 480 from ~2180 — so a wide screen gives
  the thread room instead of leaving it squeezed beside a half-empty screen. The first drag or
  arrow step starts from the width on screen and from then on the person's width wins at every
  window size (`userSized`, persisted). A save from before this rule counts as sized only when
  its width is off the old 360 default.
- **On Hardware** (SOLUSDEV-326; `hardware-onboarding.md`). The sidebar is the Hardware screen's
  only SOL panel, and its chat is the Hardware surface (`useSolChat(projectId, 'hardware')`), the
  same session the page's card slot drives:
  - **Forced confirmation.** Every turn it starts — a typed message, a chip, an answer, a
    decision made in the thread and its resume — goes as `action_mode: "do"` with
    `force_confirmation: true`, so a gated call parks a card. Hardware and Live Bench (below)
    are the two forcing surfaces, the exceptions to "no forced confirmation" above.
  - **Card rows stay in the slot.** A parked row that carries a card is not drawn in the thread
    (`cardsInSlot`): the page's slot shows it. A row with no card (a command, a CAD edit) stays
    in the thread and is decided there.
  - **No process strip.** The running-processes strip is not rendered.
- **On Live Bench** (SOLUSDEV-330 P2; `live-bench.md`). The sidebar is the bench's SOL, a
  forcing surface like Hardware, on the project's chat with the bench surface
  (`useSolChat(projectId, 'bench')`):
  - **Forced confirmation.** Typed sends, chips, answers, notices and resumes go as Build
    (`action_mode: "do"`) with `force_confirmation: true`. Typed sends, answers and resumes also
    carry `surface: "bench"`, which gives SOL the bench block (API-implementation.md §11) and
    grants nothing; a notice and a wake never carry it.
  - **Cards stay in the thread.** There is no slot on the bench: a parked row with a card, an
    `ask_user` question among them, is drawn and decided in the thread. The server streams no
    card frame for an `ask_user` question, so when a reply's steps include a question that
    succeeded, the client reads the conversation's open rows once more and puts the ones the
    thread does not already show under that reply. It never draws a card twice, and if the
    read fails the reply stays as it was. A page with a card slot (Hardware) still shows the
    question only in its slot. A bench card left pending also shows first in the Hardware page's card slot until it is decided or expires
    (30 minutes); nothing filters it out (the user's answer of 2026-11-18: leave it).
  - **No process strip.**
  - **The bench notice.** SOL speaks first on the bench only through a bench notice
    (`sendBenchNotice(event, ref, stillWanted?)`, `MessageCreate.notice` of kind `bench`).
    Nothing of the person's is sent and no bubble is drawn; the thread shows one quiet Solus line per event:
    `Solus told SOL what was added to the bench.`, `Solus told SOL about a new finding on the bench.`,
    `Solus told SOL the recording stopped.`, `Solus told SOL which session was opened.` A notice
    is sent only while the sidebar is open; the first add on an empty bench opens the sidebar
    first. A notice that waited behind a live turn is asked again when its turn comes and is
    dropped (no line, no request) when the sidebar is closed, the bench is no longer showing or
    the project changed. A notice the server refuses (409, 422, 503) leaves nothing behind, line
    included, and raises no away toast.
  - **Findings.** A finding chip in the thread shows the finding's tag (`F1`) before its token. On
    the bench a click on the tag does the bench's tag jump (live-bench.md §10); the token beside
    it opens the finding. Off the bench the tag opens the finding too. A finding card's Explain
    and Propose a fix on the bench open this sidebar (not the SOL window) and go as Build with confirmation, with `finding_id` and `surface: "bench"`.
  - **Not built** from the design's docked panel: the Hide strip, the unread count, the "N new"
    chip and the 320 px band.

## 4. Fit

- Window ≥ 1100px wide: the panel **docks** — the screen beside it reflows narrower.
- Window < 1100px: the panel **overlays** the screen's right edge with a soft shadow; the screen
  keeps its width.
- **On Hardware it always docks**, at any window width: an overlay would cover the card's buttons
  at the page's right edge. The page's narrow layouts follow the room left beside the panel
  (`hardware-onboarding.md` §Narrow widths).

## 5. Motion

All motion uses the existing SOL curves, `--sol-ease-out` `cubic-bezier(0.16, 1, 0.3, 1)` for
things arriving and `--sol-ease-in` `cubic-bezier(0.4, 0, 0.9, 0.6)` for things leaving; leaving
is always quicker than arriving. Under the OS reduced-motion setting every transition jumps to
its end state.

| Moment          | Motion                                                                                                                            |
| --------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| Open            | width 0 → W, 340ms ease-out; content fades in with a 24px slide, 60ms later                                                       |
| Close           | content out first, width → 0, 220ms ease-in                                                                                       |
| Message arrives | fade + 8px rise, 320ms ease-out (as in the pill)                                                                                  |
| Greeting, chips | greeting 60ms after open; chips 120ms after the greeting                                                                          |
| Thinking        | the SOL page's Thinking block unchanged (shimmer label, pulsing step dot, 200ms fold)                                             |
| Orb             | glow breathes 4s while idle, 1.1s while SOL works; the toggle's orb mirrors it                                                    |
| Expand to page  | the panel grows to fill the screen area, 420ms ease-out; then the SOL page's screen-in                                            |
| Switcher list   | drops in 200ms ease-out (fade, 6px slide, 0.98 → 1 scale from the top); rows rise 4px, 16ms apart (first 8); leaves 130ms ease-in |
| Switcher title  | ▾ turns 180° as the list opens (200ms); a newly picked title fades up 3px, 220ms                                                  |
| Pop out         | the panel content shrinks toward the bottom-right, 260ms ease-in; then the pill's own in                                          |

## 6. Per-screen copy (Solus-authored)

| Screen    | Tag                           | Greeting                                                                                                                                                                                        | Suggestions                                                               |
| --------- | ----------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------- |
| Workspace | `WORKSPACE`                   | "I can see the workspace graph. Ask about any node, or how two connect."                                                                                                                        | What does this project's graph cover? · Is anything wired inconsistently? |
| Bench     | `LIVE BENCH · sees the bench` | empty bench: "Nothing is on the bench yet. Press the plus to add hardware you have onboarded, a CAD node, a Simulation scene or a recording."; otherwise "Ask SOL about anything on the bench." | What should I test first? · What can I put on the bench?                  |
| Hardware  | `HARDWARE`                    | "SOL sees what is plugged into this computer. Plug something in, or tell it what you have."                                                                                                     | What is plugged in? · What does the workspace describe that isn't here?   |
| Home      | `HOME`                        | "Ask about this project, or what changed since you were last here."                                                                                                                             | What changed recently? · What should I work on next?                      |
| Others    | screen in caps                | "Ask SOL about this project."                                                                                                                                                                   | —                                                                         |

The widgets view (`{name: 'widgets'}`) counts as the Workspace: `sidebarKey` gives it the
Workspace's screen key, so its tag, greeting, chips, placeholder and sidebar state are the
Workspace's, and the menu bar's screen (the View menu's checked item, the toggle) is `workspace`.
A client error there is filed under the `workspace` surface (`components/errors/errorCopy.ts`).

## 7. Data collection

`sol.sidebar_toggled` (client event, consent-gated like every client event): payload
`{action: open|close|expand|pop_out, screen, via: button|shortcut|header|escape}` — ids and
enums only, never message text. `screen` is one of `home`, `workspace`, `bench`, `hardware`,
`store`, `billing`, `settings`, `alert`, `ext-page` (the API refuses any other value). The
widgets view reports `workspace` (§6).

## 8. States

- Closed (default) · Open + empty (greeting + chips) · Open + thread · Working (Thinking block,
  Stop in the composer) · Needs your OK (confirmation card; nothing runs until Approve) ·
  Chat list open · Offline (`SOL HISTORY UNAVAILABLE — OFFLINE`) (retried on a new sign-in or
  session) · No project (the chat surface's note).
