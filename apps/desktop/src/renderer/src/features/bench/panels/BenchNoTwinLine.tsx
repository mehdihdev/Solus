/**
 * The grid-wide no-twin line (live-bench.md §6, "No-twin line"): one sentence while some part on
 * the bench has no CAD link (`cad_node_id` null). A linked part is drawn by the Digital twin.
 * Nothing on an empty bench.
 */
import type { JSX } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchPart } from '../benchScreen.types'
import './benchPanels.css'

export interface BenchNoTwinLineProps {
  parts: readonly BenchPart[]
}

function unlinkedLine(unlinked: number): string | null {
  if (unlinked === 0) return null
  return unlinked === 1 ? BENCH_COPY.noTwin.one : BENCH_COPY.noTwin.many
}

export function BenchNoTwinLine({ parts }: BenchNoTwinLineProps): JSX.Element | null {
  const unlinked = unlinkedLine(parts.filter((p) => p.view.cad_node_id === null).length)
  if (!unlinked) return null
  return (
    <div className="bench-notwin">
      <p>{unlinked}</p>
    </div>
  )
}
