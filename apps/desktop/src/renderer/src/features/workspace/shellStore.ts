// Workspace shell interaction state: the active toast and the last main
// screen (used to return from detail views). SOLUSDEV-152 removed the
// prototype alert-resolution / bench-anomaly / SOL-chat state together with
// the fabricated demo data.
import { create } from 'zustand'
import type { BenchAddRequest } from '../bench/benchScreen.types'
import type { HomePaneView } from './HomeAccountNav'

export interface ShellToast {
  kind?: 'ok' | 'warn'
  title: string
  body: string
  action?: string
  alertId?: string
  /** SOLUSDEV-233: the action button navigates to this main screen (e.g. a
   *  backgrounded SOL reply's "View" jumps to the SOL page). */
  screen?: MainScreen
  /** SOLUSDEV-246 (STORE ST3): with `screen: 'store'`, the action opens this
   *  extension's detail page (the in-context suggestion after a source connects). */
  extensionSlug?: string
}

export type BillingFocus = 'credits'

export type MainScreen =
  | 'home'
  | 'workspace'
  | 'hardware'
  | 'bench'
  | 'sol'
  | 'store'
  | 'billing'
  | 'settings'

/** Where the shell is: a main screen (a rail item), an alert detail, or an
 *  installed extension's page view (SOLUSDEV-235 / EXT-14). Detail routes are
 *  render state in WorkspaceShell, never persisted; `lastMain` is the way back. */
export type ShellRoute =
  | { name: MainScreen }
  | { name: 'alert'; alertId: string }
  | { name: 'ext-page'; slug: string }
  /** SOLUSDEV-330 P2: the widget canvas, opened from the Workspace's Live Bench card. */
  | { name: 'widgets' }

/** Stable per-destination key: the screen-in transition replays per navigation,
 *  and two extension pages are two destinations. */
export function routeKey(route: ShellRoute): string {
  switch (route.name) {
    case 'alert':
      return `alert-${route.alertId}`
    case 'ext-page':
      return `ext-page-${route.slug}`
    default:
      return route.name
  }
}

export interface ShellState {
  toast: ShellToast | null
  lastMain: MainScreen
  /** SOLUSDEV-318: the Home pane the next Home mount opens on (a Settings
   *  "Open team page" / "Manage connected accounts" link). Home clears it. */
  homeView: HomePaneView | null
  /** SOLUSDEV-321 P7: the finding a SOL citation pill asked the Live Bench to open — read by the
   *  Bench's Findings pane on its next mount, which clears it. */
  benchFinding: string | null
  /** SOLUSDEV-325: the Billing section the next Billing mount scrolls to and
   *  highlights (SOL's Add credits). Billing clears it on mount. */
  billingFocus: BillingFocus | null
  /** SOLUSDEV-330 P2: "Show on Live Bench" requests the bench adds without replacing what is
   *  there. At most `BENCH_ADD_LIMIT`, no duplicate; the bench drains it with `takeBenchAdd`. */
  benchAdd: BenchAddRequest[]
  /** SOLUSDEV-330 P2: the menu item "Connect a device…" asks the bench to open its add menu. */
  benchAddMenu: boolean

  setToast: (toast: ShellToast) => void
  clearToast: () => void
  setLastMain: (screen: MainScreen) => void
  requestHomeView: (view: HomePaneView) => void
  clearHomeView: () => void
  requestBenchFinding: (findingId: string) => void
  clearBenchFinding: () => void
  requestBillingFocus: (focus: BillingFocus) => void
  clearBillingFocus: () => void
  requestBenchAdd: (requests: readonly BenchAddRequest[]) => void
  /** Returns the queued requests once and empties the queue. */
  takeBenchAdd: () => BenchAddRequest[]
  requestBenchAddMenu: () => void
  /** Returns whether the add menu was requested, once, and clears the flag. */
  takeBenchAddMenu: () => boolean
  reset: () => void
}

/** The most "Show on Live Bench" requests the shell keeps for the bench; later ones are dropped. */
const BENCH_ADD_LIMIT = 64

const INITIAL = {
  toast: null as ShellToast | null,
  lastMain: 'home' as MainScreen,
  homeView: null as HomePaneView | null,
  benchFinding: null as string | null,
  billingFocus: null as BillingFocus | null,
  benchAdd: [] as BenchAddRequest[],
  benchAddMenu: false
}

/** `queue` with `requests` appended: no duplicate (same id and kind), the oldest kept. */
function queueBenchAdd(
  queue: readonly BenchAddRequest[],
  requests: readonly BenchAddRequest[]
): BenchAddRequest[] {
  const seen = new Set(queue.map((r) => `${r.kind}:${r.id}`))
  const added = requests.filter((r) => {
    const key = `${r.kind}:${r.id}`
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
  return [...queue, ...added.map((r) => ({ id: r.id, kind: r.kind }))].slice(0, BENCH_ADD_LIMIT)
}

export const useShellStore = create<ShellState>((set, get) => ({
  ...INITIAL,

  setToast: (toast) => set({ toast }),
  clearToast: () => set({ toast: null }),
  setLastMain: (screen) => set({ lastMain: screen }),
  requestHomeView: (homeView) => set({ homeView }),
  clearHomeView: () => set({ homeView: null }),
  requestBenchFinding: (benchFinding) => set({ benchFinding }),
  clearBenchFinding: () => set({ benchFinding: null }),
  requestBillingFocus: (billingFocus) => set({ billingFocus }),
  clearBillingFocus: () => set({ billingFocus: null }),
  requestBenchAdd: (requests) => {
    if (requests.length === 0) return
    set((s) => ({ benchAdd: queueBenchAdd(s.benchAdd, requests) }))
  },
  takeBenchAdd: () => {
    const queued = get().benchAdd
    if (queued.length > 0) set({ benchAdd: [] })
    return queued
  },
  requestBenchAddMenu: () => set({ benchAddMenu: true }),
  takeBenchAddMenu: () => {
    const requested = get().benchAddMenu
    if (requested) set({ benchAddMenu: false })
    return requested
  },
  reset: () => set({ ...INITIAL, benchAdd: [] })
}))
