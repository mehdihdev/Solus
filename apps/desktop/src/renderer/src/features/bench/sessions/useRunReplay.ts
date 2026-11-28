/**
 * Replay of a recorded session (spec 1.15 V7; live-bench.md §11a). [Replay] plays from the
 * playhead at 1x: a 100 ms timer moves it. The run's windows read a ring of this run's own
 * (`createBenchSampleRing`), never the live one: it is fed by window reads of 15 s ahead of the
 * playhead, one per part, 2,000 points, each bucket's mid value `(lo + hi) / 2` at its time, handed
 * to the ring as the playhead passes it. A seek backwards resets the ring; a pause stops the reads.
 * The playhead counts from `started_at`; a read is asked on the window's own origin
 * (`originLeadMs` earlier) and its answer placed back through its `t0`.
 *
 * The paused read (P6, V14): while the windows show and the replay is paused (Replay was pressed
 * once, or a converted recording's windows show on open), a seek resets the ring and, once the
 * playhead has settled, reads one window around it (one read a part) and feeds the ring up to it,
 * so a paused window shows its values at that moment. Pressing Replay drops a paused read still
 * in flight and reads ahead from the playhead as before.
 */
import { useEffect, useState, type Dispatch, type SetStateAction } from 'react'
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import { createBenchSampleRing, type BenchSampleRing } from '../data/benchSampleRing'
import { getRunWindow, type RunDetail, type RunSignalWindow } from '../runs/runsApi'
import { originLeadMs } from './recordedSessionModel'

export const REPLAY_TICK_MS = 100
export const REPLAY_AHEAD_MS = 15_000
export const REPLAY_POINTS = 2000
/** A paused read asks this much before and after the playhead. */
export const REPLAY_AROUND_MS = 5000
/** A paused seek is read once the playhead has stayed this long (a drag reads once). */
export const REPLAY_SEEK_SETTLE_MS = 150
/** The next chunk is read once less than this is read ahead of the playhead. */
const REPLAY_REFILL_MS = 5000
/** The most signals one window read may name (the route's bound). */
const MAX_SIGNALS = 64

export interface RunReplayArgs {
  projectId: string
  detail: RunDetail
  spanMs: number
  playheadMs: number
  setPlayhead: Dispatch<SetStateAction<number>>
  /** The run's windows show before Replay (a converted recording, Q14(a)): a paused seek reads. */
  windowsOnOpen?: boolean
}

export interface RunReplay {
  /** This run's ring: the replayed windows read it through `BenchRingContext`. */
  ring: BenchSampleRing
  playing: boolean
  /** Replay was pressed once: its windows stay shown while it is paused. */
  started: boolean
  play: () => void
  pause: () => void
}

interface BufferedSeries {
  partId: string | null
  deviceId: string
  signal: string
  unit: string | null
  /** Ms from the run's start, oldest first. */
  points: ReadonlyArray<{ ms: number; v: number }>
}

interface ReplayTarget {
  partId: string
  /** The part's overview signals; none: every signal the route holds for it. */
  signals: string[]
}

const keyOf = (deviceId: string, signal: string): string => `${deviceId}\u0000${signal}`

/** The points of a window's series on the run's axis, as bucket mid values. */
function midPoints(
  series: RunSignalWindow['series'][number],
  offset: number
): { ms: number; v: number }[] {
  return series.t_ms
    .map((t, i) => ({ ms: offset + t, v: (series.lo[i] + series.hi[i]) / 2 }))
    .filter((point) => Number.isFinite(point.ms) && Number.isFinite(point.v))
}

/** One ring frame per device from the points now due. */
function deviceFrames(due: readonly BufferedSeries[], t0: number): BenchDeviceRecent[] {
  const devices = new Map<string, BenchDeviceRecent>()
  for (const series of due) {
    const held = devices.get(series.deviceId)
    const signal = {
      signal: series.signal,
      points: series.points.map(({ ms, v }) => ({
        timestamp: new Date(t0 + ms).toISOString(),
        value: v,
        unit: series.unit
      }))
    }
    devices.set(series.deviceId, {
      device_id: series.deviceId,
      resolved_entity_id: held?.resolved_entity_id ?? series.partId,
      signals: [...(held?.signals ?? []), signal]
    })
  }
  return [...devices.values()]
}

/** What has been read ahead of the playhead, and the one chunk of reads in flight. */
class ReplayBuffer {
  private series = new Map<string, BufferedSeries>()
  private reads: AbortController | null = null
  private last = Number.NEGATIVE_INFINITY
  /** Ms from the run's start up to which the recording has been read. */
  readTo = 0
  /** The parts the buffer was last read for (`targetsKey`); null before any read. */
  readKey: string | null = null

  constructor(
    readonly ring: BenchSampleRing,
    private readonly scope: string,
    private readonly t0: number
  ) {}

  get reading(): boolean {
    return this.reads !== null
  }

  begin(): AbortSignal {
    this.reads = new AbortController()
    return this.reads.signal
  }

  /** The playhead the buffer last followed (or was seeked to). */
  get at(): number {
    return this.last
  }

  /** A chunk's reads settled: the recording is read up to `to`, unless a seek dropped them. */
  end(signal: AbortSignal, to: number): boolean {
    if (this.reads?.signal !== signal) return false
    this.reads = null
    this.readTo = to
    return true
  }

  /** A paused seek: everything held is dropped and the buffer starts again at `at`. */
  seek(at: number): void {
    this.restart(at)
    this.last = at
  }

  /** What a settled read holds up to the playhead is fed now, not at the next move. */
  catchUp(): void {
    this.feed(this.last)
  }

  cancel(): void {
    this.reads?.abort()
    this.reads = null
  }

  take(window: RunSignalWindow): void {
    const offset = window.t0 === null ? 0 : Date.parse(window.t0) - this.t0
    const next = new Map(this.series)
    for (const row of window.series) {
      const key = keyOf(row.device_id, row.signal)
      const held = next.get(key)?.points ?? []
      next.set(key, {
        partId: row.part_id,
        deviceId: row.device_id,
        signal: row.signal,
        unit: row.unit,
        points: [...held, ...midPoints(row, offset)]
      })
    }
    this.series = next
  }

  /** The playhead moved: back (a seek) starts again from it; then what it passed is fed. */
  follow(playheadMs: number): void {
    if (playheadMs < this.last) this.restart(playheadMs)
    this.last = playheadMs
    this.feed(playheadMs)
  }

  private restart(at: number): void {
    this.cancel()
    this.series = new Map()
    this.readTo = at
    this.ring.reset()
  }

  private feed(playheadMs: number): void {
    const due: BufferedSeries[] = []
    const kept = new Map<string, BufferedSeries>()
    for (const [key, series] of this.series) {
      const passed = series.points.filter((point) => point.ms <= playheadMs)
      if (passed.length > 0) due.push({ ...series, points: passed })
      kept.set(key, { ...series, points: series.points.filter((point) => point.ms > playheadMs) })
    }
    this.series = kept
    if (due.length > 0) this.ring.ingest(this.scope, deviceFrames(due, this.t0), Date.now())
  }
}

/** Every part of the run with what to read of it. */
function replayTargets(detail: RunDetail): ReplayTarget[] {
  const overview = detail.manifest.overview ?? []
  const seen = new Set<string>()
  return detail.manifest.parts.flatMap((part) => {
    if (seen.has(part.entity_id)) return []
    seen.add(part.entity_id)
    const names = overview.filter((row) => row.device_id === part.device_id).map((r) => r.signal)
    return [{ partId: part.entity_id, signals: [...new Set(names)].slice(0, MAX_SIGNALS) }]
  })
}

/** The set of parts a read asks: a part newly mapped changes it (finding 2, P6 review round 2). */
const targetsKey = (detail: RunDetail): string =>
  JSON.stringify(replayTargets(detail).map((target) => target.partId))

interface AheadArgs {
  projectId: string
  detail: RunDetail
  buffer: ReplayBuffer
  playheadMs: number
  spanMs: number
}

/** One chunk of reads from `from` to `to`, one a part; true once they settled undropped. */
function readRange(
  args: AheadArgs,
  targets: ReplayTarget[],
  from: number,
  to: number
): Promise<boolean> {
  const { projectId, detail, buffer } = args
  const signal = buffer.begin()
  // The route counts from the window's origin, `lead` ms before started_at; `take` maps back.
  const lead = originLeadMs(detail)
  const reads = targets.map(({ partId, signals }) => {
    const ask = { partIds: [partId], ...(signals.length > 0 ? { signals } : {}) }
    return getRunWindow(
      projectId,
      detail.summary.id,
      { ...ask, fromMs: from + lead, toMs: to + lead, points: REPLAY_POINTS },
      signal
    ).then((window) => {
      if (!signal.aborted) buffer.take(window)
    })
  })
  return Promise.allSettled(reads).then(() => buffer.end(signal, to))
}

/** Reads the next chunk, up to 15 s ahead of the playhead, once too little is read ahead. */
function readAhead(args: AheadArgs): void {
  const { detail, buffer, playheadMs, spanMs } = args
  const from = Math.round(Math.max(buffer.readTo, playheadMs))
  const to = Math.round(Math.min(spanMs, playheadMs + REPLAY_AHEAD_MS))
  const targets = replayTargets(detail)
  if (buffer.reading || from - playheadMs >= REPLAY_REFILL_MS || to <= from) return
  if (targets.length === 0) return
  void readRange(args, targets, from, to)
}

/** The paused read: the buffer starts again at the playhead and reads one window around it. */
function readAround(args: AheadArgs): void {
  const { detail, buffer, playheadMs, spanMs } = args
  buffer.seek(playheadMs)
  buffer.readKey = targetsKey(detail)
  const from = Math.round(Math.max(0, playheadMs - REPLAY_AROUND_MS))
  const to = Math.round(Math.min(spanMs, playheadMs + REPLAY_AROUND_MS))
  const targets = replayTargets(detail)
  if (to <= from || targets.length === 0) return
  void readRange(args, targets, from, to).then((settled) => {
    if (settled) buffer.catchUp()
  })
}

/** Follows the playhead: reads ahead while playing; while paused with the windows shown, a seek,
 *  or a change in the run's parts (one newly mapped), is read around the playhead once it has
 *  settled. Before either, the buffer does not follow: windows shown later (the topics read
 *  answered after the run detail) still read at 0. */
function usePlayheadReads(args: AheadArgs & { playing: boolean; readsPaused: boolean }): void {
  const { projectId, detail, buffer, playheadMs, spanMs, playing, readsPaused } = args
  useEffect(() => {
    const reads = { projectId, detail, buffer, playheadMs, spanMs }
    if (!playing && !readsPaused) return undefined
    const key = targetsKey(detail)
    if (!playing && (playheadMs !== buffer.at || key !== buffer.readKey)) {
      const timer = setTimeout(() => readAround(reads), REPLAY_SEEK_SETTLE_MS)
      return () => clearTimeout(timer)
    }
    buffer.follow(playheadMs)
    if (playing) {
      // Only a first Play claims the key: a part mapped while playing is not read at the playhead
      // (its points come with the next chunk), so the next pause reads around it once (D2, round 3).
      buffer.readKey ??= key
      readAhead(reads)
    }
    return undefined
  }, [buffer, playheadMs, playing, readsPaused, projectId, detail, spanMs])
}

/** The 1x clock: the playhead moves while playing, up to the end of the run. */
function usePlayClock(
  playing: boolean,
  spanMs: number,
  setPlayhead: RunReplayArgs['setPlayhead']
): void {
  useEffect(() => {
    if (!playing) return
    const timer = setInterval(
      () => setPlayhead((at) => Math.min(spanMs, at + REPLAY_TICK_MS)),
      REPLAY_TICK_MS
    )
    return () => clearInterval(timer)
  }, [playing, spanMs, setPlayhead])
}

export function useRunReplay(args: RunReplayArgs): RunReplay {
  const { projectId, detail, spanMs, playheadMs, setPlayhead, windowsOnOpen = false } = args
  const [buffer] = useState(
    () =>
      new ReplayBuffer(
        createBenchSampleRing(),
        `replay:${detail.summary.id}`,
        Date.parse(detail.summary.started_at)
      )
  )
  const [playing, setPlaying] = useState(false)
  const [started, setStarted] = useState(false)
  // The end of the run pauses the replay (state adjusted while rendering, not in an effect).
  if (playing && playheadMs >= spanMs) setPlaying(false)
  usePlayClock(playing, spanMs, setPlayhead)
  const readsPaused = started || windowsOnOpen
  usePlayheadReads({ projectId, detail, buffer, playheadMs, spanMs, playing, readsPaused })
  useEffect(() => () => buffer.cancel(), [buffer])
  const play = (): void => {
    // A paused read still in flight is dropped: playing reads ahead from the playhead.
    buffer.cancel()
    if (playheadMs >= spanMs) setPlayhead(0)
    setStarted(true)
    setPlaying(true)
  }
  const pause = (): void => {
    buffer.cancel()
    setPlaying(false)
  }
  return { ring: buffer.ring, playing, started, play, pause }
}
