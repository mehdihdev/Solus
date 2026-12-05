// SOLUSDEV-331 — window.solus.freecadAddon forwards to exactly three channels.
import { describe, expect, it, vi } from 'vitest'
import { FREECAD_ADDON_CHANNELS } from './channels'
import { createFreecadAddonBridge } from './preloadBridge'

describe('createFreecadAddonBridge', () => {
  it('invokes the fixed channels with the request', async () => {
    const invoke = vi.fn(async () => ({ ok: false, code: 'internal' }))
    const bridge = createFreecadAddonBridge({ invoke })
    await bridge.status()
    await bridge.install({ consent: true })
    await bridge.uninstall({ consent: true })
    expect(invoke.mock.calls).toEqual([
      [FREECAD_ADDON_CHANNELS.status],
      [FREECAD_ADDON_CHANNELS.install, { consent: true }],
      [FREECAD_ADDON_CHANNELS.uninstall, { consent: true }]
    ])
  })

  it('exposes nothing but the three methods', () => {
    expect(Object.keys(createFreecadAddonBridge({ invoke: vi.fn() })).sort()).toEqual([
      'install',
      'status',
      'uninstall'
    ])
  })
})
