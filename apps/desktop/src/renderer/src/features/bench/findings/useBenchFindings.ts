/**
 * The bench's open findings (live-bench.md §10, Appendix B). One `GET /findings?status=open&robot=`
 * per distinct root on the bench (a lone part is its own root), never per window, through
 * `useRobotFindings`. A finding counts when a subject is a part on the bench, or when its
 * `robot_id` is a root on the bench as a whole (a robot item that picks no single parts, a lone
 * part): a robot on the bench through picked parts brings only their findings. The chip, the list,
 * the tags and SOL's finding notices all use this one set; the tags come from the focus store. A
 * failed read is `unavailable`.
 */
import { useEffect, useState } from 'react'
import type { Finding } from '../../../lib/api/findings'
import type { BenchItem, BenchPart, PartView } from '../benchScreen.types'
import { useBenchFindingFocusStore } from './benchFindingFocusStore'
import { useRobotFindings, type ConnectedRobot, type RobotFindings } from './useRobotFindings'

export type BenchFindingsStatus = 'loading' | 'ready' | 'unavailable'

export interface BenchFindingsResult {
  /** The bench's findings, each once, in the reads' order (root by root). */
  findings: Finding[]
  /** Each part on the bench with at least one finding naming it as a subject. */
  byPart: Map<string, Finding[]>
  status: BenchFindingsStatus
  refetch: () => void
  /** When the read these findings came from was issued, on the client's clock (`benchClockNow`);
   *  null while none is served. SOL's notices count a part as read only through a read issued
   *  after it joined the bench. */
  issuedAt: number | null
}

/** Each root once, in bench order, as the rows `useRobotFindings` reads. */
export function benchRoots(parts: readonly BenchPart[]): ConnectedRobot[] {
  const roots = new Map<string, string>()
  for (const { view } of parts)
    if (!roots.has(view.root_id)) roots.set(view.root_id, view.robot_name ?? view.name)
  return [...roots].map(([robotId, label]) => ({ robotId, label }))
}

/**
 * The roots that are on the bench as a whole: a robot whose item picks no single parts, and a
 * lone part (its own root). Only their robot-level findings are the bench's. SOL's notices use
 * the same set (`useBenchNotices`).
 */
export function wholeRoots(
  items: readonly BenchItem[],
  parts: readonly (Pick<BenchPart, 'partId'> & { view: Pick<PartView, 'root_id'> })[]
): Set<string> {
  const robots = items.filter((item) => item.kind === 'robot' && item.part_ids === undefined)
  const lone = parts.filter((part) => part.view.root_id === part.partId)
  return new Set([...robots.map((item) => item.id), ...lone.map((part) => part.partId)])
}

/** The findings of the reads that touch the bench, each once: those naming a part on the bench,
 *  and those of a root that is on the bench as a whole. */
export function findingsOnBench(
  groups: readonly RobotFindings[],
  partIds: ReadonlySet<string>,
  whole: ReadonlySet<string>
): Finding[] {
  const seen = new Set<string>()
  const kept: Finding[] = []
  for (const finding of groups.flatMap((group) => group.findings)) {
    if (seen.has(finding.id)) continue
    const named = finding.subjects.some((subject) => partIds.has(subject))
    if (!named && !(finding.robot_id && whole.has(finding.robot_id))) continue
    seen.add(finding.id)
    kept.push(finding)
  }
  return kept
}

export function findingsByPart(
  findings: readonly Finding[],
  partIds: ReadonlySet<string>
): Map<string, Finding[]> {
  const byPart = new Map<string, Finding[]>()
  for (const finding of findings)
    for (const subject of new Set(finding.subjects))
      if (partIds.has(subject)) byPart.set(subject, [...(byPart.get(subject) ?? []), finding])
  return byPart
}

/** Any failed read makes the whole list unavailable; it is ready once every root answered. */
export function benchFindingsStatus(groups: readonly RobotFindings[]): BenchFindingsStatus {
  if (groups.some((group) => group.status === 'failed')) return 'unavailable'
  return groups.some((group) => group.status === 'loading') ? 'loading' : 'ready'
}

const taggedAt = (finding: Finding): number => {
  const at = Date.parse(finding.first_seen)
  return Number.isFinite(at) ? at : 0
}

const NO_ITEMS: readonly BenchItem[] = []

/** The keys whose joins ask for a fresh read: each part on the bench, and each root on the bench as
 *  a whole, also one made whole when all its parts were on the bench already (entry 801). */
const joinKeys = (partIds: ReadonlySet<string>, whole: ReadonlySet<string>): Set<string> =>
  new Set([...partIds, ...[...whole].map((id) => `root:${id}`)])

/** How many times a key joined the bench (one taken off and put back joins again): each join
 *  asks for a read issued after it, even within a root already read (entry 701). */
function useJoins(partIds: ReadonlySet<string>): number {
  const [seen, setSeen] = useState({ parts: new Set<string>(), joins: 0 })
  const grew = [...partIds].some((id) => !seen.parts.has(id))
  if (grew || partIds.size !== seen.parts.size)
    setSeen({ parts: new Set(partIds), joins: seen.joins + (grew ? 1 : 0) })
  return seen.joins + (grew ? 1 : 0)
}

/** `items`: the bench's items, which say whether a robot is on the bench as a whole. */
export function useBenchFindings(
  projectId: string | null,
  parts: readonly BenchPart[],
  items: readonly BenchItem[] = NO_ITEMS
): BenchFindingsResult {
  const partIds = new Set(parts.map((part) => part.partId))
  const whole = wholeRoots(items, parts)
  const joins = useJoins(joinKeys(partIds, whole))
  const { groups, refetch, issuedAt } = useRobotFindings(projectId, benchRoots(parts), joins)
  const findings = findingsOnBench(groups, partIds, whole)
  const tagged = JSON.stringify(findings.map((finding) => [finding.id, taggedAt(finding)]))
  // A reset of the scope from outside (a recording starts) re-tags the same findings from F1; the
  // extra pass settles because `setFindings` keeps the state when no finding is new.
  const tags = useBenchFindingFocusStore((state) => state.tags)
  useEffect(() => {
    const rows = JSON.parse(tagged) as [string, number][]
    if (rows.length === 0) return
    useBenchFindingFocusStore.getState().setFindings(rows.map(([id, at]) => ({ id, at })))
  }, [tagged, tags])
  return {
    findings,
    byPart: findingsByPart(findings, partIds),
    status: benchFindingsStatus(groups),
    refetch,
    issuedAt
  }
}
