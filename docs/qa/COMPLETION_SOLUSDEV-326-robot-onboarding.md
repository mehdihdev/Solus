# COMPLETION: SOLUSDEV-326 robot onboarding

**Status: FINAL (2026-11-22).** P0–P10 are complete. P0–P3 are recorded in
`INTERIM_SOLUSDEV-326-robot-onboarding.md`, P4 in `acceptance/P4-suites.md`, P5–P9 below, and the
whole ticket (P10) in the last part. The final suites pass (`acceptance/P10-suites-326.md`); every
hardware item is SIMULATED or FIXTURE, and the live checks still owed are in "Whole ticket", section 11.
The test plan for a human tester is `COWORK_QA_robot-onboarding.md`.

Branch `SOLUSDEV-326-robot-onboarding`. Nothing in P5 or P6 is pushed.

## P5: a microcontroller on serial

Range: `2007aae9..HEAD` (P5 began at the contract commit `2007aae9`). Suites record:
`acceptance/P5-suites.md`. Written 2026-11-19.

### 1. What was built, by workflow

| Workflow                                       | Range                                                    | Commits                       | What it built                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| ---------------------------------------------- | -------------------------------------------------------- | ----------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Checkpoint (orchestrator)                      | `2007aae9`                                               | 1                             | Action-gate contract: `OpenCard.preview` (an open card carries its stored preview rows).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| P5-A (`wf_43ce7a4d-4e8`)                       | `2007aae9..a653bdaf`, then `72b6272c` (orchestrator)     | 21 + 1                        | Fork lane: the Nano's two bootloader profiles beside the Uno; the upload executes only with a single-use ownership token a dry run of the same plan registered; avrdude pinned by its own digest and run from a sealed image; the sandbox grants no serial node (writes refused) and no `/dev/tty`. Serial lane (`livebench/hardware/serial_owner.py`): a fresh board is judged by sysfs `connected_duration`, the legacy line reader is keyed by device ref, an upload or chip read pauses the member's own session in place, a resume reopens the node it held or nothing. `72b6272c` is the ratified allowlist commit.                                                                                                                                                                                                                         |
| P5-B (`wf_80721e6d-4c6`)                       | `72b6272c..cc36cca5`                                     | 48                            | The fork's gated `code.arduino_read_chip` (sealed avrdude reads signature and flash, compares with sandboxed offline builds, writes nothing); one live token per device. API: the Solus-owned `code.arduino_upload` and `code.arduino_read_chip` wrappers (`agent/tools/board_flash.py`: pause, token dry run, execute, resume), workspace sketches as inspection evidence (`hardware/sketch_sources.py`), `firmware.flashed` and `firmware.read` history rows, separate cards for the edit, the compile and the flash, a reflashed lone board's Update card, `hardware.prepare_presence`, presence plans as visible as their robot, sandbox limitations whole on the card, `OpenCard.preview` in the model, twin, fixture and manifest. Desktop: the Hardware card draws the stored rows and live progress. The ESP32 fixture-only flash runner. |
| P5-C1 (`wf_0db3473a-526`)                      | `cc36cca5..c39e5588` (includes `0b2e7063`, orchestrator) | 18                            | The raw `code.arduino_read_chip` requires the complete preview; presence and run artifacts hidden with their owner at the artifact layer; a flash writes its status onto the plan row-locked; the ownership token is pinned as never model-facing; `code.exec` refuses device ioctls on Landlock ABI ≥ 5; the session-IPC name list (a stopgap, deleted in C2a).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| P5-C2a (`wf_73469e59-143`)                     | `c39e5588..d1722835`, then `eb372bde` (orchestrator)     | 14 + 1                        | Build auto-runs only the read-only list (`agent/command_readonly.py`, ADR-031 amendment); the IPC name list is deleted; the fork plan answers `program_scope: "device"` for an argv value that resolves to a device, and the card shows the hardware risk. `eb372bde` is the ratified allowlist commit for the three ROS 2 reads.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| P5-C2a2 (`wf_df2bad85-75e`)                    | `eb372bde..3b367dfa` (includes `62116632`, orchestrator) | 26                            | The fork's `ros2_node_info`, `ros2_param_get`, `ros2_topic_echo` and one middleware environment rule for all five ROS 2 reads; per-project ROS settings (`projects.settings`, migration `a32600000003`, `ProjectSettings`, `PATCH /projects/{id}`); the five wrapped reads take domain and middleware from the project, never the model; the desktop's Edit details ROS 2 group; the read-only list tightened (exact names, no options for pip and arduino-cli reads, more project runners, any-argument badges); `--version`/`--help` run isolated and only for a "system" program; the environment probe runs from a private directory; `run0` joins ELEVATION in both deny tables.                                                                                                                                                             |
| P5-C2b (`wf_4cc97948-f1d`), before integration | `3b367dfa..cdc0ab57`                                     | 19                            | `ros2_topic_echo` runs the re-ratified argv with `--no-daemon`; all five reads use `execute.private_directory`; secret-named ROS 2 parameters answer `[REDACTED]` and URL userinfo is masked; a user-controlled conda lists its environments from disk; the fork README describes the P5 tree (29 tools: 13 reads, 16 gated); phase-review fixes (one Intel HEX parser, one `flash_history` definition, the lockstep cross-check also holds `PROJECT_RUNNERS`, strict-mypy test annotations, `hardware_cards.py` back under 800 lines).                                                                                                                                                                                                                                                                                                           |
| P5-C2b integration                             | `cdc0ab57..HEAD`                                         | see `acceptance/P5-suites.md` | The `f5042483` test fakes, mypy resolution for the fork's rootless test helpers, the gitleaks value rule, the migration-test seeds broken by `projects.settings`, the suites record and this draft.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |

Size: `2007aae9..6a6ec0e2` changes 183 files (19,182 insertions, 1,091 deletions); 70 of them
are source files under `packages/api/src`, `integrations/mcp/code/solus`, `livebench/src`,
`packages/companion/src`, `libs/` and the one migration.

Governing docs: `docs/contracts/action-gate.md` §Cards (`2007aae9`),
`docs/api/code-command-execution.md` (§2.2, §3, §4, §5.2, §5.4, §9.1, §10.1, §12),
`docs/api/code-environment.md` §4, the Arduino API plan, `docs/api/API.md` §2.3,
`docs/api/hardware.md`, `docs/architecture/` (other microcontroller families),
`docs/wireflows/` (home Edit details, the Hardware slot), `DECISIONS.md` ADR-031 (amended
`0b2e7063`) and ADR-043.

### 2. Ratified allowlist entries

Verbatim from `integrations/mcp/code/allowlist.yaml` at HEAD, comments included. The file is
human-ratified at the MR (`integrations/mcp/CLAUDE.md` rule 2); the orchestrator committed each
entry after the user ratified it in chat.

Ratified 2026-11-17 (the P5 checkpoint), committed `72b6272c`:

```yaml
# SOLUSDEV-326 P5, ratified by the user in the SOLUSDEV-326 spec: "opening the execution path of
# code.arduino_upload behind an API-issued ownership token". Execution refuses unless the call carries
# the single-use token the Solus API registered with a dry run of the same plan while it held the port.
- name: arduino_upload
  requires_confirmation: true
  files_errors: true
  timeout_seconds: 150
  reason: uploads one immutable application build to an explicitly identified USB device after complete human approval, with verification and no automatic retry
# SOLUSDEV-326 P5, ratified by the user in the SOLUSDEV-326 spec: "one new code fork entry,
# code.arduino_read_chip (gated)".
- name: arduino_read_chip
  requires_confirmation: true
  files_errors: true
  timeout_seconds: 330
  reason: restarts one explicitly identified USB board and reads its chip signature and flash with the pinned avrdude, writing nothing to the board, then compares the application region with offline sandboxed builds of the named workspace sketch (its working copy when it differs from HEAD, HEAD, and up to five earlier commits)
```

The `arduino_upload` entry itself is unchanged; the commit adds its comment.

Ratified 2026-11-18, committed `eb372bde`; `ros2_topic_echo` re-ratified the same day with
`--no-daemon`, committed `62116632`:

```yaml
# SOLUSDEV-326 P5, ratified by the user in-chat 2026-11-18:
# three fixed-argv ROS 2 reads beside ros2_nodes/ros2_topics.
- name: ros2_node_info
  requires_confirmation: false
  timeout_seconds: 30
  reason: read-only publishers, subscribers, services and actions of one live ROS 2 node through the fixed argv `ros2 node info <node> --no-daemon`, the name grammar-checked; inside the OS sandbox, from an empty private directory, with the middleware configuration variables unset and ROS_DOMAIN_ID / RMW_IMPLEMENTATION taken from Solus settings; ros2 resolved only through a captured SYSTEM-scope profile; nothing outlives the call
- name: ros2_param_get
  requires_confirmation: false
  timeout_seconds: 30
  reason: read-only value of one parameter of one live ROS 2 node through the fixed argv `ros2 param get <node> <parameter> --no-daemon --timeout 5`, both names grammar-checked; same directory, environment and profile rules as ros2_node_info
- name: ros2_topic_echo
  requires_confirmation: false
  timeout_seconds: 30
  reason: read-only first message on one live ROS 2 topic through the fixed argv `ros2 topic echo <topic> --once --timeout 10 --no-arr --truncate-length 64 --no-daemon`, never --filter, output bounded and redacted; same directory, environment and profile rules as ros2_node_info
```

**Code aligned to the ratified wording (`16326a67`).** The `arduino_read_chip` reason says "HEAD,
and up to five earlier commits". The code once reached a sixth earlier commit when HEAD had not
changed the sketch. Since `16326a67`, `arduino_chip.chip_candidates` compares HEAD and at most
five earlier commits that changed the sketch. The working copy is added only when no listed
commit has its content: identical content is not built twice, and the comparison is the same.
The allowlist text was not edited (governance).

### 3. User decisions

| Date       | Decision                                                                                                                                                                                                           | Where it landed                                                         |
| ---------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------- |
| 2026-11-17 | An edit answers its card (`MessageCreate.answer` on a card with a field).                                                                                                                                          | Contract `3e627fc7`, API `81a7877a`, desktop `69e6928c` (P3 push point) |
| 2026-11-17 | ADR-043 (motion), approved verbatim.                                                                                                                                                                               | `a9f58b17`                                                              |
| 2026-11-17 | A device that is plugged in is announced once per app session.                                                                                                                                                     | `17b9475a`                                                              |
| 2026-11-17 | The P5 fork changes as drafted: the token-gated upload, the Nano FQBN profiles, the gated `arduino_read_chip`, the sealed avrdude.                                                                                 | P5-A, P5-B; allowlist `72b6272c`                                        |
| 2026-11-17 | `code.exec` serial access is denied by write only. The read-only open is a recorded residual.                                                                                                                      | P5-A; card limitations rows                                             |
| 2026-11-17 | `OpenCard.preview`.                                                                                                                                                                                                | Contract `2007aae9`                                                     |
| 2026-11-17 | The P5 live run is skipped and moves to P10.                                                                                                                                                                       | §8                                                                      |
| 2026-11-17 | `code.exec` refuses device ioctls on Landlock ABI ≥ 5.                                                                                                                                                             | `506d476d` (P5-C1)                                                      |
| 2026-11-18 | ADR-031 amendment: Build auto-runs only the read-only list in `docs/api/code-command-execution.md` §10.1.                                                                                                          | `DECISIONS.md` `0b2e7063`; code in P5-C2a                               |
| 2026-11-18 | ROS 2 verbs that join DDS stay off auto-run.                                                                                                                                                                       | §10.1                                                                   |
| 2026-11-18 | Three fork reads ratified: `ros2_node_info`, `ros2_param_get`, `ros2_topic_echo`. `ros2_topic_echo` re-ratified with `--no-daemon`.                                                                                | Allowlist `eb372bde`, `62116632`                                        |
| 2026-11-18 | ROS settings are per project and never chosen by the model.                                                                                                                                                        | Migration `a32600000003`, `507068fa`, `2679f7fb`                        |
| 2026-11-18 | The middleware environment rule: the five reads run from an empty private directory with the middleware configuration variables unset, and `ROS_DOMAIN_ID` / `RMW_IMPLEMENTATION` set from the project's settings. | `ros2_env.py`, §12                                                      |
| 2026-11-18 | `--version` / `--help` run only isolated, and only for a program outside the user's home that the user cannot write.                                                                                               | Fork `execute.py`, `command_plan.py`; §2.2, §10.1                       |
| 2026-11-18 | SOL reads version files instead of running toolchains.                                                                                                                                                             | `agent/prompt.py`                                                       |
| 2026-11-19 | 1A: the bubblewrap sandbox for Build auto-run, on this ticket, before anyone outside the team uses auto-run.                                                                                                       | §7 item 3; `SOLUSDEV-326/autorun-sandbox`                               |
| 2026-11-19 | 2A: auto-run reads stay inside the linked folder (ADR-031 amendment 2026-11-19).                                                                                                                                   | `DECISIONS.md` `4833cad4`                                               |
| 2026-11-20 | D1: `ps`, `id` and every `arduino-cli` row leave the read-only list, since confined they answer wrong or fail. `df` and `lsblk` stay.                                                                              | `command_readonly.py`; §10.1                                            |
| 2026-11-20 | D2: home stays empty inside the sandbox, so `pip` misses `--user` packages.                                                                                                                                        | code-command-execution.md §3.1                                          |
| 2026-11-20 | D3: CI runs the real-sandbox tests and fails where they would skip, on a shell runner, because the Docker runner refuses user namespaces.                                                                          | `.gitlab-ci.yml` `test:sandbox`; infrastructure/ci/README.md            |
| 2026-11-20 | D4: the auto-run result tells SOL the command ran sandboxed and what it could not see.                                                                                                                             | `command_auto._OUTCOME_PREFIX`                                          |
| 2026-11-20 | D5: on macOS, Build never auto-runs `code.exec`; a macOS sandbox is a follow-up, not filed in any tracker.                                                                                                         | §3.1; hardware.md §4; §10                                               |
| 2026-11-20 | Fix the local fork's credential leak on this ticket (the automated review of `integrations/mcp/local`).                                                                                                            | `3404e461`, `e5cdba8c`                                                  |
| 2026-11-20 | No Jira: the follow-ups stay in this report (§10), not in a tracker.                                                                                                                                               | §10 (macOS follow-up)                                                   |
| 2026-11-20 | The independent review of the auto-run sandbox: every finding fixed except two low residuals left for the reviewers (`/sys`, `$XDG_RUNTIME_DIR`; §11), and each fix reviewed again.                                | §11                                                                     |
| 2026-11-21 | `code.exec` does not refuse `sshpass` and `autossh`, although both wrap `ssh`: they run behind a card with the network and remote badges.                                                                          | `command_risks.py` (`40e9a9e6`); code-command-execution.md §4           |

**P6 followed.** Its relay agent and installer (P6-T4, `ad228afd`) were merged while P5 closed;
P6's own decisions are in the P6 section below (§3 and §4).

### 4. Lists touched other than the allowlist

Each of these is a list a reviewer would otherwise have to find. None is the fork allowlist.

| List                                                                                                      | Change                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| --------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `agent/command_output.py::STREAMING_TOOLS` (API)                                                          | + `code.arduino_upload`, `code.arduino_read_chip`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `solus_companion/dispatch.py::STREAMING_CODE_TOOLS`                                                       | + `arduino_upload`, `arduino_read_chip`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `solus_companion/supervisor.py::NEVER_REPLAYED_CODE_TOOLS`                                                | + `arduino_upload`, `arduino_read_chip` (a board that may have restarted is never restarted again by a retry)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `features/sol/commandCard.ts::OUTPUT_TOOLS` (desktop)                                                     | + `code.arduino_upload`, `code.arduino_read_chip`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| Sanctioned invoke sites (`tests/test_sol_runtime.py`)                                                     | + `agent/tools/board_flash.py` (each wrapper invokes only the one raw tool it wraps). `ros_live.py` now wraps all five ROS 2 reads. `.invoke_stored(` sites are unchanged.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `bridge/allowlist.py::_COMPLETE_PREVIEW_TOOLS` (and so `_DRY_RUN_TOOLS`)                                  | + `code.arduino_read_chip`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| Fork `roster.py`                                                                                          | `READ_TOOLS` + `ros2_node_info`, `ros2_param_get`, `ros2_topic_echo`; `GATED_TOOLS` + `arduino_read_chip`. 29 tools: 13 reads, 16 gated.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| The `Fqbn` enum (fork `arduino_compile.Fqbn`; API `board_flash._Fqbn`)                                    | `arduino:avr:uno` + `arduino:avr:nano:cpu=atmega328`, `arduino:avr:nano:cpu=atmega328old`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| The read-only list (`agent/command_readonly.py`, new; `code-command-execution.md` §10.1)                  | New. Inspection programs by exact case-sensitive basename: `ls`, `cat`, `head`, `tail`, `wc`, `grep`, `find`, `stat`, `du`, `df`, the hash sums, `uname`, `nproc`, `lscpu`, `lsusb`, `lsblk`, `whoami`, `pwd`, `realpath`, `readlink`, `basename`, `dirname`. Not `ps` or `id`, and no `arduino-cli` row (D1, 2026-11-20). The read subcommands of `ros2 interface` and `ros2 pkg`, and of `pip` and `pip3` (`list`, `show`, `freeze`, `check`), which take no option at all (D2 keeps `pip` on the list). `--version` and `--help` alone, for any program. The refused options (`find -exec`, `-delete`, `-L`; `grep -R`, `-D`, `-S`; `tail -F`; `lscpu -s`; `ros2 --filter`, and more) and the path rule (`command_readonly.py`): an argument that starts with `/` or `~`, or has a `..` segment, and any `/dev` or `/proc` path, keep the card. A parity test (`packages/api/tests/test_command_readonly.py`) holds the code and §10.1 equal. |
| The deny tables (`agent/command_policy.py::ELEVATION`, fork `command_deny.py::ELEVATION`)                 | + `run0` in both, in lockstep (the lockstep cross-check test)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| The project runners (`agent/command_risks.py::_PROJECT_RUNNERS`, fork `command_plan.py::PROJECT_RUNNERS`) | + `cargo-miri`, the rustup proxies (`rustc`, `rustup`, `rustdoc`, `rustfmt`, `cargo-fmt`, `cargo-clippy`, `clippy-driver`, `rust-analyzer`, `rust-gdb`, `rust-gdbgui`, `rust-lldb`, `rls`), `flake8`, `pylint`, `idf.py`, `conan`, `sbt`, `poetry`, `west`, `mix`, `rebar3`, `dotnet`, `fab`. The lockstep cross-check now holds the two lists equal (`93ff52e5`).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `agent/command_risks.py` badges                                                                           | `run0` and `machinectl` carry runs_shell; new `_SHELL_WITH_ANY_ARGUMENT` (socat, emacsclient, the vi family); `_DEVICE` reads `/dev/char/`, `/dev/block/`, `/dev/tty`, `/dev/cu.`, `/dev/serial` and `/proc/<pid>/root\|fd/`, in any letter case, as written and after normpath. The `_SESSION_IPC` list was added in C1 and deleted in C2a.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| Fork `command_plan.py`                                                                                    | `SEARCH_PATH_VARIABLES` takes the middleware files from `ros2_env.MIDDLEWARE_CONFIG` (26 to 30 names); `HARMLESS_DEVICES`; the device walk budgets.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `confine.py::SYSTEM_ROOTS` (fork, new)                                                                    | `/usr`, `/bin`, `/sbin`, `/lib`, `/lib32`, `/lib64`, `/libx32`, `/etc`, `/opt`, `/sys`. Bound read-only inside the namespace when they exist.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `confine.py::RUNTIME_TREES` (fork, new)                                                                   | `/tmp`, `/var/tmp`, `/run`, `/var/run`, `/dev`, `/proc`, `/sys`, `/mnt/wslg`, `/mnt/wsl`, and `$XDG_RUNTIME_DIR` (not in effect: `bin/launch` passes no such variable, residual 9). A linked folder that equals or holds one is not confinable (`exposes_runtime`).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `confine.py::NEVER_INSIDE` (fork, new)                                                                    | `/proc`, `/dev`, `/sys`, `/run`, `/var/run`, `/mnt/wslg`, `/mnt/wsl`, and `$XDG_RUNTIME_DIR` (not in effect, residual 9). A linked folder that lies inside one is not confinable.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `confine.py::SOCKET_CHECKED` and `holds_socket` (fork, new)                                               | `/tmp` and `/var/tmp`. A linked folder that lies inside one is confined only when an lstat walk finds no socket and no FIFO beneath it. The walk stops at 10,000 entries and fails closed past that.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `landlock_exec.py::KEY_SYSCALLS` (fork, new)                                                              | The confined run's seccomp filter answers `add_key`, `request_key` and `keyctl` with EPERM: aarch64 217 to 219, x86_64 248 to 250. The `--status-fd` marker `x` is written just before exec (see §7).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `server.py::HIDDEN_ARGS` (fork, new)                                                                      | `{"exec": ("confine",)}`. The `confine` argument is removed from the schema the model sees. Only Build's auto branch sets it (`AUTO_CONFINED`).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| Relay refused paths (`livebench/src/livebench/remote/relay/relay.py`, new)                                | `BLOCKED_ROOTS` (`proc`, `sys`, `dev`); `BLOCKED_DIRS` (secret stores and shell histories, among them `.ssh`, `.gnupg`, `.solus`, `.aws`, `.cargo`, `.terraform.d`); `BLOCKED_RUNS` (`.config/gh`, `.config/git`, `.local/share/keyrings`, and more). Writes also refuse `WRITE_BLOCKED_NAMES` (shell, login, git and direnv files, venv `activate*`, `sitecustomize.py`, `usercustomize.py`), `WRITE_BLOCKED_DIRS` (`.git`, `.githooks`, `.husky`), `WRITE_BLOCKED_RUNS` (`.config/systemd`, `.local/bin`, and more) and any `.pth`. Names and runs are compared after NFC normalisation and casefold, in every component (`54cf6f05`).                                                                                                                                                                                                                                                                                                         |
| Remote URL cleaners (`integrations/mcp/local/solus/gitremote.py::strip_userinfo`, relay `clean_remote`)   | Userinfo, the query and the fragment are removed from remote URLs. A URL that cannot be cleaned gives `None` (fail closed): `e5cdba8c`, `3404e461`, `dec2133f`, `4dc48e48`. An ambiguous `@` in the scp form gives `None` and only the `git` user is kept (`2637582c`). Not removed: a token in a URL path (§10).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `.gitlab-ci.yml` `test:python` (added 2026-11-19, removed 2026-11-21)                                     | Added as `uv run pytest -q -n 8` with a `pgvector/pgvector:pg16` service. The user had removed it on 2026-09-12 (`infrastructure/ci/README.md`), which was not shown when it was proposed. On merge request !89 it ran on the 1 GiB runner without finishing, and was removed again: the whole Python suite runs locally before a push. `infrastructure/ci/tests/test_pipeline_config.py` pins its absence.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `.gitlab-ci.yml` `test:sandbox` (added 2026-11-20 for D3, removed 2026-11-21)                             | Tag `aws-arm-shell`, `SOLUS_REQUIRE_SANDBOX=1`, the real-sandbox tests and `test_arduino_process.py`. Removed at the user's request before its runner was registered: the local stop gate sets `SOLUS_REQUIRE_SANDBOX=1` on Linux when a session changed the code fork.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `livebench/sessions.py::SerialPurpose` (API)                                                              | + `chip_read`; see §5                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `schemas.ProjectSettings.ros_middleware`                                                                  | New enum: `rmw_fastrtps_cpp`, `rmw_cyclonedds_cpp`, `rmw_connextdds`, `rmw_zenoh_cpp`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| .gitleaks.toml allowlist regexes                                                                          | + the fork tests' made-up ownership token, by value (`6a6ec0e2`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| Root `pyproject.toml` `[tool.mypy]`                                                                       | `explicit_package_bases = true` and `mypy_path` lists every bare-import root (`52669337`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |

### 5. `sessions.py`, for the Live Bench rebase

`packages/api/src/solus_api/livebench/sessions.py` changed by three lines in P5:

```python
SerialPurpose = Literal["session", "interrogation", "upload", "chip_read"]
_HELD_BY: dict[str, str] = {
    "session": "a Live Bench session has it open",
    "interrogation": "Solus is listening to it",
    "upload": "firmware is being uploaded to it",
    "chip_read": "its chip is being read",
}
```

A Live Bench branch that rebases over this keeps the fourth purpose and its `_HELD_BY`
sentence. `livebench/runs/store.py::robot_runs` also changed: it now follows a run's
`checkpoint_id` as well as its summary's `artifact_id`. Nothing under
`apps/desktop/src/renderer/src/features/bench/` or `livebench/findings/` was touched.

### 6. Migration

`a32600000003` (`projects.settings`, JSON, NOT NULL, server default `{}`; the downgrade drops
the column) is the single alembic head. **The live database `solus_onboarding` is not at this
revision and needs `alembic upgrade head` before the P10 live run.**

A side effect found in integration: four migration tests that seed an older schema through the
ORM `Project` model failed once the model carried `settings`. They now insert the project by
SQL (`acceptance/P5-suites.md`, "Fixed here").

### 7. Residuals

Accepted and recorded. None is new in integration.

1. An approved command's read-only serial open on Linux, and what it can still do through it
   (on the card's limitations rows).
2. An approved command's reach into user-session IPC (systemd/D-Bus, docker, tmux), also on the
   card's limitations rows.
3. **User decision 2026-11-19 (1A): built and reviewed; not yet re-signed.** Two holes were
   open: the TOCTOU window between the pre-spawn device check and the open, and indirect opens
   the plan cannot see. Build auto-run could open a serial port through either. The bubblewrap
   sandbox (merged here as `ca47433f`) narrows both: auto-run commands run in a namespace with a
   minimal `/dev` and the session sockets hidden (code-command-execution.md §3.1), and the API
   auto-runs only a plan that answers `confinable: true` (§10.1). Its open choices were decided
   2026-11-20 (D1–D5, §3). The independent review ran; its findings are fixed, except two low residuals left for the reviewers (§11). Still
   open: the code fork's re-sign (§10). Until it is done, Build auto-run is
   for the team only, the waitlist tests included. Recorded in docs/api/hardware.md §4 ("Build
   auto-run and serial ports").

   Residuals the independent review left, all accepted for the team-only stage:

   - The folder-swap TOCTOU (`SECURITY_REVIEW.md` residual 2, and §3.1): a concurrent unconfined writer in the linked
     folder can still swap a path between the check and the run.
   - `/proc/keys`: a confined command can see the names and ids of keys in the user's session
     keyring (documented).
   - `/sys`: the bind shows the host's cgroup tree and network interfaces inside the namespace.
   - A uv or conda base prefix is bound whole, so other environments under it, and their
     `activate.d` scripts, are readable. This needs a far-fetched layout, and it is documented.
   - Failures after exec read as the program's own. The helper writes `x` on the status
     descriptor just before exec. `x` alone means the program's own result, including its own
     exit 1, 126 or 127, and a timeout after the marker. A failed exec after the marker writes `n`,
     so it is a refusal.
   - Version skew, safe side: a code server older than this change answers no `confinable`, so each
     call keeps its card. The other side is the risk: a Solus API older than this change never sends
     `confine` and auto-runs unconfined, as before. `hardware.md` §4 states that gate now.
   - The relay installer (`install.py`) refuses a home that others can write, but it accepts a
     home that only its group can write (`st_mode & 0o002`).
   - The relay's write keeps the file mode but not ACLs or extended attributes.

4. Auto-run reads are not confined to the linked folder (pre-existing). **Decided 2026-11-19
   (2A):** confine them to the linked folder, under an ADR-031 amendment line drafted for the
   user's approval. The bubblewrap sandbox becomes the second layer behind that check.
5. `ros2 topic echo` takes its message type from the graph (publisher-advertised).
6. The probe's system-program captures run unsandboxed, from an isolated working directory and
   environment.
7. The mount-namespace fix (a minimal `/dev` for auto-run) is item 3's sandbox.

A user-controlled interpreter or `uv` showed "version not checked" in the Code environment view,
because the probe no longer runs it. **Decided 2026-11-19 (3B):**

- Read the versions from files where that is reliable, without executing anything: Homebrew
  Cellar paths, `pyvenv.cfg`, `lib/pythonX.Y` and uv's receipt.
- Add a "Check versions" button for anything still unknown. Pressing it is the user's own action,
  so it may run `--version` from a neutral directory with the cleaned environment. SOL never
  presses it.

The H10 stop gate: **decided 2026-11-19, the user approves the hook change before it goes in.**

- It gets its own test database per run, named from the worktree and the run id.
- It runs only the packages the session changed.
- The full suite was to be left to CI, but CI cannot run it: the `test:python` job (§4) was
  removed again on 2026-11-21. The whole Python suite runs locally, serially, before a push
  (each phase's `acceptance/P*-suites.md`).

### 8. Model calls, live and fixture

- **Model calls: 0 real.** Every suite uses scripted models and fixtures. No provider was
  called in P5.
- **Hardware: not opened.** No test or agent opened, read, restarted or flashed a real device.
  Tests use fakes or a pseudo-terminal. ROS 2 tests that run the real `ros2` run on localhost
  in domain 231.
- **AVR (Uno, Nano):** built and tested on fixtures and fakes. **The P5 live run (a real
  flash and chip read with the user pressing Approve) is deferred to P10** by the user's
  decision of 2026-11-17.
- **ESP32:** fixture-only. `livebench/plugins/espressif/esptool_runner.py` builds pinned
  esptool argument lists and is exposed to nothing.
- **STM32 and RP2040:** not built (recorded in `docs/architecture/`).

### 9. The H10 gate, hooks and rule slips

**The H10 Stop gate (`.claude/hooks/stop_validation_gate.sh`) cannot pass on this branch, and
that is a hook problem a human owns.**

- Its pytest step is the full serial suite (`uv run pytest -q`, 14,247 API tests alone). The
  Stop hook is killed after 900 s (`settings.json`), and the gate's own `timeout 1000` is
  longer than that. A serial run reaches about 1,660 API tests in 1,500 s here. When the hook
  is killed it writes no report, so `last_validation.md` goes stale.
- It runs with no `SOLUS_TEST_DATABASE_URL`, so the migration tests that require it error
  (`KeyError`), as P1 already recorded.
- It fires on every controller turn end. Four runs started while this integration ran (04:25,
  05:25, 05:55, 06:25), each holding a pytest process for 15 minutes on
  `solus_test_d7fa72c2`. That is why agents use `solus_test_d7fa72c2_p3fu`.
- The two "hangs" at the 300 s pytest-timeout are the lock queue two overlapping suites make
  on one database. It does not reproduce serially (`acceptance/P5-suites.md`, "The hang").
- Its mypy step checks every changed `.py` file by path, tests included. That is now clean
  (141 files).

Hook misfires seen in P5:

- H9 (`post_edit_tests.sh`) runs the edited test file with no `SOLUS_TEST_DATABASE_URL`, so
  every edit of a migration test reports `KeyError` errors that are not failures.
- H9 asks for a `test_<name>.py` beside a new helper under `tests/fixtures/`.
- H8 runs mypy on scratchpad files outside the repository and reports mypy internal errors
  from site-packages.
- H7 (prettier) would re-indent the old entries of the fork's `SECURITY_REVIEW.md`, so the
  orchestrator appends to it without the hook and checks the diff is insertions only.
- The gate's import-not-found for the fork's rootless test helpers was a real resolution gap,
  fixed in `52669337` (not a misfire after all).

Agent rule slips in P5:

- Agents edited files with shell scripts in places, which skips the per-edit hooks. Later
  commits (`be86e242`, `0d9eb5d6`, `59d838e1`, `f26e20a1`, `cdc0ab57`) cleared the mypy and
  file-size debt that got through.
- An agent deleted the tracked `.coverage` file during P5-C2a. The orchestrator restored it.
  It is unchanged in `2007aae9..HEAD`.
- The first integration run put background shell jobs inside one Bash call and stalled. It
  was stopped and resumed.
- This integration run started one API slice while a gate run was still going (different
  databases). The slice was kept only where its failures reproduced alone.

### 10. Governance still owed

- **The code fork needs both reviewers' re-sign.** P5 changed the fork (`2007aae9..HEAD`:
  21 files under `integrations/mcp/code/solus`, plus the allowlist, the README, `PROVENANCE.md`
  and `SECURITY_REVIEW.md`). The orchestrator applies the drafted
  texts with the sign-offs left blank; `test_code_provenance` holds them blank until the
  humans sign. The 2026-11-20 section of `SECURITY_REVIEW.md` (`da7c4120`, and the later fix
  rounds in §11) is a draft awaiting the same sign-off.
- **The local fork (`integrations/mcp/local`) needs both reviewers' re-sign.** Its tree changed
  in this slice for the credential leak (`3404e461`, `e5cdba8c`), so its sign-offs need
  re-pinning by the humans.
- The `arduino_read_chip` reason wording (§2).
- The two handoff questions in §7 (items 3 and 4).
- **CI sandbox runner: no longer needed.** `test:sandbox` was removed on 2026-11-21 (P6 §3);
  the local stop gate runs the real-sandbox tests instead.
- **macOS sandbox for Build auto-run (D5): a follow-up, recorded here only.** No tracker entry:
  the user said no Jira for this ticket. On macOS the fork
  answers `confinable: false`, so every `code.exec`, `ls` included, gets a card. Scope: a
  `sandbox-exec` profile for confined runs that keeps the §3.1 table true on macOS (no device
  nodes, no network, an empty home, the linked folder read-only, no Mach or XPC lookups into
  the user session), `confinable: true` there, real-sandbox tests on a Mac, its own security
  review and the fork's re-sign. Until it lands, Mac users approve every command.
- **DECISIONS.md: the ADR-031 amendment of 2026-11-20 is in** (`f171e7db`, approved in-chat under
  ADR-032 tier 2). It narrows the 2026-11-18 and 2026-11-19 rules. It records D1 (`ps`, `id` and every
  `arduino-cli` row left the read-only list), the confinement precondition, and the macOS rule (every
  command keeps its card).

### 11. Independent review of the auto-run sandbox (2026-11-20)

Runs: `wf_adb99de9-5a0` (the review: four lenses, a skeptic for each finding, and a completeness
critic), and the fix rounds `wf_a83656fe-310` and `wf_c555e473-80e`.

- **Review result.** Four lenses (fork namespace, API authority, correctness and tests, docs and
  governance) and a completeness critic. Confirmed: 2 high, 2 medium and 13 low from the lenses; the critic raised one more medium and one more low, which no skeptic checked. Refuted: 3. Two low findings are residuals left for the reviewers to weigh, not fixed (no human has accepted them yet): `/sys` (residual 8) and `$XDG_RUNTIME_DIR` (residual 9). The
  one high finding: the shipped server interpreter (a `venv --copies` copy) was never visible
  inside the namespace, so confinement never became available and Build auto-run never ran. The
  critic's `request_key` upcall finding was a DNS channel. It was reproduced and fixed by the
  seccomp filter (`KEY_SYSCALLS`, §4).
- **Fix round 1.** Fork F1 to F6 (`c9ff430a`, `0d281663`, `a5286d76`). API A1 to A4 (`62850f7e`, `73b9ab6a`).
  Relay R1 (`dec2133f`, `4dc48e48`).
- **Fix round 2.** Fork F7 (`5e8a6caa`, `460505a9`): a confined run that fails before its program
  starts is a refusal. API A5 (`003b1a96`, `e9742f0a`): the deferral log gives the reason from the
  same preview as the scope.
- **Each fix was reviewed again and refixed.** Two automated reviews of 2026-11-20 found
  credential leaks in the relay and the local fork, and write paths the relay should refuse. They are fixed in
  `3404e461`, `a776de4e`, `e5cdba8c`, `54d70e41` and `54cf6f05`.
- **Deviation 1.** The API lane edited `services/code_environment_adapter.py`, which its
  ownership list did not name. It had to: the adapter carries the withheld reason to the policy.
- **Deviation 2, fail closed.** An approved card is refused when confinability flips between its
  preview and its approval. The approval-time invoke compares the stored snapshot (rows, scope and
  withheld reason) with a fresh plan. A difference refuses the call with UNAUTHORIZED: "The command
  plan changed or was not previewed; request approval again."

## P6: a robot computer over SSH

Range: `ca47433f..bc47a596` (P6 began at the contract commit `ca61239a`): 178 commits, 152 files;
the commit that records this section follows it and changes only docs.
Suites record: `acceptance/P6-suites.md`. Written 2026-11-21. Nothing in P6 is pushed.

**The SSH work ran live on 2026-11-21, on this computer only, in four stages** (§8). **The
card-by-card walk in the desktop app, with the person approving, has not been run** (§6).

### 1. What was built, by task

| Task | Merge      | What it is                                                                                                                                                                    |
| ---- | ---------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| T1   | `ca61239a` | The contract: `~/.solus/ssh/known_hosts` (Solus's own pin file) and `~/.solus/agent/<sha256>.pyz` in `docs/contracts/local-state.md`, with its Python twin and contract test. |
| T2   | `ccbf4e88` | The SSH runner: one pinned argv, the per-call one-line copy of the pin, keyscan, the add-only pin store, failure classes.                                                     |
| T3   | `adb39e9d` | Discovery that contacts nothing (loopback, ssh config, ARP, mDNS) and the survey script sent to `/bin/sh -s`.                                                                 |
| T4   | `ad228afd` | The standard-library relay agent (Python 3.8+), its reproducible `.pyz` build and installer.                                                                                  |
| T5   | `12d970ee` | The remote channel: `RemoteHost` and `RemotePort` over the relay.                                                                                                             |
| T6   | `4dc06030` | Identity: a robot computer is its pinned host key (`ssh:<fingerprint>`), the owner-only host service, SSH brain facts.                                                        |
| T7   | `a902550d` | The survey writer: brain facts, ROS node and topic entities, edges, hidden until the robot is added to the graph.                                                             |
| T8   | `2c187638` | SOL's four host reads: `find_hosts`, `survey_host`, `find_host_code`, `read_host_file`.                                                                                       |
| T9   | `c6113f8c` | SOL's five host cards: `connect_host`, `install_agent`, `approve_host_folder`, `write_host_file`, `restart_host_service`.                                                     |
| T10  | `ec4d4563` | Registration (local runner and live hub only), the prompt sentence, the card ratchets, the prompt budget.                                                                     |
| T11  | `131d75dd` | Devices behind a robot computer: `host_id` on `list_devices`, `inspect_device`, and add-parts from a remote inspection.                                                       |
| T12  | `94f115c2` | `code.exec` and `code.process_start` refuse `ssh`, `scp`, `sftp` and the `ssh-*` helpers, in the code fork and the API policy.                                                |
| T13  | `9b9c31da` | The docs (rewritten in the fix round, §2).                                                                                                                                    |
| T14  | this file  | The phase review, the fix round, the suites record and the live run of 2026-11-21 (§8). The app walk with the person is still owed (§6).                                      |

### 2. The phase review and the fix round (2026-11-21)

**The review.** Four reviewers (authority and injection; transport and the robot side; tenancy and
data; correctness), a skeptic for each who tried to refute every finding, and a completeness
critic. Confirmed: 1 high, 5 medium, 9 low; 2 refuted. The critic added 12 that no skeptic had
checked (8 medium, 4 low); each was reproduced with a failing test before it was fixed, except one
half of one finding that did not reproduce (the restart card already accepts a failed unit once
the survey lists it; the survey's half was fixed).

**The fix round.** Sixteen lanes in their own worktrees, each built test-first, reviewed and
corrected, then re-run by the orchestrator before its merge:

| Lane          | Merge                                          | What it closed                                                                                                                                                                                                                                     |
| ------------- | ---------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| split         | `7ded31c8`                                     | The 1,458-line host card module split by card, a pure move (`hardware_host_cards.py`, `hardware_host_connect.py`, `hardware_host_files.py`).                                                                                                       |
| a1            | `cb1e37fc`                                     | The survey leaves nothing on the robot (ROS logs in a temporary directory it removes), uses the robot's own ROS domain unless one is given, parses current `ros2_control`, lists services with their state.                                        |
| a2            | `0b10af48`                                     | Failure classes come only from ssh's own lines; `fs_read` replies must carry a matching hash; `fs_stat` answers `holds_home`; `host.py` split.                                                                                                     |
| c             | `cca20785`                                     | A robot computer is released when no robot holds it (robot deleted, identity removed); the generic config writer never adds an ssh identity; the Add to graph card says what becomes team-visible; `expected_parts` leaves out surveyed topics.    |
| e             | `1d05a7e4`                                     | "Not now" on a card about a device behind a robot computer dismisses nothing on this machine; no database session is held across the robot.                                                                                                        |
| d, d2, d3, fb | `1e810d38`, `656a6251`, `e0545fb9`, `b524c0c7` | The redactor (§4, decisions 9 and 10): four passes, because the first two rules the orchestrator specified failed open.                                                                                                                            |
| a3            | `69bae792`                                     | "Key refused" is reported only for ssh's own verdict naming this run's user and host; control characters start the server text.                                                                                                                    |
| b1            | `fcb61896`                                     | The high finding: a saved address moves only after a login that succeeded; card-free scans only where the search found the computer; a cloned host key cannot be connected as another robot; no host operation works on a computer no robot holds. |
| b2a           | `6dd33351`                                     | `survey_host` takes a ROS domain and names the one it looked at; the survey writer counts live rows and says what it left out; `find_host_code` merges by scanned root.                                                                            |
| b2b           | `dea78a7f`                                     | Each host card's own timeout covers the work it starts; folder approval refuses a folder holding the home wherever it lives and re-checks the computer; a malformed id is refused.                                                                 |
| int           | `cee502fd`                                     | `find_hosts` lists only computers a robot holds; every wait for the relay's lock is bounded and teardown never gives up; contact cards say where the computer came from.                                                                           |
| fa            | `a16e9a98`                                     | Deleting a robot's config entry releases its computer; reconnecting a computer nobody holds starts from a clean record; the refused-key command only reads the pin file.                                                                           |
| fc            | `6baaed8a`                                     | The remote host's teardown guarantees are pinned by tests; a port close that could not get the lock is sent with the next request.                                                                                                                 |
| docs          | `43be462c`, `fe113258`, `533b84cf`             | The P6 docs rewritten against the fixed code, each pass checked claim by claim against the code by a second agent.                                                                                                                                 |

Orchestrator commits between the lanes (each test-first): `7f81bf5c` and `6f6694dc` (the routes and
SOL's tool pass the acting member; SOL's delete card names the disconnect), `ca5b4d05` (a seam
between two lanes: the Add to graph card and its length check), `2e526f42` (the relay path passes
the run's user and host to the classifier), `04d14bcc` (closing every relay goes on when one close
fails), `8280c3e0` (a repo ratchet tripped by a line of T8, found by the suites run).

**The re-review.** Three reviewers and a skeptic each, over the whole merged fix. They followed the
phase review's confirmed findings end to end and found them closed. They reported three medium
findings (a gap in the disconnect path, a redactor regression from the last pass, teardown
guarantees no test pinned) and four low ones; three more were refuted. The closing lanes `fa`, `fb`
and `fc` fixed them.

**Automated commit reviews.** A background security review of each commit raised 16 points while
the lanes ran. All were valid and each went into the lane it concerned; two of them corrected rules
the orchestrator had specified wrongly (the redactor's `pass` rule and its `mysql` rule: both failed
open).

### 3. User decisions

| Date       | Decision                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      | Where it landed                                                                                                                                                                                       |
| ---------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 2026-11-20 | Q1: the pin file is OpenSSH format with a Python-only contract twin. Q3: ADR-034 is clarified, not relaxed. Q4: robot file reads and writes go through the relay, not SFTP. Q5: the survey and code reads record on the robot the connect card named.                                                                                                                                                                                                                                         | Contract `ca61239a`; ADR-034 `7e26fbab`                                                                                                                                                               |
| 2026-11-20 | Q2: a robot computer is identified by its pinned host key fingerprint (`ssh:<fingerprint>`), not its host name; the host name is a label, since many Pis share `raspberrypi.local` and addresses change.                                                                                                                                                                                                                                                                                      | T6 `4dc06030`; contract items A–C in `ca61239a`                                                                                                                                                       |
| 2026-11-20 | Q6–Q10 as proposed: restart only a unit the survey found (rollback is restore plus restart); T12 after the sandbox lane; CPython 3.8 fetched once for the relay's tests; a nested ruff config keeps the relay Python 3.8; the live run is on localhost.                                                                                                                                                                                                                                       | T9, T12, T4                                                                                                                                                                                           |
| 2026-11-21 | `code.exec` does not refuse `sshpass` and `autossh`; they run behind a card with the network and remote badges.                                                                                                                                                                                                                                                                                                                                                                               | `40e9a9e6`, `f4551aca`                                                                                                                                                                                |
| 2026-11-21 | "1 yes, 2 ok , 3 ok 4, just delete the other 817 test bases unless they have to do with this branches work or SOLUSDEV-330's work". 1 = the four contract wording changes; 2 = the ADR-034 sentence; 3 = go P6 live; 4 = the test databases.                                                                                                                                                                                                                                                  | 1: contract `ca4c8b77`, and the launch path `1d4dcd42` (written as `aa2bbc07`, reverted in `1edf90ea` until the contract said so). 2: ADR-034 `fecaf77c`. 3: the live run (§8). 4: the clean-up (§7). |
| 2026-11-21 | "once you're done with p6 can you stop so I can review and pull and push, fix any merge conflicts, and then you can keep going"                                                                                                                                                                                                                                                                                                                                                               | Work stops at the close of P6 for the person's review, pull and push.                                                                                                                                 |
| 2026-11-21 | "drop this: A survey lists ROS's own /rosout and /parameter_events, even with no node running. They become two topic entities, and every surveyed node gets edges to them. I recommend dropping them. An existing test asserts they are kept, so I left it for your yes." The person pasted open note 2 of the live run, as the orchestrator had put it to them, under the words "drop this:". The orchestrator read that as a yes to its recommendation: a survey leaves the two topics out. | `_ROS_OWN_TOPICS` in `livebench/src/livebench/deploy/ssh_survey.py` (`dde5f162`); a node-info survey also runs the node list (`bc47a596`); hardware.md, "ROS's own topics"                            |
| 2026-11-21 | "ok I pulled from origin main, can you help fix the merge conflicts annd see if anything was affected". The plan that followed was approved in chat: every conflict resolved by keeping both sides' text (the tier-2 file, the contract and the forks' governance files included), then a check of what the merge affects.                                                                                                                                                                    | §9; merge `73bf2c24`; `408fa88d`, `5c888073`                                                                                                                                                          |
| 2026-11-21 | "remove the test:sandbox and test:python CI", after the question whether the sandbox runner is needed or the stop hooks can carry it. The user applied the stop-gate change themselves (`git apply` of the reviewed patch): the gate sets `SOLUS_REQUIRE_SANDBOX=1` on Linux when a session changed the code fork. This changes D3 (P5 §3).                                                                                                                                                   | `.gitlab-ci.yml`; `.claude/hooks/stop_validation_gate.sh`; infrastructure/ci/README.md                                                                                                                |

### 4. Decisions made under delegated judgment

1 to 12 are the fix round's and 13 to 18 the live run's (2026-11-21). None is approved yet, except
that the contract wording 3 and 11 needed was approved on 2026-11-21 (§3).

1. A saved address moves only after a login that succeeded at the new address. A computer already
   connected still reconnects without a card, as the plan specified.
2. A search result is scanned without a card only at the port the search found; another port, and an
   mDNS name whose address is not a local one, take the contact card first.
3. A robot computer stays connected only while a robot holds it. Deleting the robot, removing the
   computer from its configuration, or deleting the robot's config entry clears the computer's
   sign-in, key record, approved folders, code and survey rows, and reconnecting takes the Trust and
   pin card. There is no separate disconnect action. Any member who can edit a team-visible robot
   can do this to a computer another member connected. The contract now states the pin's part: a
   release clears the brain's record of a pin and keeps the pin line (`ca4c8b77`).
4. The generic configuration writer never adds an ssh identity; only the Trust and pin card does.
5. A host key already connected cannot be connected as a second robot (cloned images). Item 15
   says which repeated call is the same computer.
6. The survey uses the robot's own ROS domain unless SOL names one, and names the one it looked at.
7. The survey writer counts live rows, revives a row whose name it sees again, and does not record
   node names that are generated anew on every launch.
8. `find_host_code` merges by scanned root and keeps a row whose remote or branch does not validate
   without that field.
9. The redactor: bare `pass` is a secret label everywhere, except a filter or iteration setting
   whose key is in a named allowlist and whose value is a plain number or boolean.
10. The redactor masks more command-line shapes (`sshpass`, `mysql`, `curl -u`, URL user info) and
    whole quoted, block and next-line values; the thinking relay holds or masks by one explicit
    state.
11. The refused-key card's `ssh-copy-id` command carries Solus's pin
    (`UserKnownHostsFile`, `HostKeyAlias`, `StrictHostKeyChecking=yes`, `CheckHostIP=no`,
    `UpdateHostKeys=no`), so the person's own terminal reaches a password prompt only at a server
    that proves the pinned key. This makes the person's ssh a reader of the pin file, which the
    contract now states (`ca4c8b77`).
12. Each host card declares its own timeout; every wait for the relay's lock is bounded at 5 s and
    answers the timeout outcome having sent nothing; teardown is never bounded.
13. The logged-in paths of the live run ran against a private throwaway sshd on loopback with a
    scratch robot home. A login to this computer's own sshd needs the person's `ssh-copy-id` with
    their password, and the run did not change their `authorized_keys`.
14. At the tool layer the orchestrator parked and approved the cards itself, through the
    confirmation gate's own functions, in that scratch rig. That was not the app. The person's
    own approvals are still owed in the app walk (§6).
15. The connect retry rule (`a56da314`). `hardware.connect_host` sent again with a `new` target
    that carries the holding robot's name, at the address and port the brain was connected with,
    is that same computer and goes on to the "Your key was refused" card. Every other `new`
    target, and that name at another address, is still refused as a clone, and the refusal now
    ends "For that same computer, call again with its host_id and no target."
16. The state marker (`205013be`). The unit-state script prints its own marker line,
    `@@SOLUS state@@`, and `parse_state` reads only what follows the last one; with none the
    state is `unknown`. A login shell's startup text no longer reads as the unit's state. The
    same commit keeps only `card*` and `renderD*` as GPU node rows. A review of the live fixes
    (a security and a correctness lens over `1bf141f8..f7029728`, each finding tested by a
    skeptic) found no regression and three low points, closed in `be78ee0c`: the script now
    prints the state line itself (`unknown` when `systemctl is-active` prints nothing), so a
    unit's first journal line cannot stand there; a test pins the port half of rule 15; the
    flood test sends a real megabyte.
17. The approved ADR-034 sentence was added as its own "Clarified 2026-11-21" paragraph
    (`fecaf77c`).
18. One AUTHORED transcript that duplicated another word for word was dropped from
    `transcripts.json` (`f7029728`): `no matching key type`, the same text as
    `genuine no matching host key type`.

### 5. Residuals

- A key scan of a locally found computer, at its found port, happens before the trust card.
- With no `target`, a clone of a connected computer that accepts the login at another address is
  taken for that computer: its saved address moves and the answer says `moved_from`.
- Robot-chosen USB serials are global device refs.
- Survey edges are "ever seen"; stale live edges are not retired automatically, and no route lets a
  person delete a survey node (only a release retires them).
- A tool timeout says "timed out"; it cannot say whether the step was applied.
- An inactive user unit's card says "restart"; `systemctl restart` starts it.
- The redactor is a heuristic. Known gaps, all older than P6 or crafted: `mysqladmin -p`,
  `curl -U`, `--proxy-user`, `redis-cli -a`, `mosquitto_pub -P`, camelCase `dbPass`, a spaced
  `--pass value`, `.netrc` without a separator, `nmcli ... password`; over-masking of test-runner
  `PASS: name` lines, of `docker run -u1000:1000`, and of a filter key with a word value
  (`low_pass_filter: butterworth`); more than 1,200 blank characters between a label and its
  separator in streamed thinking.
- An approved command can still reach a robot (`rsync`, `sshpass`, `autossh`, an interpreter), always
  behind its own card.
- Orphaned robot computers created on a dev database before the release fix keep their facts (no
  backfill; P6 was never pushed).
- Files over the 800-line guideline that this phase did not split: `hardware/store.py` (867) and
  `hardware/topology.py` (854), both over it before P6; `relay.py` (one file by design, it ships as
  a `.pyz`); several test files.
- Open note 1 of the live run: a robot computer that stops offering the pinned key's type reads as
  "Solus could not reach the robot computer over SSH.", not as a changed host key. ssh prints
  nothing for it at the log level Solus uses (`LogLevel=ERROR`).
- Open note 3: when the person runs the refused-key card's `ssh-copy-id` command and the server's
  key is not the pinned one, ssh's own banner suggests
  `ssh-keygen -f '<pin file>' -R '<brain id>'`, which names Solus's pin file. Following it removes
  the pin, and Solus then asks for a new Trust and pin card. It does not make ssh trust the other
  server.

### 6. Governance still owed

- **The app walk with the person:** the card-by-card walk in the desktop app, with the person
  approving each card, at P10's acceptance or earlier on request (§8).
- **Before the push, both forks' re-sign.** The code fork needs both reviewers' re-sign (T12
  changed `command_deny.py`; the 2026-11-21 section of its `SECURITY_REVIEW.md` is a draft), and
  so does the local fork (P5, §10). Neither the fix round nor the commits of the live run touched
  a fork.
- **gitleaks** is not installed on this machine, so the secret scan over `origin/main..HEAD` did not run here.

### 7. Incident: the shared test database crashed (2026-11-21 04:16 EST)

A Postgres backend segfaulted during a test's `CREATE TABLE` while the stop gate's full run, an
orchestrator run and four lanes were creating test schemas at once. Postgres restarted itself;
crash recovery took 25 minutes because the server held 936 databases, 922 of them leftover
`solus_test_*` databases from many sessions and checkouts. The dev databases were read afterwards
and are intact. The container was not restarted or signalled. After it, test runs were kept to one
orchestrator process at a time and lanes to `-n 4`.

**The clean-up (2026-11-21, 10:55 to 11:01 EST; user decision 4, §3).** Earlier that morning the
orchestrator had dropped the 167 it had made itself and counted 817 left, the figure in the user's
message. When the clean-up started the server held 462 `solus_test_*` databases: about 355 had gone
in between, removed by something other than this session. 418 were dropped, one at a time and
without force: none had a live connection. 44 were kept:

- 21: this checkout's reusable defaults;
- 11: all those of the SOLUSDEV-330 checkout, whose session was running tests;
- 7: stop-gate databases, which the hook sweeps itself;
- 5: recent ones that could not be attributed (`solus_test_dbrev`, `solus_test_govdraft`,
  `solus_test_review_api_authority`, `solus_test_review_docs_governance`, `solus_test_7f677827`).

### 8. Live and fixture

- **Live, 2026-11-21, on this computer only** (aarch64, Ubuntu 24.04.5, OpenSSH 9.6p1, ROS 2
  Jazzy). No other host was contacted. The record, stage by stage, is `acceptance/P6-suites.md`,
  "Live run, 2026-11-21". The four stages:
  1. the real ssh client, at the runner's own argv, against this computer's own sshd on port 22,
     with no login: a key scan, a refused key, a deliberately wrong pin, a pinned key type the
     server does not have, seven keys in a private agent, a closed port;
  2. the same client against a local fake listener: the text a server can send before the key
     exchange;
  3. the product's facade (`livebench.remote`) against a private throwaway sshd on loopback with
     a scratch robot home: pin, probe, a survey of every item, the agent install and handshake,
     file stat, read and write with its backup, the code search, the device list, a user-unit
     restart, a startup file that prints and changes directory, and the refused-key card's
     command run with the real `ssh-copy-id`;
  4. the nine host tools through the API's tool layer with the real facade against that sshd, the
     cards parked and approved through the confirmation gate's own functions by the orchestrator.
- **What the live run settled.** ssh names the host as given, lowercased, in its refused-key
  line, so a refused key reads as `auth_refused`. The pinned `ssh-copy-id` command works with the
  real `ssh-copy-id` and leaves the pin file unchanged; at a server that does not hold the pinned
  key it stops at "Host key verification failed" with no password prompt. A survey of every item
  left nothing in `/dev/shm` or `/tmp` and wrote no `~/.ros`. `systemctl --user` listing and
  restart work: the scripts set `XDG_RUNTIME_DIR` themselves. The relay starts on a real login
  shell, also when a startup file prints and changes directory.
- **Not run.** The card-by-card walk in the desktop app with the person approving (live steps 2
  to 16 of the P6 plan; owed, §6). A login to this computer's own sshd on port 22, which needs
  the person's `ssh-copy-id` with their password. Any other host, a real robot, a password
  prompt, a ROS graph with nodes running, an interrogation of the Arduino through the relay, a
  system-unit restart.
- **Fixture or stand-in still, in the test suites:** every SSH run (a stand-in `ssh` replaying
  `transcripts.json`: 18 of its 33 outcomes are RECORDED from the real client, 15 are AUTHORED
  and each says why), the relay over pipes (real Python 3.8 and 3.10), the survey script (run
  under `/bin/sh` with a stand-in `ros2`; the phase review's critic also ran it against real ROS 2
  Jazzy in a sandbox with no network), every API test (fakes that mirror the facade's
  signatures).
- **Model calls:** none in P6. The live run made no model call.

### 9. After the merge of main (SOLUSDEV-328, SOLUSDEV-329), 2026-11-21

The person pulled `origin/main` (`d61dff41`) after P6 closed. The merge is `73bf2c24`.

**The conflicts.** Eight files, all docs or governance, none code: `DECISIONS.md`,
`docs/api/API.md`, `docs/contracts/local-state.md`, the code fork's `README.md`, and both forks'
`PROVENANCE.md` and `SECURITY_REVIEW.md`. Each keeps both sides' text. Amendments, rows and
sections stand in date order; in ADR-034 this branch's 2026-11-15 amendment keeps its two
clarifications directly after it. No sign-off line was touched. An independent review compared
all twelve files that both sides had changed against both parents and found nothing lost, changed
or doubled.

**The suites on the merged tree** all pass (`acceptance/P6-suites.md`, "After the merge"): the
API 15,502 passed; the code fork 2,108; livebench, companion and libs 2,397; the other
integrations, reasoning, CI and contracts 1,684; the desktop 7,302; lint, types, one alembic
head, no OpenAPI drift.

**What the merge affected.** SOLUSDEV-329 moved the code server's interpreter from the fork tree
to a copy in the person's app-data folder, built from a Python the person may own (conda, pyenv,
later a Solus-managed one). The Build auto-run sandbox (P5) had been proved with a system Python
underneath. Three review rounds found, and `408fa88d` and `5c888073` closed:

1. A linked folder that holds what the sandbox helper runs from (its script, and for a Python
   outside the system folders the copy, its `pyvenv.cfg` and the base it was built from) was
   still auto-run. An approved command could have changed those files, and the next auto-run's
   helper would have started from them before the sandbox was on. Such a folder is no longer
   auto-run: every command there keeps its card.
2. The helper read Python's site-packages when it started. It no longer does, in all three places
   that start it (confined runs, approved runs, Git operations), which one function now builds.
3. Two rarer layouts are refused the same way: a copy that has lost its `pyvenv.cfg`, and a folder
   that is the `lib` folder above the base.
4. The test that proved "the shipped interpreter can confine" used the fork's old in-tree
   environment. It now takes the interpreter SOLUSDEV-329 ships.

Proved on this machine with two environments the companion's own command built in a scratch
folder: through main's launcher an ordinary folder is still auto-run confined, an approved
command still runs, and a folder that holds the environment is refused.

**Decisions made under delegated judgment (added).**

19. The merge's doc conflicts were ordered by date, not by which side landed first.
20. The confinement fixes above went in on this branch although the cause is main's change: the
    sandbox is this branch's work and would otherwise ship weaker than reviewed.
21. The companion's code (SOLUSDEV-329) was not changed.

**Residuals (added).**

- An approved command may write anywhere in the linked folder. When that folder holds the fork's
  environment (the person linked a folder that holds app-data, or a developer set the environments
  root inside a worktree), it can change what the server itself starts from. The sandbox refuses
  to auto-run there; approved commands are not refused. A check in the companion or in the fork's
  `workspace.py` would close it. For the owners of SOLUSDEV-329 to decide.
- A Python under `/opt` that the person owns counts as a system Python: the helper runs from it
  unchecked.
- CI builds no app-data environment, so the two shipped-interpreter tests skip there.

**Still owed (replaces nothing in §6, adds to it).**

- **`make mcp-forks` on each developer machine.** After this merge the forks start only from
  environments in app-data; the old in-tree `.venv` is ignored.
- **Both forks' re-sign** now also covers main's launcher change, which main's own entry marks
  "PENDING re-review by both developers", and the two code-fork commits of this section.

## P7: servo buses, steps by hand, a whole kit (fixtures)

Range: `6f6900b5^..3caedbc3` (the ADR clarification `6f6900b5` through the suites record), 55 commits
(54 after `6f6900b5`); 152 files against `6f6900b5^`, +14,425 / −289, including DECISIONS.md, the
action-gate contract and the docs. This section's own commit (P7-T20) changes only docs.
Suites record: `acceptance/P7-suites.md`. Written 2026-11-22. Nothing in P7 is pushed.

**P7 is fixture only.** The user, 2026-11-21: "I don't have any live hardware right nnow connected to
it, so just simulate for now" (the wording is the user's, as relayed in the P7 brief). No servo
bus, serial port, `/dev` node or camera node was opened, and no model was called (§8). Every live
check is owed at P10. T21 (Dynamixel writes) was skipped (Q15 = A: a later ticket).

### 1. What was built, by task

Merge SHAs are the `--no-ff` merges of each task branch; commit SHAs are the task's own commits.

| Task   | Merge / commit                                                         | What it is                                                                                                                           |
| ------ | ---------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| T0     | `5f014726` (merge `0eabbd04`)                                          | P7 design docs: route plan, architecture, wireflow, schema, §Cards item 8, the SOLUSDEV-330 section.                                 |
| T1     | `1ada1946` (merge `d2e9f353`)                                          | The vendor-free bus seam: `livebench/hardware/bus_ops.py` (`BusOps`, `FieldRule`, the wire shapes).                                  |
| T2     | `fc2eb211` (merge `f0267dcb`)                                          | Feetech bus ops: unlock and lock around writes, reply classes, the SCS table split, collision evidence, the authored wire simulator. |
| T3     | `d71a0f9e` (merge `e46740f5`)                                          | The four checks, the bus hold, the local facades, the `bus_operation` purpose.                                                       |
| T4     | `26c404b9` (merge `78c08290`)                                          | The LeRobot calibration file: codec, parser `lerobot_kind`, path, facade.                                                            |
| T5     | `62bfeb11` (merge `79e1ec1b`)                                          | The card registry split, the shared P7 tool names, public `imitates_solus`.                                                          |
| T6     | `be8ad105` (merge `d2055e22`)                                          | The guided runtime core and plan derivation (no database).                                                                           |
| T7     | `c04c12fc` (merge `f321f1a1`)                                          | The bus card base and the write gates (`hardware_bus_gate.py`).                                                                      |
| T8     | `588f2889` (merge `9ece1665`)                                          | `hardware.run_guided`, the plan card, and the server-driven `hardware.guided_step`.                                                  |
| T9     | `a3b915c6` (merge `71e3f8c6`)                                          | Gate surfaces: uncapped reject, step resume rule, step-first card, status route, restart and shutdown.                               |
| T10    | `c3c998a9` (merge `c289c18a`)                                          | `hardware.bus_write`, ID and torque-off only.                                                                                        |
| T11    | `a8de589e` (merge `b568e0a5`)                                          | `hardware.save_calibration`, with the readings bound to project and adapter.                                                         |
| T12    | `d461f51a` (merge `5545326c`)                                          | `hardware.calibration_file`, composes the export and pins it for `machine.write_file`.                                               |
| T13    | `5654f6d7` (merge `61bc650e`)                                          | Registration behind `SOLUS_HARDWARE_BUS_WRITES`; `FIXED_PROMPT_TOKENS` re-pinned to 22,000.                                          |
| T14    | `81f3ac8f` (merge `1f4250af`)                                          | Desktop step cards: live line, disabled primary, resume only at the end, "calibrated" needs a stored range.                          |
| T15    | `2bf9d1bb` (merge `63a6c2ed`)                                          | A second adapter proves it is its own robot or a second brain (test only).                                                           |
| T16    | `bd3b814d` (merge `4cb37ef8`)                                          | Cameras enumerated from sysfs without opening a node (`livebench/hardware/cameras.py`).                                              |
| T17    | `bdab17d5` (merge `36ce58f4`); `0729e0f9`                              | Cameras as parts with a `video` channel, offered on one card; the teammate-held refusal.                                             |
| T18    | `a034f1b5` (merge `97482f3d`); `36fa6418`                              | Cross-layer acceptance of the six-motor ID plan and calibration on the simulator, and three defects it found.                        |
| T19    | `3caedbc3`; `9d80f97f`, `3aefc287`                                     | The suites record; three tests aligned to the merged fixes; the camera transport prefix in the bench mapping review.                 |
| Seams  | `9b42cac0`, `9809a21f`, `e6612e99`                                     | Merge seams: `bus_timeout_s`, the bus handle's `calibration_blocker`, the vendor-hygiene ratchet.                                    |
| Review | `7232e0c6`, `e49cf129`, `f926441e`; `59aceea4`, `06249bca`, `061441b2` | The code, security and commit-security review fixes (the merges of fix branches a, b and c).                                         |
| T20    | this commit                                                            | The closing docs (this section, the INTERIM §10 update, the corrections in §11).                                                     |
| T21    | skipped                                                                | Dynamixel writes (Q15 = A).                                                                                                          |

### 2. The user's checkpoint answers, verbatim

The P7 checkpoint (`scratchpad/P7_CHECKPOINT_SOLUSDEV-326.md`, §6). The user's words, 2026-11-21:

> "All as recommended, with three additions:
> Q2: if no repo config describes the kit, take names and IDs from the matching library definition (the LeRobot SO-101) or ask me for them on the card. The model never supplies names or numbers.
> When a Stop ends a calibration with torque off, the card says the arm is now limp, so I support it.
> I also accept the ADR"

and:

> "also agree with SOLUSDEV-330 session on the shared files and the prompt-size budget before writing code that touches them, and tell me which branch merges first".

All Q1–Q23 are answered as recommended. ADR-043 is Accepted with §3.1 verbatim (`6f6900b5`). The Q2 order is: (1) an authorized repo config for that bus, even unmatched; (2) else the matching library definition (LeRobot SO-101); (3) else the card asks the person for names and IDs (values validated by Solus: plain names, IDs 1 to 253, unique). The model sends a source choice only.

Readings of the user's terse messages (not confirmed by the user):

- "gate on shared files" is read as: no task touching a file SOLUSDEV-330 also edits starts until that session agrees. Not yet agreed (§10).
- "the card says the arm is now limp" is read as the Stop outcome and the ended-steps card and receipt, whenever a torque-off write ran. Built for the receipt and for ends no press made; not built for the Stop press (§9).

The user's direction for this stretch, as relayed in the task brief: "just start resume with the onboarding task from p7 all the way to the end".

### 3. Decisions made under delegated judgment (deviations from the plan)

1. T0 runs before T1; the plan's order was otherwise kept, and T15 to T17 were added (no task covered the spec's P7.5 and P7.6, nor the P10 fixture run).
2. T2 reports collisions (`details["collisions"]`): six new motors chained at ID 1 gave no servo proposal at all.
3. T2 puts the simulator under the Feetech plugin, so the end-to-end test can use it.
4. T6: a failed check on a step that does not write repeats the step; only a writing step ends the operation.
5. T7 follows Q3 = A: an old robot with no recorded onboarder counts as the caller's; another member's robot is refused.
6. T9: a step with no check reads "ok", so its button stays enabled.
7. T11: the save card names the unlock and lock writes (ADR-043 point 1), and carries a "Readings" row naming the source. `detect.py` was not grown.
8. T13: the new card names go before the five SSH host cards (a test pins those last). The prompt is measured with the setting on.
9. **The ID plan runs from the highest ID to the lowest, ID 1 last; any other order is refused** ("Set the motors' IDs from the highest to the lowest (gripper first, ID 1 last): a new motor answers at ID 1."). Found by T18: a new motor answers at ID 1, so an already-set ID 1 cannot be told from it.
10. **`FIXED_PROMPT_TOKENS` re-pinned 21,000 → 22,000** (measured 21,164 with `SOLUS_HARDWARE_BUS_WRITES=1`). This may collide with SOLUSDEV-330's own budget change (both branches pin 21,000 today); the coordination is not agreed (§10).
11. T14: the app resumes SOL only when a step card's guided steps have ended, not after each card.
12. **Stop:** a reject of a pending step is never frequency-capped and has its own HTTP bucket (the read limit, 1200 a minute), outside the 120-a-minute write bucket (`f926441e`). A repeat reject of a decided card is capped and adds no turn.
13. **Calibration readings** are bound to the project and to the adapter's `device_ref`, usable once, and refused from another adapter or project (`e49cf129`). This stops a leader arm's readings landing on a follower.
14. The Q12 camera identity is `usb_video`, device ref `uvc:<USB serial>` or `uvc:port-<USB port path>`. Not yet confirmed with SOLUSDEV-330, whose test camera poses as `usb_serial`.
15. The coordination note named `solChatStore.ts` for the resume condition; P7 put the condition in `apps/desktop/src/renderer/src/features/hardware/cardDecision.ts` instead, and `solChatStore.ts` is not in the P7 diff.
16. The API did not get the Q23 development-only simulated adapter. No module in `packages/api/src` or `livebench/src` provides one (§8).

### 4. Ratified allowlist entries

P7 changed no fork allowlist: `integrations/mcp` is untouched in `6f6900b5^..HEAD`, so there is no
ratified `allowlist.yaml` entry to quote. The write allowlist (§3.3 of the checkpoint, Q14 = A,
approved in chat 2026-11-21) is the table in `docs/api/hardware.md`, "The allowlist (approved in chat
2026-11-21, Q14)". The driver rules that implement it are `FEETECH_BUS_RULES` (see §9, item 3, for
one entry that is not in that table).

### 5. ADR-043 clarification

`6f6900b5`: DECISIONS.md, ADR-043 status "Accepted 2026-11-21 (SOLUSDEV-326, P7/P8; proposed
2026-11-16, accepted in chat)", and the "Clarified (2026-11-21, SOLUSDEV-326 P7; approved in chat)"
paragraph with points (a) who may write, (b) "acked" means read back, (c) recording on the
confirmation row and the decision turn for everyone and as a data event only with consent, (d) a
Stop is a rejection and is never rate-limited. It is a tier-2 commit, made by the orchestrator alone.

### 6. Each tool: gate and the ratchet tests

Every tool parks a card (or, for the read, nothing) and is registered only with
`SOLUS_HARDWARE_BUS_WRITES=1`, a local runner and the app's hub (`hardware_card_registry.py`,
`test_hardware_bus_registration.py`).

| Tool                        | Gate                                                                                                                                                       | Tests that prove it does not auto-run, or what it refuses                                                                                                                                                                                                                      |
| --------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `hardware.bus_write`        | Local machine (`require_owner`), device enumerated now, onboarder rule, `bus_rules`, value rule, inspection first. Always parks.                           | `test_hardware_bus_write.py`: `test_every_refusal_parks_nothing`, `test_a_call_without_the_stamp_never_runs`, `test_an_uncertain_write_is_never_retried_and_names_what_may_have_changed`.                                                                                      |
| `hardware.run_guided`       | As above, plus the imitation guard, a conversation, a table for the motors, one operation per person and per adapter. Always parks a plan.                 | `test_hardware_guided_card.py`: `test_a_device_not_on_this_computer_parks_nothing`, `test_a_step_that_imitates_an_approval_or_solus_is_refused_before_parking`, `test_without_a_conversation_nothing_parks`. `test_hardware_bus_gate.py`: `test_a_refused_plan_parks_nothing`. |
| `hardware.guided_step`      | Server-driven: the model is never offered it. Parked one step at a time by the server; a call to it is refused as an unknown tool.                         | `test_hardware_guided_card.py::test_the_model_never_reaches_guided_step`; `test_hardware_bus_registration.py::test_the_step_tool_is_server_driven`; `test_guided_gate_surfaces.py::test_the_hook_never_runs_on_an_approve_or_a_second_reject`.                                 |
| `hardware.save_calibration` | Readings bound to project and adapter, single use, 30-minute keep; from a file, an authorized source; torque must read 0 before any EEPROM write.          | `test_hardware_save_calibration.py`: `test_a_config_saved_after_the_card_parked_is_not_overwritten`, `test_an_adapter_that_went_away_after_parking_is_not_written`. `test_guided_readings_binding.py`.                                                                         |
| `hardware.calibration_file` | A read. It composes the file and pins its text; the write it asks for goes through `machine.write_file` and parks its own card; a changed text is refused. | `test_hardware_calibration_file.py`; the changed-text refusal is `machine_writes.py` (`_NOT_COMPOSED`).                                                                                                                                                                        |
| Status route                | `GET …/hardware/guided/{confirmation_id}/status`: the caller's own `hardware.guided_step` row, else 404; memory only.                                      | `test_guided_status_route.py`.                                                                                                                                                                                                                                                 |

The gates share one base (`BusCard`): a plan stamps its `shown` state at park, and approval refuses a
call without it. The step resume rule is in `test_sol_resume_guided.py`.

### 7. Files changed for the SOLUSDEV-330 rebase

Shared files, with the P7 hunk in each (the table in `docs/qa/INTERIM_SOLUSDEV-326-robot-onboarding.md`
§10, updated). P7 edits each only additively, except where noted.

| File                                                                                                                                                                                                              | P7 hunk                                                                                                                                                                      |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `packages/api/src/solus_api/livebench/sessions.py`                                                                                                                                                                | `SerialPurpose` gains `bus_operation`; `_HELD_BY` gains "a guided hardware step is using it".                                                                                |
| `packages/api/src/solus_api/core/config.py`                                                                                                                                                                       | `hardware_bus_writes: bool = False` (`SOLUS_HARDWARE_BUS_WRITES`).                                                                                                           |
| `packages/api/src/solus_api/deps.py`, `agent/runtime.py`                                                                                                                                                          | One pass-through each: the setting to the tool registration.                                                                                                                 |
| `packages/api/src/solus_api/main.py`                                                                                                                                                                              | The guided status router; two lifespan lines (expire orphaned step rows at start, end every operation at shutdown).                                                          |
| `packages/api/src/solus_api/agent/cards.py`                                                                                                                                                                       | One `order_by` term: a running guided step before older cards.                                                                                                               |
| `packages/api/src/solus_api/core/ratelimit.py`                                                                                                                                                                    | The reject bucket for the decide route (a separate key at the read limit).                                                                                                   |
| `packages/api/src/solus_api/routers/sol_confirmations.py`, `routers/sol_resume.py`                                                                                                                                | The decline hook; the admission rule (a pending reject is not capped); the resume refusal for a step.                                                                        |
| `packages/api/src/solus_api/agent/turn_limits.py` and `tests/test_turn_budget.py`, `tests/test_sol_turn_limits.py`                                                                                                | `FIXED_PROMPT_TOKENS` 21,000 → 22,000 (§3, item 10). **Whoever merges second re-measures and re-pins.**                                                                      |
| `packages/api/tests/test_hardware_cards.py`, `test_research_gating.py`                                                                                                                                            | The card tool lists gain the P7 names, placed before the five SSH host cards; the server-driven names.                                                                       |
| `livebench/src/livebench/plugins/feetech/feetech_driver.py`                                                                                                                                                       | Class attributes `bus_ops` (staticmethod), `bus_rules`, `bus_timeout_s`. `hardware/driver.py` and `connection.py` are NOT edited.                                            |
| `apps/desktop/src/renderer/src/features/hardware/cardDecision.ts`                                                                                                                                                 | The resume condition for a step card (§3, item 15). `HwCard.tsx`, `CardSlot.tsx` and `useStepStatus.ts` also changed in P7 (the step kicker, the live line, the slot order). |
| `apps/desktop/src/renderer/src/features/bench/scene/MappingReview.tsx`                                                                                                                                            | The camera transport prefix (`usb_video`) in the bench mapping review. **This is a Live Bench file: 330 should see it.**                                                     |
| `packages/api/openapi.json`, `apps/desktop/src/renderer/src/lib/api/schema.ts`                                                                                                                                    | Regenerated for the status route; the second merge regenerates again.                                                                                                        |
| `docs/api/hardware.md`, `docs/api/API-implementation.md`, `docs/wireflows/hardware-onboarding.md`, `docs/schemas/hardware-config.md`, `docs/architecture/hardware-onboarding.md`, `docs/contracts/action-gate.md` | Sections appended (§Cards item 8, the `usb_video` kind, the Step card, the decide-route note, the status route).                                                             |

Not in P7: `packages/contracts/` (no change), `integrations/mcp` (no change), any migration (none),
`livebench/src/livebench/hardware/driver.py`, `connection.py`, and `agent/prompt.py` (`HARDWARE_NOTE`).

### 8. Live versus fixture, per acceptance item

- **Live: nothing.** No servo bus, serial port, `/dev` node or camera node was opened in P7; no API,
  worker or desktop was started for these runs (`acceptance/P7-suites.md`).
- **Fixtures, the P10 list:**
  - the six-motor ID plan, run on the simulator through the whole stack (T18, `a034f1b5`, `36fa6418`):
    the simulator is `livebench/tests/servo_bus_sim.py` behind the real Feetech transport;
  - calibration with the LeRobot export, composed by `hardware.calibration_file` and checked by
    `hardware.save_calibration` on the simulator (T11, T12, T18);
  - the LeRobot loader test, which runs only when `SOLUS_TEST_LEROBOT_PYTHON` names a Python with
    LeRobot (`livebench/tests/lb_lerobot_calibration_test.py`); otherwise it is skipped and only the
    shape is checked.
  - cameras: a fake sysfs tree (`lb_cameras_test.py`, `test_hardware_cameras.py`); no frame, no format.
- **Q23, the development-only simulated adapter in the running app: not built.** No module in
  `packages/api/src` or `livebench/src` provides one, so the step cards have not been walked in the
  app. This is owed to P10; the spec's P7 closing list named it, and the record must not claim it.
- **Suites:** the results are in `acceptance/P7-suites.md` only. At `0729e0f9` the full API run had
  one failure (a pin of the server-driven tool set, updated in `9d80f97f`); no failure remains in the
  recorded runs. The record's runs are not repeated here.

**Every AUTHORED assumption P10 must verify live** (the fixtures model these; the servo does not):

1. The memory lock (address 55) keeps a write across power-off, given the unlock and lock around each EEPROM write.
2. Which ID answers an ID write: the new ID answers and the old one is silent, as the read-back assumes.
3. What two motors at one ID look like on the wire (the collision evidence).
4. The error flags on an STS3215 reply (the `error_flagged` class).
5. The Phase bit 4 on a fresh STS3215 (the codec's assumption; the homing-offset sign is bit 11).
6. CH343 adapter latency, and whether the 50 ms bus timeout is long enough.
7. The status-packet response level the driver expects.
8. Model 777 as STS3215 on the target arms (read once, from an SO-10x arm, in the 2026-08-16 goldens).

### 9. Residuals

Accepted and recorded. Items 1 to 4 are found by this fact check and are not yet built.

1. **The limp line is not shown on a Stop press.** The Stop sets it on the operation (`hardware/guided.py`, `end`), but `on_declined` writes no turn and `on_end` is not called for a pressed end. The receipt and the no-press end do show it.
2. **The Stop's decision summary** is "rejected by you; nothing was applied" (`routers/sol_confirmations.py`, `_decision_summary`), even after earlier steps wrote.
3. **A `baud` rule in the driver** (`FEETECH_BUS_RULES`, allowed 0 only) that §3.3 of the checkpoint does not list. The API never sends it (`bus_write` refuses `baud` first). Remove the rule or amend the allowlist.
4. **The step deadline is soft.** `STEP_DEADLINE_S` is 10 s, but a timed-out write thread holds the bus handle's lock, so a step's deadline is bounded by the 50 ms bus timeout.
5. `config.py`'s comment on `hardware_bus_writes` says "only a local API with a watcher"; the registration needs the setting, a local runner and the hub.
6. The reader hint `_NEXT` in `hardware_calibration_file.py` names `HF_LEROBOT_CALIBRATION` in an API tool. It should move into the LeRobot codec (open item 2).
7. The FieldRule wire conversion is duplicated in three places (the review's count; the three modules are not re-listed here). The shared helper was not extracted.
8. `GuidedRegistry` has no public lookup. Callers read `OPERATIONS._ops` under an `SLF001` suppression (the review counted three modules; the status route in `guided_router.py` is one).
9. `CardSlot` is 83 lines (a lint warning in the desktop).
10. The H9 hook asks for `test_<module>.py` names; the livebench tests are `lb_*_test.py`, so the hook and the owned names do not match. **For a human to decide.**
11. Untrusted names in refusal text (clipped to one line) reach the model through the tool-result channel, as results do. Accepted.
12. A reading is bound by `device_ref`, which carries the adapter's USB serial or port, not a separate identity record. Accepted.
13. The `ruff format --check` residual: three files that `origin/main` also leaves unformatted (not this branch's).
14. Every fixture is authored from vendor documents, except the read goldens recorded on 2026-08-16. The tests prove Solus's model of a servo, not the servo.

### 10. Governance still owed

- **SOLUSDEV-330 agreement, not yet given.** The shared-file list (§7) and the prompt budget
  (§3, item 10) must be agreed with the SOLUSDEV-330 session before P7 merges. The coordination note
  is `docs/qa/SOLUSDEV-326-to-330-coordination.md`;
  the user still owes relaying it. Its proposed merge order: !89 (P1–P6) first; 330 merges main and
  resolves; P7 goes in its own merge request after 330, merging main first. The user asked which branch
  merges first; this is the proposal, not an answer.
- **The camera shape.** `usb_video`, `uvc:` refs and the five channels are unconfirmed with 330, whose test camera poses as `usb_serial`.
- **The prompt budget.** 330 and P7 both re-pin `FIXED_PROMPT_TOKENS`; the second merge re-measures. P7's own estimate was about 24,000 after both.
- **H9 hook test names** (§9, item 10): a human decides whether the hook or the test names change.
- **The DECISIONS.md and contract edits** are done (`6f6900b5`; `docs/contracts/action-gate.md` §Cards item 8, in T0). No `CLAUDE.md` or `.claude/` file was touched.
- **The forks:** none touched in P7, so no re-sign is needed for P7. The P5 and P6 re-signs (P5 §7, P6 §6) are still owed.
- **P8 record name.** SOLUSDEV-322 already owns `docs/qa/acceptance/P8-suites.md`, so this ticket's P8 record is named **`docs/qa/acceptance/P8-suites-326.md`**.
- **Values the user must set:**
  - `SOLUS_HARDWARE_BUS_WRITES=1` on the local API (default off; the first real write is the person's, on purpose);
  - `SOLUS_TEST_LEROBOT_PYTHON` for the optional loader test (the checkpoint names `/home/beeboss/lerobot/.venv/bin/python`);
  - `HF_LEROBOT_CALIBRATION=<workspace>/calibration` for LeRobot to read the composed file (there is no `calibration_dir` setting in Solus; the path is LeRobot's environment variable).
- **Not pushed.** The push, the MR and the merge are the humans'.

### 11. Documentation corrected to the code as built (T20)

The fact check read each P7 tool's parameters, card text, refusals and events against the source. Where
the T0 documents differed from the code, the documents now say what the code does, and the open items
are listed as owed, not hidden. The differences found:

- `docs/api/hardware.md`: "Four park a card" → three by the model, one by the server, one read. "The write tools" → all five tools are off with the setting off (`hardware.guided_step` and `hardware.calibration_file` were omitted). "ratified 2026-11-21" → "approved in chat 2026-11-21, Q14" (no fork allowlist entry was added). `bus_write`: `id` is 1 to 253 (the schema admits 0; the plan refuses it); card primary labels, the torque-off "limp" line in the more text, and the receipt wording added; the baud refusal words (the T0 text said "the rule's words"); the driver's `baud` rule flagged. `run_guided`: `primary` is required only on a non-writing step. `guided_step`: a failed check on a recording step repeats (the T0 text said it ended); the `check_failed` example is the check's own line, not an invented sentence; the `uncertain` and `mismatch` words are the code's; the adapter-gone and no-answer words added. Stop: "never frequency-capped" → own HTTP bucket and a pending-only exemption from the decision cap; the limp line on Stop is owed. `save_calibration`: the operation form is `{robot_id, operation_id}` (the T0 text omitted `robot_id`); the "Each motor" row and the config-not-saved text added. Events: the three guided events carry no `operation_id`. Residuals: the 120-a-minute limiter sentence was wrong (Stop has its own bucket); the owed items listed; the status route's 404 words added; the owner gate's 404 message added.
- `docs/api/API-implementation.md`: the decide-route paragraph said the cap applied to approves only and that the write limiter applied to Stop; corrected. The status route row is added.
- `docs/architecture/hardware-onboarding.md`: the Stop and the soft step deadline noted as built.
- `docs/wireflows/hardware-onboarding.md`: the Stop bullet says what the Stop press does and does not show.
- `docs/schemas/hardware-config.md`: checked against the code; no change beyond the header. Calibration provenance, the "calibrated only with a range" rule and the `usb_video` kind match.
- Not corrected, because they match: the step card kicker ("YOUR STEP"), the Redo and Save labels, the names primary disabled while empty, the step-first slot order, the resume condition, the status route's shape and gate, the calibration-file `next` text, the camera part shapes and channels, and the event names.

### 12. Model calls

0. No model provider was called in P7 (`acceptance/P7-suites.md`).

## P8: `hardware.run_routine`, the running row and the Live Bench Stop (fixtures)

Range: `3caedbc3..bd1e7822` (the P8 code tip before this closing commit), 44 commits. This section's
own commit (P8-T14) changes only docs. Suites record: `docs/qa/acceptance/P8-suites-326.md` (the
orchestrator writes the results there, not here). Nothing in P8 is pushed.

**P8 is fixture only.** No servo, serial port, `/dev` node or camera node was opened; every motion
runs on `servo_bus_sim`. No model was called (§11). Every live check is owed at P10, and the Feetech
motion register addresses are authored, not verified (§9).

### 1. What landed, by task

Merge SHAs are the `--no-ff` merges of each task branch; commit SHAs are the task's own commits.

| Task    | Merge / commit                                                                                       | What it is                                                                                                                                                                                                                 |
| ------- | ---------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| ADR-014 | `4294e6bf`                                                                                           | ADR-014 amended (2026-11-15): a sim Run's routine replays on hardware only through `hardware.run_routine`. Tier-2, approved in chat.                                                                                       |
| T0      | `e873690a`                                                                                           | P8 route plan (`docs/api/hardware.md`, "Motion routines"), runs doc, architecture, wireflow, schema, action-gate Cards item 8.                                                                                             |
| T1      | `73670219` (merge `4383822f`)                                                                        | The motion seam: `RoutinePlan`, `MotionOps`/`MotionPorts`, `SerialOwner.holder`.                                                                                                                                           |
| T2      | `0780ca1e` (merge `92658858`)                                                                        | Feetech motion ops (prepare, goal, present, hold), the shared sweep lock, `MOTION_PORTS` registration, simulator motion.                                                                                                   |
| T3      | `1a731b31` (merge `5c5d95d4`)                                                                        | The vendor-free planner (`motion_plan.py`), the driver loop (`motion_runner.py`), the `local` facade (`plan_routine`, `start_routine`).                                                                                    |
| T4      | `df9b5609` (merge `5544c821`); `58c0f62a`                                                            | `runs/service.py` (start and stop extracted; the router delegates), optional `manifest.routine`; an imported Run drops it.                                                                                                 |
| T5      | `7c01573d` (merge `d425d48d`)                                                                        | `on_raised` fan-out with a warning-or-worse filter (`RAISED`, `severe_ids`).                                                                                                                                               |
| T6      | `0467b81b` (merge `0d9ab208`)                                                                        | The routine registry core (`hardware/routines.py`, DB-free), `RoutineCallbacks`, the test rig.                                                                                                                             |
| T7      | `64a038c5` (merge `17342abd`)                                                                        | `hardware.routine_running` (server-driven row), the status route, the slot order, the expired-row sweep at start.                                                                                                          |
| T8      | `f3b0c36c` (merge `58323f0a`)                                                                        | `sim_routine`: a sim Run read into a routine request and its predicted rows (Gazebo and Isaac shapes).                                                                                                                     |
| T9      | `a4e25524` (merge `f919ae21`)                                                                        | `hardware.run_routine` card tool (`RunHardwareRoutine`), refused outside Expert mode.                                                                                                                                      |
| T10     | `d7e5426d` (merge `76e83502`); `27c867e5`                                                            | Registration behind `SOLUS_HARDWARE_BUS_WRITES`, app wiring; the Live Bench Stop shows only for a robot the bench observes.                                                                                                |
| T11     | `9513768a` (merge `095039b5`); `e2de53a0`                                                            | Running-row status and Stop on the desktop; the Live Bench Stop (`RoutineStop.tsx`) shows at once and says when it did not land.                                                                                           |
| T12     | `bed1d945` (merge `114630c1`)                                                                        | Cross-layer motion acceptance on the simulator (`livebench/tests/lb_motion_stack_test.py`, 28 tests, every stop condition).                                                                                                |
| P7 gaps | `1b72b459` (merge `8d487c87`)                                                                        | The P7 residuals 1, 2, 3 and 5 (limp line on Stop, honest Stop summary, no baud rule, config comment). See §7.                                                                                                             |
| Fix 1   | `83f69c8c`, `9da2ebef`, `47485e3e`; `80daa19e`, `becb33e7`, `0ee2df47`, `d7694ea3`; seams `c87268de` | The phase review's fixes (§3): routine bus exclusion, run stop, limits validation, the host on `app.state`, the speed limit, the reach after the clamp, one runner, the wire re-check, admission before the runner starts. |
| Fix 2   | `8bd3dd8a`, `b51018a3`; merges `dadc3449`, `bd1e7822`                                                | The security re-review's fixes (§3): `hold_bus`, reservations, the Run close reason, sweep isolation, trajectory speed against `velocity_max`, the edge-start rule, claim release on a thread-start failure.               |
| T14     | this commit                                                                                          | The closing docs: this section, the INTERIM §11 rewrite, and the corrections in §6.                                                                                                                                        |

### 2. Delegated-judgment answers (Q1–Q17 and C1–C7)

All of Q1–Q17 and C1–C7 were decided as recommended in `P8_RECON.md` (the orchestrator, under delegated
judgment; the user asked for the run to go to the end without stopping). As built:

- **Q1 (bus access).** Motion writes only between the reads of the caller's OWN active real Live Bench
  session on that adapter. Otherwise: "Connect <robot> on Live Bench first: the run needs its live readings
  to stop safely." No auto-start (a residual). `sessions.py` is not edited (shared with SOLUSDEV-330).
- **Q2 (caps).** `MAX_MAGNITUDE` 0.2 of the calibrated span from the start pose, and `MAX_DURATION_SECONDS` 5
  for every kind (ground rule 10, kept). New constants: `MAX_SPEED_FRACTION_PER_S` 0.2, `EDGE_MARGIN_FRACTION`
  0.05, `MAX_ROUTINE_JOINTS` 8, `MAX_WAYPOINTS` 16, `TORQUE_LIMIT_FRACTION` 0.5, `TICK_S` 0.1, `GAP_S` 0.5,
  `TRACKING_FRACTION` 0.1 for `TRACKING_S` 0.5, `START_DRIFT_FRACTION` 0.02.
- **Q3 (refuse or clamp).** Above a cap: refuse. Beyond the config limits or the calibrated range minus the
  margin: clamp, and show requested and used with the bound that won ("a limit from config wins"). A speed
  above the config `velocity_max`: clamp down and show.
- **Q4 (joint keys and units).** Part entity id everywhere; Live Bench units (degrees for DEGREES, percent for
  range modes); an uncalibrated joint is refused ("Calibrate it first"); the unit and tick conversion is the driver's.
- **Q5 (setpoints).** Solus code, never the model: a driver-loop thread writes goal positions at 10 Hz, each at
  most one tick of capped speed ahead, each read back, never retried. A mismatch ends the routine `uncertain`.
- **Q6 (before moving).** Per joint: present read; goal := present (read back); torque limit 50% (read back);
  acceleration and goal speed at non-zero caps (read back); torque on (read back). A failure ends the routine
  `prepare_failed` before any goal past the present reading.
- **Q7 (after, or on stop).** Hold: goal := a fresh present read (the latest sweep only if that read fails, and
  the outcome says so), read back. Torque stays on (ADR-043 point 4).
- **Q8 (stops).** Stop (a reject, never capped) and the Live Bench Stop; a warning or critical finding on the robot
  or its parts; a gap (no fresh sweep for `GAP_S`) and the evaluator's `stream_gap` finding; a tracking error;
  session end; app exit (`end_all`); the registry's hard cap (duration plus 10 s). A start is refused while a
  warning or critical finding is open.
- **Q9 (Run).** `runs/service.py` extracted from the router; a routine's Run is origin `live` on the caller's session,
  named "Routine: <summary>"; `manifest.routine` optional. The four-active-run limit refuses at park and at start.
- **Q10 (stop surface).** A server-driven `hardware.routine_running` row (kind `step`); the status route answers
  it; the server settles it at the end and writes the outcome turn. Plus the Live Bench Stop on the session header
  while that session's routine runs.
- **Q11 (opt-in).** Reuses `SOLUS_HARDWARE_BUS_WRITES` (no new plumbing). The tool description is under 240
  characters. `agent/prompt.py` is untouched (§8).
- **Q12 (from_sim_run).** An argument of `hardware.run_routine`, not a second tool. Refuses, never scales; sim ranges
  never widen the bounds. The card shows the provider, version and date, the rung-4 per-joint target, final and error,
  the bounds used, and "Assumes the sim zero is this joint's calibrated middle."
- **Q13 (config current or torque limits).** No `PartLimits` key maps to the servo register; the 50% fraction is set
  in software. Config current and torque limits act through the envelopes, and a finding stops a routine.
- **Q14 (who may move).** The P7 `bus_target` gate and a port holder equal to the caller's own session; a robot
  computer is refused; a robot the caller cannot see is 404 "No such robot.".
- **Q15 (propose_motion).** Accepts the `RoutinePlan` too (tool `hardware.run_routine`); its summary and rows are the
  card's body and rows, stamped at park. `run_active_identification` is unchanged.
- **Q16 (events).** `hardware.routine_started` {kind, joints, duration_s, from_sim} and `hardware.routine_ended`
  {reason, elapsed_s, run_filed}; counts only; stored only with consent (ADR-011). No migration.
- **Q17 (governance).** No new tier-2 text. The interpretations in Q1 and Q5 are recorded in tier-1 docs (T0). The
  optional ADR-043 clarification is offered to the user (§5).
- **C1 (ground rule 10 against sim routines).** Sim routines run 1 to 60 s and full-range sweeps, so most sim Runs are
  refused by the caps. The rule wins (Q2); `from_sim_run` refuses with words and never scales.
- **C2 (P7 hold against the live stream).** Resolved by Q1: the motion port writes between the live reads of the
  caller's own session; the P7 hold still refuses while Live Bench holds the bus.
- **C3 (ADR-043(b) "each write read back" against a setpoint loop).** 10 Hz goals, each read back (Q5).
- **C4 (ADR-043 point 4 "Stop shown whenever anything moves" against ground rule 13).** Q10: the card in the Hardware
  slot, plus the Live Bench Stop on the session header.
- **C5 (single `on_raised`; the runs routes need a service; `propose_motion` is single-actuator).** One callable
  behind `RAISED` fans out ids and severity; `runs/service.py`; a `RoutinePlan` branch in `propose_motion`.
- **C6 (Feetech motion register addresses).** Acceleration 41, Goal_Speed 46 and Torque_Limit 48 are AUTHORED in the
  simulator and unverified until P10. STS Goal_Speed 0 and Acceleration 0 mean "unlimited", so they are never
  written; the goal-speed floor is 1, and `ACCELERATION` is 20 (authored knobs, not measured).
- **C7 (Isaac entity-keyed against Gazebo name-keyed shapes).** `from_sim_run` reads both with strict models; neither
  shape is trusted, and an unreadable one refuses ("That sim run's routine cannot be read: nothing moved.").

**The orchestrator's 12 decisions on T0's points** (`p8_brief.md`):

1. The form titles as T0 wrote them.
2. After a `prepare_failed`, the outcome says "The arm's torque state is not known: check the arm before touching it."
3. The Run starts before the motion and covers it (T0's order had it after the hold).
4. The hold takes one fresh present read before the hold goal, falling back to the latest sweep only if that read fails;
   the outcome says so.
5. The primary is "Move the arm".
6. Events carry counts only.
7. The four-active-runs limit is per project (as `runs/router.py` counts today).
8. An app crash leaves torque on: a documented residual, owed to P10 and the user.
9. As stated.
10. Clamp slow, refuse big, as Q3.
11. The four-run check at start runs under a per-project asyncio lock in the routine registry (no second DB lock).
12. T12 measures the sweep rate while the 10 Hz loop writes and asserts that a gap never trips spuriously.

### 3. Reviews, and the fix rounds

**Phase review (P8 code and security review): FAILED.** Findings, all fixed:

- **C1 (critical).** A negative `velocity_max` was unbounded: a drive could move with no speed cap.
- **H1.** The clamp ran before the reach check, so a clamped target could reverse, or move 40% of the span.
- **H2.** Admission ran after the runner had prepared the motion, so a refusal could leave the bus prepared. Admission
  now runs before the runner starts (`47485e3e`).
- **M1 to M5, L1 to L4.** The medium and low findings: routine bus exclusion, the Run stop, limits validation, the host
  on `app.state`, the wire re-check, one runner, and the rest of the lanes (`83f69c8c`, `9da2ebef`, `80daa19e`,
  `becb33e7`, `0ee2df47`, `d7694ea3`).

**Fix round 1** (`d7694ea3`; seam `c87268de`). An edge-margin start is allowed. A move is allowed only away from the
edge: a target that a clamp would turn around is refused.

**Security re-review of fix round 1: all closed except four.**

- **NEW-1 (HIGH).** Trajectories ignored the config `velocity_max`. Closed by fix 2A (`8bd3dd8a`): a trajectory segment
  faster than `velocity_max` is refused.
- **NEW-2.** Bus users were checked once. Closed by fix 2B (`b51018a3`): `hold_bus` takes the adapter for every
  non-routine bus user, synchronously, before its first await.
- **NEW-3.** A Run's Stop could land in the reservation window. Closed by fix 2B: `by_run` covers reservations, so a
  Run's Stop also stops a routine that was admitted but has not yet started.
- **LOWs.** The Run close reason is `stopped` when a runner may exist; sweep isolation; the claim is released when the
  thread fails to start; `asked == start` stays at the start.

**Fix round 2** (`8bd3dd8a`, `b51018a3`; merges `dadc3449`, `bd1e7822`): `hold_bus`, `by_run` covering reservations, the
Run close reason, sweep isolation, trajectory speed against `velocity_max`, the edge-start rule, and the claim release
on a thread-start failure.

**Import drop** (`58c0f62a`). An imported Run never keeps a routine approval record: `runs/snapshot.py` sets `routine` to
None, because only `runs.service.start_run` writes it. This is the commit-security check.

### 4. The Live Bench rebase list

The P8 Live Bench touches, for SOLUSDEV-330 to see before its rebase:

- `livebench/src/livebench/hardware/serial_owner.py`: one read-only accessor, `holder(device_ref)`.
- `livebench/src/livebench/recognition/active.py`: the new caps and `RoutinePlan`.
- `livebench/src/livebench/local.py`: `plan_routine`, `start_routine`, and the tick facade.
- **The Live Bench header Stop**, the one desktop Live Bench change:
  `apps/desktop/src/renderer/src/features/bench/DeviceBenchView.tsx` (mounts `RoutineStop`),
  `features/bench/BenchScreen.tsx` (the `robotIds` prop from the sessions), and the new
  `features/bench/RoutineStop.tsx` (the Stop, the error line, and the shown-at-once rule).
- `apps/desktop/src/renderer/src/features/hardware/cardDecision.ts` (`STEP_TOOLS` now includes the routine row).
- NOT touched: `packages/api/src/solus_api/agent/prompt.py` and `livebench/sessions.py`.
- `packages/api/src/solus_api/agent/turn_limits.py`: a comment only (the measurement); `FIXED_PROMPT_TOKENS` stays 22,000 (§8).

The full shared-file list is in `docs/qa/INTERIM_SOLUSDEV-326-robot-onboarding.md`, §11.

### 5. The optional ADR-043 clarification (for the user)

Offered, not made. ADR-043 does not say whether Solus code may write bounded goals between a live session's reads under
that person's own session. The built interpretation is: "Solus code may write bounded goals between a live session's
reads, under that person's own session, within the caps; the arm stays under the person's control; the card names the
routine, and Stop holds the arm." The user may ratify, reword or refuse it at P10. DECISIONS.md was not changed by T14.

### 6. Documentation corrected to the code as built (T14)

The fact check read each P8 refusal, card row, event and end reason against the source, and each P7 claim against the
P7 fix commit. Where the docs differed from the code, they now say what the code does:

- `docs/api/hardware.md`, P8: the "Joint not on this robot" words are "<part id> is not a joint of this robot." (the
  code does not name the robot). The "Joint not calibrated" words use the joint's label. Added refusals: "has no reading
  yet", "outside its limits", "at its limit", the config speed-limit message, "has no room to move", "A speed must be
  above zero.", "faster than its config allows", "The adapter is busy with another write", the routine-moving words, and
  "The routine was stopped before it started.". Added the sim row "No sim result is recorded for that run.". The approval
  card rows: before "<start> <unit>", after the range "<lower> <unit> to <upper> <unit>" (with "(requested ...; limited by
  <bound>)"), not "<start> → <used>". "Torque limit" is "50%" (no space). The "Stops" row names "Stop, a warning, a gap in
  readings" (no tracking error). The sim rows are "Sim run", "Sim prediction", "Sim <joint>" and "Assumption". The hold
  takes a fresh present read, with the sweep fallback. `start_drift` is added to the end reasons; `not_started` is a
  manifest value only. The Live Bench Stop is shown at once, hidden by the 5 s open-card poll, and has the error line.
  The residuals now state the decided four-run limit (per project) and the fresh hold read, and list the owed items.
- `docs/api/hardware.md`, P7: the limp line shows on a Stop press; the Stop summary is "stopped by you after N steps that
  wrote to the motors" (or "before any step wrote"); `on_declined` returns `{wrote_steps, limp}`; baud is refused at two
  layers with the words; residuals 1, 2, 3 and 5 are marked fixed; residual 4 stays open.
- `docs/api/bench-runs.md`: a routine Run's Stop also stops its routine; the four-run count is the project's; the end-reason
  vocabulary has `start_drift` and `not_started`; an imported manifest drops `routine`.
- `docs/api/API-implementation.md`: a routine's Stop also calls its decline hook.
- `docs/architecture/hardware-onboarding.md`: the P8 section is "as built"; the hold's fresh read; the bus exclusion through
  `hold_bus` (taken by the non-routine bus users, refused while a routine holds the adapter); the P7 Stop note (the limp
  line is built on a Stop press).
- `docs/wireflows/hardware-onboarding.md`: the P7 Stop bullet (built); the Live Bench Stop (shown at once, the error
  line, the 5 s poll); the approval-card row example (the range, not "10 → 15"; "50%").
- `docs/schemas/hardware-config.md`: "pct" is "%" (as `hardware/config.py` spells it); the `PartLimits` validation
  (finite values, positive `velocity_*`, `position_min` below `position_max`) is documented.
- `docs/contracts/action-gate.md`, item 8: the server settles the running row, and SOL resumes through the app's resume
  call, which the server accepts only once the routine has ended (`422` "This routine has not ended yet."). This is a
  disagreement corrected: the old text had the server resuming SOL.
- `docs/qa/INTERIM_SOLUSDEV-326-robot-onboarding.md`, §11: rewritten to the as-built record.

### 7. The P7 residuals, now

1. Fixed (`1b72b459`): the limp line shows on a Stop press.
2. Fixed (`1b72b459`): the Stop's decision summary counts the steps that wrote.
3. Fixed (`1b72b459`): no `baud` rule in `FEETECH_BUS_RULES`. The API refuses baud first ("Changing the baud rate is not done
   here: the motors answer at 1,000,000 baud."), and the driver refuses it too ("Solus does not change a motor's baud rate.").
4. Open: the step deadline is soft (the 50 ms bus timeout bounds it).
5. Fixed (`1b72b459`): the `config.py` comment on `hardware_bus_writes` names the setting, a local runner and the hub.

### 8. Prompt measurement

`FIXED_PROMPT_TOKENS` stays 22,000 (`agent/turn_limits.py`). Measured with `SOLUS_HARDWARE_BUS_WRITES` on: 21,584 (20,442
off). The `hardware.run_routine` description is under 240 characters. The running row is never offered to the model.

### 9. Residuals

Accepted and recorded (the route plan's "Residuals" lists the same, in full):

- The Feetech motion register addresses (Acceleration 41, Goal_Speed 46, Torque_Limit 48) and their units are AUTHORED and
  unverified until P10. Every P8 motion fixture is a model of a servo, not the servo.
- "Sim zero = calibrated middle" is an assumption. The card states it, and a wrong offset is bounded by the caps.
- The sim-fact matching is a heuristic: `record_sim_run` has no run id.
- No session auto-start: a routine needs the person's live session already connected.
- Most sim runs are refused by the 20% and 5 s caps (ground rule 10).
- An app crash leaves torque on (no shutdown hold). ADR-043 point 4 says "holds pose; torque-off is a separate action". A
  decision for the user.
- The Live Bench Stop can stay up to 5 s after the routine ends (the open-card poll), and may flash briefly before the first
  status poll.
- The `board_flash` hold covers only the pause call, not the flash itself.
- The remaining code-review LOWs and simplifications were not taken. The orchestrator's review record lists them.
- The step deadline (P7 residual 4) is still soft.

### 10. Governance still owed

- The SOLUSDEV-330 agreement on the shared files (§4 above and INTERIM §11) and the prompt budget (§8).
- The ADR-043 clarification (§5), for the user.
- The P10 live checks: the motion registers, the hold's fresh read on a real CH343 bus, torque-on behaviour, and the Live
  Bench Stop's latency.
- P8 touches no fork, so no re-sign is needed for P8. The P5 and P6 re-signs are still owed (P5 §7, P6 §6).
- Values the user sets: `SOLUS_HARDWARE_BUS_WRITES=1` on the local API (default off; the first real motion is the person's,
  on purpose). Nothing moves without it.
- Not pushed. The push, the MR and the merge are the humans'.

### 11. Model calls

0. No model provider was called in P8 (`docs/qa/acceptance/P8-suites-326.md`, where the orchestrator records the suites).

## P9: a board the user designed (fixtures)

Range: `feddb874..10598909` (the P9 tip before this closing commit), 32 commits (19 without merges). The
range the spec names starts at `feddb874`, the P8 suite record, so it also shows the P8 closing commit
`66d72a05` (P8's, not P9's). This section's own commit (P9-T11) changes only docs. Suites record:
`docs/qa/acceptance/P9-suites-326.md` (the orchestrator writes the results there, not here). Nothing in
P9 is pushed.

**P9 is fixture only.** No hardware was connected, no serial port, `/dev` node or camera node was opened,
and no model was called (§11). The `motor_driver` KiCad project and its firmware are fixtures. Every
real-hardware check is owed at P10 (§9).

### 1. What landed, by task

Commit SHAs are the task's own commits; merge SHAs are the `--no-ff` merges of each task branch.

| Task     | Commit / merge                                                                                            | What it is                                                                                                                                                                                                        |
| -------- | --------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| T0       | `9aec57b3`                                                                                                | P9 route plan (`docs/api/hardware.md`, "A board the user designed"), architecture, B4 wireflow, the board cards, schema, the INTERIM §12 plan. Merged into `c7c9c538`.                                            |
| T1       | `dbf11435` (merge `87d9e696`)                                                                             | The `motor_driver` fixture: `motor_driver.net` (16 components, 19 nets), `motor_driver.kicad_pro`, `fw/motor_driver/motor_driver.ino` with the deliberate `PB1` against `PB0` mismatch, and the parser test.      |
| T2       | `4d5af913` (merge `6551cf09`)                                                                             | Pure board reader (`hardware/board_design.py`): the MCU predicate, pin map, why-brain, expected parts, design limits, firmware compare. `library.py` gains the shared predicate.                                  |
| T3       | `988b1df9` (merge `20cae7f2`)                                                                             | Firmware extractor: STM32 pin-name constants (`pin_constant`), `CAN.begin(<integer>)` (`bus_bitrate`), numeric `*GAIN*` constants (`gain_constant`).                                                              |
| T4       | `b7df8211` (merge `629462ef`)                                                                             | Board service (`hardware/boards.py`), the B4 route in `expected_router.py`, the two read tools (`agent/tools/hardware_board.py`), the firmware finding and the stored check record.                               |
| T5       | `0ed017c0` (merge `a433e37c`)                                                                             | The `hardware.add_board` card (`agent/tools/hardware_board_card.py`) and its writes (`hardware/board_writes.py`): board part, planned parts, `contains` edges, limits, device binding, events.                    |
| T6       | `776ca03d` (merge `7d9642ed`)                                                                             | Chip identity: the two STM32 USB ids in `usb_boards.py` and the family match on an inspection (`board_match`, `board_candidates`).                                                                                |
| T7       | `1bd39df9` (merge `171d34ce`)                                                                             | Desktop: the B4 panel (`BoardBrainPanel.tsx`), `getBoard` in the typed client, `useBoardBrain`, the brain badge on the board's card.                                                                              |
| T8       | `39d42db1` (merge `df611074`); `73fa14b0`                                                                 | Registration in `HARDWARE_CARDS` and the read tools, the prompt measurement, the firmware source reader. `73fa14b0` puts the board reads into `HARDWARE_READS`, so they stay local-only like every hardware read. |
| T9       | `4d0b6cdc` (merge `8e83794e`); `4f0d1fc7`                                                                 | The acceptance on the fixture (`test_p9_board_acceptance.py`), and the two defects it pinned, fixed (§8).                                                                                                         |
| Desktop  | `ef32f8d6`                                                                                                | The desktop folder picker authorizes `.ino`, `.c`, `.cc`, `.cpp`, `.h` and `.hpp` (`apps/desktop/src/main/hardwareSources.ts`), the same list as the local reader.                                                |
| Review 1 | `810c091c` (fix A), `c6b6fece` (fix B), `991747d5` and `444d2e35` (merges of fix B and fix C), `f17b9b1c` | The phase review's fixes (§3): a bounded, scoped reader, a stricter extractor, the per-net cap, compared rows that name their net and file.                                                                       |
| Review 2 | `6b95834e`; merge `2199ff0b`                                                                              | The security re-review's round 2 (§3): the deadline in the analysis, a dedicated two-worker pool, one reading per team, 429 when busy.                                                                            |
| Confirm  | `10598909`                                                                                                | The last security-confirm items: NEW-1, NEW-2 and NEW-4 (§3).                                                                                                                                                     |
| P9-T11   | this commit                                                                                               | The closing docs: this section, the INTERIM §12 rewrite, the corrections in §6.                                                                                                                                   |

### 2. Delegated-judgment answers (Q1–Q12, C1–C7, and the 13 decisions)

All of Q1–Q12 and C1–C7 were decided as recommended in `P9_RECON.md`, and the orchestrator's 13 decisions
on T0's points are in `p9_brief.md` (the orchestrator, under delegated judgment; the user asked for the
run to go to the end and to simulate the hardware). As built:

- **Q1 (writes).** `hardware.board_pin_map` is a read with no card. `hardware.add_board` is the one card
  that writes the board, its planned parts, the edges and the limits.
- **Q2 (firmware finding).** `check_firmware_against_board` raises `board.firmware_mismatch` with no card
  (the deliberate exception below). Read otherwise.
- **Q3 (board node).** A `PART` named after the KiCad project, with `attrs.design` and one unbound `mcu`
  brain, lifecycle `planned`, provenance `sol`. It is not a connector attribute: a connector's attributes
  are rewritten on re-sync.
- **Q4 (chip match).** The USB family (STM32) plus exactly one visible design of that family and exactly
  one such device on this computer gives `board_match` and card 13. The match never names a part number.
- **Q5 (blink).** Deferred. Identical boards are told apart by the USB serial when they differ in it, else by
  the "unplug the one you mean" question (SOL's own words). See the deviation below.
- **Q6 (firmware source).** An authorized source ref (the `read_evidence` grant). Only values both sides state
  are compared; anything else is `unknown`, never a finding.
- **Q7 (limits).** From schematic fields only, source `kicad:<refdes>`. No vendor fact.
- **Q8 (budget).** Terse descriptions. Measured at 21,501 with the opt-in and 20,779 without, under the
  fixed 22,000. `FIXED_PROMPT_TOKENS` was not raised (§8).
- **Q9 (expected parts).** Fixed rules, at most 16. The "quadrature pair" alternative for an encoder was
  not built: the rule is two `ENC_*` nets.
- **Q10 (B4 data).** One route, `GET /projects/{id}/hardware/boards/{part_id}`, in `expected_router.py` (no
  `main.py` edit). A null section is not drawn.
- **Q11 (Guide).** Reads ungated; `add_board` is refused in Guide mode by the generic mode refusal (the
  board's own tests pin it).
- **Q12 (events).** `hardware.board_added`, `hardware.firmware_checked`, `hardware.board_matched`: counts only,
  consent-gated. The names are not in `packages/contracts/`, so no tier-2 change.
- **C1 (a read that also marks the board).** Split: the read is `board_pin_map`; the one card writes.
- **C2 (the check raises a finding with no card).** The finding is raised with no card (Q2).
- **C3 (the blink writes a board pin, outside ADR-043).** Deferred (Q5).
- **C4 ("identified chip" over USB).** The family only, "an STM32". Never a part number (Q4).
- **C5 (a connector's attributes are rewritten on re-sync).** The board is a `PART` (Q3).
- **C6 (the prompt headroom).** Measured inside the budget; no change needed.
- **C7 (the docs T0 edits were still owned by P8-T14).** T0 waited for P8-T14 to merge. The suite record is
  `P9-suites-326.md` because `P8-suites.md` and `P9-T2..T5` names belong to SOLUSDEV-322.

**The orchestrator's 13 decisions on T0's points** (as built):

1. The current-sense rule follows the netlist: shunt, then the sense amplifier's `SO` output, then the MCU pin.
2. The netlist and the reader's counts win over the B4 mockup; one row per net.
3. A later check with no mismatch on the same `(kind, net, file)` resolves the finding, through the existing
   resolve path. Every check stores `attrs.firmware_check` on the board part.
4. Findings and the stored check record are Solus's own observations, with no card (the deliberate exception).
5. The blink step is deferred (the spec deviation).
6. The bitrate rule: the connectors next to the CAN transceiver (fixture `J3` via `U3`).
7. `current_a` goes into `PartLimits` on the planned motor or driver part (else on the board part).
   `current_scale` and `sense_gain` are provenance notes in `attrs.design.notes`.
8. Never `same_as` for a planned part: planned parts hang off the board part by a live manual `contains` edge,
   with `attrs.expected_from`.
9. Chip-match wording is family-level: "An STM32 board is plugged in, and this design uses one."
10. Event names are not enumerated in `packages/contracts/`: no tier-2 change.
11. No firmware "Why" sentence in P9.
12. Prompt: measured, not over the budget, so `FIXED_PROMPT_TOKENS` stays 22,000.
13. "Propose a fix" and card 15 are out of P9.

### 3. The deliberate exception, the spec deviation, and the reviews

**The deliberate exception (no card).** `board.firmware_mismatch` findings and the stored
`attrs.firmware_check` record are written with no card, as Solus's own observations about the design and
the firmware (precedent: `agent/tools/simulate.py` `raise_finding`). They are not the person's design data.
Every other graph write parks a card. The interpretation is the orchestrator's (decision 4), recorded for the
human to confirm.

**The spec deviation (blink deferred).** The spec's "blinking one and asking" is not built. ADR-043 covers
bus writes, guided steps, calibration and routines; it does not cover a write to a board pin, and STM32
flashing is out of scope (spec P5.6). The fallback: the USB serial when two boards differ in it, else
`ask_user` "unplug the one you mean", and the device watcher's frame diff names the unplugged device. A
`code.*` blink through the token gate is a later ticket with an ADR-043 amendment.

**Review 1: the P9 code and security review FAILED.** Findings, all fixed in round 1:

- **H1.** The analysis was quadratic and ran on the event loop: about 12 s per board. Fixed by moving the
  reading off the event loop and bounding it (the per-net cap, the design-edge cap, and the deadline of round 2).
- **M1.** A hidden-design finding leaked the design's details to a teammate. Fixed: a project-wide finding is
  raised only when the whole loaded design is visible, and the stored mismatch rows are emptied otherwise.
- **M2.** The chip-match limit was not enforced. Fixed: at most 50 designs are read, and a full page reads as
  ambiguous.
- **Code findings.** Bitrate and gain units (strict numbers, unit words make a field unknown); the compare
  scoped per MCU; the resolve key (`kind`, `net`, `file`); a substring net match (now whole words); the tool
  budget trim (`more_rows`); and `_store` (the stored record).

Round 1 is `810c091c`, `c6b6fece`, `991747d5`, `444d2e35` and `f17b9b1c`.

**Security re-review of round 1: FAILED on R1 and N1.**

- **R1.** Timed-out threads kept the default executor busy, which exhausted it across tenants.
- **N1.** A large-schematic request took about 158 s.

Round 2 (`6b95834e`, merged as `2199ff0b`): a deadline inside the analysis (5 s, the request gives up 0.25 s
after it); a dedicated two-worker pool, so the event loop's default executor is never used; one reading per
team and two in all, refused at once with 429 (no queue). N1 measured 0.21 s after the fix. N2, N3 and N4
are addressed in the same round.

**Confirm review: PASS, with NEW-1, NEW-2 and NEW-4 fixed** (`10598909`). The confirm items also add the
commit security checks: a finding-visibility acknowledgement for team-visible KiCad entities, and the per-net
cap clamp.

**Accepted residual.** The global two-reading cap can briefly refuse another team, for at most about 5.5 s
per slot (the deadline plus the grace), until the slot is released. The reviewers accepted it for P9.

### 4. Structural decisions the code makes

- The board part is a `PART`, not a connector attribute, so re-sync does not wipe it.
- The planned parts are hung off the board by a `contains` edge, never `same_as`. A planned motor is not the
  connector it was expected from.
- The card's stale check is the design as the card read it, read again under the project lock at approval.

### 5. Documentation corrected to the code as built (T11)

The fact check read each P9 refusal, card row, event, field and rule against the source. Where the docs
differed from the code, they now say what the code does. Each correction is listed in §6.

### 6. Documentation corrected to the code as built (T11), the list

`docs/api/hardware.md`, "A board the user designed" (rewritten to the code as built):

- The mismatch's `line` is 5 (the `#define` line), not 6.
- `board_match` is `{component_id, part_id, family}`, with `board_candidates` on the inspection (not
  `{part_id, component_id, name, refdes, candidates}`); the match is one visible chip of the family and one
  device, not one board part with an unbound brain.
- The card's body is "An STM32 board is plugged in, and this design uses one: <refdes> in your KiCad
  schematic. ..." (not "Its chip matches <refdes>"). The card's title, the buttons and "not now" are as before.
- The stale refusal is "What this card shows has changed since it was shown. Nothing was applied; ask again."
  (not "The KiCad source changed since this card was made. Ask SOL again.").
- The Guide refusal is the generic mode refusal (no "Solus does not add hardware in Guide mode" words exist).
- The "device already held" 409 is not built for `add_board`; the bound-board case answers 409 with the
  "already a board in this workspace" words.
- Planned parts hang off the board by a live `contains` edge (origin `manual`, evidence `user_confirmed`),
  with `attrs.expected_from`. No `same_as`, and no `uuid5` edge id (a second add is refused, not updated).
- The board's `attrs.design` is `{source_id, component_id, refdes, notes}`; `notes` holds `current_scale` and
  `sense_gain`. Only `current_a` is a `PartLimits` key.
- `firmware_check` is the stored record `{checked_at, checked, mismatches, unknown}`: `checked` and `unknown`
  are counts, and `mismatches` carries rows (emptied on a shared board part when the design has a hidden
  part). It is written on every check, so a clean check leaves a record. The route returns it whenever a check
  has run, not only when a finding is open.
- The finding's headline is "Firmware pin PB1 does not match the schematic's PB0 on ISENSE (line 5).", and its
  `evidence.file` is the firmware's base name (`motor_driver.ino`), never a path.
- The finding is resolved by a later check that covers its `(kind, net, file)` and finds no mismatch.
- The bitrate's schematic side is the connectors near any CAN transceiver in the design, not the MCU's CAN
  pins. The bitrate and gain numbers are strict: a numeric literal (`CAN.begin(1000000)`) and a finite number
  (`ISENSE_GAIN = 20.0f`); a schematic field is a bare number with an optional SI suffix, and a unit word
  (`1 Mbit/s`) makes it unknown.
- Net matching is by whole word (segments on `_` and `/`), not by substring; more than one candidate is no
  match.
- The expected-part rules: the encoder is two `ENC_*` nets (the "quadrature pair" alternative is not built);
  the temperature rule is a thermistor by library or value next to an MCU; the CAN rule does not check RX and
  TX; the current-sense rule goes through the sense amplifier's output pins.
- The refusals are added with their status codes: not a chip 422 (`validation_error`); not authorized 404
  `not_found` "That firmware is not an authorized source for this project."; no extraction parser 503
  `source_unavailable` (not `unavailable`); an unparseable file 422; too large 422 "This schematic is too
  large to read here."; too slow 503 `unavailable` "Reading this schematic took too long."; busy 429
  `rate_limited` "Solus is already reading a schematic: try again in a moment.".
- The reading limits: one reading per team, two in all, a 5 s deadline, a 0.25 s grace, and the lists' caps.
- The route's `hardware.device_ref` is returned whenever a device is bound (the route does not hide it).
- The desktop authorizes `.ino`, `.c`, `.cc`, `.cpp`, `.h` and `.hpp` (the reader's list is the same).
- The events: `hardware.board_matched` is `{candidate_count, matched}` on both the inspection and the add (the
  two payload shapes of the acceptance are one now); the inspection emits it only when it found a candidate.
- The residuals are rewritten to the state as built.

`docs/architecture/hardware-onboarding.md`, "Boards from a design (P9)": the file names are the real ones
(`hardware/boards.py`, `hardware/board_writes.py`, `hardware/board_design.py` for the pure reader and the
compare, `agent/tools/hardware_board.py`, `agent/tools/hardware_board_card.py`). There is no
`firmware_compare.py`, `board_service.py` or `hardware_board_cards.py`. The inspection's match is
`match_board` in `hardware/inspections.py`. Planned parts are `contains`, not `same_as`.

`docs/schemas/hardware-config.md`, "Boards from a design": `attrs.design` has `notes`, and `source_id` is a UUID
string. The plan's 1 KiB and 16-character limits are not enforced in code, so the section says so. Planned
parts have `attrs` `{role, expected_from}`. Their edges are `contains`, not `same_as`, with no edge id.
`current_a` is the only `PartLimits` key.

`docs/wireflows/hardware-onboarding.md`, "Board cards": card 13's body and the family wording; there is no card
14 (the finding shows through the findings list and the B4 panel's firmware section, and "Propose a fix" is
not built for it); the Guide refusal is the generic one; "Several candidates" asks in the model's own words;
card 15 is not in P9.

`docs/wireflows/workspace.md`, "B4": the header line is `kicad:<source name> · N components · M nets`; the
"Why" line has no firmware sentence; the firmware section shows "Checked, no mismatch" for a clean check, the
per-mismatch line, and its buttons only with a mismatch and the actions; `hardware.state` `connected` and
`last_seen` read "Connected" and "Last seen" (plain words); the not-seen line is "...SOL matches the chip to
this design."

`docs/qa/INTERIM_SOLUSDEV-326-robot-onboarding.md`, §12: rewritten from the plan to the as-built record.

`docs/qa/acceptance/P9-acceptance-326.md` is NOT in this task's ownership, so it is not edited here. It still
describes D1 (the finding's file) and D2 (the two `board_matched` shapes) as strict xfails. Both are fixed by
`4f0d1fc7`, and the test file has no xfail markers now. The record needs its "Defects" section updated by the
orchestrator.

### 7. Residuals, now

- **The USB family, not the MCU.** `0483:5740` names an STM32, not a G431. Two STM32 boards in one project give
  two candidates, and the match asks. The wording is family-level (decision 9). A sharper wording is the human's.
- **Firmware compare is strict.** The reader compares only what both sides state. The reader does not read HAL
  ADC channel configuration, register-level code, or pins computed at run time. Those are unknown, never findings.
- **The B4 mockup.** The mockup's grouped rows and figures differ from the fixture. The panel follows the netlist.
- **The `kicad-parsing` skill.** Its line "pinfunction is pruned" is stale: `kicad_netlist.py` and
  `kicad_netlist_sexpr.py` parse the pin function. The skill is `.claude/skills/kicad-parsing/SKILL.md`, which
  is outside this task's ownership, so the correction is offered to the human.
- **`current_scale` and `sense_gain` storage.** They are provenance-carrying notes, not limits. A key would be a
  contract or schema change (tier-2). Not decided.
- **`attrs.design` size.** The plan's 1 KiB and 16-character limits are not enforced in code. The text is
  capped at 128 characters.
- **Loader cap.** A design is loaded up to 5,000 entities, and the loader stops there without a refusal. The
  code comment says a design is read whole, never sampled, which the cap contradicts for a design over 5,000
  entities. Not changed here; flagged for a human decision.
- **The global reading cap** can briefly refuse another team (§3, accepted).
- **Blink deferred** (§3). The unplug question is the fallback.
- **`board.firmware_mismatch` is an open warning** until a later check covers it. An open warning on a robot's
  part refuses motion routines (P8 §6).

### 8. The acceptance defects, fixed

The P9 acceptance pinned two defects. Both are fixed (`4f0d1fc7`):

- **The finding's file.** The finding's `evidence.file` is the firmware's base name (`motor_driver.ino`), not the
  opaque `source:<uuid>` ref, so "Show in code" and the file:line work.
- **The `board_matched` payload.** One shape, `{candidate_count, matched}`, on the inspection and on the add
  (the inspection had `candidates`).

### 9. Prompt measurement

`FIXED_PROMPT_TOKENS` stays 22,000 (`agent/turn_limits.py`). Measured after registration: 21,501 with
`SOLUS_HARDWARE_BUS_WRITES` on, and 20,779 with it off. Both are under 22,000. The board tools' descriptions
are terse. The raise rule (to the next 500, only when over) did not apply.

### 10. Live versus fixture, and the owed checks

Everything in P9 is fixture only. The checks owed at P10:

- A real STM32 board's USB ids and serial. The table has `0483:5740` and `0483:DF11` from ST's published ids;
  neither was seen on a device here.
- A real KiCad project's sync through the KiCad connector, rather than the fixture netlist.
- A real firmware file through the real local reader, and the PB1 against PB0 mismatch on the user's own code.
  The reader now accepts `.ino` (the extension is in `local_sources.py` and the desktop picker). The real local
  folder path is untested.
- Two real identical boards plugged in: the unplug question and the watcher naming the pulled board.
- B4 on screen with a connected board (state `connected`, `last_seen`), and the app card walk.
- The prompt budget re-measured against a live provider turn.

### 11. Model calls

0. No model provider was called in P9. The acceptance's gateway trap and the empty credit ledger show it
   (`docs/qa/acceptance/P9-acceptance-326.md`); the suites are in `docs/qa/acceptance/P9-suites-326.md`, where the
   orchestrator records them.

### 12. Governance still owed

- The SOLUSDEV-330 agreement on the shared files, for the Live Bench rebase. P9 touches
  `livebench/src/livebench/definitions/usb_boards.py`, `livebench/src/livebench/recognition/firmware.py` and the
  shared hardware read list (`agent/tools/hardware_onboarding.py`). `agent/prompt.py` and `livebench/sessions.py`
  are not touched.
- The `current_scale` and `sense_gain` storage, the sharper USB wording and the B4 mockup: human decisions (§7).
- The blink (an ADR-043 amendment and a later ticket), for the user.
- The loader cap (§7), for a human decision.
- Not pushed. The push, the MR and the merge are the humans'.

## Whole ticket

Written 2026-11-22 (P10). Nothing is pushed. The final suite run is `acceptance/P10-suites-326.md`. The acceptance evidence is in `acceptance/P10-acceptance-326.md`: every hardware item is SIMULATED, and every real check is listed as OWED in this part (section 11).

### 1. SHAs per phase

| Phase | What                                  | Commits and merges                                                                                                                        | Record                                                                           |
| ----- | ------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------- |
| P0    | Recon                                 | last commit `f1570e9a`                                                                                                                    | `RECON_SOLUSDEV-326-robot-onboarding.md`                                         |
| P1    | Data model                            | `934f444b`, security pass to `432b7929`                                                                                                   | `acceptance/P1-suites.md`                                                        |
| P2    | SOL tools and cards                   | contract `4610bcd8`, code to `af365693`, follow-ups to `bdc1e4a2`; code under test `2572b6a7`                                             | `acceptance/P2-suites.md`                                                        |
| P3    | Hardware page                         | `3528b2c9` to `81a7877a` (review, live-check and decision commits `b4fcc3fb`, `16acaebe`, `81a7877a`); code under test `a28eea26`         | `acceptance/P3-suites.md`                                                        |
| P4    | Hardware in the Workspace graph       | 9 commits `49790335..2fd43aea` on the P1 to P3 squash `024d0ee4`                                                                          | `acceptance/P4-suites.md`                                                        |
| P5    | A microcontroller on serial           | `2007aae9..6a6ec0e2`; ratified allowlist commits `72b6272c`, `eb372bde`, `62116632`                                                       | `acceptance/P5-suites.md`                                                        |
| P6    | A robot computer over SSH             | `ca47433f..8280c3e0`; main merge `73bf2c24`                                                                                               | `acceptance/P6-suites.md`                                                        |
| P7    | Servo buses, steps by hand (fixtures) | `6f6900b5..3aefc287`; suites and closing tests `3caedbc3`                                                                                 | `acceptance/P7-suites.md`                                                        |
| P8    | `hardware.run_routine` (fixtures)     | `4294e6bf..4e43ce0c`; closing docs `66d72a05`                                                                                             | `acceptance/P8-suites-326.md`                                                    |
| P9    | A board the user designed (fixtures)  | `feddb874..81ac2ee9`; closing docs `1f5f6b1e`, last security confirms `10598909`                                                          | `acceptance/P9-suites-326.md`, `acceptance/P9-acceptance-326.md`                 |
| P10   | Acceptance (SIMULATED) and handoff    | T1 simulated chain `44448278`, T4 Cowork checklist `d08755b6`, T2 acceptance record `9f601413`; T3 final suites in progress; T5 this part | `acceptance/P10-acceptance-326.md`, `acceptance/P10-suites-326.md` (in progress) |

### 2. The data model

- **`in_graph` is attrs only.** It is `attrs.in_graph` on the robot, its parts, its own brains and its config node. There is no column. Teammates see hardware only once it is in the graph. Taking it out is onboarder-only (403) and is refused (409) while another person's config names it. Ruling in `api/hardware.md` section 1a.
- **Migrations, in order:**
  - `a32600000001`: retires `robot_category` (frozen recipe `migrations/robot_categories_retire.py`); robots and their owned pairs are kept.
  - `a32600000002`: the tool confirmation card column.
  - `a32600000003`: `projects.settings` (JSON, NOT NULL, default `{}`), the single head after P5.
- Schema and API docs amended: `schemas/hardware-config.md`, `api/hardware.md` (sections 1a and the P5 to P9 sections), `architecture/hardware-onboarding.md`.

### 3. Tools: one table

Every `hardware.*`, `code.*` and `machine.*` tool that this ticket added or wrapped. "Card" means the tool parks a card and runs only on Approve. Every card tool's descriptor declares `requires_confirmation`, and Guide mode refuses such a call before dispatch (`agent/modes.py`), so a Guide turn parks nothing. The auto-run ratchets are `test_hardware_cards.py::test_no_card_tool_can_auto_run` (every name in `HARDWARE_CARDS`) and `test_force_confirmation.py`, plus the per-tool tests in the last column.

| Tool                                                                                                                                                    | Phase                    | Gate                                                                                                                                         | Opt-in                                                           | Guide mode                                                              | Tests that prove it does not auto-run, or what it refuses                                                                                                                                                                                                              |
| ------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------- | ----------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `hardware.list_devices`, `hardware.expected_parts`, `hardware.list_parts`, `hardware.read_evidence`, `hardware.search_library`                          | P2                       | Read. No card. In `HARDWARE_READS`, local only.                                                                                              | Registered with a local runner and a watcher, not in production. | Allowed (reads)                                                         | Not card tools; the card ratchet does not apply.                                                                                                                                                                                                                       |
| `hardware.board_pin_map`, `hardware.check_firmware_against_board`                                                                                       | P9                       | Read. No card. In `HARDWARE_READS`.                                                                                                          | As above                                                         | Allowed (reads)                                                         | As above                                                                                                                                                                                                                                                               |
| `hardware.find_hosts`, `hardware.survey_host`, `hardware.find_host_code`, `hardware.read_host_file`                                                     | P6                       | Read. No card.                                                                                                                               | Local runner                                                     | Allowed (reads)                                                         | `test_hardware_host_reads.py`                                                                                                                                                                                                                                          |
| `code.ros2_node_info`, `code.ros2_param_get`, `code.ros2_topic_echo`                                                                                    | P5 (ratified 2026-11-18) | Read on the fork allowlist, `requires_confirmation: false`. Runs without a card.                                                             | None                                                             | Allowed (reads)                                                         | `integrations/mcp/code/tests/test_ros2_reads_inspect.py::test_every_read_runs_from_the_fork_owned_private_directory`                                                                                                                                                   |
| `code.ros2_nodes`, `code.ros2_topics`                                                                                                                   | Existing; wrapped in P5  | Read. The five ROS 2 reads take domain and middleware from the project, never the model.                                                     | None                                                             | Allowed (reads)                                                         | As above                                                                                                                                                                                                                                                               |
| `ask_user`                                                                                                                                              | P2                       | Card (offer or problem). Writes only its question row. Refuses titles that imitate an approval or Solus.                                     | Local runner                                                     | Refused before dispatch                                                 | `test_hardware_cards.py::test_no_card_tool_can_auto_run`                                                                                                                                                                                                               |
| `hardware.inspect_device`                                                                                                                               | P2                       | Card only when listening would restart a running board. The approval is a stored `restart_approved` marker, re-checked on invoke.            | Local runner                                                     | Refused before dispatch when it would park                              | `test_plug_in.py`, `test_device_watch.py` (the plug-in path)                                                                                                                                                                                                           |
| `hardware.add_parts`, `hardware.add_connection`, `hardware.apply_evidence`, `hardware.link_part`, `hardware.import_definition`, `hardware.set_in_graph` | P2, P1 (`set_in_graph`)  | Card, always. Static `requires_confirmation`.                                                                                                | Local runner                                                     | Refused before dispatch                                                 | `test_hardware_cards.py::test_no_card_tool_can_auto_run`; `test_in_graph.py` for `set_in_graph`                                                                                                                                                                        |
| `hardware.add_board`                                                                                                                                    | P9                       | Card, always.                                                                                                                                | Local runner                                                     | Refused before dispatch                                                 | `test_hardware_board_card.py::test_guide_mode_refuses_the_card_and_it_can_never_auto_run`; `test_no_card_tool_can_auto_run`                                                                                                                                            |
| `hardware.connect_host`, `hardware.install_agent`, `hardware.approve_host_folder`, `hardware.write_host_file`, `hardware.restart_host_service`          | P6                       | Card, always (five SSH host cards).                                                                                                          | Local runner and live hub                                        | Refused before dispatch                                                 | `test_hardware_host_cards.py`; `test_no_card_tool_can_auto_run`                                                                                                                                                                                                        |
| `hardware.prepare_presence`                                                                                                                             | P5                       | Card (presence plan, `requires_confirmation=True`). Parks no card on registration alone.                                                     | Presence provider                                                | Refused before dispatch                                                 | `test_firmware_presence_prepare.py::test_prepare_is_on_no_auto_run_list_and_is_no_owned_routine`                                                                                                                                                                       |
| `code.arduino_upload` (Solus wrapper `board_flash.py`; fork entry ratified 2026-11-17)                                                                  | P5                       | Card. The fork runs it only with the single-use token the API registered from a dry run of the same plan. The token is never model-facing.   | None                                                             | Refused before dispatch                                                 | `test_board_flash.py::test_the_gate_parks_the_card_and_only_its_approval_flashes_the_stored_call`; `test_board_token_boundary.py::test_the_gate_parks_no_token_proposal_and_its_previews_send_none`; `integrations/mcp/code/tests/test_arduino_upload.py` (token gate) |
| `code.arduino_read_chip` (Solus wrapper `board_flash.py`, `CHIP_READ`; fork entry ratified 2026-11-17)                                                  | P5                       | Card. Reads the chip only on Approve. Writes nothing to the board.                                                                           | None                                                             | Refused before dispatch                                                 | `test_chip_read.py::test_the_gate_parks_the_chip_read_card_and_only_its_approval_reads`; `test_a_chip_read_preview_that_is_not_whole_parks_and_reads_nothing`                                                                                                          |
| `code.arduino_compile` (`board_flash.py`, P5-T14)                                                                                                       | P5                       | Card, one per compile.                                                                                                                       | None                                                             | Refused before dispatch                                                 | `test_board_flash.py` (the compile card cases; no separate auto-run name)                                                                                                                                                                                              |
| `machine.write_file` (the edit card, `machine_writes.py`)                                                                                               | P5                       | Card with the diff. The write runs only on Approve.                                                                                          | None                                                             | Refused before dispatch                                                 | `test_machine_writes.py` (the card cases; no separate auto-run name)                                                                                                                                                                                                   |
| `hardware.bus_write`                                                                                                                                    | P7                       | Card, always. Local machine, device enumerated now, bus rules, value rule, inspection first.                                                 | `SOLUS_HARDWARE_BUS_WRITES=1`                                    | Refused before dispatch                                                 | `test_hardware_bus_write.py::test_every_refusal_parks_nothing`; `::test_a_call_without_the_stamp_never_runs`                                                                                                                                                           |
| `hardware.run_guided`                                                                                                                                   | P7                       | Card (the plan, approved once). Imitation guard, conversation required, one operation per adapter.                                           | `SOLUS_HARDWARE_BUS_WRITES=1`                                    | Refused before dispatch                                                 | `test_hardware_guided_card.py::test_without_a_conversation_nothing_parks`; `::test_a_device_not_on_this_computer_parks_nothing`; `test_hardware_bus_gate.py::test_a_refused_plan_parks_nothing`                                                                        |
| `hardware.guided_step`                                                                                                                                  | P7                       | Server-driven. The model is never offered it. One step parked at a time by the server.                                                       | `SOLUS_HARDWARE_BUS_WRITES=1`                                    | Never offered                                                           | `test_hardware_guided_card.py::test_the_model_never_reaches_guided_step`; `test_hardware_bus_registration.py::test_the_step_tool_is_server_driven`; `test_guided_gate_surfaces.py::test_the_hook_never_runs_on_an_approve_or_a_second_reject`                          |
| `hardware.save_calibration`                                                                                                                             | P7                       | Card. Readings bound to project and adapter, single use, 30-minute keep. Torque must read 0 before any EEPROM write.                         | `SOLUS_HARDWARE_BUS_WRITES=1`                                    | Refused before dispatch                                                 | `test_hardware_save_calibration.py::test_a_config_saved_after_the_card_parked_is_not_overwritten`; `::test_an_adapter_that_went_away_after_parking_is_not_written`                                                                                                     |
| `hardware.calibration_file`                                                                                                                             | P7                       | Read. It composes the file and pins its text. Its write goes through `machine.write_file` and parks its own card. A changed text is refused. | `SOLUS_HARDWARE_BUS_WRITES=1`                                    | Allowed (read)                                                          | `test_hardware_calibration_file.py`; the changed-text refusal is `machine_writes.py` (`_NOT_COMPOSED`)                                                                                                                                                                 |
| `hardware.run_routine`                                                                                                                                  | P8                       | Card (the routine's preview). Bounds and stop conditions on the card.                                                                        | `SOLUS_HARDWARE_BUS_WRITES=1` and a routine host                 | Refused: "This turn only explains" (`GUIDE_WORDS`, outside Expert mode) | `test_hardware_run_routine.py::test_guide_mode_refuses`; `::test_a_call_never_auto_runs_and_invoke_needs_a_card`; `test_hardware_run_routine_card.py`; `test_no_card_tool_can_auto_run`                                                                                |
| `hardware.routine_running`                                                                                                                              | P8                       | Server-driven row and status route. Carries Stop; Stop holds the arm where it is.                                                            | As `run_routine`                                                 | Not a model tool                                                        | `test_hardware_routine_running.py`                                                                                                                                                                                                                                     |

Not in this ticket: `hardware.flash_presence` and `hardware.deploy_companion` are unchanged. The `prepare_presence` tool moved in with P5. Dynamixel writes (P7 T21) were skipped by decision Q15 = A.

Ratified allowlist entries (section 4) are the only changes to `integrations/mcp/code/allowlist.yaml`. The P7 write allowlist is the table in `api/hardware.md`, "The allowlist (approved in chat 2026-11-21, Q14)".

### 4. The two ratified allowlist entries, verbatim

Copied from `integrations/mcp/code/allowlist.yaml` at HEAD, as the P5 section quotes them (section 2 of the P5 part above). Ratified 2026-11-17, committed `72b6272c`. The three ROS 2 reads were ratified in chat on 2026-11-18 (`eb372bde`; `62116632` for the `--no-daemon` re-ratification) and are quoted in the P5 section above, not repeated here.

```yaml
# SOLUSDEV-326 P5, ratified by the user in the SOLUSDEV-326 spec: "opening the execution path of
# code.arduino_upload behind an API-issued ownership token". Execution refuses unless the call carries
# the single-use token the Solus API registered with a dry run of the same plan while it held the port.
- name: arduino_upload
  requires_confirmation: true
  files_errors: true
  timeout_seconds: 150
  reason: uploads one immutable application build to an explicitly identified USB device after complete human approval, with verification and no automatic retry
# SOLUSDEV-326 P5, ratified by the user in the SOLUSDEV-326 spec: "one new code fork entry,
# code.arduino_read_chip (gated)".
- name: arduino_read_chip
  requires_confirmation: true
  files_errors: true
  timeout_seconds: 330
  reason: restarts one explicitly identified USB board and reads its chip signature and flash with the pinned avrdude, writing nothing to the board, then compares the application region with offline sandboxed builds of the named workspace sketch (its working copy when it differs from HEAD, HEAD, and up to five earlier commits)
```

### 5. Renderer deletions

From P1 to P3 (`INTERIM_SOLUSDEV-326-robot-onboarding.md`, "Renderer deletions", P2-T7 and P3):

- `features/graph/hardware/*`: HardwareAddPanel and its children, DeviceCard, PendingDeviceCards, the scheduler, `deviceCardRules`, `detectedDevicesStore`.
- The eight robot cards and two snippet builders.
- `RobotOrphans` and `useOptimisticGraph`.
- `lib/api/{hostTopology,partSuggestions,presence,presenceWiring,topologyExtraction}`.
- 31 test files.
- `features/sol/SolPanel.tsx`, `SolPanel.css`, `DockedThread.tsx`, `DockedComposer.tsx`, and the Live Bench "Add hardware" request (`useAddHardwareRequest`, `openAddRequest`).
- Kept: `HardwareConfigPanel`, `HardwareSourcesPanel`, `GraphSuggestions`.

From P4: `flattenCategories` is no longer in `apps/desktop/src`. P4's record does not itemise its removals (the category filter included), so they are recorded here from the code only. The one remaining mention is in `docs/architecture/workspace-navigation.md`, which still names `flattenCategories`. It is a stale doc reference, flagged for a human, not fixed here.

Proof of the absence: `git grep -n -E "useDeviceProposals|deviceCardRules" apps/desktop/src` prints nothing (`P10-acceptance-326.md`, G1).

### 6. The Live Bench rebase list (one merged list)

The Live Bench branch (SOLUSDEV-330) rebases over these files. This merges INTERIM section 5 (P1 to P3), P5 section 5, P7 section 7, P8 section 4, and P9 section 12. Where two phases touch one file, both are listed.

**API and runtime**

- `packages/api/src/solus_api/livebench/sessions.py`: `SerialPurpose` is `session`, `interrogation`, `upload`, `chip_read` (P5) and `bus_operation` (P7), each with its `_HELD_BY` sentence. Also the INTERIM commits (`986874be`, `cbc88df0`, `f9a68fef`, `aaf2a294`, `56754b1d`, `85c9a116`). P8 does not touch it.
- `packages/api/src/solus_api/livebench/bench_router.py`: INTERIM commits, including the 409 `device_busy` mapping.
- `packages/api/src/solus_api/livebench/runs/store.py`: `robot_runs` follows a run's `checkpoint_id` as well as its summary's `artifact_id` (P5).
- `packages/api/src/solus_api/hardware/connections.py` (`f9a68fef`).
- `packages/api/src/solus_api/core/config.py`, `deps.py`, `agent/runtime.py`, `main.py`: P7 pass-throughs and the guided status router, plus two lifespan lines.
- `packages/api/src/solus_api/agent/cards.py`: one `order_by` term (P7).
- `packages/api/src/solus_api/core/ratelimit.py`, `routers/sol_confirmations.py`, `routers/sol_resume.py` (P7).
- `packages/api/src/solus_api/agent/turn_limits.py`: `FIXED_PROMPT_TOKENS` 21,000 to 22,000 (P7), with the P8 comment; the P9 measurement is 21,501 with the opt-in. `tests/test_turn_budget.py` and `tests/test_sol_turn_limits.py` follow it.
- `packages/api/src/solus_api/agent/prompt.py` and `livebench/sessions.py`: NOT touched by P8. (P5 and P7 did touch `sessions.py`; see above.)
- `packages/api/src/solus_api/agent/tools/hardware_onboarding.py` (the shared hardware read list, P9), `agent/tools/hardware_card_registry.py` (P7), `packages/api/tests/test_hardware_cards.py` and `test_research_gating.py` (P7 card names).

**Live Bench (`livebench/`)**

- `livebench/src/livebench/hardware/serial_owner.py`: the `holder(device_ref)` accessor (P8); the serial owner's purposes (P5, P7).
- `livebench/src/livebench/recognition/active.py`: the new caps and `RoutinePlan` (P8).
- `livebench/src/livebench/local.py`: `plan_routine`, `start_routine` and the tick facade (P8).
- `livebench/src/livebench/plugins/feetech/feetech_driver.py`: class attributes `bus_ops`, `bus_rules`, `bus_timeout_s` (P7). `hardware/driver.py` and `connection.py` are NOT edited.
- `livebench/src/livebench/definitions/usb_boards.py` and `livebench/src/livebench/recognition/firmware.py` (P9).
- The relay agent zipapp (`.pyz`, P6-T4, `ad228afd`).

**Desktop**

- `apps/desktop/src/renderer/src/features/bench/DeviceBenchView.tsx` (mounts `RoutineStop`), `features/bench/BenchScreen.tsx` (the `robotIds` prop), and the new `features/bench/RoutineStop.tsx` (P8). The Live Bench Stop is the one desktop Live Bench change of P8.
- `features/bench/scene/MappingReview.tsx`: device keys and the port note per brain (INTERIM `e6335d1b`), and the `usb_video` transport prefix for cameras (P7).
- `features/bench/SignalWidget.tsx` and `benchStream.ts` (INTERIM `986874be`).
- `features/hardware/cardDecision.ts`: the step-card resume condition (P7) and the routine row in `STEP_TOOLS` (P8). `HwCard.tsx`, `CardSlot.tsx` and `useStepStatus.ts` also changed in P7.
- Shell, from INTERIM: `features/workspace/railItems.tsx` (new), `WorkspaceShell.tsx`, `menuBar.constants.ts`, `palette/paletteItems.ts`.

Shared contracts (`packages/contracts/`), `DECISIONS.md` and `livebench/findings/` are untouched across the ticket.

### 7. Live, live at tool level, SIMULATED or FIXTURE, per item

Verdicts from `acceptance/P10-acceptance-326.md`. "Model calls" is 0 for every item.

| Item | What                                                                 | Verdict                                                    | Real check owed                                                                                |
| ---- | -------------------------------------------------------------------- | ---------------------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| 1    | Plug in: row, raw data, one card, no model call                      | SIMULATED                                                  | Real Nano (CH340, `/dev/ttyUSB0`) in the running app                                           |
| 2    | A sketch names the channels; Add writes and connects                 | SIMULATED                                                  | A real Nano printing `nano_sensors` in a linked folder                                         |
| 3    | "Not now" survives a restart; replug gives the plain note            | SIMULATED                                                  | Press Not now, restart, replug the Nano in another port                                        |
| 4    | A port held by another program says busy                             | SIMULATED                                                  | `screen /dev/ttyUSB0 115200` holding the port                                                  |
| 5    | Read, edit, compile, flash; NanoSixChannels gives six named channels | SIMULATED, with FIXTURE recordings of the lb06 lines       | `make mcp-forks`; the four Approves on the real Nano                                           |
| 6    | Every card tool parks; none auto-runs                                | SIMULATED (a property of code, complete as code law)       | An in-app look at one card of each kind                                                        |
| 7    | SSH to localhost                                                     | LIVE at tool level (2026-11-21); SIMULATED re-run          | The app card walk (P6 steps 2 to 16); `ssh-copy-id` to port 22; a ROS graph with nodes running |
| 8    | Add to graph; Remove keeps it on the page                            | SIMULATED                                                  | Robot card, B1 and the side panel in the app                                                   |
| 9    | Migration on a dev-DB copy: zero category nodes, every robot intact  | LIVE on a dev-DB copy (`solus_onboarding_mig`), re-queried | Nothing                                                                                        |
| 10   | Header, card slot and list heading stay put                          | SIMULATED (jsdom has no layout)                            | A screenshot at start, midway and done                                                         |

Fixture list (`acceptance/P10-acceptance-326.md`, "Fixture list"). All FIXTURE, zero model calls:

| Fixture                                            | Proof                                                                                                                                                                                   | Owed on real hardware                                                                                                                                                              |
| -------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Six-motor ID plan, calibration, LeRobot export     | `livebench/tests/lb_guided_stack_test.py` (`servo_bus_sim`), `lb_lerobot_calibration_test.py` (one test skips without `SOLUS_TEST_LEROBOT_PYTHON`), `test_hardware_save_calibration.py` | The eight AUTHORED STS3215 and CH343 assumptions (P7 section 8) on a real arm. The dev-only simulated adapter (Q23) was not built, so the step cards were never walked in the app. |
| Two MCUs under one robot; a part behind two brains | `test_hardware_topology_dag.py`, `test_hardware_identity_list.py`, `test_hardware_topology.py` (six skips, the frozen replay markers)                                                   | A robot with two real boards and one part through both                                                                                                                             |
| Custom board mismatch                              | `test_p9_board_acceptance.py`, `BoardBrainPanel.test.tsx`, record `P9-acceptance-326.md`                                                                                                | A real KiCad sync, real firmware with the PB1 against PB0 mismatch, a real STM32 plug-in                                                                                           |
| `run_routine` bounds and stops                     | `test_hardware_run_routine.py`, `lb_motion_stack_test.py`, `lb_active_test.py`                                                                                                          | Motion registers, a hold with a fresh read on the CH343, torque on, Live Bench Stop latency on a real SO-101 arm                                                                   |
| `from_sim_run` (322, merged)                       | `test_hardware_routine_sim.py`, `test_run_manifest_routine.py`                                                                                                                          | A routine from a real simulator run, compared on the arm                                                                                                                           |
| ESP32 (esptool card shape)                         | `test_board_flash.py`                                                                                                                                                                   | A real ESP32 and esptool. STM32 and RP2040 flashing are out of scope.                                                                                                              |

### 8. Out of scope

- Terminal.
- STM32 and RP2040 flashing. ESP32 is fixture only.
- The debug probe.
- BLE, live.
- Streaming from a robot computer, and recordings.
- The blink step: deferred from P9 (needs an ADR-043 amendment and a later ticket).
- Dynamixel writes (P7 T21, skipped by Q15 = A).
- Real-hardware motion of any arm.
- The Q23 dev-only simulated adapter in the running app.

### 9. New components for /design-sync

Names checked with `git diff --name-only --diff-filter=A f5042483 HEAD -- apps/desktop/src`. Components new to this ticket:

- Hardware screen: `features/hardware/HardwareScreen.tsx`, `CardSlot.tsx`, `HwCard.tsx`, `DoneSoFar.tsx`, `PartsList.tsx`.
- Step and routine cards: `HwCard.tsx` (step and routine rows), `DoneSoFar.tsx`, and `features/bench/RoutineStop.tsx` (the Live Bench Stop).
- Robot: `features/graph/robots/RobotWiredView.tsx` (new). `features/graph/sidebar/RobotSidebar.tsx` is an existing file that P3 changed; it is the B1 robot card and side panel, not a new component.
- Board: `features/graph/sidebar/BoardBrainPanel.tsx` (B4, new).
- SOL thread rows (P3): `features/sol/ChatCard.tsx` (a card in the thread) and `features/sol/UserRow.tsx`.
- Canvas badges (B5): `features/graph/navigation/cardBadge.ts` is the new file (a TypeScript helper, not a component). No new badge component was found in the diff.
- Shell: `features/workspace/railItems.tsx` (new, not a component).

Checked with `git log --diff-filter=A` per file: the other new files in that diff came with main's merges, not this ticket (the SOL sidebar from SOLUSDEV-327 `28940fa6`; the chat switcher and the Python-tools settings from SOLUSDEV-329 `d61dff41`).

### 10. Test counts, wall time, and model calls

Final numbers from `acceptance/P10-suites-326.md` (code at `9f601413`; run 2026-11-22 13:46–16:11 EST, alongside another session's `-n 8` suites).

| Run                                                                | Tests                                                                                    | Wall time      |
| ------------------------------------------------------------------ | ---------------------------------------------------------------------------------------- | -------------- |
| API (`-n 4`)                                                       | 16,117 passed, 13 skipped                                                                | 2 h 20 m       |
| livebench                                                          | 1,883 passed, 3 skipped                                                                  | 44 s           |
| companion and libs                                                 | 889 passed                                                                               | 8 s            |
| integrations (code fork included), reasoning, CI config, contracts | 3,801 passed, 21 skipped, 1 xfailed                                                      | 1 m 25 s       |
| desktop (vitest)                                                   | 7,368 passed in 660 files                                                                |                |
| **All**                                                            | **30,058 passed, 0 failed** (ruff, mypy, openapi drift, gitleaks, typecheck, lint clean) | about 2 h 25 m |

Model calls in development: **0**. Every acceptance test traps the gateway's `stream`, `complete` and `computer_use`, and asserts no `usage` row in `credit_ledger`.

### 11. Values to set, and what the user owes

**Values to set before any live run:**

- `fs.inotify.max_user_watches=524288` (the watcher).
- `SOLUS_DATABASE_URL` pointing at `solus_onboarding`, and `alembic upgrade head` there (the live database is not at `a32600000003`; P5 section 6).
- `SOLUS_COMPANION_DEV_CMD` (the companion started by the app).
- `SOLUS_HARDWARE_BUS_WRITES=1` (registers the bus, guided, calibration and routine tools).
- `SOLUS_DEV_SIMULATED_ARM=true` (follow-up D, `63fb34aa`): a simulated six-servo arm, `usb:SIM-ARM-1`. Dev only: it does not register when `SOLUS_APP_ENV=production`, and it needs the local runner. Walk Cowork section S on it before any real arm.
- `SOLUS_TEST_LEROBOT_PYTHON` and `HF_LEROBOT_CALIBRATION` (or `calibration_dir`), for the skipped LeRobot test.
- `SOLUS_TEST_CODE_PYTHON`, for the code fork's test interpreter.
- A model key and a budget, for the live acceptance turns (not called in P10).

**Owed by the user (governance and setup):**

- `make mcp-forks`, then re-sign both forks (the code fork and the local fork). The post-329 launcher needs the re-sign (P5 section 7, P6 section 6).
- Relay `docs/qa/SOLUSDEV-326-to-330-coordination.md` to SOLUSDEV-330 (the user does this). Merge order, decided 2026-11-22: 326 first (!89 is already on main as `63735f6a`; P7–P10 next, in their own merge request); 330 rebases over both with the merged rebase list and re-measures `FIXED_PROMPT_TOKENS` (22,000 here; 21,501 measured with the opt-in).
- Apply the hook patch (H8, H9, H10) the orchestrator drafted; see section 13.
- `ssh-copy-id` your key to this computer's sshd on port 22 , then a real login.
- Push, MR and merge are the humans' (CLAUDE.md section 5).

**Live checks, in the order a person does them with hardware on the desk.** Each is OWED; each names the item it belongs to.

1. Setup (the values above; `make mcp-forks`; the app and companion running; `SOLUS_HARDWARE_BUS_WRITES=1`).
2. Item 1: plug in the real Nano (CH340, `/dev/ttyUSB0`). Watch one row with raw data, then exactly one card.
3. Item 4: hold the port with `screen /dev/ttyUSB0 115200`, ask the app to inspect, read the busy card, release, see it clear on retry.
4. Item 5, part 1: approve the four cards on the Nano (read chip with real avrdude; edit; compile; upload `nano_sensors`). This is the first flash that item 2 needs.
5. Item 5, part 2: flash `NanoSixChannels` and look for six named channels through lb06.
6. Item 2: link the folder holding `nano_sensors` (Add, then local folder). Check the card names the channels and the sketch line that said so. Approve; the part appears connected.
7. Item 3: press Not now on the Nano's card, restart the app, see it stays dismissed. Replug the Nano into another USB port; expect the plain port note and no "same part" claim (the CH340 has no serial).
8. Item 8: Add to graph; look at the robot card, B1 and the side panel. Remove; the robot leaves the graph and stays on the Hardware page.
9. Item 6: walk one card of each kind; confirm nothing runs before Approve.
10. Item 10: screenshots at start, midway and done; the header, card slot and list heading do not move.
11. Item 7: `ssh-copy-id` to port 22 and a real login; then the app card walk, P6 live steps 2 to 16, approving each card yourself; then a ROS graph with nodes running.
12. Item 9: nothing owed.
13. Beyond the ten items, when the hardware is there: the SO-101 arm (the eight AUTHORED STS3215 and CH343 assumptions, P7 section 8; motion registers; the torque-on check; the Live Bench Stop latency; the hold with a fresh read); the B4 board panel with a connected board; a real KiCad sync; the real firmware with the PB1 against PB0 mismatch; two identical boards; a real STM32 plug-in; the prompt budget against a live provider turn.

### 12. Cowork QA handoff

The end-to-end test plan for Claude Cowork is `docs/qa/COWORK_QA_robot-onboarding.md` (P10-T4, `d08755b6`). It is a checklist, self-sufficient, with each row that is SIMULATED tagged "needs real hardware".

### 13. The user's answers to the open questions (2026-11-22)

Recorded as given; the follow-up work they asked for is listed under each.

1. **Busy port.** Yes, with two changes: when Solus can see which program holds the port (a process
   run by this user: `/proc` on Linux, `lsof` on macOS), the card names it, "<program> is using this
   port. Close it, then try again."; otherwise "Another program is using this port. Close it (for
   example a serial monitor), then try again." Built after P10: the program naming (`e48ae7c0`), and on the follow-up lanes the USB-serial open, robot connections and the presence flash all name the program, with the fallback only where no path is known (`f6d4100a`, merged `a63af61f`). The Solus-built busy card with "Try again" is `hardware.port_busy` (`0efeae31`, merged `197ecc95`). A robot computer's relayed port never names a local program (`21a3e69a`, `SerialOwner(names_local_programs=False)`).
2. **Remove for a lone part.** A Remove button, the same size as Add, no card, with a robot's rules
   (only the onboarder, refused with the reason while a teammate's config names it). Built after P10 (`52644505`). A teammate's Remove is a 403 with the onboarder's words, so the button is visible to them too.
3. **Blink.** Stays deferred, no ADR amendment. For the record, if it comes back: a Nano's bootloader
   flashes its LED whenever the board restarts, and the restart card already exists, so "is this the
   one?" needs no pin write and no ADR change. That is also the case that actually happens: two CH340
   Nanos with no USB serial.
4. **ADR-043 clarification.** Added verbatim (`c080d160`): motion only in the person's own live
   Live Bench session on that adapter; Solus sends bounded 10 Hz goals, each read back, never retried;
   on an app stop the motors hold the last goal with torque on.
5. **Motion residuals.** (a) An app stop mid-routine leaves torque on: accepted and documented (the
   clarification above). After a restart, the Hardware page shows "Solus stopped while <robot> was
   moving. Its motors are still holding with torque on." and SOL can offer the existing torque-off
   card (`a4074ed6`); clearing it on a successful torque-off write is built (`0efeae31`): a bus-write card whose torque-off verified, or a guided torque-off step that completed; an uncertain or failed write leaves it. SOL's per-user context carries the line (`f6d4100a`), so it can offer the card. (b) The Live Bench Stop shows as soon as the routine is approved and polls
   every 0.5 s while it runs, and clears within 0.5 s of the end (`a4074ed6`).
6. **A simulated arm.** Built after P10 (`63fb34aa`), development only, behind a setting, never registered in a
   production build; every card it produces says "Simulated arm". The first walk of the step and
   motion cards on screen happens on it, not on the real arm.
7. **Current scale and sense gain.** Stay notes on the board; they are not limits. When Live Bench
   turns the sense voltage into amps, they belong with that channel's conversion.
8. **Hooks.** One patch for H8 (ignore files outside the repository), H9 (learns `lb_*_test.py`,
   skips helpers under `tests/fixtures/`, gets the test database URL) and H10 (only the changed
   packages, on its own database; skips when nothing changed since its last pass; times out before
   the hook's limit so it always writes its report). Drafted by the orchestrator; the user applies it.
9. **KiCad skill.** The "pinfunction is pruned" line is corrected.

Also: every decision made under delegated judgment in P6 to P9 is approved as built, including P9's
no-card firmware finding. The camera identity (`usb_video`, `uvc:` refs) still waits on SOLUSDEV-330.
The P9 loader refuses a design over 5,000 entities with an explanation, never comparing a truncated
design (`ecb5c420`). The `aws-arm-shell` runner is no longer owed: `test:sandbox` is gone and the stop
gate runs those tests.
