// SOLUSDEV-330 P5C review round 2 (findings 1, 2, 3): when a holder lets go only the earlier of
// two waiting parts takes its camera; a pick never opens a camera while another part's tie is
// still being looked up; a later part whose capture failed no longer holds its camera. The
// injected stream hook logs every open and close from a passive effect and checks, at every
// commit, that no device is held by two parts (a failed capture holds nothing). No camera opens.
import { act, render } from '@testing-library/react'
import { useEffect, useLayoutEffect, useState, type ReactElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchPart, PartView } from '../benchScreen.types'
import { pickKey, useCameraPickStore } from './cameraPicks'
import { CSH_LOOK_WAIT_MS, CameraStreamHost, type CameraStreamHostProps } from './CameraStreamHost'
import {
  selectCameraStream,
  useCameraStreamStore,
  type CameraStreamEntry
} from './cameraStreamStore'
import type { CameraTie } from './cameraTie'
import type { CameraStreamInput, CameraStreamState } from './useCameraStream'
import type { CameraTies } from './useCameraTies'

const R2_PROJECT = 'p1'
const R2_EMAIL = 'a@example.test'
const R2_L1 = 'Desk Cam (046d:0825)'
const R2_AGAIN = (): void => undefined
const R2_STATE: CameraStreamState = {
  stream: null,
  phase: 'live',
  link: null,
  fps: null,
  width: null,
  height: null,
  behindMs: null,
  lastFrameAt: null,
  recording: false,
  encoderFailed: false
}
const R2_FAILED: CameraStreamState = { ...R2_STATE, phase: 'failed' }
const R2_NONE: CameraStreamState = { ...R2_STATE, phase: 'no_pick' }

const r2Part = (id: string, key: string): BenchPart => ({
  partId: id,
  itemId: id,
  addedAt: 1,
  kind: 'camera',
  view: { entity_id: id, device_keys: [key], channels: [] } as unknown as PartView
})
const r2Here = (deviceId: string): CameraTie => ({
  kind: 'here',
  deviceId,
  label: R2_L1,
  port: '1-2'
})
const LOOKING: CameraTie = { kind: 'looking' }

let log: string[] = []
let held = new Map<string, string>()
let clashes: string[] = []
let ties: ReadonlyMap<string, CameraTie> = new Map()
/** Parts whose CURRENT run fails at their next render: it reports `failed` and holds no camera
 *  until its device changes; a new run starts fresh, as the real hook's does (review r4, R3). */
let failed = new Set<string>()

/** The device whose run failed, kept per run: a run on another device (or none) clears it. */
function useR2Down(id: string, device: string | null): boolean {
  const [downOn, setDownOn] = useState<string | null>(null)
  if (device !== null && failed.has(id) && downOn !== device) {
    failed.delete(id)
    setDownOn(device)
  }
  if (downOn !== null && downOn !== device) setDownOn(null)
  return device !== null && downOn === device
}

function useR2Stream(input: CameraStreamInput): CameraStreamState {
  const id = input.part.entity_id
  const device = input.deviceId
  const down = useR2Down(id, device)
  useLayoutEffect(() => {
    if (device === null || down) return undefined
    for (const [other, its] of held) if (its === device) clashes.push(`${other}+${id}:${device}`)
    held.set(id, device)
    return () => {
      held.delete(id)
    }
  }, [id, device, down])
  useEffect(() => {
    if (device === null) return undefined
    log.push(`open ${id} ${device}`)
    return () => {
      log.push(`close ${id} ${device}`)
    }
  }, [id, device])
  if (device === null) return R2_NONE
  return down ? R2_FAILED : R2_STATE
}

const r2Ties = (): CameraTies => ({ ties, again: R2_AGAIN })
const r2Pick = (partId: string, deviceId: string): void =>
  useCameraPickStore
    .getState()
    .setPick(pickKey(R2_EMAIL, R2_PROJECT, partId), { deviceId, label: R2_L1 })
const r2Entry = (partId: string): CameraStreamEntry | null =>
  selectCameraStream(useCameraStreamStore.getState(), partId)
const r2Opens = (): string[] => log.filter((line) => line.startsWith('open'))

function r2Host(change: Partial<CameraStreamHostProps>): ReactElement {
  return (
    <CameraStreamHost
      projectId={R2_PROJECT}
      parts={[]}
      cameraSessions={new Map()}
      email={R2_EMAIL}
      useStream={useR2Stream}
      useTies={r2Ties}
      {...change}
    />
  )
}

beforeEach(() => {
  localStorage.clear()
  useCameraPickStore.setState({ picks: {} })
  useCameraStreamStore.setState({ entries: {} })
  log = []
  held = new Map()
  clashes = []
  ties = new Map()
  failed = new Set()
})

afterEach(() => {
  vi.useRealTimers()
})

/** C lets go of its camera: Change camera, off the bench, or its serial tie turning absent. */
function r2LetGo(how: 'forget' | 'remove' | 'absent', all: BenchPart[]): BenchPart[] {
  if (how === 'forget') act(() => r2Entry('C')?.forget())
  if (how === 'absent') ties = new Map([['C', { kind: 'absent', port: null }]])
  return how === 'remove' ? all.filter((part) => part.partId !== 'C') : all
}

describe('when a holder lets go, only the earlier waiting part takes its camera (finding 1)', () => {
  const A = r2Part('A', 'usb:A')
  const B = r2Part('B', 'usb:B')

  it.each([
    ['Change camera on C', 'forget'],
    ['C taken off the bench', 'remove'],
    ['C, a serial tie, turning absent', 'absent']
  ] as const)('%s: A takes d, B does not, at no commit both', (_name, how) => {
    const C = r2Part('C', how === 'absent' ? 'uvc:SN-C' : 'usb:C')
    r2Pick('A', 'd')
    r2Pick('B', 'd')
    if (how === 'absent') ties = new Map([['C', r2Here('d')]])
    else r2Pick('C', 'd')
    const all = [A, B, C]
    const { rerender } = render(r2Host({ parts: all, keptAway: new Set(['C']) }))
    rerender(r2Host({ parts: all }))
    rerender(r2Host({ parts: all }))
    expect(r2Entry('C')?.deviceId).toBe('d')
    expect(r2Entry('A')?.deviceId).toBeNull()
    expect(r2Entry('B')?.deviceId).toBeNull()
    log = []
    const parts = r2LetGo(how, all)
    rerender(r2Host({ parts }))
    rerender(r2Host({ parts }))
    rerender(r2Host({ parts }))
    expect(clashes).toEqual([])
    expect(r2Opens()).toEqual(['open A d'])
    expect(r2Entry('A')?.deviceId).toBe('d')
    expect(r2Entry('B')?.deviceId).toBeNull()
  })
})

describe('a pick never opens a camera while another part is looked up (finding 2)', () => {
  const A = r2Part('A', 'uvc:SN')
  const B = r2Part('B', 'usb:B')

  it('a fresh mount: B waits while A looks, then only A opens d', () => {
    r2Pick('B', 'd')
    ties = new Map([['A', LOOKING]])
    const { rerender } = render(r2Host({ parts: [A, B] }))
    rerender(r2Host({ parts: [A, B] }))
    expect(r2Entry('B')?.deviceId).not.toBe('d')
    expect(log).toEqual([])
    ties = new Map([['A', r2Here('d')]])
    rerender(r2Host({ parts: [A, B] }))
    rerender(r2Host({ parts: [A, B] }))
    expect(log).toEqual(['open A d'])
    expect(clashes).toEqual([])
    expect(r2Entry('B')?.deviceId).toBeNull()
  })

  it('a return to the page: the opens are exactly the tie part, never B first', () => {
    r2Pick('B', 'd')
    ties = new Map([['A', r2Here('d')]])
    const { rerender } = render(r2Host({ parts: [A, B] }))
    rerender(r2Host({ parts: [A, B] }))
    expect(log).toEqual(['open A d'])
    rerender(r2Host({ parts: [A, B], keptAway: new Set() }))
    log = []
    ties = new Map([['A', LOOKING]])
    rerender(r2Host({ parts: [A, B] }))
    rerender(r2Host({ parts: [A, B] }))
    ties = new Map([['A', r2Here('d')]])
    rerender(r2Host({ parts: [A, B] }))
    rerender(r2Host({ parts: [A, B] }))
    expect(r2Opens()).toEqual(['open A d'])
    expect(clashes).toEqual([])
    expect(r2Entry('B')?.deviceId).toBeNull()
  })

  it('a part already streaming keeps its camera while another looks (round 1, ruling 4)', () => {
    r2Pick('B', 'd1')
    ties = new Map([['A', { kind: 'absent', port: null }]])
    const { rerender } = render(r2Host({ parts: [A, B] }))
    rerender(r2Host({ parts: [A, B] }))
    expect(log).toEqual(['open B d1'])
    ties = new Map([['A', LOOKING]])
    rerender(r2Host({ parts: [A, B] }))
    rerender(r2Host({ parts: [A, B] }))
    expect(log).toEqual(['open B d1'])
    expect(r2Entry('B')?.deviceId).toBe('d1')
  })

  it('a tie never answered: the wait ends at its bound and the pick opens', () => {
    vi.useFakeTimers()
    r2Pick('B', 'd')
    ties = new Map([['A', LOOKING]])
    const { rerender } = render(r2Host({ parts: [A, B] }))
    rerender(r2Host({ parts: [A, B] }))
    expect(log).toEqual([])
    // review r3 (finding 2): just under the bound nothing opens; at the bound the pick opens
    expect(CSH_LOOK_WAIT_MS).toBe(5_000)
    act(() => vi.advanceTimersByTime(CSH_LOOK_WAIT_MS - 1))
    rerender(r2Host({ parts: [A, B] }))
    expect(log).toEqual([])
    act(() => vi.advanceTimersByTime(1))
    rerender(r2Host({ parts: [A, B] }))
    expect(log).toEqual(['open B d'])
  })
})

describe('a later part whose capture failed holds its camera no more (finding 3)', () => {
  it('the earlier part with a pick of it takes it, once; nothing flips after', () => {
    const E = r2Part('E', 'usb:E')
    const L = r2Part('L', 'usb:L')
    r2Pick('E', 'd')
    r2Pick('L', 'd')
    const parts = [E, L]
    const { rerender } = render(r2Host({ parts, keptAway: new Set(['L']) }))
    rerender(r2Host({ parts }))
    rerender(r2Host({ parts }))
    expect(r2Entry('E')).toMatchObject({ deviceId: null, taken: ['d'] })
    failed = new Set(['L'])
    rerender(r2Host({ parts }))
    rerender(r2Host({ parts }))
    rerender(r2Host({ parts }))
    rerender(r2Host({ parts }))
    expect(r2Opens()).toEqual(['open L d', 'open E d'])
    expect(clashes).toEqual([])
    expect(r2Entry('E')?.deviceId).toBe('d')
    // review r4 (R2): the failed part stays on its device (it said it was null before)
    expect(r2Entry('L')).toMatchObject({ deviceId: 'd', stream: { phase: 'failed' }, taken: [] })
  })

  it('review r3: an earlier part whose capture ended lets a later part take it, once; it stays', () => {
    const E = r2Part('E', 'usb:E')
    const L = r2Part('L', 'usb:L')
    r2Pick('E', 'd')
    r2Pick('L', 'd')
    const parts = [E, L]
    const { rerender } = render(r2Host({ parts, keptAway: new Set(['E']) }))
    expect(r2Opens()).toEqual(['open E d'])
    failed = new Set(['E'])
    rerender(r2Host({ parts, keptAway: new Set(['E']) }))
    rerender(r2Host({ parts }))
    rerender(r2Host({ parts }))
    rerender(r2Host({ parts }))
    rerender(r2Host({ parts }))
    expect(r2Opens()).toEqual(['open E d', 'open L d'])
    expect(clashes).toEqual([])
    expect(r2Entry('L')?.deviceId).toBe('d')
    // review r4 (R2): E stays on d saying it stopped (it asked again, null with d taken, before)
    expect(r2Entry('E')).toMatchObject({ deviceId: 'd', stream: { phase: 'failed' }, taken: [] })
  })
})
