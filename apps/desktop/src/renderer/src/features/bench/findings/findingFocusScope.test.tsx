// SOLUSDEV-330 P4-04: a recorded session's own tag scope (spec 1.16, V2; live-bench.md Appendix B).
// A `FindingTag` under a `FindingFocusContext` of a second store shows and hovers in that store;
// the live store's tags and hover never move; with no provider the tag reads the live store.
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'
import {
  FindingFocusContext,
  createFindingFocusStore,
  useBenchFindingFocusStore,
  useFindingFocus
} from './benchFindingFocusStore'
import { FindingTag } from './FindingTag'

beforeEach(() => {
  act(() => {
    useBenchFindingFocusStore.getState().resetScope()
    useBenchFindingFocusStore.getState().setFindings([
      { id: 'live-a', at: 1 },
      { id: 'shared', at: 2 }
    ])
  })
})

/** A second store whose tags number a run's findings from F1 on their own. */
function sessionStore(): ReturnType<typeof createFindingFocusStore> {
  const store = createFindingFocusStore()
  store.getState().setFindings([
    { id: 'shared', at: 1 },
    { id: 'run-b', at: 2 }
  ])
  return store
}

describe('createFindingFocusStore', () => {
  it('makes a store separate from the live one', () => {
    const store = sessionStore()

    expect(store).not.toBe(useBenchFindingFocusStore)
    expect(store.getState().tags.get('shared')).toBe('F1')
    expect(useBenchFindingFocusStore.getState().tags.get('shared')).toBe('F2')
    expect(useBenchFindingFocusStore.getState().tags.has('run-b')).toBe(false)
  })
})

describe('FindingTag inside a FindingFocusContext', () => {
  it('shows the provided store’s tag and hovers there, leaving the live store as it was', () => {
    const store = sessionStore()
    const liveTags = useBenchFindingFocusStore.getState().tags
    render(
      <FindingFocusContext.Provider value={store}>
        <FindingTag findingId="shared" />
        <FindingTag findingId="run-b" />
      </FindingFocusContext.Provider>
    )

    const tag = screen.getByRole('button', { name: 'Finding F1' })
    expect(tag).toHaveTextContent('F1')
    expect(screen.getByRole('button', { name: 'Finding F2' })).toHaveTextContent('F2')

    fireEvent.mouseEnter(tag)
    expect(store.getState().hovered).toBe('shared')
    expect(tag).toHaveAttribute('data-hot')
    expect(useBenchFindingFocusStore.getState().hovered).toBeNull()

    fireEvent.mouseLeave(tag)
    expect(store.getState().hovered).toBeNull()
    expect(useBenchFindingFocusStore.getState().tags).toBe(liveTags)
  })

  it('clears its own store’s hover when it unmounts lit', () => {
    const store = sessionStore()
    act(() => useBenchFindingFocusStore.getState().hover('shared'))
    const { unmount } = render(
      <FindingFocusContext.Provider value={store}>
        <FindingTag findingId="shared" />
      </FindingFocusContext.Provider>
    )
    fireEvent.mouseEnter(screen.getByRole('button', { name: 'Finding F1' }))

    unmount()

    expect(store.getState().hovered).toBeNull()
    expect(useBenchFindingFocusStore.getState().hovered).toBe('shared')
  })

  it('is not lit by a hover in the live store', () => {
    const store = sessionStore()
    render(
      <FindingFocusContext.Provider value={store}>
        <FindingTag findingId="shared" />
      </FindingFocusContext.Provider>
    )

    act(() => useBenchFindingFocusStore.getState().hover('shared'))

    expect(screen.getByRole('button', { name: 'Finding F1' })).not.toHaveAttribute('data-hot')
  })

  it('draws nothing for a finding the provided store has no tag for', () => {
    const { container } = render(
      <FindingFocusContext.Provider value={sessionStore()}>
        <FindingTag findingId="live-a" />
      </FindingFocusContext.Provider>
    )

    expect(container).toBeEmptyDOMElement()
  })
})

describe('with no provider', () => {
  it('reads and hovers the live store as before', () => {
    render(<FindingTag findingId="shared" />)
    const tag = screen.getByRole('button', { name: 'Finding F2' })

    fireEvent.mouseEnter(tag)

    expect(useBenchFindingFocusStore.getState().hovered).toBe('shared')
    expect(tag).toHaveAttribute('data-hot')
  })

  it('useFindingFocus reads the live store, and the provided one inside a provider', () => {
    const store = sessionStore()
    const live = renderHook(() => useFindingFocus((state) => state.tags.get('shared')))
    const scoped = renderHook(() => useFindingFocus((state) => state.tags.get('shared')), {
      wrapper: ({ children }) => (
        <FindingFocusContext.Provider value={store}>{children}</FindingFocusContext.Provider>
      )
    })

    expect(live.result.current).toBe('F2')
    expect(scoped.result.current).toBe('F1')
  })
})
