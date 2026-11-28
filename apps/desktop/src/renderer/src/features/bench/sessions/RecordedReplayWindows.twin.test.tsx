// SOLUSDEV-330 P8-18: the Digital twin in a recorded session. The run's pin is drawn from its ring
// and meshes; with no pin, today's twin and `noPin`; a body's 10 s age is measured against the
// playhead (A9: the replay's clock), so its line and dimmed state follow the ring and the playhead.
import { act, render, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import type { PartView, PartViewChannel } from '../benchScreen.types'
import { fetchPartViews } from '../data/benchPartViewsApi'
import {
  benchSampleRing,
  createBenchSampleRing,
  type BenchSampleRing
} from '../data/benchSampleRing'
import type { RunDetail, RunOverviewRow } from '../runs/runsApi'
import { publishSceneDeviceIds } from '../scene/sceneDeviceIds'
import type { Twin } from '../twin/twin.types'
import { fetchTwinMesh, getRunTwin, getTwin } from '../twin/twinApi'
import { TWIN_COPY } from '../twin/twinCopy.constants'
import type { TwinStates } from '../twin/twinStates'
import { RecordedReplayWindows } from './RecordedReplayWindows'

const seen = vi.hoisted(() => ({ states: [] as unknown[] }))
vi.mock('../twin/TwinViewer', () => ({
  TwinViewer: (props: { states: unknown }) => {
    seen.states.push(props.states)
    return null
  }
}))
vi.mock('../data/benchPartViewsApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../data/benchPartViewsApi')>()),
  fetchPartViews: vi.fn()
}))
vi.mock('../scene/ScenePanel', () => ({ ScenePanel: () => <p>live scene panel</p> }))
vi.mock('../scene/sceneDeviceIds', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../scene/sceneDeviceIds')>()),
  publishSceneDeviceIds: vi.fn()
}))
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
const SCENE_ROOT = { ...ROOT, id: 'robot-1', name: 'Rover', kind: 'scene_model' } as const
const SCENE_TWIN: Twin = { ...TWIN, roots: [ROOT, SCENE_ROOT] }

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

const view = (id: string, name: string, channels: PartViewChannel[]): PartView => ({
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
})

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

const PARTS = [
  { entity_id: 'part-a', name: 'servo A', device_id: 'dev-a' },
  { entity_id: 'part-b', name: 'servo B', device_id: 'dev-b' },
  { entity_id: 'part-c', name: 'board temp', device_id: 'dev-c' }
]
const DETAIL: RunDetail = {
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
    parts: PARTS,
    snapshots: [],
    devices: PARTS.map((p) => p.device_id),
    overview_bucket_ms: 1000,
    overview: [overview('dev-a', 'position'), overview('dev-c', 'temperature')]
  }
}

/** One recorded point, `offsetMs` after the run's start (as `useRunReplay` stamps them). */
const frame = (
  deviceId: string,
  partId: string,
  signal: string,
  offsetMs = 400
): BenchDeviceRecent =>
  ({
    device_id: deviceId,
    resolved_entity_id: partId,
    signals: [{ signal, points: [{ timestamp: new Date(T0 + offsetMs).toISOString(), value: 2 }] }]
  }) satisfies BenchDeviceRecent

function runRing(): BenchSampleRing {
  const ring = createBenchSampleRing()
  ring.ingest(
    'replay:run-1',
    [frame('dev-a', 'part-a', 'position'), frame('dev-c', 'part-c', 'temperature')],
    Date.now()
  )
  return ring
}

/** The elbow's state as the viewer was last handed it. */
const elbowDimmed = (): boolean | undefined =>
  (seen.states.at(-1) as TwinStates | undefined)?.bodies.get('node-1')?.dimmed

beforeEach(() => {
  vi.clearAllMocks()
  seen.states.length = 0
  useWorkspaceStore.getState().reset()
  useAuthStore.setState({ status: 'authenticated', user: { email: 'ana@example.test' } })
  vi.mocked(fetchPartViews).mockResolvedValue({
    parts: [
      view('part-a', 'servo A', [channel('position', 'deg')]),
      view('part-c', 'board temp', [channel('temperature', 'degC')])
    ],
    complete: true
  })
  vi.mocked(getRunTwin).mockResolvedValue(null)
  vi.mocked(getTwin).mockResolvedValue({ ...TWIN, roots: [], bodies: [], pinned: false })
  vi.mocked(fetchTwinMesh).mockResolvedValue({ k: { vertices: [0, 0, 0, 1, 0, 0, 0, 1, 0] } })
})

afterEach(() => {
  benchSampleRing.reset()
})

it("P8-18: draws the run's pin from its ring and meshes; with no pin, today's twin and noPin", async () => {
  vi.mocked(getRunTwin).mockResolvedValueOnce(TWIN)
  const props = { projectId: 'p', detail: DETAIL, ring: runRing(), playheadMs: 400 }
  const pinned = render(<RecordedReplayWindows {...props} />).container
  await waitFor(() => expect(pinned.textContent).toContain('elbow: last data'))
  await waitFor(() => expect(fetchTwinMesh).toHaveBeenCalledWith('p', 'mesh-1', 'node-1', 'run-1'))
  expect(pinned.textContent).toContain(TWIN_COPY.footerReplay)
  vi.mocked(getTwin).mockResolvedValueOnce({ ...TWIN, pinned: false })
  const live = render(<RecordedReplayWindows {...props} />).container
  await waitFor(() => expect(live.textContent).toContain(TWIN_COPY.noPin))
  expect(getTwin).toHaveBeenCalledWith('p', [], ['part-a', 'part-c'])
  expect(pinned.textContent).not.toContain(TWIN_COPY.noPin)
})

it("P8-18: measures a body's 10 s age against the playhead, and follows the run's ring", async () => {
  vi.mocked(getRunTwin).mockResolvedValueOnce(TWIN)
  const ring = runRing()
  const props = { projectId: 'p', detail: DETAIL, ring }
  const { container, rerender } = render(<RecordedReplayWindows {...props} playheadMs={3_400} />)
  // The ring's point is at 400 ms; the playhead at 3.4 s: 3 s old, live, not dimmed.
  await waitFor(() => expect(container.textContent).toContain('elbow: last data 3 s ago'))
  expect(elbowDimmed()).toBe(false)
  // The playhead 15 s past the point: the line reads the longer age and the body dims.
  rerender(<RecordedReplayWindows {...props} playheadMs={15_400} />)
  expect(container.textContent).toContain('elbow: last data 15 s ago')
  expect(elbowDimmed()).toBe(true)
  // A second point at 15 s reaches the ring: the body is fresh again at the same playhead.
  act(() => ring.ingest('replay:run-1', [frame('dev-a', 'part-a', 'position', 15_000)], Date.now()))
  await waitFor(() => expect(container.textContent).toContain('elbow: last data 0 s ago'))
  expect(elbowDimmed()).toBe(false)
})

it('P8-18: a replayed scene-model root mounts no live scene panel and says so after noPin', async () => {
  vi.mocked(getRunTwin).mockResolvedValueOnce(SCENE_TWIN)
  const props = { projectId: 'p', detail: DETAIL, ring: runRing(), playheadMs: 400 }
  const pinned = render(<RecordedReplayWindows {...props} />).container
  await waitFor(() => expect(pinned.textContent).toContain(TWIN_COPY.sceneLive))
  expect(pinned.textContent).not.toContain(TWIN_COPY.noPin)
  expect(pinned.textContent).not.toContain('live scene panel')
  vi.mocked(getTwin).mockResolvedValueOnce({ ...SCENE_TWIN, pinned: false })
  const today = render(<RecordedReplayWindows {...props} />).container
  await waitFor(() =>
    expect(today.textContent).toContain(`${TWIN_COPY.noPin} ${TWIN_COPY.sceneLive}`)
  )
  expect(today.textContent).not.toContain('live scene panel')
  expect(publishSceneDeviceIds).not.toHaveBeenCalled()
})
