# findings.md — Findings as graph nodes (SOLUSDEV-320)

**Last updated:** 2026-11-22 (SOLUSDEV-330 P7: SOL's look findings, §5); 2026-11-22 (SOLUSDEV-330 P6: recorded findings, §2a); 2026-11-17 (SOLUSDEV-330 P1: the measured tier, `outside_baseline_band`, every session judged). Tier-1 route plan (ADR-032). **Authority:** ADR-001 (graph-centric),
ADR-013 (autocomplete = the checker library), ADR-027 (graph conventions), CLAUDE.md §7 (checker
and model output is untrusted text). Supersedes the `/warnings` rows of API.md §2.7: a finding is
the durable form of a checker `Warning`, an observer event, a run comparison, a SOL diagnosis or a
simulation result, and it lives in the graph so Impact, Focus and SOL reach it through one
traversal. The in-memory `BenchEventRing` (`livebench/bench_router.py`) keeps serving signal
markers; since SOLUSDEV-321 P2-T3 a marker may carry the `finding_id` of the observer finding it
marks, attached server-side only (§5).

## 1. The node

`graph_entity` with `kind = "finding"`, `origin = "system"`, `domain` = the finding's domain,
`canonical_key = sha1(project_id, rule_id, sorted(subjects), bucket)` (hex; unique per project
through `uq_graph_entity_project_canonical_key`). `name` is the headline (≤ 512, untrusted text).

```text
attrs:
  rule_id: str              # checker_id, observer rule, "budget_exceeded", …
  severity: info | warning | critical          # checkers/interface.py:Severity
  source: observer | checker | run_compare | sol | simulation
  status: open | acknowledged | dismissed | resolved
  headline: str; explanation: ""; detail: ""   # explanation/detail are filled by narration (§5)
  causes_ranked?: [str]      # narration's order of evidence.causes kinds, most likely first
  narration_tokens?: int     # tokens of the one call that narrated it
  evidence: dict             # the producer's structured evidence (≤ 20 merged items kept)
  count: int; first_seen: iso; last_seen: iso
  matrix_cell: MatrixCell | null
  dismissed_until?: iso; acknowledged_by?: uuid; resolved_by?: uuid; note?: str
```

Machines: a `machine` node belongs to the member who first registered it (`attrs.owner_user_id`); another member's `PUT …/machines/{companion_id}` answers 404 and writes nothing. Member and machine `canonical_key`s are prefixed `member:` / `machine:`.

Edges: `observed` finding → each subject (blame order preserved in `attrs.subjects`), written
through `graph/edges.py` with `origin = "system"` and `EdgeEvidence(kind=checker, ref=rule_id)`;
`fixed_by` finding → the fix entity when `resolve` names one.

## 2. Service (`graph/findings.py`)

| function                                                                                                                        | behaviour                                                                                                                                                                                                                                                                                                                                                                                        |
| ------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `raise_finding(session, project_id, spec: FindingSpec)`                                                                         | upsert on `canonical_key`. New: the attrs above, `count = 1`. Existing: `count += 1`, `last_seen`, evidence merged (latest 20). Dismissed with `dismissed_until` in the future: stays dismissed, count still increments; past the cooldown it reopens. Resolved: reopens as `open` with `count` continuing.                                                                                      |
| `list_findings(session, project_id, *, status="open", severity, severities, subject, subjects, robot, cursor, limit, run=None)` | the project's findings of one status, newest first, paged. Never a recorded finding by default (SOLUSDEV-330 P6, §2a); `run` (the last keyword) answers only that run's recorded findings, and only the offline judging passes it.                                                                                                                                                               |
| `count_findings_by_severity(session, project_id, *, status="open")`                                                             | the project's findings of one status, counted per severity in one `GROUP BY`. A recorded finding is never counted (§2a): a count never names a run.                                                                                                                                                                                                                                              |
| `resolve_finding(session, finding_id, user_id, note, fix_ref)`                                                                  | `status = resolved`, `resolved_by`, `note`; files ONE `.solus` `errors` entry (`ErrorMeta{entity_id = subjects[0], machine_id when the evidence names one, status = resolved, fix_ref}`) with the note as the fix text; `fixed_by` edge when `fix_ref` is given. A recorded finding is refused before any write: 409 `conflict`, `A finding from a recording is dismissed, not resolved.` (§2a). |
| `dismiss_finding(session, finding_id, user_id, cooldown_hours=24)`                                                              | `status = dismissed`, `dismissed_until = now + cooldown`; creates nothing else.                                                                                                                                                                                                                                                                                                                  |
| `acknowledge_finding(session, finding_id, user_id)`                                                                             | `status = acknowledged`.                                                                                                                                                                                                                                                                                                                                                                         |
| `annotate_finding(session, project_id, finding_id, *, explanation, detail, causes_ranked, narration_tokens)`                    | the ONE writer of the narration keys: `explanation` (capped at 1,200 chars), `detail` (4,000), `causes_ranked`, `narration_tokens`; attrs reassigned, `version += 1`, status, headline and evidence unchanged; flushes. Resolved → 409.                                                                                                                                                          |
| `resolve_system_finding(session, project_id, finding_id, *, reason)`                                                            | `status = resolved` by Solus, not a person (SOLUSDEV-321 P3-T3): `resolved_by = "system"`, `note = reason`; no `.solus` entry, no activity, no `fixed_by`. Read fresh under the project lock; an already resolved finding is returned unchanged. A later raise reopens it as for `resolve_finding`.                                                                                              |
| `finding_from_warning(warning, *, source="checker")`                                                                            | `rule_id = checker_id`, `subjects = entity_ids`, `severity`, `headline = message`, `evidence`, `domain = warning.domains[0]`.                                                                                                                                                                                                                                                                    |

`FindingSpec(rule_id, severity, source, headline, subjects: list[UUID], evidence: dict,
matrix_cell: MatrixCell | None, domain: Domain, bucket: str | None)`; `extra = "forbid"`.

Evidence merge on a re-raise: every top-level key takes the latest raise's value — lists such as
`also` and `causes` included (SOLUSDEV-321 M71) — and `items` keeps the latest 20 raises whole.
The writers (`resolve`, `dismiss`, `acknowledge`, `annotate`) read the row fresh under the project
lock.

## 2a. Recorded findings (SOLUSDEV-330 P6)

A recording opened from a file (docs/api/bench-runs.md, "Recordings from a file") is judged
once, offline, by the same window evaluator and rules as a live session. Its findings show only
in that recording's view: its timeline marks, its findings list, and the header's count while it
is open (decision 37, "Recording view only"). Every other reader leaves them out unless it names
the recording. The rule is one default at the two shared reads every reader goes through, so no
reader can forget it and a reader added later inherits it.

**How a recorded finding is marked.** By its evidence, written by the window evaluator for a
recorded view and kept by every re-raise (a re-raise keeps top-level keys, §2):

- `evidence.recorded` is the JSON boolean `true`, and `evidence.session_id` is the run id
  (`str(run_id)`).
- `bucket` is the run id. The bucket is only hashed into `canonical_key` and is not stored, so the
  rule reads the evidence, never the bucket.
- Every mapped part is its own root, so `evidence.robot_id` is the part and nothing is written on
  a robot.
- `first_seen` and `last_seen` are the judging's wall clock (`raise_finding` stamps them). The
  recorded times live in the evidence windows (`window_start`, `window_end`) and in the run's
  `RunFinding.occurrences`.

A finding with no `recorded` key, or with `recorded` false, is not recorded (every finding before
P6). Only the boolean counts: a string `"true"` is not recorded, for the SQL clause or the Python
test.

**The rule** (`graph/recorded_findings.py`):

```text
  RECORDED_KEY = "recorded"
  RECORDED_RESOLVE_REFUSED = "A finding from a recording is dismissed, not resolved."
  recorded_finding_clause(run: UUID | None = None) -> ColumnElement[bool]
      run None: every row except a recorded finding (a row of another kind passes on its kind)
      run given: only that run's recorded findings (evidence.recorded true, evidence.session_id the run)
  is_recorded_finding(attrs) -> bool      the same test on a row already read
```

The SQL reads the evidence by JSONB containment, the shape `read_scope.visible_to` uses for
`in_graph`; the run id is a bound parameter.

**Where it is applied: the two shared reads, and only these.**

1. **The findings reads.** `list_findings` and `count_findings_by_severity` leave every recorded
   finding out by default, in every status. `list_findings(..., run=<run id>)` answers only that
   run's recorded findings; its one caller is the offline judging, which reads back what it raised.
   Every list and count of findings goes through these two: the findings list route, the Workspace's
   badges and connection pills, the live bench's findings chip and its list, finding tags and window
   states, SOL's bench block, findings layer, deterministic answers and project card, and a live
   run's findings at a checkpoint.
2. **The graph-node scope.** `GraphReadScope.entity_predicate` (`graph/read_scope.py`) leaves a
   recorded finding out by default; its keyword `include_recorded=True` lifts that
   (`include_hidden=True` does not). `edge_predicate` builds on it, so a recorded finding's
   `observed` edges are left out with its node. So entities, relations, the subgraph, the
   neighbourhood, search (⌘K, the `@` typeahead, SOL's search), SOL's graph layer, retrieval,
   `get_entity`, impact, linking and a turn's focus ids never hold one. One caller passes
   `include_recorded=True`: `livebench/runs/snapshot.py:validate_references` (an imported manifest
   names its findings by id, and a recording exported and imported again in its project must still
   pass).

**Reads by id answer it.** Naming a finding is asking for it: `load_finding` and `subject_rows`
answer a recorded finding to any member of the project (`GET /findings/{finding_id}`, dismiss,
acknowledge, SOL's `get_finding`, a turn that names the finding). This is decision 17's accepted
residual, unchanged: `load_finding` checks the project and the kind only, never the run's
visibility, and every member receives a recorded finding's id in the project's `finding.raised`
frame. So a teammate who may not read a recording (its mapped part hidden from them) can still read
its finding by id. No list holds it for them, which is narrower than before P6. Two by-id reads belong
to the live bench and refuse it, through `is_recorded_finding`:

- the bench block's pinned finding (`agent/bench_context.py:_bcx_pinned_row`) reads as none;
- a `finding` bench notice naming one (`routers/sol_bench_notice.py:_bn_open_finding`) is the 422
  every finding not on the bench gets (`_bn_not_on_bench`).

So a client cannot put a recording's headline into a live turn by sending its id.

**Resolve refuses it.** `resolve_finding` on a recorded finding answers **409 `conflict`**, `A finding
from a recording is dismissed, not resolved.`, before any write. Resolve is the one writer whose side
effects reach readers outside both shared reads: it files a `.solus` errors entry (read by SOL's
errors layer, its deterministic answers, narration's prior errors, ⌘K and the Workspace's errors
section) and a team Activity row (read by the activity feed and the project history). One Resolve
would put a recording's headline and note into the Workspace, live SOL turns and search. Dismiss and
acknowledge act on a recorded finding (they write the row only); it stays out of every list in any
status.

**Where it is read.** Through the run's own reads, which read the run's manifest (`RunFinding` rows)
and apply the run's visibility (`run_visibility.load_visible`): `GET /bench/runs/{run_id}` (the
session view's findings list, timeline marks, frame strip tags and the header's count), SOL's
`bench.open_run` (the one place SOL reads a recording's findings) and the run's exports;
`GET /bench/runs/{run_id}/findings` answers the run's analysis cards, computed from the run's own
data. Reads that name the run read it too: comparing runs and a baseline
(`POST /bench/runs/compare`, `bench.compare_runs`, the baseline's reads) show a recording's findings
in that comparison when the person named the recording. No route gains a parameter: `GET /findings`
keeps its query keys.

**Closing.** Nothing closes a recorded finding automatically: the one automatic closer
(`checkers/matrix_runner.py`, `resolve_system_finding`) reads checker rows only, and a recorded
finding is an `observer` row; no live session resolves it, because a live raise has another bucket
(the live session's id), so another `canonical_key` and another row. A recorded finding never closes
or moves a live one: the judging raises only rows of its own bucket.

**Judging the same part again re-raises it.** Approving the same `bench.map_channel` card again after
a re-judge that did not run, or judging the same run twice, raises the same rows again: `count` and
`last_seen` move; a `dismissed` row past its cool-down reopens as `open`, one inside it and an
`acknowledged` row keep their status; the row stays in no list in any status. The run's manifest
`RunFinding` is merged by finding id (it stores no status). A first judging of a newly mapped part
raises only new rows.

**Frames.** `finding.raised` and `finding.updated` (§4) still go out for a recorded finding: ids only,
hints. A client refetches through the lists, which leave it out, so nothing moves on the Workspace or
the live bench.

**Citations.** SOL cannot cite a recorded finding as a pill: a pill exists only for a finding a
section of the turn's context served, and no section holds one (tool results serve no citation). SOL
may name one it read through `bench.open_run` in prose.

Findings about hidden parts staying visible through the findings reads remains decision 17's
accepted residual, unchanged.

## 3. Routes

All under `/api/v1/projects/{project_id}`, ProjectCtx (non-member → 404); the three POSTs need
MEMBER (viewer → 403) and publish `graph.changed` after commit.

| Method | Path                                                                  | Purpose                                                                                                                                                                                                                                                                                |
| ------ | --------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| GET    | `/findings?status=&severity=&subject=&robot=&cursor=&limit=`          | list; `subject` = an `observed` target, `robot` = findings whose subjects are the robot itself or anything under its containment (depth ≤ 3); default `status=open`; newest `last_seen` first; never a recorded finding (§2a); a recording's findings: `GET /bench/runs/{id}/findings` |
| GET    | `/findings/{finding_id}`                                              | one finding with its subjects (`[{id, kind, name}]`)                                                                                                                                                                                                                                   |
| POST   | `/findings/{finding_id}/resolve` `{note: str ≤ 4000, fix_ref?: UUID}` | → `resolved`; the `errors` entry id and `fixed_by` edge id are returned; 409 `conflict` for a recorded finding (§2a)                                                                                                                                                                   |
| POST   | `/findings/{finding_id}/dismiss` `{cooldown_hours?: 1..720}`          | → `dismissed`                                                                                                                                                                                                                                                                          |
| POST   | `/findings/{finding_id}/acknowledge`                                  | → `acknowledged`                                                                                                                                                                                                                                                                       |

Response shape (`serialize_finding`): `{id, rule_id, severity, source, status, headline,
explanation, detail, causes_ranked, robot_id, subjects: [UUID], evidence, count, first_seen,
last_seen, matrix_cell, domain, dismissed_until, created_at, updated_at}`. `causes_ranked` (`[]`
until narrated) and `robot_id` (`evidence.robot_id` when it is an id, else `null`) are optional
with defaults, so a row older than narration still serializes.

## 4. Events

Project channel, hint-only (ADR-037): `finding.raised {project_id, finding_id, status, at}` on
insert, `finding.updated` on any status/severity/count change and when `explanation` goes from
empty to non-empty (SOLUSDEV-321 P2-T6, Q4c: narration filled it; a `detail` fill or a rewritten
explanation is no hint), `finding.resolved` on resolve.
Derived from the committed `graph_entity` row by `graph/live_publisher.py`, so every writer gets
them for free. The desktop refetches `GET /findings?status=open` on these and on `graph.changed`.
A recorded finding's frames still go out (ids only, hints): the refetch leaves it out, so nothing
moves on the Workspace or the live bench (§2a).

## 5. Producers in this branch

`services/budgets.py` (`rule_id = budget_exceeded`, `source = checker`) is the first production
producer.

**The interaction matrix (SOLUSDEV-321 P3-T3, `checkers/matrix_runner.py`).** After every
`graph.changed`, debounced 10 s per project, the ARQ job `run_matrix_checkers` runs every rule
of `checkers/cells` over ONE bounded read of the project. Without a queue it runs inline. The ARQ
id is `run_matrix_checkers:<project>`, with `keep_result=0`. A change that lands while the
project's job is queued or running is judged at the next change: arq refuses the enqueue while
the job's key lives. The budgets recompute has the same ceiling.

The read holds at most `MAX_MATRIX_ENTITIES` (5,000) entities, in this order: the kinds the facts
are read off (robots, scene models, components, requirements), then the entities a judged
relation touches, then the rest, oldest first. It holds at most `MAX_EDGE_SCAN` edges of the
relations the rules declare. A cap that binds is logged with the project id. A writing run
judges the project's shared view, whatever read scope its caller bound.

Locking: a writing run takes the project lock first, and never waits for an edge row another
writer holds. Such a row is skipped this run (counted and logged once a run) and judged at the
next change.

- A review action that writes edges takes the project lock first, so it waits behind the run. A
  candidate's confirm or decline takes no project lock: it writes its one edge row, and a run that
  meets that row held skips it as above.
- A sync locks edge rows first and the project lock later. It waits at most one run, and the run
  never deadlocks it (the run waits for no row). This says nothing about a sync against another
  writer that holds the project lock and then waits for rows.

Its results are kept on the edges (`docs/api/relations.md` §2) and as findings, all with
`source = checker` and the rule's `matrix_cell`:

- **A `fail`** is raised through `finding_from_warning`, once per (rule, subjects) a run.
  - Its subjects are the rule's, and a result with no subject raises nothing.
  - Lists in its evidence are cut to their first 50 items, with `<key>_count` beside them. A
    spec still refused (past 16 KiB) is logged and skipped, and the run goes on.
  - A rule with `raises_findings = False` keeps its fail on the edge only, when another producer
    already raises that problem.
- **A fact the project does not state** (`unknown_input`) is ONE standing `info` finding per
  (rule, entity), with `bucket = null`, never one per edge.
  - The entity is the result's first subject, e.g. the code file for six goal-less `commands`
    edges. A fact the whole project lacks is about each of the project's robots; with no robot,
    it is a line of the run's report and no finding. So is a missing relation on a truncated run:
    the relation's edges may lie past the cap.
  - The headline: `could not check <rule_id>: <fact> unknown for <entity>; set it in <set_in>`.
  - The evidence holds `missing` (each lacking `{name, set_in}`), `edges` (how many edge
    results said so) and `signal`, the change signal: when each of the project's sources last
    synced (branch snapshots excluded, at most 32). `evidence.missing` is what marks a standing
    info.
  - A run that still lacks the fact raises it again, bumping `count` on the same node, only when
    the signal moved since its last raise. A run no sync caused re-raises nothing and publishes
    no frame; its other evidence (`edges`, `missing`) refreshes at the next sync.
  - It is resolved through `resolve_system_finding` only when a run has judged that entity
    under that rule with no `unknown_input` (for a project-wide fact: when the rule no longer
    lacks it). A run that skipped the entity, because a cap bound or the edge is gone, resolves
    nothing.
  - The narrator never narrates `info`.
- **Nothing is written** by a dry run (`dry_run=True`) or by a run given its own facts (P4's
  backward loop), and a run never publishes `graph.changed`.
- **SOL's `run_checkers`** judges its own graph slice with the matrix (a dry run). It returns
  those fails with the legacy rules' warnings and persists nothing; persistence is the job's.

**Observer findings (SOLUSDEV-321 P2-T3).** A bench session's window evaluator
(`livebench/findings/window_evaluator.py`) raises what the live-signal rules
(`livebench/findings/rules/`, eighteen rule ids since SOLUSDEV-330 P1) find in the session's
telemetry. Since SOLUSDEV-330 P1 every session the bench session service starts is judged
(docs/api/bench-sessions.md §9). The spec fields:

- `source = "observer"`;
- `bucket` is the bench session's id, so a condition that persists is one node per session whose
  `count` rises with every tick that still shows it, and another session opens its own;
- `matrix_cell` is the rule's;
- `domain` is the first subject's.

Folding: the hits on one subject within one event-time window fold into the highest-precedence
rule's finding, and the other rules' ids ride in `evidence.also`.

The evidence is the rule's own numbers plus:

- `robot_id` and `session_id`;
- `causes`, each `{kind, for, against}`;
- when code commands the part, `code_site {entity_id, source_id, path, line}`, where `source_id`
  is the code entity's own source.

`evidence.robot_id` is the ROOT of the finding's part: the session's declared root (a robot, or a
part bound on its own, which is its own root), else the part's robot, else the part itself. A
session whose parts have two roots is judged per root, and the narrator is told once per root.

- **`missing_signals`.** What the rules could not judge for want of a channel, a relation or a
  fact is listed on a ROBOT root as `attrs.missing_signals`: `"<part>: <need>"` for that robot's
  parts, sorted and deduplicated, at most 64. Only the needs of rules that can apply to the part
  are listed (from P5b: a rule that reads only channel quantities the part has no channel of is
  set aside, docs/api/bench-sessions.md §8, "Rules that cannot apply"). Nothing is written to a part root: per part, what
  could not be checked is the structured list of `GET /bench/sessions/{session_id}/checks`
  (docs/api/bench-sessions.md §8), which also lists the references each channel is judged
  against. It is written at a part's first assessment and rewritten when the part's channels
  grow, never once per tick; a relation or fact added during a session shows from the next
  session — the rules themselves use a new fact from their next window.
- **Rejected samples.** A sample dated more than 5 s past the server's clock is dropped before
  any rule reads it, so one bad timestamp cannot blind its channel.

**The measured tier (SOLUSDEV-330 P1).** A part's envelope states each bound with its source.
The sources, in the order `build_envelope` states them, with their confidence:

| Source       | Confidence | From                                                       |
| ------------ | ---------- | ---------------------------------------------------------- |
| `config`     | 1.0        | the part's config limits                                   |
| `definition` | 1.0        | the part's definition                                      |
| `scene`      | 1.0        | the scene                                                  |
| `sim`        | 0.8        | a simulation's expected value (`attrs.expected`)           |
| `measured`   | 0.6        | a band measured in the baseline session (`attrs.measured`) |
| `learned`    | 0.6        | percentiles of the baseline run's packets                  |

A bound a higher source states wins: a measured band is the nominal (and the expected rate) only
where no config, definition, scene or sim source states one, and it outranks the learned tier. A
config limit with a measured nominal reads `bounds_source == {"nominal": "measured", "warn":
"derived", "limit": "config"}`; a rate taken from a band reads `expected_hz: "measured"`.

`attrs.measured` on a part (written by the baseline service, docs/api/bench-runs.md "Baseline";
a Solus-owned key, in `SOLUS_OWNED_ATTR_KEYS`, that a connector sync keeps):

```text
  measured: {<channel name, 1..128 chars>: MeasuredBand}, at most 32 channels (MAX_MEASURED_CHANNELS)

  MeasuredBand (frozen, extra forbid; lo <= hi):
    lo: finite float, hi: finite float
    hz: finite float > 0 | None = None
    unit: str | None (<= 32, canonical spelling)
    n: int 20..10^9          (samples used)
    run_id: UUID
    measured_at: AwareDatetime
    truncated: bool = false  (the run's capture was truncated)
```

A malformed entry reads as absent and the rest are kept; a value of the wrong shape (wrong types,
no `run_id`, a list, a string) never raises; more than 32 channels keeps the first 32 by name.
Connector content can neither set `measured` nor change or clear it: a connector that emits the
key is ignored for it. `EnvelopeInputs` carries them as its last field `measured` (empty by default). The evaluator reads the bands with the envelope (they survive an envelope
cache flush, since they live on the part) and hands each window's bands to the rules
(`WindowContext.bands`).

**Rule `outside_baseline_band` (SOLUSDEV-330 P1, `rules/baseline_rules.py`).** Severity
`warning`, matrix cell `ELECTRICAL_SOFTWARE`, last in the folding precedence (`PRECEDENCE`), so a
limit rule's finding on the same part keeps it under `evidence.also`, never the other way round.

- **Needs.** Nothing beyond a band: a channel with a measured band whose quantity has no nominal
  from a higher source (a channel outside the six quantities, such as `a0`, included), in a unit
  the band's unit converts from. A channel with no band, whose nominal a higher source owns, or
  whose unit does not convert is not judged. The frame signature is not judged either: a digest
  is an identity, not a value, and it is given no band.
- **Sustain.** It fires after 3 consecutive new samples (`BASELINE_MIN_SAMPLES`) outside the band
  by more than 10 % of its width (`BASELINE_MARGIN_FRACTION`), over at least 1.0 s
  (`BASELINE_SUSTAIN_SECONDS`). One outlier does not fire; inside the band does not fire.
- **Margin floor.** The margin is never less than 1 % of the band's magnitude, its edge furthest
  from 0 (`BASELINE_MIN_MARGIN_FRACTION`). So a band of no width, from a channel that read flat
  through the baseline, still allows one step of its sensor and a unit's round trip (mA to A and
  back). A band flat at exactly 0 has no margin: a counter or flag that was 0 and is now set fires.
- **One hit per part.** The channel with the largest excursion, counted in widths of its band, or
  in its margin when that is more; the others are listed under `evidence.channels`. No causes.
- **Evidence.** `channel, value, bound, side, band_lo, band_hi, unit, bounds_source = "measured",
run_id, samples, window_start, window_end, window_seconds`. The headline is one line, names
  passed through the rules' `shown`.

**Rate sources (SOLUSDEV-330 P1).** `rate_drift`'s `evidence.expected_source` is the envelope's
`bounds_source["expected_hz"]` (`measured` or `learned`), `measured` when the rate comes from the
window's bands, else `history`. `stream_gap` uses the band's rate (`bands[channel].hz`) when the
envelope states none.

- **CPU budget.** The rules of one window share a budget of 20 ms, or 10 ms for each part the
  session streams when that is more (`observer.cpu_budget_ms` and `observer.cpu_budget_ms_per_part`
  in `orchestration/models.yaml`): six parts get 60 ms. Rules run one after another until it is
  spent; the rest are skipped and counted in one log line a tick and in each part's
  `rules_skipped` (docs/api/bench-sessions.md §8), and the next tick resumes at the
  first rule skipped. While at least half of the rules fit, every rule runs in any two consecutive
  ticks.
- **One transaction.** All of a tick's findings are raised in one transaction.
- **Markers.** At a finding's first raise in the session, the bench event ring gets a marker with
  its id on each channel its part streamed.

**Stream measures (SOLUSDEV-330 P5).** A camera part streams measures as ordinary packets
(docs/api/bench-sessions.md §8, §15): `frame_rate` (`Hz`), `brightness` (`%`), `scene_change`
(`%`) and `frame_signature` (`id`, a 29-bit digest, under the rules' 1e9 bound); `closest_range`
(`m`) is lidar's, with no producer in P5. No rule is added and no rule id changes:
`sensor_out_of_range` and `sensor_frozen` judge the measures by quantity, inside their own rule
ids (`rules/sensor_rules.py`, the measure branches in `rules/stream_measures.py`). `stream_gap`,
`rate_drift` and `outside_baseline_band` already judge any channel, the frame signature excepted
for `outside_baseline_band` (a digest is an identity, not a value; it is given no band). No
measure joins the six envelope quantities (`QUANTITIES`, so `get_envelope` and SOL's context are
unchanged); the evaluator builds the measures a part declares or streams.

- **The limit keys** (onboarding's `component.limits.values`, docs/schemas/hardware-config.md;
  `findings/measure_limits.py:MEASURE_KEYS`): `frame_rate_min_hz` (`frame_rate`, the `lo` limit,
  `Hz`), `brightness_min_pct` and `brightness_max_pct` (`brightness`, the `lo` and `hi` limits,
  `%`), `closest_range_min_m` (`closest_range`, the `lo` limit, `m`). A lone lower limit gives a
  `limit` slot and no `warn`, which is enough to judge. `Hz` joins the unit spellings (`hz`,
  `hertz`); `%` is kept as written.
- **The measure mode** (`Needs.each`, docs/contracts/checker-interface.md). It applies only to a
  window whose part has no channel of the rule's `channels`; then `channels` and `facts` are not
  asked. In it the rule judges, **one quantity at a time**, each quantity of `each` the window has
  exactly one channel of: a quantity whose `<quantity>.limit` the rule's `judges` names is judged
  once that limit is stated and reported unmet until then, whatever the other quantities lack; a
  quantity its `judges` does not name (the frame signature, which has no limit) needs only its
  channel. A quantity of `each` the window has several channels of is in the mode and not judged:
  `unmet` reports `one <quantity> channel, not N` for it, and the rule still asks no `channels` or
  `facts`, even when every measure the part streams has several channels. A part with a position
  channel is judged as before, byte for byte (its evidence, headline, causes and needs text
  unchanged), and its measures are not judged by these two rules.
  The mode keys on channel names, not on the part's kind: any part with no position channel that
  streams a `frame_rate`, `brightness` or `closest_range` channel is judged in it (none does
  today but a camera).
- **The two rules' needs** (`rules/sensor_rules.py`):

  ```text
    SensorOutOfRange: needs = Needs(channels=("position",), facts=(fact_need("position", "limit"),),
                                    each=("frame_rate", "brightness", "closest_range"))
                      judges = ("position.limit", "frame_rate.limit", "brightness.limit", "closest_range.limit")
    SensorFrozen:     needs = Needs(channels=("position", COMMAND), each=("frame_signature",)); judges = () (unchanged)
  ```

- **`sensor_out_of_range`'s measure branch.** Per quantity of the mode with a stated `limit`, in
  `MEASURES` order (`frame_rate`, `brightness`, `closest_range`), the worst sample past its limit
  with tolerance 0. **One hit per window at most**, and so **one `sensor_out_of_range` finding per
  camera and session**: the evaluator keeps one hit per subject and a finding is keyed by (rule,
  subjects, bucket), so two quantities of one camera are one finding row. The hit speaks for the
  first quantity that fired; across ticks the row's evidence is replaced by the latest hit's.
  Its evidence keys:

  ```text
    {quantity, value, bound, side, bounds_source, unit, samples, window_start, window_end, breaches}
    breaches: 1 to 3 records {quantity, value, bound, side, unit, samples}, in MEASURES order
  ```

  The top-level keys are the first quantity's; `side` is `lower` or `upper` (as the position
  branch writes it); `breaches` lists every quantity that fired this window. Headlines (Expert
  words, as every rule writes today; `{part}` is the part's label, numbers with their units):

  - `frame_rate` lower: `{part} frame rate is {value}, below its {bound} limit`
  - `brightness` lower: `{part} picture is dark: brightness {value}, below its {bound} limit`
  - `brightness` upper: `{part} picture is too bright: brightness {value}, above its {bound} limit`
  - `closest_range` lower: `{part} sees something {value} away, closer than its {bound} limit`

- **`sensor_frozen`'s measure branch.** A `frame_signature` that reads bit-identical for `FROZEN_MIN_SAMPLES`
  samples over at least `FROZEN_MIN_SECONDS`, the newest new this tick, fires. Evidence
  `{quantity: "frame_signature", value, samples, unit, window_start, window_end}`; headline
  `{part} shows the same picture for {n} samples`. `frame_rate` and `brightness` are never judged
  frozen (they are quantised). It needs no limit.
- **A frozen dark picture speaks as `sensor_frozen`.** `sensor_frozen` ranks above
  `sensor_out_of_range` in the folding precedence, so a window where the picture is both frozen
  and dark (a constant black frame) is one `sensor_frozen` finding with `sensor_out_of_range` in
  `evidence.also`, and while the picture stays frozen the out-of-range finding is not raised on
  its own.
- **No cause candidates for a measure.** A measure hit carries no `causes` (no cause kind fits a
  dark picture or a low frame rate); no cause kind is added. Severity stays `warning`.
- **Judged per quantity.** The checks route (docs/api/bench-sessions.md §8) agrees with the rule:
  with only `brightness_min_pct` set, `brightness.limit` reads `judged`, `frame_rate.limit` is an
  unmet fact whose `set_in` names `frame_rate_min_hz`, and the rule judges brightness.
- **No learned nominal from a baseline with segments.** A baseline recorded at full rate learns
  bands only for the six quantities, so a measure's envelope has its config `limit` and no
  learned `nominal`; the limit rules need none.

**Narration (SOLUSDEV-321 P2-T6, `agent/finding_narration.py`).** After each tick's commit the
evaluator hands the ids it raised to the app's one `Narrator`, bound per session to the session's
owner (a session without an owner never narrates). Per robot, ids are kept once each; a flush runs
10 s after the first and calls a model at most once every 60 s. It narrates the findings that are
not `info`, open or acknowledged, and not yet explained (critical first, eight at most), in ONE
`complete(complexity=standard, type=general, purpose="narration", turn_id=None)` billed to the
owner, with the owner's `sol_mode` in the system text. The packet — each finding's latest evidence
and candidate causes, its subjects' envelopes, the 1-hop graph and the prior `errors` entries — is
one fenced data block. The reply is a JSON array, one object a finding; a malformed one or one with
unsafe prose writes nothing and is not retried. A flush that makes its call counts `narrator` once
on the session's model-call ledger (SOLUSDEV-330 P1, docs/api/bench-sessions.md §10); a blocked
or failed call counts nothing. A sentence whose number (with its unit) is not among
the packet's evidence and envelope numbers moves to `detail` as `not grounded: …`; `causes_ranked`
must be a permutation of the finding's cause kinds or is dropped; a proposed headline is kept in
`detail` as `suggested headline: …` — the headline is never rewritten. A 402 or 429 skips the
flush, logged once a robot.

**SOL's look findings (SOLUSDEV-330 P7, `livebench/looks/look_evidence.py:keep_look`).** A look at
a camera (docs/api/bench-sessions.md §16) may raise ONE bounded warning, only when the model
answered with a valid concern naming one of the parts the look offered. It is written in one
transaction under the project lock, through `raise_finding` exactly once:

```text
  rule_id = "sol_look"; severity = warning (fixed in code, never the model's); source = "sol"
  headline = "SOL's look found something to check"      # fixed; names no part
  subjects = [the concern's part]                        # the camera only when it is the concern
  domain = the concern part's domain
  bucket = "<live session id or run id>:<camera part id>"   # one finding per camera, part and session or run
  evidence = {look_id, robot_id (the camera's root), session_id (the live camera session, or the run id),
              window_start, window_end (the moment -1 s and +1 s, ISO), camera_id, trigger,
              still_ids (<= 3), note_id}
             + for a look at a recording: run_id, recorded: true
             + for a live look while its camera session records: run_id (no `recorded` key)
```

- **The camera is not a subject** unless it is the concern's part: `serialize_finding` answers
  `subject_entities` (ids, kinds and names) to every member, so a camera kept out of the graph as
  a subject of a finding about a visible part would give a teammate its name. With the camera
  only in `evidence.camera_id` (an id), a look finding tells a teammate no more than an observer
  finding on the same part does (the accepted residual, unchanged).
- **No explanation on the row.** The evidence holds ids and times only, no number and no name.
  The model's words are never on the finding row: `annotate_finding` is not called, because
  `explanation` and `evidence` are answered to every member. The words and at most 3 stills are
  kept as two owned artifacts ([artifacts.md](artifacts.md), "Look stills and notes"), read only
  through the look routes under the camera's (and, for a recording, the run's) visibility
  (docs/api/bench-sessions.md §16.7).
- **Read first, then write.** The `sol_look` row of the same canonical key is read first. When it
  is `dismissed`, nothing is written: a dismissal sticks for that session or run. When it exists
  otherwise, the re-raise keeps the first look's `still_ids` and `note_id` (no new artifact, so a
  finding keeps at most 3 stills) and `raise_finding` bumps its `count`. A new row stores its
  stills and note first, within the bucket's 8 MiB (stills dropped from the last first; the note
  always fits).
- **Recorded and live.** A look at a recording marks its finding `recorded: true` with
  `session_id` the run id, so every live reader leaves it out (§2a), and it is filed into the
  run's manifest only for the run's recorder (docs/api/bench-runs.md "Looks at a recording"). A
  live look made while its camera session records carries that run's `run_id` (and stays a live
  finding), and the run's stop files it into the run as it files every live finding of the
  session (`capture.findings_during`).
- **It never triggers a look.** It is raised outside the evaluator, so it never reaches
  `on_raised` (neither the narrator nor the look scheduler hears it); its source `sol` and rule
  `sol_look` are both filtered by the scheduler; keeping it emits no change event.

## 6. Error catalogue

| HTTP | `error.code`       | Where                                                                                                |
| ---- | ------------------ | ---------------------------------------------------------------------------------------------------- |
| 403  | `forbidden`        | resolve/dismiss/acknowledge as viewer                                                                |
| 404  | `not_found`        | non-member project; unknown, foreign or deleted finding; `fix_ref` not a live entity of this project |
| 409  | `conflict`         | resolve, dismiss or acknowledge on an already resolved finding; resolve on a recorded finding (§2a)  |
| 422  | `validation_error` | bad status/severity filter, note too long, cooldown out of range                                     |
