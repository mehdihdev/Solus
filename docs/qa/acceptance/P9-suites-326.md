# P9 suites (SOLUSDEV-326)

Named `P9-suites-326.md` because SOLUSDEV-322 owns the other `P9-*` records. Branch
`SOLUSDEV-326-robot-onboarding`. P9 ("a board the user designed") is `feddb874..81ac2ee9`. Fixtures
only: no hardware is connected (user, 2026-11-21: "just simulate for now"); the board is the
motor-driver KiCad fixture read by the real parser, devices are simulated `0483:5740` entries, and
no port, `/dev` node or model provider was touched (model calls: 0).

Method: `env -u VIRTUAL_ENV uv run --no-sync pytest -q -p no:cacheprovider -n 4 …` from
`/home/beeboss/Solus`, `SOLUS_TEST_DATABASE_URL` inline to `solus_test_d7fa72c2_p8m`. `-n 4`: another
session ran its own `-n 8` suites in its own checkout for the whole window (2 h 40 min for the API).

## Verdict

**No failure remains.** The full run on `2199ff0b` (every P9 task and both review-fix rounds) found
one failure, a P8 ordering test that pinned `hardware.run_routine` immediately before the SSH host
cards, where P9's `hardware.add_board` now sits (`81ac2ee9`). The last security-confirm items
(`10598909`), the entity-cap refusal (`ecb5c420`), the docs and the P10 test merged after the run;
their files were re-run (below).

## Full run (code at `2199ff0b`)

| Suite     | Command                   | Result (pasted)                                                        | Wall     |
| --------- | ------------------------- | ---------------------------------------------------------------------- | -------- |
| API       | `-n 4 packages/api/tests` | `1 failed, 16103 passed, 13 skipped, 8 warnings in 9576.51s (2:39:36)` | 2 h 40 m |
| livebench | `-n 4 livebench/tests`    | `1883 passed, 3 skipped, 8 warnings in 41.12s`                         | 41 s     |
| ruff      | `ruff check .`            | `All checks passed!`                                                   |          |
| mypy      | api, companion, livebench | `Success: no issues found in 785 source files`                         |          |
| openapi   | `make gen-openapi` drift  | none                                                                   |          |
| gitleaks  | `feddb874..HEAD`          | `no leaks found`                                                       |          |
| desktop   | `pnpm typecheck`          | 0 errors besides the known `zipReader.ts` yauzl ones                   |          |
| desktop   | `npx vitest run`          | `Test Files 660 passed (660)`, `Tests 7368 passed (7368)`              |          |
| lint      | `pnpm lint`               | 0 errors                                                               |          |

## After the run

| Check                                                                                                               | Result                                              |
| ------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------- |
| all P9 test files incl. `test_board_service_bounds.py` (NEW-1, NEW-2, entity cap) and `test_p9_board_acceptance.py` | `157 passed`, then `50 passed` after the entity cap |
| `test_p10_onboarding_acceptance.py` (P10-T1, simulated onboarding chain)                                            | `9 passed`                                          |
| `test_hardware_run_routine.py`, `test_hardware_routine_registration.py` after `81ac2ee9`                            | `51 passed`                                         |
| mypy on every touched source file                                                                                   | clean                                               |

The whole tree runs once more as the P10 final record (`P10-suites-326.md`).

## Reviews and their fixes

- Phase-4 code review and security review: FAILED. High: the schematic analysis was quadratic and
  ran on the API's event loop (a 4,003-entity hostile netlist: ~12 s per board). Medium: a hidden
  design leaked through the mismatch finding; chip match applied its limit before the family filter;
  bitrate fields with unit words, substring net matching, resolution across nets, whole-design
  scope with two chips. Fix round 1: `810c091c`, `c6b6fece`, `ef32f8d6`, `f17b9b1c`.
- Security re-review: FAILED. High: a timed-out analysis kept running, so a few requests exhausted the
  process's default thread pool for every tenant; a schematic shape still took 158 s. Fix round 2
  (`6b95834e`): the analysis stops at its deadline, runs on a dedicated 2-worker pool (one reading
  per team, 429 when full), and that shape takes 0.21 s.
- Security confirm: PASS; NEW-1 (a hidden design's mismatch rows stored on a shared board part),
  NEW-2 (busy teams refused before loading) and NEW-4 fixed in `10598909`. Accepted residual: the
  two global reading slots can briefly refuse another team (≤ ~5.5 s each).
- Commit security checks during the phase: finding visibility (acknowledged: subjects are
  team-visible KiCad entities), the per-net cap clamp (`f17b9b1c`).
