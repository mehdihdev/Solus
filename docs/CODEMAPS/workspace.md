# Workspace navigation

<!-- Updated: 2026-11-19 | SOLUSDEV-330 P2 focus and widgets rows; SOLUSDEV-262 incremental boundaries -->

Updated for SOLUSDEV-242 Phases 1–4. Authority: `docs/architecture/workspace-navigation.md`.

| Boundary            | Implementation                                                          | Responsibility                                                                                      |
| ------------------- | ----------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------- |
| Screen              | `features/graph/WorkspaceScreen.tsx`                                    | Graph, layout and shared focus integration                                                          |
| Snapshot            | `features/graph/useWorkspaceGraph.ts`                                   | Complete entities/relations; project version/TTL; auth isolation                                    |
| Navigator           | `features/graph/navigation/GraphNavigator.tsx`                          | Bounded cards, breadcrumbs, paging and cross-links                                                  |
| Type declaration    | `features/graph/navigation/nodeTypes.ts`                                | Registry declares containment children                                                              |
| Index               | `features/graph/navigation/graphIndex.ts`                               | Deterministic forest; cycles/multiple parents; projected links                                      |
| Geometry            | `features/graph/navigation/layout.ts`                                   | Visible-level positions and stable origin                                                           |
| Interaction         | `features/graph/navigation/useGraphNavigation.ts`                       | Wheel, zoom, paths and draft drag coordinates                                                       |
| Overview framing    | `features/graph/navigation/viewportFraming.ts`, `GraphZoomControls.tsx` | Fit/100% presentation; world coordinates remain intact                                              |
| Presentation groups | `features/graph/navigation/useGroupPositions.ts`                        | Local account/project group positions, never graph UUID writes                                      |
| Proposals           | `features/graph/navigation/GraphSuggestions.tsx`                        | Existing authorized proposals, floating evidence and explicit decisions                             |
| Persistence         | `features/graph/useWorkspaceLayout.ts`                                  | Captured-identity write queue, pruning, conflict retry                                              |
| Focus               | `features/workspace/focusStore.ts`, `useSharedFocus.ts`                 | Real entity selection and ancestry to the Workspace widgets view (the bench does not consume focus) |
| HTTP client         | `lib/api/workspace.ts`                                                  | Relation pagination and typed layout API                                                            |
| API                 | `routers/workspace_layout.py` → `services/workspace_layout.py`          | ProjectCtx, validation, locking, metadata event                                                     |
| Storage             | `models.WorkspaceLayout`                                                | Project FK, JSONB positions, optimistic version                                                     |

| `.solus` UI | `features/graph/useSolusNodes.tsx`, `SolusNodeContent.tsx`, `SolusComposer.tsx` | Real-node menus, inline editing, concrete deletion confirmation |
| `.solus` actions | `features/graph/solusActions.ts`, `workspaceFocus.ts` | Existing upload/SOL/text flows, guarded refresh and focus invalidation |
| `.solus` graph | `services/solus_graph.py` → `services/solus_config.py` | Project lock, six baseline nodes, entry identities, preserved artifact references |

Renderer paths are relative to `apps/desktop/src/renderer/src`; Python paths are
relative to `packages/api/src/solus_api`. Migration `a3f242b9c610` follows `2cd33377eeb0`.
Migration `b6f242d8e731` follows `a3f242b9c610` and backfills `.solus` containment.
Migration `c7f242e9a842` follows `b6f242d8e731` and wraps legacy Onshape graph roots locally.
No provider or sync dependency exists in the navigator. Physical robots follow in Phase 4.

| Service picker | `features/graph/WorkspaceAdd.tsx`, `ServiceAccountPanel.tsx` | Cached accounts/document choices and explicit listing refresh |
| Catalog | `features/graph/serviceCatalog.ts`, `useServiceCatalog.ts` | Coalesced I1 reads retained per signed-in identity |
| Attachment | `features/graph/serviceAttachments.ts`, `useServiceAttachments.ts` | Exact project/account binding, first job, zero-request reselection |
| Session boundary | `features/graph/workspaceSession.ts` | Permanent invalidation across intervening account/project switches |
| Live graph | `lib/api/projectEvents.ts`, `features/graph/useWorkspaceEvents.ts` | Authenticated SSE, scope validation, reconnect/catch-up |
| Document graph | `connectors/document_graph.py`, `connectors/onshape.py` | Stable document wrappers over preserved assembly/part trees |

| Physical Robot UI | `features/graph/robots/usePhysicalRobots.tsx`, `RobotNodeContent.tsx` | Manual creation, inline rename, confirmed removal |
| Robot session | `features/graph/robots/robotSession.ts` | Guarded versioned writes |
| Robot client | `lib/api/physicalRobots.ts`, `client.ts` | Typed narrow entity routes and If-Match version header |
| Robot service | `services/physical_robots.py`, `routers/entities.py` | A robot contains its parts directly, R2 creation hook, explicit ownership retention |
| Graph validator | `routers/projects.py`, `features/graph/graphCache.ts` | Graph modification timestamp catches manual renames |
| I1 | `routers/connections.py`, `services/connections.py`, `connectors/integration_cache.py` | Cache-only miss contract, exact account reuse, shared version payloads |
| Sync gates | `connectors/runtime.py`, `worker.py`, `httpcache.py` | Fail-closed probes, owned renewable flights and bounded accepted jobs |

| Brain graph | `features/graph/robots/RobotTopologyGraph.tsx` | Reviewed host/USB nesting, robot-scoped projections, robot as wired (`RobotWiredView`, `wiredLayout`), B5 badges (`cardBadge`), robot facts (`useRobotFacts`) |
| Local evidence | `hardware/topology_proposals.py` | Native single-file grants → read-only, digest-bound extraction review |
| Evidence parsers | `hardware/topology_evidence.py`, `hardware/topology_observations.py`; Live Bench `hardware/topology_extractors.py` | Bounded immutable firmware/config/onboard/schematic candidates |
| Widget roots | `features/graph/widgetRegistrationProjection.ts`, `useWidgetRegistrations.ts` | Real persisted roots, one-time legacy reconciliation, postcommit graph refresh |
| Bench screen | `features/bench/BenchScreen.tsx` and its folders `layout`, `data`, `windows`, `panels`, `header`, `addmenu`, `sessionsbar`, `actions`, `sol` | The bench of `docs/wireflows/live-bench.md` (SOLUSDEV-330 P2): part windows from one part-view read, sessions started from the add menu, SOL, or the Hardware page |
| Bench focus | `livebench/focus_scope.py` | Source-current robot/host reachability for a focused device read; bounded device batches |
| Widgets view | `features/workspace/widgets/WorkspaceWidgetsView.tsx`, `BenchCanvasHost.tsx` | The widget canvas as a view of its own, opened from the Live Bench card, with a Back button (moved from Live Bench in SOLUSDEV-330 P2) |
| Simulation anchor | `features/graph/simulationAnchor.ts` | The client-only Simulation node (SOLUSDEV-330 P9): `account:simulation:<projectId>`, type `simulation_anchor`, the `integration` sentinel domain, never in a focus path or the layout PUT; the one-shot select request |
| Simulation hook | `features/graph/useSimulationAnchor.ts` | The anchor merged into the Workspace snapshot, the one-shot select on mount, the panel's props |
| Simulation panel | `features/graph/sidebar/SimulationSidebar.tsx` | Simulators, scene files, simulation models with `Run`, the project's tests from `.solus` › Tests, `Run on Live Bench`; names as text, a hidden part as `a part you cannot see` |
| Simulation client | `features/graph/sidebar/simulationApi.ts` | Typed `GET …/bench/simulation` and its strict decoder, the stored-test decoder, a test's status words, part words |
| Sync section | `features/graph/sync/SyncSection.tsx`, `useSyncSection.ts`, `SYNC_COPY` | SOLUSDEV-330 P8b: a source-backed node's Sync section (status, change chip, `Sync this node`, the policy radio, the cost box, the owner line, Used by), in the CAD node panel and the generic rail; read on open and on `graph.changed`, never polled |
| Sync client | `features/graph/sync/syncApi.ts` | Typed sync routes (`docs/api/workspace.md` "Sync per node") and their strict decoders |
| Review panel | `features/graph/sync/ReviewPanel.tsx` | `Review changes`: a staged sync's Used-by changes first, `Apply` with no connector call, `Discard` |
| Badge feeder | `features/graph/sync/useSyncMarks.ts` | One marks read, again on `graph.changed`; feeds `sourceChanged` to `RobotTopologyGraph`'s `badgeFor` (the B5 slot) |

The completed wiring, firmware diff, CAD review, retained run and provisioned deployment
boundaries are mapped in [Hardware and Live Bench](livebench.md). Native source grants remain
separate from LOCAL workspace write capabilities; all hardware/file writes retain central review.
