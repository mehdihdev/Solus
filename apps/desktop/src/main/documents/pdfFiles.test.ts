// @vitest-environment node
import { describe, expect, it, vi } from 'vitest'
import { MAX_PDF_BYTES, PdfFiles, pdfFileName, type PdfFilesDeps } from './pdfFiles'

const PDF = new TextEncoder().encode('%PDF-1.7 page')

function files(over: Partial<PdfFilesDeps> = {}): { files: PdfFiles; deps: PdfFilesDeps } {
  const deps: PdfFilesDeps = {
    chooseSavePath: vi.fn(async () => '/picked/report.pdf'),
    writeFile: vi.fn(async () => undefined),
    printPdf: vi.fn(async () => true),
    ...over
  }
  return { files: new PdfFiles(deps), deps }
}

describe('PdfFiles', () => {
  it('saves where the person picks, and nowhere the renderer says', async () => {
    const { files: f, deps } = files()
    expect(await f.save(true, '../../etc/bme280 design report', PDF)).toEqual({ ok: true })
    expect(deps.chooseSavePath).toHaveBeenCalledWith('etc bme280 design report.pdf')
    expect(deps.writeFile).toHaveBeenCalledWith('/picked/report.pdf', PDF)
  })

  it('writes nothing when the save dialog is cancelled', async () => {
    const { files: f, deps } = files({ chooseSavePath: async () => null })
    expect(await f.save(true, 'x', PDF)).toEqual({ ok: false, reason: 'cancelled' })
    expect(deps.writeFile).not.toHaveBeenCalled()
  })

  it.each([
    ['another window', false, PDF],
    ['a file that is no PDF', true, new TextEncoder().encode('<html></html>')],
    ['too few bytes', true, new Uint8Array(2)],
    ['text', true, '%PDF-1.7'],
    ['an oversized file', true, new Uint8Array(MAX_PDF_BYTES + 1)]
  ])('refuses %s without opening a dialog', async (_name, allowed, bytes) => {
    const { files: f, deps } = files()
    expect(await f.save(allowed, 'x', bytes)).toEqual({ ok: false, reason: 'refused' })
    expect(await f.print(allowed, bytes)).toEqual({ ok: false, reason: 'refused' })
    expect(deps.chooseSavePath).not.toHaveBeenCalled()
    expect(deps.printPdf).not.toHaveBeenCalled()
  })

  it('opens one system dialog at a time and is free again after a failure', async () => {
    let fail: (error: Error) => void = () => undefined
    const { files: f } = files({ printPdf: () => new Promise((_, reject) => (fail = reject)) })
    const first = f.print(true, PDF)
    expect(await f.save(true, 'x', PDF)).toEqual({ ok: false, reason: 'busy' })
    vi.spyOn(console, 'error').mockImplementation(() => undefined)
    fail(new Error('no printer'))
    expect(await first).toEqual({ ok: false, reason: 'failed' })
    expect(await f.save(true, 'x', PDF)).toEqual({ ok: true })
  })

  it('reports a cancelled print as cancelled', async () => {
    const { files: f } = files({ printPdf: async () => false })
    expect(await f.print(true, PDF)).toEqual({ ok: false, reason: 'cancelled' })
  })
})

describe('pdfFileName', () => {
  it.each([
    ['', 'Solus report.pdf'],
    [undefined, 'Solus report.pdf'],
    ['..', 'Solus report.pdf'],
    ['a\u0000b\u202ec', 'a b c.pdf'],
    ['x'.repeat(300), `${'x'.repeat(100)}.pdf`]
  ])('%j', (title, name) => expect(pdfFileName(title)).toBe(name))
})
