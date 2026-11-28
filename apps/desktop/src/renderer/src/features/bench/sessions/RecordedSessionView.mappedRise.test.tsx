// SOLUSDEV-330 P6 review finding 9: a converted recording is open with a raw channel; SOL's
// `bench.map_channel` card for it is decided, the topics read again answer it mapped, so the view
// reads the run detail again (once per rise of the mapped count) and the newly mapped part's window
// appears. No read again on the first load, on an equal or a falling count, or after unmount.
// (A file of its own: the session view's main test file is at the project's line cap.)
import { act, cleanup, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { PendingConfirmation } from '../../../lib/api/solStream'
import { useAuthStore } from '../../../store/authStore'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { EMPTY_SESSION, useSolChatStore } from '../../sol/solChatStore'
import { BENCH_COPY } from '../benchCopy.constants'
import type { PartView } from '../benchScreen.types'
import { fetchPartViews } from '../data/benchPartViewsApi'
import { benchSampleRing } from '../data/benchSampleRing'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import {
  getRecordingTopics,
  type RecordingChannel,
  type RecordingTopics
} from '../recordings/recordingApi'
import {
  getRun,
  getRunWindow,
  type RunDetail,
  type RunOverviewRow,
  type RunSummary
} from '../runs/runsApi'
import { fetchTwinMesh, getRunTwin, getTwin } from '../twin/twinApi'
import { RecordedSessionView } from './RecordedSessionView'

vi.mock('../runs/runsApi', () => ({
  getRun: vi.fn(),
  getRunWindow: vi.fn(),
  regenerateWriteUp: vi.fn()
}))
vi.mock('../media/recordedFrames', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../media/recordedFrames')>()),
  fetchRecordedFrames: vi.fn(() => Promise.reject(new Error('no route in tests')))
}))
vi.mock('../recordings/recordingApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../recordings/recordingApi')>()),
  getRecordingTopics: vi.fn()
}))
vi.mock('../data/benchPartViewsApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../data/benchPartViewsApi')>()),
  fetchPartViews: vi.fn()
}))
vi.mock('../twin/twinApi', () => ({
  getRunTwin: vi.fn(),
  getTwin: vi.fn(),
  fetchTwinMesh: vi.fn()
}))

const STARTED = '2026-11-19T14:05:00.000Z'
const ENDED = '2026-11-19T14:10:00.000Z'
const IMU = '/imu/data'

const RUN: RunSummary = {
  id: 'run-1',
  robot_id: null,
  session_id: null,
  name: 'pick and place',
  origin: 'recorded',
  status: 'completed',
  started_at: STARTED,
  ended_at: ENDED,
  packet_count: 4,
  drop_count: 0,
  artifact_id: null,
  subject: { kind: 'recording', root_id: null, part_ids: [], source: 'recording' }
}

const overview = (deviceId: string, signal: string): RunOverviewRow => ({
  device_id: deviceId,
  signal,
  unit: null,
  count: 4,
  first_at: STARTED,
  last_at: ENDED,
  min: 0,
  max: 1,
  lo: [0],
  hi: [1]
})

const PART_A = { entity_id: 'part-a', name: 'servo A', device_id: 'dev-a' }
const PART_IMU = { entity_id: 'part-imu', name: 'imu', device_id: IMU }

function detailOf(parts: RunDetail['manifest']['parts']): RunDetail {
  return {
    summary: RUN,
    manifest: {
      schema_version: 3,
      robot_id: null,
      started_at: STARTED,
      packets: [],
      sensors: [],
      parts,
      snapshots: [],
      findings: [],
      devices: ['dev-a', IMU],
      overview_bucket_ms: 150_000,
      overview: [overview('dev-a', 'position'), overview(IMU, 'accel_x')],
      segments: []
    },
    recording: null,
    write_up: null
  }
}

function channel(deviceId: string, signal: string, partId: string | null): RecordingChannel {
  return {
    deviceId,
    topic: deviceId,
    type: 'sensor_msgs/msg/Imu',
    kind: 'scalar',
    count: 10,
    rateHz: 10,
    firstAt: STARTED,
    lastAt: ENDED,
    signals: [signal],
    reason: null,
    partId
  }
}

function topicsOf(aPart: string | null, imuPart: string | null): RecordingTopics {
  return {
    fileName: 'run_0412.mcap',
    format: 'mcap',
    durationMs: 300_000,
    rebased: false,
    channels: [channel('dev-a', 'position', aPart), channel(IMU, 'accel_x', imuPart)],
    channelsCut: 0,
    namesRefused: 0,
    messagesLate: 0,
    stop: null,
    judged: 'done',
    unchecked: 0,
    robotHintName: null,
    robotHintOverlap: 0,
    candidates: {}
  }
}

function view(id: string, name: string, signal: string): PartView {
  return {
    entity_id: id,
    name,
    model: null,
    root_id: id,
    robot_id: null,
    robot_name: null,
    robot_in_graph: null,
    in_graph: true,
    plain: false,
    device_keys: [`key-${id}`],
    channels: [
      {
        name: signal,
        unit: null,
        display: 'plot',
        range: null,
        role: null,
        declared: true,
        live: false
      }
    ],
    limits: [],
    bands: [],
    status: { kind: 'identifying', at: null, session_id: null },
    subassembly: null,
    cad_node_id: null,
    truncated: false
  }
}

const MAP_CARD: PendingConfirmation = {
  confirmationId: 'c1',
  tool: 'bench.map_channel',
  summary: 'Add one name the part answers to',
  preview: [{ label: 'imu', before: 'no part', after: `ros2 · ${IMU}` }]
}

function seedCards(confirmations: PendingConfirmation[]): void {
  const item = {
    id: 'm1',
    role: 'assistant' as const,
    content: '',
    citations: [],
    trace: [],
    pending: false,
    error: null,
    confirmations
  }
  useSolChatStore.setState({
    sessions: { p: { ...EMPTY_SESSION, conversationId: 'conv-1', items: [item] } }
  })
}

const getRunMock = vi.mocked(getRun)
const topicsMock = vi.mocked(getRecordingTopics)
const step = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
const settle = async (): Promise<void> => {
  for (let i = 0; i < 5; i += 1) await step(0)
}
/** The part windows the recorded view draws (the replay grid, `RecordedReplayWindows`). */
const partWindows = (container: HTMLElement): (string | undefined)[] => {
  const grid = container.querySelector(`[aria-label="${BENCH_COPY.session.drivenByRecording}"]`)
  return [...(grid?.querySelectorAll<HTMLElement>('[data-bench-part]') ?? [])].map(
    (s) => s.dataset.benchPart
  )
}

async function openWithRawImu(): Promise<HTMLElement> {
  const { container } = render(<RecordedSessionView projectId="p" run={RUN} />)
  await settle()
  return container
}

/** SOL's card is decided (it leaves the chat store): the topics are read again at once. */
async function decideCard(): Promise<void> {
  act(() => seedCards([]))
  await settle()
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.clearAllMocks()
  useBenchFindingFocusStore.getState().resetScope()
  useWorkspaceStore.getState().reset()
  useAuthStore.setState({ status: 'authenticated', user: { email: 'ana@example.test' } })
  seedCards([MAP_CARD])
  vi.mocked(getRunWindow).mockReturnValue(new Promise(() => {}))
  vi.mocked(fetchPartViews).mockResolvedValue({
    parts: [view('part-a', 'servo A', 'position'), view('part-imu', 'imu', 'accel_x')],
    complete: true
  })
  vi.mocked(getRunTwin).mockResolvedValue(null)
  vi.mocked(getTwin).mockResolvedValue({
    roots: [],
    bodies: [],
    joints: [],
    groups: [],
    bindings: [],
    links: [],
    syncedAt: null,
    cut: 0,
    pinned: false
  })
  vi.mocked(fetchTwinMesh).mockResolvedValue({})
  getRunMock
    .mockResolvedValueOnce(detailOf([PART_A]))
    .mockResolvedValue(detailOf([PART_A, PART_IMU]))
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  benchSampleRing.reset()
  useSolChatStore.setState({ sessions: {} })
})

describe('RecordedSessionView: a channel newly mapped in an open recording', () => {
  it("reads the run detail again and shows the newly mapped part's window", async () => {
    topicsMock
      .mockResolvedValueOnce(topicsOf('part-a', null))
      .mockResolvedValue(topicsOf('part-a', 'part-imu'))
    const container = await openWithRawImu()
    expect(partWindows(container)).toEqual(['part-a'])
    expect(getRunMock).toHaveBeenCalledTimes(1)

    await decideCard()
    expect(topicsMock).toHaveBeenCalledTimes(2)
    await step(1000)
    await settle()
    expect(getRunMock).toHaveBeenCalledTimes(2)
    expect(partWindows(container)).toEqual(['part-a', 'part-imu'])
    await step(30_000)
    expect(getRunMock).toHaveBeenCalledTimes(2)
  })

  it('reads the detail once on the first load, and not again for an equal count', async () => {
    topicsMock.mockResolvedValue(topicsOf('part-a', null))
    const container = await openWithRawImu()
    await decideCard()
    for (let i = 0; i < 4; i += 1) await step(2000)
    expect(topicsMock.mock.calls.length).toBeGreaterThan(2)
    expect(getRunMock).toHaveBeenCalledTimes(1)
    expect(partWindows(container)).toEqual(['part-a'])
  })

  it('does not read the detail again for a count that falls', async () => {
    topicsMock
      .mockResolvedValueOnce(topicsOf('part-a', null))
      .mockResolvedValue(topicsOf(null, null))
    await openWithRawImu()
    await decideCard()
    await step(5000)
    expect(topicsMock.mock.calls.length).toBeGreaterThan(1)
    expect(getRunMock).toHaveBeenCalledTimes(1)
  })

  it('reads nothing after unmount, though a rise asked a read', async () => {
    topicsMock
      .mockResolvedValueOnce(topicsOf('part-a', null))
      .mockResolvedValue(topicsOf('part-a', 'part-imu'))
    render(<RecordedSessionView projectId="p" run={RUN} />)
    await step(0)
    await step(0)
    await decideCard()
    expect(topicsMock).toHaveBeenCalledTimes(2)
    expect(getRunMock).toHaveBeenCalledTimes(1)
    cleanup()
    await step(30_000)
    expect(getRunMock).toHaveBeenCalledTimes(1)
    expect(topicsMock).toHaveBeenCalledTimes(2)
  })
})

// Finding 2 of the P6 review, round 2: paused at the playhead, the newly mapped part is read
// there, so its window holds values without a seek or Replay.
function answerWindows(): void {
  vi.mocked(getRunWindow).mockImplementation(async (_p, _id, ask) => {
    const imu = ask.partIds[0] === 'part-imu'
    return {
      from_ms: ask.fromMs ?? 0,
      to_ms: ask.toMs ?? 0,
      bucket_ms: 8,
      source: 'recording',
      truncated: false,
      t0: null,
      series: [
        {
          part_id: ask.partIds[0],
          device_id: imu ? IMU : 'dev-a',
          signal: imu ? 'accel_x' : 'position',
          unit: null,
          t_ms: [0, 100],
          lo: [1, 2],
          hi: [3, 4]
        }
      ]
    }
  })
}

describe('RecordedSessionView: a part newly mapped at a paused playhead', () => {
  it('reads the newly mapped part at the paused playhead, so its window holds values', async () => {
    answerWindows()
    topicsMock
      .mockResolvedValueOnce(topicsOf('part-a', null))
      .mockResolvedValue(topicsOf('part-a', 'part-imu'))
    const container = await openWithRawImu()
    await step(1000)
    await settle()
    const asked = (): string[] =>
      vi.mocked(getRunWindow).mock.calls.map(([, , ask]) => ask.partIds[0])
    expect(asked()).toEqual(['part-a'])

    await decideCard()
    await step(1000)
    await settle()
    expect(partWindows(container)).toEqual(['part-a', 'part-imu'])
    expect(asked()).toContain('part-imu')
    const imuWindow = container.querySelector<HTMLElement>('[data-bench-part="part-imu"]')
    expect(imuWindow?.textContent).not.toContain(BENCH_COPY.state.noDataYet('accel_x'))
  })
})
