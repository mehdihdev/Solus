/**
 * A window's signal select (live-bench.md §6, "Signal dropdown"): a native `select` named
 * `Signal for <part>` whose options are the part's signal labels. More data from one part is a
 * choice inside its window, never another window. Names are rendered as text.
 */
import type { JSX } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'

/** One option of the select; `signalOptions` (in `benchWindowData`) makes them. */
export interface SignalOption {
  value: string
  label: string
  primary?: boolean
}

export interface BenchSignalSelectProps {
  /** The name the select is labelled with: the part, or the window for a group. */
  partName: string
  options: readonly SignalOption[]
  value: string
  onChange: (value: string) => void
}

export function BenchSignalSelect({
  partName,
  options,
  value,
  onChange
}: BenchSignalSelectProps): JSX.Element {
  return (
    <select
      className="bench-signal-select"
      aria-label={BENCH_COPY.window.signalFor(partName)}
      value={value}
      onChange={(event) => onChange(event.target.value)}
    >
      {options.map((option) => (
        <option key={option.value} value={option.value}>
          {option.label}
        </option>
      ))}
    </select>
  )
}
