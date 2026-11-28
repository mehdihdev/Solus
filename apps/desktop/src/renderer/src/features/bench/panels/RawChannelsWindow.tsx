/**
 * The Raw channels window (live-bench.md §6, "Raw channels"): one row per signal of a device that
 * resolves to no part (a plain connection's channels too), with its latest number from the client
 * ring and the rate the session link counted for that device (none when it counted none), the
 * verdict `No part`, and `View raw`, which opens a plot under the row.
 * Mapping a channel to a part is P6 and is not offered.
 */
import { useId, useState, type JSX } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchSpan, SessionLink } from '../benchScreen.types'
import { useBenchSeries } from '../data/benchSampleRing'
import { BenchPlot, BenchWindowFrame } from '../windows/BenchWindowFrame'
import { useWindowClock } from '../windows/benchWindowData'
import { formatAmount, freshnessOf, type Freshness } from '../windows/benchStateLines'
import './benchPanels.css'

const SEP = ' · '

/** One raw row; `rawChannelRows` (in `benchPanelRows`) lists them. */
export interface RawChannelRow {
  deviceId: string
  signal: string
}

export interface RawChannelsWindowProps {
  rows: readonly RawChannelRow[]
  /** The bench's session links: a row's rate is its device's own unresolved link row. */
  links: readonly SessionLink[]
  span: BenchSpan
  enteredAt?: number
  mountedAt?: number
}

/** `512 · 50 Hz`; a stopped row keeps its last value with `last data 4 s ago` for the rate. */
function reading(last: { v: number } | null, rateHz: number | null, freshness: Freshness): string {
  if (!last) return BENCH_COPY.window.noData
  const value = formatAmount(last.v, null)
  if (freshness.kind === 'stale') return `${value}${SEP}${BENCH_COPY.window.lastData(freshness.ms)}`
  return rateHz === null ? value : `${value}${SEP}${BENCH_COPY.raw.rate(rateHz)}`
}

interface RawRowProps {
  row: RawChannelRow
  /** The rate the link carrying the row's device counted, else null (no rate is shown). */
  rateHz: number | null
  now: number
}

function RawRow({ row, rateHz, now }: RawRowProps): JSX.Element {
  const [open, setOpen] = useState(false)
  const nameId = useId()
  const series = useBenchSeries(row.deviceId, row.signal)
  const freshness = freshnessOf(series.lastArrival, now)
  const stale = freshness.kind === 'stale'
  return (
    <li className={stale ? 'bench-raw__row bench-raw__row--stale' : 'bench-raw__row'}>
      <span id={nameId} className="bench-raw__name">
        {`${row.deviceId}${SEP}${row.signal}`}
      </span>
      <span className="bench-raw__reading">{reading(series.last, rateHz, freshness)}</span>
      <span className="bench-raw__verdict">{BENCH_COPY.raw.noPart}</span>
      <button
        type="button"
        className="bench-raw__view"
        aria-expanded={open}
        aria-describedby={nameId}
        onClick={() => setOpen((was) => !was)}
      >
        {BENCH_COPY.raw.viewRaw}
      </button>
      {open && (
        <div className="bench-raw__plot">
          <BenchPlot values={series.values} range={null} band={null} />
        </div>
      )}
    </li>
  )
}

/**
 * The rate the server counted for the device itself: its own row with `resolved` false
 * (bench-sessions.md §7). A board's row counts only the packets that resolved, so it is never read.
 */
const linkRate = (links: readonly SessionLink[], deviceId: string): number | null =>
  links.find((link) => !link.resolved && link.source === deviceId)?.rate_hz ?? null

export function RawChannelsWindow(props: RawChannelsWindowProps): JSX.Element {
  const { rows, links, span, enteredAt, mountedAt } = props
  // One clock for the window, not one per row.
  const now = useWindowClock()
  return (
    <BenchWindowFrame
      kind="raw"
      title={BENCH_COPY.window.titles.raw(rows.length)}
      span={span}
      partIds={[]}
      findingIds={[]}
      enteredAt={enteredAt}
      mountedAt={mountedAt}
    >
      <ul className="bench-raw">
        {rows.map((row) => (
          <RawRow
            key={`${row.deviceId}\u0000${row.signal}`}
            row={row}
            rateHz={linkRate(links, row.deviceId)}
            now={now}
          />
        ))}
      </ul>
    </BenchWindowFrame>
  )
}
