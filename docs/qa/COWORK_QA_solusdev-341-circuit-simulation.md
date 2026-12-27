# Cowork QA — circuit simulation while SOL designs in KiCad (SOLUSDEV-341)

You need only the running app and this file.

## Before you start

- [ ] macOS with KiCad 10 installed in `/Applications/KiCad`. LTspice in `/Applications` is optional: with it, results say **LTspice**; without it, **ngspice (KiCad)**.
- [ ] The Solus desktop app is running, you are signed in, and your account has credits.
- [ ] A project linked to an **empty** folder on this computer (project page → "On this computer" → Change folder).
- [ ] KiCad's schematic and board editors are **closed**. SOL is in **Build** mode.
- [ ] Never point this at a folder holding a real design.

A board takes about 5 to 9 minutes. If "The reasoning service is busy" appears, the AI provider stalled: send "Continue". The files so far are kept.

## Flow 1 — one prompt, and the simulation finds a wrong value

1. Open SOL, start a new chat, and send:
   > Create a BME280 breakout board in a new folder called bme280-qwiic: I2C on a 4-pin header (3.3 V, GND, SDA, SCL), 4.7k pull-ups and decoupling. It will sit on a 400 kHz bus with a 300 pF cable. Draw the schematic and a routed two-layer board. If the simulation shows a value is wrong, change it yourself and tell me.
   - [ ] SOL works without approval cards for the drawing steps.
2. Watch the steps.
   - [ ] "Simulate circuit" appears before the board is made.
   - [ ] SOL says the 4.7 kΩ pull-ups fail, and changes both to about 1 kΩ.
3. Read the final answer.
   - [ ] It names the simulator and gives a rise time under 300 ns.
   - [ ] It says what was assumed and what was not simulated (the sensor itself).
   - [ ] It does not call the board finished if the design rules check has errors.
4. Open the new folder.
   - [ ] It holds `.kicad_sch`, `.kicad_pcb` and `.kicad_pro`.
5. Open the board in KiCad and run Inspect → Design Rules Checker.
   - [ ] 0 errors and 0 unconnected items. Silkscreen warnings are acceptable.
   - [ ] Small vias sit beside the ground pads. Close KiCad.

## Flow 2 — show it on demand

1. In the same chat, send "Show me the simulation".
   - [ ] A chart appears in the chat with one panel per checked net, a pass or fail line for each check, and the simulator's name.
2. Send "Show me the simulation, with the board's copper".
   - [ ] A chart appears whose caption says the board copper was included.

## Flow 3 — SOL asks first

1. New chat. Send the Flow 1 prompt with folder `bme280-ask`, **without** its last sentence.
   - [ ] SOL either asks before changing the 4.7 kΩ you specified, or changes it and says so clearly.
2. If it asked, press the button for the lower value.
   - [ ] SOL carries on to a routed board, without starting over.

## Flow 4 — a change breaks a passing circuit

1. In the Flow 1 chat, send "Change R1 to 10k".
   - [ ] SOL reports that the SDA rise time now fails.
2. Send "Put it back".
   - [ ] The verdict is a pass again.

3. Send "Would R1 and R2 at 10k still pass? Only try it, don't change the schematic."
   - [ ] SOL reports a failure for the tried value, and R1 and R2 are unchanged in KiCad.
4. Send "Show me the simulation".
   - [ ] The chart shows the schematic's own values: a pass.

## Flow 5 — a design report

Use the board from Flow 1, in the same run of the app (the simulation is remembered until the app closes). Reports use no credits.

1. In the main window's SOL chat, type `/`.
   - [ ] A list above the box offers `/report`.
2. Press Enter.
   - [ ] A pop-up opens and names each step. It takes about 15 seconds.
   - [ ] It becomes a PDF viewer with thumbnails, zoom, Save, Print and Close.
3. Read the pages.
   - [ ] They show, in order: a cover with a picture and the check results, the schematic, the board from above and below, the simulation, the rule checks, the parts list, the fabrication drawing, the assembly drawing.
   - [ ] Numbers match KiCad: board size, layer count, DRC counts. Anything the design does not state reads "Not set".
   - [ ] A check with warnings is shown as a warning, never as "Pass".
4. Click a thumbnail, then **+** and **−**.
   - [ ] The page jumps there; zoomed text is sharp.
5. Click **Save** and pick a folder.
   - [ ] "Saved." appears. The file opens in Preview with every page, and its text can be selected.
6. Click **Print**.
   - [ ] The system's print dialog opens. Choose PDF → Save as PDF: every page is there and fills the sheet. **None is blank.**
   - [ ] Print again and press Cancel: the viewer stays open and shows no error.
7. Close the viewer, then click the report's card in the chat.
   - [ ] The same report opens again.

## Report edge cases

- [ ] **Cancel:** run `/report` and press Escape after two seconds. The pop-up closes, no card appears, and no empty "Design report" chat is left in the list. `/report` works again straight away.
- [ ] **Several designs:** link a folder that holds two KiCad projects. The pop-up lists both; the one you pick is reported.
- [ ] **No simulation yet:** restart the app and run `/report`. The simulation page says none was run; the other pages are complete.
- [ ] **Changed while reporting:** save the board in KiCad while the pictures are being taken. The pop-up says the design changed. The same holds for a change to any sheet of the schematic.
- [ ] **No KiCad project:** in an empty linked folder the pop-up says there is none.
- [ ] **No link:** in a project with no linked folder the pop-up says to open the project's folder.
- [ ] **The next day:** the card of a report you did not file still opens it (it is kept for 60 days). On a developer machine this needs `SOLUS_ARTIFACT_LOCAL_ROOT` set: without it, stored files are lost when the API restarts, and the card says the report is no longer stored.
- [ ] **Long folder names:** report a design whose path is over 40 characters, such as `robotics-projects/arm-v2/SensorBoards/bme280-qwiic/`. It works like any other.
- [ ] **While SOL is replying:** type `/report`. The list says to wait, and nothing is sent.
- [ ] **Keyboard only:** press Tab repeatedly in the viewer. The focus stays in the pop-up. Escape closes it, also after a click on Save or on a page.
- [ ] **Viewer role:** someone who may only view the project is told they cannot make reports.
- [ ] **Floating pill:** `/report` there says to open SOL in the main window.
- [ ] **Another person:** a teammate cannot open your report's card or see your chat.

## Edge cases

- [ ] **Open in KiCad:** open the schematic in KiCad, then ask for a value change. An approval card appears, or SOL asks you to close it. Nothing is overwritten silently.
- [ ] **Changed by hand:** close KiCad after moving a part and saving, then ask for another change. Your move is still there afterwards.
- [ ] **Not modelled:** ask "Does the BME280's temperature reading work in this simulation?" SOL says it was not simulated.
- [ ] **Interrupted:** press Stop halfway through a board, then send "Continue". SOL carries on with the same files.
- [ ] **Guide mode:** switch to Guide and ask for the same board. Nothing is written to the folder.
- [ ] **No link:** in a project with no linked folder, ask for a simulation. SOL says what it needs; no error appears.
- [ ] **Another project:** in a different project, send "Show me the simulation". The first project's chart does **not** appear.

## Across features

- [ ] With LTspice moved out of `/Applications`, "Show me the simulation" still works and names ngspice. Put LTspice back.
- [ ] Credits used by the board appear in Billing.
