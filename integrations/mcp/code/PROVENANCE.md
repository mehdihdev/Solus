# Provenance — `code`

> Filled from `integrations/mcp/PROVENANCE.template.md` (SOLUSDEV-250). This server is
> **Solus-authored, no upstream, no vendored tree; license MIT (Solus)**. The template's
> upstream fields are answered honestly below rather than dropped, so the reviewer sees the same
> sections on every fork. An unfilled field voids the sign-offs below.

## Identity

- **Server name:** `code` — equals this directory's name and the `server:` field of
  `allowlist.yaml` (`^[a-z][a-z0-9_]{0,31}$`). Composed tool names: `code.probe_environment`,
  `code.plan`, `code.create_environment`, `code.install`, `code.run`, `code.test`, the `code.git_*`
  tools, the `code.arduino_*` tools (`arduino_probe`, `arduino_prepare`, `arduino_compile`,
  `arduino_upload` and, since SOLUSDEV-326, `arduino_read_chip`), (SOLUSDEV-317) `code.exec`,
  `code.process_start`, `code.process_stop`, `code.process_status`, `code.process_input`,
  `code.profile_capture`, `code.profile_list`, `code.profile_delete`, (SOLUSDEV-321)
  `code.ros2_nodes`, `code.ros2_topics`, and (SOLUSDEV-326) `code.ros2_node_info`,
  `code.ros2_param_get`, `code.ros2_topic_echo`.
- **Spec location:** none — like `local`, the server is not in `MCP_SERVER_CATALOG`
  (`packages/api/src/solus_api/agent/tools/mcp_servers.py`); the cloud reaches it through the
  bridge's `code.*` dispatch (`docs/api/code-environment.md` §4/§5).

## Upstream

- **Repository:** none — Solus-authored, no upstream, no vendored tree. Every file under
  `solus/`, `bin/`, and `tests/` is Solus code.
- **Commit SHA:** n/a (no upstream).
- **Tag / version:** n/a.
- **Fork date:** n/a — authored 2026-09-07 (SOLUSDEV-250).
- **Vendored tree hash:** n/a — there is no `upstream/` or `vendor/`. The reviewed unit is this
  directory itself: reviewers pin `git rev-parse HEAD:integrations/mcp/code` at review time on
  the sign-off lines below, and any later commit touching this directory is a re-review.

## License

- **SPDX:** `MIT` — Solus-authored code under the repository's license; nothing third-party
  ships from this directory (the runtime dependency closure in `requirements.lock.txt` is
  `mcp` and its transitive dependencies, all MIT/BSD/Apache-2.0, materialized at install time,
  never vendored).
- **LICENSE file:** n/a (no upstream tree to retain).
- **NOTICE (Apache-2.0 only):** n/a.
- **Copyright:** Solus, on every file under `solus/`, `bin/`, and `tests/`.

## Local modifications

No `upstream/` exists, so there are no in-tree edits to log. Solus-authored files need no rows.

| Date       | File(s)                                                                                                                                                                                                                                                                                                                                                                                                                               | What & why                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                | Author                  |
| ---------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------- |
| 2026-10-18 | `solus/` (new: `command_deny.py`, `command_plan.py`, `sandbox.py`, `git_guard.py`, `landlock_exec.py`, `profiles.py`, `processes.py`, `process_os.py`; changed: `plan.py`, `execute.py`, `server.py`, `roster.py`), `allowlist.yaml` (human-approved entries)                                                                                                                                                                         | SOLUSDEV-317: sandboxed, confirmed command execution, long-running processes and environment profiles. Solus-authored (no upstream); recorded because it voids the sign-offs below.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       | agent (SOLUSDEV-317)    |
| 2026-11-18 | `solus/` (new: `arduino_chip.py`, `arduino_head.py`, `ros2_env.py`; changed: `arduino_upload.py`, `arduino_compile.py`, `arduino_process.py`, `arduino_manifest.py`, `arduino_install.py`, `sandbox.py`, `landlock_exec.py`, `command_plan.py`, `command_deny.py`, `plan.py`, `execute.py`, `probe.py`, `git_execution.py`, `git_operations.py`, `ros2_reads.py`, `server.py`, `roster.py`), `allowlist.yaml` (user-ratified entries) | SOLUSDEV-326 P5: upload execution behind the Solus API's single-use ownership token; the two Nano board profiles; the gated `arduino_read_chip` and its readback store; avrdude pinned by its own digest and run only from a sealed image; serial device nodes no longer writable by sandboxed commands, and device ioctls refused on Landlock ABI >= 5; a command whose arguments or applied profile lead to a device, a FIFO, a socket or anything under `/dev` or `/proc` is planned `program_scope: "device"`; a command with an argument that exists and resolves outside the linked folder is planned `"outside"`; a program under the user's home, or that the user can write or owns, is planned `"user"`, not `"system"`; `[program, --version]` and `[program, --help]` run from an empty private directory with the version-selector variables removed, and the ungated environment probe runs the same way, starts no program the user controls, reads such a conda's environment names and such a python's or `uv`'s version from files, and runs `--version` for one only on the strict `check_versions` input of the person's own Check versions request; `run0` is denied; the three ungated reads `ros2_node_info`, `ros2_param_get` and `ros2_topic_echo`, and one middleware environment rule, `--no-daemon` and an empty private directory for all five ROS 2 reads; every Git run reads a validated private copy of the repository's configuration under fixed options that outrank it and inspects no nested repository, and reads attributes from the null tree of the repository's object format; the confirmed commit is built with `write-tree`, `commit-tree` and `update-ref` (on Linux each confined to the linked folder) and read back, from objects hashed against their ids, before the branch moves; the chip read and the flash card's Commit row read HEAD's sketch from objects hashed the same way and compare by content; a chip read calls its working copy uncommitted only when HEAD was read and differs from it. Solus-authored (no upstream); recorded because it voids the sign-offs below. | agent (SOLUSDEV-326)    |
| 2026-11-19 | `bin/launch`, `bin/launch.cmd` (new)                                                                                                                                                                                                                                                                                                                                                                                                  | SOLUSDEV-329 (ADR-031 amendment 2026-11-19): the launcher takes its interpreter only from `SOLUS_MCP_PYTHON` (absolute + executable, exit 78 otherwise) instead of the in-tree `.venv`; new Windows twin `bin/launch.cmd` with the same guard, the `SOLUS_MCP_WORKSPACE` refusal and a system-directories-only PATH pin. Not an `upstream/` edit; recorded because a launcher change is a re-review trigger — the sign-offs below are void until both developers re-review (SECURITY_REVIEW.md §2026-11-19).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              | agent (SOLUSDEV-329 T3) |
| 2026-11-20 | `solus/` (new: `confine.py`; changed: `arduino_process.py`, `command_plan.py`, `execute.py`, `landlock_exec.py`, `plan.py`, `server.py`)                                                                                                                                                                                                                                                                                              | SOLUSDEV-326 Build auto-run confinement: an `exec` with the strict input `confine: true` (sent only by Build's auto branch, never advertised) runs in a Bubblewrap namespace (a minimal `/dev`, no network, an empty HOME and `/tmp`, no `/run`, the linked folder read-only) around the Landlock helper, which first leaves the session keyring for a new anonymous one; `plan` answers `confinable` for `exec`, and a `confine: true` call it cannot confine is refused, never run unconfined; a linked folder that holds or lies in a runtime tree, or lies in `/tmp` or `/var/tmp` and holds a socket, is never confined; the Arduino path's check of `/usr/bin/bwrap` is shared unchanged. Review fixes of the same day (independent review and two fix rounds, `SECURITY_REVIEW.md §2026-11-20`): the helper runs under the interpreter the server ships (the system base interpreter when there is one, otherwise the interpreter with its prefix or copy bound, `confine.py`); the helper installs a seccomp filter that fails `add_key`, `request_key` and `keyctl` with EPERM before the exec (`landlock_exec.py`); a confined run writes a status marker, and one that fails before its program starts is a refusal (`landlock_exec.py`, `execute.py`); the working directory outside the linked folder must be the private info-only directory (`confine.py`); `/mnt/wslg` and `/mnt/wsl` are runtime trees, and a FIFO counts as a socket in `/tmp` (`confine.py`). Solus-authored (no upstream); recorded because it voids the sign-offs below.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             | agent (SOLUSDEV-326)    |
| 2026-11-21 | `solus/command_deny.py`                                                                                                                                                                                                                                                                                                                                                                                                               | SOLUSDEV-326 P6-T12: `SSH_PROGRAMS = {ssh, scp, sftp}` joins the deny categories (`_category`: "ssh — Solus reaches robot computers through the hardware host tools") and `_PREFIX_NAMES`, so `ssh`, `scp`, `sftp` and by the prefix rule `ssh-keygen`, `ssh-add`, `ssh-keyscan`, `ssh-copy-id` are refused by `code.exec`/`code.process_start` planning, mirrored by the cloud `DENIED_PROGRAMS` (lockstep tests). `sshfs` is not matched. Solus-authored (no upstream); recorded because it voids the sign-offs below.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  | agent (SOLUSDEV-326)    |
| 2026-11-21 | `solus/confine.py`, `solus/sandbox.py`, `solus/git_execution.py`, `solus/server.py` (comments only); `tests/test_code_confine.py`, `tests/test_code_sandbox.py`, `tests/test_code_git_window.py`, `tests/sandbox_fixture.py` (docstring: the stop gate, not CI, sets `SOLUS_REQUIRE_SANDBOX`)                                                                                                                                         | SOLUSDEV-326, after the merge of origin/main `d61dff41` (SOLUSDEV-329: the server's interpreter is the per-user app-data copy `<data>/mcp-envs/code/bin/python`). A linked folder that equals, holds or lies inside what the confinement helper runs from (its script's directory and, for an interpreter outside the system roots, that interpreter, its `pyvenv.cfg` and its base prefix) is not confinable: `exposes_runtime` answers true, the plan says `confinable: false` and a confined call is refused. For such an interpreter, a copy without its `pyvenv.cfg` confines no folder, and the `lib` folder of an ancestor of the base is not confinable (`_supplies_stdlib`). Every start of the Landlock helper (approved runs, confined runs, Git operations) is built by `sandbox.helper_argv` with `-I -S`, so no `.pth` file or `sitecustomize` from the env's site-packages runs before Landlock is applied. The shipped-interpreter proof takes its interpreter from `SOLUS_TEST_CODE_PYTHON`. No tool, argument, allowlist entry or environment name changed. Subtrees at `5c888073`: `solus/` f5cc2b99, `tests/` 7c969799, `bin/` 535770a5 (`bin/` is main's, from the merge). Review: `SECURITY_REVIEW.md`, second 2026-11-21 section and its addendum (DRAFT).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         | agent (SOLUSDEV-326)    |

Install-time note: `bin/launch` (and `bin/launch.cmd` on Windows) execs ONLY the interpreter
the companion passes in `SOLUS_MCP_PYTHON` — exit 78 when it is unset, empty, relative or
not executable; never a PATH lookup, never an in-tree fallback. The fork env is NOT in this
tree: it is a per-user virtualenv in the Solus app-data `mcp-envs/code/` directory, built at
setup time by Solus (Settings → Python for local tools) or by `make mcp-forks` for developers,
from `requirements.lock.txt` with `--require-hashes`. The companion launches the fork only
after checking the interpreter resolves inside `mcp-envs/`, the directory is owner-only and the
env stamp matches this lockfile (ADR-031 amendment 2026-11-19). The launchers perform zero
network I/O and no installs. The installs the server performs LATER, on
confirmation, act on the USER's workspace venv (ADR-031 amendment 2026-09-07) — never on this
one.

## Exposed tools

- **Allowlist:** `./allowlist.yaml` — authoritative; per-tool `requires_confirmation` lives THERE.
  DRAFT until human-ratified at the MR (integrations/mcp/CLAUDE.md rule 2).
- **Exposed / upstream total:** `29 / 29` — there is no upstream surface to trim; the server
  registers exactly the twenty-nine allowlisted tools (`solus/roster.py`, pinned by
  `tests/test_code_allowlist_shape.py` and `tests/test_code_server.py`).
- **Allowlist additions, flagged for ratification (2026-10-29, SOLUSDEV-321 P6):** `ros2_nodes`
  and `ros2_topics` (`solus/ros2_reads.py`), two unconfirmed reads of the live ROS 2 graph. Each
  runs ONE fixed argv (`ros2 node list --no-daemon --spin-time 2`, `ros2 topic list --no-daemon
-t`) through the same planner, OS sandbox and executor as `exec`, with `ros2` resolved only
  through the captured profile the call names, and only when `command_plan.program_scope` judges
  that profile SYSTEM scope over all its search-path variables: a workspace overlay is refused
  ("use code.exec", which keeps its card). The commit security reviews of these reads (R136,
  R137) added Python's `PYTHONUSERBASE`, `PYTHONHOME`, `PYTHONPLATLIBDIR`, `PYTHONEXECUTABLE`,
  `PYTHONPYCACHEPREFIX` and `__PYVENV_LAUNCHER__`, the DDS configuration files and libcrypto's
  `OPENSSL_*` to those variables, and made any variable naming a path inside the folder count
  (the judge serves every plan, so this only ever turns a system judgement into a workspace one).
  The reads run from a fresh, empty, private temporary directory as their working directory —
  never the linked folder — while resolution, environment, sandbox and the scope re-judgement
  before spawn stay on the folder, and only once `~/.ros` exists. `--no-daemon` starts no ROS
  daemon, and the executor kills the command's group and every descendant once it exits. Their
  names are grammar-checked and bounded here, re-checked in the cloud (`agent/tools/ros_live.py`),
  and only ever raise existing inferred edges. When a listing's output tail was cut at the
  executor's tail cap, its first line is dropped: a cut tail starts inside a name, and a partial
  name (`/arm/x` from `/robot/arm/x`) would pass the grammar. Adding tools to this allowlist is a re-review
  trigger: the sign-offs below need re-signing against a dated `SECURITY_REVIEW.md` checklist; no
  sign-off line is written here.
- **Allowlist change ratified by the user (SOLUSDEV-326 spec; confirmed at the P5 checkpoint on
  2026-11-17):** "opening the execution path of code.arduino_upload behind an API-issued
  ownership token, and one new code fork entry, code.arduino_read_chip (gated)".
  `arduino_upload` now executes, and only when the call carries a single-use token that the
  Solus API registered with a dry run of the same plan moments before, while its serial owner
  held the port. The fork cannot authenticate who issued the token; it enforces presence,
  single use, a 60 s lifetime, one live token per device (a newer registration replaces the
  older; at most 8 devices) and the binding to a plan it recomputes itself
  (`solus/arduino_upload.py`). `arduino_read_chip` (`solus/arduino_chip.py`) restarts one
  explicitly identified board through its bootloader and reads its signature and flash with a
  digest-pinned avrdude run from a sealed image. It writes nothing to the board and carries no
  token. It compares the application region with offline sandboxed builds of the named sketch:
  its working copy when no compared commit has that content, HEAD, and up to five earlier
  commits (at most seven builds, inside a 300 s deadline). The read is kept read-only under
  `.venv/arduino/readbacks` (at most 64). Both tools reach the board only as the one selected,
  held character device bound into the Bubblewrap sandbox. Adding a tool is a re-review
  trigger: the sign-offs below need re-signing against `SECURITY_REVIEW.md §2026-11-18`; no
  sign-off line is written here.
- **Allowlist additions ratified by the user in-chat (2026-11-18, SOLUSDEV-326 P5):**
  `ros2_node_info`, `ros2_param_get` and `ros2_topic_echo` (`solus/ros2_reads.py`), three more
  unconfirmed reads beside `ros2_nodes` and `ros2_topics`, under the same profile rule: `ros2`
  resolved only through the captured profile the call names, and only when the fork judges
  that plan `"system"` scope. Each runs ONE fixed argv (`ros2 node info <node> --no-daemon`,
  `ros2 param get <node> <parameter> --no-daemon --timeout 5`, and
  `ros2 topic echo <topic> --once --timeout 10 --no-arr --truncate-length 64 --no-daemon`,
  the echo argv as re-ratified on 2026-11-18); only grammar-checked, fully qualified names
  come from input, never an option, and `--filter` is never passed. None of the five reads
  asks or starts a ROS 2 daemon, and each runs from an empty private directory under
  `~/.solus/code-info`. All five reads now share one environment
  rule (`solus/ros2_env.py`): the child never gets the eight middleware configuration
  variables, whatever the profile captured, and `ROS_DOMAIN_ID` / `RMW_IMPLEMENTATION` come
  only from the call's `domain_id` (0-232) and `rmw_implementation` (four known names), which
  the Solus API fills from the project's ROS settings and never takes from the model. The
  answers are bounded, with colour sequences, Fast DDS log lines and control characters
  removed; a parameter named like a secret answers `[REDACTED]`. They are data from the DDS
  network and are fenced and redacted again in the cloud (`agent/tools/ros_live.py`). Adding
  tools is a re-review trigger, as above.
- **Destructive tools:** `create_environment`, `install`, `run`, `test`, `git_commit`, `git_push`,
  `arduino_prepare`, `arduino_compile`, `arduino_upload`, `arduino_read_chip`, `exec`,
  `process_start`, `process_stop`, `process_input`, `profile_capture`, `profile_delete` (all
  `requires_confirmation: true` — they write to, download into, or execute code on the customer
  machine; `run`/`test` are declared interpreter tools per the security template §5).
  `probe_environment`, `plan`, `git_status`, `git_log`, `git_diff` and `arduino_probe` are read-only
  (`plan` is pure). Git writes require complete dry-run previews and state checks;
  `docs/api/code-git-development.md` governs the SOLUSDEV-261 extension.
  `docs/api/code-arduino-development.md` governs the pinned, sandboxed compiler for three exact
  board profiles (the Uno and the Nano's two bootloaders), dependency preparation and, since
  SOLUSDEV-326, device access: `arduino_upload` and `arduino_read_chip` each reach exactly one
  selected, held USB serial device, with complete previews. Human
  shipping sign-offs below remain outstanding and are not supplied by agent tests.
  `docs/api/code-command-execution.md` (SOLUSDEV-317, ADR-031 amendment 2026-10-18) governs
  `exec`, the long-running `process_*` tools and environment `profile_*` tools; every
  executing tool now runs in the OS sandbox (`solus/sandbox.py`, `solus/landlock_exec.py`)
  or is refused. Since SOLUSDEV-326 that sandbox grants no serial device node: on Linux none
  is writable, `/dev/tty` is not granted, and on Landlock ABI >= 5 every ioctl on a device a
  command opens is refused; a read-only open, and user-session IPC that starts unsandboxed
  processes, are recorded residuals (`SECURITY_REVIEW.md §2026-11-18`). On macOS no serial
  node is readable or writable. A command whose arguments or applied profile lead to a device
  is planned `program_scope: "device"`, one with an argument that exists and resolves
  outside the linked folder `"outside"`, and a program the user installed or can replace
  `"user"` (`solus/command_plan.py`); the Solus API runs none of them without its card,
  and since the ADR-031 amendments of 2026-11-18 and 2026-11-19 it runs a command without
  a card only from a read-only list and only when every path it names stays inside the
  linked folder. Since the user's decision of 2026-11-19 it runs such a command only
  confined: `exec` takes a strict `confine: true` that `tools/list` never shows, and the
  command then runs in a Bubblewrap namespace (a minimal `/dev`, no network, an empty HOME
  and `/tmp`, no `/run`, the linked folder read-only, a new session keyring) around the
  Landlock helper, or is refused; `plan` answers `confinable` for `exec`
  (`solus/confine.py`, `SECURITY_REVIEW.md §2026-11-20`). `[program, --version]` and
  `[program, --help]` run from an empty private
  directory under `~/.solus/code-info` with the version-selector variables removed
  (`solus/execute.py`). `process_input` sends bounded text or Enter to an interactive
  process SOL started. `probe_environment` needs no confirmation: it reads the version of
  a python or `uv` the user installed from files, and runs `--version` for one (isolated
  the same way) only when the call carries `check_versions: true`, which the Solus API
  sends from the person's own Check versions request and never from SOL
  (`solus/probe.py`). `process_status`, `profile_list` and the five `ros2_*` reads need no
  confirmation and change nothing.

## Update / rebase policy

- **CVE intake:** the CI dependency-audit job (CLAUDE.md §7) against `requirements.lock.txt`
  on every pipeline, plus GitHub Security Advisories on `modelcontextprotocol/python-sdk` (the
  `mcp` package). The Python lock is byte-identical to the `local` fork's below
  the header: one advisory triage covers both. Arduino execution additionally uses
  the CLI and nine vendor archives pinned in `solus/arduino_manifest.py`, the avrdude binary
  pinned there by its own digest and executed only from a sealed image, plus the
  installed Bubblewrap sandbox. Changes to those pins or sandbox assumptions require
  the Arduino API-plan and security re-review; never fetch rolling dependencies.
- **Cadence:** no upstream to diff. A CVE in a pinned dependency → regenerate the lock and
  re-materialize within **14 days**.
- **Rebase procedure:** n/a. Dependency bumps: regenerate `requirements.lock.txt`
  (`uv pip compile --generate-hashes --universal --python-version 3.12` over `mcp==<new>`),
  re-run `tests/test_code_lockfile.py`, re-run the §1 + §8 checklist, both devs re-sign.

## Security review sign-off

Both lines required before the server ships, and again after any re-review trigger
("reviewed by both devs" — no self-approval, no single-reviewer shipping). Humans fill these.

- **Reviewer 1:** `<name>` — `<date>` — tree hash reviewed: `<SHA>` — checklist:
  `SECURITY_REVIEW.md §<date>`
- **Reviewer 2:** `<name>` — `<date>` — tree hash reviewed: `<SHA>` — checklist:
  `SECURITY_REVIEW.md §<date>`

## Re-review triggers (any of these voids the sign-offs above)

- Any change to `solus/` or `bin/launch` — the directory tree hash pinned on the sign-off lines
  makes this mechanical.
- Any allowlist **addition**, or any `requires_confirmation` flip **true→false**. (Removals and
  false→true shrink surface: one reviewer suffices.)
- Any change to the declared env allowlist (`solus/env_allowlist.py`, `solus/env.allow`), the
  pinned binary search roots (`solus/execute.py::SEARCH_ROOTS`), or the declared sandbox posture
  (including `solus/sandbox.py::HOME_CACHES`, the macOS profile, `solus/landlock_exec.py`, the
  `solus/command_deny.py` tables, `solus/profiles.py::CAPTURE_SCRIPT` and its filters).
- Any change to the Arduino device posture: the board profile and USB identity tables, the
  ownership-token rules, the sealed-image digests, paths and destination, the read-chip argv,
  comparison bounds or deadlines, the readback store and the runtime layout entry that admits
  it, the device entries of the sandbox posture (Linux writable set, handled Landlock
  rights, macOS profile), or the device-scope and outside-scope rules of
  `solus/command_plan.py` and the scope re-check in `solus/execute.py`.
- Any change to the `"user"` scope rule or the project-runner tables
  (`solus/command_plan.py`), to the info-only rule (`solus/plan.py::info_only`, the private
  directory and the removed variables in `solus/execute.py`), to what `solus/probe.py`
  starts or reads from disk (the version file sources, the `check_versions` input, the
  capture bounds), or to the ROS 2 reads (`solus/ros2_reads.py`,
  `solus/ros2_env.py`: an argv, a name grammar, the middleware variables, the accepted
  settings, the directory they run from, the answer bounds, the `env_hook` seam).
- Any change to the Git runtime (`solus/git_execution.py`, `solus/git_operations.py`): what
  is copied or linked into the private common directory, the fixed options and
  environment, the attribute source, the nested-repository flag, the accepted
  configuration keys, the confirmed commit's plumbing runs and its readback (the headers,
  the hash-verified change, the full-patch comparison, its bounds), the hash-verified
  object reads the chip read and the flash card use (`solus/arduino_head.py`), which runs
  are confined and what they may write, or which runs are detached into an empty work
  tree or read the private store of hashed objects.
- Any change to Build auto-run confinement (`solus/confine.py`: the Bubblewrap flags and
  binds, the system roots, the runtime-folder and socket rules and the walk bound, the smoke
  run, `confinable`; the `confine` input and `HIDDEN_ARGS` of `solus/server.py`; the
  session-keyring option, the seccomp filter (`seccomp_program`, `install_key_filter`) and the
  status marker of `solus/landlock_exec.py`; the status pipe of `solus/execute.py`, and the working-directory
  rule of `solus/confine.py` (`_checked_workdir`); the interpreter choice and binds, the runtime-tree lists and the FIFO rule
  of `solus/confine.py`; `solus/arduino_process.py::trusted_bwrap`).
- Any dependency added or version-changed in the lockfile.
- A published CVE in any dependency at a version the lockfile pins.
- Shipping a Windows launcher (`bin/launch.cmd`) — a new entrypoint is a new review.
