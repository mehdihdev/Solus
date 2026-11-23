# P8 suites (SOLUSDEV-326)

Named `P8-suites-326.md` because SOLUSDEV-322 owns `P8-suites.md`. Branch
`SOLUSDEV-326-robot-onboarding`. P8 ("SOL-commanded motion: `hardware.run_routine`") is
`4294e6bf..4e43ce0c` on top of P7's record (`3caedbc3`). Fixtures only: no hardware is connected
(user, 2026-11-21: "just simulate for now"), so every bus is `servo_bus_sim` behind the real
transport. No port or `/dev` node was opened, no API, worker or desktop was started, and no model
provider was called (model calls: 0).

Method: `env -u VIRTUAL_ENV uv run --no-sync pytest -q -p no:cacheprovider -n 4 …` from
`/home/beeboss/Solus`, `SOLUS_TEST_DATABASE_URL` inline to `solus_test_d7fa72c2_p8m`. `-n 4`: another
session ran its own suites (`-n 8`, its own checkout and database) for the whole window, which is why
the API slice took 2 h 18 min.

## Verdict

**No failure remains.** The full run on `bd1e7822` (all P8 tasks and both review-fix rounds) found
four API failures and one lint error, all fixed in `4e43ce0c` and re-run:

- Three tests built limits the new PartLimits rule rejects (`test_envelope_units`, `test_envelopes`,
  `test_model_job`). They exposed a real regression: checking the rule on LOAD would make every
  config stored before it unreadable. The rule moved to the two config write routes (422) and
  `PartLimits.problem()`; a stored config with such values still loads (new test), and the motion
  planner, runner and driver refuse such values on their own.
- `test_finding_narration`: an ownerless session got a fan-out `on_raised` where it had none. It
  gets none again (no narrator is billed; a routine only runs on its caller's own session).
- `pnpm lint`: `BenchScreen` complexity 11 (the Live Bench Stop's robot ids); moved into a helper.

## Full run (code at `bd1e7822`)

| Suite     | Command                   | Result (pasted)                                                        | Wall     |
| --------- | ------------------------- | ---------------------------------------------------------------------- | -------- |
| API       | `-n 4 packages/api/tests` | `4 failed, 15940 passed, 13 skipped, 8 warnings in 8313.82s (2:18:33)` | 2 h 18 m |
| livebench | `-n 4 livebench/tests`    | `1859 passed, 3 skipped, 8 warnings in 43.74s`                         | 44 s     |
| ruff      | `ruff check .`            | `All checks passed!`                                                   |          |
| mypy      | api, companion, livebench | `Success: no issues found in 780 source files`                         |          |
| openapi   | `make gen-openapi` drift  | none                                                                   |          |
| gitleaks  | `3caedbc3..HEAD`          | `no leaks found`                                                       |          |
| desktop   | `pnpm typecheck`          | 0 errors besides the known `zipReader.ts` yauzl ones                   |          |
| desktop   | `npx vitest run`          | `Test Files 658 passed (658)`, `Tests 7345 passed (7345)`              |          |
| lint      | `pnpm lint`               | 1 error (`BenchScreen` complexity 11), 279 warnings                    |          |

## After the fixes (code at `4e43ce0c`)

| Check                                                                                                                              | Result                           |
| ---------------------------------------------------------------------------------------------------------------------------------- | -------------------------------- |
| the four failing files + `test_part_limits_validation`, `test_hardware_ownership`, `test_hardware_config`, `lb_motion_safety_test` | `148 passed`                     |
| `test_finding_narration`, `test_hardware_routine_registration`, `test_raised_fanout`                                               | `31 passed`                      |
| `test_part_limits_validation` (rewritten around `problem()` + a stored-config-still-loads test)                                    | `17 passed`                      |
| desktop `features/bench` vitest, `pnpm typecheck`, eslint on `BenchScreen.tsx`                                                     | `228 passed`, 0 errors, 0 errors |
| mypy on the touched source files                                                                                                   | clean                            |

Not run in P8: the code fork suites and the real sandbox (no `integrations/mcp` change), the
companion suite (no companion change), `integrations` / `reasoning`.

## Reviews and their fixes (before this run)

- Phase-4 code review and security review: FAILED (critical: a negative config `velocity_max` drove a
  joint without bound; high: a clamp after the reach check could reverse a move or exceed 20 % of
  the span; high: admission ran after the runner had prepared; and mediums). Fix round 1:
  `d7694ea3`, seam `c87268de`.
- Security re-review: all of the above closed; new high: trajectories ignored config `velocity_max`;
  mediums: bus users checked a routine only once; a Run's Stop missed a reservation. Fix round 2:
  `bd1e7822`.
- Commit security checks during the phase: imports drop `manifest.routine` (`58c0f62a`).
