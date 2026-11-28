// SOLUSDEV-330 P2-16: what the add menu reads (live-bench.md §7). The part views come from the
// screen's one read; runs are read once per open; headlines come from the shell's device rows.
import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../../lib/api/client'
import type { DetectedDeviceOut } from '../../../lib/api/hardware'
import { useDeviceStore } from '../../hardware/deviceStore'
import type { PartView } from '../benchScreen.types'
import { listCameras, type LocalCamera, type MediaDevicesLike } from '../media/cameraSource'
import { listRuns, type RunSummary } from '../runs/runsApi'
import { useBenchAddSources } from './useBenchAddSources'

vi.mock('../runs/runsApi', () => ({ listRuns: vi.fn() }))
vi.mock('../../../lib/api/client', () => ({ api: { request: vi.fn() } }))

const run = (id: string): RunSummary => ({
  id,
  robot_id: null,
  session_id: null,
  name: id,
  origin: 'live',
  status: 'completed',
  started_at: '2026-11-18T10:00:00Z',
  ended_at: '2026-11-18T10:05:00Z',
  packet_count: 1,
  drop_count: 0,
  artifact_id: null
})

const device = (ref: string, headline?: string): DetectedDeviceOut => ({
  transport: 'usb_serial',
  device_ref: ref,
  identity: null,
  level: 'board',
  board: null,
  board_class: null,
  mcu_known: false,
  confidence: 1,
  evidence: [],
  ambiguous: false,
  last_seen_path: null,
  ...(headline === undefined ? {} : { headline })
})

const views = [{ entity_id: 'elbow' } as PartView]

beforeEach(() => {
  vi.mocked(listRuns).mockReset()
  vi.mocked(api.request).mockReset()
  useDeviceStore.getState().reset()
})

describe('useBenchAddSources', () => {
  it('passes the part views it is given through, untouched', () => {
    vi.mocked(listRuns).mockResolvedValue({ runs: [], next_cursor: null })
    const { result } = renderHook(() => useBenchAddSources('p', false, views))
    expect(result.current.views).toBe(views)
  })

  it('reads nothing while closed', () => {
    renderHook(() => useBenchAddSources('p', false, views))
    expect(listRuns).not.toHaveBeenCalled()
    expect(api.request).not.toHaveBeenCalled()
  })

  it('reads only the first page of runs, once per open', async () => {
    vi.mocked(listRuns).mockResolvedValue({ runs: [run('a')], next_cursor: 'more' })
    const { result, rerender } = renderHook(({ open }) => useBenchAddSources('p', open, views), {
      initialProps: { open: true }
    })
    await waitFor(() => expect(result.current.runsStatus).toBe('ready'))
    expect(result.current.runs.map((r) => r.id)).toEqual(['a'])
    expect(listRuns).toHaveBeenCalledTimes(1)
    expect(vi.mocked(listRuns).mock.calls[0].slice(0, 2)).toEqual(['p', undefined])
    rerender({ open: true })
    expect(listRuns).toHaveBeenCalledTimes(1)
    rerender({ open: false })
    rerender({ open: true })
    await waitFor(() => expect(listRuns).toHaveBeenCalledTimes(2))
  })

  it('makes no read of entities, hardware parts or machines', async () => {
    vi.mocked(listRuns).mockResolvedValue({ runs: [], next_cursor: null })
    const { result } = renderHook(() => useBenchAddSources('p', true, views))
    await waitFor(() => expect(result.current.runsStatus).toBe('ready'))
    expect(api.request).not.toHaveBeenCalled()
  })

  it('reports a failed runs read', async () => {
    vi.mocked(listRuns).mockRejectedValue(new Error('down'))
    const { result } = renderHook(() => useBenchAddSources('p', true, views))
    await waitFor(() => expect(result.current.runsStatus).toBe('failed'))
    expect(result.current.runs).toEqual([])
  })

  it('reads no runs with no project', () => {
    const { result } = renderHook(() => useBenchAddSources(null, true, views))
    expect(listRuns).not.toHaveBeenCalled()
    expect(result.current.runsStatus).toBe('idle')
  })

  it('takes headlines from the shell device rows of this project only', () => {
    act(() => {
      useDeviceStore
        .getState()
        .setDevices('p', [device('usb_serial:A', 'USB adapter'), device('usb_serial:B')])
    })
    const { result, rerender } = renderHook(
      ({ project }) => useBenchAddSources(project, false, views),
      {
        initialProps: { project: 'p' as string | null }
      }
    )
    expect(result.current.headlines.get('usb_serial:A')).toBe('USB adapter')
    expect(result.current.headlines.has('usb_serial:B')).toBe(false)
    rerender({ project: 'other' })
    expect(result.current.headlines.size).toBe(0)
  })
})

// SOLUSDEV-330 P5-14 (live-bench.md §7): a camera part's row reads this computer's video inputs,
// asked once each time the menu opens.
describe('useBenchAddSources: the cameras on this computer', () => {
  const CAMERA: LocalCamera = { deviceId: 'cam-1', label: 'USB camera' }
  const media = (enumerate: MediaDevicesLike['enumerateDevices']): MediaDevicesLike => ({
    enumerateDevices: enumerate,
    getUserMedia: () => Promise.reject(new Error('not asked'))
  })

  beforeEach(() => {
    vi.mocked(listRuns).mockResolvedValue({ runs: [], next_cursor: null })
  })

  it('asks once when the menu opens, not again on a re-render, and again on a reopen', async () => {
    const list = vi.fn(() => Promise.resolve([CAMERA]))
    const { result, rerender } = renderHook(
      ({ open }) => useBenchAddSources('p', open, views, { listCameras: list }),
      { initialProps: { open: false } }
    )
    expect(list).not.toHaveBeenCalled()
    expect(result.current.cameraHere.any).toBe(false)
    rerender({ open: true })
    await waitFor(() => expect(result.current.cameraHere.any).toBe(true))
    rerender({ open: true })
    expect(list).toHaveBeenCalledTimes(1)
    rerender({ open: false })
    expect(result.current.cameraHere.any).toBe(false)
    rerender({ open: true })
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2))
  })

  it('reads no camera when this computer lists no video input', async () => {
    const list = vi.fn(() =>
      listCameras(
        media(() => Promise.resolve([{ deviceId: 'mic', kind: 'audioinput', label: '' }]))
      )
    )
    const { result } = renderHook(() => useBenchAddSources('p', true, views, { listCameras: list }))
    await waitFor(() => expect(list).toHaveBeenCalledTimes(1))
    await act(async () => {})
    expect(result.current.cameraHere.any).toBe(false)
  })

  it('reads a refused enumerateDevices as no camera', async () => {
    const list = vi.fn(() => listCameras(media(() => Promise.reject(new Error('denied')))))
    const { result } = renderHook(() => useBenchAddSources('p', true, views, { listCameras: list }))
    await waitFor(() => expect(list).toHaveBeenCalledTimes(1))
    await act(async () => {})
    expect(result.current.cameraHere.any).toBe(false)
  })
})
