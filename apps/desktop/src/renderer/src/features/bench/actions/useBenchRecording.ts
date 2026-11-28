/**
 * Recording from the bench header (live-bench.md §3, §11; bench-runs.md "POST /bench/runs").
 * Record captures the person's own open sessions that have resolved a part on the bench (the
 * server's own rule: a session that resolved nothing has nothing to record), at most the four one
 * run takes. The timer runs from the recording's own start: the session's `recording`, and the
 * start answer until the session list shows it. A recording that starts or stops, whoever started
 * or stopped it (the header, SOL, the server at its size limit), reads the sessions bar again; a
 * recording that starts gives the finding tags a fresh scope. A stop from the header or a take-off
 * also tells the notice hook.
 */
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useReducer,
  useRef,
  useState
} from 'react'
import type { BenchSession } from '../../../lib/api/resources'
import { BENCH_COPY } from '../benchCopy.constants'
import { connectionOpen } from '../data/benchSessionStart'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import {
  getRun,
  listRuns,
  startRun,
  stopRun,
  type RunDetail,
  type RunSummary
} from '../runs/runsApi'
import { ACTIVE_SESSIONS_POLL_MS } from '../useActiveBenchSessions'
import type { OwnRecording } from './benchOwnRecording'

/** One run records at most four sessions (bench-runs.md). */
export const MAX_RECORDED_SESSIONS = 4
/** The route's bound on a run name. */
const RUN_NAME_MAX = 120
/** Names written in full before the run name says `and N more`. */
const NAMES_SHOWN = 2
/** How long a start answer stands in for a session list that does not show the recording yet. */
const UNSEEN_GRACE_MS = 2 * ACTIVE_SESSIONS_POLL_MS
/** A run's final summary is saved a moment after its sessions stop naming it: the sessions bar is
 *  read once more at the first read of the session list that comes this long after. */
const RUN_SETTLE_MS = ACTIVE_SESSIONS_POLL_MS / 2
/** After the Record button's state changed without the person's act (a recording ended by
 *  itself, or started elsewhere), a press is ignored this long: it was meant for the old state. */
export const RECORD_GUARD_MS = 1500

export interface BenchRecordingArgs {
  projectId: string | null
  /** The sessions the screen sees (null while unknown). */
  sessions: readonly BenchSession[] | null
  /** The parts on the bench. */
  partIds: readonly string[]
  refetchViews: () => void
  /** The notice hook's "recording stopped", with the run's final summary. */
  onStopped?: (run: RunSummary) => void
  /** The shown list is the last good read, kept while reads fail (decision 35): it never ends
   *  the header's own start by time. */
  stale?: boolean
  /** A good read of the list answered in this mount (`BenchSessionRead.readHere`). Until then the
   *  list shown is the one kept from an earlier visit: REC and its timer draw from it, but the
   *  follower does not take it as the state as found (round 3, R6 ruling 1). Absent: true. */
  readHere?: boolean
  /** The poll itself holds a list read in this mount. `sessions` can be non-null without one (a
   *  start laid over no list); only a list the poll holds can leave the header's own start out
   *  (round 3, R6 ruling 2). Absent: `sessions !== null`. */
  listed?: boolean
}

/** Why a recording runs overview-only: the project cap, a refused spool, or not said (V9). */
export type RecordingOverviewOnly = 'project_cap' | 'spool_unavailable' | 'unstated'

export interface RunningRecording {
  runId: string
  startedAt: string
}

export interface BenchRecording {
  /** Some own open session has resolved a part that is on the bench. */
  canRecord: boolean
  runId: string | null
  /** The timer's base while a recording runs, else null. */
  startedAt: string | null
  /** Every session holding the recording is dead: the timer stops; Stop still files it. */
  stalled: boolean
  /** Set while the header's own start stands in for the list (this project, not stopped); null
   *  once the list shows the run. The take-off lays it over the list (`withOwnRecording`). */
  own: OwnRecording | null
  /** Why the recording that runs is overview-only (the start answer said so); null once it ends. */
  overviewOnly: RecordingOverviewOnly | null
  /** Changes when a recording starts or stops: the sessions bar reads again. */
  refreshKey: number
  /** The last refusal, as the server worded it. */
  error: string | null
  /** A recording of the person's own ended without their stop: the line that says so. */
  ended: string | null
  /** Forgets the refusal and the ended line (the person's next act). */
  dismissError: () => void
  /** Forgets the refusal only: a line that arrives in the slot is not the person's act. */
  dismissRefusal: () => void
  /** The header's slot draws `ended` now: from here the person's act may take it. */
  markEndedSeen: () => void
  start: () => Promise<void>
  stop: () => Promise<void>
  /** A recording stopped elsewhere on the bench (a take-off): the same follow-up as `stop`. */
  noteStopped: (run: RunSummary) => void
}

interface Unseen extends OwnRecording {
  projectId: string
  /** When the start answered, on this machine's clock. */
  at: number
}

interface Scoped {
  projectId: string
  value: string
}

/** The value an entry holds for `projectId`, else null: another project's is never shown. */
const scopedValue = (entry: Scoped | null, projectId: string | null): string | null =>
  entry !== null && entry.projectId === projectId ? entry.value : null

const messageOf = (error: unknown): string =>
  error instanceof Error ? error.message : String(error)

/**
 * The person's own sessions that can be recorded, at most four: active, with an open connection,
 * and with a RESOLVED part that is on the bench. What a session is to carry does not count: until
 * its first packet resolves a part (a silent board) the server has nothing to record.
 */
export function recordableSessions(
  sessions: readonly BenchSession[] | null,
  partIds: readonly string[]
): BenchSession[] {
  const onBench = new Set(partIds)
  return (sessions ?? [])
    .filter((session) => session.mine === true && session.status === 'active')
    .filter(connectionOpen)
    .filter((session) => (session.part_ids ?? []).some((id) => onBench.has(id)))
    .slice(0, MAX_RECORDED_SESSIONS)
}

/** The person's own sessions not ended that hold a recording. */
const holdingSessions = (sessions: readonly BenchSession[] | null): BenchSession[] =>
  (sessions ?? []).filter(
    (session) => session.mine === true && session.status !== 'ended' && session.recording
  )

/** The recording one of the person's own sessions not ended is in, else null. A dead session's
 *  (active, its link down) stays known: the server keeps its run recording until Stop or the
 *  next start ends that session (`recordingStalled` says it counts nothing). */
export function runningRecording(
  sessions: readonly BenchSession[] | null
): RunningRecording | null {
  const held = holdingSessions(sessions)[0]?.recording
  return held ? { runId: held.run_id, startedAt: held.started_at } : null
}

/** Every own session holding `runId` is dead (its link down: a crash, a killed streamer, a robot
 *  link before its hello): the recording counts nothing until a holder is back or Stop files it. */
export function recordingStalled(
  sessions: readonly BenchSession[] | null,
  runId: string | null | undefined
): boolean {
  if (runId == null) return false
  const holders = holdingSessions(sessions).filter((s) => s.recording?.run_id === runId)
  return holders.length > 0 && holders.every((session) => session.link === 'disconnected')
}

/**
 * The name the route requires (1 to 120 characters): what the sessions are of, as the server
 * named them. Nothing is made up: no title, no date, no counter.
 */
export function recordingName(sessions: readonly BenchSession[]): string {
  const names = [
    ...new Set(sessions.map((session) => (session.subject?.name ?? session.label).trim()))
  ].filter((name) => name !== '')
  const label =
    names.length > NAMES_SHOWN
      ? BENCH_COPY.picker.label(names.slice(0, NAMES_SHOWN), names.length - NAMES_SHOWN)
      : BENCH_COPY.picker.label(names)
  return (label || BENCH_COPY.window.kinds.run).slice(0, RUN_NAME_MAX)
}

/** The session list shows the start, or a fresh list has had two polls to and did not. A stale
 *  list had no poll: only showing the run ends the start then. */
const seenOrGone = (
  own: Unseen,
  live: RunningRecording | null,
  now: number,
  stale: boolean
): boolean => live?.runId === own.runId || (!stale && now - own.at > UNSEEN_GRACE_MS)

/** The header's own start while it stands in for the list: this project's, not stopped, and the
 *  list does not show it. */
function standingIn(
  projectId: string | null,
  liveRunId: string | null,
  unseen: Unseen | null,
  stopped: Scoped | null
): OwnRecording | null {
  if (unseen === null || unseen.projectId !== projectId || unseen.runId === liveRunId) return null
  if (stopped?.projectId === projectId && stopped.value === unseen.runId) return null
  return { runId: unseen.runId, startedAt: unseen.startedAt, sessionIds: unseen.sessionIds }
}

function shownRecording(
  projectId: string | null,
  live: RunningRecording | null,
  unseen: Unseen | null,
  stopped: Scoped | null
): RunningRecording | null {
  const own = unseen !== null && unseen.projectId === projectId ? unseen : null
  const current = live ?? own
  if (current === null) return null
  const ended = stopped?.projectId === projectId && stopped.value === current.runId
  return ended ? null : { runId: current.runId, startedAt: current.startedAt }
}

/** The recording the session list last showed, and when the bar is still to be read once more. */
interface Followed {
  runId: string | null
  settleAt: number | null
}

interface FollowStep {
  next: Followed
  /** The sessions bar reads again. */
  reread: boolean
  /** A recording started that the header did not start: the finding tags start afresh. */
  fresh: boolean
  /** The recording the list shows changed (started, ended or another one). */
  moved: boolean
}

/**
 * What one read of the session list means, against the read before it. The first read is the
 * state as found: nothing started just now. A recording that appears, changes or goes reads the
 * bar again; one that went reads it once more after `RUN_SETTLE_MS`. Pure.
 */
function followRecording(
  before: Followed | null,
  runId: string | null,
  ownRunId: string | null,
  now: number
): FollowStep {
  if (before === null)
    return { next: { runId, settleAt: null }, reread: false, fresh: false, moved: false }
  if (before.runId !== runId) {
    const settleAt = before.runId === null ? null : now + RUN_SETTLE_MS
    const fresh = runId !== null && runId !== ownRunId
    return { next: { runId, settleAt }, reread: true, fresh, moved: true }
  }
  const due = before.settleAt !== null && now >= before.settleAt
  return { next: due ? { runId, settleAt: null } : before, reread: due, fresh: false, moved: false }
}

/** The recording the session list showed went from `from` to `to`. */
type RecordingMoved = (from: string | null, to: string | null) => void

/** A ref that holds the value of the last committed render, for handlers and effects to read. */
function useLatestRef<T>(value: T): React.RefObject<T> {
  const ref = useRef(value)
  useLayoutEffect(() => {
    ref.current = value
  })
  return ref
}

/**
 * The key the sessions bar reads by, and its bump. It follows the recording the session list
 * shows: a recording SOL, another surface or the server started or ended shows there only, so the
 * header's own start and stop are not the only ones that move the key. It follows lists read in
 * this mount only (`readHere`): the first of them is the state as found.
 */
function useSessionsBarKey(
  sessions: readonly BenchSession[] | null,
  readHere: boolean,
  ownRun: React.RefObject<string | null>,
  onMoved: RecordingMoved
): [number, () => void] {
  const [key, reread] = useReducer((count: number) => count + 1, 0)
  const followed = useRef<Followed | null>(null)
  const moved = useLatestRef(onMoved)
  useEffect(() => {
    if (sessions === null || !readHere) return
    const runId = runningRecording(sessions)?.runId ?? null
    const from = followed.current?.runId ?? null
    const step = followRecording(followed.current, runId, ownRun.current, Date.now())
    followed.current = step.next
    if (step.fresh) useBenchFindingFocusStore.getState().resetScope()
    if (step.reread) reread()
    if (step.moved) moved.current(from, runId)
  }, [sessions, readHere, ownRun, moved])
  return [key, reread]
}

/** How a run ended, as the runs read shows it: the only statuses the slot words. */
type EndStatus = Extract<RunSummary['status'], 'truncated' | 'completed' | 'interrupted'>

interface EndedRun {
  projectId: string
  runId: string
  /** Null until the one read of the runs showed the run ended. */
  status: EndStatus | null
}

const endStatus = (status: RunSummary['status'] | undefined): EndStatus | null =>
  status === 'truncated' || status === 'completed' || status === 'interrupted' ? status : null

interface EndedRecording {
  line: string | null
  onMoved: RecordingMoved
  noteStopping: (runId: string) => void
  whileStopping: <T>(runId: string, stop: () => Promise<T>) => Promise<T>
  guarding: () => boolean
  dismiss: () => void
  markSeen: () => void
}

/**
 * A recording of the person's own that ended without their stop: the line of the header's slot,
 * said only once ONE read of the runs `RUN_SETTLE_MS` later shows the run ended (a run's final
 * summary is saved a moment after it ends; no poll), and the guard time of the Record button. A
 * read that does not show an end (still running, not listed, failed) says nothing. The person's
 * act takes the line only once it has been on screen: an entry the read has not settled is left
 * to the read, and a line the header's slot has not drawn (another line holds it, or a recorded
 * session is open) waits until the header says it drew it (`markSeen`).
 */
function useEndedRecording(
  projectId: string | null,
  ownRun: React.RefObject<string | null>
): EndedRecording {
  const [ended, setEnded] = useState<EndedRun | null>(null)
  /** The entry whose line was last on screen. */
  const seen = useRef<EndedRun | null>(null)
  const guardUntil = useRef(0)
  const project = useLatestRef(projectId)
  /** The run whose stop the person asked for and is under way (the header's stop, or a take-off). */
  const stopping = useRef<string | null>(null)
  useEffect(() => {
    if (ended === null || ended.status !== null) return
    const controller = new AbortController()
    const settle = (status: EndStatus | null): void =>
      setEnded((current) => {
        if (current?.runId !== ended.runId || current.status !== null) return current
        return status === null ? null : { ...current, status }
      })
    const timer = setTimeout(() => {
      Promise.resolve()
        .then(() => listRuns(ended.projectId, undefined, controller.signal))
        .then(
          (page) => settle(endStatus(page.runs.find((run) => run.id === ended.runId)?.status)),
          () => settle(null)
        )
    }, RUN_SETTLE_MS)
    return () => {
      clearTimeout(timer)
      controller.abort()
    }
  }, [ended])
  // A change the person made (their own start, a stop they asked for) is neither said nor guarded.
  const onMoved: RecordingMoved = useCallback(
    (from, to) => {
      // The recording the line speaks of is seen running again: it did not end.
      if (to !== null) setEnded((current) => (current?.runId === to ? null : current))
      const byPerson = (to !== null && to === ownRun.current) || (from ?? '') === stopping.current
      const where = project.current
      if (byPerson || where === null) return
      guardUntil.current = Date.now() + RECORD_GUARD_MS
      if (from !== null) setEnded({ projectId: where, runId: from, status: null })
    },
    [ownRun, project]
  )
  const noteStopping = useCallback((runId: string): void => {
    stopping.current = runId
  }, [])
  /** The person's stop of `runId`, marked while it runs and unmarked when it is refused: a later
   *  end of the run is then not the person's. */
  const whileStopping = useCallback(
    async <T>(runId: string, stop: () => Promise<T>): Promise<T> => {
      noteStopping(runId)
      try {
        return await stop()
      } catch (error) {
        if (stopping.current === runId) stopping.current = null
        throw error
      }
    },
    [noteStopping]
  )
  const guarding = useCallback((): boolean => Date.now() < guardUntil.current, [])
  const shown = ended !== null && ended.projectId === projectId ? ended.status : null
  const line = shown === null ? null : BENCH_COPY.record.ended[shown]
  // The entry of this render: a mark speaks of the line drawn with it, never of a later one.
  const markSeen = useCallback((): void => {
    if (line !== null) seen.current = ended
  }, [line, ended])
  const dismiss = useCallback((): void => {
    const shownEntry = seen.current
    setEnded((current) => (current !== null && current === shownEntry ? null : current))
  }, [])
  return { line, onMoved, noteStopping, whileStopping, guarding, dismiss, markSeen }
}

/** One start or stop at a time; a refusal is kept as the server's text. */
function useOneAtATime(
  setFailure: (failure: Scoped | null) => void
): (project: string, action: () => Promise<void>) => Promise<void> {
  const busy = useRef(false)
  return useCallback(
    async (project, action) => {
      if (busy.current) return
      busy.current = true
      setFailure(null)
      try {
        await action()
      } catch (error) {
        setFailure({ projectId: project, value: messageOf(error) })
      } finally {
        busy.current = false
      }
    },
    [setFailure]
  )
}

/**
 * The person's act forgets the refusal and, past the guard, a shown ended line (an end not said
 * yet is left to the read); a line that arrives in the slot forgets the refusal only.
 */
function useRecordingDismissals(
  setFailure: (failure: Scoped | null) => void,
  dismissEnded: () => void,
  guarding: () => boolean
): Pick<BenchRecording, 'dismissError' | 'dismissRefusal'> {
  const dismissRefusal = useCallback((): void => setFailure(null), [setFailure])
  const dismissError = useCallback((): void => {
    dismissRefusal()
    if (!guarding()) dismissEnded()
  }, [dismissRefusal, dismissEnded, guarding])
  return { dismissError, dismissRefusal }
}

/** The run's own `recording.overview_only_reason`, as the header words it; else `unstated`. */
function overviewOnlyOf(detail: RunDetail): RecordingOverviewOnly {
  // Widened: the server's reasons, whatever the mirror type names (bench-runs.md).
  const reason: string | null = detail.recording?.overview_only_reason ?? null
  return reason === 'project_cap' || reason === 'spool_unavailable' ? reason : 'unstated'
}

interface OverviewOnlyFlag extends Scoped {
  why: RecordingOverviewOnly
}

/**
 * V9: why the recording that is shown runs overview-only. The start answer says the mode only;
 * the run's detail, read once, says why (`unstated` until it answers, or when it cannot be read).
 * Held per run and project, so it reads null once that recording is no longer the shown one.
 */
function useOverviewOnly(
  projectId: string | null,
  shown: RunningRecording | null
): {
  overviewOnly: RecordingOverviewOnly | null
  noteStart: (project: string, run: RunSummary) => void
} {
  const [flagged, setFlagged] = useState<OverviewOnlyFlag | null>(null)
  const noteStart = useCallback((project: string, run: RunSummary): void => {
    if (run.recording_mode !== 'overview_only') {
      setFlagged(null)
      return
    }
    setFlagged({ projectId: project, value: run.id, why: 'unstated' })
    // A late answer for a run no longer flagged changes nothing.
    const said = (why: RecordingOverviewOnly): void =>
      setFlagged((prev) => (prev?.value === run.id ? { ...prev, why } : prev))
    void getRun(project, run.id).then(
      (detail) => said(overviewOnlyOf(detail)),
      () => said('unstated')
    )
  }, [])
  const isShown =
    shown !== null && flagged?.projectId === projectId && flagged.value === shown.runId
  return { overviewOnly: isShown && flagged !== null ? flagged.why : null, noteStart }
}

/**
 * The header's own start answer, kept until the list shows its run or a fresh list has had the
 * grace to (ruling H1.1), and what it stands in for while kept (`own`, ruling H1.2). A start of
 * this project that a fresh list left out went without the person's act: `onGone` hears of it
 * (round 1, R1 ruling 3), outside the state updater; with no list at all it does not.
 */
function useOwnStart(
  projectId: string | null,
  read: { sessions: readonly BenchSession[] | null; stale: boolean; listed: boolean },
  stopped: Scoped | null,
  onGone: (runId: string) => void
): {
  unseen: Unseen | null
  setUnseen: React.Dispatch<React.SetStateAction<Unseen | null>>
  own: OwnRecording | null
} {
  const { sessions, stale, listed } = read
  const [unseen, setUnseen] = useState<Unseen | null>(null)
  const held = useRef({ unseen, projectId, onGone })
  useLayoutEffect(() => {
    held.current = { unseen, projectId, onGone }
  })
  useEffect(() => {
    const live = runningRecording(sessions)
    const own = held.current.unseen
    if (own === null || !seenOrGone(own, live, Date.now(), stale)) return
    setUnseen((current) => (current === own ? null : current))
    // No list at all (a refusal for good, the read switched off) is not a fresh list: the start
    // is let go silently then (round 2, R5 ruling 3). It is asked of the poll, not of `sessions`,
    // which a start laid over no list makes non-null (round 3, R6 ruling 2).
    const leftOut = listed && live?.runId !== own.runId
    if (leftOut && own.projectId === held.current.projectId) {
      held.current.onGone(own.runId)
    }
  }, [sessions, stale, listed])
  const liveRunId = runningRecording(sessions)?.runId ?? null
  const own = useMemo(
    () => standingIn(projectId, liveRunId, unseen, stopped),
    [projectId, liveRunId, unseen, stopped]
  )
  return { unseen, setUnseen, own }
}

export function useBenchRecording(args: BenchRecordingArgs): BenchRecording {
  const { projectId, sessions, partIds } = args
  const latest = useLatestRef(args)
  const [stopped, setStopped] = useState<Scoped | null>(null)
  /** The run the header started last: its tags were started afresh at the start answer. */
  const ownRun = useRef<string | null>(null)
  const ending = useEndedRecording(projectId, ownRun)
  const { onMoved } = ending
  const ownGone = useCallback((runId: string): void => onMoved(runId, null), [onMoved])
  const read = { sessions, stale: args.stale ?? false, listed: args.listed ?? sessions !== null }
  const { unseen, setUnseen, own } = useOwnStart(projectId, read, stopped, ownGone)
  const [failure, setFailure] = useState<Scoped | null>(null)
  const { noteStopping, whileStopping, guarding, dismiss: dismissEnded } = ending
  const readHere = args.readHere ?? true
  const [refreshKey, reread] = useSessionsBarKey(sessions, readHere, ownRun, ending.onMoved)

  const shown = shownRecording(projectId, runningRecording(sessions), unseen, stopped)
  const { overviewOnly, noteStart } = useOverviewOnly(projectId, shown)
  const running = useLatestRef(shown)

  const noteStopped = useCallback(
    (run: RunSummary): void => {
      const project = latest.current.projectId
      if (project !== null) setStopped({ projectId: project, value: run.id })
      noteStopping(run.id)
      setUnseen((own) => (own?.runId === run.id ? null : own))
      reread()
      latest.current.onStopped?.(run)
    },
    [reread, noteStopping, setUnseen, latest]
  )

  const guarded = useOneAtATime(setFailure)

  const start = useCallback(async (): Promise<void> => {
    const now = latest.current
    const project = now.projectId
    const picked = recordableSessions(now.sessions, now.partIds)
    if (project === null || picked.length === 0 || guarding()) return
    await guarded(project, async () => {
      const body = { session_ids: picked.map((session) => session.id), name: recordingName(picked) }
      const run = await startRun(project, body)
      ownRun.current = run.id
      noteStart(project, run)
      useBenchFindingFocusStore.getState().resetScope()
      const started = { runId: run.id, startedAt: run.started_at, sessionIds: body.session_ids }
      setUnseen({ ...started, projectId: project, at: Date.now() })
      reread()
    })
  }, [guarded, reread, guarding, noteStart, setUnseen, latest])

  const stop = useCallback(async (): Promise<void> => {
    const project = latest.current.projectId
    const current = running.current
    if (project === null || current === null || guarding()) return
    // Inside the guard: a press dropped while a start or stop is busy marks nothing.
    await guarded(project, async () => {
      noteStopped(await whileStopping(current.runId, () => stopRun(project, current.runId)))
      latest.current.refetchViews()
    })
  }, [guarded, noteStopped, whileStopping, guarding, latest, running])

  return {
    canRecord: projectId !== null && recordableSessions(sessions, partIds).length > 0,
    runId: shown?.runId ?? null,
    startedAt: shown?.startedAt ?? null,
    stalled: recordingStalled(sessions, shown?.runId),
    own,
    overviewOnly,
    refreshKey,
    error: scopedValue(failure, projectId),
    ended: ending.line,
    ...useRecordingDismissals(setFailure, dismissEnded, guarding),
    markEndedSeen: ending.markSeen,
    start,
    stop,
    noteStopped
  }
}
