import { expect, it, vi } from 'vitest'
import { createDocumentsBridge } from './documentsBridge'

it('sends the PDF on its own channel and never rejects', async () => {
  const invoke = vi.fn(async () => ({ ok: true }))
  const pdf = new Uint8Array([1])
  const bridge = createDocumentsBridge({ invoke })
  expect(await bridge.save('Report', pdf)).toEqual({ ok: true })
  expect(await bridge.print(pdf)).toEqual({ ok: true })
  expect(invoke.mock.calls).toEqual([
    ['document:save-pdf', 'Report', pdf],
    ['document:print-pdf', pdf]
  ])
  const broken = createDocumentsBridge({ invoke: async () => Promise.reject(new Error('gone')) })
  expect(await broken.print(pdf)).toEqual({ ok: false, reason: 'failed' })
})
