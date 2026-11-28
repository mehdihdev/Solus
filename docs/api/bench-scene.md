# SOLUSDEV-262 — client kinematic scene

## Initial graph-backed CAD import (demo follow-up)

GET `/cad-sources?include_assemblies=true` includes eligible assemblies for initial
imports; the default remains leaf-only for existing mesh bindings.

POST `/cad-imports` accepts strict `{robot_id,source_entity_id,expected_revision}`.
Verified project members only; source and all selected descendants must be visible
in the same project/source/document/element/revision. The selected entity may be
an assembly or leaf. Bounded 128 leaves; cycles/ambiguous occurrences refuse.
Returns202 `{import_id,status,job_id}`. GET `/cad-imports/{id}` returns the scoped
status, reason and resulting `model_id` when complete. No local/remote paths or
caller-supplied geometry are accepted. An import request is explicit; it never
starts robot motion or confirms joint mappings.

The existing source sync/cache boundary obtains the exact STEP export; no second
provider export or independent polling loop. Cached bytes are account-scoped and
revision-bound. A cache miss queues the existing authorized source acquisition;
provider allowance failures remain explicit. Heavy tessellation runs in the
existing bounded isolated worker. CAD display tessellation tries at most three
linear/angular tolerances (0.1mm/0.5rad, 0.4mm/0.8rad, 2mm/1.5rad), retaining every
selected occurrence and exact transforms. The 50,000-triangle and 8MiB limits,
25-second wall deadline and 20-second CPU limit apply across the complete job,
including retries. Mesh output targets at most 6MiB to reserve serialization
headroom for transformed coordinates and normalized metadata; final placed output
still must fit 8MiB. Exhaustion reports a safe bounded-display-limit reason;
no partial geometry is accepted. Pending imports and resulting scene models are
graph-backed, with project-scoped refresh events after commit. Repeated pending
requests for the same selection reuse the pending import.

STEP projection preserves full parent-relative rigid transforms in addition to
legacy millimetre translations. Import composes these transforms and converts
translation/vertices to metres exactly once. Missing transform evidence refuses;
bounding boxes or guessed identity rotations are never substituted. Bump the
projection marker so cached source exports can rebuild old graph observations.
Each leaf keeps its exact occurrence/source binding for ordinary CAD refresh.

Initial geometry has zero movable joints unless verified semantic joint evidence
exists in the graph. Static output explicitly states that CAD contains no verified
motion-joint definitions. No name matching or fabricated kinematics. Retain the
normalized geometry as a scoped artifact and reuse the existing scene model,
placement and mapping services. Successful later refresh reconciles transforms,
source revision and digest while preserving model identity and valid mappings;
failure preserves prior geometry with a visible stale reason.

SOL may list eligible sources, propose this import through the existing central
manual approval gate, and read its status using registered in-process scene tools.
The preview names the selected graph source/robot/revision and static limitation.
The Bench scene pane exposes the same source import and progress/status using these
routes. No shared contract, bridge frame, arbitrary export endpoint or physics
executor is added.

The Scene window that read these routes is retired from the bench (SOLUSDEV-330 P8, "The twin"
below); its routes stay for SOL and the simulation.

Governing SPEC §4 / attachment L2, sol-artifacts, telemetry-viz-out, widget-canvas.
This adds generic imported models beside (not replacing) the separately reviewed single
simulation template. No physics server or runtime motion is started.

All routes `/api/v1/projects/{project_id}/bench/scene`, centralized ProjectCtx and verified
member. Foreign/deleted robots, model nodes, sources and artifacts return404.

- GET /models → envelope {models:[...]}, maximum32 models per project. From SOLUSDEV-330 P8 a
  scene model whose robot the viewer cannot read is left out (`SceneService.all()`).
- POST /models → {robot_id,artifact_id,name(1..120),format:urdf|mjcf,
  source_entity_id?:UUID, source_revision?:string(1..128)} →201 model.
  Explicitly uploaded bounded XML only; retain file through existing .solus docs filing;
  create bench_scene_model graph node and references robot/document/source edges.
- PUT /models/{id} → same import payload plus expected_version:positiveint →200 replacement,
  preserving identity and display pose, clearing mappings if joint structure or source changes;
  concurrent version mismatch409. Updates use explicitly reimported revision, no guessed remote path.
- PUT /models/{id}/mapping → {expected_version,bindings:[{joint,part_entity_id,
  device_id,signal,unit:rad|deg|m,scale:finite,offset:finite}]} →200 model.
  Explicit user confirmation. Verify accepted part belongs to the selected robot and device
  mapping still matches current CONFIG; no matching based on similar names. Bounded128 unique
  joints; reject fixed joints, duplicate part/signal bindings and incompatible unit/dimension.

Every single-model route (`PUT /models/{id}`, `PUT /models/{id}/mapping`,
`PUT /models/{id}/cad-bindings`) answers the same 404 `not_found` for a scene model whose robot
the viewer may not read, or whose `robot_id` attr is missing or malformed, and writes nothing
(SOLUSDEV-330 P8: `SceneService.entity(id, KIND)` also reads the model's robot through
`self.entity(uuid.UUID(attrs["robot_id"]), "physical_robot")`). Every `all()` caller (this list,
SOL's scene tools) inherits the same filter. The 32-model cap and everything else hold.

Model response id,robot_id,name,version,artifact_id,source_entity_id/revision,source_current,
normalized model(links, joints, visual primitives, warnings), bindings. Jointless model remains
visible with reason; stale source/config invalidates live binding until reimport/reconfirmation.
XML: <=1MiB, <=128 links/joints, <=512 visuals, bounded depth/numbers/names. Reject DTD,
entities, includes, plugin/code, malformed cycles/duplicate names/missing links, unknown moving
joint types or ambiguous defaults. URDF fixed/revolute/continuous/prismatic; MJCF nested bodies
with hinge/slide and explicit coordinates. Mesh references are inert: never fetch URL/file/package
paths; surface missing mesh geometry and render joint/link structure honestly. Assets require
separate explicit artifact association before loading; primitive geometry is directly supported.
Model parsing runs off request event loop. Emit scoped identifier-only mutation events and graph
refresh after commit. Read never creates graph records. No change to packages/contracts.

### Explicit STL artifact association

Import/reimport optionally includes `meshes:[{reference:string(1..512),artifact_id:UUID}]`
(maximum64, unique exact reference). URDF references match `mesh.filename` exactly; MJCF
geometry names resolve only through that XML's asset mesh declarations and their `file`.
No basename inference, URI fetching or filesystem resolution. Each artifact is independently
project/account checked, bounded, validated, and retained in .solus docs. Total XML plus mesh
input <=8MiB and <=50,000 triangles per model. Parser work remains off the event loop.
Normalized `model.meshes` maps opaque SHA256 keys to `{vertices:number[]}` (nonindexed triangle
xyz coordinates). Mesh visuals add `mesh_key:string|null` and positive finite `scale:[x,y,z]`.
Normalized serialized output <=8MiB. Missing association keeps explicit unavailable geometry;
unused, duplicate, malformed or excessive supplied references are rejected. Source-current
means the source entity/version/attributes and accepted CONFIG snapshot still match; a changed
source requires reimport, a changed CONFIG requires mapping reconfirmation.

## Source-linked CAD geometry refresh (SOLUSDEV-262)

GET `/bench/scene/cad-sources` returns bounded eligible project CAD leaf entities with opaque
IDs, display names and observed microversion. PUT `/bench/scene/models/{id}/cad-bindings` accepts
strict {expected_version,bindings:[{mesh_key,source_entity_id}]} (unique existing mesh keys,
project-visible unambiguous CAD leaves). Verified member only, tenant404, optimistic conflict409.
Returns202 {model,refresh_status,job_id}; queues existing normal source sync for initial capture.
Subsequent successful webhook/sweep syncs refresh bound meshes from that sync's exact STEP
export, without a second export or independent polling loop. An applied review of the unit refreshes them from the exports its review fetched
(`cad_refresh.capture_stored`); when one is no longer stored, nothing is written and the scene reads
stale. Model response includes bounded
per-binding observed microversion and refresh_status. A failed sync/ambiguous occurrence/missing
OCCT/oversized geometry preserves previous mesh with an explicit stale/error state. Geometry
updates preserve scene model ID, placement key, link/joint structure and still-valid confirmed
mappings. No inferred motion or name-based source association.

### Regeneration of generated simulation models (SOLUSDEV-322 P6-T2)

`cad_refresh.complete(..., enqueue=)` runs after the bound models are refreshed. For each refreshed
scene it reads `simulation/model_job.regeneration_requests`: every `simulation_model` with
`origin="system"` and `attrs.scene_model_id` = the scene whose `attrs.cad_microversion` differs
from the scene's `source_revision` yields one `run_generate_sim_model` request
(`{project_id, robot_id, name, requested_by, source_entity_id}` from the model's own attrs), queued
by name under the id `run_generate_sim_model:<project>:<sha1(request)>` so a request still waiting
is never queued twice. The worker passes `pool_enqueue(ctx["redis"])`; without a queue nothing is
queued and the refresh completes as before. The old model is never deleted or edited by the hook:
the job registers the new definition beside it (a same definition is reused). A queue failure is
logged and never fails the refresh.

## The twin (SOLUSDEV-330 P8)

**Status:** PLANNED (tier-1, ADR-032), delivery P8a. **Authority:** ADR-044 item 6 ("The twin is
drawn from the synced copy; Live Bench makes no connector call"), the ADR-038 amendment "Live
Bench twin meshes outlive a revoked connection" (below, as committed), the calibration keys of
[hardware-config.md](../schemas/hardware-config.md) "Joint zero (SOLUSDEV-330 P8)", CLAUDE.md §7.
The tables: [twin-meshes.md](../schemas/twin-meshes.md). A recorded run's twin: [bench-runs.md](bench-runs.md)
"The run's twin (SOLUSDEV-330 P8)". What the bench draws: [live-bench.md](../wireflows/live-bench.md)
§6 "Digital twin". Code: `livebench/twin/` (no vendor word in its code, comments or imports).

A Digital twin draws the CAD nodes a person sends with "Show on Live Bench" (`cad` roots), and on
its own the CAD nodes that bench parts are linked to (`auto` roots). A robot whose parts have no
CAD link draws its URDF or MJCF scene model as its twin (`scene_model` root).

**The zero-call guarantee.** Live Bench makes no connector call: no route here builds a connector
client, enqueues a sync or reads a credential. Geometry comes from the synced copy (the graph's
CAD nodes and their attrs), from mesh rows Solus already made, and from the stored export read
from the integration cache by a connector-owned hook that builds no HTTP client. Nothing is ever
fetched to fill a gap: a body with no mesh is drawn as an outline box with its reason.

### The routes

All under `/api/v1/projects/{project_id}` (router `twin_router`, prefix
`/api/v1/projects/{project_id}/bench`). Every route: authenticated through `ProjectCtx` (no token
401), `require_verified` at router level, the member role (a viewer gets 403), team-scoped, 404
for another team's project and for an unknown or hidden row alike. Inputs are Pydantic models with
`extra="forbid"` and bounds. Malformed input answers one 4xx with one log line naming ids and a
fixed reason, never a byte of the input.

```text
  GET  /bench/twin?root=<uuid>(0..8)&part=<uuid>(0..64)     -> 200 envelope(TwinOut)
       422 validation_error: more than 8 roots or 64 parts, a malformed uuid. No data event (a read).
  POST /bench/twin/meshes  body MeshRequestIn                -> 202 envelope(MeshRequestOut)
       429 twin_mesh_queue_full (the process's runner is full), 429 twin_mesh_team_busy (the per-team
       cap); each with `rate_limit.exceeded` {budget: <the code>}.
       Event `bench.twin_meshes_requested` {queued, ready, refused}.
  GET  /bench/twin/meshes/{mesh_id}?node=<uuid>[&run=<uuid>] -> 200 application/json (the mesh JSON bytes)
       Header `Cache-Control: private, no-store`.
       404 not_found for anything else: unknown, another project, not ready, a non-pinned mesh of an
       older revision, a node or a run the viewer may not read.
  GET  /bench/cad-nodes?q=<0..120 chars>                     -> 200 envelope(CadNodesOut)
```

`root` and `part` are repeated query parameters. `GET /bench/twin` reads only: it never makes a
mesh row (backfill is asked for by `POST /bench/twin/meshes`, never by a GET).

**The mesh read** requires the CAD node it is drawn for, so "unreadable to anyone who could not
read the CAD node" is one check, also after a revocation:

- **Without `run`** (the live twin): `node` is a CAD node the viewer may read, live, of this mesh's
  source, document and element, at the mesh's export revision and fingerprint, its key in `keys`.
- **With `run`** (a pinned twin, bench-runs.md "The run's twin"): the viewer may read the run
  (`run_visibility.load_visible`), the run has a pin, the pin holds a body for `node` whose
  `mesh.mesh_id` is this mesh, and the viewer may read `node`, live or tombstoned. No revision
  match: a re-sync moved the node to a newer revision. A pinned mesh of an older revision is served
  only this way, never by the live rule.
- `Cache-Control: private, no-store`: proprietary geometry is never kept in a viewer's disk cache;
  the renderer holds it in memory for the twin window's life.

**The add menu's CAD read** (`GET /bench/cad-nodes`): visible connector-origin mechanical `part`
nodes, live, whose name contains `q` (ILIKE with `%` and `_` escaped, bound parameter);
assemblies first, then by name and id; at most 64, `more` when past it.

The two run pin routes (`PUT` and `GET /bench/runs/{run_id}/twin`) are in bench-runs.md.

### Words and shapes

Every model is `connectors.contracts.FrozenModel` (frozen, `extra="forbid"`), fields in declaration
order, in `livebench/twin/twin_types.py`. Times on the wire are aware UTC. **Matrices on the wire are
16 floats, row-major, rotation unit-free, translation in METRES.** Mesh vertices are metres in the
part's own frame.

```text
  TwinRootKind = Literal["cad", "auto", "scene_model"]
  MeshStatus = Literal["queued", "ready", "refused"]
  TwinReason = Literal[
      "no_stored_geometry",   # the hook found no export for this revision (none cached, or expired)
      "too_large",            # the stored export is over 8 MiB (checked before the child starts)
      "too_detailed",         # the child's CadGeometryError (over 50,000 triangles or 6 MiB after three deflection levels), or its 25 s timeout
      "unreadable",           # any other refusal of the child: a missing or ambiguous occurrence key, no triangles, a bad coordinate, an external reference, a crash or a non-zero exit
      "preparing",            # a mesh row is queued
      "connection_revoked",   # no mesh yet, and the source's connection is not connected
      "no_geometry_here",     # this server cannot tessellate (connectors/step_parser.step_reader_available() is False)
      "over_twin_cap",        # past TWIN_MAX_BODIES or TWIN_MAX_TRIANGLES, or a leaf past its element's 128th
      "not_in_workspace",     # a pinned body whose CAD node is gone
      "no_size",              # no bbox in the synced copy: drawn as nothing, listed with this reason
  ]
  JointKind = Literal["revolute", "prismatic"]
  BindingStatus = Literal["bound", "not_moved"]
  BindingReason = Literal[
      "no_joint_frame", "two_joints", "no_position_channel", "two_position_channels",
      "shared_joint", "two_cad_links", "zero_out_of_range",
  ]
  ZeroState = Literal["not_confirmed", "set", "out_of_range"]
  CadLinkState = Literal["live", "broken"]
  CadLinkReason = Literal["removed_from_cad", "link_retracted"]   # a revoked connection breaks no link (the twin still draws)

  class TwinRootOut(FrozenModel):
      id: UUID                               # the CAD node, or the robot for kind "scene_model"
      name: str = Field(max_length=TWIN_NAME_MAX_CHARS)
      kind: TwinRootKind
      robot_id: UUID | None = None           # the robot a root of kind "auto" or "scene_model" belongs to
      scene_model_id: UUID | None = None     # set exactly when kind == "scene_model"

  class TwinMeshRef(FrozenModel):
      mesh_id: UUID
      key: str = Field(min_length=1, max_length=TWIN_KEY_MAX_CHARS)   # the occurrence key inside the mesh JSON
      status: MeshStatus
      triangles: int | None = Field(default=None, ge=0, le=TWIN_MAX_TRIANGLES)

  class TwinBody(FrozenModel):
      cad_node_id: UUID
      name: str = Field(max_length=TWIN_NAME_MAX_CHARS)
      root_id: UUID
      group_id: UUID | None = None
      parent_body: UUID | None = None        # the mate tree's parent; None: fixed to its root
      joint_id: UUID | None = None           # the moving mate whose child this body is
      matrix: list[float] = Field(min_length=16, max_length=16)      # placed in its root's frame; translation in metres
      bbox_min_m: list[float] | None = Field(default=None, min_length=3, max_length=3)
      bbox_max_m: list[float] | None = Field(default=None, min_length=3, max_length=3)
      mesh: TwinMeshRef | None = None
      reason: TwinReason | None = None       # why there is no ready mesh; None when mesh.status == "ready"
      linked_part_id: UUID | None = None     # the visible part linked to this body

  class TwinJoint(FrozenModel):
      id: UUID                               # the mates_with edge
      kind: JointKind
      parent_body: UUID
      child_body: UUID
      axis: list[float] = Field(min_length=3, max_length=3)          # unit vector, root frame
      origin_m: list[float] = Field(min_length=3, max_length=3)      # root frame, metres
      from_mate_order: bool                  # True: the moving side follows the CAD's listing order

  class TwinGroup(FrozenModel):
      id: UUID
      name: str = Field(max_length=TWIN_NAME_MAX_CHARS)

  class TwinBinding(FrozenModel):
      part_id: UUID
      cad_node_id: UUID
      joint_id: UUID | None = None
      channel: str | None = Field(default=None, max_length=128)       # the part's one position channel
      zero: float = 0.0                      # in the joint's twin unit: degrees (revolute) or millimetres (prismatic)
      direction: Literal[1, -1] = 1          # the part's `twin_direction`: the position is multiplied by it, then `zero` is added
      zero_state: ZeroState = "not_confirmed"
      lower: float | None = None             # the part's limits (config, then definition), twin unit
      upper: float | None = None
      status: BindingStatus
      reason: BindingReason | None = None    # set exactly when status == "not_moved", or for zero_out_of_range

  class CadLinkOut(FrozenModel):             # also the part view's new field (bench-sessions.md §13)
      state: CadLinkState
      cad_node_id: UUID
      name: str = Field(max_length=TWIN_NAME_MAX_CHARS)   # the CAD node's name as last synced
      reason: CadLinkReason | None = None    # set exactly when state == "broken"
      broken_at: AwareDatetime | None = None

  class TwinOut(FrozenModel):
      roots: list[TwinRootOut] = Field(default_factory=list, max_length=TWIN_MAX_ROOTS)
      bodies: list[TwinBody] = Field(default_factory=list, max_length=TWIN_MAX_BODIES)
      joints: list[TwinJoint] = Field(default_factory=list, max_length=TWIN_MAX_BODIES)
      groups: list[TwinGroup] = Field(default_factory=list, max_length=TWIN_MAX_GROUPS)
      bindings: list[TwinBinding] = Field(default_factory=list, max_length=TWIN_MAX_PARTS)
      links: list[CadLinkOut] = Field(default_factory=list, max_length=TWIN_MAX_PARTS)   # broken ones only
      synced_at: AwareDatetime | None = None # the newest Source.last_synced_at among the bodies' sources
      cut: int = Field(default=0, ge=0)      # leaves past TWIN_MAX_BODIES, named nowhere
      pinned: bool = False                   # True only from the run pin read

  class CadNodeRow(FrozenModel):
      id: UUID
      name: str = Field(max_length=TWIN_NAME_MAX_CHARS)
      kind: Literal["assembly", "part"]       # attrs.is_assembly
      source_name: str = Field(max_length=TWIN_NAME_MAX_CHARS)

  class CadNodesOut(FrozenModel):
      nodes: list[CadNodeRow] = Field(default_factory=list, max_length=CAD_NODES_MAX)
      more: bool = False

  class MeshRequestIn(FrozenModel):
      cad_node_ids: list[UUID] = Field(min_length=1, max_length=MESH_REQUEST_MAX)

  class MeshRequestOut(FrozenModel):
      queued: int = Field(ge=0)
      ready: int = Field(ge=0)
      refused: int = Field(ge=0)              # a row refused for this revision, or a node that cannot have one

  class TwinPinIn(FrozenModel):
      roots: list[UUID] = Field(default_factory=list, max_length=TWIN_MAX_ROOTS)
      parts: list[UUID] = Field(default_factory=list, max_length=TWIN_MAX_PARTS)
```

**Rules every builder of a `TwinOut` follows.** Bodies in walk order (depth first, children by
`(name, id)`); every `group_id`, `parent_body`, `joint_id` and `root_id` names a row of this
answer; a body is listed at most once, under the first root that reaches it; a name is
`agent.cards.single_line(name, TWIN_NAME_MAX_CHARS)`. **Part ids are filtered first**: the `part`
ids a read is sent (and a robot root's parts) pass through the viewer's scope
(`graph/read_scope.py:resolve_scope(...).entity_predicate()`, which carries onboarding's hardware
visibility, decision 17) BEFORE links, auto roots, bindings and broken links are computed; a part
id the viewer may not read is dropped silently, so it adds no auto root, no binding and no `links`
row, and nothing in the answer depends on it. `linked_part_id` is then set only for a part that
passed. A hidden part reads `design only` on a twin, never its name. A linked part that is visible
but was not sent still sets `linked_part_id` (the desktop decides "not on the bench").

### Roots, the walk, the tree, groups

- **Roots.** Each `root` id is (a) a connector-origin mechanical node (`kind == "part"`,
  `domain == mechanical`, `source_id` set) the viewer may see → kind `cad`; or (b) a
  `physical_robot` the viewer may see → its auto root(s), or its scene model (below). Anything else is dropped silently
  (no name, no count).
- **The auto root** ("automatically the CAD nodes that parts on the bench are linked to"): the live
  links (bench-sessions.md §13, "Which links count") of the `part` ids sent and of a robot root's
  parts, grouped by the top of each linked node's `part_of` chain; per group the lowest common
  `part_of` ancestor of its linked nodes; kind `auto`, `robot_id` the parts' robot when they share
  one. A node already reached by a `cad` root adds no auto root. At most 8 roots in all; extra
  roots are dropped, oldest request order kept (`cad` roots first).
- **The walk** is the twin's own scoped read: children by `part_of` (and `contains`, as
  `bench_subassembly` walks), live nodes only, in the viewer's scope, same `source_id` as the root,
  at most 512 nodes and 16 steps; a cycle stops the branch. It never calls `cad_refresh.eligible`
  or `cad_import.selection` (both require a connected source; a revoked source's twin still draws).
  Each leaf (`attrs.is_assembly is False`) is placed by composing
  `rigid_matrix(attrs.parent_transform)` along the chain (`cad_import.compose`, millimetres; a
  `ValueError` from `rigid_matrix` gives the leaf `reason = "no_size"` and the identity matrix),
  then the translation (indices 3, 7, 11) is divided by 1,000 once, at the end. Its box is
  `attrs.geometry.bbox_min`/`bbox_max` (part-local millimetres) divided by 1,000, validated finite
  with min below max, else `reason = "no_size"`. Past 128 leaves, `cut` counts the rest.
- **The tree.** `mates_with` fact edges between two leaves of the twin (`cad_import._fact_edges`;
  at most 256), `src` the parent and `dst` the child, one parent per child (a later mate that would
  give a child a second parent or make a cycle is skipped, as `model_job._mate_tree`). A moving
  mate (`cad_import.MOVING_MATES`) with a frame (`cad_import.placed_frame` with the src leaf's
  MILLIMETRE matrix; its axis and its origin in metres are the joint's) is a `TwinJoint`
  (`from_mate_order` True); any other kept mate fixes the child to its parent. A leaf with no kept
  mate has `parent_body` None.
- **Groups**: for each leaf, the nearest assembly above it within the walk that has a parent of its
  own: the same rule as `bench_subassembly._bsa_group`, so a twin's focus chip and an Actuators tab
  name the same group.
- **The scene-model root**: a robot root whose parts have no live link draws its scene model: the
  newest (`id` order) `bench_scene_model` of that robot the viewer may see (through
  `SceneService.entity(id, KIND)`, scoped by its robot) whose `SceneService.output(...)["source_current"]`
  is true; kind `scene_model`, `scene_model_id` set, no bodies in `TwinOut` (the desktop draws it
  from the scoped scene list with its stored bindings, through `MappingReview`). None → no root.

### Bindings: a linked part moves its body's joint

`livebench/twin/twin_bindings.py:derive_binding` (pure) maps a bench part to its CAD node's joint.
Nothing is stored. The rules, in order:

1. More than one live CAD link → `not_moved`, `two_cad_links`.
2. The joint: a generated `joint` entity (`simulation/model_job.py:_joint_attrs`) naming the part
   as `actuator_part_id` or the node as `child_part_id` wins (`from_mate_order` False); else the
   one moving joint of the tree whose `child_body` is the node (`model_job`'s one-parent rule);
   none → `not_moved`, `no_joint_frame`; two → `not_moved`, `two_joints`.
3. Two parts that derive onto one joint → `not_moved`, `shared_joint`, for both.
4. The channel: the names of the part's telemetry channels whose last dotted segment is
   `position`: none → `not_moved`, `no_position_channel`; two or more → `not_moved`,
   `two_position_channels`; one → that name.
5. The zero: the part's `twin_zero` calibration key (hardware-config.md "Joint zero"): unset →
   `0.0`, `not_confirmed`; finite and at most 360 degrees (revolute) or 10,000 mm (prismatic),
   either way → that value, `set`; otherwise `0.0`, `out_of_range`, reason `zero_out_of_range`
   (status stays `bound`). As committed there: `twin_direction` -1 turns the joint the other way
   for a part mounted reversed: the twin multiplies the part's position by it, then adds
   `twin_zero`, before placing the joint; an unset `twin_direction` reads 1, and any value other
   than 1 or -1 is ignored. Both are validated where they are read (the twin's binding) and in the
   form before they are written.
6. Limits: the part's own (config, then definition, the order `findings/envelopes.py:part_envelopes`
   uses); the desktop converts them to the twin unit with the point's unit; none → drawn unclamped,
   labelled `no limits`.

The unit is never decided on the server: the desktop takes it from each telemetry point (`deg` and
`rad` place a revolute joint, `m`, `mm` and `cm` a prismatic one). A position in `%` or `tick`, or
with no unit, places nothing (the part's calibration mode reaches the twin only through that unit,
`hardware/config.py:unit_for_mode`). **Display only**: a derived binding never reaches
`bound_scenes`, the scene's stored bindings or the envelopes' `scene` limit source; the twin
changes no limit, no envelope and no finding. `MappingReview` stays for a scene-model twin only; a
CAD twin body that binds nothing is drawn unmoved with its reason.

### Meshes

**A body's mesh** is the row of `cad_twin_meshes` for its source, document and element at its
node's current `(export_revision, export_fingerprint)`, with the body's occurrence key
(`external_ref` after `{document}:{element}:`) among its `keys`. No such row → `mesh` None and
`reason`: the source's connection not connected → `connection_revoked`; this server cannot
tessellate (`connectors/step_parser.step_reader_available()` is False) → `no_geometry_here`; else
`no_stored_geometry`. A row that is `ready` but whose `keys` lack the body's key because its
element has more than 128 leaves → `over_twin_cap`. A queued row → `preparing`.

**The stored export, found with no call.** The CAD connector emits two provenance attrs on every
node of an element, beside `document_id`, `element_id` and `observed_microversion`:
`export_revision` (what the export is cached under) and `export_fingerprint`. They are connector
output (a re-sync writes them; nothing enters `SOLUS_OWNED_ATTR_KEYS`; no forced re-sync: rows gain
them at their next real sync). Each is validated where it is read: a `str` of 1 to 64 characters
matching `TWIN_ID_PATTERN` (revision) or of 1 to 128 printable ASCII characters (fingerprint);
anything else reads as absent. The connector-owned hook `stored_export(cache, account_ref, attrs)`
recomputes the export's integration-cache key and calls `cache.get` once: the STEP text of that
element at that revision, or None. It builds no HTTP client and reads no credential. Shared code
calls it as `getattr(registry.create(source.type.value), "stored_export", None)`; a connector
without it has no stored export.

**Asking for meshes** (`POST /bench/twin/meshes`, `request_meshes`): for each visible leaf among
the ids, one row per document, element and revision (`INSERT ... ON CONFLICT DO NOTHING`), status
`queued`, `keys` the element's first 128 leaves at that revision in key order; refused at once,
with its reason, when the connection is not connected (`connection_revoked`), when
`step_reader_available()` is False (`no_geometry_here`), or when the node lacks the two attrs
(`no_stored_geometry`). A row refused for a revision stays refused until the revision changes (one
attempt). **The per-team cap** (CLAUDE.md §7, a queue-level limit): when the team already holds 64
queued rows younger than 600 s, nothing is inserted and the route answers 429
`twin_mesh_team_busy`. A queued row older than 600 s is dispatched again by the next request that
names it (its process died). Queued rows are dispatched after the commit.

**The dispatch**, the rule `routers/sources.py:_dispatch_sync` follows: with an ARQ pool (the
worker's own, or the API's when `not settings.sync_inline and settings.redis_url`), one ARQ job
`twin_mesh_prepare(row_id)` per row; otherwise the API process's in-process runner. On a deployed
API with a worker, tessellation runs in the worker, never in the API container; in a checkout with
`SOLUS_SYNC_INLINE=true` and no worker it runs in the API process. **The in-process runner** (one
per process, `twin_meshes.process_runner()`, closed at shutdown): a bounded queue of 512 element
jobs (full → 429 `twin_mesh_queue_full`), one tessellation at a time (each child may take 2 GiB).

**One job** (the same body for the runner and for `twin_mesh_prepare`), in its own session: read
the row, the source and the hook; no export → `refused`, `no_stored_geometry`; an export over
8 MiB → `too_large` (the child is not started); else `tessellate_isolated(content, keys)`;
`CadGeometryError` or `TimeoutError` → `too_detailed`; any other exception → `unreadable`, with one
log line naming the row id and the exception class; success → one artifact (source tool
`bench.twin_mesh`, `retained`, no `.solus` entry), `status = "ready"`, `triangles` per key and in
total. A job never raises, never builds a connector client, never enqueues a sync and never calls
`cad_refresh`. The job-end event is `bench.twin_mesh_prepared`.

**The child.** A STEP export is parsed only by `connectors/step_tessellation.py:tessellate_isolated`:
argv only, `sys.executable`, 25 s wall, 2 GiB of address space, 20 s of CPU, input at most 8 MiB,
output at most 6 MiB and 50,000 triangles; never executed, never in the request path. Its
environment is minimal (`_child_env()`): `PATH="/usr/bin:/bin"`, `LANG=LC_ALL="C.UTF-8"`, and,
only when the parent has them, `PYTHONPATH`, `VIRTUAL_ENV`, `LD_LIBRARY_PATH`; nothing else (no
database URL, no key, no token reaches the child). The scene refresh, which calls the same
function, gets the same environment. The child keeps the host's network (it imports only OCCT and
opens no socket); network isolation is a deployment control.

**Sync-time capture** (`livebench/twin/twin_capture.py`). A sync observes the elements it exports
(`worker._run_with_scene` sets one observer, found with `hasattr(connector,
"scene_export_observer")`, that feeds the scene capture and the twin capture). The twin capture
records only `(document, element)` when a `cad_twin_meshes` row already exists for that source,
document and element (any revision); it holds no STEP text. After the sync's commit it makes the
rows of those elements at their new revision as the system (no user: the per-team cap and the data
event do not apply) and dispatches them, so each job reads the export from the cache the sync just
filled: no call beyond the sync's own. A sync skipped as unchanged observes nothing. An applied review
(docs/api/workspace.md) is completed the same way with no fetch: every drawn element with a live
leaf under the unit's prefix is queued at its current revision, and its job reads the export the
review's fetch stored (a miss: `refused`, `no_stored_geometry`).

**Where there is no geometry, boxes.** A server with no integration cache has no stored export
(`no_stored_geometry`), and one that cannot tessellate answers `no_geometry_here`; both draw
outline boxes, and nothing is fetched to fill them.

**Meshes outlive a revoked connection** (the ADR-038 amendment, as committed):

> 1. **The exception.** Meshes the Live Bench twin tessellates from a stored STEP export are Solus
>    artifacts of the project (source tool `bench.twin_mesh`), not CAD store objects. Unlike every
>    other derived copy in §1, they are NOT deleted when the account connection is revoked: derived
>    geometry outlives the connection. STEP exports, part metadata and mass properties are still
>    deleted as §1 and amendment 4 say.
> 2. **What they are.** One mesh set per CAD element at one export revision, made once in a bounded
>    child process from an export Solus already stored, never by a new export or a forced sync. No
>    new mesh is made for a source whose connection is revoked.
> 3. **Where they are kept.** In the project's artifact store, under server-generated keys. They
>    are not SSE-encrypted per object as §1's derivatives are: they rely on the bucket's default
>    encryption. They are project-scoped: readable only by a project member who may read the CAD
>    node, through the twin's own route; no generic artifact route serves them; a recorded run
>    keeps pointing at the meshes it ran against.
> 4. **When they go.** With their source when the source is disconnected or deleted from the
>    project, and with the project: rows in the deleting transaction, bytes right after its commit.
>    Never on revocation, never on a re-sync.

A revoked connection keeps the `Source` row (`DISCONNECTED`), so the CAD rows, their links and
their meshes stay: the twin draws the kept meshes and answers `connection_revoked` for bodies that
have none. They stay readable only with a readable CAD node (the mesh read above). They go with
their source and their project, bytes included ([twin-meshes.md](../schemas/twin-meshes.md), "When
meshes go"): `services/account_deletion.py:delete_projects_cascade` (a project, a team, an account
deletion that deletes a team) and `routers/sources.py:disconnect_source` (either `retain_entities`
value) each call `queue_twin_mesh_purge` before their deletes. The residual, stated: a process
that dies between the commit and the store deletes leaves bytes that no row names and no route can
serve.

### Bounds, and why

| Bound                       | Value                 | Why                                                                                                                                                                               |
| --------------------------- | --------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `TWIN_MAX_ROOTS`            | 8                     | roots one twin read takes (`cad` items and robots); the bench holds few                                                                                                           |
| `TWIN_MAX_PARTS`            | 64                    | bench parts sent for links and bindings (a robot's parts on the bench, 4 sessions x 16)                                                                                           |
| `TWIN_MAX_BODIES`           | 128                   | leaves drawn (= `cad_import.selection`'s leaf cap)                                                                                                                                |
| `TWIN_MAX_TRIANGLES`        | 50,000                | triangles drawn in total (= `step_tessellation.MAX_TRIANGLES`); past it, boxes                                                                                                    |
| `TWIN_WALK_MAX_NODES`       | 512                   | nodes one walk visits (= `cad_import.selection`)                                                                                                                                  |
| `TWIN_WALK_MAX_DEPTH`       | 16                    | `part_of` steps from a root                                                                                                                                                       |
| `TWIN_MAX_MATES`            | 256                   | `mates_with` rows read for one twin (2 per body)                                                                                                                                  |
| `TWIN_MAX_GROUPS`           | 64                    | groups in one answer                                                                                                                                                              |
| `TWIN_NAME_MAX_CHARS`       | 160                   | = `bench_subassembly._BSA_NAME_CHARS`; names pass `agent.cards.single_line`                                                                                                       |
| `TWIN_KEY_MAX_CHARS`        | 2048                  | an occurrence key (= `cad_refresh.target_of`'s 2,178 minus the ids)                                                                                                               |
| `TWIN_ID_PATTERN`           | `^[A-Za-z0-9]{1,64}$` | a document or element id (= `cad_refresh._ID`)                                                                                                                                    |
| `MESH_REQUEST_MAX`          | 128                   | node ids one `POST /bench/twin/meshes` takes                                                                                                                                      |
| `MESH_QUEUE_MAX`            | 512                   | element jobs waiting in one API process's runner; past it 429                                                                                                                     |
| `MESH_QUEUED_PER_TEAM`      | 64                    | queued (not stale) mesh rows one team may hold; past it 429 (CLAUDE.md §7)                                                                                                        |
| `MESH_QUEUED_STALE_SECONDS` | 600                   | a queued row older than this is dispatched again (its process died)                                                                                                               |
| `MESH_JOBS_AT_ONCE`         | 1                     | tessellations running in one API process (each child may take 2 GiB)                                                                                                              |
| `MESH_JOB_ATTEMPTS`         | 1                     | a refused element is refused until its revision changes                                                                                                                           |
| `MESH_ELEMENT_MAX_KEYS`     | 128                   | leaves one mesh row holds (= `tessellate_step`'s key cap)                                                                                                                         |
| `PIN_MAX_BYTES`             | 576 KiB               | one stored pin: the measured worst case in ASCII (128 bodies with 2,048-character keys and 160-character names: 529,976 bytes) fits; a pin past it is refused 413 `pin_too_large` |
| `PIN_PUTS_PER_RUN`          | 16                    | replacements of one run's pin                                                                                                                                                     |
| `CAD_NODES_MAX`             | 64                    | rows of the add menu's CAD read                                                                                                                                                   |
| `CAD_NODES_QUERY_MAX`       | 120                   | characters of its `q`                                                                                                                                                             |
| `LIVE_FRESH_SECONDS`        | 10                    | = the desktop's joint value age; a body's data younger than this is live                                                                                                          |

The joint-zero bounds (360 degrees, 10,000 mm) are the calibration key's
(hardware-config.md "Joint zero"), defined beside the binding (`twin_bindings.py`).

### Data events

Server-side only (`services/events.emit_event`), ids, fixed words and counts only, never a name, a
path, a token or a value: `bench.twin_meshes_requested` `{queued, ready, refused}` on
`POST /bench/twin/meshes`; `bench.twin_mesh_prepared` `{mesh_id, status, reason or null, triangles
or null}` at a job's end, as the requesting user when known, else a log line only;
`rate_limit.exceeded` `{budget}` with `budget` `twin_mesh_queue_full` or `twin_mesh_team_busy` for
each 429. The twin read is a GET and emits nothing. The pin's events are in bench-runs.md.

### Who sees what

Every read goes through the bound read scope (`graph/read_scope.py:resolve_scope`,
`current_scope`) and, for runs, `livebench/runs/run_visibility.py:load_visible` (decision 17). A
hidden part reads `design only` on a twin, never its name; a hidden robot gives no root; a CAD node
the viewer may not read gives no body and no mesh. Findings about hidden parts staying visible
through the findings reads is the accepted residual; the twin does not widen it. Connector data
(names, descriptions, mate attrs, exports) is untrusted input: bounded and validated where it is
read, answered as data, shown by the desktop as text only.
