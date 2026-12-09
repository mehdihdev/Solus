// SOLUSDEV-319 slice 4 (docs/architecture/sol-drive.md §2.2 "Main: summon
// snapshot and relay"; ADR-041 2026-10-31): the front-app snapshot main keeps
// from the helper's `identify.front`, and the exact shape the SOL renderer may
// receive. Pure — shared by main (producer), preload (validator) and renderer.
// Never bounds or documentDir; for an app that cannot be driven never a pid,
// window id or title (the helper already withholds them; main re-checks).

export type FrontBinding = 'project' | 'window' | 'site'

/** ADR-041 amendment (2026-12-06): the one host a site-bound window may carry.
 *  Main trusts only this literal, whatever the helper reports. */
export const ONSHAPE_SITE = 'cad.onshape.com'
/** The one browser a site-bound window may be (Firefox stays denied otherwise). */
export const SITE_BOUND_BUNDLE = 'org.mozilla.firefox'

/** A drivable app in front: bound by project (KiCad) or by this window. */
export interface SolFrontDrivable {
  drivable: true
  binding: FrontBinding
  bundleId: string
  /** The app's localized name, ≤ 64 scalars, visible text only. Untrusted. */
  name: string
  pid: number
  /** ≥ 1. Null only for a project-bound app with no ordinary window in front; a
   *  window-bound app without one is not drivable (nothing to bind). */
  windowId: number | null
  /** Present exactly when `binding` is "site": the tab host, always ONSHAPE_SITE. */
  site?: typeof ONSHAPE_SITE
  /** The window title, ≤ 256 scalars, visible text only. Untrusted. */
  title: string | null
}

/** Denied (`binding: null`) or project-bound without a usable workspace. */
export interface SolFrontNotDrivable {
  drivable: false
  binding: 'project' | null
  bundleId: string
  name: string
}

/** The payload of SOL_WINDOW_CHANNELS.frontApp (main → SOL window), or null. */
export type SolFrontApp = SolFrontDrivable | SolFrontNotDrivable

export const FRONT_NAME_MAX = 64
export const FRONT_TITLE_MAX = 256
const PID_MAX = 2 ** 31 - 1
const WINDOW_ID_MAX = 2 ** 32 - 1
const BUNDLE_ID = /^[A-Za-z0-9][A-Za-z0-9.-]{0,127}$/
/** Control, format, private-use, unassigned, surrogate and line/paragraph
 *  separators — the API's hidden set (binding.py `_HIDDEN`). */
const INVISIBLE = /[\p{Cc}\p{Cf}\p{Co}\p{Cn}\p{Cs}\p{Zl}\p{Zp}]/gu

/** ProjectBoundApps (compiled into solus-input): byte-exact. */
const PROJECT_BOUND: ReadonlySet<string> = new Set(['org.kicad.kicad', 'org.kicad.eeschema'])
/** The denylist's "Solus itself" family entries (§2.2): the app and the dev shell. */
const SOLUS_FAMILIES = ['com.solusforge.solus', 'com.github.Electron'] as const

export const isProjectBoundBundle = (bundleId: string): boolean => PROJECT_BOUND.has(bundleId)

const inFamily = (id: string, family: string): boolean =>
  id === family || id.startsWith(`${family}.`)

/** A denied front that is Solus itself — summoning over Solus keeps the
 *  previous snapshot. */
export function isSolusFront(front: SolFrontApp | null): boolean {
  if (front === null || front.drivable) return false
  return SOLUS_FAMILIES.some((family) => inFamily(front.bundleId, family))
}

const isRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v)

const isPid = (v: unknown): v is number =>
  typeof v === 'number' && Number.isSafeInteger(v) && v >= 1 && v <= PID_MAX

/** A real window id (the API's 1 … 2³²−1; the helper's 0 means "none"). */
const isWindowId = (v: unknown): v is number =>
  typeof v === 'number' && Number.isSafeInteger(v) && v >= 1 && v <= WINDOW_ID_MAX

const isBundleId = (v: unknown): v is string => typeof v === 'string' && BUNDLE_ID.test(v)

/** Drop invisible characters, then cut to `max` Unicode scalars. */
function clean(raw: string, max: number): string {
  return [...raw.replace(INVISIBLE, '')].slice(0, max).join('')
}

const isBinding = (v: unknown): v is FrontBinding =>
  v === 'project' || v === 'window' || v === 'site'

/** The literal host, on the one browser allowed to carry it. */
const isOnshapeSite = (site: unknown, bundleId: string): boolean =>
  site === ONSHAPE_SITE && bundleId === SITE_BOUND_BUNDLE

/** The helper's window id: a real id, null for none (0 also means none), or
 *  undefined when malformed. */
function windowIdFrom(v: unknown): number | null | undefined {
  if (v === null || v === 0) return null
  return isWindowId(v) ? v : undefined
}

/** A window-bound app needs a window in front; a site-bound one the Onshape site. */
function canBind(binding: string, windowId: number | null, site: unknown, bundleId: string): boolean {
  if ((binding === 'window' || binding === 'site') && windowId === null) return false
  return binding !== 'site' || isOnshapeSite(site, bundleId)
}

/** A drivable front's fields, or undefined when any is malformed. A window-bound
 *  app with no window in front has nothing to bind, so it is not drivable. */
function drivableFrom(
  front: Record<string, unknown>,
  bundleId: string,
  name: string
): SolFrontApp | undefined {
  const { binding, pid, title } = front
  const windowId = windowIdFrom(front.windowId)
  if (!isBinding(binding) || !isPid(pid) || windowId === undefined) return undefined
  if (title !== null && typeof title !== 'string') return undefined
  if (!canBind(binding, windowId, front.site, bundleId)) {
    return { drivable: false, binding: null, bundleId, name }
  }
  const cleanTitle = title === null ? null : clean(title, FRONT_TITLE_MAX)
  const base = { drivable: true as const, binding, bundleId, name, pid, windowId }
  return binding === 'site'
    ? { ...base, site: ONSHAPE_SITE, title: cleanTitle }
    : { ...base, title: cleanTitle }
}

/** The helper's `identify.front` → the snapshot; `null` when nothing is in
 *  front, `undefined` when the reply is malformed (treated as "unknown"). */
export function frontFromIdentify(front: unknown): SolFrontApp | null | undefined {
  if (front === null) return null
  if (!isRecord(front) || !isBundleId(front.bundleId) || typeof front.name !== 'string') {
    return undefined
  }
  const bundleId = front.bundleId
  const name = clean(front.name, FRONT_NAME_MAX) || bundleId
  if (front.drivable === true) return drivableFrom(front, bundleId, name)
  if (front.drivable !== false) return undefined
  return notDrivableFrom(front.binding, bundleId, name)
}

/** A not-drivable front's snapshot, or undefined when its binding is malformed. */
function notDrivableFrom(
  binding: unknown,
  bundleId: string,
  name: string
): SolFrontApp | undefined {
  // A site-bound front that cannot drive (wrong_site) is just not drivable.
  if (binding === 'site') return { drivable: false, binding: null, bundleId, name }
  if (binding !== null && binding !== 'project') return undefined
  return { drivable: false, binding, bundleId, name }
}

const isCleanText = (v: unknown, max: number): v is string =>
  typeof v === 'string' && [...v].length <= max && v.replace(INVISIBLE, '') === v

const hasOnlyKeys = (r: Record<string, unknown>, keys: readonly string[]): boolean =>
  Object.keys(r).every((k) => keys.includes(k))

const DRIVABLE_KEYS = [
  'drivable',
  'binding',
  'bundleId',
  'name',
  'pid',
  'windowId',
  'title',
  'site'
]
const NOT_DRIVABLE_KEYS = ['drivable', 'binding', 'bundleId', 'name']

const isDrivablePayload = (raw: Record<string, unknown>): boolean =>
  hasOnlyKeys(raw, DRIVABLE_KEYS) &&
  isBinding(raw.binding) &&
  isPid(raw.pid) &&
  (isWindowId(raw.windowId) || (raw.windowId === null && raw.binding === 'project')) &&
  (raw.binding === 'site'
    ? isOnshapeSite(raw.site, raw.bundleId as string)
    : raw.site === undefined) &&
  (raw.title === null || isCleanText(raw.title, FRONT_TITLE_MAX))

const isNotDrivablePayload = (raw: Record<string, unknown>): boolean =>
  (raw.binding === null || raw.binding === 'project') && hasOnlyKeys(raw, NOT_DRIVABLE_KEYS)

/** Preload: a SolFrontApp exactly as main produces it, nothing more. */
export function isSolFrontApp(raw: unknown): raw is SolFrontApp {
  if (!isRecord(raw) || !isBundleId(raw.bundleId) || !isCleanText(raw.name, FRONT_NAME_MAX)) {
    return false
  }
  if (raw.drivable === true) return isDrivablePayload(raw)
  return raw.drivable === false && isNotDrivablePayload(raw)
}
