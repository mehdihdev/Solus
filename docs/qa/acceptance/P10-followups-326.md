# P10 follow-ups: suites (SOLUSDEV-326)

The work done after P10 on the user's answers of 2026-11-22 (recorded in the completion report,
"Whole ticket", section 13): the busy-port card naming the program with "Try again", Remove for a
lone part, the interrupted-routine line and SOL's context line, the Live Bench Stop timing, the
development-only simulated arm, and the ADR-043 clarification. Branch
`SOLUSDEV-326-robot-onboarding`, `c080d160..7bd053fa`. No hardware, port, `/dev` node or model
provider was touched (model calls: 0).

Method as in `P10-suites-326.md`: one pytest process at a time, `-n 4`, the API slice on
`solus_test_d7fa72c2_p8m`; another session ran its own `-n 8` suites for most of the window.

## Run 1 (code at `21a3e69a`, every follow-up merged)

| Slice                                         | Result (pasted)                                                        |
| --------------------------------------------- | ---------------------------------------------------------------------- |
| API                                           | `6 failed, 16158 passed, 13 skipped, 8 warnings in 8258.79s (2:17:38)` |
| livebench                                     | `1913 passed, 3 skipped, 8 warnings in 41.88s`                         |
| companion and libs                            | `889 passed in 7.26s`                                                  |
| integrations, reasoning, CI config, contracts | `3801 passed, 21 skipped, 1 xfailed in 103.76s (0:01:43)`              |
| ruff, mypy (790 files), gitleaks              | clean                                                                  |
| openapi                                       | drift: the interrupted-routine routes were not regenerated             |
| desktop                                       | typecheck 9 errors, vitest 5 failed files, lint 1 error                |

What it found, all fixed in `7bd053fa`:

- **Compiler output committed into the desktop source.** `482bc240` (the Remove button) carried
  2,837 files a `tsc -b` run had written beside every `.ts` (`.js` and `.d.ts`), and it overwrote
  the hand-written `apps/desktop/src/preload/index.d.ts`, so `window.solus` lost its type. The
  outputs are removed, the declarations restored, and `.gitignore` now ignores
  `apps/desktop/src/**/*.js`.
- **The one-dispatcher ratchet** (`test_sol_runtime.py::test_only_the_gated_dispatcher_reaches_registry_invoke`):
  `hardware.port_busy`'s Try again called `InspectDevice.invoke`. The inspection body is now
  `InspectDevice.listen`, called by `invoke` and by the approved card's run.
- **Four tests pinned the old `device_busy` details** (`test_bench_router`, `test_firmware_presence`,
  `test_hardware_detect`, `test_local_runtime`): the details now carry `program`.
- **`test_live_streams.py::test_an_expired_token_ends_the_account_stream_at_reverification`**
  passed on its own re-run (timing under load); nothing changed.
- **openapi.json and schema.ts** regenerated.

## After the fixes (code at `7bd053fa`)

| Check                                                                                                                                        | Result                                                    |
| -------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------- |
| the six failing tests' files plus `test_hardware_busy_card`, `test_hardware_onboarding`, `test_hardware_expected_route`, `test_live_streams` | `196 passed`                                              |
| desktop `pnpm typecheck`                                                                                                                     | 0 errors besides the known `zipReader.ts` ones            |
| desktop `npx vitest run`                                                                                                                     | `Test Files 661 passed (661)`, `Tests 7380 passed (7380)` |
| `pnpm lint`                                                                                                                                  | 0 errors                                                  |
| ruff, mypy on the touched files                                                                                                              | clean                                                     |
| API full slice                                                                                                                               | `16164 passed` (run 2)                                    |

## Run 2 (code at `7bd053fa`): API

Run 2026-11-22 20:19–22:08 EST, same command and database as run 1.

`16164 passed, 13 skipped, 8 warnings in 6539.19s (1:48:59)`

**Nothing failed.** With the slices of run 1 that the fixes did not touch and the checks above, every
suite passes on `7bd053fa`.
