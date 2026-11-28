# Wireflow — the Hardware page (SOLUSDEV-326)

**Last updated:** 2026-11-22 (SOLUSDEV-326 P7 closing fact-check: the Step card; 2026-11-17: SOL is the shell's sidebar, after the merge of
SOLUSDEV-327; the page's own docked panel is removed).

Hardware onboarding happens with SOL, one card at a time, on one page: `features/hardware`
(`HardwareScreen`). SOL's tools propose and the person answers on a card
(`docs/contracts/action-gate.md` §Cards, open cards, notices and answers); nothing joins the graph
unasked (ADR-012). The earlier renderer flow (the Add › Hardware panel with Devices found, Search,
Describe something new and Unassigned parts, the detected-device cards on the canvas edge, the
robot-brain cards and the robot sidebar's Unassigned parts list) is removed; its routes remain on
the API (`docs/api/hardware.md`) for SOL's tools. Authority: `docs/architecture/hardware-onboarding.md`,
`docs/api/hardware.md`, the action-gate contract. Visual polish within this flow is implementer
judgment (CLAUDE.md §3).

## Ground rules

1. The page does not rearrange. Regions keep their place and size; content fills in.
2. One card at a time, one or two buttons. No steppers, checklists or option rows.
3. Approvals look different from offers and say what physically happens.
4. SOL narrates in the SOL sidebar; the card is where the person answers.
5. True states only. No bare spinners.
6. Card text is model- or tool-authored, and every name is someone's own text: all of it prints as
   text, never as HTML.

## Layout

```
| rail | Hardware                                   [+ Add hardware] | SOL  HARDWARE     ⤢  ×      |
|      | Robot parts Solus knows about, and whether …               |                             |
|      | ┌ card slot · 132 px · aria-live ────────────────────────┐ | SOL's messages              |
|      | │ one open card, or the working / start / idle line      │ | the person's messages       |
|      | └────────────────────────────────────────────────────────┘ |                             |
|      | Done so far: 3 servos added · Nano added        (30 px)    |                             |
|      | Robot parts · 4                                            | [Ask SOL, or tell it what   |
|      | PART   WHAT IT IS   ROBOT   IN WORKSPACE GRAPH   STATUS    |  you have]          [Send]  |
|      | Rover arm · 4 parts          not yet [Add robot]           |                             |
|      |   shoulder_pan  STS3215  Rover arm  not yet  ● Connected   |  (the SOL sidebar, when     |
|      | ▸ Described in your workspace, not seen yet · 4            |   open: ⌘J / Ctrl J)        |
```

The main column is at most 980 px wide with 24 px 28 px padding and scrolls on its own. The page
has no SOL panel of its own: SOL is the shell's sidebar (`docs/wireflows/sol-sidebar.md`), opened
and closed with its menu-bar toggle or ⌘J / Ctrl J like on every screen (one open state for the
whole shell, closed on first run). The page works with it closed: the card slot always shows the
open card and the working line. Top to bottom, fixed:

1. **Header.** "Hardware" (20 px/600), the line "Robot parts Solus knows about, and whether each
   one is connected.", and the page's one permanent button, a ghost "+ Add hardware". The page
   draws its own header; there is no second top bar.
2. **The card slot**, 20 px below.
3. **Done so far**, a fixed 30 px row.
4. **"Robot parts · N"** and the parts list.

The page shows nothing else: no topology, links, channels or bench controls. Without an open
project it draws the header alone, the button disabled.

One chat drives the page: the project's current SOL chat on the Hardware surface
(`useSolChat(projectId, 'hardware')`). The page uses it for the slot and the plug-in notice, and
on this screen the sidebar uses the same surface on the same session. Every turn it starts
(typed in the sidebar, a sidebar chip, the start card, an edit, an answer, a notice, a decision
made in the sidebar's thread, the resume after a card) goes as `action_mode: "do"` with
`force_confirmation: true`, so a gated call always parks a card (the server forces the same for
notices and card resumes). A slot press starts its turn and does not wait for it: SOL answers in
the sidebar, and a turn that fails says so there.

**The SOL sidebar on this screen** (`SolSidebarHost`, `screen === 'hardware'`):

- Tag `HARDWARE`; greeting, chips and placeholder as in `sol-sidebar.md` §6.
- **Cards stay in the slot** (`cardsInSlot`): a parked row that carries a card is not drawn in
  the sidebar's thread. A row with no card (a command, a CAD edit) can never reach the slot, so
  it stays in the thread, where it is decided — also as `"do"` with `force_confirmation`.
- **No running-processes strip.**
- **It always docks**, whatever the window width: an overlay would cover the card's buttons at
  the page's right edge. The page gets the room that is left (§Narrow widths).
- A SOL reply that finishes while the sidebar is closed raises the shell's "SOL replied" toast
  (`sol-page.md` §Session lifetime); with it open, none.

## Three states

| State     | Card slot                                                                | Done so far                            | List                                                                    |
| --------- | ------------------------------------------------------------------------ | -------------------------------------- | ----------------------------------------------------------------------- |
| A1 Start  | the start card "Plug in your hardware" / [Connect a robot computer]      | empty                                  | "No robot parts yet"; the described group when the workspace has any    |
| A2 Midway | SOL's open card (an offer, an approval, a step or a problem), or working | this visit's receipts, joined by " · " | the robot's group and its parts, each with its status                   |
| A3 Done   | SOL's closing offer (for example "Add to workspace graph"), then idle    | every receipt of the visit             | every part Connected under its robot; lone parts under "Not on a robot" |

The cards' words in A2 and A3 are SOL's, written at run time; only the start card, the expired
card, the working line and the idle line are the renderer's own.

**The start card** shows while the list is empty and nothing else fills the slot, and again after
"+ Add hardware" whatever the list holds. Pressing its button sends its sentence to SOL and turns
it off for the rest of the visit (until "+ Add hardware"). A device that was already plugged in
when Solus started needs no press: the first time the page opens in an app session SOL is told
about it (§"The plug-in notice and the toast"), and its card takes the slot before the start card.

**"+ Add hardware"** clears the caller's "Not now" list (`DELETE /hardware/devices/dismissals`
through the typed client), so devices waved off are offered again, and shows the start card. A
clear that fails (a hosted API has no machine to clear) is not shown; the start card still comes.
It also announces to SOL, again, every device that is plugged in and still unclaimed (§"The
plug-in notice and the toast").

## The card and its slot

Built in `features/hardware` (`HwCard`, `CardSlot`, `DoneSoFar`).

- **The slot** is a fixed 132 px `aria-live="polite"` region and is never blank. It shows, in
  order: the caller's open card (`GET …/sol/cards/open`); the working line (pulsing dot, what SOL is
  doing from the `tool_call` frame's `working`, else "Identifying <device>" while a plug-in
  inspection of a device the reader has not dismissed runs, and the seconds elapsed); the local
  start card when the page asks for it; the idle line "Nothing needs you right now. Anything you
  plug in shows up here." in a dashed outline. It reads the open card on mount, on window focus,
  after every decision or answer, when the page asks, and every 5 s while the document is visible.
  The page asks on each SOL stream frame that can open a card (a tool call, a parked card) and
  when a turn starts or ends; text frames are left to the 5 s read (narrower than "every frame":
  one read per token batch would be hundreds of requests a turn). A failed read keeps what is shown.
- **The card** is a grid `3px | 1fr | auto`, radius 6, at least 132 px. Offer: `--sur`, `--acc`
  edge, no kicker. Approval: 10% `--warn` over the page ground (opaque), a `--warn` border all
  round, kicker "APPROVAL · THIS CHANGES THE HARDWARE". Step: `--sw` edge, "YOUR STEP". Problem:
  `--err` edge, "PROBLEM". The title is one line (ellipsis). The body clamps at two lines with a
  "more" toggle that shows all of it and the card's `more`; a `backtick` span is a code chip. A
  card opened with "more" grows over the rows below the slot and never moves them. A `field` is a
  mono label and a 220 px input; the primary is disabled while the field is empty. Buttons sit on
  the right: the primary, and the secondary as a ghost when there is one. A status line and a
  progress bar are drawn only when the page passes them (the Card contract carries none).
- **The complete action is behind "more"** (SOLUSDEV-326 P5; contract §Cards 3). An open card
  carries its stored, redacted rows (`OpenCard.preview`). When it has any, "more" is offered in
  Expert and Guide alike and shows, under the body and the Guide-only `more` sentence, every row:
  its label, then `before → after` (or the value alone when nothing is replaced), as text with
  its line breaks kept. The rows sit in one bounded region (at most 168 px, scrolling inside, in
  the Tab order) so a 50-row action never covers the page; the opened card still lies over "Done
  so far", as any opened card does. So the edit card shows the whole change, the flash card its
  commit, size and saved firmware, and `add_parts` every part past "and N more". The expired
  card shows no rows. Rows are presentation only: the decision is still a decision and nothing
  else, on the stored arguments.
- **The live status line.** While the approval of a tool that streams output runs
  (`code.arduino_upload`, `code.arduino_read_chip`, and the command tools of
  `docs/api/code-command-execution.md` §5.4), the slot reads
  `GET …/sol/confirmations/{id}/output` once a second, from the press until the decision
  settles, and the pressed card shows the newest output line as its status: one line, at most
  120 characters, escape sequences and control characters stripped, printed as text and not
  announced (the slot is a live region). Nothing is read for "Not now", an edit, a question or
  a tool that streams none; a failed read costs the line only. The pulsing dot follows the
  app's reduced-motion rule and the card's leave is unchanged.
- **The firmware chain is cards SOL sequences, never one card** (SOLUSDEV-326 P5; docs/api/
  hardware.md §4): the edit ("Edit `<file>`" · Save the edit, an offer, `machine.write_file`),
  then the compile ("Compile `<sketch>` for the Nano" · Compile, an offer: nothing on the board
  changes), then the flash ("Approve: flash `<sketch>`" · Approve, the amber approval). Each is
  its own parked call, takes the slot in turn, and SOL continues after any decision on it. The
  edit card's body names the file, its line count and its size; the whole change is its stored
  rows.
- **The start card** is local, never a parked call: "Plug in your hardware", one button, "Connect
  a robot computer", which sends that sentence to SOL. Pressed while SOL is still replying, the
  sentence waits for that turn and goes after it (as does "Ask again" on an expired card). The start card leaves on the press, so it cannot be pressed
  twice while that turn runs, and comes back only when the sentence never reached SOL (the turn
  failed, or the send itself threw).
- **A press.** On a gated card the primary approves and the secondary rejects through the decide
  route (a decision and nothing else). On a question card (`ask_user`) they answer 0 or 1 through
  `MessageCreate.answer`, with the field's text when the person changed it; the decide route is
  never called. The slot hands the page the whole open card with an answer, so it is posted to the
  conversation the question was asked in (the only one the server takes it in). The answer turn
  may wait behind a live one, and until it lands the server still lists the question as open: the
  answered question is kept out of the slot meanwhile, so it cannot be answered twice, and comes
  back only when the answer never reached SOL. Its `receipt` joins "Done so far" once the answer
  turn was admitted, not on the press. **An edit answers its
  card** (contract §Cards 5): the primary of a gated card whose field was edited never calls the
  decide route. It posts one `MessageCreate.answer {question_id: <the card's confirmation id>,
choice: 0, text: <the new value>}` in that card's conversation; the server expires the card
  without deciding it (so an edited device offer is never the "Not now" that dismisses the
  device) and writes the turn itself, `<field label>: "<new value>"` with the value JSON-quoted
  as data: the field was prefilled by SOL, so what the person did not retype never reads as
  their own words. The card is treated as an answered question: kept out of the slot until its
  turn has gone, back when the turn failed. Nothing was approved, so the button keeps its own
  label (never a success word), nothing joins "Done so far" and nothing is resumed: SOL
  continues from the answer turn. In the SOL thread the turn is the receipt line
  `Edited: <field label> — <new value>`, live and reloaded. "Not now" on an edited card is still
  only a rejection, and an untouched field an approval. The field's whole value is its tooltip,
  and past 24 characters its length is written beside it ("74 characters"). After a
  decision on a
  card with `resumes`, SOL is continued in that card's conversation, including after a refusal
  (expired, stale, already decided). An approval that ran adds the card's `receipt` to "Done so
  far". A decision the server refuses (expired, stale, already decided, or the tool failed) never
  reads a success word and files no receipt: the button keeps its own label, the server's own
  words show on the card's error line for 2.4 s, and then the card leaves. A decision that never
  reached the server keeps the card and says "That did not go through. Try again." Every decision
  made here is told to the chat (`cardDecided`), so the card's row leaves the thread too — on the
  SOL page it is no longer a live card, and a restored "Awaiting your approval" (or, for questions only, "Waiting for your answer") line is not left
  with no card under it.
- **Expiry.** A card that passes `expires_at` while it is on show becomes the Problem "This card
  expired" / "SOL asked something you did not answer in time." with "Ask again", which sends the
  fixed sentence "Please ask me again about the card that expired." (never the card's own title)
  to the conversation the expired card was asked in. It does not use up the start card: on an
  empty list the start card is offered again afterwards. It stays until it is answered or another
  card is open.
- **Motion.** On the press the other button is disabled and the pressed one keeps its own label
  until the press went through (the decision came back, the turn was handed over); only then does
  it read its result word for 600 ms ("Approved" on an approval, "Added" when the label starts
  with "Add", else "Done"; a secondary keeps its label). A success word is never shown for a
  decision the server may still refuse. The card leaves in 160 ms (fades, rises 6 px); the next arrives in 200 ms
  (fades in, drops 4 px). Focus moves only to the card that follows the person's own press, once,
  and only while their focus is on the page itself or still in the slot: a question card's primary
  takes it, and a gated card is focused itself (one Tab from its buttons), never the button that
  decides it. A card that arrives on its own, and the start card, never take the focus, so a stray
  Space or Enter cannot approve anything (CLAUDE.md §7; narrower than the design's motion step 4).
  With reduced motion both are a 120 ms fade.
- **Arrival guard.** A card read from the server takes no press for its first 450 ms on show,
  whatever it replaced (the start card, the expired card, another card, the card just answered): a
  click aimed at the button that was there a moment ago never decides or answers a card the person
  has not read (CLAUDE.md §7). The arrival is stamped before the card is painted (a layout
  effect), so there is no moment in which it can be pressed unguarded. The local start and
  expired cards are not guarded.
- **Done so far** is a fixed 30 px mono row: "Done so far: " and this visit's receipts joined by
  " · ", or empty (the row stays, so nothing below moves).

### The Step card (SOLUSDEV-326 P7)

Planned 2026-11-21 (SOLUSDEV-326 P7; contract §Cards 8; docs/api/hardware.md, "Servo buses and
guided steps"). Guided steps start from one approval card, the plan card, and then show one Step
card at a time.

- **The plan card** is an approval like any other: "Approve: set 6 motor IDs" (or "Approve: turn
  torque off and calibrate"), Approve / Cancel. "more" shows every step and every write in it. It
  files no receipt: the last step carries the operation's.
- **The Step card.** Kicker "YOUR STEP", the `--sw` edge. The title and the body come from the
  plan (SOL's `say`). On a write step the body adds a Solus line naming the write and its physical
  effect ("Writes ID 6 to this motor's memory."; "Turns torque off on 6 motors: the arm goes limp
  and can fall; hold it."), and the primary is Solus's own label ("Set it to ID 6", "Turn torque
  off"). On another step the primary is the plan's. The secondary is "Stop", or the plan's other
  choice on a step that does not write (for example "Use a LeRobot file instead"). Both decide the
  card: the primary approves, the secondary rejects.
- **The status line and progress.** While a Step card shows, the slot reads
  `GET …/hardware/guided/{confirmation_id}/status` once a second and draws its `line` as the
  card's status line and `done / total` as the progress bar. The primary is disabled while the
  line says not ok (`ok: false`), and enabled when the route answers `null` (the step is over; the
  press then gets the server's own words). A failed read keeps what is shown. A range step's line
  names the joints that have not moved yet.
- **Receipts.** Neither the plan card nor a step adds a receipt, except the last step, which adds
  the operation's ("6 motor IDs set", "calibration readings taken").
- **Stop.** A Stop is never refused as too many decisions. It frees the adapter at once. When the
  plan wrote torque off, the ended-steps line and receipt say "The arm is now limp: support it."
  As built (2026-11-22): the line is on the last step's receipt, on an end no press made, and on a
  Stop press when a torque-off write ran. The Stop's decision summary says how many steps wrote
  ("stopped by you after N steps that wrote to the motors"). A Stop is not counted against the
  decision cap; a repeat press on a card already decided is capped.
- **The end.** SOL is resumed only once the steps have ended (Stop, the other choice, the last
  step, or a step that failed), never after each step. An end no press made (time-out, restart, a
  deleted conversation) is a Solus line in the thread.
- **Order in the slot.** A running step shows before any older card; the rest stay oldest first.
- **The save card** follows a calibration: "Approve: save this calibration", one row per joint
  (offset and range), Save / Redo. Redo rejects it; SOL can then run the steps again.
- **The export offer.** After a save, SOL may offer the LeRobot calibration file: the
  `machine.write_file` card shows the whole file and one row saying whether the text is exactly
  what Solus composed.
- **Names for the motors.** When no config or library definition names the motors, a Problem card
  "Name the motors on this bus" has the field "Motor names and IDs". The primary is disabled while
  it is empty; what the person types is their answer, never an approval.
- **Behind a robot computer (SOLUSDEV-330 P12).** The bus write, guided, calibration and routine
  cards, in that order, add five rows behind "more" after the card's own rows when the adapter is
  behind a robot computer (docs/api/hardware.md, "Behind a robot computer"); title, body and
  buttons are unchanged:
  1. "Computer": `<label>` ("user@host").
  2. "Path": `This computer → SSH → <label> → <adapter>`.
  3. "Delay": a write `slowest <b> ms of 8 tries (at most 100 ms)`; a routine `typical <a> ms,
slowest <b> ms a bus exchange (<k> measured)` (the delay at park).
  4. "Be there": `Approve only beside the arm, with its power switch in reach.`
  5. "If the link drops": a write `If it lands, it reaches <label> within 0.5 s of being sent;
otherwise it is dropped there.`; a routine `The arm holds its last goal with torque on. If
<label> stops answering, Solus cannot turn torque off: cut the servo power.`

### The routine card and its Stop (SOLUSDEV-326 P8)

Planned 2026-11-22 (SOLUSDEV-326 P8-T0; docs/api/hardware.md, "Motion routines"). A motion routine
is one approval card, then a running row while the arm moves. Reduced motion rules are unchanged.

- **The approval card.** Kicker "APPROVAL · THIS CHANGES THE HARDWARE", the `--warn` treatment. Example
  (spec card #13, "each joint 5 degrees and back"):
  - Title: "Approve: move 3 joints"
  - Body: "<robot>: shoulder_pan, elbow_flex, wrist_flex · 4 s. This moves the arm."
  - Rows, behind "more": one per joint, label "shoulder_pan", before "10 deg", after the range the
    routine may use ("5 deg to 15 deg"), with "(requested 5 deg to 20 deg; limited by config)" when
    clamped; then "Duration", "Speed", "Torque limit" ("50%") and "Stops" (as built; docs/api/hardware.md).
  - Primary "Move the arm", secondary "Cancel". No receipt.
  - A sim routine shows its sim rows behind "more", and the row "Assumes the sim zero is this joint's
    calibrated middle." (a sim routine's card is the same card, with the sim rows added.)
- **The running row.** The Step card's style (kicker "YOUR STEP", the `--sw` edge). Title "Moving
  shoulder_pan" or "Moving 3 joints". Body: the plan's summary, then "Stop holds the arm where it is."
  Primary "Done", disabled while the status line says not ok, which is while the arm moves. Secondary
  "Stop". The status line reads "Moving: 3.2 s of 4.0 s" once a second, from the status route.
- **Stop.** Stop is the card's second button, and it is never refused as too many decisions. It frees
  the routine at once. The arm holds where it is, with torque on. The outcome turn says so, and says
  that turning torque off is a separate card.
- **Done.** Once the routine has ended, the primary enables and the press returns the outcome. A `done`
  end adds the receipt "<robot>: routine done" to "Done so far". Any other end adds nothing.
- **The end no press made.** A time-out, a stop from a finding or a gap, a restart or a deleted
  conversation settles the running row as ended, and the Solus turn says why. The card leaves, as an
  expired card does.
- **The Live Bench Stop.** On the Live Bench session header, a Stop button shows while that session's
  routine runs: within about 1 s of the approval (the open card is read every 1 s while the bench observes a robot), and it hides
  within 0.5 s of the end (the running row's status is polled every 0.5 s). It
  posts the same reject as the running row's Stop: it is never refused as too many decisions, and it
  sits in the Tab order after the header's own controls. If the reject does not reach Solus, a line
  under the header reads "Stop did not reach Solus: press it again, or use the Hardware page." Space
  and Enter never approve anything, and the button takes focus only when the person moves focus to it.
- **Order in the slot.** A running routine row shows before every other card, including a running
  guided step. A card that arrives on its own never takes focus.
- **Guide mode.** A routine card is never parked in Guide mode. The slot shows the refusal line instead
  (docs/api/hardware.md, "Refusals").
- **Behind a robot computer (SOLUSDEV-330 P12).** The routine card adds the five rows of "The Step
  card" section, in their routine forms, behind "more" after its own rows; title, body and buttons
  are unchanged.

### The interrupted line and the simulated arm (SOLUSDEV-326 follow-ups C and D)

- **The interrupted line.** When the app starts and its sweep finds a routine that never ended, the Hardware page shows one line above the card slot for each robot: "Solus stopped while <robot> was moving. Its motors are still holding with torque on." with a **Dismiss** button. The line carries no card. SOL offers the existing torque-off card from its thread. Dismiss removes the line, and a torque-off write for that robot that goes through removes it as well: a bus-write card whose torque-off verified, or a guided torque-off step that completed. An uncertain or failed write leaves the line. SOL's context carries the line as "stopped mid-routine, motors still holding torque on: <robot>", so the person can ask SOL what is still holding torque. A read that fails draws nothing.
- **The busy card.** When a port is held by another program or by a Solus session, SOL's `inspect_device` says so and the model parks a Problem card in the card slot titled "This port is busy", whose body is the busy sentence (it names the program when Solus can see it). Its primary is "Try again", which listens again without approving a restart; a port still busy yields a fresh card on the next call. Its secondary is "Not now".
- **The simulated arm.** With `SOLUS_DEV_SIMULATED_ARM=true` outside production, one device "Simulated arm" (six servos) is in the device list. Every card it produces says "Simulated arm" where it names the device: the step cards, the motion card and the calibration and bus-write cards. Its calibration range step records a degenerate range, since nothing moves by hand on it. It is for walking the cards before a real arm is on the desk, and it is never registered in a production build.

### Board cards (SOLUSDEV-326 P9, spec cards 13 and 14)

Planned 2026-11-22 (SOLUSDEV-326 P9-T0); as built at the P9 closing (SOLUSDEV-326 P9-T11). The card slot's
existing grid and offer style apply.

**Card 13, offer: "This is your <project> board".** Appears when `hardware.inspect_device` returns a
`board_match` for a device whose family matches exactly one programmable chip of a design in this
workspace and exactly one such device is plugged into this computer. Body: "An STM32 board is plugged in,
and this design uses one: <refdes> in your KiCad schematic. I already know its pins and the parts on it."
(the family words come from the device, "an STM32", and the body names the schematic refdes). Buttons:
"Add" and "Not now". "Add" calls `hardware.add_board` with the `inspection_id`. "Not now" dismisses the
device, as the existing offer does. Preview rows: Board, Chip, Expected parts (`<n>: <roles>`), Limits, Device.
The title, "Added" confirmation ("<project> added") and the consent line are the card's own.

**Offer without a device: "Add <project> as a board".** Appears when SOL proposes a board in the workspace
(a KiCad project with a programmable chip) and no board part exists for it yet. Body: "<refdes> is a
<value>, a programmable chip. Adding it shows its pins, the parts on it and the limits from your
schematic." Buttons: "Add" and "Not now". "Not now" writes nothing. Preview rows: Board, Chip, Expected
parts (`<n>: <roles>`), Limits (`<quantity> <value> <unit>`, or "none in the design").

**Several candidates (no card).** When the match is ambiguous (several designs of the family, or several
identical devices), no card is offered for the device. SOL asks which board it is, in its own words, and
the person unplugs the one they mean; the device watcher's diff names it. No fixed question text is built
in code.

**Card 14, the firmware mismatch: not a card in P9.** The check parks no card. Its `board.firmware_mismatch`
finding shows through the existing findings list. On the B4 panel (below), the "Firmware check" section
shows the badge "N mismatch" and, for each stored mismatch, the line "The code reads <kind> on <code>. The
schematic routes <net> to <schematic>." (for a pin, a bitrate or a gain alike, the kind word is the same
template). Its two ghost buttons are "Show in code" and "Show in schematic", shown only when the panel is
given those actions. "Propose a fix" is not built in P9 (the firmware recipe exists, but it needs a board
brain; see the route plan's Residuals).

**Refusals** (card 13 and the offers) use the words in the route plan's table. Guide mode refuses
`hardware.add_board` with the generic mode refusal (the tool "changes the connected tool"), not a
board-specific sentence.

**Card 15 (approval, flash) is not in P9.** No board pin is written and no firmware is flashed. The blink
step is deferred (the route plan's "The blink step").

### The parts list (`features/hardware/PartsList.tsx`)

"Robot parts · N" (13 px/600; N counts parts), then the column headers (mono 10 px uppercase:
Part, What it is, Robot, In workspace graph, Status) over one grid (1.25fr 1.2fr .9fr 1.05fr
.9fr, gap 12) in a bordered `--sur` container. The component reads through the typed client, on
mount, after its own Add, and when its `refreshKey` changes (the page changes it after a decided
card and when a SOL turn starts or ends): the manual robots
(`GET /entities?type=physical_robot`), every part-like entity with its robot
(`GET /hardware/parts?ownership=all`, all pages up to 1000 rows), the machine nodes
(`GET /entities?type=machine`; the device memory reaches a machine's owner alone) and
`GET /hardware/expected`. The plugged-in device rows come from the shell's one device store, so
a status follows a plug or an unplug with no read: the store also keeps each remembered row
(one carrying `last_seen`, so the machine's owner alone) that left while it watched, stamped
with the moment it left, and that is newer than the memory as last read — a part unplugged
with the app open reads "Last seen just now", never the older snapshot and never "Not
connected". A project switch or a sign-out drops them; the next read has the machine's own. Everything on show is what the reader may see
(`docs/api/hardware.md` §1a); every name is someone's own text and prints as text.

- **Groups.** One `--sur2` row per robot, "<robot> · N parts", oldest robot first, its parts
  under it oldest first; then "Not on a robot · N" for manual parts no robot holds. A
  connector's part no robot holds is workspace design and is not listed. A robot with no parts
  (a plain connection) says its own status on its group row. A row that a later read brings
  fades in with `local-row-in` (180 ms, off under reduced motion) at the end of its group; the
  first read animates nothing and no row that was on show moves.
- **In workspace graph.** "in graph", or "not yet" with a button: an outlined "Add robot" on a
  robot's row, a text "Add" on a part no robot holds, which reads "Remove" once that part is in the graph (FU-B: no card; every reader sees the button, and the server refuses anyone but the onboarder). Both are the person's own action:
  `PUT /hardware/entities/{id}/graph {in_graph: true}`, no card, then the list reads again. A
  robot's part has no button of its own (the route refuses it: it moves with its robot; narrower
  than the design, which draws "Add" on every part). A refusal prints under the table (never in
  it: a rowgroup holds rows only) in the server's own words (`hardwareErrorText`), so it names
  only hardware the reader may see; it goes when its row does.
- **Status** is a dot and a word, derived on every render and never stored (`partStatus.ts`):
  Identifying (pulsing `--acc`: its device row is `inspecting` and the reader has not said "Not
  now"); Connected (filled `--ok`: the robot's connection is `connected`, or its device is
  plugged in); Unknown, streaming (filled `--ok`: the same, for a robot with no parts); Last seen
  <n> minutes/hours/days ago, or "just now" (filled `--mut`: the device is not plugged in and
  the machine remembers it, or the store saw it leave); Not connected (hollow `--err` ring: neither); Not seen yet (hollow `--mut` ring:
  described rows only). A part's device is the one its `device_ref` names, else one bound to it,
  else (with no `device_ref`) one bound to its robot. While any row reads "Last seen", the
  list draws again each minute so the words advance on a page nobody touches; the clock rests
  while the window is hidden and the words are brought up to date the moment it shows again.
- **Empty.** The headers and a 44 px dashed box, "No robot parts yet".
- **Described in your workspace, not seen yet · N.** A collapsed full-width button under the
  list (`aria-expanded`, a chevron, and on the right the mono "from <sources>"), hidden when N is
  0; N is the rows plus `more`. It expands into rows of the same grid: name, what it is, the
  robot's name or "none yet", "described only", "Not seen yet", then "and N more" when rows were
  left out.
- **Narrow widths** (CSS only: container queries on the page root, `.hw-page`, so they measure
  the room beside the sidebar, not the window). Page under 1100 px: the Robot column goes and
  the robot is a second line of the Part cell; under 900 px the headers go and a row is two
  lines (name + what it is / graph + status).

## Entry points

- **The rail**: the Hardware item (`Icons.hardware`, tooltip and accessible name "Hardware")
  between Workspace and Live Bench, icon-only like the others.
- **Workspace › Add › Hardware**: a row that closes the Add modal and opens this page
  (`docs/wireflows/workspace.md` §Add).
- **Live Bench**: the add menu's last row, "Onboard new hardware", opens this page (the
  `onAddHardware` prop the shell gives `BenchScreen`; SOLUSDEV-330 P2, `live-bench.md` §7). The
  bench's old "Add hardware" button and its device banner are gone.
- **The plug-in toast** (below), the menu bar and the command palette.

## The plug-in notice and the toast

The shell subscribes once to the project's device rows (`useDeviceStream`: one `GET /detected`
seed, then the `hardware.devices_changed` frames) and keeps them in `deviceStore`; the page reads
from there. A device **arrives** when its row becomes an offer: it has a device ref, nothing the
reader may see binds it (`bound_to` null), the reader has not said "Not now" (`dismissed`), and
its plug-in inspection has settled (`state` is `inspected`, `busy` or `unknown`; `inspecting`
waits). What was plugged in before Solus first read the rows raises no toast, but it is an offer
like any other.

**Each offer is announced to SOL once per app session**, however the page comes to it: it was
plugged in before Solus started, the toast stood in for it while the page was closed, or it
arrived with the page open. The renderer keeps the set of announced offers for its lifetime
(`announced` in `deviceStore`); a sign-out or a project switch empties it, and a device leaves it
when it stops being an offer, so one that is unplugged and plugged in again is a new arrival. A
device the person waved off with "Not now" is not an offer and is never announced.

- **While the page is open** (`usePlugInNotice`) an offer not yet announced this session is
  announced to SOL with `MessageCreate.notice {kind: "device", device_ref}`, 2 s after the page
  first sees it (a port that flaps inside the 2 s is one arrival; a device that leaves, is bound
  or is waved off inside them is not announced). A notice waits behind a live SOL turn and is sent when it ends, never
  cutting it off. The server writes the turn's words and SOL answers with a card in the slot.
  In the SOL thread the notice is a quiet Solus system line, never the person's bubble
  (`docs/wireflows/sol-page.md` "Cards in the thread"); an answered question card is a receipt
  line there, "Answered: <label>". A
  409 `notice_debounced` and a 422 (the device has gone) leave nothing in the thread; any other
  failure is not retried. A device that leaves and is plugged in again is a new arrival.
- **While the page is closed** the shell raises one toast instead: "Something was plugged in" /
  "Open Hardware to see it." with the action "Open Hardware". No notice is sent then, but the
  shell remembers which devices the toast was about (`deviceStore.unannounced`; a device leaves
  that list when it stops being an offer).
- **Opening the page** for the first time in a session announces every current offer, through
  the same 2 s wait and the same queue: a device plugged in before Solus started gets its card
  without a replug, and the toast leads to a card. A later open announces only what is new or
  remembered from a toast: a device already announced does not start a SOL turn each time the
  page opens. A notice still inside its 2 s when the page closes (or when React StrictMode
  remounts it) is remembered as owed, and the next open sends it, once.
- **"+ Add hardware"** clears the "Not now" list, shows the start card and announces every device
  that is an offer at that moment again, although it was announced before, after the same 2 s.
  The server's own 2 s debounce bounds repeated presses.

## Narrow widths

The page's breakpoints measure the page (`.hw-page`), which is the window less the rail and,
when it is open, the sidebar (360 px by default, 320 to 480 by drag). The sidebar never overlays
this page.

- Page 1100 px and wider: as drawn.
- 900 to 1099: the list drops the Robot column into the Part cell as a second line.
- Under 900: the list's headers go and a row is two lines (name + what it is / graph + status).

## What else still renders hardware

- **The robot panel** (`docs/wireflows/workspace.md` §Physical Robot; Design B1): the robot's
  name with Rename, the Robot and status chips and `robot · N parts · M brains`, then Parts,
  Config, Calibration, Live Bench and In this workspace, plus pending link suggestions with
  Accept and Reject when there are any, and the two-step Delete robot (its parts are retained,
  and appear on this page under "Not on a robot"). It lists no unassigned parts and has no
  Attach: lone parts live on this page, and attaching one to a robot is SOL's
  (`hardware.add_parts`).
- **The Hardware CONFIG editor and its private sources panel**, below.
- **The robot as wired** (robot → brains → endpoints and buses → parts, four columns) in the
  Workspace, shown when a robot is opened (`docs/wireflows/workspace.md` §Physical Robot); a board
  that is both an upstream device and a downstream brain appears once, and missing facts say
  unknown.

### Configuration and local source references

Selecting a Hardware CONFIG opens the v2 editor for its configured subject, not a note editor.
GET is pure; absence remains absent until explicit first save. Save sends the expected version,
preserves unrelated fields and records changed leaves with user provenance. A 409 retains the
draft and offers reload. CODE CONFIG keeps its separate environment view.

The source subsection lists opaque references, opens MAIN's native picker and rechecks bytes.
Shared `source:<UUID>` maps to a bare UUID IPC key. An approved migrated reference can be
explicitly relinked; known same-file picks normally reuse their reference. Changed bytes require
review before private authorization is updated. Paths stay in the account/project private store;
shared calibration values and provenance never change merely because a file was relinked.
Browser-only use shows honest native-picker unavailability. Unknown/corrupt/newer private state
is not silently reset. Late list/pick/recheck and CONFIG read/write responses are discarded across
account/project/entity changes, including A→B→A.

Robot deletion uses the sidebar's concrete two-step confirmation, retains parts and independent
configs, disables obsolete bindings, cancels pending connection work and releases the device.
CONFIG deletion names its binding effects and cannot trigger recreation through a later GET.

### Registered widget roots (SOLUSDEV-262 W5)

Project overview lifts persisted Live Bench and installed widget registrations into top-level
nodes, preserving graph UUIDs and underlying contains relations. No installed registration means
no fabricated widget node. Cards show installation/blocked state and open the existing supported
page view; disabled or blocked widgets explain their state and cannot open. Live Bench opens its
existing tab. Installation/removal refreshes this projection from current project graph data.
For older projects whose persisted registration layer is absent, Workspace initializes it through
the existing member-authorized reconcile action, then rereads the graph. Failed initialization
shows a bounded retry control; a viewer is told that a project member must initialize widgets.
