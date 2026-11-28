// SOLUSDEV-330 P5b round 1, R1 ruling 3 (finding #6): the header's own start that a FRESH list
// never showed, let go of once that list has had the grace, ended without the person's act. It
// says so with the same ended line and the same Record guard as a recording the list showed and
// then lost (live-bench.md §3). Not when the list showed the run, not after the person's own stop.
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { BENCH_COPY } from '../benchCopy.constants'
import { listRuns, startRun, stopRun, type RunSummary } from '../runs/runsApi'
import {
  RECORD_GUARD_MS,
  useBenchRecording,
  type BenchRecording,
  type BenchRecordingArgs
} from './useBenchRecording'

vi.mock('../runs/runsApi', () => ({
  startRun: vi.fn(),
  stopRun: vi.fn(),
  listRuns: vi.fn(),
  getRun: vi.fn()
}))
const ogStart = vi.mocked(startRun)
const ogStop = vi.mocked(stopRun)
const ogRuns = vi.mocked(listRuns)

const ogId = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const OG_PROJECT = ogId(9000)
const OG_SENSOR = ogId(20)
const OG_RUN = ogId(700)
const OG_T0 = Date.parse('2026-11-22T10:00:00Z')
/** Past the grace a fresh list has to show the start (two polls). */
const OG_GRACE_PASSED_MS = 11_000
/** Past the one read of the runs that settles how a run ended. */
const OG_SETTLED_MS = 5_000

const ogLive = (extra: Partial<BenchSession> = {}): BenchSession =>
  ({
    id: ogId(101),
    mode: 'real',
    status: 'active',
    label: 'load cell',
    mine: true,
    part_ids: [OG_SENSOR],
    subject: null,
    recording: null,
    ...extra
  }) as BenchSession
const OG_SHOWN = ogLive({
  recording: { run_id: OG_RUN, started_at: new Date(OG_T0).toISOString() }
})
const ogRun = (status: RunSummary['status']): RunSummary =>
  ({
    id: OG_RUN,
    name: 'load cell',
    status,
    started_at: new Date(OG_T0).toISOString()
  }) as RunSummary

type OgProps = Partial<BenchRecordingArgs>
const ogMount = (): RenderHookResult<BenchRecording, OgProps> =>
  renderHook(
    (props: OgProps) =>
      useBenchRecording({
        projectId: OG_PROJECT,
        sessions: [ogLive()],
        partIds: [OG_SENSOR],
        refetchViews: vi.fn(),
        ...props
      }),
    { initialProps: {} as OgProps }
  )
const ogPass = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })

/** The person's own start, then a stale list that does not show it, kept past the grace. */
async function ogStartedThroughStaleList(): Promise<RenderHookResult<BenchRecording, OgProps>> {
  const view = ogMount()
  await act(() => view.result.current.start())
  view.rerender({ sessions: [ogLive()], stale: true })
  vi.setSystemTime(OG_T0 + OG_GRACE_PASSED_MS)
  view.rerender({ sessions: [ogLive()], stale: true })
  return view
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers()
  vi.setSystemTime(OG_T0)
  ogStart.mockResolvedValue(ogRun('running'))
  ogStop.mockResolvedValue(ogRun('completed'))
  ogRuns.mockResolvedValue({ runs: [ogRun('truncated')], next_cursor: null })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useBenchRecording: an own start that a fresh list never showed', () => {
  it('keeps it through the stale list, then says how it ended once a fresh list drops it', async () => {
    const { result, rerender } = await ogStartedThroughStaleList()
    expect(result.current.runId).toBe(OG_RUN)
    expect(result.current.ended).toBeNull()

    rerender({ sessions: [ogLive()], stale: false })
    expect(result.current.runId).toBeNull()
    await ogPass(OG_SETTLED_MS)
    expect(ogRuns).toHaveBeenCalledTimes(1)
    expect(ogRuns.mock.calls[0][0]).toBe(OG_PROJECT)
    expect(result.current.ended).toBe(BENCH_COPY.record.ended.truncated)
  })

  it('guards Record for RECORD_GUARD_MS after the flip, and records after it', async () => {
    const { result, rerender } = await ogStartedThroughStaleList()
    ogStart.mockClear()
    rerender({ sessions: [ogLive()], stale: false })

    await act(() => result.current.start())
    expect(ogStart).not.toHaveBeenCalled()

    vi.setSystemTime(OG_T0 + OG_GRACE_PASSED_MS + RECORD_GUARD_MS + 1)
    await act(() => result.current.start())
    expect(ogStart).toHaveBeenCalledTimes(1)
  })

  it('says nothing when the one read of the runs shows the run still running', async () => {
    ogRuns.mockResolvedValue({ runs: [ogRun('running')], next_cursor: null })
    const { result, rerender } = await ogStartedThroughStaleList()
    rerender({ sessions: [ogLive()], stale: false })
    await ogPass(OG_SETTLED_MS)

    expect(result.current.ended).toBeNull()
  })

  it('says nothing and guards nothing while the person’s own stop is under way', async () => {
    let answer: (run: RunSummary) => void = () => undefined
    ogStop.mockReturnValue(new Promise<RunSummary>((resolve) => (answer = resolve)))
    const { result, rerender } = await ogStartedThroughStaleList()
    let stopping: Promise<void> = Promise.resolve()
    act(() => {
      stopping = result.current.stop()
    })
    rerender({ sessions: [ogLive()], stale: false })
    await act(async () => {
      answer(ogRun('completed'))
      await stopping
    })
    await ogPass(OG_SETTLED_MS)

    expect(ogRuns).not.toHaveBeenCalled()
    expect(result.current.ended).toBeNull()
    ogStart.mockClear()
    await act(() => result.current.start())
    expect(ogStart).toHaveBeenCalledTimes(1)
  })

  it('says it once when the list showed the run and then dropped it', async () => {
    const { result, rerender } = await ogStartedThroughStaleList()
    rerender({ sessions: [OG_SHOWN], stale: false })
    expect(result.current.own).toBeNull()

    rerender({ sessions: [ogLive()], stale: false })
    await ogPass(OG_SETTLED_MS)
    expect(ogRuns).toHaveBeenCalledTimes(1)
    expect(result.current.ended).toBe(BENCH_COPY.record.ended.truncated)
  })

  it('says nothing while a fresh list is still inside the grace', async () => {
    const { result, rerender } = ogMount()
    await act(() => result.current.start())
    rerender({ sessions: [ogLive()], stale: false })
    await ogPass(OG_SETTLED_MS)

    expect(result.current.runId).toBe(OG_RUN)
    expect(ogRuns).not.toHaveBeenCalled()
    expect(result.current.ended).toBeNull()
  })
})

// Round 2, R5 ruling 3 (finding #1): no list (a refusal for good, or the read switched off) is
// not a fresh list. The start is let go silently: no ended line, no guard, no read of the runs.
describe('useBenchRecording: an own start with no list at all', () => {
  it('lets it go silently when there is no list at all after the grace', async () => {
    const { result, rerender } = ogMount()
    await act(() => result.current.start())
    rerender({ sessions: [ogLive()], stale: false })
    vi.setSystemTime(OG_T0 + OG_GRACE_PASSED_MS)
    rerender({ sessions: null, stale: false })

    expect(result.current.own).toBeNull()
    expect(result.current.runId).toBeNull()
    // Not guarded: with a list again, a press at once records.
    rerender({ sessions: [ogLive()], stale: false })
    ogStart.mockClear()
    await act(() => result.current.start())
    expect(ogStart).toHaveBeenCalledTimes(1)
    await ogPass(RECORD_GUARD_MS + OG_SETTLED_MS)
    expect(ogRuns).not.toHaveBeenCalled()
    expect(result.current.ended).toBeNull()
  })

  // Round 3, R6 ruling 2 (finding #6): the overlay's sessions are non-null as soon as this screen
  // started something, so "no list" is asked of the poll (`listed`), not of `sessions`.
  it('lets it go silently when the poll holds no list, though an add laid a session over it', async () => {
    const { result, rerender } = ogMount()
    await act(() => result.current.start())
    rerender({ sessions: [ogLive()], stale: false })
    vi.setSystemTime(OG_T0 + OG_GRACE_PASSED_MS)
    const added = ogLive({ id: ogId(102), part_ids: [] })
    rerender({ sessions: [added], stale: false, listed: false })

    expect(result.current.own).toBeNull()
    // Not guarded: with a list again, a press at once records.
    rerender({ sessions: [ogLive()], stale: false, listed: true })
    ogStart.mockClear()
    await act(() => result.current.start())
    expect(ogStart).toHaveBeenCalledTimes(1)
    await ogPass(RECORD_GUARD_MS + OG_SETTLED_MS)
    expect(ogRuns).not.toHaveBeenCalled()
    expect(result.current.ended).toBeNull()
  })
})
