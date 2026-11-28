/**
 * A camera part's window (SOLUSDEV-330 P5, live-bench.md §6, "Camera"). With no pick it asks
 * which camera on this computer is the part's; picked, it plays that camera's track with its
 * label, says what the stream is doing, and lists the part's measures as a value and a signal
 * select (no plot at span 2). The footer is the camera's (`15 fps · 640 x 360 · 0.2 s behind`)
 * and the frame's freshness is the stream's last frame, so the frame's own `last data` rule still
 * wins; a capture that ended reads `last data` at once, never its last live figures. The capture is not the window's: the camera host runs it per part (`CameraStreamHost`)
 * and the window reads its part's entry (`cameraStreamStore`), draws its stream and calls its
 * pick actions, so unmounting or regrouping the window never stops the camera. The Set limits
 * form shows while the part's check lists an unmet measure limit, for a robot computer's camera
 * too. Which camera is the part's own, and the prompt, are drawn by `CameraTieView` (P5C). The
 * window draws; it judges nothing.
 */
import { useContext, useMemo, useRef, type JSX } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchPart, PartView } from '../benchScreen.types'
import type { BenchLinkRow } from '../data/benchLinkRows'
import { useBenchRing } from '../data/benchSampleRing'
import { LookChip } from '../looks/LookChip'
import {
  RecordedVideoContext,
  useRecordedPlayback,
  type RecordedVideoValue
} from '../media/recordedVideoPlayback'
import { useRecordedTopic } from '../media/recordedScanPlayback'
import type { LocalCamera } from '../media/cameraSource'
import {
  selectCameraStream,
  useCameraStreamStore,
  type CameraStreamEntry
} from '../media/cameraStreamStore'
import type { CameraStreamState } from '../media/useCameraStream'
import * as rl from '../robotlink/useRobotStream'
import { ValueRow, type PartWindowProps } from './ActuatorWindow'
import { BenchSignalSelect } from './BenchSignalSelect'
import { BenchWindowFrame } from './BenchWindowFrame'
import {
  footerText,
  shownValue,
  usePartSignals,
  useShownSignal,
  useWindowClock
} from './benchWindowData'
import { freshnessOf, type Freshness } from './benchStateLines'
import { CameraTieView } from './CameraTieView'
import { MeasureLimitForm, type MeasureLimitClient } from './MeasureLimitForm'
import { unmetLimitKeys } from './measureLimitKeys'

export interface CameraWindowDeps {
  listCameras?: () => Promise<LocalCamera[]>
  hardware?: MeasureLimitClient
  robot?: rl.RobotHookDeps
}

export type CameraWindowProps = PartWindowProps & {
  projectId: string
  deps?: CameraWindowDeps
  links?: readonly BenchLinkRow[]
}

/** The measure a camera window shows first. */
const CW_OWN = 'frame_rate'
/** The picture channel: it is the video, not a measure. */
const CW_PICTURE = 'video'
/** What a window reads with no live capture (under Replay, or with no host running the part). */
const CW_NO_STREAM: CameraStreamState = {
  stream: null,
  phase: 'no_pick',
  link: null,
  fps: null,
  width: null,
  height: null,
  behindMs: null,
  lastFrameAt: null,
  recording: false,
  encoderFailed: false
}

interface CwModel {
  /** The part's capture, run by the host; null when none runs it here. */
  entry: CameraStreamEntry | null
  stream: CameraStreamState
  freshness: Freshness | undefined
  footer: string
  /** Under Replay (`driven: 'recording'`): the run's video on a canvas; the live capture runs on
   *  in the host, unseen. */
  replay: boolean
  robot: rl.RobotStreamView | null
}

/** A robot computer's camera (P10; the bench's `links` name its computer): picture, footer. */
function useCwRobot(props: CameraWindowProps, replay: boolean, now: number): Partial<CwModel> {
  const ask = { projectId: replay ? null : props.projectId, partId: props.part.partId }
  const robot = rl.useRobotStream({ ...ask, want: 'video' }, props.deps?.robot)
  const pc = rl.robotComputerName(props.links, robot?.stream.facts?.brain_id ?? null, props.link)
  const numbersOnly = rl.robotNoEncoderLine(props.link, robot?.stream ?? null, pc)
  if (numbersOnly !== null) return { robot: null, footer: numbersOnly, freshness: undefined }
  return robot === null ? { robot } : cwRobotLive(robot, pc, now)
}
const cwRobotLive = (
  robot: rl.RobotStreamView,
  pc: string,
  now: number
): { robot: rl.RobotStreamView; footer: string; freshness: Freshness } => ({
  robot,
  footer: rl.robotCameraFooter(robot.stream, robot.video ?? {}, pc),
  freshness: freshnessOf(robot.video?.lastFrameAt ?? null, now)
})

/** A capture that ended (or never opened) sends no more frames. */
const CW_ENDED: ReadonlySet<CameraStreamState['phase']> = new Set(['ended', 'failed'])

/** The stream's freshness; a capture that ended reads `last data` at once (ruling C3.2). */
function cwFreshness(stream: CameraStreamState, now: number): Freshness {
  const { lastFrameAt } = stream
  if (lastFrameAt === null || !CW_ENDED.has(stream.phase)) return freshnessOf(lastFrameAt, now)
  return { kind: 'stale', ms: Math.max(now - lastFrameAt, 0) }
}

function useCwModel(props: CameraWindowProps): CwModel {
  const replay = useBenchRing().driven === 'recording'
  const entry = useCameraStreamStore((state) => selectCameraStream(state, props.part.partId))
  const stream = replay ? CW_NO_STREAM : (entry?.stream ?? CW_NO_STREAM)
  const now = useWindowClock()
  const { fps, width, height, behindMs } = stream
  const robot = useCwRobot(props, replay, now)
  return {
    entry,
    stream,
    freshness: cwFreshness(stream, now),
    footer: BENCH_COPY.camera.footer(fps, width, height, behindMs),
    replay,
    robot: null,
    ...robot
  }
}

interface MeasuresProps {
  part: BenchPart
  pick: string | undefined
  onPick: (key: string, signal: string) => void
  /** A robot computer's picture: the footer says whether frames come, so a measure with no value
   *  yet draws no `no data yet` row under a picture that plays (P10 record, defect 3). */
  quietWhenEmpty?: boolean
}

/** The part's measures: the shown one's value and a select of the others (no picture channel). */
function CameraMeasures({ part, pick, onPick, quietWhenEmpty }: MeasuresProps): JSX.Element | null {
  const signals = usePartSignals(part.view)
  const measures = useMemo(() => signals.filter((s) => s.display !== CW_PICTURE), [signals])
  const shown = useShownSignal(measures, pick, CW_OWN)
  const { signal } = shown
  if (!signal) return null
  const value = shownValue(shown.series, signal.unit)
  const quiet = quietWhenEmpty === true && value === BENCH_COPY.window.noData
  return (
    <>
      {!quiet && <ValueRow value={value} state={null} />}
      <BenchSignalSelect
        partName={part.view.name}
        options={shown.options}
        value={signal.signal}
        onChange={(value) => onPick(part.partId, value)}
      />
    </>
  )
}

/** The Set limits form while the part's check lists an unmet measure limit: the same for a
 *  camera on this computer and one behind a robot computer (amendment C4). */
function CameraLimits({ check, projectId, part, deps }: CameraWindowProps): JSX.Element | null {
  const missing = unmetLimitKeys(check)
  if (missing.length === 0) return null
  return (
    <MeasureLimitForm
      projectId={projectId}
      partId={part.partId}
      missing={missing}
      client={deps?.hardware}
    />
  )
}

/** The key the run recorded the part's video under: a device key of the part a camera row names. */
function recordedDeviceOf(view: PartView, video: RecordedVideoValue | null): string | null {
  const keys = view.device_keys
  const named = (key: string): boolean =>
    video?.sensors.some((s) => s.kind === 'camera' && s.device_id === key) ?? false
  return keys.find(named) ?? keys[0] ?? null
}

/** RV1: the run's video at the playhead on a canvas, its label, and the part's measures. A
 *  converted recording's camera (P6) names its topic from the topics read; its JPEG or PNG
 *  pictures play through the same playback (`recordedVideo`'s picture decode). */
function CameraReplay(props: CameraWindowProps): JSX.Element {
  const { camera } = BENCH_COPY
  const canvas = useRef<HTMLCanvasElement>(null)
  const video = useContext(RecordedVideoContext)
  const deviceId = recordedDeviceOf(props.part.view, video)
  const playback = useRecordedPlayback(deviceId, canvas)
  const topic = useRecordedTopic(deviceId)
  const label =
    topic === null ? camera.recordedVideo : BENCH_COPY.recording.camera.recordedFrom(topic)
  return (
    <>
      <div className="bench-camera__area">
        <canvas ref={canvas} className="bench-camera__video" />
        <span className="bench-camera__label">{label}</span>
      </div>
      {playback.failed && <p className="bench-camera__note">{camera.videoUnavailable}</p>}
      <CameraMeasures part={props.part} pick={props.pick} onPick={props.onPick} />
    </>
  )
}

function CameraRobot({
  robot,
  ...props
}: CameraWindowProps & { robot: rl.RobotStreamView }): JSX.Element {
  // The robot's canvas ref apart from the props the rest reads during render.
  const { canvasRef } = robot
  return (
    <>
      <div className="bench-camera__area">
        <canvas ref={canvasRef} className="bench-camera__video" />
        <LookChip partId={props.part.partId} />
      </div>
      <CameraMeasures part={props.part} pick={props.pick} onPick={props.onPick} quietWhenEmpty />
      <CameraLimits {...props} />
    </>
  )
}
function CameraView(props: CameraWindowProps & { model: CwModel }): JSX.Element {
  if (props.model.robot) return <CameraRobot {...props} robot={props.model.robot} />
  return <CameraLocal {...props} />
}
/** This computer's camera: the part's tie drawn (`CameraTieView`), or nothing with no runner. */
function CameraLocal(props: CameraWindowProps & { model: CwModel }): JSX.Element {
  const { model, part } = props
  const { entry } = model
  if (model.replay) return <CameraReplay {...props} />
  const measures = <CameraMeasures part={part} pick={props.pick} onPick={props.onPick} />
  return (
    <>
      {entry !== null && (
        <CameraTieView
          entry={entry}
          stream={model.stream}
          partId={part.partId}
          list={props.deps?.listCameras}
          measures={measures}
        />
      )}
      <CameraLimits {...props} />
    </>
  )
}

/** A tile's footer line: the frame's own rule, so a tile and a lone window never drift. */
const tileFooter = (model: CwModel): string | null =>
  footerText(model.freshness, model.footer, model.replay ? 'recording' : 'live')

/** The camera's body without the frame, with its footer as a line (the Cameras window's tile). */
export function CameraBody(props: CameraWindowProps): JSX.Element {
  const model = useCwModel(props)
  const footer = tileFooter(model)
  return (
    <div className="bench-camera">
      <CameraView {...props} model={model} />
      {footer && <p className="bench-camera__footer">{footer}</p>}
    </div>
  )
}

export function CameraWindow(props: CameraWindowProps): JSX.Element {
  const { part, span, findings, mountedAt, onJump } = props
  const model = useCwModel(props)
  return (
    <BenchWindowFrame
      kind="camera"
      title={BENCH_COPY.window.part(part.view.name, part.view.model)}
      span={span}
      partIds={[part.partId]}
      findingIds={findings.map((finding) => finding.id)}
      freshness={model.freshness}
      footer={model.footer}
      enteredAt={part.addedAt}
      mountedAt={mountedAt}
      onJump={onJump}
    >
      <div className="bench-camera">
        <CameraView {...props} model={model} />
      </div>
    </BenchWindowFrame>
  )
}
