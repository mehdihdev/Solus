/**
 * A camera part's live body by its tie (SOLUSDEV-330 P5C, live-bench.md §6, "The part's own
 * camera"; spec 1.7). The host decided the tie and the device; this draws it: the line that says
 * which camera is the part's own, P5's prompt (only the choices the tie allows, never a camera
 * another part streams, a repeated label numbered), or the picked camera's video. Every label and
 * port is React text. It opens nothing: a pick or a confirm goes through the entry's `choose`.
 */
import { useEffect, useRef, useState, type JSX, type ReactNode } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'
import { LookChip } from '../looks/LookChip'
import type { CameraPick } from '../media/cameraPicks'
import { listCameras, type LocalCamera, type MediaDevicesLike } from '../media/cameraSource'
import type { CameraStreamEntry } from '../media/cameraStreamStore'
import { streamDevice, type CameraTie } from '../media/cameraTie'
import type { CameraStreamState } from '../media/useCameraStream'
import { cthOnDeviceChange } from '../media/useCameraTies'

export interface CameraTieViewProps {
  entry: CameraStreamEntry
  stream: CameraStreamState
  partId: string
  /** This computer's cameras; the browser's by default. */
  list?: () => Promise<LocalCamera[]>
  /** Its device changes, on which the prompt asks the list again; the browser's by default. */
  onDeviceChange?: (listener: () => void) => () => void
  /** The part's measures (`CameraMeasures`), shown under a playing camera. */
  measures: ReactNode
}

const CTV_UNTIED: CameraTie = { kind: 'untied' }
const CTV_NO_TAKEN: readonly string[] = []

const cwBrowserCameras = (): Promise<LocalCamera[]> =>
  listCameras(navigator.mediaDevices as unknown as MediaDevicesLike)

type CtvOnChange = (listener: () => void) => () => void

/** This computer's cameras while the prompt is shown: asked when it opens, when the tie's
 *  options change (`key`) and on every device change, as the tie is; the last ask wins and a
 *  refused list reads none. */
function useCwCameras(
  list: () => Promise<LocalCamera[]>,
  key: string,
  onChange: CtvOnChange
): LocalCamera[] | null {
  const listRef = useRef(list)
  // The latest list, for the asks below: written after the commit (never during render), before
  // the ask's own effect, which reads it in the same commit.
  useEffect(() => {
    listRef.current = list
  }, [list])
  const [cameras, setCameras] = useState<LocalCamera[] | null>(null)
  useEffect(() => {
    let asked = 0
    const ask = (): void => {
      const mine = (asked += 1)
      const apply = (found: LocalCamera[]): void => {
        if (mine === asked) setCameras(found)
      }
      Promise.resolve()
        .then(() => listRef.current())
        .then(apply, () => apply([]))
    }
    ask()
    const stop = onChange(ask)
    return () => {
      asked = -1 // nothing applies after cleanup
      stop()
    }
  }, [key, onChange])
  return cameras
}

/** A camera's name in the prompt: its label, else `camera N`. */
const cwLabel = (camera: LocalCamera, index: number): string =>
  camera.label || `${BENCH_COPY.window.kinds.camera} ${index + 1}`

interface CtvChoice {
  deviceId: string
  /** What the pick stores (the label as P5 named it). */
  label: string
  /** What the option shows: the label, numbered when it repeats among the choices. */
  shown: string
}

/** The choices: only `options` when given, never a device in `exclude`; repeats numbered. */
function ctvChoices(
  cameras: readonly LocalCamera[],
  options: readonly string[] | undefined,
  exclude: readonly string[]
): CtvChoice[] {
  const offered = cameras.filter(
    (c) => (options === undefined || options.includes(c.deviceId)) && !exclude.includes(c.deviceId)
  )
  const labels = offered.map(cwLabel)
  const seen = new Map<string, number>()
  return offered.map((c, i) => {
    const label = labels[i]
    const n = (seen.get(label) ?? 0) + 1
    seen.set(label, n)
    const repeats = labels.indexOf(label) !== labels.lastIndexOf(label)
    return {
      deviceId: c.deviceId,
      label,
      shown: repeats ? BENCH_COPY.camera.numbered(label, n) : label
    }
  })
}

/** The tie's options as one string: a change asks the camera list again. */
const ctvListKey = (options: readonly string[] | undefined): string => (options ?? []).join('\n')

interface PromptProps {
  list: () => Promise<LocalCamera[]>
  onDeviceChange: CtvOnChange
  onPick: (pick: CameraPick) => void
  options?: readonly string[]
  exclude: readonly string[]
}

function CameraPrompt(props: PromptProps): JSX.Element {
  const { onPick, options, exclude } = props
  const { camera } = BENCH_COPY
  const cameras = useCwCameras(props.list, ctvListKey(options), props.onDeviceChange)
  const [chosen, setChosen] = useState<string | null>(null)
  const choices = cameras === null ? null : ctvChoices(cameras, options, exclude)
  const index = Math.max(choices?.findIndex((c) => c.deviceId === chosen) ?? 0, 0)
  const selected = choices?.[index] ?? null
  return (
    <div className="bench-camera__prompt">
      <p className="bench-camera__title">{camera.pickTitle}</p>
      {choices?.length === 0 && <p className="bench-window__empty">{camera.noCamera}</p>}
      {choices && selected && (
        <div className="bench-camera__choose">
          <select
            className="bench-signal-select"
            aria-label={camera.pickTitle}
            value={selected.deviceId}
            onChange={(event) => setChosen(event.target.value)}
          >
            {choices.map((choice) => (
              <option key={choice.deviceId} value={choice.deviceId}>
                {choice.shown}
              </option>
            ))}
          </select>
          <button
            type="button"
            className="bench-camera__button"
            onClick={() => onPick({ deviceId: selected.deviceId, label: selected.label })}
          >
            {camera.pickButton}
          </button>
        </div>
      )}
    </div>
  )
}

/** The track's own label, else the pick's. */
const trackLabel = (stream: MediaStream | null, pick: CameraPick): string =>
  stream?.getVideoTracks()[0]?.label || pick.label

type CameraVideoProps = { stream: MediaStream | null; pick: CameraPick; partId: string }
function CameraVideo({ stream, pick, partId }: CameraVideoProps): JSX.Element {
  const video = useRef<HTMLVideoElement>(null)
  useEffect(() => {
    if (video.current) video.current.srcObject = stream
  }, [stream])
  return (
    <div className="bench-camera__area">
      {stream && <video ref={video} className="bench-camera__video" muted playsInline autoPlay />}
      <span className="bench-camera__label">{trackLabel(stream, pick)}</span>
      <LookChip partId={partId} />
    </div>
  )
}

/** What the stream is doing, one line each: opening, failed or stopped, the encoder, the link. */
function cameraLines(stream: CameraStreamState): string[] {
  const { camera } = BENCH_COPY
  const lines: (string | false)[] = [
    stream.phase === 'opening' && camera.opening,
    stream.phase === 'failed' && camera.failed,
    stream.phase === 'ended' && camera.ended,
    stream.encoderFailed && camera.encoderFailed,
    stream.link === 'reconnecting' && camera.reconnecting,
    stream.link === 'failed' && camera.linkFailed
  ]
  return lines.filter((line): line is string => line !== false)
}

interface PickedProps {
  stream: CameraStreamState
  pick: CameraPick
  partId: string
  /** The note beside the label: whose camera this is. */
  line: string
  /** Whether Change shows (never for a serial tie). */
  change: boolean
  onForget: () => void
  measures: ReactNode
}

function CameraPicked(props: PickedProps): JSX.Element {
  const { stream, pick } = props
  return (
    <>
      <CameraVideo stream={stream.stream} pick={pick} partId={props.partId} />
      <div className="bench-camera__picked">
        <span className="bench-camera__note">{props.line}</span>
        {props.change && (
          <button type="button" className="bench-camera__button" onClick={props.onForget}>
            {BENCH_COPY.camera.change}
          </button>
        )}
      </div>
      {cameraLines(stream).map((line) => (
        <p key={line} className="bench-camera__note">
          {line}
        </p>
      ))}
      {props.measures}
    </>
  )
}

const CtvLine = ({ text }: { text: string }): JSX.Element => (
  <p className="bench-camera__note">{text}</p>
)

type CtvChooseTie = Extract<
  CameraTie,
  { kind: 'twins' | 'shared' | 'cannotTell' | 'unknown' | 'untied' }
>

/** The line above the prompt, and the picked note, of a tie the person chooses for. */
function ctvChooseLines(
  tie: CtvChooseTie,
  pick: CameraPick
): { ask: string | null; picked: string } {
  const { camera } = BENCH_COPY
  if (tie.kind === 'twins')
    return { ask: camera.twins(tie.port), picked: camera.pickedTwin(pick.label, tie.port) }
  const ask = { shared: camera.shared, cannotTell: camera.cannotTell, unknown: camera.noPorts }
  return { ask: tie.kind === 'untied' ? null : ask[tie.kind], picked: camera.picked(pick.label) }
}

const CTV_NO_PICK: CameraPick = { deviceId: '', label: '' }

/** Twins, a shared serial, cannot tell, no ports, untied: the person picks (P5's prompt). */
function CtvChoose(
  props: CameraTieViewProps & { tie: CtvChooseTie; list: () => Promise<LocalCamera[]> }
): JSX.Element {
  const { entry, tie } = props
  const taken = entry.taken ?? CTV_NO_TAKEN
  const device = streamDevice(tie, entry.pick, new Set(taken))
  const lines = ctvChooseLines(tie, entry.pick ?? CTV_NO_PICK)
  if (device !== null && entry.pick !== null) {
    const picked = { ...props, pick: entry.pick, line: lines.picked, change: true }
    return <CameraPicked {...picked} onForget={entry.forget} />
  }
  const options = tie.kind === 'twins' || tie.kind === 'shared' ? tie.options : undefined
  return (
    <>
      {lines.ask !== null && <CtvLine text={lines.ask} />}
      <CameraPrompt
        list={props.list}
        onDeviceChange={props.onDeviceChange ?? cthOnDeviceChange}
        onPick={entry.choose}
        options={options}
        exclude={taken}
      />
    </>
  )
}

type CtvPortTie = Extract<CameraTie, { kind: 'atPort' }>

/** A port tie: the camera in that port, confirmed once on this computer. */
function CtvAtPort(props: CameraTieViewProps & { tie: CtvPortTie }): JSX.Element {
  const { entry, tie } = props
  const { camera } = BENCH_COPY
  const pick = { deviceId: tie.deviceId, label: tie.label }
  if (streamDevice(tie, entry.pick, new Set()) !== null) {
    const picked = { ...props, pick, line: camera.tiedByPort(tie.port), change: true }
    return <CameraPicked {...picked} onForget={entry.forget} />
  }
  return (
    <div className="bench-camera__picked">
      <span className="bench-camera__note">{camera.atPort(tie.label, tie.port)}</span>
      <button type="button" className="bench-camera__button" onClick={() => entry.choose(pick)}>
        {camera.pickButton}
      </button>
    </div>
  )
}

/** Not plugged in: its line and Look again; nothing opens and nothing can be picked. */
function CtvAbsent({ port, again }: { port: string | null; again?: () => void }): JSX.Element {
  const { camera } = BENCH_COPY
  return (
    <div className="bench-camera__picked">
      <span className="bench-camera__note">
        {port === null ? camera.absent : camera.absentAtPort(port)}
      </span>
      <button type="button" className="bench-camera__button" onClick={() => again?.()}>
        {camera.lookAgain}
      </button>
    </div>
  )
}

export function CameraTieView(props: CameraTieViewProps): JSX.Element {
  const { entry } = props
  const tie = entry.tie ?? CTV_UNTIED
  const list = props.list ?? cwBrowserCameras
  if (tie.kind === 'looking') return <CtvLine text={BENCH_COPY.camera.looking} />
  if (tie.kind === 'absent') return <CtvAbsent port={tie.port} again={entry.again} />
  if (tie.kind === 'atPort') return <CtvAtPort {...props} tie={tie} />
  if (tie.kind !== 'here') return <CtvChoose {...props} tie={tie} list={list} />
  const pick = { deviceId: tie.deviceId, label: tie.label }
  const line = BENCH_COPY.camera.tiedBySerial(tie.port)
  return <CameraPicked {...props} pick={pick} line={line} change={false} onForget={entry.forget} />
}
