// SOLUSDEV-330 P8-33: the Sync section's hook (spec 1.24; docs/wireflows/workspace.md "Sync
// section"). One read when the panel opens, again on a `graph.changed` frame, never polled; a node
// sync posts once and keeps its job; a policy write updates the section; a refusal is kept for
// the panel's slot. The client is mocked (the routes land with P8-29).
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import { useLiveRevisionStore } from '../../../store/liveRevisionStore'
import { findingsLiveKey } from '../useFindings'
import * as syncApi from './syncApi'
import type { SyncSectionData } from './syncApi'
import { useSyncSection } from './useSyncSection'

vi.mock('./syncApi', () => ({
  getSyncSection: vi.fn(),
  postNodeSync: vi.fn(),
  putSyncPolicy: vi.fn()
}))

const ENTITY = '00000000-0000-4000-8000-000000000001'
const SOURCE = '00000000-0000-4000-8000-000000000002'
const JOB = '00000000-0000-4000-8000-000000000005'

const section = (over: Partial<SyncSectionData> = {}): SyncSectionData => ({
  entity_id: ENTITY,
  source_id: SOURCE,
  source_name: 'Arm CAD',
  provider_label: 'CadHost',
  unit: { key: 'doc1', scope: 'document', label: 'Arm assembly' },
  synced_at: '2026-11-20T10:00:00Z',
  checked: false,
  commit: null,
  source_changed: null,
  sync_policy: 'tell_me',
  policy_default: true,
  cost: null,
  can_spend: true,
  owner_name: null,
  used_by: { twin: false, parts: [], more: 0 },
  review_id: null,
  ...over
})

const graphChanged = (projectId: string): void =>
  act(() => useLiveRevisionStore.getState().bump([findingsLiveKey(projectId)]))

beforeEach(() => {
  vi.mocked(syncApi.getSyncSection).mockResolvedValue(section())
})

afterEach(() => {
  vi.useRealTimers()
  vi.clearAllMocks()
})

describe('useSyncSection reads', () => {
  it('reads the section once when the panel opens', async () => {
    const { result } = renderHook(() => useSyncSection('p1', ENTITY))

    await waitFor(() => expect(result.current.section?.entity_id).toBe(ENTITY))
    expect(syncApi.getSyncSection).toHaveBeenCalledTimes(1)
    expect(syncApi.getSyncSection).toHaveBeenCalledWith('p1', ENTITY)
  })

  it('reads again on a graph.changed frame', async () => {
    const { result } = renderHook(() => useSyncSection('p1', ENTITY))
    await waitFor(() => expect(result.current.section).not.toBeNull())
    vi.mocked(syncApi.getSyncSection).mockResolvedValue(section({ checked: true }))

    graphChanged('p1')

    await waitFor(() => expect(result.current.section?.checked).toBe(true))
    expect(syncApi.getSyncSection).toHaveBeenCalledTimes(2)
  })

  it('is never polled', async () => {
    vi.useFakeTimers()
    renderHook(() => useSyncSection('p1', ENTITY))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30 * 60 * 1000)
    })

    expect(syncApi.getSyncSection).toHaveBeenCalledTimes(1)
  })

  it('reads nothing with no project', () => {
    const { result } = renderHook(() => useSyncSection(null, ENTITY))

    expect(result.current.section).toBeNull()
    expect(syncApi.getSyncSection).not.toHaveBeenCalled()
  })
})

describe('useSyncSection when a read fails', () => {
  it('draws no section when the read is refused (a node with no sync)', async () => {
    const { result } = renderHook(() => useSyncSection('p1', ENTITY))
    await waitFor(() => expect(result.current.section).not.toBeNull())
    vi.mocked(syncApi.getSyncSection).mockRejectedValue(new ApiError(404, 'not_found', 'Not found'))

    graphChanged('p1')

    await waitFor(() => expect(result.current.section).toBeNull())
    expect(syncApi.getSyncSection).toHaveBeenCalledTimes(2)
  })

  it.each([
    ['a 503', new ApiError(503, 'unavailable', 'Unavailable')],
    ['a network error', new Error('Failed to fetch')]
  ])('keeps the last section, not current, when a re-read fails with %s', async (_, error) => {
    const { result } = renderHook(() => useSyncSection('p1', ENTITY))
    await waitFor(() => expect(result.current.section).not.toBeNull())
    const first = result.current.section
    vi.mocked(syncApi.getSyncSection).mockRejectedValue(error)

    graphChanged('p1')

    await waitFor(() => expect(syncApi.getSyncSection).toHaveBeenCalledTimes(2))
    await act(async () => undefined)
    expect(result.current.section).toEqual(first)
    expect(result.current.current).toBe(false)
    vi.mocked(syncApi.getSyncSection).mockResolvedValue(section({ checked: true }))
    graphChanged('p1')
    await waitFor(() => expect(result.current.current).toBe(true))
    expect(result.current.section?.checked).toBe(true)
  })

  it('draws no section when the first read fails, as there is none to keep', async () => {
    vi.mocked(syncApi.getSyncSection).mockRejectedValue(new ApiError(503, 'unavailable', 'x'))
    const { result } = renderHook(() => useSyncSection('p1', ENTITY))

    await waitFor(() => expect(syncApi.getSyncSection).toHaveBeenCalled())
    await act(async () => undefined)
    expect(result.current.section).toBeNull()
  })

  it('drops the section of the node it no longer shows', async () => {
    const other = '00000000-0000-4000-8000-000000000009'
    const { result, rerender } = renderHook(({ id }) => useSyncSection('p1', id), {
      initialProps: { id: ENTITY }
    })
    await waitFor(() => expect(result.current.section).not.toBeNull())
    vi.mocked(syncApi.getSyncSection).mockReturnValue(new Promise(() => undefined))

    rerender({ id: other })

    expect(result.current.section).toBeNull()
  })
})

describe('useSyncSection writes', () => {
  it('posts a node sync once and keeps its job', async () => {
    vi.mocked(syncApi.postNodeSync).mockResolvedValue({
      job_id: JOB,
      unit_key: 'doc1',
      status: 'queued'
    })
    const { result } = renderHook(() => useSyncSection('p1', ENTITY))
    await waitFor(() => expect(result.current.section).not.toBeNull())

    act(() => {
      result.current.syncNode('unit')
      result.current.syncNode('unit')
    })

    await waitFor(() => expect(result.current.job?.status).toBe('queued'))
    act(() => result.current.syncNode('unit'))
    expect(syncApi.postNodeSync).toHaveBeenCalledTimes(1)
    expect(syncApi.postNodeSync).toHaveBeenCalledWith('p1', ENTITY, 'unit')
  })

  it('keeps a refusal message for the slot and allows another try', async () => {
    vi.mocked(syncApi.postNodeSync).mockRejectedValueOnce(
      new ApiError(403, 'not_connection_owner', "This source uses another person's account.")
    )
    const { result } = renderHook(() => useSyncSection('p1', ENTITY))
    await waitFor(() => expect(result.current.section).not.toBeNull())

    act(() => result.current.syncNode('source'))

    await waitFor(() =>
      expect(result.current.refusal).toBe("This source uses another person's account.")
    )
    expect(result.current.job).toBeNull()
    expect(result.current.busy).toBe(false)
  })

  it('a graph.changed re-read clears the job, so the node can sync again', async () => {
    vi.mocked(syncApi.postNodeSync).mockResolvedValue({
      job_id: JOB,
      unit_key: 'doc1',
      status: 'queued'
    })
    const { result } = renderHook(() => useSyncSection('p1', ENTITY))
    await waitFor(() => expect(result.current.section).not.toBeNull())
    act(() => result.current.syncNode('unit'))
    await waitFor(() => expect(result.current.job).not.toBeNull())

    graphChanged('p1')

    await waitFor(() => expect(result.current.job).toBeNull())
  })

  it('writes a policy and shows the answer', async () => {
    vi.mocked(syncApi.putSyncPolicy).mockResolvedValue({
      policy: 'nothing',
      policy_default: false
    })
    const { result } = renderHook(() => useSyncSection('p1', ENTITY))
    await waitFor(() => expect(result.current.section).not.toBeNull())

    act(() => result.current.setPolicy('nothing'))

    await waitFor(() => expect(result.current.section?.sync_policy).toBe('nothing'))
    expect(result.current.section?.policy_default).toBe(false)
    expect(syncApi.putSyncPolicy).toHaveBeenCalledWith('p1', SOURCE, 'doc1', 'nothing')
  })

  it('keeps the policy as it was when the write is refused', async () => {
    vi.mocked(syncApi.putSyncPolicy).mockRejectedValue(new ApiError(403, 'role', 'Not allowed.'))
    const { result } = renderHook(() => useSyncSection('p1', ENTITY))
    await waitFor(() => expect(result.current.section).not.toBeNull())

    act(() => result.current.setPolicy('automatic'))

    await waitFor(() => expect(result.current.refusal).toBe('Not allowed.'))
    expect(result.current.section?.sync_policy).toBe('tell_me')
  })
})
