// SOLUSDEV-330 P2-23: taking things off the bench (live-bench.md §9). The last part a session of
// the person's own carries stops that session; a recorded one is asked about first, and a
// recording that loses its last connection is stopped before the session.
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { stopBenchSession, type BenchSession } from '../../../lib/api/resources'
import type { BenchItem, PartView } from '../benchScreen.types'
import { overlaidSessions } from '../data/useBenchSessionOverlay'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { useBenchLayoutStore, type BenchItemInput } from '../layout/benchLayoutStore'
import { stopRun, type RunSummary } from '../runs/runsApi'
import {
  planTakeOff,
  useBenchTakeOff,
  type BenchTakeOff,
  type BenchTakeOffArgs
} from './useBenchTakeOff'

vi.mock('../../../lib/api/resources', () => ({
  createBenchSession: vi.fn(),
  stopBenchSession: vi.fn()
}))
vi.mock('../runs/runsApi', () => ({ stopRun: vi.fn() }))
const stopSession = vi.mocked(stopBenchSession)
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
const store = useBenchLayoutStore

const view = (id: string, rootId: string, name: string, robot: string | null = null): PartView =>
  ({ entity_id: id, root_id: rootId, name, robot_name: robot, subassembly: null }) as PartView
const VIEWS: PartView[] = [
  view(ELBOW, ARM, 'elbow', 'Arm'),
  view(WRIST, ARM, 'wrist', 'Arm'),
  view(SENSOR, SENSOR, 'load cell'),
  view(WHEEL, ROVER, 'wheel')
]
type Subject = NonNullable<BenchSession['subject']>
const subject = (kind: Subject['kind'], rootId: string, partIds: string[] = []): Subject => ({
  kind,
  root_id: rootId,
  name: 'x',
  part_ids: partIds
})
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
const recorded = { run_id: RUN, started_at: '2026-11-18T10:00:00Z' }
const SUMMARY = { id: RUN, name: 'x', status: 'completed' } as RunSummary

const items = (): BenchItem[] => store.getState().model.items
const put = (...inputs: BenchItemInput[]): void => {
  store.getState().addItems(inputs, 'menu')
}
const refetchViews = vi.fn()
const onRunStopped = vi.fn()
const mount = (
  sessions: BenchSession[],
  extra: Partial<BenchTakeOffArgs> = {}
): RenderHookResult<BenchTakeOff, unknown> =>
  renderHook(() =>
    useBenchTakeOff({
      projectId: PROJECT,
      views: VIEWS,
      sessions,
      refetchViews,
      onRunStopped,
      ...extra
    })
  )
const stoppedIds = (): string[] => stopSession.mock.calls.map(([, id]) => id)

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  store.getState().open({ email: null, projectId: 'reset' })
  store.getState().open({ email: 'ana@example.test', projectId: PROJECT })
  stopSession.mockImplementation(async (_project, id) => session(0, { id, status: 'ended' }))
  stopRecording.mockResolvedValue(SUMMARY)
})

describe('useBenchTakeOff: which connection stops', () => {
  it('stops the own session whose last part leaves the bench', async () => {
    put({ id: SENSOR, kind: 'part' })
    const own = session(1, { part_ids: [SENSOR], subject: subject('part', SENSOR, [SENSOR]) })
    const { result } = mount([own])
    await act(() => result.current.takeOffPart(SENSOR))

    expect(items()).toEqual([])
    expect(stopSession.mock.calls).toEqual([[PROJECT, own.id]])
    expect(refetchViews).toHaveBeenCalledTimes(1)
    expect(result.current.confirm).toBeNull()
    expect(result.current.error).toBeNull()
  })

  it('stops nothing when one of two parts leaves', async () => {
    put({ id: ARM, kind: 'robot' })
    const { result } = mount([session(1, { subject: subject('robot', ARM) })])
    await act(() => result.current.takeOffPart(ELBOW))

    expect(items()).toMatchObject([{ id: ARM, kind: 'robot', part_ids: [WRIST] }])
    expect(stopSession).not.toHaveBeenCalled()
  })

  it('stops the session of an item that leaves whole', async () => {
    put({ id: ARM, kind: 'robot' }, { id: SENSOR, kind: 'part' })
    const arm = session(1, { subject: subject('robot', ARM), part_ids: [ELBOW] })
    const lone = session(2, { subject: subject('part', SENSOR, [SENSOR]) })
    const { result } = mount([arm, lone])
    await act(() => result.current.takeOffItem(items()[0]))

    expect(items()).toMatchObject([{ id: SENSOR }])
    expect(stoppedIds()).toEqual([arm.id])
  })

  it('stops the session of a silent board, which resolved nothing', async () => {
    put({ id: SENSOR, kind: 'part' })
    const silent = session(1, { part_ids: [], subject: subject('part', SENSOR, [SENSOR]) })
    const { result } = mount([silent])
    await act(() => result.current.takeOffPart(SENSOR))

    expect(stoppedIds()).toEqual([silent.id])
  })

  it('never stops an own session that carried nothing on the bench', async () => {
    put({ id: SENSOR, kind: 'part' })
    const elsewhere = session(1, { subject: subject('robot', ROVER), part_ids: [WHEEL] })
    const raw = session(2, { subject: { kind: 'device', root_id: null, name: 'x', part_ids: [] } })
    const { result } = mount([elsewhere, raw])
    await act(() => result.current.takeOffPart(SENSOR))

    expect(items()).toEqual([])
    expect(stopSession).not.toHaveBeenCalled()
  })

  it("never stops a teammate's session", async () => {
    put({ id: SENSOR, kind: 'part' })
    const theirs = session(1, { mine: false, part_ids: [SENSOR] })
    const { result } = mount([theirs])
    await act(() => result.current.takeOffPart(SENSOR))

    expect(stopSession).not.toHaveBeenCalled()
  })
})

describe('useBenchTakeOff: what follows', () => {
  it('starts the finding tags afresh once the bench is empty', async () => {
    put({ id: SENSOR, kind: 'part' })
    useBenchFindingFocusStore.getState().setFindings([{ id: 'f', at: 1 }])
    const { result } = mount([])
    await act(() => result.current.takeOffPart(SENSOR))

    expect(useBenchFindingFocusStore.getState().tags.size).toBe(0)
  })

  it('returns the server message when a stop fails, and still stops the others', async () => {
    put({ id: ARM, kind: 'robot' })
    const first = session(1, { subject: subject('parts', ARM, [ELBOW]) })
    const second = session(2, { subject: subject('parts', ARM, [WRIST]) })
    stopSession.mockRejectedValueOnce(new Error('The session could not be stopped.'))
    const { result } = mount([first, second])
    await act(() => result.current.takeOffItem(items()[0]))

    expect(stoppedIds()).toEqual([first.id, second.id])
    expect(result.current.error).toBe('The session could not be stopped.')
    act(() => result.current.dismissError())
    expect(result.current.error).toBeNull()
  })

  it('tells the screen each session it stopped, and not one whose stop failed', async () => {
    put({ id: ARM, kind: 'robot' })
    const first = session(1, { subject: subject('parts', ARM, [ELBOW]) })
    const second = session(2, { subject: subject('parts', ARM, [WRIST]) })
    stopSession.mockRejectedValueOnce(new Error('The session could not be stopped.'))
    const onSessionStopped = vi.fn()
    const { result } = mount([first, second], { onSessionStopped })
    await act(() => result.current.takeOffItem(items()[0]))

    expect(onSessionStopped.mock.calls).toEqual([[second.id]])
  })

  it('keeps a session an add has just widened, although the list still shows its old parts', async () => {
    // The arm's elbow runs on a session; the wrist was added a moment ago and the server
    // attached it to the same session. The list read before that still says: the elbow only.
    put({ id: ARM, kind: 'robot', part_ids: [ELBOW, WRIST] })
    const listed = session(1, { subject: subject('parts', ARM, [ELBOW]) })
    const widened = { ...listed, subject: subject('parts', ARM, [ELBOW, WRIST]) }
    const known = overlaidSessions([listed], {
      started: [{ session: widened, at: Date.now() }],
      stopped: []
    })
    const { result } = mount(known ?? [])
    await act(() => result.current.takeOffPart(ELBOW))

    expect(items()).toMatchObject([{ id: ARM, part_ids: [WRIST] }])
    expect(stopSession).not.toHaveBeenCalled()
    // From the list alone the session would have been stopped under the wrist.
    const before = { items: [{ id: ARM, kind: 'robot', part_ids: [ELBOW, WRIST] }] as BenchItem[] }
    expect(planTakeOff(before, { partId: ELBOW }, VIEWS, [listed]).stop).toEqual([listed])
  })

  it('does nothing while the bench is open on another project', async () => {
    put({ id: SENSOR, kind: 'part' })
    const { result } = mount([session(1, { part_ids: [SENSOR] })], { projectId: uuid(9001) })
    await act(() => result.current.takeOffPart(SENSOR))

    expect(items()).toMatchObject([{ id: SENSOR }])
    expect(stopSession).not.toHaveBeenCalled()
  })
})

describe('useBenchTakeOff: while recording', () => {
  const lone = session(1, { part_ids: [SENSOR], recording: recorded })

  it('asks first, and Keep it changes nothing', async () => {
    put({ id: SENSOR, kind: 'part' })
    const { result } = mount([lone])
    await act(() => result.current.takeOffPart(SENSOR))

    expect(result.current.confirm).toEqual({ name: 'load cell', last: true, video: false })
    expect(items()).toMatchObject([{ id: SENSOR }])
    expect(stopSession).not.toHaveBeenCalled()

    act(() => result.current.keep())
    expect(result.current.confirm).toBeNull()
    expect(items()).toMatchObject([{ id: SENSOR }])
    expect(stopSession).not.toHaveBeenCalled()
    expect(stopRecording).not.toHaveBeenCalled()
    expect(refetchViews).not.toHaveBeenCalled()
  })

  it("stops the recording before its last connection's session", async () => {
    put({ id: SENSOR, kind: 'part' })
    const { result } = mount([lone])
    await act(() => result.current.takeOffPart(SENSOR))
    await act(() => result.current.confirmTakeOff())

    expect(result.current.confirm).toBeNull()
    expect(items()).toEqual([])
    expect(stopRecording.mock.calls).toEqual([[PROJECT, RUN]])
    expect(stopSession.mock.calls).toEqual([[PROJECT, lone.id]])
    expect(stopRecording.mock.invocationCallOrder[0]).toBeLessThan(
      stopSession.mock.invocationCallOrder[0]
    )
    expect(onRunStopped).toHaveBeenCalledWith(SUMMARY)
  })

  it('leaves the recording running when another connection still feeds it', async () => {
    put({ id: SENSOR, kind: 'part' }, { id: ARM, kind: 'robot' })
    const arm = session(2, { subject: subject('robot', ARM), recording: recorded })
    const { result } = mount([lone, arm])
    await act(() => result.current.takeOffItem(items()[0]))
    expect(result.current.confirm).toEqual({ name: 'load cell', last: false, video: false })

    await act(() => result.current.confirmTakeOff())
    expect(stopRecording).not.toHaveBeenCalled()
    expect(stoppedIds()).toEqual([lone.id])
    expect(onRunStopped).not.toHaveBeenCalled()
  })

  it('does not ask when the recorded connection keeps a part on the bench', async () => {
    put({ id: ARM, kind: 'robot' })
    const arm = session(1, { subject: subject('robot', ARM), recording: recorded })
    const { result } = mount([arm])
    await act(() => result.current.takeOffPart(ELBOW))

    expect(result.current.confirm).toBeNull()
    expect(items()).toMatchObject([{ id: ARM, part_ids: [WRIST] }])
    expect(stopSession).not.toHaveBeenCalled()
  })

  it('still stops the session when the recording cannot be stopped', async () => {
    put({ id: SENSOR, kind: 'part' })
    stopRecording.mockRejectedValue(new Error('The recording has already stopped.'))
    const { result } = mount([lone])
    await act(() => result.current.takeOffPart(SENSOR))
    await act(() => result.current.confirmTakeOff())

    expect(stoppedIds()).toEqual([lone.id])
    expect(result.current.error).toBe('The recording has already stopped.')
    expect(onRunStopped).not.toHaveBeenCalled()
  })
})

// Ruling D4.5 (R15): a camera's capture stops whenever its own part leaves, so a recorded camera
// is asked about even while its session goes on under another camera.
const RIG = uuid(50)
const HEAD = uuid(51)
const TAIL = uuid(52)
const CAM_VIEWS: PartView[] = [
  ...VIEWS,
  view(HEAD, RIG, 'head cam', 'Rig'),
  view(TAIL, RIG, 'tail cam', 'Rig')
]
const cams = (extra: Partial<BenchSession> = {}): BenchSession =>
  session(5, {
    provider: 'local_media',
    part_ids: [HEAD, TAIL],
    subject: subject('parts', RIG, [HEAD, TAIL]),
    ...extra
  })

describe('useBenchTakeOff: a recorded camera', () => {
  it('asks first for a recorded camera whose session goes on, and Keep it keeps the camera', async () => {
    put({ id: HEAD, kind: 'part' }, { id: TAIL, kind: 'part' })
    const { result } = mount([cams({ recording: recorded })], { views: CAM_VIEWS })
    await act(() => result.current.takeOffPart(HEAD))

    expect(result.current.confirm).toEqual({ name: 'head cam', last: false, video: true })
    expect(items()).toMatchObject([{ id: HEAD }, { id: TAIL }])
    act(() => result.current.keep())
    expect(result.current.confirm).toBeNull()
    expect(items()).toMatchObject([{ id: HEAD }, { id: TAIL }])
    expect(stopSession).not.toHaveBeenCalled()
    expect(stopRecording).not.toHaveBeenCalled()
  })

  it('takes the camera off on Take it off, the session and the recording going on', async () => {
    put({ id: HEAD, kind: 'part' }, { id: TAIL, kind: 'part' })
    const { result } = mount([cams({ recording: recorded })], { views: CAM_VIEWS })
    await act(() => result.current.takeOffPart(HEAD))
    await act(() => result.current.confirmTakeOff())

    expect(result.current.confirm).toBeNull()
    expect(items()).toMatchObject([{ id: TAIL }])
    expect(stopSession).not.toHaveBeenCalled()
    expect(stopRecording).not.toHaveBeenCalled()
  })

  it('asks for a recorded camera taken off with its robot', async () => {
    put({ id: RIG, kind: 'robot' }, { id: TAIL, kind: 'part' })
    const { result } = mount([cams({ recording: recorded })], { views: CAM_VIEWS })
    await act(() => result.current.takeOffItem(items()[0]))

    expect(result.current.confirm).toEqual({ name: 'Rig', last: false, video: true })
    expect(items()).toHaveLength(2)
  })

  it('does not ask for a camera that is not being recorded', async () => {
    put({ id: HEAD, kind: 'part' }, { id: TAIL, kind: 'part' })
    const { result } = mount([cams()], { views: CAM_VIEWS })
    await act(() => result.current.takeOffPart(HEAD))

    expect(result.current.confirm).toBeNull()
    expect(items()).toMatchObject([{ id: TAIL }])
  })

  it("does not ask for a camera a teammate's session records", async () => {
    put({ id: HEAD, kind: 'part' }, { id: TAIL, kind: 'part' })
    const theirs = cams({ recording: recorded, mine: false })
    const { result } = mount([theirs], { views: CAM_VIEWS })
    await act(() => result.current.takeOffPart(HEAD))

    expect(result.current.confirm).toBeNull()
    expect(items()).toMatchObject([{ id: TAIL }])
  })

  it("asks with the connection's line when the camera's session stops too", async () => {
    put({ id: HEAD, kind: 'part' })
    const lone = cams({
      recording: recorded,
      part_ids: [HEAD],
      subject: subject('parts', RIG, [HEAD])
    })
    const { result } = mount([lone], { views: CAM_VIEWS })
    await act(() => result.current.takeOffPart(HEAD))

    expect(result.current.confirm).toEqual({ name: 'head cam', last: true, video: false })
  })
})

describe('planTakeOff', () => {
  const model = (...list: BenchItemInput[]): { items: BenchItem[] } => ({
    items: list.map((input, n) => ({ ...input, via: 'menu', added_at: n }) as BenchItem)
  })

  it('names a robot item by its label and lists what leaves and what stays', () => {
    const bench = model({ id: ARM, kind: 'robot' }, { id: SENSOR, kind: 'part' })
    const arm = session(1, { subject: subject('robot', ARM) })
    const plan = planTakeOff(bench, { item: bench.items[0] }, VIEWS, [arm])

    expect(plan.removed).toEqual([ELBOW, WRIST])
    expect(plan.remaining).toEqual([SENSOR])
    expect(plan.stop).toEqual([arm])
    expect(plan).toMatchObject({ name: 'Arm', recorded: false, runIds: [] })
  })

  it('keeps a part that a session item still puts on the bench', () => {
    const feed = session(1, { part_ids: [SENSOR], subject: null })
    const bench = model({ id: SENSOR, kind: 'part' }, { id: feed.id, kind: 'session' })
    const plan = planTakeOff(bench, { partId: SENSOR }, VIEWS, [feed])

    expect(plan.removed).toEqual([])
    expect(plan.stop).toEqual([])
  })

  it('names a recorded connection by its subject when the part has no view', () => {
    const gone = uuid(99)
    const bench = model({ id: gone, kind: 'part' })
    const held = session(1, {
      part_ids: [gone],
      recording: recorded,
      subject: { kind: 'part', root_id: gone, name: 'servo A', part_ids: [gone] }
    })
    const plan = planTakeOff(bench, { partId: gone }, VIEWS, [held])

    expect(plan).toMatchObject({ name: 'servo A', recorded: true, runIds: [RUN] })
  })

  it('names a cad item by its CAD node name from the twin read, and stops nothing', () => {
    const cad = uuid(77)
    const bench = model({ id: cad, kind: 'cad' }, { id: ARM, kind: 'robot' })
    const names = new Map([[cad, 'Arm assembly']])
    const plan = planTakeOff(bench, { item: bench.items[0] }, VIEWS, [], undefined, names)

    expect(plan).toMatchObject({ name: 'Arm assembly', removed: [], stop: [], runIds: [] })
    expect(planTakeOff(bench, { item: bench.items[0] }, VIEWS, []).name).toBe('workspace')
  })
})
