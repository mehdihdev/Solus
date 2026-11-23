# Cowork QA: Robot onboarding (SOLUSDEV-326)

**Status:** FINAL for the P10 handoff (2026-11-22). Every hardware row was SIMULATED IN DEV or needs real hardware; see `COMPLETION_SOLUSDEV-326-robot-onboarding.md`, "Whole ticket", section 11.
**Who runs it:** a tester with the running app, this file, and nothing else.
**Governing docs (read-only for you):** `docs/wireflows/hardware-onboarding.md`, `docs/wireflows/workspace.md` (Physical Robot, B4), `docs/api/hardware.md`, `docs/contracts/action-gate.md`.

This file tests the whole robot onboarding feature: the Hardware page and its one card slot (P1), SOL's plug-in cards (P2), the parts list and the graph (P3 and P4), the read/edit/compile/flash chain on a Nano (P5), a robot computer over SSH (P6), a serial servo bus with guided steps, calibration and cameras (P7), motion routines and the Stop controls (P8), and a board designed in KiCad (P9).

Read the **Ground rules** and **Tags** before you start. They decide what a pass means.

---

## Ground rules for the tester

1. **Propose, never assert.** SOL proposes on a card. You answer on the card. Nothing joins the graph, moves a motor, writes a file, restarts a service or flashes a board until you press the primary button on a card that says so. If something happened without your press, that is a **fail**.
2. **Every card's words are SOL's own, written at run time.** Only the start card, the expired card, the working line and the idle line are fixed text. Where this file quotes SOL's card title, a close paraphrase is acceptable; a different action, a different target, or a missing consequence line is a fail.
3. **Names are text.** Every device, part, file and robot name is printed as plain text. Hostile names are tested in section X.
4. **Record what you see.** For any row with exact quoted words, copy the words you actually saw into your notes. Do not "fix" them.
5. **Stop means stop.** If a row says the arm is moving, press Stop (the card's Stop or the Live Bench header Stop). Keep a hand on the arm during every motion row.

### Tags

Each checklist row ends in one tag. Only the tags below exist.

- **NEEDS REAL HARDWARE**: the row needs a physical board, USB adapter, serial servo arm, camera, or a real login to a robot computer. Nothing in the P10 run exercised this row against real hardware. You must run it with the real thing.
- **SIMULATED IN DEV**: during development this row was proven only by fixtures, simulators, fake runners or jsdom tests. The in-app look and the real end-to-end behaviour are still owed. You still walk the row in the app, and a pass means what you see in the app.

A row tagged NEEDS REAL HARDWARE is not a pass until you have run it on real hardware. Rows marked **OWED** in section Z are known gaps. Do not mark them pass.

---

## Required setup state

### Accounts and team

- **User A**: an account on **Team 1** (the tester's own account, owner or admin).
- **User B**: a second account, a **teammate** on Team 1 (member role). Used for the teammate checks in section D.
- **User C**: an account on **Team 2**, with its own project. Used for the other-team checks in section D.
- Each team has one project. Call the Team 1 project **Rover project**.

### Services

1. **Postgres and Redis** up (`make db-up`).
2. **Database** for the robot onboarding work is `solus_onboarding` (set `SOLUS_DATABASE_URL` to point at it). Migrate it to head: `cd packages/api && uv run alembic upgrade head`.
3. **Local API runner**: start it with `make dev-api` from the repo root. It listens on `127.0.0.1:8000`. Keep this terminal open.
4. **Environment values**, set in the API runner's environment (not in the desktop shell):
   - `SOLUS_HARDWARE_BUS_WRITES=1` is **required** for the bus, guided-step, calibration, motion routine and flash flows (sections F, H and I). Without it those tools are not registered and SOL says so.
   - `SOLUS_DEV_SIMULATED_ARM=true` adds the **Simulated arm** (section S) with no arm on the desk. Dev only: `SOLUS_APP_ENV` must not be `production`, and the local runner must be running. Restart the API after setting it.
   - `SOLUS_DATABASE_URL` points at `solus_onboarding`.
   - Set `fs.inotify.max_user_watches=524288` on the machine that runs the desktop dev server (`sudo sysctl fs.inotify.max_user_watches=524288`).
5. **MCP forks**: run `make mcp-forks` once. The code fork (Arduino flash and read-chip) needs it. Without it, section F shows the honest "not installed" state and you record that as an owed check.
6. **Companion**: the desktop app starts the companion for local hardware. Set `SOLUS_COMPANION_DEV_CMD` to the companion dev command your environment documents (see `apps/desktop/docs/companion-packaging.md`). The companion must be running (the app shows it in the process strip).
7. **Desktop**: `pnpm --filter @solus/desktop dev`. Sign in as User A and open the Rover project.

### Hardware and local files

- **Arduino Nano** (CH340 USB bridge, USB id `1a86:7523`, no serial number). Used in sections C, F, and X. Plug it into a USB port. Note which port you used.
- **A second Nano or any Arduino-class board**: optional, for the "identical boards" row in section K.
- **SO-101 servo arm** on a **CH343** USB-serial adapter (STS3215 servos, IDs 1 to 6). Needed for sections H and I. Nothing else may hold its serial port: close any teleop or bench script first. A busy port reads as silence and the app reports "no protocol found", not an error.
- **USB camera**: optional, for section H (cameras).
- **STM32 board** (ST USB ids `0483:5740` or `0483:DF11`), optional, for section K. Without a real board, K7 and K8 are owed.
- **Localhost sshd** for section G, on port 22 of this computer (or any robot computer you can log into). Create an **ordinary user** account (not root) for the tester, put the tester's public key in its `authorized_keys`, and confirm `ssh <user>@127.0.0.1` logs in with the key. Do not use root.
- **Linked local folder** (Add > local folder in the desktop app). It must contain:
  - an Arduino sketch `nano_sensors/nano_sensors.ino` that prints one line per sensor on serial at 115200,
  - a sketch `NanoSixChannels/NanoSixChannels.ino` that prints six named channel lines,
  - a KiCad project (`motor_driver.kicad_pro`, with `motor_driver.net`) and a firmware file `fw/motor_driver` (`.ino` or `.c`) that routes PB1 in code but PB0 in the schematic (for the firmware-mismatch row in K).
- **Simulated arm** (no hardware): one device, "Simulated arm", ref `usb:SIM-ARM-1`, six servos with IDs 1 to 6, when setup item 4 sets `SOLUS_DEV_SIMULATED_ARM=true`. Walk section S on it before sections H and I.
- **A teammate card**: none. Teammates see nothing about your hardware until you add it to the graph. Section D checks that.

### Desktop build

- Use a dev build of the desktop app that includes the robot onboarding work (`apps/desktop`). The Hardware page is in the rail, between Workspace and Live Bench.
- **SOL modes**: Settings has two SOL modes, **Guide** and **Expert**. Section I and K use both. Start in **Expert** unless a row says otherwise.

---

## Section P1. The Hardware page and its one card slot

Walk these first. They need no hardware.

**P1.1** Click the **Hardware** icon in the rail (tooltip "Hardware"), between Workspace and Live Bench.

- _Expected:_ the page opens. Header "Hardware" (20 px, bold). Under it the line "Robot parts Solus knows about, and whether each one is connected." On the right, a ghost button "+ Add hardware". The page has no second top bar.
- Tag: SIMULATED IN DEV

**P1.2** With no devices plugged in and no parts, read the card slot (the box under the header).

- _Expected:_ the start card: title "Plug in your hardware", one button "Connect a robot computer". Under the slot, "Done so far:" with nothing after it (a 30 px row). Below, "Robot parts · 0", the column headers (Part, What it is, Robot, In workspace graph, Status), and the empty box "No robot parts yet".
- Tag: SIMULATED IN DEV

**P1.3** Press **Connect a robot computer**.

- _Expected:_ the start card leaves. A sentence goes to SOL in the sidebar (a bubble from you). SOL answers. The slot shows SOL's card or the working line. The start card does not come back while SOL's turn runs.
- Tag: SIMULATED IN DEV

**P1.4** Press the rail to go to Workspace, then back to Hardware.

- _Expected:_ the page is the same: header, card slot, list. The slot re-reads its open card (no duplicate cards).
- Tag: SIMULATED IN DEV

**P1.5** Open the SOL sidebar with **Ctrl J** (Linux) or **⌘J** (macOS).

- _Expected:_ the sidebar docks on the right, tagged **HARDWARE**. It does not cover the page's buttons. The page gets the room that is left. Press the shortcut again: the sidebar closes and the page still shows the slot.
- Tag: SIMULATED IN DEV

**P1.6** Resize the window below 1100 px wide, then below 900 px.

- _Expected:_ under 1100 px the Robot column moves into the Part cell as a second line. Under 900 px the column headers go and each row is two lines. Nothing overlaps. The card slot keeps its 132 px height.
- Tag: SIMULATED IN DEV

- Tag: SIMULATED IN DEV

**P1.8** Press **+ Add hardware**.

- _Expected:_ the "Not now" list is cleared, and the start card comes back in the slot. Any plugged-in device with no robot is announced to SOL again.
- Tag: NEEDS REAL HARDWARE (needs the Nano plugged in for the announcement part)

---

## Section P2. Plug in: one card, nothing else

Needs the **Arduino Nano** (CH340, `1a86:7523`).

**P2.1** With the Hardware page open and the sidebar open, plug in the Nano.

- _Expected:_ after about 2 seconds the page's card slot shows the **working line**: a pulsing dot and "Identifying <device>" with seconds counting. Then exactly **one** card appears in the slot: an **offer** (accent edge, no kicker) that names the Nano. The sidebar shows SOL's words as a quiet system line (not your bubble).
- Tag: NEEDS REAL HARDWARE

**P2.2** Count the cards in the slot and the sidebar thread.

- _Expected:_ one card for the Nano. No second card, no duplicate row in the list. The sidebar thread shows the plug-in as a system line, not a card.
- Tag: NEEDS REAL HARDWARE

**P2.3** Read the card's buttons.

- _Expected:_ two buttons, the primary and "Not now". Nothing has been written. The Robot parts list still has no Nano row.
- Tag: NEEDS REAL HARDWARE

**P2.4** Close the Hardware page (open Workspace), unplug the Nano, and plug it in again.

- _Expected:_ a toast appears: "Something was plugged in" with the line "Open Hardware to see it." and the action **Open Hardware**. No SOL turn starts while the page is closed.
- Tag: NEEDS REAL HARDWARE

**P2.5** Press **Open Hardware** in the toast.

- _Expected:_ the page opens and the same single offer card is in the slot. Opening it does not announce the Nano again.
- Tag: NEEDS REAL HARDWARE

**P2.6** Unplug the Nano while its offer card is open.

- _Expected:_ the card stays until you answer it or another card opens. Replugging it is a new arrival and the card can come back once.
- Tag: NEEDS REAL HARDWARE

---

## Section P3. Not now, add to the list, add to the graph, remove

Needs the Nano. Some rows also need a restart of the app.

**P3.1** On the Nano's offer card, press **Not now**.

- _Expected:_ the card leaves with a fade. The Nano is not added to Robot parts. No SOL turn adds it. "Done so far" does not change.
- Tag: NEEDS REAL HARDWARE

**P3.2** Unplug the Nano and plug it in again.

- _Expected:_ no card and no toast. A device you waved off with "Not now" is not an offer and is never announced again.
- Tag: NEEDS REAL HARDWARE

**P3.3** Quit the desktop app completely, start it again, sign in, open the Rover project and the Hardware page. Keep the Nano plugged in.

- _Expected:_ still no card for the Nano. The "Not now" survived the restart.
- Tag: NEEDS REAL HARDWARE

**P3.4** Press **+ Add hardware**.

- _Expected:_ the Nano's offer card comes back (SOL is told again after about 2 seconds). Its buttons are the same.
- Tag: NEEDS REAL HARDWARE

**P3.5** Press **Add** on that offer.

- _Expected:_ the card shows a receipt in "Done so far" (for example "Nano added"). The Robot parts list shows a row for the Nano under **Not on a robot · 1**, with **Status** "Connected" (a filled green dot) and the In workspace graph column reading **not yet** with an **Add** text button.
- Tag: NEEDS REAL HARDWARE

**P3.6** Press **Add** in the In workspace graph column of the Nano's row.

- _Expected:_ the word changes to **in graph**, and the button on the row now reads **Remove**. The row stays. Nothing else is asked.
- Tag: SIMULATED IN DEV

**P3.7** Open the Workspace canvas.

- _Expected:_ the Nano now has a card on the canvas (it is in the graph), and the page's "Not on a robot" group still lists it.
- Tag: SIMULATED IN DEV

**P3.8** Press **Remove** in the In workspace graph column of the Nano's row.

- _Expected:_ no card appears. The canvas card goes. The word changes to **not yet**, the button reads **Add** again, and the row stays under **Not on a robot** with Status "Connected" while the Nano is plugged in.
- Tag: SIMULATED IN DEV

**P3.9** Unplug the Nano and watch its row.

- _Expected:_ Status changes to **Last seen just now** (a filled grey dot) within a moment, then **Last seen <n> minutes ago** as the minutes pass. It does not show "Not connected" while the app remembers it.
- Tag: NEEDS REAL HARDWARE

**P3.10** Sign in as User B (a teammate, member role). Open the Rover project's Hardware page. Find the Nano's row (in the graph, onboarded by you) and press its **Remove**.

- _Expected:_ refused with no card. The line under the table reads "Only the person who onboarded this hardware can take it out of the graph." The Nano stays in the graph. Sign back in as User A.
- Tag: SIMULATED IN DEV

---

## Section P4. Robot card, the robot panel (B1), and the side panel

Needs the parts from section P3 or a robot made by SOL. A robot is created by SOL's add-parts card when a manual robot exists. If your build has no robot yet, ask SOL in the sidebar: "Add these parts to a robot called Rover arm." Approve the card.

**P4.1** Open a robot in the Workspace (double-click its card on the canvas).

- _Expected:_ the robot panel (design B1). Its name with a **Rename** control. Chips for **Robot** and its status. A line "robot · N parts · M brains". Sections: **Parts**, **Config**, **Calibration**, **Live Bench**, **In this workspace**, then the two-step **Delete robot** last.
- Tag: SIMULATED IN DEV

**P4.2** Check the panel for unassigned parts or an **Attach** control.

- _Expected:_ neither is there. Lone parts live on the Hardware page under "Not on a robot". Attaching one to a robot is SOL's job (its card).
- Tag: SIMULATED IN DEV

**P4.3** Press **Show on Live Bench** in the robot panel.

- _Expected:_ Live Bench opens with the robot as the shared focus.
- Tag: SIMULATED IN DEV

**P4.4** Open the robot as wired (the four columns: robot, brains, endpoints and buses, parts).

- _Expected:_ a board that is both an upstream device and a downstream brain appears once. Missing facts say "unknown", never a guessed value.
- Tag: SIMULATED IN DEV

**P4.5** For a robot that records who onboarded it, look for **In this workspace**.

- _Expected:_ the text "Removing it from the graph keeps it in your hardware connections." and the button **Remove from graph**. Press it.
- _Expected after press:_ the panel closes, the robot and its parts leave the canvas, and the Hardware page lists them again (not yet).
- Tag: SIMULATED IN DEV

**P4.6** Look at canvas cards for board parts.

- _Expected:_ a board part's card carries a **brain** badge (B5).
- Tag: SIMULATED IN DEV

**P4.7** Select a board part on the canvas.

- _Expected:_ the B4 side panel (see section K).
- Tag: SIMULATED IN DEV

---

## Section D. Teammates, other teams, and permission boundaries

Uses User A (onboarder), User B (teammate, same team), and User C (other team).

**D.1** As User A, add the Nano (P3.5) but do **not** add it to the graph. Then sign in as **User B** and open the Rover project's Hardware page.

- _Expected:_ User B sees **no row** for the Nano, no card, and no trace of it in the canvas, the sidebar, search, Live Bench or SOL.
- Tag: SIMULATED IN DEV

**D.2** As User A, add the Nano to the graph (P3.6). Sign in as User B and open the canvas.

- _Expected:_ User B now sees the Nano's card and its robot, for everyone on the team.
- Tag: SIMULATED IN DEV

**D.3** As User B, open the Hardware page and try to remove the robot from the graph (P4.5 on a robot User A onboarded).

- _Expected:_ a refusal is shown, in the server's own words. Record the exact words you see. The robot stays on the canvas.
- Tag: SIMULATED IN DEV

**D.4** As User B, ask SOL to move a motor on a robot User A onboarded (see section H or I for the request).

- _Expected:_ refused with the words **"Only the person who added it can change its motors."** Nothing is written.
- Tag: NEEDS REAL HARDWARE

**D.5** As **User C** (other team), open the Rover project URL or search for the Nano.

- _Expected:_ no hardware from Team 1 is visible. A direct request for a Team 1 robot returns a not-found answer (404 "not_found"). Nothing in the page or the sidebar names a Team 1 device.
- Tag: SIMULATED IN DEV

**D.6** As User C, ask SOL to read a Team 1 robot's findings (if you can get its id).

- _Expected:_ not found. No finding text from Team 1 appears.
- Tag: SIMULATED IN DEV

---

## Section C. Read chip, edit, compile, flash (the Nano firmware chain)

Needs the Nano, `make mcp-forks` done, `SOL` in its Do (Expert) mode, and the **linked local folder** from the setup.

Each step is its own card. SOL sends them in turn. You approve each one.

**C.1** Ask SOL in the sidebar: "Read the chip on my Nano."

- _Expected:_ the Nano's approval card "Approve: check which firmware the board runs" appears in the slot (the chip read). Its body says it reads the chip's signature and flash. Primary and Cancel.
- Tag: NEEDS REAL HARDWARE

**C.2** Press the primary.

- _Expected:_ the card shows its status line (the newest output line, text only, up to 120 characters). Then it ends. The receipt reads **"Read the chip of <board>"** in "Done so far". The chip is reported as unknown build unless the board matches a known one.
- Tag: NEEDS REAL HARDWARE

**C.3** Ask SOL: "Change the Nano sketch to blink the LED faster, and show me the change."

- _Expected:_ an **edit** card "Edit `<file>`" with the primary Save the edit. Its body names the file, the line count and the size. Press **more**: every changed row appears as "before → after", in a bounded area that scrolls inside.
- Tag: NEEDS REAL HARDWARE

**C.4** Edit a value in the edit card's field before pressing Save.

- _Expected:_ the primary does not write the file. It posts your edited text as the answer. SOL continues from that answer; the line in the thread reads "Edited: <field label> — <new value>". Nothing is approved, so no receipt appears.
- Tag: NEEDS REAL HARDWARE

**C.5** On the next card, "Compile `<sketch>` for the Nano", press **Compile**.

- _Expected:_ the card shows its status line while the compile runs. The receipt is the compile result. Nothing on the board changes.
- Tag: NEEDS REAL HARDWARE

**C.6** The flash card, "Approve: flash `<sketch>`", has an amber approval look ("APPROVAL · THIS CHANGES THE HARDWARE"). Read the rows under **more**: the commit, the size and the saved firmware. Press **Approve**.

- _Expected:_ the button reads "Approved" for 600 ms. The status line shows the upload output. The receipt is the flash's own line in "Done so far" (record its words). The board resets and runs the new sketch.
- Tag: NEEDS REAL HARDWARE

**C.7** Look at the flash-history entry (ask SOL: "What did I flash to the Nano?").

- _Expected:_ SOL lists the flash with its time and sketch. It does not show any token or secret.
- Tag: SIMULATED IN DEV

**C.8** Use the **NanoSixChannels** sketch in the linked folder: flash it and open Live Bench on the Nano.

- _Expected:_ six named channels appear on the Live Bench with units, from the lines the sketch prints. No channel is invented.
- Tag: NEEDS REAL HARDWARE

**C.9** Press **Cancel** on the flash card instead of Approve.

- _Expected:_ the card leaves. The board is not flashed. No receipt. SOL continues.
- Tag: NEEDS REAL HARDWARE

**C.10** Guide mode: switch SOL to **Guide** (Settings), then ask "Flash the Nano now."

- _Expected:_ refused, not a card. The sentence reads "hardware.flash… changes the connected tool. Guide mode can explain the change: this turn only explains, so describe the change and its steps instead of running it. Actions needing approval still ask." (The tool name is the one SOL used.) Nothing is flashed.
- Tag: SIMULATED IN DEV

---

## Section B. Busy port and the Nano's serial port

**B.1** Open a terminal and hold the Nano's port: `screen /dev/ttyUSB0 115200` (use your port). Leave it open.

- _Expected:_ the terminal shows the Nano's output. Nothing else is said yet.
- Tag: NEEDS REAL HARDWARE

**B.2** With the port held, unplug and plug the Nano so the app inspects it, or ask SOL: "Read the chip on the Nano."

- _Expected:_ the app reports the device as **busy**: a Problem card (kicker "PROBLEM", red edge) for the Nano. It does not show a chip result. The sidebar says the device is busy. The words name the holder when Solus can see it: with `screen` open as your own user, the card reads "screen is using this port. Close it, then try again." When the holder cannot be named, it reads "Another program is using this port. Close it (for example a serial monitor), then try again." Record the words you see.
- Tag: NEEDS REAL HARDWARE

**B.3** Close the terminal (`Ctrl A` then `K` in screen, then confirm). Ask SOL again.

- _Expected:_ the Nano is read normally. The Problem card leaves when you answer it or the next card opens.
- Tag: NEEDS REAL HARDWARE

**B.4** With the port still held and the busy card showing (titled "This port is busy", with **Try again** and **Not now**), press **Try again**.

- _Expected:_ Solus listens again without asking to restart anything. The port is still busy, so SOL is told so; SOL then calls `hardware.port_busy` again and a fresh "This port is busy" card appears (the next card, not an instant repeat). The busy words match the first card. No crash, no spinner that does not end. Press **Not now** on the fresh card: it leaves and nothing is written.
- Tag: NEEDS REAL HARDWARE
- Tag: NEEDS REAL HARDWARE

---

## Section G. A robot computer over SSH

Needs the **localhost sshd** (or a real robot computer) with an ordinary user and your public key. Never use root. Do not use the sshd's root login.

**G.1** Ask SOL: "Find robot computers on my network."

- _Expected:_ SOL lists what it found (names and addresses). It contacts nothing yet. No card appears.
- Tag: NEEDS REAL HARDWARE

**G.2** Ask SOL: "Connect to the computer at 127.0.0.1 as <your user>, and make it part of the Rover robot."

- _Expected:_ a card **"Approve: trust and pin"** shows the key's fingerprint, the computer, and the robot (new, only you). Primary and Cancel. Its body names the robot. Press **more** if you need to see the whole key.
- Tag: NEEDS REAL HARDWARE

**G.3** Press **Approve**.

- _Expected:_ the robot computer is connected. Robot parts shows it with Status **Connected**. Nothing else is written.
- Tag: NEEDS REAL HARDWARE

**G.4** Ask SOL: "Survey that computer."

- _Expected:_ no card (reads never park a card). SOL reports the computer's facts: its services, serial devices, ROS nodes and topics if any, and the clock with the method it used. Survey results stay hidden until the computer is added to the graph.
- Tag: NEEDS REAL HARDWARE

**G.5** Ask SOL: "Install the Solus agent on that computer."

- _Expected:_ a card **"Approve: install the Solus agent"** names the file `~/.solus/agent/<sha256>.pyz` by its digest and size, and "Runs as `<your user>`, over SSH". Approve it. The agent is installed and answers its handshake.
- Tag: NEEDS REAL HARDWARE

**G.6** Ask SOL: "Let SOL read the folder `/home/<your user>/robot`."

- _Expected:_ a card **"Approve: let SOL read a folder"** names the folder. Approve it (after creating the folder). Then SOL reads a file from it on request (no card).
- Tag: NEEDS REAL HARDWARE

**G.7** Ask SOL: "Let SOL read the folder `/`" (the root) or your home folder.

- _Expected:_ refused: "That is the computer's root or a home folder. Nothing was parked."
- Tag: NEEDS REAL HARDWARE

**G.8** Ask SOL: "Write a test note into `robot/note.txt` on that computer."

- _Expected:_ an approval card for the write. Its rows show the before and after text. Approve it. The file is written, and a backup of the old file is kept.
- Tag: NEEDS REAL HARDWARE

**G.9** Ask SOL: "Restart the user service `<test-unit>` on that computer." (Create a small user unit first.)

- _Expected:_ an approval card **"Approve: restart a service"** with the line "This can move hardware." Approve it. SOL reports the unit's state afterwards.
- Tag: NEEDS REAL HARDWARE

**G.10 Refused key.** Remove your public key from the sshd user's `authorized_keys`, then ask SOL to connect to that computer again.

- _Expected:_ a Problem card **"Your key was refused"** shows one line you copy into a terminal: an `ssh-copy-id -o UserKnownHostsFile=… -o HostKeyAlias=… -p <port> <user>@<address>` command. Solus never runs it. Copy it, run it in a terminal, and enter the password when asked. Then press **Try again** on the card.
- _Expected after Try again:_ the computer connects.
- Tag: NEEDS REAL HARDWARE

**G.11 Changed host key.** Regenerate the sshd host key (`sudo ssh-keygen -A` on the test machine, then restart sshd). Ask SOL to connect to the same address.

- _Expected:_ a card **"Approve: trust and pin"** that shows the key now and the key the pin had at that address. Approving pins the new key; the old brain stays, offline. Refusing changes nothing.
- Tag: NEEDS REAL HARDWARE

**G.12 Saved pin disagrees.** For an already connected computer, ask SOL to connect with a different host id. Expected words: "The saved pin for this computer disagrees with the key it offers, so Solus stopped. Nothing changed."

- Tag: SIMULATED IN DEV

**G.13 Unreadable pin file.** Stop the API, corrupt `~/.solus/ssh/known_hosts` (put garbage text in it, keep a copy), start the API, and ask SOL to connect.

- _Expected:_ a Problem card **"Saved host keys are unreadable"** with **Try again**. Solus never repairs the file. Restore your copy after the row.
- Tag: SIMULATED IN DEV

**G.14 Rate limit on scans.** Ask SOL to scan for host keys about 7 times within one minute.

- _Expected:_ after the sixth, the reply is "Too many host-key scans just now. Wait a minute and ask again."
- Tag: SIMULATED IN DEV

**G.15 Root.** Ask SOL to connect as `root`.

- _Expected:_ "Solus does not act as root on a robot computer: connect as an ordinary user."
- Tag: NEEDS REAL HARDWARE

---

## Section S. The simulated arm (walk this first)

Needs `SOLUS_DEV_SIMULATED_ARM=true` in the API runner's environment, outside production, with the local runner loaded (setup item 4). The device list shows one more device, **Simulated arm**, ref `usb:SIM-ARM-1`, six servos (IDs 1 to 6). Walk S.1 to S.4 on this arm before sections H and I, and walk them on the real arm later.

**S.1 It is listed.** Restart the API, then open the Hardware page.

- _Expected:_ one device, "Simulated arm" (ref `usb:SIM-ARM-1`). No other arm is listed because of it.
- Tag: SIMULATED IN DEV

**S.2 Step card.** Ask SOL for a guided step on the simulated arm (the bus check in section H).

- _Expected:_ the step card's Device row reads "Simulated arm". Nothing moves until you approve.
- Tag: SIMULATED IN DEV

**S.3 Calibration range.** Walk the calibration to its range step. Move no servo by hand.

- _Expected:_ the range is recorded as degenerate. That is expected on the simulator, not a bug: record the words. The save card's body reads "on Simulated arm".
- Tag: SIMULATED IN DEV

**S.4 Motion card.** Connect the simulated arm on Live Bench. Ask SOL: "Move shoulder_pan each joint 5 degrees and back." Approve, then press Stop on the running row.

- _Expected:_ the approval card's body names the device: "<robot> (Simulated arm): ...". The running row, its status line and Stop behave as in section I. The arm moves, and Stop holds it.
- Tag: SIMULATED IN DEV

**S.5 Bus write card.** Ask SOL for a bus write on the simulated arm (section H).

- _Expected:_ its device line reads "Simulated arm".
- Tag: SIMULATED IN DEV

**S.6 Never in production.** Start the API with `SOLUS_APP_ENV=production` and the setting still on.

- _Expected:_ the device list has no Simulated arm.
- Tag: SIMULATED IN DEV

---

## Section H. The servo bus: IDs, guided steps, calibration, LeRobot file, cameras

Needs the **SO-101 arm on a CH343 adapter**, `SOLUS_HARDWARE_BUS_WRITES=1`, and the arm **on a stand with the arm held up by you**. Torque-off steps make the arm go limp and it can fall. Keep one hand on it through every torque row.

Important: the step cards were never walked in the running app (owed, see section Z). Steps here are the intended flow from the docs.

**H.1** Plug the CH343 adapter into this computer. Close any other program holding its port. Ask SOL: "Set the motor IDs on my arm, six motors."

- _Expected:_ a plan card **"Approve: set 6 motor IDs"** (approval look). Press **more** to see every step and every write. Approve / Cancel.
- Tag: NEEDS REAL HARDWARE

**H.2** If the app does not know the motor names, expect the Problem card **"Name the motors on this bus"** with the field **Motor names and IDs**. The primary is disabled while the field is empty. Type the six names, press the primary.

- _Expected:_ the card leaves and the plan continues. Your typed names are the answer; nothing was approved by the typing.
- Tag: NEEDS REAL HARDWARE

**H.3** Approve the plan. Read the first **Step card**.

- _Expected:_ a Step card with the kicker **YOUR STEP** (blue edge). Its body includes "Writes ID 6 to this motor's memory." (the highest ID first). The primary reads **"Set it to ID 6"**. The secondary is **Stop**.
- Tag: NEEDS REAL HARDWARE

**H.4** Press **Set it to ID 6**.

- _Expected:_ the next Step card appears (IDs go highest first: 6, then 5, and so on). The progress bar moves to the next count. The status line updates once a second.
- Tag: NEEDS REAL HARDWARE

**H.5** While a Step card is open, unplug the CH343 adapter.

- _Expected:_ the status line reads that the step is not ok and the primary is disabled. Nothing else is written. Plug the adapter back and press Stop.
- Tag: NEEDS REAL HARDWARE

**H.6** Press **Stop** on a Step card.

- _Expected:_ the steps end at once. The adapter is free (you can run the next command). If a torque-off write already ran, the line **"The arm is now limp: support it."** appears as the last receipt. SOL is resumed once the steps end, not after each one.
- Tag: NEEDS REAL HARDWARE

**H.7 Torque off (with the arm held).** Ask SOL: "Turn the torque off on my arm for calibration."

- _Expected:_ a Step card with the body "Turns torque off on 6 motors: the arm goes limp and can fall; hold it." and the primary **"Turn torque off"**. Hold the arm, then press it.
- Tag: NEEDS REAL HARDWARE

**H.8 Calibrate.** Move each joint through its range by hand when SOL asks. Press the step's primary after each.

- _Expected:_ the step cards advance. At the end: a save card **"Approve: save this calibration"** with one row per joint (offset and range). Buttons **Save** and **Redo**.
- Tag: NEEDS REAL HARDWARE

**H.9** Press **Redo** on the save card.

- _Expected:_ the card is rejected. SOL can run the steps again. Nothing is saved.
- Tag: NEEDS REAL HARDWARE

**H.10** Press **Save** on a second run.

- _Expected:_ the calibration is saved for the arm. The receipt reads "calibration readings taken". The Calibration section of the robot panel shows the joints.
- Tag: NEEDS REAL HARDWARE

**H.11 LeRobot file.** After the save, ask SOL: "Write the LeRobot calibration file for the arm."

- _Expected:_ a **machine.write_file** card shows the whole file text and one row saying whether the text is exactly what Solus composed. Approve it. The file is written only to the path shown.
- Tag: SIMULATED IN DEV (the file composition and write are tested; the arm's calibration values need the real arm)

**H.12 Cameras.** Plug in a USB camera. Ask SOL: "What cameras are on this computer?"

- _Expected:_ a card **"Found 1 camera on this computer"** (or "Found N cameras on this computer") with a **Names** field, and **Add** / **Not now**. No camera light turns on: no frame is read.
- Tag: NEEDS REAL HARDWARE

**H.13** Press **Add** on the camera card.

- _Expected:_ one part per camera appears in Robot parts, with its camera channel. Its status is shown; no camera is opened by Solus until a session starts.
- Tag: NEEDS REAL HARDWARE

**H.14 Teammate holds the camera.** As User B, ask SOL to add the same camera.

- _Expected:_ refused with a 409 "conflict" result. The camera stays with User A's part.
- Tag: SIMULATED IN DEV

**H.15 Second adapter.** Plug a second CH343 with a second arm (or a second bus). Ask SOL to inspect it.

- _Expected:_ SOL reports whether it is its own robot or a second brain. It does not merge the two arms by guess.
- Tag: NEEDS REAL HARDWARE

**H.16 Dynamixel.** Not built. Skip. Record "not built" if you are asked.

- Tag: SIMULATED IN DEV

---

## Section I. Motion routines and the Stop controls

Needs the **SO-101 arm** with its own **live session on Live Bench** (Connect the robot there first), `SOLUS_HARDWARE_BUS_WRITES=1`, and SOL in **Expert** mode. Keep your hand near the arm and the Stop button in reach. Motion is capped at 20 % of each joint's range and 5 seconds.

Walk section S first, on the simulated arm, then this section on the real one.

**I.1 No live session.** With the arm not connected on Live Bench, ask SOL: "Move shoulder_pan each joint 5 degrees and back."

- _Expected:_ refused: "Connect <robot> on Live Bench first: the run needs its live readings to stop safely." Nothing moves.
- Tag: NEEDS REAL HARDWARE

**I.2 Approval card.** Connect the arm on Live Bench. Ask the same again.

- _Expected:_ an approval card titled "Approve: move 3 joints" (or the joint count SOL uses). Body: "<robot>: shoulder_pan, elbow_flex, wrist_flex · 4 s. This moves the arm." Press **more** for one row per joint ("5 deg to 15 deg", clamped with "(requested … ; limited by config)" when a limit cut it), then "Duration", "Speed", "Torque limit" and "Stops". Buttons **Move the arm** and **Cancel**.
- Tag: NEEDS REAL HARDWARE

**I.3 Move.** Press **Move the arm**.

- _Expected:_ a running row appears: title "Moving 3 joints" (or "Moving shoulder_pan"), body with the plan summary and "Stop holds the arm where it is.", status "Moving: <n> s of 4.0 s" updating once a second, primary **Done** disabled, secondary **Stop**. The arm moves each joint out and back.
- Tag: NEEDS REAL HARDWARE

**I.4 Stop on the running row.** While it moves, press **Stop** on the running row.

- _Expected:_ the arm stops where it is and holds with torque on. The outcome turn says the arm is held and that turning torque off is a separate card. The row leaves. No receipt.
- Tag: NEEDS REAL HARDWARE

**I.5 Done.** Let a routine finish without pressing Stop. Press **Done** when it enables.

- _Expected:_ the receipt "<robot>: routine done" appears in "Done so far".
- Tag: NEEDS REAL HARDWARE

**I.6 Stop on the Live Bench header.** Start a routine. Use the **Stop** button on the Live Bench session header (it shows while that session's routine runs).

- _Expected:_ the routine stops at once, as in I.4. The Stop button shows within about 1 second of the approval, and hides within half a second of the routine's end.
- Tag: NEEDS REAL HARDWARE

**I.7 Stop did not reach Solus.** Start a routine with the arm held by hand. Stop the API (`Ctrl C` in the API terminal). Press the Live Bench **Stop**.

- _Expected:_ a line under the header: "Stop did not reach Solus: press it again, or use the Hardware page." Do not leave the arm moving: restart the API, and press Stop again.
- Tag: NEEDS REAL HARDWARE

**I.8 Stop is never refused.** Start a routine. Press Stop 12 times quickly on the running row and the Live Bench header.

- _Expected:_ no reply says "too many decisions". Each press ends or repeats the stop. The arm holds.
- Tag: NEEDS REAL HARDWARE

**I.9 Open warning blocks motion.** Make a warning finding open on the robot (for example from a bad configuration), then ask SOL for a routine.

- _Expected:_ refused: "Clear the open warning on <robot> first: Solus does not move it while one is open." Nothing moves.
- Tag: SIMULATED IN DEV

**I.10 Joint at its limit.** Ask for a move that goes past a joint's edge (for example toward a limit it is already at).

- _Expected:_ refused: "<joint> is at its limit: it cannot move that way." Nothing moves.
- Tag: NEEDS REAL HARDWARE

**I.11 Joint outside its limits.** Move a joint past its limit by hand, then ask for a routine.

- _Expected:_ refused: "<joint> is outside its limits: move it by hand first."
- Tag: NEEDS REAL HARDWARE

**I.12 Bus write while the arm moves.** During a routine, ask SOL: "Set motor 3 to ID 3."

- _Expected:_ refused: "A routine is moving this arm: press Stop first. Nothing was written."
- Tag: NEEDS REAL HARDWARE

**I.13 Done while moving.** During a routine, press **Done** if it is enabled (it should be disabled while moving). If you can press it, expected words: "Still moving: press Stop to stop it."

- Tag: NEEDS REAL HARDWARE

**I.14 Guide mode.** Switch SOL to **Guide** (Settings). Ask SOL for a routine.

- _Expected:_ refused with the words **"This turn only explains: Solus does not move hardware here. Describe the routine and its steps instead."** Nothing moves.
- Tag: SIMULATED IN DEV

**I.15 Routine from a sim run.** In a sim run that has a robot model, ask SOL to run its routine on the hardware.

- _Expected:_ the same approval card as I.2, with sim rows behind **more**, including "Assumes the sim zero is this joint's calibrated middle." Approve only in a safe setup.
- Tag: SIMULATED IN DEV

**I.16 Time-out.** Start a routine and let it time out (for example a slow joint).

- _Expected:_ the running row settles as ended and SOL says why. The card leaves as an expired card does.
- Tag: NEEDS REAL HARDWARE

**I.17 App stopped mid-routine.** On the simulated arm (section S), start a routine that moves a joint. While it moves, stop the API (`Ctrl C` in the API terminal). Restart the API, sign in, and open the Hardware page.

- _Expected:_ one line above the card slot: "Solus stopped while <robot> was moving. Its motors are still holding with torque on." with a **Dismiss** button. Press **Dismiss**: the line leaves. Reload the page: it stays gone. User B does not see your line.
- Tag: SIMULATED IN DEV on the simulated arm; repeat once on the SO-101 with NEEDS REAL HARDWARE.

**I.18 Ask SOL what is still holding torque.** Keep the setup from I.17 and do not press **Dismiss**. Ask SOL: "What is still holding torque?"

- _Expected:_ SOL names the robot from I.17 ("<robot>: motors still holding torque on" or words to that effect) and offers the existing torque-off card (its primary is "Turn torque off" or the torque-off card's own words). SOL does not name any other person's robot.
- Tag: SIMULATED IN DEV

**I.19 A torque-off clears the line.** Continue from I.18: press the offered torque-off card (or run the torque-off step of a guided step on the simulated arm, section H). Wait for its receipt to say the write went through.

- _Expected:_ the Hardware page line for that robot leaves at once, without **Dismiss**, and stays gone after a reload. Only that robot's line is removed. A torque-off that fails or is uncertain leaves the line in place; check that by a refused write on the sim if one is easy to make, and record what you see.
- Tag: SIMULATED IN DEV

---

## Section K. A board you designed (KiCad) and the B4 panel

Needs a **KiCad project** with an MCU (the fixture `motor_driver` is enough for the offer and panel) and optionally a **real STM32 board** for the chip match. Chip match and the identical-boards row need the real board.

**K.1 Offer without a device.** Ask SOL in the sidebar: "Add the motor driver board from my KiCad project."

- _Expected:_ an offer card **"Add <project> as a board"**. Body: "<refdes> is a <value>, a programmable chip. Adding it shows its pins, the parts on it and the limits from your schematic." Buttons **Add** and **Not now**. Press **more** for the preview rows: Board, Chip, Expected parts (`<n>: <roles>`), Limits (`<quantity> <value> <unit>`, or "none in the design").
- Tag: SIMULATED IN DEV

**K.2 Not now.** Press **Not now** instead.

- _Expected:_ the card leaves. No board part appears. Nothing is written.
- Tag: SIMULATED IN DEV

**K.3 Add.** Repeat K.1 and press **Add**.

- _Expected:_ a board part appears in the Workspace with a **brain** badge. Its side panel (B4) opens from the canvas (section P4.7). The receipt reads "<project> added" or similar.
- Tag: SIMULATED IN DEV

**K.4 B4 header.** Open the board's side panel.

- _Expected:_ the title is the KiCad project name. Chips: **KiCad · board** and **Brain**. A mono line `kicad:<source> · <N> components · <M> nets`. The first line of the body reads "<refdes> is a <chip>, a programmable chip." (For the fixture the counts are 16 components and 19 nets.)
- Tag: SIMULATED IN DEV

**K.5 Pin map.** The **Pin map, from the schematic** table has the headers **Pin**, **Net** and **Goes to**. Each row is one net.

- _Expected:_ a row whose net a firmware mismatch names is tinted red.
- Tag: SIMULATED IN DEV

**K.6 Expected parts.** The **Expected parts · N** section has one chip per role (for example "motor J1, Q1, Q2, Q3, Q4"). If limits exist, "Limits come from the design: <quantities>." appears under it.

- Tag: SIMULATED IN DEV

**K.7 Chip match on plug-in.** Plug in the STM32 board (ST USB id `0483:5740` or `0483:DF11`). Only one such device, one matching design.

- _Expected:_ an offer card **"This is your <project> board"**. Body: "An STM32 board is plugged in, and this design uses one: <refdes> in your KiCad schematic. I already know its pins and the parts on it." Buttons **Add** and **Not now**. Press **Add**: the confirmation reads "<project> added".
- Tag: NEEDS REAL HARDWARE

**K.8 Identical boards.** Plug in two identical STM32 boards.

- _Expected:_ no chip-match card. SOL asks which board it is, in its own words. Unplug the one you mean. The device watcher names the board you pulled. No fixed question text is shown.
- Tag: NEEDS REAL HARDWARE

**K.9 Firmware mismatch.** Ask SOL: "Check the firmware against the board." (Use the `fw/motor_driver` file in the linked folder that routes PB1 in code but PB0 in the schematic.)

- _Expected:_ the B4 **Firmware check** section appears with the badge **N mismatch** in red outline. One line per mismatch: "The code reads <kind> on <code>. The schematic routes <net> to <schematic>." Buttons **Show in code** and **Show in schematic**. Nothing is flashed and no fix is proposed ("Propose a fix" is not built).
- Tag: SIMULATED IN DEV (the reader and checks are tested on the fixture; the real firmware file through the real local folder is owed, Z.4)

**K.10 Clean check.** Run the check on a firmware that matches.

- _Expected:_ the badge reads **Checked, no mismatch**.
- Tag: SIMULATED IN DEV

**K.11 Empty sections.** Open a board panel for a board with no checks yet.

- _Expected:_ no **Firmware check** heading and no empty box. The **Hardware** section is always shown: "Not seen yet" with a hollow ring and "Plug it in over USB, or power its CAN bus. SOL matches the chip to this design." when the board is not plugged in.
- Tag: SIMULATED IN DEV

**K.12 Guide mode refusal.** Switch SOL to **Guide**. Ask SOL to add the board.

- _Expected:_ the generic mode refusal: "<tool> changes the connected tool. Guide mode can explain the change: this turn only explains, so describe the change and its steps instead of running it. Actions needing approval still ask." It is not a board-specific sentence.
- Tag: SIMULATED IN DEV

**K.13 Not built.** Look for a blink step, a "Propose a fix" button, or a board pin write. None exists in this build. If you see one, that is a fail.

- Tag: SIMULATED IN DEV

---

## Section X. Edge cases, failure paths and hostile input

**X.1 Hostile names.** Name a robot, a part, or a file with `<img src=x onerror=alert(1)>`, `"; rm -rf ~ #`, and a Unicode right-to-left override. Use the rename control or a name in a sketch. Look at the card, the list, the panel, the sidebar and Live Bench.

- _Expected:_ every place shows the text literally. No alert box. No command runs. No image loads. No layout break beyond an ellipsis.
- Tag: SIMULATED IN DEV

**X.2 Long card text.** Ask for a plan with many steps. Read a card whose body is longer than two lines.

- _Expected:_ the body clamps at two lines with a "more" toggle that shows all of it. The card grows over the rows below it and does not move them.
- Tag: SIMULATED IN DEV

**X.3 Empty field.** On a card with a field (for example "Motor names and IDs"), leave it empty.

- _Expected:_ the primary is disabled. Pressing Enter does nothing.
- Tag: SIMULATED IN DEV

**X.4 Stale card.** Open an approval card for a routine. Move the arm by hand. Then press **Move the arm**.

- _Expected:_ refused: "The arm moved since this card; ask again." Nothing moved.
- Tag: NEEDS REAL HARDWARE

**X.5 Changed config.** Change the robot's configuration after a card shows it. Press the card's primary.

- _Expected:_ refused: "What this card showed has changed. Nothing moved." (or the approval-time words for that card).
- Tag: SIMULATED IN DEV

**X.6 Expired card.** Leave an approval card unanswered past its time limit.

- _Expected:_ the card becomes the Problem card **"This card expired"** with the line "SOL asked something you did not answer in time." and **Ask again**. Press Ask again: SOL is sent "Please ask me again about the card that expired." and asks again.
- Tag: SIMULATED IN DEV

**X.7 Arrival guard.** When a new card arrives, press its primary within half a second.

- _Expected:_ nothing happens. The press is ignored until the card has been on show for 450 ms.
- Tag: SIMULATED IN DEV

**X.8 Double press.** Press a primary twice quickly.

- _Expected:_ one decision goes through. A second press does not approve twice. If the server refuses the second, its own words show on the card for 2.4 s.
- Tag: SIMULATED IN DEV

**X.9 A press that never reached the server.** Stop the API, then press a card's primary.

- _Expected:_ the card keeps its button and says "That did not go through. Try again." Nothing reads as success.
- Tag: SIMULATED IN DEV

**X.10 Offline.** Stop the API and reopen the Hardware page.

- _Expected:_ the page still draws. Opening a card shows the offline copy "Connect this project to add hardware." or the honest error. No spinner runs forever.
- Tag: SIMULATED IN DEV

**X.11 Disconnect mid-step.** Unplug the servo adapter during a guided step (H.5). Note the step's line.

- _Expected:_ see H.5. The step never reads as done.
- Tag: NEEDS REAL HARDWARE

**X.12 Rate limit on Stop.** Press Stop 12 times on any running card (routine or step).

- _Expected:_ never refused as too many decisions. A repeat press on a card already decided is capped, but Stop itself is not.
- Tag: NEEDS REAL HARDWARE

**X.13 Narrow window.** Shrink the window with the SOL sidebar open.

- _Expected:_ the sidebar never overlays the page. The page scrolls on its own.
- Tag: SIMULATED IN DEV

---

## Section Y. Cross-feature checks

**Y.1 Live Bench.** The Live Bench session header has its own Stop (I.6). Its add menu and the device banner both have **Add hardware**: pressing either opens the Hardware page.

- Tag: SIMULATED IN DEV

**Y.2 SOL sidebar.** Cards stay in the slot, not in the sidebar's thread. A command or CAD edit (a row with no card) stays in the thread. The sidebar shows no running-processes strip on the Hardware page.

- Tag: SIMULATED IN DEV

**Y.3 SOL replied toast.** Close the sidebar while SOL is answering. When the answer finishes, the shell shows "SOL replied". With the sidebar open, no toast.

- Tag: SIMULATED IN DEV

**Y.4 Findings.** A robot that is not in the graph has no canvas card and no teammate sees it. Its open findings and activity rows stay readable by its owner.

- Tag: SIMULATED IN DEV

**Y.5 Runs.** A routine started from a sim run keeps the routine in the run's record (`manifest.routine`). Open the run and check the routine appears with its end reason.

- Tag: SIMULATED IN DEV

**Y.6 Workspace canvas.** After Add to graph (P3.6), the robot's badges appear on the canvas for everyone on the team (D.2). After Remove from graph (P4.5), they leave.

- Tag: SIMULATED IN DEV

---

## Section Z. Owed checks and known gaps (do not mark pass)

These are not rows you pass. Record them as **OWED** in your report.

- **Z.1 Q23 not built.** The development-only simulated servo adapter in the running app does not exist. The guided step cards (H.3 to H.10) were never walked in the app. Walk them only with a real arm, or log this as owed.
- **Z.2 Eight authored servo assumptions.** The fixtures model these. A real arm must confirm: (1) the memory lock keeps a write across power-off; (2) the new ID answers an ID write and the old one is silent; (3) two motors at one ID look like the collision evidence; (4) an STS3215 reply sets the error flags as expected; (5) the Phase bit 4 on a fresh STS3215; (6) CH343 latency and whether the 50 ms bus timeout is long enough; (7) the status-packet response level the driver expects; (8) model 777 is an STS3215 on your arms.
- **Z.3 Motion registers.** Motor registers, a hold fresh read on CH343, torque-on and the Live Bench Stop latency are owed on the real arm.
- **Z.4 KiCad and firmware with real files.** A real STM32 board's USB ids (the table has `0483:5740` and `0483:DF11` from ST's published ids, never seen here); a real KiCad sync through the KiCad connector instead of the fixture netlist; a real firmware file through the real local folder path (the PB1 against PB0 mismatch on your own code); two real identical boards and the unplug question; B4 on screen with a connected board, and the app card walk.
- **Z.5 Guide-mode wording.** Fixed before handoff: the routine's Guide refusal names no mode switch (I.14).
- **Z.6 Prompt budget.** The live provider turn was never measured against the prompt budget. Owed.
- **Z.7 SSH app walk.** The card-by-card walk of section G in the app with a person approving was not run. The P6 live run covered the tool level only, on this computer.
- **Z.8 Not built, out of scope:** terminal, STM32 and RP2040 flashing, the debug probe, BLE live, streaming from a robot computer, recordings, the blink step, Dynamixel live writes, "Propose a fix".

---

## Pass/fail checklist

Mark each row ✅ pass, ❌ fail, or ➖ blocked. A row tagged NEEDS REAL HARDWARE is a pass only when run on the real thing.

### P1 Hardware page and slot

- [ ] P1.1 Page opens with header, line and "+ Add hardware", SIMULATED IN DEV
- [ ] P1.2 Start card "Plug in your hardware" and "No robot parts yet" when empty, SIMULATED IN DEV
- [ ] P1.3 "Connect a robot computer" sends the sentence and the start card leaves, SIMULATED IN DEV
- [ ] P1.4 Leave and return: no duplicate cards, SIMULATED IN DEV
- [ ] P1.5 Sidebar docks with tag HARDWARE and does not cover the buttons, SIMULATED IN DEV
- [ ] P1.6 Narrow widths: Robot column moves, then headers go, SIMULATED IN DEV
- [ ] P1.8 "+ Add hardware" clears "Not now" and shows the start card, NEEDS REAL HARDWARE

### P2 Plug in: one card

- [ ] P2.1 Working line "Identifying <device>", then one offer card, NEEDS REAL HARDWARE
- [ ] P2.2 One card, no duplicates in the list or thread, NEEDS REAL HARDWARE
- [ ] P2.3 Two buttons; nothing written, NEEDS REAL HARDWARE
- [ ] P2.4 Page closed: toast "Something was plugged in" and "Open Hardware", NEEDS REAL HARDWARE
- [ ] P2.5 Toast action opens the same single card, NEEDS REAL HARDWARE
- [ ] P2.6 Unplug with card open: card stays; replug is a new arrival, NEEDS REAL HARDWARE

### P3 Not now, graph, remove

- [ ] P3.1 "Not now" leaves no part and no receipt, NEEDS REAL HARDWARE
- [ ] P3.2 Replug after "Not now": no card, NEEDS REAL HARDWARE
- [ ] P3.3 "Not now" survives an app restart, NEEDS REAL HARDWARE
- [ ] P3.4 "+ Add hardware" brings the offer back, NEEDS REAL HARDWARE
- [ ] P3.5 "Add" gives a receipt and a row under "Not on a robot" with "not yet", NEEDS REAL HARDWARE
- [ ] P3.6 "Add" in the graph column reads "in graph" and the button reads "Remove", SIMULATED IN DEV
- [ ] P3.7 Canvas shows the part once in the graph, SIMULATED IN DEV
- [ ] P3.8 Remove takes the lone part out of the graph with no card; the row stays, SIMULATED IN DEV
- [ ] P3.10 A teammate's Remove on your lone part is refused with the 403 words, SIMULATED IN DEV
- [ ] P3.9 Unplugged: "Last seen just now", not "Not connected", NEEDS REAL HARDWARE

### P4 Robot card, B1 panel, side panel

- [ ] P4.1 Robot panel sections in order, SIMULATED IN DEV
- [ ] P4.2 No unassigned parts and no Attach in the panel, SIMULATED IN DEV
- [ ] P4.3 "Show on Live Bench" opens Live Bench with the robot, SIMULATED IN DEV
- [ ] P4.4 Robot as wired: four columns, board shown once, SIMULATED IN DEV
- [ ] P4.5 "Remove from graph" and its wording; takes the robot off the canvas, SIMULATED IN DEV
- [ ] P4.6 Brain badge on board part cards, SIMULATED IN DEV
- [ ] P4.7 Board part side panel opens (B4), SIMULATED IN DEV

### D Teammates, other teams, permissions

- [ ] D.1 Teammate sees nothing before the graph add, SIMULATED IN DEV
- [ ] D.2 Teammate sees the robot after the graph add, SIMULATED IN DEV
- [ ] D.3 Teammate's remove is refused in the server's words, SIMULATED IN DEV
- [ ] D.4 Teammate motor write refused: "Only the person who added it can change its motors.", NEEDS REAL HARDWARE
- [ ] D.5 Other team sees no Team 1 hardware, SIMULATED IN DEV
- [ ] D.6 Other team gets no Team 1 findings, SIMULATED IN DEV

### C Read chip, edit, compile, flash

- [ ] C.1 Chip read approval card, NEEDS REAL HARDWARE
- [ ] C.2 Receipt "Read the chip of <board>", NEEDS REAL HARDWARE
- [ ] C.3 Edit card with rows under "more", NEEDS REAL HARDWARE
- [ ] C.4 Edited value posts an answer; no approval; "Edited:" line, NEEDS REAL HARDWARE
- [ ] C.5 Compile offer; board unchanged, NEEDS REAL HARDWARE
- [ ] C.6 Flash approval: amber, "Approved" for 600 ms, board runs the sketch, NEEDS REAL HARDWARE
- [ ] C.7 Flash history lists the flash with no secret, SIMULATED IN DEV
- [ ] C.8 NanoSixChannels: six named channels on Live Bench, NEEDS REAL HARDWARE
- [ ] C.9 Cancel on the flash card: no flash, NEEDS REAL HARDWARE
- [ ] C.10 Guide mode refuses the flash, SIMULATED IN DEV

### B Busy port

- [ ] B.1 Port held by `screen` shows the device is held, NEEDS REAL HARDWARE
- [ ] B.2 Busy card names `screen` (or gives the fallback words); no chip result shown, NEEDS REAL HARDWARE
- [ ] B.3 Port released: next read works, NEEDS REAL HARDWARE
- [ ] B.4 Try again on the busy card while held: fresh busy card on the next call, no crash, NEEDS REAL HARDWARE

### G Robot computer over SSH

- [ ] G.1 Find lists computers and contacts none, NEEDS REAL HARDWARE
- [ ] G.2 "Approve: trust and pin" with fingerprint, NEEDS REAL HARDWARE
- [ ] G.3 Approve connects; Status "Connected", NEEDS REAL HARDWARE
- [ ] G.4 Survey: no card; clock method shown; hidden until in graph, NEEDS REAL HARDWARE
- [ ] G.5 "Approve: install the Solus agent" with digest, size, "Runs as", NEEDS REAL HARDWARE
- [ ] G.6 "Approve: let SOL read a folder"; reads then work, NEEDS REAL HARDWARE
- [ ] G.7 Root or home folder refused, NEEDS REAL HARDWARE
- [ ] G.8 Write card with before and after; backup kept, NEEDS REAL HARDWARE
- [ ] G.9 "Approve: restart a service" with "This can move hardware.", NEEDS REAL HARDWARE
- [ ] G.10 "Your key was refused" line, copied and run; Try again connects, NEEDS REAL HARDWARE
- [ ] G.11 Changed host key: repin card shows both keys; refuse changes nothing, NEEDS REAL HARDWARE
- [ ] G.12 Pin disagreement refused in the stated words, SIMULATED IN DEV
- [ ] G.13 "Saved host keys are unreadable" with Try again; file not repaired, SIMULATED IN DEV
- [ ] G.14 Sixth scan in a minute refused with the rate words, SIMULATED IN DEV
- [ ] G.15 Connecting as root refused, NEEDS REAL HARDWARE

### H Servo bus, guided steps, calibration, cameras

- [ ] H.1 "Approve: set 6 motor IDs" plan card, NEEDS REAL HARDWARE
- [ ] H.2 "Name the motors on this bus" with the field; primary disabled while empty, NEEDS REAL HARDWARE
- [ ] H.3 Step card, "YOUR STEP", "Set it to ID 6", IDs highest first, NEEDS REAL HARDWARE
- [ ] H.4 Next step advances and the progress moves, NEEDS REAL HARDWARE
- [ ] H.5 Adapter unplugged mid-step: line not ok, primary disabled, NEEDS REAL HARDWARE
- [ ] H.6 Stop ends steps at once; limp line when torque was off, NEEDS REAL HARDWARE
- [ ] H.7 Torque-off step body and "Turn torque off", NEEDS REAL HARDWARE
- [ ] H.8 Calibration steps then "Approve: save this calibration" with rows, NEEDS REAL HARDWARE
- [ ] H.9 Redo rejects the save; nothing saved, NEEDS REAL HARDWARE
- [ ] H.10 Save writes the calibration; receipt, NEEDS REAL HARDWARE
- [ ] H.11 LeRobot file card shows the whole file; write only to the path shown, SIMULATED IN DEV
- [ ] H.12 Camera card "Found N camera(s) on this computer"; no light, NEEDS REAL HARDWARE
- [ ] H.13 Camera Add creates the part; no frame read, NEEDS REAL HARDWARE
- [ ] H.14 Teammate-held camera refused with 409 conflict, SIMULATED IN DEV
- [ ] H.15 Second adapter reports its own robot or a second brain, NEEDS REAL HARDWARE
- [ ] H.16 Dynamixel: not built, SIMULATED IN DEV

### I Motion routines and Stop

- [ ] I.1 No live session: "Connect <robot> on Live Bench first: …", NEEDS REAL HARDWARE
- [ ] I.2 "Approve: move N joints" card, rows, "Move the arm" and "Cancel", NEEDS REAL HARDWARE
- [ ] I.3 Running row, status line, Done disabled, NEEDS REAL HARDWARE
- [ ] I.4 Stop on the running row holds the arm; torque stays on, NEEDS REAL HARDWARE
- [ ] I.5 Done receipt "<robot>: routine done", NEEDS REAL HARDWARE
- [ ] I.6 Live Bench header Stop ends the routine; shows within about 1 s and clears within 0.5 s of the end, NEEDS REAL HARDWARE
- [ ] I.7 "Stop did not reach Solus: press it again, or use the Hardware page.", NEEDS REAL HARDWARE
- [ ] I.8 Twelve Stop presses: never refused as too many decisions, NEEDS REAL HARDWARE
- [ ] I.9 Open warning refusal in the stated words, SIMULATED IN DEV
- [ ] I.10 Joint at its limit refusal, NEEDS REAL HARDWARE
- [ ] I.11 Joint outside limits refusal, NEEDS REAL HARDWARE
- [ ] I.12 Bus write while moving refused: "…Nothing was written.", NEEDS REAL HARDWARE
- [ ] I.13 Done while moving: "Still moving: press Stop to stop it.", NEEDS REAL HARDWARE
- [ ] I.14 Guide refusal words; log Z.5, SIMULATED IN DEV
- [ ] I.15 Sim-run routine card with sim rows, SIMULATED IN DEV
- [ ] I.16 Time-out settles the running row as ended, NEEDS REAL HARDWARE
- [ ] I.17 Restart mid-routine: one Hardware line, Dismiss, stays gone, SIMULATED IN DEV
- [ ] I.18 SOL names the robot still holding torque and offers the torque-off card, SIMULATED IN DEV
- [ ] I.19 A successful torque-off clears that robot's line; others stay; a failed one leaves it, SIMULATED IN DEV

### K KiCad board and B4

- [ ] K.1 "Add <project> as a board" offer with preview rows, SIMULATED IN DEV
- [ ] K.2 "Not now" writes nothing, SIMULATED IN DEV
- [ ] K.3 Add creates the board part with the brain badge, SIMULATED IN DEV
- [ ] K.4 B4 header, chips, mono line, SIMULATED IN DEV
- [ ] K.5 Pin map headers Pin, Net, Goes to; mismatch row tinted, SIMULATED IN DEV
- [ ] K.6 Expected parts and limits line, SIMULATED IN DEV
- [ ] K.7 "This is your <project> board" chip-match card, NEEDS REAL HARDWARE
- [ ] K.8 Identical boards: no card; SOL asks; unplug names the board, NEEDS REAL HARDWARE
- [ ] K.9 "N mismatch" badge and the mismatch lines; no fix proposed, SIMULATED IN DEV
- [ ] K.10 "Checked, no mismatch" badge, SIMULATED IN DEV
- [ ] K.11 Empty sections not drawn; Hardware section always drawn, SIMULATED IN DEV
- [ ] K.12 Guide refusal is the generic mode refusal, SIMULATED IN DEV
- [ ] K.13 No blink step, no fix button, no pin write, SIMULATED IN DEV

### X Edge cases and hostile input

- [ ] X.1 Hostile names print as text; nothing runs, SIMULATED IN DEV
- [ ] X.2 Long body clamps at two lines with "more", SIMULATED IN DEV
- [ ] X.3 Empty field disables the primary, SIMULATED IN DEV
- [ ] X.4 Stale approval refused: "The arm moved since this card; ask again.", NEEDS REAL HARDWARE
- [ ] X.5 Changed config refused: "What this card showed has changed. Nothing moved.", SIMULATED IN DEV
- [ ] X.6 Expired card and "Ask again", SIMULATED IN DEV
- [ ] X.7 Arrival guard: press in the first 450 ms ignored, SIMULATED IN DEV
- [ ] X.8 Double press approves once, SIMULATED IN DEV
- [ ] X.9 Press that never reached the server: "That did not go through. Try again.", SIMULATED IN DEV
- [ ] X.10 Offline: offline copy, no endless spinner, SIMULATED IN DEV
- [ ] X.11 Disconnect mid-step never reads as done, NEEDS REAL HARDWARE
- [ ] X.12 Stop never refused as too many decisions, NEEDS REAL HARDWARE
- [ ] X.13 Narrow window: sidebar never overlays the page, SIMULATED IN DEV

### Y Cross-feature

- [ ] Y.1 Live Bench Stop and "Add hardware" entries, SIMULATED IN DEV
- [ ] Y.2 Cards stay out of the sidebar thread, SIMULATED IN DEV
- [ ] Y.3 "SOL replied" toast only when the sidebar is closed, SIMULATED IN DEV
- [ ] Y.4 Findings readable by the owner while the robot is not in the graph, SIMULATED IN DEV
- [ ] Y.5 Sim-run routine kept in the run record, SIMULATED IN DEV
- [ ] Y.6 Canvas badges follow Add and Remove from graph, SIMULATED IN DEV

### S Simulated arm (walk first)

- [ ] S.1 One "Simulated arm" device, ref `usb:SIM-ARM-1`, SIMULATED IN DEV
- [ ] S.2 Step card Device row reads "Simulated arm", SIMULATED IN DEV
- [ ] S.3 Calibration range records a degenerate range; words recorded, SIMULATED IN DEV
- [ ] S.4 Motion card body reads "<robot> (Simulated arm)"; Stop holds, SIMULATED IN DEV
- [ ] S.5 Bus write device line reads "Simulated arm", SIMULATED IN DEV
- [ ] S.6 Not registered with `SOLUS_APP_ENV=production`, SIMULATED IN DEV

### Z Owed (record, do not pass)

- [ ] Z.1 Step cards walked in the app with a real arm (walk section S on the simulated arm first), NEEDS REAL HARDWARE (OWED)
- [ ] Z.2 The eight authored servo assumptions on a real arm, NEEDS REAL HARDWARE (OWED)
- [ ] Z.3 Motion registers, CH343 hold, torque-on, Stop latency, NEEDS REAL HARDWARE (OWED)
- [ ] Z.4 Real STM32 USB ids, real KiCad sync, real firmware file, identical boards, B4 on screen with a connected board, NEEDS REAL HARDWARE (OWED)
- [ ] Z.5 Guide-mode "Switch to Build" wording checked against SOLUSDEV-327, SIMULATED IN DEV (finding)
- [ ] Z.6 Prompt budget measured on a live provider turn, SIMULATED IN DEV (OWED)
- [ ] Z.7 SSH card-by-card app walk with the person approving, NEEDS REAL HARDWARE (OWED)

---

## Report back

For each section, give the count of ✅, ❌ and ➖ rows. Attach your notes for every ❌ and every row where the words you saw differ from this file. List every OWED row you could not run, and say why.
