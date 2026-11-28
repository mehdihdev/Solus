/**
 * What this screen started and stopped, laid over the session list (live-bench.md §7 to §9). The
 * list is read every five seconds only, so by itself it is up to that old: a session that has just
 * started is missing from it, one an add attached to still shows its old parts, and one that was
 * just stopped still reads active. Add, take-off and Record decide from the merged list. An entry
 * goes once the list shows the same, and after two reads whatever the list shows: the list is the
 * truth, the overlay only bridges the gap. Nothing here starts or stops anything.
 *
 * While the list is stale (its newest read failed, or none answered in time: decision 35) the
 * last good list is still shown under the entries, and the entries neither settle against it nor
 * by time: a start's answer is newer than that list. The first good read settles them as usual.
 * `known` is what is known now: the shown list when fresh, the entries over nothing when stale or
 * when the list is the one kept from an earlier visit, not read in this mount yet.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { BenchSession } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import { ACTIVE_SESSIONS_POLL_MS } from '../useActiveBenchSessions'

/** How long an entry may stand against the list: two reads of it. */
const OVERLAY_GRACE_MS = 2 * ACTIVE_SESSIONS_POLL_MS
/** The timer that settles an entry by time fires this long after its grace ended. */
const SETTLE_MARGIN_MS = 50

interface StartedEntry {
  /** The session as its start answered. */
  session: BenchSession
  /** When it was noted, on this machine's clock. */
  at: number
}

interface StoppedEntry {
  id: string
  at: number
}

export interface SessionOverlayEntries {
  started: readonly StartedEntry[]
  stopped: readonly StoppedEntry[]
}

export interface BenchSessionOverlay {
  /** What the screen shows: the last good list (fresh or stale) with this screen's starts and
   *  stops laid over it (null while unknown). */
  sessions: BenchSession[] | null
  /** What is known now: as `sessions` while the list is fresh; while it is stale or not read in
   *  this mount yet, only this screen's own entries laid over nothing. */
  known: BenchSession[] | null
  /** The list itself was read in this mount and is fresh (the poll's own list is not null, and
   *  not stale). `sessions` can be non-null while this is false: a stale list, a list kept from an
   *  earlier visit, or a start laid over an unread list. */
  read: boolean
  /** A start answered with this session: opened, or attached to and widened. */
  noteStarted: (session: BenchSession) => void
  /** A stop of this session succeeded. */
  noteStopped: (sessionId: string) => void
}

interface Held {
  scope: string
  entries: SessionOverlayEntries
}

const NOTHING: SessionOverlayEntries = { started: [], stopped: [] }

/** What a session carries, as its subject states it: the root and the picked parts. */
const subjectKey = (session: BenchSession): string =>
  JSON.stringify([session.subject?.root_id ?? null, [...(session.subject?.part_ids ?? [])].sort()])

/**
 * The list with the entries laid over it. A session the list says has ended stays ended. A
 * stopped one reads ended. A started one the list shows keeps what the list read (status, link,
 * resolved parts, recording) and takes the subject of the start answer; one the list does not
 * show yet is added as the start answered. Pure.
 */
export function overlaidSessions(
  polled: BenchSession[] | null,
  entries: SessionOverlayEntries
): BenchSession[] | null {
  if (entries.started.length === 0 && entries.stopped.length === 0) return polled
  const ended = new Set(entries.stopped.map((entry) => entry.id))
  const fresh = new Map(entries.started.map((entry) => [entry.session.id, entry.session]))
  const listed = (polled ?? []).map((session): BenchSession => {
    if (session.status === 'ended') return session
    if (ended.has(session.id)) return { ...session, status: 'ended' }
    const own = fresh.get(session.id)
    return own ? { ...session, subject: own.subject } : session
  })
  const known = new Set(listed.map((session) => session.id))
  const unseen = [...fresh.values()].filter(
    (session) => !known.has(session.id) && !ended.has(session.id)
  )
  const merged = [...listed, ...unseen]
  return polled === null && merged.length === 0 ? null : merged
}

/**
 * The entries that still stand against this read of the list, at `now` (left out: against the
 * list only, none ages out). The same object when nothing went. Pure.
 */
export function settledOverlay(
  entries: SessionOverlayEntries,
  polled: readonly BenchSession[] | null,
  now?: number
): SessionOverlayEntries {
  const listed = new Map((polled ?? []).map((session) => [session.id, session]))
  const young = (at: number): boolean => now === undefined || now - at <= OVERLAY_GRACE_MS
  const started = entries.started.filter((entry) => {
    const shown = listed.get(entry.session.id)
    if (!young(entry.at)) return false
    if (shown === undefined) return true
    return shown.status !== 'ended' && subjectKey(shown) !== subjectKey(entry.session)
  })
  const stopped = entries.stopped.filter((entry) => {
    if (!young(entry.at)) return false
    if (polled === null) return true
    const shown = listed.get(entry.id)
    return shown !== undefined && shown.status !== 'ended'
  })
  const same =
    started.length === entries.started.length && stopped.length === entries.stopped.length
  return same ? entries : { started, stopped }
}

/**
 * Mount once on the bench screen, over its one read of the session list. `readHere` false: the
 * list is the one kept from an earlier visit and no read of this mount answered yet; it is shown,
 * and known only as a stale list is (round 3, R6 ruling 1).
 */
export function useBenchSessionOverlay(
  projectId: string | null,
  polled: BenchSession[] | null,
  stale = false,
  readHere = true
): BenchSessionOverlay {
  const identity = useAuthStore((state) => `${state.status}:${state.user?.email ?? ''}`)
  // Nothing of another account or project is laid over this one's list.
  const scope = JSON.stringify([identity, projectId])
  const [held, setHeld] = useState<Held>({ scope, entries: NOTHING })
  const entries = held.scope === scope ? held.entries : NOTHING

  const change = useCallback(
    (update: (entries: SessionOverlayEntries) => SessionOverlayEntries): void =>
      setHeld((previous) => {
        const before = previous.scope === scope ? previous.entries : NOTHING
        const after = update(before)
        return previous.scope === scope && after === before ? previous : { scope, entries: after }
      }),
    [scope]
  )

  // A new read (or a list fresh again) settles the entries in the render that brings it (aging
  // out is the timer's below). A stale list is older than the entries: none settles against it.
  const [seen, setSeen] = useState({ polled, stale })
  if (seen.polled !== polled || seen.stale !== stale) {
    setSeen({ polled, stale })
    if (!stale) change((current) => settledOverlay(current, polled))
  }
  const latest = useRef(polled)
  useEffect(() => void (latest.current = polled), [polled])

  // An entry also settles by time, so a list that cannot be read (or is not read again) never
  // keeps one past its two reads: an unknown list then reads unknown again. Not while stale:
  // the entries then stand until the first good read.
  useEffect(() => {
    const ats = [...entries.started, ...entries.stopped].map((entry) => entry.at)
    if (stale || ats.length === 0) return
    const due = Math.max(0, Math.min(...ats) + OVERLAY_GRACE_MS + SETTLE_MARGIN_MS - Date.now())
    const timer = setTimeout(
      () => change((current) => settledOverlay(current, latest.current, Date.now())),
      due
    )
    return () => clearTimeout(timer)
  }, [change, entries, stale])

  const noteStarted = useCallback(
    (session: BenchSession): void =>
      change(({ started, stopped }) => ({
        started: [
          ...started.filter((entry) => entry.session.id !== session.id),
          { session, at: Date.now() }
        ],
        stopped: stopped.filter((entry) => entry.id !== session.id)
      })),
    [change]
  )

  const noteStopped = useCallback(
    (sessionId: string): void =>
      change(({ started, stopped }) => ({
        started: started.filter((entry) => entry.session.id !== sessionId),
        stopped: [
          ...stopped.filter((entry) => entry.id !== sessionId),
          { id: sessionId, at: Date.now() }
        ]
      })),
    [change]
  )

  const sessions = useMemo(() => overlaidSessions(polled, entries), [polled, entries])
  const unknown = stale || !readHere
  const known = useMemo(
    () => (unknown ? overlaidSessions(null, entries) : sessions),
    [unknown, entries, sessions]
  )
  return { sessions, known, read: polled !== null && !unknown, noteStarted, noteStopped }
}
