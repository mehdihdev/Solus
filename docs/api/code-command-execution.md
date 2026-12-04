# Code command execution — SOL runs commands (SOLUSDEV-317)

Route plan, tool contract and wire shapes. Tier-1 (ADR-032). Authority: DECISIONS.md ADR-031
amendment of 2026-10-18 (SOLUSDEV-317). Extends `code-environment.md` (the `code` server, the
`code.plan` preview, the one-use plan snapshot, incremental `tool_output`) and
`local-machine-actions.md`. Where this document and the "no generic command executor"
sentences of those documents disagree, this document wins.

## 1. What changes

Before SOLUSDEV-317, SOL could only run the typed verbs of the `code` server (venv create,
pip install, `python <script>`, `pytest`, git, Arduino). Everything else it could only print.
This feature adds:

| Capability                              | Tools                                                                                                               | Gated |
| --------------------------------------- | ------------------------------------------------------------------------------------------------------------------- | ----- |
| One-shot command                        | `code.exec`                                                                                                         | yes   |
| Long-running process                    | `code.process_start`, `code.process_stop`                                                                           | yes   |
| Process observation                     | `code.process_status`                                                                                               | no    |
| Environment profiles (ROS `setup.bash`) | `code.profile_capture`, `code.profile_delete`                                                                       | yes   |
| Profile listing                         | `code.profile_list`                                                                                                 | no    |
| OS sandbox                              | applied by the server to `create_environment`, `install`, `run`, `test`, `exec`, `process_start`, `profile_capture` | —     |

Invariants (ADR-031 amendment):

1. **argv only.** No shell string ever reaches a process. The model proposes a JSON list; the
   server resolves `argv[0]` to an absolute program and executes the list directly.
2. **Every execution is confirmed** on the central approval card. Build mode never executes a
   command automatically; none of these tools is an owned routine (`execution_policy.py`).
   The desktop's Cmd/Ctrl+Enter is an approval gesture on a visible card, not a bypass.
3. **Sandboxed or refused.** macOS: `/usr/bin/sandbox-exec`. Linux: Landlock (ABI ≥ 1).
   Anything else, or a failed probe: the plan answers `ok: false`, reason
   `"sandbox unavailable: <why>"`, and nothing runs.
4. **Denied programs** (§4) are refused by the cloud `CommandPolicy` before a card exists and
   again by the server's planner.
5. **Output is untrusted.** Ingress redaction applies to tails, progress chunks and process
   output exactly as for `code.run`.

## 2. The `code` server — new tools

All arguments are validated with strict Pydantic models (`extra="forbid"`, `strict=True`),
like the git/Arduino tools. Every tool returns a dict and never raises.

### 2.1 `code.exec` (gated, streams output)

Args:

```json
{
  "argv": ["colcon", "build", "--symlink-install"],
  "cwd": "ros_ws",
  "environment": ".venv",
  "profile": "ros",
  "timeout_seconds": 300
}
```

- `argv`: 1–64 strings, each 1–1024 chars, no NUL, CR or LF.
- `cwd`: workspace-relative directory (default `"."`), `is_safe_relative` + `resolve_inside`.
- `environment`: optional workspace venv, validated exactly like `code.run`'s (pyvenv.cfg +
  interpreter outside the workspace). No implicit default for `exec`.
- `profile`: optional profile name (§2.4).
- `timeout_seconds`: 1–600, default 120.
- `confine` (SOLUSDEV-326, §3.1): a real boolean, default false, that **only the Solus API
  sends**, on its Build auto-run dispatch. The fork's strict argument model accepts it and
  `tools/list` never advertises it (`server.HIDDEN_ARGS`), so the model's `code.exec` schema
  (`additionalProperties: false`) cannot hold it and a model call that carries it is refused
  as invalid arguments. With `true` the command runs in the bubblewrap namespace of §3.1, or
  not at all. `code.process_start` refuses it as an unexpected argument.

Result: the `code.run` result shape plus `sandbox`:
`{ok, argv, cwd, exit_code, stdout_tail, stderr_tail, duration_ms, timed_out, reason,
sandbox: "sandbox-exec" | "landlock" | null, git_metadata_changed: bool}`.
`argv[0]` in the result is the resolved absolute program path.

**Program resolution** (`argv[0]`), first match wins; the inherited `PATH` is never consulted:

1. Contains `/` and is relative → workspace-relative file (`./scripts/build.sh`,
   `tools/flash`), resolved inside the workspace, regular, executable.
2. Absolute → allowed only when its parent directory is one of the roots in steps 3–5.
3. Bare name → `<environment>/bin` when `environment` is given.
4. Bare name → the profile's `PATH` entries, in order (absolute, existing directories only).
5. Bare name → `execute.SEARCH_ROOTS` (unchanged).

The planner also refuses a resolved program whose basename (or realpath basename) is denied (§4).

### 2.2 `code.plan` — new actions

`code.plan {action: "exec" | "process_start" | "profile_capture", args}` plans these tools.
The answer for every action (old and new) gains three fields:

```json
{
  "argv": ["/opt/ros/jazzy/bin/colcon", "build", "--symlink-install"],
  "cwd": "ros_ws",
  "ok": true,
  "reason": null,
  "sandbox": {
    "kind": "sandbox-exec",
    "writable": ["<workspace>", "<tmp>", "~/.ros", "..."]
  },
  "profile": { "name": "ros", "digest": "<sha256 of the stored profile file>" },
  "environment": ".venv"
}
```

`sandbox` is null only when `ok` is false. `profile` is null when no profile is used. The
cloud fingerprint (§5.2) covers argv, cwd, environment, profile digest and sandbox kind, so a
re-captured profile or a changed sandbox invalidates an approval.

The answer also carries `program_scope` (§10.1, §10.4): `"device"`, `"workspace"`,
`"outside"`, `"user"` or `"system"` when `ok` is true, null otherwise. They are checked in
that order, for every action, and the first that holds is the answer:

| scope         | meaning                                                                   |
| ------------- | ------------------------------------------------------------------------- |
| `"device"`    | an argv value, or a value of the applied profile, names a device (below)  |
| `"workspace"` | what runs is project code (§10.4)                                         |
| `"outside"`   | an argument names something that exists outside the linked folder (below) |
| `"user"`      | not project code, but a program the person installed or can replace       |
| `"system"`    | none of the above; the only scope Build may run without a card (§10.1)    |

**How `"system"` is decided (SOLUSDEV-326 T22, user decision 2026-11-18).** Being outside
the linked folder is not enough. The program is `"user"` unless all of these hold, for the
planned path and for its realpath:

- it is outside the user's home directory (HOME, compared by device and inode like every
  other containment check);
- the user cannot write the file: `os.access(W_OK)` is false **and** the user does not own
  it (an owner is one `chmod` away, so ownership counts as writable);
- the same two for the directory that holds it (whoever can write the directory can swap
  the file).

Every program is `"user"` when HOME is unknown or is `/`, when nothing resolved, and when
any of the checks cannot be made (fail closed); so is every program when the code server
runs as root, which can write everything. `~/.local/bin/uv`, `~/.cargo/bin/rustc`, a conda
or Homebrew install the user owns and a `~/bin` link to `/usr/bin/ls` are `"user"`;
`/usr/bin/ls` is `"system"`. The scope gates only auto-run: a `"user"` program runs
normally once its card is approved. The re-check right before spawn (§10.4) covers it, so
a program that became the user's between plan and spawn is refused.

**An info-only plan is marked (T22).** When the planned argv is exactly
`[program, "--version"]` or `[program, "--help"]` the answer also carries
`"isolated": true`; the key is absent otherwise. It tells the card that the command will
not run in `cwd` (§10.1 "How an info-only command runs", §5.2).

**An `exec` plan says whether it can be confined (SOLUSDEV-326, §3.1).** Every ok `exec`
plan carries `"confinable": true | false`; the key is absent for every other action and for
a refused plan. Build auto-runs a command only when it is exactly `true` (§10.1): a missing
key (a code server older than this change), `false` or any other value keeps the card. A
plan asked for with `confine: true` that is not confinable is refused (`ok: false`,
`reason: "confinement unavailable: the command was not run"`).

`"device"` (SOLUSDEV-326 T21, widened by T22) means an argv value names one of:

- a character or block device;
- a FIFO or a socket, anywhere (T22): a FIFO blocks whoever opens it until the other end
  arrives, and a socket's name can reach a daemon;
- `/dev` or `/proc` themselves, or any name beneath them, existing or not (T22), other
  than `/dev/null`, `/dev/zero`, `/dev/full`, `/dev/random` and `/dev/urandom`. So
  `/proc/cpuinfo`, `/dev/shm/x` and a workspace link to `/proc` all answer `"device"`. The
  five nodes are recognised by their resolved path, so a device node with the same numbers
  made elsewhere is a device.

How a value is resolved:

- Candidates are every argv value, the text after its first `=`, and each suffix from
  position 2 of a single-dash option cluster (getopt attaches a value to any letter, as in
  `-n5f/dev/x`).
- Each candidate is joined to the planned cwd and resolved twice, never opened: as written
  (the way `open(2)` walks it, so `link/..` is the link target's parent) and after
  `normpath` (the way a program that normalises first reads it). The fork follows symlinks
  itself, one component at a time with `readlink`, up to the kernel's 40 links, and carries
  on by name past a missing component; the result is `stat`'ed. So `/dev/./x`, `//dev/x`
  and a workspace symlink all answer `"device"`.
- **A path that means something else in the child is never judged** (T21 review): one that
  passes through `/proc/self`, `/proc/thread-self`, `/proc/<x>/cwd|fd|root|exe|task`,
  `/dev/fd` or `/dev/stdin|stdout|stderr`, written out or reached through a link
  (`a -> /proc/self/cwd`), answers `"device"`. Those nodes are the running process's own
  directory, root and descriptors, and the fork is not the child.
- **A missing name under `/dev` is a device that is not there yet** (T21 review): a
  dangling `notes.txt -> /dev/ttyACM0`, or `devdir/ttyACM0` under `devdir -> /dev`, answers
  `"device"` while the board is unplugged (since T22 every name under `/dev` and `/proc`
  does). Any other missing path (not-found, or a non-directory on the way) is ignored. A `readlink` or `stat` error of another kind counts
  as a device, which includes a name longer than the filesystem allows and a chain of more
  than 40 links. Past 512 candidates the answer is `"device"` without further calls.
- **One plan walks at most 20 000 path components** (T21 review 2), counted over every
  candidate, both spellings and the profile's values. A repo can commit a chain of 39 links
  whose targets are 4 KiB of `x/..` pairs, so one candidate costs about 64 000 `readlink`
  calls and one long argument makes 512 candidates; `plan` runs on the code server's event
  loop, where that stalled `process_stop` for tens of seconds. When the budget is spent the
  answer is `"device"`.
- **The applied profile's values are checked the same way** (T21 review), because they
  reach the child's environment: glibc opens `TZ` in every program, `pip` opens
  `PIP_CONFIG_FILE`. For each variable the candidates are every absolute path in the value
  and every part between whitespace, `:`, `;`, `,` and `=`, joined to the planned cwd, plus
  `TZ` (leading `:` dropped) under `TZDIR`, or `/usr/share/zoneinfo` when unset. A part no
  `open(2)` would accept (4096 characters, or a component over 255) is skipped. Past 4096
  distinct candidates the answer is `"device"`.

`"outside"` (SOLUSDEV-326 T33, ADR-031 amendment of 2026-11-19) means an argument names
something that **exists** and resolves outside the linked folder, symlinks followed:

- Candidates are extracted as for `"device"` (each argument, the text after its first `=`,
  each suffix from position 2 of a single-dash cluster), but from `argv[1:]`: the program
  is not a path the command reads. The applied profile's values are not candidates.
- Each is joined to the planned cwd and walked in both spellings by the same `readlink`
  walk. The result is outside when it exists (`lstat`) and neither it nor an ancestor is
  the linked folder by device and inode. So `/etc/hostname`, `../x` out of the folder, a
  workspace `notes.txt -> ~/.ssh/id_ed25519`, a file under a chain of directory links that
  leaves the folder, and `/dev/null` or a link to it (not a device, but not in the folder)
  all answer `"outside"`.
- A name that does not exist names nothing to read and is ignored: `missing.txt`,
  `std_msgs/msg/String`, a ROS topic such as `/joint_states`, and a missing name under a
  link that leaves the folder.
- The walk spends what the device check left of the plan's 20 000 components, and the
  candidates share its cap of 512. Past either, or when a walk cannot be judged, the
  answer is `"outside"`. The check never raises.
- It is answered after `"workspace"`, so project code given an outside path stays
  `"workspace"`; both keep the card. The pre-spawn re-check (§10.4) covers it like every
  scope.
- Not seen: a hard link (§3).

The cloud accepts the five values (`bridge/command_previews.PROGRAM_SCOPES`) and treats any
other as unknown. Only `"system"` may skip a card.

### 2.3 Long-running processes

`code.process_start` (gated, returns immediately): args = the `exec` args without
`timeout_seconds`, plus `name?` (1–64 printable chars, a label) and
`max_runtime_seconds?` (60–14400, default 3600).
Result: `{ok, process_id, pid, argv, cwd, started_at, sandbox, reason}`.

`code.process_status` (read): args `{process_id?: str, cursor?: int ≥ 0}`. Result:

```json
{
  "processes": [
    {
      "process_id": "…",
      "name": "bringup",
      "argv": ["…"],
      "cwd": "ros_ws",
      "state": "running",
      "pid": 4242,
      "exit_code": null,
      "started_at": "…",
      "ended_at": null,
      "sandbox": "landlock"
    }
  ],
  "output": {
    "process_id": "…",
    "chunks": [{ "seq": 1, "stream": "stdout", "text": "…" }],
    "cursor": 1,
    "truncated": false
  }
}
```

`state` is `running | exited | stopped | timed_out | failed_to_start`. `output` is present only
when `process_id` is given: chunks with `seq > cursor`, at most 64 KiB per answer.

`code.process_stop` (gated when SOL proposes it; also reachable by the user's own button, §6):
args `{process_id}`. Sends SIGTERM to the process group, SIGKILL after 5 s. Result
`{ok, process_id, state, exit_code}`.

Bounds and lifetime:

- At most **4** running processes per server; a fifth start is refused.
- Finished entries are kept 30 minutes, at most 16 entries in total.
- Output: complete lines ≤ 2048 chars (`LineOutput` rules), a ring of 256 KiB per process;
  older chunks are dropped and `truncated` is set.
- `max_runtime_seconds` elapsed → group killed, `state: timed_out`.
- Server shutdown (stdin EOF, SIGTERM, SIGINT) stops every process (SIGTERM, 5 s, SIGKILL).
  The companion restarts the server on project link/unlink, so unlink kills processes.
- Orphan reaping: each start records `{pid, pgid, start token}` in
  `~/.solus/code-processes/<workspace key>.json`; on server start, entries that are still alive
  **with the same start token** are killed and the file is cleared. Nothing is restarted.
- `process_*` is never replayed by the companion after a failure. Neither are
  `arduino_upload` and `arduino_read_chip` (SOLUSDEV-326 P5, §5.4).

### 2.4 Environment profiles

A profile is the environment produced by sourcing a setup file (ROS `setup.bash`, a workspace
`install/setup.bash`, a vendor `env.sh`).

`code.profile_capture` (gated): args
`{name: "^[a-z0-9][a-z0-9_-]{0,31}$", setup_file: str, extends?: profile name}`.

- `setup_file` is either workspace-relative (resolved inside the workspace) or absolute with a
  realpath under `/opt/ros/`. It must be a regular file ≤ 256 KiB ending `.bash` or `.sh`.
- Execution, sandboxed, `cwd` = workspace, 30 s timeout, stdin closed, the base environment is
  the scrubbed child environment (plus the `extends` profile's variables when given):
  `["/bin/bash", "--noprofile", "--norc", "-c", CAPTURE_SCRIPT, "solus-profile", <setup_file>]`
  where `CAPTURE_SCRIPT` is the fixed Solus constant
  `'source "$1" >/dev/null 2>&1 </dev/null || exit 97; exec /usr/bin/env -0'`.
  The setup file is an argument (`$1`), never interpolated.
- The `env -0` output (≤ 256 KiB) is diffed against the base. Variables that are new or changed
  are kept, except names that are invalid (`^[A-Za-z_][A-Za-z0-9_]{0,127}$`), secret-shaped
  (case-insensitive `TOKEN|SECRET|PASSW|KEY|CREDENTIAL|AUTH|COOKIE|SESSION|PRIVATE`, prefixes
  `AWS_ GITHUB_ GH_ GITLAB_ NPM_ HF_ OPENAI_ ANTHROPIC_`, and `SSH_AUTH_SOCK`), or loader
  injection names (`LD_PRELOAD LD_AUDIT DYLD_INSERT_LIBRARIES BASH_ENV ENV
PROMPT_COMMAND PYTHONSTARTUP`). `LD_LIBRARY_PATH`/`DYLD_LIBRARY_PATH` are kept (ROS needs them). At most 256 variables, each value ≤ 8192 chars.
- Stored at `~/.solus/code-profiles/<workspace key>/<name>.json`, written atomically
  (temp + rename, file 0600, directories 0700),
  `{schema_version: 1, name, setup_file, extends, captured_at, vars: {…}}`. The workspace key
  is the first 16 hex characters of sha256(realpath(workspace)).
- Result: `{ok, name, variables: [names], dropped: [names], path_entries: int, reason}`.
  **Values are never returned to the cloud.**

`code.profile_list` (read): `{profiles: [{name, setup_file, extends, captured_at, variables:
[names]}]}`. `code.profile_delete` (gated): `{name}` → `{ok, name}`.

Applying a profile (`exec`, `process_start`): the child environment is the scrubbed environment,
overlaid with the profile's variables. `HOME`, `TMPDIR` and `VIRTUAL_ENV` stay Solus-controlled;
when `environment` is also given, the venv `bin` directory is prepended to the profile's `PATH`.
A missing or unreadable profile refuses the plan.

## 3. The sandbox

`solus/sandbox.py` in the server wraps the final argv for every executing tool listed in §1.
Arduino keeps its existing bubblewrap posture; git tools are not changed.

Writable set (everything else is read-only; reads, exec and network are not restricted):

- the workspace (realpath), which contains any selected venv;
- the process temporary directory (`TMPDIR` realpath, `/private/tmp`, and on macOS this user's own Darwin cache dir — the `C`
  sibling of `TMPDIR`, never all of `/private/var/folders`; `/tmp` and `/var/tmp` on Linux);
- device nodes: `/dev/null` and `/dev/zero` on Linux; `/dev/null`, `/dev/zero`, `/dev/tty` and
  `/dev/fd/*` on macOS. Serial device nodes are not in the set (SOLUSDEV-326): the gated
  `code.arduino_*` device tools (`code-arduino-development.md`) are the only sanctioned way to
  flash a board or open its port for writing. On Linux the sandbox does not by itself enforce
  that: see "user-session IPC" below.

  - Linux: no `/dev/ttyUSB*` or `/dev/ttyACM*` node is granted, so a write-only and a read-write
    open are refused. `/dev/tty` is not granted either: every sandboxed command is a session
    leader with no controlling terminal, so a port it opens read-only becomes its controlling
    terminal, and a write grant on `/dev/tty` would reopen that port for writing. Without a
    controlling terminal `/dev/tty` cannot be opened at all, so no command loses anything.
  - Linux, device ioctls (user decision 2026-11-17, "also deny device ioctls"): on Landlock
    ABI ≥ 5 the ruleset also handles `LANDLOCK_ACCESS_FS_IOCTL_DEV` and no rule grants it, so
    every ioctl on a device node opened after restriction is refused (`EACCES`) before the
    driver sees it (the kernel exempts only the generic descriptor ioctls such as `FIOCLEX`
    and `FIONBIO`, which no driver handles) — `TCSETS`, `TCXONC`, `TIOCMSET`, `TIOCSBRK`, `TIOCEXCL`, `TIOCSTI`,
    `TIOCSCTTY` and `TCGETS` alike. A sandboxed command can therefore not change a port's line
    settings (`HUPCL`), drive DTR/RTS beyond what an open and the last close do, send a break,
    inject or transmit a byte, or stop output. It can still keep other holders off the port
    (the residual below). Descriptors opened before restriction are not checked: the
    command's fds 0-2 — the `process_start` pseudo-terminal included — keep `isatty`, the
    window size and raw mode. A device the command opens itself (`/dev/null` included, and a
    reopen of its own terminal through `/dev/stdin` or `/proc/self/fd/N`) has no ioctls; a
    pseudo-terminal of its own was already unavailable, since `/dev/ptmx` is not writable.
    Proven inside real Landlock on a pseudo-terminal, never a serial node
    (`test_code_sandbox_devices.py`).
  - Linux, user-session IPC (open, review finding 2026-11-18; in `limitations` on every ABI):
    Landlock does not mediate a connect to a pathname socket, so a sandboxed command can talk
    to the user's D-Bus and systemd (`busctl`, `systemctl --user`, `StartTransientUnit`), to the
    docker daemon when the user is in the `docker` group, and to a running tmux or screen
    server. Each of those starts a process outside the Landlock domain and outside the
    process tracker — unsandboxed, with a read-write serial open and every ioctl, and as root
    through docker. Nothing in this section is therefore a boundary against a command that
    uses them; what stands in front is the approval card. **Decided: ADR-031 amendment
    2026-11-18.** Build auto-runs only the read-only list of §10.1, and no client of these
    services is on it, so no IPC client runs without a card beyond its bare `--version` or
    `--help` — a client nobody thought of, an alias under another name, or a GLib program
    after a planted `~/.cache/bus` link (`ln` is not on the list either). The name list that flagged known clients
    `runs_shell` is gone. An approved command still reaches these services. On Linux its
    card's `limitations` row says so; an interpreter or any socket client speaking the same
    protocols is behind its own card (`project_scripts`).

    **Approved cards after the name list went (review 2026-11-18).**
    (a) macOS, closed: the sandbox-exec profile allows unix-socket connects, so the
    sandbox-exec branch of `limitations()` (`solus/sandbox.py`) carries the row
    "user-session IPC (docker, tmux) not blocked: starts unsandboxed processes", and an
    approved `tmux send-keys`, `docker exec`, `docker compose up` or `kubectl apply` card
    shows it. (b) `run0` and `machinectl shell`/`login` elevate through polkit. **`run0`
    is closed (T22):** it is in `ELEVATION` in both deny tables, changed in lockstep, and is
    refused before any card. Open: `machinectl` is in neither table and carries
    `runs_shell` on its card.

    **Structural fix — built for Build auto-runs (§3.1, user decision 2026-11-19); open for
    approved runs.** An auto-run `code.exec` runs in a bubblewrap namespace that has no
    `/run`, no `/var`, an empty `/tmp` and HOME and no network, so `/run/user/$UID`,
    `/tmp/tmux-$UID`, `/run/screen`, the docker socket and the display sockets are not there
    to connect to. An APPROVED command still runs with Landlock only and still reaches these
    services, so the `limitations` row stays on its card. Confining approved runs the same
    way is not built and is not in SOLUSDEV-326.

  - Linux, recorded residual (in `limitations`, one short entry per fact):

    - **Build never auto-runs a command that names a device (SOLUSDEV-326 T21).** The fork's
      plan answers `program_scope: "device"` (§2.2) for any argv value, or value of the
      applied profile, that leads to a character or block device, to a name under `/dev`
      that is not there yet, or through a process-relative node, so the call parks with the
      `hardware` badge. The entries below therefore apply to APPROVED commands, which run as
      before, and to the two gaps that remain on the no-card path:
      - a time-of-check window: a process started earlier (an approved one) can swap a
        symlink for a device link after the pre-spawn re-check (§10.4) and before the
        command's own open. The same holds for a dangling link whose target is NOT under
        `/dev` and is later made a link to a device. `tail -F`, `--follow` and `--retry`,
        which would keep that window open for the whole run, are off the read-only list
        (§10.1);
      - a path the argv does not carry: a file a listed program reads a path from, a file
        inside a directory the argv names, or a value attached in a form outside the
        three candidates of §2.2. The read-only list (§10.1) refuses the cases found so far
        (`wc`/`du --files0-from` and `find -files0-from`; `md5sum`/`sha*sum --check`;
        symlink-following walks: `grep -R`, `grep -S` (BSD grep, which is macOS
        `/usr/bin/grep`), `find -L`/`-follow`, `du -L`, `ls -L`; no
        option at all for `pip`, which covers `--path`; `lscpu`/`lsblk --sysroot`; and
        `ros2 bag info` is not listed). It is a list of known cases, not a proof: a listed
        program that opens a fixed file name in its working directory or in a directory
        argument is not caught by any check here.
        A FIFO or a socket an argv value names answers `"device"` since T22 (§2.2); one
        reached only through such an unseen path is not caught either.
    - **Build never auto-runs a command that names a path outside the linked folder
      (SOLUSDEV-326 T33, ADR-031 amendment of 2026-11-19).** The cloud refuses an absolute,
      `~` or `..` path lexically (§10.1) and the fork's plan answers
      `program_scope: "outside"` (§2.2) for any argument that exists and resolves outside,
      symlinks followed. Recorded residual on the no-card path:
      - **a hard link.** A hard link inside the linked folder to a file outside resolves
        inside: it is the same inode under a name in the folder, and `realpath` cannot see
        it. A repository cannot commit one, since git stores no hard links; only an earlier
        approved command could create one (`ln` is not on the read-only list);
      - the time-of-check window and the path the argv does not carry, as for a device
        above: the list files and symlink-following walks named there are refused, and
        the same "known cases, not a proof" holds;
      - the bubblewrap namespace of §3.1 is the second layer behind this check and the
        device check above: whatever name reaches an auto-run command, by a swapped
        symlink or through a file a listed reader opens indirectly, there is no serial
        node, no home folder and no session socket inside for it to lead to. What that
        layer itself leaves is listed in §3.1.
    - every ABI: the ruleset handles no read right, so a read-only open of a serial node still
      succeeds; it resets an auto-reset board and reads its bytes;
    - every ABI: while the command or a descendant holds that read-only open, the fork's flash
      and chip read refuse the port as busy; and `flock(LOCK_EX)` on it — not an ioctl, not
      mediated — takes the exclusive lock the Live Bench owner and the presence upload open
      with, so their claim, the resume after a flash and the upload all see "busy" until it
      is released. Proven on a pseudo-terminal inside real Landlock;
    - every ABI, read from the kernel source and not provable on a pseudo-terminal (they are
      exempt): a read-only open without `O_NOCTTY` makes the port the command's controlling
      terminal (an open, not an ioctl), and a session leader that exits while a real port is
      its controlling terminal hangs that port up, which ends every other holder's
      descriptor — the Live Bench owner's included;
    - ABI < 5 only: terminal ioctls are not checked against the open mode, so the read-only
      descriptor can inject bytes (a flow-control character requested with `TCXONC`; `TIOCSTI`
      where enabled), stop output for every holder (`TCOOFF`), take the exclusive lock
      (`TIOCEXCL`, which blocks the bench reopen and the next upload), change line settings
      and drive DTR/RTS. Closing it there would mean handling reads; it is stated, not closed.

  - macOS: the profile denies `file-read*` and `file-write*` on `/dev/cu.*` and `/dev/tty.*`, so
    no serial node can be opened or become the controlling terminal; the `/dev/tty` literal stays.
  - The interactive-program guard still lets a serial port path through as an argument; that
    decides only which arguments a program may take, not what it may open.

- declared tool caches under `HOME`: `.cache`, `Library/Caches`, `.ros`, `.npm`, `.pnpm-store`,
  `.local/share/pnpm`, `.local/share/uv`, `.cargo/registry`, `.cargo/git`, `.platformio`,
  `.arduino15`, `.gradle`, `.colcon`. Adding a cache is a SECURITY_REVIEW re-review trigger.

Denied even inside the workspace: on macOS, the whole workspace gitdir is read-only (the `.git`
entry and everything beneath it, plus the gitdir a `.git` file points to when that resolves
inside the workspace). Sandboxed commands can read the repository but cannot write it. Git
writes go through the dedicated git tools. On Linux, the protected metadata (`config*`,
`hooks/**`, `info/**`, `commondir`, `gitdir`, all of `modules/**` metadata, `worktrees/**`,
`.gitmodules`) is guarded by detection (below). `~/.solus/**` is denied everywhere.

macOS IPC hardening: the profile denies `process-exec` of `/bin/launchctl`,
`/usr/bin/osascript`, `/usr/bin/osacompile`, `/usr/bin/open`, `/usr/bin/automator` and
`mach-lookup` of `com.apple.coreservices.appleevents`, `com.apple.coreservices.launchservicesd`
and `com.apple.lsd.*`. launchd job submission is not blocked and is listed in `limitations`. Linux: with Landlock ABI ≥ 6 the
ruleset also scopes abstract unix sockets and signals.

The plan answer's `sandbox` object is `{kind, writable, limitations}`. `kind` is
`sandbox-exec` or `landlock-abi<N>`. `limitations` lists the known gaps for that kind, for
example `truncate not confined` (Landlock ABI < 3), `file metadata changes not confined`, or
`unix-socket/signal scoping unavailable` (ABI < 6). The card shows them. Landlock ABI ≥ 1 is
accepted, so Jetson-class 5.15 kernels work, with their limitations shown.

**macOS:** `["/usr/bin/sandbox-exec", "-p", PROFILE, "-D", "WORKSPACE=…", "-D", "TMP=…",
"-D", "HOME=…", program, *args]`. `PROFILE` is a Solus constant
`(version 1)(allow default)(deny file-write*)(allow file-write* …params…)` followed by the
explicit denials above. `sandbox-exec` must be the root-owned `/usr/bin/sandbox-exec`.

**Linux:** `[<server python>, "-I", "<fork>/solus/landlock_exec.py", "--rw", <path>, …, "--",
program, *args]`. The helper is Solus-authored, has no dependencies, sets
`PR_SET_NO_NEW_PRIVS`, creates a Landlock ruleset handling the filesystem write rights of the
best available ABI (`WRITE_FILE, REMOVE_DIR, REMOVE_FILE, MAKE_*`, `REFER` ≥ ABI 2, `TRUNCATE`
≥ ABI 3), adds `PATH_BENEATH` rules for the writable set, calls `landlock_restrict_self`, then
`os.execv`. Landlock only grants, so the protected-gitdir denial is enforced by detection: the server
hashes the full contents and modes of every protected path before and after every sandboxed
command. If a count or size cap is hit, the result counts as changed (fail closed); a change sets
`git_metadata_changed: true` in the result, the cloud shows it in the outcome, and the change is
reported (never silently kept or reverted). macOS reports the same flag (it should stay false).

Probe: `sandbox.available() -> (kind | None, reason)`, cached for the server's lifetime;
Linux probes `landlock_create_ruleset(NULL, 0, LANDLOCK_CREATE_RULESET_VERSION)`.

### 3.1 Build auto-run confinement (SOLUSDEV-326, user decision 2026-11-19)

Build auto-run (§10.1) could still open a serial port through a path the plan cannot see: a
symlink swapped after the pre-spawn check, or a file a listed reader opens indirectly. So an
auto-run command does not run in the user's session at all. `code.exec` with `confine: true`
(§2.1) runs in a bubblewrap namespace, then inside the Landlock helper above, then the
program (`solus/confine.py`):

```text
/usr/bin/bwrap  (namespace)  →  landlock_exec.py  (Landlock)  →  program
```

It is the second layer behind the plan-time checks (§2.2) and the read-only list (§10.1;
ADR-031 amendment 2026-11-19). Landlock stays inside the namespace as defence in depth. An
approved run never carries `confine` and runs as before. `confine` is `exec` only:
`--die-with-parent` ties bubblewrap to the thread that waits for the command, which a
long-lived `process_start` outlives.

**The argv** (`ROOT` is the linked folder's realpath, `WORKDIR` the command's directory,
resolved once, `HOME` the user's home, `PY` the helper's interpreter, below). Bubblewrap
applies it in order:

```text
/usr/bin/bwrap
  --unshare-all --die-with-parent --new-session --cap-drop ALL
  --ro-bind-try D D        for D in /usr /bin /sbin /lib /lib32 /lib64 /libx32 /etc /opt /sys
  --proc /proc             a fresh procfs for the new PID namespace
  --dev /dev               minimal: null zero full random urandom tty ptmx pts/ shm/ fd std*
  --tmpfs /tmp
  --tmpfs HOME             empty: no dotfiles, no ~/.solus, no ~/.ssh (both spellings when
                           HOME is a symlink)
  --ro-bind ROOT ROOT      the linked folder, read-only
  --ro-bind <fork>/solus/landlock_exec.py <same>
  [--ro-bind <base prefix> <same>]     when PY lies under no system root (uv, conda)
  [--ro-bind PY PY]                    when PY lies under no system root and outside that prefix
  [--ro-bind <sys.prefix>/pyvenv.cfg <same>]   when that file exists beside PY's venv
  [--ro-bind WORKDIR WORKDIR]          only for an info-only run's private directory (§10.1)
  --chdir WORKDIR
  --
  PY -I -S <fork>/solus/landlock_exec.py --new-session-keyring --env-fd N [--status-fd N]
     --home HOME --rw /tmp --rw /dev/null --rw /dev/zero
  --
  program args…
```

**The helper's interpreter.** The server's interpreter is `<data>/mcp-envs/code/bin/python`, a
`venv --copies` copy the companion built and passed to `bin/launch` in `SOLUS_MCP_PYTHON`
(ADR-031 amendment 2026-11-19). `PY` is the base interpreter (`sys._base_executable`, realpath)
when that lies under a system root. Nothing else is bound for it, and the helper's standard
library comes from the system. Otherwise (a conda, pyenv or uv base, or the Solus-managed
Python) `PY` is the copy (`sys.executable`, realpath), and three paths are bound read-only: the
base prefix, the copy, and the copy's `pyvenv.cfg`. Without that file CPython looks for its
standard library in the ancestors of the copy, and the linked folder can be one of them.
`test_real_a_linked_folder_at_lib_cannot_supply_the_helpers_stdlib` covers that case.

The helper runs before it leaves the session keyring and installs Landlock, so whatever it
runs from must not be writable by a run. A folder that equals, holds or lies inside the
directory of `landlock_exec.py`, or (when `PY` lies under no system root) the copy, its
`pyvenv.cfg` or the base prefix, is not confinable. A confined run cannot write the linked
folder (it is bound read-only), but an approved run on that folder can, and could rewrite
`pyvenv.cfg` or plant `encodings/__init__.py` for the next confined run's helper.
`confine._helper_paths` lists these paths; the bind list and the check both use it. Two more
cases are refused for an interpreter outside the system roots (`confine._supplies_stdlib`): a
copy that has lost its `pyvenv.cfg` cannot confine any folder, because CPython then looks for its
standard library in every ancestor of the copy; and a folder that is the `lib` folder of an
ancestor of the base is not confinable, because CPython looks there for `pythonXY.zip` before it
looks anywhere else. Every start
of the helper carries `-I -S` (no `site`), so a `.pth` file or `sitecustomize.py` planted in the
env's site-packages by an approved run on a linked folder inside the env is never read:
`sandbox.helper_argv` builds that start for confined runs, approved runs and Git operations.

`--new-session-keyring` is on this argv only (an approved run's helper never carries it).
No namespace isolates the kernel's session keyring, so the helper leaves the one it
inherited from the code server before it execs: `keyctl(KEYCTL_JOIN_SESSION_KEYRING, NULL)`
gives the command a new, empty, anonymous keyring that dies with the run. If that call
fails, or the machine is neither `aarch64` nor `x86_64` (keyctl has no generic syscall
number), the helper exits 126 and the program does not run.

Last, after Landlock and right before the exec, the helper installs a seccomp filter
(classic BPF through `prctl`, so the helper stays standard-library only). The filter kills a
process whose audit architecture is not this machine's, and on x86_64 any x32 call. It fails
`add_key`, `request_key` and `keyctl` with `EPERM` (aarch64 217 to 219, x86_64 248 to 250) and
allows every other call. A failed install exits 126 before the exec. The filter closes the
`request_key` upcall, which runs keyutils' helper as root in the host's namespaces: the
independent review of 2026-11-20 reproduced the host's DNS answer through it from inside. An
approved run installs no filter. A machine without the numbers is refused, as above.

A `--rw` path that holds HOME is left out, as in the unconfined argv. Bubblewrap itself gets
the helper's fixed environment (`PATH`, `LANG`); the command gets its usual scrubbed
environment over `--env-fd`, with `TMPDIR=/tmp`. No option binds anything writable and none
binds a device.

**What the command sees.**

| Path or service                                | Inside                                                                                                                                                              |
| ---------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `/dev`                                         | the minimal set above: no `ttyUSB*`, `ttyACM*`, `serial/`, `bus/usb`, no pty made outside                                                                           |
| a folder link to a device or to a file outside | resolves to nothing (`ENOENT`); the host node is never opened                                                                                                       |
| HOME                                           | an empty directory; nothing can be written there (Landlock)                                                                                                         |
| `/run`, `/var`                                 | absent: no user bus, systemd, docker, tmux, screen or display socket (see runtime folders)                                                                          |
| pathname sockets in `/tmp`                     | absent (`/tmp` is the namespace's own), but for a linked folder inside `/tmp` (next row)                                                                            |
| a unix socket inside the linked folder         | connectable (a read-only bind does not stop `connect`)                                                                                                              |
| the kernel session keyring                     | a new, empty, anonymous one of its own, left by the helper before the exec; `add_key`, `request_key` and `keyctl` fail with `EPERM` (seccomp, last before the exec) |
| abstract unix sockets, the network             | unreachable (own network namespace): no DDS, MQTT, CAN or docker over TCP, and no DNS through the kernel's key upcall (the keyring row)                             |
| the linked folder                              | readable, read-only (`EROFS`), `nosuid` and `nodev`                                                                                                                 |
| `/usr`, `/etc`, `/opt`, …                      | read-only                                                                                                                                                           |
| `/sys`                                         | the machine's own sysfs, read-only: `lsusb`, `lsblk` and `lscpu` list this machine's hardware; the cgroup tree and network interface names are readable             |
| `/tmp`                                         | empty and writable (not when the temp directory holds HOME)                                                                                                         |
| processes                                      | only its own: a fresh `/proc` in a PID namespace                                                                                                                    |

**Availability, and failing closed.** `confine.unavailable()` answers why no command can be
confined, or None; it is cached for the server's lifetime and logged once. Confinement is
unavailable:

- on any platform but Linux. On macOS every `code.exec` therefore keeps its card, `ls`
  included (user decision D5, 2026-11-20); a macOS sandbox for auto-run is a follow-up, not
  filed in any tracker;
- when `/usr/bin/bwrap` is missing, is not a regular root-owned file, is group- or
  world-writable, or is not executable (`arduino_process.trusted_bwrap`, the check the
  Arduino sandbox makes);
- when a smoke run of this exact argv with `/usr/bin/true` does not exit 0 within 10 s: a
  kernel or AppArmor policy that refuses user namespaces, a bubblewrap that lacks one of
  the options, a kernel without Landlock, a session keyring the helper cannot leave, a
  seccomp filter the helper cannot install, or a helper interpreter the namespace cannot
  see. The first stderr line of bwrap is logged on the server (`bwrap_smoke`), so the cached
  reason can be read there.

**Runtime folders.** A linked folder that would bring the session's sockets back in is never
confined (`confine.exposes_runtime`), which is what keeps the `/run`, `/var` and `/tmp` rows
above true. Refused: one that equals or holds `/tmp`, `/var/tmp`, `/run`, `/var/run`, `/dev`,
`/proc`, `/sys`, `/mnt/wslg`, `/mnt/wsl` or `$XDG_RUNTIME_DIR` (so `/` and `/var` too); one that
lies inside `/proc`, `/dev`, `/sys`, `/run`, `/var/run`, `/mnt/wslg`, `/mnt/wsl` or
`$XDG_RUNTIME_DIR`; one that equals, holds or lies inside what the helper runs from (the helper
script's directory, and for a base outside the system roots the copy, its `pyvenv.cfg` and the
base prefix); for such a base, one that is the `lib` folder of an ancestor of the base, and
every folder when the copy has no `pyvenv.cfg`; and one inside `/tmp` or `/var/tmp` that holds
a socket or a FIFO anywhere
beneath it (`confine.holds_socket`: an lstat walk that follows no link, bounded at 10,000
entries; an unreadable directory, a missing folder or the bound reached all count as holding
one). The X11 and tmux sockets live in `/tmp`, the user bus and systemd's in `/run/user/$UID`
(so `/run` covers them), docker's in `/run`, and WSLg's runtime directory and X11 sockets in
`/mnt/wslg`. `bin/launch` passes no `XDG_RUNTIME_DIR` to the server, so that clause never fires in production
(residual 9); it fires only when the variable is set in the server's environment. A read-only bind does not stop `connect`.
A folder that is refused answers `confinable: false` (§2.2), and `namespace_argv` raises, so a
`confine: true` call for it is refused like any other.

A plan is `confinable` (§2.2) when confinement is available, the linked folder is not one of
those, **and** the namespace holds what the command needs: HOME is a real directory other than
`/`, and HOME does not lie inside the interpreter's base prefix (that prefix is bound read-only,
so it would show HOME's files); the planned program and its realpath lie in the linked folder
or under one of the system directories above, outside HOME and `/tmp` (`/snap/bin`, `/nix/store`
and a program under HOME do not); and so does every existing absolute path a value of the
applied profile names (a ROS overlay under HOME would otherwise silently lose its packages).

**The working directory.** The command's directory is resolved once, and that one string is
both the bind decision and `--chdir`. Inside the linked folder it must not hold HOME, and it
must not be a runtime tree (`exposes_runtime`). Outside the folder only an info-only run's
private directory is allowed, and it is bound read-only (§10.1). Any other directory outside
the folder raises ValueError before anything spawns.

Nothing ever runs unconfined in place of a confined run:

- a plan that is not confinable keeps its card (§10.1), where the approved run is unconfined
  and says so in `limitations`;
- a `confine: true` call whose plan is not confinable is refused before any spawn with the
  fixed reason `confinement unavailable: the command was not run`; `execute` checks again
  when it builds the argv;
- a failure of a confined run before its program starts comes back as that refusal (`ok: false`,
  `exit_code: null`). The helper reports through a status pipe. `--status-fd N` is on a
  confined run's argv only: the pipe's write end rides to bubblewrap through `pass_fds`, and
  the server closes its own copy when the run is over (`handing_over()` exits). The helper sets close-on-exec on it at once,
  writes `x` immediately before `execve`, and writes `n` if that exec fails (exit 127). A
  successful exec closes the descriptor, so the program holds only fds 0 to 2. After the run
  the server reads the pipe. No `x`, or `x` then `n`, is a refusal. That covers bubblewrap's
  setup failure (it exits 1), a helper refusal before the exec (126: an unreadable environment, a path it refuses, a failed
  keyring join, a failed seccomp install, or an unavailable Landlock; 2 only for an argv that does
  not parse), a failed exec, and a spawn failure. A run that started and then failed logs the first
  stderr line of bubblewrap or the helper on the server; that line is never returned. A spawn failure
  logs only the exception type. The checks before the spawn return their own message (for example, a
  working directory outside the linked folder). A pipe that cannot be made gives the unavailable
  refusal, with no log line. `x` alone is
  the program's own result, exit codes 1, 126 and 127 included. A timeout after `x` is an
  ordinary timeout; a timeout before it is the refusal.

**Process tree.** The spawn is unchanged (own session, closed stdin, spooled output, the
timeout and cancel kill, the git metadata digest before and after, the program re-check).
Bubblewrap is the group leader the executor kills; the command is pid 2 of a PID namespace
whose init dies with bubblewrap, and the kernel then kills every process left in the
namespace. So a timeout, a cancel, the leader's exit and the code server's own death each
take the whole tree with them, descendants that started their own session included (the
timeout and the leader's exit are proven in `test_code_confine.py`; the server's death
rests on `--die-with-parent` and is not tested). A command killed by signal N inside reports exit code `128 + N`
(bubblewrap's convention), where an unconfined run reports `-N`.

**Tests.** Three files under `integrations/mcp/code/tests/`: `test_code_confine.py`,
`test_code_confine_seccomp.py` and `test_code_landlock.py`.

- Real bubblewrap, skipped where it is unavailable (`SOLUS_REQUIRE_SANDBOX=1` turns a skip
  into a failure, as the local stop gate sets it on Linux when a session changed the code fork). A pseudo-terminal made outside, and a folder
  link to it, do not exist inside (a pseudo-terminal stands in for a serial port; no test
  opens one). `/run/user/$UID` and `/run` are absent. A pathname and an abstract unix socket
  listening outside cannot be reached. A file in HOME outside the folder cannot be read,
  directly or through a folder link. The folder is readable and a write gets `EROFS`. `ls`
  runs from plan to namespace. `ros2 interface list` runs where ROS 2 is installed. An info-only
  run uses its private directory. A 2 s timeout and a leader's exit each leave no descendant.
  The stand-in server joins a throwaway session keyring and adds a possessor-only key. It sees its
  key in `/proc/keys`; a confined run does not (`test_real_session_keyring_is_not_the_servers`). The
  login keyring is never touched.
- Interpreter: a `venv --copies` copy that is the server's executable passes the smoke run
  (`test_real_a_venv_copies_interpreter_execs_the_helper_in_the_namespace`; on this host the helper
  runs under the system base, `/usr/bin/python3.12`, so no copy is bound); a linked folder at
  a library path cannot supply the helper's stdlib (`test_real_a_linked_folder_at_lib_cannot_supply_the_helpers_stdlib`);
  the fork's shipped interpreter can confine (`test_real_the_shipped_fork_interpreter_can_confine`;
  it takes the interpreter from `SOLUS_TEST_CODE_PYTHON`, an absolute path to
  `<data>/mcp-envs/code/bin/python`, and skips when that is unset or not a file. CI does not build
  that env, so `SOLUS_REQUIRE_SANDBOX=1` does not turn this skip into a failure); a linked folder
  that holds that interpreter's env is not confinable
  (`test_real_a_folder_that_holds_the_shipped_env_is_not_confinable`, same variable; it skips when
  the env's base is a system Python, because it needs a base outside the system roots).
- Seccomp: inside a confined run, `request_key`, `keyctl` and `add_key` fail with `EPERM` while
  `ls` still runs (`test_real_a_confined_command_cannot_use_the_key_calls`); a confined run has
  the filter and an approved one has none (`test_real_a_confined_run_has_a_filter_and_an_approved_one_has_none`).
  `test_code_confine_seccomp.py` also checks the filter's instructions for both architectures,
  the x32 kill, a machine without numbers, that the filter goes in after the keyring and right
  before the exec, that a filter which cannot be installed refuses the exec, and that an
  approved run installs none.
- Status marker: a failure before the program is a refusal (`test_real_a_failure_before_the_program_is_a_refusal`);
  a program that exits 1, 126 or 127 keeps its own code (`test_real_a_program_exiting_1_126_or_127_keeps_its_exit_code`);
  only fds 0 to 2 are open inside (`test_real_inside_only_the_standard_descriptors_are_open`).
  Without bubblewrap: a confined run that never started its program is a refusal, a program that
  started keeps its exit code, a timeout after the marker is an ordinary timeout, a spawn failure
  is a refusal for a confined run but not an approved one, an exhausted descriptor table is a
  refusal that leaks nothing, only a confined run gets a status pipe, and the pipe is closed after
  every run (`test_code_confine.py`). `test_code_landlock.py` checks the marker itself: one `x`
  just before the exec, an `n` after a failed exec, none for a refusal before the exec, and a bad
  status descriptor is a usage error.
- Argv and availability, without bubblewrap: the argv's shape and option set; the workdir rules
  (`test_any_other_workdir_outside_the_folder_is_refused`,
  `test_a_workdir_swapped_for_a_link_out_of_the_folder_is_refused`); a copied interpreter
  outside its prefix gets its own file bound (`test_a_copied_interpreter_outside_its_prefix_and_the_system_roots_is_bound_itself`);
  a venv whose base is a system interpreter runs the helper under the base
  (`test_a_venv_whose_base_interpreter_is_a_system_one_runs_the_helper_under_the_base`); a failed
  smoke run logs bwrap's first stderr line (`test_a_failed_smoke_run_logs_the_first_line_of_bwraps_stderr`);
  a temp folder holding a FIFO is never confined (`test_a_temp_folder_that_holds_a_fifo_is_never_confined`);
  and the runtime folders, the refusals and `confinable`.
- Wire: `test_confine_is_accepted_strictly_and_never_advertised` drives the MCP SDK's
  in-memory client session, the JSON-RPC path a real client takes. `confine` is not in the
  advertised schema, `confine: true` reaches the plan, a string or number is rejected, and
  `process_start` refuses `confine: true`. An SDK that starts validating against the schema
  would fail this test rather than turn auto-run off silently.

**What it does not close.**

- Approved runs, `process_start`, `profile_capture`, `create_environment`, `install`, `run`,
  `test` and the §12 ROS reads are not confined.
- Readable inside: the whole linked folder (by design), the world-readable system
  directories, the fork's helper file, and, when the interpreter's base is not a system
  one, its base prefix, the app-data copy and the copy's `pyvenv.cfg`.
- A hard link in the folder to a file elsewhere on the same file system stays readable (a
  bind exposes the inode). A device cannot be reached that way: `nodev`.
- The folder is bound by path, so a process already running unconfined as the user (an
  approved command) could swap the folder itself between the check and the mount. It could
  read anything itself. A descriptor bind would need bubblewrap ≥ 0.8, which Ubuntu 22.04
  and JetPack 6 lack.
- A unix socket that lives inside the linked folder can be connected to (the table above).
  Folders in `/tmp` and `/var/tmp` are walked for sockets and FIFOs and refused if one is
  found, but an ordinary project folder is not walked (that would cost a full walk of a large
  repository on every plan). A project that keeps a running daemon's socket in its tree is
  bound with it. No read-only-list program connects to a socket; this layer is the second one
  behind that list.
- The keyring is left, not filtered. After the helper leaves it, the command has a new empty
  keyring, and `add_key`, `request_key` and `keyctl` fail with `EPERM`: it cannot read a key's
  payload, link a key, add one, or make a key upcall, so no host helper answers it. `/proc/keys`
  is not filtered, and seccomp cannot reach it. A confined run lists six lines there and the host
  lists five (measured 2026-11-20); the extra line is the run's own new keyring. So the ids, types
  and descriptions of the user's keys stay visible through `/proc/keys`.
- Kernel surface: a user namespace exposes more kernel surface to what runs inside, namely the
  system binaries of the read-only list. The one seccomp filter (above) covers only the three
  key calls; every other syscall is allowed.
- `/sys` is the machine's own. Hardware listings, the cgroup tree and network interface names
  are readable from inside. The device nodes are not.
- Answers differ from the host's for programs that describe the session: `ps` shows only the
  command itself, `id` shows no supplementary groups, `df` and `lsblk` see the namespace's
  mounts (`lsblk` still lists the machine's devices through `/sys`), `pip` misses `--user`
  packages, and `arduino-cli` cannot use `~/.arduino15`. Decided 2026-11-20 (user, D1 and D2):
  `ps`, `id` and `arduino-cli` left the read-only list (§10.1); `df`, `lsblk` and `pip` stay,
  home stays empty, and the result SOL reads says the run was confined, with what was hidden
  (`command_auto.model_result`).
- Version skew: a Solus API older than this change never sends `confine`, so it auto-runs
  unconfined as before. Every API that serves a user with Build auto-run must include this
  change; `hardware.md` §4 says so.

## 4. Command policy (cloud `CommandPolicy`, mirrored deny table in the server)

`solus_api/agent/command_policy.py` is pure: `classify(argv: Sequence[str]) -> CommandVerdict
{denied: bool, reason: str | None, risks: tuple[Risk, ...]}`. The program name is the basename
of `argv[0]`, with a trailing version suffix stripped for interpreters (`python3.12` →
`python`).

**Denied** (also refused by the server planner; both tables are cross-checked by a test):

- Shells: `sh bash zsh fish dash ksh csh tcsh pwsh busybox rbash ash mksh yash elvish nu xonsh
oksh posh`.
- Command wrappers: `env xargs nohup setsid nice timeout time watch script expect
sandbox-exec launchctl open osascript busybox stdbuf chroot unshare nsenter flock ionice
taskset caffeinate arch chrt systemd-run setpriv prlimit unbuffer fakeroot proot firejail
cpulimit faketime`.
- Privilege elevation: `sudo su doas pkexec runuser chroot unshare nsenter run0` (`run0`
  since SOLUSDEV-326 T22; its trailing digit is part of the name, not a version suffix).
- Inline code: `python -c`/`-<flags>c`, `node -e/--eval/-p/--print`, `ruby -e`, `perl -e/-E`,
  `php -r`, `lua -e`, `deno eval`, `bun -e/--eval`, `Rscript -e`.
- Git: `git` and every `git-*` helper (`git-upload-pack`, `git-receive-pack`, `git-shell`, …)
  are denied in `code.exec`/`code.process_start`. SOL uses the dedicated `code.git_status`,
  `code.git_log`, `code.git_diff`, `code.git_commit` and `code.git_push` tools. Git's option
  grammar (abbreviations, short-option clusters, per-verb command options, config injection)
  cannot be denied reliably, so it fails closed.
- SSH (SOLUSDEV-326 P6-T12): `ssh`, `scp`, `sftp` and, by the same prefix rule, `ssh-keygen`,
  `ssh-add`, `ssh-keyscan` and `ssh-copy-id` are denied in `code.exec`/`code.process_start`
  with "ssh — Solus reaches robot computers through the hardware host tools". The host tools
  pin the robot's key and park a card per step; a free `ssh` through exec would bypass both.
  `sshfs` is not matched (the prefix must end at a non-letter). What still reaches a remote
  shell or file system is not denied but carries the `network` and `remote` badges on its
  card: `rsync`, `telnet`, `mosh`, `sshfs`, `sshpass`, `autossh`, `slogin`, `dbclient` and
  `plink` (`command_risks`). Decided 2026-11-21 (user): `sshpass` and `autossh` are not
  refused, although both wrap `ssh`. One form never reaches a card: `sshpass -p <password>`
  (or `-p<password>`) holds a password the redactor masks, so §9 item 2 refuses the call.
  `sshpass -e` and `sshpass -f <file>` park a card. Residual: an allowed program can still
  reach SSH indirectly (`rsync -e ssh`, `sshpass … ssh`, a script), always behind its own card.
- Interpreter option parsing fails closed: an inline-code flag anywhere among the leading
  options (including combined short flags) denies, and so does an unknown leading option.
  Also denied: node `--import/--loader/--experimental-loader/--require/-r` with `data:` or
  `http(s):` values, the same specifiers for deno, `deno eval|repl`, `bun -p/--print`, and
  `php -B/-R/-E/-F`, php `-d` setting `allow_url_include`/`auto_prepend_file`/`auto_append_file`,
  perl `-M/-m` and ruby `-r/-I` values that are not plain module names, node `--inspect*` bound
  to a non-loopback host, and any specifier with a URL scheme other than `file:` (after trimming
  whitespace and control characters) for node, deno and bun.

Program names are normalised case-insensitively and fail closed by prefix: a basename that
starts with a known interpreter or shell name followed by a non-letter maps to it
(`python3.12-intel64`, `perl5.34-thread-multi`, `php-cgi`). Version and build suffixes, `-dbg` and a
trailing `w` are stripped, and `nodejs`→`node`, `pypy*`→`python`, `luajit`→`lua`. The server
checks both the `argv[0]` basename and the resolved realpath basename.

**Risks** (badges on the card; never a denial): `network`, `install`, `destructive`,
`hardware`, `remote`, `runs_shell` (allowed programs that can run shell text: `find -exec/-execdir/-ok`, `awk`,
`sed` with `e`), `project_scripts` (runs code defined by the project: `make`, `npm run`,
`pnpm run`, `yarn run`, `colcon build`, `cmake --build`, workspace-relative executables).
The full table lives in the module and its tests.

A denied call is refused **before parking** with `INVALID_ARGS` and a message that tells SOL
to propose a direct argv instead (no shell, no `&&`, no pipes).

## 5. Cloud: tools, cards, outcomes

### 5.1 Registration

`allowlist.yaml` entries (`requires_confirmation`, `timeout_seconds`):
`exec` true/630, `process_start` true/30, `process_stop` true/30, `process_status` false/15,
`profile_capture` true/60, `profile_list` false/15, `profile_delete` true/15.
None is registered as a Build owned routine. `code.exec`, `code.process_start` and
`code.profile_capture` require a complete plan preview: a failed or unrenderable plan refuses
the call instead of parking a card with argument rows.

### 5.2 Card rows

`code.exec` / `code.process_start` (in order): `program` (resolved absolute path), `command`
(the argv as a JSON array, chunked `command i/n` at 400 chars), `cwd`, `environment`,
`profile` (`name · digest[:12]` or `none`), `sandbox` (`<kind> — writes limited to the workspace, temp and tool caches`),
`sandbox limits` (when `limitations` is non-empty; see below), `risk` (comma-separated risks or
`none flagged`), `max runtime` and `interactive` (process only), `plan fingerprint`.
Fingerprint = sha256 of canonical JSON
`{argv, cwd, environment, profile_digest, sandbox_kind}`, four 16-hex groups.
`code.profile_capture`: `profile`, `setup file`, `extends`, `command` (the fixed bash argv),
`sandbox`, `sandbox limits`, `risk`, `plan fingerprint`. The legacy tools (`code.run`,
`code.test`, `code.install`, `code.create_environment`): `command`, `cwd`, `sandbox`,
`sandbox limits`, `plan fingerprint`. The one-use plan snapshot
(`services/code_environment_adapter.py`) covers these tools exactly as it covers `code.run`.

**An isolated plan (SOLUSDEV-326 T22).** When the plan answers `"isolated": true` (§2.2;
only the boolean `true` counts, and only on a plan whose argv is exactly
`[program, "--version"]` or `[program, "--help"]`: on any other argv the key is ignored
and the card shows the plan's real cwd), the `cwd` row reads
`an empty private directory (not the linked folder)` instead of the plan's cwd, and an
`isolation` row follows it:
`RUSTUP_TOOLCHAIN, ASDF_*, MISE_*, PYENV_VERSION, NODENV_VERSION, RBENV_VERSION, GOENV_VERSION, JENV_VERSION, PLENV_VERSION and VIRTUAL_ENV are unset`.
The fingerprint is unchanged: it still covers the plan's own `cwd`.

**`sandbox limits` (SOLUSDEV-326 P5).** Every entry of the plan's `limitations` reaches the
card whole and in the server's order: none is cut and none is dropped. Each entry is one
redacted line of at most 200 characters; entries are joined with `|` and packed into as few
rows as hold them at 500 characters a row, labelled `sandbox limits`, or `sandbox limits i/n`
when there is more than one row (two on Linux today, one on macOS). The rows directly follow
`sandbox`. They count toward the gate's 50 rows: a command so long that its chunks leave no
room for them is refused (`The command plan cannot fit the approval card; split the action.`)
and nothing is parked. A limitation is never traded for command text.

### 5.3 Outcome fed to the model

`command_outcome_text` keeps its shape. For `code.exec`, `code.run` and `code.test` the
output tail cap is **3000** chars (was 400); other tools keep 400. `code.process_start`
reports `started process <process_id> (pid …)`. `git_metadata_changed: true` adds
`WARNING: the command modified .git/hooks or .git/config`. The text is redacted and the TOOL
turn is fenced as data by `contain_result`.

### 5.4 Incremental output

The bridge output sink and the companion's progress relay cover `code.exec` as they cover
`code.run`/`code.test` (§"Incremental command output" of `code-environment.md`, unchanged
limits). `GET …/sol/confirmations/{id}/output` therefore serves `code.exec` too.

**Board tools (SOLUSDEV-326 P5).** `code.arduino_upload` and `code.arduino_read_chip` stream
their output lines the same way, so the pressed card shows the write, the read back or the
comparison builds while the decision runs: both names are in the fork's `STREAMING_TOOLS`, the
companion's `STREAMING_CODE_TOOLS` and the API's `STREAMING_TOOLS`, with the same limits and
ingress redaction. The lines are progress only: the ownership token is in none of them (the
fork never prints it), and nothing in them is stored on the confirmation row or in history.
The companion also never replays either tool after a transport failure (they are in
`NEVER_REPLAYED_CODE_TOOLS`, §2.3): a board that may already have restarted is not restarted
again by a retry.

### 5.5 Continuing the turn after a command (or any approved action, SOLUSDEV-330)

`POST /api/v1/projects/{project_id}/sol/conversations/{conversation_id}/messages`
(`MessageCreate`) gains `resume_confirmation_id: UUID | null`. When set:

- `content` may be omitted (it becomes optional only together with this field; validation
  rejects a body with neither);
- the confirmation must belong to the caller and this conversation, be decided, and be one of
  the command tools (`code.exec`, `code.run`, `code.test`, `code.install`,
  `code.create_environment`, `code.process_start`, `code.profile_capture`);
- each confirmation can be resumed once (a second request answers `409 already_resumed`);
- at most **6** consecutive resume turns without a user-authored message (`409
resume_limit`); SOL then waits for the person;
- budget pre-flight, frequency cap and turn limits apply exactly as for a normal message;
- no user turn is stored; the assistant turn records `{resume_of: <confirmation_id>}`.

The desktop sends it automatically after an approved command card finishes (§7).

**Cards (SOLUSDEV-326, action-gate contract §Cards 7).** A decided row whose STORED card says
`resumes: true` continues the turn too — after an approval, a rejection or "Not now", and a
refusal (stale, expired) — besides the command tools above. The flag is set by the server when the
call parks (`agent/cards.py`) and is never client-supplied. Card resumes are admitted while the
continuation chain since the person's last message is below **40** (every card is a click); a
command keeps its cap of 6 over the same chain. The Solus-authored prompt says the person
approved, declined (or, past its expiry, answered) the card, names it only by tool and
confirmation id, and asks SOL to continue; the card's title is built from model-proposed args, so
it stays in the fenced tool history and never enters that line. A message the person sends — typed, or an
answer to a question card — still resets the chain. A device notice does not: Solus writes it
(`attrs.authored_by = "solus"`) and the desktop sends it on its own when a board is plugged in, so
a board that keeps reconnecting cannot clear the 6-in-a-row cap that bounds wakes (§11.2).

**Every approved action (SOLUSDEV-330 amendment, 2026-11-24).** Before this, an approved call of
any other tool — a hosted `onshape_fs.*` FeatureScript, `machine.read_file` — ran and stored its
outcome turn, but SOL only went on when the person typed again; a four-step CAD chain stalled
after every card. Now a confirmation of any tool continues the turn once the person approved it
and the decide route stored its outcome turn, ok or not (`APPROVED`, or `STALE` — approved but
refused by the gate because the world moved). The exceptions are `NO_RESUME_TOOLS`
(`agent/command_gate.py`): `code.process_input` wakes SOL from its output instead (§11.2) and
`ask_user` is answered as the person's turn, never decided. Admission is otherwise the command
rule: owner/conversation scoped, once per confirmation, the cap of **6** over the same chain,
budget pre-flight and frequency cap. Two extra refusals: a rejected or expired card does not
continue (`422`, unless its stored card says `resumes: true`, as above), and if the person has
written a message since the call was parked (a Solus-written turn does not count), the resume is
refused with `409 superseded`, because their message is the turn that continues. The claim
re-checks this under the conversation row lock that storing a typed message also takes, so a
message sent between validation and claim still wins. The
Solus-authored prompt names the tool, the confirmation id and a structured outcome
("finished" / "was not run", from the result's `ok` alone) and asks SOL to continue without
asking for the same approval again. It never carries the call's args, which are model-proposed.
Every resume — card, command or action — runs with `force_confirmation` on whatever the client
sent, so a continuation the person did not type can never auto-run an owned write; the injected
result stays fenced history.

The server stays the authority on every resume. The desktop starts one after any approval
except those tools, holding its `NO_RESUME_TOOLS` copy to
`shared-types/fixtures/action-gate/_no_resume_tools.json` (written by the contract test), which
replaces the old command-only `_resume_tools.json` mirror. After a decision, the chat message
shows the line the server stores for SOL ("`<tool>` → approved by you and applied ok" /
"… rejected by you; nothing was applied") instead of a client-only "Approval update" note. A
command keeps that note, because its exit-status strip shows the outcome.

### 5.6 Events (`emit_event`, consent-gated)

| event                   | when                                                 | payload                                                                             |
| ----------------------- | ---------------------------------------------------- | ----------------------------------------------------------------------------------- |
| `sol.command.proposed`  | a command card is parked or a denied call is refused | `{tool, program, risks, denied}`                                                    |
| `sol.command.completed` | an approved command tool returns                     | `{tool, program, exit_code, timed_out, duration_ms, sandbox, git_metadata_changed}` |
| `sol.turn_resumed`      | a resume turn starts                                 | `{confirmation_id, tool, chain}`                                                    |
| `code.process.stopped`  | a stop succeeds                                      | `{via: "ui" \| "sol", state}`                                                       |
| `code.profile.captured` | capture succeeds                                     | `{variable_count, dropped_count}`                                                   |

`program` is the basename only. Full argv and variable names are never in events.

## 6. Routes (new)

| Method | Path                                                                                     | Purpose                                                                                                                                                                                                                       | Success |
| ------ | ---------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------- |
| GET    | `/api/v1/projects/{project_id}/code/processes?machine_id=…`                              | `code.process_status {}` over the caller's own bridge session: `{bridge: {connected}, processes: […]}`. Offline → `processes: []`, `connected: false`. MEMBER+.                                                               | `200`   |
| GET    | `/api/v1/projects/{project_id}/code/processes/{process_id}/output?machine_id=…&cursor=…` | `code.process_status {process_id, cursor}` → `{output}`. Unknown process → `404 not_found`. MEMBER+.                                                                                                                          | `200`   |
| POST   | `/api/v1/projects/{project_id}/code/processes/{process_id}/stop?machine_id=…`            | The person's own Stop button: dispatches `code.process_stop` directly over their own bridge session (a user action, not a model proposal). Emits `code.process.stopped {via: "ui"}`. Offline → `409 bridge_offline`. MEMBER+. | `200`   |

All three are scoped to the authenticated user's own bridge session for that project: a team
member can never see or stop another member's processes (tested). Rate limited like the
code-environment route.

## 7. Desktop

See `docs/wireflows/sol-page.md` and `sol-window.md` (SOLUSDEV-317 sections): command card
header with program and risk badges, Cmd/Ctrl+Enter approval, retained final output, automatic
resume after an approved command, and the Running processes strip with Stop.

## 7a. Clarifications

- The decide route's `ToolResult` envelope carries the tool's result dict in `value` (`ok`,
  `exit_code`, `timed_out`, `reason`, tails, `sandbox`, `git_metadata_changed`).
- `code.process_status` with an unknown `process_id` answers `output: null` and does not list
  it. The cloud maps that to `404 not_found`.
- Output chunk fields: the confirmation-output route uses `sequence`; the process-output route
  uses `seq`. Both are strictly increasing integers.
- A resume turn uses the action mode currently shown on the SOL surface.

## 8. Errors

Tool refusals are tool results, never HTTP errors. One fixed refusal since SOLUSDEV-326
(§3.1): `confinement unavailable: the command was not run`, for a `confine: true` exec the
code server cannot confine. Route errors: `404 not_found` (non-member,
unknown process), `409 bridge_offline` (stop only), `409 already_resumed`, `409 resume_limit`,
`422` validation.

## 9. Phase 4 security amendments (2026-10-19)

These supersede earlier sections where they conflict.

1. **The probe never executes workspace code.** `code.probe_environment` reads a workspace
   venv's packages from `site-packages/*.dist-info/METADATA` (name, version) and its Python
   version from `pyvenv.cfg`. It never starts `<venv>/bin/python`, `pip` or `uv pip list`
   against it. System interpreters on the pinned roots may still be asked for `--version`.
   The post-install CODE recording uses the same read-only probe.

   **How the probe runs what it runs (SOLUSDEV-326, T22 review; `probe.run_capture`).**
   The probe needs no confirmation and the Code environment route calls it with no model
   involved, so its `[python…|uv, "--version"]` and `[conda, "env", "list", "--json"]`
   follow the §10.1 info-only rule (user, 2026-11-18), although they are not sandboxed:

   - **Working directory.** The same fresh, empty, 0700 directory under
     `~/.solus/code-info/` (`execute.private_directory`), removed when the capture ends.
     Never the server's own cwd, which `bin/launch` sets to the linked folder: a
     version-manager shim on a pinned root that reads `.tool-versions` from its cwd no
     longer meets the repository's. When the directory cannot be made, nothing runs and
     the capture reads as failed.
   - **Environment.** HOME, LANG, TMPDIR and the pinned PATH, passed through
     `execute.isolated_env`.
   - **Only a system program.** A program `command_plan.user_controlled` calls the user's
     (under HOME, or the file or its directory writable or owned by the user: `~/.local/bin/uv`,
     `~/miniconda3/bin/conda`, a Homebrew python) is **never started** by the automatic
     probe. It is reported by path: an interpreter and `uv` with the version a file gives
     or `version: null` ("version not checked", below), conda
     with the env names **read from disk** (T27, user rule: read files, execute nothing;
     `probe._conda_envs_on_disk`, `code-environment.md` §4): the conda root as base, the
     root's `envs/` subdirectories, and the paths in `~/.conda/environments.txt`, each
     kept only when it is a directory holding `conda-meta/`; ≤ 32 names of ≤ 39 chars, the
     bounds of the executed answer. Only directory entries and that one file's first
     64 KiB are read; no file inside an environment is opened.
   - **Tests** (`test_code_probe.py`): a planted `.tool-versions` and an asdf-like shim
     resolved by an injected `which`, with the process cwd in the linked folder: the
     sentinel is never written and the shim's cwd is under `~/.solus/code-info`.
     Tests: a fake conda root with `envs/` and an `environments.txt` (a missing path, a
     path without `conda-meta`, a relative line), the recording runner never called, the
     32-name and 39-char bounds, the bounded file read, a linked `conda`, and a `conda`
     with no root.
   - **Decided (user, T27).** The env names of a user-installed conda are shown again,
     from disk.
   - **Versions read from files (T34a; user, 2026-11-19, decision 3B; supersedes T27's
     "always not checked").** For an interpreter or `uv` the user controls, the probe
     reads the version where a file states it reliably and executes nothing. The first
     source that answers wins, and the answer names it in `version_source`:

     | `version_source` | for        | what is read                                                                                                                                                                             |
     | ---------------- | ---------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
     | `cellar`         | python, uv | the resolved path `…/Cellar/<formula>/<version>[_<revision>]/…`: `<version>` without the revision. The formula must be `python` / `python@X.Y` for an interpreter and `uv` for uv        |
     | `pyvenv.cfg`     | python     | `<venv>/pyvenv.cfg` for an interpreter at `<venv>/bin/…` (the link itself, not its target): the `version` or `version_info` key                                                          |
     | `conda-meta`     | python     | exactly one `<prefix>/conda-meta/python-X.Y.Z-<build>.json` for the resolved `<prefix>/bin/…`: `X.Y.Z` from the file's name                                                              |
     | `uv-receipt`     | uv         | `${XDG_CONFIG_HOME:-~/.config}/uv/uv-receipt.json`: its `version`, only when its `install_prefix` resolves to the directory the resolved `uv` is in                                      |
     | `lib`            | python     | exactly one `<prefix>/lib/pythonX.Y` directory: `X.Y`, a **partial** version, which this source name marks. None when the interpreter's own name (`python3.11`) says a different version |

     A version is two to four numeric parts (three for `conda-meta`, two for `lib`);
     anything else reads as no answer. Bounds: one path resolution, one file's first
     64 KiB through `safe_read.read_regular` (`pyvenv.cfg`, the receipt), and directory
     listings of at most 4096 entries (`conda-meta`, `lib`), where a longer directory
     answers nothing. No file inside a conda environment is opened. With no source the
     version stays `null`, and the entry carries the program file's `size` and `mtime_ns`
     (links followed) and no `version_source`.

   - **`check_versions: true` (T34a): the user's "Check versions" button.** A new optional
     input of `code.probe_environment`, registered strictly (a real boolean; any extra
     field, `"true"`, `1` or `null` refuses the call before the probe runs). With it, the
     probe runs `[program, "--version"]` **only** for the interpreters and `uv` the user
     controls that no file answered, through the same `probe.run_capture`: the private
     directory, `execute.isolated_env`, 10 s and 1 MiB. Each answer has
     `version_source: "checked"` beside the file's `size` and `mtime_ns`, so the API can
     keep the checked version until the file changes. A program whose path or realpath is
     in the linked folder is never checked, and conda has no version to ask. Pressing the
     button is the user's own action: SOL never sets this input, and without it nothing
     the user controls ever runs. "Never SOL" is enforced on the API's side, since the fork
     cannot tell callers apart: SOL's `code.probe_environment` is a Solus-owned wrapper
     (`runtime._probe_without_version_checks`) whose schema does not name `check_versions`
     and closes the object, so a model-proposed one is refused as `invalid_args` before
     any bridge call, and whose invoke refuses the key outright (`unauthorized`, never a
     silent strip) even when the fork's schema would allow it
     (`test_probe_check_versions.py`). The only sender is the person's own
     `POST …/code-environment/check-versions` (code-environment.md §2.1); it is never a
     SOL tool.
   - **Tests (T34a)** (`test_code_probe.py`, `test_code_server.py`): each file source,
     with the revision suffix, another formula's interpreter, several `lib/python`
     directories, a contradicting name, two conda records and a receipt for another
     prefix (all null); the recording runner never called without the input; with it,
     only the unknown user programs run, a real shim seeing the private cwd, no version
     selector and the 10 s bound; a program in the linked folder never run; the strict
     schema over the wire.

2. **No hidden argv.** For `code.exec`, `code.process_start` and `code.profile_capture`, if
   redaction would change any of the `program`, `command*`, `cwd`, `environment`, `profile` or
   `setup file` rows, the call is refused and nothing is parked: "the command contains
   secret-shaped values that cannot be shown on the approval card".
3. **Processes are tamper-checked too.** `process_start` takes the git-metadata digest at
   start and compares it when the process exits, is stopped or timed out, and at shutdown.
   `process_status` entries, the stop result and the outcome text carry `git_metadata_changed`.
4. **HOME is never the workspace.** Every executing action is refused when the workspace
   realpath equals or contains `HOME` or `~/.solus`. The Linux helper also refuses any `--rw`
   path that contains them.
5. **Caches are data only.** The declared writable caches are narrowed to `.cache`,
   `Library/Caches`, `.ros`, `.npm/_cacache`, `.pnpm-store`, `.cargo/registry/cache`,
   `.gradle/caches`, `.platformio/.cache`, `.arduino15/staging`, `.colcon`.
   `.local/share/uv`, `.local/share/pnpm`, `.cargo/git`, and the roots of `.gradle`,
   `.platformio` and `.arduino15` are removed, because they hold code that later runs outside
   the sandbox. Program resolution refuses any executable whose realpath is inside the
   writable set but outside the workspace.
6. **Capture card.** `code.profile_capture` rows add `profile` (`<name>`, plus `replaces
existing` when one exists) and `risk` (`project_scripts` for a workspace setup file). The
   fingerprint covers the profile name.
7. **Outcome on success.** For `code.exec`, `code.run` and `code.test` the output tail (≤ 3000)
   is included on exit 0 too.
8. **Profiles drop option-injection variables.** `NODE_OPTIONS`, `PERL5OPT`, `RUBYOPT`,
   `JAVA_TOOL_OPTIONS`, `_JAVA_OPTIONS` and `GCONV_PATH` are dropped at capture (in addition to §2.4).
   `PYTHONPATH` and `LD_LIBRARY_PATH` are kept.
9. Event `program` values must match `^[A-Za-z0-9._+-]{1,64}$`, otherwise `"other"`. The resume
   chain check locks the conversation row. Linux process start tokens include the boot id.
10. Residual, documented: the server re-plans at execute time and does not receive the approved
    fingerprint (a sub-second window between the cloud's re-plan and the server's). On macOS a
    copied `launchctl`/`osascript` binary escapes the `process-exec` literal denials (the
    AppleEvents/LaunchServices mach denials still apply).
11. **Name matching.** For programs that are not workspace-relative (bare names resolved from the
    environment, profile or pinned roots, and absolute paths), matching against every denied set
    (shells, interpreters, wrappers, elevation, git, ssh/scp/sftp) fails closed by prefix. A known name followed
    by the end, a version `[0-9][0-9.]*`, and/or tokens `[-.][a-z0-9.]+` is denied (`zsh-5.9`,
    `bash-5.2`, `php-cgi8.2`, `sudo-rs`, `sudo.ws`, `python3.12-intel64`, `env-x`, and the GNU `g`
    forms). Workspace-relative programs (`./env_setup.sh`, `tools/env-check.sh`) match on the exact
    normalised name only, for both the argv basename and the resolved realpath basename, because
    renaming a workspace file defeats any name rule anyway. Cloud and server both fail closed on
    unknown leading options for every interpreter, and a behavioural parity test runs both
    classifiers over a shared corpus. Path containment checks (writable roots, workspace,
    HOME/`.solus`) compare `(st_dev, st_ino)` of ancestors, so case-insensitive filesystems
    cannot fool them.
12. **Resume body.** `resume_confirmation_id` cannot be combined with `content` or `screenshot`
    (422).
13. **Shutdown.** On stdin EOF or a signal, the server ignores further SIGTERM/SIGINT while it
    stops processes, and escalates to SIGKILL within 1.5 s, so the SDK's 2 s termination window
    cannot cut cleanup short. Process-tree tracking prunes vanished pids and compares per-pid start
    tokens before signalling.
14. **Stop route.** A stop whose result does not arrive within the dispatch bound answers
    `504 stop_unconfirmed` (it may have landed); `404` is only for a process the server reports
    unknown.

## 10. Build auto-run and shell scripts (ADR-031 amendment 2026-10-19)

This section supersedes "every execution is confirmed" (§1 invariant 2) for the narrow class below.

### 10.1 Auto-run

In Build mode (`action_mode: do`), with `force_confirmation` false, a `code.exec` call executes
**without a card** when all of the following hold:

1. `CommandPolicy.classify(argv)` does not deny it, its risks are empty, **and it is a
   read-only command from the list below** (decided: ADR-031 amendment of 2026-11-18, which
   put THE list here; `agent/command_readonly.py` holds the same tables and a test keeps
   the two equal). The risk badges are a denylist, so the list is an allow list and fails
   closed. A command is read-only when one of these holds:

   - **info** — the argv is exactly `[program, "--version"]` or `[program, "--help"]`: one
     argument, any program.
   - **program** — the program's basename is exactly a listed name (exact basename,
     case-sensitive; no prefix, version suffix or normalised spelling: `ls2`, `gls`,
     `grep-3.11`, `LS` and `Cat` keep the card, and so does `HEAD`, which on Debian and
     Ubuntu is `lwp-request`, an HTTP client) and no argument is one that program's `refuse`
     line names.
   - **subcommand** — the program's basename (matched the same way: `PIP list` and
     `ROS2 pkg list` keep the card) and `argv[1]` (and `argv[2]`, where a group is named)
     are exactly a listed subcommand, with no option before them, and no argument is on the
     `refuse` line. For a program on the `no-option` line, no argument at all may start
     with `-`.

   A refused `--long` option is refused in any abbreviation and with `=value`, a refused
   `-x` option in any single-dash cluster (`-bc`, `-rR`), any other refused word exactly.

   For the **program** and **subcommand** rules, no argument may name a path on the
   `refuse-path` line, or climb with a `..` segment. The check is lexical: the argument,
   each part of it split at `=`, `:` or `,`, and a value attached to a short option
   (`-f/dev/x`), with repeated slashes and `.` segments collapsed and letter case folded
   (a macOS volume opens `/DEV/ttyUSB0`). So `cat //dev/ttyACM0`,
   `cat /dev/./ttyACM0`, `cat ../../dev/ttyACM0`, `cat /proc/self/root/dev/ttyACM0`,
   `grep --exclude-from=/dev//ttyACM0 x .`, `ls /dev`, `cat /DEV/ttyUSB0`,
   `cat /Dev/cu.usbmodem1`, `grep -f/DEV/ttyACM0 x` and `cat ../notes.txt` keep the card.
   The `hardware` badge reads a device path case-folded too.

   **Every path stays inside the linked folder (ADR-031 amendment of 2026-11-19, user
   decision, SOLUSDEV-326 T33).** For the **program** and **subcommand** rules, a command
   is not read-only when any path-like argument is absolute (starts with `/`), starts with
   `~`, or has a `..` segment: the `refuse-outside` line. Path-like means each non-option
   argument and each option value: separate (`-f /x`), attached to a short option (`-f/x`,
   and any suffix of a single-dash cluster from its third character, as in `-n5f~/x`), or
   after `=` (`--file=/x`); parts split at `:` or `,` count too. There are no exceptions
   and the rule fails closed: `cat /etc/passwd`, `cat ~/.ssh/id_ed25519`, `cat ../x`,
   `cat x/../../y`, `cat a/b/../../../c`, `grep --file=/x foo .`, `grep -f/x foo .`,
   `basename /a`, `ls /dev`, `df -h /` and `ls -Isrc/x` (its suffix `/x` is absolute) keep
   their card. `argv[0]` is the program, not a path it reads, so `/usr/bin/ls -la` still
   runs; the **info** rule names no path. The check is lexical and cannot see a symlink:
   the fork's plan answers `program_scope: "outside"` for a relative name that resolves
   out of the folder (item 2, §2.2). Why: a card-free read of `~/.ssh` or `~/.config`
   would bring files from elsewhere on the machine into the conversation, redacted only
   for known secret formats.

   ```text
   info: --version --help
   program: ls cat head tail wc grep find stat du df
   program: md5sum sha1sum sha256sum sha512sum
   program: uname nproc lscpu lsusb lsblk whoami
   program: pwd realpath readlink basename dirname
   refuse find: -exec -execdir -ok -okdir -delete -fprint -fprint0 -fprintf -fls
   refuse find: -files0-from -L -follow
   refuse du: --files0-from -L --dereference
   refuse ls: -L --dereference
   refuse grep: -R --dereference-recursive -D --devices -S
   refuse md5sum: -c --check
   refuse sha1sum: -c --check
   refuse sha256sum: -c --check
   refuse sha512sum: -c --check
   refuse wc: --files0-from
   refuse tail: -F --follow --retry
   refuse lscpu: -s --sysroot
   refuse lsblk: --sysroot
   refuse ros2: --filter
   refuse-path: /dev /proc
   refuse-outside: / ~ ..
   no-option: pip pip3
   subcommand ros2 interface: list show package packages
   subcommand ros2 pkg: list prefix xml executables
   subcommand pip: list show freeze check
   subcommand pip3: list show freeze check
   ```

   Why each refusal: `find` runs a program, deletes, or writes a file; `grep -R` and
   `-D read` read the devices a recursion meets; `grep -S` is BSD grep (macOS
   `/usr/bin/grep`), where it makes `-r` follow every symlink the walk meets, so
   `grep -rS x .` leaves the linked folder through a committed `r -> /` (GNU grep has no
   `-S` and exits on it); `--check` and `--files0-from` open files a
   list names, which the argv does not show (`wc`, `du` and `find -files0-from`: the list
   file can hold the `..` or absolute path that `refuse-outside` refuses in the argv, and
   Build writes a file in the folder with no card); `find -L` and `-follow`, `du -L` and
   `ls -L` (`--dereference`) follow every symlink a walk meets, so a committed
   `cfg -> ../..` takes a walk of `.` out of the linked folder, while `find -H`,
   `du -D`/`--dereference-args` and `ls -H`/`--dereference-command-line` follow only the
   names the argv carries, which the plan resolves (§2.2), and stay; `pip` and `pip3` take
   **no option** after a read subcommand (decided 2026-11-18, replacing their `refuse`
   lines, which pip's optparse aliases and abbreviations kept defeating): `pip --log`
   writes, `--python` runs another interpreter, `--keyring-provider` runs the `keyring`
   program, others ask a package index or fetch a URL, and `--path` reads
   `<dir>/*.dist-info/METADATA`. So `pip show numpy` and `pip list` auto-run, and
   `pip list --format=json` and `pip show -f numpy` keep the card;
   `ros2 --filter` is evaluated as Python on every message;
   `tail -F`, `--follow` and `--retry` reopen the file by NAME for the whole run (up to the
   600 s limit), so a link to a serial port that is not plugged in yet is opened when the
   board enumerates, long after every check (`tail -f` keeps the one descriptor it opened
   and stays listed); `lscpu -s`/`--sysroot` and `lsblk --sysroot` read files
   inside a directory the argv names (`<root>/sys/...`), which
   no check of the argv sees, so a link there to a device would be opened; opening a
   device node resets an auto-reset board, takes bytes from its reader, and `/proc` reaches
   the same nodes through `/proc/self/root`. Off the list, so behind a card: `touch`,
   `mkdir`, `echo`, `ros2 topic pub`, `cansend`, `mosquitto_pub`, `docker version` and
   `systemctl --user status`.

   **Dropped after review (2026-11-18): every `ros2` group that creates a DDS participant**
   — `topic`, `node`, `service`, `action`, `param` and `lifecycle`. Fast DDS loads
   `DEFAULT_FASTRTPS_PROFILES.xml` from the working directory, which for `code.exec` is the
   linked folder, and that file can name a log or persistence file to write or truncate and
   discovery peers on other hosts. This is about **`code.exec`**: there, `ros2 topic echo`,
   `ros2 node info`, `ros2 param get` and every other verb of those groups keep their card,
   whatever their arguments. The five bounded tools of §12 are a different thing and are
   **ungated**: `code.ros2_nodes`, `code.ros2_topics`, `code.ros2_node_info`,
   `code.ros2_param_get` and `code.ros2_topic_echo` each run one fixed argv with
   `--no-daemon` from an empty private directory, under the middleware environment rule,
   and only through a system-scope profile. **Decided 2026-11-18 (user): ros2 verbs that
   join DDS stay off auto-run; SOL uses those five tools instead.** (`--filter` stays
   refused should a row ever return.)

   **Dropped after the T21 review (2026-11-18): `ros2 bag info`.** It opens
   `<bag>/metadata.yaml` and then the storage files (sqlite `-wal`/`-shm` included) inside
   the bag directory, read-only and without `O_NOCTTY` (seen with strace). A cloned
   repository can commit `metadata.yaml` as a link to a serial port, and neither the path
   rule nor the fork's device check (§2.2) looks inside a directory an argument names.
   **Decided 2026-11-18 (user): `ros2 bag info` stays dropped**, because the
   `metadata.yaml` inside the named directory can be a device link; it only adds a card.

   **Dropped 2026-11-20 (user decision D1, SOLUSDEV-326): `ps`, `id` and every
   `arduino-cli` row** (`version`, `board list`, `board listall`, `core list`,
   `lib list`), reversing those rows of the 2026-11-18 list. An auto-run now runs confined
   (§3.1), where they answer wrong or fail: `ps` lists only itself, `id` shows no
   supplementary groups (so it would say the user is not in `dialout`), and every
   `arduino-cli` row exits 10 without `~/.arduino15`. They keep their card, and the
   approved run answers from the machine. `df` and `lsblk` stay, since the result tells
   SOL the run was confined (§3.1). So does `pip`, which misses `--user` packages because
   home stays empty inside (user decision D2, 2026-11-20).

   Also keeping the card, through a badge: the rustup proxies (`rustc`, `rustup`, `rustdoc`,
   `rustfmt`, `cargo-fmt`, `cargo-clippy`, `clippy-driver`, `rust-analyzer`, `rust-gdb`,
   `rust-gdbgui`, `rust-lldb`, `rls`) are project runners even for `--version`, since
   `rust-toolchain.toml` in the working directory picks the binary they run; `machinectl`
   carries `runs_shell`. (`run0` is denied since T22: it joined `ELEVATION` in both deny
   tables, §4, so it has no card at all.) So are `flake8`, `pylint`, `idf.py`, `conan` and `sbt`
   (review 2026-11-18): `flake8 --version` imports the module a repository's `setup.cfg`
   names under `[flake8:local-plugins]` (verified with 7.0.0); the other four load plugins,
   hooks or JVM options from workspace files and are listed without a local verification,
   which only keeps a card. So is `poetry` (T20b): project plugins load from
   `<pyproject dir>/.poetry/plugins` before `--version` and `--help` are handled (verified
   with poetry 2.2.1). And `west`, `mix`, `rebar3`, `dotnet`, `fab` and `cargo-miri`, which
   read workspace configuration that selects or loads code (the west manifest and
   extensions, `mix.exs`, `rebar.config`, the SDK `global.json` selects, a fabfile,
   `rust-toolchain`); they are listed without a local verification, which only keeps a
   card. The fork's `command_plan.PROJECT_RUNNERS` carries the same rows since T22 (every
   name in this paragraph answers `program_scope: "workspace"`, `--version` included, and
   `poetry` moved there from the subcommand table). To learn a project's
   pinned toolchain SOL reads its version files (`rust-toolchain.toml`, `.tool-versions`,
   `.python-version`, `.nvmrc`, `global.json`) instead of running anything.

   **Decided 2026-11-18 (user): `--version` and `--help` run only isolated: from an empty
   private directory with the version-selector variables unset, and only for a program
   installed outside the user's home and not writable by the user (fork, T22).** The
   project-runner names above are a denylist that cannot be complete (version-manager
   shims, linters with plugins); the isolation is what the info rule rests on.

   **How an info-only command runs (fork, T22; `execute.prepare`).** It applies to every
   plan whose argv is exactly `[program, "--version"]` or `[program, "--help"]`, approved
   on a card or auto-run alike, for `exec` and `process_start`:

   - **Working directory.** A fresh, empty directory, mode 0700, made for that one call
     under `~/.solus/code-info/` and removed when the call ends (also when the spawn
     fails). The plan's `cwd` and any directory a caller names are ignored. `~/.solus` is
     the one place no sandboxed command can write: macOS denies it, Linux never grants it,
     and a linked folder that holds it is refused (§9.4). It is deliberately not the temp
     directory, which every sandboxed command writes: a tool that walks up from its cwd
     for configuration (`poetry`, `flake8`, an asdf shim reading `.tool-versions`) meets
     only the fresh directory, `~/.solus/code-info`, `~/.solus`, and the user's own home
     and its parents. If that directory resolves into the linked folder or into anything
     the sandbox may write (HOME under the temp directory), or cannot be made, nothing
     runs: `no private directory to run --version/--help from`.
   - **Environment.** After the scrubbed environment, the profile and any caller's hook
     are applied (the `env_hook` seam of `execute_plan`), these are removed:
     `RUSTUP_TOOLCHAIN`, every `ASDF_*` and `MISE_*` variable, `PYENV_VERSION`,
     `NODENV_VERSION`, `RBENV_VERSION`, `GOENV_VERSION`, `JENV_VERSION`, `PLENV_VERSION`
     and `VIRTUAL_ENV` (the last also when the call names a workspace `environment`).
     The four after `NODENV_VERSION` are not in the user's sentence; they are selectors of
     the same kind and were added with it.
   - **Scope.** Auto-run still needs `program_scope: "system"`, which since T22 means
     outside HOME and not writable by the user (§2.2). A shim under `~/.asdf/shims` or
     `~/.cargo/bin` is `"user"` and keeps its card; isolated or not.
   - **The cloud checks the isolation, not only the scope** (`command_previews.command_rows`).
     An info-only plan that does not answer `isolated: true` is treated as having no known
     `program_scope`, so it always parks. A code server older than T22 never sends the key,
     never isolates the run and judges "system" without the HOME and writable tests, and
     the hello frame does not gate on a version: its `[program, "--version"]` keeps its card
     (`test_command_auto_run.py`).
   - **The card says so** (§5.2): the `cwd` row and an `isolation` row.
   - **Tests** (`test_code_info_isolation.py`): a planted `.tool-versions` whose `path:`
     entry names a workspace script, with an asdf-like shim that reads it from its cwd, is
     never loaded (the sentinel is written from the linked folder and not under the
     info-only run); a planted `DEFAULT_FASTRTPS_PROFILES.xml` is not in the directory the
     run sees. The proof with the real Fast DDS is §12's.
   - **Residuals.** The result's `cwd` field still echoes the plan's. For
     `process_start` the directory is removed as soon as the process has been spawned, so
     a long-running `--version` keeps a deleted working directory. A program that reads
     configuration from HOME (`~/.tool-versions`, `~/.config/...`) still reads it: that is
     the user's own, and no sandboxed command can write it outside the declared caches.
     Not so for an auto-run, which is confined (§3.1): HOME is empty there, and the private
     directory is bound read-only and is the working directory inside.

   Item-6 badges that do not depend on the deleted IPC name list: `socat`, the vim family
   (`vi`, `vim`, `gvim`, `nvim`, `view`, `ex`, `rvim`, `rview`, `evim`, `eview`, `gview`,
   `vimdiff`, `gvimdiff`, `vimx`) and `emacsclient` carry `runs_shell` on their card
   whenever they have **any** argument (T20b). This replaces the per-flag parsers, which
   kept missing forms (`-S`, `-u`, `-U`, `-s`, `--remote*`, abbreviations).

   **Closed — a symlink to a device (SOLUSDEV-326 T21).** The path rule reads the argument,
   not the file system, so `cat notes.txt` used to auto-run when a cloned repository carried
   `notes.txt -> /dev/ttyACM0`. The fork's plan now resolves and stats every argv value and
   answers `program_scope: "device"` for a character or block device (item 2, §2.2), which
   keeps the card and adds the `hardware` badge. After the T21 review it also answers
   `"device"` for a link to a device name that is not there yet, for a path through a
   process-relative node (`a -> /proc/self/cwd`), and for a device named by a value of the
   applied profile (§2.2). Since T22 a FIFO, a socket, and `/dev` and `/proc` with every
   name beneath them (but the five harmless nodes) answer `"device"` as well. Not covered:
   the two gaps recorded in §3.

   **Closed — auto-run reads outside the linked folder (T33, ADR-031 amendment of
   2026-11-19).** The sandbox restricts no read, so until this amendment an auto-run
   `cat ~/.ssh/id_ed25519` reached the conversation, redacted only for known secret
   formats. The `refuse-outside` rule above and `program_scope: "outside"` (item 2, §2.2)
   now keep that card for a path the argv names, and the `refuse` lines above keep it for
   the two known ways to a path the argv does not name: a list file (`--files0-from`,
   `-files0-from`) and a walk that follows symlinks (`find -L`/`-follow`, `du -L`,
   `ls -L`, and BSD `grep -S` with `-r`; `grep -R` was already refused). This closes those cases, not every read
   outside the folder. What remains is recorded in §3: a hard link, the time-of-check
   window, and a listed program that opens a path the argv does not carry in a way not
   found yet.

2. The server plan answers `ok: true` with `program_scope: "system"`. `program_scope` is a new
   plan field for every action: `"workspace"` when the resolved program's realpath is inside the
   workspace (a workspace script, a venv binary, a profile PATH entry under the workspace),
   otherwise `"system"`. A workspace program counts as running project code, so it keeps the card.
   `"device"` (SOLUSDEV-326 T21, §2.2) is answered before either when an argv value names a
   character or block device; it keeps the card too, and the card's risk row gains `hardware`.
   `"user"` (T22, §2.2) is answered instead of `"system"` for a program under the user's
   home, or one the user can write or owns, or in such a directory; it keeps the card and
   adds no badge. `"outside"` (T33, §2.2) is answered instead of `"user"` or `"system"`
   when an argument, its `=value` or a value attached to a short option exists and
   resolves outside the linked folder, symlinks followed; it keeps the card and adds no
   badge. `execution_policy` runs without a card only on the exact string
   `"system"`, so `"user"` and `"outside"`, like any value it does not know, park.

   **And the plan answers `confinable: true` (user decision 2026-11-19, §2.2, §3.1).** Build
   auto-runs a command only inside the bubblewrap namespace, so a plan the fork cannot
   confine has no scope Build may trust: on macOS, without a trusted `/usr/bin/bwrap`, when
   the smoke run fails, with a code server older than this change (no key), or when the
   program or a profile path is not visible inside. There Build auto-run of `code.exec` is
   off and the command keeps its card. Only the exact boolean `true` counts.

3. The `BuildExecutionPolicy` routine path succeeds: argument validation, two identical
   complete previews (the same `code.plan` rows and fingerprint as a card would show), and
   single use.

The call is then dispatched like an approved one, with one difference: the API adds
`confine: true` to the `code.exec` arguments it sends (after the model's own arguments were
validated and previewed; the model cannot send it, §2.1), so the command runs confined
(§3.1) or is refused with `confinement unavailable: the command was not run`. A run approved
on a card never carries it. An auto-run therefore sees an empty HOME, an empty `/tmp`, no
network and a read-only linked folder. It streams output, gets the 3000-char
outcome tail, and is filed to Error logging on a non-zero exit. Its tool result reaches the
model in the same turn, so there is no resume. Events: `sol.command.completed` gains `auto:
true|false`. Everything else keeps the card: risk-flagged exec, exec off the read-only list, `process_start/stop`,
`profile_capture/delete`, `create_environment`, `install`, `run`, `test`, and any exec whose plan
fails or is `program_scope: "workspace"`, `"outside"`, `"user"` or `"device"`. Guide mode never executes.

An auto-run that comes back as the fixed refusal (`confinement unavailable: the command was not run`, §3.1) is reported to SOL as not run: the outcome says Build tried to run it sandboxed and did not, and gives the reason. A timeout counts as ran. The policy then moves that proposal from consumed to deferred, so SOL's next identical proposal parks its card instead of being refused as already attempted. A plan that changed before it ran does the same. Build logs why it kept a card when the scope or the confinability kept it: the tool, the call id and `reason`, which is `not_confinable`, `not_isolated`, `no_scope` or `scope` (with the scope named), taken from the same preview. A card kept for a hardware risk, or a call the judge rejects, is not logged.

### 10.2 Shell scripts

`bash` and `sh` are allowed **only** in this shape, which both the cloud and the server check:
`[bash|sh, <script>, *args]`. `<script>` is a workspace-relative path with no `..` segment
that ends in `.sh` or `.bash` and does not start with `-`. No option may come before the script
(`-c`, `-s`, `-i`, `-e`, `--rcfile`, `--init-file`, `-o`, `+o`, … are all refused), and stdin is
closed. The server additionally resolves `<script>` inside the workspace as a regular file.
Every other shell form stays denied, as do other shells (zsh, fish, …). The command carries the
`runs_shell` and `project_scripts` risks, so it always shows a card.

### 10.3 Desktop output presentation

- Command output (the live region on a running card, the output kept under a decided card, and
  auto-run results in the transcript) renders in the same code-block surface as SOL's markdown
  code blocks: the same background token, monospace font, rounded border and padding. It is
  plain text, never HTML.
- Every markdown code block in SOL messages and every command-output block has a **Copy**
  button in its top-right corner. It copies the block's plain text, shows "Copied" for about
  1.5 s, and has an accessible name ("Copy code" / "Copy output").
- An auto-run `code.exec` shows in the transcript as a compact command row: the program
  basename, status (`exited N` / `timed out`) and an `auto` label. Its output block is
  collapsed beyond 12 lines, and the Copy button copies the full retained output.
- "Output display limit reached" appears only when the output really was truncated (the
  route's `truncated` flag or the client's own caps), never on completion alone.

### 10.4 What counts as project code (security review, 2026-10-19)

Auto-run must never execute workspace code without a card, so both of the following are
judged as running project code:

- **Cloud risk.** `project_scripts` is added for an interpreter (any `INLINE_CODE` name) given a
  non-option positional argument or `-m <module>`, and for project runners: `pytest`, `tox`,
  `nox`, `npm`, `npx`, `pnpm`, `yarn`, `bun`, `deno`, `cargo`, `go`, `make`, `ninja`, `cmake`
  (build or source dir), `colcon`, `catkin`, `ros2 run|launch`, `gradle`/`gradlew`, `mvn`,
  `rake`, `bundle exec`, `poetry|uv|pipenv|hatch run`, `platformio|pio run|test`.
  `--version`/`--help`-only invocations stay no-risk, except for the project runners §10.1
  lists as running project code whatever their arguments.
- **Not project code, and still not "system" (SOLUSDEV-326 T22).** A program that passes
  every test below but lives under the user's home, or that the user can write or owns, or
  whose directory the user can write or owns, answers `program_scope: "user"` (§2.2): a
  version-manager shim, a `pip install --user` script or a toolchain under `~/.cargo/bin`
  decides what it runs from files no check here reads. `"user"` keeps the card. The fork's
  project-runner table mirrors the cloud's since T22 (§10.1), so the same names answer
  `"workspace"` on both sides.
- **An info-only command never runs in the linked folder (T22).** `[program, "--version"]`
  and `[program, "--help"]` run from an empty private directory with the version-selector
  variables removed (§10.1 "How an info-only command runs"), so a file the workspace
  plants for a tool to find from its working directory (`.tool-versions`,
  `rust-toolchain.toml`, `DEFAULT_FASTRTPS_PROFILES.xml`, `setup.cfg`) is not there to be
  loaded. The runner names remain as defence in depth.
- **Server scope.** `program_scope: "workspace"` for shell scripts, for interpreters given a
  script or module, for project runners, and whenever the resolved program path (before or
  after symlinks) or a workspace venv's bin dir holds the program. An applied profile counts too
  (`command_plan.SEARCH_PATH_VARIABLES`, SOLUSDEV-321 P6 R136/R137): it reaches the workspace
  when any variable's value names an absolute path inside it, or when a search-path or
  load-configuration variable (PATH, the language search paths, Python's prefix, user site,
  platform lib dir, executable and bytecode cache, the ament/colcon/CMake/ROS prefixes, the DDS
  configuration files, libcrypto's) has an empty or relative entry, which means the working
  directory. **A profile captured from a setup file inside the linked folder is always
  `"workspace"`, whatever its values (T21 review)**: project code computed every value, and
  it can name any directory outside the folder — with `repo/firmware` linked, a `PATH` entry
  `<repo>/tools/bin` put a repository `cat` ahead of the pinned roots under `"system"`. The
  same holds for a profile captured with `extends` on top of such a profile, however long
  the chain (a ROS setup file prepends to the PATH and prefix paths it extends), and for
  one whose `extends` can no longer be loaded or loops. Only a profile from an `/opt/ros`
  setup file, extending nothing or only such profiles, is judged by its values; those are
  also checked for devices (§2.2), and a value `realpath` cannot follow counts as reaching
  the workspace. The ungated `code.ros2_nodes`/`code.ros2_topics` (§12) answer "use
  code.exec" for every profile that is not `"system"`. Right before spawn, the server re-resolves the program's realpath and scope, and
  refuses if either changed since planning. The scope re-check includes the device check of
  §2.2, so a file swapped for a link to a device between plan and spawn is refused with "the
  program changed after it was planned".
- **Cloud badge for device paths (defence in depth).** `hardware` is flagged for an argument
  or its `=value` that names `/dev/tty*`, `/dev/cu.*`, `/dev/serial*`, `/dev/char/`,
  `/dev/block/`, `/proc/<x>/root/` or `/proc/<x>/fd/`, as written and after collapsing `//`
  and `normpath`. It is a badge, never a denial; the server scope above is the gate.

Live output (§5.4): the server packs complete lines into each progress frame, up to the
2048-char frame limit, so normal bursts are not dropped. `truncated` means a real cap was hit.

## 11. Interactive processes (ADR-031 amendment 2026-10-19, interactive)

### 11.1 Code server

- **Starting.** `code.process_start` gains `interactive: bool` (default false). When it is true,
  the child is attached to a Solus-owned pseudo-terminal: `os.openpty()`, with the slave fd as
  stdin, stdout and stderr, `start_new_session`, and the slave closed in the parent. It runs
  through the same sandbox wrapper. The master is read by the registry. Non-interactive
  processes keep stdin closed.
- **REPLs are refused.** Interactive mode refuses an interpreter (any `INLINE_CODE` name) or a
  shell that has no script or module argument (no non-option positional and no `-m`). Reason:
  "interactive mode needs a script or program, not a REPL or bare shell".
- **Output.** PTY output is decoded as UTF-8 with replacement. ANSI/CSI/OSC escape sequences
  and C0 controls other than `\n` and `\t` are removed, `\r\n` becomes `\n`, and a lone `\r`
  ends the line. The result goes into the existing bounded line ring. A trailing partial line (a
  prompt without a newline) is held as `pending_line`, capped at 512 chars.
- **`awaiting_input`.** True when the process is interactive and running, there has been no
  output for at least 1.5 s, and either `pending_line` is non-empty or the last line matches a
  prompt pattern (case-insensitive): `press (enter|return|any key)`, `\[y/n\]`, `\(y/n\)`,
  `continue\?`, or a line ending in `:`, `?` or `>` after trimming. Each newly detected prompt
  increments `prompt_seq`. Any output, or any input sent, clears `awaiting_input`.
- **`code.process_status` entries** gain `interactive`, `awaiting_input`, `prompt_seq` (int)
  and `prompt_tail`: the last at most 5 lines plus `pending_line`, at most 1024 chars, control
  characters removed.
- **`code.process_input`** (gated). Args: `{process_id, text: str ≤ 1024, enter: bool = true}`.
  `text` must be printable, with no control characters at all; a newline comes only from
  `enter`, which writes `\n`. It is refused when the process is unknown, not running, or not
  interactive. Result: `{ok, process_id, sent_chars, reason}`.

### 11.2 Cloud

- **Card.** `code.process_input` is gated by the allowlist. Its preview reads `code.process_status
{process_id}` and shows these rows:

  - `process` (name or program basename)
  - `prompt` (the redacted `prompt_tail`)
  - `input` (the exact text, or `⏎ Enter` when `text` is empty)
  - `plan fingerprint` over `{process_id, prompt_seq, text, enter}`

  The call is refused, not parked, when redaction would change the `input` row, or when the
  process is not awaiting input.

- **Enter-only exception** (code-owned, Build mode, not force_confirmation — except on a wake
  turn, below). `{text: "",
enter: true}` runs without a card when the process is interactive and `awaiting_input` is true.
  It follows the same two-preview, single-use routine path as auto-run. Guide mode refuses.
- **User input route.** `POST /api/v1/projects/{project_id}/code/processes/{process_id}/input?machine_id=…`
  with body `{text, enter}` (same bounds) dispatches `code.process_input` over the caller's own
  bridge session. It is a direct user action with no card. Rate limited to 60/min per user and
  project. Errors are `404` (unknown process), `409 bridge_offline`, `409 not_waiting`, `422`.
- **Wake turn.** `MessageCreate` gains `process_prompt: {process_id, prompt_seq}`. It is mutually
  exclusive with `content`, `screenshot` and `resume_confirmation_id` (422 otherwise). It is
  accepted only when all of these hold:

  - a TOOL turn in this conversation recorded a successful `code.process_start` with that
    `process_id`;
  - a live `code.process_status` over the caller's own bridge shows `awaiting_input` with the
    same `prompt_seq`;
  - this `(process_id, prompt_seq)` has not woken a turn before (`409 already_woken`).

  It counts toward the 6-in-a-row continuation cap (`409 resume_limit`) and passes the same
  budget and frequency gates. A wake is a turn the person did not type and its program's output
  may be adversarial, so it runs with `force_confirmation` on whatever the client sent (Phase 4
  M1): every write it proposes parks a card, except the Enter-only input above sent to the
  process that woke the turn (`BuildExecutionPolicy(enter_only_process=<wake process_id>)`),
  which keeps its two-preview waiting check. An Enter the model aims at any other process parks
  a card, since the woken program's output could name one.
  The exemption lifts only the wake's own force: when the client itself sent
  `force_confirmation: true`, a bare Enter parks a card too. Before the turn runs, the server persists a TOOL turn
  `code.process_status → waiting for input` whose result value carries `{process_id,
prompt_seq, prompt_tail}`, so the tail reaches the model only as fenced history data. The
  Solus-authored instruction names the process and program, and tells SOL three things:

  - say what the program is asking;
  - when it only needs Enter and nothing physical from the person, it may send Enter with
    `code.process_input`;
  - otherwise ask the person, and wait.

- **Events.** `code.process.input {via: "ui"|"sol", auto: bool, chars: int}`, and
  `sol.turn_woken {process_prompt: true, chain}`. No input text and no output appear in events.
- **Prompt guidance.** Use `process_start` with `interactive: true` for programs that ask
  questions or say "Press Enter". Relay what they ask in plain words. Never invent an answer the
  person has to give.

### 11.3 Desktop

- **Waiting row.** The processes strip marks a waiting process with a "Waiting for input" badge,
  its `prompt_tail` in a CodeBlock (Copy button included), a text input, a **Send** button
  (sends text plus Enter), and an **Enter** button (bare Enter). These call the user input
  route. Busy and error states are shown, and the input is cleared on success.
- **Wake.** When polling sees a new `prompt_seq` for an interactive process that this
  conversation started (the desktop records `process_id → conversation` from the
  `code.process_start` outcome), the client starts a wake turn with
  `process_prompt` and no user bubble. `409 already_woken` is ignored. `409 resume_limit` shows
  "SOL paused — reply to continue". It wakes at most once per `(process_id, prompt_seq)`.
- **Card.** A `code.process_input` card is a command card. It shows the prompt and input rows,
  and Cmd/Ctrl+Enter approves it under the same arming rules as other command cards.

### 11.4 Error codes added during implementation

- **User input route:** `504 input_unconfirmed` means the input was sent but no reply arrived in
  time. `409 not_waiting` also covers a process that is not interactive or not running.
- **Wake turn:**
  - `404 not_found` when this conversation has no successful `code.process_start` with that
    `process_id` (this also covers another member's or another team's conversation).
  - `409 bridge_offline` when the caller's own bridge is missing or does not answer.
  - `409 not_waiting` when the live status is not awaiting input or `prompt_seq` differs.
  - `402` and `429` from the budget and frequency gates; these do not use up the wake.
- **Card and wake details.**
  - The `process_input` card's `prompt` row is the redacted tail, at most 500 chars.
  - Approving after the prompt has moved on is refused as stale.
  - The wake instruction names the process id and program basename, not the model-chosen
    process `name`.
  - An approved `process_input` card does not trigger a resume turn; the next prompt wakes SOL.

## 12. The live ROS graph: five fixed-argv reads (SOLUSDEV-321 P6, SOLUSDEV-326 P5)

Five **unconfirmed** reads (allowlist `requires_confirmation: false`, `timeout_seconds: 30`),
implemented in `integrations/mcp/code/solus/ros2_reads.py` (the environment rule in
`solus/ros2_env.py`). `code.ros2_nodes` and
`code.ros2_topics` are SOLUSDEV-321 P6 (flagged for human ratification); `code.ros2_node_info`,
`code.ros2_param_get` and `code.ros2_topic_echo` are SOLUSDEV-326 P5, ratified by the user
in-chat 2026-11-18 (ADR-031 amendment 2026-11-18: ROS 2 verbs that join DDS stay off Build
auto-run, so these reads are tools with a fixed argv instead). The echo's argv was re-ratified
the same day with `--no-daemon` (allowlist, 62116632), and the fork runs exactly that (T25).

| tool                   | args (beside the shared ones) | fixed argv                                                                              | answer                                                                                                                                                    |
| ---------------------- | ----------------------------- | --------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `code.ros2_nodes`      | —                             | `ros2 node list --no-daemon --spin-time 2`                                              | `{ok, nodes: [name], truncated, reason}`                                                                                                                  |
| `code.ros2_topics`     | —                             | `ros2 topic list --no-daemon -t`                                                        | `{ok, topics: [{name, type}], truncated, reason}`                                                                                                         |
| `code.ros2_node_info`  | `node: str`                   | `ros2 node info <node> --no-daemon`                                                     | `{ok, node, publishers, subscribers, service_servers, service_clients, action_servers, action_clients, truncated, reason}`, each list `{name, type}` rows |
| `code.ros2_param_get`  | `node: str, parameter: str`   | `ros2 param get <node> <parameter> --no-daemon --timeout 5`                             | `{ok, node, parameter, type, value, truncated, reason}`                                                                                                   |
| `code.ros2_topic_echo` | `topic: str`                  | `ros2 topic echo <topic> --once --timeout 10 --no-arr --truncate-length 64 --no-daemon` | `{ok, topic, message, truncated, reason}`                                                                                                                 |

Every read also takes the shared, optional `{profile?: str, domain_id?: int,
rmw_implementation?: str}`. The input schemas are strict: unknown fields are refused and nothing
is coerced.

- **Only names come from input, never an option.** `node` and `topic` are fully qualified ROS
  names (a leading `/`, then the grammar `^/?[A-Za-z_][A-Za-z0-9_/]*$`, at most 256 characters);
  `parameter` is dotted identifiers (`^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$`, at
  most 256 characters). So nothing can start with `-`; a refused name runs nothing and is not
  echoed back. `ros2 topic echo --filter` evaluates a Python expression: it is never passed. A
  name is still an argument, so the planner judges it like any argv path: one that is a device
  node (`/dev/…`) or lies inside the linked folder is not system scope and is refused here.
- **One environment rule for all five (`ros2_env.middleware_env`).** The read is the only
  caller that passes `execute_plan(env_hook=…)`; `code.exec` never does. The hook rewrites the
  finished child environment after every judgement (the pre-spawn scope re-check is unchanged):
  - **The middleware configuration variables are unset**, whatever the captured profile holds:
    `FASTRTPS_DEFAULT_PROFILES_FILE`, `FASTDDS_DEFAULT_PROFILES_FILE`,
    `FASTDDS_ENVIRONMENT_FILE`, `CYCLONEDDS_URI`, `NDDS_QOS_PROFILES`,
    `ZENOH_ROUTER_CONFIG_URI`, `ZENOH_SESSION_CONFIG_URI`, `ZENOH_CONFIG_OVERRIDE`. Each names a
    file (or inline configuration) the DDS or Zenoh layer loads at start; these are what the
    allowlist's ratified text calls "the middleware configuration variables".
  - **`ROS_DOMAIN_ID` and `RMW_IMPLEMENTATION` come only from the call**: `domain_id` (a strict
    integer 0–232) and `rmw_implementation` (one of `rmw_fastrtps_cpp`, `rmw_cyclonedds_cpp`,
    `rmw_connextdds`, `rmw_zenoh_cpp`). A value outside those is refused before anything runs.
    When the call gives none the variable is **dropped** (ROS defaults: domain 0, the
    distribution's default middleware), whatever the profile sets.
  - **The domain and the middleware come from the project's ROS settings, never from the
    model.** The rule (user decision 2026-11-18): for every `code.ros2_*` tool the cloud removes
    `domain_id` and `rmw_implementation` from the schema the model sees, refuses (and never
    dispatches) a model call that carries either key, and adds both itself from the settings of
    the turn's own project, loaded through the team / project scoping layer; a setting that is
    unset leaves its key out. The fork only validates the two values. **Built (T23b).** A
    project carries `settings {ros_domain_id, ros_middleware}` (507068fa: `projects.settings`,
    `PATCH /projects/{id}`, API.md §2.3). `agent/tools/ros_live.py` (2679f7fb) wraps all five
    reads: the schema the model sees holds the names and `profile` only (extra forbidden,
    strict), a call carrying anything else is refused before any fork call, and `domain_id` /
    `rmw_implementation` are added from the turn's project, read under its team.
  - Proven against the real `ros2` (`tests/test_ros2_reads_real.py`, Jazzy / Fast DDS, domain
    231, localhost only): a planted profiles file that would create a log file is never loaded
    by the read, and is loaded by plain `ros2` both from the working directory and through
    `FASTRTPS_DEFAULT_PROFILES_FILE`.
- **The three new answers.** All are bounded, with whole ANSI colour sequences and control
  characters stripped (tab and newline stay). Fast DDS log lines are dropped before anything is
  parsed, for all five reads: the sandbox denies `/dev/shm`, so every participant prints three
  coloured `<date> [RTPS_TRANSPORT_SHM Error] …` lines on stdout ahead of `ros2`'s own output.
- **Secrets in these answers.** The fork answers `value: "[REDACTED]"` when the parameter's name
  holds a secret label (`token`, `secret`, `passwd`/`password`, `api_key`, `authorization`,
  `cookie`, `private_key`, `credential`; the cloud's key-name list, `untrusted._SECRET_KEY`, any
  case, anywhere in the dotted name). It does not mask an echoed `message`, and its label list
  misses common robot secret
  names (`wifi.psk`, `mqtt.pass`, `wifi.passphrase`, `aws.access_key`, `ssh_key`,
  `signing_key`, `db.pwd`, `jwt`, `bearer`). **The cloud closes both before anything leaves the
  API: the parameter names in T26, the echoed message in T28 (the echo rule below).** Until T28
  an echoed message passed `redact_text` only, which knows formats and a short label list, so
  a plain-word secret under a secret-named field or topic reached the model in clear.
  `agent/tools/ros_live.py` wraps `code.ros2_node_info`, `code.ros2_param_get` and
  `code.ros2_topic_echo` as well as the two listings, and rebuilds each single answer from the
  companion's, which is untrusted: known keys only, the names taken from the validated call,
  node rows re-checked against the grammar (at most 512 per list), `message` and `value`
  through `redact_text` (after the echo rule, for `message`), and `value` answered
  `[REDACTED]` when the parameter's name holds a
  secret label or one of the whole words `key`, `psk`, `pass`, `passphrase`, `pwd`, `jwt`,
  `bearer`, `auth`, `session`, `apikey` (words are split at `.`, `_` and case changes, and
  also matched on the lowercased name, so `authKey`, `SSHKey` and `kEy` are masked and
  `keyframe` and `author` are not; T26).
  **The echo rule (T28)** applies that same name rule to `code.ros2_topic_echo`, before the
  text redaction and the caps:

  - A topic with a secret-named `/`-separated segment (`/robot/wifi/psk`, `/mqtt/password`)
    answers `message: "[REDACTED]"`; `topic`, `ok`, `truncated` and `reason` are kept, as for
    a secret-named parameter.
  - Otherwise each YAML line that opens with a secret-named field (after any `- ` of a
    sequence item) has its value replaced by `[REDACTED]`, and so has every line beneath that
    field (a nested message's scalars, sequence items, a folded or block scalar's
    continuation lines) until the indentation returns to the field's own. A line beneath is
    masked whole (its indentation, then `[REDACTED]`), field name included: a quoted
    scalar's continuation line can be shaped like a field name. Indentation counts any
    whitespace, including the Unicode line and paragraph separators (U+2028, U+2029) rosidl
    writes raw inside a quoted scalar, so a continuation line that opens with one is still
    beneath its field. So `psk`, `pass`,
    `mqtt_pass`, `auth_token`, `session_id`, `wifiPass`, a nested `api_key`, everything
    under `auth:`, and all of `password: correct horse battery staple` are masked; `ssid`,
    `frame_id`, `keyframe_id` and `value` are kept.
  - An echo the fork cut at its head (stdout over 16 KiB; only the tail is kept) can start
    beneath a field whose own line was cut away. Its lines before the first top-level field
    (column 0, not a sequence item) are masked the same way, whatever that field was named.
  - The rule over-masks, which is the safe side: `diagnostic_msgs/KeyValue`'s `key:` field is
    masked (its `value:` is kept), and so is every message of a topic such as
    `/session_manager/status`. Read those with an approved `code.exec`.
  - It reads field names as rosidl writes them (identifiers at the start of a line). A quoted
    key, or a key inside a string value (`data: '{"psk": "x"}'`), is not seen.

  T26
  also masks URL userinfo (`scheme://[REDACTED]@host`, up to the authority's last `@`, so a
  raw `@` in a password is covered, or up to the `...` rosidl leaves when the echo's
  `--truncate-length 64` cuts a string field before the `@`) in every text of a single read
  and passes node rows through `redact_text`. One ceiling remains: a value the fork cut with
  no marker (a parameter value at 2000 characters, an echo message at 8000 bytes) can end
  inside an authority, and that tail of userinfo is not masked. The whole answer is cut to fit under
  `TOOL_RESULT_CAP`, and `prompt.contain_result` then frames it as data like every other tool
  result (`packages/api/tests/test_ros_live.py`). A plain-word secret under an ordinary
  parameter, field or topic name (a `std_msgs/String` `data:` on `/robot/chatter`), in a form
  `redact_text` does not know, is still not masked. `redact_text` judges text by its own,
  longer label list: the key-name list above plus `psk`, `passphrase`, `sshpass`, `mysql_pwd`,
  and bare `pass` as a word of a key (`pass`, `db_pass`, `wifi_pass2`). Its one exception is a
  filter or iteration setting. The key holds `pass` once, with no digit beside it. It has
  `low`, `high`, `band`, `notch`, `all`, `first`, `second`, `last`, `single`, `multi`, `two` or
  `by` right before `pass`, or `through` or `count` right after it. Every word after `pass` is
  a filter or iteration word (`through`, `count`, `filter`, `cutoff`, `freq`, `frequency`,
  `hz`, `order`, `coeff`, `coefficient`, `gain`, `band`, `width`, `enable`, `enabled`). The
  value is a plain number or boolean. So `low_pass_cutoff: 20.0` and `pass_through: true` stay
  readable in text, while `low_pass_filter: butterworth` and `first_pass_code: 4829` are
  masked. The name rule above has no such exception: a parameter or field named
  `low_pass_cutoff` is masked in these answers. `redact_text` looks for the value under a
  secret label after the key's `=` or `:`, on that separator's line; a line break may stand
  between the key and the separator. When nothing but blanks follows the separator on its line,
  the value is on the lines below, blank lines skipped: the lines indented deeper than the key,
  or else the first word of the next line. When the first of those lines is itself a key
  (`name: …` or `name = …`, written with that blank: `user:pass` and `a=x` are values), it is
  read as the next setting, or as a key under the label, and not as the value. When only a
  `# comment` or a YAML tag or anchor (`!!str`, `&a`) follows the separator, only deeper lines
  can be the value: a plain-word value on the next line at the key's own indent is not masked.
  In a URL, `redact_text` masks userinfo that holds a password, with or without a user name
  before the colon (`redis://:<password>@host` becomes `redis://[REDACTED]@host`). `redact_text`
  also masks a password given on a command line: after `sshpass -p`, attached to `-p` after
  `mysql`, `mysqldump` or `mariadb` (a `docker` or `podman` `run`/`create` port mapping excepted),
  and in `-u user:<password>`, spaced or attached. These command-line rules live in
  `agent/tools/command_redaction.py`; the rest of `redact_text` is in `agent/tools/untrusted.py`.

  - `ros2_node_info`: rows are parsed from the `Subscribers:`, `Publishers:`,
    `Service Servers:`, `Service Clients:`, `Action Servers:` and `Action Clients:` sections.
    A row's name must be a fully qualified ROS name and its type `pkg/msg|srv|action/Name` (the
    first one when `ros2` prints several); other lines are dropped. At most 512 rows per list;
    `truncated` past that or when the output tail was cut, and then rows before the first
    section header left in the tail are dropped.
  - `ros2_param_get`: Jazzy's `<Type> value is: <v>` answers `type: "<Type>"`, and
    `<Type> values are: <v>` answers `type: "<Type> array"`; `value` is the text `ros2` printed,
    at most 2000 characters. `Parameter not set.` answers `ok: true`, `type: null`,
    `value: null`, `reason: "parameter not set"`. Any other output answers `ok: false`, and so
    does an output whose tail was cut: its label line is lost, and a later line of the value (a
    node sets its own string) could pass for one.
  - `ros2_topic_echo`: `message` is the first message's YAML text, at most 8000 bytes (arrays
    left out and strings cut at 64 by `ros2` itself; a lost-message notice is not a message).
    A message ends only at a line that is exactly `---`: the same dashes inside a string field
    are printed indented and stay part of the message.
    No message inside the 10 s timeout answers `ok: false`, `reason: "no message within 10 s"`.
  - A failing `ros2` answers a fixed reason, never its output: `node not found`,
    `topic not found` (no type could be determined), or `ros2 exited <code>`.

- **Why ungated is safe here, and only here.** Each call plans its fixed argv exactly as `exec`
  would (§2.1: the program resolved without the inherited PATH, the deny table, the OS sandbox of
  §3), with `ros2` found only through the captured profile the call names (`code.profile_capture`
  of `/opt/ros/<distro>/setup.bash`). It runs only when `command_plan.program_scope` judges that
  plan **system** scope over the profile's variables (§10.4): `ros2` is a Python program over a
  DDS layer, so Python's own variables count (`PYTHONPATH`; R136 `PYTHONUSERBASE`, `PYTHONHOME`,
  `PYTHONPLATLIBDIR`, `PYTHONEXECUTABLE`; R137 `PYTHONPYCACHEPREFIX`, `__PYVENV_LAUNCHER__`), and
  so do the configuration files it loads (the middleware configuration variables of §12, one
  list in code, and `OPENSSL_CONF`, `OPENSSL_MODULES`, `OPENSSL_ENGINES`), as does any variable whose value names a path inside the
  folder. A profile that reaches the linked folder —
  a colcon workspace overlay, or a Python user site inside it — can load project code (a ROS CLI
  extension), so it is refused with "the profile reaches the linked folder (a workspace overlay):
  use code.exec", and `code.exec` keeps its card. No profile, or one whose PATH holds no `ros2`,
  answers "ros2 not available: capture a ROS profile first".
- **Run from an empty directory (R136, R137; T25).** Only the working directory changes: the read
  runs from a fresh, empty, 0700 directory that `execute.private_directory` makes under
  `~/.solus/code-info` (the place §10.1's info-only runs use, which no sandboxed command can
  write) and that is removed when the read returns. Not the temp directory, which every
  sandboxed command can write; when the directory cannot be made the read refuses with "no
  private directory to run --version/--help from" and runs nothing. Never the
  linked folder, never a directory the profile names — because a program treats its working
  directory as its own (Fast DDS loads `DEFAULT_FASTRTPS_PROFILES.xml` from it; Python puts it on
  the import path for `-c`/`-m`). Everything that judges the command stays on the linked folder
  (`execute.prepare(root, plan, cwd=…)`): program resolution, the child environment, the
  sandbox's writable workspace, and the scope judgement re-run right before spawn, which refuses
  with "the program changed after it was planned" when a profile entry has come to reach the
  folder since planning.
- **`~/.ros` must exist.** rcl writes its log under `~/.ros/log`, and the sandbox grants a declared
  HOME cache only when it already exists (§9.5); without it `ros2` exits 1. So the read refuses
  first, running nothing: "ros2 needs its log directory ~/.ros, which the sandbox lets it write
  only when it exists: create it (or run ros2 once on this machine) and ask again".
- **Nothing outlives the call.** The executor kills the command's process group and every
  descendant once the leader exits (§9.13). All five pass `--no-daemon`, so none starts or asks
  a ROS 2 daemon. **Decided 2026-11-18 (user): the echo's argv was re-ratified with
  `--no-daemon`** (allowlist, 62116632). Without it Jazzy's echo asked whatever listens on
  `127.0.0.1:(11511 + domain)` for the topic's type and QoS, or spawned a daemon; such a
  listener carries its own middleware configuration, not the project's settings. Proven
  against the real `ros2` (`tests/test_ros2_reads_real.py`, domain 231, localhost only): a
  listener on `127.0.0.1:11742` receives no request during any of the five reads, and no ROS 2
  daemon process is left afterwards.
- **The answer is data, bounded.** Each line is checked against the ROS name grammar
  (`^/?[A-Za-z_][A-Za-z0-9_/]*$`, at most 256 characters; a topic's type against
  `pkg/msg/Type`); at most 512 names, `truncated` past that or when the output tail was cut,
  and then the tail's first line, which may be the end of a longer name, is dropped. A failing
  `ros2` answers `ok: false` with `ros2 exited <code>`, never its output.
- **The cloud only raises what it already holds (R131).** `agent/tools/ros_live.py` wraps the
  five bridge tools (by composed name AND the unconfirmed gate); a listing's answer
  (`code.ros2_nodes`, `code.ros2_topics`) reaches the model unchanged, and only a listing
  raises anything. Then, never failing the call, it re-applies the grammar and calls
  `graph/inference/ros_edges.py:confirm_live` under the project lock, which applies the grammar
  again itself. A live node name raises
  every live inferred `publishes`/`subscribes` edge of that node, and a live topic every such
  edge to that topic (when both types are known they must agree), to 1.0 through
  `graph/edges.py:annotate_edge(confirmed_by=EdgeEvidence(kind=bus_enumeration, ref="ros2 node
list" | "ros2 topic list"))`. A name no edge carries writes nothing: no entity and no edge is
  ever created from live output, since any DDS participant on the network can announce one. The
  event `ros.live_confirmed {tool, seen, bumped}` carries counts only.
- **DDS in the sandbox.** The Landlock sandbox grants no write to `/dev/shm`. On the
  development host (Jazzy, Fast DDS 2.14) Fast DDS logs that its shared-memory transport could
  not start ("Failed to create Shared Memory Manager … Permission denied") and discovers the graph
  over UDP: a `demo_nodes_cpp` talker running outside the sandbox was listed as `/talker`, and
  `/chatter [std_msgs/msg/String]` among the topics (SOLUSDEV-321 P6 report, live run).
