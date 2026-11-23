# P7 suites (SOLUSDEV-326)

Branch `SOLUSDEV-326-robot-onboarding`. P7 ("servo buses, steps by hand, a whole kit") is
`6f6900b5..3aefc287`: 54 commits, 151 files. Fixtures only: no hardware is connected to this machine
(user, 2026-11-21: "I don't have any live hardware right nnow connected to it, so just simulate for
now"), so every bus in these runs is the `servo_bus_sim` simulator behind the real transport, and
every camera is a fake sysfs tree. No port or `/dev` node was opened, no API, worker or desktop was
started, and no model provider was called (model calls: 0).

Method: `env -u VIRTUAL_ENV uv run --no-sync pytest -q -p no:cacheprovider -n 4 …` from
`/home/beeboss/Solus`, with `SOLUS_TEST_DATABASE_URL` set inline to
`solus_test_d7fa72c2_p7m`. `-n 4`, not 8: another session was running its own suites in a separate
checkout (`Solus-livebench`, its own database) at the same time, which also explains the API wall
time.

## Verdict

**No failure remains.** The full run found one failure, a test pinning the set of server-driven
tools that P7-T13 widened on purpose (`test_research_gating.py`); the pin was updated (`9d80f97f`).
The run was on `0729e0f9`; the review fixes that followed (below) were then verified by the targeted
slice, not by a second full API run.

## Full runs (code at `0729e0f9`)

| Suite     | Command                   | Result (pasted)                                                        | Wall   |
| --------- | ------------------------- | ---------------------------------------------------------------------- | ------ |
| API       | `-n 4 packages/api/tests` | `1 failed, 15725 passed, 13 skipped, 8 warnings in 4709.85s (1:18:29)` | 78 min |
| livebench | `-n 4 livebench/tests`    | `1649 passed, 3 skipped, 8 warnings in 40.09s`                         | 40 s   |

## After the review fixes (code at `9d80f97f`, then `3aefc287`)

| Check                                                                                                                                                           | Result                                                                                                                                                                                                          |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `-n 4 livebench/tests` plus 19 API files the fixes touch (guided steps, calibration, Stop limits, pins, cameras, gate, resume, research gating, vendor hygiene) | `1996 passed, 3 skipped` + the two files re-run after alignment `37 passed`                                                                                                                                     |
| `ruff check .`                                                                                                                                                  | `All checks passed!`                                                                                                                                                                                            |
| `ruff format --check .`                                                                                                                                         | 3 files would be reformatted; all three are unformatted on `origin/main` too (`libs/solus-telemetry/.../test_public_mirror.py`, `packages/contracts/.../connector.py`, `.../live_events.py`); not this branch's |
| `mypy packages/api/src packages/companion/src livebench/src`                                                                                                    | `Success: no issues found in 770 source files`                                                                                                                                                                  |
| `make gen-openapi` drift                                                                                                                                        | none                                                                                                                                                                                                            |
| gitleaks over `63735f6a..HEAD` with `.gitleaks.toml`                                                                                                            | `no leaks found`                                                                                                                                                                                                |
| desktop `pnpm typecheck`                                                                                                                                        | 0 errors besides the known `zipReader.ts` yauzl ones, after `3aefc287` (it caught the missing `usb_video` prefix)                                                                                               |
| desktop `npx vitest run`                                                                                                                                        | `Test Files 656 passed (656)`, `Tests 7329 passed (7329)`                                                                                                                                                       |
| root `pnpm lint`                                                                                                                                                | `0 errors, 279 warnings`                                                                                                                                                                                        |

Not run in P7: the code fork suites and the real sandbox (P7 changed nothing under
`integrations/mcp`), the companion suite (no companion change), `integrations`/`reasoning`.

## What the runs and reviews found, and the fixes

- **Cross-layer acceptance (P7-T18, on the simulator), fixed in `36fa6418`:** the torque-off step's
  check sent `{ids}` where the check reads `{expected}`, so every torque-off ended before writing;
  an ID plan in table order refused its own second motor (a new motor answers at ID 1, which step 1
  had set), so plans now go from the highest ID to the lowest; the simulator made two in-step
  motors at one ID look like one even when their replies differed.
- **Merge seams:** the bus handle lacked `calibration_blocker` (`9809a21f`); a LeRobot-specific check
  sat in the vendor-free facade (`e6612e99`); the Feetech driver lacked `bus_timeout_s` (`9b42cac0`).
- **Commit security check:** a camera held by a teammate's un-added part could be added twice
  (`0729e0f9`).
- **Code review:** a joint that wrapped past its end was saved as a partial range; a fault-flagged
  motor read as "unknown model" (`7232e0c6`).
- **Security review:** guided readings could be saved onto another arm or project, repeatedly, with
  no source on the card (now bound to project and adapter, used once, source on the card); Stop
  still counted against the global write bucket (now its own bucket; repeat rejects of a finished
  card are capped and add no turn); the driver accepted a lone `homing_offset` write (refused; the
  bus handle accepts only `id` and `torque_enable`); a poll could retarget a set-ID write; a step
  could park after its operation ended; `_own_op` did not check the project; pinned paths were
  compared unnormalized. Merged as `59aceea4`, `06249bca`, `061441b2`.
- **Accepted, not changed:** untrusted names in refusal text (clipped to one line) reach the model
  through the same tool-result channel as results; readings are bound by `device_ref`, which carries
  the adapter's USB serial or port, not by a separate identity record.
