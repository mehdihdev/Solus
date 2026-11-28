/**
 * The clock words of a session's links (live-bench.md §6): the word that ends a part window's
 * footer, and the clocks line under each Topology group. Pure: link rows in, words out. The server
 * measures every clock; nothing here estimates one.
 */
import { BENCH_COPY } from '../benchCopy.constants'
import type { SessionClockState, SessionLink, SessionLinkClock } from '../benchScreen.types'

const WINDOW_WORD: Record<SessionClockState, string> = {
  host: BENCH_COPY.window.clockWord.ok,
  aligned: BENCH_COPY.window.clockWord.ok,
  estimating: BENCH_COPY.window.clockWord.estimating,
  as_sent: BENCH_COPY.window.clockWord.asSent
}
const TOPOLOGY = BENCH_COPY.topology
/** A clock the session moves onto this computer's time (placed, or waiting to be). */
const MOVED: ReadonlySet<SessionClockState> = new Set(['estimating', 'aligned'])

/** The footer's clock word: none with no link, `clock unknown` for a link with no clock. */
export function clockWord(link: SessionLink | null): string | null {
  if (link === null) return null
  return link.clock === null ? BENCH_COPY.window.clockWord.unknown : WINDOW_WORD[link.clock.state]
}

function groupWord(clocks: readonly SessionLinkClock[]): string {
  if (clocks.some((clock) => clock.state === 'estimating')) return TOPOLOGY.clockWords.estimating
  if (clocks.some((clock) => clock.state === 'as_sent')) return TOPOLOGY.clockWords.asSent
  return clocks.length > 0 ? TOPOLOGY.clockWords.aligned : TOPOLOGY.clockWords.unknown
}

function movedCounts(moved: readonly SessionLinkClock[]): string[] {
  const sinceBoot = moved.filter((clock) => clock.basis === 'since_boot').length
  const recorded = moved.filter((clock) => clock.basis === 'recorded').length
  return [
    ...(sinceBoot > 0 ? [TOPOLOGY.moved.sinceBoot(sinceBoot)] : []),
    ...(recorded > 0 ? [TOPOLOGY.moved.recorded(recorded)] : [])
  ]
}

/** Where a group's one moved clock sits: `zero at`, or `offset`, then its jitter. */
function loneClockParts(moved: readonly SessionLinkClock[]): string[] {
  const clock = moved.length === 1 ? moved[0] : null
  if (clock === null || clock.offset_ms === null) return []
  const place =
    clock.basis === 'since_boot'
      ? TOPOLOGY.zeroAt(clock.offset_ms)
      : clock.basis === 'recorded'
        ? TOPOLOGY.offset(clock.offset_ms)
        : null
  const jitter = clock.jitter_ms === null ? null : TOPOLOGY.jitter(clock.jitter_ms)
  return [place, jitter].filter((part): part is string => part !== null)
}

function countParts(links: readonly SessionLink[]): string[] {
  const wraps = links.reduce((sum, link) => sum + link.wraps, 0)
  const resets = links.reduce((sum, link) => sum + link.resets, 0)
  return [
    ...(wraps > 0 ? [TOPOLOGY.wraps(wraps)] : []),
    ...(resets > 0 ? [TOPOLOGY.resets(resets)] : [])
  ]
}

/** One Topology group's clocks line, `Clocks: aligned · 1 since boot · zero at 14:02:11 · ...`. */
export function groupClocksLine(links: readonly SessionLink[]): string {
  const clocks = links.flatMap((link) => (link.clock === null ? [] : [link.clock]))
  const moved = clocks.filter((clock) => MOVED.has(clock.state))
  return TOPOLOGY.clocks(groupWord(clocks), [
    ...movedCounts(moved),
    ...loneClockParts(moved),
    ...countParts(links)
  ])
}
