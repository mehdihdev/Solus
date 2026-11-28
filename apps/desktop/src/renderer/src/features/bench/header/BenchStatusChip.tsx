/**
 * The header's status chip (live-bench.md §3). `Live · N parts` (a pulsing `--ok` dot) while some
 * part on the bench has fresh data, N counting every part on the bench, a greyed one included;
 * `Connected · no data yet` while a connection is open and nothing has arrived; `Session ended`
 * once every connection the bench had has ended; `Not connected` otherwise, also when a part's
 * data arrived and then stopped under an open connection (the picker's rule). Freshness and the
 * connections are the screen's (the ring and the sessions); the chip compares nothing.
 */
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchPart } from '../benchScreen.types'
import './benchHeader.css'

export interface BenchStatusChipProps {
  /** The parts on the bench, greyed ones included. */
  parts: readonly BenchPart[]
  /** The parts whose data is fresh now. */
  freshPartIds: ReadonlySet<string>
  /** The parts whose data arrived and then stopped (absent: none), as the picker reads them. */
  stalePartIds?: ReadonlySet<string>
  /** Connections the bench carries that are open. */
  openConnections: number
  /** Connections the bench carried that have ended. */
  endedConnections: number
}

interface ChipText {
  text: string
  live: boolean
}

function chipText(props: BenchStatusChipProps): ChipText {
  const { parts, freshPartIds, stalePartIds, openConnections, endedConnections } = props
  const { live, waiting, ended, off } = BENCH_COPY.status
  if (parts.some((part) => freshPartIds.has(part.partId))) {
    return { text: live(parts.length), live: true }
  }
  // `no data yet` is only true while nothing has arrived: data that came and stopped is not it.
  const stopped = parts.some((part) => stalePartIds?.has(part.partId))
  if (openConnections > 0) return { text: stopped ? off : waiting, live: false }
  return { text: endedConnections > 0 ? ended : off, live: false }
}

export function BenchStatusChip(props: BenchStatusChipProps): React.JSX.Element {
  const { text, live } = chipText(props)
  return (
    <span className="bench-status-chip" data-tone={live ? 'ok' : 'mut'}>
      <span
        className="bench-status-chip__dot"
        data-live={live ? '' : undefined}
        aria-hidden="true"
      />
      <span>{text}</span>
    </span>
  )
}
