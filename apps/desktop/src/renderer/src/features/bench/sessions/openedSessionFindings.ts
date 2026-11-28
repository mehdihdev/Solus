/**
 * The findings count of the opened session (spec 1.15 V9; live-bench.md §11a), for the header's
 * chip. The session view reads the run detail once and says its visible findings' count here, by
 * run id; the header reads it, so the header makes no read of its own. A count lives only while
 * its view is mounted: the view forgets it when it goes, so no other person or later sign-in sees
 * a count read for someone else.
 */
import { create } from 'zustand'

export interface OpenedSessionFindingsState {
  counts: ReadonlyMap<string, number>
  countOf: (runId: string) => number | undefined
  say: (runId: string, count: number) => void
  forget: (runId: string) => void
}

export const useOpenedSessionFindings = create<OpenedSessionFindingsState>((set, get) => ({
  counts: new Map(),
  countOf: (runId) => get().counts.get(runId),
  say: (runId, count) => set((state) => ({ counts: new Map(state.counts).set(runId, count) })),
  forget: (runId) =>
    set((state) => ({
      counts: new Map([...state.counts].filter(([id]) => id !== runId))
    }))
}))
