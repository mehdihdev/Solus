# Fork security review — `code` @ tree `<pinned by the human reviewers>` — `2026-09-07`

> **DRAFT — awaiting human sign-off.** Filled from `integrations/mcp/SECURITY_REVIEW.template.md`
> by the SOLUSDEV-250 agent as the reviewers' worksheet. Append-only: later reviews are appended
> below, never rewrite this one. SIGNATURES LIVE IN PROVENANCE.md AND REMAIN BLANK — filling them
> is a human-only act. Items that require CI or a network-enabled machine are dispositioned
> **PENDING(human/CI)** explicitly rather than ticked on faith.
>
> Scope: the whole directory — there is no upstream. Exposed surface: the six tools in
> `allowlist.yaml` (`probe_environment`, `plan` read-only; `create_environment`, `install`,
> `run`, `test` confirmation-gated). Solus-authored code under review: `bin/launch` (47 lines)
> and `solus/*.py` (~950 lines). Tree hash: reviewers pin
> `git rev-parse HEAD:integrations/mcp/code` at sign-off.
>
> Threat model note: unlike `local`, this server EXECUTES on confirmation — installs (network
> egress by the user's pip/uv), scripts and pytest in the user's workspace venv. That is its
> declared function under the ADR-031 amendment of 2026-09-07; the review question is whether it
> can do anything BEYOND the confirmed argv, outside the workspace, or without the gate.

## 1. Supply chain

- [x] No upstream to match — evidence: `ls integrations/mcp/code` shows no `upstream/` or
      `vendor/`; `tests/test_code_provenance.py` asserts both are absent on every run.
- [x] No runtime fetch at LAUNCH — evidence: `bin/launch` read in full (47 lines): `set -eu`,
      path computation, `cd -- "$WORKSPACE"`, `exec /usr/bin/env -i … "$PYTHON"
      "$FORK_DIR/solus/server.py"`. Token scan pinned by
      `test_launch_contains_no_network_or_installer_commands` (command lines only — the comment
      block mentions installs to say they are NOT done here).
- [x] Registry install hooks — none: nothing here is pip-installed; the companion materializes
      `requirements.lock.txt` into `.venv/` and `bin/launch` runs sources in place.
- [x] Lockfile committed, complete, hash-pinned — evidence: `requirements.lock.txt` carries 455
      `--hash=sha256:` lines over 31 packages (`mcp==1.29.0` closure), byte-identical below the
      header to the `local` fork's lock (`test_lockfile_body_is_identical_to_the_local_forks`);
      shape enforced by `tests/test_code_lockfile.py`. **PENDING(human/CI):** the offline
      `--require-hashes --no-index` reproduction.
- [ ] Dependency audit — **PENDING(human/CI):** `pip-audit` against `requirements.lock.txt`.
- [ ] Reproducibility — **PENDING(human/CI):** two clean `scripts/install-mcp-forks.sh` runs.

## 2. Least privilege

- [x] Runs as the invoking user — evidence: `grep -rnE 'sudo|setuid|seteuid|runas' solus/ bin/`
      → no hits.
- [x] Filesystem scope — evidence (tier-1 line-read of `solus/workspace.py`, verbatim the
      `local` module — `test_is_verbatim_the_local_forks_module_below_the_docstring`): every
      caller path (`path`, `environment`, `script`, `target`) passes `plan.py::_relative`
      (relative, traversal-free, no `-` prefix, no NUL/newline, ≤ 512 chars) and then
      `resolve_inside` (symlink-resolved, must stay under the root). The one deliberate
      exception: the venv INTERPRETER file may be a symlink to a system python (every venv is),
      so `execute.py::resolve_executable` confines its DIRECTORY (`resolve_inside(parent)`) and
      requires the file to exist and be executable — a venv directory that is itself a symlink
      outside is refused (`test_install_refuses_a_venv_symlinked_outside`,
      `test_relative_interpreter_must_live_inside_the_workspace`). `create_environment` refuses
      an existing/symlinked target and a parent outside the root.
- [x] Network egress: **none by the server** — evidence:
      `grep -rnE 'requests|urllib|http\.client|socket\.|fetch\(|axios|net\.connect|WebSocket' solus/ bin/`
      → no hits; `server.py` runs `transport="stdio"` only. The CHILD of a confirmed `install`
      reaches the package index through the user's own pip/uv — that is the tool's declared
      function (allowlist reason says so) and is the amendment's explicit allowance.
- [x] No `shell=True` / `os.system` — evidence: `grep -rnE 'shell=True|os\.system' solus/ bin/`
      → no hits. Exactly two subprocess sites: `execute.py:122` (`subprocess.Popen(argv,
      cwd=workspace, env=scrubbed, stdin=DEVNULL, stdout/stderr=tempfile,
      start_new_session=True, close_fds=True)`) and `probe.py:53` (`subprocess.run(argv,
      stdin=DEVNULL, capture_output=True, timeout=…, env=scrubbed, start_new_session=True)`).
      Every argv is a list assembled by `plan.py` from validated fields, or a fixed probe list.
- [x] Fixed argv — evidence: `bin/launch` has no `$@`/`$*`
      (`test_launch_has_fixed_argv_with_no_argument_passthrough`); the server takes no argv.
      Caller-influenced argv elements: package strings (PEP 508 regex, no `-`/`://`/`/`/space —
      `test_install_refuses_option_url_path_and_malformed_packages`, 19 hostile shapes), the
      script/target path (confined, not `-`-prefixed), the run `args` (the script's own argv,
      after the script path; ≤ 32 × 256 chars, no NUL/newline), the python version
      (`^3\.\d{1,2}$`). `--` precedes packages and the pytest target.
- [x] Binaries pinned — evidence: `execute.py::SEARCH_ROOTS` is a fixed list; `pinned_which`
      never reads the inherited PATH (`test_pinned_which_never_consults_the_inherited_path`);
      `bin/launch` pins PATH to `/usr/bin:/bin` regardless.

## 3. Sandbox posture

- [x] Declared below.
- [ ] Functions under the strictest declared posture — **PENDING(human):** run `probe_environment`
      and `plan` under a network-disabled, read-only-outside-workspace wrapper (expected: no
      failures); run one confirmed `run` and `test` the same way (expected: only the workspace
      and TMPDIR are written).
- [x] Nothing detects/disables sandboxing or self-modifies — evidence: tier-1 read of every
      file; `grep -rnE 'write_text|write_bytes|mkdir|unlink|rmtree|open\([^)]*["'"'"'](w|a)' solus/ bin/`
      → no hits. The server's own writes are two `tempfile.TemporaryFile()` spools in
      `execute.py:121` (unlinked on creation, under TMPDIR). Everything else that writes is the
      CHILD the user confirmed (venv creation, pip, the script) — inside the workspace by cwd
      and by the confined venv path.

## 4. Secret hygiene

- [x] Environment access confined to the declared allowlist — evidence:
      `grep -rnE 'os\.environ|getenv' solus/ bin/` → three hits: `workspace.py:27`
      (`SOLUS_MCP_WORKSPACE`), `execute.py:88` and `probe.py:46` (both read ONLY
      `PASSTHROUGH_NAMES` = `HOME`, `LANG`, `TMPDIR`). All in `solus/env_allowlist.py`, which
      `bin/launch` is pinned to (`test_launch_scrubs_environment_to_the_declared_allowlist`);
      `solus/env.allow` is a strict subset. The inherited `VIRTUAL_ENV` is passed by the
      launcher but never READ: `scrubbed_env` sets it from the plan.
- [x] Children never inherit a secret — evidence: `execute.py::scrubbed_env` builds the child
      env from scratch: exactly `PATH`, `HOME`, `LANG`, `TMPDIR`, `VIRTUAL_ENV`
      (`test_scrubbed_env_is_exactly_the_documented_names` seeds `AWS_SECRET_ACCESS_KEY`,
      `GITHUB_TOKEN`, an evil PATH and a foreign VIRTUAL_ENV and asserts none reach the child).
- [x] No credential ever logged — evidence: four logging sites (`server.py:82` tool name +
      exception type/message, `server.py:198` startup, `probe.py:166` and `execute.py:188`
      exception TYPE only). No environment values, no child output is logged; stderr is the
      companion's local log, never the bridge. **Wire hygiene:** argv carries no absolute
      workspace path (`test_no_ok_argv_carries_an_absolute_path`); refusal reasons echo at most
      64 chars of caller input (`test_install_echoes_a_bounded_slice_of_the_offender`);
      `stdout_tail`/`stderr_tail` ARE the child's output (declared — the cloud's ingress
      redaction owns that side per the template note).
- [x] No telemetry/phone-home — covered by the §2 egress grep (no hits).
- [x] No credential persistence — the server writes only the two temp spools (§3).
- [x] SecretStore values never reach the server — nothing reads Solus config or credential
      stores; the child env is the five-name scrub.

## 5. Untrusted I/O

- [x] Tool inputs treated as hostile — evidence (tier-2 line-read of `plan.py`, `server.py`):
      `plan_action` re-validates every field from an untrusted dict regardless of FastMCP's
      typing (action ∈ 4 names, `args` an object, each field type/shape/bound checked —
      `tests/test_code_plan.py`, 80+ cases incl. `None`, ints, bools, oversize, NUL). No
      archives are opened.
- [x] Parsers bound input sizes; malformed input never crashes — evidence: probe JSON
      (`pip list`, `conda env list`) is parsed under `try` with shape checks and caps (300
      packages, 32 envs, 39-char strings — `test_env_dir_is_found_last_and_pip_garbage_is_empty`,
      `test_conda_garbage_and_cap`); captured stdout is cut at 1 MiB before parsing
      (`test_run_capture_bounds_stdout`); child output is spooled to disk and tailed to 16 KiB
      (`test_tails_are_cut_to_16_kib`, undecodable bytes replaced). Never-raises pinned
      end-to-end by `test_never_raises_when_every_internal_step_explodes` (server) and
      `test_never_raises_when_probes_explode`.
- [x] No HIDDEN `eval`/`exec`/dynamic import — evidence:
      `grep -rnE '\beval\(|\bexec\(|__import__|importlib' solus/ bin/` → no hits. `run` and
      `test` are DECLARED interpreter tools (their function), confirmation-gated, executing only
      a workspace-confined script/target with the workspace venv interpreter.
- [x] Bounded execution — evidence: `timeout_seconds` 1..600 (default 600) enforced in `plan.py`
      (`test_run_refuses_bad_timeouts`); `default_runner` SIGKILLs the process GROUP on timeout
      (`test_default_runner_kills_the_whole_process_group_on_timeout` spawns a grandchild and
      asserts it dies); stdin is closed (`test_default_runner_stdin_is_closed`).

## 6. Destructive actions

- [x] Classification — `probe_environment` (spawns `--version` / `pip list` / `conda env list`
      probes: read-only, no writes) and `plan` (pure) are non-destructive. `create_environment`
      (writes a venv), `install` (network + writes into the venv), `run` and `test` (arbitrary
      code) are destructive-class, each `requires_confirmation: true` with a reason in
      `allowlist.yaml` (`test_read_tools_are_unconfirmed_and_acting_tools_are_gated_with_reasons`).
- [x] Server-side annotations not relied on — the FastMCP tools carry no `annotations`; the
      allowlist is the only source (`solus_api.bridge.allowlist`).
- [x] No side effects beyond descriptions — tier-2 read: each gated handler plans, then runs
      EXACTLY the planned argv (`test_gated_tools_execute_exactly_what_plan_answers`,
      `test_run_executes_for_real_over_the_wire` observes the child's argv); a refused plan never
      reaches the executor (`test_refusals_over_the_wire_never_execute`).

## 7. Code-review depth — the honest tiers

- [x] **Tier 1 — 100% line-read:** `bin/launch`, `solus/server.py`, `solus/workspace.py`,
      `solus/plan.py`, `solus/execute.py` (both subprocess sites, all env access, the temp
      spools), `solus/probe.py`, `solus/roster.py`, `solus/env_allowlist.py`, `solus/env.allow`.
      That is every file — ~1000 lines.
- [x] **Tier 2** — all four gated handlers and the probe are inside tier 1.
- [x] **Tier 3** — n/a (nothing left unread).
- [x] Non-allowlisted tool code — none exists; `build_server()` raises if the registered set
      ever differs from `TOOL_ROSTER`.
- [x] Depth recorded — above. **Human reviewers must repeat the tier-1 read themselves**; this
      draft is the agent's worksheet, not a sign-off.

## 8. Update path

- [ ] Tree hash on the PROVENANCE sign-off lines — **PENDING(human).**
- [x] Re-review triggers listed in `PROVENANCE.md` (any `solus/`/`bin/` change, allowlist
      widening, env allowlist or `SEARCH_ROOTS` change, lockfile change, CVE, a Windows launcher).
- [ ] Both PROVENANCE sign-off lines dated — **PENDING(human).**

---

## Declared sandbox posture

- **macOS / Linux (today):** OS user permissions of the invoking user + `bin/launch` `env -i`
  scrub to eight names with `PATH=/usr/bin:/bin` + cwd = the linked folder + code-level
  confinement (`workspace.py`, `plan.py` validation, `execute.py` scrubbed child env, pinned
  search roots, process-group timeout). The server itself makes no network connections and
  writes only two temp spools. CONFIRMED CHILDREN run with the user's full OS permissions inside
  the workspace cwd — that is the declared function; a per-server sandbox (seatbelt / bwrap)
  arriving later should grant the child read/write on the workspace and TMPDIR, read on the
  system interpreters/uv/conda roots, and network only for `install`.
- **Windows:** `Scripts/python.exe` layouts are recognised by `plan.py`, but **no
  `bin/launch.cmd` ships** — the companion refuses the server on Windows (fails closed) until a
  human approves a Windows launcher; `os.killpg` is absent there, so the timeout would fall back
  to killing the direct child only (`execute.py::_kill_group`) — a Windows review item.

## Residuals for the reviewers

1. **Bare tool names in argv.** `uv` / `python3.X` appear by bare name on the approval card and
   are resolved at execution against `SEARCH_ROOTS` (which includes `~/.local/bin`, `~/.cargo/bin`
   and the conda user roots under `$HOME`). Chosen so the card never carries an absolute path
   with the username; the trade-off is that the resolution is by pinned LIST rather than a
   single pinned path. A user-writable root (`~/.local/bin`) is the user's own machine — same
   trust as their PATH — but reviewers should confirm they accept the list.
2. `probe_environment` runs `--version` on whatever `SEARCH_ROOTS` yields for the fixed names
   and `pip list` on the workspace venv's interpreter, unconfirmed (read-only by contract).
   Phase 4 security review C1 found that a directory merely containing `bin/python` — i.e.
   workspace content a cloned repo can commit — was treated as that venv, a drive-by execution
   path through the desktop's poll. `plan.venv_python` now requires a `pyvenv.cfg` AND an
   interpreter that resolves OUTSIDE the workspace (every venv links or copies the base
   interpreter); a planted script resolves inside and is never run
   (`tests/test_code_probe.py::test_a_planted_workspace_interpreter_is_never_executed`). What
   remains is execution of the user's OWN base interpreter, which the contract (§4) requires.
3. The lockfile is a copy of the `local` fork's derived (not compiled) lock — the same
   regeneration caveat applies.

## 2026-09-12 — SOLUSDEV-261 Git extension (agent verification)

This supplements the prior review; it does not supply either human shipping sign-off.

- [x] Five fixed tools, two gated writes; no raw shell/argv/repository URL inputs.
- [x] Complete patch/branch/index/destination previews; strict argument schemas.
- [x] Same-OID branch switches and changed index/remote tips refuse stale actions.
- [x] Fixed Git/SSH runtime, scoped transports, hooks/helpers/configuration restricted.
- [x] Bounded subprocess output/deadlines, owned-operation locks and readback checks.
- [x] Uncertain writes persist as possibly applied and require inspection, no auto retry.
- [x] Ignored dependencies are not traversed; tracked paths and metadata remain checked.
- [x] 41 Git tests,83 confirmation/bridge tests,246 Code/registration tests passed.
- [x] Fresh code review and independent security review passed after findings were fixed.
- [ ] Both human reviewers ratify the changed source tree before shipping.

Read-only ForgeTS observation succeeded; no live commit or push was attempted.
Existing conflicts, unsupported Git layout/configuration and absent trusted SSH
credentials remain refusals. Final output is bounded; no incremental log-stream
claim is made by this slice.

## 2026-09-12 — SOLUSDEV-261 Arduino extension (agent verification)

Scope: pinned Uno toolchain preparation/compilation, strict MCP registration,
complete confirmation previews, and truthful command outcomes. Human shipping
signatures remain outstanding; these results are not human ratification.

- [x] CLI and nine vendor archives pinned by digest and size; installed content,
  internal links, configuration and generated metadata verified exactly.
- [x] Compiler bytes sealed; Bubblewrap data/descriptor mounts bind execution to
  verified bytes and held directories. No host home, network or real devices mounted.
- [x] Empty/partial/unknown runtime state refuses; no automatic repair or retries.
- [x] Approval previews bind all logical argv/mount identities and source state;
  only internal OS descriptor numbers are substituted after validation.
- [x] Strict transport inputs expose only the frozen Uno FQBN and refuse extra fields.
- [x] Bounded source snapshots, output/deadline limits, cancellation and cleanup;
  regression tests preserve replaced directories and confine partial-copy cleanup.
- [x] Full hard-capped compiler JSON validated internally; only bounded tails returned.
  Artifact display remains complete through central prompt containment/redaction.
- [x] Failed/uncertain/no-op commands receive truthful history and error filing.
- [x] Independent code/Python and security reviews passed, all findings resolved.
- [x] 315 Code tests passed with 88.21% line coverage; 222 bridge/confirmation/prompt
  tests passed. Source lint and typing passed.
- [x] Actual engine prepared a disposable `.venv/a2qe` toolchain, compiled generated
  Blink offline, verified ELF/HEX artifacts, then reused the verified build without
  starting another compiler. No device was opened or flashed.

The disposable proof is not a production SOL approval or physical-board proof.
Production preparation/compilation still require their concrete human cards.

## 2026-10-18 — SOLUSDEV-317 command execution, processes, profiles, sandbox

**DRAFT — agent verification, awaiting human sign-off.** Authority: DECISIONS.md ADR-031
amendment of 2026-10-18; contract `docs/api/code-command-execution.md` §1–4, §5.4. These
results are not human ratification; both PROVENANCE sign-offs are void until re-signed.

New surface: `exec` (gated, streams), `process_start` / `process_stop` (gated),
`process_status` (read), `profile_capture` / `profile_delete` (gated), `profile_list` (read).

Posture:

- [x] **argv only.** Strict Pydantic transport models (`extra=forbid`, no coercion). No
  shell string reaches a process; `argv[0]` resolves to an absolute program without the
  inherited PATH (workspace file → absolute in an allowed root → `<env>/bin` → profile PATH
  → `SEARCH_ROOTS`) and the result shows the resolved path.
- [x] **Deny table** (`solus/command_deny.py`, plain literals mirrored by the cloud
  `CommandPolicy`), checked on the proposed name, the resolved program and its realpath:
  shells, wrappers, elevation/namespace tools, `git` and every `git-*` helper (SOL uses
  the dedicated, previewed git tools), inline-code interpreter options (python fails
  closed on unknown leading options), loader specifiers containing whitespace/controls or
  any non-`file:` URL scheme, perl/ruby module values (also inside short-option
  clusters). Names are normalised (case, version/build suffixes, `<known name><non-letter>…`
  prefixes, GNU `g` prefixes of wrappers, aliases).
- [x] **Sandbox or refuse** for EVERY executing tool (`create_environment`, `install`,
  `run`, `test`, `exec`, `process_start`, `profile_capture`): the planner refuses with
  `sandbox unavailable: …` when the cached probe fails. macOS: root-owned
  `/usr/bin/sandbox-exec` with a constant profile (writes only to the workspace, temp, a
  few devices and the declared HOME caches; the WHOLE gitdir is read-only — the `.git`
  entry, the resolved gitdir (gitfile targets) and its common dir — and `~/.solus` is
  denied, so git operations inside sandboxed commands cannot write the repository; launchctl/osascript/open/osacompile/automator exec denied; AppleEvents and
  LaunchServices lookups denied). Linux: Solus-authored `solus/landlock_exec.py` (ctypes
  only, `-I`, fixed minimal environment, child environment over an inherited descriptor,
  NO_NEW_PRIVS, best-ABI write rights, ABI ≥ 6 socket/signal scoping, network left open
  by decision). Real sandbox-exec tests run on macOS; real Landlock tests skip off Linux.
- [x] **Git metadata detection** around every sandboxed command: full-content, mode-aware
  digest of the protected set; any cap → always "changed" (`git_metadata_changed: true`).
  The command's process group — and every descendant seen in process-table snapshots,
  including ones that left the group via setsid — is killed after the leader exits,
  before the check. Linux servers set PR_SET_CHILD_SUBREAPER so orphans stay visible.
- [x] **Loader injection**: `LD_PRELOAD`, `LD_AUDIT`, `DYLD_INSERT_LIBRARIES`,
  `GCONV_PATH` never reach a child; profiles additionally drop `BASH_ENV ENV
  PROMPT_COMMAND PYTHONSTARTUP` and secret-shaped names.
- [x] **Profiles**: fixed `CAPTURE_SCRIPT` with the setup file as `$1`; setup files are
  workspace files or realpaths under `/opt/ros/` (≤ 256 KiB, `.bash`/`.sh`); stored at
  `~/.solus/code-profiles/<key>/` atomically (0600/0700, `schema_version 1`), re-validated
  on load (corrupt or tampered → refusal, never a crash), values never returned.
- [x] **Processes**: ≤ 4 running, ≤ 16 entries, 30 min retention, 256 KiB ring of complete
  lines, 64 KiB per answer, `max_runtime_seconds` enforced, SIGTERM → 5 s → SIGKILL to
  the group and the snapshotted descendant tree,
  stop-all on stdin EOF/SIGTERM/SIGINT (real-server test), orphan reaping by start token
  (`/bin/ps -o lstart=` / `/proc/<pid>/stat`), no PR_SET_PDEATHSIG, never restarted.
- [x] Companion: `code.exec` progress relayed like `code.run`; `run test exec
  process_start process_stop profile_capture install create_environment` are never
  replayed and their transport errors are not retryable.

Residual risks for the reviewers (the deny table is defense in depth behind the human
card and the sandbox; it is intentionally not expanded further):

- Reads, exec and network are unrestricted on both platforms; a confirmed command can
  read anything the user can and talk to the network.
- macOS: launchd job submission over XPC is not blocked (only the CLI tools and
  AppleEvents/LaunchServices lookups are); `sandbox-exec` is deprecated by Apple.
  DYLD_* variables are stripped by SIP when crossing `/usr/bin/sandbox-exec`, so a ROS
  profile's `DYLD_LIBRARY_PATH` may not reach the target.
- Descendant tracking is snapshot-based (every 0.5 s): a descendant that double-forks
  between snapshots (macOS has no subreaper) can survive a stop. No cgroups by decision.
- Linux: Landlock grants only — git metadata is protected by detection, not prevention; file metadata (chmod/chown/utimes) is not confined; ABI < 3 cannot confine
  truncate, ABI < 6 cannot scope abstract sockets/signals. Cache directories that do not
  exist yet are not writable on Linux (Landlock needs an existing path).
- The deny table cannot see what an allowed program does (`make`, `npm run`, workspace
  scripts run project code by design — flagged as `project_scripts` on the card).
- A gitdir outside the workspace is protected by the profile rules but its contents are
  outside the writable set anyway unless it lives under temp or a cache.
- Server process registry lives in memory; a SIGKILLed server leaves processes until the
  next start reaps them (start-token match).

Re-review triggers added by this slice: any change to `HOME_CACHES` (adding a cache), the
macOS profile, `landlock_exec.py`, `command_deny.py` tables, `CAPTURE_SCRIPT`, the profile
filters, process bounds, or `SEARCH_ROOTS`.

- [ ] Both human reviewers ratify the changed source tree before shipping.

### 2026-10-19 addendum — SOLUSDEV-317 Phase 4 fixes (append-only; the entry above stands as written)

**DRAFT — agent verification, awaiting human sign-off.** Authority:
`docs/api/code-command-execution.md` §9 (Phase 4 security amendments, 2026-10-19).

Correction to the entry above: "Git metadata detection **around every sandboxed
command**" was not true as shipped on 2026-10-18 — only the one-shot tools (`run`, `test`,
`exec`, `install`, `create_environment`, `profile_capture`) compared the digest;
`process_start` did not. Fixed below (§9.3).

Fixes verified by tests in this slice:

- [x] **C1 / §9.1 — the probe never executes workspace code.** `probe_environment` reads
  a workspace venv's packages from `site-packages/*.dist-info/METADATA` (Name/Version;
  ≤ 4096 directory entries, ≤ 4 site dirs, ≤ 64 KiB per file, ≤ 300 packages +
  `truncated`, no symlinked dist-info or METADATA) and its Python version from
  `pyvenv.cfg`. It never starts `<venv>/bin/python`, pip or `uv pip list`. System
  interpreters on the pinned roots are still asked `--version`. Real test: a `.venv` whose
  `bin/python` links to a real interpreter and whose site-packages carries an
  import-time `.pth` payload — no side effect, packages still listed.
- [x] **FIFO-safe reads** (`solus/safe_read.py`): METADATA, `pyvenv.cfg`, gitfile/`commondir`
  targets, git-metadata streams and profile files open with `O_NONBLOCK` and must be
  regular files, so a planted named pipe cannot hang the server.
- [x] **H2 / §9.3 — processes are tamper-checked.** `process_start` takes the
  git-metadata digest at start and compares it at exit, stop, timeout and shutdown;
  `process_status` entries and the stop result carry `git_metadata_changed`. Real macOS
  test: a started process cannot write `.git/hooks` (sandbox denial) and reports no change.
- [x] **H3 / §9.4 — HOME is never the workspace.** Every executing action is refused when
  the workspace realpath equals or contains HOME or `~/.solus` (or lies inside
  `~/.solus`); `~/.solus` is also resolved when it is a symlink, and containment is judged
  by `(st_dev, st_ino)` ancestry as well as spelling (case-insensitive APFS). `wrap`
  refuses the same. The Linux helper takes HOME as an explicit `--home` argument, opens
  each `--rw` path ONCE (`O_PATH|O_NOFOLLOW`), refuses symlinks and any descriptor that
  holds HOME/`~/.solus`, and adds the Landlock rule from that same descriptor (no
  check-then-use window). Temp roots that contain HOME are not granted.
- [x] **H4 / §9.5 — caches are data only.** `HOME_CACHES` narrowed to `.cache`,
  `Library/Caches`, `.ros`, `.npm/_cacache`, `.pnpm-store`, `.cargo/registry/cache`,
  `.gradle/caches`, `.platformio/.cache`, `.arduino15/staging`, `.colcon`. `pinned_which`,
  the command planner's resolver and the executor's final resolution refuse a program
  whose realpath (inode-compared) lies in the writable set outside the workspace (temp,
  user cache dir, caches) — e.g. a venv interpreter linked into `/tmp`.
- [x] **§9.13 — shutdown.** The signal handler ignores further SIGTERM/SIGINT, stops every
  started process with a 1.0 s SIGTERM grace then SIGKILL, and exits; previously a
  SIGTERM with stdin still open never reached the cleanup (the stdio transport waited on
  stdin). Real-server test: a TERM-ignoring process is dead < 2 s after the server's
  SIGTERM, with a second SIGTERM sent mid-cleanup.
- [x] **M2 / L3 — tree tracking.** Vanished pids are pruned on every snapshot; each pid's
  start token is recorded when first seen and must still match before it is signalled;
  Linux tokens carry `/proc/sys/kernel/random/boot_id`. Snapshots are at most every
  1.0 s on macOS (`ps` cost), 0.5 s on Linux.
- [x] **M3 / §9.11 — deny table.** Outside the workspace a denied name followed by a
  version and/or `[-.]` tokens is denied for every denied set (`zsh-5.9`, `php-cgi8.2`,
  `sudo-rs`, `sudo.ws`, `env-x`, `gtimeout`); workspace-relative programs match exact
  normalised names of argv[0] and of the resolved realpath only (`./env_setup.sh`,
  `./time_sync.py`, `./nu_test` run). Every interpreter in `INLINE_CODE` fails closed on
  leading options not in its known-safe list (`node --run`, `node -x`,
  `node --env-file`, `php -d/-z/-c`, `perl -d`, `lua -l data:…`). `classify_denial(argv)`
  is the stdlib-only entry point the cloud's parity test loads by path.
- [x] **L5 / §9.8 — one loader list** (`profiles.LOADER_NAMES`) for capture and spawn:
  adds `NODE_OPTIONS PERL5OPT RUBYOPT JAVA_TOOL_OPTIONS _JAVA_OPTIONS GCONV_PATH`;
  `PYTHONPATH` and `LD_LIBRARY_PATH` are kept.
- [x] **L6** — the companion never replays `code.profile_delete`. **L7** — the macOS
  limitations shown on the card add "a copied launchctl/osascript binary is not covered
  by the exec denial".
- [x] LOW — `Registry.stop()` sweeps first, so a process that exited on its own reports
  `exited`, not `stopped`; the server uses public refusal helpers; `default_runner` is
  split into functions under 50 lines.

Residual risks added for the reviewers:

- **The server re-plans at execute time and does not receive the approved fingerprint.**
  The cloud re-plans and compares before dispatch, but between the cloud's re-plan and
  the server's own planning there is a (sub-second) window in which the workspace could
  change what the same arguments resolve to. Not closed in this slice.
- **macOS copied binaries.** The `process-exec` denials are literal paths: a copy of
  `launchctl`/`osascript` placed in the workspace or temp escapes them (the AppleEvents
  and LaunchServices mach-lookup denials still apply, and temp copies no longer resolve
  as programs, but a workspace copy run by an allowed program is not prevented).
- `allowlist.yaml`'s `probe_environment` reason and `docs/api/code-environment.md` §4
  still describe the probe as running `pip list`; §9.1 supersedes them — both need a
  human/doc-owner edit (allowlist edits are human decisions).
- Linux real-Landlock behaviour of the new descriptor-based grants is covered by unit
  tests with injected openers here; the real-kernel test still only runs on Linux CI.

- [ ] Both human reviewers ratify the changed source tree before shipping.

### 2026-10-19 addendum (2) — review round on the fixes above (append-only)

- [x] Tree tracking: every stop/kill path takes a forced, un-rate-limited snapshot before
  SIGTERM and again before SIGKILL; an unknown start token is retried on later
  snapshots, and a token-less pid is signalled only while it is in the leader's parent
  chain in the fresh table; skipped pids are logged (pid only, no argv). Linux falls back
  to the raw start time when `boot_id` is unreadable.
- [x] Deny table: outside the workspace a known name followed by the end or ANY
  non-letter is denied (`perl5.36.0-x86_64-linux`, `bash+x`, `sh~`; this supersedes the
  version/token shape in addendum 1); workspace programs stay exact. node/bun
  `--inspect`, `--inspect-brk`, `--inspect-wait` are bare flags or a loopback port only
  (`0.0.0.0`, `[::]` and other hosts are refused). Loader values of short options inside
  clusters (`-rX`, `-vr X`) get the same remote-scheme check as the long forms.

### 2026-10-19 addendum (3) — Build auto-run scope and bash/sh workspace scripts (append-only)

Authority: DECISIONS.md ADR-031 amendment of 2026-10-19; `docs/api/code-command-execution.md` §10.
Both items change what the planner lets through, so both are re-review triggers.

- [x] **`program_scope` on every `code.plan` answer** (`"workspace"` | `"system"`, null when
  refused). `"workspace"` when the resolved program's realpath is inside the workspace
  (inode-ancestry containment, the same `_within` the deny rules use) or it sits in the
  selected workspace venv's `bin` dir (a venv interpreter links outside but runs project
  code); bare names (pinned system roots) and links that leave the workspace are `"system"`.
  The cloud auto-runs a no-risk `code.exec` only on `"system"`, so a wrong `"system"` would
  skip the approval card for project code. The field never relaxes the deny table: a
  workspace link to an outside `bash-5.2` is still matched fail-closed by its target's name.
  Re-review relevance: any change to program resolution, `_within`, or the venv rule.
- [x] **bash/sh run workspace scripts.** `command_deny.shell_script` allows exactly
  `[bash|sh, <script>, *args]`: argv[0]'s basename is exactly `bash` or `sh` (a bare name or
  an absolute path, never a workspace file, never a versioned/prefixed variant such as
  `bash-5.2`); `<script>` ends `.sh`/`.bash`, starts with none of `-`, `+`, `/`, `~`, and has
  no `..` segment; no option precedes it. The resolved program and its realpath must also be
  named `bash`/`sh` (or `dash`, Debian's `/bin/sh` target); a renamed shell is still denied.
  Every other shell form (`-c`, `-s`, `-x`, `--rcfile`, `--`, `+o`, …) and every other shell
  stays denied, and `classify_denial` (the cloud parity entry point) gives the same answer.
  The planner additionally resolves the script against `cwd` inside the workspace as a regular
  file ("script must be an existing .sh/.bash file inside the linked folder"). stdin is closed;
  the script runs under the same sandbox as any exec (real macOS test: a workspace script
  echoes and writes inside, and its write outside the workspace is denied). The script is
  project code with full shell power inside the sandbox — equivalent to an executable
  workspace script, which was already allowed behind the card. Re-review relevance: the
  shell-script shape, the accepted realpath names, and the cloud's `runs_shell` +
  `project_scripts` risks that keep it behind the card (`program_scope` is `"system"` for
  `/bin/bash`, so the card for these commands depends on those cloud risks).
- Residual: the script file is checked at plan time; it can change between approval and
  execution like any workspace program (same window as the re-plan residual above).

### 2026-10-19 addendum (4) — program_scope follows what runs; plan-to-spawn check (append-only)

- [x] `program_scope` is `"workspace"` (supersedes addendum 3 where they differ) when the
  resolved program's path is in the workspace before OR after following links (so any
  workspace venv `bin`, and a workspace link to a system binary); for a §10.2 shell script;
  for an interpreter given anything but `--version`/`-V`/`-VV`/`--help`/`-h`/`-v`; for a
  project runner (pytest, tox, nox, npm, npx, pnpm, yarn, bun, deno, cargo, go, make, gmake,
  ninja, cmake, colcon, catkin, catkin_make, gradle, gradlew, mvn, rake) by argv[0] or
  realpath name; for `ros2 run|launch`, `bundle exec`, `poetry|uv|pipenv|hatch|pio|platformio
  run`; and for a profile capture of a workspace setup file.
- [x] TOCTOU: the plan records the program's realpath; right before spawn the server
  re-resolves the program, and refuses ("the program changed after it was planned") when the
  realpath or the recomputed scope differs. The planned path (not the realpath) is still what
  runs, so venv interpreters keep their link semantics. Plans not built by `plan_action`
  carry no scope and are not compared.
- Re-review relevance: the runner tables, the info-flag set, and the spawn-time comparison.

### 2026-10-19 addendum (5) — broader runner denylist; profiles and venvs decide scope (append-only)

- [x] More project runners give `"workspace"`: always pdm, rye, pixi, hatch, rosrun,
  roslaunch, ctest, meson, scons, bazel, bazelisk, just, task, invoke, nox, pre-commit (plus
  the addendum-4 set); by subcommand pip/pip3 `install|download|wheel`, uv
  `sync|pip|run|build|tool`, poetry `install|build|run`, conda/mamba/micromamba
  `run|install|env`. A runner invoked only with `--version`/`-V`/`--help`/`-h` stays
  `"system"`. This remains a denylist (the auto-run model is "anything without a risk badge").
- [x] Any applied profile whose PATH, PYTHONPATH, LD_LIBRARY_PATH, DYLD_LIBRARY_PATH,
  AMENT_PREFIX_PATH, COLCON_PREFIX_PATH, CMAKE_PREFIX_PATH, ROS_PACKAGE_PATH, NODE_PATH,
  GEM_PATH, PERL5LIB, RUBYLIB or CLASSPATH has an entry in the workspace (inode containment;
  a not-yet-built entry is judged by its nearest existing ancestor; an empty or relative entry
  counts as the working directory) makes the command `"workspace"` — e.g. `ros2 topic list`
  under a workspace overlay. So does an explicit workspace venv `environment`
  (`create_environment` excepted: it creates one, it does not run it). The spawn-time
  recomputation uses the same plan fields.

### 2026-10-19 addendum (6) — interactive processes and `process_input` (append-only)

Governing text: ADR-031 amendment 2026-10-19 (interactive processes) and
docs/api/code-command-execution.md §11.1. Agent verification; the human sign-offs above are
unchanged and still required.

- [x] `process_start {interactive: true}` attaches a Solus-owned pseudo-terminal
  (`process_os.default_pty_spawn`): `os.openpty()`, slave as fds 0-2, `start_new_session`,
  24x120 window, slave closed in the parent, master non-blocking and non-inheritable; a failed
  spawn closes both ends (tested: no descriptor leak). It runs through the unchanged
  `sandbox.wrap` (sandbox-exec / Landlock helper). The child gets `TERM=dumb`. The PTY is not
  made the controlling terminal (no TIOCSCTTY): no line-discipline signals exist to send, and
  `/dev/tty` opens fail closed. Non-interactive processes keep stdin closed.
- [x] Landlock helper: `--env-fd` must now be > 2, so the helper can never consume and close a
  standard stream; a test proves fds 0-2 reach the final `execve` untouched.
- [x] REPLs and bare shells are refused in interactive mode (`command_deny.repl_reason`): an
  `INLINE_CODE` interpreter or shell (argv[0] and resolved names, matched like the deny table)
  with no non-option positional and no `-m <module>`; option values are consumed by the same
  per-interpreter option tables, `-` (stdin) and a bare `--` count as no script. The plan answer
  for `process_start` carries `interactive`, so the card and fingerprint reflect it.
- [x] Output: UTF-8 with replacement; 7- and 8-bit CSI, OSC/DCS/SOS/PM/APC strings (BEL or ST
  terminated; an unterminated string stops being discarded after 4096 chars), other ESC
  sequences, C0 controls except `\n`/`\t`, DEL and C1 controls are removed; `\r\n` → `\n`,
  lone `\r` ends a line. Lines keep the 2048-char suppression rule and the 256 KiB ring. The
  held partial line is exposed at most 512 chars; `prompt_tail` is ≤ 5 lines + pending,
  ≤ 1024 chars, tabs → spaces, no controls. Output is still untrusted data; redaction stays
  cloud-side (§11.2).
- [x] `awaiting_input` per §11.1 with an injectable clock; `prompt_seq` increments on each new
  detection. Interpretation: after input is sent, the answered line (and the terminal's echo
  of the input) never re-triggers detection; new output past the echo does.
- [x] `process_input` (gated, strict schema, `text` maxLength 1024): text must satisfy
  `str.isprintable()` (no C0/C1, no line/paragraph separators, no tab); a newline is written
  only for `enter`. Refused for unknown, not-running or non-interactive processes and for
  empty-without-Enter. The write holds a per-entry lock shared with the master close, so input
  can never land on a reused descriptor, and gives up after 2 s (`ok: false`, partial
  `sent_chars`). The companion never replays `code.process_input`.
- [x] Cleanup: the reader closes the master at EOF/EIO; stop, timeout, exit and shutdown join
  the reader and, if a descendant still holds the slave, stop it and close the master (tested
  with a held slave, and on real sandboxed processes for stop and stop-all).
- Residual: a program reading the terminal in raw mode receives exactly the printable text;
  the line discipline's canonical-mode limit (MAX_CANON, 1024 bytes on macOS) can truncate a
  long multi-byte line — the write then times out and reports `ok: false`.
- Re-review relevance: the escape stripper, the REPL table, the input validator and the
  master-fd lifecycle.

### 2026-10-19 addendum (7) — REPL guard hardening (append-only; addendum 6 stands as written)

- [x] The interactive-mode REPL check moved to `solus/repl_guard.py` and now fails closed:
  an interpreter must reach its script through options its table knows; any unknown option
  refuses. REPL-forcing flags are refused anywhere among leading options, including inside
  short clusters: python `-i`, node/bun `-i`/`--interactive`, perl `-d`, lua `-i`, php `-a`.
  Shells must start with their script (any leading `-`/`+` option refuses: `-i`, `-s`,
  `--rcfile`, `--init-file`, `-o`, `+o`, …). `-` (stdin) and a bare `--` are no script.
- [x] `-m <module>` counts only for python-family interpreters (python, pypy), and not for
  the REPL/debugger modules code, pdb, idlelib, asyncio, IPython, ipdb, pudb, ptpython,
  bpython (top-level package matched). perl -m/-M, ruby -r and node -r load a library and
  then read code from the terminal, so without a script they are refused. REPL/debugger
  subcommands are refused: node `inspect`/`debug`, bun `repl`, deno `repl`/`eval`; bare deno
  is refused.
- [x] REPL, debugger and database-shell programs are refused in interactive mode whatever
  their arguments: ipython, ptpython, bpython, irb, pry, rails, sqlite3, psql, mysql, mongo,
  mongosh, redis-cli, gdb, lldb, pdb, R, julia, ghci, erl, iex, node-inspect, tclsh, wish
  (casefolded basename or normalised name, so versioned names like `tclsh8.6` match).
  Non-interactive processes and `code.exec` are unaffected (stdin closed).
- Residual: this is a denylist of known REPL programs. An unknown program that reads and
  runs code from its terminal is not detected; every interactive start remains behind the
  approval card.

### 2026-10-19 addendum (8) — REPL guard: workspace scripts, stdin paths, more programs (append-only)

- [x] In interactive mode the script an interpreter or shell runs, and `deno run`'s module,
  must be an existing regular file inside the workspace, resolved relative to the planned cwd
  with the same check as §10.2 shell scripts (`command_plan._script_file`). Paths outside the
  workspace, directories, missing files and `..` escapes are refused. With no script check
  supplied, the guard refuses everything (fail closed).
- [x] For every interactive program, an argument (or an option's `=value`) that is `-`, or
  whose normalised absolute path is under `/dev/` or `/proc/<pid|self>/fd`, is refused, so
  code is never read from stdin or the terminal through a path (e.g. `make -f /dev/stdin`,
  `deno run /dev/tty`). Consequence: an interactive program cannot be given a serial device
  path such as `/dev/cu.usbmodem*` as an argument; such programs run non-interactively.
- [x] python `-m` additionally refuses cProfile, profile, trace, runpy, timeit, xonsh,
  sqlite3, jupyter, jupyter_console, ptipython, bpdb, web_pdb, rpdb, remote_pdb and ipykernel
  (they run or forward other code, or open a prompt).
- [x] Also refused as interactive programs, whatever their arguments: less, more, most,
  man, vi, vim, nvim, view, ex, ed, emacs, ftp, telnet, ssh, nc, ncat, socat, screen, tmux,
  script, expect (pagers and editors have shell escapes; the rest are remote or terminal
  shells).

### 2026-10-19 addendum (9) — REPL guard: fail-closed structure instead of denylists (append-only)

Supersedes, for interactive mode only, the corresponding points of addenda (7) and (8); those
entries stand as written for the record.

- [x] python `-m` is allowed only when the module's top-level package is a workspace package
  (a directory with `__init__.py`) or a workspace `.py` file, looked up relative to the
  planned cwd and to the workspace root with the §10.2 regular-file-inside-workspace check
  (`command_plan._module_file`; the top-level name must be an identifier, so no path tricks).
  No stdlib or site-packages module can run interactively (`-m http.server`, `-m json.tool`,
  `-m serial.tools.miniterm` are refused). The REPL/debugger module list remains an extra
  refusal on top.
- [x] deno runs interactively only as `deno [known global options] run [known run options]
  <workspace file> [args]`. Run options come from an explicit table: permission flags (bare or
  `=list`), `-A`, `-q`, `--no-check`, `--check`, `--reload`/`-r`, `--watch`, `--unstable`,
  `--no-prompt`, `--cached-only`, `--no-remote`, `--no-npm`, `--env-file=…`, and the value
  options `--config`/`-c`, `--import-map`, `--lock`, `--location`, `--seed`, `--cert`. Every
  other subcommand (task, test, eval, repl, …) and every unknown option (incl. `--inspect*`)
  is refused.
- [x] Path-like arguments: for every interactive program, an argument or `=value` that is
  `-` or a `file:` URL (any case) is refused outright. One containing `/` is joined to the
  planned cwd; it is refused when either its normalised spelling or its realpath is under
  `/dev` or `/proc/<pid|self>/fd`. A workspace symlink to `/dev/stdin` or `/dev/null` is
  therefore refused. Serial ports are allowed back as plain arguments: `/dev/cu.*`, `/dev/tty.*`
  (macOS), `/dev/ttyUSB<n>`, `/dev/ttyACM<n>` (Linux). `/dev/tty` and `/dev/ttys*` stay
  refused. Example now allowed: `python -m mytool.miniterm /dev/cu.usbmodem1` with a workspace
  `mytool` package.
- Residual: a bare argument without `/` is not resolved as a path (a program could open a
  workspace symlink named in it itself); the script/module checks and the card still apply.

### 2026-10-19 addendum (10) — attached option values, `-m` resolution; recorded residuals (append-only)

- [x] The path check also inspects a short option's attached value: for an argument `-<letter>…`
  the remainder after the first letter gets the same rules (`-f-`, `-f/dev/stdin`, `-f./in`
  where `in` links to a device are refused; `-fMakefile` is fine).
- [x] python `-m` in interactive mode is refused when any preceding short flag (in any
  cluster before the `m`) is `I`, `P` or `E`, since isolation, safe-path and ignored
  environment change where the module is found. A `-W`/`-X` value is no longer scanned as
  flags (`-Wignore` is accepted).
- [x] The module's top-level package is looked up ONLY in the planned cwd (python's
  `sys.path[0]` for `-m`), not in the workspace root as well.
- [x] `-m` is refused when the applied profile sets PYTHONSAFEPATH (any value) or a PYTHONPATH
  entry outside the workspace (absolute entries judged by inode containment; empty or relative
  entries mean the cwd, which is inside). Scripts are not affected by this rule.
- [x] `_pyrepl`, `pyrepl` and `pydoc` were added to the refused modules.

**Residuals (accepted, recorded for the reviewers):**

1. Bare-name arguments a program opens itself are not resolved. Only path-like arguments
   (containing `/`), `=value`s and attached short-option values are checked, so a program
   given `in` that opens a workspace symlink `in → /dev/stdin` itself is not detected.
2. REPL_PROGRAMS and REPL_MODULES are denylists. An unknown program, or a workspace
   script/module, that reads and runs code from its terminal is not detected by the guard.
   The structural rules (workspace script/module required, known options only, no
   stdin/device paths) narrow this but cannot close it.
3. The primary control is the approval card. Every interactive `process_start` and every
   non-Enter `process_input` is human-approved, showing the exact argv or input text. The
   REPL guard is defense in depth, not the boundary. The OS sandbox applies to anything that
   runs, whatever is typed.

## 2026-11-18 — SOLUSDEV-326 Arduino device access: token-gated upload, Nano profiles, `arduino_read_chip`, sealed avrdude, serial nodes and device ioctls denied to sandboxed commands, a command that names a device planned `program_scope: "device"`; three fixed-argv ROS 2 reads under one middleware environment rule; `--version`/`--help` run isolated and `program_scope: "user"`; every Git run reads a validated private copy of the configuration, and the confirmed commit is built with plumbing, read back from objects hashed here and confined to the linked folder; a command that names a path outside the linked folder planned `program_scope: "outside"`; a user program's version read from files, and `--version` run for it only on `check_versions` (agent verification)

**DRAFT — agent verification, awaiting human sign-off.**

Authority:

- the user's ratification in the SOLUSDEV-326 spec ("opening the execution path of
  `code.arduino_upload` behind an API-issued ownership token, and one new `code` fork entry,
  `code.arduino_read_chip` (gated)");
- the P5 approval checkpoint of 2026-11-17;
- the user's decision of 2026-11-17 on the Linux serial residual ("Also deny device ioctls");
- the user's decision of 2026-11-18, recorded as the DECISIONS.md ADR-031 amendment of
  2026-11-18: a Build auto-run `code.exec` must be a read-only command from the list in
  `docs/api/code-command-execution.md` §10.1;
- the user's in-chat ratification of 2026-11-18 of three `code` fork entries,
  `ros2_node_info`, `ros2_param_get` and `ros2_topic_echo` (allowlist commit `eb372bde`), and
  the re-ratification the same day of the echo argv with `--no-daemon` (allowlist commit
  `62116632`);
- the user's decisions of 2026-11-18 recorded in `docs/api/code-command-execution.md` §10.1
  and §12: `--version` and `--help` run only isolated, and without a card only for a program
  outside the user's home that the user cannot write; ROS 2 verbs that join DDS stay off
  auto-run; `ros2 bag info` stays dropped; the domain and middleware of a ROS 2 read come
  from the project's settings, never the model;
- the user's rule of 2026-11-18 recorded in `docs/api/code-command-execution.md` §9.1 (T27):
  SOL reads files instead of running a toolchain the user controls, so such a conda's
  environment names are read from disk. Its "version not checked" for such a `uv` or
  python is superseded by decision 3B, below;
- the user's decisions of 2026-11-19, recorded as the DECISIONS.md ADR-031 amendment of
  2026-11-19 (a Build auto-run `code.exec` keeps every path it names inside the linked
  folder) and in `docs/api/hardware.md` ("Open gap: Build auto-run and serial ports").
  The fork's half of the first is built in this tree (T33: `program_scope: "outside"`);
  the second is not built. Residuals 2 and 10 say what is left;
- the user's decision 3B of 2026-11-19, recorded in `docs/api/code-command-execution.md`
  §9.1 and `docs/api/code-environment.md` §2.1 and §4 (T34a): the probe reads the version
  of a python or `uv` the user controls from files, and runs `--version` for one only on
  the person's own "Check versions" request, never for SOL;
- `docs/api/code-arduino-development.md`, `docs/api/code-git-development.md` ("After
  validation", "Commit"), `docs/api/code-environment.md` §2.1 and §4, and
  `docs/api/code-command-execution.md` §2.2, §3, §4, §5.2, §9.1, §10.1, §10.4 and §12, as
  amended by this slice. T35 and T36 are not user decisions: T35 is the fix of the
  security review of T31, and T36 closes two ways a commit card's hunks could be of bytes
  the commit does not record (a working file read for a staged blob; another pack's bytes
  under a staged blob's id).

Append-only: the 2026-09-12 Arduino entry and the 2026-10-18 entry stand as written; the lines
of theirs that this tree supersedes are listed below. These results are not human
ratification. Both PROVENANCE sign-offs are void until re-signed against this tree.

Tree under review: this directory after the 77 commits `b86d8e43`..`8b33c8b6` (everything
since `2007aae9`). Evidence names a test in `tests/`. Run together on 2026-11-20 on Linux
aarch64, kernel Landlock ABI 8, with the pinned runtime and ROS 2 Jazzy installed: the
Arduino files (`test_arduino_*.py`), `test_code_landlock.py`, `test_code_sandbox_devices.py`,
`test_code_arduino_registration.py`, `test_code_allowlist_shape.py`, `test_code_provenance.py`,
`test_code_device_scope.py`, `test_code_outside_scope.py`, `test_code_info_isolation.py`,
`test_code_command_plan.py`, `test_code_command_deny.py`, `test_code_probe.py`,
`test_code_server.py`, `test_ros2_env.py`, `test_ros2_reads.py`,
`test_ros2_reads_inspect.py`, `test_ros2_reads_real.py`, `test_code_git_execution.py`,
`test_code_git_operations.py` and `test_code_git_window.py`: 1383 passed, 1 skipped (a
case-sensitivity case unrelated to this slice). The four tests cited from
`test_code_sandbox.py` and `test_code_server_commands.py` were run by name and passed.
Evidence under `packages/api/tests/` is outside this tree and was run the same day: its four
command files (`test_command_readonly.py`, `test_command_policy.py`,
`test_command_auto_run.py`, `test_command_previews.py`), 995 passed; `test_ros_live.py`,
`test_project_settings.py`, `test_project_settings_migration.py` and
`test_board_token_boundary.py`, 148 passed; `test_probe_check_versions.py`,
`test_code_environment_check_versions.py` and `test_code_environment_adapter.py`,
55 passed. `[x]` means a named test passed in those runs or
the line was read in the source; `[ ]` means a human, a live step or a code change is still
owed.

New or changed surface:

- `arduino_upload` executes (gated, streams).
- `arduino_read_chip` is new (gated, streams; allowlist `timeout_seconds: 330`). The roster is
  29 tools: 16 gated and 13 ungated reads (`test_code_allowlist_shape.py`).
- `ros2_node_info`, `ros2_param_get` and `ros2_topic_echo` are new (ungated, allowlist
  `timeout_seconds: 30`). All five `ros2_*` reads now take `domain_id` and
  `rmw_implementation` and run under one middleware environment rule, which changes what
  `ros2_nodes` and `ros2_topics` run with as well. All five pass `--no-daemon` and run from
  an empty directory under `~/.solus/code-info`, not the temp directory.
- `arduino_compile`, `arduino_upload` and `arduino_read_chip` accept three exact board profiles.
- No sandboxed command (`exec`, `run`, `test`, `process_start`, `profile_capture`) is granted a
  serial device node; on Landlock ABI ≥ 5 none can issue an ioctl on a device it opens. This
  is not a boundary against a command that uses user-session IPC (residual 2).
- `plan` answers five `program_scope` values, checked in this order: `"device"`,
  `"workspace"`, `"outside"`, `"user"`, `"system"`. `"device"`: an argument of the command
  or a value of its applied profile leads to a device, a FIFO, a socket, or anything under
  `/dev` or `/proc` but the five harmless nodes. `"outside"` (T33): an argument after the
  program names something that exists and resolves outside the linked folder, symlinks
  followed. `"user"`: the program is under the user's home, or the user can write or owns
  it or its directory. The pre-spawn re-check compares all five. The fork
  decides no auto-run: the scope is an answer to the caller, and the Solus API skips a card
  only on `"system"`.
- `[program, "--version"]` and `[program, "--help"]` run isolated, for `exec` and
  `process_start`, approved on a card or not: from a fresh empty directory under
  `~/.solus/code-info` with the version-selector variables removed. The plan says so
  (`isolated: true`).
- `probe_environment` (ungated, not sandboxed) runs its captures from the same private
  directory. Without its new input it never starts a program the user controls: it reads
  such a conda's environment names from disk and, since T34a, such a python's or `uv`'s
  version from files, each answer naming its `version_source`. Its arguments are now
  strict, and the new optional `check_versions: true` runs `[program, "--version"]`,
  isolated, for the user-controlled interpreters and `uv` that no file answered. The fork
  cannot tell who set it; the Solus API sends it only from the person's own request.
- `run0` is refused before any card (`ELEVATION`, both deny tables).
- Every Git run of the fork (the five `git_*` tools, the chip read's commit reads, the
  upload's "Commit" row) reads a validated private copy of `.git/config` and
  `.git/info/exclude` under `~/.solus/code-info`, with fixed options and environment that
  outrank any configuration, and attributes from the null tree of the repository's object
  format. The confirmed commit is no longer `git commit`: it is built with `write-tree`,
  `commit-tree` and `update-ref`, and its object is read back, from objects this server
  hashes against their ids, before the branch moves (T35). On Linux those three runs
  execute under the Landlock helper with only the linked folder writable. Since T36 the
  staged diff (the commit card's, and `git_diff` with `scope: "staged"`) runs from a
  fresh, empty private work tree, and the readback also compares the card's full patch,
  hunks included, with Git's diff of the two verified trees, read from a private object
  store that holds only the objects hashed in that call. No `git_*` input or result
  shape changed.
- The upload card's "Commit" row and the chip read take HEAD's sketch from commit, tree
  and blob objects hashed against their ids, and the row says `(clean)` by content, never
  from `git status` (T35).
- `arduino_read_chip` calls its working copy `working copy (uncommitted)` only when HEAD was
  read and differs from it; when the repository was not read the label is
  `working copy (Git not read: <code>)`.
- The macOS approval card's limitations gain the user-session IPC row.

### Upload execution (`solus/arduino_upload.py`)

- [x] No token: refused with `ownership_token_required` before any device inspection.
      Evidence: `test_arduino_upload.py::test_execution_without_a_token_refuses_before_device_inspection`.
- [x] Token grammar: exactly 32 lowercase hex, strict transport (`UploadArgs`, and the same
      pattern on the registered tool in `server.py`). The token is in no preview row and no
      fingerprint input (`test_token_is_in_no_row_and_no_fingerprint_input`); the module logs
      nothing and its errors are fixed code names, so it is in no result, log or error text
      (source read).
- [x] Registration happens only through a dry run whose complete plan was computed (a refused
      plan registers nothing: `test_refused_plan_registers_no_token`). The token is bound to that
      preview's fingerprint, `device_ref` and `build_id`, and lives 60 s. The table holds ONE live
      token per device: a newer registration for a `device_ref` replaces its older one, which is
      then `ownership_token_invalid`. At most 8 devices hold a live token, counted after expired
      entries are purged; a ninth device is `resource_limit`, and a device already in the table
      can always register again. A token that is still live is never registered twice
      (`ownership_token_reused`). Evidence: `test_second_registration_for_a_device_evicts_its_first`,
      `test_eight_devices_fill_the_table_and_a_ninth_is_refused`,
      `test_expired_registrations_free_their_places`, `test_live_token_is_never_registered_twice`.
- [x] Execution validates its arguments, refuses a missing token, then consumes the token
      (single use, gone whatever follows) and refuses an unknown, expired, used or replaced one.
      Only then does it take the operation lock that compile and prepare take, so a busy refusal
      still spends the token and no second upload, compile, install or chip read overlaps. Under
      the lock it recomputes the complete plan and refuses `stale_state` unless its binding is the
      registered one. One attempt only; a started failure reports `unknown`. Internal deadline
      120 s (unchanged), allowlist timeout 150 s (unchanged). Evidence:
      `test_registered_token_executes_once_with_the_recomputed_inode`,
      `test_execution_takes_the_operation_lock_and_a_busy_refusal_spends_the_token`,
      `test_unknown_token_never_executes`, `test_expired_token_never_executes`,
      `test_token_runs_only_the_plan_it_was_registered_with`,
      `test_internal_started_timeout_is_unknown_and_not_retried`.
- [x] The dry run no longer refuses a busy port. Every launch goes through `held_device`:
      re-stat the node, hold it `O_PATH|O_NOFOLLOW`, compare the held inode, re-resolve the USB
      device, then `_refuse_busy`, immediately before the sandboxed `arduino-cli upload --verify`.
      Evidence: `test_preview_ignores_a_held_port_and_the_launch_still_refuses_it`,
      `test_internal_port_inode_replaced_after_preview_never_launches`,
      `test_busy_process_is_refused_without_opening_device`.
- [x] The issuer cannot be authenticated (no shared secret). What is proven: the fork computed
      a fresh plan itself moments before, the caller presented the same token, and it was used
      once. The Solus API mints the token only inside its approved stored-args replay, after
      pausing its own serial owner's hold on that device
      (`packages/api/src/solus_api/agent/tools/board_flash.py`). The token is never model-facing:
      neither the offered nor the stored schema of `code.arduino_upload` or
      `code.arduino_read_chip` admits one, a proposal carrying one is refused with the fork
      uncalled, and no preview registers one (`packages/api/tests/test_board_token_boundary.py`).
- [x] Preview rows: "Prior firmware" and "Upload availability" removed; "Commit",
      "Application size" and "Serial ownership" added. "Commit" reads 12 hex digits of HEAD and
      `(clean)` or `+ uncommitted changes in <sketch>`, or `not read (<reason>)`; the full commit
      id is in the fingerprint input. "Application size" is the length of the image the
      digest-verified HEX places from address 0, never the size of its text. One parser
      (`hex_image`) sizes the card and builds the chip compare's image, so a HEX the compare
      would refuse (an overlap, data after the end record, a start-address record, anything
      past the board's application limit) refuses the card too (`integrity_mismatch`). Evidence:
      `test_preview_is_write_free_and_names_size_and_serial_ownership`,
      `test_commit_row_names_head_and_whether_the_sketch_matches_it`,
      `test_commit_row_reports_an_unreadable_repository_without_guessing`,
      `test_commit_row_reports_a_config_that_is_not_utf8_as_unreadable`,
      `test_application_size_is_the_image_the_chip_compare_reads`,
      `test_application_size_refuses_a_hex_it_cannot_count`.
- [x] The "Commit" row is decided by content (T35: `cb03424f`, `f4a0674d`). It says
      `(clean)` only when the Git blob ids of the snapshot being flashed (SHA-1, or
      SHA-256 in a SHA-256 repository) equal HEAD's hash-verified sketch listing
      (`arduino_head.sketch_entries`, `holds_snapshot`; the chip read's comparison). Any
      other file set or content, and a listing entry the snapshot rules refuse, is
      `+ uncommitted changes in <sketch>`. `git status` is not asked: it trusts
      `.git/index`, where a skip-worktree or assume-unchanged flag or rewritten stat data
      makes an edited sketch look clean, and a sandboxed command can write that file on
      Linux. A listing that is refused is `not read (<code>)`; a sketch subtree swapped in
      the object store is `not read (integrity_mismatch)`. Evidence:
      `test_commit_row_is_decided_by_content_whatever_the_index_says` (3 cases),
      `test_commit_row_compares_sha256_blob_ids_in_a_sha256_repository`,
      `test_commit_row_says_not_read_when_the_listing_is_refused`,
      `test_arduino_head.py::test_listing_holds_the_snapshot_only_when_every_blob_id_is_equal`,
      `test_listing_with_an_entry_the_snapshot_rules_refuse_is_never_equal`,
      `test_code_git_window.py::test_sketch_subtree_swapped_in_the_object_store_is_never_a_clean_commit_row`.
- [x] The port reaches the child only as
      `--dev-bind /proc/self/fd/<O_PATH fd> /dev/solus-upload`, and the compile sandbox is never
      given a device descriptor. Proven under
      real Bubblewrap with `/dev/null` as the held node, no board. Evidence:
      `test_complete_upload_command_is_offline_verified_and_only_one_device`,
      `test_device_descriptor_is_not_granted_to_compile`,
      `test_arduino_process.py::test_real_bubblewrap_binds_the_held_device_as_a_writable_character_device`.

### Board profiles (`solus/arduino_compile.py`, `solus/arduino_upload.py`, `solus/server.py`)

- [x] Strict inputs admit exactly `arduino:avr:uno`, `arduino:avr:nano:cpu=atmega328` and
      `arduino:avr:nano:cpu=atmega328old` (`arduino_compile.Fqbn`; `_profile` refuses anything
      else again before it reaches an argv or a build id). Evidence:
      `test_exactly_three_board_profiles_are_accepted`,
      `test_other_boards_coercions_and_extra_fields_refuse`.
- [x] One board table (`arduino_compile.BOARDS`), compared by test with the pinned core's
      `boards.txt`: MCU `atmega328p` for all three; bootloader speeds Uno 115200, Nano
      `atmega328` 115200 then 57600, Nano `atmega328old` 57600 then 115200 (the first is the
      profile's own `upload.speed`; the second is the one further speed a chip read may try);
      application limit 32,256 / 30,720 / 30,720 bytes. No archive, digest or core change.
      Evidence: `test_board_table_matches_the_pinned_core`,
      `test_board_table_covers_exactly_the_accepted_profiles`.
- [x] `arduino:avr:uno` build ids, manifests and argv are byte-identical to the previous tree,
      and each profile publishes its own build. Evidence:
      `test_uno_build_id_and_manifest_are_unchanged_and_profiles_differ`,
      `test_compile_argv_carries_only_the_selected_profile`,
      `test_build_for_one_profile_never_uploads_as_another`,
      `test_manifest_naming_another_profile_refuses`.
- [x] The three accepted USB identities are unchanged (`2341:0043`, `2a03:0043`,
      `1a86:7523`); each now carries the profiles it can be. The Uno's own two identities admit
      only `arduino:avr:uno` and refuse a Nano profile (`profile_unsupported`); the CH340 bridge
      admits all three and is still not evidence of a board model, and the card says so. Evidence:
      `test_known_uno_usb_identity_refuses_a_nano_profile`,
      `test_uno_profile_on_its_own_usb_identity_is_the_only_compatible_claim`,
      `test_usb_bridge_never_claims_a_board_for_any_profile`,
      `test_arduino_chip.py::test_known_uno_usb_identity_refuses_a_nano_chip_read`.

### `arduino_read_chip` (`solus/arduino_chip.py`)

- [x] The argv is pinned by test: the sealed avrdude at `/usr/libexec/solus/avrdude`, then
      `-C <job>/data/packages/arduino/tools/avrdude/8.0.0-arduino1/etc/avrdude.conf`,
      `-p atmega328p -c arduino -P /dev/solus-upload -b <speed> -D -q`,
      `-U signature:r:<job>/output/signature.hex:h` and `-U flash:r:<job>/output/flash.bin:r`,
      in that order. No `-e`, no write or verify operation, no fuse or lock
      memory, no `-F`, no terminal mode; a speed outside the profile's table refuses. Evidence:
      `test_avrdude_argv_reads_two_memories_and_can_write_nothing`; under real Bubblewrap against
      a scripted bootloader on a pseudo-terminal, no write command is sent
      (`test_arduino_chip_sandbox.py::test_real_bubblewrap_avrdude_reads_a_scripted_bootloader_and_sends_no_write`).
- [x] Device resolution, USB profile check, node hold and busy refusal are the upload's own
      code (`resolve_device`, `refuse_incompatible_profile`, `held_device`), and the Bubblewrap
      posture is the upload's: `--unshare-all` (no network), `--cap-drop ALL`, and a private
      `/dev` (Bubblewrap's own minimal nodes) into which the held node is the only host device
      bound. The node is held and re-checked before EVERY avrdude launch, so a port opened, or a
      node or board replaced, during a silent first speed refuses the second with `device_busy`
      or `stale_state` and stores nothing. Evidence: `test_busy_port_refuses_before_avrdude_runs`,
      `test_port_taken_between_the_two_speeds_refuses_the_second_launch`,
      `test_board_swapped_between_the_two_speeds_refuses_the_second_launch`,
      `test_node_replaced_after_planning_is_stale`, `test_device_gone_after_planning_is_stale`.
- [x] At most two bootloader speeds for a Nano profile, one for the Uno. The second is tried
      only when avrdude exited non-zero having written no output, that is, no bootloader answered.
      The result names the profile whose own speed answered (`answered_fqbn`). Evidence:
      `test_nano_silent_at_its_first_speed_is_tried_once_at_the_other`,
      `test_uno_tries_only_its_one_speed`, `test_only_a_bootloader_that_never_answered_is_tried_again`.
- [x] Comparison candidates, at most seven, as the ratified allowlist reason lists them: the
      working copy, only when it differs from HEAD and no other listed commit has its
      content; HEAD; and up to five earlier commits that changed the sketch, the first five
      commits other than HEAD that `git log --max-count=6 -- <sketch>` names (T29,
      `16326a67`). When HEAD did not change the sketch, the newest of the five has HEAD's
      content and is listed once, as HEAD; a sixth earlier commit is never reached (before
      T29 it was). Commits with identical sketch content are compared once. Commits are read through `git_execution.Repository` (the
      hash-verified listing and blobs of the item after the next)
      under `read_sketch`'s rules and bounds: mode `100644` blobs only, the same name and suffix
      rules, the same entry and byte limits. A commit those rules refuse is listed "Not
      comparable" with its reason and never built; the others are still compared. A workspace
      with no repository the fork reads compares the working copy alone, under the label of
      the next item. The log carries `--no-show-signature` on its command line. Evidence:
      `test_at_most_head_and_five_earlier_commits_are_compared`,
      `test_head_that_did_not_touch_the_sketch_still_reaches_only_five_earlier_commits`,
      `test_working_copy_with_a_listed_commits_content_is_not_listed_again`,
      `test_dirty_working_copy_that_matches_is_named_working_copy`,
      `test_workspace_without_a_repository_compares_the_working_copy_alone`,
      `test_commit_the_snapshot_rules_refuse_is_listed_not_comparable`,
      `test_commit_snapshot_is_the_working_copy_snapshot_of_the_same_files`,
      `test_code_git_window.py::test_chip_read_log_names_no_signature_display_on_its_command_line`.
- [x] The working copy is called uncommitted only when HEAD was read and differs from it
      (T30: `573fafd0`, `1cc4013e`). When HEAD's own snapshot is refused (a file over the
      Git runtime's 256 KiB bound, or a snapshot rule), HEAD's hash-verified sketch listing
      is read again on its own and its path-to-blob-id map is compared with the Git blob
      ids of the working copy's files (SHA-1, or SHA-256 in a SHA-256 repository); no blob
      is read. Equal: those bytes are listed and compared as `HEAD <12 hex>` with HEAD's
      commit id, and no working copy is listed. Different: HEAD is "Not comparable" and
      the working copy is listed. The listing holds an entry the snapshot rules refuse:
      HEAD is "Not comparable", the blob entries are compared again without the mode and
      name rules, and the working copy is listed only when they differ. When they are
      equal (a mode the tree alone records, as with `core.fileMode` off) nothing stands
      for that content, so a chip running it is reported as an unknown build. The listing
      cannot be read: HEAD is "Not comparable" and no working copy is listed. With no
      `.git`, or a repository `git_execution.Repository` refuses, the working copy is
      listed as `working copy (Git not read: <code>)`: the refusal code, or
      `unsupported_repository` for an OS or decoding error, and no commit claim. Earlier
      commits are still compared beside a refused HEAD. Evidence, in
      `test_arduino_chip_head.py`:
      `test_clean_sketch_over_the_git_output_bound_is_compared_as_head`,
      `test_sha256_repository_compares_a_clean_large_sketch_as_head`,
      `test_large_sketch_that_differs_from_head_lists_the_working_copy`,
      `test_refused_listing_never_names_the_working_copy_as_uncommitted`,
      `test_head_the_snapshot_rules_refuse_differs_from_any_working_copy_they_accept`,
      `test_clean_sketch_whose_head_records_an_executable_lists_no_working_copy`,
      `test_repository_this_server_refuses_makes_no_commit_claim`,
      `test_earlier_commit_is_still_compared_beside_a_large_clean_head`.
- [x] Every Git object a chip read or the "Commit" row uses is hash-verified (T35:
      `f4a0674d`, `8ec95464`). Git reads an object without hashing it, and on Linux a
      sandboxed command can write `.git/objects`. So the commit, each tree on the sketch
      path and under it, and each blob is read with `cat-file <type> <id>`, and its body
      is hashed here (`<type> <length>\0<body>`, in the repository's object format)
      against its id before it is used (`Repository.verified_object`, `tree_items`);
      other bytes under an object's id are `integrity_mismatch`, and that commit is
      "Not comparable". The listing is built from the verified tree bodies in the form of
      `ls-tree -r -z` entries, never by `ls-tree` and never checked in a second run.
      Bounds: the Git runtime's 256 KiB per object read; a listing whose entries would
      print more than 256 KiB, or that reaches 512 directories, is `output_too_large`; a
      tree body that does not parse is `git_failed`. Evidence:
      `test_code_git_window.py::test_commit_listing_is_the_ls_tree_listing_of_an_intact_repository`,
      `test_blob_swapped_in_the_object_store_is_refused_by_the_chip_read`,
      `test_arduino_chip_traversal.py::test_sketch_tree_that_is_malformed_or_only_directories_is_refused_not_walked`
      (3 cases).
- [x] A commit whose Git tree names a path outside the sketch (`..`, `.`, an empty segment, a
      name with a slash or backslash, `.git`, a control character) is never built, and the job's
      write site refuses such a snapshot path before it writes anything. Evidence:
      `test_arduino_chip_traversal.py` (its four path tests).
- [x] Comparison builds are compiled offline through `compile_snapshot` in the existing
      compile sandbox, under the operation lock, before the device is touched; a published build
      is reused. Compiler JSON never streams: each build gets one status line. A failed build is
      reported and the others are compared. Evidence:
      `test_compiler_report_never_streams_and_each_build_gets_one_line`,
      `test_failed_comparison_build_is_reported_and_the_others_are_compared`,
      `test_arduino_compile.py::test_compile_snapshot_builds_a_commit_snapshot_and_reuses_its_published_build`.
- [x] Deadlines: 300 s for the whole call. Comparison builds stop 120 s before it, so the read
      itself still runs; a candidate not built by then is reported `not_built_in_time` and not
      compared. A cancelled call never reaches the device. Evidence:
      `test_builds_out_of_time_are_reported_and_the_chip_is_still_read`,
      `test_cancelled_read_never_reaches_the_device`.
- [x] The read counts only when avrdude exited zero and both outputs parse: a three-byte
      signature and a flash dump of at most 32 KiB (`read_unverified` otherwise). The dump, padded
      with `0xFF`, is compared with each build's application image laid out from address 0. A
      match names the commit or the working copy; otherwise the result is an unknown build.
      Nothing is guessed. Evidence: `test_head_match_names_the_commit`,
      `test_earlier_commit_matches_and_an_unknown_build_is_never_guessed`,
      `test_exit_zero_without_both_readable_outputs_is_not_a_read`,
      `test_flash_larger_than_the_chip_is_not_a_read`,
      `test_arduino_hex_image.py::test_hex_image_lays_records_out_from_address_zero`,
      `test_hex_image_refuses_what_it_cannot_place`.
- [x] Readback store: `.venv/arduino/readbacks/<uuid4>/` (mode 0700) holding `flash.bin` and
      `manifest.json`, both mode 0400, created `O_EXCL|O_NOFOLLOW` under held directories; the
      manifest records the device ref, USB id, identity basis, answered profile, signature,
      digest, size and time. At most 64 are kept, the oldest removed; anything in the store that
      is not a readback directory is left alone. Never uploaded, never mounted into a sandbox. A
      read whose readback cannot be kept still reports the chip, with `readback_id` null.
      Evidence: `test_readback_is_stored_read_only_with_its_manifest`,
      `test_sixty_fifth_readback_removes_the_oldest`,
      `test_readback_store_that_is_a_symlink_is_never_written_through`,
      `test_read_whose_readback_cannot_be_kept_still_reports_the_chip`.
- [x] Runtime layout (`solus/arduino_install.py::_verify_runtime_layout`): `readbacks` is the
      one optional top-level entry of `.venv/arduino`, accepted only as a real directory; any
      other extra entry is still `integrity_mismatch`. Evidence:
      `test_arduino_install.py::test_readbacks_is_the_one_optional_runtime_directory`.
- [x] The dry run is write-free, opens no device, takes no lock and makes no busy check.
      Execution takes the operation lock; its job directory is
      `builds/.chip-<uuid5 of the device ref>`, and a crashed read's leftover is cleared under
      the lock. Evidence:
      `test_dry_run_is_write_free_and_opens_no_device`, `test_chip_read_takes_the_operation_lock`,
      `test_crashed_read_leftover_does_not_block_the_next_read`.
- [x] The script-mode import under `bin/launch` names `arduino_chip`. Evidence:
      `test_code_server_commands.py::test_script_mode_server_reaches_the_chip_read`.
- [x] `arduino_read_chip` carries no ownership token: the ratified words give the token to the
      upload only. It is reached through the API wrapper's pause and refuses a busy port at every
      launch (residual 4).

### Sealed avrdude (`solus/arduino_manifest.py`, `solus/arduino_process.py`)

- [x] `AVRDUDE_SHA256` (93adc25e4553adc7ddabe226469a0a0b650583ccb27b581d24689b481b5c4aac),
      with `AVRDUDE_PATH` `arduino/tools/avrdude/8.0.0-arduino1/bin/avrdude`, equals the one
      `bin/avrdude` inside the pinned archive
      (031f212bdcb77e2ea13895f07ab4a0c254963f8f1bbd3b8797d3363a6a2e95e3) and the installed
      executable. Evidence: `test_arduino_toolchain.py::test_avrdude_pin_is_the_executable_inside_the_pinned_archive`,
      `test_avrdude_pin_is_the_installed_executable`,
      `test_avrdude_pin_names_the_executable_of_the_pinned_archive_version`. Its only dynamic
      dependencies are `libm.so.6`, `libpthread.so.0` and `libc.so.6`, with the loader
      `/lib/ld-linux-aarch64.so.1` (`readelf -d`, `readelf -l` on the installed binary,
      2026-11-18; no test).
- [x] `sealed_image(path, digest)` seals any pinned executable into a memfd (write, grow,
      shrink and seal seals) after hashing the bytes it read; `sealed_cli` is that with the CLI
      digest. The table holds at most 4 images. Evidence:
      `test_sealed_image_holds_the_pinned_bytes_and_refuses_a_wrong_digest`,
      `test_sealed_image_refuses_a_file_replaced_between_hash_and_read`,
      `test_sealed_image_refuses_a_fifth_image`.
- [x] The sealed avrdude is bound `--perms 0555 --ro-bind-data` only at
      `/usr/libexec/solus/avrdude`, outside every writable mount; `sandbox_argv` accepts at most
      one extra image and no other destination. `_sandbox_descriptors` still refuses any data
      descriptor that is not a sealed image. `avrdude -?` runs under real Bubblewrap with no
      device. Evidence: `test_sandbox_binds_a_sealed_image_only_at_the_fixed_destination`,
      `test_sandbox_descriptors_refuse_an_unsealed_data_descriptor`,
      `test_real_bubblewrap_runs_the_sealed_avrdude_with_no_device`.
- [x] `arduino-cli`'s own upload still reaches avrdude through the verified read-only packages
      mount, as before (source read; `_command` in `arduino_upload.py` passes no image).

### Git runs after validation (`solus/git_execution.py`, `solus/git_operations.py`)

T31, from the security review of T29/T30, T35, from the security review of T31, and T36
(the commit card's hunks). Evidence is in `test_code_git_window.py` unless a file is named; since T35 every test of
that file runs twice, in a SHA-1 and in a SHA-256 repository. On Linux a sandboxed command can write the linked folder's `.git` while a
tool call runs (the 2026-10-18 entry: the denial there is by detection), so nothing a run
reads after the repository was validated may come from `.git` as configuration, an
attribute or a hook. In the tests validation is a no-op or is raced, so what a test plants
is what was written after validation passed; every planted program is a marker that only
records its launch, and nothing is dialled.

- [x] Each `Repository` copies `.git/config` and `.git/info/exclude`, as they are at that
      moment, into a fresh mode 0700 directory made by `execute.private_directory` under
      `~/.solus/code-info`, beside links to `.git/objects`, `.git/refs`, `.git/logs` and
      `.git/packed-refs`. `validate` checks that copy and the approval fingerprint binds
      it. Every run has `GIT_DIR=<root>/.git` and `GIT_COMMON_DIR=<that directory>`, so no
      run reads `.git/config`, `.git/info/attributes` or `.git/hooks` again. The directory
      is removed with the `Repository`; when it cannot be made the repository refuses as
      `runtime_unavailable` (source read: `_private_copy`). Evidence:
      `test_git_reads_its_shared_files_from_a_private_copy_removed_with_the_repository`,
      `test_rewrite_written_after_validation_never_changes_the_host_a_push_dials`,
      `test_private_attributes_never_run_a_filter`.
- [x] Every run is given options ahead of its own arguments, which outrank the
      configuration (`git_execution.FIXED_OPTIONS`). As before: `core.hooksPath=/dev/null`,
      `core.fsmonitor=false`, no signing, no automatic gc or maintenance,
      `core.attributesFile=/dev/null`, `core.pager=cat`, `core.editor=false`. Since T31:
      `log.showSignature=false`, `diff.ignoreSubmodules=all`, `diff.autoRefreshIndex=false`
      and `hook.<event>.enabled=false` for each of the 28 githooks(5) events. The
      environment of every run carries `GIT_NO_LAZY_FETCH=1`, the fixed `GIT_SSH_COMMAND`,
      and `GIT_ALLOW_PROTOCOL`: `ssh` on a network run, `none` on every other. That
      variable replaces the two `protocol.allow` options. Since T35 (`d4bf6400`) it also
      carries `GIT_ATTR_SOURCE=<null id>`, so no working-tree `.gitattributes` is read.
      The id is as long as the repository's object format (40 zeros, or 64), read with
      `rev-parse --show-object-format` when the `Repository` is made. It replaces
      `-c attr.tree=<40 zeros>`, which a SHA-256 repository dropped without a word and
      then read the working tree's attributes; with an id of the wrong length a run that
      reads attributes fails instead (`git_failed`). Evidence:
      `test_attribute_source_is_the_null_id_of_the_repository_s_object_format`,
      `test_every_githooks_event_is_disabled_on_every_run`,
      `test_configured_hooks_never_run_in_a_commit`,
      `test_audited_program_key_never_runs_for_a_read_a_commit_or_a_push_plan` (8 cases:
      `core.fsmonitor`, `diff.external`, a `textconv` driver, `core.pager`,
      `core.askPass`, `credential.helper`, `core.hooksPath`, and scripts in `.git/hooks`),
      `test_signature_program_never_runs_for_a_read`,
      `test_missing_object_never_starts_a_promisor_fetch`,
      `test_local_protocol_permission_never_opens_another_transport`,
      `test_working_tree_attributes_written_after_validation_never_run_a_filter`.
- [x] No run inspects a nested repository's working tree. `diff.ignoreSubmodules` is only
      a default, which `submodule.<name>.ignore` in a `.gitmodules` (the working tree's,
      the index's or HEAD's) replaces. So every `status` and `diff`, the upload's "Commit"
      row included, also carries `--ignore-submodules=dirty` on its command line, and
      every diff `--submodule=short`, `--no-ext-diff` and `--no-textconv`. `dirty`, not
      `all`: a nested repository entry staged after the last plan still shows in the
      card's staged diff, and the readback, which reads the written tree itself, refuses
      an entry the card did not show, so that commit never becomes HEAD. Evidence:
      `test_nested_repository_entry_never_runs_that_repository_s_programs` (3 cases),
      `test_every_status_and_diff_run_ignores_nested_repositories_on_its_command_line`,
      `test_nested_repository_entry_staged_after_the_last_plan_is_never_a_verified_commit`.
- [x] A read writes nothing through `.git`: with `diff.autoRefreshIndex=false`, beside the
      `GIT_OPTIONAL_LOCKS=0` every run already had, an unstaged diff over a file whose
      stat data is stale does not rewrite `.git/index`, its own or the one of a
      repository `.git` was swapped for a link to. Evidence:
      `test_unstaged_diff_never_rewrites_the_index`,
      `test_unstaged_diff_never_rewrites_the_index_git_was_redirected_to_after_validation`.
- [x] A staged diff never shows a working file's bytes for a staged blob (T36:
      `a15d01d7`, `1128652a`). Run in the linked folder, Git reads the staged side of a
      file from the working file whenever the index entry's cached stat data matches it,
      and on Linux a sandboxed command can write both that file and `.git/index`: the
      hunks are then of bytes the commit does not record, under genuine `diff --git` and
      `index` lines. So the commit card's staged diff and `git_diff` with
      `scope: "staged"` run with their working directory and `GIT_WORK_TREE` set to a
      fresh, empty mode 0700 directory made by `execute.private_directory` under
      `~/.solus/code-info` and removed after the run (`Repository.run(detached=True)`);
      when it cannot be made the run refuses as `runtime_unavailable`. The unstaged diff
      and `status` still read the linked folder. The blobs a staged diff reads are still
      not hashed (residual 13). Evidence:
      `test_commit_card_shows_the_staged_blob_whatever_stat_data_the_index_caches`,
      `test_staged_diff_tool_shows_the_staged_blob_whatever_stat_data_the_index_caches`
      (no path, a file and a directory),
      `test_every_status_and_diff_run_ignores_nested_repositories_on_its_command_line`
      (of the runs of a staged diff, an unstaged diff and a commit, the detached ones
      are the three staged diffs and the readback's diff, and no other).
- [x] The confirmed commit is built with plumbing, never `git commit` (T35: `2d4c282f`):
      `write-tree`; `commit-tree -p <expected_head> -m <message> <tree>`; then
      `update-ref -m "commit: <subject>" <branch> <new> <expected_head>`, which moves the
      branch only while it still names `expected_head`. Plumbing reads no `MERGE_HEAD`,
      `CHERRY_PICK_HEAD`, `REVERT_HEAD` or sequencer state, so such a file written after
      the last check adds no parent and names no other author. Author and committer are
      the identity the validated configuration copy names (`git var GIT_COMMITTER_IDENT`,
      read before anything is written; source read). Before the branch moves the new
      commit object is read back: exactly four headers (the tree `write-tree` printed,
      one parent equal to `expected_head`, author and committer equal to that identity)
      and the message. A commit that fails this never becomes HEAD and the answer is
      `uncertain: true`. Evidence:
      `test_operation_state_written_before_the_commit_adds_no_parent_and_no_author`
      (3 cases), `test_commit_object_with_a_planted_parent_or_author_never_becomes_head`
      (3 cases), `test_branch_moved_after_the_readback_is_never_overwritten`,
      `test_configured_hooks_never_run_in_a_commit`.
- [x] The readback takes the changed set from objects it hashes, never from Git's diff
      of two commits (T35 review: `a958d212`). Git reads a tree or blob unhashed and finds a
      commit's tree through `objects/info/commit-graph`, and a sandboxed command can
      write both on Linux. The new commit, `expected_head` and both trees are read with
      `cat-file` and hashed against their ids (`integrity_mismatch` otherwise),
      descending only where the two sides differ, at most 512 tree reads. The changed
      set (each path with its old and new mode and blob id) must equal what the card
      showed: its Staged paths, and per file the `diff --git` line with the `index`,
      `old mode`, `new mode`, `new file mode` and `deleted file mode` lines of the
      `--full-index` patch. Every changed blob, on both sides, is hashed too, so a
      changed file over the 256 KiB output bound cannot be verified and is `uncertain`.
      Evidence:
      `test_parent_subtree_swapped_in_the_object_store_never_hides_a_staged_revert`,
      `test_index_restaged_before_write_tree_under_a_forged_commit_graph_never_becomes_head`,
      `test_staged_blob_swapped_in_the_object_store_is_never_a_verified_commit`,
      `test_changed_file_too_large_to_hash_is_never_a_verified_commit`,
      `test_commit_adding_deleting_and_changing_a_mode_under_quoted_names_is_verified`.
- [x] The readback compares the card's hunks too (T36: `1128652a`, `25db6345`). The
      `diff --git` and `index` lines are genuine even when the hunks under them are of
      other bytes. So, after the changed set, the card's full patch must equal byte for
      byte Git's diff of the two trees: the tree `expected_head` names and the tree
      `write-tree` printed, given as tree ids and never commit ids, so no commit-graph
      is consulted. That one diff runs from an empty private work tree like the staged
      diff, and its only object store is a second private directory
      (`GIT_OBJECT_DIRECTORY`, `Repository.run(hashed=True)`) holding, as loose objects
      this server wrote, the bodies `verified_object` returned in the call: both
      commits, both root trees, every subtree walked and every changed blob. It has no
      `info/alternates` and the closed environment names no alternate, so
      `.git/objects` is not read. Git picks among packs most recently used first, so in
      the shared store a diff can read other bytes under a blob's id than the lone read
      that was hashed. An object missing from the private store fails the run. A card
      whose patch differs, or a run that fails, is `uncertain: true` and the branch does
      not move. Evidence:
      `test_card_of_a_working_file_s_hunks_is_refused_by_the_readback_alone`,
      `test_staged_blob_listed_under_other_bytes_in_an_older_pack_is_never_a_verified_commit`,
      `test_hashed_run_reads_only_the_objects_hashed_here_and_leaves_no_directory`,
      `test_commit_of_an_edit_a_delete_a_quoted_path_and_a_binary_mode_change_is_verified`,
      `test_every_status_and_diff_run_ignores_nested_repositories_on_its_command_line`
      (the readback's diff names two tree ids, follows the last `cat-file`, precedes
      `update-ref`, and is the only hashed run).
- [x] The commit's three runs are the only runs that write through `.git`, and Git
      follows a symlink at `.git/logs/HEAD`, a branch reflog or inside the object store.
      Validation refuses such links, but one can be planted after the last check. On
      Linux those three runs execute under the Landlock helper (`landlock_exec.py`) with
      exactly two write grants, the linked folder and `/dev/null`; a planted link to a
      file outside the folder is not written through, nothing is committed and the answer
      is `uncertain: true`. No other run is confined. Evidence:
      `test_commit_never_writes_through_a_link_planted_in_git_after_the_last_check`,
      `test_the_commit_s_three_writing_runs_alone_are_confined_to_the_linked_folder`.
      macOS and a host with no sandbox are residual 13.

### Serial device nodes and device ioctls (`solus/sandbox.py`, `solus/landlock_exec.py`)

- [x] Linux: no `/dev/ttyUSB*` or `/dev/ttyACM*` node is in the Landlock writable set,
      whatever is plugged in (`LINUX_SERIAL_GLOBS` and its grant loop are gone). Evidence:
      `test_code_sandbox.py::test_linux_grants_no_serial_device_node_whatever_is_plugged_in`,
      `test_code_sandbox_devices.py::test_real_landlock_gives_no_write_handle_on_an_ungranted_character_device`.
- [x] Linux: `/dev/tty` is no longer granted either (`LINUX_DEVICES` is `/dev/null` and
      `/dev/zero`). Every sandboxed command is a session leader with no controlling terminal, so
      a port it opens read-only becomes one, and a write grant on `/dev/tty` would reopen that
      port for writing. Without a controlling terminal `/dev/tty` cannot be opened at all, so no
      command loses anything. Evidence: `test_linux_grants_no_serial_device_node_whatever_is_plugged_in`;
      inside real Landlock on a pseudo-terminal the reopen through `/dev/tty` is refused
      (`test_real_landlock_gives_no_write_handle_on_an_ungranted_character_device`).
- [x] Linux, Landlock ABI ≥ 5 (user decision 2026-11-17): the ruleset handles
      `LANDLOCK_ACCESS_FS_IOCTL_DEV` and no rule grants it, so every ioctl on a device node
      opened after restriction is refused before the driver sees it: `TCSETS`, `TCXONC`,
      `TIOCMSET`, `TIOCSBRK`, `TIOCEXCL`, `TIOCSTI`, `TIOCSCTTY`. A serial port opened read-only
      takes no terminal ioctl. Descriptors opened before restriction (the command's fds 0-2, the
      `process_start` pseudo-terminal) keep theirs. Proven inside real Landlock (ABI 8) on a
      pseudo-terminal, never a serial node. Evidence:
      `test_code_landlock.py::test_no_grant_carries_the_device_ioctl_right`,
      `test_code_sandbox_devices.py::test_real_landlock_refuses_every_ioctl_on_a_device_opened_after_restriction`,
      `test_real_landlock_keeps_the_ioctls_of_the_inherited_terminal`.
- [x] `limitations("landlock-abi<N>")` names what is left, one short card row per fact: on
      every ABI the user-session IPC gap, the read-only open (resets an auto-reset board, reads
      its bytes), the held open or `flock` lock-out, and the controlling-terminal hang-up; below
      ABI 5 also the ioctl row (inject bytes, stop output, lock others out). Evidence:
      `test_code_sandbox_devices.py::test_linux_limitations_name_the_serial_residual_per_abi`,
      `test_linux_limitations_name_the_user_session_ipc_escape_on_every_abi`.
- [x] `limitations("sandbox-exec")` names the same IPC gap on macOS, where the profile allows
      unix-socket connects: "user-session IPC (docker, tmux) not blocked: starts unsandboxed
      processes". Evidence: `test_code_sandbox.py::test_limitations_are_reported_per_kind`.
- [x] macOS: the `/dev/cu.*` and `/dev/tty.*` write allows are removed, and an explicit deny of
      `file-read*` and `file-write*` covers them. The `/dev/tty` literal stays allowed. Evidence:
      `test_code_sandbox.py::test_macos_profile_denies_serial_devices_for_read_and_write`.
      Not run on a Mac in this slice: PENDING(human, macOS).
- [x] `repl_guard.SERIAL_PORT` is unchanged; it only lets the argument through.

### Device scope of a command plan (`solus/command_plan.py`, `solus/execute.py`)

Evidence is in `test_code_device_scope.py` unless a file is named. A pseudo-terminal stands in
for every device and is only ever `stat`'ed; no serial node is touched.

- [x] `program_scope` answers `"device"`, before `"workspace"`, `"outside"`, `"user"`
      and `"system"`, when an argv value leads from the planned cwd to a device: a character or block device
      and, since T22, a FIFO, a socket, and `/dev` or `/proc` themselves or any name beneath
      them, existing or not. The candidates are
      every argument, the text after its first `=`, and each suffix from position 2 of a
      single-dash cluster (`-n5f/dev/x`). Each is judged twice: as `open(2)` walks it
      (`link/..` is the target's parent) and after `normpath`. Evidence:
      `test_a_plainly_named_device_is_device_scope`,
      `test_a_workspace_symlink_to_a_device_is_device_scope`,
      `test_every_spelling_of_a_device_is_device_scope` (8 spellings),
      `test_a_relative_path_that_escapes_to_a_device_is_device_scope`,
      `test_a_directory_link_then_dotdot_is_judged_as_the_kernel_walks_it`,
      `test_a_path_a_program_would_normalise_first_is_judged_that_way_too`,
      `test_device_is_checked_before_workspace_and_system`,
      `test_code_info_isolation.py::test_a_fifo_name_is_device_scope`,
      `test_a_socket_name_is_device_scope`,
      `test_dev_and_proc_and_everything_beneath_them_is_device_scope`.
- [x] Nothing is opened. Links are read with `readlink`, one component at a time, and the
      result is `stat`'ed (source read: `_walk`, `_is_device`). `/dev/null`, `/dev/zero`,
      `/dev/full`, `/dev/random` and `/dev/urandom` (recognised by their resolved path since
      T22, so a node with the same numbers made elsewhere is a device), ordinary files,
      directories and a missing path outside `/dev` and `/proc` are not devices. Since T33
      the five nodes, and any other existing path outside the linked folder, answer
      `"outside"` instead of `"system"` (the next section).
      Evidence: `test_the_harmless_devices_are_not_devices`,
      `test_ordinary_and_missing_paths_stay_system_scope`,
      `test_code_info_isolation.py::test_the_five_harmless_nodes_are_still_not_devices`,
      `test_ordinary_names_are_still_not_devices`.
- [x] A missing name under `/dev` is a device that is not there yet: a dangling
      `notes.txt -> /dev/ttyACM0`, or `devdir/ttyACM0` under `devdir -> /dev`, answers
      `"device"` while the board is unplugged (since T22 this is the general rule for `/dev`
      and `/proc`). Evidence:
      `test_a_link_to_a_device_name_that_is_not_there_yet_is_device_scope`,
      `test_a_missing_name_under_a_link_to_dev_is_device_scope`.
- [x] A path that means something else in the child is never judged and answers `"device"`:
      one through `/proc/self`, `/proc/thread-self`, `/proc/<x>/cwd|fd|root|exe|task`, `/dev/fd`
      or `/dev/stdin|stdout|stderr`, written out or reached through a link. Evidence:
      `test_a_link_through_the_running_process_is_device_scope`,
      `test_every_process_relative_link_fails_closed`,
      `test_an_open_descriptor_path_to_a_device_is_device_scope`.
- [x] It fails closed and is bounded. A `stat` or `readlink` error other than not-found, a
      name longer than the filesystem allows, more than 40 links on one path, more than 512
      argv candidates, and more than 20,000 path components walked in one plan (one budget
      over every candidate, both spellings and the profile's values) each answer `"device"`;
      `names_device` never raises. The budget is there because `plan` runs on the code
      server's event loop. Evidence: `test_a_path_that_cannot_be_stat_ed_fails_closed`,
      `test_a_name_too_long_to_stat_fails_closed`,
      `test_past_the_candidate_cap_the_answer_is_device`,
      `test_a_symlink_chain_too_long_to_follow_is_device_scope_and_never_raises`,
      `test_a_committed_symlink_bomb_costs_one_bounded_walk_and_is_device_scope`,
      `test_the_walk_budget_is_one_per_plan_not_one_per_candidate`,
      `test_a_check_that_raises_anything_never_escapes_the_plan`.
- [x] The applied profile's values are checked the same way, since they reach the child's
      environment: every absolute path in a value, every part between whitespace, `:`, `;`,
      `,` and `=`, and `TZ` under `TZDIR` (or `/usr/share/zoneinfo`). Past 4096 distinct
      candidates the answer is `"device"`. Evidence:
      `test_a_profile_value_naming_a_device_is_device_scope`,
      `test_a_profile_link_to_a_device_is_device_scope`,
      `test_past_the_profile_candidate_cap_the_answer_is_device`,
      `test_a_profile_chain_too_long_to_follow_never_raises`,
      `test_the_applied_profile_spends_the_same_walk_budget`.
- [x] A profile captured from a setup file in the linked folder (or a relative one), or on
      top of such a profile through `extends`, or whose `extends` cannot be loaded or loops,
      is `"workspace"` whatever its values say. The five ungated `ros2_*` reads, which run
      only under `"system"`, therefore refuse a profile that names a device or came from the
      folder, and run nothing. Evidence:
      `test_a_profile_captured_from_the_linked_folder_is_never_system_scope`,
      `test_ros2_reads.py::test_a_profile_that_names_a_device_or_was_captured_in_the_folder_is_refused`,
      `test_ros2_reads_inspect.py::test_the_new_reads_keep_the_scope_and_home_rules`.
- [x] The judge's search-path variables are 30 (were 26): the middleware files come from
      the one list `ros2_env.MIDDLEWARE_CONFIG`, which adds Connext's and Zenoh's. A profile
      whose value for any of them reaches the linked folder, or is relative, is
      `"workspace"` for `code.exec` as well as for the reads. Evidence:
      `test_code_command_plan.py::test_the_judge_reads_exactly_the_thirty_search_path_variables`,
      `test_a_profile_search_path_into_the_workspace_is_workspace_scope`.
- [x] Pre-spawn re-check: `execute.prepare`, which `exec` and `process_start` both spawn
      through, recomputes the scope with the device check and refuses "the program changed
      after it was planned" when it differs from the planned one. A plan that already said
      `"device"` and was approved on its card runs as before (source read: `_program_changed`
      compares for equality). Evidence:
      `test_a_file_swapped_for_a_device_link_before_spawn_is_refused`,
      `test_an_unswapped_file_still_runs`.
- [x] Outside this tree, the Solus API accepts the five scopes, treats any other value as
      unknown, skips a card only on `"system"`, and shows the `hardware` risk on the card of
      a `"device"` plan. Evidence:
      `packages/api/tests/test_command_auto_run.py::test_a_committed_symlink_to_a_device_parks_with_the_hardware_badge`,
      `test_a_plan_that_is_not_system_scope_parks`,
      `packages/api/tests/test_command_previews.py::test_a_device_scope_plan_shows_the_hardware_risk`,
      `test_a_user_scope_plan_is_accepted_and_carried_with_its_rows`.

### Outside scope of a command plan (`solus/command_plan.py`)

T33, the fork's half of the ADR-031 amendment of 2026-11-19 (`8e50bc37`). Evidence is in
`test_code_outside_scope.py` unless a file is named.

- [x] `program_scope` answers `"outside"` when an argument names something that exists
      and resolves outside the linked folder, symlinks followed. The candidates are the
      device check's (each argument, the text after its first `=`, each suffix from
      position 2 of a single-dash cluster), taken from `argv[1:]`: the program is not a
      path the command reads. The applied profile's values are not candidates. Each is
      joined to the planned cwd and walked in both spellings by the device check's
      `readlink` walk; it is outside when the result exists (`lstat`) and neither it nor
      an ancestor is the linked folder. So `/etc/hostname`, `../x` out of the folder, a
      committed `notes.txt -> ~/.ssh/id_ed25519` and a file under a chain of directory
      links that leaves the folder are all `"outside"`. Evidence:
      `test_a_plainly_named_path_outside_is_outside_scope`,
      `test_a_workspace_symlink_to_a_file_outside_is_outside_scope`,
      `test_a_symlinked_directory_chain_out_of_the_folder_is_outside_scope`.
- [x] A name that does not exist names nothing to read and is ignored (`missing.txt`,
      `std_msgs/msg/String`, a ROS topic such as `/joint_states`), and an existing
      path inside the folder stays `"system"`. Evidence:
      `test_a_nonexistent_relative_name_is_system_scope`,
      `test_an_existing_relative_path_inside_is_system_scope`.
- [x] Order: after `"device"` and `"workspace"`, before `"user"` and `"system"`, so project
      code given an outside path stays `"workspace"`; every one of them but `"system"`
      keeps the card. The pre-spawn re-check of `execute.prepare` compares the scope for
      equality, so it covers this one (source read: `_program_changed`). Evidence:
      `test_a_device_is_answered_before_outside_and_the_program_is_not_a_candidate`,
      `test_workspace_code_is_answered_before_outside`.
- [x] It fails closed and is bounded: the walk spends what the device check left of the
      plan's 20,000 components, the candidates share its cap of 512, and past either, or
      when a walk cannot be judged, the answer is `"outside"`; `names_outside` never
      raises. Evidence: `test_the_outside_check_spends_the_device_checks_walk_budget`,
      `test_past_the_candidate_cap_the_answer_is_outside`,
      `test_the_outside_check_fails_closed_and_never_raises`.
- [x] Outside this tree, the Solus API parks an `"outside"` plan on a card with no badge,
      and its read-only list refuses, lexically and with no exception, any path-like
      argument or option value that is absolute, starts with `~` or has a `..` segment
      (`refuse-outside`). It also refuses the two known ways to a path the argv does not
      carry: a list file (`find -files0-from`, `du --files0-from`) and a walk that
      follows every symlink (`find -L`/`-follow`, `du -L`, `ls -L`/`--dereference`, BSD
      `grep -S`). Evidence:
      `packages/api/tests/test_command_readonly.py::test_a_path_out_of_the_linked_folder_is_refused_in_one_pass_and_never_raises`,
      `packages/api/tests/test_command_auto_run.py::test_a_committed_symlink_out_of_the_linked_folder_parks`,
      `test_a_path_the_argv_does_not_carry_out_of_the_linked_folder_parks`,
      `packages/api/tests/test_command_previews.py::test_an_outside_scope_plan_is_accepted_and_keeps_a_card_without_a_badge`.
      What this leaves is residual 10.

### User scope and isolated `--version`/`--help` (`solus/command_plan.py`, `solus/plan.py`, `solus/execute.py`, `solus/probe.py`, `solus/command_deny.py`)

Evidence is in `test_code_info_isolation.py` unless a file is named.

- [x] `"system"` is answered only when, for the planned path and for its realpath, the
      program is outside HOME, the user can neither write the file (`os.access(W_OK)`) nor
      owns it, and the same two hold for the directory that holds it. Otherwise `"user"`.
      Every program is `"user"` when HOME is unknown or is `/`, when nothing resolved, and
      when a check cannot be made; `user_controlled` never raises. `"device"`,
      `"workspace"` and, since T33, `"outside"` are answered first. Evidence:
      `test_a_root_owned_program_outside_home_is_system_scope`,
      `test_a_program_under_home_is_user_scope`,
      `test_a_users_link_to_a_system_program_is_user_scope`,
      `test_a_program_the_user_can_write_is_user_scope`,
      `test_a_program_in_a_directory_the_user_can_write_is_user_scope`,
      `test_a_root_home_makes_every_program_user_scope`,
      `test_an_unknown_home_makes_every_program_user_scope`,
      `test_workspace_and_device_scope_still_come_first`,
      `test_the_judge_fails_closed_and_never_raises`.
- [x] The pre-spawn re-check covers the new scope: a program that became the user's between
      plan and spawn is refused ("the program changed after it was planned"). Evidence:
      `test_a_scope_that_became_user_after_planning_is_refused`.
- [x] Info-only is exactly `[program, "--version"]` or `[program, "--help"]`, nothing more
      and no other flag; only then does the plan answer `isolated: true`, and any other argv
      still runs in the linked folder. Evidence:
      `test_only_exactly_program_and_version_or_help_is_info_only`,
      `test_the_plan_answer_says_an_info_only_run_is_isolated`,
      `test_any_other_argv_still_runs_in_the_linked_folder`.
- [x] An info-only command runs from a fresh, empty, mode 0700 directory made for that call
      under `~/.solus/code-info/` and removed afterwards, also when the runner fails. The
      plan's `cwd` and a caller's `cwd` are ignored. When that directory is a symlink,
      resolves into the linked folder or into anything the sandbox may write, or cannot be
      made, nothing runs (`no private directory to run --version/--help from`). `prepare` is
      the one place, so `exec` and `process_start` both go through it (source read).
      Evidence: `test_an_info_only_run_gets_an_empty_private_directory_that_is_removed`,
      `test_the_private_directory_is_removed_when_the_runner_fails`,
      `test_an_info_only_run_ignores_a_cwd_the_plan_or_the_caller_names`,
      `test_nothing_runs_when_the_private_directory_is_writable_by_the_sandbox`; the symlink
      and linked-folder refusals are source read (`execute.private_directory`).
- [x] Its environment loses `RUSTUP_TOOLCHAIN`, every `ASDF_*` and `MISE_*` variable,
      `PYENV_VERSION`, `NODENV_VERSION`, `RBENV_VERSION`, `GOENV_VERSION`, `JENV_VERSION`,
      `PLENV_VERSION` and `VIRTUAL_ENV`, after the profile, a workspace `environment` and any
      caller's hook were applied. Evidence:
      `test_an_info_only_run_drops_every_version_selector_the_profile_sets`,
      `test_an_info_only_run_drops_the_workspace_virtual_env`,
      `test_the_drop_comes_after_a_callers_environment_hook`.
- [x] In the real sandbox the command sees an empty private cwd and no selector, and a
      planted `.tool-versions` that an asdf-like shim would read from its cwd is never
      loaded. Evidence: `test_a_real_info_only_run_sees_an_empty_private_cwd_and_no_selector`,
      `test_a_planted_tool_versions_is_never_loaded_by_an_info_only_run`.
- [x] `command_plan.PROJECT_RUNNERS` carries the cloud's names (the rustup proxies and
      `cargo-miri`, `flake8`, `pylint`, `idf.py`, `conan`, `sbt`, `poetry`, `west`, `mix`,
      `rebar3`, `dotnet`, `fab`), so each answers `"workspace"` with `--version` or `--help`
      too; `poetry` left the subcommand table. Evidence:
      `test_code_command_plan.py::test_project_runners_are_workspace_even_for_version_or_help`.
      The fork's table is held equal to the cloud's `_PROJECT_RUNNERS` by
      `packages/api/tests/test_command_policy.py::test_cloud_policy_matches_the_server_deny_table`.
      The subcommand tables are not compared by a test; read on 2026-11-19 they differ in
      one row, `pio`/`platformio test`, which only the cloud lists (it only adds a card).
- [x] `run0` is in `ELEVATION` and refused before any card; `program_name` keeps its
      trailing digit, and names that only resemble it are not refused. Evidence:
      `test_code_command_deny.py::test_run0_is_refused_as_privilege_elevation`,
      `test_names_that_only_resemble_run0_are_not_refused`; the two deny tables are compared
      by `packages/api/tests/test_command_policy.py::test_cloud_policy_matches_the_server_deny_table`.
- [x] `probe_environment` (ungated, not sandboxed, unchanged in that) runs
      `[python…|uv, "--version"]` and `[conda, "env", "list", "--json"]` from the same private
      directory with `isolated_env`, never from the server's cwd, which is the linked folder.
      When the directory cannot be made nothing runs. A program `user_controlled` calls the
      user's is never started by a call without `check_versions`: an interpreter or `uv`
      is reported by path, with the version a file gives or `version: null` (the next
      three items). Evidence:
      `test_code_probe.py::test_a_planted_tool_versions_is_never_loaded_by_the_probe`,
      `test_nothing_is_captured_when_no_private_directory_can_be_made`,
      `test_a_program_the_user_controls_is_reported_but_never_executed`.
- [x] Versions read from files (T34a: `ba66d348`; user decision 3B). For an interpreter or
      `uv` the user controls, the first source that answers wins and is named in
      `version_source`; nothing is executed. `cellar`: the resolved path
      `…/Cellar/<formula>/<version>[_<revision>]/…`, the formula `python` or `python@X.Y`
      for an interpreter and `uv` for uv. `pyvenv.cfg`: the `version` or `version_info`
      key of `<venv>/pyvenv.cfg` for an interpreter at `<venv>/bin/…`. `conda-meta`:
      exactly one `<prefix>/conda-meta/python-X.Y.Z-<build>.json`, by its name alone.
      `uv-receipt`: the `version` of `${XDG_CONFIG_HOME:-~/.config}/uv/uv-receipt.json`,
      only when its `install_prefix` resolves to the directory the resolved `uv` is in.
      `lib`: exactly one `<prefix>/lib/pythonX.Y` directory, a partial version, and none
      when the interpreter's own name says another. A version is two to four numeric
      parts of at most nine digits; anything else is no answer. Bounds: one file's first
      64 KiB through `safe_read.read_regular`, directory listings of at most 4096 entries
      (a longer one answers nothing), and no file inside a conda environment is opened.
      With no source the entry is `{path, version: null, size, mtime_ns}`. Evidence, in
      `test_code_probe.py`:
      `test_a_homebrew_python_reads_its_version_from_the_cellar_path`,
      `test_a_cellar_path_that_is_not_a_python_version_stays_unknown`,
      `test_a_venv_interpreter_reads_its_version_from_pyvenv_cfg`,
      `test_a_pyvenv_cfg_version_over_the_bound_is_no_answer`,
      `test_one_lib_python_directory_gives_a_partial_version`,
      `test_several_lib_python_directories_give_no_version`,
      `test_a_lib_directory_that_contradicts_the_interpreter_name_gives_no_version`,
      `test_a_conda_interpreter_reads_its_version_from_conda_meta`,
      `test_uv_reads_its_version_from_its_receipt`,
      `test_a_receipt_for_another_prefix_or_without_a_version_gives_none`,
      `test_a_homebrew_uv_reads_its_version_from_the_cellar_path`,
      `test_file_reads_are_bounded`, `test_a_file_source_that_explodes_reads_as_unknown`.
- [x] `check_versions` (T34a). `probe_environment` is now registered strictly:
      `{environment?, check_versions?}`, a real boolean, and an extra field, `"true"`, `1`
      or `null` refuses the call before the probe runs. With `check_versions: true` the
      probe runs `[program, "--version"]` only for the user-controlled interpreters (at
      most 8) and `uv` that no file answered, through the same `run_capture` as every
      other capture: the private directory, `isolated_env`, 10 s. An answer carries
      `version_source: "checked"` beside the program file's `size` and `mtime_ns`; a
      check that answers nothing leaves `version: null`. A program whose path or realpath
      is in the linked folder is never checked, and conda is never run for it. Without
      the input nothing the user controls runs. Evidence, in `test_code_probe.py`:
      `test_check_versions_runs_only_the_users_programs_still_unknown`,
      `test_a_check_that_answers_nothing_leaves_the_version_unknown`,
      `test_a_checked_program_runs_isolated_and_bounded`,
      `test_a_program_in_the_linked_folder_is_never_checked`;
      `test_code_server.py::test_probe_forwards_check_versions_only_when_it_is_true`,
      `test_probe_rejects_extra_fields_and_type_coercion`.
- [x] Every capture of the probe is bounded by the direct child (T34a review: `41201c77`).
      It reads at most 1 MiB + 1 byte of stdout and follows the child with the deadline,
      not the pipe's end, so a descendant that left the process group cannot hold the
      fork and a flood of output cannot fill it. Past the deadline or the bound the
      process group is killed and the capture answers nothing. Evidence:
      `test_code_probe.py::test_run_capture_never_buffers_output_past_the_bound`,
      `test_run_capture_never_waits_for_a_descendant_that_left_the_group`.
- [x] Outside this tree, "never SOL" is the Solus API's to enforce, since the fork cannot
      tell callers apart. SOL's `code.probe_environment` is a Solus-owned wrapper whose
      schema does not name `check_versions` and closes the object, so a model-proposed
      one is refused before any bridge call, and whose invoke refuses the key outright.
      The only sender is the person's own
      `POST …/code-environment/check-versions` (authenticated, team-scoped, the
      caller's own machine, one check at a time), which keeps a checked version by path,
      size and mtime and is no SOL tool. Evidence:
      `packages/api/tests/test_probe_check_versions.py::test_sol_is_never_shown_check_versions`,
      `test_a_model_proposed_check_versions_is_refused_before_the_bridge`,
      `test_an_injected_check_versions_never_reaches_the_machine`;
      `packages/api/tests/test_code_environment_check_versions.py::test_no_sol_tool_checks_versions`,
      `test_the_route_is_only_an_http_handler`,
      `test_unauthenticated_is_401_and_a_non_member_404_and_nothing_runs`,
      `test_a_teammate_cannot_check_or_read_another_persons_machine`,
      `test_another_teams_project_never_sees_the_checked_versions`,
      `test_a_second_check_while_one_runs_is_refused_and_only_one_reaches_the_machine`,
      `test_the_view_keeps_a_checked_version_until_the_program_changes`;
      `packages/api/tests/test_code_environment_adapter.py::test_adapter_accepts_the_version_evidence_of_a_program_the_user_controls`,
      `test_adapter_still_refuses_an_interpreter_field_it_does_not_know`.
- [x] A conda the user controls lists its environments from disk and is never run (T27):
      the root (two above the resolved `conda`) as base, the root's `envs/` entries (sorted,
      at most 4096 scanned), then the lines of `~/.conda/environments.txt` (first 64 KiB, a
      regular file, not a symlink). A candidate is kept only when it is an absolute path to
      a directory holding `conda-meta/`; a path met twice is listed once; one that cannot be
      checked is dropped alone. Only directory entries and that one file are read. The
      answer keeps the executed answer's bounds, 32 names of 39 characters, and a name that
      is not UTF-8 is answered with `?` per byte from either source, so the answer always
      serializes. Evidence, in `test_code_probe.py`:
      `test_a_conda_the_user_controls_lists_its_environments_from_disk`,
      `test_conda_environments_read_from_disk_keep_the_bounds`,
      `test_conda_environments_file_is_read_bounded`,
      `test_a_linked_conda_finds_its_root_and_a_rootless_one_reads_only_the_file`,
      `test_a_listed_path_that_cannot_be_checked_is_dropped_not_the_whole_conda`,
      `test_a_conda_env_name_that_is_not_utf8_still_serializes`,
      `test_an_executed_conda_answer_with_a_lone_surrogate_still_serializes`.
- [x] Outside this tree, the Solus API trusts the scope of an info-only plan only when the
      plan answers the boolean `isolated: true`; without it the plan parks (a code server
      older than T22 never isolates). `isolated` on any other argv is ignored. The card of an
      isolated plan shows the private directory in its `cwd` row and an `isolation` row.
      Evidence: `packages/api/tests/test_command_auto_run.py::test_an_info_only_plan_that_is_not_isolated_parks`,
      `test_an_isolated_info_only_system_plan_runs_without_parking`,
      `test_isolated_on_any_other_argv_cannot_hide_the_real_cwd`,
      `packages/api/tests/test_command_previews.py::test_an_isolated_plan_says_where_and_with_what_it_runs`.
- [x] Outside this tree, the read-only list (T20b) matches exact, case-sensitive basenames
      (`HEAD`, `LS`, `PIP` keep the card), refuses a device path in any letter case, and
      gives `pip`, `pip3` and `arduino-cli` no option after a read subcommand; `socat`, the
      vim family and `emacsclient` carry `runs_shell` with any argument. Evidence:
      `packages/api/tests/test_command_readonly.py::test_a_command_off_the_read_only_list_keeps_its_card`,
      `test_the_list_itself_refuses_what_the_badges_used_to_catch`,
      `test_the_documented_list_is_the_modules_tables`,
      `test_a_program_that_runs_a_shell_from_its_arguments_keeps_the_badge`,
      `test_machinectl_keeps_a_badge_and_run0_is_denied`,
      `test_the_reviews_open_items_are_recorded_as_decided`.

### ROS 2 reads (`solus/ros2_reads.py`, `solus/ros2_env.py`, `solus/execute.py`, `solus/server.py`)

Evidence is in `test_ros2_reads_inspect.py` unless a file is named. Ratified by the user
in-chat on 2026-11-18; the allowlist entries are verbatim (`eb372bde`, `62116632`).

- [x] Each new read runs one fixed argv: `ros2 node info <node> --no-daemon`;
      `ros2 param get <node> <parameter> --no-daemon --timeout 5`;
      `ros2 topic echo <topic> --once --timeout 10 --no-arr --truncate-length 64 --no-daemon`.
      No option comes from input and `--filter` is never passed. Evidence:
      `test_each_tool_runs_exactly_the_ratified_argv`.
- [x] `ros2_topic_echo` runs the argv the user re-ratified: since `48de94fe` the fork, the
      test above, the tool's docstring and `docs/api/code-command-execution.md` §12 carry
      the argv of the allowlist (`62116632`), ending `--no-daemon` (the allowlist's words and
      the fork's tuple were compared by reading; no test compares them). None of the five
      reads asks or starts a ROS 2 daemon: against the real `ros2` in domain 231, a listener
      on the daemon's port `127.0.0.1:11742` receives no request during any of them and no
      daemon process is left. Evidence:
      `test_ros2_reads_real.py::test_no_read_asks_or_starts_a_ros_daemon`.
- [x] `node` and `topic` are fully qualified ROS names and `parameter` is dotted
      identifiers, each at most 256 characters, so none can start with `-`; a refused name
      runs nothing. Evidence: `test_a_bad_name_is_refused_before_anything_runs`,
      `test_names_must_be_fully_qualified_and_parameters_dotted_identifiers`.
- [x] The three tools are registered unconfirmed with strict input schemas (extra fields
      refused, nothing coerced) and never raise; the roster, the allowlist and the dispatch
      bounds agree. Evidence: `test_the_input_schemas_are_strict`,
      `test_the_server_registers_the_three_reads_strict_and_never_raises`,
      `test_code_allowlist_shape.py::test_roster_is_the_documented_tools`,
      `test_command_tools_have_the_documented_dispatch_bounds`.
- [x] Every one of the five reads validates `domain_id` (a strict integer 0 to 232; `True`,
      `"7"` and `7.0` refuse) and `rmw_implementation` (one of `rmw_fastrtps_cpp`,
      `rmw_cyclonedds_cpp`, `rmw_connextdds`, `rmw_zenoh_cpp`) before anything runs. Evidence:
      `test_a_bad_domain_id_is_refused`, `test_an_unknown_rmw_implementation_is_refused`,
      `test_ros2_env.py::test_the_settings_of_a_call_are_strict`.
- [x] One environment rule for all five (`ros2_env.middleware_env`). The child never gets
      `FASTRTPS_DEFAULT_PROFILES_FILE`, `FASTDDS_DEFAULT_PROFILES_FILE`,
      `FASTDDS_ENVIRONMENT_FILE`, `CYCLONEDDS_URI`, `NDDS_QOS_PROFILES`,
      `ZENOH_ROUTER_CONFIG_URI`, `ZENOH_SESSION_CONFIG_URI` or `ZENOH_CONFIG_OVERRIDE`,
      whatever the profile captured; `ROS_DOMAIN_ID` and `RMW_IMPLEMENTATION` come only from
      the call and are dropped when it gives none. Evidence:
      `test_ros2_env.py::test_the_documented_middleware_variables_are_exactly_these`,
      `test_the_child_never_gets_the_profiles_middleware_configuration`.
- [x] The rule reaches the child through `execute_plan(env_hook=…)`, applied to the finished
      child environment after every judgement; the pre-spawn scope re-check is unchanged, and
      `exec` never passes a hook. Evidence: `test_exec_never_passes_the_environment_hook`,
      `test_ros2_reads.py::test_the_read_is_judged_on_the_folder_right_before_it_runs`.
- [x] The profile and home rules of `ros2_nodes` hold for the new reads: no profile or no
      `ros2` answers "capture a ROS profile first"; a profile that reaches the linked folder,
      and a name that is a device path, are refused; `~/.ros` must exist; nothing runs in
      any of these cases. Since T22 a `ros2` that is `"user"` scope is refused the same way
      (source read: `_plan_read` requires `"system"`). Evidence:
      `test_the_new_reads_keep_the_scope_and_home_rules`,
      `test_ros2_reads.py::test_requires_system_scope_and_no_daemon`,
      `test_a_missing_ros_home_is_said_before_anything_runs`.
- [x] Each read runs from a fresh, empty, mode 0700 directory that is gone afterwards, never
      the linked folder. Since `48de94fe` it is made by `execute.private_directory` under
      `~/.solus/code-info`, the info-only runs' place, which no sandboxed command can write;
      not under the temp directory, which every one of them can. When it cannot be made the
      read answers `no private directory to run --version/--help from` and runs nothing.
      Evidence: `test_every_read_runs_from_the_fork_owned_private_directory`,
      `test_no_read_runs_when_the_private_directory_cannot_be_made`.
- [x] Answers are bounded data. Whole ANSI colour sequences, the Fast DDS log lines every
      participant prints on stdout and control characters are removed before any parser.
      `node_info`: rows of the six known sections only, a fully qualified name and an
      interface type, at most 512 per list. `param_get`: Jazzy's `<Type> value is:` /
      `values are:` forms only, at most 2000 characters; a cut tail is never parsed.
      `topic_echo`: the first message, ended only by a line that is exactly `---`, at most
      8000 bytes. A failing `ros2` answers a fixed reason, never its output. Evidence:
      `test_fast_dds_log_lines_on_stdout_are_never_part_of_an_answer`,
      `test_node_info_parses_every_section`,
      `test_node_info_is_bounded_and_a_cut_head_answers_nothing_unlabelled`,
      `test_param_get_parses_jazzys_answer`, `test_param_get_not_set_unreadable_and_bounded`,
      `test_param_get_never_parses_a_cut_tail`, `test_topic_echo_answers_the_first_message`,
      `test_topic_echo_splits_only_on_a_separator_line`, `test_topic_echo_silence_and_bounds`,
      `test_a_failure_answers_a_fixed_reason_never_the_output`.
- [x] `ros2_param_get` answers `[REDACTED]` for a parameter whose name holds a secret label
      (`token`, `secret`, `passwd`/`password`, `api_key`, `authorization`, `cookie`,
      `private_key`, `credential`) and keeps an ordinary one. The fork masks nothing inside
      an echoed message; the Solus API does (the last item of this section, residual 11).
      Evidence:
      `test_param_get_masks_the_value_of_a_secret_named_parameter`,
      `test_param_get_keeps_the_value_of_an_ordinary_parameter`.
- [x] Against the real sandboxed `ros2` (Jazzy, Fast DDS, domain 231, localhost only): a
      planted Fast DDS profiles file is never loaded by a read, with two controls showing
      plain `ros2` does load it from the working directory and through the variable; a
      parameter, a publishing topic and a silent topic are read from a real talker; no read
      asks or starts a daemon. Evidence:
      `test_ros2_reads_real.py::test_the_read_never_loads_a_planted_fast_dds_profiles_file`,
      `test_a_parameter_and_a_message_are_read_from_a_real_talker`,
      `test_no_read_asks_or_starts_a_ros_daemon`.
- [x] Nothing a read starts outlives it: the executor kills the command's process group and
      every descendant. Evidence: `test_ros2_reads.py::test_nothing_the_read_starts_outlives_it`.
- [x] Outside this tree, the Solus API (T23b) wraps all five reads by composed name and the
      unconfirmed gate. The schema the model sees holds names and a profile only; a call
      carrying `domain_id` or `rmw_implementation` is refused with the fork uncalled; the
      wrapper adds both from the settings of the turn's own project, read under its team.
      The three single answers are rebuilt from known keys, their text redacted, a
      secret-named parameter masked by a wider name rule, and cut to fit the result budget.
      Since T26 that name rule also takes the whole words `auth`, `session` and `apikey`,
      splits words at `.`, `_` and case changes and matches the lowercased name (`authKey`,
      `SSHKey`, `kEy` are masked; `keyframe` and `author` are not), keeping the parameter's
      type; URL userinfo is masked in every text of a single read, up to the authority's
      last `@` or to the `...` a truncated string ends with; node rows pass `redact_text`.
      Since T28 the same name rule masks an echo before the text redaction and the caps: a
      topic with a secret-named `/` segment answers `message: "[REDACTED]"`; otherwise the
      value on a secret-named field's own line is masked, and every line beneath that field
      is masked whole, its own field name included, until the indentation returns; the
      lines before the first top-level field of an echo the fork cut at its head are masked
      the same way. Since `28d5bd18` indentation counts any whitespace, the Unicode line
      and paragraph separators included.
      Evidence, in `packages/api/tests/test_ros_live.py`:
      `test_only_the_five_unconfirmed_reads_are_wrapped_and_their_schemas_are_pinned`,
      `test_every_read_reaches_the_fork_with_the_projects_settings_and_nothing_when_unset`,
      `test_a_project_outside_the_turns_team_runs_nothing`,
      `test_a_model_call_that_carries_a_setting_is_refused_with_the_fork_uncalled`,
      `test_a_name_outside_the_grammar_never_reaches_the_fork`,
      `test_an_echoed_message_is_redacted_bounded_and_stays_data`,
      `test_a_malformed_echo_answer_is_not_ok`,
      `test_a_parameter_named_like_a_secret_answers_redacted`,
      `test_a_parameter_value_is_redacted_and_bounded`,
      `test_node_info_keeps_only_well_formed_rows_and_is_bounded`,
      `test_a_secret_named_parameter_keeps_its_type_and_its_value_reaches_no_one`,
      `test_url_userinfo_is_masked_for_every_parameter_and_in_an_echo`,
      `test_an_echo_masks_every_secret_named_field_and_keeps_the_ordinary_ones`,
      `test_a_secret_named_mapping_masks_what_is_beneath_it_until_the_indent_returns`,
      `test_an_echo_cut_at_its_head_masks_the_lines_before_its_first_top_level_field`,
      `test_a_secret_scalars_continuation_line_shaped_like_a_field_name_is_masked`,
      `test_a_continuation_line_opening_with_a_unicode_line_separator_stays_masked`,
      `test_an_echo_of_a_secret_named_topic_answers_redacted_with_the_topic_kept`,
      `test_an_echo_of_an_ordinary_topic_is_not_masked`,
      `test_a_masked_echo_still_fits_the_cap_as_whole_json`,
      `test_every_read_reaches_the_model_redacted_bounded_and_framed_as_data`; the settings
      themselves in
      `packages/api/tests/test_project_settings.py::test_an_invalid_setting_is_a_422_and_stores_nothing`,
      `test_another_team_can_neither_read_nor_patch_the_settings`,
      `test_a_viewer_cannot_patch_the_settings`.

### Superseded lines of earlier entries

For this tree only; those entries stand as written.

- 2026-09-12 Git: "Fixed Git/SSH runtime, scoped transports, hooks/helpers/configuration
  restricted" still holds and is narrower: the configuration a run reads is a validated
  private copy, transports are scoped by `GIT_ALLOW_PROTOCOL` instead of the
  `protocol.allow` options, and the fixed ssh command is on every run, not only a network
  one.
- 2026-09-12 Arduino: "No host home, network or real devices mounted" becomes: exactly one
  real device node, the selected and held USB serial port, is bound into the upload and
  chip-read sandboxes. Still no host home and no network.
- 2026-09-12 Arduino: "Strict transport inputs expose only the frozen Uno FQBN" becomes:
  three exact FQBNs.
- 2026-09-12 Arduino: "No device was opened or flashed" still holds for this slice. The live
  run on one CH340 Nano is deferred to P10 (user decision at the P5 checkpoint): every read
  and flash approved by a human on its card. PENDING(live, P10); record what was seen.
- 2026-10-18: "writes only to the workspace, temp, a few devices and the declared HOME caches"
  — the devices are now `/dev/null` and `/dev/zero` on Linux, and `/dev/null`, `/dev/zero`,
  `/dev/tty` and `/dev/fd/*` on macOS; no serial node on either.
- 2026-10-18: "best-ABI write rights" becomes: best-ABI write rights and, from ABI 5, the
  device-ioctl right, handled and never granted.
- 2026-10-19 addendum (9): serial ports are still "allowed back as plain arguments"; opening
  one for writing is now refused by the sandbox, and a command that names one is planned
  `"device"`.
- 2026-10-19 addendum (3): "`program_scope` on every `code.plan` answer (`"workspace"` |
  `"system"`, null when refused)" becomes: `"device"` | `"workspace"` | `"outside"` |
  `"user"` | `"system"`; and `"system"` no longer means "not project code" alone: the
  program must also be outside the user's home and not the user's to write, and no
  argument may name something that exists outside the linked folder.
- 2026-10-18: the project-code line "`poetry|uv|pipenv|hatch|pio|platformio run`" — `poetry`
  is now a project runner whatever its arguments, as are the rustup proxies, `flake8`,
  `pylint`, `idf.py`, `conan`, `sbt`, `west`, `mix`, `rebar3`, `dotnet` and `fab`.
- 2026-10-18: a command "runs in the plan's cwd" no longer holds for `[program, --version]`
  and `[program, --help]`, which run from an empty private directory.
- 2026-10-19 addendum (3), "The cloud auto-runs a no-risk `code.exec` only on `"system"`",
  and addendum (5), "the auto-run model is "anything without a risk badge"": since the
  ADR-031 amendment of 2026-11-18 the command must also be on the read-only list (residual 2),
  and since the amendment of 2026-11-19 every path it names must stay inside the linked
  folder (residual 10).
- 2026-09-12 Git: "readback checks" still holds and is narrower. The confirmed commit is
  built with `write-tree`, `commit-tree` and `update-ref`, not `git commit`, and its
  readback runs before the branch moves, on objects hashed against their ids, and
  compares the card's whole patch.
- Earlier entries, "`probe_environment` runs `--version`": for a program the user controls
  it does so only on `check_versions: true`; otherwise it reads files.

### Residual risks for the reviewers

1. Linux, every ABI: Landlock here handles no read right, so a sandboxed program can open a
   serial node read-only. That resets an auto-reset board and reads its bytes. While the
   command or a descendant holds that open, the fork's upload and chip read refuse the port
   as busy; and `flock(LOCK_EX)` on it, which is not an ioctl and is not mediated, takes the
   exclusive lock Live Bench opens with, so its claim, its resume after a flash and the
   upload see "busy" until it is released (proven on a pseudo-terminal inside real Landlock:
   `test_real_landlock_does_not_stop_a_read_only_holder_locking_others_out`). A read-only
   open without `O_NOCTTY` makes the port the command's controlling terminal, and a session
   leader that exits with a port as controlling terminal hangs it up for every holder (read
   from the kernel source; not provable on a pseudo-terminal). Below ABI 5 the read-only
   descriptor also takes terminal ioctls: it can inject bytes, stop output for every holder,
   take the exclusive lock, change line settings and drive DTR/RTS. Closing the read-only
   open would mean handling reads; the user chose the ioctl denial, and this is stated, not
   closed.
2. User-session IPC (review finding 2026-11-18). Decided by the user on 2026-11-18 (ADR-031
   amendment of 2026-11-18) and implemented outside this tree; the gap itself is not closed.
   On Linux, every ABI, Landlock does not mediate a connect to a pathname socket, and the
   macOS profile allows unix-socket connects. A sandboxed command can reach the user's D-Bus
   and systemd, the docker daemon and a running tmux or screen server, and each starts a
   process outside the sandbox: with a read-write serial open and every ioctl. Nothing in the
   serial section is a boundary against such a command. What stands in front is the approval
   card, and since the amendment every such command has one: Build runs a `code.exec` without
   a card only when it is on the read-only list of `docs/api/code-command-execution.md` §10.1
   (`packages/api/src/solus_api/agent/command_readonly.py`: an inspection program by exact
   basename, a listed `ros2`, `arduino-cli` or `pip` subcommand, or exactly `--version` or
   `--help`), has no risk, and is planned `"system"`. No IPC client is among the listed
   programs or subcommands; `docker --version` and the like pass only the info rule. The
   API's list of client names that carried `runs_shell` is deleted: it was a denylist and is
   no longer what keeps the card. The card names the gap (`limitations`: Linux on every ABI,
   and macOS). Evidence, outside this tree:
   `packages/api/tests/test_command_policy.py::test_session_ipc_clients_are_off_the_read_only_list_so_build_never_auto_runs_them`,
   `test_the_session_ipc_name_list_is_gone`,
   `packages/api/tests/test_command_auto_run.py::test_a_no_risk_command_off_the_read_only_list_parks`,
   `packages/api/tests/test_command_readonly.py::test_a_command_off_the_read_only_list_keeps_its_card`,
   `test_the_documented_list_is_the_modules_tables`. Still open: an approved command reaches
   those sockets as before, and the structural fix (the helper hides them in a mount
   namespace) is not built and not in SOLUSDEV-326 P5; it has an owner in
   `docs/api/code-command-execution.md` §3. Decided by the user on 2026-11-19
   (`docs/api/hardware.md`, "Open gap: Build auto-run and serial ports"): that fix is its
   own ticket with its own review (auto-run commands in a Bubblewrap namespace with a
   minimal `/dev` and the user-session sockets hidden), and it must land before anyone
   outside the team uses Build auto-run. `run0` is now refused before any card (both deny
   tables, T22); `machinectl` elevates through polkit, is in neither table, and keeps its
   card through a `runs_shell` badge. The three points of §10.1 that waited for the user
   are decided (2026-11-18) and implemented: the `ros2` groups that create a DDS participant
   stay off the list, replaced by the five fixed-argv reads; `ros2 bag info` stays dropped;
   and the info rule no longer rests on the list of project runners, which cannot be
   complete: `--version` and `--help` run isolated, and without a card only for a `"system"`
   program (residual 12 says what that leaves). Since T33 a listed program that names a
   path outside the linked folder keeps its card as well (residual 10).
3. The token proves freshness and single use, not the issuer. A process that can drive the
   fork's stdio could perform the dry run and the execution itself. Because a device's newer
   registration replaces its older one, such a process can also cancel a device's approved
   upload by registering again. The fork runs only under the companion's persistent session,
   and the API never lets a model supply a token (`test_board_token_boundary.py`).
4. `arduino_read_chip` has no token. A caller that can drive the fork's stdio can restart a
   board and read its flash without the API's pause; the port's other holders make it refuse
   as busy, and it writes nothing to the board.
5. Between the API closing its port and avrdude opening it, another local program can take
   the port. `_refuse_busy` catches holders at every launch. A program that opens it later
   breaks avrdude's sync, which is reported as `unchanged` or `unknown` and never retried.
6. `_refuse_busy` sees only the processes whose `/proc/<pid>/fd` this user may read; another
   user's holder is not seen (unchanged from the previous tree).
7. The fork and livebench filter USB serial strings slightly differently. When their device
   refs disagree, the fork refuses (`device_unavailable`).
8. A port-position identity is not a board identity. Moving the board changes its ref, and
   firmware that names the old ref is no longer attributed to it. A readback's manifest
   records which basis it had.
9. Readbacks hold a board's firmware in the clear under `.venv/arduino/readbacks`, readable by
   the invoking user, up to 64 of them, until pruned. They are not in the sandbox's writable
   set and not mounted into any Arduino sandbox, but a sandboxed command can read them like
   any other file of the user's.
10. The device scope is a check made before the open, not a boundary
    (`docs/api/code-command-execution.md` §3 records both gaps). Time of check: a process
    started earlier (an approved one) can swap a symlink for a link to a device after the
    pre-spawn re-check and before the command's own open; the same holds for a dangling link
    whose target is not under `/dev` and is later made a link to a device. `tail -F`,
    `--follow` and `--retry`, which would keep that window open for the whole run, are off the
    API's read-only list. A path the argv does not carry: a file a listed program reads a path
    from, a file inside a directory an argument names, or a value attached in a form outside
    the three candidates. The read-only list refuses the cases found so far (`wc` and
    `du --files0-from`, `find -files0-from`; `--check`; the walks that follow every
    symlink: `grep -R`, BSD `grep -S`, `find -L`/`-follow`, `du -L`, `ls -L`;
    `lscpu`/`lsblk --sysroot`; `pip` and `arduino-cli` take no option at all;
    `ros2 bag info` is not listed); it is a list of known cases, not a proof. A FIFO or a
    socket an argv value names answers `"device"` since T22; one reached only through such an
    unseen path is not caught either. Behind the check the sandbox is unchanged: on Linux no
    device write, from ABI 5 no device ioctl, and the read-only open of residual 1. An
    approved command that names a device runs as before. Decided by the user on
    2026-11-19 and not built in this tree: both gaps stay open until the Bubblewrap ticket
    of residual 2 lands, and until then Build auto-run is for the team only. Built since
    (T33, the ADR-031 amendment of 2026-11-19): the fork's plan answers `"outside"` for an
    argument that exists and resolves outside the linked folder, and the API refuses an
    absolute, `~` or `..` path lexically. That too is a check before the open, and
    `docs/api/code-command-execution.md` §3 records what it leaves on the no-card path. A
    hard link inside the folder to a file outside resolves inside (Git stores none, so
    only an earlier approved command could make one; `ln` is off the read-only list). The
    time-of-check window above holds for it as for a device, and so does a name that does
    not exist at plan time, which is ignored. A path the argv does not carry is closed
    only for the known cases listed above. The applied profile's values and the program
    itself are not candidates. The sandbox restricts no read, so behind this check an
    approved command reads the user's files as before.
11. The five ROS 2 reads run without a card and join the DDS domain the project's settings
    name. Any participant on that domain, on any reachable network, can announce a node, a
    parameter or a topic and so chooses what a read returns: the answers are data from the
    network. `ros2 topic echo` takes the topic's message type from that graph, so whoever
    announces the topic chooses the type the echo subscribes with (accepted by the user).
    The fork bounds the answers and strips control and colour sequences; it masks a
    parameter only by a short label list and masks nothing inside an echoed message. The
    fences and the wider redaction are the Solus API's (outside this tree), with one
    ceiling recorded in §12: a value the fork cut with no marker (a parameter value at 2000
    characters, an echo at 8000 bytes) can end inside a URL authority, and that tail of
    userinfo is not masked. The API's echo rule (T28) goes by names, as §12 records: a
    plain-word secret under an ordinary field and topic name (`data:` on `/robot/chatter`)
    still reaches the model; a quoted key, or a key inside a string value
    (`data: '{"psk": "x"}'`), is not seen; and it over-masks (`diagnostic_msgs/KeyValue`'s
    `key:`, every message of `/session_manager/status`). Closed in the API since
    `28d5bd18`: the rule counts any whitespace as indentation, so a secret-named quoted
    scalar's continuation line that opens with U+2028 or U+2029, which rosidl writes raw,
    is beneath its field and is masked
    (`packages/api/tests/test_ros_live.py::test_a_continuation_line_opening_with_a_unicode_line_separator_stays_masked`).
    Open in the fork: (a) the environment
    rule names eight variables; a middleware that reads a ninth is not covered by it. The
    scope judge reads the same eight, so for such a variable the only line left is the
    judge's general rule, which refuses a profile holding a value that names a path inside
    the linked folder. (b) The sandbox denies `/dev/shm`, so Fast DDS falls back to UDP;
    nothing here limits which hosts it reaches.
12. Isolated `--version`/`--help` and the `"user"` scope. A program that reads configuration
    from HOME (`~/.tool-versions`, `~/.config/...`) still reads it: that is the user's own,
    and no sandboxed command can write it outside the declared caches. The result's `cwd`
    field still echoes the plan's cwd. For `process_start` the private directory is removed
    as soon as the process has spawned, so a long-running `--version` keeps a deleted working
    directory. `"system"` is a check of ownership and write access at plan time and again
    before spawn, not a boundary: a program root installed that itself loads the user's
    files is `"system"`. When the code server runs as root every program is `"user"`. The
    project-runner names remain a denylist that cannot be complete; the isolation, not the
    list, is what an auto-run info command rests on. `probe_environment` is ungated and not
    sandboxed: it now starts only programs the user does not control, from the private
    directory, and those captures run outside the sandbox (accepted by the user). Decided
    (user, T27, `docs/api/code-command-execution.md` §9.1): a user-installed conda's
    environment names are shown again, read from disk; the version of a user-installed
    `uv` or python stays not checked. Those names are directory names, so whoever can write
    the conda root's `envs/` or `~/.conda/environments.txt` chooses them: the user, conda
    itself, an approved command, and a sandboxed command only when the root lies somewhere
    the sandbox may write. They are data, at most 32 names of 39 characters. Superseded
    for versions (user decision 3B, T34a): a version is read from files where one states
    it. Whoever can write those files or name those directories chooses the answer, as
    for the conda names; it is two to four numeric parts and nothing else, and `lib` is a
    partial version named as such. With `check_versions: true` the probe starts programs
    the user controls: `--version` only, from the private directory with the isolated
    environment, 10 s and 1 MiB each, and outside the sandbox like every probe capture.
    Only a program in the linked folder is excluded; one that sits where a sandboxed
    command may write (a declared cache, the temp directory) and is found on the search
    path would be run. The input is a plain boolean on an ungated tool: a process that
    can drive the fork's stdio can set it, and "only the person's own button" is the Solus
    API's rule (outside this tree), not the fork's. The last two sentences are from
    reading the code, not from the plan doc.
13. Git after validation (T31). The private copy covers configuration, `info/exclude`,
    attributes and hooks. The index, `HEAD` and, through the links, the object and ref
    stores are still read from `.git`, which a sandboxed command on Linux can write as
    before; what answers a change there is the state a commit or push is bound to
    (expected HEAD, index fingerprint, the plan recomputed under the lock, the readback),
    not this change. Since T35 the commit readback, the upload's "Commit" row and the
    chip read hash every object they use against its id, so other bytes under an object's
    id are refused there. Since T36 the readback binds the hunks too: the patch of the
    card must be Git's diff of the two verified trees, read from objects hashed in that
    call. Out of reach, as `docs/api/code-git-development.md` records: an object swapped
    for the previews and restored before the readback hashes it. The card the readback
    compares is the one `git_commit` computes again under its lock, not the one the
    person saw: the call takes the message, the expected HEAD and the index fingerprint,
    and no fingerprint of the approved preview (source read). The preview's plan
    fingerprint covers the patch text; whether it is compared before the confirming call
    is the Solus API's side and was not read for this review. The
    hash is the repository's own format, so in a SHA-1 repository it is SHA-1. A changed
    file over 256 KiB, or a change that needs more than 512 tree reads, cannot be
    verified: that commit is answered `uncertain` and the branch does not move. A commit
    refused at the readback leaves its tree and commit objects in the store, unreferenced
    (source read). `git_status` and `git_diff` still show what Git's own status and diff
    print, from the index and from objects Git does not hash. Since T36 a staged diff is
    never of a working file, but its blobs are still read unhashed: a swapped loose
    object, or a second pack listing other bytes under the same id, still changes the
    hunks `git_diff` shows and the hunks a commit card shows. Such a card is refused at
    the readback, after the person approved it; nothing corrects what was shown. The
    unstaged diff and `status` read the working tree and the index as before. Only the
    three reads named above, and the confirmed commit's patch, are by content. A
    detached run makes one private directory and the readback's diff two, removed when
    the run ends; a server killed during one leaves them under `~/.solus/code-info`
    (source read). `GIT_ATTR_SOURCE` fails closed on a wrong
    length, but a Git too old to know the variable would ignore it without a word; the
    fork checks no Git version (Git here is 2.56.0; from reading the code). The commit's
    confinement is Linux with Landlock only, now for its three runs. Under it Git
    can still write anywhere in the linked folder, so a planted link that points inside
    the folder is written through: nothing the planting command could not write itself.
    macOS has no such step and rests on its profile's denial of `.git` writes to
    sandboxed commands (not run on a Mac in this slice). Where no sandbox is available
    the commit runs unconfined; no sandboxed command runs there either. `git push` is not
    confined: it names the URL, not the remote, so it is expected to update no
    remote-tracking ref or reflog (source read; no test shows a push writes nothing
    through `.git`). The hook list is the 28 events of githooks(5) as read for this
    slice; a Git that adds an event is not covered until the list is updated. A chip read
    that finds HEAD refused decides "same as HEAD" from blob ids it computes over the
    working copy; with SHA-1 that is Git's own identity, not a second check.

Re-review triggers added by this slice: any change to the board profile table or the USB
identity table, the ownership-token rules (lifetime, one per device, the cap), the
sealed-image digests, paths or destination, the read-chip argv, comparison bounds or
deadlines, the readback store and the runtime layout entry that admits it, the device
entries of the sandbox posture (the Linux writable set, the handled Landlock rights, the
macOS profile), the device-scope rules of `solus/command_plan.py` (the harmless devices,
the device trees, the candidates, the process-relative nodes, the caps and the walk budget,
the profile rule), its outside-scope rule (the candidates, the exists rule, the order of
the five scopes) and the scope re-check in `solus/execute.py`, the `"user"` scope rule
(`user_controlled`) and the project-runner tables, the info-only rule (which argv, the
private directory and where it is made, the removed variables), what `probe_environment`
starts or reads from disk (the version file sources and their bounds, the `check_versions`
input and what it may run, the capture's deadline and output bound), the one Intel HEX parser (`arduino_upload.hex_image`), how a
chip read tells the working copy from HEAD, the Git runtime (`solus/git_execution.py`: what
is copied or linked into the private common directory, the fixed options and environment,
the attribute source, the nested-repository flag, which runs are confined and what they
may write, which runs are detached into an empty work tree, what the private object store
of a hashed run holds), the confirmed commit (`solus/git_operations.py`: its three
plumbing runs, the readback's headers, its hash-verified change, its full-patch
comparison and its bounds), the hash-verified object
reads (`Repository.verified_object`, `tree_items`, `solus/arduino_head.py`) and how the
"Commit" row decides `(clean)`, or the
ROS 2 reads (an argv, a name grammar, the middleware variables, the accepted settings, the
directory they run from, the answer bounds and the masked labels, the `env_hook` seam and
who passes one).

- [ ] Both human reviewers ratify the changed source tree before shipping.
- [ ] macOS: the profile's serial deny exercised on a Mac (PENDING(human, macOS)).
- [x] `ros2_topic_echo` passes the ratified `--no-daemon` (`48de94fe`; the box in "ROS 2
      reads" above).
- [ ] Live: one read and one flash on the CH340 Nano, each approved on its card
      (PENDING(live, P10)).

## 2026-11-19 — Interpreter from `SOLUS_MCP_PYTHON` (SOLUSDEV-329, ADR-031 amendment) — PENDING re-review

> **STATUS: PENDING human re-review by BOTH developers.** A launcher change is a re-review trigger
> (PROVENANCE.md "Re-review triggers"); any sign-off recorded before this date does not cover the
> launchers below. Nothing here is signed — signing is a human-only act.

### What changed and why

The ADR-031 amendment of 2026-11-19 moves each Python fork's private environment out of the
vendored tree into a per-user, owner-only app-data directory (`mcp-envs/code/`), built at setup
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

`tests/test_code_launch_entrypoint.py` executes `bin/launch` with a recording stub interpreter: exit 78 when
`SOLUS_MCP_PYTHON` is unset, empty, missing, non-executable or relative (a decoy `python3` on PATH
and in cwd is never run); with a valid value it execs exactly `[$SOLUS_MCP_PYTHON,
<fork>/solus/server.py]` and the child sees only the declared allowlist. `launch.cmd` is checked
by content only (no Windows host in CI): `%SOLUS_MCP_PYTHON%`, the `exit /b 78` guard, no `.venv`,
the `SOLUS_MCP_WORKSPACE` refusal, no argument passthrough. **PENDING(human):** run `launch.cmd`
on a real Windows machine.

### Sign-off

None — PENDING re-review by both developers (record the result in PROVENANCE.md).

## 2026-11-20 — SOLUSDEV-326 Build auto-run confinement: a `confine: true` `exec` runs in a Bubblewrap namespace around the Landlock helper; the helper runs under the interpreter the server ships, leaves the session keyring and filters the key calls with seccomp before the exec; a confined run that never starts its program is a refusal; `plan` answers `confinable` for `exec`; a linked folder that would bring session sockets back in is never confined (agent verification)

**DRAFT — agent verification, awaiting human sign-off.**

Authority:

- the user's decision 1A of 2026-11-19, recorded in `docs/api/hardware.md` §4 ("Build
  auto-run and serial ports"): Build auto-run commands run in a Bubblewrap namespace with a
  minimal `/dev` and the user-session sockets hidden, with a review of their own, landed before
  anyone outside the team uses Build auto-run; and the user's instruction of the same day to keep
  the work on SOLUSDEV-326 rather than a ticket of its own;
- the user's decision 2A of 2026-11-19, recorded as the DECISIONS.md ADR-031 amendment of
  2026-11-19: this namespace is the second layer behind the read confinement;
- the user's decisions D1–D5 of 2026-11-20 (`docs/api/hardware.md` §4): the read-only list, home
  stays empty, the sandboxed result text, the CI shell runner and macOS keeps every card;
- `docs/api/code-command-execution.md` §2.1, §2.2, §3.1 and §10.1, and `docs/api/hardware.md`
  §4, as amended by this slice;
- the independent review of 2026-11-20 and its two fix rounds (section "Independent review"
  below).

Append-only: the earlier entries stand as written; the lines of theirs that this tree
supersedes are listed below. These results are not human ratification. Both PROVENANCE
sign-offs are void until re-signed against this tree.

Tree under review: this directory at `54d70e41` and every commit since `f27abb41` that touches
it (`git diff --stat f27abb41 54d70e41 -- integrations/mcp/code`: 18 files, including this file,
`PROVENANCE.md` and `README.md`). Subtree hashes at `54d70e41`: `solus/` `4555efb3`, `bin/`
`08bbeaa9`, `tests/` `76c6545c`. The whole-directory hash moves with every commit of the
documents, so the sign-off pins it after the final commit, not before.

Evidence names a test in `tests/`. The fork runs below were made on 2026-11-20 on Linux aarch64,
kernel 7.0, with bubblewrap 0.9.0 at `/usr/bin/bwrap`. `[x]` means a named test passed in those
runs or the line was read in the source; `[ ]` means a human, a live step, a review or a re-run
is still owed. The Solus API's half (`packages/api`, commits `c27471a4`, `e2f477e5`, `62850f7e`, `fcb6bb51`,
`6f93b2e4`, `003b1a96`, `e9742f0a`, `73b9ab6a`) was not re-run in this pass: its items stay `[ ]`.

### Test runs at `54d70e41` (this pass)

- `env -u VIRTUAL_ENV uv run --no-sync pytest -q -p no:cacheprovider -n 8 integrations/mcp/code/tests`:
  `2082 passed, 16 skipped in 26.46s`, no failure. The 16 skips: 14 need macOS `sandbox-exec`,
  2 skip on a case-sensitive file system (they need a case-insensitive one).
- `SOLUS_REQUIRE_SANDBOX=1 env -u VIRTUAL_ENV uv run --no-sync pytest -q -p no:cacheprovider -m real_sandbox integrations/mcp/code/tests`:
  `39 passed, 7 skipped, 2052 deselected in 42.64s`. The 7 skips are the macOS `sandbox-exec`
  tests; no Linux confinement test was skipped.
- The shipped-interpreter check, run as `bin/launch` runs the server:
  `env -i HOME=$HOME PATH=/usr/bin:/bin integrations/mcp/code/.venv/bin/python3 -I -B -c "…confine.bwrap_unavailable(), confine._helper_python()"`
  prints `None /usr/bin/python3.12`: no reason to refuse, and the helper runs under the system
  base interpreter.
- The three failures the 2026-11-20 pre-review run recorded on this host (one in
  `test_code_sandbox.py`, one in `test_code_process_tree.py`, one in `test_code_server_commands.py`)
  do not reproduce at `54d70e41`. `cf8cae85` changed `test_code_sandbox.py`, `test_code_process_tree.py` and
  `test_ros2_reads_real.py`, per its message, because they failed only on a Linux desktop or under
  xdist. `test_code_server_commands.py` is not in that commit; it is unchanged and passes here.

New or changed surface:

- `exec` accepts one more input, `confine` (strict boolean, default `false`). `tools/list`
  never shows it (`HIDDEN_ARGS`, `solus/server.py`) and the advertised schema keeps
  `additionalProperties: false`, so a caller whose schema is the advertised one cannot send
  it. No other tool accepts it. The Solus API sends `confine: true` only from Build's auto
  branch.
- `plan` answers `confinable` for `exec`, and for no other action. A `confine: true` plan
  that cannot be confined is refused with `confinement unavailable: the command was not
  run`; it never runs unconfined instead.
- A `confine: true` `exec` runs `/usr/bin/bwrap` (namespace), then
  `landlock_exec.py --new-session-keyring --status-fd N` (Landlock, the keyring join, the seccomp
  filter, the status marker), then the program (`solus/confine.py`).
- The helper runs under the venv's base interpreter when that lies in a system root, and under
  the interpreter itself otherwise. A non-system prefix is bound read-only; a copied interpreter
  outside its prefix is bound as a file, with its `pyvenv.cfg` beside it (`confine._helper_python`,
  `confine._binds`).
- The working directory of a confined run is checked once, and only the info-only private
  directory may lie outside the linked folder (`confine._checked_workdir`).
- Runtime trees now include `/mnt/wslg` and `/mnt/wsl`; a `/tmp` or `/var/tmp` folder that holds
  a FIFO, as well as a socket, is not confinable (`confine.RUNTIME_TREES`, `holds_socket`).
- A confined run that fails before its program starts is a refusal, not the program's exit
  code (`execute._wrapped`, `execute._program_started`).
- `arduino_process.trusted_bwrap()` is the Arduino path's check of `/usr/bin/bwrap`, moved
  out unchanged so both paths share it.
- An `exec` without `confine`, and every other executing tool, runs exactly as before.

### Confined `exec` (`solus/confine.py`, `solus/execute.py`, `solus/plan.py`, `solus/server.py`)

- [x] The argv is a closed namespace: `--unshare-all --die-with-parent --new-session
      --cap-drop ALL`; the system roots read-only (`--ro-bind-try`); a fresh `/proc` and a
      minimal `/dev`; `/tmp` and HOME empty tmpfs (both spellings of HOME when it is a
      symlink); the linked folder, the helper and its interpreter read-only; `--chdir` to the
      command's directory. Evidence: `test_code_confine.py::test_the_argv_is_a_closed_namespace_around_the_landlock_helper`,
      `test_an_interpreter_outside_the_system_roots_gets_its_prefix_bound`,
      `test_the_private_directory_is_bound_read_only_and_entered`.
- [x] The linked folder is readable, and a write to it gets `EROFS`.
      Evidence: `test_real_folder_is_readable_and_not_writable`.
- [x] HOME and `/run/user` are absent inside.
      Evidence: `test_real_home_and_run_user_are_absent`.
- [x] `/dev` is the minimal one: a pty made outside, like a serial or USB node, is not there.
      Evidence: `test_real_pty_made_outside_is_not_visible_inside`.
- [x] A pathname or an abstract unix socket listening outside the folder cannot be reached.
      Evidence: `test_real_unix_sockets_outside_the_folder_are_unreachable`.
- [x] A timeout and a leader's exit each leave no descendant.
      Evidence: `test_real_timeout_or_exit_kills_the_whole_tree`.
- [x] Real runs from plan to namespace: `ls`, an info-only run from its private directory, and
      `ros2 interface list`. Evidence: `test_real_ls_runs_from_the_plan_to_the_namespace`,
      `test_real_info_only_runs_from_its_private_directory`,
      `test_real_ros2_interface_list_runs_confined`.
- [x] Inside, only file descriptors 0–2 are open. Evidence:
      `test_real_inside_only_the_standard_descriptors_are_open`.
- [x] `confine` is a real boolean, `exec` only, accepted strictly over the MCP wire and never
      advertised; `process_start` refuses it. Evidence:
      `test_confine_is_a_real_boolean_and_exec_only`, and
      `test_confine_is_accepted_strictly_and_never_advertised`, which now runs over the JSON-RPC
      path (`mcp.shared.memory.create_connected_server_and_client_session`) and fails if an SDK
      starts validating `confine` against the advertised schema (fix F6).
- [x] A `confine: true` call that cannot be confined is refused and nothing runs.
      Evidence: `test_no_confinement_means_not_confinable_and_a_confined_call_is_refused`,
      `test_a_confined_plan_never_runs_when_confinement_is_unavailable`,
      `test_the_exec_tool_refuses_a_confined_call_it_cannot_confine`.
- [x] Only an `exec` plan answers `confinable`.
      Evidence: `test_an_exec_plan_answers_confinable_and_no_other_action_does`.
- [x] Not confinable when the namespace cannot see what the command needs: the program, or an
      existing path the applied profile names, under HOME or `/tmp`; or a HOME that is `/`
      or lies inside the server's interpreter prefix. A linked folder that holds HOME is
      refused (§9.4). Evidence: `test_not_confinable_when_the_namespace_cannot_see_what_the_command_needs`,
      `test_the_argv_refuses_a_folder_that_holds_home`.

### Working directory (fix F3; `confine._checked_workdir`, `execute._wrapped`)

- [x] Outside the linked folder only the info-only private directory is bound and entered. Any
      other working directory is refused, and the path is resolved once: that one string decides
      both the bind and `--chdir`. Evidence: `test_any_other_workdir_outside_the_folder_is_refused`,
      `test_a_workdir_swapped_for_a_link_out_of_the_folder_is_refused`,
      `test_the_private_directory_is_bound_read_only_and_entered`.
- [x] A working directory inside the folder is judged on its resolved path: one that holds HOME
      or a runtime tree is refused. Evidence: `test_a_workdir_inside_the_folder_is_judged_on_its_resolved_path`.
- [x] A namespace that cannot be built closes its descriptors and never raises out of
      `execute_plan`. Evidence: `test_a_namespace_that_cannot_be_built_closes_the_descriptor_and_never_raises`,
      `test_an_exhausted_descriptor_table_is_a_refusal_and_leaks_nothing`.

### Interpreter choice and the stdlib (fix F1; `confine._helper_python`, `confine._binds`)

- [x] The helper runs under the venv's base interpreter when that lies in a system root, so no
      copy is bound. Evidence: `test_a_venv_whose_base_interpreter_is_a_system_one_runs_the_helper_under_the_base`.
- [x] An interpreter outside the system roots gets its prefix bound; a copy outside that prefix
      is bound as a file, and `pyvenv.cfg` beside it. Evidence:
      `test_an_interpreter_outside_the_system_roots_gets_its_prefix_bound`,
      `test_a_copied_interpreter_outside_its_prefix_and_the_system_roots_is_bound_itself`.
- [x] Real: a `venv --copies` interpreter that is the server's executable passes the smoke run
      inside the namespace; the test checks the executable and the smoke result. On this host the
      helper runs under the system base (`/usr/bin/python3.12`), so no copy is bound. Evidence:
      `test_real_a_venv_copies_interpreter_execs_the_helper_in_the_namespace`. The copy plus
      `pyvenv.cfg` binds have only a unit test with a monkeypatched layout:
      `test_a_copied_interpreter_outside_its_prefix_and_the_system_roots_is_bound_itself`.
- [x] Stdlib takeover: a folder linked at `<ancestor>/lib` holding `python3XY.zip` or an `os.py`
      is never used as the helper's standard library (the planted boot marker never prints and
      the confined run succeeds), in both layouts. Evidence:
      `test_real_a_linked_folder_at_lib_cannot_supply_the_helpers_stdlib[zip]` and `[os]`.
- [x] Real: the shipped fork interpreter can confine (skipped only where the fork venv is
      absent). Evidence: `test_real_the_shipped_fork_interpreter_can_confine`; and the shipped
      check above (`None /usr/bin/python3.12`).

### Seccomp filter on the key calls (fix F2; `landlock_exec.seccomp_program`, `install_key_filter`)

- [x] The program for each arch: `add_key`, `request_key` and `keyctl` answer `EPERM`, every
      other call is allowed, another architecture is killed, and on x86_64 an x32 call is
      killed. A machine without numbers is refused. Evidence:
      `test_code_confine_seccomp.py::test_the_program_blocks_the_key_calls_and_nothing_else`
      (both arches), `test_x32_calls_are_killed_on_x86_64`,
      `test_a_machine_without_numbers_is_refused`.
- [x] The filter goes in after the keyring join and right before the exec; a filter that cannot be
      installed refuses the exec; an approved (unconfined) run installs none. Evidence:
      `test_the_filter_goes_in_after_the_keyring_and_right_before_the_exec`,
      `test_a_filter_that_cannot_be_installed_refuses_the_exec`,
      `test_an_approved_run_installs_no_filter`.
- [x] Real: a confined command cannot use the key calls; a confined run has the filter and an
      approved one has none. Evidence: `test_code_confine_seccomp.py::test_real_a_confined_command_cannot_use_the_key_calls`,
      `test_real_a_confined_run_has_a_filter_and_an_approved_one_has_none`.

### Status marker: a confined run that never starts its program (fix F7; `landlock_exec._exec`, `execute._program_started`)

- [x] The helper writes `x` once, just before the exec, and `n` after a failed exec; the parent
      reads the pipe after the child is reaped. No `x`, or `x` then `n`, is `UNAVAILABLE`, with
      the first stderr line of bubblewrap or the helper logged once on the server. Evidence:
      `test_code_confine.py::test_a_confined_run_that_never_started_its_program_is_a_refusal`,
      `test_real_a_failure_before_the_program_is_a_refusal`,
      `test_code_landlock.py::test_the_status_pipe_gets_one_marker_just_before_the_exec`,
      `test_a_failed_exec_adds_a_second_marker`, `test_a_refusal_before_the_exec_writes_no_marker`.
- [x] A program that starts keeps its own exit code, including 1, 126 and 127; a timeout after
      the marker is an ordinary timeout. Evidence: `test_real_a_program_exiting_1_126_or_127_keeps_its_exit_code`,
      `test_a_program_that_started_keeps_its_own_exit_code`,
      `test_a_timeout_after_the_marker_is_an_ordinary_timeout`.
- [x] Only a confined run gets a status pipe, and the pipe is closed after every run. Evidence:
      `test_only_a_confined_run_gets_a_status_pipe`, `test_the_status_pipe_is_closed_after_every_run`.

### Availability (`solus/confine.py`, `solus/arduino_process.py`)

- [x] Linux only. `/usr/bin/bwrap` must be a regular, root-owned, executable file nobody else
      can write (`trusted_bwrap`, the Arduino path's rule), and a smoke run of the real argv
      (`/usr/bin/true`) must succeed. The answer is cached for the server's lifetime and
      logged once; a failed smoke run logs the first line of bubblewrap's stderr once.
      Evidence: `test_a_missing_bwrap_makes_confinement_unavailable`,
      `test_a_bwrap_the_user_could_replace_is_not_trusted`,
      `test_a_smoke_run_that_fails_or_hangs_is_unavailable`,
      `test_a_failed_smoke_run_logs_the_first_line_of_bwraps_stderr`,
      `test_the_probe_names_why_confinement_is_unavailable`.

### Runtime folders (`solus/confine.py::exposes_runtime`, `holds_socket`)

- [x] A linked folder that equals or holds `/tmp`, `/var/tmp`, `/run`, `/var/run`, `/dev`,
      `/proc`, `/sys`, `/mnt/wslg` or `/mnt/wsl` (so `/` and `/var` too) is never confined. Evidence: `test_a_folder_that_holds_a_runtime_tree_is_never_confined`
      (parametrised, including the `/mnt/wslg` and `/mnt/wsl` cases; fix F5).
- [x] Nor is one inside `/proc`, `/dev`, `/sys`, `/run`, `/var/run`, `/mnt/wslg` or `/mnt/wsl`.
      Evidence: `test_a_folder_at_around_or_inside_the_session_runtime_directory_is_never_confined`
      (its XDG cases only, see the next item) and the parametrised case above.
- [ ] `$XDG_RUNTIME_DIR` is in both lists but is not in effect. `bin/launch` does not pass the
      variable and `solus/env.allow` does not carry it, so `exposes_runtime` never sees it in
      production. The one test of it sets the variable itself. Residual 9; not fixed in this tree.
- [x] One inside `/tmp` or `/var/tmp` is confined only when no socket or FIFO lies beneath it: an
      lstat walk that follows no link, bounded at 10,000 entries; an unreadable directory, a
      missing folder or the bound reached counts as holding one. Evidence:
      `test_a_temp_folder_that_holds_a_socket_is_never_confined`,
      `test_a_temp_folder_that_holds_a_fifo_is_never_confined` (fix F4),
      `test_the_socket_walk_fails_closed`, `test_a_folder_outside_the_temp_trees_is_not_walked`.
- [x] For such a folder the plan answers `confinable: false` and a `confine: true` call is
      refused. Evidence: `test_the_plan_refuses_to_confine_a_runtime_folder`.

### Session keyring (`solus/landlock_exec.py`)

- [x] The helper joins a new anonymous session keyring before Landlock and the exec, or refuses
      to exec. The `keyctl` syscall number is known for aarch64 and x86_64 only; any other
      machine, or a 32-bit process, refuses. A confined run always passes the option; an
      approved run never does. Evidence: `test_code_landlock.py::test_the_keyring_flag_leaves_the_session_keyring_before_the_exec`,
      `test_without_the_flag_the_session_keyring_is_kept`,
      `test_a_keyring_that_cannot_be_left_refuses_the_exec`,
      `test_the_keyring_flag_is_first_or_a_usage_error`,
      `test_leaving_the_keyring_is_refused_on_an_unknown_machine`; real:
      `test_code_confine.py::test_real_session_keyring_is_not_the_servers`.

### The Solus API's half (`packages/api`; not re-run in this pass)

- [ ] Only Build's auto branch sets the confinement flag, around its one existing
      `registry.invoke`, and the code tool then sends `confine: true`. Evidence (named tests):
      `packages/api/tests/test_command_auto_run.py::test_a_no_risk_system_exec_runs_in_build_without_parking`,
      `test_command_auto_run_route.py::test_the_runner_streams_the_command_fields_and_feeds_the_outcome_back`.
- [ ] A run approved on a card never carries it. Evidence:
      `test_command_auto_run.py::test_an_approved_exec_never_runs_confined`.
- [ ] A model's `confine` fails the advertised schema before the companion is called, invoked
      directly or replayed after an approval. Evidence:
      `test_command_auto_run.py::test_the_model_can_never_ask_for_confinement`.
- [ ] Build trusts a plan's `program_scope` only when the plan answers exactly `confinable: true`;
      an absent, false or non-boolean answer keeps the card. Evidence:
      `test_command_auto_run.py::test_a_plan_that_cannot_be_confined_parks`,
      `test_command_previews.py::test_a_plan_that_cannot_be_confined_keeps_its_hardware_risk_but_no_scope`.
- [ ] The model-facing result says the command ran sandboxed and what it could not see; it never
      says "no devices" for hardware listings, which read this machine's `/sys` (fix A1). Evidence:
      `test_command_auto_run.py::test_the_model_reads_the_3000_char_outcome_not_the_raw_tails`.
- [ ] A confined run that never started is not reported as sandboxed; its retry parks instead of
      "already attempted" (fixes A2 and F7). Evidence:
      `test_a_confined_run_that_never_started_is_not_reported_as_sandboxed`,
      `test_a_confinement_refusal_lets_the_next_identical_proposal_park`,
      `test_a_plan_changed_refusal_lets_the_next_proposal_park`.
- [ ] Build's note to SOL names no arduino-cli row and says a read-only command runs straight
      away only where the sandbox is available (fix A4). Evidence:
      `test_prompt.py::test_build_mode_says_only_read_only_commands_run_directly_and_scripts_go_through_bash`.
- [ ] Why Build kept a card is logged with identifiers only, and the withheld reason and scope
      come from the same preview (fixes A3 and A5). Evidence:
      `test_command_auto_run.py::test_the_deferral_logs_why_build_kept_the_card`,
      `test_the_log_names_the_reason_of_the_preview_whose_scope_kept_the_card`.

### Independent review and its fix rounds (2026-11-20)

- Run `wf_adb99de9-5a0` over `f27abb41`..`ca47433f`. Four lenses (fork-namespace,
  api-authority, correctness-tests, docs-governance), each finding checked by its own skeptic, and
  one completeness critic over the lenses' output. The critic's findings had no skeptic pass; the
  DNS finding was reproduced by hand before its fix.
- Counts: 20 lens findings, of which 17 were confirmed (2 high, 2 medium, 13 low; the two highs
  are one issue reported by two lenses) and 3 were refuted. The critic raised 2 (1 medium, 1 low).
- Fix round 1 (fix specs F1–F6, A1–A4, R1), each fix test-first and security-reviewed again, then
  refixed where the review found a problem. Fork: `c9ff430a`, `0d281663`, `a5286d76`. API:
  `62850f7e`, refixed in `73b9ab6a`. The relay fix R1 is in `livebench/` and is outside this section.
- Fix round 2 (F7, A5), found by the fix review of round 1: `5e8a6caa`, `460505a9` (fork),
  `003b1a96`, `e9742f0a` (API).

Each confirmed or critic finding, and its disposition:

- fork-namespace, high (confirmed): the shipped `--copies` interpreter was never visible inside
  the namespace, so confinement never became available on the shipped layout. Fixed: `c9ff430a`
  (the base interpreter under a system root; `pyvenv.cfg` beside a copy) and `0d281663` (the copy
  bound when outside the system roots and its prefix). The smoke failure now logs its first stderr
  line. Tests: the interpreter tests and the shipped check above.
- fork-namespace, medium, confirmed low: a working directory outside the linked folder was bound
  unchecked, a swap race that could bind HOME. Fixed: `a5286d76` (F3).
- fork-namespace, low: `/sys` shows the host's cgroup tree and network interfaces. Residual 8.
- fork-namespace, low: the `$XDG_RUNTIME_DIR` refusal never fires in production. Residual 9.
- fork-namespace, low: a FIFO in a `/tmp` folder can be written from inside. Fixed: `a5286d76`
  (F4).
- api-authority, medium, confirmed low: the result text said "no devices", but `lsusb`, `lsblk`
  and `lscpu` read the host's `/sys`. Fixed: `62850f7e` (A1).
- api-authority, medium, confirmed low: the `docs/api/hardware.md` §4 rollout gate omits the
  API-version condition. Docs, owned outside this file; corrected in the docs on 2026-11-20 (not re-reviewed).
- api-authority, low: a confined auto-run that never started was reported as "ran … sandboxed",
  and its retry was "already attempted". Fixed: `62850f7e` (A2), with `5e8a6caa` and `460505a9`
  (F7) on the fork side.
- api-authority, low, refuted: the CI README omits cross-job persistence. No change.
- api-authority, low: nothing logged why Build kept the card. Fixed: `62850f7e` (A3), `003b1a96`
  and `e9742f0a` (A5, the withheld reason and scope).
- correctness-tests, medium, refuted: no real-sandbox test of network or PID isolation. No
  change; this section claims no such test.
- correctness-tests, low, refuted: `SOLUS_REQUIRE_SANDBOX=1` does not turn the keyring and ROS
  skips into failures. No change.
- docs-governance, high (confirmed): the same issue as the fork-namespace high above.
- docs-governance, medium, confirmed: §3.1 of `docs/api/code-command-execution.md` states the
  HOME and interpreter-prefix rule backwards. Docs, owned outside this file; corrected in the docs on 2026-11-20 (not re-reviewed).
- docs-governance, medium, confirmed: the documented `$XDG_RUNTIME_DIR` rule does nothing in the
  shipped server, and its evidence test sets the variable itself. Residual 9.
- docs-governance, low, confirmed: this draft's evidence block was stale and mislabelled its
  skips. Fixed: this section is rewritten.
- docs-governance, low, confirmed: §3.1 cites `hardware.md` for the version-skew gate, which it
  does not state. Docs, owned outside this file; corrected in the docs on 2026-11-20 (not re-reviewed).
- docs-governance, low, confirmed: SOL's Build prompt named `arduino-cli board list` as running
  straight away. Fixed: `62850f7e` (A4).
- docs-governance, low, confirmed: the ADR-031 amendments say things that are no longer true.
  Fixed in `DECISIONS.md` by the 2026-11-20 amendment (`f171e7db`, approved in-chat), which
  narrows the 2026-11-18 and 2026-11-19 rules. Those paragraphs are not edited.
- docs-governance, low, confirmed: the completion report's §4 still lists `arduino-cli` rows.
  Docs, owned outside this file; corrected in the docs on 2026-11-20 (not re-reviewed).
- critic, medium: a confined run could still reach the host's DNS through a `request_key`
  upcall, which runs keyutils' helper as root in the host's namespaces. Reproduced, then fixed:
  `0d281663` (F2), the seccomp filter. Residual 4 covers what the filter does not filter.
- critic, low: the test cited as proving `confine` is accepted over the MCP wire never went over
  the wire. Fixed: `a5286d76` (F6).

Observations from the review that this pass did not reproduce: on this host, bubblewrap run from
an unconfined AppArmor label fails at loopback setup (`Failed RTM_NEWADDR: Operation not
permitted`), so confinement stays unavailable and fails closed. The review reports that the
workstation tests pass only under the `vscode` label the shell runs in. The live step must check
which label the product's code server gets.

### Superseded lines of earlier entries

- 2026-11-18, residual 2: "the structural fix (the helper hides them in a mount namespace)
  is not built and not in SOLUSDEV-326 P5": built in this tree for Build auto-run only. An
  approved command reaches the user-session sockets as before.
- 2026-11-18, residual 10: "both gaps stay open until the Bubblewrap ticket of residual 2
  lands": for Build auto-run, a device swapped in after the check is not in the namespace's
  `/dev`, and HOME is empty. An approved command keeps both gaps.
- 2026-11-18, Authority: "the second is not built" (the `docs/api/hardware.md` gap, now
  titled "Build auto-run and serial ports"): built in this tree.

### Residual risks for the reviewers

`docs/api/code-command-execution.md` §3.1 ("What it does not close") is the full list. The
ones a reviewer should weigh first:

1. Only Build auto-run is confined. Approved runs, `process_start`, `profile_capture`,
   `create_environment`, `install`, `run`, `test` and the five ROS 2 reads run as before.
2. The folder is bound by path. A process already running unconfined as the user could swap
   it between the check and the mount; it could read anything itself. A descriptor bind
   needs bubblewrap ≥ 0.8, which Ubuntu 22.04 and JetPack 6 lack.
3. A unix socket inside an ordinary project folder (not in `/tmp` or `/var/tmp`) is bound
   with it and stays connectable. Such folders are not walked. No read-only-list program
   connects to a socket.
4. The key calls are filtered, `/proc/keys` is not. The ids, types and descriptions of the user's
   keys stay visible through `/proc/keys` (measured 2026-11-20: six lines inside a confined run,
   five on the host; the extra one is the run's own new keyring). The only seccomp filter is the
   keyring one: `add_key`, `request_key` and `keyctl` answer `EPERM` inside a confined run, so
   `keyctl describe` and a read of the old keyring's id are refused. No other call is filtered. An
   approved run has no filter. A user namespace exposes more kernel surface to the read-only-list
   programs.
5. Some programs answer for the namespace, not the machine: `ps` shows only the command,
   `id` no supplementary groups, `df` and `lsblk` the namespace's mounts; `pip` misses
   `--user` packages and `arduino-cli` cannot use `~/.arduino15`. Decided 2026-11-20 (user,
   D1, D2, D4): `ps`, `id` and every `arduino-cli` row left the read-only list
   (`docs/api/code-command-execution.md` §10.1) and keep their card; `df`, `lsblk` and `pip`
   stay, home stays empty, and the result the model reads says the run was sandboxed and what
   it could not see.
6. Where the fork cannot confine (macOS, no trusted `/usr/bin/bwrap`, a failed smoke run, a
   runtime folder), Build auto-run of `code.exec` is off and every command keeps its card.
   A linked folder under `/run` (removable media under `/run/media`, for one) is among them.
   Confirmed 2026-11-20 for macOS (user, D5); a macOS sandbox for auto-run is a follow-up,
   not filed in any tracker.
7. Version skew: a Solus API older than this change never sends `confine` and auto-runs
   unconfined as before. The API release is the gate (`docs/api/hardware.md` §4).
8. `/sys` is bound read-only as a system root, so a confined command reads the host's cgroup
   tree and network interfaces there (review, fork-namespace, low; not changed here). Hardware
   listings read the host's `/sys` too (A1).
9. `$XDG_RUNTIME_DIR` is not in the server's environment allowlist (`solus/env.allow`), so the
   code that refuses a linked folder under it never sees the variable. `/run/user/$UID` is still
   refused through the `/run` rule; a session runtime directory outside `/run` is not covered.
   Not fixed in this tree.
10. The helper's interpreter: a uv or conda interpreter whose own install tree holds the linked
    folder at `<ancestor>/lib` could still meet the prefix-landmark walk. This is far-fetched and
    predates this change.

### Re-review triggers

Any change to `solus/confine.py` (the flags, the binds, the system roots, the runtime-folder
and socket rules and the walk bound, the smoke run, `confinable`, the interpreter choice in
`_helper_python` and `_binds`, the working-directory rule in `_checked_workdir`), to the
`confine` input or `HIDDEN_ARGS` of `solus/server.py`, to the session-keyring option, the seccomp
program (`seccomp_program`, `install_key_filter`, `KEY_SYSCALLS`, `AUDIT_ARCH`) or the status
marker (`_exec`, `_mark`) of `solus/landlock_exec.py`, to the status pipe in `solus/execute.py`,
or to `arduino_process.trusted_bwrap`.

- [x] Independent review done 2026-11-20 (run `wf_adb99de9-5a0`; findings, fixes and residuals
      in "Independent review" above).
- [ ] Both human reviewers ratify the changed source tree before shipping.
- [ ] Live: one Build auto-run through the product on the user's machine, confined
      (PENDING(live, P10)).
- [ ] CI: `test:sandbox` (user decision D3, 2026-11-20) runs the real-namespace tests with
      `SOLUS_REQUIRE_SANDBOX=1` once the `aws-arm-shell` runner is registered
      (`infrastructure/ci/README.md`); until then they ran on the workstation only.

## 2026-11-21 — SOLUSDEV-326 P6-T12: `code.exec` and `code.process_start` refuse ssh, scp, sftp and the ssh-* helpers (DRAFT, agent verification; awaiting human sign-off)

Append-only. Not human ratification. Both PROVENANCE sign-offs stay void until re-signed.

### Surface

`solus/command_deny.py` (`SSH_PROGRAMS`, `_category`, `_PREFIX_NAMES`) and the cloud mirror
`packages/api/src/solus_api/agent/command_policy.py` (`DENIED_PROGRAMS`, `_SSH_MESSAGE`), commit `7e7c24d3`, merged into the
feature branch as `94f115c2`. Why: Solus reaches robot computers through the hardware host tools (pinned host key,
one card per step, redaction); exec must not offer an unpinned, unredacted second path. Docs: `docs/api/code-command-execution.md` §4.

Tree under review: this directory at `94f115c2` (subtree hashes `solus/` `8ce3c7df`, `tests/` `b625a095`, `bin/` `08bbeaa9`).
Since the 2026-11-20 section's tree (`54d70e41`) the only source change is `solus/command_deny.py`; `tests/` also gained this
task's rows and one corrected docstring in `test_code_confine.py` (`2637582c`). Run on 2026-11-21 on Linux aarch64: the whole
fork suite 2097 passed, 16 skipped; the real-sandbox tests with `SOLUS_REQUIRE_SANDBOX=1` 39 passed, 7 skipped (macOS-only);
the API's command policy, read-only list, auto-run, preview and gate files 1093 passed.

### Checklist (evidence in `tests/`)

- [x] ssh, scp, sftp refused, any spelling of argv[0] (bare, absolute, upper case): `test_code_command_deny.py::test_denied_argv` and `packages/api/tests/test_command_policy.py::test_denied_commands_are_refused_with_a_reason`.
- [x] ssh-keygen, ssh-add, ssh-keyscan, ssh-copy-id and `ssh2` refused by the prefix rule; workspace `./ssh` refused by exact name: same parametrised cases.
- [x] Cloud and fork agree (table cross-check `test_cloud_policy_matches_the_server_deny_table`; behavioural parity corpus includes the new rows).
- [x] Refusal names the host tools: `test_ssh_refusal_names_the_host_tools` (both sides).
- [x] Not over-blocked: `sshfs`, `./ssh_check.sh`, `rsync` still allowed (`test_other_remote_programs_*`); `rsync` keeps `network`/`remote` badges (`test_risks_are_flagged`).
- [ ] Human reviewers ratify the changed `command_deny.py`.

### Residual risks

1. `rsync -e ssh` / `rsync` over an ssh transport still runs (badged `remote`, card-gated): rsync launches ssh itself.
2. Any allowed interpreter (python, node, perl, ruby...) can reach SSH (paramiko, `subprocess`, `net/ssh`), and so can a project script run with `project_scripts`; exec is card-gated and sandboxed, not SSH-proof. Only confined auto-runs see an empty HOME. Card-approved `code.exec` and every `code.process_start` run with the real HOME (it is in `CHILD_ENV_ALLOWLIST`; the sandbox confines writes only), so an interpreter can read the user's `~/.ssh` keys. `SSH_AUTH_SOCK` is withheld (`profiles.SECRET_NAMES`, not in the allowlist).
3. Not in the denied set, so still runnable behind a card: `rsync`, `telnet`, `mosh`, `sshfs`, `sshpass` and `autossh` (both wrap
   ssh), `slogin` (refused by the fork only when it resolves to ssh; the cloud allows it), `dbclient` and `plink`. Each carries the
   cloud's `network` and `remote` badges on its card (`command_risks.py`, `test_risks_are_flagged`; the last six were added with
   this section). `git` over ssh is already denied (`git_push` uses the host's own ssh). Decided 2026-11-21 (user): `sshpass`
   and `autossh` are not denied; they run behind a card with those badges.
4. Name-based: workspace-relative programs match on the exact name only, so a copy of the ssh binary inside the workspace under another name (`cp /usr/bin/ssh ./tool`) runs on both sides (existing property of the table).
5. Parity divergences, fork stricter (fail closed, a card may appear and the plan then refuses it): `./ssh2` (fork strips the version suffix on exact names), `\u00dfh` and `\u017fsh` (fork casefolds, cloud lowercases). Same as the existing `./git2`, `./bash5`.

### Re-review triggers

Any change to `SSH_PROGRAMS`, the ssh category or `_PREFIX_NAMES` in `solus/command_deny.py`, or to the cloud `DENIED_PROGRAMS`.

## 2026-11-21 — SOLUSDEV-326 after the merge of SOLUSDEV-329: a linked folder that holds what the helper runs from is not confinable; both helpers start without `site` (DRAFT, agent verification; awaiting human sign-off)

**DRAFT — agent verification, awaiting human sign-off.** Appended, not rewritten. Scope:
`solus/confine.py`, `solus/sandbox.py` (one argv), `solus/server.py` (two comments),
`tests/test_code_confine.py`, `tests/test_code_sandbox.py`. No tool, argument, allowlist entry,
environment name or launcher line changed. Tree under review: `408fa88d`, subtrees `solus/`
c4573753, `tests/` 75714f58, `bin/` 535770a5 (`bin/` is main's, merged in `73bf2c24`).

### What the merge changed

The 2026-11-19 entry above (SOLUSDEV-329) moved the server's interpreter out of the fork tree: it is
now `<data>/mcp-envs/code/bin/python`, a `venv --copies` copy the companion builds and passes in
`SOLUS_MCP_PYTHON`. The 2026-11-20 confinement entry was written and proved with an interpreter
whose base was a system Python. That no longer holds for every install:

- base under a system root (a distro CPython): `_helper_python()` is that base; nothing the user
  owns is bound;
- base outside the system roots (conda, pyenv, uv, later the Solus-managed Python): the helper runs
  as the app-data copy, and the copy, its `pyvenv.cfg` and the base prefix are bound read-only. All
  three are the user's own files.

A review of the merged tree (a security lens, each finding tested by a skeptic) found two gaps.

1. Nothing refused a linked folder that equals, holds or lies inside those paths, or the helper
   script's directory. An approved run has read-write on the linked folder (`linux_writable`), so
   with such a folder it could rewrite `pyvenv.cfg`'s `home =` line or plant
   `encodings/__init__.py` in the base's standard library. The next confined run's helper would
   start with that code inside the namespace, before it leaves the session keyring and installs
   Landlock and the seccomp filter. Reachable when the linked folder holds the env or the base: the
   dev override `SOLUS_COMPANION_MCP_ENVS_ROOT=<worktree>/.mcp-envs`, `XDG_DATA_HOME` inside a
   project, or a person linking `~/.local/share` or their conda folder.
2. The helper started with `-I` only. `-I` does not imply `-S`: `site` ran and read every `.pth`
   file and `sitecustomize` in `<sys.prefix>/lib/pythonX.Y/site-packages`. A linked folder inside
   the env holds none of the paths of gap 1 but could plant one (measured by the skeptic: a planted
   `.pth` printed before the helper's first line).

### The change

- `confine._helper_paths()` lists what the helper runs from: the script, and for an interpreter
  outside the system roots the base prefix, the copy and `pyvenv.cfg`. `_binds` binds from it and
  `exposes_runtime` checks against it, so the two cannot drift.
- `exposes_runtime` (asked by `confinable`, `namespace_argv` and the working-directory check) also
  answers true when the folder's real path equals, holds or lies inside any of those paths or the
  script's directory. The plan answers `confinable: false`; a `confine: true` call is refused with
  `UNAVAILABLE`. Nothing runs unconfined instead.
- Both helpers start with `-I -S`: `confine._argv` (confined runs) and `sandbox.wrap` (approved
  runs). `landlock_exec.py` imports only the standard library.

### Evidence

Hermetic, `tests/test_code_confine.py` (86 passed, 2 skipped; five of the new tests failed before
the change):

- `test_a_folder_that_holds_or_is_the_user_env_or_base_is_not_confinable` (the control first)
- `test_a_folder_that_holds_or_lies_in_the_helper_scripts_directory_is_not_confinable[system]`, `[user]`
- `test_a_confined_call_on_such_a_folder_is_refused_and_nothing_runs`
- `test_a_symlink_does_not_get_around_it`
- `test_an_app_data_env_over_a_user_base_binds_the_base_the_copy_and_its_cfg`
- `test_the_helper_starts_without_site_so_the_envs_pth_files_never_run`
- `tests/test_code_sandbox.py::test_linux_wrap_runs_the_isolated_helper_over_existing_writable_paths`
  (the approved-run helper's argv, `-I -S`)

Real, on the review machine (aarch64, Ubuntu 24.04, bubblewrap, Landlock ABI 8), against two envs
built by the companion's own CLI (`runtime provision --fork code --python <base> --envs-root
<scratch>`), one from `/usr/bin/python3.12`, one from a conda CPython 3.12 under the home folder:

- `SOLUS_TEST_CODE_PYTHON=<env>/bin/python pytest -m real_sandbox tests/test_code_confine.py -k
  shipped`: system base 1 passed, 1 skipped (the second test needs a base outside the system
  roots); conda base 2 passed.
- Through `bin/launch` with `SOLUS_MCP_PYTHON` set, one MCP session each: `plan` for `ls` answers
  `confinable: true` and `exec` with `confine: true` runs in the namespace (pid 2, exit 0); an
  approved `exec` runs under the `-I -S` helper (exit 0); with the conda-based env and a linked
  folder that holds the env, the confined plan and call are refused ("confinement unavailable").
- Whole fork suite 2,114 passed, 19 skipped; `-m real_sandbox` with `SOLUS_REQUIRE_SANDBOX=1`
  38 passed, 9 skipped (macOS-only, and the two shipped-interpreter tests without
  `SOLUS_TEST_CODE_PYTHON`).

### Residual risks

1. **Approved runs, a linked folder that holds the fork's environment or tree.** An approved run
   may write anywhere in the linked folder. When that folder holds `<data>/mcp-envs/code` (or, in
   development, the checkout that holds the fork), it can replace the server's own interpreter or
   packages, and the SERVER then starts from them unsandboxed. This entry closes it for confined
   runs and for the helper's start; it does not make such a folder refuse approved runs. The class
   is older than this change (a linked Solus checkout); the app-data location makes it reachable in
   a shipped install only when the person links a folder that holds app-data. A check in the
   companion's `_fork_interpreter`, or in `solus/workspace.py`, that refuses a linked folder which
   holds or lies inside the envs root would close it. Not done here: for the humans to decide.
2. `_in_system` trusts `SYSTEM_ROOTS` by path. A base under `/opt` that the user owns (a user-owned
   `/opt/conda`) counts as system: the helper runs from it with no interpreter check, and a linked
   folder that holds it stays confinable.
3. A symlink swapped by an unconfined approved process between the check and the bind is the race
   the 2026-11-20 entry already records for the folder bind.
4. CI builds no app-data env, so the two real tests skip there; the hermetic tests carry the rule.
5. The managed Python (`<data>/mcp-python`) cannot be installed yet (its manifest is a
   placeholder); when it can, it is a base outside the system roots and falls under this rule.

### Notes on earlier entries

- 2026-11-20, "The shipped-interpreter check, run as `bin/launch` runs the server": the recipe uses
  `<fork>/.venv/bin/python3`. `bin/launch` no longer uses that path (2026-11-19 entry). The shipped
  interpreter is `<data>/mcp-envs/code/bin/python`; the recipe above replaces it.
- 2026-11-21 (P6-T12), "Tree under review": the subtree hashes there are from `94f115c2`, before
  the merge of origin/main `d61dff41`. `solus/` changed only by this entry; `bin/` and `tests/`
  also by the merge.

### Re-review triggers

Any change to `_helper_paths`, `_helper_python`, `_binds`, `exposes_runtime` or the helper argv in
`solus/confine.py`; to the helper argv in `solus/sandbox.wrap`; to what `landlock_exec.py` imports
(anything outside the standard library breaks `-S`); to `SYSTEM_ROOTS`; or to how the companion
builds or locates the fork's environment.

### Sign-off

None. Pending re-review by both developers (record the result in PROVENANCE.md).

### Addendum, 2026-11-21: the final review of this entry (DRAFT, agent verification; awaiting human sign-off)

A final independent security review of `408fa88d`, each finding tested by a skeptic, left three
points standing. `5c888073` closes them. Tree under review now: `5c888073`, subtrees `solus/`
f5cc2b99, `tests/` 7c969799, `bin/` 535770a5.

1. **A third start of the helper.** `git_execution.py` (the three writing runs of `git_commit`)
   still started `landlock_exec.py` with `-I` only, so the statement above that "both helpers
   start with `-I -S`" missed one. `sandbox.helper_argv(python)` now builds the helper's start
   for all three places. `tests/test_code_sandbox.py::test_every_helper_start_is_built_in_one_place_without_site`
   fails if a file under `solus/` builds it by hand, and
   `tests/test_code_git_window.py::test_the_commit_s_three_writing_runs_alone_are_confined_to_the_linked_folder`
   asserts the Git argv.
2. **Two more ways to supply the helper's standard library** (interpreter outside the system
   roots; `confine._supplies_stdlib`). A copy without its `pyvenv.cfg` looks in every ancestor of
   the copy, so no folder is confinable then (the companion never builds that layout; a damaged
   env could be one). And CPython looks for `lib/pythonXY.zip` in every ancestor of the base's
   bin directory before it looks anywhere else (measured by the skeptic), so a folder that is
   such a `lib` folder is not confinable. A folder inside one cannot make that file; a folder
   that holds one holds the base and was refused already. This also narrows residual 10 of the
   2026-11-20 entry (the landmark walk). Tests:
   `test_a_copy_without_its_pyvenv_cfg_cannot_confine_any_folder`,
   `test_the_lib_folder_above_a_user_base_is_not_confinable` (both failed before the change).
3. **Wording.** Section 3.1 of the plan and the `exposes_runtime` docstring said "the run gets
   write access to the linked folder". A confined run cannot write it; the writer is an approved
   run. Both now say so.

Results after `5c888073`: `tests/test_code_confine.py` 88 passed, 2 skipped; whole fork suite
2,117 passed, 19 skipped; `-m real_sandbox` with `SOLUS_REQUIRE_SANDBOX=1` 38 passed, 9 skipped;
the two shipped-interpreter tests against both provisioned envs (system base: 1 passed, 1
skipped; conda base: 2 passed); through `bin/launch`, both envs answer `confinable: true` for an
ordinary folder and run a confined and an approved `ls`.

Residual risks 1 to 5 above stand. Added:

6. With `-S` on every helper start, a `.pth` file planted in the env's site-packages no longer
   runs in a helper. The SERVER still reads it at its next start (residual 1).
7. `_supplies_stdlib` refuses the exact `lib` folder of each ancestor. It does not refuse a
   folder elsewhere that an approved run could turn into one by renaming, because no approved run
   can rename outside its own folder.

Re-review triggers, added: `sandbox.helper_argv` and every caller; `confine._supplies_stdlib`.

Sign-off: none. Pending re-review by both developers (record the result in PROVENANCE.md).

Note, 2026-11-21 (appended): the checklist item "CI: `test:sandbox` ... once the `aws-arm-shell`
runner is registered" in the 2026-11-21 P6-T12 section no longer applies. At the user's request
both `test:python` and `test:sandbox` left CI before that runner was registered. The local stop
gate (`.claude/hooks/stop_validation_gate.sh`, changed by the user) now sets
`SOLUS_REQUIRE_SANDBOX=1` on Linux when a session changed the code fork, so the real-sandbox tests
fail there instead of skipping. This is weaker than a CI job: it runs only in agent sessions, only
on Linux, and it does not block a push or a merge. `tests/sandbox_fixture.py` changed in its
docstring only.
