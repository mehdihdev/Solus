# COMPLETION (DRAFT): SOLUSDEV-326 robot onboarding

**Status: DRAFT.** The P5 and P6 sections are written. P10 completes this file (P7–P10, the
whole-ticket summary, the test coverage summary and the Cowork QA pointer). P0–P3 are recorded
in `INTERIM_SOLUSDEV-326-robot-onboarding.md`, P4 in `acceptance/P4-suites.md`.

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
