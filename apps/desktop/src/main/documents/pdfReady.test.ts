// @vitest-environment node
import { describe, expect, it, vi } from 'vitest'
import { pageCount, whenDrawn } from './pdfReady'

const pdf = (pages: number): Uint8Array =>
  new TextEncoder().encode(`%PDF-1.4 /Type /Pages ${'<< /Type /Page >> '.repeat(pages)}`)

describe('pageCount', () => {
  it('counts pages and not the page tree', () => {
    expect(pageCount(pdf(9))).toBe(9)
    expect(pageCount(new TextEncoder().encode('/Type/Page/Parent /Type/Pages'))).toBe(1)
  })
})

describe('whenDrawn', () => {
  it('waits until a trial print holds every page', async () => {
    const trial = vi.fn(async () => pdf(9))
    trial.mockResolvedValueOnce(pdf(1))
    await whenDrawn(trial, 9, { everyMs: 1, withinMs: 1000 })
    expect(trial).toHaveBeenCalledTimes(2)
  })

  it('fails instead of letting a blank sheet reach the printer', async () => {
    const waiting = whenDrawn(async () => pdf(1), 9, { everyMs: 1, withinMs: 20 })
    await expect(waiting).rejects.toThrow('not drawn')
  })

  it('tries again when Chromium refuses to print a viewer that has no pages yet', async () => {
    const trial = vi.fn(async () => pdf(9))
    trial.mockRejectedValueOnce(new Error('Failed to generate PDF: Printing failed'))
    await whenDrawn(trial, 9, { everyMs: 1, withinMs: 1000 })
    expect(trial).toHaveBeenCalledTimes(2)
  })

  it('fails in the end when every trial print is refused', async () => {
    const trial = (): Promise<Uint8Array> => Promise.reject(new Error('Printing failed'))
    await expect(whenDrawn(trial, 9, { everyMs: 1, withinMs: 20 })).rejects.toThrow('not drawn')
  })

  it('gives up on a trial print that never answers', async () => {
    const waiting = whenDrawn(() => new Promise(() => undefined), 9, { everyMs: 1, withinMs: 20 })
    await expect(waiting).rejects.toThrow('not drawn')
  })

  it('refuses a file whose pages cannot be counted', async () => {
    await expect(whenDrawn(async () => pdf(1), 0)).rejects.toThrow('pages')
  })
})
