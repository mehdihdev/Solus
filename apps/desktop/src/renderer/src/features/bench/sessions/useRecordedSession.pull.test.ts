// SOLUSDEV-330 P10-27 (spec K15, 1.12): a run with a robot copy is written up AFTER its pull, so the
// session view reads the run detail again while the server is at the pull (waiting, pulling,
// converting, filing): every 5 s, at most 180 reads, then the view's exhausted state. The write-up's
// own poll (2 s, 30 reads) is unchanged and wins while a write-up is being written; one timer at a
// time; every timer cleared and the read aborted when the view goes or the run changes.
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { RobotPull, RobotPullState } from '../robotlink/robotLinkWire'
import { getRun, type RunDetail, type RunWriteUp } from '../runs/runsApi'
import { useRecordedSession } from './useRecordedSession'

vi.mock('../runs/runsApi', () => ({
  getRun: vi.fn(),
  getRunWindow: vi.fn(),
  regenerateWriteUp: vi.fn()
}))

const STARTED = '2026-11-23T10:00:00.000Z'
const ENDED = '2026-11-23T10:05:00.000Z'

const pullOf = (state: RobotPullState): RobotPull => ({
  brain_id: '11111111-1111-4111-8111-111111111111',
  state,
  bytes_done: state === 'done' ? 340 : 100,
  bytes_total: 340,
  segments_done: 1,
  segments_total: 3,
  stopped_reason: null,
  filled_ms: 0,
  filled_gaps: 0,
  updated_at: ENDED
})

function writeUp(state: RunWriteUp['state']): RunWriteUp {
  return {
    version: 1,
    state,
    sol_mode: 'expert',
    generated_at: ENDED,
    model_made: false,
    plan_digest: '0'.repeat(64),
    compared_with: null,
    trimmed: false,
    blocks: {
      what_happened: [],
      findings: [],
      comparison: null,
      what_changed: null,
      try_next: null
    }
  }
}

function detailOf(
  robot: RobotPullState | null,
  write_up: RunWriteUp | null = null,
  id = 'run-1'
): RunDetail {
  return {
    summary: {
      id,
      robot_id: null,
      session_id: null,
      name: 'pick',
      origin: 'live',
      status: 'completed',
      started_at: STARTED,
      ended_at: ENDED,
      packet_count: 0,
      drop_count: 0,
      artifact_id: null
    },
    manifest: {
      schema_version: 3,
      robot_id: null,
      started_at: STARTED,
      packets: [],
      sensors: [],
      parts: [],
      snapshots: [],
      overview: []
    },
    recording: {
      mode: 'full',
      segments: [],
      gaps: [],
      bytes: 0,
      written: 0,
      dropped: 0,
      stopped_at: null,
      stop_reason: null,
      overview_only_reason: null,
      robot: robot === null ? null : pullOf(robot)
    },
    write_up
  }
}

const getRunMock = vi.mocked(getRun)
const advance = async (ms: number): Promise<void> => {
  await act(async () => vi.advanceTimersByTimeAsync(ms))
}
const signalOf = (call: number): AbortSignal => getRunMock.mock.calls[call][2] as AbortSignal

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers()
})
afterEach(() => {
  vi.useRealTimers()
})

describe('useRecordedSession: the pull of a robot copy', () => {
  it.each(['waiting', 'pulling', 'converting', 'filing'] as const)(
    'reads the detail again every 5 s while the pull is %s, never sooner',
    async (state) => {
      getRunMock.mockResolvedValue(detailOf(state))
      const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
      await advance(0)
      expect(getRunMock).toHaveBeenCalledTimes(1)

      await advance(4999)
      expect(getRunMock).toHaveBeenCalledTimes(1)
      await advance(1)
      expect(getRunMock).toHaveBeenCalledTimes(2)
      await advance(5000)
      expect(getRunMock).toHaveBeenCalledTimes(3)
      expect(getRunMock.mock.calls.map((call) => call.slice(0, 2))).toEqual([
        ['p', 'run-1'],
        ['p', 'run-1'],
        ['p', 'run-1']
      ])
      expect(result.current.phase).toBe('none')
    }
  )

  it("shows the pull's numbers as they move, and stops reading once the pull ends", async () => {
    getRunMock
      .mockResolvedValueOnce(detailOf('pulling'))
      .mockResolvedValueOnce(detailOf('filing'))
      .mockResolvedValue(detailOf('done'))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await advance(0)
    expect(result.current.detail?.recording?.robot?.state).toBe('pulling')
    await advance(5000)
    expect(result.current.detail?.recording?.robot?.state).toBe('filing')
    await advance(5000)
    expect(result.current.detail?.recording?.robot?.state).toBe('done')
    expect(getRunMock).toHaveBeenCalledTimes(3)

    await advance(60_000)
    expect(getRunMock).toHaveBeenCalledTimes(3)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('reads nothing again for a pull that has ended or a run with no robot copy', async () => {
    for (const state of ['done', 'cancelled', 'failed', 'left', null] as const) {
      getRunMock.mockReset()
      getRunMock.mockResolvedValue(detailOf(state))
      const { unmount } = renderHook(() => useRecordedSession('p', 'run-1'))
      await advance(60_000)
      expect(getRunMock).toHaveBeenCalledTimes(1)
      unmount()
    }
  })
})

describe('useRecordedSession: the pull and the write-up', () => {
  it('takes the 2 s pace once the write-up starts, and stops when it is written', async () => {
    getRunMock
      .mockResolvedValueOnce(detailOf('pulling'))
      .mockResolvedValueOnce(detailOf('done', writeUp('writing')))
      .mockResolvedValueOnce(detailOf('done', writeUp('writing')))
      .mockResolvedValue(detailOf('done', writeUp('written')))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await advance(0)
    await advance(5000)
    expect(getRunMock).toHaveBeenCalledTimes(2)
    expect(result.current.phase).toBe('writing')

    await advance(1999)
    expect(getRunMock).toHaveBeenCalledTimes(2)
    await advance(1)
    expect(getRunMock).toHaveBeenCalledTimes(3)
    await advance(2000)
    expect(getRunMock).toHaveBeenCalledTimes(4)
    expect(result.current.phase).toBe('written')

    await advance(60_000)
    expect(getRunMock).toHaveBeenCalledTimes(4)
  })

  it('reads at the write-up pace, one timer only, while both are under way', async () => {
    getRunMock.mockResolvedValue(detailOf('pulling', writeUp('writing')))
    renderHook(() => useRecordedSession('p', 'run-1'))
    await advance(0)
    expect(vi.getTimerCount()).toBe(1)
    await advance(2000)
    expect(getRunMock).toHaveBeenCalledTimes(2)
    expect(vi.getTimerCount()).toBe(1)
    await advance(2000)
    expect(getRunMock).toHaveBeenCalledTimes(3)
  })

  it('goes back to the 5 s pace when the write-up is written while the pull goes on', async () => {
    getRunMock
      .mockResolvedValueOnce(detailOf('pulling', writeUp('writing')))
      .mockResolvedValue(detailOf('pulling', writeUp('written')))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await advance(0)
    await advance(2000)
    expect(getRunMock).toHaveBeenCalledTimes(2)
    expect(result.current.phase).toBe('written')

    await advance(4999)
    expect(getRunMock).toHaveBeenCalledTimes(2)
    await advance(1)
    expect(getRunMock).toHaveBeenCalledTimes(3)
  })
})

describe('useRecordedSession: the bound of the pull poll', () => {
  it('gives up after 180 reads in all and shows the exhausted state', async () => {
    getRunMock.mockResolvedValue(detailOf('pulling'))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await advance(0)

    await advance(5000 * 200)
    expect(getRunMock).toHaveBeenCalledTimes(180)
    expect(result.current.phase).toBe('failed')
    expect(vi.getTimerCount()).toBe(0)
  })

  it('retries a failed read during a pull at the same pace, within the same bound', async () => {
    getRunMock
      .mockResolvedValueOnce(detailOf('pulling'))
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(detailOf('converting'))
      .mockResolvedValue(detailOf('done'))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await advance(0)
    await advance(5000)
    expect(getRunMock).toHaveBeenCalledTimes(2)
    expect(result.current.detail?.recording?.robot?.state).toBe('pulling')

    await advance(4999)
    expect(getRunMock).toHaveBeenCalledTimes(2)
    await advance(1)
    expect(getRunMock).toHaveBeenCalledTimes(3)
    await advance(5000)
    expect(getRunMock).toHaveBeenCalledTimes(4)
    expect(result.current.loadFailed).toBe(false)
    expect(result.current.detail?.recording?.robot?.state).toBe('done')
  })

  it('counts failed reads against the bound', async () => {
    getRunMock.mockResolvedValueOnce(detailOf('pulling')).mockRejectedValue(new Error('offline'))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await advance(0)

    await advance(5000 * 200)
    expect(getRunMock).toHaveBeenCalledTimes(180)
    expect(result.current.phase).toBe('failed')
  })
})

describe('useRecordedSession: the pull poll ends with the view and the run', () => {
  it('leaves no timer and aborts the read in flight when the view goes mid-pull', async () => {
    getRunMock
      .mockResolvedValueOnce(detailOf('pulling'))
      .mockReturnValue(new Promise<RunDetail>(() => undefined))
    const { unmount } = renderHook(() => useRecordedSession('p', 'run-1'))
    await advance(0)
    await advance(5000)
    expect(getRunMock).toHaveBeenCalledTimes(2)
    expect(signalOf(1).aborted).toBe(false)

    unmount()
    expect(signalOf(1).aborted).toBe(true)
    expect(vi.getTimerCount()).toBe(0)
    await advance(60_000)
    expect(getRunMock).toHaveBeenCalledTimes(2)
  })

  it('clears the waiting timer when the view goes between reads', async () => {
    getRunMock.mockResolvedValue(detailOf('pulling'))
    const { unmount } = renderHook(() => useRecordedSession('p', 'run-1'))
    await advance(0)
    expect(vi.getTimerCount()).toBe(1)
    unmount()
    expect(vi.getTimerCount()).toBe(0)
    await advance(60_000)
    expect(getRunMock).toHaveBeenCalledTimes(1)
  })

  it("stops the old run's poll when the run changes, and polls the new one alone", async () => {
    getRunMock.mockImplementation((_project, runId) =>
      Promise.resolve(detailOf(runId === 'run-1' ? 'pulling' : 'done', null, runId))
    )
    const { rerender } = renderHook(({ runId }) => useRecordedSession('p', runId), {
      initialProps: { runId: 'run-1' }
    })
    await advance(0)
    rerender({ runId: 'run-2' })
    await advance(0)
    expect(signalOf(0).aborted).toBe(true)

    await advance(60_000)
    expect(getRunMock.mock.calls.map((call) => call[1])).toEqual(['run-1', 'run-2'])
    expect(vi.getTimerCount()).toBe(0)
  })
})

describe('useRecordedSession: a read again during a pull', () => {
  it('starts the pull poll when a read again shows the pull begun (after the person pulls)', async () => {
    getRunMock
      .mockResolvedValueOnce(detailOf('left'))
      .mockResolvedValueOnce(detailOf('waiting'))
      .mockResolvedValueOnce(detailOf('pulling'))
      .mockResolvedValue(detailOf('done'))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await advance(0)
    await advance(60_000)
    expect(getRunMock).toHaveBeenCalledTimes(1)

    act(() => result.current.reread())
    await advance(0)
    expect(getRunMock).toHaveBeenCalledTimes(2)
    expect(result.current.detail?.recording?.robot?.state).toBe('waiting')

    await advance(4999)
    expect(getRunMock).toHaveBeenCalledTimes(2)
    await advance(1)
    expect(getRunMock).toHaveBeenCalledTimes(3)
    await advance(5000)
    expect(getRunMock).toHaveBeenCalledTimes(4)
    expect(result.current.detail?.recording?.robot?.state).toBe('done')
    await advance(60_000)
    expect(getRunMock).toHaveBeenCalledTimes(4)
  })

  it('starts no second timer when a read again shows the pull while the poll runs', async () => {
    getRunMock.mockResolvedValue(detailOf('pulling'))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await advance(0)
    await advance(1000)
    act(() => result.current.reread())
    await advance(0)
    expect(getRunMock).toHaveBeenCalledTimes(2)
    expect(vi.getTimerCount()).toBe(1)

    await advance(3999)
    expect(getRunMock).toHaveBeenCalledTimes(2)
    await advance(1)
    expect(getRunMock).toHaveBeenCalledTimes(3)
  })
})
