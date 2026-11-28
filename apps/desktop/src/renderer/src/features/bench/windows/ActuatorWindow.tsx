/**
 * One actuator part's window (live-bench.md §6, "Actuator"): the value, the state line, the signal
 * select, the plot over the expected band with the commanded trace under it, the band line, the
 * limits line and the link's footer (ending with its clock word). The band turns red only while
 * an open finding names the shown channel: the window draws findings, it never judges a value.
 */
import type { JSX } from 'react'
import type { Finding } from '../../../lib/api/findings'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchPart, BenchSpan, PartViewBound, SessionLink } from '../benchScreen.types'
import type { PartCheck } from '../data/benchChecksApi'
import { clockWord } from '../data/benchClockWords'
import { BenchSignalSelect } from './BenchSignalSelect'
import { BenchPlot, BenchWindowFrame } from './BenchWindowFrame'
import {
  bandRange,
  shownPlot,
  shownValue,
  useLinkVia,
  usePartSignals,
  useShownSignal,
  windowRate,
  type ShownSignal
} from './benchWindowData'
import { bandFor, bandLine, findingNamesChannel, limitsLine, stateLine } from './benchStateLines'

/** What every single-part window takes from the grid. */
export interface PartWindowProps {
  part: BenchPart
  span: BenchSpan
  /** The part's check from the session's checks read, else undefined. */
  check: PartCheck | undefined
  /** The link that carries the part, else null. */
  link: SessionLink | null
  /** The part's open findings. */
  findings: readonly Finding[]
  /** The stored pick for this window, else undefined. */
  pick: string | undefined
  onPick: (key: string, signal: string) => void
  /** When the screen mounted: a window added later enters with its animation. */
  mountedAt: number
  /** False while the findings read is pending or failed: nothing reads `in range`. */
  findingsKnown?: boolean
  onJump?: (findingId: string) => void
}

const OWN_QUANTITY = 'position'

interface BodyProps extends PartWindowProps {
  shown: ShownSignal
}

interface ActuatorLines {
  value: string
  state: string | null
  band: PartViewBound | null
  tinted: boolean
}

/** What the body says of its shown signal; every line comes from checks, bounds and findings. */
function actuatorLines(props: BodyProps): ActuatorLines {
  const { part, check, findings, shown, findingsKnown } = props
  const { signal, series, freshness } = shown
  const value = shownValue(series, signal?.unit ?? null)
  if (!signal) return { value, state: null, band: null, tinted: false }
  return {
    value,
    state: stateLine(signal, part.view.limits, check, findings, freshness, findingsKnown),
    band: bandFor(part.view.bands, signal.signal),
    tinted: findings.some((finding) => findingNamesChannel(finding, signal.signal))
  }
}

/** The value and its one state line (the full text in its title). */
export function ValueRow({ value, state }: { value: string; state: string | null }): JSX.Element {
  return (
    <div className="bench-window__row">
      <span className="bench-window__value">{value}</span>
      {state && (
        <span className="bench-window__state" title={state}>
          {state}
        </span>
      )}
    </div>
  )
}

function ActuatorBody(props: BodyProps): JSX.Element {
  const { part, onPick, shown } = props
  const { signal } = shown
  const lines = actuatorLines(props)
  const plot = shownPlot(shown, bandRange(lines.band))
  // The band line only beside a drawn band (a one-sided bound is not a band).
  const bandText = plot.band ? bandLine(lines.band) : null
  const limits = limitsLine(part.view.limits)
  return (
    <>
      <ValueRow value={lines.value} state={lines.state} />
      {signal && (
        <BenchSignalSelect
          partName={part.view.name}
          options={shown.options}
          value={signal.signal}
          onChange={(value) => onPick(part.partId, value)}
        />
      )}
      <BenchPlot {...plot} tinted={lines.tinted} />
      {bandText && <p className="bench-window__line">{bandText}</p>}
      {limits && <p className="bench-window__line">{limits}</p>}
    </>
  )
}

export function ActuatorWindow(props: PartWindowProps): JSX.Element {
  const { part, span, link, findings, pick, mountedAt, onJump } = props
  const signals = usePartSignals(part.view)
  const shown = useShownSignal(signals, pick, OWN_QUANTITY)
  const via = useLinkVia(link)
  const rate = windowRate(link)
  return (
    <BenchWindowFrame
      kind="actuator"
      title={BENCH_COPY.window.part(part.view.name, part.view.model)}
      span={span}
      partIds={[part.partId]}
      findingIds={findings.map((finding) => finding.id)}
      freshness={shown.freshness}
      identifying={part.view.status.kind === 'identifying'}
      rateHz={rate}
      footer={BENCH_COPY.window.footer(rate, link?.dropped ?? null, via, clockWord(link))}
      enteredAt={part.addedAt}
      mountedAt={mountedAt}
      onJump={onJump}
    >
      <ActuatorBody {...props} shown={shown} />
    </BenchWindowFrame>
  )
}
