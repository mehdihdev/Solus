// SOLUSDEV-341: the renderer end of Save and Print for a PDF, exposed as window.solus.documents.
// A pure factory over an injected ipcRenderer (the diagnosticsBridge pattern). Never rejects.
import { DOCUMENT_CHANNELS, type DocumentResult } from '../main/documents/pdfFiles.types'

export interface DocumentsIpc {
  invoke(channel: string, ...args: unknown[]): Promise<unknown>
}

export interface DocumentsBridge {
  save(title: string, pdf: Uint8Array): Promise<DocumentResult>
  print(pdf: Uint8Array): Promise<DocumentResult>
}

export function createDocumentsBridge(ipc: DocumentsIpc): DocumentsBridge {
  const ask = async (channel: string, ...args: unknown[]): Promise<DocumentResult> => {
    try {
      return (await ipc.invoke(channel, ...args)) as DocumentResult
    } catch {
      return { ok: false, reason: 'failed' }
    }
  }
  return {
    save: (title, pdf) => ask(DOCUMENT_CHANNELS.save, title, pdf),
    print: (pdf) => ask(DOCUMENT_CHANNELS.print, pdf)
  }
}
