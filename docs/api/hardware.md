# Hardware ownership and onboarding route plan

**Last updated:** 2026-11-22 (SOLUSDEV-326 P7 closing fact-check: servo buses and guided steps as built; P6 robot computers over SSH: the nine host tools, holding and releasing a computer, the config writer's `ssh` rule (§2), host_id on devices (add_parts takes its computer from the inspection), the §262 amendment; SOLUSDEV-326 brain list; hardware not yet in the graph, §1a; device memory, "Not now", a declined device offer and `GET /expected`, and the plug-in inspection, §4; one session opener, §6). **Status:** integrated SOLUSDEV-251/252/250 route plan for
SOLUSDEV-260. Explicitly labeled SOLUSDEV-253/256 sections remain approved future design,
not a claim that observation routes or the full two-screen redesign have shipped.
**Authority:** ADR-034 amendment 2026-09-07, ADR-025/027/012/031;
[architecture](../architecture/hardware-onboarding.md),
[wireflow](../wireflows/hardware-onboarding.md), [storage](../schemas/hardware-config.md).
Project `.solus`: [solus.md](solus.md); robots/layout: [workspace.md](workspace.md).

Paths below are under `/api/v1/projects/{project_id}/hardware` unless stated otherwise. Use
centralized `ProjectCtx`; non-members receive 404, unauthenticated requests 401, writes by a
viewer/share-only user 403. Every referenced entity/config/parent/source must belong to this
project and be live where required. Unknown request fields return 422. Writes emit structured
events after their transaction commits; provider-owned identity, attributes and containment
cannot be changed through these routes.

## 1. Per-entity ownership and creation (SOLUSDEV-251)

A robot or part belongs to its project. A part can be unassigned. The optional parent is a live
manual Physical Robot root, which contains the part directly (SOLUSDEV-326). **Ownership rule:**
a part is owned when one live manual (source-less) `contains` edge runs from a live manual
`physical_robot` root to it; every ownership read uses this one rule. A manual part also
records its robot in `attrs.robot_id`; provider facts are never rewritten. Robot category
nodes are retired (migration a32600000001) and are never a parent: a category id is 404. Parent
assignment changes manual `contains` edges only. It does not move provider containment,
transfer a transport, or change graph/configuration IDs. Arbitrary ownership nesting is
outside this cycle.

| Method | Path                                              | Request / result                                                      |
| ------ | ------------------------------------------------- | --------------------------------------------------------------------- |
| POST   | `/entities`                                       | Create one robot or part atomically with optional configuration; 201. |
| GET    | `/entities/{entity_id}/config`                    | Read configuration without creating it; 200, including absence.       |
| PUT    | `/entities/{entity_id}/config`                    | Versioned full replacement or first configuration; 200.               |
| PATCH  | `/parts/{part_id}/parent`                         | Atomic attach, reassign or detach; 200.                               |
| GET    | `/parts?ownership=unassigned\|all&limit=&cursor=` | Project-visible eligible parts and their current ownership; 200.      |

`POST /entities` requires `Idempotency-Key: <UUID>` and this strict body:

```text
{
  kind: "robot" | "part",
  name: string,
  parent_id?: UUID | null,
  config?: ConfigDraft | null
}
```

Names are trimmed, nonblank and at most 512 characters. There is no project-name, model-name or
library-name default. A robot cannot have a parent through this route. A part may omit
`parent_id` and remain unassigned; with a robot `parent_id` the robot contains it. No hardware
body takes a `category` (SOLUSDEV-326 P2 removed the field P1 accepted and ignored): one is an
unknown field, 422. `ConfigDraft` has the v2 fields with `entity_id` omitted (unknown if
supplied); the server allocates the UUID and adds it before full v2 validation. `component`
may be omitted/null.

The response is `{entity: Entity, config_entry_id: UUID|null, config_version: integer,
parent_id: UUID|null, ownership_version: integer}`. No config yields null/0. A robot creates its
root only. A part creates no robot root.
`ownership_version` is the entity's existing integer version, incremented on ownership changes;
concurrent entity edits therefore invalidate a stale assignment as well.

Creation and reviewed confirmation use an operation record scoped to `(project_id, user_id,
idempotency_key)`. The digest covers operation type, route target, normalized validated payload
and relevant reviewed revision. Repeating the same request returns the originally saved IDs
and response (201 for creation); a different payload under the same key is 409
`idempotency_conflict`. Lock/unique enforcement prevents duplicate first submissions. Records
expire after 24 hours; clients retain the saved IDs and use connection retry after success,
not creation replay after expiration. The record and graph/config writes commit in one
transaction; failed validation or rollback leaves neither a success record nor partial nodes.
The same key in another authorized account/project is independent. Do not reuse billing tables.
The creation digest still covers the retired field as `category: null`, so a key minted before
SOLUSDEV-326 P2 by a body without one replays rather than conflicting.

## 1a. Hardware not yet in the graph (SOLUSDEV-326)

Hardware SOL onboards may stay out of the workspace graph until its onboarder adds it. Two attrs
say so (no column): `in_graph: false` (absent means in the graph) and `onboarded_by: <user id>`.
They sit on the robot root, the manual (source-less) parts it contains, the topology nodes
derived for it alone (its brains and buses, its accepted evidence nodes) and the config nodes of
all of these, and on the ROS nodes and topics a survey of its robot computer recorded (§4, "Robot
computers over SSH"). A manual part no robot contains carries its own. The reviewed host brain and
bus, shared by every robot on that machine, never carry them; neither do connector-owned entities.

**Who sees it.** Hardware out of the graph is visible to its onboarder only. Every read made in
a person's scope applies this rule through the read scope's viewer
(`GraphReadScope.viewer_id`, set for every request and SOL turn). That covers entities,
relations, subgraphs and the canvas snapshot; search, including a `.solus` CONFIG entry whose
configured entity is hidden; and SOL's context: neighborhood, anchors, retrieval (its semantic
cache is keyed by viewer), telemetry (the `get_telemetry` tool and the context's telemetry
section leave out a hidden entity's signals) and the project card, which lists a hidden robot on
its onboarder's card only. It covers Live Bench: focus and stream frames, and the project-wide
routes — `/bench/sessions` leaves out a session whose root or any part it resolved is hidden,
and a raw device session for anyone but its opener (its detail, stop and checks are 404;
[bench-sessions §6](bench-sessions.md), SOLUSDEV-330 P1), `/bench/recent/{entity_id}` is 404, and `/bench/summary`, `/bench/telemetry-devices`,
`/bench/events` and `/bench/device-recent` leave out what lands on a hidden entity (and an
unresolved device is its session owner's alone). `/bench/part-views` (SOLUSDEV-330 P2,
[bench-sessions §13](bench-sessions.md)) follows the same viewer rule: a hidden part has no row,
and a visible part of a hidden robot names no robot. A bench
run is seen by whoever sees every root of what it recorded (its robot or lone part, the root
each recorded session states and the root of every part a session resolved): `/bench/runs`
leaves out a hidden robot's run, every route
naming one (detail, compare, findings, narrate, baseline, pin, stop) and SOL's `get_run` are 404,
the run's saved manifest is the 404 of an unknown artifact (`/artifacts/{id}` and its
`/content`), and the `.solus` document its finished run was filed as is left out of `.solus` and
search. A run the reader may see is read without the parts hidden from them: the part, its
snapshots, findings and packets, and the rows of the robot's recorded configuration that wired
it, are left out of the detail, findings, narrate and compare
routes and of SOL's run tools, by one shared loader
([bench-runs](bench-runs.md), "Per viewer"). The saved manifest of such a run cannot be
filtered, so it is the same 404 on `/artifacts/{id}` and its `/content` for a reader the loader
would leave anything out for; they read the run through the run routes. In a recording of a
real session whose record says so (`real_sessions`), the packets of a device that resolved to
no part are the recorder's alone, in the run and in its saved manifest. A recording of
simulated sessions only, a simulator routine's run, an import (`POST /runs/import`), and a
recording saved before records stated `real_sessions` are not filtered this way: everyone who may
read the run reads those packets and its saved manifest ([bench-runs](bench-runs.md), "Per
viewer"); a recording opened from a file (SOLUSDEV-330 P6) is filtered like a real session's
(`real=True`): its unmapped channels are its importer's alone ([bench-runs](bench-runs.md),
"Recordings from a file"). A test in `.solus` names parts by id only; a teammate reads its name,
rule ids and part ids, never a hidden part's name.
A presence plan is seen by whoever sees its robot in the same way:
the plan, a wiring proposal and the two `.solus` documents the plan was filed as are left out of
the entity lists, `.solus` and search, the plan is 404 by id, and its source and binary are the
404 of an unknown artifact (`/artifacts/{id}`, its `/content`, and SOL's document reads). Filing
a manifest, source or binary that is that 404 for the caller, by id
(`POST …/solus/{section}/entries`), is that 404 too and writes nothing. A copy anyone who sees it files that way is as visible as the run or plan: its
`document` node takes the owner's visibility keys when filed and moves with the robot on
Add/Remove from graph, so a teammate neither lists, searches nor deletes a copy of what is hidden
from them. A run's saved manifest that is only withheld from a reader (the run is theirs to read,
but the loader would leave something out for them) is filed only by a reader it is not withheld
from, such as its recorder: the copy is listed
by name and size to everyone who sees the run, but a reader it is withheld from gets the 404 of
an unknown entry when reading or deleting it, so their delete removes nothing. Whoever deletes a
copy removes only the entry, its node and its edges: the manifest, source or binary has an owner,
so its row and bytes stay, and the run or plan still reads it ([solus](solus.md) §5). A run's own files
(a full-rate segment, a sensor or video file) are never filed by id: that is the 404 of an
unknown artifact for every member, its recorder included. An upload filed into `.solus` is no
import's sensor file: an import naming one is the 404 of an unknown sensor, and the upload and
its entry stay as they were. A flash writes its status onto the plan as it stands, so a Remove from graph
during the upload keeps the plan hidden. And it
covers the hardware reads (`/parts`, `/unassigned`,
`/robots/{id}/topology` and its nodes, `/robots/{id}/config`, `/entities/{id}/config`,
`/suggestions`) and the BOM widget (`/widgets/bom/rows` and `export.csv`; an edit is an overlay
every
member reads, so a row only hardware out of the graph holds is 409 to edit, and a delete names
only a row in the caller's view). The stored
`constraints/budgets` entry is every member's, so its mass and cost lines count only hardware in
the graph, whoever's change triggered the recompute. For anyone else, a hidden robot or part is a
404 on the hardware and entity
routes that name it, in the path or in the body (an attach's `entity_ids`, a config's bus-map
`part_entity_id`), and as a bench focus, read or write, exactly like an unknown id. A robot's
topology leaves out a node the reader cannot see. A config names only parts everyone who can see
it can see, so no config read needs a filter. The writers hold that: a part out of the graph that
its onboarder wires into hardware in the graph joins the graph with the write (it keeps its
onboarder; one `hardware.added_to_graph` per part), and so does what its own config wires, all the
way down. Only the part's onboarder can make it join, whatever the read scope. Wired into
hardware out of the graph, it must have that hardware's onboarder. Anything else is 409
`conflict` naming no part ("This wires hardware a teammate hasn't added to the graph yet. Ask
them to add it to the graph first."), reachable only in the system view. And
hardware stays in the graph while a config someone else can see names one of its parts (`PUT
…/graph` below). The driver input a session opens with is never filtered. A connector's part never
carries the
keys, but the hidden robot that contains one is still its onboarder's: for anyone else `/parts`
lists that part with `parent_id: null`, and changing its parent is 404 (never a 409 that names
the robot). A suggestion whose robot the caller cannot see is left out of the list and of the
device and CAD propose responses, and deciding it is 404.
The onboarder sees their hardware everywhere except on the Workspace canvas
([workspace-navigation](../architecture/workspace-navigation.md)).

(SOLUSDEV-330 P10) A robot computer's streams follow the same rule as its other hardware
([bench-sessions §17](bench-sessions.md)).

**What keeps working.** Telemetry resolution never filters by viewer, and its cache is not keyed
by one. A bench session's pump, tap and window evaluator run in the system view, whoever started
the session, and so do a run capture's checkpoints. Findings, runs and Live Bench sessions
keep working on hidden hardware. Accepted residue: findings and activity rows about hidden parts
stay readable by teammates; hardware stays hidden if its onboarder leaves the project (no admin
restore path); a refusal to take a part out can tell its onboarder that a teammate's
hardware out of the graph is wired to it, never which; and a hidden run's sensor files (the
artifacts its manifest references) stay readable by id to members, though their ids reach only
the uploader and the hidden manifest.

**Who writes the keys.** Solus alone. The creators that onboarding uses take them from Solus
callers, never from a request body; the default is in the graph with no onboarder. A part
created on a robot (a sourcing candidate selected into it included) takes the robot's keys. An
existing part attached to or moved onto a robot in the graph keeps its own onboarder, never the
robot's, so putting a teammate's part on your robot never makes it yours; if it was out of the
graph it joins, with what its config wires. On a robot out of the graph it takes the robot's
keys, which hides it: only the part's own onboarder may do that, and never while a config
someone else can see names it: 409
`conflict` saying what to do ("Add <robot> to the graph first, then put <part> on it.", or
"Remove it from <robot>'s wiring first."), before anything is written. A part out of the graph
wired into hardware in the graph joins the graph (above). A config node takes its subject's,
and `sync_topology` stamps the robot's own nodes. A bench run takes, at every save, the keys of
the first of its roots that is out of the graph (its subject's root first), else its subject
root's; a run that recorded a raw device session beside other sessions is its opener's alone
(bench-runs.md, "Per viewer"). So does the `.solus` document a
finished run is filed as. A part's own runs (recorded while no robot contained it) and their
filed documents follow the part wherever its keys are stamped: put on a robot out of the graph
they hide with it, joining the graph on a robot in the graph they join with it, and they move
with its robot when the robot is added or removed (SOLUSDEV-330 P1). A part taken off a robot
keeps what it had. The generic routes
(`POST`/`PATCH /entities`, `POST /hardware/entities`) refuse `in_graph`/`onboarded_by` as
unknown fields (422). A connector sync keeps them, and a connector's own properties can neither
set nor clear them.

| Method | Path                          | Request / result                                                    |
| ------ | ----------------------------- | ------------------------------------------------------------------- |
| PUT    | `/entities/{entity_id}/graph` | `{in_graph: boolean}` → `{entity: Entity, in_graph, updated}`; 200. |

The body is strict (a non-boolean or an unknown field is 422). The route needs the member role
(a viewer gets 403) and a verified email (403); a non-member gets 404. The entity must be
visible to the caller, else 404. It must be a live manual robot root or a manual part that no
robot contains. A robot's part is 409 `conflict` (it moves with its robot), and so is a
connector-owned entity. A robot moves together with its own hardware, as listed above, and with
its bench runs and their `.solus` documents, and with the own runs of the manual parts on it
(those recorded while the part was on no robot). A lone part's own runs and their filed
documents move with the part, as a robot's do (SOLUSDEV-330 P1). A run of several roots moves
with a root unless another of its roots is still out of the graph; it then stays hidden, and
moves with the last of them. A robot and the parts on it move together, so none of them holds
such a run back. A run that is one member's alone (`only_for`) never moves. Adding never changes a part's onboarder: a part on
the robot keeps its own, and one out of the graph joins only as the caller's (409 otherwise).
Either way the project's environment spec is recomputed with the same commit. Only the recorded
onboarder takes hardware out: anyone else gets 403 `forbidden` ("Only the person who onboarded this
hardware can take it out of
the graph."), hardware nobody onboarded included, which therefore stays in the graph. A robot
holding a part someone else onboarded (or nobody did) stays in: 409 `conflict`, "<part> on
<robot> isn't yours to take out of the graph. Take it off <robot> first." Hardware stays in
while a config someone else can see names one of its parts (an in-graph robot's, or one
out of the graph that another member onboarded; its own robot's config moves with it): 409
`conflict`, "<part> is wired into <robot>, which is in the graph, so it has to stay in the
graph. Remove it from <robot>'s wiring first.", or, for hardware the caller cannot see, "<part>
is wired into a teammate's hardware that isn't in the graph yet. Ask them to remove it from
their wiring, or to add their hardware to the graph, first." `updated` counts the entities whose
keys changed, with the shared topology it restamps and the wired parts it adds; a request that
changes nothing returns 0 and emits nothing. Otherwise one data
event is written with the commit: `hardware.added_to_graph` or `hardware.removed_from_graph`
`{entity_id, kind: robot|part, count}`. One `graph.changed` (`entities_updated = count`) follows
the commit. SOL's tool (P2) calls the same `hardware.in_graph.set_in_graph` service.

**The Remove button for a lone part (SOLUSDEV-326 FU-B).** The Robot parts list (`features/hardware/PartsList.tsx`) shows one text button on a part no robot holds, in the place and size of Add: **Add** while the part is not in the graph, **Remove** once it is. It has no card. It sends this route with the new `in_graph` state, then the list reads again. Its refusals are the route's own: only the recorded onboarder may take the part out (403 `forbidden`, "Only the person who onboarded this hardware can take it out of the graph."), and a config someone else can see that names it refuses with the 409 reason above. The list prints a refusal under the table, in the server's words, for as long as the part's row is on show. Because an in-graph part is visible to every member, a teammate sees Remove on a lone part they did not onboard and gets that 403. A robot's part has no button of its own.

A machine's `devices`, `dismissed` and `recent_commands` are its owner's alone: the entity
serializer leaves them out for anyone else, and no model-facing read carries them. The device
list (§4) tells each caller only their own "Not now" and, to the owner alone, when a device was
last seen.

## 2. Hardware configuration (SOLUSDEV-251)

`GET /entities/{id}/config` returns `{entry_id: UUID|null, entity_id: UUID, version: integer,
config: HardwareConfigV2|null}`. An eligible live subject with no active config returns nulls
and version 0. A wrong-project/deleted/unsupported subject is 404. GET does not create a CONFIG
entry or graph edge and cannot recreate a deleted config.

`PUT /entities/{id}/config` takes `{config: HardwareConfigV2}` and required
`If-Match: <nonnegative integer>` (`0` means first write). The subject in the document must
match the path. Missing/malformed preconditions are 422. Under one transaction, validate subject,
all part references and field provenance, compare the version, then create/update the entry and
its manual `configures` relation. Return the GET shape with version incremented. A stale version
or concurrent first write returns 409 `config_conflict` with `current_version` and bounded
conflict detail. A part the caller cannot see is the 404 of an unknown part, and a part out of the
graph wired into a subject in the graph joins the graph with the write (§1a). Imported
subjects receive a Solus-owned relation; only manual subjects may carry a `hardware_config_ref`
convenience attribute.

A config write never adds a robot computer (SOLUSDEV-326 P6). A config that names an `ssh`
identity (an item whose `binding.kind` is `ssh`) which the stored config does not already hold is
422 `validation_error`: "A robot computer is connected with SOL's Trust and pin card, not by
editing the configuration." The check runs after the subject and part references and before the
version is compared, and before any check that could say whether other hardware holds that key. A
config may keep an `ssh` identity it already holds. A config that leaves one out releases that
computer (§4, "Releasing a computer"). Every writer of a config shares the rule
(`store.put_entity_config`): this route, `POST /entities` with a `config`, the compatibility routes
of §3 and SOL's tools. Only the connect that the Trust and pin card approves adds one.

```text
HardwareConfigV2:
  schema_version: 2
  entity_id: UUID
  component?: PartConfig | null
  identity: [BrainIdentity]                  # ≤16, default []; SOLUSDEV-326
  bus_map: [{protocol, address, part_entity_id?, model?, brain?}]
  disambiguated_by?: "user"
  provenance: {dotted_path: {by: library|repo|user|sol|detected, source?}}

BrainIdentity:
  kind: host | mcu | onboard                 # default host
  binding?: {kind, binding, vid?, pid?}      # no last_seen_path; absent until bound
  via?: device_ref                           # another brain of this config
  protocol?: {driver_id, params}             # this brain's driver
```

A config lists its brains (SOLUSDEV-326). Bound brains have unique device refs; `via` names
another brain of the config and never loops. A bus row's `brain` is the device ref of the brain
it sits behind; null means the only brain and is 422 when there are several. Endpoints are
unique per (brain, protocol, address), so the same address on two brains is allowed. A body or
stored payload in the pre-326 shape (one `identity` object, a top-level `protocol`) is accepted
and read as the list (`[{kind: host, binding, protocol}]`, `[]` when it named neither), its
provenance paths moved with it; a list `identity` next to a top-level `protocol` is 422. GET
returns the list.

The stored v2 model is `EntityHardwareConfig`; the existing `HardwareConfig` v1 remains an
explicit runtime/legacy adapter type with exactly one identity: the legacy robot GET returns the
first brain's identity and protocol with every bus row (rows name their brain when there are
several), and drivers receive one v1 document per brain. The API-local models implement the shape and bounds in
[hardware-config.md](../schemas/hardware-config.md). Each subject owns its component calibration,
limits, telemetry, firmware and lifecycle. Connection identity/protocol/bus mappings belong to
its connection owner, which can be a robot, controller or gateway part. Runtime assembly reads
referenced part configs into the existing driver input at the hardware boundary; this is not
another persisted aggregate. A name/part/config can be saved without a driver, device,
calibration, CAD, ROS or simulator. Absent capabilities remain unknown.

Operational values require provenance. Observed evidence never silently overwrites a saved user
decision. Portable references and verified calibration values may be shared; absolute paths,
port hints and credentials may not. Private references are resolved only through the approved
[hardware local-state contract](../contracts/local-state.md). Changed source bytes require
explicit review/relink; automatic proposal parsing remains later work. Unit modes must be resolved from evidence: degrees → deg,
range_0_100/range_m100_100 → %, linear → mm, raw/unknown → no guessed physical unit.

## 3. Assignment, retention and compatibility routes (SOLUSDEV-251)

`PATCH /parts/{id}/parent` takes `{parent_id: UUID|null, expected_parent_id: UUID|null,
version: nonnegative integer}` (no `category` since SOLUSDEV-326 P2). A parent ID is a live
manual robot root (anything else, a retired category included, is 404).
Compare expected current parent and entity version under lock; mismatch is 409
`ownership_conflict` with current parent/version. Null detaches. Return `{entity: Entity, parent_id: UUID|null,
ownership_version: integer}`. Reassignment preserves config entry/value/provenance, source ID,
external_ref, canonical links, coordinates and unrelated relations. Mappings from a previous
connection owner are disabled or require explicit review before reuse; assignment never silently
transfers an endpoint. The same target is a no-op after valid precondition checks. Derived manual `binds` edges run
from CONFIG nodes to parts with `{device_ref,address,protocol,config_version,enabled,
disabled_reason?}`. Assignment sets stale edges disabled with ownership_changed; explicit
versioned config PUT rebuilds/re-enables reviewed bindings. Runtime/resolver reads validate
scope/current version and enabled state. Invalidate relevant caches only after commit.

The parts list uses existing Entity pagination, default limit 50, maximum 100. Each row includes
`parent_id` and `ownership_version`. `unassigned` includes live eligible manual, retained and
connector-sourced parts (current eligible kinds: part, component, cad_part, assembly) that no
robot owns (§1 ownership rule). Provider containment does not hide an unassigned part. `all`
also includes assigned parts. No source account-wide catalog is returned.

Keep the existing compatibility routes while the renderer migrates:

| Method  | Path                                           | Compatibility behavior                                                                                                                                                                                                                |
| ------- | ---------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| GET/PUT | `/robots/{robot_id}/config`                    | Resolve the same authoritative subject/config; GET is read-only. Legacy v1 output may be assembled; no second stored aggregate. PUT merges its one identity into the robot's brains by device ref and never drops one (SOLUSDEV-326). |
| POST    | `/robots/{robot_id}/parts`                     | Required user name, specs/lifecycle (no category); the robot contains the new part.                                                                                                                                                   |
| POST    | `/robots/{robot_id}/parts/{part_id}/lifecycle` | Update the part-owned component through the versioned config service; preserve identity/edges.                                                                                                                                        |
| GET     | `/unassigned?limit=&cursor=`                   | Alias for the unified unassigned query, including manual/retained parts.                                                                                                                                                              |
| POST    | `/robots/{robot_id}/parts/attach`              | Existing 1–64 IDs (no category); preserve part configs. IDs this robot owns skip; another robot's are 409.                                                                                                                            |

Legacy writes preserve v2-only owner/part fields through the reviewed compatibility adapter.
The current unversioned compatibility PUT remains supported where translation is unambiguous;
lossy or disabled-binding round trips return 409 `config_upgrade_required`. Production CONFIG
editing uses the v2 expected-version route. Existing
robot removal continues to retain parts; their config entries survive independently. It releases
the robot computers that robot held (§4, "Releasing a computer"). CONFIG deletion removes its
manual binding relations, invalidates resolver caches, and cannot make GET create a replacement.
Deleting a robot's CONFIG also releases the robot computers that config names: the stored `ssh`
identity goes with the entry (§4, "Releasing a computer").
The UI confirms the concrete affected configuration/bindings first.

## 4. Detection, confirmation and recovery

### Current device routes and inline workflow (SOLUSDEV-250/260)

Retain `GET /detected`, `POST /detected/{device_ref}/propose` and
`POST /detected/{device_ref}/confirm` for stable identity compatibility. The device-ref prefixes
are usb, can, ble, bt, ip, ros2. A portable stable ref is `<transport>:<binding>`; a part endpoint
is `<device_ref>/<address>`. Neither a path nor a vendor/driver is identity. Imported
`external_ref` is never rewritten for telemetry; resolve validated manual config bindings first
and reject ambiguity using the existing project-scoped resolver interface.

`GET /detected` returns the bounded `DetectedDeviceOut` rows: nullable `device_ref` and
identity, transport, level, board/board_class, mcu_known, confidence/evidence, ambiguity,
headline and `identity_basis: serial|port_position|none`. Protocol/platform capability is
reported only when supported by actual proposal evidence, never inferred from a USB bridge.
A serial-less device with topology position uses `usb:port-<location>`; this identifies the
port, not the board. Cards and sidebar say: “no serial number — identity is tied to this USB
port; keep it plugged in here”. Missing serial and location yields no binding and cannot be
proposed. A move requires new selection; ambiguous resolution does not choose a device.

The API-owned `DeviceWatcher` performs lightweight local enumeration at about 1 Hz while
subscribed and publishes full `hardware.devices_changed` lists on the existing project stream
using local-only delivery, never Redis. A readiness GET seeds the list; a delayed seed cannot
overwrite a newer authoritative frame or survive a project/account generation change. Each
project hears a list once per change; one that subscribes between changes hears it at its next
tick. An enumerated USB serial no binding can hold (whitespace, `/`, over 128 characters) is
treated as absent, so that device falls back to its port position (or to no binding) and never
blanks the list (SOLUSDEV-326).

**Device memory and "Not now" (SOLUSDEV-326).** The local API's machine node in the project —
`machine:<companion id>`, the companion identity of the host it runs on — remembers what it saw:
`attrs.devices` rows `{device_ref, identity_basis, headline, last_seen, present, state?}` (at most
64, most recent first; never a path). The watcher writes them when the list changes (the devices
present and those that just left are stamped with the change's time), never as a
`graph.changed`. A device that leaves keeps its row, so "Last seen 2 days ago" stays true.
`present` is whether the device is in the full list of that change — never inferred from what was
seen leaving, so a device unplugged while the API was down reads not present after the first
change it sees; a device notice (`MessageCreate.notice`, docs/api/API-implementation.md) asks it. `attrs.dismissed` maps a member's
id to the device refs they said "Not now" to (at most 64 each, oldest out). It survives app
restarts, unplugging, replugging and the companion registering the machine again, and only the
member's own DELETE clears it ("+ Add hardware" offers dismissed devices again). A machine the
project has not registered, or a host with no companion identity, remembers nothing.

**The plug-in path (SOLUSDEV-326 P2-T6).** A device that arrives is inspected before anyone
asks, and no model is called. When the watcher writes a change, every remembered device that is
plugged in now, bound by nothing the machine's owner may see (the holder `bound_to` below would
show them; hardware a teammate keeps out of the graph does not count, §1a) and not on the machine
owner's "Not now" list is owed an inspection, provided the owner reads the project's stream on
this machine at that moment: an inspection is the owner's alone, so a teammate's subscription or
an unregistered machine starts none. The row's `state` becomes `inspecting`; the API then runs the
same service as `hardware.inspect_device` (§4 "SOL's hardware tools": 0.5 s budget, the owner's
authorized sources and their workspace sketches when their companion is connected, one
`hardware.inspected` event) as the owner, one device at a time and outside
the tick, and writes `inspected`, `busy` (409 `device_busy`: someone holds the port) or `unknown`
(not listened to: opening the port would restart a board that was already running — that stays
SOL's approval card —, the device left, or the runner failed). An arrival can wait its turn behind
another's listen: the owner's "Not now" list is read again right before its port would open, and
a device dismissed in that wait is not opened, and the `inspecting` it waited under is cleared
(its `state` is null again, never left reading as still being identified). The readers are sent the
list again when it settles. A row keeps its `state` while the device stays plugged in; one that
leaves and comes back starts without one and is inspected again — a result heard before the
replug is never written onto the new arrival, which is inspected at the next tick. Nothing is
retried otherwise, except an `inspecting` left behind by a process that stopped or by a result
that could not be recorded (owed again at the next tick). The machine's owner is the member
whose canonical id `attrs.owner_user_id` stores exactly (`read_scope.owns_machine`'s rule): any
other spelling is nobody, so nothing is inspected. The inspection is kept like any other
(`inspection_id`, 30 minutes, at most 64) for the owner in that project. A device held only by
hardware the owner may not see is therefore inspected and reads exactly like one nothing holds
(`bound_to` null, the same `state`, an `inspection_id` in `hardware.list_devices`); adding it
later meets the bind refusal of §5, which names no holder.

Each `GET /detected` row, and each row of the watcher's frame, carries four annotations filled
by the API for its reader (the local runtime never supplies them):

- `bound_to: UUID | null`: the robot or part that binds the device. That is a holder a bind
  refuses (§5): the subject of the live config whose binding edge binds it (a board bound by its
  connection alone counts), or a robot whose stored brain names it with no binding edge (a
  config backfilled by revision a26000000002); else a part whose `external_ref` is the device
  ref. It is null when the reader may not see that hardware (§1a) or nothing binds the device.
- `dismissed: boolean`: whether THIS reader said "Not now" to it.
- `last_seen: string | null`: when this machine last saw it, for the machine's owner only (null
  for anyone else, or with no memory).
- `state: "inspecting" | "inspected" | "busy" | "unknown" | null`: the plug-in inspection of it,
  for the machine's owner only (null for anyone else, or when none was owed: the owner said "Not
  now", was not reading here, or may see what binds it — never because of hardware hidden from
  them).

The frame is per reader: every local subscriber of the project stream receives the frame built for
the person its subscription names. A pre-ADR-037 queue that names no one gets the in-graph view
with no dismissals and no memory.

| Method | Path                  | Request / result                                                      |
| ------ | --------------------- | --------------------------------------------------------------------- |
| POST   | `/devices/dismissals` | `{device_ref}` → `{dismissed: [device_ref]}`, the caller's list; 200. |
| DELETE | `/devices/dismissals` | Clears the caller's list → `{dismissed: []}`; 200.                    |

`device_ref` matches the device-ref grammar (`<transport>:<binding>`, at most 160 characters); an
unknown field is 422. Both routes need the member role (a viewer gets 403, a non-member 404,
no token 401) and act on the caller's own list on THIS API's machine: no local runner is 503
`source_unavailable`; a host with no companion identity, or a machine this project never
registered, is 409 `machine_unknown`. Data events: `hardware.device_dismissed {device_ref}` and
`hardware.dismissals_cleared {count}`. Neither publishes a live frame; the response is the
caller's list.

**Declining a device offer is "Not now" (SOLUSDEV-326 P3 amendment).** When the decide route
(`POST /sol/confirmations/{id}`, body still `{decision}` and nothing else) REJECTS a parked
`hardware.inspect_device`, `hardware.add_parts` or `hardware.add_connection` row, the device its
STORED arguments name (`device_ref`, or `proposal.device_ref`; the device-ref grammar, at most 160
characters) joins the caller's own "Not now" list on this API's machine through the same service
as `POST /devices/dismissals`, with the same `hardware.device_dismissed {device_ref}` event. Each
of the three tools says which device its stored call was about (a duck-typed, pure
`declined_device(stored_args)`, read like `needs_confirmation`); no other tool has one, so no other
card dismisses anything. A stored call about a device behind a robot computer names no device (it
carries `host_id`, or the `host` stamp of a remote inspection): rejecting its card dismisses
nothing on this machine and writes no event (§4, "Robot computers over SSH"). The dismissal is
best effort and runs in a savepoint of the decision's transaction:
a caller below the member role, no local runner, a host with no companion identity, a machine
this project never registered, or any failure records nothing more, logs ids only and never
changes the decision or its response. Approving, an expired card and a card already decided
dismiss nothing. Editing a card's field dismisses nothing either: an edit never reaches the
decide route — it is the person's answer turn (`MessageCreate.answer` with the card's id,
`choice: 0` and the new value as `text`; docs/api/API-implementation.md), which expires the card
undecided, so the device is offered again and no `hardware.device_dismissed` is logged.

**Described, not seen yet (SOLUSDEV-326 P3 amendment).**

| Method | Path        | Result                                                                      |
| ------ | ----------- | --------------------------------------------------------------------------- |
| GET    | `/expected` | `{data: {expected: [{name, what, robot_id, source}], sources, more}}`; 200. |

The Hardware page's "Described in your workspace, not seen yet" rows, from the one service
`hardware.expected_parts` reads (`hardware/expected_parts.py`): the planned (or partless) bus-map
rows of the caller's visible robots (library slots too), then `sensor_msgs/*` ROS topics, sketches
that include libraries and MCU symbols (`MCU_*` libraries). A topic that a survey of a robot
computer recorded is left out: it is what ran there, not what the code describes (§4, "Survey
writes and what they confirm").

- `name` / `what`: a planned row is its part's name (else its model, else `<protocol> <address>`)
  and its model (else `<protocol> <address>`); a topic is its name and message type; a sketch is
  its name and `uses <libraries>`; a symbol is its reference and its value (else its symbol).
- `robot_id`: the robot a planned row belongs to; `null` for what code and schematics describe.
- `source`: where the workspace says it — the robot's name for a planned row; a sketch's file
  name; otherwise the connected source's name, else `ROS code` / `sketch` / `schematic`.
- `sources`: the distinct `source` labels in row order, at most 8, for the collapsed row.
- `more`: rows left out of `expected`, which carries at most 64 (each kind is read 64 at most).

Every string is the workspace's own text and untrusted: one printable line of at most 80
characters, rendered as text. Any project member reads it, a viewer too (a non-member gets 404,
no token 401), always as themselves (§1a): a robot a teammate keeps out of the graph gives no
row, no `sources` label and nothing in `more`, and a planned row naming a part the caller may not
see is left out. It opens no port, needs no local runner, writes nothing and emits no event.

### Build auto-run and serial ports (SOLUSDEV-326, user decisions 2026-11-19)

Build auto-run of `code.exec` could open a serial port through a path the fork's plan cannot see:

- a symlink swapped between the pre-spawn device check and the open;
- a file that a listed reader opens indirectly.

The plan-time check gives a card to a command whose argv or profile values name a device
(`program_scope: "device"`, docs/api/code-command-execution.md §2.2). Opening a port resets an
auto-reset board, takes bytes from the Live Bench reader and keeps uploads off the port.

The second layer is built on this ticket (code-command-execution.md §3.1). An auto-run command
runs only inside a bubblewrap namespace, as the Arduino compile path does. It has a minimal `/dev`
with no serial or USB device node (only the standard nodes such as null, zero and random), no
network (its own network namespace, and no DNS or other answer through the kernel's key upcall,
which a seccomp filter blocks), an empty HOME and `/tmp`, the linked folder read-only, and the
user-session sockets hidden. `/sys` is the machine's own and stays readable, so `lsusb`, `lsblk`
and `lscpu` list this machine's hardware. Only Build's auto branch asks for it, and the model
cannot. The API trusts a plan's `program_scope` only when the plan also answers
`confinable: true` (§10.1). So where the fork cannot confine (macOS, no trusted `/usr/bin/bwrap`,
a runtime folder, a code server older than the sandbox), every `code.exec` keeps its card.

**User decisions 2026-11-20 (D1–D5):**

- **D1.** `ps`, `id` and every `arduino-cli` row left the read-only list, since confined they
  answer wrong or fail (code-command-execution.md §10.1). They keep their card. `df` and
  `lsblk` stay.
- **D2.** Home stays empty inside, so `pip` misses `--user` packages.
- **D3.** The real-sandbox tests fail where they would skip. First as CI's `test:sandbox` job on
  a shell runner; since 2026-11-21 (user decision) in the local stop gate instead, which sets
  `SOLUS_REQUIRE_SANDBOX=1` on Linux when a session changed the code fork. CI runs no Python
  tests (infrastructure/ci/README.md).
- **D4.** The result SOL reads says the command ran sandboxed and what it could not see.
- **D5.** On macOS, Build never auto-runs `code.exec`: every command, `ls` included, gets a
  card. A macOS sandbox for auto-run is a follow-up, not filed in any tracker.

**Review and sign-off.** The independent review of the Build auto-run sandbox ran on 2026-11-20.
Its findings are fixed, except two low residuals left for the reviewers to weigh (`/sys` and
`$XDG_RUNTIME_DIR`; SECURITY_REVIEW residuals 8 and 9). The fixes and their evidence are in the
2026-11-20 section of
`integrations/mcp/code/SECURITY_REVIEW.md` (SOLUSDEV-326 Build auto-run confinement).
**Still open: the code fork's re-sign by both reviewers.** Until both reviewers sign, Build
auto-run is for the team only, the waitlist tests included. Opening Build auto-run beyond the team
also needs every Solus API that serves those users to include this change: an older API never
sends `confine`, so it auto-runs unconfined. The version-skew note is in
code-command-execution.md §3.1.

### SOL's hardware tools (SOLUSDEV-326 P2)

SOL reaches these services through in-process tools, not routes
(`agent/tools/hardware_onboarding.py`). They are registered for a turn bound to a person, and only
on an API that may watch its machine's devices: a local runner and `app_env` not `production`
(`device_watch.watcher_wanted`). A hosted API offers none, and SOL's system prompt then says
"Hardware tools run only on a local Solus API; this API is hosted". The prompt's sentence that a
graph write parks a card is said only when the card tools below are in the turn's registry; with
the reads alone (no live hub) it says adding hardware to the workspace is not available on this
API. Every read runs as the
requesting member through their bound read scope, so §1a holds: hardware a teammate keeps out of
the graph never appears, and a binding holder the member may not see is not named. Each tool has a
one-line `working` phrase for the `tool_call` frame, Solus's own words beside the next card. It
names a model value only when the tool's schema admits it, and then as one code chip
(`agent/cards.chip`): `inspect_device` names a ref its pattern admits (otherwise "the device"),
`read_evidence` names its source in fixed words and `search_library` names no query. Every answer
fits the prompt's result cap: rows left out are counted in `more`. A service's refusal reaches the
model as `not_found` (404), `unavailable` (409, 503), `invalid_args` only when the service says the
request itself was invalid (`validation_error`), and otherwise `tool_error`: a file the runner
cannot parse is never the model's arguments to fix.

SOL's `bench.*` session tools (`bench.list_sessions`, `bench.start_session`, `bench.stop_session`,
`bench.record`; [bench-tools.md](bench-tools.md), SOLUSDEV-330 P1) share this registration
condition: a person, a local runner and `app_env` not `production`. Since then the hardware note
of SOL's prompt says: "anything that restarts, writes to, flashes or moves hardware, or adds,
links or changes hardware in the workspace, parks a card." (listening and recording run with
no card). The robot-computer sentence comes after it ("Robot computers over SSH", "What parks a
card").

| Tool (no card)              | Answers                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| --------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `hardware.list_devices`     | `GET /detected`'s rows for the caller (no port opened) as `{device_ref, headline, level, identity_basis, state, bound_to, last_seen, inspection_id}`; `state` is `new`, `bound`, `dismissed`, `unidentified` or, for the machine's owner only, `gone` (memory).                                                                                                                                                                                                                     |
| `hardware.inspect_device`   | `{device_ref}` → `{inspection_id, device_ref, headline, level, tone, summary, driver_id, identity_basis, stream, repo_matches, question, port_repair, rows: [{id, address, model, function, from}], more}, heard_s_ago?}`.                                                                                                                                                                                                                                                          |
| `hardware.expected_parts`   | `{robot_id?}` → `{expected}`: planned (or partless) bus-map rows of robots the caller may see (library slots too), MCU symbols (`MCU_*` libraries), `sensor_msgs/*` ROS topics (never one a robot computer's survey recorded) and the libraries sketches include; with `robot_id`, that robot's rows only.                                                                                                                                                                          |
| `hardware.list_parts`       | `{robot_id?}` → `{robots: [{id, name, in_graph, device_ref, connection}], parts: [{id, name, kind, robot_id, in_graph, device_ref}], complete}` (`ownership.list_parts`, at most 100 parts).                                                                                                                                                                                                                                                                                        |
| `hardware.read_evidence`    | `{source: firmware \| host_config, robot_id, brain_id, source_ref}` → the extraction's rows, notes and `proposal_digest` (`TopologyProposalService.propose`, read-only); without `source_ref`, the caller's authorized `{source_ref, suffix}`, listed from their local state with no file opened (one that moved or changed is still listed; reading it refuses). `{source: cad, part_id}` → the CAD link's candidate robot or null (`cad_association`, which files no suggestion). |
| `hardware.prepare_presence` | `{robot_id, brain_id, profile_id, kind, channel, wiring_proposal_id?}` → `{plan_id, source_sha256, binary_sha256, profile, status}`: a presence plan compiled for `hardware.flash_presence`, never its source. Only with the local presence provider (see "local presence preparation and gated flash").                                                                                                                                                                            |
| `hardware.search_library`   | `{q, kind?, limit?}` → the library's hits `{kind, id, name, manufacturer, summary}`.                                                                                                                                                                                                                                                                                                                                                                                                |

**Cameras (SOLUSDEV-326 P7).** USB cameras on this computer come from the video device list the
system keeps (`livebench.local.list_cameras`); no camera node is ever opened and no frame is
read. `hardware.list_devices` appends one row per camera, kind `usb_video`, ref `uvc:<serial>`, or
`uvc:port-<usb path>` when the camera reports no usable serial (two cameras sharing a serial both
use their port). `hardware.inspect_device` takes only the group ref `uvc:this-computer` (any other
`uvc:` ref is refused with "Inspect uvc:this-computer"); it needs no restart card and its rows are
the cameras. `hardware.add_parts` on that inspection parks one card ("Found N cameras on this
computer", field "Names", "Add" / "Not now") and writes one part per camera, alone or under an
existing robot (a new robot is refused), each with a `video` channel and a `usb_video` brain; no
session starts. A camera already held by a part is refused with 409 "conflict"; a holder the
caller may not see is never named ("already a teammate's hardware that isn't in the graph yet").

`hardware.inspect_device` interrogates with the 0.5 s budget, as the caller in this project (their
own session's port is listened to), with every source the caller authorized here
(`LocalHardwareSources.source_refs`, at most 32; one that moved or changed is left out, and so is
one the runner's parsers reject: the runner parses each source alone before the port opens, so a
file it cannot parse never fails an inspection, nor comes after an approved restart). Repo
evidence also includes the member's own workspace sketches (SOLUSDEV-326 P5,
`hardware/sketch_sources.py`): each live sketch entity of a LOCAL source that this member linked,
that is connected and in this project, is read through that member's own companion
(`machine.read_code_file` on the path the entity's `sketch_file` names, as `read_code_file` reads
a working copy: only on the machine the source was linked from, and only when the companion
offers that read without confirmation). The text (UTF-8, at most 128 KiB) is appended after the
authorized sources as `{source_ref: <the sketch's file name>, suffix, content}`; a file name that
is not an opaque token (`[A-Za-z0-9][A-Za-z0-9_.:@-]*`, at most 128 characters) is left out, so no
path reaches the runner or a card. At most 32 sketches are read, within 10 s in all, and the
runner is handed at most 32 sources in all. A sketch the companion cannot read is skipped alone;
with no companion connected there are none. Sketch text is untrusted input: the runner's
print-order parser reads it by syntax tree and executes nothing. A sketch whose flat print order
has as many values as the stream has columns names the channels, and the summary then reads
"your sketch names them a, b, c", with " at your sketch's rate", " at your sketch's baud" or
" at your sketch's rate and baud" when the declared rate (within 20%) or the `Serial.begin` baud
equals what was heard. Its tool timeout is 45 s, above the proposal's own 30 s wait. It writes nothing to the graph and files no
link suggestion: the proposal, bound repo configs excluded, is kept in-process for the caller
under a fresh `inspection_id` (30 minutes, at most 64 kept) for a later card to stamp. The plug-in's
inspection of a device (above) answers the caller's first call for it, once: while it is the
caller's newest inspection of the device, is under 120 s old and has answered no call, the tool
returns it with `heard_s_ago` (whole seconds since it was heard) and opens no port (so no restart
card either) — the turn a device notice starts reaches its first card in two model calls. Every
other call listens, including a second one moments later ("check again" after powering a bus) and
any call after one the tool made itself. A busy
device is `device_busy`, and the tool says busy. Listening is free unless opening the port would
restart a running board (docs/architecture/hardware-onboarding.md "Serial owner"); then its
per-call `needs_confirmation` hook parks an approval card — "Approve: restart the board to listen",
"This restarts the board to listen to it: `<device_ref>`", "Restart and listen" / "Not now",
`resumes` true — and approval runs the stored call. A parked call is stamped
`restart_approved: true` (`stored_args`; stored-only, so a model that sends it gets
`invalid_args`), and only a call carrying it may restart a board: a call the gate let through on
the plug-in's inspection, which another turn then spent or which passed 120 s before it ran, is
refused `unauthorized`, retryable ("Listening now restarts the board; call
hardware.inspect_device again so the person can approve it."), with no port opened — the next
call parks the card. The ref is the device's own serial, so it is
one code chip with its own backticks removed (`agent/cards.chip`): it cannot close the chip and
write words outside it. Data event: `hardware.inspected` per
inspection (§7).

**SOL's hardware card tools (SOLUSDEV-326 P2-T5).** Six writes, each behind a card
(`agent/tools/hardware_cards.py`, `hardware_graph_cards.py`), registered beside the reads when the
turn's registry also has the app's live hub to publish through (`register_hardware_tools(hub=)`,
from `deps.get_sol_registry`). Each is gated statically (`requires_confirmation`, a complete
preview), resumes SOL after any decision (`card_resumes`), is never an owned routine and is on no
auto-run list, so Build never runs one by itself. Each acts as the requesting member through their
bound read scope: a robot, part, CAD body or library robot the member cannot see is refused like an
unknown id (`not_found`), before anything parks.

The card is an **offer** — these write the graph, never the hardware — in Solus's words, built from
the STORED arguments alone. When the call parks, `stored_args` (awaited, bounded like a preview)
normalizes the model's arguments, refuses what it cannot do with what to do instead (nothing
parks), and stamps beside them `shown`: what the card says, read now as the member (an existing
robot's name and whether it is in the graph, the parts evidence rows name, the link targets, the
library definition, what moves with a robot). `add_parts` and `add_connection` also stamp the
member's whole inspection (`proposal`), so approval never listens to the device again: it only
checks the device is still enumerated (else `not_found`, nothing written). `apply_evidence` reads
the member's authorized file once, when it parks (the digest and row indexes are checked then),
and stamps each kept row as the file said it (`evidence`); its preview never reads the file again,
and evidence that changed before approval is refused by the write, which proposes again and
compares the digest (`unavailable`, nothing written — the card is not stale). The model can never
send `shown`, `proposal` or `evidence` (unknown arguments, `invalid_args`). The preview renders
rows from the stored arguments after re-reading `shown` from Solus's own state — never the local
runner or a file — and refuses when it changed ("What this card shows has changed since it was shown. Nothing was applied; ask
again."), so a decision goes stale only when what the card says stopped being true. A card's
`field` mirrors the name it would write (shown only: an edit is the person's answer turn —
`MessageCreate.answer {question_id: <the card>, choice: 0, text: <the new value>}`,
docs/api/API-implementation.md — which expires the card without deciding it and never changes
the stored arguments; the decision body still takes a decision alone).

| Tool (parks an offer card)   | Arguments → what approval runs                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     | Card (title · primary)                                                                                                                 |
| ---------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `hardware.add_parts`         | `{inspection_id, target: {kind: new, name} \| {kind: existing, robot_id} \| {kind: none, name}, rows?: [{row_id, name?}] (default every row, at most 32), repo_config_id?}` → the inspection's rows as parts of a new robot out of the graph for the member, or of an existing robot (the parts take its keys), through `detection_service.confirm_inspected` (`confirm_proposal`; no session starts). When a repo config is used — the one `repo_config_id` names, or the inspection's only match — the write binds it to the device and takes part names and calibration from it, so the preview has a "Repo config" row (its label and calibration source) and the card body names it: two calls that differ only in the config show different cards. `kind: none` is a board streaming lines only: ONE part out of the graph, `external_ref` its device ref, one telemetry channel per picked column named from the evidence (the person's name, the stream's, the row's, else `ch<column>.value`), its connection in its own config (`detection_service.add_inspected_board`, the reviewed creator). When every column is picked under the name the inspection's only repo match gave it and that match is a print-order sketch, the card body says why: "`<device>` prints N values per line in the same order as `<sketch>`: `a`, `b`, `c`[ at your sketch's baud]." (the baud clause when the sketch's baud is the one heard); otherwise "`<device>` streams N channels: …". **A reflashed board follows its new firmware (P5):** with `kind: none`, when exactly one thing holds the device and it is a lone part the member can see whose config is that one device alone (one brain, no bus rows), the card is an update of that part, not a second part: `shown` stamps `replaces {part_id, name, channels_before, driver_before {driver_id, params} \| null, version, in_graph}` (so a rename or another config save makes the card stale), the preview's "Channels" row carries the channel names before and after and its "Driver" row the brain's driver and params before and after ("`<driver_id>` (`k=v`, …)"), and approval runs `detection_service.update_inspected_board` — the device still enumerated, then `put_entity_config` at the stamped version (409 `config_conflict` otherwise, as is a config that is no longer that one brain alone). The write changes only what those two rows show: the telemetry channel list and the one brain's driver and params (and the binding's vid/pid as heard), recorded as detected. A channel whose name survives keeps its unit, range and display, and the record of who set each, at its new position; a channel no longer streamed goes with them. The part's lifecycle, the brain's `kind`, the part's id, name, `external_ref`, visibility and every other config field stay as they were. `target.name` is not used. The card: "Update `<part>` to what it streams now" · "`<device>` now streams N channels: … (was M: …)."[ " Same order as `<sketch>`."] · receipt "`<part>` updated"; its `more` says a running Live Bench session keeps its driver until it is reopened (nothing restarts it). Any other holder — a robot, a part on a robot, a part the member cannot see, a part with more wiring — keeps the 409 `binding_conflict` at approval. | "Add 2 parts as a new robot" / "… to your robot" / "Add this board as a part" · Add; "Update `<part>` to what it streams now" · Update |
| `hardware.add_connection`    | `{inspection_id, target: new \| existing}` → a USB serial device nothing was identified on as a plain connection of the robot (`connection_only`); the enumerated identity must still match the inspection. A device other hardware already holds is refused before a card (`unavailable`, from a 409): "This device is already connected to <name>" when the caller may see the holder, else "… to a teammate's hardware that isn't in the graph yet", naming nothing (§1a).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      | "Firmware and protocol are unknown" · Add as a connection                                                                              |
| `hardware.apply_evidence`    | `{source: firmware \| host_config, robot_id, brain_id, source_ref, proposal_digest, rows: [{row_index, name, entity_id?}]}` (as `read_evidence` answered) → `TopologyAcceptanceService.confirm`, its operation id derived from the rows and digest. Each row is kept once, under a name no other kept row has (else refused, nothing parked). Changed evidence is refused.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         | "Add 1 row of evidence to the robot" · Add                                                                                             |
| `hardware.link_part`         | `{part_id, targets: [{entity_id, relation?: commands \| reads}]}` (at most 16) → a manual `same_as` from the hardware part to its CAD body or schematic component, or `commands`/`reads` from a code site (file, module, sketch) to the part (`write_edge`, confidence 1, `user_confirmed` evidence). A target not found (or not the member's to see), hardware, another kind, or a code site with no relation is named on the card and skipped: the result is `{linked, skipped}`. All skipped is refused.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        | "Link this part to 2 design nodes" · Link                                                                                              |
| `hardware.import_definition` | `{definition_id, robot_id?, name?}` → a platform as a new robot out of the graph for the member (`import_platform`), or a part into a robot they can see (`import_part_into_robot`; it takes the robot's keys).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    | "Add a new robot from the library" / "Add a library part to your robot" · Add                                                          |
| `hardware.set_in_graph`      | `{entity_id, in_graph}` → `in_graph.set_in_graph`, the route's own service (§1a). Already where asked, or taking out what someone else onboarded (`unauthorized`), is refused before a card. The card says what moves: the robot's parts, wiring nodes (the wiring it shares with other robots included, when adding), bench runs and the ROS nodes and topics a survey of its robot computer recorded ("surveyed ROS items" in the "Moves with it" row, and their count in a row of their own, "ROS nodes and topics seen on its computer"). Adding a robot that has a robot computer shows one more row, "Robot computer": "Its address, sign-in name, host key, software versions, approved folders and the code found on it become visible to your team". The card also — when adding — names the member's parts on other hardware that join the graph because the configs of what moves wire them (`in_graph.wired_hidden`, the closure `admit_wired` applies; a "Wired part on other hardware" row each, so a part wired later makes the card stale). A wired part that is not the member's to add is refused before a card, naming nothing.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 | "Add this robot to the workspace graph" · Add to workspace graph; "Take this robot out of the graph" · Remove from graph               |

Every card's secondary is "Not now" and it carries a receipt for "Done so far" (`<robot>: 2 parts
added`). A text longer than the contract's bound (a 132-character device ref beside three part
names, a repo config and the port note) is cut to it, ending "…" and never through a code chip,
so a card tool's call always parks with its card (`agent/cards.fitted`). Guide mode adds one sentence (`more`). Data events reuse the routes' names:
`hardware.robot_confirmed` (add_parts and add_connection), `hardware.entity_created` (a lone
board), `hardware.config_updated {entity_id, entry_id, version}` (a lone board updated in place, as
the config PUT), `hardware.extraction_confirmed`, `hardware.library_imported` and
`hardware.suggestion_created`, `hardware.added_to_graph` / `hardware.removed_from_graph` (written
by `set_in_graph` itself); link_part writes `hardware.part_linked {part_id, linked, skipped}`. A
write that changed the graph publishes one `graph.changed` after its commit.

**The board tools on a local runner (SOLUSDEV-326 P5).** On an API with a local runner,
`code.arduino_upload` is a Solus-owned wrapper of the bridge tool of the same name
(`agent/tools/board_flash.py`), and `code.arduino_read_chip` is the wrapper of its own bridge
tool in the same module. The device tools are registered only with the local runner: a hosted API
offers neither, so it never flashes or restarts a board. `code.arduino_compile` touches no board
and is always registered when the companion advertises it. The raw bridge tools never reach the
model.

**The firmware chain is three cards, always (SOLUSDEV-326 P5).** Editing, compiling and flashing
are separate parked calls with separate cards that SOL sequences; no card covers two steps. Each
card resumes SOL after any decision, and a decision carries a decision alone (arguments are 422).

- **Edit: `machine.write_file`.** Every parked write carries a card
  (`agent/tools/machine_writes.py`), so it reaches the slot. An offer: "Edit `<name>`", "Save the
  edit" / "Not now"; body "Writes `<path>` (`n` lines, `b` bytes). Review the whole change under
  more before saving."; receipt "`<name>` edited"; working line "Preparing the edit to
  `<name>`" (`<name>` is the file's name). The complete before/after is its stored preview rows
  (the write's own dry run, verified again at approval). Arguments, schema, ticket and readback are unchanged. Outside the Hardware
  surface Build may still run a write as an owned routine with no card; a turn that
  `firmware_recipe` routed (solus.md §6.5) always parks it, and so does every Hardware turn
  (`force_confirmation`).
- **Compile: `code.arduino_compile`.** A Solus-owned card wrapper of the bridge tool
  (`board_flash.SketchCompileCardTool`), registered with or without a local runner. The
  descriptor, the complete preview (the fork's dry run) and the call are the bridge tool's own.
  An offer: "Compile `<sketch>` for the Uno | the Nano | its board", "Compile" / "Not now"; body
  "Builds `<sketch>` from the working copy for `<fqbn>` offline in a sandbox. Nothing on the
  board changes."; receipt "`<sketch>` compiled"; working line "Compiling `<sketch>`". Never an
  owned routine, for any family, and on no auto-run list.
- **Flash: `code.arduino_upload`**, below.

`firmware_recipe` shows the model the SolusTelemetry constructor with the board's own device id:
the device ref of the bound identity the `board_id` node is derived from (`endpoint_id`), found
among the bound brains of the robots in reach and the node's own name, and used only when it
derives that very node and is a plain token (letters, digits and `: . _ + @ = , # -`, at most 196
characters). No argument, node name or model text can name another device's id. A board with no
such identity keeps the placeholder `<device id>`; the model is told to keep it as written, and
the answer's `next` says the person replaces it with the device ref Solus shows for the board.

`code.arduino_upload` takes `{sketch (1 to 512 characters), fqbn (one of the three exact board
profiles), build_id (a canonical UUID), device_ref ("usb:" then 1 to 196 characters, no slash,
backslash or whitespace)}`, strict and closed. `dry_run`, `ownership_token` and every stamp below
are unknown arguments to the model (`invalid_args`). It is gated statically with a complete
preview, resumes SOL after any decision, has a 180 s tool timeout (above the bridge entry's 150 s),
is never an owned routine and is on no auto-run list.

- **Park.** `stored_args` runs one dry run of the bridge tool and stamps beside the model's
  arguments `plan {commit, application_size}` (the fork's `Commit` and `Application size` rows),
  `part_entity_id` (the robot or part whose live config binds the device, only when the member may
  see it), `brain_id` (the device's topology endpoint, only when that entity is live and the member
  may see it) and `saved_firmware` (`{readback_id, read_at}` of this member's newest `firmware.read` history
  row for the device that kept a readback, when no one's `firmware.flashed` row for the device is
  newer; otherwise null — solus.md §9. `read_at` is in the API host's own zone, which on a local
  runner is the member's). A refused
  dry run, or one whose two rows are not in the fork's documented shapes, parks nothing.
- **Preview.** A pure function of the stored arguments and one dry run: the fork's rows, then
  Solus's `Part` (when stamped) and `Saved firmware` rows. It is refused unless the dry run is
  complete, its fingerprint is well formed, no row was masked by sensitive-data filtering and the
  fork's `Commit` and `Application size` rows equal the stamped `plan`.
- **Approval** replays the stored call, in this order: pause → token dry run → execute → resume.
  1. The call must follow its own decide-time preview in the same task (a single-use ticket of the
     stored arguments, the fork's rows and its fingerprint); otherwise nothing is sent.
  2. `pause_serial(device_ref, project, member, "upload")` on the local runner: a free device is
     reserved, the member's own Live Bench session is paused in place. Anything else holding it is
     `unavailable`, retryable, saying the board is busy, with nothing sent to the bridge.
  3. A 32-hex token is minted (`secrets.token_hex(16)`) and registered by a dry run carrying it.
     The call is refused ("the plan changed since its card") unless that dry run's fingerprint and
     rows are the ticket's.
  4. The bridge tool executes with the same arguments and token.
  5. The port is resumed at once when execution returned a result, or was never sent (a refused
     or changed token dry run). When execution was sent and no result came back — the call was
     cancelled or timed out, the bridge was lost, or an error came back, which the API cannot
     tell from a companion that lost its fork — the resume waits until 150 s after execution was
     sent (the bridge bound; the fork kills its uploader at 120 s), so the port is never reopened
     while the uploader may still run. A flash cancelled while the port was still being paused
     resumes it as soon as that pause returns.
- The token lives only in that call's locals: never in stored arguments, rows, the card, the
  result, logs or error text (a fork message or result that echoed it is masked). A refusal is
  logged with the device ref and a fixed reason word only.
- **Result:** the fork's result unchanged (`device_state: flashed | unknown | unchanged`), plus
  `resumed: true`. A wrapper refusal is a tool error; nothing raises past the registry.
- **Card:** an approval, "Approve: flash `<sketch name>`", "Approve" / "Not now". Its body names
  the sketch, the commit (12 hex digits, "with uncommitted changes", or "not in git"), the bytes
  written, the board ("at USB port position `<pos>` (it has no serial number)" or "with serial
  `<serial>`"), whether the firmware on it is saved, that a Live Bench stream of it pauses until the
  write is verified, and "One attempt, never retried." Guide adds one sentence on the bootloader
  write and the read-back. Receipt: "`<sketch>` flashed to `<identity>`"; working line: "Flashing
  `<sketch>` to `<identity>`". The full device ref and sketch path are on the preview rows.

`code.arduino_read_chip` takes `{sketch, fqbn, device_ref}` under the flash's rules for each,
strict and closed; `dry_run`, `ownership_token` and the two stamps are unknown arguments to the
model (`invalid_args`). It shares the flash's base: gated statically with a complete preview,
resumes SOL after any decision, never an owned routine, on no auto-run list. Its tool timeout is
360 s (above the bridge entry's 330 s). It carries no ownership token at any step: the token is the
upload's alone, and no raw call of the chip read has an `ownership_token` key.

- **Park.** One dry run of the bridge tool, which opens no device; `part_entity_id` and `brain_id`
  are stamped as for the flash. There is no `plan` and no `saved_firmware`.
- **Preview.** The fork's rows (docs/api/code-arduino-development.md "Chip read"), then Solus's
  `Part` row when stamped, under the flash's completeness, fingerprint and masking refusals.
- **Approval** replays the stored call: ticket → `pause_serial(device_ref, project, member,
"chip_read")` → a second dry run, refused ("the plan changed since its card") unless its
  fingerprint and rows are the ticket's → execute → resume. A busy device is `unavailable`,
  retryable, saying the board is busy, with nothing sent to the bridge. The resume follows the
  flash's rule with the chip read's own bound: at once on a result or when execution was never
  sent, otherwise 330 s after execution was sent. The comparison builds compile inside the paused
  window, so the first read of a sketch pauses a stream longest.
- **Result:** the fork's result unchanged (`signature`, `answered_fqbn`, `readback_id`, `match`,
  `compared`, `not_compared`, `device_state: unchanged`), plus `resumed: true`.
- **Card:** an approval, "Approve: check which firmware the board runs", "Approve" / "Skip". Body:
  "This restarts `<identity>`. It reads the chip signature and flash contents. Nothing is written.
  Then it compares them with `<sketch>` at HEAD and its recent commits. A Live Bench stream of it
  pauses meanwhile." (`<identity>` as on the flash card, with its "(it has no serial number)"
  aside). Guide adds one sentence on the bootloader. Receipt: "Read the chip of `<identity>`";
  working line: "Reading the chip of `<identity>`".

The current stable-device `POST /propose` retains `{repo_root?: null}` for compatibility;
any non-null value is 422 before path inspection. It uses bounded device interrogation and
current project evidence. The selected sources are parsed before any port opens: one the parsers
reject is 422 `invalid_source`, with nothing listened to. Interrogation opens the port once and
re-rates it per candidate baud.
A device something else holds (a session, an inspection, an upload, another program) is
`409 device_busy` (§7), never a "no protocol recognised" proposal (SOLUSDEV-326; see
docs/architecture/hardware-onboarding.md "Serial owner"). There is no registry-absent unconfined
fallback. Proposal fields include summary/headline/tone, accepted-row evidence, optional stream
metadata, repo match choices and disambiguation. These remain evidence, not permission to fetch
private paths or replace saved calibration. Source tokens resolve only after explicit private
relinking.

Current `POST /confirm` retains `{target: {kind: "new", name?} | {kind: "existing", robot_id},
accepted: [{row_id, function_name?}], repo_config_id?, repo_root?: null,
start_session?: boolean, window_seconds?}`. A row names no category (SOLUSDEV-326 P2; one is
422): an unnamed row is named from the proposal, `<robot>-Motor-<address>` on a bus and
`address <address>` on a line stream, and the robot contains every accepted part directly
(SOLUSDEV-326). The inline UI supplies a nonblank user name for a
new robot and shows proposed rows before Add accepts them. It preserves existing entities and
writes independent v2 configs; no mutable part-config copy is stored on the robot. Unknown
accepted rows or unresolved config choices are refused. The bounded proposal cache can avoid
repeating interrogation, but confirm still validates current device presence: propose, unplug,
confirm within the cache lifetime returns `404 device_not_found` without creating a robot.
An already-bound device conflicts rather than creating another robot. The 409 names the robot
that holds the device's rows (`… is already part of robot <id> …`), or that a connection-only
confirm aimed at another robot finds holding the device (`Connection already belongs to robot
<id>`), only when the caller may see that robot and part (§1a); otherwise it says "other
hardware in this project". A bind refused under an accepted suggestion (§5, `bind_error`) follows
the same rule.

### Robot computers over SSH (SOLUSDEV-326 P6)

A robot computer that Solus reaches over the person's own SSH is an onboard brain of a robot. Its
device ref is `ssh:<fp>`, the base64url SHA-256 of its host key, and its brain id is that ref's
endpoint id in the project: a changed key is a new computer. The host name is a label. The pin
file is specified in [local-state](../contracts/local-state.md) (`ssh/known_hosts`) and is not
restated here. Authority: ADR-034, the 2026-11-15 amendment (the pin file and the robot-side
agent) and the 2026-11-20 clarification (what an approved card does). Code:
`livebench/src/livebench/deploy/` and `livebench/src/livebench/remote/` (the local runner),
`packages/api/src/solus_api/hardware/ssh_*.py`, and under `agent/tools/` the reads
(`hardware_hosts.py`, `hardware_host_summary.py`) and the cards (`hardware_host_cards.py`,
`hardware_host_connect.py`, `hardware_host_files.py`).

**Who may use it.** Every host tool runs for the member who registered this API's machine, on a
brain that member can see and connected, and that a live robot the member can see still holds
(`ssh_hosts.holding_robots`: the robot's live membership edge to the brain). Otherwise the answer
is 404 `not_found` ("Machine not found", or "Robot computer not found" for a brain). A brain
another member connected is 409 `ssh_not_connected` ("Connect this robot computer yourself
first"), which the model reads as `unavailable`. A computer no such robot holds is "Robot computer
not found" for every host tool but the connect and for the device tools with `host_id`, and
`hardware.find_hosts` does not list it. `hardware.connect_host` connects it again, with a new
Trust and pin card (see "Releasing a computer"). The tools answer only the owner. The brain's
facts are not private from the project, though: once the robot is in the graph, the entity routes
return a brain's attrs whole to every member who can read it (`_readable_attrs` hides only a
machine's owner-only attrs). The Add to workspace graph card says so in its "Robot computer" row
(SOL's hardware card tools).

**Gate order.** A read, and a card's approval, run the same steps, and each step must pass before
the next. A card's `plan` checks its path before step 1, and a unit against the last survey after
it. `find_hosts` checks `name` before the owner gate, and it does not gate again before it stores
its candidates:

1. The owner gate, the brain's visibility, a live robot the caller can see holding it, the
   brain's facts, and `ssh.by` being the caller (`ssh_hosts.target`). The brain record supplies
   the address, user, port and expected fingerprint. A model argument never does.
2. Argument checks (a host name, a root, a unit, a path, a file read this session).
3. The pin on file. None refuses "This computer's host key is not pinned: connect to it first
   (hardware.connect_host)". A different fingerprint refuses with the `host_key_changed` sentence.
   Connect and the card tools decide trust in their own steps instead.
4. The robot call, off the event loop. ssh is given only the one pinned line.
5. For a read: the owner gate and the same key again, in the request that records (`_regate`).
   Records and events are written only after this. A card's approval checks at its start instead
   (see below), and records through the brain's own visibility and `ssh.by` check.

A card tool's `plan` runs when the call parks: it may scan, stat or read, and it builds the card
from Solus state. The card is what the person sees. On approval, `install_agent`,
`approve_host_folder`, `write_host_file` and `restart_host_service` run step 1 again and compare
the computer (`user@address:port`) with the one the card showed (`_stamped`: a difference refuses
"What this card shows has changed since it was shown. Nothing was applied; ask again."), then make
the robot call. `approve_host_folder` checks the folder path again before that, and its robot call
resolves the folder again before the approval is recorded (see its card). `connect_host` checks
the owner gate first, then pins, probes or contacts as its case says. A decision re-previews
from stored arguments only and touches no network. A brain whose recorded user is `root` refuses
every card: "Solus does not act as root on a robot computer: connect as an ordinary user." Brain
ids and fingerprints come from the brain record and the scan, never from a model argument. A
`host_id` that is not a UUID is `invalid_args` before the robot is asked anything, and the tool's
schema usually answers first. The reads and the device tools declare `format: uuid`, which the
registry checks: the answer is `'<the value>' is not a 'uuid'`, and their own sentence, "host_id
is not a robot computer id", is not reached through the registry. The five card tools declare the
pattern `^[0-9a-fA-F-]{36}$`. A value of any other shape is refused before a card parks:
"`<tool>` arguments are invalid and were not parked: ...", with the schema's reason. "Not an id:
`<the value>`" answers only a 36-character value of hex digits and hyphens that is no UUID.

**Refusals.** A robot-side failure reaches the model as one fixed Solus sentence per outcome
(`SENTENCES` in `hardware_hosts.py`). The card tools use `_SENTENCES` in
`livebench/src/livebench/remote/errors.py`, with `host_key_changed` and `agent_missing` overridden
in `hardware_host_cards.py`. ssh's and the robot's own words never reach the model. The read tools
map `host_key_changed`, `auth_refused` and `too_many_keys` to `unauthorized`, `not_found` to
`not_found`, `timeout` to `timeout`, `refused` and `protocol` to `tool_error`, and the rest to
`unavailable`. `busy`, `timeout` and `unreachable` are retryable. The card tools map `not_found`
to `not_found`, `unreachable`, `timeout`, `busy` and `agent_missing` to `unavailable`, and the
rest to `tool_error`. Their `host_key_changed` and `agent_missing` sentences differ from the reads'
only by a final full stop.

What a failed ssh run printed only picks the sentence. It is a hint for wording, never proof about
the server, which can print its own text before the key exchange: no failure moves a computer or
changes what Solus trusts (see `hardware.connect_host`). `auth_refused` is chosen only when ssh
exited 255 and printed a line that starts `<user>@<host>: Permission denied (`, for the user and
host that run was started with. ssh names the host there as the run gave it, in lower case
(recorded for `localhost`, `127.0.0.1`, `LOCALHOST` and `::1`). Only the lines before the first
one that can carry the server's own text count for it: a line that starts
`Received disconnect from`, `Unable to negotiate with`,
`Bad remote protocol version identification` or `kex_exchange_identification:`, or that holds one
of these characters: U+0000 to U+001F except the tab, U+007F, U+0085, U+2028 or U+2029 (`classify`
in `livebench/src/livebench/deploy/ssh.py`). No other C1 control character (U+0080 to U+009F)
starts it. A disconnect text that a server sends before the key exchange is printed with its line
breaks, so a verdict forged inside it stands on a line of its own. That line follows the
`Received disconnect from` line, where the classifier cuts, so it counts for neither
`auth_refused` nor `host_key_changed`. Both facts were recorded from the real OpenSSH 9.6p1 client
at the runner's own arguments on 2026-11-21, as was what a refused offer prints ("Residuals");
each outcome in `livebench/tests/fixtures/openssh/transcripts.json` says RECORDED or AUTHORED.

The relay's replies are checked before use (`livebench/src/livebench/remote/replies.py`). A file
read (`fs_read`) must carry the `sha256` of the bytes it returned, and a folder stat (`fs_stat`)
must answer an absolute real path and a boolean `holds_home`. A reply that fails its check is the
`protocol` outcome, and the relay is closed.

**Agent dependency.** `hardware.find_host_code`, `hardware.read_host_file`,
`hardware.write_host_file`, `hardware.approve_host_folder`, and `hardware.list_devices`,
`hardware.inspect_device` and `hardware.add_parts` on a computer run through the relay agent.
Without it they refuse "Install the agent first (hardware.install_agent)." `hardware.survey_host`,
`hardware.restart_host_service` and `hardware.connect_host` run over plain SSH and do not need it.
All nine host tools register only on a local API with the live hub (`register_hardware_cards`).

**The login shell.** sshd starts each of Solus's commands in the account's login shell, which
runs its startup files first. Solus allows for two things those files do. What they print on
stdout is not read as an answer. The survey reads only what follows its own marker lines
(`@@SOLUS <item>@@`). The relay's hello line carries the nonce of its launch, and at most 64 KiB
of text before it is skipped; more is the `protocol` outcome. The unit-state read of
`hardware.restart_host_service` takes only what follows the script's own marker line,
`@@SOLUS state@@`: `parse_state` in `livebench/src/livebench/deploy/ssh_survey.py` reads from the
last one, the journal lines after it cannot hold one, and with no marker the state is `unknown`
and there are no log lines. The line after the marker is always the script's own: it prints
`unknown` when `systemctl is-active` prints nothing (no bus, or its 10 s limit), so the unit's
first journal line never stands where the state is read. A change of directory does not move
the agent either. Solus starts
it as `~/.solus/agent/<sha256>.pyz`, named from the home directory, so a login shell whose
startup files change directory cannot make it name another file
([local-state](../contracts/local-state.md), "On a robot computer"). The runner refuses every
other form (`_AGENT_WORDS` in `livebench/src/livebench/deploy/ssh.py`).

**What parks a card.** `HARDWARE_NOTE` in `agent/prompt.py` says it: contacting a name SOL gave
(the `name` of `find_hosts`), trusting a new host key, installing the agent, allowing a folder,
writing a file and restarting a service each park a card. Reading a found computer's host key,
connecting to one already connected, and its survey and code reads do not. Connected means
pinned, this member's, and held by a live robot they can see. A pinned computer that was released
parks the Trust and pin card again ("Releasing a computer"). The contact card also
parks for a search result asked for at another port, and for an mDNS name whose address is not a
local one (`hardware.connect_host`, below). Three problem cases also park a Problem card: a
refused key, an unreadable pin file, and a system unit (the person runs the `sudo` line). A remote
listen that would restart a board parks its card too. Only `hardware.connect_host` has a hook that
decides per call; the other four host cards always park.

#### Reads (no card)

These change nothing on the robot. They record what they read in Solus.

- `hardware.find_hosts` `{name?}` (a host name or address, at most 64 characters). Owner only.
  Connects to nothing. Answers `{candidates, more}`, `more` the count left out: first the computers
  this member connected in this project that a live robot they can see still holds (`brain_id`,
  `source: "pinned"`, `host` (address), `label`, `port`, `user`; at most 20, newest pin first; a
  computer no robot holds is not listed), then what this computer's SSH config and local network
  show (`candidate_id`, `source` as the search reports it, `host`, `port`, and optional `user`,
  `label`, `note`). A candidate lives 30 minutes for its member, and is the only thing
  `hardware.connect_host` takes from a search. Event `hardware.hosts_found`.
- `hardware.survey_host` `{host_id, items?, domain_id?, rmw?}`. `items` is a subset of `os`, `cpu`,
  `ros_distro`, `services`, `serial_by_id`, `can`, `i2c`, `cameras`, `gpu`, `ros_nodes`,
  `ros_topics`, `ros_node_info`, `ros2_control` (default all). One fixed read-only script runs on
  the computer. Answers one capped line per fact, the first names of long lists, counts, `dropped`
  (the names and edges the graph left out at a cap, see "Survey writes") and `more` for entries
  left out of the answer. The survey records on its robot (see "Survey writes"). Event
  `hardware.host_surveyed`.
  - The ROS domain. `domain_id` is a whole number from 0 to 232 (`30.0` is refused: "domain_id
    must be a whole number from 0 to 232"). `rmw` is one of `rmw_fastrtps_cpp`,
    `rmw_cyclonedds_cpp`, `rmw_connextdds` and `rmw_zenoh_cpp`. Each is set for the ROS items only
    when given. With no `domain_id`, the environment of the survey's own SSH login decides the
    domain, and it is 0 when that sets none. That login is not interactive ("The login shell",
    above), so a domain exported only for interactive shells is not seen. With bash as the login
    shell, Ubuntu's stock `~/.bashrc` is read but returns at its check for an interactive shell,
    and an export below that check does not run. A survey that finds no nodes may therefore have
    looked in another domain: SOL then passes `domain_id`. Beside the node and topic counts,
    `ros.domain` names the domain the survey looked in. ROS discovery sees only this computer's
    own participants (`ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST`, `ROS_LOCALHOST_ONLY=1`).
  - ROS's own topics. A survey leaves out `/rosout` and `/parameter_events`, as a topic and on
    every node. Every ROS 2 graph has the two (with no node running, the survey's own `ros2`
    command makes them), and they say nothing about the robot. A topic with another name, such as
    `/arm/rosout`, is kept (`_ROS_OWN_TOPICS` in `livebench/src/livebench/deploy/ssh_survey.py`).
    Node info names only the nodes that have a row, so a survey that asks for `ros_node_info`
    also runs `ros_nodes`: the node list names every node.
  - Services. The script lists the loaded units of every state, at most 200 per scope. The
    answer's `services` lines read `<scope> <unit> <state>`, user units first, at most 20 per
    scope; `state` is `active`, `failed`, `inactive`, `activating`, `deactivating`, `reloading` or
    `unknown`, and `services_total` counts every listed unit. A survey with `services` keeps the
    units a restart may name for 30 minutes, in place of the last list: every user unit it listed,
    whatever its state, and a system unit only when it was `active`.
    `hardware.restart_host_service` needs one of them.
  - What it leaves on the computer: nothing it keeps (ADR-034, "Clarified 2026-11-21";
    [local-state](../contracts/local-state.md), "On a robot computer"). `ros2` writes a log file
    per process; the script points it at a directory it makes with `mktemp -d` and removes when it
    exits, also on HUP, INT, PIPE and TERM. If that directory cannot be made, the ROS items answer
    nothing. In the live run of 2026-11-21 a survey of every item, on a computer with ROS 2 Jazzy,
    left nothing in `/dev/shm` or `/tmp` and wrote no `~/.ros`. Residue is still possible: a script
    killed outright (SIGKILL, power loss) leaves the directory, and the ROS middleware may leave
    shared-memory files of its own (FastDDS, under `/dev/shm`).
- `hardware.find_host_code` `{host_id, roots?}`. `roots` is up to 4 absolute paths, each inside one
  of the computer's approved folders. The default is the first 4 of those folders. With no folder
  approved and no roots: "Approve a folder on this computer first with the person's approval
  card". A root outside them: "Each root must be inside a folder approved on this computer:
  approve it first with the person's approval card". Needs the agent. Answers `{code, more}`: every
  row now recorded on the brain, each with `path`, `kind` (`repo`, `ros_workspace`, `unit`,
  `process`) and, when known, `remote`, `branch`, `commit` (12 characters) and `dirty`, masked;
  `more` is the count left out of the answer. Event `hardware.host_code_found` `{count}`, the rows
  recorded.
  - A scan is merged into what is recorded, by scanned root (`record_code`). Its rows replace the
    recorded `repo` and `ros_workspace` rows under the scanned roots (a folder match: `/a` is not
    under `/ab`) and every recorded `unit` and `process` row. Recorded `repo` and `ros_workspace`
    rows under other roots stay, so a scan of one folder keeps what an earlier scan found in
    another. A kept row that is no longer under an approved folder is dropped: no scan could
    refresh it. On the same `kind` and `path`, the scan's row wins.
  - At most 64 rows are recorded. The scan's rows come first. Kept rows fill what is left and give
    way past it, the later ones first; nothing counts the rows that gave way.
  - Each row is checked again before it is recorded. A `remote`, `branch`, `commit` or `dirty` that
    does not validate is left out and the row is kept without it. A bad `path` or `kind`, or a
    field the record has none for, drops the row. A remote's credentials are cut. A row whose
    remote carries a GitHub or GitLab token prefix is dropped; another token in a URL path is kept
    (a residual).
  - Not limited to `roots`. The walk also reports a repository found from the `WorkingDirectory` of
    a unit in `~/.config/systemd/user` or `/etc/systemd/system` (`kind: unit`), and from the working
    directory of each process of the SSH user, walking up to 7 parents (`kind: process`). Their
    `.git` files are read (`HEAD`, `config`, `index`, `packed-refs`), and their rows can lie outside
    the approved folders. Each is recorded and returned to the model.
- `hardware.read_host_file` `{host_id, path, start_line?}`. One UTF-8 text file under an approved
  folder: an absolute path with no `..`. Refused for any part on the skip list: `.ssh`, `.gnupg`,
  `.git`, `build`, `install`, `log`, `.env*`, `*.pem`, `*.key`, `id_*`, `credentials*`, `*.log`,
  `*.bag`, `*.mcap`, `*.db3`, key stores (`*.p12`, `*.pfx`, `*.jks`, `*.keystore`, `*.ppk`),
  `.*history`, and file names `*history`, `.histfile`, `.viminfo`, `.lesshst`. The file is read
  up to 256 KiB: a larger file is refused whole, not cut. A file holding a credential (a PEM
  private key or URL userinfo) is refused whole.
  Otherwise the text is masked and paged, about 3,000 characters on whole lines. Answers `{path,
start_line, end_line, total_lines, more, next_start_line?, line_cut?, content}`. The file's real
  path and SHA-256 are kept for 30 minutes, and `hardware.write_host_file` writes only a file read
  this way. Event `hardware.host_file_read` `{brain_id, bytes}`.

#### Cards

Each tool parks a card (its own approval card, or a Problem card), except where stated.

Each card tool has its own tool timeout, above the worst case of the robot calls it makes. The
registry's 30 s default would cut such a call off before its outcome came back, and before the
record of work the robot had already done was written.

| Tool                            | Timeout | Covers                                                                     |
| ------------------------------- | ------- | -------------------------------------------------------------------------- |
| `hardware.connect_host`         | 100 s   | one keyscan (30 s) and one probe (60 s)                                    |
| `hardware.install_agent`        | 240 s   | the installer (60 s), the relay's hello (20 s) and eight pings (10 s each) |
| `hardware.approve_host_folder`  | 45 s    | the relay's hello and one folder stat (10 s)                               |
| `hardware.write_host_file`      | 90 s    | the relay's hello and one file call (30 s)                                 |
| `hardware.restart_host_service` | 160 s   | two SSH runs of 60 s each: the restart, then the unit's state              |

The values are `CONNECT_TIMEOUT_S` in `hardware_host_connect.py` and `HOST_INSTALL_TIMEOUT_S`,
`HOST_FOLDER_TIMEOUT_S`, `HOST_WRITE_TIMEOUT_S` and `HOST_RESTART_TIMEOUT_S` in
`hardware_host_cards.py`; tests hold them above livebench's own budgets. One relay serves a
computer and answers one request at a time. A call waits its turn for at most 5 s (`LOCK_WAIT_S`
in `livebench/src/livebench/remote/host.py`); when that runs out it answers the `timeout` outcome
and has sent nothing. Each card's timeout covers those waits as well. If a tool timeout is reached
all the same, SOL is told only that the tool timed out (`timeout`, retryable), not that the write,
restart or install may have been applied, and no event records it (a residual, below).

A port close whose turn does not come within `LOCK_WAIT_S` is not dropped. The laptop side treats
the port as closed at once, and the close is owed to the relay: it is sent ahead of the next
request that gets its turn and waits for a reply (a port write or flush, sent without waiting,
does not carry it). Until then the relay keeps the device open; with no further request it exits
after 60 s idle, which closes it. When the relay's session ends nothing is owed any more: at
teardown the relay's process group is killed and no close is sent.

- `hardware.connect_host` `{candidate_id | host_id, user?, port?, target?}`. Give exactly one of
  `candidate_id` (from `find_hosts`) or `host_id` (a computer already connected). `user` is needed
  unless the search gave one, and may not be `root`. `target` names the robot the computer joins:
  `{kind: new, name}` or `{kind: existing, robot_id}`. The cases:

  - A contact. A search result is scanned for its host key without a card only where the search
    found it, at the port it found. An mDNS row is scanned only at the address its name resolved
    to, and only when that address is private or in 100.64.0.0/10 (CGNAT, as Tailscale uses):
    never at a loopback, link-local, unspecified, multicast, reserved or public address.
    Everything else is a contact, and nothing reaches it before its card: a `named` candidate (a
    name SOL gave), a result asked for at another `port`, and an mDNS row with no such address,
    which is contacted at the name it advertised. Card "Approve: contact `<address>` to read its
    host key". It says which of the three it is: "The name came from SOL.", "The search found this
    computer, at another port." or "The network advertised this name." A name SOL gave stays
    `named` whatever `port` is asked, and an mDNS row with no such address stays `mdns_far`: only
    a result the search found at one port and SOL asked for at another is the `port` case. On
    approval Solus makes one keyscan of that name and port and keeps the key for the next call
    (`next` says to call again for the trust card).
    Event `hardware.host_contacted` `{port, source}`, where `source` is the card's case: `named`,
    `port` or `mdns_far`. Answer `{contacted: true, next}`. A
    name the card cannot show whole (over 40 characters, or changed by masking) is refused: "A
    card cannot show that name whole, so Solus does not contact it. If it is yours, add it to your
    ~/.ssh/config and search again. Nothing was parked."
  - A new key, or a key whose address was last another computer's key: card "Approve: trust and
    pin", with the key's fingerprint, the computer, and the robot ("new, only you", or existing).
    A repin also shows the key now and the key it had at that address. The old brain stays,
    offline. On approval Solus adds the one pin, connects the brain under the robot, and emits
    `hardware.host_pinned` `{brain_id, key_type, prior_brain_id}`. A computer no robot holds is
    connected from a clean record, even for the member who connected it before ("Releasing a
    computer"). It then probes the address with the pinned key (`exit 0` only) and answers
    `{host_id, connected, problem?}`.
  - Already connected (pinned, this member's, and held by a robot they can see): no card. Solus
    scans again and probes with the pinned key at the address the call names. Only a login that
    succeeded moves the computer: its saved address or label changes after the probe succeeded at
    the new address. No failure moves it, a refused login included. Answer
    `{host_id, connected: true, robot_id}`, with `moved_from` (the address it had) when it moved.
    A probe that failed at the saved address answers `{host_id, connected: false, problem}` and is
    remembered: a remembered `auth_refused` is what parks the refused-key card. A probe that
    failed at another address is not remembered, and answers
    `{host_id, connected: false, problem, moved: false, note}`: "The computer did not prove itself
    at that address; the saved address was kept."
  - A host key already connected is that robot's computer, and no other robot may take it: two
    computers imaged from one disk share host keys and are not told apart by them. A `target`
    that names the robot holding it (`{kind: existing, robot_id}`) is accepted. So is the call
    that connected it, sent again: a `{kind: new, name}` target with that robot's name, at the
    computer's saved address and port, is that same computer, and the call goes on as for a
    connected one. After a refused login that is the "Your key was refused" card (next case), so
    the first connect can be sent again as it was. Every other `target` is refused, a `new` one
    with that name at another address or port included: "That computer offers the host key of one
    you already connected (host_id `<uuid>`). A different computer made from the same image needs
    its own host keys before it can be connected. Nothing was changed. For that same computer,
    call again with its host_id and no target." With no `target`, a clone that answers the login
    at another address is taken for the connected computer: its saved address moves there, and
    the answer says `moved_from` (a residual).
  - Already connected, but the last probe at the saved address said the login was refused: Problem
    card "Your key was refused", showing the person's own line, which Solus never runs:
    `ssh-copy-id -o UserKnownHostsFile=~/.solus/ssh/known_hosts -o HostKeyAlias="<brain id>" -o StrictHostKeyChecking=yes -o CheckHostIP=no -o UpdateHostKeys=no -i ~/.ssh/<key>.pub -p <port> <user>@<address>`.
    The line carries Solus's pin, so the person's terminal reaches a password prompt only at a
    server that proves the pinned key. `CheckHostIP=no` and `UpdateHostKeys=no` are there so that
    the person's own `ssh` only reads Solus's pin file and adds no line to it. `<key>` is the
    first of `id_ed25519`, `id_ecdsa` and `id_rsa` the person has; with none it is `id_ed25519` and
    the card says to make a key first.
    `<address>` is the brain record's, never the search result's. Solus never sees the key. "Try
    again" probes again. A line longer than 400 characters is never shown cut: no card is parked
    and the call connects again as above.
  - The pin file is unreadable: Problem card "Saved host keys are unreadable". Solus never repairs
    the file. "Try again" answers `problem: "host_keys_unreadable"`, or `"retry"`.

  Refusals: "That search result is gone; search again (hardware.find_hosts).", "Say which user to
  sign in as (user).", "Say which robot it joins: target new + name, or existing + robot_id.", "The
  saved pin for this computer disagrees with the key it offers, so Solus stopped. Nothing
  changed.", "The computer offered no usable host key." With `host_id`: "Robot computer not found"
  for a computer whose facts a release removed, and "A computer you connected keeps its port:
  connect it as found." for a `port` other than the saved one. When the per-call check of a
  connected computer runs out of time (5 s), the call is sent to park and refused there, retryable:
  "That computer is already connected: call hardware.connect_host again, which needs no card.
  Nothing was parked." A member may scan 6 times a minute. Past that: "Too many host-key scans just
  now. Wait a minute and ask again.", and event `hardware.host_scan_rate_limited`
  `{limit: "host_key_scan"}`.

- `hardware.install_agent` `{host_id}`. Card "Approve: install the Solus agent": the computer, the
  file `~/.solus/agent/<sha256>.pyz` by its digest, its size, and "Runs as `<user>`, over SSH".
  On approval the relay agent is installed (standard library, Python 3.8 or later; no root, no
  service, no open port). Solus refuses if the helper's digest is not the one the card showed:
  "The helper on the computer is not the one the card showed. Nothing was recorded." It then
  measures the clock against this laptop (eight round trips, method `ssh-relay-rtt8`) and records
  it on the brain. Event `hardware.agent_installed` `{brain_id, python, offset_ms}`. Answer
  `{host_id, python, offset_ms}`. (SOLUSDEV-330 P10) Live Bench's streamer is a second file under
  `~/.solus/stream/` with its own card (`bench.install_streamer`, docs/api/bench-tools.md §14);
  the relay agent's footprint above is unchanged.
- `hardware.approve_host_folder` `{host_id, path}`. Card "Approve: let SOL read a folder", with the
  folder's real path. Refused before and after the robot resolves the path if it is the root, a
  home folder, a system directory, or keeps credentials (`.ssh`, `.gnupg`, `.solus`). The robot
  also answers whether the folder is the home of the user Solus signs in as, or holds it
  (`holds_home`, from the relay's `fs_stat`), wherever that home lives. Such a folder is refused
  like a home folder: "That is the computer's root or a home folder. Nothing was parked." A
  computer holds at most 32 approved folders. On approval Solus checks the path again, checks
  that the computer and user are still the ones the card showed, and asks the robot to resolve the
  folder once more. A real path that moved refuses "What this card shows has changed since it was
  shown. Nothing was applied; ask again." A folder that came to hold the home is refused with the
  home sentence, ending "Nothing was applied." Then the real path is recorded. Event
  `hardware.host_folder_approved` `{brain_id, approved}`. Answer
  `{host_id, folder_is, folder, approved}`: `folder` is robot text, framed as data.
- `hardware.write_host_file` `{host_id, path, content? | restore_backup: true}`. Give `content` (the
  whole new text, at most 16,000 characters) or `restore_backup: true`, not both. The path must lie
  in an approved folder, and be a file `hardware.read_host_file` read this session and that is
  unchanged since. The robot checks the digest again when it writes. Refused for paths the relay
  never writes: credential stores, shell and git config, `.git`, `*.pth`, and anything that runs
  code later (`blocked_path` in `livebench/src/livebench/remote/relay/relay.py`). The card shows
  every changed line, before and after, up to 37 rows. A larger change refuses: "The change is too large to show
  whole, so Solus does not write it." Approval writes through a temporary sibling renamed over the
  file, and keeps the old file beside it as `<name>.solus-backup-<UTC time>` (ADR-034, 2026-11-20).
  `restore_backup` puts back the backup this member's last write of that file returned, which is
  held in memory for this process only. Card "Approve: restore the backup". Event
  `hardware.host_file_written` `{brain_id, sha256}`. Answer `{host_id, sha256, backup}`. Refusals
  include "Approve its folder first (hardware.approve_host_folder).", "Read the file first
  (hardware.read_host_file): only a file read this session is written.", "The file changed since it
  was read; read it again (hardware.read_host_file).", "No backup of this file came from this
  session.", and "The change holds secret-shaped values a card cannot show, so Solus does not write
  it."
- `hardware.restart_host_service` `{host_id, unit}`. `unit` is a `*.service` name in the list the
  last survey with `services` kept (30 minutes): every user unit that survey listed, whatever its
  state, and a system unit only when it was `active`. Otherwise: "Survey this computer first
  (hardware.survey_host): only a unit it found restarts." or "The last survey did not find that
  unit; survey the computer again (hardware.survey_host)."
  - A user unit: card "Approve: restart a service" ("This can move hardware."). Approval runs
    `systemctl --user restart` (30 seconds at most), then reads the unit's state and its last 20
    log lines. Answer `{host_id, unit, exit, state, robot_text_is, robot_text}`. A user unit that
    failed, one a restart just broke included, is in the next survey's list too, so it can be
    restarted again after that survey. The kept list carries no state, so the card says "restart"
    for an inactive unit as well; `systemctl restart` starts it. The log lines are robot text:
    data, masked, at most about 2,400 characters. The card's rollback line names the last write's
    backup and `restore_backup`. Event `hardware.host_service_restarted` `{brain_id, scope, exit}`.
  - A system unit: Problem card "Restart this one yourself". Solus shows
    `sudo systemctl restart <unit>` for the person to run in their own terminal, and never uses
    sudo. Approving "I ran it" only reads the unit's state and logs. Event
    `hardware.host_service_restarted` with `scope: "system"` and `exit: null`.

#### Device tools with `host_id`, and `add_parts` from a remote inspection

- `hardware.list_devices` `{host_id?}` and `hardware.inspect_device` `{device_ref, host_id?}` take a
  brain id from `find_hosts`, checked against the brain record. With it, only that computer's
  devices are listed, with no `gone` rows, and the tool reads and writes no device memory of this
  computer. "Not now" on a card about such a device (the restart-to-listen card, or `add_parts`
  from a remote inspection) dismisses nothing on this machine and emits no
  `hardware.device_dismissed`: its stored call carries `host_id` or `host`, and `declined_device`
  then names no device. Solus keeps no "Not now" list per robot computer, so the device is offered
  again. An inspection is kept per host, so a laptop inspection is never offered for a remote
  device. With `host_id`, `inspect_device` holds no database session while it waits for the robot:
  it gates in one session and closes it, listens, then gates again in a new session before it
  records. `inspect_device` may park "Approve: restart the board to listen", reading "on
  `user@host`", when the computer's listen says a restart is needed. That card is parked only for a
  computer that passes the gate, and its approval refuses when the login changed since the card:
  "The robot computer's login changed since the card: ask again."
- `hardware.add_parts` from a remote inspection. `add_parts` has no `host_id` argument: the
  inspection carries its computer, so the model cannot send one. The target must be an existing
  robot that owns that brain. A new robot or `none` refuses: "A device on a robot computer is added to the robot that owns that computer, by
  its robot_id: a new robot or a board on its own would not be reached through that computer."
  Another robot refuses with 409 `conflict`: "That robot does not own this robot computer; name the
  robot it was connected to (its robot_id) to add its devices." The card gains "On: `user@host`".
  On approval the full gate runs again, the computer is asked whether the device is still there,
  the owner gate runs once more before the commit, and the device's identity item gets
  `via = ssh:<fp>`, so the topology draws brain to brain.
- `hardware.add_connection` refuses a remote inspection: "A device on a robot computer is added
  with hardware.add_parts to the robot that owns that computer; it is not kept as a plain
  connection."
- Remote device refs. A device with a USB serial keeps `usb:<serial>`, which is global. A serial the
  robot chose can equal a laptop device's. A device with no serial is
  `usb:port-<8 hex of the brain id>.<location>`.

#### Brain facts

The writers record these on the onboard brain, beside its config item and never in config: the
reads and cards above, and the survey below. All six are per member: another member's connect
starts them over, a release removes them, and connecting a computer no robot holds starts them
over even for the member who connected it before ("Releasing a computer").

- `ssh`: `{by, host, address, user, port}`. `by` is the member who connected it. `host` is a label,
  and `address` is where it was pinned, or where a later login last succeeded.
- `host_key`: `{key_type, fingerprint, pinned_at}`. The fingerprint is `SHA256:` form, and the
  brain id must be the endpoint id of `ssh:<fp>`.
- `approved_folders`: real paths, at most 32, approved by their cards.
- `code`: at most 64 rows, merged by scanned root by `find_host_code`, each
  `{path, kind, remote?, branch?, commit?, dirty?}`.
- `clock`: `{offset_ms, jitter_ms, measured_at, method}`, with method `ssh-relay-rtt8`. It is
  written at install only.
- `software`: one ASCII line of at most 256 characters from the survey: the OS and `ROS <distro>`.
  The survey does not read the Python version; the install answer and `hardware.agent_installed`
  carry it. A part outside its grammar is left out.

#### Survey writes and what they confirm

A survey writes the software line, one `ros_node` or `ros_topic` entity per listed ROS name (ids
per brain, the robot's visibility), and a node-to-topic edge per listing. Both edge kinds have
origin `system`, confidence 0.9, managed by `onboard_survey`, and evidence `survey:<brain id>`.

- `publishes` (node to topic): the node's output is the topic. That is the sensor side of the
  robot.
- `subscribes` (node to topic): the node takes the topic in. That is the actuator side, the
  command.

A node whose name is made anew on every launch gets no entity and no edge, since each relaunch
would fill one more slot for good. Its name ends in `launch_ros_<digits>`,
`transform_listener_impl_<hex>`, `static_transform_publisher_<16 letters or digits>`,
`rqt_gui_py_node_<digits>` or `rqt_gui_cpp_node_<digits>` (the last part of the name, matched
whole). It still shows in the survey answer, and it is not counted in `dropped`.

Limits: 512 names per list and per survey; 1024 survey entities and 2048 survey edges per brain;
1024 edges per survey. `ros2 node info` runs for the first 8 nodes only, so a survey writes edges
for at most 8 nodes. The per-brain caps count live rows only, and a row the brain already holds is
stamped again at no cost. A new name left out at the entity cap, and an edge left out at either
edge cap, is counted: the answer's `dropped` and the event carry the count. An edge whose node or
topic was left out is not counted a second time, and names past the 512 of a list are cut without
a count.

A survey deletes nothing. A node or topic not listed now keeps its entity, with an older
`last_seen_at`. A soft-deleted entity or edge that the robot names again is revived as a fresh
record, with nothing kept from before the delete, and takes a slot. Only a release soft-deletes
survey rows today (below): no route and no SOL tool deletes a survey `ros_node`, `ros_topic` or
edge. So only a release frees a brain's survey slots, and a person cannot remove a stale row.
Survey edges are "ever seen", not "seen now": nothing retires a stale live edge
automatically.

After a survey, live names confirm code-declared edges: the inferred `publishes` and `subscribes`
edges from code sources. A confirmed edge rises to confidence 1.0, with evidence "seen live". Only
the code this computer runs counts. Those are the code sources whose repository (`owner/name`,
case-folded) matches a checkout the computer reported through `find_host_code`. With no reported
checkout, nothing is confirmed. Then `find_host_code` confirms what the surveys already saw. A robot
not in the graph confirms nothing. A listed topic confirms its edge only when the types agree,
when both are known. A listed node confirms its edges whatever their type. A survey confirms only the
code-declared edges of the code that computer reported. Survey-written edges are not
code-declared. No survey and no connector sync retires them; a release does (below).

The laptop's own `code.ros2_nodes` and `code.ros2_topics` listings confirm code-declared edges
across the whole project: they name no robot, so they are not narrowed to the code of one computer.
"Seen live" at confidence 1.0 therefore does not always mean seen on the robot that runs that code.

#### Releasing a computer

A robot computer stays connected only while a robot holds it: the robot's config has the
computer's `ssh` identity, which derives the membership edge from the robot to the brain node.
There is no separate disconnect action. Three writes take the holder away and release the computer
in the same transaction (`release_unheld` in `hardware/ssh_host_release.py`):

- deleting the robot (`DELETE /api/v1/projects/{project_id}/entities/{entity_id}`,
  [workspace.md](workspace.md)), reason `robot_deleted`;
- a config write that drops an `ssh` identity the stored config held (§2), reason
  `identity_removed`;
- deleting the robot's hardware CONFIG entry
  (`DELETE /api/v1/projects/{project_id}/solus/entries/{entry_id}`, [solus.md](solus.md), or SOL's
  `delete_solus_entry`), reason `identity_removed`. The stored `ssh` identity goes with the entry,
  so the delete works as a config write that drops every computer the entry named: the robot's
  topology is derived again, now from no stored config, which retires its membership edge to each
  of them. SOL's delete card says so in a "Robot computer" row: "`<n>` connected" becomes
  "disconnected: its sign-in, host key record, approved folders, found code and survey are
  cleared". The entry of a robot that is already deleted can still be deleted. That robot's
  delete released its computers already, so the entry delete derives no topology, and it
  releases a computer the entry names only when no robot holds it and it still has facts or
  survey rows.

When no live robot of the project holds the brain any more, the release:

- removes `ssh`, `host_key`, `approved_folders`, `code`, `software` and `clock` from the brain
  node. The node itself stays, live and bare;
- soft-deletes the `ros_node` and `ros_topic` entities its surveys recorded, and retires their
  edges;
- emits `hardware.host_released` `{brain_id, reason}`. It is the event of the member who deleted
  the robot, wrote the config or deleted the entry, or, when the writer names no member, of the
  member who had connected the computer.

A brain another live robot still holds is left alone. Releasing a bare brain again does nothing
and emits nothing. Any member who can edit a robot the team sees can do any of the three writes,
so a teammate can release a computer another member connected: that member's approved folders,
recorded code and survey rows go with it. Nothing changes on the robot computer or in the pin
file: the agent file and the pin line stay. As a backstop, a config write that adopts a brain node
no live robot holds drops the node's six facts, unless the writer is the member who connected it
(`inherited_attrs`).

After a release the computer's `host_id` is "Robot computer not found" for every host tool,
`hardware.connect_host` included, and `hardware.find_hosts` shows it as a search result at most.
Connecting it again takes a new Trust and pin card with a `target`, and the next survey records
its ROS names again.

Connecting a computer no robot holds starts from a clean record, even for the member who
connected it before. The connect that the Trust and pin card approves releases the brain first
(`connect_brain`): no approved folder, code row, software line, clock or survey row of the earlier
connection survives, and `ssh` and `host_key` are written anew, with a new `pinned_at`. When the
node still held any of them, `hardware.host_released` is filed with reason `identity_removed`, as
the member who reconnects: a reconnect has no reason of its own. After a release the node is
already bare, and the connect files no such event.

#### Events

Each carries ids and counts, never addresses, paths or file text. The project and team come from
the event envelope. `hardware.host_released` comes from the three writes that release a computer
(a robot delete, a config write, a CONFIG entry delete) and from a connect that clears what a
computer no robot holds still carried; "Releasing a computer" says whose event it is.

| Event                             | Payload keys                                                                                                                            |
| --------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- |
| `hardware.hosts_found`            | `count`, `sources`                                                                                                                      |
| `hardware.host_contacted`         | `port`, `source` (`named`, `port` or `mdns_far`)                                                                                        |
| `hardware.host_scan_rate_limited` | `limit` (`host_key_scan`)                                                                                                               |
| `hardware.host_pinned`            | `brain_id`, `key_type`, `prior_brain_id` (or null)                                                                                      |
| `hardware.agent_installed`        | `brain_id`, `python`, `offset_ms`                                                                                                       |
| `hardware.host_surveyed`          | `brain_id`, `items` (graph rows the survey wrote: entities and edges), `nodes`, `topics`, `dropped` (names and edges left out at a cap) |
| `hardware.host_code_found`        | `count`                                                                                                                                 |
| `hardware.host_folder_approved`   | `brain_id`, `approved`                                                                                                                  |
| `hardware.host_file_read`         | `brain_id`, `bytes`                                                                                                                     |
| `hardware.host_file_written`      | `brain_id`, `sha256`                                                                                                                    |
| `hardware.host_service_restarted` | `brain_id`, `scope` (`user` or `system`), `exit` (null for a system unit)                                                               |
| `hardware.host_released`          | `brain_id`, `reason` (`robot_deleted` or `identity_removed`)                                                                            |

#### Residuals

- A key scan of a computer the search found locally runs before its trust card, at the address
  and port the search found. So does the scan of a computer no robot holds that is connected again
  by `host_id` while its node still has its facts. What the search did not find that way waits for
  its contact card. Every scan is rate-limited.
- A computer already connected reconnects without a card: it is scanned, then probed with its
  pinned key.
- Two computers made from one disk image share host keys. With no `target`, a clone that answers
  the login at another address is taken for the connected computer: its saved address moves there,
  and the answer says `moved_from`.
- A computer that stops offering the pinned key's type reads as unreachable, not as a changed
  host key. ssh prints `Unable to negotiate with ...` at INFO level only and the runner uses
  `LogLevel=ERROR`, so a refused offer ends with exit 255 and no text: the `unreachable` outcome,
  "Solus could not reach the robot computer over SSH." A server that offers another key of the
  pinned type still gets ssh's changed-key banner and the `host_key_changed` sentence.
- Solus keeps no "Not now" list per robot computer: a declined device behind one is offered again.
- Candidates from `~/.ssh/config` skip its `Include` and `Match` blocks.
- A USB serial a robot chooses is a global ref. A serial can equal a laptop device's.
- Survey edges are "ever seen". A node that stops publishing keeps its edge: nothing retires a
  stale live edge automatically, and no route or SOL tool deletes a survey row. Only a release
  retires a brain's survey rows, and a row the robot names again after that comes back.
- A tool timeout says only that the tool timed out, not that the write, restart or install may
  have been applied, and no event records it. The backup of a write cut off that way is on the
  robot beside the file, but `restore_backup` does not know it. Nothing repeats silently: after a
  write that did land, another write of that file is refused until the file is read again, and
  every retry parks a new card.
- An approved command can still reach a robot computer. `code.exec` and `code.process_start`
  refuse `ssh`, `scp`, `sftp` and the `ssh-*` programs outright. `rsync`, `telnet`, `mosh`,
  `sshfs`, `sshpass`, `autossh`, `slogin`, `dbclient` and `plink` still run behind a card with the
  network and remote badges. `sshpass` and `autossh` wrap `ssh` and are not refused (user decision
  2026-11-21). An approved restart can move the hardware its unit drives, and an approved write
  changes the file it shows.

### Servo buses and guided steps (SOLUSDEV-326 P7)

Planned 2026-11-21 (SOLUSDEV-326 P7). Authority: ADR-043 and its 2026-11-21 clarification, the P7
checkpoint answers (all as recommended, plus the user's three additions of 2026-11-21), and
[the action gate](../contracts/action-gate.md) §Cards item 8. P7 is built and tested on fixtures
only. Nothing opens a real servo bus before P10.

Five tools, all registered only when the local setting `SOLUS_HARDWARE_BUS_WRITES` is on (built
2026-11-22, SOLUSDEV-326 P7-T13). Three are called by the model and park a card: `hardware.bus_write`,
`hardware.run_guided`, `hardware.save_calibration`. `hardware.guided_step` is parked by the server
and is never offered to the model. `hardware.calibration_file` is a read. The model never sends a
motor name, an ID or a register value to any of them. Solus derives each one from the sources below
and checks it against the driver's allowlist.

#### Where motor names and IDs come from

For a bus, Solus takes the motor table (`{name, id, model}` per motor) from the first source that
has one, in this order:

1. **An authorized repo config** for that kind of bus (the config's parser names the bus's
   driver), even when its IDs do not match what answers yet. New motors all answer at ID 1. With
   several, SOL passes `config_id`. A config a robot was already bound from is left out.
2. **Else the matching library definition.** A library platform whose `driver_id` is the bus's
   driver and whose parts are the motor model that answered (the LeRobot SO-101 for an STS3215
   bus: `so101-follower` or `so101-leader`). With more than one match, SOL passes `platform_id`.
3. **Else the card asks the person.** The call parks a Problem card "Name the motors on this bus"
   with a `field` "Motor names and IDs" (for example `shoulder_pan 1, shoulder_lift 2`) and no
   plan. The field starts empty, so its primary stays disabled until the person types, and the
   typed value is an edit: it becomes their answer turn (§Cards 5) and never approves anything.
   Its secondary, "Not now", rejects it and nothing runs. SOL then calls again with
   `answer_id`, the confirmation id of that card. Solus reads the names and IDs from the person's
   stored answer turn in that conversation, never from model arguments.

The model sends a source choice only (`config_id`, `platform_id` or `answer_id`, at most one),
never a name or a number. Every table is untrusted data, whatever its source: names match
`[A-Za-z0-9_.-]{1,40}`, IDs are unique and 1 to 253 (never 0 or 254), and there are at most 32
motors. Anything else is refused, naming the source ("The config `<label>` repeats ID 3."). An
unknown `config_id`: "That config is not one of your authorized sources." An `answer_id` that is
not the caller's answered card in this conversation: "That answer is not one of yours here."

#### Who may write

The writes run only in the local API, on this machine, while the serial owner hands it the port:
an adapter plugged into this computer, or one behind a robot computer the person connected
(§"Behind a robot computer", ADR-043 as clarified 2026-11-23).
A device qualifies when all of these hold (ADR-043 clarification (a)):

- It is enumerated on this machine now (`local.detect_devices()`, which opens nothing), or it is
  behind a robot computer (§"Behind a robot computer"). Neither, or bound only by hardware the
  caller cannot see: "That adapter is not connected to this computer or to a robot computer you
  connected." Plugged in here while the caller's own robot also names it behind a robot computer
  the caller connected: R17's words.
- This local API's machine is the caller's in the project (`ssh_hosts.require_owner`; otherwise
  404 `not_found`, "Machine not found").
- If it is bound to a robot or part: the caller can see it, and either the caller onboarded it
  (`attrs.onboarded_by`) or nobody is recorded (robots made before SOLUSDEV-326). Another
  member's: "Only the person who added it can change its motors." A device not added yet counts
  as the caller's.
- An unbound device has an inspection by the caller: "Inspect the device first: call
  hardware.inspect_device."
- The driver carries `bus_rules` ([architecture](../architecture/hardware-onboarding.md), "Servo
  buses"): "Solus cannot write to this device's bus."

The write tools are off unless the local setting `SOLUS_HARDWARE_BUS_WRITES=1` is on (default
off). Off, all five tools are unregistered: `hardware.bus_write`, `hardware.run_guided`,
`hardware.guided_step`, `hardware.save_calibration` and `hardware.calibration_file`. The person
turns it on, on purpose, for the first real write. Registration also needs a local runner and the
app's hub (`test_hardware_bus_registration.py`: "the bus tools need the setting and a local runner").

Writes, calibration and motion through a robot computer also need
`SOLUS_HARDWARE_REMOTE_BUS_WRITES=1` (`hardware_remote_bus_writes`, default off); while it is off,
only the caller's own robots are read for the answer: "Writes through a robot computer are turned
off on this computer. Nothing was written."

#### Behind a robot computer (SOLUSDEV-330 P12)

Solus code on this machine makes every check, write, read-back and the 10 Hz loop; the relay agent
only carries the bytes over the pinned SSH connection. Nothing on the robot computer writes to a bus
on its own.

Who may write or move through a robot computer, in this order, for an adapter that is not
enumerated on this machine:

0. The setting `SOLUS_HARDWARE_REMOTE_BUS_WRITES` is off: only the caller's own data is read (the
   robots they can see and onboarded that name the adapter behind a robot computer they
   connected). One found: "Writes through a robot computer are turned off on this computer. Nothing
   was written." (R12). None: R1. Nothing else is read or answered.
1. A robot or part the caller can see binds the adapter behind a robot computer. None, or only one
   the caller cannot see: "That adapter is not connected to this computer or to a robot computer you
   connected." (R1, the same words and code for both).
2. This local API's machine is the caller's in the project, as above.
3. The binding subject is a robot the caller onboarded: no onboarder recorded, or not a robot: "Add
   this adapter to your robot first: Solus writes through a robot computer only to an adapter on a
   robot you added. Nothing was written." (R15). Another member's, or any other subject that binds
   the same adapter and is not the caller's: "Only the person who added it can change its motors."
   (R16, nothing named).
4. The caller connected that robot computer, it is held and its pin on file is the record's:
   otherwise "Connect this robot computer yourself first" (R2) or onboarding's other words. Every
   live robot holding that computer must be the caller's, else R16. A relay agent that is missing or
   out of date: "Install the agent first (hardware.install_agent)" (R3).

Then the driver, the rules and the motors are checked as on this machine. An adapter plugged in here
that the caller's own robot also names behind a robot computer the caller connected is refused:
"This adapter is plugged into this computer, and your robot's config also names it behind a robot
computer: unplug one, or if you moved it here, change the robot's config first. Nothing was
written." (R17). A teammate's config naming the same adapter behind their computer changes nothing
for the caller and is never named.

Each card is approved only on the machine that parked it and toward the address it showed: the
stored target holds the computer's id, key, address, user and port and this API's machine node
(otherwise the card's changed words). A card parked before this change is answered with its changed
words: ask again.

A write starts only when the slowest of 8 pings to the relay is at most 100 ms, measured at park and
again at approval, and again before each guided step that writes (once more if the first 8 are
over, since the step's own status reads share the link), outside any database session; the delay
is shown, not compared. A step refused this way is not used up: its card is parked again, under
the operation's lock, only while the operation is live; if it ended meanwhile, the press answers
"These guided steps are over (Solus restarted, or they ended). Nothing was written." and no card is
parked. Over it: "The
robot computer answers too slowly for a write right now (slowest <b> ms of 8 tries; at most 100
ms). Nothing was written." (R4)

The relay drops a write that reaches it more than 0.5 s after it was sent (`until`, the robot's
monotonic time from an offset Solus learns from the relay's hello and from 8 pings at park,
approval, a routine's start, every 20 s while a guided operation holds the bus and every 30 s while
a session listens). The offset is the largest relay-clock-minus-reply-time of the pings, so it can
only err early: a write on a slow return leg may be dropped, a late one never lands. A dropped write and a dead link read the same: "The adapter stopped answering
during the write: it may have landed." and, on a routed card, "If it landed, it reached the robot
computer within 0.5 s of being sent." A routine's motion frame is checked once more just before
it leaves this computer, after the input resets it waited on have settled: it is not sent when a
Stop came, its permit ended (revoked, expired or replaced) or the session ended while it waited,
and its 0.5 s counts from that check.

The bus must be quiet: an open listens 0.25 s before anything is sent, and every input reset counts
what it threw away. During a write every reset's count is read before the next frame goes out, so a
byte nobody asked for stops the frame after it (when it arrives just before the first change frame,
that frame is stopped and the answer is the cautious R6b below). Steps on one held adapter run one
at a time (a status check waits for a write in progress), so no check can turn this off. A
read-only step is judged when it ends. A send is at most 256 bytes.

- Not quiet, or a stray byte before a write: "Another program is talking on this bus on the robot
  computer: stop it there first." + " Nothing was written." (R6).
- A stray byte during a register write: "Another program started talking on this bus on the robot
  computer during the write: it may have landed." [+ " The motor's memory may be left unlocked;
  power-cycle it." when the unlock was sent and not undone] + " It was not retried: check the motor
  before trying again." (R6b).
- Two motors at one ID are not another program: the bytes a check (or a write's refusal) threw away
  while finding them are those motors', and the answer is the check's own ("Replies collided: more
  than one motor is answering", or "Several motors answer at this ID."). A write to one ID that is
  stopped for such bytes before its first change frame asks again, as a read, whether more than one
  motor answers at that ID: if so the answer is "Several motors answer at this ID." and nothing was
  written; otherwise it is R6.
- An unlock whose read-back of the lock is lost reads as the link lost after the unlock (it may have
  landed, with the unlocked sentence), never "nothing was changed"; only a definite locked read-back
  keeps "the motor's memory would not unlock; nothing was changed". This holds on this computer too.
- The port is held on the robot (`busy`, `ebusy`): "That device is in use by another program on the
  robot computer." + " Nothing was written." (R7).
- The adapter is gone: "The adapter is no longer connected." + " Nothing was written." (R11).
- The adapter stops answering in a read-only step: "The adapter stopped answering." (+ " Nothing was
  written." where the tool adds it) (R11b).
- The relay is lost between the measure and the open: the relay's own fixed sentence (for example
  "Solus could not reach the robot computer over SSH.") + " Nothing was written." where the tool
  adds it (R11c).

A changed relay agent means each robot computer answers "Install the agent first
(hardware.install_agent)" until the person approves the install card again.

The card rows, appended after the tool's own rows (the bus write, guided, calibration and routine
cards; the card's title, body and `more` are unchanged):

1. "Computer": `<label>` (route `label`, "user@host").
2. "Path": `This computer → SSH → <label> → <adapter>` (route `adapter`, the device ref).
3. "Delay": a write `slowest <b> ms of 8 tries (at most 100 ms)`; a routine `typical <a> ms, slowest
<b> ms a bus exchange (<k> measured)`, typical and slowest to 0.1 ms (from `shown["delay"]`; the
   delay at park). A routine's stored `shown` always has `route` (null on this computer) and, only
   behind a robot computer, `delay` `{typical_ms, slowest_ms, measured}`; the delay is measured
   again at approval and is the one key allowed to differ; a routine card parked before P12-12
   reads changed.
4. "Be there": `Approve only beside the arm, with its power switch in reach.`
5. "If the link drops": a write `If it lands, it reaches <label> within 0.5 s of being sent; otherwise
it is dropped there.`; a routine `The arm holds its last goal with torque on. If <label> stops
answering, Solus cannot turn torque off: cut the servo power.`

Only these rows name the robot computer's login and address; refusals and logs say "the robot
computer".

#### The allowlist (approved in chat 2026-11-21, Q14)

Approved as drafted; no entry was added to `integrations/mcp` (P7 touched no fork file). The rules
live in the Feetech driver's `FEETECH_BUS_RULES` and in the API's gate.

STS3215 motors only (model register 777), protocol 0, at the bus's own rate.

| Field                    | Register                                      | Memory | Allowed values                                           | Checked first                                    | Asked for by                                   |
| ------------------------ | --------------------------------------------- | ------ | -------------------------------------------------------- | ------------------------------------------------ | ---------------------------------------------- |
| `id`                     | ID, address 5, 1 byte                         | EEPROM | 1 to 253, one of the chosen config's IDs; never 0 or 254 | exactly one motor answers, of the expected model | `bus_write`, a set-ID step                     |
| `torque_enable`          | Torque_Enable, 40, 1 byte                     | RAM    | 0 only (Q1)                                              | nothing                                          | `bus_write`, a torque-off step                 |
| `homing_offset`          | Homing_Offset, 31, 2 bytes (sign in bit 11)   | EEPROM | −2047 to 2047                                            | torque reads 0                                   | `save_calibration` only, values Solus computed |
| `min_limit`, `max_limit` | Min and Max_Position_Limit, 9 and 11, 2 bytes | EEPROM | 0 to 4095, min below max, never both 0                   | torque reads 0                                   | `save_calibration` only                        |

Around every EEPROM write, Solus itself, never on request: reads the model at that ID; sets the
memory lock (address 55) to 0 and reads back 0; writes; reads the value back (for an ID: the new
ID answers and the old one is silent); sets the lock back to 1 and reads it back (Q9). A value
already there is not written. Nothing is retried. Refused: every other register and model, ID 254
(everyone at once), SCS servos (Q22), Dynamixel (Q15), and baud (Q8 = A). Baud is always refused, at two layers: `hardware.bus_write`
refuses `baud` with "Changing the baud rate is not done here: the motors answer at 1,000,000 baud.",
and the driver refuses it with "Solus does not change a motor's baud rate." (as built 2026-11-22,
`1b72b459`: `FEETECH_BUS_RULES` carries no `baud` rule; the P7 fact-check's item 3 is fixed).

"The motors answer at 1,000,000 baud" is what a P7 card says about the rate. Torque on is P8's: it
drives the motor toward a stale goal, which is motion.

#### The tools

- `hardware.bus_write` (approval card) `{device_ref, id, field, value, config_id? | platform_id? |
answer_id?}` (the source choice as above). `id` is the motor's current ID (1 to 253; the schema
  admits 0, and the plan refuses it with "No motor answers at ID 0: use 1 to 253."). `field` is
  `id`, `baud` or `torque_enable`. Solus checks `value` against the field's rule: for `id`, one of
  the table's IDs and not the current one ("The motor is already ID n."); for `baud`, refused in
  P7 (Q8 = A) with the words above; for `torque_enable`, 0 only ("Turning torque on moves the
  motor; that comes with motion, not here."). Card "Approve: set motor ID 1 to 6" (or "Approve:
  turn torque off on motor 3"); primary "Set the ID" or "Turn torque off"; secondary "Cancel". The
  body names the device chip, the motor, the field, the value and the rule's consequence. A
  torque-off card's more text starts "The arm goes limp and can fall: hold it." Rows: Device, Motor
  ID, Field, Value and, for an EEPROM field, "Unlock its memory" and "Lock it again". Receipt
  "Motor 1 is now ID 6" (or "Torque is off on motor 3"). On approval, Solus checks the target
  again, opens the bus, and for an ID write requires exactly one responder, at `id`: "Connect only
  the motor you want to change: 2 answer." / "The motor that answers is at ID 3, not 1." Answers
  `{field, id, before, after, verified, skipped}`, and the event `hardware.bus_written` carries
  `field`, `verified`, `skipped` and `routed` only. A refused write wrote nothing. An uncertain one names what
  may have changed and is never retried ("…It was not retried: check the motor before trying
  again.").
- `hardware.run_guided` (approval card) `{device_ref, config_id? | platform_id? | answer_id?,
steps}`. `steps` is 1 to 16 of `{title, say, check?, write?, motor?, record?, primary?,
alternative?}`; `primary` is required on a step that does not write (a write step's is Solus's own).
  `title` is at most 60 characters and 8 words, `say` at most 240, labels at most
  24, each one line. `check` is one of `exactly_one_responder`, `responders_equal`,
  `torque_is_off`, `joint_moved` (`position_near` is P8's). `write` is `set_id` or `torque_off`.
  `record` is `middle` or `range`. What Solus derives:

  - `set_id` needs `motor` (a name in the table). Its value is that motor's ID; a second `set_id`
    for one motor is refused, and so is a `set_id` whose ID is above an earlier step's ("Set the
    motors' IDs from the highest to the lowest (gripper first, ID 1 last): a new motor answers at
    ID 1."): an already-set ID 1 cannot be told from a new motor. Its check is forced to `exactly_one_responder` (IDs 1 to 12 plus the
    table's, not the IDs set by earlier steps, of the motor's model). Its primary is "Set it to
    ID 6". Its Solus line: "Writes ID 6 to this motor's memory."
  - `torque_off` targets every motor in the table. Its check is forced to `responders_equal`.
    Its primary is "Turn torque off". Its line: "Turns torque off on 6 motors: the arm goes limp
    and can fall; hold it."
  - `record: middle` forces `torque_is_off`; `record: range` forces `joint_moved` and shows which
    joints have not moved yet. At most one of each, middle before range.
  - `alternative` only on a step that does not write. A write step's second button is always
    "Stop".
  - SOL's words may not imitate an approval or Solus's own words: "A step's words cannot imitate
    an approval or Solus's own words."
  - A second running operation of the person, or on the adapter: "Finish or stop your running
    guided steps first."

  Card title "Approve: set 6 motor IDs", "Approve: turn torque off and calibrate" or "Approve:
  <n> guided steps". Rows: Device, Motors (source and count), then one row per step with its
  check and its writes ("writes: unlock, ID → 6, lock"); at most 50 rows. Primary "Approve",
  secondary "Cancel", no receipt (the last step carries it). On approval Solus checks that the
  device, its identity and the gate are what the card showed ("This adapter is not the one the
  card showed. Nothing was written."), opens the bus under the serial owner, starts the operation
  and parks step 1. Answers `{operation_id, steps, first}`.

- `hardware.guided_step` (step card, server-driven). Stored arguments `{operation_id, step}` only;
  the model's schema is empty and a model call to it is refused as an unknown tool. The server
  parks one step at a time in the plan's conversation, with a preview built from the stored plan
  alone and the usual 30-minute TTL. It is decided through `POST .../sol/confirmations/{id}`:

  - Approve re-runs the step's check and performs only the step's stored write. Ok: the next step
    parks; the last step ends the operation `done` and carries the plan's receipt ("6 motor IDs set"
    / "calibration readings taken"). A failed check on a step that does not write (a plain step or a
    record step) repeats it, with the check's line on the card. A failed check on a writing step
    ends the operation (`check_failed`) with the check's own line, for example "2 motors answer (IDs
    1, 2): connect only one" (the words come from `livebench/hardware/bus_checks.py`), and nothing
    is written. A step that is not the current one ends it (`mismatch`: "That is not the current
    step, so the guided steps ended. Nothing was written."). A write that may have landed ends it
    (`uncertain`), with the write's own words, for example "The write did not confirm in time and
    may have landed. It was not retried." This includes an adapter, or a robot computer's link, that
    is lost DURING the step's write: the step reports that its write may have landed (after a
    torque-off, with "The arm is now limp: support it."), not "Nothing more was written.", and the
    status poll does not end the operation while a step is being approved (SOLUSDEV-330). An adapter
    or link that goes away between steps ends it (`mismatch`): "The adapter went away. Nothing more
    was written." If the step's write confirmed before the loss, the operation goes on: the next
    status read of a step that reads the bus ends it that way, and a step with no check ends at its
    press or when its card expires (its status poll reads nothing). An approval that is cancelled while its write is in flight (the app
    disconnected, or the tool's 30 s bound) ends the operation (`uncertain`) and Solus says in the
    thread "The guided steps ended: The write did not confirm in time and may have landed. It was not
    retried. Nothing more was written." (after a torque-off with the limp line); a link lost after
    that adds nothing. While a step is being approved, the timer and a deleted conversation leave the
    operation to that press, which reports its own end; past the 60-minute cap plus 10 s the timer
    ends it anyway. If the operation was ended (a restart, or that cap) while a step's write was in
    flight and the write confirmed, the press says "The step's write confirmed, then the guided steps
    ended." (with the end's own detail); if the write may have landed, the press keeps its own words
    and adds the end's. Stated: if the operation ends while the NEXT card is being parked after a
    confirmed write (only a restart or that cap), the press still says "Nothing was written.". Another end word is
    "The motors did not answer, so the guided steps ended."
  - Reject is the card's second button, "Stop" or the plan's alternative. It ends the operation
    (`stopped` or `alternative`) and frees the adapter at once. A reject of a pending step is not
    counted against the decision frequency cap, and its HTTP request uses its own bucket at the read
    limit (1200 a minute), not the 120-a-minute write bucket. A repeat reject of a card that has
    already been decided is capped (`429 frequency_cap`) and adds no turn.
  - Limp line (the spec and the user's answer: "The arm is now limp: support it."). It is built for
    the plan's last-step receipt, for an end no press made (time-out, restart, a deleted
    conversation), and for a Stop press, whenever a torque-off write ran (as built 2026-11-22,
    `1b72b459`). A Stop's decision summary says "stopped by you after N steps that wrote to the
    motors" or "stopped by you before any step wrote to the motors" (not "rejected by you; nothing
    was applied"), with the limp line after it when a torque-off write ran. `on_declined` returns
    `{wrote_steps, limp}` for the decision turn.
  - Over (restart, timeout, ended): "These guided steps are over (Solus restarted, or they
    ended). Nothing was written."

- `hardware.save_calibration` (approval card) `{robot_id, operation_id}` or `{robot_id, source_ref}`
  (`robot_id` is required in both forms; the schema's `oneOf` demands exactly one source). From an
  operation: its readings, kept 30 minutes after it ended `done` with middle and range recorded
  ("Those readings are gone (kept 30 minutes) or incomplete: calibrate again."). From a file: one of
  the member's authorized sources, parsed by the codec of the config the robot was bound from; its
  motor IDs must equal the robot's ("The file's motor IDs (1-6) do not match `<robot>`'s (1-5).")
  and its values must pass the rules. Solus computes the values; the model sends none. One row per
  joint "`<name>` · ID n" → "offset o · range lo–hi" (plus "full turn" for a wrapped joint). Card
  "Approve: save this calibration", primary "Save", secondary "Redo", receipt "`<robot>`:
  calibration saved". On approval, per motor: torque must read 0 ("Turn torque off first"), then
  offset and limits are written and read back, then the part's `PartCalibration` is written
  ([hardware config](../schemas/hardware-config.md), "A saved calibration"). A motor that fails is
  named, and its motor and config are left unchanged; the verified ones stay saved, and a partial
  save carries no receipt. One motor's write has 10 s (`MOTOR_DEADLINE_S`), on this computer and
  behind a robot computer: past it that motor reads "The write did not confirm in time and may have
  landed. It was not retried. Its motor may have changed; its config was left unchanged.", it is not
  retried, and each later motor is not written and reads "Not written: an earlier motor did not
  confirm in time. Its motor and config were left unchanged." A motor written whose config then
  fails to save is named as "Its motor was written but its config was not saved: it changed
  meanwhile." The card also has an "Each motor" row: "unlock its memory, write, read back, lock it
  again". From an operation, the readings are bound to the project and adapter (`device_ref`) they
  were taken on: readings from another adapter or project are refused in plain words ("Nothing was
  written."), so a leader arm's readings cannot land on a follower. The card carries a "Readings"
  row naming the source ("Guided steps on `<device_ref>` at HH:MM" or "File `<source_ref>`"), kept
  in `shown`. Readings are good for one save: they are dropped once saved with no failure, and a
  second card parked from them is refused at approval.
- `hardware.calibration_file` (read, no card) `{robot_id}` → `{path, content, sha256, next}`. For
  a robot the member can see, bound from a repo config whose parser has a calibration file, with a
  saved Solus calibration on every joint. `path` is `calibration/robots/<name>/<id>.json` in the
  workspace; `next` says to write it with `machine.write_file` and to set
  `HF_LEROBOT_CALIBRATION` to `<workspace>/calibration`. That write always parks its card, and its
  card has one row saying whether the text is exactly what Solus composed; a changed text is
  refused: "This file is not the calibration Solus composed. Call hardware.calibration_file again
  and write exactly what it returned." Refusals: "Save a calibration first."; "Solus knows no
  calibration file for this robot's config."

#### The step status route

`GET /api/v1/projects/{project_id}/hardware/guided/{confirmation_id}/status` →
`{data: {line, ok, done, total} | null}`. Member role. The row must be the caller's own
`hardware.guided_step` row in this project, else 404 `not_found` "No such action.". `null` when its operation is not running or
the row is not the current step. It reads memory only, never the bus. The app reads it every
second while a step card shows, and disables the primary while `ok` is false.

#### An operation's life

- One running operation per person and one per adapter.
- The serial owner holds the adapter for it (purpose `bus_operation`, busy words "a guided hardware
  step is using it") from approval to the end. A held adapter refuses the operation, the person's
  own Live Bench session included: "Live Bench has this adapter open. Stop it there first."
  Writing between a live session's reads is P8's motion port, not this hold (§"Motion routines
  (SOLUSDEV-326 P8)"). A bus write, a guided run, a calibration save or a board flash is refused while a routine moves the arm: "A routine is moving
  this arm: press Stop first. Nothing was written."
- While a step with a check is current, Solus runs the check every second (`joint_moved` every
  0.1 s) and keeps the line. The poll never writes.
- Each step row has its 30-minute TTL; the operation has a 60-minute cap from approval. A timer
  ends it past either. An API restart ends every operation, and the next start expires its pending
  step row. Shutdown ends them all and frees every adapter.
- End reasons: `done`, `stopped`, `alternative`, `check_failed`, `mismatch`, `uncertain`,
  `timeout`, `restart`, `conversation_deleted`. An end no press reports (timeout, restart,
  conversation deleted) expires the pending row and writes the Solus turn "The guided steps ended:
  `<reason>`. Nothing more was written."
- A step card resumes SOL only once its operation has ended. Any other step resume is 422 "This
  step did not end its guided steps." The resume prompt names Solus facts only.

#### Events

Each carries ids, counts and reasons, never calibration values. They are stored only for users who
consented to data collection (ADR-011). The confirmation row, the decision turn, the outcome row
and the log line exist for everyone (ADR-043 clarification (c)).

| Event                        | Payload keys                             |
| ---------------------------- | ---------------------------------------- |
| `hardware.bus_written`       | `field`, `verified`, `skipped`, `routed` |
| `hardware.guided_started`    | `steps`, `writes`, `routed`              |
| `hardware.guided_step`       | `step`, `ok`, `wrote`, `routed`          |
| `hardware.guided_ended`      | `reason`, `steps_done`, `routed`         |
| `hardware.calibration_saved` | `joints`, `written`, `failed`, `routed`  |

The three guided events carry no `operation_id` in their payload (as built, 2026-11-22), so they do
not name the operation; their payloads are counts and reasons only.

`routed` is true when the write went through a robot computer.

#### Residuals

- Every fixture is AUTHORED from vendor documents, except the read goldens recorded on
  2026-08-16. The tests prove Solus's model of a servo, not the servo.
- Unverified until P10: that the memory lock keeps a write across power-off, which ID answers an
  ID write, what two motors at one ID look like on the wire, and scan timing on the CH343 adapter.
- Rate limits, as built: a Stop (a reject from the decide route) has its own bucket at the read
  limit, 1200 a minute (`core/ratelimit.py`); other decide writes share the 120-a-minute write
  bucket. A repeat reject of a decided card is capped by the decision cap (`429 frequency_cap`).
- Open items found by the P7 fact-check (2026-11-22 status):
  1. Fixed (`1b72b459`): the limp line shows on a Stop press (see the guided-steps section above).
  2. Fixed (`1b72b459`): the Stop's decision summary counts the steps that wrote.
  3. Fixed (`1b72b459`): no `baud` rule remains in `FEETECH_BUS_RULES`; baud is refused at both layers.
  4. Open: the step deadline (`STEP_DEADLINE_S`, 10 s) is soft: a timed-out write thread still holds
     the bus handle's lock, so the deadline is bounded by the 50 ms bus timeout, not by 10 s.
  5. Fixed (`1b72b459`): `config.py`'s comment on `hardware_bus_writes` names the setting, a local
     runner and the hub.
- A step left open holds the adapter for up to 60 minutes; Live Bench says busy meanwhile.
- An early press on a write step ends the whole plan. The disabled primary is the guard; a lagging
  status line can still let a fast press through.
- Behind a robot computer (SOLUSDEV-330 P12), the accepted limits (Q7 1, 2, 4 and 5; 3, 6 and 7
  are under the routines' Residuals):
  - Solus cannot check where the person is (the card's "Be there" row).
  - If the robot computer stops answering, Solus cannot turn torque off: cut the servo power. The
    servo's own protection may drop the arm minutes later.
  - A foreign master is caught at open, at a routine's start and by any byte left for Solus to
    throw away; a frame that overlaps Solus's own shows only as a failed read; one that stays
    silent as another user is invisible (proven by
    `test_foreign_frame_overlapping_a_read_fails_it`).
  - A compromised robot computer can falsify every reading and read-back that crosses it, and move
    the arm without Solus; records say `routed`. Solus itself never writes a goal outside the
    stored calibrated range (the span rule, §"Stops and end reasons").
- An adapter moved from the robot computer to this computer is refused (R17) until its robot's
  config names it here.
- Not measured here: real round trips to a Pi 5 or a Jetson Orin Nano, an FTDI adapter's latency
  timer, and whether the SSH user may open the port (`dialout`).

### Motion routines (SOLUSDEV-326 P8)

Planned 2026-11-22 (SOLUSDEV-326 P8-T0). Authority: ADR-043 (points 1 to 5 and the 2026-11-21
clarification), ADR-014 with its 2026-11-10 amendment and the 2026-11-15 amendment (a sim Run's
routine replays only through `hardware.run_routine`), [the action gate](../contracts/action-gate.md)
§Cards item 8, and the P7 section above. Built on fixtures only: nothing moves a real servo before
P10, and the motion register addresses stay unverified until then. Registered only with the local
setting `SOLUS_HARDWARE_BUS_WRITES=1`, like the P7 tools.

Two tools. `hardware.run_routine` is called by the model and parks a static approval card. Its
`from_sim_run` form is an argument of the same tool, not a second tool (prompt budget). The
server-driven `hardware.routine_running` row parks when a routine starts. It is never offered to the
model, and a model call to it is refused as an unknown tool, as `hardware.guided_step` is. Neither
tool is on an auto-run list, neither is an owned routine, and both are refused in Guide mode.

#### Arguments

`hardware.run_routine` takes exactly one of these shapes. `oneOf` is enforced, and unknown keys are
refused. `robot_id` is required in each.

- `{robot_id, routine: "jog", joint, by, speed?}`. `joint` is a part entity id; `by` is signed, in
  the joint's unit; `speed` is in the joint's unit per second and is optional.
- `{robot_id, routine: "sweep", sweep: {joint, lower, upper, speed}, duration_s}`. `lower` is below
  `upper`.
- `{robot_id, routine: "joint_trajectory", duration_s, waypoints}`. `waypoints` is 1 to 16 of
  `{t_s, positions}`. Each `t_s` is within 0 to `duration_s`, and the times are strictly ascending.
  `positions` is `[{joint, position}]` with the same joint set in every waypoint, 1 to 8 joints.
- `{robot_id, from_sim_run}`. The run id of a sim Run, §"from_sim_run" below.

Units are the joint's Live Bench unit: degrees for a DEGREES calibration, percent of the calibrated
range for a range mode. Positions are absolute; `by`, `speed` and `sweep.speed` are relative or
per second in that unit. The model never supplies a bound, a servo id, a register, a tick or a joint
name other than a part entity id, which Solus checks against the robot's bus map. `duration_s` is
a number of seconds. The tool description is at most 240 characters.

#### What Solus derives (at park, and again at approval)

Solus derives everything below from stored sources, never from the model's arguments. Park and
approval run the same derivation (§"What approval runs").

1. **The caller's own live session.** An active real Live Bench session of the caller, same project,
   on the robot's adapter; behind a robot computer, the caller's own session of this robot whose
   first device is that computer and which holds the adapter (a robot computer is never the bus a
   routine moves). Another member's session gets the same words, so the refusal leaks nothing.
2. **The bus gate.** The P7 `bus_target` gate on the robot's adapter (the owner or onboarder rule;
   on this machine, or behind a robot computer the caller connected: §"Behind a robot computer"; a
   routine there also needs a measured fit, §"Refusals (exact words)": R5, R19).
3. **Each joint.** Its servo id from the bus map, its calibrated span (`range_max` minus
   `range_min`, or a full turn), its config limits (`position_min_<unit>`, `position_max_<unit>`,
   `velocity_max`, see [hardware config](../schemas/hardware-config.md), "Motion reads") and the start
   pose, which is the session's latest readings. A joint without a calibrated range is refused.
4. **The bounds.** Each joint's bound is the intersection of the request, the config position
   limits, and the calibrated range shrunk by 5 % of its span at each end.
   - The caps in `livebench/src/livebench/recognition/active.py` **refuse** a request above them:
     the magnitude from the start pose is over 0.2 of the calibrated span, `duration_s` is over 5,
     a trajectory segment is faster than 0.2 of the span per second, there are more than 8 joints,
     or more than 16 waypoints.
   - A target beyond a config limit or beyond the margin is **clamped** to the bound that won. The
     card shows `requested → used` and says which bound won ("a limit from config wins").
   - A jog or sweep speed above the config `velocity_max` is clamped down, and shown. A trajectory
     segment faster than the config `velocity_max` is refused ("faster than its config allows"),
     since a trajectory's speed is not clamped (fix round 2A).
   - Built (fix round 1): a start inside the edge margin is allowed (an arm may rest there), and a
     move is allowed only away from the edge: a target that a clamp would turn around is refused
     ("at its limit").
5. **Torque limit** 50 % of the register's full scale, shown on the card.
6. **Findings.** An open warning or critical finding on the robot or any of its parts refuses.
7. **Run limit.** Four active runs refuse ("Four runs are already active. Stop one first.").
8. **One routine** per person and per adapter.
9. **Start pose drift.** At approval, a joint whose start pose moved more than 2 % of its span since
   park refuses.

#### Refusals (exact words)

Words in quotes are exact. A refusal writes nothing.

| Condition                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     | Words                                                                                                                                                                                                                                                                                                                                                                                             |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| No own live session on the adapter                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            | "Connect <robot> on Live Bench first: the run needs its live readings to stop safely."                                                                                                                                                                                                                                                                                                            |
| Adapter held by something else                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                | The P7 words for the holder (for example "a guided hardware step is using it")                                                                                                                                                                                                                                                                                                                    |
| Robot's session already being recorded                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        | "Stop the recording of <robot> first: a routine files its own run. Nothing moved." (SOLUSDEV-330, decided 2026-11-23)                                                                                                                                                                                                                                                                             |
| A joint the routine moves is not listened to by the caller's bench session                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    | "Put every joint this routine moves on Live Bench first." (SOLUSDEV-330, decided 2026-11-23: a parts session, or a joint with no reading yet)                                                                                                                                                                                                                                                     |
| Robot computer: writes through one are turned off (R12)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       | "Writes through a robot computer are turned off on this computer. Nothing was written."                                                                                                                                                                                                                                                                                                           |
| Robot computer: the adapter is not on a robot the caller added (R15)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          | "Add this adapter to your robot first: Solus writes through a robot computer only to an adapter on a robot you added. Nothing was written."                                                                                                                                                                                                                                                       |
| Robot computer: the link is too slow for the joints this routine moves (R5)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   | "The robot computer answers too slowly to move <n> joints at 10 Hz (<e> ms a bus exchange; at most <m> ms for this routine): move fewer joints or use a wired link. Nothing moved."                                                                                                                                                                                                               |
| Robot computer: fewer than 64 bus exchanges measured yet (R19)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                | "Solus is still measuring the link to the robot computer: try again in a few seconds. Nothing moved."                                                                                                                                                                                                                                                                                             |
| Robot computer: the slowest of 8 pings is over 100 ms at the start (R4b)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      | "The robot computer answers too slowly for a routine right now (slowest <b> ms of 8 tries; at most 100 ms). Nothing moved."                                                                                                                                                                                                                                                                       |
| Routine on this computer, a joint whose current calibration the caller saved through a robot computer (R22: decided by the caller's save that wrote the part's current config version of its current config entry (versions restart at 1 when an entry is deleted and made again), read from the `calibration.saved` history row that save's run writes in its own transaction, naming the entry (routed refuses, local clears; when two such rows match, a routed one refuses; a row naming no entry or another entry decides nothing); a card is approved before it runs, so an approved save that wrote nothing decides nothing. When no save of the caller's wrote the current version (a later edit moved it, the save's outcome cannot be read, or its row was written before rows named the entry), any approved routed save of the caller's on that source and part refuses: fail closed; a teammate's never refuses) | "<joint>'s calibration was saved through a robot computer: save it again with its adapter on this computer first. Nothing moved."                                                                                                                                                                                                                                                                 |
| Robot computer: another program talks on the bus at the start (R6, routine)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   | "Another program is talking on this bus on the robot computer: stop it there first. Nothing moved."                                                                                                                                                                                                                                                                                               |
| Robot computer: no bus exchange within 1 s of the quiet pause                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 | "The adapter stopped answering. Nothing moved."                                                                                                                                                                                                                                                                                                                                                   |
| Robot computer: a ping or settle fails at the start                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           | the relay's own fixed sentence (for example "Solus could not reach the robot computer over SSH.")                                                                                                                                                                                                                                                                                                 |
| Not the adapter's owner or onboarder                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          | "Only the person who added it can change its motors." (P7 words)                                                                                                                                                                                                                                                                                                                                  |
| Robot not visible                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             | 404 `not_found`, "No such robot."                                                                                                                                                                                                                                                                                                                                                                 |
| Guide mode                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    | "This turn only explains: Solus does not move hardware here. Describe the routine and its steps instead."                                                                                                                                                                                                                                                                                         |
| Joint not on this robot                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       | "<part id> is not a joint of this robot." (the part's entity id, as the model sent it)                                                                                                                                                                                                                                                                                                            |
| Joint not calibrated                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          | "<joint> is not calibrated: Calibrate it first." (`<joint>` is the joint's label)                                                                                                                                                                                                                                                                                                                 |
| Joint has no reading yet                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      | "<joint> has no reading yet."                                                                                                                                                                                                                                                                                                                                                                     |
| Joint outside its limits at start                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             | "<joint> is outside its limits: move it by hand first." (a start inside the edge margin is fine)                                                                                                                                                                                                                                                                                                  |
| Joint at its limit, move toward the edge                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      | "<joint> is at its limit: it cannot move that way."                                                                                                                                                                                                                                                                                                                                               |
| Config speed limit not a positive number                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      | "<joint>'s speed limit in its config is not a positive number: fix the config first."                                                                                                                                                                                                                                                                                                             |
| Joint has no room to move between its bounds                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  | "<joint> has no room to move."                                                                                                                                                                                                                                                                                                                                                                    |
| Speed above zero                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              | "A speed must be above zero." (and "<joint> has no usable speed: refused.")                                                                                                                                                                                                                                                                                                                       |
| Segment faster than the config allows                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         | "<joint> would move faster than its config allows (<velocity_max> <unit>/s): slow the routine down."                                                                                                                                                                                                                                                                                              |
| Adapter busy with another write                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               | "The adapter is busy with another write: try again in a moment."                                                                                                                                                                                                                                                                                                                                  |
| Bus write, guided run, calibration save or board flash while a routine moves the arm                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          | "A routine is moving this arm: press Stop first. Nothing was written." (the same words for a bus write, a guided run, a calibration save and a board flash; code: `ROUTINE_MOVING_WORDS`)                                                                                                                                                                                                         |
| Routine stopped before it started                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             | "The routine was stopped before it started." (the start's outcome, nothing moved)                                                                                                                                                                                                                                                                                                                 |
| Magnitude above the cap                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       | "<joint> would move more than 20% of its range: a routine may not."                                                                                                                                                                                                                                                                                                                               |
| Segment faster than the cap                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   | "<joint> would move faster than 20% of its range a second: a routine may not."                                                                                                                                                                                                                                                                                                                    |
| Duration above 5 s                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            | "A routine lasts at most 5 seconds."                                                                                                                                                                                                                                                                                                                                                              |
| More than 8 joints                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            | "A routine moves at most 8 joints."                                                                                                                                                                                                                                                                                                                                                               |
| More than 16 waypoints                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        | "A routine has at most 16 waypoints."                                                                                                                                                                                                                                                                                                                                                             |
| Waypoint times not ascending within 0 to duration                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             | "Waypoint times must rise from 0 to the duration."                                                                                                                                                                                                                                                                                                                                                |
| Sweep bounds not ordered                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      | "The sweep's lower end must be below its upper end."                                                                                                                                                                                                                                                                                                                                              |
| Open warning or critical finding                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              | "Clear the open warning on <robot> first: Solus does not move it while one is open."                                                                                                                                                                                                                                                                                                              |
| Four runs active                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              | "Four runs are already active. Stop one first."                                                                                                                                                                                                                                                                                                                                                   |
| Another routine on this adapter                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               | "A routine is already running on this adapter. Stop it first."                                                                                                                                                                                                                                                                                                                                    |
| Own routine on another adapter                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                | "You already have a routine running. Stop it first."                                                                                                                                                                                                                                                                                                                                              |
| Start pose moved at approval                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  | "The arm moved since this card; ask again."                                                                                                                                                                                                                                                                                                                                                       |
| Config or readings changed at approval                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        | "What this card showed has changed. Nothing moved."                                                                                                                                                                                                                                                                                                                                               |
| Routine failed to start on this computer                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      | "The routine did not start. Nothing moved."                                                                                                                                                                                                                                                                                                                                                       |
| Routine failed to start behind a robot computer                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               | its own words: R19 or R5 (the fit is checked again), R4b, R6, "The adapter stopped answering. Nothing moved.", the seam's session words ("Connect the robot on Live Bench first.", "Nothing is connected on that adapter.", "Live Bench is paused on that adapter."), "A routine is already running on this adapter. Stop it first." or the relay's own sentence; the Run is closed `not_started` |
| Done pressed while moving                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     | "Still moving: press Stop to stop it."                                                                                                                                                                                                                                                                                                                                                            |
| Sim run not found or hidden                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   | 404 `not_found`, "No such sim run."                                                                                                                                                                                                                                                                                                                                                               |

The sim-specific refusals are in §"from_sim_run".

In R5, `<n> joints` reads `1 joint` for one; `<e>` is the figure of the term that refused,
rounded up: the prepare's average round trip (its cost divided by 46J, which is r95 before a write
is measured), the tick's time an exchange (`(fit − others_ms) / (2J + 1.2N)`), or the larger when
both refused, so it is always above `<m>`; and `<m>` is
`min(floor((80 − others_ms) / (2J + 1.2N)), floor(500 / (46J)))`
([architecture](../architecture/hardware-onboarding.md), "Motion"): a routine is refused (R5) when
J × (w95 + r95) + 1.2 × N × r95 + others_ms exceeds 80 ms, or when its prepare (23 bus exchanges a
joint, the most the servo plugin's prepare makes: 22 with torque off, 23 with torque already on,
each under a change step, so every exchange first waits one relay round trip for its input reset's
reply, where a sweep read costs one. The gate times a change-step write from before that settle to
its reply, so a measured write already holds it. That is J × (18 × 2 × r95 + 5 × max(w95, 2 ×
r95)): 18 reads at two sweep reads each, and 5 writes at the larger of the measured write and two
sweep reads, each settle counted once) cannot finish within 0.5 s, and R5's "at most <m> ms" is the
smaller of the two bounds. A joint's prepare makes at most 23 bus exchanges (18 reads and 5 writes
with torque already on, 22 with torque off), and the fit bounds 23 exchanges a joint at two round
trips each (the exchange and its settle), counting a measured write's settle once. R5's "<e> ms a
bus exchange" is that prepare's average round trip when prepare is what refused, and the tick's
time an exchange when the 80 ms term refused; its "at most" is always under it. Two limits of
that bound, as built: in the fresh state (fewer than 64 writes measured) the bound can sit 1 to 4
ms (under 0.5%) under the prepare measured in the lock, which includes about 0.1 to 0.2 ms of
local work between exchanges that the gate does not time; and for about 2 s after a routine, the
goals' read-backs (two round trips each) fill the reads ring, so r95 reads high and a fit run then
may refuse a routine that would fit (it fails closed: a refusal, never an unsafe admit). The
quiet check at a routine's start (R6) pauses the
session's sends and judges the bus after the input reset of an exchange begun after the pause
began is settled (an exchange already in flight when the pause began does not count). The other
refusals behind a robot computer are in §"Behind a robot computer".

#### The approval card

- Kind `approval`. Title "Approve: <form>", at most 8 words, where the forms are "Approve: jog <joint>",
  "Approve: sweep <joint>", "Approve: move <joint>" (one joint in a trajectory), "Approve: move <n>
  joints" and "Approve: replay sim run". A joint's label is cut to 24 characters first, and a label is
  untrusted text, printed as text.
- Body, at most 2 lines: "<robot>: <joints, cut to 60 characters> · <duration> s. This moves the arm."
- Rows, as built: one per joint, label `<label>`, before `<start> <unit>` (the start pose), after
  `<lower> <unit> to <upper> <unit>` (the range the routine may use, the bounds it won), with
  " (requested <lower> to <upper> <unit>; limited by <bound>)" added where a request was clamped
  (`<bound>` is `config`, `cap`, `calibration` or `request`). Then "Duration" (`<n> s`), "Speed"
  (`<label> <speed> <unit>/s`, comma-separated), "Torque limit" (`50%`, no space), and "Stops"
  ("Stop, a warning, a gap in readings"). The tracking error is not in the row; it still ends a
  routine (`tracking`). At most 50 rows (the `BusCard` bound). The "more" text reads "Solus checks
  again on approval, writes every move itself, and Stop holds the arm."
- A sim routine adds its rows after these: "Sim run" ("<provider> <family> <version>, <date>"),
  "Sim prediction" ("No sim result is recorded for that run." when no rung-4 fact exists), one
  "Sim <joint>" row per joint ("target <x> rad, final <y> rad, error <z> rad"), and "Assumption"
  ("Assumes the sim zero is this joint's calibrated middle."). The body adds a second line "Sim is
  evidence, not proof of safety."
- Primary "Move the arm" (it names the physical effect, ground rule 3). Secondary "Cancel", which
  rejects and runs nothing.
- No receipt. The approval starts a routine that may be stopped, so the success word waits for the
  end. A `done` end's "Done" press gives the receipt (above).
- Example (spec card #13, "each joint 5 degrees and back"): title "Approve: move 3 joints", body
  "<robot>: shoulder_pan, elbow_flex, wrist_flex · 4 s. This moves the arm.", rows per joint with the
  5-degree out and back, duration 4 s, torque limit 50%, Stops.

#### What approval runs

Approval runs the stored arguments only. The model's second call supplies nothing new.

1. **Re-derive.** Every item of the derivation above is run again. Anything that differs from the
   stored `shown` plan, or a start pose drift over 2 %, refuses with "What this card showed has
   changed. Nothing moved." (or the drift words above).
2. **Start the Run.** `runs` service `start_run` on the caller's session, origin `live`, name
   "Routine: <summary>", with `manifest.routine` (§[bench-runs](bench-runs.md)). It starts before the
   first motion write, so the whole motion is recorded.
3. **Park the running row** (`hardware.routine_running`, below) and start the routine's driver
   loop through the local seam.
4. **Prepare.** For each joint, read the present position, then write and read back: goal := present,
   torque limit := 50 %, acceleration and goal speed (fixed non-zero caps), torque on. A failure stops
   the routine with `prepare_failed` before any goal is written.
5. **The driver loop.** A thread writes goal positions at 10 Hz. Each goal is at most one tick of
   capped speed ahead of the last, and each is read back. A read-back that does not match ends the
   routine with `uncertain`. Nothing is ever retried.
6. **Hold.** At the end, the goal is written as a fresh present reading (read now, inside the
   hold), and read back. If that read fails, the latest sweep is used instead and the outcome says
   so ("The hold used the latest sweep: the fresh read failed."). Torque stays on.
7. **Stop the Run**, filing the manifest with `end_reason`, then settle the running row (below).

The spec's order listed the Run after the hold. The Run starts first here so that the Run covers
the motion. That is the one change in order (decided by the orchestrator, P8 brief decision 3).

#### Stops and end reasons

Stop, a warning, a gap and the rest all end the loop at its next tick. None of them waits for a
write to finish.

| Reason                 | Cause                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| ---------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `done`                 | The motion finished and the hold read back.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `stopped`              | Stop pressed: the running row's reject, or the Live Bench Stop. A Run's own Stop on the Runs route also stops the routine that filed it, and so does closing the bench session its Run records (any caller of `close_bench_session`: the session Stop route, SOL's `bench.stop_session`): the arm holds where it is and the routine files its Run. Behind a robot computer, a goal still waiting on the link when Stop is pressed is never sent; when the runner is held up past the registry's 2 s wait, the Run is filed and the routine's permit revoked: no frame leaves this computer after that, no hold is written, and a frame already sent reaches the robot computer within 0.5 s of being sent or is dropped there.                                                                                       |
| `finding`              | A warning or critical finding on the robot or its parts. Info findings are ignored.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `stream_gap`           | No fresh sweep for more than 0.5 s, the port closed or reconnected, or the evaluator's own `stream_gap` finding.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `tracking`             | The present position is more than 10% of the span from the commanded one for 0.5 s.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `start_drift`          | At the first stop check, a joint's present position is more than 2% of its span from the start pose the card showed. The goal is still the present reading, so the arm does not move, and torque stays on.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `slow_link`            | Behind a robot computer only: a move started more than 0.25 s late, or a goal returned more than 0.25 s after its tick began (a goal held back after that wait, by a Stop or the end of its permit, was not sent and counts the same): the link to the robot computer could not keep the 10 Hz moves. Solus then holds where the arm is, unless the last goal or prepare call took more than 0.5 s: then no hold is written and the arm keeps its last goal (the note: "The link to the robot computer stalled, so no hold was written: the arm keeps its last goal with torque on. If the robot computer does not answer, cut the servo power."). On any bus, when the last goal or prepare call took more than 0.5 s, no hold is written; on this computer the note reads "No hold was written: the link stalled." |
| `uncertain`            | A goal read-back did not match, or a write may have landed. Solus holds where it can and never retries. Also when the link fails mid-goal, when the relay drops a late write, or when a byte Solus did not ask for shows on the bus (a stray byte that ends the session first ends the routine `session_ended`; the note then is "Another program is talking on this bus on the robot computer: stop it there first.").                                                                                                                                                                                                                                                                                                                                                                                              |
| `prepare_failed`       | A prepare read-back failed before motion. Prepare reads each joint again just before torque goes on, and leaves torque off if it moved more than one step. When torque is already on, or its state cannot be read, the second read comes before the goal is written; if the joint moved more than one step, or the read fails, nothing is written to that joint and its torque stays as it was. The routine's note then names the joint: "<joint> moved while Solus prepared it, so Solus wrote nothing more to it. Nothing moved." A joint whose reading lies outside its full stored calibrated range gets no write at all, and the hold writes no goal for it either.                                                                                                                                             |
| `session_ended`        | The caller's live session ended without a close (its connection was lost, or it ended under the routine some other way); a close stops the routine first as `stopped`. No write follows.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `timeout`              | Past `duration_s` plus 10 s (the registry's hard cap).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `restart`              | API restart or shutdown (`end_all`).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `conversation_deleted` | The conversation holding the running row was deleted.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |

After prepare, the runner waits up to 0.5 s (polling every half tick, and honouring a Stop at each
pass) for a sweep newer than the end of prepare; if none comes it ends `stream_gap`. The plan's
clock starts only after that sweep, so prepare takes none of the routine's timeline. A prepare
call longer than 0.5 s means no hold is written only when the routine ends before its first goal
call (a Stop or a gap while it waits for the sweep, or an end at the first check); once a goal has
been called, the last goal call decides.

A routine also refuses to start while a warning or critical finding is open (above). The Run's
manifest may also say `not_started` (a start that never moved; it is not a routine end reason).

**A simulation's warning** (SOLUSDEV-330, decided 2026-11-23). A warning raised in a simulation
session of the robot (its evidence says `sim: true`), for example by a saved test running in sim,
is told to SOL's narrator only: it never ends a routine that is moving the real robot, so no
routine ends with `finding` for a finding that exists only in a simulator. While that warning is
open it still refuses the next routine, as any open warning does (above): the person dismisses
it first.

**A live look's warning** (SOLUSDEV-330, decided 2026-11-23). A warning SOL keeps from a look at
the robot's live camera ends a moving routine with `finding`, as a warning of the window
evaluator does; a look at a recording never does (docs/api/bench-sessions.md §16.2).

**What Stop does physically.** Stop ends the loop. No further goal is written after the stop flag is
set, and at most one tick's goal may already be in flight. The hold then reads each joint's present
position afresh, writes it as the goal and reads it back; a reading outside the joint's full stored
calibrated range gets no goal. Stop never turns torque off. If the link is gone, nothing is written,
and the arm keeps its last goal, which is at most one tick step ahead, with torque on. Turning
torque off is a separate card: the P7 torque-off step or a `bus_write` with `torque_enable` 0. No
hold is written after a move that took more than 0.5 s (a stall), and when a joint's fresh read
fails the hold falls back to the latest sweep only if that sweep is at most 0.5 s old at that
moment, judged after the failed read (its age is measured from the end of the sweep); otherwise that
joint gets no goal. This holds on this computer too. Behind a robot computer that does not answer,
Solus cannot turn torque off: cut the servo power.

**The outcome turn.** The end writes a Solus turn: "The routine ended: <reason>. The arm is holding
its pose with torque on; turning torque off is a separate card." The second sentence is the default,
and it is used only when the torque-on read-back of prepare succeeded. Where prepare did not verify
torque on (`prepare_failed`, and `uncertain` before torque was verified), the second sentence reads
"The arm's torque state is not known: check the arm before touching it." (a change to the plan's
single sentence, flagged in the completion report).

#### Who may move

The caller only, with the member role, on a robot the caller can see, on this machine or behind a
robot computer the caller connected (§"Behind a robot computer"), through the P7 bus gate and the
caller's own live session. The check that every moved joint is listened to reads only a session the
caller owns: another member's session on the same adapter answers the `NO_SESSION` sentence ("Connect <robot> on Live Bench first: the run needs its live readings to stop safely."), and its parts are never read. A routine is refused, not
queued, for anyone else. The model never selects another person's session or adapter.

#### The running row (`hardware.routine_running`)

- Stored arguments `{routine_id, robot_id, robot_name}` (FU-C: the robot rides along so a restart's sweep can name it; `robot_name` is cut to 80 characters). The preview is built from the stored plan alone. The
  usual 30-minute TTL applies, but the server settles the row at the end.
- Card: kind `step`. Title `Moving <joint>` (one joint, the label cut to 24 characters) or
  `Moving <n> joints`, cut to 8 words. Body: the plan's one-line summary, then "Stop holds the arm
  where it is." Primary `Done`, disabled while moving (the status route's `ok` is false). Secondary
  `Stop`.
- `Stop` is the reject. It runs `ROUTINES.stop(op, "stopped")` and is never frequency-capped.
  Its request uses the read bucket (1200 a minute), as a guided Stop does.
- `Done` after the end returns the outcome. A `done` end adds the receipt "<robot>: routine done".
  Before the end, `Done` refuses with "Still moving: press Stop to stop it."
- At the end the server settles the row (expired unless pressed), writes the outcome turn, and
  resumes SOL (action gate §Cards 8). An API start expires an orphaned running row and, when the row names its robot, leaves a notice ("Interrupted routines" below).
- Slot order: a pending running row shows before every other card, including guided steps.

**Status route.** `GET /api/v1/projects/{project_id}/hardware/guided/{confirmation_id}/status`
also answers the caller's own `hardware.routine_running` row. It returns `{data: {line, ok, done,
total} | null}`: `line` is "Moving: <elapsed> s of <duration> s", `ok` is true once the routine has
ended, `done` is the elapsed tenths and `total` the duration in tenths. `null` when the routine is
not running. The answer comes from memory only. Another member's row, or a row that is not the
caller's, is 404 `not_found` "No such action.".

**Live Bench Stop.** The session header shows a Stop button as soon as the running row is open for a
robot that session observes, before the first status poll (the first poll can only hide it: another
robot, or an end already reached). It posts the same reject as the running row's Stop and hides when
the routine ends. If the reject does not reach Solus, the header shows "Stop did not reach Solus:
press it again, or use the Hardware page." The header's Stop comes from the open-card read, which runs every 1 s while the bench observes a robot and the page is visible, so it shows within about 1 s of the approval. The running row's status is polled every 0.5 s, so the Stop clears within 0.5 s of the end (FU-C, 5b). It is an addition to
the card, for ADR-043 point 4 (see the wireflow).

- The running row's "more" text reads "Solus writes the moves; Stop ends them at the next tick and
  holds the arm." The body and card title are as above.

#### Interrupted routines (SOLUSDEV-326 FU-C, 5a)

- An API start expires every pending running row (above). Each one that names its robot becomes a notice for its owner: its arguments gain `interrupted_at` (the sweep's UTC time). There is no table. A row without a `robot_id` leaves no notice.
- `GET /api/v1/projects/{project_id}/hardware/interrupted` → `{data: [{robot_id, robot_name, at}]}`. The caller's own notices only, newest first, one per robot, at most 20 (the read looks at the newest 100 running rows). `robot_name` falls back to "the robot" and is cut to 80 characters; `at` is the sweep's ISO-8601 time.
- `DELETE /api/v1/projects/{project_id}/hardware/interrupted/{robot_id}` → 204. It removes the caller's notices for that robot. It is repeatable and still 204 when none is left. Another person's notices are untouched.
- A torque-off write clears the notice for its robot, once it has gone through: a `hardware.bus_write` card whose `torque_enable` write verified, or a guided step whose `torque_enable` write completed (`clear_stopped_notice`, `hardware_bus_write.py` and `hardware_guided_step.py`; `clear_interrupted` does the removal). A write that is uncertain, failed or refused leaves the notice in place.
- SOL's per-user context carries the notices as the line `stopped mid-routine, motors still holding torque on: <robot>, …` (`agent/project_card.py`, `_interrupted_robots`). It is read per request for the caller only and never cached, so SOL can offer the existing torque-off card from its thread. The line goes when the notice is dismissed or cleared.
- The Hardware page reads the list when it opens and shows one line per notice above the card slot: "Solus stopped while <robot> was moving. Its motors are still holding with torque on." with a Dismiss button. The line is a status region with no card. The existing torque-off card is SOL's to offer from its thread. A failed read draws nothing; a failed Dismiss leaves the line in place.

#### from_sim_run (ADR-014, 2026-11-15 amendment)

`{robot_id, from_sim_run: run_id}` replays a recorded sim Run on this robot's hardware, through the
same card, the same derivation and the same caps. Refusals are checked in this order, and each
writes nothing:

- Not found or hidden: 404 `not_found`, "No such sim run.".
- Origin not `sim`: "That run is not a sim run.".
- Recorded on another robot: "That sim run was recorded on another robot.".
- Manifest pruned (retention): "That sim run was pruned; run it in sim again.".
- The sim routine cannot be read (both the Gazebo name-keyed shape with `t_s`, and the Isaac
  entity-keyed shape, parse with strict models, and neither is trusted): "That sim run's routine
  cannot be read: nothing moved.".
- A sim joint with no part in `manifest.parts`, or whose part is not a calibrated motor of this
  robot: "<joint> in the sim has no calibrated motor on this robot.".
- A sim joint that is a percent joint: "<joint> is a percent joint: a sim routine in radians cannot
  be mapped to it.".
- Over a cap: refused with the cap's words above, never scaled.

Mapping and bounds. Each sim joint maps through `manifest.parts` to a calibrated motor of this
robot. Radians become degrees (`rad × 180 / π`) for a DEGREES joint. The Isaac shape has no `t_s`:
its waypoints spread evenly over `duration_s`. Sim ranges are never passed as bounds: the
calibration and config decide them. A sim range wider than the calibration does not widen the
plan.

The card, in addition to the approval card's rows: the sim provider, family, version and run date;
the rung-4 per-joint target, final and error (radians) for the run; the bound used for each joint;
and the row "Assumes the sim zero is this joint's calibrated middle." The body adds "Sim is
evidence, not proof of safety." Approval is the same. The Run records `from_sim_run`.

#### Events

Each carries ids, counts and reasons, never a calibration value, a bound or a joint name. Stored
only for users who consented to data collection (ADR-011). The running row, the outcome turn and
the log line exist for everyone (ADR-043 clarification (c)).

| Event                      | Payload keys                                                   |
| -------------------------- | -------------------------------------------------------------- |
| `hardware.routine_started` | `kind`, `joints` (a count), `duration_s`, `from_sim`, `routed` |
| `hardware.routine_ended`   | `reason`, `elapsed_s`, `run_filed`                             |

#### Caps and clamps (`active.py`, and the new constants)

| Constant                          | Value    | Meaning                                                                            |
| --------------------------------- | -------- | ---------------------------------------------------------------------------------- |
| `MAX_MAGNITUDE`                   | 0.2      | Refuses above this fraction of the span from the start pose (kept; ground rule 10) |
| `MAX_DURATION_SECONDS`            | 5.0      | Refuses above this duration for every kind (kept; ground rule 10)                  |
| `MAX_SPEED_FRACTION_PER_S`        | 0.2      | Refuses a segment faster than this fraction of the span per second                 |
| `EDGE_MARGIN_FRACTION`            | 0.05     | Keeps targets this far from the calibrated range's ends (clamped)                  |
| `MAX_ROUTINE_JOINTS`              | 8        | Refuses more joints                                                                |
| `MAX_WAYPOINTS`                   | 16       | Refuses more waypoints                                                             |
| `TORQUE_LIMIT_FRACTION`           | 0.5      | Torque limit set before motion, shown on the card                                  |
| `TICK_S`                          | 0.1      | The 10 Hz goal tick                                                                |
| `GAP_S`                           | 0.5      | No fresh sweep for this long ends the routine (`stream_gap`)                       |
| `TRACKING_FRACTION`, `TRACKING_S` | 0.1, 0.5 | A tracking error beyond this fraction for this long ends it (`tracking`)           |
| `START_DRIFT_FRACTION`            | 0.02     | Start pose drift at approval beyond this refuses                                   |

The motion register values (`motion.py` and `feetech_motion.py`): `TORQUE_LIMIT_FULL` 1000,
`ACCELERATION` 20, a goal-speed floor of 1 (0 means unlimited on the STS, so 0 is never written).
These are AUTHORED knobs, not measured.

#### Residuals

- Unverified until P10: the motion register addresses (Acceleration 41, Goal_Speed 46,
  Torque_Limit 48) and their units, taken from the LeRobot table and authored in the simulator.
  The fixtures prove Solus's model of a servo, not the servo.
- Unverified: "Sim zero = calibrated middle" for a real arm. The card states it. A wrong offset is
  bounded by the caps, so the routine is wrong but not unsafe.
- Writes are behind `SOLUS_HARDWARE_BUS_WRITES` (default off, the P7 opt-in). The model's prompt
  budget is re-measured with it on (see the implementation plan).
- Decided (orchestrator, delegated judgment; see the completion report): the four-run limit counts
  the project's active runs, as `runs/router.py` does today; the hold takes one fresh present read
  (inside `hold()`), and falls back to the latest sweep only if that read fails.
- Owed, not built (residuals of the P8 review, 2026-11-22):
  - Feetech motion register addresses (Acceleration 41, Goal_Speed 46, Torque_Limit 48) are AUTHORED
    in the simulator and unverified until the P10 live check.
  - "Sim zero = calibrated middle" is a calibrated middle assumption, not measured.
  - The sim-fact matching is a heuristic: `record_sim_run` has no run id, so the rung-4 fact for a
    sim run is found by a matching heuristic, not by a key.
  - No session auto-start: a routine needs the person's live session already connected.
  - Most sim runs are refused by the 20% and 5 s caps (sim routines run 1 to 60 s and full-range
    sweeps; ground rule 10 keeps the caps).
  - An app crash leaves torque on (no shutdown hold); ADR-043 point 4 says "holds pose; torque-off
    is a separate action".
  - The Live Bench Stop is read on polls: it shows up to about 1 s after approval and hides up to about 0.5 s after the end (SOLUSDEV-326 FU-C).
  - The `board_flash` hold covers only the pause call, not the flash itself.
  - The remaining code-review LOWs and simplifications were not taken (listed in the completion
    report, P8 section).
- Values the user sets: `SOLUS_HARDWARE_BUS_WRITES=1` on the local API (default off, as in P7).
  Nothing moves without it.
- Behind a robot computer (SOLUSDEV-330 P12), the accepted limits (Q7 3, 6 and 7):
  - A blocked arm can spring about 0.22 of its span when freed after the link drops.
  - Admission is an average: an admitted routine can still end `slow_link`.
  - A joint moved by hand in the last half second of prepare snaps back that far.
- Values the user sets: also `SOLUS_HARDWARE_REMOTE_BUS_WRITES=1` for a robot computer.

### A board the user designed (SOLUSDEV-326 P9)

Route plan planned 2026-11-22 (SOLUSDEV-326 P9-T0); corrected to the code as built at closing
(SOLUSDEV-326 P9-T11). Authority: ADR-043 (its P9 clause and the 2026-11-21 clarification), the spec's
P9 section and card rows 13 to 15, Design B4 (`WsBoardBrain.dc.html`, read as design data),
[the action gate](../contracts/action-gate.md) §Cards, ADR-003 (pure checkers), and the KiCad parsing
skill. Built on fixtures only: no hardware is connected, and model calls are zero. The fixture is
`packages/api/tests/fixtures/motor_driver_board/` (an STM32G431 `U1`, a DRV8701 `U2` with field `Gain`
20, a 10 mΩ shunt `R12` (value `10m`), four 60 A FETs `Q1` to `Q4` (field `Id` 60A), a TCAN1042 `U3`,
connectors `J1` motor, `J2` encoder, `J3` CAN with field `Bitrate` 1000000, an NTC `TH1` (value
`NTC 10k`), and firmware `fw/motor_driver/motor_driver.ino`, which defines `#define ISENSE_PIN PB1` on
line 5 and `const float ISENSE_GAIN = 20.0f` on line 7). The netlist's `ISENSE` net is `U1` pin 18
`PB0` and `U2` pin 5 `SO`. The mismatch the check finds is `PB1` in the code against `PB0` in the
schematic, at line 5.

Reads are ungated, like every P2 read. `hardware.add_board` is a card, refused in Guide mode. None of
this is behind `SOLUS_HARDWARE_BUS_WRITES`: no tool here writes a board pin.

#### The MCU predicate

`programmable_chip_clause` and `is_programmable_chip` in `hardware/library.py`: a component is a
programmable chip when its `libsource` library starts with `MCU_`. `hardware/expected_parts.py` calls
the same clause in its SQL (it was inline before P9). The family is the library's `MCU_ST_STM32*`
token, read as "STM32". A part number is never derived from USB.

#### `hardware.board_pin_map` (read, no card)

Args: `{component_id?}`. Omitted, it is every programmable chip the caller may read in the project,
at most 8 (`more` counts the rest). Refusals: a component the caller cannot see, or an unknown one →
404 `not_found`, "No such component."; a component that is not a programmable chip → 422
`validation_error`, "<refdes> is not a programmable chip, so it has no pin map.".

Result `{boards: [...], more}`. Per MCU:

- `component_id`, `refdes`, `why`.
- `board`: `{name, source, components, nets}`. `name` is the KiCad project name (the source's name
  without its extension). `source` is `kicad:<source name>`. `components` and `nets` are counts from
  the graph (the fixture: 16 components, 19 nets).
- `why`: "U1 is a STM32G431CBTx, a programmable chip." (the chip's value, then the fixed phrase). No
  firmware sentence is added in P9: nothing writes `attrs.design.firmware_label`.
- `pins`: one row per non-power net on the chip, at most 64 rows. `{pins: [pin name], net,
goes_to: [{refdes, value, detail}]}`. The pin name is the edge's `pin_function` (up to the first
  `/`) when present, else the pin number; duplicates are dropped. Power nets are omitted: KiCad net
  class `Power`, a ground name, a power-rail name, or `VM`. `goes_to` lists the other parts on the
  net, at most 6. `detail` is the far pin's function (or "pin <n>") and, for the sense amplifier's
  output, the sense text: `shunt R12, 10 mOhm, gain 20` (the fixture's `PB0` row, which goes to `U2`).
  Ohms are written with `mOhm` and `Ohm`, not `mΩ`.
- `expected`: `[{role, components: [refdes]}]`, at most 16, by the rules below.
- `limits`: `[{quantity, value, unit, source}]`, from schematic fields only, with `source`
  `kicad:<refdes>` (see the limits rules). No vendor fact is ever added.

Every schematic string (values, net names, pin functions, file names) is untrusted. It is one
printable line, whitespace folded, capped at 128 characters, and rendered as text. It is never an
instruction.

**Scope.** The rules read the parts within two part-hops of the chip over signal (non-power) nets.
The whole design is read only where no chip is named.

**Expected-part rules (pure, from the board graph only), in role order.**

- `motor`: an H-bridge found by the motif finder (`checkers/netlist_motifs.py` `h_bridge`), anchored
  on the connector nearest its FETs; or a connector that sits on two or more nets that each hold two
  or more transistors. Components are the connector and the FETs. Fixture: `J1` with `Q1` to `Q4`.
- `encoder`: a connector with at least two nets whose names start with `ENC_` (case folded). Fixture:
  `J2` on `ENC_A` and `ENC_B`. (The "two nets that reach MCU pins with a quadrature pair" rule of the
  first plan is not built.)
- `temperature`: a part whose library or value contains `THERMISTOR` or `NTC`, and that is next to an
  MCU. Fixture: `TH1` (value `NTC 10k`) on `DRV_TEMP` (`PA4`).
- `can_bus`: a CAN transceiver (library `INTERFACE_CAN`, or pins named `CANH` and `CANL`) with a
  connector next to it, and that transceiver next to an MCU. The rule does not check which MCU pins
  are RX and TX. Fixture: `U3` and `J3`.
- `current_sense`: a shunt of 0.1 Ω or less whose net reaches a sense amplifier (a `U` part, not the
  MCU, with a `Gain` field or pins named `SP`/`SN`), and that amplifier's output net (pin functions
  `SO`, `OUT`, `VO`, `AO`) reaches an MCU pin. The rule is not a direct net walk, because the shunt
  never reaches the MCU net on its own. Fixture: `R12` through `U2`, whose output `SO` is on `ISENSE`.

At most 16 rows. Each row's `expected_from` is `kicad:<refdes>` of the row's anchor part (the
connector, the transceiver's connector, the shunt, the thermistor or the first FET's connector). The
pin map, the route and the card's preview show only `role` and `components`; `expected_from` is used
by `add_board` for the planned part's provenance and source.

**Limits rules (schematic fields only).**

- `current_a` (A): the lowest rated current among the scoped parts: a FET's `Id` field, or any part's
  `I_max`, read as a number with an optional trailing `A`. `source` is the first refdes, in refdes
  order, that holds that lowest value. Fixture: 60 A, `kicad:Q1`.
- `current_scale` (V/A): the shunt's ohms times its amplifier's `Gain` field, rounded to nine places.
  `source` `kicad:<shunt refdes>`. Fixture: 0.01 × 20 = 0.2 V/A, `kicad:R12`.
- `sense_gain` (V/V): the amplifier's `Gain` field. `source` `kicad:<amplifier refdes>`. Fixture: 20,
  `kicad:U2`.
- Field numbers are strict: a bare number with an optional SI suffix (`20`, `500k`, `1M`). A value
  with a unit word (`1 Mbit/s`, `20V/V`) is not a number, so no limit is written from it.
- Absent field, absent limit. No driver rating is invented. At most 32 limits.

**Where the limits go on approval (`add_board`).** Only `current_a` is a `PartLimits` key. It goes on
the planned part whose components include its source refdes (the first such role), else on the board
part. `current_scale` and `sense_gain` are not limits: they are written as `{quantity, value, unit,
source}` notes in the board part's `attrs.design.notes`. Each write carries provenance `{by: sol,
source: "kicad:<refdes>"}`.

#### `hardware.check_firmware_against_board` (read, raises findings, no card)

Args: `{component_id, source_ref}`. `source_ref` must match `^source:<uuid>$`. It is an authorized
firmware source, the same grant `hardware.read_evidence` uses (`{source: firmware}`). The file is read
through `LocalHardwareSources` (the formats are `.json`, `.yaml`, `.yml`, `.toml`, `.py`, `.ino`, `.c`,
`.cc`, `.cpp`, `.h`, `.hpp`), and the extraction runs through the optional livebench import
(`livebench.recognition.firmware`). When that import is absent, the check answers 503 `source_unavailable`,
"The local extraction parser is unavailable.". A file the extractor refuses answers 422
`validation_error`, "The selected file is invalid or unsupported for this extraction.".

A `source_ref` the caller is not authorized for, or one that does not resolve, is refused with
404 `not_found`, "That firmware is not an authorized source for this project.".

What is compared, and only what both sides state (strict; anything else is unknown):

| Kind      | Firmware side (extractor)                                                                                                                                       | Schematic side                                                                                                                     |
| --------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| `pin`     | A pin constant whose value is exactly an STM32 pin (`P[A-K]` then `0` to `15`), by its constant name (`#define ISENSE_PIN PB1`); or `analogRead(<literal pin>)` | The net whose name matches the constant's name with `_PIN` or `PIN` removed (`ISENSE_PIN` → `ISENSE`), and that net's MCU pin      |
| `bitrate` | `CAN.begin(<integer literal>)` on a `CAN`, `FDCAN` or `CANn` object                                                                                             | The one CAN bitrate stated on the connectors next to any CAN transceiver in the design (fixture `J3`, `Bitrate` 1000000, via `U3`) |
| `gain`    | A numeric constant whose name holds `GAIN` as a word or camel segment (`ISENSE_GAIN = 20.0f`)                                                                   | The one `Gain` field on the parts on the net whose name matches the constant's name without `GAIN` (`U2` on `ISENSE`)              |

Net matching is by whole word: the name splits on `_` and `/` and compares case folded. A single word
never matches inside another name (`TX` is not `CAN_TX`); a multi-word name matches as a run of whole
words. More than one candidate net is no match.

Each compared fact becomes a `checked` row `{kind, code, schematic, ok, net, file}`. `file` is the
firmware file's base name (`motor_driver.ino`), never a path. A row whose `ok` is false is also a
mismatch `{kind, code, schematic, net, file, line}`. `code` is the firmware value (pin name, bitrate,
number); `schematic` is the schematic value. An `analogRead` of a literal STM32 pin that no net carries
is a `pin` mismatch with `schematic` "unconnected" and `net` null. A kind with no schematic side, a
constant with no matching net, or a pin name that is not an STM32 pin goes to `unknown: [{kind, code,
reason}]`. Unknown is never a finding. Each list holds at most 64 rows.

Result: `{checked: [...], mismatches: [...], unknown: [...]}`. The fixture yields one mismatch: `pin`,
`code` `PB1`, `schematic` `PB0`, `net` `ISENSE`, `file` `motor_driver.ino`, `line` 5. The bitrate
(1000000 against 1000000) and the gain (20 against 20) are checked and agree.

Each check then writes its record and its findings (no card):

- **Findings.** Each mismatch raises a finding through `raise_finding`, when the whole design is
  visible to the caller (see the hidden-design rule below). `rule_id` `board.firmware_mismatch`,
  `severity` warning, `source` `sol`, `domain` electrical. `subjects`: the MCU component and the
  net entity (the MCU only when `net` is null). `bucket`: the code value. Headline: "Firmware pin PB1
  does not match the schematic's PB0 on ISENSE (line 5)." (the words name the kind, the code value,
  the schematic value, the net when there is one, and the line). `evidence` is the mismatch row. A
  repeat counts; it never duplicates.
- **Resolution.** A check resolves an open `board.firmware_mismatch` finding on the same MCU whose
  `(kind, net, file)` this check covered and did not raise again. The reason is "A later firmware
  check found no mismatch.", through the existing resolve path. A finding whose `(kind, net, file)`
  states another value is raised again as its own finding.
- **The stored record.** Every check stores `attrs.firmware_check` on the board part:
  `{checked_at (ISO time), checked (count), mismatches (rows), unknown (count)}`. A clean check
  therefore leaves a record, so "Checked, no mismatch" is shown. Its mismatch rows are emptied on a
  board part that the caller shares with others when the design has a hidden part (below).
- **Hidden design.** A project-wide finding needs the whole loaded design in the graph. If any
  entity of the chip's design is kept out of the graph for the caller (an in-graph flag), no finding
  is raised and the stored `mismatches` are emptied, so a teammate's panel never shows what they cannot
  see. The stored counts still record the check.
- **Event.** `hardware.firmware_checked` with `{checked_count, mismatch_count, unknown_count}`, counts only.

Refusal words: the read's own words above, and the reading limits below.

#### `hardware.add_board` (card, kind `offer`)

Args: `{component_id, inspection_id?}`. `component_id` is a programmable chip. `inspection_id` is an
inspection from `hardware.inspect_device` whose `board_match` names this chip (see below). Registered
in `HARDWARE_CARDS` after `hardware.run_routine`, before `hardware.port_busy` and the five host cards. Refused in Guide mode
by the generic mode refusal, which applies to every mutating tool: "<tool> changes the connected tool.
Guide mode can explain the change: this turn only explains ..." (`agent/modes.py` `mode_refusal`; no
board-specific words exist). The tool description says it "Parks a card."; `add_board` never runs
without the person's approval (`test_hardware_board_registration.py`, `test_hardware_board_card.py`).

Refusals (exact, as the code words them):

| Condition                                                                       | Status and words                                                                                       |
| ------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------ |
| Guide mode                                                                      | the generic mode refusal above                                                                         |
| Component not a programmable chip                                               | 422 `validation_error`, "<refdes> is not a programmable chip, so it cannot be a board's brain."        |
| Component not visible                                                           | 404 `not_found`, "No such component."                                                                  |
| Board already in this workspace (no device to add)                              | 409 `conflict`, "<project> is already a board in this workspace."                                      |
| A device to bind, but the board is already bound                                | 409 `conflict`, the same "<project> is already a board in this workspace." (the bind path refuses)     |
| Inspection's device does not match this chip (`board_match` names another chip) | 409 `conflict`, "That device does not match <project>'s chip."                                         |
| The design or its source changed since the card was made                        | 409 `conflict`, "What this card shows has changed since it was shown. Nothing was applied; ask again." |
| Too large, too slow, or busy (the reading limits below)                         | 422, 503 or 429, as below                                                                              |

The "device held by a teammate" words of the first plan are not built for `add_board`. Those words
live in `camera_parts.py` for cameras.

**Two variants.**

**Without `inspection_id`: card title "Add <project> as a board".** Body: "<refdes> is a <value>, a
programmable chip. Adding it shows its pins, the parts on it and the limits from your schematic."
Buttons: "Add" and "Not now". "Not now" writes nothing. Preview rows: Board (project name), Chip
(`<refdes> <value>`), Expected parts (`<n>: <role list>`, or "none"), Limits (`<quantity> <value>
<unit>` for each, or "none in the design").

**With `inspection_id`: card #13, title "This is your <project> board".** Body: "An STM32 board is
plugged in, and this design uses one: <refdes> in your KiCad schematic. I already know its pins and
the parts on it." (the lead is the family from `board_match`, "A <family> board" when it is known.)
Buttons: "Add" and "Not now". "Not now" dismisses the device (`DeviceOffer`, as the P2 card does).
Preview rows are the same, plus a Device row with the inspected device's headline.

**Stale check.** The card's `shown` stamp is the design as the card read it: the project, the chip,
the source id and its last sync time, the expected roles and the limits. At approval the same read
runs again under the project lock. Any difference refuses with the words above and writes nothing.

**Writes on approval (the same writes both variants; the device variant also binds).**

1. **The board part.** One `PART` entity named after the KiCad project (the file stem), origin
   `manual`, with `in_graph` false (the graph's visibility flag, as every onboarding part). Its
   `attrs.design` is `{source_id, component_id, refdes, notes}`, where `notes` are the non-`current_a`
   limits (above). Its config holds `identity: [{kind: "mcu", binding: null}]` (one unbound brain;
   the device variant binds it with the device's transport, provenance `detected`), provenance `sol`,
   source `kicad:<refdes>`, and lifecycle `planned`. The brain is the board part's `identity` row; no
   separate brain node is created. The write is keyed by a UUID derived from the project, the person,
   the tool and the canonical arguments: a replay answers the first call's value and writes nothing.
2. **The planned parts.** One per expected row (at most 16). Name: "<role with spaces> <refdes>"
   (for example "motor J1"), at most 128 characters. Attributes `{role, expected_from}`. Lifecycle
   `planned`, provenance `sol`, source `kicad:<refdes>` (`expected_from`). Each is hung off the board
   part by a live manual `contains` edge (origin `manual`, evidence `user_confirmed`, confidence 1.0).
   **No `same_as` edge is written, and a planned part is never the schematic component it was expected
   from.** The edges carry no managed edge id; a second add is refused (the write key, or the existing
   board rule above), so there is no in-place update.
3. **The limits.** `current_a` is written on the planned part whose components include the source
   refdes, else on the board part, with provenance `{by: sol, source: "kicad:<refdes>"}`.
4. **The device (inspection variant only).** The inspected device is bound to the board's brain, with
   provenance `detected`. The board is created first when absent.

Events emitted after the commit, counts only, consent-gated like the other hardware events:
`hardware.board_added` `{expected_count, limit_count, bound}` (`limit_count` counts every limit, not
only `current_a`); and, on the device variant, `hardware.board_matched` `{candidate_count, matched:
true}`.

#### `hardware.port_busy` (card, SOLUSDEV-326 FU-E)

Args: `{device_ref}` only (`additionalProperties: false`). Built in `agent/tools/hardware_busy_card.py`
(`PortBusy`) and registered in `HARDWARE_CARDS` before the five host cards.

- **Remembered, not invented.** `hardware.inspect_device` that meets `device_busy` (its local path
  only) remembers the DeviceBusyError sentence for `(project, member, device_ref)` (`remember_busy`,
  clipped to 300 characters on one line), and returns a refusal that says to call
  `hardware.port_busy` with that `device_ref`. The model cannot author the card's text.
- **Refused when nothing is remembered.** A `device_ref` with no remembered sentence (never inspected
  busy, or consumed) is refused `not_found`: "That port was not found busy: call hardware.inspect_device
  first." It parks nothing.
- **The card.** A Problem card (`problem`), titled "This port is busy"; body = the remembered
  sentence; rows Problem and Port; more text "Only one program can have a serial port open at a time."
  Primary "Try again", secondary "Not now". Consent text "Listen to the shown port again". It is
  per member: another member's remembered port is not visible.
- **Try again.** Forgets the remembered sentence, then calls `inspect_device` with the same
  `device_ref` (no `restart_approved`). A successful listen returns the inspection. A port still busy
  is remembered again and the tool returns `{busy: true, next: "Still busy: call hardware.port_busy
again …"}`, so the model parks a fresh card on its next call. A listen that would restart a running
  board is refused `unauthorized` (the inspection's own refusal, retryable) and reaches the model, so
  the model calls `inspect_device` again for the restart card; Try again does not approve a restart.
- **Not in scope.** No `host_id`: a robot computer's busy port has no card here. The card names no
  program of its own: the name comes only from the remembered sentence.

#### The board match on an inspection (`board_match`)

`hardware.inspect_device` and the inspection record gain `board_match` and `board_candidates`. The
match is Solus's own, never the model's, and the model may offer `add_board` with `inspection_id`
from it.

- The inspected USB headline is a family headline (`a` or `an` plus one token, for example "an
  STM32"). Two STM32 USB ids are in `livebench/definitions/usb_boards.py`: `0483:5740` (STMicroelectronics
  native USB CDC, the one listened to) and `0483:DF11` (the DFU bootloader). Both name the family "an
  STM32" and never a part number. A device with no family headline gets no match.
- The candidate designs are the programmable chips the caller may read whose library family contains
  the token (SQL, at most 50 read). The candidate devices are the devices plugged into this computer
  with the same headline.
- **A match** is exactly one design and exactly one device: `board_match: {component_id, part_id,
family}`, where `part_id` is the design's board part when one exists (else null) and `family` is the
  headline ("an STM32"). The inspection's headline becomes "An STM32 board is plugged in, and this
  design uses one.", and `board_candidates` is 1.
- **Several candidates** (several designs of the family, or several identical devices) give
  `board_match: null` and `board_candidates` above 1 (the larger of the two counts). If the device
  list cannot be read, the count is 2 (ambiguous). The model then asks which board it is: SOL's
  question is the model's own wording, and no fixed string is built in code. The device watcher's
  diff names the unplugged device.
- The words never say "G431" from USB. The name is "an STM32" (the family), and the card names the
  schematic refdes.
- Event: `hardware.board_matched` `{candidate_count, matched}`, counts only, emitted when the inspection
  found at least one candidate (`matched` is false for an ambiguous one).

#### The blink step (deferred, Q5)

The spec's blink step is deferred. No tool writes a board pin in P9. ADR-043 covers bus writes,
guided steps, calibration and routines, not a board pin, and STM32 flashing is out of scope (spec
P5.6). The P9 fallback is the USB serial when two boards differ in it, else the "unplug the one you
mean" question above. A `code.*` blink through the token gate is a later ticket with an ADR-043
amendment.

#### `GET /projects/{project_id}/hardware/boards/{part_id}` (B4 panel data)

In `hardware/expected_router.py`, mounted already. The same service as the tools (`hardware/boards.py`
and `hardware/board_design.py`), one route. Reads are ungated. Project-member auth through the central
middleware, team-scoped (§1a: a board or device the caller may not see is never named).

Response `{data: ...}`:

```
{
  "board":          {"part_id", "name", "source", "components", "nets"},
  "why":            "U1 is a STM32G431CBTx, a programmable chip." | null,
  "pins":           [{"pins": [...], "net", "goes_to": [{"refdes", "value", "detail"}]}] | null,
  "expected":       [{"role", "components": [...]}] | null,
  "limits":         [{"quantity", "value", "unit", "source"}] | null,
  "firmware_check": {"checked_at", "checked", "mismatches": [...], "unknown"} | null,
  "hardware":       {"state": "not_seen" | "connected" | "last_seen", "device_ref"?}
}
```

A section with no data is `null` (the panel does not draw it). `pins`, `expected` and `limits` are
drawn from one read of the design, and each is null when empty. `pins` is null without a schematic for
the chip. `firmware_check` is the stored record of the last check (see the check above): null until a
check has run on this board, then present with `checked_at` and counts, even when clean. `mismatches`
are the stored rows (empty when the design has a hidden part). `hardware.state` is `not_seen` when no
device is bound, `connected` when the bound device is present on this computer now, and `last_seen`
when it is bound but gone. `device_ref` appears whenever a device is bound (the route does not hide
it: the part is one the caller can see).

Refusals: a part the caller cannot see, or a part without `attrs.design`, or a design whose chip the
caller cannot see → 404 `not_found`, "No such board." (the same words, so nothing leaks). A design too
large, too slow, or busy answers as below.

#### Reading limits (the too-large, too-slow and busy refusals)

The pure reading runs on a small analysis pool of its own (never the event loop's default executor),
under these limits:

- **Too large** → 422 `validation_error`, "This schematic is too large to read here." A design with
  more than 20,000 links (`connected_to` edges) is refused. Loaded entities are capped at 5,000 per
  design (the loader stops there, without a refusal).
- **Too slow** → 503 `unavailable`, "Reading this schematic took too long." The reading has a 5 s
  deadline. The reading checks it in its hot loops and stops itself; the request gives up 0.25 s
  after it.
- **Busy** → 429 `rate_limited`, "Solus is already reading a schematic: try again in a moment." At
  most one reading per team at a time, and two readings in all Solus-wide. A refusal is immediate,
  never queued. A team's slot is held until its thread has really ended.
- A per-net cap of 64 parts keeps the motif finder bounded. Lists are capped (pin rows 64, far ends 6,
  expected 16, limits 32, check lists 64). A tool result over budget keeps the first half of each
  long list and reports `more_rows`.

Known accepted residual: the global two-reading cap can briefly refuse another team, for at most about
5.5 s per slot (the deadline plus the grace), until the slot is released.

#### Events (counts only, consent-gated)

- `hardware.board_added`: `{expected_count, limit_count, bound}` (`bound` is a bool).
- `hardware.firmware_checked`: `{checked_count, mismatch_count, unknown_count}`.
- `hardware.board_matched`: `{candidate_count, matched}`. The inspection's event carries
  `matched: false` on a non-match.

No name, path, net, pin or value is in any event. Each is emitted only with the data collection
consent, as the other hardware events are. The event names are not enumerated in `packages/contracts/`
(checked at P9-T0), so no tier-2 change was needed.

#### Firmware idioms covered, and residuals

Covered: STM32duino `analogRead` on a literal STM32 pin name; pin constants (`#define X PB1` and
`const int X = PB1`) whose value is an STM32 pin; `CAN.begin(<integer literal>)` as the bitrate;
numeric `*GAIN*` constants. Comments after the value are stripped.

Not covered: HAL ADC channel configuration (`ADC_CHANNEL_*`, `hadc.Init`), register-level code, and
any firmware whose pins are computed at run time or are passed as identifiers.

Residuals (for the human, owed before P9 is merged or at P10):

- **The USB family is not the MCU.** `0483:5740` says an STM32, not a G431. Two STM32 boards in one
  project give two candidates, and the match asks. The card's body says "An STM32 board ... this design
  uses one", which is the family-level wording. Human decision on any sharper wording.
- **`board.firmware_mismatch` is an open warning.** An open warning on a robot's part refuses motion
  routines (P8 §6, "Findings"). A fixed firmware closes the finding on the next check that covers its
  `(kind, net, file)` and finds no mismatch (above). A check that does not cover it leaves it open.
- **The B4 mockup's grouped rows and figures.** The mockup groups two nets into one row and writes
  "42 components · 61 nets" and "shunt R12, 10 mΩ, gain 20" on `PB0`. The fixture is 16 components and
  19 nets, and `PB0` reaches `U2` `SO`. The plan and the panel use one row per net and the reader's
  counts. Human decision on the mockup.
- **The firmware sentence.** No write sets `attrs.design.firmware_label`, so the "Why" line never names
  the firmware. The panel's firmware section (not "Why") says "The code reads <kind> on <code>. The
  schematic routes <net> to <schematic>." for each stored mismatch.
- **Limits vocabulary.** `current_a` is a `PartLimits` key. `current_scale` and `sense_gain` are not:
  they are provenance-carrying notes in `attrs.design.notes`. A new key would be a contract or schema
  change (tier-2). Not decided.
- **Prompt budget.** The three board tools and the card fit the fixed budget (21,501 with the opt-in,
  20,779 without, against 22,000); `FIXED_PROMPT_TOKENS` was not raised (see the P9 completion section).
- **Event names.** Not enumerated in `packages/contracts/`. Nothing needed in-chat approval.
- **Blink deferred** (see the blink section). The spec's "blinking one and asking" is not built.
- **Real hardware owed at P10.** The real STM32 USB ids and serials; a real KiCad sync through the
  connector; a real `.ino` through the desktop-authorized reader (the extension is now allowed) and the
  PB1 against PB0 mismatch on the user's own code; two real identical boards and the unplug question;
  B4 on screen with a connected board.

### The simulated arm (SOLUSDEV-326 FU-D)

A development aid for walking the step and motion cards with no arm on the desk. Off by default.

- **Setting.** `SOLUS_DEV_SIMULATED_ARM=true` (`Settings.dev_simulated_arm`, default false). It registers only when `SOLUS_APP_ENV` is not `production` and the local runner is loaded (`install_sim_arm` in `create_app`). In a production environment it registers nothing, even with the setting on.
- **Device.** One device in the local runner's list: ref `usb:SIM-ARM-1`, six servos with IDs 1 to 6. It opens through the ordinary USB-serial transport and the serial owner, so the drivers, bus operations and motion routines run on it unchanged. A background thread advances it in real time.
- **Labels.** While it is registered, every card it produces names it "Simulated arm": the guided-step card (a Device row, and the plan's device label), the motion routine (a Device row, and "(Simulated arm)" after the robot's name in the body), the calibration save (a Device row, and "on Simulated arm" in the body) and a bus-write card (its device line). A real adapter is never relabelled.
- **Known gap.** The calibration range step records a degenerate range, because nothing moves the servos by hand on the simulator. The homing offset and the motion cards work.

### Asynchronous session start (SOLUSDEV-260)

The confirmation request commits the robot, per-entity v2 configurations and a
`properties.connection` object before returning 201. Existing response keys remain;
when session start is requested `session_id` and `session_error` initially remain
null. The connection object is `{managed_by: "local_runtime", runtime_id: UUID, attempt_id: UUID,
status: "connecting", session_id: null, error: null}`. Its terminal status is
`connected`, `failed` or `disconnected`, with a session UUID only after successful
opening and a portable, path-free error when appropriate. With `start_session:false`,
no new connection attempt is scheduled. A connected robot of several brains (SOLUSDEV-326) also
carries `brains: [{device_ref, status: connected|unreachable, error}]` in brain order; a
one-brain robot's object keeps exactly the keys above. The coordinator opens through the same
shared opener as the bench route (§6), so a robot confirmed on another machine fails with
"This robot runs on another machine; connect it there."

An application-owned coordinator performs opening with a fresh database session,
using the authenticated project/account and the current versioned configurations
and private local-source resolver. It checks the attempt, live ownership and
participating configuration versions before opening and before accepting completion.
A stale completion is closed. Deletion cancels pending work and closes its session;
shutdown drains the coordinator before closing SessionManager and the graph hub.
Deleting a robot with an active connection owned by another runtime returns 409;
the connection must be stopped in its owning runtime first. This API never claims
to have stopped hardware controlled by a different process.
Startup reconciles only connection metadata whose `managed_by: local_runtime`
and `runtime_id` match this API runtime's private persisted identity. The identity
is scoped to this checkout and protected by an exclusive lifetime lock; a second
process cannot reconcile the first process's active sessions. Matching prior
in-memory sessions become `disconnected`. Foreign or legacy metadata without a
matching runtime identity is untouched. The identity is API-owned, never supplied
by a browser or companion message. Recovery never deletes hardware/configuration.

State changes update the robot and publish the existing project-scoped
`graph.changed` event; no second SSE protocol is introduced. The frontend treats
this event as authoritative invalidation even if timestamp-derived graph versions
compare equal. Confirmation timing covers commit and response preparation, excluding
background opening. A cached proposal still requires cheap current-device presence
validation; missing-device confirmation is refused without creating a robot.

Raw `repo_root` request paths remain refused under the Phase3 privacy rule. The
merge must not restore legacy unconfined registry fallback or treat a request path
as file-picker authorization.

The current response remains `{robot: Entity, part_ids, config_entry_id, session_id,
session_error}`. A successful save is independent of session availability. Retry uses the
saved owner through the bench route; receiving-data status requires actual packets. The
confirmation-to-node target is well under 500 ms, measured separately from connection opening.

### Later observation/review expansion (SOLUSDEV-253/256)

The following generation/revision routes and body shapes are approved future work. They do
not replace the current stable-device compatibility schema merely because this plan lists them.

New observation routes support serial-less and duplicate-serial devices:
`POST /observations/{observation_id}/propose` and
`POST /observations/{observation_id}/confirm`. Observation IDs are opaque UUIDs issued by the
local runner. Enumeration returns rows immediately with `{observation_id, generation,
device_ref: string|null, transport, identity, level, protocol?, platform?, sessions, status?}`;
identity/evidence retains the existing staged transport/board/protocol/platform fields. Generation
is a positive integer for this attachment. Serial-less/duplicate-device selection expires after
detachment or generation change and cannot grant durable reconnect consent.

Propose body: `{generation, source_refs?: UUID[], context_entity_ids?: UUID[]}` (at most 32 of
each). References must be authorized for this project/account; no arbitrary `repo_root` file
permission is accepted from a remote request. An already linked checkout is resolved by the
trusted local runner. Use bounded project graph/config/artifact evidence and plugin parsers;
cache immutable parse results by digest. Return the existing evidence/row/disambiguation fields
plus `{observation_id, generation, revision, config_versions}`. `revision` is an opaque bounded
server-produced review token identifying material observation/config/source evidence. Every
row has a stable proposal row ID; model/function suggestions are separate from user names.

Confirm requires `Idempotency-Key` and `{generation, revision, target, accepted,
repo_config_id?, start_session?, window_seconds?}`. Target is
`{kind:"new", entity_kind:"robot"|"part", name, parent_id?}` or
`{kind:"existing", entity_id, version}`. Each accepted row identifies `row_id`, and either a
required trimmed `name` for a new part or an existing in-project `entity_id` and expected version;
function suggestions are optional review inputs (robot categories are retired, SOLUSDEV-326).
Every newly materialized part, including library children, has a user-entered name. `accepted`
may be empty when saving context
without an operational bus. `start_session` defaults false; the UI chooses Add versus Add and
connect explicitly.

Confirm rechecks authorization, observation generation, pertinent current identity/accepted
addresses/models, ownership and config/source revisions. Material changes return 409
`proposal_changed` with the revised review, never silent acceptance. Fresh verification has an
overall deadline; it need not repeat unrelated scans. More than one plausible config prompts
one focused question; no answer is inferred from option ordering. A compatible existing entity
is reconciled without deleting prior component configs or creating duplicate hardware.

Graph/config/operation records commit before optional connection. Response:
`{entity, part_ids, config_entry_id, config_version, saved:true, session_id?, session_error?}`.
A connection failure does not undo the saved node. Retry uses its saved owner ID through the
bench route. Saved, connectable, session-open and receiving-data are separate states; a ping
never marks parts live or invents position channels. Only demonstrated capabilities create
channels, and actual packets establish receiving-data status.

Lightweight enumeration remains separate from interrogation. Subscribe to OS changes where
supported, otherwise poll at a bounded rate while Hardware is open. A runner-owned machine-wide
endpoint lease covers probing, raw serial, sessions and reconnect. Active sessions are never
interrupted to probe; another project receives only generic busy information. Overall deadlines,
cooperative cancellation and close/release must complete before a successor opens the endpoint.
Old account/project/generation results are discarded. Typed busy/permission/missing-runner/
unsupported/ambiguous/disconnected states retain the naming draft and offer inline recovery.

## 5. Link suggestions and library

Existing compatibility library routes remain available to the inline Search flow. The stricter
per-materialized-child naming and idempotent import requirements below remain the approved
253/256 extension; do not infer their implementation from a successful legacy import.

Retain `GET /suggestions?status=pending` and `POST /suggestions/{id}/accept|reject`.
Rows keep `{id, subject_ref, subject_kind, candidate_robot_id, confidence, tier, evidence,
reason, status, created_at, decided_at}`. CTR-08 bands remain bus ≤0.92, firmware ≤0.55,
telemetry-shape ≤0.30. Multiple plausible robots produce multiple suggestions; nothing
is auto-accepted. Acceptance delegates to the same reviewed, versioned save-before-connect
service, supersedes sibling rows only after commit, and leaves prior config intact. A device
the robot does not have yet joins it as another brain (SOLUSDEV-326); a device another live
config in the project already binds (another robot's brains, a lone part's board) is refused
before anything is written, and a bind refused at any later step is rolled back. Either way
the decision stays `accepted` with `bound: false` and a `bind_error`, and the robot's config,
version and bindings are unchanged.

Retain library search/preview and `/library/platforms/{id}/import`, `/library/parts/{id}/import`.
A part import requires its user-entered `name`, accepts optional `parent_id`, and may remain
unassigned. Platform import requires the robot `name` and a name for every materialized
part, keyed by its definition row; reject missing/blank names. Both use Idempotency-Key and the
same creation transaction. Definition/model labels are preview data, not defaults for names.
Definitions remain curated data; vendor-specific parsing remains in plugins. Library imports
may produce link suggestions but do not auto-bind a detected device.

September 15 UI compatibility increment: the existing part import accepts optional `robot_id`
and `name`, retaining existing robot-targeted callers. Omitting `robot_id` requires an explicit
nonblank `name` and UUID `Idempotency-Key`; it creates one unassigned part and its independent
v2 component config with library provenance, without creating a robot. Replays return the same
entity/config IDs; changed input under the same key returns 409. Unknown fields remain rejected.
A `category` is one of them since SOLUSDEV-326 P2 (422); the replay digest still carries the
definition's own category, which P1 keyed it on for a body naming none, so a key minted before
P2 replays. A robot-targeted import adds a part the robot contains directly. The response remains
`{entity, config_entry_id}`. The full platform-child naming extension above is separate.

## 6. Bench session extension

The session routes, subjects, the attach rule, the restart check and who sees a session are
[bench-sessions.md](bench-sessions.md) (SOLUSDEV-330 P1); this section is the hardware opener
they use.

Under `/api/v1/projects/{project_id}`, `POST /bench/sessions` accepts real-mode
`config: {provider:"hardware", entity_id:UUID}` for a saved connection owner, including a
controller/gateway part. Existing `{provider:"robot", robot_entity_id}` stays compatible.
Resolve and validate the owner's config plus referenced component configs before passing the
existing single-identity input to drivers; validate protocol parameters with the driver schema.
**One opener (SOLUSDEV-326).** Three start paths open a hardware subject the same way
(`hardware/local_runtime.py`): this route (`robot` and `hardware`), the confirm-and-connect
coordinator (§4) and the session an accepted device suggestion starts (§5).

1. **Host check.** A robot whose host was confirmed (`attrs.host_machine_id`) opens only on that
   machine. Anywhere else the route returns 409 `host_mismatch`, and the other two paths report
   the failure without opening anything.
2. **Brains.** The config is projected into one v1 document per brain (that brain's bus rows
   only, no `brain` key). The entry's private port hint applies to the first brain only; brains
   2..N get none.
3. **Opening.** Each brain this host can reach is opened. A brain with no device bound, no
   driver, or one reached through another computer (`via`) is not opened here. A brain that
   fails to prepare or open (for example 404 device_not_found) does not fail the session. These
   brains are listed on the session as `device.unreachable: [{device_ref, error}]` in brain order,
   with portable messages. If no brain opens, the session does not start and the first brain's
   error is returned (a one-brain robot behaves exactly as before).
   `prepare_session(local, plan, account_id, *, only_refs=None)` (SOLUSDEV-330 P1) prepares only
   the brains whose device ref is in `only_refs` when it is given, and reports no other brain as
   unreachable; the `parts` provider uses it to open only the brains carrying the picked parts.
   `None` prepares every brain, as before.
4. **One session.** A robot is one session over all its brains: one cap slot, one tap, one
   window evaluator. The session's `device` names the first brain it prepared.

A part bound on its own (the `hardware` provider with a part, or the `parts` provider with one
lone part) streams its own channels: its component joins the driver input as a part keyed by
itself. The session names the part as `robot_entity_id` and as its subject (kind `part`), so who
may see the session follows the part, and since SOLUSDEV-330 P1 it runs a window evaluator that
judges the part with the part itself as its root: its findings' `evidence.robot_id` is the part,
and nothing is written to the part's attrs (findings.md §5). Its config's first bound brain becomes the part's `external_ref` when the part has none (a
lone detected board is keyed by its device ref), so what the board streams resolves to it.
Raw serial and its existing optional generic driver_id/driver_params remain supported. The
later 253/256 lease design coordinates all endpoint opens; this merge does not claim that
expanded lease implementation. Cloud absence remains 503 `source_unavailable`.

The local session boundary verifies portable calibration source references against the
authenticated project's/account's private hardware state before opening a device. Missing or
invalid authorization returns 422 `relink_required`; changed bytes return 409 `source_changed`.
Relinking does not replace stored calibration values. Private USB serial hints reach only the
local driver input, never session responses; they are not confirmed-port permission. Other
transports do not receive a saved hint as a channel selector. Driver errors use portable
messages and type-only logging. A retired or inconsistent CONFIG graph identity cannot supply
runtime values; inconsistent live history returns 409 `config_conflict` without repairing it on GET.

The retained `repo_root` compatibility request field is not file-read authority: non-null values
return 422 without inspecting the path. The bounded parser/proposal flow accepts only explicitly
authorized `source_refs`, as detailed below; calibration values still require verified local
evidence and do not follow from a repository normalization declaration alone.

The unchanged telemetry packet uses per-part endpoint keys derived from configured bus bindings.
Signals not claimed by a validated unique part remain unresolved; do not select the first
ambiguous target. Invalidate positive resolver caches after binding/config/ownership/deletion
changes. No shared TelemetryPacket, LiveConnection, PacketSource or Focus contract changes.

A part on two brains (SOLUSDEV-326) is reached at two keys, `<brain A>/<address>` and
`<brain B>/<address>`. `sync_topology` records both on the part as `attrs.ref_aliases`, and a real
session's resolution reads them beside `external_ref` in one query (an `external_ref` hit wins).
A part on one brain has no aliases and resolves exactly as before.

`GET /bench/device-recent` series and the bench stream's frame series may carry the channel's
`display` (plot|angle|orientation|video|scan|points|state|text; absent means plot) and `range`
`{min,max}` beside `display_role`. They come from the robot's config, through the robot
connection's `channel_display` device fact, keyed like the roles and read only for a device this
project's active session observed. Two sessions that disagree leave the channel undeclared. The
desktop chart spans at least `range`, converted into the unit it shows; a reading outside the
range widens the chart and is never hidden. A range is display only, never a motion bound.

### Who stamps a driver's data (SOLUSDEV-330 P3)

A driver may declare `stamps: "host" | "device" | "per_packet"`: who writes its packets'
`timestamp`. raw-lines, feetech-sts, dynamixel-2, odrive-can and mavlink stamp on the host; lb06
and json-lines are `per_packet` (a line with `ts_us` is device-stamped, one without is
host-stamped). It is optional plugin metadata, read like `requires_packages`; an undeclared driver
reads `unknown`. It fills a session link's `clock.stamped_by`; it is what a later caller of
`hardware.topology.clock_source` would pass as `device_stamped` (nothing calls it in P3, below).
It never decides whether a packet is placed: the data does (telemetry-packet.md §3).

`DriverRegistry.stamps(driver_id)` reads it (a `KeyError` for an unknown driver, `unknown` for
an undeclared one); `DriverRegistry.catalog()` does not list it. A robot connection states it per
brain as the device fact `stamps: {device_ref: stamps}`, and a session over several brains merges
its brains' tables (`BrainsConnection.device_facts`). A `per_packet` driver's link reads
`stamped_by: host` when the first packet of a stream came 0 to 50 ms before it arrived, else
`device` (bench-sessions.md §14). In P3 nothing calls `clock_source`: no offset is seeded from,
or written back to, a brain's `attrs.clock` (the sign of `BrainClock.offset_ms` is onboarding's
to state).

## 7. Events and errors

Keep existing meaningful config/part/lifecycle/suggestion/proposal/import events; add
`hardware.entity_created {entity_id,kind,parent_id}`, `hardware.parent_changed
{part_id,previous_parent_id,parent_id,version}` and config version to config updates;
`hardware.added_to_graph` / `hardware.removed_from_graph` `{entity_id,kind,count}` (§1a);
`hardware.device_dismissed {device_ref}` / `hardware.dismissals_cleared {count}` (§4);
`hardware.inspected {device_ref, inspection_id, level, rows, repo_matches}` per SOL inspection
(plus `host_id` for a robot computer's device, §4 robot computers; §4, SOL's hardware
tools); `hardware.part_linked {part_id, linked, skipped}` per approved
`hardware.link_part` (§4, SOL's hardware card tools). Robot-computer events
(`hardware.hosts_found`, `hardware.host_*`, `hardware.agent_installed`) are listed with their
payloads under "Robot computers over SSH (SOLUSDEV-326 P6)". Emit saved and connection outcomes
separately. Events contain
IDs/counts/typed outcomes, never raw local paths, calibration contents, credentials or another
project's session details.

| HTTP        | Code                                                        | Meaning                                                                            |
| ----------- | ----------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| 401/403/404 | unauthorized / forbidden / not_found                        | Existing centralized auth and no-existence-leak behavior.                          |
| 409         | config_conflict / ownership_conflict / idempotency_conflict | Stale precondition or reused key with different operation.                         |
| 409         | config_upgrade_required / proposal_changed                  | Legacy write needs review or material proposal evidence changed.                   |
| 409         | device_busy / device_ambiguous                              | Endpoint leased or identity cannot safely resolve.                                 |
| 409         | machine_unknown                                             | This API's host has no companion identity or is not registered in the project.     |
| 422         | validation_error                                            | Unknown fields, invalid reference/name/provenance/bounds or absent precondition.   |
| 403         | device_permission_denied                                    | Authorized project, but local OS access was denied; distinguish from role failure. |
| 404         | device_not_found                                            | Current attachment disappeared; saved context remains.                             |
| 503         | source_unavailable                                          | Required local runner is unavailable.                                              |

`device_busy` (SOLUSDEV-326) comes from the local runner's serial owner: one holder per device.
It is raised by `POST /detected/{device_ref}/propose` and confirm's re-interrogation, a bench
session start (`serial`, `robot`, `hardware`) and the connect coordinator (its connection error
reads "The device is already in use."), and a presence flash. `details` is `[{device_ref, holder, program}]`: `holder` is `session|interrogation|upload` only when the holder and the
caller are the same member of the same project, and `null` otherwise: for a teammate's holder
(their session or flash may be on hardware kept out of the graph and hidden from the caller,
§1a), another project's, or another program's. Sessions and a presence flash claim for their
project and the requesting member. Propose and confirm's re-interrogation pass no project or
member yet, so their `holder` is always `null`, and their interrogation is never named to
anyone. SOL's `hardware.inspect_device` passes both, so the caller's own holder is named to
them. `program` names the program holding the port, and only when Solus can see it. The holder must be a process of the same user as the API: on Linux it is found through `/proc` (the kernel's short process name, at most 15 characters, inside a 0.5 s budget); on macOS through a pinned `/usr/sbin/lsof` and `/bin/ps` (argument lists, two-second timeouts). Other users' processes are never looked at or named. The name is untrusted text: one printable line, at most 64 characters. `program` is `null` for Solus's own holders, for a teammate's or another project's holder, and whenever no same-user program is found. The message follows the holder: a Solus holder keeps its words ("<ref> is busy: a Live Bench session has it open."); a same-user program found reads "<program> is using this port. Close it, then try again."; another program that cannot be named reads "Another program is using this port. Close it (for example a serial monitor), then try again."; a teammate's or another project's holder reads "<ref> is busy: something else has it open." The lookup runs where the local runner knows the port path: the USB-serial open (so propose, confirm's re-interrogation and SOL's `inspect_device` all name a same-user program, while their `holder` stays as above), a robot connection and a presence flash. The fallback wording is used only where no path is known. A robot computer's relayed port is opened by `SerialOwner(names_local_programs=False)`, so this machine's processes are never named for it. The Solus-authored card for this error is `hardware.port_busy` (below, "`hardware.port_busy`"); its button labels it "Try again".

A refused flash wrote nothing: its plan returns to `prepared` with outcome `unchanged`.

Unsupported protocol or missing calibration blocks the requested operation with a typed setup
reason; it does not prohibit saving hardware context. Model/compatibility/simulation actions
retain their existing budgets and confirmation gates; no motion/flashing is part of discovery.

## SOLUSDEV-262 — physical topology (implementation in progress)

`GET /robots/{robot_id}/topology` reads the project's live manual robot topology without writes.
Use centralized ProjectCtx. Wrong-project, deleted or absent robot returns 404. The response is
an envelope containing `{robot_id, nodes, edges, roots}`. Nodes reference live graph entity IDs,
with name, hardware role (brain/bus/device/part), optional brain kind (host/mcu/onboard), optional
category, known channel/software/presence facts, bounded evidence and an optional measured
`clock`. The parts the robot contains join the nodes; `category` is only a legacy label read back
(the re-pointed edge's `attrs.category`, else a manual part's own) and is never written
(SOLUSDEV-326). Edges reference node IDs and carry their known protocol/address. Unknown facts
are null/absent, never guessed. Roots are entry node IDs in the robot's projection. Imported
parts retain their original graph identity. The envelope is
`{data: {robot_id, nodes, edges, roots}}`. Node keys are `id`, `name`, `role`, `brain_kind`,
`category`, `channel`, `software`, `presence`, `evidence` (`by`, `source`) and `clock`
(`{offset_ms, jitter_ms, measured_at, method}` or null). Edge keys are `id`, `source`, `target`,
`protocol`, and `address`. The renderer imports generated `RobotTopology` aliases from the
checked-in OpenAPI schema and validates responses at runtime, including a present `clock`.

**A DAG (SOLUSDEV-326).** A node may have several parents: a part may sit under two brains (bus
rows on two brains), and a brain may be reached two ways (a `via` brain and a reviewed host).
The read refuses only a cycle (409 `topology_conflict`). A node's evidence is merged across all
its parent edges, deduplicated and capped at 32. The reviewed host facts (`software`,
`brain_kind`) are also merged across all its parents; per key, the first stated value in edge-id
order wins. The renderer draws a shared node once, under its first parent, with a cross-link for
each other parent. The same part twice on ONE brain is still ambiguous: a config write that
would derive it is refused with 409 `topology_conflict`. On a one-brain config, a row that leaves
its brain implicit and a row that names the brain are on the same brain.

**Brain kinds come from the config's identity items.** `sync_topology` runs with every robot
config write and derives one `hardware_brain` per bound item. Every bound brain's node id is
`uuid5(project, "hardware_topology_v1:endpoint:" + device_ref)`, whatever its kind, so ids stay
stable when a kind changes. An `mcu` item's node has `brain_kind` `mcu` and an `onboard` item's
has `onboard` (a robot computer, keyed on its binding). A `host` item is a host-driven endpoint
(the upgraded pre-326 default): it has no kind of its own, and it sits under the reviewed host
brain when one is attached. The config never mints a host node. Host nodes keep their own id,
`uuid5(project, "hardware_host_topology_v1:host:" + machine_id)`, and come only from the
reviewed host routes below. An item's `via` derives one `hardware_connected_to` edge from that
brain to this one, with the `via` leaf's provenance as evidence. Bus nodes are per
(brain, protocol). An unbound item derives no node. A config item's kind outranks a host
declaration (`endpoint_brain_kind`).

The onboard writer `topology.upsert_onboard_brain` (for P6's survey) writes the robot computer's
`onboard` identity item into the stored config, or replaces the same device's item. An `ssh`
identity enters only when the caller passes `allow_ssh_identity`, which the connect behind the
Trust and pin card alone does (`ssh_hosts.connect_brain`); an item the config already holds needs
none (§2). Rows the config left implicit then name their brain. The config write derives the node.
The writer then
records `facts` (`clock`, `software`, and the robot-computer facts under Robot computers over SSH)
on the node, where every resync keeps them while a robot holds the computer, because a sync
merges its own facts over the node's attrs. A release removes them, and a write that adopts a node
no live robot holds drops them unless the writer is the member who connected it (§4, "Releasing a
computer"). An unchanged item writes no config version. The
item's `via` may name any other brain of the config, whether the item is new or replaces one.
Nothing is written when the result would not validate. An unknown, self or circular `via`, a
malformed device ref, a 17th brain or an oversize document is 422 `validation_error` with the
reason. A robot whose only brain is unbound and owns implicit rows is 409 `config_conflict`
until that brain is bound.
`topology.clock_source(topology, part, device_stamped=, endpoint=)` names the brain whose clock
stamps a part's data (see `docs/contracts/telemetry-packet.md` §3).

This endpoint does not enumerate or open ports, create missing topology, mutate CONFIG, or
resolve ambiguous ownership. Stored legacy evidence is transformed by a snapshot-backed data
migration, and accepted new hardware writes maintain topology in their existing transaction.
Category records may remain as compatibility ownership storage, but are not topology nodes.
Runtime adapters consume the same preserved config/binding facts; a visual parent is never
permission to operate a device. Source extraction and manual changes remain reviewed proposals.

### SOLUSDEV-262 — declined link evidence

Rejected device/part-to-robot suggestions stay rejected for the same project, subject kind,
subject reference, target robot and canonical evidence set. Evidence ordering and duplicate
records do not make a new set. A changed evidence set may create a new proposal; neither
confidence display, regenerated reason wording nor a repeated scan reopens the old proposal.
Pending suggestions remain deduplicated. Persistence and decisions share the existing project
lock so concurrent rediscovery/decline cannot recreate a dismissed suggestion. No automatic
attachment or new route is introduced.

### SOLUSDEV-262 — reviewed local host topology

Two member-only, verified-user routes under `/robots/{robot_id}/topology/host`:

- `POST /propose`: body `{endpoint_id, machine_id, local_source_id, software_entity_id?,
endpoint_brain_kind?}` where IDs are UUIDs, machine_id is bounded opaque identity, and
  endpoint_brain_kind is optional `mcu` (an explicit user declaration, not a USB inference).
  Returns `{data:{proposal_digest, host_name, endpoint_id, machine_id, local_source_id,
software_entity_id, endpoint_brain_kind, topology, notes}}`. Topology previews the proposed
  host/USB nesting without writes. Digest binds current graph/config/source evidence and inputs.
- `POST /confirm`: same body plus `proposal_digest`, with UUID `Idempotency-Key`. Recompute all
  authority and evidence within the project lock, reject changed evidence with409
  `proposal_changed`, then persist and return `{data:RobotTopology}`. Use the existing 24-hour
  account/project-scoped hardware operation ledger. A replay performs no new mutation.

The exact caller user/team/project bridge session must match machine_id and the active,
caller-owned LOCAL source (its machine_id and user_id must also match). The source's canonical
local clone must exist. Optional software must be that local clone/folder or a same-source local code/file entity.
Remote code-host repositories are references, not the running control software. This association
is a user declaration of local control software, not proof of a running process. The local hardware provider must read its fixed,
private companion identity without creating files and match the session before associating its
currently enumerated USB endpoint. Missing provider/identity, cloud-only execution, stale source,
wrong endpoint or another user's source refuses; client machine_id alone grants no authority.

Host IDs are project+machine scoped; USB bus and existing endpoint IDs are stable. Persist
reviewed host edges separately from CONFIG-derived edges so config resync preserves the
association when its endpoint remains valid and removes stale connectivity when it changes.

**Per endpoint (SOLUSDEV-326).** A robot may have several USB brains on one host. An attach is
scoped to its `endpoint_id`. The robot → host and host → USB edges are shared, and each records
the set of endpoints it serves (`attrs.endpoint_ids`; pre-326 rows hold one `endpoint_id`, which
is still read). A second endpoint's confirm joins the same host and USB bus and keeps the first
endpoint's wire. Re-attaching an endpoint, to the same or another host, releases only that
endpoint's edges. A shared edge that still serves another endpoint is kept, pruned to the
endpoints it still serves. Config resync keeps a host edge while any endpoint it serves is still
a brain of the robot, and prunes the rest.

**`endpoint_brain_kind`.** This optional field is an explicit `mcu` declaration, recorded on the
USB → endpoint edge as overlay `brain_kind`. A later confirm that declares nothing keeps the
earlier declaration. A kind the config already states is never copied into the overlay. On read,
the config item's kind (`mcu`/`onboard`) wins. The declaration shows for a `host` item, which
states no kind.
No CONFIG subjects, calibration or runtime ownership changes. Shared hosts retain one identity;
per-robot software declarations must not overwrite another robot's evidence. MCU kind is only
set from explicit accepted declaration or exact board evidence. Host presence reports only
what is verified, never assumes the loop shim is installed. Emit graph change and a bounded
hardware topology confirmation event. No hardware writes are authorized by either route.

### SOLUSDEV-262 — authorized extraction review

`POST /robots/{robot_id}/topology/extraction/propose` accepts strict body
`{brain_id: UUID, source_ref: "source:<UUID>", source_kind: "firmware" | "host_config"}`.
Require centralized project membership, member role and verified user. The live brain must
belong to the requested robot projection. Resolve the reference from the caller's private
hardware-source state through the local runner; never accept paths or expand to a parent folder.

Return `{data: {robot_id, brain_id, source_ref, proposal_digest, extraction}}`, where extraction
is the bounded internal TopologyExtraction shape. Its source namespace is server-generated.
Digest binds project/account, robot/brain identity and versions, opaque source reference, verified
content digest, extraction kind and canonical evidence. Recheck scope and bytes after parsing;
stale evidence refuses. Absolute file paths and path-bearing port/calibration fields are not
returned, logged or emitted. No graph, CONFIG, calibration, operation-ledger or hardware writes.

Use existing portable failures: 404 not_found, 409 source_changed/proposal_changed, 422
relink_required/validation_error and 503 source_unavailable. Unsupported kinds/formats refuse;
successful empty extraction is distinct from invalid or unavailable input. There is no generic
extraction-confirm route in this slice.

### SOLUSDEV-262 explicit extraction acceptance

POST `/api/v1/projects/{project_id}/hardware/robots/{robot_id}/topology/extraction/confirm`
uses centralized ProjectCtx + verified member and the same authorized one-file acquisition as
propose. Strict request extends ExtractionRequest with proposal_digest, operation_id(UUID),
selections:[{row_index:int>=0,name:string1..120,entity_id?:UUID}] (1..256). Each index is unique.
Recompute source bytes and proposal under the project lock; mismatch409. Referenced retained
entity must belong to this robot's current topology and project. No auto-assignment from names.
A new selection creates a nonoperational evidence node; explicit retained identity adds evidence
without replacing it. Source evidence never silently changes CONFIG/calibration or starts I/O.
Store reviewed rows and typed evidence-only graph relations to the scoped brain, with exact source
namespace/digest and user provenance. Canonical operation replay returns the same IDs; changed
body with reused operation ID409. Response {robot_id,brain_id,proposal_digest,entity_ids,created}.
Emit identifier-only scoped graph event after commit. Empty extraction is displayed, not accepted
as invented devices. CONFIG projection resync preserves independently reviewed evidence nodes.

Presence preparers are provider-owned internal capabilities (not client-supplied executables).
Their immutable result carries source UTF-8, firmware bytes, source/binary SHA256, bounded profile
and observed connection identity. Preparing is side-effect-free on hardware; applying is exposed
only as a registered confirmation-required SOL tool. Initial API/brain-card integration is added
against these concrete preparers, not a placeholder flash acknowledgement.

### SOLUSDEV-262 local presence preparation and gated flash

Provisioned onboard companion fixture/runtime seam: `POST /api/v1/projects/{project_id}/hardware/companion-deployments/prepare`
accepts only `{target_id:UUID,artifact_id:UUID}` and requires a verified project member.
Returns 201 `{plan_id,target_id,artifact_id,artifact_sha256,target_version,status:prepared}`.
It is unavailable (503) unless the desktop/local host explicitly supplies a scoped deployment
service factory; the cloud/default application never opens SSH. The provider resolves the target
for the current project/user; request bodies cannot specify hosts, paths, credentials or commands.
Only retained, caller-owned, project-scoped offline bundle artifacts from a trusted bundle builder
are eligible. A system graph plan binds the creator, target version, host authority and byte digest.
Registered `hardware.deploy_companion({plan_id})` requires complete central confirmation. Preview
includes target, instance, version, bundle digest, prerequisite service enrollment and restart.
Execution revalidates all authority, persists uncertainty before remote work, and requires a fresh
authenticated companion handshake before success. Attempted plans never retry automatically.
The initial provider requires `/usr/local/libexec/solus-companion-deploy.py`, a pre-enrolled
`solus-companion.service`, and private `~/.solus/companion-deploy` state. Bare-target bootstrap
stays deferred. The hosted API still never opens SSH. On a local API, live SSH to a robot computer
exists only through the host tools in "Robot computers over SSH (SOLUSDEV-326 P6)" under SOL's
hardware tools: they take a candidate or brain id for the computer. Their other arguments are chosen
by the model and checked by Solus: a `name` for `find_hosts`, `items`, `domain_id` and `rmw` for
the survey (fixed names and a whole number), `roots` for `find_host_code`, `path` and `start_line`
for the file read, `path` and `content` for the folder and file writes, `user`, `port` and
`target` for `connect_host`, and `unit` for the restart. No tool takes a command. Live SSH also
runs through the approved programs listed in the residuals of that section (`rsync`, `sshpass`,
`autossh`, `slogin`, `dbclient`, `plink` and others). This companion deploy route is unchanged by
P6.

Existing-firmware integration uses a separately selected authorized LOCAL source and an exact
existing `.ino` path from its manifest. The offer displays include/setup/loop telemetry snippets
for explicit numeric variables, channel names, units and existing baud. It requests a complete
machine-file diff with `force_confirmation:true`; it never treats a hardware `source:<UUID>`
reference or a connected remote repository as a machine workspace grant. Serial conflicts,
ambiguous anchors or inaccessible source files refuse the offer; no flash or loop execution follows.

The presence base `/api/v1/projects/{project_id}/hardware/robots/{robot_id}/brains/{brain_id}/presence`
also supports a reviewed wiring workflow. All routes require a verified project member:

- `POST /wiring/propose`: `{profile_id,mode:typed|schematic|probe,wiring?:[{channel,pin,kind:analog_input|digital_input}],source_id?:UUID,run_id?:UUID}`.
  At most 16 declared inputs; typed mode requires explicit declarations. Schematic mode reads
  only a visible project electrical source; probe mode reads only a retained project run for
  this robot/device. Source and run observations remain evidence, never guessed drivers.
  Returns `{proposal_id,digest,profile_id,mode,wiring,observations:[{detail,confidence}],unresolved,status:proposed}`.
- `POST /wiring/{proposal_id}/accept`: `{digest}` rechecks the same actor, target CONFIG,
  source/run evidence and proposal digest. Returns `{proposal_id,digest,status:accepted}`.
  Acceptance persists graph evidence attached to the brain; no transport opens and no CONFIG
  part or pin ownership is invented. Stale evidence returns 409; inaccessible evidence returns 404.
- Existing `/prepare` adds `kind:topology` and `wiring_proposal_id:UUID`. That kind requires
  a current accepted proposal, revalidated during compile and again at flash confirmation.
  Supported inputs generate named readings; an explicitly accepted empty proposal generates
  heartbeat only. Unsupported/I2C observations remain unresolved, never fabricated devices.

Provider profiles own pin validation: Uno A0–A5, Nano A0–A7, digital D2–D13. Serial pins,
duplicate channels/pins and output modes are refused. Firmware supports bounded status queries
and input telemetry, with no actuation. Probe analog values cannot establish attached hardware;
zero I2C responders cannot establish empty wiring. The erase preview always warns that a linked
repository may contain the existing sketch. A reference repository is not local control code.

`GET /api/v1/projects/{project_id}/hardware/presence/profiles` returns bounded installed provider
profiles with display labels and availability; verified member only. `POST /hardware/robots/
{robot_id}/brains/{brain_id}/presence/prepare` accepts {profile_id,kind:heartbeat|probe,channel}
(strict bounded fields). It resolves the brain's accepted connection, captures current enumerated
USB identity, refuses boards with incompatible vendor profile or accepted actuator bus, and
compiles without device writes. Returns {plan_id,source,source_sha256,binary_sha256,target,profile,
status:prepared}; source/binary artifacts are retained, plan graph node references robot/brain.
Unavailable compiler/profile returns explicit503; no fake prepared record. No native paths accepted.

Registered tool `hardware.prepare_presence` (SOLUSDEV-326 P5) is this route for SOL, with no card:
preparing compiles and retains a plan and writes nothing to a board. It takes
`{robot_id, brain_id, profile_id: uno_avr|nano_avr, kind: heartbeat|probe|topology, channel,
wiring_proposal_id?}` (strict; `topology` requires the accepted proposal and no other kind takes
one), runs the same `PresenceService.prepare` as the requesting member, emits the route's
`hardware.presence_prepared` payload and returns `{plan_id, source_sha256, binary_sha256, profile,
status}`: never the source, which the flash card shows in full. It is registered only beside
`hardware.flash_presence`, with the local provider. A refusal reaches the model as `not_found`
(404), `unavailable` (409, 503) or `invalid_args`, and rolls the tool's work back.

Registered tool `hardware.flash_presence` accepts only {plan_id:UUID}, requires_confirmation=true.
Registry is rebuilt through get_sol_registry with requesting user/project, artifact store and the
local provider. No raw registry invocation route is added. Preview reads the exact retained source/
binary digests and fresh target snapshot; includes full source, binary SHA256, profile, target,
erase warning. Source/private plan creation identity is checked. Decision revalidates plan status,
artifact bytes, graph binding and USB identity, and obtains machine-wide exclusive advisory serial
ownership before upload; device-in-use fails before upload. Since SOLUSDEV-326 the upload also holds
the serial owner for its whole run, claiming for the plan's project and the requesting member, and
a device in use is `409 device_busy` (§7); a failed identity or wiring re-check stays
`409 presence_in_use`. The uploader re-resolves immediately before opening. Successful result
marks flashed; pre-write
failure unchanged; interrupted/error write unknown. No automatic resume or retry of an unknown
flash. Existing central approval log records decision; scoped presence event records
IDs/status/digests only. Serialless QA autoapproval remains forbidden. The initial provider is
local dev only; cloud exposes no local flash capability.

Transport-only MCU acceptance: the existing detection confirm request adds explicit
`connection_only:true` (defaultfalse). Only a freshly revalidated USB identity with no recognized
driver/rows is eligible. Accepted rows must be empty. Persist identity + an empty nonoperational
CONFIG and topology; firmware/protocol stays unknown and no session starts. This explicit action
lets an unprogrammed MCU reach the presence preparation card without inventing a driver. Existing
robot/identity conflicts and project operation replay safeguards apply; it never replaces an
operational configuration or flashes hardware. UI labels this action Add MCU connection and
shows the existing firmware-unknown warning.

### SOLUSDEV-262 retained-part rediscovery

When a device binding is missing, an exact retained part identity may support a rebind suggestion
without requiring every observed bus address to have been accepted previously. A candidate must
have one unambiguous canonical robot owner, membership in that owner's retained CONFIG, and a
matching fresh device reference and bus address. Names, model similarity and unmatched addresses
are not identity evidence. Acceptance preserves the existing partial part/calibration map and does
not create parts for other responding addresses. Conflicting owner evidence produces no suggestion.

### Explicit CAD/part link review

`POST /hardware/parts/{part_id}/suggestions` requires verified project membership with member
role. It accepts no body and returns the existing bounded suggestion list envelope. It recomputes
only confirmed canonical/same-identity graph evidence from the unassigned source part to one
canonically owned robot part; names and shape similarity alone yield no suggestion. Foreign or
missing parts return 404. Existing decline evidence memory applies. Existing suggestion accept
revalidates the exact association and delegates to the normal part-attachment transaction; stale,
ambiguous or conflicting ownership returns a non-mutating refusal. No hardware session starts.

# Demo acceptance follow-up: authorized repo proposal evidence

### Schematic input evidence

In schematic mode each nonempty wiring row also identifies `component_entity_id`
and `connected_entity_id`, two distinct visible components in the selected source.
Both must have connector-owned `connected_to` edges to the same net. The selected
component edge must explicitly identify the requested logical pin, either in
`pins` itself or its exported `pin_functions` mapping (physical pin number to
declared logical function). Names, net labels, profiles and model suggestions are
not evidence of a pin assignment. Missing, ambiguous or mismatched evidence refuses
with `409 wiring_unproven`. Typed/probe modes cannot claim schematic component IDs.
The complete graph snapshot continues to bind acceptance and later compilation;
changed connectivity requires fresh review. Empty wiring remains a truthful empty
proposal. KiCad XML and S-expression exports preserve optional `pinfunction`
observations on these edges without inferring omitted names.

Stable-device propose and confirm accept optional `source_refs: string[]` (maximum 32,
unique opaque `source:<UUID>` references). Every reference is read through
`LocalHardwareSources` using the authenticated account and project, only on an installed
local runner. Raw `repo_root` remains rejected. Propose parses bounded verified UTF-8
bytes through registered private parser capabilities; no repository code executes and
no adjacent file or external calibration cache is read. Unknown runtime normalization
remains unknown. Matches retain opaque source provenance and content-bound identities.

Confirm revalidates all supplied source grants and content digests before reusing a
proposal. Proposal cache identity includes account, project, device and the evidence
snapshot; a different account, revoked grant or changed source cannot accept cached
repo names. A stale or missing source requires relinking/review, never a silent fallback.
The desktop supplies references from its account/project hardware source picker, never
local paths; source changes invalidate pending proposals. Existing requests without
source references retain wire-only behavior. Choosing a repo role is explicit and binds
to stable device identity, never its current tty path.
