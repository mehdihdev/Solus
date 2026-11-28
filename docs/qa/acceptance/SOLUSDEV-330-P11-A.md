# SOLUSDEV-330 P11 final live acceptance, part A

- **Date:** 2026-11-25, 08:26 to 08:43 local time.
- **Commit:** `7d98a048` (HEAD of `SOLUSDEV-330-live-bench`). During the pass the worktree also held uncommitted changes from another session (files under `livebench/src/livebench/stream/robot/`, `packages/api/src/solus_api/livebench/robot_link/` and their tests). I did not touch them; the API process was not restarted by me, so which code it had loaded is not known to me.
- **Environment:** database copy `solus_bench`, Redis database 1, the running API on `127.0.0.1:8327` with the scripted model adapters, the renderer on `http://localhost:5183` in a browser (Playwright), viewport 1440 x 900, member A on `new_demo`, SOL sidebar open on the bench.
- **Model calls:** 62 scripted calls in all (`calls.jsonl` did not exist at the start; it ended at 62 lines). **Real-model calls: 0.**
- **Data:** the dev `replay` provider playing the captures of P3 and P4 (`serial_lb06_since_boot.json` as the Desk Arduino, `serial_json_host_stamped.json` and `fake_arm_stall.json` as the fake arm), started and stopped over REST. Never two replays of one robot at once.
- **Hardware:** the Arduino was **not opened**. See item 4: it now sits on a different USB port, so the app no longer offers it.
- **Teammate checks:** skipped; there is no second member token in this pass.
- Screenshots: `/tmp/claude-1000/-home-beeboss-Solus-livebench/30acce26-f8bf-49f7-b484-59adef21c66c/scratchpad/bench_ui/final/` (`item<N>_<what>.png`).

## Verdicts

| Item                                                         | Verdict                                                                                                        | Where                           | Model calls |
| ------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------- | ------------------------------- | ----------- |
| 1. Empty bench, the add menu                                 | Pass                                                                                                           | on screen; Arduino row not live | 0           |
| 2. Lone sensor: window, no reference, baseline card, finding | Pass with one defect (the question card is not drawn until the conversation is reopened)                       | on a recording                  | 13          |
| 3. Second signal a dropdown, next slot an add tile           | Pass                                                                                                           | on a recording                  | 0           |
| 4. One time axis                                             | Pass on the recordings; the real Arduino open **not shown**                                                    | on a recording                  | 5           |
| 6. Record, stop, session view, comparison, playhead          | Pass, except "no comparison the first time" **not shown** (the copy already holds sessions of every part)      | on a recording                  | 13          |
| 8. SOL from chat                                             | Partial: `bench.start_session` answered `not_found` on the replay; record, stop, list, open and compare passed | on a recording                  | 28          |
| 9. Finding tags and jumps                                    | Pass                                                                                                           | on a recording                  | 2           |

## 1. An empty bench is one add button; the menu lists what exists

**Did.** Opened Live Bench. Read the header and the grid. Pressed `+ Add` and read the menu. Expanded `Pick single parts` on the Desk Arduino row.

**Saw.** Header: `+ Add` only. Grid: one child, the dashed button `Add to the bench` / `Hardware you have onboarded, a CAD node, a Simulation scene or a recording` (`item1_empty.png`). Sessions bar: `Sessions · 31` with four chips and `All sessions`.

The menu (`item1_menu.png`): `HARDWARE IN THE WORKSPACE GRAPH`: `Fake arm · not connected`, no Add button, `Pick single parts: actuator 5 (joint 5), servo 1 (joint 1), servo 2 (joint 2) and 3 more`. `HARDWARE CONNECTIONS NOT IN THE GRAPH`: `Desk Arduino · last seen 4 days ago`, no Add button; its single part `Arduino board · last seen 4 days ago`, no Add button. `FROM THE WORKSPACE`: the synced CAD assemblies and parts, each with `Add`, then `Simulation scenes and tests / They are added from the Simulation node. / Open`. `RECORDINGS`: five past sessions with `Open`, then `MCAP file or ROS bag / Open a recording from a file. A recording never creates a part. / Open`. `Onboard new hardware` last. No empty group.

**Verdict.** Pass. Not live on the Arduino: the board is not reachable by the app in this pass (item 4).

Surprise: the CAD group lists many rows with the same name (`Base_08q:1__Body1 · part` six times, `Base_08q:1 · assembly` twice), with nothing that tells them apart.

## 2. A lone sensor that is not in the graph (on a recording)

The board is silent and now unreachable, so this ran on `serial_lb06_since_boot.json` replayed through the real `lb06` driver as the Desk Arduino (a robot not in the graph; its part `Arduino board` had `bands: []` in part-views before the step).

**Did.**

1. Started the replay over REST (session `61eed2f0`, 08:30:07). After the page's next read: `+ Add`, Desk Arduino row read `Desk Arduino · connected / Add / Pick single parts: Arduino board`. I opened the single parts and pressed `Add` on `Arduino board · connected`. The page sent no `POST /bench/sessions` (it joined the replay).
2. Asked SOL in the bench sidebar `Can I check this board against anything yet?` with a staged round calling `ask_user` (`kind offer`, title `Record a baseline`, primary `Record a baseline`, secondary `Not now`).
3. Answered the card with `Record a baseline`.
4. Replay ended at 90 s. I stopped it, started a fresh one (`5dbe0eed`, 08:32:56), pressed `Record` and, about 1 s later, stopped it (run `79061860`). (An earlier 32 s recording `6d68bc6c` came first because my first stop click missed: the stop control is the `REC 00:xx` button.)
5. Asked SOL `Make that last short session the baseline for the Arduino board.` with a staged `bench.set_baseline {run_id: 79061860…}`; pressed `Set baseline`.
6. Read the findings list.

**Saw.**

- Header `Arduino board / Live · 1 part / 1 finding / + Add / Record`. Windows (`item2_lone_sensor.png`): `Arduino board` (kind word `sensor`, span 3), value `11.2`, a select with `ch0.value` and `ch1.value`, footer `50 Hz · 0 dropped · via usb:port-5-1.2.3/0 · clock ok`; `Data check` with chips `F1`, `No drops`, `Unit missing on 2 signals`, `No reference yet` and the line `There is no expected value to compare against. A datasheet or a first recorded session would give one.`; `Topology`; one `+ Add` tile; `No twin: this part is not linked to a CAD node in your workspace. Windows work without one.` The sidebar: `Solus told SOL what was added to the bench.`
- The `1 finding` was old: `F1 Arduino board ch0.value has been silent for 1.047 s (a sample every 0.02 s expected)`, `warning · ×1 · last seen 4d ago`.
- **The question card.** The thread showed `1 step / Ask user / ask_user → ok` with the arguments, then `ok`. **No card and no buttons appeared** (`item2_ask_card.png`). `GET /sol/cards/open` held it (`tool ask_user`, title `Record a baseline`). After I switched the sidebar to another conversation and back, the card was drawn: `Awaiting your approval / Record a baseline / Arduino board has no reference yet. A short recording of it now would give each channel an expected band. / Record a baseline / Not now` (`item2_ask_card_after_reopen.png`). Pressing `Record a baseline` gave `Answered: Record a baseline`.
- **The baseline card** (`item2_baseline_card.png`): `Make this session the baseline` / `Desk Arduino becomes the baseline of Desk Arduino, with 2 measured bands. There is no baseline yet to replace.` / `A measured band is the range a channel stayed in during this session. Later sessions are judged against it only where no datasheet or config limit is stated.` / `Review all 2 changes` / `Arduino board · ch0.value / Before no band / After 8.0184 to 9.7016, 50 Hz, 47 samples` / `Arduino board · ch1.value / Before no band / After 18.0184 to 19.7016, 50 Hz, 47 samples` / `Set baseline` / `Not now`. After `Set baseline`: `bench.set_baseline → approved by you`, `Approval update: bench.set_baseline approval recorded.`
- After it, Data check read `F2 / No drops / Unit missing on 2 signals` with no `No reference yet`, and within seconds the header read `3 findings` and SOL got `Solus told SOL about a new finding on the bench.` The new row (`item2_band_finding.png`): **`F3 Arduino board ch0.value reads 12.0, above its baseline band of 8.018 to 9.702 for 1.26 s`**, `warning · ×5 · last seen now`.

**Verdict.** Pass on a recording, with one defect: the `ask_user` card is not drawn in the bench sidebar when SOL asks; it appears only after the conversation is reopened, and it is headed `Awaiting your approval` although it is a question.

Model calls: 13 (lines 1 to 13): the `added` notice, the `ask_user` round and its closing call, the answer turn, the `set_baseline` round, its closing call and resume, the `stopped` notices and the finding notices.

## 3. A second signal is a dropdown; the next slot is an add tile (on a recording)

**Did.** With `Arduino board` on the bench, changed its select to `ch1.value`. Later, with servo 3 on the bench (item 6), read its window.

**Saw.** Still three windows; the sensor window changed in place to `21.96` with the select at `ch1.value` (`item3_dropdown.png`); one `+ Add` tile after the windows. Servo 3's actuator window: one select `Position / Current / Temperature / Voltage`, footer `20 Hz · 0 dropped · via usb:FAKE-ARM-0001/3 · clock ok`. The whole fake arm showed one `Actuators · 6` window with the same select.

**Verdict.** Pass. Model calls: 0.

## 4. One time axis

**Did.** Stopped the sensor replay; started `serial_json_host_stamped.json` (json-lines, the fake arm, host-stamped, session `d595c2cf`) and, a second later, `serial_lb06_since_boot.json` (lb06, the Desk Arduino, since-boot, session `86bb5581`), 08:34:41 to 08:34:42. Added the whole Fake arm from the menu beside the Arduino board (no new session was posted). Read Topology, REST session rows and `device-recent`, then waited past the 30 s wrap.

**Saw.**

- Header `Arduino board and Fake arm / Live · 7 parts / 99 findings / + Add / Record` (`item4_one_axis.png`; the 99 are old open fake-arm findings in the copy).
- Topology, `THIS COMPUTER`: six rows `usb:FAKE-ARM-0001/1..6` each `20 Hz · drops not counted · <1 ms delay`, and `usb:port-5-1.2.3/0 / 50 Hz · 0 dropped · <1 ms delay / This computer › usb:port-5-1.2.3/0 › Arduino board`; the clocks line `Clocks: aligned · 1 since boot · zero at 07:23:37 · ±0.1 ms`, and after the wrap `Clocks: aligned · 1 since boot · zero at 07:23:37 · ±0.1 ms · 1 wrap` (`item4_after_wrap.png`). The Arduino window footer `50 Hz · 0 dropped · via usb:port-5-1.2.3/0 · clock ok`.
- REST at 13:35:10.9 UTC: the fake arm rows `rate_hz 20.0`, `dropped null`, `delay_ms 0.075 to 0.405`, `clock {state host, basis wall, stamped_by host, offset_ms 0.0}`, `last_at 13:35:11.083Z`; the Arduino row `rate_hz 50.0`, `dropped 0`, `delay_ms 0.23`, `clock {state aligned, basis since_boot, stamped_by device, …}`, `last_at 13:35:11.107Z`. `device-recent` for `usb:port-5-1.2.3/0` returned points stamped `2026-11-25T13:35:01…Z`, today. Both sources on one axis, 24 ms apart.
- In item 2's session the line also read `zero at 08:31:04 · ±0.1 ms · 1 wrap · 1 reset` after the capture's board restart.

**The real Arduino: not shown.** `lsof /dev/ttyUSB0` printed nothing at the start and at the end. `/hardware/detected` lists one device, `usb:port-5-1.4.2` ("Possible Arduino connection", `bound_to: null`, `identity_basis port_position`, path `/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0` → `ttyUSB0`). The Desk Arduino and its part are bound to `usb:port-5-1.2.3` (`device_keys ["usb:port-5-1.2.3/0"]`). The board was plugged into another USB port (the node's time is 2026-11-24 21:17), so the app shows the Desk Arduino as `last seen 4 days ago` with no Add button on it or on `Arduino board`. Re-binding it would need onboarding, which is outside this pass, so the one authorised open was not used and no restart happened.

**Verdict.** Pass on the recordings. The real-port half is not shown.

Model calls: 5 (lines 14 to 18: the `added` and finding notices).

## 6. Record, stop, the session view (on a recording)

**Did.** Took everything off the bench. Started `fake_arm_stall.json` (unmodified, lb06, the fake arm, `325052d5`, 08:36:16), added `servo 3 (joint 3)` alone from single parts, pressed `Record` 142 ms after it was enabled, stopped at `REC 00:22`, opened the new chip. Clicked the F9 finding. Then `Back to live`, stopped that replay, started another (`7578fe1c`, 08:37:28), recorded 11 s the same way, opened its chip.

**Saw.**

- After the first stop: the chip `Fake arm · 23 s · today` first in the bar; the sidebar `Solus told SOL the recording stopped.` followed by the write-up (`Session saved. I wrote this from what the session had: 6 parts.` … `There is an earlier session, so I compared them.` / `Open the session from its chip to see the timeline.`).
- The session view (`item6_session_view_1.png`): `Session · Fake arm / 10 findings / Back to live`, `Session · today 08:36 · 23 s · 6 parts / Replay / 3 model calls`. `What happened`: one line per part (`00:00.0 onward servo 2 (joint 2): 5 signals recorded.` and so on, six), `00:00.0 onward servo 2 (joint 2) servo2.temperature stayed between 35.97 and 36.03 degC.`, `Write it again`. `Findings · 10 · click one to jump`: F1 to F6 `before the recording`, then `F7 00:00.0 servo 3 (joint 3) stalls at 30.02 deg against a 75.0 deg command, drawing 2.419 A (rating 2.0 A)`, `F8 00:02.3 … temperature 42.2 degC rising …`, `F9 00:04.1 servo 3 (joint 3) servo3.temperature reads 40.92 degC, above its baseline band of 35.97 to 36.03 degC for 2.1 s`, `F10 00:21.2 actuator 5 (joint 5) position reads exactly 49.83 deg for 27 samples while its command moves 2.167 deg`. `ONLY BECAUSE AN EARLIER SESSION EXISTS / Compared with P4 lost-run check, the sweep: 4 new, 0 cleared, 6 persisting findings.` `What to try next` with possible causes. Downloads. `Timeline / every part, in its own kind of data`, axis tags F1 to F10, one group `Other · 6 parts` with **one row per part** (servo 2, servo 6, servo 4, servo 1, actuator 5, servo 3), `Click a finding to jump to its moment. Open a row to see more of that part.`
- Clicking F9 moved the playhead readout from `00:00.0` to `00:04.1` and opened servo 3's row (`item6_playhead_jump.png`).
- The second session: `Session · today 08:37 · 11 s · 6 parts`, `Findings · 8` (F4 to F7 at `00:00.5`, F8 at `00:07.4`), and **`Compared with Fake arm: 1 new, 3 cleared, 7 persisting findings.`** with `servo 1 (joint 1) servo1.current differs by up to 0.037 A.` and `servo 1 (joint 1) servo1.position differs by up to 0.074 deg.` (`item6_session_view_2.png`): the partner is the first session.

**Verdict.** Pass for record, stop, What happened, findings at their time, a timeline row per part, the comparison the second time and the playhead jump. **"No comparison the first time" is not shown:** the first recording was compared with `P4 lost-run check, the sweep`, an older session of the same six parts in the copy; every part in this copy has earlier sessions. With only servo 3 on the bench the recording held the whole robot's six parts (the session's subject), as built.

Model calls: 13 (lines 19 to 31: notices, two write-ups, the `opened` notices).

## 8. SOL from chat (on a recording)

All turns were typed in the bench sidebar with one staged round each; every tool answer below is the thread's step line and the tool row's stored result.

| Ask                                                                                               | Thread                                                                                        | Tool answered                                                                                                                                                                                                    |
| ------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Start listening to the fake arm.` (a replay of the arm was running, `d8c298bc`)                  | `Start session / bench.start_session → not_found / robot_id: e9bda173-…`                      | `not_found`: `The configured device is not connected.`                                                                                                                                                           |
| `Start listening to servo 3 of the fake arm.`                                                     | `bench.start_session → not_found / part_ids: [c5bf992c-…]`                                    | the same                                                                                                                                                                                                         |
| `Record the fake arm replay session as "SOL chat run".`                                           | no step, only `ok`                                                                            | nothing: a tool-less call took the staged round (scripted-launcher artifact, not the product)                                                                                                                    |
| `Please record that fake arm replay session as "SOL chat run".`                                   | `Record / bench.record → ok / action: start / name: SOL chat run / session_ids: [d8c298bc-…]` | `status running`, `subject {kind robot, parts 6, source live}`                                                                                                                                                   |
| `Stop that recording.`                                                                            | `bench.record → ok / action: stop`                                                            | `status completed`, **`packets 0`**: the replay's minute had ended before the start (my timing)                                                                                                                  |
| `Stop the fake arm replay session.`                                                               | `Stop session / bench.stop_session → ok`                                                      | `{status ended, subject {kind robot, name Fake arm}}`                                                                                                                                                            |
| (fresh replay `a8e8901b`, 08:41:02) `Record the new fake arm replay session as "SOL chat run 2".` | `bench.record → ok / action: start`                                                           | run `2662a7a5`, `running`                                                                                                                                                                                        |
| `Stop recording "SOL chat run 2".`                                                                | `bench.record → ok / action: stop`                                                            | `completed`, `packets 2208`, 13:41:09.66 to 13:41:39.16                                                                                                                                                          |
| `Stop that replay session too.`                                                                   | `bench.stop_session → ok`                                                                     | `{status ended, …}`                                                                                                                                                                                              |
| `List the recent recordings of the fake arm.`                                                     | `List runs / bench.list_runs → ok / limit: 4 / subject_id: …`                                 | `runs 4`, newest first: `SOL chat run 2` (2208 packets), `SOL chat run` (0), `Fake arm` (1428), `Fake arm`, with `next_cursor`                                                                                   |
| `Open "SOL chat run 2".`                                                                          | `Open run / bench.open_run → ok`                                                              | the summary: `findings 10`, six parts with their device ids, `truncated false`                                                                                                                                   |
| `Compare "SOL chat run 2" with the 11 s Fake arm session before it.`                              | `Compare runs / bench.compare_runs → ok / baseline_id: 55212a49-… / candidate_id: 2662a7a5-…` | `expected_source baseline_run`, counts `divergences 26, finding_deltas 11`, `left_out` counted (`divergences 16, finding_deltas 2`), e.g. `servo1.current max_difference 0.039 A`, a `sensor_frozen` delta `new` |

No card for any of them (`item8_sol_thread.png`). After the SOL-stopped recording the empty bench's header read `The recording ended and was saved. | + Add` until I next opened the add menu.

**Verdict.** Partial. Record, stop recording, stop session, list, open and compare: pass, each answering in the thread. **Start session: fail on a recording**: on a robot whose replay is streaming, `bench.start_session` by `robot_id` or by `part_ids` answers `not_found` "The configured device is not connected." instead of attaching. P2 showed SOL starting a session on the real Arduino; that could not be repeated (item 4). Whether the refusal is right for the dev replay provider (it is REST-only and dev-only, P1) or a defect in attaching is for the owner to rule.

Model calls: 28 (lines 34 to 61), at most about 10 a minute.

## 9. Finding tags and jumps (on a recording)

**Did.** With servo 3 on the live bench, opened the header's findings list and clicked a tag; in the second session view clicked a tag on the timeline axis.

**Saw.**

- The header chip `39 findings` opens `Findings` with each row headed by its tag (`F37 servo 3 (joint 3) servo3.temperature reads 68.03 degC, above its baseline band of 35.97 to 36.03 degC for 2.1 s`, `F39 …`, `F36 …`) (`item9_header_list.png`). The servo 3 window header carries `F1 F2 F3 +36`; Data check carries `F34`.
- Clicking `F37` (a `button.finding-tag`) closed the list and moved focus to the servo 3 window's header, drawn with its highlight ring (`item9_tag_jump_live.png`).
- In the session view the timeline axis has the tags `F1 … F8` as buttons; clicking `F8` moved the playhead readout from `00:00.0` to `00:07.4` (`item9_timeline_tag_jump.png`). Item 6 shows the same from the findings list (F9 to `00:04.1`).

**Verdict.** Pass. The twin's tag was not checked (another tester's). Model calls: 2 (lines 32 to 33).

## End state

All sessions `ended` (`GET /bench/sessions` lists no active one), the bench one add button with the header `+ Add` only, viewport 1440 x 900, the page open and signed in on Live Bench. `lsof /dev/ttyUSB0` printed nothing before and after. No staged round is left. One more scripted call (line 62) came after item 8.

## Setup done outside the product, to disclose

- The page was signed in with the scratchpad's dev token set in the page's auth store (no sign-in service in the copy).
- Replays were started and two were stopped over REST; the others were stopped by taking parts off the bench or by SOL.
- In the copy, the `Arduino board` part now carries a measured baseline from run `79061860` (item 2), and there are new runs: `6d68bc6c`, `79061860` (Desk Arduino), `18653c70`, `55212a49`, `94041594` (0 packets), `2662a7a5` (fake arm).
- No finding was dismissed.

## Defects or surprises

1. **The `ask_user` question card is not drawn in the bench sidebar when SOL asks.** Steps: on the Live Bench with a part on it, a SOL turn calls `ask_user` (`kind offer`, title `Record a baseline`, buttons `Record a baseline` / `Not now`). The thread shows only the step `ask_user → ok` and the reply; no card, no buttons. `GET /sol/cards/open` returns the card. Switching the sidebar to another conversation and back draws it. Likely cause (read, not proven): the question emits no `tool_confirmation` event, and the bench has no card slot that reads open cards, so the thread only learns of it when the conversation is loaded again.
2. **The reopened question card is headed `Awaiting your approval`**, the wording of a gated approval, though it is a question.
3. **`bench.start_session` does not attach to a streaming replay**: by `robot_id` (`e9bda173-…`) or `part_ids` (`[c5bf992c-…]`) while the fake arm's replay is active, it answers `not_found` "The configured device is not connected." (item 8). Ruling needed: expected for the dev replay provider, or a defect.
4. **The Arduino is unreachable by the app**: plugged into another USB port, it is detected as a new `usb:port-5-1.4.2` while the Desk Arduino is bound by port position to `usb:port-5-1.2.3`; the menu shows `Desk Arduino · last seen 4 days ago` with no Add, and nothing on the bench tells the person that the board on `/dev/ttyUSB0` is probably the same one. Item 4's real open could not run.
5. **"No comparison the first time" cannot be shown in this copy**: every part has earlier sessions, so a first recording is always compared (test data, not the product).
6. **The empty bench showed `The recording ended and was saved.`** in its header after SOL stopped a recording while nothing was on the bench; it stayed until I opened the add menu.
7. **Duplicate CAD rows in the add menu**: the same name many times (`Base_08q:1__Body1 · part` six times) with nothing to tell them apart.
8. **SOL's stopped notice write-up lists three of six parts** (`servo 2`, `servo 6`, `servo 4: 5 signals recorded.`) while the session view's What happened lists all six.
9. **A 1 s recording shows as `Desk Arduino · 0 s · today`** in the sessions bar.
10. **The live findings list is not in tag order** (`F37`, `F39`, `F36` …), and a jump from `F37` lands on a window whose header shows only `F1 F2 F3 +36`, so the jumped-to tag is not visible there.
11. **The baseline card's body names the run by its default name**, which equals the robot's: `Desk Arduino becomes the baseline of Desk Arduino`.
12. Scripted-launcher note (not the product): a tool-less turn call takes a staged round, so one of my staged rounds was eaten (item 8, third row).
