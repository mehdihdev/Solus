/** The Digital twin window (SOLUSDEV-330 P8, live-bench.md §6): frame, title and sync time, focus
 *  chips, canvas, legend, body lines, footer; states from the bench's own data. A scene-model root
 *  mounts the scene panel, whose `MappingReview` and bound devices work as the Scene window's did. */
import { lazy, Suspense, useCallback, useId, useState, type JSX } from 'react'
import type { BenchPart, BenchSpan } from '../benchScreen.types'
import { useWindowClock } from '../windows/benchWindowData'
import { FindingTagStrip } from '../windows/FindingTagStrip'
import type { Twin, TwinBinding, TwinBody, TwinJoint, TwinMeshJson } from './twin.types'
import { TWIN_COPY } from './twinCopy.constants'
import { twinJointValue } from './twinScene'
import {
  twinBodyStates,
  type TwinFinding,
  type TwinPartData,
  type TwinPoint,
  type TwinStates
} from './twinStates'
import { TwinViewer, type TwinRenderer } from './TwinViewer'
import { TwinZeroForm } from './TwinZeroForm'
import { useTwinParts, useTwinSourceChanged } from './useBenchTwin'
import '../panels/benchPanels.css'

const ScenePanel = lazy(() =>
  import('../scene/ScenePanel').then((module) => ({ default: module.ScenePanel }))
)

const SEP = ' · '
const FOCUS_KEY = 'solus.bench.twinFocus'
const MS = { minute: 60_000, hour: 3_600_000, day: 86_400_000 } as const

export interface TwinWindowProps {
  projectId: string
  twin: Twin
  /** The twin hook's meshes; the parts on the bench; the header chip's findings. */
  meshes: ReadonlyMap<string, TwinMeshJson>
  parts: readonly BenchPart[]
  findings: readonly TwinFinding[]
  span: BenchSpan
  teamBusy?: boolean
  enteredAt?: number
  mountedAt?: number
  onJump?: (findingId: string) => void
  /** `TWIN_COPY.footer` on the live bench; a recording passes its own. */
  footer?: string
  /** One more line under the bodies (a recorded run with no pin: `TWIN_COPY.noPin`). */
  notice?: string | null
  /** The replay's clock; absent: the window's own clock. Given, the window is a replay's and
   *  mounts no live scene panel. */
  now?: number
  /** A zero written or cleared on a bound body (the twin hook's `reload`). */
  onZeroChanged?: () => void
  makeRenderer?: () => TwinRenderer
}

type Chip = { focus: string | null; label: string }
type Line = { id: string; text: string }

/** `4 min ago`, `2 h ago`, `3 days ago`. */
function syncedAgo(iso: string, now: number): string {
  const ms = Math.max(0, now - Date.parse(iso))
  const days = Math.floor(ms / MS.day)
  if (days > 0) return `${days} ${days === 1 ? 'day' : 'days'} ago`
  if (ms >= MS.hour) return `${Math.floor(ms / MS.hour)} h ago`
  return `${Math.floor(ms / MS.minute)} min ago`
}

/** The root, then each group, only with two groups or more. */
function focusChips(twin: Twin): Chip[] {
  if (twin.groups.length < 2) return []
  const single = twin.roots.length === 1
  const roots = twin.roots.map((root) => ({
    focus: single ? null : root.id,
    label: root.robotId === null ? root.name : TWIN_COPY.wholeRobot
  }))
  return [...roots, ...twin.groups.map((group) => ({ focus: group.id, label: group.name }))]
}

/** The chip chosen on this computer, kept in local storage (in a try: it may be refused). */
function useTwinFocus(chips: readonly Chip[]): [string | null, (focus: string | null) => void] {
  const [chosen, setChosen] = useState<string | null>(() => {
    try {
      return localStorage.getItem(FOCUS_KEY)
    } catch {
      return null
    }
  })
  const choose = (focus: string | null): void => {
    setChosen(focus)
    try {
      if (focus === null) localStorage.removeItem(FOCUS_KEY)
      else localStorage.setItem(FOCUS_KEY, focus)
    } catch {
      // A refused write keeps the choice for this window only.
    }
  }
  return [chips.some((chip) => chip.focus === chosen) ? chosen : null, choose]
}

/** What a bound body's placement says: the mate order, the zero, the limits, the unit. */
function boundWords(
  binding: TwinBinding,
  joint: TwinJoint | undefined,
  point?: TwinPoint
): string[] {
  const placed = joint ? twinJointValue(joint.kind, binding, point) : { value: 0 }
  const outOfRange = binding.zeroState === 'out_of_range' || binding.reason === 'zero_out_of_range'
  const words: [boolean, string | null][] = [
    [joint?.fromMateOrder === true, TWIN_COPY.binding.fromMateOrder],
    [binding.zeroState === 'not_confirmed', TWIN_COPY.binding.zeroNotConfirmed],
    [outOfRange, TWIN_COPY.binding.zeroOutOfRange],
    [binding.lower === null && binding.upper === null, TWIN_COPY.binding.noLimits],
    [placed.value === null, placed.value === null ? placed.label : null]
  ]
  return words.flatMap(([shown, word]) => (shown && word ? [word] : []))
}

/** Why a body is placed as it is, or why it is not moved. */
function bindingWords(binding?: TwinBinding, joint?: TwinJoint, point?: TwinPoint): string[] {
  if (!binding) return []
  if (binding.status === 'bound') return boundWords(binding, joint, point)
  const { reason } = binding
  return reason && reason !== 'zero_out_of_range' ? [TWIN_COPY.binding[reason]] : []
}

/** Why a body is an outline box: its reason, or `Preparing geometry` while its row queues. */
function meshWord(body: TwinBody): string | null {
  if (body.mesh?.status === 'ready') return null
  if (body.reason) return TWIN_COPY.reason[body.reason]
  return body.mesh?.status === 'queued' ? TWIN_COPY.reason.preparing : null
}

/** One line per body that has something to say, then each broken link. */
function twinLines(
  twin: Twin,
  states: TwinStates,
  parts: ReadonlyMap<string, TwinPartData>
): Line[] {
  const bindings = new Map(twin.bindings.map((b) => [b.cadNodeId, b]))
  const joints = new Map(twin.joints.map((j) => [j.id, j]))
  const bodies = twin.bodies.flatMap((body): Line[] => {
    const binding = bindings.get(body.cadNodeId)
    const joint = binding?.jointId ? joints.get(binding.jointId) : undefined
    const point = binding?.channel
      ? parts.get(binding.partId)?.points.get(binding.channel)
      : undefined
    const label = states.bodies.get(body.cadNodeId)?.label ?? null
    const words = [label, meshWord(body), ...bindingWords(binding, joint, point)]
    const text = words.filter((word): word is string => word !== null).join(SEP)
    return text ? [{ id: body.cadNodeId, text }] : []
  })
  const links = twin.links.map((link) => ({
    id: `link:${link.cadNodeId}`,
    text: TWIN_COPY.linkBroken(link.name)
  }))
  return [...bodies, ...links]
}

interface ChipsProps {
  chips: readonly Chip[]
  focus: string | null
  onFocus: (focus: string | null) => void
}

function Chips({ chips, focus, onFocus }: ChipsProps): JSX.Element | null {
  if (chips.length === 0) return null
  return (
    <div className="bench-twin__chips">
      {chips.map((chip) => (
        <button
          key={chip.focus ?? ''}
          type="button"
          className="bench-twin__chip"
          aria-pressed={chip.focus === focus}
          onClick={() => onFocus(chip.focus)}
        >
          {chip.label}
        </button>
      ))}
    </div>
  )
}

interface NotesProps {
  states: TwinStates
  lines: readonly Line[]
  teamBusy?: boolean
  notice?: string | null
}

/** The legend of the states present, the body lines, the busy queue and the window's notice. */
function TwinNotes({ states, lines, teamBusy, notice }: NotesProps): JSX.Element {
  return (
    <>
      {states.legend.length > 0 && (
        <ul className="bench-twin__legend">
          {states.legend.map((key) => (
            <li key={key} data-state={key}>
              <span className="bench-twin__dot" aria-hidden="true" />
              {TWIN_COPY.legend[key]}
            </li>
          ))}
        </ul>
      )}
      {lines.length > 0 && (
        <ul className="bench-twin__labels">
          {lines.map((line) => (
            <li key={line.id}>{line.text}</li>
          ))}
        </ul>
      )}
      {teamBusy && <p className="bench-twin__line">{TWIN_COPY.teamBusy}</p>}
      {notice && <p className="bench-twin__line">{notice}</p>}
    </>
  )
}

interface CanvasProps extends TwinWindowProps {
  states: TwinStates
  data: ReadonlyMap<string, TwinPartData>
  focus: string | null
}

/** The viewer, each finding body's tags at its joint, and the line when it cannot draw here. */
function TwinCanvas({
  twin,
  meshes,
  states,
  data,
  focus,
  onJump,
  makeRenderer
}: CanvasProps): JSX.Element {
  const [unavailable, setUnavailable] = useState(false)
  const onUnavailable = useCallback(() => setUnavailable(true), [])
  const anchors = [...states.bodies.values()]
    .filter((view) => view.findingIds.length > 0)
    .map(({ cadNodeId, findingIds }) => ({
      cadNodeId,
      node: <FindingTagStrip findingIds={findingIds} onJump={onJump} />
    }))
  return (
    <>
      <div className="bench-twin__view">
        <TwinViewer
          {...{ twin, meshes, states, focus, anchors, makeRenderer, onUnavailable }}
          parts={data}
        />
      </div>
      {unavailable && <p className="bench-twin__line">{TWIN_COPY.unavailable}</p>}
    </>
  )
}

function frameClass({ enteredAt, mountedAt }: TwinWindowProps, finding: boolean): string {
  const entered = enteredAt !== undefined && mountedAt !== undefined && enteredAt > mountedAt
  const marks = [finding && 'bench-window--finding', entered && 'bench-window--enter']
  return ['bench-window bench-twin', ...marks].filter(Boolean).join(' ')
}

/** The `--warn` badge while a body's node is in a marked unit; a replay's window (given `now`)
 *  reads no marks and shows none: a recording is about the past. */
function SourceChanged(props: {
  projectId: string
  twin: Twin
  replay: boolean
}): JSX.Element | null {
  const changed = useTwinSourceChanged(props.replay ? null : props.projectId, props.twin)
  if (!changed) return null
  return <span className="bench-twin__changed">{TWIN_COPY.sourceChanged}</span>
}

export function TwinWindow(props: TwinWindowProps): JSX.Element {
  const { twin, onJump } = props
  const titleId = useId()
  const now = useWindowClock() // the wall clock: the sync time below is a real-world time
  const data = useTwinParts(props.parts)
  const at = props.now ?? now // a body's age: the replay's clock, else the wall clock
  const states = twinBodyStates({ twin, parts: data, findings: props.findings, now: at })
  const chips = focusChips(twin)
  const [focus, setFocus] = useTwinFocus(chips)
  const findingIds = [...new Set([...states.bodies.values()].flatMap((v) => v.findingIds))]
  const marked = findingIds.length > 0 || states.outlinedRoots.length > 0
  const meta = twin.syncedAt ? TWIN_COPY.meta(syncedAgo(twin.syncedAt, now)) : TWIN_COPY.metaUnknown
  const scene = props.now === undefined && twin.roots.some((root) => root.kind === 'scene_model')
  return (
    <section
      className={frameClass(props, marked)}
      aria-labelledby={titleId}
      data-span={props.span}
      data-kind="twin"
      data-bench-twin=""
    >
      <header className="bench-window__header" tabIndex={-1}>
        <h3 id={titleId} className="bench-window__title">
          {TWIN_COPY.title(twin.roots.map((root) => root.name))}
        </h3>
        <FindingTagStrip findingIds={findingIds} onJump={onJump} />
        <SourceChanged projectId={props.projectId} twin={twin} replay={props.now !== undefined} />
        <span className="bench-window__kind">{meta}</span>
      </header>
      <div className="bench-window__body bench-twin__body">
        <Chips chips={chips} focus={focus} onFocus={setFocus} />
        {twin.bodies.length > 0 && (
          <TwinCanvas {...props} states={states} data={data} focus={focus} />
        )}
        {scene && (
          <Suspense fallback={null}>
            <ScenePanel projectId={props.projectId} compact />
          </Suspense>
        )}
        <TwinNotes {...props} states={states} lines={twinLines(twin, states, data)} />
        {props.now === undefined /* a recorded session is read-only */ &&
          twin.bindings.map((binding) => (
            <TwinZeroForm
              key={binding.cadNodeId}
              {...{ projectId: props.projectId, twin, binding }}
              onChanged={props.onZeroChanged}
            />
          ))}
      </div>
      <footer className="bench-window__footer">{props.footer ?? TWIN_COPY.footer}</footer>
    </section>
  )
}
