# Architecture — Physical hardware ownership and onboarding

**Last updated:** 2026-11-22 (SOLUSDEV-326 P7 closing fact-check: servo buses as built; P6: robot computers over SSH; device memory; one session opener). **Status:** integrated 251/250 architecture with explicitly
labeled later SOLUSDEV-253/256 targets,
extending R1–R5 (SOLUSDEV-248). Implementation status and measured results belong in each ticket's
completion report. Governing decisions: ADR-005/012/025/027/029/030/031 and ADR-034 amendment
2026-09-07. [Routes](../api/hardware.md), [wireflow](../wireflows/hardware-onboarding.md),
[storage/migration](../schemas/hardware-config.md), [local runner](local-connections.md),
[workspace](workspace-navigation.md), [private state](../contracts/local-state.md).

The same path handles a loose battery, bracket, controller, custom machine or detected robot.
Saving hardware creates project graph context without requiring a connection, calibration,
CAD, ROS or simulator. Identification produces evidence for review, never asserted ownership.
Vendors remain in plugins and definition data; the path between transport and graph is generic.

```mermaid
flowchart LR
  Enum[Local lightweight enumeration] --> Watch[API DeviceWatcher full local list]
  Watch --> Review[Inline device proposal and user review]
  Graph[Authorized graph and v2 configurations] --> Review
  Review --> Save[Atomic graph and per-entity CONFIG commit]
  Save --> Response[201 and connecting node]
  Save --> Coordinator[Application-owned connection coordinator]
  Files[Picker-authorized opaque source refs] --> Verify[Private digest verification]
  Verify --> Coordinator
  Coordinator --> Resolve[Current v2 configs assembled as runtime input]
  Resolve --> Driver[Existing driver and LiveConnection]
  Driver --> Ingest[Project-scoped telemetry resolver]
  Coordinator --> State[Attempt-scoped connection metadata and graph.changed]
```

## Graph ownership and configuration

Every physical entity belongs to its project. A part may have no robot parent. Optional ownership
is one live manual (source-less) `contains` edge from a live manual robot root to the part
(SOLUSDEV-326: a robot contains its parts directly; `ownership_edge` in
`services/physical_robots.py` is the one rule every reader uses), separate from provider
containment and physical connection/bus mappings. Robot category nodes are retired: migration
a32600000001 re-pointed their `contains` edges to the robot, keeping each category key as the
edge's `attrs.category` label (the only label a CAD/connector part had), and nothing writes a
category node or `part.attrs.category` any more. Do not invent a robot for a part, or arbitrary
nesting for provider assemblies. Assignment, detachment, reassignment and robot removal preserve part UUIDs,
configuration entry IDs, values, provenance, source identity, canonical links and coordinates.
Canvas dragging never changes ownership. Retained and new unassigned parts use the same query
(`GET /hardware/unassigned`; since SOLUSDEV-326 P3 the renderer no longer calls it — the Hardware
page lists manual parts no robot holds from `GET /hardware/parts`) and remain reachable even when
a provider document is their presentation parent.

Each configured entity has at most one active `.solus` CONFIG entry. `EntityHardwareConfig`
schema 2 identifies `entity_id`; optional `component` holds that subject's calibration, limits,
telemetry, firmware and lifecycle. The brains and bus map belong to the entity providing the
connection, including a controller/gateway part. `identity` is a list of brains
(SOLUSDEV-326): each `{kind: host|mcu|onboard, binding?, via?, protocol?}` is one thing this
host reaches (the board on a USB cable, an onboard computer, an MCU reached through it), keyed
by its binding's device ref, with its own driver; each bus row names the brain it sits behind
(null = the only brain), so the same address on two brains is two endpoints. A pre-326 payload
(one identity, a top-level protocol) is read as a one-brain list on every read path. There is no stored robot-level
copy of all mutable part configs. `configured_entity_id`, version and manual `configures` edge
provide indexed, validated subject lookup; only manual entities may carry a convenience
`hardware_config_ref` attribute. Provider-owned properties and external_ref are untouched.

The hardware runtime boundary assembles current referenced component configs into the existing
v1 driver input, which keeps exactly one identity: `resolve_runtime_config` returns the v1
aggregate (first brain's identity/protocol, every row) and `per_brain()` one v1 document per
brain — the brain's own rows (no `brain` key) and the parts they map. A one-brain robot's
document equals its aggregate, so drivers and digests are unchanged. Every session start opens
through one shared opener (`hardware/local_runtime.py`: `plan_session`, `prepare_session`,
`SessionOpener.open`), whichever path starts it: the bench route, the confirm-and-connect
coordinator, or a bound suggestion. It checks the confirmed host and opens each brain this host
can reach, reporting the rest as unreachable (no device, no driver, reached through another
computer, or failing to open); it fails only when none opens. A robot is one session, a merged
connection over its brains, with one window evaluator and per-brain connection state. The v1
write adapter merges its one identity into the stored
brains by device ref and never drops another; a lone part's board moves to a robot through
`hand_over_brain` in one transaction, keeping one config per device project-wide: every config
writer (`put_entity_config`) refuses a device it adds that another live robot's stored brains
hold, binding edge or not (409 `binding_conflict`). Drivers
retain their current protocol and do not learn storage, tenancy or ownership rules. Multiple controllers use actual entities/configs. GET is read-only; deleting
a config does not recreate it on a later read. Expected-version writes, reviewed proposals and
operation idempotency protect concurrency. Graph/config/operation persistence is atomic and
commits before any optional connection; a failed connection leaves the saved node usable.

Provenance names every operational valued leaf. Plugin/library/repo/detected observations
remain evidence and cannot silently replace saved decisions. Ambiguous unit modes remain
unresolved; do not infer degrees from a conditional branch or assume position telemetry on every
part. Supported channels derive from capability evidence. Saved, connectable, session-open,
receiving actual packets and setup-required are distinct statuses.

## Identity, leases and telemetry

Stable identity is transport-specific, such as `usb:<serial>` or `can:<adapter-binding>`, never
a tty path or vendor/driver name. A part endpoint is `<device_ref>/<address>`. Stable refs are
optional at enumeration. Current serial-less devices use `usb:port-<location>` only when a
USB topology position exists. This identifies a port, not a board; moving it fails resolution,
and absent/ambiguous bindings cannot be proposed. Cards and sidebar explain “no serial number —
identity is tied to this USB port; keep it plugged in here”. The shared binding rule is
`recognition/passive.binding_key`. Opaque observation IDs and attachment generations are the
later 253/256 selection model; do not claim they are supplied by the current enumeration schema.
A prior local port hint is not durable reconnect permission. Reliable bindings are re-resolved
after unplug/replug; ambiguous endpoints need fresh user selection.

The approved later 253/256 lease design requires one runner-owned machine-wide lease for every open path: selected interrogation, raw
serial, active sessions and reconnect. An active session owns its port and is not interrupted by
background discovery. Another project sees only generic busy state. Probes have an overall
deadline and cooperative cancellation; cancellation closes/releases resources before a new
owner can open them. HTTP abort alone does not stop a blocking worker. Reconnect factory opens
run inside retry/error handling and re-resolve the current binding each attempt.

**Serial owner (SOLUSDEV-326, built).** Busy used to look like silence, and every open reset the
board. In the local API process every USB-serial open now claims its device ref from
`livebench/hardware/serial_owner.py` first: a session (driver sessions and the legacy line
reader, both `exclusive`), an interrogation, or a presence upload (held for its whole run).

- One holder per device ref. Any other claim raises a typed `DeviceBusyError(device_ref, holder)`.
  The API answers it as `409 device_busy` with `details: [{device_ref, holder}]`. `holder` is
  `session|interrogation|upload|chip_read` only when the holder and the claim are the same member of the
  same project. It is `null` for a teammate's holder (their session may be on hardware kept out
  of the graph and hidden from this member, docs/api/hardware.md §1a), another project's holder,
  or another program; the OS lock (pyserial's flock, or TIOCEXCL) is how another program shows
  up. Where Solus can see the holding program (a process of this user: `/proc` on Linux, `lsof` on
  macOS), the busy error names it as `program`, on the USB-serial open (so every propose, confirm
  and re-interrogation, and SOL's `hardware.inspect_device`), a robot connection and a presence
  flash. The fallback wording is used only where no port path is known. A robot computer's relayed
  port is built with `SerialOwner(names_local_programs=False)`: this machine's processes are never
  named for it. A claim with no project or no member works for nobody: it is never told the holder, and
  what it holds is never named. Sessions and the presence upload claim for their project and the
  requesting member.
- The one share: an interrogation of a device that the same member's session holds in the same
  project listens on that session's open port. It gets a bounded copy (64 KiB, newest bytes kept)
  of every byte the session reads. It never writes onto the bus and never re-rates the port. A
  teammate's interrogation is refused, never a listener. The claim (purpose, project and member)
  rides a context variable set around each open, never the open parameters, so a stored config
  cannot name one and no channel or proposal reports one. `POST …/propose` passes no project or
  member yet, so it never listens: a held device is `409 device_busy` with `holder: null`. SOL's
  `hardware.inspect_device` passes both (`detect.propose_via_local(listener=)`), so it listens
  on its own member's session.
- Whether listening would restart a running board is answered with no port opened
  (`SerialOwner.opening_restarts`, `livebench.local.listen_restarts`; SOLUSDEV-326 P2-T4): a
  held device opens nothing (listened to, or busy); a device node the owner already opened — the
  node it cleared HUPCL on, by device number, inode and change time — keeps DTR asserted; a node
  whose USB device connected less than `FRESH_PLUG_S` (15 s) ago is a board that has just
  powered up. The connect time is read from sysfs, `power/connected_duration` of the tty's USB
  device, with nothing opened; it is never the node's change time, which a chmod (udev) renews
  on a board that has run for hours. Anything else may restart it, and so may a node that is not
  USB or whose connect time cannot be read: `inspect_device`'s per-call hook cards it. The
  kernel makes a new node when a device comes back, so a replugged board never matches.
  Residual: a session that closes between the hook's answer and the open lets that one open
  restart the board uncarded.
- A hold that fails after its port opened (clearing HUPCL, or recording the holder) closes that
  port and frees the device, so a failed open never leaves a device busy.
- Every port the owner opens has HUPCL cleared, so its last close keeps DTR asserted and a later
  open does not restart an auto-reset board. The first open after plug-in still raises DTR once,
  which is benign because the board has just powered up. The kernel keeps a tty's termios until
  the device goes away, so a replugged board starts with HUPCL set again.
- Interrogation opens the port once and re-rates it in place for each candidate baud; it no
  longer reopens per rate. A board that just restarted stayed silent in its bootloader, so
  listening found nothing. A transport that cannot re-rate is heard once, at the rate it opened
  with.
- Accepted residuals: the owner is per process; outside it only the OS lock stands. A
  card-approved `code.exec` that touches `/dev/ttyUSB*` bypasses it (RECON §2.7).

**Pause for an upload or a chip read (SOLUSDEV-326 P5, built).** The code fork's own tool opens
the port for a flash or a chip read, so the API's wrappers pause the device around the fork
dispatch: `livebench.local.pause_serial(device_ref, project_id, user_id, purpose)` →
`SerialOwner.pause`, with purpose `upload` or `chip_read`. It opens nothing and returns a
`resume` that is idempotent, never raises and may be called from any thread.

- A free device is reserved, as for a presence upload.
- The member's own session in the same project is paused in place. Its port is closed under an
  I/O lock that every read and write of that port takes, so the close waits for a read in flight
  and no descriptor is reused mid-read; HUPCL is already cleared, so DTR stays asserted. Its
  listeners end. While paused its reads return nothing after 0.1 s and its writes fail with
  `EBUSY`. `resume` reopens the port through the opener the session opened it with, clears HUPCL
  again and records the new quiet node: the stream continues with no reconnect and no backoff.
- Anything else refuses with `DeviceBusyError`: a teammate's or another project's session, an
  interrogation, an upload, another pause. A paused device refuses every claim, its own
  member's listener included, naming the pause's purpose (`upload` or `chip_read`) only to the
  same member in the same project.
- A reopen that fails leaves a dead port whose reads and writes fail with `ENODEV`; the
  session's reconnect loop closes it, frees the device and reconnects, as after an unplug.
- A session that closes while paused (stopped, or a driver whose write failed) leaves the device
  reserved for the pause until `resume`, so the port is never reopened under the fork's tool. A
  driver that polls by writing therefore reconnects with backoff after the pause; a session
  that only reads continues in place.
- The paused port has exactly one closer, decided under the port's own lock: the pause, or the
  session's close when it got there first. The two are never inside one close of the same
  descriptor.
- After a pause nothing vouches for DTR until the owner reopens the port itself. The fork's tool
  used the port in between and may have left DTR low, so the owner forgets the quiet node
  whenever a pause ends without its own successful reopen (a free device that was only
  reserved, a session that closed while paused, a failed reopen), and after a presence upload
  (`SerialOwner.holding`). `opening_restarts` then answers as for a node the owner never
  opened, and the next open is carded unless the board was just plugged in. This only ever
  costs a card.

**Other microcontroller families (SOLUSDEV-326 P5).** Only the AVR boards above are flashed
through SOL. ESP32 flashing exists as a livebench `FlashRunner`
(`plugins/espressif/esptool_runner.py`) proven on fixtures only: a fake tool that records its
argument lists and replays outputs and exit codes. It is not exposed to SOL: no tool, no
allowlist entry, no route, and nothing registers or constructs the runner. No real board has
been flashed with it.

- The binary is an absolute, existing executable pinned at construction; every call is an
  argument list supervised by the shared `run_cli` (timeout, bounded output, process-group kill).
- It writes the application image only, at an offset at or above `0x10000`: never a whole-chip
  erase, never the bootloader or partition table, never `--force`. `write_flash` erases only the
  region it writes, so the erasing phase erases nothing; it asks the chip for its id instead, so
  a board that does not answer fails before any write and is reported `unchanged`. A failure
  while writing or verifying is reported `unknown`.
- It can build the read that saves the current firmware first (`read_flash`), and its approval
  card is the AVR flash's card (`board_flash_card`): the board, the artifact, the commit, the
  size and the saved read, within the same bounds.

STM32 and RP2040 flashing are not built.

The existing project-scoped `EntityResolver.resolve(project_id, device_id)` resolves a unique
validated configuration binding, retaining legacy manual external_ref support. Never rewrite an
imported external_ref. Ambiguous live mappings resolve to no target/error instead of first-row
selection. Config/ownership/binding/deletion changes invalidate positive resolver caches. Packet
shape and `LiveConnection`/`PacketSource` interfaces stay unchanged; unclaimed signals remain
unresolved. A ping is not a live data packet or permission for motion.

## Local sources and reviewed proposals

MAIN stores picker-authorized paths/digests and connection hints only in the authenticated
project/account's private `~/.solus/projects/<projectId>/hardware.json`. The exact TS/Python
contract, limits, file modes and corruption/newer-version behavior are in local-state.md.
Shared `.solus` configuration contains portable source references and verified values. Neither
cloud API nor model context receives a local path; a remote repo_root is not read authority.
The local reader canonicalizes the authorized source and verifies bytes against its digest.
Missing/changed bytes require explicit relinking/review, not automatic calibration replacement.
Shared references are `source:<UUID>`; MAIN uses the bare UUID in the account/project private
store. Migrated references can be explicitly relinked through the native picker; selecting a
known file normally reuses its reference, while historical aliases remain valid. Relinking
changes private authorization only and preserves stored calibration values and provenance.
Non-null request `repo_root` is refused before filesystem access, even if a local registry is
missing. Parser/proposal expansion using verified source bytes remains later 253 work.

The local API's `DeviceWatcher` diffs lightweight detection at about 1 Hz only while
subscribed. It opens no ports and publishes full `hardware.devices_changed` lists with
`LiveHub.publish_local`; no device list travels through Redis or the companion. No local
runtime means no watcher. The desktop no longer keeps a detected-device store, canvas rail or Add
panel for these frames (removed in SOLUSDEV-326 P2; the workspace event stream still narrows
them, and P3 hoists the stream to the shell for the Hardware page). Unknown, board and protocol evidence remain distinct.

**Device memory (SOLUSDEV-326).** The machine remembers what it has seen. On each change the
watcher writes into THIS API's machine node in each subscribed project, the
`machine:<companion id>` named by the host's companion identity
(`hardware/device_memory.py`). It writes `attrs.devices` rows
`{device_ref, identity_basis, headline, last_seen, present, state?}`, with no path, under the project lock, and
never publishes a `graph.changed`, whose fan-out would rerun every checker on every plug. A
device that leaves keeps its row and the time it was last seen. `attrs.dismissed` keeps each
member's "Not now" per device until that member clears it; `upsert_machine` carries both
forward. Both stay the machine owner's alone. `GET /detected` and the watcher's frame annotate
each device for its reader with `bound_to` (the holders `bind_device` refuses — live config
bindings and robots' stored brains, which a backfilled config holds with no binding edge — then
part refs, filtered by §1a visibility), the reader's own `dismissed` and the owner-only
`last_seen` and `state`. The frame is built per reader: `LiveHub.publish_local_each` hands each local
subscription the frame for the person its user channel names. The shared binding rule
`binding_of` treats a serial no binding can hold as absent, so one odd device never blanks the
enumeration.

**The plug-in path (SOLUSDEV-326 P2-T6).** No model is called when a device arrives. In the
same write as the memory, the watcher asks `hardware/plug_in.arrivals` which remembered devices
are owed an inspection — plugged in, bound by nothing the owner may see (`device_memory.sees`,
the filter `bound_to` uses, so hidden hardware never changes what the owner reads), not dismissed
by the machine's owner, no
inspection settled since they arrived — and, only while that owner reads the project's stream in
this process, marks them `inspecting` and starts one task each. `plug_in.inspect_arrival` runs
`inspections.inspect_device` as the owner (never when `listen_restarts` says the port's opening
would restart a running board), the watcher records `inspected`, `busy` or `unknown` on the row
(`device_memory.record_state`, only onto a row still `inspecting`: a device that left and came
back is a new arrival) and sends each reader the list again. Once it holds the listen lock, and
before any port opens, the task reads the owner's "Not now" list again: a device dismissed while
it waited is not opened. A result that was not recorded (the replug, a failed write) has the
project told again at the next tick, where the device is owed afresh. Tasks listen one at a time,
live outside the tick and are cancelled by `stop()`; a row left `inspecting` by a process that
stopped is inspected again. The plug-in's inspection is kept `unasked`: the first
`hardware.inspect_device` call for that device within 120 s is answered it
(`InspectionStore.unasked(take=True)`, with `heard_s_ago` so the model knows it is not a listen
made now) and spends it; every later call, and every call after one the tool made itself, listens
again, so "check again" always reaches the device. That one answer is what
brings the first turn after a device notice to its first card in two model calls
(`tests/test_plug_in.py` counts them with a scripted provider). "Not now" is the server route
`POST /devices/dismissals`, which emits `hardware.device_dismissed`; rejecting a device offer's
card (`inspect_device`, `add_parts`, `add_connection`) is the same "Not now", written by the
decide route from the row's stored device (`routers/sol_confirmations.py`, best effort). A card
about a device behind a robot computer is the exception: rejecting it dismisses nothing (see
Robot computers below).

**Described, not seen yet (SOLUSDEV-326 P3).** `hardware/expected_parts.py` is the one read of
what the workspace describes and nothing has answered; `hardware.expected_parts` (SOL) and
`GET /hardware/expected` (the Hardware page, `hardware/expected_router.py`) both call it under
the reader's own scope and each cuts the text for its surface. A topic a survey saw on a robot
computer (`managed_by: onboard_survey`) is left out: it is what ran there, not what the
workspace describes.

**SOL's hardware reads (SOLUSDEV-326 P2-T4).** `agent/tools/hardware_onboarding.py` registers
six ungated reads — `hardware.list_devices`, `inspect_device`, `expected_parts`, `list_parts`,
`read_evidence`, `search_library` — thin wrappers over the services above, never over HTTP. They
exist only for a turn bound to a person on an API where `device_watch.watcher_wanted` holds (a
local runner, not production), threaded as `build_sol_registry(hardware_local=)` from
`deps.get_sol_registry`; a hosted API has none and SOL's prompt says so. Each reads as the
requesting member through the turn's bound scope, so §1a holds: a teammate's hardware out of the
graph never appears. An inspection (`hardware/inspections.py`) reads the member's authorized
sources (`LocalHardwareSources.source_refs`, at most 32; a moved or changed one is left out, and
so is one the runner's parsers reject — `livebench.local.propose_device` parses a member's sources
one at a time before the port opens) and, appended after them, the member's own workspace
sketches (SOLUSDEV-326 P5, `hardware/sketch_sources.workspace_sketch_sources`: the sketch
entities of LOCAL sources that member linked, connected and in this project, each read through
their own companion's `machine.read_code_file`; at most 32, 128 KiB each, 10 s in all, 32 sources
in all; an unreadable one is skipped, and without a connected companion there are none). The
runner's print-order parser (`SketchConfigParser.extract_bytes`, in its vendor plugin) turns a
sketch's flat print order into the stream's channel names; the text is untrusted, parsed by
syntax tree and never executed. The tool is given the reader by
`build_sol_registry(bridge=, team_id=)` and the plug-in path by `DeviceWatcher(bridge=)`
(`app.state.bridge_sessions`), which resolves the owner's team from the project. It
writes nothing to the graph and files no link suggestion; its proposal is kept in-process for
that member under an `inspection_id` (30 minutes, at most 64), and the model is answered a
compact summary within the prompt's result cap. The per-turn project card adds the member's own
waiting devices (from the device memory of a machine they own: plugged in, unbound for them, not
dismissed; a teammate's machine is never read for it) and their oldest open card — per request,
never in the shared card cache. A waiting device reads `headline ("device ref")`: the ref can be
the device's own USB serial, so it is one printable line, JSON-quoted as data, as a device notice
says it.

**SOL's hardware card tools (SOLUSDEV-326 P2-T5).** Six writes behind offer cards —
`hardware.add_parts`, `add_connection`, `apply_evidence`, `link_part`, `import_definition`,
`set_in_graph` (`agent/tools/hardware_cards.py`, `hardware_graph_cards.py`) — registered beside the
reads when the turn also has the app's live hub. Each is a thin wrapper over the same services the
routes call (`detection_service.confirm_inspected` / `add_inspected_board`,
`TopologyAcceptanceService`, `graph/edges.write_edge`, `library_import`, `in_graph.set_in_graph`),
as the member through their bound scope, and is gated statically: never an owned routine, never
auto-run. What SOL adds stays out of the graph for its onboarder until `set_in_graph` adds it; a
part created on an existing robot takes the robot's keys. A card is built from the stored
arguments: `stored_args` stamps what the card shows (`shown`, read as the member) and, for
add_parts and add_connection, the member's whole inspection, so approval never listens again — it
only re-checks the device is enumerated. apply_evidence reads the member's file once, at park,
and stamps the kept rows (`evidence`). The preview re-reads `shown` from Solus's own state, never
the local runner or a file, so a flaky read can never make a decision stale; a changed robot or
definition does, and changed evidence is refused by the write itself (the acceptance service
proposes again and compares the digest). add_parts shows the repo config whose names and
calibration it writes; set_in_graph shows the member's wired parts on other hardware that join the
graph with what moves (`in_graph.wired_hidden`, the read-only closure `admit_wired` applies). A lone board streaming lines is one part keyed by its device ref
(`external_ref`) with a channel per column named from the evidence; whether the line driver names
a lone part's columns from that config is P5's live check (`raw-lines` names a column from its
bus-map row's part today).

Current proposals use a bounded cache to avoid duplicate interrogation. Confirmation still
checks present-device identity; a cached proposal is not authority to bind an unplugged device.
The later generation/revision review design also requires current accepted-address, config,
source and ownership checks. Model suggestions remain evidence, not user names or accepted
config choices. Private file parsing and expanded review are not silently enabled by this merge.

## Save before asynchronous connection

The confirmation transaction saves independent v2 CONFIG entries and, when opening is requested,
`properties.connection` with `managed_by: local_runtime`, an API-owned `runtime_id`, an attempt
UUID and status `connecting`.
The response returns before driver opening. An application-owned coordinator uses fresh scoped
sessions, current configurations and the private-source reader; it validates attempt, ownership
and participating versions before opening and accepting completion. Terminal states are
`connected`, `failed` and `disconnected`; session UUIDs and portable errors accompany them where
appropriate. State changes use the existing project-scoped `graph.changed` hint.

Stale completion closes its session. Deletion cancels pending work and closes any associated
session, including acquisitions running in worker threads; shutdown drains the coordinator before
session manager/hub teardown. Startup resets only metadata matching this API's private persisted
runtime identity. A lifetime lock prevents another process using that identity concurrently.
Legacy/unidentified and foreign-runtime metadata remain untouched, as do hardware/configuration.
Saving never claims streaming: only received packets do.
Confirmation latency excludes background opening; correlated receipt/render and connection
measurements are reported separately, with overlap and replug cases included.

## Existing implementation seams

| Area                 | Existing entry points / responsibility                                                                                                                                               |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Transport            | `livebench/src/livebench/hardware/channel.py`, `usb_serial.py`, `usb_can.py`, `bluetooth.py`, `network.py`: port/channel operations behind the existing seam.                        |
| Registry and probing | `hardware/registries.py`, `driver.py`, `interrogator.py`, `detection.py`, `repo_config.py` under livebench: shared registries, enumeration, bounded parsing.                         |
| Plugins              | `livebench/src/livebench/plugins/`: vendor codecs, drivers, interrogators and config parsers; definitions and fixtures may contain vendor specifics.                                 |
| API state            | `packages/api/src/solus_api/hardware/config.py`, `store.py`, `detect.py`, `hardware_router.py`, `library_router.py`: project-scoped storage and reviewed operations.                 |
| API services         | `hardware/detection_service.py`, `library_import.py`, `ownership.list_parts`: what the thin routes and SOL's hardware tools both call (SOLUSDEV-326 P2).                             |
| Manual robots        | `packages/api/src/solus_api/services/physical_robots.py`: robot root creation, the ownership rule (`ownership_edge`) and retention on removal.                                       |
| Runtime              | `packages/api/src/solus_api/livebench/sessions.py`, `livebench/src/livebench/local.py`, `hardware/connection.py`: runtime-optional loading, session ownership and config adaptation. |

These are actual existing files, not a mandate to create a parallel detection package. New
lease/ownership helpers extend these seams with exact file ownership in the execution plan.
`livebench` is loaded by the local API through `load_local`; the companion does not own ports,
telemetry never rides its MCP bridge, and cloud ARQ is not a local-device host. A cloud image
without the local runner returns honest unavailability. A future runner-host move preserves
these boundaries and requires its own documented decision.

## Migration, safety and proof

Separate schema/data revisions preflight all CONFIG history, including deleted owners,
duplicate subject configs, conflicting embedded part values, invalid references and private
paths. Preserve existing graph/robot-config IDs; extract independent part-config entries without
changing part IDs or provenance. Conflicting values are not enabled as limits/calibration.
Replace shared private paths with opaque references without reading legacy paths or guessing
their machine. Validate transformed state before enforcing uniqueness; fail an unrepresentable
v1 downgrade. Reassignment disables stale bindings until reviewed. See storage doc for exact
constraints and the 24-hour project/user operation ledger.

Interrogation allows declared passive/ping/listen actions only. Motion, flashing, deployment,
write-back and destructive changes retain concrete existing confirmation. Simulation is a
separate supported action and never proof of physical safety. No generated driver, per-device
container, OpenUSD or new simulator is part of this design. All device/document/model content is
untrusted; existing graph auth, prompt fencing, budgets and tool admission remain authoritative.

Verify tenant isolation, migration/idempotency races, source-safe imported binding, lease
contention/cancellation, typed recovery, capability honesty and stale scope rejection. Keep the
existing vendor-hygiene ratchets and three-machine fixture proof (recorded UDP/CAN/serial) green.
Record real Electron and available LeRobot tests separately from fixtures; unavailable ELEGOO
is not verified. Measure enumeration/proposal/confirmation/first-packet spans before choosing
optimizations, and do not infer runtime performance from unit test success.

## SOLUSDEV-262 — brain topology amendment (implementation in progress)

The user-approved brain-centric brief supersedes the category presentation above. A robot is
presented as brains → buses → devices → parts. A controller on an upstream bus and a brain
with a downstream bus is one entity. Brain kinds are host, mcu and onboard; unknown firmware,
software or wiring stays unknown. Category is classification/filter metadata, not the presented
tree. Existing ownership remains separate from physical connectivity: one host may control
multiple robots without duplicating its identity. Each robot presents its scoped projection.

Topology is project-scoped graph evidence. Preserve part, CONFIG, robot and canonical IDs,
calibration, provenance, source-owned fields and bindings. SOLUSDEV-326 retired the category
records (migration a32600000001, rehearsed on a restored snapshot copy): the parts a robot
contains join its topology nodes, and a node's `category` is only the legacy label read back
from the re-pointed edge or a manual part. No GET creates graph/config data. Migration adds only
facts justified by stored connection/bus evidence, marks unknowns explicitly, and is rehearsed
on a restored database snapshot before applying to populated data. New discoveries still need
review; the migration is not permission to invent host software or automatically assign devices.

Typed topology reads and reviewed updates use the hardware API. Runtime telemetry remains
Pattern 2 through existing drivers/session ownership. Graph presentation must not create a
parallel transport or move telemetry through MCP. Extraction adapters reuse firmware/repo/KiCad
paths and normalize onboard observations. Their output is evidence, never hidden acceptance.

The present board with CH340 VID/PID has no USB serial. Its bridge identity cannot establish
board model or empty firmware. The session's serial-only automatic QA policy remains inactive
for it; any future flash needs a concrete manual approval using freshly resolved connection
identity. Never infer permission to flash motor-driver boards from the presence of a user.

The first delivered slice persists `hardware_brain` endpoint nodes and `hardware_bus` nodes
from accepted CONFIG evidence. `hardware_topology_member` selects a robot's projection;
`hardware_connected_to` expresses endpoint → bus → retained part connectivity. Neither grants
runtime ownership. Stable project/endpoint-scoped IDs let shared projections reuse entities.
Conflicting channels for one shared endpoint and multiple active addresses for one part on one
brain are rejected transactionally. The migration validates canonical CONFIG nodes/links before writes.
Reviewed host attribution is specified below. Onboard deployment uses the existing desktop
deployment boundary and explicit central confirmation. The initial provider requires an already
enrolled target with a configured companion service and pinned host identity; bare-target
provisioning remains unsupported. An immutable offline bundle, target version and artifact digest
are checked before install/start, and the expected companion handshake is required for success.
A local API reaches a person-approved robot computer over the user's own SSH agent and keys (see
Robot computers below). No cloud service opens SSH, and no fixture is evidence of a live
deployment. Bare-target companion deployment stays unsupported, and the companion route is
unchanged by P6. Unsupported kind/software/presence facts stay unknown.

From-scratch MCU wiring is a proposal graph node followed by explicit acceptance. Typed pin
declarations, visible schematic graph evidence and retained device-scoped probe observations
converge on a bounded input-only wiring plan. Provider-owned pin validation is separate from
shared graph/provenance logic. Accepted evidence never rewrites runtime CONFIG or permits
driver-board flashing. Preparation and central confirmation revalidate target and evidence;
unknown protocols remain unresolved rather than receiving invented register reads.

**SOLUSDEV-326 — the brain topology is a DAG derived from identity items.** A stored config
lists its brains (`identity: [BrainIdentity{kind, binding, via, protocol}]`). There is no separate
brain writer: `sync_topology` derives the brains from those items in the same transaction as
every robot config write. This matters because a sync soft-deletes every robot-tagged topology
edge it did not derive, and the read shows facts only for nodes this module manages. Each bound
item derives one `hardware_brain` with an id stable across its kind, and `brain_kind` comes from
the item: `mcu`, `onboard`, or none for a host-driven `host` item. A `via` item derives a
brain → brain `hardware_connected_to` edge. Bus nodes are per (brain, protocol). A part may sit
under two brains and a brain may be reached two ways (via a robot computer and through a reviewed
host). Reads refuse only cycles, and they merge evidence and reviewed host facts across a node's
parents. The navigator keeps a first-parent tree and draws every other parent as a cross-link.

A robot computer (P6) enters the graph only through its config item:
`topology.upsert_onboard_brain` writes or replaces the `onboard` item and lets the sync derive
the node. Only the "Trust and pin" card's connect adds an `ssh` item this way: every other
config write keeps or removes one, never adds one. Facts measured on the robot land on the node
and survive every resync while a robot holds the computer, because a sync merges its own facts
over the node's attrs. They leave the node when the computer is released (see Robot computers
below). These facts are the measured clock
`attrs.clock {offset_ms, jitter_ms, measured_at, method}` (measured at install) and `software`
(read at each survey). `clock_source` names
the brain whose clock stamps a part's data (device-timestamped drivers: the endpoint brain;
host-stamped: the host brain above it). Applying the offset at ingest belongs to the Live Bench.
A part shared by two brains carries each brain's `<device>/<address>` as `attrs.ref_aliases`, so
a real session resolves its telemetry from either brain. A part on one brain is unchanged.

Reviewed local-host attachment extends the foundation with one project/machine host and USB
bus, connected to existing controller endpoints. Proposal/confirmation uses the existing
project lock and hardware operation ledger. Caller-owned local source + exact live bridge
session + matching read-only local machine identity establishes this API's physical attachment;
a client-supplied machine ID alone does not. Software is an explicit graph-backed declaration,
not a claim that a process or shim is running. Shared host projections retain separate robot
association evidence. An attach is scoped to its endpoint (SOLUSDEV-326). The shared
robot → host and host → USB edges record every endpoint they serve, so a robot's second USB brain
joins the same host without erasing the first. CONFIG resync cannot erase valid reviewed host
edges or retain links to an obsolete controller binding. See the hardware API's local-host section for exact routes.

### SOLUSDEV-262 extraction evidence boundary

Source adapters normalize already-authorized parser results or project-scoped electrical graph
observations into bounded, immutable records with `bus`, `device`, `protocol`, `address`, and
optional `part_candidate`, plus source namespace and provenance. These are candidates, not graph
assignments. Preserve unknown fields, contradictory evidence, original pin/address text, and
source/entity references. Distinguish an empty successful extraction from unavailable or invalid
input. Deterministic normalization deduplicates exact evidence only within its source namespace.

The existing API hardware layer owns this internal model, consumed by the existing Live Bench
parser adapters. Firmware/config adapters reuse current parsers; schematic adapters consume the
existing component-to-net graph and its pin arrays; onboard adapters consume supplied recorded
observations. This boundary performs no filesystem acquisition, commands, device I/O, or graph
mutation. Local graph/source association alone never authorizes reading a path. Runtime use must
pass through an explicitly documented authorized proposal/confirmation path; topology GET remains
read-only and host attachment does not implicitly execute extraction.

### Authorized single-file extraction review

The existing native hardware-source picker grants one-file access, recorded privately per
account/project with a content digest. Extraction resolves only that opaque source reference
through LocalHardwareSources on the authenticated local runner. It never scans the parent
folder, follows a graph path, creates a temporary checkout, or executes selected code. Firmware
and structured-config parsers expose bounded byte entry points shared with existing readers.
Native paths are removed before candidates enter the response. Initial acquisition accepts the
existing JSON/YAML/TOML/Python formats; folder and C++ picker expansion are separate capabilities.

The proposal route is read-only and binds robot/brain scope, verified source bytes and canonical
evidence into a digest. A candidate review does not create operational CONFIG or grant device
access. Arbitrary extraction confirmation is deferred until explicit selections, names, retained
identity and non-operational evidence storage have a documented acceptance shape.

### Reviewed extraction application

Explicit selected evidence rows may be accepted through extraction/confirm, after the proposal
is recomputed under the project lock. This creates evidence-only graph nodes/relations connected
to the selected brain or enriches explicitly retained robot entity IDs. It is separate from
operational CONFIG and from the endpoint projection marker; CONFIG synchronization cannot delete
independently reviewed evidence. Candidate similarity grants no device ownership or runtime access.

### Presence preparation and execution

Presence preparation generates bounded source from an explicitly selected provider profile and
reviewed topology; it never modifies an existing firmware project. The vendor-owned compiler
adapter builds source plus bundled telemetry library in a private temporary directory with pinned
binary/profile arguments, timeout/output/size limits, and process cleanup on cancellation. Prepared
source and binary are immutable retained project artifacts, with SHA256 and target connection
snapshot. Preparation performs no upload or device writes. Supported initial sketches are a
heartbeat and an I2C/analog probe. Analog samples are raw observations, not evidence of attached
parts; absent I2C responses mean no responding devices, not proof every pin is unwired. Generated
command protocol accepts status queries only; it contains no actuation commands.

Execution must be a registered confirmation-required tool through the existing SOL gate; the
preview shows full generated source, profile, exact target identity, binary digest and erase warning.
Decision-time revalidation checks source/binary digests, selected connection identity and exclusive
ownership. A serialless target requires explicit manual profile selection and a fresh connection
snapshot; the automatic QA approver remains ineligible. Existing motor-driver boards are excluded
from this session's flash capability. A denied/stale card reaches no device; interrupted upload
reports unknown firmware state. There is no ungated production flash route or raw shell tool.

### Host I/O mirroring

A host-side adapter may publish completed observations through the existing authenticated
`POST /projects/{project_id}/bench/telemetry` route. One program owns each physical serial bus;
Solus does not open a second connection to observe an externally controlled robot. The generic
Python HTTP publisher validates LB-06 packets, queues bounded copies and sends bounded batches
on a background thread. HTTP runs outside the motor loop; slow, rejected or unavailable ingestion
drops telemetry and exposes counters, never changes commands or retries stale control samples.
Explicit URL, project, device identity, signal mapping, units and user access token are required.
No credential extraction, implicit authentication or control permission follows from ingestion.

The existing method shim observes explicitly selected completed synchronous calls without extra
reads or altered results. Alternatively, a controller submits copies immediately after its existing
reads. Measured position and commanded targets remain separate quantities. Raw encoder counts
use `encoder_count` with `tick`; normalized position uses its verified normalization unit. The
receiving graph resolves part identities through the existing project-scoped resolver. An
unconfirmed identity remains unresolved, even when visible in the device view.

Live Bench discovers recently ingested external device IDs separately from serial sessions;
server receipt time determines discovery expiry. Discovery does not fabricate sessions, take
ownership, or imply recording/control support. Source insertion still uses the existing reviewed
local-file diff for app tools; linking a folder is not permission to edit an external controller.
The older loopback UDP sink is a low-level library option, not a completed UDP/JSON-lines robot
onboarding flow; its receiver identity checks must not be weakened to impersonate USB devices.

Presence compilation/upload lives behind the plugin boundary: `plugins/arduino/presence_provider.py`
owns board profiles, compatible USB identities and protocol eligibility. `livebench.local` delegates
discovery through the plugin roster; shared graph orchestration does not name a board vendor.
Retained, CONFIG-authorized part identities can ground partial-map rediscovery by exact device
reference and bus address; only a unique canonical owner yields a suggestion. This preserves
partial mappings instead of treating additional unaccepted responders as conflicting identity.

## Robot computers over SSH (SOLUSDEV-326 P6)

A robot computer is a computer on the robot that a local API reaches over SSH. It is an onboard
brain. Only the owner of the local API's machine reaches one, and only after the person approves
its card, except that a computer already connected reconnects without a card. Once connected, it
stays reachable only while a live robot that member can see holds it. Hosted APIs do not run
this path.

- **The pin.** The computer is identified by its pinned host key, device ref `ssh:<fp>` (see
  [hardware config](../schemas/hardware-config.md)). Its pinned line lives in
  `~/.solus/ssh/known_hosts`, which the [local-state contract](../contracts/local-state.md)
  (`ssh/known_hosts`) specifies. A "Trust and pin" card writes that line. A changed key stops
  every call to that brain for good. The computer answering with the new key is a new identity:
  its own "Trust and pin" card pins it under a new brain id. The old brain stays, offline, with
  its facts, and the card shows both fingerprints when the address was last another brain's that
  the member sees. The host name is a label.
- **One key, one robot.** A host key the member already connected is that robot's computer. No
  other robot may claim it: two computers made from one disk image share host keys, and the key
  cannot tell them apart. `hardware.connect_host` accepts a `target` that names the robot
  holding it. It also accepts the call that connected it, sent again: a `new` target with that
  robot's name, at the computer's saved address and port, is that same computer, and after a
  refused login the call goes on to the "Your key was refused" card. Every other `target` is
  refused as a clone, a `new` one with that name at another address or port included: "That
  computer offers the host key of one you already connected (host_id `<brain id>`). A different
  computer made from the same image needs its own host keys before it can be connected. Nothing
  was changed. For that same computer, call again with its host_id and no target." Residual:
  with no `target`, a clone that answers a login is taken for the connected computer and moves
  its saved address. The answer says `moved_from`.
- **The relay agent.** To read files and find code, Solus installs one standard-library Python
  file, `~/.solus/agent/<sha256>.pyz`, on it (ADR-034, 2026-11-15 amendment). The survey, the
  restart and the probe do not use it. It runs as the SSH user over the SSH channel's stdio, with
  no root, no service and no open port. Solus starts it as `~/.solus/agent/<sha256>.pyz`, named
  from the home directory, so a login shell whose startup files change directory cannot make it
  name another file ([local-state contract](../contracts/local-state.md)). It checks its own
  digest before it answers. It also carries a serial port's bytes for a driver that runs on the
  laptop: an inspection's pings and reads, a Live Bench session's read requests, and the writes of
  ADR-043's four tools (as clarified 2026-11-23). It decides nothing about those bytes, except that
  it drops a write that reaches it more than 0.5 s after it was sent. Beyond that file, an approved
  card writes only what it names: a write card's file with its temporary and backup siblings
  (ADR-034 clarification, 2026-11-20).
  A survey of ROS items also makes one temporary directory on the computer and removes it (see
  below). (SOLUSDEV-330 P10) Live Bench's streamer, `~/.solus/stream/<sha256>.pyz`, is a second
  file with its own card (`bench.install_streamer`), under ADR-034's 2026-11-23 amendment
  ([local-state contract](../contracts/local-state.md), "On a robot computer: Live Bench's
  streamer"). The relay is the robot's code, so the laptop checks the shape and size of every reply.
  A file read (`fs_read`) must carry the SHA-256 of the bytes it returns. A folder stat
  (`fs_stat`) must say whether the folder is the login's home or holds it (`holds_home`), which
  a path pattern cannot tell. A reply that fails a check is the `protocol` outcome and ends the
  relay. The folder card refuses a folder that holds the home wherever the home lives, when it
  parks and again at approval, where it also checks that the computer and sign-in name are still
  the ones it showed.
- **The remote channel.** Relay requests share one long-lived `ssh` per computer, and each other
  call runs its own. Each runs `ssh` against the pinned key only, with the user's own agent and
  default keys. No password, passphrase or private key passes through Solus. ssh's own words
  never leave the local runner: a failed run becomes an outcome code and one fixed Solus sentence.
  What a failed run printed only chooses that wording. It is never proof about the server, whose
  own text ssh can print before the key exchange, so no failed run moves a computer.
  `auth_refused` is reported only for a line that starts `<user>@<host>: Permission denied (`,
  for the user and host the run was started with, before the first line that can carry text the
  server chose (`classify` in `livebench/src/livebench/deploy/ssh.py`). OpenSSH names the host
  in that line as the run gave it, in lower case, and it prints a disconnect text sent before
  the key exchange with its line breaks, so a forged verdict stands on a line of its own, after
  the line where the classifier cuts.
  Residual: at the runner's `LogLevel=ERROR` a refused offer prints nothing, so a computer that
  stops offering the pinned key's type reads as "Solus could not reach the robot computer over
  SSH.", not as a changed host key.
- **The login shell.** sshd starts every command in the account's login shell, whose startup
  files run first. What they print on stdout is not read as an answer: the survey reads only
  what follows its own marker lines, the relay's hello line carries the nonce of its launch, and
  the restart card's unit-state read takes only what follows the script's own marker line
  (`@@SOLUS state@@`), which the unit's journal lines cannot hold; the state line after it is
  always the script's own (`unknown` when `systemctl is-active` prints nothing).
- **One request at a time.** One lock per computer covers the relay's process and pipes. A call
  waits a bounded time for that lock. When the wait runs out it answers the `timeout` outcome
  and has sent nothing. Each host card tool declares its own timeout, above the local runner's
  worst case for the calls it makes, that wait included, so the registry's 30-second default never
  cuts off the answer for work the robot did. A port close that runs out of that wait is not
  dropped: the laptop side treats the port as closed at once, and the close is owed to the relay
  and sent ahead of the next request that gets the lock and waits for its reply. At teardown
  nothing is owed: the relay's process group is killed. Residual: a tool that does time out says
  only that it timed out, not that its change may have been applied.
- **Discovery connects to nothing.** `hardware.find_hosts` reads this machine: a local :22
  listener, complete ARP entries, the user's SSH config and any name SOL gave (the `name` of
  `find_hosts`). Its mDNS browse sends a multicast query on the local network. It lists the
  member's connected computers first, and only those a live robot the member can see still
  holds.
- **What is scanned without a card.** `hardware.connect_host` reads a search result's host key
  (one keyscan) without a card only where the search found it: at the port the search gave, and
  for an mDNS row only at the address it resolved to, and only when that address is private or
  CGNAT (100.64.0.0/10). Everything else parks a contact card first, and nothing contacts the
  computer until that card is approved: another `port`, an mDNS row with any other address (the
  card names the advertised name), and a name SOL gave. The card says which of the three it is,
  and a name SOL gave is that case whatever port is asked. Residual: the key scan of a locally
  found computer happens before its trust card.
- **Reconnecting.** A computer the member already connected reconnects without a card (a
  residual). Solus scans its key, then logs in with the pinned key and runs only `exit 0`. Its
  saved address or label moves only after that login succeeded at the new address. No failure
  moves it, a refused login included, and a failed login at another address is not remembered.
  The answer names the robot (`robot_id`) and, when the address moved, `moved_from`. When the
  last login at the saved address was refused, the next call parks a Problem card with the
  person's own command, which carries Solus's pin:
  `ssh-copy-id -o UserKnownHostsFile=~/.solus/ssh/known_hosts -o HostKeyAlias="<brain id>" -o StrictHostKeyChecking=yes -o CheckHostIP=no -o UpdateHostKeys=no -i ~/.ssh/<key>.pub -p <port> <user>@<address>`.
  With those options their own `ssh` checks the server against the pinned key before any
  password prompt. `CheckHostIP=no` and `UpdateHostKeys=no` are there so that it only reads
  Solus's pin file and adds no line to it. `<key>.pub` is the first of `id_ed25519.pub`,
  `id_ecdsa.pub` and `id_rsa.pub` the person has (`id_ed25519.pub` when none), and `<address>` is
  the saved one, never the search result's.
- **Connected only while a robot holds it.** A robot holds a computer through the `ssh` identity
  item of its configuration, which only the "Trust and pin" card's connect adds (see
  [hardware config](../schemas/hardware-config.md)). Three writes release the computer once no
  live robot holds it (`hardware/ssh_host_release.py`): deleting the robot, removing that item
  from its configuration, and deleting the robot's configuration entry itself (the `.solus`
  entry route or SOL's `delete_solus_entry`), since the `ssh` item goes with the entry. SOL's
  entry-delete card says so in a "Robot computer" row: the computer is disconnected. The
  release takes the connection facts off the brain node
  (`ssh`, `host_key`, `approved_folders`, `code`, `software`, `clock`), soft-deletes the
  `ros_node` and `ros_topic` entities its surveys recorded and retires their edges, and emits
  `hardware.host_released` `{brain_id, reason}`, with `reason` `robot_deleted` for the first and
  `identity_removed` for the other two. The event is the acting member's (whoever deleted the
  robot, wrote the configuration or deleted the entry), else that of the member who had connected
  the computer. There is no separate disconnect action. Any member who can edit the robot can do
  this, so once the robot is in the graph a teammate's delete or edit releases a computer another
  member connected. A computer nobody holds is "Robot computer not found" for every host
  operation and is not listed by `hardware.find_hosts`. Its pinned line stays in the file, but
  connecting it again takes the "Trust and pin" card. That connect starts from a clean record,
  even for the member who connected it before: no approved folder, code, software line, clock or
  survey row of the earlier connection survives. When the node still held any connection fact
  or survey row, the connect emits `hardware.host_released` with `reason` `identity_removed`, as
  the member who reconnects (see the hardware API's "Releasing a computer").
- **In the graph, the team sees the computer.** A survey's entities and the brain's facts take
  the robot's visibility: hidden while the robot is kept out of the graph, the team's once it is
  added. `hardware.set_in_graph`'s card says so with two rows: "ROS nodes and topics seen on its
  computer", with their count, and, when the robot is being added, "Robot computer": "Its
  address, sign-in name, host key, software versions, approved folders and the code found on it
  become visible to your team".
- **The survey.** `hardware.survey_host` runs one fixed, read-only script. It opens no device.
  With no `domain_id` the script sets no `ROS_DOMAIN_ID`, so the environment the survey's login
  starts with decides the domain (0 when it sets none): a domain exported only for interactive
  shells is not seen. The answer names the domain the survey looked at (`ros.domain`).
  `domain_id` (0 to 232) and `rmw` (`rmw_fastrtps_cpp`, `rmw_cyclonedds_cpp`, `rmw_connextdds` or
  `rmw_zenoh_cpp`) set the domain and the middleware for that survey. The services item lists
  the loaded units with their state, user units first: at most 200 per scope from the script,
  and 20 per scope in the answer. The restart card may then name any user unit the survey
  listed, whatever its state, and a system unit only while it is active. `ros2 node info` runs
  for the first 8 nodes only. A survey leaves out ROS's own two topics, `/rosout` and
  `/parameter_events`, as a topic and on every node: every ROS 2 graph has them, and they say
  nothing about the robot. A survey that asks for node info also runs the node list, which
  names every node.
- **What the survey leaves behind.** Nothing, by design (ADR-034, "Clarified 2026-11-21", and the
  [local-state contract](../contracts/local-state.md), "On a robot computer"). For the ROS
  items, ROS's log files go to one temporary directory (`mktemp -d`), which the script removes
  when it ends, also on HUP, INT, PIPE and TERM. If that directory cannot be made, the ROS items
  report nothing. Residue is still possible: a script killed outright (SIGKILL, power
  loss) leaves the directory, and the ROS middleware can leave shared-memory files under
  `/dev/shm`.
- **The survey's writer.** `ssh_host_survey.record_survey` writes a software line on the brain,
  and `ros_node` / `ros_topic` entities and `publishes` / `subscribes` edges owned by that robot,
  visible as the robot is. A generated node name gets no entity, so relaunches do not fill the
  brain's slots: `launch_ros_<digits>`, `transform_listener_impl_<hex>`,
  `static_transform_publisher_<16 characters>`, `rqt_gui_py_node_<digits>` and
  `rqt_gui_cpp_node_<digits>`, matched on the last part of the name. The caps count live rows
  only: 1024 entities and 2048 edges per brain, 1024 edges per survey. A name or edge left out
  at a cap is counted in `dropped`, in the answer and in the `hardware.host_surveyed` event. A
  survey deletes nothing: a node not listed now keeps its entity with an older `last_seen_at`.
  A soft-deleted row the robot names again is revived as a fresh record. Only a release
  soft-deletes survey rows today: no route and no SOL tool deletes one, so only a release frees
  a brain's slots. Residual: survey edges mean "ever seen",
  and a stale live edge is not retired automatically. A survey confirms only the code-declared
  edges of the code the computer reported (`hardware.find_host_code`). A hidden robot confirms
  nothing. The laptop's own `code.ros2_*` listings confirm project-wide, so "seen live" can come
  from another machine's ROS graph.
- **The code record.** `hardware.find_host_code` merges each scan into the brain's `code`, at
  most 64 rows. The scan replaces the stored repository and workspace rows under the roots it
  scanned, and every stored unit and process row. Rows under other roots stay while their folder
  is still approved, so a narrower scan keeps the other folders' code. A row whose remote,
  branch, commit or dirty flag does not validate keeps that field empty. A bad path or kind, or a
  token-shaped remote, drops the row. Past 64 rows the scan's rows stay and the kept rows give
  way, the later ones first, uncounted.
- **Devices behind a robot computer.** `hardware.list_devices` and `hardware.inspect_device` take
  a `host_id`. `hardware.add_parts` takes the computer from its inspection. They read the robot's
  devices through the same relay. They never touch the laptop's device memory: "Not now" on a
  card about such a device dismisses nothing on this machine and emits no
  `hardware.device_dismissed`, and there is no dismissal memory per robot computer. No database
  connection is held while Solus waits on the robot: the gate reads and lets go, and the owner
  gate runs again before anything is recorded. A device with a USB serial is `usb:<serial>`,
  which is global, so a robot-chosen serial can equal a laptop device's (a residual). A
  serial-less device is `usb:port-<8 hex of the brain id>.<location>`. An added device's
  identity item gets `via = ssh:<fp>`, so the topology draws brain → brain.
  `hardware.add_connection` refuses a remote inspection. The relay agent is needed for these
  device tools on a computer, and for the folder card, the file reads and writes and the code
  reads.
- **What approved commands can still reach.** A file read reaches only files under an approved
  folder. `hardware.find_host_code` also reports repositories found from the `WorkingDirectory` of
  systemd units and from the working directory of the SSH user's processes, outside those
  folders, and `hardware.survey_host` reads system facts. A write reaches only the file its card
  shows. A restart runs only `systemctl --user restart` on a user unit the last survey listed,
  whatever its state, so a failed unit can be restarted after a new survey. The card says
  "restart" for a unit that is not running too, which `systemctl` then starts. A system unit is
  never run by Solus: the person runs the shown `sudo` line. The relay opens a serial port only
  for a device the API asks it to open. Residual: an approved command can still reach a robot.
  The code tools refuse `ssh`, `scp`, `sftp` and the `ssh-*` programs, but still run `rsync`,
  `telnet`, `mosh`, `sshfs`, `sshpass`, `autossh`, `slogin`, `dbclient` and `plink` behind a card
  with network and remote badges. `sshpass` and `autossh` can wrap `ssh` and are not refused
  (user decision 2026-11-21). Only a password typed on the command line
  (`sshpass -p <password>`) is refused before a card, because a card cannot show it.

## Servo buses (SOLUSDEV-326 P7)

Planned 2026-11-21 (SOLUSDEV-326 P7, ADR-043 as clarified). Solus writes to a servo bus only
through carded tools in the local API on the person's own machine. The tools, their arguments and
refusals are in [the route plan](../api/hardware.md), "Servo buses and guided steps".

**Bus commands (SOLUSDEV-326 P7).** A driver plugin may carry two optional class attributes, read
with `getattr` like `requires_packages`: `bus_ops`, a callable `(channel, params) -> BusOps` that
opens bus commands on a channel the serial owner gave it, and `bus_rules`, its static allowlist
(field → rule: memory area, allowed values, the check that must pass first, and the sentence the
card shows). A driver without them cannot be written to. `livebench/hardware/bus_ops.py`
(vendor-free) defines `BusOps`, `FieldRule` and the wire shapes the API reads. `hardware/driver.py`
does not change.

- **One write executor.** Every write, from any tool, runs the same order: read the model at that
  ID; check the field's precondition; unlock the memory (EEPROM fields only); write; read the
  value back (for an ID: the new ID answers and the old one is silent); lock the memory again and
  read the lock back. A value already there is skipped. Nothing is retried. Each reply is
  classed `clean`, `error_flagged`, `garbled` or `silent`. A write is verified only by its read
  back, never by an acknowledgement alone. A refused write wrote nothing; an uncertain one says
  what may have changed.
- **A bus handle** (`BusHandle`) is what the guided runtime and the card tools hold: checks,
  recordings, writes and the computed calibration, over one open bus. It is opened off the event
  loop through the serial owner, with purpose `bus_operation`, and closed exactly once.
- **The hold.** The serial owner refuses the bus when anything else holds the adapter: a Live
  Bench session (the person's own included), an inspection, an upload or a chip read. Its busy
  words for a guided operation are "a guided hardware step is using it". Writing between the reads
  of the caller's own live session is P8's motion port (see "Motion (SOLUSDEV-326 P8)" below).
- **The guided runtime** is two layers. `hardware/guided.py` and `hardware/guided_plan.py` hold no
  database and no cards: the plan's rules, the running operations in memory (one per person, one
  per adapter), the poll loop that runs the current step's check (every second, `joint_moved`
  every 0.1 s; it never writes), and one timer that ends an operation past its step row's TTL or
  60 minutes after approval. The card layer (`agent/tools/hardware_guided*.py`) parks each step
  as a confirmation row, writes the end turns, and expires orphaned step rows at API start. API
  shutdown ends every operation and frees every adapter. One local API process holds the
  operations; a multi-worker API would need them elsewhere.
  As built (2026-11-22): a Stop frees the adapter at once. The "arm is now limp" line shows on a
  Stop press when a torque-off write ran (`1b72b459`), and the Stop's decision summary counts the
  steps that wrote. The step deadline is still soft: a timed-out write thread holds the handle's
  lock until the 50 ms bus timeout returns (open; docs/api/hardware.md, Residuals).
- **Calibration is computed in software.** Solus records the middle reading and the range by hand,
  computes each joint's homing offset and range, and writes them through the executor. It does
  not use LeRobot-style reset writes. A joint whose readings wrap is saved as a full turn.
- **Cameras on this computer** (Q12 = A). Solus lists cameras from the system's device list
  (`/sys/class/video4linux`) through `livebench/hardware/cameras.py`. It never opens a camera node
  and reads no frame or format. A camera is a `usb_video` identity
  ([hardware config](../schemas/hardware-config.md), "Cameras on this computer").
- **Behind a robot computer (SOLUSDEV-330 P12).** Two owners hold the port: the computer's own
  `SerialOwner` on the laptop (`RemoteHost.owner`) and the relay's flock on the robot; `busy` and
  `ebusy` read as the relay's busy sentence. The tools open through
  `livebench/stream/routed_bus.py`, which hands `bus_hold.open_bus` the computer's drivers and
  lister and a guarded channel (the quiet probe, the 256-byte bound, the stray-byte refusal); the
  gate's routed half is `solus_api/livebench/robot_link/bus_route.py`.

## Motion (SOLUSDEV-326 P8)

As built 2026-11-22 (SOLUSDEV-326 P8, fixtures only; the P8-T0 plan with the fix rounds). Solus moves a real arm only through `hardware.run_routine`
(approval card) and the server-driven running row. The tool's arguments, refusals, end reasons and
caps are in [the route plan](../api/hardware.md), "Motion routines (SOLUSDEV-326 P8)". Nothing here
is built on hardware before P10.

Five pieces, each one seam:

- **The motion port.** A driver's packet source shares its bus and one lock with the motion ops
  (`FeetechMotionOps`, over the session's lock; the sweep and every motion call never interleave a
  frame). The source registers its ops in `MOTION_PORTS` by `device_ref`, and unregisters them (and
  closes the ops) at `aclose` or on an OS error. `port_for(device_ref, project, user)` hands them out
  only to the holder of the serial owner's port that is the caller's own `session` claim (same project,
  same user), and never while the port is paused. A newer registration closes the older one. The
  serial owner gains one read-only accessor, `holder(device_ref)`, and nothing else changes.
  `livebench/src/livebench/hardware/motion.py` (vendor-free) defines the protocols, the wire shapes and
  the registry; the Feetech driver implements them.
- **The planner.** Vendor-free and pure. It takes the caps from `recognition/active.py` (the existing
  `MAX_MAGNITUDE` and `MAX_DURATION_SECONDS`, plus the new constants listed in the route plan), clamps
  to config limits and the calibrated range minus the margin, and records which bound won for each
  joint. `propose_motion` builds the preview: the same `ToolConfirmationEvent` shape the existing
  active-identification path uses, with a `RoutinePlan` branch that returns the tool
  `hardware.run_routine` and the summary and rows the card shows. `run_active_identification` is
  unchanged.
- **The driver loop.** A thread that runs the prepare sequence, then writes goal positions at 10 Hz,
  each read back and never retried, and then holds. It checks the stop flag, the gap (no fresh sweep
  in `GAP_S`), tracking (`TRACKING_FRACTION` of the span for `TRACKING_S`), and the duration (plus its
  own timer). `stop(reason)` is idempotent and thread-safe. A late tick is a gap, never a catch-up.
  `hold()` takes one fresh present read (the sweep only if that read fails, and then it says so),
  writes it as the goal and reads it back; torque stays on. A late tick is a gap, and a trajectory
  segment is checked against the config's `velocity_max` as well as the cap.
- **The API routine registry.** `hardware/routines.py` is DB-free: it holds the running routines in
  memory (one per person and per adapter), polls their status, runs a timer past `duration_s` plus
  10 s, and `end_all` ends every one at shutdown, joining each handle. A routine's end calls its
  `on_end` exactly once. It never imports `livebench`; errors are told apart by shape.
- **The card layer.** `agent/tools/hardware_routine*.py` parks the approval (`RunRoutine`, a
  `BusCard`: it stamps the shown plan at park and re-derives at approval) and the running row
  (`hardware.routine_running`, server-driven, settled by the server at the end). It writes the outcome
  turn, resumes SOL once the routine ended, and emits the two events. Expired running rows are
  expired at API start. The model never supplies a bound, a servo id or a tick.
- **The on_raised fan-out.** The findings evaluator's `on_raised` hook takes one callable. P8 keeps
  it as one: `RAISED` (a module singleton in the findings path) fans each raised finding's id and
  severity out to every listener. The narrator is still wired (`narrator.bound(view)`), and the
  routine registry adds a listener per started routine. A listener that raises does not stop the
  others. Info findings are ignored; a warning or critical one stops the routine (`finding`).
- **The bus exclusion (fix round 2).** A routine holds the adapter for its whole life. Every other
  bus user takes the adapter through `ROUTINES.hold_bus(device_ref)`, synchronously before its first
  await, and is refused while a routine holds it ("A routine is moving this arm: press Stop first. Nothing was
  written."). A routine reservation counts from before its thread
  starts, so a bus user that arrives in that window is refused, and a thread that fails to start
  releases its claim. `by_run` covers reservations too, so
  a Run's Stop stops a routine that has been admitted but not yet started.
- **Behind a robot computer (SOLUSDEV-330 P12).** A relayed servo session asks a frame gate before
  every send: its driver's `listen_frames` passes read requests, and only while a routine's permit
  is live (`grant_motion`, expiring at the duration plus 12 s, revoked when the runner ends) does
  `motion_frames` pass that routine's goal and hold writes to its own motors; any other frame never
  reaches the port and ends the device. A routine there is admitted only when its measured fit
  holds, `J × (w95 + r95) + 1.2 × N × r95 + others_ms ≤ 80 ms` over the session's last 64 read-class
  and write-class exchange times (w95 = r95 until the session has 64 writes), and its prepare fits
  too (`J × (18 × 2 × r95 + 5 × max(w95, 2 × r95)) ≤ 500 ms`: the most exchanges one joint's
  prepare makes, 22 with torque off and 23 with torque already on (18 reads, 5 writes), each under
  a change step and so two relay round trips, its input reset's settle and its own reply, where a
  sweep read, which r95 measures, is one; the gate times a change-step write from before its
  settle, so a measured w95 already holds it and the settle is counted once; within the stream
  gap. As built, in the fresh state the bound can sit 1 to 4 ms under the measured prepare, and for
  about 2 s after a routine r95 reads high, so a fit run then may refuse, never admit unsafely);
  fewer than 64 reads are refused as still measuring. At its start Solus checks the fit again, the slowest of 8
  pings (at most 100 ms) and a quiet bus, then grants the permit and starts the runner on the
  computer's own serial owner (`livebench/stream/routed_motion.py`). The runner ends `slow_link`
  (routed only) when a tick starts, or a goal returns, more than 0.25 s late; a bus on this
  computer never ends `slow_link`.

**Ordering at shutdown.** `_guided_lifecycle` (in `main.py`) ends every routine (`end_all("restart")`)
before `bench_sessions.aclose_all`, so each routine's hold is written while the adapter is still
open (LIFO).

**Who may move, in the architecture.** A routine is reachable only through a session the caller
holds on this machine. The motion port is never handed to another member, and a robot computer's
device is refused by the bus gate before any port is looked up.

**Shared with Live Bench (SOLUSDEV-330).** `agent/prompt.py` and `livebench/sessions.py` are not
edited by P8. The one Live Bench touch is the `SerialOwner.holder` accessor (above).

## Boards from a design (P9)

Planned 2026-11-22 (SOLUSDEV-326 P9-T0); as built at the P9 closing (SOLUSDEV-326 P9-T11). Authority:
ADR-043 (P9 clause), the route plan in `docs/api/hardware.md` ("A board the user designed (SOLUSDEV-326
P9)"), and the B4 wireflow. Fixtures only; model calls are zero.

The seams, from the graph inward:

- **Pure reader and pure compare** `hardware/board_design.py`. Graph in, rows out (ADR-003). It reads
  the KiCad nodes already in the graph (components with `libsource`, nets, `connected_to` edges with
  `pin_function`) and returns the board view: pins per net with their far ends, the expected parts,
  the design limits, and the firmware compare (`compare_firmware`: checked, mismatches, unknown). It
  writes nothing and calls no model. Its reading runs under a deadline it is given (`AnalysisTimeout`).
- **MCU predicate** in `hardware/library.py` (`programmable_chip_clause`, `is_programmable_chip`). The
  rule is shared with `hardware/expected_parts.py`, whose SQL calls the same clause.
- **Board service** `hardware/boards.py` (`BoardService`). The one place that reads the board under the
  caller's own visibility predicate, runs the firmware check through the optional livebench extractor,
  raises `board.firmware_mismatch` (through `raise_finding`), resolves findings a later clean check
  covers, and stores `attrs.firmware_check` on the board part. The two read tools and the route call it.
  It also owns the bounded analysis: a dedicated two-worker pool, one reading per team and two in all,
  a 5 s deadline and a 429 at once when busy (see the route plan's "Reading limits").
- **Writes** `hardware/board_writes.py` (`add_board`). The board part, its planned parts, the `contains`
  edges (`write_edge`), the limits and the device binding. Called only from the card's approval.
- **Route** `GET /projects/{project_id}/hardware/boards/{part_id}` in `hardware/expected_router.py`
  (already mounted, no `main.py` edit). It reads through `BoardService.board` only.
- **Tools and card.** `hardware.board_pin_map` and `hardware.check_firmware_against_board` are reads in
  `agent/tools/hardware_board.py` (ungated, not registered behind the bus opt-in; part of the shared
  hardware reads). `hardware.add_board` is the card `AddBoard` in `agent/tools/hardware_board_card.py`,
  registered in `HARDWARE_CARDS` (`agent/tools/hardware_card_registry.py`) after `hardware.run_routine`,
  before `hardware.port_busy` and the five host cards.
- **The busy-port card (SOLUSDEV-326 FU-E).** `hardware.port_busy` is the card `PortBusy` in
  `agent/tools/hardware_busy_card.py`, in `HARDWARE_CARDS` before the five host cards. Its only
  argument is `device_ref`. `hardware.inspect_device` that meets `device_busy` remembers the
  DeviceBusyError sentence per member, project and device, and tells the model to call it; with no
  remembered sentence the card is refused and parks nothing. It parks a Solus-authored Problem card,
  "This port is busy", whose body is that sentence. "Try again" listens again through
  `inspect_device` (local path only, not `host_id`) without approving a restart; a still-busy port
  is remembered afresh and the model parks a fresh card on its next call. A listen that would
  restart a running board is not approved by Try again: `inspect_device` refuses it `unauthorized`,
  and the model must call `inspect_device` again so the restart card can park. "Not now" dismisses it.
- **Inspection's board match.** `hardware/inspections.py` (`match_board`) gives `board_match` and
  `board_candidates` from the inspected USB family headline and the visible programmable chips of that
  family, plus the devices on this computer with the same headline. The USB table
  (`livebench/definitions/usb_boards.py`) gains the two STM32 ids (`0483:5740`, `0483:DF11`).
- **Local sources.** `hardware/local_sources.py` reads the firmware formats (`.ino`, `.c`, `.cc`, `.cpp`,
  `.h`, `.hpp` are added to the existing list) and returns the file's base name with the content. The
  desktop's folder picker (`apps/desktop/src/main/hardwareSources.ts`) authorizes the same extensions.
- **Extractor additions** in `livebench/src/livebench/recognition/firmware.py`: pin constants whose value
  is an STM32 pin (kind `pin_constant`), `CAN.begin(<integer literal>)` (kind `bus_bitrate`), and numeric
  `*GAIN*` constants (kind `gain_constant`). Names are clipped to one short line before they leave the
  module.
- **Desktop.** B4 is `features/graph/sidebar/BoardBrainPanel.tsx`, drawn by `NodeSidebar.tsx` for a board
  part and fed by `useBoardBrain.ts` (the route through the typed client). The "brain" badge comes from
  `features/graph/navigation/cardBadge.ts`.

Why the board is a part and not a connector node: a KiCad connector node's attributes are rewritten
on every re-sync, so an `attrs.design` placed there would be wiped. A `PART` owned by Solus
(provenance `sol`) survives re-sync, and its brain is a config field, not an attribute. The board
part is named after the KiCad project, so a second KiCad project makes a second board part.

Planned parts are hung off the board part by a live manual `contains` edge (the relation the robot
uses for its own parts). They are never `same_as` a schematic component: a planned motor is not the
connector it was expected from.

Card flow: `add_board` parks a card, and nothing is written until the person approves. The approval
re-reads the design under the project lock and refuses with the card's words when the design or its
source changed since the card was shown. The inspection variant binds the device after the board exists.

Contract changes: none. The event names (`hardware.board_added`, `hardware.firmware_checked`,
`hardware.board_matched`) are not enumerated in `packages/contracts/` (checked at P9-T0), so no tier-2
change was needed.
