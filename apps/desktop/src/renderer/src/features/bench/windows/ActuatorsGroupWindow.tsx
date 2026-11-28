/**
 * The Actuators window (live-bench.md §6, "Actuators"): two or more actuator parts in one window.
 * Tabs per sub-assembly only when there are two or more groups (`Other · N` last), one signal
 * select for the whole window that every tile with the signal follows, and tiles with the name,
 * the value, a small plot and a one-line state line. `focusPart` selects a part's tab and rings
 * its tile (the picker's "scroll to its window").
 */
import {
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
  type JSX,
  type Ref
} from 'react'
import type { Finding } from '../../../lib/api/findings'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchPart, BenchSpan, BenchWindowGroup, PartSignal } from '../benchScreen.types'
import type { PartCheck } from '../data/benchChecksApi'
import { resolvePartSignals } from '../data/benchPartSignals'
import { useBenchRing, useBenchSeries } from '../data/benchSampleRing'
import { channelQuantity } from '../layout/benchWindowKind'
import { BenchSignalSelect, type SignalOption } from './BenchSignalSelect'
import { BenchPlot, BenchWindowFrame } from './BenchWindowFrame'
import {
  pickedSignal,
  seriesInUnit,
  shownValue,
  useBenchDevices,
  usePartFreshness
} from './benchWindowData'
import { stateLine } from './benchStateLines'
import { FindingTagStrip } from './FindingTagStrip'

/** The pick key of the Actuators window (layout model: `picks.actuators`). */
const PICK_KEY = 'actuators'
const OWN_QUANTITY = 'position'
const RING_MS = 1600
const TILE_PLOT = { w: 120, h: 28 } as const
const NO_FINDINGS: readonly Finding[] = []

export interface ActuatorsGroupHandle {
  focusPart: (partId: string) => void
}

export interface ActuatorsGroupWindowProps {
  /** The window's actuator parts, in bench order. */
  parts: readonly BenchPart[]
  groups: readonly BenchWindowGroup[]
  span: BenchSpan
  checks: ReadonlyMap<string, PartCheck>
  findingsByPart: ReadonlyMap<string, readonly Finding[]>
  /** The stored pick of the window: a quantity. */
  pick: string | undefined
  onPick: (key: string, signal: string) => void
  mountedAt: number
  /** False while the findings read is pending or failed: no tile reads `in range`. */
  findingsKnown?: boolean
  onJump?: (findingId: string) => void
  ref?: Ref<ActuatorsGroupHandle>
}

const sentence = (quantity: string): string =>
  quantity === '' ? quantity : quantity[0].toUpperCase() + quantity.slice(1).replaceAll('_', ' ')

/** One option per quantity any tile has, in the order the tiles list them. */
function quantityOptions(signalsByPart: ReadonlyMap<string, PartSignal[]>): SignalOption[] {
  const options = new Map<string, SignalOption>()
  for (const signal of [...signalsByPart.values()].flat()) {
    const value = channelQuantity(signal.signal)
    const primary = signal.role === 'primary' || options.get(value)?.primary === true
    options.set(value, { value, label: sentence(value), primary })
  }
  return [...options.values()]
}

const tabLabel = (group: BenchWindowGroup): string =>
  group.id === null
    ? BENCH_COPY.window.other(group.partIds.length)
    : BENCH_COPY.window.group(group.name, group.partIds.length)

interface TileProps {
  part: BenchPart
  signals: readonly PartSignal[]
  quantity: string | null
  check: PartCheck | undefined
  findings: readonly Finding[]
  ringed: boolean
  findingsKnown?: boolean
  onJump?: (findingId: string) => void
}

function tileClass(findings: number, ringed: boolean, stale: boolean): string {
  return ['bench-tile', findings > 0 && 'bench-tile--finding', ringed && 'bench-tile--ringed']
    .concat(stale ? ['bench-window__body--stale'] : [])
    .filter(Boolean)
    .join(' ')
}

/** The tile's value and small plot; none on a part that has no such signal at all. */
function TileReading({ signal }: { signal: PartSignal }): JSX.Element {
  const series = useBenchSeries(signal.deviceId, signal.signal)
  return (
    <>
      <span className="bench-tile__value">{shownValue(series, signal.unit)}</span>
      <BenchPlot
        values={seriesInUnit(series, signal.unit).values}
        range={null}
        band={null}
        {...TILE_PLOT}
      />
    </>
  )
}

function ActuatorTile(props: TileProps): JSX.Element {
  const { part, signals, quantity, check, findings, ringed, findingsKnown, onJump } = props
  const signal = signals.find((entry) => channelQuantity(entry.signal) === quantity) ?? null
  const freshness = usePartFreshness(signals)
  const line = signal
    ? stateLine(signal, part.view.limits, check, findings, freshness, findingsKnown)
    : null
  return (
    <div
      className={tileClass(findings.length, ringed, freshness.kind === 'stale')}
      data-bench-tile={part.partId}
    >
      <div className="bench-tile__head">
        <span className="bench-tile__name">{part.view.name}</span>
        <FindingTagStrip findingIds={findings.map((finding) => finding.id)} onJump={onJump} />
      </div>
      {signal && <TileReading signal={signal} />}
      {line && (
        <span className="bench-window__state" title={line}>
          {line}
        </span>
      )}
    </div>
  )
}

interface TabsProps {
  groups: readonly BenchWindowGroup[]
  active: number
  onSelect: (index: number) => void
}

function GroupTabs({ groups, active, onSelect }: TabsProps): JSX.Element {
  const tabs = useRef<(HTMLButtonElement | null)[]>([])
  const step = (from: number, by: number): void => {
    const next = (from + by + groups.length) % groups.length
    onSelect(next)
    tabs.current[next]?.focus()
  }
  const onKey = (index: number, key: string): void => {
    if (key === 'ArrowRight') step(index, 1)
    if (key === 'ArrowLeft') step(index, -1)
  }
  return (
    <div className="bench-tabs" role="tablist">
      {groups.map((group, index) => (
        <button
          key={group.id ?? 'other'}
          ref={(node) => {
            tabs.current[index] = node
          }}
          type="button"
          role="tab"
          className="bench-tab"
          aria-selected={index === active}
          tabIndex={index === active ? 0 : -1}
          onClick={() => onSelect(index)}
          onKeyDown={(event) => onKey(index, event.key)}
        >
          {tabLabel(group)}
        </button>
      ))}
    </div>
  )
}

interface AgwFocus {
  active: number
  setActive: (index: number) => void
  ringed: string | null
}

/** The tab shown and the tile ringed; `focusPart` sets both, the ring fades after a moment. */
function useGroupFocus(
  groups: readonly BenchWindowGroup[],
  ref?: Ref<ActuatorsGroupHandle>
): AgwFocus {
  const [active, setActive] = useState(0)
  const [ringed, setRinged] = useState<string | null>(null)
  useImperativeHandle(
    ref,
    () => ({
      focusPart: (partId: string) => {
        const index = groups.findIndex((group) => group.partIds.includes(partId))
        if (index >= 0) setActive(index)
        setRinged(partId)
      }
    }),
    [groups]
  )
  useEffect(() => {
    if (ringed === null) return
    const timer = setTimeout(() => setRinged(null), RING_MS)
    return () => clearTimeout(timer)
  }, [ringed])
  return { active: Math.min(active, Math.max(groups.length - 1, 0)), setActive, ringed }
}

export function ActuatorsGroupWindow(props: ActuatorsGroupWindowProps): JSX.Element {
  const { parts, groups, span, checks, findingsByPart, pick, onPick, mountedAt, onJump } = props
  // Read apart from `props`: the handle's ref is not read during render.
  const { ref, findingsKnown } = props
  const devices = useBenchDevices()
  // The nearest ring: under a replay the run's own, never the live one.
  const { ring } = useBenchRing()
  const signalsByPart = useMemo(
    () => new Map(parts.map((p) => [p.partId, resolvePartSignals(p.view, devices, ring.signals)])),
    [parts, devices, ring]
  )
  const options = quantityOptions(signalsByPart)
  const quantity = pickedSignal(options, pick, OWN_QUANTITY)
  const { active, setActive, ringed } = useGroupFocus(groups, ref)
  const shownIds = new Set(
    groups.length > 1 ? (groups[active]?.partIds ?? []) : parts.map((p) => p.partId)
  )
  const title = BENCH_COPY.window.titles.actuators(parts.length)
  const findingIds = [
    ...new Set(parts.flatMap((p) => (findingsByPart.get(p.partId) ?? []).map((f) => f.id)))
  ]
  return (
    <BenchWindowFrame
      kind="actuators"
      title={title}
      span={span}
      partIds={parts.map((p) => p.partId)}
      findingIds={findingIds}
      enteredAt={Math.min(...parts.map((p) => p.addedAt))}
      mountedAt={mountedAt}
      onJump={onJump}
    >
      {groups.length > 1 && <GroupTabs groups={groups} active={active} onSelect={setActive} />}
      {quantity !== null && (
        <BenchSignalSelect
          partName={title}
          options={options}
          value={quantity}
          onChange={(value) => onPick(PICK_KEY, value)}
        />
      )}
      <div className="bench-tiles" role={groups.length > 1 ? 'tabpanel' : undefined}>
        {parts
          .filter((p) => shownIds.has(p.partId))
          .map((p) => (
            <ActuatorTile
              key={p.partId}
              part={p}
              signals={signalsByPart.get(p.partId) ?? []}
              quantity={quantity}
              check={checks.get(p.partId)}
              findings={findingsByPart.get(p.partId) ?? NO_FINDINGS}
              ringed={ringed === p.partId}
              findingsKnown={findingsKnown}
              onJump={onJump}
            />
          ))}
      </div>
    </BenchWindowFrame>
  )
}
