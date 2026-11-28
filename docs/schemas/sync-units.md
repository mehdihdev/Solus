# `source_sync_units`, `node_sync_reviews` and two `syncs` columns (SOLUSDEV-330 P8)

**Status:** BUILT (tier-1, ADR-032), delivery P8b (P8-23 to P8-31). Migration
`packages/api/migrations/versions/a33000080002_solusdev_330_p8_sync_units.py` (`revision =
"a33000080002"`, chained after `a33009000001`; the downgrade
drops both tables and both `syncs` columns). Migration
`a33000080003_solusdev_330_p8_review_indexes.py` (`revision = "a33000080003"`, after
`a33000080002`) adds the review table's indexes; its downgrade drops them. ORM classes
`SourceSyncUnit` and `NodeSyncReview`, and the columns `Sync.unit_key` and `Sync.unchanged`, in
`models.py`. Words and bounds:
`services/node_sync/sync_unit_types.py`. Routes: [workspace.md](../api/workspace.md) "Sync per
node (SOLUSDEV-330 P8)". Authority: ADR-044 item 6 (as amended 2026-11-22).

## `source_sync_units`

One row per unit of a source: its sync policy and its change mark. A unit is the smallest part of
a source a node can sync as (for a CAD connector, one document); `""` is the whole source.

| Column             | Type                                                      | Notes                                                                                                                                        |
| ------------------ | --------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| `id`               | uuid PK                                                   |                                                                                                                                              |
| `project_id`       | uuid not null, FK `projects.id` on delete cascade         |                                                                                                                                              |
| `team_id`          | uuid not null, FK `teams.id` on delete cascade            |                                                                                                                                              |
| `source_id`        | uuid not null, FK `sources.id` on delete cascade, indexed |                                                                                                                                              |
| `unit_key`         | varchar(64) not null default `''`                         | `""` = the whole source (`WHOLE_SOURCE_KEY`)                                                                                                 |
| `policy`           | varchar(16) null                                          | a `SyncPolicy`; null = the default (below)                                                                                                   |
| `changed_at`       | timestamptz null                                          | null = no mark                                                                                                                               |
| `changed_via`      | varchar(16) null                                          | a `NoticeVia`                                                                                                                                |
| `changed_verified` | boolean not null default true                             | false for a companion frame or a schematic-file change                                                                                       |
| `changed_token`    | varchar(128) null                                         | the notice's opaque hint, cleaned and cut to 128                                                                                             |
| `synced_token`     | varchar(128) null                                         |                                                                                                                                              |
| `synced_at`        | timestamptz null                                          | the start of the unit's last successful sync that cleared its mark or took it out from under the whole-source mark (`clear_mark`'s `before`) |
| `last_sync_id`     | uuid null, FK `syncs.id` on delete set null               |                                                                                                                                              |
| `updated_by`       | uuid null, FK `users.id` on delete set null               | who set the policy                                                                                                                           |
| `updated_at`       | timestamptz not null default now()                        |                                                                                                                                              |

Keys: `unique (source_id, unit_key)`.

Words (`sync_unit_types.py`): `SyncPolicy = Literal["tell_me", "automatic", "nothing"]`,
`NoticeVia = Literal["webhook", "push", "companion", "sweep"]`.

**The default policy.** A missing row, or a row whose `policy` is null, reads `automatic` for a
source whose connector's `sync_call_budget()` (connector contract, Edit 9) is
False (no call cost) and `tell_me` for a metered
one. An explicit row wins, except: an `automatic` row on a metered source applies only while
`updated_by` is the owner of the source's account connection; otherwise it reads `tell_me` (a
re-bound connection never spends a new owner's calls on an old choice). Reads expose
`source_changed {at, via, verified} | null` and `sync_policy`; nothing is written into entity
attrs.

**Marks.** `services/node_sync/change_notices.py:on_change_notice` writes or refreshes a unit's
mark (`changed_at`, `changed_via`, `changed_verified`, `changed_token`); a successful unit sync
clears its unit's mark, a whole-source sync every unit's of the source
(`services/node_sync/sync_units.py:clear_mark`); a mark made after the sync started stays. The
whole-source mark covers a unit with no row, or whose `synced_at` is earlier than its `changed_at`
(`whole_mark_covers`); a unit sync records its start in `synced_at`, inserting the unit's row with a
null policy when none exists. A notice with no unit marks only rows of units the source still
tracks. A failed sync clears none.

## `node_sync_reviews`

One staged sync of one unit for one person ("Review changes"): what it fetched, kept until it is
applied, replaced by the same person's next review in the project, or expired; once ended (applied,
failed or expired; a row a crash left queued or running ends failed `sync_cancelled` once past its
`expires_at`) its row is deleted 7 days after it was made.

| Column               | Type                                                  | Notes                                                            |
| -------------------- | ----------------------------------------------------- | ---------------------------------------------------------------- |
| `id`                 | uuid PK                                               |                                                                  |
| `project_id`         | uuid not null, FK `projects.id` on delete cascade     |                                                                  |
| `team_id`            | uuid not null, FK `teams.id` on delete cascade        |                                                                  |
| `source_id`          | uuid not null, FK `sources.id` on delete cascade      |                                                                  |
| `unit_key`           | varchar(64) not null                                  |                                                                  |
| `entity_id`          | uuid not null, FK `graph_entity.id` on delete cascade | the node the review was started from                             |
| `user_id`            | uuid not null, FK `users.id` on delete cascade        | the reviewer; nobody else reads the row                          |
| `state`              | varchar(16) not null                                  | a `ReviewState`                                                  |
| `reason`             | varchar(64) null                                      |                                                                  |
| `base_sync_id`       | uuid null                                             | the stale check                                                  |
| `base_cursor_digest` | varchar(64) not null                                  | the stale check                                                  |
| `calls`              | integer null                                          | what the staged sync spent, from the meter offset                |
| `result`             | jsonb null                                            | the staged `SyncResult`, at most 16 MiB (`REVIEW_MAX_BYTES`)     |
| `summary`            | jsonb null                                            | `ReviewOut.changes`, at most 64 KiB (`REVIEW_SUMMARY_MAX_BYTES`) |
| `created_at`         | timestamptz not null default now()                    |                                                                  |
| `ready_at`           | timestamptz null                                      |                                                                  |
| `expires_at`         | timestamptz null                                      | 900 s after `ready_at` (`REVIEW_TTL_SECONDS`)                    |

Words: `ReviewState = Literal["queued", "running", "ready", "failed", "expired", "applied"]`.

**Indexes** (`a33000080003`): `ix_node_sync_reviews_user_source_unit (user_id, source_id, unit_key,
created_at)` (a person's review in flight, a review by id and user with the key, a person's earlier
ready reviews, the user cascade); `ix_node_sync_reviews_kept_expires (expires_at) WHERE result IS
NOT NULL` (the purge); `ix_node_sync_reviews_state_created (state, created_at)` (the retention
delete); `ix_node_sync_reviews_source_id`, `ix_node_sync_reviews_entity_id` (the purge's source arm
and the source and node cascades).

**The purge.** One statement nulls a stored result:

```text
  UPDATE node_sync_reviews SET result = NULL, state = 'expired'
   WHERE id IN (SELECT id FROM node_sync_reviews
                 WHERE result IS NOT NULL
                   AND (expires_at < now() OR source_id IN (sources PENDING or DISCONNECTED))
                 FOR UPDATE SKIP LOCKED)
```

It runs at every review route call, at API start, and hourly by the ARQ cron
`purge_node_sync_reviews` (`worker.WorkerSettings.cron_jobs`). The hourly cron and the API start
then end a row a crash left fetching, and delete the ended rows:

```text
  UPDATE node_sync_reviews SET state = 'failed', reason = 'sync_cancelled'
   WHERE id IN (SELECT id FROM node_sync_reviews
                 WHERE state IN ('queued', 'running') AND expires_at < now()
                 FOR UPDATE SKIP LOCKED)

  DELETE FROM node_sync_reviews
   WHERE state IN ('applied', 'failed', 'expired') AND created_at < now() - 7 days
```

A fetch's own last write (`ready` with its result, or `failed` with its reason) lands only on a
review still `queued` or `running`: a review already ended (by this purge, or `ready`, `applied`,
`expired`, `failed`) keeps its state and reason, nothing is stored, and no frame is sent.

Apply deletes the review's `result` in the transaction that lands it; an Apply whose source was
revoked first lands nothing and its review reads `expired`, result dropped. So a revoked
connection's staged CAD metadata lasts at most until the next of those.

A unit whose own row reads `nothing` is never badged, also when a whole-source mark covers it; its
node's Sync section still shows the source-changed chip.

## Two `syncs` columns

| Column      | Type                           | Notes                                                                                  |
| ----------- | ------------------------------ | -------------------------------------------------------------------------------------- |
| `unit_key`  | varchar(64) null               | null: a whole-source sync (every row before P8)                                        |
| `unchanged` | boolean not null default false | true: the sync was skipped as unchanged (`runtime._commit_skipped`); read as `checked` |

## Tenancy

Every read a person's request makes on either table is filtered by `project_id` AND `team_id`,
with bound parameters, and a review's also by its `user_id`. `purge_reviews` and the retention
delete are system statements across all teams (they only null stored results, end rows, and delete
ended rows older than 7 days), and the review runner's follow-up writes are keyed by the review's
id, which was authorised when the review was created.
`source_sync_units` rows are read only through the Sync section, the marks read and the policy
route, in the viewer's scope; a `node_sync_reviews` row only by its own `user_id` (404 for anyone
else). Both tables' rows go with their source and with their project (the cascades above); a
review's row also goes with its node and its reviewer.
