# Local State — machine-local files under `~/.solus`

**Last updated:** 2026-11-21. SOLUSDEV-326 P6 adds `ssh/known_hosts` and the robot-side agent (ADR-034 amendment 2026-11-15); the 2026-11-21 wording states the agent's launch path from the home directory, the survey's temporary directory, the refused-key command's read of the pin file, and what a release clears. `config.json` documented (`sol`, `mcp_runtime`) for SOLUSDEV-329 (ADR-034 amendment 2026-11-19).

**Ratified:** in-session at the SOLUSDEV-166 MR (ADR-034). Design: `docs/architecture/solus-folder.md`.
**Shapes:** `packages/shared-types/src/local-state.ts` (TypeScript) ·
`packages/contracts/python/solus_contracts/local_state.py` (Python). `ssh/known_hosts` is a line
format with a Python shape only: `packages/contracts/python/solus_contracts/ssh_known_hosts.py`.
**Fixtures:** `packages/shared-types/fixtures/local-state/` — validated by BOTH suites; the
`_fields.json` manifest is regenerated from the pydantic serialization aliases
(`packages/companion/tests/test_local_state_contract.py`) and checked by the TS field lists.

## What this contract covers

The machine-local, private, never-synced layer of ADR-034: files under `~/.solus/` on the user's
computer. The team-shared repo `.solus/` layer (TOML) is a separate, later contract. The
**project-level `.solus`** (SOLUSDEV-240) is server-stored — see `docs/api/solus.md`; it never
touches this directory.

| Path                                  | Contents                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   | Writer                 | Readers                                                             |
| ------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------- | ------------------------------------------------------------------- |
| `~/.solus/companion_id`               | 32-hex machine identity (pre-dates this)                                                                                                                                                                                                                                                                                                                                                                                                                                                                   | companion              | companion                                                           |
| `~/.solus/projects.json`              | `ProjectRegistry` — project→working-copy                                                                                                                                                                                                                                                                                                                                                                                                                                                                   | desktop MAIN process   | desktop main, companion                                             |
| `~/.solus/config.json`                | machine prefs. File-level `schema_version` 1, 64 KiB cap, 0600, atomic writes; unknown keys preserved by every writer, a newer `schema_version` leaves the file read-only. Keys: `sol` `{screenIntelligence, hotkeys, drive}` (SOLUSDEV-252, `docs/architecture/sol-window.md` §7); `mcp_runtime` `{schema_version: 1, python: {mode: auto\|path\|managed, path?}}` — this machine's base interpreter for MCP fork environments (ADR-034 amendment 2026-11-19, `docs/architecture/mcp-fork-runtime.md` §8) | desktop MAIN process   | desktop main (passes the choice to the companion CLI as `--python`) |
| `~/.solus/projects/<id>/`             | `sol/<conversationId>.json` — SOL chat cache (`{schema_version: 1, items: [{role, content}]}`, 0600, atomic writes, 2 MB byte cap; ADR-034 amendment 2026-09-01). `hardware.json` is specified below; other content **reserved**                                                                                                                                                                                                                                                                           | desktop MAIN process   | desktop main/renderer                                               |
| `~/.solus/preferences.json`           | `EngineeringPreferences` — the user's engineering conventions (`schema_version` 1; `freeText` ≤ 2,400 chars, `codeStyle`/`mechanical`/`electrical`/`documentation`/`unitsStandards` ≤ 800 chars each, `updatedAt`); the one Layer-1 file the USER authors. 0600, atomic writes, 64 KiB byte cap; attached to each SOL turn by the desktop, never stored server-side (ADR-034 amendment 2026-09-06 / SOLUSDEV-244)                                                                                          | desktop MAIN process   | desktop main/renderer                                               |
| `~/.solus/logs/`                      | log files — **reserved** (Ticket E)                                                                                                                                                                                                                                                                                                                                                                                                                                                                        | —                      | —                                                                   |
| `~/.solus/extensions/<id>/<version>/` | extracted extension bundle — `extension.toml`, assets, entry HTML/JS (a machine-local CACHE of an installed version; the registry is the source of truth). 0600 files under 0700 dirs; content-hash verified before first use; **never executed by main** — served read-only to sandboxed frames via `solus-ext://`; deletable at any time (ADR-034 amendment 2026-09-03 / ADR-035)                                                                                                                        | desktop MAIN process   | desktop main (`solus-ext://` handler)                               |
| `~/.solus/extensions/index.json`      | `ExtensionIndex` — installed extension id → `{ version, contentHash, installedAt, source, devPath? }` (`schema_version` 1, 1 MiB cap, atomic writes)                                                                                                                                                                                                                                                                                                                                                       | desktop MAIN process   | desktop main                                                        |
| `~/.solus/ssh/known_hosts`            | Solus's own pinned robot host keys: OpenSSH known_hosts cut down to `<brain id> <key type> <base64>` lines, specified below. 0600 under a 0700 `ssh/`; written only after an approved "Trust and pin" card; never synced (ADR-034 amendment 2026-11-15 / SOLUSDEV-326)                                                                                                                                                                                                                                     | local API (SSH runner) | local API; ssh(1) read-only, in the two ways below                  |

Reserved entries are named by ADR-034 but carry no schema yet; a schema lands here (and in both
packages) before the first byte is written to them.

## `projects.json` — the project registry

```json
{
  "schema_version": 1,
  "projects": {
    "<projectId>": {
      "path": "/absolute/working/copy",
      "repoUrl": "https://gitlab.com/team/rover.git",
      "lastOpenedAt": "2026-08-30T17:05:00Z"
    }
  }
}
```

- `schema_version` (required, integer ≥ 1). Currently `1`.
- `projects` (required): map of project id → link. Keys must match `^[A-Za-z0-9_-]+$` — a project
  id becomes a **path segment** (`~/.solus/projects/<id>/`), so separators, dot-segments and
  escapes are rejected at the contract boundary.
- `path` (required, non-empty): absolute path of the working copy on THIS machine.
- `repoUrl`, `lastOpenedAt` (optional, informational).
- Unknown fields reject on both sides (`extra="forbid"` / strict TS parse).
- Naming: entry fields are camelCase and `schema_version` is snake_case — exactly the shape
  ratified in ADR-034. Python bridges via aliases; dump with `by_alias=True`.

## `extensions/index.json` — the installed-extension index

```json
{
  "schema_version": 1,
  "installed": {
    "bom": {
      "version": "1.2.0",
      "contentHash": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
      "installedAt": "2026-09-03T10:00:00Z",
      "source": "registry"
    },
    "my-widget": {
      "version": "0.0.0-dev",
      "contentHash": "0000000000000000000000000000000000000000000000000000000000000000",
      "installedAt": "2026-09-03T10:05:00Z",
      "source": "dev",
      "devPath": "/Users/ada/src/my-widget"
    }
  }
}
```

- `schema_version` (required, integer ≥ 1). Currently `1`.
- `installed` (required): map of extension id → entry. Keys must satisfy `EXTENSION_ID_RE`
  (`^[a-z][a-z0-9-]{1,63}$`, `packages/shared-types/src/extension-manifest.ts`) AND not be an
  object-internal name (`__proto__`/`constructor`/`prototype`) — the id becomes a **path
  segment** (`~/.solus/extensions/<id>/<version>/`), so anything else is rejected at the contract
  boundary. `version` is likewise a path segment and must be strict semver.
- `version` (required): the installed semver; names the bundle directory.
- `contentHash` (required): lower-case sha256 hex (64 chars) of the bundle bytes as recorded by
  the registry (`extension_versions.content_hash`, `docs/schemas/extensions.md` §4.3). The main
  process re-hashes the cached bundle and refuses to serve it when the two differ. For `dev`
  entries it is informational (the unpacked folder is re-read each launch).
- `installedAt` (required, RFC 3339 UTC).
- `source` (required): `"registry"` — installed from the Store, bundle under
  `~/.solus/extensions/<id>/<version>/` — or `"dev"` — developer mode pointing at an unpacked
  folder; never published (ADR-035 §4).
- `devPath` (optional; **required when `source` is `"dev"`, forbidden otherwise**): absolute path
  of the unpacked folder. Validated like a workspace path (canonicalized; rejected under `~/.solus`,
  the filesystem root or the user's home itself).
- Unknown fields reject on both sides (`extra="forbid"` / strict TS parse).
- Byte cap **1 MiB** (`EXTENSION_INDEX_MAX_BYTES`); a larger file is treated as corrupt.
- Naming follows `projects.json`: entry fields camelCase, `schema_version` snake_case. Python
  bridges via aliases; dump with `by_alias=True`.
- **Corrupt → empty index** (`{ schema_version: 1, installed: {} }`) — the cached bundle
  directories are then unreferenced and the installer re-derives the index from the registry's
  install list on next sync. **Newer `schema_version` → read-only** (ground rule 6): the desktop
  neither installs nor removes bundles until it is upgraded.
- The registry server remains the source of truth for what a project has installed
  (`extension_installs`); this file only says which bundles THIS machine holds. Nothing here is a
  secret, and no token or API base URL is ever written into a bundle directory (Layer-1 rules).

**Contract twins.** The TypeScript shape (`ExtensionIndex`, `parseExtensionIndex`) lands in
`packages/shared-types/src/local-state.ts` with the desktop installer task; the Python twin
(`solus_contracts.local_state.ExtensionIndex`) and the shared fixtures under
`packages/shared-types/fixtures/local-state/` land with task **EXT-05**. Until EXT-05 lands, this
section is the contract; the ADR-034 amendment of 2026-09-03 governs the file's existence and
rules, and any format change amends ADR-034 and ADR-035 together.

## `preferences.json` — the user's engineering preferences (HOME H3)

```json
{
  "schema_version": 1,
  "updatedAt": "2026-09-06T12:00:00Z",
  "freeText": "Prefer 0.1 mm clearance minimum on all boards.",
  "codeStyle": "C++17, no dynamic allocation in ISRs.",
  "mechanical": "Metric fasteners only; 6061-T6 unless stated.",
  "electrical": "JST-GH for signal, XT30 for power.",
  "documentation": "Every board ships with a one-page bring-up note.",
  "unitsStandards": "SI units; ISO 2768-m general tolerances."
}
```

- `schema_version` (required, integer ≥ 1). Currently `1`.
- `freeText` (required, string, ≤ `PREFERENCES_FREE_TEXT_CAP` = 2,400 chars) and the five structured
  fields `codeStyle`, `mechanical`, `electrical`, `documentation`, `unitsStandards` (required,
  strings, ≤ `PREFERENCES_FIELD_CAP` = 800 chars each). Empty strings are the empty document.
- `updatedAt` (optional, RFC 3339 UTC, informational).
- `expertise` (optional, SOLUSDEV-321 P6): the person's own level per domain, an object whose keys
  are `control`, `electronics`, `mechanical` and `software` and whose values are `novice`,
  `working` or `expert`, for example `{"control": "novice"}`. Each stated domain wins over the
  level Solus inferred for the turn's register; absent means nothing is stated. An unknown domain
  rejects the document; a value that is no level is dropped on read, since the API refuses a turn
  that carries one. A stated level alone is something to send (`isEmptyPreferences`).
- Unknown fields reject (strict TS parse). Byte cap **64 KiB** (`PREFERENCES_MAX_BYTES`); a larger
  file is treated as corrupt. **Corrupt → empty document**; **newer `schema_version` → read-only**
  (ground rule 6). Over-cap strings are truncated on read, never rejected — the user's text is
  theirs; the cap bounds what reaches a prompt.
- This is a **document the user writes**, not settings — no toggles, no server-owned values, no
  secrets. It is the Solus equivalent of a `claude.md`: how this person engineers.
- **Transport.** The server never reads `~/.solus`. The desktop renderer loads the document through
  a sender-gated IPC and attaches it to each SOL turn as `MessageCreate.preferences`; the API
  validates it against a strict schema with the same caps and hands it to the prompt only as a
  nonce-fenced `engineering_preferences` data block (`agent/prompt.py`). Nothing is stored
  server-side; the transcript keeps the message, not the preferences.
- **Contract twin.** TypeScript only (`EngineeringPreferences`, `parseEngineeringPreferences`,
  `emptyEngineeringPreferences` in `packages/shared-types/src/engineering-preferences.ts`). No Python twin: no
  Python process reads this file — the companion never consumes it and the API validates the
  request body with its own Pydantic schema (ADR-034 amendment 2026-09-06).
- One file per machine. Two accounts on one machine share it by design.

## `projects/<projectId>/hardware.json` — private hardware sources and hints

**Status:** approved contract for SOLUSDEV-251, ADR-034 amendment 2026-09-07. This section
specifies the new file before its consumers are implemented. It does not change existing
`projects.json`, extension, preference or chat-cache shapes.

```json
{
  "schema_version": 1,
  "accounts": {
    "00000000-0000-4000-8000-000000000001": {
      "sources": {
        "00000000-0000-4000-8000-000000000002": {
          "path": "/workspace/calibration.json",
          "contentSha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        }
      },
      "bindings": {
        "00000000-0000-4000-8000-000000000003": {
          "lastSeenPath": "/dev/example-port"
        }
      }
    }
  }
}
```

| Field                       | Contract                                                                                                                                            |
| --------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| `schema_version`            | Required literal integer `1`; booleans are invalid.                                                                                                 |
| `accounts`                  | Required map, at most 16 entries; keys are authenticated user UUIDs.                                                                                |
| `sources`                   | Required map per account, at most 256 entries; keys are opaque source-reference UUIDs.                                                              |
| `sources[id].path`          | Required absolute POSIX or Windows path, 1–4096 characters; reject control characters. Absolute-path validation is independent of the parsing host. |
| `sources[id].contentSha256` | Required SHA-256 of the selected bytes, exactly 64 lowercase hexadecimal characters.                                                                |
| `bindings`                  | Required map per account, at most 256 entries; keys are configuration-entry UUIDs.                                                                  |
| `bindings[id].lastSeenPath` | Optional port hint, at most 512 characters; reject control characters. An empty binding object is valid.                                            |

All UUID map keys use the canonical hyphenated `8-4-4-4-12` hexadecimal shape, including
non-v4 graph IDs. Reject unknown fields at every object level, non-object maps, prototype keys,
wrong scalar types, nonfinite numbers and files exceeding **256 KiB of UTF-8 JSON bytes**.
Limits are rejection boundaries, never silent truncation. The empty document is
`{"schema_version":1,"accounts":{}}`.

**Contract twins:** `packages/shared-types/src/hardware-local-state.ts` exports
`HARDWARE_LOCAL_STATE_SCHEMA_VERSION`, `HARDWARE_LOCAL_STATE_FILENAME`,
`HARDWARE_LOCAL_STATE_MAX_BYTES`, `HardwareLocalSource`, `HardwareLocalBinding`,
`HardwareLocalAccount`, `HardwareLocalState`, `parseHardwareLocalState` and
`emptyHardwareLocalState`. The Python twin is
`packages/contracts/python/solus_contracts/hardware_local_state.py`, with identical wire aliases
(`contentSha256`, `lastSeenPath`) and bounds. Fixtures live in
`packages/shared-types/fixtures/hardware-local-state/` and are exercised from both languages.

The TypeScript parser returns `{ok:true,state}` or `{ok:false,reason:"invalid"|"newer"}`.
A structurally recognizable future positive integer schema version returns `newer`, even when
it contains unknown future fields. Python strict validation rejects invalid/newer documents;
the local reader distinguishes the version before treating the file as relink-required.
A newer version is read-only. Corruption produces an explicit relink state: do not erase it or
automatically write an empty file. Absence permits a new empty document. Explicit user relinking
can replace corrupt state only through the validated MAIN workflow.

**Ownership and trust:** desktop MAIN alone writes the file through sender-gated, authenticated
project/account picker or import operations. A renderer or remote request cannot authorize an
arbitrary path by naming it. MAIN stores the canonical selected path and digest, validates
symlink/canonical-path changes when reopening, and writes atomically through a same-directory
temporary file and rename. File mode is 0600; all containing Solus directories are 0700. Validate
before write and again before read. The local hardware runner resolves only the authenticated
project/account's opaque reference and verifies its selected bytes and digest before parsing.
A changed digest requires a newly reviewed proposal. The cloud has no local-file reader.

The document is never synced, sent to the API as configuration, placed in shared history or
included in model context. It contains no calibration values, capabilities, graph ownership,
credentials, server-owned settings or durable permission to reconnect an ambiguous endpoint.
Portable configuration records the opaque source reference and verified values; a private path
is not provenance in the shared document. A saved port hint never establishes device identity,
and detachment expires serial-less or duplicate-device selection.

## `ssh/known_hosts` — pinned robot host keys

**Status:** ADR-034 amendment 2026-11-15 (SOLUSDEV-326 P6). The one Layer-1 file that is not
JSON: ssh(1) reads it, so it is OpenSSH known_hosts format, cut down to one line shape.

    0b6f1c2e-3d4a-4b5c-8d9e-0f1a2b3c4d5e ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIB+Ry4Od7kOQPFhw1Fg9A6KJ6LGyfSMQCunE3zfb8PpN

| Part         | Contract                                                                                                                                                                                                                                                                 |
| ------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| line         | `<brain id> <key type> <key>` and LF, matched whole: single spaces, no tab, CR or other text.                                                                                                                                                                            |
| `<brain id>` | The onboard brain's graph UUID, canonical lower-case `8-4-4-4-12`. ssh gets it as `HostKeyAlias`, so no line names a hostname, address or port. A robot computer is identified by its pinned key (device ref `ssh:<fingerprint>`), so a brain id names one key for life. |
| `<key type>` | `ssh-ed25519`, `ecdsa-sha2-nistp256`, `ecdsa-sha2-nistp384`, `ecdsa-sha2-nistp521` or `ssh-rsa`. No DSA, certificate or security-key types.                                                                                                                              |
| `<key>`      | Canonical base64 (at most 4,096 characters plus padding) of the public key blob: length-prefixed strings, the first equal to `<key type>`, then exactly that type's fields (ed25519 one, ECDSA two, RSA two) and no trailing bytes.                                      |

- **Rejected anywhere in the file:** markers (`@cert-authority`, `@revoked`), hashed hosts
  (`|1|…`), wildcards and negations, `[host]:port`, comma lists, hostnames, comments, blank
  lines, a missing final LF, non-ASCII bytes, and a brain id pinned twice.
- **Bounds:** at most **256 KiB** (`KNOWN_HOSTS_MAX_BYTES`) and **256** lines
  (`KNOWN_HOSTS_MAX_ENTRIES`). The empty file is valid; it and an absent file pin nothing.
- **One pin per host:** the key the card showed, ed25519 first, then ECDSA, then RSA. ssh is
  offered that type only (`HostKeyAlgorithms`; `ssh-rsa` means `rsa-sha2-512,rsa-sha2-256`).
- **Modes:** `~/.solus` 0700, `ssh/` 0700, `known_hosts` 0600, all owned by the user. The
  writer creates and tightens the two directories (ground rule 4); it never loosens or
  re-owns anything.
- **Reading fails closed.** A symlink at `ssh/` or `known_hosts`, another owner, a file that
  is not regular, any group or other permission bit, or one line outside the grammar makes
  the whole file unreadable. No host is then trusted: every SSH tool refuses with
  `host_keys_unreadable`, a Problem card that names the file. Solus never repairs,
  truncates, deletes or rewrites an unreadable file, and writes no pin while it is
  unreadable; the user fixes or moves it by hand.
- **Writing.** Only the local API writes, and only the pin an approved "Trust and pin" card
  names (its SHA256 fingerprint is on the card). Lines are added, never replaced: under an
  exclusive `flock` on `ssh/`, a brain id with no line gains one, a brain id that already holds
  exactly that key writes nothing, and a brain id that holds any other key refuses the write. The
  whole file is re-validated, written to `.known_hosts.<random>.tmp` in `ssh/`
  (`O_CREAT|O_EXCL|O_NOFOLLOW`, 0600), fsynced and renamed over `known_hosts`.
- **The brain records the consent.** Each approved pin's key type and SHA256 fingerprint are
  also recorded on its brain in the graph. Before every call the runner compares the file's
  pin with that record; a file pin that differs from it is treated as a changed key. The
  file is what ssh reads; the brain is the record of what the person approved.
- **A release clears the record and keeps the line.** When no robot holds the computer any
  more (its robot was deleted, or the robot's configuration no longer names it), the brain's
  record of the pin is removed and this file is left as it is. A line whose brain holds no
  record trusts nothing: connecting that computer again takes a new "Trust and pin" card,
  which records the pin on the brain again and, since the line already holds that key, writes
  nothing here.
- **A changed key never changes this file.** ssh refuses it (`StrictHostKeyChecking=yes`), and
  Solus stops every call to that brain (`host_key_changed`). The computer answering with the new
  key is a new identity: only its own "Trust and pin" card pins it, under a new brain id, and
  when the address it answers at was last another brain's, that card shows both fingerprints.
  The old line stays.
- **What ssh sees.** Per call, the runner copies the one validated line for the target brain
  into a private temporary file and passes `-F /dev/null`, `UserKnownHostsFile=<that copy>`,
  `GlobalKnownHostsFile=/dev/null`, `HostKeyAlias=<brain id>`, `StrictHostKeyChecking=yes`,
  `UpdateHostKeys=no`, `CheckHostIP=no` and `BatchMode=yes`. An ssh that Solus starts never
  opens `known_hosts` itself.
- **The person's own ssh reads it in one case.** When a robot computer refuses the person's
  key, the card gives them an `ssh-copy-id` command for their own terminal that names this
  file: `UserKnownHostsFile=~/.solus/ssh/known_hosts`, `HostKeyAlias=<brain id>`,
  `StrictHostKeyChecking=yes`, `CheckHostIP=no` and `UpdateHostKeys=no`. Their ssh checks the
  server against the pin before it asks for a password. With those options it only reads the
  file: it adds, changes and removes no line.
- **No secrets.** Public host keys only. ssh authenticates with the user's own agent and
  default identities; Solus never asks for, sees or stores a password, passphrase or private
  key.
- **Never synced**, never sent to the API as configuration, never in model context. One file
  per machine and OS user; Solus accounts on that machine share it (a pin vouches for a
  host's key, not for who may use the host). A pin is per project, because a brain id is:
  the same computer in two projects is pinned twice, each through its own card.
- **Contract twin: Python only.**
  `packages/contracts/python/solus_contracts/ssh_known_hosts.py` exports `SSH_DIRNAME`,
  `KNOWN_HOSTS_FILENAME`, `SSH_DIR_MODE`, `KNOWN_HOSTS_FILE_MODE`, `KNOWN_HOSTS_MAX_BYTES`,
  `KNOWN_HOSTS_MAX_ENTRIES`, `KEY_TYPES`, `HostKeyPin`, `KnownHostsError`, `valid_key`,
  `fingerprint`, `parse_known_hosts` and `format_known_hosts`. There is no TypeScript twin:
  no TypeScript process reads or writes the file (SSH runs only in the local API). There is
  no `_fields.json` entry, since a line grammar has no JSON fields to keep in step. Its test
  is `packages/companion/tests/test_ssh_known_hosts_contract.py`, beside the other Layer-1
  contract tests.
- **Forward rule:** a line written by a later Solus that this build cannot parse makes the
  file unreadable here (fail closed), which also keeps this build from rewriting it (ground
  rule 6).

## On a robot computer: `~/.solus/agent/<sha256>.pyz`

ADR-034 amendment 2026-11-15. On a robot computer reached over SSH, Solus writes only
`~/.solus/agent/<sha256>.pyz`: the standard-library relay agent (Python 3.8 or later), named
by the SHA-256 of its bytes, with `~/.solus` and `agent/` 0700 and the file 0600, owned by
the SSH user. An upload lands under a temporary name inside `agent/` and is renamed once its
digest checks; an older `<sha256>.pyz` in `agent/` is removed then. It runs as that user
over the SSH channel's stdio (`/usr/bin/python3 -I -S -B ~/.solus/agent/<sha256>.pyz
<nonce>`) and checks its own digest against its name before it answers: no root, no
service, no open port, no site packages, nothing written outside `agent/`. The launch names
the file from the home directory (`~/`), never by a path relative to where the session
starts, so a login shell whose startup files change directory cannot make it name another
file.

One thing more is written and removed again (ADR-034, clarified 2026-11-21): a survey's ROS
commands write their log files into a temporary directory that the survey creates and removes
before it ends, and ROS's middleware may hold short-lived shared-memory files under `/dev/shm`
while a command runs. A survey that ends normally leaves nothing on the robot computer.

## On a robot computer: Live Bench's streamer (ADR-034, amended 2026-11-23)

Before the card, a probe script on `/usr/bin/python3 -I -S -` reads the computer's facts
(Python, whether a root-owned copy of the cipher library is present, ROS distros, encoders,
cameras, CAN interfaces, free disk) and leaves nothing behind: it does not import the cipher
library (the streamer's own start runs its self-test); its encoder checks keep their cache in
a temporary directory it creates and removes. SOL's proposal of the card starts it, at most four times a minute per person.

`~/.solus/stream/<sha256>.pyz`: the standard-library streamer (Python 3.8 or later), named by
the SHA-256 of its bytes, with `stream/` 0700 and the file 0600, owned by the SSH user, written
by its installer through `/usr/bin/python3 -I -S -` under a temporary name and renamed once its
digest checks; an older `<sha256>.pyz` in `stream/` is removed then, and nothing in `agent/` is
ever touched. Solus starts it through `/bin/sh -s` with one constant line, `exec
/usr/bin/python3 -I -S -B "$HOME/.solus/stream/<sha256>.pyz" <nonce> <link|pull>`, and writes
nothing more until its hello. It checks its own digest against its name and refuses root. In
`pull` mode it opens no socket and starts no child. In `link` mode its children, each from a
constant in its own code: `/bin/sh -c <the reader template> sh <distro> <domain|-> <rmw|->
<workspace|-> <run dir> <the reader code>`, where the template accepts only a listed distro, a
domain 0 to 232, a listed middleware, an absolute workspace path the person approved and named
on the card, sets LOCALHOST discovery and `ROS_LOG_DIR` under the run directory, sources
`/opt/ros/<distro>/setup.sh` and the workspace's `install/setup.sh` when named, and runs
`/usr/bin/python3 -I -B -c "$6" "$PYTHONPATH"`; while the reader runs, its ROS middleware holds
its own local UDP sockets and `/dev/shm` files; `/usr/bin/gst-launch-1.0` or `/usr/bin/ffmpeg`
with one of the pipelines of `livebench/definitions/stream_encoders.py`, whose only
substitutions are a `/dev/video<0-99>` path, a width, a height and a frame rate within the
bench's caps, and pipe descriptors; `/usr/bin/gst-inspect-1.0 <element>` and `/usr/bin/ffmpeg
-hide_banner -encoders` to find an encoder. Its sockets: one UDP socket for the session's link;
`127.0.0.1:<port>` UDP only when the person named the port on the card; one receive-only socket
per CAN interface read. Temporary files: `~/.solus/stream/run/<link id>/` (the ROS log directory
and the GStreamer registry), removed at the end or at the next start. Recordings:
`~/.solus/recordings/<run id>/` holds `meta.json`, `.lock` while recording, `<6 digits>.open`
for the segment being written (renamed `<6 digits>.mcap` when cut), the `.mcap` segments, and
`done.json` at the stop (0700 and 0600, created exclusively, no link followed), within the caps of ADR-034's amendment, removed only after a
digest-checked copy or by the person.

## Ground rules (all `~/.solus` files)

1. **JSON only** for machine-written files (the companion's zero-YAML posture stands). The
   one exception is `ssh/known_hosts`: ssh(1) reads it, so it is OpenSSH format cut down to
   the grammar above.
2. **Every file carries `schema_version`**, except `ssh/known_hosts`, whose grammar is its
   version: a line outside it makes the file unreadable (rule 7).
3. **Atomic writes**: write a temp file in the same directory, then rename.
4. **`~/.solus` is 0700** (`SOLUS_HOME_MODE`); creation and takeover both enforce it.
5. **Never secrets.** `HOME` survives the companion's `env -i` scrub, so MCP fork processes can
   read this directory. Tokens, credentials, and BYO-license material are banned; so are
   server-owned settings (`sol_mode`, consent, onboarding step), which must stay cross-machine.
6. **Newer `schema_version` ⇒ read-only.** A reader that finds a version above what it knows
   (TS: `{ ok: false, reason: "newer" }`; Python: `ValidationError`) must leave the file
   untouched — rewriting it would turn a downgrade into data loss.
7. **Corrupt files never crash a reader**. Registry/cache parse failures degrade as specified
   above. The hardware source/hint file and `ssh/known_hosts` are exceptions: corruption
   requires explicit relinking (hardware) or a fix by hand while every SSH host stays stopped
   (`ssh/known_hosts`), and neither file is ever automatically overwritten. Newer files are
   always protected.

## The registry file is untrusted input

Because forks run as the user and can write `~/.solus`, and the file can be hand-edited or predate
the current build, every value is validated at **both** the write and the read boundary — the read
side is the real trust boundary for the companion sink:

- **Project ids** must satisfy `isSafeProjectId` (the id shape AND not an object-internal name —
  `__proto__`/`constructor`/`prototype`), enforced by both the TS and Python parsers.
- **Workspace paths** handed to a fork (`SOLUS_COMPANION_WORKSPACE`) are canonicalized (symlinks
  and `.`/`..` resolved) and rejected if they carry control characters, resolve to the filesystem
  root / the user's home / `~/.solus` or its subtree, or — on Windows only — contain the cmd.exe
  metacharacter class (`" & ^ | < > % ! * ?`) that the `launch.cmd` fork twin would interpret. The
  canonical value is what gets stored. On POSIX those metacharacters are legal directory-name
  characters and are allowed (`bin/launch` quotes the value under `env -i`).
- **`repoUrl`** is stripped of embedded credentials before being persisted or returned to the
  renderer: http(s) userinfo (including a bare `token@host`) is removed, an ssh `git@` username is
  kept (it is required to clone), and a credential-bearing opaque value is dropped entirely. Legacy
  files are cleaned on read.
- **`ssh/known_hosts`** is held to its grammar on every read and write. A fork could still
  write a well-formed line, so each pin is checked against the fingerprint its brain recorded
  when the card was approved.

## Consumers

- **Desktop main** (`apps/desktop/src/main/`): owns registry writes; derives
  `SOLUS_COMPANION_WORKSPACE` from the active project's entry at companion spawn. The renderer's
  `projectFolderStore` (localStorage) is a display cache, never the source of truth.
- **Desktop main — extension installer / `solus-ext://` protocol**: owns `extensions/index.json`
  and the bundle directories; verifies `contentHash` before serving a bundle; the renderer never
  touches these paths directly (ADR-035 §1, §4).
- **Companion**: today only `companion_id`; later tickets may read `projects.json` via
  `solus_contracts.local_state`.
- **Local API, SSH runner** (`livebench/src/livebench/deploy/`, SOLUSDEV-326 P6): the only
  writer of `ssh/known_hosts` and the only reader inside Solus. Nothing else in Solus opens
  it; the person's own ssh reads it only through the refused-key command above.

## `config.json` → `mcp_runtime` — the MCP fork interpreter choice

```json
{
  "schema_version": 1,
  "mcp_runtime": {
    "schema_version": 1,
    "python": { "mode": "path", "path": "/opt/homebrew/bin/python3.12" }
  }
}
```

- `mcp_runtime.schema_version` (required, integer). Currently `1`; a newer value is read-only to
  this build (the rest of the file stays writable).
- `python.mode` (required): `auto` (best supported CPython 3.12/3.13 found at setup), `path` (the
  user's pick), `managed` (the Solus-managed Python 3.12).
- `python.path` (required iff `mode` is `path`): absolute, ≤ 4096 chars. Machine-private; never
  synced, never in events or model context.
- Missing key means `auto`. Unknown fields inside `mcp_runtime` reject.
- The environments themselves are NOT under `~/.solus`: they are regenerable caches in the OS
  app-data folder (`docs/architecture/mcp-fork-runtime.md` §2).
