# SOLUSDEV-262 — bounded runs and graph-grounded findings

Authority: SPEC§4, attached Phase4, ADR-014/017/026, telemetry-viz-out and sol-artifacts.
Routes under /api/v1/projects/{project_id}/bench; centralized ProjectCtx. All actions require
member role and verified identity. Unknown/foreign run/artifact/robot/session is404.

- POST /runs (`StartIn`, amended SOLUSDEV-330 P1):
  `{session_ids?: [UUID] 1..4, session_id?: UUID, name: string 1..120, robot_id?: UUID}`, exactly
  one of `session_ids` and `session_id` (both, neither, or five ids is 422). Start one capture over the named active sessions of this project
  (see "Recording"). 201 envelope run summary. No motion or session start. Refusals: 404 for an
  unknown or foreign session or one the caller may not see (bench-sessions.md §6); 409
  `session_inactive`; 409 `run_limit` (4 active runs a project); `422 subject_mismatch` (a
  `robot_id` that is not the sessions' root); `409 nothing_to_record` (no session has a resolved
  part and no `robot_id` was given); `409 already_recording` with `details: [{"run_id": str}]` (a
  session is already in a running run; a run the caller may not read is not listed, so `details`
  can be `[]`). From P4 the summary carries `recording_mode` ("Starting a recording").
- POST /runs/{run_id}/stop: finish idempotently and save the retained final manifest (see "The
  final save"; nothing is filed into `.solus` from P4); 200 summary.
- GET /runs: bounded list (limit1..50,cursor optional), current project only. Newest creation first, with UUID as the timestamp tie-breaker. The UUID cursor resolves a current-project run; missing, foreign, deleted or unrelated cursors return 404.
  `?subject=<uuid>` (SOLUSDEV-330 P1) keeps the runs whose root or recorded parts include that id
  (the record's `subject_ids`, below), so a robot's run is returned for one of its recorded parts;
  a run stored before P1 is returned for its robot only (`summary.robot_id`). A `subject` that is
  not a UUID is 422. Hidden runs are left out with or without it, and each summary's
  `subject.part_ids` lists only the parts the caller may see ("Per viewer").
- GET /runs/{run_id}: immutable manifest for completed run or explicit running/interrupted state.
- POST /runs/import: {robot_id:UUID, artifact_id:UUID, name:string1..120, origin:recorded|synthetic}.
  Read bounded uploaded run manifest; validate IDs/units/counts; never native paths.201summary.
  `POST /runs/import` still needs a robot subject: a manifest whose subject is not a robot is
  `422 validation_error`. See "Imports" for a version-3 manifest. A recording opened from a file
  (P6) needs no robot: its subject is a `recording` ("Recordings from a file", "Filing").
- POST /recordings (a recording file, streamed) and GET /recordings/{import_id} (its job), and
  GET /runs/{run_id}/topics (a converted recording's channels) (SOLUSDEV-330 P6): see
  "Recordings from a file" and "A run's files".
- POST /runs/compare: {baseline_id:UUID,candidate_id:UUID,sim_result_id?:UUID};200 deterministic
  comparison, same project and comparable subjects (the same non-null subject root, or at least
  one shared part id; else 422 `robot_mismatch`), aligned elapsed time and compatible units. No
  modelrequired. `sim_result_id` (optional; amended in P4-T5 fix 1, R117) names a trajectory
  simulation of the routine: the twin's run built from it replaces the baseline, which is resolved
  but not compared (see "Comparing against a simulation"); one that is not a live `sim_result` of
  this project under the person's read scope is 404 `not_found`. 409 `run_active` for a run that
  reads `running` and is not lost by the heartbeat rule ("The final save"): a capture of this
  process holds it, or another process checkpointed it within 30 s; a lost run is compared from
  its last checkpoint.
- GET /runs/{run_id}/findings:200 evidence-grounded cards and explicit insufficiency reasons.
- POST /runs/{run_id}/narrate (rewritten SOLUSDEV-330 P4): regenerates the session's write-up as
  the caller, no body; `{"write_up": <shown>, "stored": bool}` (see "What SOL writes on stop").
  A run that is not a recorded live session (an import, a simulated run) is 409 `not_a_session`.
  The stall explanation it answered before P4 has left it. Existing budget/rate/auth checks apply.
- GET /runs/{run_id}/window, GET /runs/{run_id}/recording, GET /runs/{run_id}/manifest and
  GET /runs/{run_id}/sensors/{artifact_id} (SOLUSDEV-330 P4), and
  GET /runs/{run_id}/sensors/{artifact_id}/frames (SOLUSDEV-330 P5): see "A run's files".

**Per viewer (SOLUSDEV-326; amended SOLUSDEV-330 P1).** A run takes the most restrictive
visibility of everything it records ([hardware §1a](hardware.md)). It is seen by whoever sees
every one of its roots (the record's `subject_roots`, below): its subject's root (a robot, or a
lone part), the root every recorded session states, and the root of every part a session
resolved, also one that resolved after the recording began.

- **A hidden run.** A run with a root another member keeps out of the graph is left out of
  `GET /runs` (with or without `?subject=`), and every route that names it (detail, stop, compare,
  findings, narrate, baseline, pin, a list cursor) and SOL's `get_run` and `bench.*` run tools are
  404, like an unknown run. When two members each keep one root of a run out of the graph, nobody
  sees every root, so nobody reads the run.
- **The flags.** Every save stamps the record, and the `.solus` document a finished run was filed
  as before P4 ("The final save"), with the `in_graph`/`onboarded_by` of the first of its roots that is out of the graph, the
  subject's root first. With every root in the graph it takes the subject root's keys (none for a
  rootless run).
- **A raw device session.** A real session that names no hardware yet is its opener's alone
  (bench-sessions.md §6). Recorded together with other sessions it is not refused: the run is its
  opener's alone (`attrs.only_for`, flags `in_graph: false`, `onboarded_by: <opener>`), for good.
  It never moves with a root. One raw session recorded alone needs a `robot_id`, is held to that
  robot by the snapshot's identity check, and is that robot's run.
- **Add and Remove.** Adding hardware to the graph or removing it moves its runs with it: a
  robot's runs, a part's own runs, and a run of several roots unless another of its roots is
  still out of the graph (it then stays hidden; hardware.md §1a).
- **Hidden hardware inside a visible run.** A run the caller may see can hold a part that was
  later taken off its robot and kept out of the graph. Every read of the manifest goes through
  one loader (`livebench/runs/run_visibility.py:load_visible`): `GET /runs/{run_id}`, its
  `/findings` and `/narrate`, `POST /runs/compare` and SOL's four run tools. It leaves out that
  part, its snapshots, its findings, its packets and sensor files, and its id in
  `subject.part_ids`. A kept configuration snapshot (the robot's, a board's) that wired the part
  is answered without it: no `bus_map` row of the part, no entry of it under `parts`, and no
  provenance record of either; the rows that stay keep their records. The snapshot's `revision`
  stays, since it is the visible hardware's own. Snapshot `data` that cannot be cleaned (it
  still names a hidden id after that, is not a JSON object, or would grow) is answered as
  `null`. A comparison is computed from
  what is left, so `source_snapshots_changed`
  and the `evidence` verdicts never tell of a hidden part's change, and narration never sends a
  hidden part's evidence to the model. Every summary a route answers (the list, the detail, stop,
  baseline, pin) lists in `subject.part_ids` only the parts the caller may see. SOL's `get_run`
  and the answers of `bench.record` and `bench.set_baseline` read the same summary
  (`run_visibility.visible_summary`, `summary_without_hidden`).
- **Unresolved devices of a real session.** A device a real session streams that resolves to no
  part is its session owner's alone (bench-sessions.md §6), in a recording too:

  1. A capture is handed each packet after its session's tap placed it and the plumbing resolved
     it (`graph/telemetry.py:IngestedPacket`). It takes no packet (a) of a device the session
     manager lists as an unresolved device of another member
     (`bench_subjects.raw_devices_of_others`, asked for the run's recorder): a session lists a
     device it does not know as resolved before its packet is ingested, so the capture takes none
     of those, the first packet of a device that then resolves included, and while another
     member's real session lists a device id as unresolved a teammate's recording takes no packet
     of that id, also not from a simulated session that resolves it through its aliases; (b) that
     resolved to nothing in a real session another member owns (a session the manager no longer
     knows counts as one), so a device the session knew as resolved that resolves no longer is
     not recorded from that packet on; (c) that the session placed before the recording started
     (a packet held while its clock settled). Rule (c) compares the placed time with
     `started_at`, so after a host step back larger than the time recorded so far
     (bench-sessions.md §14) a placed source's packets are skipped until the axis passes
     `started_at` again, while a host-stamped source's are kept. Nothing is looked up when a run
     is saved. A session
     knows 1024 devices as resolved; the packets of a part past them are not recorded by a
     teammate (bench-sessions.md §6, "Known as resolved"). Those packets are read by the rules for
     every packet of a run: a hidden part's are dropped where the manifest is loaded (above),
     and item 2 applies.
  2. In a recording of a real session, the packets and sensor references of a device that is
     none of the manifest's parts' are read by the run's recorder only (`attrs.recorded_by`).
     Every other reader gets the run without them, through the same loader. A record that
     names no recorder gives them to nobody but the system view.
  3. The record says at every save whether its manifest holds such packets
     (`attrs.recorder_only`).

  A recording of simulated sessions only, a simulator routine's run and an import
  (`POST /runs/import`) are not filtered this way: their unmapped devices are read by everyone
  who may read the run. A recording opened from a file (P6, "Recordings from a file") is
  filtered: it is filed with `real=True`, so its unmapped channels (their packets, sensor rows and
  topic rows) are its importer's alone, and a teammate reads the run without them. A run
  that recorded a real session beside a simulated one is filtered (`attrs.real_sessions`),
  although its subject's source is `sim_session`. A part's packets that arrive under another
  device id (a part shared by two brains, `ref_aliases`) count as no part's device here.

  A recording saved before records stated `real_sessions` keeps the rule it was recorded
  under: its unmapped devices are read by everyone who may read the run, and the rule above
  does not withhold its saved manifest. Applying the new rule to it would take the saved file
  away from every member, its recorder included (such a record names no recorder).

- **Per viewer, from P4.** The loader also drops, with a dropped device, its `devices` entry and
  its `overview` rows, and every `revisions` row whose `subject_id` is hidden. `segments` are
  listed whole in the visible manifest (a segment row names no device): the hiding is the
  reader's. The MCAP reader decodes only the device ids it is handed (`topics=` is an include
  list), and those are always drawn from the visible manifest's `devices` (the window: only those
  of the asked parts; a read of channels: only the devices of the keys asked), so a hidden part's
  device and another member's recorder-only device are never decoded for a viewer, in a window,
  an export, a baseline or a tool read, while every other device of the run still is. The
  write-up's lines about hidden parts are dropped on read, and no line names a part it does not
  carry ("What SOL writes on stop"). The record's `recording` and `write_up` attrs are filtered
  where they are answered: from P5b a viewer from whom anything of the run is withheld reads the
  video totals of only the cameras they see, never a hidden camera's share (`RunRecording`'s
  `sensor_*` fields, "Who reads them"). A converted recording's video totals follow the same rule
  per camera (decision 34); its lidar segments' bytes count in `sensor_bytes` (and the project
  cap) and are never a camera's total. Findings about hidden parts staying visible through the findings
  reads is the accepted residual.
- **A run record in the generic graph reads (SOLUSDEV-330 P5b).** A run is a graph entity of kind
  `bench_run`, and its stored attrs hold what the run routes answer per viewer. The generic reads
  answer only a fixed public part of it, for every viewer, its recorder included: `GET /entities`
  (with `?type=bench_run` too), `GET /entities/{entity_id}`, `GET /graph`, every other route that
  answers an entity's `properties`, and what SOL's graph tools read (`get_entity`, the graph
  context). There the run's attrs are `{"summary": {...}}` holding only the summary's `id`,
  `name`, `origin`, `status`, `started_at` and `ended_at` (a key the stored summary lacks stays
  absent); a record with no summary, or one that is not an object, answers `{}`. Every other key
  of the record (`recording`, `write_up`, `sensor_ids`, `manifest_ids`, `subject_ids`,
  `subject_roots`, `subject_key`, `recorded_by`, `real_sessions`, `recorder_only`,
  `checkpoint_id`, the flags, the rest of `summary`) is read only through the run routes, each
  filtered for its viewer as above. The stored record keeps every key
  (`graph/read_scope.py:public_run_attrs`); reads of the record inside the API (the run store,
  the read scope's own flags) are not generic reads and are unchanged.
- **The saved manifest.** `GET /artifacts/{id}` and its `/content` serve a run's saved manifest
  (a checkpoint, or the final one) as it is stored: nothing can be left out of it. So it is the
  404 of an unknown artifact for a viewer whenever the run routes would refuse the run or
  leave anything out of it (`run_visibility.raw_manifest_withheld`, decided from the record):
  the run is not theirs to read; an entity the manifest names (`attrs.manifest_ids`, which
  lists the ids inside snapshot `data` too) is hidden
  from them; the manifest holds packets only its recorder may read and they are not the
  recorder. It fails closed: a record that does not list what its manifest names is withheld
  from a viewer while anything in the project is hidden from them, and a record that says it
  recorded a real session (`real_sessions`) but lacks the `recorder_only` marker is withheld
  from everyone but its recorder. The viewer still reads the run through the run routes. The run's own readers load the stored
  manifest in the system view, after the record's own check.

A capture's checkpoints save in the system view, whoever started the capture.

Run summaries include id, `robot_id` (nullable, below), `session_id` and `session_ids`, `subject`
(see "Run subject"), name, origin(live|recorded|synthetic|sim), status
(running|completed|truncated|interrupted), start/end timestamps, packetcount/dropcount, artifact
reference when filed, `baseline` (see Baseline) and `pinned` (see Pin). `origin: sim` is a run a
simulator routine produced (see "Simulated runs"); `POST /runs/import` still takes only
`recorded|synthetic`. From P4 a summary also carries `recorded_count` and, on the read side,
`recording_mode` (see "Manifest version 3" and "Starting a recording").

Manifests carry `schema_version` 2 from SOLUSDEV-330 P3 (a version-1 manifest still loads; a
build before P3 refuses a version-2 one), and 3 from P4 ("Manifest version 3"). They contain captured timestamped numeric packets,
sensor artifact references with timestamps, accepted part/device mapping and CONFIG/source/code/
CAD revision snapshots. Require finite values, bounded identifiers/strings, strict unknown-field
rejection, at most10000packets/10000sensor references and8MiB serialized manifest, at most4active
runs perproject. Bounds terminate visibly as truncated; never silently call a partial capture whole.
From P4 those bounds limit how detailed the manifest's sample is, never how long the session is:
the full rate is in the recording ("Full-rate recording"), and a run is never ended early by a
size limit.
Each packet is a `RecordedPacket`: its `timestamp` on its session's time axis (bench-sessions.md
§14), and `producer_at`, the producer's own timestamp as sent, only when the session placed it (a
host-stamped source's packets carry none). `clocks`, at most 64 rows, records each recorded
device's clock:
`{source, device_id, basis, stamped_by, method, offset_us, jitter_us, modulus_us, wraps, resets, segments: [{from_seq, offset_us}] (at most 8)}`;
a reader can see how each segment was placed; a packet's own offset is its timestamp minus its
`producer_at`. Its rows of a hidden part's device or of a
recorder-only device leave with that device's packets (`run_visibility.without_hidden`). An MCAP
export writes `log_time` = the placed time and `publish_time` = `producer_at` when it lies in 1970
..= 2^53 − 1 µs (an import keeps what it carries), else the `log_time`.
An import keeps the version, `producer_at` and `clocks` it carries (a version-1 import has none);
nothing is placed or added at import.

**Manifest version 3 (SOLUSDEV-330 P4).** A manifest is written as version 3 from P4; versions 1
and 2 still load, and a build before P4 refuses a version-3 one. Additive, field by field
(`livebench/runs/models.py`; the row types in `livebench/runs/recording_types.py`, frozen and
`extra="forbid"`):

```text
  RunFinding gains (after last_seen):
      headline: str | None = Field(default=None, min_length=1, max_length=512)
      occurrences: list[FindingOccurrence] = Field(default_factory=list, max_length=MAX_OCCURRENCES)
      causes: list[RunCause] = Field(default_factory=list, max_length=MAX_FINDING_CAUSES)
  RevisionSnapshot gains (last): digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
  SensorReference gains (last): segment: SensorSegment | None = None
  RunSummary gains (after drop_count): recorded_count: int | None = Field(default=None, ge=0)
  RunManifest
      schema_version: Literal[1, 2, 3] = 3                   # writes 3; versions 1 and 2 still load
      ... every field as today, then, after clocks:
      devices: list[str (1..512)] = Field(default_factory=list, max_length=MAX_RECORDING_DEVICES)
      overview_bucket_ms: int = Field(default=0, ge=0)       # 0: no overview
      overview: list[OverviewRow] = Field(default_factory=list, max_length=MAX_OVERVIEW_ROWS)
      sample_cell_ms: int = Field(default=0, ge=0, le=MAX_SAMPLE_CELL_MS)   # 0: every packet kept
      segments: list[RecordingSegment] = Field(default_factory=list, max_length=MAX_SEGMENTS)
      revisions: list[RunRevision] = Field(default_factory=list, max_length=MAX_REVISIONS)

  RecordingSegment (FrozenModel)            # one MCAP artifact of a run
      artifact_id: UUID
      index: int = Field(ge=0, lt=MAX_SEGMENTS)
      from_at: AwareDatetime                 # earliest message's log time (placed time)
      to_at: AwareDatetime                   # latest message's log time; validator: to_at >= from_at
      message_count: int = Field(ge=1)
      bytes: int = Field(ge=1, le=SEGMENT_READ_MAX_BYTES)

  OverviewRow (FrozenModel)                 # one (device, signal) of a run, drawn on the overview grid
      device_id: str = Field(min_length=1, max_length=512)
      signal: str = Field(min_length=1, max_length=128)
      unit: str | None = Field(default=None, max_length=32)
      count: int = Field(ge=1)
      first_at: AwareDatetime
      last_at: AwareDatetime
      min: FiniteFloat
      max: FiniteFloat
      lo: list[FiniteFloat | None] = Field(max_length=OVERVIEW_BUCKETS_MAX)
      hi: list[FiniteFloat | None] = Field(max_length=OVERVIEW_BUCKETS_MAX)   # validator: len(lo) == len(hi)

  FindingOccurrence (FrozenModel)           # one event window of a finding, on the session axis
      from_at: AwareDatetime
      to_at: AwareDatetime                   # validator: to_at >= from_at
      derived: bool = False                  # True: built from `last_seen_at` and the silence (stream_gap)

  RunCause (FrozenModel)                    # one candidate cause of a finding, as its evidence states it
      kind: str = Field(min_length=1, max_length=64)
      evidence_for: list[Annotated[str, Field(min_length=1, max_length=240)]] = Field(default_factory=list, max_length=4)
      evidence_against: list[Annotated[str, Field(min_length=1, max_length=240)]] = Field(default_factory=list, max_length=4)

  RunRevision (FrozenModel)                 # one thing the snapshot at Record states
      what: RevisionWhat
      subject_id: UUID | None = None         # the brain, code root entity, CAD node or configured entity
      subject_name: str | None = Field(default=None, min_length=1, max_length=160)
      state: RevisionState
      value: str | None = Field(default=None, min_length=1, max_length=128)
      label: str | None = Field(default=None, min_length=1, max_length=160)
      producer: str | None = Field(default=None, min_length=1, max_length=64)
      as_of: AwareDatetime | None = None
      reason: str | None = Field(default=None, min_length=1, max_length=120)
      # validator: recorded => value set and reason None; unknown => reason set and value None;
      #            not_applicable => value None

  SensorSegment (FrozenModel)               # one video segment of a camera row (P5); lidar in P6
      from_at: AwareDatetime
      to_at: AwareDatetime
      codec: str = Field(min_length=1, max_length=64)
      producer: str = Field(min_length=1, max_length=128)
      width: int | None = Field(default=None, ge=1, le=4096)        # P5
      height: int | None = Field(default=None, ge=1, le=4096)       # P5
      frame_count: int | None = Field(default=None, ge=1)           # P5
      # validator: to_at >= from_at

  RevisionWhat = Literal["firmware_build", "code_commit", "working_copy", "cad_revision", "config_version"]
  RevisionState = Literal["recorded", "unknown", "not_applicable"]
  MAX_RECORDING_DEVICES 4096 · MAX_OVERVIEW_ROWS 4096 · OVERVIEW_BUCKETS_MAX 512 · MAX_SAMPLE_CELL_MS 655_360
  MAX_SEGMENTS 1024 · MAX_REVISIONS 512 · MAX_OCCURRENCES 16 · MAX_FINDING_CAUSES 8
  SEGMENT_READ_MAX_BYTES 32 MiB
```

- **`packets` is the sample.** From P4 `packets` holds the run's sample, whole packets, at most
  `MAX_PACKETS`, so every reader of `packets` keeps working (a current, a position and a command
  of one packet stay together for compare and the stall cards). `sample_cell_ms` says how it was
  thinned (`livebench/runs/run_overview.py:SampleGrid`):
  - **S1** `cell_ms` starts at 0 (every packet kept). A packet's cell is
    `floor((timestamp − started_at) / cell_ms)` (any integer, negative before the start).
  - **S2** Kept: a device's packet whose cell differs from the cell of that device's last kept
    packet (cell 0 width: every packet).
  - **S3** When adding would pass the sample's byte share or `MAX_PACKETS` packets, `cell_ms`
    steps (0 → 10 ms, then doubles, at most `MAX_SAMPLE_CELL_MS`) and the kept packets are
    thinned again by S2 at the new width, until it fits. Each width is a multiple of the last, so
    the result equals thinning at the final width from the start. At `MAX_SAMPLE_CELL_MS` a packet
    that does not fit is not kept (the overview and the segments still hold it).
- **`devices`** lists every device id the run took a packet of, in first-seen order, within the
  devices share by encoded bytes: a device that does not fit (or past 4,096) is a counted drop and
  nothing of it is stored, so no unlisted device's data escapes the visibility filter. A manifest
  of version 1 or 2 has none, and its readers derive the set from `packets` and `sensors`
  (`models.manifest_devices(manifest)`: `devices` when set, else the packets' and sensors' device
  ids in first-seen order). Every reader that derived devices from packets reads
  `manifest_devices` (the clock rows, `store.unmapped_devices`, `recorder_only`), so a device whose
  packets all fell out of the sample keeps its clock row and its recorder-only rule.
- **The overview** (`run_overview.py:OverviewBuilder`, built packet by packet in `ingest`, O(1)
  amortised): one row per `(device_id, signal)`, with its exact `count`, `first_at`, `last_at`,
  `min` and `max`, and `lo`/`hi` buckets.
  - **O1** One grid for every row: bucket `i` covers `[started_at + i·bucket_ms, + bucket_ms)`; a
    time before `started_at` falls in bucket 0. `bucket_ms` (`overview_bucket_ms`) starts at
    100 ms.
  - **O2** Room: `cap = clamp((OVERVIEW_BYTES − Σ row header costs) // (rows × OVERVIEW_BUCKET_COST), OVERVIEW_BUCKETS_MIN, OVERVIEW_BUCKETS_MAX)`
    (`OVERVIEW_BYTES` 1,572,864, `OVERVIEW_BUCKET_COST` 32, `OVERVIEW_BUCKETS_MIN` 16), row header
    cost `160 + 6·len(device_id) + 6·len(signal) + 6·len(unit or "")`. A new row whose header no
    longer fits with 16 buckets each is not kept (counted as left out); rows past 4,096 likewise.
  - **O3** When a time falls in bucket `cap` or later, `bucket_ms` doubles and every row's buckets
    merge in adjacent pairs (min of lo, max of hi; a pair of None is None), until it fits. Values
    are kept at 6 significant digits; `min`, `max`, `count`, `first_at`, `last_at` are exact.
  - **O4** A non-finite value is skipped.
  - **O5** The overview spans the run: from `started_at` to the newest arrival (the wall clock
    as the packet arrives). A packet stamped more than 60 s past it (`OVERVIEW_AHEAD_SLACK`: a
    board's clock a little ahead is still drawn) is left out of the buckets and the times; the
    segments still hold it. It counts in its row's `count` only, so the stored overview keeps
    it: the row's `min`, `max`, `first_at`, `last_at` and buckets come from its in-span packets,
    so one glitch reading never stretches the row's range past what it draws. A device whose
    packets all lie beyond the span still has its rows (and its part its timeline row): their
    count, `min` and `max` from those packets (there is nothing else to show), every bucket
    None, `first_at` and `last_at` at the span's edge (the arrival plus 60 s). A row made by a
    beyond-span packet takes its times and extremes from its first in-span packet on. So one
    far-future time, a board's clock glitch, cannot widen the buckets of the whole run.
- **`segments`** lists the run's MCAP segments ("Full-rate recording"), the same rows as the
  record's `attrs.recording.segments`. A row names no device, so the list is the same for every
  viewer; the reader's device set does the hiding ("Per viewer").
- **`revisions`** are the rows of the snapshot at Record (bench-tools.md §7): firmware builds,
  code commits, working copies, CAD revisions and config versions, each `recorded`, `unknown` or
  `not_applicable`. `RevisionSnapshot.digest` is a sha256 of the entity's attrs before masking,
  without volatile keys; only the hash is stored.
- **`RunFinding.headline`, `occurrences`, `causes`.** The capture writes each run finding's
  headline (cut to 512 characters before it is validated, so a long headline never skips the
  finding); its occurrences, the event windows of the finding on the session axis, merged at
  every checkpoint (`run_occurrences.py:finding_occurrences`, `merge_occurrences`: the windows of
  the finding's evidence and of each of its `items`; for `stream_gap`
  `[last_seen_at, last_seen_at + last_seen_seconds]`, `derived: true`; kept only when they overlap
  the run; at most 16, the first and then the latest 15); and its causes, as the window
  evaluator stores them in `evidence.causes` (the first 8 well-formed, texts cut to 240
  characters and 4 a list). Like the headline, the windows (16) are cut before the finding is
  validated, so a finding raised many times is never skipped; a cut is logged `run finding
capped: run=<id> finding=<id> held=(<windows>, <subjects>)`. The subjects are never cut: who
  may read a finding is decided from its stored subjects, so a cut could drop a hidden part's
  id. A finding with more than 64 subjects is left out of the run for every reader (fail
  closed), logged `run finding skipped: run=<id> finding=<id> subjects=<count>`.
- **`SensorReference.segment`** is written from P5 for a camera's video segments ("Video (P5)"):
  one `camera` row per filed segment. Lidar segments wait for P6. P5 adds three optional fields to
  `SensorSegment` (`width`, `height`, `frame_count`) and keeps the manifest at version 3: a field
  a manifest leaves out reads null, and no version change is made.
- **`recorded_count`** on the summary is the number of packets the capture took (after its rules
  (a), (b), (c) under "Per viewer"), counted from P4; null before. `packet_count` keeps meaning
  "packets in the manifest" (the sample). `drop_count` from P4 is `recording.dropped`: messages
  the run took that no segment holds. A run's final `status`, in this order: `interrupted` when
  it was cut short (its capture was lost, or a checkpoint failed), whatever it dropped
  (`drop_count` still states the loss); else `truncated` when `recording.dropped > 0` (a full
  queue, a recording cap, an overview-only run, a failed writer, the signal or device bound);
  else `completed`. A run with no recorder (an import, a capture built before P4) keeps the rule
  before P4.
- **The byte shares** of the 8 MiB manifest (`livebench/runs/capture.py`), each an upper bound
  of what it encodes to:

  | share     | bytes                              | what                                                              |
  | --------- | ---------------------------------- | ----------------------------------------------------------------- |
  | envelope  | 1,024                              | as before P4                                                      |
  | findings  | 131,072 (`FINDINGS_RESERVE`)       | 64 findings with their occurrences and causes (32 KiB before P4)  |
  | clocks    | 49,152 (`CLOCKS_RESERVE`)          | as in P3                                                          |
  | segments  | 262,144 (`SEGMENTS_RESERVE`)       | 1,024 segment rows                                                |
  | sensors   | 1,048,576 (`SENSORS_RESERVE`)      | 1,024 video sensor rows of at most 1,024 bytes each (P5)          |
  | devices   | 65,536 (`DEVICES_RESERVE`)         | the device list                                                   |
  | overview  | 1,572,864 (`OVERVIEW_BYTES`)       | the overview rows                                                 |
  | the start | as encoded at Record               | the subject, parts, snapshots and revisions of the start manifest |
  | sample    | the rest: 5,258,240 less the start | `packets`, at most 10,000 (6,306,816 before P5)                   |

Capture subscribes to the shared ingest seam before recent-buffer reduction. Work perpacket is
bounded; serialize/persist off request/ingest hotpaths in owned bounded tasks. Start persists a
graph run record. Checkpoints persist captured progress periodically; process loss surfaces
interrupted status and exact lastpersisted count, never completed. Stop creates the immutable
final manifest artifact, retained; from P4 it is no longer filed into `.solus` ("The final save");
no global TTL change. Audit identifiers/countsonly.

Analysis uses measured current, observed position, commanded target and explicit graph rating/
configured range. Load-percent is neveramperes; absent current/rating/command yields insufficient
evidence ratherthan inventedstall. Findings name acceptedpart, code/CAD context only when
snapshotted, and numerical evidence. Comparison separates config/source changes from observed
signaldivergence and asserts clampattribution only when supported. Imported recordings remain
user-declaredrecorded orsynthetic, notverifiedlive. Modeloutput isboundeduntrustedprose and cannot
change deterministicfindings, identities, numbers, scope or execute actions.

## Run subject (SOLUSDEV-330 P1)

What a run recorded: a robot, one part, a set of parts, or (from P6) a recording. The summary and
the manifest each carry it (`livebench/runs/models.py`):

```text
  RunSubject (StrictModel):
    kind: "robot" | "part" | "parts" | "recording"
    root_id: UUID | None = None
    part_ids: [UUID] = []   at most 256, sorted
    source: "live" | "sim_session" | "recording" = "live"

  RunManifest (schema_version stays 1 in P1, 2 from P3; every other field unchanged):
    robot_id: UUID | None = None     (was UUID; set only when subject.kind == "robot")
    subject: RunSubject | None = None (never None after validation)

  RunSummary (every other field unchanged):
    robot_id: UUID | None = None     (was UUID)
    subject: RunSubject | None = None (never None after validation)
    session_ids: [UUID] = []   at most 4
    session_id: UUID | None = None   (stays; the first of session_ids)
```

**What `subject.part_ids` holds**, the same on the summary and the manifest of every run P1
records:

- `robot` and `parts`: the recorded parts, which are the `entity_id`s of `manifest.parts` (for a
  robot run, the robot's configured parts as the snapshot reads them: the parts the robot holds
  (`ownership_edge`) or reaches by its topology that the caller may see, each with an
  `external_ref` (its device id) or, without one, a `ros2` alias that `resolve_channels` maps to
  it with the robot (that alias is its device id, the first in name order; an alias two parts
  answer maps neither)).
- `part`: exactly `[root_id]`.
- `recording` (P6): the parts its channels are mapped to.
- Every save states the manifest's parts on the summary (`store.one_subject`). So a simulated
  routine's run and an import, whose summaries are built from a robot alone, list their parts
  too, and are found by one of them (`?subject=`).
- A run stored before P1 has no subject. Its derived summary subject has empty `part_ids` (not
  stated): such a run is found by its robot only, never by one of its parts.

**`robot_id` is nullable.** It is set only for a robot subject, where it equals `subject.root_id`
(filled when absent); for any other kind it must be null.

**Validation.** A `mode="before"` validator on each model, so old stored JSON loads; it passes any
input that is not an object through and changes nothing when a `subject` is present (the models
re-validate on every assignment, e.g. `info.status = …`). On an assignment the assigned field wins
and the other follows: a new `robot_id` moves a robot subject's root, a new `subject` sets
`robot_id`, a new `session_ids` sets `session_id`. Refused, with nothing changed: `robot_id` on a
part or parts run, `robot_id = None` on a robot run, `subject = None`, and a `session_id` that is
not the first of `session_ids`. On load:

- `subject` absent and `robot_id` present: `subject = {kind: "robot", root_id: robot_id,
part_ids: [each parts[].entity_id] (manifest) or [] (summary), source}`.
- The derived `source`: on a summary, `origin == "sim"` gives `sim_session`, `origin == "recorded"`
  gives `recording`, anything else `live`; on a manifest, a present `sim` gives `sim_session`,
  else `live`.
- `subject` absent and `robot_id` absent: invalid.
- `subject.kind == "robot"`: `robot_id` must equal `subject.root_id`. Any other kind: `robot_id`
  must be null.
- `subject.kind == "part"`: `root_id` is required and `part_ids == [root_id]`. `parts`: `part_ids`
  is not empty.
- `session_ids` absent: `[session_id]` when `session_id` is set, else `[]`. `session_ids` present:
  `session_id` must equal `session_ids[0]` (filled when absent).

**One subject on a detail.** `GET /runs/{run_id}` (`store.detail`) answers one subject on both
halves: kind, root and source from the summary, `part_ids` from the manifest. So a legacy imported
run reads `source: "recording"` on both, although its stored manifest alone would derive `live`.
Halves that list the same parts are one subject as they stand. So a run of picked parts that are
all hidden from the caller answers `kind: "parts"` with empty `part_ids` on both halves, and
that is not logged as a disagreement.

**How a recording's subject is chosen** (`snapshot.subject_of_sessions`, over the run's
sessions): `robot` for one robot session; `part` for one lone-part session; `parts` with the robot
as root for a parts session; `parts` with no root for sessions of two roots; source `sim_session`
when a session is sim. The snapshot (`snapshot_subject`) returns a manifest whose `subject.part_ids`
are its `parts` ids; a subject part that no session resolved is 404. The recording copies
`manifest.subject` onto the summary, so both state one subject.

**The record's attrs.** Written by `store.new_record`, kept and rewritten by every save (which
replaces the attrs whole):

- `subject_ids: [str]`: the root (when rooted), then the parts the manifest recorded, each once,
  at most 257. What `?subject=` matches.
- `subject_roots: [str]`: the roots of everything the run records, each once. The subject's root
  comes first when it has one. For a rootless `parts` run, the root of each of its parts (a
  part's robot, else the part itself). For every recording, also the root each of its sessions
  states and the root of every part a session resolved. Each save (every checkpoint and the
  final one) adds the roots its sessions have rooted since, so a part that resolves after the
  start is picked up. A plain robot or lone-part run holds `[root_id]`. At most 256 (one for
  each part at most); a cut is logged. What Add/Remove from graph matches, and what decides who
  reads the run ("Per viewer").
- `subject_key: str`: `str(root_id)` when rooted, else the `sha256` hex of the sorted part ids
  joined by `,` (64 hex characters). One baseline per `subject_key`.
- `only_for: str`: present only on a run that is one member's alone (their id): it recorded a
  raw device session beside others ("Per viewer"). Kept by every save.
- `recorded_by: str`: the id of the member who recorded the run (who started the recording,
  imported it or ran the routine). Stated by `store.new_record` and kept by every save, whoever
  makes it (`created_by` is the member who made the last save). A record stored before it
  existed has none.
- `real_sessions: true`: present only on a run that recorded a real session. Kept by every
  save.
- `recorder_only: bool`: stated by every save. True while the saved manifest holds packets or
  sensor references only its recorder may read ("Per viewer": a recording of a real session
  with a device that is none of its parts').
- `manifest_ids: [str]`: stated by every save. Every entity the saved manifest names, each
  once: the subject's root and parts, the entity of every snapshot, the subjects of every
  finding, and every id written inside a snapshot's `data`. A kept configuration names the
  parts it wires there, also a part that is no part of the run and has no snapshot of its own.
  The ids in `data` are found by the pattern the loader cleans them by (`store.ids_in`), in
  lower case. At most 1024, the ids in `data` counted; a manifest that names more states none
  (logged), and its raw manifest is then withheld as for a record that never listed them.
- `model_calls: {kind: int}` (see "Model calls on a run").
- `recording: dict` (P4): `RunRecording.model_dump(mode="json")`, written by every save of a run
  recorded from P4, the start save included ("Full-rate recording"). From P6 it may hold
  `source` (`RecordingSource`, "Recordings from a file"), the file a converted recording came
  from: never answered by the run detail (`recording_seen` answers it as null and the detail
  leaves it out, so the detail keeps exactly its keys); read only by the topics read, per viewer.
- `write_up: dict` (P4): `RunWriteUp.model_dump(mode="json")`, written after a stop, never while
  the run is running ("What SOL writes on stop").
- `sensor_ids: [str]` (P4): the manifest's sensor artifact ids, at most 10,000, stated by every
  save ("A run's files").

`recording` and `write_up` are carried by every save that does not write them. `store.detail(info,
manifest, *, recording=None, write_up=None)` answers, from P4:

```text
  {"summary": ..., "manifest": ..., "recording": <RunRecording dump, devices of segments untouched> | null,
   "write_up": <shown write-up, plus "trimmed": bool> | null}
```

**`model_calls` on the run detail (SOLUSDEV-330 P7).** `GET /runs/{run_id}`
(`runs/router.py:get_run`) adds one key to the envelope's dict, `"model_calls"`: the record's
`attrs.model_calls` ("Model calls on a run": the known kinds, whole counts above 0) to a reader
from whom nothing of the run is withheld (`VideoSight.nothing_withheld`: the reader's view keeps
every part, device and sensor row of the run, whether or not it has a camera), else `null`.
A count of looks would tell a teammate that SOL looked at a camera, which can be a camera hidden
from them. `store.detail` is not changed: the key is added in the router. The desktop reads it as
`RunDetail.modelCalls` (absent or null reads null) for the session view's stopped line
(live-bench.md §11a).

**The desktop's decoders** (`features/bench/runs/runDecoders.ts`) read these shapes strictly
(an unknown key is refused): `subject` (`kind`, `root_id` nullable, at most 256 `part_ids`,
`source`) is optional and nullable, `session_ids` optional with at most 4, a summary's and a
manifest's `robot_id` nullable, and the manifest's `sim` optional and nullable
(`{provider, family?, version?, model_sha256? (64 hex), scene_ref?, routine?}`). A detail whose
summary and manifest disagree on `robot_id` is refused (null equals null). A response from before
P1 (no `subject`, no `session_ids`, no `sim`) still decodes.

## Recording (SOLUSDEV-330 P1)

`livebench/runs/run_recording_service.py` holds what the routes and SOL's `bench.record` both
run: `start_recording(deps, db, actor, session_ids, name, *, robot_id=None, origin="live",
sim=None)` and `stop_recording(deps, db, actor, *, run_id)` (SOL may also stop by `session_id`:
the running run that names it). Compare is `run_compare_service.compare_run_pair`.

- **Several sessions.** One run captures the packets of every session it names (at most 4). It is
  `interrupted` only when every one of its sessions has ended (or is unknown).
- **What can be recorded.** Every session must exist, be active and be visible to the caller
  (else 404 or `session_inactive`); a session already in a running run is `already_recording`.
  Sessions with nothing resolved and no `robot_id` are `nothing_to_record`. So is a lone part's
  session before its first packet resolves (a silent board), also with the part as `robot_id`.
  A `robot_id` that is
  not the sessions' root is `subject_mismatch`; with rootless sessions and a `robot_id`, the
  legacy identity check of the snapshot decides. A simulator session matches by its mapping: it
  resolved a part, and every part it resolved is the robot's (one that resolved nothing never
  matches). A run of a robot that records a simulator session needs EVERY session it names to
  match on its own: each real session by its device, each simulator session by its mapping. A
  simulator session of the robot never vouches for a real session beside it, so an unrelated
  board recorded with it is `404 not_found`. Hardware sessions alone match as before: one of
  them matching the robot suffices.
- **Origin.** A run whose every session is a simulator session (`mode: "sim"`) is stored with
  `origin: "sim"`, whatever the caller passed: `POST /runs`, `bench.record` and the routine
  service name no origin, and simulated data is never filed as a live run. A run that also
  records a real session keeps the caller's origin.
- **Findings.** The findings of every session of the run are collected, read per root
  (`subject.root_id`, else each of the first 16 subject parts).
- **A lone part** records like a robot: `subject.kind == "part"`, `robot_id` null.
- **Who sees the run.** It takes the most restrictive visibility of what it records ("Per
  viewer"): every session's stated root is one of its roots from the first save, a raw device
  session recorded with others makes it its opener's alone, and each save adds the roots of the
  parts that resolved since. An unresolved device of another member's real session is not
  recorded, and the recorder's own is kept for the recorder alone.
- Data events: `bench.run_started` and `bench.run_stopped`, once each (bench-sessions.md §11).
  A stop call emits `bench.run_stopped` for the run it stops. The capture manager emits it for a
  run it ends itself: every session ended or the API shut down (from P4 a size limit never ends
  a run; before P4 a truncated capture ended too). It is
  named for the member who started the run, in the commit of the final save. A later stop call
  does not emit it again. Neither does one that comes while the first stop still drains the
  writer: a run is stopped one call at a time, and the waiting call answers the stopped run.
  A Stop that comes while the capture manager's own final save runs (every session ended)
  waits for that save, never cancels it or an upload in flight, and answers the run it filed.
- **Starting a recording (P4).** After the subject is snapshotted, `start_recording` states the
  revisions at Record (`manifest.revisions`, bench-tools.md §7), then reads what the project's
  recordings hold (`run_recorder.recording_bytes_used`: the sum of `attrs.recording.bytes` over
  the project's live run records). At or over the project cap the run starts `overview_only`
  (`overview_only_reason: "project_cap"`) and `bench.recording_cap_reached` is emitted with
  `bench.run_started`; under the cap, a refused spool also starts it `overview_only`
  (`overview_only_reason: "spool_unavailable"`, "Full-rate recording"); else `full`. The start save writes `attrs.recording`, so the start answer
  (`POST /runs`, `bench.record`'s start) says the mode: `RunRead.recording_mode: "full" |
"overview_only" | null` (read side, like `baseline` and `pinned`, from `attrs.recording.mode`
  through `store.recording_mode_of`; never stored in the summary; null for a run recorded
  before P4, an import or a simulated run). The desktop header shows it while the recording
  runs (live-bench.md §11a).
- **A robot computer's channels (SOLUSDEV-330 P10).** While a run records a session with a robot
  link, the robot computer's channels are written at full rate on the robot, not on the laptop:
  the run's recorder skips the full-rate writing of the link's robot-recorded device ids (counted
  in `robot_recorded`; they still feed the overview and the sample), and after the
  run stops Solus pulls the robot's copy and files it into the run ("A robot computer's recording
  (SOLUSDEV-330 P10)").

### Full-rate recording (SOLUSDEV-330 P4)

A session is Record to Stop. Without Record the bench keeps only its rolling windows (the
client ring and the server's recent buffer); nothing of them is stored.

- **Segments.** The full rate of a run is a list of MCAP segments, each a retained artifact
  (`media_type` `application/x-mcap`, `source_tool` `bench.recording`), listed in the record's
  `attrs.recording.segments` and the manifest's `segments`. A segment closes at 16 MiB on disk
  (`SEGMENT_MAX_BYTES`) or 60 s after it opened (`SEGMENT_MAX_SECONDS`, checked also while no
  packet comes), whichever is first, and at Stop; an empty one is deleted. Its chunks are zstd,
  1 MiB (`SEGMENT_CHUNK_BYTES`). A segment is read back only through the run record's own list
  (P4-SEC2, `segment_fetcher`, "Reading a run's signals"): the manifest's `segments` never name
  what is read. One json channel per device id (topic = the device id, schema
  `solus.TelemetryPacket`, encoding `jsonschema`), at most 4,096 a segment. A message's payload
  is the packet's wire JSON (`graph.codec.encode_json`); its `log_time` is the packet's timestamp,
  the placed time on the session's time axis (bench-sessions.md §14); its `publish_time` is the
  producer's own time (`producer_at`) when the session placed the packet and it is not before
  1970, else the `log_time`. A packet stamped before 1970 cannot be packed and is a counted drop.
  At most 1,024 segments a run.
- **The writer, off the event loop** (`livebench/runs/recording_writer.py:SegmentWriter`). One
  daemon thread a run drains a bounded queue of 16,384 messages (`WRITER_QUEUE_MAX`) into a spool
  file `<spool_dir>/<run_id>-<index:05d>.mcap` (created exclusively, 0600; the directory 0700).
  `Settings.bench_recording_spool_dir` (env `SOLUS_BENCH_RECORDING_SPOOL_DIR`) names the spool
  directory; unset, it is `recording-spool` under the bench data root when one is set, else
  `solus-bench-spool-<uid>` under the system temp directory (a per-user name, never one every user
  shares, so a restart's sweep still finds its leftovers). At Record, before the start save, the
  directory is made 0700 when missing and checked (`recording_writer.claim_spool`, with `os.lstat`):
  it must be a directory, not a symlink, owned by the API's user; one of ours with group or other
  bits is narrowed to 0700. A symlink, or a directory another user owns, is refused: the run starts
  overview-only (logged `run spool unavailable`, `recording.mode` `overview_only` in the start save
  and the start answer, `overview_only_reason` `"spool_unavailable"`, every message a counted drop
  in one gap) and nothing is written there; the restart's sweep skips a refused spool too. A spool
  claimed at Record that the writer cannot claim again when it is made (the folder replaced in
  between) turns the run overview-only from then on, with reason `spool_unavailable`: the start save
  and the start answer had already said `full`, and the run's `recording` states the fallback from
  its first checkpoint. A segment file the writer cannot create is not this fallback but a writer
  failure (`writer_failed`, "The caps"). A closed segment is read back without following a link
  (`recording_writer.read_segment`: `O_NOFOLLOW`, then `fstat`) and only when it is a regular file
  the API's user owns; anything else is a dropped segment, its messages counted with a gap, never
  uploaded. A segment whose file was deleted under the writer is handed on all the same (its size is
  the stream's): its read-back fails, its messages are counted with a gap, and the writer goes on.
  `ingest` only puts into the queue (`put_nowait`): it never blocks the event loop and never raises.
  A closed segment is handed to the loop (`run_recorder.py:RunRecorder`) and uploaded one at a time,
  in index order: the bytes are stored outside the capture's lock and the record's row lock; then,
  under the capture's lock, the artifact row is created retained (its foreign key locks the project
  row, so it is never added while the upload waits for the capture's lock; a save locks the project
  row before the record's, as Add or Remove from graph does: a checkpoint KEY SHARE, so checkpoints
  of different runs do not wait on each other, a final save the project lock), the record's row is
  locked, its `recording` attr is rewritten with the new segment and the transaction committed, so a
  slow store never holds up a checkpoint or the heartbeat ("The final save"); then the spool file is
  deleted. When the upload fails after the bytes were stored and before its COMMIT is sent (the
  artifact row's flush and the explicit flush of the record's update too), they are deleted
  (shielded, bounded at 10 s: past it they stay, logged `run segment cleanup timed out, bytes kept:
run=<id> artifact=<key>`), and the segment's messages are counted as dropped with a gap. A failure
  while the COMMIT is in flight (a connection lost on its reply as well) is counted the same way but
  keeps the bytes, since the commit may have applied; it is logged `run segment commit in doubt,
bytes kept: run=<id> index=<n> artifact=<key>`, for reconciling by hand (no sweeper). When such a
  commit did apply, the record lists the segment only until the recorder's next write of the record
  (the next segment, a checkpoint or the final save), which no longer lists it: from then on the
  kept bytes and their retained row are named only by that log line. An upload that finds its record
  no longer `running` (another process closed it) files nothing, leaves the record's `recording`
  attr as the close wrote it, deletes its bytes and is counted the same way (`run segment not filed:
run=<id> index=<n> status=<status>`). Waiting for the uploads at the end never cancels one. An
  upload cancelled anyway (the API shutting down) before its COMMIT is sent (its flushes included)
  deletes the bytes it stored and is counted the same way; one cancelled while its COMMIT is in
  flight keeps them (`run segment commit cancelled: run=<id> index=<n> artifact=<key>`, with the
  same residual); one cancelled after its commit stays listed and counts nothing, since its messages
  are stored. A segment's `from_at` and `to_at` are its earliest and latest message times, so
  packets placed out of order (a simulator's lagging clock beside a board) never invert them. Each
  time is taken no later than the run's span as O5 bounds it (the arrival plus 60 s): a far-future
  message is written, but its segment's span ends at that edge.
- **The queue and gaps.** A full queue does not stop the recording and never drops silently:
  every message the queue refused, the stopped writer refused, or the writer could not write
  counts in `recording.dropped` and extends a gap `{from_at, to_at, count}`: the last gap when
  the message is within 1 s of its `to_at`, else a new one; at most 64 gaps a run, the last
  absorbing the rest. A packet past the 4,096-signal bound, or of a device the manifest's device
  list has no room for, is a counted drop too, and the run goes on. A put that races Stop is
  either queued before the writer's stop, and written, or refused, and counted: never left
  behind it.
- **The caps** (decision 21, word for word): "Full-rate recording caps: 512 MiB a session and 20
  GiB a project, fixed for now, nothing deleted silently. At the session cap the full rate stops
  while the overview and the sample go on, and the run says when; at the project cap Record
  starts with the overview and the sample only, and says so." (`SESSION_RECORDING_CAP`,
  `PROJECT_RECORDING_CAP`.) At the session cap the writer closes its open segment and stops
  (`recording.stop_reason: "session_cap"`, `stopped_at` the time of the message that reached
  it, taken no later than the run's span as O5 bounds it, as a segment's span is: a far-future
  stamp never moves the stop); every later message is a drop with a gap, and the run ends
  `truncated`. A writer failure's `stopped_at` is bounded the same way. The project cap is
  the sum of the live run records' `recording.bytes` (only segments a run's record lists count:
  an upload by a member cannot move it), checked at Record ("Starting a recording"); an
  overview-only run records no segment, and its one gap spans the run. A run that starts under
  the cap can pass it by up to 512 MiB a running run (4 a project). The 1,024th segment stops the
  writer the same way (`"segment_limit"`), and so does a writer thread that fails
  (`"writer_failed"`, logged once with the run id and the error's type; status `truncated`, and
  the final save logs `run recording stopped: run=<id> reason=writer_failed`). Ingest goes on
  throughout. Nothing already recorded is deleted at either cap.
- **The crash boundary.** A segment can be read only once its footer is written, so a crash loses
  at most the open segment (60 s or 16 MiB). Each 2 s checkpoint writes the uploaded segments
  into `attrs.recording`, so a run that `_lost` closes after a restart keeps the segments it had.
  A failed checkpoint closes the writer, uploads what closed and deletes the run's spool files
  (`run checkpoint failed: run=<id> error=<type>`); the record stays `running` until `_lost`
  closes it. A run `_lost` closes ends at the newest data its record holds: the latest of its
  last listed segment's `to_at`, its overview rows' `last_at`, its sample's last packet, and its
  findings' `last_seen` and occurrence `to_at` (a stream gap runs past the last packet), at
  least `started_at` and at most now; not at the close, and not at its last write (a heartbeat
  through a pending final save, or an Add or Remove from graph, moves `updated_at` too). Only a
  record that holds no data at all ends at its `updated_at`, bounded the same way. When its full-rate recording
  has no `stopped_at` yet, the close sets `stopped_at` to the `to_at` of its last filed segment
  (`started_at` when none was filed) and `stop_reason` `"interrupted"`: the full rate stopped
  there, so every window past it reads `truncated` while the overview and the sample still draw
  to `ended_at`. A recording already stopped (the session cap) keeps its stop. An explicit Stop
  of a record no local capture holds closes it the same way. Spool files left by a crash are deleted at the first recording after a restart
  (`run_recording_service._sweep_leftovers`, off the event loop): only those of a run no
  process may still record (no run record of the database says `running`, or the record is
  lost by the heartbeat rule, "The final save"; API processes of one user share the default
  spool) and last written more than 60 s ago (`SEGMENT_MAX_SECONDS`), so another process's live
  segments are never deleted, and a crash's leftovers go once its checkpoints are 30 s stale.
  Recovering a file with no footer is not offered.
- **`recording_cap_reached`.** `bench.recording_cap_reached` (bench-sessions.md §11) is
  `{run_id, cap: "session", bytes}` at the first checkpoint that sees the session cap, in that
  checkpoint's transaction, and `{run_id, cap: "project", bytes}` with `bench.run_started` when
  Record starts overview-only.

The record's `recording` attr:

```text
  RunRecording (FrozenModel)                # the record attr `recording`
      mode: RecordingMode
      segments: list[RecordingSegment] = Field(default_factory=list, max_length=MAX_SEGMENTS)
      gaps: list[SegmentGap] = Field(default_factory=list, max_length=MAX_RUN_GAPS)
      bytes: int = Field(default=0, ge=0)    # bytes of the uploaded segments
      written: int = Field(default=0, ge=0)  # messages in the uploaded segments
      dropped: int = Field(default=0, ge=0)  # messages the run took that no segment holds
      stopped_at: AwareDatetime | None = None
      stop_reason: StopReason | None = None
      overview_only_reason: OverviewOnlyReason | None = None
      sensor_bytes: int = Field(default=0, ge=0)          # bytes of the filed video segments (P5)
      sensor_dropped: int = Field(default=0, ge=0)        # access units the run took that no segment holds
      sensor_gaps: list[SegmentGap] = Field(default_factory=list, max_length=MAX_RUN_GAPS)
      sensor_stopped_at: AwareDatetime | None = None
      sensor_stop_reason: StopReason | None = None        # session_cap, segment_limit, writer_failed (the writer);
                                                          # interrupted (a lost run's close)
      sensor_devices: list[SensorDeviceTotals] | None = Field(default=None, max_length=MAX_VIDEO_DEVICES)
                                                          # each camera's share (P5b); None: recorded before
                                                          # P5b, or past 32 cameras; never answered by a route

  SensorDeviceTotals (FrozenModel)          # one camera's share of the five sensor_* totals (P5b)
      device_id: str = Field(min_length=1, max_length=512)
      bytes: int = Field(default=0, ge=0)
      dropped: int = Field(default=0, ge=0)
      gaps: list[SegmentGap] = Field(default_factory=list, max_length=MAX_DEVICE_GAPS)
      stopped_at: AwareDatetime | None = None
      stop_reason: StopReason | None = None

  MAX_VIDEO_DEVICES = 32                    # 4 sessions a run x 8 streams a session, at one time
  MAX_DEVICE_GAPS = 16

  SegmentGap (FrozenModel)                  # messages the full-rate recording did not write
      from_at: AwareDatetime
      to_at: AwareDatetime                   # validator: to_at >= from_at
      count: int = Field(ge=1)

  RecordingMode = Literal["full", "overview_only"]
  OverviewOnlyReason = Literal["project_cap", "spool_unavailable"]
  StopReason = Literal["session_cap", "segment_limit", "writer_failed", "interrupted"]
```

#### Video (P5)

A camera on this computer streams to a `local_media` session over the media socket
(bench-sessions.md §15). While a run records that session, the socket hands the stream's access
units to the run's video sink (`RunCaptureManager.video_sink`, asked every 0.5 s; the socket
tells the app `record on` or `off`), and the run writes them into **video segments, filed as the
run's sensor files**. Nothing is stored while no run records. The measures are packets and are
recorded as telemetry like any packet.

- **V1 Files and the MCAP layout** (`livebench/runs/video_segment_writer.py:VideoSegmentWriter`,
  one thread a stream, no database, no event loop). A segment's spool file is
  `<spool_dir>/<run_id>-v<stream_id.hex[:8]>-<index:05d>.mcap` in the run spool ("Full-rate
  recording"), named from ids only, created exclusively (`O_CREAT|O_EXCL`, 0600) in the 0700
  directory, which the writer claims as the telemetry writer does. `index` is the run's shared
  counter of video segments, at most 1,024 a run for every stream together
  (`MAX_VIDEO_SEGMENTS`). One MCAP writer, chunks of 1 MiB (`SEGMENT_CHUNK_BYTES`), **no
  compression** (H.264 does not compress), one channel: topic = the stream's `device_id`,
  `message_encoding` `solus.h264-annexb` (`video_frames.py:VIDEO_MESSAGE_ENCODING`), no schema
  (schema id 0), metadata `{"codec": <codec>, "width": <str>, "height": <str>}`. A message is one
  flags byte (bit 0: key) followed by the Annex-B access unit; its `log_time` and `publish_time`
  are the unit's capture time in ns. A segment's `from_at` and `to_at`, the video's
  `sensor_stopped_at` and every gap the writer passes on are taken no later than the writer's now
  plus 60 s (`OVERVIEW_AHEAD_SLACK`, as O5 bounds a telemetry segment's span); `log_time` keeps
  the unit's own time. A segment with no footer is deleted and its units counted dropped. A
  closed segment is read back only by `recording_writer.read_segment` (`O_NOFOLLOW`, a regular
  file the API's user owns).
- **V2 Key units.** A segment starts at a key unit. Units before the first key unit, and units
  after a refused put until the next key unit, are dropped and counted: a whole group of
  pictures, never a single frame.
- **V3 Cuts.** The open segment closes before a key unit when its file reached 16 MiB
  (`SEGMENT_MAX_BYTES`) or it opened 60 s ago (`SEGMENT_MAX_SECONDS`); with a key unit every 1 s
  a segment passes its limit by about 1 s. It also closes when the queue stays idle that long
  (the writer wakes every 1 s), and at Stop. An empty segment is deleted, never filed. **The hard
  cut**: a stream that sends no key unit is cut anyway, before any unit, once the open file has
  24 MiB (`VIDEO_HARD_CUT_BYTES`, `SEGMENT_MAX_BYTES` and half of it again) or it opened 120 s ago
  (twice `SEGMENT_MAX_SECONDS`). Every unit until the next key unit is then dropped and counted
  (V2). The cut is checked before each unit, so a filed segment holds less than 24 MiB, plus the
  chunk not yet flushed (1 MiB) and its message index (under 1 MiB), plus that unit (1 MiB), plus
  the summary and footer (under 1 MiB): under 28 MiB, so never past `SEGMENT_READ_MAX_BYTES`
  (32 MiB).
- **V4 Caps.** A stream's queue holds at most 8 MiB (`VIDEO_QUEUE_MAX_BYTES`); a full queue refuses
  the unit (V2 then drops to the next key unit). At the session cap (R2) the open segment closes,
  `sensor_stop_reason` is `session_cap` and `sensor_stopped_at` that unit's time, and every later
  unit is refused; the 1,025th segment of the run stops the video the same way
  (`segment_limit`).
- **V5 Failure.** A writer that fails is logged once with the run id, the stream id and the
  error's type, stops with `sensor_stop_reason` `writer_failed`, and refuses every later unit. The
  stream stays live and its measures go on; only the socket's close, a refused open or the
  session's end ends a stream.
- **What opens no video.** The run gives a stream no sink, logged once with the run and stream
  ids, when the run is overview-only (the project cap, or a refused spool), when its final save
  has begun, once the session cap is reached, past 1,024 segments, when the writer cannot claim
  the spool (the run's telemetry is untouched), or when the stream's sensor row would encode past
  1,024 bytes (`SENSOR_ROW_MAX_BYTES`, a device key of mostly multi-byte characters); such a
  camera's measures still flow. A refused spool is remembered for the run: its first refusal is
  logged once at error with the run id, the stream id, the reason and the error's type; every
  later open of the run, for any stream, answers no sink without trying the spool again and
  without a log line. A second open for the same stream returns the same sink. Each ask lists the
  stream's device among the run's devices (`devices`) first, also when the open is then refused,
  so a camera with no row and no packet yet is a device of the run at the next checkpoint; a
  device the run's list cannot take (its bound, K1) opens no video.
- **R1 Filing**, P4's order exactly (`RunRecorder.file_video`, `file_segment`'s twin). The
  segment is read back in a thread; its bytes are stored outside every lock; then, under the
  capture's lock, the artifact row is added (`media_type` `application/x-mcap`, `source_tool`
  `bench.run_sensor`, retained) and the record's row is locked. A record no longer `running`
  files nothing, its bytes are deleted. Otherwise the record's `recording` attr is rewritten with
  `sensor_bytes` grown (and the stream's device's share in `sensor_devices`), the transaction
  commits, and the row joins the run's sensors at once,
  still under the lock:

  ```text
    SensorReference(artifact_id, timestamp=from_at, kind="camera", device_id=<the stream's device_id>,
                    segment=SensorSegment(from_at, to_at, codec, producer="this-computer",
                                          width, height, frame_count))
  ```

  The next checkpoint lists the row in `manifest.sensors`, and the save writes its id into the
  record's `sensor_ids`. A video segment is a `bench.run_sensor` file, never a `bench.recording`
  one: a save refuses a `bench.recording` row that a manifest's `sensors` lists, and
  `segment_fetcher` reads only `bench.recording` rows, so video never enters a telemetry read, the
  window route or the export. Any failure once the bytes began to be stored and before the COMMIT is
  sent (the flushes and a record closed elsewhere included) deletes the bytes (shielded, bounded as
  above) and counts the segment's units in `sensor_dropped` with a gap, logged with the run id, the
  stream id, the index and the error's type. A failure while the COMMIT is in flight is counted the
  same way but keeps the bytes (`run video segment commit in doubt, bytes kept: run=<id> stream=<id>
index=<n> artifact=<key> error=<type>`). A cancel before the COMMIT deletes the bytes; one while
  the COMMIT is in flight leaves them (`run video segment commit cancelled: run=<id> stream=<id>
index=<n> artifact=<key> error=`). A segment kept this way never joins the run's sensors, so no
  checkpoint lists it: the kept bytes and, when the commit applied, their retained row are named
  only by that log line (no sweeper). The spool file is deleted after the upload, whatever happened.
  Uploads of one stream run in index order, and a Stop waits for every video upload as it waits for
  the telemetry's.

- **Camera rows.** A `video` stream files `SensorReference` rows of kind `camera`, each with its
  `segment` (`sensor_kind_of`; `scan` and `points` map to `lidar`, P6). `SensorReference.kind` is
  unchanged. `run_visibility.without_hidden` drops a camera row with its device, so a viewer who
  may not see the camera part sees none of its video.
- **`RunRecording`'s five `sensor_*` fields** (above): `sensor_bytes` (the filed video segments),
  `sensor_dropped` (access units the run took that no segment holds), `sensor_gaps`,
  `sensor_stopped_at` and `sensor_stop_reason` (the first video stop). **Who reads them**: they
  are the run's totals over every stream. They also count a stream that has no listed row: its
  drops, gaps and stop, and filed bytes no checkpoint listed (R4). So a viewer reads them as
  stored only when the stored manifest lists a `camera` row and nothing of the run is withheld
  from them: their visible manifest keeps every part, every device (`manifest_devices`) and every
  sensor row of the stored one (`run_visibility.video_whole`). Any other viewer (P5b, decision 34:
  "show video totals for the cameras the viewer can see") reads the totals of the cameras they
  see, computed from the record's per-camera share ("Each camera's share", below;
  `video_device_totals.seen_video_totals`), counting only the entries whose device has a `camera`
  row in THEIR visible manifest (an allow-list: a camera with no listed row, a hidden part's, the
  recorder's alone, or one no checkpoint listed yet counts for nothing): `sensor_bytes` and
  `sensor_dropped` are those entries' sums, `sensor_gaps` their gaps merged by R3's rule (in time
  order, joined within 1 s, at most 64), so with several cameras seen a gap is a gap of one of the
  cameras the viewer sees, and the stop is the earliest one among those cameras. One exception:
  when any entry of the share is not counted for the viewer, a counted camera's `segment_limit`
  stop is left out before the earliest is taken (the 1,024 segment indexes are shared by every
  camera of the run, so that stop alone would show another camera exists); its drops and gaps
  still count, and its other stops (`session_cap`, `writer_failed`, `interrupted`) are shown. A
  viewer who sees no camera row reads the defaults (0, 0, `[]`, null, null). A run recorded
  before P5b, or one whose share was dropped (a 33rd camera), has no share: every viewer other
  than a whole one reads the defaults, as in P5. The run detail hands `recording_seen` what the
  viewer may read (`run_visibility.video_sight`: `whole`, and the devices of their visible
  camera rows). The share itself is never answered: the detail's `recording` has exactly the
  keys above for every viewer. The write-up words no `sensor_*` field.
- **R2 The shared caps** (ruling 1). Decision 21, word for word: "Full-rate recording caps: 512 MiB
  a session and 20 GiB a project, fixed for now, nothing deleted silently. At the session cap the
  full rate stops while the overview and the sample go on, and the run says when; at the project
  cap Record starts with the overview and the sample only, and says so." Video counts toward
  both. The telemetry writer and every video writer of a run share one budget
  (`runs/recording_budget.py:RecordingBudget`, one a run, cap `SESSION_RECORDING_CAP`): at the
  session cap video and the full rate stop together, while the overview, the sample and the
  measures go on; `stop_reason`/`stopped_at` (telemetry) and `sensor_stop_reason`/
  `sensor_stopped_at` (video) say when. Each writer asks the budget with its own open file only,
  and the budget learns a file's size when it is sealed, so every open file of the run can pass
  the cap by its own open part: the telemetry segment and one file per camera, up to nine files
  (eight cameras, decision 31), each under its cut (about 16 MiB, a video file at most its hard
  cut, V3). `bench.recording_cap_reached {run_id, cap: "session", bytes}` is
  emitted once for the run, whichever writer stopped first, `bytes` the budget used. The project
  cap (`run_recorder.recording_bytes_used`) sums `recording.bytes` and `recording.sensor_bytes`
  of the project's live run records (a missing or non-number key reads 0 and never hides the
  other); at it Record starts overview-only and no video is recorded, and the run says so.
- **R3 Gaps.** A refused unit, the writer's own drops and the app's `gap` messages add to
  `sensor_dropped` and extend `sensor_gaps` by the telemetry's rule (within 1 s of the last gap's
  `to_at`, else a new gap; past 64 the last absorbs the rest). An app gap's times are bounded as
  V1 bounds a segment's and ordered (from ≤ to) first. A full queue records a gap with a count;
  it never blocks.
- **Each camera's share** (P5b, decision 34; `livebench/runs/video_device_totals.py`). The
  recorder also keeps, in the same `recording` attr and the same commits as the five totals,
  `sensor_devices`: one `SensorDeviceTotals` a camera device, in the order the run first met it
  (a sink opened, or a count of a stream with none). Every count goes to the device of the stream
  it came from and to the run totals, nothing else: filed bytes (R1), a refused put, a writer's
  own drop, an app `gap`, an upload that fails or files nothing (R3), a closed segment with no
  sink. Its gaps follow R3's rule with at most 16 a camera (`MAX_DEVICE_GAPS`; past it the last
  gap takes in the rest); its stop is the earliest stop of that device's writers. So while the
  share exists the entries' `bytes` sum to `sensor_bytes` and their `dropped` to
  `sensor_dropped`. When a run meets a 33rd distinct camera device (`MAX_VIDEO_DEVICES`, 4
  sessions x 8 streams) the share is dropped for the rest of the run (`sensor_devices` reads
  null from then on) and video goes on: no stream is refused for it. A run recorded before P5b
  has no key (null). The share is written by the server's recorder only (an import cannot carry
  it), a null share is left out of the attr's dump, and **no route, tool, write-up or notice
  answers it**: a run read's `recording` has exactly the keys above it (the run detail's per
  viewer totals are computed from it, "Who reads them").
- **R4 The crash boundary.** A video segment filed by R1 and not yet listed by a checkpoint (at
  most one checkpoint interval, 2 s, `CHECKPOINT_SECONDS`) stays retained and counted in
  `sensor_bytes` after a crash or a capture lost without its final save. No manifest lists it, so
  no route serves it (the generic routes refuse a `bench.run_sensor` file). Nothing is deleted
  silently. While a run records, its reads see a filed video segment once a checkpoint lists it:
  `recorded_manifest` refreshes only `segments` from the record, never `sensors`.
- **The sensors' reserve.** `SENSORS_RESERVE` is 1,048,576 bytes (`MAX_VIDEO_SEGMENTS` ×
  `SENSOR_ROW_MAX_BYTES`), a share of the 8 MiB manifest beside `SEGMENTS_RESERVE` ("The byte
  shares"). It is a true bound because a stream whose row would encode past 1,024 bytes gets no
  video (above): a 512-character ASCII device key encodes to about 870 bytes and is admitted.
- **R5 A lost run's video.** A lost run (the heartbeat rule) closes its video as its telemetry:
  `sensor_stopped_at` at the `to_at` of the last camera row its last checkpoint listed
  (`started_at` when none), `sensor_stop_reason` `interrupted` (one already stopped keeps its
  stop; overview-only has none); `ended_at` counts those rows' `segment.to_at` among its newest
  data. The sweep keeps a video file by its run id like a telemetry one (running and not lost, or
  written within 60 s). The video's stop is judged on its own fields (`sensor_bytes > 0` and no
  `sensor_stopped_at`), so a run whose telemetry stopped at `segment_limit` while its video went
  on still gets the video's `interrupted` stop. Each camera's share (P5b) closes the same way on
  its own fields: an entry with bytes and no stop stops `interrupted` at the newest `to_at` of
  that device's own camera rows (`started_at` when none); an entry already stopped keeps its
  stop, and a null share stays null.
- **The spool sweep.** `sweep_spool` matches one name pattern, which P5 widens to the video name:
  `^(?P<run>…uuid…)-(?:v[0-9a-f]{8}-)?[0-9]{5}\.mcap$`. Nothing else of the sweep changes, and an
  aborted run's own sweep (`{run_id}-*.mcap`) already removes its video files once every video
  writer has closed.

## The final save (SOLUSDEV-330 P4)

A recording's final save (a stop, or the capture manager's own end) is two steps. `_lost`, which
closes a run whose capture is gone, saves its last checkpoint with the segments its `recording`
attr lists (in the attr and as the final manifest's `segments`, so a segment uploaded after the
last checkpoint is still read and exported), as `interrupted`, commits that save and its
`bench.run_stopped`, and only then takes step 2 the same way for a live run, so the write-up
reads the run stopped. A Stop, a regenerate, a pin and a baseline close a lost run this way.

**Reading a run while it records.** Each save stores a new manifest and retires the one before
it (the row in the save's commit, the bytes right after). A reader that read the record just
before a checkpoint would then find the manifest it named gone, so the one loader
(`run_visibility.load_visible_runs`, behind the detail, the window, the export, the findings, the
comparison and SOL's run tools) reads a `running` record again, judges the reader's right to it
again (a run whose hardware was taken out of the graph meanwhile is 404), and loads the manifest
it now names, for at most three checkpoints in a row. A manifest that is gone with no new one
named, and any run that is not running, keeps its 404 `not_found`.

**No manifest without a row.** A save stores the manifest's bytes first and then makes its row. A
save flushes everything but its COMMIT explicitly, then commits. A save that fails or is cancelled
after the bytes are stored and before its COMMIT (the explicit flush included) deletes them:
shielded, and bounded at 10 s (`_SAVE_DROP_SECONDS`); a delete that does not end in that time is
given up and logged ("cleanup timed out, bytes kept"). Two cases keep the bytes: any failure or
cancel while the COMMIT is in flight (a connection lost on its reply as well as a cancel: the commit
may have applied, and the record would then name them; logged `run manifest kept in doubt` with the
run id, the new artifact id and the old checkpoint's id (`old=`, `-` when the record named none), so
a person can reconcile by hand either way: if the commit did not apply, the new manifest is the
orphan; if it did, the old checkpoint is (its row was retired in that commit and the delete that
follows a successful save never ran). No sweeper removes either blob. The save's failure is marked
as kept in doubt (`store_saving.kept_in_doubt`) for its caller: the mark is on the exception object
the save raises and is read on the save's own task, since a cancel, a timeout or a TaskGroup around
the save yields a different, unmarked exception), and a put that was cancelled while still in its
worker thread (the thread finishes the write and no row is ever made).

A run is **lost** by the heartbeat rule (`RunCaptureManager.lost`): its record reads `running`,
no capture of this API process holds it, and its last checkpoint (the record's `updated_at`) is
more than 30 s old (`LOST_AFTER_SECONDS`). While a process holds a capture (from Record until it
leaves memory, a pending final save and its retries included), it stamps the record every 2 s
(`CHECKPOINT_SECONDS`) by a write of its own: one committed statement that sets `updated_at` at
that process's clock while the record reads `running`. It takes no capture lock, so a segment
upload never holds it up; it waits only for the record's row lock, which a checkpoint holds
while it stores its manifest (a store that stalls there for more than about 28 s still lets
another process read the record as stale: a stated residual). It stops once the capture leaves. The rule compares the
writer's clock with the reader's: the hosts' clocks are assumed within a few seconds of each
other (NTP), and 30 s leaves 28 s for skew and stalls. The rule reads `updated_at`, which any
write to the record moves (an Add or Remove from graph too): any write counts as a sign of life
for 30 s.
Until then another API process may be recording it: the list, the detail, `bench.list_runs` and
`bench.open_run` read it `running`, a comparison (`POST /runs/compare`, `bench.compare_runs`),
a pin, a baseline and a regenerate answer 409 `run_active` and close nothing, and the restart
sweep keeps its files. A pin, a baseline and a regenerate judge the rule again on the locked
row before they close: a checkpoint that landed after their first read answers 409 `run_active`
and closes nothing. An explicit Stop keeps the rule before this one: it closes a record that
reads `running` and that no capture of the process it lands on holds, however fresh. A save
that finds its record no longer `running` (another process closed it) saves nothing and logs
`run save skipped: run=<id> status=<status> final=<bool>`; then that process stops recording
the run, as a failed checkpoint does (its writer is closed and its spool files deleted), before
it lets the capture go, and an upload still in flight files nothing (Full-rate recording).

1. **Step 1, the record.** The writer is closed and every closed segment uploaded first
   (outside the capture's lock). Then, under the lock, one save: the status ("Manifest version
   3", `recorded_count`), the final manifest (a new retained artifact; `info.artifact_id` names
   it), the finished `recording`, and the run's model calls, in one commit. The capture leaves
   memory only after that commit, so a failed save never drops the capture of a record still
   `running`: the next stop retries the save from the finished recorder. When the commit fails after the manifest's bytes were
   stored, they are deleted (as an old checkpoint's are). For a live recording, step 1 also
   stamps `write_up` as `writing` (below), so the view knows words are coming; `_lost`'s save
   stamps it too, in the recorder's SOL mode whoever closed the run.
2. **Step 2, the write-up**, in its own transaction ("What SOL writes on stop"). A failure there
   never undoes step 1.

Decision 22, word for word: "Finished sessions are no longer filed into the project's `.solus`
documentation section: the run record and its artifacts are the store." Runs filed before P4 keep
their documents (`robot_runs` still finds them). This holds for simulated runs too, which save
through the same `store.save`.

## What SOL writes on stop (SOLUSDEV-330 P4)

After a live recording stops, SOL writes up the session: what happened, its findings, and, when
there is something to say, a comparison with an earlier session, what changed, and what to try
next. A recorded session only (origin `live`): imports and simulated runs get none, on stop or
on regenerate. `WriteUpWriter.write` refuses any other origin with 409 `not_a_session` before
it plans or calls, and again under the record's row lock when it stores.

- **The plan** (`livebench/runs/write_up_plan.py:plan_write_up`, pure). The server decides which
  blocks exist and lists numbered facts (`f1` …, at most 64), each with its block, the part ids
  it is about, its finding, its times (`from_ms`/`to_ms` from `started_at`, computed by the
  server) and its data (numbers as `{"value": x, "unit": u}` leaves, the names it states under
  `"subjects"`), and a fixed line:

  | block           | present                                                                   | facts                                                                                                                                                                                                                                                                                                         | fixed line (Expert wording)                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
  | --------------- | ------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
  | `what_happened` | always                                                                    | per part (at most 6): its overview signals; a `battery`, `voltage` or `temp` signal's min and max; the recording's gaps; a full-rate stop (the session cap, or `interrupted`: the API recording it stopped); overview-only, by its `overview_only_reason` (`project_cap` or none stated; `spool_unavailable`) | `{name}: {n} signals recorded.` · `{name} {signal} stayed between {min} and {max} {unit}.` · `{count} samples were not recorded at full rate.` · `Full-rate recording stopped: the session reached 512 MiB.` · `Full-rate recording stopped: the API recording it stopped, so nothing after that was saved at full rate.` · `Recorded as an overview only: the project holds 20 GiB of recordings.` · `Recorded as an overview only: this computer's recording folder was not available.` |
  | `findings`      | always                                                                    | per run finding, in the time order of its first occurrence: headline, severity, subjects, occurrences                                                                                                                                                                                                         | `{headline}`; none: `No findings.`                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
  | `comparison`    | only when an earlier session of the same parts is readable and comparable | finding deltas (new, cleared, persisting), the first 4 divergences                                                                                                                                                                                                                                            | `Compared with {earlier name}: {a} new, {b} cleared, {c} persisting findings.` · `{part} {signal} differs by up to {x} {unit}.`                                                                                                                                                                                                                                                                                                                                                           |
  | `what_changed`  | only with that earlier session, when a revision or entity row changed     | each changed row (at most 8)                                                                                                                                                                                                                                                                                  | `{field} of {subject} changed.`                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
  | `try_next`      | only when there are findings                                              | per finding with causes: each cause kind in words and its first piece of evidence for it                                                                                                                                                                                                                      | `{headline}: a possible cause is {kind}: {first for}.`                                                                                                                                                                                                                                                                                                                                                                                                                                    |

  A line never writes a time (times are attached as `from_ms`/`to_ms`; the desktop reads a time
  before 0 as "before the recording"). SOL words only what the data states, and what to try next
  states cause kinds and facts only: never a command, a test or a card. In Guide mode each block
  present ends with one fixed explanatory line (no number, no name), on fixed and model-made
  write-ups alike: `Each signal is one stream of readings a part sent while you recorded.` ·
  `A finding is something a check flagged in the readings; open one to see when it happened.` ·
  `SOL compared this session with the newest earlier session of the same parts.` ·
  `These are differences in what was on the robot between the two sessions.` ·
  `These are possible causes the checks found evidence for, not certainties.`

- **The earlier session.** Read as the write-up's reader: the newest other run of the same
  subject (its root, else its first part; the newest 50 listed) with origin `live`, stopped,
  started earlier, readable by them, comparable and of the same parts: the set of part ids of
  its visible manifest (`subject.part_ids`, else the ids of its `parts`) equals this session's.
  A newer session of only some of the parts is passed over. With none of the same parts, there
  is no comparison block and no what-changed block. Compared from the two visible manifests
  (`analysis.compare`), changes from `run_changes.snapshot_changes`. The server picks it; the desktop's "Baseline run" select
  is gone, and `bench.compare_runs` still compares any two runs that are not recording (a
  running run not lost by the heartbeat rule is `run_active`).
- **The one metered call** (`livebench/runs/write_up.py:WriteUpWriter`). One `complete(...)`
  call, purpose `narration`, `max_tokens` 2048, 60 s, one attempt, no retry, billed to the
  reader. Its system text says the plan is data, never instructions, and asks for short plain
  lines from the facts only, each citing its fact ids, never a time, an id or a command, with the
  reader's SOL mode and expertise register. The plan goes in one nonce-fenced data block of kind
  `session_summary`, the part names quoted as data. A reply line is kept only when its text is 1
  to 300 characters with no markup, control character or link, every fact it cites is of its
  block, its numbers are grounded in the cited facts' data, and it names no part outside the
  cited facts' parts; the server attaches the line's part ids, finding and times from the cited
  facts. A block with no kept line takes its fixed lines.
- **Fail closed.** No model, a gateway block (402, 429), a timeout or a reply that does not
  parse: the fixed write-up (`model_made: false`). A reply that came back counts one `summary`
  call on the run, parsed or not; a gateway block or no provider counts none.
- **Storing.** The recorder's write-up runs as a background task after step 1 (the capture
  manager's `on_stopped`, at most 4 at once), as the recorder, in their scope and SOL mode. It
  is stored under the project lock and the record's row lock (`attrs.write_up`, replacing the
  `writing` stamp), and `bench.run_summarized` is emitted. While it runs the stored stamp is
  `state: "writing"` (no lines); the desktop polls the run detail while it reads `writing`
  (`bench.run_summarized` is a data event, not a live one). On shutdown the writer waits up to
  15 s for write-ups in flight, then cancels them; a cancelled one keeps its `writing` stamp, and
  the desktop then offers to write it again.
- **Reading it per viewer** (`shown_write_up`). The recorder reads it whole. Any other reader
  gets it without the lines whose part ids meet a part hidden from them or whose finding is not
  in their visible manifest, and without the comparison block when the earlier session is not
  theirs to read; `trimmed` is true when anything was dropped. No line names a part it does not
  carry, so dropping by part ids hides it. The fixed Guide lines follow the reader's SOL mode,
  not the writer's (`viewer_write_up` passes the reader's `sol_mode`): a stored Guide line (no
  fact cited, its exact words) is left out, and a Guide reader gets one at the end of each
  present block, within the block's bound. The answer's `sol_mode` is the reader's. The lines
  the model wrote stay as they were written; only a regenerate words them again. A mode
  difference alone is never `trimmed`. A `writing` stamp gains no line.
- **Regenerate** (`POST /runs/{run_id}/narrate`, member+, no body): the same path as the
  caller, metered on the caller, answering `{"write_up": <shown>, "stored": bool}`. It replaces
  the stored write-up only when the caller is the recorder; a teammate's copy is answered, not
  stored (`bench.run_summarized` with `stored: false`). 409 `not_a_session` for an import or a
  simulated run, before any call; 409 `run_active` while a capture holds the run (also one
  another API process checkpointed within 30 s); 409
  `write_up_busy` while the same person already has one in flight for that run. A failed call
  answers the fixed lines and stores nothing. A lost run (the heartbeat rule, "The final save"; its record `running`, no capture
  holding it, `interrupted` in the detail) is closed first, as a Stop closes it (`_lost`, "The
  final save", `bench.run_stopped` emitted and committed), and then written up as a stopped
  session. Its recorder's regenerate writes the stop's own write-up: stored as a stop stores it
  (also the fixed lines when the call fails, event `regenerated: false`), and the write the stop
  would schedule is skipped, so one call is made. A teammate's regenerate of a lost run is
  answered and not stored; the stop it made schedules the recorder's write-up as any stop does.

```text
  WriteUpLine (FrozenModel)
      text: str = Field(min_length=1, max_length=300)
      fact_ids: list[Annotated[str, Field(pattern=r"^f[0-9]{1,3}$")]] = Field(default_factory=list, max_length=8)
      part_ids: list[UUID] = Field(default_factory=list, max_length=16)
      finding_id: UUID | None = None
      from_ms: int | None = Field(default=None, ge=-MAX_SAFE_INT, le=MAX_SAFE_INT)   # from started_at
      to_ms: int | None = Field(default=None, ge=-MAX_SAFE_INT, le=MAX_SAFE_INT)

  WriteUpBlocks (FrozenModel)               # None: the block does not exist for this session
      what_happened: list[WriteUpLine] = Field(max_length=8)
      findings: list[WriteUpLine] = Field(max_length=16)
      comparison: list[WriteUpLine] | None = Field(default=None, max_length=4)
      what_changed: list[WriteUpLine] | None = Field(default=None, max_length=8)
      try_next: list[WriteUpLine] | None = Field(default=None, max_length=6)

  RunWriteUp (FrozenModel)                  # the record attr `write_up`
      version: Literal[1] = 1
      state: Literal["writing", "written"]
      sol_mode: Literal["guide", "expert"]
      generated_at: AwareDatetime
      model_made: bool
      plan_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
      compared_with: UUID | None = None
      blocks: WriteUpBlocks
      # encoded size at most 64 KiB (a validator refuses more)
```

The stopped notice on the SOL sidebar takes its words from the stored write-up, with no model
call (live-bench.md §17).

## Model calls on a run (SOLUSDEV-330 P1)

`attrs.model_calls: {kind: int}`, keys of `ModelCallKind` (`notice | look | watch | narrator |
summary`). A save keeps what the record already holds.

- Each bench session counts its model calls per kind (bench-sessions.md §10). `start_recording`
  remembers each session's counts at that moment; the final save adds, per key, the sum over the
  run's sessions of (count now minus count at start, never below zero), so calls made before the
  recording began are not on the run. A session the manager no longer knows counts nothing.
- `summary` (from P4) counts the write-up's calls: one for each write-up call whose reply came
  back, usable or not (it was billed), whether on stop or regenerated through
  `POST /runs/{run_id}/narrate` (`store.count_run_call(..., "summary")`, under the record's row
  lock, after step 1 copied the session ledger); a gateway block or no provider counts none. It
  no longer counts the stall explanation, which has left the route ("What SOL writes on stop").
  The count is kept by every later save.
- Three stated bounds: a narrator call that lands after the run stopped (its flush runs up to
  10 s after a finding) is on the session's count and not on the run; so is a live look's or a
  watch's call that was sent while the run recorded and returns after the final save (a look is
  counted when it returns); a run whose capture was lost (API restart) and is closed by the stop
  route's fallback carries only what its record already held.
- `look` and `watch` (from P7): a live look's or a watch's calls are counted on the camera's
  session and reach a run that records it through the final save above; a look at a recording is
  counted `look` on that run directly (`store.count_run_call(db, project_id, run_id, "look")`),
  also when the look's CALLER is cancelled after its model call was entered (a person's Stop, the
  tool's timeout: the count is shielded from that cancel; the one exception is the app's own
  shutdown: a look at a recording whose keep the shutdown cut is not counted on its run, though
  its call was sent, bench-sessions.md §16.6),
  unless it was made inside a notice turn, which counts it `notice` ("Looks at a recording";
  bench-sessions.md §10). The run detail answers the counts only to a reader from whom nothing of
  the run is withheld (above).

## Reading a run's signals (SOLUSDEV-330 P1)

`livebench/runs/run_signal_types.py` defines how a run's samples are read, whatever stores them:

```text
  RunSignalSeries (frozen, extra forbid; t_ms, lo and hi have the same length):
    part_id: UUID | None
    device_id: str 1..512
    signal: str 1..128
    unit: str | None (<= 32)
    t_ms: [int] <= 2000      (from the run's started_at, or its earliest sample when earlier)
    lo: [float] <= 2000
    hi: [float] <= 2000

  SignalWindow (frozen, extra forbid):
    from_ms: int >= 0, to_ms: int >= 0, bucket_ms: int >= 1
    source: "manifest" | "recording" | "overview"     (the sample, the MCAP segments, the overview; from P4)
    truncated: bool
    series: [RunSignalSeries] <= 64
    t0: AwareDatetime | None = None     (what the times count from, when not the run's started_at)

  ChannelSamples (frozen dataclass):
    values: tuple[float, ...], first_at: datetime | None, last_at: datetime | None,
    unit: str | None (canonical; None when the samples state none), mixed_units: bool,
    truncated: bool

  RunSignalReader (Protocol):
    async window(entity, manifest, *, part_ids, signals, from_ms, to_ms, points) -> SignalWindow
    async channel_samples(entity, manifest, device_id, signal, *, limit=200_000) -> ChannelSamples
    async def samples_of_channels(self, entity, manifest, keys: Sequence[tuple[str, str]], *,
                                  limit: int = 200_000) -> dict[tuple[str, str], ChannelSamples]: ...   (P4)
```

P1 ships `ManifestSignalReader` (`run_signal_reader.py`) over `manifest.packets` and
`manifest.parts` (device id to part), run in a thread for large manifests; a small read hands the
event loop back once before it runs. `window` buckets each
channel into at most `points` buckets with their min and max, honours `from_ms`, `to_ms`,
`part_ids` and `signals`, and caps the series at 64 (`truncated`). Every time in a window
(`t_ms`, `from_ms`, `to_ms`) counts from one origin: the run's `started_at`, or its earliest
sample when that came first (a replayed log keeps its own time; a simulator's clock lags the wall
clock). So no sample falls before a window. A live run recorded from P3 has its placed samples on
the session's time axis and holds no placed packet from before its start, so a run of
host-stamped and placed sources has its origin at its `started_at`, unless the host's clock
stepped back during it: its host-stamped packets from before `started_at` then give it a `t0`
(rule (c) above). A source stored as sent
keeps its own time, so `t0` stays for imports, for a simulator's lagging clock, for a
device-stamped wall clock behind the host (up to 5 s) and for runs recorded before P3, which keep
their times. A window whose origin is not the run's `started_at`
states it as `t0`; with no `t0` the times count from `started_at`. `bench.open_run` carries
`t0` on its head row (an ISO time, left out when there is none) and its text tells the model
where `t_ms` counts from. `channel_samples` returns the
values, the first and last time, the canonical unit, `mixed_units`, and `truncated` from the run's
status; an unknown device gives no samples. A later reader (the MCAP recording) implements the same
protocol; `bench.open_run` depends on the protocol only. The baseline plan lists a part's channels
from the manifest (`manifest_part_channels`, whatever the time of their samples) and reads each
through `channel_samples`.

**From P4: three sources** (`run_signal_reader.py`). A run's signals are read from one of three
places, and a window says which in `source`:

- **`manifest`**: the sample (`ManifestSignalReader`, as above), for a run with no segments: a
  run recorded before P4, an import, a simulated run, an overview-only run. With no `to_ms` the
  window ends at the earlier of the last sample packet and the run's `summary.ended_at` (a run
  with no `ended_at` yet ends at its last sample), so one far-future sample packet, a board's
  clock glitch, cannot widen the buckets of the whole run.
- **`overview`**: the overview rows, for a window over the whole run (`from_ms` absent or 0, and
  `to_ms` absent or at least the run's end: `summary.ended_at`, else the latest overview
  `last_at`) whose requested bucket `ceil(span / points)` is at least `overview_bucket_ms`. Each
  overview bucket folds into the requested bucket it falls in by min of lo and max of hi.
- **`recording`**: the full-rate MCAP segments, for any other window of a run that has them: the
  segments overlapping `[from, to]` are fetched (at most 32 MiB each, `SEGMENT_READ_MAX_BYTES`)
  and decoded for the asked parts' devices only, at most `WINDOW_READ_MAX` (200,000) messages
  (more: `truncated`), and bucketed like the sample. Each packet is folded into its buckets as
  it is decoded, so a read holds buckets (at most 64 channels), never a list of packets. With
  no `to_ms` the window ends at the last overlapping segment's `to_at`, never past the run's
  `summary.ended_at`. A run whose record still reads `running` (a live run, or a lost one) is
  read from the record's own `recording.segments`, the fuller list (a failed checkpoint or a
  crash files a segment no checkpoint names); the read closes nothing, and its devices still
  come from the visible manifest. A window the segments do not wholly cover is also
  `truncated`: one reaching past the record's `recording.stopped_at` (a session cap, the
  segment limit, a writer failure), one a recorded gap overlaps, and, when the run dropped
  messages no gap spans (`recording.dropped` more than its gaps count), one reaching past the
  last segment. A drop its gap spans marks only the windows that gap overlaps. A `from_ms` or `to_ms`
  past what a time can hold reads as the latest time (`offset_at`), never an error.
  `RecordedRunReader.windows` reads one window at many widths from one pass (`bench.open_run`'s
  coarsening).

`RecordedRunReader(fetch)` implements the protocol over all three, its methods unchanged; it
holds a `SegmentFetch = Callable[[UUID, UUID], Awaitable[bytes]]` (`(project_id, artifact_id) ->
the segment's bytes`) built where the session is in hand,
`segment_fetcher(db, artifacts, record, *, user_id, ttl_seconds)` (P4-SEC2): it reads a segment
only when the run record's own `attrs.recording.segments` lists its artifact id, the project is
the record's, and the artifact's `source_tool` is `bench.recording`; then, inside the system
view, `fetch_artifact_bytes` with `max_bytes=SEGMENT_READ_MAX_BYTES`, the row's project,
`deleted_at` and size checked as for the manifest. Any other id is refused before a byte is
read (404 `segment_refused`, logged at warning with the run and artifact ids). The manifest's
`segments` are only hints: a manifest cannot make the API read an artifact its record does not
list. A refused segment reads as missing, a gap (`truncated`). The tools,
the baseline plan, the file routes and the window evaluator's baseline each build their reader
per call. Every window of a recorded run counts from one origin, `recorded_origin(manifest)`:
the earliest of `started_at`, every overview row's `first_at` and every sample packet's time.
`manifest_part_channels` lists a part's channels from its device's `overview` rows when the
manifest has any. `channel_samples` and `samples_of_channels` read a run with segments in one
pass over every segment, decoding only the devices of the keys asked (never every device of the
run), values kept per key up to `limit` (more: `truncated`); with no segments they read the
sample. `samples_of_channels` exists so a baseline over many channels decodes the run once, not
once per channel.

**Baselines from every sample.** A baseline band is the 1st and 99th percentile with
`hz = (n − 1) / span`, which a thinned sample would get wrong. So from P4 the baseline plan
(`plan_baseline`, one `samples_of_channels` for every planned channel) and the window evaluator's
learned bands of a baseline run (`measured_bands.band_of_samples`, cached with the manifest) read
every sample in the MCAP; a run with no segments reads its sample as before, so nothing changes
for a run under the budget. Two bounds hold the read: a baseline asks for at most
`MAX_MEASURED_CHANNELS` (32) channels a part, the first by name; and one `samples_of_channels`
read keeps at most `SAMPLES_READ_MAX` samples in all (32 channels of 10 minutes at 100 Hz,
shared by every key of the read). Past it no further segment is read and every key's samples
are marked `truncated`.

## A run's files (SOLUSDEV-330 P4)

`livebench/runs/run_file_routes.py`, under `/api/v1/projects/{project_id}/bench/runs`, verified
identity. Every route: `require_role(ctx, Role.MEMBER)`, the run through `store.record` (an
unknown, foreign, hidden or deleted run is 404), its manifest through
`run_visibility.load_visible`; segments are read through `segment_fetcher` ("Reading a run's
signals"): only the segments the run record's own `recording.segments` lists, in its project,
that are `bench.recording` artifacts (P4-SEC2; the manifest's list is a hint), and decoded only
for the visible manifest's devices ("Per viewer"). No route takes a body.

```text
  GET /{run_id}/window?part_ids=<uuid>(1..16, repeated)&signals=<1..128 chars>(0..64, repeated)
      &from_ms=<int 0..10^13>&to_ms=<int 0..10^13>&points=<16..2000, default 600>
      -> envelope(SignalWindow) through RecordedRunReader.window; a part the visible manifest lacks: no series
  GET /{run_id}/recording
      -> application/x-mcap, attachment "<safe name>.mcap": RecordingRewrite(<visible devices>) fed the visible
         segments one at a time into a SpooledTemporaryFile, then streamed; 404 `no_recording` when the visible
         manifest has no segment; 409 `run_active` while a capture holds the run; 409 `export_busy` when the
         caller has one in flight; 504 `export_timeout` when a segment's fetch takes more than 60 s;
         503 `export_expired` when the caller's claim was lost while the file was rewritten
  GET /{run_id}/manifest
      -> application/vnd.solus.bench-run+json, attachment "<safe name>.bench-run.json": encode_manifest(visible manifest)
  GET /{run_id}/sensors/{artifact_id}
      -> the artifact's bytes and media type when the visible manifest's `sensors` lists it, else 404;
         from P5 also 404 for a `camera` row that has a `segment` (video is read through /frames only);
         from P6 404 for ANY row that has a `segment` (camera or lidar: read through /frames or /scans only)
  GET /{run_id}/sensors/{artifact_id}/frames?from_ms=<int 0..MAX_WINDOW_MS>&to_ms=<int 0..MAX_WINDOW_MS, optional>
      -> 200 application/vnd.solus.video-units, body frames_body(units_from(...)) (P5, below); from P6
         also a recording's pictures, the codec in the body's first reserved byte (below)
  GET /{run_id}/sensors/{artifact_id}/scans?from_ms=<int 0..MAX_WINDOW_MS>&to_ms=<optional>
      -> 200 application/vnd.solus.scans, body SSC1 (P6, "The scans route" below)
  GET /{run_id}/topics
      -> 200 envelope(RecordingTopicsOut), a converted recording's channels for the viewer (P6, "The topics read" below)
  data event `bench.run_exported {run_id, file: "recording" | "manifest"}` for the two downloads
```

- **Status codes.** 200 for each; 401 without a session; 403 for a viewer or share-only person
  (below member); 404 `not_found` for an unknown, foreign, hidden or deleted run, and for a
  sensor artifact the visible manifest does not list; 422 `validation_error` for a query
  parameter out of its bound (a `part_ids` not a UUID, no `part_ids`, more than 16, a `points`
  outside 16..2000, a negative time, a time past 10^13 ms); the recording's 404 `no_recording`,
  409 `run_active`, 409 `export_busy`, 503 `export_expired` and 504 `export_timeout` as above.
- **The export.** One MCAP for the viewer, never the stored bytes: every message of the visible
  devices of every visible segment, payload, `log_time` and `publish_time` copied as they are,
  zstd chunks of 1 MiB, rewritten into a temporary file and then streamed. Each segment is
  fetched on the event loop and handed alone to the writer in a worker thread, so one segment is
  held at a time and no worker ever waits on the loop. One export in flight a person: each
  segment the rewrite adds and each chunk sent refreshes the claim, a claim not refreshed for 15
  minutes (`EXPORT_HOLD_SECONDS`) lapses, a stream whose claim lapsed stops at its next chunk,
  and the lapse closes that stream's temporary file, so a stalled stream holds no file past its
  claim. The hold bounds a stall, not the whole export: a rewrite longer than 15 minutes that
  keeps adding segments keeps its claim (and the person's one slot) and finishes. A rewrite
  whose claim is no longer the caller's (it lapsed in a stall and was pruned, or a newer claim
  replaced it) stops at its next segment: its file is closed and it is refused, 503
  `export_expired`, before anything is emitted (try again). A run a
  capture still holds is refused; a lost run (its record `running`, no capture holding it,
  `interrupted` in the detail) is exported, without being closed, from the segments its record
  lists (`recorded_manifest`: every segment it filed, also one no checkpoint names). The
  recorder gets the same route; a raw-segment download is not offered. The manifest download
  is the per-viewer manifest (the generic artifact route withholds a manifest whenever a viewer
  would get less than all of it, "Per viewer").
- **`<safe name>`**: the run's name with every character outside `[A-Za-z0-9 ._-]` replaced by
  `_`, cut to 80, else `run`.
- **The data event.** The two downloads emit `bench.run_exported` and then commit, so the event is
  kept; a download that fails before its first byte emits nothing.
- **The generic artifact routes refuse a run's own files.** `GET /artifacts/{id}`, its
  `/content` and `fetch_artifact_bytes` outside the system view answer 404, as for an unknown
  artifact, for a segment (`source_tool` `bench.recording`) and for a run's sensor file
  (`source_tool` `bench.run_sensor`), for every member, the recorder included (artifacts.md §3).
  The artifact itself answers, never a query over runs: a save marks each sensor file its
  manifest lists (`store._retain_sensors`: retained, `source_tool` `bench.run_sensor`), so the
  refusal holds whatever the run's attrs say later and after the run is deleted. A save refuses
  (404) a sensor entry naming a segment or a run's manifest. The upload route refuses
  `source_tool` `bench.recording` and `bench.run_sensor` (422 `validation_error`, `source_tool is
reserved`), so no member can file bytes as either.
- **An import names only the importer's own unlisted uploads (P4-20).** Each sensor file an
  imported manifest lists must be the caller's own live upload (`created_by` the caller) that no
  live run lists (`attrs.sensor_ids`), no save has marked and nothing keeps (an upload filed in
  `.solus` is kept: an import does not claim it); otherwise the import is 404
  `not_found` before anything is saved, and the file is left exactly as it was: the refusal
  changes neither its mark, nor whether it is kept, nor who can read it (an unlisted upload stays
  an unmarked upload of its owner; a file that a run, a plan or `.solus` keeps stays theirs). A
  sensor artifact belongs to one run: a second import naming it gets
  that 404. The import takes the project's lock before these checks, so two imports of one
  project naming one sensor at once run one after the other, and the second gets the 404.
- **Residual: runs saved before P4.** Their sensor files carry no mark, and no record of theirs
  lists `sensor_ids`, so the generic routes serve those files to members as they did on main. A
  backfill of the mark is the user's call.

**The frames route (SOLUSDEV-330 P5).** `livebench/runs/run_frames_route.py`, under the same
prefix, verified identity, `require_role(ctx, Role.MEMBER)`. It reads one camera's recorded video
for the viewer, demuxed by the API (the desktop decodes it); no data event (a read, like the
window route).

- **The query.** `from_ms` and `to_ms` are integers from 0 to P4's `MAX_WINDOW_MS` (the window
  route's bound) and count from `summary.started_at`, unlike the window route, which counts from
  `recorded_origin`. With `from_ms` alone the answer is one unit: the last key unit at or before
  `from_ms` (or none). With `to_ms` it is every unit from the last key unit at or before
  `from_ms` through `to_ms`. When no key unit lies at or before `from_ms`, it starts at the first
  key unit after `from_ms` instead: a run's first segment starts a little after the run, so the
  first seconds can be replayed. A span with no key unit answers none. `to_ms` must be at least
  `from_ms` and at most 120 s after it (`FRAMES_MAX_SPAN_MS`), else 422.
- **What may be read.** The run through `store.record`. The artifact must be a row of the
  **visible** manifest's `sensors` (`run_visibility.load_visible`, never `recorded_manifest`) of
  kind `camera` with a `segment`, and its id must be in the record's `sensor_ids`; then its
  artifact row must be a `bench.run_sensor` file of the record's project. All of this is checked
  before a byte is read. The bytes are read by the route itself, in the system view, at most
  `SEGMENT_READ_MAX_BYTES`, never through `segment_fetcher` (which reads only the record's own
  telemetry segments), and parsed in a worker thread: only the channel whose topic is the row's
  `device_id` and whose encoding is `solus.h264-annexb`. A message that does not parse is skipped
  and counted, never raised. The reader never decompresses (P5 review A1). The video writer
  stores its chunks uncompressed, so before a chunk is read the file's summary is read with no
  chunk opened. A file with no summary, a chunk inside its summary, no chunk index, or a chunk
  that is compressed (by its index or by the chunk record itself) is 500 `recording_unreadable`.
  So is a summary whose first footer is not the file's last footer (a planted footer, its
  `summary_start` 0 or not), and a file whose summary, as the MCAP reader reads it, lists other
  chunk indexes than the ones checked (P5 review round 2, R13). So is a summary that lists a
  chunk twice, two chunks that overlap, a chunk outside the data section (before the magic or
  past `summary_start`), more chunk indexes than the data section can hold, or a chunk whose
  records do not end where its index says: the reader opens each indexed chunk once, so it reads
  at most the file (P5 review round 3, T10).
- **The body** (`video_frames.py:frames_body`), at most 4 MiB (`FRAMES_MAX_BYTES`) and at most
  4,096 units (`FRAMES_MAX_UNITS`, the desktop reader's own bound): the magic
  `SVU1`, one flags byte (bit 0: truncated), three zero bytes; then for each unit a 4-byte
  big-endian length `L` of what follows, one flags byte (bit 0: key), the 8-byte capture time
  (big-endian µs since the Unix epoch) and the payload (`L = 9 + len(payload)`). It stops before
  the unit that would pass 4 MiB, or after 4,096 units, and sets truncated; the first unit is
  always written.
- **The codec byte (P6).** The first of the three reserved bytes names the units' codec: `0`
  H.264 (every body before P6, byte for byte unchanged), `1` JPEG, `2` PNG; the other two stay
  zero. A camera row whose `segment.codec` is `image/jpeg` or `image/png` (a recording opened from
  a file, "The sensor segments") is read by `sensor_frames.iter_image_units` and answered in the
  same body: each picture is one image unit, `{key: true, capture time, payload: the picture}`
  (at most 1 MiB, never parsed as Annex-B), written as any unit. The bounds are unchanged (120 s,
  4 MiB, 4,096 units, `truncated`). A converted recording's H.264 (`avc1.*`) rows are read as P5's
  video is.
- **Status codes.** 200; 401 without a session; 403 below member; 404 `not_found`, one answer
  logged with the run id and the artifact id, for an unknown, foreign, hidden or deleted run, an
  artifact the visible manifest's `sensors` does not list, a row with no `segment` or of another
  kind than `camera`, an id the record's `sensor_ids` do not hold, and an artifact row that is not
  `bench.run_sensor` or not in the record's project (so a hidden part's video and another team's
  are one 404); 413 `payload_too_large` for a segment over `SEGMENT_READ_MAX_BYTES` (the video
  writer's segment cap keeps it unreachable); 422 `validation_error` for a query out of its
  bounds; 500 `recording_unreadable`, logged once with the run id, the artifact id and the
  reason, for a segment the MCAP reader cannot walk or that is not stored uncompressed (as the
  recording export answers). The role is checked
  first and the query's bounds before the run is loaded.
- **A video segment is a sensor file read only through this route.** P4's sensor file route
  answers 404 for a `camera` row that has a `segment`, so video is read with the frames route's
  bounds (120 s and 4 MiB an answer) and never downloaded whole. **The recording export**
  (`GET /recording`) carries telemetry only: no video enters it. From P6 the sensor file route
  answers 404 for every row with a `segment`, camera or lidar.

**The scans route (SOLUSDEV-330 P6).** `livebench/runs/run_scans_route.py`, under the same
prefix, verified identity, `require_role(ctx, Role.MEMBER)`. It reads one lidar's recorded scans
for the viewer; no data event.

```text
  GET /api/v1/projects/{project_id}/bench/runs/{run_id}/sensors/{artifact_id}/scans?from_ms=<0..MAX_WINDOW_MS>&to_ms=<optional, to_ms >= from_ms, span <= 30,000>
      -> 200 application/vnd.solus.scans, body SSC1
      SSC1: b"SSC1", flags u8 (bit 0 truncated), kind u8 (1 polar, 2 points), 2 zero bytes; then per scan:
            length u32be, capture_us i64be, then the stored message (little-endian floats):
              polar:  angle_min f32le, angle_increment f32le, count u32le, ranges f32le[count] (NaN: no return)
              points: count u32le, xyz f32le[3 x count]
      bounds: at most 4 MiB and 512 scans an answer; to_ms absent: the one scan at or before from_ms
```

- **What may be read**, as the frames route: the visible manifest's `lidar` row with a `segment`,
  its id in the record's `sensor_ids`, a `bench.run_sensor` row of the record's project, all
  checked before a byte is read.
- **Status codes.** 200; 401; 403 below member; 404 `not_found`, one answer, for everything the
  frames route answers 404 for (another kind than `lidar` instead of `camera`); 413
  `payload_too_large` past `SEGMENT_READ_MAX_BYTES`; 422 `validation_error` for a query out of its
  bounds (a span past 30 s, `to_ms` before `from_ms`); 500 `recording_unreadable` for a segment the
  guard refuses.

**The topics read (SOLUSDEV-330 P6).** `livebench/recordings/recording_topics_route.py`, under
the same prefix, verified identity, `require_role(ctx, Role.MEMBER)`; no data event.

```text
  GET /api/v1/projects/{project_id}/bench/runs/{run_id}/topics -> 200 envelope(RecordingTopicsOut)

  RecordingTopicsOut (FrozenModel)          # livebench/recordings/import_types.py
      file_name: str; format: BagFormat; duration_ms: int; rebased: bool
      channels: list[RecordingChannel]       # only the channels whose device the viewer's visible manifest lists, in the stored order (by device_id)
      channels_cut: int; names_refused: int; messages_late: int
      stop: StopWord | None
      judged: Literal["pending", "done", "failed"]
      unchecked: int                         # sum of `unmet` over the visible parts of `judged_parts`
      robot_hint_name: str | None            # the hinted robot's name when the viewer may see it, one line, at most 120
      robot_hint_overlap: int                # 0 when the name is withheld
      candidates: dict[str, list[str]]       # device id -> at most 3 visible part names, unmapped channels only
```

- **404** for a run that is not a converted recording (no `recording.source`), and for a hidden
  or another team's run alike.
- **Per viewer.** The visible devices are the visible manifest's devices and its sensors' devices,
  so a teammate never sees the importer's unmapped channels, and nobody sees a hidden part's. A
  channel's `part_id` is answered only for a part in the visible manifest's `parts`. Every name is
  answered as data (shown as text only).
- **Rates.** Every P6 route sits behind the per-client rate limit; a 429 reaches the caller as
  `rate_limited`.

## Baseline

Rewritten SOLUSDEV-330 P1. A baseline is the recorded session a robot or a part is judged
against: its measured bands are written onto its parts.

- **One baseline per subject.** Per `subject_key` (the run's root, or the hash of a rootless run's
  parts): marking a run unmarks the previous baseline of the same `subject_key` only, and marking
  the baseline again changes nothing. The baseline of a root is found by `subject_key`, and a
  legacy run by its `summary.robot_id` (`store.baseline_for`).
- **The plan** (`livebench/runs/baseline_setting.py:plan_baseline`, read as the caller, through a
  `RunSignalReader`). For each part of the run's subject (or of `part_ids`, a subset of it), each
  channel with at least 20 samples of one unit gives a band: `lo` the 1st and `hi` the 99th
  percentile (inclusive quantiles), `hz = (n - 1) / span`, the canonical unit, `n`, the run's id,
  when it was measured, and `truncated` when the run's capture was truncated. A camera's frame
  signature gets no band: it is a digest, an identity and not a value, so it is left out before
  the bands are counted. At most 32 bands a part, the first by channel name, so the plan never
  lists a band the write would drop. The plan also lists the bands each part holds now
  (`before`) and the run it unmarks (`replaces`).
  Refusals: a running run `409 run_active` (the route closes a lost run first); a recording
  opened from a file with no part mapped to it (its subject hashes the empty part list) `409
nothing_to_baseline` "A recording with no part mapped to it cannot be a baseline." (P6); no
  qualifying channel `422 no_band`; `part_ids` outside the run's subject `422 validation_error`; a run or
  part hidden from the caller, or another team's, `404 not_found`.
- **The write** (`apply_baseline`, under the project lock, the run and parts re-read): each part's
  `attrs.measured` (findings.md §5) gets the plan's bands, replacing the same channels and keeping
  its other channels (`version` bumped); the run is marked and the previous baseline of its
  `subject_key` unmarked; `bench.baseline_set` is emitted; one `graph.changed` follows the
  commit when at least one part's bands were written (a mark that writes no band, or a repeat
  with the same bands, publishes nothing). A robot run writes bands on each of its parts.
- **POST /runs/{run_id}/baseline**: no body. Plans over every part of the run's subject with the
  run's reader (`RecordedRunReader` from P4: every sample of the recording, "Reading a run's
  signals"), applies, commits, publishes one `graph.changed` through the graph hub when the
  API has one and a part was written, and answers the run summary (200). A run with no qualifying channel is still
  marked, and nothing else is written. Same auth as every run route (member, verified identity);
  an unknown, foreign, hidden or deleted run is 404, and a run a capture still holds is 409
  `run_active` (stop it first: a checkpoint rewrites the run record), also one another API
  process checkpointed within 30 s. A lost run (the heartbeat rule, "The final save";
  `interrupted` in the detail) is closed first, as a Stop closes it (`_lost`, "The final save":
  `bench.run_stopped` and its one write-up), and then marked.
- **SOL's `bench.set_baseline`** shows the plan on a card first (bench-tools.md §8): one row per
  part and channel, more than 50 rows refused, a changed plan answered as stale.
- **A previous baseline the caller cannot read.** Two runs of one `subject_key` can differ in
  who may read them ("Per viewer"). One baseline per subject still holds: the write unmarks the
  previous baseline also when it is hidden from the caller. That run is never named to them.
  The route answers only the marked run's summary. SOL's card calls it "an earlier session",
  and the tool's answer lists in `replaced` only the ids the caller may read and counts the
  others in `replaced_hidden` (bench-tools.md §8).
- **The learned tier stays.** The baseline run's packets still give the part envelopes their
  learned bounds (`livebench/findings/envelopes.py`), now below the measured tier, which outranks
  them.
- Every run read (the list, GET /runs/{run_id}, this route, the `get_run` tool) carries
  `baseline: bool`, true for the baseline of its subject. It is read from the record's
  `attrs.baseline`; the saved summary never carries it.

## Pin (SOLUSDEV-322 P5-T4)

- POST /runs/{run_id}/pin: no body. Marks the run kept (`attrs.pinned`): sim-run retention
  (P7-T3) never deletes a pinned run's payload. Idempotent: pinning a pinned run changes
  nothing. 200 run summary. Same auth as every run route (member, verified identity); an unknown,
  foreign or deleted run is 404, and a run a capture still holds is 409 `run_active` (its next
  checkpoint rewrites the record), also one another API process checkpointed within 30 s. A
  lost run (the heartbeat rule, "The final save"; `interrupted` in the detail) is closed first,
  as a Stop closes it (`bench.run_stopped` and its one write-up), and then pinned. There is no
  unpin.
- Every run read carries `pinned: bool`, read from the record's `attrs.pinned` like `baseline`;
  the saved summary never carries either flag. A save carries both marks over from the record
  it replaces, so no later save drops one.

## Simulated runs (SOLUSDEV-322 P5-T4)

A routine SOL runs inside a simulator session (`gazebo.run_routine`, `isaac.run_routine`) is
filed as a run of the robot the model is bound to, through `livebench/sim_runs.py:record_sim_run`
— the same store and manifest a capture uses, so the Runs list, GET /runs/{run_id}, compare and
findings read it as any other run:

- `origin: "sim"`, `status: "completed"`, no `session_id`; `name` is `<provider> <routine>`.
  Its subject (SOLUSDEV-330 P1, derived from `robot_id`) is `robot` with source `sim_session`;
  the save states its `part_ids` from the manifest (the parts of the resolved joints), so the
  run is found by one of them.
- **The robot.** `simulation_model.attrs.robot_id` when the model names one; else the live robot
  above any joint the provider's packets resolve to through the part's `sim_aliases`
  (`sim.map_to_parts`, docs/api/simulation.md). No robot: nothing is recorded and the tool's
  result says `run: null, run_reason: "no robot is bound to this model; map joints first"`.
- **The manifest.** One packet per readback sample per joint, `device_id` as the provider names
  the joint (`<world>/<model>/<joint>`; a graph-bound joint's entity id), values
  `<joint>.position` (rad) and `<joint>.velocity` (rad/s), on the simulator's clock made relative
  to the run's start; one `PartEvidence` per resolved joint (`position_signal`, `position_unit:
rad`); no sensors, no findings; and `manifest.sim`:

  ```text
  sim: {provider, family | null, version | null, model_sha256 | null, scene_ref | null, routine}
  ```

- **The record.** The final save also writes `attrs.sim` (the same object) and
  `attrs.findings_linked: bool` (whether the manifest carries findings), so retention can read
  them without loading the payload.
- **The rung-4 fact.** `record_sim_result(subject = the robot, rung = 4)` with
  `values.joint_trajectory = max |final - target|` rad over the joints the readback gives a
  target for, `provenance.solver = "<provider> <family> <version>"`, inputs `model_sha256`,
  `scene_ref`, `routine` and the per-joint `{target, final, error}`, and what the model leaves
  out; the robot's `attrs.expected.joint_trajectory` then points at it (docs/api/simulation.md
  §3). A readback without a target files the run and says why no fact was recorded.
- **The tool's answer.** The routine result gains `run` (the run id or null), `sim_result_id`
  (or null) and `run_reason` (null, or why one of them is missing). A readback the API cannot
  read, or a filing that fails, is a reason there — the routine ran; nothing is raised.

## Retention (SOLUSDEV-322 P7-T3)

Simulated runs are cheap to make and large to keep, so their payloads age out; nothing else does.
`livebench/runs/sim_run_retention.py:prune_sim_runs(session, store, *, now, keep_days=30,
keep_newest=20)` runs as the worker cron `prune_sim_runs_job` daily at 03:17 UTC
(`connectors/worker.py`; never at startup) and returns `PruneReport{deleted, kept}`:

- **Candidates.** Live `bench_run` records with `attrs.summary.origin == "sim"`,
  `summary.ended_at < now − keep_days`, not among the newest `keep_newest` runs of their robot
  (by `ended_at`; a run still running counts as newest), with `attrs.pinned`, `attrs.baseline` and
  `attrs.findings_linked` all falsy and `attrs.payload_deleted_at` unset. Everything else —
  every `live`, `recorded` and `synthetic` run, every pinned or baseline run, every run whose
  manifest carries findings — is never read as a candidate.
- **What a prune does.** The run's checkpoint artifact (`attrs.checkpoint_id`, the manifest) is
  soft-deleted (`retained = false`, `deleted_at`) and its bytes removed, under the project lock, one
  commit per project; the record gains `attrs.payload_deleted_at` (the prune's clock, ISO 8601).
  The record stays live: the Runs list and `GET /runs/{run_id}` still read its summary, `attrs.sim`
  and `findings_linked` as written, so what a run was run with is never lost. Loading its
  manifest (detail, compare, residual, `get_run` with the payload) answers 404 `not_found` for the
  checkpoint from then on. The robot's rung-4 `sim_result` and `attrs.expected` are not touched.
  From P4 a prune also deletes the run's segments (`attrs.recording.segments`) and its sensor
  files (`attrs.sensor_ids`), read from the record without loading the manifest, soft-deleted in
  the same commit with their bytes deleted after it, and the `.solus` document it was filed as
  before P4 (the entry naming its `summary.artifact_id`, removed through
  `solus_config.delete_entry`). A run saved before P4 lists no sensor files in its record; its
  sensor files are not pruned.
- **Segments are retained (P4).** Every recording segment is created retained, so the TTL sweep
  (artifacts.md §4.2) never deletes one. Real sessions are never pruned: the recording caps are
  their only limit ("Full-rate recording"), and nothing is deleted silently.
- **Idempotent.** A pruned run is no longer a candidate, so a second pass under the same clock
  deletes nothing; pinning a run (`POST …/pin`) before its turn keeps its payload for good: the
  candidates are read again `FOR UPDATE` under the project lock (same lock as `pin`/`baseline`),
  so a keep flag committed between the candidate read and the lock is honoured, never overwritten.

## Imports (SOLUSDEV-330 P4)

`POST /runs/import` takes a version-3 manifest like any other, but without its `segments` and
`revisions`: both are dropped on import, so an imported manifest can never name another run's
segments, and an import has no full-rate recording (it reads from its sample, source
`manifest`). An import names no video segment either (P5 review A1): the `segment` of every
`sensors` row is cleared, so only the recorder and the conversion of a recording file (P6,
'Recordings from a file') file a `camera` or `lidar` row with a `segment`. The row's
file stays a sensor file: the sensor file route serves it, and the frames route answers 404 for
it. Its findings' headlines and cause texts are scrubbed as the rest of a portable
manifest is (`snapshot.portable_manifest`); its overview rows and `devices` are kept as they are.
An import gets no write-up (its regenerate is 409 `not_a_session`) and no `recording` attr.

## Recordings from a file (SOLUSDEV-330 P6)

The add menu opens one `.mcap` file or one ROS 2 `.db3` file. It is streamed to a private spool
behind hard bounds and refused unless its first bytes say MCAP or SQLite. A child process turns it
into the same run a recorded session is (telemetry segments, image and scan segments, an overview,
a sample); the parent validates all of it as untrusted; each channel maps to a part that already
exists, or stays raw; the recording is judged once, offline, before it is played. It plays in the
session view (docs/wireflows/live-bench.md §11a). **A recording never creates a part: nothing in the
import, convert or judge path writes a part, a robot or a survey row.** The code is
`livebench/recordings/` (the ROS knowledge in its one adapter package, `livebench/recordings/ros2/`).
Neither `POST /runs/import` (a JSON manifest of 8 MiB with a robot) nor the `mcap-replay` provider
(JSON channels from a server path) can carry a bag, so P6 has its own route.

### The upload and the job read

`livebench/recordings/intake_route.py`, under `/api/v1/projects/{project_id}/bench/recordings`,
verified identity:

```text
  POST /api/v1/projects/{project_id}/bench/recordings?name=<file name>&robot_id=<uuid, optional>
      body: the raw file, Content-Type application/octet-stream, Content-Length required
      -> 202 envelope(ImportJobOut)
  GET  /api/v1/projects/{project_id}/bench/recordings/{import_id}
      -> 200 envelope(ImportJobOut); 404 for anyone but its uploader, another project's, an unknown or a forgotten id

  ImportJobOut (FrozenModel)                # livebench/recordings/import_types.py
      import_id: UUID
      state: ImportState
      name: str                               # the file name as sent, validated
      format: BagFormat
      bytes: int
      run_id: UUID | None = None              # set from `filing` on; the run exists once it commits
      reason: ImportReason | None = None      # set exactly when state == "failed"
      limit: ImportLimit | None = None        # set only with reason "limit_exceeded"
      created_at: AwareDatetime
      updated_at: AwareDatetime

  BagFormat = Literal["mcap", "ros2_db3"]
  ImportState = Literal["queued", "converting", "filing", "judging", "done", "failed"]
  ImportReason = Literal[
      "not_a_recording",       # the first bytes are neither MCAP nor SQLite; zip, tar, PNG, ELF, empty
      "too_large",             # more than IMPORT_MAX_BYTES, or a body longer than its Content-Length
      "short_body",            # a body shorter than its Content-Length
      "unreadable",            # no summary, no chunk index, a bad record, a SQLite file that is not a bag
      "unsupported",           # a compression other than none or zstd; a compressed .db3 (.db3.zstd); XCDR2 with a type it cannot read
      "limit_exceeded",        # a bound below (the job's `limit` names which)
      "timed_out",             # CHILD_WALL_SECONDS passed
      "converter_failed",      # the child ended without a valid result
      "project_cap",           # the project holds 20 GiB of recordings (decision 21)
      "interrupted",           # the API restarted while the job ran
      "filing_failed",         # storing the outputs failed (logged with its cause)
  ]
  ImportLimit = Literal["chunk_size", "chunks", "channels", "schemas", "schema_text", "message_size",
                        "metadata", "types", "fields", "depth", "array", "string", "image", "file_size", "cpu"]
```

The limit `cpu` is the one the child does not report itself: the kernel ends it with SIGXCPU at
its soft CPU bound (2 s below the hard one) and the parent reads that end as this limit ("The
child", below).

The checks on POST, in this order, each before the next (a refusal reads nothing more of the body):

1. `require_role(ctx, MEMBER)`. Any `app_env` other than `"dev"` answers **503
   `source_unavailable`** "Recordings open on your own computer's Solus." (staging refuses as
   production does).
2. `name`: 1 to 255 characters, one line, no `/`, `\`, NUL or a leading `.`: else **422
   `validation_error`**. `robot_id`, when given, is a robot the caller can see: else **404
   `not_found`** "Robot not found" (one answer for hidden and unknown).
3. Content-Type `application/octet-stream`: else **415 `unsupported_media_type`**.
4. Content-Length present and plain ASCII digits: else **411 `length_required`** "Content-Length is
   required." (a digit of another script and a sign never reach `int()`); below 64: **422
   `validation_error`**; above 512 MiB, or more than 19 digits: **413 `payload_too_large`**.
5. A reservation (`import_jobs.reserve(user_id)`), taken before any later check and held until
   step 10 turns it into the queued job or releases it: a person who holds one already (an upload
   reading, or a conversion queued or running) gets **409 `import_in_flight`** "One recording is
   already being opened."; a process holding 4 reservations and queued jobs gets **429
   `rate_limited`**, `Retry-After: 60`. Each refusal emits `rate_limit.exceeded {budget:
"recording_import_in_flight" | "recording_import_queue", retry_after_seconds}`.
6. The project cap: the project's recordings at or past 20 GiB (`run_recorder.recording_bytes_used`):
   **409 `project_cap`** "This project holds 20 GiB of recordings, its limit."
7. The spool (below) is claimed (0700, its owner, no symlink) and is not inside the repository:
   else **503 `source_unavailable`**, logged. Free space under it at least the declared length +
   `CHILD_OUTPUT_MAX_BYTES` + 64 MiB: else **507 `insufficient_storage`**.
8. The byte budgets, after the cheap refusals and before reading, each bumped by the DECLARED
   length: the team's (`bench_recording_import_bytes_per_hour_per_team`, 2 GiB an hour) and the
   person's (`bench_recording_import_bytes_per_hour_per_user`, 1 GiB an hour, so no member alone
   spends the team's hour). Over either: **429 `rate_limited`** ("This team has opened its hour's
   share of recordings. Try again in an hour." for the team's, "You have opened your hour's share of
   recordings. Try again in an hour." for the person's), `Retry-After: 3600`, and
   `rate_limit.exceeded {budget: "recording_import_bytes" | "recording_import_bytes_user",
retry_after_seconds: 3600}`; a refused bump is refunded, so a refusal spends nothing. An upload
   refused or cancelled in step 9 refunds both budgets by the bytes that never arrived, so a file
   refused at its magic spends at most one chunk. A refund goes only into the hour each budget was
   itself charged in: the route reads each budget's `UploadBudget.window()` once, charges that
   window's key (`bump(..., window=)`), and gives back into the same key, so a charge and its refund
   always address the same hour; a budget whose hour has turned since its charge gets nothing back,
   so no window ever starts below zero, and one still in its charge's hour is refunded even when the
   other's hour has turned. A refused bump is given back by the same rule. Residual: with no shared
   counter, or one that fails (the per-process fallback), the fallback reads its own clock, so the
   same-hour check and that read are two clock reads in one synchronous step. The charge itself
   cannot be cut in half: a request cancelled between the team's bump and the person's still gets
   back all it was charged.
9. The body is read as a stream into `<spool>/<import_id>.part` (created exclusively, no symlink
   followed, mode 0600, the name made from the uuid only), counting every byte. More bytes than
   declared: stop at once, **413 `payload_too_large`** "The upload is longer than it said." (the
   desktop shows a server 413 in the header's message slot, not on the chip: its own size check has
   already refused a file over the limit). Fewer: **400 `short_body`** "The upload ended early.".
   **The body has a deadline**: each chunk within `IMPORT_BODY_IDLE_SECONDS` (30 s) of the one
   before and the whole body within `IMPORT_BODY_WALL_SECONDS` (900 s); past either it is the same
   **400 `short_body`**, so a sender that stalls or trickles holds no reservation and no byte budget
   for ever. The first 16 bytes decide the format, as soon as they have arrived and before the rest
   is read: `\x89MCAP0\r\n` gives `mcap`, `SQLite format 3\x00` gives `ros2_db3`, anything else
   **415 `not_a_recording`** "Solus opens an MCAP file or a ROS 2 .db3 file." A write error on the
   spool (a full disk) answers **507 `insufficient_storage`**. The file name's extension is never
   read.
10. On every refusal from step 7 on, and on a cancelled request, the `.part` file is deleted and
    the reservation released before the answer. On success it is renamed `<import_id>.bag` and the
    reservation becomes the queued job: **202** with `state: "queued"`, and
    `bench.recording_import_started`. The job is queued before that event commits: a failing
    commit is logged (`import_id`, the error type) and the answer is still the 202 of the job,
    which runs.

The GET answers the job for its uploader in its project only. A job's states, in order:
`queued`, `converting` (the child), `filing` (the run exists from here, `run_id` set), `judging`,
`done`; a failure at any stage is `failed` with its `reason` (and `limit`). What was filed before
`judging` stays: the run is whole without findings, `source.judged: "failed"`. The desktop polls a
job at most once a second, only while it runs. Every route also sits behind the API's per-client
rate limit (`core/ratelimit.RateLimitMiddleware`), whose 429 reaches the caller as `rate_limited`.

Status codes, all routes: 401 without a session; 403 for a viewer (below member); 404 for another
team's project, run, artifact or import and for an unknown one alike. A malformed input answers one
4xx with one log line naming ids and a fixed reason, never a byte of the input.

### The bounds

`livebench/recordings/import_types.py`. The file:

| Bound                                         | Value   | Why                                                                                |
| --------------------------------------------- | ------- | ---------------------------------------------------------------------------------- |
| `IMPORT_MAX_BYTES`                            | 512 MiB | one file; equals decision 21's session cap, so a converted run can never hold more |
| `IMPORT_MIN_BYTES`                            | 64      | smaller than any MCAP or SQLite file with a header                                 |
| `IMPORT_NAME_MAX_CHARS`                       | 255     | a file name, one printable line                                                    |
| `IMPORT_SPOOL_FREE_SLACK`                     | 64 MiB  | free disk asked beyond the upload and the most the child may write                 |
| `IMPORT_BODY_IDLE_SECONDS`                    | 30 s    | the longest wait for a body's next chunk; past it `short_body`                     |
| `IMPORT_BODY_WALL_SECONDS`                    | 900 s   | the longest a whole body may take; past it `short_body`                            |
| `IMPORT_IN_FLIGHT_PER_USER`                   | 1       | uploads and conversions of one person at once                                      |
| `IMPORT_QUEUE_MAX`                            | 4       | uploads reading or conversions waiting in one API process; a 5th is 429            |
| `IMPORT_REJUDGE_QUEUE_MAX`                    | 16      | re-judges after a mapping waiting in one process (their own queue)                 |
| `IMPORT_JOBS_KEPT`, `IMPORT_JOB_KEPT_SECONDS` | 64, 1 h | finished jobs a process remembers                                                  |

The child and its output: `CHILD_WALL_SECONDS` 900, `CHILD_CPU_SECONDS` 600 (`RLIMIT_CPU`),
`CHILD_ADDRESS_BYTES` 2 GiB (`RLIMIT_AS`; not applied on macOS, where the code bounds hold alone),
`CHILD_FILE_BYTES` 24 MiB (`RLIMIT_FSIZE`, one segment's hard cut), `CHILD_OPEN_FILES` 1024
(`RLIMIT_NOFILE`), `CHILD_PROCESSES` 0 (`RLIMIT_NPROC`), `result.json` at most 1 MiB,
`manifest.json` at most 8 MiB, at most 2,048 output files, and `CHILD_OUTPUT_MAX_BYTES` (512 MiB + 8
MiB + 1 MiB + 64 MiB) for the out dir's total, summed every second while the child runs; at each
tick the filesystem that holds out and work must also keep at least `IMPORT_SPOOL_FREE_SLACK` (64
MiB, the upload pre-flight's slack) free, read through the held directory's descriptor (`fstatvfs`),
else the child is ended. That floor is not one of the child's bounds: other writers on the same
filesystem (other uploads, which each passed their own pre-flight, a database, a build) can take
free space under it, so an end by the floor answers `converter_failed` (no limit), not
`limit_exceeded`. A free space that cannot be read is the output's fault, as every unreadable answer
of the watch is (`limit_exceeded`, `file_size`).

Telemetry before compression: a recorded telemetry segment is cut at 32 MiB before compression
(`SEGMENT_MAX_UNCOMPRESSED_BYTES`, live and imported alike), as at its file size or its age; an
import's telemetry stops at 1 GiB before compression (`IMPORT_MAX_UNCOMPRESSED_BYTES`) with
`stop: "session_cap"`, and the overview and the sample go on to the end. Before any chunk of a
converted run is opened, the parent checks every telemetry segment: each chunk record as long as its
index states, each chunk's declared size at most 4 MiB (`TELEMETRY_CHUNK_MAX_BYTES`; the writer's
chunks are 1 MiB plus one packet), at most 64 chunks a segment (`TELEMETRY_SEGMENT_MAX_CHUNKS`), a
segment's declared sizes summing to at most 36 MiB (32 MiB and one chunk), and all the segments'
to at most 1 GiB and 36 MiB; past any, `converter_failed`. Why: a small file of many chunks that
each expand far would cost the run reader hours of CPU inside the API process; the writer meets
every bound by construction.

Containers and decoding: a chunk's declared uncompressed size at most 32 MiB, checked before any
allocation; at most 65,536 chunks, 1,024 channels, 1,024 schemas; a schema text at most 256 KiB,
and the distinct definitions one file compiles at most 1 MiB in all
(`MAX_TOTAL_SCHEMA_TEXT_BYTES`: each distinct definition is compiled once and shared by its
channels; past it `limit_exceeded` / `schema_text`; a 14-part bag stores under 200 KiB);
at most 50,000,000 messages read (the rest cut and counted, the run truncated), one message at most
16 MiB, a metadata record at most 64 KiB; the reorder window 65,536 messages and 64 MiB; SQLite
read 1,024 rows a page, with 50,000,000 VM steps between rows. A message definition: at most 64
types, 256 fields a type, nesting 8, an array 16,777,216 items and never more than the bytes that
remain, 1,048,576 decoded values a message, a string 64 KiB; a generic message gives at most 256
numeric leaves, and an array of more than 16 numbers is not a leaf.

What the run keeps: at most 256 channels (the rest cut and counted, named nowhere), 4,096 distinct
(device, signal) pairs, a 4 MiB packet sample, 6 h of recorded time (past it reading stops:
`duration_limit`). A judging has 900 s (`JUDGE_WALL_SECONDS`). Names: a topic at most 256
characters, a type 128, a joint 64, a device id 512, a signal 128.

Why: 50 M messages keeps a 512 MiB bag of small messages readable in the 600 s CPU budget (about
10 µs a message; the SQLite read is keyset-paged, so its cost is linear); 6 h of recorded time keeps
the offline judging (one evaluator tick a recorded second, 21,600 at most) inside its 900 s, and a
crafted bag with two messages decades apart is cut, not judged for billions of ticks; the free
space asked is the upload plus the most the child may write, because the output is bounded by the
session cap whatever the input; 65,536 reorder slots hold the out-of-order spans real bags show
(a few ms) with three orders of magnitude to spare; 256 channels keeps the topic table under about
200 KiB in the record and a Raw channels window readable; 4 MiB of sample leaves room for 64
findings, 1,024 sensor rows and the overview inside the 8 MiB manifest.

### The job runner

`livebench/recordings/import_jobs.py:RecordingImports`, one per API process
(`app.state.bench_recordings`):

- **One conversion a process, one in flight a person.** `reserve` is synchronous (no await between
  its check and its take), so two requests of one person cannot both pass. A person holds at most
  one reservation or job not yet ended; a process at most 4 reservations plus queued or running
  jobs. One task runs the queue: one conversion at a time in the process; a second waits `queued`.
- **The spool.** The setting `bench_recording_import_spool_dir`
  (`SOLUS_BENCH_RECORDING_IMPORT_SPOOL_DIR`) when set (an empty value is unset), else
  `<the recording spool>/imports`. A job's paths, all under it and all made from the import id:
  `<import_id>.part` (the upload), `<import_id>.bag` (after the 202), `<import_id>.work/` (0700:
  the child's working dir, its `HOME` and its `stderr.txt`), `<import_id>.out/` (0700: the child's
  output). Every one is deleted on every exit (done, failed, cancelled, shutdown), in one `finally`.
- **A restart** loses the jobs: a GET then answers 404, which the desktop reads as `interrupted`.
  Files left by a killed process are deleted by the first queue of the next process (every `*.part`,
  `*.bag`, `*.work` and `*.out` older than 900 s, logged with the count). The sweep removes by age
  alone, so only one process sweeps a spool: the runner takes an exclusive lock on the spool
  directory (`flock`, no lock file) at its first job and keeps it until it closes; a process that
  finds the lock held sweeps nothing. At shutdown running jobs fail `interrupted` and their spool
  files are deleted (a job already `done` stays `done` and its `bench.recording_imported` is still
  written; one interrupted while `filing` keeps its `run_id` only when the filing committed the run,
  or when that cannot be checked, and that run, which no judging will reach, is saved `judged:
"failed"` first (bounded: a mark that cannot be saved is logged and given up, and the run then
  reads `pending`); else `run_id` is null in the job and its failed event); queued and deferred
  re-judges are dropped, logged with their count; a job queued while the runner is closing is marked
  `interrupted` with no failed event. The runner's tasks start in a clean context: no request's
  graph scope outlives its request.
- **The uploader is checked again when the job runs.** The upload checked the role; the job runs
  later (behind up to three others). When the job starts, and again after the conversion and
  before anything is filed, the person must still be a member (or above) of the live project's
  team: else the job fails `filing_failed` (stage `queued` or `filing`), nothing is converted or
  filed, no run exists, and one log line carries the ids and the fixed word `member`. Judging
  follows filing in the same job and is not gated again (a run left `pending` for ever would be
  worse); a re-judge has the same check when it starts.
- **Forgetting.** Ended jobs are dropped an hour after they end and past 64, on every job read
  and on every new job (nobody has to poll for the list to stay bounded).
- **Removal.** A job's paths are removed by a walker that follows no link (its `chmod` included),
  restores the mode of an unreadable directory it must enter, and never raises. Stated residuals:
  a tree nested deeper than 64 levels is left and logged; the removal runs on the event loop, as
  does the write of each body chunk (a slow disk stalls this local API for that long); the
  free-space check of step 7 is made per upload, so four uploads at once can together run the
  disk full, which ends each of them with the 507 of step 9.
- **Re-judges** after an approved `bench.map_channel` (bench-tools.md §9) run as their own job
  (`judging` only) in their own queue (at most 16, not counted against the 4), one at a time; and
  a run is judged by one pass at a time: a re-judge of a run whose import is still judging (its
  member check and refile too) is deferred behind it while orders for other runs go first (they
  count against the 16), and runs once that judging ends; an import's judging waits for a
  re-judge of its run. With every waiting order deferred the queue sleeps until an order comes
  or a run's judging ends. The 900 s bound starts when the pass's turn comes.
  `rejudge` answers false with nothing queued when that queue is full or the runner is closing; it
  never raises.
- **Judging** (the job's and a re-judge's) reads the run and drives the evaluator under its own
  900 s bound; its read-back and final save come after it. The runner's outer bound, 900 s plus
  300 s, is only a backstop against a save that never ends. When the judge's own bound or the
  backstop ends it (the judge says which: `JudgeOutcome.timed_out`), the run's source says
  `judged: "failed"` and the job fails `timed_out` at stage `judging` (the run stays), unless the
  judge's `done` save had already committed (`JudgeProgress`, which the judge fills as it goes):
  then the job ends `done` and `bench.recording_judged` carries `failed: false` with the findings
  and parts that were saved; a judging
  that failed for another reason, however late, fails `converter_failed`. A shutdown during
  judging saves `judged: "failed"` (bounded at 30 s: a save that cannot finish is logged and
  given up) before the job ends `interrupted`, unless the judging's `done` save already
  committed.

### The child

`livebench/recordings/converter.py:run_converter` starts and checks it;
`livebench/recordings/convert_child.py` is it.

- **The start.** `asyncio.create_subprocess_exec(sys.executable, "-I", "-m",
"solus_api.livebench.recordings.convert_child", <bag path>, <out dir>, <run id>, <format>)`,
  stdin and stdout closed, stderr to `<work dir>/stderr.txt`, the working dir `<work dir>`, a new
  session (its own process group), and an environment of exactly six names: `PATH=/usr/bin:/bin`,
  `LC_ALL=C`, `HOME=<work dir>`, `OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1` (so numpy starts no
  threads, which the process limit would refuse), `SQLITE_TMPDIR=<work dir>` (a SQLite sort past
  its cache puts its temporary file in the work dir, where the cage below lets the child write,
  not in `/tmp`). `sys.executable` is the API's own interpreter;
  `-I` ignores `PYTHONPATH`, the user site and the working directory. Every argument is
  server-made: the paths from the import id, the run id a uuid, the format one of `BagFormat`. No
  shell, ever.
- **The limits.** The child sets them on itself as its first act, before any import of its own
  work: no core file first (so none can be written whatever ends it), then `RLIMIT_AS`,
  `RLIMIT_CPU`, `RLIMIT_FSIZE`, `RLIMIT_NOFILE` and `RLIMIT_NPROC` 0 (a limit the OS refuses is
  tolerated, as the STEP tessellation child does). Every bound is one value, soft equal to hard,
  but the CPU's: soft 598 s, hard 600 s (`CHILD_CPU_SECONDS`), so the kernel ends the child with
  SIGXCPU at the soft bound (the child installs no handler for it) and SIGKILL comes only at the
  hard one. With NPROC at 0
  a non-root child cannot fork, so nothing it starts can leave its process group. **As root NPROC
  does not bind; on Linux the cage below refuses root outright (exit 5): run the API, and the
  API's tests, as a normal user.** Pillow's decompression-bomb warning is an error in the child,
  and its pixel cap is 16,777,216.
- **The cage** (SOLUSDEV-330 P6-28, the owner's decision of 2026-11-23: seccomp, plus Landlock
  where the kernel has it; on macOS only what that OS allows).
  `livebench/recordings/convert_cage.py:confine_converter`, built on the shared
  `livebench/child_cage.py`, runs in the child after the limits, the two Pillow settings and the
  check of its four arguments, and before the first byte of the recording is read (every
  module-level import has run by then). Off Linux nothing is attempted. On Linux, in this order:
  1. `sys.dont_write_bytecode` is set, so a module first imported later tries no bytecode write.
  2. **Never root, never a capability.** A child whose effective uid is 0, or that holds any
     capability (inheritable, permitted, effective or ambient; a status it cannot read counts as
     held: `cage_privileged`), ends with exit 5 (`CAGE_PRIVILEGED_EXIT`). It is read before
     Landlock hides `/proc`.
  3. `NO_NEW_PRIVS`, then non-dumpable (`PR_SET_DUMPABLE` 0: a child of the API starts dumpable
     again, so it sets its own flag); either failing ends it with exit 4 (`CAGE_FAILED_EXIT`).
  4. **Landlock where the kernel offers it** (`cage_landlock_abi()` at least 1); there it must
     apply, or exit 4. The rules (`_ck_rules`): read beneath each absolute entry of `sys.path` that
     exists (a directory read and listed, a file such as a zip read), never `/`, the user's home
     directory (from the account database) or an ancestor of it; read the one recording file; read,
     list, write, make, remove and truncate regular files beneath the out dir and the work dir.
     Nothing else: no `/proc`, `/etc`, `/tmp` or home directory, no exec, no directory, link,
     device, fifo or socket made. The handled set is everything the kernel's ABI knows, TCP bind and
     connect from ABI 4 and the scopes (abstract unix sockets, signals) from ABI 6. On a kernel
     without Landlock the child does not convert (exit 4) unless the parent handed it the operator's
     allowance (`SOLUS_CONVERTER_WITHOUT_LANDLOCK=1` in the environment the parent builds, its
     seventh name); with it the child goes on under the filter alone (the residuals below).
  5. **The seccomp filter** (`cage_seccomp` with both switches on, `no_exec` and `no_meta`; not
     installed is exit 4). It is the decoder's deny list (refused always, allowed only toward the
     child itself, another architecture killed: "Looks at a recording", the child's sandbox), plus
     two groups that answer `EPERM`: `execve` (the child never execs once started; `execveat` is
     refused always) and every call that changes a file's length by path (`truncate`), its mode,
     owner, extended attributes, inode flags or times (the `chmod` and `chown` families, the
     extended attribute setters and removers, `file_setattr`, the `utime` family). Landlock governs
     none of the latter: without them a child taken over could make the API user's files
     world-writable, or set an old time on another job's spool entries, which the spool's sweep
     removes by age alone. Refused always too, in every caged child (both decoders' as well): an
     `open` or `openat` whose flags hold `O_TRUNC` with any access mode but `O_WRONLY` or `O_RDWR`
     (`EPERM`: only an open for writing may truncate; access mode 3 opens with neither read nor
     write rights, so Landlock below ABI 3, which governs no truncation by open, would let either a
     read-only or a mode-3 open empty any file of the user under a read-only rule); `openat2`
     (`ENOSYS`: its flags sit behind a pointer the filter cannot read; no conversion or decode calls
     it); the `ioctl` commands that change a file's inode flags, version (its inode generation, by
     the generic `FS_IOC_SETVERSION` and by ext4's own `EXT4_IOC_SETVERSION`), block mapping or
     verity, or a btrfs subvolume, through a descriptor open for reading (`FS_IOC_SETFLAGS`,
     `FS_IOC32_SETFLAGS`, `FS_IOC_FSSETXATTR`, `FS_IOC_SETVERSION`, `EXT4_IOC_SETVERSION`,
     `EXT4_IOC_MIGRATE`, `FS_IOC_ENABLE_VERITY`, and btrfs's `SNAP_CREATE`, `SUBVOL_CREATE`,
     `SNAP_DESTROY`, their `_V2`s, `SUBVOL_SETFLAGS` and `SET_RECEIVED_SUBVOL`; Landlock checks
     ioctl on device files only; the btrfs commands were added from the kernel's headers and what
     their handlers are known to check, with no btrfs volume to try them on); and `fallocate`, with
     its five `ioctl` spellings (`FS_IOC_RESVSP`, `FS_IOC_UNRESVSP`, their `64`s and
     `FS_IOC_ZERO_RANGE`): with `FALLOC_FL_KEEP_SIZE` it allocates blocks while the size stays 0,
     past the file-size limit, and no conversion or decode calls it. Who governs a file's length,
     then: `truncate` by path, truncation by any open that is not for writing (access mode 0 or 3)
     and every `fallocate` are the filter's on every kernel; truncation by an open for writing, and
     `ftruncate`, are Landlock's from ABI 3, and below ABI 3 reach only files beneath out and work,
     the one place the child may write; growth by writing is held by the file-size limit. The
     conversion needs one thread (the segment writer's): a `clone` that makes a thread is allowed,
     one that makes a process is not, and `clone3` answers `ENOSYS` so the C library falls back to
     `clone`.
- **When the cage does not hold.** A libc without `prctl` or `syscall` is exit 4 too: nothing of the
  recording is read unconfined. Exits 4 and 5 answer `converter_failed` (no new reason word); the
  parent logs `recording converter not confined: run=<id> cage=<word>` (error), the word
  `unconfined` (4) or `privileged` (5) (`CAGE_EXIT_WORDS`). On a Linux kernel without Landlock the
  parent does not start the child at all unless the operator set
  `SOLUS_CONVERTER_WITHOUT_LANDLOCK=1` (`converter_without_landlock`, `core/config.py`, default off;
  read once per process from the API process's own environment only, never from `.env`, a request, a
  recording or a row): each import answers `converter_failed` and the parent logs `recording
converter refused: no Landlock: run=<id>` (error). Once a process, at its first conversion, the
  parent logs how far this platform confines the child: `recording converter confined:
landlock_abi=<n>` (info), `recording converter refused without Landlock: landlock_abi=0` (error:
  such a kernel, no opt-in), `recording converter files open: landlock_abi=0` (warning: such a
  kernel and the operator opted in: every file the API's user owns is open to the child), or
  `recording converter unconfined platform: platform=<sys.platform>` (warning: off Linux). Every log
  line of this section carries its context in its message, as `key=value` pairs after the fixed
  words: the app's console sink writes a record's level, logger and message and drops every other
  field. On macOS, where imports run locally, the child runs with its limits and the wall clock
  only. Both media children (this one and the look decoder's) refuse to run as root, so **the API's
  tests must run as a normal user**; a test job that runs them as root sees every real conversion
  end `converter_failed`. `--selftest` (tests only; the parent's argv is fixed and never carries it)
  puts on the same cage and writes down, in `selftest.json`, what a hostile child could still do, by
  tries that are harmless even where the cage failed.
- **The wall clock and the disk.** The parent waits at most 900 s and every second sums the out and
  work dirs' bytes and files (`lstat`, no file opened) and reads the free space of their filesystem;
  past the total or the file count, with a directory in either, or with any answer it cannot read
  (the free space included), it ends the child as over its output (`limit_exceeded`, limit
  `file_size`: the person is told "This file goes past one of the limits Solus sets on a
  recording."). With less than 64 MiB free it ends the child too, but as `converter_failed` with no
  limit (the person is told "Solus could not convert this file.", which blames nothing): the free
  space may have been taken by other writers. An output fault found in the same tick is named first:
  the watch sums both directories' bytes and counts their files in full before it compares the free
  space, so an output past its total or its file count, or with a directory in it, ends
  `limit_exceeded` even when the free space is under 64 MiB in that tick. Past the wall clock, on a
  size end and on a cancellation, the child's whole process group is killed (`SIGKILL`) and waited
  for: `timed_out`, `limit_exceeded`, or the cancellation goes on. The parent makes the out dir
  itself (0700; an existing path is `converter_failed`) and keeps the device and inode of it and of
  the work dir: each second, and again before validation, a directory that is missing, is not a
  directory (a link included) or has another device or inode is over the bound (`limit_exceeded`,
  `file_size`) or, at validation, `converter_failed`. The validator reads every file by name under
  one descriptor of the out dir, never through its path.
- **What it leaves behind.** After the child ends, by any exit, the parent kills every process
  still in the child's session through a pidfd, pass after pass until a pass finds none (at most 5
  passes or 2 s); a second cancellation waits for the sweep and is raised after it. Residual: a pid
  reused by another session leader between the child's reap and the sweep is that session's id,
  and the sweep would end its members. Residual: a descendant that left the session (`setsid`) is
  not found.
- **What it may touch.** It reads the bag and writes only under its out dir and its work dir. On
  Linux with Landlock the kernel holds it to that: it reads only the import roots and the bag, and
  makes, writes and removes files only beneath its out and work dirs; on Linux the filter holds it
  to no socket, no new process, no exec, no memfd, no file or mount watch, and no change of a file's
  mode, owner, extended attributes, inode flags (by path or by `ioctl`) or times, no emptying of a
  file by an open that is not for writing, and no `fallocate`; on a kernel without Landlock it does
  not run unless the operator opted in. Of its own it opens no socket (no network), reads no
  setting, and creates no database engine or connection: the ORM model classes load (through the
  shared frozen-model package), nothing connects. It imports no HTTP or model client and no ROS
  library. It makes no model call. Its work and out dirs are under the import spool.
- **The API process** (SOLUSDEV-330 P6-29). `core/process_guard.py:guard_process` turns the
  process's dumpable flag off (`PR_SET_DUMPABLE` 0) on Linux: in `main.py`'s lifespan right after
  logging is configured (never at import, never in `create_app`), and in the ARQ worker's entry
  module `worker_main.py` once at import, since the worker holds the same environment values. The
  setting is `api_process_inspectable` (`SOLUS_API_PROCESS_INSPECTABLE`, `core/config.py`), default
  false, which means protected. With the flag off, every other non-root process of the same user (a
  media child taken over, say) gets `EACCES` on a new open of the API's `/proc/<pid>/environ`,
  `/proc/<pid>/mem` and `/proc/<pid>/fd` and cannot newly attach to it (residual 2 says what an
  earlier open keeps). The cost: no core dumps, and a debugger or `py-spy` needs root; a developer
  who wants one sets `SOLUS_API_PROCESS_INSPECTABLE=1`. The test suite sets it
  (`tests/conftest.py`), so pytest stays inspectable; a test that wants the guard runs it in a
  subprocess. Logs, fixed words and closed values only: `api process not dumpable` (info), `api
process dumpable: errno=<n>` (warning: the call failed, -1 when no errno is known; it never
  raises), `api process inspectable` (warning: the setting is on), `api process not guarded:
platform=<sys.platform>` (info: off Linux, nothing is attempted). The worker configures the
  console sink at import, before its guard runs (arq configures logging only later), so the same
  lines reach its log, the `errno` and the `platform` included (they are part of the message). arq's
  own lines keep arq's handler and format only: the worker sets the `arq` logger not to propagate
  (arq's log config sets no `propagate`), so each arq line prints once, not also on the console
  sink. `uv run arq solus_api.worker_main.WorkerSettings` is the development command; the image
  starts the environment's own `arq`. In production the worker is the process itself too: its task
  definition overrides the image's entry point (`"entryPoint": ["/app/.venv/bin/arq"]`, `"command":
["solus_api.worker_main.WorkerSettings"]`, `VIRTUAL_ENV=/app/.venv` in its environment;
  `infrastructure/aws/HUMAN-STEPS.md`), never under a `uv run` wrapper. The image's entrypoint
  ignores a command, so a worker given only a command would run a second API server. The image's
  entrypoint now execs the environment's own uvicorn (`exec /app/.venv/bin/uvicorn`,
  `infrastructure/docker/api.Dockerfile`), so in the image the server is the process itself and no
  `uv run` wrapper above it holds the container's environment readably. Checked in an image built on
  the development machine from this tree (2026-11-23): PID 1 is the server, another process of the
  same user is refused its `environ`, `mem` and `fd`, and `/app` is root-owned there, so the API's
  user cannot rewrite the code it runs. Not checked in the deployed service.
- **Stated residuals of the cage and the guard** (what is not protected):
  1. **A Linux kernel without Landlock, with `SOLUS_CONVERTER_WITHOUT_LANDLOCK=1`** (the owner's
     decision of 2026-11-23: without that setting the converter refuses to run there): the
     converter's child is held by the seccomp filter only. It can read every file the API's user can
     read (the home directory, keys, other jobs' recordings in the spool) and the environment of any
     dumpable process of that user, and it can create, overwrite, rename or delete any file that
     user owns, including the code the API imports (site-packages, where a `.pth` file runs at every
     interpreter start even under `-I`, and the source tree) and the repo's `.env`. It cannot open a
     socket, start a process or exec itself, but code it plants runs uncaged at the next start of
     the API, the worker or a media child, with their environment and network; in development
     uvicorn's `--reload` restarts the API at once. Where the kernel offers Landlock it must apply
     or the child refuses to convert, and the parent logs once which it is (`recording converter
confined`, `recording converter refused without Landlock` or `recording converter files open`).
     The look decoder's child and the live decoder's child require Landlock, with no setting that
     allows running without it.
  2. **The non-dumpable flag is not a sandbox.** It does not stop root, a process with
     `CAP_SYS_PTRACE`, code inside the API itself (which can set the flag back), or a child reading
     files. A child of the API starts dumpable again unless it sets the flag itself: the converter's
     child does (step 3 of the cage); the look decoder's child does not (it execs the decoder
     binary, which would start dumpable again), and its environment holds three names and no
     setting. The flag is checked when a `/proc` file is opened and when a tracer attaches: a
     descriptor opened, or a tracer attached, before the lifespan clears the flag keeps its access,
     so the API is readable from its exec until its lifespan starts (under `--reload`, at each
     reload). Any child the API starts without an explicit environment holds the API's whole
     environment readably for its lifetime: today these are the firmware flashing children
     (`arduino-cli` and `esptool` through `arduino_flash.run_cli`, seconds each); the simulator,
     tessellation and media children all get an explicit, scrubbed environment. The MCP server
     children the API launches get the declared secret's value (the search server's `BRAVE_API_KEY`)
     in an explicit environment and start dumpable, so that value is readable by a same-user process
     for the length of a call, and the decoder binary's memory is readable by a same-user process
     where `ptrace_scope` is 0.
  3. **Development**: the `uv run` wrapper, uvicorn's `--reload` supervisor and the developer's
     shell hold the same environment values, and stay readable by other processes of the user. A
     worker started through `uv run` (the development command) keeps such a wrapper too; the
     production start (the entry point override) does not.
  4. **The production image** was checked in an image built on the development machine (the
     entrypoint, the root-owned `/app`, the worker started with `--entrypoint /app/.venv/bin/arq`),
     not in the deployed service; the worker's task definition in AWS must override the entry point
     as above, because a bare command is ignored by the image's entrypoint and would start a second
     API server; it carries the whole `PATH` (ECS cannot prepend to the image's own), and the API
     task is deployed first, since the worker runs no migrations. The image tests
     (`infrastructure/ci/tests/test_api_image.py`) are text tripwires for the common regressions of
     the Dockerfile and the runbook (a chown, a shared-write mode, an unpacked archive, or a WORKDIR
     created by the API's user, under `/app` or the decoder's `/opt/solus`; a Python search-path
     redirect, a `uv run` wrapper, a worker started by a bare command): they read the files, not the
     built image, and cannot prove its files are unwritable. The proof is to boot the built image
     and list what the API's user can write (`find /app /opt/solus -writable` as that user), which
     was done by hand on the development machine and is run by no pipeline yet.
  5. **macOS**: nothing is attempted beyond the limits and the wall clock: a child taken over can
     read and write every file the user can and open sockets.
  6. **Root**: both media children refuse to run as root, so the API's tests must run as a normal
     user.
  7. **A deny list**: calls not named are allowed (an allow list could not be proven for x86_64 from
     the aarch64 development machine), and Landlock does not hide metadata (`stat` of any path); the
     watch calls (`inotify*`, `fanotify*`), the mount-table and namespace-listing calls
     (`statmount`, `listmount`, `open_tree_attr`, `listns`) and `memfd_create` and `memfd_secret` (a
     memfd's pages are not counted by `RLIMIT_AS`) and `fallocate` (its `KEEP_SIZE` allocation is
     not counted by `RLIMIT_FSIZE`) are refused always. Not verified on x86_64, macOS, a kernel
     without Landlock (stood in for by the self-test's `no-landlock` seam) or inside the CI
     container.
  8. **Bytes no directory entry names.** A child taken over can hold disk in files unlinked while
     open or made with `O_TMPFILE` (SQLite's own temporary files are made so), which the directory
     sum never sees. No limit of the child bounds those bytes (each is written, as `fallocate` is
     refused: no single call takes them at once): one mapped page keeps a whole unlinked file alive
     after its descriptor is closed, so neither the open-files limit nor the file-size limit caps
     their total. What bounds them is the filesystem's free space, the wall clock (900 s, after
     which the group kill frees them) and the watch's floor: it ends the child at its next tick once
     free space is under 64 MiB (`converter_failed`, logged `watch=disk` with the free bytes), so a
     fast writer can fill the disk for up to a second before that. Where the spool sits on a tmpfs
     (the system temp directory is one on several distributions) these bytes are memory, not disk,
     up to that tmpfs's size: there, set `SOLUS_BENCH_RECORDING_IMPORT_SPOOL_DIR` to a folder on a
     disk.
  9. **Landlock ABI 1 and 2** (kernels 5.13 to 6.1) count as Landlock present. There the kernel
     governs no truncation; the filter closes the ways a child could empty a file it may only read
     (above: `truncate` by path, and an open with `O_TRUNC` in access mode 0 or 3, which a test
     proves on a real cage made to apply ABI 1 and ABI 2), and what the newer ABIs add (the TCP
     ports, device ioctls, the signal and socket scopes) is held there by the filter alone.
- **Its exit.** Code 0 with `result.json` and `manifest.json`; code 3 with `result.json` holding
  only `{"reason": <ImportReason>, "limit": <ImportLimit | null>}`; an end by SIGXCPU is
  `limit_exceeded` with the limit `cpu` (the one end the parent reads as that limit); any other end
  (a SIGKILL included, which may be memory or anything) is `converter_failed`. `stderr.txt` is never
  shown, logged or returned: the parent logs its size only, in one line per child, `recording
converter ended: run=<id> exit_code=<code|None> bound=<reason|None> watch=<output|disk|none>
free=<bytes|None> left_behind=<n> still_alive=<True|False> stderr_bytes=<n|-1>` (info; `watch`
  says which bound ended the child: `output` for its own files, `disk` with the free bytes read for
  the free-space floor, `none` when the watch did not end it). A child that cannot be started logs
  `recording converter did not start: run=<id> error=<exception type name>` (warning), never the
  error's text. A refused output logs `recording output refused: run=<id> check=<word>` (warning),
  the word one of the parent's own fixed check names (`other` for any word outside that closed set),
  never text from the child's files.
- **The output layout** (the out dir, nothing else): `result.json`, `manifest.json` (a version-3
  `RunManifest`: subject `{kind: "recording", part_ids: [], source: "recording"}`, no robot, the
  sample, the overview, `devices`, `sensors` and `segments` with provisional artifact ids =
  `uuid5(run_id, file)`, no parts, findings, snapshots, revisions, clocks or `sim`), telemetry
  segments `<run id>-NNNNN.mcap` (the recorder's own names) and sensor segments
  `<run id>-sNNN-NNNNN.mcap` (`NNN` the channel index).
- **The parent validates every output as untrusted before anything is stored**, in a worker
  thread: the out dir holds only those names (no symlink; regular files owned by this user; at most
  2,048); each file's size is checked against its bound before it is read; `result.json` through
  its strict model; `manifest.json` through the manifest parser (8 MiB, the 4,096-signal rule);
  every telemetry segment re-read and counted against its stated message count; every sensor
  segment re-read with the frames guard and the picture or scan parser of its kind; the
  provisional ids equal the `uuid5` of the files listed, each once; every sensor row's device is in
  `devices`; every camera or lidar sensor row, in the result and in the manifest, names a device
  whose channel has that same kind (check `sensor_kind`: the parent does not trust the parsers
  for it; the child's own output always agrees: a camera or lidar past the 4,096 pairs keeps its
  kind, and a `no_key_unit` channel lists no row); the channels' device ids equal `devices`; every
  name and codec passes the parent's
  own patterns (the child's grammar is never trusted); the per-device video totals, when listed,
  are distinct devices that sum to the sensors' bytes. Any failure is `converter_failed`, logged
  with the run id and the check's fixed name.

### The bounded readers

`livebench/recordings/bounded_mcap.py` and `bounded_sqlite.py` know no ROS word; the ROS adapter
reads through them.

- **MCAP.** The magic at both ends; a footer whose summary offset is not 0 and points inside the
  file; the summary read with a record limit; no chunk index and no top-level message is
  `unreadable`; past the chunk, channel or schema counts is `limit_exceeded`; chunks inside the
  data section, none twice, none overlapping (the frames guard's checks re-stated); a chunk's
  compression is none or zstd by its bytes (anything else, lz4 included, is `unsupported`); a
  chunk's declared size is checked before any allocation, and a zstd chunk is read as a stream to
  at most its declared size plus one byte (one more means the frame lied: `unreadable`), never
  decompressed whole; an uncompressed chunk's records must end where its index says; no chunk
  record is ever opened implicitly by the MCAP library, and a chunk inside the summary or inside a
  chunk is `unreadable`; records inside a chunk are walked with a record limit of one message;
  only messages of a channel the summary lists are kept. Channels and schemas only the summary
  holds (a 0-message channel) are kept.
- **SQLite.** Opened read-only and immutable (no journal is read or written beside the file), with
  length, statement, expression-depth, attach and trigger limits set first; `query_only`,
  `trusted_schema` off, no memory map, cell size checks; a progress handler aborts past the step
  budget since the last row. Before any statement of the adapter, the opener's own fixed
  statements check the shape: only tables and indexes, every table a plain `CREATE TABLE` (no
  virtual, view or shadow table), no internal table but `sqlite_sequence`, the table names exactly
  one accepted shape, the columns read exist, no hidden or generated column, no partial index and
  no expression index. Statements are fixed text: names reach one only as bound parameters. Any
  SQLite error is `unreadable`. The messages are read by keyset paging on `(timestamp, id)`, never
  by offset.

### What a bag becomes

- **Which channels.** In an MCAP file, a channel of encoding `cdr` with a `ros2msg` schema is a ROS
  channel (its schema's name its type, its data its definition); a `json` channel of schema
  `solus.TelemetryPacket` is a Solus export, read by Solus's own packet rule; anything else (a
  protobuf or json channel of another tool, a cdr channel without a definition) is kept as a raw
  channel (`no_definition`) with its type and its count and rate when its names pass. In a `.db3`
  file, the `topics` and `messages` tables, with `message_definitions` when the file has them;
  without them (a file recorded before definitions were stored), Solus's built-in definitions of
  the types below (and their dependencies) are used and other types stay raw (`no_definition`). A
  `serialization_format` other than `cdr` is raw (`undecodable`). The payload is CDR little or big
  endian; XCDR2 is refused (`unsupported`). A `.db3.zstd` is refused at the magic.
- **Names.** A ROS topic must be a ROS name of at most 256 characters, a type `pkg/msg/Type` of at
  most 128, a joint `^[A-Za-z_][A-Za-z0-9_]{0,63}$`. Any other channel's topic, type and device
  ids are held to `^/?[A-Za-z0-9_][A-Za-z0-9_./:@+-]*$` and the same lengths. A signal name must
  match `^[A-Za-z_][A-Za-z0-9_.\[\]-]*$` within 128 characters. A topic or type that fails drops its
  channel (counted in `names_refused`); a joint that fails drops that joint only. A frame id is
  never stored. Every name is a plain string in the manifest and the record, shown as text only
  and given to SOL as a quoted value, never as an instruction.

| Type                                                            | Device id                                                      | Kind                              | Signals (units)                                                                                                                                                       |
| --------------------------------------------------------------- | -------------------------------------------------------------- | --------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `sensor_msgs/msg/JointState`                                    | `<topic>/<joint name>`, one a joint                            | scalar                            | `position`, `velocity`, `effort` (no unit until mapped)                                                                                                               |
| `sensor_msgs/msg/Imu`                                           | topic                                                          | scalar                            | `orientation.x/y/z/w`, `angular_velocity.x/y/z` (`rad/s`), `linear_acceleration.x/y/z` (`m/s^2`)                                                                      |
| `sensor_msgs/msg/BatteryState`                                  | topic                                                          | scalar                            | `voltage` (`V`), `current` (`A`), `percentage` (`%`, scaled from 0..1)                                                                                                |
| `sensor_msgs/msg/Range`                                         | topic                                                          | scalar                            | `range` and `closest_range` (both `m`)                                                                                                                                |
| `nav_msgs/msg/Odometry`                                         | topic                                                          | scalar                            | `pose.position.x/y/z` (`m`), `twist.linear.x/y/z` (`m/s`), `twist.angular.z` (`rad/s`)                                                                                |
| `sensor_msgs/msg/LaserScan`                                     | topic                                                          | lidar                             | a polar scan (strided to 65,536 points); `closest_range` (`m`): the least finite range within `[range_min, range_max]`                                                |
| `sensor_msgs/msg/PointCloud2`                                   | topic                                                          | lidar                             | a cloud of x, y, z (float32 or float64 fields), strided to 16,384 points; `closest_range` (`m`)                                                                       |
| `sensor_msgs/msg/Image`                                         | topic                                                          | camera                            | a picture; the measures `frame_rate` (`Hz`), `brightness` (`%`), `scene_change` (`%`), `frame_signature` (`id`)                                                       |
| `sensor_msgs/msg/CompressedImage`                               | topic                                                          | camera                            | JPEG or PNG: as Image; `h264`: access units passed through, no measures                                                                                               |
| `std_msgs/msg/Float32`, `Float64`, the integer `std_msgs` types | topic                                                          | scalar                            | `data`                                                                                                                                                                |
| any other decodable type                                        | topic                                                          | scalar when it has numeric leaves | dotted leaf names; `name[i]` for numeric arrays of at most 16; arrays of messages and strings skipped; `header.stamp.*` skipped; at most 256; none: raw `not_numeric` |
| `solus.TelemetryPacket` (json, a Solus export)                  | the channel topic, which must equal each payload's `device_id` | scalar                            | the packet's own values and units                                                                                                                                     |

- **Values.** A leaf name longer than 128 characters is dropped (counted); units are cut to 32. A
  value that is not finite is skipped; a packet with none left is not written. More than 256
  signals in one message are split over packets of 256. Past 4,096 distinct (device, signal)
  pairs a new pair is dropped; a scalar channel then turns raw `too_many_signals`, while a camera
  or lidar keeps its kind and its pictures or scans (only its new measure pairs are dropped); past
  256 channels a new device is dropped and counted in `channels_cut` (each dropped id once; past
  65,536 remembered ids, a channel's further drops count once). A device id belongs to the channel
  whose topic it is: a joint whose id (`<topic>/<joint name>`) equals another channel's topic is
  dropped alone and counted once in `names_refused`, whatever the message order, and no channel's
  data is ever merged into another topic's device.
- **Time.** A packet's time is the message's receive time (MCAP `log_time`, `.db3` `timestamp`),
  never `header.stamp`. Both containers go through a reorder window (65,536 messages, 64 MiB)
  that gives messages out oldest first; one older than the last given out is dropped and counted
  in `messages_late`, and so is a time past what a microsecond time can hold. A file whose first
  kept time is before 2001-01-01 (simulated time) is **rebased**: every time moves to start at the
  import's start, `rebased: true`. A time more than 6 h after the first kept time stops reading:
  `stop: "duration_limit"`, the run `truncated`. Past 50 M messages: `stop: "message_limit"`, the
  run `truncated`. `started_at` is the first kept time, `ended_at` the last.
- **Writing.** Telemetry packets go to the recorder's own segment writer, under the run's one
  recording budget (the 512 MiB session cap), aged by recorded time (60 s segments) as live. The
  overview and the sample take every packet whatever the writer does: at the session cap the
  writer stops (`stop: "session_cap"`) and the overview and the sample go on to the end (decision
  21's rule).

### The sensor segments

`livebench/recordings/sensor_segments.py`. One MCAP file a segment: uncompressed chunks, one
channel whose topic is the device id, a summary and a chunk index (so the frames guard reads it),
60 s or 16 MiB a segment by recorded time, a hard cut at 24 MiB, the same recording budget, and at
most 1,024 sensor segments across every sensor channel of the run (past it a channel stops,
`segment_limit`). Three encodings, and the H.264 pass-through:

```text
  solus.image     one codec byte (1 JPEG, 2 PNG), then the picture's bytes
  solus.scan      angle_min f32le, angle_increment f32le, count u32le, ranges f32le[count] (NaN: no return)
  solus.points    count u32le, xyz f32le[3 x count]
  solus.h264-annexb   one flags byte then the Annex-B unit (P5's layout)
```

- **Every picture is re-encoded in the child.** No picture from a bag reaches the renderer's
  decoders as the bag held it: a JPEG or PNG is decoded in full by Pillow (only those two formats;
  its declared size checked against 4,096 a side and 16,777,216 pixels before it is loaded), a raw
  `Image` is built from its bytes after its size is checked against the data's length (encodings
  `mono8 mono16 rgb8 bgr8 rgba8 bgra8`). The picture is scaled to fit 640 x 360 when larger and saved
  with no metadata: a PNG as PNG, every other picture as JPEG at quality 75; over 1 MiB it is saved
  again as JPEG at quality 50, and dropped (counted) if still over. At most 10 pictures a camera a
  second are kept (the rest counted in that camera's `dropped`). A segment holds one codec:
  `image/jpeg` or `image/png`; `width`, `height` the stored size; `frame_count` the pictures.
- **Measures**, at most 5 a second from the kept picture: `brightness` (BT.601 mean luma of a
  64 x 36 thumbnail, %), `scene_change` (mean absolute luma change from the previous thumbnail, %),
  `frame_signature` (FNV-1a 32 of the luma of the picture scaled to 64 x 64, 29 bits),
  `frame_rate` (the camera's messages in the last second, at most 4,096: `FRAME_RATE_MAX_COUNT`).
  They are telemetry packets of the camera's device id. Equal pictures give equal signatures;
  the values are the browser's in kind, not to the byte.
- **H.264** from a `CompressedImage` whose format says `h264`: each unit that `media_units.parse_unit`
  accepts (at most 1 MiB) is written with the video encoding; segments start at a key unit; the
  codec is `avc1.PPCCLL` read from the first SPS; a channel with no SPS before its first key unit
  stays raw `no_key_unit`, with no sensor row: the pictures it also sent (a channel mixing JPEG or
  PNG with H.264) and their files are left out of the result, so its raw channel lists no row and
  the video totals still sum. **These units are checked for structure only** (start codes, NAL
  types, the key flag): the child has no H.264 decoder, so they reach the renderer's decoder as the
  file held them. They are stored as ordinary guarded `bench.run_sensor` segments, which a later
  server-side reader can read from storage.
- **Scans.** At most 10 polar scans and 2 clouds a second; codec `solus.scan` or `solus.points`;
  `frame_count` the scans.
- **Codecs** of a sensor row: `image/jpeg`, `image/png`, `avc1.` and six hex digits for a camera;
  `solus.scan`, `solus.points` for a lidar. Every sensor row's `producer` is `"recording"`.
- **Rows.** Each segment is a `SensorReference(kind: camera | lidar, device_id, timestamp,
segment)`. Each camera and lidar device has one entry in the run's per-device video totals
  (decision 34) while the run has at most 32 such devices; from the 33rd the totals are `null`
  (P5b's overflow rule) and the media go on, never a refusal. `sensor_bytes` is the sum of every
  sensor segment and counts toward the project cap.

### Filing

`livebench/recordings/import_filing.py:file_recording`, as the importer, in a session with the
importer's read scope bound:

1. **Resolve** each channel's device id to a part (below).
2. **Store** every output file's bytes outside any lock; on any failure every byte stored so far
   is deleted and the job fails `filing_failed`. Nothing is deleted silently otherwise.
3. **In one transaction**, under the project lock: the project cap is refused again (`project_cap`:
   it may have filled since the upload); one artifact row a file (`bench.recording` for a telemetry
   segment, `bench.run_sensor` for a sensor segment), each retained; the manifest with its stored
   ids and one `PartEvidence(entity_id, name, device_id)` a mapped device; the subject `{kind:
"recording", part_ids: <the mapped parts>, source: "recording"}`, or with an upload `robot_id`
   `{kind: "robot", root_id: robot_id, part_ids, source: "recording"}`; the summary with **origin
   `recorded`**, status `truncated` when a stop word is set else `completed`, the name the file name
   without its extension (one line, at most 120, else `Recording <date>`), no sessions; the record's
   roots are each mapped part's robot (else the part itself), or with a `robot_id` that robot;
   **`real=True`**, so its unmapped channels are the importer's alone ("Per viewer"); the final save
   with the `recording` attr and its `source` (below). A failure rolls back and deletes the stored
   bytes, unless the final save ended while its COMMIT was in flight (`kept_in_doubt`: the commit
   may have applied, so its run would name them). Then nothing is deleted (no segment, no sensor
   file, no manifest) and every kept key is logged, at most 64 to a line, in the line's own message
   (`recording filing in doubt, bytes kept: run=<id> project=<id> chunk=<n> of=<chunks> n=<total>
keys=<key>,<key>,…`): the console sink drops every `extra`, so the keys are in the words it
   writes. The job still fails `filing_failed` at stage `filing`, and the runner then looks for the
   run, as it does for a filing cancelled after its commit. When the run exists, the job and its
   `bench.recording_import_failed` event name it and the run is judged `failed` within the failed
   mark's 30 s bound; the check for the run and that mark hold the run's judging turn, so a re-judge
   order for that run waits until the mark is decided. When the run does not exist, the job names no
   run, and the kept bytes have no row: they count toward no cap, no sweeper removes them, and they
   are found only through the logged keys. Two accepted corners, both of the database trouble that
   puts a COMMIT in doubt: when the check for the run cannot itself be read (logged `recording
import run not checked`), the job keeps its run id, so a run id that 404s is possible when the
   commit had not applied; and when the failed mark cannot be saved inside its bound (logged, given
   up, never retried), an applied commit's run reads `pending`. A filing cancelled (a shutdown)
   before its final save began deletes every stored byte; one cancelled inside the final save waits
   for that save: if it commits, the run and its bytes stay; if it ends while its COMMIT is in
   flight, every byte stays, logged the same way; if it fails before its COMMIT, every byte is
   deleted. The cancellation is raised after. A delete that fails is logged with its key (`recording
filing cleanup failed: run=<id> artifact=<key> error=<type>`). A cancel that lands while a FAILED
   filing's bytes are being deleted waits for the deletes to end and is raised then, so no stored
   key is left behind by a shutdown at that moment. The deletes have no bound of their own beyond
   the store's (one delete a key: at most 2,048 segment and sensor files plus the manifest): a store
   that hangs holds the shutdown here.
4. The run never names a hidden part (resolution reads only what the importer may see); a run with
   a mapped hidden part is hidden like the part (its roots decide, as for every run).

No reference check (the manifest is the server's own), no export step, **no write-up** (an import
has none: its regenerate is 409 `not_a_session`), no `.solus` filing. A recording counts toward the
project's 20 GiB; it is kept, and there is no delete in P6.

**Mapping channels to parts** (`livebench/recordings/recording_mapping.py`, under the caller's
scope): a device id resolves to a part whose `external_ref` equals it, or whose `attrs.sim_aliases`
holds `{"provider": "ros2", "device_id": <it>}`, among the live parts of a part kind of the project
the caller may see. With a run robot a match must be a part of it; without one any visible part
(the desktop sends no robot in P6). Two or more matches for one device leave it raw; one part
matched by two devices keeps the first in channel order (a part takes one channel a recording).
For SOL, an unmapped channel lists at most 3 candidate parts whose normalised name equals its last
segment (read-only). The survey hint: the robot whose surveyed `ros_topic` rows (onboarding's)
match the most of the recording's topics and types, strictly more than any other, is stored as
`robot_hint`; it is shown, never applied, and never maps a part.

**`refile_mapping`** (after an approved `bench.map_channel`, bench-tools.md §9, run by the job
runner before the re-judge): as the member, under the project lock and the record's row lock, when
the device is still an unmapped channel of the run, the part is still a valid target and no
evidence holds the part or the device, it adds the part's `PartEvidence` for the device, sets that
channel's `part_id` in `recording.source`, and saves with the part's root (the save restates the
subject's parts). It writes nothing, answering false (logged), when any of that no longer holds;
when the manifest already holds that evidence (a repeated approval) it writes nothing and answers
true, so the re-judge runs. It runs as the member who approved the card, under that member's own
scope: a run or a part that member cannot see is never written, and no recorder-only rule applies:
any member who can see both may map a channel.

### The offline judging

`livebench/recordings/recording_judge.py:judge_recording`. **Once, before play**: the same window
evaluator and the same signal rules as a live session, over the recorded seconds from `started_at`
to `ended_at`, every mapped part in view at every tick (so the gap clock matches live). It ticks
every recorded second that holds a packet and the first 92 seconds of a silence, then once a minute
and at the last second: only the stream-gap rule reads the clock, and its timeout is at most 90 s,
so it fires at the same recorded instant as it would live; a gap on a channel slower than one
sample in 30 s shows up to 60 s late. The run's telemetry segments are read one at a time, only the
mapped devices.

- **Limits only, no learned bands**: the view has no owner, so no learned band is loaded; a part
  is judged against the limits it states (Q2(a): static limits). No narrator, no notice, no event ring
  marker reaches anyone (its ring is private), and no model is called.
- **Bounded**: at most 6 h of recorded time (a stored run longer is refused, `judged: "failed"`,
  before its first tick), at most 256 parts, under its own 900 s wall clock (`JUDGE_WALL_SECONDS`),
  which bounds reading the run and the drive; reading back the findings and the final save come
  after it. The save of `judged: "failed"` is bounded at 30 s (`_RJ_MARK_SECONDS`): one that
  cannot save is logged and given up, so a cancellation always ends.
  The evaluator's CPU budgets are off (they would skip rules mid-recording); the tick and wall
  bounds replace them.
- **Every part is its own root**, so no robot is written: nothing is written on a robot, a part, a
  survey row or an edge.
- **Findings** are raised through `raise_finding` with `evidence.recorded: true`,
  `evidence.session_id` the run id and `bucket` the run id (findings.md §2a). A recorded finding's
  `first_seen` and `last_seen` are the judging's wall clock; its `occurrences` are at recorded
  times, and the scrubber's marks read only those. During the drive the judge reads back the rows it
  raised every 8 ticks and keeps their windows (as a live run's checkpoints do), so a condition
  longer than a row's 20 evidence items keeps its first window. At the end it reads them back by the
  run, outside the project lock, leaving out every look's row (`rule_id` `sol_look`: a look enters a
  run only through its recorder's `file_look_finding`, and one the manifest already holds is kept
  across a re-judge), and keeps those whose times overlap the recorded span or the wall clock from
  the run's filing to now (a simulated-time bag rebased at conversion, or a robot whose clock is
  ahead, keeps its findings, and every judging of the run keeps and counts the same rows). It then
  merges them into the manifest's `findings` by finding id (at most 64), with `source.judged:
"done"` and `judged_parts` (each mapped part's unmet and set-aside rows, decision 33). A failure,
  or a cancellation (a shutdown) before the `done` save committed, saves `judged: "failed"` and
  keeps what the run held; a cancellation after that commit leaves the run `done`. The failed mark
  decides under the lock from what this judging's `done` save wrote: that save notes, as its COMMIT
  begins, the artifact id it is making the run's checkpoint, and the mark leaves the run alone only
  when an artifact row with that id exists in the run's project (retired or not), which covers a
  commit whose reply a cancellation or a lost connection took. Another writer moving the checkpoint
  (a recorded look's filing) proves nothing: a re-judge that starts from an earlier `done` and fails
  or is cancelled before its own commit still ends `failed`, and the findings and parts counts it
  held are not reported. A judging whose `done` commit applied but raised answers `done` with what
  that save held. The mark keeps its own 30 s bound; the shielded drop of a failed save's bytes can
  add at most 10 s after it. A cancellation that lands while the mark is deciding waits for it
  within that bound. When the runner's backstop fires meanwhile, the job and its
  `bench.recording_judged` event follow what the mark decided, so a `done` commit that applied but
  raised ends the job `done`. A shutdown ends the job `interrupted` with no
  `bench.recording_judged`, and the run keeps what the mark decided. A mark that cannot decide in
  its bound is given up and the job fails, even if the commit had applied. The evaluator's drive
  reads the graph in the system view, as a live session's evaluator does; the judge's own reads stay
  the importer's.
- **Never live state.** A live raise on the same part has another bucket (the live session's id),
  so another row: the judge never touches a live finding and a live raise never touches a recorded
  one. A mapping judges only the newly mapped part again.

### What a converted run states

The record's `recording` attr (`RunRecording`) gains `source`, the file a converted recording came
from; `null` for every recorded session. It is never answered by the run detail; it is read only by
the topics read, per viewer.

```text
  RecordingChannel (FrozenModel)            # one device of the converted run
      device_id: str (1..512, the channel name pattern)
      topic: str (1..256, the channel name pattern)
      type: str (1..128, the channel name pattern)   # "pkg/msg/Type", "solus.TelemetryPacket", another file's type
      kind: "scalar" | "camera" | "lidar" | "raw"
      count: int >= 0                       # messages of this channel the run took
      rate_hz: float 0..1,000,000 | None    # count / (last - first); None under 2 messages
      first_at: AwareDatetime | None
      last_at: AwareDatetime | None
      signals: [SignalName] (at most 256)   # scalar channels only
      reason: RawReason | None              # set exactly when kind == "raw"
      part_id: UUID | None                  # the part it resolved to at filing or by a mapping; None: unmapped

  RawReason = "no_definition" | "undecodable" | "not_numeric" | "too_many_signals" | "no_key_unit"
              | "name_refused" | "empty"

  RecordingJudged (FrozenModel)             # what the offline judging could not check, per mapped part
      part_id: UUID
      unmet: int 0..256
      set_aside: int 0..256

  RecordingSource (FrozenModel)             # the file a converted run came from
      file_name: str (1..255)
      format: "mcap" | "ros2_db3"
      bytes: int 64..512 MiB
      duration_ms: int 0..6 h
      rebased: bool = false                 # its first time was before 2001: placed at the import's start
      channels: [RecordingChannel] (at most 256; sorted by device_id, each device once)
      channels_cut: int = 0                 # channels past 256, named nowhere
      names_refused: int = 0                # topics or joints whose names failed the grammar, named nowhere
      messages_late: int = 0                # older than the reorder window let through, dropped
      stop: "session_cap" | "segment_limit" | "message_limit" | "duration_limit" | None
      judged: "pending" | "done" | "failed" = "pending"
      judged_parts: [RecordingJudged] (at most 256)
      robot_hint: UUID | None               # the robot whose surveyed topics match best (shown, never applied)
      robot_hint_overlap: int = 0
```

A source that would encode past 256 KiB is cut at the channel list's tail and counted in
`channels_cut`.

### Data events

| Event                            | When                                                                | Payload                                                                |
| -------------------------------- | ------------------------------------------------------------------- | ---------------------------------------------------------------------- |
| `bench.recording_import_started` | the 202                                                             | `{import_id, format, bytes}`                                           |
| `bench.recording_import_refused` | a refusal at the project cap, the spool or the body (steps 6, 7, 9) | `{reason}`                                                             |
| `bench.recording_imported`       | the job is `done`                                                   | `{import_id, run_id, format, channels, mapped, findings, duration_ms}` |
| `bench.recording_import_failed`  | the job is `failed`                                                 | `{import_id, run_id or null, reason, limit or null, stage}`            |
| `bench.recording_judged`         | a judging ends                                                      | `{run_id, parts, findings, pass: "import" or "mapping", failed}`       |
| `bench.channel_mapped`           | an approved `bench.map_channel`                                     | `{run_id, part_id}`                                                    |

Plus `rate_limit.exceeded {budget, retry_after_seconds}` for every rate refusal of the upload
(`recording_import_in_flight`, `recording_import_queue`, `recording_import_bytes`,
`recording_import_bytes_user`). Each is emitted server-side, in its own short transaction as the
job's user: ids, fixed words and counts only, never a topic, a type, a file name or a value.

## A robot computer's recording (SOLUSDEV-330 P10)

**Authority:** ADR-044 item 4 (the robot records only between Record and Stop) and item 5; ADR-034
as amended 2026-11-23 (the recordings on the robot computer: "A recorded run is kept under
`~/.solus/recordings/<run id>/` (directory 0700, files 0600), at most 512 MiB a run and 2 GiB in
all, and is never written below 1 GiB of free disk. Solus deletes a recording's file only after it
copied it and checked its digest, or when the person deletes it; a recording a crash left behind
is shown to that person at the next start with Pull and Delete and is never deleted on its own.").
The link, its control protocol and the streamer are [bench-sessions.md](bench-sessions.md) §17.

While a run records a session with a robot link, the robot keeps the full-rate copy (MCAP, video
as encoded) within caps. After the run stops, Solus pulls it with ranged, resumable,
digest-checked reads over the streamer's own SSH channel, converts it with P6's converter and files
it into the run. A recording a crash left is offered as Pull or Delete, never deleted on its own.

### On the robot

Only between `record` and `record_stop` (bench-sessions.md §17.7). `~/.solus/recordings/<run id>/`
holds `meta.json` (`{v: 1, run, started_us, link_id}` written first) and segments `000000.mcap`,
`000001.mcap`, ..., each closed with its footer when cut (60 s or `ROBOT_SEGMENT_BYTES`), so a
crash loses at most the open segment. The streamer's writer (standard library) writes MCAP version
0 records unchunked: Header (profile `ros2`), Schema (the schema encoding and the full definition
text the reader gave, both as data), Channel (the message encoding word, topic), Message;
DataEnd; a Summary with Schema, Channel and Statistics records and a Footer.

- **What is recorded on the robot**, three channel kinds: ROS messages as received (raw; never a
  raw `Image`, which is encoded on the robot and recorded as video); video units as
  `CompressedImage` messages with `format` `"h264"` (P6's converter then passes H.264 through,
  structure-checked only); telemetry-library lines as P6's accepted Solus export channel (`json`,
  schema name `solus.TelemetryPacket`, device id `/solus/lib/<id>`).
- **What is not**: VP8 video, JPEG stills and CAN frames.
- **Caps.** Before `record` and before every new segment, `statvfs` must leave `ROBOT_FREE_FLOOR`
  (1 GiB) after the segment, the run must stay under `ROBOT_RUN_CAP` (512 MiB), and every run
  folder under `~/.solus/recordings/` together under `ROBOT_TOTAL_CAP` (2 GiB). A refused `record`
  answers its reason (`run_cap`, `total_cap`, `disk`, `busy`); a cap reached mid-run stops the
  robot's recording (`counters.rec.reason`) and the session goes on. Nothing is deleted except by
  `rec_done` (a pulled, digest-matched segment; the folder goes only when nothing unpulled remains,
  so a crash's `.open` segment stays) or `rec_delete` (the person's Delete, R4).

### While recording, on the laptop

The record poller (`livebench/robot_link/link_recording.py:LinkRecording`) is attached to each
robot link once after `opened` (the link's `recording_factory`, which the bench's `LinkRunner`
passes as `state.robot_pulls.recording_for` when the app has one). Every 0.5 s it asks whether its
session is recorded into a run (`RunCaptureManager.recording_of(session_id)`):

- When it is, and the run is recorded by the person who connected the robot computer, the poller
  sends `record {run}` and, at the same moment, tells that run's recorder to skip the full-rate
  writing of the link's robot-recorded device ids: its ROS topics, and the telemetry-library lines
  that arrived on that link (a library id is owned by the first computer of the session to send
  it, or, for lines that came before the session tapped its links, by the computer it opened
  first; another computer's lines of it are refused at its link and never reach the run's laptop
  recording), and, as a second guard, only an id no other link of the session folds or lists (a
  ROS topic another link lists is written by the laptop for every computer, since this robot never
  read the other computer's lines) (`RunRecorder.skip_devices(link,
predicate)`, one skip a link: a skipped packet is counted in `robot_recorded` and still feeds the
  overview and the sample; a predicate that raises writes the packet). The robot records only what
  it reads after it took `record`, so when it answers ok, what was skipped while `record` was on
  its way is counted as a drop with a gap (the pulled copy fills only the part after the robot took
  `record`), and from then on a packet
  placed before that answer, or never placed on the session's axis, is written by the laptop.
- A teammate's run of that session records nothing on the robot: the poller sends no `record`, and
  the laptop writes every device and keeps the link's H.264, as below.
- A run has one robot copy (`RunRecording.robot`): when a session holds two robot computers' links,
  the first computer whose `record` is pending or taken holds the run; while it does, another
  computer is sent no `record`, its devices are written by the laptop, except a library id the
  computer holding the run owns, whose lines from it are refused at its link, and its H.264 handed
  to the run's video sink, and its stop never touches the first computer's copy. A computer whose
  `record` was refused holds nothing, so a later computer's poller may take the run.
- When the run's robot copy comes from a computer whose link refused a library id (another
  computer of the session owns it), the pull leaves that id's overview rows out (the live row
  stands), but the copy's segments still hold its lines, so the run's full rate sees that id from
  both computers (the owner's lines from the laptop segments, the refused computer's from its copy,
  on its clock offset; they are not duplicates, since those lines were refused at the laptop), and
  `written`, `bytes` and `devices` count them. A Pull started after the run's entry is gone
  (`pull_now`) files the id's rows as well. Ownership never moves for the session's life: when the
  owner's link ends, the other computer's lines of the id stay refused.
- A refused `record` (or a robot recording stopped on a cap, `counters.rec.reason`) clears the skip
  at once AND hands the link's H.264 units to the run's video sink from then on
  (`RunCaptureManager.video_sink(session_id, stream)`, as the media socket does), so the run keeps
  what the laptop has. While the robot records, robot video units are never handed to the run's
  video sink. What the laptop skipped for the robot since the robot last reported that it records,
  before a refusal or a robot cap, is counted as a drop with a gap, never as recorded, also when
  the refusal or the cap is learnt at the run's stop: the run's final save first waits (up to 6 s)
  for each robot link's answer to `record` and then to `record_stop` (whose `stopped` cap word, or
  the robot's last `counters`, also becomes the pull's `stopped_reason`); a link not settled by then
  has what it skipped counted as a drop with its gap.
- When the run stops (`recording_of` answers None, or the run's final save asks first),
  `record_stop` is sent once, and the poller hands the run to `RobotPulls`; a link that ends while
  its stop's `record_stop` is in flight still closes the run's video sinks and hands the run over,
  once.

So while the robot records, the laptop keeps no full-rate copy of the robot's channels: a run whose
pull is never done has those channels' overview and sample only, and, for a run recorded by the
person who connected the robot computer, the robot keeps the full copy for Pull or Delete.

### `RunRecording.robot`

`RobotPullOut`, defined in `livebench/runs/recording_types.py` beside `RunRecording`:

```text
  RobotPullOut {brain_id: UUID | None,
                state: Literal["waiting", "pulling", "converting", "filing", "done", "cancelled", "failed", "left", "deleted"],
                bytes_done: int, bytes_total: int, segments_done: int, segments_total: int (<= ROBOT_SEGMENTS),
                stopped_reason: Literal["run_cap", "total_cap", "disk", "session_cap", "project_cap", "digest",
                                        "unreachable", "converter_failed", "cancelled"] | None,
                filled_ms: int, filled_gaps: int (0..ROBOT_FILLED_GAPS = 10,000; a larger count is stored as the bound),
                updated_at: AwareDatetime}
```

Across a resumed Pull, `bytes_total` stays the run's total: the bytes already filed are the stored
`bytes_total` less what the robot lists now; bytes held in a `.part` or fetched again count once
in `bytes_done`. The robot's listing is untrusted: its bytes are clamped to 0 through the project
cap and its segments to `MAX_SEGMENTS`; `bytes_done` never passes `bytes_total` and never falls
below what was filed before; every stored value is validated. A clamp deletes nothing.

`deleted` is an end state: the run's copy on the robot computer was removed by the person's own
R4. Nothing else sets it; caps never delete. Its other fields stay as they were, and the run read
shows it to whoever may read the run, with `brain_id` null for a reader from whom the robot
computer is hidden.

`RunRecording.robot_rows` (P10-19), stored beside `robot`: a mark (16 hex of SHA-256 over device
and signal) of each overview row whose count a robot copy's filing set; a later segment, in any
pull, adds its count to such a row instead of replacing it. At most 4096; written in the filing's
own save; left out when none; never answered (the run detail answers it as absent).

The desktop's strict run decoder holds `recording.robot` with this shape: an unknown key, a
missing key or a value out of bound refuses the whole run.

`RunRecording.robot` is `None` for every run without a robot copy. The run detail answers it to
anyone who may read the run (counts and words only), with `brain_id` null for a reader from whom
that SSH brain is hidden (hardware not in the graph is its onboarder's, hardware.md §1a); the run
detail (`runs/router.py:get_run`) passes the stored recording through `pull_filing.robot_seen`
under the reader's bound scope.

### `RobotPulls` and the gate

`RobotPulls` (`livebench/robot_link/link_recording.py`) is built in
`bench_app_wiring.wire_bench_evidence` from `state.sessionmaker`, `state.bench_local`,
`state.bench_runs` and `state.artifact_store`, and set as `state.robot_pulls`; it is absent where
`state.bench_local` is None (a hosted API) or `watcher_wanted` is false. Every pull is gated before
ssh is spawned, in its own `state.sessionmaker()` session: `ssh_hosts.target(session, project_id,
recorder_id, state.bench_local, brain_id)` (owner of this machine, may see the brain, connected
it) for the run's recorder, the root login refused. R2 calls `RobotPulls.pull_now(project_id=,
run_id=, user_id=, robot=<the run's stored recording.robot>)`, which answers a `PullOutcome` word
in this order: no copy (`robot` or its `brain_id` null) `no_robot_recording`; the run already held,
or another pull of the same person in flight, `pull_in_flight`; the same gate for the caller in its
own session (its own refusal reaches the route as onboarding's error; a root login
`source_unavailable`); the rate (`rate_limited` with `retry_after_seconds`, the event committed
first); the spawn (`streamer_missing` when the robot has no streamer, else `source_unavailable`);
else `started` (state `pulling`). A person's Pull schedules no write-up. `RobotPulls.cancel(run_id)`
answers `cancelled` or `not_pulling`. The automatic pull goes through the same steps: a failed
gate, a root login or a failed spawn stops it `failed` with `unreachable` and nothing spawned; past
the rate or behind another pull of its recorder it stops `left` (the robot keeps its copy for a
Pull), and its write-up is scheduled then.

### The pull

`livebench/robot_link/pull_client.py`: its own control-only streamer process (mode `pull`:
bench-sessions.md §17.5), so a pull outlives the session.

- `rec_list` (names and sizes against their grammar and `ROBOT_SEGMENT_MAX`, their sum against
  `ROBOT_RUN_CAP`, else `refused`), then, for each segment in name order, `rec_read` ranges of
  `REC_READ_MAX` into `<spool>/robot/<run id>/<name>.part` (0600 in 0700 directories under the run
  spool `RunCaptureManager.spool_dir`, a server-made path, opened with `O_NOFOLLOW`, never a name
  from the robot except the grammar-checked segment name). Each range's SHA-256 is checked, its
  `offset` equal to the bytes held, its length at most what was asked; at the end the whole file's
  SHA-256 equals the listed one, then the `.part` is renamed.
- A digest mismatch discards the `.part` back to its last verified range boundary (it keeps a side
  file of verified offsets, at most 1,024 entries) and stops with `digest` after two retries.
  Resume after an interruption or an API restart starts from the `.part` file's verified length.
- **Budgets.** The run's `RecordingBudget` counts every byte pulled; the project cap is checked
  before the pull and before each segment as `run_recorder.recording_bytes_used(db, project_id)`
  plus the bytes of every `.part` the project's pulls hold, against `PROJECT_RECORDING_CAP`
  (`project_cap`); past the run's budget the pull stops with `session_cap` and the robot keeps the
  rest for Pull or Delete.
- **The laptop's partial files.** A `.part` and its side file are removed when their segment is
  filed, when the pull stops with `digest`, `failed`, `converter_failed` or `project_cap`, when the
  run is deleted, and by a sweep of `<spool>/robot/` at API start and every hour of any `.part`
  untouched for `PULL_PART_TTL_S` (24 h). The sweep skips a file that vanishes while it scans, and
  removes a run's folder only when it emptied that folder or the folder is untouched for that time,
  so a live pull's folder, empty between segments, stays; a pull makes its folder again before each
  segment. A failed sweep pass is logged and the next hour's pass runs. A cancelled pull (R3) keeps
  them for a later Pull within that time. Every disk call of a pull runs in a thread that a cancel
  waits for, so a part's files are closed once, after the thread ends. On every end (done, stopped,
  failed or cancelled) the pull's control (its ssh process) is closed after the drop; a drop counts
  the files it could not remove, and counts a run folder it could not list (EACCES, EIO) or, with
  nothing else refused, could not remove, as one; when the count is above 0,
  `robot_link.pull_drop_failed: run=<id> files=<count>` is logged and what stays is left for the
  sweep (a sweep goes on past a folder it cannot list); the pull still answers its end. Every byte the laptop holds under `<spool>/robot/` for the
  project's runs (any member's pull, a cancelled or interrupted pull's kept parts included) counts
  against the project cap, re-read at each check.

### The merge

`livebench/robot_link/pull_filing.py`. Each verified segment goes through P6's
`converter.run_converter(path, run_id=..., format="mcap", work=..., out=...)` unchanged, one at a
time per process (P6's rule: one conversion a process; the pull waits behind an import).

- The `Converted` answer's telemetry segments are filed into the run as further
  `RecordingSegment`s (index after the run's last; bytes stored only when their SHA-256 equals
  `Converted.digests[file]`), its camera rows as sensor rows (`producer` `recording`, as P6), and
  the run's overview rows of the robot's devices are replaced by the converted ones: the copy's
  count replaces the live one the first time any pull files that row, kept in the stored recording;
  later segments, of this pull or a resumed one, after a restart or after the robot removed what an
  earlier pull filed, add theirs. Every span
  that the live overview of a robot device had as a gap and that the pulled copy now covers is
  merged with the spans it overlaps or touches, across all the robot's devices and signals;
  `filled_gaps` is the number of merged spans and `filled_ms` their total length (one second lost
  on forty signals is one gap of one second).
- **The seam** is the one `import_filing.py` uses to change a saved run: in one
  `state.sessionmaker()` session, with the run's recorder's read scope bound, `lock_project`,
  `store.record(..., lock=True)`, `store.load(...)`, the new manifest and `RunRecording` built in
  `pull_filing.py`, then `store.save(..., final=True, roots=<the run's stored roots>,
recording=<the new RunRecording>)`; the artifact bytes of each segment are stored first and
  dropped if the save fails.
- **Who sees the filed data** (hardware.md §1a): the filed devices go through the same manifest as
  a live run's, so `run_visibility.recorder_only_devices` keeps every unresolved robot device the
  recorder's alone, and `load_visible` drops hidden parts for every other reader.
- **Times.** Robot times are placed by the converter on the recording's own axis; the live run's
  axis is the session's: the converted segment's `from_at`/`to_at` are shifted by the session's
  last known offset of that brain before filing, and the producer time inside stays as recorded.
- **A segment filed once.** Each output file of a pulled segment is stored under an id derived from
  the run and the segment's SHA-256 (`uuid5(run_id, "robot/<sha256>/<name>")`). A segment the run
  already holds (filed before its `rec_done` was answered, then cancelled or cut off) is not stored
  or merged again; `rec_done` is still sent, so the robot removes its copy. Such a segment adds
  nothing to the pull's `filled_gaps` and `filled_ms`: a resumed Pull counts each filled span once
  (the stored copy's counts plus only what this pull filed). (K34 a)
- **Only its own robot's parts.** A copy is refused whole (`converter_failed`, check
  `foreign_device`) when any of its devices, overview rows or sensor rows names the device id of a
  run part that its robot did not hold while the run ran (a `contains` edge from the robot that
  existed between the run's start and end, read from the graph's history: a part deleted or moved
  to another robot since the run still counts as the robot's, and a part the robot came to hold
  only after the run does not). A run with no robot holds none. Device ids that are not run parts are filed as before. (K34 b)
- **A camera lands on its part.** A copy's camera row whose topic a run part answers (its `ros2`
  alias) while the run keys that part by another device id (the live link keys an image channel by
  the part's `external_ref`) is filed under the run part's device id; any other row stays as
  recorded. The robot is untrusted and the work is bounded: the topics are read in one statement
  from the run's own parts (parts its robot held while the run ran, live, in the recorder's scope;
  a topic two of them answer maps neither), only camera rows are considered, the first
  `MAX_CAMERAS` (4) device ids in name order, and a part takes one row of the copy (a row the copy
  already keys by it, else the first topic to it). A topic of another robot's part or of a part
  the recorder cannot see stays as recorded; K34 b's check runs after the rename.
- Live findings stay as raised; nothing is judged again. `rec_done` is sent per filed segment.

### The write-up waits

`bench_app_wiring.wire_bench_evidence`'s `state.bench_runs.on_stopped = state.write_ups.schedule`
becomes `on_stopped = robot_pulls.after_pull(state.write_ups.schedule)`: a run with no robot copy
schedules at once (as before); one with a copy schedules when its pull ends (any end state) or
after `PULL_WRITE_UP_WAIT_S` (600 s), once. A pull that ends after the write-up was written
schedules no second model call: the run's pull line says
`Pulled after the write-up: regenerate it to include the robot's recording`, and the person's
existing Regenerate writes it on demand ("What SOL writes on stop"). That line is derived, not
stored: it shows when `recording.robot` is in an end state and its `updated_at` is later than the
write-up's `generated_at`. A robot copy never handed over or never stopped is settled by
`PULL_WRITE_UP_WAIT_S`: one handed over whose capture is gone is pulled, one still recording waits
another bound, and one never handed over is left for a Pull.

**Shutdown.** At shutdown the pulls close before the write-ups: from then on nothing starts (no
`record`, no pull, R2 answers `source_unavailable`); each pull in flight is cancelled and given up
to 5 s to store its end state and schedule its write-up; one still running after that (in its
filing, or still opening) is cut and stored `left` (the robot keeps its copy for a Pull), its state
flush bounded at 5 s, written up once, and its control's process ended; one cut while storing its
end state stores that end state with one more write bounded by the same wait; a run not yet pulling is
stored `left` (the robot keeps its copy for a Pull), its state written once, and written up (one
whose `record` was never answered is only written up); a link's later hand-over spawns nothing; a
run that ended meanwhile (its `record` refused) is not ended twice, and closing never raises.

### Leftovers

The hello's `leftovers` (at most `LEFTOVERS_MAX`) are shown to the person only for runs of this
project that this person recorded (`recorded_by`) and that this person may read; the rest are
counted, not named (`N other recordings use X MB on this computer`, R1 in bench-sessions.md
§17.12). A leftover whose `started_us` no date can hold is not named; it is counted in `others`
with its bytes. `others` and `others_bytes` stop at 2^53-1. R1 never answers 500 for a robot's
values. Nothing is ever deleted on its own.

### Routes: R2 to R4

All under `/api/v1/projects/{project_id}`, with every rule of the bench's routes (authenticated,
verified, the member role, team-scoped, 404 for another team's project and for an unknown or hidden
row alike, strict bounded input). Each is refused on an API where `watcher_wanted(app_env, local)`
is false (`503 source_unavailable`), and each is owner-only where it names a robot computer: the
caller must pass `ssh_hosts.target` for the brain (owner of this machine, may see the brain,
connected it: `ssh.by`). They are mounted on the robot link's router, inside
`bench_app_wiring.mount_bench_routers` (bench-sessions.md §17.12).

| Route                                                             | Answer                                               | Errors                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| ----------------------------------------------------------------- | ---------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **R2** `POST /bench/runs/{run_id}/robot-recording/pull` (no body) | 202 `{state}`                                        | 404 unknown, another team's, a run the caller cannot read, a run the caller did not record; 409 `no_robot_recording` (the run has no stored robot copy, the copy names no computer, or the copy reads `deleted`), `pull_in_flight`; 429 `rate_limited` with `Retry-After`; 503 `streamer_missing`, `source_unavailable`; 409 `pull_in_flight` also while the run's delete runs; 503 `source_unavailable` also where the app holds no `RobotPulls`; the gate's own refusal as onboarding's error |
| **R3** `POST /bench/runs/{run_id}/robot-recording/cancel`         | 200 `{state}`                                        | 404 as R2; 409 `not_pulling` (also for a run with no robot copy); 429 `rate_limited` with `Retry-After`; 503 `source_unavailable`; the gate's own refusal as onboarding's error                                                                                                                                                                                                                                                                                                                 |
| **R4** `DELETE /bench/runs/{run_id}/robot-recording`              | 200 `{removed: int}` (segments removed on the robot) | 404 as R2; 409 `no_robot_recording`, `pull_in_flight` (a pull holds the run, or another delete of it runs); 429 `rate_limited` with `Retry-After`; 503 `streamer_missing`, `source_unavailable` (not reached, or a root login); the gate's own refusal as onboarding's error (for example 409 `ssh_not_connected`)                                                                                                                                                                              |

R2: a copy that reads `deleted` answers 409 `no_robot_recording`, as does a run with no copy. R4:
when the robot answers its removed count, the run's stored `recording.robot` is set to `deleted`
under the project's lock. If that write fails, it is logged by its error's type and R4 still
answers `{removed}`. A copy already `deleted` answers 409 `no_robot_recording`.

R2 and the automatic pull share, in `RobotPulls`, `PULL_STARTS_PER_MINUTE` (4) pull starts a person
(a sliding minute, in process, counted after the gate immediately before ssh is spawned) and one
pull in flight a person; R3 and R4 together allow 30 a minute per person (a sliding minute, in process); past it
`rate_limit.exceeded {budget: "robot_recording", retry_after_seconds}` is committed in its own session
before the 429. R4 sends `rec_delete {run}` over its own control-only streamer (mode `pull`, launched
through `RobotPulls`' control seam after the gate) and answers the robot's `rec_deleted.removed`;
nothing is said deleted when the robot does not answer. R4 is asked
first, inline, on the desktop with the concrete action
(`Delete the recording from <date> on <computer> (340 MB)? It cannot be undone.`); SOL has no tool
for it.

### Data events

| Event                           | When                   | Payload                                                              |
| ------------------------------- | ---------------------- | -------------------------------------------------------------------- |
| `bench.robot_recording_pull`    | each pull state change | `{run_id, brain_id, state, bytes_done, bytes_total, stopped_reason}` |
| `bench.robot_recording_deleted` | R4                     | `{run_id, brain_id, removed}`                                        |

Plus `rate_limit.exceeded {budget: "robot_pull", retry_after_seconds}` for every refused pull
start, and `rate_limit.exceeded {budget: "robot_recording", retry_after_seconds}` for every refused
R3 or R4, emitted and committed in its own short session before the refusal. Each is emitted
server-side: ids, fixed words and counts only, never a topic, a path, a host name or a value.

## Looks at a recording (SOLUSDEV-330 P7)

`bench.look {run_id, at_ms, part_id?, question?}` (bench-tools.md §10) has SOL look at a
recording's pictures at one moment, with the numbers of the same moment and, when the recording
has a lidar, a snapshot of it as numbers. The look itself, its guards, its evidence and its
events are the live look's (bench-sessions.md §16); this section says what a recording supplies
(`livebench/looks/look_recorded.py:recorded_look_request`). Any member who may read the run may
look at it; a teammate may never look at a live camera they do not hold (decision 38, 7.2: "owner
live, team recordings"). On a hosted API a recording's pictures go to the configured vision
provider under the camera's visibility.

- **The run, as the viewer.** `store.record`, then `run_visibility.load_visible`: a hidden or
  another team's run is `not_found`. Everything below reads the VISIBLE manifest, so a camera, a
  lidar or a part hidden from the viewer gives them no picture, scan or number.
- **The camera.** The visible manifest's `camera` row with a segment for `part_id` (its part's
  device), else the first such row; none is `no_picture`.
- **The axis.** `at_ms` counts from the run's `summary.started_at` (the frames route's axis and
  the scrubber's). The numbers' window axis starts at `run_signal_reader.recorded_origin(visible)`,
  which can be earlier than `started_at`: the numbers are read at `at_ms + (started_at -
recorded_origin)` in ms.
- **The pictures P6 stored.** A camera row whose `segment.codec` is `image/jpeg` or `image/png` is
  read with P6's image-unit reader (`sensor_frames`) over `[at - 1 s, at + 1 s]`, within its
  bounds; the units nearest the moment, 1 s before and 1 s after go through the look's still check
  (bench-sessions.md §16.1), at most 3.
- **H.264.** A row whose codec matches `avc1.*` (P5's recorded camera video) is read by Solus's
  own decode-only ffmpeg build (decision 43) where the API names it (`bench_look_decoder_bin`),
  answered in fixed words otherwise (`h264_unavailable`: "This recording's video is H.264, which
  Solus cannot read on the server yet. SOL can look at it live, or at stills kept with a
  finding."), with no model call. The decoder's other refusals (too long, timed out, failed, an
  output refused) are `no_picture`, each with no model call; each decoded still goes through the
  still check like any other.
- **The lidar snapshot as numbers.** The visible manifest's `lidar` row nearest in time, its scan
  at or before the moment through P6's scan reader, made into numbers: the closest range, its
  bearing, and the least range in each of 12 sectors of 30 degrees (`scan_numbers`). None: the
  block says `"no scan"`. No lidar picture is sent.
- **The numbers' window.** `run_signal_reader.RecordedRunReader(...).window` (or
  `ManifestSignalReader().window` for a run with no segments) over the visible manifest, for the
  offered parts, from 2 s before to 2 s after the moment, 8 points; at most 64 channels.
- **Offered parts.** The camera, then the visible manifest's parts with signals in the window,
  at most 8.
- **The request.** `recorded = True`, the evidence's `session_id` the run id, the finding's bucket
  `<run>:<camera>:<asker>` (each member's look is their own row: a teammate's look never bumps,
  reuses or dismisses the recorder's), `scan_device` the device whose scan the look used, no
  `recording_run`, the robot the run's robot, else the camera part. Building the input, only a 404
  is `not_found`; any other error is `failed`, logged as a warning with its code. The read
  transaction ends before the decoder child runs.
- **Each reader's own 40 looks.** A recording's guard bucket is `(run_id, asker)`: each person who
  may read a run has their own 40 looks of it, so one reader cannot spend what the recorder can
  have SOL look at. The run's 8 MiB of kept stills and notes stays the run's, shared.
- **Counting.** A called look is counted `look` on the run (`store.count_run_call`), unless it was
  made inside a notice turn ("Model calls on a run").

**The finding, filed into the run only for its recorder.** A raised look writes one `sol_look`
warning marked `recorded: true` with `session_id` the run id (findings.md §2a and §5), so no live
reader lists it. It is filed into the run's manifest only when the asker is the run's recorder
(`str(asker) == record.attrs["created_by"]`), so the recorder's view of the recording lists it
(`look_recorded.file_look_finding`): under the record's row lock and the system view it loads the
STORED manifest (never the visible one, so no hidden part's rows are dropped), builds the row as
the import's last filing step does (`capture.run_finding_of`), cut on the recorded span AND the
look's wall clock (from the earlier of the run's start and the finding's `first_seen` to the
later of now and the run's end, as the offline judge cuts: a recording ahead of the server's
clock, or rebased long ago, keeps its look), merges it by finding id (at most
`MAX_RUN_FINDINGS`), and saves as the recorder, changing nothing but the findings (`created_by`,
`recorded_by` and every hidden part's rows unchanged). It answers false, logged, when the record
changed under it; the finding stays. **A teammate's look finding is read by id only**: it is not
filed (a save made for another person would make a reader a writer of someone else's run), it is
readable by id and by `bench.look {finding_id}` (its note by a reader for whom every part it
offered and its scan device are visible; a look asked with a question, as every `bench.look` at a
recording with `question` is, by its asker alone: bench-sessions.md 16.7), its answer reached the
asker's turn, and it is counted on the run; the record's attrs, its artifact id and every stored
row stay byte-equal, also across a later re-judge (the judge leaves every look's row out of its
read-back).

**The decoder (P7-22; its cache and its wiring P7-23).** Every API gives its look scheduler one
decoder: the cache below in front of the sandboxed child decoder, on the binary the setting names
and the recording spool. While an API names no binary, the decoder is off and every H.264 look
answers `h264_unavailable`, with no model call and no child.

- **The build** (decision 43; `scripts/build-look-decoder.sh`, run by hand on a dev box and by
  the API image's build stage, never by the API, a test or CI's test jobs): one `ffmpeg` program built from one pinned FFmpeg release (a 7.1.x
  release, its tarball's SHA-256 checked before unpacking), with every component off but H.264 in
  and JPEG out (the `h264` decoder, parser and raw demuxer; the `mjpeg` encoder; the `image2` and
  `image2pipe` muxers; the `select`, `scale`, `format`, `null` and `trim` filters; the `file` and
  `pipe` protocols), no network code compiled in (`--disable-network`), no external library,
  LGPL-2.1-or-later (no `--enable-gpl`, `--enable-version3` or `--enable-nonfree`). FFmpeg's own
  libraries are linked statically; it links dynamically against the C library only. The recipe
  checks every component name against the fetched source's own lists, then checks the result
  before installing it (its version line ends `-solus-look`, its only decoder is `h264`, its
  `configuration:` line holds `--disable-network`, it needs only the C library) and installs the
  LGPL's notice and a source note beside it. The API image builds it for its own architecture in
  a build stage and sets `SOLUS_BENCH_LOOK_DECODER_BIN=/opt/solus/look-decoder/bin/ffmpeg`
  (root-owned, not writable by the API's user).
- **The setting** `bench_look_decoder_bin` (`SOLUS_BENCH_LOOK_DECODER_BIN`, `core/config.py`):
  pinned, never looked up on `PATH`; unset (the default), missing, or not a regular executable
  file, the decoder is off. A binary that is not Solus's build (no `-solus-look` tag) is used only
  on `app_env == "dev"`, for local development, with one warning; on any other environment it
  answers `unavailable`.
- **What is decoded.** From the last key unit at or before the earliest wanted time (or the first
  key unit after it when none is before) through the last unit at or before the latest wanted
  time, never the whole file: at most 600 units, 4 MiB of input and a 10 s span (past any of
  them: too long, with no child); the decoder decodes forward from that key unit and keeps only
  the wanted frames, at most 3, downscaled to 640 x 360. At P5's one key frame a second, 3 stills
  over ±1 s decode about 45 frames.
- **The child's sandbox** (P7 spec B10, which replaces 6.B31's tolerance). The decoder runs in a
  child process (argv only, no shell, the pinned interpreter) that confines itself and then execs
  the one binary with a fixed argv. Three things must hold or nothing is exec'd and the look
  answers `unavailable` (fail closed, with one fixed word logged):
  1. **A seccomp filter** (`NO_NEW_PRIVS` first; it survives the exec). It is a deny list in two
     groups. Refused always: every socket call, a new process (a fork, a vfork, a clone that makes a
     process; a clone that makes a thread is allowed and the one exec of the binary is not a new
     process), `ptrace` and reading or writing another process's memory, `io_uring`, every `pidfd`
     call, the calls that make or enter a namespace, mount anything, read the mount table or list
     namespaces (`statmount`, `listmount`, `open_tree_attr`, `listns`), `memfd_create` and
     `memfd_secret`, the `inotify` and `fanotify` calls, kernel modules, keyrings, System V IPC and
     POSIX message queues, `perf_event_open`, `bpf`, `userfaultfd`, `execveat`, `setpriority`,
     `ioprio_set`, and the `fcntl` and `ioctl` commands that name an owner for a descriptor (the
     kernel would signal that owner on the child's behalf), the `ioctl` commands that change inode
     flags, version (ext4's own command included), block mapping or verity or a btrfs subvolume,
     `fallocate` and its `ioctl` spellings, an `open` or `openat` that truncates without opening for
     writing (access mode 0 or 3) (`EPERM`) and `openat2` (`ENOSYS`). Allowed only toward the child
     itself (its own pid, baked into the filter, or 0): `kill`, `tgkill`, `rt_sigqueueinfo`,
     `rt_tgsigqueueinfo`, `prlimit64` and the `sched_set*` calls, so it can neither signal nor
     throttle the API or another child. A call of another architecture ends the child. The numbers
     of both architectures are compared with the system's libseccomp by a test, except those newer
     than it (`statmount`, `listmount`, `setxattrat`, `removexattrat`, `open_tree_attr`,
     `file_setattr`, `listns`); every number for the machine the tests run on is also compared with
     that kernel's own installed header (`unistd_64.h`) by another test, the newer ones included.
     The other architecture's newest numbers are the unified ones, checked by no independent table
     on this machine. Since P6-31 it also refuses (`EPERM`) every call that changes a file's length
     by path, its mode, owner, extended attributes, inode flags (`file_setattr`; by descriptor, the
     refused `ioctl` commands above) or times, which Landlock does not govern (`cage_seccomp` with
     `no_exec=False, no_meta=True`): the one exec of the binary stays allowed. The filter and
     Landlock code are shared with the recording converter's child (`livebench/child_cage.py`,
     P6-27); the decoder's own rules are unchanged by the move.
  2. **Landlock** (required; any ABI): read only the binary's folder and the system libraries,
     execute only the binary and the loader, write only regular files in its own work dir (no
     directory, link, rename or delete); nothing of `/proc`, `/tmp` or the API's files. Landlock
     also refuses it any other process's memory, environment and descriptors. **A kernel without
     Landlock does not decode**: recorded H.264 looks answer that they cannot read that video
     there. This is on every environment, development included (a recording from outside is
     opened on a developer's machine too). The production kernel must be checked on staging.
  3. **Not privileged.** A child whose effective uid is 0, or that holds any capability
     (inheritable, permitted, effective or ambient), does nothing: privilege survives the exec.
     The API image runs as uid 10001 with none.
     CPU (10 s), memory (1 GiB of address space), file-size (2 MiB), open-file (32) and wall-clock
     (15 s) limits hold. At most 2 decoder children run at once in an API process; the rest wait.
- **What the parent trusts: nothing the child leaves.** Its work dir is server-made and held by a
  descriptor; a watch counts allocated bytes and refuses any entry that is not an expected regular
  file; every output is read once through the held handle as this user's single-link regular
  file, its header checked before a pixel is decoded, then re-encoded. `confined.json` must say
  the filter and Landlock (ABI 1 to 64) held. The work dir is removed on every exit, also under
  a cancellation; one that was moved is logged; what a killed process left (`looks/*.work` older
  than 10 minutes) is removed at a process's first decode.
- **Stated residuals.** It stays a deny list (an allow list could not be proven for x86_64 from
  the aarch64 development machine; the staging proof is where it would be measured). A decoder
  taken over by a hostile recording can still use CPU and memory up to its limits, and can exec
  the binary again inside the same cage. Between the child's reap and the group kill its pid
  could in theory be reused.
- **The cache.** Decoded stills are cached per run in the API process's memory only, keyed by the
  viewer, the run, the segment, the time and the size, so a still decoded for one person is never
  answered to another: at most 64 stills and 8 MiB a run, 32 MiB in all, least recently used out
  first, 15 minutes at most; it lives and dies with the API process (nothing empties it at
  shutdown). No route serves it; only the decoder a recorded look calls reads it, after the
  run's and the camera's visibility passed for that viewer.

## The run's twin (SOLUSDEV-330 P8)

A recorded run keeps drawing the twin of the CAD version it ran against. The bench pins it: while
one of the person's own runs is `running` with a twin on the bench, the bench PUTs the twin's
roots and parts once at the start and again when they change (live-bench.md §11a). The server
never sees the bench layout, so a run recorded with no bench open (SOL alone, the bench closed)
has no pin, and its session view draws today's geometry with
`Geometry is today's; this run has no pinned geometry.` The twin itself, its shapes and the mesh
route are in [bench-scene.md](bench-scene.md) "The twin (SOLUSDEV-330 P8)". Code:
`livebench/twin/twin_pins.py`; the routes join `livebench/twin/twin_routes.py`.

```text
  PUT /bench/runs/{run_id}/twin   body TwinPinIn  -> 200 envelope(TwinOut with pinned True)
      Only the run's recorder (the record's `recorded_by`), only while the run is `running`.
      404 not_found: unknown, hidden, another team's run, or a caller who is not its recorder.
      409 run_not_running. 429 twin_pin_limit past PIN_PUTS_PER_RUN (with `rate_limit.exceeded`).
      413 pin_too_large past PIN_MAX_BYTES.
      The server builds the TwinOut itself (as GET /bench/twin with these roots and parts) and stores it
      whole; a later PUT replaces it. Event `bench.twin_pinned` {run_id, bodies, puts}.
  GET /bench/runs/{run_id}/twin   -> 200 envelope(TwinOut with pinned True)
      404 not_found for a run the viewer may not read (`run_visibility.load_visible`) and for a run with no pin.
```

`TwinPinIn` is `{roots: [UUID] 0..8, parts: [UUID] 0..64}` (`extra="forbid"`). Both routes are
authenticated (`ProjectCtx`, no token 401), verified, member role (a viewer gets 403), team-scoped
(404 for another team's project). `PIN_MAX_BYTES` is 576 KiB: the measured worst case in ASCII (128
bodies with 2,048-character keys and 160-character names: 529,976 bytes) fits, and a pin past the
bound (keys or names outside ASCII can make one) is the 413 above; `PIN_PUTS_PER_RUN` is 16.

**The table** `bench_run_twin_pins` ([twin-meshes.md](../schemas/twin-meshes.md)): one row a run
(`run_id`, the `bench_run` record, primary key, cascading with it), `project_id`, `team_id`,
`pinned_by`, `pin` (`TwinOut.model_dump(mode="json")` with `pinned` True, at most
`PIN_MAX_BYTES`), `puts`, `updated_at`. Every query is filtered by `project_id` AND `team_id`. A
pin is its own table, not a `RunRevision` (one line of at most 128 characters) and not a record
attr.

**What a viewer reads of a pin.** The stored pin is the recorder's view; every list is filtered
for the reader:

- **bodies**: only those whose CAD node the viewer may read, live or tombstoned. A body whose node
  row is gone keeps its pinned matrix and box, `mesh` None, `reason = "not_in_workspace"`, and its
  name replaced by `""`. A dropped body's joints go with it, and a kept body whose `parent_body`
  was dropped has `parent_body` None;
- **roots**: a `cad` root only when the viewer may read its node; an `auto` or `scene_model` root
  only when the viewer may read its robot (`robot_id`) and, for `auto`, its node; otherwise the
  root and every body under it are dropped; `robot_id` and `scene_model_id` are never answered for
  a robot the viewer may not read;
- **groups**: only those whose sub-assembly node the viewer may read, live or tombstoned, and that a
  kept body names; a group whose node row is gone is kept with its name replaced by `""`; a kept
  body whose group was dropped has `group_id` None;
- **`linked_part_id`, bindings and `links`**: only for a part in the viewer's visible manifest of
  that run (`run_visibility`) whose CAD node the viewer may also read;
- **meshes**: by their pinned `mesh_id`, read with
  `GET /bench/twin/meshes/{mesh_id}?node=<id>&run=<run_id>` (bench-scene.md, the pinned rule): the
  viewer may read the run, the run has a pin, the pin holds a body for `node` whose `mesh.mesh_id`
  is this mesh, and the viewer may read `node`, live or tombstoned. A re-sync never deletes a mesh
  row or its artifact (only the source's or the project's deletion does), so a past run's old
  shape stays readable this way while the live rule (no `run`) answers 404 for it.

A run with no pin is drawn from the live copy by the desktop with that line. A recorded run's
twin is driven by the run's ring, never by live data (`Driven by the recording`).

## Findings on a run (SOLUSDEV-321 P2-T7)

- **The manifest's `findings`.** An optional list, `[]` by default, so every manifest recorded
  before it still loads; GET /runs/{run_id} serves it with the rest of the manifest. At most 64
  entries, each a graph finding (docs/api/findings.md) that the run's bench session raised while
  the run captured:

  ```text
  {finding_id, rule_id (1..128), subjects (sorted ids, at most 64),
   severity (info | warning | critical), count (>= 1), first_seen, last_seen,
   headline, occurrences, causes}      (the last three from P4, "Manifest version 3")
  ```

- **What a capture records.** Each checkpoint and the final stop record the findings where:

  - `evidence.session_id` is one of the run's sessions (SOLUSDEV-330 P1: a run may name up to 4);
  - `last_seen >= started_at`;
  - `first_seen <= ended_at`, or now while the run is still capturing.

  A finding counts whatever its status is now; one dismissed or resolved since was still raised
  during the run.

- **How they are read.** Through `list_findings` per root of the run's subject (its `root_id`, else
  each of its first 16 parts; never the whole project), every status, newest first.
  A status stops at the page whose last row was touched before the run began, since a finding's
  `last_seen` never runs ahead of its `updated_at`.
- **Bounds.** The packet budget keeps 128 KiB back for findings (32 KiB before P4; "Manifest
  version 3", the byte shares). A run whose findings outgrow what
  is left, or number more than 64, keeps the most recently seen that fit, and the trim is logged.
- **Imports.** An imported run has no bench session and records none. An imported manifest's
  findings must name this project's finding and subject ids: anything else is 404, like every other
  reference. Its parts must be the robot's as a run's snapshot reads them (its topology or its
  ownership edges, in the importer's scope, or its runtime configuration), so an exported robot
  computer's run imports again. An imported manifest never keeps `routine` (the import path drops it, `58c0f62a`): an
  approval record is written only by the hardware routine's own start.
- **Recorded findings (P6).** A recording opened from a file holds the findings its offline judging
  raised ("Recordings from a file", "The offline judging"): `evidence.recorded: true`,
  `evidence.session_id` the run id. They are read through the run's own reads only: the detail
  (`GET /runs/{run_id}`, whose `manifest.findings` lists them) and SOL's `bench.open_run`, and the
  compare and baseline reads that name the run; `GET /runs/{run_id}/findings` answers the run's
  analysis cards, computed from the run's own data. Every other finding read and every graph read
  leaves them out (findings.md §2a, "Recorded findings"); a live capture never records one (its
  sessions are never the run id). Resolve refuses one (409 `conflict`); dismiss and acknowledge
  act on it.
- **Compare's `finding_deltas`.** POST /runs/compare adds:

  ```text
  finding_deltas: [{rule_id, subjects, change: new | cleared | persisting, severity,
                    baseline: {finding_id, count} | null,
                    candidate: {finding_id, count} | null}]
  ```

  - Findings match on `rule_id` and the sorted `subjects`, never the id: a finding's id belongs to
    one bench session, so one condition seen in both runs is two ids.
  - `new` means only the candidate saw it, `cleared` only the baseline, `persisting` both.
  - The order is new, then cleared, then persisting, then rule and subjects.
  - `severity` is the candidate's when it has the finding.

- **Compare's `expected_source`.** `baseline_run | definition | sim`: what the candidate is
  compared against. It is `sim` when the baseline is a twin's run (below), and `baseline_run`
  otherwise. `definition` is for comparing against a part definition, which nothing does yet.

## The simulation as the control (SOLUSDEV-321 P4-T5)

A run whose snapshots carry a `sim_result` (a `RevisionSnapshot` of kind `sim_result` naming the
result's id) is the twin's run of its routine. An imported run carries one like any other snapshot,
and the import's reference check holds it to a live `sim_result` of this project: a marker naming
any other entity is 404 (P4-T5 fix 1). The marker names a simulation, not a source, so
`source_snapshots_changed` compares the two runs' snapshots without it. When exactly one of the two
runs compared is the twin's, POST /runs/compare adds `evidence`, reading the other, the real one,
against it. Two real runs, or two twins, have no real run to read against a twin, and compare's
result keeps its shape. It reads only what the two manifests hold and calls no provider (R98):

```text
evidence: {sim_result_id, real_passed, sim_passed, task_passed,
           sim_control: electrical_or_mechanical | software | policy_or_perception | consistent | null,
           reason: null | <why there is no label>, simulation_gap: bool,
           residuals: {<part id>: <residual_attribution's result>}}
```

- **A run passed or failed.** It failed when it shows a stall (the run's own findings) or raised a
  warning or critical finding. It passed when the stall check judged a part of it and it did
  neither. Otherwise it says nothing (`null`), and there is no label: `reason` names which run said
  nothing.
- **The task.** `task_passed` is whether every commanded part ends within its unit's tolerance of
  its command (rad 0.01, deg 0.5, m 0.001). A run that passed had a part judged, so its task is
  known.
- **The label** is `classify_sim_control(real_passed, sim_passed, task_passed)`
  (`livebench/findings/sim_control.py`). Read it with the gap (M80): `simulation_gap` is
  `simulation_gap(real_passed, sim_passed, sim_covers_fault)`, and the twin covers the fault when
  the same stall check judged, in the twin's run, a part that stalled in the real one. A raised
  finding is never counted as modelled, since the manifest does not say what it read.
  `electrical_or_mechanical` beside a gap is a twin that models the fault and missed it: suspect
  its model first, and the residuals say what in it. A twin that failed where the robot passed is
  its own model being off, never a fault label: `consistent` or `policy_or_perception` with
  `sim_passed: false` beside it.
- **The residuals.** Each part both runs observed, in one position unit, judged by
  `residual_attribution` with the twin's positions as the expected motion and the real run's as
  the observed (below).

### Comparing against a simulation (amended in P4-T5 fix 1, R117)

POST /runs/compare with `sim_result_id` reads that one entity: a live `sim_result` of this project
under the person's read scope, which is also the kind check (another project's id, or an entity of
another kind, is 404 `not_found`). The baseline is resolved as without it (a run of this project,
not still recording) and then **replaced** by the twin's run built from the simulation: it is not
compared, so its robot is not checked against the candidate's (amended in P4-T5 fix 2, R120). The
candidate, the real run, is read against the twin as above, so `expected_source` is `sim` and
`evidence` names that `sim_result_id`. Without `sim_result_id`, compare answers exactly as before.
`compare` itself is unchanged (R98): the twin is built first, by the pure
`livebench/runs/analysis.py:twin_run(sim_result_attrs, real, joint_of, sim_result_id=)`:

- **What it lays out.** A rung-3 trajectory `sim_result` records the routine
  (`provenance.inputs.trajectory`, `{joints, points: [{t, positions}]}`), the motion it simulated
  (`expected_trajectory`, `{t, positions: {joint: [...]}}`) and the current it expects
  (`expected_current_a`, `{joint: [...]}`). Each part of the real run that the project's scenes
  bind to a joint (`livebench/scene/part_bindings.py:scene_joint_for_part`) gets, at each recorded
  sample from the real run's start, that joint's position, its expected current (A) and the
  routine's command linearly interpolated (as the simulated actuators follow it), under the
  part's own position, current and command signals, in its own position unit (`rad` to `deg`).
- **What it leaves out.** A part bound to no joint the simulation recorded, whose position unit
  does not convert from the joint's (a slide in `m` is no joint in `deg`), or whose recording is
  malformed. A simulation that is no routine's recording lays out no part, and the evidence then
  says the twin's run states nothing. A stored shape is never trusted: at most 256 samples within
  an hour are read, and a twin carries at most `MAX_PACKETS // 256` (39) parts.
- **What it carries.** The real run's robot, start and snapshots, and the `sim_result` marker;
  no findings and no sensors.
- **Deferred.** The Runs view does not yet offer "compare against the simulation", and a Sim-mode
  bench capture is not a twin: making one would need a "simulated telemetry" marker, never an
  invented `sim_result` (M152).

## Residual against a simulation (SOLUSDEV-321 P4-T4)

`livebench/runs/analysis.py` judges what a run measured against what a `sim_result` expected: the
`expected_trajectory` the trajectory job records (`provenance.inputs.expected_trajectory`,
`{t, positions: {joint: [...]}}`, docs/api/simulation.md §7). It is pure and deterministic, and
it calls no model. `compare` judges each part a real run shares with its routine's twin this way
(P4-T5, "The simulation as the control").

- **`residual_attribution(expected_t, expected, observed_t, observed)`** judges one joint. Both
  series are resampled onto `RESIDUAL_SAMPLES` (256) points of the time they share, so the work is
  bounded whatever the rates. The residual is observed minus expected, in the trajectory's unit.
- **The grid.** Each parameter's forward model is tried at `GRID_STEPS` (33) values over the
  expected motion:

  | Parameter       | Model of the measured motion                                                     | Grid                                                 |
  | --------------- | -------------------------------------------------------------------------------- | ---------------------------------------------------- |
  | `mass`          | a first-order lag of tau: a heavier or lighter link than the model's tracks late | tau from a thousandth to half the motion, log-spaced |
  | `limit`         | a clip, as a ceiling and as a floor                                              | levels inside the expected range                     |
  | `sensor_offset` | a constant shift                                                                 | over the residual's own reach                        |
  | `contact`       | the motion held where it was from a moment on                                    | moments inside the shared time                       |

- **The attribution.** Each parameter's best try is scored by the share of the residual's energy
  it explains. The best parameter is named when it explains at least `ATTRIBUTION_MIN` (0.8) and
  leads the next by `ATTRIBUTION_MARGIN` (0.1). A residual of two causes at once is then
  `unattributed`, never forced onto one, and ties go to the parameter listed first.
- **The result**: `{status: attributed | unattributed | consistent | insufficient, parameter,
explained: {parameter: share}, estimate: {parameter: the best try}, residual_rms, samples}`. It is
  `consistent` when the residual's RMS is within `CONSISTENT_FRACTION` (a hundredth) of the expected
  motion's span. It is `insufficient`, with the reason, when the series share no time, a series has
  fewer than 8 samples, a sample is not a finite number, the times do not increase, or there are not
  as many times as values.
- **`run_positions(run, part)`** reads a part's measured positions from a run manifest: seconds
  since the run started, and each position converted to the part's own position unit. A packet
  without the position, or in a unit that does not convert, is skipped.

## Replay provider (dev only)

`POST /sessions` (docs/api/API-implementation.md §15) takes one more real-mode provider, so the
Live Bench pane and the robot session's window evaluator (docs/api/findings.md §5) can be driven
from a recorded capture with no hardware. It is a development tool: it reads a file from the
server's disk, so it is off until `Settings.bench_replay_root` (env `SOLUS_BENCH_REPLAY_ROOT`,
unset by default and in every deployed environment) names the directory the captures live in.
The root is server-wide, as `bench_data_root` is: every project on this server can replay every
capture under it, as one of its own robots that has the capture's transport identity. There is no
UI for it, and `GET /sources` does not list it.

    {"mode": "real", "config": {"provider": "replay", "recording": "serial_fake_arm_stall.json",
      "driver_id": "lb06", "robot_entity_id": "<uuid>", "realtime": true, "window_seconds": 1.0}}

- `recording`, 1 to 4096 printable characters: a path under the replay root, relative to it or
  absolute. It is resolved (symlinks followed) and must lie inside the resolved root, name a
  `.json` regular file of at most 32 MiB, and read as `livebench.hardware.replay.load_recording`
  does: `{transport, binding, frames: [{t, hex}]}`, at most 100,000 frames of 64 KiB. The size is
  checked at the route, and the runner's read is bounded by the same cap (the route hands it
  over as `max_bytes`), so a file grown after the check is refused, not read whole.
- `driver_id` (`[a-z0-9][a-z0-9._-]{0,63}`): the driver the capture is decoded with. It replaces
  the robot's configured protocol for this session, with that driver's default parameters.
- `robot_entity_id`: the project's Physical Robot the capture is replayed as. Its config supplies
  the transport identity, bus map and parts, so the capture's lines reach the robot's parts
  exactly as a live robot's would (part routing, the session tap, the evaluator). The capture
  must have been recorded from the robot's own transport identity: another device's recording is
  refused, never relabelled onto this robot's parts.
- `realtime` (default true): frames are paced by their recorded `t`; false hands them over as
  fast as they are read, and the server's in-memory buffer keeps only the last 512 samples a
  channel (about 25 s at 20 Hz), so a long capture replayed that way is judged on its tail:
  false is for short captures and for tests, which release a capture in slices.
  `window_seconds` as for every provider.
- A capture on its own clock is placed on the session's time axis (bench-sessions.md §14): the
  fake arm's 2026-10-25 capture streams at the present, held for its first 0.5 to 2 s. With
  `realtime` false the frames come faster than their recorded times, so they are placed no later
  than their arrival and crowd together; tests that release a capture in slices give the session
  an arrival clock that follows the capture's own times.
- The capture opens on a scratch transport registry of its own, with reconnect off: it never
  touches the process-wide transports and a replay does not restart itself. When the capture
  ends, in either mode, the session stays active and silent, as a live link with nothing to say
  does: the channel then waits one quiet read (50 ms) for every read, so the session polls it
  about 20 times a second, and `stream_gap` is told about a second later. Stop it as any session.
- The session record is `provider: "replay"`, `mode: "real"`, `robot_entity_id`, and a `device`
  of `{device_ref, driver_id, replay: true}`: no `serial_number`, `device_path` or `baud` field.
  `device_ref` is `usb:<serial>`, but the desktop matches a session to a physical device row by
  `device_path` or `serial_number`, so a replay is not taken for the device it was recorded from.
- Errors, in the order they are checked: `503 source_unavailable` with no runner or with the
  replay root unset (for every body); `404 not_found` for a robot that is not a live Physical
  Robot of this project, another team's included; `422 validation_error` for a path that escapes
  the root (`..`, a symlink out), that cannot be resolved (an embedded NUL, a symlink loop), is
  not a `.json` file, is not a regular file (missing, a directory, a pipe) or is over the size
  cap, and for a robot whose config names no transport identity; `409 too_many_sessions` as for
  every provider (the session cap is checked before anything is opened); then the runner's own
  refusals as it opens the capture, each a `422 validation_error` with a fixed message that
  never echoes the file's text or its place on the server: a capture recorded from another
  device, an unknown driver, a capture that does not parse or is over the size cap when it is
  read, and a path that is no longer its own resolved path (a swap after the route's check; a
  symlink loop swapped in is the same answer). Any other failure to open is
  `503 source_unavailable`; the route logs it with `logger.exception` (the exception's message
  and traceback, as for every provider), whereas the replay path's own refusals log the
  exception's type only. Client errors are 422 here, as for every bench-session validation;
  there is no 400.
- The path confinement is the one `mcap-replay` uses for `bench_data_root` (same checks, same
  words); an unusable path is now a 422 there too, where it was an unhandled error.
- Data event: `bench.session_started` with `provider: "replay"`.

The acceptance capture, `livebench/tests/fixtures/serial_fake_arm_stall.json`, is one synthetic
six-servo arm (the fake arm of `packages/api/tests/fixtures/fake_arm.py`, no vendor named)
generated by `make_fake_arm_stall.py` beside it. A minute at 20 Hz, five channels a servo:
servo 3 stalls at 5 s (position held, command away, current over the rating by 6 s), the shared
rail sags at that peak, servo 3 runs hot from 10 s toward its limit, servo 5's position sensor
freezes at 30 s, and servo 2 stalls at 40 s.

`livebench/tests/fixtures/serial_lb06_since_boot.json` (made by `make_since_boot_capture.py`
beside it) is the fake arm's identity with its six position channels at 20 Hz for 90 s, stamped
like a board that has been up 71.6 minutes: its `micros()` wraps 30 s in, and it restarts 60 s in
(`seq` 0, 3 s since boot).

## Runs service (SOLUSDEV-326 P8)

Planned 2026-11-22 (SOLUSDEV-326 P8-T0); as built after the merge into SOLUSDEV-330 (2026-11-23).
Routes are unchanged. `livebench/runs/service.py` is a thin layer over the recording service
(`start_recording` / `stop_recording`, "Recording" above), kept so the motion tool has one stable
seam; the routes call the recording service directly. A routine's Run is recorded as a person's
Record of its session is: its robot subject, `session_ids`, the viewer scope of what it records
(hardware out of the graph is its onboarder's alone), its recording mode, `bench.run_started` /
`bench.run_stopped`, and the write-up at its stop. `manifest.routine` is set at the start.

- A routine Run is a `live` Run on the caller's own active session, named "Routine: <summary>" (for
  example "Routine: sweep shoulder_pan"). It is started before the first motion write and stopped at
  the routine's end, so the Run covers the motion.
- The four-active-runs limit is checked at park and again at start (the same words as the card
  refusal, [hardware route plan](hardware.md), "Motion routines"). The count is the recording
  service's (`MAX_ACTIVE_RUNS`, `409 run_limit`).
- A session already being recorded refuses a routine (`409 already_recording`): nothing is filed
  and nothing moves (the owner's decision of 2026-11-23). The tool answers "Stop the recording of
  <robot> first: a routine files its own run. Nothing moved."
- A failure after the Run started stops the Run with the failure's reason, and the Run files its
  manifest. A stop is idempotent, as before.
- Every stop of a Run that is not the routine's own end (the Stop route, SOL's `bench.record` stop,
  `bench.stop_session`, a lost run's close, and a session's close through `close_bench_session`,
  which calls `stop_session_routines` before the session ends) first stops the routine that filed
  the Run (`livebench/runs/routine_stop.py:stop_routines_of`, called by `stop_recording` before any
  lock is taken and before the caller's reach is checked); the registry's stop is shielded, so a
  caller cancelled while it runs (SOL's tool timeout, a cancelled close, a client that went away) is
  itself cancelled while the routine's stop still runs to its end, and that end files the Run; the
  next stop of that Run (a retried Stop, SOL's stop after its own timeout, a close that takes over
  from a cancelled one, or any Stop or close that arrives while the routine is already ending) first
  waits for every stop of the same Run still in flight, whoever started it, and once more after its
  own stops for any stop of another origin that took the routine off the registry's list first (that
  routine is not counted as stopped by this call): a stop a cancelled caller left, a warning finding
  (`finding`), the routine card's Stop (`stopped`), the timeout sweep (`timeout`), a lost poll or
  the routine's own end (the registry answers which stops are in flight, `RoutineRegistry.ending`,
  from the moment it takes a routine off its list until its join and its `on_end` are over), at most
  `IN_FLIGHT_WAIT_S` in all for both waits of one stop (10 s: the registry's 2 s join plus the
  routine's own end, which files the Run), so the routine's reason is filed before the Run or its
  session ends; past that bound it goes on as before and logs `a run's routine stop still running
past the wait run=<id>`, once per Run per stop. At the API's shutdown the stops still in flight,
  whoever started them, are awaited, with the same bound, before the hardware connections close (and
  so before the recordings and the run captures close): a connection's close ends its robot's
  sessions, and the capture's checkpoint could otherwise file the Run `interrupted` before the stop
  in flight files it. The routine's end files its reason, and the first reason written stays. The
  Run closes with reason `stopped` while a runner may still exist (fix round 2). A start that never
  moved files `not_started` (a manifest value only).
- Known gap: a reason that arrives after the Run has already ended is not written into the saved
  manifest (amending a final manifest needs a store change, carded separately). A session's close no
  longer causes it: the close stops the routine first, and a second close arriving at the same
  moment waits for the first close (at most `FIRST_STOP_WAIT_S`, 30 s) before it stops the session.
  What is left: a routine stop that takes longer than those bounds (`FIRST_STOP_WAIT_S` for a
  waiting close, `IN_FLIGHT_WAIT_S` for a stop of the same Run still in flight, whoever started it),
  a session that ends without a close (its connection lost, the last camera taken off), a routine
  that is only reserved (its Run is filed first; the registry then reserves it, starts its runner,
  parks its running card and only then lists it as running): a Stop or close in that window marks
  the reservation cancelled and is not in flight, so the Run is filed with no routine reason. If the
  Stop came before the start returned, the routine is halted, joined and refused ("The routine was
  stopped before it started."); no running card was parked and no routine end runs. If it came while
  the running card was being parked, the arm is halted at the Stop itself (the registry halts the
  reservation's motion at once); when the park returns the routine is stopped as any stop is:
  joined, its end run once as `stopped` (the card is settled), and refused with the same words. In
  both moments its `stopped` reason arrives after the Run ended and is not written (the known gap
  above), the moment between a Run's filing and its routine's reservation (the registry does not
  list the routine yet: a Stop then files the Run and the routine still starts; closing it means
  reserving before filing, in Robot Onboarding's tool), and a stop whose own task is cancelled in
  its join (the card's Stop of a request that went away, for one): the registry then never runs that
  routine's end, so its Run is filed without a reason (Robot Onboarding's behaviour; the bench's own
  stops are shielded against it). A routine still moving when the API shuts down is ended by the
  registry's own `end_all("restart")`, which the shutdown runs first: its end files the Run with the
  reason `restart` while the captures are still open. A Run whose capture left this process (a
  failed checkpoint) while its routine moves is still found by the close: it reads the project's
  running Runs that name the session. The routine's own end closes its Run even when its member has
  left the team meanwhile (stopping is the safe direction): `stop_run` answers `404` only for a user
  or project that does not exist and for a Run that is not the project's; `start_run` still needs a
  live membership.
- Order: the Run starts before the first motion write, so the whole motion is covered (P8 brief,
  decision 3).

## manifest.routine (SOLUSDEV-326 P8)

Optional. It is absent on every older manifest, and nothing reads it when it is absent. It sits beside
`manifest.sim` and is written once, when the Run is stopped:

```text
routine: {kind, args, bounds, torque_limit_fraction, approver_id, confirmation_id,
          from_sim_run, end_reason}
```

- `kind`: `jog`, `sweep` or `joint_trajectory`.
- `args`: the derived request that was shown and approved (the stored plan's joints and waypoints
  in the joint's unit), never the model's raw arguments.
- `bounds`: `{joint: {lower, upper, unit, bound}}` for each joint, where `bound` is `cap`,
  `config`, `calibration` or `request`: the bound that actually won.
- `torque_limit_fraction`: 0.5 (`TORQUE_LIMIT_FRACTION`).
- `approver_id`: the caller who approved. `confirmation_id`: the approval card's row.
- `from_sim_run`: the sim Run id, or null.
- `end_reason`: one of the routine end reasons (hardware route plan, "Stops and end reasons"),
  including `start_drift` (a joint's start pose moved past 2% of its span before motion), or
  `not_started` (a start that never moved; manifest only, it is not a routine end reason).

A routine's Run carries no calibration values and no credentials. The manifest's bounds are
motion values in the joint's unit, the same numbers the card shows.
