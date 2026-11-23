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
footer of **Add / Edit · Upload · Ask SOL**; any other entity — **CONNECTIONS · N** (one card per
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
entity updates the shared focus, including Live Bench. Leaves select without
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
`source changed` (written by the Live Bench branch), else `brain` (a hardware brain), else
`live` (telemetry from it in the last 15 s; a robot is live while one of its parts is). The
finding count stays beside the name. A robot in the graph is a robot card: its meta line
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
5. **Live Bench.** **Show on Live Bench** opens Live Bench with the robot as the shared focus
   (until the Live Bench branch replaces it).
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
