/**
 * The add tile (live-bench.md §6, "Add tile"): dashed, `+ Add`, in the next free slot. On an empty
 * bench it is the whole grid: a plus glyph, `Add to the bench` and its sub-line. It opens the add
 * menu through `onAdd`; it starts nothing itself.
 */
import { useId, type JSX } from 'react'
import { Icons } from '../../../components/ui/icons.constants'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchSpan } from '../benchScreen.types'
import './benchPanels.css'

const GLYPH_SIZE = 28

export interface BenchAddTileProps {
  span: BenchSpan
  /** The bench is empty: the tile is the whole grid. */
  empty?: boolean
  onAdd: () => void
}

export function BenchAddTile({ span, empty = false, onAdd }: BenchAddTileProps): JSX.Element {
  const titleId = useId()
  const subId = useId()
  if (!empty) {
    return (
      <button type="button" className="bench-add-tile" data-span={span} onClick={onAdd}>
        {BENCH_COPY.add}
      </button>
    )
  }
  return (
    <button
      type="button"
      className="bench-add-tile bench-add-tile--empty"
      data-span={span}
      aria-labelledby={titleId}
      aria-describedby={subId}
      onClick={onAdd}
    >
      <Icons.plus size={GLYPH_SIZE} />
      <span id={titleId} className="bench-add-tile__title">
        {BENCH_COPY.empty.title}
      </span>
      <span id={subId} className="bench-add-tile__sub">
        {BENCH_COPY.empty.sub}
      </span>
    </button>
  )
}
