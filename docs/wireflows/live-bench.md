# Wireflow — Live Bench, the bench screen (SOLUSDEV-330 P2)

**Last updated:** 2026-11-22 (SOLUSDEV-330 P8a: the Digital twin, the CAD rows, a robot kept as Not connected, §4 to §8, §11a, §12, §16, §17, appendices A to C; SOLUSDEV-330 P7: SOL's looks, §6, §10, §11a, §17, appendices B to D; SOLUSDEV-330 P6: a recording opened from a file, §3, §6, §7, §10, §11, §11a, §15); 2026-11-21 (SOLUSDEV-330 P5: camera and lidar windows, §6; recorded video, §11a). Tier-1 wireflow (ADR-032). **Authority:** ADR-044 (SOL runs the
bench), ADR-005 (telemetry boundary), CLAUDE.md §7. Routes: [bench-sessions.md](../api/bench-sessions.md)
(sessions, links, checks, `GET /bench/part-views` §13), [bench-runs.md](../api/bench-runs.md)
(recordings), [API-implementation.md §11](../api/API-implementation.md) (the SOL turn's `surface`,
the bench notice, the bench block). SOL beside the bench: [sol-sidebar.md](sol-sidebar.md). The
widget canvas that used to sit on this screen: [workspace.md](workspace.md) §Widgets and
[widget-canvas.md](widget-canvas.md).

Live Bench (`MainScreen 'bench'`, `features/bench/BenchScreen.tsx`) shows the hardware a person
has put on the bench: one window per part, the links that carry it, what can and cannot be
checked, the findings on it, and the sessions recorded from it. The bench UI never detects
anything: every state line, tint and chip that says something is right or wrong is drawn from an
open finding or from the session's checks read, never from a comparison made in the renderer and
never from the mere absence of a finding.

## 1. Scope and what replaced what

The bench is one column beside the shell's SOL sidebar:

```
| rail | header (44 px)                                                      | SOL sidebar |
|      |   picker · status chip · findings chip · [message slot]  + Add Record |  (shell)   |
|      | ------------------------------------------------------------------- |             |
|      | window grid (six tracks)                                            |             |
|      |   [ window ] [ window ] [ window ]                                  |             |
|      |   [ window ]            [ + Add ]                                   |             |
|      | ------------------------------------------------------------------- |             |
|      | sessions bar (40 px)   Sessions · N   chip chip chip chip  All sessions |          |
```

It is built from the written design (the user's spec, its Design section), not from the design
canvas, which could not be opened. Where behaviour and the drawing disagree, behaviour wins and
§17 lists the difference.

What P2 removed from the bench screen (decision 11) and what replaces each:

| Removed                                                                                                                                                                                             | Replaced by                                                                                                                                                                 |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| The old header: title, Pause/Resume, the stream status word, "Manage connections", "Add hardware"                                                                                                   | The bench header (§3): picker, status chip, findings chip, `+ Add`, Record. Pause has no replacement: the bench shows what streams.                                         |
| `ConnectDeviceModal`, `SavedRobotConnections`, `DeviceRow`                                                                                                                                          | The add menu (§7). A real session starts from the add menu, from SOL or from the Hardware page.                                                                             |
| The session chips line                                                                                                                                                                              | The status chip and the picker (§3, §4), and the Topology window (§6).                                                                                                      |
| The two camera and LiDAR placeholder texts and their caption                                                                                                                                        | Nothing on the grid in P2: a camera or lidar part stayed in the picker with one line; from P5 it has its window (§4, §6).                                                   |
| The bottom `FindingsPane`                                                                                                                                                                           | The findings chip and its list, and the finding tags (§10). Its "Could not check" disclosure is the Data check window's "Cannot be checked yet".                            |
| The "Runs and capture" section (`RunsView`)                                                                                                                                                         | The sessions bar and its "All sessions" panel, with the session-file import (§11); Record in the header (§3).                                                               |
| The scene panel's CAD import and CAD bindings (`CadImport`, `CadBindings`, `cadApi`)                                                                                                                | Nothing on the bench: those controls queued syncs, and Live Bench makes no connector call (ADR-044 item 6). The scene window keeps the rest (§6).                           |
| The embedded widget canvas section                                                                                                                                                                  | The widgets view, opened from the Live Bench card in the Workspace (`features/workspace/widgets/`; workspace.md §Widgets).                                                  |
| `DeviceBenchView` and its device banner                                                                                                                                                             | Part windows (§6). The banner's way to the Hardware page is the add menu's last row, `Onboard new hardware`.                                                                |
| `SignalWidget` (its per-signal rename, unit picker and anomaly markers are not carried over; names and units saved under `solus.signal.v1:` in local storage are no longer read), `retainedSignals` | The windows (§6) and the client ring (Appendix B). A window shows the part's own channel names.                                                                             |
| The Workspace focus narrowing the device panes (`useSharedFocus` into `useBenchRealtime`)                                                                                                           | Nothing: what is on the bench is what was added (§3 picker, §7 add menu, "Show on Live Bench"). The widgets view still follows the Workspace focus (workspace.md §Widgets). |

Still present outside the screen and still queueing syncs: the three `bench.*` CAD-import tools
and their routes.

## 2. Ground rules

The nine ground rules of the design, word for word:

1. The page does not rearrange. Regions keep their place and size; content fills in.
2. One card at a time, one or two buttons. No steppers, checklists, option rows.
3. Nothing is fixed: a block exists only when there is data for it, and its absence leaves no hole.
4. No fixed part categories anywhere. A part is labelled by its model; its channels pick its window.
5. Approvals look different from offers and say exactly what physically happens.
6. Bench controls live in the bench. No second top bar.
7. SOL narrates in its panel; the card is where the user answers.
8. True states only (Connected, Not connected, Last seen 2 days ago, Not seen yet, Identifying, Unknown but streaming, Design only). No bare spinners.
9. Plain words, the user's own names.

Rule 1 is the one the grid cites (§5).

## 3. Header

44 px, inside the bench column, a hairline bottom border, padding 0 16. Left: the picker, the
status chip, the findings chip. Right: `+ Add` (ghost, small) and Record.

- **Picker label:** one part `imu`; two `elbow and imu`; more `elbow, imu and 2 more`; a whole
  robot `Rover`, or `Rover (whole robot)` when its parts sit in two or more sub-assemblies; a
  robot with picked parts lists the parts.
- **Status chip:** `Live · 1 part` / `Live · 6 parts` (`--ok`, pulsing dot) when at least one
  part has fresh data; the number is the parts on the bench, a greyed part included (the picker
  says which are not connected). `Connected · no data yet` (`--mut`) when a connection is open and
  nothing has ever arrived for a part on the bench (data on channels mapped to no part does not
  count: the Raw channels window shows it, with its rate); `Not connected` (`--mut`) otherwise, also when a part's data arrived
  and then stopped under an open connection (the picker's rule, §4); `Session ended` (`--mut`)
  when every connection the bench had has ended. A connection is open while its session is
  `starting`, or `active` with a link that is not `disconnected`
  (`data/benchSessionStart.ts:connectionOpen`); a session still listed as active with its link
  down counts as ended. Data that arrived before the open connection carrying the part opened
  (the newest such connection) is from an earlier session: it is not data that stopped, so
  that part reads `Connected · no data yet` (`data/benchPartFreshness.ts`).
- **Findings chip** (only with findings): `1 finding` / `3 findings`, `--err` text on an 8% tint.
  When the findings read failed, its place reads `Findings unavailable` (role `alert`) with
  `Retry`, which reads the findings again (§10).
- **Record:** `Record` (outlined, red dot); while recording `REC 00:42` (mono, `--err`, pulsing
  dot), `REC 1:02:07` past an hour. When every session that holds the recording is dead, however
  its link ended (a robot link before its hello too), the counter stops and the button reads
  `Stop`, described by `Recording stopped with its session. Stop files it.`: the server keeps the
  run recording until Stop or the next start ends that session, so the recording stays known and
  Stop files it; when a holder's link is back the counter runs again from the start time. Record can be pressed only when one of the person's own
  `active` sessions has an open connection and has resolved a part that is on the bench (the
  session's `part_ids`, the server's own rule); a connection that has resolved nothing yet (a
  silent board) and a dead one do not count. When nothing can be recorded the button is
  `aria-disabled` (it stays focusable) and is described by a helper line shown on hover and focus:
  `Record needs a part on the bench streaming from this computer.`
  A recording of the person's own that ends without their stop (the server truncated it at its
  size limit, or its connections ended) says so in the message slot (§15). So does the header's
  own start that a fresh list never showed and let go of (Appendix B, Record's own start): its
  runs read comes 2.5 s after that. For 1.5 s after the
  button changed without the person's act (that end, or a recording started elsewhere) a press
  of it is ignored: it was meant for the state before. No line says why yet: the line of an end
  comes with the runs read 2.5 s after it (§15).
- An empty bench shows the header with `+ Add` only (the menu opens under it, as in C2). When SOL
  cited a finding (§10), the findings list opens on an empty bench too. A recording that ends by
  itself while the bench is empty says nothing there, and the person's next act takes its line, so
  it does not come back with the next part.
- In a run view the header shows `Session · <name>` (`--mut`), the message slot (a refusal only, see
  §15) and `Back to live`: no picker, no `+ Add`, no Record, no findings chip (the run evidence
  lists its own findings).
- **The Stop of a running routine** (SOLUSDEV-326 P8; hardware-onboarding.md, "The Live Bench
  Stop", which gives its timing and its words). While a routine moves a robot that one of this
  bench's sessions observes (the robot itself, or parts of it), a `Stop` button is the last
  control of the header, after `+ Add` and Record, and after `Back to live` in a run view: Stop
  always lands, whatever the bench shows. It is the Hardware page's own control
  (`features/bench/RoutineStop.tsx`) and posts the same reject. Its line "Stop did not reach
  Solus: press it again, or use the Hardware page." is drawn under the header and moves
  nothing. A bench that observes no robot shows no Stop and reads no card.
- **A converted recording** (a recording opened from a file, SOLUSDEV-330 P6, §11a): the status
  chip reads `File · <name>` (`--sw`), beside the findings chip, which counts that recording's own
  findings while it is open (§10). `Back to live` stays.
- **The message slot.** One fixed slot sits inside the header, right of the status chip, one line,
  truncated, with the full text in its live region. Errors and the save lines (Appendix A) appear
  there, so nothing is inserted above the grid and the grid never shifts.
- **The session list, stale** (from P5b, decision 35). When a read of the session list fails
  after a good one with a failure that can pass (no network, a timeout, a rate limit, a 5xx), or
  no read answers for 10 s (two polls), nothing vanishes. A read that hangs is given up after
  10 s, at the first poll after that, and a new one is sent, whose answer wins: a read given up
  is neither a failure nor an answer, and its late answer is ignored. So while reads hang a new
  request goes out every 10 to 15 s. While the list is stale,
  the picker and its label, the status chip, Record and its timer, Data check, Topology, Raw
  channels and every part a session item reaches stay as the last good read gave them, and the
  realtime sockets stay open. The slot reads `Reconnecting · last update 12 s ago` (counted from
  that read, `3 min` past a minute; role `status`, and a screen reader is told the fixed
  `Reconnecting. The bench shows its last update.` instead of the count every second) until the
  next good read, and only with something on the bench. The chip keeps its four words counted
  from that list; `Live` still comes only from fresh data. Nothing else is marked: a part window
  whose frames stop greys by §6 Greyed window. A 401, 403 or 404 keeps nothing (what the server
  no longer allows is not kept on screen), nor does a sign-out, another account or another
  project. Before the first good read nothing is kept, so a page reload while the server is down
  shows the screen as before P5b. A stale list is not a ninth state of §12: any state with items
  can be drawn stale. The Workspace widget's own read of the list is not kept (it shows nothing on
  a failed read).
- **The kept list survives leaving the page** (from P5b round 2). The last good list and the time
  it was read are kept in memory when the person leaves the Live Bench, for this project, account
  and sign-in, one project's list at most. A return to the page starts from it at once: the
  picker and its label, the windows that depend on it (Data check, Topology), and Record with its
  timer when the list showed a recording. If the return's first read fails, the stale line shows,
  counted from the kept read's own time. A return whose first read is simply in flight is not
  stale: the 10 s are counted from the return. Until the return's first good read answers, the
  kept list is shown but is not taken as known now (from P5b round 3): an add posts its start
  (§7), the camera host is told the list was not read (§6 Camera), and the header follows the
  recording from that first good read, so a recording the person stopped just before leaving is
  not said to have ended by itself, Record is not held, and the finding tags are not renumbered.
  While a camera is kept off the page (§6 Camera),
  each good read of that away watch replaces the kept list, so a return starts from the newest
  list. The bench writes the kept list only with a newer good read of its own: never the list it
  started from, never an older list over a newer one. A 401, 403 or 404 (on the page or off it),
  another project, another account, a sign-out and switching the read off drop it; the next visit
  then starts from nothing.

A recording started from the header is named after what it records, because the route requires a
name (`docs/api/bench-runs.md`): the names of the recorded sessions' subjects, as the server named
them, joined the way the picker joins its label and cut at 120 characters. Nothing else is made up:
no title, no date, no counter.

## 4. The picker list

The picker opens a list with one row per item on the bench, each with its status ring and word
(`Connected`, `Not connected`, `Identifying`, `Last seen 2 days ago`, `Unknown, streaming`), from
`features/hardware/partStatus.ts:statusLabel` over the part view's `status`. A part whose data
arrived and then stopped (the ring's freshness: some signal arrived and none is fresh) reads
`Not connected` with a hollow ring where the part view says `connected` or `streaming`; a part
that never sent data keeps the part view's word.

- A robot row with parts in different states reads `5 of 6 connected` with the ring of its worst
  part, and opens to its parts, each with its own word. The parts are listed by name in natural
  order (`servo 2` before `servo 10`, ties by id), as in the add menu.
- Choosing a row scrolls to its window (in the Actuators window it selects that part's tab first,
  then rings the tile).
- Each row has `Take off the bench`.
- A camera part's row, like any part's, scrolls to its window: the Camera window, or its tile in
  the Cameras window when two or more cameras are on the bench (§6, from P5).
- A lidar part's row scrolls to its Lidar window (§6, from P5); neither row carries a "later
  update" line any more.
- An item whose hardware the person can no longer see reads `No longer available`. A `session`
  item whose own session has no open connection (ended however it ended, or listed active with
  its link down) reads `Not connected` with a hollow ring, and so does each of its parts,
  whatever the part views say (another session may carry those parts now); its windows stay,
  greyed (§6).
- A row shows the tags of its part's findings (an addition: the design does not list the picker
  as a tag place): at most three and a `+N` chip (§10).
- A row's name and its `Take off the bench` keep their own width. When the row is too narrow,
  its parts wrap to a second line; the name stays beside its status ring, and a name longer than
  the row less the ring ends in an ellipsis.
- **A `cad` row (from P8).** A CAD node sent with "Show on Live Bench" (§7) has a row of its own,
  named by the CAD node's name from the twin read (`TWIN_COPY.metaUnknown`, `workspace`, until the
  read names it), and `Take off the bench`. Choosing it scrolls to the
  Digital twin window. Taking it off removes only it (its twin root goes; nothing else does).
- **A robot kept as Not connected (from P8).** A robot a "Show on Live Bench" added whose start
  was refused for hardware availability (§7) stays with its row reading `Not connected` and a
  `[Connect]` button (`Button size=sm kind=soft`, a native button named `Connect <robot>`).
  `[Connect]` posts the same start once (no retry loop) and may show the restart confirm (§8) as
  any start does; a second refusal keeps the item and the button. A row whose robot a session
  carries has no button.

## 5. Grid and spans

The grid has six tracks (`.bench-grid`, gap 12, padding 14 16) and lays windows out from one pure
function, `layoutBenchWindows` (Appendix B).

- **The page does not rearrange (ground rule 1).** Every window has a slot time and the windows
  are in slot order, oldest first; the add tile is last. A part window's slot is the time its
  part was added. The Actuators window (two or more actuator parts) takes the earliest of its
  parts' times, so the first actuator's window becomes the group in the same slot. The Digital
  twin window's slot (from P8) is `twin_at`, the time it first appeared (Appendix A): set when the
  twin read first has a root, cleared when it has none; at equal slot time it sorts before part
  windows (the one stated exception to the key tie-break, Appendix B), so a part added in the same
  act as the twin's root comes after it, and a part added earlier stays before it. A part that
  joins later never moves the twin window. One twin window per bench. A derived window (Topology while a link is live, Data check
  while a session is live, Raw channels while a raw channel exists) keeps the time it first
  appeared; the first time it appears it sorts after every other window (Topology, then Data
  check, then Raw channels) and that time is recorded, so it keeps its slot. Adding a part
  therefore puts its window at the end: it never moves or resizes a window in a row that was
  already closed.
- **Base spans:**

  | Window                                       | Base span |
  | -------------------------------------------- | --------- |
  | `imu`, `scalar`, `topology`, `add`           | 2         |
  | `camera`, `lidar`                            | 2         |
  | `twin`, `actuator`, `actuators`, `datacheck` | 3         |
  | `raw`, `cameras`                             | 4         |
  | `run`                                        | 6         |

  From P8 the `scene` kind stays a known kind and is drawn as nothing (a stored bench that holds
  a `scene` item still reads); the twin (`twin`, span 3) replaces it.

- **Packing.** Rows of 6, in order: a window that does not fit closes the row. A closed row with
  `L` tracks left gives one track to each of its base-2 windows in order while `L > 0`, then the
  rest to its last window. The row that holds the add tile is never widened.
  - C3, one sensor with no live link yet: IMU 3, Data check 3, then the add tile on the next row.
  - C4, the same with its link live: the Topology window sits beside the add tile on the second
    row.
- **An empty bench is one button.** A bench that holds no item is one add tile spanning all six
  tracks (state 1). With anything on the bench the add tile has base span 2; a bench whose items
  reach no visible part shows that small add tile, and its items are listed in the picker.
- **Cameras and lidars (from P5).** A camera part has its Camera window (span 2) and a lidar part
  its Lidar window (span 2), placed by the same slot rule as any part window. Two or more camera
  parts on the bench make one Cameras window (span 4, two 2-span bodies side by side), which takes
  the earliest of its parts' times, as the Actuators window does; one camera keeps its own
  window. In a run view the grid holds one `run` window.
- **Container thresholds.** Narrow widths are CSS on the bench column
  (`container: bench / inline-size`), not on the app window: under 720 px a window with
  `data-span="2"` spans 3 and one with `data-span="4"` spans 6; under 560 px every window spans 6.

## 6. Windows

**The frame.** `--sur`, 1 px `--bd`, radius 6. Header 32 px on `--sur2` with the title, the
finding tags and the kind word in mono `--mut`. Body padding 10 12, gap 8. Footer mono 10 px
`--mut` with a top hairline. A part window's footer ends with its link's clock word: `clock ok`
(host-stamped or aligned), `estimating`, `as sent`, or `clock unknown` (a link with no clock); no
link, no word. The Actuators window has no footer (its tiles carry state lines), so it shows no
clock word. During a since-boot or recorded source's first hold (bench-sessions.md §14) nothing
of it is placed or counted yet, so it has no link row: its window reads `no data yet` and its
footer has no clock word. The hold lasts 0.5 to 2 s for a source of 4 packets a second or more;
a slower one reads `no data yet` until the first packet of its brain (its own or another device's
on the same connection) 2 s or more after its first held packet. The 2 s are measured on the
host's monotonic clock. `estimating` shows on a
link that already has a row: after a reset, and after a host suspend or clock step, when the
session re-anchors its axis and a since-boot or recorded source holds again (bench-sessions.md
§14). A window with a finding has an `--err` border and a 1 px outer ring
at 35%.

- **Rates.** A rate shown as a device's rate (a footer, the Identifying body, a Raw channels row)
  is the session link's `rate_hz` (bench-sessions.md §7); with no link rate, no rate is shown.
  The ring's point density is never shown as a rate.
- **Units.** A value is shown in its channel's declared unit when its newest sample's unit
  converts to it; otherwise in the sample's own unit, with no band and no display range under it.
- **The plot's scale.** A plot has one vertical range for its band layer and every trace: the
  display range, else the band widened by a quarter of its width on each side, then widened by
  every point drawn, so a reading outside the band or the range is drawn outside the band and is
  never clipped.

| window                | title                    | kind word                                |
| --------------------- | ------------------------ | ---------------------------------------- |
| actuator, imu, scalar | `name · model`           | `actuator`, `imu`, `sensor`              |
| actuators             | `Actuators · 3`          | `actuators`                              |
| camera, lidar         | `name · model`           | `camera`, `lidar`                        |
| cameras               | `Cameras · 2`            | `cameras`                                |
| topology              | `Topology`               | `links`                                  |
| datacheck             | `Data check`             | `checks`                                 |
| raw                   | `Raw channels · 3`       | `raw`                                    |
| twin (P8)             | `Digital twin · <names>` | the meta `workspace · synced 3 days ago` |
| run (P6)              | `This recording`         | `run`                                    |

A part's window kind is derived from its channels (Appendix B, "The derived window kind"), never
stored and never read from a category, a role or a model name.

### Actuator

The value 22 px/600 tabular; a state line; a signal dropdown; a plot 64 px over the expected band
(8% `--ok` fill, dashed edges; 10% `--err` while an open finding names that channel; no band
layer and no band line when the part has no band; a bound with one edge only is not a band); the
band line, drawn only beside a drawn band; the limits line; the footer
`50 Hz · 0 dropped · via <device headline> · clock ok` (`drops not counted` when the link has no
count).

**State line**, from the checks read and open findings only:

- the open finding's headline (one line, cut with an ellipsis, the full text in its title) when a
  finding names the channel; a unit written out after a number is drawn as its symbol
  (`42.1 degC` reads `42.1 °C`, `20 deg` reads `20°`);
- `position · in range` only when the part's checks list a `limit` or `warn` reference for that
  quantity with `judged` true (a server rule compares the reading with that bound,
  bench-sessions.md §8), no unmet row names the channel, the channel is not among the checks'
  dropped ones, its data is fresh, and the findings read is ready (not pending, not failed);
- `position · not checked yet` when it is live but that is not (yet) so; today only a position
  limit and a current limit can be judged, so a voltage, torque, measured velocity or
  temperature limit reads `not checked yet`;
- `position · last data 4 s ago` when the part is greyed;
- `position · no data yet` when nothing ever arrived;
- `position · no limit set` when the part view has no limit for the quantity.

**Signal dropdown.** Options are quantities in sentence case (`Position`, `Current`,
`Temperature`, `Voltage`, `Load`); two signals that would share a word keep their channel names.
A `commanded_<q>` signal is not an option: it is drawn with `<q>` as a second trace in `--mut`
under the `--sw` trace, in the unit of the `--sw` trace. A commanded series whose samples state
no unit is in the declared unit. A commanded series whose unit does not convert to the `--sw`
trace's is not drawn: two units never share one scale.

**Source words**, two forms:

| source       | band line                                | limits line                       |
| ------------ | ---------------------------------------- | --------------------------------- |
| `config`     | `expected band from your config`         | `Source: your config.`            |
| `definition` | `expected band from the datasheet`       | `Source: datasheet.`              |
| `scene`      | `expected band from the scene model`     | `Source: scene model.`            |
| `sim`        | `expected band from the simulation`      | `Source: simulation.`             |
| `measured`   | `expected band from a recorded baseline` | `Source: recorded baseline.`      |
| `learned`    | `expected band from earlier sessions`    | `Source: earlier sessions.`       |
| `derived`    | `expected band derived from the limit`   | `Source: derived from the limit.` |

**Limits line.** `Limits -90° to 90°, rated current 1.2 A. Source: datasheet.` when every limit
has one source; with different sources each is named in place:
`Limits -90° to 90° (your config), rated current 1.2 A (datasheet).` The phrase per quantity:
position `Limits a to b`; current `rated current X`; temperature `rated temperature X`; voltage
`rated voltage a to b`; any other `<quantity> limit a to b`. The order is fixed: the position
limits first, then current, voltage, temperature, then the rest by name. The line starts with a
capital, so with no position limit it reads `Rated current 1.2 A. Source: datasheet.` Units are
symbols, as the values write them (`°`, `°/s`, `°C`).

### Actuators

Title `Actuators · 3`. Tabs `Arm · 3` only when there are two or more groups; the group of parts
with no sub-assembly is `Other · N`. One signal select for the whole window (the same quantities;
it applies to every tile that has the signal). Three-column tiles on `--bg`: the name in mono,
the value, a small plot, a one-line state line with the full text in its title. A tile whose part
has no signal of the picked quantity shows its name and tags only; a declared channel with no
data still reads `no data yet`. A tile with a finding has an `--err` border, an 8% tint, a red
value and the tag.

### IMU

Up to four values and overlaid plots (`--sw`, `--ok`, `--warn`, `--acc`) for the picked choice;
one select listing the groups the part has, in the order `Orientation`, `Quaternion` (only beside
an Euler orientation; a quaternion alone is the `Orientation` group), `Acceleration`,
`Rotation rate`, then each other signal of the part as a single choice by its label (an addition:
more data from the same part is a dropdown in its window). A group shows up to four signals, so
a quaternion shows its four components; a signal past four is a single choice. Every signal the
part sends can be shown. A rates line `rates 0.4 · 0.1 · 0.0 °/s` when the orientation group is
shown and the part streams three rotation rates; the footer `100 Hz · 0 dropped · clock ok`.

### Scalar

A plot with a signal dropdown. A part whose config lists no signal and that streams none reads
`This part lists no signals in its config yet.`

### Camera

From P5. A part with a channel of display `video` (Appendix B) on this computer: title
`name · model`, kind word `camera`, span 2. The camera is opened by the app's main window only
(the permission, local-connections.md); live video plays here and never leaves the app unless a
run records the session (bench-sessions.md §15).

- **Body.** A 150 px video area. Live, a muted inline `<video>` plays the camera's own track; the
  track label sits bottom-left in mono.
- **The "SOL is watching" chip (P7, C5: wrist_cam).** Top right of the video area
  (`features/bench/looks/LookChip.tsx`, mounted in the camera body, so the Cameras window's tiles
  carry it too): `--acc` text and border, radius 3, mono 10.5 px. It reads `SOL is watching`
  while a look reads this camera, and `Watching · 0:42` (the seconds left, `m:ss`) while a
  `bench.watch` burst reads it; it is hidden otherwise. Its `title` is
  `SOL looked 3 of 40 times · 5 model calls` (`BENCH_COPY.look.tooltip`) and, when the session's
  looks carry a note, that note's words after a `·` (Appendix B, "Fixed copy"). Its state comes
  from the session list the bench already reads every 5 s (the session's `looks` and
  `model_calls`, bench-sessions.md §7, its owner only), through one small store, so there is no
  second poll: a look shorter than the poll may not show. A pulse uses `sol-pulse`, with a
  reduced-motion block. Fixed copy only; never a model word. Live, a still leaves the app only
  in answer to a look's request (bench-sessions.md §15.3, "Stills for SOL").
- **The part's own camera (P5C).** A camera part that onboarding created carries its own device key
  `uvc:<binding>`: the binding is the camera's serial number when that serial was unique among the
  cameras present at onboarding, else `port-<USB port path>`. Only the part's own key binds (the
  first of its part view's `device_keys`); an alias a recording wrote never chooses a camera. While
  the bench page is shown, the app asks its main process which of this computer's cameras answer the
  bench's bindings (local-connections.md, "This computer's camera list") and lists Chromium's video
  inputs. A serial binding is answered by the camera with that serial; a port binding by the camera
  in that USB port. The input that is this camera is the one whose label (first line, control
  characters dropped, trimmed, every whitespace run one space) equals the camera's `<name>
(<vid>:<pid>)` compared the same way, and only when it is the one camera present with that label;
  anything else is never a guess. The window reads, by what was found (`BENCH_COPY.camera`, Appendix
  B):

  - Looking: before the first answer, `Looking for this part's camera`; no prompt, no video.
  - Found by its serial: one camera answers, it is the only camera here with its label, and one
    input carries that label. The camera opens with nobody choosing; under the video `This part's
camera, found by its serial number, in USB port 3-2.1.` and no `Change camera`. A remembered
    pick never overrides it (the pick is kept, not used).
  - In its USB port: a port names a USB port, not a camera, and onboarding stores no computer, so
    nothing opens until the person confirms the camera in that port, once on this computer: `This
part is the camera in USB port 3-2.1. Desk Cam (1a2b:3c4d) is in that port now. Use it if it is
the same camera.` with `Use this camera`. The confirmation is kept as P5's pick (the device and
    its label); then the video plays with `This part is the camera in USB port 3-2.1. It has no
serial number of its own, so keep it in that port.` and `Change camera` (which forgets it). A
    replug that gives the camera a new device, or another camera in that port (another label), asks
    again.
  - Not plugged in: no camera answers. `This part's camera is not plugged into this computer.`, or
    for a part found by its port
    `This part is the camera in USB port 3-2.1, and no camera is plugged in there. Plug it back into that port.`,
    and a bare `Look again` button that asks again at once. Nothing opens and no other camera can be
    picked for the part (another camera would be recorded as this part).
  - Identical cameras: one camera answers but more than one input carries its label. Solus cannot
    see which input sits in which port, so the person picks among those inputs only:
    `More than one camera here has this camera's name, and Solus cannot tell which one is in USB port 3-2.1. Pick the one in that port.`
    After the pick, under the video:
    `Picked by you: Twin (1234:5678). This part is the camera in USB port 3-2.1; Solus cannot check which of the identical cameras you picked.`
    and `Change camera`. Solus does not check the pick.
  - A shared serial: two or more cameras answer one serial.
    `More than one camera here has this part's serial number, so Solus cannot tell which one it is. Pick it; onboarding them again ties each to its USB port.`
    and the prompt lists the inputs carrying those cameras' labels (every input when none does);
    after the pick, P5's `Picked by you: …` line and `Change camera`.
  - Cannot tell: the part's key is not a binding Solus reads (a slash or a space), the part is past
    the first 32 bindings of the bench, one camera answers two parts, the camera's label cannot be
    read, no input carries it, or another camera here has the same label while only one input
    carries it (for example while a camera is being unplugged). `Solus cannot tell which camera on
this computer is this part's. Pick it yourself.` above P5's prompt; after a pick, P5's picked
    body unchanged.
  - No ports: this computer does not say which port a camera is in (macOS, Windows, or the list
    could not be read). `This computer does not say which USB port a camera is in. Pick the camera yourself.`
    above P5's prompt; after a pick, P5's picked body unchanged.
  - Untied: a part with no `uvc:` key of its own (the P5 fixture's `usb:` key) works as P5 exactly.

  Every prompt leaves out every input another camera part streams (opening or live) or is about to
  open, earlier or later in the camera host's order, and a label that repeats among its choices is
  numbered in list order (`Twin (1234:5678) · 1`, `Twin (1234:5678) · 2`). One camera never streams
  as two parts: a serial or port tie always wins over a pick, and between two parts that picked one
  camera the part already streaming it keeps it (when both decide at once, the part earlier in the
  camera host's order), while the other asks; nothing flips on a later render. When a part lets go
  of its camera (Change camera, taken off the bench, a serial tie that turns absent), only the
  earliest part waiting with a pick of it takes it (a part whose capture ended or failed on it is
  not waiting); the others keep asking. A part whose capture ended or failed no longer holds a
  camera it picked (a serial or port tie still names its own camera, whatever its capture did),
  wherever it sits in that order: another part with a pick of it takes it, once. The ended part
  stays on that camera and keeps saying so (`The camera stopped. Check that it is still connected,
  then take it off the bench and add it again.`, or `Solus could not open the camera. Another app
  may be using it.` when it never opened). While it stays on that camera it never reopens it by
  itself, and it is not waiting, so it does not take the camera back when another part lets go of
  it. A part that a serial or port tie moved off its camera asks again and waits like any other part
  with a pick, so it takes that camera when the tie lets go (if it is then the earliest part waiting
  for it). `Change camera` forgets its pick so the person can choose again; a camera another part
  streams is not offered. While another camera part's tie is still being looked up (on opening the
  page, at app start, after the bindings change), a part with no camera open yet waits: its
  remembered pick opens only after that answer comes (found, absent, cannot tell or unknown), or
  after 5 seconds if no answer comes. A part already streaming keeps its camera through the look-up.
  A tie that turns to not plugged in closes the capture as `Change camera` does; a device change
  that keeps the same device changes nothing; on a device change the app looks again at once and
  once more 750 ms later. Ties are read only while the bench page is shown; off the page the last
  ties hold (decision 32 unchanged: a kept camera is never reopened off the page). A camera opens
  only for a camera part on the bench with the page shown (decision 24: opening the camera window is
  the consent, and the window shows it is on). The USB port is shown in these window lines only; no
  serial number is shown on the bench. Nothing here puts a serial number or a USB port path into a
  data event, a log line, a model prompt or a tool result, and no data event is written for a tie
  (it is decided on this computer and stores nothing on the server). The part's device key keeps
  flowing only where a device key already flows (local-connections.md). The Cameras window's tiles
  show the same lines. With several camera parts on the bench each part opens its camera only once
  the parts before it have decided theirs (one render later, before paint), and a tie that names a
  camera takes it from every other part in the same render, so two parts never open one camera even
  for a moment. A part that has decided keeps its camera while a part inserted before it, or back on
  the page before it, decides: nothing restarts.

- **No pick yet.** When no tie names the camera (untied, cannot tell, no ports, identical cameras,
  a shared serial; above), nothing is guessed: a camera part with no pick shows the pick prompt
  `Pick the camera on this computer`, a select of this computer's video inputs, and
  `Use this camera`. With no video input it reads `No camera is connected to this computer.`
- **Picked.** When the pick stands in for a tie (untied, cannot tell, no ports, a shared serial;
  identical cameras read their own line, above), under the video: `Picked by you: <label>. Two cameras of the same model can swap after you replug them.`
  and a bare `Change camera` button. The pick is kept on this computer per person, project and
  part (Appendix B). With no signed-in email the camera host holds it in memory while its capture
  runs; a camera stopped by leaving the page loses it. The part itself stays on the bench, so the
  prompt asks again on return.
- **The capture's lifetime.** The capture is not the window's. The app shell runs one capture per
  camera part on the bench (`CameraStreamHost`, mounted once by the shell, outside the screen
  switch); the bench screen hands it the bench's camera parts and sessions while it is shown, and
  the window only shows it. Opening a session view, Replay, or a second camera joining the bench
  (one Camera window becoming the Cameras window, and back) never stops the camera, never closes
  its link and never opens it again. The capture stops when the part leaves the bench (stopping
  its session stays with the take-off rule, §9). Leaving the Live Bench page (decision 32):

  - A camera whose own session is recording keeps running when the page is left, and keeps
    sending its measures (and its video while the recording is full rate). "Recording" at that
    moment is the last read list's `recording` on the camera's session, the media socket's
    `record`, or a Record of this bench whose start the list does not show yet. The camera must
    be opening or live and its link must exist and not be closed for good by the server (`closed`
    after its session ended, or `failed`; a link that is reconnecting counts as one that
    exists); any other camera stops as before: the session
    stays open, its measures show a gap, and a run that records meanwhile gets no video from it.
    The camera's session is the one the list names for it, else the one its link streams on:
    while the list is stale (§3), or not read yet after a return, the list names only this
    screen's own young starts, and leaving then keeps a recorded camera all the same.
  - Off the page the session list is read every 5 s while a camera is kept. A kept camera stops
    when one of these holds, each with its bound:
    (a) a good read no longer shows its session active and recording (that session's cameras),
    at that read;
    (b) its own media socket said `record on` (while the page was shown, or since) and, open, has
    said `record off` for 2.5 s (that camera only). A direct turn from one run to the next
    (`record off`, then `record on` a moment later) stops nothing, and nor does a socket that
    drops `record` because it is reconnecting;
    (c) the read is refused for good (`401`, `403` or `404`): every kept camera, at once;
    (d) for 2 minutes there was no good read and its own socket was not open: it captures for
    nothing;
    (e) its own socket has been open 10 s since it was first seen open off the page and never
    said `record on`: the server tells every open camera socket of a recorded session within a
    poll, so nothing records this camera;
    (f) the server closed its socket for good (`closed` or `failed`): at once.
    So every camera that is on has a bound; one whose open socket says `record on` stays while it
    says so, unless a good read no longer shows its session active and recording (a). The app
    looks again when a 2.5 s or 10 s bound is up, not only at the next read.
    A stop by (a), (b), (d), (e) or (f) closes the link `1000` and the part rests: the recording
    ended, or the server said it does not record this camera (after (d) and (f) there is no open
    socket to close). A stop by (c) is not the person's act and not the recording's end: it
    closes the link `4000`, reason `capture ended`, as a camera that stopped delivering frames
    does, so the session raises `stream_gap` for it and the run shows that the camera stopped.
    A read that fails otherwise (no network, a timeout, a rate limit, a 5xx) stops nothing by
    itself. A kept camera that ends by itself closes with `4000` as on the page and stays as it
    is, so its window reads `The camera stopped. …` on return; it no longer counts as on, and
    no rule above stops it.
  - Back on the page nothing opens again: the window shows the same stream. Until the bench has
    read its parts the kept cameras stay and nothing else starts. Until it has read the session
    list, leaving again keeps the cameras that were kept.
  - One camera's capture that fails to draw stops that camera only; the others go on. That
    camera's link closes `4000`, reason `capture ended`, on the page and off it: the failure is
    not the person's act and not the recording's end, so the session raises `stream_gap` for it.
    The camera host failing to draw stops every camera it ran, each closed the same way. The
    bench's next visit (a return to the page) starts that camera again, and the camera host if it
    failed to draw; a camera that is running then is not opened again. A failure first seen as
    the bench comes back waits for the visit after that. Another project, account or sign-in
    starts the cameras clean.
  - A project change, another account and sign-out stop every camera, even while recording.
  - While a kept camera is opening or live and the bench page does not show it (another page, or
    the bench before it has read its parts), the rail's Live Bench item carries its small dot
    (the rail's existing badge tone; it reads "on", not an error) titled
    `1 camera on: its session is recording` (`2 cameras on: their sessions are recording`). The
    dot and its count follow every stop above. There is no stop control off the page: the person
    returns to the bench to stop.
  - A recording started while the person is on another page opens no camera: a camera opens only
    from the bench page's windows (decision 24). A page reload ends every capture, as before; a
    recording that goes on after it gets no video, and nothing restarts the camera off the page.
    A recording that ends while the person is away is not announced on return.

  A session that starts or ends while the camera plays only attaches or closes the link; the
  camera stays open. A link closed on purpose (the part leaves the bench, the page is left while
  its session is not recording, a kept camera stops off the page by (a), (b), (d), (e) or (f)
  above, the session ends, or a new stream replaces it) closes with `1000`; a kept camera stopped
  by (c), or a camera whose capture failed to draw, closes with `4000`. A failed read of the session list closes nothing: until a read succeeds, the
  camera keeps the session the last successful read gave it. This holds also when this screen's
  own start or stop is laid over the unread list: a camera that start names attaches at once,
  every other camera keeps its session. The list kept on screen while stale (§3), or kept from
  the last visit and not read since the return, is not a read for the camera: the host reads what
  is known now (`known`, §7), the newest good read with this screen's own entries over it, or
  those entries alone while the list is stale or not read since the return. Only a successful
  read that shows its session ended, or no longer carrying the part, closes the link.

- **The camera stopped.** When a capture that had been delivering frames ends (the track ends,
  or its frame reader is done or fails), the window reads
  `The camera stopped. Check that it is still connected, then take it off the bench and add it again.`
  and the link closes with `4000`, reason `capture ended`, so the server treats it as a fault,
  not a stop (bench-sessions.md §15.3).
- **Opening.** `Opening the camera` while the camera opens; when it cannot, or it ends before its
  first frame: `Solus could not open the camera. Another app may be using it.`
- **The measures.** Under the video, a value row and a signal dropdown of the part's measures
  (frame rate, brightness, scene change, frame signature; decision 2: more data from the same
  part is a dropdown). No plot at span 2.
- **Footer.** `15 fps · 640 x 360 · 0.2 s behind` (fps, width and height from the track, how far
  behind the newest frame is; a part it does not know is left out), then the frame's own rules
  win as for every window: `last data 4 s ago` when frames stop (its freshness comes from frame
  arrival, not the ring: a camera part may stream no number), and the recording's footer under
  Replay. A capture that ended or failed shows no live figures: it reads `last data N s ago` at
  once, or `no data yet` when no frame came.
- **The link to Solus.** The capture (the camera host, not the window: the window only displays)
  sends the camera's measures, and its video while a run records, to the person's own camera
  session (`local_media`); with no such session yet (it is still starting, or
  only someone else's session carries the camera) the video plays and nothing is sent. While the
  app reconnects to the local API: `Reconnecting this camera to Solus.` When the link failed for
  good: `This camera is not reaching Solus. Take it off the bench and add it again.` (the local
  video keeps playing; nothing reaches Solus). When the encoder stops while recording:
  `Video is not being recorded: the encoder stopped. The measures go on.` The first second of a
  capture, and of each new stream, sends no frame rate (it is not measured yet). A wall clock that
  steps back more than 4 s starts a new stream (a new stream row; its video starts on a key
  frame) rather than send times ahead of the server's clock.
- **Set limits.** The Set limits button (below) shows only while the part's checks list a missing
  measure limit.
- **Findings.** A finding on the part rings the window, as every window. A frozen picture is
  `sensor_frozen`; a dark, too bright, or too slow picture is `sensor_out_of_range`
  (findings.md §5).
- **Replay.** Under a recording the window draws the recorded video instead (§11a): the window
  opens no camera, and there is no pick prompt and no `Change camera`. The live capture of this
  computer's camera keeps running meanwhile, unseen.
- **A converted recording (P6).** A mapped camera part's window plays the recording's pictures or
  H.264 at the playhead (§11a); its track label reads `recorded video · from <topic>` (the topic
  as text). An unmapped camera channel has no window: it is a Raw channels row.
- **Live from a robot computer (P10).** A mapped camera part of a robot computer's link (its
  stream row, bench-sessions.md §15.2) draws on a canvas: the app opens the stream's own socket
  (bench-sessions.md §17.12, R5), decodes it with WebCodecs (the row's codec, `avc1.` + 6 hex or
  `vp8`) and keeps only the newest frame; after a lost unit it waits for the next key unit (at
  most 1 s of frozen picture). There is no pick prompt and no `Change camera`. Footer:
  `{fps} fps · {width} x {height} · {encoder} on {computer}` (`ROBOT_LINK_COPY.camera`, Appendix B;
  the encoder word as in Topology). A computer with no video encoder streams numbers only, and the
  body reads `No video encoder on {computer}; numbers only`. The row's fps and size are the
  robot's measured ones (video units a second, the size encoded), not the asked 1280 x 720 at 30.

### Cameras

From P5. Two or more camera parts on the bench make one window: title `Cameras · 2`, kind word
`cameras`, span 4. A 2-up grid of camera bodies (each as in Camera, with its own pick, label and
tags), two to a row, up to four rows. One camera keeps its own window (ruling 6). A tile shows
its part's capture as the Camera window does; regrouping keeps every capture (Camera, "The
capture's lifetime"). Each tile carries its own "SOL is watching" chip (Camera, P7).

### Lidar

From P5. A part with a channel of display `scan` or `points`: title `name · model`, kind word
`lidar`, span 2. P5 gives it no scan source in the app, so the body reads
`No scan yet. Scans arrive from recordings and robot topics.` (recorded scans arrive in P6, robot
topics in P10).

- A scan is drawn on a 2D canvas: points in `--ok` on `--bg`.
- A point cloud is drawn in a 3D viewer built like the scene window's; when this computer cannot
  draw it: `This computer cannot draw the point cloud.`
- The line `closest object 0.4 m` and a trace read the part's `closest_range` signal from the
  ring, as a scalar window reads its signal.
- Footer: `10 Hz · 360 points` once a scan arrived, else the ordinary footer.
- The Set limits button shows as in Camera.
- **A converted recording (P6).** A mapped lidar part's window draws the recorded scan (or cloud)
  at the playhead (§11a), read through the scans route (bench-runs.md "A run's files"); its
  `closest_range` trace is the recording's. Until a recorded scan is at the playhead the body reads
  `No scan at the playhead yet.`; the `closest object` line still reads the ring.
- **Live from a robot computer (P10).** A mapped lidar part of a robot computer's link draws its
  live scans (a 2D canvas) or clouds (the 3D viewer), read from the stream's own socket
  (bench-sessions.md §17.12, R5), with the `closest object` line and the closest-range trace from
  the ring as above.

### Set limits

From P5. In a camera or lidar window, while the part's checks list an unmet `<quantity>.limit` of
`sensor_out_of_range` (Data check's "Cannot be checked yet"): a bare `Set limits` button. It opens
one number field for each missing key, labelled `Lowest frame rate (Hz)`, `Darkest picture (%)`,
`Brightest picture (%)`, `Closest object (m)`, with `Save` and `Cancel`. Only a finite number is
sent; an empty field is not. Save writes the key into the part's config through the Hardware
config route (onboarding's, with If-Match, provenance `user`; hardware-config.md "Measure limits")
and reads `Saved. The checks use it now.`; when the config changed meanwhile (409 or 412):
`The part's settings changed meanwhile. Open them again.`; any other failure:
`The limit could not be saved.` No card is made (decision 25).

### Scene

Retired in P8: a robot with no CAD links draws its scene model as its twin (§6 Digital twin).
A stored `scene` item still reads and is drawn as nothing.

### Digital twin

From P8 (`features/bench/twin/TwinWindow.tsx`, span 3, one per bench). It draws the CAD nodes
sent with "Show on Live Bench" (`cad` items, §7), and on its own the CAD nodes that bench parts
are linked to; a robot whose parts have no CAD link draws its scene model. It is read from the
twin route (bench-scene.md "The twin"), once when the roots or the parts on the bench change (no
poll), and it makes no connector call: nothing on the bench fetches CAD.

```
| Digital twin · Arm assembly                  workspace · synced 3 days ago |
| [Whole robot] [Arm] [Base]                                                 |
|                                                                            |
|            (3D: bodies, the ghost, F tags at joints)                       |
|                                                                            |
| ● live  ● design only  ● finding  ┄ expected pose                         |
| gripper: design only · elbow: last data 4 s ago                            |
| From your workspace · no CAD API calls from here                           |
```

- **Title** `Digital twin · <names>`, the roots' names joined `a`, `a and b`, `a, b and c`
  (`Digital twin · Arm assembly and Gripper`). **Meta** `workspace · synced 3 days ago` (the
  newest sync of the bodies' sources, `synced_at`), `workspace` when unknown. No version is shown
  (§17).
- **Footer** `From your workspace · no CAD API calls from here`; in a recorded session
  `Driven by the recording` (§11a V16). A recorded session whose run has no pin draws today's
  twin with `Geometry is today's; this run has no pinned geometry.`
- **States, highest first**, each body one state:

  1. **finding** (`--err`): a finding in the header chip's set (§10) has the body's linked bench
     part among its subjects. A robot-level finding with no part subject outlines the twin's root,
     not a body. The F tag sits at the body's joint, uses the bench's tag scope (Appendix B), and
     a click jumps as any tag does; hovering lights its other places.
  2. **live** (`--sw`): the linked part is on the bench; its latest point under 10 s old. When it
     stops streaming the body keeps the live colour, dimmed, at its last pose, labelled
     `elbow: last data 4 s ago`. It never turns grey.
  3. **design only** (grey): no linked part on the bench, labelled `gripper: design only`. A part
     linked but not on the bench reads `wrist: not on the bench`. A part the viewer may not see
     reads `design only`, never its name.

  Finding over live over design only. The states come from the bench's own data (the ring, the
  chip's findings); the server answers only links, bindings and meshes.

- **The ghost** (expected pose): a translucent copy of the joint's moving subtree with a dashed
  `--tx` 55 % outline, drawn in addition to the body's state, never instead, only when there is a
  commanded position: a live or recorded `<role>.commanded_position` channel on the part, through
  the same unit and zero. The part's own telemetry must carry that channel (its firmware, or a
  mapped topic of a recording): no driver and no routine of Solus publishes one today, so on the
  parts onboarded so far no ghost shows. Without one there is no ghost and no legend row. Not built:
  a ghost from a simulation's expectation in a replay (no expected pose is stored against a
  recording; a comparison with a simulated run compares measures, not poses) and a ghost from a
  routine's goal positions (a routine does not publish them as a channel).
- **Legend** only for the states present: `live`, `design only`, `finding`, `expected pose`.
- **Focus chips** only with two groups or more (the same groups as the Actuators tabs): the root
  (`Whole robot` for a robot root) and each group. A chip frames the camera on it and dims the
  other bodies; the choice is per viewer (local storage, in a try). Under reduced motion the camera
  jumps.
- **The outline box.** A body with no ready mesh is drawn as an outline box of its size, with its
  reason: `No stored geometry for this revision. Sync this node in the Workspace.`, `Too large to
draw here (over 8 MiB).`, `Too detailed to draw here.`, `Its stored geometry could not be read.`,
  `Preparing geometry` (a true state, no spinner), `The CAD connection was revoked.`, `Geometry
cannot be made on this server.`, `Past the 128 bodies or 50,000 triangles a twin draws, or the 128
parts one CAD element gives.`, `This body is no longer in your workspace.` A body with no size in
  the synced copy is drawn as nothing and listed with `This body has no size in the synced copy.`
  The bench asks for the missing meshes once per read (`POST .../bench/twin/meshes`) for bodies with
  no mesh and no refusal reason; while the team's queue is busy, `Geometry is being prepared for
your team; it will come.` shows. While anything is on its way (meshes the bench has just asked for
  and the server queued, a body showing `Preparing geometry`, or the team's queue being busy) the
  bench reads the twin again by itself every 5 s, at most 24 times (two minutes) for the same roots
  and parts (`TWIN_PREPARE_REREAD_MS`, `TWIN_PREPARE_REREADS`), and draws each body's geometry as
  soon as a read finds it ready; a read that fails keeps the last twin and counts. After the 24 the
  words stay until the next read: a change of the bench's roots or parts, a joint-zero save, or
  reopening the bench. A mesh request refused for any reason other than the team's queue starts no
  such reads. A recorded session's pinned twin is never read again: its geometry is what the run
  pinned. A re-read is the twin's ordinary read: no CAD API call is made from here.
- **A linked part moves its body's joint** (bench-scene.md "Bindings"). Labels on a bound body:
  `direction from the CAD's mate order` (the joint came from the CAD's mates, not a generated
  joint), `zero not confirmed` (no `twin_zero`), `zero out of range`, `no limits`. A body that
  binds nothing is drawn unmoved with its reason: `joint frame not in the synced CAD`,
  `two joints move this body`, `no position signal`, `two position signals`,
  `two parts drive this joint`, `linked to two CAD nodes`. A position whose unit is not an angle
  or a length (`%`, `tick`) places nothing and reads `position in %: not an angle or a length`.
- **The joint zero.** On a bound body, the form `Joint zero` with the line `The angle or length the
joint reads when the part reports 0.`, the unit `°` (revolute) or `mm` (prismatic), the box `Turns
the other way (mounted reversed)`, `Save zero` and `Clear` (shown once a key is set). It writes
  the part's calibration keys (hardware-config.md "Joint zero (SOLUSDEV-330 P8)": `twin_zero`, and
  `twin_direction` for a part mounted reversed) through the Hardware config route with If-Match,
  provenance `{by: user}`; no card is made. A value out of bounds is refused before any request and
  reads `zero out of range`. A config that changed under the form (409 or 412) is read again with
  the entry kept and reads `The part's settings changed meanwhile. Save again.`; any other refusal
  reads `The zero could not be saved.` A part whose calibration is kept in its repo shows `This
part's calibration is kept in its repo.` and no Save. After a save the twin is read again.
- **A broken link**: `Link broken after sync: <name> is no longer in the CAD` (the part view's
  `cad_link`, bench-sessions.md §13).
- **A scene-model root** mounts the existing scene panel with `MappingReview` and its stored
  bindings, as the Scene window did; its bound devices still reach the one realtime source
  (Appendix B).
- **A `cad` item's robot is not added** (the twin alone): its linked parts that are on the bench go
  live, the rest stay design only.
- **The source-changed badge** (P8b). When any body's CAD node is in a marked unit (the sync
  marks, `GET /sources/sync-marks`, api/workspace.md "Sync per node (SOLUSDEV-330 P8)"), the
  window shows the badge `Source changed · sync in Workspace` (`TWIN_COPY.sourceChanged`) with a
  `--warn` outline. A unit whose policy is `nothing` gives no badge. The badge only tells: the
  bench never syncs; the person syncs the node in the Workspace (workspace.md §Sync section). A mark is
  announced by a `graph.changed` frame of zero counts, so no poll is needed; the badge goes when
  the unit syncs.
- Names are drawn as text.

### Topology

Rows grouped by whose computer carries the link. A row whose `label` is set sits under that
label: the host computer the graph names for a host-stamped link (bench-sessions.md §7). Every
other row sits under `This computer` (the person's own real sessions), `A teammate's computer`
(others') or `Simulator` (sim sessions). Labelled groups come first, in row order. Each row: a
dot, the name 12/600 (the device headline when this person's machine knows it, else the device
ref in mono, else the link's source: an unresolved device's own row has no device ref), the mono
health `serial · 50 Hz · 0 dropped · 2 ms delay` (the carrier word is left out when the link has
none; `0.2% lost` instead of the count when `lost_pct` is at least 0.1; `drops not counted` for a
null count; the delay only when the link has `delay_ms`: `<1 ms delay` between -1 and 1 ms,
`2 ms delay` under 1000 ms, `1.2 s delay` from 1000 ms). The server's delay is signed (the
transport delay plus the device's clock skew, bench-sessions.md §7), so a `delay_ms` at or below
-1 reads `clock ahead 298 ms` (`clock ahead 1.2 s` from 1000 ms): the device's clock runs ahead of
this computer's. That is only for a link whose clock state is not `host` (`as_sent`, `aligned`,
`estimating`, or no clock). On a `host` link this computer stamps both times, so any delay below
1 ms, negative ones included, reads `<1 ms delay`: a negative value there is the axis and the wall
clock disagreeing by under 1 s, not a device clock, as a `host` link takes no delay sample from a
stamp more than 1 s off its arrival, such as packets stamped before a host step and read after it
(bench-sessions.md §14). Every link that carries exactly one part is drawn as
its chain, starting with the group's label: `This computer › <device> › <part>`. A stale link
reads `last data 4 s ago`.

**A camera's row (from P5).** A camera's link (carrier `local`, bench-sessions.md §7) sits under
`This computer`; its carrier word is `this computer`, so its health reads
`this computer · 5 Hz · 0 dropped` (the measure packets' rate and drops, as for any link). It is
named by its raw device key in mono (a camera link is no board, so there is no device headline),
with the part's chain line under it as for any link.

**A robot computer (from P10).** A robot computer's link (bench-sessions.md §7 and §17) is one
row per computer, every channel of it counted together, under that computer's label (its `ssh.host`
label). Its health is one line, `ROBOT_LINK_COPY.topology` (Appendix B):
`{computer}: {carrier} {rate} Hz · {lost}% lost` (`{lost}` from the rows' drop counts, else the
server's `lost_pct`; `· drops not counted` in its place when neither is known), the carrier `UDP`
or `SSH` (read live, so a fallback shows while the session runs), then the fallback suffix when `fallback_reason` is set:
`· UDP did not arrive` (`udp_silent`), `· UDP stopped arriving` (`udp_stopped`), `· SSH only`
(`ssh_only`), `· SSH only: no cipher on this computer` (`no_cipher`); then `· {n} late` and
`· {n} refused` only when not 0; then the delay as for any link. Example:
`Jetson Orin: UDP 200 Hz · 0.1% lost · 4 ms delay`. Under it, when the computer streams video,
the video line `video: {encoder words}` (`hardware H.264`, `x264 (software)`, `VP8 (software)`)
with each stream's `· {n}% CPU on the robot`. A row's `error` (one of `LINK_ERRORS`, Appendix B;
anything else is not shown) reads under it. A CAN interface behind the computer counts in the
computer's row (the link folds it); a serial device behind it, read through the relay, has its own
row named `<brain name> (through <computer>)` with the carrier `SSH`. The clocks line
reads `aligned` for a robot computer's row (its clock is the link's measured offset,
bench-sessions.md §14).

**The clocks line**, one per group, after its rows: `Clocks: <word>`. The word is `estimating`
when a row of the group is estimating, else `as sent` when one is `as_sent`, else `aligned` when
every row with a clock is `host` or `aligned`; it is `unknown` when no row has a clock. Then, only
when they apply: `<n> since boot` and `<n> recorded` (the rows whose state is `estimating` or
`aligned`, by basis); for a group with exactly one such row whose `offset_ms` is set,
`zero at 14:02:11` (the local time its clock read zero) for a since-boot one or
`offset +25 d 3 h` for a recorded one, and its jitter `±0.4 ms` when set; the group's summed
`1 wrap` / `2 wraps` and `1 reset` / `2 resets` when not zero. Example:
`Clocks: aligned · 1 since boot · zero at 14:02:11 · ±0.4 ms · 1 wrap · 1 reset`. A since-boot
or recorded source in its first hold has no row yet, so Topology lists no row for it and its
clock is in no clocks line until the hold settles; a row reads `estimating` only after a reset or
after a host suspend or clock step (the footer rule above).

### Data check

Chips with three looks:

- **met** (`--ok`): `Rate steady`, `No drops`, `Units known`;
- **not checked** (dashed `--mut`): `Rate not checked`, `Drops not counted`, `No reference yet`;
- **a problem** (`--err` on an 8% tint): `3 dropped`, `Unit missing on 2 signals`, or the
  finding's tag when an open finding of that rule exists; never a full headline in a chip.

`Rate steady` only when a live part's checks hold a `rate` reference, no unmet row of
`rate_drift` or `stream_gap` exists, no open finding of those rules exists and the findings read
is ready; otherwise `Rate not checked`. The window speaks about the bench's own parts only. The
sentence
`There is no expected value to compare against. A datasheet or a first recorded session would give one.`
shows when no assessed part on the bench has a reference;
`Nothing has arrived yet, so nothing can be checked.` while no part on the bench has been
assessed, and `The checks could not be read.` in its place when, besides, a live session holds
no checks because its latest checks read failed. Under `Cannot be checked yet` both modes list
every unmet need: Guide the need's own sentence, Expert the terse form `rate_drift · no expected rate` (rule and the missing
input). A name the server marks with paired backticks is drawn as plain text, with no backtick.

The server leaves out of a part's check the rules that cannot apply to it (it has no channel of
any quantity they read) and counts them in the part's `set_aside` (bench-sessions.md §8;
decision 33): their needs are in no list here, on any kind of part. The window says so in at most
one quiet line under the list (the muted `bench-check__line`), in both modes, also when nothing is
unmet, and only once the bench's parts were assessed: `Actuator checks don't apply to cameras.`
when a camera part on the bench has `set_aside` above 0; else
`Actuator checks don't apply to lidars.` when a lidar part has; no line for any other kind
(actuator, IMU, scalar), whatever their count. A part's kind is its derived window kind (Appendix
B), so a camera whose part view lacks its video display draws no line, though its rules are still
left out. While a later checks read fails, the last good checks and their line stay.

Where each chip comes from (never a renderer rule):

| Chip                                         | Source                                                                                                         |
| -------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| `Units known`, `Unit missing on 2 signals`   | the checks read: every `PartCheck.channels` row has a unit, or the count of those without                      |
| `No reference yet`                           | the checks read: a part with no `references`                                                                   |
| `No drops`, `3 dropped`, `Drops not counted` | the session's `links`: `dropped` 0, a count, or null                                                           |
| `Rate steady`, `Rate not checked`            | the checks read (`rate` reference, no unmet `rate_drift` or `stream_gap` row) and the open findings, once read |
| a problem chip with a tag                    | an open finding of that chip's rule                                                                            |
| the camera or lidar line                     | the checks read (`set_aside` above 0) and the part's derived window kind (`BenchPart.kind`)                    |

### Raw channels

Title `Raw channels · 3`; rows `device · signal` (mono), `number · 50 Hz`, the verdict `No part`,
a button `View raw` (opens a plot under the row). Mapping a live channel is not offered (a
recording's channel is, below). A
plain connection's channels appear here when they resolve to nothing. It lists only devices of
the sessions the bench carries; a session started elsewhere, or a producer with no session, adds
no row. The rate is the `rate_hz` of the link row counted for that device id itself (`resolved`
false, bench-sessions.md §7); with none the number stands alone. A row that stopped keeps its
last value, greyed, with `last data 4 s ago` in place of the rate.

**Raw channels in a recording (P6).** In a converted recording's session view (§11a) the window
lists every channel of the topics read with no part (`partId === null`), whatever its kind
(unmapped scalar channels, unmapped cameras and lidars, and `raw` channels), in device order (the
stored order, by device id). Title `Raw channels · <n>`. Each row: the channel's device id in mono
(a split channel such as a JointState joint reads `/joint_states/elbow`; this is the id the
`bench.map_channel` card names), `type · rate`
(`<type> · <rate> Hz`, the type alone with no rate), `No part`. A row SOL has parked a
`bench.map_channel` card for (bench-tools.md §9; found by that card's fixed preview row, which
reads `ros2 · <device id>`, compared as a string) has the `--acc` outline, a 7 % `--acc` tint and
a primary `[Map]`: it shows that card in the SOL sidebar and sends nothing (no SOL turn, no model
call; Q14(a): `[Map]` only scrolls to SOL's card). Two parked cards for one device: `[Map]` shows
the newest. Every other row has `[View raw]`, which scrolls the timeline to that device's raw row;
it is disabled with the title `No series to show` when the device has no raw row (a camera, a
lidar, or a channel with no overview rows). A row whose card's preview row the server cut matches nothing and keeps
`[View raw]`; the card is still in the sidebar.

### This recording

From P6, in a converted recording's session view only (§11a): title `This recording`, kind word
`run` (the kind's own word), span 2. Its lines, each shown only when it applies, from the topics read
(bench-runs.md "The topics read"):

- `<name> · <length>` (the file name and the recorded length in words, `6 min 12 s`, rounded up to the
  whole second, as §11's chips);
- `<n> topics · <m> mapped to parts` (`1 topic` for one): n counts distinct topics (a topic cut into
  channels, a JointState's joints, counts once), m the topics with at least one channel mapped to a
  part; mapping a further channel of a topic already counted (a second joint of `/joint_states`) does
  not change m; the session line's parts count does;
- `Recorded outside Solus (ROS 2 bag)` for a `.db3`, `Recorded outside Solus (MCAP)` for an MCAP
  file;
- `A recording never creates a part`;
- `Judged without a baseline`;
- `<n> checks need a limit on a part` (`1 check needs`) when the judging left checks unmet;
- `Its topics match <robot>'s (<n>)` when the survey hint names a robot the person may see (shown,
  never applied);
- `Recorded on simulated time: placed at when it was opened` for a rebased recording;
- `<n> more channels not kept` (`1 more channel`) past 256 channels;
- `<n> names Solus does not read` (`1 name`) for refused names;
- `Only the first 512 MiB of this recording was kept at full rate` at the session cap;
- `Only the first 6 hours of this recording were kept` past 6 h;
- `Its checks could not be run` when the judging failed.

### Add tile

Dashed `--bd`, radius 6, `+ Add`, min-height 120, the next free slot. On an empty bench it is the
whole grid: all six tracks, the height of the grid's viewport, a plus glyph (`Icons.plus`),
`Add to the bench` and the sub-line
`Hardware you have onboarded, a CAD node, a Simulation scene or a recording`.

### No-twin line

Grid-wide, 11.5 px `--mut`:
`No twin: this part is not linked to a CAD node in your workspace. Windows work without one.`
(plural: `these parts are`), shown while some part on the bench has no CAD link.

### Greyed window

A part that stops streaming keeps its window. The whole body turns `--mut` (values, tile values,
plots and state lines, so a frozen number never looks live), the footer reads
`last data 4 s ago` (`last data 3 min ago`, `no data yet`), and the picker row reads
`Not connected` with a hollow `--err` ring. Nothing leaves the bench on its own.

### Identifying

The header reads `Identifying` with a pulsing `--acc` dot; the body shows the link's rate only;
with no link rate, `no data yet` while nothing has arrived, else nothing.

## 7. Add menu

A popover anchored under `+ Add`: 440 px, max-height 640, `--sur`, radius 8, a token-based shadow,
`popover-in` 160 ms, over a scrim on the grid (`color-mix` of `--bg`, as C2's dimmed bench).

- Title `Add to the bench`; search placeholder `Search parts, nodes and sessions`.
- Groups, stored in sentence case and upper-cased by CSS (so a screen reader reads words):
  `Hardware in the workspace graph`, `Hardware connections not in the graph`,
  `From the workspace`, `Recordings`. A group with no rows is not drawn.
- Connected rows: an `--ok` dot and a soft small `Add`. Not connected rows: a hollow ring,
  `--mut`, the status words with a lower-case first letter after the middle dot
  (`motor_driver board · not connected`, `load cell · last seen 2 days ago`), no button.
- A robot row has a sub-line button `Pick single parts: elbow, wrist_cam, lidar and 4 more`: it
  opens the robot's part rows in place, each with `Add` (or its status words), moves focus to the
  first, and reads `Hide single parts` while open. Adding a part there adds the robot with that
  part picked (Appendix A). The sub-line and the part rows list the parts by name in natural
  order (`servo 2` before `servo 10`, ties by id). A robot whose brain is a robot computer reads
  `connected` for the person who connected that computer and approved its streamer; a streamer of
  an older build is refused at the start with the server's sentence.
- What is already on the bench reads `On the bench` with no button (an addition).
- **A camera part's row (from P5).** Presence never sees a camera, so a camera part's row reads
  this computer's video inputs instead (asked once when the menu opens): it reads
  `a camera is on this computer` with `Add` when this computer lists one, else
  `no camera on this computer` with no button. Presence words never apply to a camera. Adding it starts the person's camera session
  (`provider: "local_media"`, at most 8 cameras a start; more cameras of one root are refused
  here, never posted), one start per root. A robot item with camera parts starts its hardware
  session for its other parts and one camera session for its cameras: picked cameras are never
  sent to the hardware session (a camera is on no brain), and no hardware session starts when
  every pick is a camera. A camera session the server refuses never takes a robot off the bench:
  its hardware session stays, the refusal shows in the message slot (§15), and its camera windows
  play without sending (§6 Camera); a refused start of cameras alone takes the item off again, as
  any refused start. Taking the last camera of a person's camera session off stops it, as
  for any session (§9).
- **A camera part's own camera in the menu (P5C).** When the menu opens it also asks this computer's
  main process, once, which cameras answer the own `uvc:` bindings of the camera parts it lists
  (asked also with none; §6 Camera, "The part's own camera"). A camera part whose binding was asked,
  with the answer read, reads `its camera is plugged in` with `Add` when a camera answers its
  serial, `a camera is in its USB port` with `Add` when a camera is in its port, and `its camera is
not plugged in` with no button when none answers. Otherwise (no `uvc:` key, a computer that gives
  no ports, a read that failed, a binding not asked) the row reads P5's words. Above `Onboard new
hardware`, `2 cameras on this computer are not tied to a part you can see.` (`1 camera on this
computer is not tied to a part you can see.` for one) shows when the part views were read and
  their newest read did not fail, the answer was read, every listed binding was asked (at most 32),
  fewer than 256 parts were given (a full list may have been cut), and the count is at least 1. The
  count is the cameras that answer no asked binding, less the listed port-bound parts no camera
  answers (such a part's camera may have moved to another port, so the line never invites onboarding
  it twice), floored at 0. A camera whose part is hidden from this person (decision 17) counts as
  not tied to a part they can see; the words name no part and no person, and do not say a camera has
  no part. The menu shows no serial number and no port, and opens no camera.
- **A robot computer's camera part (from P10).** A camera part named by a ROS topic or a device
  path (`/…`) and by no `uvc:` binding is streamed by its robot: its row reads its part view's
  status as every part of that robot, and adding it starts the robot's session, never a camera
  session.
- **The file row (from P6).** In `Recordings`, an action row (`BENCH_COPY.recording.menuRow`): title
  `MCAP file or ROS bag`, sub-line `Open a recording from a file. A recording never creates a
part.`, and `[Open]`. `[Open]` opens the system file picker for `.mcap,.db3` (the file input lives
  outside the menu, because the menu closes on a pick). The menu closes when a file is picked. The
  client refuses before sending only three things, each in the message slot (§15): an empty file
  (`This file is empty.`), a file over 512 MiB (`This file is larger than 512 MiB, the most Solus
opens.`), and a name that does not end `.mcap` or `.db3`, case-insensitive (`Solus opens an MCAP
file (.mcap) or a ROS 2 bag file (.db3).`). The server decides everything else (bench-runs.md
  "Recordings from a file"). A picked file uploads with the sessions bar's pending chip (§11); when
  its job is done the recording opens in the session view (§11a).
- **The CAD rows (from P8).** In `From the workspace`, one row per CAD node the bench's CAD read
  answers (`GET /bench/cad-nodes`, bench-scene.md "The twin": visible CAD nodes, assemblies first,
  at most 64): `<name>` · `assembly` (or `part`) and `Add`, or `On the bench` with no button for a
  node already on the bench. Rows of one name are told apart after their kind: `part · <source>`
  when their sources differ, else by their place among them, `part · 2 of 6`. The search filters
  through the read's `q` (debounced 250 ms, at most one read in flight). No rows, no CAD rows.
  `Add` adds a `cad` item (`via: 'menu'`) and closes the menu. A `cad` item starts no session; its twin joins the Digital twin window (§6). The row shows
  no body count (§17).
- **"Show on Live Bench" from a CAD node** (from P8; workspace.md §CAD node panel) adds a `cad`
  item (`via: 'show'`): the twin alone, never its linked hardware (the user's answer 8.3). A
  second request for the same node adds nothing.
- The P2 rows `CAD nodes · coming in a later update` and `Scene model (URDF or MJCF)` are gone
  from P8: a robot with no CAD links draws its scene model as its twin (§6).
- **The Simulation row (from P9).** In `From the workspace`, an action row
  (`BENCH_COPY.menu.sim`): title `Simulation scenes and tests`, sub-line `They are added from the
Simulation node.`, and `[Open]`. `[Open]` asks the next Workspace mount to select the Simulation
  node (`requestSimulationNode`), opens the Workspace and closes the menu (workspace.md
  §Simulation node). The search matches it like the other rows. It lists no scene and no test:
  they run from the Simulation node's panel, where a scene's or a test's `[Run]` asks SOL on the
  bench. The P2 row `Simulation scenes and tests · coming in a later update` is gone from P9.
- The last row is `Onboard new hardware`; it opens the Hardware page (the `onAddHardware` prop).
- The rows come from the part views read (`GET /bench/part-views`, bench-sessions.md §13), so a
  part the person cannot see has no row, no mention in a sub-line and no search hit. The add
  menu, the picker and the windows read that one route: there is no second status source on the
  bench.

What each entry does until its phase lands:

| entry                                            | P2                                                                                                        | lands                                   |
| ------------------------------------------------ | --------------------------------------------------------------------------------------------------------- | --------------------------------------- |
| hardware in the graph, hardware not in the graph | adds it; opens its connection                                                                             | P2                                      |
| Scene model (URDF or MJCF)                       | adds the scene window                                                                                     | P2; removed in P8 (the twin)            |
| CAD nodes                                        | row with no button: `CAD nodes · coming in a later update` / `The twin is drawn from your Workspace.`     | P8: the CAD rows (above)                |
| Simulation scenes and tests                      | `Simulation scenes and tests · coming in a later update` / `They are added from the Simulation node.`     | P9: an action row with `[Open]` (above) |
| a past session                                   | `Open`: shows the recorded session (the existing run evidence until P4)                                   | P2, session view P4                     |
| MCAP file or ROS bag                             | `MCAP file or ROS bag · not available yet` / `Opening MCAP files and ROS bags arrives in a later update.` | P6: an action row with `[Open]` (above) |
| Onboard new hardware                             | opens the Hardware page                                                                                   | P2                                      |

Adding hardware starts its session through `POST /bench/sessions` (a robot or a plain connection
with `provider: "robot"`, picked parts with `provider: "parts"`), unless a visible session whose
connection is open already carries it (a `starting` session, or an `active` one whose link is not
`disconnected`). A part only a dead session carries is started, and the server ends the dead
session. A start the server refuses with `409 restart_required` shows the restart confirm (§8); one
refused with `409 device_busy` shows `Something else is using <board>.` in the message slot (§15),
or, when the server names the program outside Solus that holds the port, the server's own sentence
`<program> is using this port. Close it, then try again.` (shown whole as text, only when it is at
most 160 characters; the program name is at most 64).

**A robot kept as Not connected (from P8; the one exception to "nothing is removed automatically"
taking a refused add back).** A `show` add (a "Show on Live Bench") of a robot whose session start
is refused for hardware availability keeps its item, Not connected, with `[Connect]` on its picker
row (§4): `404 device_not_found`, `409 device_busy` (after the bench's busy line above) and `503
source_unavailable` (no local runner). A restart confirm (§8) the person declines keeps it the same
way. It says nothing more in the message slot; the header chip reads `Not connected`, its windows
are greyed (§6 Greyed window), and its twin bodies read design only. Every other refusal of a `show`
add (`409 too_many_sessions`, which says `This project already has as many sessions running as it
can. Stop one first.`; a validation or auth answer) takes it back as before, and a menu add is taken
back on any refusal (unchanged): the menu never offers a row that is not connected.

The session list is read every five seconds. What this screen started and stopped is known at
once (`data/useBenchSessionOverlay.ts`): it is laid over that list until the list shows the same,
and for at most two reads' time (10 s), also while the list cannot be read before its first good
read, and take-off, Record and the rest of the screen read the merged list. While the list is
stale (§3) the entries are laid over the last good list and stand, neither settling against it
nor by time, until the first good read settles them as usual. This screen's own recording is laid
over the list the take-off reads the same way (from P5b): the sessions its Record start posted
count as recorded at once, until the list shows the recording, and a stale list never ends it
(Appendix B, Record's own start). An add plans its start from what is
known now (`known`): the merged list while the list is fresh, this screen's own entries alone
while it is stale or, after a return, until the first good read of the return answers (§3). So an
add then always posts its start (a stale or kept list never says a part is already carried) and
the server's attach rule answers (bench-sessions.md §4); the add's labels
and what is still on the bench read the shown list. A robot's two sessions (hardware and camera) are both laid over the list at once, and each is stopped by the same rule when its item left. A start that answers after its item was taken off stops its session when the session is
the person's own, carries a part (§9), and nothing it carries is on the bench any more; a session
whose parts cannot be worked out, and a teammate's session, are never stopped.

## 8. The restart confirm

One dialog. Title `Restart the board to listen?`; body
`Listening to <board> restarts it. Whatever it is running starts again from the beginning.`;
buttons `Restart and listen` (primary) and `Not now`. `<board>` is the device headline, else the
device ref in mono; several boards are all named. `Restart and listen` retries the start with
`allow_restart: true`; `Not now` and Escape take the item off again. A restart is never asked for
an item that has left the bench, and a waiting confirm goes when its item is taken off. A confirm
left unanswered when the person leaves the screen counts as `Not now`. From P8, `Not now` on a
`show` add's robot keeps it on the bench, Not connected, with `[Connect]` (§7, "A robot kept as
Not connected"); a menu add is still taken off.

## 9. Taking things off

What a session carries is its resolved parts, its picked parts, and, when it picked none, every
part of its root. Taking a part off stops one of the person's own sessions only when that session
carried it and now carries nothing that is still on the bench. A session that never carried
anything on the bench (a Hardware-page session of other hardware, a session with nothing
resolved) is not touched; a teammate's session is never stopped. In P2 a connection is a session:
a robot session over two boards keeps both open until none of its parts is on the bench. This
holds also for a session the Hardware page opened (the user's answer of 2026-11-18): the Hardware
page then shows that robot as not connected. Taking an item of any kind off, a `session` item
too, follows the same rule: each of the person's own sessions that then carries nothing left on
the bench is stopped, also when the item's own session has already ended.

While it is being recorded the bench asks first:
`<name> is being recorded. Taking it off stops its connection.` plus `The recording stops too.`
when it is the recording's last connection; buttons `Take it off` and `Keep it`. When it is the
last connection, the recording is stopped before the session, and SOL is told as for a stop from
the header (Appendix D).

A camera is asked about too (from P5). Its capture stops whenever its own part leaves the bench,
even while its camera session goes on for the other cameras. So while a run records the person's
own camera session, taking that camera off (by itself, or with its robot) asks first:
`<name> is being recorded. Taking it off the bench stops its video in this recording.` with the
same two buttons. `Keep it` keeps the camera on the bench. When the camera's session stops too,
the connection's line above is asked instead.

Both questions, and which sessions a take-off stops, are planned from the merged session list
(§7), the last good one while the list is stale (§3), with this screen's own recording laid over
it as its starts are (from P5b). So straight after Record, before any read shows the recording,
both questions are asked, and the recording is stopped before its last connection's session. A
camera's question also follows the camera's own stream: when its socket's `record` says it
records, the question is asked whatever the list says (a recording SOL or another window started
while the list is stale). While stale, the recorded-camera and the connection
questions are still asked, and only the person's own sessions are stopped (a stop the server
refuses shows its refusal in the slot). Only before the first good read, with no start of this
screen laid over it, does a take-off plan from an empty list: it asks nothing and stops no
session (so since P2). A camera's capture still stops with its part.

## 10. Findings

- **The bench's findings** are the open findings that name a part on the bench as a subject,
  and, only when a robot is on the bench as a whole (its item picks no single parts), also that
  robot's findings that name no part of the bench (bus, brain and robot-level findings). A robot
  on the bench through picked parts brings the findings of those parts only. The chip's count,
  the list, the tags' numbering and SOL's finding notices (Appendix D) all use this one set.
- The findings chip opens the list, a dialog named `Findings`: the existing finding card, each
  with its tag before it. On the bench a card's Explain and Propose a fix open the SOL sidebar
  (sol-sidebar.md §3).
- **A finding SOL cited.** A `[finding:id]` citation hands the id to the bench (the shell's
  hand-off, `actions/useBenchHandoffs.ts`). The live bench opens the list with that card
  expanded, on an empty bench too (with no findings chip). A finding the bench's own list does
  not hold (its part is not on the bench, or it is no longer open) is read by id
  (`GET /findings/{id}`, the server's visibility rule) and shown first, expanded. That read waits
  for the bench's own list while it loads (it may hold the finding), for 3 s at most. While it is
  read the dialog says `Opening the finding.`, and when it cannot be read
  `This finding is unavailable.` Citing the same finding again opens the list again
  (`BenchHandoffs.seq`).
- **Tags.** A finding's tag (`F1`, `F2`, …) follows the tag rule (Appendix B): time order, and a
  tag never changes once shown inside its scope.
- **Where a tag shows in P2:** the chip's list, the part's window header, its Actuators tile, the
  picker row and SOL's finding chip. Later: the twin (P8), the timeline and recorded sessions
  (P4), the camera frame (P5). From P8 the Digital twin carries the tag at the finding's body's
  joint, from the same set as the chip, so a red body always carries a tag (§6 Digital twin).
- **Many tags.** The picker row, a window header and an Actuators tile show at most three tags,
  in tag order, then one plain `+5` chip named `5 more findings`.
  After a jump to a finding whose tag is past the first three, that tag takes the third place
  (`F1 F2 F37 +36`), so the window jumped to shows it. The findings list shows every tag, in tag
  order. In an Actuators tile the tags sit on their own line under the part's name, so the name
  keeps the tile's full width; a window header and the picker row keep name and tags on one line.
- **Hover** on a tag marks every tag of that finding (1 px `--err` ring, 150 ms).
- **Click** on a tag closes the findings list if it is open, scrolls the part's window into view,
  rings it and moves focus to its header. A jump of the playhead arrives with P4. A click on the
  tag in SOL's finding chip, while the sidebar is on the bench, does the same jump (the focus
  store's `requestJump`); the token beside it opens the finding as a citation does.
- There is no pane at the bottom.

The findings are read once per root on the bench (`GET /findings?status=open&robot=<root>`; a
lone part is its own root), never per window. A part that joins the bench reads its root again,
also when the root is read already; when a root leaves the bench its read is dropped, so a root
put back waits for a new read. A failed read is shown as unavailable, never as "no
findings": the header says `Findings unavailable` with `Retry` in the findings chip's place, and
while the read is pending or failed no window, tile or state line says `in range` and Data check
says `Rate not checked`.

**A recording's findings (from P6).** A recording opened from a file is judged once, offline,
before it plays (bench-runs.md "Recordings from a file"). Its findings show only in that
recording's session view: its timeline marks, its findings list, and the header's count while it
is open (§3, §11a). The live findings chip, its list, the finding tags and window states of the
live bench never hold one, and neither do the Workspace's badges and connection pills
(findings.md §2a). The rule is the server's: the desktop lists what it is answered and filters
nothing of its own.

**A look's finding (from P7).** A `sol_look` warning (findings.md §5: source `sol`, the fixed
headline `SOL's look found something to check`, its subject the part SOL says to check) is a
finding like any other in the chip, the list, the tags and the windows' rings. Its card
(`FindingCard`, for `rule_id === 'sol_look'`) adds a strip (`features/bench/looks/LookStrip.tsx`):

- the label `SOL's look`;
- the look's note, read once (`GET .../bench/looks/{finding_id}`, bench-sessions.md §16.7);
- its stills (at most 3), each read through the still route and drawn on a canvas through an
  injected `createImageBitmap(new Blob([bytes], { type: 'image/jpeg' }))` (never a `blob:` URL);
- `What SOL saw` with the note's `sees`, and `What to check` with its `what` when it has one, as
  React text (the model's words are never markup);
- a `404` (the camera is hidden from the viewer: only its onboarder sees what SOL saw) shows
  `Only the person who added this camera can see what SOL saw.` and no strip; any other failure
  shows the card without the strip.

The card's generic evidence list leaves out the look's id keys (`look_id`, `camera_id`,
`still_ids`, `note_id`). A recorded look's finding shows only in its recording's view, as a row
(its stills are not drawn there in P7).

## 11. Sessions bar

40 px, a top hairline, a `nav` named `Sessions`. `Sessions · N`, then chips, newest first, at
most 4. The chip rule:

- a running one `Recording now · 00:42` (`--err`);
- today `<name> · <duration> · today`;
- yesterday `Yesterday · <name> · <duration>`;
- older `<d Mon> · <name> · <duration>`;
- a duration is rounded up to the whole second: a recording that ran never reads `0 s`;
- an imported session file `<file name> · opened <when>` in `--sw` (its import stamps its end); a
  recording opened from a file `<file name> · recorded <when>` in `--sw` (its own recorded end);
- a run with no name uses its start time (`today 14:05 · 3 min`). The header's Record never
  produces one (section 3: it names the recording after what it records); the rule covers a
  stored run whose name is empty.
- **A recording file uploading (from P6)**, a pending chip in `--sw`, before the other chips:
  `<name> · uploading 42%` while the file is sent, `<name> · reading topics` while the job is
  queued or converting, `<name> · checking` while it is filed and judged, with `Cancel` (Cancel
  stops the upload only: a job once accepted converts, and the chip forgets it). A failure shows
  the reason's fixed line (`BENCH_COPY.recording.failed`, Appendix B; role `alert`) with `Retry`.
  The chip reads the job at most once a second, only while it runs. A failed job read keeps the
  chip as it was, marked `Reconnecting · last update N s ago`, until the next good read (decision
  35, as §3's stale list); a job read answered 404 (the API restarted and forgot it) reads
  `interrupted` (`Solus restarted while it read this file. Open it again.`). When the job is done
  the chip becomes the imported chip and the recording opens in the session view (§11a). A
  converted recording's chip reads its recorded end.

The count reads `Sessions · 50+` when there is a next page. `All sessions` on the right opens the
list (with `Load more` for more pages; a failed read says `Sessions could not be loaded. Retry`)
and the session-file import moved from the old Runs section, labelled
`Import a Solus session file (.json)`; its "Synthetic fixture" choice shows in dev builds only.
After an import the form says `<name> was imported.` (role `status`) and empties the name and the
file; the line goes when the next import starts, and a refused import keeps the fields.
Empty: `Sessions · 0 · Nothing recorded yet`.

The bar, and the open `All sessions` list (its first page, laid over the rows it shows: the pages
`Load more` showed stay, and so does their next page), are read again when a recording of the person's own sessions starts or stops, whoever started or
stopped it (the header, SOL, another surface, the server at its size limit), once more at the
first read of the session list 2.5 s or more after such a recording ended, after an import, and
when a SOL turn on the bench ends. There is no poll of its own.

From P4 a chip (and an `All sessions` row, and the add menu's past-session row) opens the session
view (§11a) in the grid's place with `Back to live`, no longer the run evidence. When Record
stops, the bench stays live with the new chip, which opens the session view. A recorded
session has its own tag scope: its own findings, tagged in the order of their first
occurrence with no previous (Appendix B, the finding tag rule), held in a focus store of its own,
so hovering in the session view never renumbers the live bench's tags.

## 11a. The session view (C7, from P4)

The view of one recorded session (`features/bench/sessions/RecordedSessionView.tsx`), mounted by
`BenchBody` as `<BenchRunView key={ui.run.id} ...>` while `ui.run` is set; `key` resets the
playhead and the open rows when another session opens. It reads the run detail
(`GET /bench/runs/{run_id}`: the visible manifest, `recording`, `write_up`) and the window route
(bench-runs.md "A run's files"). It replaces `RunEvidence`, `RunPlayback`, `RunNarrationPanel`,
`playback.ts`, `runEvidence.css`, `SensorPreview` and `sensorMedia`, and the user's "Baseline
run" select: the server picks the comparison.

```
| Session · today 14:05 · 3 min 42 s · 14 parts                                    [Replay] |
| ---------------------------------------------------------------------------------------- |
| left column (span 2)                 | timeline (span 4)                                  |
| What happened · written by SOL       | Timeline · every part, in its own kind of data     |
| Findings · 3 · click one to jump     | labels (150 px) | ticks · F tags · playhead        |
|   [F1] 02:14.3  <title>              | ▾ Arm · 6 parts                                    |
| ONLY BECAUSE AN EARLIER SESSION ...  |     elbow    ──────╱╲──────                        |
| What changed   [Show what changed]   |     wrist    ───────────────                       |
| What to try next                     | ▾ Not mapped to a part                             |
| Download recording (MCAP)            |     usb:0001 ───────────────                       |
| Download session file                | Click a finding to jump to its moment. Open a row… |
```

- **Layout.** A grid of 6 tracks, as the bench: a span-6 session line; a span-2 left column (What
  happened, Findings, the comparison when present, What changed when present, What to try next
  when present, the downloads); a span-4 timeline. Under the `bench` container's 720 px band it
  stacks: the session line, What happened, Findings, the comparison, then the Timeline full
  width. Colours from CSS variables only; no `@media (max-width)`; a reduced-motion block for
  every animation.
- **The session line.** `Session · <when> · <duration> · <parts>` (`BENCH_COPY.session.line`;
  when `today 14:05`, `yesterday 14:05` or `12 Nov 14:05`; duration `3 min 42 s`, `42 s` or
  `1 h 3 min`, rounded up to the whole second; parts `1 part` or `14 parts`) and `[Replay]`
  (`Pause` while it plays). Under it, the recording lines (V6).
- **What happened.** The write-up's `what_happened` lines, with `written by SOL` beside the title
  only when the write-up is `model_made`. **Findings · N** (`click one to jump`; none:
  `No findings`): one button a finding, its tag, its time in `--err` mono, its title and one
  sentence. The comparison block (headed `ONLY BECAUSE AN EARLIER SESSION EXISTS`), **What
  changed** (with `Show what changed`) and **What to try next** show only when the write-up has
  them. No write-up line writes a time: a line's times are the ones the server attached
  (`from_ms`/`to_ms`).
- **The timeline.** A 150 px label column, minute ticks (`sessionTicks`: every minute; 2, 5, 10,
  15, 30 or 60 minutes so there are at most 12 ticks), the F tags on the axis, a 1.5 px `--err`
  playhead with its time label (`02:14.3`; `1:02:14.3` from an hour), and grouped one-line rows,
  under `Click a finding to jump to its moment. Open a row to see more of that part.`
- **Rows** (`sessions/recordedSessionModel.ts:buildRecordedRows`), built on the desktop from the
  overview and `sensors`: a part row for each visible manifest part with overview rows, its kind
  from `manifest.sensors` when one names its device (`camera` or `lidar`), else from its signal
  names (`rowKindOf`: `imu` when a signal's last segment is one of roll, pitch, yaw, quaternion,
  orientation, accel, gyro; `actuator` for position, current, velocity, torque, commanded, load;
  else `scalar`; never a camera); a device with overview rows and no part is a raw row named by
  its device id, in the group `Not mapped to a part`. Rows are grouped by the part view's
  sub-assembly (`<name> · <n> <noun>`), else one group; a group with a finding starts open, the
  others collapsed; a session of one row has no group header. Finding ranges are tinted on their
  row. A run with no overview (a sim run, a run saved before P4, an import) still draws a row for
  each visible manifest part: its trace is the run's sample (`manifest.packets`), folded on the
  desktop into 200 buckets from `started_at` (`recordedOverview`), and a part with no sample has
  a row with no trace. The buckets span the run (`started_at` to `ended_at`; the latest packet
  only while it has no end), and packets are placed as the server's overview places them
  (bench-runs.md O1, O5): one stamped before `started_at` falls in the first bucket, one up to
  60 s past the span's end in the last. A packet stamped later than that counts in the row's count
  only, so its times and range are the drawn packets' and one far-future time can neither collapse
  nor flatten the trace (a signal with only such packets takes its times and range from them).
- **V1 Times.** Every time counts from `summary.started_at`: the playhead, the axis, finding
  times, window reads. When the run's window origin is earlier (a window answers `t0`), a read
  is asked on that origin (`originLeadMs` added to `fromMs`/`toMs`; a whole-run read sends no
  `toMs`, V4) and its `t_ms` are drawn
  shifted by `t0 − started_at`; buckets before `started_at` are left out. An occurrence from before it reads `before the recording`; a finding with
  no occurrence reads `time not recorded`; an occurrence ending within 1 s of the run's end and
  longer than 10 s reads `<start> onward`.
- **V2 Tags.** The view's findings get tags from `assignFindingTags(<run findings by first
occurrence>)` (no previous) in a store of its own (`createFindingFocusStore()`, provided
  through `FindingFocusContext`), so hovering in the view never renumbers the live bench's tags.
- **V3 A finding click** sets the playhead to its first occurrence's `from_at` with a 200 ms
  ease-out (none under reduced motion), opens its first subject's row and scrolls the row into
  view.
- **V4 A row's open state** asks `getRunWindow` once per open with the part, its overview signals
  and the whole run: `from_ms` 0 and no `to_ms`, so the server ends the window at the run's own
  end (`points` = the track's pixel width, at most 2,000). The overview answers it only when the
  track's buckets are at least as wide as the overview's (the track has at most as many pixels
  as the overview has buckets); a wider track (more pixels than the overview has buckets) reads
  the full-rate segments, and a run with no segments (overview-only, simulated,
  imported, recorded before P4) reads its sample, ended by the earlier of its last sample and the
  run's end, so one far-future sample cannot flatten the row; collapsed rows and
  groups draw from `overview` only (a group: one overlaid summary trace of its rows' first
  signals).
- **V5 The write-up** shows while `write_up.state === 'writing'` as `SOL is writing this.`,
  polling `getRun` every 2 s, at most 30 reads (then `SOL could not write this.` with
  `Write it again`); `written by SOL` only when `model_made`; a trimmed write-up shows
  `Some lines are about parts you cannot see, so they are left out.`; `Write it again` calls
  `regenerateWriteUp` and shows its answer. A written write-up of a stopped live session also
  shows `Write it again`: the recorder's replaces the stored write-up, a teammate's is an
  unstored copy in their own SOL mode. If it fails, the lines stay and
  `SOL could not write this.` shows under them. A run that is not a recorded live session (a
  sim run, an import) never shows `Write it again`.
- **V6 Recording lines.** `recording.stop_reason === 'session_cap'`:
  `Full-rate recording stopped at <t>: the session reached 512 MiB.` under the session line;
  `'interrupted'` (a lost run, closed after its API stopped): `Full-rate recording stopped at <t>:
  the API recording it stopped, so nothing after that was saved at full rate.` in the same place
  (neither stop is marked on the timeline);
  `overview_only_reason: 'project_cap'`: `Recorded as an overview only: the project holds 20 GiB
of recordings.`; `'spool_unavailable'` (the API's recording folder was refused):
  `Recorded as an overview only: this computer's recording folder was not available.`;
  each gap: a hatched range on the axis with `<n> samples not recorded at full rate` as its
  title.
- **V7 Replay.** `[Replay]` plays from the playhead at 1x (a 100 ms timer moves the playhead); the
  run's part windows appear above the session line (`layoutBenchWindows` over the run's visible
  parts' `PartView`s; a part with no visible view is a raw row only, never a window, decision 8),
  inside a `BenchRingContext` holding a ring made by `createBenchSampleRing()` for this run and a
  `BenchRealtimeContext` whose `devices` are built from the manifest (`resolved_entity_id` from
  `manifest.parts`). The ring is fed by `getRunWindow` reads of 15 s ahead of the playhead, per
  part, 2,000 points (a bucket's mid value `(lo + hi) / 2` at its `t_ms`); a seek backwards
  resets the ring. A replayed window's signal select lists what the run's ring holds, never
  the live ring. Only part windows replay: no Raw channels window and no Topology window opens
  in replay (raw devices stay raw rows of the timeline). Under `driven: 'recording'` a window's
  freshness reads `fresh` when the run's ring holds a sample of any of the part's signals, else
  `none` (never `stale`: a paused replay never reads `last data …`), and its footer reads
  `Driven by the recording`. The live ring and live windows are untouched while a session is
  open. Above about 133 Hz a bucket holds more than one sample, so the replayed trace is a
  little smoother than the recording.
- **V8 Downloads**: `Download recording (MCAP)` (only when `manifest.segments` is not empty) and
  `Download session file`, through `fetchRunFile`, saved with an anchor; a failure says
  `The file could not be downloaded.`
- **V9 Header.** In the session view the header shows the run's findings chip (the count of the
  run's visible findings). The count comes from the session view's own read of the detail
  (`sessions/openedSessionFindings.ts`), so opening a session reads its detail once. While a recording the person started runs and its start answer said
  `recording_mode: 'overview_only'`, the header says why beside the timer. The start answer
  says the mode only, so the header reads the run's detail once and takes
  `recording.overview_only_reason`: `project_cap` shows
  `Recording an overview only: the project holds 20 GiB of recordings.`, `spool_unavailable`
  shows `Full rate is off: this computer's recording folder is not available.`, and until the
  detail answers (or when it fails or states no reason) the header shows
  `Recording an overview only.`
- **V10 Camera rows (from P5).** A part whose device a `camera` sensor row of the visible manifest
  names gets a camera row, also in a run with an overview when the part has no overview row (its
  `signals` then empty). No camera sensor means no camera row (decision 4); a lidar part's
  `closest_range` stays a scalar row in P5 (P5 records no lidar sensor).
- **V11 The frame strip.** A camera row (26 px) is one canvas of slots every 48 px across the
  track (at most 32). A slot's time is the middle of its span, rounded down to a whole second.
  Each slot is the key unit at or before that time (the frames route,
  bench-runs.md "A run's files", asked with `from_ms` only, at most 4 in flight, cached per
  artifact and time), decoded and drawn scaled. A slot whose time is before its segment's first
  unit, with the segment starting before the slot's span ends, asks at the segment's start, so the
  first slot of a recording shows its first key frame; a slot that lies wholly before a
  segment's start stays empty. The slot nearest a finding's first occurrence
  gets an `--err` border and its F tag. A camera row with overview rows (its measures) draws the
  strip and keeps its measure traces under it when opened.
- **V12 Video lines.** Only when the visible manifest lists a `camera` sensor row:
  `recording.sensor_stop_reason` `segment_limit` or `writer_failed` adds `Video stopped at <t>.`
  under the session line, after V6's line; `session_cap` and `interrupted` have no video line of
  their own: V6's line (the cap, or the lost run) is shown once, from `stop_reason` as before, and
  from `sensor_stop_reason` (timed at `sensor_stopped_at`) when `stop_reason` does not already say
  it. Each `sensor_gaps` row is a hatched range on the camera row with
  `<n> video frames not recorded` as its title. A gap names no camera (`sensor_gaps` is the run's
  total over every camera), so with several camera rows the range is hatched on every camera row
  and its title says it is the run's: `<n> video frames were not recorded here, on one of the
cameras.` (one frame: `1 video frame was not recorded here, on one of the cameras.`).
- **V13 Replay of video.** Under Replay (V7) a camera window (and the Cameras window) draws the
  recorded video on a `<canvas>` instead of its `<video>`: the segment covering the playhead,
  read from the frames route 2 s at a time ahead of the playhead and decoded forward from its key
  unit. A playhead that moves back, or out of what was read, is a seek. A seek clears the canvas
  at once and starts again from the key unit at or before the playhead. A playhead before a
  segment's first frame, with the segment starting within the next 2 s (the first seconds of a
  recording), shows that segment's first frame. With no frame to show (a read that answers no
  unit, or a playhead outside every segment) the canvas stays clear. The canvas takes the frame's
  visible size, else its display size, else its coded size. The source label reads
  `recorded video`; a read that fails reads `The recorded video could not be read.` A replayed
  window opens no camera and sends nothing, whatever pick the person stored; there is no pick
  prompt and no `Change camera`. The live capture of this computer's cameras is not the
  window's: it keeps running while a session view or Replay is open (§6, Camera, "The
  capture's lifetime"). The frames route's times count from `summary.started_at`, as the
  playhead does, with no `originLeadMs`.
- **V14 A converted recording (from P6).** A recording opened from a file (§7, bench-runs.md
  "Recordings from a file") opens in this view when its job is done, and from its chip.
  - **Windows on open** (Q14(a)). On open, before Replay is pressed, the part windows of its
    mapped parts, **This recording** (§6) and **Raw channels** in a recording (§6) show above the
    session line. For a converted recording this replaces V7's "Only part windows replay: no Raw
    channels window and no Topology window opens"; a recorded session keeps V7's rule. A
    recording with no mapped topic shows the Raw channels window only, plus This recording (§15).
  - **The scrubber** (span 6, under the windows): a play button, `Replay · 1x speed`, the legend
    `red marks: findings in this recording`, the track with an F mark at each finding's first
    occurrence (the recorded times of `RunFinding.occurrences`), and `02:14 / 06:12` (the
    playhead and the recording's length). The track is `role="slider"` (its value the playhead);
    the arrow keys step 1 s and Page Up / Page Down 10 s. It drives every window: the part
    windows, the camera window's pictures or video, the lidar window's scans.
  - **A seek while paused** reads the telemetry at the playhead (a window read around it), so a
    paused scrubber still shows each window's values at that moment.
  - **Pictures and scans.** A mapped camera plays its recorded pictures (JPEG or PNG, the frames
    route's codec byte) or its H.264 as V13 does, labelled `recorded video · from <topic>`; a
    mapped lidar draws the recorded scan or cloud at the playhead (the scans route).
  - **Timeline rows.** Lidar parts get lidar rows on the timeline (beside V10's camera rows).
  - **Findings.** The findings list, the F marks and the header's count are this recording's own
    (§10); the header's status chip reads `File · <name>` (§3).
  - **Not in P6.** The robot of a recording is not picked on the desktop (the route takes a
    `robot_id`, the add menu sends none). A twin's `Driven by the recording` waits for P8.
- **V15 The stopped line (from P7).** Under the session line
  (`features/bench/sessions/LookCountLine.tsx`): `SOL looked 3 times · 5 model calls`
  (`BENCH_COPY.look.stopped(looks, calls)`, looks the run's `look` plus `watch` counts, calls the
  sum of every kind), and `5 model calls` alone when SOL did not look. It reads the run detail's
  `model_calls` (`RunDetail.modelCalls`, bench-runs.md "`model_calls` on the run detail") and is
  shown only when the sum is above 0; nothing shows for `null` (a reader from whom part of the run
  is withheld reads `null`, so a count of looks never tells a teammate a hidden camera exists).

- **V16 The twin in a recorded session (from P8).** `twin` joins the windows that replay. A
  recorded run draws its pinned twin (`GET .../bench/runs/{run_id}/twin`, bench-runs.md "The run's
  twin"): the bodies, poses, names and meshes it ran against, its meshes read with the run's id,
  so a re-sync since does not change what a past session shows. Its footer reads
  `Driven by the recording`; its bodies follow the run's ring, and the 10 s age of a body's data
  is measured against the playhead, not the clock. The pin is written by the bench: while one of
  the person's own runs is running and the twin has a root, the bench PUTs its roots and parts
  once at the start and again when they change, at most 16 times a run (also for a recording SOL
  started while the bench is open); a refusal is shown nowhere. A teammate's run is never pinned
  by this bench. A run recorded with no bench open (SOL alone, the bench closed) has no pin: its
  session view draws today's twin with `Geometry is today's; this run has no pinned geometry.`
  A replay never mounts the simulation model's live scene panel: a twin with a simulation-model
  root keeps its title and bodies and adds the line
  `A simulation model's 3D view is live only; a recording replays its parts' windows.`

- **V17 The robot's recording (from P10).** Under the session line, only when the run detail's
  `recording.robot` is set (bench-runs.md "A robot computer's recording"). The session view reads
  the run detail again every 5 s while the pull is `waiting`, `pulling`, `converting` or `filing`,
  at most 180 reads (about 15 minutes), then shows its existing exhausted state; while a write-up
  is being written its own 2 s poll (30 reads) wins; one timer at a time; a read again that shows
  a pull begun, such as after `Pull`, starts the 5 s poll. The run detail is the only carrier:

  - while the copy is pulled (`waiting`, `pulling`, `converting`, `filing`):
    `Pulling the robot's recording · {done} of {total} MB` with `Cancel` (R3);
  - once filed (`done`) with `filled_gaps` above 0: `Filled {n} gaps ({s} s)` (n is `filled_gaps`,
    the number of time spans the robot's copy filled; s is `filled_ms` in seconds to one decimal),
    `Filled 1 gap ({s} s)` when n is 1;
  - a pull that stopped: one sentence for its `stopped_reason`:
    `run_cap` `The robot stopped recording: this run reached its size cap.`;
    `total_cap` `The robot stopped recording: its recordings reached their total cap.`;
    `disk` `The robot stopped recording: its disk is nearly full.`;
    `session_cap` `Stopped: this run's recording budget is used up; the rest stays on the robot.`;
    `project_cap` `Stopped: this project's recordings reached their cap.`;
    `digest` `Stopped: the pulled recording did not match the robot's copy.`;
    `unreachable` `Stopped: Solus could not reach the robot computer.`;
    `converter_failed` `Stopped: the robot's recording could not be converted.`;
    `cancelled` `The pull was cancelled; the recording stays on the robot.`
  - **Deleted:** one line, `Deleted from the robot computer.`, with no other sentence and neither
    `Pull` nor `Delete` (for any reader);
  - an interrupted pull (`cancelled`, `failed` or `left`) shows its sentence and `Pull` (R2), which
    goes on from the bytes already checked; a reader from whom the computer is hidden (`brain_id`
    null) gets the same words and no button;
  - **The write-up appears after the pull.** A run with a robot copy is written up when its pull
    ends (any end state) or after 600 s, whichever is first, once. A pull that ends after the
    write-up was written reads
    `Pulled after the write-up: regenerate it to include the robot's recording`, beside V5's
    `Write it again`.

  Its strings are `ROBOT_LINK_COPY.pull` (Appendix B).

Every string above is `BENCH_COPY.session` (Appendix B, "Fixed copy"), except V13's two camera
lines (`BENCH_COPY.camera`) and V15's line (`BENCH_COPY.look`). V16's lines are `TWIN_COPY`
(Appendix B, from P8).

## 12. The eight states

The design's table, word for word, with what the bench draws now of each state beside it. "The stopped-session copy" of state 7 belongs to the P4 session view.

| #   | State                    | Bench                                                                                                                                                                                                                                                                                                                                                                                                            | SOL says                                                                                                                                                                                                                                                                                                | Drawn now                                                                                                                                             |
| --- | ------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1   | Empty                    | The whole bench is one add button: "Add to the bench". Sessions bar empty.                                                                                                                                                                                                                                                                                                                                       | "Nothing is on the bench yet. Press the plus to add hardware you have onboarded, a CAD node, a Simulation scene or a recording."                                                                                                                                                                        | whole                                                                                                                                                 |
| 2   | Add menu open            | The menu above, over the empty bench.                                                                                                                                                                                                                                                                                                                                                                            | "Rover arm is connected, so it is ready to add." / "The imu is in your hardware connections but not in the workspace graph. That is fine for testing a part on its own."                                                                                                                                | whole                                                                                                                                                 |
| 3   | One sensor               | Header "imu · Live · 1 part". IMU window, Data check window, one add tile, the no-twin line.                                                                                                                                                                                                                                                                                                                     | "The IMU is streaming at 100 Hz and the noise looks normal. There is nothing to compare it against yet. Want me to record a baseline?" Buttons: Record a baseline, Not now                                                                                                                              | whole, plus the Topology window once the link is live                                                                                                 |
| 4   | One actuator added       | Header "elbow and imu · Live · 2 parts". Actuator window for elbow with the dropdown open, IMU window, Topology window ("This laptop > CH343 adapter > elbow · 50 Hz · 0 dropped · 2 ms delay").                                                                                                                                                                                                                 | "Elbow added. Its limits and rated current come from the datasheet, so I can now flag anything outside them."                                                                                                                                                                                           | whole, plus the Data check window                                                                                                                     |
| 5   | An arm with its CAD node | Header "Rover arm · Live · 6 parts · 1 finding · REC 00:42". Twin of Arm assembly (gripper design only, elbow marked with the finding), Actuators (3), Camera wrist_cam with "SOL is watching", IMU, Lidar, Topology with clocks.                                                                                                                                                                                | "Elbow is drawing 1.6 A against a 1.2 A rating while lifting. On wrist_cam the forearm sags as it lifts, which fits." / "The arm matches its CAD node except the gripper, which has no hardware yet. Want me to write a hold test and run it in sim first?" Buttons: Write the test, Explain            | the twin, as the Bench column says; a camera window per camera (it asks for a camera on this computer) and a lidar window that waits for data (P6)    |
| 6   | The whole robot          | Header "Rover (whole robot) · Live · 14 parts · 3 findings · REC 03:10". Twin with focus chips, Lidar, Cameras (head_cam, wrist_cam), Actuators by sub-assembly, IMU, Topology ("Jetson Orin: UDP 200 Hz · 0.1% lost", "ESP32 (base): UDP 50 Hz · 0 lost", "This laptop: USB · clocks aligned").                                                                                                                 | "The elbow has lagged its command by 80 ms since 14:02. In the session from yesterday it was 20 ms." / "On head_cam the gripper now reaches the block late on every pick, which matches." / "The arm firmware changed in between. Want to see what changed?" Buttons: Show what changed, Compare        | as 5, the twin with its focus chips; Topology rows are named by the board and grouped by computer, under the host's name for a host-stamped link (§6) |
| 7   | Session stopped          | See the stopped-session copy below.                                                                                                                                                                                                                                                                                                                                                                              | "Session saved. I wrote this from what the session had: 14 parts, 2 cameras and a lidar." / "The drop at 02:14 shows only on head_cam. The encoders say the gripper closed." / "There is one earlier session, so I compared them. With none, I leave that out." Buttons: Go to 02:14, Show what changed | The bench stays live when a recording stops; a new chip appears in the sessions bar; clicking it opens the session view                               |
| 8   | Replaying a recording    | Header "File · run_0412.mcap · 2 findings". Twin "Driven by the recording", Actuators, Camera "recorded video · from /camera/image", Raw channels window (3), a window "This recording" ("run_0412.mcap · 6 min 12 s", "14 topics · 11 mapped to parts", "Recorded outside Solus (ROS 2 bag)", "A recording never creates a part"), a scrubber "Replay · 1x speed" with red marks for findings, "02:14 / 06:12". | "This bag has 14 topics. 11 map to parts you already onboarded, so their windows opened on their own." / "3 have no part. /joint_states[2] looks like elbow, so I can map it. The other two stay raw. A recording never creates a part." Buttons: Map to elbow, Leave raw                               | File · <name>; This recording; Raw channels; the scrubber; part windows of mapped parts; recorded video and scans                                     |

The `SOL says` column is the design's example wording: only state 1's line is fixed copy (the sidebar's
greeting on an empty bench,
`Nothing is on the bench yet. Press the plus to add hardware you have onboarded, a CAD node, a Simulation scene or a recording.`);
the rest is what SOL writes.

State 5's chip is built from P7: the camera window (wrist_cam) carries `SOL is watching` while a
look reads it (§6, Camera, "The "SOL is watching" chip").

## 13. Motion

- A window enters with `sol-fade-rise` 220 ms when a part is added in this visit: the grid keeps
  its own mount time, and a window enters only for a part added while that grid shows. A window
  restored from storage, or redrawn when the person comes back to the screen, does not animate.
  Other windows move only to fill the next slot.
- The add menu: `popover-in` 160 ms.
- The REC dot: `sol-pulse`.
- Reduced motion: fades only, no movement, instant scroll.

## 14. Keyboard and labels

- Every control is a button, a select or a tab with a name. The signal select is named
  `Signal for <part>`; a tag is a button named `Finding F1`.
- Escape closes the menu, the picker, the findings list and the confirm, and returns focus to what
  opened it.
- Arrow keys move in the picker list and the tabs.
- The Record timer is `role="timer"`.

## 15. Empty and error states

All in the header's message slot (§3):

- a part read that failed: `The bench could not load its parts.` with `Retry`;
- a blocked stream: `Live data is blocked for this account. Ask your team owner.`;
- reconnecting: `Reconnecting. Values update every few seconds until then.`;
- the session list kept on screen while stale (§3, from P5b):
  `Reconnecting · last update 12 s ago` (role `status`; its spoken words are the fixed
  `Reconnecting. The bench shows its last update.`), only with something on the bench;
- a start refused with `device_busy`: `Something else is using <board>.`, or the server's sentence
  `<program> is using this port. Close it, then try again.` when it names the program holding the
  port; - a start refused with `too_many_sessions`: `This project already has as many sessions
running as it can. Stop one first.`;
- the two save lines of the window model (Appendix A):
  `The bench is full. Take something off first.` and
  `This bench could not be saved on this computer.` (role `status`);
- a recording of the person's own that ended without their stop (role `status`), said only when one
  read of the runs 2.5 s after the session list stopped naming it (no poll) shows the run ended, by
  its status: `The recording reached its size limit and was saved.` (truncated), `The recording
ended and was saved.` (completed) or `The recording stopped when its connections ended. What it
captured was saved.` (interrupted). A read that shows the run still running, does not list it, or
  fails says nothing. A stop the server refused does not count as the person's stop. The line leaves
  when that recording is seen running again, and at the person's next act after the 1.5 s guard
  (§3), once it has been on screen. An act before the runs read answered leaves the read to decide.
  A line that came while a recorded session was open (the run view's slot shows refusals only) is
  shown when the person goes `Back to live`, and leaves at their act after that. The same holds
  while a line before it holds the slot (a refusal, the blocked stream): the line is shown when the
  slot frees, and leaves at the person's act after that. A blocked stream that comes after the line
  was shown is not the person's act: it hides the line, and the line is shown again when the slot
  frees.

An error has role `alert`; a save line has role `status`. The slot shows one line: a refusal
(an add, a take-off or a recording the server refused; with two at once, in that order) first,
then the blocked stream, the recording that ended by itself, the stale session list, the failed
part read, the two save lines, and reconnecting (from P5b; before it the failed part read came
second). In an outage both the list and a part read fail: the stale line then holds the slot,
and the failed part read with its `Retry` shows once the list is read again. The stale line
stands in for the realtime `reconnecting` line while both hold. A refusal answers the person's last act
(`actions/useBenchRefusals.ts`): it leaves the slot at their next act on the bench (an add,
opening or toggling the add menu, a picker row, a take-off, Record, opening a recorded session,
`Back to live`) and when the failed-read
line or the blocked line arrives after it.

Outside the slot:

- the findings read failed: `Findings unavailable` with `Retry`, in the findings chip's place
  (§3, §10);
- **Camera not opened** (from P5), in the camera's window (§6): no pick yet, the pick prompt
  `Pick the camera on this computer`; a camera that does not open,
  `Solus could not open the camera. Another app may be using it.`; a link that failed,
  `This camera is not reaching Solus. Take it off the bench and add it again.`;
- **No camera on this computer** (from P5): the camera's window reads
  `No camera is connected to this computer.` in place of the pick select, and the add menu's
  camera row reads `no camera on this computer` with no button (§7);
- **The part's own camera not found** (from P5C), in the camera's window (§6, "The part's own
  camera"): not plugged in, `This part's camera is not plugged into this computer.` (a part found
  by its port: `This part is the camera in USB port <port>, and no camera is plugged in there. Plug it back into that port.`)
  with `Look again`, and nothing opens; a part found by its port and not yet confirmed on this
  computer, `This part is the camera in USB port <port>. <label> is in that port now. Use it if it is the same camera.`
  with `Use this camera`, and nothing opens before it; no tie,
  `Solus cannot tell which camera on this computer is this part's. Pick it yourself.` above the
  pick prompt; a computer that gives no ports,
  `This computer does not say which USB port a camera is in. Pick the camera yourself.` above the
  pick prompt. The add menu's row of a part whose camera is not plugged in reads
  `its camera is not plugged in` with no button (§7);
- **Video is not being recorded** (from P5), in the camera's window while a run records:
  `Video is not being recorded: the encoder stopped. The measures go on.`; in the session view,
  `Video stopped at <t>.` when the run's video stopped early (§11a, V12);
- no project open: the screen is one empty state, title `Live Bench watches connected hardware`,
  body `Open a project to see connected hardware telemetry.`, status `NO PROJECT OPEN`;
- **Recording with no mapped topics** (from P6): Raw channels window only, plus This recording
  (§6, §11a);
- **A recording file that failed** (from P6), on the sessions bar's pending chip (§11; role
  `alert`, with `Retry`), one fixed line a reason (`BENCH_COPY.recording.failed`, Appendix B):
  `not_a_recording` `This file is not an MCAP file or a ROS 2 bag.`; `too_large` `This file is
larger than 512 MiB, the most Solus opens.`; `short_body` `The upload ended early. Try again.`;
  `unreadable` `Solus could not read this file. It may be damaged or cut short.`; `unsupported`
  `This file uses a compression or encoding Solus does not read yet. Record it without file
compression, or as MCAP.`; `limit_exceeded` `This file goes past one of the limits Solus sets on
a recording.`; `timed_out` `Reading this file took too long.`; `converter_failed` `Solus could
not convert this file.`; `project_cap` `This project holds 20 GiB of recordings, its limit.`;
  `interrupted` `Solus restarted while it read this file. Open it again.`; `filing_failed` `The
recording could not be saved. Try again.` The client's own three refusals (§7) show in the
  message slot.
- **Streaming not set up on a robot computer** (from P10): a start refused with
  `streamer_missing` shows the server's sentence,
  `Live Bench streaming is not set up on this robot computer. Ask SOL to set it up.`; in a robot of
  several brains the computer reads unreachable with that sentence in Topology and the rest opens;
- **No cipher on a robot computer** (from P10): the link runs on SSH only, and Topology's line
  ends `· SSH only: no cipher on this computer` (§6);
- **A recording left on a robot computer** (from P10), read from the session's leftovers
  (bench-sessions.md §17.12, R1), one line each for the person's own:
  `A recording from {date} is still on {computer} ({mb} MB)` with `Pull` and `Delete`. `Delete`
  asks inline first: `Delete the recording from {date} on {computer} ({mb} MB)? It cannot be undone.`
  with `Delete` and `Keep`; nothing is deleted before `Delete`. Recordings of others are counted,
  not named: `{n} other recordings use {mb} MB on {computer}.`
  (`1 other recording uses {mb} MB on {computer}.` when n is 1)

## 16. Not in P2

| What                                                                                                                                                              | Phase |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----- |
| Opening MCAP files and ROS bags; mapping a raw channel to a part; the replay scrubber's own look (C8); P4 replays a recorded session with the timeline's playhead | P6    |
| SOL looking at a camera (`bench.look`, `bench.watch`)                                                                                                             | P7    |
| The twin for linked parts; CAD nodes in the add menu; a node's "Show on Live Bench" (the robot panel's is in, workspace.md); sync per node                        | P8    |
| The Simulation node; Simulation scenes and tests in the add menu (done in P9, below)                                                                              | P9    |
| Robot computers streaming directly (UDP, with SSH as the fallback), and video over that path                                                                      | P10   |

Camera and lidar windows arrived in P5; lidar data arrives with recordings (P6) and robot topics (P10).

From P6: opening an MCAP file or a ROS 2 bag (§7), its pending chip (§11), the session view's
scrubber, This recording and Raw channels in a recording (§11a, §6), and `bench.map_channel`
(`[Map]` shows SOL's card). Still not in P6: picking the robot of a recording on the desktop (the
route takes a `robot_id`; the add menu sends none); the twin's `Driven by the recording` (P8);
SOL looking at recorded pictures (`bench.look`, P7); deleting a recording.

From P8a: the Digital twin (§6), with its F tags (§10) and its pinned version in a recorded
session (§11a V16, the twin's `Driven by the recording`); the add menu's CAD rows and the
scene-model row removed (§7); a CAD node's "Show on Live Bench" (workspace.md §CAD node panel); a
robot kept as Not connected with `[Connect]` (§4, §7). Still not in P8a: sync per node, the twin's
`Source changed · sync in Workspace` badge (P8b); a manual joint, moving side or signal choice for
a CAD twin body (it is drawn unmoved with its reason); server-side pins for a run recorded with
the bench closed.

From P9: the Workspace's Simulation node and its panel (workspace.md §Simulation node), the add
menu's Simulation row (§7), SOL's tests (`bench.save_test`, `bench.run_test`, bench-tools.md §11
and §12) and the scene turn, whose session the bench adopts as every SOL-started session (Appendix A).
A test's session is an ordinary SOL-started sim session on the bench, with its recording named
`Test · <name>`. From P9H: a test on hardware. Each test row's `[Run on hardware]` asks SOL to run
the test in the person's own live session of its robot on the bench (simulation.md §8a, "A test's
run on hardware"); the test opens no session and records nothing, SOL makes the routine call it
answers, the routine's own card is the approval and the header Stop ends it (hardware-onboarding.md,
"The routine card and its Stop"), the routine files its own Run, and the verdict reads
`… · on hardware` on the row. With hardware routines off (the default) SOL answers that the test
can run in sim only. Still not in P9: a `[Run]` on a scene file (§17); Isaac scenes and MuJoCo tests on the bench;
SOL's looks during a sim test (looks skip sim sessions); opening a test result's recorded session
from its row.

From P10: a robot computer streaming directly (UDP, with SSH as the fallback): its Topology line
with the carrier, the fallback, late and refused counts and the video encoder line (§6), live
video and lidar from it in the Camera and Lidar windows (§6), the robot's recording pulled after
a run with its line in the session view (§11a V17), the leftover recordings with Pull and Delete
(§15), and SOL's `bench.install_streamer` card (bench-tools.md §14). A servo bus behind a robot
computer opens with P12 (its driver's read requests only, at most 10 sweeps a second;
bench-sessions.md §1); still not in P10: a carrier toggle in Topology (SOL proposes the card again
with the other choice); VP8 video, JPEG stills and CAN frames in a robot's recording; live lidar
for SOL's looks.

Full-rate recording and the session view arrived in P4.

One time axis arrived in P3: the links' clock, delay, resets and wraps, the Topology clocks line
and delay, the footer's clock word, host names in Topology (§6).

Also not built: the design's docked-panel details of SOL (§17).

## 17. Differences from the design

- No docked panel details (the Hide strip, the unread count, the "N new" chip, the 320 px band).
- The narrow-width bands are thresholds on the bench column (720 and 560 px), not on the app
  window, so with the sidebar overlaid a window between 900 and 1099 px still shows span-2
  windows.
- A Data check window whenever something is live (the drawing shows it only in C3) and a Topology
  window from the first live link (the drawing shows it from C4).
- The scene window (retired in P8: the Digital twin, §6).
- A since-boot clock's offset is shown as the local time it read zero (`zero at 14:02:11`), a
  recorded one's as an offset (`offset +25 d 3 h`): an offset of 56 years would tell nothing.
- A computer's host-stamped rows sit under the host's name when the graph records one; its
  device-stamped rows sit under `This computer`.
- `This computer` instead of `This laptop` (it may be a desktop, and a teammate's row is not this
  one).
- Informational add-menu rows.
- The band turns red while an open finding names that channel, not on any excursion (the bench
  detects nothing).
- A tag never changes once shown, so a finding that joins later can have a higher number than an
  older one.
- In P2 a connection is stopped when its session has no part left on the bench, not board by
  board.
- The `On the bench` marker, the picker-row tag and the IMU group select are additions.
- The stopped notice (state 7, from P4): SOL's words come from the stored write-up (bench-runs.md
  "What SOL writes on stop"), with no model call on that turn:
  `Session saved. I wrote this from what the session had: <parts>.` (`1 part`, `14 parts`), up
  to three of its what-happened lines, its first finding line with its time (`02:14.3 · …`),
  and `There is an earlier session, so I compared them.` only when a comparison is shown; Guide
  mode adds `Open the session from its chip to see the timeline.` and the write-up's
  what-happened Guide line. A write-up still being written after 20 s goes to the model as in P2. From P5 it also counts cameras, the distinct devices of the visible manifest's `camera` sensor rows: `Session saved. I wrote this from what the session had: 14 parts, 2 cameras.` (`1 camera`), the same in both modes; lidars wait for P6. There is no
  `[Go to 02:14]` button and no `[Show what changed]` button on the notice (an answer written
  without a model carries no actions); the session's chip opens the session view, where both
  exist.
- The session view's timeline rows are drawn from the run's overview, grouped by the part
  view's sub-assembly (a part with no visible view: one group), built on the desktop (§11a).
- Built from the written section, not the canvas; the SOL lines of states 2 to 8 are examples,
  not fixed copy; a click on a tag scrolls (the playhead is P4); camera and lidar parts had no
  window until P5; linked parts have no twin until P8.
- The "SOL is watching" chip (from P7, §6) shows what the bench's 5 s session read says, not each
  moment SOL reads the stream: a look shorter than the read may not show.
- The Set limits form (§6) is P5's own: the design draws no control for the measure limits, and
  decision 25 says the person sets them from the window. It goes to the next design sync.
- The Cameras window spans 4 (two 2-span bodies side by side); the design lists a camera at span
  2 and shows the group without a span.
- State 8 (from P6): the header reads `File · <name>` with the recording's findings chip; This
  recording, Raw channels and the part windows show on open, before Replay. The design's "Twin ·
  Driven by the recording" waits for P8, and the recording's robot is not picked in P6. The
  design's `Map to elbow` / `Leave raw` are the `bench.map_channel` card in the SOL thread (its
  buttons `Map` and `Leave raw`); a Raw channels row's `[Map]` only shows that card.
- A recording's channel names are its topics (`/joint_states/elbow` for a joint), not the
  design's `/joint_states[2]`.
- From P8: the twin's meta shows no `v12` and a CAD source shows no version at all, only when it
  was synced (`workspace · synced 3 days ago`): the connector records only an opaque microversion
  id, which would mean nothing to a person (ground rule 8). The Scene window of P2 is retired; a
  robot with no CAD links draws its scene model as its twin.
- From P8: the add menu's CAD rows read `assembly` or `part`, not the design's
  `assembly · 14 bodies` (counting leaves would walk every row); the Workspace CAD node panel's
  header shows `14 bodies · 5 joints` from one twin read of the node.
- From P8: a call cost reads `up to N` (an upper bound; a smaller number is the usual outcome),
  not the design's "about 14 … API calls" (shown with sync per node, P8b).
- From P8: a twin joint moves only for a position in an angle or a length; a position in `%` or
  with no unit places nothing and says `position in %: not an angle or a length`, because nothing
  stored says which angle 0 % and 100 % are.
- From P9: a scene FILE has no `[Run]` of its own. The files the person's sim folders hold are
  listed in the Simulation panel as text (`Scenes in your sim folders`), and `[Run]` sits on the
  project's stored simulation models: a picked scene reaches SOL as a stored node's id, never a
  path or a name (decision 40, 9.2), and a world file is not a stored node. `[Run on Live Bench]`
  lets SOL list the person's worlds and ask.
- From P9: the add menu's Simulation row only opens the Simulation node; it lists no scene and no
  test (the row's own sub-line, `They are added from the Simulation node.`).
- From P10: the Design draws a robot computer's Topology line as
  `Jetson Orin: UDP 200 Hz · 0.1% lost`; the built line adds the delay, as every link's does, and
  a video encoder line under it (`video: x264 (software) · 12% CPU on the robot`), because the
  person's words ask to say which encoder was used.
- From P10: a robot computer's camera draws on a canvas with the footer
  `{fps} fps · {width} x {height} · {encoder} on {computer}`, not the `<video>` of a camera on
  this computer: the robot's units are decoded in the app, newest frame only. A robot computer's
  camera has no measures on the laptop yet: its measure row is left out while there is none, so a
  playing picture never reads `no data yet`; the footer still says so before the first frame.

---

## Appendix A — The window model in local storage

What is on the bench is a window model kept per person and project on this machine
(`features/bench/layout/benchLayoutStore.ts`).

- **Key:** `'solus.bench.layout.v1:' + JSON.stringify([email, projectId])`, `email` being
  `useAuthStore` `user?.email` lower-cased. With no email nothing is read and nothing is written:
  the bench works in memory for that visit, so two accounts without an email never share a bench.
- **Value:** `BenchLayoutV1` as JSON (Appendix C). Bounds: raw length at most 65,536 characters;
  `items` at most 64, ids are UUID strings except the one `scene` item whose id is `'scene'`;
  `part_ids` only on a `robot` item, 1 to 64 UUIDs; `picks` at most 256 entries, key a part id or
  the literal `actuators`, value a signal name of 1 to 128 characters (for an IMU window the value
  is a group word, `orientation`, `quaternion`, `accel` or `gyro`, or a signal name); `adopted`
  at most 200 session ids; `derived` at most the three keys, each a finite number.
- **What an item means:** `robot` is the whole robot, or only `part_ids` when present (a plain
  connection is a `robot` item whose only row is the robot's own); `part` is one part; `session`
  (id a session id) is everything that session resolves, used for a session with no robot or part
  subject (a simulator scene, a raw device, a dev recording); `scene` is the scene model window
  of P2, retired in P8 (it still reads and is drawn as nothing); `cad` (from P8; P2 wrote none) is
  one CAD node, id the node's UUID, drawn as a root of the Digital twin. A `cad` item reaches no
  part, starts no session and is accepted everywhere a `robot` or `part` item is (the shell's
  hand-off, the add menu, the picker, taking off).
- **Read rule:** parse strictly. A value that is missing, too long, not JSON, of another
  `version`, or that breaks any bound is discarded whole and the bench starts empty; reading never
  throws. One thing is repaired: an item whose `kind` is not known to this build is dropped by
  itself and the rest is kept, so a later phase can add a kind inside `v1`.
- **Migration rule:** adding an item kind or an optional key is additive inside `v1`. Any other
  change of shape uses a new key (`solus.bench.layout.v2:`), reads `v1` once when it has no value
  of its own, and leaves `v1` in place.
- **Write rule:** a change that would break a bound, or whose serialised value would pass 65,536
  characters, is refused: the store keeps its last value, sets `full`, and the header shows
  `The bench is full. Take something off first.` `adopted` is trimmed to its newest 200 on every
  write. Then `localStorage.setItem` in a `try`; a failed write sets `saveFailed` and the header
  shows `This bench could not be saved on this computer.` (role `status`).
- **A SOL-started session joins the model once:** a session with `mine === true`,
  `started_via === 'sol'`, status not `ended`, whose id is not in `adopted` adds an item with
  `via: 'sol'` (`subject.kind` `robot` → a `robot` item for `root_id`; `part` → a `part` item;
  `parts` with a `root_id` → a `robot` item with `part_ids`; `parts` without one → a `part` item
  per id; anything else → a `session` item) and its id goes into `adopted` only when the bench
  took the item; a session a full bench refused is tried again at a later read of the session
  list. Taking that item off later does not bring it back. A session started any other way
  (`bench`, `hardware`, `sim`, `api`) is never adopted: things reach the bench by the add menu, "Show on Live Bench" and SOL
  only.
- **Adding never replaces:** an item already on the bench is left as it is; adding parts of a
  robot that is on the bench with `part_ids` widens the list; adding the whole robot drops
  `part_ids`. A widened item carries the `via` of the add that widened it; `added_at` stays. An
  add that changes nothing leaves the item untouched.
- `derived` holds when each derived window (Topology, Data check, Raw channels) first appeared, so
  it keeps its slot (§5). It is cleared when the bench becomes empty.
- `twin_at` (from P8, optional, top level): the time the Digital twin window first appeared, so
  it keeps its slot (§5); set when the twin read first has a root, cleared when it has none. It is
  additive inside `v1` (an older build ignores it); it is not a `derived` key and not a `via`
  value. A stored model without it reads.

## Appendix B — Client rules

### One realtime source and the client ring

- `features/bench/BenchRealtime.tsx:useBenchRealtime` stays the only producer of the live ring
  (the replay source below feeds only a run's own ring) and keeps its return shape (`BenchRealtimeData`). It hands every WebSocket frame to the ring, runs a REST fallback
  (below), and takes an option `extraDeviceIds` that the fallback reads too. The screen passes
  the devices that stream with no session (from `useExternalBenchDevices.ts`, which the screen
  keeps mounted) merged with the devices the scene window's models are bound to
  (`scene/sceneDeviceIds.ts:useSceneDeviceIds`), each id once. So a part fed by a producer with no
  session still shows its data, and the scene window reads its joint values through this one
  source: it publishes its bound devices while it is mounted and not paused, and polls nothing
  itself. From P8 the scene window is retired: the scene-model twin's scene panel (§6 Digital
  twin) publishes its model's bound devices the same way (`useSceneDeviceIds` stays in
  `extraDeviceIds`), and a CAD twin publishes none (its bodies move from the parts already on the
  bench, whose devices the source already reads). The bench does not read the anomaly events route (`/bench/events`): `events` and
  `eventsFailed` are filled only for a caller that passes the option `events: true`, and the
  bench passes none. The screen hands it the shown session list (the last good one while stale,
  §3), so a failed read of the list closes no socket. The Live Bench widget, in the Workspace widgets view, is not under the
  bench's provider and reads over REST (workspace.md §Widgets). No other code on the bench polls
  telemetry.
- **REST fallback.** While a session's socket is not ready and not `blocked`, it reads
  `GET /bench/device-recent` (`getBenchDeviceRecent`) for that session's device ids, and for the
  extra ids no open session holds, 16 ids per call, every 2.5 s measured from the start of the
  last cycle, one cycle at a time; a cycle that took longer is followed at once by the next. A
  `blocked` session (live data access unavailable) is never polled. A 401 or 403 stops the
  fallback for that session until the scope changes and clears its rows. Any other failure
  doubles the wait, up to 30 s; a success resets it to 2.5 s. The rows the fallback read count in
  `devices` for a device no ready socket holds; a ready socket's row wins. A row kept by a socket
  that is not ready gives way to the fallback's row for that device; when the fallback row is
  unresolved and the kept row is resolved, the fallback row keeps the kept row's resolution. So
  `devices` holds one row per device, with the fallback's fresh points. A group's rows are forgotten when it leaves the
  fallback (its socket came up). `ready`, `blocked` and `receivedAt` come from the sockets only.
  A session's socket reconnects after 1, 2, 4, 8 and 16 s. It stops after five failures in a row (a
  valid frame starts the count again) and at once on a refused frame or a scope or auth refusal
  (close codes 1008, 4400, 4401, 4403, 4404); a normal close (1000) reconnects.
- **The ring** (`features/bench/data/benchSampleRing.ts`):

  ```text
    RING_MAX_POINTS = 2048; RING_MAX_AGE_MS = 120_000; RING_MAX_SERIES = 1024; RING_STALE_MS = 3000
    RING_CLOCK_STEP_MS = 5000
    benchSampleRing.ingest(scope: string, devices: readonly BenchDeviceRecent[], receivedAt: number): void
    benchSampleRing.series(deviceId: string, signal: string): RingSeries | null
    benchSampleRing.signals(deviceId: string): readonly string[]
    benchSampleRing.reset(): void
    useBenchSeries(deviceId: string | null, signal: string | null, windowMs?: number)   // default 8000
        => { values: number[]; last: RingPoint | null; lastArrival: number | null; rateHz: number | null;
             unit: string | null }
  ```

  A series is keyed by `deviceId + '\u0000' + signal`. `ingest` appends points newer than the
  series' last `t` (same or older `t` is dropped), trims to 2048 points and to 120 s behind the
  newest point, sets `lastArrival = receivedAt` when at least one point was appended, drops the
  least recently fed series past 1024, and clears everything when `scope` differs from the last
  one. A frame whose clock steps back by more than 5 s (between two of its points, or its newest
  point against the series' last `t`) starts the series again from the new clock; a smaller step
  is a late point and is dropped. A series keeps the unit of its newest point (`unit`, null when
  the sample stated none). `signals(deviceId)` lists the signals the ring holds a series for, for
  one device. It filters nothing by wall clock. A version counter in a small Zustand store is
  bumped at most four times a second; `useBenchSeries` re-reads on it. `rateHz` is the points of
  the last 5 s divided by 5 (null under two points); it is never shown as a device's rate (§6).

- **The ring's scope is its own:** `JSON.stringify([projectId, identity, generation])`, with
  `identity` the account (`status` and `email`) and `generation` the workspace session
  generation. It does not hold the access token or the list of sessions: a second session
  starting, a session ending or a token refresh keeps every series and every `lastArrival`, which
  is what lets a stopped part read `last data 4 s ago`. The ring also resets itself when the
  account changes (one `useAuthStore.subscribe` at module load), so after a sign-out or an
  account switch on a shared machine it holds nothing
  of the previous person's.
- **Rings per instance and the replay source (P4).**

  ```text
    createBenchSampleRing(): BenchSampleRing      // { ingest, series, signals, reset, useVersion }: the code above,
                                                  // per instance; each ring has its own Zustand version store
    benchSampleRing = createBenchSampleRing()     // the live ring; every existing import keeps working
    useBenchRingVersion = benchSampleRing.useVersion   // stays exported: the live ring's store
    BenchRingContext = createContext<{ ring: BenchSampleRing; driven: 'live' | 'recording' }>({ ring: benchSampleRing, driven: 'live' })
    useBenchRing(): the context value
    useBenchSeries(deviceId, signal, windowMs?): reads the context's ring
  ```

  The session view's Replay (§11a, V7) is a second, run-scoped producer of a ring: it makes one
  ring per open run with `createBenchSampleRing()` and feeds it from `getRunWindow` reads around
  the playhead, never the live ring, which keeps taking live data while a session is open. A seek
  backwards resets the run's ring. `useBenchRealtime` stays the only producer of the live ring.

- **A part's signals** (`data/benchPartSignals.ts:resolvePartSignals(view, devices, held?)`,
  `held` defaulting to `benchSampleRing.signals`): every signal of a live device whose
  `resolved_entity_id` is the part (display, range and role from the frame; unit from the part
  view's channel of that name), one entry per signal name, from the device whose series has the
  newest point (the first on a tie); then every signal the ring still holds under one of the
  part's `device_keys`, on the first key that holds it (`live: false`; the part view's channel
  metadata when it lists the signal, else a plain plot with no unit, range or role), skipping a
  key a live device now resolves to another part (an unresolved device, such as a sim alias the
  recent read cannot resolve, skips nothing); then every declared channel neither live nor held
  (`live: false`, keyed on the first device key). So a part whose session ended keeps its greyed
  window and its last signals while the ring holds them. A signal named `commanded_<q>` is not an
  entry of its own when the part also has `<q>`: it becomes that entry's `commanded`. The label is
  the sentence-case quantity; two entries that would share a label keep the full channel name. Order: `primary`
  role first, then declared order, then name.
- **Checks** (`data/useBenchChecks.ts:useBenchChecks(projectId, sessions, benchSessions?)`): one
  `fetchSessionChecks` (`GET /bench/sessions/{id}/checks`) per live session the caller sees,
  re-read on each session poll (5 s), one cycle at a time; returns
  `{ bySession, byPart: Map<string, PartCheck>, assessed: boolean, failed: boolean }`. `failed` is
  true when a live session of `benchSessions` (the screen passes the sessions the bench carries;
  absent, every live session) holds no checks because its latest read failed. So Data check never
  says the checks could not be read because of a session that carries nothing on the bench. A
  later failed read of a session that holds checks keeps them. The decoder reads a reference with no `judged` key as
  not judged, and a part with no `set_aside` key as 0 (bench-sessions.md §8). The windows and the Data check window read it from props: no
  window reads checks itself.
- **Part views** (`data/useBenchPartViews.ts`): one `GET /bench/part-views` read with no
  `root_id`, shared by the menu, the picker and the windows; read again when the session
  signature changes and after an add, a take-off, a recording stop and the end of a SOL turn on
  the bench.
- **Record's own start** (`actions/useBenchRecording.ts`, from P5b). The start answer is the
  timer's base until the session list shows the recording. A fresh list that has had two polls
  (10 s) to show it and did not ends it. That end is not the person's act: the ended line and
  the 1.5 s Record guard follow, as for a recording the list showed and then lost (§3), unless
  the person's own stop of it is under way. A stale list (§3) never ends it by time: only a list
  that shows the recording does, and that says nothing. While it stands in, the hook's `own`
  names the run and the sessions its start posted; `actions/benchOwnRecording.ts:withOwnRecording` lays it over the list the
  take-off plans from (§9).

### The derived window kind

```text
  deriveWindowKind(channels: readonly { name: string; display?: string | null }[]): WindowKind
```

Pure, deterministic, never stored, never reads a category, a role or a model name. With
`quantity(name)` = the text after the last `.`, lower-cased, without a leading `commanded_`, and
without one trailing `_x`, `_y`, `_z` or `_w`:

1. any `display === 'video'` → `camera`
2. any `display` of `scan` or `points` → `lidar`
3. any `display === 'orientation'`, or a quantity among `roll`, `pitch`, `yaw`, `orientation`,
   `quat`, or both `accel` and `gyro` among the quantities → `imu`
4. any `display === 'angle'`, or a quantity `position` → `actuator`
5. otherwise (bare column names, no channels) → `scalar`

A part's channels here are its part view's channels together with the signals the ring still holds
under its device keys (`layout/benchBoardModel.ts:benchParts`, each name once). So a part whose
session ended keeps its window kind while it is on the bench, though its part view no longer lists
the live channels it streamed.

The kind rules are unchanged in P5. A `camera` or `lidar` part got no window in P2; from P5 it has
its window (§6: Camera, Cameras, Lidar). A camera that is not a part gets no window and no stream.
An accelerometer alone is a scalar window. A lone board with bare column names is a scalar window
until its config declares a display.

### The finding tag rule

```text
  assignFindingTags(findings: readonly TaggedFinding[], previous?: ReadonlyMap<string, FindingTagName>): Map<string, FindingTagName>
```

- Order: `at` ascending (live: `Date.parse(first_seen)`), ties by `id` ascending.
- Without `previous`: `F1`, `F2`, … in that order.
- With `previous`: an id that has a tag keeps it; new ids take the next numbers after the highest
  previous number, in order. A finding that leaves the list frees nothing: numbers are not reused
  inside a scope. So inside a live scope a tag never changes once shown, and a finding that joins
  the scope later (a part with an older open finding is added) gets a higher number than its time
  alone would give: stability wins over strict time order (§17).
- Scope: live, the bench's findings (§10): the open findings that have at least one subject among
  the parts on the bench, and those whose `robot_id` is a robot on the bench as a whole (its item
  picks no single parts; a lone part is its own robot); the scope starts fresh (no `previous`)
  when the project or the account changes, when the bench becomes empty, and when a recording of the
  person's own sessions starts, whoever started it (the header, SOL, another surface); a recording
  already running when the bench opens does not start the scope afresh. A recorded session's
  scope is its own findings, ordered by their first occurrence, with no `previous` (from P4,
  §11a V2). It lives in the recorded session's own focus store, so a hover in the session view
  never renumbers or rings the live bench's tags:

  ```text
    createFindingFocusStore(): UseBoundStore<StoreApi<BenchFindingFocusState>>
    useBenchFindingFocusStore = createFindingFocusStore()     // the live one; the auth reset stays on it
    FindingFocusContext = createContext(useBenchFindingFocusStore)
    useFindingFocus<T>(selector): reads the context's store   // FindingTag and BenchWindowFrame read through it
  ```

- A tag is a display index. It is never sent to the server and never stored.

### The grid

```text
  layoutBenchWindows(input: { empty: boolean; parts: readonly BenchPart[]; sceneAt: number | null;
                             derivedAt: Partial<Record<DerivedWindow, number>>;
                             liveLinks: number; liveSessions: number; rawChannels: number;
                             view: BenchView }): BenchWindowSpec[]
```

- Every window has a slot time (`slotAt`) and the windows are in slot order, oldest first, ties by
  `key`; the add tile is last. A part window's slot is its part's `addedAt`. The `actuators`
  window (two or more actuator parts) takes the earliest `addedAt` of its parts. `scene` is
  `sceneAt`. A derived window (`topology` when `liveLinks > 0`, `datacheck` when
  `liveSessions > 0`, `raw` when `rawChannels > 0`) takes its time from `derivedAt`; one that has
  none yet sorts after every other window (in the order topology, datacheck, raw) and the store
  records the time of that first render.
- **From P8.** A `twin` spec (base span 3) exists when the twin read has at least one root; its
  slot is `twin_at` (Appendix A), and at equal slot time it sorts before part windows: the one
  stated exception to the `key` tie-break. `layoutBenchWindows` draws no `scene` window: P8-13
  keeps `sceneAt` as an optional input that is ignored, and P8-18 removes it with its last caller,
  so at the end of P8a the input has no `sceneAt`.
- From P5 a `camera` part and a `lidar` part each produce a spec of their kind (base span 2). Two
  or more `camera` parts produce one `cameras` spec instead (base span 4), as two or more actuator
  parts produce one `actuators` spec: it takes the earliest `addedAt` of its parts and lists its
  cameras in bench order. In a run view the result is one `run` window and nothing else.
- `empty` is true when the bench holds no item (an item that reaches no visible part still counts
  as one). With `empty` and no window, the result is exactly
  `[{ kind: 'add', base: 6, span: 6, empty: true }]`. Otherwise the add tile has base span 2 and
  no `empty`, also when nothing else shows.
- Base spans and packing as in §5.
- `actuators` groups: one group per `subassembly` (name, parts in bench order), parts without one
  in a last group named `Other`; when no part has a sub-assembly, or all share one, there is one
  group and no tabs.

### Fixed copy

Every fixed string and formatter of §3 to §15 lives in one frozen const,
`features/bench/benchCopy.constants.ts:BENCH_COPY`. Components import it; nothing else is
exported from the file. Its keys:

```text
  empty      { title, sub }
  noProject  { title, body, status }
  add        '+ Add'
  status     { live(n), waiting, off, ended, run(name) }
  findings   { chip(n), listTitle, tag(tag), more(n), moreLabel(n), unavailable, opening, notFound }
  record     { idle, timer(seconds), why, ended: { truncated, completed, interrupted, unknown } }
  header     { saveFailed, full, loadFailed, retry, blocked, reconnecting, busy(board),
               stale(ms), staleSpoken }     (the last two from P5b, §3 the session list, stale)
  picker     { label(names, more), wholeRobot(name), takeOff, gone, mixed(connected, total) }   (P5: camera and lidar left)
  window     { kinds: Record<BenchWindowKind, string>, titles: { topology, datacheck, raw(n), scene, actuators(n) },
               part(name, model), group(name, n), other(n), signalFor(part), identifying, noData, lastData(ms),
               noSignals, footer(rate, drops, via, clock), clockWord }
  state      { inRange(q), notChecked(q), noLimit(q), noDataYet(q), lastData(q, ms) }
  bounds     { band: Record<source, string>, limitsSource: Record<source, string>,
               phrase: { position, current, temperature, voltage, other }, limits(parts) }
  imu        { groups: { orientation, quaternion, accel, gyro }, rates(x, y, z, unit) }
  topology   { mine, teammate, sim, chain(parts: string[]), health(carrier, rate, drops, lostPct, delayMs, hostClock), lost(pct), dropsUnknown,
               delay(ms, hostClock) (`clock ahead 298 ms` at or below -1 ms unless hostClock: the link's clock state is `host`), ahead(ms), clocks(word, parts), clockWords, moved,
               zeroAt(ms), offset(ms), jitter(ms), wraps(n), resets(n) }
  datacheck  { rateSteady, rateNotChecked, noDrops, dropped(n), dropsUnknown, unitsKnown, unitMissing(n),
               noReference, noReferenceSentence, nothingYet, readFailed, cannotHeading,
               setAsideCamera, setAsideLidar }     (the last two from P5b, §6 Data check)
  raw        { noPart, viewRaw, rate(hz) }
  noTwin     { one, many }
  menu       { title, search, groups: { inGraph, notInGraph, workspace, recordings }, addButton, open, onBench,
               pickParts(names, more), hideParts, sim: { title, sub, open }, onboard, cameraHere, noCameraHere,
               tooManyCameras(max), partCameraHere, partCameraAtPort, partCameraAbsent,
               camerasUntied(n) }     (cameraHere, noCameraHere and tooManyCameras from P5, the last four
               from P5C, §7; a CAD row's words are TWIN_COPY's)
  camera     { pickTitle, pickButton, noCamera, picked(label), change, opening, failed, ended, encoderFailed,
               reconnecting, linkFailed, footer(fps, width, height, behindMs), recordedVideo, videoUnavailable,
               group(n), setLimits, save, cancel, limitLabels: Record<MeasureLimitKey, string>, saved,
               conflict, refused, looking, tiedBySerial(port), tiedByPort(port), atPort(label, port), absent,
               absentAtPort(port), lookAgain, twins(port), pickedTwin(label, port), shared, cannotTell,
               noPorts, numbered(label, n) }     (P5, §6, §11a; from looking on, P5C, §6)
  lidar      { closest(m), footer(hz, points), noScan, noPoints, noScanAtPlayhead }     (P5, §6)
  restart    { title, body(boards), confirm, cancel }
  takeOff    { body(name), last, cameraRecorded(name), confirm, cancel }     (cameraRecorded from P5, §9)
  sessions   { label(n, more), empty, recording(seconds), chip: { today(name, ms), yesterday(name, ms),
               older(day, name, ms), unnamedToday(time, ms) }, all, loadMore, loadFailed, importLabel,
               imported(name), backToLive, opened(when),
               recordedOn(when) }
  session    { line(when, duration, parts), replay, pause, whatHappened, writtenBySol, writing, writeFailed,
               writeAgain, trimmed, findings(n), clickToJump, noFindings, beforeRecording, timeNotRecorded,
               onward(t), onlyBecause, showWhatChanged, whatChanged, tryNext, timeline, timelineSub, hint,
               unmapped, group(name, n, noun), gap(n), capStopped(t), interruptedStopped(t), overviewOnly, recordingOverviewOnly,
               downloadRecording, downloadManifest, downloadFailed, drivenByRecording,
               videoStopped(t), videoGap(n) }     (P4, §11a; the last two from P5)
  look       { watching, watchingFor(left), tooltip(used, cap, calls), notes: Record<LookNote, string>,
               finding: { label, sees, what, hidden }, stopped(looks, calls) }     (P7, §6, §10, §11a)
```

The session view's strings (`BENCH_COPY.session`, P4), exact:

```text
  line(when, duration, parts)            # `Session · ${when} · ${duration} · ${parts}`; when: `today 14:05` | `yesterday 14:05` | `12 Nov 14:05`;
                                         # duration: `3 min 42 s` | `42 s` | `1 h 3 min`; parts: `1 part` | `14 parts`
  replay: 'Replay'; pause: 'Pause'
  whatHappened: 'What happened'; writtenBySol: 'written by SOL'; writing: 'SOL is writing this.'
  writeFailed: 'SOL could not write this.'; writeAgain: 'Write it again'
  trimmed: 'Some lines are about parts you cannot see, so they are left out.'
  findings(n): `Findings · ${n}`; clickToJump: 'click one to jump'; noFindings: 'No findings'
  beforeRecording: 'before the recording'; timeNotRecorded: 'time not recorded'; onward(t): `${t} onward`
  onlyBecause: 'ONLY BECAUSE AN EARLIER SESSION EXISTS'; showWhatChanged: 'Show what changed'
  whatChanged: 'What changed'; tryNext: 'What to try next'
  timeline: 'Timeline'; timelineSub: 'every part, in its own kind of data'
  hint: 'Click a finding to jump to its moment. Open a row to see more of that part.'
  unmapped: 'Not mapped to a part'; group(name, n, noun): `${name} · ${n} ${noun}`
  gap(n): `${n} samples not recorded at full rate`
  capStopped(t): `Full-rate recording stopped at ${t}: the session reached 512 MiB.`
  interruptedStopped(t): `Full-rate recording stopped at ${t}: the API recording it stopped, so nothing after that was saved at full rate.`   # a lost run (V6)
  overviewOnly: 'Recorded as an overview only: the project holds 20 GiB of recordings.'
  recordingOverviewOnly: 'Recording an overview only: the project holds 20 GiB of recordings.'   # the header, while it records (V9)
  spoolUnavailable: "Recorded as an overview only: this computer's recording folder was not available."
  recordingSpoolUnavailable: "Full rate is off: this computer's recording folder is not available."   # the header (V9)
  recordingOverviewOnlyUnstated: 'Recording an overview only.'   # the header, reason unread or unstated (V9)
  downloadRecording: 'Download recording (MCAP)'; downloadManifest: 'Download session file'
  downloadFailed: 'The file could not be downloaded.'
  drivenByRecording: 'Driven by the recording'
  videoStopped(t): `Video stopped at ${t}.`                 # P5, V12
  videoGap(n): `${n} video frames not recorded`             # P5, V12
  videoGapShared(n): `${n} video frames were not recorded here, on one of the cameras.`   # V12, several camera rows; n = 1: '1 video frame was not recorded here, on one of the cameras.'
```

The camera, lidar and add-menu strings (P5), exact:

```text
  camera.pickTitle: 'Pick the camera on this computer'
  camera.pickButton: 'Use this camera'
  camera.noCamera: 'No camera is connected to this computer.'
  camera.picked(label): `Picked by you: ${label}. Two cameras of the same model can swap after you replug them.`
  camera.change: 'Change camera'
  camera.opening: 'Opening the camera'
  camera.failed: 'Solus could not open the camera. Another app may be using it.'
  camera.ended: 'The camera stopped. Check that it is still connected, then take it off the bench and add it again.'
  camera.encoderFailed: 'Video is not being recorded: the encoder stopped. The measures go on.'
  camera.reconnecting: 'Reconnecting this camera to Solus.'
  camera.linkFailed: 'This camera is not reaching Solus. Take it off the bench and add it again.'
  camera.footer(fps, width, height, behindMs): `${fps} fps · ${width} x ${height} · ${behindMs / 1000} s behind`
                                         # numbers through the copy's own formatters; null parts left out
  camera.recordedVideo: 'recorded video'
  camera.videoUnavailable: 'The recorded video could not be read.'
  camera.group(n): `Cameras · ${n}`
  camera.onAway(n): n = 1: '1 camera on: its session is recording'; else `${n} cameras on: their sessions are recording`
                                         # the rail's Live Bench item while cameras run off the page (decision 32)
  camera.setLimits: 'Set limits'; camera.save: 'Save'; camera.cancel: 'Cancel'
  camera.limitLabels: { frame_rate_min_hz: 'Lowest frame rate (Hz)', brightness_min_pct: 'Darkest picture (%)',
                        brightness_max_pct: 'Brightest picture (%)', closest_range_min_m: 'Closest object (m)' }
  camera.saved: 'Saved. The checks use it now.'
  camera.conflict: "The part's settings changed meanwhile. Open them again."
  camera.refused: 'The limit could not be saved.'
  lidar.closest(m): `closest object ${m} m`
  lidar.footer(hz, points): `${hz} Hz · ${points} points`
  lidar.noScan: 'No scan yet. Scans arrive from recordings and robot topics.'
  lidar.noPoints: 'This computer cannot draw the point cloud.'
  lidar.noScanAtPlayhead: 'No scan at the playhead yet.'
  cameraHere: 'a camera is on this computer'; noCameraHere: 'no camera on this computer'   # the add menu (§7)
  window.kinds: camera 'camera', cameras 'cameras', lidar 'lidar'
  takeOff.cameraRecorded(name): `${name} is being recorded. Taking it off the bench stops its video in this recording.`   # §9
  topology.health: the carrier `local` reads 'this computer' (every other carrier as before)
  # from P5C: a camera part's own camera (§6 Camera, "The part's own camera"; §7; §15)
  camera.looking: "Looking for this part's camera"
  camera.tiedBySerial(port): `This part's camera, found by its serial number, in USB port ${port}.`
  camera.tiedByPort(port): `This part is the camera in USB port ${port}. It has no serial number of its own, so keep it in that port.`
  camera.atPort(label, port): `This part is the camera in USB port ${port}. ${label} is in that port now. Use it if it is the same camera.`
  camera.absent: "This part's camera is not plugged into this computer."
  camera.absentAtPort(port): `This part is the camera in USB port ${port}, and no camera is plugged in there. Plug it back into that port.`
  camera.lookAgain: 'Look again'
  camera.twins(port): `More than one camera here has this camera's name, and Solus cannot tell which one is in USB port ${port}. Pick the one in that port.`
  camera.pickedTwin(label, port): `Picked by you: ${label}. This part is the camera in USB port ${port}; Solus cannot check which of the identical cameras you picked.`
  camera.shared: "More than one camera here has this part's serial number, so Solus cannot tell which one it is. Pick it; onboarding them again ties each to its USB port."
  camera.cannotTell: "Solus cannot tell which camera on this computer is this part's. Pick it yourself."
  camera.noPorts: 'This computer does not say which USB port a camera is in. Pick the camera yourself.'
  camera.numbered(label, n): `${label}${SEP}${n}`     # SEP is ' · ': `Twin (1234:5678) · 2`
  menu.partCameraHere: 'its camera is plugged in'     # the add menu (§7)
  menu.partCameraAtPort: 'a camera is in its USB port'
  menu.partCameraAbsent: 'its camera is not plugged in'
  menu.camerasUntied(n): n = 1: '1 camera on this computer is not tied to a part you can see.'; else `${n} cameras on this computer are not tied to a part you can see.`
  # the port is shown only in these window lines; no string carries a serial number or says a camera "has no part"; UI words only, no model sees them
```

**A recording file (from P6)**, `BENCH_COPY.recording` (`features/bench/benchCopy.constants.ts`),
exact:

```text
  menuRow: { title: 'MCAP file or ROS bag', sub: 'Open a recording from a file. A recording never creates a part.', open: 'Open' }
  chip: { uploading: (name, pct) => `${name} · uploading ${pct}%`, reading: (name) => `${name} · reading topics`,
          judging: (name) => `${name} · checking`, cancel: 'Cancel', retry: 'Retry' }
  refused: { empty: 'This file is empty.', tooLarge: 'This file is larger than 512 MiB, the most Solus opens.',
             notABag: 'Solus opens an MCAP file (.mcap) or a ROS 2 bag file (.db3).' }
  failed: { not_a_recording: 'This file is not an MCAP file or a ROS 2 bag.', too_large: 'This file is larger than 512 MiB, the most Solus opens.',
            short_body: 'The upload ended early. Try again.', unreadable: 'Solus could not read this file. It may be damaged or cut short.',
            unsupported: 'This file uses a compression or encoding Solus does not read yet. Record it without file compression, or as MCAP.',
            limit_exceeded: 'This file goes past one of the limits Solus sets on a recording.', timed_out: 'Reading this file took too long.',
            converter_failed: 'Solus could not convert this file.', project_cap: 'This project holds 20 GiB of recordings, its limit.',
            interrupted: 'Solus restarted while it read this file. Open it again.', filing_failed: 'The recording could not be saved. Try again.' }
  unreadableAnswer: 'Solus answered in a way this app could not read.'
  headerFile: (name) => `File · ${name}`
  window: { title: 'This recording', length: (name, words) => `${name} · ${words}`,
            mapped: (n, m) => `${n} ${n === 1 ? 'topic' : 'topics'} · ${m} mapped to parts`,
            outside: 'Recorded outside Solus (ROS 2 bag)', outsideMcap: 'Recorded outside Solus (MCAP)',
            noPart: 'A recording never creates a part', baselineless: 'Judged without a baseline',
            unchecked: (n) => `${n} ${n === 1 ? 'check needs' : 'checks need'} a limit on a part`,
            hint: (robot, n) => `Its topics match ${robot}'s (${n})`, rebased: 'Recorded on simulated time: placed at when it was opened',
            cut: (n) => `${n} more ${n === 1 ? 'channel' : 'channels'} not kept`, refusedNames: (n) => `${n} ${n === 1 ? 'name' : 'names'} Solus does not read`,
            capped: 'Only the first 512 MiB of this recording was kept at full rate',
            longCut: 'Only the first 6 hours of this recording were kept', judgedFailed: 'Its checks could not be run' }
  raw: { title: (n) => `Raw channels · ${n}`, noPart: 'No part', viewRaw: 'View raw', noSeries: 'No series to show', map: 'Map', typeRate: (type, hz) => hz === null ? type : `${type} · ${hz} Hz` }
  camera: { recordedFrom: (topic) => `recorded video · from ${topic}` }
  scrubber: { label: 'Replay · 1x speed', marks: 'red marks: findings in this recording', at: (now, end) => `${now} / ${end}` }
```

**SOL's looks (from P7)**, `BENCH_COPY.look` (`features/bench/benchCopy.constants.ts`), exact:

```text
  look: {
    watching: 'SOL is watching',
    watchingFor: (left: string) => `Watching · ${left}`,
    tooltip: (used: number, cap: number, calls: number) => `SOL looked ${used} of ${cap} times · ${calls} model ${calls === 1 ? 'call' : 'calls'}`,
    notes: {
      cap_reached: "SOL has used this session's looks",
      budget: 'SOL cannot look: your credits or trial limit stop it',
      rate_limited: 'SOL is waiting: too many model calls this minute',
      breaker: 'SOL stopped looking for a minute after failed looks',
      turn: 'SOL waits while it answers you',
      no_picture: 'SOL had no picture from this camera'
    },
    finding: { label: "SOL's look", sees: 'What SOL saw', what: 'What to check', hidden: 'Only the person who added this camera can see what SOL saw.' },
    stopped: (looks: number, calls: number) => looks > 0
      ? `SOL looked ${looks} ${looks === 1 ? 'time' : 'times'} · ${calls} model ${calls === 1 ? 'call' : 'calls'}`
      : `${calls} model ${calls === 1 ? 'call' : 'calls'}`
  }
```

`watching` and `watchingFor` are the camera chip (§6; `left` is `m:ss`), `tooltip` its title,
with a note's words after `·`; `finding` the look finding's strip (§10); `stopped` the session
view's line (§11a, V15). Every look style lives in one sheet, `features/bench/looks/looks.css`
(CSS variables only, no `@media (max-width)`, a reduced-motion block for the chip's pulse). No
model word is ever fixed copy.

**The Digital twin (from P8)**, `TWIN_COPY` (`features/bench/twin/twinCopy.constants.ts`, its own
frozen const beside `BENCH_COPY`), exact:

```text
  title: (names) => `Digital twin · ${joinNames(names)}`        // joinNames: 'a', 'a and b', 'a, b and c'
  meta: (ago) => `workspace · synced ${ago}`,  metaUnknown: 'workspace'
  footer: 'From your workspace · no CAD API calls from here',  footerReplay: 'Driven by the recording'
  noPin: "Geometry is today's; this run has no pinned geometry."
  sceneLive: "A simulation model's 3D view is live only; a recording replays its parts' windows."
  legend: { live: 'live', design: 'design only', finding: 'finding', expected: 'expected pose' }
  designOnly: (name) => `${name}: design only`,  notOnBench: (name) => `${name}: not on the bench`
  lastData: (name, ago) => `${name}: last data ${ago} ago`,  hiddenBody: 'design only'
  notConnected: 'Not connected',  wholeRobot: 'Whole robot'
  reason: { no_stored_geometry: 'No stored geometry for this revision. Sync this node in the Workspace.',
            too_large: 'Too large to draw here (over 8 MiB).', too_detailed: 'Too detailed to draw here.',
            unreadable: 'Its stored geometry could not be read.',
            preparing: 'Preparing geometry', connection_revoked: 'The CAD connection was revoked.',
            no_geometry_here: 'Geometry cannot be made on this server.',
            over_twin_cap: 'Past the 128 bodies or 50,000 triangles a twin draws, or the 128 parts one CAD element gives.',
            not_in_workspace: 'This body is no longer in your workspace.', no_size: 'This body has no size in the synced copy.' }
  binding: { fromMateOrder: "direction from the CAD's mate order", zeroNotConfirmed: 'zero not confirmed',
             zeroOutOfRange: 'zero out of range', noLimits: 'no limits',
             no_joint_frame: 'joint frame not in the synced CAD', two_joints: 'two joints move this body',
             no_position_channel: 'no position signal', two_position_channels: 'two position signals',
             shared_joint: 'two parts drive this joint', two_cad_links: 'linked to two CAD nodes',
             notAPosition: (unit) => `position in ${unit}: not an angle or a length` }
  linkBroken: (name) => `Link broken after sync: ${name} is no longer in the CAD`
  connect: 'Connect'
  sourceChanged: 'Source changed · sync in Workspace'               // P8b shows it
  zero: { title: 'Joint zero', line: 'The angle or length the joint reads when the part reports 0.',
          unitDeg: '°', unitMm: 'mm', save: 'Save zero', clear: 'Clear', repoOwned: "This part's calibration is kept in its repo.",
          reversed: 'Turns the other way (mounted reversed)',
          conflict: "The part's settings changed meanwhile. Save again.",   // a 409 or 412: read again, the entry kept
          refused: 'The zero could not be saved.' }
  teamBusy: 'Geometry is being prepared for your team; it will come.'                              // a 429 twin_mesh_team_busy; re-read every 5 s, 24 at most
  unavailable: '3D is not available on this computer.'                                             // the viewer cannot draw here (no WebGL); the window keeps its words
  menuRow: (kind) => kind === 'assembly' ? 'assembly' : 'part',  onBench: 'On the bench'
```

From P8, `BENCH_COPY.menu.cad` and `BENCH_COPY.menu.scene` (the P2 rows `CAD nodes · coming in a
later update` and `Scene model (URDF or MJCF)`) leave with their rows (§7).

The add menu's P2 row words `MCAP file or ROS bag · not available yet` /
`Opening MCAP files and ROS bags arrives in a later update.` leave in P6 (the action row above).

The picker's `camera` and `lidar` lines (`Camera pictures arrive on the bench in a later update.`,
`Lidar scans arrive on the bench in a later update.`) leave in P5.

**The camera pick store** (`features/bench/media/cameraPicks.ts`, from P5): a Zustand `persist`
store under the local-storage key `solus_bench_camera_picks_v1`, keyed `<email>:<projectId>:<partId>`
→ `{ deviceId, label }`, at most 256 entries (the oldest dropped). The renderer knows the signed-in
person by email only, so the key uses it; a sign-out does not clear the store (another email reads
none of it). Nothing is guessed: a part with no pick shows the pick prompt. Under Replay the pick is
never used.

**A robot computer's copy** (from P10, `features/bench/robotlink/robotLinkCopy.constants.ts`):
every fixed string and formatter of a robot computer on the bench (§6 Topology, Camera, §11a V17,
§15), word for word. Robot link components import `ROBOT_LINK_COPY` and `LINK_ERRORS`; names from
a robot computer (`computer`) are data, rendered as React text only.

```text
  LINK_ERRORS (the server's fixed link sentences, a closed set: a row's error that is not one of them is not shown)
    'The robot computer sent more than agreed.'
    "The robot computer's streamer stopped."
    'The link to the robot computer was lost.'
    'Live Bench streaming is not set up on this computer.'
    "The decoder for this computer's topics could not be confined."
    'Solus only listens to this device: its driver tried to send.'
    'The Solus helper is not installed on the robot computer yet.'      // onboarding's own agent_missing sentence

  ROBOT_LINK_COPY
    topology:
      line: (computer, carrier, rate, lost) => `${computer}: ${carrier} ${rate} Hz · ${lost}% lost`
      carrier: { udp: 'UDP', ssh: 'SSH' }
      fallback: { udp_silent: '· UDP did not arrive', udp_stopped: '· UDP stopped arriving',
                  ssh_only: '· SSH only', no_cipher: '· SSH only: no cipher on this computer' }
      late: (n) => n === 0 ? '' : `· ${n} late`
      refused: (n) => n === 0 ? '' : `· ${n} refused`
      encoder: { hardware: 'hardware H.264', x264: 'x264 (software)', vp8: 'VP8 (software)' }
      video: (encoders) => `video: ${encoders.map((word) => encoder[word]).join(', ')}`
      cpu: (n) => `· ${n}% CPU on the robot`
    camera:
      footer: (fps, width, height, encoder, computer) => `${fps} fps · ${width} x ${height} · ${encoder} on ${computer}`
      noEncoder: (computer) => `No video encoder on ${computer}; numbers only`
    pull:
      progress: (done, total) => `Pulling the robot's recording · ${done} of ${total} MB`
      cancel: 'Cancel'
      filled: (n, seconds) => `Filled ${n} gaps (${seconds} s)`
              // n is 1: `Filled 1 gap (${seconds} s)`
      afterWriteUp: "Pulled after the write-up: regenerate it to include the robot's recording"
      deleted: 'Deleted from the robot computer.'
      stopped:
        run_cap: 'The robot stopped recording: this run reached its size cap.'
        total_cap: 'The robot stopped recording: its recordings reached their total cap.'
        disk: 'The robot stopped recording: its disk is nearly full.'
        session_cap: "Stopped: this run's recording budget is used up; the rest stays on the robot."
        project_cap: "Stopped: this project's recordings reached their cap."
        digest: "Stopped: the pulled recording did not match the robot's copy."
        unreachable: 'Stopped: Solus could not reach the robot computer.'
        converter_failed: "Stopped: the robot's recording could not be converted."
        cancelled: 'The pull was cancelled; the recording stays on the robot.'
    leftovers:
      line: (date, computer, mb) => `A recording from ${date} is still on ${computer} (${mb} MB)`
      pull: 'Pull', delete: 'Delete', keep: 'Keep'
      confirm: (date, computer, mb) => `Delete the recording from ${date} on ${computer} (${mb} MB)? It cannot be undone.`
      others: (n, mb, computer) => `${n} other recordings use ${mb} MB on ${computer}.`
              // n is 1: `1 other recording uses ${mb} MB on ${computer}.`
```

Two sentences a robot computer shows come from the server, not from this file: a start's
`Live Bench streaming is not set up on this robot computer. Ask SOL to set it up.` and a servo bus's
`Another program is talking on this bus on the robot computer: stop it there first.` (one of
`LINK_ERRORS`)

Durations read `4 s`, `3 min`; timers `00:42` and `1:02:07`. Text respects the SOL mode
(`useSettingsStore` `solMode`, Guide or Expert) where this doc gives two wordings; one wording
means both modes.

## Appendix C — Client shapes (`features/bench/benchScreen.types.ts`)

```text
  // wire (mirrors bench-sessions.md §13 and the link rows of §7; decoded strictly by data/benchPartViewsApi.ts)
  PartViewChannel { name: string; unit: string | null; display: BenchChannelDisplay; range: { min: number; max: number } | null;
                    role: 'primary' | 'diagnostic' | null; declared: boolean; live: boolean }
  PartViewBound   { slot: 'nominal' | 'warn' | 'limit' | 'rate'; quantity: string | null; channel: string | null;
                    lo: number | null; hi: number | null; hz: number | null; unit: string | null; source: string }
  PartViewStatus  { kind: 'connected' | 'not_connected' | 'identifying' | 'last_seen' | 'streaming'; at: string | null; session_id: string | null }
  PartView        { entity_id: string; name: string; model: string | null; root_id: string; robot_id: string | null;
                    robot_name: string | null; robot_in_graph: boolean | null; in_graph: boolean; plain: boolean;
                    device_keys: string[]; channels: PartViewChannel[];
                    limits: PartViewBound[]; bands: PartViewBound[]; status: PartViewStatus;
                    subassembly: { id: string; name: string } | null; cad_node_id: string | null; truncated: boolean;
                    cad_link?: CadLinkOut | null }     // cad_link from P8 (bench-sessions.md §13); the decoder always sets it; an absent key reads null
  PartViews       { parts: PartView[]; complete: boolean }
  SessionClockState     = 'host' | 'estimating' | 'aligned' | 'as_sent'
  SessionClockBasis     = 'wall' | 'since_boot' | 'recorded'
  SessionClockStampedBy = 'host' | 'device' | 'unknown'
  SessionLinkClock { state: SessionClockState; basis: SessionClockBasis; stamped_by: SessionClockStampedBy;
                     offset_ms: number | null; jitter_ms: number | null; method: string | null; measured_at: string | null }
  SessionLinkCarrier = 'serial' | 'bus' | 'sim' | 'udp' | 'ssh' | 'local'      // 'local' from P5 (a camera on this computer)
  SessionLink     { source: string; device_ref: string | null; label: string | null; carrier: SessionLinkCarrier | null;
                    status: 'connected' | 'unreachable' | 'stale'; rate_hz: number | null; packets: number;
                    dropped: number | null; lost_pct: number | null; last_at: string | null; resolved: boolean;
                    brain_id: string | null; delay_ms: number | null; resets: number; wraps: number;
                    clock: SessionLinkClock | null }
                    // a P3 key that is absent reads its default; a malformed clock reads null
  SessionStream   { stream_id; part_id; device_id; kind: 'video' | 'scan' | 'points'; codec; width: number | null;
                    height: number | null; fps: number | null; status: 'live' | 'ended'; started_at;
                    ended_at: string | null; end_reason: 'closed' | 'session_ended' | 'refused' | null;
                    units: number; bytes: number }            // P5, bench-sessions.md §15; `clock` and `producer` are not read
                    // decodeSessionStreams(session) (data/benchStreams.ts): session.streams absent: []; at most 32 rows;
                    // each object exactly its keys (clock and producer read and dropped); a bad row throws
                    // cameraSessionsOf(sessions): part id -> session id over the person's own active local_media sessions
  MeasureLimitKey = 'frame_rate_min_hz' | 'brightness_min_pct' | 'brightness_max_pct' | 'closest_range_min_m'   // P5

  // derived kinds
  WindowKind      = 'actuator' | 'imu' | 'scalar' | 'camera' | 'lidar'
  BenchWindowKind = 'actuator' | 'imu' | 'scalar' | 'actuators' | 'camera' | 'cameras' | 'lidar' | 'scene' | 'topology'
                    | 'datacheck' | 'raw' | 'run' | 'add' | 'twin'      // camera, cameras, lidar from P5; twin from P8
                    // 'scene' stays a known kind and is drawn as nothing from P8
  BenchSpan       = 2 | 3 | 4 | 6
  DerivedWindow   = 'topology' | 'datacheck' | 'raw'

  // the window model (Appendix A)
  BenchItemKind   = 'robot' | 'part' | 'session' | 'scene' | 'cad'      // 'cad' from P8: a CAD node, a root of the twin
  BenchItemVia    = 'menu' | 'show' | 'sol'
  BenchItem       { id: string; kind: BenchItemKind; part_ids?: string[]; via: BenchItemVia; added_at: number }
  BenchLayoutV1   { version: 1; items: BenchItem[]; picks: Record<string, string>; adopted: string[];
                    derived?: Partial<Record<DerivedWindow, number>>; twin_at?: number }      // twin_at from P8
  BenchAddRequest { id: string; kind: 'robot' | 'part' | 'cad' }  // the shell's "Show on Live Bench" hand-off; 'cad' reaches the bench from P8

  // what the grid draws
  BenchWindowGroup { id: string | null; name: string; partIds: string[] }
  BenchWindowSpec  { key: string; kind: BenchWindowKind; base: BenchSpan; span: BenchSpan; partIds: string[];
                     slotAt: number; groups?: BenchWindowGroup[]; empty?: boolean }
  BenchPart        { partId: string; itemId: string; addedAt: number; view: PartView; kind: WindowKind }
  BenchView        = { kind: 'live' } | { kind: 'run'; runId: string }

  // the data layer
  RingPoint  { t: number; v: number }                    // t: Date.parse(timestamp), ms
  RingSeries { points: readonly RingPoint[]; lastArrival: number; unit?: string | null }  // unit: of the newest point
  PartSignal { deviceId: string | null; signal: string; label: string; unit: string | null; display: BenchChannelDisplay;
               range: { min: number; max: number } | null; role: 'primary' | 'diagnostic' | null; live: boolean;
               commanded: string | null }                // the `commanded_<q>` signal drawn under this one, else null

  // finding tags
  FindingTagName = `F${number}`
  TaggedFinding  { id: string; at: number }
```

The session client type (`lib/api/resources.ts`): `BenchSession` gains the optional P1 fields
`subject?: { kind: 'robot' | 'parts' | 'part' | 'recording' | 'scene' | 'device'; root_id: string | null; name: string; part_ids: string[] } | null`,
`part_ids?: string[]`, `links?: unknown[]`, `mine?: boolean`,
`started_via?: 'bench' | 'sol' | 'hardware' | 'sim' | 'api'`,
`recording?: { run_id: string; started_at: string } | null`; a new
`PartsRealConfig { provider: 'parts'; part_ids: string[] }`; `CreateBenchSessionInput`'s real arm
becomes `{ mode: 'real'; config: SerialRealConfig | RobotRealConfig | PartsRealConfig; allow_restart?: boolean }`.
From P5: `LocalMediaRealConfig { provider: 'local_media'; part_ids: string[] }` joins the real
config union, and `BenchSession` gains `streams?: unknown[]` (decoded by `decodeSessionStreams`).

The run types the session view reads (P4, `features/bench/runs/runsApi.ts`, additive; decoded
strictly by `runs/runDecoders.ts`: every new key optional where the server may omit it, each
object exactly its keys, arrays at the server's bounds, `schema_version` one of 1, 2, 3,
`recorded_count` a safe integer with no 10,000 cap, a write-up line's text 1 to 300 characters;
bench-runs.md "Manifest version 3"):

```text
  RunSummary.recorded_count?: number | null
  RunSummary.recording_mode?: 'full' | 'overview_only' | null      // RunRead's read-side field
  RunFindingOccurrence { from_at: string; to_at: string; derived: boolean }
  RunFindingCause { kind: string; evidence_for: string[]; evidence_against: string[] }
  RunFindingRecord gains headline?: string | null; occurrences?: RunFindingOccurrence[]; causes?: RunFindingCause[]
  RunOverviewRow { device_id; signal; unit: string | null; count; first_at; last_at; min; max;
                   lo: Array<number | null>; hi: Array<number | null> }
  RunRecordingSegment { artifact_id; index; from_at; to_at; message_count; bytes }
  RunSegmentGap { from_at; to_at; count }
  RunRecordingState { mode: 'full' | 'overview_only'; segments; gaps; bytes; written; dropped;
                      stopped_at: string | null; stop_reason: 'session_cap' | 'segment_limit' | 'writer_failed' | 'interrupted' | null;
                      overview_only_reason: 'project_cap' | 'spool_unavailable' | null }
  RunRevision { what; subject_id: string | null; subject_name: string | null; state; value; label; producer; as_of; reason }
  WriteUpLine { text; fact_ids: string[]; part_ids: string[]; finding_id: string | null; from_ms: number | null; to_ms: number | null }
  RunWriteUp { version: 1; state: 'writing' | 'written'; sol_mode: 'guide' | 'expert'; generated_at; model_made: boolean;
               plan_digest: string; compared_with: string | null; trimmed: boolean;
               blocks: { what_happened: WriteUpLine[]; findings: WriteUpLine[]; comparison: WriteUpLine[] | null;
                         what_changed: WriteUpLine[] | null; try_next: WriteUpLine[] | null } }
  RunManifest.schema_version: 1 | 2 | 3; devices?; overview_bucket_ms?; overview?; sample_cell_ms?; segments?; revisions?
  SensorReference.segment?: { from_at; to_at; codec; producer; width?: number | null; height?: number | null;
                              frame_count?: number | null } | null      // the last three from P5
  RunRecordingState gains (P5, optional, so a P4 detail still decodes) sensor_bytes?; sensor_dropped?;
                      sensor_gaps?: RunSegmentGap[] (at most 64); sensor_stopped_at?: string | null;
                      sensor_stop_reason?: 'session_cap' | 'segment_limit' | 'writer_failed' | 'interrupted' | null
  RunDetail gains recording?: RunRecordingState | null; write_up?: RunWriteUp | null
  RunSignalWindow { from_ms; to_ms; bucket_ms; source: 'manifest' | 'recording' | 'overview'; truncated: boolean;
                    t0: string | null; series: Array<{ part_id: string | null; device_id; signal; unit: string | null;
                    t_ms: number[]; lo: number[]; hi: number[] }> }
  getRunWindow(project, id, ask: { partIds: string[]; signals?: string[]; fromMs?: number; toMs?: number; points?: number }, signal?) -> Promise<RunSignalWindow>
  regenerateWriteUp(project, id, signal?) -> Promise<{ write_up: RunWriteUp; stored: boolean }>
  fetchRunFile(projectId, runId, file: 'recording' | 'manifest', transport?): Promise<Blob>   // sessions/runFiles.ts

  // the session view's model (sessions/recordedSessionModel.ts)
  RecordedRowKind = 'actuator' | 'imu' | 'scalar' | 'camera' | 'lidar' | 'raw'
  RecordedRow   { key: string; partId: string | null; name: string; kind: RecordedRowKind; deviceId: string;
                  signals: RunOverviewRow[]; findingIds: string[] }
  RecordedGroup { key: string; label: string; rows: RecordedRow[]; open: boolean }

  // a recording file (from P6, features/bench/recordings/recordingApi.ts)
  type BagFormat = 'mcap' | 'ros2_db3'
  type ImportState = 'queued' | 'converting' | 'filing' | 'judging' | 'done' | 'failed'
  type ImportReason = 'not_a_recording' | 'too_large' | 'short_body' | 'unreadable' | 'unsupported' | 'limit_exceeded'
                    | 'timed_out' | 'converter_failed' | 'project_cap' | 'interrupted' | 'filing_failed'
  ImportJob { importId; state; name; format; bytes; runId: string | null; reason: ImportReason | null; limit: string | null; createdAt; updatedAt }
  RecordingChannel { deviceId; topic; type; kind: 'scalar' | 'camera' | 'lidar' | 'raw'; count; rateHz: number | null; firstAt; lastAt;
                     signals: string[]; reason: string | null; partId: string | null }
  RecordingTopics { fileName; format; durationMs; rebased; channels: RecordingChannel[]; channelsCut; namesRefused; messagesLate;
                    stop: string | null; judged: 'pending' | 'done' | 'failed'; unchecked; robotHintName: string | null;
                    robotHintOverlap; candidates: Record<string, string[]> }
  RecordingUploadTransport { createXhr?: () => XMLHttpRequest; getToken?; baseUrl?; signal?: AbortSignal }
  uploadRecording(projectId, file: File, onProgress: (sent, total) => void, transport?) -> Promise<ImportJob>
      // the File as the XHR body, application/octet-stream, the bearer, ?name=<encodeURIComponent(file.name)>;
      // upload.onprogress; aborts on the signal; unwraps the envelope (a refusal rejects with its error)
  getImportJob(projectId, importId, client?) -> Promise<ImportJob>
  getRecordingTopics(projectId, runId, client?) -> Promise<RecordingTopics>
  decodeImportJob(raw) -> ImportJob; decodeRecordingTopics(raw) -> RecordingTopics
      // strict: unknown keys and words refused; at most 256 channels, 3 names a candidate
  RECORDING_ACCEPT = '.mcap,.db3'; RECORDING_MAX_BYTES = 512 * 1024 * 1024

  // recorded scans and frames (from P6, features/bench/media/)
  fetchRecordedScans(projectId, runId, artifactId, ask, transport)                       // recordedScans.ts
  decodeScanBody(body) -> { truncated; kind: 'scan' | 'points'; scans: LidarScan[] }      // strict: magic, lengths, at most
                                                                                          // 512 scans, 65,536 points a scan, 4 MiB
  RecordedFrameBody gains codec: 'h264' | 'jpeg' | 'png'   // recordedFrames.ts: the first reserved byte; any other value refuses

  // [Map] (from P6, features/bench/recordings/recordingActions.ts)
  ParkedMapCard { conversationId: string; confirmationId: string }
  findMapCard(<the SOL chat store's state, read only>, deviceId) -> ParkedMapCard | null
      // an undecided confirmation of tool 'bench.map_channel' whose one preview row's `after` equals `ros2 · ${deviceId}`
  showMapCard(card) -> void   // opens the bench sidebar at that conversation; sends nothing

  // SOL's looks (from P7, features/bench/data/benchLooks.ts; bench-sessions.md §7, §16)
  type LookNote = 'cap_reached' | 'budget' | 'rate_limited' | 'breaker' | 'turn' | 'no_picture'
  SessionLooks { used: number; cap: number; cadenceS: number; testRunning: boolean; inFlight: string | null;
                 watching: string | null; watchingUntil: string | null; lastAt: string | null; note: LookNote | null }
  decodeSessionLooks(raw: unknown) -> SessionLooks | null     // undefined/null -> null; strict otherwise (throws)
  decodeModelCalls(raw: unknown) -> Record<string, number>    // undefined -> {}; known kinds, whole counts >= 0
  lookingAt(looks: SessionLooks | null, partId: string, now: Date) -> 'watch' | 'look' | null

  // the looks of the bench's sessions by camera part (features/bench/looks/lookStatusStore.ts, Zustand)
  CameraLooks { looks: SessionLooks; calls: number }          // calls: the session's model_calls summed
  LookStatusState { byCamera: ReadonlyMap<string, CameraLooks>; setFrom(sessions: readonly BenchSession[] | null): void }
  useLookStatusStore; useFeedLookStatus(sessions) -> void     // an effect: setFrom on each new list
  useCameraLooks(partId: string) -> CameraLooks | null
      // setFrom decodes each session's looks and model_calls (a session whose fields do not decode is skipped,
      // logged nowhere) and keys each by the camera part it names (in_flight, else watching, else every camera
      // part of its subject); a new map each time. BenchScreen.tsx feeds it from the session list it already
      // reads every 5 s (useFeedLookStatus(sessions) beside useAdoptSolSessions(sessions)): no second poll.
      // CameraBody mounts <LookChip partId={props.part.partId} />, which reads useCameraLooks; no prop changes.

  // a look finding's note and stills (features/bench/looks/lookApi.ts)
  LookStillView { artifactId: string; at: string; width: number; height: number }
  LookNoteView { findingId: string; lookId: string; cameraId: string; trigger: string; at: string; sees: string;
                 what: string | null; stills: LookStillView[] }
  decodeLookNote(raw: unknown) -> LookNoteView                // strict; at most 3 stills
  getLookNote(projectId, findingId, client?) -> Promise<LookNoteView | null>                 // 404 -> null
  fetchLookStill(projectId, findingId, artifactId, transport?: LookStillTransport) -> Promise<ArrayBuffer>
  LookStillTransport { fetch?: typeof fetch; getToken?: () => Promise<string | null>; baseUrl?: string }

  // the run detail's counts (from P7, features/bench/runs/runsApi.ts)
  RunDetail gains modelCalls: Record<string, number> | null  // from the detail's model_calls; absent or null reads null

  // the Digital twin (from P8, features/bench/twin/; bench-scene.md "The twin", bench-runs.md "The run's twin")
  // twin.types.ts mirrors the server's words and shapes field for field, camelCase:
  TwinRootKind = 'cad' | 'auto' | 'scene_model';  MeshStatus = 'queued' | 'ready' | 'refused'
  TwinReason   = 'no_stored_geometry' | 'too_large' | 'too_detailed' | 'unreadable' | 'preparing' | 'connection_revoked'
               | 'no_geometry_here' | 'over_twin_cap' | 'not_in_workspace' | 'no_size'
  JointKind = 'revolute' | 'prismatic';  BindingStatus = 'bound' | 'not_moved'
  BindingReason = 'no_joint_frame' | 'two_joints' | 'no_position_channel' | 'two_position_channels'
                | 'shared_joint' | 'two_cad_links' | 'zero_out_of_range'
  ZeroState = 'not_confirmed' | 'set' | 'out_of_range';  CadLinkState = 'live' | 'broken'
  CadLinkReason = 'removed_from_cad' | 'link_retracted'
  TwinRoot    { id; name; kind: TwinRootKind; robotId: string | null; sceneModelId: string | null }
  TwinMeshRef { meshId; key; status: MeshStatus; triangles: number | null }
  TwinBody    { cadNodeId; name; rootId; groupId: string | null; parentBody: string | null; jointId: string | null;
                matrix: number[] (16); bboxMinM: number[] | null; bboxMaxM: number[] | null; mesh: TwinMeshRef | null;
                reason: TwinReason | null; linkedPartId: string | null }
  TwinJoint   { id; kind: JointKind; parentBody; childBody; axis: number[] (3); originM: number[] (3); fromMateOrder: boolean }
  TwinGroup   { id; name }
  TwinBinding { partId; cadNodeId; jointId: string | null; channel: string | null; zero: number; direction: 1 | -1; zeroState: ZeroState;
                lower: number | null; upper: number | null; status: BindingStatus; reason: BindingReason | null }
  CadLink     { state: CadLinkState; cadNodeId; name; reason: CadLinkReason | null; brokenAt: string | null }   // Twin.links
  CadLinkOut  { state: CadLinkState; cad_node_id; name; reason: CadLinkReason | null; broken_at: string | null }   // the wire shape PartView.cad_link carries
  Twin        { roots; bodies; joints; groups; bindings; links: CadLink[]; syncedAt: string | null; cut: number; pinned: boolean }
  CadNodeRow  { id; name; kind: 'assembly' | 'part'; sourceName };  CadNodes { nodes: CadNodeRow[]; more: boolean }
  MeshRequestResult { queued: number; ready: number; refused: number }

  // twinApi.ts
  getTwin(projectId: string, roots: readonly string[], parts: readonly string[], client?: ApiClient): Promise<Twin>
  requestTwinMeshes(projectId: string, cadNodeIds: readonly string[], client?: ApiClient): Promise<MeshRequestResult>
  fetchTwinMesh(projectId: string, meshId: string, nodeId: string, runId: string | null, transport?: TwinMeshTransport): Promise<TwinMeshJson>
      // a byte read built like sessions/runFiles.ts:fetchRunFile (bearer, joinUrl, error bodies through unwrapEnvelope);
      // `run` only for a pinned twin; cache: 'no-store'; the decoded mesh is kept only in the twin hook's memory,
      // once per mesh id, for the window's life
  getCadNodes(projectId: string, query: string, client?: ApiClient): Promise<CadNodes>
  putRunTwin(projectId: string, runId: string, roots: readonly string[], parts: readonly string[], client?: ApiClient): Promise<Twin>
  getRunTwin(projectId: string, runId: string, client?: ApiClient): Promise<Twin | null>   // 404 -> null
  decodeTwin(raw: unknown): Twin          // strict: unknown keys and words refused; the server's bounds; every reference resolves
  decodeTwinMesh(raw: unknown, key?: string): TwinMeshJson   // fetchTwinMesh decodes without a key; strict: finite numbers, vertices length a multiple of 9, at most 50,000 triangles
  TWIN_UNIT_FACTOR: Readonly<Record<'revolute' | 'prismatic', Readonly<Record<string, number>>>> =
    { revolute: { deg: Math.PI / 180, rad: 1 }, prismatic: { m: 1, mm: 0.001, cm: 0.01 } }   // any other unit (%, tick) places nothing
```

From P7 the session client type (`lib/api/resources.ts`) `BenchSession` gains exactly two lines,
`model_calls?: unknown` and `looks?: unknown`, decoded by `decodeModelCalls` and
`decodeSessionLooks`.

From P10 (a robot computer, bench-sessions.md §7, §15.2 and §17; bench-runs.md "A robot
computer's recording"), in `benchScreen.types.ts`, `features/bench/robotlink/robotLinkWire.ts` and
`robotLinkApi.ts`:

```text
  // benchScreen.types.ts
  EncoderWord = 'hardware' | 'x264' | 'vp8'
  LinkFallbackReason = 'udp_silent' | 'udp_stopped' | 'ssh_only' | 'no_cipher'
  SessionLinkFacts { late: number; rejected: number; fallback_reason: LinkFallbackReason | null;
                     error: string | null;            // one of LINK_ERRORS (Appendix B) or null
                     encoders: EncoderWord[]; via_brain_id: string | null }
  SessionLink  gains  facts?: SessionLinkFacts        // present only on a row that carries a P10 key
  SessionStream gains facts?: { stamped_by: 'host' | 'device'; brain_id: string | null;
                                encoder: EncoderWord | null; encoder_cpu_pct: number | null }   // absent on a P5 row

  // robotLinkWire.ts (strict decoders; a malformed key of a link row drops nothing else of the row:
  // late and rejected absent read 0; codec avc1. + 6 hex or vp8)
  RobotPullState = 'waiting' | 'pulling' | 'converting' | 'filing' | 'done' | 'cancelled' | 'failed' | 'left'
  RobotPullStopReason = 'run_cap' | 'total_cap' | 'disk' | 'session_cap' | 'project_cap' | 'digest'
                      | 'unreachable' | 'converter_failed' | 'cancelled'
  RobotPull { brain_id: string | null; state: RobotPullState; bytes_done: number; bytes_total: number;
              segments_done: number; segments_total: number; stopped_reason: RobotPullStopReason | null;
              filled_ms: number; filled_gaps: number; updated_at: string }   // RunRecording.robot
  ROBOT_FILLED_GAPS = 10000                                   // the decoder's bound of filled_gaps
  RobotRecording { brain_id: string; run_id: string; started_at: string; bytes: number; segments: number;
                   complete: boolean; state: 'left' | 'pulling' }
  RobotRecordings { recordings: RobotRecording[]; others: number; others_bytes: number }

  // robotLinkApi.ts (the typed client)
  listRobotRecordings(projectId: string, sessionId: string, client?: ApiClient): Promise<RobotRecordings>   // R1
  pullRobotRecording(projectId: string, runId: string, client?: ApiClient): Promise<RobotPullState>        // R2
  cancelRobotPull(projectId: string, runId: string, client?: ApiClient): Promise<RobotPullState>           // R3
  deleteRobotRecording(projectId: string, runId: string, client?: ApiClient): Promise<number>              // R4, segments removed
```

The live stream (R5) is opened by `robotlink/robotStreamSocket.ts` through an injected `WebSocket`:
it sends `MediaAuthenticate` first, reads binary frames only, hands video units to
`robotlink/liveVideo.ts` and scans to the lidar window as a `ScanSource`, reconnects at most once a
second, at most 4 sockets per session view; a close for an expired token (4401) is final for that
socket, and the window opens a new one once, after a second, when a token other than the expired one
is held (never after a policy close, never signed out). `createLiveVideo(deps, codec)` configures
the injected `VideoDecoder` with the stream row's own codec string, feeds units in order, drops
every unit until a key unit (and again after a decoder error or a reset), and keeps exactly one
frame: each decoded frame replaces the previous one, which is closed at once; it draws through an
injected canvas context, sizing the canvas only when the size changes; a decoded frame larger than
the stream row's bound (1280 x 720) or with a zero side is closed unseen and counts as a decoder
error. A key unit whose own header states a size past 1280 x 720 (a VP8 key frame's 14-bit sides,
or any H.264 SPS's coded size; an SPS that cannot be read counts as past it) is dropped before it is
decoded; five sizes past the bound over the video's life, stated or decoded, end the video
(`failed`), whatever good frames come between. P5's replay decoder (`media/recordedVideo.ts`) is not used for it.

## Appendix D — SOL beside the bench

SOL on this screen is the shell's sidebar on the `bench` surface (sol-sidebar.md §3, §6). Every
turn it starts goes as Build with confirmation; cards stay in the thread; there is no process
strip. A typed turn, an answer and a resume from the bench carry `surface: "bench"`, which gives
SOL the bench block (API-implementation.md §11, "The bench block") and grants nothing.

SOL speaks first only through the bench notice (`MessageCreate.notice` of kind `bench`), sent by
`features/bench/sol/benchNoticePlanner.ts` and `useBenchNotices.ts`:

- A notice is sent only while the SOL sidebar is open (`useSolSidebarStore` `open`). The first add
  on an empty bench opens the sidebar first (`openSidebar('bench', 'button')`, which records
  `sol.sidebar_toggled`; Explain more and Propose a fix on a bench card open it the same way). A
  notice skipped
  while the sidebar is closed is dropped, not queued. A notice that waits behind a live turn is
  asked again when its turn comes (`sendBenchNotice(event, ref, stillWanted)`) and is dropped, no
  line and no request, when the sidebar is closed, the bench is no longer showing or the project
  changed.
- `added`: after an add from the menu or from "Show on Live Bench" has finished its session start
  (or needed none). Never for an item SOL added or widened (a widened item carries the `via` of
  the add that widened it, Appendix A). Adds inside a 3 s quiet gap make one notice, for the first
  item (a robot before a part).
- `finding`: a finding that gets a tag for the first time with severity `warning` or `critical`.
  The open findings of the bench as it is first read (the part views loaded, the session list
  known and the findings read `ready`: at app start, or for another project or account) are the
  bench as it was found and are not told. The same holds for a part that joins later: what is
  open on it (a finding naming it, or one of its robot) until its findings are first read on the
  bench, by a read issued after it joined (both times on the client's clock, never the finding's
  `first_seen`), is its starting state, never told; a read the bench still holds from before the
  join does not count, and a part taken off and put back is read afresh. So is
  what is open about a robot when it becomes whole on the bench (its robot-level findings, which
  enter the bench's set only then), also when all its parts were on the bench already. A
  `finding` notice that comes due while an add's `added` notice is still due waits and goes after
  it. Only a finding in the bench's set (§10) is told: one that left it before its turn (its part
  was taken off) is dropped, also while it waits behind a live turn.
- The client holds back what the server would refuse as `notice_debounced` (API-implementation.md
  §11, "Debounce"): after the server accepted a notice, no other notice of the same event and key
  goes for the server's window, counted from when its request went, 15 s for `finding` (`bench_notice_finding_debounce_seconds`,
  `BENCH_NOTICE_FINDING_DEBOUNCE_MS`) and 2 s for the others (`BENCH_NOTICE_DEBOUNCE_MS`). The key
  of a `finding` is the live session its evidence names, else the project; of a `stopped` or an
  `opened` its run; of an `added` the project (the quiet gap already sets adds 3 s apart). A
  notice held back is dropped, not sent later: the findings of one burst count as told. While a
  notice is in flight, those of its event and key wait behind it: when it is accepted they count
  as told and are dropped; when it is not sent at its turn or the server refuses it (402, 409,
  422, 429, 503, a failed send) it claims no window, and they go.
- `stopped`: a recording stopped on the bench returned its final summary: a stop from Record in
  the header, or a take-off that removed the recording's last connection (§9). `opened`: a
  recorded session was opened from the sessions bar or the add menu.
- One notice in flight; a 409, 422 or 503 is silent (the in-thread line is removed, as for the
  device notice, and no away toast is raised; the bench's code logs nothing, though the browser's
  own console still shows the failed request). No name or number goes into a notice: only the
  event and an id.

**How a look reaches SOL's words (from P7).** A scheduled look runs outside any turn and says
nothing in the thread by itself. What it saw reaches SOL's words only two ways:

- **Through the existing `finding` notice.** A look that raises a `sol_look` warning makes a
  finding of the bench's set (§10), which gets a tag and, like any warning, may start the owner's
  `finding` notice turn under the rules above. No new notice event, no playhead in the turn
  request. In that turn SOL reads what the look saw through `bench.look {finding_id}` (its
  finding form: no model call, no new look) and may call `bench.look` again, which may raise
  another `sol_look` finding; each link is a notice turn the desktop asks for, under the notice
  cap (6 a live session and person, a finding once), so the chain ends within 6 notice turns
  (bench-sessions.md §16.2).
- **Through `bench.look` and `bench.watch` in a turn** the person started (bench-tools.md §10):
  the tool's answer, never the finding row, carries the look's words into that turn.

A look made inside a notice turn is counted `notice`, never again `look` (bench-sessions.md §10).
While SOL answers the owner on the bench, the owner's scheduled looks stand back (`turn`), and the
camera chip's title says so.
