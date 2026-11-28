/**
 * The bench's finding tags and the finding under the pointer (live-bench.md Appendix B). Tags are
 * display indexes of the current scope only: the screen calls `resetScope` when the project
 * changes, the bench becomes empty or a recording starts, and a change of account clears them here.
 * A recorded session's view numbers its own findings in a store of its own
 * (`createFindingFocusStore`, provided through `FindingFocusContext`), so the live tags never move.
 */
import { createContext, useContext } from 'react'
import { create, useStore, type StoreApi, type UseBoundStore } from 'zustand'
import { useAuthStore } from '../../../store/authStore'
import type { FindingTagName, TaggedFinding } from '../benchScreen.types'
import { assignFindingTags } from './findingTags'

export interface BenchFindingFocusState {
  tags: ReadonlyMap<string, FindingTagName>
  /** The finding whose tags are lit, else null. */
  hovered: string | null
  /** The last tag jump asked from outside the bench (SOL's finding chip); the bench does it when
   *  `seq` changes, so a second click on the same tag jumps again. */
  jump: { id: string; seq: number } | null
  /** The finding the bench last jumped to: a tag strip that would hide its tag shows it. */
  focused: string | null
  setFindings: (findings: readonly TaggedFinding[]) => void
  resetScope: () => void
  hover: (id: string | null) => void
  requestJump: (id: string) => void
  focus: (id: string) => void
}

const EMPTY_TAGS: ReadonlyMap<string, FindingTagName> = new Map()

/** A focus store of its own: the live bench's below, or a recorded session's (spec 1.16, V2). */
export function createFindingFocusStore(): UseBoundStore<StoreApi<BenchFindingFocusState>> {
  return create<BenchFindingFocusState>()((set) => ({
    tags: EMPTY_TAGS,
    hovered: null,
    jump: null,
    focused: null,
    setFindings: (findings) =>
      set((state) => {
        const tags = assignFindingTags(findings, state.tags)
        return tags.size === state.tags.size ? state : { tags }
      }),
    resetScope: () => set({ tags: EMPTY_TAGS, hovered: null, jump: null, focused: null }),
    hover: (id) => set({ hovered: id }),
    requestJump: (id) => set((state) => ({ jump: { id, seq: (state.jump?.seq ?? 0) + 1 } })),
    focus: (id) => set({ focused: id })
  }))
}

/** The live bench's store: the screen, the header and SOL read it; the auth reset clears it. */
export const useBenchFindingFocusStore = createFindingFocusStore()

/** The store a subtree's tags read; the live one with no provider. */
export const FindingFocusContext = createContext(useBenchFindingFocusStore)

/** A read of the nearest `FindingFocusContext`'s store. */
export function useFindingFocus<T>(selector: (state: BenchFindingFocusState) => T): T {
  return useStore(useContext(FindingFocusContext), selector)
}

/** A selector: the tag of one finding in this scope, else null. */
export const tagOf =
  (id: string) =>
  (state: Pick<BenchFindingFocusState, 'tags'>): FindingTagName | null =>
    state.tags.get(id) ?? null

// A sign-out or an account switch on a shared machine leaves no tag of the previous person's.
useAuthStore.subscribe((state, prev) => {
  if (state.status === prev.status && state.user?.email === prev.user?.email) return
  useBenchFindingFocusStore.getState().resetScope()
})
