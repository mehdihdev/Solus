// SOLUSDEV-330 P5B-07 (spec 1.5, decision 32; ruling 2): off the page, one read of the session
// list every poll while a camera is kept. An answer that no longer shows a kept camera's session
// active and recording releases that session's cameras; a failed read releases nothing.
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { ApiError } from '../../../lib/api/envelope.types'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { workspaceSessionGeneration } from '../../graph/workspaceSession'
import { ACTIVE_SESSIONS_POLL_MS, SESSION_LIST_STALE_AFTER_MS } from '../useActiveBenchSessions'
import { stoppedParts, useAwayRecordingWatch } from './awayRecordingWatch'
import { useCameraHostStore, type CameraHostFeed } from './cameraHostStore'

const CAM_A = '00000000-0000-4000-8000-0000000000a1'
const CAM_B = '00000000-0000-4000-8000-0000000000b2'
const CAM_C = '00000000-0000-4000-8000-0000000000c3'
const SESSION_1 = '00000000-0000-4000-8000-000000000101'
const SESSION_2 = '00000000-0000-4000-8000-000000000102'
const RECORDING = {
  run_id: '00000000-0000-4000-8000-000000000900',
  started_at: '2026-11-22T10:00:00Z'
}

const arwSession = (id: string, extra: Partial<BenchSession> = {}): BenchSession => ({
  id,
  mode: 'real',
  provider: 'local_media',
  status: 'active',
  link: 'streaming',
  label: 'cam',
  created_at: '2026-11-22T09:00:00Z',
  ended_at: null,
  device: null,
  device_ids: [],
  counts: { ingested: 0, unresolved: 0 },
  last_summary: null,
  mine: true,
  recording: RECORDING,
  ...extra
})

const arwFeed = (): CameraHostFeed => ({
  generation: workspaceSessionGeneration(),
  projectId: 'p1',
  email: 'a@example.test',
  parts: [],
  cameraSessions: new Map(),
  sessionsRead: true,
  recordingSessions: new Set(),
  benchRecording: false
})

/** Off the page with these cameras kept (part id to its session). */
function arwKeep(kept: [string, string][]): void {
  useCameraHostStore.setState({ feed: arwFeed(), onPage: false, kept: new Map(kept) })
}

const arwKept = (): [string, string][] => [...useCameraHostStore.getState().kept.entries()]

const TWO_SESSIONS: [string, string][] = [
  [CAM_A, SESSION_1],
  [CAM_B, SESSION_1],
  [CAM_C, SESSION_2]
]

function arwRender(read: ReturnType<typeof vi.fn>): void {
  renderHook(() => useAwayRecordingWatch(read as never))
}

const arwFlush = async (ms = 0): Promise<void> => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}

beforeEach(() => {
  vi.useFakeTimers()
  useWorkspaceStore.getState().reset()
  useCameraHostStore.getState().reset()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useAwayRecordingWatch', () => {
  it('with cameras kept, reads the list at once and then every poll', async () => {
    arwKeep(TWO_SESSIONS)
    const read = vi.fn().mockResolvedValue([arwSession(SESSION_1), arwSession(SESSION_2)])

    arwRender(read)
    await arwFlush()
    expect(read).toHaveBeenCalledTimes(1)
    expect(read).toHaveBeenCalledWith('p1', { signal: expect.any(AbortSignal) })
    await arwFlush(ACTIVE_SESSIONS_POLL_MS)
    expect(read).toHaveBeenCalledTimes(2)
    await arwFlush(ACTIVE_SESSIONS_POLL_MS)
    expect(read).toHaveBeenCalledTimes(3)
    expect(arwKept()).toEqual(TWO_SESSIONS)
  })

  it.each([
    ['without the session', [arwSession(SESSION_2)]],
    [
      'with the session ended',
      [
        arwSession(SESSION_1, { status: 'ended', ended_at: '2026-11-22T10:05:00Z' }),
        arwSession(SESSION_2)
      ]
    ],
    [
      'with the session not recording',
      [arwSession(SESSION_1, { recording: null }), arwSession(SESSION_2)]
    ],
    [
      'with the recording key absent',
      [arwSession(SESSION_1, { recording: undefined }), arwSession(SESSION_2)]
    ]
  ])("an answer %s releases that session's cameras and no others", async (_name, answer) => {
    arwKeep(TWO_SESSIONS)
    const read = vi.fn().mockResolvedValue(answer)

    arwRender(read)
    await arwFlush()

    expect(arwKept()).toEqual([[CAM_C, SESSION_2]])
  })

  it('a session still recording keeps its cameras (an overview-only recording included)', async () => {
    arwKeep(TWO_SESSIONS)
    const read = vi.fn().mockResolvedValue([arwSession(SESSION_1), arwSession(SESSION_2)])

    arwRender(read)
    await arwFlush()

    expect(arwKept()).toEqual(TWO_SESSIONS)
  })

  it.each([
    ['a network error', new Error('unreachable')],
    ['a 503', new ApiError(503, 'unavailable', 'unavailable')],
    // Round 1, R2 ruling 2(c): a 401, 403 or 404 releases every kept camera (the releases test).
    ['a 429', new ApiError(429, 'rate_limited', 'rate limited')],
    ['a 408', new ApiError(408, 'timeout', 'timed out')]
  ])('a failed read (%s) releases nothing, and the next poll reads again', async (_name, error) => {
    arwKeep(TWO_SESSIONS)
    const read = vi.fn().mockRejectedValue(error)

    arwRender(read)
    await arwFlush()
    expect(arwKept()).toEqual(TWO_SESSIONS)

    read.mockResolvedValue([arwSession(SESSION_2)])
    await arwFlush(ACTIVE_SESSIONS_POLL_MS)
    expect(read).toHaveBeenCalledTimes(2)
    expect(arwKept()).toEqual([[CAM_C, SESSION_2]])
  })
})

describe('useAwayRecordingWatch, when it reads', () => {
  it('ignores an answer that arrives after the generation moved (a project change)', async () => {
    arwKeep(TWO_SESSIONS)
    let answer: (sessions: BenchSession[]) => void = () => undefined
    const read = vi.fn().mockReturnValue(
      new Promise<BenchSession[]>((resolve) => {
        answer = resolve
      })
    )
    arwRender(read)
    await arwFlush()

    act(() => useWorkspaceStore.setState({ project: { id: 'p2', name: 'Other' } }))
    answer([])
    await arwFlush()

    expect(arwKept()).toEqual(TWO_SESSIONS)
  })

  // Round 1, R1 ruling 2: "in flight" ends at SESSION_LIST_STALE_AFTER_MS, when the read is given up.
  it('does not double a read still in flight', async () => {
    arwKeep(TWO_SESSIONS)
    const read = vi.fn().mockReturnValue(new Promise<BenchSession[]>(() => undefined))

    arwRender(read)
    await arwFlush(SESSION_LIST_STALE_AFTER_MS - 1)

    expect(read).toHaveBeenCalledTimes(1)
  })

  it('does not run with nothing kept, on the page, or with no feed', async () => {
    const read = vi.fn().mockResolvedValue([])
    arwKeep([])
    arwRender(read)
    act(() => useCameraHostStore.setState({ onPage: true, kept: new Map(TWO_SESSIONS) }))
    act(() => useCameraHostStore.setState({ onPage: false, feed: null }))
    await arwFlush(ACTIVE_SESSIONS_POLL_MS * 2)

    expect(read).not.toHaveBeenCalled()
  })

  it('stops reading once the last kept camera is released', async () => {
    arwKeep([[CAM_A, SESSION_1]])
    const read = vi.fn().mockResolvedValue([])

    arwRender(read)
    await arwFlush()
    expect(arwKept()).toEqual([])
    await arwFlush(ACTIVE_SESSIONS_POLL_MS * 2)

    expect(read).toHaveBeenCalledTimes(1)
  })
})

describe('stoppedParts', () => {
  it('names the kept parts whose session the answer does not show active and recording', () => {
    const kept = new Map(TWO_SESSIONS)

    expect(stoppedParts(kept, [arwSession(SESSION_1), arwSession(SESSION_2)])).toEqual([])
    expect(stoppedParts(kept, [arwSession(SESSION_1, { status: 'starting' })])).toEqual([
      CAM_A,
      CAM_B,
      CAM_C
    ])
    expect(stoppedParts(new Map(), [])).toEqual([])
  })
})
