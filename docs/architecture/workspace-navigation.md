# Architecture — Workspace navigation, Integrations and inspector

**Last updated:** 2026-11-17 (SOLUSDEV-326 P4: robot card, robot as wired, robot panel, B5 badges). **Status:** integrated SOLUSDEV-250/260 navigation, retaining
explicitly identified 254/255/256 follow-up design, extending
W1–W4 (SOLUSDEV-240/242). Governing decisions: ADR-001/005/008/025/027/030/034.
[Wireflow](../wireflows/workspace.md), [workspace routes](../api/workspace.md),
[.solus routes](../api/solus.md), [hardware ownership](hardware-onboarding.md),
[Focus contract](../contracts/focus.md), [change signals](change-signal-spine.md).
No graph domain or Focus contract changes. Completion reports distinguish the approved target
from implemented behavior and measured results.

```mermaid
flowchart LR
  Graph[Authorized project graph and source metadata] --> Index[Real containment and presentation index]
  Accounts[Owner-only cached integration catalog] --> Add[Centered Add modal]
  Add --> Attach[Existing exact source attachment]
  Attach --> Graph
  Index --> Groups[Account boundaries and native document hierarchy]
  Groups --> Canvas[Bounded spatial canvas]
  Canvas --> Layout[Versioned UUID positions and separate group placement]
  Canvas --> Focus[Real entity Focus]
  Focus --> Inspector[Cached summary then relationships and evidence]
  Inspector --> Action[Explicit Ask SOL / note / import]
  Action --> Existing[Existing project conversation and .solus entry services]
```

## Shell screens, the rail and the Hardware entry points (SOLUSDEV-326)

The shell's main screens are `shellStore.MainScreen`: `home`, `workspace`, `hardware`, `bench`,
`sol`, `store`, `billing`, `settings`. Their labels and rail items are data in
`features/workspace/railItems.tsx`; `WorkspaceShell` owns the route and the screen table. The
rail is icon-only (tooltip and `aria-label` carry the name), in this order: Home, Workspace,
**Hardware** (`Icons.hardware`, the chip glyph), Live Bench, SOL, then the Store and the
installed extension tabs, with Billing and Settings at the bottom. The same screen is in the
View menu (`menuBar.constants.ts`) and the ⌘K palette's pages (`paletteItems.ts`; the word
"hardware" finds the Hardware page, no longer Live Bench), and `hardware` is a client-error
surface (`ERROR_SURFACES`, `SURFACE_LABELS`, and the API's `client.error` surface list).

The widgets view (SOLUSDEV-330 P2, `features/workspace/widgets/WorkspaceWidgetsView.tsx`) is a
detail route of the shell, `{name: 'widgets'}`, opened from the Workspace's Live Bench card; it is
not a `MainScreen`. It counts as the Workspace: `sol/sidebar/solSidebarStore.ts:sidebarKey` maps it
to `workspace` for the SOL sidebar (its state key and copy, and the `screen` of
`sol.sidebar_toggled`) and for the menu bar's `activeScreen` (`WorkspaceShell`), and
`components/errors/errorCopy.ts` files its client errors under the `workspace` surface.

`features/hardware/HardwareScreen.tsx` is the page. Every way in is plain shell navigation to
`hardware`, with no hand-off state:

| Entry point                                  | How                                                           |
| -------------------------------------------- | ------------------------------------------------------------- |
| Rail item, View › Hardware, ⌘K "Hardware"    | `go('hardware')`                                              |
| Workspace Add modal › Hardware row           | `WorkspaceScreen.onOpenHardware`: the modal closes, then `go` |
| Live Bench add menu › "Onboard new hardware" | the `onAddHardware` prop the shell gives `BenchScreen`        |
| Plug-in toast "Open Hardware"                | the shell toast's `screen: 'hardware'` (`viewToast`)          |

The Bench → Workspace Add request (`useAddHardwareRequest`, `openAddRequest`) is deleted: the Add
modal holds no hardware onboarding.

**Device rows are read once, by the shell.** `features/hardware/useDeviceStream.ts` is mounted by
`WorkspaceShell` for the open project. It subscribes to the project event stream through
`useWorkspaceEvents` for `hardware.devices_changed` frames and seeds once from
`GET /projects/{id}/hardware/detected` through the typed client; the rows live in
`features/hardware/deviceStore.ts` (Zustand) for the Hardware page. A frame is the full list and
supersedes a seed still in flight; the rows belong to one project and are dropped on a project
change and on sign-out. A failed seed leaves the rows empty (a hosted API lists no local devices).

**The camera host is the shell's** (SOLUSDEV-330, decision 32). `features/bench/media/ShellCameraHost.tsx`
is mounted once by `WorkspaceShell`, outside the keyed screen switch, in a silent error boundary.
It runs the captures the bench screen hands it through `features/bench/media/cameraHostStore.ts`
(the bench feeds it in a layout effect, `useBenchCameraFeed`) while the Live Bench page is shown;
off the page it keeps only the cameras whose own session records, each until a read of the
session list (`awayRecordingWatch`, every 5 s while one is kept) shows the recording stopped. The
store is scoped by the workspace session generation (a project change or another account stops
every camera) and cleared on sign-out. While a kept camera is on and the bench does not show it,
the rail's Live Bench item carries its existing badge dot, titled from
`BENCH_COPY.camera.onAway(n)`.

**Plug-in toast.** A device _arrives_ when a row becomes an offer: it has a `device_ref`, no
`bound_to`, is not `dismissed`, and its `state` has settled to `inspected`, `busy` or `unknown`
([hardware route plan, "Device memory and Not now"](../api/hardware.md)), and it was not an offer
in the previous rows. `inspecting` waits; a null `state` (not this reader's machine, or no
inspection owed) never counts; the rows present when the list first loads are the baseline, not
arrivals. On an arrival while the current screen is not Hardware, the shell shows its ordinary
toast, "Something was plugged in", whose action opens the Hardware page. An arrival is an edge,
so a later frame carrying the same row raises nothing. While the Hardware page is open there is
no toast: the page starts SOL's turn for the device itself (`features/hardware/usePlugInNotice.ts`:
`MessageCreate.notice`, once per arrival, 2 s after it, queued behind a live turn). That device
notice is one of two notice kinds: Live Bench sends the second, the bench notice
(`{kind: "bench", event, ref}`, SOLUSDEV-330 P2; `live-bench.md` Appendix D), from its own
screen and only while the sidebar is open.

**The page** (`HardwareScreen`) reads the open project from `workspaceStore` and takes no props
from the shell. It has no SOL panel of its own: SOL is the shell's sidebar (`SolSidebarHost`,
mounted beside every screen in `WorkspaceShell`). The page drives its card slot with
`useSolChat(projectId, 'hardware')`, and on the Hardware route the sidebar opens the same project
session with the same surface, so a card pressed in the slot and a message typed in the sidebar
are turns of one session, each sent as Build with confirmation. On that route the sidebar hides
the rows that carry a card (the slot shows them), draws no process strip and always docks.
The slot (`CardSlot`), "Done so far" and the parts list (`PartsList`) are the page's own; the list
reads through the typed client and takes device rows from `deviceStore`. Flow and copy:
[hardware wireflow](../wireflows/hardware-onboarding.md).

## Real graph identity and presentation

`contains` is parent→child, `part_of` child→parent; other edges remain cross-links. A
deterministic presentation forest resolves multiple parents/cycles without mutating the graph.
Additional links retain their real endpoints and counts. Actual selection always addresses a
real UUID with truthful graph ancestry, independently of the two-hop focus query cap.

Integrations use presentation account groups keyed by provider plus proven provider account
identity. If identity is unavailable, use distinct existing connection/source fallbacks until
proven. Never key groups by display name or invent EntityRef/graph UUIDs for headers. Project
source metadata supplies teammates' attached-source groups; the owner-only connection catalog
supplies Add choices. It must not expose another account's private document/repository listing.

Display provider logo and readable account name, then real imported document/repository roots
and their native hierarchy. Preserve `AccountInfo.name` separately from login/external ID when
already supplied by an authorized response, and mirror it into project source display metadata.
For Onshape, prefer the authorized session display name, then account email; if neither is
available use an honest provider account label, never the opaque provider id as the username. Do not broaden OAuth permissions to obtain display data.
Onshape preserves document→assembly→part; Git preserves repository→directory→file. Exact
account/document/repository/branch matching prevents duplicate imports. Unbound sources remain
separate until identity is proven.

`.solus` remains the real top-level configuration node with seven section entities (and subsection nodes, SOLUSDEV-320) and real
entry/artifact graph identities. Text remains authoritative in solus_entries. Robots remain
independent manual roots that contain their parts directly (SOLUSDEV-326: one manual
`contains` edge from the robot to each part; category nodes are retired, and a legacy row is
only tolerated). Parts may remain unassigned and independently configured. A manual part no
robot holds is listed on the Hardware page under "Not on a robot" (the robot sidebar's Unassigned
parts list and its paging are removed, SOLUSDEV-326 P3); a connector's part keeps its provider
document as its presentation parent. Group membership and canvas position never assign hardware.

Hardware its onboarder has not added to the graph (SOLUSDEV-326, `properties.in_graph === false`;
[hardware route plan §1a](../api/hardware.md)) reaches only the onboarder's snapshot; the API
leaves it out of everyone else's. `graphIndex.buildNavigationIndex` keeps the snapshot whole, so
the sidebar and the palette can still find it, but its `onCanvas` test (`inGraph`) gives such an
entity no card: it is never a root, never a child and never an end of a drawn link. This holds
for its onboarder too. `revealScope` returns nothing for it, so ⌘K or a reveal request never
selects a node that has no card (the Hardware page is where it opens). Adding it to the
graph (`PUT …/hardware/entities/{id}/graph`) publishes `graph.changed`, and the next snapshot
draws it for everyone.

## Hardware in the graph (SOLUSDEV-326 P4)

Desktop only: no route, contract or API model changed. Flow and copy:
[wireflow §Physical Robot](../wireflows/workspace.md).

**Robot facts** (`features/graph/robots/useRobotFacts.ts`) is what the canvas says about
hardware, from what is true now:

- _live_: `GET /projects/{id}/bench/telemetry-devices` (the device ids the API saw telemetry
  from in the last 15 s), polled every 5 s through `features/bench/useExternalBenchDevices`
  (imported read-only; the Live Bench owns it), and only while a robot that is in the graph is in
  the snapshot. An entity no connector owns is live when its `source_key` or one of its
  `properties.ref_aliases` is in the answer; a robot is live when it is, or when a part it
  contains is. Live never means a session id.
- _status_: `partsModel.robotRows` over the shell's one copy of the device rows (`deviceStore`,
  never a second subscription) and the machine nodes' memory, the way the Hardware page derives
  it. A robot is as present as its most present part. Its card line is
  `robot · N parts · <status>`.

**Badges and the meta line.** `GraphNavigator` takes `badgeFor(entity)` and `metaFor(entity)` and
resolves both to per-card primitives, so a poll re-renders no card whose answer is unchanged.
`navigation/cardBadge.ts` picks the one badge by priority: `source changed`, then `brain`, then
`live`. `RobotTopologyGraph` supplies `brain` (a `hardware_brain`) and `live`; the Live Bench
branch adds `sourceChanged` on that one `cardBadge({ … })` line. A `meta` line stands in for a
card's child chips.

**A level its owner draws.** `GraphNavigator.renderLevel(parent, nav)` may return a node to draw
in place of the level's cards; null keeps the cards. The breadcrumb, Escape, wheel-out, drag-pan
and the zoom pill's `−` / `+` still work on it; Fit does not. `RobotTopologyGraph` returns
`RobotWiredView` for a robot whose topology has roots. A wired node is a button, not a card: it
carries no `data-node-id` and no `graph-node*` class, because the navigator's wheel, fit and
focus code treat those as cards. Selection goes through the navigator's `select`, which resolves
the entity's first-parent path like any card; `enter` opens a brain's or bus's card level. A
level whose parent leaves the canvas (Remove from graph) returns to the overview.

**`wiredLayout`** (`robots/wiredLayout.ts`, pure) places the topology read:

- Columns (196 apart): 0 the robot; 1 a brain with no brain above it (the host brain of a
  reviewed host attach, a robot computer, or the endpoint itself when nothing sits above it);
  2 a brain reached through another brain, and a bus that feeds no brain and does not hang off a
  column-2 brain; 3 parts. A bus that feeds a brain, or hangs off a column-2 brain, is not drawn.
  The panel's "M brains" counts column 1 (`wiredColumns`).
- Lines: a node's drawn parents are, for each edge into it, the source when that is drawn in a
  lower column, else that source's own drawn ancestors in a lower column; none means the robot.
  Every drawn parent gets a line.
- Rows: a tidy tree over each node's first drawn parent, children sorted by name, 52 apart, a
  parent midway between its first and last child, 20 more after each group.
- Known ceiling: a second parent's line can pass behind a node in a skipped column, and a brain
  three hops deep is still drawn in column 2.

`designLinks` lists each CAD, code or schematic node on the canvas that a relation joins to the
robot or one of its topology nodes, once, with the first such relation in words (`relationWords`);
`contains`, `part_of` and the hardware wiring relations are the diagram itself and never a link.

The category filter is gone, and with it `matchingAncestors` and `flattenCategories`. A legacy
`robot_category` row is still tolerated: it draws as an ordinary card holding its parts.

## Edges with meaning (SOLUSDEV-320)

Every projected link is labelled by its dominant `relation_type` (never "N links"); the bundle
between two cards expands on click to one path per relation. Visual weight follows the
`RelationClass` from `@solus/shared-types` `relations.ts` through CSS variables on
`.graph-cross-edge`: structure thin and quiet, dependency loud, identity collapsed as today,
outcome dotted, candidates (`origin = inferred`, `confidence < 0.8`) dashed. Hovering shows a
sentence built from the type, the two names and the evidence refs (`edgeSentence.ts`, no model
call). Clicking a path opens `EdgePanel` in the sidebar: type, direction, confidence, origin,
every evidence item with its ref, created by and when, matrix cell, `attrs.checker_results` when
present, and Confirm / Decline on candidates (`POST /edges/{id}/confirm|decline`). Selection
state for an edge is local to the Workspace screen, like account anchors; synthetic projection ids
never open the panel. Cards carry a finding badge (highest open severity + count from
`GET /findings?status=open`, refetched on `graph.changed` and `finding.*`). A card's title row
also carries at most one B5 badge, right of the name: `source changed`, else `brain`, else `live`
(§Hardware in the graph). The viewport context
menu offers **Re-layout**, which clears the current level's saved positions through the versioned
`PUT /workspace-layout` and lets default placement run again. Wheel zoom, free drag, the 24-card
bound, `.solus` centred, account anchors and reduced motion are unchanged. Route plan:
`docs/api/relations.md`, `docs/api/findings.md`.

## Canvas interaction and persistence

Design template (2026-10-24): the top-left toolbar is the accent Add button, a breadcrumb pill
(`GraphBreadcrumb`: the navigator's trail, a back arrow when deeper) and a mono level stat drawn
from the navigator's own counts; Help stays top-right; a zoom pill (`−` / `NN%` reset / `+` /
`Fit`) sits bottom-right and is camera-only presentation zoom (`stepGraphZoom`, 50–200 %,
never a coordinate write). Escape is owned at the window by the navigator: dialogs and editors
win (they `preventDefault` or sit inside `EDITABLE`, which includes the toolbar corner the Add
modal renders from), then the screen may consume it to close the side panel, then the level goes
up. Save/conflict/error feedback stays in the discrete status row below the canvas.

The incoming 250 navigator uses hover + wheel inward to enter the hovered card's immediate
children and outward to go up one level. Double-click, keyboard, the breadcrumb pill (back arrow
and crumbs) and Help → Project overview are equivalent hierarchy controls; leaves select without entering an empty level.
Click selects; body drag excludes inputs/buttons and crosses a movement threshold. Coordinates
remain transformed correctly and keyboard movement/reduced motion remain supported. This is the
current integrated interaction; the earlier plain-wheel-pan redesign is not claimed implemented.

Preserve UUID-keyed saved coordinates across reload/import/refresh. Generate initial positions
once and persist them: subsequent imports place new nodes without rearranging existing defaults.
Spatial account/group boundaries expose useful populated assemblies and individual parts.
Current account anchors are client-only presentation nodes (`account:<key>`, integration domain
sentinel), grouped by proven connection identity with source fallback. They never enter shared
Focus or `PUT /workspace-layout`. Under the September 15 UI brief, their positions persist in
separate account/project-scoped local presentation preferences, with finite bounded coordinates.
Real entity UUID coordinates remain project-shared. Shared typed group placement remains later
work; local preferences never manufacture graph UUIDs or enter shared Focus.
The Simulation anchor (SOLUSDEV-330 P9, `simulationAnchor.ts`) is one more client-only anchor,
one per project: id `account:simulation:<projectId>` (`SIMULATION_ANCHOR_PREFIX` reuses the
account prefix, so the selection, move and group-position anchor gates hold for it unchanged),
type `simulation_anchor`, name `Simulation`, the same `integration` sentinel domain (never
`simulation`), `source_key: null`, no relation. `withSimulationAnchor` appends it to the merged
snapshot only when a project is open. `toSharedFocus` drops it, so it never enters a focus path,
and its id never reaches `PUT /workspace-layout` (`liveEntityIds` stays the real snapshot's).
Selecting it opens its own panel (`sidebar/SimulationSidebar.tsx`, routed by type): the person's
simulators, the scene files in their sim folders, the project's simulation models with `Run`, the
project's tests (from the `.solus` sections the Workspace already loads, never a route of its own)
and `Run on Live Bench` ([simulation.md](../api/simulation.md), "The Simulation node"). A one-shot
request (`requestSimulationNode`, used by the bench's add menu) selects it on the next Workspace
mount.
Explicit arrange/reset is the only automatic layout rewrite requested by a user.

Initial placement (2026-10-24) fills rows of three below the current parent — centre, right,
left, then the next row — with collision avoidance against saved points; a cell past the
coordinate boundary mirrors to the other side. Existing saved points are never recomputed. The
level frame hugs the cards (`levelBounds` pads their bounding box; it no longer centres the
parent's point, which left an empty half above the first row). The level also draws containment
structure (`StructureLine`s: inside a level one stem from the frame's top edge into a bus above
the first row with a drop per card — there is no parent chip, the breadcrumb owns "up"; at the
root the `.solus` hub → other roots) as unselectable dashed paths behind the cards; cards are
`user-select: none` (editors inside keep text selection) so a press-and-drag never highlights
text; the cross-link legend
and endpoint list below the canvas were removed, and paging renders only past 24 cards. Dragging
the viewport background pans it (`useDragPan`, pointer capture; cards and controls excluded). Visible projected edges aggregate real relationships and counts, draw
curved paths with midpoint labels, and distinguish cross-domain links from quiet containment.
Pending suggestions use existing project-authorized proposal evidence and explicit decisions;
rendering them never generates or accepts links.

Small graph overviews may fit the visible card bounds using presentation zoom without changing
world coordinates; explicit `−`/`+` steps clamp 50–200 % around the viewport centre and never
persist coordinates. Drag deltas are converted back into world units before persistence. Framing
is recomputed for viewport or visible membership changes, never to rearrange a dragged node.
Cards are 300×184 (`layout.ts`); saved points are centres, so the size change migrates nothing.
Wired-view nodes are 170×40 (`WIRED_NODE`) and are never layout points.

Keep the documented 24-card visible bound and explicit additional-child navigation until measured
rendering evidence justifies a separately documented bound. Project snapshots may be complete;
render/layout work is bounded to visible content, with projected cross-links preserving actual
endpoints. No force solver runs across hidden entities. Camera state is presentation state,
not provider or ownership data.

Layout saves remain project-shared and versioned. Preserve the latest pending moved-node set
while a write is in flight. On conflict, load the newest layout and offer explicit resolution;
retry applies only the user's changed positions without erasing teammate coordinates. Unknown
fields, cross-project IDs/group keys, nonfinite or oversized coordinates are rejected.

## Cache, imports and live refresh

Reuse the current cached I1 listing. First expansion is cache-only; Load documents and Refresh
are explicit provider operations. Refresh accounts discovers new Home connections. Reopening a
cached catalog, selecting nodes, entering levels, dragging, zooming or refreshing graph data
performs no provider call. Confirming picked documents attaches/syncs each in order through the
same `ServiceProject.select` (it serialises on `busyId`); reselecting an attached document focuses
its existing root. Errors remain inline with Integrations recovery guidance.

The existing authenticated project event stream invalidates snapshots on committed graph hints.
Initial readiness validates project version to close the subscribe/snapshot race; reconnect
refreshes Solus data only. A committed graph-change hint always invalidates the display, even
when `MAX(updated_at)` and counts compare equal: timestamps are not commit-order revisions.
Hardware full-list frames are local-only. Their authoritative arrival supersedes any pending
GET seed; neither old stream nor old seed may repopulate another account/project scope. Permission failures stop retries. Every async operation is scoped by a
monotonically increasing account/project generation; old results cannot revive after A→B→A.
The existing local provenance migration for Onshape document wrappers preserves assembly/part
IDs and makes no provider call. Manual robot edits publish graph hints after commit.

## Sidebar and explicit SOL actions

`NodeSidebar` mounts only for a selection (entity, account anchor or edge) and shares one chrome
(`sidebar/PanelChrome.tsx`: domain dot, `panelLabel`, ✕, title, real facts; footer strip).
Robot (and a legacy category row) routes to the robot panel (`sidebar/RobotSidebar.tsx`); `.solus` root/section/entry routes to its sidebar
(now with the Add / Edit · Upload · Ask SOL footer); account anchors use local account details;
other real entities show `ConnectionsPanel` — the cached neighbourhood's edges touching the node
as cards (`edgeSentence`, status pill from open findings on either endpoint) — instead of the
reference widgets, which remain the widget-contract fixtures. `focusStore.clearFocus` deselects
without dropping the cache. Import/note expansion for every arbitrary node remains follow-up
work where no existing handler provides it.

The panel is 400px wide (one value in `sidebar/sidebar.css`); under a 900 px window it is a
full-height sheet over the Workspace canvas, closed with its ✕.

**The robot panel (SOLUSDEV-326 P4, Design B1).** Sections, in order, each drawn only when there
is something true to say:

| Section             | From                                                                            | Handler                                                                                                                                                                                                          |
| ------------------- | ------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Head                | Snapshot; `robotRows` status; topology read (brains)                            | Rename (`RobotRenameEditor`). Chips `Robot` and the derived status; `robot · N parts · M brains`                                                                                                                 |
| Parts · N           | `robotRows` over the robot's `contains` children                                | None (rows only)                                                                                                                                                                                                 |
| Config              | `GET …/hardware/entities/{id}/config` (the robot's own `.solus` entry, version) | Open shows `HardwareConfigPanel` inline                                                                                                                                                                          |
| Calibration         | `GET …/hardware/robots/{id}/config`: provenance `by` of each calibrated part    | Recalibrate: `useSolChat(projectId, 'hardware').send('Recalibrate this robot.', …, [robotId])` (the robot as a mention, never its name; do + force confirmation), then `openSidebar('workspace', 'button')`      |
| Live Bench          | The shell's `onOpenBench`                                                       | Show on Live Bench queues the robot (`requestBenchAdd([{ id, kind: 'robot' }])`), then navigates to Live Bench, which drains the queue. One prop (`onShowOnBench`)                                               |
| In this workspace   | `properties.onboarded_by` is recorded                                           | Remove from graph: `setInGraph(projectId, robotId, false)`; on success the panel and the robot's level close; the server's 403 or 409 message is shown as written (the desktop cannot tell who the onboarder is) |
| Pending suggestions | `GET …/hardware/suggestions`, this robot's only                                 | Accept / Reject                                                                                                                                                                                                  |
| Delete robot        | Editable robot, online                                                          | `TwoStepDelete` → `RobotSession.remove`                                                                                                                                                                          |

The four per-robot reads (`useRobotSidebar.useRobotReads`: suggestions, robot config, the robot's
own entry, topology) are cached per robot for the life of one snapshot, so selecting never
refetches; the last reads stay up while a newer snapshot's read is pending, so an open Config
editor keeps its draft across a graph refresh. A read that failed renders nothing.

The old Connection section is gone. The status chip is the Hardware page's derived status
(Connected, Not connected, Last seen …, Identifying, Unknown, streaming). A failed local
connection (`properties.connection`: `managed_by = local_runtime`, `status = failed`) shows an
alert with its error. Live means telemetry seen in the last 15 s, never a session id. A brain
bound by its USB port position shows "identity from the USB port — keep it in this port".
Calibration shows who (a provenance role), never when: no calibration timestamp exists.

Render selected local/cached summary promptly. Load relationships, evidence and connection details
progressively with honest loading/failure states. All supported nodes expose visible Import files,
Ask SOL and Add note actions in addition to relevant type-specific controls. A retained part can
be assigned/reassigned explicitly through the versioned ownership API.

Selection makes no model call. Explicit Ask SOL pins the real selected node to the project's active
chat (`features/sol/pinnedContextStore.ts`, localStorage, cleared when the account ends) and opens
the SOL page with a seeded draft; the SOL window keeps `openSolSubject`. Submission carries the
UUID in `MessageCreate.pins` (the chat's pinned nodes, capped at 8; typed `@`-mentions stay in
`mentions`), uses the current project conversation and consumes Guide/Expert mode,
action mode, budget admission and confirmation infrastructure. Bind each submitted turn to its
submitted entity, even if selection changes; stale account/project results are discarded. Do
not create a fresh chat for every click or invent a parallel agent service.

Notes/imports use existing project `.solus` sections, entry rows and artifact storage. A validated
optional context entity adds a manual `references` edge to the new entry graph node. It does not
edit source-owned content. Section/entry handlers, file/text limits, retention and deletion remain
shared. A failed upload/entry write creates no context edge. All retrieved content stays untrusted
model data and cannot change tool/auth scope.

## Verification

Use ProjectCtx/member writes; validate project-scoped IDs, versions and manual-edge permissions.
Required regression cases include account identity/fallback and teammate visibility, cached
provider-call counts, focus correctness, body drag versus controls, accessible responsive Add,
persisted positions after repeated imports, concurrent layout changes, retained-part reveal,
context isolation and no model call on selection. Preserve SOL budgets/refusal/confirmation tests.

Measure actual Electron panel→paint, select→summary, drag frame durations and graph refresh on a
representative 243+ entity graph with recorded machine/viewport/build/card counts and p50/p95/max.
Targets are ≤100 ms local feedback and roughly 16.7 ms drag frames, not assumed results. Record
actual desktop runs separately from component/API fixtures and fix review findings before handoff.

## Performance evidence

Confirmations use per-attempt marks rather than global marks that collide across devices.
Repeated device appearances begin new receipt-to-card spans. These spans start at browser
receipt, not physical plug-in; OS detection latency is measured separately. Target confirm
response-to-node well under 500 ms, sidebar feedback under 100 ms, and bounded drag/render work.
Targets and unit fixtures are not claims of measured native performance.
