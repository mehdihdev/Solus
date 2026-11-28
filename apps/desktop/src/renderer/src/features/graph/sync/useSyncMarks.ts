// The canvas badge feeder (SOLUSDEV-330 P8-34, spec 1.22 "sync-marks"; docs/wireflows/workspace.md
// "The canvas badge feeder"). One read of `GET /sources/sync-marks` when the Workspace opens and
// again on a `graph.changed` frame (a mark is announced by one of zero counts), never polled. It
// answers the entities in a marked unit: the canvas cards' `source changed` badge and the Live
// Bench twin's badge. The renderer's frame decoder carries no source id, so it re-reads on every
// such frame of the project (A12 (4)), through the live key `useWorkspaceEvents` bumps for it.
import { useEffect, useState } from 'react'
import { useLiveRevisionSum } from '../../live/useLiveRefetch'
import { findingsLiveKey } from '../useFindings'
import { getSyncMarks, type SyncMarks } from './syncApi'

interface Held {
  projectId: string
  ids: ReadonlySet<string>
}

const NONE: ReadonlySet<string> = new Set()

/** The marked entities. The server lists no `nothing` unit; an answer whose every unit is
 *  `nothing` is read as marking nothing all the same (a `nothing` unit has no badge). */
function markedIds(marks: SyncMarks): ReadonlySet<string> {
  if (!marks.units.some((unit) => unit.policy !== 'nothing')) return NONE
  return new Set(marks.entity_ids)
}

const sameIds = (a: ReadonlySet<string>, b: ReadonlySet<string>): boolean =>
  a.size === b.size && [...a].every((id) => b.has(id))

/** The next held marks: the same object when nothing changed, so no card draws again. */
function nextHeld(previous: Held | null, projectId: string, ids: ReadonlySet<string>): Held {
  if (previous?.projectId === projectId && sameIds(previous.ids, ids)) return previous
  return { projectId, ids }
}

export function useSyncMarks(projectId: string | null): ReadonlySet<string> {
  // `graph.changed` bumps this key (`useWorkspaceEvents.dispatchFrame`); no new frame type.
  const revision = useLiveRevisionSum([projectId ? findingsLiveKey(projectId) : null])
  const [held, setHeld] = useState<Held | null>(null)

  useEffect(() => {
    if (!projectId) return
    let current = true
    getSyncMarks(projectId).then(
      (marks) => {
        if (current) setHeld((previous) => nextHeld(previous, projectId, markedIds(marks)))
      },
      // A refused read (or one the decoder refused) keeps the last good marks.
      () => undefined
    )
    return () => {
      current = false
    }
  }, [projectId, revision])

  return held !== null && held.projectId === projectId ? held.ids : NONE
}
