# Provenance — `freecad`

> Filled from `integrations/mcp/PROVENANCE.template.md` (MCP-03, SOLUSDEV-331 T1). An unfilled
> field, or a stale vendored-tree hash, voids the sign-offs below. **No sign-off is recorded: the
> two lines below are the blank template placeholders and are filled by humans only.**

## Identity

- **Server name:** `freecad` — equals `MCPServerSpec.name` and this directory's name
  (`^[a-z][a-z0-9_]{0,31}$`).
- **Spec location:** `packages/api/src/solus_api/agent/tools/mcp_servers.py::FREECAD` — the one
  spec that binds to this fork (added by SOLUSDEV-331 T7; not yet present).

## Upstream

- **Repository:** `https://github.com/neka-nat/freecad-mcp` — the canonical upstream, not a mirror.
- **Commit SHA:** `72ec8af8c2dd44455532c2aed643e93ff9cb7512` — the exact commit vendored.
- **Tag / version:** `none` (no release tag at the SHA); the add-on's `package.xml` declares
  version `0.1.33` (2026-11-30), which is the version string `pyproject.toml` derives.
- **Fork date:** `2026-12-04` — when `upstream/` was imported at that SHA.
- **Vendored tree hash:** `53c634658442b129c46ed8ca45de7170e5b0defa` — recompute with
  `git rev-parse HEAD:integrations/mcp/freecad/upstream`. Any change to `upstream/` changes this
  hash and mechanically voids the sign-offs (`tests/test_provenance.py` recomputes it on every run
  with the pure-Python hasher shared by every fork).

## License

- **SPDX:** `MIT` — verified against `upstream/LICENSE` ("MIT License") at the pinned commit
  before import (integrations/mcp/LICENCE_VERIFICATION.md method: the LICENSE file read, not the
  GitHub API's reported licence).
- **LICENSE file:** `upstream/LICENSE` — retained verbatim, never edited.
- **NOTICE (Apache-2.0 only):** n/a (MIT).
- **Copyright:** original headers retained in all `upstream/` files; Solus headers only on files
  under `solus/` and `bin/`.

## Local modifications

**`upstream/` has no in-tree edits and is never edited** (fork layout decision, SOLUSDEV-331):
every Solus change lives under `solus/` and `bin/`. The import is byte-identical to upstream at
the pinned SHA **except** the exclusions below, which are omissions, not edits. The exclusion set
is the F6 pattern the kicad fork used (CI automation, agent-instruction files), extended by the
packaging, media and credential-shaped files listed. `.git/` is never vendored by definition. Each
row names a path that existed upstream at the pinned SHA.

| Date       | File(s)                  | What & why                                                                                                                                                                                                                                              | Author                |
| ---------- | ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------- |
| 2026-12-04 | `.github/` (CI workflow) | Not vendored — upstream repo automation, never imported at runtime (F6 exclusion pattern).                                                                                                                                                              | SOLUSDEV-331 T1 agent |
| 2026-12-04 | `Dockerfile`             | Not vendored — upstream's container packaging; the fork runs from the companion's private env, never in Docker (ADR-031).                                                                                                                               | SOLUSDEV-331 T1 agent |
| 2026-12-04 | `.dockerignore`          | Not vendored — belongs to the omitted Dockerfile.                                                                                                                                                                                                       | SOLUSDEV-331 T1 agent |
| 2026-12-04 | `AGENTS.md`              | Not vendored — an agent-instruction file for upstream's own repository (same class as the F6 `CLAUDE.md`/`agents/` exclusions); instructions authored by a third party must not sit where an agent session in this repo can read them as project rules. | SOLUSDEV-331 T1 agent |
| 2026-12-04 | `assets/`                | Not vendored — 7.4 MB of README screenshots and demo GIFs; documentation media, never loaded at runtime. The vendored `README.md` keeps its (now dangling) image links.                                                                                 | SOLUSDEV-331 T1 agent |
| 2026-12-04 | `examples/adk/.env`      | Not vendored — a credential-shaped environment file (a `GOOGLE_API_KEY=` line) in upstream's examples. Nothing credential-shaped enters this repo, and `.env*` files are never written by agents (CLAUDE.md section 7).                                 | SOLUSDEV-331 T1 agent |

Flagged for human decision: the exclusion of `AGENTS.md`, `assets/` and `examples/adk/.env` goes
beyond the original F6 pattern (`CLAUDE.md`, `.claude/`, `agents/`, `.mcp.json`, `.github/`). Each is
trivially reversible by a re-import, which recomputes the hash above.

Install-time note (not an `upstream/` edit): `bin/launch` (and `bin/launch.cmd` on Windows) execs ONLY
the interpreter the companion passes in `SOLUS_MCP_PYTHON` — exit 78 when it is unset, empty,
relative or not executable; never a PATH lookup, never an in-tree fallback — against the
Solus-authored `solus/server/__main__.py`. The fork env is NOT in this tree: it is a per-user
virtualenv in the Solus app-data `mcp-envs/freecad/` directory, built at setup time from
`requirements.lock.txt` with `--require-hashes`. The launchers perform zero network I/O and no
installs.

Attribution note (SOLUSDEV-331): the Solus-authored add-on `solus/addon/SolusFreeCAD/Init.py`
reimplements upstream `Init.py`'s roughly four-line pattern of locating its own folder from
`__file__` (upstream is MIT, see License) and loading the package by file path. No upstream text
is copied; the note is recorded for completeness. It lives under `solus/`, so it is covered by the
tree-hash re-review trigger.

## Solus-authored code (where the fork's behaviour lives)

- `solus/server/` — the typed MCP stdio server (T4). It reuses ONLY upstream's
  `src/freecad_mcp/freecad_client.py` XML-RPC transport (timeouts; no replay of a modifying call)
  and **never imports upstream `server.py`**, whose import registers `execute_code` and friends
  (`tests/test_no_code_exec.py` pins this).
- `solus/ops/` — the plan IR, validation, preview rows and fingerprints (stdlib only; imported
  by both the server and the add-on).
- `solus/addon/SolusFreeCAD/` — the Solus add-on that runs inside FreeCAD (T3): loopback-only
  XML-RPC, per-install token, a fixed typed method set, no code execution (ADR-045). It does not
  import upstream's add-on package. If a later task needs `ip_filter`, `gui_dispatch` or
  `screencopy` from upstream's add-on (none can be imported from the installed add-on: they
  `import FreeCAD` and import each other as `rpc_server.*`), it is COPIED into `solus/` with MIT
  attribution and a row in this section naming the file and upstream SHA.
- `solus/env.allow`, `solus/env_allowlist.py` — the env declaration `bin/launch` is pinned to.

## Exposed tools

- **Allowlist:** `./allowlist.yaml` — authoritative; per-tool `requires_confirmation` lives THERE.
  An **agent DRAFT**, awaiting human ratification (integrations/mcp/CLAUDE.md rule 2). The
  `ServerAllowlist` model forbids extra fields, so the exposed/total ratio is recorded HERE.
- **Exposed / upstream total:** `0 / 18` upstream tools exposed. Upstream registers 18 tools
  (`create_document`, `create_object`, `edit_object`, `delete_object`, `execute_code`,
  `execute_code_async`, `execute_code_headless`, `get_task_status`, `get_async_status`,
  `get_view`, `insert_part_from_library`, `get_objects`, `get_object`, `get_parts_list`,
  `reload_document`, `list_documents`, `get_rpc_status`, `run_fem_analysis`); none is
  registered by this fork. The fork registers **10 Solus-authored typed tools**
  (`get_status`, `list_documents`, `inspect_document`, `inspect_step`, `measure`,
  `check_clearance`, `export_document`, `get_view`, `build_design`, `save_document`; contract in
  `docs/api/freecad-development.md`). `list_documents` and `get_view` share a NAME with an upstream
  tool but are independent Solus implementations with their own schemas.
  Exposing none of upstream's tools requires no written justification beyond this ratio.
- **Never exposed, never registered, never imported:** `execute_code`, `execute_code_async`,
  `execute_code_headless`, `run_fem_analysis`, `insert_part_from_library`, and every other upstream tool
  (ADR-045.3; `tests/test_no_code_exec.py`).
- **Destructive tools:** `build_design` and `save_document` (`requires_confirmation: true`).
  `build_design` takes the whole design plan as one action and runs in one FreeCAD transaction
  (ADR-046). `export_document` writes only NEW files and is not gated; it never overwrites.
- **Environment pins** (flagged for the reviewers): `bin/launch` forwards two companion-delivered
  values, `SOLUS_FREECAD_RPC_PORT` and `SOLUS_FREECAD_RPC_TOKEN` (the per-install bearer token of the
  add-on's loopback RPC, ADR-045.2). The token name is credential-shaped on purpose; it is delivered
  by the companion from `~/.solus/freecad/` (0600), never inherited from the host, never logged.

## Update / rebase policy

- **CVE intake:** GitHub security advisories on `neka-nat/freecad-mcp` (watched through a
  Solus-owned watch of the repository, the same mechanism the other forks use) plus `pip-audit` of
  `requirements.lock.txt` in CI. A CVE in the MCP SDK or its dependencies is a lockfile bump; a CVE in
  upstream's add-on code does not affect Solus (that code is not installed), but is still
  dispositioned in writing.
- **Cadence:** quarterly upstream diff review; a CVE affecting a shipped code path → re-vendor
  within **14 days**.
- **Rebase procedure:** re-import `upstream/` at the new SHA as a fresh verbatim commit (same
  exclusion set), update SHA + tree hash above, re-run the security checklist (scoped re-review
  rules in `SECURITY_REVIEW.template.md` §8). The Solus code does not depend on upstream's add-on or
  server modules, so a rebase only needs `freecad_client.py` re-read.

## Security review sign-off

Both lines required before the fork ships, and again after any re-review trigger ("reviewed by
both devs" — no self-approval, no single-reviewer shipping). **Blank: filled by humans only.**

- **Reviewer 1:** `<name>` — `<date>` — tree hash reviewed: `<SHA>` — checklist:
  `SECURITY_REVIEW.md §<date>`
- **Reviewer 2:** `<name>` — `<date>` — tree hash reviewed: `<SHA>` — checklist:
  `SECURITY_REVIEW.md §<date>`

## Re-review triggers (any of these voids the sign-offs above)

- Any change to `upstream/` (rebase, backport, in-tree edit) — the tree hash makes this mechanical.
- Any allowlist **addition**, or any `requires_confirmation` flip **true→false**. (Removals and
  false→true shrink surface: one reviewer suffices.)
- Any change to `bin/launch`, `bin/launch.cmd`, the `solus/` env allowlist, or the declared sandbox
  posture.
- **Any change to the add-on** (`solus/addon/`): it runs inside the user's FreeCAD and is installed
  by the companion (ADR-045). Installing it is itself a declared sandbox-posture change.
- Any dependency added or version-changed in the lockfile.
- A published CVE in any dependency at a version the lockfile pins.
