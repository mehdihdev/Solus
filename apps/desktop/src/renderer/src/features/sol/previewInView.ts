// SOLUSDEV-317 (Phase 4 M1): a command card's Cmd/Ctrl+Enter arming clock
// starts only once its verbatim preview is actually on screen
// (sol-page.md "Command preview is open"). The observer is a context seam so
// jsdom tests (no IntersectionObserver) can drive visibility directly.
import { createContext, useContext, useEffect, useState } from 'react'
import { CommandApprovalContext } from './commandHotkey'

/** At least this fraction of the bounded preview region must be visible — or, for a
 *  region taller than the viewport (SOLUSDEV-331: a long plan step in the pill), it
 *  must fill at least this fraction of the viewport. */
export const IN_VIEW_RATIO = 0.5

/** Fire often enough that a tall region filling half the viewport is noticed. */
const THRESHOLDS = Array.from({ length: 21 }, (_, i) => i / 20)

function isInView(entry: IntersectionObserverEntry): boolean {
  if (!entry.isIntersecting) return false
  if (entry.intersectionRatio >= IN_VIEW_RATIO) return true
  const rootHeight = entry.rootBounds?.height ?? 0
  return rootHeight > 0 && (entry.intersectionRect?.height ?? 0) >= rootHeight * IN_VIEW_RATIO
}

/** Watch an element; report whether it is in view. Returns the disconnect. */
export type ObserveInView = (element: Element, onChange: (inView: boolean) => void) => () => void

/** The real observer. Without IntersectionObserver nothing is ever reported in
 *  view, so the shortcut fails closed (the Approve button still works). */
export const observeInView: ObserveInView = (element, onChange) => {
  if (typeof IntersectionObserver === 'undefined') return () => undefined
  const observer = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        onChange(isInView(entry))
      }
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
