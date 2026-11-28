// SOLUSDEV-330 P2-11 — a finding's tag on the bench (live-bench.md §10): a button named
// `Finding F1`, lit on every place of that finding while one is hovered or focused, a jump on click.
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useBenchFindingFocusStore } from './benchFindingFocusStore'
import { FindingTag } from './FindingTag'

const css = fs.readFileSync(
  path.join(path.dirname(fileURLToPath(import.meta.url)), 'findingTag.css'),
  'utf8'
)

beforeEach(() => {
  act(() => {
    useBenchFindingFocusStore.getState().resetScope()
    useBenchFindingFocusStore.getState().setFindings([
      { id: 'fa', at: 1 },
      { id: 'fb', at: 2 }
    ])
  })
})

function renderTags(onJump?: (id: string) => void): void {
  render(
    <>
      <FindingTag findingId="fa" onJump={onJump} />
      <FindingTag findingId="fa" onJump={onJump} />
      <FindingTag findingId="fb" onJump={onJump} />
    </>
  )
}

describe('FindingTag', () => {
  it('renders the tag as a button named for the finding', () => {
    render(<FindingTag findingId="fa" />)
    const tag = screen.getByRole('button', { name: 'Finding F1' })
    expect(tag).toHaveTextContent('F1')
    expect(tag).toHaveAttribute('type', 'button')
  })

  it('renders nothing for a finding with no tag in this scope', () => {
    const { container } = render(<FindingTag findingId="unknown" />)
    expect(container).toBeEmptyDOMElement()
  })

  it('lights every tag of the hovered finding and none of another, and clears on leave', () => {
    renderTags()
    const [first, second] = screen.getAllByRole('button', { name: 'Finding F1' })
    const other = screen.getByRole('button', { name: 'Finding F2' })
    fireEvent.mouseEnter(first)
    expect(first).toHaveAttribute('data-hot')
    expect(second).toHaveAttribute('data-hot')
    expect(other).not.toHaveAttribute('data-hot')
    fireEvent.mouseLeave(first)
    expect(first).not.toHaveAttribute('data-hot')
    expect(second).not.toHaveAttribute('data-hot')
    expect(useBenchFindingFocusStore.getState().hovered).toBeNull()
  })

  it('lights on focus and clears on blur', () => {
    renderTags()
    const other = screen.getByRole('button', { name: 'Finding F2' })
    fireEvent.focus(other)
    expect(other).toHaveAttribute('data-hot')
    for (const tag of screen.getAllByRole('button', { name: 'Finding F1' }))
      expect(tag).not.toHaveAttribute('data-hot')
    fireEvent.blur(other)
    expect(other).not.toHaveAttribute('data-hot')
  })

  it('lights when the store marks the finding from elsewhere', () => {
    renderTags()
    act(() => useBenchFindingFocusStore.getState().hover('fb'))
    expect(screen.getByRole('button', { name: 'Finding F2' })).toHaveAttribute('data-hot')
  })

  it('calls onJump with the finding id on click, and a click without onJump is harmless', () => {
    const onJump = vi.fn()
    renderTags(onJump)
    fireEvent.click(screen.getByRole('button', { name: 'Finding F2' }))
    expect(onJump).toHaveBeenCalledTimes(1)
    expect(onJump).toHaveBeenCalledWith('fb')
    render(<FindingTag findingId="fb" />)
    expect(() =>
      fireEvent.click(screen.getAllByRole('button', { name: 'Finding F2' })[1])
    ).not.toThrow()
  })
})

describe('FindingTag: a tag removed while lit', () => {
  it('clears the light when a hovered tag is removed, so its other tags are not left ringed', () => {
    const { rerender } = render(
      <>
        <FindingTag key="a" findingId="fa" />
        <FindingTag key="b" findingId="fa" />
      </>
    )
    const [first] = screen.getAllByRole('button', { name: 'Finding F1' })
    fireEvent.mouseEnter(first)
    fireEvent.focus(first)
    fireEvent.click(first)
    rerender(<FindingTag key="b" findingId="fa" />)
    expect(screen.getByRole('button', { name: 'Finding F1' })).not.toHaveAttribute('data-hot')
    expect(useBenchFindingFocusStore.getState().hovered).toBeNull()
  })

  it('leaves another finding lit when a tag it did not light is removed', () => {
    const { rerender } = render(
      <>
        <FindingTag key="a" findingId="fa" />
        <FindingTag key="b" findingId="fb" />
      </>
    )
    fireEvent.mouseEnter(screen.getByRole('button', { name: 'Finding F1' }))
    fireEvent.mouseEnter(screen.getByRole('button', { name: 'Finding F2' }))
    rerender(<FindingTag key="b" findingId="fb" />)
    expect(screen.getByRole('button', { name: 'Finding F2' })).toHaveAttribute('data-hot')
  })
})

describe('findingTag.css', () => {
  const block = (selector: string): string => {
    const start = css.indexOf(`${selector} {`)
    expect(start).toBeGreaterThanOrEqual(0)
    return css.slice(start, css.indexOf('}', start))
  }

  it('rings a lit tag with 1 px of the error colour over 150 ms', () => {
    expect(block('.finding-tag[data-hot]')).toMatch(/box-shadow: 0 0 0 1px var\(--err\)/)
    expect(block('.finding-tag')).toMatch(/transition: box-shadow 150ms/)
  })

  it('has no transition with reduced motion', () => {
    const reduced = css.slice(css.indexOf('@media (prefers-reduced-motion: reduce)'))
    expect(reduced).toMatch(/\.finding-tag \{\s*transition: none;/)
  })

  it('uses tokens only', () => {
    expect(css).not.toMatch(/#[0-9a-f]{3,8}\b|rgba?\(/i)
  })
})
