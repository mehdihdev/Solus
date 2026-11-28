// SOLUSDEV-330 P5b round 2, R5 ruling 2: off the page, the away watch's good reads refresh the
// bench's kept session list, so a return after a recording that was followed off the page starts
// from the newest list. Its refusals for good (401, 403, 404) drop it; a failure that can pass
// leaves it as it was.
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import * as resources from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { workspaceSessionGeneration } from '../../graph/workspaceSession'
import { keptBenchList, useBenchSessionListStore } from '../data/benchSessionListStore'
import { useBenchSessionRead } from '../useActiveBenchSessions'
import { useAwayRecordingWatch } from './awayRecordingWatch'
import { useCameraHostStore } from './cameraHostStore'

vi.mock('../../../lib/api/resources', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../lib/api/resources')>()
  return { ...actual, listBenchSessions: vi.fn() }
})
const awklBenchRead = vi.mocked(resources.listBenchSessions)

const AWKL_T0 = Date.parse('2026-11-22T10:00:00Z')
const AWKL_EMAIL = 'a@example.test'
const AWKL_CAM = '00000000-0000-4000-8000-0000000000a1'
const AWKL_SESSION = '00000000-0000-4000-8000-000000000101'
const AWKL_RECORDING = { run_id: '00000000-0000-4000-8000-000000000900', started_at: '' }

const awklSession = (
  id: string,
  extra: Partial<resources.BenchSession> = {}
): resources.BenchSession =>
  ({ id, status: 'active', recording: AWKL_RECORDING, ...extra }) as resources.BenchSession
const awklScope = (): Parameters<typeof keptBenchList>[0] => ({
  generation: workspaceSessionGeneration(),
  projectId: 'p1',
  email: AWKL_EMAIL
})

/** Off the page with the camera kept, and the bench's list kept from its visit at T0. */
function awklLeft(): void {
  useCameraHostStore.setState({
    feed: {
      generation: workspaceSessionGeneration(),
      projectId: 'p1',
      email: AWKL_EMAIL,
      parts: [],
      cameraSessions: new Map(),
      sessionsRead: true,
      recordingSessions: new Set(),
      benchRecording: false
    },
    onPage: false,
    kept: new Map([[AWKL_CAM, AWKL_SESSION]])
  })
  useBenchSessionListStore.getState().keep(awklScope(), [awklSession(AWKL_SESSION)], AWKL_T0)
}

const awklWatch = async (read: ReturnType<typeof vi.fn>): Promise<void> => {
  renderHook(() => useAwayRecordingWatch(read as never))
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers()
  vi.setSystemTime(AWKL_T0)
  useWorkspaceStore.getState().reset()
  useWorkspaceStore.setState({ linked: true })
  useAuthStore.setState({ status: 'authenticated', user: { email: AWKL_EMAIL } })
  useCameraHostStore.getState().reset()
  useBenchSessionListStore.getState().drop()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useAwayRecordingWatch: the kept session list', () => {
  it('a good away read becomes the kept list, and a return shows it with its own time', async () => {
    awklLeft()
    vi.setSystemTime(AWKL_T0 + 30_000)
    const newer = [awklSession(AWKL_SESSION), awklSession('other')]
    await awklWatch(vi.fn().mockResolvedValue(newer))

    expect(keptBenchList(awklScope())).toMatchObject({ sessions: newer, readAt: AWKL_T0 + 30_000 })

    awklBenchRead.mockRejectedValue(new TypeError('Failed to fetch'))
    const bench = renderHook(() => useBenchSessionRead('p1', true))
    expect(bench.result.current).toMatchObject({ sessions: newer, readAt: AWKL_T0 + 30_000 })
  })

  it('lists an ended session only if the kept list showed it', async () => {
    awklLeft()
    const ended = { status: 'ended' as const, recording: null }
    await awklWatch(
      vi.fn().mockResolvedValue([awklSession(AWKL_SESSION, ended), awklSession('gone', ended)])
    )

    expect(keptBenchList(awklScope())?.sessions).toEqual([awklSession(AWKL_SESSION, ended)])
  })

  it.each([401, 403, 404])('a %s drops it', async (status) => {
    awklLeft()
    await awklWatch(vi.fn().mockRejectedValue(new ApiError(status, 'refused', 'no')))

    expect(useBenchSessionListStore.getState().kept).toBeNull()
  })

  it.each([
    ['a network error', new TypeError('Failed to fetch')],
    ['a 503', new ApiError(503, 'unavailable', 'down')]
  ])('%s leaves it as it was', async (_name, error) => {
    awklLeft()
    await awklWatch(vi.fn().mockRejectedValue(error))

    expect(keptBenchList(awklScope())).toMatchObject({
      sessions: [awklSession(AWKL_SESSION)],
      readAt: AWKL_T0
    })
  })
})
