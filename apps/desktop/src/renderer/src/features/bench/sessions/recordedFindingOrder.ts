/**
 * The session view's finding times and order (spec 1.15 V1 to V3; live-bench.md §11a), apart
 * from the component that draws them. Every time counts from `summary.started_at`.
 */
import type { CSSProperties } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'
import type { RunFindingRecord } from '../runs/runsApi'
import { formatSessionClock } from './recordedSessionModel'

/** Layout only (no colour): `recordedSession.css` belongs to another card. */
export const LIST_STYLE: CSSProperties = { listStyle: 'none', margin: 0, padding: 0 }

/** An occurrence ending this close to the session's end reads `onward`... */
const ONWARD_END_MS = 1000
/** ...when it lasted longer than this. */
const ONWARD_LENGTH_MS = 10_000

/** The words of a time on the session's axis (V1). */
export function sessionTimeWords(
  fromMs: number | null,
  toMs: number | null,
  spanMs: number
): string {
  if (fromMs === null) return BENCH_COPY.session.timeNotRecorded
  if (fromMs < 0) return BENCH_COPY.session.beforeRecording
  const clock = formatSessionClock(fromMs)
  const onward = toMs !== null && spanMs - toMs <= ONWARD_END_MS && toMs - fromMs > ONWARD_LENGTH_MS
  return onward ? BENCH_COPY.session.onward(clock) : clock
}

/** A finding's first occurrence in ms from `startedAt`, else null. */
export function recordedFindingTimes(
  finding: RunFindingRecord,
  startedAt: string
): { fromMs: number; toMs: number } | null {
  const origin = Date.parse(startedAt)
  const times = (finding.occurrences ?? [])
    .map((o) => ({ fromMs: Date.parse(o.from_at) - origin, toMs: Date.parse(o.to_at) - origin }))
    .filter((t) => Number.isFinite(t.fromMs) && Number.isFinite(t.toMs))
    .sort((a, b) => a.fromMs - b.fromMs)
  return times[0] ?? null
}

const firstAt = (finding: RunFindingRecord, startedAt: string): number =>
  recordedFindingTimes(finding, startedAt)?.fromMs ?? Number.POSITIVE_INFINITY

/** The findings by first occurrence, then id; a finding with no occurrence last. */
export function orderedFindings(
  findings: readonly RunFindingRecord[],
  startedAt: string
): RunFindingRecord[] {
  return [...findings].sort((a, b) => {
    const [x, y] = [firstAt(a, startedAt), firstAt(b, startedAt)]
    if (x !== y) return x < y ? -1 : 1
    return a.finding_id < b.finding_id ? -1 : Number(a.finding_id > b.finding_id)
  })
}
