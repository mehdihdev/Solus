// SOLUSDEV-330 P4-14: the replayed windows (spec 1.15 V7). The run's visible parts get windows from
// `layoutBenchWindows`; a part with no visible view gets none; no raw channels or Topology window
// opens; footers read `Driven by the recording`; a paused replay never reads `last data … ago` or
// `no data yet` for a part the ring holds; the live bench's windows outside the providers still
// go stale after `RING_STALE_MS`.
import { act, render, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { BenchRealtimeContext, type BenchRealtimeData } from '../BenchRealtime'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchPart, PartView, PartViewChannel } from '../benchScreen.types'
import { fetchPartViews } from '../data/benchPartViewsApi'
import {
  benchSampleRing,
  createBenchSampleRing,
  RING_STALE_MS,
  type BenchSampleRing
} from '../data/benchSampleRing'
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
  type RunSubject,
  type RunSummary,
  type SensorReference
} from '../runs/runsApi'
import { ActuatorsGroupWindow } from '../windows/ActuatorsGroupWindow'
import type { Twin } from '../twin/twin.types'
import { fetchTwinMesh, getRunTwin, getTwin } from '../twin/twinApi'
import { ScalarWindow } from '../windows/ScalarWindow'
import { RecordedReplayWindows } from './RecordedReplayWindows'
import { RecordedSessionView } from './RecordedSessionView'

const seen = vi.hoisted(() => ({
  contexts: [] as unknown[],
  props: [] as unknown[],
  scans: [] as unknown[]
}))
vi.mock('../windows/LidarWindow', async () => {
  const { createElement, useContext } = await import('react')
  const { RecordedScanContext } = await import('../media/recordedScanPlayback')
  return {
    LidarWindow: (props: { part: { partId: string } }) => {
      seen.scans.push(useContext(RecordedScanContext))
      return createElement('section', {
        'data-bench-part': props.part.partId,
        'data-kind': 'lidar'
      })
    }
  }
})
vi.mock('../windows/CameraWindow', async () => {
  const { createElement, useContext } = await import('react')
  const { RecordedVideoContext } = await import('../media/recordedVideoPlayback')
  return {
    CameraWindow: (props: { part: { partId: string } }) => {
      seen.contexts.push(useContext(RecordedVideoContext))
      seen.props.push(props)
      return createElement('section', {
        'data-bench-part': props.part.partId,
        'data-kind': 'camera'
      })
    }
  }
})
vi.mock('../windows/CamerasGroupWindow', async () => {
  const { createElement } = await import('react')
  return {
    CamerasGroupWindow: (props: { cameras: Array<{ part: { partId: string } }> }) => {
      seen.props.push(props)
      return createElement('section', { 'data-bench-part': 'group', 'data-kind': 'cameras' })
    }
  }
})
vi.mock('../data/benchPartViewsApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../data/benchPartViewsApi')>()),
  fetchPartViews: vi.fn()
}))
vi.mock('../recordings/recordingApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../recordings/recordingApi')>()),
  getRecordingTopics: vi.fn()
}))
vi.mock('../runs/runsApi', () => ({
  getRun: vi.fn(),
  getRunWindow: vi.fn(),
  regenerateWriteUp: vi.fn()
}))
const readViews = vi.mocked(fetchPartViews)
vi.mock('../twin/twinApi', () => ({
  getRunTwin: vi.fn(),
  getTwin: vi.fn(),
  fetchTwinMesh: vi.fn()
}))
const ROOT = { id: 'cad-1', name: 'Arm', kind: 'cad', robotId: null, sceneModelId: null } as const
const BODY = { cadNodeId: 'node-1', name: 'elbow', rootId: 'cad-1', reason: null, jointId: null }
const PLACE = { groupId: null, parentBody: null, bboxMinM: null, bboxMaxM: null }
const MESH_REF = { meshId: 'mesh-1', key: 'k', status: 'ready', triangles: 1 } as const
const MATRIX = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
const ELBOW = { ...BODY, ...PLACE, matrix: MATRIX, mesh: MESH_REF, linkedPartId: 'part-a' }
const LISTS = { joints: [], groups: [], bindings: [], links: [], syncedAt: null, cut: 0 }
const TWIN: Twin = { ...LISTS, roots: [ROOT], bodies: [ELBOW], pinned: true }

const STARTED = '2026-11-19T14:05:00.000Z'
const T0 = Date.parse(STARTED)

const channel = (name: string, unit: string | null): PartViewChannel => ({
  name,
  unit,
  display: 'plot',
  range: null,
  role: null,
  declared: true,
  live: false
})

function view(id: string, name: string, channels: PartViewChannel[]): PartView {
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
    channels,
    limits: [],
    bands: [],
    status: { kind: 'identifying', at: null, session_id: null },
    subassembly: null,
    cad_node_id: null,
    truncated: false
  }
}

const overview = (deviceId: string, signal: string): RunOverviewRow => ({
  device_id: deviceId,
  signal,
  unit: null,
  count: 4,
  first_at: STARTED,
  last_at: STARTED,
  min: 0,
  max: 1,
  lo: [0],
  hi: [1]
})

type Part = { entity_id: string; name: string; device_id: string }

function detailOf(parts: Part[], rows: ReturnType<typeof overview>[]): RunDetail {
  return {
    summary: {
      id: 'run-1',
      robot_id: null,
      session_id: null,
      name: 'pick and place',
      origin: 'live',
      status: 'completed',
      started_at: STARTED,
      ended_at: new Date(T0 + 60_000).toISOString(),
      packet_count: 4,
      drop_count: 0,
      artifact_id: null
    },
    manifest: {
      schema_version: 3,
      robot_id: null,
      started_at: STARTED,
      packets: [],
      sensors: [],
      parts,
      snapshots: [],
      devices: [...parts.map((p) => p.device_id), 'dev-raw'],
      overview_bucket_ms: 1000,
      overview: rows
    }
  }
}

const PARTS: Part[] = [
  { entity_id: 'part-a', name: 'servo A', device_id: 'dev-a' },
  { entity_id: 'part-b', name: 'servo B', device_id: 'dev-b' },
  { entity_id: 'part-c', name: 'board temp', device_id: 'dev-c' }
]
const DETAIL = detailOf(PARTS, [
  overview('dev-a', 'position'),
  overview('dev-b', 'position'),
  overview('dev-c', 'temperature'),
  overview('dev-raw', 'x')
])
const VIEW_A = view('part-a', 'servo A', [channel('position', 'deg')])
const VIEW_C = view('part-c', 'board temp', [channel('temperature', 'degC')])
const VIEW_LIVE = view('part-live', 'live sensor', [channel('temperature', 'degC')])

const frame = (deviceId: string, partId: string, signal: string): BenchDeviceRecent => ({
  device_id: deviceId,
  resolved_entity_id: partId,
  signals: [{ signal, points: [{ timestamp: new Date(T0 + 400).toISOString(), value: 2 }] }]
})

function runRing(): BenchSampleRing {
  const ring = createBenchSampleRing()
  ring.ingest(
    'replay:run-1',
    [frame('dev-a', 'part-a', 'position'), frame('dev-c', 'part-c', 'temperature')],
    Date.now()
  )
  return ring
}

const liveRealtime = (devices: BenchDeviceRecent[]): BenchRealtimeData => ({
  project: 'p',
  ready: true,
  blocked: false,
  clock: 0,
  devices,
  receivedAt: 0,
  focused: null,
  events: [],
  eventsFailed: false
})

const LIVE_PART: BenchPart = {
  partId: 'part-live',
  itemId: 'part-live',
  addedAt: 1,
  view: VIEW_LIVE,
  kind: 'scalar'
}

const flush = (): Promise<void> => act(async () => {})
const sections = (root: HTMLElement): HTMLElement[] => [
  ...root.querySelectorAll<HTMLElement>('[data-bench-part]')
]

beforeEach(() => {
  vi.clearAllMocks()
  useWorkspaceStore.getState().reset()
  useAuthStore.setState({ status: 'authenticated', user: { email: 'ana@example.test' } })
  readViews.mockResolvedValue({ parts: [VIEW_A, VIEW_C, VIEW_LIVE], complete: true })
  vi.mocked(getRunTwin).mockResolvedValue(null)
  vi.mocked(getTwin).mockResolvedValue({ ...TWIN, roots: [], bodies: [], pinned: false })
  vi.mocked(fetchTwinMesh).mockResolvedValue({ k: { vertices: [0, 0, 0, 1, 0, 0, 0, 1, 0] } })
})

afterEach(() => {
  vi.useRealTimers()
  benchSampleRing.reset()
})

describe('RecordedReplayWindows: the layout', () => {
  it("lays out the run's visible parts with the bench's layout and nothing for a part with no view", async () => {
    const { container } = render(
      <RecordedReplayWindows projectId="p" detail={DETAIL} ring={runRing()} playheadMs={0} />
    )
    await flush()
    expect(readViews).toHaveBeenCalledWith('p')
    const shown = sections(container)
    expect(shown.map((s) => s.dataset.benchPart)).toEqual(['part-a', 'part-c'])
    // The layout's row (actuator 3, scalar 2, the add tile closing it) widens the scalar to 3.
    expect(shown.map((s) => [s.dataset.kind, s.dataset.span])).toEqual([
      ['actuator', '3'],
      ['scalar', '3']
    ])
    expect(container.textContent).not.toContain('servo B')
  })

  it('opens no raw channels, Topology or add window, and an actuator group for two servos', async () => {
    const both = view('part-b', 'servo B', [channel('position', 'deg')])
    readViews.mockResolvedValue({ parts: [VIEW_A, both], complete: true })
    const { container } = render(
      <RecordedReplayWindows projectId="p" detail={DETAIL} ring={runRing()} playheadMs={0} />
    )
    await flush()
    const kinds = sections(container).map((s) => s.dataset.kind)
    expect(kinds).toEqual(['actuators'])
    expect(container.querySelector('[data-kind="raw"], [data-kind="topology"]')).toBeNull()
    expect(container.querySelector('[data-span="6"]')).toBeNull()
  })
})

const held = (deviceKey: string, signal: string): BenchDeviceRecent => ({
  device_id: deviceKey,
  resolved_entity_id: null,
  signals: [{ signal, points: [{ timestamp: new Date(T0).toISOString(), value: 1 }] }]
})
const optionsOf = (section: HTMLElement | undefined): string[] =>
  [...(section?.querySelectorAll('option') ?? [])].map((o) => o.value)

describe('RecordedReplayWindows: the signals a window lists', () => {
  it('lists the run ring’s signals under replay, never one only the live ring holds', async () => {
    benchSampleRing.ingest('live', [held('key-part-c', 'live_only')], Date.now())
    const ring = runRing()
    ring.ingest('replay:run-1', [held('key-part-c', 'recorded_only')], Date.now())
    const { container } = render(
      <RecordedReplayWindows projectId="p" detail={DETAIL} ring={ring} playheadMs={0} />
    )
    await flush()

    const replayC = sections(container).find((s) => s.dataset.benchPart === 'part-c')
    expect(optionsOf(replayC)).toContain('recorded_only')
    expect(optionsOf(replayC)).not.toContain('live_only')
  })

  it('still lists the live ring’s signals for a live window', async () => {
    benchSampleRing.ingest('live', [held('key-part-live', 'live_only')], Date.now())
    const connected = { kind: 'connected', at: null, session_id: null } as const
    const part = { ...LIVE_PART, view: { ...VIEW_LIVE, status: connected } }
    const { container } = render(
      <BenchRealtimeContext.Provider value={liveRealtime([])}>
        <ScalarWindow
          part={part}
          span={2}
          check={undefined}
          link={null}
          findings={[]}
          pick={undefined}
          onPick={vi.fn()}
          mountedAt={0}
        />
      </BenchRealtimeContext.Provider>
    )
    await flush()

    expect(optionsOf(sections(container)[0])).toContain('live_only')
  })
})

describe('RecordedReplayWindows: the quantities an actuators group lists', () => {
  const VIEW_B = view('part-b', 'servo B', [channel('position', 'deg')])
  const actuators = (root: HTMLElement): HTMLElement | undefined =>
    root.querySelector<HTMLElement>('[data-kind="actuators"]') ?? undefined

  it('lists no quantity only the live ring holds in a replayed actuators group', async () => {
    readViews.mockResolvedValue({ parts: [VIEW_A, VIEW_B], complete: true })
    benchSampleRing.ingest('live', [held('key-part-a', 'live_only')], Date.now())
    const { container } = render(
      <RecordedReplayWindows projectId="p" detail={DETAIL} ring={runRing()} playheadMs={0} />
    )
    await flush()

    expect(optionsOf(actuators(container))).toContain('position')
    expect(optionsOf(actuators(container))).not.toContain('live_only')
  })

  it('still lists the live ring’s quantities in a live actuators group', async () => {
    benchSampleRing.ingest('live', [held('key-part-a', 'live_only')], Date.now())
    const asPart = (v: PartView, addedAt: number): BenchPart => ({
      partId: v.entity_id,
      itemId: v.entity_id,
      addedAt,
      view: v,
      kind: 'actuator'
    })
    const { container } = render(
      <BenchRealtimeContext.Provider value={liveRealtime([])}>
        <ActuatorsGroupWindow
          parts={[asPart(VIEW_A, 1), asPart(VIEW_B, 2)]}
          groups={[{ id: null, name: '', partIds: ['part-a', 'part-b'] }]}
          span={6}
          checks={new Map()}
          findingsByPart={new Map()}
          pick={undefined}
          onPick={vi.fn()}
          mountedAt={0}
        />
      </BenchRealtimeContext.Provider>
    )
    await flush()

    expect(optionsOf(actuators(container))).toContain('live_only')
  })
})

describe('RecordedReplayWindows: driven by the recording', () => {
  it('reads every footer as driven by the recording', async () => {
    const { container } = render(
      <RecordedReplayWindows projectId="p" detail={DETAIL} ring={runRing()} playheadMs={0} />
    )
    await flush()
    const footers = [...container.querySelectorAll('.bench-window__footer')].map(
      (f) => f.textContent
    )
    expect(footers).toEqual([
      BENCH_COPY.session.drivenByRecording,
      BENCH_COPY.session.drivenByRecording
    ])
  })

  it('never reads last data or no data yet for a held part while paused, and leaves live windows alone', async () => {
    vi.useFakeTimers({
      toFake: ['setTimeout', 'setInterval', 'clearTimeout', 'clearInterval', 'Date']
    })
    benchSampleRing.ingest('live', [frame('dev-live', 'part-live', 'temperature')], Date.now())
    const { container } = render(
      <>
        <RecordedReplayWindows projectId="p" detail={DETAIL} ring={runRing()} playheadMs={0} />
        <BenchRealtimeContext.Provider
          value={liveRealtime([frame('dev-live', 'part-live', 'temperature')])}
        >
          <ScalarWindow
            part={LIVE_PART}
            span={2}
            check={undefined}
            link={null}
            findings={[]}
            pick={undefined}
            onPick={vi.fn()}
            mountedAt={0}
          />
        </BenchRealtimeContext.Provider>
      </>
    )
    await flush()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000)
    })
    const [replayA, replayC, live] = sections(container)
    for (const replayed of [replayA, replayC]) {
      expect(replayed.textContent).not.toMatch(/last data/)
      expect(replayed.textContent).not.toMatch(/no data yet/)
      expect(replayed.hasAttribute('data-stale')).toBe(false)
    }
    expect(replayA.textContent).not.toContain(BENCH_COPY.state.noDataYet('position'))
    expect(live.dataset.benchPart).toBe('part-live')
    expect(live.hasAttribute('data-stale')).toBe(true)
    expect(live.textContent).toMatch(/last data/)
    expect(live.textContent).not.toContain(BENCH_COPY.session.drivenByRecording)
    expect(RING_STALE_MS).toBeLessThan(10_000)
  })

  it('reads no data yet in replay for a part the ring holds nothing of', async () => {
    const empty = createBenchSampleRing()
    const { container } = render(
      <RecordedReplayWindows projectId="p" detail={DETAIL} ring={empty} playheadMs={0} />
    )
    await flush()
    const [replayA] = sections(container)
    expect(replayA.textContent).toContain(BENCH_COPY.state.noDataYet('position'))
    expect(replayA.textContent).toContain(BENCH_COPY.session.drivenByRecording)
  })
})

describe('RecordedReplayWindows: the Replay button of the session view', () => {
  it('opens the windows above the session line, plays them from the recording and pauses', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'setInterval', 'clearTimeout', 'clearInterval'] })
    vi.mocked(getRun).mockResolvedValue(DETAIL)
    vi.mocked(getRunWindow).mockImplementation(async (_p, _id, ask) => ({
      from_ms: ask.fromMs ?? 0,
      to_ms: ask.toMs ?? 0,
      bucket_ms: 8,
      source: 'recording',
      truncated: false,
      t0: null,
      series: [
        {
          part_id: ask.partIds[0],
          device_id: ask.partIds[0] === 'part-a' ? 'dev-a' : 'dev-c',
          signal: ask.partIds[0] === 'part-a' ? 'position' : 'temperature',
          unit: null,
          t_ms: [0, 100],
          lo: [1, 2],
          hi: [3, 4]
        }
      ]
    }))
    const { container, getByRole } = render(
      <RecordedSessionView projectId="p" run={DETAIL.summary} />
    )
    await flush()
    expect(sections(container)).toEqual([])

    await act(async () => getByRole('button', { name: BENCH_COPY.session.replay }).click())
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300)
    })
    const [replayA] = sections(container)
    expect(replayA.dataset.benchPart).toBe('part-a')
    const line = container.querySelector('.recorded-session__line')
    expect(line && replayA.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING
    )
    expect(replayA.textContent).not.toMatch(/no data yet/)
    expect(vi.mocked(getRunWindow).mock.calls[0][2]).toMatchObject({ fromMs: 0, points: 2000 })

    await act(async () => getByRole('button', { name: BENCH_COPY.session.pause }).click())
    expect(getByRole('button', { name: BENCH_COPY.session.replay })).toBeTruthy()
    expect(sections(container).map((s) => s.dataset.benchPart)).toEqual(['part-a', 'part-c'])
  })
})

// SOLUSDEV-330 P5-16 RV1: the replay provides the run's video to its windows; a camera part
// replays in a camera window (two in the Cameras window). A window has no email and no session
// of its own: a live capture is the camera host's (review ruling D1.1).
const camChannel = (): PartViewChannel => ({ ...channel('frame', null), display: 'video' })
const CAM_PARTS: Part[] = [
  { entity_id: 'cam-1', name: 'front cam', device_id: 'key-cam-1' },
  { entity_id: 'cam-2', name: 'rear cam', device_id: 'key-cam-2' }
]
const camSensor = (
  artifactId: string,
  deviceId: string,
  kind: 'camera' | 'lidar' = 'camera'
): SensorReference => ({
  artifact_id: artifactId,
  timestamp: STARTED,
  kind,
  device_id: deviceId,
  segment: { from_at: STARTED, to_at: STARTED, codec: 'avc1.42E01F', producer: 'solus-desktop' }
})
const SENSORS = [camSensor('v1', 'key-cam-1'), camSensor('l1', 'key-cam-1', 'lidar')]

function cameraDetail(parts: Part[]): RunDetail {
  const detail = detailOf(parts, [overview('key-cam-1', 'brightness')])
  return { ...detail, manifest: { ...detail.manifest, sensors: SENSORS } }
}

interface CameraSeen {
  part: { partId: string }
  projectId: string
}

describe('RecordedReplayWindows: cameras', () => {
  beforeEach(() => {
    seen.contexts.length = 0
    seen.props.length = 0
  })

  it('renders a camera window with no email or session and gives it the run’s video', async () => {
    readViews.mockResolvedValue({
      parts: [view('cam-1', 'front cam', [camChannel(), channel('brightness', '%')])],
      complete: true
    })
    const detail = cameraDetail(CAM_PARTS.slice(0, 1))
    const { container, rerender } = render(
      <RecordedReplayWindows projectId="p" detail={detail} ring={runRing()} playheadMs={4200} />
    )
    await flush()

    expect(sections(container).map((s) => s.dataset.kind)).toEqual(['camera'])
    expect(seen.props.at(-1)).toMatchObject({ projectId: 'p' })
    expect(seen.props.at(-1)).not.toHaveProperty('email')
    expect(seen.props.at(-1)).not.toHaveProperty('sessionId')
    expect((seen.props.at(-1) as CameraSeen).part.partId).toBe('cam-1')
    expect(seen.contexts.at(-1)).toEqual({
      projectId: 'p',
      runId: 'run-1',
      startedAt: STARTED,
      sensors: SENSORS,
      playheadMs: 4200
    })
    rerender(
      <RecordedReplayWindows projectId="p" detail={detail} ring={runRing()} playheadMs={5000} />
    )
    expect(seen.contexts.at(-1)).toMatchObject({ playheadMs: 5000 })
  })

  it('renders two camera parts in one Cameras window, each with no email or session of its own', async () => {
    readViews.mockResolvedValue({
      parts: [
        view('cam-1', 'front cam', [camChannel()]),
        view('cam-2', 'rear cam', [camChannel()])
      ],
      complete: true
    })
    const { container } = render(
      <RecordedReplayWindows
        projectId="p"
        detail={cameraDetail(CAM_PARTS)}
        ring={runRing()}
        playheadMs={0}
      />
    )
    await flush()

    expect(sections(container).map((s) => s.dataset.kind)).toEqual(['cameras'])
    const group = seen.props.at(-1) as { cameras: CameraSeen[] }
    expect(group.cameras.map((c) => [c.part.partId, c.projectId])).toEqual([
      ['cam-1', 'p'],
      ['cam-2', 'p']
    ])
    expect(group.cameras.every((c) => !('email' in c) && !('sessionId' in c))).toBe(true)
  })
})

describe('RecordedReplayWindows: a live camera', () => {
  it('leaves a live camera window outside the replay reading no video', async () => {
    seen.contexts.length = 0
    const { CameraWindow } = await import('../windows/CameraWindow')
    const part: BenchPart = {
      partId: 'cam-1',
      itemId: 'cam-1',
      addedAt: 1,
      view: view('cam-1', 'front cam', [camChannel()]),
      kind: 'camera'
    }
    render(
      <CameraWindow
        part={part}
        span={2}
        check={undefined}
        link={null}
        findings={[]}
        pick={undefined}
        onPick={vi.fn()}
        mountedAt={0}
        projectId="p"
      />
    )
    expect(seen.contexts.at(-1)).toBeNull()
  })
})

// SOLUSDEV-330 P6-24 (spec 1.15 "The scans route"): a lidar part replays in its lidar window under
// the recording, inside the scan provider: the run's sensors and playhead, and the converted
// recording's channels from the topics read (none for any other run).
const LIDAR_PARTS: Part[] = [{ entity_id: 'lid-1', name: 'front lidar', device_id: 'key-lid-1' }]
const LIDAR_SENSORS = [camSensor('l1', 'key-lid-1', 'lidar')]
const scanChannel = (): PartViewChannel => ({ ...channel('scan', null), display: 'scan' })

describe('RecordedReplayWindows: lidars', () => {
  const TOPICS: RecordingTopics = {
    fileName: 'bench.mcap',
    format: 'mcap',
    durationMs: 60_000,
    rebased: false,
    channels: [
      {
        deviceId: 'key-lid-1',
        topic: '/scan',
        type: 'sensor_msgs/msg/LaserScan',
        kind: 'lidar',
        count: 120,
        rateHz: 10,
        firstAt: STARTED,
        lastAt: STARTED,
        signals: [],
        reason: null,
        partId: 'lid-1'
      }
    ],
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

  function lidarDetail(): RunDetail {
    const detail = detailOf(LIDAR_PARTS, [overview('key-lid-1', 'closest_range')])
    return { ...detail, manifest: { ...detail.manifest, sensors: LIDAR_SENSORS } }
  }

  beforeEach(() => {
    seen.scans.length = 0
    readViews.mockResolvedValue({
      parts: [view('lid-1', 'front lidar', [scanChannel(), channel('closest_range', 'm')])],
      complete: true
    })
  })

  it('gives a lidar part its window under the recording, with the run’s scans', async () => {
    const { container } = render(
      <RecordedReplayWindows
        projectId="p"
        detail={lidarDetail()}
        ring={runRing()}
        playheadMs={4200}
        recording={TOPICS}
      />
    )
    await flush()

    expect(sections(container).map((s) => [s.dataset.kind, s.dataset.benchPart])).toEqual([
      ['lidar', 'lid-1']
    ])
    expect(seen.scans.at(-1)).toEqual({
      projectId: 'p',
      runId: 'run-1',
      startedAt: STARTED,
      sensors: LIDAR_SENSORS,
      playheadMs: 4200,
      channels: TOPICS.channels
    })
  })

  it('provides no channels for a run that is not a converted recording', async () => {
    render(
      <RecordedReplayWindows projectId="p" detail={lidarDetail()} ring={runRing()} playheadMs={0} />
    )
    await flush()
    expect(seen.scans.at(-1)).toMatchObject({ channels: [] })
  })
})

// SOLUSDEV-330 P6-25: the part views' read key holds the recording's mapped count, so a channel
// newly mapped (the topics read again after `bench.map_channel`) reads the part views again.
const recorded = (deviceId: string, partId: string | null): RecordingChannel => ({
  deviceId,
  topic: deviceId,
  type: 'sensor_msgs/msg/JointState',
  kind: 'scalar' as const,
  count: 10,
  rateHz: 10,
  firstAt: STARTED,
  lastAt: STARTED,
  signals: ['position'],
  reason: null,
  partId
})
const BAG_TOPICS: RecordingTopics = {
  fileName: 'bench.db3',
  format: 'ros2_db3',
  durationMs: 60_000,
  rebased: false,
  channels: [recorded('dev-a', 'part-a'), recorded('dev-raw', null)],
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

describe('RecordedReplayWindows: the part views of a converted recording', () => {
  const TOPICS = BAG_TOPICS

  it('reads the part views again when the topics read shows a newly mapped channel', async () => {
    const props = { projectId: 'p', detail: DETAIL, ring: runRing(), playheadMs: 0 }
    const { rerender } = render(<RecordedReplayWindows {...props} recording={TOPICS} />)
    await flush()
    expect(readViews).toHaveBeenCalledTimes(1)

    // The same mapped count in a new answer (a read again that changed nothing): no new read.
    rerender(<RecordedReplayWindows {...props} recording={{ ...TOPICS }} />)
    await flush()
    expect(readViews).toHaveBeenCalledTimes(1)

    const mapped = [recorded('dev-a', 'part-a'), recorded('dev-raw', 'part-c')]
    rerender(<RecordedReplayWindows {...props} recording={{ ...TOPICS, channels: mapped }} />)
    await flush()
    expect(readViews).toHaveBeenCalledTimes(2)
  })

  it('shows a converted run’s part windows on open, before Replay, with its topics', async () => {
    const lidar = { ...recorded('key-lid-1', 'lid-1'), topic: '/scan', kind: 'lidar' as const }
    const topics = { ...TOPICS, channels: [...TOPICS.channels, lidar] }
    vi.mocked(getRecordingTopics).mockResolvedValue(topics)
    const lidarView = view('lid-1', 'front lidar', [scanChannel(), channel('closest_range', 'm')])
    readViews.mockResolvedValue({ parts: [VIEW_A, lidarView], complete: true })
    const subject: RunSubject = {
      kind: 'recording',
      root_id: null,
      part_ids: [],
      source: 'recording'
    }
    const base = detailOf([PARTS[0], ...LIDAR_PARTS], [overview('dev-a', 'position')])
    const summary: RunSummary = { ...base.summary, origin: 'recorded', subject }
    vi.mocked(getRun).mockResolvedValue({
      ...base,
      summary,
      manifest: { ...base.manifest, sensors: LIDAR_SENSORS }
    })
    vi.mocked(getRunWindow).mockReturnValue(new Promise(() => {}))
    const { container, getByRole } = render(<RecordedSessionView projectId="p" run={summary} />)
    const grid = (): HTMLElement =>
      container.querySelector(`[aria-label="${BENCH_COPY.session.drivenByRecording}"]`) ?? container
    await waitFor(() =>
      expect(sections(grid()).map((s) => s.dataset.benchPart)).toEqual(['part-a', 'lid-1'])
    )
    expect(getByRole('button', { name: BENCH_COPY.session.replay })).toHaveAttribute(
      'aria-pressed',
      'false'
    )
    expect(seen.scans.at(-1)).toMatchObject({ channels: topics.channels })
    // The scrubber sits under the windows (`RunScrubber`).
    const bar = container.querySelector('.run-scrubber') as HTMLElement
    expect(grid().compareDocumentPosition(bar) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })
})
