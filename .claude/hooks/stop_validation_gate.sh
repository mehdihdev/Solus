#!/usr/bin/env bash
# Solus hooks H10+H11 — Stop
# H10: agent may not finish with a failing validation pass on its diff (lint, types, tests, secrets, duplication).
#      Scope: what THIS session changed (base recorded by H13 at SessionStart; fallback: merge-base with main).
#      Tests: only the Python packages those changes touch, against a throwaway database of this run
#      (named from the worktree and the run id, dropped afterwards). CI runs no Python tests: the full suite
#      runs locally before a push. When the session changed the code fork, its real-sandbox tests may not
#      skip on Linux (SOLUS_REQUIRE_SANDBOX=1): this gate is where Build auto-run's sandbox is proved.
#      Loop-guarded: after 3 forced continuations it allows stop with a loud warning.
# H11: advisory reminder about handoff artifacts (completion report + COWORK_QA file).
set -uo pipefail
INPUT="$(cat)"
command -v jq >/dev/null 2>&1 || exit 0
jqr() { printf '%s' "$INPUT" | jq -r "$1 // empty"; }
[[ ",${SOLUS_DISABLED_HOOKS:-}," == *",H10,"* ]] && exit 0

CWD="$(jqr '.cwd')"; CWD="${CWD:-$PWD}"
ROOT="$(git -C "$CWD" rev-parse --show-toplevel 2>/dev/null || echo "$CWD")"
cd "$ROOT" 2>/dev/null || exit 0
STATE="$ROOT/.claude/state"; mkdir -p "$STATE"
TO="$(command -v timeout || command -v gtimeout || echo "")"
twrap() { if [[ -n "$TO" ]]; then "$TO" "$@"; else shift; "$@"; fi; }

# Loop guard
ACTIVE="$(jqr '.stop_hook_active')"
COUNT=0; [[ -f "$STATE/stop_attempts" ]] && COUNT="$(cat "$STATE/stop_attempts" 2>/dev/null || echo 0)"
if [[ "$ACTIVE" == "true" && "$COUNT" -ge 3 ]]; then
  echo 0 > "$STATE/stop_attempts"
  echo "[H10] WARNING: validation still failing after 3 fix attempts — allowing stop. A HUMAN must review .claude/state/last_validation.md before this branch goes anywhere." >&2
  exit 0
fi

# Scope: what this session changed. H13 records HEAD at SessionStart under the session id; a session
# without that record (or with a base no longer in history) falls back to the merge-base with main.
SID="$(jqr '.session_id' | tr -cd 'A-Za-z0-9_-')"
BASE=""
[[ -n "$SID" && -f "$STATE/session_base/$SID" ]] && BASE="$(tr -cd '0-9a-f' < "$STATE/session_base/$SID")"
git cat-file -e "${BASE:-none}^{commit}" 2>/dev/null || BASE="$(git merge-base main HEAD 2>/dev/null || echo main)"
CHANGED="$( { git diff --name-only "$BASE" 2>/dev/null; git ls-files --others --exclude-standard 2>/dev/null; } | sort -u | sed '/^$/d' || true)"
if [[ -z "$CHANGED" ]]; then echo 0 > "$STATE/stop_attempts"; rm -f "$STATE/last_validation.md"; exit 0; fi
PY="$(printf '%s\n' "$CHANGED" | grep -E '\.py$' | while read -r f; do [[ -f "$f" ]] && echo "$f"; done || true)"
TS="$(printf '%s\n' "$CHANGED" | grep -E '\.(ts|tsx)$' | while read -r f; do [[ -f "$f" ]] && echo "$f"; done || true)"

# The Python package (test root) a changed path belongs to. Route plans count for the API: its parity
# tests read docs/api. Anything else (other docs, the desktop, config) selects no Python package.
pkg_of() {
  case "$1" in
    packages/api/*|docs/api/*) echo packages/api ;;
    packages/companion/*) echo packages/companion ;;
    packages/contracts/python/*|docs/contracts/*) echo packages/contracts/python ;;
    integrations/mcp/*/*) cut -d/ -f1-3 <<<"$1" ;;
    integrations/*/*) cut -d/ -f1-2 <<<"$1" ;;
    livebench/*) echo livebench ;;
    libs/*/*|reasoning/*/*) cut -d/ -f1-2 <<<"$1" ;;
    infrastructure/ci/*) echo infrastructure/ci/tests ;;
  esac
}
PKGS="$(printf '%s\n' "$CHANGED" | while read -r f; do pkg_of "$f"; done | sort -u | while read -r d; do [[ -d "$d" ]] && echo "$d"; done | tr '\n' ' ')"

# packages/api alone is ~14k tests (~35 min even with -n 8), so the gate runs only the API tests these
# changes reach: changed test files, test files that import a changed module, the parity tests of a
# changed route plan, and the fast ratchets. Every other package runs whole. CI runs everything.
api_tests() {
  local t=packages/api/tests
  {
    printf '%s\n' "$CHANGED" | grep -E "^$t/(.*/)?test_[^/]*\.py$"
    printf '%s\n' "$CHANGED" | grep -E '^packages/api/src/.*\.py$' | while read -r f; do
      local mod="${f#packages/api/src/}"; mod="${mod%.py}"; mod="${mod%/__init__}"; mod="${mod//\//.}"
      local parent="${mod%.*}" stem="${mod##*.}"
      grep -rlE --include='test_*.py' \
        "(^|[^A-Za-z0-9_.])${mod//./\\.}([^A-Za-z0-9_]|$)|from ${parent//./\\.} import .*\\b${stem}\\b" "$t"
    done
    printf '%s\n' "$CHANGED" | grep -E '^docs/api/' | while read -r d; do
      grep -rlF --include='test_*.py' "$(basename "$d")" "$t"
    done
    for r in test_sol_runtime.py test_vendor_hygiene_api.py contracts/test_field_manifest.py \
      test_sol_turn_limits.py test_capability_hygiene.py test_model_call_sites.py; do
      echo "$t/$r"
    done
  } 2>/dev/null | sort -u | while read -r f; do [[ -f "$f" ]] && echo "$f"; done | tr '\n' ' '
}
TARGETS="${PKGS/packages\/api /}"
[[ "$PKGS" == *"packages/api "* ]] && TARGETS="$TARGETS$(api_tests)"

FAIL=""
run() { local label="$1"; shift; local out; out="$("$@" 2>&1)" || FAIL+="### $label"$'\n'"$(printf '%s\n' "$out" | tail -30)"$'\n\n'; }
R=""; command -v uv >/dev/null 2>&1 && [[ -f "$ROOT/pyproject.toml" ]] && R="uv run"

# A throwaway database for this run only: solus_test_gate_<worktree>_<epoch>_<pid> (xdist workers add
# _gwN). Dropped on exit; this worktree's gate databases older than an hour (a killed run) go too.
WT="$(basename "$ROOT" | tr 'A-Z' 'a-z' | tr -c 'a-z0-9\n' '_' | cut -c1-16)"
GATE_PREFIX="solus_test_gate_${WT}_"
GATE_DB="${GATE_PREFIX}$(date +%s)_$$"
drop_gate_dbs() {
  [[ -n "$R" ]] || return 0
  $R python - "$GATE_DB" "$GATE_PREFIX" <<'PY' >/dev/null 2>&1 || true
import asyncio, re, sys, time

import asyncpg

run_db, prefix = sys.argv[1], sys.argv[2]


async def main() -> None:
    conn = await asyncpg.connect("postgresql://solus:solus@localhost:5432/postgres")
    try:
        rows = await conn.fetch("select datname from pg_database where starts_with(datname, $1)", prefix)
        for name in (row["datname"] for row in rows):
            stamped = re.fullmatch(re.escape(prefix) + r"(\d+)_\d+(?:_gw\d+)?", name)
            mine = name == run_db or name.startswith(run_db + "_gw")
            stale = stamped is not None and time.time() - int(stamped.group(1)) > 3600
            if mine or stale:
                await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    finally:
        await conn.close()


asyncio.run(main())
PY
}

if [[ -n "$PY" ]]; then
  run "ruff (changed .py)"  $R ruff check -q $PY
  run "mypy (changed .py)"  $R mypy --no-error-summary $PY
fi
if [[ -n "${TARGETS// /}" ]]; then
  trap drop_gate_dbs EXIT
  drop_gate_dbs  # sweep stale ones first
  export SOLUS_TEST_DATABASE_URL="postgresql+asyncpg://solus:solus@localhost:5432/${GATE_DB}"
  # 840 s < the hook's 900 s: a slow run fails with a report instead of being killed without one.
  # The code fork's real-sandbox tests (docs/api/code-command-execution.md section 3.1) fail instead of
  # skipping where the bubblewrap sandbox cannot be built. Linux only: macOS has no such sandbox by design.
  if [[ " $PKGS " == *" integrations/mcp/code "* && "$(uname -s)" == Linux ]]; then
    export SOLUS_REQUIRE_SANDBOX=1
  fi
  run "pytest (${PKGS% })" twrap 840 $R pytest -q -n 8 -p no:cacheprovider $TARGETS
  unset SOLUS_TEST_DATABASE_URL SOLUS_REQUIRE_SANDBOX
fi
if [[ -n "$TS" ]]; then
  run "eslint (changed .ts)" npx --no-install eslint $TS
  [[ -f apps/desktop/tsconfig.json ]] && run "tsc --noEmit" npx --no-install tsc --noEmit -p apps/desktop
  if npx --no-install vitest --version >/dev/null 2>&1; then
    run "vitest related" twrap 300 npx --no-install vitest related --run $TS
  fi
fi
if command -v gitleaks >/dev/null 2>&1; then
  run "gitleaks (branch commits)" gitleaks detect --no-banner --redact --log-opts "main..HEAD"
  run "gitleaks (working tree)"  gitleaks protect --no-banner --redact
fi
if npx --no-install jscpd --version >/dev/null 2>&1; then
  ALL="$(printf '%s\n' "$CHANGED" | while read -r f; do [[ -f "$f" ]] && echo "$f"; done | tr '\n' ' ')"
  [[ -n "${ALL// /}" ]] && run "jscpd (duplication >5%)" npx --no-install jscpd --silent --threshold 5 --min-tokens 50 $ALL
fi

if [[ -n "$FAIL" ]]; then
  echo $((COUNT + 1)) > "$STATE/stop_attempts"
  printf '%s\n' "$FAIL" > "$STATE/last_validation.md"
  echo "[H10] Validation gate FAILED — fix before finishing (details also in .claude/state/last_validation.md):" >&2
  printf '%s\n' "$FAIL" | head -60 >&2
  exit 2
fi

echo 0 > "$STATE/stop_attempts"; rm -f "$STATE/last_validation.md"
# H11 advisory (non-blocking)
if [[ ",${SOLUS_DISABLED_HOOKS:-}," != *",H11,"* ]]; then
  N="$(printf '%s\n' "$CHANGED" | wc -l | tr -d ' ')"
  if [[ "$N" -gt 10 ]] && ! printf '%s\n' "$CHANGED" | grep -q 'COWORK_QA_'; then
    echo "[H11] note: ${N} files changed and no COWORK_QA_<feature>.md in the diff — if this is feature handoff, Phase 5 artifacts (completion report + Cowork QA file) are still owed." >&2
  fi
fi
exit 0
