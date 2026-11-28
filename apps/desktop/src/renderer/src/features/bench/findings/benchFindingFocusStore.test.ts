// SOLUSDEV-330 P2-09: the bench's finding tags and the hovered finding (spec 1.10).
import { beforeEach, describe, expect, it } from 'vitest'
import { useAuthStore } from '../../../store/authStore'
import { tagOf, useBenchFindingFocusStore } from './benchFindingFocusStore'

const store = useBenchFindingFocusStore

beforeEach(() => {
  useAuthStore.setState({ status: 'authenticated', user: { email: 'a@example.test' } })
  store.getState().resetScope()
})

describe('useBenchFindingFocusStore', () => {
  it('setFindings assigns tags with the stored map as previous', () => {
    store.getState().setFindings([
      { id: 'b', at: 2 },
      { id: 'a', at: 1 }
    ])
    expect(tagOf('a')(store.getState())).toBe('F1')
    expect(tagOf('b')(store.getState())).toBe('F2')
    store.getState().setFindings([
      { id: 'early', at: 0 },
      { id: 'b', at: 2 }
    ])
    expect(tagOf('early')(store.getState())).toBe('F3')
    expect(tagOf('b')(store.getState())).toBe('F2')
    expect(tagOf('a')(store.getState())).toBe('F1')
  })

  it('keeps the same map when nothing new arrives', () => {
    store.getState().setFindings([{ id: 'a', at: 1 }])
    const before = store.getState().tags
    store.getState().setFindings([{ id: 'a', at: 1 }])
    expect(store.getState().tags).toBe(before)
  })

  it('resetScope clears the tags and the hovered finding', () => {
    store.getState().setFindings([{ id: 'a', at: 1 }])
    store.getState().hover('a')
    store.getState().resetScope()
    expect(store.getState().tags.size).toBe(0)
    expect(store.getState().hovered).toBeNull()
    store.getState().setFindings([{ id: 'z', at: 5 }])
    expect(tagOf('z')(store.getState())).toBe('F1')
  })

  it('hover(id) and hover(null)', () => {
    store.getState().hover('a')
    expect(store.getState().hovered).toBe('a')
    store.getState().hover(null)
    expect(store.getState().hovered).toBeNull()
  })

  it('tagOf(id) is null for a finding with no tag', () => {
    expect(tagOf('nope')(store.getState())).toBeNull()
  })

  it('a change of account email clears the tags', () => {
    store.getState().setFindings([{ id: 'a', at: 1 }])
    useAuthStore.setState({ user: { email: 'b@example.test' } })
    expect(store.getState().tags.size).toBe(0)
  })

  it('a change of account status clears the tags', () => {
    store.getState().setFindings([{ id: 'a', at: 1 }])
    store.getState().hover('a')
    useAuthStore.setState({ status: 'unauthenticated', user: null })
    expect(store.getState().tags.size).toBe(0)
    expect(store.getState().hovered).toBeNull()
  })

  it('an auth update that keeps the account keeps the tags', () => {
    store.getState().setFindings([{ id: 'a', at: 1 }])
    useAuthStore.setState({ user: { email: 'a@example.test', emailVerified: true } })
    expect(tagOf('a')(store.getState())).toBe('F1')
  })
})

// The tag jump asked from SOL's finding chip (live-bench.md §10); the bench does it per `seq`.
describe('useBenchFindingFocusStore: the tag jump', () => {
  it('requestJump(id) counts each request, so a second jump to the same finding is a new one', () => {
    expect(store.getState().jump).toBeNull()
    store.getState().requestJump('a')
    const first = store.getState().jump
    expect(first).toEqual({ id: 'a', seq: 1 })
    store.getState().requestJump('a')
    expect(store.getState().jump).toEqual({ id: 'a', seq: 2 })
    expect(first).toEqual({ id: 'a', seq: 1 })
    store.getState().requestJump('b')
    expect(store.getState().jump).toEqual({ id: 'b', seq: 3 })
  })

  it('resetScope clears the jump, and an account change does too', () => {
    store.getState().requestJump('a')
    store.getState().resetScope()
    expect(store.getState().jump).toBeNull()
    store.getState().requestJump('a')
    useAuthStore.setState({ user: { email: 'b@example.test' } })
    expect(store.getState().jump).toBeNull()
  })
})
