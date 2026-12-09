# `integrations/mcp/freecad/` — vendored FreeCAD MCP fork

Solus-owned fork of [`neka-nat/freecad-mcp`](https://github.com/neka-nat/freecad-mcp) (MIT),
vendored verbatim at pinned SHA `72ec8af8c2dd44455532c2aed643e93ff9cb7512` per ADR-031 and the
layout law in `../README.md`. Solus does not run upstream's server: it exposes ten typed tools
(`docs/api/freecad-development.md`) from its own server, which talks to a Solus add-on inside
FreeCAD (ADR-045). Upstream's `execute_code`, `execute_code_async`, `run_fem_analysis` and
`insert_part_from_library` are never exposed, imported or registered.

| Path                                        | Ownership            | Contents                                                                                                                                                               |
| ------------------------------------------- | -------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `upstream/`                                 | third-party (frozen) | Verbatim tree at the pinned SHA with the logged exclusions. Never edited: not even with a PROVENANCE row (fork layout decision).                                       |
| `bin/launch`, `bin/launch.cmd`              | Solus                | The ONLY entrypoint. Fixed argv, `env -i` allowlist, interpreter only from `SOLUS_MCP_PYTHON` (exit 78 otherwise), zero network I/O. Execs `solus/server/__main__.py`. |
| `solus/server/`                             | Solus                | The typed MCP stdio server (T4). Reuses only upstream's `freecad_client.py` transport.                                                                                 |
| `solus/ops/`                                | Solus                | Plan IR, validation, preview rows, fingerprints. Stdlib only: also runs inside FreeCAD's Python.                                                                       |
| `solus/addon/SolusFreeCAD/`                 | Solus                | The add-on installed into FreeCAD by the companion (T3, T5).                                                                                                           |
| `solus/env.allow`, `solus/env_allowlist.py` | Solus                | The environment declaration `bin/launch` is pinned to.                                                                                                                 |
| `allowlist.yaml`                            | Solus (agent draft)  | The exposed tools; awaiting human ratification.                                                                                                                        |
| `requirements.lock.txt`                     | Solus                | Hash-pinned `mcp` and its dependencies.                                                                                                                                |
| `PROVENANCE.md`, `SECURITY_REVIEW.md`       | Solus                | The paper trail. No sign-offs are recorded; humans sign.                                                                                                               |
| `tests/`                                    | Solus                | Launcher, provenance, allowlist, lockfile and no-code-execution law; plan IR tests.                                                                                    |

## Re-vendor procedure

Re-import `upstream/` at the new SHA as a fresh verbatim commit with the same exclusions, update
the SHA and tree hash in `PROVENANCE.md`, re-run the security checklist. CVE clock: re-vendor
within 14 days of a CVE affecting a shipped code path.
