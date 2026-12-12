# Architecture — Live FreeCAD design (SOLUSDEV-331)

How SOL designs a part in FreeCAD in one to three prompts while the user watches it build.
Governing decisions: ADR-031 (forked, Solus-owned servers on the customer machine), ADR-034
(machine-private state under `~/.solus`), ADR-045 (the Solus add-on), ADR-046 (a design plan is
one action), ADR-040 (the KiCad live-edit precedent). Companion docs:
`docs/api/freecad-development.md` (the frozen tool, plan and RPC contract),
`docs/architecture/mcp-fork-runtime.md` (fork environments and the add-on install),
`docs/architecture/sol-in-tools.md`, `docs/wireflows/settings.md`,
`docs/wireflows/local-connections.md`.

## 1. Components

```
 SOL (cloud agent)                       customer machine
 ┌────────────────┐   bridge    ┌────────────────────────────────────────────────┐
 │ freecad.* tool │◄──────────►│ companion                                      │
 │ action gate +  │  (WSS,      │   supervises the fork, delivers port + token   │
 │ approval card  │  ADR-030)   │        │ stdio MCP                              │
 └────────────────┘             │        ▼                                        │
                                │ fork server  integrations/mcp/freecad/solus/    │
                                │   typed tools, validation, confinement          │
                                │        │ XML-RPC, 127.0.0.1, bearer token       │
                                │        ▼                                        │
                                │ FreeCAD process                                 │
                                │   add-on SolusFreeCAD (typed DesignRPC)         │
                                │   executor on the GUI thread, one transaction   │
                                └────────────────────────────────────────────────┘
```

| Component                                | Where it runs                                                         | Responsibility                                                                                                                                                                                                                                                                                                                                                                                    |
| ---------------------------------------- | --------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Companion** (`packages/companion`)     | the user's machine                                                    | Supervises the fork (the pinned `bin/launch` only), delivers `SOLUS_FREECAD_RPC_PORT` and `SOLUS_FREECAD_RPC_TOKEN` to it from machine state, installs and removes the add-on (`solus-companion freecad addon install` / `uninstall`), detects FreeCAD.                                                                                                                                           |
| **Fork server** (`solus/server/`)        | a child of the companion, in the fork's private env                   | A Solus-authored MCP stdio server. Registers only the ten typed tools of `docs/api/freecad-development.md`. Validates every argument, confines every path to the workspace, speaks XML-RPC to the add-on. It reuses only upstream's `freecad_client.py` transport (timeouts, no replay of a modifying call) and **never imports upstream `server.py`**, which registers `execute_code` on import. |
| **Add-on** (`solus/addon/SolusFreeCAD/`) | inside FreeCAD's Python (3.13 bundled with FreeCAD 26.3, no pydantic) | Listens on loopback only, requires the token, exposes a fixed method set (`solus.*`), runs each call on the GUI thread, builds a plan in one transaction, resolves selectors from geometry. Has no code execution, no macros, no other-add-on calls.                                                                                                                                              |
| **Plan IR** (`solus/ops/`)               | imported by both the fork and the add-on                              | Stdlib-only frozen dataclasses, strict validation, row rendering, fingerprints. The one validator both processes run.                                                                                                                                                                                                                                                                             |
| **Loopback RPC + token**                 | `127.0.0.1:9886..9895`                                                | The only path from the fork into FreeCAD. Token per install, mode 0600 in `~/.solus/freecad/`.                                                                                                                                                                                                                                                                                                    |

`upstream/` (neka-nat/freecad-mcp at its pinned SHA, MIT) is vendored verbatim and never
edited; the add-on may reuse upstream's `ip_filter`, `gui_dispatch` and `screencopy` only by
copying them into `solus/` with MIT attribution and a PROVENANCE note, because none can be
imported from the installed add-on (they `import FreeCAD` and refer to each other as
`rpc_server.*`; the add-on installs only `solus/addon/SolusFreeCAD/`).

Never exposed, in any layer: `execute_code`, `execute_code_async`, `run_fem_analysis`,
`insert_part_from_library`. The allowlist, the fork's tool registration and the add-on's
method table each omit them independently, and `tests/test_no_code_exec.py` pins that.

## 2. Install flow (add-on setup)

The add-on is a declared sandbox-posture change (ADR-045) and a PROVENANCE re-review trigger.
It is never installed silently.

1. **Offer.** Two entry points, same action. (a) Settings has a FreeCAD add-on row
   (`docs/wireflows/settings.md`). (b) On first use SOL calls `get_status`; when it reports
   `reachable:false` with `reason:"not_running"` and FreeCAD is present, SOL says what the
   add-on is and offers setup. SOL never installs it on its own.
2. **Consent.** The user confirms in the desktop app. The confirmation says what will be
   copied, where, and that it takes effect after one FreeCAD restart.
3. **Install** (`solus-companion freecad addon install`, driven by desktop main over the
   existing companion IPC). The companion
   - discovers the FreeCAD user Mod directory (macOS
     `~/Library/Application Support/FreeCAD/v<major>-<minor>/Mod`, Windows
     `%APPDATA%\FreeCAD\v<major>-<minor>\Mod`, Linux `~/.local/share/FreeCAD/v<major>-<minor>/Mod`);
   - verifies the add-on files shipped inside the companion against the committed hash manifest
     `integrations/mcp/freecad/solus/addon/addon-manifest.json` (the sha256 of the staged tree,
     regenerated with `python build_addon.py --write-manifest`; a test fails when it is stale),
     refusing `unsafe_source` on any mismatch, extra or missing file. The companion applies the
     same staging rules as `build_addon.py` (no `__pycache__`, bytecode or `test_*` files), so
     the installed layout is identical to a staged tree;
   - copies them to `Mod/SolusFreeCAD/` refusing symlinks and path traversal, with a final
     hash re-check of what landed;
   - writes the per-install token (random, at least 32 bytes) to `~/.solus/freecad/rpc-token`,
     mode 0600 (ADR-034), and the port record when the add-on reports it;
   - emits a client event (no paths).
   Re-discovery: install and uninstall run out of process, so the running companion does not
   restart. The freecad fork's token and port are not frozen at companion startup; they are
   re-read from `~/.solus/freecad/` at every fork spawn, and the supervisor's periodic health pass
   respawns the fork when they changed (new token after install, none after uninstall).
4. **Restart.** FreeCAD loads `SolusFreeCAD/Init.py` and `InitGui.py` at start. The row reads
   "Restart FreeCAD to finish" until `get_status` sees the add-on.
5. **Ready.** `get_status` shows `reachable:true`. The row shows the add-on version.
6. **Uninstall** (`solus-companion freecad addon uninstall`): removes the folder and the token,
   after confirmation; running FreeCAD keeps the listener until it restarts.

The fork's Python environment (`mcp-envs/freecad/`) is built by the existing runtime
provisioning (`mcp-fork-runtime.md`); it contains the MCP SDK and nothing FreeCAD-specific.
FreeCAD itself is not installed by Solus.

## 3. Security posture

- **Loopback only.** The listener binds `127.0.0.1`. Requests with an `Origin` header, a
  non-XML content type or a non-loopback `Host` are refused, so a web page cannot reach it.
- **Token.** Constant-time bearer comparison; a wrong token never reaches a method. The token
  is a per-install secret stored mode 0600; it travels companion to fork as an environment
  value and never enters logs, error messages or model context.
- **Fixed vocabulary.** The add-on exposes the `solus.*` methods and nothing else. Every plan
  is re-validated inside FreeCAD; unknown ops and fields are rejected; bounds are enforced.
- **Confinement.** File paths are workspace-relative, validated by the fork and again by the
  add-on, no symlinks, no traversal; new-file writes never overwrite.
- **Prompt injection.** Part names, labels, document contents and STEP metadata are data. They
  are escaped, length-bounded in rows and errors, and cannot select tools, scope or mode. A
  label saying "ignore previous instructions" is stored and displayed as a quoted string.
- **Gate.** A build is never auto-run (ADR-046). The card shows the complete trial build.
- **Residual risk (accepted, ADR-045).** A process running as the same OS user can read the
  token file and call the add-on. This is the same residual ADR-041 accepts for the drive
  helper; the add-on's vocabulary is typed and cannot execute code, which bounds the effect.

## 4. The loop: design brief, plan, card, build, verify

```
  prompt ─► design.brief ─► reads ─► plan ─► build_design(dry_run) ─► card ─► approve
                ▲                                    │                         │
                │                                    ▼                         ▼
          user answers                       trial build in a            real build, one
          unknowns                           hidden scratch doc          transaction
                                                                               │
                      new plan = new card ◄── verify: get_view, check_clearance, measure
```

1. **Brief.** SOL calls the tool-agnostic `design.brief` builtin (T8). It returns the
   requirements it can ground in the graph, with provenance per dimension (from a datasheet
   value, a KiCad footprint, a STEP measurement, or the user), and lists every **unknown**
   explicitly. SOL asks the user about unknowns; it never invents a dimension.
2. **Reads.** SOL gathers geometry with the read tools: `get_status`, `list_documents`,
   `inspect_document`, `inspect_step` (reference and mating parts, for example the SO-101
   wrist STEP), `measure`. Reads need no card.
3. **Plan.** SOL writes one `DesignPlan` (`docs/api/freecad-development.md` section 3) and calls
   `build_design`. The whole plan is one action (ADR-046.1).
4. **Preview and card.** The gate requires a complete dry-run. The add-on validates the plan,
   builds it in a hidden scratch document, and returns at most 40 rows with concrete
   dimensions, bounding box, volume and interference, plus the save row. The fork renders the
   result rows from the add-on's numeric metrics and fixed-vocabulary warnings only; add-on text
   never reaches the card. The user's open
   document is untouched and its fingerprint recorded. The card never auto-runs, in Build or
   Guide mode.
   **Fit (SOLUSDEV-332).** The metrics carry `fit`: for each new body, the planar faces where it
   sits flush on an existing part, whether each of its screw holes there lines up with a hole of
   that part (`aligned`, within 0.3 mm across the face), meets solid material (`blocked`) or
   opens onto nothing (`open`), and which of the part's holes it covers. The judge is
   `SolusFreeCAD/fit.py` (pure; the API's local OpenCascade preview runs a byte-identical copy,
   `design/occ_fit.py`). Only screw-sized holes (ISO 273 clearance, M2 to M4) can be `blocked`;
   a pin, vent or cable hole over solid is `over_solid` and fine. `enters_part`, `hole_blocked`,
   `not_fastened` (covers the part's screw-sized holes and uses none) and `fit_unchecked` (a
   part, probe or time cap cut the check short: it fails closed) are misfits: `design.dry_run`
   tells SOL to fix the plan, the gate gives no card, and a real build refuses `fit_failed`
   before it commits. Only parts and holes near a new body are read, bounding boxes first. Interference between parts
   that already exist is reported but is not a misfit. Booleans are fuzzy (0.001 mm): an exact
   common read coaxial holes of a sunk plate as no overlap.
5. **Approve and build.** On approval the gate re-runs the preview and refuses on divergence.
   The add-on re-checks the document fingerprint (`stale_plan` if the user edited meanwhile,
   nothing written), then builds in one transaction on the GUI thread, recomputing and
   validity-checking after every op, then judges the fit. Any failure aborts the whole transaction: the document
   is exactly as it was. A success is one undo step in FreeCAD, and the user watches the
   model appear.
6. **Verify.** SOL reads the result: `get_view` for the picture, `check_clearance` against
   mating parts, `measure` for the dimensions that mattered. It reports what is true. If
   something is wrong, SOL proposes a new plan, which is a new card (ADR-046.4); it does not
   patch the previous build silently.
7. **Save.** If the plan ends with a `save` op, the card shows the save row and the file is
   written after the commit. Otherwise `save_document` is a separate card.

## 5. Failure modes (all honest)

| Situation                                            | What happens                                                                                                     |
| ---------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| FreeCAD not running or add-on not installed          | `get_status` says so with a reason; SOL offers setup or asks the user to start FreeCAD; no tool fabricates data. |
| Wrong token or protocol mismatch                     | `addon_unavailable` with `unauthorized` or `protocol_mismatch`; the Settings row shows "Reinstall add-on".       |
| FreeCAD headless                                     | Everything except `get_view` works; `get_view` returns `addon_unavailable` (`gui_required`).                     |
| User edits the document between preview and approval | `stale_plan`; nothing written; SOL re-reads and re-previews.                                                     |
| An op fails (selector no match, recompute failure)   | `op_failed` with op id and reason; transaction aborted; nothing written.                                         |
| Plan too large to review in 40 rows                  | `invalid_plan` `preview_too_large`; SOL splits the design into two plans.                                        |

## 6. Verification evidence (to be filled by T11)

Live runs on FreeCAD 26.3 (`/Applications/FreeCAD.app`): wrist camera mount from a prompt,
the PCB enclosure, an SO-101 part edit, each with the card rows, the build, the view and the
clearance result recorded in `COWORK_QA_freecad.md`. This section stays empty until a real
run produced the evidence; nothing here is claimed from a mock.
