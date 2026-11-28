/**
 * The ring's own freshness, part by part (live-bench.md §3, §6). `fresh`: a sample arrived just
 * now, what the status chip counts as live. `stale`: data arrived and then stopped, which reads
 * `Not connected` in the picker and the chip. A part that never sent data is in neither, and so
 * is a part whose newest sample arrived before the open connection carrying it opened (the
 * newest such connection): that sample is from an earlier session, not data that stopped here.
 */
import type { BenchDeviceRecent, BenchSession } from '../../../lib/api/resources'
import type { BenchPart, PartView } from '../benchScreen.types'
import { freshnessOf, type Freshness } from '../windows/benchStateLines'
import { resolvePartSignals } from './benchPartSignals'
import { benchSampleRing } from './benchSampleRing'
import { sessionCarries } from './benchSessionStart'

export interface BenchPartFreshnessInput {
  parts: readonly BenchPart[]
  devices: readonly BenchDeviceRecent[]
  /** The open connections the bench carries. */
  open: readonly BenchSession[]
  views: readonly PartView[]
  now?: number
}

export interface BenchPartFreshness {
  fresh: Set<string>
  stale: Set<string>
}

/** When the newest open connection carrying each part opened; a start that does not parse is
 *  not one. */
function openedAt(
  open: readonly BenchSession[],
  views: readonly PartView[]
): ReadonlyMap<string, number> {
  const opened = new Map<string, number>()
  for (const session of open) {
    const at = Date.parse(session.created_at)
    if (Number.isNaN(at)) continue
    for (const partId of sessionCarries(session, views))
      opened.set(partId, Math.max(at, opened.get(partId) ?? at))
  }
  return opened
}

export function benchPartFreshness(input: BenchPartFreshnessInput): BenchPartFreshness {
  const { parts, devices, now = Date.now() } = input
  const opened = openedAt(input.open, input.views)
  const arrival = (deviceId: string | null, signal: string): number | null =>
    deviceId === null ? null : (benchSampleRing.series(deviceId, signal)?.lastArrival ?? null)
  const stateOf = ({ partId, view }: BenchPart): Freshness['kind'] => {
    const arrivals = resolvePartSignals(view, devices).map((entry) =>
      arrival(entry.deviceId, entry.signal)
    )
    const kinds = arrivals.map((at) => freshnessOf(at, now).kind)
    if (kinds.includes('fresh')) return 'fresh'
    if (!kinds.includes('stale')) return 'none'
    const newest = Math.max(...arrivals.map((at) => at ?? Number.NEGATIVE_INFINITY))
    return newest < (opened.get(partId) ?? Number.NEGATIVE_INFINITY) ? 'none' : 'stale'
  }
  const states = parts.map((part) => [part.partId, stateOf(part)] as const)
  const idsIn = (kind: Freshness['kind']): Set<string> =>
    new Set(states.filter(([, state]) => state === kind).map(([partId]) => partId))
  return { fresh: idsIn('fresh'), stale: idsIn('stale') }
}
