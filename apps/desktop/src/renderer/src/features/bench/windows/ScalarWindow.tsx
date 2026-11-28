/**
 * A scalar part's window (live-bench.md §6, "Scalar"): a sensor that is neither an actuator nor
 * an IMU, or a lone board with bare column names. One plot with a signal select; a declared
 * signal with no data reads `no data yet`; a part that lists and streams no signal says so.
 */
import type { JSX } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'
import { clockWord } from '../data/benchClockWords'
import { ValueRow, type PartWindowProps } from './ActuatorWindow'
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
import { bandFor } from './benchStateLines'

function ScalarBody({
  part,
  onPick,
  shown
}: PartWindowProps & { shown: ShownSignal }): JSX.Element {
  const { signal, series, options } = shown
  if (!signal) return <p className="bench-window__empty">{BENCH_COPY.window.noSignals}</p>
  const plot = shownPlot(shown, bandRange(bandFor(part.view.bands, signal.signal)))
  return (
    <>
      <ValueRow value={shownValue(series, signal.unit)} state={null} />
      <BenchSignalSelect
        partName={part.view.name}
        options={options}
        value={signal.signal}
        onChange={(value) => onPick(part.partId, value)}
      />
      <BenchPlot values={plot.values} range={plot.range} band={plot.band} />
    </>
  )
}

export function ScalarWindow(props: PartWindowProps): JSX.Element {
  const { part, span, link, findings, pick, mountedAt, onJump } = props
  const signals = usePartSignals(part.view)
  const shown = useShownSignal(signals, pick, null)
  const via = useLinkVia(link)
  const rate = windowRate(link)
  return (
    <BenchWindowFrame
      kind="scalar"
      title={BENCH_COPY.window.part(part.view.name, part.view.model)}
      span={span}
      partIds={[part.partId]}
      findingIds={findings.map((finding) => finding.id)}
      freshness={signals.length > 0 ? shown.freshness : undefined}
      identifying={part.view.status.kind === 'identifying'}
      rateHz={rate}
      footer={BENCH_COPY.window.footer(rate, link?.dropped ?? null, via, clockWord(link))}
      enteredAt={part.addedAt}
      mountedAt={mountedAt}
      onJump={onJump}
    >
      <ScalarBody {...props} shown={shown} />
    </BenchWindowFrame>
  )
}
