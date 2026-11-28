// SOLUSDEV-330 P7-16: one camera's stills (1.16) — the ring fed from the tap at 1 Hz and the
// one `next` request waiting — over injected bitmap and canvas fakes; no browser API is reached.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { VideoFrameLike } from './cameraSource'
import { StillKeeper, type StillKeeperDeps } from './stillKeeper'
import { STILL_MAX_AGE_US } from './stillRing'

const SK_JPEG = Uint8Array.from([0xff, 0xd8, 0xff, 0xd9])
const SK_SECOND_US = 1_000_000

const skFrame = (timestamp = 5, codedWidth = 640, codedHeight = 360): VideoFrameLike => ({
  timestamp,
  format: 'I420',
  codedWidth,
  codedHeight,
  visibleRect: null,
  allocationSize: () => 0,
  copyTo: async () => [],
  close: vi.fn()
})

interface SkLog {
  resized: { resizeWidth: number; resizeHeight: number }[]
  canvases: [number, number][]
}

/** The keeper's injected monotonic clock, in ms; `skDeps` reads it, each test starts it at 0. */
let skMonoMs = 0
/** Run once per encode: lets a test move the monotonic clock while a still is made. */
let skDuringEncode: () => void = () => undefined

beforeEach(() => {
  skMonoMs = 0
  skDuringEncode = () => undefined
})

function skDeps(bitmapFails = false): { deps: StillKeeperDeps; log: SkLog } {
  const log: SkLog = { resized: [], canvases: [] }
  const deps: StillKeeperDeps = {
    monotonicMs: () => skMonoMs,
    createImageBitmap: async (_frame, resize) => {
      if (bitmapFails) throw new Error('no bitmap')
      skDuringEncode()
      log.resized.push(resize)
      return { close: () => undefined }
    },
    makeCanvas: (width, height) => {
      log.canvases.push([width, height])
      return {
        getContext: () => ({ drawImage: () => undefined }),
        convertToBlob: async () => ({ arrayBuffer: async () => SK_JPEG.slice().buffer })
      }
    }
  }
  return { deps, log }
}

describe('StillKeeper', () => {
  it('keeps a still at most once a second, stamped with the sent time', async () => {
    const { deps, log } = skDeps()
    const keeper = new StillKeeper(deps)
    const start = 1_700_000_000_000_000
    for (let tap = 0; tap < 10; tap += 1)
      await keeper.feed(skFrame(tap * 200_000), start + tap * 200_000)
    expect(log.resized).toHaveLength(2)
    expect(keeper.ring(start, 3).map((each) => each.captureUs)).toEqual([
      start,
      start + SK_SECOND_US
    ])
  })

  it('keeps the ring at 640 x 360', async () => {
    const { deps, log } = skDeps()
    await new StillKeeper(deps).feed(skFrame(1, 1280, 720), 1)
    expect(log.canvases).toEqual([[640, 360]])
  })

  it('answers a next with the next fed frame, at its size', async () => {
    const { deps, log } = skDeps()
    const keeper = new StillKeeper(deps)
    await keeper.feed(skFrame(1), 1_000)
    const next = keeper.next(320, 180)
    await keeper.feed(skFrame(2), 2_000)
    expect(await next).toEqual({ captureUs: 2_000, jpeg: SK_JPEG, width: 320, height: 180 })
    expect(log.canvases).toEqual([
      [640, 360],
      [320, 180]
    ])
  })

  it('holds one next waiting: a newer one answers the older null', async () => {
    const keeper = new StillKeeper(skDeps().deps)
    const first = keeper.next(320, 180)
    const second = keeper.next(640, 360)
    expect(await first).toBeNull()
    await keeper.feed(skFrame(), 5)
    expect((await second)?.width).toBe(640)
  })

  it('a feed with no next waiting answers nothing later', async () => {
    const { deps, log } = skDeps()
    const keeper = new StillKeeper(deps)
    await keeper.feed(skFrame(), 5)
    await keeper.feed(skFrame(), 6)
    expect(log.resized).toHaveLength(1)
    const waiting = keeper.next(320, 180)
    await keeper.feed(skFrame(), 7)
    expect((await waiting)?.captureUs).toBe(7)
  })
})

describe('StillKeeper: clear and stop', () => {
  it('clear empties the ring and answers the waiting null', async () => {
    const keeper = new StillKeeper(skDeps().deps)
    await keeper.feed(skFrame(), 5)
    const waiting = keeper.next(320, 180)
    keeper.clear()
    expect(keeper.ring(5, 3)).toEqual([])
    expect(await waiting).toBeNull()
    await keeper.feed(skFrame(), 6)
    expect(keeper.ring(6, 3)).toHaveLength(1)
  })

  it('a clear during an encode keeps nothing of it', async () => {
    const keeper = new StillKeeper(skDeps().deps)
    const fed = keeper.feed(skFrame(), 5)
    keeper.clear()
    await fed
    expect(keeper.ring(5, 3)).toEqual([])
  })

  it('stopped, it keeps nothing and answers a next null at once', async () => {
    const keeper = new StillKeeper(skDeps().deps)
    keeper.stop()
    await keeper.feed(skFrame(), 5)
    expect(keeper.ring(5, 3)).toEqual([])
    expect(await keeper.next(640, 360)).toBeNull()
  })

  it('a feed whose encode fails resolves and keeps nothing', async () => {
    const keeper = new StillKeeper(skDeps(true).deps)
    const waiting = keeper.next(320, 180)
    await expect(keeper.feed(skFrame(), 5)).resolves.toBeUndefined()
    expect(keeper.ring(5, 3)).toEqual([])
    expect(await waiting).toBeNull()
  })
})

// P7 review round 2: a still's real age is kept on the monotonic clock, so a wall clock step of
// any size (with no frame arriving to notice it) never makes an old still look fresh.
describe('StillKeeper: a still older than the bound on the monotonic clock is left out', () => {
  const boundMs = STILL_MAX_AGE_US / 1000
  const start = 1_700_000_000_000_000

  it('a frozen camera: no frame comes, and past the bound the ring answers none', async () => {
    const keeper = new StillKeeper(skDeps().deps)
    await keeper.feed(skFrame(), start)
    skMonoMs = boundMs
    expect(keeper.ring(start, 3)).toHaveLength(1)
    skMonoMs = 6_000
    expect(keeper.ring(start, 3)).toEqual([])
  })

  it('kept-at times leave with their shots: the ring of 3 holds for them too', async () => {
    const keeper = new StillKeeper(skDeps().deps)
    for (let kept = 0; kept < 4; kept += 1) {
      skMonoMs = kept * 1_500
      await keeper.feed(skFrame(kept * SK_SECOND_US), start + kept * SK_SECOND_US)
    }
    // Kept at 1.5, 3 and 4.5 s (the one kept at 0 s is out); at 6.001 s the bound leaves 3 and 4.5.
    skMonoMs = 1_500 + boundMs + 1
    expect(keeper.ring(start, 3).map((each) => each.captureUs)).toEqual([
      start + 2 * SK_SECOND_US,
      start + 3 * SK_SECOND_US
    ])
  })

  it('a next whose frame was taken longer ago than the bound answers none', async () => {
    const keeper = new StillKeeper(skDeps().deps)
    const waiting = keeper.next(320, 180)
    skDuringEncode = () => {
      skMonoMs += boundMs + 1
    }
    await keeper.feed(skFrame(), start)
    expect(await waiting).toBeNull()
    expect(keeper.ring(start, 3)).toEqual([])
  })
})
