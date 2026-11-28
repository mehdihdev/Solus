// SOLUSDEV-330 P5b round 3, R6 ruling 1 (findings #4, #5): a list kept from an earlier visit of the
// bench is shown (REC and its timer), but it is not "the state as found" for the recording
// follower. The follower starts at the first good read of this mount (`readHere`), so a recording
// the person stopped just before leaving is not said to have ended by itself on return: no ended
// line, no Record guard, no read of the runs, and no fresh scope for the finding tags.
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { BENCH_COPY } from '../benchCopy.constants'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { listRuns, startRun, type RunSummary } from '../runs/runsApi'
import {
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
const krStart = vi.mocked(startRun)
const krRuns = vi.mocked(listRuns)

const krId = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const KR_PROJECT = krId(9100)
const KR_SENSOR = krId(21)
const KR_RUN = krId(710)
const KR_T0 = Date.parse('2026-11-22T11:00:00Z')
/** Past the one read of the runs that settles how a run ended. */
const KR_SETTLED_MS = 5_000

const krLive = (recording: BenchSession['recording'] = null): BenchSession =>
  ({
    id: krId(111),
    mode: 'real',
    status: 'active',
    link: 'streaming',
    label: 'load cell',
    mine: true,
    part_ids: [KR_SENSOR],
    subject: null,
    links: [{ status: 'connected' }],
    recording
  }) as unknown as BenchSession
const KR_RECORDING = { run_id: KR_RUN, started_at: new Date(KR_T0).toISOString() }
const krRun = (status: RunSummary['status']): RunSummary =>
  ({ id: KR_RUN, name: 'load cell', status, started_at: KR_RECORDING.started_at }) as RunSummary

type KrProps = Partial<BenchRecordingArgs>
const krMount = (initialProps: KrProps): RenderHookResult<BenchRecording, KrProps> =>
  renderHook(
    (props: KrProps) =>
      useBenchRecording({
        projectId: KR_PROJECT,
        sessions: [krLive()],
        partIds: [KR_SENSOR],
        refetchViews: vi.fn(),
        ...props
      }),
    { initialProps }
  )
const krPass = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })

let krReset: ReturnType<typeof vi.spyOn>
beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers()
  vi.setSystemTime(KR_T0)
  krStart.mockResolvedValue({ ...krRun('running'), id: krId(711) })
  krRuns.mockResolvedValue({ runs: [krRun('completed')], next_cursor: null })
  krReset = vi.spyOn(useBenchFindingFocusStore.getState(), 'resetScope')
})

afterEach(() => {
  krReset.mockRestore()
  vi.useRealTimers()
})

describe('useBenchRecording: a list kept from an earlier visit', () => {
  it('shows REC from it, then follows the first good read with no ended line and no guard', async () => {
    const { result, rerender } = krMount({ sessions: [krLive(KR_RECORDING)], readHere: false })
    expect(result.current.runId).toBe(KR_RUN)

    rerender({ sessions: [krLive()], readHere: true })
    expect(result.current.runId).toBeNull()
    // Not guarded: a press at once records.
    await act(() => result.current.start())
    expect(krStart).toHaveBeenCalledTimes(1)
    await krPass(KR_SETTLED_MS)
    expect(krRuns).not.toHaveBeenCalled()
    expect(result.current.ended).toBeNull()
  })

  it('takes a recording the first good read shows as found: the finding tags are not reset', () => {
    const { result, rerender } = krMount({ sessions: [krLive()], readHere: false })
    const before = result.current.refreshKey

    rerender({ sessions: [krLive(KR_RECORDING)], readHere: true })
    expect(result.current.runId).toBe(KR_RUN)
    expect(krReset).not.toHaveBeenCalled()
    expect(result.current.refreshKey).toBe(before)
  })

  it('still says the ended line when a recording goes between two reads of this mount', async () => {
    const { result, rerender } = krMount({ sessions: [krLive(KR_RECORDING)], readHere: false })
    rerender({ sessions: [krLive(KR_RECORDING)], readHere: true })

    rerender({ sessions: [krLive()], readHere: true })
    await krPass(KR_SETTLED_MS)
    expect(krRuns).toHaveBeenCalledTimes(1)
    expect(result.current.ended).toBe(BENCH_COPY.record.ended.completed)
  })
})
