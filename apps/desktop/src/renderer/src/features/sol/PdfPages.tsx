// SOLUSDEV-341: a PDF's pages to scroll and zoom, with their thumbnails beside them. A page is
// drawn while it is near the view and dropped after, so a long report stays light.
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { PdfDocument } from './pdfDocument'

const THUMB_WIDTH = 104
const PAGE_GUTTER = 48

function PageCanvas({
  pdf,
  index,
  width
}: {
  pdf: PdfDocument
  index: number
  width: number
}): React.JSX.Element {
  const canvas = useRef<HTMLCanvasElement>(null)
  const [near, setNear] = useState(false)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    const element = canvas.current
    if (!element) return
    const watcher = new IntersectionObserver(([entry]) => setNear(entry.isIntersecting), {
      // The margin only counts against the box that scrolls, not the window.
      root: element.closest('.sol-pdf-thumbs, .sol-pdf-view'),
      rootMargin: '400px'
    })
    watcher.observe(element)
    return () => watcher.disconnect()
  }, [])
  useEffect(() => {
    const element = canvas.current
    if (!element || !near) return
    const stop = pdf.draw(element, index, width, () => setFailed(true))
    return () => {
      stop()
      element.width = 0
    }
  }, [pdf, index, width, near])
  const { width: w, height: h } = pdf.pages[index]
  return (
    <canvas
      ref={canvas}
      role="img"
      aria-label={`Page ${index + 1} of ${pdf.pages.length}${failed ? ', could not be drawn' : ''}`}
      data-failed={failed || undefined}
      className="sol-pdf-canvas"
      style={{ width, height: (width * h) / w }}
    />
  )
}

/** The page whose middle is nearest the view's. */
function nearestPage(view: HTMLElement): number {
  const middle = view.scrollTop + view.clientHeight / 2
  const distances = [...view.children].map((child) => {
    const page = child as HTMLElement
    return Math.abs(page.offsetTop + page.offsetHeight / 2 - middle)
  })
  return distances.indexOf(Math.min(...distances))
}

export function PdfPages({ pdf, zoom }: { pdf: PdfDocument; zoom: number }): React.JSX.Element {
  const view = useRef<HTMLDivElement>(null)
  const [fit, setFit] = useState(800)
  const [current, setCurrent] = useState(0)
  useLayoutEffect(() => {
    const element = view.current
    if (!element) return
    const measure = (): void => setFit(Math.max(240, element.clientWidth - PAGE_GUTTER))
    measure()
    const watcher = new ResizeObserver(measure)
    watcher.observe(element)
    return () => watcher.disconnect()
  }, [])
  const show = (index: number): void => {
    const page = view.current?.children[index] as HTMLElement | undefined
    page?.scrollIntoView?.({ block: 'start' })
    setCurrent(index)
  }
  return (
    <div className="sol-pdf">
      <nav className="sol-pdf-thumbs" aria-label="Pages">
        {pdf.pages.map((_, index) => (
          <button
            key={index}
            type="button"
            className="sol-pdf-thumb"
            aria-label={`Go to page ${index + 1}`}
            aria-current={index === current ? 'page' : undefined}
            onClick={() => show(index)}
          >
            <PageCanvas pdf={pdf} index={index} width={THUMB_WIDTH} />
            <span>{index + 1}</span>
          </button>
        ))}
      </nav>
      <div
        ref={view}
        className="sol-pdf-view"
        tabIndex={0}
        aria-label="Report pages"
        onScroll={(event) => setCurrent(nearestPage(event.currentTarget))}
      >
        {pdf.pages.map((_, index) => (
          <div key={index} className="sol-pdf-page">
            <PageCanvas pdf={pdf} index={index} width={fit * zoom} />
          </div>
        ))}
      </div>
    </div>
  )
}
