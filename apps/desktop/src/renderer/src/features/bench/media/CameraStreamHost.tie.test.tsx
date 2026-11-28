// SOLUSDEV-330 P5C-04 (spec 1.5): the camera host passes each runner its part's tie, and the
// runner opens the tie's device, the confirmed port device, or P5's pick, never one camera for
// two parts. Injected stream hook (records the device it is asked to open) and injected ties.
import { act, render } from '@testing-library/react'
import type { ReactElement } from 'react'
import { beforeEach, describe, expect, it } from 'vitest'
import type { BenchPart, PartView } from '../benchScreen.types'
import { pickKey, useCameraPickStore } from './cameraPicks'
import { CameraStreamHost, type CameraStreamHostProps } from './CameraStreamHost'
import {
  selectCameraStream,
  useCameraStreamStore,
  type CameraStreamEntry
} from './cameraStreamStore'
import type { CameraTie } from './cameraTie'
import type { CameraStreamInput, CameraStreamState } from './useCameraStream'
import type { CameraTies } from './useCameraTies'

const PROJECT = 'p1'
const EMAIL = 'a@example.test'
const L1 = 'Desk Cam (046d:0825)'
const CSHT_AGAIN = (): void => undefined

const cshtPart = (id: string, key: string): BenchPart => ({
  partId: id,
  itemId: id,
  addedAt: 1,
  kind: 'camera',
  view: { entity_id: id, device_keys: [key], channels: [] } as unknown as PartView
})
const A = cshtPart('A', 'uvc:SN-A')
const B = cshtPart('B', 'uvc:SN-B')

const cshtHere = (deviceId: string): CameraTie => ({
  kind: 'here',
  deviceId,
  label: L1,
  port: '1-2'
})

/** What each part's stream hook was asked to open, render by render. */
let opened: Record<string, (string | null)[]> = {}
let ties: ReadonlyMap<string, CameraTie> = new Map()
let tiesAsked: { ids: string[]; shown: boolean }[] = []
const states = new Map<string | null, CameraStreamState>()

function cshtStream(input: CameraStreamInput): CameraStreamState {
  const id = input.part.entity_id
  opened = { ...opened, [id]: [...(opened[id] ?? []), input.deviceId] }
  const state = states.get(input.deviceId) ?? {
    stream: null,
    phase: input.deviceId === null ? 'no_pick' : 'live',
    link: null,
    fps: null,
    width: null,
    height: null,
    behindMs: null,
    lastFrameAt: null,
    recording: false,
    encoderFailed: false
  }
  states.set(input.deviceId, state)
  return state
}

function cshtTies(parts: readonly BenchPart[], shown: boolean): CameraTies {
  tiesAsked = [...tiesAsked, { ids: parts.map((part) => part.partId), shown }]
  return { ties, again: CSHT_AGAIN }
}

const cshtPick = (partId: string, deviceId: string): void =>
  useCameraPickStore.getState().setPick(pickKey(EMAIL, PROJECT, partId), { deviceId, label: L1 })
const cshtEntry = (partId: string): CameraStreamEntry | null =>
  selectCameraStream(useCameraStreamStore.getState(), partId)
const cshtLast = (partId: string): string | null | undefined => opened[partId]?.at(-1)
/** The devices asked for, a repeat of the one before left out. */
const cshtSteps = (partId: string): (string | null)[] =>
  (opened[partId] ?? []).filter((device, i, all) => i === 0 || all[i - 1] !== device)

function cshtHost(change: Partial<CameraStreamHostProps> = {}): ReactElement {
  return (
    <CameraStreamHost
      projectId={PROJECT}
      parts={[A]}
      cameraSessions={new Map()}
      email={EMAIL}
      useStream={cshtStream}
      useTies={cshtTies}
      {...change}
    />
  )
}

beforeEach(() => {
  localStorage.clear()
  useCameraPickStore.setState({ picks: {} })
  useCameraStreamStore.setState({ entries: {} })
  opened = {}
  ties = new Map()
  tiesAsked = []
})

describe('CameraStreamHost: the tie decides the device', () => {
  it('a serial tie passes its device, and a remembered pick of another stays unused and kept', () => {
    cshtPick('A', 'zz')
    ties = new Map([['A', cshtHere('d1')]])
    render(cshtHost())
    expect(opened.A.every((device) => device === 'd1')).toBe(true)
    expect(cshtEntry('A')?.tie).toEqual(cshtHere('d1'))
    expect(cshtEntry('A')?.again).toBe(CSHT_AGAIN)
    expect(cshtEntry('A')?.deviceId).toBe('d1')
    expect(useCameraPickStore.getState().picks[pickKey(EMAIL, PROJECT, 'A')]?.deviceId).toBe('zz')
  })

  it('absent and looking pass null whatever was picked', () => {
    cshtPick('A', 'd1')
    ties = new Map([['A', { kind: 'absent', port: '1-2' }]])
    const { rerender } = render(cshtHost())
    ties = new Map([['A', { kind: 'looking' }]])
    rerender(cshtHost())
    expect(opened.A.every((device) => device === null)).toBe(true)
  })

  it('twins pass a remembered pick only when it is an option', () => {
    ties = new Map([['A', { kind: 'twins', port: '1-1', options: ['a', 'b'] }]])
    cshtPick('A', 'zz')
    const { rerender } = render(cshtHost())
    expect(cshtLast('A')).toBeNull()
    act(() => cshtPick('A', 'b'))
    rerender(cshtHost())
    expect(cshtLast('A')).toBe('b')
  })

  it('a port tie opens only once the stored pick is its device', () => {
    ties = new Map([['A', { kind: 'atPort', deviceId: 'd1', label: L1, port: '3-2.1' }]])
    render(cshtHost())
    expect(opened.A.every((device) => device === null)).toBe(true)
    act(() => cshtEntry('A')?.choose({ deviceId: 'd1', label: L1 }))
    expect(cshtLast('A')).toBe('d1')
    expect(cshtEntry('A')?.deviceId).toBe('d1')
  })

  it('a part with no uvc key passes P5 pick exactly, through the real ties hook', () => {
    const p5 = cshtPart('P5', 'usb:BENCH-FIXTURE')
    cshtPick('P5', 'zz')
    render(cshtHost({ parts: [p5], useTies: undefined }))
    expect(opened.P5.every((device) => device === 'zz')).toBe(true)
    expect(cshtEntry('P5')?.tie).toEqual({ kind: 'untied' })
  })

  it('here, unplugged, back, then a new device id: the device follows', () => {
    ties = new Map([['A', cshtHere('d1')]])
    const { rerender } = render(cshtHost())
    for (const tie of [{ kind: 'absent', port: null }, cshtHere('d1'), cshtHere('d2')] as const) {
      ties = new Map([['A', tie]])
      rerender(cshtHost())
    }
    expect(cshtSteps('A')).toEqual(['d1', null, 'd1', 'd2'])
  })
})

describe('CameraStreamHost: the parts it ties', () => {
  it('off the page the ties hook is told so, with only the kept parts', () => {
    const { rerender } = render(cshtHost({ parts: [A, B], keptAway: new Set(['B']) }))
    expect(tiesAsked.at(-1)).toEqual({ ids: ['B'], shown: false })
    rerender(cshtHost({ parts: [A, B] }))
    expect(tiesAsked.at(-1)).toEqual({ ids: ['A', 'B'], shown: true })
  })

  it('two parts tied to two cameras each get their own, one runner per part', () => {
    ties = new Map([
      ['A', cshtHere('d1')],
      ['B', cshtHere('d2')]
    ])
    render(cshtHost({ parts: [A, B] }))
    expect(cshtLast('A')).toBe('d1')
    expect(cshtLast('B')).toBe('d2')
    expect(Object.keys(useCameraStreamStore.getState().entries).sort()).toEqual(['A', 'B'])
  })

  it('an untied part whose pick is another part serial camera opens nothing', () => {
    ties = new Map([['A', cshtHere('d1')]])
    cshtPick('B', 'd1')
    render(cshtHost({ parts: [A, B] }))
    expect(opened.B.every((device) => device === null)).toBe(true)
    expect(cshtEntry('B')?.taken).toEqual(['d1'])
    expect(cshtEntry('B')?.deviceId).toBeNull()
  })

  it('a serial tie of a later part wins over an earlier part pick of that camera', () => {
    ties = new Map([['A', cshtHere('d1')]])
    cshtPick('B', 'd1')
    render(cshtHost({ parts: [B, A] }))
    expect(opened.B.every((device) => device === null)).toBe(true)
    expect(cshtLast('A')).toBe('d1')
  })

  it('two untied parts that picked one camera: the earlier keeps it, nothing flips', () => {
    const first = cshtPart('A', 'usb:A')
    const second = cshtPart('B', 'usb:B')
    cshtPick('A', 'x')
    cshtPick('B', 'x')
    const { rerender } = render(cshtHost({ parts: [first, second] }))
    rerender(cshtHost({ parts: [first, second] }))
    rerender(cshtHost({ parts: [first, second] }))
    // With other runners a runner opens from its first commit on, when theirs are published.
    expect(cshtSteps('A')).toEqual([null, 'x'])
    expect(opened.B.every((device) => device === null)).toBe(true)
    expect(cshtEntry('A')).toMatchObject({ deviceId: 'x', taken: [] })
    expect(cshtEntry('B')).toMatchObject({ deviceId: null, taken: ['x'] })
  })

  it('three untied parts on one camera: only the first ever passes it', () => {
    const parts = ['A', 'B', 'C'].map((id) => cshtPart(id, `usb:${id}`))
    for (const id of ['A', 'B', 'C']) cshtPick(id, 'x')
    const { rerender } = render(cshtHost({ parts }))
    rerender(cshtHost({ parts }))
    expect(cshtLast('A')).toBe('x')
    expect(opened.B.every((device) => device === null)).toBe(true)
    expect(opened.C.every((device) => device === null)).toBe(true)
    expect(cshtEntry('C')).toMatchObject({ deviceId: null, taken: ['x'] })
  })
})
