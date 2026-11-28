// Session discovery is scoped to account/project and independent of selected focus. The bench
// reads it through `useBenchSessionRead`, which keeps its last good list through a failure that
// can pass, marked stale (live-bench.md §3, decision 35), and through a leave of the page: the
// list is kept in `benchSessionListStore` and a mount in the same scope starts from it (round 2,
// R5). The Workspace widget reads `useActiveBenchSessions`, the newest answer only.
import { useEffect, useMemo, useRef, useState, type Dispatch, type SetStateAction } from 'react'
import { listBenchSessions, type BenchSession } from '../../lib/api/resources'
import { ApiError } from '../../lib/api/envelope.types'
import {
  useWorkspaceSessionGeneration,
  workspaceSessionGeneration
} from '../graph/workspaceSession'
import { useAuthStore } from '../../store/authStore'
import { useWorkspaceFetchEnabled } from '../workspace/workspaceOnline'
import {
  keptBenchList,
  listedAfter,
  useBenchSessionListStore,
  type BenchListScope
} from './data/benchSessionListStore'

export const ACTIVE_SESSIONS_POLL_MS = 5_000
/** No good read for this long marks the list stale, and a read in flight this long is not
 *  waited for: the next poll starts a new one. */
export const SESSION_LIST_STALE_AFTER_MS = 2 * ACTIVE_SESSIONS_POLL_MS

export interface BenchSessionRead {
  /** The newest list that answered; null before the first answer and after a refusal. */
  sessions: BenchSession[] | null
  /** When that list answered (this machine's clock, ms); null with no list. */
  readAt: number | null
  /** The newest read failed (the list above is older than it). */
  failed: boolean
  /** `sessions` is shown but is not the newest truth: the newest read failed, or none answered in time. */
  stale: boolean
  /** A good read answered in this mount, and no refusal came after it. False while `sessions` is
   *  the list kept from an earlier mount (`benchSessionListStore`): shown, not known now (round 3,
   *  R6 ruling 1). */
  readHere: boolean
}

interface Held {
  scope: string
  sessions: BenchSession[] | null
  readAt: number | null
  failed: boolean
  /** The newest read was refused for good (a failure that cannot pass): false with no failure,
   *  with a failure that can pass, and after a good answer (round 4, R8 ruling 1). */
  refused: boolean
  /** Since when a good read is awaited: `readAt`, or for a kept list the mount that took it (a
   *  return does not read stale while its first read is simply in flight). */
  since: number | null
  /** No read answered within SESSION_LIST_STALE_AFTER_MS of `since`. */
  overdue: boolean
  /** `sessions` is a good answer of this mount (not the kept list it started from). */
  answered: boolean
}

const heldNothing = (scope: string): Held => ({
  scope,
  sessions: null,
  readAt: null,
  failed: false,
  refused: false,
  since: null,
  overdue: false,
  answered: false
})

/** The kept list of this scope, taken now; null with none. */
function heldKept(scope: string, listScope: BenchListScope | null): Held | null {
  const kept = listScope === null ? null : keptBenchList(listScope)
  if (kept === null) return null
  const { sessions, readAt } = kept
  const since = Date.now()
  return {
    scope,
    sessions,
    readAt,
    failed: false,
    refused: false,
    since,
    overdue: false,
    answered: false
  }
}
const READ_NOTHING: BenchSessionRead = {
  sessions: null,
  readAt: null,
  failed: false,
  stale: false,
  readHere: false
}

const HTTP_CLIENT_ERROR = 400
const HTTP_SERVER_ERROR = 500
/** Client errors that pass by themselves: a timeout and a rate limit. */
const PASSING_CLIENT_ERRORS: ReadonlySet<number> = new Set([408, 429])

/** A failure that can pass (network, timeout, rate limit, 5xx) keeps the last list. Any other
 *  refusal (401, 403, 404, ...) does not: what the server no longer allows is not kept on screen. */
function keepsThroughFailure(error: unknown): boolean {
  if (!(error instanceof ApiError)) return true
  const { status } = error
  return (
    status < HTTP_CLIENT_ERROR || status >= HTTP_SERVER_ERROR || PASSING_CLIENT_ERRORS.has(status)
  )
}

/** A good answer: an ended session is listed only if this scope's last list showed it. */
function answeredRead(previous: Held, scope: string, sessions: BenchSession[], now: number): Held {
  const before = previous.scope === scope ? (previous.sessions ?? []) : []
  return {
    scope,
    sessions: listedAfter(before, sessions),
    readAt: now,
    failed: false,
    refused: false,
    since: now,
    overdue: false,
    answered: true
  }
}

/** A failed read: the same list (the same array) when the failure can pass, else nothing. Only a
 *  failure that cannot pass is a refusal, also on a mount that holds no list of this scope. */
function failedRead(previous: Held, scope: string, error: unknown): Held {
  const refused = !keepsThroughFailure(error)
  if (previous.scope === scope && !refused) return { ...previous, failed: true, refused }
  return { ...heldNothing(scope), failed: true, refused }
}

type SetHeld = Dispatch<SetStateAction<Held>>

/** No good read within SESSION_LIST_STALE_AFTER_MS of `since` marks the list overdue. */
function useOverdue(scope: string, since: number | null, setHeld: SetHeld): void {
  useEffect(() => {
    if (since === null) return
    const timer = setTimeout(
      () =>
        setHeld((previous) =>
          previous.scope === scope && previous.since === since
            ? { ...previous, overdue: true }
            : previous
        ),
      Math.max(0, since + SESSION_LIST_STALE_AFTER_MS - Date.now())
    )
    return () => clearTimeout(timer)
  }, [scope, since, setHeld])
}

/** What the mirror of one mount wrote last: the answer it kept, and whether it dropped. */
interface Mirrored {
  readAt: number | null
  refused: boolean
}

type Answer = { sessions: BenchSession[]; readAt: number }

/** A good answer of this mount not kept yet, and not older than what the store holds. */
function newerAnswer(held: Held, last: Mirrored, keptAt: number | null): held is Held & Answer {
  if (!held.answered || held.sessions === null || held.readAt === null) return false
  return held.readAt !== last.readAt && (keptAt === null || keptAt <= held.readAt)
}

/**
 * The bench's own newer answers go to the store, and its move into a refusal for good drops the
 * store (round 3, R6 ruling 3; `held.refused`, round 4, R8 ruling 1). It never re-keeps the list it started from, never writes an older
 * list over a newer one (the away watch's), and a flip to overdue or to a failure that can pass
 * writes nothing.
 */
function useKeptListMirror(held: Held, scope: string, listScope: BenchListScope | null): void {
  const last = useRef<Mirrored>({ readAt: null, refused: false })
  useEffect(() => {
    if (listScope === null || held.scope !== scope) return
    const store = useBenchSessionListStore.getState()
    const { refused } = held
    const before = last.current
    if (newerAnswer(held, before, keptBenchList(listScope)?.readAt ?? null))
      store.keep(listScope, held.sessions, held.readAt)
    else if (refused && !before.refused) store.drop()
    last.current = { readAt: held.answered ? held.readAt : before.readAt, refused }
  }, [held, scope, listScope])
}

/** The bench's read of the session list: its last good list, kept and marked stale. */
export function useBenchSessionRead(projectId: string | null, enabled: boolean): BenchSessionRead {
  return useSessionRead(projectId, enabled, true)
}

interface ListPoll {
  /** Null, or the read switched off: nothing is read. */
  projectId: string | null
  on: boolean
  scope: string
  generation: number
  listScope: BenchListScope | null
  setHeld: SetHeld
}

/** Reads the list at once and every poll while on. */
function useListPoll({ projectId, on, scope, generation, listScope, setHeld }: ListPoll): void {
  useEffect(() => {
    if (!on || !projectId) {
      // Switching the read off drops the kept list, as it drops the shown one.
      if (listScope !== null) useBenchSessionListStore.getState().drop()
      return
    }
    // A mount in the scope of the kept list (a StrictMode remount too) starts from it.
    setHeld((previous) =>
      previous.scope === scope ? previous : (heldKept(scope, listScope) ?? previous)
    )
    let live = true
    let latest = 0
    let issuedAt: number | null = null
    // Each read can be given up: a new read aborts the one before it, and so does the cleanup.
    // An aborted read is neither a failure nor an answer.
    let reading = new AbortController()
    const current = (id: number): boolean =>
      live && id === latest && workspaceSessionGeneration() === generation
    const load = async (): Promise<void> => {
      if (issuedAt !== null && Date.now() - issuedAt < SESSION_LIST_STALE_AFTER_MS) return
      reading.abort()
      reading = new AbortController()
      const { signal } = reading
      latest += 1
      const id = latest
      issuedAt = Date.now()
      try {
        const sessions = await listBenchSessions(projectId, { signal })
        if (current(id)) setHeld((previous) => answeredRead(previous, scope, sessions, Date.now()))
      } catch (error) {
        if (current(id) && !signal.aborted) {
          setHeld((previous) => failedRead(previous, scope, error))
        }
      } finally {
        if (id === latest) issuedAt = null
      }
    }
    void load()
    const timer = setInterval(() => void load(), ACTIVE_SESSIONS_POLL_MS)
    return () => {
      live = false
      reading.abort()
      clearInterval(timer)
      // Switching the read off, or another scope, drops the list.
      setHeld(heldNothing(''))
    }
  }, [projectId, on, scope, generation, listScope, setHeld])
}

/** The read itself; `keepsList`: the list outlives the mount (`benchSessionListStore`). */
function useSessionRead(
  projectId: string | null,
  enabled: boolean,
  keepsList: boolean
): BenchSessionRead {
  const fetchEnabled = useWorkspaceFetchEnabled()
  const identity = useAuthStore((state) => `${state.status}:${state.user?.email ?? ''}`)
  const email = useAuthStore((state) => state.user?.email ?? null)
  const generation = useWorkspaceSessionGeneration()
  const scope = JSON.stringify([identity, projectId, generation])
  const listScope = useMemo(
    () => (keepsList && projectId !== null ? { generation, projectId, email } : null),
    [keepsList, generation, projectId, email]
  )
  const on = fetchEnabled && enabled && projectId !== null
  const [held, setHeld] = useState<Held>(() => heldKept(scope, listScope) ?? heldNothing(''))
  useListPoll({ projectId, on, scope, generation, listScope, setHeld })
  useKeptListMirror(held, scope, listScope)
  const shown = on && held.scope === scope ? held : null
  useOverdue(scope, shown?.since ?? null, setHeld)

  return useMemo(
    () =>
      shown === null
        ? READ_NOTHING
        : {
            sessions: shown.sessions,
            readAt: shown.readAt,
            failed: shown.failed,
            stale: shown.sessions !== null && (shown.failed || shown.overdue),
            readHere: shown.answered
          },
    [shown]
  )
}

/** The newest answer of the session list, null on any failure (the Workspace widget's read). */
export function useActiveBenchSessions(
  projectId: string | null,
  enabled: boolean
): BenchSession[] | null {
  const read = useSessionRead(projectId, enabled, false)
  return read.failed ? null : read.sessions
}

/** Include observed devices from sessions that disconnected while this view was open. */
export function activeDeviceIds(sessions: readonly BenchSession[] | null): string[] {
  return [...new Set((sessions ?? []).flatMap((session) => session.device_ids))]
}
