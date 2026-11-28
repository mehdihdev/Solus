/**
 * The run view (live-bench.md §11a, §12 states 7 and 8): what the bench column shows in place of
 * the grid while a recorded session is open: the session view of that run. `BenchBody` mounts it
 * as `<BenchRunView key={ui.run.id} ...>`, so another session starts a fresh view (playhead, open
 * rows, tags). The server picks the session a write-up compares with, so no list of runs is taken.
 */
import type { JSX } from 'react'
import type { RunSummary } from '../runs/runsApi'
import { RecordedSessionView } from '../sessions/RecordedSessionView'

export interface BenchRunViewProps {
  projectId: string
  run: RunSummary
  /** A part's group in the timeline (the part view's sub-assembly); absent: one group. */
  groupOf?: (partId: string) => string | null
}

export function BenchRunView({ projectId, run, groupOf }: BenchRunViewProps): JSX.Element {
  return <RecordedSessionView projectId={projectId} run={run} groupOf={groupOf} />
}
