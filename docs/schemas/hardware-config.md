# Hardware configuration storage and migration

**Last updated:** 2026-11-22 (SOLUSDEV-326 P7 closing fact-check: cameras and calibration as built; P6: the `ssh` transport kind and robot computers; 2026-11-15: a stored config lists its brains). **Status:**
approved design for SOLUSDEV-251; implementation and migration results must be recorded
separately in the completion report.
**Authority:** ADR-034 amendment 2026-09-07; [hardware routes](../api/hardware.md),
[hardware architecture](../architecture/hardware-onboarding.md),
[private local-state contract](../contracts/local-state.md).

## Storage ownership

Configuration remains in project `.solus` `solus_entries`, kind `config`, section `hardware`,
with a `hardware_config` graph node under its existing section and one manual `configures`
edge to its subject. A subject is a project-owned robot or eligible real part; a robot owner
is optional for a part. Provider-sourced entities are configured through manual CONFIG entries
and relations without changing provider attributes, external_ref or source containment.

Extend `SolusEntry` with nullable `configured_entity_id` (graph entity FK) and `config_version`
(nonnegative integer; a live configured entry starts at 1). Both are meaningful only for CONFIG;
non-CONFIG entries have no configured subject and version 0. Enforce a CONFIG-only check and, after
data preflight/backfill, a partial unique index on `(project_id, configured_entity_id)` for live
CONFIG rows. A configured subject, entry, section and configures target must all belong to the same
project; service validation enforces this alongside the relational FKs. `configured_entity_id` is ON
DELETE RESTRICT, so deleting a project (and so a team, or an account whose deletion removes a team)
removes the project's `solus_entries`, its stored CONFIG entries included, before its graph entities
(`services/account_deletion.py:delete_projects_cascade`). Soft-deleted historical entries do not
block a new explicit configuration.

`configured_entity_id` and the validated `configures` relation agree. A manual subject may carry
`hardware_config_ref` as a convenience reference, never the sole lookup key. Imported subjects
must not receive this attribute. A part's existing entity version is the ownership precondition;
assignment increments it under the same transaction as the manual edge change. CONFIG version
is independent and increments on configuration writes. Reads never initialize config entries.

## HardwareConfig v2

The API-local Pydantic schema is implemented in `packages/api/src/solus_api/hardware/config.py`.
The stored v2 type is `EntityHardwareConfig`; `ConfigDraft` omits entity_id for creation.
`HardwareConfig` v1 remains the explicit runtime/plugin compatibility type. No protected
connector, focus, driver or telemetry interface changes.

| Field              | Shape / bound                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `schema_version`   | Required literal integer 2.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `entity_id`        | Required real subject UUID; agrees with route and configured_entity_id.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `component`        | Optional/null; existing PartConfig fields for this subject: calibration, limits, telemetry, firmware, lifecycle.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `identity`         | List (at most 16, default empty) of brains `{kind,binding?,via?,protocol?}` (SOLUSDEV-326). `kind` host\|mcu\|onboard (default host). `binding` portable `{kind,binding,vid?,pid?}`; kinds usb_serial, usb_can, ble, bt_classic, wifi, ethernet, ros2, ssh (an `ssh` binding only on an `onboard` brain, and only as a host key fingerprint: see Robot computers over SSH below), usb_video (a camera: see Cameras on this computer below; SOLUSDEV-326 P7); binding 1–128 non-whitespace characters without slash; VID/PID 0–65535; no local last_seen_path; absent until a device is bound. Bound brains have unique device refs. `via` names another brain's device ref in this config; no brain is reached through itself. `protocol` is that brain's driver slug (1–64 characters) and at most 32 scalar parameters, validated against the installed driver schema before connection. |
| `bus_map`          | At most 256 `{protocol,address,part_entity_id?,model?,brain?}` entries; protocol/address 1–64 characters, address without whitespace, model at most 128. Targets must be eligible live parts in this project. `brain` is the device ref of the brain the row sits behind; null means the config's only brain and is refused when there are several. Uniqueness is per (brain, protocol, address): the same address on two brains is two endpoints.                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `disambiguated_by` | Optional literal user; records reviewed choice, never permanent ambiguous-port consent.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `provenance`       | Dotted field path → `{by,source?}`; existing library/repo/user/sol/detected values. Prefixes cover descendants, longest prefix wins. Source is a portable label/opaque reference, at most 512 characters.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |

Component bounds preserve the existing model: calibration mode is optional
`degrees|range_0_100|range_m100_100|linear|raw`, calibration and limit values each have at most
64 numeric entries; telemetry has at most 64 `{name,unit?,range?,display?}` channels (name 1–128,
unit ≤32; see Channels below);
firmware uses the existing scalar dictionary; lifecycle is
`planned|ordered|received|installed|live`. Calibration retains `owner:repo|solus` and portable
optional source. Numbers must be finite. Unknown fields are rejected throughout. The full
encoded UTF-8 document is at most 64 KiB, including provenance. Every valued leaf outside
schema_version/entity_id/provenance has provenance; null/empty containers require none. An
omitted/null component saves without lifecycle provenance; a present component defaults to
planned and requires provenance for that valued lifecycle field.

A component cannot contain another part-config map. Connection-owner bus entries reference
part UUIDs; runtime assembly resolves those parts' current component entries into the existing
driver aggregate without persisting another copy. Missing calibration/capabilities are valid
for storage and explicit setup requirements for operations that need them. Detected observations
cannot overwrite conflicting saved decisions without review. Stale connection-owner bindings
after reassignment are nonoperational pending explicit resolution; their evidence is retained.

Portable source references contain no raw absolute POSIX/Windows path, credential or tty hint.
Verified calibration values remain shared. The opaque reference resolves to the current
account's private picker-authorized source only on the local machine; changed digest requires
review. Shared history, events and model context must not expose old or new private paths.

### Brains (SOLUSDEV-326)

The pre-326 shape (one `identity`, a top-level `protocol`) is still read: a before-validator on
`ConfigDraft` (so on every validated read, `config_of`, the per-entity routes and the creation
body) upgrades it to `identity: [{kind: host, binding, via: null, protocol}]`, or `[]` when it
named neither. A body whose `provenance` is not an object of paths is left as sent, so field
validation refuses it (422). An identity-less driver (a library platform) stays as one unbound brain rather
than being dropped. Records move with the leaves: `identity` → `identity.0`,
`identity.<f>` → `identity.0.binding.<f>`, `protocol[.<f>]` → `identity.0.protocol[.<f>]`, and
the new `identity.0.kind` leaf takes the record that covered the old identity (else the
driver's), so every longest-prefix lookup finds the record it found before; stale records of an
absent identity are dropped. `.solus` reads (`serialize_entry`) return the upgraded document.
`schema_version` stays 2 and stored rows are not rewritten; the next write stores the list.

The driver input stays the v1 `HardwareConfig` with exactly one identity. `resolve_runtime_config`
returns the v1 aggregate its readers know (identity/protocol of the FIRST brain, every active
bus row with its `brain`, every part) and `per_brain()`: one v1 document per brain, its rows
only (no `brain` key) and, when there are several brains, only the parts those rows map. A
one-brain robot's single document equals its aggregate byte for byte, so digests and driver
documents are unchanged. Sessions open the first brain; brains 2..N get no port hint.

The v1 adapter (`put_config`) treats a v1 document as speaking for ONE brain and merges it into
the stored list by device ref: the brain with that device is updated, else the first unbound
brain is bound, else the device joins as a new brain; a document without an identity speaks for
the first brain. It never drops another brain, and rows the document leaves implicit name its
brain once there are several. A change v1 cannot express (orphaning a brain's rows) is 409
`config_upgrade_required`; removing or reordering brains is a per-entity PUT. An unchanged round
trip (same values and the same record on every leaf, however keyed) writes no version. A config
names only parts everyone who can see it can see (api/hardware.md §1a).
`hand_over_brain` moves one brain and its rows from one subject's config to another in the
caller's transaction (a lone part's board joining a robot) while one config per device holds.
A result the target cannot hold (a 17th brain, a `via` naming a brain that stays behind) is 422
`validation_error` with the reason. A target whose only brain is unbound and owns implicit rows
is 409 `config_conflict`.

Revision a26000000002 reads payloads with a frozen copy of the pre-326 v2 schema and splitter
(`migrations/hardware_config_v2.py`), never the live model.

### Robot computers over SSH (SOLUSDEV-326 P6)

A robot computer is an onboard brain reached over SSH. An `ssh` binding is a host key fingerprint,
not a serial, an address or a name:

- **Device ref.** `ssh:<fp>`, where `<fp>` is the unpadded base64url SHA-256 of the pinned host
  key blob: ssh-keygen's `SHA256:` fingerprint with `+` as `-`, `/` as `_` and no `=`. It is
  always 43 characters. `ssh_hosts.device_ref` builds it, and `PortableTransportBinding` validation
  refuses any other ssh binding.
- **The host name is a label.** It is not part of the ref. The address, user and port are
  connection facts on the brain's graph node (`attrs.ssh`), so a changed address does not
  change the brain. A new host key is a new brain, never a re-pin of the old one.
- **Onboard only.** An `ssh` identity must be `kind: onboard`. A `host` or `mcu` brain with an
  `ssh` binding is refused. The config never holds the key itself: the pinned line lives in
  `~/.solus/ssh/known_hosts` ([local-state contract](../contracts/local-state.md)), and the
  brain node records the approved fingerprint.
- **Added only by the Trust and pin card.** Only that card's connect adds an `ssh` identity
  (`ssh_hosts.connect_brain`, the one caller that passes `allow_ssh_identity`). From any other
  writer, a config that names an `ssh` fingerprint the stored config does not already hold is
  refused with 422 `validation_error`: "A robot computer is connected with SOL's Trust and pin
  card, not by editing the configuration." `put_entity_config` checks this before the version
  check and before the check that would reveal whether another robot holds that key. Keeping an
  `ssh` identity and removing one are allowed.
- **Removing it releases the computer.** A config write that drops the `ssh` identity, deleting
  the robot's CONFIG entry (the `ssh` identity goes with the entry), or deleting the robot
  releases the computer once no live robot holds it
  (`hardware/ssh_host_release.py`). The brain facts below leave the node, the `ros_node` and
  `ros_topic` entities its surveys recorded are soft-deleted and their edges retired, and
  `hardware.host_released` `{brain_id, reason}` is emitted, with `reason` `identity_removed` for
  the first two and `robot_deleted` for the third. The node itself stays, bare. Every host
  operation on it then answers "Robot computer not found", and connecting it again takes the
  Trust and pin card (api/hardware.md §4, "Releasing a computer").
- **Devices behind it.** A device reached through a robot computer has an identity item with
  `via` = `ssh:<fp>` of that computer. `via` names a brain of the same config, so the robot's
  config holds the computer's brain too. The topology draws brain → brain from it.
- **Brain facts stay off config.** The connection, key, folder, code, clock and survey facts
  live on the brain node, not in `identity`: `ssh` `{by, host, address, user, port}`, `host_key`
  `{key_type, fingerprint, pinned_at}`, `approved_folders` (real paths, at most 32), `code` (at
  most 64 rows), `clock` `{offset_ms, jitter_ms, measured_at, method}` and `software` (one line).
  They are per member: `ssh.by` is the member who connected the computer. All six are cleared
  together when the computer is released, and when another member's connect starts them over.
  Connecting a computer no robot holds releases it first, so it starts from a clean record even
  for the member who connected it before.
  The node writer also drops them when it derives a node no live robot holds whose facts are
  not the writing member's. They are not private, though: once the robot is in the graph, the
  entity routes return a brain's attrs to every project member who can read it.

See [Robot computers over SSH](../architecture/hardware-onboarding.md#robot-computers-over-ssh-solusdev-326-p6)
for the pin, the relay agent, the release and what the survey writes.

### Channels (SOLUSDEV-326)

A telemetry channel may say how the Live Bench draws it. Both fields are optional and additive:

- `range` `{min, max}`: a DISPLAY range in the channel's unit. Both numbers are finite and
  `min < max`; anything else is refused (422 on the routes). The chart spans at least this range,
  and a reading outside it widens the chart, never hides it. It is never a motion bound:
  envelopes, limits and calibration keep their own precedence.
- `display`: `plot|angle|orientation|video|scan|points|state|text`, default `plot`. It is never
  null; `null` is refused like any unknown value.

An absent range and a `plot` display, whether defaulted or written out, are left out of every
dump. A plain channel therefore reads, digests, and asks for provenance exactly as before. A set
range or a non-`plot` display is a valued leaf and needs its record, as any other leaf does
(`component.telemetry.<i>.display`, `component.telemetry.<i>.range.min|max`, or a covering
prefix). The v1 driver document carries a part's channels whole. The robot connection
publishes each channel's non-default display and range as the `channel_display` device fact,
keyed like the driver's channel roles, and the bench series carries them
(`docs/contracts/telemetry-packet.md` §2a).

### Measure limits (SOLUSDEV-330 P5, decision 25)

Four optional keys of a component's `limits.values` hold a camera's or a lidar's measures to a
limit on the Live Bench. They are ordinary numeric entries of the existing free-form map (no
schema change; the 64-entry bound and the finiteness rule hold). None has a default: an unset
key is absent.

| Key                   | Quantity        | Unit                 | The limit                  |
| --------------------- | --------------- | -------------------- | -------------------------- |
| `frame_rate_min_hz`   | `frame_rate`    | Hz                   | the lowest frame rate      |
| `brightness_min_pct`  | `brightness`    | % (mean luma, 0–100) | the darkest picture        |
| `brightness_max_pct`  | `brightness`    | % (mean luma, 0–100) | the brightest picture      |
| `closest_range_min_m` | `closest_range` | m                    | the closest object (lidar) |

The person writes them from the part's window on the bench (its Set limits form), through the
existing `PUT /hardware/entities/{id}/config` with If-Match, each with provenance
`component.limits.values.<key>` → `{by: user}`; no card is made. A component whose `limits` is
null gets `{values: {<key>: <number>}}` and nothing else. Until one is set, the bench's Data check
lists the quantity's limit under "Cannot be checked yet" and says which key to set and where
(docs/api/bench-sessions.md §8); the window evaluator reads them as the quantity's `limit` bound
(docs/api/findings.md §5, "Stream measures").

### Joint zero (SOLUSDEV-330 P8)

Two optional keys of a component's `calibration.values` hold how a linked part's joint is placed
on the Live Bench twin. They are ordinary numeric entries of the existing free-form map (no
schema change; the 64-entry bound and the finiteness rule hold). Neither has a default: an unset
`twin_zero` is absent, and the twin moves the joint with offset 0, labelled "zero not confirmed";
an unset `twin_direction` reads 1.

| Key              | Type                           | Unit                                                          | Bounds                                        |
| ---------------- | ------------------------------ | ------------------------------------------------------------- | --------------------------------------------- |
| `twin_zero`      | finite number                  | degrees for a revolute joint, millimetres for a prismatic one | at most 360 degrees, or 10,000 mm, either way |
| `twin_direction` | finite number, exactly 1 or -1 | none                                                          | 1 or -1; any other value is ignored           |

`twin_direction` -1 turns the joint the other way for a part mounted reversed: the twin
multiplies the part's position by it, then adds `twin_zero`, before placing the joint. Both are
validated where they are read (the twin's binding, `livebench/twin/twin_bindings.py`) and in the
form before they are written; a `twin_zero` out of bounds is ignored and labelled "zero out of
range". The person writes them from the twin window through the existing
`PUT /hardware/entities/{id}/config` with If-Match, each with provenance
`component.calibration.values.<key>` → `{by: user}`; no card is made. A component whose
calibration `owner` is `repo` is not written from the twin. They are display only: they never
change a limit, an envelope or a finding. Saving a calibration (`hardware.save_calibration`, "Calibration and
cameras" above) rewrites every other value of the calibration and keeps these two with their
records.

### Calibration and cameras (SOLUSDEV-326 P7)

Approved 2026-11-21 (the P7 checkpoint, Q19 and Q12).

**Written by `hardware.save_calibration` (SOLUSDEV-326 P7).** `component.calibration` is
`{mode, values: {homing_offset, range_min, range_max, drive_mode: 0}, source, owner: "solus"}`,
written only after the same values were written to that motor and read back. Provenance is one
record at `component.calibration`, `{by: "user", source}`; records deeper under it are removed,
except the Live Bench twin's two display keys: `values.twin_zero` and `values.twin_direction` and
their two records are carried over unchanged ("Joint zero" below). They never reach a motor.
`source` is `solus:calibration/<operation id>`, or the portable reference of the authorized
calibration file it was read from. `mode` keeps the part's mode, else what its config or library
slot declares. Adding a robot from a repo config writes no empty calibration, and adding it
again keeps a saved one.

A part reads as calibrated only when its calibration stores a range (`range_min` and
`range_max`). No value of a calibration is ever put in an event.

**Cameras on this computer (SOLUSDEV-326 P7).** A `usb_video` binding is a camera's USB serial
number, or `port-<USB port path>` when it has none (identity basis: port position, said on the
card and on the part). Device ref `uvc:<binding>`. Solus finds cameras in the system's device list
(`/sys/class/video4linux`) and never opens a camera node; no session or inspection opens one. A
camera part's telemetry is `frame` (display `video`), `frame_rate` (Hz), `brightness` (%),
`frame_signature` (id) and `scene_change` (%), as Live Bench reads them.

### Motion reads (SOLUSDEV-326 P8)

Planned 2026-11-22 (SOLUSDEV-326 P8-T0). A motion routine reads, and never writes, these keys.

- The part's calibration must store `range_min`, `range_max` and `mode`. A joint without them is not
  calibrated and is refused ("Calibrate it first"). The span is `range_max` minus `range_min`, or a full
  turn for a wrapped joint.
- The part's limits may carry `position_min_<unit>` and `position_max_<unit>` (the unit is the joint's
  Live Bench unit: `deg` or `%`), and `velocity_max` in the same unit per second. Each is an optional
  free key of `PartLimits`, documented in `livebench` `envelopes.py`. A limit clamps a target, and
  shows on the card as the bound that won.
- `PartLimits` validation (as built, fix round 1): every value is finite; any `velocity_*` key is
  above zero; a `position_min*` key is below its `position_max*` key when both are present (a limit
  of equal or reversed ends is refused at save). A bad limit fails the model's validation when it is
  built (`PartLimits`), so no routine moves on it. A routine refuses a joint whose `velocity_max` is not a positive number
  ("<joint>'s speed limit in its config is not a positive number: fix the config first.").
- No limit key sets the servo's torque register. The torque limit is the route plan's fixed 50 %
  (`TORQUE_LIMIT_FRACTION`), set in software, and never from a config key. Config current or torque
  limits act through the envelopes, which raise findings, and a finding stops a routine.
- The motion writes none of these keys. A routine never saves a calibration or a limit, and a
  `manifest.routine` (docs/api/bench-runs.md) is the only record it writes.

### Derived binding relations

A manual `binds` relation runs from the CONFIG graph node to each endpoint part with attributes
`{device_ref,address,protocol,config_version,enabled,disabled_reason?}`: one bare endpoint per
bound brain and one per mapped row, on the brain the row sits behind. It is a derived,
validated connection index; `configures` remains subject authority. Validate project scope,
current CONFIG version, source config ownership and eligible target before using an enabled
binding. Runtime assembly and the resolver use only current enabled unambiguous bindings.
Assignment disables bindings from a previous owner with `disabled_reason:ownership_changed`
without erasing saved bus-map evidence or part calibration. Explicit reviewed versioned CONFIG
PUT rebuilds/re-enables appropriate bindings. Configuration/assignment/deletion transactions
publish cache invalidation only after commit; rollback cannot expose a half-updated mapping.

### Boards from a design (SOLUSDEV-326 P9)

Planned 2026-11-22 (SOLUSDEV-326 P9-T0); as built at the P9 closing (SOLUSDEV-326 P9-T11). Route plan:
`docs/api/hardware.md`, "A board the user designed (SOLUSDEV-326 P9)".

- **`attrs.design` on a board part.** A `PART` entity's graph attributes hold one object, written by
  `add_board`: `design: {source_id, component_id, refdes, notes}`. `source_id` is the KiCad project's
  source id as a UUID string. `component_id` is the MCU component's entity id as a UUID string. `refdes`
  is the MCU's reference designator (text, one printable line, at most 128 characters). `notes` is a list
  of the non-`current_a` limits, each `{quantity, value, unit, source}` (see Limit keys). A part with no
  `attrs.design` is not a board (the board route answers 404 for it). No size limit or length limit beyond
  the 128-character text cap is enforced on `attrs.design` in code.
- **The brain.** The board part's `identity` (HardwareConfig v2) is one row `{kind: "mcu", binding}`. A
  `null` binding is the unbound brain a board has before it is plugged in; the row's provenance is `sol`.
  When the card's device variant binds the board, `binding` is the device's transport binding (kind,
  binding, vid, pid) and its provenance is `detected`.
- **Lifecycle and visibility.** The board part and its planned parts are `planned`, with provenance `sol`
  and source `kicad:<refdes>`. They are created with the in-graph visibility flag false
  (`visibility_attrs(in_graph=False)`, as the onboarding parts are).
- **Planned part attributes.** `attrs` is `{role, expected_from}`, where `role` is one of `motor`,
  `encoder`, `current_sense`, `temperature`, `can_bus` and `expected_from` is `kicad:<refdes>` of the
  anchor part. Its name is "<role with spaces> <refdes>", at most 128 characters.
- **Limit provenance.** A limit written from a schematic field has provenance
  `{by: "sol", source: "kicad:<refdes>"}`, where `<refdes>` is the component that holds the field
  (`kicad:Q1` for a FET's `Id`, `kicad:R12` for a shunt, `kicad:U2` for an amplifier's `Gain`). The
  source is a portable label at most 512 characters, as every provenance source is. No vendor source is
  ever written.
- **Limit keys.** `current_a` (A) is a `PartLimits` key (`values.current_a`), written on the planned part
  whose components include its source refdes, else on the board part. `current_scale` (V/A) and
  `sense_gain` (V/V) have no key: they are written as `{quantity, value, unit, source}` notes in
  `attrs.design.notes` on the board part. A decision on their storage remains open for the human (route
  plan, Residuals).
- **Planned edges.** Each planned part is hung off the board part by a live manual `contains` edge
  (origin `manual`, evidence `user_confirmed`, confidence 1.0). No `same_as` edge is written, and no edge
  id is derived. A second add is refused, not updated in place.
- **Firmware record.** A check stores `attrs.firmware_check` on the board part: `{checked_at, checked,
mismatches, unknown}`, where `checked_at` is an ISO time, `checked` and `unknown` are counts, and
  `mismatches` is the list of mismatch rows (`{kind, code, schematic, net, file, line}`). The list is
  empty when the design has a hidden part (a teammate cannot see it). A record is written on every check,
  clean or not.

## Reviewed operation records

Use a dedicated `hardware_operations` table, not billing idempotency storage:

| Column                  | Purpose                                                                                     |
| ----------------------- | ------------------------------------------------------------------------------------------- |
| id                      | Operation UUID primary key.                                                                 |
| project_id / user_id    | Authorized scope; project/user FKs.                                                         |
| idempotency_key         | Client UUID, unique together with project_id and user_id.                                   |
| operation               | Bounded operation kind, maximum 64 characters.                                              |
| payload_digest          | 64 lowercase hex SHA-256 over canonical validated operation/target/payload/review revision. |
| response                | Bounded JSONB saved result, at most 64 KiB; IDs and safe response data only.                |
| created_at / expires_at | UTC timestamps, expires 24 hours after creation.                                            |

Index expiry for bounded cleanup. Creation reserves/checks the unique tuple within the same
transaction as graph/config mutations; a concurrent duplicate waits/replays, never double
creates. Same tuple/digest returns the recorded saved result; different digest is 409. Expired
records can be removed and keys reused after 24 hours; a client reconnects with saved IDs instead
of depending on indefinite replay. A transaction failure rolls back its record. Connection
starts only after commit and its transient outcome never turns saved hardware into a failed
creation. Store no private paths/secrets and emit no duplicate creation event on replay.

## Migration and rollback

Schema and data migration are separate, immutable Alembic revisions with a single head.
Introduce nullable fields/table first. Before enforcing uniqueness or changing live documents,
preflight live and historical CONFIG entries, including deleted robots. Report duplicate
subjects, differing embedded part copies, ambiguous ownership, invalid/cross-project references,
endpoint collisions and invalid provenance. Fail closed on unresolved conflicting operational
values; do not select a calibration winner, drop parts or install a partial migration.

Migrate valid robot CONFIG entries in place, preserving entry and graph-node UUIDs, existing
names, timestamps/history and configures targets. Extract each embedded part component into its
own CONFIG entry with a new entry/node UUID only because no such entry existed before; keep the
part UUID. Rewrite provenance from `parts.<part_id>.*` to `component.*` without losing its source
or author. Transfer robot-level firmware into that subject's component. Each physical connection
owner retains its identity/protocol/bus map; no transport is assigned by drawing containment.

Retain detached/deleted-robot parts and their configuration. Preserve deleted ownership history,
canonical links, provider source/external_ref, provider containment and saved coordinates.
Conflicting historical values may be retained as bounded migration evidence associated with the
subject, but are never enabled as calibration/limits until a user explicitly resolves them.
Document exact evidence storage in the implemented migration before applying it to live data;
preflight conflicts do not authorize inventing new active values.

Replace private paths in active shared config/provenance with opaque source references and safe
labels/digests. Do not infer that a legacy path belongs to this host, read it during migration,
or copy it into new shared history. Preserve validated calibration values and mark unresolved
sources as requiring relinking on the user's actual machine. Existing evidence that is invalid
for operational use must remain nonoperational.

Validate all transformed documents/references, backfill version 1 and subject IDs, then enforce
the unique live-subject index/check. Repeatable application does not create another part entry
or alter graph IDs. Test both transactional first-write races and migrations against PostgreSQL.
Downgrade fails clearly if v2 standalone/independent part state cannot be represented in v1;
it must not drop those values to produce a superficially successful rollback. Do not mutate the
user's live project until the fixture/copied-data migration has passed validation.

## Required evidence

Migration tests cover duplicate/conflicting data, private-path removal, detached retention,
unchanged existing IDs, provenance, rollback failure and repeatability. Route tests cover
read-only absence, config/ownership version conflicts, duplicate first writes, replay isolation,
wrong-project subjects/parents/parts, viewer rejection and save-before-connect failure.
Resolver tests prove imported external_ref preservation, binding ambiguity refusal and cache
invalidation. Results belong in the SOLUSDEV-251 completion and Cowork QA documents.

### SOLUSDEV-260 explicit legacy relinking

Approved in-session: legacy sources have no file-content digest, and migration
must not open their private paths. Mint one opaque `source:<UUIDv5>` per project
and exact legacy source string, using the project UUID as namespace. All parts
citing that string share the reference. Do not canonicalize a path on a different
machine. The authenticated local picker explicitly binds the migrated reference
to a selected file and records its actual content digest only in private state.
The token supplies no file access authority and is not a content-integrity claim.
Known digest changes retain the existing explicit review requirement. This changes
no local-state document fields or protected interface.

An explicit relink preserves its requested historical reference even if another local
reference already names the selected canonical file. Such compatibility aliases retain
existing shared references; they do not silently rewrite configs. Different legacy path
spellings can require this. New picker selections reuse an existing same-file reference,
and relinking to changed known bytes still requires review.
