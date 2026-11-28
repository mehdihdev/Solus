/**
 * A finding's tag (`F1`) wherever the bench shows the finding (live-bench.md §10). Hovering or
 * focusing one lights every tag of that finding through the focus store of the nearest
 * `FindingFocusContext` (the live bench's with none); a click asks the screen to jump to it.
 * Nothing is drawn for a finding with no tag in the current scope.
 */
import { useContext, useEffect, useRef, type JSX } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'
import { FindingFocusContext, tagOf, useFindingFocus } from './benchFindingFocusStore'
import './findingTag.css'

export interface FindingTagProps {
  findingId: string
  onJump?: (findingId: string) => void
}

export function FindingTag({ findingId, onJump }: FindingTagProps): JSX.Element | null {
  const store = useContext(FindingFocusContext)
  const tag = useFindingFocus(tagOf(findingId))
  const hot = useFindingFocus((state) => state.hovered === findingId)
  const hover = useFindingFocus((state) => state.hover)
  // A tag removed under the pointer (a click closes the findings list) fires no leave or blur, so
  // the tag that lit its finding clears it as it goes, unless another finding is lit by then.
  const lit = useRef(false)
  useEffect(
    () => () => {
      if (lit.current && store.getState().hovered === findingId) hover(null)
    },
    [findingId, hover, store]
  )
  if (!tag) return null
  const light = (): void => {
    lit.current = true
    hover(findingId)
  }
  const clear = (): void => {
    lit.current = false
    hover(null)
  }
  return (
    <button
      type="button"
      className="finding-tag"
      aria-label={BENCH_COPY.findings.tag(tag)}
      data-hot={hot ? '' : undefined}
      onMouseEnter={light}
      onMouseLeave={clear}
      onFocus={light}
      onBlur={clear}
      onClick={() => onJump?.(findingId)}
    >
      {tag}
    </button>
  )
}
