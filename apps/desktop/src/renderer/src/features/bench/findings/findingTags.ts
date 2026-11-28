/**
 * The finding tag rule (live-bench.md Appendix B). A tag is a display index (`F1`, `F2`, …): it is
 * never sent to the server and never stored. Inside a scope a tag never changes once shown and a
 * number is never reused, so stability wins over strict time order.
 */
import type { FindingTagName, TaggedFinding } from '../benchScreen.types'

const TAG_PATTERN = /^F(\d+)$/

function tagNumber(tag: FindingTagName): number {
  const match = TAG_PATTERN.exec(tag)
  return match ? Number(match[1]) : 0
}

function byTimeThenId(a: TaggedFinding, b: TaggedFinding): number {
  if (a.at !== b.at) return a.at - b.at
  if (a.id === b.id) return 0
  return a.id < b.id ? -1 : 1
}

/** Every previous tag is kept (a finding that leaves frees nothing); new ids take the next numbers. */
export function assignFindingTags(
  findings: readonly TaggedFinding[],
  previous: ReadonlyMap<string, FindingTagName> = new Map()
): Map<string, FindingTagName> {
  const tags = new Map(previous)
  let next = Math.max(0, ...[...previous.values()].map(tagNumber))
  for (const finding of [...findings].sort(byTimeThenId)) {
    if (tags.has(finding.id)) continue
    next += 1
    tags.set(finding.id, `F${next}`)
  }
  return tags
}
