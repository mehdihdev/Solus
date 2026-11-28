// SOLUSDEV-330 P2 fixes round 2 (entry 221): a recording of the person's own that ends without
// their stop (the server truncated it at its size limit, or its connections ended) says so in the
// header's message slot, and the Record button ignores presses for a moment after its state
// changed without the person's act, so a press meant as stop never starts a second recording.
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

vi.mock('../runs/runsApi', () => ({ startRun: vi.fn(), stopRun: vi.fn(), listRuns: vi.fn() }))
const startRecording = vi.mocked(startRun)
const stopRecording = vi.mocked(stopRun)
const readRuns = vi.mocked(listRuns)

const id = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = id(9000)
const SENSOR = id(20)
const RUN = id(700)
const OTHER_RUN = id(701)
const T0 = Date.parse('2026-11-19T10:00:00Z')
const ENDED = BENCH_COPY.record.ended

const live = (extra: Partial<BenchSession> = {}): BenchSession =>
  ({
    id: id(101),
    mode: 'real',
    status: 'active',
    label: 'load cell',
    mine: true,
    part_ids: [SENSOR],
    subject: { kind: 'part', root_id: SENSOR, name: 'load cell', part_ids: [] },
    recording: null,
    ...extra
  }) as BenchSession
const RECORDING = live({ recording: { run_id: RUN, started_at: new Date(T0).toISOString() } })
const run = (status: RunSummary['status'], runId = RUN): RunSummary =>
  ({ id: runId, name: 'load cell', status, started_at: new Date(T0).toISOString() }) as RunSummary

type Props = Partial<BenchRecordingArgs>
const mount = (initial: Props): RenderHookResult<BenchRecording, Props> =>
  renderHook(
    (props: Props) =>
      useBenchRecording({
        projectId: PROJECT,
        sessions: [live()],
        partIds: [SENSOR],
        refetchViews: vi.fn(),
        ...props
      }),
    { initialProps: initial }
  )
const pass = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers()
  vi.setSystemTime(T0)
  startRecording.mockResolvedValue(run('running', OTHER_RUN))
  stopRecording.mockResolvedValue(run('completed'))
  readRuns.mockResolvedValue({ runs: [run('truncated')], next_cursor: null })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useBenchRecording: a recording that ends without the person’s stop', () => {
  it('says nothing until one read of the runs shows it ended, then says how it ended', async () => {
    const { result, rerender } = mount({ sessions: [RECORDING] })
    expect(result.current.ended).toBeNull()

    rerender({ sessions: [live()] })
    expect(result.current.ended).toBeNull()

    await pass(5_000)
    expect(result.current.ended).toBe(ENDED.truncated)
    expect(readRuns).toHaveBeenCalledTimes(1)
    expect(readRuns.mock.calls[0][0]).toBe(PROJECT)
    // One read, never a poll.
    await pass(60_000)
    expect(readRuns).toHaveBeenCalledTimes(1)
  })

  it('words each status the run can end with, and says nothing when the read does not show an end', async () => {
    for (const [status, line] of [
      ['completed', ENDED.completed],
      ['interrupted', ENDED.interrupted],
      ['running', null]
    ] as const) {
      readRuns.mockResolvedValueOnce({ runs: [run(status)], next_cursor: null })
      const { result, rerender, unmount } = mount({ sessions: [RECORDING] })
      rerender({ sessions: [live()] })
      await pass(5_000)
      expect(result.current.ended).toBe(line)
      unmount()
    }
    for (const answer of [
      () => readRuns.mockRejectedValueOnce(new Error('unreachable')),
      () => readRuns.mockResolvedValueOnce({ runs: [], next_cursor: null })
    ]) {
      answer()
      const { result, rerender, unmount } = mount({ sessions: [RECORDING] })
      rerender({ sessions: [live()] })
      await pass(5_000)
      expect(result.current.ended).toBeNull()
      unmount()
    }
  })
})

describe('useBenchRecording: a recording seen running again, and the guard', () => {
  it('says nothing for a recording the list stops naming for a moment and shows running again', async () => {
    const { result, rerender } = mount({ sessions: [RECORDING] })
    // A blip: the list (or the overlay alone) does not name the recording.
    rerender({ sessions: [live({ id: id(102) })] })
    rerender({ sessions: [RECORDING] })
    await pass(5_000)
    expect(result.current.ended).toBeNull()
  })

  it('drops the line when the recording it spoke of is seen running again', async () => {
    readRuns.mockResolvedValueOnce({ runs: [run('completed')], next_cursor: null })
    const { result, rerender } = mount({ sessions: [RECORDING] })
    rerender({ sessions: [live()] })
    await pass(5_000)
    expect(result.current.ended).toBe(ENDED.completed)

    rerender({ sessions: [RECORDING] })
    expect(result.current.ended).toBeNull()
  })

  it('says nothing when the header’s own recording leaves an overlay-only list and is running', async () => {
    startRecording.mockResolvedValueOnce(run('running', OTHER_RUN))
    readRuns.mockResolvedValue({ runs: [run('running', OTHER_RUN)], next_cursor: null })
    const own = live({ recording: { run_id: OTHER_RUN, started_at: new Date(T0).toISOString() } })
    const { result, rerender } = mount({ sessions: [live()] })
    await act(() => result.current.start())
    rerender({ sessions: [own] })
    // The list read failed: only the overlay's newest session is known, with no recording on it.
    rerender({ sessions: [live({ id: id(103) })] })
    await pass(5_000)
    expect(result.current.ended).toBeNull()

    rerender({ sessions: [own] })
    expect(result.current.ended).toBeNull()
  })
})

describe('useBenchRecording: the Record guard after a change the person did not make', () => {
  it('ignores a press of Record for the guard time, and records after it', async () => {
    const { result, rerender } = mount({ sessions: [RECORDING] })
    rerender({ sessions: [live()] })

    await act(() => result.current.start())
    expect(startRecording).not.toHaveBeenCalled()

    await pass(RECORD_GUARD_MS)
    await act(() => result.current.start())
    expect(startRecording).toHaveBeenCalledTimes(1)
  })

  it('ignores a press of stop for the guard time after a recording started elsewhere', async () => {
    const { result, rerender } = mount({ sessions: [live()] })
    rerender({ sessions: [RECORDING] })
    expect(result.current.startedAt).not.toBeNull()

    await act(() => result.current.stop())
    expect(stopRecording).not.toHaveBeenCalled()
    expect(result.current.ended).toBeNull()

    await pass(RECORD_GUARD_MS)
    await act(() => result.current.stop())
    expect(stopRecording).toHaveBeenCalledTimes(1)
  })

  it('is cleared by the person’s next act after the guard time, and kept by one inside it', async () => {
    const { result, rerender } = mount({ sessions: [RECORDING] })
    rerender({ sessions: [live()] })
    await pass(5_000)
    expect(result.current.ended).toBe(ENDED.truncated)
    act(() => result.current.markEndedSeen())

    // Another recording started elsewhere: the button changed again, a press inside the guard
    // was meant for the state before and keeps the line.
    const elsewhere = live({
      recording: { run_id: OTHER_RUN, started_at: new Date().toISOString() }
    })
    rerender({ sessions: [elsewhere] })
    act(() => result.current.dismissError())
    expect(result.current.ended).toBe(ENDED.truncated)

    await pass(RECORD_GUARD_MS)
    act(() => result.current.dismissError())
    expect(result.current.ended).toBeNull()
  })
})

describe('useBenchRecording: an act dismisses the ended line only once it was shown', () => {
  it('keeps an end the runs read has not settled yet through an act after the guard (entry 404)', async () => {
    const { result, rerender } = mount({ sessions: [RECORDING] })
    rerender({ sessions: [live()] })
    await pass(RECORD_GUARD_MS + 300)
    // Nothing is drawn yet: a mark of the unsettled entry marks nothing.
    act(() => result.current.markEndedSeen())
    act(() => result.current.dismissError())

    await pass(5_000)
    expect(readRuns).toHaveBeenCalledTimes(1)
    expect(result.current.ended).toBe(ENDED.truncated)
    act(() => result.current.markEndedSeen())
    act(() => result.current.dismissError())
    expect(result.current.ended).toBeNull()
  })

  it('keeps a line the header has not drawn through an act, and the act after it was drawn takes it (entries 403, 501)', async () => {
    const { result, rerender } = mount({ sessions: [RECORDING] })
    rerender({ sessions: [live()] })
    await pass(5_000)
    expect(result.current.ended).toBe(ENDED.truncated)
    // The slot shows something else (a refusal, a failed read, the run view): the act keeps it.
    act(() => result.current.dismissError())
    expect(result.current.ended).toBe(ENDED.truncated)

    act(() => result.current.markEndedSeen())
    act(() => result.current.dismissError())
    expect(result.current.ended).toBeNull()
  })

  it('forgets the refusal and keeps a shown ended line at `dismissRefusal` (entry 601)', async () => {
    stopRecording.mockRejectedValueOnce(new Error('The bench could not stop the recording.'))
    const { result, rerender } = mount({ sessions: [RECORDING] })
    await act(() => result.current.stop())
    rerender({ sessions: [live()] })
    await pass(5_000)
    expect(result.current.ended).toBe(ENDED.truncated)
    act(() => result.current.markEndedSeen())

    act(() => result.current.dismissRefusal())
    expect(result.current.error).toBeNull()
    expect(result.current.ended).toBe(ENDED.truncated)

    act(() => result.current.dismissError())
    expect(result.current.ended).toBeNull()
  })

  it('does not let the mark of one ended line take a later one that was never drawn (entry 501)', async () => {
    readRuns.mockResolvedValue({
      runs: [run('truncated'), run('truncated', OTHER_RUN)],
      next_cursor: null
    })
    const { result, rerender } = mount({ sessions: [RECORDING] })
    rerender({ sessions: [live()] })
    await pass(5_000)
    act(() => result.current.markEndedSeen())

    // Another recording of the person's own starts elsewhere and ends by itself too.
    const other = live({ recording: { run_id: OTHER_RUN, started_at: new Date().toISOString() } })
    rerender({ sessions: [other] })
    rerender({ sessions: [live()] })
    await pass(5_000)
    expect(result.current.ended).toBe(ENDED.truncated)
    act(() => result.current.dismissError())
    expect(result.current.ended).toBe(ENDED.truncated)
  })
})

describe('useBenchRecording: a recording the person stopped', () => {
  it('says nothing and guards nothing when the list drops a recording the header stopped', async () => {
    const { result, rerender } = mount({ sessions: [RECORDING] })
    await act(() => result.current.stop())
    rerender({ sessions: [live()] })

    expect(result.current.ended).toBeNull()
    await act(() => result.current.start())
    expect(startRecording).toHaveBeenCalledTimes(1)
    await pass(60_000)
    expect(readRuns).not.toHaveBeenCalled()
  })

  it('says nothing when the list drops the recording while the header’s stop is in flight', async () => {
    let answer: (summary: RunSummary) => void = () => {}
    stopRecording.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
    const { result, rerender } = mount({ sessions: [RECORDING] })
    let stopping: Promise<void> = Promise.resolve()
    act(() => {
      stopping = result.current.stop()
    })
    rerender({ sessions: [live()] })
    expect(result.current.ended).toBeNull()

    await act(async () => {
      answer(run('completed'))
      await stopping
    })
    expect(result.current.ended).toBeNull()
  })

  it('says so and guards Record when a recording whose stop the server refused ends later', async () => {
    stopRecording.mockRejectedValueOnce(new Error('The bench could not stop the recording.'))
    const { result, rerender } = mount({ sessions: [RECORDING] })
    await act(() => result.current.stop())
    expect(result.current.error).toBe('The bench could not stop the recording.')
    expect(result.current.runId).toBe(RUN)

    // Minutes later the server truncates it at its size limit.
    await pass(120_000)
    rerender({ sessions: [live()] })
    await act(() => result.current.start())
    expect(startRecording).not.toHaveBeenCalled()
    await pass(5_000)
    expect(result.current.ended).toBe(ENDED.truncated)
  })

  it('says so when a stop pressed while a start was in flight did nothing and the run ends', async () => {
    let started: (summary: RunSummary) => void = () => {}
    startRecording.mockReturnValueOnce(new Promise((resolve) => (started = resolve)))
    const { result, rerender } = mount({ sessions: [RECORDING] })
    let starting: Promise<void> = Promise.resolve()
    act(() => {
      starting = result.current.start()
    })
    await act(() => result.current.stop())
    expect(stopRecording).not.toHaveBeenCalled()
    await act(async () => {
      started(run('running', OTHER_RUN))
      await starting
    })

    rerender({ sessions: [live()] })
    await pass(5_000)
    expect(result.current.ended).toBe(ENDED.truncated)
  })

  it('says nothing about a teammate’s recording', () => {
    const theirs = { ...RECORDING, mine: false }
    const { result, rerender } = mount({ sessions: [theirs] })
    rerender({ sessions: [{ ...theirs, recording: null }] })
    expect(result.current.ended).toBeNull()
  })
})
