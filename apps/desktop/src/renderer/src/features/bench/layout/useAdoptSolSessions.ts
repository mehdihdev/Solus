/**
 * A session SOL started for this person joins the window model once (live-bench.md Appendix A).
 * Its id goes into `adopted` once the bench took it, so taking its item off later does not bring
 * it back; a session a full bench refused is tried again. A session started any other way, a
 * teammate's, or an ended one is never adopted.
 */
import { useEffect } from 'react'
import type { BenchSession } from '../../../lib/api/resources'
import { useBenchLayoutStore, type BenchItemInput } from './benchLayoutStore'

function adoptable(session: BenchSession, adopted: readonly string[]): boolean {
  if (session.mine !== true || session.started_via !== 'sol') return false
  return session.status !== 'ended' && !adopted.includes(session.id)
}

/** `parts` with a robot: that robot narrowed to the parts; without one: a part item per id. */
function pickedParts(rootId: string | null, partIds: readonly string[]): BenchItemInput[] {
  if (rootId === null) return partIds.map((id) => ({ id, kind: 'part' }))
  if (partIds.length === 0) return [{ id: rootId, kind: 'robot' }]
  return [{ id: rootId, kind: 'robot', part_ids: [...partIds] }]
}

/** The items a SOL-started session adds, from its subject; anything else is a `session` item. */
export function sessionAdoptionItems(session: BenchSession): BenchItemInput[] {
  const asSession: BenchItemInput[] = [{ id: session.id, kind: 'session' }]
  if (!session.subject) return asSession
  const { kind, root_id: rootId, part_ids: partIds } = session.subject
  if (kind === 'robot' && rootId) return [{ id: rootId, kind: 'robot' }]
  const partId = kind === 'part' ? (rootId ?? partIds[0]) : undefined
  if (partId) return [{ id: partId, kind: 'part' }]
  const picked = kind === 'parts' ? pickedParts(rootId, partIds) : []
  return picked.length > 0 ? picked : asSession
}

/** Mount once on the bench screen with the sessions it sees (null while unknown). */
export function useAdoptSolSessions(sessions: readonly BenchSession[] | null): void {
  const scope = useBenchLayoutStore((s) => s.scope)
  useEffect(() => {
    if (scope === null || sessions === null) return
    for (const session of sessions) {
      const store = useBenchLayoutStore.getState()
      if (!adoptable(session, store.model.adopted)) continue
      // A full bench refuses the add (`full` stays set, and the header says so): the session is
      // not marked, so it joins at a later read of the session list, once there is room.
      if (store.addItems(sessionAdoptionItems(session), 'sol')) store.markAdopted(session.id)
    }
  }, [scope, sessions])
}
