/**
 * The bench's part views (live-bench.md Appendix B): one `GET /bench/part-views` read with no
 * `root_id`, shared by the add menu, the picker and the windows. It is read again when the
 * session signature changes and when the screen calls `refetch()` (after an add, a take-off, a
 * recording stop and the end of a SOL turn on the bench). It does not follow the findings
 * revision: part views hold no findings.
 */
import { useCallback, useEffect, useState } from 'react'
import type { BenchSession } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import {
  useWorkspaceSessionGeneration,
  workspaceSessionGeneration
} from '../../graph/workspaceSession'
import { useWorkspaceFetchEnabled } from '../../workspace/workspaceOnline'
import type { PartView } from '../benchScreen.types'
import { fetchPartViews } from './benchPartViewsApi'

export interface BenchPartViews {
  /** The last rows read in this scope; empty until the first read answers. */
  views: PartView[]
  /** False: more rows matched than the route returns. */
  complete: boolean
  /** True once a read of this scope has answered. */
  loaded: boolean
  /** True when the newest read failed; the last rows are kept. */
  failed: boolean
  refetch: () => void
}

interface Held {
  scope: string
  views: PartView[]
  complete: boolean
  loaded: boolean
  failed: boolean
}

const NO_VIEWS: PartView[] = []

/** What a part's status depends on in the session list: ids, status and resolved parts. */
export function partViewsSignature(sessions: readonly BenchSession[] | null): string {
  const rows = (sessions ?? []).map(
    (session) => [session.id, session.status, [...(session.part_ids ?? [])].sort()] as const
  )
  return JSON.stringify(rows.sort((a, b) => a[0].localeCompare(b[0])))
}

type Shown = Omit<BenchPartViews, 'refetch'>
const NOTHING_READ: Shown = { views: NO_VIEWS, complete: true, loaded: false, failed: false }

function failedRead(previous: Held | null, scope: string): Held {
  if (previous?.scope === scope) return { ...previous, failed: true }
  return { ...NOTHING_READ, scope, failed: true }
}

/** What this scope has read; nothing of another account, project or a gated workspace. */
function shownIn(held: Held | null, scope: string, on: boolean): Shown {
  if (!on || held?.scope !== scope) return NOTHING_READ
  const { views, complete, loaded, failed } = held
  return { views, complete, loaded, failed }
}

export function useBenchPartViews(projectId: string | null, signature: string): BenchPartViews {
  const fetchEnabled = useWorkspaceFetchEnabled()
  const identity = useAuthStore((state) => `${state.status}:${state.user?.email ?? ''}`)
  const generation = useWorkspaceSessionGeneration()
  const scope = JSON.stringify([identity, projectId, generation])
  const on = fetchEnabled && projectId !== null
  const [held, setHeld] = useState<Held | null>(null)
  const [request, setRequest] = useState(0)
  const refetch = useCallback(() => setRequest((count) => count + 1), [])

  useEffect(() => {
    if (!on || !projectId) return
    let live = true
    // A read that a newer read, another account or another project outlived is thrown away.
    const current = (): boolean => live && workspaceSessionGeneration() === generation
    fetchPartViews(projectId)
      .then((read) => {
        if (!current()) return
        setHeld({ scope, views: read.parts, complete: read.complete, loaded: true, failed: false })
      })
      .catch(() => {
        if (current()) setHeld((previous) => failedRead(previous, scope))
      })
    return () => {
      live = false
    }
  }, [projectId, on, scope, generation, signature, request])

  return { ...shownIn(held, scope, on), refetch }
}
