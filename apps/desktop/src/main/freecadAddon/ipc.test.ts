// SOLUSDEV-331 — freecadAddon:* IPC: sender-gated, consent-required, one
// mutating run at a time, fixed channel set.
import { describe, expect, it, vi } from 'vitest'
import { FREECAD_ADDON_CHANNELS, type AddonResult } from './channels'
import { createFreecadAddonIpc, registerFreecadAddonIpc } from './ipc'

const ok = (action: 'status' | 'install' | 'uninstall'): AddonResult => ({
  ok: true,
  action,
  freecad: null,
  status: null,
  removed: null
})

function setup(over: { allowed?: boolean; base?: boolean } = {}): {
  run: ReturnType<typeof vi.fn>
  ipc: ReturnType<typeof createFreecadAddonIpc>
  release: () => void
} {
  let release: () => void = () => undefined
  const run = vi.fn(
    (_b: unknown, action: 'status' | 'install' | 'uninstall') =>
      new Promise<AddonResult>((resolve) => {
        release = () => resolve(ok(action))
      })
  )
  const ipc = createFreecadAddonIpc({
    isAllowed: () => over.allowed !== false,
    commandLine: () => (over.base === false ? null : { command: '/c', args: [] }),
    env: () => ({}),
    run
  })
  return { run, ipc, release: () => release() }
}

const ev = { sender: {} }

describe('createFreecadAddonIpc', () => {
  it('rejects an unauthorized sender on every channel', async () => {
    const { ipc, run } = setup({ allowed: false })
    await expect(ipc.status(ev)).rejects.toThrow('unauthorized sender')
    await expect(ipc.install(ev, { consent: true })).rejects.toThrow('unauthorized sender')
    await expect(ipc.uninstall(ev, { consent: true })).rejects.toThrow('unauthorized sender')
    expect(run).not.toHaveBeenCalled()
  })

  it('runs status without consent', async () => {
    const { ipc, run, release } = setup()
    const p = ipc.status(ev)
    release()
    await expect(p).resolves.toMatchObject({ ok: true, action: 'status' })
    expect(run.mock.calls[0][1]).toBe('status')
  })

  it.each([
    undefined,
    null,
    {},
    { consent: false },
    { consent: 'true' },
    { consent: true, x: 1 },
    'yes'
  ])('refuses install without exact consent: %j', async (input) => {
    const { ipc, run } = setup()
    await expect(ipc.install(ev, input)).resolves.toEqual({ ok: false, code: 'internal' })
    await expect(ipc.uninstall(ev, input)).resolves.toEqual({ ok: false, code: 'internal' })
    expect(run).not.toHaveBeenCalled()
  })

  it('runs install with consent', async () => {
    const { ipc, run, release } = setup()
    const p = ipc.install(ev, { consent: true })
    release()
    await expect(p).resolves.toMatchObject({ action: 'install' })
    expect(run.mock.calls[0][1]).toBe('install')
  })

  it('allows only one install/uninstall at a time', async () => {
    const { ipc, run, release } = setup()
    const first = ipc.install(ev, { consent: true })
    await expect(ipc.uninstall(ev, { consent: true })).resolves.toEqual({
      ok: false,
      code: 'internal'
    })
    expect(run).toHaveBeenCalledTimes(1)
    release()
    await first
    const again = ipc.uninstall(ev, { consent: true })
    release()
    await expect(again).resolves.toMatchObject({ action: 'uninstall' })
  })

  it('reports unavailable when there is no companion command', async () => {
    const { ipc } = setup({ base: false })
    await expect(ipc.status(ev)).resolves.toEqual({ ok: false, code: 'unavailable' })
  })
})

describe('registerFreecadAddonIpc', () => {
  it('registers exactly the three fixed channels', () => {
    const handle = vi.fn()
    registerFreecadAddonIpc({ handle }, setup().ipc)
    expect(handle.mock.calls.map((c) => c[0]).sort()).toEqual(
      Object.values(FREECAD_ADDON_CHANNELS).sort()
    )
  })
})
