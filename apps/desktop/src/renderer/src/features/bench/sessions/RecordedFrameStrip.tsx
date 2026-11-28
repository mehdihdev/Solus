/**
 * A camera row's frame strip (SOLUSDEV-330 P5, spec 1.15 RV2; live-bench.md §11a): one 26 px
 * canvas of slots every 48 px across the track, at most 32. Each slot shows the key unit at or
 * before its time (a slot before its segment's start, the segment starting inside its span, asks
 * at that start), read from the frames route with `from_ms` alone (times from `started_at`), at
 * most 4 reads in flight, each artifact and time read once, decoded and drawn scaled into its slot.
 * The slot nearest a finding's first occurrence is bordered in `--err` and carries its F tag. A
 * read that fails leaves its slot empty; the rest still draw. A converted recording's image
 * segment (P6, codec byte 1 or 2) gives one picture a slot through the same decode the camera
 * window plays with (`recordedVideo.decodeKeyFrame`: the injected `createImageBitmap`).
 */
import { useEffect, useLayoutEffect, useRef, useState, type JSX, type RefObject } from 'react'
import { FindingTag } from '../findings/FindingTag'
import type { VideoFrameLike } from '../media/cameraSource'
import { decodeFrameBody, fetchRecordedFrames, type RecordedUnit } from '../media/recordedFrames'
import {
  browserRecordedVideoDeps,
  decodeKeyFrame,
  type RecordedVideoDeps
} from '../media/recordedVideo'
import type { SensorReference } from '../runs/runsApi'
import type { RecordedTimelineTag } from './RecordedTimeline'

export interface FrameStripDeps {
  fetchFrames?: typeof fetchRecordedFrames
  decoder?: RecordedVideoDeps
}

export interface RecordedFrameStripProps {
  projectId: string
  runId: string
  /** `summary.started_at`: the axis and the frames route count from it. */
  startedAt: string
  spanMs: number
  /** The row's camera rows with a segment, in time order. */
  sensors: readonly SensorReference[]
  /** The first occurrences of the row's findings. */
  tags: readonly RecordedTimelineTag[]
  onJump: (findingId: string) => void
  deps?: FrameStripDeps
}

const RFS_HEIGHT_PX = 26
const RFS_SLOT_PX = 48
const RFS_SLOTS_MAX = 32
const RFS_IN_FLIGHT = 4
const RFS_INSET_PX = 1
const RFS_CACHE_MAX = 256
const RFS_SECOND_MS = 1000

interface RfsSlot {
  index: number
  x: number
  w: number
  /** The slot's time, ms from `started_at`. */
  atMs: number
  row: SensorReference | null
}

function rfsCovering(rows: readonly SensorReference[], at: number): SensorReference | null {
  const covering = rows.filter((row) => {
    const segment = row.segment
    return segment != null && Date.parse(segment.from_at) <= at && at <= Date.parse(segment.to_at)
  })
  return covering[covering.length - 1] ?? null
}

/** µs since the epoch of an ISO time: `Date.parse` keeps whole ms, the fraction's 4th-6th digits the rest. */
function rfsUs(iso: string): number {
  const fraction = /\.(\d+)/.exec(iso)?.[1] ?? ''
  return Date.parse(iso) * RFS_SECOND_MS + Number(fraction.slice(3, 6).padEnd(3, '0'))
}

/**
 * What a slot reads: the segment covering its time; else a segment starting after its time and
 * inside its span, asked at that start (ms from `started_at`, rounded up), so the first slot of a
 * recording shows its first key frame. A slot wholly before a segment's start reads nothing.
 */
function rfsRead(
  props: RecordedFrameStripProps,
  atMs: number,
  endMs: number
): Pick<RfsSlot, 'atMs' | 'row'> {
  const covering = rfsCovering(props.sensors, Date.parse(props.startedAt) + atMs)
  if (covering) return { atMs, row: covering }
  const originUs = rfsUs(props.startedAt)
  const startMs = (row: SensorReference): number =>
    Math.ceil((rfsUs(row.segment?.from_at ?? '') - originUs) / RFS_SECOND_MS)
  const later = props.sensors.find(
    (row) => row.segment != null && atMs < startMs(row) && startMs(row) < endMs
  )
  return later ? { atMs: startMs(later), row: later } : { atMs, row: null }
}

function rfsSlots(width: number, props: RecordedFrameStripProps): RfsSlot[] {
  if (width < 1 || !(props.spanMs > 0)) return []
  const count = Math.min(RFS_SLOTS_MAX, Math.max(1, Math.floor(width / RFS_SLOT_PX)))
  const w = width / count
  return Array.from({ length: count }, (_, index) => {
    // Whole seconds: a key unit comes every second, so a growing span reads a slot again rarely.
    const atMs =
      Math.floor(((index + 0.5) / count) * (props.spanMs / RFS_SECOND_MS)) * RFS_SECOND_MS
    const endMs = ((index + 1) / count) * props.spanMs
    return { index, x: index * w, w, ...rfsRead(props, atMs, endMs) }
  })
}

/** The slot nearest each finding's first occurrence, with the findings it carries. */
function rfsMarked(
  slots: readonly RfsSlot[],
  tags: readonly RecordedTimelineTag[],
  spanMs: number
): Map<number, string[]> {
  const marked = new Map<number, string[]>()
  if (slots.length === 0) return marked
  for (const tag of tags) {
    const at = Math.round((tag.fromMs / spanMs) * slots.length - 0.5)
    const index = Math.min(slots.length - 1, Math.max(0, at))
    marked.set(index, [...(marked.get(index) ?? []), tag.findingId])
  }
  return marked
}

function useRfsWidth(element: RefObject<HTMLDivElement | null>): number {
  const [width, setWidth] = useState(0)
  useLayoutEffect(() => {
    const node = element.current
    if (!node) return
    const measure = (): void => setWidth(Math.floor(node.getBoundingClientRect().width))
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(node)
    return () => observer.disconnect()
  }, [element])
  return width
}

function rfsDraw(canvas: HTMLCanvasElement | null, frame: VideoFrameLike, slot: RfsSlot): void {
  const context = canvas?.getContext('2d') ?? null
  if (!context) return
  const image = frame as unknown as CanvasImageSource
  const inset = RFS_INSET_PX
  context.drawImage(image, slot.x + inset, inset, slot.w - 2 * inset, RFS_HEIGHT_PX - 2 * inset)
}

type RfsCache = Map<string, Promise<RecordedUnit | null>>

interface RfsLoad {
  props: RecordedFrameStripProps
  cache: RfsCache
  canvas: RefObject<HTMLCanvasElement | null>
  signal: AbortSignal
  /** A newer draw or leaving: the slot's frame is not drawn. */
  stale: () => boolean
}

/** The slot's key unit, read once per artifact and time; a failed read is forgotten. */
function rfsUnit(load: RfsLoad, artifactId: string, atMs: number): Promise<RecordedUnit | null> {
  const { props, cache, signal } = load
  const key = `${props.projectId}:${props.runId}:${artifactId}:${atMs}`
  const cached = cache.get(key)
  if (cached) return cached
  const fetchFrames = props.deps?.fetchFrames ?? fetchRecordedFrames
  const read = fetchFrames(
    props.projectId,
    props.runId,
    artifactId,
    { fromMs: atMs },
    { signal }
  ).then((body) => decodeFrameBody(body).units.find((unit) => unit.key) ?? null)
  cache.set(key, read)
  while (cache.size > RFS_CACHE_MAX) cache.delete(cache.keys().next().value as string)
  read.catch(() => cache.delete(key))
  return read
}

async function rfsLoad(load: RfsLoad, slot: RfsSlot): Promise<void> {
  if (!slot.row) return
  try {
    const unit = await rfsUnit(load, slot.row.artifact_id, slot.atMs)
    if (!unit || load.stale()) return
    const decoder = load.props.deps?.decoder ?? browserRecordedVideoDeps()
    await decodeKeyFrame(decoder, unit, (frame) => {
      if (!load.stale()) rfsDraw(load.canvas.current, frame, slot)
    })
  } catch {
    // The slot stays empty: the rest still draw.
  }
}

/** What the slots draw: a change of any slot's time, read or place reads again. */
const rfsKey = (slots: readonly RfsSlot[]): string =>
  slots.map((s) => `${s.row?.artifact_id ?? ''}@${s.atMs}@${s.x}`).join('|')

/** Reads in flight across draws, so a new draw never passes four. */
interface RfsFlight {
  active: number
  next: () => void
}

/**
 * Reads and draws every covered slot, at most four at a time. A new draw stops the old queue but
 * lets its reads land in the cache; only leaving aborts them.
 */
function useRfsFrames(slots: readonly RfsSlot[], load: Omit<RfsLoad, 'signal' | 'stale'>): void {
  const latest = useRef({ slots, load })
  // The latest, for the draw below: written after the commit (never during render), before the
  // draw's own effect, which reads it in the same commit.
  useEffect(() => {
    latest.current = { slots, load }
  })
  const leave = useRef<AbortController>(new AbortController())
  const flight = useRef<RfsFlight>({ active: 0, next: () => undefined })
  useEffect(() => {
    const controller = new AbortController()
    leave.current = controller
    return () => controller.abort()
  }, [])
  const key = rfsKey(slots)
  useEffect(() => {
    let stale = false
    const signal = leave.current.signal
    const queue = latest.current.slots.filter((slot) => slot.row !== null)
    const run: RfsLoad = { ...latest.current.load, signal, stale: () => stale || signal.aborted }
    const next = (): void => {
      while (flight.current.active < RFS_IN_FLIGHT && !run.stale()) {
        const slot = queue.shift()
        if (!slot) return
        flight.current.active += 1
        void rfsLoad(run, slot).finally(() => {
          flight.current.active -= 1
          flight.current.next()
        })
      }
    }
    flight.current.next = next
    next()
    return () => {
      stale = true
    }
  }, [key])
}

export function RecordedFrameStrip(props: RecordedFrameStripProps): JSX.Element {
  const { tags, spanMs, onJump } = props
  const box = useRef<HTMLDivElement | null>(null)
  const canvas = useRef<HTMLCanvasElement | null>(null)
  // One cache for the strip's life: the map itself never changes, only what it holds.
  const [cache] = useState<RfsCache>(() => new Map())
  const width = useRfsWidth(box)
  const slots = rfsSlots(width, props)
  const marked = rfsMarked(slots, tags, spanMs)
  useRfsFrames(slots, { props, cache, canvas })
  return (
    <div
      className="recorded-strip"
      ref={box}
      style={{ position: 'relative', height: RFS_HEIGHT_PX }}
    >
      <canvas
        ref={canvas}
        width={Math.max(1, width)}
        height={RFS_HEIGHT_PX}
        data-slots={slots.length}
        style={{ display: 'block', width: '100%', height: RFS_HEIGHT_PX }}
        aria-hidden="true"
      />
      {[...marked].map(([index, findingIds]) => (
        <span
          key={index}
          className="recorded-strip__slot--finding"
          data-finding-slot=""
          style={{ left: `${slots[index].x}px`, width: `${slots[index].w}px` }}
        >
          {findingIds.map((id) => (
            <FindingTag key={id} findingId={id} onJump={onJump} />
          ))}
        </span>
      ))}
    </div>
  )
}
