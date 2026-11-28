/**
 * The bench grid (live-bench.md §5 and §6): the one place that knows every window kind. It maps each
 * spec of `layoutBenchWindows` to its window, in order, with its span, hands each window its part,
 * check, link and findings, and draws the grid-wide no-twin line. A kind it does not know draws
 * nothing (the run view is the screen's, not the grid's). It reads nothing from the server.
 */
import {
  Fragment,
  useEffect,
  useMemo,
  useRef,
  useState,
  type JSX,
  type ReactNode,
  type Ref
} from 'react'
import type { Finding } from '../../../lib/api/findings'
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import type {
  BenchPart,
  BenchSpan,
  BenchWindowKind,
  BenchWindowSpec,
  DerivedWindow,
  PartView,
  SessionLink,
  SessionStream
} from '../benchScreen.types'
import type { PartCheck } from '../data/benchChecksApi'
import type { BenchLinkRow } from '../data/benchLinkRows'
import { useBenchSessionListStore } from '../data/benchSessionListStore'
import { sessionStreamsOf } from '../data/benchStreams'
import type { BenchChecks } from '../data/useBenchChecks'
import type { BenchFindingsStatus } from '../findings/useBenchFindings'
import { ActuatorsGroupWindow, type ActuatorsGroupHandle } from '../windows/ActuatorsGroupWindow'
import { ActuatorWindow, type PartWindowProps } from '../windows/ActuatorWindow'
import { useBenchDevices } from '../windows/benchWindowData'
import { CamerasGroupWindow } from '../windows/CamerasGroupWindow'
import { CameraWindow, type CameraWindowProps } from '../windows/CameraWindow'
import { ImuWindow } from '../windows/ImuWindow'
import { LidarWindow } from '../windows/LidarWindow'
import { ScalarWindow } from '../windows/ScalarWindow'
import { BenchAddTile } from './BenchAddTile'
import type { Twin, TwinMeshJson } from '../twin/twin.types'
import type { TwinFinding } from '../twin/twinStates'
import { TwinWindow } from '../twin/TwinWindow'
import { BenchNoTwinLine } from './BenchNoTwinLine'
import { DataCheckWindow } from './DataCheckWindow'
import { linkCarries, rawChannelRows } from './benchPanelRows'
import { RawChannelsWindow, type RawChannelRow } from './RawChannelsWindow'
import { TopologyWindow } from './TopologyWindow'
import './benchPanels.css'

export interface BenchGridHandlers {
  /** The add tile: opens the add menu. */
  onAdd: () => void
  onPick: (key: string, signal: string) => void
  /** A derived window drawn with no stored slot yet: the screen records its time (`noteDerived`). */
  onDerivedSeen: (kind: DerivedWindow) => void
  onJump?: (findingId: string) => void
  /** The Actuators window's handle, for the picker's "scroll to its window". */
  actuatorsRef?: Ref<ActuatorsGroupHandle>
}

/** What the twin window is drawn from: the twin hook's read and the header chip's findings. */
export interface BenchGridTwin {
  twin: Twin | null
  meshes: ReadonlyMap<string, TwinMeshJson>
  teamBusy: boolean
  findings: readonly TwinFinding[]
  /** Reads the twin again (a zero written or cleared on it). */
  reload?: () => void
}

export interface BenchWindowGridProps {
  projectId: string
  /** The Digital twin (absent: no twin window is drawn). */
  twin?: BenchGridTwin
  specs: readonly BenchWindowSpec[]
  parts: readonly BenchPart[]
  links: readonly BenchLinkRow[]
  checks: BenchChecks
  findingsByPart: ReadonlyMap<string, readonly Finding[]>
  /** How the findings read stands (absent is `ready`): only a ready read lets a window say
   *  `in range` or `Rate steady`. */
  findingsStatus?: BenchFindingsStatus
  /** The devices Raw channels lists (absent is every device of the realtime source). */
  rawDevices?: readonly BenchDeviceRecent[]
  picks: Readonly<Record<string, string>>
  handlers: BenchGridHandlers
}

interface GridData extends BenchWindowGridProps {
  partsById: ReadonlyMap<string, BenchPart>
  rawRows: readonly RawChannelRow[]
  /** When this grid mounted: only a part added later enters with its animation. */
  mountedAt: number
  findingsKnown: boolean
  /** The kept session list's stream rows of this project (the Topology window's encoder CPU). */
  streams: readonly SessionStream[]
}

type Renderer = (spec: BenchWindowSpec, data: GridData) => ReactNode

const NO_FINDINGS: readonly Finding[] = []
const DERIVED: ReadonlySet<BenchWindowKind> = new Set(['topology', 'datacheck', 'raw'])
const PART_WINDOWS: Record<
  'actuator' | 'imu' | 'scalar' | 'lidar',
  (props: PartWindowProps) => JSX.Element
> = { actuator: ActuatorWindow, imu: ImuWindow, scalar: ScalarWindow, lidar: LidarWindow }

/** The link that carries a part: the one in its own session first. */
function partLink(view: PartView, links: readonly BenchLinkRow[]): SessionLink | null {
  const carrying = links.filter((row) => linkCarries(row.link, view))
  const own = carrying.find((row) => row.sessionId === view.status.session_id)
  return (own ?? carrying[0])?.link ?? null
}

/** What every part window is handed: its part, check, link and findings. */
function partProps(part: BenchPart, span: BenchSpan, data: GridData): PartWindowProps {
  return {
    part,
    span,
    check: data.checks.byPart.get(part.partId),
    link: partLink(part.view, data.links),
    findings: data.findingsByPart.get(part.partId) ?? NO_FINDINGS,
    pick: data.picks[part.partId],
    onPick: data.handlers.onPick,
    mountedAt: data.mountedAt,
    findingsKnown: data.findingsKnown,
    onJump: data.handlers.onJump
  }
}

/** A camera's props: a part window's, the project and the links (a robot computer's camera names
 *  its computer from them, P10). Its capture (pick, session, stream) is the camera host's, not
 *  the grid's: a regrouped window keeps it. */
function cameraProps(part: BenchPart, span: BenchSpan, data: GridData): CameraWindowProps {
  return { ...partProps(part, span, data), projectId: data.projectId, links: data.links }
}

const specParts = (spec: BenchWindowSpec, data: GridData): BenchPart[] =>
  spec.partIds.map((id) => data.partsById.get(id)).filter((p): p is BenchPart => p !== undefined)

const renderPart: Renderer = (spec, data) => {
  const part = data.partsById.get(spec.partIds[0] ?? '')
  const Window = PART_WINDOWS[spec.kind as keyof typeof PART_WINDOWS]
  if (!part || !Window) return null
  return <Window {...partProps(part, spec.span, data)} />
}

const renderCamera: Renderer = (spec, data) => {
  const part = data.partsById.get(spec.partIds[0] ?? '')
  return part ? <CameraWindow {...cameraProps(part, spec.span, data)} /> : null
}

const renderCameras: Renderer = (spec, data) => {
  const parts = specParts(spec, data)
  if (parts.length === 0) return null
  return (
    <CamerasGroupWindow
      cameras={parts.map((part) => cameraProps(part, spec.span, data))}
      span={spec.span}
      mountedAt={data.mountedAt}
    />
  )
}

const renderActuators: Renderer = (spec, data) => {
  const parts = specParts(spec, data)
  if (parts.length === 0) return null
  return (
    <ActuatorsGroupWindow
      ref={data.handlers.actuatorsRef}
      parts={parts}
      groups={spec.groups ?? []}
      span={spec.span}
      checks={data.checks.byPart}
      findingsByPart={data.findingsByPart}
      pick={data.picks.actuators}
      onPick={data.handlers.onPick}
      mountedAt={data.mountedAt}
      findingsKnown={data.findingsKnown}
      onJump={data.handlers.onJump}
    />
  )
}

/** The twin window, once the twin read has a root (until then its stored slot draws nothing). */
const renderTwin: Renderer = (spec, data) => {
  const { twin, meshes, teamBusy, findings } = data.twin ?? {}
  if (!twin || twin.roots.length === 0 || !meshes || !findings) return null
  return (
    <TwinWindow
      projectId={data.projectId}
      twin={twin}
      meshes={meshes}
      teamBusy={teamBusy}
      findings={findings}
      parts={data.parts}
      span={spec.span}
      enteredAt={spec.slotAt}
      mountedAt={data.mountedAt}
      onJump={data.handlers.onJump}
      onZeroChanged={data.twin?.reload}
    />
  )
}

/** The checks of the parts on the bench, in bench order. */
const benchChecks = (data: GridData): PartCheck[] =>
  data.parts
    .map((p) => data.checks.byPart.get(p.partId))
    .filter((c): c is PartCheck => c !== undefined)

/** Every open finding on the bench's parts, once each. */
const benchFindings = (data: GridData): Finding[] => [
  ...new Map([...data.findingsByPart.values()].flat().map((f) => [f.id, f])).values()
]

const RENDERERS: Partial<Record<BenchWindowKind, Renderer>> = {
  actuator: renderPart,
  imu: renderPart,
  scalar: renderPart,
  lidar: renderPart,
  camera: renderCamera,
  cameras: renderCameras,
  actuators: renderActuators,
  // A stored `scene` item still reads and is drawn as nothing: the Scene window is retired (P8).
  twin: renderTwin,
  topology: (spec, data) => (
    <TopologyWindow
      links={data.links}
      parts={data.parts}
      streams={data.streams}
      span={spec.span}
      enteredAt={spec.slotAt}
      mountedAt={data.mountedAt}
    />
  ),
  datacheck: (spec, data) => {
    const checks = benchChecks(data)
    // A bench part has a check only once its session assessed it: other parts' don't count.
    return (
      <DataCheckWindow
        checks={checks}
        assessed={checks.length > 0}
        failed={data.checks.failed}
        findingsKnown={data.findingsKnown}
        links={data.links.map((row) => row.link)}
        findings={benchFindings(data)}
        partKinds={new Map(data.parts.map((p) => [p.partId, p.kind]))}
        span={spec.span}
        enteredAt={spec.slotAt}
        mountedAt={data.mountedAt}
        onJump={data.handlers.onJump}
      />
    )
  },
  raw: (spec, data) => (
    <RawChannelsWindow
      rows={data.rawRows}
      links={data.links.map((row) => row.link)}
      span={spec.span}
      enteredAt={spec.slotAt}
      mountedAt={data.mountedAt}
    />
  ),
  add: (spec, data) => (
    <BenchAddTile span={spec.span} empty={spec.empty} onAdd={data.handlers.onAdd} />
  )
}

/** Calls `onDerivedSeen` once for each derived window drawn with no stored slot. */
function useDerivedSeen(
  specs: readonly BenchWindowSpec[],
  onDerivedSeen: (kind: DerivedWindow) => void
): void {
  const told = useRef<ReadonlySet<DerivedWindow>>(new Set())
  useEffect(() => {
    const unslotted = specs
      .filter((s) => DERIVED.has(s.kind) && !Number.isFinite(s.slotAt))
      .map((s) => s.kind as DerivedWindow)
    const fresh = unslotted.filter((kind) => !told.current.has(kind))
    told.current = new Set(unslotted)
    for (const kind of fresh) onDerivedSeen(kind)
  }, [specs, onDerivedSeen])
}

export function BenchWindowGrid(props: BenchWindowGridProps): JSX.Element {
  const { specs, parts, handlers } = props
  // The grid mounts again on every return to live: a window enters only for a part added since.
  const [mountedAt] = useState(() => Date.now())
  const devices = useBenchDevices()
  const rawSource = props.rawDevices ?? devices
  const rawRows = useMemo(() => rawChannelRows(rawSource), [rawSource])
  const partsById = useMemo(() => new Map(parts.map((p) => [p.partId, p])), [parts])
  useDerivedSeen(specs, handlers.onDerivedSeen)
  const findingsKnown = (props.findingsStatus ?? 'ready') === 'ready'
  const kept = useBenchSessionListStore((state) => state.kept)
  const streams = useMemo(
    () => sessionStreamsOf(kept?.scope.projectId === props.projectId ? kept.sessions : null),
    [kept, props.projectId]
  )
  const data: GridData = { ...props, partsById, rawRows, mountedAt, findingsKnown, streams }
  const empty = specs.length === 1 && specs[0].empty === true
  return (
    <div className={empty ? 'bench-grid bench-grid--empty' : 'bench-grid'}>
      {specs.map((spec) => (
        <Fragment key={spec.key}>{RENDERERS[spec.kind]?.(spec, data) ?? null}</Fragment>
      ))}
      <BenchNoTwinLine parts={parts} />
    </div>
  )
}
