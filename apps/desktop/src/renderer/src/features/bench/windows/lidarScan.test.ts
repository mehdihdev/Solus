// SOLUSDEV-330 P5-10: the lidar scan maths (live-bench.md §6, "Lidar"): polar points to canvas
// points, the cap, the counts the footer reads, and the 2D draw with the colours it is given.
import { describe, expect, it } from 'vitest'
import {
  drawScan,
  MAX_SCAN_POINTS,
  scanPointCount,
  scanPoints,
  scanRateHz,
  type LidarScan,
  type ScanContext
} from './lidarScan'

type PolarScan = Extract<LidarScan, { kind: 'scan' }>

const SIZE = { width: 200, height: 100 }
/** Half the shorter side less the 4 px margin the drawing keeps. */
const RADIUS = 46
const CENTER = { x: 100, y: 50 }

function ring(count: number, range: number): PolarScan {
  const angles = new Float32Array(count)
  const ranges = new Float32Array(count)
  for (let i = 0; i < count; i += 1) {
    angles[i] = (i / count) * 2 * Math.PI
    ranges[i] = range
  }
  return { kind: 'scan', angles, ranges, at: 0 }
}

describe('scanPoints', () => {
  it('maps a 360-point fixture scan around the canvas centre, forward up', () => {
    const points = scanPoints(ring(360, 2), SIZE)
    expect(points).toHaveLength(360)
    // Angle 0 is straight ahead: up the canvas; a quarter turn is to the left of the sensor.
    expect(points[0].x).toBeCloseTo(CENTER.x, 5)
    expect(points[0].y).toBeCloseTo(CENTER.y - RADIUS, 5)
    expect(points[90].x).toBeCloseTo(CENTER.x - RADIUS, 4)
    expect(points[90].y).toBeCloseTo(CENTER.y, 4)
    for (const point of points) {
      expect(Math.hypot(point.x - CENTER.x, point.y - CENTER.y)).toBeCloseTo(RADIUS, 4)
    }
  })

  it('scales to the farthest range so a nearer point sits inside the ring', () => {
    const scan: PolarScan = {
      kind: 'scan',
      angles: Float32Array.from([0, 0]),
      ranges: Float32Array.from([1, 4]),
      at: 0
    }
    const [near, far] = scanPoints(scan, SIZE)
    expect(CENTER.y - near.y).toBeCloseTo(RADIUS / 4, 5)
    expect(CENTER.y - far.y).toBeCloseTo(RADIUS, 5)
  })

  it('skips ranges of 0, NaN, Infinity and below zero, and angles that are not numbers', () => {
    const scan: PolarScan = {
      kind: 'scan',
      angles: Float32Array.from([0, 0.1, 0.2, 0.3, 0.4, Number.NaN, 0.6]),
      ranges: Float32Array.from([0, Number.NaN, Infinity, -1, 2, 2, 3]),
      at: 0
    }
    // Only (0.4, 2) and (0.6, 3) are usable.
    expect(scanPoints(scan, SIZE)).toHaveLength(2)
  })

  it('reads the shorter of the two arrays when their lengths differ', () => {
    const scan: PolarScan = {
      kind: 'scan',
      angles: Float32Array.from([0, 1, 2]),
      ranges: Float32Array.from([1, 1]),
      at: 0
    }
    expect(scanPoints(scan, SIZE)).toHaveLength(2)
  })

  it('returns nothing for an empty scan', () => {
    expect(scanPoints(ring(0, 1), SIZE)).toEqual([])
  })

  it('keeps at most 65,536 points', () => {
    expect(MAX_SCAN_POINTS).toBe(65_536)
    expect(scanPoints(ring(MAX_SCAN_POINTS + 500, 1), SIZE)).toHaveLength(MAX_SCAN_POINTS)
  })
})

describe('scanPointCount', () => {
  it('counts the points of a scan and of a cloud, capped at 65,536', () => {
    expect(scanPointCount(ring(360, 1))).toBe(360)
    expect(scanPointCount({ kind: 'points', xyz: new Float32Array(30), at: 0 })).toBe(10)
    expect(scanPointCount(ring(MAX_SCAN_POINTS + 9, 1))).toBe(MAX_SCAN_POINTS)
    expect(
      scanPointCount({ kind: 'points', xyz: new Float32Array(3 * (MAX_SCAN_POINTS + 9)), at: 0 })
    ).toBe(MAX_SCAN_POINTS)
  })
})

describe('scanRateHz', () => {
  it('reads the rate from the arrivals, in ms', () => {
    expect(scanRateHz([0, 100, 200, 300])).toBeCloseTo(10, 5)
  })

  it('has no rate from fewer than two arrivals or from arrivals at one instant', () => {
    expect(scanRateHz([])).toBeNull()
    expect(scanRateHz([5])).toBeNull()
    expect(scanRateHz([5, 5])).toBeNull()
  })
})

interface Fill {
  style: unknown
  x: number
  y: number
  w: number
  h: number
}

function recordingContext(width: number, height: number): { ctx: ScanContext; fills: Fill[] } {
  const fills: Fill[] = []
  const ctx: ScanContext = {
    canvas: { width, height },
    fillStyle: '',
    fillRect(x, y, w, h) {
      fills.push({ style: ctx.fillStyle, x, y, w, h })
    }
  }
  return { ctx, fills }
}

describe('drawScan', () => {
  it('clears to the background colour, then draws every point in the dot colour', () => {
    const { ctx, fills } = recordingContext(SIZE.width, SIZE.height)
    drawScan(ctx, ring(360, 2), { dot: 'dot-colour', background: 'background-colour' })
    expect(fills).toHaveLength(361)
    expect(fills[0]).toMatchObject({ style: 'background-colour', x: 0, y: 0, w: 200, h: 100 })
    expect(fills.slice(1).every((fill) => fill.style === 'dot-colour')).toBe(true)
  })

  it('draws only the background for a scan with no usable point', () => {
    const { ctx, fills } = recordingContext(SIZE.width, SIZE.height)
    drawScan(ctx, ring(4, 0), { dot: 'dot-colour', background: 'background-colour' })
    expect(fills).toHaveLength(1)
  })
})
