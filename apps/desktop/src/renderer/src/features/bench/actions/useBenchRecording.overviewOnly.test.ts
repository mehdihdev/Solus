// SOLUSDEV-330 P4-19 (spec 1.15 V9): the start answer's `recording_mode` reaches the header as
// `overviewOnly`: why the recording that runs is overview-only, from the start answer of an
// overview-only recording until it ends. The start answer says the mode only; the run's own
// `recording.overview_only_reason`, read once from its detail, says why (P4 review D2.3).
import { act, renderHook, waitFor, type RenderHookResult } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import {
  getRun,
  startRun,
  stopRun,
  type RunDetail,
  type RunRecordingState,
  type RunSummary
} from '../runs/runsApi'
import {
  useBenchRecording,
  type BenchRecording,
  type BenchRecordingArgs
} from './useBenchRecording'

vi.mock('../runs/runsApi', () => ({ getRun: vi.fn(), startRun: vi.fn(), stopRun: vi.fn() }))
const startRecording = vi.mocked(startRun)
const stopRecording = vi.mocked(stopRun)
const readRun = vi.mocked(getRun)

const PROJECT = '00000000-0000-4000-8000-000000009000'
const SENSOR = '00000000-0000-4000-8000-000000000020'
const RUN = '00000000-0000-4000-8000-000000000700'
const T0 = '2026-11-18T10:00:00Z'
/** The server's reason for a refused spool (bench-runs.md, T1.6). */
const SPOOL = 'spool_unavailable' as unknown as RunRecordingState['overview_only_reason']

const LONE = {
  id: '00000000-0000-4000-8000-000000000101',
  mode: 'real',
  status: 'active',
  label: 'session 1',
  mine: true,
  part_ids: [SENSOR],
  subject: { kind: 'part', root_id: SENSOR, name: 'load cell', part_ids: [SENSOR] },
  recording: null
} as unknown as BenchSession

const summary = (extra: Partial<RunSummary> = {}): RunSummary =>
  ({ id: RUN, name: 'load cell', status: 'running', started_at: T0, ...extra }) as RunSummary

const detailWith = (reason: RunRecordingState['overview_only_reason']): RunDetail =>
  ({
    summary: summary({ recording_mode: 'overview_only' }),
    recording: { mode: 'overview_only', overview_only_reason: reason }
  }) as unknown as RunDetail

const mount = (
  props: Partial<BenchRecordingArgs> = {}
): RenderHookResult<BenchRecording, Partial<BenchRecordingArgs>> =>
  renderHook(
    (args: Partial<BenchRecordingArgs>) =>
      useBenchRecording({
        projectId: PROJECT,
        sessions: [LONE],
        partIds: [SENSOR],
        refetchViews: vi.fn(),
        ...args
      }),
    { initialProps: props }
  )

beforeEach(() => {
  vi.clearAllMocks()
  stopRecording.mockResolvedValue(summary({ status: 'completed' }))
  readRun.mockResolvedValue(detailWith('project_cap'))
})

describe('useBenchRecording: overviewOnly', () => {
  it('is null before any recording starts', () => {
    expect(mount().result.current.overviewOnly).toBeNull()
  })

  it('is set by a start answer that says overview_only, and stays while the recording runs', async () => {
    startRecording.mockResolvedValue(summary({ recording_mode: 'overview_only' }))
    const { result } = mount()
    await act(() => result.current.start())

    expect(result.current.startedAt).toBe(T0)
    await waitFor(() => expect(result.current.overviewOnly).toBe('project_cap'))
    expect(readRun).toHaveBeenCalledTimes(1)
    expect(readRun.mock.calls[0].slice(0, 2)).toEqual([PROJECT, RUN])
  })

  it('names a refused spool, never the project cap', async () => {
    readRun.mockResolvedValue(detailWith(SPOOL))
    startRecording.mockResolvedValue(summary({ recording_mode: 'overview_only' }))
    const { result } = mount()
    await act(() => result.current.start())

    await waitFor(() => expect(result.current.overviewOnly).toBe('spool_unavailable'))
  })

  it.each([
    ['states no reason', () => readRun.mockResolvedValue(detailWith(null))],
    ['cannot be read', () => readRun.mockRejectedValue(new Error('offline'))]
  ])('says it unstated when the run %s', async (_name, arrange) => {
    arrange()
    startRecording.mockResolvedValue(summary({ recording_mode: 'overview_only' }))
    const { result } = mount()
    await act(() => result.current.start())

    await waitFor(() => expect(readRun).toHaveBeenCalledTimes(1))
    await act(async () => undefined)
    expect(result.current.overviewOnly).toBe('unstated')
  })
})

describe('useBenchRecording: overviewOnly, for the shown recording only', () => {
  it('is cleared once the recording is stopped', async () => {
    startRecording.mockResolvedValue(summary({ recording_mode: 'overview_only' }))
    const { result } = mount()
    await act(() => result.current.start())
    await waitFor(() => expect(result.current.overviewOnly).toBe('project_cap'))

    await act(() => result.current.stop())
    expect(result.current.startedAt).toBeNull()
    expect(result.current.overviewOnly).toBeNull()
  })

  it('is cleared when the recording is stopped elsewhere', async () => {
    startRecording.mockResolvedValue(summary({ recording_mode: 'overview_only' }))
    const { result } = mount()
    await act(() => result.current.start())

    act(() => result.current.noteStopped(summary({ status: 'completed' })))
    expect(result.current.overviewOnly).toBeNull()
  })

  it.each([
    ['full', summary({ recording_mode: 'full' })],
    ['null', summary({ recording_mode: null })],
    ['absent', summary()]
  ])('stays null and reads nothing when the start answer says %s', async (_name, answer) => {
    startRecording.mockResolvedValue(answer)
    const { result } = mount()
    await act(() => result.current.start())

    expect(result.current.startedAt).toBe(T0)
    expect(result.current.overviewOnly).toBeNull()
    expect(readRun).not.toHaveBeenCalled()
  })

  it('does not carry over to the next recording', async () => {
    startRecording.mockResolvedValueOnce(summary({ recording_mode: 'overview_only' }))
    const { result } = mount()
    await act(() => result.current.start())
    await act(() => result.current.stop())

    startRecording.mockResolvedValueOnce(summary({ id: `${RUN}-2`, recording_mode: 'full' }))
    await act(() => result.current.start())
    expect(result.current.startedAt).toBe(T0)
    expect(result.current.overviewOnly).toBeNull()
  })

  it('keeps a late reason of an earlier run off the next recording', async () => {
    let answer: (detail: RunDetail) => void = () => undefined
    readRun.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
    startRecording.mockResolvedValueOnce(summary({ recording_mode: 'overview_only' }))
    const { result } = mount()
    await act(() => result.current.start())
    await act(() => result.current.stop())

    const next = `${RUN}-2`
    readRun.mockResolvedValueOnce(detailWith(SPOOL))
    startRecording.mockResolvedValueOnce(summary({ id: next, recording_mode: 'overview_only' }))
    await act(() => result.current.start())
    await waitFor(() => expect(result.current.overviewOnly).toBe('spool_unavailable'))

    await act(async () => answer(detailWith('project_cap')))
    expect(result.current.overviewOnly).toBe('spool_unavailable')
  })

  it('is null for another project', async () => {
    startRecording.mockResolvedValue(summary({ recording_mode: 'overview_only' }))
    const { result, rerender } = mount()
    await act(() => result.current.start())

    rerender({ projectId: '00000000-0000-4000-8000-000000009001' })
    expect(result.current.overviewOnly).toBeNull()
  })
})
