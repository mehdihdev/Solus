# P9 acceptance (SOLUSDEV-326, task P9-T9): a board the user designed, on the motor_driver fixture

Fixture-only. No hardware was connected, no port or `/dev` node was opened, and no model was called.
Every real-hardware check is owed at P10 (list at the end). Branch `SOLUSDEV-326/p9-t9` on
`SOLUSDEV-326/p9-base`. Governing doc: `docs/api/hardware.md`, "A board the user designed".

## What ran

One test file, `packages/api/tests/test_p9_board_acceptance.py`. Every step calls the REGISTERED
tools from a registry built by `build_sol_registry(..., hardware_local=<fake runner>, graph_hub=LiveHub())`
(the way `test_hardware_board_registration.py` builds it). Cards are parked with `request_confirmation`
and approved with `decide_confirmation` (the real confirmation path, as the member). The runner
(`_NoPorts`) enumerates and interrogates, and raises if anything opens a port; the simulated plug-ins
are `0483:5740`, serials `usb:A` and `usb:B`. "Model calls 0" is asserted two ways: the gateway's
`stream`, `complete` and `computer_use` are trapped (no call), and the `credit_ledger` holds no
`usage` row. The KiCad "sync" is the fixture netlist through the real parser and mapping
(`test_hardware_boards.seed_board`, 16 components, 19 nets); the firmware is a copy of the fixture's
`fw/` in a scratch folder (`_Folder`), edited in place for step 4b.

Commands (test DB `solus_test_d7fa72c2_p9t9`, one pytest process):

```
env -u VIRTUAL_ENV PYTHONPATH=$PWD/livebench/src:$PWD/packages/api/src:$PWD/packages/api/tests:$PWD/livebench/tests \
  /home/beeboss/Solus/.venv/bin/python -m pytest packages/api/tests/test_p9_board_acceptance.py -v -p no:cacheprovider
cd apps/desktop && /home/beeboss/Solus/node_modules/.bin/vitest run \
  src/renderer/src/features/graph/sidebar/BoardBrainPanel.test.tsx --reporter=verbose
ruff check / ruff format --check / mypy on the test file: clean
```

Pasted output (pytest):

```
test_steps_1_to_4_pin_map_card_mismatch_and_its_resolution PASSED
test_the_finding_evidence_names_the_firmware_file XFAIL
test_step_5_a_plugged_in_stm32_offers_card_13_and_approval_binds_it PASSED
test_step_6_two_identical_devices_and_two_boards_match_none_and_unplug_names_one PASSED
test_step_7_the_route_answers_null_sections_for_a_board_with_no_data PASSED
test_step_7_after_a_clean_check_the_route_says_checked_with_no_mismatch PASSED
test_the_board_matched_event_has_one_payload_shape XFAIL
======================== 5 passed, 2 xfailed in 32.22s =========================
```

Pasted output (vitest, B4 panel): `BoardBrainPanel.test.tsx (8 tests)`, 8 passed, including "draws no
section whose data is null", "draws no limits line when only limits are empty" and "says checked, no
mismatch when the check found nothing".

## Steps and verdicts

1. **Sync (fixture): PASS.** KiCad source `motor_driver` with 16 components and 19 nets; folder with `fw/`.
   The registry offers `hardware.board_pin_map`, `hardware.check_firmware_against_board`, `hardware.add_board`.
2. **`board_pin_map` rows: PASS.** One row per net, as the netlist states (4 contract points of the brief):

   | net      | pin  | far end | detail                      |
   | -------- | ---- | ------- | --------------------------- |
   | M1_PWM   | PA8  | U2      | IN1                         |
   | ISENSE   | PB0  | U2      | shunt R12, 10 mOhm, gain 20 |
   | ENC_A    | PA0  | J2      | pin 1                       |
   | ENC_B    | PA1  | J2      | pin 2                       |
   | CAN_RX   | PA11 | U3      | R                           |
   | CAN_TX   | PA12 | U3      | D                           |
   | DRV_TEMP | PA4  | TH1     | pin 1                       |

   Board `motor_driver`, `kicad:motor_driver`, 16 and 19. Limits: `current_a` 60 A `kicad:Q1`,
   `current_scale` 0.2 V/A `kicad:R12`, `sense_gain` 20 V/V `kicad:U2`. Expected parts: motor
   (J1, Q1-Q4), encoder (J2), current_sense (R12, U2), temperature (TH1), can_bus (J3, U3).

3. **`add_board` card: PASS.** Parked card "Add motor_driver as a board": no part written, the preview is
   pure (twice the same rows, runner not reached). After approval: 6 parts (the board plus 5 planned,
   roles motor, encoder, current_sense, temperature, can_bus), each planned part `lifecycle planned`,
   provenance `sol`, `attrs.expected_from = kicad:<refdes>`, hung off the board by a live manual
   `contains` edge; NO `same_as` edge exists; `current_a` 60 on the planned motor, provenance source
   `kicad:Q1`; event `hardware.board_added {expected_count 5, limit_count 3, bound false}`.
4. **Firmware check: PASS.** One mismatch `{kind pin, code PB1, schematic PB0, net ISENSE, line 5}`, one
   open finding `board.firmware_mismatch` (warning, source sol) with subjects the MCU and the net
   `ISENSE`; no card, no part written; `attrs.firmware_check` on the board part holds 1 mismatch.
   The sentence "The code reads pin on PB1. The schematic routes ISENSE to PB0." is composed by
   `BoardBrainPanel.tsx:99` from this evidence (not stored server side).
   **4b. Resolution: PASS.** The scratch copy changed PB1 to PB0, the check re-run: `mismatches []`,
   the finding is `resolved`, `attrs.firmware_check` has `mismatches []`, `checked >= 1`; two
   `hardware.firmware_checked` events (counts only).
5. **Plug-in of 0483:5740 serial A: PASS.** `inspect_device` answers headline "An STM32 board is plugged
   in, and this design uses one." (family only, never "U1") and `board_match {component_id U1's id,
part_id null, family "an STM32"}`. `add_board` with that `inspection_id` parks card #13 "This is your
   motor_driver board" with a Device row, writes nothing; approval creates the board and binds
   `usb:A` to its one `mcu` brain with provenance `detected`; events matched, added (bound true), matched.
6. **Two identical devices (A, B) and two designs: PASS.** Both inspections: `board_match null`,
   `board_candidates 2`, headline "an STM32". `add_board` with that inspection parks no card; nothing
   written. The watcher's tick diff (frame before `{A, B}`, after unplugging A `{B}`) names A.
   (The `ask_user` text itself is the model's; no model ran, so the question was not rendered.)
7. **B4 data without data: PASS.** The route for a board with no check and no device: `firmware_check`
   null, `hardware {"state": "not_seen"}`; with the schematic chip gone, `why`, `pins`, `expected`,
   `limits` are all null. After a clean check: `firmware_check.mismatches == []`, `checked >= 1`,
   7 pin rows. The vitest suite above draws no section for a null.
8. **Model calls 0: PASS.** Gateway trapped (no call) and no `usage` row in `credit_ledger`, at the
   end of steps 1-4, 5 and 6. Port opens 0 (the runner raises on any open).

## Defects found in merged code (both FIXED in `4f0d1fc7`; the two tests now pass, no xfail)

- **D1. The finding's `evidence.file` is not the firmware path.**
  `packages/api/src/solus_api/hardware/boards.py` (`_raise`, evidence = the mismatch) and the
  extractor use the opaque `source_ref` (`source:<uuid>`) as `file`. Input: check of a folder holding
  `fw/motor_driver/motor_driver.ino`. Wrong output: `evidence.file == "source:<uuid>"`. Expected by
  `docs/api/hardware.md` ("`file` `fw/motor_driver/motor_driver.ino`"): the file path, so "Show in
  code" and file:line can be shown. Test `test_the_finding_evidence_names_the_firmware_file`.
  **Fixed:** the file is named by its base name only (`motor_driver.ino`), never a local path; a
  name that is not a plain token falls back to the opaque ref.
- **D2. `hardware.board_matched` has two payload shapes.**
  `packages/api/src/solus_api/hardware/inspections.py:405` emits `{"candidates": 1, "matched": true}`;
  `hardware/board_writes.py:294` emits `{"candidate_count": 1, "matched": true}`; the plan says
  `{candidate_count, matched}`. Input: one inspection then its card approved. Test
  `test_the_board_matched_event_has_one_payload_shape`. **Fixed:** one shape, `{candidate_count,
matched}`, from the inspection and the card alike.
- Known at the time: the real `LocalHardwareSources.read_source` refused a `.ino`. Fixed in P9-T8
  (the reader admits `.ino .c .cc .cpp .h .hpp`) and P9 review lane C (the desktop picker too). The
  test still reads through an injected reader; the real local folder path is owed at P10.

## Deviations and notes

- The unplug step is shown by the watcher's frame diff only; it is a fallback prompt, no board pin is
  written (blink deferred).
- The KiCad sync is `seed_board` (real parser and mapping, rows written directly), not a connector
  sync run; the stale-card path is covered in `test_hardware_board_card.py`.

## Owed at P10 (real hardware, nothing here is a hardware proof)

- A real STM32 board's USB ids (the table has `0483:5740` and `0483:DF11` from ST's published ids, never
  seen on a device here) and its real serial.
- A real KiCad project's sync through the KiCad connector, rather than the fixture netlist.
- Real firmware: a real `.ino` or C file through the real local reader (the `.ino` refusal in the
  known gap must be settled first), and the PB1 against PB0 mismatch on the user's own code.
- Two real identical boards plugged in: the unplug question rendered by SOL and the watcher naming the pulled board.
- B4 on screen with a connected board (state `connected`, `last_seen`), and the app card walk.
- The prompt budget re-measure (T8) against a live provider turn.
