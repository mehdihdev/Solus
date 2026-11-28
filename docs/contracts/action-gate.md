# Destructive-Action Gate Contract

**Ticket:** SOLUSDEV-218 (SOLUS-CTR-03) · **Lane:** LANE 0
**TypeScript:** `packages/shared-types/src/action-gate.ts`
**Python:** `packages/api/src/solus_api/contracts/action_gate.py`
**Fixtures:** `packages/shared-types/fixtures/action-gate/`

> **This gate ships.** It landed on `main` with SOLUSDEV-96 (SOLUS-ONS-A5 +
> ONS-UI-01) and was amended by SOLUSDEV-168, which let a turn continue past a
> parked action rather than ending at the first one. Every shape below is read
> from the code, verbatim; where a shape here disagrees with the code cited
> beside it, the code is right and this file is a bug.

---

## Why this exists

The Tool viewport (SOLUS-WS-06) and the Impact widget (SOLUS-IMP-03) both listed
SOLUS-SOLX-01 as a blocker, because both render the approval UI for a destructive action.

Neither needs the dispatcher built. They need the request/response **shape**. Publishing it
here lets LANE B build the diff and approval surface against fixtures while LANE C builds
the dispatcher behind it.

**This contract documents the shipped gate. It does not replace it, and it is not new safety
machinery.** If a shape here disagrees with the code cited beside it, the code is right and
this file is a bug.

---

## Where every shape comes from

| Shape                                                                      | Source                                                                      |
| -------------------------------------------------------------------------- | --------------------------------------------------------------------------- |
| `ConfirmationStatus` (incl. `STALE`)                                       | `solus_api/models.py:176-190`                                               |
| `ToolConfirmation` columns (`args`, `summary`, `preview`, `expires_at`, …) | `solus_api/models.py:654-699`                                               |
| The decision body                                                          | `solus_api/schemas.py:166-175`                                              |
| The decide endpoint                                                        | `solus_api/routers/sol.py:446-494`                                          |
| Park / decide / STALE detection / TTL                                      | `solus_api/agent/confirmations.py`                                          |
| The streamed `tool_confirmation` event                                     | `solus_api/agent/stream.py:57-81`                                           |
| `ToolResult` / `ToolError` / `ToolErrorCode`                               | `solus_api/agent/tools/shapes.py` (W0-04)                                   |
| SOLUSDEV-326: the card at park time, the `working` line                    | `solus_api/agent/cards.py`                                                  |
| SOLUSDEV-326: `GET …/sol/cards/open`, `MessageCreate.answer`               | `solus_api/routers/sol_cards.py`                                            |
| SOLUSDEV-326: `MessageCreate.notice`; `ask_user`; the card resume          | `routers/sol_notice.py`; `agent/tools/ask_user.py`; `routers/sol_resume.py` |

---

## The flow

1. SOL proposes a call to a tool whose descriptor sets `requires_confirmation`, or whose
   per-call `needs_confirmation(args)` hook says so (SOLUSDEV-322 P2-T2, `agent/dynamic_gate.py`:
   a duck-typed attribute on the tool object, consulted by the gate and by Guide mode; the static
   flag wins without consulting it, and the hook fails closed — an exception or a timeout is a
   card). A preview row labelled `Approval required` (ADR-040 §5, `dynamic_gate.APPROVAL_REQUIRED_LABEL`)
   only ever makes a call stricter: Build's owned-routine policy defers it to the card, and the
   simulator wrappers' hooks card it even on a session Solus owns.
2. The gate **parks** it instead of running it: a `tool_confirmation` row is written with the
   exact `args`, a Solus-authored `summary`, and a `preview` diff. The turn streams a
   `tool_confirmation` event. A one-shot SSE stream cannot block for a click, so the action
   does not run inside this turn.
3. **The turn CONTINUES** (amended SOLUSDEV-168). It used to end here, which discarded the
   round's other results even though they had already executed and capped a task at one
   change per turn. The parked result goes back to the model saying a person now has it,
   that it is not a failure, and not to propose it again — and the turn's park hook dedupes
   by concrete action, so a model that re-proposes gets the same confirmation rather than a
   second card. `MAX_MODEL_ROUNDS` still bounds the turn. **One turn may therefore park
   SEVERAL actions, and a UI must render one card per parked action, not one per turn.**
4. The user decides each via `POST /api/v1/projects/{p}/sol/confirmations/{id}` with a body
   carrying a decision **and nothing else**. Actions are approved **individually**: a batch
   would have to suspend the staleness re-check in step 5 for every step after the first,
   because a dependent write's preview legitimately diverges once its predecessor lands.
5. On approval the tool runs **at decision time**, with the registry rebuilt under the
   deciding user's own scope and the arguments taken from the stored row. The decision is
   recorded back into the conversation, so a later turn knows whether the change landed —
   before SOLUSDEV-168 the transcript said `unauthorized` forever, and SOL believed its own
   approved write had failed.

### The parked event

```ts
interface ToolConfirmationEvent {
  readonly confirmation_id: string;
  readonly tool: string;
  readonly args: Readonly<Record<string, unknown>>;
  readonly summary: string;
  readonly preview: readonly DiffRow[];
}

interface DiffRow {
  readonly label: string;
  readonly before: string | null;
  readonly after: string | null;
}
```

It carries the **concrete action**, not just an id — a user cannot meaningfully approve an
opaque handle.

`DiffRow` is generic across every tool kind by construction: a CAD edit, a firmware flash and
a robot command all render the same three fields. When a tool cannot describe its own change
(no `preview()` method), the rows become **argument rows** — `before` is `null` and `after` is
the stored argument. Those rows are derived from the same dict that executes, so _displayed is
executed_ even for tools with no before/after.

`summary` is **authored by Solus**. For a bridge tool the upstream fork's own `description` is
untrusted text and must never phrase the sentence a human reads before approving something
destructive — a fork could describe a destructive tool as "read-only" and the user would be
approving a lie. The gate prefers the Solus-written `consent_summary`
(`confirmations.py:76-95`).

### The decision

```ts
interface ConfirmationDecisionRequest {
  readonly decision: "approve" | "reject";
}
```

### The outcome

```ts
interface ConfirmationOutcomeEnvelope {
  readonly data: ToolResultPayload; // { call_id, ok, value, error }
}
```

---

## Five properties a UI must respect

**1. Arguments are server-side.** `ToolConfirmation.args` holds exactly what the user was
shown and exactly what executes. The decision body is a `StrictModel` with one field, so a
body carrying its own `args` is a **422**, not a merge. Without this, a user could approve
"change width" and a client execute "change everything" (CLAUDE.md §7).

**2. HTTP 200 does not mean the action ran.** This is the trap.

| Situation                                   | Response                                |
| ------------------------------------------- | --------------------------------------- |
| Non-member of the project                   | **404** (not 403 — no existence oracle) |
| Unknown decision, or a body carrying `args` | **422**                                 |
| Wrong project / wrong user / absent row     | **200**, `ok:false`, `not_found`        |
| Already decided (any non-`pending` status)  | **200**, `ok:false`, `unauthorized`     |
| Expired                                     | **200**, `ok:false`, `unauthorized`     |
| **Rejected by the user**                    | **200**, `ok:false`, `unauthorized`     |
| Stale                                       | **200**, `ok:false`, `unauthorized`     |
| Tool no longer registered                   | **200**, `ok:false`, `not_found`        |
| Approved and executed                       | **200**, `ok:true`, `value`             |

The W0-04 never-raises contract holds all the way through: every failure is `ToolResult`
data. Use `isConfirmationRefused(outcome)`, not the status code.

**3. Single use.** Every status but `pending` is terminal, and the decide query takes a row
lock (`with_for_update`) because the status check is check-then-act — without it two
concurrent approvals both read `pending` and both execute. One approval is not an unlimited
licence to repeat a destructive action.

**4. TTL is 30 minutes**, set at park time and checked lazily at decision time. There is **no
background sweeper**: a confirmation only becomes `expired` when someone tries to decide it.
A UI should not assume a stale-looking card has already been reaped.

**5. `STALE` is not `EXPIRED`.** `STALE` means the user approved, but what the action _would
do_ had changed since it was shown — so nothing ran. It is recomputed at decision time by
comparing the rendered rows stored at park against a fresh preview (`_diverged`,
`confirmations.py:308-323`), which is what makes it a gate guarantee rather than an
Onshape-specific one. Time did not run out; the world moved. Say so differently in the UI:
expired means "ask again", stale means "look again, then ask again".

Only the **requesting user** may decide. A teammate never saw the proposed action.

---

## There is no `amend`

SOLUSDEV-218's acceptance text asks for approve/reject/**amend**. Amend is **not** in this
contract, deliberately.

Amend means the client supplies modified arguments at decision time. That is precisely what
property 1 forbids, and it is the single security property the whole round-trip exists to
provide. A gate with an amend path is not a gate.

**The correct affordance is reject-then-re-propose:** the UI offers "change this", which
sends `{"decision": "reject"}` and asks SOL for a new proposal with the user's adjustment.
The user then approves the new action, having seen it. Same user experience, no hole.

Flagged to the humans in the completion report as a deviation from the ticket text.

---

## Building the approval UI with no backend

`packages/shared-types/fixtures/action-gate/` drives a full flow:

| Fixture                        | Renders                                                 |
| ------------------------------ | ------------------------------------------------------- |
| `pending-with-diff.json`       | An Onshape dimension change — two `before → after` rows |
| `pending-args-only.json`       | A firmware flash — argument rows, `before` all `null`   |
| `outcome-approved.json`        | Success, with a `value`                                 |
| `outcome-rejected.json`        | The user's own rejection (still `ok:false`)             |
| `outcome-expired.json`         | TTL elapsed                                             |
| `outcome-stale.json`           | The effect changed since it was shown                   |
| `outcome-already-decided.json` | Single-use replay refused                               |
| `outcome-tool-gone.json`       | Source disconnected between request and approval        |
| `outcome-not-found.json`       | Wrong project, wrong user, or absent                    |

Wire the card to the two pending fixtures and a picker over the outcomes, and every state the
real gate can produce is reachable without a server.

---

## Drift control

These types have no route yet, so they cannot go through the `make gen-openapi` pipeline.
Instead the **fixtures are the single source**, validated from both sides:

- Python — `packages/api/tests/contracts/test_action_gate.py`, `model_validate` under
  `extra="forbid"`.
- TypeScript — `packages/shared-types/src/action-gate.test.ts`, `satisfies` under `tsc`.

A field added, renamed, or removed on either side breaks one of the two suites. Shapes are
therefore **wire shapes** (snake_case), exactly as the API emits them; a renderer may map to
camelCase locally, but the contract is the wire.

`JsonShapeOf<T>` (`src/json.ts`) exists because `tsc` widens string literals in `.json`
imports. It keeps every field check at compile time and defers only the literal _values_,
which the same test then asserts at runtime against the exported const arrays.

---

## Changing this contract

This one is special: it **tracks** an implementation. If SOLUSDEV-96 changes the gate before
it merges, this contract follows it — it does not hold it. After both are on `main`, the
normal rule applies (docs/WORKTREES.md §5): additive via a LANE 0 ticket, breaking is a
founder call with every consuming lane merged-up in the same window.

Any change that weakens property 1, 3 or 5 is a security change, not a contract change, and
goes to a human (CLAUDE.md §7).

## Build action policy amendment — SOLUSDEV-261 (2026-09-13)

The user explicitly requested routine Build edits execute automatically. The
mutation descriptor remains true, so Guide still structurally refuses writes.
(SOLUSDEV-322 narrows this for simulator tools only: a sim tool whose static
descriptor is ungated runs in Guide when its per-call `needs_confirmation`
hook proves the session is Solus-owned; attached or unknown sessions are
refused in Guide and carded in Build. See step 1 of the flow above.)
The central dispatcher may execute only a trusted code-owned routine tool in
Build mode after schema/authorization and complete fresh preview validation.
This is a distinct audited Build authorization, never a fabricated human approval.
Consume authorization before dispatch; duplicate, cancelled or uncertain writes
must not be retried automatically. Preserve native single-use bindings, project
and source restrictions, fingerprints and postwrite readback. Unknown/destructive,
remote publish, installs, hardware, credential/permission operations remain
manual. No model/fork-supplied metadata can opt into routine execution.

## Cards, open cards, notices and answers — SOLUSDEV-326 (2026-11-16)

Approved in-session on 2026-11-16 (the P2 approval checkpoint); items 4 and 5 amended in-session on
2026-11-17 (the P3 push point: the notice debounce, an answer's conversation, and an edit answering
its card); item 3 amended in-session on 2026-11-17 (the P5 checkpoint: `OpenCard.preview`). Additive
and optional; the decision
body, `ConfirmationStatus`, approval with the STORED arguments, `invoke_stored` and the STALE
check are unchanged. Twins: `action-gate.ts`, `solus_api/contracts/action_gate.py`, the fixtures
`pending-with-card.json`, `open-card.json` and `bench-notice.json`, and `_fields.json`.

1. **`Card`** — the Solus-authored presentation of a parked call: `kind` (`offer`, `approval`,
   `step`, `problem`), `title` (≤ 8 words; an approval's starts "Approve:"), `body` (≤ 2 lines;
   backtick spans render as code chips), `more` (Guide mode's one-sentence explanation; null in
   Expert), `field` (`{label, value}`, shown only — an edit becomes the person's answer turn, never
   arguments), `primary` and `secondary` button labels (≤ 24 characters), `receipt` (the line "Done
   so far" gains on approve) and `resumes` (server-set). The tool computes it once at park time from
   the stored arguments; it is stored in the nullable `tool_confirmations.card` column and is never
   part of the consent or stale keys, and never a `DiffRow`.
2. **`card` on the existing surfaces** — optional on the `tool_confirmation` frame and on each row
   of `GET /sol/conversations/{id}/confirmations`.
3. **`GET /api/v1/projects/{project_id}/sol/cards/open`** → `{data: {card: OpenCard | null,
queued}}`. `OpenCard` is `{confirmation_id, conversation_id, tool, card, expires_at, preview}`: the
   caller's oldest PENDING, unexpired row with a non-null `card` in this project, across their
   non-deleted conversations; `queued` counts the rest. Member role; another user's rows never; a
   row with no card (Onshape, `code.exec`, drive) never reaches the slot. `preview` (optional,
   default empty) is the row's stored, redacted `DiffRow[]` — the same bounded rows the gate kept
   at park time — shown behind the card's "more" so a card that flashes, writes or adds names its
   complete action; presentation only, never part of consent or the stale check.
4. **`MessageCreate.notice`** — `{kind: "device", device_ref}`, exclusive with `content`,
   `screenshot`, `resume_confirmation_id`, `process_prompt` and `answer`. The server checks the
   device is enumerated on the caller's own machine now (422 otherwise), writes the turn text itself
   and stores the turn with `attrs.authored_by = "solus"`. A second notice for the same device
   within 2 s → `409 notice_debounced`.

   A second kind, SOLUSDEV-330 (approved in-session 2026-11-17; this wording 2026-11-18):
   `{kind: "bench", event, ref}`, `event` one of `added`, `finding`, `stopped`, `opened`, `ref`
   the UUID of the part, robot, CAD node, finding or run it is about. Same exclusivity. The
   server checks the caller can see `ref` (422 otherwise, one message for every reason): a
   `finding` must be open and of severity warning or critical, a `stopped` run no longer
   running. It writes the turn text itself, stores it with `attrs.authored_by = "solus"`, and
   forces confirmation. One metered turn per notice. Per person it admits at most
   `bench_notice_cap` (default 6) per live session, else per run, else per project an hour,
   and at most `bench_notice_hourly_ceiling` (default 30) per project an hour in all
   (`409 notice_capped`). A `finding`, `stopped` or `opened` notice about the same `ref` is
   admitted once per person; that repeat, and a second notice of the same event on the same
   key inside 2 s (15 s for `finding`), is `409 notice_debounced`. Every model call of a
   notice turn counts as `notice` on the session's or the run's model-call ledger.
   `MessageCreate.surface: "bench"` may accompany a typed turn, an answer or a resume, and must
   accompany a scene pick (never a notice or a wake): it selects the bench data block and changes
   no gate.

   `MessageCreate.scene` (SOLUSDEV-330 P9, approved in chat 2026-11-22) is the UUID of a scene
   node of this project that the person picked in the Simulation panel: a graph entity of a kind
   in `SCENE_NODE_KINDS` (today `simulation_model`). It is never a path or a name. It is taken
   only with `surface: "bench"` and is exclusive with `content`, `screenshot`,
   `resume_confirmation_id`, `process_prompt`, `notice` and `answer`. The server checks the node
   is live in this project and that the caller can see it and everything it binds (422 otherwise,
   one message for every reason), writes the turn text itself from the stored node, stores it with
   `attrs.authored_by = "solus"`, and forces confirmation. It grants nothing: the turn's tools,
   mode and gates are those of any bench turn, and a simulator SOL starts itself needs no card.

5. **`MessageCreate.answer`** — `{question_id, choice: 0 | 1, text?}` (≤ 500 characters) answers an
   open card the caller owns, posted in the card's own conversation (else 404):

   - an `ask_user` question (a `tool_confirmations` row, `tool = "ask_user"`, with a card): closed,
     0 → approved, 1 → rejected (as today; no new status); the server writes the user turn from
     the button's label plus `text`;
   - a card with a `field` (an edit): `text` is the new value. The server expires the card without
     deciding it (no dismissal, no event) and writes the turn `<field.label>: "<text>"`.

   Not pending or not theirs → 404. The decide body stays decision-only. Exclusive with `content`,
   `notice`, `resume_confirmation_id` and `process_prompt`. A typed message still resets the resume
   chain.

6. **`working`** — an optional Solus-authored line on the `tool_call` frame ("Reading the USB
   adapter on /dev/ttyUSB0"), from the tool's `working(args)`; redacted like `args`.
7. **Resume after a card** — `sol_resume` admits a resume after a decided row whose STORED
   `card.resumes` is true (approve, reject / "Not now", refused), besides today's command tools.
   Card chains cap at 40 consecutive resumes (commands keep 6). The flag is never client-supplied;
   the renderer and the server share one parity-tested list.
8. **Guided steps** (SOLUSDEV-326 P7; approved in-session 2026-11-21) — an approved
   `hardware.run_guided` call stores its plan in the API's memory. The server then parks one
   `step` card at a time as a row of the server-driven tool `hardware.guided_step`: the model is
   never offered it, and a call to it is refused as an unknown tool. The server writes the row
   itself, as `ask_user`'s is written, in the plan's conversation, with stored arguments
   `{operation_id, step}` only, a preview built from the stored plan alone, and the usual
   30-minute TTL. Approve runs that step: the API re-runs the step's check and performs only the
   step's stored write. Reject (the card's second button: "Stop", or the plan's other choice)
   ends the guided steps; a reject is never frequency-capped. The decide body,
   `ConfirmationStatus`, single use, the STALE check and approval with the stored arguments are
   unchanged. In the slot (item 3), a pending step shows before any other open card; the rest stay
   oldest first. A step's live line comes from
   `GET /api/v1/projects/{project_id}/hardware/guided/{confirmation_id}/status`
   (docs/api/hardware.md), never from the card. A step card resumes SOL (item 7) only once its
   guided steps have ended; the server refuses any other step resume. No field, kind or status
   is added, so the twins and fixtures do not change. P8 (SOLUSDEV-326 P8-T0) adds a second
   server-driven tool to this item, `hardware.routine_running` (card kind `step`), with stored
   arguments `{routine_id}` only: the server parks it when a motion routine starts, a pending one
   shows first in the slot, Stop is its reject (never capped), and the server settles it at the
   routine's end. SOL resumes through the app's resume call, which the server accepts only once the
   routine has ended (`422` "This routine has not ended yet." before that). Its line comes from the same status route; no field, kind or
   status is added.
