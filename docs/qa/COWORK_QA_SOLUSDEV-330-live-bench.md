# Cowork QA: Live Bench (SOLUSDEV-330)

**Status:** FIRST DRAFT (2026-11-23). Written for the phases that are built: P1 to P7, P5C, P8's twin (P8a), P9, and stopping a session while a routine moves (S), added 2026-11-24. Sections P8b (sync per node), P10 (streaming from a robot computer) and P12 (writes, calibration and motion behind a robot computer) were added on 2026-11-24. Section P10 (streaming from a robot computer) is written. No phase from P6 on is gated yet.
**Who runs it:** a tester with the running app, this file, and nothing else.
**Governing docs (read-only for you):** `docs/wireflows/live-bench.md`, `docs/api/bench-sessions.md`, `docs/api/bench-tools.md`, `docs/api/bench-runs.md`, `docs/contracts/telemetry-packet.md`.

This file tests Live Bench: SOL running the bench through its own tools (P1), the bench screen that starts as one add button and fills with windows made from onboarded parts (P2), one time axis for every source (P3), recorded sessions and what SOL writes when one stops (P4), cameras on this computer (P5) and a camera tied to its own part (P5C), recordings opened from a file (P6), how SOL looks at a camera (P7), the Digital twin and "Show on Live Bench" (P8), the Simulation node and saved tests in sim and on hardware (P9), and stopping a session or a recording while a routine moves the arm (S).

Read the **Ground rules** and **Tags** before you start. They decide what a pass means.

---

## Ground rules for the tester

1. **Reads and listening need no card.** Starting or stopping a listening session, recording and every read run at once, with no card. Setting a baseline and mapping a recording's channel to a part are cards. If a card's action happened without your press, that is a **fail**.
2. **Nothing on the bench restarts, flashes or moves hardware on its own.** The one exception is the first open of a running board: listening to it restarts it, and the product asks you first (a dialog on the bench, or a card from SOL). Do not restart, flash or move anything yourself beyond what a step tells you.
3. **SOL's words are its own, written at run time.** Where this file says what SOL says, it gives the **kind** of answer and the **tool** SOL should use, not exact prose. Only the words this file puts in quotes as on-screen text are fixed. In a test environment SOL's model may be a scripted provider: then check the tool and the card, not the prose.
4. **The bench never detects anything.** Every "in range", red tint, tag and chip comes from an open finding or from the server's checks. A window that turns red with no finding behind it is a **fail**.
5. **Nothing leaves the bench on its own.** A part that stops streaming keeps its window, greyed. If a window disappears without your act, that is a **fail**.
6. **Record what you see.** For any row with quoted words, copy the words you actually saw into your notes. Do not "fix" them. Where a row says the words are SOL's own, write down what appears.

### Tags

Each checklist row ends in one tag. Only the tags below exist.

- **NEEDS REAL HARDWARE**: the row needs a physical board or camera. Nothing in development exercised this row against that hardware (there was no camera on the development desk, and the development Arduino stayed silent). You must run it with the real thing.
- **SIMULATED IN DEV**: during development this row was proven only by fixtures, replays, recordings, a fake camera or tests. The in-app look and the real end-to-end behaviour are still owed. You still walk the row in the app, and a pass means what you see in the app.

A row tagged NEEDS REAL HARDWARE is not a pass until you have run it on real hardware. Rows in section Z are known gaps. Do not mark them pass.

---

## Required setup state

### Accounts and team

- **User A**: an account on **Team 1** (the tester's own account, owner or admin). User A onboards every piece of hardware in this file.
- **User B**: a second account, a **teammate** on Team 1 (member role). Used in section D.
- **User C**: an account on **Team 2**, with its own project. Used in section D.
- Each team has one project. Call the Team 1 project **Rover project**.

### Services

1. **Postgres and Redis** up (`make db-up`). Migrate the database you use to head: `cd packages/api && uv run alembic upgrade head`.
2. **Local API runner**: start it with `make dev-api` from the repo root and keep the terminal open. The bench's session tools (start, stop, record, watch) exist only on a local, non-production API with the local runner.
3. **Environment values**, set in the API runner's environment (not in the desktop shell). Nothing here is written to an `.env` file for you; set them yourself.
   - `SOLUS_APP_ENV` must be the development value. Opening a recording from a file (section P6) is refused on any other API.
   - A model provider for SOL. Without one, SOL's turns fail. A scripted provider is acceptable: then rows that depend on SOL's words check the tool and the card only.
   - `SOLUS_BENCH_LOOK_DECODER_BIN`: the path of the decode-only video program your environment documents. Needed only for SOL to look at **video recorded from a live camera** (P7.12). Unset, such a look answers that it cannot read that video.
   - `SOLUS_CONVERTER_WITHOUT_LANDLOCK=1`: only on a Linux computer whose kernel has no Landlock. Without it, opening a recording from a file is refused there. Do not set it otherwise.
   - Optional: `SOLUS_BENCH_RECORDING_SPOOL_DIR` (where a recording's pieces wait before upload). Unset is fine.
   - Set `fs.inotify.max_user_watches=524288` on the machine that runs the desktop dev server.
4. **Companion**: the desktop app starts the companion for local hardware. It must be running (the app shows it in the process strip).
5. **Desktop**: `pnpm --filter @solus/desktop dev`. Sign in as User A and open the Rover project.
6. **Development only, optional:** `SOLUS_DEV_FAKE_CAMERA_FILE` in the desktop's environment makes the app play a `.y4m` video file as a camera. Use it only to walk the camera rows when no USB camera exists; such a row is still owed on a real camera (section Z).

### Hardware and local files

- **One Arduino** (any Arduino-class board on a USB serial port) running a sketch that prints **one JSON line per sample** on serial, at a steady rate (20 to 100 lines a second is good). Each line carries at least two named numeric channels and a time field that counts **milliseconds since the board booted** (Arduino `millis()`). One channel should be something you can change by hand (a potentiometer, a light sensor you can cover, a temperature sensor you can warm).
  - Nothing else may hold its serial port. Close any serial monitor first.
  - The first time Live Bench listens to it, the board restarts. The product asks first.
- **One USB camera**: optional. Needed for sections P5, P5C and the live rows of P7. Without one, mark those rows ➖ blocked (or walk them with the fake camera of setup item 6 and still list them as owed).
- **Recording files** from the repository, folder `packages/api/tests/fixtures/recordings/`. Copy them somewhere you can pick them from the file picker:
  - `bench_mcap_plain.mcap` (MCAP, about 1.3 MiB, 12 s),
  - `bench_mcap_zstd.mcap` (MCAP with compressed chunks),
  - `bench_sqlite.db3` (ROS 2 bag, about 1.5 MiB, 12 s),
  - `bench_sqlite_filezstd.db3.zstd` (a ROS 2 bag compressed whole; Solus must refuse it).
  - Each holds the same 12 s of eight topics: `/battery/voltage`, `/camera/image/compressed`, `/camera/image_raw`, `/cmd_vel`, `/diagnostics`, `/imu/data`, `/joint_states` (joints `wheel_left_joint`, `wheel_right_joint`, `arm`), `/scan`. The camera's first 4 s move, the next 4 s are **frozen** (one picture), the last 4 s are **dark**.
- **An empty file** named `empty.mcap` (0 bytes), and a text file renamed `notabag.db3`, for the refusal rows.

### Onboarding the hardware first (not part of this test)

Live Bench shows hardware that was onboarded on the Hardware page. Before section P1:

1. Open **Hardware** in the rail (between Workspace and Live Bench). Plug in the Arduino. One offer card appears for it. Press **Add**. The board is listed under **Not on a robot**. A board that prints JSON lines becomes **one part** whose channels are the JSON keys. On the bench its window is a scalar window (kind word `sensor`) with a signal dropdown, unless a key is named like a position.
2. Keep it **out of the workspace graph** for now (its In workspace graph column reads **not yet**). Section D adds it to the graph later.
3. If you have a USB camera: plug it in and ask SOL in the sidebar "What cameras are on this computer?". A card "Found 1 camera on this computer" appears. Press **Add**. The camera becomes a part.

### For sections P8, P9 and S

- **CAD (P8).** A CAD source (an Onshape account) connected to the Rover project and synced in the Workspace, holding one assembly with at least two parts and at least one turning (revolute) mate. Sync it with this build, so its stored geometry exists. For P8.12, extra CAD that is over 8 MiB, too detailed, or over 128 parts, if you have it.
- **A part linked to a CAD body (P8 live rows).** A robot part with one position channel in degrees, linked to its CAD body before this test. To link it, ask SOL in the sidebar: "Link <part> to the CAD body <body name>." SOL uses `hardware.link_part` and parks a card titled `Link this part to 1 design node`, body `<part> ↔ <body name>.`, primary `Link`. Press `Link`; the receipt reads `<part>: 1 link`. (A fingerprint match the Workspace confirmed counts too.) In the Workspace, the CAD node panel's `Inside` row for that body then reads `joint · linked to hardware`.
- **A simulator (P9 sim rows).** A simulator on this computer that the Simulation panel lists as `· this computer` and that SOL can start a world in, with the companion running, and a simulation model of the robot (SOL makes one on request). Without a simulator, mark P9's sim rows ➖ blocked.
- **An arm (P9 hardware rows and section S).** A robot arm on a servo bus, onboarded on the Hardware page, its joints calibrated in degrees with both range ends set, the robot and its parts **added to the workspace graph**, and its bench session started by User A. There is **no arm on the development desk**: every row that moves an arm needs a real one and is tagged NEEDS REAL HARDWARE.
- **Hardware routines (P9 hardware rows and section S).** In the API runner's environment: `SOLUS_HARDWARE_BUS_WRITES=1`. Restart the API after setting it. Without it, a test on hardware is refused (P9.30) and no routine card exists.
- **Optional, development only: the simulated arm.** `SOLUS_DEV_SIMULATED_ARM=true` in the API runner's environment, outside production, with the local runner loaded, adds one device **Simulated arm** (six servos, IDs 1 to 6) to the Hardware page. Onboard it as a robot as for a real arm. Its cards name it `Simulated arm`. It is a development stand-in, **not a robot**, and a row walked only on it is not a pass. **What it can and cannot do here (read from the code, not run):** its servos never move by hand, so the calibration's range step sees the same position at both ends, and the calibration card refuses to save that range (`<motor>: range_min must be below range_max.`). Its joints therefore stay without a calibrated range in degrees. So on the simulated arm:
  - P9.30 and these refusals of P9.31 can be walked: routines off, a Guide turn, longer than 5 s, more than 8 joints, waypoints with different joints, parts not on one robot, not in the graph, no session, and `A part this test drives has no joint calibrated in degrees …` (the one every test that gets past the others reaches on it).
  - P9.31's `Put every joint this routine moves on Live Bench first.`, `Your session of this robot is being recorded. …` and `Another test is running in this session. …` cannot be reached on it: the degrees check comes first.
  - P9.32 to P9.39 and all of section S cannot be walked on it: no routine can start. A routine asked for directly is refused `<joint> is not calibrated: Calibrate it first.` These rows need the real arm.

### Desktop build

- A dev build of the desktop app that includes this ticket's work (`apps/desktop`). The rail has, in order: Home, Workspace, Hardware, Live Bench, SOL.
- **SOL modes**: Settings has two SOL modes, **Guide** and **Expert**. Start in **Expert**. The Settings switch does not make a Guide turn: every chat send (on the SOL screen and in the sidebar) and every bench turn runs as Build with confirmation, whatever the mode; the mode changes how much SOL explains, not what it may do. A Guide turn comes only from a plan card's button `Show me how instead`. In a Guide turn the session tools that start or change something (`bench.start_session`, `bench.stop_session`, `bench.record`, and a start of `bench.watch`) are refused; reads are not. The Guide rows (P1.17, P7.13) walk both.
- The SOL sidebar opens with **Ctrl J** (Linux) or **⌘J** (macOS). On Live Bench its tag reads `LIVE BENCH · sees the bench` and its field's placeholder reads `Ask SOL about anything on the bench`.

### Which hardware each section needs

| Section                     | Needs                                                                   |
| --------------------------- | ----------------------------------------------------------------------- |
| P1 SOL's bench tools        | the Arduino                                                             |
| P2 The bench screen         | the Arduino; nothing for the empty-bench rows                           |
| P3 One time axis            | the Arduino; a camera (or the fake camera) for the host-clocked source  |
| P4 Sessions                 | the Arduino                                                             |
| P5 Camera on this computer  | a USB camera                                                            |
| P5C Camera tied to its part | a USB camera (two identical cameras for the identical-cameras rows)     |
| P6 Recordings               | the recording files; the Arduino part as a mapping target               |
| P7 How SOL watches          | the recording files; a USB camera for the live rows                     |
| P8 The twin                 | synced CAD; a part linked to a CAD body (the real arm) for live rows    |
| P9 Simulation and tests     | a simulator for the sim rows; a real arm for the hardware rows          |
| S Stopping a routine        | a real arm (the simulated arm cannot start a routine); a camera for S.9 |
| D Permissions               | the Arduino; Users B and C                                              |
| X Edge cases                | the Arduino; the recording files                                        |

---

## Section P1. The bench as SOL tools

Needs the Arduino (onboarded, not in the graph), the SOL sidebar open on **Live Bench**, and an empty bench. Every request below is typed into the sidebar. For each row, note the tool SOL used (the sidebar's working line or the tool row names it).

SOL's bench tools: `bench.list_sessions`, `bench.start_session`, `bench.stop_session`, `bench.record`, `bench.list_runs`, `bench.open_run`, `bench.compare_runs`, `bench.what_changed` (none of these has a card) and `bench.set_baseline` (a card).

**P1.1 Start a session from chat (the board restarts).** Ask SOL: "Start a session on my Arduino." (use the part's name).

- _Expected:_ the board is running, so listening restarts it. SOL does not start anything yet. A card appears in the thread, title "Approve: restart the board to listen", its body naming the part and the board. Primary **Restart and listen**, secondary **Not now**. Press **more**: one row for the board, before "running", after "restarts". The board has not restarted yet.
- Tag: NEEDS REAL HARDWARE

**P1.2 Decline the restart.** Press **Not now** on that card.

- _Expected:_ the card leaves. The board does not restart. No session starts. SOL continues and says nothing was started.
- Tag: NEEDS REAL HARDWARE

**P1.3 Approve the restart.** Ask again, and press **Restart and listen**.

- _Expected:_ the board restarts once (its LED blinks as at power-on). The receipt reads "Started a session on <part>". SOL uses `bench.start_session` and says a session is listening. The bench shows the part's window (section P2 describes it). No `added` line about it appears in the thread: a session SOL starts sends no notice.
- Tag: NEEDS REAL HARDWARE

**P1.4 List sessions.** Ask SOL: "What is on the bench right now?"

- _Expected:_ SOL uses `bench.list_sessions`. It names the live session, its part and its counts, and says what can and cannot be checked yet (the part has no limit and no baseline, so nothing is judged against a reference). No card.
- Tag: NEEDS REAL HARDWARE

**P1.5 Record.** Ask SOL: "Record this session."

- _Expected:_ no card. SOL uses `bench.record` (start). The bench header's Record turns into `REC 00:0N` with a pulsing dot within about 5 s, and the sessions bar shows `Recording now · 00:0N`. The recording's default name is `Session <date time>`.
- Tag: NEEDS REAL HARDWARE

**P1.6 Stop recording.** Wait at least 30 s, then ask SOL: "Stop recording."

- _Expected:_ no card. SOL uses `bench.record` (stop). The header shows `Record` again. A new chip appears in the sessions bar. The session itself keeps listening.
- Tag: NEEDS REAL HARDWARE

**P1.7 List and open recordings.** Ask SOL: "List my recorded sessions", then "Open the newest one."

- _Expected:_ `bench.list_runs` (newest first), then `bench.open_run`. SOL gives the summary first: the part, the counts, findings if any, and the "what happened" lines of the write-up. Ask "Show me <channel> between second 5 and second 10": SOL calls `bench.open_run` again with the part and reads the window. No card.
- Tag: NEEDS REAL HARDWARE

**P1.8 A second recording, then compare.** Record again for at least 30 s (ask SOL, or press Record in the header), stop, then ask SOL: "Compare the last two sessions."

- _Expected:_ `bench.compare_runs`. SOL compares the two sessions of the same part. If you ask to compare when only one session exists, SOL says it needs an earlier session (it lists runs first) and does not invent one.
- Tag: NEEDS REAL HARDWARE

**P1.9 What changed.** Ask SOL: "What changed between those two sessions?"

- _Expected:_ `bench.what_changed`. SOL names both sessions and lists what changed, and lists separately what was **not recorded** (for example the firmware build, when Solus did not flash the board). SOL must say "not recorded", never "did not change", for those.
- Tag: NEEDS REAL HARDWARE

**P1.10 Stop the session.** Ask SOL: "Stop the session."

- _Expected:_ no card. SOL uses `bench.stop_session`. The part's window stays on the bench, greyed, and the header's status chip reads `Session ended` (or `Not connected`). The port is free: a serial monitor can open it.
- Tag: NEEDS REAL HARDWARE

**P1.11 Set a baseline: the card.** Start a session again (the board was opened already in this app run; it may still ask once more), record about 60 s while the board's values stay steady, stop. Ask SOL: "Make that session the baseline for my Arduino."

- _Expected:_ a card titled **"Make this session the baseline"** (an offer, not an approval). Body: "<session> becomes the baseline of <part>, with N measured bands." When the session's name is the part's or robot's own name, the session is named by its start time in UTC: the body says `The session of <day Mon year, HH:MM> UTC becomes the baseline of <part>, …` (for example `The session of 25 Nov 2026, 11:02 UTC`), and the receipt `The session of <day Mon year, HH:MM> UTC is the baseline of <part>`; it never says "This session". Press **more**: the line "A measured band is the range a channel stayed in during this session. Later sessions are judged against it only where no datasheet or config limit is stated." and one row per channel, labelled "<part> · <channel>", before "no band", after "<lo> to <hi> <unit>, <rate> Hz, <n> samples". Every channel has its row; nothing reads "and N more". Primary **Set baseline**, secondary **Not now**. Nothing is written yet.
- Tag: NEEDS REAL HARDWARE

**P1.12 Not now on the baseline card.** Press **Not now**.

- _Expected:_ the card leaves; no band is written; the part's Data check still shows `No reference yet`.
- Tag: NEEDS REAL HARDWARE

**P1.13 Set the baseline.** Ask again and press **Set baseline**.

- _Expected:_ the receipt reads "<session> is the baseline of <part>". In the Data check window the `No reference yet` line for that part goes away. The Arduino's window is a scalar window (kind word `sensor`): once the baseline is set it draws the band only as a shaded strip behind the plot (a light fill with dashed edges). It shows **no numbers, no band line, no limits line and no source** (a known gap, section Z). The words `expected band from a recorded baseline` and the limits line ending `Source: recorded baseline.` appear only in an actuator window (a part with a position channel); if your board has a key named like a position, check them there.
- Tag: NEEDS REAL HARDWARE

**P1.14 A value outside the measured band raises a finding.** Start a session on the board again. Change the channel you can change by hand well outside the range it had during the baseline (cover the sensor, turn the knob to its end) and hold it there for at least 2 s.

- _Expected:_ within a few seconds a finding opens on the part (rule: outside the baseline band; it needs at least 3 samples in a row lasting at least 1 s). The header's findings chip reads `1 finding`, the window gets a red border and the tag `F1`, and SOL may speak about it in the sidebar (a `finding` notice). The part is not in the graph, and it is still judged. In the findings list the headline is in bold and reads `<part name> <channel> reads <value>, above its baseline band of <low> to <high> <unit> for <seconds> s` (or `below`). Numbers have four significant digits and a whole number shows `.0`; a plain JSON board has no unit, so no unit is shown. Example: `Desk Arduino light reads 812.0, above its baseline band of 120.0 to 340.0 for 2.04 s`. The severity is warning: the card's second line reads `warning · ×N · last seen …`.
- Tag: NEEDS REAL HARDWARE

**P1.15 A limit outranks the baseline.** If the part's config states a limit for that channel (set one on the Hardware page's config editor), repeat P1.14 with a value inside the baseline band but outside the limit, then inside the limit but outside the band.

- _Expected:_ the stated limit decides where it exists; the measured band is used only where no datasheet or config limit is stated. The limits line names `Source: your config.` for the limit.
- Tag: NEEDS REAL HARDWARE

**P1.16 A changed card is refused.** Ask SOL for the baseline card again. Before you answer, record and stop one more session of the same part (from the header). Then press **Set baseline** on the old card.

- _Expected:_ refused with the words "What this card shows has changed since it was shown. Nothing was applied; ask again." Nothing is written. (If the card's plan did not change, it applies; then record what you saw and mark ➖.)
- Tag: SIMULATED IN DEV

**P1.17 Guide mode.** Switch SOL to **Guide** in Settings. Open the **SOL** screen from the rail (not the bench sidebar) and ask: "Start a session on my Arduino on Live Bench."

- _Expected:_ it runs as usual: a start, or the restart card of P1.1. The setting changes how much SOL explains, not what it may do. Stop the session again if one started.
- Tag: SIMULATED IN DEV

**P1.17b A Guide turn from a plan card.** Still on the SOL screen, ask for something that makes SOL show a plan card that includes starting a session on the Arduino. When the plan card appears, press `Show me how instead`.

- _Expected:_ SOL describes the steps and starts nothing; nothing restarts. If SOL tried the tool, its step in the thread shows a cross, the tool's name, and the line `bench.start_session → unauthorized` (the tool named); then SOL explains in its own words. No refusal sentence is shown (a known gap, section Z). Reads are not refused: in a Guide turn `bench.list_sessions` still answers. Switch back to **Expert**.
- Tag: SIMULATED IN DEV

**P1.18 A recording that resolved nothing.** Unplug the Arduino, plug it into a port where it prints nothing (or hold its reset button), start a session from the bench, then ask SOL to record it before any line arrives.

- _Expected:_ refused: nothing is recorded, and SOL says the session has nothing to record yet. No run appears in the sessions bar.
- Tag: NEEDS REAL HARDWARE

---

## Section P2. The bench screen

Needs nothing for P2.1 to P2.4; the Arduino from P2.5 on. Start with an empty bench: take off anything left from section P1 (picker, **Take off the bench**).

**P2.1 The empty bench.** Click **Live Bench** in the rail.

- _Expected:_ the header shows only `+ Add` on the right (no picker, no status chip, no Record). The whole grid is one dashed button with a plus, `Add to the bench` and the line `Hardware you have onboarded, a CAD node, a Simulation scene or a recording`. The sessions bar at the bottom reads `Sessions · 0 · Nothing recorded yet` (or `Sessions · N` and chips if P1 recorded sessions). There is no findings pane at the bottom and no second top bar.
- Tag: SIMULATED IN DEV

**P2.2 SOL beside the empty bench.** Open the SOL sidebar.

- _Expected:_ the sidebar's tag reads `LIVE BENCH · sees the bench`. On an empty bench its greeting reads `Nothing is on the bench yet. Press the plus to add hardware you have onboarded, a CAD node, a Simulation scene or a recording.` The field's placeholder reads `Ask SOL about anything on the bench`. The sidebar shows no running-processes strip.
- Tag: SIMULATED IN DEV

**P2.3 The add menu.** Press `+ Add` (or the big button).

- _Expected:_ a menu opens under `+ Add` over a dimmed bench. Title `Add to the bench`, a focused search field `Search parts, nodes and sessions`. Groups, in upper case: `HARDWARE CONNECTIONS NOT IN THE GRAPH` (the Arduino, with a green dot and **Add** when connected, or a hollow ring and words such as `· not connected` with no button), `FROM THE WORKSPACE`, `RECORDINGS` (past sessions with **Open**, at most 5, and the row `MCAP file or ROS bag` with the line `Open a recording from a file. A recording never creates a part.` and **Open**). `FROM THE WORKSPACE` holds the row `Simulation scenes and tests` with the line `They are added from the Simulation node.` and **Open**. The last row is `Onboard new hardware`. A group with no rows is not drawn: with nothing in the graph, there is no `HARDWARE IN THE WORKSPACE GRAPH` heading.
- Tag: SIMULATED IN DEV

**P2.4 Search and close.** Type part of the Arduino's name in the search field, then press **Escape**. Open the menu again and click outside it.

- _Expected:_ the search narrows the rows. Escape closes the menu and focus returns to `+ Add`. A click outside closes it too.
- Tag: SIMULATED IN DEV

**P2.5 Add the Arduino: the restart dialog.** Quit and restart the API (so the board counts as running and unopened), open the menu and press **Add** on the Arduino row.

- _Expected:_ a dialog `Restart the board to listen?`, body `Listening to <board> restarts it. Whatever it is running starts again from the beginning.`, buttons **Restart and listen** and **Not now**. Nothing restarts before you answer.
- Tag: NEEDS REAL HARDWARE

**P2.6 Not now on the dialog.** Press **Not now** (or Escape).

- _Expected:_ the item is taken off again; the bench is empty as before; the board did not restart.
- Tag: NEEDS REAL HARDWARE

**P2.7 Restart and listen.** Add it again and press **Restart and listen**.

- _Expected:_ the board restarts once. A window for the part enters with a short fade (no other window moves). The header shows the picker with the part's name, a status chip `Live · 1 part` with a pulsing green dot once data flows (`Connected · no data yet` before the first data), `+ Add` and `Record`. Under the window: a `Data check` window, a `Topology` window, and a small dashed `+ Add` tile in the next free slot. Under the grid, the line `No twin: this part is not linked to a CAD node in your workspace. Windows work without one.`
- Tag: NEEDS REAL HARDWARE

**P2.8 The part's window.** Read the part's window.

- _Expected:_ title `<name> · <model>` (or just the name), a kind word on the right chosen from its channels (a scalar board reads `sensor`; no category is stored). A plot of the newest seconds and a **signal dropdown** listing every channel the board sends. Footer like `50 Hz · 0 dropped · clock ok` (the rate is the link's own rate). A second channel of the same part is a choice in the dropdown, never a second window.
- Tag: NEEDS REAL HARDWARE

**P2.9 Choose another signal.** Pick another channel in the window's dropdown.

- _Expected:_ the plot shows that channel. No window is added. The dropdown's name for a screen reader is `Signal for <part>`.
- Tag: NEEDS REAL HARDWARE

**P2.10 The Data check window.** Read it.

- _Expected:_ title `Data check`, kind word `checks`. Chips such as `Rate steady` (or `Rate not checked`), `No drops`, `Units known`, and a dashed `No reference yet`. With no reference the sentence `There is no expected value to compare against. A datasheet or a first recorded session would give one.` Under `Cannot be checked yet`, each unmet need: in Expert the terse form (`<rule> · <missing input>`), in Guide a sentence.
- Tag: NEEDS REAL HARDWARE

**P2.11 The Topology window.** Read it.

- _Expected:_ title `Topology`, kind word `links`. A group `This computer`, the chain `This computer › <device> › <part>` and its health line, for example `serial · 50 Hz · 0 dropped · 2 ms delay`, then a clocks line (section P3).
- Tag: NEEDS REAL HARDWARE

**P2.12 SOL speaks first.** Watch the sidebar after the add (it opens by itself on the first add of an empty bench).

- _Expected:_ SOL says, in its own words, what is streaming and that there is nothing to compare against yet, and offers to record a baseline. The offer has no fixed button text: SOL asks through its own question card in the thread, whose title and buttons (one or two) are SOL's words (the design suggests "Record a baseline" and "Not now"; do not fail the row on other words). If SOL gave no second button and you decline, your answer is recorded as `Not now`. Nothing is recorded until you answer. Setting the baseline itself is then the card `Make this session the baseline` with the buttons `Set baseline` and `Not now` (P1.11).
- Tag: NEEDS REAL HARDWARE

**P2.13 The picker.** Click the picker in the header.

- _Expected:_ a list with one row per item on the bench: the part with its status ring and word (`Connected`), and `Take off the bench`. Choosing the row scrolls to its window and rings it. Arrow keys move in the list; Escape closes it.
- Tag: NEEDS REAL HARDWARE

**P2.14 Record from the header.** Press `Record`.

- _Expected:_ the button becomes `REC 00:00` and counts up (mono, red, pulsing dot). The sessions bar shows `Recording now · 00:0N` in red. The recording is named after what it records (the part's name), not after a date.
- Tag: NEEDS REAL HARDWARE

**P2.15 Record when nothing can be recorded.** Stop the recording (press `REC`), then take the part off (picker, **Take off the bench**) and add only a recording-less item, or try Record on an empty or ended bench. Hover the Record button.

- _Expected:_ when no own session streams a part on the bench, Record cannot be pressed, and hovering or focusing it shows `Record needs a part on the bench streaming from this computer.`
- Tag: NEEDS REAL HARDWARE

**P2.16 Take off while recording.** Add the Arduino again, press Record, then use the picker's **Take off the bench**.

- _Expected:_ a question first: `<name> is being recorded. Taking it off stops its connection.` and `The recording stops too.`, with **Take it off** and **Keep it**. **Keep it** keeps everything. **Take it off**: the recording stops (a new chip in the sessions bar), then the session; the window leaves; the serial port is free.
- Tag: NEEDS REAL HARDWARE

**P2.17 Taking the last part off frees the board.** With the Arduino on the bench and not recording, take it off. Open the Hardware page.

- _Expected:_ the part's connection stopped. The Hardware page shows the board as not connected (or last seen), because the last part leaving the bench stops the connection that carried it, also one the Hardware page opened.
- Tag: NEEDS REAL HARDWARE

**P2.18 The findings chip and list.** With a finding open on the part (from P1.14), click the header's findings chip.

- _Expected:_ the chip reads `1 finding` (red on a light red tint). A dialog `Findings` opens with the finding's card and its tag `F1` before it. The same `F1` shows in the part's window header and in its picker row. There is no findings pane at the bottom.
- Tag: NEEDS REAL HARDWARE

**P2.19 The tags tie together.** Hover `F1` in the window header. Then click it.

- _Expected:_ hovering lights every other `F1` (a thin red ring). A click closes the list if open, scrolls the window into view, rings it and moves focus to its header. A tag never changes once shown.
- Tag: NEEDS REAL HARDWARE

**P2.20 A finding SOL cites.** Ask SOL in the sidebar: "Which findings are open on the bench?" When its answer shows a finding chip, click the tag in that chip, then the token beside it.

- _Expected:_ the tag does the same jump as P2.19. The token opens the bench's `Findings` dialog with that finding expanded. While it is read the dialog may say `Opening the finding.`; a finding that cannot be read shows `This finding is unavailable.`
- Tag: SIMULATED IN DEV

**P2.21 The sessions bar.** Read the bar after P1 and P2.

- _Expected:_ `Sessions · N`, then at most 4 chips, newest first: today's read `<name> · <duration> · today` (for example `<part> · 1 min · today`); a running one `Recording now · 00:42` in red. `All sessions` on the right opens the full list with `Load more` when there are more pages, and the form `Import a Solus session file (.json)`.
- Tag: NEEDS REAL HARDWARE

**P2.22 Narrow widths.** With two or more windows on the bench and the sidebar open, make the app window narrower step by step.

- _Expected:_ under about 720 px of bench column the small windows widen to half the row; under about 560 px each window takes the full row. Nothing overlaps and the page never scrolls sideways. (The thresholds are on the bench column, not the app window.)
- Tag: SIMULATED IN DEV

**P2.23 Reduced motion.** Turn on the operating system's reduce-motion setting, add a part.

- _Expected:_ windows fade in without moving; the REC dot does not pulse in a moving way; scrolls are instant.
- Tag: SIMULATED IN DEV

**P2.24 No project open.** Go Home and close the project (or sign in to an account with no project), then open Live Bench.

- _Expected:_ one empty state: title `Live Bench watches connected hardware`, body `Open a project to see connected hardware telemetry.`, status `NO PROJECT OPEN`.
- Tag: SIMULATED IN DEV

**P2.25 The bench is kept per person and project.** With the Arduino on the bench, quit the desktop app completely and start it again, open the Rover project and Live Bench.

- _Expected:_ the same items are on the bench (the window model is kept on this computer per person and project). Windows restored this way do not animate in.
- Tag: NEEDS REAL HARDWARE

### The eight states of the design

The design draws eight states. Only state 1's SOL line is fixed copy (P2.2); in the others SOL's lines are examples. With one Arduino you can reach these:

| #   | State                    | How to reach it here                    | Check                                                                                                     |
| --- | ------------------------ | --------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| 1   | Empty                    | P2.1                                    | one add button, `Add to the bench`, the fixed greeting                                                    |
| 2   | Add menu open            | P2.3                                    | the menu over the dimmed bench                                                                            |
| 3   | One sensor               | P2.7                                    | header `<part>` and `Live · 1 part`; the part window, Data check, an add tile, the no-twin line; Topology |
| 4   | One actuator added       | needs a servo or an actuator part       | owed (Z.6)                                                                                                |
| 5   | An arm with its CAD node | needs an arm, its CAD node and a camera | owed (Z.6); the twin is section P8                                                                        |
| 6   | The whole robot          | needs a robot of many parts             | owed (Z.6)                                                                                                |
| 7   | Session stopped          | section P4                              | the session view                                                                                          |
| 8   | Replaying a recording    | section P6                              | `File · <name>`, This recording, Raw channels, the scrubber                                               |

**P2.26 SOL's offers are cards, not buttons under a message.** In states 3, 7 and 8, check what SOL offers.

- _Expected:_ every offer is a card or an `ask_user` question in the thread, never a pair of plain buttons under SOL's text. Cards stay in the thread on Live Bench.
- Tag: SIMULATED IN DEV

---

## Section P3. One time axis

Needs the Arduino with a sketch whose JSON lines carry a time that counts milliseconds since boot, and, for P3.5, a host-clocked source beside it (a USB camera's measures, or the fake camera of setup item 6).

A board that counts from boot sends times near zero, which would read as 1970. Solus estimates each such source's offset at the start of its session and places every sample on one session axis. The board's own time is kept in the recording.

**P3.1 The first second.** Add the Arduino to an empty bench (approve the restart if asked) and watch its window for the first two seconds.

- _Expected:_ the window reads `no data yet` for about half a second to two seconds while the offset settles, and Topology lists no row for it yet. Then the plot fills with live points. It never shows points at a far-away time.
- Tag: NEEDS REAL HARDWARE

**P3.2 Samples land at the current time.** Watch the plot for 10 s.

- _Expected:_ the newest point is always at the right edge (now), and the trace moves smoothly. Nothing is drawn in 1970.
- Tag: NEEDS REAL HARDWARE

**P3.3 The clock word.** Read the window's footer.

- _Expected:_ it ends with a clock word: `clock ok` once the offset is settled. (`estimating` shows only briefly after a reset; `as sent` for a source whose own clock is wall time; `clock unknown` for a link with no clock.)
- Tag: NEEDS REAL HARDWARE

**P3.4 Topology's clocks line.** Read the Topology window.

- _Expected:_ under the `This computer` group's rows, a line like `Clocks: aligned · 1 since boot · zero at 14:02:11 · ±0.4 ms`: `zero at` is the local time the board's clock read zero (about when it last restarted), never a date in 1970. The row's health line ends with a delay such as `2 ms delay` or `<1 ms delay`.
- Tag: NEEDS REAL HARDWARE

**P3.5 Beside a host-clocked source.** Add the camera part (or the fake camera) to the bench with the Arduino. Record 30 s, stop, and open the new chip (section P4).

- _Expected:_ live, both windows draw at the current time. In the session view the timeline shows both rows over the same axis from `00:00`, and a moment you mark on one (for example covering the camera and changing the board's input together) lines up on both rows within a fraction of a second.
- Tag: NEEDS REAL HARDWARE

**P3.6 A board reset mid-session.** While the Arduino streams, press its reset button once.

- _Expected:_ the window may read `estimating` for a moment, then goes on at the current time. Topology's clocks line adds `1 reset`. The plot does not jump to a far-away time.
- Tag: NEEDS REAL HARDWARE

**P3.7 A long session and the 32-bit wrap.** Not practical by hand (an Arduino's microsecond counter wraps after about 71 minutes). If you run a session longer than that with a sketch that sends microseconds, Topology's clocks line shows `1 wrap` and the plot stays continuous.

- Tag: SIMULATED IN DEV

---

## Section P4. Sessions: record, stop, what SOL writes

Needs the Arduino on the bench and the SOL sidebar open.

**P4.1 Record and stop.** Press `Record`, wait about 40 s, change the hand-changeable input once in the middle, then press `REC 00:40` to stop.

- _Expected:_ the bench stays live. A new chip appears first in the sessions bar, `<part> · 40 s · today`. SOL says in the sidebar, with no new model call needed, `Session saved. I wrote this from what the session had: 1 part.` followed by up to three "what happened" lines (the stopped notice; record its words). It shows no buttons; the session's chip is where you go next.
- Tag: NEEDS REAL HARDWARE

**P4.2 Open the session.** Click the new chip.

- _Expected:_ the grid's place shows the session view; the header shows `Session · <name>` and `Back to live` only (no picker, no `+ Add`, no Record). The session line reads `Session · today HH:MM · 40 s · 1 part` with **Replay** on the right.
- Tag: NEEDS REAL HARDWARE

**P4.3 What happened.** Read the left column.

- _Expected:_ `What happened` with `written by SOL` beside it when SOL's model wrote it, and a few short lines. While it is still being written it reads `SOL is writing this.`; if writing fails, `SOL could not write this.` with `Write it again`. Then `Findings · N` with `click one to jump`, or `No findings`.
- Tag: NEEDS REAL HARDWARE

**P4.4 The timeline.** Read the right side.

- _Expected:_ `Timeline` and `every part, in its own kind of data`. A label column and a track from `00:00` with a tick every minute (or fewer ticks for a short session), a red playhead with its time label. One session part means **one row and no group header**. Under it the hint `Click a finding to jump to its moment. Open a row to see more of that part.`
- Tag: NEEDS REAL HARDWARE

**P4.5 Only what applies.** Check what the left column does not show for this first session.

- _Expected:_ no comparison block (no `ONLY BECAUSE AN EARLIER SESSION EXISTS`), because there is no earlier session of exactly this part; no video row, because there is no camera; `What changed` and `What to try next` only when the write-up has them. No empty box stands where a block is missing.
- Tag: NEEDS REAL HARDWARE

**P4.6 Open a row.** Click the part's row.

- _Expected:_ the row opens and shows the part's signals underneath, drawn from the recording at full detail. Clicking again closes it.
- Tag: NEEDS REAL HARDWARE

**P4.7 A second session gets the comparison.** Press `Back to live`, record a second session of the same part (about 40 s), stop, and open its chip.

- _Expected:_ the left column now has the dashed block headed `ONLY BECAUSE AN EARLIER SESSION EXISTS` with SOL's comparison of the two sessions. If something differs between the sessions' recorded revisions, `What changed` appears with **Show what changed**. SOL's stopped notice adds `There is an earlier session, so I compared them.`
- Tag: NEEDS REAL HARDWARE

**P4.8 A finding jumps the playhead.** Record a session in which a finding opens (repeat P1.14 while recording), stop and open it.

- _Expected:_ `Findings · 1`: a button with `F1`, its exact time in red mono (for example `00:20.0`), a title and one sentence. The same `F1` is on the axis at that time and on the row label. Click the finding: the playhead moves to that time (a short slide, none under reduced motion), the part's row opens and scrolls into view. A finding that lasts to the end of the session reads `<time> onward`.
- Tag: NEEDS REAL HARDWARE

**P4.9 Tags in a session do not renumber the live bench.** Hover the `F1` in the session view, then go `Back to live`.

- _Expected:_ the session view's tags are its own; the live bench's tags are unchanged.
- Tag: SIMULATED IN DEV

**P4.10 Replay.** In the session view press **Replay**.

- _Expected:_ the part's window appears above the session line and plays the recording at 1x; the playhead moves; the button reads **Pause**. The window's footer reads `Driven by the recording`. No Topology and no Raw channels window opens in a replay. The live bench underneath is untouched (go `Back to live`: the live window still streams).
- Tag: NEEDS REAL HARDWARE

**P4.11 The downloads.** Under the left column press `Download recording (MCAP)` and `Download session file`.

- _Expected:_ each saves a file. `Download recording (MCAP)` shows only when the session kept a full-rate recording. A failure says `The file could not be downloaded.`
- Tag: NEEDS REAL HARDWARE

**P4.12 Write it again.** Press `Write it again` under What happened.

- _Expected:_ SOL writes the lines again (one model call) and they replace the stored ones for you, the recorder.
- Tag: SIMULATED IN DEV

**P4.13 The opened notice.** Open a past session from the sessions bar while the sidebar is open.

- _Expected:_ SOL may speak about the opened session in the sidebar (an `opened` notice), once per session.
- Tag: SIMULATED IN DEV

**P4.14 Ask SOL about the session.** In the session view, ask SOL: "What happened in this session?"

- _Expected:_ SOL reads the run (`bench.open_run`) and answers from it, naming times. It does not invent a comparison when there is none.
- Tag: SIMULATED IN DEV

**P4.15 The recording ends without your stop.** Record, then unplug the Arduino and wait 10 s.

- _Expected:_ the recording ends by itself. The header's message slot says `The recording stopped when its connections ended. What it captured was saved.` (or `The recording ended and was saved.`), and Record ignores a press for 1.5 s after that change. The new chip opens a session view of what was captured.
- Tag: NEEDS REAL HARDWARE

**P4.16 The All sessions list.** Press `All sessions`.

- _Expected:_ every recorded session of yours, newest first; `Load more` when there are more; each row opens the session view. A failed read says `Sessions could not be loaded.` with `Retry`.
- Tag: SIMULATED IN DEV

---

## Section P5. Camera and lidar on this computer

Needs a USB camera onboarded as a part (setup, "Onboarding the hardware first", step 3). There was no camera on the development desk: every row here was walked only with Chromium's fake camera playing a file. Opening a camera window is the consent to use the camera, and the window shows it is on.

**P5.1 The camera row in the add menu.** Open the add menu.

- _Expected:_ the camera part has its row. When this computer lists a camera, the row reads `a camera is on this computer` (or the P5C words, section P5C) with **Add**; with no camera at all, `no camera on this computer` and no button. Opening the menu opens no camera (its light stays off).
- Tag: NEEDS REAL HARDWARE

**P5.2 Add the camera.** Press **Add** on the camera row.

- _Expected:_ a Camera window (title `<name> · <model>`, kind word `camera`, two tracks wide). It reads `Opening the camera` briefly, then the live picture plays in a 150 px area with the track's label bottom-left. The camera's light turns on. If the window cannot tell which camera is the part's own, it asks: `Pick the camera on this computer`, a list of this computer's cameras and `Use this camera` (section P5C covers which).
- Tag: NEEDS REAL HARDWARE

**P5.3 Pick the camera.** If asked, pick the camera and press `Use this camera`.

- _Expected:_ the picture plays. Under it: `Picked by you: <label>. Two cameras of the same model can swap after you replug them.` and a bare `Change camera` button.
- Tag: NEEDS REAL HARDWARE

**P5.4 The footer and the measures.** Read the window.

- _Expected:_ the footer reads like `15 fps · 640 x 360 · 0.2 s behind` (frame rate, size, how far behind the newest frame is). Under the picture, a value row and a dropdown of the camera's measures (frame rate, brightness, scene change, frame signature). The first second sends no frame rate (not measured yet).
- Tag: NEEDS REAL HARDWARE

**P5.5 Data check for a camera.** Read the Data check window.

- _Expected:_ no rows about position, current, voltage or temperature. One quiet line: `Actuator checks don't apply to cameras.` Under `Cannot be checked yet`, the camera's missing limits (the lowest frame rate, the darkest and brightest picture).
- Tag: NEEDS REAL HARDWARE

**P5.6 Set limits.** Press `Set limits` in the camera window.

- _Expected:_ one number field for each missing limit: `Lowest frame rate (Hz)`, `Darkest picture (%)`, `Brightest picture (%)`, with **Save** and **Cancel**. Type `5` in `Lowest frame rate (Hz)` and `10` in `Darkest picture (%)`, press **Save**: `Saved. The checks use it now.` No card appears. The Data check list loses those rows.
- Tag: NEEDS REAL HARDWARE

**P5.7 A dark picture raises a finding.** Cover the camera's lens for 5 s.

- _Expected:_ a finding opens on the camera (a picture darker than its limit): the window gets the red border and an `F` tag, the chip counts it. Uncover the lens. The finding's headline reads `<camera part name> picture is dark: brightness <value> %, below its <limit> % limit`; with the limit of 10 typed in P5.6, for example `Desk camera picture is dark: brightness 0.78 %, below its 10.0 % limit`. (For reference: a picture brighter than `Brightest picture (%)` reads `<name> picture is too bright: brightness <v> %, above its <b> % limit`, and a frozen picture, P5.8, reads `<name> shows the same picture for <n> samples`.)
- Tag: NEEDS REAL HARDWARE

**P5.8 A frozen picture raises a finding.** Not easy with a real camera. If your camera app can freeze its output, or with the fake camera playing a still file, hold one identical picture for 5 s.

- _Expected:_ a frozen-picture finding opens with no limit set (it needs none). Its headline reads `<name> shows the same picture for <n> samples`.
- Tag: SIMULATED IN DEV

**P5.9 Another app holds the camera.** Take the camera off the bench. Open the camera in another app (a video call app), then add the camera to the bench again.

- _Expected:_ `Solus could not open the camera. Another app may be using it.` Close the other app, take the part off and add it again: the picture plays.
- Tag: NEEDS REAL HARDWARE

**P5.10 Unplug the camera.** While it plays, unplug the camera.

- _Expected:_ the window reads `The camera stopped. Check that it is still connected, then take it off the bench and add it again.` The footer reads `last data N s ago`. The window stays on the bench. A gap finding may open (the capture ended by itself). Plug it back, take it off and add it again: it plays.
- Tag: NEEDS REAL HARDWARE

**P5.11 Record with the camera.** With the camera playing (and the Arduino too, if you like), press `Record`, wait 30 s, stop, open the session's chip.

- _Expected:_ the session view's timeline has a camera row: a strip of small frames across the track. The left column's stopped notice from SOL begins `Session saved. I wrote this from what the session had: <parts>.`, where `<parts>` is `N part` or `N parts`, followed by `, M camera` or `, M cameras` only when M is more than 0. The camera part is counted among the parts **and** among the cameras: with the Arduino and the camera recorded expect `Session saved. I wrote this from what the session had: 2 parts, 1 camera.`; with the camera alone, `1 part, 1 camera`. If no video was recorded for the camera, the `, 1 camera` is missing. Press **Replay**: the camera window plays the recorded video on a canvas, labelled `recorded video`; no pick prompt and no `Change camera`. Seeking backwards restarts from the nearest key frame.
- Tag: NEEDS REAL HARDWARE

**P5.12 Take a recorded camera off.** Record again, and while it records take the camera off the bench.

- _Expected:_ a question first: `<name> is being recorded. Taking it off the bench stops its video in this recording.` with **Take it off** and **Keep it**. **Keep it** keeps the camera. **Take it off** stops only its video; the recording goes on for the rest.
- Tag: NEEDS REAL HARDWARE

**P5.13 Leave the page while recording.** With the camera on the bench and recording, click **Workspace** in the rail.

- _Expected:_ the camera keeps running (its light stays on). The rail's Live Bench item carries a small dot titled `1 camera on: its session is recording`. Stop the recording from SOL ("Stop recording"): within a few seconds the dot goes and the camera's light turns off. There is no stop control off the page.
- Tag: NEEDS REAL HARDWARE

**P5.14 Leave the page while not recording.** With the camera on the bench and nothing recording, go to Workspace.

- _Expected:_ the camera stops (the light turns off). No finding opens for it: you left on purpose. Return to Live Bench: the camera window opens the camera again and plays.
- Tag: NEEDS REAL HARDWARE

**P5.15 Encoder stopped while recording.** Not reproducible by hand. If it happens, the window reads `Video is not being recorded: the encoder stopped. The measures go on.` and the session view's line reads `Video stopped at <t>.`

- Tag: SIMULATED IN DEV

**P5.16 Too many cameras.** Only with more than 8 camera parts on one robot: add them all at once.

- _Expected:_ refused before anything opens: `Solus starts at most 8 cameras of one robot at a time. Pick fewer cameras.` Lone cameras (no robot) are limited by the 4 active sessions a project.
- Tag: NEEDS REAL HARDWARE

**P5.17 Two cameras make one window.** With two camera parts, add both.

- _Expected:_ one `Cameras · 2` window (kind word `cameras`, four tracks wide), two pictures side by side, each with its own label, pick and tags. Taking one off turns it back into one Camera window; neither capture stops or reopens.
- Tag: NEEDS REAL HARDWARE

**P5.18 Lidar on this computer.** There is no lidar driver on this computer. A lidar part's window, if one exists, reads `No scan yet. Scans arrive from recordings and robot topics.` Lidar is walked with a recording in section P6.

- Tag: SIMULATED IN DEV

---

## Section P5C. The camera tied to its own part

Needs a USB camera onboarded **with this build** (onboarding ties the part to the camera's serial number when that serial is unique among the cameras present, else to its USB port). A camera part from before this build behaves as in P5. The bench never shows a serial number; it shows the USB port only in these window lines, written like `3-2.1`.

Before any answer from this computer's camera list, the window reads `Looking for this part's camera` (no picture, no prompt).

| What this computer finds                            | The window reads                                                                                                                                                                                                                                                                          | Buttons                             |
| --------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------- |
| the camera with the part's serial number            | the picture plays with nobody choosing; under it `This part's camera, found by its serial number, in USB port <port>.`                                                                                                                                                                    | none (no `Change camera`)           |
| a camera in the part's USB port, not yet confirmed  | `This part is the camera in USB port <port>. <label> is in that port now. Use it if it is the same camera.`                                                                                                                                                                               | `Use this camera`                   |
| the same, after you confirmed it                    | the picture plays; `This part is the camera in USB port <port>. It has no serial number of its own, so keep it in that port.`                                                                                                                                                             | `Change camera`                     |
| no camera answers (serial-tied part)                | `This part's camera is not plugged into this computer.`                                                                                                                                                                                                                                   | `Look again`                        |
| no camera in the part's port (port-tied part)       | `This part is the camera in USB port <port>, and no camera is plugged in there. Plug it back into that port.`                                                                                                                                                                             | `Look again`                        |
| two identical cameras, port-tied part               | `More than one camera here has this camera's name, and Solus cannot tell which one is in USB port <port>. Pick the one in that port.`; after the pick `Picked by you: <label>. This part is the camera in USB port <port>; Solus cannot check which of the identical cameras you picked.` | the pick list; then `Change camera` |
| two cameras with the same serial                    | `More than one camera here has this part's serial number, so Solus cannot tell which one it is. Pick it; onboarding them again ties each to its USB port.`                                                                                                                                | the pick list                       |
| a tie Solus cannot read                             | `Solus cannot tell which camera on this computer is this part's. Pick it yourself.` above the pick prompt                                                                                                                                                                                 | the pick list                       |
| a computer that does not say ports (macOS, Windows) | `This computer does not say which USB port a camera is in. Pick the camera yourself.` above the pick prompt                                                                                                                                                                               | the pick list                       |

**P5C.1 Found by its serial.** Add a camera part whose camera has its own serial number.

- _Expected:_ the picture plays without a prompt, with the serial line of the table and no `Change camera`. A pick you stored earlier does not override it.
- Tag: NEEDS REAL HARDWARE

**P5C.2 Not plugged in.** Unplug that camera, take the part off and add it again.

- _Expected:_ `This part's camera is not plugged into this computer.` with `Look again`. Nothing opens, and no other camera can be picked for this part. Plug the camera in and press `Look again`: it plays.
- Tag: NEEDS REAL HARDWARE

**P5C.3 Found in its port.** Use a camera with no serial number of its own (many cheap cameras), onboarded in a known USB port. Add its part.

- _Expected:_ the port line with `Use this camera`; nothing opens before you press it. Press it: the picture plays with the "keep it in that port" line and `Change camera`.
- Tag: NEEDS REAL HARDWARE

**P5C.4 Moved to another port.** Unplug that camera and plug it into another USB port.

- _Expected:_ `This part is the camera in USB port <port>, and no camera is plugged in there. Plug it back into that port.` with `Look again`. Put it back and press `Look again`: it asks to confirm again.
- Tag: NEEDS REAL HARDWARE

**P5C.5 Two identical cameras.** With two cameras of the same model and no serials, onboard both (each ties to its port) and add one part.

- _Expected:_ the identical-cameras line and a pick list of those two cameras only, numbered (`<label> · 1`, `<label> · 2`). After the pick, the "Solus cannot check" line and `Change camera`. Add the second part: it never opens the camera the first part streams.
- Tag: NEEDS REAL HARDWARE

**P5C.6 The add menu by the part's own camera.** Open the add menu with each of the states above.

- _Expected:_ the camera row reads `its camera is plugged in` with **Add** (serial found), `a camera is in its USB port` with **Add** (port found), or `its camera is not plugged in` with no button. With a camera plugged in that no part you can see is tied to, a line above `Onboard new hardware`: `1 camera on this computer is not tied to a part you can see.` (or `2 cameras …`). The menu shows no serial and no port, and opens no camera.
- Tag: NEEDS REAL HARDWARE

**P5C.7 macOS or Windows.** On a Mac or a Windows computer, add a port-tied camera part.

- _Expected:_ `This computer does not say which USB port a camera is in. Pick the camera yourself.` above the pick prompt.
- Tag: NEEDS REAL HARDWARE

---

## Section P6. Recordings opened from a file

Needs the recording files of the setup and a development API. A recording is converted into an ordinary recorded session, judged once, then played in the session view with a scrubber. **A recording never creates a part**: each of its channels maps to a part that already exists, or stays raw.

**P6.1 The file row.** Open the add menu.

- _Expected:_ in `RECORDINGS`, the row `MCAP file or ROS bag`, the line `Open a recording from a file. A recording never creates a part.` and **Open**.
- Tag: SIMULATED IN DEV

**P6.2 Open an MCAP file.** Press **Open** and pick `bench_mcap_plain.mcap`.

- _Expected:_ the system file picker offers `.mcap` and `.db3` files. The menu closes on the pick. A pending chip appears first in the sessions bar, in blue: `bench_mcap_plain.mcap · uploading N%`, then `bench_mcap_plain.mcap · reading topics`, then `bench_mcap_plain.mcap · checking`, with **Cancel** while it uploads. When the job is done the chip becomes `bench_mcap_plain.mcap · recorded <when>` (a recording opened from a file reads `recorded`, with the date the recording itself ended) and the recording opens in the session view.
- Tag: SIMULATED IN DEV

**P6.3 What opens at once.** Before pressing anything, read the screen.

- _Expected:_ the header's status chip reads `File · bench_mcap_plain.mcap` (blue) with `Back to live`, and a findings chip when the recording has findings. Above the session line, before Replay is pressed: the window **This recording**, the window **Raw channels · N**, and the part windows of any channel mapped to a part (none the first time). Under them the scrubber.
- Tag: SIMULATED IN DEV

**P6.4 This recording.** Read the window `This recording` (kind word `run`).

- _Expected:_ lines, each only when it applies: `bench_mcap_plain.mcap · 12 s` (the length is rounded up to the whole second and never reads `0 s`), `8 topics · 0 mapped to parts`, `Recorded outside Solus (MCAP)`, `A recording never creates a part`, `Judged without a baseline`, and possibly `<n> checks need a limit on a part`. The count is of distinct **topics**: the eight topics of the setup section, with `/joint_states` counted once although it carries three joints. The second number is the number of topics with at least one channel mapped to a part.
- Tag: SIMULATED IN DEV

**P6.5 Raw channels.** Read the `Raw channels · N` window.

- _Expected:_ one row per channel with no part, in device order: the channel's id in mono (a joint reads `/joint_states/arm`, `/joint_states/wheel_left_joint`, …; the IMU, battery, `/cmd_vel`, the camera topics and `/scan`), its `<type> · <rate> Hz`, `No part`, and **View raw**. **View raw** scrolls the timeline to that channel's raw row. A camera or lidar channel's **View raw** is disabled with the title `No series to show`.
- Tag: SIMULATED IN DEV

**P6.6 No part was created.** Open the Hardware page and the Workspace.

- _Expected:_ no new part, robot or device appears anywhere. The parts list is exactly as before the import.
- Tag: SIMULATED IN DEV

**P6.7 The scrubber.** Read and use the scrubber under the windows.

- _Expected:_ a round play button, `Replay · 1x speed`, `red marks: findings in this recording`, a track with an `F` mark at each finding's first moment, and `00:00 / 00:12`. Press play: the playhead moves and every window follows. Pause, then click the track: the windows show their values at that moment (also while paused). With the track focused, the arrow keys step 1 s and Page Up / Page Down 10 s.
- Tag: SIMULATED IN DEV

**P6.8 The timeline of a recording.** Read the session view's timeline.

- _Expected:_ the raw channels as rows in a group `Not mapped to a part`, named by their channel ids. Findings, if any, as `F` marks on the axis. `Download session file` works; `Download recording (MCAP)` only when the converted run kept full-rate segments.
- Tag: SIMULATED IN DEV

**P6.9 SOL offers a mapping.** With the sidebar open when the recording opens, read what SOL says (the `opened` notice). If it says nothing, ask: "Which of these channels belong to my parts?"

- _Expected:_ SOL reads the recording (`bench.open_run`, its channel list) and may propose to map one channel to an existing part by parking a card. It never proposes to create a part. If it parks a card, that channel's row in Raw channels gets an amber outline, a light tint and a primary **Map**.
- Tag: SIMULATED IN DEV

**P6.10 The mapping card.** Ask SOL: "Map /joint_states/arm in this recording to <your Arduino part>." Press **Map** on that row in Raw channels.

- _Expected:_ **Map** only shows SOL's card in the sidebar; it sends nothing itself. The card: title `Map this channel to a part` (an offer), body `/joint_states/arm is read as <part> in this recording and in recordings you open later.`, under **more** `A recording never creates a part. This adds one name the part answers to. Nothing else on the part changes. This recording is judged again for it.` and one row: label `<part>`, before `no part`, after `ros2 · /joint_states/arm`. Primary **Map**, secondary **Leave raw**.
- Tag: SIMULATED IN DEV

**P6.11 Leave raw.** Press **Leave raw** on the card.

- _Expected:_ the card leaves; nothing is written; the row stays raw.
- Tag: SIMULATED IN DEV

**P6.12 Map.** Ask again and press **Map**.

- _Expected:_ the receipt reads `/joint_states/arm is read as <part>`. The recording is judged again for that part. Open the recording again (its chip): `/joint_states/arm` is no longer a raw row; the part's window opens at once and plays the channel under the scrubber; `This recording` reads `… · 1 mapped to parts`. Still no part was created (check the Hardware page).
- Tag: SIMULATED IN DEV

**P6.13 One channel a part.** Ask SOL to map a second channel of the same recording (for example `/joint_states/wheel_left_joint`) to the same part.

- _Expected:_ refused, no card: SOL is told `That part already has a channel in this recording. A part takes one channel a recording.`
- Tag: SIMULATED IN DEV

**P6.14 The mapping carries to the next recording.** Open `bench_sqlite.db3` (the same topics, as a ROS 2 bag).

- _Expected:_ the same chip sequence. `This recording` reads `Recorded outside Solus (ROS 2 bag)`. `/joint_states/arm` maps to your part on its own this time (the name the part answers to was kept), so its window opens at once.
- Tag: SIMULATED IN DEV

**P6.15 A camera topic plays in a camera window.** If you have a camera part, ask SOL to map `/camera/image_raw` (or `/camera/image/compressed`) to it, approve, and open the recording again. Play it.

- _Expected:_ the camera window plays the recorded pictures, labelled `recorded video · from /camera/image_raw`. The first 4 s move, the next 4 s are frozen, the last 4 s are dark. A frozen-picture finding marks the frozen stretch on the scrubber; with a darkest-picture limit set on the part (P5.6), the dark stretch is marked too. Those findings show only in this recording's view, never on the live bench (P6.18).
- Tag: SIMULATED IN DEV

**P6.16 Lidar from a recording.** Only if a lidar part exists: map `/scan` to it and replay.

- _Expected:_ the Lidar window draws the recorded scan as green dots, `closest object 1 m`, footer `10 Hz · 360 points`, and the timeline gets a lidar row.
- Tag: SIMULATED IN DEV

**P6.17 Compressed chunks, and nothing mapped.** Open `bench_mcap_zstd.mcap`. Then look back at P6.3, the first open before any mapping.

- _Expected:_ the compressed-chunk MCAP opens like the plain one (the arm channel maps to your part). A recording with no mapped topic (P6.3) showed the Raw channels window only, plus This recording, and no part window.
- Tag: SIMULATED IN DEV

**P6.18 Recording findings stay in the recording.** Go `Back to live`.

- _Expected:_ the live bench's findings chip, its list, its tags, the Workspace's badges and SOL's live answers hold none of the recording's findings. They show again when the recording's view is open.
- Tag: SIMULATED IN DEV

**P6.19 Refused before sending.** Use the file row to pick, one at a time: `empty.mcap` (0 bytes), `bench_sqlite_filezstd.db3.zstd`, and a file over 512 MiB if you have one.

- _Expected:_ nothing is uploaded. The header's message slot says, in turn, `This file is empty.`, `Solus opens an MCAP file (.mcap) or a ROS 2 bag file (.db3).`, and `This file is larger than 512 MiB, the most Solus opens.` (This last line is the desktop's own check before anything is sent. If the server itself refuses an upload body longer than it announced, the slot shows `The upload is longer than it said.` instead; not reachable by hand.)
- Tag: SIMULATED IN DEV

**P6.20 Refused by the server.** Pick `notabag.db3` (a text file with a `.db3` name). Then copy `bench_sqlite_filezstd.db3.zstd` to a name ending `.db3` and pick it.

- _Expected:_ each uploads, then the pending chip shows `This file is not an MCAP file or a ROS 2 bag.` (role alert) with **Retry**. No run is created.
- Tag: SIMULATED IN DEV

**P6.21 Cancel.** Start opening a recording and press **Cancel** while it reads `uploading N%` (use the largest file you have so the upload lasts long enough).

- _Expected:_ the upload stops and the chip leaves. A job that was already accepted (the chip past `uploading`) converts anyway and the chip forgets it.
- Tag: SIMULATED IN DEV

**P6.22 One at a time.** Start opening a large recording and, while its chip still reads `uploading` or `reading topics`, open a second one.

- _Expected:_ the second is refused. The first upload's chip goes on unchanged. The header's message slot shows, as an alert, `One recording is already being opened.` If the first import finishes and opens its run meanwhile, the line is still visible in the session view's header. It clears at your next act (`Back to live` included).
- Tag: SIMULATED IN DEV

**P6.23 The hourly byte budgets.** A person may open 1 GiB of recordings an hour, a team 2 GiB. Open the 512 MiB-scale files until you pass 1 GiB within one hour (only practical with large files of your own).

- _Expected:_ the upload over the budget is refused before it is read, with nothing spent. The header's message slot shows `You have opened your hour's share of recordings. Try again in an hour.` and the chip is removed (there is no **Retry**: pick the file again later). As User B, the same team can still open recordings until the team's 2 GiB is reached; past it the slot shows `This team has opened its hour's share of recordings. Try again in an hour.` When the server's queue of conversions is full, the slot shows `Solus is opening as many recordings as it can. Try again in a minute.`, also with the chip removed.
- Tag: SIMULATED IN DEV

**P6.24 The API restarts mid-job.** Start opening a recording, and while the chip reads `reading topics` or `checking`, stop and start the API.

- _Expected:_ the chip shows `Solus restarted while it read this file. Open it again.` with **Retry**. While the API is down the chip reads `Reconnecting · last update N s ago`.
- Tag: SIMULATED IN DEV

**P6.25 Not on a non-development API.** Start the API with `SOLUS_APP_ENV` set to a non-development value and try to open a recording.

- _Expected:_ refused. The header's message slot shows `Recordings open on your own computer's Solus.` and the chip is removed. Restore the setting.
- Tag: SIMULATED IN DEV

**P6.26 The project's 20 GiB.** Not practical by hand. When the project's recordings reach 20 GiB, the chip says `This project holds 20 GiB of recordings, its limit.` A recording cut at full rate shows, in This recording, `Only the first 512 MiB of this recording was kept at full rate`.

- Tag: SIMULATED IN DEV

---

## Section P7. How SOL watches

SOL watches in four layers: (1) the rules on the numbers, every second, unchanged; (2) cheap checks on every frame where the frames are (alive, frozen, dark, scene changed), with no model; (3) **looks**: SOL takes a few small stills with the numbers of the same moment and sends them to its vision model, on a finding of warning or worse, on a scene change, and every 5 s while a saved test's routine moves on hardware, through the tester's own live camera of the robot under test (none while its card waits, none for a test in sim: P9.18 and Z.20); (4) **`bench.watch`** on request: a short burst of looks that ends on its own. Live looks are only for the person whose app holds the camera.

Live rows need a USB camera on the bench (P5). Recorded rows need the recording files.

Bounds: one look every 5 s per camera session for scheduled looks; **40 looks a session** (a recording: 40 for each person who reads it); **120 looks a person an hour**; **600 looks a team an hour**; a watch lasts at most 60 s and makes at most 12 looks.

**P7.1 Ask SOL to look.** With the camera on the bench and live, point it at something you can name (a cup). Ask SOL: "What does the camera show?"

- _Expected:_ SOL uses `bench.look` (its working line reads "Looking at a camera"). It answers with what it sees, in its own words, and names the moment. No card. The camera window's chip `SOL is watching` may show for a moment (it follows the bench's 5 s read, so a short look may not show).
- Tag: NEEDS REAL HARDWARE

**P7.2 The chip's title.** Hover the camera window's chip while it shows, or after a look.

- _Expected:_ the title reads `SOL looked N of 40 times · M model calls`, and after a `·` the session's note when it has one (for example `SOL waits while it answers you`).
- Tag: NEEDS REAL HARDWARE

**P7.3 Watch.** Ask SOL: "Watch the camera for 30 seconds and tell me if anything moves." Move your hand in front of the camera during it.

- _Expected:_ SOL uses `bench.watch` and answers at once that the watch started (no model call to start). The chip reads `Watching · 0:29` and counts down. After it ends, ask "What did you see?": SOL reads the watch (`bench.watch` with its id) and lists what it saw. The watch ends by itself at 30 s, or after 12 looks.
- Tag: NEEDS REAL HARDWARE

**P7.4 A look on a finding.** With the camera's darkest-picture limit set (P5.6), cover the lens until the dark finding opens (a warning).

- _Expected:_ within a few seconds SOL takes a scheduled look at that camera (the chip may show `SOL is watching`). Nothing appears in the thread from the look alone. If the look sees something to check, it raises its own warning (next row).
- Tag: NEEDS REAL HARDWARE

**P7.5 A look's finding.** When a look raises a finding, open the findings list.

- _Expected:_ a warning with the headline `SOL's look found something to check`, with its tag like any finding. Its card has a strip labelled `SOL's look`, up to 3 stills, `What SOL saw` with SOL's words and, when it has one, `What to check`. The stills are pictures, not links. Record SOL's words.
- Tag: NEEDS REAL HARDWARE

**P7.6 A look on a change.** Without any finding open, change the scene sharply (move the camera to face another wall).

- _Expected:_ a scheduled look follows the scene change (the chip may show `SOL is watching`; its count in the chip's title goes up by one).
- Tag: NEEDS REAL HARDWARE

**P7.7 Looks stand back while SOL answers you.** While SOL is answering a long question of yours on the bench, cause a scene change.

- _Expected:_ no scheduled look runs during the answer; the chip's title note reads `SOL waits while it answers you`.
- Tag: NEEDS REAL HARDWARE

**P7.8 The session's cap.** Ask SOL to look many times (or run two full watches and more) until the session has used 40 looks.

- _Expected:_ the next look answers `This session has used its 40 looks.`, and the chip's title note reads `SOL has used this session's looks`. No look runs after that in this session.
- Tag: SIMULATED IN DEV

**P7.9 The stopped line.** Record a session during which SOL looked, stop it, open its chip.

- _Expected:_ under the session line, `SOL looked N times · M model calls` (or only `M model calls` when SOL did not look). Nothing shows when no model call was made.
- Tag: NEEDS REAL HARDWARE

**P7.10 Look at a recording.** Open `bench_mcap_plain.mcap` with `/camera/image_raw` mapped to a camera part (P6.15). Ask SOL: "Look at the camera at second 6 of this recording. Is the picture moving?"

- _Expected:_ SOL uses `bench.look` with the recording and a time. It should say the picture is frozen at that moment (seconds 4 to 8 are one picture). Ask again at second 10: it should say the picture is dark. Any member who can read the recording may do this.
- Tag: SIMULATED IN DEV

**P7.11 What an earlier look saw.** Ask SOL about a look's finding from P7.5: "What did your look see in F<n>?"

- _Expected:_ SOL reads the finding (`bench.look` by finding), with no new look and no model call for the look, and repeats what the look saw.
- Tag: NEEDS REAL HARDWARE

**P7.12 Video recorded from a live camera.** Ask SOL to look at a moment of a session you recorded with the camera (P5.11).

- _Expected:_ with the decode-only program set (setup item 3), SOL looks at the recorded video and answers. Without it, SOL says: `This recording's video is H.264, which Solus cannot read on the server yet. SOL can look at it live, or at stills kept with a finding.`
- Tag: NEEDS REAL HARDWARE

**P7.13 Guide mode.** Switch SOL to **Guide** in Settings. From the SOL screen, ask SOL to look at the recording (P7.10), then to watch a live camera.

- _Expected:_ both run as usual: the look answers, and the watch starts (a card if one is due). The setting changes how much SOL explains, not what it may do. Let the watch end on its own.
- Tag: NEEDS REAL HARDWARE

**P7.13b A Guide turn from a plan card.** Still on the SOL screen, ask for something that makes SOL show a plan card that includes watching the live camera. When the plan card appears, press `Show me how instead`.

- _Expected:_ SOL describes the steps and starts no watch. If SOL tried to start one, its step in the thread shows a cross, the tool's name and the line `bench.watch → unauthorized`; then SOL explains in its own words. No refusal sentence is shown (a known gap, section Z). Reading is not refused: a look at the recording, and `bench.watch` with only a `watch_id` (reading an existing watch), still answer. Switch back to **Expert**.
- Tag: SIMULATED IN DEV

**P7.14 A teammate cannot look at your live camera.** As User B, with your camera live in your session, ask SOL to look at it.

- _Expected:_ SOL says `Only the person whose app holds this camera can show it to SOL. Look at a recording of it instead.` No look is made.
- Tag: NEEDS REAL HARDWARE

**P7.15 No model calls on frames.** During P5 and P7, watch the chip's title count of model calls while the camera plays for a few minutes with no finding, no scene change and no request.

- _Expected:_ the count does not grow: frames are never sent to a model except in a look.
- Tag: NEEDS REAL HARDWARE

---

## Section P8. The twin, "Show on Live Bench", and sync per node

Needs the CAD setup of "For sections P8, P9 and S" (a synced CAD assembly). The rows that make a body live or move it also need a part linked to a CAD node and streaming: the real arm. (The simulated arm can stream and go live, but cannot move: no routine starts on it.)

The **Digital twin** is one window (three tracks wide, one per bench). It draws the CAD nodes you send to the bench, and on its own the CAD nodes that bench parts are linked to. It is drawn from the copy of the CAD that the Workspace already synced. **The bench makes no call to the CAD provider:** nothing on the bench fetches CAD. A body with no stored geometry is drawn as an outline box with its reason, never fetched.

### P8a The twin and "Show on Live Bench"

**P8.1 The CAD rows in the add menu.** With the synced assembly in the Workspace, open the bench's add menu.

- _Expected:_ the group `FROM THE WORKSPACE` lists one row per CAD node you may see, assemblies first: the node's name, the word `assembly` (or `part`), and `Add`. No body count is shown. The group also has the row `Simulation scenes and tests` (P9.1). The old rows `CAD nodes · coming in a later update` and `Scene model (URDF or MJCF)` are gone.
- Tag: SIMULATED IN DEV

**P8.2 Search the CAD rows.** Type part of the assembly's name in the search field `Search parts, nodes and sessions`.

- _Expected:_ the CAD rows narrow to names that contain what you typed. A name that matches nothing leaves no CAD rows.
- Tag: SIMULATED IN DEV

**P8.3 Add a CAD node from the menu.** Clear the search. Press `Add` on the assembly's row.

- _Expected:_ the menu closes. No session starts: no restart dialog, and the header's status chip does not change. A window `Digital twin · <assembly name>` appears. Its meta reads `workspace · synced <ago>` (or `workspace` when the sync time is not known); no version number is shown. Its footer reads `From your workspace · no CAD API calls from here`. Under it a legend shows only the states present (`design only` when no part is linked).
- Tag: SIMULATED IN DEV

**P8.4 The twin's picker row.** Open the picker in the header.

- _Expected:_ one row named after the CAD node (it may read `workspace` for a moment until the twin read names it), with `Take off the bench`. Choosing the row scrolls to the Digital twin window. Open the add menu again: the assembly's row now reads `On the bench` with no button.
- Tag: SIMULATED IN DEV

**P8.5 Design only.** Look at the bodies of the twin while no linked part is on the bench.

- _Expected:_ every body is grey, and under the drawing a line per body reads `<body name>: design only`. A body whose part is linked but not on the bench reads `<body name>: not on the bench`. The grid also shows the no-twin line `No twin: this part is not linked to a CAD node in your workspace. Windows work without one.` while some part on the bench has no CAD link (the Arduino, for example).
- Tag: SIMULATED IN DEV

**P8.6 "Show on Live Bench" from a CAD node.** Take the twin off the bench (P8.4's `Take off the bench`). Open the Workspace and select a CAD part or assembly node.

- _Expected:_ its panel reads `CAD · ASSEMBLY` (or `CAD · PART`), the node's name, and a line like `14 bodies · 5 joints` (`1 body`, `1 joint` for one). `Inside · N` lists its children; a child linked to a hardware part reads `joint · linked to hardware`. A section `LIVE BENCH` holds the button `Show on Live Bench` and the line `Shows this node as the twin. Parts with hardware on the bench go live and the rest stay grey. Nothing is loaded or uploaded.`
- Tag: SIMULATED IN DEV

**P8.7 Show it.** Press `Show on Live Bench`.

- _Expected:_ Live Bench opens. The Digital twin window draws the node. Nothing that was on the bench is removed (the Arduino's window stays). The node's linked hardware is **not** added: no new part row appears in the picker and no session starts.
- Tag: SIMULATED IN DEV

**P8.8 A second "Show" adds nothing; two nodes share one window.** Go back to the Workspace and press `Show on Live Bench` on the same node again. Then press it on a second CAD node.

- _Expected:_ the same node is not added twice. The second node joins the same window, whose title joins the names: `Digital twin · <first> and <second>` (three names read `a, b and c`). There is still one twin window.
- Tag: SIMULATED IN DEV

**P8.9 Take one root off.** In the picker, press `Take off the bench` on the second node's row.

- _Expected:_ only that node leaves the twin. The first node and every other window stay.
- Tag: SIMULATED IN DEV

**P8.10 Geometry being prepared.** Show an assembly whose geometry the bench has never drawn before (the first time for that assembly).

- _Expected:_ its bodies first appear as outline boxes (no spinner); once the server has started on a body it reads `Preparing geometry`. The bench asks for the missing geometry and then looks again by itself every 5 seconds, for at most two minutes: each box becomes a solid body as soon as its geometry is ready, with no action from you. A large assembly can take longer than two minutes: then the boxes stay, and the window looks again when what is on the bench changes (a root or a part added or taken off), when a joint zero is saved, or when Live Bench is opened again. If the team already has many geometries waiting, the window shows `Geometry is being prepared for your team; it will come.` while that lasts.
- Tag: SIMULATED IN DEV

**P8.11 No stored geometry.** Show a CAD node whose stored export is missing (a node synced before this build, or one whose export has expired).

- _Expected:_ the body is an outline box of its size with the line `No stored geometry for this revision. Sync this node in the Workspace.` Nothing is fetched to fill it.
- Tag: SIMULATED IN DEV

**P8.12 Over the size limits.** Only if you have such CAD: show an element whose stored export is over 8 MiB, one too detailed to draw, and an assembly of more than 128 parts.

- _Expected:_ outline boxes with, in turn, `Too large to draw here (over 8 MiB).`, `Too detailed to draw here.`, and `Past the 128 bodies or 50,000 triangles a twin draws, or the 128 parts one CAD element gives.` A body with no size in the synced copy is not drawn and is listed with `This body has no size in the synced copy.` A broken export reads `Its stored geometry could not be read.` A server that cannot make geometry reads `Geometry cannot be made on this server.` (not reachable by hand on a normal setup).
- Tag: SIMULATED IN DEV

**P8.13 A revoked CAD connection.** Note which bodies are drawn solid. Open **Home**. In the `CONNECTED ACCOUNTS` card, under the `Onshape` row, press `Revoke` on the linked account. A confirm titled `Revoke Onshape (<account>)?` says `Solus loses access to this Onshape account and disconnects Onshape in Rover project. The entities those projects already synced stay in their graphs.`; press `Revoke`. Go back to Live Bench and add the node again (take it off, then show it).

- _Expected:_ bodies that were already drawn still draw solid: their geometry outlives the revoked connection. A body that never had geometry reads `The CAD connection was revoked.` A linked part's link stays (no broken-link line). Connect Onshape again from the same card afterwards.
- Tag: SIMULATED IN DEV

**P8.14 A linked part goes live.** Put the part that is linked to a CAD body on the bench (the arm, or the simulated arm) and let it stream. Show its CAD node too, or rely on the twin drawing it on its own.

- _Expected:_ the body of the linked part turns the live colour and the legend shows `live`. The no-twin line does not count that part. When you add only the part (no `Show`), the twin still appears on its own for the CAD node the part is linked to.
- Tag: NEEDS REAL HARDWARE

**P8.15 A live body that stops.** Stop the linked part's data by asking SOL to stop its session (`bench.stop_session`). Do not unplug anything and do not take the part off.

- _Expected:_ the body keeps the live colour, dimmed, at its last pose, labelled `<body name>: last data <n> s ago`. It never turns grey.
- Tag: NEEDS REAL HARDWARE

**P8.16 The joint follows the position.** With the linked part live, let its position change only through a product card: ask SOL to move that joint a few degrees and approve the routine card (section S's setup). The simulated arm cannot do this (no routine starts on it; see setup).

- _Expected:_ the body's joint turns with the part's position channel, at the same moment as the part's own window. Labels on the bound body may read `zero not confirmed` (no joint zero saved), `no limits`, and `direction from the CAD's mate order` (the joint came from the CAD's mates). Do not move the arm by hand.
- Tag: NEEDS REAL HARDWARE

**P8.17 A body that binds nothing.** If a linked part has no position channel, or a position in percent or ticks, look at its body.

- _Expected:_ the body is drawn unmoved, with its reason: `no position signal`, `two position signals`, `joint frame not in the synced CAD`, `two joints move this body`, `two parts drive this joint`, `linked to two CAD nodes`, or, for a position in percent, `position in %: not an angle or a length`.
- Tag: NEEDS REAL HARDWARE

**P8.18 No ghost without a commanded position.** While a routine moves the linked joint (P8.16), look for a translucent copy of the moving part with a dashed outline.

- _Expected:_ **no ghost** and no `expected pose` legend row. The ghost is drawn only for a live, bound part whose own telemetry sends a commanded-position channel beside its position (for example `elbow.position` and `elbow.commanded_position`). A routine does not send one: it writes goals to the servos, not a telemetry channel. Seeing the ghost itself needs a part whose firmware or ROS topic publishes that channel (section Z, Z.22). A ghost drawn during a routine with no such channel is a **fail**.
- Tag: NEEDS REAL HARDWARE

**P8.19 A finding on a linked part.** When a finding is open on the linked part (any finding of P1 to P7, or a routine refusal's warning), look at the twin.

- _Expected:_ the body is red (`finding` in the legend) and carries an `F` tag at its joint, the same tag as in the header's findings list. Hovering the tag lights its other places; clicking it jumps as any tag does. A finding on the robot with no part subject outlines the twin's root, not a body.
- Tag: NEEDS REAL HARDWARE

**P8.20 Focus chips.** Only with an assembly of two or more sub-assemblies on the twin.

- _Expected:_ chips above the drawing: `Whole robot` (for a robot root, else the root's name) and one per sub-assembly. A chip frames the camera on its group and dims the other bodies. The choice is kept per viewer. With one group there are no chips.
- Tag: SIMULATED IN DEV

**P8.21 The joint zero form.** On a bound body (P8.16), press `Joint zero`.

- _Expected:_ the form shows `The angle or length the joint reads when the part reports 0.`, a field labelled `Joint zero` with the unit `°` (a turning joint) or `mm` (a sliding joint), a box `Turns the other way (mounted reversed)`, and `Save zero`. No card is made at any point of this form.
- Tag: NEEDS REAL HARDWARE

**P8.22 A zero out of range.** Type `400` for a turning joint (or `20000` for a sliding one) and press `Save zero`.

- _Expected:_ nothing is sent. The form shows `zero out of range`.
- Tag: NEEDS REAL HARDWARE

**P8.23 Save a zero.** Type `10` and press `Save zero`.

- _Expected:_ the form closes and the twin is read again. The body's joint shifts by the zero and `zero not confirmed` is gone. Press `Joint zero` again: the field reads `10` and a `Clear` button is now shown. Press `Clear`: the zero is removed and `zero not confirmed` comes back. If the form says `The part's settings changed meanwhile. Save again.`, someone changed the part's settings meanwhile: save again. Any other failure reads `The zero could not be saved.`
- Tag: NEEDS REAL HARDWARE

**P8.24 A calibration kept in the repo.** Only if a linked part's calibration is kept in its repository: open its `Joint zero`.

- _Expected:_ the line `This part's calibration is kept in its repo.` and no `Save zero`.
- Tag: NEEDS REAL HARDWARE

**P8.25 A robot kept as Not connected.** Use a robot whose board is **not** plugged in. In the Workspace, open the robot's panel and press its `Show on Live Bench`.

- _Expected:_ the robot stays on the bench. Its picker row reads `Not connected` with a `Connect` button. The header chip reads `Not connected`. Its windows are greyed. Its twin bodies read design only. Nothing is said in the message slot.
- Tag: NEEDS REAL HARDWARE

**P8.26 Connect.** Plug the robot's board in. Press `Connect` on its picker row once.

- _Expected:_ the bench posts one start (no retry loop). A running board brings the restart dialog `Restart the board to listen?`: press `Not now`. The robot stays on the bench, `Not connected`, with `Connect` (a "Show" add is kept; a menu add would be taken off). Press `Connect` again and `Restart and listen`: the windows fill and the button goes.
- Tag: NEEDS REAL HARDWARE

**P8.27 The menu never offers a robot that is not connected.** With the board unplugged, open the add menu.

- _Expected:_ the robot's row reads its status words with no `Add` (for example `<robot> · not connected`). Only "Show on Live Bench" keeps a robot that cannot connect.
- Tag: NEEDS REAL HARDWARE

**P8.28 The twin in a recorded session.** With the twin and the live linked part on the bench, press `Record`, wait 10 s, stop. Then change the CAD in the CAD tool (rename or move one body) and sync the CAD source in the Workspace. Open the recorded session's chip.

- _Expected:_ the session view's twin draws the CAD as it was when you recorded (the old name or place), with the footer `Driven by the recording`. Its bodies follow the recording's data under the playhead. Go `Back to live`: the live twin draws the new CAD.
- Tag: NEEDS REAL HARDWARE

**P8.29 A run recorded with the bench closed.** Leave Live Bench. From the SOL screen, ask SOL to record your session for 10 s and stop. Open that session on Live Bench.

- _Expected:_ its twin draws today's CAD and reads `Geometry is today's; this run has no pinned geometry.`
- Tag: NEEDS REAL HARDWARE

**P8.30 A broken link.** Delete the linked body in the CAD tool and sync the source again. Open Live Bench with that part on it.

- _Expected:_ the line `Link broken after sync: <name> is no longer in the CAD`, with the name it had when last synced. No finding is raised.
- Tag: NEEDS REAL HARDWARE

**P8.31 A teammate's view.** As User A, keep a linked part out of the graph (only its onboarder sees it). As User B, show the same CAD node on User B's own bench.

- _Expected:_ the body linked to the hidden part reads `design only`, never the part's name, and is never live. User B sees no row, label or count that names the hidden part. A part in the graph is named and goes live for User B only when User B's bench carries it.
- Tag: NEEDS REAL HARDWARE

**P8.32 Another team.** As User C, open Team 2's Live Bench add menu.

- _Expected:_ no CAD row of Team 1 appears, in any search. Nothing of Team 1's twin can be shown.
- Tag: SIMULATED IN DEV

**P8.33 This computer cannot draw the twin.** Not reachable by hand in this build on a computer that has 3D: skip unless your computer cannot draw 3D. The line shows only when the window fails to start its 3D drawing (WebGL), and the app has no switch to turn 3D off (its main process reads no such flag). On a computer without 3D, open the twin.

- _Expected:_ the twin window keeps its title, footer and lines, and shows `3D is not available on this computer.`
- Tag: SIMULATED IN DEV

**P8.34 No CAD provider calls from the bench.** If your build's Workspace shows the Sync section with its cost box (section P8b), note its line `<used> of <allowance> used this year.` Then add, show, take off and re-show the twin ten times on Live Bench. Read the line again.

- _Expected:_ the count has not grown. The twin footer still reads `From your workspace · no CAD API calls from here`. If the box reads `Calls used are not counted on this server.`, or your build has no Sync section, record this row as OWED (section Z): the provider's own call count lives outside the app.
- Tag: SIMULATED IN DEV

### P8b Sync per node

Every node that comes from a source (CAD, a code host, a local folder) has a **Sync section** in its Workspace panel: the CAD node panel (above `Inside`) or the generic rail. It reads the stored copy only and makes no call to the provider; it is read when the panel opens and again when the graph changes, never on a timer. **Nothing syncs until a person asks or the node's policy says so.** A node syncs as its **unit**: one CAD document, or the whole source for a source that has no smaller unit.

**Setup for P8b.** User A owns the CAD account connection (the Onshape account of "For sections P8, P9 and S") and has synced the Rover project's CAD. Also have a **free source** synced in the Workspace: a git repository or a local folder (no call cost). User B is a member of Team 1 and did **not** connect the CAD account. A viewer account on Team 1 is optional. Rows that need a **metered CAD account with real changes at the provider** (a real edit in the CAD tool, real calls counted) cannot be proven without one: development used recorded fixtures, so those rows are tagged SIMULATED IN DEV and are walked in the app against your real account. The provider's own call count lives outside the app (Z.18).

**P8b.1 The Sync section of a CAD document node.** As User A, open the Workspace, select a CAD node (a part or an assembly) and read the `SYNC` block above `Inside`.

- _Expected:_ a status line `Synced <ago>` (for example `Synced 3 days ago`) with a dot, or `Checked <ago>` when the last sync found nothing new; a CAD source shows no version. The buttons `Sync this node` and `Review changes`. The policy group `When the source changes` and under it `Applies to all of <document name>`. A cost box (P8b.3). A `Used by` block (P8b.4). Nothing is fetched by opening the panel.
- Tag: SIMULATED IN DEV

**P8b.2 The unit of a source that syncs as a whole.** Select a node of the free source (a file or module from the git repository, or the local folder).

- _Expected:_ the line `This source syncs as a whole.`, the button `Sync the whole source` in place of `Sync this node`, and `Applies to the whole source`. A git source adds ` · <short commit>` after `Synced <ago>`. No cost box.
- Tag: SIMULATED IN DEV

**P8b.3 The cost box and the calls used (metered source only).** On the CAD node, read the box under the policy.

- _Expected:_ `Syncing this node takes up to <N> <provider> API calls (fewer when parts are unchanged).`, then `<used> of <allowance> used this year.`, then `Change notices are free.` or `Checking for changes costs up to 1 call per document per sweep.` On a server with no counter the used line is replaced by `Calls used are not counted on this server.` When the shared allowance is low the box adds `The shared allowance is running low.`; when it is gone, `The shared allowance is used up; syncing waits.` Record the figures you saw. The free source of P8b.2 has **no box**.
- Tag: SIMULATED IN DEV

**P8b.4 Used by.** Read the block under the cost box on a CAD node whose body is linked to a hardware part and drawn in the twin.

- _Expected:_ chips `Live Bench twin` (when the node has twin geometry) and one chip per part linked to this node that you may see; a broken link is still listed. Under them `A sync shows what would change for these first.` A part User A kept out of the graph is not listed for User B.
- Tag: SIMULATED IN DEV

**P8b.5 A change notice with the default policy.** Leave the CAD policy at its default (`Tell me, and wait`, marked `default`). In the CAD tool, change one document that the Workspace tracks (rename a body, move a mate). Wait for the notice (a webhook, or the sweep). Read the node's panel, the canvas and the bench.

- _Expected:_ a chip `Source changed · <n> parts` (`Source changed` when no part uses it), then `noticed <ago> · <webhook, push, sweep>` (a change your own computer reports reads `your computer reported a change` and adds ` · not verified`). The node's card on the canvas carries the badge `source changed`, which outranks the `brain` and `live` badges. On Live Bench the Digital twin window shows the badge `Source changed · sync in Workspace` with a warm outline. **Nothing syncs:** `Synced <ago>` does not change, the twin keeps drawing the old copy, and your call count (P8b.3) does not grow.
- Tag: SIMULATED IN DEV

**P8b.6 The badge only tells.** Open the twin window's badge and try to act on it.

- _Expected:_ the bench has no sync button and starts no sync. The badge goes only once the node's unit has synced (P8b.8, P8b.12). A unit whose policy is `Do nothing` gives no canvas badge and no twin badge; the node's panel still shows the `Source changed` chip and its `noticed ... via` line.
- Tag: SIMULATED IN DEV

**P8b.7 The three policies.** On the CAD node choose each policy in turn and re-read the panel.

- _Expected:_ the radio offers `Tell me, and wait`, `Sync this node automatically` and `Do nothing`; `default` sits beside the default one only. The choice holds after you close and reopen the panel and applies to the whole document (`Applies to all of <document name>`), not to the other documents. With `Do nothing`, make a change at the source: no badge appears on the canvas or the twin, and the panel's chip still shows. With `Sync this node automatically`, make a change in one document: when the change arrives by webhook, after the quiet period that document alone syncs on its own (under the periodic sweep alone, an automatic document syncs by itself only when every marked document is automatic; beside one on `Tell me, and wait` it waits) (`Synced <ago>` moves, the chip and badges go, the count moves by the calls made) and a second document that also changed keeps its own chip while its policy is `Tell me, and wait`. A choice of `Sync this node automatically` is refused or disabled for a person who may not spend (P8b.15).
- Tag: SIMULATED IN DEV

**P8b.8 `Sync this node`.** With a chip showing, press `Sync this node` once.

- _Expected:_ one job is queued and its state shows beside the buttons; the button is disabled while it runs. Only this node's document syncs (another document's chip stays). When it ends: `Synced <ago>` is new, the chip and the canvas badge are gone, the twin's badge is gone, and `<used> of <allowance> used this year.` moved by the calls made, no more than `up to <N>`. Press it twice quickly: still one job. While a sync of the same source runs, a second press answers `A sync is already running for this source` (shown in red under the buttons).
- Tag: SIMULATED IN DEV

**P8b.9 A source with a used-up allowance.** Only if you can use up the allowance.

- _Expected:_ the box reads `The shared allowance is used up; syncing waits.`; `Sync this node` and `Review changes` answer `This source's call allowance is used up. Sync again when it resets.` and nothing is fetched.
- Tag: SIMULATED IN DEV

**P8b.10 `Review changes`.** With a chip showing, press `Review changes`.

- _Expected:_ a panel with `Fetching: up to <N> calls`, while the buttons wait. Then `What would change`: one row per Used-by part first, each with a word (`added`, `renamed`, `moved`, `shape changed`, `removed`, `unchanged`), the counts line `<c> added · <u> changed · <d> removed`, `<n> calls spent`, the buttons `Apply` and `Discard`, and `This review is kept for <min> more minutes.` (at most 15). Nothing is written yet: the node, the chip, the badge and the twin are unchanged. Rename a body in the CAD first to see `renamed`, move a mate to see `moved`, change a feature to see `shape changed`, delete a body to see `removed`.
- Tag: SIMULATED IN DEV

**P8b.11 Discard.** Press `Discard`.

- _Expected:_ the panel closes and nothing changes. The staged copy is not used; `Review changes` can start another review (the calls are spent again).
- Tag: SIMULATED IN DEV

**P8b.12 Apply.** Start a review again and press `Apply` once.

- _Expected:_ the changes land as one sync of the unit: `Synced <ago>` is new, the chip and badges go, unless the source changed again after the review started. **Apply spends no call:** the used count does not move beyond the `<n> calls spent` the review showed. The twin then draws the new copy (the renamed body under its new name, the moved mate) with no further action, and scenes bound to this document refresh. If a scene's stored export is gone it reads stale until the next sync.
- Tag: SIMULATED IN DEV

**P8b.13 A stale review.** Start a review. Before you press `Apply`, sync the same node with `Sync this node` from a second window of the same person (on the metered CAD source only the connection's owner may sync or review: P8b.15). Then press `Apply`.

- _Expected:_ the panel reads `The source changed since this review. Review again.`; nothing from the review lands and no call is made. Start a review again: it works. To try two people, use the free source of P8b.2, where both may review: if two people press `Apply` on one unit at once, only one lands.
- Tag: SIMULATED IN DEV

**P8b.14 Review failures and limits.**

- Press `Review changes`, and while it fetches press it again: the button is disabled, and a second review of another node by you answers `Your review of a node is still fetching. Wait for it to finish.` (one review at a time for each person).
- If more than two reviews run in the whole process: `Too many reviews are fetching right now. Try again in a minute.`
- A review that cannot finish (the result is over 16 MiB, or it runs over 20 minutes) reads `The review could not fetch this node.` and spends what it fetched.
- An Apply that fails without the source having moved: the panel stays open and reads `The changes could not be applied. Apply again.` with `Apply` enabled; pressing it applies the same review with no new fetch.
- Wait 15 minutes on a ready review: it expires and reads `This review has expired. Review the changes again.` when you press `Apply`.
- Restart the API while `Apply` runs: the review stays ready with its changes; press `Apply` again before it expires.
- Disconnect the source while a review is ready (Home, `Revoke` on the account), then open the node: the review is gone, its stored result is purged and `Apply` is refused.
- _Expected:_ the words above, the graph never half-written, and no review left open on a disconnected source.
- Tag: SIMULATED IN DEV

**P8b.15 Who may spend: a teammate on another person's account.** As User B (not the owner of the CAD account connection), open the same CAD node.

- _Expected:_ under the policy group the line `Uses <User A's name>'s <provider> account. Ask them to sync.`, `Sync this node automatically` disabled, and the cost box still shown. Press `Sync this node`, then `Review changes`, then use `Sync now` on the source (Home's `CONNECTED ACCOUNTS` card): each is refused with `This source uses another person's account. Ask them to sync it.` and nothing is queued. Ask SOL to sync the node (P8b.16): the same sentence. A policy User A set to automatic does not spend for User B. `Tell me, and wait` and `Do nothing` can be set by User B. A change notice still shows the chip and badge for User B.
- Tag: SIMULATED IN DEV

**P8b.16 SOL's card `Sync this node`.** As User A, ask SOL in the sidebar, on a CAD node, for a value that the synced copy does not hold (for example "What is the mass of <body>?" when the sync did not store it); with a scripted provider type "Sync the node <name>". SOL uses `workspace.sync_node`.

- _Expected:_ a card titled `Sync this node`. Body: `<node> syncs <document>: up to <N> <provider> calls (<used> of <allowance> used this year).` (for a free source: `<node> syncs <unit>; no API calls are counted.`). Under it the rows `Node`, `Syncs`, `Estimated calls`, then one row per Used-by part `<part>` with `synced <ago>` then `may change`. A line `Only this node's unit is fetched. What changes for the parts that use it is listed below.` Buttons `Sync` and `Not now`. Nothing is fetched before you press. `Not now` leaves everything as it was. `Sync` queues one unit sync and the receipt reads `<node> sync queued`; the count moves by the calls made. A node used by more than 24 parts parks no card and SOL says to sync it from the Sync section.
- Tag: SIMULATED IN DEV

**P8b.17 A card that changed.** Ask SOL for the card (P8b.16) and do not press. Sync the node from the panel, then press `Sync` on the old card.

- _Expected:_ the card is refused with `What this card shows has changed since it was shown. Nothing was applied; ask again.` and no sync is queued. A card left over a Guide-mode turn or on a source you no longer own reads the refusals of P8b.15.
- Tag: SIMULATED IN DEV

**P8b.18 An older connection.** Only if you have a CAD source linked by an old per-source grant (not from an account): as any member, including an admin, open its node.

- _Expected:_ `This source uses an older connection. Reconnect it from your account to sync it.` under the policy group; `Sync this node`, `Review changes`, `Sync now` and SOL's card all refuse with this sentence, and `Sync this node automatically` is disabled. Reconnect the source from your account: the line goes.
- Tag: SIMULATED IN DEV

**P8b.19 A free source syncs on its own.** On the free source of P8b.2 leave the policy alone and make a change (push a commit to the repository, or edit a file in the folder).

- _Expected:_ the radio shows `Sync this node automatically` selected with `default`. After the quiet period the source syncs by itself with no press and no card; `Synced <ago>` moves. A change your computer reports for a local folder reads `your computer reported a change`. Now choose `Tell me, and wait` and change the file again: the chip `Source changed` and the badge appear and nothing syncs until you press `Sync the whole source`.
- Tag: SIMULATED IN DEV

**P8b.20 A viewer and another team.** As a viewer (if you have one) open the node. As User C (Team 2) look for Team 1's node.

- _Expected:_ the viewer reads the section (status, chip, cost, Used by) but every write is refused with `Requires member role on this team` and the policy cannot be changed. User C has no way to open Team 1's node, its Sync section or its reviews: the answer is not found. Without a viewer account record the first part as OWED (needs a viewer).
- Tag: SIMULATED IN DEV

**P8b.21 The twin after a sync.** After P8b.8 or P8b.12 press `Show on Live Bench` on the node.

- _Expected:_ the twin draws the synced copy, its badge `Source changed · sync in Workspace` is gone, and the footer still reads `From your workspace · no CAD API calls from here`. The count (P8b.3) did not move because of the bench (P8.34).
- Tag: SIMULATED IN DEV

### Checklist (P8b)

- [ ] P8b.1 Sync section of a CAD node: `Synced <ago>`, `Sync this node`, `Review changes`, `Applies to all of <name>`, nothing fetched, SIMULATED IN DEV
- [ ] P8b.2 Whole-source unit: `This source syncs as a whole.`, `Sync the whole source`, `Applies to the whole source`, no cost box, SIMULATED IN DEV
- [ ] P8b.3 Cost box words and the calls used (metered only), SIMULATED IN DEV
- [ ] P8b.4 `Used by`: `Live Bench twin` and visible linked parts; hidden parts not listed, SIMULATED IN DEV
- [ ] P8b.5 Default policy: chip, `source changed` card badge, twin badge; nothing syncs, SIMULATED IN DEV
- [ ] P8b.6 The twin badge only tells; `Do nothing` gives no mark, SIMULATED IN DEV
- [ ] P8b.7 Three policies; automatic syncs only that document, SIMULATED IN DEV
- [ ] P8b.8 `Sync this node`: one job, the unit only, counter moves by the calls made, SIMULATED IN DEV
- [ ] P8b.9 Allowance used up: the refusal words, SIMULATED IN DEV
- [ ] P8b.10 `Review changes`: `Fetching: up to <N> calls`, the changes list, counts, `Apply`, `Discard`, 15 minutes, SIMULATED IN DEV
- [ ] P8b.11 `Discard` closes with no change, SIMULATED IN DEV
- [ ] P8b.12 `Apply` lands with no call; twin and scenes follow, SIMULATED IN DEV
- [ ] P8b.13 A stale review is refused and lands nothing, SIMULATED IN DEV
- [ ] P8b.14 Review in flight, queue full, too large, expiry, API restart, source disconnected, SIMULATED IN DEV
- [ ] P8b.15 A teammate on another person's account is refused on every path with the fixed sentence, SIMULATED IN DEV
- [ ] P8b.16 SOL's card `Sync this node`: rows, cost, `Sync`, `Not now`, receipt, SIMULATED IN DEV
- [ ] P8b.17 A card whose estimate changed is refused, SIMULATED IN DEV
- [ ] P8b.18 An older connection: the older-connection sentence on every path, SIMULATED IN DEV
- [ ] P8b.19 A free source syncs on its own; waits once set to `Tell me, and wait`, SIMULATED IN DEV
- [ ] P8b.20 A viewer reads but cannot write; Team 2 cannot reach the node, SIMULATED IN DEV
- [ ] P8b.21 The twin follows a sync; the badge goes; no CAD API calls from the bench, SIMULATED IN DEV

---

## Section P9. The Simulation node and tests, and a saved test on hardware

Needs the simulator setup of "For sections P8, P9 and S" for the sim rows, and the arm setup for the hardware rows. A **test** is a saved routine (a sweep of one joint, or waypoints of several) plus a pass rule: the findings it must **not** raise, on which parts, at or above which severity. It lives in the project's `.solus` under Tests. Only SOL saves a test, through a card. Any member renames, edits or deletes one, with no card.

**On hardware, `bench.run_test` moves nothing itself.** Its start answers the exact call of the routine tool. SOL makes that call. The **routine's own card** appears and a person approves it. Only then does the arm move. The routine files its own Run, and the judge reads that Run.

### P9a The Simulation node and its panel

**P9.1 The add menu's Simulation row.** Open the bench's add menu.

- _Expected:_ in `FROM THE WORKSPACE`, a row `Simulation scenes and tests` with the line `They are added from the Simulation node.` and `Open`. The search matches it. It lists no scene and no test.
- Tag: SIMULATED IN DEV

**P9.2 Open goes to the Simulation node.** Press `Open` on that row.

- _Expected:_ the menu closes, the Workspace opens, and the `Simulation` card at the graph's root level is selected, with its panel open.
- Tag: SIMULATED IN DEV

**P9.3 The panel.** Read the panel.

- _Expected:_ the header label `SIMULATION`, the title `Simulation` and the line `Scenes and tests for this project`. Sections in order: `SIMULATORS` with a chip `per user`; `SCENES IN YOUR SIM FOLDERS · N`; `SIMULATION MODELS · N`; `TESTS · N` (or `TESTS`); `RUN ON LIVE BENCH`. The panel has no Ask SOL footer.
- Tag: SIMULATED IN DEV

**P9.4 Simulators.** Read the Simulators rows.

- _Expected:_ one row per simulator: `<name> <version> · this computer` when installed (`<name> · this computer` with no version), `<name> · not installed on this computer` when not. Under the rows one line: `Connected once for you. There is nothing to set up per project.` With the companion closed: `Connect the Solus companion on this computer to see your simulators.`; when the companion is slow: `Your computer did not answer in time.`
- Tag: SIMULATED IN DEV

**P9.5 Scenes in your sim folders.** Read that section.

- _Expected:_ the line `Scenes are files in your sim folders. They follow those files.`, then one text row per file (its path in mono and its simulator's name), with no `Run` on a file. With at least one file: `SOL can open one of these when you press Run on Live Bench.` Past the shown rows `N more not shown`, and `N files Solus does not read` (`1 file`) for paths Solus dropped.
- Tag: SIMULATED IN DEV

**P9.6 Simulation models.** Read that section.

- _Expected:_ one row per simulation model you may see: its name in bold, `N parts · M joints`, and `Run`. With none: `No simulation model yet. A robot gets one when SOL makes it.`
- Tag: SIMULATED IN DEV

**P9.7 Run a simulation model.** Press `Run` on a model row.

- _Expected:_ Live Bench opens with SOL's sidebar. The thread shows `Solus told SOL which scene you picked.` SOL starts a world Solus owns (if none of yours runs), puts the model in it and starts a bench session. The bench takes that session into the windows of its parts. A second press while SOL is still answering is ignored.
- Tag: SIMULATED IN DEV

**P9.8 Run on Live Bench.** Back in the panel, read the last section and press `Run on Live Bench`.

- _Expected:_ the button (disabled, with the line `Nothing to run yet: no simulator is connected and there is no scene.`, when the read answered and no simulator is installed, no scene file is listed, there is no simulation model and no world runs), the line `SOL works inside the simulator. Solus has no simulator screen of its own.`, and, when a world Solus started for a teammate runs in this project, `A world Solus started is still running in this project.` The press sends `Run a scene on Live Bench.`; SOL lists your worlds and asks which.
- Tag: SIMULATED IN DEV

**P9.9 No test yet.** Read the Tests section in a project with no test.

- _Expected:_ `No test yet. Ask SOL to save one.` While `.solus` is still loading: `TESTS` with `Loading the tests…`. If the read failed: `The tests could not be read right now.` A test cannot be typed in by hand anywhere.
- Tag: SIMULATED IN DEV

### P9b Saving a test

**P9.10 SOL parks the save card.** On Live Bench, ask SOL in the sidebar: "Save a test named `elbow sweep` that sweeps <joint part> from -0.1 to 0.1 rad over 3 s, and must not raise any warning on <joint part>." (use a joint of the robot that has a simulation model).

- _Expected:_ SOL uses `bench.save_test`. Nothing is saved yet. A card appears, title `Save this test`, body `elbow sweep is saved to this project's .solus with <n parts> and <k rules it must not raise>.` Under **more**: `A test is a routine and a rule over findings. Running it opens a session in a world Solus started, and only the findings the bench's checks raise there decide it. Anyone in this project can read it in .solus, with the ids of its parts, and edit it there.` Primary `Save test`, secondary `Not now`.
- Tag: SIMULATED IN DEV

**P9.11 The card lists every row.** Read the card's rows.

- _Expected:_ every row is listed, never "and N more": `Test` (before `none`, after the name); one row per part (after `in the test`); `Routine` (after `sweep · 3 s`, or `joint trajectory · <d> s · <n> waypoints`); `Sweep` (after `<part> from <lower> to <upper> rad at <speed> rad/s`) or one `At <t> s` row per waypoint; one `Must not raise` row per clause (after `<rule ids> on <parts, or every part> at <severity> or worse`); and `Notes` when SOL added notes.
- Tag: SIMULATED IN DEV

**P9.12 Not now.** Press `Not now`.

- _Expected:_ the card leaves; nothing is saved; the Simulation panel still reads `No test yet. Ask SOL to save one.`
- Tag: SIMULATED IN DEV

**P9.13 Save test.** Ask again and press `Save test`.

- _Expected:_ the receipt `elbow sweep is saved`. In the Simulation panel, `TESTS · 1` shows one row: `elbow sweep` in bold; its parts by name; `N rules it must not raise` (`1 rule`); the status `never run`; the line `On hardware it runs in your own live session, after you approve its card.`; and two buttons `Run` and `Run on hardware`.
- Tag: SIMULATED IN DEV

**P9.14 Saving a name that exists replaces it.** Ask SOL to save `elbow sweep` again with a different range.

- _Expected:_ the card's `Test` row reads before `replaced (its last result is cleared)`, and the body adds `It replaces the test of that name; its last result is cleared.` Approve: the panel still has one row, its status back to `never run`.
- Tag: SIMULATED IN DEV

**P9.15 Save refusals.** Ask SOL to save a test whose parts belong to two robots, then one that names a part that does not exist.

- _Expected:_ no card; SOL is told, in turn, `A test's parts belong to one robot.` and `Part not found.`, and says so in its own words. An invalid argument reads `The test is not valid: <words>.` (for example `its routine`); a project at its cap reads `This project holds 500 tests, the most it keeps.` (not practical by hand).
- Tag: SIMULATED IN DEV

### P9c Running a test in sim

**P9.16 Run from the panel.** Press `Run` on the test's row.

- _Expected:_ Live Bench and the SOL sidebar open at once. The thread shows the request `Run the test <id> in sim.` (an id, not the name). SOL uses `bench.run_test`. If no world Solus started for you runs, SOL first starts one with its simulator tools (it is told so, not refused). Then a session opens on the simulated world, and a recording chip `Test · elbow sweep` appears in the sessions bar. SOL makes the routine call it was given (`<simulator>.run_routine`); in your own world that call has no card. The test's row reads `running in sim`, and its `Run` and `Run on hardware` are disabled.
- Tag: SIMULATED IN DEV

**P9.17 The verdict on the row.** Wait for SOL to finish (it calls `bench.run_test` again with step judge).

- _Expected:_ SOL reports the verdict in its own words. The row reads `passed <ago> · in sim`. The recording `Test · elbow sweep` has stopped (its chip is a finished chip). The session the test opened is closed when no other test or person uses it.
- Tag: SIMULATED IN DEV

**P9.18 Looks while a test runs.** With a camera that is a part of the test's robot streaming on the bench (P5) and its chip visible, press `Run` (P9.16) and watch that camera's chip for 15 s: `SOL is watching` and the chip title's look count. (Needs a real camera. Without one there is no chip, and this step only confirms that.)

- _Expected:_ **no** scheduled look, no `SOL is watching`, and the look count does not change: a test in sim runs in a simulated world, and the robot's real camera is not looked through for it. (A test on hardware is looked at, but only while its routine moves: about every 5 s through the tester's own camera of the robot under test, when that camera was already streaming on the bench at the test's start. That needs a real camera and a robot that can run a routine, and is walked in Z.20.)
- Tag: NEEDS REAL HARDWARE (a camera of the robot; the test itself runs in sim)

**P9.19 Run by asking SOL.** In the bench sidebar, ask: "Run the test elbow sweep in sim."

- _Expected:_ SOL finds the test and runs `bench.run_test` as in P9.16 to P9.17. The verdict lands on the same row.
- Tag: SIMULATED IN DEV

**P9.20 Already running.** Start a run, and while the row reads `running in sim`, press `Run` again, then ask SOL to run it again.

- _Expected:_ the button is disabled. SOL is told `This test is already running.` Nothing new starts.
- Tag: SIMULATED IN DEV

**P9.21 A failing test.** A test fails when the bench's checks raise, in the test's own session during its run, a finding of a rule its pass rule names, on one of its parts, at or above its severity. There is no fault you can switch on by hand: development made a test fail by feeding the part a current over its rating (`current_over_rating`), which a tester cannot do. So use what your simulator really raises. During P9.16 or P9.19, open the bench's findings list and note any warning raised on one of the test's parts and its rule (the finding's card names it). If one was raised, ask SOL to save a second test with the same routine whose pass rule names that rule on that part at `warning`, approve, and run it.

- _Expected:_ the row reads `failed <ago> · 1 finding · in sim` (`N findings`). On Live Bench the finding is in the findings list with its tag on that part's window. If no warning was raised during the first runs, mark this row ➖ blocked (Z.23). A warning that exists only in a simulator never stops a routine on the real arm, but while it is open it refuses the next routine on that robot: dismiss it first.
- Tag: SIMULATED IN DEV

**P9.22 Not judged.** Observe any test that ends without a verdict.

- _Expected:_ the row reads `not judged · <why>`, where `<why>` is one of `no part was checked`, `its rules could not be checked`, `another routine ran`, `the run did not finish`, `the test changed while it ran`. A test nobody judged reads `did not finish · in sim`. A test that judged nothing never reads `passed`.
- Tag: SIMULATED IN DEV

**P9.23 Saving while it runs.** While a test runs, ask SOL to save it again.

- _Expected:_ refused, no card: `This test is running; save it again when it ends.`
- Tag: SIMULATED IN DEV

**P9.24 A test that changed since it ran.** After a verdict is on the row, ask SOL to save the test again with a different range and approve.

- _Expected:_ the row's last verdict is cleared; it reads `never run`. (A change made while the test is running would read `not judged · the test changed while it ran`; it can only be made through the API's edit route, not by hand.)
- Tag: SIMULATED IN DEV

### P9d Edit, rename, delete, and two members

**P9.25 Rename.** In the Workspace, open `.solus` › Tests and right-click the test's node. Choose `Edit`, change the name in the editor (`Edit the note`) and save.

- _Expected:_ no card. The Simulation panel's row shows the new name. A name may repeat another test's name; both rows are listed. (Home's `.solus` card also lists the test under Tests with `Edit` and `Delete`.)
- Tag: SIMULATED IN DEV

**P9.26 Delete.** Right-click the second test's node under `.solus` › Tests and choose `Delete`.

- _Expected:_ no card, but it asks first, in the side panel: a `Delete note…` step that reads `Delete "<name>" from .solus? Its graph node and links go with it.` with `Delete note` and `Keep`. `Keep` deletes nothing. `Delete note` removes it, and the row leaves the Simulation panel. (On Home's `.solus` card, `Delete` turns into `Confirm delete?` for 4 s; a second press deletes.) A test deleted while it runs ends with SOL told `Test not found.` at its judge; its session and recording stay with whoever started them.
- Tag: SIMULATED IN DEV

**P9.27 A teammate reads and edits.** As User B, open the Simulation panel.

- _Expected:_ User B sees the same tests. A part User B cannot see reads `a part you cannot see` (never its name). User B may rename or delete a test with no card.
- Tag: SIMULATED IN DEV

**P9.28 A teammate cannot run a test with a hidden part.** As User B, press `Run` on a test with a part User B cannot see.

- _Expected:_ SOL is told `This test names a part you cannot see; it cannot run for you.` Nothing starts.
- Tag: SIMULATED IN DEV

**P9.29 A teammate runs in their own world.** As User A, leave a world Solus started for you running. As User B, run a test whose parts User B can see.

- _Expected:_ User B's panel shows `A world Solus started is still running in this project.` If User B has no world of their own, SOL is told `A world Solus started for a teammate is running in this project; a test runs in your own world.`, or starts User B's own world first. A test never runs in User A's world or session for User B.
- Tag: SIMULATED IN DEV

### P9e A saved test on hardware

Hardware routines need `SOLUS_HARDWARE_BUS_WRITES=1` (setup). The routine lasts at most 5 s. The robot and every part of the test must be **in the project graph**, because a test's result is shared with the team.

**On the simulated arm** (setup, read from the code): P9.30 and most refusals of P9.31 can be walked. Any test that gets past the earlier checks is refused `A part this test drives has no joint calibrated in degrees on the adapter of your session, so its radians cannot be sent there. Part ids: <ids>.`, because the simulated arm's range cannot be calibrated. So P9.31's every-joint, recorded and session-busy refusals, and P9.32 to P9.39, need the real arm.

**P9.30 Routines off.** With `SOLUS_HARDWARE_BUS_WRITES` unset (the default), press `Run on hardware` on a test's row.

- _Expected:_ the thread shows `Run the test <id> on hardware.` SOL is told `Hardware routines are off on this Solus, so this test can run in sim only.` and says so. Nothing moves. The row stays as it was.
- Tag: SIMULATED IN DEV

**P9.31 The start's refusals.** Set `SOLUS_HARDWARE_BUS_WRITES=1` and restart the API (setup). Then press `Run on hardware` in each situation below, one at a time, and read what SOL is told.

| Situation                                                        | SOL is told (exact)                                                                                                                                                                          |
| ---------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| No session of the robot is listening on Live Bench               | `A test runs on hardware only in your own live session of its robot on Live Bench. Connect the robot there (or start its session with bench.start_session), then call bench.run_test again.` |
| The robot is on the bench but one driven joint is not            | `Put every joint this routine moves on Live Bench first.`                                                                                                                                    |
| A driven joint is not calibrated in degrees with both range ends | `A part this test drives has no joint calibrated in degrees on the adapter of your session, so its radians cannot be sent there. Part ids: <ids>.`                                           |
| The session is being recorded (press Record first)               | `Your session of this robot is being recorded. Stop that recording first: a routine on hardware files its own run.`                                                                          |
| The test's routine lasts more than 5 s                           | `A routine on hardware lasts at most 5 seconds and this test's lasts longer. Save a shorter routine to run it on hardware.`                                                                  |
| The robot or one of its parts is not in the graph                | `This test's robot or one of its parts is not in the project graph yet, and a test's result is shared with the team. Add it to the graph first, then run the test on hardware.`              |
| The driven parts are not on one robot you can see                | `The parts this test drives do not belong to one robot you can see, so it cannot run on hardware.`                                                                                           |
| The test drives more than 8 joints                               | `A routine on hardware moves at most 8 joints and this test drives more.`                                                                                                                    |
| A trajectory whose waypoints name different joints               | `On hardware every waypoint must give the same joints, and this test's waypoints do not.`                                                                                                    |
| Another test already runs in that session                        | `Another test is running in this session. Wait for it to finish.`                                                                                                                            |
| A Guide turn (`Show me how instead` on a plan card)              | `This turn only explains: Solus does not move hardware here. Describe the routine and its steps instead.`                                                                                    |

- _Expected:_ each refusal is said by SOL in its own words carrying that meaning. No card appears. Nothing moves. The row does not read `running on hardware`. Stop any recording you started for the refusal before the next row.
- Tag: NEEDS REAL HARDWARE

**P9.32 The start answers the routine's call; the card appears.** With the robot's session live on the bench (every driven joint on it, not recorded), press `Run on hardware`.

- _Expected:_ SOL's working line reads `Starting the test on hardware`. SOL then makes the routine call (`hardware.run_routine`). The **routine's own card** appears: kicker `APPROVAL · THIS CHANGES THE HARDWARE`, title `Approve: sweep <joint>` (or `Approve: move <joint>` / `Approve: move <n> joints`), body `<robot>: <joints> · <n> s. This moves the arm.`. Under **more** one row per joint (start pose, then the range the routine may use, with `(requested … ; limited by …)` when it was clamped), `Duration`, `Speed`, `Torque limit` `50%` and `Stops`. Primary `Move the arm`, secondary `Cancel`. SOL may say the radians were sent as degrees from each joint's calibrated middle. The row reads `running on hardware`. **Nothing has moved yet.**
- Tag: NEEDS REAL HARDWARE

**P9.33 Cancel the card.** Press `Cancel`.

- _Expected:_ nothing moves. SOL judges at once; the row reads `not judged · the routine did not run while the test waited`. A new start works.
- Tag: NEEDS REAL HARDWARE

**P9.34 Approve: the arm moves.** Start again and press `Move the arm`.

- _Expected:_ the running row appears (kicker `YOUR STEP`, title `Moving <joint>`, body ending `Stop holds the arm where it is.`, status line `Moving: <x> s of <y> s`, `Done` disabled, `Stop`). Within about 1 s the bench header shows `Stop`. The arm moves through the routine and stops. A Solus turn says `The routine ended: done. The arm is holding its pose with torque on; turning torque off is a separate card.` The header `Stop` goes. A finished chip `Routine: sweep <joint>` is in the sessions bar. SOL calls the judge; the row reads `passed <ago> · on hardware` (or `failed <ago> · N findings · on hardware` when a counted finding was raised).
- Tag: NEEDS REAL HARDWARE

**P9.35 Stopped mid-routine.** Start again, approve, and press the header's `Stop` within the first 2 s.

- _Expected:_ the arm holds where it is (torque stays on). The turn reads `The routine ended: stopped. …`. The row reads `not judged · the routine stopped before it finished`. Section S walks every way to stop.
- Tag: NEEDS REAL HARDWARE

**P9.36 Limited by the robot's limits.** Save a test whose sweep reaches past a joint's config limit (a short sweep, within 20 % of the joint's range), run it on hardware, and read the card before approving.

- _Expected:_ the card's joint row shows `(requested <lower> to <upper> <unit>; limited by config)`. Approve: the routine runs inside the limit. The row reads `not judged · the robot's limits changed the routine`: a clamped routine never reads `passed`.
- Tag: NEEDS REAL HARDWARE

**P9.37 A routine the card refuses.** Leave a warning finding open on the robot, then run the test on hardware.

- _Expected:_ SOL's routine call is refused at once, with no card: `Clear the open warning on <robot> first: Solus does not move it while one is open.` The row reads `not judged · the routine did not run while the test waited`.
- Tag: NEEDS REAL HARDWARE

**P9.38 A card nobody decides.** Start a run on hardware and leave the card alone for the test's length plus 5 minutes.

- _Expected:_ the test ends `not judged · the routine did not run while the test waited` when SOL judges it, or `did not finish · on hardware` if nobody judges. Do not approve the old card afterwards: approving it would still move the arm, outside the test.
- Tag: NEEDS REAL HARDWARE

**P9.39 A teammate on hardware.** As User B, press `Run on hardware` on User A's test, for User A's robot.

- _Expected:_ User B has no live session of their own on that robot, so SOL is told the `A test runs on hardware only in your own live session of its robot on Live Bench. …` sentence. If User B gets as far as the routine call, it is refused with `Only the person who added it can change its motors.` Nothing moves.
- Tag: NEEDS REAL HARDWARE

---

## Section P10. Streaming from a robot computer

A robot's brain can be a **robot computer** (a Pi 5, a Jetson) that the person connected over SSH with onboarding's cards on the Hardware page. SOL's card `bench.install_streamer` sets Live Bench's streamer up on it. A bench session of that robot then streams numbers, camera video and lidar from the computer: over encrypted UDP by default, falling back to SSH when UDP does not arrive and returning to UDP when it does. Topology says which, and which video encoder runs. While a run records, the robot keeps its own full-rate recording; after Stop, Solus pulls it, merges it into the run, and the write-up waits for it. A servo bus behind the computer is a different thing and is walked in section P12 (P12.10 and P12.11); this section does not repeat it.

**What was and was not proven.** In development the streamer ran as a real subprocess against the laptop's half of the link, with a user-space proxy that drops datagrams; a packet-capture test showed that no frame and no value is readable on the wire; and real `ssh` ran against a private sshd on `127.0.0.1`. **No Pi, no Jetson, no real network between two machines and no camera were used** (there is no camera on the owner's desk). So: every flow that needs a real robot computer, a real camera or a real network is tagged NEEDS REAL HARDWARE. Flows a tester can walk on one machine are tagged SIMULATED IN DEV; they still owe the real thing (section Z).

**Setup for P10.**

- The Rover project, User A, and the desktop, as in "Required setup state".
- A **robot computer** connected by User A **themselves** from Hardware (the Trust and pin card), as an ordinary user (not root), with `python3` on it and the SSH user able to write `~/.solus/`.
  - **One-machine version (SIMULATED IN DEV):** an SSH server on this same computer, reached as `127.0.0.1`, with a key login for an ordinary user, connected from Hardware like any computer. Its video encoder is software (x264 through GStreamer or ffmpeg, or VP8). It has no hardware H.264 and no network between it and the laptop.
  - **Real version (NEEDS REAL HARDWARE):** a Pi 5 or a Jetson on the same network, reachable from this computer by SSH and by UDP.
- The robot computer is part of a robot that is in the project (a robot whose brain is that computer). For the video and lidar flows it also has a camera part or a lidar part, or a ROS 2 image or scan topic you have mapped to one. Without a camera, the camera rows are blocked and owed.
- The API runner is the **local** one (`make dev-api`), as for all of Live Bench. A hosted API refuses every flow here.
- A second account, **User B**, a teammate on Team 1, for P10.14.
- Rows that ask you to read the robot side (`~/.solus/recordings/`, `~/.solus/stream/`) need a shell on the computer.

### P10.1 Set up streaming: the card

As User A, ask SOL in the sidebar: "Set up Live Bench streaming on <the robot computer>." (with a scripted provider, type the call `bench.install_streamer` with that `host_id`). The call probes the computer before anything is approved. Read every row (they are behind **more**), then press `Set up`.

- _Expected:_ a card titled `Approve: let Live Bench stream from <computer>`, body `Puts the Live Bench streamer in ~/.solus/stream/ on <computer>. It runs only while a bench session from that computer is open, and while Solus copies a recorded run back afterwards.`, primary `Set up`. Rows: `Computer`, `File`, `Size`, `Runs as`, `Network`, `ROS`, `Video`, `Recordings`, `Limits`. `Network` reads `UDP, one port per session, encrypted (ChaCha20-Poly1305)`. `Video` names the one encoder that **passed its trial** on that computer: `hardware H.264`, `x264 (software)`, `VP8 (software)` or `none: numbers only`. An installed hardware encoder that failed its trial is not named. `Recordings` reads `~/.solus/recordings/, at most 512 MB a run and 2 GB in all, never below 1 GB free; removed only after Solus copies and checks them, or when you delete them`. Nothing is installed before the press. After `Set up`: receipt `Live Bench can stream from <computer>`, and the file `~/.solus/stream/<64 hex>.pyz` exists on the computer.
- Then ask for the same with the carrier "SSH only" (`carrier` `ssh_only`) and read `Network`: `SSH only`. A computer with no cipher library shows `SSH only: no cipher library on this computer`.
- _Not offered here:_ a free-text workspace. A ROS workspace must be one of the folders you approved on that computer; any other, or one whose path has a space or a shell character, is refused: `That folder cannot be used as a ROS workspace: its path has a space or a shell character.` Nothing is parked.
- Tag: SIMULATED IN DEV on the one-machine version (the encoder row is the software one); NEEDS REAL HARDWARE for the Pi or Jetson's own encoder row

### P10.2 A start that is refused

Walk each refusal for the robot of that computer, from the bench's session picker or by asking SOL to start its session. Each is refused **before** any stream opens, and the words are the server's.

- _Not set up:_ with no approved card (a fresh computer, or a card for an older streamer): `Live Bench streaming is not set up on this robot computer. Ask SOL to set it up.` Approve P10.1 and start again: it opens.
- _Not yours:_ as User B (who did not connect the computer): `Connect this robot computer yourself first`. In a robot of several brains the other brains still open and this computer reads unreachable in Topology.
- _Double start:_ press the start twice at once, or start the same robot from a second place while the first opens: `Live Bench is already starting a stream from this robot computer: wait for it.`
- _Too many starts:_ start and stop the robot's session seven times inside one minute: past the sixth, `Too many robot computer streams started this minute; wait a minute.` Wait a minute and it opens again.
- _Other words you may meet:_ a root login, `Solus does not act as root on a robot computer: connect as an ordinary user.`; a device behind the computer that is not serial or CAN, `Live Bench reads only serial and CAN devices behind a robot computer.`
- _Expected:_ no card, no restart, nothing flashed or moved. A failed start leaves no streamer running on the computer (check with `ps` on it).
- Tag: SIMULATED IN DEV

### P10.3 The robot's session over UDP, and its Topology line

Start the robot's session. Open the Topology window.

- _Expected:_ one row under the computer's label. Its health reads `<computer>: UDP <rate> Hz · <lost>% lost`, for example `Jetson Orin: UDP 200 Hz · 0.1% lost · 4 ms delay`. `· <n> late` and `· <n> refused` show only when not 0. The clocks line reads `aligned`. The robot's windows fill as for any robot. On the one-machine version, UDP runs over the loopback, so there is no loss: `0% lost` is expected.
- Hold a value on the robot (a topic you control) and check it appears on the bench within a second or two of being sent.
- Tag: SIMULATED IN DEV (one machine); NEEDS REAL HARDWARE (a real network, where rate and loss are real)

### P10.4 Live video and lidar from the robot

With a camera part (or an image topic mapped to one) and a lidar part (or a scan topic) on the robot computer, add their windows from the add menu, or from the whole robot.

- _Expected:_ the camera window draws live picture with no pick prompt and no `Change camera`. Its footer reads `<fps> fps · <width> x <height> · <encoder> on <computer>`, the encoder as Topology names it (`hardware H.264`, `x264 (software)`, `VP8 (software)`). Under the computer's Topology row a line reads `video: <encoder words>` with `· <n>% CPU on the robot` for each stream. A picture that loses a unit freezes for at most about a second and then goes on. The lidar window draws live scans (or the point cloud) with the line `closest object <n> m`. A computer with no encoder: the camera body reads `No video encoder on <computer>; numbers only`.
- Leave the window open for ten minutes: it keeps drawing. A token that expires reopens the window on a fresh one; it does not stay blank.
- Tag: NEEDS REAL HARDWARE (a real camera and lidar). The software-encoder path of a fake source (an image topic you publish from a file) is SIMULATED IN DEV and still owes a real camera.

### P10.5 UDP does not arrive: the SSH fallback, and the way back

Needs a way to stop UDP between the two machines without stopping SSH (a firewall rule on the robot computer or the laptop that drops UDP). Start the session with UDP blocked.

- _Expected:_ after about 3 seconds the carrier reads `SSH` and the line ends `· UDP did not arrive`. The bench keeps streaming over SSH. Lift the block: within about 15 seconds the carrier returns to `UDP`, and the suffix goes. Block UDP **while** it runs: the carrier falls to `SSH` after about 3 seconds with `· UDP stopped arriving`. At no point does a window go blank, and no number is repeated or reordered.
- A computer set to "SSH only" (P10.1) reads `SSH <rate> Hz · <lost>% lost · SSH only` from the start, and never tries UDP. A computer whose cipher library is missing reads `· SSH only: no cipher on this computer`.
- Tag: NEEDS REAL HARDWARE (a real network where UDP can be blocked). On one machine it is SIMULATED IN DEV only if you have the rights to drop loopback UDP; otherwise mark it blocked.

### P10.6 What ends a link, and its sentence

With the session running, end the streamer on the computer by hand (`kill` its process, or cut the network). Then start again and have the robot stop sending more than agreed only if you can.

- _Expected:_ the Topology row ends with one of these sentences and no other: `The link to the robot computer was lost.` (the network cut, or the streamer exited), `The robot computer's streamer stopped.` (the streamer ended on an error), `The robot computer sent more than agreed.`. Other sentences you may meet are `Live Bench streaming is not set up on this computer.`, `The decoder for this computer's topics could not be confined.` and `The Solus helper is not installed on the robot computer yet.`. The robot's windows stay, greyed; none disappears. Stopping the session yourself shows no sentence.
- Tag: SIMULATED IN DEV (one machine; the kill is yours)

### P10.7 Record and Stop: the robot keeps its own copy

Start the robot's session. Press **Record**, leave it 30 seconds, press **Stop** (as P4). Read the session view's line under the session line.

- _Expected:_ while it records, a shell on the computer shows `~/.solus/recordings/<run id>/` holding `meta.json` and segments `000000.mcap`, ... (only while recording). After Stop, a line reads `Pulling the robot's recording · <done> of <total> MB` with `Cancel`, and the size rises. When it ends, if the pull filled any time the live view missed: `Filled <n> gaps (<s> s)` (`Filled 1 gap (<s> s)` for one). On the robot the folder is gone once the copy was pulled and checked. SOL's write-up of the run is written **after** the pull ends (or after 10 minutes), not before.
- Run a second recording with the session's link cut for a few seconds in the middle: the pull afterwards fills that gap, and the line reads `Filled 1 gap (<s> s)`.
- Tag: SIMULATED IN DEV (one machine); NEEDS REAL HARDWARE (a real robot, a real recording size and link)

### P10.8 Cancel a pull, and Pull again

Record a run of a robot with enough data to take a few seconds to pull (a camera helps). Press `Cancel` while the line reads `Pulling the robot's recording`.

- _Expected:_ the line reads `The pull was cancelled; the recording stays on the robot.` and a `Pull` button shows. The robot's folder is still there. Press `Pull`: the pull goes on from the bytes already checked (the size does not restart from 0) and ends as in P10.7. `Pull` while another pull of yours runs is refused: `A recording is already being pulled. Try again when it ends.` `Cancel` when nothing pulls: `This run's recording is not being pulled.`
- Tag: SIMULATED IN DEV

### P10.9 Pulled after the write-up

Record a run, and cancel its pull (P10.8) before it ends. Wait for SOL's write-up to appear (it appears when the pull ends, any way, or after 10 minutes). Then press `Pull`.

- _Expected:_ when the pull finishes, no second write-up is made on its own. The line reads `Pulled after the write-up: regenerate it to include the robot's recording`, beside the write-up's own regenerate button. Pressing that button writes it again, now with the robot's data.
- Tag: SIMULATED IN DEV

### P10.10 Why a pull stopped

Each of these stops the pull or the robot's recording with one sentence. Walk those you can; the rest are owed (Z.31).

- The run reached the 512 MB cap, or the robot's recordings together reached 2 GB, or its disk is nearly full: `The robot stopped recording: this run reached its size cap.`, `The robot stopped recording: its recordings reached their total cap.`, `The robot stopped recording: its disk is nearly full.` The session itself goes on.
- The run's budget or the project's cap: `Stopped: this run's recording budget is used up; the rest stays on the robot.`, `Stopped: this project's recordings reached their cap.`
- The copy did not match: `Stopped: the pulled recording did not match the robot's copy.`; the robot unreachable: `Stopped: Solus could not reach the robot computer.` (cut the network during a pull and read it); not convertible: `Stopped: the robot's recording could not be converted.`
- _Expected:_ each reads as above with a `Pull` button (except where the computer is hidden from the reader, P10.14). Nothing is deleted on the robot by a stop: the copy stays.
- Tag: SIMULATED IN DEV for the unreachable and cancel rows; NEEDS REAL HARDWARE for the disk and size caps (they need the real disk to fill)

### P10.11 A recording a crash left: Pull, Keep, Delete

Record, then kill the API runner (or the desktop) during the recording or before the pull ends. Restart, sign in, and start a session of the same robot (so the link is live).

- _Expected:_ on the live bench, one line for each of your own leftover recordings: `A recording from <date> is still on <computer> (<mb> MB)` with `Pull` and `Delete`. Recordings that are not yours are not named: `<n> other recordings use <mb> MB on <computer>.` (`1 other recording uses <mb> MB on <computer>.`). Nothing was deleted on its own.
- `Pull` pulls it into its run as in P10.7. `Delete` asks first, inline: `Delete the recording from <date> on <computer> (<mb> MB)? It cannot be undone.` with `Delete` and `Keep`. `Keep` deletes nothing and closes the question. Only the second `Delete` deletes; the folder is gone on the computer and the line goes.
- A line shows no `Pull` or `Delete` while the server pulls that recording.
- Tag: SIMULATED IN DEV

### P10.12 After Delete, the run offers no Pull

After P10.11's `Delete`, open the run the recording belonged to.

- _Expected:_ the run's pull line reads `Deleted from the robot computer.` and offers neither `Pull` nor `Delete`. A Pull or Delete request on it (for example from the API) answers `No robot computer holds a recording of this run.`
- Tag: SIMULATED IN DEV

### P10.13 The rate limits

- Pulls: start more than 4 pulls in a minute (cancel and `Pull` again): `Too many robot recording requests. Try again shortly.` After a minute it works.
- `Cancel` and `Delete` together: more than 30 a minute gives the same words.
- The card's probe: ask SOL to propose the P10.1 card more than 4 times in a minute: `Solus looks at a robot computer for this card at most 4 times a minute; wait a minute and ask again.` and no card parks.
- Link starts: P10.2.
- _Expected:_ each limit answers its sentence, nothing is lost, and each works again after the minute.
- Tag: SIMULATED IN DEV

### P10.14 Who sees what

As User B, a teammate of Team 1, open User A's Rover project while User A's robot-computer session runs and while its recording is pulled.

- _Expected:_ User B sees no link row and no stream row of a computer hidden from them: no Topology row, no `video:` line, no encoder, no CPU, no computer name, in the live session or after it ended. User B cannot pull, cancel or delete a robot copy: no `Pull` or `Delete` shows for them, and a direct request answers not found. A run's pull line shows User B the same words with no button. User B sees no leftover line of User A's computer, and it is not counted for them as named.
- If User B records User A's session, that recording stays on this laptop (the robot does not record for B): the robot's folder and `Pull` exist only for the person who connected the computer.
- User B cannot set the computer up (P10.1) or start its stream (P10.2: `Connect this robot computer yourself first`).
- A user on Team 2 (User C) finds nothing: every route is not found.
- Tag: SIMULATED IN DEV

### P10.15 SOL looks at a robot's camera only for its connector

As User A, with a live camera window of the robot, ask SOL "What does the robot's camera see?". As User B, ask the same about User A's session.

- _Expected:_ for User A, SOL looks (`bench.look`) and the `SOL is watching` chip shows as in P7. For User B, SOL cannot look: it does not reach that camera. A session of a robot computer without cameras with stills ports is not a camera session: `SOL looks only at a live camera session.`
- Tag: NEEDS REAL HARDWARE (a real camera); the refusal for User B is SIMULATED IN DEV

### Cross-feature checks (P10)

- A camera on this computer (P5) and one on the robot computer on the same bench both draw; neither takes the other's window or its Topology row.
- Stopping the session (P4) ends the link: the computer's streamer exits (check with `ps` on it) and no `~/.solus/stream/run/<id>/` is left.
- A servo bus behind the computer is listened to over `SSH` at about 10 Hz and never writes by itself: see P12.10 and P12.11.
- A recording of a robot-computer run opened later (P6) plays like any recording, with the pulled data filled in.
- Ground rule 4 holds: Topology and the windows detect nothing; a red tint comes only from a finding.

### What this plan accepts (do not file these as new)

- While the robot records, the laptop keeps only the overview and the sample of the robot's channels; the full-rate copy is on the robot until the pull.
- A recording that was never pulled stays on the robot until a person pulls or deletes it. Nothing is deleted on its own.
- A link that is cut lets the robot's streamer end itself within about 15 seconds without a heartbeat.
- The carrier is not a switch in Topology: to change "SSH only", ask SOL to propose the card again.
- Names from a robot computer (its label, a topic, a folder) show as plain text, whatever they say.

### Checklist (P10)

- [ ] P10.1 The streamer card: its title, nine rows, `Video` names the encoder that passed, receipt, the SSH-only and workspace refusals, SIMULATED IN DEV
- [ ] P10.2 A start's refusals: not set up, not yours, double start, too many starts, nothing opens, SIMULATED IN DEV
- [ ] P10.3 The session over UDP: `<computer>: UDP <rate> Hz · <lost>% lost`, windows fill, SIMULATED IN DEV
- [ ] P10.3r The same on a real robot computer on a real network, NEEDS REAL HARDWARE
- [ ] P10.4 Live camera and lidar windows, footer, `video:` line with CPU, `No video encoder on <computer>; numbers only`, NEEDS REAL HARDWARE
- [ ] P10.5 UDP blocked: `· UDP did not arrive`, `· UDP stopped arriving`, the return to UDP, `SSH only` and no-cipher lines, NEEDS REAL HARDWARE
- [ ] P10.6 A link ends: one fixed sentence in Topology, windows stay greyed, SIMULATED IN DEV
- [ ] P10.7 Record and Stop: the pull line with progress, `Filled <n> gaps`, the write-up waits, SIMULATED IN DEV
- [ ] P10.7r The same pull of a real robot's recording over a real link, NEEDS REAL HARDWARE
- [ ] P10.8 Cancel keeps the copy, `Pull` resumes, `pull_in_flight` and not-pulling words, SIMULATED IN DEV
- [ ] P10.9 `Pulled after the write-up: regenerate it to include the robot's recording`, SIMULATED IN DEV
- [ ] P10.10 Each stop sentence: cancel and unreachable here, the caps and the disk on a real computer, NEEDS REAL HARDWARE
- [ ] P10.11 Leftovers after a crash: lines, others counted, `Pull`, `Delete` asks first, `Keep` deletes nothing, SIMULATED IN DEV
- [ ] P10.12 After Delete the run offers no Pull, SIMULATED IN DEV
- [ ] P10.13 The rate limits: pulls, cancel and delete, the card's probe, each sentence and the way back, SIMULATED IN DEV
- [ ] P10.14 A teammate sees no row of a hidden computer, cannot pull or delete, and records on the laptop only; Team 2 finds nothing, SIMULATED IN DEV
- [ ] P10.15 SOL looks at the robot's camera for its connector only, NEEDS REAL HARDWARE
- [ ] P10.X Cross-feature: stop ends the streamer and leaves no run folder; a servo bus is read only (P12), SIMULATED IN DEV

---

## Section P12. Writes, calibration and motion on a servo bus behind a robot computer

A servo bus (an STS3215-class arm on a USB adapter) can be plugged into a **robot computer** (a Pi 5 or a Jetson Orin Nano the person connected over SSH) instead of this computer. Solus code on this computer makes every check, write, read-back and the 10 Hz loop; the robot computer's relay agent only carries bytes. This section walks the four carded things that now work through it: a register write (an ID change, torque off), guided steps (set IDs, calibration) and the calibration save, and a routine (`hardware.run_routine`). It also walks listening to such a bus on the bench.

**Safety first.** Every flow marked NEEDS REAL HARDWARE moves or can move a real arm, or writes a real servo's memory. Nothing in this plan is run without a person beside the arm. Keep the servo power switch in reach for every step, and know where it is before you open any card. A torque-off card makes the arm limp: hold it. If anything looks wrong, cut the servo power first and read afterwards. Solus cannot turn torque off if the robot computer stops answering.

**What was and was not proven.** In development this was built and tested against an **emulated** servo bus behind the real relay agent code over a real SSH connection to **localhost**, with injected delay, stalls, cuts and clock errors. The relay in those tests was a test build that differs from the product build in its entry point and its device roots. **No servo, no robot computer and no arm were used.** Nothing here is shown to work on a Pi 5, a Jetson, or a real arm. Every flow that needs a robot computer or an arm is therefore NEEDS REAL HARDWARE, and so is every checklist row for it. Only flows that need neither are SIMULATED IN DEV. The simulated arm (setup) is local: it never appears behind a robot computer, so it reaches none of the routed refusals.

**Setup for P12.**

- Everything in "For sections P8, P9 and S": an arm, onboarded as a robot with its joints calibrated in degrees, in the workspace graph. For P12 the arm's adapter is plugged into the **robot computer**, not this computer.
- In the API runner's environment, set both `SOLUS_HARDWARE_BUS_WRITES=1` and `SOLUS_HARDWARE_REMOTE_BUS_WRITES=1`, then restart the API. Nothing sets them for you. The second is off by default and only matters behind a robot computer. Unset, the tools behind a computer refuse (P12.12).
- User A has connected the robot computer from Hardware (the Trust and pin card) **themselves**, and is the person who added the robot. The relay agent changed in this build: before you approve `hardware.install_agent` again, every robot computer answers `Install the agent first (hardware.install_agent)`.
- Every program that talks on the servo bus on the robot computer is stopped (a ROS 2 driver node, a LeRobot script, a vendor tool). Solus refuses a bus that is not quiet; a program that stays silent is invisible to it.
- The adapter is **not** also plugged into this computer.
- A second account (User B) for P12.12, and, for the listening and routine flows, Live Bench's streamer installed on the computer (P12.10).
- Routed writes cannot be walked on the simulated arm. P12.1 and P12.2 can.

### P12.1 An adapter that is nowhere (no hardware needed)

Run first, with `SOLUS_HARDWARE_BUS_WRITES=1` set and the remote switch unset, and again with it set. Ask SOL in the sidebar: "Turn torque off on motor 1 of the adapter `usb:NOT-HERE-1`." (with a scripted provider, type the call `hardware.bus_write` with that `device_ref`, id 1, field `torque_enable`, value 0).

- _Expected:_ no card. SOL is told `That adapter is not connected to this computer or to a robot computer you connected.` Nothing is written. The words are the same with the switch on or off, and the same for an adapter that only a robot you cannot see names.
- Tag: SIMULATED IN DEV

### P12.2 A card on this computer has no robot-computer rows (simulated arm)

With `SOLUS_DEV_SIMULATED_ARM=true` (setup) and the arm onboarded, ask SOL to turn torque off on motor 1 of `Simulated arm`. Read the card under **more**, then press `Cancel`.

- _Expected:_ `Approve: turn torque off on motor 1`, primary `Turn torque off`, secondary `Cancel`, rows `Device`, `Motor ID`, `Field`, `Value`. There is **no** row `Computer`, `Path`, `Delay`, `Be there` or `If the link drops`. `Cancel` writes nothing.
- Tag: SIMULATED IN DEV

### P12.3 Install the agent again (the relay changed)

As User A, ask SOL to list the devices on the robot computer (or to inspect the adapter there).

- _Expected:_ before the install, the answer is `Install the agent first (hardware.install_agent)` for every read of that computer. Ask SOL to install it: a card `Approve: install the Solus agent` names the computer. Approve it. The same read then answers.
- Tag: NEEDS REAL HARDWARE

### P12.4 Add the adapter to your robot

Ask SOL to add the adapter on the robot computer to your robot (`hardware.add_parts`, from the remote inspection). Read the card, press the primary.

- _Expected:_ the card names the computer (an `On:` row with its login and address). After you approve it, the adapter's config names that computer (its `via` is `ssh:` and the computer's key). The robot's Hardware row shows the adapter under the computer. Only the owner of that robot can do this.
- Tag: NEEDS REAL HARDWARE

### P12.5 A routed ID change, with the card read first

Plug **one** motor alone on the bus. Ask SOL to change its ID (for example motor 1 to 6). Read every row before you press anything, with the servo power switch in reach.

- _Expected:_ title `Approve: set motor ID 1 to 6`, primary `Set the ID`, secondary `Cancel`. After the tool's own rows (`Device`, `Motor ID`, `Field`, `Value`, `Unlock its memory`, `Lock it again`) come five more, in this order: `Computer` (your computer's `user@host`), `Path` (`This computer → SSH → <user@host> → <adapter>`), `Delay` (`slowest <b> ms of 8 tries (at most 100 ms)`), `Be there` (`Approve only beside the arm, with its power switch in reach.`) and `If the link drops` (`If it lands, it reaches <user@host> within 0.5 s of being sent; otherwise it is dropped there.`). Write down `<b>`. A `<b>` over 100 is refused at park (P12.12). Press `Set the ID`: receipt `Motor 1 is now ID 6`, and the motor answers at ID 6 afterwards.
- Edge cases: two motors on the bus: `Connect only the motor you want to change: 2 answer.`; the wrong ID: `The motor that answers is at ID 3, not 1.`; the new ID already used: refused before anything is written.
- Tag: NEEDS REAL HARDWARE

### P12.6 Torque off, through the computer

Hold the arm. Ask SOL to turn torque off on one motor. Read the card (same five rows, `Delay` re-measured), then approve.

- _Expected:_ title `Approve: turn torque off on motor 3` with its more text beginning `The arm goes limp and can fall: hold it.`, primary `Turn torque off`. Receipt `Torque is off on motor 3`; the joint moves freely by hand. Turning torque back on is not offered here: `Turning torque on moves the motor; that comes with motion, not here.`
- Tag: NEEDS REAL HARDWARE

### P12.7 Guided steps: set IDs, then calibrate and save

Ask SOL for guided steps that turn torque off and calibrate the arm (it calls `hardware.run_guided`). Read the card, approve it, and do each step card as it comes. Then ask SOL to save the calibration.

- _Expected:_ title `Approve: turn torque off and calibrate` (or `Approve: set 6 motor IDs` for an ID plan), with the five route rows after `Device`, `Motors` and the step rows. Each step card asks again before it writes and the status line disables its primary while a check fails. A write step re-measures the delay first: if the link is slow that step is refused with the R4 sentence of P12.12 and its card is parked again (it is not used up). Leave a step card idle for a minute or more: the bus is still held (a keepalive). The save card `Approve: save this calibration` (primary `Save`, secondary `Redo`) also shows the five route rows, with `Delay` as a write. Approve: receipt `<robot>: calibration saved`. A motor that fails is named and left unchanged, and a partial save has no receipt. Past 10 s a motor reads `The write did not confirm in time and may have landed. It was not retried. Its motor may have changed; its config was left unchanged.` and each later motor reads `Not written: an earlier motor did not confirm in time. Its motor and config were left unchanged.`
- Tag: NEEDS REAL HARDWARE

### P12.8 A routine through the computer: the card, the delay, Stop

First start the robot's Live Bench session so the bus shows at 10 Hz (P12.10) and wait a few seconds: a routine needs 64 bus exchanges measured. Then ask SOL for a one-joint jog of about 5 % of the joint's range (`hardware.run_routine`). Read the card before pressing anything.

- _Expected:_ title `Approve: jog <joint>`, primary `Move the arm`, secondary `Cancel`. After the routine's own rows (the joint, `Duration`, `Speed`, `Torque limit` `50%`, `Stops`) come the five route rows. `Delay` reads `typical <a> ms, slowest <b> ms a bus exchange (<k> measured)`; write the numbers down. `If the link drops` reads `The arm holds its last goal with torque on. If <user@host> stops answering, Solus cannot turn torque off: cut the servo power.` The delay is measured again at approval and is the one row allowed to differ. Press `Move the arm`: the running row appears with `Stop`; the arm moves and the Solus turn reads `The routine ended: done. The arm is holding its pose with torque on; turning torque off is a separate card.` Run it again and press `Stop` once during the second jog: the arm holds where it is, torque stays on, and the turn reads `The routine ended: stopped. …`. No goal is written after Stop; one already sent reaches the robot computer within 0.5 s of being sent or is dropped there.
- Edge cases: Cancel moves nothing. A joint that moved by hand while Solus prepared it: `<joint> moved while Solus prepared it, so Solus wrote nothing more to it. Nothing moved.` and its torque may still be on.
- Tag: NEEDS REAL HARDWARE

### P12.9 The link falls behind: `slow_link`, and a pulled cable

Only with a person beside the arm. Run a third jog and, during it, pull the Ethernet cable (or switch Wi-Fi off) on the robot computer.

- _Expected:_ the arm keeps its last goal with torque on; Solus cannot turn it off. **Cut the servo power by hand.** The routine ends with one of two kinds of words: `The routine ended: the link to the robot computer fell behind the 10 Hz moves.` (end reason `slow_link`: a move started more than 0.25 s late, or a goal came back more than 0.25 s late), or an `uncertain` end when a goal read-back failed. After a stall of over 0.5 s the turn adds `The link to the robot computer stalled, so no hold was written: the arm keeps its last goal with torque on. If the robot computer does not answer, cut the servo power.` Record which words you saw.
- Tag: NEEDS REAL HARDWARE

### P12.10 Listening to a servo bus on the bench

Approve `bench.install_streamer` for the robot computer (the card `Approve: let Live Bench stream from <computer>`, primary `Set up`); without it a session refuses `Live Bench streaming is not set up on this robot computer. Ask SOL to set it up.` Then start the robot's bench session with the servo bus quiet.

- _Expected:_ no card for listening. Topology shows the adapter's row under its computer with the carrier `SSH` and about 10 Hz (never more), and the arm's joints fill their windows. Solus sends only read and ping requests; Live Bench never writes to the bus by itself. The bus is judged quiet by 0.25 s of listening before anything is sent.
- Tag: NEEDS REAL HARDWARE

### P12.11 What ends a listening session, and why the bench says so

With the session of P12.10 open, on the robot computer start a program that talks on the same bus, read-only (for example a vendor tool that only reads positions; run nothing that writes). Then stop it, stop the bench session, and start the session again **while** it still runs.

- _Expected:_ the first time, the adapter's row in Topology ends with the line `Another program is talking on this bus on the robot computer: stop it there first.` Starting while it runs is refused with those same words, and the session does not open. Stop the program: the session starts again. A device whose driver tried to send ends with `Solus only listens to this device: its driver tried to send.` A tester cannot make the driver send: record that row as owed (Z.29).
- Tag: NEEDS REAL HARDWARE

### P12.12 Refusals before anything is written (robot computer, no arm moves)

Each of these is refused before any frame is sent. Walk those you can; each needs a connected robot computer, but not an arm moving. Read the words and write down what you saw.

- Switch off (unset `SOLUS_HARDWARE_REMOTE_BUS_WRITES`, restart), then ask for the P12.6 write on your own robot: `Writes through a robot computer are turned off on this computer. Nothing was written.` Set it again.
- The adapter is bound to a part that is not a robot, or to a robot with no recorded owner (one made before SOLUSDEV-326): `Add this adapter to your robot first: Solus writes through a robot computer only to an adapter on a robot you added. Nothing was written.`
- User B asks for a write or routine on User A's adapter or computer: `Only the person who added it can change its motors.` A computer User B did not connect: `Connect this robot computer yourself first`. The same words come for a hidden robot that holds the computer. A hidden robot that only binds the adapter reads `That adapter is not connected to this computer or to a robot computer you connected.`
- The adapter also plugged into this computer while your robot names it behind the computer: `This adapter is plugged into this computer, and your robot's config also names it behind a robot computer: unplug one, or if you moved it here, change the robot's config first. Nothing was written.`
- A link slower than 100 ms at the slowest of 8 pings (a weak Wi-Fi, if you have one): `The robot computer answers too slowly for a write right now (slowest <b> ms of 8 tries; at most 100 ms). Nothing was written.` For a routine: `The robot computer answers too slowly for a routine right now (slowest <b> ms of 8 tries; at most 100 ms). Nothing moved.` Too many joints for the measured link: `The robot computer answers too slowly to move <n> joints at 10 Hz (<e> ms a bus exchange; at most <m> ms for this routine): move fewer joints or use a wired link. Nothing moved.` Before 64 exchanges are measured: `Solus is still measuring the link to the robot computer: try again in a few seconds. Nothing moved.`
- Another program on the bus: `Another program is talking on this bus on the robot computer: stop it there first. Nothing was written.` (a routine: `… Nothing moved.`). The port held on the robot: `That device is in use by another program on the robot computer. Nothing was written.` The adapter unplugged between park and approval: `The adapter is no longer connected. Nothing was written.` The computer unreachable between park and approval: the relay's own sentence (for example `Solus could not reach the robot computer over SSH.`) plus `Nothing was written.` where the tool adds it.
- A routine on this computer's adapter after you saved a calibration through a robot computer: `<joint>'s calibration was saved through a robot computer: save it again with its adapter on this computer first. Nothing moved.`
- _Expected:_ the words above, no frame written, no motion. No sentence names the computer's login or address; only the card rows do.
- Tag: NEEDS REAL HARDWARE

### P12.13 A card parked before this change

If a `hardware.bus_write`, `hardware.run_guided`, calibration or routine card parked by an older build is still pending in an old conversation, press its primary. Otherwise record this row as owed (Z.30).

- _Expected:_ it is refused with the tool's changed words (`What this card showed has changed. Nothing was written.`, for a routine `What this card showed has changed. Nothing moved.`, for guided steps `This adapter is not the one the card showed. Nothing was written.`), because the card holds no route. Nothing is written. Ask again and the new card shows its route rows. The same happens for a card approved from a different computer or toward a changed address.
- Tag: SIMULATED IN DEV

### P12.14 Stop while the link is held up

During a routine's jog, with a person beside the arm, press `Stop` once while the link is slow (a loaded Wi-Fi, if you can make one; otherwise record this row as owed, Z.28).

- _Expected:_ no goal is written after the stop flag is set, and at most one tick's goal may already be in flight. If the runner is held up past the registry's 2 s wait, the Run is filed anyway and the routine's permit is revoked: no frame leaves this computer after that, no hold is written, and a frame already sent reaches the robot computer within 0.5 s of being sent or is dropped there. Torque is never turned off by Stop.
- Tag: NEEDS REAL HARDWARE

### Cross-feature checks (P12)

- While a routine moves the arm, a bus write, guided run or calibration save is refused: `A routine is moving this arm: press Stop first. Nothing was written.` A routine's card needs your own live session of the robot on the bench first.
- Stopping or closing the bench session while a routine moves stops the routine first (section S); behind a robot computer the arm holds where it is and no frame leaves after that.
- Another member cannot see your robot computer's login or address anywhere: only your own cards show them.
- The Data collection events for these tools carry a `routed` flag and no address; this is not visible in the app and is covered by tests only.

### What this plan accepts (do not file these as new)

- Solus cannot check where the person is: the `Be there` row is a request, not a lock.
- If the robot computer stops answering, Solus cannot turn torque off: cut the servo power. The servo's own protection may drop the arm minutes later.
- A blocked arm can spring about 0.22 of its span when freed after the link drops.
- Admission is an average: an admitted routine can still end `slow_link`.
- A program on the bus that stays silent is invisible; one that overlaps Solus's own frame shows only as a failed read.
- A joint moved by hand in the last half second of prepare snaps back that far.
- A compromised robot computer can falsify readings and read-backs that cross it. Solus never writes a goal outside the stored calibrated range.
- An adapter moved from the robot computer to this computer is refused (R17's words, P12.12) until its robot's config names it here.

### The owner's first real run

Written for the owner's Pi 5 or a Jetson Orin Nano with an SO-101-class arm on a USB adapter. Do each step in order, and stop at the first surprise. A person stays beside the arm for all of them.

1. Set `SOLUS_HARDWARE_BUS_WRITES=1` and `SOLUS_HARDWARE_REMOTE_BUS_WRITES=1` in the local API's environment yourself (Solus never edits `.env`). Restart the local API.
2. Wire the servo power so you can cut it by hand. Keep the switch in reach for every step below.
3. Connect the robot computer from Hardware (the Trust and pin card) yourself, and approve `hardware.install_agent` again (the relay changed: before that every computer says `Install the agent first (hardware.install_agent)`). Check that the SSH user may open the port (the `dialout` group).
4. On the robot computer, stop every program that talks on the servo bus (a ROS 2 driver node, a LeRobot script, a vendor tool) and keep it stopped for the whole run. Solus refuses a bus that is not quiet, and a program that stays silent is invisible to it.
5. Add the adapter to the robot you onboarded (`hardware.add_parts`, from the remote inspection). Check that its `via` names the computer (the card's `On:` row).
6. Before you approve the first write card, read its rows: `Computer` is your computer, `Path` ends at your adapter, `Delay` is at most 100 ms (write the number down), and `Be there` is shown. If the delay is over 100 ms, try a wired link.
7. Torque off on one motor (hold the arm). Then one ID change on a single motor alone on the bus.
8. Guided calibration, then its save. Read every row before each approval.
9. Install Live Bench's streamer on the computer and open the bench session. The bus shows at 10 Hz. Wait a few seconds so 64 read exchanges are measured.
10. A one-joint jog of 5 % first. Read the `Delay` row (typical, slowest, measured) and write it down. Beside the arm, approve. Press `Stop` once during a second jog.
11. Pull the Ethernet or Wi-Fi during a third jog. The arm keeps its last goal. Cut the servo power.
12. Unset `SOLUS_HARDWARE_REMOTE_BUS_WRITES` and restart the local API.
13. Report: the delays seen, whether any routine was refused with `The robot computer answers too slowly to move …`, any `slow_link`, and anything unexpected.

### Checklist (P12)

- [ ] P12.1 An adapter that is nowhere: `That adapter is not connected to this computer or to a robot computer you connected.`, switch on and off, SIMULATED IN DEV
- [ ] P12.2 A card on the simulated arm has none of the five robot-computer rows, SIMULATED IN DEV
- [ ] P12.3 Every computer asks for `hardware.install_agent` again; approving it fixes it, NEEDS REAL HARDWARE
- [ ] P12.4 The adapter is added to your robot through the computer; `On:` row names it, NEEDS REAL HARDWARE
- [ ] P12.5 A routed ID change: five rows in order, `Delay` at most 100 ms, receipt, one-motor edge cases, NEEDS REAL HARDWARE
- [ ] P12.6 Torque off through the computer: limp warning, receipt, no torque-on, NEEDS REAL HARDWARE
- [ ] P12.7 Guided steps and the calibration save: rows, a slow step not used up, keepalive, a late motor's words, NEEDS REAL HARDWARE
- [ ] P12.8 A routine: card rows with the routine's `Delay`, the arm moves, Stop holds with torque on, NEEDS REAL HARDWARE
- [ ] P12.9 A pulled cable: `slow_link` or `uncertain`, no hold after a stall, servo power cut, NEEDS REAL HARDWARE
- [ ] P12.10 Listening: installed streamer, Topology row on `SSH` at no more than 10 Hz, only reads, NEEDS REAL HARDWARE
- [ ] P12.11 A program on the bus ends the session or refuses its start, and Topology says why, NEEDS REAL HARDWARE
- [ ] P12.12 Each refusal before a write (switch off, not your robot, another member, plugged in here, slow link, not quiet, held, gone), NEEDS REAL HARDWARE
- [ ] P12.13 A card parked before the change reads `changed`; ask again, SIMULATED IN DEV
- [ ] P12.14 Stop while the link is held up: no frame after the permit ends, no hold, torque stays on, NEEDS REAL HARDWARE
- [ ] P12.X Cross-feature: a routine moving blocks writes; closing the session stops it first; nothing names the address outside the rows, NEEDS REAL HARDWARE
- [ ] P12.R The owner's first real run: all 13 steps done in order and the report written, NEEDS REAL HARDWARE

---

## Section S. Stopping a session or a recording while a routine moves the arm

Needs the arm setup of "For sections P8, P9 and S" and `SOLUS_HARDWARE_BUS_WRITES=1`. The simulated arm cannot be used here: no routine can start on it (its range cannot be calibrated; setup). **Every row needs a real arm**, and only a real arm shows what the arm does. Every row here is tagged NEEDS REAL HARDWARE.

**The rule under test.** Every way of ending a session or its recording stops the routine first. The routine ends `stopped`, the arm **holds where it is** with torque on (Stop never turns torque off), and the routine's own end files its Run complete. Then the session or recording ends. Exactly one end is written for the routine.

**How to start a routine for each row.** Put the robot on the bench and let it stream. Do not press Record (a recorded session refuses a routine). Ask SOL in the sidebar: "Sweep <joint> a few degrees and back over 5 seconds." SOL parks the routine card (`Approve: sweep <joint>`, see P9.32). Press `Move the arm`. The routine lasts at most 5 s, so do each row's stop within the first 2 s. If the routine ended `done` before your stop arrived, the row is ➖ blocked: run it again.

**What to check after each stop** (each row says which applies):

- **The arm:** it stops moving at once and stays where it stopped; it does not drop or go limp. Only a real arm shows this.
- **The turn:** the SOL thread gets **exactly one** Solus turn `The routine ended: <reason>. The arm is holding its pose with torque on; turning torque off is a separate card.` Two such turns for one routine is a **fail**. The running row leaves (or its `Done` enables).
- **The Run:** the sessions bar has a finished chip `Routine: sweep <joint>`. The routine's end reason is shown **only** in the turn above: the session view of the Run does not show it in this build (Z.24), and SOL's `bench.open_run` answer does not carry it either. Whether the Run was saved complete shows in the header's message slot when the header had shown the Run as a recording (`REC …`, see S.1) and you did not stop it from the header yourself: `The recording ended and was saved.` means complete; `The recording stopped when its connections ended. What it captured was saved.` means interrupted.
- **The session:** either it keeps listening (windows live, header `Live · …`), or it ended (windows greyed, `last data <n> s ago`, picker `Not connected`).
- **The header `Stop`:** it goes within about 0.5 s of the routine's end.

**S.1 Stop the recording from the header.** A routine's Run records the robot's session, so the header's Record shows it as a recording: `REC 00:0x`. The header learns this from the session list, which it reads every 5 s, so `REC` may appear only up to 5 s after `Move the arm`, and a routine lasts at most 5 s. Ask for a 5 s routine. As soon as `REC` shows, press it. If `REC` does not show before the routine ends, mark the row ➖ blocked and run it again.

- _Expected:_ the arm holds where it is. One turn `The routine ended: stopped. …`. The Run `Routine: sweep <joint>` is saved complete. The session keeps listening.
- Tag: NEEDS REAL HARDWARE

**S.2 The header's Stop.** While the routine moves, press `Stop` at the end of the bench header.

- _Expected:_ the arm holds where it is. One turn `The routine ended: stopped. …`. The Run is saved complete. The session keeps listening. If the press does not reach Solus, the line `Stop did not reach Solus: press it again, or use the Hardware page.` shows under the header and nothing else moves.
- Tag: NEEDS REAL HARDWARE

**S.3 The routine card's own Stop.** While the routine moves, press `Stop` on the running row in the SOL thread.

- _Expected:_ the same as S.2: the arm holds, one turn `The routine ended: stopped. …`, the Run saved complete, the session listening. The `Stop` is never refused as too many decisions.
- Tag: NEEDS REAL HARDWARE

**S.4 Ask SOL to stop the session.** While the routine moves, ask SOL: "Stop the session now."

- _Expected:_ SOL uses `bench.stop_session`. The routine stops first: the arm holds where it is, one turn `The routine ended: stopped. …`. Then the session ends: windows greyed, picker `Not connected`. SOL says the run was saved (the tool answers `run_saved`). The Run is saved complete, not interrupted.
- Tag: NEEDS REAL HARDWARE

**S.5 Ask SOL to stop recording.** While the routine moves, ask SOL: "Stop recording."

- _Expected:_ SOL uses `bench.record` with stop. The routine that filed the Run stops first: the arm holds where it is, one turn `The routine ended: stopped. …`. The Run is saved complete. The session keeps listening.
- Tag: NEEDS REAL HARDWARE

**S.6 Take the last part off the bench.** Ask for a 5 s routine and approve it. Wait until the header shows `REC` (S.1: the bench knows the session is recorded only from then). Then open the picker and press `Take off the bench` on the robot.

- _Expected:_ the bench asks first, because the routine's Run records the session: `<robot> is being recorded. Taking it off stops its connection.` and `The recording stops too.`, with `Take it off` and `Keep it`. Press `Keep it`: nothing changes, the routine goes on. Start a new routine, wait for `REC`, take it off again and press `Take it off`: the recording is stopped first (so the routine stops first), the arm holds where it is, one turn `The routine ended: stopped. …`, the Run saved complete, then the session ends and the robot leaves the bench. A take-off pressed before `REC` shows asks nothing: the session is stopped directly, and the close still stops the routine first (the same turn, the same Run). If `REC` never shows before the routine ends, mark the question part ➖ blocked.
- Tag: NEEDS REAL HARDWARE

**S.7 Two closes at the same moment.** While the routine moves, close the session two ways at once: ask SOL "Stop the session now." and, as SOL answers, take the robot off the bench (`Take it off` if asked). The desktop app is one window: a second launch only brings the first window forward, so two windows cannot close the session. A true race between two clients needs a second signed-in client of the same person, which a tester cannot open by hand (Z.25).

- _Expected:_ the arm holds where it is. **Exactly one** turn `The routine ended: stopped. …`. The Run is saved complete, with `stopped`. The session ends once. Neither close shows an error. The second close may wait up to 30 s for the first before it answers.
- Tag: NEEDS REAL HARDWARE

**S.8 Unplug the adapter.** While the routine moves, unplug the arm's USB adapter from this computer (the only physical act in this section; it moves nothing).

- _Expected:_ the routine ends at once, by itself: the link is gone, so nothing more is written and the arm keeps its last goal with torque on (it stays where it was). The turn names a reason such as `stream_gap` or `session_ended`, not `stopped`. The windows grey and read `Not connected`. The Run may be filed without the routine's reason (a known gap, below). Write down the reason and the Run's state you saw. Plug the adapter back in afterwards.
- Tag: NEEDS REAL HARDWARE

**S.9 A warning finding during the routine.** Before starting the routine, set a limit on a part of the robot that you can cross without touching the arm (for example the darkest-picture limit of a camera part of the robot, P5.6). While the routine moves, cross it (cover the lens) so a warning finding opens.

- _Expected:_ the routine ends with `finding`: the arm holds where it is, one turn `The routine ended: finding. …`, the Run saved with that reason. The finding is in the findings list. While it is open, the next routine is refused with `Clear the open warning on <robot> first: Solus does not move it while one is open.`
- Tag: NEEDS REAL HARDWARE

### Known gaps in section S (do not mark fail)

The design states these narrow windows openly. If you hit one, record it as a known gap with what you saw.

1. **A slow stop.** If stopping the routine takes longer than the waits (30 s for a second close waiting on the first, 10 s for a stop waiting on another stop of the same Run), the session or Run may end before the routine's reason is filed. The Run then has no routine reason.
2. **A session that ends without a close.** When the connection is lost (S.8) or the last camera is taken off, nothing closes the session first, so the routine ends by itself (`stream_gap` or `session_ended`) and the Run may close `interrupted` or without the routine's reason.
3. **A stop at the very start.** In the instant between the routine's Run being filed and the routine being registered, a Stop or close can file the Run with no routine reason while the routine still starts, or the routine is then halted with its `stopped` reason arriving after the Run ended. Likewise a card Stop whose request went away mid-stop can leave the Run filed without a reason.

A reason that arrives after the Run has already ended is not written into the saved Run.

---

## Section D. Teammates, other teams, and permission boundaries

Uses User A (who onboarded the Arduino and the camera), User B (teammate) and User C (other team). The rule, from the owner's decision 17: "The bench add menu, the picker, sessions, runs and telemetry show hardware that is not in the graph only to the person who onboarded it." One residual is accepted: a finding about a hidden part stays visible to teammates in the findings reads.

**D.1 A teammate sees nothing of hardware outside the graph.** As User A, keep the Arduino out of the graph, start a session on it and record one session. Sign in as User B, open the Rover project and Live Bench.

- _Expected:_ the add menu has no row for the Arduino, no sub-line names it, and a search finds nothing. The sessions bar and `All sessions` show none of User A's recordings of it. Topology shows no row of it. Ask SOL "What is on the bench?" and "List the recorded sessions": neither names the Arduino or its sessions.
- Tag: NEEDS REAL HARDWARE

**D.2 The accepted residual.** As User B, open the Workspace's findings (or ask SOL for open findings) while User A's Arduino has an open finding (P1.14).

- _Expected:_ the finding may be listed for User B, part name included. This is the accepted residual of decision 17: record it, it is **not** a fail. Nothing else of the part (its window, session, run or live data) is shown.
- Tag: SIMULATED IN DEV

**D.3 In the graph, the teammate sees it.** As User A, add the Arduino to the graph (Hardware page, **Add** in the In workspace graph column). Sign in as User B and open Live Bench.

- _Expected:_ the add menu lists the Arduino under `HARDWARE IN THE WORKSPACE GRAPH`. User A's recordings of it are readable (`All sessions`, the session view). While User A streams it, User B's Topology lists that link under `A teammate's computer`.
- Tag: NEEDS REAL HARDWARE

**D.4 A teammate never stops or records your session.** As User B, put the Arduino on the bench while User A streams it, then take it off. Ask SOL to record.

- _Expected:_ taking it off never stops User A's session. SOL's `bench.record` records only User B's own sessions; it never records User A's, and says there is nothing of User B's to record.
- Tag: NEEDS REAL HARDWARE

**D.5 A teammate's Write it again is a copy.** As User B, open User A's recorded session and press `Write it again`.

- _Expected:_ User B sees lines written in User B's own SOL mode; User A's stored write-up is unchanged (check as User A).
- Tag: SIMULATED IN DEV

**D.6 Out of the graph again.** As User A, remove the Arduino from the graph while User B has its window open.

- _Expected:_ User B's bench stops showing its data (its stream is closed) and its item reads `No longer available` in the picker; its sessions and runs are no longer listed for User B.
- Tag: NEEDS REAL HARDWARE

**D.7 A hidden camera's looks.** As User A, keep the camera out of the graph and let a look raise a finding on it (P7.5). As User B, open that finding.

- _Expected:_ the card shows `Only the person who added this camera can see what SOL saw.` and no stills.
- Tag: NEEDS REAL HARDWARE

**D.8 A recording's raw channels are the importer's.** As User A, open a recording from a file (P6.2). As User B, open the same recording from `All sessions`.

- _Expected:_ User B cannot see User A's upload job. In the recording's view User B sees **no Raw channels window at all** (only the importer sees and maps unmapped channels). User B's `This recording` counts only the topics mapped to parts User B may see (for example `3 topics · 3 mapped to parts`), so User B's count differs from User A's.
- Tag: SIMULATED IN DEV

**D.9 Another team sees nothing.** Sign in as User C (Team 2). Open Live Bench in Team 2's project; ask SOL to list sessions and recordings; if you know a Team 1 session's or recording's link, try it.

- _Expected:_ nothing from Team 1 appears. A direct request for a Team 1 session, run, recording or look answers not found. Nothing names a Team 1 part.
- Tag: SIMULATED IN DEV

**D.10 Viewers.** If your team has a viewer role, sign in as a viewer and try to open a recording from a file.

- _Expected:_ refused at upload: `Requires member role on this team` (the menu still offers the row: a known gap, section Z). A viewer cannot change how SOL looks either.
- Tag: SIMULATED IN DEV

---

## Section X. Edge cases and failure paths

**X.1 Unplug mid-session.** With the Arduino streaming on the bench, unplug it.

- _Expected:_ within a few seconds the window greys (values, plot and state lines turn muted), its footer reads `last data 4 s ago` (counting up), the picker row reads `Not connected` with a hollow red ring, and the status chip reads `Not connected`. The window stays on the bench. Plug it back and add it again from the menu: it streams.
- Tag: NEEDS REAL HARDWARE

**X.2 A busy port.** Open the Arduino's port in a serial monitor (`screen /dev/ttyUSB0 115200`, your port). Take the part off the bench and add it again.

- _Expected:_ the start is refused. When the server can name the program holding the port, the message slot shows its sentence `<program> is using this port. Close it, then try again.` (with the serial monitor open, the monitor's program is named); otherwise it says `Something else is using <board>.` The item goes back off the bench. Close the monitor and add again: it streams.
- Tag: NEEDS REAL HARDWARE

**X.3 The same board from the Hardware page.** With the Arduino on the bench, open the Hardware page and look at the board, then return.

- _Expected:_ no second session opens on the board; one serial owner. The bench's window keeps streaming.
- Tag: NEEDS REAL HARDWARE

**X.4 A fifth session.** Have four active sessions in the project (for example the Arduino, the camera and two recordings replayed by SOL, or with User B), then start a fifth.

- _Expected:_ refused: the project holds at most 4 active sessions. The message slot shows, in the error tone, `This project already has as many sessions running as it can. Stop one first.` and the item you added is taken off the bench again. Nothing else stops.
- Tag: SIMULATED IN DEV

**X.5 The API stops.** With parts on the bench, stop the API for 30 s, then start it again.

- _Expected:_ nothing vanishes: the picker, the status chip, the windows, Record and its timer stay as last read, and the message slot reads `Reconnecting · last update N s ago` (counting up). When the API is back the line goes. No spinner runs for ever.
- Tag: SIMULATED IN DEV

**X.6 The bench's parts cannot be read.** Start the desktop with the API down, open Live Bench, then start the API.

- _Expected:_ the slot says `The bench could not load its parts.` with **Retry**. Retry, once the API is up, loads the bench.
- Tag: SIMULATED IN DEV

**X.7 Findings cannot be read.** Cause the findings read to fail (stop the API briefly while the bench first loads).

- _Expected:_ the findings chip's place reads `Findings unavailable` with **Retry**. While it reads so, no window says `in range` and Data check says `Rate not checked`. It never reads as "no findings".
- Tag: SIMULATED IN DEV

**X.8 Signed out.** With parts on the bench, sign out, sign in again.

- _Expected:_ nothing of the old session list is kept on screen after sign-out; every camera stops; after sign-in the bench reads afresh.
- Tag: SIMULATED IN DEV

**X.9 Hostile names.** Rename the Arduino part (Hardware page) to `<img src=x onerror=alert(1)>`, and open a recording whose file name holds `"; rm -rf ~ #`.

- _Expected:_ the names show as plain text everywhere: the add menu, the picker, the window title, Topology, the sessions bar, the session view, SOL's cards. No alert box, nothing runs, no layout break beyond an ellipsis.
- Tag: SIMULATED IN DEV

**X.10 The bench is full.** Keep adding items until the bench will not take more. The bench holds 64 items (an item is one robot, part, session, scene or CAD add; Topology, Data check and Raw channels are not items), so this needs 64 adds: you may skip it (mark ➖).

- _Expected:_ the 65th add is refused: the slot says `The bench is full. Take something off first.` Nothing already on the bench moves.
- Tag: SIMULATED IN DEV

**X.11 A double press of Record.** Press Record twice quickly.

- _Expected:_ one recording starts; the second press does not stop it straight away (a press within 1.5 s of a change the person did not make is ignored).
- Tag: NEEDS REAL HARDWARE

**X.12 A bad cadence.** Not reachable from the screen. (The look cadence route takes 0 or 5 to 60 s only.)

- Tag: SIMULATED IN DEV

**X.13 A recording file cut short.** Truncate a copy of `bench_mcap_plain.mcap` to half its size and open it.

- _Expected:_ the chip shows `Solus could not read this file. It may be damaged or cut short.` (or opens what it could read and says the run is cut). No crash. Record what you saw.
- Tag: SIMULATED IN DEV

**X.14 Leaving with the restart dialog open.** Add a board that needs a restart, and leave Live Bench while the dialog is open.

- _Expected:_ it counts as `Not now`: the board does not restart and the item is off the bench when you return.
- Tag: NEEDS REAL HARDWARE

---

## Section Y. Cross-feature checks

**Y.1 The Hardware page is unchanged.** Open Hardware.

- _Expected:_ the page, its card slot, its list and its cards behave as before this ticket (the robot onboarding QA file). The only bench-related changes: a pending bench card (for example SOL's restart card) shows in the Hardware page's card slot too, and taking the last part off the bench stops a connection the Hardware page opened (P2.17).
- Tag: SIMULATED IN DEV

**Y.2 Onboard new hardware.** Press the add menu's last row `Onboard new hardware`.

- _Expected:_ the Hardware page opens.
- Tag: SIMULATED IN DEV

**Y.3 "Connect a device…" in the menu bar.** Use the app's menu bar item "Connect a device…".

- _Expected:_ Live Bench opens with its add menu open (from a recorded session it goes back to live first).
- Tag: SIMULATED IN DEV

**Y.4 The widget canvas moved to the Workspace.** Open the Workspace and its Live Bench card.

- _Expected:_ the card has `Open Live Bench` and, under it, `Open widgets`. `Open widgets` opens the widgets view (the old widget canvas, unchanged) with a `Back` button that returns to the Workspace. The bench screen itself has no widget canvas. With no project, the widgets view reads `Open a project to see its widgets.` For SOL's sidebar the widgets view counts as the Workspace.
- Tag: SIMULATED IN DEV

**Y.5 SOL's sidebar on other screens.** Open the sidebar on the Workspace and on Hardware.

- _Expected:_ their tags and behaviour are as before; only Live Bench shows `LIVE BENCH · sees the bench`. Cards stay in the thread on the bench; the Hardware page keeps its card slot.
- Tag: SIMULATED IN DEV

**Y.6 Explain and Propose a fix on a bench finding.** In the bench's `Findings` dialog, press **Explain** (or "Explain more") and **Propose a fix** on a finding card.

- _Expected:_ each asks SOL in the sidebar with the bench surface (the sidebar opens if closed). The card says `SOL answered in the sidebar.`
- Tag: SIMULATED IN DEV

**Y.7 The header Stop of a routine.** With no robot routine running, look at the bench header.

- _Expected:_ there is no `Stop` button: it shows only while a hardware routine moves a robot this bench observes (robot onboarding, section I).
- Tag: SIMULATED IN DEV

**Y.8 A lone part's recordings follow it into the graph.** After P1, add the Arduino to the graph, then remove it again (Hardware page).

- _Expected:_ its recorded sessions stay listed for you both times; a teammate sees them only while it is in the graph (section D).
- Tag: SIMULATED IN DEV

**Y.9 The rail's camera dot.** See P5.13.

- Tag: NEEDS REAL HARDWARE

---

## Section Z. Owed checks and known gaps (do not mark pass)

These are not rows you pass. Record them as **OWED** in your report.

- **Z.1 A board that prints.** The development Arduino stayed silent after its one restart (0 bytes at every baud rate). Every streaming row of P1 to P4 on a real board (windows filling, Record with data, the baseline from a real recording, a value outside the band raising a finding, the time axis with samples at now) was proven only on replays of recorded serial captures. Walk them on your printing Arduino.
- **Z.2 A real camera.** There was no camera on the development desk. All of P5, P5C and the live rows of P7 ran only on Chromium's fake camera or not at all: a real camera, a real unplug, two physically different cameras, two identical cameras, another app holding the camera, an encoder failure, the macOS camera prompt, any run on x86_64, macOS or Windows.
- **Z.3 Live proof of P6 and P7.** P6 and P7 are built and reviewed but not gated, and were not walked in the app end to end. The live look rows need a real vision provider; with a scripted one only the tool, the counts and the cards are checked.
- **Z.4 Lidar.** No lidar producer exists on this computer. A lidar window was driven only by a recording's `/scan`, and only if a lidar part exists to map it to.
- **Z.5 Teammate rows on hidden hardware.** A teammate's not-found on a hidden camera, a hidden camera's video totals and a viewer who sees one camera of two were covered by API tests only (no hidden part existed in the development database for a second member to try).
- **Z.6 States 4 to 6 of the design.** One actuator, an arm with its CAD node and a whole robot need a servo, an arm, CAD and several cameras. Their twin parts are section P8.
- **Z.7 Known gap: a gap finding says only its first second.** A camera that stopped for 30 s raises a gap finding of about 1 s, and the write-up says so. Record what you see; do not file it as new.
- **Z.8 Known gap: the add menu offers a whole robot once one of its cameras is live,** even when its board is not connected.
- **Z.9 Known gap: a part assigned to a bus row by hand on the Hardware page never receives its packets** (onboarding's; seen with a silent board).
- **Z.10 The decoder program.** Looks at video recorded from a live camera need the decode-only program; its build on the API image happens after the merge.
- **Z.11 Model calls.** Every model call in development went to a scripted provider. The prompt budget and the look's cost were never measured on a real provider turn.
- **Z.12 Not built in this file:** a serial lidar driver; a simulator screen; deleting a recording; picking the robot of a recording on the desktop; the design's docked-panel details of SOL (the Hide strip, the unread count, the "N new" chip).
- **Z.13 Known gap: the scalar window names no band numbers and no source** (the design gives a scalar sensor a plot with a signal dropdown only). After a baseline (P1.13) a plain JSON board's window shows only a shaded strip.
- **Z.14 Known gap: a tool's refusal sentence in a Guide turn is never shown to the person,** only `<tool> → unauthorized` (P1.17b, P7.13b; the SOL chat's behaviour, not Live Bench's).
- **Z.15 Known gap: the add menu offers `MCAP file or ROS bag` to a viewer,** who learns only at upload that it needs the member role (`Requires member role on this team`) (D.10).
- **Z.16 Known gap: a refused upload forgets its file.** There is no **Retry** after the hourly budget, the queue or a full disk (P6.23); pick the file again.
- **Z.17 A real arm.** There is no arm on the development desk. Every row of P8 that makes a body live or move, P9's hardware rows (P9.31 to P9.39) and all of section S were never run on an arm that moves. The development simulated arm cannot start a routine (its range cannot be calibrated), so it covers only P9.30 and the early refusals of P9.31. Everything that moves an arm, and what the arm does on each stop (it holds where it is, torque on), is owed on a real arm.
- **Z.18 CAD provider calls.** That the twin makes no call to the CAD provider is checked in the app only through the Sync section's yearly count, when it is in the build and counted (P8.34). The provider's own call count, in its developer portal, is outside the app: compare it before and after P8 and record it.
- **Z.19 Known gaps of section S.** The narrow windows listed under "Known gaps in section S": a slow stop past the waits, a session that ends without a close, and a stop at the very start of a routine (or a card Stop whose request went away). Record what you see; do not file it as new.
- **Z.20 Owed: the 5 s looks during a test on hardware.** Needs a real camera that is a part of the robot, and a robot that can run a routine (the development simulated arm cannot: see the setup block). Add the robot's camera to the bench so its window shows video, then start a saved test with `Run on hardware` and approve the routine's card. _Expected:_ while the card waits for your approval there is no `SOL is watching` and the look count does not move; within about a second of the routine starting, `SOL is watching` shows, and the count rises by one about every 5 s while the routine moves, never past the session's cap of 40; when the routine ends the looks stop, before SOL judges. A card left waiting, or a test nobody judges, spends no looks; after the test's mark expires (the routine's length plus 5 minutes) another routine on that robot causes no timed look; a teammate's start of the expired test ends its looks too. A camera added only AFTER the test started is not looked through for that test. A teammate's camera of the same robot is never used: the looks go only through the camera of the person who started the test. A test in sim makes no timed look (P9.18). Looks on a finding and on a scene change (P7.4, P7.6) are unaffected. Covered here by tests only (`tests/test_look_cadence_camera.py`, `tests/test_look_cadence_hardware.py`).
- **Z.21 The twin on real CAD sizes.** The over-8-MiB, too-detailed, over-128-bodies and cannot-make-geometry boxes (P8.12) need CAD you may not have. The no-3D line (P8.33) needs a computer that cannot draw WebGL; the app has no switch to turn it off.
- **Z.22 The expected-pose ghost.** The ghost is drawn only for a part whose own telemetry sends a commanded-position channel; a routine sends none, and the design's ghost from a simulation in a replay is not built. Seeing a ghost needs a part whose firmware or ROS topic publishes `<name>.commanded_position` (P8.18).
- **Z.23 A failing sim test by hand.** Development failed a sim test only by feeding a current over a part's rating. In the app a failing test depends on a warning your simulator really raises (P9.21).
- **Z.24 Not in this build: a routine Run's end reason on screen.** The session view and the sessions bar do not show why a routine's Run ended, and `bench.open_run` does not report it. Only the Solus turn `The routine ended: <reason>. …` says it.
- **Z.25 Not by hand: two clients closing one session.** The desktop is one window (a second launch brings the first forward). Two closes from two clients at once (S.7's race) needs a second signed-in client.
- **Z.26 Not in this build: a teammate stopping another member's routine Run from the app.** The header `Stop` and the running row's `Stop` show only to the person whose card started the routine, and the header's Record stops only the person's own recording. The server lets anyone who reaches the Run stop it, but no screen offers that to a teammate.
- **Z.27 A robot computer and a real arm (all of P12).** Writes, calibration and motion on a servo bus behind a robot computer were proven only on an emulated STS3215 bus behind the real relay agent code, over a real SSH connection to localhost with a test build of the relay and injected delay, stalls, cuts and clock errors. No servo, no robot computer and no arm were used. Owed on a Pi 5 or a Jetson Orin Nano and a real arm: the servo's own behaviour (holding torque, the EEPROM lock, reply delay, overload), the motion register addresses (never verified on a real servo), real round trips and whether the fit admits a useful routine, whether a goal write costs what a read costs on the adapter, the USB adapter's latency and the SSH user's port permission, and the stop distance of a real arm. The owner's first real run (P12) is how this is closed.
- **Z.28 The link held up during Stop (P12.14).** A slow link that holds the runner past the 2 s wait cannot be made by hand on a good network; walk it only if you can load the link, otherwise leave it owed.
- **Z.29 A driver that tries to send (P12.11).** Listening ends with `Solus only listens to this device: its driver tried to send.` only when a driver sends a frame it may not. The shipped drivers do not, so a tester cannot cause it: covered by tests only.
- **Z.30 A card parked by an older build (P12.13).** Needs a pending card from before this change, which a fresh install does not have: covered by tests only unless one is left over.
- **Z.31 A real robot computer, a real network and a real camera (all of P10).** Streaming from a robot computer was proven only with the streamer as a real subprocess against the laptop's half behind a user-space drop proxy, a packet capture showing nothing readable, and real `ssh` to a private sshd on `127.0.0.1`. No Pi, no Jetson, no network between two machines and no camera were used. Owed on a Pi 5 or a Jetson and a real camera and lidar: the hardware H.264 encoder and its trial, real UDP rate and loss, a real fallback to SSH and the return (P10.5), the encoder's CPU on a small computer, a 512 MB or 2 GB cap and a nearly full disk on its real disk (P10.10), and a real recording's pull time over a real link.
- **Z.33 A UDP block by hand (P10.5).** It needs a firewall rule you may not be able to set on a one-machine setup; with no way to drop UDP, leave the fallback and return rows owed.

---

## Pass/fail checklist

Mark each row ✅ pass, ❌ fail, or ➖ blocked. A row tagged NEEDS REAL HARDWARE is a pass only when run on the real thing.

### P1 The bench as SOL tools

- [ ] P1.1 Start from chat parks "Approve: restart the board to listen" with the board's row, NEEDS REAL HARDWARE
- [ ] P1.2 Not now: no restart, no session, NEEDS REAL HARDWARE
- [ ] P1.3 Restart and listen: one restart, receipt "Started a session on <part>", no `added` notice, NEEDS REAL HARDWARE
- [ ] P1.4 `bench.list_sessions` names the session and what can be checked, NEEDS REAL HARDWARE
- [ ] P1.5 `bench.record` start: no card, REC in the header, NEEDS REAL HARDWARE
- [ ] P1.6 `bench.record` stop: a new chip, the session keeps listening, NEEDS REAL HARDWARE
- [ ] P1.7 `bench.list_runs` and `bench.open_run` (summary, then a window), NEEDS REAL HARDWARE
- [ ] P1.8 `bench.compare_runs` with two sessions; none invented with one, NEEDS REAL HARDWARE
- [ ] P1.9 `bench.what_changed` says "not recorded", never "did not change", NEEDS REAL HARDWARE
- [ ] P1.10 `bench.stop_session`: window greyed, port free, NEEDS REAL HARDWARE
- [ ] P1.11 Baseline card "Make this session the baseline" with every channel row, NEEDS REAL HARDWARE
- [ ] P1.12 Not now on the baseline card writes nothing, NEEDS REAL HARDWARE
- [ ] P1.13 Set baseline: receipt; `No reference yet` gone from Data check; scalar window shows only a shaded strip, NEEDS REAL HARDWARE
- [ ] P1.14 A value outside the band raises a finding on a part not in the graph: `<part> <channel> reads <value>, above its baseline band of <low> to <high> … for <n> s`, warning, NEEDS REAL HARDWARE
- [ ] P1.15 A stated limit outranks the measured band, NEEDS REAL HARDWARE
- [ ] P1.16 A changed card is refused with the stated words, SIMULATED IN DEV
- [ ] P1.17 Guide in Settings: a start runs as usual (start or restart card), SIMULATED IN DEV
- [ ] P1.17b `Show me how instead`: nothing starts; a tried start shows `bench.start_session → unauthorized`; reads answer, SIMULATED IN DEV
- [ ] P1.18 Recording a session that resolved nothing is refused, NEEDS REAL HARDWARE

### P2 The bench screen

- [ ] P2.1 Empty bench: one add button and its line; `Sessions · 0 · Nothing recorded yet`, SIMULATED IN DEV
- [ ] P2.2 Sidebar tag, fixed greeting and placeholder; no process strip, SIMULATED IN DEV
- [ ] P2.3 Add menu: title, search, groups, rows, last row; empty groups not drawn, SIMULATED IN DEV
- [ ] P2.4 Search narrows; Escape and outside click close, SIMULATED IN DEV
- [ ] P2.5 Restart dialog words; nothing restarts before the answer, NEEDS REAL HARDWARE
- [ ] P2.6 Not now takes the item off, NEEDS REAL HARDWARE
- [ ] P2.7 Restart and listen: window, header, Data check, Topology, add tile, no-twin line, NEEDS REAL HARDWARE
- [ ] P2.8 Part window: title, kind word from channels, dropdown, footer, NEEDS REAL HARDWARE
- [ ] P2.9 A second signal is a dropdown choice, not a window, NEEDS REAL HARDWARE
- [ ] P2.10 Data check chips and sentences, NEEDS REAL HARDWARE
- [ ] P2.11 Topology chain and health line, NEEDS REAL HARDWARE
- [ ] P2.12 SOL speaks first and offers a baseline through its own question card (its own button words); nothing recorded before the answer, NEEDS REAL HARDWARE
- [ ] P2.13 Picker rows, status words, Take off the bench, NEEDS REAL HARDWARE
- [ ] P2.14 Record from the header: REC timer, chip, named after what it records, NEEDS REAL HARDWARE
- [ ] P2.15 Record disabled with its helper line, NEEDS REAL HARDWARE
- [ ] P2.16 Take off while recording asks first; Keep it and Take it off, NEEDS REAL HARDWARE
- [ ] P2.17 Last part off stops the connection, also the Hardware page's, NEEDS REAL HARDWARE
- [ ] P2.18 Findings chip opens `Findings` with tags; no bottom pane, NEEDS REAL HARDWARE
- [ ] P2.19 Tag hover lights all; click scrolls and rings, NEEDS REAL HARDWARE
- [ ] P2.20 A cited finding's tag jumps; its token opens the dialog, SIMULATED IN DEV
- [ ] P2.21 Sessions bar chips and All sessions, NEEDS REAL HARDWARE
- [ ] P2.22 Narrow widths: windows widen, nothing overlaps, SIMULATED IN DEV
- [ ] P2.23 Reduced motion: fades only, SIMULATED IN DEV
- [ ] P2.24 No project: the empty state's three lines, SIMULATED IN DEV
- [ ] P2.25 The bench survives an app restart, NEEDS REAL HARDWARE
- [ ] P2.26 SOL's offers are cards or questions in the thread, SIMULATED IN DEV

### P3 One time axis

- [ ] P3.1 `no data yet` for up to 2 s, then live points, NEEDS REAL HARDWARE
- [ ] P3.2 Samples land at now, never 1970, NEEDS REAL HARDWARE
- [ ] P3.3 Footer clock word `clock ok`, NEEDS REAL HARDWARE
- [ ] P3.4 Clocks line `Clocks: aligned · 1 since boot · zero at …`, NEEDS REAL HARDWARE
- [ ] P3.5 Beside a host-clocked source on one axis, live and recorded, NEEDS REAL HARDWARE
- [ ] P3.6 A board reset: `1 reset`, no jump, NEEDS REAL HARDWARE
- [ ] P3.7 The 32-bit wrap: `1 wrap`, continuous, SIMULATED IN DEV

### P4 Sessions

- [ ] P4.1 Stop: chip, stopped notice "Session saved. …", no buttons, NEEDS REAL HARDWARE
- [ ] P4.2 Session view header and session line with Replay, NEEDS REAL HARDWARE
- [ ] P4.3 What happened, `written by SOL`, Findings or `No findings`, NEEDS REAL HARDWARE
- [ ] P4.4 Timeline: axis, playhead, one row, no group header, hint, NEEDS REAL HARDWARE
- [ ] P4.5 First session: no comparison, no video row, no holes, NEEDS REAL HARDWARE
- [ ] P4.6 A row opens to its signals, NEEDS REAL HARDWARE
- [ ] P4.7 Second session: `ONLY BECAUSE AN EARLIER SESSION EXISTS`, NEEDS REAL HARDWARE
- [ ] P4.8 A finding click moves the playhead and opens the row, NEEDS REAL HARDWARE
- [ ] P4.9 Session tags do not renumber the live bench, SIMULATED IN DEV
- [ ] P4.10 Replay: window above, `Driven by the recording`, Pause, live untouched, NEEDS REAL HARDWARE
- [ ] P4.11 Downloads; failure words, NEEDS REAL HARDWARE
- [ ] P4.12 Write it again replaces the recorder's write-up, SIMULATED IN DEV
- [ ] P4.13 The opened notice, once, SIMULATED IN DEV
- [ ] P4.14 SOL answers from the run, names times, SIMULATED IN DEV
- [ ] P4.15 A recording that ends by itself says so in the slot, NEEDS REAL HARDWARE
- [ ] P4.16 All sessions list, Load more, failure words, SIMULATED IN DEV

### P5 Camera and lidar on this computer

- [ ] P5.1 Camera row words in the add menu; no camera opened by the menu, NEEDS REAL HARDWARE
- [ ] P5.2 Camera window opens and plays, NEEDS REAL HARDWARE
- [ ] P5.3 Pick: `Picked by you: …` and `Change camera`, NEEDS REAL HARDWARE
- [ ] P5.4 Footer and measures dropdown, NEEDS REAL HARDWARE
- [ ] P5.5 Data check: `Actuator checks don't apply to cameras.`, NEEDS REAL HARDWARE
- [ ] P5.6 Set limits: fields, `Saved. The checks use it now.`, no card, NEEDS REAL HARDWARE
- [ ] P5.7 A dark picture raises a finding: `<name> picture is dark: brightness <v> %, below its 10.0 % limit`, NEEDS REAL HARDWARE
- [ ] P5.8 A frozen picture raises a finding with no limit: `<name> shows the same picture for <n> samples`, SIMULATED IN DEV
- [ ] P5.9 Another app holds the camera: the stated words, NEEDS REAL HARDWARE
- [ ] P5.10 Unplug: `The camera stopped. …`, window stays, NEEDS REAL HARDWARE
- [ ] P5.11 Recorded video: frame strip, notice `… had: 2 parts, 1 camera.`, Replay `recorded video`, NEEDS REAL HARDWARE
- [ ] P5.12 Recorded camera take-off question, NEEDS REAL HARDWARE
- [ ] P5.13 Leave while recording: camera stays on, rail dot, stops with the recording, NEEDS REAL HARDWARE
- [ ] P5.14 Leave while not recording: camera stops, no finding, NEEDS REAL HARDWARE
- [ ] P5.15 Encoder stopped words, SIMULATED IN DEV
- [ ] P5.16 More than 8 cameras refused before opening, NEEDS REAL HARDWARE
- [ ] P5.17 Two cameras: one `Cameras · 2` window; regrouping keeps both captures, NEEDS REAL HARDWARE
- [ ] P5.18 Lidar window waits for a scan, SIMULATED IN DEV

### P5C The camera tied to its part

- [ ] P5C.1 Found by serial: plays, serial line, no `Change camera`, NEEDS REAL HARDWARE
- [ ] P5C.2 Not plugged in: words, `Look again`, nothing opens, NEEDS REAL HARDWARE
- [ ] P5C.3 Found in its port: confirm with `Use this camera`, then the port line, NEEDS REAL HARDWARE
- [ ] P5C.4 Moved port: the "Plug it back into that port" line, NEEDS REAL HARDWARE
- [ ] P5C.5 Identical cameras: pick among them only, numbered; never one camera for two parts, NEEDS REAL HARDWARE
- [ ] P5C.6 Add menu words by the part's own camera; the untied-cameras line, NEEDS REAL HARDWARE
- [ ] P5C.7 macOS or Windows: the no-ports line, NEEDS REAL HARDWARE

### P6 Recordings

- [ ] P6.1 File row words and Open, SIMULATED IN DEV
- [ ] P6.2 Chip: uploading, reading topics, checking, recorded; view opens, SIMULATED IN DEV
- [ ] P6.3 `File · <name>`; This recording, Raw channels and scrubber at once, SIMULATED IN DEV
- [ ] P6.4 This recording lines; `8 topics · 0 mapped to parts`, SIMULATED IN DEV
- [ ] P6.5 Raw channels rows; View raw; `No series to show`, SIMULATED IN DEV
- [ ] P6.6 No part created anywhere, SIMULATED IN DEV
- [ ] P6.7 Scrubber: play, seek while paused, keys, SIMULATED IN DEV
- [ ] P6.8 Timeline group `Not mapped to a part`, SIMULATED IN DEV
- [ ] P6.9 SOL proposes a mapping, never a new part; row gets Map, SIMULATED IN DEV
- [ ] P6.10 `Map this channel to a part` card words; Map only shows the card, SIMULATED IN DEV
- [ ] P6.11 Leave raw writes nothing, SIMULATED IN DEV
- [ ] P6.12 Map: receipt, re-judged, part window on reopen, still no part created, SIMULATED IN DEV
- [ ] P6.13 One channel a part, refused, SIMULATED IN DEV
- [ ] P6.14 `.db3` opens; the mapping carries over; `(ROS 2 bag)`, SIMULATED IN DEV
- [ ] P6.15 Camera topic plays `recorded video · from <topic>`; frozen and dark marked, SIMULATED IN DEV
- [ ] P6.16 Lidar from `/scan`, SIMULATED IN DEV
- [ ] P6.17 Compressed MCAP; nothing mapped shows Raw channels and This recording only, SIMULATED IN DEV
- [ ] P6.18 Recording findings never on the live bench, SIMULATED IN DEV
- [ ] P6.19 Empty, wrong name, too large (`larger than 512 MiB`): refused before sending, SIMULATED IN DEV
- [ ] P6.20 Not a recording: chip line and Retry, SIMULATED IN DEV
- [ ] P6.21 Cancel stops the upload, SIMULATED IN DEV
- [ ] P6.22 One recording at a time: `One recording is already being opened.`; the first chip goes on, SIMULATED IN DEV
- [ ] P6.23 Hourly byte budgets per person and team: the `hour's share` sentences; chip removed, no Retry, SIMULATED IN DEV
- [ ] P6.24 API restart mid-job: `Solus restarted while it read this file. Open it again.`, SIMULATED IN DEV
- [ ] P6.25 Refused on a non-development API: `Recordings open on your own computer's Solus.`; chip removed, SIMULATED IN DEV
- [ ] P6.26 Project cap words: `This project holds 20 GiB of recordings, its limit.`, SIMULATED IN DEV

### P7 How SOL watches

- [ ] P7.1 `bench.look` live answers; no card, NEEDS REAL HARDWARE
- [ ] P7.2 Chip title `SOL looked N of 40 times · M model calls`, NEEDS REAL HARDWARE
- [ ] P7.3 `bench.watch`: `Watching · 0:29`, ends on its own, status read, NEEDS REAL HARDWARE
- [ ] P7.4 A warning finding triggers a look, NEEDS REAL HARDWARE
- [ ] P7.5 A look's finding: headline, strip, stills, `What SOL saw`, NEEDS REAL HARDWARE
- [ ] P7.6 A scene change triggers a look, NEEDS REAL HARDWARE
- [ ] P7.7 Looks stand back while SOL answers, NEEDS REAL HARDWARE
- [ ] P7.8 The 40-look cap and its words, SIMULATED IN DEV
- [ ] P7.9 Stopped line `SOL looked N times · M model calls`, NEEDS REAL HARDWARE
- [ ] P7.10 Look at a recording: frozen at 6 s, dark at 10 s, SIMULATED IN DEV
- [ ] P7.11 What an earlier look saw, no new look, NEEDS REAL HARDWARE
- [ ] P7.12 Recorded live video: looks with the decoder, the H.264 words without, NEEDS REAL HARDWARE
- [ ] P7.13 Guide in Settings: look answers, watch runs as usual, NEEDS REAL HARDWARE
- [ ] P7.13b `Show me how instead`: no watch starts; a tried start shows `bench.watch → unauthorized`; reads answer, SIMULATED IN DEV
- [ ] P7.14 Teammate's live look: the owner-only words, NEEDS REAL HARDWARE
- [ ] P7.15 No model calls on plain frames, NEEDS REAL HARDWARE

### P8 The twin and "Show on Live Bench"

- [ ] P8.1 CAD rows in `From the workspace`: name, `assembly`/`part`, `Add`; no body count; old rows gone, SIMULATED IN DEV
- [ ] P8.2 Search narrows the CAD rows, SIMULATED IN DEV
- [ ] P8.3 Add from the menu: no session; `Digital twin · <name>`, meta, footer `From your workspace · no CAD API calls from here`, SIMULATED IN DEV
- [ ] P8.4 The twin's picker row; `On the bench` in the menu, SIMULATED IN DEV
- [ ] P8.5 `<body>: design only`, `<body>: not on the bench`; no-twin line, SIMULATED IN DEV
- [ ] P8.6 CAD node panel: label, counts, Inside, `Show on Live Bench` and its line, SIMULATED IN DEV
- [ ] P8.7 Show adds the twin alone; nothing replaced; no hardware added, SIMULATED IN DEV
- [ ] P8.8 Same node not added twice; two nodes in one window, names joined, SIMULATED IN DEV
- [ ] P8.9 Take one root off: only it goes, SIMULATED IN DEV
- [ ] P8.10 Outline boxes, then `Preparing geometry`, then solid bodies by themselves within two minutes, SIMULATED IN DEV
- [ ] P8.11 `No stored geometry for this revision. Sync this node in the Workspace.`; nothing fetched, SIMULATED IN DEV
- [ ] P8.12 Size-limit box reasons, SIMULATED IN DEV
- [ ] P8.13 Revoked connection: drawn bodies stay; `The CAD connection was revoked.`, SIMULATED IN DEV
- [ ] P8.14 A linked part goes live; the twin appears on its own, NEEDS REAL HARDWARE
- [ ] P8.15 A stopped live body: `<body>: last data <n> s ago`, never grey, NEEDS REAL HARDWARE
- [ ] P8.16 The joint follows the position channel; binding labels, NEEDS REAL HARDWARE
- [ ] P8.17 Unmoved bodies with their reason, NEEDS REAL HARDWARE
- [ ] P8.18 No ghost and no `expected pose` during a routine, NEEDS REAL HARDWARE
- [ ] P8.19 Finding: red body with its `F` tag at the joint, NEEDS REAL HARDWARE
- [ ] P8.20 Focus chips only with two groups or more, SIMULATED IN DEV
- [ ] P8.21 `Joint zero` form words; no card, NEEDS REAL HARDWARE
- [ ] P8.22 Out-of-range zero: `zero out of range`, nothing sent, NEEDS REAL HARDWARE
- [ ] P8.23 Save zero, re-read, Clear; conflict and failure words, NEEDS REAL HARDWARE
- [ ] P8.24 `This part's calibration is kept in its repo.`, no Save, NEEDS REAL HARDWARE
- [ ] P8.25 A shown robot that cannot connect stays `Not connected` with `Connect`, NEEDS REAL HARDWARE
- [ ] P8.26 `Connect` posts once; Not now keeps it; Restart and listen connects, NEEDS REAL HARDWARE
- [ ] P8.27 The menu offers no unconnected robot, NEEDS REAL HARDWARE
- [ ] P8.28 A recorded session draws the CAD it ran against; `Driven by the recording`, NEEDS REAL HARDWARE
- [ ] P8.29 Bench closed: `Geometry is today's; this run has no pinned geometry.`, NEEDS REAL HARDWARE
- [ ] P8.30 `Link broken after sync: <name> is no longer in the CAD`, NEEDS REAL HARDWARE
- [ ] P8.31 Teammate: a hidden part's body reads `design only`, never named, NEEDS REAL HARDWARE
- [ ] P8.32 Another team sees no CAD row, SIMULATED IN DEV
- [ ] P8.33 `3D is not available on this computer.` (only on a computer without 3D; else skip), SIMULATED IN DEV
- [ ] P8.34 No CAD provider calls: the yearly count does not grow (or OWED), SIMULATED IN DEV

### P9 The Simulation node and tests

- [ ] P9.1 Add menu row `Simulation scenes and tests` and its line, SIMULATED IN DEV
- [ ] P9.2 Open selects the Simulation node, SIMULATED IN DEV
- [ ] P9.3 Panel head and sections in order, SIMULATED IN DEV
- [ ] P9.4 Simulators rows and the companion line, SIMULATED IN DEV
- [ ] P9.5 Scene files as text, no Run, SIMULATED IN DEV
- [ ] P9.6 Simulation models rows or the empty line, SIMULATED IN DEV
- [ ] P9.7 A model's Run: `Solus told SOL which scene you picked.`; world and session, SIMULATED IN DEV
- [ ] P9.8 `Run on Live Bench` and its lines, SIMULATED IN DEV
- [ ] P9.9 `No test yet. Ask SOL to save one.`; loading and failure lines, SIMULATED IN DEV
- [ ] P9.10 `Save this test` card: body, more, `Save test` / `Not now`, SIMULATED IN DEV
- [ ] P9.11 Every row of the test listed, SIMULATED IN DEV
- [ ] P9.12 Not now saves nothing, SIMULATED IN DEV
- [ ] P9.13 Save test: receipt; the test's row with `never run`, Run, Run on hardware, SIMULATED IN DEV
- [ ] P9.14 Same name replaces; last result cleared, SIMULATED IN DEV
- [ ] P9.15 Save refusals' sentences, SIMULATED IN DEV
- [ ] P9.16 Run in sim: session, `Test · <name>` recording, `running in sim`, buttons disabled, SIMULATED IN DEV
- [ ] P9.17 Verdict `passed <ago> · in sim`; recording stopped, SIMULATED IN DEV
- [ ] P9.18 No scheduled look during a test in sim, with the robot's camera streaming, NEEDS REAL HARDWARE (a camera)
- [ ] P9.19 Run by asking SOL, SIMULATED IN DEV
- [ ] P9.20 `This test is already running.`, SIMULATED IN DEV
- [ ] P9.21 A failing test on a rule the simulator raised: `failed <ago> · 1 finding · in sim` (or ➖ if none raised), SIMULATED IN DEV
- [ ] P9.22 `not judged · <why>` and `did not finish · in sim` words, SIMULATED IN DEV
- [ ] P9.23 `This test is running; save it again when it ends.`, SIMULATED IN DEV
- [ ] P9.24 A test saved again after a run reads `never run`, SIMULATED IN DEV
- [ ] P9.25 Rename in `.solus` › Tests, no card, SIMULATED IN DEV
- [ ] P9.26 Delete asks first (`Delete note` / `Keep`), no card; deleted while running: `Test not found.`, SIMULATED IN DEV
- [ ] P9.27 Teammate reads and edits; `a part you cannot see`, SIMULATED IN DEV
- [ ] P9.28 Teammate refused: `This test names a part you cannot see; it cannot run for you.`, SIMULATED IN DEV
- [ ] P9.29 Teammate runs only in their own world; the teammate-world words, SIMULATED IN DEV
- [ ] P9.30 Routines off: `Hardware routines are off on this Solus, so this test can run in sim only.`, SIMULATED IN DEV
- [ ] P9.31 Each start refusal's sentence; no card, nothing moves, NEEDS REAL HARDWARE
- [ ] P9.32 Start answers the routine call; the routine's own card; nothing moved yet, NEEDS REAL HARDWARE
- [ ] P9.33 Cancel: `not judged · the routine did not run while the test waited`, NEEDS REAL HARDWARE
- [ ] P9.34 Move the arm: running row, header Stop, `The routine ended: done. …`, `passed <ago> · on hardware`, NEEDS REAL HARDWARE
- [ ] P9.35 Stopped: `not judged · the routine stopped before it finished`, NEEDS REAL HARDWARE
- [ ] P9.36 Clamped: `limited by config` on the card; `not judged · the robot's limits changed the routine`, NEEDS REAL HARDWARE
- [ ] P9.37 Open warning refuses the routine; not started, NEEDS REAL HARDWARE
- [ ] P9.38 Undecided card ends not judged or `did not finish · on hardware`, NEEDS REAL HARDWARE
- [ ] P9.39 Teammate cannot run on another's robot, NEEDS REAL HARDWARE

### S Stopping while a routine moves

- [ ] S.1 `REC` shows for the routine's Run; pressing it: arm holds; one `stopped` turn; Run complete; session listens, NEEDS REAL HARDWARE
- [ ] S.2 Header `Stop`: arm holds; one `stopped` turn; Run complete; session listens, NEEDS REAL HARDWARE
- [ ] S.3 Running row's `Stop`: same as S.2, NEEDS REAL HARDWARE
- [ ] S.4 SOL `bench.stop_session`: routine first; `run_saved`; session ended, NEEDS REAL HARDWARE
- [ ] S.5 SOL `bench.record` stop: routine first; Run complete; session listens, NEEDS REAL HARDWARE
- [ ] S.6 Take the robot off: the question; Keep it; Take it off stops the routine first, NEEDS REAL HARDWARE
- [ ] S.7 SOL's stop and a take-off at once: exactly one `stopped` turn, one session end, NEEDS REAL HARDWARE
- [ ] S.8 Unplug: the routine ends by itself; arm keeps its last goal; reason recorded, NEEDS REAL HARDWARE
- [ ] S.9 A warning finding ends the routine `finding`; the next routine refused, NEEDS REAL HARDWARE

### D Permissions

- [ ] D.1 Teammate sees nothing of hardware outside the graph, NEEDS REAL HARDWARE
- [ ] D.2 The accepted findings residual recorded, not failed, SIMULATED IN DEV
- [ ] D.3 In the graph: listed, recordings readable, `A teammate's computer`, NEEDS REAL HARDWARE
- [ ] D.4 A teammate never stops or records your session, NEEDS REAL HARDWARE
- [ ] D.5 A teammate's Write it again is an unstored copy, SIMULATED IN DEV
- [ ] D.6 Out of the graph again: stream closed, `No longer available`, NEEDS REAL HARDWARE
- [ ] D.7 Hidden camera's look: `Only the person who added this camera can see what SOL saw.`, NEEDS REAL HARDWARE
- [ ] D.8 A recording's raw channels are the importer's: no Raw channels window for User B; own topic count, SIMULATED IN DEV
- [ ] D.9 Another team sees nothing; direct requests not found, SIMULATED IN DEV
- [ ] D.10 A viewer cannot open a recording: `Requires member role on this team`, SIMULATED IN DEV

### X Edge cases

- [ ] X.1 Unplug: greyed window, `last data …`, `Not connected`, window stays, NEEDS REAL HARDWARE
- [ ] X.2 Busy port: `<program> is using this port. Close it, then try again.` or `Something else is using <board>.`, NEEDS REAL HARDWARE
- [ ] X.3 One serial owner with the Hardware page, NEEDS REAL HARDWARE
- [ ] X.4 A fifth session refused: `This project already has as many sessions running as it can. Stop one first.`, SIMULATED IN DEV
- [ ] X.5 API down: `Reconnecting · last update N s ago`, nothing vanishes, SIMULATED IN DEV
- [ ] X.6 `The bench could not load its parts.` and Retry, SIMULATED IN DEV
- [ ] X.7 `Findings unavailable` and Retry; no `in range`, SIMULATED IN DEV
- [ ] X.8 Sign-out keeps nothing; cameras stop, SIMULATED IN DEV
- [ ] X.9 Hostile names print as text, SIMULATED IN DEV
- [ ] X.10 `The bench is full. Take something off first.` at the 65th item (may be skipped), SIMULATED IN DEV
- [ ] X.11 Double press of Record starts one recording, NEEDS REAL HARDWARE
- [ ] X.12 Bad cadence: not reachable, SIMULATED IN DEV
- [ ] X.13 A cut-short file is refused or cut, no crash, SIMULATED IN DEV
- [ ] X.14 Leaving with the restart dialog open counts as Not now, NEEDS REAL HARDWARE

### Y Cross-feature

- [ ] Y.1 Hardware page unchanged but for the two stated changes, SIMULATED IN DEV
- [ ] Y.2 `Onboard new hardware` opens Hardware, SIMULATED IN DEV
- [ ] Y.3 "Connect a device…" opens the bench's add menu, SIMULATED IN DEV
- [ ] Y.4 Widgets view from the Workspace's Live Bench card, SIMULATED IN DEV
- [ ] Y.5 Sidebar on other screens unchanged, SIMULATED IN DEV
- [ ] Y.6 Explain and Propose a fix go to the sidebar; `SOL answered in the sidebar.`, SIMULATED IN DEV
- [ ] Y.7 No header Stop without a routine, SIMULATED IN DEV
- [ ] Y.8 A lone part's recordings follow it into and out of the graph, SIMULATED IN DEV
- [ ] Y.9 Rail camera dot, NEEDS REAL HARDWARE

### Z Owed (record, do not pass)

- [ ] Z.1 Streaming rows of P1 to P4 on a board that prints, NEEDS REAL HARDWARE (OWED)
- [ ] Z.2 P5, P5C and live P7 on a real camera, on each platform, NEEDS REAL HARDWARE (OWED)
- [ ] Z.3 P6 and P7 walked end to end; looks on a real vision provider, SIMULATED IN DEV (OWED)
- [ ] Z.4 Lidar beyond a recording, NEEDS REAL HARDWARE (OWED)
- [ ] Z.5 Teammate rows on hidden cameras, SIMULATED IN DEV (OWED)
- [ ] Z.6 Design states 4 to 6, NEEDS REAL HARDWARE (OWED)
- [ ] Z.7 Gap finding's length, SIMULATED IN DEV (known gap)
- [ ] Z.8 Robot Add offered with its board not connected, SIMULATED IN DEV (known gap)
- [ ] Z.9 Hand-assigned bus row gets no packets, NEEDS REAL HARDWARE (known gap)
- [ ] Z.10 Decoder program on the API image, SIMULATED IN DEV (OWED)
- [ ] Z.11 Model calls on a real provider, SIMULATED IN DEV (OWED)
- [ ] Z.13 Scalar window names no band numbers and no source, NEEDS REAL HARDWARE (known gap)
- [ ] Z.14 Guide-turn refusal shows only `<tool> → unauthorized`, SIMULATED IN DEV (known gap)
- [ ] Z.15 Viewer offered `MCAP file or ROS bag`, refused at upload, SIMULATED IN DEV (known gap)
- [ ] Z.16 A refused upload forgets its file, SIMULATED IN DEV (known gap)
- [ ] Z.17 P8 live rows, P9 hardware rows and section S on a real arm, NEEDS REAL HARDWARE (OWED)
- [ ] Z.18 CAD provider's own call count unchanged by the twin, SIMULATED IN DEV (OWED)
- [ ] Z.19 Section S's narrow windows, NEEDS REAL HARDWARE (known gap)
- [ ] Z.20 The 5 s looks during a test on hardware, through the tester's camera, NEEDS REAL HARDWARE (OWED)
- [ ] Z.21 Twin size-limit boxes and the no-WebGL line, SIMULATED IN DEV (OWED)
- [ ] Z.22 The ghost on a part that sends a commanded position, NEEDS REAL HARDWARE (OWED)
- [ ] Z.23 A failing sim test raised by the simulator itself, SIMULATED IN DEV (OWED)
- [ ] Z.24 A routine Run's end reason is not shown on screen, NEEDS REAL HARDWARE (not in this build)
- [ ] Z.25 Two clients closing one session at once, NEEDS REAL HARDWARE (OWED)
- [ ] Z.26 A teammate cannot stop another's routine Run from the app, NEEDS REAL HARDWARE (not in this build)

---

## Report back

For each section, give the count of ✅, ❌ and ➖ rows. Attach your notes for every ❌, every row whose words are SOL's own, and every row where the words you saw differ from this file. List every OWED row you could not run, and say why.
