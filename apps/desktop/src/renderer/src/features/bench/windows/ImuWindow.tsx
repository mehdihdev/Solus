/**
 * An IMU part's window (live-bench.md §6, "IMU"): the values and overlaid plots (`--sw`, `--ok`,
 * `--warn`, `--acc`) of the picked choice, one select listing the groups the part has, then each
 * of its other signals as a single choice, and the rates line beside the orientation group when
 * the part streams rotation rates. Every signal of the part can be shown here. The footer names
 * no device and ends with the link's clock word (`100 Hz · 0 dropped · clock ok`).
 */
import type { JSX } from 'react'
import { Spark } from '../../../components/ui/Spark'
import { BENCH_COPY } from '../benchCopy.constants'
import type { PartSignal } from '../benchScreen.types'
import { clockWord } from '../data/benchClockWords'
import { useBenchSeries, type BenchSeriesWindow } from '../data/benchSampleRing'
import { channelQuantity } from '../layout/benchWindowKind'
import type { PartWindowProps } from './ActuatorWindow'
import { BenchSignalSelect, type SignalOption } from './BenchSignalSelect'
import { BenchWindowFrame, PlotTrace } from './BenchWindowFrame'
import {
  seriesInUnit,
  usePartFreshness,
  usePartSignals,
  windowRate,
  type SeriesInUnit
} from './benchWindowData'
import { formatAmount, unitSymbol } from './benchStateLines'

type ImuGroup = keyof typeof BENCH_COPY.imu.groups

const GROUP_ORDER: readonly ImuGroup[] = ['orientation', 'quaternion', 'accel', 'gyro']
const EULER = new Set(['roll', 'pitch', 'yaw', 'orientation'])
const QUATERNION = 'quat'
/** Rotation rates need three axes for the rates line. */
const AXES = 3
/** The most signals one group shows (a quaternion's four); the rest are single choices. */
const SLOTS = 4
const TRACE_COLOURS = ['var(--sw)', 'var(--ok)', 'var(--warn)', 'var(--acc)'] as const
const PLOT_W = 240
const PLOT_H = 64

/** One choice of the select: a group of the part's signals, or one other signal of the part. */
interface ImuChoice {
  value: string
  label: string
  signals: readonly PartSignal[]
}

function groupOf(signal: PartSignal, euler: boolean): ImuGroup | null {
  const quantity = channelQuantity(signal.signal)
  if (quantity === 'accel' || quantity === 'gyro') return quantity
  if (quantity === QUATERNION) return euler ? 'quaternion' : 'orientation'
  return EULER.has(quantity) || signal.display === 'orientation' ? 'orientation' : null
}

/** The groups the part has, in the groups' order, then every other signal as a single choice. */
function imuChoices(signals: readonly PartSignal[]): ImuChoice[] {
  const euler = signals.some(
    (s) => channelQuantity(s.signal) !== QUATERNION && groupOf(s, false) === 'orientation'
  )
  const groups = GROUP_ORDER.flatMap((group): ImuChoice[] => {
    const members = signals.filter((signal) => groupOf(signal, euler) === group).slice(0, SLOTS)
    return members.length === 0
      ? []
      : [{ value: group, label: BENCH_COPY.imu.groups[group], signals: members }]
  })
  const grouped = new Set(groups.flatMap((choice) => choice.signals))
  const singles = signals
    .filter((signal) => !grouped.has(signal))
    .map((signal) => ({ value: signal.signal, label: signal.label, signals: [signal] }))
  return [...groups, ...singles]
}

/** Four series at fixed slots, so the hooks run in the same order on every render; each is in
 * its signal's declared unit when its samples convert to it. */
function useAxes(signals: readonly PartSignal[] | undefined): SeriesInUnit[] {
  const list = signals ?? []
  const device = (i: number): string | null => list[i]?.deviceId ?? null
  const name = (i: number): string | null => list[i]?.signal ?? null
  const slots: BenchSeriesWindow[] = [
    useBenchSeries(device(0), name(0)),
    useBenchSeries(device(1), name(1)),
    useBenchSeries(device(2), name(2)),
    useBenchSeries(device(3), name(3))
  ]
  return list.slice(0, SLOTS).map((signal, i) => seriesInUnit(slots[i], signal.unit))
}

const axisName = (signal: PartSignal): string =>
  signal.signal.slice(signal.signal.lastIndexOf('.') + 1)

/** `rates 0.4 · 0.1 · 0.0 °/s` from the last rotation rates, else null. */
function ratesLine(
  gyro: readonly PartSignal[] | undefined,
  rates: readonly SeriesInUnit[]
): string | null {
  if (!gyro || gyro.length < AXES || !gyro.every((signal) => signal.live)) return null
  const [x, y, z] = rates.map((series) => series.last)
  if (x == null || y == null || z == null) return null
  return BENCH_COPY.imu.rates(x, y, z, unitSymbol(rates[0].unit) ?? '').trim()
}

function ImuPlot({ axes }: { axes: readonly SeriesInUnit[] }): JSX.Element {
  const all = axes.flatMap((series) => series.values)
  const bounds = all.length > 0 ? { yMin: Math.min(...all), yMax: Math.max(...all) } : {}
  return (
    <div className="bench-plot" style={{ height: PLOT_H }}>
      {axes.map((series, i) => (
        <PlotTrace key={i} name={i} w={PLOT_W} h={PLOT_H}>
          <Spark
            values={series.values}
            w={PLOT_W}
            h={PLOT_H}
            color={TRACE_COLOURS[i]}
            fill={false}
            {...bounds}
          />
        </PlotTrace>
      ))}
    </div>
  )
}

function ImuValues({
  signals,
  axes
}: {
  signals: readonly PartSignal[]
  axes: readonly SeriesInUnit[]
}): JSX.Element {
  return (
    <div className="bench-imu__values">
      {signals.map((signal, i) => {
        const shown = axes[i]
        return (
          <span key={signal.signal} className="bench-imu__value" data-axis={i}>
            <span className="bench-imu__label">{axisName(signal)}</span>
            {shown?.last == null ? BENCH_COPY.window.noData : formatAmount(shown.last, shown.unit)}
          </span>
        )
      })}
    </div>
  )
}

interface ImuBodyProps {
  partName: string
  choices: readonly ImuChoice[]
  picked: ImuChoice
  onPick: (value: string) => void
}

function ImuBody({ partName, choices, picked, onPick }: ImuBodyProps): JSX.Element {
  const axes = useAxes(picked.signals)
  const gyro = choices.find((choice) => choice.value === 'gyro')?.signals
  const rates = useAxes(gyro)
  const line = picked.value === 'orientation' ? ratesLine(gyro, rates) : null
  const options: SignalOption[] = choices.map(({ value, label }) => ({ value, label }))
  return (
    <>
      <ImuValues signals={picked.signals} axes={axes} />
      <BenchSignalSelect
        partName={partName}
        options={options}
        value={picked.value}
        onChange={onPick}
      />
      <ImuPlot axes={axes} />
      {line && <p className="bench-window__line">{line}</p>}
    </>
  )
}

/** The stored pick (a group or one signal's name), else the first choice. */
const pickedChoice = (choices: readonly ImuChoice[], pick: string | undefined): ImuChoice | null =>
  choices.find((choice) => choice.value === pick) ?? choices[0] ?? null

export function ImuWindow(props: PartWindowProps): JSX.Element {
  const { part, span, link, findings, pick, onPick, mountedAt, onJump } = props
  const signals = usePartSignals(part.view)
  const freshness = usePartFreshness(signals)
  const choices = imuChoices(signals)
  const picked = pickedChoice(choices, pick)
  const rate = windowRate(link)
  return (
    <BenchWindowFrame
      kind="imu"
      title={BENCH_COPY.window.part(part.view.name, part.view.model)}
      span={span}
      partIds={[part.partId]}
      findingIds={findings.map((finding) => finding.id)}
      freshness={freshness}
      identifying={part.view.status.kind === 'identifying'}
      rateHz={rate}
      footer={BENCH_COPY.window.footer(rate, link?.dropped ?? null, null, clockWord(link))}
      enteredAt={part.addedAt}
      mountedAt={mountedAt}
      onJump={onJump}
    >
      {picked === null ? (
        <p className="bench-window__empty">{BENCH_COPY.window.noSignals}</p>
      ) : (
        <ImuBody
          partName={part.view.name}
          choices={choices}
          picked={picked}
          onPick={(value) => onPick(part.partId, value)}
        />
      )}
    </BenchWindowFrame>
  )
}
