// SOLUSDEV-330 P5b round 1, R1 ruling 2: the away watch gives a read up after
// SESSION_LIST_STALE_AFTER_MS, through the REAL typed client (only its fetch is stubbed). A
// given-up read counts as a failed read (it releases nothing) and frees the watch for its next
// tick, so one hung read never stops the watch for good.
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { workspaceSessionGeneration } from '../../graph/workspaceSession'
import { ACTIVE_SESSIONS_POLL_MS, SESSION_LIST_STALE_AFTER_MS } from '../useActiveBenchSessions'
import { useAwayRecordingWatch } from './awayRecordingWatch'
import { useCameraHostStore } from './cameraHostStore'

/** Each fetch the client sends: its signal, and a way to answer it. */
const awNet = vi.hoisted(() => ({
  sent: [] as { signal: AbortSignal | undefined; answer: (body: unknown) => void }[],
  /** When set, a request rejects once its signal aborts (as a real fetch does). */
  honourAbort: true
}))

vi.mock('../../../lib/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../lib/api/client')>()
  const fetchImpl = (_url: RequestInfo | URL, init?: RequestInit): Promise<Response> =>
    new Promise<Response>((resolve, reject) => {
      const signal = init?.signal ?? undefined
      const answer = (body: unknown): void =>
        resolve({
          status: 200,
          headers: new Headers(),
          text: async () => JSON.stringify({ data: body })
        } as unknown as Response)
      awNet.sent.push({ signal, answer })
      if (awNet.honourAbort) {
        signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
      }
    })
  return { ...actual, api: actual.createApiClient({ baseUrl: 'http://api.test', fetchImpl }) }
})

const AW_CAM = '00000000-0000-4000-8000-0000000000a1'
const AW_SESSION = '00000000-0000-4000-8000-000000000101'

function awKeep(): void {
  useCameraHostStore.setState({
    feed: {
      generation: workspaceSessionGeneration(),
      projectId: 'p1',
      email: 'a@example.test',
      parts: [],
      cameraSessions: new Map(),
      sessionsRead: true,
      recordingSessions: new Set(),
      benchRecording: false
    },
    onPage: false,
    kept: new Map([[AW_CAM, AW_SESSION]])
  })
}

const awKept = (): [string, string][] => [...useCameraHostStore.getState().kept.entries()]
const awTick = async (ms: number): Promise<void> => {
  await act(() => vi.advanceTimersByTimeAsync(ms))
}

beforeEach(() => {
  vi.useFakeTimers()
  awNet.sent = []
  awNet.honourAbort = true
  useWorkspaceStore.getState().reset()
  useCameraHostStore.getState().reset()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useAwayRecordingWatch through the real client: a hung read is given up', () => {
  it('aborts a hung read, releases nothing, and the next poll sends a new request', async () => {
    awKeep()
    renderHook(() => useAwayRecordingWatch())
    await awTick(SESSION_LIST_STALE_AFTER_MS - 1)
    expect(awNet.sent).toHaveLength(1)
    expect(awNet.sent[0].signal?.aborted).toBe(false)

    await awTick(1)
    expect(awNet.sent[0].signal?.aborted).toBe(true)
    expect(awKept()).toEqual([[AW_CAM, AW_SESSION]])

    await awTick(ACTIVE_SESSIONS_POLL_MS)
    expect(awNet.sent).toHaveLength(2)
    awNet.sent[1].answer([])
    await awTick(0)
    expect(awKept()).toEqual([])
  })

  it('is freed even when the request ignores its abort, and ignores that late answer', async () => {
    awNet.honourAbort = false
    awKeep()
    renderHook(() => useAwayRecordingWatch())
    await awTick(SESSION_LIST_STALE_AFTER_MS + ACTIVE_SESSIONS_POLL_MS)
    expect(awNet.sent).toHaveLength(2)

    awNet.sent[0].answer([])
    await awTick(0)
    expect(awKept()).toEqual([[AW_CAM, AW_SESSION]])
  })

  it('aborts the read in flight on unmount', async () => {
    awKeep()
    const { unmount } = renderHook(() => useAwayRecordingWatch())
    await awTick(0)

    unmount()
    expect(awNet.sent[0].signal?.aborted).toBe(true)
  })
})
