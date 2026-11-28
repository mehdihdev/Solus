// SOLUSDEV-330 P5b D13 (rulings H1.4, H1.5): the take-off plans from the list with this screen's
// own recording laid over it, so a take-off straight after Record asks as it does once the list
// shows the recording. A camera's question also believes the camera's own stream.
import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { stopBenchSession, type BenchSession } from '../../../lib/api/resources'
import type { BenchItem, PartView } from '../benchScreen.types'
import { useBenchLayoutStore, type BenchItemInput } from '../layout/benchLayoutStore'
import { useCameraStreamStore, type CameraStreamEntry } from '../media/cameraStreamStore'
import type { CameraStreamState } from '../media/useCameraStream'
import { stopRun } from '../runs/runsApi'
import { withOwnRecording, type OwnRecording } from './benchOwnRecording'
import { planTakeOff, useBenchTakeOff, type TakeOffPlan } from './useBenchTakeOff'

vi.mock('../../../lib/api/resources', () => ({
  createBenchSession: vi.fn(),
  stopBenchSession: vi.fn()
}))
vi.mock('../runs/runsApi', () => ({ stopRun: vi.fn() }))
const stopSession = vi.mocked(stopBenchSession)
const stopRecording = vi.mocked(stopRun)

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = uuid(9000)
const SENSOR = uuid(20)
const RIG = uuid(50)
const HEAD = uuid(51)
const TAIL = uuid(52)
const RUN = uuid(700)
const T0 = '2026-11-18T10:00:00Z'

const view = (id: string, rootId: string, name: string, robot: string | null = null): PartView =>
  ({ entity_id: id, root_id: rootId, name, robot_name: robot, subassembly: null }) as PartView
const VIEWS: PartView[] = [
  view(SENSOR, SENSOR, 'load cell'),
  view(HEAD, RIG, 'head cam', 'Rig'),
  view(TAIL, RIG, 'tail cam', 'Rig')
]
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
const LONE = session(1, {
  part_ids: [SENSOR],
  subject: { kind: 'part', root_id: SENSOR, name: 'load cell', part_ids: [SENSOR] }
})
const CAMS = session(5, {
  provider: 'local_media',
  part_ids: [HEAD, TAIL],
  subject: { kind: 'parts', root_id: RIG, name: 'cams', part_ids: [HEAD, TAIL] }
})
const recorded = { run_id: RUN, started_at: T0 }
const own = (...sessions: BenchSession[]): OwnRecording => ({
  runId: RUN,
  startedAt: T0,
  sessionIds: sessions.map((s) => s.id)
})
const model = (...list: BenchItemInput[]): { items: BenchItem[] } => ({
  items: list.map((input, n) => ({ ...input, via: 'menu', added_at: n }) as BenchItem)
})

const LIVE: CameraStreamState = {
  stream: null,
  phase: 'live',
  link: 'open',
  fps: 15,
  width: 640,
  height: 360,
  behindMs: 200,
  lastFrameAt: 1_000,
  recording: false,
  encoderFailed: false
}
const entry = (recording: boolean): CameraStreamEntry => ({
  stream: { ...LIVE, recording },
  pick: null,
  choose: vi.fn(),
  forget: vi.fn()
})

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  useCameraStreamStore.setState({ entries: {} })
  useBenchLayoutStore.getState().open({ email: null, projectId: 'reset' })
  useBenchLayoutStore.getState().open({ email: 'ana@example.test', projectId: PROJECT })
})

describe('planTakeOff over the list with the own recording laid over it', () => {
  const facts = (
    plan: TakeOffPlan
  ): Pick<TakeOffPlan, 'recorded' | 'cameraRecorded' | 'runIds'> => ({
    recorded: plan.recorded,
    cameraRecorded: plan.cameraRecorded,
    runIds: plan.runIds
  })

  it('answers for the last part of a recorded connection as a list that carries it does', () => {
    const bench = model({ id: SENSOR, kind: 'part' })
    const target = { partId: SENSOR }
    const laid = withOwnRecording([LONE], own(LONE)) ?? []
    const carried = [{ ...LONE, recording: recorded }]

    expect(facts(planTakeOff(bench, target, VIEWS, laid))).toEqual(
      facts(planTakeOff(bench, target, VIEWS, carried))
    )
    expect(facts(planTakeOff(bench, target, VIEWS, laid))).toEqual({
      recorded: true,
      cameraRecorded: false,
      runIds: [RUN]
    })
    // From the list alone nothing is asked: the defect.
    expect(planTakeOff(bench, target, VIEWS, [LONE]).recorded).toBe(false)
  })

  it('answers for a recorded camera as a list that carries it does', () => {
    const bench = model({ id: HEAD, kind: 'part' }, { id: TAIL, kind: 'part' })
    const target = { partId: HEAD }
    const laid = withOwnRecording([CAMS], own(CAMS)) ?? []
    const carried = [{ ...CAMS, recording: recorded }]

    expect(facts(planTakeOff(bench, target, VIEWS, laid))).toEqual(
      facts(planTakeOff(bench, target, VIEWS, carried))
    )
    expect(planTakeOff(bench, target, VIEWS, laid).cameraRecorded).toBe(true)
    expect(planTakeOff(bench, target, VIEWS, [CAMS]).cameraRecorded).toBe(false)
  })
})

describe("planTakeOff and the camera's own stream", () => {
  const bench = model({ id: HEAD, kind: 'part' }, { id: TAIL, kind: 'part' })

  it('takes a leaving camera whose stream says it records as recorded, whatever the list says', () => {
    const plan = planTakeOff(bench, { partId: HEAD }, VIEWS, [CAMS], (id) => id === HEAD)

    expect(plan).toMatchObject({ cameraRecorded: true, recorded: false, runIds: [] })
  })

  it('does not count the stream of a camera that stays', () => {
    const plan = planTakeOff(bench, { partId: HEAD }, VIEWS, [CAMS], (id) => id === TAIL)
    expect(plan.cameraRecorded).toBe(false)
  })

  it('changes nothing without the reader', () => {
    expect(planTakeOff(bench, { partId: HEAD }, VIEWS, [CAMS]).cameraRecorded).toBe(false)
  })
})

describe("useBenchTakeOff reads the camera host's stream", () => {
  it('asks before taking off a camera whose stream records, the list naming no recording', async () => {
    useBenchLayoutStore.getState().addItems(
      [
        { id: HEAD, kind: 'part' },
        { id: TAIL, kind: 'part' }
      ],
      'menu'
    )
    useCameraStreamStore.setState({ entries: { [HEAD]: entry(true), [TAIL]: entry(false) } })
    const { result } = renderHook(() =>
      useBenchTakeOff({ projectId: PROJECT, views: VIEWS, sessions: [CAMS], refetchViews: vi.fn() })
    )
    await act(() => result.current.takeOffPart(HEAD))

    expect(result.current.confirm).toEqual({ name: 'head cam', last: false, video: true })
    expect(useBenchLayoutStore.getState().model.items.map((item) => item.id)).toEqual([HEAD, TAIL])
    expect(stopSession).not.toHaveBeenCalled()
    expect(stopRecording).not.toHaveBeenCalled()
  })

  it('takes a camera off at once when its stream does not record', async () => {
    useBenchLayoutStore.getState().addItems(
      [
        { id: HEAD, kind: 'part' },
        { id: TAIL, kind: 'part' }
      ],
      'menu'
    )
    useCameraStreamStore.setState({ entries: { [HEAD]: entry(false) } })
    const { result } = renderHook(() =>
      useBenchTakeOff({ projectId: PROJECT, views: VIEWS, sessions: [CAMS], refetchViews: vi.fn() })
    )
    await act(() => result.current.takeOffPart(HEAD))

    expect(result.current.confirm).toBeNull()
    expect(useBenchLayoutStore.getState().model.items.map((item) => item.id)).toEqual([TAIL])
  })
})
