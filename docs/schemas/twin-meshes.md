# `cad_twin_meshes` and `bench_run_twin_pins` (SOLUSDEV-330 P8)

**Status:** PLANNED (tier-1, ADR-032), delivery P8a. Migration
`packages/api/migrations/versions/a33000080001_solusdev_330_p8_twin.py` (`revision =
"a33000080001"`; the downgrade drops both tables). ORM classes `CadTwinMesh` and `BenchRunTwinPin`
in `models.py`, beside `CadPurgeRequest`. Routes: [bench-scene.md](../api/bench-scene.md) "The
twin" and [bench-runs.md](../api/bench-runs.md) "The run's twin". Authority: the ADR-038
amendment "Live Bench twin meshes outlive a revoked connection".

## `cad_twin_meshes`

One mesh set per CAD element at one export revision: the triangles the Live Bench twin draws,
made once from an export Solus already stored.

| Column               | Type                                                       | Notes                                                                                         |
| -------------------- | ---------------------------------------------------------- | --------------------------------------------------------------------------------------------- |
| `id`                 | uuid PK (uuid7)                                            |                                                                                               |
| `project_id`         | uuid not null, FK `projects.id` on delete cascade, indexed |                                                                                               |
| `team_id`            | uuid not null, FK `teams.id` on delete cascade             |                                                                                               |
| `source_id`          | uuid not null, FK `sources.id` on delete cascade, indexed  | the meshes go with their source                                                               |
| `document_key`       | varchar(64) not null                                       | `TWIN_ID_PATTERN` (`^[A-Za-z0-9]{1,64}$`)                                                     |
| `element_key`        | varchar(64) not null                                       | `TWIN_ID_PATTERN`                                                                             |
| `export_revision`    | varchar(64) not null                                       | the node's `export_revision` attr                                                             |
| `export_fingerprint` | varchar(128) not null                                      | the node's `export_fingerprint` attr                                                          |
| `keys`               | jsonb not null                                             | `[{"key": str<=2048, "triangles": int\|null}]`, at most 128 (`MESH_ELEMENT_MAX_KEYS`), sorted |
| `status`             | varchar(16) not null                                       | `queued`, `ready` or `refused`                                                                |
| `reason`             | varchar(32) null                                           | a `TwinReason`, set exactly when `status == "refused"`                                        |
| `artifact_id`        | uuid null, FK `artifacts.id` on delete set null            | the mesh JSON (source tool `bench.twin_mesh`)                                                 |
| `triangles`          | integer null                                               | in total                                                                                      |
| `requested_by`       | uuid null, FK `users.id` on delete set null                | null for a row made by a sync                                                                 |
| `created_at`         | timestamptz not null default now()                         |                                                                                               |
| `updated_at`         | timestamptz not null default now()                         |                                                                                               |

Keys: `unique (project_id, source_id, document_key, element_key, export_revision,
export_fingerprint)` (two documents of one source with the same element id and revision hold two
rows); `index (team_id, status)` for the per-team queued count (64 queued rows younger than 600 s,
`MESH_QUEUED_PER_TEAM`).

A mesh's bytes are a Solus artifact (`Artifact`, `retained = True`, `source_tool =
"bench.twin_mesh"`, no `.solus` entry; the store key is the artifact id,
`services/artifacts.store_artifact_bytes`): the mesh JSON exactly as `tessellate_isolated` returns
it for the row's keys. Nothing goes into a node's attrs and nothing into `SOLUS_OWNED_ATTR_KEYS`.

## `bench_run_twin_pins`

The twin a recorded run ran against, stored whole.

| Column       | Type                                                       | Notes                                                                 |
| ------------ | ---------------------------------------------------------- | --------------------------------------------------------------------- |
| `run_id`     | uuid PK, FK `graph_entities.id` on delete cascade          | a `bench_run` record                                                  |
| `project_id` | uuid not null, FK `projects.id` on delete cascade, indexed |                                                                       |
| `team_id`    | uuid not null, FK `teams.id` on delete cascade             |                                                                       |
| `pinned_by`  | uuid null, FK `users.id` on delete set null                | the run's recorder                                                    |
| `pin`        | jsonb not null                                             | `TwinOut.model_dump(mode="json")` with `pinned` True, at most 576 KiB |
| `puts`       | integer not null default 1                                 | replacements, at most 16 a run (`PIN_PUTS_PER_RUN`)                   |
| `updated_at` | timestamptz not null default now()                         |                                                                       |

A pin names its meshes by `mesh_id`; a re-sync never deletes a mesh row, so a past run keeps
pointing at the meshes it ran against.

## Tenancy

Every query on either table is filtered by `project_id` AND `team_id`, with bound parameters. Rows
are read only through the twin's routes, in the viewer's scope (a mesh only for a CAD node the
viewer may read; a pin filtered per viewer, bench-runs.md "What a viewer reads of a pin").

## When meshes go, bytes included

`livebench/twin/twin_mesh_purge.py`:

```text
  async def queue_twin_mesh_purge(session: AsyncSession, *, project_ids: Sequence[UUID] = (),
                                  source_id: UUID | None = None) -> int
  def bind_twin_mesh_store(store: ArtifactStore | None) -> None      # main.py at startup; the worker at startup
```

- **What goes, and when.** (a) **With the project** (and so with its team, and with an account
  deletion that deletes a team): `services/account_deletion.py:delete_projects_cascade` calls
  `queue_twin_mesh_purge(session, project_ids=project_ids)` first, before its bulk deletes. (b)
  **With the source**: `routers/sources.py:disconnect_source` calls it with `source_id=source.id`
  before `session.delete(source)`; the rows then cascade with the `Source` row, whether entities
  are retained (they become manual nodes no twin draws) or deleted. Nothing else deletes a mesh:
  not revocation (a revoked connection keeps the `Source` row, `DISCONNECTED`, so its meshes
  stay), not a re-sync.
- **How.** The function reads the `artifact_id`s of the matching rows (filtered by project, or by
  source and its project), deletes those `Artifact` rows and the mesh rows in the caller's
  transaction, and adds the artifact ids to `session.info["twin_mesh_purge"]`. An `after_commit`
  listener (registered once) pops the list and schedules one task that calls
  `store.delete(str(artifact_id))` for each, at most 1,024 ids a commit (more are logged as a
  count), each failure logged with the artifact id only, never raised; an `after_rollback` drops
  the list, so a rolled-back deletion deletes no byte. A session with no bound store logs the
  count and deletes no bytes.
- **The residual, stated.** A process that dies between the commit and the store deletes leaves
  bytes that no row names and no route can serve (every read goes through a mesh row); the
  artifact store has no listing to sweep them.

Pins go with their run (`run_id` cascades) and with the project.
