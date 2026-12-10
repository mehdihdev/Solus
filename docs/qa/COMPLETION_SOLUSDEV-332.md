# Completion report — SOLUSDEV-332: SOL builds onto an open Onshape model through the UI, with a material

Branch `SOLUSDEV-332-onshape-ui-materials` (from main 53cec702), local commits only, not pushed.

## Delivered

- **Raw footage** (gitignored): `brand/demo/raw/sol-onshape-wrist-sensor-tab.mp4`, 90 s at
  2560×1440, real speed, idle model-thinking gaps cut to 1.5 s each. The untrimmed 5:05 take is
  `brand/demo/raw/sol-onshape-wrist-sensor-tab-full.mp4`. It shows SOL adding a 26×18×3 mm PLA
  "Wrist Sensor Tab" with two M2 holes onto the SO-101 wrist roll follower: one card, zero Onshape API
  calls (all four account ledgers were held at their 402 latch during recording).
- **Building onto an existing part** (`agent/drive/onshape_steps.py`, `tool.py`): anchors from STEP
  stems, face-relative profile, a typed-unit dimension-as-you-draw recipe, an explicit Extrude-dialog
  recipe (New, sketch region only), material step, rename last; `Built onto` / `Material` card rows.
- **Fewer cards** (`design/brief.py`, `front_app.py`): standard defaults instead of questions; "the
  card is the confirmation"; one card per build; PlanCard shows new values without "Not provided →".
- **Drive cost and budget** (`executor.py`, `actions.py`): screenshots dropped four at a time so the
  prompt cache hits (was 0% cached, now about 90%); the token cap weighs cache reads at 0.1; sketch
  work weighted in `step_units`.
- **Frequency cap** (`orchestration/gateway.py`): a model round blocked for 5 s or less waits (at most
  twice, each a fresh check) instead of failing.

## Governing docs

DECISIONS.md ADR-041 and its 2026-12-06 browser-hosted Onshape amendment (one card, at most 80
actions / 600 s: unchanged), ADR-016 (modes), CLAUDE.md §7. Tier-1 amendment:
`docs/architecture/sol-drive.md` (plan budget corrected; new "Building onto an existing part, and
materials" section). No contract, ADR or CLAUDE.md edits.

## Tests

API drive, gateway, brief, front-app and confirmation suites: 552+ passed (new tests for every change,
including a red-team STEP-name fixture). Desktop vitest for PlanCard-related files: 324 passed. ruff
clean. mypy: 15 errors, all pre-existing Linux-only syscall stubs in `livebench/` (identical on the
branch without these changes).

## Phase 4

Code review: APPROVE, no CRITICAL/HIGH. Security review: PASS, no CRITICAL/HIGH. Fixed: quoted part
names; hostile part names refused before any card; several anchors → exact values; over-long steps and
material-without-new-part refused at card time (no silent truncation); negative cache counts clamped;
wait log carries user and attempt. Not fixed (follow-ups below): card warning when a plan's units
exceed the cap; one block event per waited attempt; a raw-token backstop.

## Decisions under delegated judgment

Materials = new parts and an Onshape library material; one card per build; zero API calls; footage
trimmed of idle gaps without speed-up (user answers). STEP_MAX raised to 2000 (Solus-authored text;
the model's intent keeps its 300 cap). Cache-read weighting of the cost cap: the cap is a cost guard and
reads are billed at 0.1×; worth a one-line DECISIONS note (tier-2, needs approval).

## Open issues found (not fixed here)

1. **uiohook-napi start deadlock** (high, ships to users): `hook_enable` waits on a condition variable
   without a predicate; a spurious wakeup lets the main thread `trylock` the running mutex and then
   join the hook thread, which blocks on that mutex forever. Electron main freezes at launch (hit about
   half of the dev starts today). Needs a patched native module or starting the hook off the main
   thread.
2. **Bridge cut at token expiry**: the server closes the companion socket (4401) when the token it
   opened with expires; the companion redials with the new token only afterwards, so a drive running
   across expiry dies ("bridge disconnected"). Needs an in-session re-auth frame (bridge contract,
   tier-2).
3. SOL's follow-up after a stopped drive retried `onshape.list_documents` and blamed the exhausted API
   allowance, despite the site note; a continuation card was labelled App "KiCad".
4. Chat-turn admission (`routers/sol.py`) still refuses immediately on the frequency cap ("Too many SOL
   turns"); only model rounds wait.
5. The drive hid all other parts while looking for the target, then a reset showed every part (wires
   included); the document's previous visibility set was not restored.
6. 80 actions is tight for sketch + extrude + material + rename: several takes stopped at the cap.
