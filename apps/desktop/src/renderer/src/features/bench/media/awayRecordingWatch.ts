// SOLUSDEV-330 P5B-07 (spec 1.5, decision 32; ruling 2): off the Live Bench page, while a camera
// is kept, one read of the session list (the typed `listBenchSessions`, per viewer) every
// `ACTIVE_SESSIONS_POLL_MS`, at once on leaving and then each poll. A read not answered within
// `SESSION_LIST_STALE_AFTER_MS` is aborted and counts as a failed read; the next poll reads again
// (round 1, R1 ruling 2). One function decides which kept cameras are released (their runners
// unmount; the part rests on a 1000, or stays judged on a 4000), round 1 R2 ruling 2 and round 2
// R4: `awayReleases`. A transient failure alone releases nothing; an answer of an older workspace
// session generation, or after unmount, is dropped. When a bound is up the watch looks again by a
// timer of its own, not only at the next poll. Its good reads refresh the bench's kept session
// list and its refusals for good drop it (round 2, R5). The shell's host mounts it.
import { useEffect } from 'react'
import { ApiError } from '../../../lib/api/envelope.types'
import { listBenchSessions, type BenchSession } from '../../../lib/api/resources'
import {
  useWorkspaceSessionGeneration,
  workspaceSessionGeneration
} from '../../graph/workspaceSession'
import { useBenchSessionListStore } from '../data/benchSessionListStore'
import { ACTIVE_SESSIONS_POLL_MS, SESSION_LIST_STALE_AFTER_MS } from '../useActiveBenchSessions'
import {
  closedForGood,
  isOn,
  useCameraHostStore,
  type CameraHostFeed,
  type CameraHostState
} from './cameraHostStore'
import { useCameraStreamStore, type CameraStreamEntry } from './cameraStreamStore'

type ReadSessions = (projectId: string, options: { signal: AbortSignal }) => Promise<BenchSession[]>
type Entries = Readonly<Record<string, CameraStreamEntry>>

/** No good away read, and the camera's own socket not open, for this long: the camera captures
 *  for nothing, and is released (round 1, R2 ruling 2(d)). */
export const AWAY_NO_CONTACT_MS = 120_000

/** An open socket's `record off` must last this long to release (round 2, R4 ruling 1): a direct
 *  turn from one run to the next is `record off` then `record on` within the server's 2 s grace. */
export const AWAY_RECORD_OFF_TURN_MS = 2_500

/** An open socket that has not said `record on` this long after the watch first saw it open is
 *  not recorded (round 2, R4 ruling 3): the server tells every open camera socket of a recorded
 *  session within a poll. */
export const AWAY_NEVER_ON_MS = 10_000

/** Answers of the away read that refuse for good: every kept camera is released, as the bench's
 *  own read drops its list on them. */
const REFUSED_FOR_GOOD: ReadonlySet<number> = new Set([401, 403, 404])

/** What the watch knows of one kept camera since the page was left. */
export interface AwayCamera {
  /** Its stream has said `record on`: on the page (the entry's `heardRecordOn`), or since. */
  heardOn: boolean
  /** The last contact (ms): a good away read, its own socket seen open, or the leave. */
  contactAt: number
  /** Since when (ms) its open socket, having said `record on`, says `record off`; null while it
   *  says on or is not open. */
  offSince: number | null
  /** When (ms) the watch first saw its socket open; null before. */
  openSince: number | null
}

/** What the watch saw: a good answer, a refusal for good, or no good read (a tick, a change of
 *  a camera's stream, or a read that failed or was given up). */
export type AwayRead =
  | { kind: 'answer'; sessions: readonly BenchSession[] }
  | { kind: 'refused' }
  | { kind: 'none' }

export interface AwayJudgement {
  kept: ReadonlyMap<string, string>
  entries: Entries
  /** What `observeAway` made of this same moment. */
  watched: ReadonlyMap<string, AwayCamera>
  read: AwayRead
  now: number
}

const NO_READ: AwayRead = { kind: 'none' }

const stillRecording = (session: BenchSession | undefined): boolean =>
  session !== undefined && session.status === 'active' && session.recording != null

/** The kept parts whose session the answer does not show active and recording. */
export function stoppedParts(
  kept: ReadonlyMap<string, string>,
  sessions: readonly BenchSession[]
): string[] {
  const byId = new Map(sessions.map((session) => [session.id, session]))
  return [...kept]
    .filter(([, sessionId]) => !stillRecording(byId.get(sessionId)))
    .map(([partId]) => partId)
}

const socketOpen = (entry: CameraStreamEntry | undefined): boolean => entry?.stream.link === 'open'

const heardRecordOn = (entry: CameraStreamEntry | undefined): boolean =>
  entry?.heardRecordOn === true || entry?.stream.recording === true

/** Since when its open socket, having said `record on`, says `record off`; else null. */
function saysOffSince(
  before: AwayCamera,
  entry: CameraStreamEntry | undefined,
  heardOn: boolean,
  now: number
): number | null {
  const saysOff = heardOn && socketOpen(entry) && entry?.stream.recording === false
  return saysOff ? (before.offSince ?? now) : null
}

/** One kept camera after this moment; `before` is what the watch knew (a new one starts now). */
function observeCamera(
  before: AwayCamera,
  entry: CameraStreamEntry | undefined,
  answered: boolean,
  now: number
): AwayCamera {
  const open = socketOpen(entry)
  const heardOn = before.heardOn || heardRecordOn(entry)
  return {
    heardOn,
    contactAt: answered || open ? now : before.contactAt,
    offSince: saysOffSince(before, entry, heardOn, now),
    openSince: before.openSince ?? (open ? now : null)
  }
}

/** The watch's knowledge of each kept camera after this moment; a camera new to it starts now. */
export function observeAway(
  previous: ReadonlyMap<string, AwayCamera>,
  kept: ReadonlyMap<string, string>,
  entries: Entries,
  read: AwayRead,
  now: number
): ReadonlyMap<string, AwayCamera> {
  const answered = read.kind === 'answer'
  const fresh: AwayCamera = { heardOn: false, contactAt: now, offSince: null, openSince: null }
  return new Map(
    [...kept.keys()].map((partId): [string, AwayCamera] => [
      partId,
      observeCamera(previous.get(partId) ?? fresh, entries[partId], answered, now)
    ])
  )
}

/** (b) Its own socket said `record on`, and has said `record off`, open, for the turn's time. */
const saidRecordOff = (now: number, camera?: AwayCamera): boolean =>
  camera?.offSince != null && now - camera.offSince >= AWAY_RECORD_OFF_TURN_MS

/** (e) Its own socket, open, has not said `record on` in AWAY_NEVER_ON_MS since it opened. */
const neverSaidOn = (
  entry: CameraStreamEntry | undefined,
  now: number,
  camera?: AwayCamera
): boolean =>
  camera?.openSince != null &&
  !camera.heardOn &&
  socketOpen(entry) &&
  now - camera.openSince >= AWAY_NEVER_ON_MS

/** (d) On, with no contact for AWAY_NO_CONTACT_MS. An ended or failed capture stays, inert. */
const outOfContact = (
  entry: CameraStreamEntry | undefined,
  now: number,
  camera?: AwayCamera
): boolean => isOn(entry) && camera !== undefined && now - camera.contactAt >= AWAY_NO_CONTACT_MS

/** (f) On, and the server closed its socket for good: it captures for nothing. */
const serverClosed = (entry: CameraStreamEntry | undefined): boolean =>
  isOn(entry) && closedForGood(entry)

/** (b), (e), (d) or (f): what its own stream says, or its silence. */
function releasedByItsStream(
  entry: CameraStreamEntry | undefined,
  now: number,
  camera?: AwayCamera
): boolean {
  return (
    saidRecordOff(now, camera) ||
    neverSaidOn(entry, now, camera) ||
    outOfContact(entry, now, camera) ||
    serverClosed(entry)
  )
}

/**
 * The kept cameras to release (round 1, R2 ruling 2; round 2, R4). Every on camera has a bound:
 * (a) a good answer no longer shows its session active and recording: at that read;
 * (b) its open socket said `record on` (on the page or since) and has said `record off` for
 *     AWAY_RECORD_OFF_TURN_MS (2.5 s): a direct turn, off then on, releases nothing;
 * (c) the away read was refused for good: every kept camera, at once; its stream closes as a
 *     capture that ended (4000), the only release that is a fault;
 * (d) no good read and its own socket not open for AWAY_NO_CONTACT_MS (2 min);
 * (e) its own socket open AWAY_NEVER_ON_MS (10 s) since the watch first saw it open, and never
 *     said `record on`;
 * (f) the server closed its socket for good (`closed` or `failed`): at once.
 * A socket open and saying `record on` is kept while it says so (the server's own word), unless a
 * good read no longer shows its session active and recording (a). A capture
 * that ended or failed stays kept, inert, so its window says so on return.
 */
export function awayReleases({ kept, entries, watched, read, now }: AwayJudgement): string[] {
  if (read.kind === 'refused') return [...kept.keys()]
  const stopped = new Set(read.kind === 'answer' ? stoppedParts(kept, read.sessions) : [])
  return [...kept.keys()].filter(
    (partId) =>
      stopped.has(partId) || releasedByItsStream(entries[partId], now, watched.get(partId))
  )
}

/** In how many ms a bound of (b) or (e) is next up, or null for none. */
function nextLookIn(watched: ReadonlyMap<string, AwayCamera>, now: number): number | null {
  const due = [...watched.values()]
    .flatMap((camera) => [
      camera.offSince === null ? null : camera.offSince + AWAY_RECORD_OFF_TURN_MS,
      camera.heardOn || camera.openSince === null ? null : camera.openSince + AWAY_NEVER_ON_MS
    ])
    .filter((at): at is number => at !== null && at > now)
  return due.length === 0 ? null : Math.min(...due) - now
}

/** A failed read: a refusal for good, else no good read. */
const failureOf = (error: unknown): AwayRead =>
  error instanceof ApiError && REFUSED_FOR_GOOD.has(error.status) ? { kind: 'refused' } : NO_READ

/** The bench's kept session list, in the feed's scope (round 2, R5 ruling 2): a good away read
 *  refreshes it, so a return starts from the newest list; a refusal for good drops it. */
function noteBenchList(seen: AwayRead, feed: CameraHostFeed | null, now: number): void {
  if (feed === null) return
  const lists = useBenchSessionListStore.getState()
  const { generation, projectId, email } = feed
  if (seen.kind === 'answer') lists.keepAnswer({ generation, projectId, email }, seen.sessions, now)
  else if (seen.kind === 'refused') lists.drop()
}

/** The project to watch: a current feed, off the page, with a camera kept; else null. */
const watchedProject = (state: CameraHostState): string | null =>
  state.onPage || state.kept.size === 0 || state.feed === null ? null : state.feed.projectId

/** Reads the session list off the page while a camera is kept (tests inject `read`). */
export function useAwayRecordingWatch(read: ReadSessions = listBenchSessions): void {
  const generation = useWorkspaceSessionGeneration()
  const projectId = useCameraHostStore((state) =>
    state.feed?.generation === generation ? watchedProject(state) : null
  )
  useEffect(() => {
    if (projectId === null) return
    let live = true
    let inFlight: AbortController | null = null
    let watched: ReadonlyMap<string, AwayCamera> = new Map()
    let look: ReturnType<typeof setTimeout> | undefined
    /** Notes what is seen now, releases what `awayReleases` says (a refusal for good as a
     *  fault), and looks again when the next bound of (b) or (e) is up. */
    const judge = (seen: AwayRead): void => {
      if (!live || workspaceSessionGeneration() !== generation) return
      const host = useCameraHostStore.getState()
      const { entries } = useCameraStreamStore.getState()
      const now = Date.now()
      noteBenchList(seen, host.feed, now)
      watched = observeAway(watched, host.kept, entries, seen, now)
      const released = awayReleases({ kept: host.kept, entries, watched, read: seen, now })
      host.release(released, seen.kind === 'refused' ? 'capture_ended' : 'stopped')
      clearTimeout(look)
      const due = nextLookIn(watched, now)
      look = due === null ? undefined : setTimeout(() => judge(NO_READ), due)
    }
    /** A read not answered in SESSION_LIST_STALE_AFTER_MS is given up: a failed read, and the
     *  watch is free for its next tick (one hung read never stops it for good). */
    const giveUp = (reading: AbortController): void => {
      reading.abort()
      if (inFlight === reading) inFlight = null
    }
    const load = async (): Promise<void> => {
      if (inFlight !== null) return
      const reading = new AbortController()
      inFlight = reading
      const bound = setTimeout(() => giveUp(reading), SESSION_LIST_STALE_AFTER_MS)
      try {
        const sessions = await read(projectId, { signal: reading.signal })
        if (!reading.signal.aborted) judge({ kind: 'answer', sessions })
      } catch (error) {
        // A transient failure releases nothing by itself; a refusal for good releases all.
        judge(failureOf(error))
      } finally {
        clearTimeout(bound)
        if (inFlight === reading) inFlight = null
      }
    }
    judge(NO_READ)
    void load()
    // A camera's own stream says `record off` at once, not at the next poll.
    const unsubscribe = useCameraStreamStore.subscribe(() => judge(NO_READ))
    const timer = setInterval(() => {
      judge(NO_READ)
      void load()
    }, ACTIVE_SESSIONS_POLL_MS)
    return () => {
      live = false
      unsubscribe()
      if (inFlight !== null) giveUp(inFlight)
      clearInterval(timer)
      clearTimeout(look)
    }
  }, [projectId, generation, read])
}
