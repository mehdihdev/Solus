# Workspace navigation API

**Last updated:** 2026-09-07. Approved amendments for SOLUSDEV-251/254 extend
SOLUSDEV-242. Target design; completion reports record implementation status.

Authority: `docs/architecture/workspace-navigation.md`, API.md §2.4, ADR-025/027.
Additive tier-1 route plan, approved direction from the combined Workspace request.
All routes use `/api/v1/projects/{project_id}`, the standard envelope and ProjectCtx.
Non-members receive 404; writes require MEMBER (viewer receives 403).

## Phase 1 — project-shared node positions

`GET /workspace-layout` returns `{version: 0, positions: {}}` until the first save.
Thereafter it returns `{version: integer, positions: {<entity UUID>: {x, y}}}`.
Coordinates use the navigator's world space with its center at (0,0).
Only live entities in this project are returned.

`PUT /workspace-layout` receives `{version, positions}` with the same shape. Unknown
fields are rejected, version is a nonnegative integer, and each x/y is finite and
between -100000 and 100000. At most 5000 positions may be submitted. Every entity ID
must name a live entity in this project (404 otherwise). The map replaces the saved
map after optimistic version comparison; stale version returns 409 `conflict` without
overwriting anyone's coordinates. The response includes the incremented version.
The project row is locked during a save, including first creation, so concurrent first
writes cannot both succeed. Storage is a project-owned `workspace_layouts` row with
project FK cascade, JSONB positions and integer version. This is separate from the
per-user widget layout and from connector entity properties.

Successful writes emit `workspace.layout_updated` with position count and version,
not entity content. This route never calls a provider or triggers synchronization.

## Existing graph reads

The navigator consumes paginated `GET /entities` and `GET /relations`, and selection
uses the existing `GET /graph?root=...&depth=1`. Navigation uses a retained complete
snapshot, rendering at most 24 cards per level; it does not increase graph traversal
depth or read from providers. Project detail validates the snapshot on a screen return,
with a five-minute TTL and explicit invalidation after graph mutations.
The `GET /entities`, `GET /relations` and `GET /graph` the navigator reads never hold a
recording's finding (SOLUSDEV-330 P6, [findings.md §2a](findings.md)).

### Approved canvas/layout amendment (SOLUSDEV-254)

Initial generated positions are persisted once. A subsequent import adds only missing real
entity UUIDs; it does not rewrite earlier defaults. A pending save retains later moved-node
changes; stale-version recovery combines the user's changed positions with the latest server
layout only after explicit conflict resolution. Arrange/reset remains a user action. Ordinary
scroll/pinch/camera state does not call this route until an actual layout move needs saving.

If movable account group headers are implemented, extend the same GET/PUT payload with
`groups: {<group key>: {x,y}}` (default `{}`, maximum 256), separate from `positions` and under
the same version. Group keys are server-derived from provider plus proven provider account
identity, or distinct connection/source fallback where identity is unavailable. Validate every
key against project-visible source metadata; reject unknown/cross-project groups with 404. They
are never entity UUIDs and cannot be sent as Focus/entity IDs. Coordinates retain the existing
finite/range checks. Do not invent graph entities to persist header placement. This extension
must be reflected in the schema/model migration and generated clients before use.

### Integration display metadata (SOLUSDEV-254)

Existing connection/source responses add optional `account_name: string|null` alongside the
unchanged account_login/provider external identity. Persist a supplied AccountInfo.name from
the existing authorized provider response and mirror it to project sources; no extra provider
request/OAuth scope is implied. Missing names use an honest renderer fallback. Group by proven
identity, never the name. Owner-only connection catalogs continue to populate Add, while
project-scoped source metadata provides attached teammate groups without exposing their private
account-wide listings. Exact source attachment identity/matching remains unchanged.

## Phase 4 — Physical Robot instances

These implement the previously planned entity mutation paths in API.md §2.4 for
one supported manual subtype. Generic manual CRUD remains deferred. Existing
entity serialization and response envelopes apply; no new graph schema is needed.

- `POST /entities`: `{type: "physical_robot", name: string}` → 201 with the
  created root entity. Names are required, trimmed, nonblank and at most 512
  characters; unknown fields are rejected. Project/model names are not defaults.
  Each call creates the root only (domain `project`), with no edge (SOLUSDEV-326:
  `robot_category` nodes are retired). A robot owns a part through one live manual
  (source-less) `contains` edge from the root to the part; a manual part also records
  `robot_id` in its properties. The graph hint counts one created entity.
  Root references may initially be null. Configurations are created and versioned
  through the hardware routes; clients cannot write convenience references directly.
- `PATCH /entities/{entity_id}`: `{name: string}` → updated root entity. Requires
  `If-Match: <integer version>`; names follow the creation validation.
- `DELETE /entities/{entity_id}`: requires the same `If-Match`; after concrete UI
  confirmation, returns `{deleted_entity_id, retained_part_ids: UUID[]}`. It
  soft-deletes the root and its manual `contains` edges only.
  Actual parts, their identity/properties, independent CONFIG entry IDs/values/provenance
  and unrelated relationships survive. Disable stale connection bindings; do not transfer
  endpoints automatically or recreate retained-part configs with defaults.
- `GET /entities?orphaned_from_robot=true`: existing paginated entity payload,
  limited to live parts formerly owned through a deleted manual robot's
  containment edge and not owned by another live robot. This retained evidence
  makes the prompt persistent across reloads. Service containment does not hide
  an orphan from this read. Part properties are never rewritten to flag orphans.

Mutation requires centralized ProjectCtx and MEMBER role. A foreign, deleted or
unknown entity returns 404. Connector/fingerprint entities, `.solus` nodes and
other manual kinds return 409 for these mutations. Allow only roots whose kind
is `physical_robot`, origin is exactly `manual`, and source_id is null. Lock the
live project, reread the entity, and compare its version before writes. Missing
or malformed If-Match returns 422; a stale version returns 409 `conflict` with
the current version/name. Successful mutations increment the root version.

`PhysicalRobotService.create` is the transaction-scoped robot root creation hook used by
manual and reviewed hardware creation. Every accepted operation creates an independent
instance with the required supplied name; the outer hardware service handles idempotency.
It does not call providers or commit. New generic hardware creation, part configuration,
assignment and unified retained/unassigned reads use [hardware.md](hardware.md) §§1–3. Existing
robot routes remain compatibility adapters; they cannot restore implicit/default naming or
robot-owned copies of part config.

Project detail adds `graph_updated_at: ISO timestamp | null`, the greatest graph
entity/edge modification time including soft-deleted rows. Snapshot validation
includes this stamp so a rename invalidates cached names even with equal counts.
After commit, manual mutations publish existing `graph.changed` hints with
`source_id: null`, `sync_id: null` and advisory counts. Metadata-only creation,
rename and removal events are recorded; names and part contents are omitted.

## Sync per node (SOLUSDEV-330 P8)

**Status:** BUILT (tier-1, ADR-032), delivery P8b: the section read, the marks read, the policy
write and the node sync (P8-29), SOL's `workspace.sync_node` (P8-31), the review routes and Apply
(P8-30, P8-30b). **Authority:** ADR-044 item 6, as amended 2026-11-22 (SOLUSDEV-330 P8,
decision 39):

> **The twin is drawn from the synced copy;** Live Bench makes no connector call. Sync is a
> per-node control in the Workspace; a node syncs as its unit (one CAD document, or the whole
> source where the connector has no smaller unit). A change notice marks the unit. A source whose
> connector counts calls then waits unless that unit's policy says sync; a source with no call
> cost syncs that unit on its own unless its policy says wait or do nothing (refines ADR-038 §2).
> Call cost is counted inside the connector, per account connection. Only the owner of the account
> connection may spend it: every sync a person starts on a metered source (Sync now, a node sync,
> adding or removing a document, a scene CAD bind or import, SOL's import, a sync card), a review,
> and an automatic policy. A metered source with no account connection (a legacy per-source grant)
> is spent by no one until it is reconnected from an account. The one exception is the reconcile
> that follows an approved CAD write, which syncs through the same connection the write used.

Also: CLAUDE.md §7 (rate limits, budgets, untrusted input). The tables:
[sync-units.md](../schemas/sync-units.md). The change path:
[change-signal-spine.md](../architecture/change-signal-spine.md) "The one path". What the person
sees: [workspace.md](../wireflows/workspace.md) "Sync section — SOLUSDEV-330 P8". SOL's card:
[bench-tools.md](bench-tools.md) §13 `workspace.sync_node`. Code: `services/node_sync/` (no vendor
word in its code, comments or imports; it reaches a connector only through duck-typed hooks read
with `getattr`).

Every source-backed node has a Sync section: its status, a change notice and its badge,
`Sync this node`, `Review changes` as a staged sync, three policies, the cost, and Used by. The
state is kept in a Solus table (`source_sync_units`), never in entity attrs.

### The unit

A node syncs as its unit. The connector says what the unit is through optional, duck-typed hooks
(connector contract, Edit 9):

```text
  def sync_unit_of(self, attrs: Mapping[str, Any]) -> tuple[str, str] | None   # (unit key, label) or None: whole source
  def narrow_config(self, config: Mapping[str, Any], unit_key: str) -> dict[str, Any]   # a COPY; never source.config
  def unit_key_prefix(self, unit_key: str) -> str                                 # the external_ref prefix of the unit
  def merge_cursor(self, old: Mapping[str, Any], new: Mapping[str, Any], unit_key: str) -> dict[str, Any]
  def sync_call_budget(self) -> bool                                              # True: this connector counts calls
  def estimate_sync_calls(self, unit_key: str, element_kinds: Sequence[str]) -> int   # an upper bound, zero calls
  async def quota_state(self, settings: Settings, redis: object | None, source: Source) -> Any | None   # the meter's state for this source's account ledger (used, allowance, band), or None; zero calls
  def notices_are_free(self, source: Source) -> bool                              # True: change notices arrive by a healthy push subscription (no probe calls)
  def acknowledge_notice(self, source: Source) -> None                            # marks the source's pending change generation seen, in place on the ORM row (the caller commits)
  display_label: str                                                              # a class attribute: the provider's display word, data for the cost copy
```

For a CAD connector the unit is one document (`attrs.document_id`; label: the document node's name
when the viewer may see that node, else the document id); `narrow_config` refuses a document the
source does not track (a security boundary). A connector without these hooks (code hosts, local
folders, schematic files) syncs as the whole source (unit key `""`, written `-` in a route path) and
costs nothing. Element- or part-level sync inside a document is not offered: the document's revision
gates its elements.

A unit sync (409 `unit_not_tracked` from `enqueue_sync` for a unit the source does not track; at run
time the source stays connected) runs the ordinary sync path with the unit (`enqueue_sync` → the job
→ `run_sync`): the connector sees a narrowed COPY of the config and the unit's cursor entries; the
result is applied only under the unit's `external_ref` prefix (rows of other units are left
byte-equal, and a result row outside the prefix is refused as one error, never written); the cursor
is merged so every other unit's entries stay; the `Sync` row records `unit_key`; `source.config` is
never written. A unit the connector cannot narrow is refused before a job is recorded (and again in
`run_sync`, which records the sync failed with `unit_not_tracked` and makes no call); it never
becomes a whole-source sync. A sync skipped as unchanged sets `Sync.unchanged`, read as `checked`.
The old version stays readable for past sessions (bench-runs.md "The run's twin").

### Policies, the default, and who may spend

`SyncPolicy = Literal["tell_me", "automatic", "nothing"]`.

**The default.** A missing row, or a row whose `policy` is null, reads `automatic` for a source
whose connector's `sync_call_budget()` is False (no call cost) and `tell_me` for a metered one. An
explicit row wins, except: an `automatic` row on a metered source applies only while `updated_by`
is the owner of the source's account connection; otherwise it reads `tell_me` (a re-bound
connection never spends a new owner's calls on an old choice).

**The spend rule**, `services/node_sync/sync_units.py:may_spend(session, ctx, source) ->
SpendVerdict(allowed, owner_name, reason)`, checked in this order:

1. a VIEWER: refused (`role`);
2. a source with no call cost: any MEMBER;
3. a metered source that is not connected (`status` is `PENDING` or `DISCONNECTED`, or
   `secret_ref` is None; a source in `ERROR` (its last sync failed) keeps its credential and stays
   its owner's to spend; a revoked connection sets `connection_id` and `secret_ref` to None and
   `DISCONNECTED`, so this check comes before the connection check): nobody (`not_connected`,
   409 on the routes);
4. a metered source bound to an account connection (`source.connection_id`): only the
   connection's `user_id`, while the connection is CONNECTED (`not_connection_owner`);
5. a metered, connected source with no connection (a legacy per-source grant: `Source` records no
   owner, and `created_by` is not proof of whose token it is): nobody, ADMIN and OWNER included
   (`not_connection_owner`, message
   `This source uses an older connection. Reconnect it from your account to sync it.`).

**Where it is checked.** Every human-started spend goes through one function:
`routers/sources.py:enqueue_sync`, the one enqueue behind Sync now, adding or removing a CAD
document, the scene's CAD bind and import routes, SOL's scene import enqueue, a node sync and the
card's approval. For a metered source it calls `may_spend` before it records a job and refuses `403
not_connection_owner` (message `This source uses another person's account. Ask them to sync it.`, or
the older-connection message) or `409 not_connected`, with nothing recorded and the caller's
transaction rolled back (no selection change, no pending import survives); the 403 emits
`connector_budget.refused` `{source_id, reason}`. One keyword `after_write: bool = False` skips the
check; only the two reconciles after an approved CAD write pass it
(`routers/sol_confirmations.py:sync_enqueuer`, and the deferred reconcile of a SOL Build turn,
`create_turn_sync`): the write itself already ran on that connection. That reconcile is the one
exception (ADR-044 item 6: "the reconcile that follows an approved CAD write, which syncs through
the same connection the write used"). It is a sync of the WHOLE source, as it was before sync per
node, not of the written document's unit: so an approved write by a member who does not own the
connection spends the owner's calls for a whole-source reconcile. Narrowing it to the written
document's unit is put to the owner. Review and `PUT .../policy` to `automatic` check `may_spend`
themselves.

**Who may set a policy.** A MEMBER or above may set `tell_me` or `nothing` on any unit (neither
spends), and any policy on a free source; `automatic` on a metered source only a person
`may_spend` allows; a VIEWER sets nothing. A personal revision-view source
(`revision_base_source_id`) sets nothing (its base's policy applies).

### Change notices: the choke point

```text
  # services/node_sync/change_notices.py
  async def on_change_notice(session: AsyncSession, source: Source, unit_keys: Sequence[str] | None,
                             via: NoticeVia, *, token: str | None = None, verified: bool = True
                             ) -> NoticeOutcome      # NoticeOutcome(marked: tuple[str, ...], sync: tuple[str, ...])
```

`NoticeVia = Literal["webhook", "push", "companion", "sweep"]`. One function decides for every
automatic starter. It writes or refreshes each unit's mark (`unit_keys` None marks every unit the
source has a row for and still tracks, plus the whole-source unit; a unit key the source does not
track (named, or a row left by a removed document) is dropped; `token` has its control characters
removed and is cut to 128 characters), then decides per unit by its policy: `automatic` → in `sync`;
`tell_me` and `nothing` → not. `NoticeOutcome.queues` (a property: `bool(sync) and sync == marked`)
is the one rule every starter queues by: a sync is queued only when every unit the notice marked is
`automatic`, so a notice that marks an `automatic` unit together with a `tell_me` one queues nothing
and both keep their badge. When the connector has `acknowledge_notice`, the choke point calls it
only when nothing will be queued for the notice AND no tracked unit of the source holds an
`automatic` mark (`_cn_settle`). A mixed notice queues nothing at once, but its `automatic` unit is
synced by the next recovery; only the `tell_me` unit keeps its badge until a person syncs it. The
connector's own recovery and the sweep's `dirty` disposition then stop re-syncing behind the
policy. When `queues` is True the generation is left as it is and the worker acknowledges it after
the sync, so a failed enqueue is retried by the recovery. The CAD connector's hook acknowledges
nothing while an approved CAD write's hold is active or its reconcile is owed (A23 a, b): that
whole-source reconcile's own run acknowledges the generation. The choke point never enqueues
anything, never calls a connector over the network and commits nothing; each starter queues in its
own way (quiet period, single flight, its `SyncTrigger`). Event `source.change_noticed` `{source_id,
units, via, synced}` when the caller has a user; else one log line.

**The six starters** call it, and nothing else decides: the webhook accept (a payload whose document
is present but not tracked keeps today's early return and reaches no notice; a tracked document is
the one unit; `unit_keys=None` only when the payload names no document; a delivery whose generation
bump was committed but which stops at the scheduling limiter (none configured, or the source's daily
budget spent) still records its notice (a mark, no connector call) and only skips the queueing;
every webhook notice runs on the Source row locked, with one commit (the in-lease notice in the
hint's own transaction, the row locked since the route's first read; the others on the row locked
and read afresh after the hint's commit), so a
concurrent approved CAD write's hold and owed reconcile are seen by the acknowledge and never
overwritten by the copy read before (lock order: source row, then unit rows, as the Apply and the
revoke); the limiter path defers the recovery a day only while the change is still owed), the
code host's push (`via` `push`: only the sources whose outcome `queues` are queued), the companion's
change frame and connect scan (`via` `companion`, `verified=False`, and only the person's own local
sources), the sweep's hit, the sweep's `dirty` disposition and the connector's own hint recovery
(`via` `sweep`). The `dirty` disposition asks as the recovery does: the first `automatic` unit still
marked (only units the source still tracks) is noticed and its quiet job carries it as `unit_key`,
so no whole-source mark is added and the generation stays for that unit's sync; with none waiting,
the notice names no unit (A23 c, e). Nothing a notice carries chooses a policy, a unit outside the
source, or spends calls under `tell_me`. When the recovery re-asks a pending change whose own notice
already marked a unit (a `tell_me` notice held unacknowledged while an approved write's reconcile
was owed), it acknowledges the change and marks nothing more: each mark keeps its unit and its via.
With no `automatic` unit waiting, a change whose own notice already marked a unit is acknowledged
with no new notice (`acknowledge_recorded`). Only a pending change no notice recorded is swept whole
(every tracked unit and the whole-source unit, via `sweep`); every committed webhook delivery's
generation bump records a notice, the limiter paths included (an approved CAD write's bump records
none: its reconcile is owed, see below).

**The acknowledge after a sync.** `worker._run` acknowledges the source's generation after a
successful whole-source sync, as before. After a successful UNIT sync it acknowledges the captured
generation only when no `automatic` unit is still marked and no approved CAD write's reconcile is
owed: a sync of one unit never clears the reconcile an approved CAD write owes; only a whole-source
sync acknowledges that generation. So when a second document changes inside the first one's quiet
lease (marked, not queued, because the quiet job is per source and carries the first unit): a notice
leaves the generation unacknowledged while any tracked unit of the source holds an `automatic` mark,
whatever the notice's own policy (a `tell_me` or mixed notice too), so the next recovery's notice
names that unit and queues its sync (the first `automatic` unit still marked, else the whole
source), after which the generation is acknowledged; on a source whose webhooks are not healthy
(probed), where a sweep hit records no new generation for a recovery to act on, a sweep hit whose
notice leaves an `automatic` unit marked queues that unit's quiet sync itself (one unit a sweep,
through the same check, so the policy holds only while its author owns the account connection), and
a `tell_me` unit keeps its badge; a notice is acknowledged at once only when no `automatic` unit's
sync, queued or not yet, still needs the change. When no unit holds an `automatic` mark (`tell_me`),
the generation is acknowledged, and the second document keeps its mark and badge until a person
syncs it. A sync skipped as unchanged clears its unit's mark too, and no sync clears a mark made
after it started (`clear_mark(before=<the sync's start>)`). Stated: the acknowledge rule is per
notice, but a `tell_me` notice inside the lease no longer drops a waiting `automatic` unit's sync,
because that unit's mark keeps the generation unacknowledged.

**What is not a notice** (unchanged, and they clear the marks of what they synced): Sync now, a
node sync, adding or removing a document, linking a folder, the scene CAD bind and import routes,
and the reconcile after an approved write.

**The reconcile owed.** An approved CAD write records `reconcile_owed` (its generation) in the
connector's webhook state; until a sync acknowledges that generation, no notice acknowledges it,
and the recovery (and the sweep's `dirty` disposition) enqueues the whole-source reconcile directly
with no notice and no mark (ADR-044 item 6's exception), so a release whose enqueue failed, or a
write whose schedule found another delivery's lease, is still reconciled.

**The frame.** A mark is announced with a `graph.changed` frame of zero counts (the live-events
contract's `GraphChanged`, `source_id` set, `sync_id: null`, every count 0), queued through
`graph/live_publisher.queue_frame` on the project channel: it is published only after the
caller's commit and dropped on a rollback, so canvases re-read the marks with no new frame type
and no starter publishes by hand. A successful sync that cleared at least one mark, or took its
unit out from under the whole-source mark, queues the same frame, so a unit sync that changed
nothing still takes the badge off. **The marks rule** (one rule for the badge and the Sync section,
`sync_units.whole_mark_covers`): the whole-source mark covers an entity whose unit has no row of its
own, or whose own row's `synced_at` (the start of that unit's last successful sync) is earlier than
the mark's `changed_at`; a unit sync whose start is at or after the whole-source mark records that
start on the unit's row (making the row if needed), so it no longer covers that unit.

### The cost and the counter

The cost is counted in the connector's HTTP client, per account connection: for an account
connection that is its owner, for a legacy grant its source; never written or reset by a client. The
pool-wide band is shared by every account (ADR-038 amendment 1). The Sync section reads `used`,
`allowance` and `band` through the `quota_state` hook, with zero calls; on a server with no counter
store the hook answers None, the section says `counted: false`, and the estimate stays. The estimate
is an upper bound (`estimate_sync_calls`), shown as "up to N". The graph does not store an element's
kind, so the service passes an empty kind word for each element of the document, and the connector
counts an unknown kind as its dearest exportable kind; no connector's kind word appears in
`services/node_sync/` (a test sweeps for them). The sweep's probe still spends calls under `tell_me`
(one per document per sweep where no healthy push subscription exists); `notices_free` says when it
does not. A source with no call cost has no `cost`.

### The routes

All under `/api/v1/projects/{project_id}` (router `node_sync_router`,
`services/node_sync/node_sync_routes.py`). Every route: authenticated through `ProjectCtx` (no
token 401), `require_verified` at router level, team-scoped, 404 for another team's project and
for an unknown or hidden row alike. The reads answer every role of the project and make zero
connector calls; `PUT` and every `POST` need MEMBER (a viewer gets `403 forbidden`). Inputs are
Pydantic models with `extra="forbid"` and bounds. Malformed input answers one 4xx with one log
line naming ids and a fixed reason, never a byte of the input.

```text
  GET  /entities/{entity_id}/sync          -> 200 envelope(SyncSectionOut); zero connector calls
       404 not_found: hidden, another team, no source, a source with no sync (a survey ROS node);
       a personal revision-view source (`revision_base_source_id`) answers its base's marks and can_spend false.
  GET  /sources/sync-marks                 -> 200 envelope({units: [{source_id, unit_key, at, via, policy}] (<=256),
                                              entity_ids: [UUID] (<=4096), more: bool})
       only units whose policy is not "nothing"; entity_ids are the visible live entities in a marked unit
       (for the whole-source mark: those of the units it covers, by the marks rule).
  PUT  /sources/{source_id}/sync-units/{unit}/policy  body {policy: SyncPolicy}  -> 200 envelope({policy, policy_default: false})
       `unit` is a tracked document id or "-" (WHOLE_SOURCE_PATH). 403 not_connection_owner (automatic on metered);
       403 forbidden (a viewer). Event `source.sync_policy_set` {source_id, policy}.
  POST /entities/{entity_id}/sync          body {scope: "unit"|"source"} -> 202 envelope({job_id, unit_key, status: "queued"})
       403 not_connection_owner; 409 not_connected, sync_in_progress, quota_exhausted (the meter's band is exhausted).
       Event `node.sync_requested` {source_id, unit, scope}.
  POST /entities/{entity_id}/sync/review   -> 202 envelope({review_id, state: "queued"})
       403 not_connection_owner; 409 not_connected, review_in_flight (one a person), sync_in_progress,
       quota_exhausted; 429 review_queue_full (with `rate_limit.exceeded`).
       Event `node.sync_reviewed` {source_id, unit} (it spends calls).
  GET  /sync-reviews/{review_id}           -> 200 envelope(ReviewOut)       # the reviewer's own only; 404 for anyone else
  POST /sync-reviews/{review_id}/apply     -> 202 envelope({job_id})        # no connector call
       409 review_stale (the unit synced, or its cursor changed, since the review), review_expired,
       review_not_ready, sync_in_progress; 404 when the review's node is no longer visible.
       Event `node.sync_review_applied` {source_id, unit}.
       The Apply job ends `applied` (result dropped), `failed` with reason `review_stale` (the unit
       synced while it ran: nothing lands, result dropped), `expired` (its source was disconnected
       first, by a revoke: nothing lands, result dropped, job `not_connected`), or `ready` again with
       its result (a write failure, its 300 s bound `timeout`, or a shutdown: apply again until
       `expires_at`).
```

Every `403 not_connection_owner` and `409 quota_exhausted` emits `connector_budget.refused`
`{source_id, reason}`; the `429` emits `rate_limit.exceeded` `{budget: "review_queue_full"}`.
Events carry ids, fixed words and counts only, never a name, a path, a token or a value.
`POST .../sync` with scope `unit` queues a unit sync and with scope `source` a whole one, through
`enqueue_sync` with `SyncTrigger.MANUAL`.

### `SyncSectionOut`

```text
  class SyncSectionOut(FrozenModel):
      entity_id: UUID; source_id: UUID; source_name: str (<=160)
      provider_label: str | None (<=64)     # the connector's `display_label`, read with getattr; None for a connector without one
      unit: {key: str, scope: UnitScope, label: str (<=160)}
      synced_at: AwareDatetime | None; checked: bool       # checked: the unit's last succeeded `Sync` row has `unchanged` true
      commit: str | None (<=12)                            # git sources: the short commit
      source_changed: {at: AwareDatetime, via: NoticeVia, verified: bool, parts: int} | None
      sync_policy: SyncPolicy; policy_default: bool
      cost: {estimate: int, used: int | None, allowance: int | None, band: "ok"|"degraded"|"exhausted",
             notices_free: bool, counted: bool} | None     # None for a source with no call cost; used, allowance and
                                                           # band from the `quota_state` hook (counted false and
                                                           # used None when it answers None); notices_free from
                                                           # the `notices_are_free` hook
      can_spend: bool; owner_name: str | None (<=80)       # set only when a metered source is not yours to spend
      spend_refusal: "role"|"not_connected"|"not_owner"|"older_connection"|"revision" | None   # why can_spend is false; set exactly then
      used_by: {twin: bool, parts: [{id: UUID, name: str (<=160), link: CadLinkState}] (<=64), more: int}
      review_id: UUID | None                               # the caller's own open review of this unit: one before its expires_at, or a ready one past it while its newest Apply is queued or running (the rule its GET reads ready by)
```

`UnitScope = Literal["document", "source"]`. `source_changed` is the unit's own mark, else the
whole-source mark when it covers the unit (the marks rule; not a `nothing` whole-source row);
`source_changed.parts` counts the Used-by parts in the unit. The route answers `NodeSyncSectionOut`
(`services/node_sync/node_sync_service.py`), which is `SyncSectionOut` plus `spend_refusal`:
`may_spend`'s reason in the spend rule's order, or `revision` for a personal revision-view node, set
exactly when `can_spend` is false. The unit's `label` is its root node's name when the viewer may
see that node, else the unit key. **Used by** is the twin (`twin` true when a mesh row of the node's
document and element exists; for a node with no element, such as the document node, any mesh row of
the document) and every part linked to any node of this node's unit (for a CAD source: any node of
the document) that the viewer may see, with its link state (`live` or `broken`; a broken link is
listed, never dropped); a hidden part is never listed. No version is shown for a CAD source (the
connector records only an opaque revision id); a git source shows `commit`.

### Review changes: a staged sync

`services/node_sync/staged_review.py`. A review runs in the API process (at most 2 at once,
`REVIEWS_AT_ONCE`; one a person, `REVIEW_IN_FLIGHT_PER_USER`). It re-checks `may_spend`, builds the
scoped connector through the one builder (`worker.scoped_connector_for`: no second place builds a
metered client), resolves credentials and runs the narrowed `connector.sync(...)` once, so it
spends the calls once, and stores its `SyncResult` (at most 16 MiB, else `failed`
`review_too_large`) instead of applying it. It then computes `changes` against the live rows
under the unit's prefix, the Used-by rows first. It writes no graph row. A finished review (ready or
failed), a purged one and one replaced by its person's next review send the zero-count
`graph.changed` frame. Starting a review expires (result nulled) the same person's earlier `ready`
reviews in the project, except one whose newest Apply is queued or running, in the same
transaction, so a person keeps one stored result, plus at most one held by its Apply until that
Apply settles (at most `REVIEW_APPLY_SECONDS` + 60 s);
queued and running reviews are left to the runner's one-a-person limit. A queued or running review
expires 1,200 s after it was made; `reason` is `review_too_large`, `timeout`, the refusal's or the
connector's error code; `calls` is the meter's difference, null with no counter.

```text
  ReviewOut {review_id, state, entity_id, unit_key, expires_at | None, calls | None, reason | None,
             changes: {used_by: [{id, name, change: ReviewChange}] (<=64), created, updated, deleted,
                       relations_changed} | None,
             apply: {job_id, state: ApplyJobState, reason | None} | None}
  ReviewState  = Literal["queued", "running", "ready", "failed", "expired", "applied"]
  ApplyJobState = Literal["queued", "running", "succeeded", "failed"]
  ReviewChange = Literal["added", "renamed", "moved", "geometry", "removed", "unchanged"]
```

`apply` is null, or the review's newest Apply: a cancelled job reads `failed`; `reason` is null
unless `failed`, then the job's code (`review_stale`; `review_not_ready`, the review was no longer
`ready` at the commit: a second Apply of it, or its expiry; `not_connected`, its source was revoked
first; `sync_error`, `timeout`, `sync_cancelled`; or `interrupted`, a begin that never started). It
is read under the review's own scope (its project, team and author). The Apply's job names its
review (`result_ref` = `node_sync_review:<review id>`). The review stays `ready` until the commit
lands, even past its `expires_at` while its newest Apply is `queued` or `running` (for at most
`REVIEW_APPLY_SECONDS` + 60 s from the job's creation), so `apply.state` tells an Apply under way
from one that failed; every end of an Apply (landed, stale, failed, timeout, cancelled, interrupted)
sends the source's zero-count `graph.changed` frame.

**Apply** spends no call. `services/node_sync/staged_apply.py` commits the stored result through the
ordinary commit path (`runtime.commit_staged_sync`: the begin, then `_commit_success` with the unit,
so the prefix filter and the merged cursor are the ordinary path's; an Apply clears only the marks
made up to its review's creation (`marks_before`), so a change notice that came after the review
started stays, with its chip and badge, and after an Apply the unit's `synced_at` is the review's
creation time) as a job of kind sync (a `Sync` row, trigger MANUAL, `unit_key`). The commit is
conditional: under the source's sync lock, inside its own transaction, it re-reads the unit's base
(its last succeeded sync and the digest of its cursor entries) and lands nothing when that is no
longer the review's; the Sync and the Job then fail `review_stale`, the review reads `failed`
`review_stale` and its result is dropped, and the source keeps the status it had (connected, or
`ERROR`) with its last error unchanged. The commit locks the source's row `FOR NO KEY UPDATE` (a
revoke and a webhook delivery's notice, which lock the row, wait for it; a new review, which only
references the source, does not) and lands only while the
source is still connected (not `PENDING` or `DISCONNECTED`, the spend rule's set); the begin checks
the same before it writes anything. A revoke that landed first makes the Apply land nothing: the job
fails `not_connected`, the review ends as the purge ends it (`expired`, its result dropped), and the
source stays `DISCONNECTED`. Apply makes no call, so it never changes whether a source reads as in
error: on a source in `ERROR` the begin does not set `syncing`, and a landed, stale, failed or
cancelled Apply leaves its status and `last_error` exactly as they were; a landed Apply on a
connected source clears `last_error` as a sync does. Any other failure (a graph write, or the bound
`REVIEW_APPLY_SECONDS` 300 s as `timeout`) fails the Sync and the Job, never the source (it keeps
its status and last error), and leaves the review `ready` with its result, so the calls are spent
once. An API shutdown that cancels an Apply is recorded as `run_sync` records a cancelled sync
(`_record_cancelled_sync`): the Sync and the Job fail `sync_cancelled`, the review stays `ready`
with its result, and, when this Sync is the source's latest and the source was connected, the source
returns to connected with `last_error` set to `sync_cancelled`; a source in `ERROR` keeps its status
and last error. Apply runs on the API's review runner, which the shutdown closes and awaits. After a
succeeded Apply the twin and the scenes follow as after a sync of the unit, with no call:
`staged_finish.finish_staged_apply` reads the exports the review's fetch stored through the
connector's `stored_export` hook, queues the twin's meshes of the unit's drawn elements at their new
revision, and refreshes the scenes bound inside the unit. When any of a scene's exports is no longer
stored, nothing is written and the scene reads `stale` until the next sync. The finish runs in the
Apply's task when syncs run inline or there is no queue, else as one worker job
`finish_staged_apply` carrying ids only (a queue that fails is one warning line; the next sync
finishes it). A review whose unit synced, or whose cursor changed, since it was made is `409
review_stale` at the request too. Stated residuals: Apply does not take the worker's single-flight
lease and does not wait for a CAD write window (its commit is conditional instead); after an applied
review of a unit set to automatic, the connector's change-notice generation is not acknowledged, so
the next sweep spends one probe and finds nothing changed; a pending CAD import whose root is an
assembly is not completed after an Apply (the next sync does it); mesh and scene work after an Apply
is the system's: neither the per-team mesh cap nor a data event applies, as after a sync. A staged
copy is kept for 15 minutes after it is ready (`REVIEW_TTL_SECONDS` 900), then reads `expired`,
unless its newest Apply is still `queued` or `running`: then it reads `ready` until that Apply
settles. Starting a review answers `409 sync_in_progress` ("A sync is already running for this
source") also while the caller's own review of the same unit has an Apply queued or running, so no
second fetch spends the calls again; a new review of another unit drops the caller's other ready
copies but never one whose Apply is under way.

**The stored result's purge.** One statement nulls the `result` (and sets `expired`) of every row
past `expires_at` (unless its newest Apply is `queued` or `running` and younger than
`REVIEW_APPLY_SECONDS` + 60 s) or whose source is not connected in the spend rule's word (`PENDING`
or `DISCONNECTED`; a revoke sets `DISCONNECTED`; a source in `ERROR` keeps its review), taking only
rows no transaction holds (`FOR UPDATE SKIP LOCKED`), so a review whose Apply is committing is never
expired under it, nor one whose Apply is still queued or before its commit. It runs at every review
route call, at API start (never stopping the API booting), and hourly (minute 20, and at worker
start) by the ARQ cron `purge_node_sync_reviews`; so a revoked connection's staged CAD metadata
lasts at most until the next of those ([sync-units.md](../schemas/sync-units.md)). The hourly cron
and the API start then end every review a crash left `queued` or `running` past its `expires_at`
(the fetch's own 1,200 s bound) as `failed` `sync_cancelled` (its frame sent; rows a transaction
holds are passed over), and delete every review row in an end state (`applied`, `failed`, `expired`)
made more than 7 days ago (`_SR_KEEP_DAYS`), its `summary` with it. A fetch's own last write
(`ready` with its result, or `failed` with its reason) lands only on a review still `queued` or
`running`: a review already ended (by this purge, or `ready`, `applied`, `expired`, `failed`) keeps
its state and reason, nothing is stored, and no frame is sent. At shutdown the API awaits its review
runner: a fetch in flight ends `failed` (`sync_cancelled`, its frame sent; the write is shielded
from a second cancel and bounded to 5 s), an Apply in flight is recorded cancelled.

### Bounds

`UNIT_KEY_MAX_CHARS` 64 (a document id or `""`), `CHANGED_TOKEN_MAX_CHARS` 128,
`MARKS_MAX_UNITS` 256, `MARKS_MAX_ENTITIES` 4,096, `USED_BY_MAX` 64, `REVIEW_TTL_SECONDS` 900,
`REVIEW_MAX_BYTES` 16 MiB, `REVIEW_SUMMARY_MAX_BYTES` 64 KiB, `REVIEW_IN_FLIGHT_PER_USER` 1,
`REVIEWS_AT_ONCE` 2, `CARD_USED_BY_ROWS` 24 (`services/node_sync/sync_unit_types.py`).
