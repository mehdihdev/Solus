// SOLUSDEV-341 (ADR-049): Save and Print for a PDF the report viewer shows. The bytes come from a
// renderer, so they are checked here: a PDF by its first bytes, within the store's own limit, from
// Solus's own window. The person picks where a save goes; the renderer never sees or names a path.
import type { DocumentResult } from './pdfFiles.types'

/** The most a stored report can weigh (`MAX_REPORT_BYTES` on the server). */
export const MAX_PDF_BYTES = 8 * 1024 * 1024
const MAGIC = '%PDF-'
const MAX_NAME = 100

export interface PdfFilesDeps {
  /** The system's save dialog; null when the person cancels. */
  chooseSavePath: (suggested: string) => Promise<string | null>
  writeFile: (path: string, bytes: Uint8Array) => Promise<void>
  /** Opens the system's print dialog; true when it was sent to a printer. */
  printPdf: (bytes: Uint8Array) => Promise<boolean>
}

function pdfBytes(value: unknown): Uint8Array | null {
  if (!(value instanceof Uint8Array)) return null
  if (value.byteLength < MAGIC.length || value.byteLength > MAX_PDF_BYTES) return null
  return Buffer.from(value.subarray(0, MAGIC.length)).toString('latin1') === MAGIC ? value : null
}

/** A plain file name: no folders, control characters or leading dots, always `.pdf`. */
export function pdfFileName(title: unknown): string {
  const plain = (typeof title === 'string' ? title : '')
    // eslint-disable-next-line no-control-regex
    .replace(/[\u0000-\u001f\u007f<>:"/\\|?*\u202a-\u202e\u2066-\u2069]/g, ' ')
    .replace(/\s+/g, ' ')
    .replace(/^[. ]+|[. ]+$/g, '')
    .slice(0, MAX_NAME)
    .trim()
  return `${plain || 'Solus report'}.pdf`
}

export class PdfFiles {
  private busy = false

  constructor(private readonly deps: PdfFilesDeps) {}

  save(allowed: boolean, title: unknown, bytes: unknown): Promise<DocumentResult> {
    return this.run(allowed, bytes, async (pdf) => {
      const path = await this.deps.chooseSavePath(pdfFileName(title))
      if (path === null) return false
      await this.deps.writeFile(path, pdf)
      return true
    })
  }

  print(allowed: boolean, bytes: unknown): Promise<DocumentResult> {
    return this.run(allowed, bytes, (pdf) => this.deps.printPdf(pdf))
  }

  /** One system dialog at a time. */
  private async run(
    allowed: boolean,
    bytes: unknown,
    act: (pdf: Uint8Array) => Promise<boolean>
  ): Promise<DocumentResult> {
    const pdf = allowed ? pdfBytes(bytes) : null
    if (pdf === null) return { ok: false, reason: 'refused' }
    if (this.busy) return { ok: false, reason: 'busy' }
    this.busy = true
    try {
      return (await act(pdf)) ? { ok: true } : { ok: false, reason: 'cancelled' }
    } catch (error) {
      console.error('pdf document action failed', error)
      return { ok: false, reason: 'failed' }
    } finally {
      this.busy = false
    }
  }
}
