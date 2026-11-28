// SOLUSDEV-330 P7-19: the stopped line under the session line (live-bench.md §11a V15): how many
// times SOL looked and how many model calls the session made, from the run detail's counts.
import { cleanup, render } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { LookCountLine } from './LookCountLine'

afterEach(cleanup)

describe('LookCountLine', () => {
  it('counts looks and watch looks as looks, and every kind as a model call', () => {
    const { container } = render(
      <LookCountLine modelCalls={{ look: 3, watch: 9, narrator: 2, summary: 1 }} />
    )
    expect(container.textContent).toBe('SOL looked 12 times · 15 model calls')
  })

  it('says one time and one model call in the singular', () => {
    const { container } = render(<LookCountLine modelCalls={{ look: 1 }} />)
    expect(container.textContent).toBe('SOL looked 1 time · 1 model call')
  })

  it('says only the model calls when SOL did not look', () => {
    const { container } = render(<LookCountLine modelCalls={{ summary: 1 }} />)
    expect(container.textContent).toBe('1 model call')
  })

  it('shows nothing for no calls, a zero count, a null and an absent value', () => {
    const none: Array<Record<string, number> | null | undefined> = [
      {},
      { look: 0, summary: 0 },
      null,
      undefined
    ]
    for (const calls of none) {
      const { container, unmount } = render(<LookCountLine modelCalls={calls} />)
      expect(container.textContent).toBe('')
      unmount()
    }
  })
})
