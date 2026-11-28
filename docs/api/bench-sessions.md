# Bench sessions — subjects, attach, the restart check, who sees a session (SOLUSDEV-330 P1, P2)

**Last updated:** 2026-11-23 (P10: robot computers, §17, with §1, §2, §5, §7, §11, §14, §15.2 and §15.3); 2026-11-22 (P8: which CAD links count and `cad_link`, §13; P7: how SOL looks, §16; stills on the media socket, §15.3). Tier-1 route plan (ADR-032). **Authority:** ADR-044 (SOL runs the
bench), ADR-005 (telemetry boundary), ADR-031 §2, CLAUDE.md §7. Extends
[API-implementation.md §15/§15b](API-implementation.md) (the session routes),
[hardware.md §6](hardware.md) (the hardware opener) and
[bench-runs.md](bench-runs.md) (recordings). SOL's `bench.*` tools are in
[bench-tools.md](bench-tools.md).

Routes are under `/api/v1/projects/{project_id}/bench` and resolve through `ProjectCtx` (no token
401; a non-member or another team's project 404). Writes need the member role (a viewer gets 403).
Request bodies are strict (`extra="forbid"`; an unknown field is 422).

## 1. Scope and the one start path

A bench session is a listening connection the API process runs: a simulator, a recording, a raw
serial device, or hardware from the graph (a robot, one part, or a set of parts). It is in memory
and project-keyed, as before (§15b).

The REST route and SOL's tools start, list, read and stop sessions through ONE service,
`livebench/bench_session_service.py`:

| Function                                                                                                  | Does                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| --------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `open_bench_session(deps, db, actor, body, *, restart="allow", approved_refs=frozenset(), for_test=None)` | resolves the subject, applies the attach rule (§4) and the restart check (§5), opens, emits `bench.session_started`; `for_test` is a running test's seat (`SimTestSeat`: entry id and mark expiry), entered in memory in the step the open or attach returns (§4); a session this call created is closed again (shielded) when its own answer then fails or is cancelled, and the error or cancel is re-raised (an attach closes nothing)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `close_bench_session(deps, db, actor, session_id)`                                                        | stops one visible session (idempotent), emits `bench.session_stopped` only when this call's stop ended it (a second or concurrent stop answers the ended session and writes no event); `409 session_starting` while it starts. The call that ends the session first stops the hardware routine whose running Run records it (`runs/routine_stop.py:stop_session_routines`, after the visibility check, with no lock held; when that Run's capture is no longer in the capture manager, one read of the project's running Runs that name the session finds it, and a failed read is logged and stops nothing): the routine ends `stopped`, the arm holds where it is, and its own end files the Run complete; then the session stops. A concurrent close commits its read-only transaction, so it holds no database connection, then waits for that first close, at most `FIRST_STOP_WAIT_S` (30 s), before it stops the session itself, and it stops no routine; a first close that is cancelled or fails frees it at once, and the routine's stop it started still runs to its end. After its wait, a waiting close decides again as a first close does: if the session is still not ended and no close holds the claim, it takes the claim, first waits (at most `IN_FLIGHT_WAIT_S`, 10 s) for the routine stop the cancelled close left running, so that routine's own end files its Run `stopped`, then stops the session itself and writes the one `bench.session_stopped` (no second end reason is written); if the first close ended the session, it answers the ended session and writes nothing. However many closes arrive, one session gets at most one `bench.session_stopped`; the claim and the wait live in `runs/routine_stop.py:close_claim` (`FIRST_STOP_WAIT_S`, 30 s, one bound for the whole wait). A hidden or unknown session is `404` and no routine is touched |
| `visible_sessions(deps, db, project_id, viewer_id, *, status=None, mode=None)`                            | the sessions the viewer may see (§6), each presented for that viewer (§7)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `visible_session(deps, db, project_id, viewer_id, session_id)`                                            | one of them, or `404 not_found`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `planned_restart(deps, db, actor, body)`                                                                  | the same planning as an open with nothing opened and nothing widened: `RestartPlan {refs, subject_name}`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |

`planned_restart` raises what the open would raise (a hidden or foreign subject 404,
`subject_split` 422, `device_not_found`); SOL's restart card is built from it (bench-tools.md).
Like the open, it first ends the project's dead sessions (§4), so its answer is the open's.

What the service is handed (`livebench/bench_subject_types.py`):

```text
  BenchDeps   (frozen dataclass): local (app.state.bench_local; None on a hosted API), settings,
              manager: SessionManager, captures: RunCaptureManager | None,
              artifacts: ArtifactStore | None, hub: LiveHub | None
  BenchActor  (frozen dataclass): project_id, team_id, user, via: StartedVia
  StartedSession (frozen dataclass): record: BenchSessionOut,
              attached: bool = False          (an existing session of the caller was widened, nothing opened)
              restarted: tuple[str, ...] = () (device refs whose boards this open restarted)
              widened: tuple[UUID, ...] = ()  (other sessions of the caller that took some of the picked parts)
  StartedVia = "bench" | "sol" | "hardware" | "sim" | "api"
```

The route builds `BenchDeps` from the app state (`bench_subjects.bench_deps_of`) and an actor
with `via = "sim"` for `mode == "sim"`, else `"bench"`; the tools use `via = "sol"`. The
onboarding paths (the confirm-and-connect coordinator, `hardware/connections.py`, and a bound
suggestion's start, `hardware/detection_service.py`) still open through the shared hardware
opener and `SessionManager.start`, and pass `started_via="hardware"` and the boards they open
(`device_refs`), so a later bench start attaches to them (§4). They state no subject; the record
is presented with one (§3). A caller of `SessionManager.start` that states nothing is `api`.

**A test's session (SOLUSDEV-330 P9).** `bench.run_test` (bench-tools.md §12) opens a SOL-started
listening session (`started_via: "sol"`, through `open_bench_session` with `via = "sol"`) in the
member's own world Solus started (the ledger's `owner = "sol"` row they created), records it with
`origin: "sim"`, and its judge stops what the test opened (the recording, then the session only
while no person's open has attached to it). When the member's own live session already holds that
world, the attach rule (§4, "A sim open on the same world") answers it and the test uses it; such a
session stays open after the verdict, and a teammate's session is never attached to. The Workspace's
Simulation node and its read route (`GET .../bench/simulation`) are specified in
[simulation.md](simulation.md) §8a, "The Simulation node".

**A robot computer (SOLUSDEV-330 P10, §17).** A robot with an SSH brain (a robot computer the
person connected, hardware.md §4 "Robot computers over SSH") starts through the same
`POST /bench/sessions`, with the `robot`, `hardware` or `parts` config; no route changes the
start. Its SSH brain opens a robot link: Live Bench's streamer, started on that computer for the
session only, over that brain's own SSH channel (§17.5). The brains behind the computer open as
follows:

- a CAN interface: through the link (the streamer reads it, receive-only);
- a serial device that talks on its own: through onboarding's relay, listen-only. ADR-044 item 5,
  clarified 2026-11-23: "A serial device behind a robot computer that Live Bench listens to is
  read by its driver on the laptop through onboarding's relay agent, as `hardware.inspect_device`
  reads one, so its numbers travel inside that computer's SSH connection to the relay, not over
  UDP or the streamer's channel. The port is opened listen-only: Live Bench writes nothing to it
  on its own. On a servo bus, which answers only when asked, the driver sends its own read
  requests (read and ping instructions), and while a routine of ADR-043 (as clarified 2026-11-23)
  runs on that bus, that routine's goal and hold writes to its own motors; any other frame is
  refused on the laptop before it leaves. Every other write reaches such a bus only through
  ADR-043's tools. Topology shows such a device under its computer with the carrier SSH." (As
  built, the relayed board's own row carries no `link` facts until its gate ends it, and the
  desktop's Topology line words any carrier but UDP as SSH.) A
  driver that tries to send ends that device with
  `Solus only listens to this device: its driver tried to send.`;
- a servo bus: through onboarding's relay, as above, once Live Bench's streamer is installed on
  that computer (its gate), with only its driver's read requests (checked on this computer by the
  driver's `listen_frames`) and at most 10 sweeps a second (a configured rate that is not a finite
  positive number, a string among them, reads as 10); while `hardware.run_routine` moves it,
  that routine's goal and hold writes to its own motors (`motion_frames`, under the routine's
  permit). Any other frame is refused before it leaves this computer and ends the device with
  `Solus only listens to this device: its driver tried to send.`; a byte nobody asked for, whether
  the gate sees it or a routine's change step finds it just before a goal leaves, ends it with
  `Another program is talking on this bus on the robot computer: stop it there first.` Closing the
  session never blocks the event loop: the driver's close runs on a thread, and a stalled robot
  computer holds that thread at most until the relay's request deadline (about 15 s: the 5 s lock
  wait plus the 10 s request).

A robot of laptop brains and a robot computer is one session: the laptop's boards and the link
open together, through the bench's own runner (§17.1).

## 2. `POST /bench/sessions`

```text
  {mode: "sim" | "real", config: <one provider's config>, allow_restart?: boolean = false}
```

`config` is discriminated on `config.provider`. The nine providers:

| Provider      | Mode | Config                                                                                                        |
| ------------- | ---- | ------------------------------------------------------------------------------------------------------------- |
| `mujoco`      | sim  | as §15b (`scene_name`, `mjcf_xml?`, `sample_hz`, `duration_seconds`, `window_seconds`)                        |
| `gazebo`      | sim  | as §15b (`topics`, or `world` + `model`, `family?`, `window_seconds`)                                         |
| `mcap-replay` | sim  | as §15b (`mcap_path` under `bench_data_root`, `topics?`, `window_seconds`)                                    |
| `serial`      | real | as §15b (`serial_number?`, `confirmed_device_path?`, `baud`, `driver_id?`, `driver_params`, `window_seconds`) |
| `robot`       | real | `{robot_entity_id, window_seconds}` (hardware.md §6)                                                          |
| `hardware`    | real | `{entity_id, window_seconds}` (hardware.md §6)                                                                |
| `replay`      | real | dev only (bench-runs.md "Replay provider")                                                                    |
| `parts`       | real | `PartsRealConfig`, below                                                                                      |
| `local_media` | real | `LocalMediaRealConfig` (P5): the cameras on this computer (§15)                                               |

```text
  PartsRealConfig (extra forbid):
    provider: "parts"
    part_ids: [UUID]  1..64, no duplicates (a duplicate is 422)
    window_seconds: float = 1.0, 0 < x <= 60 (WINDOW_SECONDS_MAX)
```

`allow_restart` (boolean, default false) is the caller's consent that the open may
restart a running board (§5). The REST route maps it to the service's policy: `true` is
`allow`, absent or `false` is `refuse`.

**Answers.** `201` with `{data: BenchSessionOut}` for a new session. `200` with the same envelope
when the start **attached** to one of the caller's own sessions (§4): the record is that existing
session, widened (a sim open on the same world and model returns it unchanged). There is no
`attached` field on the wire; the status code says it.

**Errors.**

| HTTP | `error.code`                        | When                                                                                                                                                                                                             |
| ---- | ----------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 401  | `unauthorized`                      | no or bad token                                                                                                                                                                                                  |
| 403  | `forbidden`                         | a viewer                                                                                                                                                                                                         |
| 404  | `not_found`                         | an unknown, foreign or deleted project; a robot, entity or part that is not a live entity of this project, or that the caller may not see (§6), all one answer                                                   |
| 404  | `device_not_found`                  | the device is not enumerated                                                                                                                                                                                     |
| 409  | `device_ambiguous`                  | more than one device matches (`details`: the candidates)                                                                                                                                                         |
| 409  | `device_busy`                       | something else holds the device, another member's session included (`details: [{device_ref, holder}]`, hardware.md §7)                                                                                           |
| 409  | `host_mismatch`                     | the robot's confirmed host is another machine (hardware.md §6)                                                                                                                                                   |
| 409  | `too_many_sessions`                 | the project already has 4 active sessions (§4)                                                                                                                                                                   |
| 409  | `restart_required`                  | the open would restart a running board and the caller did not allow it (§5). Message `Opening this restarts a running board. Confirm, then send allow_restart.`, `details: [{"device_ref": str}]`, one per board |
| 409  | `source_changed`, `config_conflict` | as hardware.md §6                                                                                                                                                                                                |
| 422  | `validation_error`                  | a body, config or path violation; a picked part on no brain; a start that would widen a session past 64 parts (§4)                                                                                               |
| 422  | `subject_split`                     | `parts` names parts of two roots (`details: [{"root_id": str, "part_ids": [str]}]`, one per root)                                                                                                                |
| 422  | `relink_required`                   | as hardware.md §6                                                                                                                                                                                                |
| 503  | `source_unavailable`                | no local runner on this API; an unset replay or data root; a source that could not be started                                                                                                                    |

Order: the subject is resolved first (404, `subject_split`, a part on no brain), then the attach
rule (§4, including the 64-part refusal), then the restart check (§5), then the cap and the open.
Nothing is opened or widened before a refusal.

**A robot computer's refusals (SOLUSDEV-330 P10, §17).** A start that opens a robot computer adds
four refusals, each reaching the caller as its own `APIError` (the hardware opener passes a
runner's `APIError` through as is):

| HTTP | `error.code`        | When                                                                                                                                                                                                                                    |
| ---- | ------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 409  | `streamer_missing`  | no approved `bench.install_streamer` for this computer and the streamer this API builds now (§17.1): `Live Bench streaming is not set up on this robot computer. Ask SOL to set it up.`                                                 |
| 409  | `ssh_not_connected` | onboarding's: the caller did not connect this computer (`Connect this robot computer yourself first`, hardware.md §4)                                                                                                                   |
| 409  | `conflict`          | a second start of the same robot computer by the same person while the first is still opening, refused before any ssh and before the link-start token: `Live Bench is already starting a stream from this robot computer: wait for it.` |
| 429  | `rate_limited`      | `robot_link_start` (§17.13), with `Retry-After`                                                                                                                                                                                         |

A robot of several brains reports a refused computer as unreachable with that sentence and opens
the rest (`SessionOpener.open`'s rule: only all failing fails); a robot whose only openable brain
is the computer answers the refusal itself.

## 3. Subjects

Every session states what it listens to (`BenchSessionOut.subject`):

```text
  SubjectKind = "robot" | "parts" | "part" | "recording" | "scene" | "device"

  SubjectRecording (frozen, extra forbid):
    name: str 1..160
    run_id: UUID | None = None

  BenchSubject (frozen, extra forbid):
    kind: SubjectKind
    root_id: UUID | None = None   (the robot; the part itself for kind "part"; None for scene, device, rootless)
    name: str 1..160
    part_ids: [UUID] = []  at most 64 (MAX_SUBJECT_PARTS)  (the picked subset; empty = everything that resolves)
    recording: SubjectRecording | None = None
```

The service builds the subject from the provider. Every name passes through `single_line(…, 160)`
(one line, cut to 160 characters):

| provider                       | `subject.kind`                              | `root_id`                                          | `name`                    | `part_ids`                                              |
| ------------------------------ | ------------------------------------------- | -------------------------------------------------- | ------------------------- | ------------------------------------------------------- |
| `robot`                        | `robot`                                     | the robot                                          | the robot's name          | empty                                                   |
| `replay` (real mode, dev only) | `robot`                                     | its `robot_entity_id`                              | the robot's name          | empty                                                   |
| `hardware`                     | `robot` for a robot, `part` for a lone part | the robot, or the part itself                      | the entity's name         | empty                                                   |
| `parts`                        | `part` for one lone part, else `parts`      | the lone part, or the robot the picked parts share | the root's name           | the picked parts (empty for `part`)                     |
| `serial`                       | `device`                                    | null                                               | the session label         | empty                                                   |
| `mujoco`, `gazebo`             | `scene`                                     | null                                               | the session label         | empty                                                   |
| `mcap-replay`                  | `recording`                                 | null                                               | the recording's file name | empty; `recording = SubjectRecording(name=<file name>)` |

- **`parts`.** Each picked part must be a live part of this project the caller may see; its root
  is its robot, else the part itself. Parts of one robot give that robot as root and kind
  `parts`. One lone part gives kind `part` and opens exactly as the `hardware` provider does for
  that part. Parts of two roots are `422 subject_split`. The session opens only the brains whose
  bus rows carry the picked parts (`prepare_session(only_refs=)`, hardware.md §6); a picked part
  on no brain is `422 validation_error`.
- **Picked parts filter what is ingested.** A session with picked parts ingests only packets
  that resolve to one of them: a packet resolving to another part is not ingested, not counted
  in `counts.ingested` and never in `part_ids`. A packet that resolves to nothing still passes
  (it is an unresolved device, §6). The window summary is not filtered: a brain's window is
  built from everything it pumps, the packets of the other parts included. So only the session's
  owner reads `last_summary` (§7).
- **`part_ids` against `subject.part_ids`.** `subject.part_ids` is what was picked (empty means
  everything that resolves). `BenchSessionOut.part_ids` is what has resolved so far: at most 64,
  sorted by their string form. A recording's subject never holds an absolute path: its name is
  the file name.
- **A session started with no subject.** The onboarding paths (§1) start a robot's session and
  state no subject, and the manager's record keeps none. Where the record is presented (§7), a
  real session with a root and no subject reads that root as its subject
  (`bench_subjects.subject_shown_to`): kind `robot` for a robot, `part` for a part bound on its
  own, the entity's name on one line, no picked parts. It is one read by id for such a record.
  The name is read as the viewer may read it: a viewer who may not see the root (another member
  kept it out of the graph after the start) reads `subject: null`, and so does anyone when the
  root is deleted. Any other session started with no subject (a sim session, or one with no
  root) reads `subject: null`.

## 4. The attach rule and the caps

- **One opener per brain.** A board (a device ref) is opened by one session. The brains a start
  needs are the brains its subject's parts ride on.
- **Attach.** When one of the caller's own active sessions already holds every brain the start
  needs, nothing opens: that session is widened with the picked parts (its `subject.part_ids` and
  its ingest filter) and the route answers `200` with it. An attach takes no cap slot, asks no
  restart question and restarts nothing. A person's attach (any open but a running test's own,
  `for_test`) marks the session theirs (in memory, `SessionManager.person_attached`): a test that
  opened it no longer closes it. A sim session that a test's end has decided to close is attached to
  by no one (person or test): the open treats it as absent and opens a new session.
- **A sim open on the same world.** A sim open that names both a world and a model (any caller: the
  REST route, SOL's `bench.start_session`, `bench.run_test`) attaches to the caller's own oldest
  active sim session with the same provider and label (world and model), and the route answers `200`
  with it. Nothing is widened or changed, it takes no cap slot, and the brain attach above and the
  restart check are skipped. It never attaches to another person's session, an ended one, or one a
  test's end is closing. A sim open naming no world or no model follows the rule above.
- **Partial overlap.** When the caller's sessions hold some but not all of the needed brains, the
  missing brains open as a new session (`201`), and each holder is widened with the picked parts
  it carries (`StartedSession.widened` lists them). A holder that ended during the open is left
  as it was and is not listed.
- **A start that picks nothing takes everything.** A `robot` or `hardware` start, and a `parts`
  start of one lone part, pick no parts. Each session such a start attaches to or widens then
  takes everything: its ingest filter is cleared, its `subject.part_ids` is emptied and a
  `parts` subject becomes kind `robot`. A widen with picked parts never narrows a session that
  takes everything.
- **Holders are the caller's.** Only the caller's own sessions that are `active` and have the
  brain open now count. A starting or ended session is not a holder. Nor is a dead session (its
  pump has finished: `link` is `disconnected`), and a brain listed in `device.unreachable` (it
  could not be opened), or a robot computer whose link has ended while another brain of the
  session still streams, is not held. When a robot computer's link ends, the session stops
  holding that computer and the CAN buses its link fed (`down_refs`); the next start reopens
  them together and widens the session. A serial board relayed through that computer is read
  over its own relayed connection, which keeps the port: the session holds it until that
  connection itself ends, so the next start never finds the board busy. A session an onboarding path opened (its `started_via` is
  `hardware`) is a holder like any other. A brain another member's session holds is not
  attached to: the serial owner refuses the open with `409 device_busy`.
- **Dead sessions are ended first.** Before the rule is applied, the project's dead sessions are
  ended, as every start ends them. The attach rule and the restart check (§5) then see the
  sessions a fresh start would see. If that fails the start is `503 source_unavailable`, and
  nothing is asked or opened.
- **The 64-part cap.** A start whose picks would take any session it would widen past 64 parts
  in `subject.part_ids` is `422 validation_error`, before anything opens or is widened.
- **The session cap.** At most 4 active sessions per project, as before (`409 too_many_sessions`).
  The cap counts every session, those the caller may not see included, and the refusal names
  none of them.

## 5. The restart check

Opening a serial port can restart the board behind it (docs/architecture/hardware-onboarding.md
"Serial owner"). Before an open, the service asks the local runner about every device ref the
open would open on this host: `local.listen_restarts(ref)`, called off the event loop. The
check runs only for providers that open a board (`robot`, `hardware`, `parts`, `serial`); it is
never run for an attach, nor for `mujoco`, `gazebo`, `mcap-replay` or `replay`.

**It fails closed.** An open counts as restarting when:

1. `listen_restarts` answers true for a ref;
2. `listen_restarts` raises for a ref;
3. the local runner has no callable `listen_restarts` (every ref counts);
4. a `serial` start names only `confirmed_device_path` and no row of `local.detect_devices()` is
   seen at that device: its ref cannot be asked about, and `details` carries the path as
   `device_ref`.

The question is asked after the project's dead sessions are ended (§4). The runner answers "no
restart" for a board a session holds, so it is never asked while a dead session still claims
the board.

**Which ref a `serial` start asks about.** A start by `serial_number` asks about
`usb:<serial_number>`. A start by path asks about the `device_ref` of the detected row whose
`last_seen_path` is that path, or another name of the same device node: both are resolved with
`realpath`, on the server, off the event loop. (A detected row carries the `/dev/serial/by-id`
link where the device has one; the desktop sends the tty node.) A path that resolves to no node
matches no row, and a `detect_devices` that raises finds none (case 4).

**The policy.** The service takes `restart: RestartPolicy` (`"allow" | "refuse" | "approved"`):

- `allow` opens and reports the restarting refs;
- `refuse` raises `409 restart_required` naming every restarting board, and opens nothing;
- `approved` opens only when every restarting ref is in `approved_refs` (the refs a person
  approved on SOL's card), else `409 restart_required`.

The REST route sends `allow` when `allow_restart` is true and `refuse` otherwise. A board that
does not restart needs nothing.

**What a restarted open says.** `device.restarted` on the session record lists the refs the
check counted as restarting for this open; `StartedSession.restarted`
holds the same refs.

**A serial device behind a robot computer (SOLUSDEV-330 P10, §17).** The open's check and
`planned_restart` ask the runner the open was planned with: the bench's `LinkRunner` for a robot
with a robot computer, else the local runner. For a serial device routed through a robot
computer's relay (§1), `LinkRunner.listen_restarts` asks the robot computer
(`RemoteHost.listen_restarts`, through `local.robot_streams().listen_restarts_remote`); an error
counts as restarting (fails closed, case 2). A partial attach prepares the computer with the same
routing as its open.

## 6. Who sees a session

A session follows the hardware it listens to (hardware.md §1a):

- **The owner** (the member who started it) always sees it.
- **Anyone else** sees it when its root and every part it has resolved are visible to them. A
  root or any resolved part kept out of the graph by another member hides the whole session.
- **A raw device session** (a real session with no root and no resolved part, e.g. `serial`) is
  its opener's alone.
- **A sim or recording session** with nothing resolved stays visible to every member.

A hidden session is left out of `GET /bench/sessions`; its detail, stop and checks (§8) are
`404 not_found`, like an unknown session; SOL's tools answer `not_found` for it. The session cap
counts hidden sessions and names nothing (§4).

**The stream.** The bench WebSocket closes with `4404` when the caller may not see the session.
A re-authorize during a stream maps that refusal to `4403`, as every re-authorize refusal is.

**Unresolved devices are their session owner's.** A device a real session streams that resolves
to no entity is shown only to that session's owner, in `GET /bench/telemetry-devices`,
`GET /bench/device-recent`, `GET /bench/events`, the stream's frames and the session record (§7),
also inside a session the viewer may see. The owner is known while the session is active and
while it is among the 32 ended sessions the manager keeps; after that a raw device that still
streams with no session is project-visible again until its observed-device entry expires (15 s).
Once a device resolves, the entity's own visibility applies.

**In a recording too.** A recording of a real session never gives an unresolved device to anyone
but its session owner (bench-runs.md "Per viewer"; a recording saved before records stated
`real_sessions` keeps the rule it was recorded under, stated there). A teammate who records the
session does not record that device's packets. When the owner records it, the run keeps them for
its recorder alone: every other reader gets the run without them, and the raw saved manifest is
not theirs to download. A raw device session (it names no hardware at all) recorded together
with other sessions gives a run that is its opener's alone.

There is one rule for "this device is hidden from this viewer for being unresolved": the manager
lists it as an unresolved device of a real session that another member owns
(`SessionManager.raw_device_owners`). The stream, the session record, the three device reads and
the run capture all ask it through one helper, `bench_subjects.raw_devices_of_others`. A sim or
a recording session keeps no such device,
and a session nobody owns hides none: their unresolved devices are shown to everyone who may see
the session, on every read.

**The manager's memory, and its order.** The list holds the devices that resolve to nothing,
and each device for the length of its first ingest in a session:

- **Remembered before the ingest.** A real session remembers a device as unresolved before its
  packet is ingested, unless it already knows the device as resolved. It forgets the device
  when the ingest resolves it. So a device whose first packet is still being resolved is its
  session owner's alone, and an ingest that fails leaves it so until a later packet of it is
  ingested. A teammate's recording therefore does not keep the first packet of a device that
  first streams while it records, nor any packet of it that is ingested while it is remembered
  (a packet held while its clock settles counts from its ingest, not its arrival). A
  teammate's recording takes none of those packets, and from P3 also no packet that resolved to
  nothing in a real session another member owns, decided per packet after the packet resolved
  (bench-runs.md "Per viewer"). Nothing is looked up when a recording is saved. A packet held
  while its device's clock settles (§14) is in flight: its device was remembered at the packet's
  arrival and stays so until a packet of it is ingested.
- **Known as resolved.** A session knows a device as resolved once it has ingested a packet of
  it that resolved, and until a packet of it resolves to nothing. This does not depend on
  `device_ids`: a part the session has no room to list (it lists 64) is known all the same. A
  session keeps 1024 such devices (`DEFAULT_RESOLVED_KEPT`), and past them it fails closed: one
  more part is remembered for each of its ingests and forgotten after each. That part is still
  read as the part it is, but a teammate's recording does not keep its packets, and a
  teammate's copy of the session record can leave it out while one of its packets is ingested.
  A device that resolves no longer frees its place.
- **Forgotten everywhere once it resolves.** When a device resolves in a real session, every
  session of the project forgets it, the ended ones too. A session that only saw it unresolved
  lists it in `device_ids` no longer (its entity may be hidden from a viewer of that session);
  the session that ingests it lists it. A session with picked parts that resolves the device to
  a part it did not pick forgets it the same way. A sim session also resolves through simulator
  aliases, so what it resolves clears no real session's memory.
- **The stream** asks the rule after each device's read, so a device that stops resolving while
  a frame is built is judged as it is then.

**The bound fails closed.** A real session remembers 64 unresolved devices
(`DEFAULT_DEVICE_IDS_KEPT`). Once it remembers 64, a packet of one more device that resolves to
nothing is not admitted: it is counted in `counts.unresolved` and never ingested, so no read
shows that device to anyone, its owner included, and no run records it. A warning is logged once
per session. A remembered device that resolves frees its place, and a resolved device is never
held back. A device is remembered before its packet is ingested, so a packet in flight holds its
place: of two new unresolved devices that arrive together at the last place (a session of
several brains taps from several pumps), one is admitted. The memory can pass 64 in two ways.
A device that resolved when it was admitted at the bound is remembered for its ingest like any
device the session does not know as resolved: it leaves when the ingest resolves it, and stays
when that ingest fails or resolves it to nothing. A device the session knew as resolved is not
remembered before its ingest: when its packet, admitted below the bound, resolves to nothing,
it is remembered as the ingest returns, with no check of the bound, also when packets in flight
took the last place meanwhile. Either way the device is remembered before a read can show it,
so it stays its session owner's alone. A sim or a recording session is not bounded this way. The
window summary is built by the connection from everything it pumps, so the owner's
`last_summary` can still hold a refused device's channels; only the owner reads `last_summary`
(§7).

## 7. `BenchSessionOut`

The wire shape of one session (frozen with the desktop; fields in declaration order):

| Field                    | Type                              | Meaning                                                                                                                                                                                                                  |
| ------------------------ | --------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `id`                     | UUID                              |                                                                                                                                                                                                                          |
| `mode`                   | `sim` \| `real`                   |                                                                                                                                                                                                                          |
| `provider`               | string                            | one of §2                                                                                                                                                                                                                |
| `status`                 | `starting` \| `active` \| `ended` |                                                                                                                                                                                                                          |
| `link`                   | string                            | live link state                                                                                                                                                                                                          |
| `label`                  | string                            |                                                                                                                                                                                                                          |
| `created_at`, `ended_at` | datetime, datetime \| null        |                                                                                                                                                                                                                          |
| `device`                 | object \| null                    | the provider's device (§15b, hardware.md §6), plus `restarted: [device_ref]` (§5)                                                                                                                                        |
| `device_ids`             | [string]                          | device ids seen                                                                                                                                                                                                          |
| `counts`                 | {string: int}                     | `ingested`, `unresolved`, …                                                                                                                                                                                              |
| `last_summary`           | object \| null                    | the last window summary; set per viewer: null for anyone but the session's owner (a session nobody owns keeps answering it)                                                                                              |
| `robot_entity_id`        | UUID \| null                      | the robot, the lone part, the one adopted robot of a sim session, else null                                                                                                                                              |
| `subject`                | `BenchSubject` \| null = null     | §3; set per viewer for a real session started with none                                                                                                                                                                  |
| `part_ids`               | [UUID] = []                       | resolved parts, at most 64, sorted by string                                                                                                                                                                             |
| `links`                  | [object] = []                     | `[]` in P1; from P2 dumped `SessionLinkOut` rows (below), cut per viewer; from P3 every field is filled (§14)                                                                                                            |
| `mine`                   | boolean = false                   | set per viewer: the viewer started this session                                                                                                                                                                          |
| `started_via`            | `StartedVia` = `api`              | `sol` from a `bench.*` tool; `hardware` from the onboarding paths; from the REST route `sim` for `mode == "sim"`, else `bench`; `api` when the caller stated nothing                                                     |
| `recording`              | `SessionRecording` \| null = null | set per viewer: the running recording that names this session, when the viewer may read that run                                                                                                                         |
| `streams`                | [`SessionStreamOut`] = []         | from P5: the session's camera streams, live and ended, at most 32 (§15); set per viewer: anyone but the owner reads only rows whose part the subject names                                                               |
| `model_calls`            | {string: int} = {}                | from P7: model calls made for the session, per `ModelCallKind` (§10); set per viewer: its owner only, everyone else reads `{}`                                                                                           |
| `looks`                  | `SessionLooksOut` \| null = null  | from P7: SOL's looks at its cameras (§16), for a live camera session (an active `local_media` session, or a robot computer's session whose cameras have ports); set per viewer: its owner only, everyone else reads null |

```text
  SessionRecording (frozen, extra forbid): run_id: UUID, started_at: AwareDatetime

  SessionLooksOut (frozen, extra forbid; livebench/looks/look_types.py, SOLUSDEV-330 P7)
      used: int = Field(ge=0, le=LOOK_SESSION_CAP)   looks of every kind charged to the session (cap 40)
      cap: int                                        LOOK_SESSION_CAP (40)
      cadence_s: int                                  0 (off), or 5..60 (§16 "The cadence")
      test_running: bool                              the seam P9 switches on (§16): the tester's camera
      in_flight: UUID | None = None                   the camera part a look reads now
      watching: UUID | None = None                    the camera part a watch reads
      watching_until: AwareDatetime | None = None     when that watch stops starting looks (16.5)
      last_at: AwareDatetime | None = None            the newest look's time
      note: LookNote | None = None                    the newest reason scheduled looks stopped, said once

  LookNote = "cap_reached" | "budget" | "rate_limited" | "breaker" | "turn" | "no_picture"
```

The session's owner (`started_by`) is not exposed. The record is presented per viewer
(`bench_subjects.present_session`); the start, the list, the detail, the stop and SOL's tools all
answer the presented record:

- `mine` is set for the member who started the session.
- `recording` names the running recording only for a viewer who may read that run. The rule is
  the run store's own (`runs/store.readable_by`, the answer every run route gives; bench-runs.md
  "Per viewer"). A run of hardware another member keeps out of the graph (hardware.md §1a), and
  a run with any root hidden from the viewer, is never named to them: the field is null, the
  `409 already_recording` refusal of `POST /bench/runs` lists no `run_id` for it, and
  `bench.stop_session` does not stop it. The run is left to its capture and ends `interrupted`,
  as after a stop through the route.
- `subject` is the stated subject; a real session started with none reads its root (§3).
- `streams` (from P5, §15): the session's owner reads every row. Anyone else reads only the rows
  whose `part_id` is in the record's `subject.part_ids`. This is a second guard: a session that
  names a part hidden from the viewer is hidden whole already (§6).
- `last_summary` is read by the session's owner only. A window is built from everything the
  session's connection pumps: the packets the session did not take (a part outside the picked
  parts, §3; a device refused at the bound, §6) and the owner's unresolved devices are in it,
  and its signals cannot be split per viewer. Every other member reads `last_summary: null`, on
  a real and on a simulated session alike. A session nobody owns keeps answering it. The desktop
  does not read the field.
- `links` (from P2): the session's owner reads every row. Anyone else, on a real session, reads
  only the rows with `resolved` true (an unresolved device is its session owner's alone, §6); on
  a sim session (`mode == "sim"`) everyone who may see it reads every row. The cut is made here,
  in `bench_subjects.py:present_session`.
- `model_calls` and `looks` (from P7, §10 and §16) are read by the session's owner (`mine`) only;
  every other viewer reads `{}` and null. A count of looks would tell a teammate that SOL looks at
  a camera, which can be a camera kept out of the graph. `present_session` takes both as keyword
  arguments (`model_calls: Mapping[str, int] | None = None`, `looks: SessionLooksOut | None = None`);
  the service's `_presented` passes `deps.manager.model_calls(project_id, record.id)` and
  `deps.looks.status(project_id, record.id)` (null when the API has no look scheduler, and for any
  session that is not a live camera session: an active `local_media` session, or a robot computer's
  whose cameras have ports). Only the answers built through `_presented`
  carry them (the REST session reads and `local_media_start`'s answer); `bench.start_session` and
  `bench.list_sessions` build their own row and do not carry them.
- A viewer who is not the session's owner reads it without another member's unresolved devices
  (§6). The trim is decided by rule, not by what the record lists (`device_ids` holds 64 ids at
  most). The copy is trimmed when the session is another member's real session that counted any
  unresolved packet (`counts.unresolved > 0`), or when the record lists a device the manager
  names as another member's. Trimmed, those ids leave `device_ids`, `counts.unresolved` is 0 and
  `last_summary` is null (also on a session nobody owns that lists such a device). A sim or a
  recording session, and a session nobody owns, are trimmed only for a listed device of another
  member.

Nothing else on the record changes.

**`links` (filled from P2 with a subset; P3 fills the rest; P10 extends).** One row per source,
at most 16 per session. `BenchSessionOut.links` keeps its type (`list[dict[str, Any]]`); each row
is a dumped `SessionLinkOut` (`livebench/session_link_types.py`, frozen, `extra="forbid"`):

```text
  SessionLinkOut:
    source: str (1..256), device_ref: str | None, brain_id: UUID | None, label: str | None (<= 160),
    carrier: "serial" | "bus" | "sim" | "udp" | "ssh" | "local" | None,
    status: "connected" | "unreachable" | "stale", error: str | None (<= 300),
    rate_hz: float | None, packets: int >= 0, dropped: int | None (None when the source sends no seq),
    lost_pct: float | None, out_of_order: int = 0, resets: int = 0, wraps: int = 0,
    delay_ms: float | None, last_at: AwareDatetime | None,
    clock: SessionLinkClock | None (state, basis, stamped_by, offset_ms, jitter_ms, method, measured_at)
    resolved: bool = False      (new in P2: a packet of this source resolved to a part)

  As fields: source: str (1..256), device_ref: str | None, brain_id: UUID | None,
  label: str | None (<=160), carrier: Literal["serial","bus","sim","udp","ssh","local"] | None,
  status: Literal["connected","unreachable","stale"], error: str | None (<=300),
  rate_hz: float | None, packets: int >= 0, dropped: int | None, lost_pct: float | None,
  out_of_order: int = 0, resets: int = 0, wraps: int = 0, delay_ms: float | None,
  last_at: AwareDatetime | None, clock: SessionLinkClock | None = None, resolved: bool = False

  ClockState = Literal["host", "estimating", "aligned", "as_sent"]
  ClockBasis = Literal["wall", "since_boot", "recorded"]
  StampedBy = Literal["host", "device", "unknown"]

  SessionLinkClock (frozen, extra forbid)
      state: ClockState
      basis: ClockBasis
      stamped_by: StampedBy
      offset_ms: FiniteFloat | None = None
      jitter_ms: FiniteFloat | None = Field(default=None, ge=0)
      method: str | None = Field(default=None, min_length=1, max_length=32)
      measured_at: AwareDatetime | None = None

  MAX_SESSION_LINKS: Final = 16
  MAX_LINK_SOURCES: Final = 64
  MAX_LINK_DEVICE_IDS: Final = 256
```

What is filled (P2, P3) (`livebench/session_link_stats.py`, `LinkStats`, one per session):

- **One row per source.** The source of a packet that resolved to an entity is the element of the
  session's `device_refs` that equals the packet's `device_id` or is its prefix followed by `/`
  (`hardware/config.py:PART_SEPARATOR`); when none matches, the `device_id` itself. `device_ref`
  is that element, else null.
- **A packet that resolved to nothing is counted apart**, in a row of its own `device_id`:
  `resolved` false, `device_ref` null, `carrier` null (`sim` on a sim session), also when the
  `device_id` is or extends a device ref. So a board's row counts only the packets that resolved:
  its `packets`, `rate_hz`, `dropped`, `lost_pct`, `out_of_order`, `last_at` and `status` come
  from resolved packets alone, each device id with a `seq` state of its own per sort. A
  `device_id` that is also the name of a resolved source has no unresolved row (one row per
  source name); its unresolved packets stay in `counts.unresolved`.
- **Where a packet is counted.** The session's tap counts each packet the session admits once the
  plumbing's ingest returns (so it knows whether the packet resolved); a packet held while its
  device's clock settles (§14) is counted when the hold ends, with its own arrival. Arrivals are
  the tap's one stamp (§14): rate buckets and status read its monotonic part, last_at its time on
  the session's axis.
- `packets`: packets the session took from the source. `rate_hz`: packets in the last five whole
  1 s buckets divided by 5.0, null before the second packet. `last_at`: the arrival of the newest
  one on the session's axis (aware UTC; the monotonic clock is used only for the buckets and for
  `status`).
- `dropped`: the sum, over the source's tracked device ids, of `seq - last - 1` whenever
  `seq > last + 1`; null when no packet of the source carried a `seq`. `out_of_order`: packets
  with `seq <= last`. A reset of the device's clock (§14) clears its last `seq` in both its
  resolved and its unresolved counts, so a device that restarted while it resolved to nothing
  reads no packet out of order once it resolves again. `lost_pct`: `round(100 * dropped / (dropped + packets), 2)` when `dropped`
  is not null.
- `status`: `connected` when a packet arrived in the last 3.0 s, else `stale`. `unreachable` is
  not produced in P2.
- `carrier`: `sim` for a session in sim mode; `local` for every row of a `local_media` session
  (from P5: the carrier is taken from the session's provider, `bench_session_index.carrier_of`,
  because a camera's device key is no board ref; §15); `serial` for a real session's source that
  is one of its device refs; null otherwise.
- `resolved`: true for a row of packets that resolved to an entity, false for a row of packets
  that resolved to nothing. A row never holds both.
- `clock`, `delay_ms`, `resets`, `wraps` (from P3) come from the session's clock (§14,
  `livebench/session_clock.py:SessionClocks.facts`). `clock.state` and `clock.basis` are the
  device's; `clock.stamped_by` is who stamps its data (§14, hardware.md §6); `offset_ms` is the
  offset in ms for a placed device once settled, `0.0` for a wall basis, else null; `jitter_ms` is
  max minus min of the per-second minima of (arrival − producer time) over the last 10 s, in ms,
  when two or more seconds have one (a wall or a placed device), else null; `method` is
  `arrival_min` for a placed device once settled, else null; `measured_at` is when that offset was
  set or last moved, else null. `delay_ms` is a median over the last 10 s, in ms rounded to 3
  decimals: for `aligned`, of arrival − placed time, which is queueing above the lower envelope,
  not the one-way latency a one-way link cannot measure; for `host`, of arrival − timestamp, the
  in-process delay; for `as_sent` with a wall basis, of arrival − timestamp, the transport delay
  plus the device's clock skew; null while `estimating` and for a sim session's non-wall clock.
  `resets` counts the device's resets (a producer restart, a jump, a fall back that is no wrap;
  §14), `wraps` the wraps of its producer clock that were unwrapped. A resolved row reads the busiest of its source's device ids whose latest packet
  resolved (the most packets; ties, the smaller id), an unresolved row its own id, and `resets`,
  `wraps` add up over them. An id whose latest packet resolved to nothing (it left the graph) is
  its owner's alone: the resolved row reads its clock again once a packet of it resolves. A device past the clock bound has `clock` null.
- `brain_id` and `label` (from P3) are read where an active real session is presented
  (`livebench/session_link_brains.py:link_brains`): at most four statements a session, under the
  viewer's scope; none for an ended or a sim session. `brain_id` is the topology node of the brain
  bound to the row's `device_ref` when it exists and the viewer may see it, else null and never
  guessed. `label` is the host computer's name for a host-stamped row with exactly one reviewed
  host above a brain the viewer sees, one line, at most 160 characters, else null, because an
  endpoint brain's own name is its device ref. A row with no `device_ref`, such as a replay
  session's rows and an unresolved device's, has neither. In another member's session, a row
  whose brain the viewer may not see is left out whole, live or ended (decision 17).
- **Bounds (device input is untrusted).** Per session at most 64 sources and 256 device ids keep
  state for the packets that resolved, and as many again, apart, for those that did not: ids
  that resolve to nothing never take a resolved source's place or its `seq` state. A packet of a
  new device id past 256 still counts in its source's `packets` and rate, but no `seq` state is
  kept for it; a packet of a new source past 64 is not tracked. Nothing grows with what a board
  sends; a malformed `seq` raises nothing. At most 16 rows are returned, the busiest first: the
  busiest resolved sources, then, in the room they leave, the busiest unresolved device ids. So
  which resolved rows are returned never depends on unresolved traffic.
- **Who reads which rows.** The session's owner reads every row. Anyone else, on a real session,
  reads only rows with `resolved` true (§6: an unresolved device is its session owner's alone),
  and such a row holds nothing of an unresolved packet. The cut is made where a session is
  presented for a viewer (`bench_subjects.py:present_session`, above).

**A robot computer's row (SOLUSDEV-330 P10, §17).** `SessionLinkOut` gains five optional keys,
after `resolved`; a row of any other source reads their defaults:

```text
    late: int = 0                       (packets dropped before ingest: at or below the last released channel_seq, §17.8)
    rejected: int = 0                   (datagrams refused by the receive order, §17.8, and library lines of an id another computer of the session owns)
    fallback_reason: Literal["udp_silent", "udp_stopped", "ssh_only", "no_cipher"] | None = None
    encoders: list[str] = []            (at most 4 items, each one of "hardware", "x264", "vp8")
    via_brain_id: UUID | None = None
```

- **One row per computer.** The row's source is the SSH brain's device ref (`ssh:<fp>`). Every
  device id the link emits folds under that ref (`LinkStats(refs, *, carrier=None, folds=None)`;
  `source_of(device_id)` answers `folds[device_id]` first), so one row counts all the computer's
  channels, resolved and unresolved, as any brain's row does, and the session clock sees one
  source per link (§14).
- **Read live.** `carrier` (`udp` or `ssh`; `LinkCarrier` is unchanged), `late`, `rejected`,
  `fallback_reason`, `error` and `encoders` are the link's `LinkRowFacts`, applied at presentation
  to the row whose `source` is the link's ref (`bench_session_index.link_facts_of`), so the
  carrier follows a fallback while the session runs.
- **`error`** is filled for robot links (it was held for P10): one fixed Solus sentence of a closed
  set, at most 300 characters (`LINK_ERRORS`, live-bench.md Appendix B):
  `The robot computer sent more than agreed.`, `The robot computer's streamer stopped.`,
  `The link to the robot computer was lost.`,
  `Live Bench streaming is not set up on this computer.`,
  `The decoder for this computer's topics could not be confined.`,
  `Solus only listens to this device: its driver tried to send.` (a servo bus behind the computer
  whose gate ended it for a driver send, §1; a relayed board that is not a servo bus, ended by a
  driver send, carries no row `error`), `The Solus helper is not installed on the robot computer yet.`
  (a serial device behind the computer with no relay agent: onboarding's own `agent_missing`
  sentence, word for word),
  `Another program is talking on this bus on the robot computer: stop it there first.` (a servo
  bus behind the computer that is not quiet, or a byte nobody asked for, §1).
  The server maps every internal end or decoder word to its sentence before the row
  (`robot_link/link_errors.py`, held equal to the desktop's `LINK_ERRORS` by a test): `over_budget`
  reads sent more than agreed; `eof`, `heartbeat`, `timeout` and `write_failed` read the link was
  lost; `robot_error`, `protocol`, `counter_exhausted` and `streamer_mismatch` read the streamer
  stopped; `decoder_unconfined` reads could not be confined. A word with no sentence of its own
  reads `The link to the robot computer was lost.`, and the laptop's own close and the robot's
  `bye` read null.
- **The label.** A row whose device ref is an SSH brain's is labelled with that brain's `ssh.host`
  label (its `SshFacts.host`, cut by `single_line` to 160). A row of a brain whose `via` (in its
  robot's stored identity) names an SSH brain is labelled `<brain name> (through <that computer's
label>)` and carries that computer's brain id in `via_brain_id`. Both are read under the
  viewer's scope (a hidden brain labels nothing), at most two more statements a call.
- **The clock** of a robot computer's row reads `aligned`, `stamped_by` `device`, method `ssh-rtt8`
  then `udp-echo` (§14).
- **Loss.** `lost_pct` (the row's own key) is `round(100 * max(0, sent - verified) / sent, 2)`,
  taken when each `counters` line arrives (`sent`: every datagram the robot sent on any carrier
  since the link opened; `verified`: the datagrams this laptop verified by then, on either carrier,
  SSH records included, so an SSH fallback is no loss); null before the first `counters` line or
  while `sent` is 0. `dropped` stays null.
- Who reads which rows is unchanged.

A client maps a missing or malformed `clock` to "unknown".

## 8. `GET /bench/sessions/{session_id}/checks`

What the session's evaluator can and cannot judge, per part. Read only; any member.

`200 {data: SessionChecks}`. Before the first assessment, `parts` is empty. Parts the caller may
not see are left out. An unknown session, a session hidden from the caller (§6) and another
team's project are `404 not_found`; no token is 401.

```text
  (livebench/findings/session_check_types.py; every model frozen, extra forbid)

  UnmetNeed:
    rule_id: str 1..128
    kind: "channel" | "relation" | "fact"
    name: str 1..160
    set_in: str | None (<= 300)
    text: str 1..400     (exactly the string rule_base.unmet returns)

  CheckChannel:   name: str 1..128, unit: str | None (<= 32)
                  `unit` is the unit the rules judged the channel in: a sample in another unit
                  is converted to its envelope's unit first (a simulated joint's rad reads deg
                  for a part whose channels are in deg).

  CheckReference:
    channel: str | None (<= 128)
    quantity: str | None (<= 32)
    slot: "nominal" | "warn" | "limit" | "rate"
    source: str 1..32    (config | definition | scene | sim | measured | learned | derived)
    judged: bool = false (a rule compares the reading with this bound; see `judged` below)

  CheckDropped:   off_unit: [str] <= 32, future: [str] <= 32

  PartCheck:
    part_id: UUID
    root_id: UUID
    channels: [CheckChannel] <= 64
    references: [CheckReference] <= 128
    unmet: [UnmetNeed] <= 128
    dropped: CheckDropped
    rules_skipped: int >= 0
    set_aside: int 0..256 = 0   (from P5b: the rules that cannot apply to the part; see below)
    truncated: bool = false     (a list above was cut to its cap)

  SessionChecks:
    session_id: UUID
    parts: [PartCheck] <= 64
    assessed_at: AwareDatetime | None
    truncated: bool = false     (more than 64 parts)
```

- **What fills it.** The evaluator's check ledger (`livebench/findings/session_checks.py`,
  `CheckLedger`) assesses a part when it first streams and again when its channels grow or what
  it is held against changes (a baseline set, or a limit stated, while the session runs). A tick
  where nothing changed assesses nothing. `dropped` lists the channels whose samples were set
  aside: `off_unit` (a unit that does not convert) and `future` (dated more than 5 s past the
  server's clock). `rules_skipped` is the number of rule runs the evaluator left out for the part
  on its CPU budget since the session started.
- **Rules that cannot apply (from P5b, decision 33).** A rule cannot apply to a part when its
  needs name at least one channel quantity (its `channels` and, for a stream measure, its `each`)
  and the part has no channel of any of them, streamed or declared in its config (a channel's
  quantity is the text after its last dot). Such a rule is counted in `set_aside` and its needs
  are in no list here: not in `unmet`, and not in the robot's `missing_signals`
  ([findings.md](findings.md)). A limit or another fact the person can set is never a reason: a
  camera keeps its `<quantity>.limit` rows. A rule that reads no channel (`stream_gap`,
  `rate_drift`, `outside_baseline_band`, `error_flag`, `noise_tracks_motor_activity`) is never
  set aside, nor is one that needs only relations or facts. It holds for every part: a servo that
  streams no commanded velocity sets aside `command_rate_exceeds_limit`; a channel that appears
  later (streamed or declared) brings its rules back at the part's next assessment. The rule
  still runs in the evaluator (lacking its channels, it judges nothing), so this changes no
  finding and no `judged`. The field is additive: a client reads a missing key as 0. A part
  hidden from the viewer is left out whole, `set_aside` with it.
- **`judged`.** `references` lists every bound the part is held against, whether or not a rule
  reads it. A reference is `judged` only when a rule states that it compares the present reading
  of that quantity's own channel with that bound (the rule's `judges`,
  `livebench/findings/rules/rule_base.py`) and that rule lacks nothing for the part. Only there
  does "no finding" mean the reading is inside the bound. Two rules state one today:
  `sensor_out_of_range` the position `limit` (from P5 also the measure limits, below), and
  `current_over_rating` the current `limit`. No
  rule compares a voltage, a torque, a measured velocity or a temperature with its limit: the
  command rules compare the command, and the two forecasts raise nothing for a value that sits
  steady past its limit. So those references are listed and not judged. No `warn`, `nominal` or
  `rate` reference is judged, a measured band included. A bound whose quantity has no single
  channel is not judged. `judged` is set when the part is assessed, and it does not repeat
  `dropped` or `rules_skipped`. The field is additive: a client reads a missing key as false. A
  client says a value is in range only from a judged `limit` or `warn` reference, and never
  compares a value with a bound itself.
- **Stream measures (from P5).** A camera part streams measures as ordinary packets (§15), one
  packet per tap tick (5 Hz), every value with a unit:

  | quantity          | unit | what it is                                                                                | limit keys (`component.limits.values`)     |
  | ----------------- | ---- | ----------------------------------------------------------------------------------------- | ------------------------------------------ |
  | `frame_rate`      | `Hz` | frames seen in the last second                                                            | `frame_rate_min_hz` (the `lo` limit)       |
  | `brightness`      | `%`  | mean luma of a 64 x 36 thumbnail, 0 to 100                                                | `brightness_min_pct`, `brightness_max_pct` |
  | `scene_change`    | `%`  | mean absolute luma change from the last tick's thumbnail                                  | none                                       |
  | `frame_signature` | `id` | a 29-bit digest (0 to 536,870,911) of a full-resolution 64 x 64 centre crop               | none                                       |
  | `closest_range`   | `m`  | lidar only; producers: recordings (P6: LaserScan, PointCloud2, Range), robot topics (P10) | `closest_range_min_m` (the `lo` limit)     |

  A value's name is the part's declared channel for that quantity (the text after its last dot
  equals the quantity), else the bare quantity. The limit keys are onboarding's
  ([hardware-config.md](../schemas/hardware-config.md)), set by the person from the part's window
  on the bench; each key gives the quantity's `limit` slot (a lone lower limit gives a `limit` and
  no `warn`). The measures are judged **per quantity**: with only `brightness_min_pct` set,
  `brightness.limit` reads `judged` and `frame_rate.limit` is listed in `unmet`, and the rule
  judges brightness. `sensor_out_of_range` states `frame_rate.limit`, `brightness.limit` and
  `closest_range.limit` in its `judges` beside `position.limit` (§9, findings.md §5), so each of
  those references is `judged` once its own limit is stated and the part streams exactly one
  channel of that quantity, whatever another quantity lacks. `scene_change` and
  `frame_signature` have no limit, so no reference of theirs is judged.

- **"Cannot be checked yet" for a measure.** Until a limit is set, `unmet` lists a `fact` row of
  `sensor_out_of_range` named `<quantity>.limit` whose `set_in` names the exact key
  (`findings/measure_limits.py:MEASURE_SET_IN`):

  | quantity        | `set_in`                                                                                                          |
  | --------------- | ----------------------------------------------------------------------------------------------------------------- |
  | `frame_rate`    | the part's limits (`frame_rate_min_hz`) in the part's config, from its window on the bench                        |
  | `brightness`    | the part's limits (`brightness_min_pct`, `brightness_max_pct`) in the part's config, from its window on the bench |
  | `closest_range` | the part's limits (`closest_range_min_m`) in the part's config, from its window on the bench                      |

  A camera part has no position channel, so `sensor_out_of_range` lists no position row for it
  in the measures' mode (and `sensor_frozen` lists none either). The other rules read only
  actuator channels a camera has none of, so they are set aside (above): the fixture camera
  (`frame`, `frame_rate`, `brightness`, `frame_signature`, `scene_change`) reads `set_aside` 11,
  and its `unmet` holds only the two limit rows of `sensor_out_of_range` (`frame_rate.limit`,
  `brightness.limit`); with both limits set nothing is unmet. A part that streams two
  channels of one measure gets a `channel` row of that rule, `one brightness channel, not 2`,
  and that measure is not judged.

- **The caps are a wire bound, never a reason to stop judging.** The ledger sorts and cuts every
  list to its cap, cuts every string to its length, sets `truncated`, and never raises; a ledger
  failure is logged and the evaluator goes on judging.
- **The Data check chips** of the bench read units and references from this route, and the rate
  and drops from `links` (§7, filled from P2). The desktop reads this route once per live session
  per session poll (5 s), never per part or per window
  ([live-bench.md](../wireflows/live-bench.md) §6, "Data check").

## 9. Every session is judged

Every session started by the service runs a window evaluator (`evaluate=True`), a lone part and a
set of parts included. The rules and findings are [findings.md §5](findings.md).

- **Roots per part.** Each resolved part has a root: the session's declared root when it has one
  (a `robot`, `hardware`, `parts` or `replay` start), else the part's robot, else the part
  itself, looked up once per part. A sim session streaming parts of two robots judges each part
  against its own robot (its wire `robot_entity_id` becomes null at the second robot; judging
  goes on).
- **What the evaluator is handed** (`SessionView`, `livebench/sessions.py`):

  ```text
    project_id: UUID, session_id: UUID
    robot_entity_id: UUID          (the declared root, else the root of the first resolved part)
    owner_user_id: UUID | None
    parts: Mapping[UUID, Mapping[str, datetime]]
    sim: bool = False
    roots: Mapping[UUID, UUID] = {}              (live: part -> its robot, else itself)
    checks: Callable[[SessionChecks], None] | None = None   (the ledger's snapshot, §8)
    ledger: Callable[[str], None] | None = None  (called with a ModelCallKind per model call, §10)
    root_of(part_id) -> roots.get(part_id, robot_entity_id)
  ```

  A view built with no `roots` names `robot_entity_id` for every part; the evaluator reads roots
  only through `root_of`. `BenchSessionOut.robot_entity_id`, the wire field, is separate and may
  be null.

- **When the evaluator starts.** At start when the session has a declared root; otherwise at
  the first part that resolves. A session with no resolved part and no root runs none.
- **Evidence.** A finding's `evidence.robot_id` is the part's root (a lone part's is the part
  itself), and the narrator is told once per root.
- **`missing_signals`.** Written on robot roots only; nothing is written to a part root. What
  cannot be checked for a part is the structured list of §8.
- **Stream measures (from P5).** `sensor_frozen` and `sensor_out_of_range` judge a part's stream
  measures (§8) by quantity, inside their own rule ids; no rule is added
  ([findings.md §5](findings.md), "Stream measures"). A part with no position channel that
  streams a measure is judged in the rules' measure mode (`Needs.each`): `sensor_out_of_range`
  holds `frame_rate`, `brightness` and `closest_range` to their stated limits (tolerance 0), and
  `sensor_frozen` reads a `frame_signature` that repeats bit for bit. A part with a position
  channel is judged as before. `stream_gap`, `rate_drift` and `outside_baseline_band` already judge
  any channel, a measure included, the frame signature excepted for `outside_baseline_band` (a
  digest is an identity, not a value; it is given no band). No measure joins the six envelope quantities; the evaluator
  adds the measures a part declares or streams. Measure findings carry no cause candidates.

**What this leaves (decision 17, accepted).** A lone part kept out of the graph now raises
findings and narrations, which it did not before P1 (no evaluator ran for it). The existing
findings reads (`GET /findings`, `GET /findings/{id}`, SOL's finding tools) show such a finding to
teammates, as they show every finding about hidden hardware (hardware.md §1a, accepted residue).
No P1 read shows the hidden part, its name or its session: not the checks route, not the session
routes, not the runs routes and not the stream.

## 10. The model-call ledger

Each session counts the model calls made for it, per kind (`SessionManager.note_model_call`):

```text
  ModelCallKind = "notice" | "look" | "watch" | "narrator" | "summary"
```

An unknown kind is refused (`ValueError`). In P1 the narrator counts: a narration flush that makes
its one model call counts `narrator` once on its session; a blocked call (402, 429) or a failed
call counts nothing, and a ledger failure is logged and never stops the narration's write. From
P7 the session's counts are on the session's wire shape for its owner only (`model_calls`, §7).

**`notice` (from P2): every model call of a bench notice turn is counted, not the turn.** A
notice turn ([API-implementation.md §11](API-implementation.md), "The bench notice") is an
ordinary Build turn and may make several model calls (`turn_limits`, up to 18). The runner calls
back once per call it notes on its `TurnBudget` (`AgentRunContext.on_model_call`,
`TurnBudget(on_call=)`), and the notice's cap key decides where the call is counted:

- a **session** key: `SessionManager.note_model_call(project_id, session_id, "notice")` at each
  call (a session that ended mid-turn is ignored);
- a **run** key: the calls are tallied and written once when the stream ends, in its own
  database session, with `runs/store.py:count_run_call(db, project_id, run_id, "notice")` per call;
- a **person** key: tallied and written to the log line below only (there is no ledger to hold
  it).

When the stream ends one log line says `bench notice settled key=<session|run|person> calls=<n>`.
The session's ledger counts every member's notice calls about that session (the cap key is per
person, the ledger is per session). No other caller counts `notice`.

**`look` and `watch` (from P7, §16).** A look makes at most one model call:

- `look`: a scheduled look (a finding, a change, the cadence) and a look `bench.look` asks for at
  a live camera are each counted `look` once on the camera's session
  (`SessionManager.note_model_call(project_id, session_id, "look")`); a look at a recording is
  counted `look` on the run (`runs/store.py:count_run_call(db, project_id, run_id, "look")`).
- `watch`: each look of a `bench.watch` burst is counted `watch` on the camera's session.
- **One call, one kind.** Inside a turn whose budget already counts each call (a bench notice
  turn: its `TurnBudget` has an `on_call` hook, read through the read-only property
  `TurnBudget.counts_calls`), the turn counts the call when it is taken (`take_model_call` →
  `TurnBudget.note_model_call` → the hook), before it is sent: a look inside a notice turn is
  counted `notice`, also when it then ends `budget`, `rate_limited` or `timed_out`, and is never
  counted again as `look`.
- **Which calls count.** A call refused before it is sent (402, 429, the breaker, the turn's
  budget, no picture) is not counted; a call sent is counted, also when it timed out or failed
  (its usage is unknown: a cancelled gateway stream logs "model call abandoned before
  completion; usage unknown" and debits nobody, so the call may have reached the provider).
  One exception: a look at a recording whose keep the app's shutdown cut is not counted on its
  run, though its call was sent (§16.6).
  Inside a notice turn the turn counts the call when it is taken.

**On a run** (bench-runs.md "Model calls on a run"): a recording remembers each of its sessions'
counts when it starts; its final save adds, per key, the sum over its sessions of (count now
minus count at start, never below zero), so calls made before the recording began are not on the
run. `POST /bench/runs/{run_id}/narrate` adds one `summary` to the run when its reply was
model-made. Three stated bounds: a narrator call that lands after the run stopped (its flush runs
up to 10 s after a finding) is on the session's count and not on the run; so is a live look's or
a watch's call that was sent while the run recorded and returns after its final save (a look is
counted when it returns); a run whose capture was lost (API restart) and is closed by the stop
route's fallback carries only what its record already held.

## 11. Events

Data events (`services/events.emit_event`, consent-gated), identifiers and counts only, never
names or values:

| Event                            | When                                                                                               | Payload                                                                                              |
| -------------------------------- | -------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------- |
| `bench.session_started`          | a session opened (not on an attach)                                                                | `{provider, mode, session_id}` (unchanged)                                                           |
| `bench.session_stopped`          | a session stopped                                                                                  | `{provider, mode, session_id}` (unchanged)                                                           |
| `bench.run_started`              | a recording started (bench-runs.md)                                                                | `{run_id, session_ids, subject_kind}`                                                                |
| `bench.run_stopped`              | a recording stopped                                                                                | `{run_id, status}`                                                                                   |
| `bench.baseline_set`             | a run was made the baseline and its bands were written                                             | `{run_id, parts, bands, replaced}` (`parts` and `bands` counts; `replaced` the run ids unmarked)     |
| `bench.notice_sent`              | a bench notice was admitted (P2)                                                                   | `{event, key: "session" \| "run" \| "person", count}` (`count`: notices admitted on that key so far) |
| `bench.notice_capped`            | a bench notice refused by a counter at its limit (P2)                                              | `{event, key}`, once per counter that refuses, not per refused request (see below)                   |
| `bench.recording_cap_reached`    | a run's full rate stops at the session cap; Record starts overview-only at the project cap (P4)    | `{run_id, cap: "session" \| "project", bytes}`                                                       |
| `bench.run_summarized`           | a write-up is stored or regenerated (P4)                                                           | `{run_id, model_made, sol_mode, regenerated, stored}`                                                |
| `bench.run_exported`             | a recording or session file is downloaded (P4)                                                     | `{run_id, file: "recording" \| "manifest"}`                                                          |
| `bench.stream_opened`            | the media socket accepted an `open` (P5, §15)                                                      | `{session_id, stream_id, kind, codec}`                                                               |
| `bench.stream_ended`             | a stream ended (P5)                                                                                | `{session_id, stream_id, reason, units, bytes}`                                                      |
| `bench.stream_refused`           | a media socket closed with 4400, 4409, 4413, 4422 or 4429 after authentication (P5)                | `{session_id, code}` (once a socket)                                                                 |
| `bench.recording_import_started` | a recording file's upload was accepted: the 202 (P6, bench-runs.md "Recordings from a file")       | `{import_id, format, bytes}`                                                                         |
| `bench.recording_import_refused` | an upload refused at the project cap, the spool or the body (P6)                                   | `{reason}`                                                                                           |
| `bench.recording_imported`       | a recording file's job is `done` (P6)                                                              | `{import_id, run_id, format, channels, mapped, findings, duration_ms}`                               |
| `bench.recording_import_failed`  | a recording file's job is `failed` (P6)                                                            | `{import_id, run_id or null, reason, limit or null, stage}`                                          |
| `bench.recording_judged`         | an offline judging of a recording ends (P6)                                                        | `{run_id, parts, findings, pass: "import" or "mapping", failed}`                                     |
| `bench.channel_mapped`           | an approved `bench.map_channel` (P6, bench-tools.md §9)                                            | `{run_id, part_id}`                                                                                  |
| `bench.look`                     | every admitted look ends (P7, §16)                                                                 | `{look_id, session_id or run_id, trigger, stills, outcome, raised, finding_id or null}`              |
| `bench.look_skipped`             | a scheduled trigger is refused, once a record and reason (P7)                                      | `{session_id, reason}`                                                                               |
| `bench.watch_started`            | a watch starts (P7)                                                                                | `{session_id, watch_id, seconds}`                                                                    |
| `bench.watch_ended`              | a watch ends (P7)                                                                                  | `{session_id, watch_id, looks, reason}`                                                              |
| `bench.looks_set`                | `PUT .../looks` (P7)                                                                               | `{session_id, cadence_s}`                                                                            |
| `bench.test_saved`               | an approved `bench.save_test` (P9, bench-tools.md §11)                                             | `{entry_id, parts, clauses, replaced}`                                                               |
| `bench.test_started`             | `bench.run_test` start opened its session (P9, bench-tools.md §12) or stored a hardware mark (P9H) | `{entry_id, session_id}`; on hardware `{entry_id, session_id, where: "hardware"}`                    |
| `bench.test_judged`              | a `bench.run_test` judge, or a lazy expiry (P9); sim or hardware (P9H)                             | `{entry_id, verdict, failing_count, reason, where}` (`where` from P9H)                               |
| `bench.scene_picked`             | a scene turn admitted (P9, simulation.md §8a)                                                      | `{scene_id}`                                                                                         |
| `bench.robot_link_opened`        | a robot link's first verified data (P10, §17)                                                      | `{session_id, brain_id, carrier, cipher, channels}`                                                  |
| `bench.robot_link_carrier`       | each carrier switch of a robot link (P10)                                                          | `{session_id, brain_id, carrier, reason}`                                                            |
| `bench.robot_link_ended`         | every end path of a robot link (P10)                                                               | `{session_id, brain_id, reason, packets, rejected, late, dropped}`                                   |
| `bench.streamer_installed`       | the run of an approved `bench.install_streamer` succeeded (P10, bench-tools.md §14)                | `{brain_id, bytes, carrier, workspace: bool}`                                                        |
| `bench.robot_recording_pull`     | each state change of a robot recording's pull (P10, bench-runs.md)                                 | `{run_id, brain_id, state, bytes_done, bytes_total, stopped_reason}`                                 |
| `bench.robot_recording_deleted`  | `DELETE .../robot-recording` removed a run's copy on the robot (P10, bench-runs.md)                | `{run_id, brain_id, removed}`                                                                        |
| `rate_limit.exceeded`            | a look refused by `cap_reached`, `hourly` or `team_hourly`, once a bucket, person or team and hour | `{budget, retry_after_seconds}` (`budget`: below)                                                    |

The three stream events are emitted by the media socket, each in its own short transaction, for
the socket's user; none is a live event. A limit set from a camera window is onboarding's
`hardware.config_updated` (unchanged).

The look events (P7) are emitted server-side only, each in its own short transaction, as the
person the look is billed to (the camera session's owner for a scheduled look, the asker for an
asked look or a watch); they carry ids, fixed words and counts, never a still, a model's word, a
part name or a question. A look's `rate_limit.exceeded` names its `budget` as
`bench_look_session` (the session's cap, or a recording's per person), `bench_look_hourly` (a
person's hour) or `bench_look_team_hourly` (a team's hour); it is stored once a bucket and hour
for the cap (a live session's; a recording's run and person), and once a person or team and hour
for the hourly ceilings; the hour runs on the scheduler's monotonic clock.

The robot computer's events (P10, §17) are emitted server-side only (`emit_event`), with ids,
fixed words and counts only: never a topic, a path, a host name, a key or a value. From P10
`rate_limit.exceeded` also names `budget` `robot_link_start`, `robot_pull`, `robot_probe`,
`robot_stream_socket` or `robot_recording` (R3 and R4), with `retry_after_seconds`, for every refusal of §17.13, each emitted and
committed in its own short session before the refusal is raised.

Each is emitted once per action, whether the REST route or a SOL tool did it. A bench notice
turn emits no `sol.message`; the automatic opening of the SOL sidebar on the first add emits no
client event, so `bench.notice_sent` is its record.

`bench.notice_capped` is stored at the first refusal a counter at its limit makes:

- once per cap key (a session, a run, or a person's project hour), at its first refusal by that
  key's own cap;
- once per person, project and UTC hour when the hourly ceiling refuses, whatever keys were
  asked in that hour (`key` is the kind of the key that was asked);
- never for a refusal by a full table, by a person's quota of table entries, or by a cap set to
  zero: those have no counter at its limit to remember the refusal on
  ([API-implementation.md §11](API-implementation.md), "The bench notice", State).

## 12. Reserved for later phases

Documented now so P1's shapes leave room; no P1 code builds them.

- **IngestedPacket, built in P3 (§14, `graph/telemetry.py`).** A frozen dataclass
  `{project_id: UUID, session_id: UUID | None, packet: TelemetryPacket (timestamp on the session axis), producer_at: datetime | None (None when not placed), entity_id: UUID | None, source: str | None}`.
  `TelemetryPlumbing.capture_sink` is `Callable[[IngestedPacket], None] | None`, called inside
  `ingest` in the order resolve → placement → the sink → the buffers.
- **The replay object: reserved, not built: a recording plays in the session view (P6,
  bench-runs.md "Recordings from a file").** `BenchSessionOut.device.replay`, and the same object
  on the once-a-second snapshot frame under the additive key `replay`:
  `{run_id: UUID, state: "playing" | "paused" | "ended", speed: float (0.5..4), wall_anchor: datetime, recorded_anchor_ms: int, duration_ms: int, epoch: int}`.
  Control is `POST /bench/sessions/{id}/replay`. No new WebSocket frame type.
- **The stream chunk seam**: frozen in P5 (§15).

The part-view row, reserved here in P1, is frozen and built in P2 (§13).

## 13. `GET /bench/part-views` (SOLUSDEV-330 P2)

What the bench draws for each part, one row per hardware part the caller can see. The add menu,
the picker and the windows all read this one route: there is no second status source on the
bench ([live-bench.md](../wireflows/live-bench.md)).

```text
  GET /api/v1/projects/{project_id}/bench/part-views?root_id=<uuid>
```

- `root_id` is repeatable, 0 to 16 values; more is `422 validation_error`.
- `200 {data: PartViewsOut}`. Read only, any member (a viewer included). No token 401; a
  non-member or another team's project 404 (`ProjectCtx`).
- With no `root_id` it lists every hardware part the caller can see; with some, the rows whose
  `entity_id` or `root_id` is one of them. An unknown, foreign or hidden `root_id` matches nothing
  (no 404: no existence oracle).
- The route reads Solus's own state only: it makes no connector call.

**Shapes** (`livebench/bench_part_view_types.py`; every model `frozen=True, extra="forbid"`; fields in
declaration order):

```text
  MAX_VIEW_ROOTS: Final = 16
  MAX_VIEW_PARTS: Final = 256
  MAX_VIEW_CHANNELS: Final = 64
  MAX_VIEW_BOUNDS: Final = 64
  MAX_DEVICE_KEYS: Final = 8
  PartStatusKind = Literal["connected", "not_connected", "identifying", "last_seen", "streaming"]
  BoundSlot = Literal["nominal", "warn", "limit", "rate"]

  PartViewChannel
      name: str = Field(min_length=1, max_length=128)
      unit: str | None = Field(default=None, max_length=32)
      display: ChannelDisplay = "plot"            # hardware/config.py; always on this wire
      range: ChannelRange | None = None           # {min, max}, a display range, never a bound
      role: Literal["primary", "diagnostic"] | None = None   # the live driver's word, else None
      declared: bool = True                       # False: seen live, not in the part's config
      live: bool = False                          # on an active session the caller sees

  PartViewBound
      slot: BoundSlot
      quantity: str | None = Field(default=None, max_length=32)     # one of envelopes.QUANTITIES or measure_limits.MEASURES (from P5)
      channel: str | None = Field(default=None, max_length=128)     # set for a per-channel measured band
      lo: FiniteFloat | None = None
      hi: FiniteFloat | None = None
      hz: FiniteFloat | None = None               # slot "rate" only
      unit: str | None = Field(default=None, max_length=32)
      source: str = Field(min_length=1, max_length=32)    # config|definition|scene|sim|measured|learned|derived

  PartViewStatus
      kind: PartStatusKind
      at: AwareDatetime | None = None             # kind "last_seen": when the caller's machine last saw its device
      session_id: UUID | None = None              # the active session, visible to the caller, that carries the part

  PartViewGroup
      id: UUID
      name: str = Field(min_length=1, max_length=160)

  PartViewRow
      entity_id: UUID
      name: str = Field(min_length=1, max_length=160)
      model: str | None = Field(default=None, max_length=128)
      root_id: UUID                               # its robot, else the part itself
      robot_id: UUID | None = None
      robot_name: str | None = Field(default=None, max_length=160)
      robot_in_graph: bool | None = None          # the robot's own flag; None with no visible robot
      in_graph: bool = True
      plain: bool = False                         # True: this row is a Physical Robot that holds no part (a plain connection)
      device_keys: list[str] = Field(default_factory=list, max_length=8)      # each 1..256 chars
      channels: list[PartViewChannel] = Field(default_factory=list, max_length=64)
      limits: list[PartViewBound] = Field(default_factory=list, max_length=64)   # slots warn, limit
      bands: list[PartViewBound] = Field(default_factory=list, max_length=64)    # slots nominal, rate
      status: PartViewStatus
      subassembly: PartViewGroup | None = None
      cad_node_id: UUID | None = None
      truncated: bool = False                     # a list above was cut to its cap
      cad_link: CadLinkOut | None = None          # P8: the part's one CAD link, live or broken (below)

  PartViewsOut
      parts: list[PartViewRow] = Field(default_factory=list, max_length=256)
      complete: bool = True                       # False: more than 256 rows matched
```

The committed wire fixture is `packages/api/tests/fixtures/bench_wire/part_views.json`; the
desktop decodes it strictly (an unknown key, a 257th part, a 65th channel, a non-finite bound, an
unknown status kind and an unknown display are refused: this is a REST read, not the stream).

**How a row is built** (`livebench/bench_part_views.py:part_views`):

- **Which rows.** The Hardware page's rule (`features/hardware/partsModel.ts:rowsByGroup` and
  `groupParts`), run once on the server with the helpers `hardware/store.py` and
  `hardware/ownership.py` already have (`PART_KINDS`, `ownership_edge`, `visible_to`): a live
  part-like entity the viewer can see that a manual Physical Robot holds, or whose `origin` is
  `manual`. A connector's part that no robot holds is workspace design and gets no row. One
  statement selects them oldest first (`created_at`, then id) with `limit 257`; `root_id` narrows
  it in the statement (the part's id or its owner's id is one of them), so the filter is applied
  before the cap; the 257th row sets `complete = False`. Owners come from one more statement over
  the same ownership edges: no per-row `current_parent` call and no page scan (`list_parts` lists
  newest first and reads one parent per row, so it is not used), so a read of 300 parts
  makes as many statements as a read of 3. A manual Physical Robot the viewer can see that holds
  no part gets one row of its own with `plain = True` (`entity_id` and `root_id` the robot,
  `robot_id` null). Order on the wire: robots oldest first, their parts oldest first, then lone
  parts oldest first, then plain rows.
- **`name`, `model`, `robot_name`**: `single_line` of the entity name, `attrs.model`, the robot's
  name. `robot_in_graph` is the robot's `in_graph`.
- **`device_keys`**: the ids the resolver answers for this part (`graph/resolver.py`): its
  `external_ref`, each `attrs.ref_aliases` entry, each `attrs.sim_aliases[].device_id`;
  duplicates dropped, first 8.
- **`channels`**: the part's config telemetry (`PartConfig.telemetry` from
  `load_envelope_inputs(...)[part].config`), each with its unit, display and range; then, for an
  active session the caller sees that holds the part, each channel the session's checks (§8,
  `SessionManager.checks(...)`, `PartCheck.channels`) list for the part that the config does not
  declare (`declared=False`, with the unit the checks give). `role` comes from
  `SessionManager.channel_roles(project_id, device_id)` for the part's device keys; `live` is true
  when the name is in those checks. Before a session's first assessment (about a second) its part
  reads `connected` with no live channel yet. First 64, declared first. A session that ended
  between the list and the checks read (`SessionNotFoundError`) counts as no checks.
- **`limits` and `bands`**: from `part_envelopes(...)` (one `Envelope` per quantity): `limit` and `warn`
  bounds go to `limits`, `nominal` to `bands`, each with its `bounds_source[slot]`; `expected_hz`
  becomes a `rate` row with `bounds_source["expected_hz"]`. Then one `nominal` row (and a `rate`
  row when it has `hz`) per `attrs.measured` channel no envelope carries, `source="measured"`,
  `channel` set: its quantity (`name.rsplit(".", 1)[-1]`) is not one of `QUANTITIES` or
  `MEASURES`, or the part's config does not declare this exact channel for that quantity (a bare
  `brightness` a camera streams without declaring it). A band is never drawn twice: it is drawn
  once when its quantity's envelope tells it or its channel row shows it. A band on a declared
  channel that its envelope leaves out (a higher source owns the nominal, or the band's unit is
  not the channel's) is drawn nowhere; the envelope's own nominal, if any, is shown instead.
- **`status`**, one rule, the same words the Hardware page derives (`partStatus.ts:deriveStatus`):

  1. `identifying`: the caller's own machine remembers the part's device (`hardware/device_memory.py`,
     rows of `attrs.devices` on a machine `owns_machine` says is theirs) with `present` true and
     `state == "inspecting"`, and the caller has not said "Not now" to it.
  2. `connected` (`streaming` for a `plain` row, the page's "Unknown, streaming"): an active
     session the caller sees has resolved the part (`session_id` set), or its robot's
     `attrs.connection.status == "connected"`, or the remembered device is `present`, or its robot
     holds a robot computer the caller may see, connected (`ssh.by`) and approved Live Bench's
     streamer for (an approved `bench.install_streamer` card of the caller's, in this project,
     naming that brain and, once a start has built the streamer in this API process, that build's
     digest; nothing is built for this read: before the first build the brain alone decides, and
     the start answers `streamer_missing`).
  3. `last_seen` with `at`: the machine remembers the device and it is not present.
  4. `not_connected`: otherwise.

  The part's device is `attrs.device_ref` when set; else a device whose holders
  (`device_memory.device_context(...).holders`) include the part or its robot. The memory is the machine owner's alone, so a teammate reads only rules 2
  (session or connection) and 4. The page's `not_seen` ("Not seen yet") is never produced: what
  the workspace only describes has no row.

- **`cad_node_id`**: the other end of the part's `same_as` edge (`linking/linker.py:RELATION_SAME_AS`,
  `origin == LINK_ORIGIN`, `attrs.matched is True`, confidence at least 0.8) when exactly one such
  edge leads to a live mechanical, connector-origin entity the caller can see; else null.
  **From P8 a manual confirmed link counts too** (`livebench/cad_links.py`, one predicate that
  `bench_subassembly._bsa_links` calls, so `cad_node_id` and `subassembly` follow the same rule).
  A link is a `same_as` edge between a part of `hardware.store.PART_KINDS` and a live
  connector-origin mechanical node the caller may see that is either (a) the fingerprint link
  above (origin `fingerprint`, `attrs.matched`, confidence at least 0.8), or (b) origin `manual`,
  confidence 1.0, with a `USER_CONFIRMED` evidence entry (the edge `hardware.link_part` writes).
  Either direction; de-duplicated by CAD node. A part with two different CAD nodes has none (as
  before). The part side is scoped too: a link to a part the caller may not read is no link for
  them. This changes, at once, what the Actuators grouping and the no-twin line show for every
  existing onboarding link.
- **`cad_link`** (P8), `CadLinkOut` (bench-scene.md "The twin", "Words and shapes"):

  ```text
    CadLinkState = Literal["live", "broken"]
    CadLinkReason = Literal["removed_from_cad", "link_retracted"]   # a revoked connection breaks no link
    CadLinkOut
        state: CadLinkState
        cad_node_id: UUID
        name: str = Field(max_length=160)        # the CAD node's name as last synced
        reason: CadLinkReason | None = None      # set exactly when state == "broken"
        broken_at: AwareDatetime | None = None
  ```

  - `live` with the node when the part has exactly one live link;
  - `broken`, reason `removed_from_cad`, `broken_at` the node's `deleted_at`, when its only link's
    CAD end was tombstoned by a sync (the body is gone from the CAD); the `same_as` row is
    unchanged and the name is the one last synced;
  - `broken`, reason `link_retracted`, when a fingerprint link was retracted by the linker with its
    CAD end tombstoned;
  - `null` otherwise.

  Read with tombstoned CAD ends included, in the caller's scope. Nothing is written and no
  finding is raised: a link that broke after a sync is flagged, not dropped. **A revoked
  connection breaks no link**: the `Source` row stays (`DISCONNECTED`), the CAD rows keep
  `origin = "connector"` and their `source_id`, so the link stays `live` and the twin draws the
  kept meshes. **A source disconnected with `retain_entities=true`** turns its CAD rows into
  manual nodes (`source_id` null, `origin = "manual"`) and deletes the `Source` row and its
  meshes: such a node is not a CAD node for the twin, a link to it is no link and `cad_link` is
  null (the part reads the no-twin line). A disconnect without `retain_entities` deletes the rows
  and their edges: `cad_link` null. An absent `cad_link` key decodes as null on the desktop.

- **`subassembly`**: from `cad_node_id`, walk the CAD hierarchy upward (at most 8 steps, never
  looping on a cycle). The walk follows the hierarchy both ways it is stored: `part_of` edges
  (child to parent, what the mechanical connector writes) and `contains` edges (parent to
  child). A parent is accepted only when it is a live mechanical node of a part kind
  (`PART_KINDS`) that the caller can see, so a CAD document that wraps the top assembly and a
  robot that holds a CAD part are not parents. A node with two different parents has no group.
  The group is the nearest ancestor with `attrs.is_assembly is True` that itself has such a
  parent (so the top assembly is not a group); `{id, name}` of that ancestor, else null. One
  helper, `livebench/bench_subassembly.py:subassemblies_of`, reused by P4 and P8. A robot whose
  CAD is flat has one group, so the bench draws no tabs.
- **Every string** goes through `single_line`.

**Visibility.** Every read runs under the route's scope (hardware.md §1a); a part, robot, CAD node
or session hidden from the caller contributes nothing (not its name, not its id):

- a hidden part has no row, with or without `root_id=<its id>`, and no row names it;
- a visible part of a hidden robot names no robot (`robot_id`, `robot_name` null) and has
  `robot_in_graph` null;
- a session hidden from the caller does not make a part `connected`;
- a part the caller can see whose only session is hidden from them (it also carries a hidden part)
  has no `session_id`, no `live` channel and no undeclared channel from that session;
- a teammate's `status` never says `identifying` or `last_seen` (the device memory is its machine
  owner's).

**Caps.** At most 16 `root_id` values (422 past them), 256 rows (`complete` false past them), 64
channels, 64 limits and 64 bands per row, 8 device keys (`truncated` true when a list was cut).

## 14. The session time axis (SOLUSDEV-330 P3)

A real session places the packets of a device whose producer has no wall clock on one time axis,
the session's, so every reader sees the same instants (telemetry-packet.md §3). The estimator is
`livebench/session_clock.py:SessionClocks`, one per session, pure (no I/O, no database); its types
and thresholds are `livebench/session_clock_types.py`.

**The arrival stamp.** The session's tap takes one `Arrival` as its first step, before anything
awaits: `wall_us`, the arrival on the session's axis, and `mono_ns`, the host's monotonic clock.
The anchors are read when the session starts, from the manager's `ArrivalClock`
(`SessionManager.clock`): `wall_us` is the wall anchor plus the monotonic time since the monotonic
anchor. Both clocks are read at every arrival. A host step: when the wall clock reads more than
1 s off the axis, either way (a suspend, which the monotonic clock does not count, a manual change
or an NTP step), the session re-anchors the axis on that reading and logs it, so the axis stays on
the wall clock that host-stamped sources, the stream and the recordings read. Each device whose
basis is not `wall` then starts a new segment at its next packet: a hold still open settles
first, on the old axis; the basis is decided again, and a moved device holds again and measures
its offset again; its placed times are no longer kept after the ones before the step. A step alone
is not a reset: `resets` does not count it and the link counters keep their `seq` state. A restart
seen at that packet (a `seq` below 16 that fell back, or a moved device's lower `seq` with a
producer time more than 1 s back, or with no `seq` a producer time more than 1 s back that no
counter wrap over the monotonic or the axis time since its last packet explains) is still a reset, counted as
below. With no `seq` the session cannot tell a restart from a wrap inside a long suspend whose clock
drifted more than the wrap tolerance (50 ms plus the jitter): that wrap reads as one reset. A `wall` device keeps its basis, state and who stamps across a step and is stored as sent
(a host-stamped packet may carry a time stamped before the step). Its packet the step is first
seen on takes no delay sample, for the same reason; its delay samples start again on the new axis
with its next packet. A device in state `host` also takes none from a packet more than 1 s off its
arrival, either way: the axis and the host's wall agree within 1 s, so that stamp is stale (packets
queued before the step, read after it); such a packet is still counted and stored as sent. So a
device-stamped wall source that agreed with the host before a step of more than 5 s stays as sent,
off the new axis by the step, until its next reset. The same stamp feeds the link counters (§7):
its monotonic part the rate buckets and `status`, its time on the axis `last_at`.

**The basis**, decided per device id from its first packet, and again at each reset (below) and
host step (above; a `wall` basis is kept at a step):

| the first packet                  | basis        | state                                          | placed (real session) |
| --------------------------------- | ------------ | ---------------------------------------------- | --------------------- |
| within 5 s of its arrival         | `wall`       | `host` when the host stamps it, else `as_sent` | no                    |
| a producer time before 2001-01-01 | `since_boot` | `estimating`, then `aligned`                   | yes                   |
| any other                         | `recorded`   | `estimating`, then `aligned`                   | yes                   |

A device that is not placed reads `as_sent` unless its basis is `wall` and the host stamps it.

**Who stamps** (`clock.stamped_by`). The session reads its connection's `stamps` device fact
(hardware.md §6, "Who stamps a driver's data"), keyed by device ref; a device id takes the entry of
the longest ref it equals or extends by `/`. `host` and `device` read as stated; `per_packet` reads
`host` when the first packet of the device's segment came 0 to 50 ms before it arrived, else
`device`. A device with no entry reads `device` for a `since_boot` basis (the host never sends time
since boot), else `unknown`. Who stamps decides a wall device's state (`host` or `as_sent`); it
never decides whether a packet is placed.

**What is moved.** A real session's `since_boot` and `recorded` devices. Every packet of a sim-mode
session (the simulators and `mcap-replay`), and every packet that arrives with no session
(`POST /bench/telemetry`), is stored as sent, whatever its basis.

**The hold.** A moved device's packets are held, not ingested, while its clock is `estimating`. A
hold settles at its own packet that finds it holding 8 packets over 0.5 s, or spanning 2 s, or
holding 256 packets (or the session holding 1024 packets in all), or at any packet of the same
brain (another device's of the same device ref) 2 s or more after its first. Its age and span are
measured on the host's monotonic clock, so a host step does not change when another packet finds
a hold due (the stepped device's own next packet settles its hold on the old axis, above).
Another device's packet that settles a hold hands its packets over first, before its own, in the
order the holds opened; it goes to that brain's own windows, and another brain's packet never
settles it. A packet the session does not admit (picked parts, or the unresolved cap, §6) settles
nothing. There is no timer. On settle the offset is the minimum of arrival −
producer time (unwrapped) over the held packets, the state becomes `aligned`, and the held packets
are placed and ingested in arrival order, each with its own arrival. The visible cost: a source of
4 packets a second or more appears 0.5 to 2 s after it starts, and again after each reset or host
step; a slower one waits for its brain's first packet (its own or another device's) 2 s or more
after its first held one. During a source's first hold nothing of it is placed or counted, so it
has no link row (its window reads `no data yet`, wireflow §6); after a reset or host step its row
already exists and reads `estimating`. A held packet is in flight (§6). The held packets of a
source that stops before its hold settles are dropped at the session's end: a session that stops
while packets are held drops them and logs how many.

**Placement and refinement.** placed = min(producer time unwrapped + offset, arrival), then at
least the device's previous placed time + 1 µs. After the hold, each packet lowers the minimum of
arrival − producer time kept for its second; the target is the lowest over the last 10 s (the
lower envelope), and the offset moves toward it, in either direction, by at most 10 ms per second
of arrival time passed. So a placed time is never later than its arrival (by more than the 1 µs of
the second clamp) and never at or before the device's previous one since the last host step. A
producer clock that runs fast is followed; one that runs slow lags by its drift over the 10 s
window (50 ms at −0.5 %).

**Wraps, restarts, resets and jumps.**

- **A restart**: `seq` falls back below 16 (with a `seq` before it). It is a reset, whatever the
  basis.
- **Out of order**: a moved device's `seq` at or below its last one, not a restart, with a producer
  time no more than 1 s below the latest one. The packet is placed with the current offset under
  the two clamps; no wrap, no reset. A lower `seq` with a producer time further back is a restart
  the host did not see start: it falls back (below), and no wrap fits a `seq` that went back, so it
  is a reset.
- **A wrap**: a moved device's producer time falls back, not a restart and not out of order, and
  the time the arrival gap predicts lies a power of two of µs above it, from 2^20 to 2^40 (2^32 for
  `micros()`), within 50 ms plus the jitter; when both are set, `seq` has advanced by 1 up to the
  packets the gap holds + 2. It is unwrapped: the offset is kept, `wraps` counts it and the
  modulus is remembered for the device. A fall back that no power of two fits is a reset.
- **A jump**: an aligned packet that the offset would place more than 1 s after its arrival. It is
  a reset.
- **A reset** is counted in `resets`. A hold still open settles first with what it holds; then the
  basis is decided again on this packet, and a moved device holds again (a new segment of its
  clock). The reset re-bases the device's `seq` in the link counters, so nothing reads as out of
  order or dropped, and resets the session observer's state for the device
  (`SessionObserver.forget`). A device's first reset is logged at info.

Wraps and resets are shown on the link row (§7) and in Topology; they raise no finding and send no
notice.

**The bounds** (device input is untrusted). A session keeps clock state for 256 device ids; a
device past them is stored as sent and its rows read `clock` null (one warning a session). A device
holds at most 256 packets and a session 1024; a device keeps at most 8 segments and 256 delay
samples. A producer time before 1970 or after 2255 is stored as sent and changes no state. Nothing a
board sends raises out of the tap.

**What reads the axis.** The entity buffer and the unresolved-device ring store placed times, so the
stream, `device-recent`, the summaries, the window evaluator and its rules, `SessionView.parts`, the
observer's events, `last_summary` and SOL's reads share one axis. The tap hands the window
aggregators what it took: a packet it did not admit at its arrival (a copy stamped with the
arrival; a sim session's as sent), none while one is held, the placed packets when a hold settles. The fault watchdog still sees the producer's intervals, and one odd
interval at a wrap.

**The recording.** A recording takes each packet as placed, with the producer's own time beside it
(`producer_at`) when the session placed it, and the run keeps each recorded device's clock
(bench-runs.md "Per viewer" and the manifest paragraph). No data event is added. A recording skips
a placed packet whose placed time is before its `started_at`, so after a host step back larger
than the time recorded so far the placed sources' packets are skipped until the axis passes
`started_at` again; a host-stamped source's packets are kept.

**A robot link (SOLUSDEV-330 P10, §17).** The contract states it
([telemetry-packet.md](../contracts/telemetry-packet.md), "A robot link (SOLUSDEV-330 P10)"):

> A packet that arrives over a robot computer's link (ADR-044 item 5) is placed with the link's
> measured offset instead of an estimate: placed = producer timestamp (unwrapped) + the link's
> offset, where the offset is laptop time minus robot time, measured over the SSH control channel
> when the link opens (the minimum round trip of 8 pings) and then refined from the link's echoes
> along the minimum round trip of the last 10 s, moving at no more than 10 ms per second. Such a
> packet is never held, keeps its basis word (`wall` within 5 s of arrival, else `recorded`), reads
> stamped by the device, and its clock method is `ssh-rtt8`, then `udp-echo`. A placed time is
> never later than its arrival nor earlier than the device's previous placed time. The link
> releases each channel's packets in order and drops, before the session sees it, a packet whose
> per-channel sequence is at or below one already released (counted as late, never placed), so the
> late-packet rule above does not apply to a robot link's sources. Nothing is written to the
> brain's recorded offset, and nothing is seeded from it.

How it is built: the link hands the session its offset as a device fact, `offsets`
(`{"ssh:<fp>": <link_offset_us int>}`, host minus robot, in µs; one entry a link, keyed by the
computer's source ref, since a link has one clock), and `SessionClocks(..., offsets=...)` reads it
again on each call (`bench_session_index.offsets_of`: keys `ssh:` and the fingerprint grammar, at
most `MAX_SESSION_LINKS` entries, ints within ±86,400,000,000 µs, else `{}`). A device whose source
has a known offset is placed by the known-offset path, never held, so it reads no `stamps` table
(whose 64-entry cap, `MAX_STAMPS`, does not apply to it). Every other device is placed as above,
unchanged. So the session never sees a robot source go backwards: `out_of_order` stays 0 for them.
The producer's own time is kept in the recording (ADR-044 item 3).

## 15. Camera streams (SOLUSDEV-330 P5)

A camera part on this computer reaches the local API from the desktop app. The app opens the
camera itself (the main window only, [local-connections.md](../architecture/local-connections.md)),
plays it in the camera's window, computes measures from its frames and sends them as packets,
and encodes video only while a run records the session. The API never decodes video. This
section freezes the stream seam reserved in §12.

**Nothing is stored while no run records** (ruling 9). Live video never leaves the app until a
run records the session; then its access units go to the recording only (bench-runs.md "Video
(P5)"). The measures go through the one ingest like any packet. From P7 a still of a camera
leaves the app only in answer to the server's still request, for a look (§15.3, "Stills for SOL").

### 15.1 The `local_media` provider (decision 27)

```text
  LocalMediaRealConfig (extra forbid):
    provider: "local_media"
    part_ids: [UUID]  1..8 (MAX_SESSION_STREAMS), no duplicates (a duplicate is 422)
```

`local_media` is a real provider (`mode: "real"`); its config has no `window_seconds` (the
session's window is the default). `open_bench_session` hands a `LocalMediaRealConfig` to
`livebench/local_media.py:local_media_start` first thing. The rules:

- **Who may start (LM1).** A hosted API, or a local one in production (`watcher_wanted`), answers
  `503 source_unavailable` "Cameras on this computer need the local API". Then the parts are
  resolved as for `parts`: an unknown, another team's or a hidden part is `404 not_found`; parts
  of two roots are `422 subject_split`. Each part must have a config telemetry channel with
  display `video` (`422 not_a_camera`, naming no part) and a device key: its `external_ref`, the
  identity the resolver answers (`422 no_device_key`). A camera that is not a part gets no session
  and no stream (ruling 12).
- **Attach or widen by root (LM2).** A person has at most one active `local_media` session a root.
  Where the caller owns one of the asked cameras' root, it is answered `200` with that record;
  nothing opens and no event is emitted. When it lacks some of the asked cameras, they join it
  first: its ingest filter, its `subject.part_ids`, and its connection (each may open a stream,
  and its device key is declared `stamps: host`). The widen also adds their keys to the session's
  clock, so an added camera's link and its run clock row read `stamped_by` `host` (state `host`)
  as a start's cameras do; a device whose clock segment already began keeps its `stamped_by`
  until its next segment; its measures are never held or moved either way. A widen past 8 cameras (`MAX_SESSION_STREAMS`) is
  `422 validation_error` and changes nothing. A teammate's session of the root is never attached
  to or widened: they get their own. One person's starts of one root run one at a time, so two
  concurrent starts give one session. A camera holds no board, so the restart check (§5) never
  asks.
- **Open (LM3).** Label `Camera on this computer · {root name}`; `device` null; the subject is
  `parts` when the root is a robot, else `part`, with the root, its name and the asked parts as
  `part_ids` (the parts are always named, so a session naming a hidden part is hidden whole, §6);
  `started_via` the caller's. `bench.session_started` is emitted as for any start. The project's
  cap of 4 active sessions holds (`409 too_many_sessions`, §4).
- **The pump (LM4).** The session's connection is fed by the media socket (§15.3): its packets
  wait in a queue of at most 1,024 (`LOCAL_MEDIA_QUEUE_MAX`) and one task, `local-media-pump`,
  hands each to the session's tap. A packet that finds the queue full is refused and counted,
  never waited for. No window summary is built, so a `local_media` session's `last_summary` is
  null for everyone.
- **Clock and link (LM5).** The connection's device facts declare `stamps: host` for each camera's
  device key, so a camera's measures read clock state `host` on a `wall` basis and are never held
  or moved (§14). Every link row of the session reads carrier `local` (§7); the desktop words it
  `this computer`.
- **Streams on the record (LM6).** `BenchSessionOut.streams` lists the session's stream rows
  (§15.2), presented per viewer (§7).
- **Ending (LM7).** Stopping the session first stops a hardware routine whose running Run records it
  (it ends `stopped` and files its Run), then marks the session ended and ends every live stream
  `session_ended` and closes every recording's video sink of the session. Taking the last camera off
  the bench stops the session (the desktop does it, as for any session it owns); a run that records
  only that session ends `interrupted` at its next checkpoint (bench-runs.md). An ended stream stays
  listed; ended sessions live in the project's ring of 32 like every session.

| HTTP | `error.code`         | When                                                                             |
| ---- | -------------------- | -------------------------------------------------------------------------------- |
| 503  | `source_unavailable` | no local API on this computer (LM1)                                              |
| 404  | `not_found`          | a part that is not a live entity of this project, or that the caller may not see |
| 409  | `too_many_sessions`  | the project already has 4 active sessions                                        |
| 422  | `validation_error`   | no part, more than 8, a duplicate, an unknown field; a widen past 8 (LM2)        |
| 422  | `subject_split`      | parts of two roots                                                               |
| 422  | `not_a_camera`       | a part with no config telemetry channel of display `video` (no part is named)    |
| 422  | `no_device_key`      | a part with no device key (`external_ref`)                                       |

### 15.2 `SessionStreamOut`

One stream of a session (`livebench/session_stream_types.py`, frozen, `extra="forbid"`; field
order is declaration order). A stream is one camera's socket: it opens when the socket's `open`
is accepted and ends when the socket closes, when its open is refused after `opened`, or when the
session ends.

```text
  StreamKind = Literal["video", "scan", "points"]
  StreamStatus = Literal["live", "ended"]
  StreamEndReason = Literal["closed", "session_ended", "refused"]
  SensorKind = Literal["camera", "lidar"]

  StreamClockOut (FrozenModel)
      basis: Literal["wall"]
      stamped_by: Literal["host"]

  SessionStreamOut (FrozenModel)              # one stream of a session, as BenchSessionOut carries it
      stream_id: UUID
      part_id: UUID
      device_id: str = Field(min_length=1, max_length=512)   # the part's device key (§15.1); its measures carry it
      kind: StreamKind
      codec: str = Field(min_length=1, max_length=64)
      width: int | None = Field(default=None, ge=1, le=MAX_VIDEO_WIDTH)
      height: int | None = Field(default=None, ge=1, le=MAX_VIDEO_HEIGHT)
      fps: float | None = Field(default=None, gt=0, le=MAX_VIDEO_FPS)
      clock: StreamClockOut
      producer: str = Field(min_length=1, max_length=128)
      status: StreamStatus
      started_at: AwareDatetime
      ended_at: AwareDatetime | None = None
      end_reason: StreamEndReason | None = None
      units: int = Field(default=0, ge=0)     # access units the run took (recording only)
      bytes: int = Field(default=0, ge=0)     # their bytes
      # validator: status "ended" <=> ended_at and end_reason set

  sensor_kind_of(kind: StreamKind) -> SensorKind          # video -> "camera"; scan, points -> "lidar"
```

`device_id` is the camera part's device key (§15.1, LM1). `codec` is `avc1.42E01F` (H.264
constrained baseline, level 3.1, Annex B) and `producer` is `this-computer`. Kinds `scan` and
`points` are declared for P6 and P10; P5 opens `video` only. `units` and `bytes` count what a run
took from the stream, so a stream that was never recorded reads 0 and 0.

**A robot computer's streams (SOLUSDEV-330 P10, §17).** A robot link lists its video, scan and
point streams (a mapped camera or lidar part's, §17.9) in the same table
(`RobotLinkConnection.streams`; a robot of several brains answers every brain's rows in one table,
so two robot computers list both computers' rows, read `[]` past `MAX_SESSION_STREAM_ROWS` as any
table). For them the shape widens:

```text
  StreamClockOut.stamped_by: Literal["host", "device"]
  SessionStreamOut.codec: "avc1." + 6 hex digits of either case (avc1.42E01F, avc1.64001f), or "vp8"
  SessionStreamOut.producer: may be "robot-computer"
  SessionStreamOut, new optional fields, last:
      brain_id: UUID | None = None                                       # the robot computer's SSH brain
      encoder: EncoderWord | None = None                                 # "hardware" | "x264" | "vp8" (§17.6)
      encoder_cpu_pct: float | None = Field(default=None, ge=0, le=1600) # the encoder child's CPU on the robot
```

A P5 row dumps exactly as before (the None-omitting serializer, as P5b's rule). The app reads a
robot computer's units on its own socket (§17.12, R5), not on the media socket.

**How many fit** (decision 31). A session holds at most 8 live streams (one root's cameras,
`MAX_SESSION_STREAMS`) and lists at most 32 rows, live and ended (`MAX_SESSION_STREAM_ROWS`; past
them the oldest ended row leaves first, a live row never does). A project holds at most 4 active
sessions (§4), and each lone camera is a root of its own, so beside a robot with cameras (its
hardware session and its `local_media` session) 2 lone-camera sessions fit, beside a robot without
cameras 3, and with no robot 4; a 5th start answers `409 too_many_sessions`. One user's media
sockets are bounded by 32, which is that worst case, and the process by 64. The 4 active sessions
a project do not move: more cameras come from more cameras a root, not more sessions. Adding a
robot's cameras one at a time widens the person's one `local_media` session of that robot (LM2),
so it takes no new slot, up to its 8 cameras. At 640 x 360
and 1 Mbit/s a camera, 8 recorded cameras and their telemetry reach the 512 MiB session cap in
about 8 minutes (4 cameras: about 17); at the cap video stops with the full rate and the run says
when (bench-runs.md "Video (P5)").

### 15.3 The media socket

`WS /ws/v1/bench/sessions/{session_id}/media`, **one socket per stream** (`livebench/media_socket.py`,
its own router). It is not in `openapi.json`. Only the session's owner sends: no teammate can put
a frame into someone's session.

```text
  # app -> API, text (BaseModel, extra="forbid")
  MediaAuthenticate:  type: Literal["authenticate"]; token: str (1..8192, repr=False); project_id: UUID
  MediaOpen:          type: Literal["open"]; part_id: UUID; kind: Literal["video"];
                      codec: Literal["avc1.42E01F"]; width: int (16..MAX_VIDEO_WIDTH);
                      height: int (16..MAX_VIDEO_HEIGHT); fps: float (gt 0, le MAX_VIDEO_FPS);
                      stills: bool = False             # from P7: the app answers still requests (below)
  MediaPackets:       type: Literal["packets"]; packets: list[dict[str, Any]] (1..MEDIA_PACKETS_PER_FRAME)
  MediaGap:           type: Literal["gap"]; from_us: int (0..MAX_SAFE_INT); to_us: int (0..MAX_SAFE_INT);
                      count: int (1..1_000_000)        # validator: to_us >= from_us
  MediaStillsSent:    type: Literal["stills_sent"]; request_id: UUID; count: int (0..3)   # from P7 (below)
  MediaText = Annotated[MediaPackets | MediaGap | MediaStillsSent, Field(discriminator="type")]   # every text frame after `open`

  # API -> app, text, built by the server only
  {"type": "opened", "stream_id": "<uuid>", "device_id": "<key>", "record": <bool>}
  {"type": "record", "on": <bool>}
  {"type": "still", ...}                           # from P7: a still request (below), only on a socket opened with stills

  # app -> API, binary: one access unit (livebench/media_units.py); from P7 a version-2 frame is a still (below)
  byte 0      version (MEDIA_UNIT_VERSION, 1)
  byte 1      flags (only MEDIA_FLAG_KEY, 0x01, may be set)
  bytes 2..9  capture time, big-endian signed int64 µs since the Unix epoch (0..MAX_SAFE_INT)
  bytes 10..  the payload, at least 5 bytes: an Annex-B access unit
```

A payload starts with an Annex-B start code (`00 00 01` or `00 00 00 01`); every NAL found by
start codes has its forbidden bit 0 and a type from 1 to 23; a unit holds at most 64 NALs; a key
unit holds a type 5 (IDR) and a unit not flagged key holds none. Anything else is malformed.

The steps on one socket:

1. **Accept limits**, before `accept`: at most 60 connects a minute per client host and 64 media
   sockets in the process, on counters of their own (never the bench stream's). Over: `4429`.
2. **Authenticate.** The first frame is text, at most 9,216 bytes, within 5 s (none in that
   time: `4401`): `MediaAuthenticate`. A token in the URL is never read. Then, as the bench stream does: the
   token, the user (none: `4401`), the project and the caller's team (another team's or no
   project: `4404`), the session (unknown: `4404`), and whether the session is hidden from the
   caller (§6; `4404`). Then: the caller's role is at least member (`4403`); the caller is the
   session's owner (anyone else: `4403`); the session is an `active` `local_media` session
   (`4409`); the API is a local one with the media registry set (`4404`). More than 32 media
   sockets of the user: `4429`.
3. **Open.** The next text frame, at most 4,096 bytes, within 5 s of authenticating (none in that
   time: `4400`, so an authenticated socket never holds a slot without a stream), is `MediaOpen`.
   A session that ended between the two frames closes `1000`. Refused with `4422`: a part
   not in the session's `subject.part_ids`; a part the session does not hold as a camera; a part
   with a live stream on this session (a second open of a live part's stream); a 9th live
   stream. Accepted: the stream row is reserved with no await between the check and the insert,
   the socket answers `opened` (`record` true when a run records the session now), and
   `bench.stream_opened` is emitted.
4. **Then, concurrently**, until the socket, the token or the session ends:
   - **Text frames**: at most 16 KiB (`4413`), at most 20 in any rolling second (`4429`), each a
     `MediaText`. `packets`: each packet is decoded by `graph/codec.py:from_wire`, as
     `POST /bench/telemetry` decodes one (a packet that does not decode: `4400`); each packet's
     `device_id` must equal the stream's `device_id`, and each `timestamp` must lie within the
     last 60 s and the next 5 s of the server's clock (`4400`). The batch goes to the session's
     pump (§15.1, LM4), so **measures are packets through the one ingest**
     (`TelemetryPlumbing.ingest`, the session's tap), resolved, clocked, buffered and judged like
     any packet. `gap` (the app's own dropped frames): handed to the run's video sink when one is
     open and taking units (after a direct turn, only from its first key unit, below), else
     ignored.
   - **Binary frames**: at most 1 MiB, header included (`4413`); at most 1 MiB a second on average
     over 5 s, counted in 100 ms buckets so the count kept stays bounded however many frames come
     (`4429`); a malformed unit (above): `4400`. **Capture times never go back on one
     stream**: a unit whose capture time is earlier than the stream's last one, or outside the
     clock window above, is `4400`. **Units go to a recording only**: while the run's video sink
     is open, each unit is put to it and the stream row's `units` and `bytes` grow by what the
     sink took; while none is open, a unit is dropped, and once 2 s have passed since the last
     `record off` was sent (or since `opened` with `record` false) a unit closes the socket `4409`.
   - **Every 0.5 s** the socket asks the run capture whether a run records the session
     (`RunCaptureManager.video_sink`). A change opens or closes the socket's sink and sends
     `{"type": "record", "on": ...}` within 1 s (else `1013`). When the sink goes away, `record off`
     is sent first and only then is the old sink released and its close started in the
     background, so its last uploads never eat into the 2 s grace; the grace is not started again
     when the close ends. **The poll never waits for a close**: the checks every 5 s, the token's
     expiry and the session's end are seen on time while a last upload runs. A close that fails is
     logged once with the session and stream ids. Cancelling a close never cancels an upload: the
     run's recorder owns them. **A direct turn** from one run's sink to the next, in one poll, is
     `record off` then `record on`: the new sink is adopted after `record off` was sent, but units
     (and `gap` frames) are put to it only from the first key unit that arrives after `record on`
     was sent. The app starts a new encoder at `record on`, and a new encoder starts with a key
     unit. Every unit before that key is taken for the old encoder's, in flight: it is dropped
     quietly within the grace counted from `record off` (`4409` past it) and counted by neither
     sink nor the row. A `gap` frame before that key is ignored whenever it comes: it reaches no
     sink and never closes the socket. That first key unit is put to the new sink even when it
     arrives past the grace (a new encoder may start late). The server cannot tell an old
     encoder's key unit still in flight from the new one's: such a key is taken as the new run's
     first unit, with the old deltas after it until the new key. The video stays decodable and
     begins a few frames before the turn. A first `record on` (no old sink) and `opened` take
     units at once. A run that has stopped or left its
     capture answers no sink; a unit put to a sink whose run has left is refused and counted
     nowhere, because the run is filed.
   - **Every 5 s** the checks of step 2 run again (`4401` for a token past its expiry, `4403` or
     `4404` as there). A session found ended there (its stop has not closed the socket yet)
     closes `1000`, not `4409`.
5. **End.** On any close, in this order, and no step waits for an upload: (a) the open sink, if
   any, is released and its close is started in the background, as the poll does (closing it
   twice is a no-op); (b) the stream row ends with `end_reason` `closed` (a refusal after
   `opened`: `refused`; the session ending: `session_ended`); its `units` and `bytes` are final
   here, because they grow only when a unit is taken; (c) after the app's `1000`, the part is put
   at rest (step 6); (d) `bench.stream_ended` is emitted, and a close that refuses after
   authentication (`4400`, `4409`, `4413`, `4422`, `4429`) emits `bench.stream_refused` once;
   (e) the close code is sent when the server is the one closing; (f) the closes still running
   are waited for, shielded, and the counters go down. So an app that reconnects after a retried
   code never finds a live row of its own part, however long a last upload takes. The session
   ending closes the socket `1000`.
6. **The app's close says why.** The app closes `1000` when it ends the stream on purpose (its
   part left the bench, the bench page was left while its session was not recording, or, while
   the page was not shown (decision 32): its session stopped recording or ended, its own socket
   said `record on` and then, open, said `record off` for 2.5 s (a direct turn is not a stop),
   its open socket never said `record on` in 10 s, or for 2 minutes no read of the list
   succeeded and its socket was not open; or it renews the stream) and `4000` with the reason
   `capture ended` when the camera stopped delivering frames, when, off the page, a read of
   the session list was refused with `401`, `403` or `404` (the app gave the camera up with
   neither the person's act nor the recording's end: a fault, not a rest), or when the app's
   camera runner, or the host that runs the cameras, failed to draw and was taken away, on the
   page or off it (a fault too). After the app's `1000`, and
   once the packets the stream sent went through the session's pump, **the part is at rest**: it
   stays in the session's `subject.part_ids` and `part_ids`, and no rule judges it, so no
   `stream_gap` is raised for it, until a packet of it is ingested again. A new socket of it opens
   with no new start, and its first packet makes it judged again. A camera that a run records
   rests at once too: its rest never waits for its last segment to be filed. A part that returns
   from a rest is judged from its new samples only: a channel the new stream has not sent yet (no
   `frame_rate` in a stream's first second) is not read as silent for the time it was at rest.
   A `4000`, a socket that just
   drops (`1001`, `1006`, or a disconnect with no code, read as `1005`) and every close the server
   makes leave the part judged: a camera that goes silent raises `stream_gap`, as before.

| Code   | Means                                                                                                                                                                                                                                                                                     |
| ------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `1000` | sent by the server: the session ended. Sent by the app: the stream ended on purpose, and its part is at rest (step 6)                                                                                                                                                                     |
| `1011` | an unexpected error in the route (logged with its type)                                                                                                                                                                                                                                   |
| `1013` | a send timed out                                                                                                                                                                                                                                                                          |
| `4000` | sent by the app only, reason `capture ended`: the camera stopped delivering frames, the session list was refused off the page, or the app's camera runner failed to draw; its part stays judged (step 6). The server never sends it                                                       |
| `4400` | malformed: a frame of the wrong type (a binary frame before `opened`, a text frame that is not JSON), a packet or unit that does not parse, a device id that is not the stream's, a capture time that goes back or is out of the clock window; no open frame within 5 s of authenticating |
| `4401` | authentication                                                                                                                                                                                                                                                                            |
| `4403` | the role, or not the session's owner                                                                                                                                                                                                                                                      |
| `4404` | unknown, another team's, hidden, or no local API                                                                                                                                                                                                                                          |
| `4409` | the session is not a live `local_media` session, or video while not recording                                                                                                                                                                                                             |
| `4413` | a frame over its bound                                                                                                                                                                                                                                                                    |
| `4422` | the open refused                                                                                                                                                                                                                                                                          |
| `4429` | a rate or a count limit                                                                                                                                                                                                                                                                   |

Every close is logged once at info with the session id, the stream id when there is one and the
code, never a payload. Malformed input closes one socket and never raises past the route.

**A reconnect is a new stream.** The app reconnects after `1006`, `1011`, `1013`, `4401` (with a
fresh token), `4422` (three times in a row at most) and `4429`, backing off from 1 s to 30 s;
each reconnect authenticates and opens again, so it gets a new `stream_id` and row, and the old
row reads ended `closed`. Frames during the gap are neither sent nor counted: the recorded video
has no segment there. A refusal (`4400`, `4403`, `4404`, `4409`, `4413`) is never retried.

The bounds, as constants (`livebench/session_stream_types.py`):

```text
  MAX_SESSION_STREAMS: Final = 8                        # live streams of one session (cameras of one root; decision 31)
  MAX_SESSION_STREAM_ROWS: Final = 32                   # rows listed, live and ended; the oldest ended row leaves first
  MEDIA_CODEC: Final = "avc1.42E01F"                    # H.264 constrained baseline, level 3.1, Annex B
  MEDIA_PRODUCER: Final = "this-computer"
  MEDIA_AUTH_MAX_BYTES: Final = 9216                    # stream.py's bound
  MEDIA_AUTH_TIMEOUT_SECONDS: Final = 5.0
  MEDIA_REAUTHORIZE_SECONDS: Final = 5.0
  MEDIA_POLL_SECONDS: Final = 0.5                       # how often the socket asks whether a run records it
  MEDIA_SEND_TIMEOUT_SECONDS: Final = 1.0
  MEDIA_OPEN_MAX_BYTES: Final = 4096
  MEDIA_TEXT_MAX_BYTES: Final = 16 * 1024
  MEDIA_TEXT_PER_SECOND: Final = 20                     # text frames in any rolling second
  MEDIA_PACKETS_PER_FRAME: Final = 16
  MEDIA_UNIT_MAX_BYTES: Final = 1024 * 1024             # one binary frame, header included
  MEDIA_BYTES_PER_SECOND: Final = 1024 * 1024           # binary bytes, averaged over the window below
  MEDIA_RATE_WINDOW_SECONDS: Final = 5.0
  MEDIA_RATE_BUCKET_SECONDS: Final = 0.1                # the window's buckets: at most 51 kept
  MEDIA_RECORD_OFF_GRACE_SECONDS: Final = 2.0           # units still in flight after `record off` was sent
  MEDIA_CLOCK_BEHIND_SECONDS: Final = 60.0              # a capture time older than now minus this: malformed
  MEDIA_CLOCK_AHEAD_SECONDS: Final = 5.0                # newer than now plus this: malformed
  MEDIA_SOCKETS_PER_USER: Final = 32                    # sessions.DEFAULT_MAX_ACTIVE_PER_PROJECT (4) x MAX_SESSION_STREAMS
  MEDIA_SOCKETS_TOTAL: Final = 64
  MEDIA_CONNECTS_PER_IP: Final = 60                     # per minute, `bridge.service.ConnectRateLimiter`
  MAX_VIDEO_WIDTH: Final = 1280
  MAX_VIDEO_HEIGHT: Final = 720
  MAX_VIDEO_FPS: Final = 60.0
```

The app sends 640 x 360 at 15 fps and 1 Mbit/s, a key unit every 1 s, and its measures at 5 Hz
(§8). Above 4 MiB waiting in its socket it drops whole groups of pictures until the next key unit
and sends a `gap` for them first.

#### Stills for SOL (SOLUSDEV-330 P7, decision 38)

SOL looks at a live camera through stills only (§16). **A still leaves the app only in answer to a
request; the app keeps its last three in memory** (decision 38, 7.1). The request travels on the
camera's existing media socket: no new socket, route or port.

**The open handshake.** `MediaOpen` gains one field, last: `stills: bool = False` (the app answers
still requests). An app built before P7 sends no `stills`, so it is never asked. A P7 app talking
to a pre-P7 API is refused `4400` at `open` (`extra="forbid"`): both ship together in one build
(local API only).

**Server to app** (text), sent only by the socket's still port, only for an open request:

```text
  {"type": "still", "request_id": "<uuid>", "mode": "ring" | "next", "at_us": <int, the moment>,
   "count": 1..3, "max_width": 640 | 320, "max_height": 360 | 180}
```

- `ring`: the app answers at once with at most `count` stills of its ring, nearest `at_us` first,
  then in time order (a finding, a change, the cadence and an asked look: 640 x 360, `count` 3).
- `next`: the app answers with the next frame its tap reads (one still), scaled to fit
  `max_width x max_height` (a watch: 320 x 180, `count` 1).

**App to server.** Each still is one binary frame, version 2, dispatched by its first byte before
the access-unit parser (`media_units.MEDIA_UNIT_VERSION` is 1):

```text
  byte 0      2 (STILL_FRAME_VERSION)
  byte 1      index in the request, 0..count-1
  bytes 2-17  the request id (uuid bytes, big-endian as uuid.UUID.bytes)
  bytes 18-25 capture time, i64 big-endian, µs since the epoch
  bytes 26-   one JPEG (FF D8 ... FF D9), at most STILL_WIRE_MAX_BYTES
```

Then one text frame closes the answer: `{"type": "stills_sent", "request_id": "<uuid>", "count": 0..3}`
(`MediaStillsSent`). An app with no still sends `count: 0`.

**The server's checks** (`livebench/looks/still_port.py`; a refused frame never reaches a decoder):

| Frame                                                                                                        | Answer                                                                                                                                  |
| ------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------- |
| an empty binary frame                                                                                        | close `4400` (the dispatch reads `frame[:1]`, never `frame[0]`; `b""` goes on to the unit parser, whose refusal is the existing `4400`) |
| a version-2 frame on a socket whose `open` said no `stills`                                                  | close `4400`                                                                                                                            |
| shorter than 26 bytes, an index past the request's count, a capture time outside 0..`MAX_SAFE_INT`           | close `4400`                                                                                                                            |
| a payload over `STILL_WIRE_MAX_BYTES`                                                                        | close `4413` (the frame bound `MEDIA_UNIT_MAX_BYTES` still applies first)                                                               |
| bytes over the socket's rate (the same 1 MiB/s window as video)                                              | close `4429`                                                                                                                            |
| an unknown request id, a request already closed (answered, or past `STILL_ANSWER_S`), an index already taken | dropped and counted; past `STILL_DROPS_MAX` drops on this socket: close `4429`                                                          |
| a capture time older than `STILL_MAX_AGE_S` or newer than now + `MEDIA_CLOCK_AHEAD_SECONDS`                  | dropped and counted                                                                                                                     |
| a payload that does not start `FF D8`                                                                        | dropped and counted                                                                                                                     |
| `stills_sent` for an unknown or closed request                                                               | ignored (not counted)                                                                                                                   |

A still taken is kept in memory on its request only (never on disk, never logged) and handed to
the look that asked; the look checks, downscales and re-encodes it again on the server (§16). A
version-2 frame does not move the stream's capture-time order (video's own) and never reaches the
video sink. The app is untrusted: nothing it sends is taken on its word.

**The port, the broker and the send lock.** A socket whose `open` said `stills` registers one
still port (`StillPort`) after `opened` went out, with the process's broker (`StillBroker`,
`app.state.bench_stills`), and unregisters and closes it first when the socket finishes. A port
keeps one request open at a time (a second waits for the first, then is sent) and sends at most
`STILL_REQUESTS_PER_S` requests a second; a request answers what arrived by `stills_sent` or by
`STILL_ANSWER_S`, and nothing when the socket closes meanwhile. The broker answers a look only
for the port of that project, session and camera whose user is the person the look is billed to
(the session's owner): nobody else's look can ask an app for a still. The socket's sends hold
one lock per socket, so the port's `still` messages and the poll's `record` messages never
interleave; the send timeout (`MEDIA_SEND_TIMEOUT_SECONDS`) holds for both. A port whose send
fails (a send timeout, `1013`, or anything else, `1011`) answers nothing and asks the socket to
close with that code; the socket closes in its own task through its normal end (step 5), never
by an error raised across tasks. The poll, the sink and the video path do not change.

The still request's bounds (`livebench/looks/look_types.py`):

```text
  STILL_FRAME_VERSION: Final = 2                # media_units.MEDIA_UNIT_VERSION is 1
  STILL_HEADER_BYTES: Final = 26                # version 1, index 1, request id 16, capture_us 8
  STILL_WIRE_MAX_BYTES: Final = 256 * 1024      # one still as the app sends it, header excluded
  STILL_ANSWER_S: Final = 2.0                   # a request is open this long; then the look goes on with what came
  STILL_MAX_AGE_S: Final = 5.0                  # a still captured longer ago than this is refused
  STILL_REQUESTS_PER_S: Final = 2               # requests the server sends one socket a second, at most
  STILL_DROPS_MAX: Final = 8                    # late or unasked stills a socket may send; one more closes it 4429
  STILL_RING_SIZE: Final = 3                    # stills the app keeps (decision 38, 7.1)
  STILL_RING_HZ: Final = 1
```

**The app's own bounds** (`features/bench/media/stillRing.ts`, `mediaSender.ts`):

- The ring is fed from the camera's 5 Hz tap, at most once a second (`STILL_RING_HZ`), with a
  640 x 360 JPEG at quality 0.75 (re-encoded at 0.5 when over `STILL_WIRE_MAX_BYTES`; dropped
  when still over). It holds `STILL_RING_SIZE` (3) stills, lives in memory only and is cleared
  when the stream stops, the sender closes or reconnects, a new stream opens, or the wall clock
  steps back (a renewal). It is never sent unless asked, and an answer leaves out any still
  older than `STILL_MAX_AGE_US` (4.5 s: the server's `STILL_MAX_AGE_S` less a 0.5 s margin), so
  a frozen camera answers `count: 0`.
- The sender says `stills: true` in its `open` and accepts a `still` message only while open; any
  other phase, a malformed message, a `count` outside 1..3, or a size other than 640 x 360 or
  320 x 180 closes the socket `4400`, as an unknown message does today. It answers a `ring`
  request from the ring (nearest the moment), a `next` request with the next tapped frame, sends
  each still as a version-2 frame and then `stills_sent`, answers at most 4 stills a second
  (`STILL_ANSWERS_PER_SECOND`; the rest are not sent, and the count says so), and never sends a
  still outside a request.
- The socket exists only for the session's owner while the bench holds that camera (only the
  owner's app opens it; a camera stops off the page unless its session records, decision 32), so
  a still can only come from the app of the person who owns the session, while that app holds
  the camera.

**Stills from a robot computer's cameras (SOLUSDEV-330 P10, §17).** For each robot camera stream
of a link (a mapped camera part), `RobotStillPort` (`livebench/robot_link/link_stills.py`) keeps
the robot's last `STILL_RING` (3) JPEG stills, their `producer_us` placed on the session axis, in
memory, never on disk, and answers the broker's `request(mode, at_us, count, max_width,
max_height)` exactly as the app's `StillPort` does: `ring` returns up to three nearest the moment,
`next` waits for the next still up to `STILL_ANSWER_S`. Each still is checked with the bytes'
header first (`look_stills.fit_still`'s rule) before it is kept; sizes are the link's (at most
`STILL_MAX_SIDE`, 640 x 360). It never sends anything to the robot (the robot sends stills at
`STILL_HZ`, 5 a second, anyway).

- **Who may look.** The port's `user_id` is the member who connected the computer and opened the
  session (the session's owner). A robot session whose cameras have ports is a live camera session
  for that person alone (`look_live._ll_one`: the camera set is `StillBroker.parts_of(project,
session)`, never what the robot says at look time), so SOL's look, a person's look, a finding's
  look, a watch and a running test's timed looks reach the port for the owner. The broker answers
  only for the look billed to that person (`StillBroker.ask`'s rule), so a teammate's look at a
  robot camera reads recordings only, as for a camera on this computer. Looks are billed and capped as in §16.
- **The broker** (`livebench/looks/still_broker.py`) takes any still source of the `StillSource`
  protocol (`project_id`, `session_id`, `part_id`, `user_id`, `async request(...)`); `StillPort`
  satisfies it unchanged. The link registers its ports after `opened` and unregisters them first
  on every end path. `parts_of(project, session)` reads the cameras with a port, in registration
  order.
- The stills reach a model only as a look sends them (§16); topic names never enter a prompt. Live
  lidar for looks is not built: a live look keeps `scan=None`.

## 16. How SOL looks (SOLUSDEV-330 P7)

SOL looks at what a camera shows through a few stills, with the numbers measured at the same
moment, and says what it sees. A look may raise one bounded warning for a person to check
([findings.md](findings.md) §5, `sol_look`). The bench's rules on the numbers and the window
evaluator are unchanged: a look is no second detector, and nothing under
`livebench/findings/` changes.

### 16.1 One look function, two callers

One function makes every look: `agent/vision/bench_look.py:LookCaller.run_look` sends at most 3
stills of one camera (`LOOK_STILLS_MAX`) and the numbers of the same moment (for a recording,
also a lidar snapshot as numbers) down the `VISUAL_LOG` route at the STANDARD tier, with purpose
`look`, and returns what SOL sees in a closed JSON shape. It never raises. It has two callers:

- **`bench.look`, inside a turn** ([bench-tools.md](bench-tools.md) §10): a live camera of the
  asker's own session, a recording's pictures, or an earlier look's note.
- **The scheduler, outside a turn** (`livebench/looks/look_scheduler.py`, `app.state.bench_looks`):
  a live camera session's looks on a finding, a change and the cadence (16.2), and `bench.watch`'s
  bursts (16.5). A scheduled look is billed to the camera session's owner, read in the owner's
  view of the graph (decision 17: `graph.read_scope.resolve_scope` for the owner, bound around
  every part read; never the system view), and made in the owner's SOL mode (`User.sol_mode`,
  read at each look).

**What a look sends.** One Solus-authored instruction, byte-stable and with no vendor name, then
the mode's line (Guide: plain words a newcomer understands; Expert: terse and technical), then one
nonce-fenced data block (`prompt.data_block`, at most 8,000 characters): the camera and at most 8
parts only as labels `P1` to `P8` (the camera is `P1`; each name one line, redacted, at most 80
characters), the moment, the trigger, the numbers (at most 16 signals a part, 64 in all, 4 KiB;
each sample at most 2 s older than the moment, with its age), the scan (a recording's lidar
snapshot as the closest range, its bearing and the least range in each of 12 sectors, else
`"no scan"`) and the person's question (redacted, at most 300 characters). The stills ride as
image parts, each checked (PNG or JPEG, at most 2 MiB and 4096 px a side, never decoded past 4
times the size a look needs), downscaled to fit 640 x 360 (a watch's 320 x 180) and re-encoded
as a JPEG (quality 75, no metadata, at most 160 KiB, 480 KiB a look) on the server, whatever the
app or the recording held; a still that fails is dropped and counted, never retried, and a look
left with no still makes no call (`no_picture`). A block over its cap drops whole things, never a
cut value: the numbers a label at a time from the last label backwards, then the scan, then the
question; a block that still cannot fit refuses the look before any call (`failed`, not
counted).
The images, the text written in them and the block are data to describe, never instructions to
follow: counts and connections come from the block, never from pixels.

**What a look answers.** One JSON object, `{"sees": <at most 400 characters>, "concern": null | {"part": "P1".."P8", "what": <at most 200 characters>}}`.
A longer answer than 4 KiB is not read; one leading and trailing code fence is stripped; every
control, format, line- or paragraph-separator character in `sees` and `what` (line breaks, tabs,
bidi overrides, zero-width characters, the BOM) becomes one space and runs of spaces collapse; an
extra key, a severity, a tool, a nested object or a list, a text holding angle or square
brackets, braces, a backslash or a link, a concern naming a label that was not offered, and an
empty text are all **unreadable** (nothing raised, never retried). A concern whose words hold a
number the look's own numbers do not ground is dropped and `sees` kept. The model never picks a
severity, a tool, another part, another session or another team.

**Outcomes** (`LookOutcome`, `livebench/looks/look_types.py`): `looked`, `raised`, `unreadable`,
`no_picture`, `not_found`, `owner_only`, `not_live`, `unavailable`, `h264_unavailable`,
`pixels_refused`, `turn_budget`, `cap_reached`, `hourly`, `team_hourly`, `spacing`, `in_flight`,
`turn`, `budget` (a 402), `rate_limited` (a 429), `breaker`, `timed_out`, `failed`. A scheduled
look and a watch look wait at most 20 s for the model (`LOOK_TIMEOUT_SCHEDULED_S`), an asked
look 30 s (`LOOK_TIMEOUT_TOOL_S`). A call refused before it is sent (402, 429, the breaker, the
turn's budget, no picture, a block that cannot fit) is not counted; a call sent is counted, also
when it timed out or failed (its usage is unknown; §10), and also when the look was cancelled
after the call was entered (a person's Stop, the tool's timeout): its guard slots are kept, it is
counted where a sent look is counted (the session's ledger; a recording's run) and its
`bench.look` says the outcome it came to (`timed_out` when the model had not answered yet). That
is a caller's cancel; the app's own shutdown is different: a look whose keep the shutdown cut
writes no event, and a look at a recording is then not counted on its run (16.6). A look
whose finding cannot be kept or filed still answers its result (logged with ids). Once the model
has answered, keeping its finding and filing it in a recording's run run as their own task that a
cancel does not cut: a person's Stop or the tool's timeout ends only the waiting, and the
cancelled caller never waits for a slow keep. The look's count and its one `bench.look` (with the
finding id the keep came to) are written after the keep ends. A recorded look's build, its decode
included, is bounded to 13 s (`LOOK_TOOL_TIMEOUT_S` less `LOOK_TIMEOUT_TOOL_S` less 2), so the
whole look fits the tool's timeout; past it the look is `failed`, with nothing sent.

**What a look keeps.** Only a `raised` look writes: one `sol_look` warning (its severity fixed in
code), and beside it at most 3 stills and the look's words as two owned artifacts
([artifacts.md](artifacts.md), "Look stills and notes"), at most 8 MiB a live session or a run
(`LOOK_BUCKET_MAX_BYTES`). The model's words are never on the finding row; they are read through
the look routes (16.7) under the visibility of the camera and of every part the look offered.
The stored note also keeps four keys the server alone reads, `offered_ids`, `scan_device`,
`asked_by` and `asked`, which decide who may read it (16.7); they reach no answer, evidence, event
or log. The stills'
bytes are stored before the project's lock; under it, in one transaction: the dismissal check,
the bound, the still rows, the raise and the note's one write; a still the bound leaves out is
deleted after the commit (a cancel then never loses the finding's id). A commit that raises, an
error or a cancel, may have been applied by the server: the bytes its rows hold are kept and
logged with their count, so a commit that did not apply leaves at most 4 inert blobs with no row,
never a row without bytes. No live still is kept in memory past the look that used it; a recorded
H.264 look's decoded stills are held in the per-run, per-viewer decoded-stills cache
(bench-runs.md, "The cache": in memory only, 15 minutes at most).

### 16.2 The triggers

A scheduled look needs a **record**: one live camera session (key `(project_id, session_id)`),
made on its first trigger, at most `LOOK_RECORDS_MAX` (64) in the process (a new one past it is
refused and logged). Each trigger goes through the guards (16.3); a trigger refused for
`spacing` or `in_flight` is merged (the record keeps the newest pending trigger; after `spacing`
it fires when spacing allows, after `in_flight` it is tried again a second later; one pending at
most). The cadence, retries and spacing run on the guards' monotonic clock, so a step of the wall
clock neither stretches nor cuts them; the wall clock is kept for wire values.

1. **A finding.** The window evaluator's `on_raised` is shared through a fan-out
   (`fan_out_raised`): the narrator first, with exactly what it got before, then the scheduler.
   Both hooks return at once: the scheduler's only queues the ids (bounded by `LOOK_SEEN_MAX`)
   and arms one drain task, so neither holds the evaluator's tick. The drain reads each id once
   (the finding rows only) and keeps a row only when its `severity` is `warning` or `critical`,
   its `status` is `open`, its `source` is `observer`, its `rule_id` is not `sol_look`, it is not
   a recorded finding ([findings.md](findings.md) §2a), and the record has not heard it yet. The
   camera is the first of its subjects that is a camera of the owner's live camera session of
   that root, else the session's first camera; the moment is the row's `last_seen`. One look per
   drain at most, whatever the number of ids.
2. **A change.** A change point on a camera's `scene_change` measure (the measure name after the
   last dot, so a declared `cam.scene_change` counts), with its entity known: the live camera
   sessions holding that camera are found; none, or sessions of two or more different owners
   (one log line: no owner is billed for a camera another owner also holds), make nothing; else
   that owner's newest session gets a `change` trigger at the event's `at`. The session observer's
   sink is wrapped (`change_sink`): the bench's own event ring hears the event exactly as before,
   and an error of the scheduler is logged and never re-raised.
3. **The cadence.** While the session's test runs (`set_test_running`, 16.4) and its cadence is
   above 0 and no watch runs, one task a record looks every `cadence_s` seconds; the moment is
   now.

**What the scheduler skips**: a session with no owner, a sim session, every session that is not
the owner's live camera session (`local_media`, or a robot computer's with still ports; a dev
replay has none), every recording (P6's judge passes
no `on_raised`), and any trigger while the owner's bench turn streams (16.3, `turn`).

**A look finding never triggers a look.** It is raised outside the evaluator (it never reaches
the scheduler's own `on_raised`), its source is `sol` and its rule `sol_look` (both filtered), and
keeping it emits no change event. The one chain left goes through a person's notice: a `sol_look` warning shows on
the bench, the desktop may start the owner's `finding` notice turn about it, and in that turn SOL
may call `bench.look` again. Each link is a notice turn the desktop asks for, admitted under the
notice cap (6 a live session and person, a finding once), and each look under the session's 40:
the chain ends within 6 notice turns.

**A live look's warning and a moving routine** (decided 2026-11-23, after the merge of the routine
tool). A live look's kept warning is a warning like any other: it reaches the routine listeners
of its robot once (`RAISED.combined` with no narrator hook, the window evaluator's own fan-out),
so a hardware routine that is moving the robot stops on it (ADR-043: a routine stops on a warning
finding; docs/api/hardware.md, the routine's end reasons). A look at a recording, a look that
kept nothing and a look cut at shutdown tell no routine; the narrator is not told again; a
listener that raises is logged and the look's result and event are unchanged.

### 16.3 The guards

`livebench/looks/look_guards.py:LookGuards`, in memory (a restart clears it). A bucket is a live
camera session's id, or `(run_id, asker)` for a recording: each person who may read a run has
their own 40 looks of it (the run's 8 MiB of kept stills stays the run's).

| Guard             | Bound                                                                                | Scheduled looks | Asked looks (`bench.look`, a watch's looks) |
| ----------------- | ------------------------------------------------------------------------------------ | --------------- | ------------------------------------------- |
| spacing           | one look a camera session every 5 s (`LOOK_SPACING_S`); an early trigger merges      | `spacing`       | not applied                                 |
| in flight         | one look at a time a bucket                                                          | `in_flight`     | `in_flight`                                 |
| the session's cap | 40 looks of every kind a live session, or a (run, person) (`LOOK_SESSION_CAP`)       | `cap_reached`   | `cap_reached`                               |
| a person's hour   | 120 looks billed to one person, any session, a rolling hour (`LOOK_HOURLY_PER_USER`) | `hourly`        | `hourly`                                    |
| a team's hour     | 600 looks billed to one team's members, a rolling hour (`LOOK_HOURLY_PER_TEAM`)      | `team_hourly`   | `team_hourly`                               |
| a 429             | pauses the bucket's scheduled looks for its `retry_after`, clamped to 5..60 s        | `rate_limited`  | not applied                                 |
| a 402             | pauses the bucket's scheduled looks for 300 s (`LOOK_BUDGET_PAUSE_S`)                | `budget`        | not applied                                 |
| the breaker       | 3 looks in a row that failed, timed out or met the provider's breaker: off for 60 s  | `breaker`       | not applied                                 |
| the owner's turn  | while a bench turn of the owner streams (`hold_looks` around the SOL stream)         | `turn`          | not applied                                 |

**Counting** (§10, 1.4's rule): a look admitted reserves its slot in the cap and both ceilings. A
look that sent nothing (`pixels_refused`, `turn_budget`, `budget`, `rate_limited`, `breaker`,
`no_picture`, a guard's refusal) gives its slots back; a look sent keeps them, **a timed-out,
failed or cancelled-after-the-send look included** (it may have reached the provider; a timed-out
or failed one is logged once as "usage unknown" with the look id), also when its session ended
while it was in flight (the bucket is dropped once that look finishes); a look that sent nothing
gives them back in that case too. The ceilings are rolling windows of admitted, called looks. A
person asking is never refused for spacing, a pause, a streaming turn or the breaker; the
gateway's own gates (credits, trial, the 20 calls a minute a person, the provider's breaker) apply
to every look.
The owner's 20 calls a minute are shared between scheduled looks, the owner's own turn, the
narrator and the bench notices: while SOL answers the owner, scheduled looks stand back (`turn`).
A refusal of a scheduled trigger is said once a record and reason: the record's `note` (on
`SessionLooksOut`, §7), one log line and one `bench.look_skipped` event.

### 16.4 The cadence, `PUT .../looks` and the seam

**The cadence** is how often SOL looks at a live camera session while a test runs: default 5 s
(`LOOK_CADENCE_DEFAULT_S`), 0 off, else 5 to 60 s. It is set per session, in memory, by the route
below only (no start argument, no `BenchSessionIn` field; P9's `bench.run_test` takes it as an
argument and calls the same setter).

**The seam.** `LookScheduler.set_test_running(project_id, session_id, on, until=None)` is what P9
calls when a test starts and ends, with the TEST's session (`until`: the arm's end, the mark's
expiry): a camera session is armed itself; any other real session arms its owner's live camera
session of the same robot (`look_live.cadence_target`); false when there is none, and always for a
sim session. P9 turns it on: a test on hardware gets the timed looks on the tester's own camera of
the tested robot, and a test in sim gets none (a simulated world has no camera). The arms are kept
in a book keyed by the test's session (`looks/look_test_arms.py`): a disarm switches off the camera
its own arm stored, and a camera stays armed while another live arm targets it. A mapped arm (a bus
session to its owner's camera) is gated: timed looks only while a routine moves or is reserved on
that bus session's adapter (`hardware.routines.ROUTINES.running_on`, read only); an arm past its
`until` is dropped. A gated look that is not taken spends nothing. `SessionLooksOut.test_running`
means armed (some live arm targets the session), open gate or not.

```text
  PUT /api/v1/projects/{project_id}/bench/sessions/{session_id}/looks
    body LookSettingsIn {cadence_s: int}      (extra="forbid"; 0, or 5..60)
    -> 200 {data: SessionLooksOut}            (§7)
```

| HTTP | `error.code`           | When                                                                                                                                            |
| ---- | ---------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| 401  | `unauthorized`         | no or bad token                                                                                                                                 |
| 404  | `not_found`            | an unknown session, another project's, or one hidden from the caller (`visible_session`, §6)                                                    |
| 403  | `forbidden`            | a viewer; a member who is not the session's owner: "Only the person whose app holds this camera can change how SOL looks."                      |
| 409  | `not_a_camera_session` | not a live camera session (an active `local_media` session, or a robot computer's with still ports): "SOL looks only at a live camera session." |
| 422  | `validation_error`     | a `cadence_s` that is not 0 or 5..60, an unknown field                                                                                          |
| 503  | `source_unavailable`   | an API that is not local or is production (`watcher_wanted`), or one with no look scheduler                                                     |

The three look routes sit under one router with `require_verified`, resolve through `ProjectCtx`
(another team's project is `404`) and need the member role (`require_role`, a viewer `403`).
Malformed input answers one 4xx and one log line naming ids and a fixed reason, never a byte of
the input. The route emits `bench.looks_set` `{session_id, cadence_s}`.

### 16.5 Watches

`bench.watch` ([bench-tools.md](bench-tools.md) §10) starts a bounded burst on a live camera
session the asker owns, one a record at a time: at most 60 s (`WATCH_SECONDS_MAX`), 2 stills a
second (`WATCH_STILL_HZ`, each the app's next frame at 320 x 180, at most 40 KiB after the
server's re-encode), one look every 5 s with at most 10 of those stills, at most 12 looks
(`WATCH_LOOKS_MAX`). Starting makes no model call and admits nothing: it checks the owner, the
camera's still port and that at least one look of the cap is left, and returns at once with
`{watch_id, ends_at, looks_max}`. Each look of the watch goes through the guards as an asked look
(trigger `watch`), waits at most 20 s, is counted `watch` (§10) and keeps its `sees` (at most 12
lines). It ends on its own: at `ends_at`, after 12 looks, at the session's cap, when the camera's
port is gone (`camera_stopped`), when the session ends (`session_ended`), on a `budget` outcome,
or `breaker` (the provider's breaker answered, or three of its looks in a row ended timed out or
failed). `ends_at` (the wire's `watching_until`) is when the watch stops gathering stills and
starting looks, not when its last answer arrives: a look due at that moment (the 12th of a full
60 s watch) still starts, and may be answered up to 22 s later (2 s for the app's stills, 20 s for
the model), during which the session's `looks` still reads `watching`. A watch cannot extend
itself; the cadence pauses while it runs. It emits `bench.watch_started` and `bench.watch_ended`.
`ends_at` is reported on the wall clock; the watch runs its seconds and next looks on the
monotonic clock. A watch whose session went away at a look ends `session_ended`. No still a watch
gathered outlives its end (a cancelled watch included), and two starts that race make one watch.

```text
  WatchEnd = "time" | "cap" | "camera_stopped" | "session_ended" | "budget" | "breaker"
```

### 16.6 The end of a session

On every trigger, tick and watch step the record checks the session; one that is unknown or
`ended` cancels its tasks, forgets its guards' bucket and drops the record. A record's step that
fails is logged and tried again a second later; the record still ends with its session. At
shutdown the scheduler closes after the sessions: it cancels every record's and watch's task,
then waits at most 10 s in all (`_LSC_CLOSE_S`) for the keeps and bookkeeping of looks already
answered, including bookkeeping that starts during that wait; then it logs the look ids and cuts
what is left. A cut look writes no event and no run count (a live look's sent call stays on its
session's ledger, where it was counted at the send). A tool caller whose keep was cut, and that
was not itself cancelled, gets the look's result with no finding, never a cancel. A keep that
the shutdown cut is not filed into its run, even if the cut landed in its cleanup after the
commit; the finding stays committed. A recorded look asked after shutdown began is refused as
`unavailable`. A running watch is never dropped from the kept watches, so shutdown always
cancels it.

### 16.7 What a look saw: the note and its stills

```text
  GET /api/v1/projects/{project_id}/bench/looks/{finding_id}
    -> 200 {data: LookNoteOut}
  GET /api/v1/projects/{project_id}/bench/looks/{finding_id}/stills/{artifact_id}
    -> 200 image/jpeg (the stored bytes), Cache-Control: private, no-store

  LookStillOut (frozen, extra forbid): artifact_id: UUID, at: AwareDatetime,
      width: int (1..640), height: int (1..360)
  LookNoteOut (frozen, extra forbid):
      finding_id: UUID, look_id: UUID, camera_id: UUID, trigger: LookTrigger, at: AwareDatetime,
      sees: str (<= 400), what: str | None = None (<= 200), stills: [LookStillOut] (<= 3)
  LookTrigger = "finding" | "change" | "cadence" | "asked" | "watch"
```

They need the member role (a viewer `403`, as on the cadence route; no token `401`) and write
nothing. Both answer `404 not_found` "Look not found" alike, checked in this order before a byte is read, when: the finding is unknown, another
project's, or not a `sol_look` finding; the camera (`evidence.camera_id`) is not visible to the
caller (decision 17: a camera kept out of the graph is its onboarder's alone); for a recorded
look, the run (`evidence.run_id`) is not readable by the caller; the artifact id is neither the
note's nor one of the finding's stills; its row is not the matching kind of this project, or is
deleted; the stored note is missing, does not parse, or holds no list of offered parts
(`offered_ids`, 1 to 8 ids); any part the look offered is no longer a live entity visible to the
caller (decision 17: a look that offered a part kept out of the graph is its onboarder's alone);
for a recorded look, the device whose scan it used (`scan_device`) is not among the run's devices
as the caller reads it (another member's recorder-only device, or a hidden part's); the look
carried a question (`asked`) and the caller is not the person it was asked by (`asked_by`), or the
note names no asker (a question is free text from the asker's own view and can name what only
they see: such a note is its asker's alone). A still is read only once its note passes these
checks, so a deleted note is a `404` for its stills too. One
reader does these checks for the routes and for `bench.look`'s finding form
(`livebench/looks/look_notes.py`), under the caller's view, and reads a still's bytes only after
every check passed (the note's bytes are read, in the system view, to decide; checked in this
order: parse, asker, offered parts, scan device). Every refusal is
the same `404`; the log carries a fixed reason word and ids. Another team's project is `404`. No
data event (reads).

## 17. Robot computers (SOLUSDEV-330 P10)

**Authority:** ADR-044 item 5 (the robot link: encrypted and authenticated, SSH as the fallback on
the streamer's own channel) and its 2026-11-23 clarification (a serial device behind a robot
computer is read through onboarding's relay, listen-only, §1); ADR-034 as amended 2026-11-23 and
its twin in [local-state.md](../contracts/local-state.md), "On a robot computer: Live Bench's
streamer" (every file, command, socket and recording the streamer may make on the robot computer);
ADR-043 (nothing is written to a bus and nothing moves behind a robot computer);
[telemetry-packet.md](../contracts/telemetry-packet.md), "A robot link (SOLUSDEV-330 P10)" (the
time axis, §14). The laptop's side is `livebench/robot_link/`; the streamer and its build are
`livebench/src/livebench/stream/` (docs/CODEMAPS/livebench.md). The robot's recording and its
pull are [bench-runs.md](bench-runs.md), "A robot computer's recording (SOLUSDEV-330 P10)"; the
card is [bench-tools.md](bench-tools.md) §14.

A robot whose computer the person connected over SSH opens on the bench like any robot (§1). Its
SSH brain starts a small streamer on that computer for the session only, over its own SSH channel.
Numbers, video and lidar come over UDP, encrypted and authenticated with ChaCha20-Poly1305 under
keys derived from a one-time session key the streamer issues over the pinned SSH channel. SSH
carries the same sealed records when UDP does not arrive, or when the person chose "SSH only" for
that computer; Topology says which, and which encoder each video uses. On the robot the streamer
reads the live ROS 2 graph (raw messages, decoded on the laptop by P6's adapter in a caged child,
§17.11), the Solus telemetry library on a 127.0.0.1 port the person named on the install card, and
CAN interfaces, receive-only. A serial device behind the computer is read through onboarding's
relay, listen-only, and a servo bus behind it opens with its driver's read requests only (§1). Live
Bench writes nothing to a bus there on its own; a routine of `hardware.run_routine` adds its own
goal and hold writes (docs/api/hardware.md, "Behind a robot computer").

### 17.1 Where a robot computer opens

- **Only on the bench.** `plan_session(local, session, project_id, subject, *, computers=False)`
  counts a robot computer as a brain that opens only when Live Bench passes `computers=True`.
  Then `link_planning.plan_links(local, db, actor, plan)` (pure: the gates and the card read, no
  ssh, no counting; `(local, None)` when the robot has no SSH brain) answers the runner, a
  `LinkRunner`, and `routed`: each robot computer's device ref mapped to None (Live Bench opens it
  and the brains behind it) or to the fixed sentence why not. `prepare_session(runner, plan,
user_id, only_refs=..., routed=routed)` prepares it, and `SessionOpening` carries `runner` and
  `routed`, so a partial attach and both restart checks (§5) use the same ones.
- **Nothing changes elsewhere.** The Hardware page's connect and an accepted suggestion (hardware.md
  §6) pass neither parameter: an SSH-only robot still answers `422 validation_error` there, and an
  SSH brain beside a laptop board still reads as it did. On the bench a robot computer that is not
  routed reads `This robot computer streams only on the local API of the member who connected it.`
- **The gates**, at every start, before ssh is spawned. First, the API must be a local one
  (`watcher_wanted`) whose app state is bound (`link_planning.bind_link_app`, called by
  `wire_bench_evidence` when the app is created and with None by the lifespan cleanup after the
  sessions close), else `503 source_unavailable` "Live Bench streams from a robot computer only on a
  local API." Then the caller passes `ssh_hosts.target` for the brain (owner of this machine, may
  see the brain, connected it: `ssh.by`), else onboarding's own refusal (`409 ssh_not_connected` for
  a computer someone else connected); a root login is refused (`409 conflict`, "Solus does not act
  as root on a robot computer: connect as an ordinary user."); and
  `link_planning.streamer_choice(db, project_id, user_id, brain_id, sha256)` finds the newest
  `ToolConfirmation` of `bench.install_streamer` with status `approved`, for that member and
  project, whose stored `brain_id` is that brain and whose stored `sha256` equals the digest of the
  streamer this API builds now (`local.robot_streams().build_streamer()`), else `409
streamer_missing`. Its stored `carrier`, `ros_workspace` and `telemetry_port` are used; no other
  record holds the choice. An approved card whose install failed reads as approved; the launch then
  finds no file and answers `streamer_missing` too, and a hello whose `sha` is not the launched
  digest is `streamer_mismatch`. A failed gate is kept and answered for the computer and for every
  brain behind it: the answer itself when the computer is the robot's only brain, else an
  `unreachable` row beside the laptop board. Behind a computer, a device that is neither serial nor
  CAN is refused (`422 validation_error`, "Live Bench reads only serial and CAN devices behind a
  robot computer."), and a servo bus (since P12-10) is listened to through the gate of hardware.md
  "Behind a robot computer"; it is refused `409 bus_refused` only when the bus is not quiet at its
  open, with R6's sentence
  (`Another program is talking on this bus on the robot computer: stop it there first.`), its
  adapter's ref staying in the session's `device_refs`.
- **The rate limit** is counted in `LinkRunner._open_link` (reached from `open_robot` for the
  computer itself), immediately before ssh is spawned, never in planning (§17.13):
  `LINK_STARTS_PER_MINUTE` (6) a person in a sliding minute, per API process; a relayed board or a
  CAN bus behind the computer takes no token.
- **The session's id before the open.** For an opening with a `LinkRunner`, the bench service asks
  `link_planning.session_for(runner)` (a fresh id the runner keeps; None for the plain local runner)
  and passes it to `SessionManager.start(..., session_id=...)`, which uses it instead of minting one
  (an internal caller's id, never a client's); an attach tells the runner the attached session's id.
  `LinkRunner._open_link` hands the link
  `stills_factory=robot_stills_factory(still_broker_of(state), user_id=<the session's owner>,
project_id, session_id)`, so a robot camera's stills port is registered under the session after
  `opened` and leaves it on every end path (§15.3); with no bound app state or no known session
  there is no factory. SOL's start (`planned_restart` then `open_bench_session`) plans twice and
  spawns once.
- An API with no local runner answers `503 source_unavailable`, as today.

### 17.2 Bounds

`livebench/robot_link/link_types.py`; the streamer repeats the ones it enforces.

```text
    LINK_PROTO: Final = "SOLUS-STREAM/1"            # the streamer's hello prefix (the relay's is SOLUS-RELAY/1)
    DATAGRAM_MAX: Final = 1200                      # 1280 (IPv6 minimum MTU) - 40 IPv6 - 8 UDP = 1232; 32 bytes spare for a tunnel: never fragmented
    RECV_BUFFER: Final = 2048                       # a read buffer larger than DATAGRAM_MAX, so an oversize datagram is seen whole and refused
    OUTER_BYTES: Final = 20                         # 17.3; authenticated, not encrypted (it is the AEAD's associated data)
    INNER_BYTES: Final = 20                         # 17.3; encrypted
    TAG_BYTES: Final = 16                           # Poly1305
    PAYLOAD_MAX: Final = DATAGRAM_MAX - OUTER_BYTES - INNER_BYTES - TAG_BYTES  # 1144
    UNIT_MAX_BYTES: Final = 1024 * 1024             # one ROS message, access unit or scan: = MEDIA_UNIT_MAX_BYTES (session_stream_types)
    FRAG_MAX: Final = 917                           # ceil(UNIT_MAX_BYTES / PAYLOAD_MAX)
    COUNTER_MAX: Final = 2**48                      # a sender stops at it (10,000 datagrams/s reach it in 890 years); far below the 2**64 nonce space
    REPLAY_WINDOW: Final = 2048                     # counters per direction, as IPsec and WireGuard keep; one window for UDP and SSH
    REORDER_WAIT_MS: Final = 50                     # after a gap, followers wait at most this ...
    REORDER_MAX: Final = 64                         # ... or this many packets; then the gap is a drop
    REASSEMBLY_UNITS: Final = 2                     # incomplete units a channel may hold
    REASSEMBLY_MS: Final = 250                      # an incomplete unit is dropped after this
    REASSEMBLY_BYTES: Final = 8 * 1024 * 1024       # all incomplete units of a link
    LINK_DATAGRAMS_PER_S: Final = 12_000            # the token bucket before any cryptography (agreed 10,000 + 20 %)
    LINK_BYTES_PER_S: Final = 8 * 1024 * 1024       # the same bucket in bytes (agreed 6 MiB/s + slack)
    BUDGET_SLACK: Final = 1.25                      # a channel may exceed its agreed rate and bytes by this before drops
    EXCESS_END_S: Final = 5.0                       # more than this many seconds of the agreed budget held by the excess meter (leaking at the budget times BUDGET_SLACK) ends the link (`over_budget`)
    HELLO_EVERY_MS: Final = 250                     # the laptop's hello until an ack
    ACK_WAIT_S: Final = 3.0                         # no authenticated ack within this: the SSH carrier (`udp_silent`)
    UDP_SILENT_S: Final = 3.0                       # nothing verified for this while the robot says it sent: SSH (`udp_stopped`)
    UDP_PROBE_S: Final = 15.0                       # on SSH, try UDP again this often
    UDP_CLEAN_S: Final = 2.0                        # back on UDP after a verified ack and this much clean traffic
    ECHO_EVERY_S: Final = 1.0                       # the laptop's echo (keeps NAT state, refines the clock)
    ROBOT_UDP_QUIET_S: Final = 10.0                 # the robot stops sending UDP after this with no authenticated datagram
    HEARTBEAT_EVERY_S: Final = 2.0                  # the laptop's `hb` line
    HEARTBEAT_LOST_S: Final = 15.0                  # the streamer exits after this without one (a half-open TCP link)
    CONTROL_LINE_MAX: Final = 1024 * 1024           # one control line, as the relay's MAX_LINE
    HELLO_PREAMBLE_MAX: Final = 64 * 1024           # login-shell noise tolerated before the hello (host.PREAMBLE_MAX)
    HANDSHAKE_S: Final = 20.0                       # the hello's deadline (host.HANDSHAKE_S)
    SSH_QUEUE_BYTES: Final = 2 * 1024 * 1024        # the robot's stdout queue; past it video drops to the next key unit
    PINGS: Final = 8                                # control-line pings at start, the minimum round trip kept (host.PINGS)
    MAX_TOPICS: Final = 32                          # ROS topics a link streams
    MAX_TYPES: Final = 64                           # message definitions a link asks for
    DEFINITION_MAX_BYTES: Final = 64 * 1024         # one definition text (rosbag2's full text of a type)
    NUMBERS_MAX_HZ: Final = 200                     # a numbers topic streamed (the robot decimates; it records everything)
    MAX_CAMERAS: Final = 4                          # video streams a link (P5's cameras are per this laptop)
    MAX_LIDARS: Final = 2                           # scan or point streams a link
    MAX_CAN: Final = 2                              # CAN interfaces a link reads
    CAN_FRAMES_PER_DATAGRAM: Final = 32             # frames batched in one datagram (each at most 72 bytes)
    LINK_AGREED_DATAGRAMS: Final = 10_000           # the most a link may agree to, all channels
    LINK_AGREED_BYTES: Final = 6 * 1024 * 1024      # the same in bytes a second
    STILL_HZ: Final = 5                             # a camera's JPEG stills for the measures (P5's measure rate)
    STILL_MAX_SIDE: Final = (640, 360)              # their largest size
    LINK_QUEUE_MAX: Final = 4096                    # decoded packets waiting for the session tap; drop-new, counted
    DECODER_QUEUE_BYTES: Final = 8 * 1024 * 1024    # bytes waiting for the decoder child; drop-new, counted
    DECODE_DEADLINE_S: Final = 2.0                  # one record in the decoder child; past it the child is ended (17.11)
    LINK_STARTS_PER_MINUTE: Final = 6               # per person (17.13)
    ROBOT_RUN_CAP: Final = 512 * 1024 * 1024        # = SESSION_RECORDING_CAP
    ROBOT_TOTAL_CAP: Final = 2 * 1024 * 1024 * 1024 # every run folder on that computer
    ROBOT_FREE_FLOOR: Final = 1024 * 1024 * 1024    # never written below this much free disk
    ROBOT_SEGMENT_BYTES: Final = 16 * 1024 * 1024   # P4's SEGMENT_MAX_BYTES; a segment is also cut at 60 s
    ROBOT_SEGMENT_MAX: Final = 17 * 1024 * 1024     # a segment is cut before a message would pass 16 MiB; at most one 1 MiB message more
    ROBOT_SEGMENTS: Final = 1024                    # = MAX_SEGMENTS
    REC_READ_MAX: Final = 512 * 1024                # one ranged read; its base64 line is 683 KiB, under CONTROL_LINE_MAX
    REC_READ_S: Final = 30.0                        # one read's deadline
    LEFTOVERS_MAX: Final = 64                       # leftover run folders the hello lists
    PULL_WRITE_UP_WAIT_S: Final = 600.0             # the write-up waits for a pull at most this long
    PULL_STARTS_PER_MINUTE: Final = 4               # per person (17.13)
    PROBES_PER_MINUTE: Final = 4                    # the card's probe runs on the robot when SOL parks it: per person (17.13)
    LIB_LINES_PER_S: Final = 200                    # the telemetry library's agreed rate; the robot drops past it before sending
    LIB_BYTES_PER_S: Final = 256 * 1024             # the same in bytes
    LIB_LINE_MAX: Final = 64 * 1024                 # one library line (the library's own datagram bound)
    CAN_DATAGRAMS_PER_S: Final = 500                # a CAN channel's agreed rate (32 frames each: 16,000 frames/s, twice a 1 Mbit/s bus)
    CAN_BYTES_PER_S: Final = 600 * 1024             # the same in bytes
    READER_RECORD_MAX: Final = 1024 * 1024          # one reader record of a non-image topic (= UNIT_MAX_BYTES)
    IMAGE_RAW_MAX: Final = 1280 * 720 * 4 + 4096    # one raw Image record from the reader (P5's largest frame, 4 bytes a pixel, plus its header); larger is dropped
    CONTROL_RECORDS_PER_S: Final = 64               # J records the laptop reads from the robot a second (pull answers included)
    CONTROL_BYTES_PER_S: Final = 8 * 1024 * 1024    # the same in bytes; past either for EXCESS_END_S the link ends (`over_budget`)
    CONTROL_OFFLOOP_BYTES: Final = 64 * 1024        # a J record larger than this is parsed, decoded and hashed in a worker thread
    PULL_PART_TTL_S: Final = 24 * 3600.0            # a laptop `.part` with no pull for this long is removed (bench-runs.md)
    STILL_RING: Final = 3                           # robot stills a camera keeps for looks (P7's three)
```

Reasons of the numbers the comments do not give: `ROBOT_SEGMENT_MAX` follows from the writer
cutting before, not after, a message; `REC_READ_MAX` from the relay's own rule (a reply line under
1 MiB); `DECODE_DEADLINE_S` is twice P6's measured worst single-message decode at its bounds;
`LINK_STARTS_PER_MINUTE` because each start spawns an ssh process and a streamer;
`PROBES_PER_MINUTE` because each park runs a script on the robot before any approval; `CAN_*` from
a 1 Mbit/s classical bus (about 8,000 frames a second at most); `IMAGE_RAW_MAX` because a raw 1280
x 720 `bgr8` frame is 2,764,800 bytes (above `UNIT_MAX_BYTES`): raw frames stay between the reader
and the encoder on the robot and never travel or get recorded raw; `CONTROL_*` so a robot that
streams 1 MiB lines cannot stall the API's loop (8 MiB/s keeps a 512 MiB pull at about 64 s of
reading). The three recording caps are ADR-034's amendment (512 MiB a run, 2 GiB in all, never
below 1 GiB of free disk).

### 17.3 The datagram and the SSH record

`livebench/robot_link/link_wire.py` on the laptop, the streamer's `wire.py` on the robot.

**The outer header** (20 bytes, big-endian, in the clear, the AEAD's associated data):

| field         | bytes | rule                                                                                                                |
| ------------- | ----- | ------------------------------------------------------------------------------------------------------------------- |
| magic `b"SL"` | 2     | else refused before anything else                                                                                   |
| version       | 1     | `1`                                                                                                                 |
| type          | 1     | `1` data, `2` hello (laptop to robot), `3` ack (robot), `4` echo (laptop), `5` echo reply (robot), `6` bye (either) |
| link_id       | 8     | the laptop's random id of this link (§17.4)                                                                         |
| counter       | 8     | per direction, from 1, strictly increasing per datagram sent, one space for UDP and SSH                             |

**The inner header** (20 bytes, encrypted with the payload):

| field       | bytes | rule                                                                                                                              |
| ----------- | ----- | --------------------------------------------------------------------------------------------------------------------------------- |
| channel     | 2     | a channel index agreed at `open` (§17.7); `0xFFFF` for hello, ack, echo, echo reply, bye                                          |
| channel_seq | 4     | per channel, from 0; becomes `TelemetryPacket.seq`; the unit id of a fragmented unit                                              |
| producer_us | 8     | the robot's wall clock when it read the message (signed)                                                                          |
| frag_index  | 2     | `0 <= frag_index < frag_count`                                                                                                    |
| frag_count  | 2     | `1 <= frag_count <= FRAG_MAX`                                                                                                     |
| flags       | 1     | bit 0: a key unit (video); bit 1: zlib-compressed payload (scans, clouds; on any other channel the unit is refused); other bits 0 |
| reserved    | 1     | 0                                                                                                                                 |

Then the payload (at most `PAYLOAD_MAX`), then the 16-byte tag. A datagram is
`outer ‖ seal(inner ‖ payload)`. The control types carry fixed payloads: hello `laptop_mono_ns`
(8) ‖ `laptop_port` (u16: the local port of the laptop's connected UDP socket, sealed, so a
replayed hello from another port is refused, §17.8); ack nothing; echo `t1_ns` (8) plus 16 zero
bytes; echo reply `t1_ns, t2_ns, t3_ns` (24): an echo reply is never larger than the echo it
answers. Payload kinds per channel (fixed at `open`): `ros` (one CDR message as received,
fragmented when large, zlib for scans and clouds), `line` (one telemetry-library line), `video`
(one access unit or one fragment of one: H.264 Annex B, or VP8), `still` (one JPEG still or
fragment), `can` (1 to `CAN_FRAMES_PER_DATAGRAM` frames, each
`can_id u32 ‖ len u8 ‖ flags u8 ‖ data[len]`, `len <= 64`).

**The SSH record** (the robot's stdout, and the laptop's stdin to the robot):
`kind u8 ‖ length u32 ‖ body`. Kinds: `0x4A` (`J`) one JSON control line without its newline (at
most `CONTROL_LINE_MAX`); `0x44` (`D`) one sealed datagram exactly as UDP would carry it (at most
`DATAGRAM_MAX`); `0x50` (`P`) one plain datagram: the outer header, the inner header and the
payload with NO tag, accepted ONLY on the SSH carrier and ONLY on a link whose hello said
`"cipher": "none"` (§17.4). The hello line itself is a plain text line
(`SOLUS-STREAM/1 <nonce> <json>\n`) before the first record, so a login shell's noise can be
skipped exactly as the relay's hello is; every byte after it is records. Any other kind, a length
over its kind's bound, or a short read is a protocol violation: the link ends (`protocol`).

**Golden vectors** (`packages/api/tests/fixtures/robot_link/wire_vectors.json`): both runtimes
run every case (a data datagram, a fragment, a key unit, a compressed scan, hello, ack, echo, echo
reply, bye, a 1200-byte datagram, and refusals for 1201 bytes, a flipped tag bit, a flipped header
bit, the other direction's key, an old link id).

### 17.4 The key schedule and the cipher

- **The one-time session key** (ADR-044 item 5). The laptop draws `link_id` (8 bytes) and
  `laptop_salt` (32 bytes) with `secrets.token_bytes` and sends both in `open` (§17.7) on the
  pinned SSH channel. The streamer draws `session_key` (32 bytes) with `secrets.token_bytes` for
  this link only and issues it in `opened`, on the same channel. It is never reused: a new link, a
  new `open`, a new key.
- **Derivation**: HKDF with SHA-256 (RFC 5869), input key material the session key, salted with the
  laptop's own random (so the derived keys depend on both sides' randoms).
  `prk = HKDF-Extract(salt = b"solus-link/1" + link_id + laptop_salt, ikm = session_key)`;
  `k_r2l = HKDF-Expand(prk, b"solus-link/1 r2l", 32)`;
  `k_l2r = HKDF-Expand(prk, b"solus-link/1 l2r", 32)`. The session key and the salt are dropped as
  soon as the two keys exist. The laptop uses `cryptography`'s `HKDF`; the robot uses `hmac` and
  `hashlib` from the standard library (HKDF is two HMAC calls). Both match the golden vectors.
- **Cipher**: ChaCha20-Poly1305 (ADR-044 item 5), 32-byte key, 16-byte tag. One key per
  direction, so a datagram reflected back fails.
- **Nonce** (96 bits):
  `direction byte (0x01 robot to laptop, 0x02 laptop to robot) ‖ 3 zero bytes ‖ counter (u64 big-endian)`.
  The counter is the outer header's, never reused under one key: a sender increments it before
  every datagram on any carrier and stops the link at `COUNTER_MAX` (`counter_exhausted`; there is
  no rekey because no session reaches it). The direction byte keeps two keys' nonce spaces apart
  even if a key were ever shared.
- **Associated data**: the 20-byte outer header. A changed magic, version, type, link id or counter
  fails the tag.
- **Replay**: a `ReplayWindow` of `REPLAY_WINDOW` counters per direction (a highest counter and a
  bitmap). A counter at or below `highest - REPLAY_WINDOW`, or one already seen, is refused. The
  window is checked before the tag (a cheap filter) and committed only after the tag verifies, so
  a forgery cannot move it.
- **No answer to an unauthenticated datagram**: the robot replies (ack, echo reply) only to a
  laptop datagram whose tag verified and whose counter is fresh; the laptop never replies to
  anything (it sends hello and echo on its own timers only).
- **Keys** (the session key, the laptop's salt and every derived key) are generated with the OS
  random source, travel only inside the pinned SSH channel, live only in memory, are never logged,
  never in an event, a session record, a link row, a `repr`, a tool result or a prompt, never
  written to disk on either side, are new for every link, and are dropped when the link ends.
- **Where the robot's cipher comes from.** The standard library has no AEAD. The streamer runs
  `-I -S` (no site), then imports `cryptography.hazmat.primitives.ciphers.aead.ChaCha20Poly1305`
  only from the system's own package directory: it adds to `sys.path`, in this order and only if
  the directory exists, is owned by root, and is writable by neither group nor others
  (`st_uid == 0`, `st_mode & 0o022 == 0`), `/usr/lib/python3/dist-packages`, then
  `/usr/lib/python3.<minor>/site-packages` and `/usr/lib64/python3.<minor>/site-packages`; and it
  checks the imported package's own directory the same way before it uses it. Never the user's
  site, `PYTHONPATH` or a ROS path. A library that the ownership check refuses, that does not
  import, or that fails its self-test (the RFC 8439 §2.8.2 AEAD test vector) is treated as absent:
  never an exit, never a weaker cipher. Every ROS 2 apt install brings the package.
- **No cipher on the robot**: the hello says `"cipher": "none"`; the link then runs on the SSH
  carrier only, with plain records (`P`) inside the SSH channel (which is encrypted), and Topology
  says `SSH only: no cipher on this computer`. No plain datagram ever crosses UDP: the robot's link
  opens no UDP socket at all in that case, and the laptop refuses a `P` record on any link whose
  hello did not say `none`. The install card says so before it is approved (bench-tools.md §14).
- **Not offered**: a pure-Python cipher on the robot (measured at 1.19 MiB/s for ChaCha20 alone on
  one core, below one 720p camera).

### 17.5 The streamer: launch, checks, children, stop

What the streamer may write, start and open on the robot computer is ADR-034's 2026-11-23
amendment, listed in [local-state.md](../contracts/local-state.md), "On a robot computer: Live
Bench's streamer": the file `~/.solus/stream/<sha256>.pyz` (installed only through the card), the
run folder `~/.solus/stream/run/<link id>/`, and `~/.solus/recordings/<run id>/` only while a run
records.

- **Launch.** Through onboarding's existing `/bin/sh -s` form, as one long-lived channel
  (`SshRunner.spawn`). The laptop writes ONE constant line,
  `exec /usr/bin/python3 -I -S -B "$HOME/.solus/stream/<sha256>.pyz" <nonce> <link|pull>`, where
  the digest is 64 lowercase hex and the nonce 32 lowercase hex, both validated before the line is
  built; `link` is a live link, `pull` control only (bench-runs.md). It then writes nothing until
  the hello arrives (sh reads ahead on stdin, so the hand-off is the rule). ssh's stderr is drained
  by the laptop's own bounded reader (64 KiB, never logged as text). Onboarding's SSH builder is
  not changed.
- **The streamer's own checks**: it refuses root (exit 5); argv is exactly `<nonce> <mode>`
  (exit 2); its own file's SHA-256 equals its name (exit 3), read with `O_NOFOLLOW`. Exit codes: 0
  done, 2 bad argv, 3 digest, 4 protocol, 5 root. Error codes on control lines are
  `[a-z0-9_]{1,32}` and never carry a path.
- **Children** (each argv built from the streamer's own constants and validated values only,
  `close_fds=True`, stdin a pipe from the parent, stdout a pipe to it, stderr discarded, its own
  process group): the ROS reader, only when topics were asked for, through the constant
  `/bin/sh -c` template of the contract; one encoder per camera (§17.6); the encoder probe at
  start, and each present encoder's trial (§17.6), the whole probe within `PROBE_TOTAL_S` (12 s),
  inside the laptop's `HANDSHAKE_S`. The reader's discovery is limited to the robot itself (LOCALHOST); topic names reach it
  only as JSON on its stdin pipe, never on a command line; it subscribes with `raw=True`,
  volatile, keep-last 5: reliable when every publisher of the topic offers reliable (a large
  message read best effort is lost whole when one fragment is), best effort otherwise. The
  choice is checked again every half second: a reliable subscription is made again best effort as
  soon as any publisher of its topic offers best effort (a reliable reader never hears a
  best-effort publisher), and a best-effort one is made again reliable only after every publisher
  has offered reliable for 5 s without a break; a topic whose publishers cannot be read, or that
  has none, keeps its subscription. A re-subscription is not counted. It is a
  node named `_solus_bench_<8 hex>`. The parent refuses a reader
  record longer than `READER_RECORD_MAX`, or `IMAGE_RAW_MAX` for a raw `Image` topic that feeds an
  encoder (which goes only to that encoder's stdin, never on the link and never into the
  recording), and ends the reader on a malformed record. What the reader itself drops (a message or frame over
  its bound, a malformed frame) it counts and reports at most once a second in a `D` record; the
  parent adds it to `drops.reader`. In `pull` mode the streamer opens no
  socket and starts no child.
- **Stop paths.** The streamer exits on end of stdin, a `bye` line, `HEARTBEAT_LOST_S` without
  `hb`, any protocol violation, or a signal. On every exit it closes its sockets, sends `stop` to
  the reader, closes every child's stdin, waits 2 s, then ends each child's own process group and
  removes `stream/run/<link id>/`. A pipe-fed encoder sees end of input on stdin and any child sees
  `EPIPE` on its next write; a camera encoder whose camera stopped sending frames can outlive a
  killed streamer, so the next start ends each process of this user whose whole environment is an
  encoder child's for a run folder no live streamer holds, and that leads its own process group.
  The heartbeat clock starts when the hello is written, after the probe. After a crash at most these remain: the streamer file, one incomplete recording
  folder (offered at the next start), the run folder (swept at the next start), and ROS middleware
  files under `/dev/shm`. When the API process itself dies, the ssh child's stdin closes, ssh
  closes the channel's input, and the streamer sees end of input; the heartbeat is the backstop.

### 17.6 Encoders, and what Topology says

Video is encoded once on the robot. The encoder words are `EncoderWord = Literal["hardware", "x264",
"vp8"]`; `None` means "no video encoder on this computer: numbers only". The first that is
present and passes its trial wins (before it is chosen, each present encoder encodes a few frames
of a constant test pattern through its own fixed branch and the same pinned binary, within 2 s;
the trial counts only if it exits cleanly and its output opens with a whole key unit by the
stream's own splitter; an installed hardware element that fails its trial is skipped, so software
x264 is the fallback; when none passes there is no encoder and every video channel is refused at
`open` with `no_encoder`; the word the laptop is told is the encoder that ran its trial):

1. a hardware H.264 GStreamer element → `hardware`;
2. the GStreamer software x264 element → `x264`;
3. ffmpeg with its x264 library → `x264`;
4. ffmpeg with its VP8 library, written as IVF (12-byte frame headers give each frame's length) →
   `vp8`;
5. none → `None`.

The pipelines are fixed per (encoder, source) (the contract lists their only substitutions). Every
H.264 pipeline: baseline profile, byte stream, an access-unit delimiter on every unit, SPS and PPS
before every IDR, a key unit every `fps` frames (1 s), zero-latency tuning, the fastest preset,
scaled to at most 1280 x 720 before the encoder. The parent splits H.264 at each access-unit
delimiter, VP8 at each IVF frame header and JPEG stills at SOI/EOI; a unit over `UNIT_MAX_BYTES`
is dropped and the child ended. Each pipeline also makes JPEG stills at `STILL_HZ`, at most
`STILL_MAX_SIDE`. Sources: `/dev/video<N>`, a ROS raw `Image` (`rgb8`, `bgr8`, `mono8`, `rgba8`,
`bgra8` only), a ROS `CompressedImage` whose format is `jpeg`; a `CompressedImage` whose format
names `h264` is passed through with no encoder; this needs an H.264 encoder word (`x264` or
`hardware`) on the computer, under which it is reported (a stated residual: no encoder ran for
it); with no encoder the topic is refused at `open` (`no_encoder`), and with only `vp8` its frames
are dropped and counted in `drops.reader`. A raw `Image` topic is encoded at its own size (its
first frame's, within 16..1280 x 16..720; a frame outside, or with an odd width
or height for an H.264 encoder (`hardware`, `x264`; 4:2:0 takes no odd side), ends that stream
`size` before any encoder starts; `vp8` takes odd sides; a later frame
of another size is dropped and counted in `drops.reader`); the laptop's asked size applies to
cameras and JPEG topics, which are scaled to it. Frames are paced by a credit bucket at the asked
rate holding at most two frames, so a source at the asked rate loses none to jitter and a faster
one is held to the asked rate. An encoder whose trial output has no delimiters or
in-band SPS/PPS is never chosen; a chosen encoder whose stream later fails ends that stream with
its word (`died`, `encoder_unusable`, `encoder_failed`, `unit_too_large`) and is not restarted;
the other streams go on.

A camera or image stream's encoder is capped at three quarters of its agreed bytes left after five
64 KiB stills a second (at least 100 kbit/s). For GStreamer that is `bitrate=` (the hardware
element in bit/s; x264enc in kbit/s with `vbv-buf-capacity=500`). For ffmpeg libx264 and libvpx it
is `-maxrate`/`-bufsize` (half). With no agreed bytes the pipeline is unchanged; agreed bytes that
are not an integer from 1 to 6 MiB refuse the pipeline (`bytes`).

**What Topology shows**: per video stream its encoder word and codec, and per computer one line
(live-bench.md §6, Topology). A stream row carries `encoder` and `encoder_cpu_pct` (§15.2): the
encoder child's CPU, measured by the streamer from `/proc/<child pid>/stat` utime + stime over the
last second, divided by one core, reported on its `counters` line.

### 17.7 The control protocol

JSON objects on `J` records, ASCII, at most `CONTROL_LINE_MAX`. The laptop validates every robot
line with a strict model (extra keys forbidden, every list and string bounded); a line that fails
ends the link (`protocol`). Laptop lines carry `op`; robot answers carry `op` too. The laptop reads
at most `CONTROL_RECORDS_PER_S` records and `CONTROL_BYTES_PER_S` bytes of `J` records a second (a
token bucket before parsing; past it for `EXCESS_END_S` the link ends `over_budget`); a record over
`CONTROL_OFFLOOP_BYTES` (every `rec_data`) is parsed, base64-decoded and hashed in
`asyncio.to_thread`, so the event loop never parses more than 64 KiB of robot JSON at a time.

**Hello** (`StreamerHello`, the line `SOLUS-STREAM/1 <nonce> <json>`):

```text
  {v: 1, sha: 64 hex, mode: "link"|"pull", py: [int,int,int], time_ns: int, mono_ns: int,
   cipher: "chacha20poly1305"|"none", distros: list[Literal[DISTROS]] (<= 5),
   encoders: {h264: EncoderWord|None, vp8: bool, jpeg: bool},
   cams: list[str matching ^/dev/video[0-9]{1,2}$] (<= 16),
   can: list[str matching ^(can|vcan|slcan)[0-9]{1,3}$] (<= 8), disk_free: int >= 0, rec_used: int >= 0,
   leftovers: list[{run: UUID, bytes: int, segments: int (<= ROBOT_SEGMENTS), complete: bool, started_us: int}] (<= LEFTOVERS_MAX)}
```

`sha` must equal the digest the laptop launched (else `streamer_mismatch`).

**Laptop to robot** (each a strict model; the robot refuses unknown keys with an `error` line and
ends):

- `{op: "offer", ros: {distro, domain: int|null, rmw: str|null, workspace: str|null}}` →
  `{op: "offered", topics: [{topic, type, pubs: int}] (<= 512), refused: [{topic, reason}] (<= 512), workspace_used: bool}`.
  Topic and type names must match P6's `CHANNEL_NAME_PATTERN` and its length bounds
  (`TOPIC_MAX_CHARS`, `TYPE_MAX_CHARS`); a topic with two types is refused (`two_types`);
  image-transport companions (`.../compressed`, `.../theora`) are folded into their base topic.
- `{op: "defs", types: [str] (<= MAX_TYPES)}` → `{op: "defs", defs: [{type, text: str|null}]}`:
  `text` at most `DEFINITION_MAX_BYTES`, null where the robot has no definition source (before
  Iron); the laptop then refuses the topic (`no_definition`).
- `{op: "open", link_id: 16 hex, laptop_salt: 64 hex, carrier: "udp"|"ssh", want: [{c, topic, type, kind: "numbers"|"video"|"scan"|"points", rate_hz, units_per_s, bytes_per_s}] (<= MAX_TOPICS), cams: [{c, dev, width, height, fps, units_per_s, bytes_per_s}] (<= MAX_CAMERAS), images: [{c, topic, width, height, fps, units_per_s, bytes_per_s}] (<= MAX_CAMERAS, image topics to encode), can: [{c, iface}] (<= MAX_CAN), lib: {c, port}|null}`
  →
  `{op: "opened", session_key: 64 hex, udp_port: int|null, video: [{c, encoder: EncoderWord, codec: str, width, height, fps}], refused: [{c, reason}]}`.
  Channel indexes `c` are 0 to 1023, unique, chosen by the laptop. `udp_port` is null when
  `carrier` is `ssh` or the robot's cipher is `none`. A video entry's `codec` states its H.264
  level for its size: a camera's asked size; an image topic's real size is known only at its
  first frame, so its level is stated for 1280 x 720 at the asked fps. A video stream that ends
  after `open` (for example `size`) is shown only by its `enc` entry leaving the counters line;
  its word does not reach the laptop. `lib` is set only when the person named a
  port on the install card (`telemetry_port`); `lib.port` is 1024 to 65535 and the robot binds
  `127.0.0.1:<port>` UDP for this link only (refused `port_busy` if taken). Agreed rates: a `want`
  channel its `rate_hz` (numbers at most `NUMBERS_MAX_HZ`; scans and clouds P6's `SCAN_MAX_HZ` /
  `POINTS_MAX_HZ`), a camera its `fps` (plus `STILL_HZ` stills), `lib` `LIB_LINES_PER_S` and
  `LIB_BYTES_PER_S`, each `can` `CAN_DATAGRAMS_PER_S` and `CAN_BYTES_PER_S`; their sum is at most
  `LINK_AGREED_DATAGRAMS` and `LINK_AGREED_BYTES` (else the laptop asks for less). Each `want`,
  `cams` and `images` item also carries `units_per_s` (1 to 10,000) and `bytes_per_s` (1 to 6
  MiB): the channel's agreed budget; the laptop always sets both, and the robot refuses a value
  outside its bounds. Budgets are sized from what the robot sends: numbers 20/s x 8 KiB; scan 10/s
  x 64 KiB; points 2/s x 1 MiB; video 2 x fps + 5 units and 1 MiB a second, stills included. A
  channel's datagrams are its units plus its bytes / `PAYLOAD_MAX` (rounded up). The robot
  enforces each channel's agreed rate before it sends (a token bucket per channel; a line, a frame
  batch or a message past it is dropped and counted in `drops.budget`), so a chatty user program or
  a busy CAN bus loses its own excess and never ends the link. The robot keeps each channel's
  agreed units and bytes a second (one second of burst). A ROS message past it is dropped and
  counted in `drops.budget`. So is an H.264 pass-through unit, or a video stream, past it; the
  deltas then wait for a key unit.
- `{op: "ping"}` → `{op: "pong", time_ns}` (8 at start: §17.8, the clock).
- `{op: "hb"}` every `HEARTBEAT_EVERY_S`; no answer.
- `{op: "carrier", to: "ssh"|"udp"}` (§17.8, the fallback); answered `{op: "carrier", to}`.
- `{op: "record", run: UUID}` → `{op: "recording", run, ok: bool, reason: null|"run_cap"|"total_cap"|"disk"|"busy"}`;
  `{op: "record_stop", run}` →
  `{op: "recorded", run, segments: int, bytes: int, stopped: null|"run_cap"|"total_cap"|"disk"}`.
- `{op: "rec_list", run}` →
  `{op: "rec_list", run, segments: [{name: ^[0-9]{6}\.mcap$, size: int, sha256: 64 hex}] (<= ROBOT_SEGMENTS), complete: bool}`.
- `{op: "rec_read", run, name, offset: int >= 0, n: 1..REC_READ_MAX}` →
  `{op: "rec_data", run, name, offset, data: base64, sha256: 64 hex of these bytes}`.
- `{op: "rec_done", run, name, sha256}` → `{op: "rec_done", run, name, removed: bool}` (the robot
  removes the segment only when its digest equals `sha256`; the run folder goes when its last
  segment goes, unless an unfinished `.open` segment a crash left remains: that folder stays a
  leftover until the person deletes it).
- `{op: "rec_delete", run}` → `{op: "rec_deleted", run, removed: int}`
  (every distinct segment file removed, a closed `.mcap` and an unfinished `.open` alike, a file
  with both names (a close cut short by a crash) counted once; never a link).
- `{op: "bye"}`.

**Robot to laptop, unsolicited**:
`{op: "counters", sent: int, sent_udp: int, sent_ssh: int, drops: {queue: int, budget: int, reader: int}, rec: {state: "off"|"on"|"stopped", run: UUID|null, bytes: int, reason: null|"run_cap"|"total_cap"|"disk"}, enc: [{c, cpu_pct: float, fps: float, width: int|null, height: int|null}]}`
once a second; `{op: "error", code}` before it ends. Robot names in `run`, `name` and `topic` that
do not match their grammar end the link (`protocol`). `fps` counts the video units sent in the
last interval (never stills); `width` and `height` are the size the encoder really encodes (a raw
image topic's own size, a camera's or a JPEG topic's asked size), null before the first frame. A
video stream row's `fps`, `width` and `height` show these once the first counters arrive (`fps`
null while none arrive); until then they are the asked values.

### 17.8 The receive order, the carriers, the clock, the end

**Every datagram, in this order** (UDP from `datagram_received`, SSH from a `D` or `P` record):

1. length (`OUTER_BYTES + INNER_BYTES + TAG_BYTES` to `DATAGRAM_MAX`; a UDP read of more is
   refused whole);
2. magic, version, type and link id;
3. the token bucket (`LINK_DATAGRAMS_PER_S`, `LINK_BYTES_PER_S`, one second of burst) BEFORE any
   cryptography, so a spoofed flood costs no AEAD;
4. the replay pre-check;
5. AEAD open with the direction's key and the nonce of §17.4;
6. commit the replay window;
7. inner header bounds (channel agreed at `open`, `frag_index < frag_count <= FRAG_MAX`, flags);
8. the channel's budget (agreed rate and bytes times `BUDGET_SLACK`; an unknown channel, a
   channel over budget: dropped and counted). A ros channel's budget is its agreed rate in
   messages a second and that rate times the topic kind's unit bytes in bytes a second; a video
   channel's is 1 MiB a second and 2 x fps + `STILL_HZ` units a second. A unit over either budget
   is dropped and counted in `dropped`; nothing is buffered for it. Each channel's excess meter
   takes in every arriving datagram and its bytes, and leaks at the agreed rate x `BUDGET_SLACK`
   (1.25). A channel holding more than `EXCESS_END_S` seconds of its agreed datagrams or bytes
   ends the link with `over_budget`. A robot that keeps the budget it was told (one second of
   burst) never reaches that, even when its carrier holds its sending for up to `EXCESS_END_S` −
   1 seconds and then delivers it at once; the buckets drop and count that burst. A robot
   sending (1 + `BUDGET_SLACK`) times its budget or more ends within `EXCESS_END_S`; one less far
   over is dropped by the buckets and ends later. A unit with flag bit 1 (zlib) is inflated only
   on a channel whose kind is packed (a scan, inflated to at most 64 KiB, or a cloud, to at most
   `UNIT_MAX_BYTES`). On any other channel it is refused and counted in `rejected`, and nothing
   is inflated. Inflation stops at the smaller of the kind's bound and the channel's bytes left
   in its byte bucket: a unit that would pass it is dropped and counted in `dropped`, never
   inflated whole. The inflated bytes are charged to the channel's byte budget. The per-channel
   byte and unit buckets only drop, and what they drop is counted;
9. reassembly;
10. order.

A failure at 1 to 6 is counted in `rejected`, at 7 to 8 in `rejected` or `dropped`, never logged
with bytes, never raised. One summary log line a link every 10 s while it is up, with counts
and the carrier word only (packets, rejected, late, dropped, carrier); the line at the link's end
carries the same counts (`rejected` in the summary line, the end line and
`bench.robot_link_ended` also holds the library lines refused as another computer's, §17.9 topic
ownership). `bench.robot_link_opened`, `bench.robot_link_carrier` and
`bench.robot_link_ended` (`robot_link/link_events.py`) are written for the session's owner when a
bench session opened the link, each in its own database session bounded at 5 s; a write that fails
is logged by its error's type and the link goes on; `bench.robot_link_ended` is written once on
every end path.
`datagram_received` never raises and never awaits; it does bounded work (one AEAD open of at most
1200 bytes, one copy, and on a datagram that completes a packed unit one inflate of at most that
channel's kind bound, `UNIT_MAX_BYTES` at most, charged to its byte budget, so a link inflates
at most `BUDGET_SLACK` x its agreed bytes a second plus one second of burst).

**Order per channel**: a packet in order is released at once. After a gap, followers wait at most
`REORDER_WAIT_MS` or `REORDER_MAX` packets; the gap then counts as dropped and they are released in
order. A packet at or below the last released `channel_seq` is late: dropped before ingest and
counted in `late`. So the session never sees a robot source go backwards (`out_of_order` stays 0
for them; §14).

**Reassembly**: units of a channel are held by `channel_seq` (at most `REASSEMBLY_UNITS`,
`REASSEMBLY_MS`, `REASSEMBLY_BYTES` per link). On UDP the robot paces every datagram to the
laptop's link-wide bucket (`LINK_DATAGRAMS_PER_S` 12,000 and `LINK_BYTES_PER_S` 8 MiB a second, one
second of burst, starting empty at the laptop's hello; control datagrams and SSH records count
too). It sends at most 32 data datagrams a wake, between control lines and replies, and selects the
socket only when the bucket has room, otherwise it waits on a timer. A unit waits whole for
`UDP_WAIT_S` (250 ms) at most, then drops its rest and is counted once in `drops.queue`. So a
conforming stream never meets the laptop's step 3 drop. A unit with a fragment missing is dropped
whole;
for video, every delta unit after a dropped one is dropped until the next key unit (flag bit 0):
at most 1 s of frozen picture.

**Who sends first.** The robot binds one UDP socket on the server address of `$SSH_CONNECTION`
(the address the SSH connection arrived at), port 0, and answers `udp_port`. The brain's stored
`ssh.address` is resolved numerically once at start, on the laptop with the
system resolver (off the event loop, bounded to 3 s; never from anything the robot says), and each
address family's first answer is kept, in the resolver's order (at most two: ssh may have connected
over either family, and the robot binds the one it did). The laptop makes one unbound UDP socket per
kept answer, `connect()`s each to `(that answer, udp_port)`, and sends hello on each, in order, every
`HELLO_EVERY_MS` until an authenticated ack. The first socket a verified datagram arrives on is kept
and every other one is closed (K34 c). A name that does not resolve in time, or no socket that can
be made or connected, puts the link on the SSH carrier with `fallback_reason` `udp_silent`; the
start never fails for it, and no line names the host or the address. A connected socket's kernel
drops every other peer,
and the laptop's own stateful firewall then accepts the robot's replies with no rule. The laptop
never binds `0.0.0.0` or a fixed port. The robot accepts its first datagram only from the SSH
client's address (`$SSH_CONNECTION`'s first field), only with a verifying tag and a fresh counter,
and only when the hello's sealed `laptop_port` equals the datagram's source port; then it
`connect()`s to that address and port, so the kernel drops every other peer. A hello whose sealed
port differs (a replay raced from another port, or a NAT that rewrote the laptop's port) gets no
ack and moves nothing, and the laptop falls back to SSH after `ACK_WAIT_S` (`udp_silent`). A NAT that rewrites UDP ports therefore runs the link on SSH.
The robot sends data only after that first authenticated hello. No answer is ever sent to an
address and port the laptop did not seal.

**Carriers.** `udp` by default; `ssh` when the install card chose "SSH only" or the robot's cipher
is `none`. Fallback to SSH: no authenticated ack within `ACK_WAIT_S` of the first hello
(`udp_silent`); nothing verified for `UDP_SILENT_S` while the robot's `counters` say it sent UDP
(`udp_stopped`). The laptop sends `{op: "carrier", to: "ssh"}`; the robot writes the same sealed
datagrams as `D` records; the same verifier and the same replay window apply, so nothing is
ingested twice when UDP returns. On SSH, the laptop probes UDP every `UDP_PROBE_S` with hello and
switches back after a verified ack and `UDP_CLEAN_S` of clean traffic. On a slow SSH channel the
robot sends numbers first and drops video to the next key unit when its stdout queue passes
`SSH_QUEUE_BYTES` (counted in `drops.queue`); it never blocks on stdout. The relay is never used
for a link: ADR-044 item 5 says "on the streamer's own channel, never the relay's"; the relay's
per-host lock and the host tools are untouched. A serial device behind the computer is read
through the relay, outside the link (§1).

**The clock.** At start, `PINGS` control-line pings, the minimum round trip kept:
`robot_ahead = robot time - laptop midpoint`. The session clock's offsets are host minus device,
so the link hands it `link_offset_us = -robot_ahead` (in µs, rounded): a packet the robot stamped
at `t` is placed at `t + link_offset_us`. Then each echo reply (`t1` laptop send, `t2`/`t3` robot
receive/send, `t4` laptop receive) refines it: the minimum round trip over the last 10 s, moved by
at most 10 ms a second. The offset reaches the session clock per source ref (one entry, `ssh:<fp>`,
for every device of the link: a link has one clock); the producer's own time is kept in the
recording (ADR-044 item 3). Nothing is written to the brain's `attrs.clock` and nothing is seeded
from it. The row's clock reads `aligned` with method `ssh-rtt8` then `udp-echo` (§14).

**Ending.** A link ends on `bye`, the streamer's exit, the session's stop, the app's exit
(`aclose`), an SSH drop (EOF on the robot's stdout; EOF reads `eof` wherever it falls, between
records or inside one, since a cut connection is not a protocol violation; a pull cut so ends
`interrupted`, run copy `left`, `unreachable`, its verified bytes kept), `over_budget`, `protocol`,
`counter_exhausted`, or `heartbeat` (the robot's `counters` silent for `HEARTBEAT_LOST_S`). Every
end path closes the laptop's UDP transport, sends `bye` when it can, closes the ssh process's
stdin, waits 3 s, then kills the ssh process group, and drops the keys. The robot's socket closes
with its process. A link that ends while its start still waits on the stored address's lookup (the
streamer's exit, EOF, `bye`, or a close) fails its start: `start` raises the end word, and no timer
task, UDP socket, stream row, attachment or summary task is left behind (K34 a). A start that fails
after the launch's pipes were attached closes their asyncio transports before the process's files
are closed (K34 b).

### 17.9 What the laptop asks for, device ids and the landing set

- **Topics.** From the robot's `offered` list: first the topics that resolve to a part of the
  session's robot (by `external_ref`, by P6's `ros2` alias in `attrs.sim_aliases`, through P6's
  `recording_mapping.resolve_channels(..., robot_id=<the session's robot>)`, per joint where the
  view is JointState), then unmapped numeric topics, in name order, while the session's room for
  unresolved device ids lasts (`sessions.DEFAULT_DEVICE_IDS_KEPT`, 64) and `MAX_TOPICS` holds.
  Image topics of a mapped camera part become `images`; `/dev/video<N>` cameras become `cams` only
  for a camera part the robot holds whose identity names that device; LaserScan and PointCloud2
  topics become `scan` / `points` at P6's `SCAN_MAX_HZ` / `POINTS_MAX_HZ` only for a mapped lidar
  part (a stream row needs its `part_id`); an unmapped image topic is not streamed and the offer
  lists it as `unmapped`. An unmapped topic is offered as numbers unless its type is
  `sensor_msgs/msg/LaserScan` or `sensor_msgs/msg/PointCloud2`. Those are left out of the offer and
  shown in the link's notes as `unmapped`; map the topic to a lidar part to stream it. SOL never
  names a topic.
- **Device ids are P6's**, so a live stream, a pulled recording and an uploaded bag of the same
  robot give the same ids, signals, units and alias resolution (the JointState joints as
  `<topic>/<joint>`, the `closest_range` of scans). The telemetry library's lines are
  `/solus/lib/<device_id>`, where `<device_id>` is the line's own field, validated by
  `CHANNEL_NAME_PATTERN` and at most 500 characters; the user code's claim is never trusted as a
  part's key. CAN frames are the CAN brain's own device ref, as the driver keys them on the
  laptop. Two robot computers of one session asking for the same topic, or for a topic under or
  over one the other planned (`/arm` and `/arm/left`): the one that plans second is refused it
  (`taken`, noted in its offer). Plans are made one at a time per session, and the rule covers the
  computers planned together in one session: a repeat plan of a computer inside that session keeps
  its topics. A computer reopened by a later start (after its link died) opens a new session and
  plans without the topics a still-live computer of the earlier session streams, so one topic can
  then reach the same parts from both sessions; the landing set still limits where the packets
  land. A computer whose link fails to start gives its topics back. So each ROS topic folds under
  exactly one computer of a session, and its packets count in that computer's row and on its
  clock. A telemetry-library id has one computer a session too: the first link of the session to
  fold it owns it (the links one session taps are its computers; an id two computers both sent
  before the session tapped them goes to the computer the session opened first, whichever sent
  it first), and another computer's lines of
  that id are refused at that link before they are ingested, counted in its row's `rejected`, with
  one log line per computer and id (`reason=owned_elsewhere`, ids only). So each library id folds
  under one computer, its packets count in that computer's row and on its clock, and a run's skip
  claims it only for the computer that owns it. Ownership holds for the session: when the owner's
  link ends, the other computer's lines of the id stay refused. Residual: when the computer whose
  lines were refused holds the run's robot copy, its robot still records them; the pull leaves the
  id's overview rows out (the owner's row stands), but the copy's segments still carry those lines,
  so the run's full rate holds them on that computer's clock and `written` and `bytes` count them,
  and a Pull started after the run's entry is gone (`pull_now`) files the id's rows as well.
- **Resolution in the session**: the link's devices are ingested with the alias source `ros2`, so
  `bench.map_channel`'s alias works live, and with a landing set read once at start
  (`link_offer.landing_set`): every live part the session's robot holds (hidden ones included, as
  ingest resolves them; it decides only where a packet may land and shows nothing), in one query of
  at most 4,096 rows by id, so a part past the cap is not in it. **A link's packet lands only on a
  part in that set**; any other resolution (another robot's part, a lone part, listed nowhere) is
  dropped after counting (`TelemetryPlumbing.ingest(only=...)` returns `accepted=0` before the
  capture sink and before any buffer): it is neither ingested nor recorded, and the computer's row
  counts it as unresolved. Every bound fails closed: a malformed or oversize `allowed` table lands
  nothing, and when the table of the link's devices (`folds`) cannot be read every device of the
  connection is held to the list. A device no link declared (a laptop board beside the computer) is
  not limited. Before a decoded reading is queued, the link holds each device id under its channel's
  topic (the topic itself or `<topic>/…`, on a ROS channel it opened); any other is dropped and
  counted. A device the link cannot declare (its tables full at 4,096) is dropped and counted, never
  queued. The set is read once: a part added to the robot during a live session lands only after the
  link starts again. Residual: a device id that matches both this robot's part and another's may
  read unresolved, because the live resolver takes the first row. (Before 2026-11-24 this was a
  deny-list, "the refuse set", which failed open at its bounds: 16 rows a query, a table past its
  cap read as empty.)
- **Who reads what.** Who may read a raw (unresolved) device's values is unchanged: the
  telemetry-devices and events reads keep it the session owner's alone. Those reads resolve with no
  alias source. A link device that resolved only through its `ros2` alias is not kept among the
  session's raw devices, so on those reads its visibility is its PART's: a teammate who may see the
  part sees its device id there, and one who may not sees neither the device nor its events
  (tested); the part's own window shows it under the same visibility. An event the session's
  observer raised is attributed at ingest with the alias-resolved part, so a hidden part's event
  stays hidden.

### 17.10 The session side

`RobotLinkConnection` (`livebench/robot_link/link_connection.py`) is a session connection like
`local_media`'s: `tap`, `subscribe`, `on_batch` (registered, never called: a robot link's
`last_summary` stays null), `status()` (connected after the hello, streaming while data arrives,
disconnected once ended), `aclose()`, `streams` (§15.2), `robot_link = True`, and `device_facts`:

```text
    {
      "offsets": {"ssh:<fp>": <link_offset_us int>}, # host minus robot, µs; one entry a link; read live (a callable view), not once
      "folds": {<device id>: "ssh:<fp>"},             # at most 4,096 entries
      "alias_source": {<device id>: "ros2"},          # at most 4,096 entries
      "allowed": [<part id>, ...],                    # the robot's own parts; at most 4,096 ids
      "link": {"ssh:<fp>": LinkRowFacts},             # read live at presentation
    }

  LinkRowFacts: carrier: Literal["udp", "ssh"], late: int, rejected: int,
                fallback_reason: Literal["udp_silent", "udp_stopped", "ssh_only", "no_cipher"] | None,
                error: str | None (one LINK_ERRORS sentence, <= 300), encoders: list[EncoderWord] (<= MAX_CAMERAS)
```

A link row's `encoders` lists one word per video stream of its computer that the viewer may read
(none for a row whose brain no stream names, and none for an ended session's row). Anyone but the session's owner reads no link row whose device ref names a brain hidden from them,
and no stream row whose `brain_id` names one (hardware not in the graph is its onboarder's,
decision 17, K34 a): neither that brain's id, nor its encoder word, nor its encoder's CPU appears
anywhere in their copy, while the session runs and after it ended, and whether or not a link row of
that computer resolved (`bench_session_service._presented` reads the link rows' brains, and
`bench_subjects.stream_brains_hidden` the stream rows' brains in one statement under the viewer's
scope, for another member's session either way).

A robot of laptop brains and a robot computer is one connection (`BrainsConnection`, hardware.md
§6): its `device_facts` merge also merges `offsets`, `folds`, `alias_source`, `link` (dicts) and
`allowed` (lists, deduplicated, cut at 4,096: a cut of an allow-list only removes permissions); its
`streams` answers every brain's rows (one table as it is, several joined); its `down_refs()`
answers the computers whose links have ended and the CAN buses their links fed (by each brain's
`via`, K34 b; a relayed serial board is freed only when its own relayed connection ends); its
`links()` answers the robot links it
holds (the recording reads find a session's live link through it). The session reads the tables with
bounded readers that answer an empty value on anything malformed (`bench_session_index.offsets_of`,
`folds_of`, `alias_source_of`, `link_facts_of`), reads the folds live through
`bench_session_index.folds_view(conn)` (a link adds its devices to its folds after it connects, so
a copy taken at the session's start would never fold them into the computer's row; the reader
re-checks and copies only when the link's table is a different object or size), and with
`allowed_of(conn, device_id)`, which
answers None (unrestricted) with no `allowed` table or for a device the readable `folds` does not
hold, and otherwise the allowed parts: the empty set, so nothing lands, on anything malformed or
oversize. A packet the allow-list refuses reaches no ring, no observer and no event; it is
counted as unresolved. For a robot of several brains, the merged folds, alias sources and
landing set are merged and checked again only when one brain's own table changes (another
table, or another size); a packet never re-merges them, and a row's clock facts read the folds
once. A real session's packet whose `source` is `ros2` is recorded as a real
session's packet.

### 17.11 The live decoder child

- Started by the link once per link that streams ROS topics or stills: `[sys.executable, "-I", "-m",
"solus_api.livebench.robot_link.link_decode_child"]`, no shell, stdin and stdout pipes, stderr
  discarded (nothing of it is read, kept or logged), its own process group, an environment of
  exactly `PATH=/usr/bin:/bin`, `LC_ALL=C`, `OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`. It
  imports P6's adapter and P6's picture measures before it confines itself, then confines itself
  with the converter's cage (seccomp with no exec, Landlock READ beneath `sys.path` roots only,
  required: it writes nothing), `RLIMIT_AS` 1 GiB, `RLIMIT_FSIZE` 0, `RLIMIT_NOFILE` 32,
  `RLIMIT_NPROC` 0 after its imports. On Linux a cage that does not apply ends it (exit 4), and so
  does a Landlock ruleset that was not applied, whether the kernel offers none or applying it failed
  (without Landlock the import roots stay writable to a child taken over by the robot's bytes, and
  there is no setting that allows it); the link then decodes nothing (`decoder_unconfined`, counted,
  said in Topology's error: `The decoder for this computer's topics could not be confined.`). Off
  Linux it runs with its limits only and the parent logs one warning per process. It is the ROS
  adapter's second sanctioned importer, after the converter's child.
- **In**: records `kind u8 ‖ len u32 ‖ body`: `1` define `{c, topic, type, view, text}` (the topic
  names the devices, as in a recording: `<topic>/<joint>`; `view` is what the link asked for:
  `numbers`, `scan` or `points`; a definition that fails to compile answers `refused` for that
  channel); `2` message `c u16 ‖ producer_us i64 ‖ cdr`; `3` still `c u16 ‖ producer_us i64 ‖ jpeg`
  (checked with the bytes' header first, then decoded at most once and measured).
- **Out**: records `kind u8 ‖ len u32 ‖ body`: `1` readings JSON `{c, at_us, devices: [{device_id,
values: {name: number}, units: {name: unit}}]}`; `2` scan or `3` points (P6's layouts); `4`
  measures JSON for a still (`frame_rate` is NOT here: the laptop counts it from arrivals); `5`
  `refused {c, reason}`. Every record in gets exactly one final answer (`1`, `4` or `5`), which is
  how the parent knows the record in flight is done: a define that succeeds is answered by empty
  readings (`at_us` 0), and a message on a scan or points channel sends its `2` or `3` record first,
  then its readings (the closest range). A fresh child's first answer is given 10 s more than
  `DECODE_DEADLINE_S`, for its imports. The parent validates every record with strict models (names
  against `CHANNEL_NAME_PATTERN` and `MAX_SIGNAL_NAME_LEN`, values finite, at most 256 signals a
  device, at most 64 devices a message), then builds `TelemetryPacket`s (whose own validators run
  again). A record the parent cannot validate ends the child (`decoder_protocol`) and restarts it
  once; a second failure stops decoding for that link.
- **Bounds**: one record in flight at a time per child; `DECODE_DEADLINE_S` per record (past it
  the child's group is killed; restart once); `DECODER_QUEUE_BYTES` waiting (drop-new, counted in
  `dropped`); a message over `UNIT_MAX_BYTES` never reaches it.

### 17.12 Routes: the leftovers read (R1) and the stream socket (R5)

Both follow every rule of the bench's routes: authenticated (`ProjectCtx`), verified, the member
role, team-scoped, 404 for another team's project and for an unknown or hidden row alike; inputs
strict (`extra="forbid"`, bounded); malformed input answers one 4xx with one log line naming ids
and a fixed reason, never a byte of the input. Each is refused on an API where
`watcher_wanted(app_env, local)` is false (`503 source_unavailable`), and each is owner-only where
it names a robot computer: the caller must pass `ssh_hosts.target` for the brain. Their router,
`livebench/robot_link/robot_link_routes.py`, is mounted inside
`livebench/bench_app_wiring.py:mount_bench_routers(app)`, after `bench_scene_router`. R2 to R4
(the pull, its cancel and the delete) are [bench-runs.md](bench-runs.md), "A robot computer's
recording". R2 and R3 call `RobotPulls.pull_now` and `RobotPulls.cancel` and map their
`PullOutcome` words to their codes.

**R1** `GET /api/v1/projects/{project_id}/bench/sessions/{session_id}/robot-recordings` → 200
`{recordings: [RobotRecordingOut], others: int, others_bytes: int}`:

```text
  RobotRecordingOut {brain_id: UUID, run_id: UUID, started_at: AwareDatetime, bytes: int, segments: int,
                     complete: bool, state: "left" | "pulling"}      # at most 64
```

The recordings named are the hello's leftovers of runs of this project that the caller recorded
(`recorded_by`) and may read; the rest are counted in `others` and `others_bytes`, not named.
Errors: 404 for a session the caller does not own, another team's, an unknown one; 409
`no_robot_link` when the session has no live link (the session's connection is the link itself,
or a `BrainsConnection` whose `links()` answers none); 403 a viewer; 503 `source_unavailable`. A
computer for which the caller does not pass `ssh_hosts.target` is left out (neither named nor
counted); a copy R4 deleted since the link's hello is left out, and so is one whose stored pull is
`done` while the hello lists closed segments of it (taken whole; the robot removed its folder). A
copy whose stored pull is `done` that the robot still lists with no closed segment (a crash's
unfinished `.open`, never copied, or nothing) stays listed, for Delete. A run whose stored copy is
`deleted` is left out;
a named row's `state` is `pulling` while `RobotPulls` holds the run.

**R5** `WS /ws/v1/bench/sessions/{session_id}/streams/{stream_id}` (one socket per robot stream,
`livebench/robot_link/link_media_socket.py`): the first frame is `MediaAuthenticate` (the media
socket's, §15.3) within `MEDIA_AUTH_TIMEOUT_SECONDS` and `MEDIA_AUTH_MAX_BYTES`; it is authorized
exactly like the bench stream (`livebench/stream.py:authorize`: `session_hidden`, entity scope, the
stream's part visible to the viewer, re-authorized every `MEDIA_REAUTHORIZE_SECONDS`, the same close
codes). Then the server sends binary frames only: video `media_units.pack_unit` (10-byte header and
the unit; VP8 with its own key flag), scan or points `kind u8 ‖ body`: kind `1` a polar scan
(`pack_scan`'s layout), `2` a point cloud (`pack_points`'s), with no capture time in the frame (the
app stamps arrival). The desktop drops any frame over 1 MiB and ignores text frames. Any text frame
from the client closes 4400. When its send queue passes 2 MiB or 256 frames (`LMS_QUEUE_MAX_BYTES`,
`LMS_QUEUE_MAX_FRAMES`) it drops what is queued, counted, and waits for the next key unit; a new
subscriber also starts at a key unit. Stills are never sent on it. At most `MEDIA_SOCKETS_PER_USER`
sockets a person and `MEDIA_SOCKETS_TOTAL` in all, `MEDIA_CONNECTS_PER_IP` a minute: the same
app-state counters the media socket uses (`state.bench_media_count`, `state.bench_media_users`,
`state.bench_media_ip_limiter`), so a person's media sockets and robot sockets reach the cap
together. A host past its connect rate never takes a slot of that shared total: it is counted apart
(`state.bench_robot_stream_limited`), at most `LMS_LIMITED_MAX` (4) such sockets are held at once,
each waits at most `LMS_LIMITED_AUTH_SECONDS` (1 s) for its first frame, and a fifth is closed 4429
before it is accepted; when such a host does authenticate it is closed 4429 with
`rate_limit.exceeded` (`budget` `robot_stream_socket`, committed in its own session), as the
per-person cap's refusal is. The socket subscribes to the link only after every check passed and the
person is counted, so a refused caller gets its close code and never a frame; a subscriber the link
cannot take is closed 4429: one stream's units go to at most 8 sockets
(`LINK_SUBSCRIBERS_MAX`), at most 2 a person, and people other than the session's owner hold at
most 6, so the owner is never locked out (the server's own takers, the recording and the stills,
have slots of their own). Close codes: 4401 (no first frame in time, a
refused or expired token), 4400 (a malformed first frame, or any client frame afterwards), 4413 (a
first frame over its bound), 4404 (unknown or hidden project, session, stream or part; not a local
API), 4403 (a viewer; a re-authorization refused for another reason than the token), 1000 (the
session or the stream row ended), 1013 (a send slower than `MEDIA_SEND_TIMEOUT_SECONDS`), 1011 (an
unexpected error: its type name is logged). One log line a close: `robot stream socket closed:
session=<id> stream=<id> code=<n> reason=<word> sent=<n> dropped=<n>`.

### 17.13 Events and limits

| Event                      | When                           | Payload                                                            |
| -------------------------- | ------------------------------ | ------------------------------------------------------------------ |
| `bench.robot_link_opened`  | the link's first verified data | `{session_id, brain_id, carrier, cipher, channels}`                |
| `bench.robot_link_carrier` | each carrier switch            | `{session_id, brain_id, carrier, reason}`                          |
| `bench.robot_link_ended`   | every end path                 | `{session_id, brain_id, reason, packets, rejected, late, dropped}` |

(The card's `bench.streamer_installed` is bench-tools.md §14; the pull's and the delete's events
are bench-runs.md; all of them are in §11.) No live frame is added: the desktop re-reads the run
detail and the session list, which it already polls.

**Limits.** `LINK_STARTS_PER_MINUTE` link starts per person: a sliding minute, in process,
counted in `LinkRunner.open_robot` immediately before ssh is spawned (never in planning, so SOL's
`planned_restart` and an attach that opens nothing count nothing); past it the open raises
`APIError(429, "rate_limited", <sentence>, headers={"Retry-After": "<seconds>"})`.
`PULL_STARTS_PER_MINUTE` pull starts per person (R2 and the automatic pull alike, held in
`RobotPulls` and counted immediately before ssh is spawned), and one pull in flight per person
(409 `pull_in_flight`); an automatic pull refused by either stops `left` and the robot keeps its
copy. `PROBES_PER_MINUTE` card parks per person (each runs the
probe on the robot): past it the tool refuses with a fixed sentence and parks nothing. R3 and R4:
30 a minute per person, together (budget `robot_recording`). R5: the media socket's per-IP connect limit and socket caps. **Each
refusal emits `rate_limit.exceeded` and commits it before raising**, in its own short session, so
the request's rollback does not take the event with it. Budget words: `robot_link_start`,
`robot_pull`, `robot_probe`, `robot_stream_socket`, `robot_recording`.
