/**
 * The run's part windows while it replays (spec 1.15 V7; decision 8), above the session line. The
 * windows are the bench's own, laid out by `layoutBenchWindows` over the run's parts that have a
 * visible part view; a part with none stays a raw row of the timeline, never a window. They read
 * the run's ring through `BenchRingContext` (driven by the recording) and a `BenchRealtimeContext`
 * built from the manifest, so nothing here reads or feeds the live bench. Part windows and the
 * Digital twin replay (P8: the run's pinned twin, else today's with `noPin`, its bodies on the
 * run's ring): no raw channels, Topology, Data check or add window opens. A lidar part (P6) replays in
 * its lidar window inside the scan provider, which also carries a converted recording's channels
 * (its topics read: a camera's label names its topic).
 */
import { Fragment, useMemo, useState, type JSX, type ReactNode } from 'react'
import type { Finding } from '../../../lib/api/findings'
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import { BenchRealtimeContext, type BenchRealtimeData } from '../BenchRealtime'
import { BENCH_COPY } from '../benchCopy.constants'
import type {
  BenchPart,
  BenchWindowKind,
  BenchWindowSpec,
  PartView,
  PartViewStatus
} from '../benchScreen.types'
import {
  BenchRingContext,
  type BenchRingScope,
  type BenchSampleRing
} from '../data/benchSampleRing'
import { useBenchPartViews } from '../data/useBenchPartViews'
import { layoutBenchWindows } from '../layout/benchGridLayout'
import { deriveWindowKind } from '../layout/benchWindowKind'
import { RecordedScanProvider } from '../media/RecordedScanContext'
import type { RecordedScanValue } from '../media/recordedScanPlayback'
import { RecordedVideoProvider } from '../media/RecordedVideoContext'
import type { RecordedVideoValue } from '../media/recordedVideoPlayback'
import type { RecordingChannel, RecordingTopics } from '../recordings/recordingApi'
import type { RunDetail } from '../runs/runsApi'
import type { Twin, TwinMeshJson } from '../twin/twin.types'
import { TWIN_COPY } from '../twin/twinCopy.constants'
import type { TwinFinding } from '../twin/twinStates'
import { TwinWindow } from '../twin/TwinWindow'
import { useTwinMeshes } from '../twin/useBenchTwin'
import { useRunTwin, type RunTwin } from '../twin/useTwinPin'
import { ActuatorsGroupWindow } from '../windows/ActuatorsGroupWindow'
import { ActuatorWindow, type PartWindowProps } from '../windows/ActuatorWindow'
import { CamerasGroupWindow } from '../windows/CamerasGroupWindow'
import { CameraWindow, type CameraWindowProps } from '../windows/CameraWindow'
import { ImuWindow } from '../windows/ImuWindow'
import { LidarWindow } from '../windows/LidarWindow'
import { ScalarWindow } from '../windows/ScalarWindow'
import '../panels/benchPanels.css'

export interface RecordedReplayWindowsProps {
  projectId: string
  detail: RunDetail
  /** The run's own ring, fed by `useRunReplay`. */
  ring: BenchSampleRing
  /** The session view's playhead, ms from `summary.started_at`: a camera replays its video there. */
  playheadMs: number
  /** A converted recording's topics read (P6); absent or null for any other run. */
  recording?: RecordingTopics | null
}

/** The part views read once for the replay: no session moves them. A converted recording's key
 *  holds its mapped count, so a channel newly mapped (its topics read again) reads them again. */
const VIEWS_SIGNATURE = 'replay'
const viewsKey = (recording: RecordingTopics | null | undefined): string => {
  const mapped = (recording?.channels ?? []).filter((c) => c.partId !== null).length
  return `${VIEWS_SIGNATURE}:${mapped}`
}
const NO_FINDINGS: readonly Finding[] = []
const NO_CHECKS = new Map()
/** A replayed part is drawn as its recording, not as its device is now (never `identifying`). */
const REPLAY_STATUS: PartViewStatus = { kind: 'connected', at: null, session_id: null }
const PART_WINDOWS: Record<
  'actuator' | 'imu' | 'scalar' | 'lidar',
  (props: PartWindowProps) => JSX.Element
> = { actuator: ActuatorWindow, imu: ImuWindow, scalar: ScalarWindow, lidar: LidarWindow }
const REPLAYED: ReadonlySet<BenchWindowKind> = new Set([
  'actuator',
  'imu',
  'scalar',
  'actuators',
  'camera',
  'cameras',
  'lidar',
  'twin'
])
const NO_CHANNELS: readonly RecordingChannel[] = []
/** The replayed twin's slot: before the run's part windows (they slot at 0, 1, ...). */
const REPLAY_TWIN_AT = -1
const NO_TWIN_FINDINGS: readonly TwinFinding[] = []

/** The signal names the run holds for a device: its overview rows, else its sampled packets. */
function runSignals(detail: RunDetail, deviceId: string): string[] {
  const { overview = [], packets } = detail.manifest
  const rows = overview.filter((row) => row.device_id === deviceId).map((row) => row.signal)
  if (rows.length > 0) return [...new Set(rows)]
  const sampled = packets
    .filter((p) => p.device_id === deviceId)
    .flatMap((p) => Object.keys(p.values))
  return [...new Set(sampled)]
}

/** Every device of the run, resolved to its part through `manifest.parts`. */
function runDevices(detail: RunDetail): BenchDeviceRecent[] {
  const { devices, packets, parts } = detail.manifest
  const ids = devices ?? [...new Set(packets.map((p) => p.device_id))]
  return ids.map((id) => ({
    device_id: id,
    resolved_entity_id: parts.find((p) => p.device_id === id)?.entity_id ?? null,
    signals: runSignals(detail, id).map((signal) => ({ signal, points: [] }))
  }))
}

/** The run's parts that have a visible part view, in the manifest's order. */
function replayParts(detail: RunDetail, views: readonly PartView[]): BenchPart[] {
  const byId = new Map(views.map((v) => [v.entity_id, v]))
  const seen = new Set<string>()
  return detail.manifest.parts.flatMap((part, index) => {
    const view = byId.get(part.entity_id)
    if (!view || seen.has(part.entity_id)) return []
    seen.add(part.entity_id)
    const names = runSignals(detail, part.device_id).map((name) => ({ name }))
    const kind = deriveWindowKind([...view.channels, ...names])
    const shown = { ...view, status: REPLAY_STATUS }
    return [
      { partId: part.entity_id, itemId: detail.summary.id, addedAt: index, view: shown, kind }
    ]
  })
}

function replaySpecs(
  detail: RunDetail,
  parts: readonly BenchPart[],
  twin: Twin | null
): BenchWindowSpec[] {
  const specs = layoutBenchWindows({
    empty: false,
    parts,
    twinAt: twin !== null && twin.roots.length > 0 ? REPLAY_TWIN_AT : null,
    derivedAt: {},
    liveLinks: 0,
    liveSessions: 0,
    rawChannels: 0,
    view: { kind: 'run', runId: detail.summary.id }
  })
  return specs.filter((spec) => REPLAYED.has(spec.kind))
}

function replayRealtime(projectId: string, detail: RunDetail): BenchRealtimeData {
  const devices = runDevices(detail)
  return {
    project: projectId,
    ready: true,
    blocked: false,
    clock: 0,
    devices,
    receivedAt: 0,
    focused: devices,
    events: [],
    eventsFailed: false
  }
}

interface WindowData {
  projectId: string
  partsById: ReadonlyMap<string, BenchPart>
  picks: Readonly<Record<string, string>>
  onPick: (key: string, signal: string) => void
  mountedAt: number
  twin: ReplayTwin
}

interface ReplayTwin extends RunTwin {
  meshes: ReadonlyMap<string, TwinMeshJson>
  parts: readonly BenchPart[]
  /** The playhead's wall time: a body's age is measured against it. */
  now: number
}

/** The replayed twin's line: `noPin` with no pin, then `sceneLive` for a scene-model root. */
const replayNotice = (twin: Twin, pinned: boolean): string | null =>
  [
    pinned ? null : TWIN_COPY.noPin,
    twin.roots.some((root) => root.kind === 'scene_model') ? TWIN_COPY.sceneLive : null
  ]
    .filter(Boolean)
    .join(' ') || null

/** The run's twin, driven by its ring: its pin, else today's geometry with `noPin`. */
function replayTwin(spec: BenchWindowSpec, data: WindowData): ReactNode {
  const { twin, pinned, meshes, parts } = data.twin
  if (twin === null) return null
  return (
    <TwinWindow
      {...{ twin, meshes, parts }}
      projectId={data.projectId}
      findings={NO_TWIN_FINDINGS}
      span={spec.span}
      mountedAt={data.mountedAt}
      footer={TWIN_COPY.footerReplay}
      notice={replayNotice(twin, pinned)}
      now={data.twin.now}
    />
  )
}

/** RV1: a replayed camera's props. The window draws the run's video under the recording's ring;
 *  it opens no camera (a live capture is the camera host's, which the replay never touches). */
function replayCamera(part: BenchPart, spec: BenchWindowSpec, data: WindowData): CameraWindowProps {
  return {
    part,
    span: spec.span,
    check: undefined,
    link: null,
    findings: NO_FINDINGS,
    pick: data.picks[part.partId],
    onPick: data.onPick,
    mountedAt: data.mountedAt,
    findingsKnown: false,
    projectId: data.projectId
  }
}

function replayCameras(spec: BenchWindowSpec, parts: BenchPart[], data: WindowData): ReactNode {
  const [part] = parts
  if (spec.kind === 'camera')
    return part ? <CameraWindow {...replayCamera(part, spec, data)} /> : null
  if (parts.length === 0) return null
  return (
    <CamerasGroupWindow
      cameras={parts.map((p) => replayCamera(p, spec, data))}
      span={spec.span}
      mountedAt={data.mountedAt}
    />
  )
}

function replayWindow(spec: BenchWindowSpec, data: WindowData): ReactNode {
  const parts = spec.partIds.flatMap((id) => data.partsById.get(id) ?? [])
  const shared = { span: spec.span, onPick: data.onPick, mountedAt: data.mountedAt }
  if (spec.kind === 'twin') return replayTwin(spec, data)
  if (spec.kind === 'camera' || spec.kind === 'cameras') return replayCameras(spec, parts, data)
  if (spec.kind === 'actuators') {
    const groups = spec.groups ?? []
    const known = { checks: NO_CHECKS, findingsByPart: new Map(), findingsKnown: false }
    return (
      <ActuatorsGroupWindow
        {...shared}
        {...known}
        parts={parts}
        groups={groups}
        pick={data.picks.actuators}
      />
    )
  }
  const Window = PART_WINDOWS[spec.kind as keyof typeof PART_WINDOWS]
  const [part] = parts
  if (!part || !Window) return null
  return (
    <Window
      {...shared}
      part={part}
      check={undefined}
      link={null}
      findings={NO_FINDINGS}
      pick={data.picks[part.partId]}
      findingsKnown={false}
    />
  )
}

export function RecordedReplayWindows(props: RecordedReplayWindowsProps): JSX.Element | null {
  const { projectId, detail, ring, playheadMs, recording } = props
  const { views, loaded } = useBenchPartViews(projectId, viewsKey(recording))
  const parts = useMemo(() => replayParts(detail, views), [detail, views])
  const partIds = useMemo(() => parts.map((part) => part.partId), [parts])
  const runId = detail.summary.id
  const { twin, pinned } = useRunTwin(projectId, runId, partIds, loaded)
  const meshes = useTwinMeshes(projectId, twin, pinned ? runId : null)
  const specs = useMemo(() => replaySpecs(detail, parts, twin), [detail, parts, twin])
  const realtime = useMemo(() => replayRealtime(projectId, detail), [projectId, detail])
  const scope = useMemo((): BenchRingScope => ({ ring, driven: 'recording' }), [ring])
  const video = useMemo(
    (): RecordedVideoValue => ({
      projectId,
      runId: detail.summary.id,
      startedAt: detail.summary.started_at,
      sensors: detail.manifest.sensors,
      playheadMs
    }),
    [projectId, detail, playheadMs]
  )
  const channels = recording?.channels ?? NO_CHANNELS
  const scans = useMemo((): RecordedScanValue => ({ ...video, channels }), [video, channels])
  const [picks, setPicks] = useState<Readonly<Record<string, string>>>({})
  const [mountedAt] = useState(() => Date.now())
  if (!loaded || specs.length === 0) return null
  const data: WindowData = {
    projectId,
    partsById: new Map(parts.map((p) => [p.partId, p])),
    picks,
    onPick: (key, signal) => setPicks((prev) => ({ ...prev, [key]: signal })),
    mountedAt,
    twin: { twin, pinned, meshes, parts, now: Date.parse(detail.summary.started_at) + playheadMs }
  }
  return (
    <BenchRealtimeContext.Provider value={realtime}>
      <BenchRingContext.Provider value={scope}>
        <RecordedVideoProvider value={video}>
          <RecordedScanProvider value={scans}>
            <div
              className="bench-grid"
              style={{ gridColumn: '1 / -1', padding: 0 }}
              aria-label={BENCH_COPY.session.drivenByRecording}
            >
              {specs.map((spec) => (
                <Fragment key={spec.key}>{replayWindow(spec, data)}</Fragment>
              ))}
            </div>
          </RecordedScanProvider>
        </RecordedVideoProvider>
      </BenchRingContext.Provider>
    </BenchRealtimeContext.Provider>
  )
}
