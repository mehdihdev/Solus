# Architecture — Local connections and the bench-session seam

**Last updated:** 2026-11-17 (SOLUSDEV-330 P1 session service, subjects, every session judged). SOLUSDEV-72 foundation; approved SOLUSDEV-251/253
hardware configuration/discovery/recovery amendments below specify target behavior.

How a local stream (simulator, serial robot, replay) is started, owned, and torn down. Companion
docs: `docs/contracts/live-connection.md` (the four-op streaming contract),
`docs/api/API-implementation.md` §15/§15b (routes), `docs/wireflows/local-connections.md` (UX).

## The one telemetry path

```
MuJoCo / Gazebo / MCAP / serial arm            Isaac (direct script, Isaac's python)
        │  PacketSource → LiveConnection pump          │  stdlib HTTP POST
        │  (livebench, in the API process)             ▼
        │  tap: every packet ──────────────►  TelemetryPlumbing.ingest(project_id, packet)
        ▼                                      │        (LNK-06 sink — resolver + buffers)
  windowed summaries (W0-07) → session         ├── resolved → entity buffer → /bench/recent, /bench/summary
  detail's last_summary                        └── unresolved → device ring → /bench/device-recent
app camera (main window) ─ WS …/media ─► local_media pump → tap: measures as packets; units → a recording only
```

- `PacketStreamLiveConnection.tap` (SOLUSDEV-72) is the tee: one guarded call at the pump choke
  point covers every provider, including serial post-reconnect. A failing tap never kills the
  pump. Telemetry stays Pattern 2 (ADR-031 §2) — never an MCP tool.
- The resolver is wrapped in a positive-TTL cache (`CachingEntityResolver`): a 50 Hz per-joint
  stream costs ~1 query per device per TTL. Negatives are never cached, so a freshly-linked
  entity attaches on the next packet. Binding/config/ownership/deletion changes invalidate
  affected positive caches after their database transaction commits.

**This computer's camera (SOLUSDEV-330 P5).** A camera part reaches the local API from the desktop
app, not from `livebench`: the app's main window opens the camera, plays it locally, and sends one
media socket per camera (`WS /ws/v1/bench/sessions/{session_id}/media`) to the person's own
`local_media` session (docs/api/bench-sessions.md §15). The socket's measure packets (frame rate,
brightness, scene change, frame signature) go into that session's pump and through its tap into
`TelemetryPlumbing.ingest`, the same one path as every packet, resolved by the camera part's device
key and stamped by the host. Its access units (H.264, encoded only while a run records the session)
never enter the ingest: they go to the run's video writer, a recording only, and nothing is stored
while no run records. The camera permission (decision 24) is decided in the desktop's main process,
in `apps/desktop/src/main/media/cameraPermission.ts`: a handler on the default session grants a
`media` request only to the main window's own webContents, from its main frame, at the app's
renderer URL, for video alone; every other media request (the microphone, the screen, the SOL
window, extension frames) is denied, the screen's own `display-capture` permission included, for
every window and frame. Every other permission keeps today's default (granted), and the checkout
window keeps its own deny-all partition.

**This computer's camera list (SOLUSDEV-330 P5C).** A camera part that onboarding created carries
the device key `uvc:<binding>`, the binding being the camera's serial number or `port-<USB port
path>`; the bench ties the part to one of this computer's cameras (docs/wireflows/live-bench.md §6
Camera, "The part's own camera"). For that, the desktop's main process reads the system's camera
list from sysfs as onboarding's lister does (`apps/desktop/src/main/media/cameraPorts.ts`,
`benchMedia.ts`): fixed paths under `/sys/class/video4linux` and, for each node, its USB device
found by walking up its parents; nothing else. No shell, no subprocess, no path from the renderer; a
class link that resolves outside `/sys` is skipped; at most 64 nodes, 16 cameras, 16 parent levels
and 256 bytes an attribute, except the serial, which has its own bound of 514 bytes (128 characters
of UTF-8 and a newline); a serial read that fills its bound is no serial, so a cut value is never
compared. Device strings are untrusted: a name is read as one line with control characters dropped
and bounded; a serial is read as onboarding reads it: the whole file stripped of Python's whitespace
set (`str.strip()`: it includes `\x1c` to `\x1f` and `\x85`, not U+FEFF), one token of at most 128
characters with no slash or space, not starting with `port-`; the main side also refuses any control
character inside a serial, which onboarding's own token grammar does not; ports and vendor and
product ids must match fixed patterns. Reading the list opens no camera. The main window's renderer
asks over one IPC channel, `bench:cameras:here` (the preload's `window.solus.bench.cameras.here`),
sending only bindings it already holds (its part views' `device_keys`; at most 32 a call, each one
printable token with no slash or space). The channel is gated like `hardware:sources:*`: the main
window's own webContents, its main frame, at the app's renderer URL; a refused call reads nothing. A
binding claims a camera when it is `port-<path>` and the camera sits in that USB port, or otherwise
when it equals the camera's serial. The answer names, for each camera that answers an asked binding,
its label `<name> (<vid>:<pid>)` (the label Chromium gives that camera on Linux), its USB port,
which asked bindings it answers and how many cameras present carry that label (`sameLabel`, compared
with every whitespace run as one space, the way the renderer compares labels; when the read stopped
at a bound, more than 64 video nodes or more than 16 cameras, it is at least 2 for every claimed
camera, so the renderer asks the person rather than tying by a label a twin past the cut may share),
plus a count of the other cameras. The serial number never leaves the main process; of a camera no
asked binding claims only counts cross, never its label, port or serial. The list is read again at
most every 500 ms (100 ms when the renderer asks fresh, after a device change or `Look again`), with
one read in flight. Asking is bounded to 64 distinct bindings a minute (at most 32 a call), since
each answer says whether a guessed binding is plugged in here. So a renderer of the main window can
learn, by asking about port bindings (`port-<path>`), the label and USB port of any camera on this
computer, and by guessing serials, whether a camera with that serial is plugged in here. It can
never learn a serial. This is the accepted residual: at most 64 guesses a minute. macOS and Windows
answer `unsupported`, and the person picks the camera as in P5. A read that fails writes one log
line carrying the error code only (`[bench] the camera list could not be read (EACCES)`); nothing
here writes a data event, a model prompt or a tool result, and no log line carries a serial number
or a port path. The part's device key keeps flowing only where a device key already flows (part
views, session device ids, stream rows, measure packets, recorded sensor rows, the bench run tools'
results) and where onboarding already shows it. Decision 24 is not widened: `cameraPermission.ts` is
unchanged and is installed first, by the same call that registers the channel (`installBenchMedia`);
a camera still opens only through the bench's camera window, for a camera part on the bench with the
page shown, and a part found by its port opens nothing until the person confirms the camera in that
port.

**SOL's stills (SOLUSDEV-330 P7).** SOL's stills travel on the camera's media socket only when the
server asks; nothing else leaves the app outside a recording. The app keeps its last three stills
of each camera in memory and answers a still request from the API (a look at that camera, billed
to the session's owner, whose app alone holds the socket) with at most three JPEG frames of its
own on the same socket (docs/api/bench-sessions.md §15.3, "Stills for SOL"). The API checks,
downscales and re-encodes every still again before a look sends it to the vision route, and keeps
a still only when the look raises a warning (docs/api/bench-sessions.md §16). No new socket, port
or path is added: the stills never enter `TelemetryPlumbing.ingest` or a recording.

**A recording file (SOLUSDEV-330 P6).** An MCAP file or a ROS 2 `.db3` bag reaches the local API by
upload (`POST /api/v1/projects/{project_id}/bench/recordings`, a stream into a private spool behind
hard bounds, refused on any API that is not `dev`), not through a provider or a pump. The API's own
interpreter runs a child process over it (`sys.executable -I -m
solus_api.livebench.recordings.convert_child`, argv only, no shell, resource limits, a wall-clock
bound that ends its process group, no network and no database connection), which turns it into the
files of an ordinary run: telemetry segments, image and scan segments, an overview and a sample. The
parent validates every output as untrusted, files it as a run (origin `recorded`), and judges it
once offline with the same window evaluator and rules (docs/api/bench-runs.md, "Recordings from a
file"). It never enters the live ingest: no packet of it reaches `TelemetryPlumbing.ingest`, the
entity buffers, the device ring or a live session, and nothing in its path writes a part. On Linux
the child cages itself before it reads the first byte (`livebench/recordings/convert_cage.py`, on
the shared `livebench/child_cage.py`): never as root or with a capability, non-dumpable, Landlock
(on a Linux kernel without it the converter does not run unless the operator set
`SOLUS_CONVERTER_WITHOUT_LANDLOCK=1`), and a seccomp filter always, while the API process and the
ARQ worker turn their own dumpable flag off at startup (`core/process_guard.py`); off Linux nothing
is attempted (docs/api/bench-runs.md, "The child").

**A robot computer (SOLUSDEV-330 P10).** A robot computer's data reaches the local API over the
robot link (docs/api/bench-sessions.md §17): UDP, encrypted and authenticated with the link's keys,
or the streamer's own SSH channel when UDP does not arrive or the person chose "SSH only" (ADR-044
item 5). `solus_api.livebench.robot_link` verifies every datagram, reorders each channel and drops
late packets, decodes ROS messages in a caged child (`sys.executable -I -m
solus_api.livebench.robot_link.link_decode_child`, P6's adapter, argv only, no shell; on Linux it
requires both Landlock and its seccomp filter, and without either the link decodes nothing:
`decoder_unconfined`), and hands the packets to the session's tap, so they enter the same
`TelemetryPlumbing.ingest` as any brain's, placed with the link's measured clock offset
(docs/contracts/telemetry-packet.md, "A robot link"). Its video and lidar go to the app on their own
socket (`WS /ws/v1/bench/sessions/{session_id}/streams/{stream_id}`) and never enter the ingest. A
serial device behind the computer is read by its driver on the laptop through onboarding's relay,
listen-only (ADR-044 item 5, clarified 2026-11-23). The robot's full-rate recording comes back after
the run, by a pull over the streamer's SSH channel, and is converted by P6's converter
(docs/api/bench-runs.md, "A robot computer's recording"). The import rule stays: `solus-api` reaches
livebench's streamer helpers (build, install, launch, buses) only through `local.robot_streams()`,
beside onboarding's `local.hosts()`.

## The runtime-optional provider seam

`solus-api` must not depend on `livebench` (the package arrow points the other way). The session
routes therefore load providers through `solus_api.livebench.sessions.load_local()` — a runtime
`find_spec("livebench")` + import of `livebench.local`, stored on `app.state.bench_local`:

- Installed (dev topology — API runs on the user's machine): honest probes
  (`available_simulators()` never imports mujoco; `list_devices()` keys identity by USB serial
  with `/dev/serial/by-id` resolution) and lazy provider factories.
- Absent (a cloud API image): `GET /bench/sources` reports `runner.available=false`; session
  starts refuse with `503 source_unavailable`. Nothing is faked.

Device exceptions (`DeviceNotFoundError`, `AmbiguousDeviceError`) are defined API-side in
`sessions.py` and imported BY livebench, so the router catches them without any livebench import.

## Session ownership & lifecycle

`SessionManager` (`solus_api/livebench/sessions.py`, on `app.state.bench_sessions`): in-memory,
project-keyed (BenchEventRing posture — lifecycle, not durable history; no migration). Start
reserves the cap slot synchronously, opens the connection (blocking ctors off-loop), installs the
tap (closing over the ctx-derived project id — §7 tenant binding), subscribes (starts the pump),
and retains the last window summary. Stop is idempotent `aclose()` (pump cancelled, partial
window flushed, subprocesses/ports closed). App-lifespan shutdown closes every session.

**The session service (SOLUSDEV-330 P1).** The session routes and SOL's `bench.*` tools start,
list, read and stop sessions through one service, `livebench/bench_session_service.py`, which
sits between them and the manager; a session's checks, owner, roots, raw devices and model-call
counts are still read from the manager (docs/api/bench-sessions.md). Recording a run
(`POST /bench/runs`, `bench.record`) goes through `livebench/runs/run_recording_service.py`
instead (docs/api/bench-runs.md, "Recording").

```
  POST/GET /bench/sessions…        bench.start_session / stop / list
            │                                   │
            └──────────────┬────────────────────┘
                           ▼
        bench_session_service: subject → attach rule → restart check → open
                           │                       (local.listen_restarts, fails closed)
                           ▼
        SessionManager.start(subject=, device_refs=, started_via=, only_parts=, evaluate=True)
                           │
                           ▼
        hardware/local_runtime opener (prepare_session(only_refs=)) / provider factories
```

- _The subject model._ Every session states what it listens to (`BenchSubject`: `robot`,
  `parts`, `part`, `recording`, `scene`, `device`), with a root (a robot, a lone part, or none)
  and, for picked parts, the subset it ingests. The manager keeps, per session, the device refs
  it opened, the picked-part filter, each resolved part's root, its unresolved raw devices and its
  owner, and answers `holders`, `widen`, `owner_of`, `roots_of` and `raw_device_owners` from them.
- _Attach against the serial owner._ A board is opened by one session. When the caller's own
  active session already holds every brain a start needs, the service widens that session
  instead of opening (a partial overlap opens only the missing brains and widens the holders).
  Only the caller's sessions are holders: a brain another member's session holds is refused by
  the machine-wide serial owner (`device_busy`), never attached to or reopened.
- _The restart check._ Before any open, the service asks the runner whether opening each ref
  restarts its board; an error, a missing method or an unaskable path counts as restarting, and a
  restart needs the caller's consent (`allow_restart`, or an approved card for SOL).
- The onboarding paths (confirm-and-connect, a bound suggestion) still call the shared opener and
  `SessionManager.start` themselves, stating `started_via="hardware"`.

**Hardware sessions open through one opener (SOLUSDEV-326).** The bench route's `robot` and
`hardware` providers, the confirm-and-connect coordinator (`hardware/connections.py`) and the
session a bound suggestion starts all call `hardware/local_runtime.py`. `plan_session` does the
host check and reads the config and its brains; `prepare_session` builds the private per-brain
driver documents off-loop, with no database; `SessionOpener.open` runs inside `start`. Each brain
this host reaches opens its own `LiveConnection`. With two or more, a `BrainsConnection` merges
them into the one session's connection: one tap and batch callback fed by every brain, the best
brain's link status (one brain down is not the robot down), merged device facts, and one close.
The brains it could not open are listed on the session's `device.unreachable`. The cap counts
the robot once.

**The window evaluator (SOLUSDEV-321 P2-T3).**

- _Who gets one._ Every session the service starts has one `WindowEvaluator`
  (`solus_api/livebench/findings/window_evaluator.py`; SOLUSDEV-330 P1). Each resolved part is
  judged against its root: the session's declared root (a robot, or a part bound on its own,
  which is its own root), else the part's robot, else the part itself, looked up once per part.
  A sim session with parts of two robots judges each against its own. Its owner is the member who
  started the session or bound the robot.
- _How it is built._ The manager's `evaluator_factory` builds it. `main.py` wires the factory with
  the plumbing's own telemetry buffer, the one shared envelope cache, the live-signal rules and
  the event ring.
- _When it runs._ It starts as the last step of a successful start, after the opener resolved and
  the connection subscribed; a session with no declared root starts it at its first resolved
  part. The session's close cancels it, then waits for it no longer than
  `EVALUATOR_STOP_SECONDS`.
- _Why it has its own clock._ It is a wall-clock ticker of its own, not part of the pump: a silent
  device closes no window, so only a ticker notices.
- _What it reads._ It reads the entity buffer by event time, from the channels the session's tap
  saw resolve, starting where the session first saw each one.
- _What it does with it._ It judges one-second event-time windows and raises findings through the
  graph in one transaction per tick. A tick that fails is logged, and the next one runs.

**Link counters (SOLUSDEV-330 P2).** Each session keeps one `LinkStats`
(`livebench/session_link_stats.py`) and presents it as `BenchSessionOut.links`
(docs/api/bench-sessions.md §7):

- _Where a packet is counted._ The session's tap (`_tap_for`) counts every packet the session
  admits, after `TelemetryPlumbing.ingest` returns, so it knows whether the packet resolved to
  an entity. A packet the session does not admit is not counted.
- _What a source is._ For a packet that resolved to an entity, the element of the session's
  `device_refs` that equals the packet's `device_id` or is its prefix followed by `/`; when none
  matches, the `device_id` itself. One row per source: packets, a rate over five whole 1 s
  buckets on the monotonic clock, `seq` gaps as drops and repeats as out of order, the
  wall-clock `last_at`, `connected` or `stale` (3 s), the carrier, and `resolved`.
- _A packet that resolved to nothing is counted apart_, in a row of its own `device_id`
  (`resolved` false, no `device_ref`, no carrier but `sim` on a sim session), with its own `seq`
  state. So a board's row counts only what resolved, and an unresolved device id has a row of its
  own that, on a real session, only the session's owner reads. A `device_id` that is also a
  resolved source's name has no unresolved row; its packets stay in `counts.unresolved`.
- _The bounds._ Device input is untrusted: per session at most 64 sources and 256 device ids
  keep state for the packets that resolved, and as many again, apart, for those that did not;
  nothing grows with what a board sends. At most 16 rows are returned: the busiest resolved
  sources, then the busiest unresolved ids in the room left, busiest first. A non-owner of a real
  session is shown only resolved rows (`bench_subjects.present_session`). P3 fills the rest of
  each row: clock, delay, resets and wraps from the session's clock, brain names where a session
  is presented (docs/api/bench-sessions.md §7, §14).

**The part-view projection (SOLUSDEV-330 P2).** `livebench/bench_part_views.py:part_views`
answers `GET /bench/part-views` (docs/api/bench-sessions.md §13): a bounded, read-only projection
of the hardware graph for one viewer. One statement selects the part rows (the Hardware page's
rule, run on the server), one more reads their owners; channels and bounds come from the parts'
configs and envelopes in one load; status comes from the viewer's visible sessions (their
`part_ids` and checks), the robot's connection and the viewer's own machine's device memory;
sub-assemblies come from `livebench/bench_subassembly.py:subassemblies_of`. It runs under the
route's read scope, makes no connector call, and is the bench's one status source.

**The bench's data path (SOLUSDEV-330 P2).** The bench screen reads each kind of data once, never
per window:

```
  renderer (features/bench)                                API (packages/api)
  ───────────────────────────────────────────────────────  ──────────────────────────────────────
  useActiveBenchSessions ── every 5 s ───────────────────▶ GET /bench/sessions   (sessions + links)
  useBenchChecks ────────── per live session, per poll ──▶ GET /bench/sessions/{id}/checks
  useBenchPartViews ─────── once; again on a session or ─▶ GET /bench/part-views (one read for the
                            add/take-off/stop change            add menu, the picker and the windows)
  useBenchRealtime ──────── one WebSocket per session ───▶ WS  /ws/v1/bench/sessions/{id}
        │   (REST fallback while a socket is not ready:     GET /bench/device-recent, 16 ids/call)
        ▼
  benchSampleRing (one client ring) ──▶ useBenchSeries ──▶ windows (no window reads anything itself)
```

**The capture seam (P3).** The plumbing's `capture_sink` takes one `IngestedPacket` (`project_id`,
`session_id`, the packet on the session's time axis, `producer_at`, the resolved `entity_id`,
`source`), called inside `ingest` after resolution and placement and before the buffers; the
capture decides per packet who may record it (docs/api/bench-runs.md "Per viewer"). A resolve
that fails records nothing.

**The session time axis (P3).** A real session places the packets of a producer with no wall
clock on its own time axis (docs/api/bench-sessions.md §14, docs/contracts/telemetry-packet.md
§3). The session's tap does it, in this order:

```
  transport → driver → [part routing] → pump → tap: 1 arrival stamp (the wall clock, advanced by
                                                    the monotonic clock between host steps)
                                                  2 admit, remember an unknown device
                                                  3 SessionClocks.place: hold | place | as sent
                                                  4 ingest(offset): resolve → placed packet
                                                       → capture sink → buffers
                                                  5 link counters, observer, part notes
                                            ← the tap returns what the window aggregators see
```

## Topology honesty (the anticipated evolution)

"Backend starts local processes" is only coherent while the API process runs on the user's
machine — true today (`localhost:8000` dev topology). In cloud deployment the runner belongs on
the customer machine (companion territory; the ARQ worker is the wrong lane — no bridge access).
The seam is cut for that swap: the routes and the LiveConnection/tap contracts stay; only the
host of `livebench.local` + the pump moves. Recorded here so the migration is a decision, not an
archaeology dig.

## Approved hardware lifecycle extension (SOLUSDEV-251/253)

A saved connection owner may be a robot, controller or gateway part. The additive real-mode
hardware provider selects its entity UUID; legacy robot provider remains an adapter. Resolve the
project-scoped owner CONFIG and its referenced component configs before constructing the existing
driver input. Drivers retain current Channel/PacketSource/LiveConnection contracts. Saving or
reviewed configuration changes commit before connection starts; a failed start leaves saved IDs
available for retry. A session ID/ping is not evidence of receiving actual packets.

One runner-owned machine-wide endpoint lease covers probes, raw serial, sessions and reconnect.
Reserve it before any open; active sessions keep ownership, enumeration does not open their port,
and cross-project contention reports generic busy state. Release on cooperative cancellation,
failed start, stop and shutdown. Overall probing has a deadline; HTTP cancellation alone cannot
safely release a port while its worker still uses it. Reconnect re-resolves identity and opens
inside retry/error handling. Serial-less/duplicate-device observation choices expire after
attachment generation changes; an old path is never identity or durable consent.

Enumeration remains independent of selected-device interrogation. OS watchers where supported
or bounded polling while Hardware is open publish early observations and invalidate vanished
attachments. Typed busy, permission, ambiguous, missing-runner, unsupported and disconnected
errors remain distinguishable. Old project/account/generation results cannot start a session.

Desktop MAIN is the only writer of the approved private hardware source/hint file. The local
reader resolves authenticated project/account source refs, verifies picker authority/canonical
path/digest and treats changed content as a revised proposal. Shared configuration and model
context receive portable references/verified values, never private paths. A cloud process has no
local reader; `repo_root` in a remote request is not permission to open arbitrary files. See
[local-state.md](../contracts/local-state.md), [hardware routes](../api/hardware.md) and
[hardware architecture](hardware-onboarding.md). Local I/O never moves to cloud ARQ or the
companion MCP telemetry channel as an incidental scheduling fix.

## External host telemetry (SOLUSDEV-262)

An external controller may own the serial connection and POST copies of completed observations
through the same authenticated ingest route as the direct simulator adapter. It creates no Solus
serial session. The bounded recent-device discovery route lets the UI merge these feeds with
active session identities. Device discovery is project-scoped, based on server receipt time and
expires when publishing stops. Packet resolution, units and unresolved state retain their existing
meaning. This adds no control channel or authentication bypass.
