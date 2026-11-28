// SOLUSDEV-330 P5C review round 4 (finding 1, ruling R1): a new capture run starts fresh. A part
// that goes device d, then no device, then d again reports `opening` from its first render, never
// the old run's `failed`, `ended` or `live` (a dead stream). Real hook, fake camera.
import { act } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { CameraSource } from './cameraSource'
import {
  frame,
  mount,
  resetWall,
  rig,
  settleUcs as settle,
  UcsSource
} from './useCameraStream.testRig'

beforeEach(() => {
  resetWall()
})

/** Opens that the test settles one by one: each `openSource` call waits for its own word. */
function r4Opens(test: ReturnType<typeof rig>): {
  live: (at: number) => Promise<UcsSource>
  fail: (at: number) => Promise<void>
  count: () => number
} {
  const waiting: { resolve: (s: CameraSource) => void; reject: (e: Error) => void }[] = []
  test.deps.openSource = vi.fn(
    () =>
      new Promise<CameraSource>((resolve, reject) => {
        waiting.push({ resolve, reject })
      })
  )
  return {
    live: async (at) => {
      const source = new UcsSource()
      await act(async () => waiting[at].resolve(source))
      await settle()
      return source
    },
    fail: async (at) => {
      await act(async () => waiting[at].reject(new Error('busy')))
      await settle()
    },
    count: () => waiting.length
  }
}

describe('a capture run that comes back starts fresh (round 4, R1)', () => {
  it('d, none, d after a failed run reads opening at once, failed only when its own open fails', async () => {
    const test = rig()
    const opens = r4Opens(test)
    const { result, rerender } = mount(test, { sessionId: null, deviceId: 'd' })
    await opens.fail(0)
    expect(result.current.phase).toBe('failed')
    rerender({ sessionId: null, deviceId: null })
    expect(result.current.phase).toBe('no_pick')
    rerender({ sessionId: null, deviceId: 'd' })
    expect(result.current.phase).toBe('opening')
    await settle()
    expect(opens.count()).toBe(2)
    expect(result.current.phase).toBe('opening')
    await opens.fail(1)
    expect(result.current.phase).toBe('failed')
  })

  it('d, none, d after an ended run reads opening, then live on its own stream', async () => {
    const test = rig()
    const opens = r4Opens(test)
    const { result, rerender } = mount(test, { sessionId: null, deviceId: 'd' })
    const first = await opens.live(0)
    first.push(frame(0))
    await settle()
    await act(async () => first.fakeTrack.dispatchEvent(new Event('ended')))
    expect(result.current.phase).toBe('ended')
    rerender({ sessionId: null, deviceId: null })
    rerender({ sessionId: null, deviceId: 'd' })
    expect(result.current.phase).toBe('opening')
    await settle()
    expect(result.current.phase).toBe('opening')
    const second = await opens.live(1)
    expect(result.current).toMatchObject({ phase: 'live', stream: second.stream })
  })

  it('d, none, d after a live run reads opening with no stream of the old run', async () => {
    const test = rig()
    const opens = r4Opens(test)
    const { result, rerender } = mount(test, { sessionId: null, deviceId: 'd' })
    const first = await opens.live(0)
    first.push(frame(0))
    await settle()
    expect(result.current).toMatchObject({ phase: 'live', stream: first.stream, width: 640 })
    rerender({ sessionId: null, deviceId: null })
    rerender({ sessionId: null, deviceId: 'd' })
    expect(result.current).toMatchObject({ phase: 'opening', stream: null, width: null })
    await settle()
    expect(result.current).toMatchObject({ phase: 'opening', stream: null, fps: null })
  })

  it("the old run's open settling late never lands in the new run (its emit is inactive)", async () => {
    const test = rig()
    const opens = r4Opens(test)
    const { result, rerender } = mount(test, { sessionId: null, deviceId: 'd' })
    await settle()
    rerender({ sessionId: null, deviceId: null })
    rerender({ sessionId: null, deviceId: 'd' })
    await settle()
    expect(opens.count()).toBe(2)
    await opens.fail(0)
    expect(result.current.phase).toBe('opening')
    const late = await opens.live(1)
    expect(result.current).toMatchObject({ phase: 'live', stream: late.stream })
  })
})
