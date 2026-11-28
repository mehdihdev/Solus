// SOLUSDEV-330 P5b D13 (rulings H1.1, H1.2): the header's own start stands in for a session list
// that does not show it yet, and a stale list (decision 35) never ends it by time. The hook says
// which sessions its own start covers (`own`), for the take-off to lay over the list.
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { startRun, type RunSummary } from '../runs/runsApi'
import {
  useBenchRecording,
  type BenchRecording,
  type BenchRecordingArgs
} from './useBenchRecording'

vi.mock('../runs/runsApi', () => ({ startRun: vi.fn(), stopRun: vi.fn() }))
const startRecording = vi.mocked(startRun)

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = uuid(9000)
const SENSOR = uuid(20)
const ELBOW = uuid(11)
const RUN = uuid(700)
const T0 = '2026-11-18T10:00:00Z'
const LATER = '2026-11-18T10:00:01Z'
const GRACE_PASSED_MS = 11_000

const session = (n: number, extra: Partial<BenchSession> = {}): BenchSession =>
  ({
    id: uuid(100 + n),
    mode: 'real',
    status: 'active',
    label: `session ${n}`,
    mine: true,
    part_ids: [SENSOR],
    subject: null,
    recording: null,
    ...extra
  }) as BenchSession
const LONE = session(1)
const ARM = session(2, { part_ids: [ELBOW] })
const RUN_SUMMARY = { id: RUN, name: 'x', status: 'running', started_at: T0 } as RunSummary

type Props = Partial<BenchRecordingArgs>
const mount = (initial: Props = {}): RenderHookResult<BenchRecording, Props> =>
  renderHook(
    (props: Props) =>
      useBenchRecording({
        projectId: PROJECT,
        sessions: [LONE],
        partIds: [SENSOR, ELBOW],
        refetchViews: vi.fn(),
        ...props
      }),
    { initialProps: initial }
  )

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers()
  vi.setSystemTime(Date.parse(T0))
  startRecording.mockResolvedValue(RUN_SUMMARY)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useBenchRecording: its own start while the session list is stale', () => {
  it('keeps the start past the grace while stale, whatever the shown list does', async () => {
    const { result, rerender } = mount()
    await act(() => result.current.start())
    rerender({ sessions: [{ ...LONE }], stale: true })

    vi.setSystemTime(Date.parse(T0) + GRACE_PASSED_MS)
    // A new array (this screen's own add laid over the old list) that does not show the run.
    rerender({ sessions: [{ ...LONE }, ARM], stale: true })
    expect(result.current.startedAt).toBe(T0)
    expect(result.current.runId).toBe(RUN)
    expect(result.current.own).toEqual({ runId: RUN, startedAt: T0, sessionIds: [LONE.id] })
  })

  it('lets go of it while stale once the shown list itself shows the run', async () => {
    const { result, rerender } = mount()
    await act(() => result.current.start())
    rerender({
      sessions: [{ ...LONE, recording: { run_id: RUN, started_at: LATER } }],
      stale: true
    })

    expect(result.current.own).toBeNull()
    expect(result.current.startedAt).toBe(LATER)
  })

  it('lets go of it at the first fresh list that shows the run: the shown one is the list’s', async () => {
    const { result, rerender } = mount()
    await act(() => result.current.start())
    rerender({ sessions: [{ ...LONE }], stale: true })
    vi.setSystemTime(Date.parse(T0) + GRACE_PASSED_MS)

    rerender({ sessions: [{ ...LONE, recording: { run_id: RUN, started_at: LATER } }] })
    expect(result.current.own).toBeNull()
    expect(result.current.runId).toBe(RUN)
    expect(result.current.startedAt).toBe(LATER)
  })

  it('drops it at the first fresh list past the grace that does not show it, as before', async () => {
    const { result, rerender } = mount()
    await act(() => result.current.start())
    rerender({ sessions: [{ ...LONE }], stale: true })
    vi.setSystemTime(Date.parse(T0) + GRACE_PASSED_MS)
    rerender({ sessions: [{ ...LONE }], stale: true })
    expect(result.current.startedAt).toBe(T0)

    rerender({ sessions: [{ ...LONE }], stale: false })
    expect(result.current.startedAt).toBeNull()
    expect(result.current.own).toBeNull()
  })
})

describe('useBenchRecording: own', () => {
  it('is null before any start', () => {
    expect(mount().result.current.own).toBeNull()
  })

  it('carries the session ids its start posted', async () => {
    const { result } = mount({ sessions: [LONE, ARM] })
    await act(() => result.current.start())

    expect(startRecording.mock.calls[0][1].session_ids).toEqual([LONE.id, ARM.id])
    expect(result.current.own).toEqual({ runId: RUN, startedAt: T0, sessionIds: [LONE.id, ARM.id] })
  })

  it('is null once the recording is noted stopped', async () => {
    const { result } = mount()
    await act(() => result.current.start())
    act(() => result.current.noteStopped({ ...RUN_SUMMARY, status: 'completed' }))

    expect(result.current.own).toBeNull()
  })

  it('is null for another project', async () => {
    const { result, rerender } = mount()
    await act(() => result.current.start())
    rerender({ projectId: uuid(9001) })

    expect(result.current.own).toBeNull()
  })
})
