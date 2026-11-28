/**
 * What a replayed window knows of the run's video (SOLUSDEV-330 P5, spec 1.15 RV1), read from the
 * provider in `RecordedVideoContext`; outside it (the live bench) every camera reads null. A camera
 * under Replay plays the segment covering the playhead on a canvas: it reads the frames route 2 s
 * at a time ahead of the playhead (times from `started_at`, the route's own origin), decodes
 * forward from the key unit and resets on a seek (a move back, or out of what was read), which
 * clears the canvas at once. Nothing here opens a camera or sends anything.
 */
import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type RefObject
} from 'react'
import type { SensorReference } from '../runs/runsApi'
import type { VideoFrameLike } from './cameraSource'
import { decodeFrameBody, fetchRecordedFrames } from './recordedFrames'
import { browserRecordedVideoDeps, createRecordedVideo, type RecordedVideo } from './recordedVideo'

export interface RecordedVideoValue {
  projectId: string
  runId: string
  /** `summary.started_at`: the frames route's times and the playhead count from it. */
  startedAt: string
  /** The visible manifest's sensor rows. */
  sensors: readonly SensorReference[]
  playheadMs: number
}

export const RecordedVideoContext = createContext<RecordedVideoValue | null>(null)

const rvcFrom = (row: SensorReference): number => Date.parse(row.segment?.from_at ?? row.timestamp)

/** The camera rows of `deviceId`, in time order; null outside a provider. */
export function useRecordedVideo(deviceId: string | null): readonly SensorReference[] | null {
  const value = useContext(RecordedVideoContext)
  const sensors = value?.sensors ?? null
  return useMemo(() => {
    if (sensors === null) return null
    return sensors
      .filter((s) => s.kind === 'camera' && s.device_id === deviceId)
      .sort((a, b) => rvcFrom(a) - rvcFrom(b))
  }, [sensors, deviceId])
}

/** How far ahead of the playhead one read reaches. */
export const RECORDED_AHEAD_MS = 2000
/** The next read starts once the playhead is this close to the last read's end. */
const RVC_REFILL_MS = 1000

interface RvcReads {
  video: RecordedVideo | null
  artifactId: string | null
  fromMs: number
  toMs: number
  busy: boolean
  failed: boolean
  abort: AbortController | null
  /** The playhead the last step saw: a move before it is a seek. */
  lastAtMs: number
}

const RVC_NONE: RvcReads = {
  video: null,
  artifactId: null,
  fromMs: 0,
  toMs: 0,
  busy: false,
  failed: false,
  abort: null,
  lastAtMs: 0
}

/**
 * The video segment covering the playhead: the latest one that began at or before it; else the
 * first that begins within one read ahead of it (the first seconds of a recording).
 */
function rvcCovering(
  rows: readonly SensorReference[],
  value: RecordedVideoValue
): SensorReference | null {
  const at = Date.parse(value.startedAt) + value.playheadMs
  const from = (row: SensorReference): number => Date.parse(row.segment?.from_at ?? '')
  const segments = rows.filter((row) => row.segment != null)
  const covering = segments.filter(
    (row) => from(row) <= at && at <= Date.parse(row.segment?.to_at ?? '')
  )
  const ahead = segments.find((row) => at < from(row) && from(row) <= at + RECORDED_AHEAD_MS)
  return covering[covering.length - 1] ?? ahead ?? null
}

type RvcStep = { kind: 'seek' | 'ahead'; fromMs: number; toMs: number } | { kind: 'none' }

/**
 * A seek when the playhead left what was read or moved back, the next 2 s near the end of the
 * read, else nothing.
 */
function rvcStep(reads: RvcReads, video: RecordedVideo, artifactId: string, at: number): RvcStep {
  const fresh = reads.video !== video || reads.artifactId !== artifactId
  if (fresh || at < reads.lastAtMs || at < reads.fromMs || at > reads.toMs)
    return { kind: 'seek', fromMs: at, toMs: at + RECORDED_AHEAD_MS }
  if (reads.busy || reads.failed || at < reads.toMs - RVC_REFILL_MS) return { kind: 'none' }
  return { kind: 'ahead', fromMs: reads.toMs, toMs: reads.toMs + RECORDED_AHEAD_MS }
}

/** What the canvas reads of a frame beyond `VideoFrameLike`: a real `VideoFrame` has both. */
type RvcFrame = VideoFrameLike & { readonly displayWidth?: number; readonly displayHeight?: number }

/** The picture's size: the visible rect, else the display size, else the coded size. */
function rvcSize(frame: RvcFrame): { width: number; height: number } {
  if (frame.visibleRect) return frame.visibleRect
  if (frame.displayWidth && frame.displayHeight)
    return { width: frame.displayWidth, height: frame.displayHeight }
  return { width: frame.codedWidth, height: frame.codedHeight }
}

/** Draws the frame's visible rect at its own size (a `VideoFrame` paints its visible rect). */
function rvcDraw(canvas: HTMLCanvasElement | null, frame: RvcFrame): void {
  const context = canvas?.getContext('2d') ?? null
  if (!canvas || !context) return
  const { width, height } = rvcSize(frame)
  if (canvas.width !== width) canvas.width = width
  if (canvas.height !== height) canvas.height = height
  context.drawImage(frame as unknown as CanvasImageSource, 0, 0, width, height)
}

/** A seek clears the picture at once: no old frame stays beside a new time. */
function rvcClear(canvas: HTMLCanvasElement | null): void {
  canvas?.getContext('2d')?.clearRect(0, 0, canvas.width, canvas.height)
}

/**
 * One decoder while the window replays a camera, closed when it stops. It lives in a ref the
 * play effect reads: that effect runs after this one in the same commit and lists `active` too,
 * so it steps with the new decoder at once (no second render to carry it).
 */
function useRvcVideo(
  active: boolean,
  canvas: RefObject<HTMLCanvasElement | null>,
  onFailed: () => void
): RefObject<RecordedVideo | null> {
  const video = useRef<RecordedVideo | null>(null)
  useEffect(() => {
    if (!active) return
    const made = createRecordedVideo(
      browserRecordedVideoDeps(),
      (frame) => rvcDraw(canvas.current, frame),
      onFailed
    )
    video.current = made
    return () => {
      made.close()
      video.current = null
    }
  }, [active, canvas, onFailed])
  return video
}

export interface RecordedPlayback {
  /** A read or the decoder failed since the last seek. */
  failed: boolean
}

/** Plays the recorded video of `deviceId` at the provider's playhead on `canvas`. */
export function useRecordedPlayback(
  deviceId: string | null,
  canvas: RefObject<HTMLCanvasElement | null>
): RecordedPlayback {
  const value = useContext(RecordedVideoContext)
  const rows = useRecordedVideo(deviceId)
  // A failed read clears on a seek; a failed decoder stays failed while the window replays.
  const [failed, setFailed] = useState(false)
  const [decoderFailed, setDecoderFailed] = useState(false)
  const onFailed = useMemo(() => () => setDecoderFailed(true), [])
  const active = rows !== null && deviceId !== null
  const decoder = useRvcVideo(active, canvas, onFailed)
  const reads = useRef<RvcReads>(RVC_NONE)
  const artifactId = value && rows ? (rvcCovering(rows, value)?.artifact_id ?? null) : null
  useEffect(() => {
    const video = decoder.current
    if (!active || !video || !value) return
    const args = { reads, video, value, canvas: canvas.current, setFailed }
    if (artifactId === null) rvcLeave(args)
    else rvcPlay({ ...args, artifactId })
  }, [active, decoder, value, artifactId, canvas])
  useEffect(() => () => reads.current.abort?.abort(), [])
  return { failed: failed || decoderFailed }
}

interface RvcPlayArgs {
  reads: { current: RvcReads }
  video: RecordedVideo
  value: RecordedVideoValue
  canvas: HTMLCanvasElement | null
  setFailed: (failed: boolean) => void
}

/** A seek: the read in flight is dropped, the decoder forgets its frames, the canvas clears. */
function rvcSeek({ reads, video, canvas, setFailed }: RvcPlayArgs): void {
  reads.current.abort?.abort()
  if (reads.current.video === video) video.reset()
  rvcClear(canvas)
  setFailed(false)
}

/** The playhead left every segment: a seek, with nothing to read. */
function rvcLeave(args: RvcPlayArgs): void {
  if (args.reads.current.artifactId === null) return
  rvcSeek(args)
  args.reads.current = { ...RVC_NONE, video: args.video }
}

/** One step of the playhead inside a segment: a seek or the next read, then the nearest frame. */
function rvcPlay(args: RvcPlayArgs & { artifactId: string }): void {
  const { reads, video, value, artifactId } = args
  const at = value.playheadMs
  const step = rvcStep(reads.current, video, artifactId, at)
  if (step.kind === 'seek') {
    rvcSeek(args)
    reads.current = { ...RVC_NONE, video, artifactId, fromMs: step.fromMs, toMs: step.fromMs }
  }
  if (step.kind !== 'none') {
    reads.current = { ...reads.current, toMs: step.toMs }
    rvcRead({ ...args, step })
  }
  reads.current = { ...reads.current, lastAtMs: at }
  video.show((Date.parse(value.startedAt) + at) * 1000)
}

interface RvcReadArgs extends RvcPlayArgs {
  artifactId: string
  step: { fromMs: number; toMs: number }
}

/** One read of the frames route, fed to the decoder unless a seek or unmount aborted it. */
function rvcRead({ reads, video, value, artifactId, step, setFailed }: RvcReadArgs): void {
  const abort = new AbortController()
  reads.current = { ...reads.current, busy: true, abort }
  const ask = { fromMs: step.fromMs, toMs: step.toMs }
  fetchRecordedFrames(value.projectId, value.runId, artifactId, ask, { signal: abort.signal })
    .then((body) => {
      if (!abort.signal.aborted) video.feed(decodeFrameBody(body).units)
    })
    .catch(() => {
      if (abort.signal.aborted || reads.current.abort !== abort) return
      reads.current = { ...reads.current, failed: true }
      setFailed(true)
    })
    .finally(() => {
      if (reads.current.abort === abort)
        reads.current = { ...reads.current, busy: false, abort: null }
    })
}
