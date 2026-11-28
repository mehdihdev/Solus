// SOLUSDEV-330 P5C-05 (spec 1.8): when the add menu opens it asks this computer's main process,
// once, which cameras answer the own `uvc:` bindings of the part views it was given (also with
// none). The answer is untrusted: a rejected ask reads `unreadable`, no bridge `unsupported`.
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from 'vitest'
import type { PartView } from '../benchScreen.types'
import type { LocalCamera } from '../media/cameraSource'
import type { CamerasHereAnswer } from '../media/cameraTie'
import { listRuns } from '../runs/runsApi'
import { useBenchAddSources } from './useBenchAddSources'

vi.mock('../runs/runsApi', () => ({ listRuns: vi.fn() }))

const bastView = (id: string, keys: string[]): PartView =>
  ({ entity_id: id, device_keys: keys, channels: [] }) as unknown as PartView
const BAST_VIEWS = [
  bastView('a', ['uvc:SN-A']),
  bastView('b', ['usb:BENCH-FIXTURE-CAMERA-0001']),
  bastView('c', ['uvc:port-3-2.1', 'uvc:SN-ALIAS'])
]
const BAST_ANSWER: CamerasHereAnswer = { ok: true, cameras: [], unclaimed: 1 }
const bastList = (): Mock<() => Promise<LocalCamera[]>> =>
  vi.fn(() => Promise.resolve([{ deviceId: 'cam-1', label: 'Cam' }]))

type BastWindow = { solus?: unknown }

beforeEach(() => {
  vi.mocked(listRuns).mockReset()
  vi.mocked(listRuns).mockResolvedValue({ runs: [], next_cursor: null })
})

afterEach(() => {
  delete (window as BastWindow).solus
})

describe('useBenchAddSources: the part own cameras', () => {
  it("asks once per open with the given views' own uvc bindings, not again on a re-render", async () => {
    const here = vi.fn(() => Promise.resolve(BAST_ANSWER))
    const deps = { listCameras: bastList(), here }
    const { result, rerender } = renderHook(
      ({ open, views }) => useBenchAddSources('p', open, views, deps),
      { initialProps: { open: true, views: BAST_VIEWS } }
    )
    await waitFor(() => expect(result.current.cameraHere.answer).toEqual(BAST_ANSWER))
    expect(here).toHaveBeenCalledTimes(1)
    expect(here.mock.calls[0]).toEqual([['SN-A', 'port-3-2.1']])
    expect(result.current.cameraHere).toEqual({
      any: true,
      answer: BAST_ANSWER,
      bindings: ['SN-A', 'port-3-2.1']
    })
    rerender({ open: true, views: BAST_VIEWS.slice(0, 1) })
    expect(here).toHaveBeenCalledTimes(1)
    rerender({ open: false, views: BAST_VIEWS.slice(0, 1) })
    rerender({ open: true, views: BAST_VIEWS.slice(0, 1) })
    await waitFor(() => expect(here).toHaveBeenCalledTimes(2))
    expect(here.mock.calls[1]).toEqual([['SN-A']])
  })

  it('asks with an empty list when no view has a uvc binding', async () => {
    const here = vi.fn(() => Promise.resolve(BAST_ANSWER))
    const views = [bastView('b', ['usb:X'])]
    const { result } = renderHook(() =>
      useBenchAddSources('p', true, views, { listCameras: bastList(), here })
    )
    await waitFor(() => expect(result.current.cameraHere.answer).toEqual(BAST_ANSWER))
    expect(here.mock.calls).toEqual([[[]]])
    expect(result.current.cameraHere.bindings).toEqual([])
  })

  it('reads a rejected ask as unreadable and a malformed answer as unreadable', async () => {
    const here = vi.fn(() => Promise.reject(new Error('gone')))
    const { result } = renderHook(() =>
      useBenchAddSources('p', true, BAST_VIEWS, { listCameras: bastList(), here })
    )
    await waitFor(() =>
      expect(result.current.cameraHere.answer).toEqual({ ok: false, reason: 'unreadable' })
    )
    const bad = vi.fn(() =>
      Promise.resolve({ ok: true, cameras: 'x' } as unknown as CamerasHereAnswer)
    )
    const second = renderHook(() =>
      useBenchAddSources('p', true, BAST_VIEWS, { listCameras: bastList(), here: bad })
    )
    await waitFor(() =>
      expect(second.result.current.cameraHere.answer).toEqual({ ok: false, reason: 'unreadable' })
    )
  })
})

describe('useBenchAddSources: the bridge and the video-input check', () => {
  it('reads no bridge as unsupported, with no call', async () => {
    const list = bastList()
    const { result } = renderHook(() =>
      useBenchAddSources('p', true, BAST_VIEWS, { listCameras: list })
    )
    await waitFor(() =>
      expect(result.current.cameraHere.answer).toEqual({ ok: false, reason: 'unsupported' })
    )
    expect(result.current.cameraHere.any).toBe(true)
  })

  it('asks the bridge when there is one', async () => {
    const here = vi.fn(() => Promise.resolve(BAST_ANSWER))
    ;(window as BastWindow).solus = { bench: { cameras: { here } } }
    const { result } = renderHook(() =>
      useBenchAddSources('p', true, BAST_VIEWS, { listCameras: bastList() })
    )
    await waitFor(() => expect(result.current.cameraHere.answer).toEqual(BAST_ANSWER))
    expect(here).toHaveBeenCalledTimes(1)
  })

  it('reads any as P5: false with no video input, and closed reads nothing', async () => {
    const here = vi.fn(() => Promise.resolve(BAST_ANSWER))
    const empty = vi.fn(() => Promise.resolve([]))
    const { result, rerender } = renderHook(
      ({ open }) => useBenchAddSources('p', open, BAST_VIEWS, { listCameras: empty, here }),
      { initialProps: { open: false } }
    )
    expect(result.current.cameraHere).toEqual({ any: false, answer: null, bindings: [] })
    expect(here).not.toHaveBeenCalled()
    expect(empty).not.toHaveBeenCalled()
    rerender({ open: true })
    await waitFor(() => expect(result.current.cameraHere.answer).toEqual(BAST_ANSWER))
    await act(async () => {})
    expect(result.current.cameraHere.any).toBe(false)
    rerender({ open: false })
    expect(result.current.cameraHere).toEqual({ any: false, answer: null, bindings: [] })
  })
})
