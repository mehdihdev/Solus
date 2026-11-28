// SOLUSDEV-330 P2-20: the add tile (live-bench.md §6, "Add tile"): a dashed `+ Add` in the next
// free slot; on an empty bench it is the whole grid, with the plus glyph and its two lines.
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { BenchAddTile } from './BenchAddTile'

describe('BenchAddTile', () => {
  it('is a dashed + Add button in its slot', () => {
    const onAdd = vi.fn()
    render(<BenchAddTile span={2} onAdd={onAdd} />)
    const tile = screen.getByRole('button', { name: '+ Add' })
    expect(tile).toHaveClass('bench-add-tile')
    expect(tile).not.toHaveClass('bench-add-tile--empty')
    expect(tile).toHaveAttribute('data-span', '2')
    expect(tile.querySelector('svg')).toBeNull()
    fireEvent.click(tile)
    expect(onAdd).toHaveBeenCalledTimes(1)
  })

  it('is the whole bench when empty: a plus glyph, the title and its sub-line, six tracks', () => {
    const onAdd = vi.fn()
    render(<BenchAddTile span={6} empty onAdd={onAdd} />)
    const tile = screen.getByRole('button', { name: 'Add to the bench' })
    expect(tile).toHaveClass('bench-add-tile', 'bench-add-tile--empty')
    expect(tile).toHaveAttribute('data-span', '6')
    expect(tile).toHaveAccessibleDescription(
      'Hardware you have onboarded, a CAD node, a Simulation scene or a recording'
    )
    expect(tile.querySelector('svg')).not.toBeNull()
    expect(screen.queryByText('+ Add')).toBeNull()
    fireEvent.click(tile)
    expect(onAdd).toHaveBeenCalledTimes(1)
  })
})
