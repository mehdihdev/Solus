/**
 * A part's or a robot's finding tags (live-bench.md §10): the picker row, a window header and an
 * Actuators tile show at most three, in tag order, then one plain `+N` chip whose accessible name
 * says how many more there are. The findings list shows every tag. A finding with no tag in this
 * scope draws nothing and is not counted.
 */
import type { JSX } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'
import type { FindingTagName } from '../benchScreen.types'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { FindingTag } from '../findings/FindingTag'
import { compareNames } from './benchNameOrder'
import './benchWindows.css'

/** Tags drawn before the `+N` chip. */
const TAGS_SHOWN = 3

export interface FindingTagStripProps {
  findingIds: readonly string[]
  onJump?: (findingId: string) => void
}

/** The ids that have a tag, once each, in tag order. */
function taggedInOrder(
  ids: readonly string[],
  tags: ReadonlyMap<string, FindingTagName>
): string[] {
  const tagged = [...new Set(ids)].flatMap((id) => {
    const tag = tags.get(id)
    return tag === undefined ? [] : [{ id, tag }]
  })
  return tagged.sort((a, b) => compareNames(a.tag, b.tag)).map((entry) => entry.id)
}

/** The first three in tag order; the finding last jumped to takes the third place when it would
 *  be hidden, so a jump lands on a header that shows its tag. */
function shownTags(ordered: readonly string[], focused: string | null): string[] {
  const first = ordered.slice(0, TAGS_SHOWN)
  if (focused === null || first.includes(focused) || !ordered.includes(focused)) return first
  return [...first.slice(0, TAGS_SHOWN - 1), focused]
}

export function FindingTagStrip({ findingIds, onJump }: FindingTagStripProps): JSX.Element | null {
  const tags = useBenchFindingFocusStore((state) => state.tags)
  const focused = useBenchFindingFocusStore((state) => state.focused)
  const ordered = taggedInOrder(findingIds, tags)
  if (ordered.length === 0) return null
  const more = ordered.length - TAGS_SHOWN
  return (
    <span className="finding-tag-strip">
      {shownTags(ordered, focused).map((id) => (
        <FindingTag key={id} findingId={id} onJump={onJump} />
      ))}
      {more > 0 && (
        <span
          className="finding-tag-strip__more"
          role="img"
          aria-label={BENCH_COPY.findings.moreLabel(more)}
        >
          {BENCH_COPY.findings.more(more)}
        </span>
      )}
    </span>
  )
}
