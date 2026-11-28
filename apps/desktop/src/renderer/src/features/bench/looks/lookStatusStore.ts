/**
 * The looks of the bench's sessions by camera part (SOLUSDEV-330 P7, spec 1.17; live-bench.md
 * §6, "The SOL is watching chip", Appendix C). Fed from the session list the bench already reads
 * every 5 s (`useFeedLookStatus` in `BenchScreen`), so the chip adds no poll. A session whose
 * `looks` or `model_calls` do not decode is skipped, logged nowhere. Each list makes a new map.
 */
import { useEffect } from 'react'
import { create, type StoreApi, type UseBoundStore } from 'zustand'
import type { BenchSession } from '../../../lib/api/resources'
import { decodeModelCalls, decodeSessionLooks, type SessionLooks } from '../data/benchLooks'

export interface CameraLooks {
  looks: SessionLooks
  /** The session's model calls, every kind summed. */
  calls: number
}

export interface LookStatusState {
  byCamera: ReadonlyMap<string, CameraLooks>
  setFrom(sessions: readonly BenchSession[] | null): void
}

const NO_CAMERAS: ReadonlyMap<string, CameraLooks> = new Map()

/** A session's looks with its calls summed; null when it carries none or they do not decode. */
function lookStatusDecoded(session: BenchSession): CameraLooks | null {
  try {
    const looks = decodeSessionLooks(session.looks)
    if (looks === null) return null
    const calls = Object.values(decodeModelCalls(session.model_calls))
    return { looks, calls: calls.reduce((sum, n) => sum + n, 0) }
  } catch {
    return null
  }
}

/** The camera a look reads, else the one a watch reads, else every camera of the subject. */
function lookStatusCameras(session: BenchSession, looks: SessionLooks): readonly string[] {
  const named = looks.inFlight ?? looks.watching
  return named === null ? (session.subject?.part_ids ?? []) : [named]
}

function lookStatusMap(sessions: readonly BenchSession[] | null): ReadonlyMap<string, CameraLooks> {
  const entries = (sessions ?? []).flatMap((session) => {
    const status = lookStatusDecoded(session)
    if (status === null) return []
    return lookStatusCameras(session, status.looks).map((id) => [id, status] as const)
  })
  // The first session that names a camera wins (a Map keeps the last of a repeated key).
  return new Map([...entries].reverse())
}

export const useLookStatusStore: UseBoundStore<StoreApi<LookStatusState>> =
  create<LookStatusState>()((set) => ({
    byCamera: NO_CAMERAS,
    setFrom: (sessions) => set({ byCamera: lookStatusMap(sessions) })
  }))

/** Feeds the store from each new session list; the map empties when the screen unmounts. */
export function useFeedLookStatus(sessions: readonly BenchSession[] | null): void {
  useEffect(() => {
    useLookStatusStore.getState().setFrom(sessions)
  }, [sessions])
  useEffect(() => () => useLookStatusStore.getState().setFrom(null), [])
}

/** The looks of the session that reads this camera part; null when no session names it. */
export function useCameraLooks(partId: string): CameraLooks | null {
  return useLookStatusStore((state) => state.byCamera.get(partId) ?? null)
}
