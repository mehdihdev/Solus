// SOLUSDEV-330 P5b round 1, R1 ruling 1 (spec 1.4, live-bench.md §3): a hung read of the
// session list is given up, through the REAL typed client (only its fetch is stubbed). The
// client shares one in-flight GET among callers that pass no signal, so without a signal per
// read "the next poll starts a new read" sent nothing while a read hung.
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchSession } from '../../lib/api/resources'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { useBenchSessionListStore } from './data/benchSessionListStore'
import {
  ACTIVE_SESSIONS_POLL_MS,
  SESSION_LIST_STALE_AFTER_MS,
  useBenchSessionRead,
  type BenchSessionRead
} from './useActiveBenchSessions'

/** Each fetch the client sends: its signal, and a way to answer it with a list. */
const hrNet = vi.hoisted(() => ({
  sent: [] as { signal: AbortSignal | undefined; answer: (ids: string[]) => void }[],
  /** When set, a request rejects once its signal aborts (as a real fetch does). */
  honourAbort: false
}))

vi.mock('../../lib/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/api/client')>()
  const fetchImpl = (_url: RequestInfo | URL, init?: RequestInit): Promise<Response> =>
    new Promise<Response>((resolve, reject) => {
      const signal = init?.signal ?? undefined
      const answer = (ids: string[]): void =>
        resolve({
          status: 200,
          headers: new Headers(),
          text: async () => JSON.stringify({ data: ids.map((id) => ({ id })) })
        } as unknown as Response)
      hrNet.sent.push({ signal, answer })
      if (hrNet.honourAbort) {
        signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
      }
    })
  return { ...actual, api: actual.createApiClient({ baseUrl: 'http://api.test', fetchImpl }) }
})

const HR_T0 = Date.parse('2026-11-22T10:00:00Z')
const hrListed = (id: string): BenchSession[] => [{ id } as BenchSession]
const hrTick = async (ms: number): Promise<void> => {
  await act(() => vi.advanceTimersByTimeAsync(ms))
}

/** Mounts the read and answers its first request with a good list at T0. */
async function hrAfterGoodRead(): Promise<RenderHookResult<BenchSessionRead, unknown>> {
  const view = renderHook(() => useBenchSessionRead('p1', true))
  await hrTick(0)
  hrNet.sent[0].answer(['good'])
  await hrTick(0)
  return view
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(HR_T0)
  hrNet.sent = []
  hrNet.honourAbort = false
  useWorkspaceStore.getState().reset()
  useWorkspaceStore.setState({ linked: true })
  useBenchSessionListStore.getState().drop()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useBenchSessionRead through the real client: a hung read is given up', () => {
  it('sends a second request at the next poll after a hung read, and its answer wins', async () => {
    const { result } = await hrAfterGoodRead()
    await hrTick(ACTIVE_SESSIONS_POLL_MS)
    expect(hrNet.sent).toHaveLength(2)

    // The read hung since +5 s: at +10 s the list is stale, the poll at +15 s reads again.
    await hrTick(SESSION_LIST_STALE_AFTER_MS)
    expect(hrNet.sent).toHaveLength(3)
    expect(hrNet.sent[1].signal?.aborted).toBe(true)
    expect(result.current).toMatchObject({ sessions: hrListed('good'), stale: true })

    hrNet.sent[2].answer(['fresh'])
    await hrTick(0)
    expect(result.current).toMatchObject({ sessions: hrListed('fresh'), stale: false })
  })

  it("ignores the superseded read's late answer", async () => {
    const { result } = await hrAfterGoodRead()
    await hrTick(ACTIVE_SESSIONS_POLL_MS + SESSION_LIST_STALE_AFTER_MS)
    hrNet.sent[2].answer(['fresh'])
    await hrTick(0)

    hrNet.sent[1].answer(['late'])
    await hrTick(0)
    expect(result.current.sessions).toEqual(hrListed('fresh'))
  })

  it('an aborted read is neither a failure nor an answer', async () => {
    hrNet.honourAbort = true
    const { result } = await hrAfterGoodRead()
    await hrTick(ACTIVE_SESSIONS_POLL_MS + SESSION_LIST_STALE_AFTER_MS)

    expect(hrNet.sent[1].signal?.aborted).toBe(true)
    expect(result.current).toEqual({
      sessions: hrListed('good'),
      readAt: HR_T0,
      failed: false,
      stale: true,
      readHere: true
    })
  })

  it('aborts the read in flight on unmount', async () => {
    const { unmount } = await hrAfterGoodRead()
    await hrTick(ACTIVE_SESSIONS_POLL_MS)
    expect(hrNet.sent[1].signal?.aborted).toBe(false)

    unmount()
    expect(hrNet.sent[1].signal?.aborted).toBe(true)
  })
})
