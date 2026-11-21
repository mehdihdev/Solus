# P5 suites (SOLUSDEV-326)

Code under test: `4ad6aab2` (branch `SOLUSDEV-326-robot-onboarding`). P5 is `2007aae9..HEAD`:
154 commits to `4ad6aab2` (the contract commit `2007aae9` is the base). The commits that add
this file and the completion draft change nothing else. Run 2026-11-19 04:25–06:55 EST.

P5 ("a microcontroller on serial") changes the code fork, the API, livebench, the companion and
the desktop, so every suite ran.

Method: from `/home/beeboss/Solus`, one pytest invocation at a time, each launch refused when
`pgrep -x pytest` printed anything (two exceptions are in Notes). API runs set
`SOLUS_TEST_DATABASE_URL=postgresql+asyncpg://solus:solus@localhost:5432/solus_test_d7fa72c2_p3fu`
inline and `--timeout 120`. The API suite ran in slices under `-n 8` (xdist gives each worker
its own `…_p3fu_gw<N>` database), plus one serial run in the gate's order. No device was opened
(`/dev/ttyUSB*` and `/dev/ttyACM*` were never touched), no server, worker or model provider was
started or called. Raw logs (local, not committed):
`/tmp/claude-1000/-home-beeboss-Solus/3c0d4d93-87aa-46c7-acd5-36655807c6f4/scratchpad/p5/*.log`.

## Verdict

**The whole API suite passes: 14,234 passed, 13 skipped, of 14,247 collected. Three failures
remain in the other Python suites, all pre-existing and environmental (two in the code fork,
one bench-dependent). Every CI job is green.**

Integration found and fixed one P5 regression that no earlier P5 run had caught: 32 migration
tests failed since `507068fa` (below). The 16 failures main's `f5042483` left are fixed too.

## CI jobs, as `.gitlab-ci.yml` runs them

| Job                 | Command                                                                                                                                                                                                                                                            | Result (pasted)                                                                                                                                                                                                                                             | Wall |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---- |
| `lint:node`         | `pnpm -s lint`                                                                                                                                                                                                                                                     | `✖ 269 problems (0 errors, 269 warnings)`, exit 0                                                                                                                                                                                                          | 9 s  |
| `typecheck:node`    | `NODE_OPTIONS=--max-old-space-size=1536 pnpm typecheck`                                                                                                                                                                                                            | `packages/shared-types typecheck: Done`, `apps/desktop typecheck: Done` (`typecheck:node` and `typecheck:web`), exit 0                                                                                                                                      | 14 s |
| `test:node`         | `pnpm test`                                                                                                                                                                                                                                                        | exit 0. `apps/web`: `# tests 22`, `# pass 22`, `# fail 0`. `packages/shared-types`: `Test Files 12 passed (12)`, `Tests 322 passed (322)`. `apps/desktop`: `Test Files 637 passed (637)`, `Tests 7036 passed (7036)`. `test:env`: `# tests 31`, `# pass 31` | 45 s |
| `lint:python`       | `uv run ruff check .`                                                                                                                                                                                                                                              | `All checks passed!`                                                                                                                                                                                                                                        | <1 s |
| `typecheck:python`  | `uv run --no-sync mypy packages/api/src packages/companion/src`                                                                                                                                                                                                    | `Success: no issues found in 614 source files`                                                                                                                                                                                                              | <1 s |
| `security:gitleaks` | `docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v /home/beeboss/Solus:/repo:ro -w /repo zricethezav/gitleaks:latest detect --source . --config .gitleaks.toml --no-banner --redact --log-opts="--full-history --diff-merges=separate origin/main..HEAD"` | `327 commits scanned.` `no leaks found`, exit 0 (at `6a6ec0e2`; the two later commits change four test files)                                                                                                                                               | 1 s  |

Also: `uv run mypy packages/api/src packages/companion/src livebench/src`:
`Success: no issues found in 710 source files`.

Desktop: 637 test files, 7,036 tests (P4: 636 / 6,999; +1 file, +37 tests).

## The H10 gate's own checks

The gate (`.claude/hooks/stop_validation_gate.sh`) takes every `.py` file in
`git diff --name-only main...HEAD` plus the working tree and runs, by path:

| Step                                           | Result                                        |
| ---------------------------------------------- | --------------------------------------------- |
| `uv run ruff check -q <141 files>`             | no output, exit 0                             |
| `uv run mypy --no-error-summary <141 files>`   | no output, exit 0                             |
| `uv run pytest -q` (repo root, serial, no env) | cannot finish inside the hook; see "The hang" |

The mypy step was the one reporting errors before integration (untyped test defs, `"Tool" has no
attribute "preview"`, an unused `type: ignore`, import-not-found for the fork's test helpers).
The earlier P5-C2b commits and `52669337` / `185e0660` cleared it; nothing uses
`ignore_missing_imports`, `ignore_errors` or a blanket ignore.

## Python suites

| #   | Command (all with `--timeout 120 -p no:cacheprovider`; API ones with the database URL above)                                | Result (pasted)                                                              | Wall   |
| --- | --------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------- | ------ |
| F   | `uv run pytest -q integrations/mcp/code/tests`                                                                              | `2 failed, 1812 passed, 16 skipped in 83.58s` (pre-existing, below)          | 84 s   |
| B   | `uv run pytest -q livebench/tests packages/companion/tests libs`                                                            | `1 failed, 1562 passed in 46.37s` (bench-dependent, below)                   | 47 s   |
| C   | `uv run pytest -q integrations --ignore=integrations/mcp/code reasoning infrastructure/ci/tests packages/contracts`         | `1599 passed, 1 skipped, 1 xfailed in 39.98s`                                | 41 s   |
| A1  | `-n 8 tests/acceptance tests/bom tests/contracts tests/corpus tests/sourcing tests/toolkb tests/test_[a-b]*.py`             | `1839 passed, 1 skipped, 11 warnings in 305.66s`                             | 309 s  |
| A2  | `-n 8 tests/test_[c-d]*.py` without `test_cad_store.py`                                                                     | `2537 passed in 225.66s`                                                     | 229 s  |
| A3  | `-n 8 tests/test_[e-g]*.py` (after the fix)                                                                                 | `1820 passed in 322.13s`                                                     | 325 s  |
| A4  | `-n 8 tests/test_h*.py` (after the fix)                                                                                     | `566 passed, 6 skipped in 155.72s`                                           | 159 s  |
| A5  | `-n 8 tests/test_[i-l]*.py` without `test_live_access.py`                                                                   | `1141 passed, 5 skipped in 265.57s`                                          | 269 s  |
| A6  | `-n 8 tests/test_[m-o]*.py`                                                                                                 | `2161 passed in 210.59s`                                                     | 214 s  |
| A7  | `-n 8 tests/test_[p-r]*.py` (before the second fix)                                                                         | `1 failed, 1393 passed, 1 error in 197.17s` (both accounted for in A11, A12) | 201 s  |
| A8  | `-n 8 tests/test_s[a-n]*.py`                                                                                                | `430 passed, 1 warning in 69.86s`                                            | 73 s   |
| A9  | `-n 8 tests/test_s[o-z]*.py`                                                                                                | `1212 passed, 1 skipped in 180.15s`                                          | 183 s  |
| A10 | `-n 8 tests/test_[t-z]*.py`                                                                                                 | `1 failed, 1063 passed in 206.00s` (timing under load; passes alone, below)  | 209 s  |
| A11 | serial `tests/test_*migration*.py` (after both fixes; a re-run of files already counted, for the fix)                       | `124 passed in 194.03s`                                                      | 199 s  |
| A12 | serial `tests -k test_qa_approver_decide`                                                                                   | `2 passed, 14245 deselected, 1 warning in 7.22s`                             | 12 s   |
| A13 | serial `tests/test_cad_store.py tests/test_live_access.py`                                                                  | `68 passed in 15.42s`                                                        | 19 s   |
| A14 | serial `tests/test_workspace_service_phase3.py::test_operation_deadline_cancels_sync_and_restores_eligibility`, three times | `2 passed` each time                                                         | 5 s    |
| S   | serial `uv run pytest -v packages/api/tests` under `timeout 1500` (the gate's order; see "The hang")                        | 1663 passed, 1 skipped, 0 failed, no pytest-timeout, when `timeout` ended it | 1500 s |

(`tests/` is `packages/api/tests/`.)

**API at `4ad6aab2`: 14,234 passed, 13 skipped, of 14,247 collected** (`pytest --collect-only`:
`14247 tests collected`). Passed: A1 1,839 + A2 2,537 + A3 1,820 + A4 566 + A5 1,141 + A6 2,161 +
A7 1,393 + A8 430 + A9 1,212 + A10 1,063 + A13 68, plus the three A7/A10 leftovers:
`test_robot_categories_migration.py::test_chain_upgrade_…` (fixed, passes in A11), the two
`test_qa_approver_decide.py` tests (A12) and the deadline test (A14). P3 recorded 13,477
collected (+770).

**Whole repo:** API 14,234 + F 1,812 + B 1,562 + C 1,599 = 19,207 Python tests passed.

## Ratchets

Run again in one serial invocation after all fixes: **`303 passed in 155.75s`** over
`test_sol_runtime.py` (the sanctioned `invoke` sites and the `.invoke_stored(` sites),
`test_vendor_hygiene_api.py`, `livebench/tests/lb_vendor_hygiene_test.py`,
`test_hardware_cards.py` (`test_no_card_tool_can_auto_run`), `test_sol_turn_limits.py`,
`contracts/test_field_manifest.py`, `test_capability_hygiene.py`, `test_model_call_sites.py`,
`test_turn_budget.py`, `acceptance/test_sim_acceptance.py`, `test_machine_writes.py`,
`test_command_auto_run.py`, `test_project_settings_migration.py`,
`integrations/mcp/code/tests/test_code_provenance.py` (sign-offs blank, review a draft) and
`test_code_allowlist_shape.py`.

| Ratchet                  | Result                                                                                                                                                                                                                                                                                                       |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Migrations chain         | A11: `124 passed` over the 16 `test_*migration*.py` files                                                                                                                                                                                                                                                    |
| Single alembic head      | `cd packages/api && uv run alembic heads`: `a32600000003 (head)`, exactly one                                                                                                                                                                                                                                |
| `make gen-openapi` drift | None. `git status --short` listed `packages/api/openapi.json` and `apps/desktop/src/renderer/src/lib/api/schema.ts`; for each, `npx --no-install prettier <file>` compared equal to `git show HEAD:<file>` (`diff -q` printed nothing). Both were put back with `git restore` (the only restore in this run) |
| Lockstep deny tables     | inside F, `test_code_command_deny.py` (the cross-check also holds `PROJECT_RUNNERS`); no failure                                                                                                                                                                                                             |

None of the never-weaken items was touched: integration changed four test seeds and two
config files.

## Fixed here

| Commit     | What                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| ---------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `70c50ccc` | Main's `f5042483` test debt: `test_turn_budget.py` expects `thinking_chars` on the completed event, and `ScriptedModel.stream()` in `acceptance/test_sim_acceptance.py` takes `show_thinking`. Tests only. The production code is right: `f5042483` adds both on purpose (`routers/sol.py`, `agent/runtime.py`). Verified here: both files pass (in A1, A10 and the ratchet run). These were the 16 "pre-existing" failures of P1–P3.                                                                                                  |
| `52669337` | Root `pyproject.toml`: `explicit_package_bases = true` and a `mypy_path` listing every bare-import root, so the fork's rootless test helpers (`code_paths`, `sandbox_fixture`, `venv_fixture`, `test_ros2_reads`, `test_arduino_chip`) resolve by bare name. Two `type: ignore[import-not-found]` comments removed. Verified here: the gate's by-path mypy and both package-level mypy commands are clean.                                                                                                                             |
| `185e0660` | `test_machine_writes.py:125`: the unused `type: ignore` removed.                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `6a6ec0e2` | `.gitleaks.toml`: the fork tests' made-up ownership token (`"0123456789abcdef" * 2`) is allowed by value. Verified here: `no leaks found` over `origin/main..HEAD`.                                                                                                                                                                                                                                                                                                                                                                    |
| `b33b72d0` | **P5 regression.** `507068fa` added `projects.settings` to the ORM `Project`. The hardware-migration fixture seeds a database migrated only to `a25100000001` and inserted its project through the ORM, whose INSERT names every mapped column: `UndefinedColumnError: column "settings" of relation "projects" does not exist`. 28 tests failed (22 in `test_hardware_data_migration.py`, 6 in `test_hardware_migration_constraints.py`). The seed now inserts the project by SQL, as the same file already does for `solus_entries`. |
| `4ad6aab2` | The same cause in three more seeds: `test_robot_categories_migration.py` (1 failure), `test_search_index_migration.py` (2) and `test_solus_sections_migration.py` (1). All four files now share one `insert_project` in `test_hardware_data_migration.py`, the module they already import their fixtures from.                                                                                                                                                                                                                         |

The four made in the stopped run (`70c50ccc`, `52669337`, `185e0660`, `6a6ec0e2`) were verified,
not redone. The two new ones were red first (A3/A4's first run: `28 failed, 2358 passed,
6 skipped`; A7; the first A11: `3 failed, 121 passed`) and are test-only: a production change
would be wrong, since a migration test must seed the old schema.

Why no earlier P5 run saw the 32 failures: the P5 workflows ran targeted files, and these
tests error at setup without `SOLUS_TEST_DATABASE_URL`, which the per-edit hook never sets.

## The hang

The gate's `uv run pytest -q` was reported hung twice at the 300 s pytest-timeout, once in an
async test body and once in an async fixture finalizer. The stopped run suspected a Postgres
lock queue. **Confirmed as the mechanism, and it needs a second suite on the same database. It
does not reproduce serially. No code was changed for it.**

Evidence:

1. **A serial run in the gate's order is clean.** Run S above: the same collection order as
   the gate, alone on its database, 1,500 s (the gate is killed at 900 s): 1,663 passed, no
   failure, no timeout.
2. **No test leaves a session behind at teardown.** A diagnostic plugin (local, not committed)
   listed every other non-idle session in the test database just before each per-test
   `TRUNCATE`. Over run S and all ten `-n 8` slices (every API test) it logged 9 rows, all
   autovacuum workers (`VACUUM ANALYZE pg_catalog.pg_class`, `ANALYZE public.<table>`). No leaked session, transaction or lock in
   any fixture teardown.
3. **A gate run that overlapped this one was watched.** `pg_stat_activity` was sampled every
   5 s for 9 minutes of a gate run on `solus_test_d7fa72c2` (04:31–04:40). No transaction older
   than 5 s appeared. That run did not hang; the hook's 900 s limit killed it.
4. **The queue itself, shown with three sessions in one process** (asyncpg, no pytest, on the
   test database, every wait bounded by `lock_timeout`; the output below has the backend pids replaced by
   the session letters and a note added per line):

   ```
   A state      : idle in transaction
   B blocked by : [A]   (TRUNCATE projects, waiting for A's ACCESS SHARE)
   C blocked by : [B]   (a plain SELECT, queued behind the waiting TRUNCATE)
   C read -> LockNotAvailableError after its lock_timeout
   B truncate -> LockNotAvailableError after its lock_timeout
   after A ends : C reads 0 rows at once
   ```

   A is a test's own session (the `db` fixture) after a read. B is another suite's per-test
   teardown. C is the app under test, in A's own test, on another pooled connection. A is idle
   in the client waiting for C, so Postgres sees no deadlock and nothing ends the wait. The
   first suite is stuck in a test body and the second in a fixture finalizer: the two
   signatures that were reported. When one of them is killed at 300 s the other's test fails on
   the spot, which is why the saved gate trace shows the main thread formatting a failure when
   its own timer fired.

Where the second suite comes from: the gate runs with no `SOLUS_TEST_DATABASE_URL`, so every
gate run in this checkout uses `solus_test_d7fa72c2`. The Stop hook fires on every controller
turn end and each run holds pytest for up to 15 minutes; four started during this integration.
Two that overlap, or any agent run on the default database, share that database.
`conftest.py`'s docstring already says two suites in one checkout must not share one.

What a human could change (not done here: `.claude/**` is off limits and the conftest change is
a design choice): give the gate its own database name per run, or have the API `conftest.py`
take a session advisory lock and refuse a second suite on the same database in seconds
instead of interleaving `TRUNCATE`s.

Separately, the gate's pytest step cannot finish even alone: the serial suite needs far longer
than the hook's 900 s (run S covered 1,664 of 14,247 API tests in 1,500 s).

## Failures that remain (pre-existing, not P5)

| Test id                                                                                                               | Why                                                                                          |
| --------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------- |
| `integrations/mcp/code/tests/test_code_process_tree.py::test_one_shot_command_cannot_leave_a_setsid_descendant`       | Code fork, host-environmental. Recorded in `P1-suites.md`, `P3-suites.md`, `FINAL-tally.md`. |
| `integrations/mcp/code/tests/test_code_sandbox.py::test_foreign_writable_covers_tmp_and_caches_but_not_the_workspace` | Code fork, host-environmental (`~/.local/share/uv`). Same records.                           |
| `livebench/tests/lb_passive_test.py::test_live_enumeration_reports_the_real_ch343_as_bridge_with_unknown_mcu`         | The bench has no CH343 plugged in. The test enumerates only and opens no port. Same records. |

## Notes

- **`test_qa_approver_decide.py` cannot be collected in a slice.** It imports
  `scripts.qa_approver`, which resolves only after another test module has put the repository
  root on `sys.path`. Alone or in the `test_[p-r]` slice it errors at collection; in a
  whole-directory collection it passes (A12). The file and `scripts/qa_approver.py` are
  identical on `origin/main`. Not changed here.
- **`test_cad_store.py` and `test_live_access.py` cannot run under xdist** (uuid4 in
  parametrize ids), as P1–P3 recorded. They ran serially (A13).
- **A10's one failure is timing under load.** The test gives a sync a 0.15 s deadline. A gate
  run started at 06:25:33, 25 s into A10, and shared the CPU. The test is identical on
  `origin/main` and passes alone three times (A14).
- **Two launches overlapped a gate run** (a `pytest -q` on `solus_test_d7fa72c2`, never this
  run's database): the first A3/A4 run (05:26, its pre-check printed the gate's PID and the
  command did not stop) and A10 (the gate started after it). A3 and A4 were re-run alone. Every
  later launch stops when the pre-check prints a PID. Gate runs started at 04:25, 05:25, 05:55
  and 06:25.
- A first serial attempt at `test_[a-c]*.py` was stopped at 19 % after 10 minutes with no
  failure; the `-n 8` slices replaced it.
- `ruff format --check .` would reformat three files (`libs/solus-telemetry/python/tests/test_public_mirror.py`,
  two under `packages/contracts/python/`). CI does not run it and P5 did not touch them.
- `make gen-openapi` writes unformatted output; drift is judged against prettier's output, as
  in P3 and P4.
