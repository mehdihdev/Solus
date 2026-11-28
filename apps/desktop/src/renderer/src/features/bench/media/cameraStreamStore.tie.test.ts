// SOLUSDEV-330 P5C-04 (spec 1.5): the entry's tie fields. Publishing an entry equal in every
// tie field changes nothing (the same state object); any changed tie field republishes.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useCameraStreamStore, type CameraStreamEntry } from './cameraStreamStore'
import type { CameraTie } from './cameraTie'
import type { CameraStreamState } from './useCameraStream'

const CSST_LIVE: CameraStreamState = {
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
const CSST_TWINS: CameraTie = { kind: 'twins', port: '1-1', options: ['a', 'b'] }
const CSST_AGAIN = (): void => undefined
/** One pair of actions for every entry: only the field a case changes differs. */
const CSST_CHOOSE = vi.fn()
const CSST_FORGET = vi.fn()

function csstEntry(change: Partial<CameraStreamEntry> = {}): CameraStreamEntry {
  return {
    stream: CSST_LIVE,
    pick: { deviceId: 'a', label: 'Twin (1234:5678)' },
    choose: CSST_CHOOSE,
    forget: CSST_FORGET,
    tie: CSST_TWINS,
    again: CSST_AGAIN,
    deviceId: 'a',
    taken: ['c', 'd'],
    ...change
  }
}

const csstState = (): ReturnType<typeof useCameraStreamStore.getState> =>
  useCameraStreamStore.getState()

beforeEach(() => {
  useCameraStreamStore.setState({ entries: {} })
})

describe('cameraStreamStore: the tie fields', () => {
  it('an entry equal in every tie field, with new arrays, changes nothing', () => {
    const first = csstEntry()
    csstState().publish('cam-1', first)
    const before = csstState().entries
    csstState().publish('cam-1', {
      ...first,
      tie: { kind: 'twins', port: '1-1', options: ['a', 'b'] },
      taken: ['c', 'd']
    })
    expect(csstState().entries).toBe(before)
  })

  it('an absent tie and an untied one read the same', () => {
    const first = csstEntry({ tie: undefined })
    csstState().publish('cam-1', first)
    const before = csstState().entries
    csstState().publish('cam-1', { ...first, tie: { kind: 'untied' } })
    expect(csstState().entries).toBe(before)
  })

  it.each<[string, Partial<CameraStreamEntry>]>([
    ['the tie kind', { tie: { kind: 'shared', options: ['a', 'b'] } }],
    ['the port', { tie: { ...CSST_TWINS, port: '1-2' } }],
    ['an option', { tie: { kind: 'twins', port: '1-1', options: ['a', 'x'] } }],
    ['one option fewer', { tie: { kind: 'twins', port: '1-1', options: ['a'] } }],
    ['the device', { deviceId: null }],
    ['a taken element', { taken: ['c', 'e'] }],
    ['the taken length', { taken: ['c'] }],
    ['the again identity', { again: () => undefined }],
    ['an untied tie', { tie: { kind: 'untied' } }]
  ])('a changed %s republishes', (_name, change) => {
    csstState().publish('cam-1', csstEntry())
    const next = csstEntry(change)
    csstState().publish('cam-1', next)
    expect(csstState().entries['cam-1']).toBe(next)
  })

  it('a changed label of a serial tie republishes', () => {
    const here: CameraTie = { kind: 'here', deviceId: 'd1', label: 'A (0000:0001)', port: '1-2' }
    csstState().publish('cam-1', csstEntry({ tie: here }))
    const next = csstEntry({ tie: { ...here, label: 'B (0000:0001)' } })
    csstState().publish('cam-1', next)
    expect(csstState().entries['cam-1']).toBe(next)
  })
})
