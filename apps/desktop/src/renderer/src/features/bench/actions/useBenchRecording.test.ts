// SOLUSDEV-330 P2-23: recording from the bench header (live-bench.md §3, §11; bench-runs.md).
// Record captures the person's own active sessions that carry bench parts; the timer runs from
// the recording's own start; stopping refreshes the sessions bar and tells the notice hook.
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { startRun, stopRun, type RunSummary } from '../runs/runsApi'
import {
  recordableSessions,
  recordingName,
  recordingStalled,
  runningRecording,
  useBenchRecording,
  type BenchRecording,
  type BenchRecordingArgs
} from './useBenchRecording'

vi.mock('../runs/runsApi', () => ({ startRun: vi.fn(), stopRun: vi.fn() }))
const startRecording = vi.mocked(startRun)
const stopRecording = vi.mocked(stopRun)

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = uuid(9000)
const ARM = uuid(10)
const ELBOW = uuid(11)
const WRIST = uuid(12)
const SENSOR = uuid(20)
const ROVER = uuid(40)
const WHEEL = uuid(41)
const RUN = uuid(700)
const T0 = '2026-11-18T10:00:00Z'

type Subject = NonNullable<BenchSession['subject']>
const subject = (
  kind: Subject['kind'],
  rootId: string | null,
  name: string,
  partIds: string[] = []
): Subject => ({ kind, root_id: rootId, name, part_ids: partIds })
const session = (n: number, extra: Partial<BenchSession> = {}): BenchSession =>
  ({
    id: uuid(100 + n),
    mode: 'real',
    status: 'active',
    label: `session ${n}`,
    mine: true,
    part_ids: [],
    subject: null,
    recording: null,
    ...extra
  }) as BenchSession
const LONE = session(1, { part_ids: [SENSOR], subject: subject('part', SENSOR, 'load cell') })
const summary = (extra: Partial<RunSummary> = {}): RunSummary =>
  ({ id: RUN, name: 'load cell', status: 'running', started_at: T0, ...extra }) as RunSummary

const refetchViews = vi.fn()
const onStopped = vi.fn()
type Props = Partial<BenchRecordingArgs>
const mount = (initial: Props = {}): RenderHookResult<BenchRecording, Props> =>
  renderHook(
    (props: Props) =>
      useBenchRecording({
        projectId: PROJECT,
        sessions: [LONE],
        partIds: [SENSOR, ELBOW],
        refetchViews,
        onStopped,
        ...props
      }),
    { initialProps: initial }
  )

beforeEach(() => {
  vi.clearAllMocks()
  startRecording.mockResolvedValue(summary())
  stopRecording.mockResolvedValue(summary({ status: 'completed' }))
})

describe('useBenchRecording: starting', () => {
  it('records the own active sessions that carry bench parts', async () => {
    const sessions = [
      LONE,
      session(2, { subject: subject('robot', ROVER, 'Rover'), part_ids: [WHEEL] }),
      session(3, { mine: false, part_ids: [ELBOW] }),
      session(4, { status: 'starting', part_ids: [ELBOW] }),
      session(5, { status: 'ended', part_ids: [SENSOR] })
    ]
    const { result } = mount({ sessions })
    expect(result.current.canRecord).toBe(true)
    await act(() => result.current.start())

    expect(startRecording).toHaveBeenCalledTimes(1)
    const [project, body] = startRecording.mock.calls[0]
    expect(project).toBe(PROJECT)
    expect(body.session_ids).toEqual([LONE.id])
    expect(body).not.toHaveProperty('session_id')
    expect(body).not.toHaveProperty('robot_id')
  })

  it('names the run after what it records, never after a made-up title', async () => {
    const { result } = mount()
    await act(() => result.current.start())

    expect(startRecording.mock.calls[0][1].name).toBe('load cell')
  })

  it('cannot record, and posts nothing, when no own session carries a bench part', async () => {
    const { result } = mount({ sessions: [session(3, { mine: false, part_ids: [ELBOW] })] })
    expect(result.current.canRecord).toBe(false)
    await act(() => result.current.start())
    expect(startRecording).not.toHaveBeenCalled()

    expect(mount({ sessions: null }).result.current.canRecord).toBe(false)
    expect(mount({ projectId: null }).result.current.canRecord).toBe(false)
  })

  it("cannot record while the lone part's session has sent nothing (a silent board)", async () => {
    const silent = session(1, { part_ids: [], subject: subject('part', SENSOR, 'load cell') })
    const { result, rerender } = mount({ sessions: [silent] })
    expect(result.current.canRecord).toBe(false)
    await act(() => result.current.start())
    expect(startRecording).not.toHaveBeenCalled()

    // Its first packet resolved the part: now there is something to record.
    rerender({ sessions: [{ ...silent, part_ids: [SENSOR] }] })
    expect(result.current.canRecord).toBe(true)
    await act(() => result.current.start())
    expect(startRecording.mock.calls[0][1].session_ids).toEqual([silent.id])
  })

  it('resets the finding-tag scope', async () => {
    useBenchFindingFocusStore.getState().setFindings([{ id: 'f', at: 1 }])
    const { result } = mount()
    await act(() => result.current.start())

    expect(useBenchFindingFocusStore.getState().tags.size).toBe(0)
  })

  it('returns the server message when the start is refused, and keeps the tags', async () => {
    useBenchFindingFocusStore.getState().setFindings([{ id: 'f', at: 1 }])
    startRecording.mockRejectedValue(new Error('Nothing has arrived to record yet.'))
    const { result } = mount()
    await act(() => result.current.start())

    expect(result.current.error).toBe('Nothing has arrived to record yet.')
    expect(result.current.startedAt).toBeNull()
    expect(useBenchFindingFocusStore.getState().tags.size).toBe(1)
    act(() => result.current.dismissError())
    expect(result.current.error).toBeNull()
  })
})

describe('useBenchRecording: the timer base', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it("is the recording's own started_at, from the session", () => {
    const recording = { run_id: RUN, started_at: '2026-11-18T09:58:00Z' }
    const { result } = mount({ sessions: [{ ...LONE, recording }] })

    expect(result.current.startedAt).toBe('2026-11-18T09:58:00Z')
    expect(result.current.runId).toBe(RUN)
  })

  it("ignores a teammate's recording", () => {
    const recording = { run_id: RUN, started_at: T0 }
    const { result } = mount({ sessions: [{ ...LONE, mine: false, recording }] })

    expect(result.current.startedAt).toBeNull()
  })

  it('runs from the start answer until the session list shows the recording', async () => {
    const { result, rerender } = mount()
    await act(() => result.current.start())
    expect(result.current.startedAt).toBe(T0)
    expect(result.current.runId).toBe(RUN)

    const recording = { run_id: RUN, started_at: T0 }
    rerender({ sessions: [{ ...LONE, recording }] })
    expect(result.current.startedAt).toBe(T0)
    rerender({ sessions: [LONE] })
    expect(result.current.startedAt).toBeNull()
  })

  it('stops showing a start the session list never confirms', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(Date.parse(T0))
    const { result, rerender } = mount()
    await act(() => result.current.start())

    rerender({ sessions: [{ ...LONE }] })
    expect(result.current.startedAt).toBe(T0)
    vi.setSystemTime(Date.parse(T0) + 11_000)
    rerender({ sessions: [{ ...LONE }] })
    expect(result.current.startedAt).toBeNull()
  })
})

describe('useBenchRecording: stopping', () => {
  const recording = { run_id: RUN, started_at: T0 }
  const RECORDED = [{ ...LONE, recording }]

  it('stops the run, refreshes the sessions bar and tells the notice hook', async () => {
    const { result } = mount({ sessions: RECORDED })
    const before = result.current.refreshKey
    await act(() => result.current.stop())

    expect(stopRecording.mock.calls).toEqual([[PROJECT, RUN]])
    expect(result.current.refreshKey).not.toBe(before)
    expect(onStopped).toHaveBeenCalledWith(summary({ status: 'completed' }))
    expect(refetchViews).toHaveBeenCalledTimes(1)
    // The session list still names the recording until its next poll: the timer is off at once.
    expect(result.current.startedAt).toBeNull()
  })

  it('returns the server message when the stop fails, and keeps the timer', async () => {
    stopRecording.mockRejectedValue(new Error('The recording could not be saved.'))
    const { result } = mount({ sessions: RECORDED })
    const before = result.current.refreshKey
    await act(() => result.current.stop())

    expect(result.current.error).toBe('The recording could not be saved.')
    expect(result.current.startedAt).toBe(T0)
    expect(result.current.refreshKey).toBe(before)
    expect(onStopped).not.toHaveBeenCalled()
  })

  it('does nothing when nothing is being recorded', async () => {
    const { result } = mount()
    await act(() => result.current.stop())
    expect(stopRecording).not.toHaveBeenCalled()
  })

  it('takes a stop made elsewhere on the bench the same way', () => {
    const { result } = mount({ sessions: RECORDED })
    const before = result.current.refreshKey
    act(() => result.current.noteStopped(summary({ status: 'completed' })))

    expect(result.current.startedAt).toBeNull()
    expect(result.current.refreshKey).not.toBe(before)
    expect(onStopped).toHaveBeenCalledTimes(1)
    expect(stopRecording).not.toHaveBeenCalled()
  })

  it('refreshes the sessions bar when a recording starts, too', async () => {
    const { result } = mount()
    const before = result.current.refreshKey
    await act(() => result.current.start())
    expect(result.current.refreshKey).not.toBe(before)
  })
})

describe('useBenchRecording: a recording the header did not start or stop', () => {
  const recording = { run_id: RUN, started_at: T0 }
  const RECORDED = [{ ...LONE, recording }]

  afterEach(() => {
    vi.useRealTimers()
  })

  it('reads the sessions bar again when the session list shows a recording start', () => {
    const { result, rerender } = mount()
    const before = result.current.refreshKey
    // The same list read again changes nothing.
    rerender({ sessions: [{ ...LONE }] })
    expect(result.current.refreshKey).toBe(before)

    rerender({ sessions: RECORDED })
    expect(result.current.refreshKey).not.toBe(before)
    expect(result.current.startedAt).toBe(T0)
    expect(startRecording).not.toHaveBeenCalled()
  })

  it('reads the sessions bar again when a recording ends without the header', () => {
    const { result, rerender } = mount({ sessions: RECORDED })
    const before = result.current.refreshKey
    rerender({ sessions: [{ ...LONE, recording }] })
    expect(result.current.refreshKey).toBe(before)

    rerender({ sessions: [LONE] })
    expect(result.current.refreshKey).not.toBe(before)
    expect(result.current.startedAt).toBeNull()
    expect(stopRecording).not.toHaveBeenCalled()
    expect(onStopped).not.toHaveBeenCalled()
  })

  it('reads the bar once more a little later: a run is saved a moment after it ends', () => {
    vi.useFakeTimers()
    vi.setSystemTime(Date.parse(T0))
    const { result, rerender } = mount({ sessions: RECORDED })
    rerender({ sessions: [LONE] })
    const atEnd = result.current.refreshKey

    // A read of the list right after the end is too early for the saved run.
    vi.setSystemTime(Date.parse(T0) + 1000)
    rerender({ sessions: [{ ...LONE }] })
    expect(result.current.refreshKey).toBe(atEnd)

    vi.setSystemTime(Date.parse(T0) + 5000)
    rerender({ sessions: [{ ...LONE }] })
    const later = result.current.refreshKey
    expect(later).not.toBe(atEnd)

    // Once, not on every read after it.
    vi.setSystemTime(Date.parse(T0) + 60_000)
    rerender({ sessions: [{ ...LONE }] })
    expect(result.current.refreshKey).toBe(later)
  })

  it('does not read the bar for a list that is not known yet, nor for the first one', () => {
    const { result, rerender } = mount({ sessions: null })
    const before = result.current.refreshKey
    rerender({ sessions: RECORDED })
    expect(result.current.refreshKey).toBe(before)
  })
})

describe('useBenchRecording: the finding tags of a recording, whoever started it', () => {
  const recording = { run_id: RUN, started_at: T0 }
  const RECORDED = [{ ...LONE, recording }]
  const tags = (): number => useBenchFindingFocusStore.getState().tags.size
  const tagOf = (id: string): string | undefined =>
    useBenchFindingFocusStore.getState().tags.get(id)

  beforeEach(() => {
    useBenchFindingFocusStore.getState().resetScope()
  })

  it('starts the finding tags afresh for a recording SOL started', () => {
    useBenchFindingFocusStore.getState().setFindings([
      { id: 'f1', at: 1 },
      { id: 'f2', at: 2 }
    ])
    const { rerender } = mount()
    expect(tags()).toBe(2)

    rerender({ sessions: [{ ...LONE, recording: { run_id: uuid(701), started_at: T0 } }] })
    expect(tags()).toBe(0)
    useBenchFindingFocusStore.getState().setFindings([{ id: 'f3', at: 3 }])
    expect(tagOf('f3')).toBe('F1')
  })

  it('keeps the tags of a recording that was running when the bench opened', () => {
    useBenchFindingFocusStore.getState().setFindings([{ id: 'f1', at: 1 }])
    const { rerender } = mount({ sessions: RECORDED })
    rerender({ sessions: [{ ...LONE, recording }] })
    expect(tags()).toBe(1)
  })

  it('starts the tags afresh once for a recording the header started', async () => {
    useBenchFindingFocusStore.getState().setFindings([{ id: 'old', at: 1 }])
    const { result, rerender } = mount()
    await act(() => result.current.start())
    expect(tags()).toBe(0)
    useBenchFindingFocusStore.getState().setFindings([{ id: 'f1', at: 1 }])

    // The session list now shows the header's own recording: the tags keep their numbers.
    rerender({ sessions: RECORDED })
    expect(tagOf('f1')).toBe('F1')
    expect(tags()).toBe(1)
  })
})

describe('the recording rules', () => {
  it('keeps at most four sessions, the bound of one run', () => {
    const many = [1, 2, 3, 4, 5].map((n) => session(n, { part_ids: [SENSOR] }))
    expect(recordableSessions(many, [SENSOR]).map((s) => s.id)).toEqual(
      many.slice(0, 4).map((s) => s.id)
    )
    expect(recordableSessions(null, [SENSOR])).toEqual([])
  })

  it('counts a session by the parts it has resolved, not by the parts it is to carry', () => {
    // The server records a session's resolved parts only (bench-runs.md, `nothing_to_record`).
    const arm = session(1, { subject: subject('robot', ARM, 'Arm'), part_ids: [WRIST] })
    expect(recordableSessions([arm], [WRIST])).toEqual([arm])
    expect(recordableSessions([arm], [ELBOW])).toEqual([])
    expect(recordableSessions([arm], [SENSOR])).toEqual([])
    const silent = session(2, { subject: subject('robot', ARM, 'Arm') })
    expect(recordableSessions([silent], [WRIST, ELBOW])).toEqual([])
  })

  it('leaves out a dead session: active, with a link that is down', () => {
    const dead = session(1, { part_ids: [SENSOR], link: 'disconnected' })
    const open = session(2, { part_ids: [SENSOR], link: 'connected' })
    expect(recordableSessions([dead, open], [SENSOR])).toEqual([open])
  })

  it('reads the running recording off the first own session that has one', () => {
    const recording = { run_id: RUN, started_at: T0 }
    expect(runningRecording([LONE, { ...LONE, recording }])).toEqual({ runId: RUN, startedAt: T0 })
    expect(runningRecording([{ ...LONE, status: 'ended', recording }])).toBeNull()
    expect(runningRecording(null)).toBeNull()
  })

  // P10 on-screen record, defect 7: a streamer killed mid-recording leaves the session active
  // with its link down (dead) and its recording still set until the next start ends it.
  // L1: the server keeps that run recording until the next start sweeps the session (and a robot
  // link reads disconnected until its hello), so the recording stays known and stoppable; only
  // its counting stops while every session holding it is dead.
  it('keeps a dead session’s recording known, stalled while every holder is dead', () => {
    const recording = { run_id: RUN, started_at: T0 }
    const dead = { ...LONE, link: 'disconnected', recording } as BenchSession
    expect(runningRecording([dead])).toEqual({ runId: RUN, startedAt: T0 })
    expect(recordingStalled([dead], RUN)).toBe(true)
    const alive = { ...LONE, id: uuid(102), link: 'connected', recording } as BenchSession
    expect(runningRecording([dead, alive])).toEqual({ runId: RUN, startedAt: T0 })
    expect(recordingStalled([dead, alive], RUN)).toBe(false)
    expect(recordingStalled([dead], null)).toBe(false)
  })

  it("stalls the header's REC timer once the recording's sessions are dead, Stop kept", async () => {
    const recording = { run_id: RUN, started_at: T0 }
    const { result, rerender } = mount({ sessions: [{ ...LONE, link: 'connected', recording }] })
    expect(result.current.startedAt).toBe(T0)
    expect(result.current.stalled).toBe(false)
    rerender({ sessions: [{ ...LONE, link: 'disconnected', recording } as BenchSession] })
    expect(result.current.startedAt).toBe(T0)
    expect(result.current.runId).toBe(RUN)
    expect(result.current.stalled).toBe(true)
    rerender({ sessions: [{ ...LONE, link: 'connected', recording }] }) // its hello came: counts
    expect(result.current.stalled).toBe(false)
  })

  it('names a run by its sessions, within the route bound of 120 characters', () => {
    const arm = session(2, { subject: subject('robot', ARM, 'Arm') })
    const third = session(3, { subject: null, label: 'USB adapter' })
    expect(recordingName([LONE])).toBe('load cell')
    expect(recordingName([LONE, arm])).toBe('load cell and Arm')
    expect(recordingName([LONE, arm, third, LONE])).toBe('load cell, Arm and 1 more')
    const long = session(4, { subject: subject('robot', ARM, 'a'.repeat(200)) })
    expect(recordingName([long])).toHaveLength(120)
    const blank = session(5, { subject: subject('robot', ARM, '  '), label: '' })
    expect(recordingName([blank]).length).toBeGreaterThan(0)
  })
})
