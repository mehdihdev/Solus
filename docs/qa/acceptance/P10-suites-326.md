# P10 suites: the whole ticket (SOLUSDEV-326)

Named `P10-suites-326.md`; `FINAL-*` belong to SOLUSDEV-321 and are left alone. Branch
`SOLUSDEV-326-robot-onboarding`, code at `9f601413` (every P1–P10 code and test change). After it
only documents were merged (`506e3707`, the completion report's whole-ticket part and the 330
coordination note), and none of the suites reads them.

No hardware is connected (user, 2026-11-21: "I don't have any live hardware right nnow connected to
it, so just simulate for now"): no port, `/dev` node, server or model provider was touched (model
calls: 0). Every slice ran one after another, one pytest process at a time, as `env -u VIRTUAL_ENV uv
run --no-sync pytest -q -p no:cacheprovider -n 4 …` from `/home/beeboss/Solus`; the API slice set
`SOLUS_TEST_DATABASE_URL` inline to `solus_test_d7fa72c2_p8m`. `-n 4`: another session ran its own
`-n 8` suites in its own checkout for most of the window, which is the API slice's wall time.

## Verdict

**Every suite passes; nothing failed.** Run 2026-11-22 13:46–16:11 EST.

| Slice                                                              | Command                                                                  | Result (pasted)                                              | Wall     |
| ------------------------------------------------------------------ | ------------------------------------------------------------------------ | ------------------------------------------------------------ | -------- |
| API                                                                | `-n 4 packages/api/tests`                                                | `16117 passed, 13 skipped, 8 warnings in 8423.39s (2:20:23)` | 2 h 20 m |
| livebench                                                          | `-n 4 livebench/tests`                                                   | `1883 passed, 3 skipped, 8 warnings in 43.60s`               | 44 s     |
| companion and libs                                                 | `-n 4 packages/companion/tests libs`                                     | `889 passed in 7.59s`                                        | 8 s      |
| integrations (code fork included), reasoning, CI config, contracts | `-n 4 integrations reasoning infrastructure/ci/tests packages/contracts` | `3801 passed, 21 skipped, 1 xfailed in 85.39s (0:01:25)`     | 1 m 25 s |
| ruff                                                               | `ruff check .`                                                           | `All checks passed!`                                         |          |
| mypy                                                               | `mypy packages/api/src packages/companion/src livebench/src`             | `Success: no issues found in 785 source files`               |          |
| openapi                                                            | `make gen-openapi`, then prettier, then `git status`                     | no drift                                                     |          |
| gitleaks                                                           | `63735f6a..HEAD` with `.gitleaks.toml`                                   | `no leaks found`                                             |          |
| desktop types                                                      | `NODE_OPTIONS=--max-old-space-size=1536 pnpm typecheck`                  | 0 errors besides the known `zipReader.ts` yauzl ones         |          |
| desktop tests                                                      | `npx vitest run`                                                         | `Test Files 660 passed (660)`, `Tests 7368 passed (7368)`    |          |
| lint                                                               | `pnpm lint`                                                              | 0 errors                                                     |          |

In all: **30,058 tests passed** (16,117 API, 1,883 livebench, 889 companion and libs, 3,801
integrations and the rest, 7,368 desktop), 37 skipped, 1 expected failure, 0 failed.

## Not run here

- The real-sandbox run of the code fork (`SOLUS_REQUIRE_SANDBOX=1 -m real_sandbox`): P10 changed no
  file under `integrations/mcp`; the last run is in `P6-suites.md`.
- The code fork from its own provisioned interpreter: `make mcp-forks` has not been run on this
  machine (owed; see the completion report, "Whole ticket", section 11). The fork's tests ran from the
  main environment above.
- Anything on real hardware: every hardware item is SIMULATED or FIXTURE
  (`P10-acceptance-326.md`), and the live checks are listed as owed.
