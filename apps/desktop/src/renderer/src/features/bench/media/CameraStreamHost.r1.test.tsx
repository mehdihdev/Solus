// SOLUSDEV-330 P5C review round 1 (findings 4, 5, 8): the camera host keeps a kept camera
// open on return to the page, never lets two parts hold one camera at any commit, and never
// lets a part take a camera another part streams. An injected stream hook logs every open and
// close from a passive effect (as the real hook starts and stops a track) and checks, at every
// commit, that no device is held by two parts. No camera is opened.
import { act, render } from '@testing-library/react'
import { useEffect, useLayoutEffect, type ReactElement } from 'react'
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

const R1_PROJECT = 'p1'
const R1_EMAIL = 'a@example.test'
const R1_L1 = 'Desk Cam (046d:0825)'
const R1_AGAIN = (): void => undefined
const R1_STATE: CameraStreamState = {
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

const r1Part = (id: string, key: string): BenchPart => ({
  partId: id,
  itemId: id,
  addedAt: 1,
  kind: 'camera',
  view: { entity_id: id, device_keys: [key], channels: [] } as unknown as PartView
})
const r1Here = (deviceId: string): CameraTie => ({
  kind: 'here',
  deviceId,
  label: R1_L1,
  port: '1-2'
})

/** Opens and closes, in order, from the passive effect (a track started and stopped). */
let log: string[] = []
/** The device each part holds as of the last commit (layout phase), and every clash seen. */
let held = new Map<string, string>()
let clashes: string[] = []
let ties: ReadonlyMap<string, CameraTie> = new Map()

function useR1Stream(input: CameraStreamInput): CameraStreamState {
  const id = input.part.entity_id
  const device = input.deviceId
  useLayoutEffect(() => {
    if (device === null) return undefined
    for (const [other, its] of held) if (its === device) clashes.push(`${other}+${id}:${device}`)
    held.set(id, device)
    return () => {
      held.delete(id)
    }
  }, [id, device])
  useEffect(() => {
    if (device === null) return undefined
    log.push(`open ${id} ${device}`)
    return () => {
      log.push(`close ${id} ${device}`)
    }
  }, [id, device])
  return R1_STATE
}

const r1Ties = (): CameraTies => ({ ties, again: R1_AGAIN })

const r1Pick = (partId: string, deviceId: string, label = R1_L1): void =>
  useCameraPickStore.getState().setPick(pickKey(R1_EMAIL, R1_PROJECT, partId), { deviceId, label })
const r1Entry = (partId: string): CameraStreamEntry | null =>
  selectCameraStream(useCameraStreamStore.getState(), partId)

function r1Host(change: Partial<CameraStreamHostProps>): ReactElement {
  return (
    <CameraStreamHost
      projectId={R1_PROJECT}
      parts={[]}
      cameraSessions={new Map()}
      email={R1_EMAIL}
      useStream={useR1Stream}
      useTies={r1Ties}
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
})

describe('a kept camera stays open on return to the page (finding 4, decision 32)', () => {
  it.each([
    ['plain parts', false],
    ['parts tied by serial', true]
  ])('%s: back on the page no track is stopped and none is started', (_name, tied) => {
    const A = r1Part('A', 'usb:A')
    const B = r1Part('B', tied ? 'uvc:SN-B' : 'usb:B')
    const C = r1Part('C', tied ? 'uvc:SN-C' : 'usb:C')
    if (tied) {
      ties = new Map([
        ['B', r1Here('dB')],
        ['C', r1Here('dC')]
      ])
    } else {
      r1Pick('B', 'dB')
      r1Pick('C', 'dC')
    }
    const parts = [A, B, C]
    const { rerender } = render(r1Host({ parts }))
    expect(log).toEqual(['open B dB', 'open C dC'])
    rerender(r1Host({ parts, keptAway: new Set(['B', 'C']) }))
    log.push('--- back')
    rerender(r1Host({ parts }))
    rerender(r1Host({ parts }))
    expect(log).toEqual(['open B dB', 'open C dC', '--- back'])
    expect(r1Entry('A')?.deviceId).toBeNull()
    expect(r1Entry('B')?.deviceId).toBe('dB')
    expect(r1Entry('C')?.deviceId).toBe('dC')
  })

  it('an earlier part back on the page with a pick of the kept camera asks; nothing flips', () => {
    const A = r1Part('A', 'usb:A')
    const B = r1Part('B', 'usb:B')
    r1Pick('A', 'x')
    r1Pick('B', 'x')
    const parts = [A, B]
    const { rerender } = render(r1Host({ parts, keptAway: new Set(['B']) }))
    expect(log).toEqual(['open B x'])
    rerender(r1Host({ parts }))
    rerender(r1Host({ parts }))
    rerender(r1Host({ parts }))
    expect(log).toEqual(['open B x'])
    expect(clashes).toEqual([])
    expect(r1Entry('A')).toMatchObject({ deviceId: null, taken: ['x'] })
    expect(r1Entry('B')?.deviceId).toBe('x')
  })
})

describe('never two parts on one camera, not for one commit (finding 5)', () => {
  const B = r1Part('B', 'usb:B')
  const A = r1Part('A', 'uvc:SN-A')
  const portTie: CameraTie = { kind: 'atPort', deviceId: 'd1', label: R1_L1, port: '3-2.1' }

  it.each([
    ['looking to here, B first', [B, A], r1Here('d1'), false],
    ['looking to here, A first', [A, B], r1Here('d1'), false],
    ['looking to a confirmed port tie, B first', [B, A], portTie, true],
    ['looking to a confirmed port tie, A first', [A, B], portTie, true]
  ])('%s: no commit holds d1 for both', (_name, parts, tie, confirmed) => {
    r1Pick('B', 'd1')
    if (confirmed) r1Pick('A', 'd1')
    ties = new Map([['A', { kind: 'looking' }]])
    const { rerender } = render(r1Host({ parts }))
    rerender(r1Host({ parts }))
    // review r2 (finding 2): B's pick waits while A's tie is looked up; it never opens first
    expect(r1Entry('B')?.deviceId).toBeUndefined()
    ties = new Map([['A', tie]])
    rerender(r1Host({ parts }))
    rerender(r1Host({ parts }))
    expect(clashes).toEqual([])
    expect(r1Entry('A')?.deviceId).toBe('d1')
    expect(r1Entry('B')?.deviceId).toBeNull()
    expect(log).toEqual(['open A d1'])
  })
})

describe('a part never takes a camera another part streams (finding 8)', () => {
  it('the earlier part does not hold or offer the camera a later part streams', () => {
    const first = r1Part('B', 'usb:B')
    const second = r1Part('A', 'usb:A')
    const parts = [first, second]
    r1Pick('A', 'd1')
    const { rerender } = render(r1Host({ parts }))
    rerender(r1Host({ parts }))
    expect(r1Entry('A')?.deviceId).toBe('d1')
    expect(r1Entry('B')?.taken).toEqual(['d1'])
    act(() => r1Entry('B')?.choose({ deviceId: 'd1', label: R1_L1 }))
    rerender(r1Host({ parts }))
    expect(r1Entry('A')?.deviceId).toBe('d1')
    expect(r1Entry('B')?.deviceId).toBeNull()
    expect(log).toEqual(['open A d1'])
    expect(clashes).toEqual([])
  })
})
