# Fork security review — `local` @ tree `<pinned by the human reviewers>` — `2026-09-07`

> **DRAFT — awaiting human sign-off.** Filled from `integrations/mcp/SECURITY_REVIEW.template.md`
> by the SOLUSDEV-249 agent as the reviewers' worksheet. Append-only: later reviews are appended
> below, never rewrite this one. SIGNATURES LIVE IN PROVENANCE.md AND REMAIN BLANK — filling them
> is a human-only act. Items that require CI or a network-enabled machine are dispositioned
> **PENDING(human/CI)** explicitly rather than ticked on faith.
>
> Scope: the whole directory — there is no upstream. Exposed surface: the three tools in
> `allowlist.yaml` (`scan_folder`, `folder_digest` read-only; `open_in_tool` confirmation-gated).
> Solus-authored code under review: `bin/launch` (42 lines) and `solus/*.py` (~780 lines).
> Tree hash: reviewers pin `git rev-parse HEAD:integrations/mcp/local` at sign-off.

## 1. Supply chain

- [x] No upstream to match — evidence: `ls integrations/mcp/local` shows no `upstream/` or
      `vendor/`; `tests/test_provenance.py::test_provenance_states_solus_authored_with_no_upstream`
      asserts both are absent on every run.
- [x] No runtime fetch — evidence: `bin/launch` read in full (42 lines): `set -eu`, path
      computation, `cd -- "$WORKSPACE"`, `exec /usr/bin/env -i … "$PYTHON" "$FORK_DIR/solus/server.py"`.
      Token scan pinned by `test_launch_contains_no_network_or_installer_commands` (npx/uvx/pip
      install/uv/curl/wget/git clone/nc/ftp/rsync/ssh all absent).
- [x] Registry install hooks — none: nothing here is pip-installed; the companion materializes
      `requirements.lock.txt` into `.venv/` and `bin/launch` runs sources in place.
- [x] Lockfile committed, complete, hash-pinned — evidence: `requirements.lock.txt` carries 455
      `--hash=sha256:` lines over 31 packages (the `mcp==1.29.0` closure, derived from the altium
      lock's `# via` graph — header states this); shape enforced by `tests/test_lockfile.py`
      (exact pins, ≥1 hash each, mcp + its 14 direct deps present, no altium-only package leaked,
      pywin32 keeps its win32 marker). **PENDING(human/CI):** the offline
      `--require-hashes --no-index` reproduction in a network-disabled container; the authoring
      shell had no network and could only attempt a cache-backed install (see completion report).
- [ ] Dependency audit — **PENDING(human/CI):** `pip-audit` against `requirements.lock.txt` is
      the CI dependency-audit job; not runnable in the network-restricted authoring session.
- [ ] Reproducibility — **PENDING(human/CI):** two clean `make mcp-forks` runs resolve identical
      sets (hash pinning makes any divergence a hard install failure).

## 2. Least privilege

- [x] Runs as the invoking user — evidence:
      `grep -rnE 'sudo|setuid|seteuid|runas' solus/ bin/` → no hits.
- [x] Filesystem scope — evidence (tier-1 line-read of `solus/workspace.py`):
      `workspace_root()` raises on an unset/empty `SOLUS_MCP_WORKSPACE` (never cwd);
      `resolve_inside()` refuses empty, absolute, `..`, `.`, backslash/drive forms, then
      `resolve(strict=True)` and `is_relative_to(root)` — a symlink to outside is refused.
      `scan.py::_walk` uses `os.walk(followlinks=False)`, drops symlinked directories, and skips
      symlinked files before any read. Pinned by `tests/test_workspace.py`,
      `tests/test_scan.py::test_symlinks_are_neither_followed_nor_hashed`,
      `tests/test_open_in_tool.py::test_refuses_*`. The one read that can leave the folder by
      design is the worktree `gitdir:` pointer (§4 of the route plan requires it), NARROWED
      (review finding 3): the resolved gitdir AND commondir must lie inside the folder or under
      `Path.home()`, else None (`tests/test_gitremote.py::test_gitdir_pointer_to_etc_is_none`,
      `test_worktree_pointer_outside_home_is_none`, `test_commondir_redirect_outside_root_and_home_is_none`);
      bounded reads of `HEAD`, `commondir`, `config` (≤ 64 KiB), one loose ref, `packed-refs`
      (≤ 1 MiB); only an origin URL (userinfo stripped), branch name, and short sha are surfaced.
- [x] Network egress: **none** — evidence:
      `grep -rnE 'requests|urllib|http\.client|socket\.|fetch\(|axios|net\.connect|WebSocket' solus/ bin/`
      → no hits. The `mcp` SDK's HTTP transports are present in the venv but never imported:
      `server.py` calls `run(transport="stdio")` only.
- [x] No `shell=True` / `os.system` — evidence: `grep -rnE 'shell=True|os\.system' solus/ bin/` →
      no hits. The single subprocess site is `launch.py::spawn_detached` —
      `subprocess.Popen(argv, stdin/stdout/stderr=DEVNULL, start_new_session=True, close_fds=True)`
      with `argv` built by `build_argv` from a fixed absolute binary (`/usr/bin/open`,
      `/usr/bin/xdg-open`, or the `detect.find_tool` result) and the workspace-confined resolved
      path; `--` precedes the path on macOS. Windows `system` uses `os.startfile`. Pinned by
      `tests/test_open_in_tool.py` (argv shapes per platform, absolute binaries, detached
      spawn kwargs).
- [x] Fixed argv — evidence: `bin/launch` has no `$@`/`$*`
      (`test_launch_has_fixed_argv_with_no_argument_passthrough`); the server takes no argv.

## 3. Sandbox posture

- [x] Declared below.
- [ ] Functions under the strictest declared posture — **PENDING(human):** run the three tools
      once under a network-disabled, read-only-outside-workspace wrapper. Expected: no failures
      (the server never writes and never dials).
- [x] Nothing detects/disables sandboxing or self-modifies — evidence: tier-1 read of every
      file; `grep -rnE 'write_text|write_bytes|mkdir|unlink|rmtree|open\([^)]*["'"'"'](w|a)' solus/ bin/`
      → no hits (the server performs zero file writes).

## 4. Secret hygiene

- [x] Environment access confined to the declared allowlist — evidence:
      `grep -rnE 'os\.environ|getenv' solus/ bin/` → two hits: `workspace.py:25`
      (`SOLUS_MCP_WORKSPACE`) and `detect.py:105` (`HOME`, Windows VS Code per-user path only);
      both names are in `solus/env_allowlist.py`, which `bin/launch` is pinned to
      (`test_launch_scrubs_environment_to_the_declared_allowlist`); `solus/env.allow` is a
      strict subset (`test_env_allow_is_a_subset_of_the_declared_allowlist`).
- [x] No credential ever logged — evidence: logging sites are `server.py` `_guarded` (tool
      name + exception type/message), `server.py` `main` (startup), `launch.py` (tool +
      exception). No environment values, no file contents are logged; stderr is the companion's
      local log, never the bridge. **Wire hygiene (findings 1–2):** `open_in_tool` answers the
      fixed `launch failed` (OS error text with absolute paths/username stays in stderr —
      `test_spawn_failure_reason_leaks_no_path_or_user`), and `gitremote.strip_userinfo` drops
      `user:token@` from the origin URL before it leaves the machine
      (`test_origin_url_never_carries_userinfo_credentials`).
- [x] No telemetry/phone-home — covered by the §2 egress grep (no hits).
- [x] No credential persistence — the server writes nothing (§3 grep).
- [x] SecretStore values never reach the server — nothing reads Solus config or credential
      stores; the child env is the seven-name allowlist.

## 5. Untrusted I/O

- [x] Tool inputs treated as hostile — evidence (tier-2 line-read of `server.py`,
      `launch.py`, `workspace.py`): `open_in_tool` args are type-checked, the echoed `tool` is
      bounded to 64 chars, `path` goes through `resolve_inside`. `scan_folder`/`folder_digest`
      take no arguments. No archives are opened (no zip handling anywhere).
- [x] Parsers bound input sizes — evidence: `gitremote.py` bounds every read
      (`MAX_POINTER_BYTES` 4 KiB, `MAX_REF_BYTES` 4 KiB, `MAX_CONFIG_BYTES` 64 KiB,
      `MAX_PACKED_REFS_BYTES` 1 MiB, `MAX_URL_CHARS` 2048) and wraps parsing in a catch-all;
      `scan.py` caps hashing at 32 MiB per file (an explicit byte budget in the read loop, so a
      file growing mid-read is still null-hashed — `test_file_hash_stops_at_the_byte_budget_when_the_file_grows`)
      and abandons the walk at 2001 candidates so memory is bounded by the cap, not the tree
      (`test_collection_stops_at_the_cap_during_the_walk`); streams in 1 MiB chunks. Wire shape is redaction-safe by construction (file `hash` and `digest` are 32-hex
      blake2b-128, git `head` is the 12-hex short form, paths ride as split `parts`) so the
      cloud's `redact_value` never blanks a legitimate scan — pinned by
      `tests/test_scan.py::test_no_wire_string_is_redaction_shaped`. Malformed/oversize/unreadable inputs tested in `tests/test_gitremote.py`
      (garbage pointer, malformed config, oversize config, unreadable config, non-sha ref) and
      `tests/test_scan.py` (over-cap file, unreadable file, missing root). Never-raises pinned
      end-to-end by `tests/test_server.py::test_never_raises_when_every_internal_step_explodes`.
- [x] No `eval`/`exec`/dynamic import on input — evidence:
      `grep -rnE '\beval\(|\bexec\(|__import__|importlib' solus/ bin/` → no hits.

## 6. Destructive actions

- [x] Classification — `scan_folder`, `folder_digest`: read-only (no writes, no spawns).
      `open_in_tool`: launches a desktop application → destructive-class, `requires_confirmation:
      true` with a reason in `allowlist.yaml` (`test_open_in_tool_is_confirmation_gated_with_a_reason`).
- [x] Server-side annotations not relied on — the FastMCP tools carry no `annotations`; the
      allowlist is the only source (`solus_api.bridge.allowlist`).
- [x] No side effects beyond descriptions — tier-2 read: `scan_folder` reads only; `open_in_tool`
      spawns exactly one detached process on the confirmed path.

## 7. Code-review depth — the honest tiers

- [x] **Tier 1 — 100% line-read:** `bin/launch`, `solus/server.py`, `solus/workspace.py`,
      `solus/launch.py` (the only subprocess site), `solus/detect.py`, `solus/gitremote.py`
      (all file reads), `solus/scan.py`, `solus/toolmap.py`, `solus/roster.py`,
      `solus/env_allowlist.py`, `solus/env.allow`. That is every file — ~820 lines.
- [x] **Tier 2** — the `open_in_tool` handler and both file-touching handlers are inside tier 1.
- [x] **Tier 3** — n/a (nothing left unread).
- [x] Non-allowlisted tool code — none exists; `build_server()` raises if the registered set
      ever differs from `TOOL_ROSTER`.
- [x] Depth recorded — above. **Human reviewers must repeat the tier-1 read themselves**; this
      draft is the agent's worksheet, not a sign-off.

## 8. Update path

- [ ] Tree hash on the PROVENANCE sign-off lines — **PENDING(human):** blank until both devs
      sign against `git rev-parse HEAD:integrations/mcp/local`.
- [x] Re-review triggers listed in `PROVENANCE.md` (any `solus/`/`bin/` change, allowlist
      widening, env allowlist change, lockfile change, CVE, a Windows launcher).
- [ ] Both PROVENANCE sign-off lines dated — **PENDING(human).**

---

## Declared sandbox posture

- **macOS / Linux (today):** OS user permissions of the invoking user + `bin/launch` `env -i`
  scrub to seven names with `PATH=/usr/bin:/bin` + cwd = the linked folder + code-level
  confinement (`workspace.py`, symlink refusal in `scan.py`, argv-only spawns with absolute
  binaries in `launch.py`). No writes, no network. Assumes the companion adds nothing further;
  if a per-server sandbox (seatbelt / bwrap) arrives later, the server needs only read access
  to the workspace and the venv, plus the ability to spawn `/usr/bin/open` / `xdg-open` / the
  detected tool binary.
- **Windows:** code paths exist (`detect.py` roots, `os.startfile`), but **no `bin/launch.cmd`
  ships** — the companion refuses the server on Windows (fails closed) until a human approves
  a Windows launcher; `cmd` cannot scrub the environment, so the companion's `child_env`
  allowlist would be the scrub there (same residual the altium fork recorded).

## Residuals for the reviewers

1. NARROWED (finding 3, 2026-09-07): `gitremote.py` follows a worktree `gitdir:` pointer (or a
   `commondir` redirect) only when the resolved target is inside the linked folder or under
   `Path.home()`; anything else answers None. Bounded reads, `HEAD` must exist in the target,
   only origin URL (userinfo stripped) / branch / short sha are surfaced.
2. The lockfile was derived, not compiled, offline (see its header). A network-enabled
   `uv pip compile` regeneration before ship would remove the derivation caveat.

---

## Addendum — `2026-09-07` (SOLUSDEV-250: dependency parsing) — DRAFT, awaiting human sign-off

> Appended, not rewritten (integrations/mcp/CLAUDE.md rule 3). Scope: the new
> `solus/deps.py` (~300 lines) reached from `scan_folder`, plus the `toolmap.py` change that walks
> `requirements*.txt` / `pyproject.toml` / `environment.yml` as `python` tool files. No new tool,
> no new subprocess site, no new env access, no writes. The §7 tier-1 read now also covers
> `solus/deps.py`; human reviewers must repeat it.

### §5 bounds (the untrusted-input items, re-evidenced for the parser)

- [x] Parsers bound input sizes — evidence: `deps.py::_read_bounded` refuses a file whose stat
      size exceeds `MAX_DEP_FILE_BYTES` (256 KiB) and re-checks after a bounded read of
      256 KiB + 1 (a file growing mid-read is still skipped); the entry list stops at
      `MAX_DEPENDENCIES` (500) → `truncated_dependencies: true`; specifiers are whitespace-
      stripped and capped at 128 chars; extras at 8 × 32 chars; every wire string (name,
      specifier, extra) is kept under 40 chars so the cloud's entropic redaction never blanks an
      entry (`tests/test_deps.py::test_no_dependency_string_is_redaction_shaped`,
      `test_specifier_is_capped_and_kept_under_the_redaction_threshold`, `test_file_over_256_kib_is_skipped`,
      `test_dependencies_cap_at_500_then_truncated`).
- [x] Malformed input yields fewer entries, never a crash — evidence: `parse_dependency_file`
      wraps every parser in a catch-all (`test_parser_exception_is_swallowed`); `tomllib` errors,
      `RecursionError` and `ValueError` are caught (`test_pyproject_malformed_yields_nothing`,
      including a `[[` × 5000 nesting bomb); hostile requirement lines (shell metacharacters,
      traversal, NUL bytes, `--hash` tails, 40-char names) are dropped
      (`test_hostile_requirement_lines_are_dropped_or_defanged`); `environment.yml` YAML tags
      (`!!python/object/apply:os.system`) are plain text to the line reader and never
      instantiated (`test_environment_yml_hostile_or_odd_shapes_never_raise`).
- [x] No file is FOLLOWED from a dependency file — evidence: `-r`/`-c`/`-e` and every
      `-`-prefixed line is skipped before parsing (`test_referenced_requirements_files_are_never_followed`:
      `other.txt` referenced by `-r` is neither walked nor parsed); `environment.yml` `- -r …`
      items under `pip:` are skipped the same way.
- [x] No `eval`/`exec`/dynamic import/YAML loader — evidence:
      `grep -nE 'yaml|eval\(|exec\(|__import__|importlib' solus/deps.py` → no hits; TOML is
      parsed by the stdlib `tomllib` (data only), YAML by a 40-line indentation reader.
- [x] Read scope unchanged — evidence: `collect_dependencies` iterates the SAME capped, symlink-
      free, skip-dir-filtered file list `scan.py::_collect` produced; `root.joinpath(*parts)` only
      re-opens entries that walk already admitted (`_walk` drops symlinked files/dirs before any
      read).

### §7 depth

- [x] Tier 1 — `solus/deps.py` and the `toolmap.py` diff line-read in full by the authoring
      agent; **PENDING(human)** for both reviewers.

## 2026-11-19 — Interpreter from `SOLUS_MCP_PYTHON` (SOLUSDEV-329, ADR-031 amendment) — PENDING re-review

> **STATUS: PENDING human re-review by BOTH developers.** A launcher change is a re-review trigger
> (PROVENANCE.md "Re-review triggers"); any sign-off recorded before this date does not cover the
> launchers below. Nothing here is signed — signing is a human-only act.

### What changed and why

The ADR-031 amendment of 2026-11-19 moves each Python fork's private environment out of the
vendored tree into a per-user, owner-only app-data directory (`mcp-envs/local/`), built at setup
time from the hash-pinned lockfile. The companion validates the interpreter (resolves inside the
`mcp-envs` root, owner-only directory, stamp matches the shipped lockfile) and passes it to the
launcher as an absolute path in `SOLUS_MCP_PYTHON`.

- **`bin/launch`.** The hardcoded `$FORK_DIR/.venv/bin/python3` is gone. The interpreter is
  `${SOLUS_MCP_PYTHON:-}`; unless it is an absolute path to an executable the launcher prints one
  line to stderr and exits 78 (EX_CONFIG) — never a PATH lookup, never an in-tree fallback. The
  `env -i` allowlist, fixed argv, PATH constant and workspace handling are unchanged;
  `SOLUS_MCP_PYTHON` is the exec target, not a child variable, so the allowlist is not widened.
- **`bin/launch.cmd` (NEW — never reviewed).** Windows twin modelled on the altium fork's
  human-approved `launch.cmd`: the same `SOLUS_MCP_PYTHON` guard (`exit /b 78` when unset,
  not an absolute path, missing, or a directory), refusal when `SOLUS_MCP_WORKSPACE` is empty
  (`exit /b 1`), fixed argv, and `PATH` pinned to `%SystemRoot%\System32;%SystemRoot%` — the
  nearest Windows equivalent of the POSIX `/usr/bin:/bin` constant. Before SOLUSDEV-329 the
  companion refused this fork on Windows for lack of a `launch.cmd`; it is now launchable there.

### Security assessment

- The interpreter is now chosen by the companion rather than by the tree layout. The trust anchor
  moves to the companion's `mcp-envs` checks (containment, owner-only, stamp) — review those
  together with this launcher.
- The absolute-path requirement closes a PATH/cwd lookup: a relative `SOLUS_MCP_PYTHON` such as
  `python3` would otherwise pass `[ -x ]` against the caller's cwd and then be resolved by
  `env` against the pinned PATH.
- **Windows scrub residual (new surface).** cmd.exe cannot `env -i`: the companion's
  `_child_env` allowlist plus the MCP SDK's inherited Windows floor is the effective child
  environment, exactly as recorded for the altium twin. Reviewers must confirm that residual is
  acceptable for this fork too.

### Re-review triggers — HIT

- Change to `bin/launch`; new `bin/launch.cmd`.

### Evidence

`tests/test_launch_entrypoint.py` executes `bin/launch` with a recording stub interpreter: exit 78 when
`SOLUS_MCP_PYTHON` is unset, empty, missing, non-executable or relative (a decoy `python3` on PATH
and in cwd is never run); with a valid value it execs exactly `[$SOLUS_MCP_PYTHON,
<fork>/solus/server.py]` and the child sees only the declared allowlist. `launch.cmd` is checked
by content only (no Windows host in CI): `%SOLUS_MCP_PYTHON%`, the `exit /b 78` guard, no `.venv`,
the `SOLUS_MCP_WORKSPACE` refusal, no argument passthrough. **PENDING(human):** run `launch.cmd`
on a real Windows machine.

### Sign-off

None — PENDING re-review by both developers (record the result in PROVENANCE.md).

## Addendum — `2026-11-20` (SOLUSDEV-326: remote URL credentials) — DRAFT, awaiting human sign-off

> Appended, not rewritten (integrations/mcp/CLAUDE.md rule 3). Scope: `solus/gitremote.py`
> `strip_userinfo` and its one caller, `_origin_url`, which puts the cleaned origin URL into
> `git_info`'s `remote_url`. That URL crosses the bridge. Tests: `tests/test_gitremote.py`. No new
> tool, no new subprocess site, no new file read, no env access, no writes. The §7 tier-1 read
> now also covers `strip_userinfo`; human reviewers must repeat it.

### What leaked before this change

The function as it stood at `f27abb41` (identical to `e5cdba8c^`), run on the inputs below. The
caller then cut `?` and `#` after the function returned. "Kept" means the function returned the
input text, which the caller then sent on as the origin URL:

- `https://user:pa/ss@host/r`: kept whole. The userinfo is cut only from the authority, which
  ends at the first `/`, so the password's start and the rest stayed in the URL.
- `https://host.example/o/glpat-SECRET@r.git`: kept whole. A token in the path with an `@`.
- `a:secret@host://x/y`: kept whole. Text before `://` that is no scheme name.
- `https://host.example/r.git ; oauth2:glpat-SECRET`: kept whole. Whitespace and `;` inside the
  URL.
- `https://github.com/o/r@v2.git`: kept whole. An `@` in the path; no secret, but the cleaner
  could not tell userinfo from path.

The query and fragment cases (`https://host.example?t=/glpat-SECRET`, `…#/glpat-SECRET`) were
already cut by the caller, so they did not leak; the function itself now cuts them as well.
`https://user:p#ss@host/r` gave `https://host/r` before and after.

### The new rules (`strip_userinfo`, docstring)

- `?` and `#` are cut once across the whole URL (authority and path), so a secret may hold them
  or `/`.
- For `scheme://` URLs only what follows the LAST `@` of the authority is kept.
- scp-style URLs drop everything before the LAST `@`, except the literal `git` user, which is kept.
- `None` (fail closed) on whitespace or `;`, on an `@` left in the path, on a host that is not a
  plain `host[:port]` or a bracketed IPv6 literal, and on text before `://` that is no scheme name.
- `_origin_url` gives no `remote_url` when the URL cannot be cleaned, and the length bound stays.

### Evidence

- `env -u VIRTUAL_ENV uv run --no-sync pytest -q -p no:cacheprovider integrations/mcp/local/tests/test_gitremote.py -k strip_userinfo`:
  `31 passed` (the pure-function test, 12 fail-closed or no-leak cases, 18 exact answers).
- `env -u VIRTUAL_ENV uv run --no-sync pytest -q -p no:cacheprovider integrations/mcp/local/tests`:
  `281 passed`.
- `grep -n 'log\|print' integrations/mcp/local/solus/gitremote.py`: no hits. The function logs
  nothing and writes nothing.

### §5 untrusted I/O (the remote URL is read from the customer's `.git/config`)

- [x] Userinfo (up to the last `@` of the authority), the query and the fragment are cut, and a
      URL that cannot be cleaned gives `None`. A token in a URL path is not cut (residual below).
      Evidence: `test_strip_userinfo_fails_closed_or_leaks_no_secret` (12 inputs, including
      `https://user:pa/ss@host/r`, the `;` and whitespace injections, and the `@` in path),
      `test_strip_userinfo_exact_answers` (18 inputs with exact expected answers, including
      `a:secret@host://x/y` → `None`, `https://u:t@host.example?x=/glpat-SECRET` →
      `https://host.example`, and `git@github.com:o/r.git` kept).
- [x] `?` and `#` are removed from the whole URL, inside the function. Evidence:
      `test_remote_query_credentials_are_removed` (through `git_info`) and the
      `?`/`#` rows of `test_strip_userinfo_exact_answers`.
- [x] A URL that cannot be cleaned yields no origin URL. Evidence:
      `test_origin_url_is_none_when_the_url_cannot_be_cleaned` (`https://user:pa/ss@host/r` and
      `https://h/r ; glpat-SECRET`), `test_origin_url_never_carries_userinfo_credentials`.
- [x] The read path that calls the function never raises on odd config, and its reads stay
      bounded.
      Evidence: `test_never_raises_even_when_reads_explode`, `test_malformed_config_is_none`,
      `test_oversize_config_is_none`.
- [x] Pure: no I/O and no state in `strip_userinfo`. Evidence: `test_strip_userinfo_is_pure`.
- [x] An `@` that is ambiguous in the scp form gives no URL (`2637582c`, after the doc
      verification of 2026-11-20): more than one `@`, or no `host:path` after it, gives `None`,
      and only the `git` user is kept. So `git@host:o/r@glpat-SECRET` no longer yields the
      secret, and the relay's `clean_remote` follows the same rule (`TOKEN@host:o/r.git` gives
      `host:o/r.git`). Evidence: `test_strip_userinfo_exact_answers` (`git@host:o/r@glpat-SECRET`,
      `u:pa@ss@host:o/r` and `tok@host:o/r@x` give `None`) and the relay's
      `test_remote_urls_lose_every_credential`.
- [ ] Residual, not fixed in this tree. A token in a URL path (`https://host.example/glpat-SECRET/r.git`)
      is returned whole: no rule tells a token in a path from an organisation or repository name.
      The Solus API masks known token shapes and entropic tokens (`redact_text`) before model
      context. The reviewers decide whether this counts as a leak.

### §4 secret hygiene

- [x] No credential is logged or persisted by the function or its caller. Evidence: the grep
      above (no logging or print in `gitremote.py`); the caller writes nothing.
- [ ] The bridge's own handling of `remote_url` (the cloud side) is not in this tree and is not
      re-reviewed here.

### §7 depth

- [x] Tier 1 — `solus/gitremote.py` (`strip_userinfo`, `_origin_url`) line-read by the authoring
      agent. **PENDING(human)** for both reviewers.

## §2026-12-04 SOLUSDEV-331 T10: FreeCAD suffix and detection (re-review needed)

Written by the authoring agent as a note, not a sign-off. Changes under `solus/`:

- `solus/toolmap.py`: `.fcstd` maps to tool `freecad` (case-insensitive, exact suffix; `.fcstd.bak`
  and `.fcstd1` do not match).
- `solus/detect.py`: probes FreeCAD. macOS checks only the pinned `/Applications/FreeCAD.app`;
  Linux uses `shutil.which("freecad")`; Windows lists `C:\Program Files` and accepts only a
  directory whose whole name matches `FreeCAD <major>[.<minor>...]`, then the fixed
  `\bin\FreeCAD.exe` under it. A look-alike name is never probed. `tools_installed` gains a
  `freecad` boolean. Nothing is launched and no new path is read beyond an existence check.

- [ ] Reviewer 1 re-review of `solus/toolmap.py` and `solus/detect.py` against the tree hash.
      **PENDING(human)**
- [ ] Reviewer 2 re-review. **PENDING(human)**

Open item for the owner of the cloud side: `ScannedFile.tool` in
`packages/api/src/solus_api/connectors/local_folder.py` is `Literal["kicad", "altium", "cad",
"arduino", "python"]` with `extra="forbid"`, so a scan carrying a `freecad` file is rejected until
that literal (and `PROJECT_KINDS`) gains `freecad`. Land that before this change ships.
