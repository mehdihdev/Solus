// SOLUSDEV-330 P7-16: the app's three stills (1.16) and the still request's frame (1.6), over
// injected bitmap and canvas fakes; no browser API is reached.
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { RectLike, VideoFrameLike } from './cameraSource'
import {
  STILL_ANSWERS_PER_SECOND,
  STILL_FRAME_VERSION,
  STILL_HEADER_BYTES,
  STILL_RING_HZ,
  STILL_RING_SIZE,
  STILL_WIRE_MAX_BYTES,
  StillRing,
  browserStillDeps,
  encodeStill,
  stillFrame,
  stillRequestOf,
  type StillEncodeDeps,
  type StillShot
} from './stillRing'

const REQUEST = '01020304-0506-0708-090a-0b0c0d0e0f10'
const JPEG = Uint8Array.from([0xff, 0xd8, 0xff, 0xd9])

const srFrame = (
  timestamp = 5,
  codedWidth = 640,
  codedHeight = 360,
  visibleRect: RectLike | null = null
): VideoFrameLike & { close: ReturnType<typeof vi.fn> } => ({
  timestamp,
  format: 'I420',
  codedWidth,
  codedHeight,
  visibleRect,
  allocationSize: () => 0,
  copyTo: async () => [],
  close: vi.fn()
})

const shot = (captureUs: number): StillShot => ({ captureUs, jpeg: JPEG, width: 640, height: 360 })

interface SrOptions {
  noContext?: boolean
  drawFails?: boolean
  bitmapFails?: boolean
}

interface SrLog {
  resized: { resizeWidth: number; resizeHeight: number }[]
  canvases: [number, number][]
  qualities: number[]
  closed: number
}

function srDeps(
  sizeFor: (quality: number) => number = () => 4,
  options: SrOptions = {}
): { deps: StillEncodeDeps; log: SrLog } {
  const log: SrLog = { resized: [], canvases: [], qualities: [], closed: 0 }
  const deps: StillEncodeDeps = {
    createImageBitmap: async (_frame, resize) => {
      if (options.bitmapFails === true) throw new Error('no bitmap')
      log.resized.push(resize)
      return { close: () => (log.closed += 1) }
    },
    makeCanvas: (width, height) => {
      log.canvases.push([width, height])
      return {
        getContext: () =>
          options.noContext === true
            ? null
            : {
                drawImage: () => {
                  if (options.drawFails === true) throw new Error('draw failed')
                }
              },
        convertToBlob: async ({ quality }) => {
          log.qualities.push(quality)
          const bytes = new Uint8Array(Math.max(4, sizeFor(quality)))
          bytes.set(JPEG)
          return { arrayBuffer: async () => bytes.buffer }
        }
      }
    }
  }
  return { deps, log }
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('the still constants', () => {
  it('match the server (1.2) and the card (1.16)', () => {
    expect([STILL_FRAME_VERSION, STILL_HEADER_BYTES, STILL_WIRE_MAX_BYTES]).toEqual([
      2,
      26,
      256 * 1024
    ])
    expect([STILL_RING_SIZE, STILL_RING_HZ, STILL_ANSWERS_PER_SECOND]).toEqual([3, 1, 4])
  })
})

describe('StillRing', () => {
  it('keeps three, the oldest out', () => {
    const ring = new StillRing()
    for (const at of [10, 20, 30, 40]) ring.add(shot(at))
    expect(ring.nearest(25, 3).map((each) => each.captureUs)).toEqual([20, 30, 40])
  })

  it('orders by distance to the moment, then by time', () => {
    const ring = new StillRing()
    for (const at of [100, 200, 300]) ring.add(shot(at))
    expect(ring.nearest(250, 2).map((each) => each.captureUs)).toEqual([200, 300])
    expect(ring.nearest(290, 2).map((each) => each.captureUs)).toEqual([300, 200])
    expect(ring.nearest(0, 1).map((each) => each.captureUs)).toEqual([100])
  })

  it('answers at most what it holds, and nothing for a count under one', () => {
    const ring = new StillRing()
    ring.add(shot(1))
    expect(ring.nearest(1, 3)).toHaveLength(1)
    expect(ring.nearest(1, 0)).toEqual([])
  })

  it('clear empties it', () => {
    const ring = new StillRing()
    ring.add(shot(1))
    ring.add(shot(2))
    ring.clear()
    expect(ring.nearest(1, 3)).toEqual([])
  })
})

describe('encodeStill', () => {
  it('fits 640 x 360 with the aspect kept, a JPEG at 0.75', async () => {
    const { deps, log } = srDeps()
    const still = await encodeStill(srFrame(7, 1280, 720), 640, 360, deps)
    expect(log.resized).toEqual([{ resizeWidth: 640, resizeHeight: 360 }])
    expect(log.canvases).toEqual([[640, 360]])
    expect(log.qualities).toEqual([0.75])
    expect(still).toEqual({ captureUs: 7, jpeg: JPEG, width: 640, height: 360 })
    expect(log.closed).toBe(1)
  })

  it('keeps a 4:3 frame 4:3 inside 640 x 360, and never upscales', async () => {
    const { deps, log } = srDeps()
    await encodeStill(srFrame(1, 640, 480), 640, 360, deps)
    await encodeStill(srFrame(1, 160, 90), 640, 360, deps)
    expect(log.canvases).toEqual([
      [480, 360],
      [160, 90]
    ])
  })

  it('reads the visible rect when the frame has one', async () => {
    const { deps, log } = srDeps()
    await encodeStill(
      srFrame(1, 1920, 1088, { x: 0, y: 0, width: 1920, height: 1080 }),
      320,
      180,
      deps
    )
    expect(log.canvases).toEqual([[320, 180]])
  })

  it('re-encodes at 0.5 over 256 KiB', async () => {
    const { deps, log } = srDeps((quality) => (quality > 0.5 ? STILL_WIRE_MAX_BYTES + 1 : 100))
    const still = await encodeStill(srFrame(), 640, 360, deps)
    expect(log.qualities).toEqual([0.75, 0.5])
    expect(still?.jpeg.byteLength).toBe(100)
    expect(log.closed).toBe(1)
  })

  it('gives null when still over at 0.5, its bitmap closed', async () => {
    const { deps, log } = srDeps(() => STILL_WIRE_MAX_BYTES + 1)
    expect(await encodeStill(srFrame(), 640, 360, deps)).toBeNull()
    expect(log.closed).toBe(1)
  })

  it('takes exactly 256 KiB', async () => {
    const { deps } = srDeps(() => STILL_WIRE_MAX_BYTES)
    expect((await encodeStill(srFrame(), 640, 360, deps))?.jpeg.byteLength).toBe(
      STILL_WIRE_MAX_BYTES
    )
  })

  it.each([
    ['no 2D context', { noContext: true }],
    ['a draw that throws', { drawFails: true }]
  ])('gives null on %s, its bitmap closed', async (_, options: SrOptions) => {
    const { deps, log } = srDeps(undefined, options)
    expect(await encodeStill(srFrame(), 640, 360, deps)).toBeNull()
    expect(log.closed).toBe(1)
  })

  it('gives null when no bitmap is made, and for a frame with no size', async () => {
    const { deps: failing } = srDeps(undefined, { bitmapFails: true })
    expect(await encodeStill(srFrame(), 640, 360, failing)).toBeNull()
    const { deps, log } = srDeps()
    expect(await encodeStill(srFrame(1, 0, 0), 640, 360, deps)).toBeNull()
    expect(log.resized).toEqual([])
  })

  it('never closes the frame (the tap does)', async () => {
    const frame = srFrame()
    await encodeStill(frame, 640, 360, srDeps().deps)
    expect(frame.close).not.toHaveBeenCalled()
  })
})

describe('stillFrame', () => {
  it("writes 1.6's 26-byte header, then the JPEG", () => {
    const bytes = new Uint8Array(stillFrame(REQUEST, 2, shot(0x0102030405)))
    expect(Array.from(bytes)).toEqual([
      2, 2, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 0, 0, 0, 1, 2, 3, 4, 5, 0xff,
      0xd8, 0xff, 0xd9
    ])
  })

  it('carries the largest safe time and an upper-case id', () => {
    const bytes = new Uint8Array(
      stillFrame(REQUEST.toUpperCase(), 0, shot(Number.MAX_SAFE_INTEGER))
    )
    expect(Array.from(bytes.slice(0, 2))).toEqual([2, 0])
    expect(Array.from(bytes.slice(2, 18))).toEqual(Array.from({ length: 16 }, (_, at) => at + 1))
    expect(Array.from(bytes.slice(18, 26))).toEqual([
      0x00, 0x1f, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff
    ])
  })

  it('refuses a bad id, index or capture time', () => {
    expect(() => stillFrame('not-a-uuid', 0, shot(1))).toThrow()
    expect(() => stillFrame(REQUEST, 3, shot(1))).toThrow()
    expect(() => stillFrame(REQUEST, -1, shot(1))).toThrow()
    expect(() => stillFrame(REQUEST, 0, shot(-1))).toThrow()
    expect(() => stillFrame(REQUEST, 0, shot(1.5))).toThrow()
  })
})

describe('stillRequestOf', () => {
  const ask = {
    type: 'still',
    request_id: REQUEST,
    mode: 'ring',
    at_us: 1_700_000_000_000_000,
    count: 3,
    max_width: 640,
    max_height: 360
  }

  it('reads a ring request and a next request', () => {
    expect(stillRequestOf(ask)).toEqual({
      requestId: REQUEST,
      mode: 'ring',
      atUs: 1_700_000_000_000_000,
      count: 3,
      maxWidth: 640,
      maxHeight: 360
    })
    expect(
      stillRequestOf({ ...ask, mode: 'next', count: 1, max_width: 320, max_height: 180 })
    ).toMatchObject({ mode: 'next', count: 1, maxWidth: 320, maxHeight: 180 })
  })

  it.each([
    ['a malformed id', { request_id: 'abc' }],
    ['an id that is not text', { request_id: 7 }],
    ['an unknown mode', { mode: 'all' }],
    ['a count of 0', { count: 0 }],
    ['a count of 4', { count: 4 }],
    ['a fractional count', { count: 1.5 }],
    ['a negative moment', { at_us: -1 }],
    ['an unsafe moment', { at_us: 2 ** 60 }],
    ['800 x 600', { max_width: 800, max_height: 600 }],
    ['640 x 180', { max_width: 640, max_height: 180 }],
    ['a size as text', { max_width: '640' }]
  ])('refuses %s', (_, change) => {
    expect(stillRequestOf({ ...ask, ...change })).toBeNull()
  })
})

describe('browserStillDeps', () => {
  it('reaches createImageBitmap and OffscreenCanvas only when called', async () => {
    const bitmap = { close: vi.fn() }
    const make = vi.fn(async () => bitmap)
    const canvases: [number, number][] = []
    vi.stubGlobal('createImageBitmap', make)
    vi.stubGlobal(
      'OffscreenCanvas',
      class {
        constructor(width: number, height: number) {
          canvases.push([width, height])
        }
      }
    )
    const deps = browserStillDeps()
    expect(make).not.toHaveBeenCalled()
    const frame = srFrame()
    expect(await deps.createImageBitmap(frame, { resizeWidth: 320, resizeHeight: 180 })).toBe(
      bitmap
    )
    expect(make).toHaveBeenCalledWith(frame, { resizeWidth: 320, resizeHeight: 180 })
    deps.makeCanvas(320, 180)
    expect(canvases).toEqual([[320, 180]])
  })
})
