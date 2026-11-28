// SOLUSDEV-330 P7-16 (1.16): the camera stream hook's three stills, fed from the tap and
// cleared whenever the stream stops, over the shared fake camera, encoder and sender.
import { act } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'
import type { StillKeeperDeps } from './stillKeeper'
import type { StillSource } from './stillRing'
import {
  FRAME_US,
  WALL_START_MS,
  frame,
  mount,
  resetWall,
  rig,
  settleUcs as settle,
  type UcsRig
} from './useCameraStream.testRig'

beforeEach(() => {
  resetWall()
})

interface UcsStillLog {
  encodes: [number, number][]
}

function stillDeps(log: UcsStillLog): StillKeeperDeps {
  return {
    // The monotonic clock stands still here: these tests are about clearing, not age.
    monotonicMs: () => 0,
    createImageBitmap: async (_each, size) => {
      log.encodes.push([size.resizeWidth, size.resizeHeight])
      return { close: () => undefined }
    },
    makeCanvas: () => ({
      getContext: () => ({ drawImage: () => undefined }),
      convertToBlob: async () => ({
        arrayBuffer: async () => Uint8Array.from([0xff, 0xd8, 0xff, 0xd9]).buffer
      })
    })
  }
}

async function settleStills(): Promise<void> {
  await act(async () => {
    for (let tick = 0; tick < 40; tick += 1) await Promise.resolve()
  })
}

/** One frame a step at 15 fps, the wall moving with it, each step settled to its encodes. */
async function feedStills(test: UcsRig, count: number, start = 0): Promise<void> {
  for (let index = 0; index < count; index += 1) {
    if (index > 0 || start > 0) test.advance(FRAME_US / 1000)
    test.sources[0].push(frame(start + index * FRAME_US))
    await settleStills()
  }
}

interface UcsStillRig {
  test: UcsRig
  log: UcsStillLog
  mounted: ReturnType<typeof mount>
}

async function stillRig(sessionId: string | null = 's1'): Promise<UcsStillRig> {
  const test = rig()
  const log: UcsStillLog = { encodes: [] }
  test.deps.stills = stillDeps(log)
  const mounted = mount(test, { sessionId, deviceId: 'cam-1' })
  await settle()
  return { test, log, mounted }
}

function stillsOf(test: UcsRig): StillSource {
  const stills = test.senders[0].stills
  if (stills === null) throw new Error('the sender was made without stills')
  return stills
}

describe('useCameraStream: the stills', () => {
  it('hands the sender its stills only when the camera has still deps', async () => {
    const { test } = await stillRig()
    expect(test.deps.makeSender).toHaveBeenCalledWith('s1', 'p1', stillsOf(test))
  })

  it('the tap feeds the ring once a second, not five times', async () => {
    const { test, log } = await stillRig()
    await act(async () => test.senders[0].opened('stream-1'))
    await feedStills(test, 30)
    expect(test.senders[0].packets).toHaveLength(10)
    expect(log.encodes).toEqual([
      [640, 360],
      [640, 360]
    ])
    const start = WALL_START_MS * 1000
    const kept = stillsOf(test).ring(start, 3)
    expect(kept).toHaveLength(2)
    expect(kept[0].captureUs).toBe(start)
  })

  it('keeps no still before the sender is open', async () => {
    const { test, log } = await stillRig()
    await feedStills(test, 6)
    expect(log.encodes).toEqual([])
  })

  it('a next request takes the next tapped frame, at its size', async () => {
    const { test, log } = await stillRig()
    const sender = test.senders[0]
    await act(async () => sender.opened('stream-1'))
    await feedStills(test, 2)
    const next = stillsOf(test).next(320, 180)
    // Frame 2 is not a tap's (the tap is 5 Hz at 15 fps); frame 3 is.
    await feedStills(test, 1, 2 * FRAME_US)
    expect(log.encodes).toEqual([[640, 360]])
    await feedStills(test, 1, 3 * FRAME_US)
    const shot = await next
    expect(shot?.width).toBe(320)
    expect(shot?.captureUs).toBe(sender.packets[sender.packets.length - 1].ts_us)
    expect(log.encodes).toEqual([
      [640, 360],
      [320, 180]
    ])
  })
})

describe('useCameraStream: the stills are cleared', () => {
  async function keptOne(): Promise<Awaited<ReturnType<typeof stillRig>>> {
    const rigged = await stillRig()
    await act(async () => rigged.test.senders[0].opened('stream-1'))
    await feedStills(rigged.test, 1)
    expect(stillsOf(rigged.test).ring(0, 3)).toHaveLength(1)
    return rigged
  }

  it('when the stream stops (the capture ended)', async () => {
    const { test } = await keptOne()
    await act(async () => test.sources[0].fakeTrack.dispatchEvent(new Event('ended')))
    expect(stillsOf(test).ring(0, 3)).toEqual([])
    expect(await stillsOf(test).next(640, 360)).toBeNull()
  })

  it('when the sender closes, and the ring fills again on its next stream', async () => {
    const { test } = await keptOne()
    const sender = test.senders[0]
    await act(async () => sender.set({ phase: 'failed', streamId: null }))
    expect(stillsOf(test).ring(0, 3)).toEqual([])
    await act(async () => sender.opened('stream-2'))
    test.advance(1_000)
    await feedStills(test, 1, 30 * FRAME_US)
    expect(stillsOf(test).ring(0, 3)).toHaveLength(1)
  })

  // P7 review round 1: a still taken before a reconnect is never sent on the new socket.
  it('when a new stream opens (a reconnect): no still from before it is answered', async () => {
    const { test } = await keptOne()
    await act(async () => test.senders[0].opened('stream-2'))
    expect(stillsOf(test).ring(WALL_START_MS * 1000, 3)).toEqual([])
  })

  it('when the sender goes into reconnecting', async () => {
    const { test } = await keptOne()
    await act(async () => test.senders[0].set({ phase: 'reconnecting', streamId: null }))
    expect(stillsOf(test).ring(WALL_START_MS * 1000, 3)).toEqual([])
  })

  it('when the wall clock steps back and the stream is renewed', async () => {
    const { test } = await keptOne()
    const sender = test.senders[0]
    // The renewal itself is not heard yet: the step back alone empties the ring.
    sender.renew.mockImplementation(() => undefined)
    test.advance(-10_000)
    await feedStills(test, 1, 15 * FRAME_US)
    expect(sender.renew).toHaveBeenCalledTimes(1)
    expect(stillsOf(test).ring(WALL_START_MS * 1000, 3)).toEqual([])
  })

  it('when the session ends and its sender is closed', async () => {
    const { test, mounted } = await keptOne()
    mounted.rerender({ sessionId: null, deviceId: 'cam-1' })
    await settle()
    expect(stillsOf(test).ring(0, 3)).toEqual([])
  })

  it("when the page's camera stops; a stopped stream answers no still", async () => {
    const { test, mounted } = await keptOne()
    const waiting = stillsOf(test).next(320, 180)
    mounted.unmount()
    expect(stillsOf(test).ring(0, 3)).toEqual([])
    expect(await waiting).toBeNull()
    expect(await stillsOf(test).next(320, 180)).toBeNull()
  })
})
