// SOLUSDEV-330 P8-34: the canvas badge feeder (spec 1.22 "sync-marks"; docs/wireflows/workspace.md
// "The canvas badge feeder"). One read of the marks when the Workspace opens, again on a
// `graph.changed` frame, never polled. The client is mocked (the route lands with P8-29).
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useLiveRevisionStore } from '../../../store/liveRevisionStore'
import { findingsLiveKey } from '../useFindings'
import * as syncApi from './syncApi'
import type { SyncMarks, SyncPolicy } from './syncApi'
import { useSyncMarks } from './useSyncMarks'

vi.mock('./syncApi', () => ({ getSyncMarks: vi.fn() }))

const SOURCE = '00000000-0000-4000-8000-000000000002'
const NODE = '00000000-0000-4000-8000-000000000011'
const OTHER = '00000000-0000-4000-8000-000000000012'
const AT = '2026-11-20T10:00:00Z'

const marks = (ids: string[], policy: SyncPolicy = 'tell_me'): SyncMarks => ({
  units: [{ source_id: SOURCE, unit_key: 'doc1', at: AT, via: 'webhook', policy }],
  entity_ids: ids,
  more: false
})

const graphChanged = (projectId: string): void =>
  act(() => useLiveRevisionStore.getState().bump([findingsLiveKey(projectId)]))

beforeEach(() => {
  vi.mocked(syncApi.getSyncMarks).mockResolvedValue(marks([NODE]))
})

afterEach(() => {
  vi.useRealTimers()
  vi.clearAllMocks()
})

describe('useSyncMarks', () => {
  it('reads the marks once when the Workspace opens', async () => {
    const { result } = renderHook(() => useSyncMarks('p1'))

    await waitFor(() => expect(result.current.has(NODE)).toBe(true))
    expect(syncApi.getSyncMarks).toHaveBeenCalledTimes(1)
    expect(syncApi.getSyncMarks).toHaveBeenCalledWith('p1')
  })

  it('reads again on a graph.changed frame', async () => {
    const { result } = renderHook(() => useSyncMarks('p1'))
    await waitFor(() => expect(result.current.has(NODE)).toBe(true))
    vi.mocked(syncApi.getSyncMarks).mockResolvedValue(marks([OTHER]))

    graphChanged('p1')

    await waitFor(() => expect(result.current.has(OTHER)).toBe(true))
    expect(result.current.has(NODE)).toBe(false)
    expect(syncApi.getSyncMarks).toHaveBeenCalledTimes(2)
  })

  it('is never polled', async () => {
    vi.useFakeTimers()
    renderHook(() => useSyncMarks('p1'))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30 * 60 * 1000)
    })

    expect(syncApi.getSyncMarks).toHaveBeenCalledTimes(1)
  })

  it('reads nothing with no project', () => {
    const { result } = renderHook(() => useSyncMarks(null))

    expect(result.current.size).toBe(0)
    expect(syncApi.getSyncMarks).not.toHaveBeenCalled()
  })
})

describe('useSyncMarks answers', () => {
  it('marks nothing for a `nothing` unit', async () => {
    vi.mocked(syncApi.getSyncMarks).mockResolvedValue(marks([NODE], 'nothing'))
    const { result } = renderHook(() => useSyncMarks('p1'))

    await waitFor(() => expect(syncApi.getSyncMarks).toHaveBeenCalled())
    await act(async () => undefined)
    expect(result.current.size).toBe(0)
  })

  it('keeps the last good marks when a re-read is refused', async () => {
    const { result } = renderHook(() => useSyncMarks('p1'))
    await waitFor(() => expect(result.current.has(NODE)).toBe(true))
    vi.mocked(syncApi.getSyncMarks).mockRejectedValue(new Error('Invalid sync marks'))

    graphChanged('p1')

    await waitFor(() => expect(syncApi.getSyncMarks).toHaveBeenCalledTimes(2))
    await act(async () => undefined)
    expect(result.current.has(NODE)).toBe(true)
  })

  it('answers the same set when a re-read changes nothing (no card re-renders)', async () => {
    const { result } = renderHook(() => useSyncMarks('p1'))
    await waitFor(() => expect(result.current.has(NODE)).toBe(true))
    const first = result.current

    graphChanged('p1')

    await waitFor(() => expect(syncApi.getSyncMarks).toHaveBeenCalledTimes(2))
    await act(async () => undefined)
    expect(result.current).toBe(first)
  })

  it("drops another project's marks", async () => {
    const { result, rerender } = renderHook(({ id }) => useSyncMarks(id), {
      initialProps: { id: 'p1' as string | null }
    })
    await waitFor(() => expect(result.current.has(NODE)).toBe(true))
    vi.mocked(syncApi.getSyncMarks).mockReturnValue(new Promise(() => undefined))

    rerender({ id: 'p2' })

    expect(result.current.size).toBe(0)
    expect(syncApi.getSyncMarks).toHaveBeenLastCalledWith('p2')
  })
})
