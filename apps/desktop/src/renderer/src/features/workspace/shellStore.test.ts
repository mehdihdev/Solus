// Shell interaction state: toast + last-main-screen navigation memory.
// SOLUSDEV-152 removed the prototype alert/chat/anomaly state with the demo.
import { describe, it, expect, beforeEach } from 'vitest'
import { useShellStore, routeKey } from './shellStore'

beforeEach(() => useShellStore.getState().reset())

describe('toast', () => {
  it('stores and clears the toast', () => {
    useShellStore.getState().setToast({ title: 'T', body: 'B', action: 'View' })
    expect(useShellStore.getState().toast?.title).toBe('T')
    useShellStore.getState().clearToast()
    expect(useShellStore.getState().toast).toBeNull()
  })
})

describe('lastMain', () => {
  it('tracks the last main screen for back navigation', () => {
    useShellStore.getState().setLastMain('sol')
    expect(useShellStore.getState().lastMain).toBe('sol')
  })

  it('resets to home', () => {
    useShellStore.getState().setLastMain('bench')
    useShellStore.getState().reset()
    expect(useShellStore.getState().lastMain).toBe('home')
    expect(useShellStore.getState().toast).toBeNull()
  })
})

describe('homeView (SOLUSDEV-318: Settings deep links into Home)', () => {
  it('holds the requested Home pane until it is cleared', () => {
    expect(useShellStore.getState().homeView).toBeNull()
    useShellStore.getState().requestHomeView('accounts')
    expect(useShellStore.getState().homeView).toBe('accounts')
    useShellStore.getState().clearHomeView()
    expect(useShellStore.getState().homeView).toBeNull()
  })

  it('is cleared by reset', () => {
    useShellStore.getState().requestHomeView('members')
    useShellStore.getState().reset()
    expect(useShellStore.getState().homeView).toBeNull()
  })
})

describe('benchFinding (SOLUSDEV-321 P7: a finding pill opens the Bench on that finding)', () => {
  it('holds the requested finding until the Bench takes it', () => {
    expect(useShellStore.getState().benchFinding).toBeNull()
    useShellStore.getState().requestBenchFinding('f1')
    expect(useShellStore.getState().benchFinding).toBe('f1')
    useShellStore.getState().clearBenchFinding()
    expect(useShellStore.getState().benchFinding).toBeNull()
  })

  it('is cleared by reset', () => {
    useShellStore.getState().requestBenchFinding('f1')
    useShellStore.getState().reset()
    expect(useShellStore.getState().benchFinding).toBeNull()
  })
})

describe('billing focus (SOLUSDEV-325)', () => {
  it('holds the requested Billing section until Billing takes it', () => {
    expect(useShellStore.getState().billingFocus).toBeNull()
    useShellStore.getState().requestBillingFocus('credits')
    expect(useShellStore.getState().billingFocus).toBe('credits')
    useShellStore.getState().clearBillingFocus()
    expect(useShellStore.getState().billingFocus).toBeNull()
  })

  it('is cleared by reset', () => {
    useShellStore.getState().requestBillingFocus('credits')
    useShellStore.getState().reset()
    expect(useShellStore.getState().billingFocus).toBeNull()
  })
})

describe('bench add hand-off (SOLUSDEV-330 P2: "Show on Live Bench" adds to the bench)', () => {
  const a = { id: 'a', kind: 'robot' as const }
  const b = { id: 'b', kind: 'part' as const }
  const c = { id: 'c', kind: 'cad' as const }

  it('queues requests in order across calls', () => {
    useShellStore.getState().requestBenchAdd([a, b])
    useShellStore.getState().requestBenchAdd([c])
    expect(useShellStore.getState().benchAdd).toEqual([a, b, c])
  })

  it('returns the queue once and empties it', () => {
    useShellStore.getState().requestBenchAdd([a, b])
    expect(useShellStore.getState().takeBenchAdd()).toEqual([a, b])
    expect(useShellStore.getState().takeBenchAdd()).toEqual([])
    expect(useShellStore.getState().benchAdd).toEqual([])
  })

  it('drops duplicates, within one call and across calls', () => {
    useShellStore.getState().requestBenchAdd([a, a, b])
    useShellStore.getState().requestBenchAdd([{ id: 'a', kind: 'robot' }, c])
    expect(useShellStore.getState().takeBenchAdd()).toEqual([a, b, c])
  })

  it('keeps the same id under another kind as a separate request', () => {
    useShellStore.getState().requestBenchAdd([a, { id: 'a', kind: 'part' }])
    expect(useShellStore.getState().takeBenchAdd()).toHaveLength(2)
  })

  it('holds at most 64 requests, keeping the oldest', () => {
    const many = Array.from({ length: 70 }, (_, i) => ({ id: `p${i}`, kind: 'part' as const }))
    useShellStore.getState().requestBenchAdd(many.slice(0, 40))
    useShellStore.getState().requestBenchAdd(many.slice(40))
    const taken = useShellStore.getState().takeBenchAdd()
    expect(taken).toHaveLength(64)
    expect(taken[0]).toEqual(many[0])
    expect(taken[63]).toEqual(many[63])
  })

  it('does not change the store for an empty request', () => {
    const before = useShellStore.getState().benchAdd
    useShellStore.getState().requestBenchAdd([])
    expect(useShellStore.getState().benchAdd).toBe(before)
  })

  it('never mutates the queue it handed out', () => {
    useShellStore.getState().requestBenchAdd([a])
    const first = useShellStore.getState().benchAdd
    useShellStore.getState().requestBenchAdd([b])
    expect(first).toEqual([a])
  })
})

describe('bench add menu hand-off (SOLUSDEV-330 P2: "Connect a device…" opens the add menu)', () => {
  it('sets a flag that is taken once', () => {
    expect(useShellStore.getState().takeBenchAddMenu()).toBe(false)
    useShellStore.getState().requestBenchAddMenu()
    expect(useShellStore.getState().benchAddMenu).toBe(true)
    expect(useShellStore.getState().takeBenchAddMenu()).toBe(true)
    expect(useShellStore.getState().takeBenchAddMenu()).toBe(false)
    expect(useShellStore.getState().benchAddMenu).toBe(false)
  })

  it('reset clears the add queue and the menu flag', () => {
    useShellStore.getState().requestBenchAdd([{ id: 'a', kind: 'robot' }])
    useShellStore.getState().requestBenchAddMenu()
    useShellStore.getState().reset()
    expect(useShellStore.getState().benchAdd).toEqual([])
    expect(useShellStore.getState().benchAddMenu).toBe(false)
  })
})

describe('routeKey', () => {
  it('keys main screens by name, alerts by id and extension pages by slug', () => {
    expect(routeKey({ name: 'bench' })).toBe('bench')
    expect(routeKey({ name: 'alert', alertId: 'a1' })).toBe('alert-a1')
    expect(routeKey({ name: 'ext-page', slug: 'bom' })).toBe('ext-page-bom')
  })

  it('gives two extension pages distinct keys so the screen transition replays', () => {
    expect(routeKey({ name: 'ext-page', slug: 'bom' })).not.toBe(
      routeKey({ name: 'ext-page', slug: 'cam' })
    )
  })
})
