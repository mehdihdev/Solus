// SOLUSDEV-72 — active-session poll behind the Bench screen's device-keyed
// view. Same honesty contract as useBridgeStatus: gated, projectId-keyed,
// null when unknown — never stale or fabricated.
import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { renderHook, act, type RenderHookResult } from '@testing-library/react'
import {
  useActiveBenchSessions,
  useBenchSessionRead,
  ACTIVE_SESSIONS_POLL_MS,
  SESSION_LIST_STALE_AFTER_MS,
  type BenchSessionRead
} from './useActiveBenchSessions'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { useAuthStore } from '../../store/authStore'
import * as resources from '../../lib/api/resources'
import { ApiError } from '../../lib/api/envelope.types'
import { useBenchSessionListStore } from './data/benchSessionListStore'

vi.mock('../../lib/api/resources', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/api/resources')>()
  return { ...actual, listBenchSessions: vi.fn() }
})

const mockedSessions = vi.mocked(resources.listBenchSessions)

beforeEach(() => {
  vi.clearAllMocks()
  useWorkspaceStore.getState().reset()
  // The bench's kept list outlives a mount (round 2, R5): each case starts with none.
  useBenchSessionListStore.getState().drop()
  mockedSessions.mockResolvedValue([])
})

describe('useActiveBenchSessions', () => {
  it('never fetches while gated or disabled', () => {
    vi.useFakeTimers()
    try {
      const gated = renderHook(() => useActiveBenchSessions('p1', true))
      gated.unmount()
      useWorkspaceStore.setState({ linked: true })
      renderHook(() => useActiveBenchSessions('p1', false))
      vi.advanceTimersByTime(ACTIVE_SESSIONS_POLL_MS * 2)
      expect(mockedSessions).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('polls active sessions and returns them', async () => {
    vi.useFakeTimers()
    try {
      useWorkspaceStore.setState({ linked: true })
      const { result } = renderHook(() => useActiveBenchSessions('p1', true))
      expect(mockedSessions).toHaveBeenCalledWith('p1', { signal: expect.any(AbortSignal) })
      await act(() => vi.advanceTimersByTimeAsync(ACTIVE_SESSIONS_POLL_MS))
      expect(mockedSessions).toHaveBeenCalledTimes(2)
      expect(result.current).toEqual([])
    } finally {
      vi.useRealTimers()
    }
  })

  it('degrades to null (unknown) when the API is unreachable', async () => {
    vi.useFakeTimers()
    try {
      useWorkspaceStore.setState({ linked: true })
      mockedSessions.mockRejectedValue(new Error('unreachable'))
      const { result } = renderHook(() => useActiveBenchSessions('p1', true))
      await act(() => vi.advanceTimersByTimeAsync(0))
      expect(result.current).toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })
})

it('discards a previous account response after switching accounts within one project', async () => {
  useWorkspaceStore.setState({ linked: true })
  useAuthStore.setState({ user: { email: 'first@example.test' }, status: 'authenticated' })
  let first!: (value: resources.BenchSession[]) => void
  mockedSessions.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        first = resolve
      })
  )
  const { result } = renderHook(() => useActiveBenchSessions('p1', true))
  await act(async () => {
    useAuthStore.setState({ user: { email: 'second@example.test' } })
  })
  await act(async () => {
    first([{ id: 'old-account' } as resources.BenchSession])
  })
  expect(result.current).toEqual([])
})

// P5B-05 rewrote this case: a read slower than one poll is still waited for, but only up to
// SESSION_LIST_STALE_AFTER_MS (a read hung past that is the stale case below).
it('accepts a slow response without starting overlapping polls', async () => {
  vi.useFakeTimers()
  try {
    useWorkspaceStore.setState({ linked: true })
    let first!: (value: resources.BenchSession[]) => void
    mockedSessions.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          first = resolve
        })
    )
    const { result } = renderHook(() => useActiveBenchSessions('p1', true))
    await act(() => vi.advanceTimersByTimeAsync(SESSION_LIST_STALE_AFTER_MS - 1))
    expect(mockedSessions).toHaveBeenCalledTimes(1)
    await act(async () => {
      first([{ id: 'old-request' } as resources.BenchSession])
    })
    expect(result.current).toEqual([{ id: 'old-request' }])
  } finally {
    vi.useRealTimers()
  }
})

it.each(['account', 'project'])('discards a batched %s A→B→A response', async (boundary) => {
  useWorkspaceStore.setState({ linked: true, project: { id: 'p1', name: 'A' } })
  useAuthStore.setState({ user: { email: 'a@example.test' }, status: 'authenticated' })
  let finish!: (value: resources.BenchSession[]) => void
  mockedSessions.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finish = resolve
      })
  )
  const { result } = renderHook(() => useActiveBenchSessions('p1', true))
  await act(async () => {
    if (boundary === 'account') {
      useAuthStore.setState({ user: { email: 'b@example.test' } })
      useAuthStore.setState({ user: { email: 'a@example.test' } })
    } else {
      useWorkspaceStore.setState({ project: { id: 'p2', name: 'B' } })
      useWorkspaceStore.setState({ project: { id: 'p1', name: 'A' } })
    }
    finish([{ id: 'expired' } as resources.BenchSession])
  })
  expect(result.current).toEqual([])
})

// SOLUSDEV-330 P5B-05 (spec 1.4, decision 35): the bench's read keeps its last good list
// through a failure that can pass, marked stale, until the next good read.
const T0 = Date.parse('2026-11-22T10:00:00Z')
const listed = (id: string): resources.BenchSession[] => [{ id } as resources.BenchSession]
type ReadProps = { projectId: string; enabled: boolean }
const mountRead = (): RenderHookResult<BenchSessionRead, ReadProps> =>
  renderHook((props: ReadProps) => useBenchSessionRead(props.projectId, props.enabled), {
    initialProps: { projectId: 'p1', enabled: true } as ReadProps
  })
/** The next read hangs until the returned function answers it. */
const pendingRead = (): ((value: resources.BenchSession[]) => void) => {
  let finish!: (value: resources.BenchSession[]) => void
  mockedSessions.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finish = resolve
      })
  )
  return (value) => finish(value)
}
/** A first good read at T0, then whatever the test queues next. */
const afterGoodRead = async (): Promise<ReturnType<typeof mountRead>> => {
  mockedSessions.mockResolvedValueOnce(listed('good'))
  const view = mountRead()
  await act(() => vi.advanceTimersByTimeAsync(0))
  return view
}
const onFakeClock = (): void => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(T0)
    useWorkspaceStore.setState({ linked: true })
  })
  afterEach(() => {
    vi.useRealTimers()
  })
}

describe('useBenchSessionRead: the last good list, marked stale', () => {
  onFakeClock()

  it('answers the list fresh after a good read', async () => {
    const { result } = await afterGoodRead()

    expect(result.current).toEqual({
      sessions: listed('good'),
      readAt: T0,
      failed: false,
      stale: false,
      readHere: true
    })
  })

  it('keeps the same list through a network failure: failed and stale, readAt unchanged', async () => {
    const { result } = await afterGoodRead()
    const kept = result.current.sessions
    mockedSessions.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    await act(() => vi.advanceTimersByTimeAsync(ACTIVE_SESSIONS_POLL_MS))

    expect(result.current.sessions).toBe(kept)
    expect(result.current).toMatchObject({ readAt: T0, failed: true, stale: true })
  })

  it('keeps the list through a 5xx, and the next good read answers fresh again', async () => {
    const { result } = await afterGoodRead()
    mockedSessions.mockRejectedValueOnce(new ApiError(503, 'unavailable', 'down'))
    await act(() => vi.advanceTimersByTimeAsync(ACTIVE_SESSIONS_POLL_MS))
    expect(result.current).toMatchObject({ sessions: listed('good'), stale: true })

    mockedSessions.mockResolvedValueOnce(listed('newer'))
    await act(() => vi.advanceTimersByTimeAsync(ACTIVE_SESSIONS_POLL_MS))
    expect(result.current).toEqual({
      sessions: listed('newer'),
      readAt: T0 + 2 * ACTIVE_SESSIONS_POLL_MS,
      failed: false,
      stale: false,
      readHere: true
    })
  })
})

describe('useBenchSessionRead: what drops the list, and a hung read', () => {
  onFakeClock()

  it.each([401, 403, 404])('drops the list on a %s: nothing is shown as stale', async (status) => {
    const { result } = await afterGoodRead()
    mockedSessions.mockRejectedValueOnce(new ApiError(status, 'refused', 'no'))
    await act(() => vi.advanceTimersByTimeAsync(ACTIVE_SESSIONS_POLL_MS))

    expect(result.current).toMatchObject({ sessions: null, readAt: null, stale: false })
  })

  it('answers nothing stale when the first read fails', async () => {
    mockedSessions.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    const { result } = mountRead()
    await act(() => vi.advanceTimersByTimeAsync(0))

    expect(result.current).toMatchObject({ sessions: null, readAt: null, stale: false })
  })

  it('starts with nothing after the read is switched off and on again', async () => {
    const { result, rerender } = await afterGoodRead()
    mockedSessions.mockRejectedValue(new TypeError('Failed to fetch'))
    rerender({ projectId: 'p1', enabled: false })
    expect(result.current).toEqual({
      sessions: null,
      readAt: null,
      failed: false,
      stale: false,
      readHere: false
    })

    rerender({ projectId: 'p1', enabled: true })
    await act(() => vi.advanceTimersByTimeAsync(0))
    expect(result.current).toMatchObject({ sessions: null, readAt: null, stale: false })
  })

  it('drops the list on a change of the workspace project and on another account', async () => {
    const { result, rerender } = await afterGoodRead()
    mockedSessions.mockRejectedValue(new TypeError('Failed to fetch'))
    const toProject = (id: string): void => {
      act(() => useWorkspaceStore.setState({ project: { id, name: id } }))
      rerender({ projectId: id, enabled: true })
    }
    toProject('p2')
    await act(() => vi.advanceTimersByTimeAsync(0))
    expect(result.current).toMatchObject({ sessions: null, readAt: null, stale: false })

    toProject('p1')
    await act(() => vi.advanceTimersByTimeAsync(0))
    expect(result.current.sessions).toBeNull()
    mockedSessions.mockResolvedValueOnce(listed('good'))
    await act(() => vi.advanceTimersByTimeAsync(ACTIVE_SESSIONS_POLL_MS))
    expect(result.current.sessions).toEqual(listed('good'))
    await act(async () => {
      useAuthStore.setState({ user: { email: 'other@example.test' }, status: 'authenticated' })
    })
    expect(result.current).toMatchObject({ sessions: null, readAt: null, stale: false })
  })

  it('marks a hung read stale, and the next poll starts a read whose answer wins', async () => {
    const { result } = await afterGoodRead()
    const hung = pendingRead()
    await act(() => vi.advanceTimersByTimeAsync(ACTIVE_SESSIONS_POLL_MS))
    await act(() => vi.advanceTimersByTimeAsync(4_000))
    expect(result.current).toMatchObject({ sessions: listed('good'), stale: false })

    await act(() => vi.advanceTimersByTimeAsync(SESSION_LIST_STALE_AFTER_MS - 9_000 + 1))
    expect(result.current).toMatchObject({ sessions: listed('good'), failed: false, stale: true })
    expect(mockedSessions).toHaveBeenCalledTimes(2)

    // The read hung since +5 s: the poll at +15 s no longer waits for it.
    mockedSessions.mockResolvedValueOnce(listed('fresh'))
    await act(() => vi.advanceTimersByTimeAsync(ACTIVE_SESSIONS_POLL_MS))
    expect(mockedSessions).toHaveBeenCalledTimes(3)
    expect(result.current).toMatchObject({ sessions: listed('fresh'), stale: false })

    await act(async () => hung(listed('late')))
    expect(result.current.sessions).toEqual(listed('fresh'))
  })
})

describe('useActiveBenchSessions: the widget keeps nothing', () => {
  onFakeClock()

  it('leaves the widget read null on any failure after a good read', async () => {
    mockedSessions.mockResolvedValueOnce(listed('good'))
    const { result } = renderHook(() => useActiveBenchSessions('p1', true))
    await act(() => vi.advanceTimersByTimeAsync(0))
    expect(result.current).toEqual(listed('good'))

    mockedSessions.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    await act(() => vi.advanceTimersByTimeAsync(ACTIVE_SESSIONS_POLL_MS))
    expect(result.current).toBeNull()
  })
})
