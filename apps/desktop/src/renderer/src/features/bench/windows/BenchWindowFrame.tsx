/**
 * The frame every bench window sits in (live-bench.md §6, "The frame"), and the plot over its
 * band the part windows share. The frame draws what it is given: a stopped part greys
 * (`data-stale`), a part being identified shows its rate only. The window clock, the part's
 * signals and freshness from the one realtime source and the ring live in `benchWindowData`.
 */
import { useId, type JSX, type ReactNode } from 'react'
import { Spark } from '../../../components/ui/Spark'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchSpan, BenchWindowKind } from '../benchScreen.types'
import { useBenchRing } from '../data/benchSampleRing'
import { footerText, type PlotRange } from './benchWindowData'
import type { Freshness } from './benchStateLines'
import { FindingTagStrip } from './FindingTagStrip'
import './benchWindows.css'

/** The share of the band's width shown above and below it when the band sets the plot's range. */
const BAND_MARGIN = 0.25
const PERCENT = 100
/** The empty px Spark leaves above and below its trace (`components/ui/Spark.tsx`). */
const TRACE_INSET_PX = 2

export interface BenchWindowFrameProps {
  kind: BenchWindowKind
  title: string
  span: BenchSpan
  partIds: readonly string[]
  /** The open findings of the window's parts: their tags sit in the header. */
  findingIds: readonly string[]
  /** Part windows only: how recent the part's data is. */
  freshness?: Freshness
  identifying?: boolean
  /** The raw rate shown while the part is identified. */
  rateHz?: number | null
  /** The footer while the data is fresh. */
  footer?: string | null
  /** When the window's part was added, and when the screen mounted: only a later add animates. */
  enteredAt?: number
  mountedAt?: number
  onJump?: (findingId: string) => void
  children?: ReactNode
}

export interface BenchPlotProps {
  values: readonly number[]
  /** The commanded trace, drawn in `--mut` under the measured one. */
  commanded?: readonly number[]
  /** The display range, else null. */
  range: PlotRange | null
  /** The expected band, drawn behind the plot; null draws no band layer. */
  band: PlotRange | null
  /** An open finding names the shown channel: the band turns red. */
  tinted?: boolean
  w?: number
  h?: number
}

function yRange(range: PlotRange | null, band: PlotRange | null): PlotRange | null {
  if (range) return range
  if (!band) return null
  const margin = (band.hi - band.lo) * BAND_MARGIN
  return { lo: band.lo - margin, hi: band.hi + margin }
}

/**
 * The plot's one vertical range: the display range or band, widened by every trace drawn, so a
 * reading outside it is drawn, never clipped. Null with neither and no point.
 */
function spanned(y: PlotRange | null, traces: readonly (readonly number[])[]): PlotRange | null {
  const all = traces.flat()
  if (all.length === 0) return y
  const lo = Math.min(...all)
  const hi = Math.max(...all)
  return y ? { lo: Math.min(y.lo, lo), hi: Math.max(y.hi, hi) } : { lo, hi }
}

const plotBounds = (y: PlotRange | null): { yMin?: number; yMax?: number } =>
  y ? { yMin: y.lo, yMax: y.hi } : {}

const clampPercent = (n: number): number => Math.min(PERCENT, Math.max(0, n))

interface BandLayerProps {
  band: PlotRange
  y: PlotRange
  h: number
  tinted: boolean
}

/** The band placed with the traces' own mapping (Spark keeps `TRACE_INSET_PX` above and below). */
function BandLayer({ band, y, h, tinted }: BandLayerProps): JSX.Element {
  const span = y.hi - y.lo || 1
  const edge = (v: number): number =>
    TRACE_INSET_PX + ((y.hi - v) / span) * (h - 2 * TRACE_INSET_PX)
  const top = clampPercent((edge(band.hi) / h) * PERCENT)
  const bottom = clampPercent(((h - edge(band.lo)) / h) * PERCENT)
  const className = tinted ? 'bench-plot__band bench-plot__band--finding' : 'bench-plot__band'
  return <span className={className} style={{ top: `${top}%`, bottom: `${bottom}%` }} />
}

interface PlotTraceProps {
  name: string | number
  w: number
  h: number
  children: ReactNode
}

/** One trace stretched over its plot box: the trace is drawn `w` by `h` and this layer scales
 *  it to the box, so the newest samples stay inside a plot of any width. */
export function PlotTrace({ name, w, h, children }: PlotTraceProps): JSX.Element {
  return (
    <svg
      className="bench-plot__trace"
      data-trace={name}
      viewBox={`0 0 ${w} ${h}`}
      preserveAspectRatio="none"
    >
      {children}
    </svg>
  )
}

/** A plot over its expected band (8% `--ok`, dashed edges), the commanded trace under it. */
export function BenchPlot(props: BenchPlotProps): JSX.Element {
  const { values, commanded, range, band, tinted = false, w = 240, h = 64 } = props
  const y = spanned(yRange(range, band), commanded ? [values, commanded] : [values])
  const bounds = plotBounds(y)
  return (
    <div className="bench-plot" style={{ height: h }} data-tinted={tinted ? '' : undefined}>
      {band && y && <BandLayer band={band} y={y} h={h} tinted={tinted} />}
      {commanded && (
        <PlotTrace name="commanded" w={w} h={h}>
          <Spark values={commanded} w={w} h={h} color="var(--mut)" fill={false} {...bounds} />
        </PlotTrace>
      )}
      <PlotTrace name="measured" w={w} h={h}>
        <Spark values={values} w={w} h={h} color="var(--sw)" fill={false} {...bounds} />
      </PlotTrace>
    </div>
  )
}

function frameClass(props: BenchWindowFrameProps): string {
  const { findingIds, enteredAt, mountedAt } = props
  const entered = enteredAt !== undefined && mountedAt !== undefined && enteredAt > mountedAt
  return [
    'bench-window',
    findingIds.length > 0 ? 'bench-window--finding' : null,
    entered ? 'bench-window--enter' : null
  ]
    .filter((name): name is string => name !== null)
    .join(' ')
}

interface HeaderProps {
  titleId: string
  title: string
  kind: BenchWindowKind
  findingIds: readonly string[]
  identifying: boolean
  onJump?: (findingId: string) => void
}

function FrameHeader({
  titleId,
  title,
  kind,
  findingIds,
  identifying,
  onJump
}: HeaderProps): JSX.Element {
  return (
    <header className="bench-window__header" tabIndex={-1}>
      <h3 id={titleId} className="bench-window__title">
        {title}
      </h3>
      <FindingTagStrip findingIds={findingIds} onJump={onJump} />
      {identifying && (
        <span className="bench-window__identifying">
          <span className="bench-window__dot" aria-hidden="true" />
          {BENCH_COPY.window.identifying}
        </span>
      )}
      <span className="bench-window__kind">{BENCH_COPY.window.kinds[kind]}</span>
    </header>
  )
}

/** The link's rate; with none, `no data yet` only while nothing arrived, else nothing. */
function identifyingBody(
  rateHz: number | null | undefined,
  freshness: Freshness | undefined
): string | null {
  if (rateHz !== null && rateHz !== undefined) return BENCH_COPY.raw.rate(rateHz)
  return freshness === undefined || freshness.kind === 'none' ? BENCH_COPY.window.noData : null
}

function FrameBody(props: BenchWindowFrameProps): ReactNode {
  if (!props.identifying) return props.children
  const rate = identifyingBody(props.rateHz, props.freshness)
  return rate === null ? null : <span className="bench-window__rate">{rate}</span>
}

export function BenchWindowFrame(props: BenchWindowFrameProps): JSX.Element {
  const { kind, title, span, partIds, findingIds, freshness, identifying = false } = props
  const titleId = useId()
  const stale = freshness?.kind === 'stale'
  const { driven } = useBenchRing()
  const footer = footerText(freshness, props.footer ?? null, driven)
  return (
    <section
      className={frameClass(props)}
      aria-labelledby={titleId}
      data-span={span}
      data-kind={kind}
      data-bench-part={partIds.join(' ')}
      data-stale={stale ? '' : undefined}
    >
      <FrameHeader
        titleId={titleId}
        title={title}
        kind={kind}
        findingIds={findingIds}
        identifying={identifying}
        onJump={props.onJump}
      />
      <div
        className={stale ? 'bench-window__body bench-window__body--stale' : 'bench-window__body'}
      >
        <FrameBody {...props} />
      </div>
      {footer && <footer className="bench-window__footer">{footer}</footer>}
    </section>
  )
}
