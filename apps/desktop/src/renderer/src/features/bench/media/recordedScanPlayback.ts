/**
 * What a replayed lidar window knows of the run's scans (SOLUSDEV-330 P6; spec 1.15 "The scans
 * route"), read from the provider in `RecordedScanContext`; outside it (the live bench) every
 * lidar reads null. A lidar under Replay reads the segment covering the playhead 2 s at a time
 * ahead of it (times from `started_at`, the route's own origin) and answers the scan nearest the
 * playhead with the rate its capture times give; a seek (a move back, or out of what was read)
 * clears it at once. Nothing here opens a device or sends anything.
 */
import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type SetStateAction
} from 'react'
import type { RecordingChannel } from '../recordings/recordingApi'
import type { SensorReference } from '../runs/runsApi'
import { scanRateHz, type LidarScan } from '../windows/lidarScan'
import { decodeScanBody, fetchRecordedScans } from './recordedScans'
import { RECORDED_AHEAD_MS, type RecordedVideoValue } from './recordedVideoPlayback'

export interface RecordedScanValue extends RecordedVideoValue {
  /** The converted recording's channels (its topics read); empty for any other run. */
  channels: readonly RecordingChannel[]
}

export const RecordedScanContext = createContext<RecordedScanValue | null>(null)

/** The recorded topic of `deviceId` from the topics read; null outside a provider or unknown. */
export function useRecordedTopic(deviceId: string | null): string | null {
  const channels = useContext(RecordedScanContext)?.channels ?? null
  return channels?.find((c) => c.deviceId === deviceId)?.topic ?? null
}

export interface RecordedScanPlayback {
  /** The scan nearest the playhead, else null (before the first read lands, after a seek). */
  scan: LidarScan | null
  /** Scans a second from the read scans' capture times, else null. */
  rateHz: number | null
}

/** The next read starts once the playhead is this close to the last read's end. */
const RSC_REFILL_MS = 1000
/** The most scans kept across reads (6 s at 10 a second). */
const RSC_KEEP = 64

interface RscReads {
  artifactId: string | null
  fromMs: number
  toMs: number
  busy: boolean
  failed: boolean
  abort: AbortController | null
  /** The playhead the last step saw: a move before it is a seek. */
  lastAtMs: number
}

interface RscHeld {
  artifactId: string | null
  scans: readonly LidarScan[]
}

const RSC_NONE: RscReads = {
  artifactId: null,
  fromMs: 0,
  toMs: 0,
  busy: false,
  failed: false,
  abort: null,
  lastAtMs: 0
}
const RSC_EMPTY: RscHeld = { artifactId: null, scans: [] }

const rscFrom = (row: SensorReference): number => Date.parse(row.segment?.from_at ?? row.timestamp)

/** The lidar rows of `deviceId` that hold a segment, in time order. */
function rscRows(sensors: readonly SensorReference[], deviceId: string | null): SensorReference[] {
  return sensors
    .filter((s) => s.kind === 'lidar' && s.device_id === deviceId && s.segment != null)
    .sort((a, b) => rscFrom(a) - rscFrom(b))
}

/** The segment covering the playhead, else the first within one read ahead of it. */
function rscCovering(
  rows: readonly SensorReference[],
  value: RecordedScanValue
): SensorReference | null {
  const at = Date.parse(value.startedAt) + value.playheadMs
  const to = (row: SensorReference): number => Date.parse(row.segment?.to_at ?? '')
  const covering = rows.filter((row) => rscFrom(row) <= at && at <= to(row))
  const ahead = rows.find((row) => at < rscFrom(row) && rscFrom(row) <= at + RECORDED_AHEAD_MS)
  return covering[covering.length - 1] ?? ahead ?? null
}

/** The scans read so far, then the new ones after the last (reads may meet at an end). */
function rscMerge(held: readonly LidarScan[], read: readonly LidarScan[]): LidarScan[] {
  const last = held[held.length - 1]?.at ?? Number.NEGATIVE_INFINITY
  return [...held, ...read.filter((scan) => scan.at > last)].slice(-RSC_KEEP)
}

function rscNearest(scans: readonly LidarScan[], atMs: number): LidarScan | null {
  let best: LidarScan | null = null
  for (const scan of scans)
    if (best === null || Math.abs(scan.at - atMs) < Math.abs(best.at - atMs)) best = scan
  return best
}

interface RscArgs {
  reads: { current: RscReads }
  value: RecordedScanValue
  artifactId: string
  setHeld: Dispatch<SetStateAction<RscHeld>>
}

/** One read of the scans route from `fromMs`, kept unless a seek or unmount aborted it. */
function rscRead({ reads, value, artifactId, setHeld }: RscArgs, fromMs: number): void {
  const abort = new AbortController()
  const toMs = fromMs + RECORDED_AHEAD_MS
  reads.current = { ...reads.current, toMs, busy: true, abort }
  const ask = { fromMs, toMs }
  fetchRecordedScans(value.projectId, value.runId, artifactId, ask, { signal: abort.signal })
    .then((body) => {
      if (abort.signal.aborted) return
      const { scans } = decodeScanBody(body)
      setHeld((prev) =>
        prev.artifactId === artifactId ? { artifactId, scans: rscMerge(prev.scans, scans) } : prev
      )
    })
    .catch(() => {
      if (!abort.signal.aborted && reads.current.abort === abort)
        reads.current = { ...reads.current, failed: true }
    })
    .finally(() => {
      if (reads.current.abort === abort)
        reads.current = { ...reads.current, busy: false, abort: null }
    })
}

const rscIsSeek = (reads: RscReads, artifactId: string, at: number): boolean =>
  reads.artifactId !== artifactId || at < reads.lastAtMs || at < reads.fromMs || at > reads.toMs

/** One step of the playhead inside a segment: a seek or the next read. */
function rscStep(args: RscArgs): void {
  const { reads, artifactId, setHeld } = args
  const at = args.value.playheadMs
  if (rscIsSeek(reads.current, artifactId, at)) {
    reads.current.abort?.abort()
    setHeld({ artifactId, scans: [] })
    reads.current = { ...RSC_NONE, artifactId, fromMs: at, toMs: at }
    rscRead(args, at)
  } else if (!reads.current.busy && !reads.current.failed) {
    if (at >= reads.current.toMs - RSC_REFILL_MS) rscRead(args, reads.current.toMs)
  }
  reads.current = { ...reads.current, lastAtMs: at }
}

/** The playhead left every segment: drop what was read. */
function rscLeave(reads: { current: RscReads }, setHeld: RscArgs['setHeld']): void {
  if (reads.current.artifactId === null) return
  reads.current.abort?.abort()
  reads.current = RSC_NONE
  setHeld(RSC_EMPTY)
}

/** The recorded scans of `deviceId` at the provider's playhead; null outside a provider and for
 *  a device the run holds no lidar segment of. */
export function useRecordedScan(deviceId: string | null): RecordedScanPlayback | null {
  const value = useContext(RecordedScanContext)
  const sensors = value?.sensors ?? null
  const rows = useMemo(() => (sensors ? rscRows(sensors, deviceId) : []), [sensors, deviceId])
  const [held, setHeld] = useState<RscHeld>(RSC_EMPTY)
  const reads = useRef<RscReads>(RSC_NONE)
  const artifactId = value ? (rscCovering(rows, value)?.artifact_id ?? null) : null
  useEffect(() => {
    if (!value) return
    if (artifactId === null) rscLeave(reads, setHeld)
    else rscStep({ reads, value, artifactId, setHeld })
  }, [value, artifactId])
  useEffect(() => () => reads.current.abort?.abort(), [])
  if (value === null || rows.length === 0) return null
  const scans = held.artifactId === artifactId ? held.scans : []
  const atMs = Date.parse(value.startedAt) + value.playheadMs
  return { scan: rscNearest(scans, atMs), rateHz: scanRateHz(scans.map((scan) => scan.at)) }
}
