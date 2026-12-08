#!/usr/bin/env bash
# SOLUSDEV-55 — run the whole stack with one command:
#   Postgres/Redis (docker) → FastAPI + ARQ worker → Electron desktop app.
# Ctrl+C tears all of them down.
set -uo pipefail
# Job control, deliberately, but ONLY while a service is being launched (see
# `set -m` / `set +m` around each `&`): it puts every background job in its own
# process group, which is what lets cleanup() kill a whole tree instead of just
# the subshell in front of it. It must be OFF the rest of the time: with job
# control on, bash also gives each FOREGROUND command (the watch loop's `sleep`,
# the readiness probe) its own group and hands it the terminal, so Ctrl+C
# killed that `sleep` and the launcher ran on (SOLUSDEV-311).
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

COMPOSE=(docker compose -f docker-compose.dev.yml)
if [ -f docker-compose.local.yml ]; then
  COMPOSE+=(-f docker-compose.local.yml)
fi

require() { command -v "$1" >/dev/null 2>&1 || { echo "[dev:all] missing '$1' — please install it."; exit 1; }; }
require docker
require uv
require pnpm

# Data-only local opt-in; explicit shell configuration takes precedence.
if [ -z "${SOLUS_DEVELOPMENT_UNLIMITED_CREDIT_USER_IDS+x}" ] && [ -f .solus-dev-credits.json ]; then
  if ! SOLUS_DEVELOPMENT_UNLIMITED_CREDIT_USER_IDS="$(uv run --no-sync python scripts/dev_credits.py)"; then exit 1; fi
  export SOLUS_DEVELOPMENT_UNLIMITED_CREDIT_USER_IDS
fi

# ONE env file, at the repo root, read directly by every process (API via an
# anchored env_file, desktop via Vite envDir, web via process.loadEnvFile). There
# are no generated per-package copies to keep in step any more.
if [ ! -f .env ]; then
  echo "[dev:all] .env not found at the repo root — that is the only env file."
  echo "          First time:  cp env.example .env   then fill it in."
  echo "          JWT secret:  Supabase dashboard → Project Settings → API → JWT Secret."
  exit 1
fi
if ! grep -qE '^VITE_SUPABASE_(URL|ANON_KEY)=..' .env 2>/dev/null; then
  echo "[dev:all] note: VITE_SUPABASE_* unset in .env — the app will run in dev-bypass auth"
  echo "          (UI works, but API calls will be rejected). Set them for the real flow."
fi

# PIDs listening on TCP port $1. lsof's exit codes (1 = none found) are kept;
# Windows Git Bash ships no lsof, so netstat stands in there (exit 0 or 2).
port_holders() {
  if command -v lsof >/dev/null 2>&1; then
    lsof -nP -t -iTCP:"$1" -sTCP:LISTEN 2>/dev/null
    return $?
  fi
  local table
  table="$(netstat -ano -p TCP 2>/dev/null)" || return 2
  awk -v p=":$1" '$4 == "LISTENING" && substr($2, length($2) - length(p) + 1) == p { print $5 }' <<< "$table" | sort -u
}

# Resolve only this worktree's app ports; never source executable env text.
if ! APP_PORTS="$(uv run --no-sync python scripts/dev_ports.py)"; then exit 1; fi
read -r API_PORT DESKTOP_PORT DATABASE_MODE <<< "$APP_PORTS"
for port in "$API_PORT" "$DESKTOP_PORT"; do
  # Inspect only the configured listening sockets, never process arguments.
  holders="$(port_holders "$port")"
  result=$?
  if [ "$result" -gt 1 ]; then
    echo "[dev:all] could not inspect port $port — refusing to start."
    exit 1
  fi
  if [ -n "$holders" ]; then
    echo "[dev:all] port $port is occupied (PID(s): $(tr '\n' ' ' <<< "$holders")) — refusing to start."
    exit 1
  fi
  if ! uv run --no-sync python scripts/dev_ports.py --check-port "$port"; then exit 1; fi
done
export VITE_DEV_PORT="$DESKTOP_PORT"

if [ "$DATABASE_MODE" = "compose" ]; then
  # An occupied dependency port is reusable only when this checkout's Compose
  # service already owns it. A foreign database is never stopped or adopted.
  DB_HOLDERS="$(port_holders 5432)"
  DB_SCAN_RESULT=$?
  if [ "$DB_SCAN_RESULT" -gt 1 ]; then
    echo "[dev:all] could not inspect database port 5432 — refusing to start."
    exit 1
  fi
  if [ -n "$DB_HOLDERS" ] || ! uv run --no-sync python scripts/dev_ports.py --check-port 5432 >/dev/null 2>&1; then
    DB_CONTAINER="$("${COMPOSE[@]}" ps -q --status running db 2>/dev/null)"
    DB_BINDING="$("${COMPOSE[@]}" port db 5432 2>/dev/null)"
    if [ -z "$DB_CONTAINER" ] || [[ "$DB_BINDING" != *:5432 ]]; then
      echo "[dev:all] database port 5432 is occupied outside this checkout's Compose service — refusing to start."
      exit 1
    fi
  fi
  echo "[dev:all] starting Postgres…"
  if ! "${COMPOSE[@]}" up -d db; then exit 1; fi
  echo "[dev:all] waiting for Postgres to be ready…"
  DB_READY=""
  for _ in $(seq 1 30); do
    if "${COMPOSE[@]}" exec -T db pg_isready -U solus -d solus </dev/null >/dev/null 2>&1; then
      DB_READY=1
      break
    fi
    sleep 1
  done
  if [ -z "$DB_READY" ]; then
    echo "[dev:all] database did not become ready — refusing to start the API."
    exit 1
  fi
else
  echo "[dev:all] using the configured external database."
fi

# A configured local Redis is a real dependency, including admission limiting.
if ! REDIS_MODE="$(uv run --no-sync python scripts/dev_dependencies.py --redis-mode)"; then exit 1; fi
if [ "$REDIS_MODE" = "compose" ]; then
  if ! uv run --no-sync python scripts/dev_ports.py --check-port 6379 >/dev/null 2>&1; then
    REDIS_CONTAINER="$("${COMPOSE[@]}" ps -q --status running redis 2>/dev/null)"
    REDIS_BINDING="$("${COMPOSE[@]}" port redis 6379 2>/dev/null)"
    if [ -z "$REDIS_CONTAINER" ] || [[ "$REDIS_BINDING" != *:6379 ]]; then
      echo "[dev:all] Redis port 6379 belongs to another service — refusing to start."
      exit 1
    fi
  fi
  if ! "${COMPOSE[@]}" up -d redis; then exit 1; fi
fi
if ! uv run --no-sync python scripts/dev_dependencies.py --schema; then exit 1; fi

# Resolve the developer's selected runtime once; forks receive an absolute pin.
# Never source shell profiles or let a fork search PATH for its interpreter.
require node
if [ -z "${SOLUS_NODE_BIN:-}" ]; then
  SOLUS_NODE_BIN="$(node -p process.execPath)"
fi
case "$SOLUS_NODE_BIN" in
  /* | [A-Za-z]:[\\/]*) ;;  # POSIX, or a Windows drive path under Git Bash
  *) echo "[dev:all] SOLUS_NODE_BIN must be an absolute Node >= 22 executable."; exit 1 ;;
esac
if ! "$SOLUS_NODE_BIN" -e 'process.exit(Number(process.versions.node.split(".")[0]) >= 22 ? 0 : 1)'; then
  echo "[dev:all] Node >= 22 required; select it before running pnpm dev:all."
  exit 1
fi
export SOLUS_NODE_BIN

pids=()
WINDOWS_HOST=""
case "$(uname -s)" in MINGW* | MSYS* | CYGWIN*) WINDOWS_HOST=1 ;; esac
# Kill process GROUPS, not the subshells in front of them.
#
# `(cd packages/api && uv run --no-sync uvicorn …) &` records the SUBSHELL's pid in $!.
# Killing just that pid was measured (2026-08-14) to leave THREE processes alive
# and :8000 still bound. The stubborn one is uvicorn's `--reload` worker: it is a
# multiprocessing spawn child that appears as a bare `python3`, so it survives
# the kill AND hides from `pkill -f uvicorn`. It gets reparented to systemd,
# where no terminal can see or Ctrl-C it — which is how a hours-old server keeps
# serving pre-merge code and greets the next start with a bare Errno 98.
#
# `set -m` above makes each job its own process group whose id equals the job
# pid, so the negative-pid form reaches the whole tree. TERM first, then a
# bounded wait (~8 s, for every group) — an unresponsive child gets KILL
# rather than an orphan.
cleanup() {
  # Ignore (not merely reset) further interrupts: pnpm SIGTERMs this script
  # right after Ctrl+C, and people press Ctrl+C twice. Dying here mid-cleanup
  # orphaned whatever had not stopped yet (SOLUSDEV-311). KILL below still
  # bounds the whole shutdown.
  trap '' INT TERM
  trap - EXIT
  # Nothing started yet — an early exit (missing .env, busy port) lands here
  # too, and under `set -u` an empty array would abort with "pids[0]: unbound".
  [ "${#pids[@]}" -eq 0 ] && return 0
  echo
  echo "[dev:all] shutting down…"
  # Git Bash (SOLUSDEV-326): process-group kills never reach the native Windows
  # children (uv, python, node, electron), so the desktop and companion outlived
  # the launch and kept talking to an API that was gone ("SOL is unreachable").
  # Kill each service's Windows process tree by its native pid instead.
  if [ -n "$WINDOWS_HOST" ]; then
    for pid in "${pids[@]}"; do
      winpid="$(cat "/proc/$pid/winpid" 2>/dev/null)" || continue
      taskkill //T //F //PID "$winpid" >/dev/null 2>&1 || true
    done
    return 0
  fi
  for pid in "${pids[@]}"; do kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true; done
  # Wait for EVERY service, not just the first: the API stops in milliseconds,
  # while Electron needs a few seconds to stop the companion (SIGTERM, 3 s
  # grace). Killing it early left the companion running on its own.
  for _ in $(seq 1 16); do
    alive=""
    for pid in "${pids[@]}"; do kill -0 -- "-$pid" 2>/dev/null && alive=1; done
    [ -z "$alive" ] && break
    sleep 0.5
  done
  for pid in "${pids[@]}"; do kill -KILL -- "-$pid" 2>/dev/null || true; done
}
# An interrupt ends the launch after cleanup — it must not fall back into the
# watch loop (which would then report a misleading "stopped" and exit 1).
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM
trap cleanup EXIT

# Stripe webhooks can't reach localhost on their own — without the forwarder a
# completed Checkout never flips the local plan/credits. Self-contained: the
# signing secret comes from the CLI itself (env vars override .env values in
# pydantic-settings), so nothing is pasted into .env and it can't drift.
# Only attempted when billing is configured for this checkout (prices/secret set).
#
# Gated on the ROOT .env — the file the API actually reads. This used to grep
# packages/api/.env, which never held a single SOLUS_STRIPE_* key, so the whole
# block was skipped in silence: no forwarder, and not even the "billing is
# configured but the stripe CLI is missing" hint. The test is deliberately loose
# (any two characters, so even an empty `{}` map passes): running the forwarder
# costs nothing, and what actually matters is injecting the CLI's signing secret
# into the API process below. `stripe-setup check` is what tells you whether
# billing is really configured.
STRIPE_FORWARD=""
if grep -qE '^SOLUS_STRIPE_(PLAN_PRICES|WEBHOOK_SECRET)=..' .env 2>/dev/null; then
  if ! command -v stripe >/dev/null 2>&1; then
    echo "[dev:all] note: billing is configured but the 'stripe' CLI is missing —"
    echo "          checkouts will complete in Stripe without updating your local plan."
    echo "          Install the Stripe CLI, then restart (or run: pnpm dev:stripe)."
  else
    STRIPE_DEV_SECRET="$(stripe listen --print-secret 2>/dev/null || true)"
    case "$STRIPE_DEV_SECRET" in
      whsec_*) STRIPE_FORWARD=1 ;;  # only a real signing secret shape is trusted
      *)
        STRIPE_DEV_SECRET=""
        echo "[dev:all] note: couldn't get a signing secret from the 'stripe' CLI (run: stripe login) —"
        echo "          checkouts will complete in Stripe without updating your local plan."
        ;;
    esac
  fi
fi

# This full-stack launcher owns an ARQ consumer when Redis is configured.
# Override legacy bare-dev .env defaults so long syncs survive API reloads in
# that worker. An explicit shell override remains authoritative.
if [ "$REDIS_MODE" != "disabled" ]; then
  export SOLUS_SYNC_INLINE="${SOLUS_SYNC_INLINE-false}"
fi

echo "[dev:all] starting API on http://127.0.0.1:$API_PORT (docs at /api/v1/docs)…"
# The signing secret is passed to the API process ONLY (least privilege) — the
# desktop app and forwarder never see it.
set -m
if [ -n "${STRIPE_DEV_SECRET:-}" ]; then
  (cd packages/api && SOLUS_STRIPE_WEBHOOK_SECRET="$STRIPE_DEV_SECRET" uv run --no-sync uvicorn --factory solus_api.main:create_app --host 127.0.0.1 --port "$API_PORT" --reload) &
else
  (cd packages/api && uv run --no-sync uvicorn --factory solus_api.main:create_app --host 127.0.0.1 --port "$API_PORT" --reload) &
fi
pids+=($!)
API_PID=$!
set +m
API_READY=""
for _ in $(seq 1 60); do
  if ! kill -0 "$API_PID" 2>/dev/null; then break; fi
  if uv run --no-sync python scripts/dev_dependencies.py --ready "$API_PORT"; then
    API_READY=1
    break
  fi
  sleep 0.5
done
if [ -z "$API_READY" ]; then
  echo "[dev:all] API failed to become ready; see its startup error above."
  exit 1
fi

# Queue-backed work needs a consumer whenever Redis is configured. The worker
# reads the same anchored runtime Settings as the API, without receiving the
# temporary Stripe webhook signing secret. It is a primary owned child.
WORKER_PID=""
if [ "$REDIS_MODE" != "disabled" ]; then
  echo "[dev:all] starting background job worker…"
  set -m
  (cd packages/api && uv run --no-sync arq solus_api.worker_main.WorkerSettings </dev/null) &
  WORKER_PID=$!
  set +m
  pids+=("$WORKER_PID")
fi

# The companion is skipped unless this is set (apps/desktop/src/main/companion.ts),
# so without it the bridge pill can never leave "offline" in dev and no MCP tool
# is reachable. Respects an existing value.
export SOLUS_COMPANION_DEV_CMD="${SOLUS_COMPANION_DEV_CMD:-uv run --no-sync python -m solus_companion}"

# A fork without its private virtualenv dies at spawn with
# `.venv/bin/python3: No such file or directory`, three times, and the bridge
# then reports servers it cannot actually run. Cheap to detect, and the message
# is the whole fix — the install is deliberately NOT run from here, because
# ADR-031 keeps installs out of every launch path.
for lock in integrations/mcp/*/requirements.lock.txt; do
  [ -e "$lock" ] || continue
  fork="$(dirname "$lock")"
  if [ -f "$fork/bin/launch" ] && [ ! -x "$fork/.venv/bin/python3" ]; then
    echo "[dev:all] note: vendored MCP forks are not installed — those servers will fail to start."
    echo "          Run once:  make mcp-forks"
    break
  fi
done

echo "[dev:all] starting desktop app…"
set -m
pnpm --filter @solus/desktop dev &
pids+=($!)
DESKTOP_PID=$!
set +m

if [ -n "$STRIPE_FORWARD" ]; then
  echo "[dev:all] starting Stripe webhook forwarder (stripe listen)…"
  set -m
  # Stripe CLI >= 1.56 refuses to listen without an explicit event list.
  stripe listen \
    --events checkout.session.completed,customer.subscription.created,customer.subscription.updated,customer.subscription.deleted,invoice.payment_failed \
    --forward-to "http://127.0.0.1:$API_PORT/api/v1/webhooks/stripe" &
  pids+=($!)
  set +m
fi

# Only primary services determine stack lifetime. An optional forwarder exit
# must not take down the API or desktop. A primary exit always reaps our tree.
# Uvicorn's reload supervisor can survive a dead worker. Allow transient reload
# gaps, but do not leave a desktop connected to a permanently unhealthy API.
# Probe every five seconds, while checking child liveness twice per second.
# Three consecutive failures allow normal reloads without repeated imports or
# leaving a failed worker hidden behind a living reload supervisor.
API_FAILURES=0
API_HEALTH_TICKS=0
while kill -0 "$API_PID" 2>/dev/null && kill -0 "$DESKTOP_PID" 2>/dev/null; do
  if [ -n "$WORKER_PID" ] && ! kill -0 "$WORKER_PID" 2>/dev/null; then
    echo "[dev:all] background job worker stopped; shutting down this launch."
    exit 1
  fi
  if [ "$API_HEALTH_TICKS" -eq 0 ]; then
    if uv run --no-sync python scripts/dev_dependencies.py --ready "$API_PORT"; then
      API_FAILURES=0
    else
      API_FAILURES=$((API_FAILURES + 1))
      if [ "$API_FAILURES" -ge 3 ]; then
        echo "[dev:all] API remained unhealthy after reload grace; shutting down this launch."
        exit 1
      fi
    fi
  fi
  API_HEALTH_TICKS=$(((API_HEALTH_TICKS + 1) % 10))
  sleep 0.5
done
echo "[dev:all] API, desktop or background worker stopped; shutting down this launch."
exit 1
