// SOLUSDEV-330 P5B-07 (spec 1.5, decision 32; live-bench.md §6 "Camera"): what the camera host
// runs. The bench screen, while shown, feeds it its camera parts and sessions; leaving the page
// keeps only the cameras whose own session records, part id to session, until the away watch
// releases them (`awayRecordingWatch`, round 1 R2 ruling 2). Every action reads the
// workspace session generation itself: a feed of another project, account or sign-in is never
// taken, and a stale feed keeps nothing. Memory only.
import { create } from 'zustand'
import { workspaceSessionGeneration } from '../../graph/workspaceSession'
import type { BenchPart } from '../benchScreen.types'
import { useCameraStreamStore, type CameraStreamEntry } from './cameraStreamStore'
import type { MediaCloseReason } from './mediaSender'

export interface CameraHostFeed {
  /** `workspaceSessionGeneration()` when fed. */
  generation: number
  projectId: string
  email: string | null
  /** The camera parts on the bench. */
  parts: readonly BenchPart[]
  /** Part id to its own `local_media` session (from the overlay's `known`). */
  cameraSessions: ReadonlyMap<string, string>
  /** The overlay's `read`: the list itself was read and is fresh. */
  sessionsRead: boolean
  /** The sessions the last READ list showed recording (`recordingSessionsOf`). */
  recordingSessions: ReadonlySet<string>
  /** This screen's own Record is on (its answer may not be in the list yet). */
  benchRecording: boolean
}

export interface CameraHostState {
  feed: CameraHostFeed | null
  onPage: boolean
  /** Part id to session: the cameras kept off the page. */
  kept: ReadonlyMap<string, string>
  /** Back on the page, until a feed whose list was read: the cameras that were kept when the
   *  bench came back. A leave before that read keeps them as recording (round 1, R2 ruling 1). */
  carried: ReadonlyMap<string, string>
  /** The bench's visits: a feed after the page was off counts one; it never goes back. The
   *  host's silent boundaries take it as their reset key (round 2, R4 ruling 5). */
  visit: number
  /** Released by a fault, or taken away by a boundary after a render error, until the next
   *  feed: their streams close as a capture that ended (4000), not as a stop (round 2, R4 ruling
   *  6; round 3, R6 ruling 6). */
  faulted: ReadonlySet<string>
  /** Ignores a feed of another generation; no change when equal by content. */
  feedFromBench: (feed: CameraHostFeed) => void
  /** Computes `kept`; a missing or stale feed keeps nothing. */
  leaveBench: () => void
  /** Their recording stopped or their session ended (`stopped`, the default), or a fault ended
   *  them (`capture_ended`). */
  release: (partIds: readonly string[], close?: MediaCloseReason) => void
  /** Their runners were taken away by a render error: a fault. Touches nothing but `faulted`
   *  (round 3, R6 ruling 6). */
  markFaulted: (partIds: readonly string[]) => void
  reset: () => void
}

type Entries = Readonly<Record<string, CameraStreamEntry>>

const NOTHING_KEPT: ReadonlyMap<string, string> = new Map()

/** The capture is opening or live. */
export const isOn = (entry: CameraStreamEntry | undefined): boolean =>
  entry !== undefined && (entry.stream.phase === 'opening' || entry.stream.phase === 'live')

/** Its socket will not come back: `closed` (the server's 1000, the session ended) or `failed` (a
 *  close that does not retry). A link reconnecting or connecting is not (round 2, R4 ruling 4). */
export const closedForGood = (entry: CameraStreamEntry | undefined): boolean =>
  entry?.stream.link === 'closed' || entry?.stream.link === 'failed'

function sameMap(a: ReadonlyMap<string, string>, b: ReadonlyMap<string, string>): boolean {
  return a.size === b.size && [...a].every(([key, value]) => b.get(key) === value)
}

const sameSet = (a: ReadonlySet<string>, b: ReadonlySet<string>): boolean =>
  a.size === b.size && [...a].every((value) => b.has(value))

function samePart(a: BenchPart, b: BenchPart): boolean {
  if (a === b) return true
  const sameKeys = a.partId === b.partId && a.itemId === b.itemId && a.addedAt === b.addedAt
  return (
    sameKeys &&
    a.kind === b.kind &&
    (a.view === b.view || JSON.stringify(a.view) === JSON.stringify(b.view))
  )
}

const sameParts = (a: readonly BenchPart[], b: readonly BenchPart[]): boolean =>
  a.length === b.length && a.every((part, index) => samePart(part, b[index] as BenchPart))

function sameScalars(a: CameraHostFeed, b: CameraHostFeed): boolean {
  return (
    a.generation === b.generation &&
    a.projectId === b.projectId &&
    a.email === b.email &&
    a.sessionsRead === b.sessionsRead &&
    a.benchRecording === b.benchRecording
  )
}

/** True when the two feeds say the same thing, whatever their Map, Set and array objects. */
export function sameFeed(a: CameraHostFeed, b: CameraHostFeed): boolean {
  return (
    sameScalars(a, b) &&
    sameMap(a.cameraSessions, b.cameraSessions) &&
    sameSet(a.recordingSessions, b.recordingSessions) &&
    sameParts(a.parts, b.parts)
  )
}

/** The camera's own stream says it records: the server's `record on` on its socket. The keep rule
 *  and the take-off's question read it here (ruling H1.5). */
export function cameraStreamRecording(
  partId: string,
  entries: Entries = useCameraStreamStore.getState().entries
): boolean {
  return entries[partId]?.stream.recording === true
}

/** Something says the session records: the read list, the socket, this screen's Record, or the
 *  camera was kept when the bench came back and no list was read since. */
function records(
  feed: CameraHostFeed,
  sessionId: string,
  partId: string,
  entries: Entries,
  carried: ReadonlyMap<string, string>
): boolean {
  return (
    feed.recordingSessions.has(sessionId) ||
    cameraStreamRecording(partId, entries) ||
    feed.benchRecording ||
    carried.get(partId) === sessionId
  )
}

/** On, with a sender the server has not closed for good. */
const keepable = (entry: CameraStreamEntry): boolean =>
  isOn(entry) && entry.stream.link !== null && !closedForGood(entry)

/**
 * The cameras leaving the page keeps (spec 1.5): a fed part whose capture is opening or live,
 * whose sender exists and was not closed for good by the server (`closedForGood`), whose session
 * is known, and that something says records. The session is
 * the feed's, else the one the camera's runner streams on: while the list is stale, or not read
 * yet after a return, the feed names only this screen's own young starts (round 1, R2 ruling 1).
 */
export function keptOnLeave(
  feed: CameraHostFeed,
  entries: Entries,
  carried: ReadonlyMap<string, string> = NOTHING_KEPT
): ReadonlyMap<string, string> {
  const kept = new Map<string, string>()
  for (const { partId } of feed.parts) {
    const entry = entries[partId]
    if (entry === undefined || !keepable(entry)) continue
    const sessionId = feed.cameraSessions.get(partId) ?? entry.sessionId ?? undefined
    if (sessionId !== undefined && records(feed, sessionId, partId, entries, carried))
      kept.set(partId, sessionId)
  }
  return kept
}

/** How many kept cameras are on (opening or live): an ended or failed one no longer counts. */
export function countKeptOn(kept: ReadonlyMap<string, string>, entries: Entries): number {
  return [...kept.keys()].filter((partId) => isOn(entries[partId])).length
}

const isCurrent = (feed: CameraHostFeed | null): feed is CameraHostFeed =>
  feed !== null && feed.generation === workspaceSessionGeneration()

const NO_FAULT: ReadonlySet<string> = new Set()

/** `visit` is left out: it only grows, so a reset never gives a boundary an old key again. */
const NOTHING = {
  feed: null,
  onPage: false,
  kept: NOTHING_KEPT,
  carried: NOTHING_KEPT,
  faulted: NO_FAULT
} as const

/** How a released camera's stream closes: as a capture that ended after a fault release, else
 *  as a stop. Its runner asks when it unmounts. */
export const releaseCloseOf = (partId: string): MediaCloseReason =>
  useCameraHostStore.getState().faulted.has(partId) ? 'capture_ended' : 'stopped'

const sameScope = (a: CameraHostFeed | null, b: CameraHostFeed): boolean =>
  a !== null && a.generation === b.generation && a.projectId === b.projectId && a.email === b.email

/** What a feed carries: nothing once its list was read; on a return of the same scope, the
 *  cameras that were kept; on the page, what it carried already. */
function carriedOf(state: CameraHostState, feed: CameraHostFeed): ReadonlyMap<string, string> {
  if (feed.sessionsRead) return NOTHING_KEPT
  if (state.onPage) return state.carried
  return sameScope(state.feed, feed) ? state.kept : NOTHING_KEPT
}

export const useCameraHostStore = create<CameraHostState>()((set) => ({
  ...NOTHING,
  visit: 0,
  feedFromBench: (feed) =>
    set((state) => {
      if (feed.generation !== workspaceSessionGeneration()) return state
      if (state.onPage && state.feed !== null && sameFeed(state.feed, feed)) return state
      const visit = state.onPage ? state.visit : state.visit + 1
      const carried = carriedOf(state, feed)
      return { feed, onPage: true, kept: NOTHING_KEPT, carried, visit, faulted: NO_FAULT }
    }),
  leaveBench: () =>
    set((state) => {
      // Left already: a second leave before the bench fed again keeps what was kept.
      if (!state.onPage) return state
      if (!isCurrent(state.feed)) return NOTHING
      const { entries } = useCameraStreamStore.getState()
      const kept = keptOnLeave(state.feed, entries, state.carried)
      return { onPage: false, kept, carried: NOTHING_KEPT }
    }),
  release: (partIds, close = 'stopped') =>
    set((state) => {
      const named = partIds.filter((partId) => state.kept.has(partId))
      if (named.length === 0) return state
      const gone = new Set(named)
      const kept = new Map([...state.kept].filter(([partId]) => !gone.has(partId)))
      const faulted =
        close === 'capture_ended' ? new Set([...state.faulted, ...named]) : state.faulted
      return { kept, faulted }
    }),
  markFaulted: (partIds) =>
    set((state) =>
      partIds.every((partId) => state.faulted.has(partId))
        ? state
        : { faulted: new Set([...state.faulted, ...partIds]) }
    ),
  reset: () => set(NOTHING)
}))
