// SOLUSDEV-330 P5 review, ruling D1.1 (entries 1, 5): the per-part registry the camera host
// publishes each capture into. A window reads its part's entry and only displays it.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { CameraPick } from './cameraPicks'
import {
  selectCameraStream,
  useCameraStreamStore,
  type CameraStreamEntry
} from './cameraStreamStore'
import type { CameraStreamState } from './useCameraStream'

const LIVE: CameraStreamState = {
  stream: null,
  phase: 'live',
  link: 'open',
  fps: 15,
  width: 640,
  height: 360,
  behindMs: 200,
  lastFrameAt: 1_000,
  recording: false,
  encoderFailed: false
}
const PICK: CameraPick = { deviceId: 'cam-a', label: 'USB camera' }

function entry(change: Partial<CameraStreamEntry> = {}): CameraStreamEntry {
  return { stream: LIVE, pick: PICK, choose: vi.fn(), forget: vi.fn(), ...change }
}

const store = (): ReturnType<typeof useCameraStreamStore.getState> =>
  useCameraStreamStore.getState()

beforeEach(() => {
  useCameraStreamStore.setState({ entries: {} })
})

describe('cameraStreamStore', () => {
  it('reads a published entry under its part id, and none for another part', () => {
    const published = entry()
    store().publish('cam-1', published)
    expect(selectCameraStream(store(), 'cam-1')).toBe(published)
    expect(selectCameraStream(store(), 'cam-2')).toBeNull()
  })

  it('keeps its state when the same values are published again', () => {
    const published = entry()
    store().publish('cam-1', published)
    const before = store().entries
    store().publish('cam-1', { ...published, stream: { ...LIVE }, pick: { ...PICK } })
    expect(store().entries).toBe(before)
  })

  it('replaces an entry whose stream, pick or actions moved', () => {
    const first = entry()
    store().publish('cam-1', first)
    const moved = { ...first, stream: { ...LIVE, fps: 14 } }
    store().publish('cam-1', moved)
    expect(selectCameraStream(store(), 'cam-1')).toBe(moved)
    const unpicked = { ...moved, pick: null }
    store().publish('cam-1', unpicked)
    expect(selectCameraStream(store(), 'cam-1')?.pick).toBeNull()
    const forget = vi.fn()
    store().publish('cam-1', { ...unpicked, forget })
    expect(selectCameraStream(store(), 'cam-1')?.forget).toBe(forget)
  })

  // Round 1, R2 ruling 1: the session the runner streams on is part of what is published.
  it('replaces an entry whose session moved, and keeps it when the session is the same', () => {
    const first = entry({ sessionId: 's1' })
    store().publish('cam-1', first)
    const before = store().entries
    store().publish('cam-1', { ...first, stream: { ...LIVE } })
    expect(store().entries).toBe(before)

    store().publish('cam-1', { ...first, sessionId: 's2' })
    expect(selectCameraStream(store(), 'cam-1')?.sessionId).toBe('s2')
    store().publish('cam-1', { ...first, sessionId: null })
    expect(selectCameraStream(store(), 'cam-1')?.sessionId).toBeNull()
  })

  // Round 2, R4 ruling 2: whether the stream said `record on` is part of what is published.
  it('replaces an entry whose stream has now said record on', () => {
    const first = entry({ heardRecordOn: false })
    store().publish('cam-1', first)
    const before = store().entries
    store().publish('cam-1', { ...first })
    expect(store().entries).toBe(before)

    store().publish('cam-1', { ...first, heardRecordOn: true })
    expect(selectCameraStream(store(), 'cam-1')?.heardRecordOn).toBe(true)
  })

  it('removes one part only, and a part it does not hold changes nothing', () => {
    store().publish('cam-1', entry())
    store().publish('cam-2', entry())
    store().remove('cam-1')
    expect(Object.keys(store().entries)).toEqual(['cam-2'])
    const before = store().entries
    store().remove('cam-9')
    expect(store().entries).toBe(before)
  })
})
