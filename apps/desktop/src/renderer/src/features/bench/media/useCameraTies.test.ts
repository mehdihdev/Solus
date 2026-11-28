// SOLUSDEV-330 P5C-04 (spec 1.4, useCameraTies): when the renderer asks the main process which
// cameras answer its parts' bindings, and how the answers become ties. Injected bridge, device
// list and device-change source; deferred answers; fake timers for the settle read.
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { BenchPart, PartView } from '../benchScreen.types'
import type { LocalCamera } from './cameraSource'
import { CT_SETTLE_MS, type CameraTie, type CamerasHereAnswer } from './cameraTie'
import { useCameraTies, type CameraTieDeps, type CameraTies } from './useCameraTies'

const L1 = 'Desk Cam (046d:0825)'
const DEV1: LocalCamera = { deviceId: 'd1', label: L1 }
const HERE_1: CameraTie = { kind: 'here', deviceId: 'd1', label: L1, port: '1-2' }

interface UctDeferred<T> {
  promise: Promise<T>
  resolve: (value: T) => void
  reject: (error: unknown) => void
}

function uctDeferred<T>(): UctDeferred<T> {
  let resolve: (value: T) => void = () => undefined
  let reject: (error: unknown) => void = () => undefined
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

interface UctRig {
  asks: { bindings: string[]; fresh: boolean }[]
  heres: UctDeferred<CamerasHereAnswer>[]
  lists: UctDeferred<LocalCamera[]>[]
  listeners: Set<() => void>
  deps: Required<CameraTieDeps>
}

function uctRig(): UctRig {
  const rig: UctRig = {
    asks: [],
    heres: [],
    lists: [],
    listeners: new Set(),
    deps: {
      here: (bindings, fresh) => {
        rig.asks.push({ bindings: [...bindings], fresh: fresh === true })
        const answer = uctDeferred<CamerasHereAnswer>()
        rig.heres.push(answer)
        return answer.promise
      },
      listCameras: () => {
        const list = uctDeferred<LocalCamera[]>()
        rig.lists.push(list)
        return list.promise
      },
      onDeviceChange: (listener) => {
        rig.listeners.add(listener)
        return () => rig.listeners.delete(listener)
      }
    }
  }
  return rig
}

const uctPart = (partId: string, keys: string[]): BenchPart => ({
  partId,
  itemId: partId,
  addedAt: 1,
  kind: 'camera',
  view: { device_keys: keys } as unknown as PartView
})
const uctFound = (claims: number[], port = '1-2'): CamerasHereAnswer => ({
  ok: true,
  cameras: [{ label: L1, port, claims, sameLabel: 1 }],
  unclaimed: 0
})
const A = uctPart('A', ['uvc:SN-A'])
const B = uctPart('B', ['uvc:SN-B'])
const P5 = uctPart('P5', ['usb:BENCH-FIXTURE'])

async function uctSettle(): Promise<void> {
  await act(async () => {
    for (let i = 0; i < 12; i += 1) await Promise.resolve()
  })
}

async function uctAnswer(
  rig: UctRig,
  k: number,
  answer: CamerasHereAnswer,
  devices: LocalCamera[] = [DEV1]
): Promise<void> {
  rig.heres[k].resolve(answer)
  rig.lists[k].resolve(devices)
  await uctSettle()
}

interface UctProps {
  parts: readonly BenchPart[]
  shown: boolean
}

function uctMount(
  rig: UctRig | null,
  parts: readonly BenchPart[],
  deps?: CameraTieDeps
): RenderHookResult<CameraTies, UctProps> {
  return renderHook<CameraTies, UctProps>(
    ({ parts: given, shown }) => useCameraTies(given, shown, deps ?? rig?.deps),
    { initialProps: { parts, shown: true } }
  )
}

afterEach(() => {
  vi.useRealTimers()
  delete (navigator as { mediaDevices?: unknown }).mediaDevices
})

describe('useCameraTies: the first read', () => {
  it('an ok part looks until both answers, an untied part is tied at once', async () => {
    const rig = uctRig()
    const { result } = uctMount(rig, [P5, A])
    expect(result.current.ties.get('P5')).toEqual({ kind: 'untied' })
    expect(result.current.ties.get('A')).toEqual({ kind: 'looking' })
    expect(rig.asks).toEqual([{ bindings: ['SN-A'], fresh: false }])
    rig.heres[0].resolve(uctFound([0]))
    await uctSettle()
    expect(result.current.ties.get('A')).toEqual({ kind: 'looking' })
    rig.lists[0].resolve([DEV1])
    await uctSettle()
    expect(result.current.ties.get('A')).toEqual(HERE_1)
    expect(result.current.ties.get('P5')).toEqual({ kind: 'untied' })
  })

  it('no ok part: no ask, no list, no listener, every part tied at once', async () => {
    const here = vi.fn()
    const listCameras = vi.fn()
    const onDeviceChange = vi.fn()
    const bad = uctPart('BAD', ['uvc:a b'])
    const { result } = uctMount(null, [P5, bad], { here, listCameras, onDeviceChange })
    await uctSettle()
    expect(here).not.toHaveBeenCalled()
    expect(listCameras).not.toHaveBeenCalled()
    expect(onDeviceChange).not.toHaveBeenCalled()
    expect(result.current.ties.get('P5')).toEqual({ kind: 'untied' })
    expect(result.current.ties.get('BAD')).toEqual({ kind: 'cannotTell' })
  })

  it('no device-change source and a media list with no addEventListener do not throw', async () => {
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { enumerateDevices: async () => [] }
    })
    const rig = uctRig()
    const { result } = uctMount(null, [A], { here: rig.deps.here })
    rig.heres[0].resolve(uctFound([0]))
    await uctSettle()
    expect(result.current.ties.get('A')).toEqual({ kind: 'cannotTell' })
  })

  it('no media list at all reads as no device', async () => {
    const rig = uctRig()
    const { result } = uctMount(null, [A], { here: rig.deps.here })
    rig.heres[0].resolve(uctFound([0]))
    await uctSettle()
    expect(result.current.ties.get('A')).toEqual({ kind: 'cannotTell' })
  })

  it('no bridge reads unknown, a rejected ask reads unknown', async () => {
    const rig = uctRig()
    const bare = uctMount(null, [A], { listCameras: rig.deps.listCameras })
    rig.lists[0].resolve([DEV1])
    await uctSettle()
    expect(bare.result.current.ties.get('A')).toEqual({ kind: 'unknown' })
    const listCameras = async (): Promise<LocalCamera[]> => [DEV1]
    const rejected = uctMount(null, [A], {
      here: () => Promise.reject(new Error('x')),
      listCameras
    })
    await uctSettle()
    expect(rejected.result.current.ties.get('A')).toEqual({ kind: 'unknown' })
  })

  it('a malformed answer reads unknown, never throws', async () => {
    const rig = uctRig()
    const { result } = uctMount(rig, [A])
    await uctAnswer(rig, 0, { ok: true, cameras: 'x' } as unknown as CamerasHereAnswer)
    expect(result.current.ties.get('A')).toEqual({ kind: 'unknown' })
  })
})

describe('useCameraTies: one read per trigger', () => {
  it('a re-render with the same bindings asks nothing; a changed list asks again', async () => {
    const rig = uctRig()
    const { rerender } = uctMount(rig, [A])
    await uctAnswer(rig, 0, uctFound([0]))
    rerender({ parts: [uctPart('A', ['uvc:SN-A'])], shown: true })
    await uctSettle()
    expect(rig.asks).toHaveLength(1)
    rerender({ parts: [A, B], shown: true })
    await uctSettle()
    expect(rig.asks.at(-1)).toEqual({ bindings: ['SN-A', 'SN-B'], fresh: false })
  })

  it('again asks fresh, and again is a stable function', async () => {
    const rig = uctRig()
    const { result, rerender } = uctMount(rig, [A])
    await uctAnswer(rig, 0, uctFound([0]))
    const { again } = result.current
    rerender({ parts: [A], shown: true })
    expect(result.current.again).toBe(again)
    act(() => again())
    expect(rig.asks).toEqual([
      { bindings: ['SN-A'], fresh: false },
      { bindings: ['SN-A'], fresh: true }
    ])
  })

  it('a device change asks fresh, then once more after the settle time', async () => {
    vi.useFakeTimers()
    const rig = uctRig()
    uctMount(rig, [A])
    await uctAnswer(rig, 0, uctFound([0]))
    act(() => [...rig.listeners].forEach((listener) => listener()))
    expect(rig.asks).toHaveLength(2)
    await uctAnswer(rig, 1, uctFound([0]))
    act(() => vi.advanceTimersByTime(CT_SETTLE_MS - 1))
    expect(rig.asks).toHaveLength(2)
    act(() => vi.advanceTimersByTime(1))
    expect(rig.asks.map((ask) => ask.fresh)).toEqual([false, true, true])
  })

  it('triggers during a read give exactly one more read after it', async () => {
    const rig = uctRig()
    const { result } = uctMount(rig, [A])
    act(() => {
      result.current.again()
      result.current.again()
    })
    expect(rig.asks).toHaveLength(1)
    await uctAnswer(rig, 0, uctFound([0]))
    expect(rig.asks).toEqual([
      { bindings: ['SN-A'], fresh: false },
      { bindings: ['SN-A'], fresh: true }
    ])
    await uctAnswer(rig, 1, uctFound([0]))
    expect(rig.asks).toHaveLength(2)
  })
})

describe('useCameraTies: which answer applies', () => {
  it('an answer asked for another binding list is never applied', async () => {
    const rig = uctRig()
    const { result, rerender } = uctMount(rig, [A])
    rerender({ parts: [B, A], shown: true })
    await uctAnswer(rig, 0, uctFound([0]))
    expect(result.current.ties.get('B')).toEqual({ kind: 'looking' })
    expect(result.current.ties.get('A')).toEqual({ kind: 'looking' })
    expect(rig.asks[1]).toEqual({ bindings: ['SN-B', 'SN-A'], fresh: false })
    await uctAnswer(rig, 1, uctFound([1]))
    expect(result.current.ties.get('A')).toEqual(HERE_1)
    expect(result.current.ties.get('B')).toEqual({ kind: 'absent', port: null })
  })

  it('a re-read keeps the tie while in flight, and a failed one keeps it after', async () => {
    const rig = uctRig()
    const { result } = uctMount(rig, [A])
    await uctAnswer(rig, 0, uctFound([0]))
    act(() => result.current.again())
    expect(result.current.ties.get('A')).toEqual(HERE_1)
    await uctAnswer(rig, 1, { ok: false, reason: 'unreadable' })
    expect(result.current.ties.get('A')).toEqual(HERE_1)
    act(() => result.current.again())
    rig.heres[2].reject(new Error('gone'))
    rig.lists[2].resolve([DEV1])
    await uctSettle()
    expect(result.current.ties.get('A')).toEqual(HERE_1)
  })
})

describe('useCameraTies: off the page', () => {
  it('no read, no listener, no settle read; the ties of parts still given hold', async () => {
    vi.useFakeTimers()
    const rig = uctRig()
    const { result, rerender } = uctMount(rig, [A, B])
    await uctAnswer(rig, 0, uctFound([0]))
    act(() => [...rig.listeners].forEach((listener) => listener()))
    await uctAnswer(rig, 1, uctFound([0]))
    rerender({ parts: [A, B], shown: false })
    expect(rig.listeners.size).toBe(0)
    act(() => vi.advanceTimersByTime(CT_SETTLE_MS * 2))
    act(() => result.current.again())
    rerender({ parts: [A], shown: false })
    await uctSettle()
    expect(rig.asks).toHaveLength(2)
    expect(result.current.ties.get('A')).toEqual(HERE_1)
    expect(result.current.ties.has('B')).toBe(false)
  })

  it('back on the page with a part back: it looks, one read, then it is tied', async () => {
    const rig = uctRig()
    const { result, rerender } = uctMount(rig, [A, B])
    await uctAnswer(rig, 0, uctFound([0]))
    rerender({ parts: [A], shown: false })
    rerender({ parts: [A, B], shown: true })
    expect(result.current.ties.get('B')).toEqual({ kind: 'looking' })
    expect(result.current.ties.get('A')).toEqual(HERE_1)
    expect(rig.asks).toHaveLength(2)
    expect(rig.listeners.size).toBe(1)
    await uctAnswer(rig, 1, uctFound([1]))
    expect(result.current.ties.get('B')).toEqual(HERE_1)
    expect(result.current.ties.get('A')).toEqual({ kind: 'absent', port: null })
    expect(rig.asks).toHaveLength(2)
  })

  it('an answer that arrives off the page is not applied', async () => {
    const rig = uctRig()
    const { result, rerender } = uctMount(rig, [A])
    rerender({ parts: [A], shown: false })
    await uctAnswer(rig, 0, uctFound([0]))
    expect(result.current.ties.get('A')).toEqual({ kind: 'looking' })
  })
})
