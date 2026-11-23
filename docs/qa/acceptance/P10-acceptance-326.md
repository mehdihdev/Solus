# P10 acceptance (SOLUSDEV-326, task P10-T2): items 1-10 and the fixture list, SIMULATED

User, 2026-11-22: "just simulate for now". Reading: no real hardware this round, so every hardware item runs against simulators and
fixtures and is marked SIMULATED, with its real check listed OWED. Item 7 keeps the tool-level live run of 2026-11-21. Item 9 was
run live on a dev-DB copy.

Code under test: `c3a38e44` (branch `SOLUSDEV-326-robot-onboarding`, tree clean) plus this file. Run 2026-11-22.

Method: one pytest process at a time, `env -u VIRTUAL_ENV uv run --no-sync pytest -q -p no:cacheprovider <files>` with
`SOLUS_TEST_DATABASE_URL=postgresql+asyncpg://solus:solus@localhost:5432/solus_test_d7fa72c2_p10a` set inline. Desktop:
`npx vitest run <paths>` from `apps/desktop`. No port, `/dev` node, CAN or camera was opened; no server was bound; no model
provider was called. "Model calls 0" for every row: the P10 acceptance test traps the gateway's `stream`, `complete` and
`computer_use` and asserts no `usage` row in `credit_ledger`; the other test files never reach a provider. Nothing failed.

Verdict words: LIVE (run against the real thing), LIVE-tool-level (the real tool or client run, the app card walk not done),
SIMULATED (simulator or fake runner, hardware not touched), FIXTURE (recorded or authored data).

New test file, step numbers: `packages/api/tests/test_p10_onboarding_acceptance.py` numbers its steps 1-7 (plan items 1-6 and 8);
its step 7 is acceptance item 8 below.

## Result summary

| Item | What                                           | Verdict                                         | Model calls |
| ---- | ---------------------------------------------- | ----------------------------------------------- | ----------- |
| 1    | Plug in: row, raw data, one card, no model     | SIMULATED                                       | 0           |
| 2    | Sketch names channels; Add writes and connects | SIMULATED                                       | 0           |
| 3    | "Not now" survives restart; replug             | SIMULATED                                       | 0           |
| 4    | Port held by another program: card says busy   | SIMULATED                                       | 0           |
| 5    | Read chip, edit, flash, resume; six channels   | SIMULATED (+ FIXTURE recordings)                | 0           |
| 6    | Every card tool parks; none auto-runs          | SIMULATED (complete as code law)                | 0           |
| 7    | SSH to localhost                               | LIVE-tool-level (2026-11-21) + SIMULATED re-run | 0           |
| 8    | Add to graph / Remove                          | SIMULATED                                       | 0           |
| 9    | Migration on a dev-DB copy                     | LIVE (dev-DB copy), re-queried                  | 0           |
| 10   | Header, card slot, list heading stay put       | SIMULATED (jsdom, no layout)                    | 0           |

## Commands and pasted summary lines

| Id  | Command (files after `pytest -q ...`, all under `packages/api/tests/` unless a path says `livebench/`)                                                                                        | Pasted result                                         | Wall  |
| --- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------- | ----- |
| R1  | `test_plug_in.py test_device_watch.py`                                                                                                                                                        | `39 passed in 115.54s (0:01:55)`                      | 116 s |
| R2  | `test_hardware_onboarding_sketches.py` + `livebench/tests/lb_sketch_parser_test.py lb_detection_test.py`                                                                                      | `80 passed in 27.81s`                                 | 28 s  |
| R3  | `test_device_memory.py test_declined_device_offer.py`                                                                                                                                         | `30 passed in 112.50s (0:01:52)`                      | 113 s |
| R4  | `test_hardware_detect.py test_local_runtime.py`                                                                                                                                               | `55 passed in 198.25s (0:03:18)`                      | 198 s |
| R5  | `test_board_flash.py test_chip_read.py test_board_token_boundary.py test_flash_history.py test_firmware_recipe.py` + `livebench/tests/lb_lb06_driver_test.py lb_lb06_lines_test.py`           | `114 passed in 139.66s (0:02:19)`                     | 140 s |
| R6  | `test_hardware_cards.py test_hardware_host_cards.py test_hardware_board_card.py test_hardware_save_calibration.py test_hardware_run_routine_card.py test_force_confirmation.py`               | `130 passed in 411.89s (0:06:51)`                     | 412 s |
| R7  | `test_ssh_hosts.py test_ssh_host_survey.py test_hardware_host_reads.py` + `livebench/tests/lb_ssh_runner_test.py lb_remote_host_test.py`                                                      | `557 passed, 8 warnings in 835.50s (0:13:55)`         | 836 s |
| R8  | `test_in_graph.py test_graph_read_scope.py test_topology_acceptance.py`                                                                                                                       | `55 passed in 315.27s (0:05:15)`                      | 315 s |
| R9  | `test_robot_categories_migration.py test_hardware_data_migration.py`                                                                                                                          | `26 passed in 159.08s (0:02:39)`                      | 159 s |
| ACC | `test_p10_onboarding_acceptance.py`                                                                                                                                                           | `9 passed in 56.83s`                                  | 57 s  |
| F1  | `livebench/tests/lb_guided_stack_test.py lb_lerobot_calibration_test.py`                                                                                                                      | `37 passed, 1 skipped in 0.60s`                       | 1 s   |
| F2  | `test_hardware_topology_dag.py test_hardware_identity_list.py test_hardware_topology.py`                                                                                                      | `55 passed, 6 skipped in 176.76s (0:02:56)`           | 177 s |
| F3  | `test_p9_board_acceptance.py`                                                                                                                                                                 | `7 passed in 29.09s`                                  | 29 s  |
| F4  | `test_hardware_run_routine.py` + `livebench/tests/lb_motion_stack_test.py lb_active_test.py`                                                                                                  | `83 passed in 129.37s (0:02:09)`                      | 129 s |
| F5  | `test_hardware_routine_sim.py test_run_manifest_routine.py`                                                                                                                                   | `32 passed in 63.82s`                                 | 64 s  |
| FK  | `uv run --no-sync pytest -q -p no:cacheprovider integrations/mcp/code/tests/test_arduino_upload.py` (main venv; no fork env needed, none is built)                                            | `89 passed in 0.59s`                                  | 1 s   |
| V1  | `cd apps/desktop && npx vitest run src/renderer/src/features/hardware`                                                                                                                        | `Test Files 14 passed (14)`, `Tests 280 passed (280)` | 2 s   |
| V2  | `npx vitest run src/renderer/src/features/graph/sidebar/RobotSidebar.test.tsx .../BoardBrainPanel.test.tsx .../useRobotSidebar.test.ts src/renderer/src/features/hardware/PartsList.test.tsx` | `Test Files 4 passed (4)`, `Tests 65 passed (65)`     | 2 s   |
| G1  | `git grep -n -E "useDeviceProposals\|deviceCardRules" apps/desktop/src`                                                                                                                       | no output, exit 1 (empty, as expected)                | 0 s   |

Skips, for the record: F1's one skip is `lb_lerobot_calibration_test.py::test_lerobots_own_loader_reads_the_composed_file`
(`SOLUS_TEST_LEROBOT_PYTHON` unset). F2's six skips come from the two `FROZEN_REPLAY_SKIP` markers in `test_hardware_topology.py`
(lines 113 and 400: "frozen a26200000001 replays against the pre-SOLUSDEV-320 `hardware` section"; I read the markers, not a `-rs`
listing, so the 6 is not itemised). Both skips are in files written before this record.

The R7 warnings are one `PytestUnhandledThreadExceptionWarning` family in `lb_remote_host_test.py` (a `RemoteHostError("not_found")` raised
in a daemon thread the test abandons on purpose); they do not fail anything.

A second pytest process of another checkout (`~/Solus-livebench`) ran for a few minutes during R7. It uses its own checkout and database; none of
this run's files or databases are shared with it.

## Items

### 1. Plug in: a row and raw data, zero model calls, exactly one card, no renderer proposal code

- Proves: the plug-in notice inspects the device with no model call; the first turn after a notice reaches its first card in two model
  calls (test double); one card, not a second proposal path; the renderer holds no proposal code.
- Proof paths: `packages/api/tests/test_plug_in.py`, `test_device_watch.py`; `test_p10_onboarding_acceptance.py::test_step_1_plug_in_is_inspected_with_no_model_and_leaves_exactly_one_card`
  (fake local runner, CH340 `1a86:7523`, no serial, port `usb:port-1-1.2.3`); vitest `features/hardware` (HardwareScreen, usePlugInNotice, useDeviceStream, CardSlot).
- Commands and results: R1 `39 passed`; ACC `9 passed`; V1 `280 passed`; G1 empty.
- Verdict: SIMULATED. Model calls 0.
- OWED (user): plug the real Nano (CH340, `/dev/ttyUSB0`) into the computer running the app (API on `solus_onboarding`,
  companion started with `SOLUS_COMPANION_DEV_CMD`) and watch the Hardware page: one row with raw data appears, then exactly one card.

### 2. A sketch names the channels, the card says why, Add writes and connects

- Proves: a sketch's print order gives the channel names; the card text shows that evidence; approving `add_parts` writes a part with
  `external_ref = device_ref` and the sketch's channels.
- Proof paths: `test_hardware_onboarding_sketches.py`, `livebench/tests/lb_sketch_parser_test.py`, `lb_detection_test.py`;
  `test_p10_onboarding_acceptance.py::test_step_2_a_sketch_names_the_channels_the_card_says_why_and_add_writes_the_part` (simulated line stream in `nano_sensors.ino` print order).
- Commands and results: R2 `80 passed`; ACC `9 passed`.
- Verdict: SIMULATED. Model calls 0.
- OWED (user): a real Nano printing the `nano_sensors` sketch (it needs the first flash of item 5) and a linked folder holding that
  sketch (Add > local folder). Look at the card: it names the channels and says which sketch line told it. Approve; the part appears connected.

### 3. "Not now" survives a restart; a replug gives the same part with a serial, a plain note without

- Proves: a declined offer is stored in the database and survives rebuilding the app from it; a replug in another port yields the
  port-position note and no same-part claim; a device with a serial is named as the same part.
- Proof paths: `test_device_memory.py`, `test_declined_device_offer.py`, `test_plug_in.py` (the device the member said "not now" to is not inspected);
  `test_p10_onboarding_acceptance.py::test_step_3_not_now_survives_a_rebuild_from_the_database` and `test_step_3_a_replug_names_the_same_part_by_serial_and_only_the_port_without_one` (replug at `usb:port-1-1.2.4`).
- Commands and results: R3 `30 passed`; R1 `39 passed`; ACC `9 passed`.
- Verdict: SIMULATED. Model calls 0.
- OWED (user): press Not now on the real Nano's card, restart the app, see it stays dismissed; replug the Nano into another USB port.
  The CH340 has no serial, so expect the plain port note and no "same part" claim.

### 4. A port held by another program: the card says busy

- Proves: a busy device is recorded busy and shown as a Problem card reading "busy" (HTTP 409 `device_busy` on the flash and chip-read paths).
- Proof paths: `test_plug_in.py::test_a_busy_device_is_recorded_busy`, `test_hardware_detect.py`, `test_local_runtime.py`, `test_board_flash.py`, `test_chip_read.py`;
  `test_p10_onboarding_acceptance.py::test_step_4_a_port_another_program_holds_is_said_busy` (fake runner raises `DeviceBusyError`).
- Commands and results: R1 `39 passed`; R4 `55 passed`; R5 `114 passed`; ACC `9 passed`.
- Verdict: SIMULATED. Model calls 0.
- OWED (user): hold the port with `screen /dev/ttyUSB0 115200` (or the Arduino IDE serial monitor), plug in or ask the app to inspect the
  Nano, and read the card. Release the port and see the card clear on retry.

### 5. Read chip, edit, flash, resume, each its own card; NanoSixChannels gives six named channels

- Proves: four separate cards in order (read_chip "unknown build"; `machine.write_file` diff; compile; upload). The upload token is
  bound to the preview's fingerprint, `device_ref` and `build_id`; a build changed after its card is never flashed. The serial session is paused
  then resumed. A `flash_history` row is written. NanoSixChannels `device_id` is rewritten. Recorded lb06 lines give six named channels with units.
- Proof paths: `test_chip_read.py`, `test_board_flash.py`, `test_board_token_boundary.py`, `test_flash_history.py`, `test_firmware_recipe.py`,
  `integrations/mcp/code/tests/test_arduino_upload.py` (token gate), `livebench/tests/lb_lb06_driver_test.py`, `lb_lb06_lines_test.py`;
  `test_p10_onboarding_acceptance.py::test_step_5_read_edit_compile_flash_each_its_own_card_and_six_named_channels` and `..._step_5_a_build_that_changed_after_its_card_is_never_flashed` (fake fork client).
- Commands and results: R5 `114 passed`; FK `89 passed`; ACC `9 passed`.
- Verdict: SIMULATED, with FIXTURE recordings for the lb06 lines. Model calls 0.
- Fork env: `make mcp-forks` has NOT been run (no `mcp-envs` directory exists in the app-data path) and I did not build it. The fork test
  ran from the main venv and passed, so the token gate is proven; running the fork itself is OWED.
- OWED (user): run `make mcp-forks`; then in the app on the real Nano approve the four cards (read chip via real avrdude, edit,
  compile, upload), and look for six named channels through lb06 afterwards.

### 6. Every card tool parks a card; none auto-runs

- Proves: no card tool can auto-run, in any mode; none sits in an owned-routine list; `SOLUS_HARDWARE_BUS_WRITES=1` registers more tools and
  they all park; the force-confirmation and invoke/invoke_stored site ratchets hold.
- Proof paths: `test_hardware_cards.py::test_no_card_tool_can_auto_run`, `test_hardware_host_cards.py`, `test_hardware_board_card.py`,
  `test_hardware_save_calibration.py`, `test_hardware_run_routine_card.py`, `test_force_confirmation.py`;
  `test_p10_onboarding_acceptance.py::test_step_6_every_hardware_card_tool_parks_and_none_is_an_owned_routine` (iterates the REGISTERED registry).
- Commands and results: R6 `130 passed`; ACC `9 passed`.
- Verdict: SIMULATED (it is a property of code, so the run is complete for the property). Model calls 0.
- OWED (user): only the in-app look: walk one card of each kind in the app and confirm nothing runs before Approve.

### 7. SSH to localhost: fingerprint card, survey, clock, ROS graph, refused key, changed host key

- Proves: the host-key fingerprint card; a survey; a clock reading recorded with its method; ROS graph reads; a refused key; a changed
  host key. The real OpenSSH client ran against this computer's own sshd at tool level on 2026-11-21.
- Live record (not rerun, no network used here): `docs/qa/acceptance/P6-suites.md`, section "Live run, 2026-11-21" (user approval "3 ok"; stage 1 table:
  `auth_refused` for `localhost`, `127.0.0.1`, `LOCALHOST`, `::1`; `host_key_changed` for a wrong pinned key; `too_many_keys`; `unreachable`);
  scratchpad `p6live/LIVE_RESULTS.md`. Eighteen of the 33 ssh transcript outcomes are RECORDED from the real client; fifteen are AUTHORED, each with its reason
  (`livebench/tests/fixtures/openssh/transcripts.json`).
- Simulated re-run: `test_ssh_hosts.py`, `test_ssh_host_survey.py` (`test_the_clock_is_recorded_with_its_method`), `test_hardware_host_reads.py`,
  `test_hardware_host_cards.py`, `livebench/tests/lb_ssh_runner_test.py`, `lb_remote_host_test.py` (fake ssh replay).
- Commands and results: R7 `557 passed, 8 warnings`; R6 `130 passed`.
- Verdict: LIVE-tool-level (2026-11-21), SIMULATED for this re-run. The app card walk was not done. Model calls 0.
- OWED (user): the app card walk, steps 2-16 of the P6 live steps (completion report P6), approving each card yourself; `ssh-copy-id` your key to
  this computer's sshd on port 22, then a real login; a ROS graph with nodes running to read.

### 8. Add to graph: the robot as wired and the side panel; Remove: still on the Hardware page

- Proves: `set_in_graph` true makes `read_topology` show brains and parts; false removes it from the graph but the Hardware page parts list keeps it; a
  teammate sees nothing before the add; the robot sidebar and the part list behave.
- Proof paths: `test_in_graph.py`, `test_graph_read_scope.py`, `test_topology_acceptance.py`; vitest `features/graph/sidebar/RobotSidebar.test.tsx`,
  `useRobotSidebar.test.ts`, `features/hardware/PartsList.test.tsx`; `test_p10_onboarding_acceptance.py::test_step_7_adding_to_the_graph_shows_the_robot_and_removing_keeps_it_on_the_page`.
- Commands and results: R8 `55 passed`; V2 `Tests 65 passed`; ACC `9 passed`.
- Verdict: SIMULATED. Model calls 0.
- OWED (user): in the app, Add to graph: look at the robot card, the board-brain section (B1) and the side panel; Remove: the robot leaves the graph
  and stays on the Hardware page.

### 9. Migration on a dev-DB copy: zero category nodes, every robot intact

- Proves: `a32600000001` retires the `robot_category` nodes and keeps every robot and every owned (robot, part) pair.
- Proof paths: `docs/qa/acceptance/P1-suites.md`, "Migration rehearsal (`solus_onboarding_mig`)" (live, 2026-11-15; before: 24 live robots, 168 live
  `robot_category`; after: 24, 0, owned pairs 127 to 127); `test_robot_categories_migration.py`, `test_hardware_data_migration.py`.
- Commands and results: R9 `26 passed`. Read-only re-query, `docker exec solus-db-1 psql -U solus -d solus_onboarding_mig -At -c "<SELECT>"` (SELECT only; the database exists):

| Query                                                                            | Value (now)    | P1 record      |
| -------------------------------------------------------------------------------- | -------------- | -------------- |
| `alembic_version`                                                                | `a32600000001` | `a32600000001` |
| live `graph_entity` of kind `physical_robot`                                     | 24             | 24             |
| live `robot_category`                                                            | 0              | 0              |
| all `robot_category` rows / those retired with `attrs.retired_by = a32600000001` | 189 / 168      | 189 / 168      |
| live manual `contains` edges from a live manual robot carrying `attrs.category`  | 127            | 127            |
| edges with `moved_by = a32600000001`                                             | 136            | 136            |
| edges with `retired_by = a32600000001`                                           | 168            | 168            |

- Verdict: LIVE (dev-DB copy; today's counts equal the recorded ones). Model calls 0.
- OWED: nothing. (The copy is at `a32600000001`; `a32600000002` and `a32600000003` are not applied to it; their own tests ran inside the suites above.)

### 10. Header, card slot and list heading stay put across start, midway and done

- Proves: the header, the card slot (a 132 px min-height frame) and the list heading keep their places as a flow moves between stages, as far as
  DOM structure and style props show.
- Proof paths: `HwCard.test.tsx`, `HardwareScreen.test.tsx`, `CardSlot*.test.tsx` (the whole `features/hardware` folder).
- Command and result: V1 `Test Files 14 passed (14)`, `Tests 280 passed (280)`.
- Verdict: SIMULATED (jsdom has no layout, so pixel position is not measured). Model calls 0.
- OWED (user): in the app, take a look at the three stages (start, midway, done) with a screenshot of each and confirm the header, the card slot and the list
  heading do not move.

## Fixture list

| Fixture item                                       | Proof paths and result                                                                                                                                                                                                                                                        | Verdict | Model calls | OWED live (user)                                                                                                                                                                                                                                                                                                                   |
| -------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------- | ----------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Six-motor ID plan, calibration, LeRobot export     | `livebench/tests/lb_guided_stack_test.py` (`servo_bus_sim`), `lb_lerobot_calibration_test.py`, `test_hardware_save_calibration.py`: F1 `37 passed, 1 skipped`; R6 `130 passed`. The skip is the one test that needs LeRobot's own loader (`SOLUS_TEST_LEROBOT_PYTHON` unset). | FIXTURE | 0           | The 8 AUTHORED STS3215/CH343 assumptions listed in the P7 completion report section 8, on a real arm. Set `SOLUS_TEST_LEROBOT_PYTHON` (and `HF_LEROBOT_CALIBRATION`) to run the skipped test. The dev-only simulated adapter (Q23) was never built, so the step cards were never walked in the app: that is OWED, or a new ticket. |
| Two MCUs under one robot; a part behind two brains | `test_hardware_topology_dag.py`, `test_hardware_identity_list.py`, `test_hardware_topology.py`: F2 `55 passed, 6 skipped`.                                                                                                                                                    | FIXTURE | 0           | A robot with two real boards and one part wired through both, viewed in the app's robot card and side panel.                                                                                                                                                                                                                       |
| Custom board mismatch                              | `test_p9_board_acceptance.py`: F3 `7 passed` (P9-T9 recorded 5 passed, 2 xfailed; none xfail now); `BoardBrainPanel.test.tsx`: V2 `65 passed`; record `P9-acceptance-326.md`.                                                                                                 | FIXTURE | 0           | Per the end of `P9-acceptance-326.md`: a real KiCad-synced board and real firmware with a pin mismatch, a real STM32 plug-in offering the chip-match card, and the board panel in the app.                                                                                                                                         |
| run_routine bounds and stops                       | `test_hardware_run_routine.py`, `livebench/tests/lb_motion_stack_test.py`, `lb_active_test.py`: F4 `83 passed`; `test_hardware_run_routine_card.py`: R6 `130 passed`.                                                                                                         | FIXTURE | 0           | Per the P8 completion report section 10: motion registers, a hold with a fresh read on the CH343, torque-on, and the Live Bench Stop latency, all on a real SO-101 arm.                                                                                                                                                            |
| from_sim_run (322, merged)                         | `test_hardware_routine_sim.py`, `test_run_manifest_routine.py`: F5 `32 passed`.                                                                                                                                                                                               | FIXTURE | 0           | A routine run from a real simulator run, then compared on the arm.                                                                                                                                                                                                                                                                 |
| ESP32 (esptool card shape)                         | `test_board_flash.py`: R5 `114 passed` (fixture only).                                                                                                                                                                                                                        | FIXTURE | 0           | A real ESP32 and esptool. STM32 and RP2040 flashing are out of scope.                                                                                                                                                                                                                                                              |

## Not run, and why

- `make mcp-forks` (owed, not built here); real hardware, sshd logins, serial and CAN (rule of this round); model calls (none, and the live model turns stay OWED until
  the user names a key and a budget).
- No failures. No code or test was changed by this task.
