// SOLUSDEV-317 (Phase 4 M1): the default IntersectionObserver-backed seam that
// tells a command card its verbatim preview is on screen.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { IN_VIEW_RATIO, observeInView } from './previewInView'

type Callback = (entries: Partial<IntersectionObserverEntry>[]) => void

afterEach(() => {
  vi.unstubAllGlobals()
})

function stubObserver(): {
  fire: Callback
  options: () => IntersectionObserverInit | undefined
  disconnect: ReturnType<typeof vi.fn>
} {
  let callback: Callback = () => undefined
  let init: IntersectionObserverInit | undefined
  const disconnect = vi.fn()
  vi.stubGlobal(
    'IntersectionObserver',
    vi.fn(function (this: unknown, cb: Callback, options?: IntersectionObserverInit) {
      callback = cb
      init = options
      return { observe: vi.fn(), disconnect }
    })
  )
  return { fire: (entries) => callback(entries), options: () => init, disconnect }
}

describe('observeInView', () => {
  it('reports in view only at or above half visible', () => {
    const io = stubObserver()
    const onChange = vi.fn()
    const stop = observeInView(document.createElement('div'), onChange)
    io.fire([{ isIntersecting: true, intersectionRatio: 0.2 }])
    io.fire([{ isIntersecting: true, intersectionRatio: IN_VIEW_RATIO }])
    io.fire([{ isIntersecting: false, intersectionRatio: 0 }])
    expect(onChange.mock.calls).toEqual([[false], [true], [false]])
    expect(io.options()?.threshold).toContain(IN_VIEW_RATIO)
    stop()
    expect(io.disconnect).toHaveBeenCalled()
  })

  it('counts a region taller than its scroll area only once scrolled through top to bottom', () => {
    // SOLUSDEV-331: a 986 px Onshape plan step in the pill's ~440 px scroll area can never
    // be half visible; it is "seen" once its top and bottom edges have both been shown.
    const io = stubObserver()
    const onChange = vi.fn()
    observeInView(document.createElement('div'), onChange)
    const clipBottom = 440
    const at = (top: number): Partial<IntersectionObserverEntry> => {
      const bottom = top + 986
      const shownTop = Math.max(top, 0)
      const shownBottom = Math.min(bottom, clipBottom)
      const visible = Math.max(0, shownBottom - shownTop)
      return {
        isIntersecting: visible > 0,
        intersectionRatio: visible / 986,
        boundingClientRect: { top, bottom, height: 986 } as DOMRectReadOnly,
        intersectionRect: {
          top: shownTop,
          bottom: shownBottom,
          height: visible
        } as DOMRectReadOnly,
        rootBounds: { top: 0, bottom: 592, height: 592 } as DOMRectReadOnly
      }
    }
    io.fire([at(100)]) // top edge shown
    io.fire([at(-300)]) // middle fills the scroll area, bottom never shown yet
    io.fire([at(-700)]) // bottom edge (286) shown
    io.fire([at(-1000)]) // scrolled past
    expect(onChange.mock.calls).toEqual([[false], [false], [true], [false]])
  })

  it('a glimpse of the middle and the bottom without the top is never enough', () => {
    const io = stubObserver()
    const onChange = vi.fn()
    observeInView(document.createElement('div'), onChange)
    const entry = (top: number): Partial<IntersectionObserverEntry> => ({
      isIntersecting: true,
      intersectionRatio: 0.2,
      boundingClientRect: { top, bottom: top + 2000, height: 2000 } as DOMRectReadOnly,
      intersectionRect: {
        top: Math.max(top, 0),
        bottom: Math.min(top + 2000, 440),
        height: Math.min(top + 2000, 440) - Math.max(top, 0)
      } as DOMRectReadOnly,
      rootBounds: { top: 0, bottom: 592, height: 592 } as DOMRectReadOnly
    })
    io.fire([entry(-800)])
    io.fire([entry(-1700)])
    expect(onChange.mock.calls).toEqual([[false], [false]])
  })

  it('never reports in view without IntersectionObserver (fails closed)', () => {
    vi.stubGlobal('IntersectionObserver', undefined)
    const onChange = vi.fn()
    const stop = observeInView(document.createElement('div'), onChange)
    stop()
    expect(onChange).not.toHaveBeenCalled()
  })
})
