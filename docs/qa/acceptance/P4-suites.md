# P4 suites (SOLUSDEV-326)

Code under test: `2fd43aea103035d4c79a35eb813738dbf848bf23` (branch `SOLUSDEV-326-robot-onboarding`). P4 is the 9 commits `49790335..2fd43aea` (`547f3118` first, `2fd43aea` last) on top of `49790335`, the merge of origin/main's P1–P3 squash `024d0ee4`. The commit that adds this file changes nothing else. Run 2026-11-17 06:05–06:13 EST.

P4 ("Hardware in the Workspace graph") is desktop-only: 31 files under `apps/desktop/src/renderer/src` and 5 docs. Nothing under `packages/api/`, `packages/contracts/`, `docs/contracts/`, `DECISIONS.md` or `features/bench/` changed (`git diff --name-only 49790335..HEAD -- <those paths>` prints nothing), so these are the suites CI runs for a desktop change; the pytest slices of `P3-suites.md` were not re-run.

Method: one suite at a time, in the order below, from `/home/beeboss/Solus`. No server, worker, container or hardware was started or opened, and no model provider was called. Raw logs (kept locally, not committed): `/tmp/claude-1000/-home-beeboss-Solus/3c0d4d93-87aa-46c7-acd5-36655807c6f4/scratchpad/p4/*.log`.

## Verdict

**All six suites pass. No P4 regression, no fix commit, no pre-existing failure.**

## Slices

| #   | Command (from `/home/beeboss/Solus`)                                            | Result (pasted)                                                                                                                                                                                                                                                                            | Wall |
| --- | ------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ---- |
| 1   | `pnpm -s lint` (root `eslint .`)                                                | `✖ 266 problems (0 errors, 266 warnings)`, exit 0                                                                                                                                                                                                                                         | 9 s  |
| 2   | `NODE_OPTIONS=--max-old-space-size=1536 pnpm typecheck`                         | `packages/shared-types typecheck: Done`, `apps/desktop typecheck: Done` (`typecheck:node` and `typecheck:web`): no diagnostics, exit 0                                                                                                                                                     | 13 s |
| 3   | `pnpm test` (`pnpm -r --if-present test && pnpm test:env`)                      | exit 0. `apps/web`: `# tests 22`, `# pass 22`, `# fail 0`. `packages/shared-types`: `Test Files 12 passed (12)`, `Tests 322 passed (322)`. `apps/desktop`: `Test Files 636 passed (636)`, `Tests 6999 passed (6999)`, `Duration 41.34s`. `test:env`: `# tests 31`, `# pass 31`, `# fail 0` | 43 s |
| 4   | `uv run ruff check .`                                                           | `All checks passed!`                                                                                                                                                                                                                                                                       | <1 s |
| 5   | `uv run --no-sync mypy packages/api/src packages/companion/src`                 | `Success: no issues found in 609 source files`                                                                                                                                                                                                                                             | <1 s |
| 6   | `make gen-openapi` (also runs the desktop `gen:api`), then `git status --short` | No drift (below)                                                                                                                                                                                                                                                                           | 5 s  |

**Desktop:** 636 test files, 6,999 tests, all passed (P3: 629 / 6,886; +7 files, +113 tests). Shared-types: 12 files, 322 tests. Web: 22 tests. Env scripts: 31 tests.

Also run: `npx --no-install prettier --check` over the 36 files P4 changed: `All matched files use Prettier code style!`.

## OpenAPI (slice 6)

`make gen-openapi` writes unformatted output, so `git status --short` listed `packages/api/openapi.json` and `apps/desktop/src/renderer/src/lib/api/schema.ts` as modified. For each, `npx --no-install prettier <file> | diff - <(git show HEAD:<file>)` printed nothing: the formatted output is HEAD's, byte for byte. Both files were then put back with `git restore` (the only restore in this run), after which `git status --short` printed nothing.

## Lint (slice 1)

The root config is the one CI runs; `complexity` (≤ 10 per function) is an error there, and there are none. The 266 warnings are `max-lines-per-function` and similar advisory rules; they do not fail CI. (The 34 errors `P3-suites.md` records came from a different command, the desktop package's own eslint over three feature folders, which CI does not run.)

## Pre-existing failures

None in these suites. The 19 Python test failures recorded in `P1-suites.md`, `P2-suites.md` and `P3-suites.md` (16 from main, 2 in the code fork, 1 bench-dependent) are in pytest slices that P4 neither touched nor re-ran.
