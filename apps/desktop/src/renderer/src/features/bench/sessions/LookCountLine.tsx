/**
 * The stopped line (SOLUSDEV-330 P7-19, live-bench.md §11a V15): under the session line of a
 * recorded session, how many times SOL looked and how many model calls the session made. The
 * counts come from the run detail; nothing is shown for a reader the server sends none to (null),
 * for an older server's answer (absent) or while the sum is 0. Fixed copy only.
 */
import type { JSX } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'
import '../looks/looks.css'

/** The kinds that are a look: a single look and a look made inside a watch. */
const LOOK_KINDS: readonly string[] = ['look', 'watch']

const sum = (counts: readonly number[]): number => counts.reduce((total, n) => total + n, 0)

export function LookCountLine({
  modelCalls
}: {
  modelCalls: Readonly<Record<string, number>> | null | undefined
}): JSX.Element | null {
  if (!modelCalls) return null
  const entries = Object.entries(modelCalls)
  const calls = sum(entries.map(([, n]) => n))
  if (calls <= 0) return null
  const looks = sum(entries.filter(([kind]) => LOOK_KINDS.includes(kind)).map(([, n]) => n))
  return <p className="bench-look-count">{BENCH_COPY.look.stopped(looks, calls)}</p>
}
