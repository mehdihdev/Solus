// SOLUSDEV-341: pdf.js behind three calls, so the viewer (and its tests) never touch the library.
// The legacy build: the normal one needs a newer Chromium than Electron 39's. Its worker ships inside the app and the page policy is unchanged: no eval, no WebAssembly.
import type { PDFDocumentProxy } from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/legacy/build/pdf.worker.min.mjs?url'

export interface PageSize {
  readonly width: number
  readonly height: number
}

export interface PdfDocument {
  readonly pages: readonly PageSize[]
  /** Draws page `index` as wide as `width` CSS pixels; the answer stops the drawing. */
  draw: (canvas: HTMLCanvasElement, index: number, width: number, onFail: () => void) => () => void
  close: () => void
}

/** Reads the PDF; rejects when it is not one. The library loads on first use only. */
export async function openPdf(bytes: Uint8Array): Promise<PdfDocument> {
  const pdfjs = await import('pdfjs-dist/legacy/build/pdf.mjs')
  pdfjs.GlobalWorkerOptions.workerSrc = workerUrl
  // The worker takes the buffer it is given: hand it a copy, the original is saved and printed.
  const task = pdfjs.getDocument({ data: bytes.slice(), useWasm: false, enableXfa: false })
  const document = await task.promise
  const pages: PageSize[] = []
  for (let number = 1; number <= document.numPages; number++) {
    const { width, height } = (await document.getPage(number)).getViewport({ scale: 1 })
    pages.push({ width, height })
  }
  return {
    pages,
    draw: (canvas, index, width, onFail) =>
      drawPage(document, canvas, index, width / pages[index].width, onFail),
    close: () => void task.destroy()
  }
}

function drawPage(
  document: PDFDocumentProxy,
  canvas: HTMLCanvasElement,
  index: number,
  scale: number,
  onFail: () => void
): () => void {
  let stopped = false
  let stop = (): void => undefined
  void document
    .getPage(index + 1)
    .then((page) => {
      if (stopped) return
      const viewport = page.getViewport({ scale: scale * window.devicePixelRatio })
      canvas.width = Math.round(viewport.width)
      canvas.height = Math.round(viewport.height)
      const drawing = page.render({ canvas, viewport })
      stop = () => drawing.cancel()
      return drawing.promise
    })
    .catch((error: unknown) => {
      if (stopped) return
      console.error('PDF page could not be drawn', error)
      onFail()
    })
  return () => {
    stopped = true
    stop()
  }
}
