/**
 * The lidar window's scan maths (live-bench.md §6, "Lidar"): the scan a source delivers, its
 * polar points as canvas points, the counts the footer reads and the 2D draw. Pure: the canvas
 * context and the colours are given, nothing here reads the page.
 */

/** The most points a scan or a cloud may hold; the rest are never read. */
export const MAX_SCAN_POINTS = 65_536

const RATE_MIN_ARRIVALS = 2
const MS_PER_SECOND = 1000
/** The empty margin the ring of the farthest point keeps from the canvas edge, in px. */
const EDGE_MARGIN_PX = 4
/** The side of one drawn dot, in px. */
const DOT_PX = 2
const FLOATS_PER_POINT = 3

/** A polar scan (radians and metres) or a point cloud (x, y, z in metres), as a source gives it. */
export type LidarScan =
  | { kind: 'scan'; angles: Float32Array; ranges: Float32Array; at: number }
  | { kind: 'points'; xyz: Float32Array; at: number }

/** Where scans come from. P5 gives the app none; recordings (P6) and robot topics (P10) do. */
export interface ScanSource {
  subscribe(listener: (scan: LidarScan) => void): () => void
}

export interface CanvasPoint {
  x: number
  y: number
}

export interface CanvasSize {
  width: number
  height: number
}

/** The two colours a scan is drawn in, read from the page's CSS variables by the caller. */
export interface ScanColours {
  dot: string
  background: string
}

/** The part of a 2D context the draw uses. */
export type ScanContext = Pick<CanvasRenderingContext2D, 'fillStyle' | 'fillRect'> & {
  canvas: CanvasSize
}

type PolarScan = Extract<LidarScan, { kind: 'scan' }>

const isUsable = (angle: number, range: number): boolean =>
  Number.isFinite(angle) && Number.isFinite(range) && range > 0

/** The usable (angle, range) pairs of a scan, at most `MAX_SCAN_POINTS` of its entries. */
function usablePairs(scan: PolarScan): [number, number][] {
  const count = Math.min(scan.angles.length, scan.ranges.length, MAX_SCAN_POINTS)
  const pairs: [number, number][] = []
  for (let i = 0; i < count; i += 1) {
    if (isUsable(scan.angles[i], scan.ranges[i])) pairs.push([scan.angles[i], scan.ranges[i]])
  }
  return pairs
}

/**
 * A scan's points on a canvas: the sensor at the centre, angle 0 straight up, a positive angle
 * to the left, the farthest usable point on the ring. Ranges of 0 or below, NaN and Infinity are
 * skipped, and so are angles that are not numbers.
 */
export function scanPoints(scan: PolarScan, size: CanvasSize): CanvasPoint[] {
  const pairs = usablePairs(scan)
  if (pairs.length === 0) return []
  const farthest = Math.max(...pairs.map(([, range]) => range))
  const radius = Math.max(Math.min(size.width, size.height) / 2 - EDGE_MARGIN_PX, 1)
  const centre = { x: size.width / 2, y: size.height / 2 }
  return pairs.map(([angle, range]) => {
    const reach = (range / farthest) * radius
    return { x: centre.x - Math.sin(angle) * reach, y: centre.y - Math.cos(angle) * reach }
  })
}

/** How many points a scan or a cloud holds, at most `MAX_SCAN_POINTS`. */
export function scanPointCount(scan: LidarScan): number {
  const held =
    scan.kind === 'scan'
      ? Math.min(scan.angles.length, scan.ranges.length)
      : Math.floor(scan.xyz.length / FLOATS_PER_POINT)
  return Math.min(held, MAX_SCAN_POINTS)
}

/** Scans a second from the arrival times (ms) of the newest scans, else null. */
export function scanRateHz(arrivalsMs: readonly number[]): number | null {
  if (arrivalsMs.length < RATE_MIN_ARRIVALS) return null
  const spanMs = arrivalsMs[arrivalsMs.length - 1] - arrivalsMs[0]
  return spanMs > 0 ? ((arrivalsMs.length - 1) * MS_PER_SECOND) / spanMs : null
}

/** Clears the canvas to the background colour and draws every usable point as a dot. */
export function drawScan(ctx: ScanContext, scan: PolarScan, colours: ScanColours): void {
  const size = { width: ctx.canvas.width, height: ctx.canvas.height }
  ctx.fillStyle = colours.background
  ctx.fillRect(0, 0, size.width, size.height)
  ctx.fillStyle = colours.dot
  for (const { x, y } of scanPoints(scan, size)) {
    ctx.fillRect(x - DOT_PX / 2, y - DOT_PX / 2, DOT_PX, DOT_PX)
  }
}
