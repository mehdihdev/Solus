# P6 suites (SOLUSDEV-326)

Code under test: `6f6694dc` for the serial run, then `8280c3e0` for the two re-runs after the one
fix the run found (below). Branch `SOLUSDEV-326-robot-onboarding`. P6 is `ca47433f..8280c3e0`: 166
commits, 151 files. Between the two commits only docs changed (`533b84cf`). The commit that adds
this file and the completion section changes nothing else. Run 2026-11-21 07:44–08:38 EST; the
re-runs 08:40–08:50 EST. Eleven commits followed the same day (`ca4c8b77` to `bc47a596`), three of
them documents only (`ca4c8b77`, `fecaf77c`, `8d168fe2`); they and the live run have their own
section, "Live run, 2026-11-21".

P6 ("a robot computer over SSH") changes livebench, the API, the code fork (one deny table), the
contracts package and the docs, so every suite ran.

Method: one script ran the slices one after another from `/home/beeboss/Solus`, one pytest
invocation at a time, as `env -u VIRTUAL_ENV uv run --no-sync pytest -q -p no:cacheprovider …`.
API runs set `SOLUS_TEST_DATABASE_URL=postgresql+asyncpg://solus:solus@localhost:5432/solus_test_d7fa72c2_p6s`
inline (never exported). Nothing else used the database during the run: the shared Postgres
container had crashed under parallel test load earlier that day (completion report, P6 §7), so the
fix lanes had finished and no other run overlapped. No hardware was opened, no API, worker or
desktop was started, no model provider was called, and no real `ssh` ran in these suites. The
relay's tests ran under CPython 3.8 and 3.10 as well (`SOLUS_RELAY_PYTHONS`).

## Verdict

**No failure remains.** One test failed in the serial run: the one-token-estimator ratchet
(`tests/test_token_estimator_ratchet.py::test_single_estimator`), tripped by a line-shortening loop
that P6-T8 added (`len(line) * 3 // 4` in `agent/tools/hardware_hosts.py`). It is a length, not a
token estimate; `8280c3e0` spells it as a named share and the slice is green. Nothing carried over
from the earlier records: the two code fork failures and the bench-dependent livebench test of
`P5-suites.md` pass or skip here (the CH343 test skips when the adapter is absent).

## Slices

| #   | Command                                                                                                                                            | Result (pasted)                                                              | Wall  |
| --- | -------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------- | ----- |
| F   | `-n 8 integrations/mcp/code/tests`                                                                                                                 | `2097 passed, 16 skipped in 25.99s`                                          | 26 s  |
| FS  | `SOLUS_REQUIRE_SANDBOX=1 … -m real_sandbox integrations/mcp/code/tests` (a skip is a failure)                                                      | `39 passed, 7 skipped, 2067 deselected in 41.62s` (the 7 are macOS-only)     | 42 s  |
| B   | `SOLUS_RELAY_PYTHONS=<3.8>:<3.10> … livebench/tests packages/companion/tests libs`                                                                 | `2131 passed, 1 skipped, 8 warnings in 152.43s`                              | 154 s |
| C   | `integrations --ignore=integrations/mcp/code reasoning infrastructure/ci/tests packages/contracts`                                                 | `1634 passed, 1 skipped, 1 xfailed in 39.24s`                                | 41 s  |
| A1  | `-n 8 tests/acceptance tests/bom tests/contracts tests/corpus tests/sourcing tests/toolkb tests/test_[a-b]*.py` (API slices run in `packages/api`) | `1839 passed, 1 skipped, 11 warnings in 248.28s`                             | 251 s |
| A2  | `-n 8 tests/test_[c-d]*.py` without `test_cad_store.py`                                                                                            | `2746 passed in 170.24s`                                                     | 174 s |
| A3  | `-n 8 tests/test_[e-g]*.py`                                                                                                                        | `1820 passed in 307.78s`                                                     | 311 s |
| A4  | `-n 8 tests/test_h*.py`                                                                                                                            | `877 passed, 6 skipped in 240.52s`                                           | 244 s |
| A5  | `-n 8 tests/test_[i-l]*.py` without `test_live_access.py`                                                                                          | `1153 passed, 5 skipped in 315.23s`                                          | 318 s |
| A6  | `-n 8 tests/test_[m-o]*.py`                                                                                                                        | `2161 passed in 347.72s`                                                     | 351 s |
| A7  | `-n 8 tests/test_[p-r]*.py`                                                                                                                        | `1427 passed in 323.92s`                                                     | 327 s |
| A8  | `-n 8 tests/test_s[a-n]*.py`                                                                                                                       | `430 passed, 1 warning in 127.80s`                                           | 131 s |
| A9  | `-n 8 tests/test_s[o-z]*.py`                                                                                                                       | `1403 passed, 1 skipped in 416.02s`                                          | 419 s |
| A10 | `-n 8 tests/test_[t-z]*.py` (before the fix)                                                                                                       | `1 failed, 1530 passed in 331.08s` (the ratchet, above)                      | 335 s |
| A10 | the same, at `8280c3e0`                                                                                                                            | `1531 passed in 265.43s`                                                     | 269 s |
| A4′ | `-n 6 tests/test_token_estimator_ratchet.py tests/test_hardware_host_reads.py`, at `8280c3e0` (the changed file's own tests)                       | `188 passed in 128.43s`                                                      | 131 s |
| A13 | serial `tests/test_cad_store.py tests/test_live_access.py`                                                                                         | `68 passed in 30.08s`                                                        | 33 s  |
| L1  | `ruff check .`                                                                                                                                     | `All checks passed!`                                                         | <1 s  |
| L2  | `mypy packages/api/src packages/companion/src livebench/src`                                                                                       | `Success: no issues found in 733 source files`                               | 4 s   |
| H   | `cd packages/api && alembic heads`                                                                                                                 | `a32600000003 (head)`: exactly one                                           | 1 s   |
| O   | the app's OpenAPI document compared with the committed `openapi.json` (semantic equality)                                                          | no drift (P6 added no route and no request model)                            | 3 s   |
| D1  | `cd apps/desktop && pnpm exec vitest run`                                                                                                          | `Test Files 637 passed (637)`, `Tests 7059 passed (7059)`, `Duration 42.45s` | 43 s  |
| D2  | `NODE_OPTIONS=--max-old-space-size=1536 pnpm typecheck`                                                                                            | no diagnostics, exit 0                                                       | 14 s  |
| D3  | `pnpm lint`                                                                                                                                        | exit 0: `270 problems (0 errors, 270 warnings)`                              | 8 s   |
| D4  | `pnpm --filter @solus/shared-types exec vitest run`                                                                                                | `Tests 322 passed (322)`                                                     | 1 s   |
| P   | `integrations/mcp/code/tests/test_code_provenance.py` at `8280c3e0`                                                                                | `8 passed`                                                                   | <1 s  |

**API at `8280c3e0`:** 15,455 passed (A1–A10 after the fix, and A13), 13 skipped, 0 failed.
**Whole repo, Python:** API 15,455 + F 2,097 + B 2,131 + C 1,634 = 21,317 tests passed.
**Desktop:** 637 test files, 7,059 tests, all passed (the `companion.test.ts` case that failed under
parallel load on 2026-11-21 passes when nothing else runs). Shared-types: 322 tests, all passed.

## Not run here

- `gitleaks` over `origin/main..HEAD`: not installed on this machine. The H10 gate's own secret scan
  ran at each turn end.
- The live steps of the P6 plan: they are no part of these suites. What ran afterwards, and what
  did not, is in "Live run, 2026-11-21".

## Notes

- The fix round's lanes ran their own suites in their worktrees and the orchestrator re-ran each
  lane's files before merging it; those runs are in the completion report (P6 §2), not here.
- The stop gate (H10) failed once during the day with 5,239 errors in 89 s: the database was in
  crash recovery, not a code failure.

## Live run, 2026-11-21

The user approved the run on 2026-11-21 with "3 ok". Item 3 of the orchestrator's four was
'"go P6 live" when you want the localhost run'; the whole message is in the completion report
(P6 §3). Everything ran on this one computer: aarch64, Ubuntu 24.04.5, OpenSSH_9.6p1
Ubuntu-3ubuntu13.20, ROS 2 Jazzy, Python 3.12.3. No other host was contacted. Host discovery ran
four times: once called directly (`livebench.remote.find_hosts`), then once in each of the three
logged runs of the temporary Stage 4 test (`api_live_1.log` to `api_live_3.log`). Each run reads
this computer's listening sockets and ARP table, looks for an ssh config (in the person's own
home the first time, in the scratch client home after that) and runs one mDNS browse. The
orchestrator's record and the raw captures (local, not committed):
`/tmp/claude-1000/-home-beeboss-Solus/3c0d4d93-87aa-46c7-acd5-36655807c6f4/scratchpad/p6live/`.

### Stage 1: the real ssh client against this computer's own sshd (port 22), no login

The person's key is not in `~/.ssh/authorized_keys`, so every login was refused, as planned. Every
run used the product's own argv (`livebench.deploy.ssh.pinned_argv`) and environment.

| Run                                                                              | What was seen                                                                                                                                            | Class              |
| -------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------ |
| Key scan                                                                         | Three keys offered. The runner picked ed25519, and its fingerprint equals that of `/etc/ssh/ssh_host_ed25519_key.pub`.                                   | none               |
| A refused key, the host given as `localhost`, `127.0.0.1`, `LOCALHOST` and `::1` | `<user>@<host>: Permission denied (publickey,password).` each time. ssh names the host as it was given, lowercased (`LOCALHOST` is printed `localhost`). | `auth_refused`     |
| A deliberately wrong pinned key (ed25519, and RSA)                               | The full "REMOTE HOST IDENTIFICATION HAS CHANGED" banner.                                                                                                | `host_key_changed` |
| A pinned key type the server does not have (ecdsa nistp384)                      | Exit 255 and no text at all. OpenSSH prints `Unable to negotiate with ...` at INFO level only, and the runner uses `LogLevel=ERROR`.                     | `ssh_failed`       |
| Seven throwaway keys in a private agent                                          | `Received disconnect from 127.0.0.1 port 22:2: Too many authentication failures`                                                                         | `too_many_keys`    |
| A closed port (checked: no listener)                                             | `ssh: connect to host localhost port N: Connection refused`                                                                                              | `unreachable`      |
| `ssh-keyscan` on the closed port                                                 | Prints nothing and exits 1. The runner reports `no_host_key`.                                                                                            | none               |

The facade words `ssh_failed` and `no_host_key` as "Solus could not reach the robot computer over
SSH."

### Stage 2: the real ssh client against a local fake listener (text before the key exchange)

| What the listener did                                                                                                                                                                                                | What ssh printed                                                                                                                                                                                                                                                            | Class         |
| -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------- |
| Sent a disconnect message before the key exchange                                                                                                                                                                    | The message verbatim, with its LF and CR intact: `Received disconnect from 127.0.0.1 port N:2: go away`, then on its own line `<user>@127.0.0.1: Permission denied (publickey).` The phase review's high finding rests on this, and it is real. The classifier's cut holds. | `ssh_failed`  |
| Put other control or non-ASCII bytes in that message                                                                                                                                                                 | Each as octal text (`\013`, `\033`, `\302\205`). The message is capped at 400 bytes.                                                                                                                                                                                        | `ssh_failed`  |
| Sent a bad version line                                                                                                                                                                                              | `Bad remote protocol version identification: '...'`, with no `kex_exchange_identification:` prefix.                                                                                                                                                                         | `ssh_failed`  |
| Offered only `ssh-dss`; sent key-exchange or host-key lists carrying a forged line; closed after the version exchange; sent text lines before the version line, then closed; sent a version line followed by garbage | Exit 255 and no text. At INFO level the `ssh-dss` offer gives `Unable to negotiate with 127.0.0.1 port N: no matching host key type found. Their offer: ssh-dss`.                                                                                                           | `ssh_failed`  |
| Accepted, then closed                                                                                                                                                                                                | `kex_exchange_identification: read: Connection reset by peer`                                                                                                                                                                                                               | `unreachable` |
| Stayed silent                                                                                                                                                                                                        | `Connection timed out during banner exchange` after 10 s                                                                                                                                                                                                                    | `unreachable` |

### Stage 3: the product's facade (`livebench.remote`) against a private throwaway sshd

A private `sshd`, started and stopped by the orchestrator as its own process, listened on
127.0.0.1 at a free port with throwaway host keys and one throwaway login key, `UsePAM no`, and
`SetEnv HOME=<scratch robot home>`. The session starts in the real home directory with `$HOME`
elsewhere, so a path relative to the session directory and a path from home differ. A private
`ssh-agent` held the login key. The pin file was a scratch one (the facade's `home=` argument).
Nothing was written in the person's real home: no `~/.solus/ssh`, no `~/.solus/agent`, and
`~/.ssh/authorized_keys` unchanged.

- **Pin and probe.** `scan_key`; `pin` (directory 0700, file 0600); `probe`: refused with no key
  in reach ("The robot computer refused the login; check that your SSH key is loaded in your SSH
  agent."), fine with the key, and refused before any ssh call with a wrong recorded fingerprint.
- **Survey**, all items, 18 s: the OS, the CPU, ROS jazzy, 269 service rows (user and system,
  with state), the Arduino under `/dev/serial/by-id` (not opened), six `/dev/i2c-*` (not scanned),
  no CAN, no cameras, the GPU, ROS domain 0, no nodes, and two topics, `/parameter_events` and
  `/rosout` (with no node running, these come from the survey's own `ros2` command; a survey
  leaves both out since `dde5f162`). Residue:
  nothing new in `/dev/shm`, nothing of the survey's left in `/tmp`, no `.ros` in the robot home,
  and the real `~/.ros/log` count unchanged (3109 before and after). The before-and-after listing
  of `/tmp` did print two new entries, `solus-artifacts-g4np712s` and `solus-artifacts-oc1qkktl`.
  Those are scratch directories of the API's local artifact store
  (`solus_api.storage.artifact_store`), which a survey never makes: another process made them
  during the 18 s, and both were gone eight seconds later.
- **Agent.** Before the install the handshake answered "The Solus helper is not installed on the
  robot computer yet." `install_agent` took 0.4 s (Python 3.12.3, clock offset 0.05 ms) and left
  `.solus` 0700, `agent/` 0700 and the `.pyz` 0600. Then the handshake and the clock. The relay
  started from `~/.solus/agent/<sha256>.pyz` while the session directory was another folder.
- **Files.** `stat_dir` (the workspace: `holds_home` false; the robot home: true); `read_file`
  with its sha256; `write_file` (a new sha, the backup `params.yaml.solus-backup-<UTC>`); a write
  after the file changed, refused; a read outside the root, refused; the agent's own folder,
  refused.
- **Code and devices.** `find_code`: the test repo (branch, commit). `list_devices`: the
  Arduino's CH340 bridge, enumerated, never opened.
- **Restart.** A transient user unit made for the run (`/bin/sleep infinity`): exit 0, active,
  the journal lines. An absent unit: exit 5, inactive.
- **A noisy startup file.** With a startup file that prints to stdout and stderr and runs
  `cd /tmp` before anything else, the probe, the survey, the agent install, the handshake and
  the file reads all worked. `unit_state` read "unknown" and put the real state in the log lines:
  fixed in `205013be` and checked again live.
- **A logged-in command's own exit.** Exit 3 with its own stderr is not an ssh outcome. A
  logged-in command that exits 255 and prints a verdict line is classified as that verdict: the
  limit `classify()` states (after a login the server has proved the pinned key).
- **The refused-key card's `ssh-copy-id` command**, built by the product, with the pin-file path
  and the key path pointed at scratch copies. The real `ssh-copy-id` accepted it and installed a
  second throwaway key on the robot side; a login with only that key then worked, and the pin
  file's hash was unchanged (ssh only read it). Aimed at a server that does not hold the pinned
  key (this computer's own sshd), it stopped at "Host key verification failed": no prompt,
  nothing changed. `ssh -G` shows that ssh itself expands
  `UserKnownHostsFile=~/.solus/ssh/known_hosts`. ssh's banner there suggests
  `ssh-keygen -f '<pin file>' -R '<brain id>'`. Following it only removes the pin, and Solus then
  asks for a new "Trust and pin" card; it cannot make ssh trust the other server.

### Stage 4: the nine host tools through the API's tool layer, the real facade, the same sshd

A temporary, uncommitted test registered the real host tools with the real `livebench.remote` on
a throwaway test database. It parked and approved cards through the confirmation gate's own
functions. The orchestrator approved them: every write landed in scratch folders. This is not the
app walk ("Not run").

1. `find_hosts` found this computer from its listening socket, port 22.
2. `connect_host` at the private sshd's port parked the contact card, "Approve: contact
   `localhost` to read its host key" (source: another port).
3. Then "Trust and pin" (the fingerprint, a new robot, what happens afterwards). Approved with no
   key in reach: `{connected: false, problem: auth_refused}`.
4. The same call again was refused as a clone. Fixed in `a56da314` and checked again live: it now
   parks the "Your key was refused" card.
5. With `host_id`: the "Your key was refused" card with the pinned command. "Try again" with the
   key: `connected: true`.
6. `survey_host`: the summary, the brain's facts, two `ros_topic` entities (`/parameter_events`
   and `/rosout`; a survey leaves both out since `dde5f162`).
7. "Approve: install the Solus agent" (the grouped sha, 40196 bytes).
8. `find_host_code` was refused until a folder is approved. The robot's home folder was refused
   ("That is the computer's root or a home folder"). Then "Approve: let SOL read a folder".
9. `find_host_code`: the repo, and a repo of a running process (git facts only, its remote
   without credentials). `read_host_file`.
10. "Approve: write this file" (the changed line, the backup name): written, the backup beside
    it. A second write after the file changed was refused ("read it again"). A read outside the
    approved folder was refused.
11. "Approve: restart a service" for the demo unit ("This can move hardware", the roll back row):
    exit 0, active, log lines.
12. `ssh.service`, a system unit: the "Restart this one yourself" card with
    `sudo systemctl restart ssh.service`, which was not run.

### What changed in the repo, before and because of the run

The first three commits were approved in chat before the run. The next three fix what the run
found. The next two close a review of those fixes and the docs fact-check. `8d168fe2` is the
docs of the run. The last two act on open note 2 of the live run (ROS's own two topics in a
survey), which the person answered with "drop this:", read as: leave them out.

| Commit     | What                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| ---------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `ca4c8b77` | `docs/contracts/local-state.md`: four wording changes approved in chat ("1 yes"): the launch path from home, the survey's temporary directory, the refused-key command reads the pin file read-only, a release clears the brain's pin record and keeps the line.                                                                                                                                                                                 |
| `fecaf77c` | `DECISIONS.md`, ADR-034, "Clarified 2026-11-21": the one approved sentence about the survey's temporary ROS log directory and `/dev/shm` ("2 ok").                                                                                                                                                                                                                                                                                               |
| `1d4dcd42` | The relay agent is started as `~/.solus/agent/<sha256>.pyz`. It re-applies `aa2bbc07`, which `1edf90ea` had reverted until the contract was approved.                                                                                                                                                                                                                                                                                            |
| `205013be` | Live finding: the unit-state script prints its own marker line `@@SOLUS state@@`, and `parse_state` reads only what follows the last one. GPU node rows keep `card*` and `renderD*` only.                                                                                                                                                                                                                                                        |
| `a56da314` | Live finding: `hardware.connect_host` sent again with a `new` target that carries the holding robot's name, at the computer's saved address and port, is the same computer and goes on to the refused-key card. Every other `new` target, that name at another address or port included, is still refused as a clone, and the refusal ends "For that same computer, call again with its host_id and no target."                                  |
| `f7029728` | `livebench/tests/fixtures/openssh/transcripts.json`: 18 of 33 outcomes are RECORDED from the real client, and each of the 15 AUTHORED ones says why it was not recorded (five of them only since `d9789ec2`). `classify()`'s docstring gains the recorded facts. No behaviour change.                                                                                                                                                            |
| `be78ee0c` | Review of the live fixes (a security and a correctness lens over `1bf141f8..f7029728`, a skeptic per finding): no regression, three low points closed. The unit-state script prints the state line itself, `unknown` when `systemctl is-active` prints nothing, so a unit's first journal line cannot stand there. Tests pin the port half of the connect retry rule (it fails on a mutant without it) and send a real megabyte of startup text. |
| `d9789ec2` | Docs fact-check: the five AUTHORED transcripts that only described their text now say why they were not recorded. Provenance strings only.                                                                                                                                                                                                                                                                                                       |
| `dde5f162` | User decision ("drop this"): a survey leaves out ROS's own two topics, `/rosout` and `/parameter_events`, as a topic and on every node. The parser drops the two names; the script is unchanged.                                                                                                                                                                                                                                                 |
| `bc47a596` | Review of `dde5f162` (a correctness lens, a skeptic per finding): one low point stood. Node info names only the nodes that have a row, so a node whose only rows were the two topics dropped out when node info was asked for alone. `hardware.survey_host` now adds `ros_nodes` whenever `ros_node_info` is chosen.                                                                                                                             |

The slices above ran before these commits. Runs at `bc47a596`, one process at a time, 13:21 to
13:29 EST:

| Run                                                                                        | Result                  |
| ------------------------------------------------------------------------------------------ | ----------------------- |
| livebench, companion and libs, whole (the relay also under Python 3.8 and 3.10)            | 2,150 passed, 1 skipped |
| API host-tool, SSH-host, card and redactor suites and the token-estimator ratchet (`-n 4`) | 1,033 passed            |
| mypy over `packages/api/src`, `packages/companion/src`, `livebench/src`                    | clean, 733 files        |
| `ruff check .`                                                                             | clean                   |

`ruff format --check` on the touched Python files and prettier on the touched docs ran as each
was edited, and are clean.

Not re-run at `bc47a596`: the rest of the API suite, the code fork, the integrations, reasoning,
CI-config and contracts suites, and the desktop and shared-types suites. None of their code changed
after `8280c3e0`: the eleven commits touch `livebench/src/livebench/deploy/`,
`livebench/src/livebench/remote/host.py`, two API tool modules (`hardware_host_connect.py`,
`hardware_hosts.py`), their tests and fixtures, and docs.

### Not run

- The card-by-card walk in the desktop app with the person approving (live steps 2 to 16 of the
  P6 plan). It needs the person's hands. It stays for P10's acceptance, or earlier on request.
- A login to this computer's own sshd on port 22: it needs the person's `ssh-copy-id` with their
  password. The logged-in paths ran against the private sshd instead, which has no PAM; the
  scripts set `XDG_RUNTIME_DIR` themselves, so `systemctl --user` worked.
- Any other host, a real robot, a password prompt, a ROS graph with nodes running, an
  interrogation of the Arduino through the relay, a system-unit restart.
- A real model: the live run made no model call.

### Clean-up

The private sshd, the private agent and the demo unit were stopped. The temporary test, its test
database and the throwaway private keys were deleted. The raw captures stay in the session
scratchpad. The open notes for the person are in the completion report (P6 §5).

## After the merge of main (SOLUSDEV-328, SOLUSDEV-329), 2026-11-21

The person pulled `origin/main` (`d61dff41`) into the branch after P6 closed. Main brought two
commits over the merge base `024d0ee4`, 182 files: SOLUSDEV-328 (the SOL sidebar starts at 22% of
the window; a chat switcher) and SOLUSDEV-329 (each Python MCP fork's environment is built into the
per-user app-data folder, `<data>/mcp-envs/<fork>/`, and `bin/launch` takes its interpreter only
from `SOLUS_MCP_PYTHON`).

### The merge (`73bf2c24`)

Twelve files changed on both sides. Eight conflicted, all docs or governance, none code. Each was
resolved by keeping both sides' text; the resolutions were approved in chat with the plan.

| File                                               | Resolution                                                                                                                                                                                                                                                                       |
| -------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `DECISIONS.md`                                     | ADR-031: all four amendments by date (2026-11-18 and -19 of SOLUSDEV-326, 2026-11-19 of SOLUSDEV-329, 2026-11-20 of SOLUSDEV-326). ADR-034: this branch's 2026-11-15 amendment with its two clarifications, then main's 2026-11-19 amendment. Insertions only against each side. |
| `docs/contracts/local-state.md`                    | One "Last updated" line naming both changes; main's `config.json` row and this branch's `ssh/known_hosts` row; this branch's consumer bullet, then main's `mcp_runtime` section.                                                                                                 |
| `docs/api/API.md`                                  | This branch's events table with main's `/api/v1/events` row.                                                                                                                                                                                                                     |
| `integrations/mcp/code/README.md`                  | Main's `bin/launch` and `requirements.lock.txt` rows; this branch's `allowlist.yaml` and `solus/` rows. No row was changed by both sides.                                                                                                                                        |
| `integrations/mcp/{code,local}/PROVENANCE.md`      | Every re-review row, by date.                                                                                                                                                                                                                                                    |
| `integrations/mcp/{code,local}/SECURITY_REVIEW.md` | Every appended section, by date. Insertions only against each side.                                                                                                                                                                                                              |

Four files merged by themselves: `HomeScreen.test.tsx`, `docs/wireflows/home.md`,
`docs/wireflows/sol-sidebar.md`, `packages/companion/tests/test_companion_supervisor.py`. An
independent review compared all twelve against both parents: no line of either side is lost,
changed or doubled, and no statement clashes.

### Suites on the merged tree (`73bf2c24`, one process at a time, 14:08 to 15:09 EST)

| Suite                                                                          | Result                              |
| ------------------------------------------------------------------------------ | ----------------------------------- |
| API, whole, in eleven slices (`-n 6`)                                          | 15,502 passed, 13 skipped, 0 failed |
| Code fork                                                                      | 2,108 passed, 17 skipped            |
| Code fork, real sandbox, `SOLUS_REQUIRE_SANDBOX=1`                             | 39 passed, 7 skipped                |
| livebench, companion, libs (the relay also under Python 3.8 and 3.10)          | 2,397 passed, 1 skipped             |
| Integrations (other forks, `integrations/mcp/tests`), reasoning, CI, contracts | 1,684 passed, 2 skipped, 1 xfailed  |
| Desktop vitest                                                                 | 653 files, 7,302 tests passed       |
| Shared types                                                                   | 322 passed                          |
| `ruff check .`; mypy (748 files); `pnpm typecheck`; `pnpm lint`                | clean (lint: 0 errors)              |
| Alembic heads; the app's OpenAPI document against the committed file           | one head (`a32600000003`); equal    |

Nothing failed. The counts rose with main's own tests (the companion's `runtime` suite, the forks'
launcher tests, the desktop's Python-tools and sidebar tests).

### What the merge affected: the auto-run sandbox

SOLUSDEV-329 moved the code server's interpreter from the fork tree to a `venv --copies` copy in
app-data. The sandbox of Build auto-run had been proved with an interpreter whose base was a system
Python. Three review rounds (a security lens on the merged tree; a security and a correctness lens
on the fix; a final security lens on the committed fix; a skeptic for every finding) found and
closed the following:

| Commit                 | What                                                                                                                                                                                                                                                                                                                                                                             |
| ---------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `408fa88d`             | A linked folder that equals, holds or lies inside what the sandbox helper runs from is not confinable (its script's directory; for an interpreter outside the system roots also the copy, its `pyvenv.cfg` and the base prefix). The confined and the approved-run helper start with `-I -S`. The shipped-interpreter proof takes its interpreter from `SOLUS_TEST_CODE_PYTHON`. |
| `5c888073`             | `sandbox.helper_argv` builds every start of the helper (Git operations were a third, still without `-S`). For an interpreter outside the system roots, a copy without its `pyvenv.cfg` confines no folder, and the `lib` folder of an ancestor of the base is not confinable. Wording corrected in the plan.                                                                     |
| `c870122a`, `202c0442` | The code fork's PROVENANCE row and SECURITY_REVIEW section with its addendum (drafts; no sign-off recorded).                                                                                                                                                                                                                                                                     |

Each rule only adds refusals: the command keeps its card, nothing runs unconfined.

Run for real on this machine, with two environments the companion's own CLI built in a scratch
folder (`runtime provision --fork code`; hash-pinned wheels from PyPI; nothing written in the
person's app-data), one from `/usr/bin/python3.12`, one from a conda Python under the home folder:

- through main's `bin/launch` with `SOLUS_MCP_PYTHON`: the plan for `ls` answers
  `confinable: true`, a confined `ls` runs in the namespace, an approved `ls` runs; with the
  conda-based environment and a linked folder that holds it, the confined plan and call are
  refused;
- `SOLUS_TEST_CODE_PYTHON=<env>/bin/python pytest -m real_sandbox ... -k shipped`: system base 1
  passed, 1 skipped (the second test needs a base outside the system roots); conda base 2 passed;
- main's `test_code_packaged_arduino.py` and `test_code_launch_entrypoint.py` with that
  interpreter: 24 passed.

After `5c888073`: the code fork suite 2,117 passed, 19 skipped; the real-sandbox run 38 passed, 9
skipped (the two shipped-interpreter tests skip without `SOLUS_TEST_CODE_PYTHON`); both forks'
provenance tests pass. The other suites were not re-run after the fork-only commits: no code
outside `integrations/mcp/code` changed after the run above.

### Not run, and what stays open

- The forks do not start on this machine until `make mcp-forks` builds their environments in
  app-data: main's launcher ignores the old in-tree `.venv`. That is the person's step.
- CI builds no app-data environment, so the two shipped-interpreter tests skip there; the hermetic
  tests carry the rules.
- For the humans who own SOLUSDEV-329: an approved run may write anywhere in the linked folder, so
  a linked folder that holds the fork's environment lets it change what the server itself starts
  from. The sandbox now refuses to auto-run there, but approved runs are not refused. A check in
  the companion or in the fork's `workspace.py` would close it (the code fork's SECURITY_REVIEW,
  second 2026-11-21 section, residual 1).
