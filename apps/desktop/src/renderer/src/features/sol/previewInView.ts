// SOLUSDEV-317 (Phase 4 M1): a command card's Cmd/Ctrl+Enter arming clock
// starts only once its verbatim preview is actually on screen
// (sol-page.md "Command preview is open"). The observer is a context seam so
// jsdom tests (no IntersectionObserver) can drive visibility directly.
import { createContext, useContext, useEffect, useState } from 'react'
import { CommandApprovalContext } from './commandHotkey'

/** At least this fraction of the bounded preview region must be visible. A region taller
 *  than the viewport (SOLUSDEV-331: a long plan step in the pill) can never be, so it counts
 *  once both its top and its bottom edge have been on screen (judged from the clipped
 *  intersection) — it was scrolled through, not merely glimpsed. */
export const IN_VIEW_RATIO = 0.5

/** Sub-pixel layout tolerance when matching an edge. */
const EDGE_SLACK_PX = 1

/** Fire every 1% so an edge of a tall region is noticed soon after it enters the view. */
const THRESHOLDS = Array.from({ length: 101 }, (_, i) => i / 100)

/** Watch an element; report whether it is in view. Returns the disconnect. */
export type ObserveInView = (element: Element, onChange: (inView: boolean) => void) => () => void

/** The real observer. Without IntersectionObserver nothing is ever reported in
 *  view, so the shortcut fails closed (the Approve button still works). */
export const observeInView: ObserveInView = (element, onChange) => {
  if (typeof IntersectionObserver === 'undefined') return () => undefined
  let sawTop = false
  let sawBottom = false
  const isInView = (entry: IntersectionObserverEntry): boolean => {
    if (!entry.isIntersecting) return false
    if (entry.intersectionRatio >= IN_VIEW_RATIO) return true
    // Judge the edges from the clipped intersection, so a scroll container that hides
    // part of the window does not count as "on screen".
    const box = entry.boundingClientRect
    const shown = entry.intersectionRect
    if (!box || !shown) return false
    sawTop ||= shown.top <= box.top + EDGE_SLACK_PX
    sawBottom ||= shown.bottom >= box.bottom - EDGE_SLACK_PX
    return sawTop && sawBottom
  }
  const observer = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) onChange(isInView(entry))
    },
    { threshold: THRESHOLDS }
  )
  observer.observe(element)
  return () => observer.disconnect()
}

export const PreviewObserverContext = createContext<ObserveInView>(observeInView)

/** Feed a command card's preview visibility to the surface's arming clock.
 *  Returns the callback ref for the preview region; pass `enabled: false` for
 *  non-command cards. Unmounting forgets the clock. */
export function usePreviewInView(
  confirmationId: string,
  enabled: boolean
): (element: HTMLElement | null) => void {
  const registry = useContext(CommandApprovalContext)
  const observe = useContext(PreviewObserverContext)
  const [element, setElement] = useState<HTMLElement | null>(null)
  useEffect(() => {
    if (!enabled || !registry || !element) return
    const stop = observe(element, (inView) => registry.setInView(confirmationId, inView))
    return () => {
      stop()
      registry.forgetView(confirmationId)
    }
  }, [enabled, registry, observe, element, confirmationId])
  return setElement
}
