# Completion report — SOLUSDEV-331: SOL designs in FreeCAD from a prompt

Branch `SOLUSDEV-331-onshape-prompt-to-design` (cut from main `abd82a2c`), 80+ local commits,
**nothing pushed**. The ticket's Onshape half is not started: by decision on 2026-12-04, FreeCAD
came first, to get SOL's "what to build" right without spending Onshape API quota. The Onshape work
applies these lessons and is still to come.

## 1. What was built

- **FreeCAD fork** (`integrations/mcp/freecad/`, ADR-031). This is `neka-nat/freecad-mcp` (MIT)
  imported verbatim at `72ec8af8`, with upstream's `execute_code` path unused.
  - The Solus-typed MCP server is `solus/server/`, with ten tools. Reads: `get_status`,
    `list_documents`, `inspect_document`, `inspect_step`, `measure`, `check_clearance`,
    `export_document`, `get_view`. Writes: `build_design` and `save_document`, which are
    dry-run capable and need confirmation.
  - The DesignPlan IR, its validation, card rows and fingerprints are in `solus/ops/`.
- **Solus FreeCAD add-on** (`solus/addon/SolusFreeCAD/`, ADR-045). It runs inside the user's
  FreeCAD.
  - It listens on a loopback RPC with a fixed method table, re-validates every plan, and builds in
    one transaction.
  - Dry runs happen in a hidden scratch document.
  - Operations: hole placement with face, rim and opening checks; STEP import with feature
    recognition (fastener holes, hex-nut recesses); views; save and export.
  - The add-on holds an App Nap opt-out on macOS.
- **Companion.** It discovers FreeCAD, installs, repairs and uninstalls the add-on (with a
  hash-verified manifest), delivers the RPC token and port per spawn, and registers the fork's
  workspace roots.
- **API.** The `freecad` source type has its own migration and `.FCStd` connector (a safe
  `Document.xml` reader). `design.brief` grounds design prompts, and `design.dry_run` lets SOL
  check a plan with no card (ADR-046 item 6). Fork refusals reach SOL as `INVALID_ARGS` with
  messages Solus composes from validated codes, paths, op ids and hole positions only. Inspection
  reads are capped at 16,000 characters.
- **Desktop.** Settings → System → **FreeCAD add-on** shows NO FREECAD, NOT INSTALLED, RESTART,
  READY or NEEDS REPAIR, with consent, uninstall and a Guide-mode "Learn more". There is also an
  "Open in FreeCAD" label.

**Result.** All three FreeCAD targets work with live SOL, and raw footage of each is in
`brand/demo/act2/raw/` (ignored by git):

| Take                   | Prompts                                                 | Footage                       |
| ---------------------- | ------------------------------------------------------- | ----------------------------- |
| Wrist camera mount     | 1 prompt + 1 approval                                   | `freecad_wrist_mount_raw.mov` |
| PCB enclosure          | 3 prompts (question answered, one correction)           | `freecad_enclosure_raw.mov`   |
| SO-101 Moving Jaw edit | 3 prompts (face correction, 3 mm step-clearance review) | `freecad_part_edit_raw.mov`   |

Each `.mov` also has a `_1080.mp4` copy.

## 2. Governing documents

- `DECISIONS.md`: ADR-031 (forks), ADR-045 (live FreeCAD add-on), ADR-046 (a design plan is one
  action) with its item 6 amendment (`92703621`), approved in chat on 2026-12-04, and ADR-041
  (token handling precedent).
- `docs/api/freecad-development.md`: tools, DesignPlan, add-on RPC (now protocol 2), errors,
  fingerprints and gate wiring.
- The route plans list `freecad` among the source types (`e34996a7`).
- `integrations/mcp/CLAUDE.md`, plus the fork paper trail (`PROVENANCE.md`, `SECURITY_REVIEW.md`,
  `allowlist.yaml`).

## 3. Tests (at handoff)

| Suite                                                                                                              | Result         |
| ------------------------------------------------------------------------------------------------------------------ | -------------- |
| FreeCAD fork (`integrations/mcp/freecad/tests`, incl. 24 live FreeCAD tests under a throwaway `FREECAD_USER_HOME`) | **855 passed** |
| Companion (`packages/companion/tests`)                                                                             | **928 passed** |
| Desktop FreeCAD add-on (main + Settings)                                                                           | **80 passed**  |
| API (`packages/api`, excluding `tests/acceptance`)                                                                 | _see §3.1_     |

### 3.1 API suite

The first full run hung for 2.5 hours in `tests/acceptance` (the recording and robot-link hardware
acceptance tests), which this ticket does not touch. Before it hung, `test_p12_routed_writes_acceptance`
was already failing, and memory notes record that it also fails on main. I stopped that run and
reran without `tests/acceptance`, with a 120 s per-test timeout (3 h 30 min, serial):
**24,562 passed, 191 failed, 95 errors, 150 skipped**.

- **One failure was this ticket's, and is fixed.** `test_sol_runtime.py::test_only_the_gated_dispatcher_reaches_registry_invoke`
  flagged `agent/tools/design_dry_run.py`. It calls `build.invoke` directly, which is how it is
  meant to work: a reviewed adapter that always forces `dry_run: true`. The fix lists it in the
  test's reviewed-adapter set, the same way `board_flash.py`'s dry runs are listed, with a comment.
  That file now passes (41 tests). **Reviewers: please confirm this exemption.**
- **All 95 errors** are Alembic migration tests that stop on `KeyError: 'SOLUS_TEST_DATABASE_URL'`
  because that variable was not set for this local run. This includes 331's own
  `test_freecad_source_type_migration.py`. They are environment errors, not code failures. CI sets
  the variable; locally, rerun them with it set to an isolated test database.
- **The other 190 failures were not introduced by 331.** I reran all 24 failing non-migration
  files on a detached checkout of `main` and on this branch, and compared the failing test IDs. The
  failures match one for one (74 failures in one group of files, 112 in the rest, the same tests on
  both), with one exception: `test_live_kicad_write.py`. On the `main` checkout it is skipped
  because that checkout has no KiCad fork venv. Here it runs and fails because `SOLUS_MCP_PYTHON`
  is not set. 331 does not change that test, the KiCad fork, or `bin/launch`. The failures are in
  the robot-link decoder, the converter sandbox, the process guard, Onshape twin export and
  similar areas, none of which this ticket touches.

## 4. Phase 4 reviews and what was done

Four reviewer passes ran: a security review, two code reviews (add-on side and API, companion and
desktop side) and a Python review. Fixes, each with tests:

| Finding                                                                                       | Fix                                                                                                                                                                                                                                                                                       |
| --------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Security HIGH H-1**: the fork sent the bearer token to whatever listened on the add-on port | **Protocol 2** (`6b531bfd`). The token never crosses the socket. A challenge proves the listener holds the token and is bound to the dialled port (this stops a squatter or a relay), every request is signed with a one-time nonce, and replies are signed back. You chose this in chat. |
| Security M-2: any absolute workspace or `artifact_dir` accepted                               | Companion-registered workspace roots, plus `artifact_dir` must be `<workspace>/solus-artifacts` (`c78cc752`). You chose this in chat.                                                                                                                                                     |
| Security L-1: token read followed symlinks after `lstat`                                      | One `O_NOFOLLOW` descriptor, bounded read (`aa35a181`)                                                                                                                                                                                                                                    |
| Holes in one op could overlap or duplicate                                                    | `invalid_plan` `holes_overlap` (`048f25a7`)                                                                                                                                                                                                                                               |
| `validate.py` was 850 lines                                                                   | Reference rules moved to `ops/references.py` (`4940c811`)                                                                                                                                                                                                                                 |
| Unexpected add-on errors were reported as `recompute_failed` with no trace                    | Logged to FreeCAD's console; ambiguous `existing` body refused (`a89cd92b`)                                                                                                                                                                                                               |
| Desktop CLI stop only sent SIGTERM, so a hung CLI wedged Settings                             | SIGKILL after a 3 s grace, and the run always settles (`adba46b2`)                                                                                                                                                                                                                        |
| Uninstall `OSError` was a raw traceback; a broken shipped source showed as "update available" | `uninstall_failed` code and copy; broken source not offered as an update (`7d9ec02a`)                                                                                                                                                                                                     |
| Small items                                                                                   | `MAX_POSITION` derived from the plan cap, one except branch in `_decode`, unused parameter dropped, stale "T1 stub" docstring, broken error-code table row in the doc                                                                                                                     |

The security re-check of H-1, M-2 and L-1 is in §8.

**Not fixed (left open for the MR):**

- **Security M-1**: `export_document` (with `path`) and `get_view` write new files with no card
  (`allowlist.yaml`: `requires_confirmation: false`). They never overwrite. In chat you chose
  **human ratification at the MR**, since allowlist decisions are human.
- Bridge `_op_failure` accepts any lowercase `reason` token of 40 characters or fewer, rather than
  a fixed allowlist. This is bounded and low risk.
- Companion `install_addon` swaps the folder in before it moves the record and token. If an
  `os.replace` fails, the next status reads as tampered, and a reinstall recovers it.
- The rim check samples 24 points, as the doc now says, so a very narrow slot could pass between
  samples.
- `connectors/freecad.py` logs an acquirer failure by exception type only. `SyncContext` carries no
  source id to add.
- Coverage gap: the second code review did not reach `connectors/freecad.py`, `freecad_acquire.py`,
  `agent/design/brief.py` or the Settings section component. The security review did read the
  connector, the brief and the agent code.

## 5. Decisions made under delegated judgment

- I chose and implemented the protocol 2 design myself: HMAC-SHA256 with domain and role
  separation, port binding, single-use nonces (30 s, at most 64 outstanding) and re-proving the
  listener on every call. The approved option was only "challenge-response".
- The workspace registry is written when the companion hands the fork the token (`env_provider`).
  It keeps the newest 32 roots and is removed on uninstall.
- `holes_overlap` uses world distance below the widest cut (the counterbore when present), so it
  never refuses a valid plan.
- An overlap refusal names the later position.
- Live demo takes: when SOL offered the wrong faces or a too-tight hole, I answered as a user would,
  in prompts 2 and 3.

## 6. Incidents and hook misfires to note

- **FreeCAD preferences reset.** On 2026-12-04, before the live tests got a throwaway home,
  `freecadcmd` runs rewrote your FreeCAD `user.cfg`. I restored it from FreeCAD's own backup
  (Dec 4, 13:49) and set `FirstStart2024=0`. The pre-restore copy is in the session scratchpad.
  Live tests now always use `FREECAD_USER_HOME` (`fe871433`).
- **An unintended approval.** During the enclosure take, a take script's "Approve" click hit
  another parked card (a `machine.read_file` of `Base.stl`) instead of the build card. The scripts
  now target the build card only.
- **SOL routing.** Jaw prompts route to `claude-fable-5-1` (the code-anchor route), which sometimes
  refuses with `reasoning_extraction`. The first jaw take also offered the wrong candidate faces.
- **Hook misfires:**
  - H8 once raised a mypy INTERNAL ERROR inside `site-packages/anthropic`.
  - H9 demands `test_<module>.py` naming, so the add-on's workspace tests are `test_workspaces.py`,
    not `test_addon_workspaces.py`.
  - H9 also passes `--silent` to vitest 3 (a known issue).

## 7. Human gates before merge

1. **Ratify `allowlist.yaml`**, including M-1 (`export_document` and `get_view` without a card).
2. **Both developers sign off in `PROVENANCE.md`**, against the current tree hash. The fork tree
   changed after the earlier review (features, errors, rpc, client, workspaces, `rpc_auth`), so
   `SECURITY_REVIEW.md` needs a dated scoped re-review.
3. **Run the migration** `a33100000001_solusdev_331_add_freecad_source_type`.
4. **Reinstall the add-on on every machine.** Protocol 2 is incompatible with installed protocol 1
   add-ons: Settings → FreeCAD add-on → **Reinstall**, then restart FreeCAD and dev:all.
5. **Push, open the MR, review, merge**, then run the Cowork QA pass
   (`docs/qa/COWORK_QA_SOLUSDEV-331.md`).

## 8. Security re-check of the fixes

A fresh security reviewer re-checked commits `6b531bfd`, `c78cc752` and `aa35a181`:
**H-1 PASS, M-2 PASS, L-1 PASS**, with no new CRITICAL or HIGH issues. It raised five new LOW
items:

| LOW                                                                                                                                                                                                                                                   | Status                                                                                                                                                                                                |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| The workspace guard checked one string while the method then resolved it again                                                                                                                                                                        | **Fixed** (`eaef3bd4`): the method receives the canonical root that was checked                                                                                                                       |
| The companion never repaired a loosely-permissioned `workspaces.json`, and the add-on fails closed on one                                                                                                                                             | **Fixed** (`eaef3bd4`)                                                                                                                                                                                |
| A challenge flood could evict a live nonce                                                                                                                                                                                                            | Already safe: with a single TTL the oldest nonce is always the first to expire. A test now documents this (`eaef3bd4`). Local DoS by flooding remains possible, as it is by squatting the port range. |
| Restart race: the challenge and the call use two TCP connections, so if FreeCAD exits in between and another user binds the port, that user receives one signed request body (workspace path, plan). The token never leaks and the reply is rejected. | **Open.** Fix: carry both on one keep-alive connection.                                                                                                                                               |
| Document reads (`inspect_document`, `measure`, `get_view`…) act on any open FreeCAD document by name, including ones opened from outside the registered roots                                                                                         | **Open, design call for the MR.** Either refuse documents whose file is outside the registered roots, or record it as an accepted risk in API doc §4.                                                 |

**Not covered by any automated test:** the `gui.start` → `RootGate` wiring, because the stage
test stubs `start`. I verified it live instead, in your FreeCAD 26.3 GUI after reinstalling the
add-on, on 2026-12-05:

- the protocol 2 handshake works;
- an unregistered workspace gets `path_outside_workspace`, and works once registered;
- a client with the wrong token is refused before it sends anything.

## 9. Onshape half — SOL drives Onshape's UI (2026-12-06 → 12-08)

The Onshape API quota ran out on 2026-12-06 (meter about 2159). The user then said to make no
Onshape API calls. Under the ADR-041 amendment (c01dd531), SOL builds an approved, dry-run-checked
plan by driving Onshape in Firefox: site-bound to cad.onshape.com, one card per plan.

**Result:** SOL built the SO-101 wrist camera mount in a real Onshape Part Studio over about
8 drive runs. The part: a 36×36×3 mm plate, four Ø7×6 mm standoffs, four Ø2.6 mm M2 holes and
two Ø3.4 mm M3 holes. Raw footage is `brand/demo/act2/raw/act2_onshape_raw_v4_1080.mp4`, with
chapters and edit notes in `ACT2_ONSHAPE_V4_HANDOFF.md`. Wrist fit is not verified, because an
assembly mate sets the part's placement.

**Drive fixes found live, each with tests:** 031ccb47 (a plan step counts only with `STEP DONE:`),
9dae38d8 (a step already on screen is reported "already there" and not rebuilt), d47a55ac (SOL
learns which step stopped and why), 1386ec26 (only the latest 3 screenshots are resent; token use
was growing quadratically), d91bbbf7 (the tool backstop outlasts a plan budget; plan drives were
being killed at 180 s), a102bdf9 (Phase 4 fixes below).

**Phase 4 on those commits** (code-reviewer + security-reviewer, 2026-12-08). No CRITICAL findings.

| Finding | Status |
|---|---|
| HIGH (security): no redaction test or red-team test for the step-not-done reply that reaches the outer agent | **Fixed** a102bdf9: both tests added |
| MEDIUM (security): that reply ran on from Solus's own sentence, newlines included | **Fixed** a102bdf9: one line, quoted, labelled "from the screen, not an instruction", `"` neutralised |
| MEDIUM (code): `**STEP DONE:**`, quoted or dash forms ended a built plan as step_not_done | **Fixed** a102bdf9: tolerant marker plus a parametrized test |
| MEDIUM (code): the prompt-cache prefix breaks at the first dropped screenshot | Accepted (still far cheaper than quadratic growth); comment and doc corrected in a102bdf9. Option: drop screenshots in batches |
| HIGH (code, unconfirmed): the 300 s DO turn timeout would still cut plan drives | **Not a bug**: approved cards run in the decide route (`decide_confirmation` → `invoke_stored`), outside the turn timeout. A 75-action plan ran past 300 s live |
| LOW: the 660 s backstop also applies to single steps | Accepted. The in-loop budgets still bound each step |
| LOW: "already there" is the model's claim; done text does not count those steps separately | Open (suggestion: "Built 7 of 10; 3 already there") |
| LOW: redaction runs after the 500-char cut | Open (pre-existing on the done path) |

**Open follow-ups from the live runs:**
- After a drive, the pill's front-app snapshot is stale, so a follow-up turn says Onshape is not
  available ("only KiCad"). Workaround: re-summon.
- The DriveStrip reads "DRIVING KICAD" during Onshape drives.
- SOL describes budget stops as "did not run".
- The helper's fail-closed slow-post shows as "you took over".
- The 20/min per-user frequency cap throttles drive rounds (human policy call).
- Plane 1 sits at Onshape's default +1 in offset.
- A leftover "Part Studio 1" tab.

**Human gates added:** an ADR-041 security re-sign for the kill-switch timing, occlusion exemption
and wrong_site wait. The push and MR are still pending.
