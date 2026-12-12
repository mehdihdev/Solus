# Completion report — SOLUSDEV-332: SOL builds onto an open Onshape model through the UI, with a material

Branch `SOLUSDEV-332-onshape-ui-materials` (from main 53cec702), local commits only, not pushed.

## Delivered

- **Raw footage** (gitignored): see "Footage" below. The first delivered take
  (`sol-onshape-wrist-sensor-tab*.mp4`, 2026-12-10) was built in the wrong tab and is superseded.
- **Wrong-tab incident and fix (2026-12-11).** The person had the assembled arm open (SO101 Assembly
  tab); the first take switched to the import's "SO101 Assembly parts" Part Studio, where parts sit at
  their STEP-file positions (already piled up before SOL), and built there. Fix: `drive.step` takes
  `in_assembly`; SOL builds in the open tab only: Hide other instances, Create Part Studio in context
  (Origin), sketch on the part's face in context, Insert and go to assembly (lands in place), Show all
  instances. Each Onshape move was verified by hand first. Cleanup in the user's document: Extrude 1
  and Sketch 1 deleted from "SO101 Assembly parts"; every rehearsal Part Studio and inserted instance
  deleted. Still changed: "SO101 Assembly parts" shows all its parts (the first session's Show all).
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

## Footage

`brand/demo/raw/sol-onshape-wrist-sensor-tab.mp4` (gitignored), 4:25 at 2560×1440, recorded
2026-12-11 on the assembled arm (SO101 Assembly tab). It shows the prompt, SOL's visible thinking
(design brief, scan, STEP inspect, dry run), one card (`Built in: A new Part Studio in context`,
up to 119 actions), then SOL driving Onshape: hide other instances, Part Studio in context, sketch
on the wrist roll follower's outer face (26×18 mm, two Ø2.6 mm holes 13 mm apart), extrude 3 mm,
PLA, rename, Insert and go to assembly (in place, Instances 97 → 98), Show all instances. The driving
stretch (1:03–5:50 of the take) plays at 2× with an on-screen "2× speed" badge (user choice, to
stay under 5 min); the rest is real speed. Untrimmed 6:49 take: `…-full.mp4`. These replace the
earlier wrong-tab files of the same names. Zero Onshape API calls (allowance exhausted throughout).
The Onshape document keeps the result: "Part Studio 2" and its inserted "Wrist Sensor Tab <1>".

## Governing docs

DECISIONS.md ADR-041 and its 2026-12-06 browser-hosted Onshape amendment, ADR-016 (modes), CLAUDE.md
§7. **Tier-2 edit, approved in-chat 2026-12-11 ("Raise cap everywhere")**: the amendment's plan-step
cap is now 140 actions / 900 s (was 80 / 600), commit 823ea23e; the input-token cap scales with it
(1.5M → 2.6M, my call, flagged here). Tier-1: `docs/architecture/sol-drive.md` (plan budget;
"Building onto an existing part, and materials"; "Building onto a part of an open assembly").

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

Phase 4 for the in-assembly work (2026-12-11): code review APPROVE, security review PASS, no
CRITICAL/HIGH. Fixed: the card's `Changes to the assembly` row; a stopped in-assembly run says
instances may still be hidden; red-team test for the anchor in the Instances-filter text; deleting
an instance or mate refused; context budget 3 → 4 units; anchor-count and stored-shape tests. Not
taken: refusing exact-values features in an assembly (their text never points at the Parts list;
tested instead).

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
6. 80 actions was too few for an in-assembly build (stopped mid-sketch); cap raised to 140 (above).
7. SOL gives up on the browser route about half the time when the API allowance is used up, despite
   the site note; the allowance error now names the browser route and the STEP measuring tools, which
   helped but is not a guarantee.
8. The drive progress strip says "DRIVING KICAD" during an Onshape drive (label bug).
9. The SOL pill opens at the pointer and can cover the target window; a covered click ends the drive
   (`occluded`). The pill should keep clear of the bound window during a drive.
10. Dev recording: an iPhone Continuity Camera took avfoundation device index 1; record by name
    ("Capture screen 0").

## Follow-up: SOL understands how a new part fits the part it sits on (2026-12-11)

User finding: SOL built plates whose screw holes met solid material, or that sat inside the part
(SO-101 wrist, take 9: tab holes 13 mm apart over wrist holes 8.1 mm apart).

**Built.**
- A pure fit judge (`SolusFreeCAD/fit.py`; byte-identical copy `design/occ_fit.py`, drift-tested).
  For each new body it finds the faces where the body sits flush on an existing part. Body holes
  there are `aligned`, `blocked` (screw-sized, over solid), `over_solid` (not screw-sized) or
  `open`. Part holes are `used`, `covered` or `free`.
- Kernels: FreeCAD `fitting.py` and OpenCascade `occ_fitting.py`. Both use a bounding-box
  prefilter, unique cleaned part names (60 characters), a probe budget, a time limit (OCC 30 s) or
  the RPC deadline (FreeCAD), and `fit_unchecked` when a cap is hit.
- Gates, each refusing a misfit (`enters_part`, `hole_blocked`, `not_fastened`, `fit_unchecked`):
  - FreeCAD card: `bridge/tool.py`.
  - Onshape API card and real run: `onshape_build_design.py`.
  - Onshape UI drive: `drive/tool.py`. The dry-run check now keys on the full plan, staging
    included.
  - FreeCAD real build: refuses `fit_failed` before commit.
- `design.dry_run` tells SOL to fix rather than build. Both cards show a `Fit:` row. The design
  brief (step 2b) says to read the part's holes and put screw holes coaxial with them.
- A latent bug, fixed: an exact OCCT boolean common returned empty for coaxial cylinders. A plate
  sunk 1.2 mm into the wrist read as no interference. Both kernels now use a 0.001 mm fuzzy
  boolean, and the OCC one fails closed in the fit path.

**Verified live on the SO-101.**
- FreeCAD: from a neutral prompt, SOL's plate put its M3 clearance holes at (-5.0, 24.35) and
  (3.1, 24.35), the wrist's own holes, flush on the face at y = -24.218. The card read
  "Fit: … 3 of 3 screw holes line up". After approval, an independent FreeCAD read of the saved
  file found the plate holes coaxial with the wrist's, 0 mm³ overlap and 0 mm gap.
- Onshape UI drive: from a neutral prompt in the open SO101 Assembly, the plan used the same hole
  positions. The dry run was clean, and the drive built and inserted "Wrist Sensor Plate" (PLA)
  flush on the wrist. Checked from screenshots only: zero API calls.
- Onshape API route: unit and route tests only. The API allowance was exhausted, as the user
  expected.

**Tests.**
- FreeCAD fork: 903 passed, including live tests on the real wrist STEP for aligned, blocked,
  sunk and real-run refusal.
- API: the affected suites pass, plus new tests for the gates, the drive bypass, the budget, the
  caps, hostile labels, message length and a failed boolean.
- Already failing on this branch and unchanged (62 failures, 2 errors): `test_drive_redteam`,
  `test_onshape_twin_export`, `test_drive_isolation`, `test_freecad_source_type_migration`.

**Phase 4.**
- Code review: WARNING. Security review: FAIL on one HIGH. All the following were fixed:
  - H1: a re-check without the anchor import cleared a misfit for the drive.
  - HIGH: any 1–7 mm hole over solid blocked the build. Now only screw-sized holes block.
  - Silent part and hole caps now give `fit_unchecked` (blocking) or `fit_partial` (a note).
  - Deadline and probe budget checks run inside the loops.
  - The fit is no longer recomputed after commit.
  - `next` comes before `fit`, and listing caps were tightened.
  - The refusal is 512 characters or less and never echoes a malformed warning.
  - Duplicate labels are judged separately.
  - The OCC boolean fails closed.
  - Fit warning rows on the card are capped.
- Not taken:
  - Press fits are still refused as `enters_part`; that is intended.
  - Edits to existing bodies are out of scope for the fit gate.
  - A pre-332 add-on reports no fit, so its builds pass ungated until it is updated.

**Decisions under delegated judgment.**
- "Screw-sized" means 1.9–4.9 mm, the ISO 273 M2–M4 clearance range with print slack, in both
  kernels.
- An incomplete check blocks. An unread hole list does not; it is shown as a note.

**Human gates.**
- The FreeCAD fork's `solus/addon` shim changed, which voids its tree-hash sign-offs. Both
  sign-offs and a security-review entry need redoing.
- The companion must re-stage the add-on for users. The dev machine has it installed.
