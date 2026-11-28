// SOLUSDEV-330 P5b round 2, R5 (live pass 6 D15; decision 35; live-bench.md §3): the bench's last
// good session list and the time it was read, kept when the bench screen unmounts, so a return to
// the page starts from it. Scoped as the camera host's feed is (the workspace session generation,
// the project, the account); it holds one list at most. The bench's read writes it; off the page,
// the away watch's good reads refresh it and its refusals drop it. Another project, another
// account and a sign-out drop it at once. Memory only.
import { create } from 'zustand'
import type { BenchSession } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { workspaceSessionGeneration } from '../../graph/workspaceSession'

export interface BenchListScope {
  /** `workspaceSessionGeneration()` when read. */
  generation: number
  projectId: string
  email: string | null
}

export interface KeptBenchList {
  scope: BenchListScope
  sessions: BenchSession[]
  /** When the list answered (this machine's clock, ms). */
  readAt: number
}

interface BenchSessionListState {
  kept: KeptBenchList | null
  /** Keeps this list as it is; a scope of an older generation is ignored. */
  keep: (scope: BenchListScope, sessions: BenchSession[], readAt: number) => void
  /** Keeps a good answer, an ended session listed only if the kept list of its scope showed it. */
  keepAnswer: (scope: BenchListScope, sessions: readonly BenchSession[], readAt: number) => void
  drop: () => void
}

export const sameListScope = (a: BenchListScope, b: BenchListScope): boolean =>
  a.generation === b.generation && a.projectId === b.projectId && a.email === b.email

/** A good answer after `before`: an ended session is listed only if `before` showed it. */
export function listedAfter(
  before: readonly BenchSession[],
  sessions: readonly BenchSession[]
): BenchSession[] {
  return sessions.filter(
    (session) => session.status !== 'ended' || before.some((item) => item.id === session.id)
  )
}

export const useBenchSessionListStore = create<BenchSessionListState>()((set) => ({
  kept: null,
  keep: (scope, sessions, readAt) => {
    if (scope.generation !== workspaceSessionGeneration()) return
    set({ kept: { scope, sessions, readAt } })
  },
  keepAnswer: (scope, sessions, readAt) =>
    useBenchSessionListStore
      .getState()
      .keep(scope, listedAfter(keptBenchList(scope)?.sessions ?? [], sessions), readAt),
  drop: () => set({ kept: null })
}))

/** The kept list of this scope, in the current generation; else null. */
export function keptBenchList(scope: BenchListScope): KeptBenchList | null {
  const { kept } = useBenchSessionListStore.getState()
  if (kept === null || scope.generation !== workspaceSessionGeneration()) return null
  return sameListScope(kept.scope, scope) ? kept : null
}

const dropKept = (): void => useBenchSessionListStore.getState().drop()

// The same boundaries as the workspace session generation: what another account, a sign-out or
// another project may not see is not held in memory either.
useAuthStore.subscribe((next, previous) => {
  if (next.status !== previous.status || next.user?.email !== previous.user?.email) dropKept()
})
useWorkspaceStore.subscribe((next, previous) => {
  if (next.project?.id !== previous.project?.id) dropKept()
})
