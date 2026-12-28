# DECISIONS.md — Solus Architecture Decision Records

This file is the authoritative record of locked decisions. It sits at the top of the document authority hierarchy (see CLAUDE.md §3). Agents read it and treat it as settled; agents never modify it. Decisions change only through deliberate human revision of an entry (mark the old entry Superseded, add the new one). Each entry: context, decision, alternatives rejected, and when to revisit.

All entries below were codified 2026-06-06 from the initial planning cycle.

> **Provenance note (2026-07-04, SOLUSDEV-72):** ADR-023–028 and the 2026-07-04 amendments/status changes on ADR-003, ADR-009, ADR-010, ADR-015, ADR-017, and ADR-018 were drafted by an AI agent under the founders' explicit instruction during SOLUSDEV-72 and are committed by a human — consistent with the human-owned-file rule (CLAUDE.md §5/§10). Each carries a dated `SOLUSDEV-72` marker.

---

## ADR-001: Graph-centric architecture (the Robotics Context Model)

**Status:** Accepted
**Context:** Solus's value is cross-domain reasoning over a robot's code, electronics, mechanical design, and runtime.
**Decision:** The unified graph (typed entities + typed relations) is the core abstraction. Connectors write to it; checkers, the fingerprint matcher, and the SOL Agent read from it. No feature reasons over tool-specific raw data directly.
**Rejected:** Per-tool feature silos; document-store representations.
**Revisit when:** Never expected — this is the product thesis.

## ADR-002: Python 3.12 + FastAPI backend

**Status:** Accepted
**Context:** Reasoning layer (LLM orchestration), robotics ecosystem (URDF, MuJoCo, ROS, KiCad APIs), and agent-friendliness are all Python-native. Two-developer team leaning on AI agents.
**Decision:** FastAPI + Pydantic v2 + SQLAlchemy 2.0/Alembic for the core API and orchestration.
**Rejected:** Node/TS (language boundary to all intelligence code), Go (weak robotics/ML ecosystem), Rust now (see ADR-004), Django (heavier, less async-native).
**Revisit when:** Specific hot paths prove too slow — swap those behind their seams (ADR-005), not the whole backend.

## ADR-003: PostgreSQL on AWS RDS, with pgvector

**Status:** Accepted
**Context:** Need relational integrity for the graph/teams/billing plus vector search for embeddings (fingerprint, retrieval).
**Decision:** Single managed Postgres with pgvector. Alembic migrations. Team-scoped access on every query.
**Rejected:** SQLite (no multi-tenant production story), Mongo (graph integrity), dedicated graph DB (premature; Postgres handles our scale).
**Revisit when:** Graph query patterns outgrow relational modeling at real scale.
**See also (2026-07-04, SOLUSDEV-72):** ADR-027 locks the concrete graph/pgvector schema conventions (`graph_entity`/`graph_edge`, `Vector(1536)` ivfflat, `canonical_part_id`) and records the Neo4j-evaluated-and-deferred decision behind a graph-access seam.

## ADR-004: Rust deferred to the next build cycle

**Status:** Accepted
**Context:** Rust (with yrs CRDTs) is the right long-term core for real-time collaboration and high-frequency telemetry, but a from-scratch Rust build doesn't fit the current 3-month cycle, and agents are slower/less reliable in Rust.
**Decision:** Ship this cycle in Python/TypeScript. Plan the Rust migration of the telemetry/collaboration core for the post-summer cycle.
**Rejected:** Full Rust rewrite now (timeline-fatal); tch-rs for ML ever (PyTorch ecosystem wins).
**Revisit when:** Post-summer cycle planning, or earlier if telemetry throughput becomes a real bottleneck.

## ADR-005: Clean seams around performance-critical boundaries

**Status:** Accepted
**Context:** Python has real limits in high-frequency realtime and CPU-bound work; we want surgical future swaps (ADR-004) instead of rewrites.
**Decision:** Telemetry streaming is an isolated service behind a stable WebSocket interface. Checkers are pure stateless functions (graph in, warnings out). All heavy analysis runs as background jobs (ARQ + Redis), never in the request path.
**Rejected:** Monolith with inline analysis.
**Revisit when:** N/A — the seams are the point.

## ADR-006: AWS with App Runner/ECS Fargate; no Kubernetes this cycle

**Status:** Accepted
**Context:** Two developers, no K8s operational experience, a handful of services.
**Decision:** Containers on App Runner or ECS Fargate; ECR; S3 for files; Secrets Manager; CloudWatch. GitLab CI builds and deploys.
**Rejected:** EKS/Kubernetes (weeks of ops overhead, zero product benefit at this scale).
**Revisit when:** >10 services, a dedicated platform engineer, or orchestration needs Fargate can't meet.

## ADR-007: GitLab monorepo + GitLab CI

**Status:** Accepted
**Decision:** Single monorepo. CI stages: lint → type-check → test → secret scan + dependency audit → build → deploy staging → deploy production on main merge. Protected main; MR-only.
**Rejected:** Polyrepo (coordination overhead for a 2-person team), GitHub (team preference: GitLab).

## ADR-008: Frontend — Electron + React + TypeScript + Vite + Tailwind + Zustand

**Status:** Accepted
**Context:** Desktop-first product; team knows the stack; Tauri is attractive later but a migration distraction now.
**Decision:** Electron this cycle. Strict TS, typed API client, Zustand state, feature-panel component scoping.
**Rejected:** Tauri now (pairs naturally with the Rust cycle, ADR-004), web-only (hardware access needs desktop).
**Revisit when:** The Rust cycle — Tauri shell rides along.

## ADR-009: Managed auth (Supabase Auth)

**Status:** Accepted
**Decision:** Supabase Auth for signup, magic links (academic users), password and GitHub OAuth. Backend validates JWTs; team scoping in our middleware.
**Rejected:** Rolling our own auth (never), Auth0 (cost at our stage).
**Revisit when (hardening — tracked, deferred, 2026-07-04, SOLUSDEV-72):** The backend currently validates Supabase JWTs via **HS256 shared-secret** — the signature IS cryptographically verified and `exp`/`aud` are checked, so forged tokens do **not** pass; **this is not a current vulnerability.** Migrating to **Supabase JWKS / RS256 (asymmetric) verification** (verify against a rotating public key; the backend holds no signing secret) and adding an **issuer (`iss`) check** is a deferred hardening item requiring a coordinated Supabase-config + code change. Not urgent — schedule when asymmetric signing keys are provisioned.

## ADR-010: SOL Agent is an orchestrator, not a custom multimodal model

**Status:** Accepted
**Context:** A trained-from-scratch multimodal robotics model is a multi-year research effort. The graph already performs structural multimodal fusion.
**Decision:** The agent orchestrates: pulls subgraph context, invokes validated tools (checkers, geometry analysis, retrieval), calls hosted LLMs (Claude) for reasoning, combines results. Specialized models plug in as tools behind the tool interface.
**Rejected:** Training custom foundation/multimodal models this cycle; monolithic model ingesting raw CAD/code/schematics.
**Revisit when:** ≥10–15K labeled interaction examples exist (see ADR-011) — then fine-tuning specialized models (e.g., heterogeneous GNNs for change-impact) becomes justified.
**See also (2026-07-04, SOLUSDEV-72):** ADR-026 locks the multi-model routing mechanics (the `route()` function, the model catalog as config, complexity-tier routing, and per-call cost tracking) the orchestrator uses.

## ADR-011: Data collection without a training pipeline

**Status:** Accepted
**Decision:** Every meaningful interaction (sync, diagnosis, fingerprint confirm/reject, warning accept/dismiss, fix outcome) is logged as a structured, consented event per the event schema. No training infrastructure this cycle. ToS must permit anonymized use for model improvement.
**Rejected:** Building training pipelines now (wasted months), not collecting (forfeits the long-term moat).

## ADR-012: Fingerprint matching ships as weighted heuristics + human confirmation

**Status:** Accepted
**Context:** Cross-tool entity identity (CAD part = schematic IC = ROS node) via four signals: semantic, supply chain (MPN), topological, spatial.
**Decision:** v1 combines signals with fixed weights into a confidence score; users confirm/reject proposed matches; confirmations link entities and become labeled data. Spatial signal is lowest weight (coordinate-frame fragility) and built last.
**Rejected:** Learned matcher now (no data yet).
**Revisit when:** Confirmation data is sufficient to train the learned version.

## ADR-013: Robotics autocomplete = checker library, not a predictive model

**Status:** Accepted
**Decision:** Proactive cross-domain warnings come from a library of pure-function checkers (pin conflicts, bus addresses, voltage, power budget, casing-port occlusion, deployment version mismatches, lifecycle flags, etc.) triggered on change, with LLM-generated explanations. System-level proving = all checkers run concurrently as a background job. Part compatibility = the parts-focused checker subset.
**Rejected:** Neural prediction of failures (no training data; rule precision builds trust first).

## ADR-014: MuJoCo as the built-in sim; integrate with external sims, don't compete

**Status:** Accepted
**Decision:** Live Bench ships Sim mode (MuJoCo from the team's URDF/CAD, updating on CAD sync) and Real mode (serial/ROS telemetry) behind one UI and one telemetry packet format. Isaac Sim/Gazebo are integration targets (read their data), never competitors. No parallel-environment RL infrastructure, no photorealistic rendering, no experiment-tracking product (integrate W&B/MLflow instead).
**Rejected:** Building a simulator/training platform (Isaac/Antioch's territory; years of work).

**Amended (2026-09-12, SOLUSDEV-261; approved in chat):** SOL may start and stop an installed external simulator and, through the central confirmation gate, load a workspace model, edit graph-derived sensor positions or joint limits, and run a named routine with explicit joint ranges. Telemetry remains on the shared Live Bench transport; this does not introduce a simulator, training platform, or arbitrary-code execution interface.

**Amended (2026-11-10, SOLUSDEV-322; approved in chat against the concrete text below):** SOL may open the user's own Gazebo worlds (Classic, Ignition and gz families behind one `gazebo.*` tool set; a cell a family lacks answers `unsupported_on`) and Isaac stages, attach to a simulator the user already started, find or insert the robot, read joint and sensor state, set joint targets, pause, play, step and reset time, and run bounded named routines. Whether an action needs a confirmation card is decided per call, API-side, from a server-owned ownership ledger (`sim_session`), never from a companion claim: in a session Solus started these actions run with no card in Guide and Build; in a session the user started, or one the ledger cannot prove, they card in Build and are refused in Guide; writing the user's own files (`save_world`, `save_stage`) always cards. Both simulator servers are `exposure: internal`, so only the owned `gazebo.*`/`isaac.*` wrappers are model-facing. Solus-generated models reach the machine as sha256-verified chunks under `.solus/sim/models/<sha256>/`, never at arbitrary paths. Sim telemetry carries a session-level provider tag so it resolves to the same part nodes as real hardware; routine results are Runs with `origin="sim"` and rung-4 sim facts on the robot, retained 30 days or the newest 20 per robot (pinned, baseline and finding-linked runs are kept). Remote Isaac, a simulation UI, policy rollouts and sim-to-hardware transfer stay out of scope. For these tools this supersedes the 2026-09-12 amendment's per-action gate; ADR-014's core (MuJoCo built in, integrate rather than compete) is unchanged.

**Amended (2026-11-15, SOLUSDEV-326; approved in chat against the concrete text below):** A routine recorded on a sim Run may be replayed on physical hardware only through hardware.run_routine:

- always an approval card, never auto-run, never skipped by a sim-session ownership ledger;
- the card shows the full routine, what the sim predicted, and the hardware bounds actually used (the active.py caps, config limits, torque or current limit);
- bounds are re-derived from the robot's own config at decision time; the sim's joint ranges never widen them;
- the sim result is evidence for the user, never proof of physical safety.

Everything else in the 2026-11-10 amendment stands.

## ADR-015: Customer tiers — one product, tiered go-to-market

**Status:** Accepted
**Decision:** Individuals (self-serve, product-led), Teams (core segment, founder-led), Education/student teams (flat-license design partners, e.g., FSAE), Enterprise (deferred: inbound only, quote don't build — but never foreclose self-hosting/SSO/audit logs architecturally). No segment-exclusive features. The individual→team upgrade flow is a first-class requirement.
**Rejected:** Enterprise-first (procurement cycles kill a seed-stage company), hobbyist-first pricing.
**Clarified (2026-07-04, SOLUSDEV-72):** These are go-to-market **segments** (who we sell to and how), distinct from the billing **plans** (BASIC / PRO / ENTERPRISE, ADR-023). The individual→team upgrade is realized structurally by the auto-created personal team (ADR-025), so it is a billing/scope transition, not a data migration.

## ADR-016: SOL modes are a universal setting

**Status:** Accepted
**Decision:** Guide mode (teaches, explains, assumes domain unfamiliarity) and Expert mode (terse, leads with answers) — per-user, switchable anytime, available on every tier. Every feature producing natural-language output consumes the mode setting.

**Action-mode amendment (2026-09-13, SOLUSDEV-261; explicitly requested in-chat):** The separate Build action mode executes routine integration edits automatically under the authenticated user’s permissions. As requested: “on build mode, it should just auto build with full permissions” and “if it needs to do something drastic, like deleting something, or it doesn’t know what to do just give a small approval card”. Routine execution retains schema validation, project/source authorization, complete current previews, stale-state protection, single-use execution and truthful readback/auditing. Destructive actions, remote publication, installs, hardware access, credential/permission changes and unclassified actions retain compact human confirmation; ambiguous intent requires clarification. Guide action mode remains read-only. This refines central confirmation references for routine Build actions; it does not authorize blanket tool, tenant, or vendor-permission bypasses.
**Rejected:** Modes as a tier differentiator.

## ADR-017: Pricing — no free-forever tier; base subscription + credit allowance

**Status:** **Superseded by ADR-023 (pricing structure) and ADR-024 (credits)** — 2026-07-04, SOLUSDEV-72. _(Earlier: Accepted; amended 2026-07-03 to make the team credit allowance per-user, not pooled.)_
**Superseded:** The three-plan structure (BASIC / PRO / ENTERPRISE) in ADR-023 replaces the Individual/Team-seat pricing described below; the per-user credit model is carried forward and detailed in ADR-024. The body is retained for history only — do not read it as the current pricing.
**Decision (historical):** Trial-then-pay (30-day or active-days trial; no card to start). Individual: $20/mo (annual ≈ $192) including a monthly credit allowance. Teams: per-seat ($50 academic / $120 commercial, 3-seat min); each member gets a **per-user** monthly credit allowance — credits are per-user regardless of team, so they follow a user across the individual→team upgrade — under admin-controlled per-team spending caps. Education: flat ≈$1,500/yr unlimited-seat license. Enterprise: quoted; committed-use credit blocks later.
**Rejected (historical):** Free-forever tier (support load, weak demand signal).
**Amended (2026-07-03, SOLUSDEV-72):** Originally specified a _pooled_ team credit allowance and rejected per-member allowances (rationale: robotics usage is lumpy, pooling absorbs spikes). Superseded by per-user allowances: usage attribution is per-user (feeds ADR-011 cost-calibration and user history), credits/history stay portable across the individual→team upgrade (ADR-015 first-class flow), and one code path serves solo and team users (W0-01 keys `credit_balance`/`credit_ledger` by `user_id`). Spike-absorption is consciously traded away; per-team spending caps (ADR-018/019) still bound runaway cost, so tenant cost-safety is unaffected.
**Revisit when:** Real usage data exists to tune plan limits, pack sizes, and prices (see ADR-023/024).
**See also (2026-11-08, SOLUSDEV-319):** ADR-042 narrows the rejected free-forever tier with one exception: a free ACADEMIC plan that requires a proven academic email, expires, and caps cost.

## ADR-018: Metering in credits, not tokens; ambient checks unmetered

**Status:** Accepted
**Decision:** Model-backed actions (agent queries, deep diagnoses, fingerprint LLM checks, proving runs) consume credits; pure-logic checkers and ambient autocomplete are unmetered. Allowance sized so 100% consumption ≈ model cost (base fee is margin). Overage: top-up packs or opt-in metered overage with user/admin-set caps — never silent charges. At the cap: graceful degradation to a cheaper-model "lite mode" with a banner, not a dead product. Always-visible usage meter.
**Rejected:** Raw token metering (incoherent across orchestrated models; blocks model swaps), metering the ambient layer (kills the feature psychologically).
**Amended (2026-07-04, SOLUSDEV-72):** The credit-accounting specifics — purchase packs ($10/$25/$50/$100), the immutable append-only `credit_ledger` plus a cached per-user `credit_balance`, the **config-driven** token→credit conversion rate (embeds margin, calibratable), and the cost-capped free trial — are specified in ADR-024. This ADR's core stands unchanged: metering is denominated in credits (not tokens) and the ambient checker layer is unmetered.

## ADR-019: One budget system for security and billing

**Status:** Accepted
**Decision:** The per-user/per-team rate limits, token/cost budgets, spending caps, and loop guards mandated by CLAUDE.md §7 (model orchestration security) are the same mechanism that enforces ADR-017/018 billing. Build once, serve both.

**Amended — 2026-08-15, SOLUSDEV-138/139 (approved in-chat during Lane E Phase 1):** Query embeddings issued by the W0-07 systems seam (`DbSolSystems`) run `allow_unmetered=True`. Rationale: the seam deliberately carries no user identity; embed volume is bounded upstream by the credit-gated (402) and frequency-capped (429) turn admission, so no capped or anonymous path can reach an embed; per-call cost is sub-cent. Revisit when identity plumbing reaches the seam or embed volume becomes material in billing.

**Amended — 2026-08-30, SOLUSDEV-167 (approved in-chat during Phase 1):** "One budget system" governs **model** cost. **Third-party integration API quotas are a SECOND, separate budget and are metered separately**, because they are denominated in a unit Solus neither buys nor can convert: a provider's own call allowance. Onshape's is **2,500 calls per YEAR per Onshape user** on Free/Standard/EDU (only 2xx/3xx counted; exhaustion answers HTTP 402) — an annual, per-provider-account quantity that a credits-shaped mechanism cannot express, since a sliding window cannot bound a year and credits cannot be spent to buy more of it.

Concretely: outbound provider calls are counted per **provider account** (not per team — the provider meters the user, so a team-keyed annual counter would hand one account N allowances), in Redis, at the connector's single HTTP chokepoint. Above a configured fraction of the allowance, `scheduled` and `agent` traffic degrades to cache-only while a user's explicit action still reaches the provider; above the allowance, or once an observed 402 latches, everything is refused. ADR-018's "sync is unmetered" **stands unchanged** — this meters provider quota, never credits, and nothing here reaches the credit ledger. Per ADR-024, an accounting write never fails a user's request: the meter fails **open**.

**Honest limit, recorded because it shapes the UI:** the true remaining allowance is unknowable from inside. Solus counts only its own calls from whenever the counter was created, so the ledger reads low for an account that was already partly spent. The only authoritative exhaustion signal is the provider's own 402. Any surfaced position must be labelled an estimate.

**Rejected:** extending the credits mechanism with a second unit (bends a credits-shaped system around an annual call count, and would imply provider quota is purchasable); leaving it unmetered (the failure this ticket exists to fix).

## ADR-020: The orchestration protocol governs all feature development

**Status:** Accepted
**Decision:** Features flow through CLAUDE.md §5: spec packet → mandatory design-review gate (critique/suggestions/questions, wait for answers) → execution plan (decomposition, dependency graph, parallel-vs-sequential, file ownership) → execution (in-process subagents by default; worktree workers for long parallel builds; tmux pane convention with 4-pane → new window) → verification (tests, fresh-context review subagent, security subagent) → handoff (completion report + COWORK_QA file). TDD is mandatory throughout.
**Rejected:** Ad-hoc agent sessions; agents self-merging.

## ADR-021: Ticket-based branching; agents never touch the remote or main

**Status:** Accepted
**Decision:** One ticket (e.g., `SOLUSDEV-34`) = one feature branch (`SOLUSDEV-34-implement-onshape-integration`) = one MR. Subagent worktrees branch from the feature branch (`SOLUSDEV-34/<task>`), merge back into it via the orchestrator, and are cleaned up. Agents commit locally as workflow mechanics with ticket-referencing messages, but never push, never open/merge MRs, never touch main, never rewrite human-seen history. Humans review the integrated feature branch, make final commits, push, open the MR, and merge after code review.
**Rejected:** Agent-opened MRs (earlier draft; reversed by founder decision), direct-to-main agent work.

## ADR-022: Directory structure is descriptive, not prescriptive

**Status:** Accepted
**Decision:** The repo tree in CLAUDE.md is a current-state map. Contracts, the document authority hierarchy, and the clean-seam principle are stable across restructurings; the tree itself evolves through DECISIONS.md revisions, with the map and architecture diagrams updated in the same MR as any restructure.

## ADR-023: Pricing — three plans (BASIC / PRO / ENTERPRISE), limits stored as data

**Status:** Accepted — 2026-07-04, SOLUSDEV-72. Supersedes the pricing structure in ADR-017. **Amended 2026-08-08 (SOLUSDEV-102, founder-approved in-chat):** PRO price set to $35/month (was $30); plan starting-credit grants added (amounts and mechanics in ADR-024).
**Context:** The Individual/Team-seat structure (ADR-017) conflated "who the customer is" with "what they pay for," and hardcoded plan assumptions leak into enforcement. We want three clear plans and limit-enforcement that reads data, not plan names.
**Decision:** Three subscription plans:

- **BASIC** — $25/month or $200/year. **Full feature access**, including the advanced models for the SOL agent. Starts with a one-time **2,500-credit** grant (ADR-024). Limits: up to **4** connected integrated services, create/join up to **3** projects, create/join up to **2** COLLABORATIVE teams (the auto-created personal team, ADR-025, does **not** count).
- **PRO** — no limits: unlimited integrations, projects, and teams. Starts with a one-time **10,000-credit** grant (4× BASIC, ADR-024). For $35/month or $300/year _(amended 2026-08-08 — was $30/month)_.
- **ENTERPRISE** — variable per-seat pricing. The org fills out an application form (what they do, seats needed); we send a per-seat offer by email; they accept/decline; on accept, enterprise is set up (automatically or via manual back-and-forth). Fields: `seat_count`, custom `price_per_seat`.

**Cross-plan invite enforcement:** when a user is invited to (or tries to join) a project/team, the limit check is against the **invitee's own** plan limits — e.g. a BASIC user already at their project limit cannot be invited/join. This is a **HARD BLOCK** with a clear message, never an overflow-and-warn.

**Limits are stored as data on the subscription**, not in code: a `limits` JSONB (`max_integrations`, `max_projects`, `max_teams`; `null` = unlimited), populated from plan defaults and **overridable for Enterprise**. Enforcement reads this field and **never hardcodes plan names** (ADR-018/019 budget-and-limit machinery is the enforcement home).
**Clarified (2026-10-07, SOLUSDEV-313, founder-approved in-chat):** Limits remain stored as data. A subscription may carry a staff-set `limits_override`, merged per key over plan defaults (explicit `null` = unlimited; an absent key falls through to the plan default). Billing events never write or clear the override. Enforcement reads only the effective limits (override merged over plan defaults) and never plan names.
**Rejected:** Individual/Team-seat pricing (ADR-017; conflated segment with plan); hardcoding plan names in enforcement branches (blocks Enterprise overrides and per-plan tuning); overflow-and-warn on invites (ambiguous billing, silent overage).
**Revisit when:** Real usage data allows tuning limit values and prices; if a plan between BASIC and PRO proves needed.
**Amended (2026-11-08, SOLUSDEV-319, approved in-chat):** a fourth plan, ACADEMIC, is added by ADR-042. Its limits are BASIC's defaults, stored as data like every plan's.

## ADR-024: Credits — per-user, packs, ledger + cached balance, cost-capped trial

**Status:** Accepted — 2026-07-04, SOLUSDEV-72; **amended 2026-07-04 (W0-03)** — margin default + debit-failure policy locked; **amended 2026-08-08 (SOLUSDEV-102, founder-approved in-chat)** — plan starting-credit grants added (see Decision); **amended 2026-10-19 (SOLUSDEV-236, approved in-chat)** — 14-day trial length and trial-expiry policy (see Decision). Refines ADR-018; carries forward the per-user credit model from ADR-017's 2026-07-03 amendment.
**Context:** Credits meter model-backed usage (ADR-018). We need per-user attribution, a purchasable top-up path, an auditable balance, and a trial that cannot run up an unbounded bill — all before we have real cost-per-operation data.
**Decision:**

- Credits are **per-user, with NO pooling** — regardless of whether the user is solo or in a team.
- **Purchase packs:** $10 / $25 / $50 / $100, each displayed with an **estimated** query count. Estimates are **provisional** (no real cost-per-operation data yet): ship conservative, calibrate post-pilot.
- **One-month free trial**, which must be **cost-capped** — a bounded credit grant, never unlimited. _(Length amended 2026-10-19 to 14 days — see Trial expiry below.)_
- **Trial expiry (2026-10-19, SOLUSDEV-236; approved in-chat):** The free trial is **14 days** (`stripe_trial_days` and the account-creation trial both read one config value). This replaces the "one-month" wording above. When a trial that isn't backed by Stripe (`status = trialing`, no Stripe subscription) passes `expires_at`, it is **expired**. This is checked when a request comes in, the way staff comps are; there's no new status value and no cleanup job. An expired trial blocks **model-backed (metered) usage** with `trial_expired` until the user subscribes. Purchased pack credits still unlock spending. Projects, data, sync and unmetered features are never blocked. Stripe-backed trials follow Stripe's own status and are never blocked by this rule. Each block emits `orchestration.blocked{reason: "trial_expired"}`.
- **Development exception (2026-09-12, SOLUSDEV-261; explicitly approved in-chat):** Explicitly allowlisted development accounts may bypass credit and trial limits only in development environments. Cost logging, production limits, and tool approvals remain enforced.
- **Plan starting credits (2026-08-08):** each paid plan carries a **one-time** credit grant applied when the plan first becomes live for a user — **BASIC 2,500**, **PRO 10,000** (4×) — sized so BASIC comfortably covers two projects of normal SOL usage. Idempotent per (user, plan): renewals never re-grant; upgrading BASIC→PRO grants PRO's amount once. Amounts are **CONFIG** (calibratable like the trial grant), never hardcoded in enforcement. Ongoing top-ups are the purchase packs — buying credits never requires a plan upgrade.
- **Accounting:** an immutable, append-only **`credit_ledger`** is the source of truth, plus a cached per-user **`credit_balance`**. The **token→credit conversion rate embeds the margin and is CONFIG** (calibratable), never hardcoded. Per-call debits are written by the post-call cost hook (ADR-026).
- **Conversion + margin (W0-03):** `credits = ceil(dollars × margin_multiplier × credits_per_dollar)`, prices in USD per 1M tokens, `ceil` so a real call never bills 0. **`margin_multiplier` defaults to 2.0** — it covers infra + failed/retried calls + trial grants + profit (NOT pure profit, which is why 2.0, not ~1.25). Both `margin_multiplier` and `credits_per_dollar` live in config (`models.yaml`), provisional until pilot calibration.
- **Debit-failure policy (W0-03):** the model call already ran and was paid for — **never fail the user's request on the accounting write**. On debit failure (DB down, race), serve the result and enqueue the debit to a reconciliation / dead-letter path (ARQ + Redis); reconcile later.

**Rejected:** Pooled team credits (ADR-017 original; breaks per-user attribution and upgrade portability); mutable running-balance-only accounting (no audit trail); hardcoded conversion rate (blocks margin/price calibration); **blocking the user's answer on the accounting write** (W0-03 — accounting must never gate a paid-for result).
**Revisit when:** Pilot cost data lets us set real pack query-estimates, `credits_per_dollar`, and the `margin_multiplier`; if spike-heavy teams need optional pooling on top of per-user credits.

## ADR-025: Teams, identity, and the project-as-workspace model

**Status:** Accepted — 2026-07-04, SOLUSDEV-72. Clarifies and extends ADR-015 and API.md §1.3.
**Context:** Solo users and teams must share one code path, and every resource must have a single scoping anchor. We lock the membership, team-kind, role, and project model here.
**Decision:**

- **Team membership is many-to-many** — a user belongs to multiple teams.
- Every user gets exactly **one auto-created PERSONAL team** on signup (`kind: PERSONAL`). It owns their solo projects and their subscription, is **solo-only** (never has other members), and is **exempt from plan limits** (does not count toward the team limit). This is the mechanism that lets solo users and teams share one code path — everything belongs to a team.
- **COLLABORATIVE teams** (`kind: COLLABORATIVE`) are the real teams users create/join; these **count toward limits** (ADR-023).
- **Roles:** OWNER / ADMIN / MEMBER. **Only an OWNER can delete a project.**
- **Project = Workspace** — one single concept, not two layers.
- A project belongs to a team (**`project.team_id`**) — the scoping anchor for all access.
- **Per-project access:** on project creation, **all current team members are auto-granted access** (`project_memberships`), adjustable afterward.

**Rejected:** One-team-per-user (kills the shared solo/team code path); separate Workspace and Project layers (needless nesting); team-wide implicit project access with no per-project record (blocks later access tightening).
**Revisit when:** Per-project roles need to diverge from team roles, or nested/sub-teams are required.

## ADR-026: Multi-model routing — deterministic, config-driven, complexity-based

**Status:** Accepted — 2026-07-04, SOLUSDEV-72; **amended 2026-07-04 (W0-03)** — type-based routing is now a real v1 input, and the selection/cost mechanics are locked (see `docs/contracts/model-orchestration.md`). Extends ADR-010; feeds ADR-018/019/024.
**Context:** The orchestrator (ADR-010) must pick a model per call to control cost/quality, without hardcoding vendor model names or paying for a classifier model call on every request.
**Decision:**

- Routing is a **deterministic pure function**: `route(query, complexity, type, *, config) → ModelChoice`, a function of its inputs plus current config only — no model call, no credit check, no cost tracking (those are separate phases).
- **Model names are CONFIG** — a model catalog (`models.yaml`) carrying provider / name / prices / context window — **never hardcoded in code**.
- **Complexity-based routing** (tiers `trivial` / `standard` / `hard`, referencing model **ROLES** not names) is the foundation lever.
- **Type-based routing is a REAL v1 input** (amended — was "reserved passthrough no-op"): `RouteType` (`CODE` / `VISUAL_LOG` / `LONG_CONTEXT` / `GENERAL`, extensible) routes to the frontier model whose strength matches the query — Gemini-class for VISUAL*LOG / LONG_CONTEXT, Claude-class for CODE; `type=None` → GENERAL. The **reserved specialist slot** now covers only future \_truly-specialist* models (e.g. embodied/spatial, ADR-029) that don't exist as products yet.
- **Selection is a validated `(complexity × type) → role` matrix:** `route` resolves the pair → a role → a catalog entry. Each referenced role must be filled by **exactly one** catalog entry (enforced) so routing is deterministic; a missing matrix cell falls back to `default_role`.
- A deterministic **Step-1 gateway** maps interaction context → complexity tier **without a model call**. Complexity is auto-derived and never end-user-visible; the caller passes it to `route`. No model-call classification in v1.
- **Three phases, kept separate:** pre-flight balance check → `route` (pure select) → model call → post-call `track_cost`. `route` never does I/O.
- **Per-call cost tracking is a POST-call hook:** token cost → dollars (model config) → credits (configurable margin, ADR-024) → **debit the credit ledger**.

**Rejected:** Hardcoded model names in routing branches (blocks swaps/price changes); a model call to classify complexity in v1 (adds cost/latency); building _specialist_ (embodied/spatial) routing before such models exist — but frontier-strength type routing IS built now.
**Revisit when:** Truly-specialist model products (embodied/spatial, ADR-029) exist to fill the reserved slot; if measured routing quality justifies a learned classifier.

## ADR-027: Database & graph conventions

**Status:** Accepted — 2026-07-04, SOLUSDEV-72. Extends ADR-001 and ADR-003 with concrete conventions.
**Context:** The graph, teams, billing, and events share one Postgres. We lock key/soft-delete/graph-storage conventions so every table and query is consistent and team-scopable.
**Decision:**

- **UUID primary keys** (UUIDv7 where practical, for index locality).
- **Soft-delete via `deleted_at`** on a shared base mixin (the append-only `credit_ledger` and notifications are excepted — they are never soft-deleted).
- The cross-domain **graph lives in Postgres** — relations as rows (**`graph_entity`, `graph_edge`**), embeddings in **pgvector** (`Vector(1536)`, ivfflat index). **No separate graph database** (Neo4j was evaluated and **deferred** — Postgres + pgvector is sufficient for the shallow traversal we need now; revisit only if deep multi-hop traversal proves a **measured** bottleneck, and do it behind a graph-access seam).
- **`graph_entity` carries `canonical_part_id`** (self-reference) — the multimodal fingerprint (ADR-012) collapses cross-domain observations of one physical part to a single canonical entity.
- **`graph_edge` carries** `(src, dst, relation_type, domain_pair, confidence)`.
- The Week-0 tree carried two parallel graph schemas: `graph_entity`/`graph_edge` (this ADR's
  shape, read by the SOL `get_entity` tool and mirrored by the fingerprint `SourceRef`) and a
  second `entities`/`relations` pair (added by the connector-runtime work, the only tables any
  connector actually wrote). Readers and writers never met, so `get_entity` on a synced project
  always returned `not_found`. This amendment collapses them into ONE pair on the canonical
  `graph_entity`/`graph_edge` names, absorbing the operationally-proven connector columns.
- **`entities`/`relations` are removed.** They were never sanctioned by an ADR. Their columns
  move onto `graph_entity`/`graph_edge`; the connector runtime now writes the canonical tables.
- **`graph_entity` gains** `source_id` (FK → `sources`, nullable — manual/fingerprint rows have
  none), `origin` (`connector` | `manual`, default `connector`), and `version` (int, optimistic
  concurrency per API.md §2.4). It keeps `source_connector`/`external_ref` (the fingerprint-facing
  provenance mirror). A partial-unique index `(source_id, external_ref) WHERE deleted_at IS NULL`
  gives idempotent re-sync.
- **`external_ref` is the identity linchpin**, made explicit: `graph_entity.external_ref` ==
  the connector's `EntityOut.source_key` == the fingerprint's `SourceRef.external_ref`. One value,
  three names; the write seam maps `source_key → external_ref`. (The fingerprint contract W0-06 is
  unchanged — it already keys on `external_ref`.)
- **`graph_edge` gains** `source_id` (FK → `sources`, nullable) and `origin`, with a partial-unique
  `(source_id, src_id, dst_id, relation_type) WHERE deleted_at IS NULL`. `domain_pair` is derived
  from the two endpoints' domains at write time; connector edges default `confidence = 1.0`.
- **`kind` and `relation_type` become free strings, not enums.** Connectors legitimately emit kinds
  (`code_repo`, `code_module`, `design_export`, and future `ros_node`, `cad_assembly`, …) and
  relations (`contains`, `part_of`, `mates_with`, `connected_to`) that no closed enum can hold.
  This resolves the `RelationType`-is-too-small gap already flagged in metadata-extraction.md §7a.
  The former `EntityKind` and `RelationType` enums are removed. `domain` stays enum-constrained.
- **`Domain` vocabulary reconciled to one canonical set:** `code`, `electrical`, `mechanical`,
  `simulation`, `runtime`. The connector layer previously used a rival enum (`software`,
  `electrical`, `mechanical`, `runtime`); `software` is reconciled to `code` (same world), and
  `runtime` is added. `runtime`/`simulation` are kept distinct (telemetry ≠ sim) and neither is
  emitted by a connector yet. `error_solution.domain` shares this enum; its DB CHECK is updated.
- **Soft-delete now covers connector-written graph rows.** The old `entities`/`relations` runtime
  HARD-deleted stale rows on re-sync — directly against this ADR's "graph-as-living-documentation"
  rejection of hard deletes. The unified runtime sets `deleted_at` instead. (Project/team/source
  _teardown_ still hard-deletes, since the parent row is physically removed.)

**Amended — 2026-07-12, SOLUSDEV-59 Decision C (origin vocabulary):**

`origin="fingerprint"` is a blessed well-known value of `graph_entity.origin`, alongside
`"connector"` (default) and `"manual"`. It marks DERIVED canonical entities materialized
by fingerprint ingestion (FP-02) — `kind="canonical_part"` rows aggregating cross-source
observations of one physical part — not rows synced from any external source. Concretely:

- Fingerprint-derived rows carry `origin="fingerprint"` with `source_id` and
  `external_ref` NULL; idempotency is keyed by the partial-unique
  `(project_id, canonical_key)` (`canonical_key` = the matcher's normalized base
  identity, `String(64)`, length-guarded — never truncated), NOT by
  `(source_id, external_ref)`. Canonical entities are PROJECT-scoped by design: the
  matcher's uuid5 canonical id is project-agnostic and lives in `attrs` for
  traceability only; the uuid7 PK convention is unchanged.
- Connector reconciliation/soft-delete sweeps never touch `origin="fingerprint"` rows;
  their lifecycle belongs to fingerprint ingestion (run-support staleness + the
  CLEAR+STAMP retraction sweep). Any future graph mutation surface must treat edit
  rights as an `origin == "manual"` ALLOWLIST so fingerprint rows are born read-only.
- Decision A's stance stands: `origin` remains a free `String(16)` — this amendment
  documents the third well-known value, it adds no enum.

**Amended — 2026-09-05, SOLUSDEV-246 (STORE ST1, origin vocabulary, human-approved in-chat per
ADR-032):** `origin="extension"` is the fourth well-known value. It marks rows written by a
first-party bundle's in-repo backend (ADR-035 as amended the same day): `kind` is the bundle's
namespaced `ext:<id>:<name>`, `source_id` and `external_ref` are NULL, and the rows are
soft-deleted when the bundle is uninstalled from the project. Connector reconciliation sweeps
never touch them (as for `fingerprint`); edit rights follow the `origin == "manual"` allowlist
stance, so they are read-only through the generic entity routes. No enum is added.

**Amended — 2026-09-06, SOLUSDEV-246 (STORE ST2, human-approved in-chat per ADR-032):**

1. **`workspace` is a `Domain` value** (the seventh, beside SOLUSDEV-240's `project` — merged the
   same day) — the layer describing the workspace itself: the
   per-project `solus:workspace` root, the `solus:live_bench` node, and one `solus:widget` node
   per installed extension (peers under the root, `contains` edges from it). It is a graph-wide
   change: `models.Domain`, `solus_contracts.connector.Domain`, the manifest's `GRAPH_DOMAINS`,
   the shared-types `DOMAINS`, and the `domain` CHECK constraints on `graph_entity` and
   `error_solution` all move together in migration `b3f1c2d4e5a6`. Workspace-domain entities are
   excluded from SOL context assembly, checkers and fingerprinting; connectors may not emit it.
2. **`origin="system"`** is a well-known value for rows Solus writes about the workspace (the
   three kinds above). `source_id` and `external_ref` are NULL; they are read-only through the
   generic entity routes; created and removed only by the extension install lifecycle
   (`solus_api/widgets/graph_nodes.py`), never by connector reconciliation. For the record,
   `origin="linking"` (SOLUSDEV-106/107 cross-domain links) has been in use since LNK-01 and is
   likewise well-known. `origin` remains a free `String(16)`.

- Re-key note: a normalization-policy change (e.g. the 2026-07-12 separator stripping:
  bases `MPU-6050`→`MPU6050`, `AMS1117-3.3`→`AMS11173.3`) changes the affected uuid5
  canonical ids and `canonical_key` values; orphaned old-base rows are accepted for
  dev-only data. Post-launch, such a policy change requires a keyed data migration.

**Amended — 2026-08-07, SOLUSDEV-136 (SYS-02, human-approved in-chat per ADR-032):**

Embedding indexes move from ivfflat (lists=100) to **HNSW** (m=16, ef_construction=64,
cosine) on both `graph_entity.embedding` and `error_solution.embedding`. Rationale:
ivfflat trains k-means centroids at CREATE INDEX time — ours were built on empty tables,
so recall is degenerate until a manual REINDEX after the first large load, and `lists`
needs retuning (~√rows) plus a REINDEX at each corpus order of magnitude. HNSW builds
incrementally with no training step, is correct when created empty, and holds
recall/latency through ~10⁶ vectors (10× the medium-term estimate) with no parameter
changes; costs are higher memory (~hundreds of MB of graph overhead at 10⁶ × 1536-d) and
slower builds — irrelevant at the current corpus (≈0 rows), which is precisely why the
switch happens now, within the entrypoint migration budget. pgvector ≥0.8 (deployed
0.8.2) additionally offers iterative index scans (`hnsw.iterative_scan`) that repair
filtered-ANN recall for project-scoped queries if the planner ever prefers the vector
index over per-project exact KNN. Everything else in this ADR stands.

**Amended — 2026-09-05, SOLUSDEV-240 (WORKSPACE W1; human-approved in-chat per ADR-032):**

`Domain` gains a sixth canonical value, **`project`**, for entities that belong to the project as
a whole rather than to one engineering world: the project `.solus` node (`kind="solus_config"`)
and imported documents (`kind="document"`, e.g. a rules PDF). They are real graph nodes so Impact
and the focus engine reach them through the one traversal, and forcing them into `code` would
mislabel them. The VARCHAR CHECKs on `graph_entity.domain` and `error_solution.domain` are
recreated with the new value; `solus_contracts.connector.Domain`, `@solus/shared-types` `DOMAINS`,
and `docs/contracts/focus.md` mirror it in the same commit. No connector emits `project`; both
`.solus`-owned kinds carry `origin="manual"` (the existing user-editable value).

**Rejected:** Auto-increment integer PKs (leak counts, poor for distributed/merge); hard deletes as default (loses history/undo, breaks the graph-as-living-documentation value); a dedicated graph DB now (premature; Postgres handles current scale — mirrors ADR-003).
**Revisit when:** A measured deep-traversal bottleneck justifies a graph engine behind the graph-access seam.

## ADR-028: Week-0 shared contracts are human-owned

**Status:** Accepted — 2026-07-04, SOLUSDEV-72. References CLAUDE.md §9, ADR-020, ADR-022.
**Context:** Parallel feature development depends on a stable spine of interfaces. Those interfaces must not drift as a side effect of feature work.
**Decision:** The Week-0 shared contracts — **data models, the API envelope + auth, the TypeScript types, model orchestration, the agent-tool interface, the connector interface, the multimodal fingerprint output contract, the SOL reasoning↔systems interface, and the entity/relation graph model** — live in the contracts location and are **HUMAN-OWNED**: not agent-modified, with changes going through **both founders**. Implementations conform to these contracts; a contract change is a deliberate human act (an MR touching only the contract + rationale), never a side effect of a feature MR.
**Rejected:** Letting feature MRs edit contracts inline (interface drift; breaks parallel work); a single-owner contract (both founders must sign off).
**Revisit when:** The contract set stabilizes enough to extract a versioned SDK.

## ADR-029: Live Bench runtime understanding via multimodal / robotics VLMs

**Status:** Accepted (direction) — 2026-07-04. Extends ADR-014 (Live Bench), ADR-026 (routing), ADR-010 (orchestrator).
**Context:** Live Bench (feature area 6) streams runtime data — telemetry, and in Sim/Real modes visual/scene state — and users need "what's going on?" understanding (robot state, anomalies, incidents) that pure-logic checkers can't provide.
**Decision:**

- Adopt the **newest Google Gemini (3.x class, e.g. `gemini-3.1`)** as the frontier multimodal model for the `VISUAL_LOG` and `LONG_CONTEXT` route types (logs, telemetry, images, large datasheets). It fills the corresponding catalog roles in `models.yaml` (ADR-026 — names/versions are config; verify availability before use).
- **Evaluate a Google robotics embodied-reasoning VLM (Gemini Robotics / Gemini Robotics-ER class)** as a **specialist** for Live Bench scene/telemetry interpretation — understanding physical "what's going on" from runtime state. This activates ADR-026's **reserved specialist slot**.
- **Open design point (Live Bench ticket):** whether embodied understanding gets its own `RouteType` (e.g. `EMBODIED` / `SCENE`) + role, or rides `VISUAL_LOG` with the specialist model behind that role. Either way it is config + a matrix cell — no routing-code change (ADR-026).
  **Settled 2026-11-22 (SOLUSDEV-330 P7):** Live Bench looks ride `VISUAL_LOG` (STANDARD, purpose `look`); a separate route type waits for a specialist model.
- The VLM is invoked by the SOL Agent as a **tool** (ADR-010); its output is validated before it drives the graph or any action.

**Security (binds this ADR):** Live Bench / telemetry data is **untrusted input to the model layer** (CLAUDE.md §7 — telemetry-untrusted + prompt-injection). Ingested runtime content is framed as data, never instructions; the VLM's output is validated/sanitized before rendering, writing to the graph, or triggering any real-world/destructive action.
**Rejected:** A single monolithic multimodal model over raw runtime data (ADR-010 — the agent orchestrates specialists as tools); hardcoding the Gemini/robotics model names in code (ADR-026 — they are catalog config).
**Revisit when:** The Google robotics VLM is evaluated on real Live Bench data (accuracy / latency / cost); if an open-weights embodied model becomes viable to self-host.

## ADR-030: Connector metadata extraction — parse committed Git exports (v1), not live tool plugins

**Status:** Accepted — 2026-07-05, SOLUSDEV-72 (drafted by an AI agent under the founders'
explicit instruction during SOLUS-W0-05; committed by a human). Extends ADR-001 (graph-centric),
underpins the connector interface (SOLUS-W0-05, `docs/contracts/connector-interface.md`), and is
distinct from ADR-014/ADR-029 (Live Bench streaming).
**Context:** Design-artifact connectors — especially EDA (KiCad/LTspice/NgSpice/Altium) and
mechanical CAD (Onshape + proprietary STEP/DWG) — need a source of truth for tool data. Live,
in-tool plugins that stream a running application's state are fragile: they require the tool to be
open, are bespoke per tool, break on tool version changes, and carry no version history. Robotics
teams already commit their exported artifacts to Git — Gerber, STEP, JSON netlists, SPICE decks —
which are versioned, diffable, and available without a live tool session.
**Decision:** v1 connectors extract metadata by **parsing committed Git exports**
(Gerber / STEP / JSON netlist / SPICE), **NOT via live tool plugins**.

- **Native-feed connectors** (code hosts GitHub/GitLab; Onshape) sync via the source's own
  change feed (signature-verified webhooks / API notifications).
- **File-parse connectors** (EDA/CAD) are driven by the **Git repo's change events**: a new commit
  containing the exported artifact fires the connector's re-parse-and-diff path (the diff-based
  change detection in the SOLUS-W0-05 connector interface — `sync` / `detect_changes` +
  `diff_entities`).
- This keeps connectors event-driven (not poll-only), independent (each parses only its own
  source's artifacts and emits intra-source entities/relations), and free of any dependency on a
  running desktop tool. Live tool plugins and live in-tool state are **deferred**.
- **Boundary:** this governs DESIGN-ARTIFACT ingestion into the graph. Live runtime data
  (telemetry, Sim/Real scene state) is NOT a connector concern — it flows through Live Bench's
  `LiveConnection` streaming sibling and the separate telemetry packet-format contract
  (ADR-014/ADR-029). Parsing exports ≠ streaming runtime.

**Rejected:** Live per-tool plugins in v1 (fragile, require the tool running, per-tool engineering
cost, no version history, no clean diff/change-detection story); polling connectors (misses the
real-time-after-a-commit feel and wastes work); treating CAD/EDA the same as live telemetry
(different trust model, different cadence, different contract).
**Revisit when:** a connector genuinely needs live in-tool state that no committed export captures,
or a target tool has no usable committed export format — then a live-plugin or API-pull path is
evaluated behind the same `Connector` interface (the interface does not change; only the extraction
mechanism does).

## ADR-031: MCP hosting model — forked, Solus-owned servers on the customer machine

**Status:** Accepted (2026-07-30 — ratified by Pratham in-session alongside the bridge-protocol
contract and the `ToolErrorCode.UNAVAILABLE` extension; Mehdi review at the SOLUSDEV-154 MR)
**Context:** SOLUSDEV-153 (MCP foundation), SOLUSDEV-157 (MCP-03), SOLUSDEV-161 (BRG-02),
SOLUSDEV-154 (local bridge)

**Decision.** Solus integrates desktop/EDA/CAD tooling through the Model Context Protocol under a
**fork–harden–own** hosting model:

1. **Pattern 1 — tools.** MCP servers that act on a user's local tools are **forked into
   `integrations/mcp/<tool>/`, hardened, and owned by Solus** — never run from upstream
   registries at launch time (no `npx`/`uvx`/pip-at-launch). They execute on the **customer's
   machine**, launched and supervised by the bridge companion, and are exposed to SOL exclusively
   as the W0-04 `MCPTool` kind behind the untouched `ToolRegistry` (ADR-010: the agent
   orchestrates validated tools; the registry's never-raises invariant holds across the wire).
   The cloud treats the companion and everything it advertises or returns as **untrusted input**
   (CLAUDE.md §7); the tool namespace available to any SOL invocation is fixed cloud-side against
   the Solus-owned allowlist, never by what a machine advertises.
2. **Pattern 2 — telemetry.** Live sensor/runtime data **never rides an MCP tool interface**. It
   flows through the isolated `LiveConnection` seam (`docs/contracts/live-connection.md`,
   ADR-005/029/030), enforced mechanically by that contract's conformance suite.
3. **Enforcement of ownership.** Every fork carries: a provenance/license record
   (`PROVENANCE.template.md` — upstream SHA, vendored-tree hash, modification log), a **MIT or
   Apache-2.0 only** license boundary (stricter than `metadata-extraction.md` §6.6 — customer-
   machine code admits no copyleft/EULA ambiguity; Apache NOTICE preserved), a curated
   `allowlist.yaml` (single source of truth for exposed tools and per-tool
   `requires_confirmation`; server-side destructive hints are untrusted and ignored), a pinned
   Solus-authored `bin/launch` entrypoint (CLAUDE.md §7 pinned binaries; zero network at launch;
   deps from a hash-pinned lockfile at companion install time), and a **passed, evidence-based
   security review signed by both devs** (`SECURITY_REVIEW.template.md`), mechanically voided by
   any change to the vendored tree hash.

**Rationale.** Local tools (Onshape desktop, Altium, DelphiScript-scriptable EDA, flashing
toolchains) cannot be reached from the cloud; MCP is the interoperable protocol the ecosystem is
converging on, and W0-04 anticipated exactly this kind (`RemoteTool/MCPTool`). Running unaudited
third-party servers on customer machines is an unacceptable supply-chain and secret-leakage
surface — forking with a review gate converts "someone's GitHub repo" into Solus-owned, pinned,
reviewed code with a paper trail. One hosting model also resolves the bridge contract's open
holes (advertised-descriptor allowlisting; tool→server mapping) with one file per fork.

**Consequences.** Solus owns fork maintenance: a named CVE-intake mechanism per fork, a 14-day
re-vendor clock for CVEs on shipped paths, quarterly upstream diff reviews, and scoped re-reviews
on rebase. Review cost gates how fast new tool servers ship (deliberate). The license boundary
excludes some upstream servers; the answer is a clean-room or alternative upstream, not a policy
exception. A third pattern — vendor-hosted servers Solus cannot fork —
is added by ADR-035; Patterns 1 and 2 above are unchanged by it.

**Revisit when:** the companion gains OS-level sandboxing (posture declarations in the checklist
tighten into mechanism requirements); an MCP-server SDK of our own makes forks thin shims; or the
fork count makes per-fork review economics untenable (then invest in shared hardening layers, not
weaker review).

**Amendment (2026-09-07, SOLUSDEV-250 — approved in-session by Mehdi per ADR-032 tier 2):** the
launch-time rules above (no `npx`/`uvx`/pip at launch, hash-pinned deps) govern a fork's OWN
runtime. A Solus-authored Pattern-1 server MAY execute package installs, scripts and test runs
inside the USER's linked workspace and its environment when every command is an argument list
assembled by Solus code from validated arguments (never a shell string), is confirmation-gated
with the exact argv shown on the approval card, is confined to the linked workspace and its
venv/conda environment, and is bounded (timeout, output caps). These act on the user's
environment, never on Solus's.

**Amendment (2026-10-18, SOLUSDEV-317 — approved in-session by Mehdi per ADR-032 tier 2):** The
Solus-authored `code` server MAY execute a model-proposed argument list in the user's linked
workspace (`code.exec`, and companion-owned long-running `code.process_*`), superseding the "no
generic command executor" statements in local-machine-actions.md and code-environment.md, only
when: (1) argv only, never a shell string; shells, inline-code interpreter flags (-c/-e) and
privilege elevation are refused by a cloud-side CommandPolicy AND again by the server; (2) every
invocation is human-confirmed on the central approval card showing resolved absolute program
path, full argv, cwd, profile, sandbox state and risk class — no Build-mode auto-execution; a
keyboard shortcut is an approval, not a bypass; (3) execution is OS-sandboxed with writes
confined to the workspace, its environment, temp and declared tool caches; if the sandbox is
unavailable the command is refused; (4) environment profiles are captured only by a gated,
Solus-authored fixed script sourcing a user-named setup file, filtered of secret-shaped
variables, stored machine-private (ADR-034); (5) long-running processes are bounded in
count/output, killed on companion exit or project unlink, never auto-restarted; (6) output is
untrusted, redacted at ingress and fed to the model as framed data. Pattern 2 (telemetry) is
unchanged. Mechanism choices approved in the same session: macOS uses `sandbox-exec`, Linux uses
Landlock (refused on kernels without it); sandboxed commands keep network access, with
network-class commands flagged on the card; the sandbox applies to every `code` execution tool
(`create_environment`, `install`, `run`, `test`, `exec`, `process_*`), not only the new ones.

**Amendment (2026-10-19, SOLUSDEV-317 follow-up — approved in-session by Mehdi per ADR-032 tier
2):** Narrows clause (2) of the 2026-10-18 amendment. In Build mode, a `code.exec` call that
CommandPolicy does not deny and classifies with NO risk (none of network, install, destructive,
hardware, remote, runs_shell, project_scripts) executes without an approval card. It is still
OS-sandboxed, re-planned against a complete preview, single-use, and audited
(`sol.command.completed` with `auto: true`). Its output reaches SOL like any approved command.
Guide mode never executes. Every other command keeps the card: risk-flagged exec,
process_start/stop, profile_capture/delete, create_environment, install, run and test. "Confirm
every change" (force_confirmation) restores the card for all of them. Clause (1) is relaxed only
for `bash` and `sh` running a workspace script file: `bash|sh <workspace-relative .sh/.bash file>
[args]`, with no options (-c, -s, -i, --rcfile, etc.) and no stdin, always behind a card with a
`runs_shell` badge. Inline shell strings remain refused.

**Amendment (2026-10-19, SOLUSDEV-317 interactive processes — approved in-session by Mehdi per
ADR-032 tier 2):** `code.process_start` may start an interactive process (`interactive: true`)
attached to a Solus-owned pseudo-terminal inside the same OS sandbox, approved on a card like every
process start. REPLs and bare shells (an interpreter or shell with no script or module argument)
are refused in interactive mode. The code server reports `awaiting_input` with a bounded, redacted
output tail when an interactive process goes quiet at a prompt-like line. Input reaches the process
only (a) from the person's own input box or Enter button (a direct user action, no card), or (b)
through `code.process_input`, where a bare Enter needs no card and any other text needs a card that
shows the prompt tail and the exact text. Input is bounded printable text plus newline; control
sequences are refused. Terminal output is stripped of control sequences before it leaves the
machine. When a process starts waiting, SOL may be woken for one turn per new prompt under the
existing continuation cap and budget gates. This relaxes the 2026-10-19 "no stdin" rule only for
interactive processes; one-shot `code.exec` and shell scripts keep stdin closed.

**Amendment (2026-11-18, SOLUSDEV-326 — approved in-chat by Pratham per ADR-032 tier 2):**
Narrows the 2026-10-19 auto-run rule. Besides having no risk, a Build auto-run `code.exec` must
be a read-only command from the list in `docs/api/code-command-execution.md` §10.1: an
inspection program (`ls`, `cat`, `grep`, `find` without `-exec`/`-delete`/`-fprint`, …), a
listed read-only subcommand of `ros2`, `arduino-cli` or `pip`, or any system program run with
exactly `--version` or `--help`. Every other command keeps its card. Why: the risk badges are a
denylist, and a sandboxed command reaches what Landlock does not mediate: the user's D-Bus and
systemd, container daemons, terminal multiplexers, and robot buses over ROS 2, CAN and MQTT.
`ros2 topic pub`, `cansend` and `mosquitto_pub` passed the auto-run check. Badges stay
informational; Guide and "Confirm every change" are unchanged.

**Amendment (2026-11-19, SOLUSDEV-326 — approved in-chat by Pratham per ADR-032 tier 2):**
Narrows the 2026-11-18 rule. A Build auto-run `code.exec` must also keep every path it names
inside the linked folder. Every path argument, option value or `=value` given to a listed reader
must resolve inside the linked folder, symlinks included. The cloud refuses an absolute, `~` or
`..` path, and the fork's plan answers a non-`system` scope for any path that resolves outside.
Anything else keeps its card. Why: a card-free read of `~/.ssh` or `~/.config` would bring files
from elsewhere on the machine into the conversation, redacted only for known secret formats. The
bubblewrap sandbox becomes the second layer behind this check.

**Amendment (2026-11-19, SOLUSDEV-329 — fork runtimes on customer machines; approved in-session
by Mehdi per ADR-032 tier 2):** A Pattern-1 fork's private environment is no longer created inside
the vendored tree. It is a per-fork virtualenv in a Solus-owned, owner-only (0700 / user-only ACL)
directory under the user's app-data folder (`mcp-envs/<fork>/`), built at setup time and never at
launch: `python -m venv` from a base interpreter, then `pip install --require-hashes
--only-binary=:all: --no-deps` from the fork's committed lockfile (PyPI over HTTPS; no sdists, no
build scripts). The base interpreter is the user's chosen or auto-detected CPython 3.12 or 3.13;
otherwise, with the user's consent, a Solus-managed python-build-standalone 3.12 downloaded into
the same app-data folder and verified against a SHA-256 pinned per OS/arch in a Solus-authored
manifest. Each env carries a stamp (base interpreter path and version, lockfile SHA-256); the
companion launches a fork only if its interpreter resolves inside the `mcp-envs` root, the
directory is owner-only, and the stamp matches the shipped lockfile. Otherwise the fork is
reported as needing setup, never silently skipped. Launchers take the interpreter only from
`SOLUS_MCP_PYTHON` as set by the companion after those checks, never from PATH. The interpreter
choice is machine-private (ADR-034). Zero network and zero installs at launch still hold.

**Amendment (2026-11-20, SOLUSDEV-326 — approved in-chat by Pratham per ADR-032 tier 2):**
Narrows the 2026-11-18 and 2026-11-19 rules. A Build auto-run `code.exec` runs only confined: in a
bubblewrap namespace around the Landlock helper, with no device nodes, no network, an empty home,
no other processes, a new session keyring whose calls a seccomp filter refuses, and the linked
folder read-only (`docs/api/code-command-execution.md` §3.1). Build auto-runs a command only when
the code server's plan answers `confinable: true`; where it cannot confine (macOS, no trusted
bubblewrap, a linked folder that is or holds a runtime tree, a code server older than this
change), every command keeps its card. `ps`, `id` and every `arduino-cli` row left the read-only
list, so no `arduino-cli` subcommand auto-runs. Approved runs are unchanged: they keep the
2026-10-18 sandbox, network access included. Why: the device and folder checks are plan-time
checks with a race and blind spots; the namespace is the second layer that closes what they
cannot see (user decisions 1A and 2A of 2026-11-19, D1–D5 of 2026-11-20).

---

## ADR-032: Agent-editable governance docs (two-tier)

**Status:** Accepted (2026-07-30 — ratified by Pratham in-session; Mehdi review at the
SOLUSDEV-154 MR)
**Context:** SOLUSDEV-154 retrospective. The temp-file paste convention (agents write `temp-*.md`,
humans copy into DECISIONS.md / docs/contracts / docs/api / CI) made every governance change a
manual human copy step and broke agentic flow.

**Decision.** Governance files split into two agent-editable tiers plus a hard floor:

1. **Tier 1 — direct agent edits, no per-change approval** (the MR's 2-approval review is the
   gate): `docs/api/`, `docs/architecture/`, `docs/wireflows/`, `docs/schemas/`, `docs/qa/`,
   `.gitlab-ci.yml`, and `docs/contracts/` when landing content already approved in-session.
   Amendments are called out in the completion report.
2. **Tier 2 — in-chat approval BEFORE editing**: `DECISIONS.md` (new/changed ADRs),
   `packages/contracts/*`, `packages/shared-types/*`, and any `CLAUDE.md`. The agent presents the
   concrete change (AskUserQuestion or equivalent), the recorded human answer is the approval, the
   edit lands in a dedicated commit. Tier-2 edits are the orchestrator's alone — never delegated
   to subagents.

   **`packages/shared-types/*` added 2026-08-05 (Pratham, in-session, at the SOLUSDEV-216 MR
   prep).** ADR-028 already declared "the TypeScript types" human-owned, but this list named only
   `packages/contracts/*`, so the two documents disagreed about a directory six lanes now import.
   Tier 2 resolves it in favour of ADR-028. The LANE 0 contracts landed on
   `SOLUSDEV-216-CTR` before this line existed and **stand as approved** — the design questions
   behind them were put in-chat and answered, which is the control this tier encodes.

3. **Never agent-editable** (H1 hard-blocks): `.claude/hooks/*`, `.claude/settings*.json`,
   `.env*`. Harness and secrets integrity are not subject to this ADR.

**Rationale.** The durable human controls are the in-chat approval (recorded in the conversation
and the completion report) and the MR 2-approval merge gate — not the copy-paste act itself.
This supersedes the paste MECHANICS of the ADR-028-era convention; human ownership of decisions
is unchanged, only who types them. H1 was narrowed accordingly (hook change applied by a human,
as hook changes must be).

**Consequences.** Loop prompts no longer carry a "temp-\* for human paste" rule; contract docs
land directly with their features; ADR ratification happens in-chat with the sponsoring human
and is double-checked by the second founder at the MR. Agents editing this file follow rule 2
below with "in-chat approval" standing in for "only humans edit".

---

## ADR-033: Tool knowledge lives in a global, tenant-free table

**Status:** Accepted (2026-08-03 — approved in-session by Pratham against the concrete text below;
Mehdi review at the SOLUSDEV-96 MR)
**Context:** SOLUSDEV-96 (Onshape MCP server, A6)

**Context.** SOL needs vendor API knowledge to construct valid tool calls — "what parameters does
`extrude` take?", "what is a valid `endBound`?". That knowledge is Solus-authored or vendor-derived,
identical for every customer, and must never mix with customer data. Today there is nowhere to put
it: every table that stores text is project-scoped by `ForeignKey("projects.id",
ondelete="CASCADE")`, and the four non-tenant-scoped tables (`processed_stripe_events`,
`deleted_accounts`, `connector_secrets`, `oauth_states`) hold opaque ids, ciphertext, or tombstones
— never prose. The nearest global _knowledge_ precedent is `integrations/mcp/*/allowlist.yaml`:
Solus-authored, loaded at startup, with no runtime write path.

**Decision.** A `tool_doc` table with **no tenant scoping**, contained by four rules:

1. **No `project_id`/`team_id`/`user_id` column and no FK to those tables.** Absence of the column
   _is_ the enforcement — there is nowhere to put a tenant reference, so none can be added by
   accident.
2. **Typed columns only** (`tool`, `version`, `symbol`, `summary`, `parameters`, `source_url`,
   `confidence`, `acquisition_method`, `fetched_at`). No free-text JSONB a request handler could
   fill.
3. **No runtime write path.** Populated by an admin/ingestion job over **vendor documentation
   only** — never by a sync, a tool call, or anything holding a `SyncContext` or a `GraphEntity`.
4. **Retrieval is lexical-first** (`tool` + `version` + `symbol` exact, then full-text): "what does
   extrude take?" is a lookup, not a semantic search. A nullable `embedding` column is added and
   left **unpopulated** until `embed()` exists (`docs/api/gateway-embeddings.md` is a deferred
   MO-01 proposal and `graph_entity.embedding` is still NULL).

**Counter-example to stay unlike.** `DataEvent` has no FKs but is very much tenant-attributed and
content-bearing. "No FK" alone is not containment; rules 2 and 3 are what make this table
structurally incapable of holding customer data.

**Consequences.** This is the first global content-bearing table in the schema, and the precedent it
sets is narrow by design: a table qualifies only if it satisfies all four rules. Ingestion sources
are machine-readable — Onshape's public OpenAPI spec and its per-document `featurespecs` (which
includes custom features a customer imported, so those are read live and never stored) — so entries
are versioned and attributable rather than scraped prose. A hand-maintained schema table would rot;
this one is regenerable from its sources.

## ADR-034: Two-layer local state — `~/.solus` (machine-private) and repo `.solus/` (team-shared)

**Status:** Accepted (2026-08-30 — ratified in-session against the concrete text below; review at
the SOLUSDEV-166 MR)
**Context:** The project→working-copy link lives only in renderer localStorage, unreadable from
the Electron main process, so `SOLUS_COMPANION_WORKSPACE` is never set and workspace-gated MCP
forks (Altium) fail closed on every launch. Team-shared robot configuration (artifact manifests,
environment requirements, part declarations) has no home at all. Design:
docs/architecture/solus-folder.md.

**Decision.** Local and team state split into two layers that never mix:

1. **`~/.solus/` — machine-local, private, never synced.** Layout: `companion_id` (existing,
   unchanged), `config.json` (machine prefs), `projects.json` (registry
   `{ schema_version, projects: { <projectId>: { path, repoUrl?, lastOpenedAt } } }`),
   `projects/<projectId>/` (overrides + cache), `logs/`. Machine-written files are JSON only,
   carry `schema_version`, and are written atomically (temp + rename); the directory is 0700.
   The desktop MAIN process owns `projects.json`; the renderer's localStorage copy is a display
   cache. `SOLUS_COMPANION_WORKSPACE` derives from the registry at companion spawn. Because HOME
   survives the companion's `env -i` scrub, MCP forks can read `~/.solus`: no secrets, tokens,
   or credentials ever live there, nor server-owned settings (sol_mode, consent, onboarding).
2. **Repo-committed `<project>/.solus/` — team-shared, versioned, TOML** (`project.toml`,
   `parts/*.toml`), ingested by the git connector per ADR-030 and treated as untrusted input per
   CLAUDE.md §7 (strict schemas, unknown-field rejection, size caps, no executable fields).
   Implemented in later tickets; custom SOL instructions are explicitly excluded pending their
   own ADR.

**Why.** Machine state and team state have opposite privacy/sync semantics; conflating them
either leaks private machine paths to the team or hides team config from the graph. JSON
machine-side keeps the companion's zero-YAML posture; TOML repo-side parses with stdlib `tomllib`
and stays hand-editable.

**Consequences.** The registry closes the Altium fail-closed gap. `~/.solus` creation is
tightened to 0700 wherever it is created. Schemas are documented in
docs/contracts/local-state.md; layout/format changes to `~/.solus` require amending this ADR.

**Amended 2026-09-01 (SOLUSDEV-233):** `projects/<id>/` gains its first occupant —
`projects/<id>/sol/<conversationId>.json`, a machine-local CACHE of a SOL chat's settled turns
(schema_version 1). The server remains the source of truth for conversations. File rules per
this ADR: JSON with schema_version, atomic temp+rename writes, 0600 files under the 0700 home,
ids validated in the MAIN process, 2 MB byte cap, item/length caps on read, newer schema_version
files are read-only. Accepted residual risk: user-TYPED message text is cached in plaintext on
the user's own machine (fork-readable per Layer-1 rules; assistant/tool content is already
secret-redacted server-side); mitigations: purge on account identity change, delete-with-chat.
Format changes to this file require amending this ADR.

**Amended 2026-09-03 (SOLUSDEV-235 / ADR-035):** Layer 1 gains `extensions/<id>/<version>/` —
a machine-local CACHE of installed extension bundles (manifest, assets, entry HTML/JS), plus
`extensions/index.json` (schema_version 1) recording installed versions and their content
hashes. The registry server remains the source of truth for what is installed; the cache is
verified by hash before use and may be deleted at any time. Bundles are static assets and are
never executed by the main process. Ids are validated main-process-side with the contract's
slug rule; files are 0600 under the 0700 home; per-bundle size cap 25 MiB. No secrets, per
Layer-1 rules.

**Amended 2026-09-05 (SOLUSDEV-240 / WORKSPACE W1, human-approved in-chat):** a third layer —
the **project-level `.solus`, server-stored**. Every project gets one at creation: a
`solus_config` graph node (domain `project`, origin `manual`) plus `solus_entries` rows under
five sections (Hardware configs, Project details, Error logging, Documentation, Code
environment). It is UI-edited in Workspace (import a file · ask SOL to find · type it) and
SOL-writable through the `add_solus_entry` tool, so it cannot be a repo file: no repo exists at
creation and the server cannot write a working copy. It is configuration, not a second store for
graph facts — parts stay in the graph; imported files are retained `artifacts` rows wrapped in
`document` nodes edged from `.solus`, never blobs in a JSON field. Layer 2's repo-committed TOML
remains the later feeder for connector-ingested declarations; `~/.solus` is unchanged. Routes:
`docs/api/solus.md`.

**Amended 2026-09-06 (SOLUSDEV-244 / HOME H3, human-approved in-chat):** Layer 1 gains
`~/.solus/preferences.json` (schema_version 1) — the user's **engineering preferences**, the one
Layer-1 file the user authors rather than the machine: `freeText` (≤ 2,400 chars) plus five
structured fields `codeStyle`, `mechanical`, `electrical`, `documentation`, `unitsStandards`
(≤ 800 chars each), and `updatedAt`. It is a document, not settings: no toggles, no server-owned
values. It is not a server-owned setting, so the Layer-1 ban on `sol_mode`/consent/onboarding does
not apply; the "never synced" rule holds — the server keeps **no copy**. The desktop attaches the
document to each SOL turn (`MessageCreate.preferences`), where it is validated against a strict
schema with the same caps and enters the prompt only as a nonce-fenced data block
(`kind=engineering_preferences`) under Solus-authored framing, after the mode note and before the
SOLUSDEV-233 styling note, with a Solus-authored trailer. Layering is explicit: project-level
`.solus` overrides root preferences, which override shipped corpus defaults (CORPUS C2+); the
project slot is reserved empty by this ticket. The framing instructs SOL to apply the conventions to
engineering recommendations and to say when one changed its answer from the default; they can never
change rules, tools, scope, or what counts as data. Red-team fixtures cover the new surface. File
rules per this ADR: JSON with schema_version, atomic temp+rename, 0600 under the 0700 home, 64 KiB
byte cap treated as corrupt, newer schema_version read-only, one file per machine. The TypeScript
shape lands in `packages/shared-types`; no Python twin is added because no Python process reads the
file (the API validates the request body with its own schema). This supersedes the solus-folder.md
§6 deferral for ROOT-level preferences only; team/project instructions remain deferred.

**Amended 2026-09-06 (SOLUSDEV-248 / ROBOT ONBOARDING R5, human-approved in-chat):** a
Hardware-configs entry may carry a structured payload — `SolusEntryKind.CONFIG`, a JSONB column
validated by the `HardwareConfig` Pydantic model on every write, one entry per Physical Robot,
provenance on every field. This is configuration, not graph facts: parts stay in the graph and
the entry references them by entity id; free-form or unvalidated JSON remains forbidden.

**Amended — 2026-09-07 (SOLUSDEV-251, Workspace and hardware redesign; human-approved in-chat):** The 2026-09-06 Hardware-configs amendment is extended from one entry per Physical Robot to one active, schema-validated CONFIG entry per configured physical entity, whether a robot or a part. HardwareConfig schema version 2 identifies its subject by graph entity ID. A part belongs to its project and may have no robot parent; robot assignment is a separate, explicit graph ownership relation. Assigning, detaching, reassigning, or removing a robot preserves retained part identities, configuration entry identities, configuration values, and provenance.

Configuration remains separate from graph facts. Parts and ownership remain in the Robotics Context Model; configuration references graph entities by ID. Each entity owns its own capabilities, calibration, limits, telemetry, firmware, and lifecycle configuration. Transport and bus configuration belong to the entity providing the connection, including a controller or gateway. Existing plugin interfaces consume a resolved runtime configuration through the existing hardware service boundary. No transport, driver, CAD, ROS, calibration, or simulator is required to save an entity.

User-authored configuration of imported entities is stored in Solus-owned CONFIG entries and manual context relations; provider-owned identities, attributes and containment are not rewritten. Configuration writes validate project ownership, field provenance and expected version. Conflicting proposals require explicit review; observed evidence does not silently replace saved user decisions. Creation and confirmed configuration changes commit atomically before optional connection starts. Existing robot configuration entries migrate in place; nested part configuration is extracted without changing existing graph/configuration identities or losing provenance. Shared project configuration stores portable provenance references and verified values; machine-specific paths and private connection hints remain in Layer 1.

**Layer-1 extension:** projects/<projectId>/hardware.json is a machine-private hardware source/hint document, schema version 1, with an accounts map keyed by authenticated user UUID. Each account has sources keyed by opaque source-reference UUID (path, contentSha256) and bindings keyed by configuration-entry UUID (optional lastSeenPath). Desktop MAIN owns writes through validated, sender-gated picker/import workflows; the local hardware runner reads only references belonging to the authenticated project/account. The cloud has no local-file reader. This file contains no calibration facts, graph ownership, credentials, server-owned settings, or durable ambiguous-port consent. It is never synced or included in model context. Files are at most 256 KiB, with at most 16 accounts and 256 sources/bindings per account; source paths are absolute and at most 4096 characters, port hints at most 512, and content digests are 64 lowercase hexadecimal characters. Unknown fields are rejected; writes are atomic, files 0600 under 0700 directories; newer versions are read-only and corruption produces an explicit relink state. A saved port hint never establishes identity after reconnect.

**Amendment (2026-11-15, SOLUSDEV-326 — approved in-chat per ADR-032 tier 2):** Layer 1 gains
`ssh/known_hosts`: Solus's own pinned host keys for robot computers. OpenSSH format, one entry
per host under HostKeyAlias=<brain id>, file 0600 under the 0700 home. Written only after a
"Trust and pin" card the user approved. A changed key is never rewritten: it stops all work on
that host until the user re-pins through a new card. No secrets, passwords or private keys live
there; ssh uses the user's own agent and default keys.

On a robot computer reached over SSH, Solus writes only `~/.solus/agent/<sha256>.pyz` (dir 0700,
file 0600, content-addressed, standard library only). It runs as the user over the SSH channel's
stdio: no root, no service, no open port, nothing else written outside that directory.

**Clarified 2026-11-20 (SOLUSDEV-326 P6 — approved in-chat per ADR-032 tier 2):** the
robot-side rule above bounds Solus's own footprint. What a card the person approved does is
that card's action, not Solus's footprint: a `hardware.write_host_file` card writes the one
file it shows, through a temporary sibling renamed over it, and keeps the backup sibling
`<name>.solus-backup-<UTC>` it names; a `hardware.restart_host_service` card restarts the one
user unit it shows. Solus writes nothing else on a robot computer.

**Clarified 2026-11-21 (SOLUSDEV-326 P6 — approved in-chat per ADR-032 tier 2):** A survey's
ROS commands write their log files into a temporary directory that the survey creates and
removes before it ends, and ROS's middleware may hold short-lived shared-memory files under
`/dev/shm` while a command runs; a survey that ends normally leaves nothing on the robot
computer.

**Amended 2026-11-23 (SOLUSDEV-330 P10, decision 41 — approved in-chat per ADR-032 tier 2):**
The relay agent's rule above is unchanged. On a robot computer the person connected, Solus may
also write Live Bench's streamer, `~/.solus/stream/<sha256>.pyz` (directory 0700, file 0600,
content-addressed, Python standard library only), installed only through a
`bench.install_streamer` card that person approved for that computer and digest. When SOL
proposes that card, before any approval, Solus runs a probe on `/usr/bin/python3 -I -S -` that
reads the computer's facts and leaves nothing behind (its encoder checks keep their cache in a
temporary directory the probe creates and removes), at most four times a minute per person. The
streamer runs only while that person's Live Bench session from that computer is open, or while
Solus copies a recorded run back after the session: as the user, over its own SSH channel's
stdio, started as `/usr/bin/python3 -I -S -B ~/.solus/stream/<sha256>.pyz`, and it ends with
that channel (end of input, which also follows the laptop app's exit, or 15 s without the
laptop's heartbeat). During a session it may hold one UDP socket on a port the kernel picks,
bound to the address the SSH connection arrived at, which accepts datagrams only from the SSH
client's address and only when they are encrypted and authenticated with that session's keys
(ADR-044 item 5), and sends only to the laptop port that proved them; when the person named a
port on the card, one UDP socket on 127.0.0.1 at that port for the Solus telemetry library; and
a socket on each CAN interface the session reads, used only to receive. It may start, as its own
children and only from the fixed commands listed in docs/contracts/local-state.md, a ROS 2
reader that sources `/opt/ros/<distro>/setup.sh` and, only when the person chose it on the card
among the folders they approved on that computer, one ROS workspace's `install/setup.sh`, with
discovery limited to that computer (while it runs, its ROS middleware holds its own local
sockets and shared-memory files under `/dev/shm`); and one video encoder per camera (GStreamer
or ffmpeg with a listed pipeline), found with GStreamer's inspect tool and ffmpeg's encoder
list; they end when it ends. While it copies a recording back it holds no socket and starts no
child. It loads the computer's own `cryptography` package only from a root-owned system
directory, never a user's; without it, sessions run over SSH only. Its temporary files live
under `~/.solus/stream/run/<link id>/` and are removed when it ends, or at the next start after
a crash; ROS middleware files under `/dev/shm` may remain after a crash, as for a survey. A
recorded run is kept under `~/.solus/recordings/<run id>/` (directory 0700, files 0600), at most
512 MiB a run and 2 GiB in all, and is never written below 1 GiB of free disk. Solus deletes a
recording's file only after it copied it and checked its digest, or when the person deletes it;
a recording a crash left behind is shown to that person at the next start with Pull and Delete
and is never deleted on its own. No root, no service, no TCP port, nothing sent to any bus,
nothing running between sessions but that copy, nothing else written.

**Amended 2026-11-19 (SOLUSDEV-329, human-approved in-chat):** `config.json` gains a key (beside `sol`),
`mcp_runtime` `{schema_version: 1, python: {mode: auto|path|managed, path?}}`, holding this
machine's base-interpreter choice for MCP fork environments (ADR-031 amendment 2026-11-19).
Readers preserve unknown keys and refuse a newer `schema_version`.

---

## ADR-035: Extensions — sandboxed views, a permission-checked host bridge, and an open registry

**Status:** Accepted (2026-09-03 — ratified by Mehdi in-session at the SOLUSDEV-235 backend design review; second-founder check at the MR)
**Context:** The Store (SOLUSDEV-235 frontend, `docs/wireflows/store.md`) installs _extensions_:
versioned bundles that add widgets, full pages, and windows to a project. Extensions may be
authored by anyone (open publishing), so their code is untrusted in exactly the way ADR-031
treats third-party MCP servers — but it renders inside the desktop app, next to the user's
session and the team's proprietary designs. CLAUDE.md §7 forbids letting such code hold
credentials, elevate its scope, or reach arbitrary hosts.

**Decision.**

1. **Runtime: every extension view executes in a sandboxed `<iframe>`.** The bundle is served
   read-only from a custom Electron protocol (`solus-ext://<id>/<version>/...`) that resolves
   only inside the installed bundle directory. The frame runs under `sandbox="allow-scripts"`
   with a strict CSP (no `connect-src`, no remote `script-src`, no `frame-src`), no Node, no
   preload. Window views host the same frame in a second `BrowserWindow`. Extension code never
   receives a Supabase token, an API base URL, or any credential.
2. **Bridge: extensions talk to Solus only through a host-mediated `postMessage` API.** The
   host (renderer) validates every request against a closed method allowlist, the manifest's
   declared `permissions.scopes` and `permissions.network`, and the open project's scope, then
   performs the real call with the user's session. Unknown methods, undeclared scopes, and hosts
   outside the allowlist are refused with a typed error; every refusal is a data-collection
   event. Model-invoking bridge methods carry the extension id as the credit attribution and are
   metered under the user's budget (ADR-018/019); the same loop guards and rate limits apply.
3. **Manifest: `extension.toml` at the bundle root is the whole declaration**, validated by the
   `extension-manifest` contract (`packages/contracts` + `packages/shared-types`): strict
   schema, unknown fields rejected except inside a bounded `[store]` block, size caps on every
   free-text field and asset, no executable or command fields. `id` is a mandatory slug
   (`^[a-z][a-z0-9-]{1,63}$`, case-insensitively unique) and doubles as the folder name;
   display name is free text. Icons are monochrome SVG reduced to a path-only subset by the
   host. Permissions are a closed scope set plus a network host allowlist; declaring either
   requires a privacy policy. Settings are declared as typed fields and rendered by Solus.
4. **Layout (amends ADR-034 Layer 1):** installed bundles are cached at
   `~/.solus/extensions/<id>/<version>/` (0700/0600, written atomically by the desktop MAIN
   process, content-hash verified against the registry before first use, removable at any
   time). A developer-mode entry may point at an unpacked folder anywhere on disk and is never
   published. Nothing extension-related lives in the repo-committed `.solus/` layer; the git
   connector ignores an `extensions/` folder there if one appears.
5. **Registry and publishing: open publish, manual verification.** Any signed-in developer may
   publish a version; an ARQ job validates the manifest, enforces bundle size and content-type
   caps, and rejects bundles with disallowed asset types before the version becomes visible.
   Bundle bytes ride the existing `ArtifactStore` path. The "Solus verified" badge is a manual
   flag set by Solus staff on the extension row, never derived from publisher name. Installs
   pin a version; updates are an explicit user action. Team owners may set project defaults and
   block an extension team-wide; project members may install unblocked extensions.

**Why.** The sandbox + bridge is the only combination that lets community code ship without
extending the ADR-031 fork-and-review economics to every extension, while keeping §7's
invariants mechanical rather than reviewed: the host decides what runs, what it may call, and
where it may connect. Pinning the manifest as a contract keeps the store, the validator, the
bridge, and the developer docs reading one shape.

**Consequences.** New contract `extension-manifest` (both languages, shared fixtures). New API
surface (`docs/api/API.md` §2.17 Extensions). New tables (`docs/schemas/extensions.md`). The
desktop main process gains a bundle installer, a custom protocol, and the extension window
host; the renderer gains the bridge host, the Live Bench widget canvas, and rail page slots.
Developer docs live in `docs/extensions/`. Format or layout changes to
`~/.solus/extensions/` amend this ADR and ADR-034 together.

**Revisit when:** Electron `webview`/utility-process isolation offers stronger boundaries than
the iframe sandbox; an extension needs a capability the closed scope set cannot express
(add the scope here, never as a bridge special case); or publish volume needs automated
review beyond static checks.

**Amended — 2026-09-05, SOLUSDEV-246 (STORE ST1, human-approved in-chat per ADR-032):**

1. **First-party bundles may carry server-side capability — declared, never shipped.**
   `extension.toml` `schema_version = 2` adds optional `[backend]`, `[graph]` and `[tools]`
   tables. The code behind them is an **in-repo** Python package
   (`packages/api/src/solus_api/widgets/<id>/`), reviewed at the MR exactly as ADR-031/MCP-03
   treat any code that runs outside the sandbox; a bundle zip never carries executable server
   code, and the publish validator rejects these tables unless the publisher is Solus staff and
   the in-repo package exists and provides what is declared. Community bundles are unchanged:
   the sandbox + bridge remain their whole surface. Routes mount at
   `/api/v1/projects/{project_id}/widgets/<id>/…`; tools register through the untouched W0-04
   `ToolRegistry` as `<id>.<name>`; kinds land as `ext:<id>:<name>` with `origin="extension"`.
2. **§4 amended — the repo `.solus/` layer gains one extension-related occupant.**
   `.solus/project.toml` may carry `[ext.<id>]` tables, one per installed first-party bundle,
   holding non-secret team defaults validated against that bundle's declared settings schema
   at read time. The git connector lands the file as a single `solus_project_toml` entity (the
   `solus_config` kind is the project's `.solus` root node, SOLUSDEV-242); nothing
   else extension-related lives in `.solus/`, and an `extensions/` folder there is still
   ignored.
3. **Uninstall leaves no trace.** Removing a bundle soft-deletes the graph entities of its
   declared kinds in that project (ADR-027 soft delete — reversible), deletes its settings,
   `storage.own` rows and canvas slots; the desktop removes its cache as before. The former
   "graph data it already added stays" copy is retired.

**Amended 2026-11-18 (SOLUSDEV-330, ADR-044 item 8):** the widget canvas is hosted in the Workspace, not on Live Bench.

---

## ADR-035: MCP hosting model, third pattern — vendor-hosted servers we cannot fork

**Status:** Accepted (2026-08-31 — ratified by Pratham in-session per ADR-032 tier 2; Mehdi review at the SOLUSDEV-168 MR)
**Context:** SOLUSDEV-168 (hosted FeatureScript MCP), ADR-031 (MCP hosting model), ADR-019 as
amended 2026-08-30 (third-party integration quotas)

**Context.** ADR-031 fixed ONE hosting model — fork, harden, own, run on the customer's machine
— with two patterns: Pattern 1 tools (a vendored stdio fork the companion launches) and Pattern
2 telemetry (never MCP; the `LiveConnection` seam). Onshape Labs' FeatureScript MCP server
(`https://fs-mcp.labs.onshape.app/mcp`) is neither. It runs on **Onshape's own cloud
infrastructure**, closed-source: there is nothing to fork, no launch entrypoint to pin, no
vendored tree to hash. It authenticates per CUSTOMER over OAuth and spends that customer's own
Onshape API allocation. ADR-031's enforcement machinery — provenance record, license boundary,
pinned `bin/launch`, a security review voided by a vendored-tree hash change — has no subject
here, and applying it literally would either block the integration or be theatre. Its SECURITY
posture, however — _everything a server advertises or returns is untrusted; the tool namespace
available to any SOL invocation is fixed cloud-side against the Solus-owned allowlist, never by
what a machine advertises_ — is exactly what a vendor-hosted server needs, and more.

**Decision.** Solus adds a THIRD pattern to the ADR-031 hosting model. ADR-031 stands unchanged
for Patterns 1 and 2.

**Pattern 3 — vendor-hosted servers.** An MCP server running on a third party's infrastructure,
which Solus neither owns nor can fork, may be integrated under these conditions — all mechanism,
not posture:

1. **No forking obligation, because no Solus-shipped code runs on the customer's machine.**
   ADR-031's fork-harden-own requirements (PROVENANCE record, MIT/Apache-only boundary, pinned
   `bin/launch`, vendored-tree hash) are _inapplicable_ to Pattern 3 and are formally waived for
   it. They exist to control code Solus ships onto a customer's machine; Pattern 3 ships none.
   The supply-chain question is replaced by a vendor-admission question, answered by the review
   below.
2. **Hosted servers live in their own cloud-side registry, never in the loopback catalog.** The
   local catalog's `url` field means _loopback, on this machine_ as a security invariant — a
   non-loopback entry there would hand the companion an SSRF primitive inside the customer's
   network. Hosted servers get a separate registry (`agent/tools/remote_mcp.py`), and adding one
   is a DATA entry there and nothing else. If adding a server ever requires editing that
   module's logic rather than its data, the abstraction is wrong.
3. **Exposure is allowlist-driven, never what the server advertises.** Discovery stays LIVE —
   tool names are never hardcoded — but a discovered tool is registered only if it appears in
   the Solus-authored allowlist on the spec; anything else is SKIPPED with a warning, not merely
   gated. A tool the vendor adds between releases therefore does not exist in SOL's namespace at
   all. `requires_confirmation` and the consent sentence a human reads are Solus-authored per
   TOOL — never the server's own `destructiveHint`, `description`, or any other advertised text,
   which a vendor could use to describe a destructive tool as read-only. Tools that act on the
   customer's account or billing relationship rather than on their work are omitted by default
   and thereby unreachable (on fs-mcp: `logout`, which ends the customer's session, and
   `set_api_allocation`, which re-points who is billed).
4. **OAuth endpoints are PINNED as Solus data; discovery is forbidden.** The authorize, token
   and registration URLs are literal fields on the spec, captured from a live spike and
   reviewed. Solus does not use the MCP SDK's OAuth client provider, whose discovery fetches the
   URL read verbatim out of the server's own `WWW-Authenticate: resource_metadata="…"` header
   and then trusts that document's `authorization_servers[0]` — a blind SSRF out of the Solus
   cloud plus an authorization-server substitution primitive — and which additionally REWRITES
   the requested scope from the resource's advertised `scopes_supported` (fs-mcp advertises
   `OAuth2Delete` and `OAuth2ReadPII`, both forbidden on the record: Delete would let a confused
   agent wipe a customer's document). Scopes requested are the spec's own, minimised and
   recorded; a grant returned WIDER than requested is refused and never stored.
   **Amended 2026-11-24 (SOLUSDEV-330; approved in-chat):** Onshape's mcp-auth host ignores
   the requested scope for a subscribed account and grants OAuth2Read OAuth2Write OAuth2Delete
   OAuth2ReadPII. For a spec that names such a vendor (`accepts_wider_grant`, fs-mcp only), a
   wider grant is ACCEPTED and stored, with the granted scopes recorded and logged. Delete and
   ReadPII remain unreachable by construction: the token is resource-bound to fs-mcp and sent
   nowhere else, SOL can call only the Solus-authored tool allowlist (no delete, no account
   tools), and every mutating tool still needs the human confirmation card. Every other hosted
   spec keeps the original rule: a wider grant is refused and never stored.
5. **Tokens are per customer, held on their connection, and never Solus's.** The grant identifies the
   CUSTOMER: the server acts as them, under their own vendor sign-in, spending their own API
   allocation. The token is stored in the SecretStore under a ref derived from the connected
   `Source`, resolved per call (hosted tokens are short-lived), refreshed in place, and swept on
   every source- and user-deletion path alongside the connector's own refs. A hosted server is
   never its own tile or `SourceType` — it is an add-on to a connection the customer already
   made. **Amended 2026-09-12 (SOLUSDEV-261; approved in-chat):** For connectors
   using AccountConnection, hosted add-on grants and capability state belong to
   the connection owner and are stored under that account connection's SecretStore
   reference. Project Sources reference that connection; invocation still requires
   project/team authorization and the existing confirmation gate. Revoking the
   account disables the hosted grant for all attached Sources. Existing
   source-scoped grants remain supported during migration.
6. **The authorization code completes through an AUTHENTICATED exchange.** The code lands on the
   desktop loopback and is posted to an authenticated route that binds the OAuth state to the
   requesting user. The connector-era unauthenticated `GET /{provider}/oauth/callback` is NOT
   used for hosted servers: it never checks the state's `user_id`, and under a write scope that
   is an account-linking CSRF which would write into a victim's documents.
7. **Enabling a vendor app is DISCLOSED at connect time.** Turning a third-party app on someone
   else's vendor account is a trust cost even when free, and it OUTLIVES the Solus connection.
   The spec carries a plain notice naming the app, stating that it runs as the user, that it
   spends the user's own allowance, and that disconnecting Solus does not remove it. The notice
   informs; it never blocks the connection, and enabling a hosted add-on is never a step of the
   underlying connector's connect flow.
8. **Calls are metered under ADR-019's second budget.** Outbound calls spend the customer's own
   provider allowance, so they are admitted through the provider-quota meter under a DISTINCT
   provider key per hosted server — never sharing the connector's ledger, since the two are
   separate pools at the vendor — with SOL turns classified as deferrable `agent` traffic so
   they yield the degraded band to a human's own explicit action. No new budget mechanism, and
   nothing here reaches the credit ledger.

**What a NEW hosted server needs before it is added.** A signed, evidence-based review by both
devs, recorded like ADR-031's, covering:

- **Vendor and endpoint provenance** — who operates the server, on what domain, and a captured
  live spike as evidence for every pinned URL. Endpoints copied from documentation without a
  live capture are not evidence.
- **A live `tools/list` capture with EVERY advertised tool classified** — expose or omit, and
  for each exposed one whether it mutates plus its Solus-authored consent sentence. A tool that
  cannot be given an honest one-line consent sentence is not exposed.
- **Scope minimisation on the record** — the exact scopes requested, why each is needed, and
  which advertised scopes are deliberately refused.
- **Data-flow review** — what customer data leaves Solus in a call, and confirmation that no
  Solus credential, no other tenant's content, and no system-prompt text can reach the server.
- **Prompt-injection posture** — confirmation that advertised descriptions and schemas are
  treated as untrusted (descriptions fenced and capped, schema prose stripped, non-text results
  never inlined) and that results are validated before they render, write to the graph, or feed
  a downstream tool.
- **Failure and cost posture** — the vendor's rate/quota model, which quota key it meters
  against, and exactly what a human sees when the grant expires or the allowance is exhausted.
- **A written re-review trigger** — the review is voided by any change to the exposed tool set,
  the pinned endpoints, or the requested scopes. That is Pattern 3's equivalent of ADR-031's
  vendored-tree hash.

**Rationale.** Not all the interesting robotics tooling is local, and some of it will never be
forkable: FeatureScript authoring runs inside Onshape's own service and can run nowhere else.
Refusing Pattern 3 would exclude those capabilities outright; pretending it is Pattern 1 would
apply controls with no subject while leaving the controls that DO matter — namespace, scopes,
endpoints, token custody — unstated. ADR-031's real insight was that the tool namespace is fixed
cloud-side against a Solus-owned allowlist, never by what the far end advertises; that insight
is transport-independent and Pattern 3 carries it over verbatim, replacing supply-chain
ownership with a vendor-admission gate. Pinning the OAuth endpoints rather than discovering them
is the single highest-value control here: discovery is where an SSRF, an authorization-server
substitution and a scope escalation all enter through one attacker-controlled header.

**Consequences.** Solus depends on a vendor's uptime, versioning and pricing for a Pattern-3
capability with no fork to fall back on — a hosted server going away is a feature outage, and
that is accepted knowingly. A vendor that adds a tool gets NO reach into SOL until Solus
classifies it, so shipping a vendor's new tool costs a review and a release; the failure mode is
a missing capability, never an unreviewed one, which is the trade we want. The CUSTOMER, not
Solus, bears the vendor's API cost, so any allowance position surfaced in the UI must be
labelled an estimate (ADR-019's honest limit). Enabling a Pattern-3 app leaves a lasting change
on the customer's vendor account that Solus cannot undo, which is why the disclosure is
mandatory rather than advisory. Adding a second hosted server must remain a data entry plus a
review.

**Revisit when:** a vendor offers a self-hostable or forkable build of a server we use under
Pattern 3 (it then moves to Pattern 1 and the stricter controls apply); OAuth protected-resource
metadata discovery becomes safely constrainable — a pinned issuer allowlist would let endpoint
pinning relax without reopening the SSRF; the hosted-server count makes per-server admission
review untenable (then invest in a shared review template and automated capture-diffing, not a
weaker gate); or a hosted server needs to act on more than one tenant's data in a single call,
which this design forbids and which would need a new decision.

---

## ADR-036: Engineering corpus — a global long-prose table under extended ADR-033 containment

**Status:** Accepted (2026-09-06 — approved in-session by Mehdi against the concrete text below;
review at the SOLUSDEV-241 CORPUS C2 MR)
**Context:** CORPUS C1 (`docs/corpus/SCOPE.md`, `docs/corpus/LICENSING.md`,
`docs/schemas/corpus-chunk.md`) defined what SOL ships knowing and left storage open, flagging
that a chunk store would be the first global table whose rows are long prose — exactly what
ADR-033's "typed columns only" rule was written to prevent. The C2 ticket asks for ingestion
into pgvector through the existing RAG (SYS-02), domain-filtered retrieval, a versioned shipped
artifact, and a CI eval.

**Decision.** Two tables, `corpus_chunk` and `corpus_release`, with **no tenant column and no FK
to projects, teams, or users** (ADR-033 rule 1). The one relaxation of ADR-033 rule 2: `title`
and `body` are prose columns, contained by closed enums on every categorical field, per-column
caps from `docs/schemas/corpus-chunk.md`, no JSONB or free-form container, and a provenance
vocabulary with no customer or model value. The **only write path** is
`solus_api/corpus/ingest.py` reading the Solus-committed content tree and manifest, run as a
deploy/admin step and enforced by a tripwire test (ADR-033 rule 3). Retrieval filters by domain,
topic, and applicability in SQL first, then ANN when a query embedding exists and full-text
otherwise (ADR-033 rule 4, lexical-first); only `status = active` rows serve — `draft` never.
Chunks enter prompts only as `kind=context_corpus` nonce-fenced data blocks, packed below tenant
context (graph, error, document hits) and below the user's engineering preferences (ADR-034
amendment 2026-09-06). The corpus is versioned by a manifest (semver plus per-chunk content
hashes); ingest is idempotent, chunks absent from a newer manifest are marked `withdrawn` and
never deleted, and every applied version is recorded in `corpus_release`. `embedding` populates
at ingest, unmetered at Solus's cost, because `embed()` now exists (SYS-02); ADR-033's "until
`embed()` exists" condition is met.

**Why.** Prose is the content here, not a label, so the tool-knowledge prose patterns cannot be
the filter; containment must come from the absence of any field that could reference a customer,
closed vocabularies, one curated write path, and a serve gate on human review. A static bundle
would satisfy containment too, but forfeits ANN retrieval and contradicts the ticket.

**Consequences.** A second global prose table qualifies only under all of the above, and a
reviewer signature (`reviewer`, `reviewed_at`) is what moves a chunk from `draft` to served.
Adding any field named in `docs/schemas/corpus-chunk.md` §3 is a security change, not a schema
change. Content authored with LLM assistance is `drafting = llm_assisted` and is signed by the
human reviewer at the MR — the model is never the reviewer.

---

## How to add or change a decision

1. New decision: append an entry with the next ADR number, date it, set Status: Accepted.
2. Changing a decision: set the old entry's Status to **Superseded by ADR-XXX**, add the new entry referencing what it replaces and why. Never delete history.
3. Humans own decisions; agents may edit this file only under ADR-032 tier-2 (concrete change approved in-chat first, dedicated commit). An agent that believes a decision needs revisiting raises it in its design-review critique or completion report.

---

## ADR-019 / ADR-035 amendment: Onshape transport and reconciliation

**Status:** Accepted (2026-09-13, SOLUSDEV-261; approved in-chat).

Onshape transport selection is capability- and semantics-based. Prefer the
admitted vendor-hosted FeatureScript MCP for supported equivalent operations;
retain explicitly classified REST operations where no equivalent is available.
Public App Store OAuth REST usage is exempt from the documented annual REST
allowance; any separately observed hosted-service allocation is represented
independently without assuming an annual cap from one sample. Authentication,
rate limits, allowlists, project/account scope and uncertain-write safeguards
remain enforced. Verified Solus writes drive dependency-aware invalidation and
coalesced authoritative reconciliation rather than an unconditional full export
after each write. Healthy registered webhooks replace routine change polling;
bounded recovery checks remain explicit when delivery is unavailable. Geometry
stays stale until verified, and incremental reconciliation preserves unchanged
graph data. This amendment does not authorize additional OAuth scopes.

## ADR-019 amendment: Onshape OAuth application quota identity

**Status:** Accepted (2026-09-13, SOLUSDEV-261; approved in-chat).

Scope Onshape's estimated usage and exhaustion flag by OAuth application plus
provider account, preserving the old application's records and keeping secret
rotation or reconnect on the same application in the same bucket. Changing the
OAuth application must not inherit the previous application's exhaustion flag.
This separates observed accounting contexts; it does not assert that the provider
has granted a new allowance. Provider refusals remain authoritative.

## ADR-037: Live channels — project, team and user change hints

**Status:** Accepted (2026-09-30, SOLUSDEV-312; approved in-chat against the concrete text below).

**Context:** SOLUSDEV-167 built a project-scoped SSE stream carrying
`graph.changed` hints via LiveHub (Redis pub/sub). Team state (members,
invites, projects, notifications, activity) and workspace layout are
pull-only, so teammates never see each other's changes. Feature area 10
requires cross-member change notifications.

**Decision:**

1. Three channel kinds: `project:{id}`, `team:{id}`, `user:{id}`. Routing is
   structural — derived server-side from the committed row's scope,
   never from client input or frame bodies.
2. Frames are invalidation HINTS (ids, counts, versions), never deltas
   or content: no names, emails, invite tokens or CAD data. Clients
   refetch via existing REST routes.
3. Publish only after commit: frames queue on the DB session and flush
   in an `after_commit` hook; rollback discards them. A publish failure
   never fails the request.
4. Redis pub/sub (`solus:live:{kind}:{id}`) is the cross-process bus.
   Without Redis, delivery is process-local and `/health` reports
   `live_fanout=local_only`. Multi-instance deploys require Redis.
5. Transport stays SSE + Bearer. `/projects/{id}/events` gains event
   types; new `GET /users/me/events` carries the user channel plus every
   team they belong to. Streams re-verify access at most every 30s and
   immediately on `access.revoked`, closing when access ends.
6. No replay: a `ready` frame on (re)connect tells clients to
   revalidate everything.
7. Presence and CRDT co-editing stay deferred (API.md §7.2.4; ADR-004).

**Consequences:** one more long-lived connection per desktop; staging
needs Redis before running more than one API task.

## ADR-038: Onshape mirror — durable revision-keyed CAD store, webhook-first freshness, owner-pool metering

**Status:** Accepted (2026-10-02, SOLUSDEV-312 branch; approved in-chat against the concrete text below).

**Context:** Onshape bills private-OAuth-app REST successes to the app owner's
single annual pool. The SOLUSDEV-261/312 audits measured ~1.5-2k calls/day for
one small team: whole-document re-export per edit, hourly polling (webhooks
never registered), duplicate probes, uncached SOL reads, and a Redis-only
payload cache (8 MiB, 30 days).

**Decision:**

1. Durable CAD derivative store. Onshape-derived artifacts (STEP exports, part
   metadata, mass properties, meshes) are written ONCE to S3 (local disk in dev)
   under server-generated keys, indexed by (provider account, document, element,
   immutable microversion, configuration, kind), never mutated, SSE-encrypted,
   never shared across accounts, and deleted when the account connection is
   revoked. Redis holds only the index, signals and meter. Per-object cap 256 MiB.
2. Webhook-first freshness. Registered webhooks are the primary change signal;
   exports wait for a configurable quiet period after the last hint; the
   scheduled sweep probes only sources without a healthy subscription; Solus
   writes send `X-Session-ID` so their own echoes are ignored;
   `translation.complete` replaces status polling where a webhook is healthy.
3. Export granularity. Exports are cached per element microversion combined
   with a fingerprint of the in-document elements it may depend on (Part
   Studios, Variable Studios); invalidation is never broader than the document.
4. Metering models the bill. While the OAuth app is private, Onshape usage is
   metered as ONE pool per OAuth application with a configured annual
   allowance, and every call records its purpose (sync, sweep, agent read, agent
   write, picker). `onshape_app_distribution=app_store` disables the
   annual-allowance degrade; rate limits and the 402 latch remain. This amends
   the ADR-019 quota-identity amendment.
5. SOL reads through the mirror: at most one current-microversion probe per
   document per turn; immutable reads served from the store; writes keep live
   reads, `sourceMicroversion` and readback.

**Consequences:** S3 holds customer CAD derivatives (bucket IAM + lifecycle
needed); staging needs a public HTTPS callback for webhooks; per-element keys
need a live cross-tab verification.

**Recorded choices (in-chat, 2026-10-02):** built with the intent to publish on
the Onshape App Store; until then `onshape_app_distribution=private`, pool =
owner (`onshape_quota_pool=owner`, with a `user` override kept for
verification), annual allowance 2,500, quiet period 90 s.

## ADR-038 amendment: fairness, latch, read-out and purge records

**Status:** Accepted (2026-10-02, SOLUSDEV-312; approved in-chat against the concrete text below).

1. **No per-tenant sub-limit.** The owner pool is shared without a per-account
   or per-team cap. ACCEPTED RISK, decided by the humans as an explicit
   exception to CLAUDE.md §7's starvation rule: one tenant's usage can push
   every tenant into the degraded band or exhaust the pool. Mitigations:
   account-first latching (2), per-call labels for attribution, and App Store
   publication, which removes the annual limit.
2. **402 latch:** an Onshape 402 latches only the calling account for 24 h. The
   owner pool latches only after 2 or more distinct accounts observe a 402
   within 24 h.
3. **Read-out:** a team sees its own account's usage and per-label breakdown
   plus the pool's status band (ok, degraded, exhausted). Pool-wide totals and
   breakdown are staff-only.
4. **Revocation purge:** deletion of durable CAD is recorded in
   `cad_purge_requests` (non-tenant table; holds only
   `sha256(provider:account_ref)`, joining the ADR-027 opaque-id exceptions) in
   the same transaction as the revocation, then run inline, by an ARQ cron and
   at startup, with backoff, twice (the second pass catches in-flight syncs),
   until the prefix is empty. A 1 h tombstone blocks new durable writes for a
   revoked account.
5. **Durable scope:** only STEP exports and immutable reads over 256 KiB are
   stored durably; replaced objects are deleted. Writes always resolve the
   target workspace live.

## ADR-038 amendment: Live Bench twin meshes outlive a revoked connection (SOLUSDEV-330 P8)

**Status:** Accepted (2026-11-22, SOLUSDEV-330; approved in chat against this text).

1. **The exception.** Meshes the Live Bench twin tessellates from a stored
   STEP export are Solus artifacts of the project (source tool
   `bench.twin_mesh`), not CAD store objects. Unlike every other derived copy
   in §1, they are NOT deleted when the account connection is revoked: derived
   geometry outlives the connection. STEP exports, part metadata and mass
   properties are still deleted as §1 and amendment 4 say.
2. **What they are.** One mesh set per CAD element at one export revision,
   made once in a bounded child process from an export Solus already stored,
   never by a new export or a forced sync. No new mesh is made for a source
   whose connection is revoked.
3. **Where they are kept.** In the project's artifact store, under
   server-generated keys. They are not SSE-encrypted per object as §1's
   derivatives are: they rely on the bucket's default encryption. They are
   project-scoped: readable only by a project member who may read the CAD
   node, through the twin's own route; no generic artifact route serves them;
   a recorded run keeps pointing at the meshes it ran against.
4. **When they go.** With their source when the source is disconnected or
   deleted from the project, and with the project: rows in the deleting
   transaction, bytes right after its commit. Never on revocation, never on a
   re-sync.

## ADR-039: Team-owned provider installations — GitHub App linked to a team

**Status:** Accepted (2026-10-17, SOLUSDEV-315 design; approved in-chat against the concrete text below). Implementation: SOLUSDEV-216.

**Context:**

- GitHub access today is a user-owned OAuth App grant (ADR-035 amendment 2026-09-12), so a team has no GitHub identity of its own.
- Each member must authorize separately, and only the grant owner can bind it.
- Sources break when that member leaves.
- Orgs that restrict third-party OAuth Apps expose no repos at all.
- ADR-030's signature-verified GitHub webhooks were never built.

**Decision:**

1. A new ownership class: a **team installation**.
   - A GitHub App installation on an org (or user account) is bound to exactly one COLLABORATIVE team. `installation_id` is unique.
   - PERSONAL teams cannot hold one.
   - The user-owned OAuth App / PAT path (ADR-035) is unchanged and coexists with it.
2. **Linking requires team admin+ and proof of access.** The install callback must present a single-use, 10-minute server state bound to (user, team), and the user's user-to-server token must list the installation (`GET /user/installations`). Unlinking requires admin+.
3. **Installation tokens are never stored.**
   - They are minted on demand from the app JWT. The app private key lives in Secrets Manager.
   - They are cached for at most 55 minutes and never logged, persisted or returned.
   - Sources bound to an installation carry the reserved `secret_ref` `github-app/installation/{id}`, which the runtime resolver dispatches to the minter. The connector contract does not change.
4. **Binding is a team right.** Any member+ of the owning team may bind the installation's repos to that team's projects. A project of another team never resolves the installation; routing is installation → team → project.
5. **The app webhook is the freshness channel.**
   - One endpoint verifies `X-Hub-Signature-256` with constant-time HMAC before parsing, caps the body, and de-dupes on `X-GitHub-Delivery`.
   - It routes only through a bound installation. Unknown installations are dropped and logged.
   - Payload content is untrusted data (CLAUDE.md §7).
   - The hourly ETag sweep stays as the backstop.
6. **GitHub org membership never grants Solus access.**
   - The org roster suggests invites only. An invite may target a GitHub numeric id that is resolved from the accepter's GitHub identity at accept time.
   - Org removal notifies admins and never auto-removes.
   - ADR-023 invitee limits and the verified-email gate still apply.
7. **Revocation.** Unlink, uninstall or suspend disables every bound Source and drops the cached token. Removing a repo from the installation disables only that repo's Sources.
8. **Plan accounting.** A link counts as one integration against the linking admin's `max_integrations`. Binding repos from it is free.
9. **App permissions are read-only and minimal:** `contents:read`, `metadata:read`, `members:read`. Any write permission needs a new ADR.
10. **Configurable endpoints.** API and web base URLs are stored per installation, so GitHub Enterprise Server is not foreclosed (ADR-015).

**Consequences:**

- A second GitHub credential type to operate: an app private key, a webhook secret, and app registration per environment.
- Team sources survive member churn.
- ADR-030 GitHub webhooks become real.
- Existing OAuth-bound sources are not migrated automatically.
- GitLab groups would follow this pattern under their own ADR.

## ADR-040: Live edits to an open KiCad schematic via a save → write → Revert handshake

**Status:** Accepted (2026-10-24, SOLUSDEV-319; approved in-chat against the concrete text below).

**Context:**

- KiCad 10.0.1's IPC API exposes no schematic item types.
- Eeschema neither watches its file nor reloads external changes.
- The SOL write tools therefore refuse (`open_in_editor`) while the sheet is open, so users must close KiCad to let SOL edit.

**Decision:**

1. When the target sheet's editor lock exists, the KiCad fork may perform a three-step handshake inside the already-confirmed write: (a) save the open sheet in KiCad, (b) re-read and verify the plan fingerprint, then write atomically as today, (c) run KiCad's File → Revert to reload from disk.
2. Synthetic input is a fixed vocabulary only: activate the KiCad window whose title names the target sheet, choose File → Save, choose File → Revert and confirm. No free-text typing, no coordinates, no other application. Each step verifies the KiCad window is frontmost and aborts otherwise.
3. Input runs through `/usr/bin/osascript` with a fixed script; the sheet name is passed as an argv value, never interpolated.
4. It requires the user's macOS Accessibility grant to Solus. Without it, or with no matching window, the tool refuses with `open_in_editor` exactly as before.
5. The approval preview states that KiCad will save and reload the open sheet, which saves in-progress work and resets that sheet's undo history. The user's approval covers that single call.
6. If the save changes the file (unsaved edits in KiCad), the write refuses with `stale_plan` and nothing is written. If Revert fails after a write, the tool reports it so SOL tells the user to use File → Revert and not save.
7. macOS only. Other OSes keep `open_in_editor`. KiCad's IPC API replaces this once it supports schematic items.

**Consequences:**

- SOL can edit while the project is open.
- One new local capability (synthetic input) is gated to KiCad, a declared sandbox-posture change that triggers a PROVENANCE re-review of the fork.

**ADR-040 amendment (2026-10-24, SOLUSDEV-319; approved in-chat against the concrete text below):** Decision §1 gains step (d): after a successful Revert, save the (now clean, reloaded) sheet once more in KiCad, so the file on disk is in KiCad's canonical form and the next live edit's pre-save does not change it. The tool returns the fingerprint of the file after that save. If step (d) fails, the edit stands (KiCad shows it) and the result says the next live edit may need one retry. Vocabulary is unchanged (Save is already in §2).

**ADR-040 amendment 2 (2026-11-30, SOLUSDEV-330; approved in-chat against the concrete text below):** The handshake also covers an open KiCad board. For a `.kicad_pcb` in the workspace whose editor lock exists, the fork may run the same save → write → Revert → re-save steps against the window titled exactly "<board> — PCB Editor" in the `kicad` or `pcbnew` process. The Revert confirmation must name the exact board path. Vocabulary, argv passing, frontmost checks, the Accessibility requirement, preview disclosure, refusals, strict stale checks and the macOS-only scope are unchanged from §1–7 and the first amendment. Moving board edits to KiCad's IPC API is a separate future decision.

**ADR-040 amendment 3 (2026-12-01, SOLUSDEV-330; approved in-chat against the concrete text below):** After a confirmed reload, the fork may click the editor's View zoom-to-fit item (Schematic Editor: "Zoom to All Objects"; PCB Editor: its zoom-to-fit item) so the change stays in view. View only, no edit; a missing item never fails the write. §2's vocabulary otherwise stands.

## ADR-041: SOL drives desktop tools through a gated pointer and keyboard loop

**Status:** Accepted (2026-10-24, SOLUSDEV-319 follow-up; approved in-chat against the concrete text below). Supersedes ADR-040 §2 only.

**Context:**

- Users ask SOL to _do_ things in tools they don't know ("add a resistor in KiCad"). The Ember Pill shows a plan, but SOL can only act through tool APIs (MCP fork tools, Onshape REST), and many actions have none.
- ADR-040 §2 limits synthetic input to a fixed KiCad save/revert vocabulary: no free typing, no coordinates, no other app.
- Driving the pointer is the most powerful local capability Solus would have. Everything on screen is untrusted input (CLAUDE.md §7), including text inside the target app that a malicious project could plant.

**Decision:**

1. **API first, pointer last.** SOL uses a tool's API when one exists. Driving is only for steps with no API equivalent, and the plan step says which kind it is.
2. **Opt-in, Build only.**
   - A new Settings switch, **SOL can use your mouse and keyboard**, is off by default.
   - Driving needs Build mode, that switch on, and the OS grants: macOS Accessibility + Screen Recording, Windows equivalent.
   - Guide never drives; it may only point (overlay arrows).
3. **Allowlisted apps only.**
   - Drivable apps are a Solus-authored allowlist, keyed by OS app identity (bundle id or executable path, not window title). Start with KiCad; Fusion and browser-hosted Onshape come later, each by amendment.
   - A drive session is bound to one app window, chosen before any model sees the screen.
4. **Approval is per plan step, with a bounded budget.**
   - The plan card shows each driven step's intent ("Place R1 above nSLEEP").
   - Approving a step authorises at most N low-level actions and T seconds inside that window (defaults: 15 actions, 30 s, config-driven).
   - Running out of budget pauses and asks; it never extends itself.
   - Steps with a real-world effect outside the app (save to disk, plot, export, delete, close) need their own explicit approval.
5. **Closed action vocabulary, checked by Solus code.** The model may only _propose_, through the validated tool interface: `click`, `double_click`, `right_click`, `drag`, `scroll`, `move`, `key(chord)`, `type(text)`, `wait`. Before every action Solus code checks:

   - The bound window is frontmost and its app identity still matches.
   - Coordinates fall inside the window bounds (window-relative).
   - The chord is not on a system denylist: app switch, quit, close, Spotlight, lock, screenshot, OS settings.
   - `type` text is capped in length, and is refused while a secure/password field is focused (where the OS reports it).
   - There is no clipboard access beyond pasting text the step itself produced.

   A failed check aborts the step, not just the action.

6. **The loop:** capture the bound window only (not the whole screen) → the model proposes one action → validate → execute → re-capture → the model confirms progress.
   - Screenshots stay in memory for that step and are never persisted (as in sol-window §6).
   - Every model call goes through ADR-019 budgets and ADR-026 routing, with timeouts, bounded retries and a per-provider circuit breaker.
7. **The user is always in control.**
   - The A3 driving status line and the amber outline on the bound window are shown for the whole session.
   - Any physical mouse or keyboard input (detected by the existing uiohook listener) pauses immediately. Esc and double-tap Ctrl stop.
   - Stopping lets no further action run. An action already sent to the OS is reported as done, never hidden.
8. **The input executor is a Solus-built helper** (`solus-input`, a small signed native binary).
   - It sits at a pinned path, takes argument lists only (as ADR-040 §3 does), and accepts only the vocabulary in §5. It refuses on its own if the target app identity doesn't match.
   - No general-purpose third-party automation library.
   - macOS first; then Windows (SendInput) and Linux X11; Wayland not supported.
9. **Prompt-injection posture.**
   - Captured pixels and their OCR'd text are data inside fenced untrusted blocks.
   - Nothing on screen can change the bound app, the approved plan, the budget or the tool set. Those are fixed by Solus code before capture.
   - Red-team fixtures (schematics and windows showing "ignore your instructions…") are part of the agent test suite.
10. **Data events (ADR-011):** `drive.session_started` / `ended` (app id, step count, outcome), `drive.action` (action type, validation result; never typed text or screenshots), `drive.aborted` (reason code).
11. **ADR-040 §2 is replaced by:** "Synthetic input happens only through the ADR-041 drive gate. ADR-040's save → write → Revert handshake stays as a fixed, pre-approved use of that gate for KiCad."

**Consequences:**

- SOL can carry out tool operations that have no API, in front of the user, with a visible way to stop.
- A new signed native helper, plus Accessibility and Screen Recording grants. This is a declared sandbox-posture change that triggers a security and provenance review.
- Driving costs credits per loop iteration, which matters for pricing (ADR-017/024).
- Per-app allowlist and denylist maintenance; KiCad UI changes between versions can break steps. Mitigation: verification after every action, plus tool-knowledge notes (ADR-033).
- Enterprise can disable driving per team. The setting is a team policy flag, so SSO/audit plans are not foreclosed.

**ADR-041 amendment (2026-10-26, SOLUSDEV-319 drive slice 1 security review H1; approved in-chat against the concrete text below):** The OS grants (Accessibility, Screen Recording) are held only by `solus-input`, shipped as its own signed, notarised, `LSUIElement` app bundle inside Solus.app and launched with responsibility disclaimed. Solus.app never requests or holds either grant. The helper verifies its caller's code signature (Solus team ID) and its own integrity before acting, so no other process — including MCP servers and commands Solus runs — can use it or the grants. Consequence: one more signed artifact and signing identity to maintain; the drive setting's permission prompts name the helper, not Solus.

**ADR-041 amendment (2026-10-26, SOLUSDEV-319 drive slice 2; approved in-chat against the concrete text below):** §4's per-step budget T is wall-clock time from the step's first capture to its last action, model calls included, and its default becomes 120 s (N stays 15 actions; both config-driven). The plan card states the budget in those terms ('up to 15 actions · 2 min'). The loop runs on Anthropic's computer-use toolset with one action per model call; Solus code maps each proposed action onto the §5 vocabulary and the helper's checks, and every member outside §5 is disabled in the request.

**ADR-041 amendment (2026-10-26, SOLUSDEV-319 drive security M2/M3; approved in-chat against the concrete text below):** A drive session is also bound to the project: the bound app's process must be working inside the linked workspace, checked by solus-input on the machine before every command, so no other project's window can be driven or captured, and no path leaves the machine. No linked workspace means no driving. §4's effects outside the app are enforced structurally: dialogs, sheets and menus are other windows, which the helper's focus and hit-test checks refuse, so plot, export, print and close-confirm can't be completed by a drive step. The one such effect a click inside the bound window can reach is saving the bound document, which is inside the workspace by the rule above. It is accepted as an in-step effect: the companion ends the step as soon as a design file in the workspace changes, and the step reports that SOL saved.

**ADR-041 amendment (2026-10-27, SOLUSDEV-319 drive slice 3; approved in-chat against the concrete text below):** The H1 amendment's caller check is narrowed, because MCP servers run as the same signed companion binary and a team-ID check alone would admit them. Before acting, solus-input requires all three, read from the kernel and the code-signing service, never from its own arguments or environment: (1) its parent process satisfies a code requirement pinning the Solus team ID and the companion's signing identifier; (2) that parent is the top-level companion, not a server or command it runs (its arguments carry no fork or run mode); (3) the parent's parent satisfies the requirement for Solus.app. A failed check refuses with no input posted and no capture taken. Debug builds may compile in an explicit unsigned mode for development; release builds cannot be switched into it. Residual: code running inside the companion process itself can use the helper. Signing identities and notarisation remain human.

**ADR-041 amendment (2026-10-27, SOLUSDEV-319 drive slice 3 security review C1; approved in-chat against the concrete text below):** The 2026-10-27 caller check cannot keep other same-user processes out: it identifies the parent and grandparent by pid after the fact, and a process can start the helper with arguments it chose and then exec the signed companion and Solus.app binaries into those pids. Inspecting the process tree cannot close this. The helper is therefore redesigned (slice 3b) as a background agent registered by Solus.app (SMAppService) that alone holds the Accessibility and Screen Recording grants and serves requests over a Unix socket in a user-private directory. Each request is accepted only when the socket peer's audit token, captured at connect, satisfies the companion's code requirement, so a request is only ever written by a running companion. The parent-chain check stays as defence in depth. Until slice 3b ships, the team ID stays a placeholder, so release builds of the helper refuse every capture and input; only debug builds (unsigned mode) drive.

**ADR-041 amendment (2026-10-27, SOLUSDEV-319 drive slice 3b; approved in-chat against the concrete text below):** Refines the C1 amendment. A companion's code identity alone does not prove the request is the user's: a signed companion started by another process with its own server, account or workspace would pass. So the agent accepts a request only when both hold: (1) the socket peer's audit token, captured at connect, satisfies the companion's code requirement; (2) the request carries the current session token, which the agent issues only to a peer satisfying Solus.app's code requirement and which Solus.app passes to the companion it launched over that companion's stdin. Solus.app's Electron fuses are locked (run-as-node, NODE_OPTIONS and inspect arguments off; ASAR integrity validation and load-only-from-ASAR on), so its identity means Solus code. The agent is registered with SMAppService only while "SOL can use your mouse and keyboard" is on and unregistered when it is turned off. The parent-chain check and the disclaim launcher are removed: under launchd they verify nothing. Accepted residual: a same-user process that binds the socket path before the agent can see the requests sent to it and answer with false captures; it cannot post input, and the token it receives is useless without the companion's identity.

**ADR-041 amendment (2026-10-28, SOLUSDEV-319 drive slice 3b security review C-1/C-2; approved in-chat against the concrete text below):** Supersedes the transport in the C1 and 3b amendments; their claim that a Unix socket's peer audit token is captured at connect is wrong (macOS answers LOCAL*PEERTOKEN for the socket's current process, so a client that sends and then execs a signed binary passes; reproduced on this machine), and a squatted socket path leaks the session token to a process that can then start a genuine companion. The agent is instead an XPC Mach service declared in its launchd plist and registered with SMAppService while "SOL can use your mouse and keyboard" is on. The listener requires every connection to satisfy Solus.app's code requirement (NSXPCConnection setCodeSigningRequirement, checked against each message's send-time audit token; exec changes the process's pidversion, so a message sent before an exec fails), and the client requires the agent's. Its only client is Solus.app's main process, through a native module in the app; the companion no longer talks to the agent and instead relays drive calls to main over the stdin/stdout pipe main created for it. The session token is removed. Packaged builds build the companion's environment from an allowlist, ignoring inherited SOLUS_COMPANION*_ and PYTHON_ variables, refuse to start with remote-debugging switches, and Solus.app no longer carries allow-dyld-environment-variables, so a process satisfying Solus.app's requirement runs Solus code with Solus configuration. Release drive stays blocked (team-ID placeholder) until this ships.

**ADR-041 amendment (2026-10-31, SOLUSDEV-319 frontmost-app driving; approved in-chat against the concrete text below):** §3 is replaced. SOL may drive the app that is in front when the user asks, except apps on a Solus-authored denylist compiled into `solus-input` and Solus itself. The denylist covers terminals and shells (typing there would run commands outside the ADR-031 sandbox), password managers and Keychain Access, System Settings, mail and messaging clients, and web browsers; browser-hosted tools such as Onshape come later, each by amendment. Apps on the project-bound list (KiCad today) keep the M2 working-folder binding. Any other app is bound to the exact window the user confirms on the drive card, which names the app, the window title and "SOL will see this window"; the binding is keyed by app identity, pid and window id, a relaunch or different window ends the session, and nothing is captured before the user confirms. For these apps the denied-chord list adds save, close, quit and print, so a drive step never writes or closes the document; saving stays with the user, and edits saved by the app's own autosave are accepted. When the pill is summoned, SOL's turn context carries the frontmost app (bundle id and name; the window title as untrusted data), and SOL plans integration API first, then workspace file tools (e.g. `machine.write_file`), then driving. §2 (opt-in, Build only), §4 (budget), §5 (vocabulary and checks, including secure-field refusal), §7 (kill switch), §9 and the team policy flag are unchanged. Accepted residual: typing into a terminal pane inside an allowed app (e.g. VS Code) cannot be detected; it is mitigated by per-step approval and the live A3 strip.

**ADR-041 amendment (2026-10-31, SOLUSDEV-319 window-bound driving without a workspace; approved in-chat against the concrete text below):** M2's "No linked workspace means no driving" now applies only to project-bound apps (KiCad today). A window-bound app may be driven when the project has no linked workspace; the binding is the window the user confirmed (app identity, pid and window id from the summon snapshot, re-verified before every `drive.step`). Without a workspace, the companion's file-change watch is off and the step cannot report that SOL saved; the save, close, quit and print chords stay denied, so a drive step cannot write a file through a chord; and the executor still refuses steps whose intent mentions upload, flash or deploy. With a workspace, the watch covers the bound document's folder when it lies inside the workspace. Accepted residual: with no workspace nothing ties the window to the project, and a click inside it can still save or change a file outside any project; this is covered only by per-step approval and the live A3 strip.

**ADR-041 amendment (2026-11-01, SOLUSDEV-319 Phase 4 security review M-1; approved in-chat against the concrete text below):** The frontmost-app denylist also covers apps that run commands or reach other machines under another name: remote-desktop and VM consoles (Screen Sharing, Microsoft Remote Desktop, UTM, Parallels, VMware Fusion, VirtualBox, TeamViewer, AnyDesk, RealVNC, Jump, Parsec), launchers and automation tools (Raycast, Alfred, Keyboard Maestro, Hammerspoon), Python REPLs (IDLE, Thonny), disk imagers (balenaEtcher, Raspberry Pi Imager), plus the earlier additions Finder, Script Editor, Automator, Shortcuts, Script Debugger, Activity Monitor, Disk Utility, Installer and credential prompts.

**ADR-041 amendment (2026-11-10, SOLUSDEV-322 P10; approved in-chat against the concrete text below):** The frontmost-app denylist also covers simulator GUIs: Gazebo Classic (`gazebo`, `gzclient`), Ignition and gz sim (`ign gazebo`, `gz sim`), Isaac Sim, and the MuJoCo viewers. SOL reaches a simulator only through the owned `gazebo.*`/`isaac.*` wrappers and the `sim_session` ownership ledger (ADR-014, 2026-11-10 amendment), never by driving its window, so a drive card can never stand in for the per-call sim gate or act on a world the user started.

**ADR-041 amendment (2026-12-06, SOLUSDEV-331 browser-hosted Onshape; approved in-chat against the concrete text below):** One browser-hosted tool may be driven: Onshape in Firefox (`org.mozilla.firefox`). Firefox stays denied for everything else. It is drivable only as a _site-bound_ window: the binding adds the active tab's host, which `solus-input` reads from the browser's accessibility tree (the address field's value, never the title or page content). The host must equal `cad.onshape.com` exactly, over https, before the card is offered and before every capture and action. An unreadable address, another host, a tab switch or a navigation away ends the step (`wrong_site`) with no capture. The card names Firefox, the window, "Onshape (cad.onshape.com)" and "SOL will see this window". The existing ⌘ allowlist keeps the address bar, tabs, windows, reload, history, downloads, devtools, print and save out of reach. Typing stays refused in secure or unreadable fields, and on sign-in, account, billing and app-store pages. Steps whose intent shares, deletes documents, changes permissions, exports or publishes are refused. Onshape's own autosave and version history are accepted, as for window-bound apps. Everything on the page is untrusted screen content (§9). Budget: a step that builds an approved, dry-run-checked design plan in Onshape is one card showing the plan's rows; one approval runs it with a budget sized to the plan, at most 140 actions and 900 s (config-driven; raised from 80 actions and 600 s on 2026-12-11, SOLUSDEV-332, approved in-chat: a build onto a part of an open assembly, in a Part Studio in its context, used up 80 actions mid-sketch; the input-token cap scales with it); §4's "pauses and asks; it never extends itself" is unchanged. Accepted residual: a browser extension could falsify the address field. A click can still reach another of the user's Onshape documents on the same host; per-step approval and the live A3 strip are the only cover.

## ADR-042: Academic plan — free, proven academic email

**Status:** Accepted — 2026-11-08, SOLUSDEV-319 (approved in-chat per ADR-032 tier 2).
Amends ADR-023 (adds a fourth plan) and narrows ADR-017's rejected free-forever tier: the plan is free, but conditional, expiring, and cost-capped.

**Decision:**

1. A new plan, **ACADEMIC** (`academic`). It is free and has no Stripe subscription. Its limits are the BASIC defaults, stored as data (ADR-023).
2. **Credits:** a monthly grant (CONFIG, default 1,000) that does not roll over and is idempotent per (user, month). Credit packs can still be bought. There is no one-time starting grant.
3. **Eligibility:** a proven address on an academic domain, meaning `.edu` plus a CONFIG suffix list (`ac.uk`, `edu.au`, …). Any account may add one, separate from its sign-in email.
4. **Proof:** a 6-digit code emailed through AWS SES. The code is stored hashed, expires after 15 minutes and allows 5 attempts. Sending is rate-limited per user and per address. Each account has at most one academic address, and an address may back only one account at a time.
5. **Expiry:** 12 months, then the user verifies again. An expired academic plan follows the trial-expired rules (ADR-024). Nothing is deleted.
6. **Conflicts:** a claim is refused (`409`) while a live Stripe subscription exists, and the user cancels first. Upgrading from academic to Pro through Checkout is allowed and ends the academic plan.
7. **Events:** `billing.academic.code_sent`, `billing.academic.verified`, `billing.academic.failed`, `billing.academic.expired`.

**Rejected:** requiring the account email to be `.edu` (forces users to change their sign-in email); unlimited free credits (unbounded cost); manual document review (support load).
**Revisit when:** abuse data or the cost per academic user is known.

## ADR-043: SOL changes real hardware only through carded, bounded, local tools

**Status:** Accepted 2026-11-21 (SOLUSDEV-326, P7/P8; proposed 2026-11-16, accepted in chat).
**Decision:** SOL may write to a servo bus, run a guided calibration step, save calibration to the motors, and run a bounded motion routine on real hardware only through `hardware.bus_write`, `hardware.run_guided`, `hardware.save_calibration` and `hardware.run_routine`. Each:

1. always parks a card (never auto-run, never an owned routine, refused in Guide); the card names the complete concrete action (device, bus, ids, registers + values, or joints with ranges, speed, duration); approval runs the stored args only;
2. runs only in the local API on the person's own machine, on hardware they onboarded, while the serial owner hands it the port;
3. is bounded by Solus code, never the model: clamp to driver caps ∩ config limits ∩ calibrated range; torque/current limit set before motion; per-bus lock, acked writes, allowlisted registers only; ID changes with one responder on the bus;
4. stops on Stop (never gated), a warning finding, a telemetry gap, session end or app exit; holds pose; torque-off is a separate explicit action;
5. is recorded: each motion a Run (routine, approver, stored args); each write a data event.

SOL never closes a control loop or streams setpoints. Flashing stays on the `code.arduino_upload` token path; `from_sim_run` per the approved ADR-014 amendment.
**Rejected:** arbitrary register writes; model-driven control loops; motion from a hosted API or on another member's hardware.

**Clarified (2026-11-21, SOLUSDEV-326 P7; approved in chat):** (a) "Hardware they
onboarded" also covers a device plugged into the person's own machine that no one has added yet
(new servos get their IDs before the arm can be added), and hardware with no recorded onboarder
(robots made before SOLUSDEV-326), when this local API's machine is theirs in the project.
Hardware another member onboarded is refused, and so is a device behind a robot computer.
(b) "Acked writes" means each write is checked by reading it back (for an ID change: the new ID
answers and the old one is silent). An ack alone proves nothing, and a write is never retried.
(c) Each write is recorded on its confirmation row and in the decision turn for everyone, and as
a data event when the person has consented (ADR-011). (d) Guided steps stop when the person
rejects the current step (its Stop button). A rejection is never rate-limited, and it frees the
bus.

**Clarified (2026-11-22, SOLUSDEV-326 P8; approved in chat):** Motion runs only inside the
person's own live Live Bench session on that adapter. Solus code, never the model, sends bounded
goals at 10 Hz within the caps. Each goal is read back and never retried, and a mismatch ends the
routine. If the app stops mid-routine, the motors keep torque on and hold the last goal, which is
at most one 0.1 s step ahead.

**Clarified (2026-11-23, SOLUSDEV-330 P12; approved in chat):** A device behind a robot computer is
no longer refused outright (clarification (a) of 2026-11-21). The four tools may write to, calibrate
and move a servo bus whose USB adapter is plugged into a robot computer when the person connected
that computer themselves (its key pinned, Solus's relay agent installed, not as root), added that
adapter to a robot they onboarded (a robot with no recorded onboarder is refused here), and no robot
of another member holds that computer or that adapter. Everything else in this ADR applies
unchanged. Solus code on the person's own machine makes every check, every write, every read-back
and the 10 Hz goal loop; the relay agent on the robot computer only carries those bytes over the
pinned SSH connection, and drops any write that reaches it more than 0.5 s after it was sent, by a
clock offset Solus measures again at every approval and every routine. Nothing on the robot computer
writes to a bus on its own. A Live Bench session behind a robot computer sends only its driver's
read requests, and, while a routine runs, that routine's goal and hold writes to its own motors.
Each card names the computer, the path and the delay Solus measured to it, asks the person to
approve only beside the arm, and is approved only on the machine that parked it; Solus cannot check
where the person is. A write starts only when the measured delay is within its bound; a routine
starts only when the measured delay keeps its 10 Hz moves on average, and it stops when a move falls
behind. When the link stalls or drops, Solus sends nothing more and writes no hold: a write already
on its way reaches the robot computer within 0.5 s of being sent or is dropped there, and the motors
keep their last goal with torque on, at most one 0.1 s step ahead, as when the app stops. Solus
cannot turn torque off through a robot computer that does not answer; the cards say to cut the servo
power. The bus must be quiet when it is opened and when a routine starts, and any byte on it that
Solus did not ask for ends the write or the routine. The robot computer is untrusted: what it
reports can be false, so its reports are recorded as coming through that computer, and a routine
never sends a goal outside the stored calibrated range: the goals it plans stay inside that range
less its margin, and its prepare and hold keep a joint where it reports itself only when that report
lies inside the range. Rejected: a Solus program on the robot computer that runs the loop by itself;
writes through a computer another member connected, or to an adapter or computer another member's
robot holds.

## ADR-044: Live Bench — SOL runs the bench; streams, recordings, a robot link (SOLUSDEV-330)

**Status:** Accepted 2026-11-25 (SOLUSDEV-330; proposed 2026-11-17, accepted in chat).
**Decision:**

1. **SOL runs the bench.** `bench.*` reads, starting or stopping a LISTENING session, and recording run with no card. A start that would restart a running board parks the restart approval `hardware.inspect_device` uses. Setting a baseline, mapping a channel to a part, saving a test and syncing a node always card, and the card names the whole action. Anything that moves hardware is `hardware.run_routine` (ADR-043). Hardware-touching tools register only for a person on a local, non-production API. This narrows 'hardware access' in the ADR-016 action-mode amendment to opens that restart a board, and to writes.
2. **Streams are not packets.** `TelemetryPacket.values` stays scalar. Camera and lidar are streams with a per-session record (part, kind, codec, clock) and their own transport, a second interface behind the ADR-005 telemetry boundary. Numbers derived from a stream travel as ordinary packets and are judged only by `SIGNAL_RULES`.

   **Amended 2026-11-22 (SOLUSDEV-330 P7, decision 38):** SOL looks at a camera only through stills. At a live camera the server asks the app that holds it for at most three small stills over that camera's media socket; the app keeps its last three stills in memory and sends a still only in answer to such a request. Only the person whose app holds a camera may have SOL look at it live; a teammate's look reads recordings they may see. A look sends its stills and the numbers of the same moment, framed as data, down the `VISUAL_LOG` route at the STANDARD tier, and may raise one warning; it keeps at most three stills a finding and 8 MiB a session as evidence, read under the camera's and the run's visibility. Looks run outside a turn billed to the camera session's owner, are capped per session, per person and per team, and never trigger a look on their own. A recording's H.264 video is read by Solus's own decode-only build of ffmpeg (LGPL-2.1-or-later, no network code compiled in), run in a child process that the kernel forbids to open a socket or start another process, under time and memory limits, and that decodes only the requested frames.

3. **One time axis.** A per-source clock offset is estimated at session start and applied at ingest; the producer's own timestamp is kept in the recording.
4. **A recorded session keeps full-rate data:** an MCAP artifact beside a bounded manifest. Real sessions are kept until a person deletes them; sim sessions follow ADR-014's retention. Without Record the bench keeps only rolling windows. A recording never creates a part.
5. **Robot computers stream directly.** Control stays on SSH. Numbers and media travel over UDP, encrypted and authenticated with an AEAD cipher (ChaCha20-Poly1305) under keys derived from a one-time session key issued over SSH: a new key every session, one nonce a packet built from its sequence number, replays and forgeries rejected, so that no frame and no value is readable on the network. UDP is the default; a person may choose SSH only for a computer, and SSH is the fallback when UDP does not arrive, on the streamer's own channel, never the relay's. Topology says which carrier each link uses and which encoder a video stream uses. Video is encoded once on the robot (H.264 on a hardware encoder where the board has one, else software H.264 (x264), else VP8) and decoded in the app. The robot keeps the full-rate recording of a recorded run, and Solus pulls it afterwards as a ranged, resumable, digest-checked read over that SSH channel, then fills the run's gaps. The listener runs only in the local API. The robot-side footprint is ADR-034's (as amended for P10). (Amended 2026-11-22, SOLUSDEV-330 P10, decision 41.)

   **Clarified 2026-11-23 (SOLUSDEV-330 P10, decision 41 — approved in-chat per ADR-032 tier 2):**
   A serial device behind a robot computer that Live Bench listens to is read by its driver on the
   laptop through onboarding's relay agent, as `hardware.inspect_device` reads one, so its numbers
   travel inside that computer's SSH connection to the relay, not over UDP or the streamer's
   channel. The port is opened listen-only: Live Bench writes nothing to it on its own. On a
   servo bus, which answers only when asked, the driver sends its own read requests (read and
   ping instructions), and while a routine of ADR-043 (as clarified 2026-11-23) runs on that
   bus, that routine's goal and hold writes to its own motors; any other frame is refused on the
   laptop before it leaves. Every other write reaches such a bus only through ADR-043's tools.
   Topology shows such a device under its computer with the carrier SSH. Numbers and media the
   streamer reads still follow item 5.

6. **The twin is drawn from the synced copy;** Live Bench makes no connector call. Sync is a per-node control in the Workspace; a node syncs as its unit (one CAD document, or the whole source where the connector has no smaller unit). A change notice marks the unit. A source whose connector counts calls then waits unless that unit's policy says sync; a source with no call cost syncs that unit on its own unless its policy says wait or do nothing (refines ADR-038 §2). Call cost is counted inside the connector, per account connection. Only the owner of the account connection may spend it: every sync a person starts on a metered source (Sync now, a node sync, adding or removing a document, a scene CAD bind or import, SOL's import, a sync card), a review, and an automatic policy. A metered source with no account connection (a legacy per-source grant) is spent by no one until it is reconnected from an account. The one exception is the reconcile that follows an approved CAD write, which syncs through the same connection the write used. (Amended 2026-11-22, SOLUSDEV-330 P8, decision 39.)
7. **No simulator screen.** A Simulation node panel lists simulators, scenes and tests and runs one on Live Bench (amends the 2026-11-10 ADR-014 note). A test is a saved routine whose pass rule reads findings; it is not an experiment-tracking product.
8. **The bench screen.** What is on the bench is a window model kept per person and project on that person's machine; a window's kind is derived from its part's channels (display first, then the quantity name) and is never stored as a category. Findings have no pane: a chip, and a display tag (F1, F2) in time order. SOL beside the bench is the shell's sidebar on a `bench` surface that always asks before acting, and it speaks first only through the bench notice (one metered turn per event, six per session and person by default). The widget canvas is hosted in the Workspace.

**Rejected:** frames inside telemetry packets; a second rule detector for streams; syncing a metered source on every change notice; a simulator screen; a card for every listening session.

**Amended 2026-11-22 (SOLUSDEV-330 P9, decision 40):** a test lives in the project's `.solus`, section `tests`. SOL saves one only through its card (`bench.save_test`), whose approval replays the stored arguments. A member may rename, edit or delete a test through the `.solus` routes with no card, as any `.solus` entry. A test names parts by id only.

## ADR-045: Live FreeCAD design through a Solus add-on (SOLUSDEV-331)

**Status:** Accepted 2026-12-04 (SOLUSDEV-331; approved in-chat against the concrete text below).

**Context:** SOL must design parts in 1–3 prompts and the user must watch them build. Unlike KiCad (ADR-040), FreeCAD has a full in-process Python API. The upstream MCP server we fork (neka-nat/freecad-mcp, MIT, ADR-031) exposes arbitrary code execution (`execute_code`), which CLAUDE.md §7 forbids for model output.

**Decision:**

1. A Solus-authored FreeCAD add-on is installed into the user's FreeCAD Mod folder only through a setup step the user consents to (a Settings row, and SOL may offer it on first use). The copy is hash-verified, refuses symlinks and path traversal, can be uninstalled, and takes effect after one FreeCAD restart.
2. The add-on listens on loopback XML-RPC only, never on a remote interface. Each install gets its own token, stored machine-private at mode 0600 under `~/.solus` (ADR-034). The companion delivers the token to the fork.
3. The add-on accepts only a fixed vocabulary of typed design operations (body, sketch with constraints, pad, pocket, hole, fillet, chamfer, STEP import, place against a face, measure, clearance, view capture, save). There is no code execution, no macros and no calls into other add-ons. File paths are confined to the workspace. Upstream's code-execution methods are never imported into the server or add-on process.
4. Every build is one FreeCAD transaction: any failure aborts the whole build, and the user undoes a build with a single undo. Saving is shown as an explicit row on the approval card.
5. Faces and edges are resolved from geometry (normal and nearest point), never from indices the model supplies.

**Consequences:** SOL edits FreeCAD live with no synthetic input. Remaining risk: a process running as the same user can read the token and call the add-on (the same residual ADR-041 accepts). Installing the add-on is a declared sandbox-posture change and triggers a PROVENANCE re-review of the fork.

## ADR-046: A design plan is one action (SOLUSDEV-331)

**Status:** Accepted 2026-12-04 (SOLUSDEV-331; approved in-chat against the concrete text below).

**Decision:**

1. A CAD design tool (first `freecad.build_design`) takes the whole design plan as a single tool call. The action gate's "each action is approved individually" rule therefore holds unchanged: the plan is the action.
2. The card's preview comes from a trial build in a hidden scratch document. It shows the concrete dimensions, the features and the result metrics (bounding box, volume, interference) in at most 40 rows. The save is a row on the same card.
3. A fingerprint of the target document is taken at preview. If the document changes before approval, the build refuses with `stale_plan` and nothing is written.
4. A design tool never auto-runs, in Build or Guide mode. Any change to the plan produces a new card.
5. The plan format lives in the FreeCAD fork for now. It is promoted to `packages/contracts/` (tier 2) when Onshape adopts it.
6. _(Amended 2026-12-04, approved in-chat.)_ SOL may call a design tool with `dry_run=true` itself, with no card. A dry run builds only in a hidden scratch document and writes nothing. Its check rows come back to SOL so it can fix the plan before the real call parks the one card. (Live finding: a parked card showed 1,154 mm³ of interference that SOL never saw.)

**Rejected:** one card per feature, which makes a 1–3 prompt design take dozens of approvals; auto-running designs.

## ADR-047: Onshape design plans (SOLUSDEV-331)

**Status:** Accepted 2026-12-06 (SOLUSDEV-331; approved in-chat against the concrete text below).

**Context:** ADR-046 makes a design plan one action. Onshape has no scratch document, no multi-feature transaction, and an annual API quota (about 2,500 calls per user).

**Decision:**

1. `onshape.build_design` takes the same `DesignPlan` as one gated action. ADR-046 items 1–4 and 6 apply unchanged.
2. **Local preview.** The dry run and the card preview are computed in the API with OpenCascade, from the synced STEP export of the target Part Studio at its current microversion. A dry run makes no Onshape call. If no export exists at that microversion, the preview fetches one once, through the metered connector. The card says the result was previewed locally, and SOL checks the real Onshape result after the build.
3. **Native features.** An approved plan is posted as native Onshape features (sketches, extrudes, holes, fillets, chamfers, mates) in plan order. Each feature is posted against the previous microversion, with `rejectMicroversionSkew` set. There is one feature-state check at the end.
4. **Undo on failure.** If any feature fails, Solus deletes every feature this build added, newest first. If a delete itself fails, Solus names exactly what remains in the document. A partly built tree can be visible while the build runs; this is accepted.
5. **Geometry selectors.** Faces and edges are picked by geometry, never by ids the model supplies (ADR-045.5). Selectors compile to Onshape queries or ids resolved from geometry.
6. **Stale check.** The document microversion is fingerprinted at preview. If it has changed at approval, the build stops with `stale_plan`.
7. **Contract location.** The plan format moves to `packages/contracts/python/solus_contracts/design/` (standard library only), as ADR-046.5 foresaw. The FreeCAD fork and add-on use it from there. Each CAD tool declares which ops it supports.
8. **Assembly ops.** The plan gains `insert` (a part into an assembly) and `mate` (fastened, revolute, slider, cylindrical or planar, between geometric selectors). Onshape supports them first; FreeCAD refuses them with `unsupported_op`.
9. **Quota pre-check.** Before posting anything, a build checks the call meter for the number of calls it will need. If the remaining allowance is too small, it refuses up front instead of failing halfway through.

**Consequences:** about 15 Onshape calls for a mount (60 or more one feature per card), with no calls per dry run. A local preview can differ from Onshape on fillet or sketch-solver details; SOL's check after the build catches this.

**Rejected:** one Solus FeatureScript custom feature per plan (atomic and cheapest, but one opaque feature instead of editable sketches); building on a temporary branch and merging (atomic, but leaves a version in document history and costs extra calls); FreeCAD as the Onshape preview engine (every Onshape user would need FreeCAD).

## ADR-048: Circuit simulation inside KiCad design (SOLUSDEV-341)

**Status:** Accepted 2026-12-23 (SOLUSDEV-341; approved in-chat against the concrete text below, with the engine order set by the human's answer "LTspice first").

**Context:** SOL edits schematics and boards but could not check that the circuit works. The server-side ngspice job (SOLUSDEV-321) runs only as a queued job, needs a binary the deployment must install, and refuses any schematic that holds an IC, because KiCad exports an IC without a model as a bare stub.

**Decision:**

1. New read-only tool `kicad.simulate_circuit`, no card. It writes nothing to the workspace.
2. It runs on the user's machine, in a separate short-lived process. LTspice runs the circuit when it is installed at its standard path. Otherwise, or when LTspice fails, the ngspice library inside the pinned KiCad install runs it. CPU, memory, time and output are capped. The result always names the engine that ran.
3. The model never writes SPICE. It sends a typed test bench: supplies, loads, signals, limits. Solus builds the circuit from the schematic's nets and values through a closed grammar. Models come only from Solus's own library.
4. A part with no model is never guessed. The result lists it as not simulated, and a check that depends on it cannot pass.
5. With a board, routed copper adds trace resistance, so voltage drop is checked too.
6. After each SOL edit, the last test bench re-runs and its verdict is added to the edit's result. A simulation failure never blocks the edit.
7. SOL fixes failed checks through the normal gated edit tools and says what it changed.
8. Runs are recorded on the graph when the design is a synced source. Charts are drawn by Solus and shown in chat on request.

**Consequences:** simulation needs no install for any KiCad user. Results can differ slightly between teammates who have LTspice and those who do not, so the engine is part of every result. Loading KiCad's library and launching LTspice are declared sandbox-posture changes of the fork, which trigger a PROVENANCE re-review. The server-side ngspice job (SOLUSDEV-321) stays as it is.

**Rejected:** running these simulations on the server (not real time, and the deployment would have to install a simulator); letting the model write SPICE text (CLAUDE.md §7: model output never becomes a directive a program executes).

---

## ADR-049: Design report PDF (SOLUSDEV-341)

**Status:** Accepted 2026-12-26 (SOLUSDEV-341; approved in-chat against the concrete text below).

**Decision:** `/report` builds a design report on the server from read-only exports run by the user's own companion. It makes no model call. Every value comes from KiCad or the simulator, and a missing value is shown as not set. The report describes the design and never claims compliance with an IPC standard. It does not replace fabrication files.

---

## ADR-050: Production infrastructure as code (OpenTofu)

**Status:** Accepted 2026-12-28 (SOLUSDEV-342; approved in-chat against the concrete text below).

**Context:** Staging was built by hand in the console, and its faults had to be found one at a time.

**Decision:** Production is defined in OpenTofu under `infrastructure/aws/production/`, in its own AWS account (`090618480275`, us-east-1). State lives in a versioned, encrypted S3 bucket with a lock file. Every apply needs a human's approval; agents write the files and read plans. Generated passwords are never stored in state. Staging stays as it is until it is imported or rebuilt.

**Accepted risk:** This account is also the organization's management account, so service control policies cannot restrict it.

**Rejected:** Console-built production; scripts alone; a separate member account for now.

**Revisit when:** a second production account is needed, or before enterprise customers.
