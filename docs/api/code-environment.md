# Code environment — the "VSCode item", properly named (SOLUSDEV-250 / INTEGRATIONS I3)

Repository operations added by SOLUSDEV-261 are specified in
[`code-git-development.md`](code-git-development.md); they use this same Code server
and central confirmation path.

Route plan + wire shapes. Tier-1 (ADR-032). Companion docs: `docs/api/local-folder.md` (the
`local` source and server this extends), `docs/api/solus.md` (the `.solus` sections — `code` is
"Code environment", `errors` is "Error logging"), `docs/contracts/action-gate.md` (every command
is confirmation-gated), DECISIONS.md ADR-031 as amended 2026-09-07 (a Solus-authored server may
run installs/scripts/tests in the USER's environment: argv-only, gated, confined, bounded).

## 1. What it is

The project's Code environment is the linked folder on THIS machine plus the interpreter and
virtual environment that run it. Solus:

- **knows the dependencies** — the `local` server's scan now also parses dependency
  declarations (`requirements*.txt`, `pyproject.toml` `[project]` dependencies and optional
  dependencies, `environment.yml` conda + pip deps) into `python_requirement` graph nodes under
  the local clone, one per (source file, package);
- **detects conflicts** — `PinConflictChecker` (pure, `checkers/environment.py`) flags the same
  package pinned differently across files (Isaac pins `torch==2.1.0`, the policy wants
  `torch>=2.3`) and proposes a split;
- **proposes an environment spec** — `code.resolve_environment` (in-process SOL tool, read-only):
  one environment per conflicting source file, otherwise one `default`, each with its
  requirement list; the same proposal feeds the desktop row;
- **acts through the approval card** — the Solus-authored `code` server exposes
  `probe_environment` and `plan` (reads) and `create_environment`, `install`, `run`, `test`
  (all `requires_confirmation: true`); the card shows the EXACT argv the server will execute,
  read back from the server's own `plan` before parking;
- **files failures** — a confirmed `run`/`test` that exits non-zero is filed as one entry in the
  project's `.solus` Error logging section (author `sol`), which is what S5 promised.

Nothing here executes on the cloud. No shell strings anywhere: the server assembles argument
lists from validated arguments.

## 2. Routes

| Method | Path                                                          | Purpose                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  | Success |
| ------ | ------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------- |
| GET    | `/api/v1/projects/{project_id}/code-environment?machine_id=…` | This machine's Code environment: `{source, bridge: {connected, code_server}, probe, requirements: {count, files: [..]}, conflicts: [Warning…], proposal}`. `probe` is a LIVE `code.probe_environment` over the caller's own bridge session (null when offline / the server is not ready; one probe per (user, project, machine) is reused for 10 s and never two in flight); `requirements`/`conflicts`/`proposal` come from the graph (`python_requirement` nodes of the machine's local source) and are pure. MEMBER+. | `200`   |

The route emits `code_environment.viewed` ({linked, probed, conflicts}). Installs, runs and tests happen only through SOL turns and the existing
`POST /sol/confirmations/{id}` gate. The one other route is §2.1.

### 2.1 Check versions (SOLUSDEV-326 T34b; user decision 3B, 2026-11-19)

| Method | Path                                                                         | Purpose                                                                                                                      | Success |
| ------ | ---------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- | ------- |
| POST   | `/api/v1/projects/{project_id}/code-environment/check-versions?machine_id=…` | The person's own "Check versions" button. No body. Answers the same `data` as the GET, with the checked versions in `probe`. | `200`   |

- **Who.** The same as the GET: authentication, project membership through the central
  middleware (a non-member gets `404`), MEMBER+, and the machine's `local` source must be
  the caller's own. It is a write, so the global write rate limit applies.
- **One at a time, never queued.** One check per (user, project, machine) is in flight
  at a time, on the API process that holds the machine's bridge session. A second POST
  for the same key while one runs is refused with `409 check_in_progress`; it does not
  wait. The check takes the GET probe's lock, so it never runs beside a view's probe (it
  waits for one already running, at most 25 s). While a check runs, the GET for that key
  does not wait and starts no probe: `probe` is the last answer the API holds for the
  key, or `null`.
- **No database connection while the machine works.** The request's transaction is
  committed after the `404`/`409` checks and before the probe is sent, so a slow or
  silent machine holds no pooled connection. After the answer the source is read again
  under a row lock; a folder unlinked during the check answers `404 not_found` and
  nothing is stored.
- **What runs.** One `code.probe_environment` with `{check_versions: true}` over the
  caller's own bridge session, bounded to 120 s (nine programs at 10 s each, §4). This
  route is the only sender of that input. It is never a SOL tool: no tool descriptor
  names it, and SOL's own probe refuses the input (§4).
- **What is stored.** Each `python`, `interpreters` and `uv` entry of the answer that
  validates strictly (the fields of §4, no others) with `version_source: "checked"`, a
  version, a `size` and an `mtime_ns` is kept as `{path, size, mtime_ns, version}` on the
  machine's `local` source, under a private config key that the source view never
  serialises. The record is replaced on every check: the new answers, plus the earlier
  ones whose path, size and mtime the fresh probe still reports. At most 16 are kept.
  A re-link of the folder (`POST /local-folder`) rewrites the source's config, so the
  record is lost and the person checks again.
- **What the GET shows.** `probe` entries keep the fork's file-derived `version` and
  `version_source` as they are. An entry with `version: null` whose `path`, `size` and
  `mtime_ns` all equal a stored record's answers `version` from the record and
  `version_source: "checked"`. A program whose file changed matches nothing and stays
  "version not checked". The merge never starts a program.
- **Event.** `code.environment.versions_checked` `{count}`: how many checked versions
  the answer carried. Consent-gated like every data event. No path, no version.
- **Errors.** `404 not_found` (non-member, or no linked folder of the caller's on this
  machine, also when it was unlinked during the check), `409 bridge_offline` (the
  machine is not connected, or its `code` server does not offer the probe),
  `409 check_in_progress` (a check for the same key is already running),
  `502 probe_failed` (no answer in time, a refusal, or an
  answer that is not the §4 shape). Nothing is stored on any of them.

## 3. Scan extension (the `local` server, `docs/api/local-folder.md` §4)

`scan_folder` gains `dependencies` (≤ **500** entries, `truncated_dependencies: bool`):

```json
{
  "parts": ["isaac", "requirements.txt"],
  "ecosystem": "python",
  "name": "torch",
  "specifier": "==2.1.0",
  "extras": [],
  "line": 3
}
```

- Sources parsed, bounded to 256 KiB each: `requirements*.txt` (PEP 508 lines; `-r`/`-e`/
  options and comments skipped, never followed), `pyproject.toml` (`[project].dependencies`,
  `[project.optional-dependencies].*`; `tomllib`, no execution), `environment.yml` (the
  `dependencies:` list — conda `name=ver` → `==ver`, and the nested `- pip:` block; parsed by a
  minimal line reader, no YAML library), `Pipfile` is NOT parsed (TOML sections of packages are
  version-dict shaped; deferred).
- `name` is PEP 503-normalised (lower-case, `[-_.]+` → `-`); `specifier` is the raw PEP 440 set
  (`""` when unpinned) ≤ 128 chars; `extras` ≤ 8 entries.
- Every string stays under the ingress-redaction threshold by construction (segments, short
  specifiers); a specifier over 40 base64-ish chars is truncated.

The connector lands: `python_requirement` (domain `code`, key `req:<source path>:<name>`,
name `<name> <specifier>`, props `{name, specifier, extras, source_file, ecosystem, line}`) and a
`requires` edge from `clone:` to each. The cursor carries `dependencies_truncated`.

## 4. The `code` server's tools (`integrations/mcp/code/allowlist.yaml`)

Workspace-confined; the workspace IS the linked folder. Composed names `code.<tool>`.

| tool                 | gated   | args                                                                                       | answer                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| -------------------- | ------- | ------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `probe_environment`  | no      | `{environment?: "sim"}`                                                                    | `{python: {path, version} \| null, interpreters: [{path, version}] ≤8, venv: {path, python_version, packages: [{name, version}] ≤300, truncated} \| null, conda: {path, envs: [names] ≤32} \| null, uv: {path, version} \| null}` — `venv` is the workspace's `.venv`/`venv`/`env` (first found); packages via `<venv>/bin/python -m pip list --format json`, or `uv pip list --python <venv python>` when the venv has no pip — a `uv venv` ships none (argv, 60 s) |
| `plan`               | no      | `{action: create_environment\|install\|run\|test, args: {...}}`                            | `{argv: [...], cwd: ".", ok: bool, reason: str \| null}` — the EXACT argv the action would run, or the refusal reason. Pure: no execution                                                                                                                                                                                                                                                                                                                            |
| `create_environment` | **yes** | `{path?: ".venv", python?: "3.12"}`                                                        | `{ok, path, argv, exit_code, stdout_tail, stderr_tail, duration_ms}` — `python3[.X] -m venv <path>` (uv when present: `uv venv --python X <path>`); refuses an existing path                                                                                                                                                                                                                                                                                         |
| `install`            | **yes** | `{packages: [≤64 PEP 508 strings], environment?: ".venv"}`                                 | same result shape — `<venv>/bin/python -m pip install -- <pkgs…>` (uv pip when present); refuses `-`-prefixed items, URLs, paths                                                                                                                                                                                                                                                                                                                                     |
| `run`                | **yes** | `{script: "policy/train.py", args?: [≤32], environment?: ".venv", timeout_seconds?: ≤600}` | same — `<venv>/bin/python -- <script> <args…>`; script confined to the workspace                                                                                                                                                                                                                                                                                                                                                                                     |
| `test`               | **yes** | `{target?: "tests", environment?: ".venv", timeout_seconds?: ≤600}`                        | same — `<venv>/bin/python -m pytest -q -- <target>`; target confined                                                                                                                                                                                                                                                                                                                                                                                                 |

Rules: a workspace directory counts as a venv only when it carries a `pyvenv.cfg` AND its
interpreter resolves OUTSIDE the linked folder (every venv links or copies the base
interpreter; a repo can commit an executable at `.venv/bin/python`, and that is workspace
content, never run — not even by the ungated probe). `stdout_tail`/`stderr_tail` ≤ **16 KiB**
each (tail), `exit_code` verbatim, `ok` = exit 0; a refused action answers `{ok:false, exit_code:null, reason}`; every tool returns a
dict, never raises; the child runs with `cwd` = workspace, a scrubbed environment (`PATH`,
`HOME`, `LANG`, `TMPDIR`, `VIRTUAL_ENV`) and `start_new_session`; a timeout kills the process
group. No network at LAUNCH of the server (ADR-031) — `install` reaching PyPI is the USER's pip
under the amendment. The four gated tools declare `timeout_seconds: 630` in the allowlist (the
cloud dispatch bound; above the server's own 600 s cap, so the cloud never reports TIMEOUT
while a child still runs).

**The probe's own captures (SOLUSDEV-326; `code-command-execution.md` §9.1).** The probe is
the exception to `cwd` = workspace: `[exe, "--version"]` and `[conda, "env", "list", "--json"]`
run from an empty private directory under `~/.solus/code-info`, never the linked folder. A
program under the user's home, or one the user can write or owns, is not started by the
automatic probe: `python`, an `interpreters` entry and `uv` then answer from files, or
`version: null` ("version not checked"), as the next paragraph says. A system interpreter
whose `--version` fails is still left out.

**Versions from files, and `check_versions` (SOLUSDEV-326 T34a; user decision 3B,
2026-11-19).** The args are now `{environment?: "sim", check_versions?: true}`, validated
strictly: an extra field or a `check_versions` that is not a real boolean refuses the call.
For a program the user controls, an `interpreters` entry (so `python` too) and `uv` answer one
of three shapes:

| shape                                                        | when                                                                                                                                 |
| ------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------ |
| `{path, version, version_source}`                            | a file states the version; nothing is executed. `version_source` is `cellar`, `pyvenv.cfg`, `conda-meta`, `uv-receipt` or `lib`      |
| `{path, version: null, size, mtime_ns}`                      | no reliable file source: "version not checked". `size` (bytes) and `mtime_ns` are the program file's, links followed                 |
| `{path, version, version_source: "checked", size, mtime_ns}` | only with `check_versions: true`: `[program, "--version"]` ran from the private directory with the isolated environment, 10 s, 1 MiB |

`lib` is a partial version (`"3.12"`, from the one `lib/pythonX.Y` directory beside the
interpreter); the others are full. The sources, their order and their bounds are in
`code-command-execution.md` §9.1. A system program's entry is unchanged: `{path, version}`.

`check_versions: true` is the user's "Check versions" button and nothing else. It runs only
the user-controlled interpreters and `uv` that no file answered, never a program in the
linked folder, and never conda. A check that fails leaves the second shape. SOL never sets it:
SOL's copy of the tool does not advertise the input and refuses a call carrying it
(`code-command-execution.md` §9.1). The API sends it only from the user's own request
(the §2.1 route, and no other), and keeps a checked version for a
`path` while that file's `size` and `mtime_ns` stay the same. `size` and `mtime_ns` can be
missing when the file cannot be stat'd.

**A conda the user controls is read from disk (SOLUSDEV-326 T27).** Nothing is executed. Its
`envs` are the names (last path component, ≤ 39 chars, ≤ 32 names, first seen wins) of, in the
order `conda env list` answers: the conda root as base (the directory two above the resolved
`conda`, e.g. `~/miniconda3` for `~/miniconda3/bin/conda`), the root's `envs/` subdirectories
(sorted; ≤ 4096 entries scanned), then the absolute paths listed in
`~/.conda/environments.txt` (first 64 KiB). Each is kept only when it is a directory holding
`conda-meta/`, and a path met twice is listed once; a path that cannot be checked (no
permission, too long) is dropped alone, never the whole entry. From either source, each
byte of a name that is not UTF-8 is answered as `?`. So `envs: []` now means no environment
was found on disk, and the fields and bounds are those of the executed
`[conda, "env", "list", "--json"]` answer a system conda still gives.

## 5. SOL tools and the approval card

- `code.resolve_environment` (in-process, read-only; params `{}`): `{environments: [{name,
source_files, requirements: [{name, specifier, source_file}]}], conflicts: [Warning…],
split: bool}`. Not gated.
- Bridge tools `code.create_environment`, `code.install`, `code.run`, `code.test`
  (`requires_confirmation: true` from the allowlist): the cloud preview (`bridge/previews.py`)
  calls `code.plan` with the same args and renders the exact command in bounded rows with
  its working directory and plan fingerprint. A failed or oversized plan is refused.
  The gate re-plans at approve time; a one-use snapshot also rejects changes between
  that final preview and invocation.
- After an approved `code.run`/`code.test` with `exit_code != 0`, the API files ONE Error logging
  entry: `"<argv joined> exited <code>\n\n<output tail ≤ 3000 chars: stdout then stderr>"`
  (pytest reports on stdout, a crashing script on stderr; redacted, control characters
  dropped), author `sol`, `created_by` = the
  approving user (S5). Success files nothing.
- The tool turn the NEXT model reads carries the command's outcome, not just the gate's:
  `code.test → approved by you and applied ok; the command exited 1 — output tail: …` (≤ 400
  chars, redacted like every untrusted machine text; `exited 0` on success; `the server refused
to run it: <reason ≤ 200>` on a refusal). Only a result carrying an `exit_code` key is a
  command's. Without it SOL could only say "applied ok" about a failed run.

## 6. Errors

`404 not_found` (non-member, unknown source), `409 bridge_offline` is NOT used by the GET — it
answers `probe: null` with `bridge.connected` false rather than failing; tool refusals are
tool results, never HTTP errors. The check-versions POST has its own errors (§2.1).

## SOLUSDEV-260 named environment observation

The existing ungated `code.probe_environment` accepts optional `environment`, a
workspace-relative virtual environment path under the same confinement and
interpreter validation as `code.install`. Omission preserves first-match
`.venv`/`venv`/`env` detection. An explicit target never falls back to another
environment; absent, invalid, escaping or untrusted target yields no venv facts.
Successful confirmed create/install re-probes that exact path before updating its
CODE record with provenance `sol`. It does not scan arbitrary machine paths or
add another environment executor. Missing/partial observations remain unavailable.

## Incremental command output — SOLUSDEV-261 completion

Existing code.run/code.test keep their exact command approval and final outcome.
During an authorized call, the owned code server reports bounded stdout/stderr
chunks using MCP progress messages. The companion forwards them through the
existing authenticated channel's extension mechanism as `tool_output` frames:
`{call_id, sequence, stream: "stdout"|"stderr", text}`. Text is at most 2,048
characters, sequence strictly increases, and at most 256 chunks/256 KiB are
accepted for one in-flight call. Output never authorizes a tool or resolves its
result; exactly one final tool_result remains required. Unknown/finished call IDs,
wrong sessions and replayed chunks are ignored. Existing ingress redaction applies.
Commands are never automatically replayed after a transport failure.

A project/owner-scoped GET `/api/v1/projects/{project_id}/sol/confirmations/{id}/output`
returns bounded incremental output for a confirmation being executed, with an
integer cursor, truncation marker and completion status. The compact confirmation
card polls while its existing approve request is pending, showing escaped plain
text before process completion. Output is ephemeral, bounded and expires; final
stdout/stderr tails and normal failure filing remain the durable outcome. No
credentials, arbitrary file reader, shell command or new approval bypass is added.

The optional `truncated` boolean (default false) on a progress frame reports sender
suppression explicitly. The receiver also marks its own byte ceiling. Both ends
buffer complete lines before redaction, suppress oversized lines rather than
splitting secrets, and flush bounded final lines on completion. Companion progress
is paced below five frames/second across calls; final and control frames do not
wait behind that progress lock.

## SOLUSDEV-317 — sandbox, generic commands, profiles

`docs/api/code-command-execution.md` adds `code.exec`, `code.process_*` and `code.profile_*`.
It extends the `code.plan` answer with `sandbox`, `profile` and `environment` for every action,
and wraps `create_environment`, `install`, `run` and `test` in the OS sandbox. The output tail
the model reads for `code.run`/`code.test` grows from 400 to 3000 characters.

### SOLUSDEV-317 Phase 4 — the probe no longer executes the venv

Superseding the `probe_environment` row in §4: the probe never starts `<venv>/bin/python`, pip
or `uv pip list` for a workspace venv. Packages come from `site-packages/*.dist-info/METADATA`
(name and version; at most 300 entries, then `truncated`), and the Python version from
`pyvenv.cfg`. A workspace venv can contain attacker-controlled `.pth` files, which would run on
interpreter start outside the sandbox and without approval
(`docs/api/code-command-execution.md` §9.1). The `probe_environment` reason text in
`integrations/mcp/code/allowlist.yaml` still says "pip list". Correcting it is a human allowlist edit.
