// SOLUSDEV-330 P4-12: the session view's reads (spec 1.15 V4, V5; live-bench.md §11a). The detail
// is read once; while SOL is writing the write-up it is read again every 2 s, at most 30 reads in
// all; an open row asks one window read with its part, its overview signals and the span.
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  getRun,
  getRunWindow,
  regenerateWriteUp,
  type RunDetail,
  type RunOverviewRow,
  type RunSignalWindow,
  type RunWriteUp
} from '../runs/runsApi'
import { DETAIL_MAX_REREADS, recordedSpanMs, useRecordedSession } from './useRecordedSession'

vi.mock('../runs/runsApi', () => ({
  getRun: vi.fn(),
  getRunWindow: vi.fn(),
  regenerateWriteUp: vi.fn()
}))

const STARTED = '2026-11-19T14:05:00.000Z'
const ENDED = '2026-11-19T14:08:42.000Z'
const SPAN = 222_000

function writeUp(state: RunWriteUp['state']): RunWriteUp {
  const line = { text: 'servo A: 2 signals recorded.', fact_ids: ['f1'], part_ids: ['a'] }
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
      what_happened:
        state === 'written' ? [{ ...line, finding_id: null, from_ms: 0, to_ms: SPAN }] : [],
      findings: [],
      comparison: null,
      what_changed: null,
      try_next: null
    }
  }
}

function overviewRow(deviceId: string, signal: string): RunOverviewRow {
  return {
    device_id: deviceId,
    signal,
    unit: null,
    count: 2,
    first_at: STARTED,
    last_at: ENDED,
    min: 0,
    max: 1,
    lo: [0],
    hi: [1]
  }
}

function detailOf(write_up: RunWriteUp | null = null): RunDetail {
  return {
    summary: {
      id: 'run-1',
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
      parts: [
        { entity_id: 'a', name: 'servo A', device_id: 'dev-a' },
        { entity_id: 'b', name: 'servo B', device_id: 'dev-b' }
      ],
      snapshots: [],
      overview: [
        overviewRow('dev-a', 'position'),
        overviewRow('dev-a', 'current'),
        overviewRow('dev-b', 'position')
      ]
    },
    write_up
  }
}

const WINDOW: RunSignalWindow = {
  from_ms: 0,
  to_ms: SPAN,
  bucket_ms: 370,
  source: 'recording',
  truncated: false,
  t0: null,
  series: []
}

const getRunMock = vi.mocked(getRun)
const windowMock = vi.mocked(getRunWindow)

beforeEach(() => {
  vi.clearAllMocks()
  windowMock.mockResolvedValue(WINDOW)
})
afterEach(() => {
  vi.useRealTimers()
})

describe('useRecordedSession: the detail and the write-up', () => {
  it('reads the detail once when no write-up is being written', async () => {
    getRunMock.mockResolvedValue(detailOf(writeUp('written')))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))

    await waitFor(() => expect(result.current.detail).not.toBeNull())
    expect(getRunMock).toHaveBeenCalledTimes(1)
    expect(getRunMock.mock.calls[0].slice(0, 2)).toEqual(['p', 'run-1'])
    expect(result.current.phase).toBe('written')
  })

  it('reads a run with no write-up once, as none', async () => {
    getRunMock.mockResolvedValue(detailOf(null))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))

    await waitFor(() => expect(result.current.detail).not.toBeNull())
    expect(result.current.phase).toBe('none')
    expect(getRunMock).toHaveBeenCalledTimes(1)
  })

  it('polls every 2 s while writing and stops once the write-up is written', async () => {
    vi.useFakeTimers()
    getRunMock
      .mockResolvedValueOnce(detailOf(writeUp('writing')))
      .mockResolvedValueOnce(detailOf(writeUp('writing')))
      .mockResolvedValue(detailOf(writeUp('written')))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await act(async () => {})
    expect(result.current.phase).toBe('writing')
    expect(getRunMock).toHaveBeenCalledTimes(1)

    await act(async () => vi.advanceTimersByTimeAsync(1999))
    expect(getRunMock).toHaveBeenCalledTimes(1)
    await act(async () => vi.advanceTimersByTimeAsync(1))
    expect(getRunMock).toHaveBeenCalledTimes(2)
    await act(async () => vi.advanceTimersByTimeAsync(2000))
    expect(getRunMock).toHaveBeenCalledTimes(3)
    expect(result.current.phase).toBe('written')

    await act(async () => vi.advanceTimersByTimeAsync(20_000))
    expect(getRunMock).toHaveBeenCalledTimes(3)
  })
})

describe('useRecordedSession: failed reads and writing it again', () => {
  it('gives up after 30 reads in all and says the write failed', async () => {
    vi.useFakeTimers()
    getRunMock.mockResolvedValue(detailOf(writeUp('writing')))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await act(async () => {})

    await act(async () => vi.advanceTimersByTimeAsync(2000 * 40))
    expect(getRunMock).toHaveBeenCalledTimes(30)
    expect(result.current.phase).toBe('failed')
  })

  it('keeps polling through a failed poll, and says so when the first read fails', async () => {
    vi.useFakeTimers()
    getRunMock
      .mockResolvedValueOnce(detailOf(writeUp('writing')))
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValue(detailOf(writeUp('written')))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await act(async () => vi.advanceTimersByTimeAsync(4000))
    expect(getRunMock).toHaveBeenCalledTimes(3)
    expect(result.current.phase).toBe('written')
    expect(result.current.loadFailed).toBe(false)

    vi.useRealTimers()
    getRunMock.mockReset()
    getRunMock.mockRejectedValue(new Error('gone'))
    const failed = renderHook(() => useRecordedSession('p', 'run-2'))
    await waitFor(() => expect(failed.result.current.loadFailed).toBe(true))
    expect(failed.result.current.detail).toBeNull()
  })

  it('stops reading once the view is gone', async () => {
    vi.useFakeTimers()
    getRunMock.mockResolvedValue(detailOf(writeUp('writing')))
    const { unmount } = renderHook(() => useRecordedSession('p', 'run-1'))
    await act(async () => {})
    unmount()

    await act(async () => vi.advanceTimersByTimeAsync(10_000))
    expect(getRunMock).toHaveBeenCalledTimes(1)
    expect((getRunMock.mock.calls[0][2] as AbortSignal).aborted).toBe(true)
  })

  it('writes it again through regenerateWriteUp and shows its answer', async () => {
    vi.useFakeTimers()
    getRunMock.mockResolvedValue(detailOf(writeUp('writing')))
    const fresh = { ...writeUp('written'), model_made: true }
    vi.mocked(regenerateWriteUp).mockResolvedValue({ write_up: fresh, stored: true })
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await act(async () => vi.advanceTimersByTimeAsync(2000 * 40))
    expect(result.current.phase).toBe('failed')

    await act(async () => result.current.regenerate())
    expect(vi.mocked(regenerateWriteUp).mock.calls[0].slice(0, 2)).toEqual(['p', 'run-1'])
    expect(result.current.phase).toBe('written')
    expect(result.current.detail?.write_up).toEqual(fresh)
    expect(result.current.regenerating).toBe(false)
  })

  it('says the write failed when writing it again fails', async () => {
    getRunMock.mockResolvedValue(detailOf(null))
    vi.mocked(regenerateWriteUp).mockRejectedValue(new Error('busy'))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await waitFor(() => expect(result.current.detail).not.toBeNull())

    await act(async () => result.current.regenerate())
    expect(result.current.phase).toBe('failed')
    expect(result.current.regenerating).toBe(false)
  })
})

describe('useRecordedSession: writing a written write-up again', () => {
  it('keeps a written write-up and says so when writing it again fails', async () => {
    getRunMock.mockResolvedValue(detailOf(writeUp('written')))
    vi.mocked(regenerateWriteUp).mockRejectedValueOnce(new Error('busy'))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await waitFor(() => expect(result.current.detail).not.toBeNull())
    expect(result.current.regenerateFailed).toBe(false)

    await act(async () => result.current.regenerate())
    expect(result.current.phase).toBe('written')
    expect(result.current.regenerateFailed).toBe(true)
    expect(result.current.detail?.write_up).toEqual(writeUp('written'))

    vi.mocked(regenerateWriteUp).mockResolvedValueOnce({
      write_up: writeUp('written'),
      stored: false
    })
    await act(async () => result.current.regenerate())
    expect(result.current.regenerateFailed).toBe(false)
  })
})

describe('useRecordedSession: the rows', () => {
  it('asks one window read when a row opens: the part, its signals and the span', async () => {
    getRunMock.mockResolvedValue(detailOf(writeUp('written')))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await waitFor(() => expect(result.current.detail).not.toBeNull())

    act(() => result.current.openRow('a', 640))
    expect(result.current.openRows.has('a')).toBe(true)
    await waitFor(() => expect(result.current.windows.get('a')).toEqual(WINDOW))
    expect(windowMock).toHaveBeenCalledTimes(1)
    expect(windowMock.mock.calls[0].slice(0, 3)).toEqual([
      'p',
      'run-1',
      { partIds: ['a'], signals: ['position', 'current'], fromMs: 0, points: 640 }
    ])
  })

  it('asks the whole run with no to_ms when the run times carry sub-ms fractions', async () => {
    // Date.parse drops the microseconds: a client end would be 1 ms short of the server's.
    const detail = detailOf(writeUp('written'))
    const at = {
      started_at: '2026-11-19T10:00:00.000100Z',
      ended_at: '2026-11-19T10:10:00.999900Z'
    }
    getRunMock.mockResolvedValue({
      ...detail,
      summary: { ...detail.summary, ...at },
      manifest: { ...detail.manifest, started_at: at.started_at }
    })
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await waitFor(() => expect(result.current.detail).not.toBeNull())

    act(() => result.current.openRow('a', 640))
    await waitFor(() => expect(result.current.windows.has('a')).toBe(true))
    expect(windowMock.mock.calls[0][2]).toMatchObject({ fromMs: 0 })
    expect(windowMock.mock.calls[0][2]).not.toHaveProperty('toMs')
  })
})

describe('useRecordedSession: a run whose origin is before started_at', () => {
  it('asks a run whose origin is before started_at on the origin’s axis, through its end', async () => {
    const detail = detailOf(writeUp('written'))
    const early = new Date(Date.parse(STARTED) - 3000).toISOString()
    const lagging = {
      ...detail,
      manifest: {
        ...detail.manifest,
        packets: [{ device_id: 'dev-a', timestamp: early, values: { position: 1 }, units: {} }]
      }
    }
    getRunMock.mockResolvedValue(lagging)
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await waitFor(() => expect(result.current.detail).not.toBeNull())

    act(() => result.current.openRow('a', 640))
    await waitFor(() => expect(result.current.windows.has('a')).toBe(true))
    // From the origin to the run's own end: no to_ms, so the server ends where the run ends.
    expect(windowMock.mock.calls[0][2]).toMatchObject({ fromMs: 0 })
    expect(windowMock.mock.calls[0][2]).not.toHaveProperty('toMs')
  })
})

describe('useRecordedSession: opening a row again', () => {
  it('asks nothing on a second open of the same row', async () => {
    getRunMock.mockResolvedValue(detailOf(writeUp('written')))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await waitFor(() => expect(result.current.detail).not.toBeNull())

    act(() => result.current.openRow('a', 640))
    act(() => result.current.openRow('a', 640))
    await waitFor(() => expect(result.current.windows.has('a')).toBe(true))
    act(() => result.current.closeRow('a'))
    expect(result.current.openRows.has('a')).toBe(false)
    act(() => result.current.openRow('a', 900))

    expect(windowMock).toHaveBeenCalledTimes(1)
    expect(result.current.openRows.has('a')).toBe(true)
  })

  it('keeps the points within the route’s bounds', async () => {
    getRunMock.mockResolvedValue(detailOf(writeUp('written')))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await waitFor(() => expect(result.current.detail).not.toBeNull())

    act(() => result.current.openRow('a', 5000))
    act(() => result.current.openRow('b', 3))
    expect(windowMock.mock.calls.map((call) => call[2].points)).toEqual([2000, 16])
    await waitFor(() => expect(result.current.windows.size).toBe(2))
  })

  it('asks again on the next open after a failed read', async () => {
    getRunMock.mockResolvedValue(detailOf(writeUp('written')))
    windowMock.mockRejectedValueOnce(new Error('offline'))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await waitFor(() => expect(result.current.detail).not.toBeNull())

    act(() => result.current.openRow('a', 640))
    await act(async () => {})
    act(() => result.current.closeRow('a'))
    act(() => result.current.openRow('a', 640))

    await waitFor(() => expect(result.current.windows.get('a')).toEqual(WINDOW))
    expect(windowMock).toHaveBeenCalledTimes(2)
  })

  it('opens nothing before the detail has come', () => {
    getRunMock.mockReturnValue(new Promise(() => undefined))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))

    act(() => result.current.openRow('a', 640))
    expect(windowMock).not.toHaveBeenCalled()
  })
})

// Finding 9 (P6 review): the detail is read again on demand (the view asks when a recording's
// topics show a newly mapped channel): never sooner than 1 s after the last read, at most
// `DETAIL_MAX_REREADS` times, stopped when the view goes; a failed read again keeps the detail.
const step = (ms: number): Promise<void> => act(async () => void vi.advanceTimersByTimeAsync(ms))
const withParts = (n: number): RunDetail => {
  const base = detailOf(writeUp('written'))
  const parts = Array.from({ length: n }, (_, i) => ({
    entity_id: `p${i}`,
    name: `part ${i}`,
    device_id: `d${i}`
  }))
  return { ...base, manifest: { ...base.manifest, parts } }
}

describe('useRecordedSession: reading the detail again', () => {
  it('reads the detail again when asked, no sooner than 1 s after the last read', async () => {
    vi.useFakeTimers()
    getRunMock.mockResolvedValueOnce(withParts(1)).mockResolvedValue(withParts(2))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await step(0)
    expect(result.current.detail?.manifest.parts).toHaveLength(1)

    act(() => result.current.reread())
    await step(999)
    expect(getRunMock).toHaveBeenCalledTimes(1)
    await step(1)
    expect(getRunMock).toHaveBeenCalledTimes(2)
    expect(getRunMock.mock.calls[1].slice(0, 2)).toEqual(['p', 'run-1'])
    expect(result.current.detail?.manifest.parts).toHaveLength(2)
    await step(20_000)
    expect(getRunMock).toHaveBeenCalledTimes(2)
  })

  it('folds asks made while one is waiting into that one read', async () => {
    vi.useFakeTimers()
    getRunMock.mockResolvedValue(withParts(1))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await step(0)
    act(() => {
      result.current.reread()
      result.current.reread()
    })
    await step(5000)
    expect(getRunMock).toHaveBeenCalledTimes(2)
  })

  it('a failed read again keeps the last good detail', async () => {
    vi.useFakeTimers()
    getRunMock.mockResolvedValueOnce(withParts(1)).mockRejectedValue(new Error('offline'))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await step(0)
    act(() => result.current.reread())
    await step(1000)
    expect(getRunMock).toHaveBeenCalledTimes(2)
    expect(result.current.detail?.manifest.parts).toHaveLength(1)
    expect(result.current.loadFailed).toBe(false)
  })

  it('reads again at most a bounded number of times', async () => {
    vi.useFakeTimers()
    getRunMock.mockResolvedValue(withParts(1))
    const { result } = renderHook(() => useRecordedSession('p', 'run-1'))
    await step(0)
    for (let ask = 0; ask < DETAIL_MAX_REREADS + 5; ask += 1) {
      act(() => result.current.reread())
      await step(1000)
    }
    expect(getRunMock).toHaveBeenCalledTimes(1 + DETAIL_MAX_REREADS)
  })

  it('reads nothing again once the view is gone, and drops a read in flight', async () => {
    vi.useFakeTimers()
    getRunMock.mockResolvedValueOnce(withParts(1)).mockReturnValue(new Promise(() => undefined))
    const { result, unmount } = renderHook(() => useRecordedSession('p', 'run-1'))
    await step(0)
    act(() => result.current.reread())
    await step(1000)
    expect(getRunMock).toHaveBeenCalledTimes(2)
    act(() => result.current.reread())
    unmount()
    await step(10_000)
    expect(getRunMock).toHaveBeenCalledTimes(2)
    expect((getRunMock.mock.calls[1][2] as AbortSignal).aborted).toBe(true)
  })
})

describe('recordedSpanMs', () => {
  it('counts from started_at to ended_at, and to now while running', () => {
    expect(recordedSpanMs(detailOf(), new Date(ENDED))).toBe(SPAN)
    const running = detailOf()
    const open = { ...running, summary: { ...running.summary, ended_at: null } }
    expect(recordedSpanMs(open, new Date('2026-11-19T14:06:00.000Z'))).toBe(60_000)
    const odd = { ...running, summary: { ...running.summary, ended_at: '2026-11-19T14:00:00Z' } }
    expect(recordedSpanMs(odd, new Date(ENDED))).toBe(0)
  })
})
