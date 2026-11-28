// The Workspace's side of the Simulation anchor (SOLUSDEV-330 P9, spec 1.12). The Workspace
// appends the anchor to its drawn graph (`withSimulationAnchor` around the merged snapshot) and
// keeps `liveEntityIds` the real snapshot's, so the anchor is drawn and never saved; this hook
// serves the one-shot select on mount, and `simulationPanel` builds the panel's props from what
// the Workspace already holds (its `.solus` sections and its scoped snapshot).
import { useEffect } from 'react'
import type { Entity, SolusEntry } from '../../lib/api/resources'
import type { NamesStatus, SimulationSidebarProps } from './sidebar/SimulationSidebar'
import { simulationAnchorId, takeSimulationNodeRequest } from './simulationAnchor'
import type { SolusStatus } from './useSolusConfig'
import type { GraphSummary } from './useWorkspaceGraph'

/** A pending `requestSimulationNode` selects the anchor once this Workspace has a project. */
export function useSimulationAnchor(
  projectId: string | null,
  select: (anchorId: string) => void
): void {
  useEffect(() => {
    if (projectId && takeSimulationNodeRequest()) select(simulationAnchorId(projectId))
  }, [projectId, select])
}

interface PanelSources {
  state: { status: SolusStatus; sections: { tests: readonly SolusEntry[] } }
}

/** The real snapshot's read state: the names in it are read only once it answered in full. */
interface SnapshotRead {
  status: GraphSummary['status']
  entities: readonly Entity[] | null
}

function namesStatusOf(snapshot: SnapshotRead): NamesStatus {
  if (snapshot.status === 'loading') return 'loading'
  return snapshot.status === 'ready' && snapshot.entities !== null ? 'ready' : 'unread'
}

/** The panel's props: the project's tests from `.solus` › Tests (no route of its own) and whether
 *  they are read, the drawn snapshot for part names and whether the real one is read, and the
 *  shell's Live Bench opener. None without a project. */
export function simulationPanel(
  projectId: string | null,
  nodes: PanelSources,
  graph: { entities: readonly Entity[] },
  snapshot: SnapshotRead,
  callbacks: { onOpenBench?: () => void }
): SimulationSidebarProps | undefined {
  if (!projectId) return undefined
  return {
    projectId,
    tests: nodes.state.sections.tests,
    testsStatus: nodes.state.status,
    entities: graph.entities,
    namesStatus: namesStatusOf(snapshot),
    onOpenBench: callbacks.onOpenBench
  }
}
