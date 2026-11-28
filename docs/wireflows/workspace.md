# Wireflow — Workspace (SOLUSDEV-250/260 integration)

Authority: the approved combined Workspace request (SOLUSDEV-242); the design spec cited
previously (`docs/design/screens/SPEC.md`) does not exist in the repository.
Architecture: `docs/architecture/workspace-navigation.md`; routes:
`docs/api/workspace.md`, `docs/api/solus.md`, API.md §2.5.
This reconciles the incoming navigator/sidebar flow with independent hardware configuration
and the current SOL window. Completion evidence is recorded separately from this wireflow.

```
| rail | [+ Add] [Graph › parent]  N NODES INSIDE · ESC…   [?] | panel (400px, on selection) |
|      |                                                       | ● KICAD · PCB            ✕ |
|      |   cluster cards (header strip · child chips · footer)  | Main board rev B            |
|      |   dashed cross-links           .solus (center)         | AUTHORED BY / LAST EDITED*  |
|      |                                                       | body A (.solus) / B (conns) |
|      |                                                       | / robot panel               |
|      | real graph counts · saving status  Previous / Next     | footer: actions             |
|      |                                        [− 100% + Fit] |                             |
```

Design template (Claude Design `templates/workspace/Workspace.dc.html`, 2026-10-24). Top-left,
over the canvas: the accent **Add** button, a breadcrumb pill (`Graph › parent › …`, a back
arrow when deeper than root) and a mono level stat (`N ROOTS · M NODES · DOUBLE-CLICK TO ZOOM
IN` at the root, `N NODES INSIDE · ESC TO ZOOM OUT` deeper). Help `?` (top-right) keeps its
popover with the navigation instructions, the current trail and **Project overview**. A zoom
pill sits bottom-right (`−` · `NN%` resets to 100% · `+` · `Fit`; camera only, 50–200%). The
side panel (400px) exists only for a selection; its ✕ and Escape close it (the neighbourhood
cache stays warm), and a second Escape goes up one level. Under a 900 px window the panel is a
full-height sheet over the canvas, closed with its ✕. Dialogs and editors consume Escape
before the canvas does. Every panel has the same chrome — the node's domain dot, a mono label
(`SOURCE · ONSHAPE` for an account anchor, `<source type or domain> · <type>` otherwise), the
name, and `AUTHORED BY` / `LAST EDITED` only when the record carries them (`.solus` entries:
SOL authorship and `updated_at`; nothing is invented) — then a body by type: physical robot —
its name (Rename), the chips Robot and its status, `robot · N parts · M brains`, then Parts · N,
Config, Calibration, Live Bench, In this workspace, Pending suggestions (only when any) and
Delete robot; a section with no data is not rendered (§Physical Robot); `.solus`
root/section/entry — `CONTENT OVERVIEW`, `NODES UNDERNEATH` / `CONTENTS`, the composer, and a
footer of **Add / Edit · Upload · Ask SOL**; a connector-written CAD node (`type` `part`,
`domain` mechanical, `source_id` set, `origin` connector) — the CAD node panel (§CAD node panel,
SOLUSDEV-330 P8), which keeps the connections below; any other entity — **CONNECTIONS · N** (one card per
neighbourhood edge: the other node, the relation, the edge sentence, and a status pill
`In sync` / `Review` / `Broken` from open findings on either endpoint) with a search box and
the footer **Ask SOL about this node**. Ask SOL pins the node to the project's active chat and
opens the SOL page with the composer seeded (`sol-page.md`).

## Navigator

A new project's only top-level node is `.solus`, centered. The Add button remains
available. No empty-state overlay covers it and no `.solus` left panel remains.
Connected documents cluster under their account anchor (provider logo + readable account identity); zooming
into the anchor shows that account's documents, and its sidebar lists them (select to
reveal) with "Add another" opening Add › Integrations. Manual robots appear around `.solus`.
New nodes pack beside their parent. No opaque id is shown as an account username. Real cards are draggable;
their positions are shared by the project and remain after reload. Client-only account anchor
positions persist locally per account/project and are never sent as graph UUIDs to layout or shared Focus. Saving/error/conflict
status is visible. Retry after a conflict saves only the user's moved nodes onto
the latest layout; it does not discard teammate positions silently.

Hover a card and scroll inward to reveal its immediate children with a transition
from that card. Scroll outward goes up one level. Double-click, explicit enter/back
controls, keyboard, the breadcrumb pill and Help › Project overview provide equivalent
navigation. Clicking any
entity updates the shared focus, which the widgets view reads too (§Widgets). Leaves select without
zooming. Zoom never triggers source synchronization. Reduced-motion settings are
respected. A maximum of 24 cards render at once; explicit page controls reveal
additional siblings. Cross-domain links use distinct dashed styling, projected
onto visible ancestor cards; outside-level connections remain discoverable.

## `.solus`

### September 15 graph presentation amendment

Superseded 2026-10-24 by the design template: 300×184 cluster cards on the dot grid (22px) with
a `--sur2` header strip — a 34px mark tile (the Solus mark for `.solus`, the provider logo for
an account anchor, else the domain dot), the bold name, a `⋮⋮` grip — a body of up to four child
chips (domain dot · name · real descendant count) or a mono `TYPE · PROVIDER` line plus the
node's own clamped content, and a mono footer (`double-click to zoom` · `N nodes` /
`no nodes inside`). The selected card carries a 1px accent inset ring. Unbound/proposal states
keep dashed borders only when supported by evidence. Default placement is tidy rows of three
below the parent (centre, right, left; saved points are never recomputed) and the level opens on
its first row — the frame hugs the cards, never an empty half above the parent's point. There is
no parent chip inside a level (the breadcrumb owns "up"). Containment is drawn: dashed muted
lines from one stem at the frame's top edge into a bus and down into each card, and at the root from the project's
`.solus` hub out to the other roots — real `contains` and project membership, never an invented
relation. Curved cross-links with real aggregated counts and accented dashed cross-domain links
are unchanged; the bottom cross-link legend and endpoint list are gone (paging shows only when a
level has more than 24 cards). Holding the pointer on the canvas background and dragging pans.
Section cards show their count only; adding lives in the side panel footer and the right-click
menu. No fabricated proposals or metadata.

A card's title row carries at most one badge, right of the name (Design B5, SOLUSDEV-326):
`source changed` (fed by the sync marks, §Sync section), else `brain` (a hardware brain), else
`live` (telemetry from it in the last 15 s; a robot is live while one of its parts is). The
finding count stays beside the name. A recording's findings are not among the card's finding
count or the connection pills' "from open findings" (SOLUSDEV-330 P6,
[findings.md §2a](../api/findings.md)). A robot in the graph is a robot card: its meta line
`robot · N parts · <status>` (the parts it contains; the status the Hardware page derives)
stands in for the child chips.

Enter `.solus` to see five section nodes: Hardware configs, Project details,
Error logging, Documentation, Code environment. Right-click any section gives
exactly **Import files…**, **Ask SOL to find…**, **Type it**. Reuse the W1 action
handlers and validation. Enter a section to see imported artifact cards and
text/SOL/error entries. Error entries can be edited in their card.

Import uses the existing 8 MiB upload boundary, then files the artifact. Typed
text uses the existing 4000-character limit. Text and SOL entry editing updates
the existing entry. Entry deletion uses the existing concrete confirmation, naming the file/note and its graph effects;
failures remain visible and never create a success card. Ask SOL remains disabled
while the project already has a streaming turn and reports honestly if no result
was filed. Failed edits keep their drafts. Account/project switches close editors and menus.
Graph mutations invalidate cached neighborhoods, refresh a surviving selection, and clear a
deleted selection. No automatic error-filing capability is implied.

## Add

Top-left **Add** opens a centred two-column modal titled **Add to graph** (design template).
The left column, **INTEGRATIONS**, lists the accounts connected in Home (provider logo tile ·
login · the cached listing's real document count; non-connected or unsupported rows disabled),
a **.solus** row (Upload documents) and a **Hardware** row. The right pane follows the selected
tab; the Hardware row is not a tab. For an account: `Connected as <login>`, a search box, and the cached documents as checkbox
rows — a document already attached shows an **In graph** pill and re-selecting it only focuses
its node; the others toggle into a pick set. Tree-shaped providers keep their document tree.
For **.solus**: a dashed dropzone (`Drop documents here or click to choose`, `MD · PDF · CSV ·
PNG — saved to .solus › <section>`), landing in the focused `.solus` node's section, else
Documentation, through the existing import handler (8 MiB cap). The **Hardware** row
(`Opens the Hardware page`) is a plain button: it closes the modal and the shell opens the
Hardware page. No hardware onboarding lives in this modal — the embedded Devices found · Search ·
Describe something new flow and its Unassigned parts disclosure are removed (SOLUSDEV-326), and
with them the modal's "Find a sourced part" door (`sourcing.md`). The Hardware page
(`hardware-onboarding.md`) is where hardware is added, with SOL. The footer reads `Adds to <target>`, offers Cancel, and confirms with
**Add N documents** (`Select documents` while nothing is picked) or **Choose files**; picked
documents import in order through the existing attach/sync path, then a shell toast names the
count and source and the modal closes; a failed import stays open and visible.
Reopening reuses loaded listings. Missing cached data is an honest empty state with an explicit
refresh action; opening the modal itself never spends provider quota. A new document creates a
project node and starts its first sync. A second Onshape document or Git repository creates a
second root of that type.

Onshape: document → assemblies → parts. Git: repository → directories → files.
Loading/sync failures are shown on the selected source; unrelated nodes remain
usable. No provider call occurs on graph selection, zoom or layout changes.

## Physical Robot

A robot comes to exist through hardware onboarding with SOL (`hardware-onboarding.md`). The
workspace itself asks nothing about a plugged-in device: there is no canvas-edge device rail, no
detected-device card and no Add › Hardware form (removed in SOLUSDEV-326). A name saves context;
connection and actual streaming require separate verified configuration and packet evidence.
Existing BOM sourcing is independent. Multiple robots coexist with independent names and
containment. A robot contains its parts directly (SOLUSDEV-326). There is no category filter and
there are no category groups: a legacy category row, if one is ever shown, draws as an ordinary
card holding its parts. Every configured subject owns an independent v2 CONFIG; robot
and controller connection fields refer to current part configs through the runtime adapter.
Absent config remains absent until an explicit save; selecting it never creates database rows.

### The robot as wired (SOLUSDEV-326 P4, Design B1)

Opening a robot (double-click, wheel, keyboard, its card footer) shows it as wired, drawn from
its topology in four columns: robot → brains → endpoints and buses → parts. A legend line reads
`<robot>, as wired`; the breadcrumb, Escape, wheel-out, drag-pan and zoom `−` / `+` work as on
any level, and Fit does nothing here.

- **Columns.** A brain with no brain above it is a brain. A brain behind another brain, and a
  bus on a brain that carries only parts, sit in the endpoints-and-buses column. A bus that leads
  to a brain, or belongs to an endpoint, is not drawn and its lines pass through. An unwired part
  hangs off the robot.
- **Lines.** Every parent gets a line: a part on two brains gets a line from each, and a part on
  a bus that also feeds a brain connects straight from the brain.
- **Nodes.** Each shows its name and one line: the robot's `robot · N parts · <status>`; a brain's
  kind and channel (`host brain · USB`); a bus's `bus on <parent>`; a part's model and address. A
  part streaming now carries a `live` chip. Names are the topology's own (an endpoint may read as
  a device ref such as `usb:5B42134331`).
- **Design nodes it links to.** Below the diagram, one card per CAD, code or schematic node
  linked to the robot or one of its nodes, as
  `<CAD|code|schematic> · <relation> · <part | N parts>`. The heading is absent when there are
  none.
- **Guide mode** adds the footnote "Taken from what was onboarded. A part on two brains gets a
  line from each."

Click selects a node and opens its panel. Double-click (or →) a brain or bus to see its card
level, with its evidence, protocol and software details. ⌘K and reveals of a part still open its
bus's card level. A robot whose topology has nothing mapped keeps its ordinary card level.

### The robot panel

Selecting a robot opens its panel. A section with no data is not rendered.

1. **Head.** The name, **Rename** (inline), the chips `Robot` and its status, and
   `robot · N parts · M brains` (M counts the brains column; absent until the topology is read).
   A brain known only by its USB port adds "identity from the USB port — keep it in this port". A
   failed local connection shows "Connection failed." with its error.
2. **Parts · N.** One row per part: a status dot, its name, and what it is · its status.
3. **Config.** `.solus / environment / hardware · version N` and **Open**, which shows the
   hardware config editor inline (**Close** hides it). Guide mode adds "Identity, bus map,
   channels, limits. Each value says who set it."
4. **Calibration** (only when a part is calibrated). `Saved · <who>`, where who is a role (set by
   hand, set by SOL, from the repo, from the library, detected), never a person and never a time.
   **Recalibrate** sends "Recalibrate this robot." with the robot as a mention, in a turn that
   confirms every change, and opens the SOL sidebar.
5. **Live Bench.** **Show on Live Bench** queues the robot onto the bench and then opens Live
   Bench (§Show on Live Bench).
6. **In this workspace** (only for a robot that records who onboarded it). "Removing it from the
   graph keeps it in your hardware connections." and **Remove from graph**, which takes the robot
   and its parts back to its onboarder's hardware connections and closes the panel and the
   robot's level. When someone else presses it, the server's refusal is shown as written.
7. **Pending suggestions** (only when there are some), each with Accept and Reject.
8. **Delete robot**, two-step, last.

The panel lists no unassigned parts and has no Attach (removed in SOLUSDEV-326 P3): a manual part
no robot holds is on the Hardware page under "Not on a robot", and attaching one to a robot is
SOL's.

**Not in the graph yet (SOLUSDEV-326).** Hardware onboarded with SOL can stay in its
onboarder's hardware until they add it. Until then it has no card on the canvas, even for the
onboarder, and no teammate sees it anywhere: canvas, sidebar, search, Live Bench or SOL (only
findings and activity rows about it stay readable, [hardware §1a](../api/hardware.md)). Search
and ⌘K still find it for its onboarder, but a reveal never selects a node that has no card; the
Hardware page is where it opens. **Add to workspace graph** puts it on the canvas for
everyone, together with its parts, brains, buses, configs and recorded bench runs (Add robot /
Add on the Hardware page, or SOL's card). **Remove from graph** takes all of it back to the
onboarder.

Deleting a robot shows an inline two-step confirmation in the sidebar and explains that
its parts are retained. After confirmation its manual parts are listed on the Hardware page
under "Not on a robot"; a connector's part stays under its document. Deletion disables obsolete device bindings and
cancels pending connection attempts; a new robot may claim the released device. No part or unrelated cross-domain link
is silently deleted; no inferred fingerprint link is automatically accepted.
A surviving selected part follows
its remaining containment path. An authenticated project remains writable independently
of the legacy onboarding completion flag, subject to server role checks.

### B4: a board as a brain (SOLUSDEV-326 P9, Design B4)

Planned 2026-11-22 (SOLUSDEV-326 P9-T0); as built at the P9 closing (SOLUSDEV-326 P9-T11). Design:
`WsBoardBrain.dc.html` (read as design data). Data: `GET /projects/{project_id}/hardware/boards/{part_id}`
(route plan, "A board the user designed"). The panel is the side panel of a board part selected on the
canvas (`NodeSidebar.tsx` draws it for a board part, from `useBoardBrain`). Its card carries a "brain"
badge (B5, `cardBadge.ts`). Every section is drawn only when its data is non-null.

- **Header.** The title is the KiCad project name. Chips: "KiCad · board" and "Brain" (`--ee`
  outline). The mono line is `kicad:<source name> · <N> components · <M> nets`, the source label and
  the counts from the reader (counts are the fixture's 16 components and 19 nets). The design's
  `42 components · 61 nets` is a mock figure, not the fixture.
- **Why it is a brain.** "U1 is a STM32G431CBTx, a programmable chip." No firmware sentence follows it in
  P9 (no write sets `attrs.design.firmware_label`).
- **Pin map, from the schematic.** A table with the headers Pin, Net and Goes to, in mono. Rows are one
  per net, from `pins`: the pin names joined with commas, the net, and the far ends. The design's grouped
  rows are not reproduced (see the route plan). A row whose net is named by a firmware mismatch is tinted
  (8 % `--err`). The far-end text is the reader's `goes_to` (refdes, value, and the detail, which for the
  sense amplifier reads `shunt R12, 10 mOhm, gain 20`).
- **Expected parts · N.** One chip per `expected` row: the role then its components (for example
  "motor J1, Q1, Q2, Q3, Q4"). Below them, only when limits are present as well: "Limits come from the
  design: <the quantities>." Nothing is drawn when `expected` is empty.
- **Firmware check.** Shown when `firmware_check` is non-null, which is after any check has run on this
  board, clean or not. Its badge reads "N mismatch" in `--err` outline when there are mismatches, else
  "Checked, no mismatch". Under it, one line per stored mismatch: "The code reads <kind> on <code>. The
  schematic routes <net, or "it" when there is none> to <schematic>.". Then two ghost buttons, "Show in
  code" and "Show in schematic", shown only when there is at least one mismatch and the panel is given the
  actions.
- **Hardware.** Always shown, from `hardware.state`. `not_seen`: a hollow ring and "Not seen yet", then
  "Plug it in over USB, or power its CAN bus. SOL matches the chip to this design." `connected` reads
  "Connected" and `last_seen` reads "Last seen" (plain words; the Live Bench's richer words are not built
  in P9).

**Not rendered.** No pin map without a schematic for the MCU, no firmware check before any check has run,
no expected parts without rows, no limits line without limit rows, no Hardware section without a board
part. A null section leaves no heading and no empty box.

### Service picker recovery and live updates

Selecting an account row reads only I1's cache. A missing listing offers **Load documents**;
**Refresh documents** is explicit and disabled while a read/import is pending. **Refresh accounts**
finds newly connected Home accounts. Closing/reopening Add retains loaded listings. Confirming
picks shows `Importing document…`, then reveals/focuses each real root. A failure stays visible on
subsequent clicks, with guidance to inspect connected accounts; no repeated sync is started.
Escape and the backdrop close Add before affecting graph navigation.

Committed source changes reach the current canvas through the existing project event stream.
A disconnected stream shows reconnection status; permission failures stop retrying and explain
that project access needs checking. Reconnection refreshes Solus graph data, never provider data.

## Sidebar, connection and SOL

The robot panel's chip shows the Hardware page's derived status (Connected, Not connected, Last
seen …, Identifying, Unknown, streaming). A failed local connection shows its error. Live means
telemetry seen in the last 15 s, never a session id. A brain with no serial number is known by
its USB port, and the panel says “identity from the USB port — keep it in this port”.

**Ask SOL about this node** (the panel's accent footer action) pins the selected real entity to
the project's active chat (`solus_sol_pinned_v1`, client-side) and opens the SOL page with the
composer seeded `About <name>: `; the SOL window keeps its own subject hand-off. Selection alone
makes no model call. The eventual send carries the pinned node in `pins`, uses the current
project, Guide/Expert and action modes, budget/confirmation gates. Changing selection does not
retarget an already submitted turn; account/project switches reject stale results.
Existing Import files/Add note actions keep their section/artifact handlers and limits. Broader
context actions for every arbitrary node remain follow-up work where no handler exists.

Hardware CONFIG uses its versioned editor and native-source subsection; CODE CONFIG uses its
environment view. Neither is editable as a note. Version conflict retains the local draft and
offers reload; deleted subject shows an honest 404 recovery state. Config deletion explains
binding effects and later GET does not recreate it.

Onshape account identity prefers authorized session display name, then email; without either,
show an honest provider account label rather than an opaque id. Account catalogs remain scoped
to their owner; teammate attached sources can appear without exposing private account catalogs.

## Authoritative refresh and measured performance

A delayed device seed GET must not overwrite a newer full hardware frame or revive after
account/project A→B→A. Every committed graph hint refreshes the current graph, even if a
timestamp-derived version and counts are unchanged. These operations read Solus state, never
implicitly synchronize providers.

Use per-confirmation and per-appearance performance marks. Repeated unplug/replug starts a new
span; simultaneous confirmations cannot consume each other's marks. Browser receipt-to-render
is labeled separately from physical plug-in latency. Confirm-to-node targets well under 500 ms;
sidebar feedback targets 100 ms. Report measured native results separately from component/API
fixtures and walk all 33 incoming QA steps against the merged build before claiming completion.

## Personal repository branch selection — SOLUSDEV-260

A Git repository's inspector exposes Branch with the active branch/commit, a
paginated branch picker and a reset-to-project-default action. Selecting a branch
shows loading while its snapshot is acquired, then refreshes the caller's graph and
SOL mention results. Failure leaves the previous view visible with an inline error.
The control states that selection affects only the current user. Other providers
show revision controls only when their capability is supported. ForgeTS is a named
local root; dependency packages are nested in presentation. Saved local working-copy
content is clearly distinguished from remote commit content in SOL results.

## Live layout and sources — SOLUSDEV-312

A teammate's layout save arrives as `layout.changed`. With no unsaved moves the
canvas reloads the newer layout silently; with unsaved moves it takes the
existing conflict path up front (latest layout loaded, the user's pending moves
kept) so the next save does not 409. Teammate positions are never discarded.
Source status and sync completion arrive as `sources.changed`; the fixed poll
drops to a 60 s safety net. `access.revoked` stops the stream and shows the
existing "Live updates unavailable" state.

## Widgets — SOLUSDEV-330 P2

The widget canvas ([widget-canvas.md](widget-canvas.md)) moved here from Live Bench (SOLUSDEV-330
P2, the user's decision 5). It is a view of its own, opened from the Live Bench card in the
graph; nothing is added to the Workspace screen itself (the user's answer of 2026-11-18).

```
Workspace graph                              the widgets view
  [ Live Bench card ]                        | ‹ Back   Widgets                 |
    Open Live Bench                          | ------------------------------- |
    Open widgets        ── opens ──▶         |  widget canvas, full size       |
```

- **The way in.** The Live Bench card (`features/graph/WidgetRegistrationContent.tsx`) has a
  second button, `Open widgets`, under `Open Live Bench`.
- **The view** (`features/workspace/widgets/WorkspaceWidgetsView.tsx`) is a detail route of the
  shell, like an alert or an extension page: it is never persisted, and `Back` returns to the
  Workspace. Unlike them it counts as the Workspace for the SOL sidebar's screen key (its tag,
  greeting, chips and placeholder, and `sol.sidebar_toggled` reports `screen: "workspace"`;
  sol-sidebar.md §6), for the menu bar's screen (the View menu checks Workspace) and for the
  client-error surface (`workspace`). A header of 32 px holds `Back` and the title `Widgets`; the
  canvas host (`features/workspace/widgets/BenchCanvasHost.tsx`, mounted with `embedded`) takes the rest.
- Embedded, the canvas host draws neither the title "Live Bench" nor an "Add hardware" button;
  its header, picker and persistence are otherwise unchanged. It reads the project, the shared
  focus and the active sessions, polled only while the view is open. The Live Bench widget in
  it reads over REST.
- Without a project the view says `Open a project to see its widgets.` and keeps `Back`.

## CAD node panel — SOLUSDEV-330 P8

Selecting a connector-written CAD node (an assembly or a part a CAD source synced: `type`
`part`, `domain` mechanical, `source_id` set, `origin` connector) opens its panel
(`features/graph/cadnode/CadNodePanel.tsx`). **Its route in the side panel:** `NodeSidebar.route`
checks it before `.solus` nodes and renders the optional prop `cad` (built by
`features/graph/cadnode/useCadNodeSidebar.ts` and passed by `WorkspaceScreen`); a robot still
opens the robot panel and any other entity the generic rail. The owned body keeps
`ConnectionsPanel` (an owned path replaces the rail body). A section with no data is not
rendered.

```
| ● CAD · ASSEMBLY                                   ✕ |
| Arm assembly                                         |
| 14 bodies · 5 joints                                 |
| INSIDE · 3                                           |
|   shoulder_link          joint · linked to hardware  |
|   forearm                                            |
| LIVE BENCH                                           |
|   [Show on Live Bench]                               |
|   Shows this node as the twin. Parts with hardware … |
| CONNECTIONS · N                                      |
```

1. **Head.** The label `CAD · ASSEMBLY` (or `CAD · PART`), the name, and the line
   `14 bodies · 5 joints` (`1 body`, `1 joint`) from one twin read of the node as a `cad` root
   (`GET /bench/twin?root=<id>`, bench-scene.md "The twin": zero connector calls); the body count
   adds the read's `cut`. The line is absent until the read answers.
2. **Inside · N.** The node's children by `part_of`, from the neighbourhood the connections already
   draw (no second read), at most 64 rows (`and N more in the Workspace` past them). A child with a
   `same_as` neighbour of a hardware part kind, or whose body the head's twin read links to a part
   (`linked_part_id`, the viewer's own scope), reads `joint · linked to hardware` in `--ok`; the twin
   read is the one the counts line already makes, so a part two hops out of the neighbourhood is
   still marked. When the neighbourhood could not be read the section reads `Could not load the neighbourhood.`
3. **Live Bench.** `[Show on Live Bench]` (soft) and the line
   `Shows this node as the twin. Parts with hardware on the bench go live and the rest stay grey. Nothing is loaded or uploaded.`
   The button queues `{id: <node>, kind: 'cad'}` (`useShellStore.getState().requestBenchAdd`)
   and then opens Live Bench, as the robot panel's handler does (§Show on Live Bench). With no way
   to open the bench (no `onOpenBench`) the section is not drawn.
4. **Connections.** `ConnectionsPanel`, as for any entity.

Names are drawn as text. The panel's provider chip of the design is not drawn: the Workspace
entity carries no provider word. The Sync section sits above Inside (§Sync section).

Copy (`features/graph/cadnode/cadNodeCopy.constants.ts`, `CAD_NODE_COPY`, exact):

```text
  label: 'CAD · ASSEMBLY' / 'CAD · PART'
  liveBench: 'Live Bench'
  show: 'Show on Live Bench'
  showLine: 'Shows this node as the twin. Parts with hardware on the bench go live and the rest stay grey. Nothing is loaded or uploaded.'
  inside: (n) => `Inside · ${n}`
  counts: (bodies, joints) => `${bodies} ${bodies === 1 ? 'body' : 'bodies'} · ${joints} ${joints === 1 ? 'joint' : 'joints'}`
  insideMore: (n) => `and ${n} more in the Workspace`
  linkedJoint: 'joint · linked to hardware'
```

The design's line said the robot's parts go live; under the user's answer 8.3 a CAD node's
"Show on Live Bench" adds the twin alone, so the line says "Parts with hardware on the bench".

## Sync section — SOLUSDEV-330 P8

Every source-backed node (an entity with a `source_id`) has a Sync section: in the CAD node panel
above Inside, and in the generic rail (`NodeSidebar`'s `EntityRail`) for any other source-backed
node (`features/graph/sync/SyncSection.tsx`, `useSyncSection.ts`, `syncApi.ts`). It reads
`GET /entities/{id}/sync` (api/workspace.md "Sync per node (SOLUSDEV-330 P8)": zero connector
calls) when the panel opens and again on every `graph.changed` frame of the project (the frame
decoder carries no source id); it is never polled. Nothing syncs until a person asks or the unit's policy says so.

```
| SYNC                                                       |
| ● Synced 3 days ago                                        |
| [Source changed · 2 parts]  noticed 1 h ago · webhook      |
| [Sync this node]  [Review changes]                         |
| When the source changes                                    |
|   (•) Tell me, and wait   default                          |
|   ( ) Sync this node automatically                         |
|   ( ) Do nothing                                           |
|   Applies to all of Arm assembly                           |
| ┌──────────────────────────────────────────────────────┐   |
| │ Syncing this node takes up to 14 <provider> API calls │   |
| │ (fewer when parts are unchanged).                     │   |
| │ 212 of 2500 used this year. Change notices are free.  │   |
| └──────────────────────────────────────────────────────┘   |
| Used by                                                    |
|   [Live Bench twin] [shoulder_link] [forearm]              |
|   A sync shows what would change for these first.          |
```

A re-read the server answers not found (404) removes the section. Any other failed re-read keeps
the last section, with an open review, and reads `This could not be read again; it may be out of
date.` until a re-read succeeds.

1. **Status.** `Synced <ago>` with the `--ok` dot (`synced_at`), or `Checked <ago>` when the
   unit's last sync was skipped as unchanged (`checked`); a git source adds ` · <commit>`. A CAD
   source shows no version (live-bench.md §17).
2. **Change chip.** With a mark (`source_changed`): `Source changed · N parts` (`parts` counts the
   Used-by parts in the unit; `Source changed` with none), then
   `noticed <ago> · <via>` (`webhook`, `push`, `your computer reported a change`, `sweep`), and
   ` · not verified` for a mark that is not verified (a companion frame). No mark, no chip.
3. **Buttons.** `[Sync this node]` (primary; `POST /entities/{id}/sync`, scope `unit`) posts once and shows
   the job's state; a source that syncs as a whole reads `This source syncs as a whole.` and
   `[Sync the whole source]` (scope `source`). `[Review changes]` opens Review's panel (below). A
   refusal's message is shown in the panel's slot.
4. **Policy.** `When the source changes`, a radio (`--acc` accent) of `Tell me, and wait`,
   `Sync this node automatically`, `Do nothing` (`PUT .../sync-units/{unit}/policy`), with
   `default` beside the default choice (`policy_default`), and the unit line
   `Applies to all of <unit>` (a document) or `Applies to the whole source`. `automatic` on a
   metered source the person may not spend is disabled, with the owner line.
5. **Cost box** (`--bg`, `--bd` border, radius 4), drawn only when `cost` is present (a metered source; a free source has none):
   `Syncing this node takes up to N <provider> API calls (fewer when parts are unchanged).` (no
   double space when the provider word is absent), then `<used> of <allowance> used this year.`,
   `Change notices are free.` (`notices_free`) or
   `Checking for changes costs up to 1 call per document per sweep.`,
   `Calls used are not counted on this server.` (`counted` false),
   `The shared allowance is running low.` (`degraded`) or
   `The shared allowance is used up; syncing waits.` (`exhausted`). The estimate is an upper
   bound ("up to", §Differences).
6. **Owner line**, when a metered source is not the person's to spend (`can_spend` false), drawn
   from the server's reason (`spend_refusal`) only:
   `Uses <name>'s <provider> account. Ask them to sync.` for `not_owner`;
   `This source uses an older connection. Reconnect it from your account to sync it.` for
   `older_connection` (a legacy per-source grant). Any other reason (`role`, `not_connected`,
   `revision`) or none draws no line: a wrong line is worse than none.
7. **Used by.** Chips: `Live Bench twin` (in `--acc`, when the node's twin has meshes) and every
   part linked to this node that the person may see, a broken link included; then
   `A sync shows what would change for these first.`

**Review's panel** (`features/graph/sync/ReviewPanel.tsx`, its hook `useNodeReview.ts`). `[Review
changes]` (`POST /entities/{id}/sync/review`, a staged sync: the calls are spent once, Apply spends
none) shows `Fetching: up to N calls` first, then `What would change`: the Used-by rows first, each
with its change word (`added`, `renamed`, `moved`, `shape changed`, `removed`, `unchanged`), the
counts line `<c> added · <u> changed · <d> removed`, `N calls spent`, `[Apply]` and `[Discard]`, and
`This review is kept for <min> more minutes.` A review the source moved past reads `The source
changed since this review. Review again.`; one that failed `The review could not fetch this node.`
`[Apply]` posts once (`POST /sync-reviews/{id}/apply`). Its 202 does not close the panel: Apply and
Discard wait, and the review is read again on each `graph.changed` frame after the press (one that
came while the Apply posted counts) and on each later read of the Sync section, until it says how
the Apply ended; the panel never polls and never waits for ever. `applied` closes the panel.
`failed` with reason `review_stale` closes it with `The source changed since this review. Review
again.` While the review reads `ready` and its `apply.state` is `queued` or `running` the panel
keeps waiting, also when the review is reopened after leaving the node or restarting the app (Apply
and Discard wait for it as for one this panel posted); a `ready` read whose Apply is no longer
queued or running settles the panel from what it reads. `ready` with `apply.state` `failed` (the
calls are not spent again, A22 d) shows the review with `The changes could not be applied. Apply
again.` and `[Apply]` again; when that Apply failed `review_stale` the panel closes with the stale
line at once. A reopened review whose Apply failed shows the same lines. A review that reads
`expired` while its Apply is followed closes with `This review has expired.` An answered read clears
the alert of an earlier refused read. If the Apply post gets no answer or a server error (5xx), the
panel shows the failure line and reads the review once at once (it may have been queued; no frame
need come): if the server shows the Apply `queued` or `running` the panel keeps following it as
after a 202; if no Apply is under way the review shows again with the failure line and `[Apply]`
offered, and if that read is refused too it shows again with the read's own line and `[Apply]`
offered. An Apply the panel follows after a 202, or after a read showed
it under way, is still followed when a later read is refused: the next frame, reconnect or read of
the section reads it again. Only a refusal (4xx) leaves the review as it was, with Apply offered. The review is read (`GET
/sync-reviews/{id}`) when it starts, and again on a `graph.changed` frame while it is still
fetching, and each time the project's live stream connects or reconnects (its `ready`), so a frame
lost while the stream was down never leaves the panel waiting; it is never polled. A person's open
review (`review_id`) is read instead of starting another, also one the panel closed on an `applied`
read during an Apply. The minutes left count from the last read. `[Discard]` only closes the panel
(no route; the staged copy expires, or is dropped when the person starts their next review). It is
offered while the review fetches too, so a review an API restart left `queued` or `running` never
locks the panel, and the next `[Review changes]` starts a new review.

**The canvas badge feeder** (`features/graph/sync/useSyncMarks.ts`). One read of
`GET /sources/sync-marks` when the Workspace opens, again on `graph.changed` (a mark is announced
by a `graph.changed` frame of zero counts), never polled. `RobotTopologyGraph`'s `badgeFor` passes
`sourceChanged` for every entity in the read's `entity_ids`, so the card's title row shows
`source changed`, which outranks `brain` and `live` (the slot `features/graph/navigation/cardBadge.ts`,
unchanged). A `nothing` unit has no badge, even under a whole-source mark (its panel still shows the
chip); the Live Bench twin shows the same marks (live-bench.md §6 Digital twin).

Names are drawn as text. Copy (`features/graph/sync/syncCopy.constants.ts`, `SYNC_COPY`, exact):

```text
  synced: (ago) => `Synced ${ago}`,  checked: (ago) => `Checked ${ago}`,  commit: (sha) => ` · ${sha}`
  changed: (n) => `Source changed · ${n} ${n === 1 ? 'part' : 'parts'}`,  changedNoParts: 'Source changed'
  noticed: (ago, via) => `noticed ${ago} · ${via}`,  notVerified: ' · not verified'
  via: { webhook: 'webhook', push: 'push', companion: 'your computer reported a change', sweep: 'sweep' }
  syncNode: 'Sync this node',  syncSource: 'Sync the whole source',  reviewChanges: 'Review changes'
  policyTitle: 'When the source changes'
  policy: { tell_me: 'Tell me, and wait', automatic: 'Sync this node automatically', nothing: 'Do nothing' }
  isDefault: 'default',  changedUpstream: 'changed upstream'
  appliesTo: (unit) => `Applies to all of ${unit}`,  appliesSource: 'Applies to the whole source'
  wholeSource: 'This source syncs as a whole.'
  cost: (n, provider) => `Syncing this node takes up to ${n} ${provider === null ? '' : `${provider} `}API calls (fewer when parts are unchanged).`
  used: (used, allowance) => `${used} of ${allowance} used this year.`
  noticesFree: 'Change notices are free.',  probes: 'Checking for changes costs up to 1 call per document per sweep.'
  notCounted: 'Calls used are not counted on this server.'
  degraded: 'The shared allowance is running low.',  exhausted: 'The shared allowance is used up; syncing waits.'
  owner: (name, provider) => `Uses ${name}'s ${provider} account. Ask them to sync.`
  olderConnection: 'This source uses an older connection. Reconnect it from your account to sync it.'
  usedBy: 'Used by',  twinChip: 'Live Bench twin',  usedByLine: 'A sync shows what would change for these first.',
  notCurrent: 'This could not be read again; it may be out of date.'
  review: { title: 'What would change', fetching: (n) => `Fetching: up to ${n} calls`, apply: 'Apply',
            discard: 'Discard', expires: (min) => `This review is kept for ${min} more minutes.`,
            change: { added: 'added', renamed: 'renamed', moved: 'moved', geometry: 'shape changed',
                      removed: 'removed', unchanged: 'unchanged' },
            counts: (c, u, d) => `${c} added · ${u} changed · ${d} removed`, stale: 'The source changed since this review. Review again.',
            failed: 'The review could not fetch this node.',
            applyFailed: 'The changes could not be applied. Apply again.', expired: 'This review has expired.', spent: (n) => `${n} calls spent` }
```

**Differences from the design.** The cost reads "up to N", not "about N": the estimate is an
upper bound and fewer calls are the usual outcome. A CAD source shows when it synced, never a
version (its connector records only an opaque revision id).

## Show on Live Bench — SOLUSDEV-330 P2

The shell holds a queue of "Show on Live Bench" requests (`features/workspace/shellStore.ts`:
`requestBenchAdd(items)`, `takeBenchAdd()`; each item `{id, kind: 'robot' | 'part' | 'cad'}`, at
most 64, duplicates dropped). Live Bench drains it when it mounts and while it is mounted, and
adds each item to the bench; it adds, never replaces what is there. Its first caller is the
Physical Robot panel's "Show on Live Bench": it
queues `{id: <robot>, kind: 'robot'}`, then opens Live Bench, and the bench adds the robot by its
own rules. From P8 a CAD node's "Show on Live Bench" (§CAD node panel) queues
`{id: <node>, kind: 'cad'}`: the bench adds a `cad` item, drawn as the twin alone (its linked
hardware is not added; live-bench.md §7). The menu item "Connect a device…" uses the same store's flag
(`requestBenchAddMenu()`): it opens Live Bench with the add menu open. While a recorded session is
shown it goes back to live first, then opens the add menu.

## Simulation node — SOLUSDEV-330 P9

**Authority:** decision 40 (`docs/qa/INTERIM_SOLUSDEV-330-live-bench.md` §1); the read route and
the scene turn: [simulation.md](../api/simulation.md) §8a, "The Simulation node"; the tests:
[solus.md](../api/solus.md) §1, "The `tests` section", and [bench-tools.md](../api/bench-tools.md)
§11 and §12; the anchor: [workspace-navigation.md](../architecture/workspace-navigation.md).

**The anchor.** One client-only node a project, `Simulation` (`features/graph/simulationAnchor.ts`:
id `account:simulation:<projectId>`, type `simulation_anchor`, the `integration` sentinel domain).
It is a card of the graph's root level, with `.solus`, and has no edge; it moves like an account
anchor (its position kept locally per account and project, never in `PUT /workspace-layout` or a
focus path). The header's label reads `SIMULATION`. Selecting it opens its panel (`features/graph/sidebar/SimulationSidebar.tsx`, routed by
type in `NodeSidebar.route`); the panel has no Ask SOL footer. The bench's add menu reaches it
through a one-shot request (`requestSimulationNode`): the next Workspace mount selects it
(live-bench.md §7).

```
| ● SIMULATION                                       ✕ |
| Simulation                                           |
| Scenes and tests for this project                    |
| SIMULATORS  [per user]                               |
|   Gazebo 8.9 · this computer                         |
|   Isaac Sim · not installed on this computer         |
|   Connected once for you. There is nothing to set up |
| SCENES IN YOUR SIM FOLDERS · 3                       |
|   Scenes are files in your sim folders. They follow… |
|   worlds/arm_bench.sdf                    Gazebo     |
|   SOL can open one of these when you press Run on …  |
| SIMULATION MODELS · 1                                |
|   arm_sim                                    [Run]   |
|   6 parts · 5 joints                                 |
| TESTS · 1                                            |
|   elbow sweep               [Run] [Run on hardware]  |
|   elbow, a part you cannot see                       |
|   2 rules it must not raise                          |
|   passed 3 minutes ago · in sim                      |
|   On hardware it runs in your own live session, aft… |
| RUN ON LIVE BENCH                                    |
|   [Run on Live Bench]                                |
|   SOL works inside the simulator. Solus has no sim…  |
```

The panel's head reads `Simulation` and `Scenes and tests for this project`. Its sections, in
order (copy `features/graph/sidebar/simulationCopy.constants.ts`, `SIMULATION_COPY`, exact):

1. **Simulators** with the chip `per user`: one row per simulator the read answers (the person's
   own, connected once for them; never per project). A row read off the person's machine reads
   `<name> <version> · this computer` (`<name> · this computer` with no version) when installed,
   `<name> · not installed on this computer` when not, and the bare name with the row's reason
   when the companion could not tell. A row this deployment runs itself (`on_server`) reads
   `<name> · on this Solus` when installed and is not drawn otherwise: the words come from
   `on_server`, never from a provider's name. Display names are copy (`Gazebo`, `Isaac Sim`,
   `MuJoCo`); an unknown provider shows its own word. Under the rows one line says how the
   companion answered: `Connected once for you. There is nothing to set up per project.`,
   `Connect the Solus companion on this computer to see your simulators.` or
   `Your computer did not answer in time.`
2. **Scenes in your sim folders · N** (N counts the listed files and the ones not shown): first
   the line `Scenes are files in your sim folders. They follow those files.`, then one text row
   per file, its root-relative path in mono and its simulator's name. A file row has no `[Run]`:
   a picked scene reaches SOL as a stored node's id, never a path (live-bench.md §17). Past the
   rows `N more not shown`, `N files Solus does not read` (`1 file`) for paths the read dropped,
   and, when any file is listed, `SOL can open one of these when you press Run on Live Bench.`
   With no file the section is the heading and the line. A scene file's name is drawn in its own
   case.
3. **Simulation models · N**: one row per stored simulation model of the project the person may
   see: its name (bold) and `N parts · M joints`, with `[Run]` (soft, small). A model row carries
   no simulator word. Past the rows `N more not shown`. No model:
   `No simulation model yet. A robot gets one when SOL makes it.`
4. **Tests · N** (`.solus` › Tests, as the Workspace already loads it; no route of its own): one
   row per test, by entry id (two tests may share a name): its name (bold); its parts, each by the
   name the person's own snapshot holds, else `a part you cannot see`, comma-separated;
   `N rules it must not raise` (`1 rule`; the distinct rule ids of its pass rule); its status;
   `On hardware it runs in your own live session, after you approve its card.` (`tests.hardware`,
   SOLUSDEV-330 P9H); and two buttons, `[Run]` (in sim) and `[Run on hardware]`
   (`tests.runHardware`; its accessible name `Run <name> on hardware`). A test whose stored
   payload does not read shows its name and `This test cannot be read. Ask SOL to save it again.`,
   with no `[Run]` and no `[Run on hardware]`. No test: `No test yet. Ask SOL to save one.` That line is said only once
   `.solus` answered: while it is still being read the section is headed `Tests` with
   `Loading the tests…`, and after a failed read `Tests` with
   `The tests could not be read right now.` Likewise a part reads `a part you cannot see` only
   once the snapshot answered in full: before, `a part still loading`; after a failed read,
   `a part whose name could not be read`.
5. **Run on Live Bench**: `[Run on Live Bench]` (primary, small), the line
   `SOL works inside the simulator. Solus has no simulator screen of its own.`, and, when a world
   Solus started for a teammate runs in this project,
   `A world Solus started is still running in this project.` When the read answered and every
   simulator answered not installed (on this computer or this Solus; one not yet answered keeps
   the button enabled), no scene file is listed, there is no simulation
   model and no world runs, `[Run on Live Bench]` is disabled with the line
   `Nothing to run yet: no simulator is connected and there is no scene.` (the copy key
   `runOnBenchNothing`): a press would spend a SOL turn that can do nothing.

**A test's status words**: `never run` (no result, not running); `running in sim` (a running mark
before it expires: the server's rule); `did not finish · in sim` (a mark past its expiry);
`passed <ago> · in sim`; `failed <ago> · N findings · in sim` (`1 finding`); `not judged · <why>`,
`<why>` one of `no part was checked`, `its rules could not be checked`, `another routine ran`,
`the run did not finish`, `the test changed while it ran`. `<ago>` is the app's relative time of
the result. From P9H a test on hardware reads, from its stored `where`: `running on hardware`;
`did not finish · on hardware`; `passed <ago> · on hardware`; `failed <ago> · N findings · on
hardware` (`1 finding`; `status.onHardware`); and `not judged · <why>` gains four `<why>` words,
`the routine did not run while the test waited` (`not_started`), `the routine stopped before it
finished` (`routine_ended`), `the robot's limits changed the routine` (`routine_limited`) and
`its hardware left the project graph` (`not_in_graph`). A stored test with no `where` reads as
sim. A test's `[Run]` and `[Run on hardware]` are both disabled while the test runs, in either
place (a mark whose `expires_at` is after now, `isTestRunning`), while its turn is being sent,
and when the read has no local runner.

**The Runs.** Each `[Run]` is a bench turn with Do and forced confirmation, whose words Solus
writes; one press at a time. The same `[Run]` pressed again while the first still waits its turn or
SOL is still answering it (the whole streamed turn, even from a reopened panel), whether a model's,
a test's or `[Run on Live Bench]`, is ignored, and goes again once that turn has ended, was refused
or failed. It opens Live Bench and the bench's SOL sidebar at once, where SOL answers (live-bench.md
Appendix D):

- a simulation model's `[Run]` sends the model's id alone (`scene: <id>`, no content); the thread
  shows `Solus told SOL which scene you picked.` SOL then starts a world Solus owns, puts the model
  in it and opens a bench session, which the bench adopts in the windows of its parts. A pick
  SOL was never told of (any answer but a 2xx, a network failure, or a request never sent) takes
  that line away, cache included; on a refusal (422) the reply row says
  `That scene is not available.` (`solCardTurns.ts`, `BENCH_SCENE_REFUSED`), otherwise it keeps
  the failure's own words. A 200 whose stream fails later keeps the line;
- a test's `[Run]` sends `Run the test <entry id> in sim.` (an id, never its name); SOL runs
  `bench.run_test`;
- a test's `[Run on hardware]` sends `Run the test <entry id> on hardware.` through
  `sendBenchTyped` with the same bench `do` settings and the same one-press guard; SOL runs
  `bench.run_test` with `where: "hardware"` in the person's own live session of the test's robot
  ([simulation.md](../api/simulation.md) §8a, "A test's run on hardware"), then makes the
  routine call it answers. That call's approval card, its running row and the bench header's Stop
  are onboarding's ([hardware-onboarding.md](hardware-onboarding.md), "The routine card and its
  Stop"); the panel adds none. The button shows on every test row with a local runner (P9H D3
  (a)): where hardware routines are off on that Solus (`SOLUS_HARDWARE_BUS_WRITES` off, the
  default) SOL answers the server's one sentence `Hardware routines are off on this Solus, so
this test can run in sim only.`, and where the test has no robot the person can see or no live
  session of its own, that refusal's sentence (bench-tools.md §12); the row stays as it was;
- `[Run on Live Bench]` sends `Run a scene on Live Bench.`; SOL lists the person's worlds and asks.

Every `[Run]` is disabled until the read answers that this API has a local runner. On an API with
none, every `[Run]` and `[Run on Live Bench]` carry `Runs on your own computer's Solus.`; a test
row's `[Run on hardware]` carries no hint of its own, so that line shows once per row.

**Loading and failure.** While the read is out, a spinner stands for the first three sections;
if it fails, the client's error message stands for them (`role="alert"`). Tests and
`Run on Live Bench` are drawn in both cases, their buttons disabled.

**Editing a test** lives in `.solus` › Tests: the entry menu's `Edit` renames it and its delete
removes it, by any member, with no card. The delete asks first, as every `.solus` entry's does:
`Delete note…`, then the question with `Delete note` and `Keep`. Its routine and pass rule change
through the PATCH route ([solus.md](../api/solus.md) §3.2) or by asking SOL to save it again (a
card). The panel has no editor, and a test cannot be created by typing: SOL saves one with
`bench.save_test`'s card.

Names (models, tests, parts, file paths) are drawn as React text only.
