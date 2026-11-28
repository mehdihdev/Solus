// SOLUSDEV-330 P5-09: which camera on this computer a person picked for a camera part,
// per email, project and part (1.13), persisted, bounded, never cleared by a sign-out.
import { beforeEach, describe, expect, it } from 'vitest'
import { useAuthStore } from '../../../store/authStore'
import {
  CAMERA_PICKS_MAX,
  CAMERA_PICKS_STORAGE_KEY,
  pickKey,
  selectCameraPick,
  useCameraPickStore
} from './cameraPicks'

const pick = (deviceId: string): { deviceId: string; label: string } => ({
  deviceId,
  label: `USB camera ${deviceId}`
})

beforeEach(() => {
  localStorage.clear()
  useCameraPickStore.setState({ picks: {} })
})

describe('pickKey', () => {
  it('keys a pick by email, project and part', () => {
    expect(pickKey('a@example.test', 'p1', 'cam')).toBe('a@example.test:p1:cam')
  })
})

describe('useCameraPickStore', () => {
  it('keeps one pick per email, project and part', () => {
    const { setPick } = useCameraPickStore.getState()
    setPick(pickKey('a@example.test', 'p1', 'cam'), pick('d1'))
    setPick(pickKey('a@example.test', 'p2', 'cam'), pick('d2'))
    setPick(pickKey('a@example.test', 'p1', 'cam2'), pick('d3'))
    const state = useCameraPickStore.getState()
    expect(selectCameraPick(state, pickKey('a@example.test', 'p1', 'cam'))).toEqual(pick('d1'))
    expect(selectCameraPick(state, pickKey('a@example.test', 'p2', 'cam'))).toEqual(pick('d2'))
    expect(selectCameraPick(state, pickKey('a@example.test', 'p1', 'cam2'))).toEqual(pick('d3'))
  })

  it('replaces a pick without mutating the previous state', () => {
    const key = pickKey('a@example.test', 'p1', 'cam')
    useCameraPickStore.getState().setPick(key, pick('d1'))
    const before = useCameraPickStore.getState().picks
    useCameraPickStore.getState().setPick(key, pick('d2'))
    expect(before[key]).toEqual(pick('d1'))
    expect(selectCameraPick(useCameraPickStore.getState(), key)).toEqual(pick('d2'))
  })

  it('another email reads none of it', () => {
    useCameraPickStore.getState().setPick(pickKey('a@example.test', 'p1', 'cam'), pick('d1'))
    const state = useCameraPickStore.getState()
    expect(selectCameraPick(state, pickKey('b@example.test', 'p1', 'cam'))).toBeNull()
  })

  it('a null email reads no pick', () => {
    useCameraPickStore.getState().setPick(pickKey('a@example.test', 'p1', 'cam'), pick('d1'))
    expect(selectCameraPick(useCameraPickStore.getState(), null)).toBeNull()
  })
})

describe('useCameraPickStore: bounds and lifetime', () => {
  it('257 entries drop the oldest', () => {
    const { setPick } = useCameraPickStore.getState()
    for (let index = 0; index <= CAMERA_PICKS_MAX; index += 1)
      setPick(pickKey('a@example.test', 'p1', `part-${index}`), pick(`d${index}`))
    const { picks } = useCameraPickStore.getState()
    expect(CAMERA_PICKS_MAX).toBe(256)
    expect(Object.keys(picks)).toHaveLength(256)
    expect(picks[pickKey('a@example.test', 'p1', 'part-0')]).toBeUndefined()
    expect(picks[pickKey('a@example.test', 'p1', 'part-1')]).toEqual(pick('d1'))
    expect(picks[pickKey('a@example.test', 'p1', 'part-256')]).toEqual(pick('d256'))
  })

  it('a pick set again counts as the newest', () => {
    const { setPick } = useCameraPickStore.getState()
    for (let index = 0; index < CAMERA_PICKS_MAX; index += 1)
      setPick(pickKey('a@example.test', 'p1', `part-${index}`), pick(`d${index}`))
    setPick(pickKey('a@example.test', 'p1', 'part-0'), pick('again'))
    setPick(pickKey('a@example.test', 'p1', 'part-new'), pick('new'))
    const { picks } = useCameraPickStore.getState()
    expect(picks[pickKey('a@example.test', 'p1', 'part-0')]).toEqual(pick('again'))
    expect(picks[pickKey('a@example.test', 'p1', 'part-1')]).toBeUndefined()
  })

  it('clearPick forgets one pick only', () => {
    const { setPick, clearPick } = useCameraPickStore.getState()
    setPick(pickKey('a@example.test', 'p1', 'cam'), pick('d1'))
    setPick(pickKey('a@example.test', 'p1', 'cam2'), pick('d2'))
    clearPick(pickKey('a@example.test', 'p1', 'cam'))
    const state = useCameraPickStore.getState()
    expect(selectCameraPick(state, pickKey('a@example.test', 'p1', 'cam'))).toBeNull()
    expect(selectCameraPick(state, pickKey('a@example.test', 'p1', 'cam2'))).toEqual(pick('d2'))
  })

  it('persists under its storage key', () => {
    useCameraPickStore.getState().setPick(pickKey('a@example.test', 'p1', 'cam'), pick('d1'))
    const stored = JSON.parse(localStorage.getItem(CAMERA_PICKS_STORAGE_KEY) ?? '{}') as {
      state?: { picks?: Record<string, unknown> }
    }
    expect(CAMERA_PICKS_STORAGE_KEY).toBe('solus_bench_camera_picks_v1')
    expect(stored.state?.picks?.[pickKey('a@example.test', 'p1', 'cam')]).toEqual(pick('d1'))
  })

  it('a sign-out leaves it', () => {
    const key = pickKey('a@example.test', 'p1', 'cam')
    useAuthStore.setState({
      status: 'authenticated',
      user: { email: 'a@example.test' },
      accessToken: 'test-token'
    })
    useCameraPickStore.getState().setPick(key, pick('d1'))
    useAuthStore.setState({ status: 'unauthenticated', user: null, accessToken: null })
    expect(selectCameraPick(useCameraPickStore.getState(), key)).toEqual(pick('d1'))
  })
})
