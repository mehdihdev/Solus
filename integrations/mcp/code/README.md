# `integrations/mcp/code/` — the Solus-authored `code` MCP server

The second Pattern-1 (ADR-031) server with **no upstream**: 100% Solus code, launched by the
bridge companion on the user's machine with `SOLUS_MCP_WORKSPACE` = the folder the user linked
to a project. It is the project's **Code environment** on THIS machine: it probes the
interpreters and the workspace virtualenv, and — under the ADR-031 amendment of 2026-09-07 —
creates the venv, installs packages, runs scripts and tests in the USER's environment, every
command an argument list assembled by Solus code, confirmation-gated with the exact argv on the
approval card, workspace-confined, and bounded.

Authoritative tool contracts: `docs/api/code-command-execution.md` (SOLUSDEV-317: `exec`,
`process_*`, `profile_*`, the sandbox), `docs/api/code-environment.md` §4 and
`docs/api/code-git-development.md` and `docs/api/code-arduino-development.md` (names, arguments, answers,
caps, the never-raises rule). The scan-side half of the feature (dependency parsing) lives in
the `local` fork (`../local`, §3 of the same doc).

## What is in this directory

| Path                    | Contents                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| ----------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `bin/launch`            | The ONLY entrypoint. Fixed argv, `env -i` scrub to the allowlist declared in `solus/env_allowlist.py` (local's set + `VIRTUAL_ENV`), `PATH=/usr/bin:/bin`, interpreter ONLY from `SOLUS_MCP_PYTHON` (exit 78 otherwise), zero network I/O. `bin/launch.cmd` is the Windows twin.                                                                                                                                                                                                                                                                                                                                                                                  |
| `allowlist.yaml`        | `server: code` + 29 tools: 13 reads and 16 confirmation-required actions. Single source of truth for discovery, the cloud ingress gate, and `solus/roster.py`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `solus/`                | The server: `server.py` (FastMCP entry), `workspace.py` (fail-closed root + confinement, verbatim from `local`), `plan.py` (pure argv assembly + validation), `execute.py` (bounded, scrubbed execution), `probe.py`, `roster.py`, `env_allowlist.py`, `env.allow`; SOLUSDEV-317: `command_plan.py` + `command_deny.py` (exec planning and deny table), `sandbox.py` + `git_guard.py` + `landlock_exec.py` (OS sandbox), `confine.py` (Build auto-run namespace), `profiles.py`, `processes.py` + `process_os.py`; Arduino: `arduino_*.py` (manifest, install, toolchain, compile, upload, chip read, sandboxed process); ROS 2: `ros2_reads.py` + `ros2_env.py`. |
| `requirements.lock.txt` | Hash-pinned `mcp` closure — byte-identical below the header to `../local/requirements.lock.txt`. Solus (Settings → Python for local tools) or `make mcp-forks` for developers builds the fork env from it into the per-user app-data `mcp-envs/code/` dir with hash verification (never at launch; ADR-031 amendment 2026-11-19).                                                                                                                                                                                                                                                                                                                                 |
| `PROVENANCE.md`         | Identity, license (MIT, Solus), no-upstream statement, exposed tools, blank sign-offs.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `SECURITY_REVIEW.md`    | DRAFT checklist with pasted evidence — awaiting both human sign-offs.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `tests/`                | Launcher/allowlist/lockfile/provenance law plus unit tests for every module; `uv run pytest integrations/mcp/code -q`. Rootless `test_code_*.py` files (see `tests/code_paths.py` for why).                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |

## Tools

- `probe_environment {}` — `{python, interpreters (≤ 8), venv, conda, uv}`. Interpreters are
  `shutil.which` over `python3`, `python3.12`, `python3.11`, `python3.10`, `python` (deduplicated
  by real path), versions via `[exe, "--version"]` (10 s). The venv is the first of `.venv`,
  `venv`, `env` under the workspace carrying `bin/python` (or `Scripts/python.exe`), reported by
  its relative name. It is never executed: `python_version` is read from `pyvenv.cfg` and
  `packages` from `site-packages/*.dist-info/METADATA` (≤ 300 then `truncated`). `conda` =
  `[conda, env, list, --json]` names (≤ 32); `uv` = `{path, version}`. Any failing probe is
  null/empty. **Isolation:** whatever the probe runs, it runs from an empty private directory
  under `~/.solus`, never the linked folder, with the version-manager selectors removed, and
  unsandboxed (a recorded residual). A program under HOME, or one the user can write, is
  reported by path with no version and is never started; such a conda's env names are read
  from disk.
- `plan {action, args}` — `{argv, cwd: ".", ok, reason}`: the EXACT argv the action would run,
  or the refusal. **Pure** — nothing is executed or created. This is what the approval card
  shows, and what the gated tool then executes (one source of truth).
- `create_environment {path?: ".venv", python?: "3.12"}` — `uv venv --python X <path>` when uv
  is present, else `python3.X -m venv <path>` (refused when neither exists). Refuses an existing
  path, a path outside the workspace, a version not shaped `3.X`.
- `install {packages: [≤ 64], environment?: ".venv"}` —
  `uv pip install --python <env>/bin/python -- <pkgs…>` (uv present) or
  `<env>/bin/python -m pip install -- <pkgs…>`. Each package must be a
  PEP 508 `name[extras][specifier]`: no leading `-`, no `://`, no `/` or `\`, no whitespace,
  ≤ 128 chars. The environment must be an existing venv inside the workspace.
- `run {script, args?: [≤ 32], environment?, timeout_seconds?: ≤ 600}` — `<env>/bin/python
  <script> <args…>`; the script must be a file inside the workspace and may not start with `-`;
  args are the script's own (option-shaped is fine, NUL/newline are not).
- `test {target?: "tests", environment?, timeout_seconds?}` —
  `<env>/bin/python -m pytest -q -- <target>`; the target must exist inside the workspace.

The four environment actions answer `{ok, argv, cwd, exit_code, stdout_tail, stderr_tail, duration_ms,
timed_out, reason}` (+ `path` for `create_environment`); `ok` = exit 0; a refusal is
`{ok: false, exit_code: null, reason, …}` and never reaches the executor.

### Repository tools (SOLUSDEV-261)

`git_status`, `git_log` and `git_diff` observe the linked ordinary repository.
`git_commit` commits only the already staged index; `git_push` sends one exact
commit to one explicitly previewed branch. Both require a complete state-bound
dry-run approval. The commit preview includes the full branch ref and staged patch,
including significant whitespace. Changed branch/index/HEAD or destination refuse.
Git refusals use MCP errors. Post-write verification failures carry `uncertain:true`
and require inspection, never automatic retry. No generic shell or staging tool.

Git's executable and SSH client are pinned to trusted system roots, configuration
and subprocess behavior are restricted, and output/time are bounded. Every Git run
reads the configuration from a validated private copy under `~/.solus/code-info`, never
from `.git` again, and no hook, filter, signature program, lazy fetch or other
transport that a later write into `.git` names is run. Every `status` and `diff` carries
`--ignore-submodules=dirty` on its command line (a `.gitmodules` outranks the configured
default), so no nested repository's working tree is inspected. Every run has
`-c diff.autoRefreshIndex=false`, so no diff rewrites `.git/index`. On Linux the confirmed
commit's three plumbing runs (`write-tree`, `commit-tree`, `update-ref`) each run under the Landlock helper with only the linked folder writable, so a
symlink planted in `.git` after the last check is not written through. Ignore
dependency directories when validating the worktree; validate actual tracked paths
and Git metadata. Unsupported attributes, tracked symlinks, external Git directories
and conflicts are explicit limitations. Production push currently supports existing
native SSH identities for GitHub/GitLab only; it never adds host keys or credentials.
Final results are not an incremental terminal stream. See the API supplement for
exact schemas, constraints and local-versus-live evidence.

## How a command runs (`solus/execute.py`)

- `cwd` = the workspace. Argv paths are **workspace-relative** (`.venv/bin/python`,
  `policy/train.py`) so no absolute machine path crosses the bridge; a system tool is its bare
  name (`uv`, `python3.12`) and is resolved at execution against the PINNED search roots
  (`/usr/bin`, `/bin`, `/usr/local/bin`, `/opt/homebrew/bin`, the documented conda/uv/pipx
  user roots — `SEARCH_ROOTS`), never the inherited PATH. A relative interpreter must live
  inside the workspace (the venv directory is confined; the interpreter file itself may be the
  symlink every venv has).
- Scrubbed child environment: exactly `PATH` (`<env>/bin` + `/usr/bin:/bin`), `HOME`, `LANG`,
  `TMPDIR`, `VIRTUAL_ENV` (= the workspace venv, never the inherited one).
- `start_new_session=True`; a timeout SIGKILLs the whole process group; stdin is closed;
  stdout/stderr are spooled to temp files and tailed to 16 KiB each.
- `install` reaching PyPI is the USER's pip/uv under the amendment; the server itself performs
  zero network I/O at launch.

## Platform notes

- macOS / Linux: as above. Windows: `Scripts/python.exe` layouts are recognised by `plan`, but
  **no `bin/launch.cmd` ships** — the companion refuses the server on Windows until a human
  approves a Windows twin.

## Re-review

There is nothing to re-vendor. Any change to `bin/launch`, the env allowlist, `allowlist.yaml`,
`SEARCH_ROOTS`, or `requirements.lock.txt` voids the sign-offs in `PROVENANCE.md`.

## Arduino

Contract: `docs/api/code-arduino-development.md`.

`arduino_probe` verifies the pinned CLI and frozen dependencies without launching
the CLI. `arduino_prepare` and `arduino_compile` require complete approval previews.
Preparation installs the pinned dependency closure into the owned application runtime;
compilation snapshots a linked sketch and runs offline in Bubblewrap, exposing
only the verified toolchain and isolated job. Successful builds publish verified
immutable artifacts. These three never identify, open or flash attached hardware.

- **Board profiles** (`fqbn`, exactly one of): `arduino:avr:uno`,
  `arduino:avr:nano:cpu=atmega328` (Nano, current bootloader),
  `arduino:avr:nano:cpu=atmega328old` (Nano, old bootloader).
- `arduino_upload {sketch, fqbn, build_id, device_ref, dry_run?, ownership_token?}` — a dry
  run previews the whole plan and writes nothing. It executes only with the API-issued
  single-use ownership token (60 s, one live token per device) that a dry run of the same
  plan registered, bound to the preview fingerprint, `device_ref` and `build_id`. A missing,
  reused or differently bound token refuses. `device_ref` is a `usb:` reference, never a tty
  path. A started failure leaves the device state unknown and is never retried.
- `arduino_read_chip {sketch, fqbn, device_ref, dry_run?}` (gated) — restarts one board
  through its bootloader and reads its signature and flash; nothing is written to the board.
  It names the workspace build the chip runs among the working copy (when no listed commit
  has its content), HEAD and up to five earlier commits that changed the sketch, each
  compiled offline; an unknown build is no match, never a guess. A Nano that does not answer
  is tried once at the other Nano bootloader's speed. Each read is kept read-only under
  `.venv/arduino/readbacks/<uuid>/`, the oldest pruned past 64.
- **Sealed avrdude**: the read runs the digest-verified avrdude from a sealed in-memory copy
  mounted outside every writable path, with one fixed argument list of two read operations.

## Command execution, processes and profiles (SOLUSDEV-317)

Contract: `docs/api/code-command-execution.md`. All confirmation-gated except `process_status`
and `profile_list`.

- `exec {argv, cwd?, environment?, profile?, timeout_seconds?: 1–600 (120)}` — one argument
  list, never a shell. `argv[0]` resolves to an absolute program without the inherited PATH
  (workspace file → absolute in an allowed root → `<env>/bin` → profile PATH →
  `SEARCH_ROOTS`); `solus/command_deny.py` refuses shells, wrappers, elevation, inline code
  and `git`/`git-*` (use the dedicated git tools). Answers the `run` shape plus `sandbox` and
  `git_metadata_changed`; output streams like `run`/`test`.
- `process_start {argv, cwd?, environment?, profile?, name?, max_runtime_seconds?: 60–14400}`,
  `process_stop {process_id}`, `process_status {process_id?, cursor?}` — at most 4 running,
  16 entries kept 30 min, 256 KiB line ring per process; stopped on server exit and
  reaped by start token on the next start; never restarted.
  `process_input {process_id, text, enter?}` sends at most 1024 printable characters to an
  interactive process that is waiting for input.
- `profile_capture {name, setup_file, extends?}`, `profile_list {}`, `profile_delete {name}` —
  a fixed Solus script sources the setup file inside the sandbox; the filtered variables are
  stored in `~/.solus/code-profiles/<workspace key>/` (0600); answers carry names only.
- `plan` answers every action with `sandbox {kind, writable, limitations}`,
  `profile {name, digest}`, `environment` and `program_scope` (§10.1): `device` when an
  argument names a device (checked first), `workspace` when what runs is project code, `user`
  when the program is under HOME or writable by the user, else `system`. The cloud auto-runs
  only `system` reads on the §10.1 list; everything else keeps its card.
- An `exec` plan also answers `confinable` (§3.1), and the cloud auto-runs only a plan that
  says `true`. It sends that `exec` with `confine: true`, an input `tools/list` never shows:
  the command then runs in a Bubblewrap namespace (`confine.py`: a minimal `/dev`, no
  network, an empty HOME and `/tmp`, no `/run`, the linked folder read-only, a new session
  keyring and a seccomp filter that fails `add_key`, `request_key` and `keyctl`) around the Landlock helper, or is refused with `confinement unavailable: the
command was not run`. It never runs unconfined instead.
- An argv of exactly a program and `--version` or `--help` is info-only: it runs from a fresh,
  empty private directory under `~/.solus/code-info`, with every version-manager selector
  (`VIRTUAL_ENV`, `PYENV_VERSION`, `RUSTUP_TOOLCHAIN`, `ASDF_*`, `MISE_*`, …) removed, and the
  plan answers `isolated: true`.

### ROS 2 reads (five, ungated)

`ros2_nodes`, `ros2_topics`, `ros2_node_info`, `ros2_param_get`, `ros2_topic_echo` (§12). Each
runs one fixed argument list with `--no-daemon` through the same planner, sandbox and executor
as `exec`, from a fresh empty directory; input supplies only grammar-checked ROS names. `ros2`
resolves only through the captured profile the call names, and the read runs only when
`program_scope` is `system`: a profile that reaches the linked folder is refused. Answers are
bounded and stripped of control characters; a secret-named parameter answers `[REDACTED]`.

Middleware environment rule (`ros2_env.middleware_env`): the child never gets the middleware
configuration variables (`FASTRTPS_DEFAULT_PROFILES_FILE`, `CYCLONEDDS_URI`,
`ZENOH_SESSION_CONFIG_URI`, …), whatever the profile captured, and `ROS_DOMAIN_ID` /
`RMW_IMPLEMENTATION` come only from the call (the API fills them from the project's ROS
settings), never from the profile or the model.

**Sandbox (every executing tool).** macOS: root-owned `/usr/bin/sandbox-exec` with a constant
profile; Linux: `solus/landlock_exec.py` (Landlock ABI ≥ 1, kind `landlock-abi<N>`). Writes are
limited to the workspace, temp, a few devices and the declared HOME caches; `~/.solus` is
denied, the whole gitdir is read-only on macOS and git metadata changes are detected on Linux.
Leftover descendants (group and snapshotted tree) are killed when a command ends. No sandbox →
refused.

Serial ports: no serial node is ever writable. macOS denies reads and writes of `/dev/cu.*` and
`/dev/tty.*`. Linux never grants `/dev/ttyUSB*`, `/dev/ttyACM*` or `/dev/tty`, and the denial
is by write only: an approved command can still open a port read-only (which resets an
auto-reset board and holds the port), a residual shown on the card's limitations rows. On Landlock ABI ≥ 5 device ioctls on a node opened
inside the sandbox are refused; below 5 the card says they are not.
