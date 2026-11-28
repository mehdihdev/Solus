/**
 * What the shell hands to the bench (live-bench.md §7, §10; workspace.md "Show on Live Bench").
 * Each hand-off is taken from the shell store once, on mount and while the bench is mounted:
 * the "Show on Live Bench" queue is added without replacing anything (a `cad` request adds the
 * CAD node's twin alone), the menu item's request opens the add menu, and the finding a SOL citation asked
 * for is passed on to the findings list. The queue waits until the layout store is open on this
 * project, so a request never lands on another project's bench.
 */
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useShellStore } from '../../workspace/shellStore'
import type { BenchItemVia } from '../benchScreen.types'
import { useBenchLayoutStore, type BenchItemInput } from '../layout/benchLayoutStore'
import { benchOpenFor } from './useBenchAdd'

export interface BenchHandoffArgs {
  projectId: string | null
  /** `useBenchAdd().add`: puts the item on the bench and starts its connection. */
  add: (input: BenchItemInput, via: BenchItemVia) => unknown
  openAddMenu: () => void
  /** The findings list can be drawn: the live view, also with nothing on the bench. */
  listShown: boolean
}

export interface BenchHandoffs {
  /** The finding the findings list opens on (`BenchFindingsChip` `openOn`), else null. */
  findingId: string | null
  /** How many hand-offs were taken (`BenchFindingsChip` `openSeq`): the same finding handed over
   *  again is a new request, and opens the list again. */
  seq: number
}

interface HeldFinding {
  projectId: string | null
  id: string
  /** The findings list has been drawn with it (and its project has stayed open since). */
  drawn: boolean
}

/** Runs `take` now and whenever the shell store changes; returns the unsubscribe. */
function onShellChange(take: () => void): () => void {
  take()
  return useShellStore.subscribe(take)
}

function useShowOnBench(projectId: string | null, add: BenchHandoffArgs['add']): void {
  const latest = useRef(add)
  useLayoutEffect(() => {
    latest.current = add
  })
  const open = useBenchLayoutStore((state) => benchOpenFor(state.scope, projectId))
  useEffect(() => {
    if (!open) return
    return onShellChange(() => {
      for (const request of useShellStore.getState().takeBenchAdd()) {
        latest.current({ id: request.id, kind: request.kind }, 'show')
      }
    })
  }, [open])
}

function useAddMenuRequest(openAddMenu: () => void): void {
  const latest = useRef(openAddMenu)
  useLayoutEffect(() => {
    latest.current = openAddMenu
  })
  useEffect(
    () =>
      onShellChange(() => {
        if (useShellStore.getState().takeBenchAddMenu()) latest.current()
      }),
    []
  )
}

/**
 * The finding is held until the findings list has been drawn with it and is then no longer
 * drawn (a run view): the list coming back does not open on it again. Every hand-off taken is
 * counted, and the count only goes up, so a second click on the same citation is a new request.
 */
function useFindingHandoff(projectId: string | null, listShown: boolean): BenchHandoffs {
  const [held, setHeld] = useState<HeldFinding | null>(null)
  const [seq, setSeq] = useState(0)
  const project = useRef(projectId)
  useLayoutEffect(() => {
    project.current = projectId
  })
  useEffect(
    () =>
      onShellChange(() => {
        const id = useShellStore.getState().benchFinding
        if (id === null) return
        useShellStore.getState().clearBenchFinding()
        setHeld({ projectId: project.current, id, drawn: false })
        setSeq((count) => count + 1)
      }),
    []
  )
  const findingId = held !== null && held.projectId === projectId ? held.id : null
  // Adjusted while rendering (not in an effect): `drawn` follows the list, and a held finding
  // whose list was drawn and is no longer drawn is let go.
  if (held !== null) {
    const drawn = findingId !== null && (listShown || held.drawn)
    if (findingId !== null && !listShown && held.drawn) setHeld(null)
    else if (drawn !== held.drawn) setHeld({ ...held, drawn })
  }
  return { findingId, seq }
}

export function useBenchHandoffs(args: BenchHandoffArgs): BenchHandoffs {
  useShowOnBench(args.projectId, args.add)
  useAddMenuRequest(args.openAddMenu)
  return useFindingHandoff(args.projectId, args.listShown)
}
