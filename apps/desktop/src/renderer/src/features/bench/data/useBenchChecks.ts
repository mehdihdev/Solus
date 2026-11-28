/**
 * The bench's checks (live-bench.md Appendix B): one `GET /bench/sessions/{id}/checks` per live
 * session the caller sees, re-read whenever the session list is read again (every 5 s), one
 * cycle at a time. The windows and the Data check window get the result as props: no window
 * reads checks itself, and nothing here judges a value.
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import type { BenchSession } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import { useWorkspaceSessionGeneration } from '../../graph/workspaceSession'
import { fetchSessionChecks, type PartCheck, type SessionChecks } from './benchChecksApi'

export interface BenchChecks {
  bySession: ReadonlyMap<string, SessionChecks>
  /** Each assessed part's check; a part two sessions carry keeps the first session's. */
  byPart: Map<string, PartCheck>
  /** True once any live session has been assessed. */
  assessed: boolean
  /** True when a live session the bench carries holds no checks because its latest read failed. */
  failed: boolean
}

interface Wanted {
  scope: string
  projectId: string | null
  sessionIds: readonly string[]
}

interface Held {
  scope: string
  bySession: ReadonlyMap<string, SessionChecks>
  /** The wanted sessions that hold no value and whose latest read failed. */
  failed: ReadonlySet<string>
}

interface Read {
  bySession: ReadonlyMap<string, SessionChecks>
  failed: ReadonlySet<string>
}

const NOTHING: ReadonlyMap<string, SessionChecks> = new Map()
const NONE_FAILED: ReadonlySet<string> = new Set()
const NOTHING_READ: Read = { bySession: NOTHING, failed: NONE_FAILED }

function liveSessionIds(sessions: readonly BenchSession[] | null): string[] {
  const live = (sessions ?? []).filter((session) => session.status !== 'ended')
  return [...new Set(live.map((session) => session.id))]
}

/** One read per session, in order; a read that fails is noted as failed. */
async function readAll(projectId: string, sessionIds: readonly string[]): Promise<Read> {
  const bySession = new Map<string, SessionChecks>()
  const failed = new Set<string>()
  for (const sessionId of sessionIds) {
    const checks = await fetchSessionChecks(projectId, sessionId).catch(() => null)
    if (checks) bySession.set(sessionId, checks)
    else failed.add(sessionId)
  }
  return { bySession, failed }
}

/** The wanted sessions only; a session whose read failed keeps its last value, and one with no
 * value is noted as failed. */
function merged(previous: Held | null, wanted: Wanted, read: Read): Held {
  const before = previous?.scope === wanted.scope ? previous.bySession : NOTHING
  const bySession = new Map<string, SessionChecks>()
  const failed = new Set<string>()
  for (const sessionId of wanted.sessionIds) {
    const checks = read.bySession.get(sessionId) ?? before.get(sessionId)
    if (checks) bySession.set(sessionId, checks)
    else if (read.failed.has(sessionId)) failed.add(sessionId)
  }
  return { scope: wanted.scope, bySession, failed }
}

function summarised(
  bySession: ReadonlyMap<string, SessionChecks>,
  failed: ReadonlySet<string>,
  benchKey: string | null
): BenchChecks {
  const byPart = new Map<string, PartCheck>()
  for (const checks of bySession.values()) {
    for (const part of checks.parts) if (!byPart.has(part.part_id)) byPart.set(part.part_id, part)
  }
  const assessed = [...bySession.values()].some((checks) => checks.assessed_at !== null)
  const speaksOf = benchKey === null ? null : new Set(benchKey.split('\n'))
  const benchFailed = [...failed].some((id) => speaksOf === null || speaksOf.has(id))
  return { bySession, byPart, assessed, failed: benchFailed }
}

/** `benchSessions`: the sessions the bench carries, the only ones whose failed read is `failed`
 * (absent: every live session). Every live session is read either way. */
export function useBenchChecks(
  projectId: string | null,
  sessions: readonly BenchSession[] | null,
  benchSessions?: readonly BenchSession[]
): BenchChecks {
  const benchKey = benchSessions ? benchSessions.map((session) => session.id).join('\n') : null
  const identity = useAuthStore((state) => `${state.status}:${state.user?.email ?? ''}`)
  const generation = useWorkspaceSessionGeneration()
  const scope = JSON.stringify([identity, projectId, generation])
  const [held, setHeld] = useState<Held | null>(null)
  const wanted = useRef<Wanted>({ scope, projectId, sessionIds: [] })
  const cycle = useRef({ busy: false, queued: false, mounted: true })

  useEffect(() => {
    const state = cycle.current
    state.mounted = true
    return () => {
      state.mounted = false
    }
  }, [])

  useEffect(() => {
    wanted.current = { scope, projectId, sessionIds: liveSessionIds(sessions) }
    const state = cycle.current
    const run = async (): Promise<void> => {
      state.busy = true
      try {
        do {
          state.queued = false
          const now = wanted.current
          const read = now.projectId ? await readAll(now.projectId, now.sessionIds) : NOTHING_READ
          // A cycle that outlived its account or project is thrown away.
          if (state.mounted && wanted.current.scope === now.scope)
            setHeld((previous) => merged(previous, now, read))
        } while (state.queued && state.mounted)
      } finally {
        state.busy = false
      }
    }
    if (state.busy) state.queued = true
    else void run()
  }, [projectId, sessions, scope])

  const current = held?.scope === scope ? held : null
  const bySession = current?.bySession ?? NOTHING
  const failed = current?.failed ?? NONE_FAILED
  return useMemo(() => summarised(bySession, failed, benchKey), [bySession, failed, benchKey])
}
