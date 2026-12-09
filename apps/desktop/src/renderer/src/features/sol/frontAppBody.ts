// SOLUSDEV-319 slice 4 (API-implementation.md `front_app`, sol-drive.md §2.2):
// main's front-app snapshot → the turn body's strict `front_app`. The API
// model forbids unknown keys and requires every key, so absent values are
// explicit nulls (a denied app: no title, pid, window id or binding). Pure.
import type { SolFrontApp } from '../../../../main/drive/frontAppShape'

export interface FrontAppBody {
  readonly bundle_id: string
  readonly name: string
  readonly title: string | null
  readonly pid: number | null
  readonly window_id: number | null
  readonly drivable: boolean
  readonly binding: 'project' | 'window' | 'site' | null
  /** Onshape in Firefox only (ADR-041 amendment 2026-12-06); null for every other app. */
  readonly site: 'cad.onshape.com' | null
}

/** A window- or site-bound app with no window in front: nothing to bind (the API
 *  would refuse `drivable: true, binding: "window" | "site"` without a window id). */
const isWindowless = (front: SolFrontApp): boolean =>
  front.drivable &&
  (front.binding === 'window' || front.binding === 'site') &&
  !(front.windowId !== null && front.windowId >= 1)

export function toFrontAppBody(front: SolFrontApp): FrontAppBody {
  const common = { bundle_id: front.bundleId, name: front.name, binding: front.binding }
  const gone = { title: null, pid: null, window_id: null, site: null, drivable: false } as const
  if (isWindowless(front)) {
    return { ...common, ...gone, binding: null }
  }
  if (!front.drivable) {
    return { ...common, ...gone }
  }
  return {
    ...common,
    title: front.title,
    pid: front.pid,
    window_id: front.windowId,
    site: front.binding === 'site' ? (front.site ?? null) : null,
    drivable: true
  }
}
