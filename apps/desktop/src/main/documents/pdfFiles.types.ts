// SOLUSDEV-341: the Save / Print channels' names and answer, shared by main and preload.
export const DOCUMENT_CHANNELS = { save: 'document:save-pdf', print: 'document:print-pdf' } as const

export type DocumentResult =
  | { ok: true }
  | { ok: false; reason: 'refused' | 'busy' | 'cancelled' | 'failed' }
