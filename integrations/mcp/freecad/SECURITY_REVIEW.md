# Fork security review — `freecad` @ tree `53c634658442b129c46ed8ca45de7170e5b0defa` — `2026-12-04`

> SKELETON (SOLUSDEV-331 T1). Filled from `integrations/mcp/SECURITY_REVIEW.template.md` as a dated
> section list only: **nothing below is reviewed or ticked.** Append-only: each later review is
> appended as a new dated copy below, never rewriting this one. SIGNATURES LIVE IN PROVENANCE.md
> AND REMAIN BLANK — filling them is a human-only act.
>
> Scope: upstream pinned SHA `72ec8af8c2dd44455532c2aed643e93ff9cb7512` (never imported by the
> server except `freecad_client.py`), the Solus overlay (`solus/`, `bin/launch`, `bin/launch.cmd`,
> `allowlist.yaml`), and the Solus FreeCAD add-on the overlay installs into FreeCAD (ADR-045). The
> overlay is mostly unwritten at this commit: T1 is the paper trail and launcher, T2 the plan IR,
> and T3 (add-on), T4 (server), T5 (companion install) follow. The review is PENDING until they
> land; this skeleton fixes what it must cover.

## Status

**PENDING** — not started. Status of each section: **PENDING(human)** unless a line says otherwise.

## Mechanical guards already in the tree (evidence the reviewer can re-run)

- Tree hash recompute and exclusion log: `tests/test_provenance.py`.
- Launcher law (fixed argv, `env -i` allowlist, exit 78 without `SOLUS_MCP_PYTHON`, no network or
  installer tokens, Windows twin): `tests/test_launch_entrypoint.py`.
- Allowlist shape, no code-execution tool listed, writes confirmation-gated: `tests/test_allowlist_shape.py`.
- Hash-pinned lockfile: `tests/test_lockfile.py` and `integrations/mcp/tests/test_lock_wheels.py`.
- No `execute_code`/`run_fem_analysis` reference, no upstream `server.py` import, no
  `exec`/`eval`/`shell=True` anywhere under `solus/`: `tests/test_no_code_exec.py`.

## 1. Supply chain

- [ ] `upstream/` matches the PROVENANCE-pinned commit (diff against `git archive 72ec8af8` with the logged exclusions).
- [ ] No runtime fetch in `bin/launch`, `bin/launch.cmd` or the entry path.
- [ ] Registry install hooks (upstream's hatchling build is never run; the fork env is built from the lockfile).
- [ ] Lockfile hash-pinned; offline reproduction; dependency audit.

## 2. Least privilege

- [ ] Runs as the invoking user. Filesystem confinement in the server and in the add-on (workspace root, no symlinks, no traversal).
- [ ] Network egress: the server dials 127.0.0.1 only (the add-on's RPC); the add-on binds 127.0.0.1 only. Each endpoint named.
- [ ] No `shell=True`, no dynamic code.

## 3. Sandbox posture — declared (to be completed with T3/T5)

Declared posture: OS user permissions, launcher env scrub, workspace cwd, and the add-on's loopback
listener with a per-install token (mode 0600). **Installing the add-on is a sandbox-posture change**
(ADR-045): it places code in the user's FreeCAD `Mod` directory and opens a loopback listener inside
the FreeCAD process. The companion's install is hash-verified, consented, symlink-refusing and
reversible. Residual: a process running as the same user can read the token and call the add-on's
typed methods (ADR-045 consequences).

## 4. Secret hygiene

- [ ] Env confined to `solus/env_allowlist.py`. The one credential-shaped name, `SOLUS_FREECAD_RPC_TOKEN`, is companion-delivered; check it is never logged, echoed in errors or placed in model context.

## 5. Untrusted I/O

- [ ] Plan, labels, STEP metadata and document contents are inert data (escaped, bounded, never executed). Validator rejects unknown fields, NaN/inf, oversize, cycles.
- [ ] RPC replies from the add-on are untrusted by the server; the add-on's input is untrusted by the add-on (re-validation).

## 6. Destructive actions

- [ ] `build_design` and `save_document` confirmation-gated; one transaction; `stale_plan` guard; `export_document` never overwrites.

## 7. Code-review depth

- [ ] Tier-1 line-read of: `bin/launch`, `bin/launch.cmd`, `solus/server/`, `solus/ops/`, `solus/addon/`, `freecad_client.py`.

## 8. Update path

- [ ] Re-vendor procedure and re-review triggers per PROVENANCE.md.

## Declared sandbox posture

See section 3.

## Sign-off

None. See PROVENANCE.md (blank).
