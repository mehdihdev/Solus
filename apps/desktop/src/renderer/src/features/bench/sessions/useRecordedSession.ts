/**
 * The session view's reads (spec 1.15 V4, V5; live-bench.md §11a). The run detail is read once;
 * while its write-up is `writing` it is read again every 2 s, at most 30 reads in all, after which
 * the view says SOL could not write it. While the server pulls the run's robot copy (P10 K15:
 * `recording.robot` waiting, pulling, converting or filing) it is read again every 5 s, at most 180
 * reads, then the same exhausted state; the write-up's pace wins while both are under way, and one
 * timer runs at a time. A row's open state asks one window read (the part, its overview signals,
 * the whole run with no `to_ms`, the track's width as points); a second open reuses it. Every
 * read is aborted when the view goes.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import {
  getRun,
  getRunWindow,
  regenerateWriteUp,
  type RunDetail,
  type RunSignalWindow
} from '../runs/runsApi'
import { robotPullActive } from '../robotlink/robotLinkWire'
import { recordedOverview } from './recordedSessionModel'

export type WriteUpPhase = 'none' | 'writing' | 'written' | 'failed'

export interface RecordedSessionState {
  detail: RunDetail | null
  /** The first read of the detail failed. */
  loadFailed: boolean
  phase: WriteUpPhase
  regenerating: boolean
  /** The last `Write it again` failed (a written write-up keeps its lines and says so). */
  regenerateFailed: boolean
  /** The part ids of the open rows. */
  openRows: ReadonlySet<string>
  /** The window read of each row opened once, by part id. */
  windows: ReadonlyMap<string, RunSignalWindow>
  openRow: (partId: string, points: number) => void
  closeRow: (partId: string) => void
  regenerate: () => Promise<void>
  /** Reads the detail again (bounded, at most once a second); a failed read keeps the last. */
  reread: () => void
}

const POLL_MS = 2000
const MAX_READS = 30
/** While the server pulls the robot's copy (K15): every 5 s, at most 180 reads (about 15 min). */
const PULL_POLL_MS = 5000
const MAX_PULL_READS = 180
type PollPace = 'writeUp' | 'pull'
const PACES: Readonly<Record<PollPace, { ms: number; reads: number }>> = {
  writeUp: { ms: POLL_MS, reads: MAX_READS },
  pull: { ms: PULL_POLL_MS, reads: MAX_PULL_READS }
}
/** Reads again on demand: never sooner than this after the last read, at most this many. */
const MIN_REREAD_GAP_MS = 1000
export const DETAIL_MAX_REREADS = 30
const MIN_POINTS = 16
const MAX_POINTS = 2000
/** The most signals one window read may name (the route's bound). */
const MAX_SIGNALS = 64

/** The session's length in ms from `started_at`: to `ended_at`, or to `now` while it runs. */
export function recordedSpanMs(detail: RunDetail, now: Date): number {
  const { started_at, ended_at } = detail.summary
  const end = ended_at === null ? now.getTime() : Date.parse(ended_at)
  const span = Math.round(end - Date.parse(started_at))
  return Number.isFinite(span) && span > 0 ? span : 0
}

/** A part's overview signals (a run with no overview: its sample's), in order, once each. */
function signalsOf(detail: RunDetail, partId: string): string[] {
  const part = detail.manifest.parts.find((p) => p.entity_id === partId)
  if (!part) return []
  const names = recordedOverview(detail)
    .filter((row) => row.device_id === part.device_id)
    .map((row) => row.signal)
  return [...new Set(names)].slice(0, MAX_SIGNALS)
}

const boundedPoints = (points: number): number =>
  Math.min(MAX_POINTS, Math.max(MIN_POINTS, Math.round(points) || MIN_POINTS))

interface DetailReads {
  detail: RunDetail | null
  setDetail: (update: (prev: RunDetail | null) => RunDetail | null) => void
  loadFailed: boolean
  exhausted: boolean
  setExhausted: (value: boolean) => void
  reread: () => void
}

/** The reads again on demand of one run: when the last read was issued, how many were made, the
 *  one waiting, the one in flight. */
interface Rereads {
  lastAt: number
  count: number
  timer: ReturnType<typeof setTimeout> | undefined
  controller: AbortController | null
}

const NO_REREADS: Rereads = {
  lastAt: Number.NEGATIVE_INFINITY,
  count: 0,
  timer: undefined,
  controller: null
}

function endRereads(rereads: Rereads): void {
  clearTimeout(rereads.timer)
  rereads.controller?.abort()
}

/** Reads the detail again when asked (P6 review finding 9: a recording's channel newly mapped):
 *  never sooner than `MIN_REREAD_GAP_MS` after the last read, at most `DETAIL_MAX_REREADS` times,
 *  asks made while one waits fold into it; a failed read keeps the last good detail. */
function useDetailRereads(
  projectId: string,
  runId: string,
  setDetail: (next: RunDetail) => void
): { rereads: { current: Rereads }; reread: () => void } {
  const rereads = useRef<Rereads>({ ...NO_REREADS })
  const reread = useCallback(() => {
    const held = rereads.current
    if (held.count >= DETAIL_MAX_REREADS || held.timer !== undefined) return
    const wait = Math.max(0, held.lastAt + MIN_REREAD_GAP_MS - Date.now())
    const timer = setTimeout(() => {
      held.controller?.abort()
      const controller = new AbortController()
      rereads.current = { lastAt: Date.now(), count: held.count + 1, timer: undefined, controller }
      void getRun(projectId, runId, controller.signal).then(
        (next) => {
          if (!controller.signal.aborted) setDetail(next)
        },
        () => undefined
      )
    }, wait)
    rereads.current = { ...held, timer }
  }, [projectId, runId, setDetail])
  return { rereads, reread }
}

/** The pace a detail asks for: the write-up's while it is being written (it wins), the pull's
 *  while the server is at the robot copy's pull, else none. */
function paceOf(detail: RunDetail): PollPace | null {
  if (detail.write_up?.state === 'writing') return 'writeUp'
  return robotPullActive(detail.recording?.robot) ? 'pull' : null
}

interface PollHooks {
  read: (signal: AbortSignal) => Promise<RunDetail>
  onRead: () => void
  onDetail: (next: RunDetail) => void
  onLoadFailed: () => void
  onExhausted: () => void
}

/** One run's poll: the first read, then one timer at a time at the pace the last detail asks for,
 *  each pace within its own bound of reads (the first read counts in both). */
interface DetailPoll {
  start: () => void
  /** A detail read on demand: starts the pull's poll when it shows a pull and none is waiting. */
  nudge: (next: RunDetail) => void
  stop: () => void
}

function createDetailPoll(hooks: PollHooks): DetailPoll {
  const controller = new AbortController()
  let reads: Readonly<Record<PollPace, number>> = { writeUp: 1, pull: 1 }
  let timer: ReturnType<typeof setTimeout> | undefined
  let idle = false
  const schedule = (pace: PollPace): void => {
    idle = reads[pace] >= PACES[pace].reads
    if (idle) return hooks.onExhausted()
    reads = { ...reads, [pace]: reads[pace] + 1 }
    timer = setTimeout(() => read(pace), PACES[pace].ms)
  }
  const follow = (next: RunDetail): void => {
    const pace = paceOf(next)
    if (pace === null) idle = true
    else schedule(pace)
  }
  function read(pace: PollPace | null): void {
    idle = false
    hooks.onRead()
    void hooks.read(controller.signal).then(
      (next) => {
        if (controller.signal.aborted) return
        hooks.onDetail(next)
        follow(next)
      },
      () => {
        if (controller.signal.aborted) return
        if (pace !== null) return schedule(pace)
        idle = true
        hooks.onLoadFailed()
      }
    )
  }
  return {
    start: () => read(null),
    nudge: (next) => {
      if (idle && !controller.signal.aborted && paceOf(next) === 'pull') follow(next)
    },
    stop: () => {
      controller.abort()
      clearTimeout(timer)
    }
  }
}

/** The first read and the polls while SOL writes or the server pulls; `reread` reads it again on
 *  demand (and a read again that shows a pull begun starts the pull's poll). */
function useDetailReads(projectId: string, runId: string): DetailReads {
  const [detail, setDetail] = useState<RunDetail | null>(null)
  const [loadFailed, setLoadFailed] = useState(false)
  const [exhausted, setExhausted] = useState(false)
  const poll = useRef<DetailPoll | null>(null)
  const onReread = useCallback((next: RunDetail): void => {
    setDetail(next)
    poll.current?.nudge(next)
  }, [])
  // A ref (named so: the hook hands back its own `useRef`), written only in the effect below.
  const { rereads: rereadsRef, reread } = useDetailRereads(projectId, runId, onReread)
  useEffect(() => {
    rereadsRef.current = { ...NO_REREADS }
    const current = createDetailPoll({
      read: (signal) => getRun(projectId, runId, signal),
      onRead: () => {
        rereadsRef.current = { ...rereadsRef.current, lastAt: Date.now() }
      },
      onDetail: setDetail,
      onLoadFailed: () => setLoadFailed(true),
      onExhausted: () => setExhausted(true)
    })
    poll.current = current
    current.start()
    return () => {
      current.stop()
      endRereads(rereadsRef.current)
    }
  }, [projectId, runId, rereadsRef])
  return { detail, setDetail, loadFailed, exhausted, setExhausted, reread }
}

interface RowReads {
  openRows: ReadonlySet<string>
  windows: ReadonlyMap<string, RunSignalWindow>
  openRow: (partId: string, points: number) => void
  closeRow: (partId: string) => void
}

/** The open rows and their one window read each. */
function useRowReads(projectId: string, runId: string, detail: RunDetail | null): RowReads {
  const [openRows, setOpenRows] = useState<ReadonlySet<string>>(new Set())
  const [windows, setWindows] = useState<ReadonlyMap<string, RunSignalWindow>>(new Map())
  const asked = useRef<ReadonlySet<string>>(new Set())
  const controller = useRef(new AbortController())
  useEffect(() => {
    const reads = new AbortController()
    controller.current = reads
    return () => reads.abort()
  }, [])
  const forget = (partId: string): void => {
    asked.current = new Set([...asked.current].filter((id) => id !== partId))
  }
  const openRow = (partId: string, points: number): void => {
    if (!detail) return
    setOpenRows((prev) => new Set(prev).add(partId))
    if (asked.current.has(partId)) return
    asked.current = new Set(asked.current).add(partId)
    const { signal } = controller.current
    // The whole run: from the window's origin, with no `to_ms`, so the server ends at the run's own
    // end (a client end, from ms-truncated times, can fall 1 ms short and miss the overview).
    const ask = {
      partIds: [partId],
      signals: signalsOf(detail, partId),
      fromMs: 0,
      points: boundedPoints(points)
    }
    void getRunWindow(projectId, runId, ask, signal).then(
      (read) => {
        if (!signal.aborted) setWindows((prev) => new Map(prev).set(partId, read))
      },
      () => forget(partId)
    )
  }
  const closeRow = (partId: string): void =>
    setOpenRows((prev) => new Set([...prev].filter((id) => id !== partId)))
  return { openRows, windows, openRow, closeRow }
}

function phaseOf(detail: RunDetail | null, exhausted: boolean): WriteUpPhase {
  const state = detail?.write_up?.state
  if (state === 'written') return 'written'
  if (state === 'writing') return exhausted ? 'failed' : 'writing'
  return exhausted ? 'failed' : 'none'
}

/** Everything the session view of one run reads. */
export function useRecordedSession(projectId: string, runId: string): RecordedSessionState {
  const { detail, setDetail, loadFailed, exhausted, setExhausted, reread } = useDetailReads(
    projectId,
    runId
  )
  const rows = useRowReads(projectId, runId, detail)
  const [regenerating, setRegenerating] = useState(false)
  const [regenerateFailed, setRegenerateFailed] = useState(false)
  const regenerate = useCallback(async (): Promise<void> => {
    setRegenerating(true)
    setRegenerateFailed(false)
    try {
      const { write_up } = await regenerateWriteUp(projectId, runId)
      setDetail((prev) => (prev ? { ...prev, write_up } : prev))
      setExhausted(false)
    } catch {
      setExhausted(true)
      setRegenerateFailed(true)
    } finally {
      setRegenerating(false)
    }
  }, [projectId, runId, setDetail, setExhausted])
  return {
    detail,
    loadFailed,
    phase: phaseOf(detail, exhausted),
    regenerating,
    regenerateFailed,
    ...rows,
    regenerate,
    reread
  }
}
