// SOLUSDEV-330 P2 fixes (entry 234): wherever the bench draws a part's or a robot's finding tags,
// it shows at most three, in tag order, then one plain `+N` chip; the findings list shows all.
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { FindingTagStrip } from './FindingTagStrip'

const ids = (n: number): string[] => Array.from({ length: n }, (_, i) => `f${i + 1}`)
const tagNames = (): string[] =>
  screen.getAllByRole('button', { name: /^Finding F/ }).map((tag) => tag.textContent ?? '')

beforeEach(() => {
  act(() => {
    useBenchFindingFocusStore.getState().resetScope()
    // f1 … f12 take F1 … F12 in time order.
    useBenchFindingFocusStore.getState().setFindings(ids(12).map((id, at) => ({ id, at })))
  })
})

describe('FindingTagStrip', () => {
  it('shows three tags and one +N chip for eight findings', () => {
    render(<FindingTagStrip findingIds={ids(8)} />)
    expect(tagNames()).toEqual(['F1', 'F2', 'F3'])
    const more = screen.getByRole('img', { name: '5 more findings' })
    expect(more).toHaveTextContent('+5')
    expect(more.tagName).not.toBe('BUTTON')
  })

  it('shows the tags in tag order, whatever order the ids come in', () => {
    render(<FindingTagStrip findingIds={['f10', 'f2', 'f9', 'f1']} />)
    expect(tagNames()).toEqual(['F1', 'F2', 'F9'])
    expect(screen.getByRole('img', { name: '1 more finding' })).toHaveTextContent('+1')
  })

  // P11-A item 10: a jump to a finding past the third tag lands on a header that shows it.
  it('puts the finding last jumped to in the third place when it is past the first three', () => {
    act(() => useBenchFindingFocusStore.getState().focus('f9'))
    const { rerender } = render(<FindingTagStrip findingIds={ids(12)} />)
    expect(tagNames()).toEqual(['F1', 'F2', 'F9'])
    expect(screen.getByRole('img', { name: '9 more findings' })).toHaveTextContent('+9')
    // A jump to one of the first three, or to another part's finding, leaves tag order alone.
    act(() => useBenchFindingFocusStore.getState().focus('f2'))
    rerender(<FindingTagStrip findingIds={ids(12)} />)
    expect(tagNames()).toEqual(['F1', 'F2', 'F3'])
    act(() => useBenchFindingFocusStore.getState().focus('elsewhere'))
    rerender(<FindingTagStrip findingIds={ids(12)} />)
    expect(tagNames()).toEqual(['F1', 'F2', 'F3'])
  })

  it('shows every tag and no chip with three findings or fewer', () => {
    render(<FindingTagStrip findingIds={ids(3)} />)
    expect(tagNames()).toEqual(['F1', 'F2', 'F3'])
    expect(screen.queryByRole('img')).toBeNull()
  })

  it('counts only findings that have a tag in this scope, and draws nothing with none', () => {
    const { container, rerender } = render(
      <FindingTagStrip findingIds={['f1', 'untagged', 'f2']} />
    )
    expect(tagNames()).toEqual(['F1', 'F2'])
    expect(screen.queryByRole('img')).toBeNull()
    rerender(<FindingTagStrip findingIds={['untagged']} />)
    expect(container).toBeEmptyDOMElement()
    rerender(<FindingTagStrip findingIds={[]} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('draws an id given twice once', () => {
    render(<FindingTagStrip findingIds={['f1', 'f1', 'f2']} />)
    expect(tagNames()).toEqual(['F1', 'F2'])
  })

  it('keeps a shown tag a jump button', () => {
    const onJump = vi.fn()
    render(<FindingTagStrip findingIds={ids(5)} onJump={onJump} />)
    fireEvent.click(screen.getByRole('button', { name: 'Finding F2' }))
    expect(onJump).toHaveBeenCalledWith('f2')
  })

  it('never shrinks, and draws its chip with tokens only', () => {
    const css = fs.readFileSync(
      path.join(path.dirname(fileURLToPath(import.meta.url)), 'benchWindows.css'),
      'utf8'
    )
    expect(css).toMatch(/\.finding-tag-strip\s*\{[^}]*flex: none;/)
    expect(css).not.toMatch(/#[0-9a-fA-F]{3,8}\b/)
    expect(css).not.toMatch(/rgba?\(/)
  })
})
