// SOLUSDEV-331 — Settings › FreeCAD add-on state over window.solus.freecadAddon.
import { act, renderHook, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { AddonResult, FreecadAddonBridge } from '../../../../../main/freecadAddon/channels'
import { useFreecadAddon } from './useFreecadAddon'

const status = (
  state: 'not_installed' | 'installed',
  restart = false,
  found = true
): AddonResult => ({
  ok: true,
  action: 'status',
  freecad: { found, version: found ? '1.0.2' : null },
  status: { state, restartRequired: restart, tokenPresent: state === 'installed' },
  removed: null
})

function bridge(over: Partial<FreecadAddonBridge> = {}): FreecadAddonBridge {
  return {
    status: vi.fn(async () => status('not_installed')),
    install: vi.fn(),
    uninstall: vi.fn(),
    ...over
  } as FreecadAddonBridge
}

describe('useFreecadAddon', () => {
  it('is unavailable without a bridge (browser preview)', () => {
    const { result } = renderHook(() => useFreecadAddon(null))
    expect(result.current.available).toBe(false)
  })

  it('detects, then reports the snapshot', async () => {
    const b = bridge()
    const { result } = renderHook(() => useFreecadAddon(b))
    expect(result.current.phase).toBe('detecting')
    await waitFor(() => expect(result.current.phase).toBe('ready'))
    expect(result.current.snapshot?.status.state).toBe('not_installed')
  })

  it('goes to error when the first status fails or throws', async () => {
    const failing = bridge({
      status: vi.fn(async () => ({ ok: false, code: 'unavailable' }) as AddonResult)
    })
    const a = renderHook(() => useFreecadAddon(failing))
    await waitFor(() => expect(a.result.current.phase).toBe('error'))
    expect(a.result.current.errorCode).toBe('unavailable')
    const throwing = bridge({
      status: vi.fn(async () => {
        throw new Error('x')
      })
    })
    const t = renderHook(() => useFreecadAddon(throwing))
    await waitFor(() => expect(t.result.current.phase).toBe('error'))
    expect(t.result.current.errorCode).toBe('internal')
  })

  it('consent step opens and cancels without installing', async () => {
    const b = bridge()
    const { result } = renderHook(() => useFreecadAddon(b))
    await waitFor(() => expect(result.current.phase).toBe('ready'))
    act(() => result.current.actions.openConsent())
    expect(result.current.consentOpen).toBe(true)
    act(() => result.current.actions.cancelConsent())
    expect(result.current.consentOpen).toBe(false)
    expect(b.install).not.toHaveBeenCalled()
  })

  it('install sends consent, shows busy, then lands on restart-needed', async () => {
    let finish: (r: AddonResult) => void = () => undefined
    const install = vi.fn(() => new Promise<AddonResult>((r) => (finish = r)))
    const b = bridge({ install })
    const { result } = renderHook(() => useFreecadAddon(b))
    await waitFor(() => expect(result.current.phase).toBe('ready'))
    act(() => result.current.actions.openConsent())
    act(() => result.current.actions.confirmInstall())
    expect(install).toHaveBeenCalledWith({ consent: true })
    expect(result.current.busy).toBe('install')
    expect(result.current.consentOpen).toBe(false)
    await act(async () =>
      finish({
        ok: true,
        action: 'install',
        freecad: null,
        status: { state: 'installed', restartRequired: true, tokenPresent: true },
        removed: null
      })
    )
    expect(result.current.busy).toBeNull()
    expect(result.current.snapshot?.status.restartRequired).toBe(true)
  })

  it('a failed install keeps the snapshot and reports the code', async () => {
    const install = vi.fn(async () => ({ ok: false, code: 'install_failed' }) as AddonResult)
    const b = bridge({ install })
    const { result } = renderHook(() => useFreecadAddon(b))
    await waitFor(() => expect(result.current.phase).toBe('ready'))
    act(() => result.current.actions.confirmInstall())
    await waitFor(() => expect(result.current.errorCode).toBe('install_failed'))
    expect(result.current.snapshot?.status.state).toBe('not_installed')
  })

  it('a thrown install is reported as internal', async () => {
    const install = vi.fn(async () => {
      throw new Error('ipc')
    })
    const b = bridge({ install })
    const { result } = renderHook(() => useFreecadAddon(b))
    await waitFor(() => expect(result.current.phase).toBe('ready'))
    act(() => result.current.actions.confirmInstall())
    await waitFor(() => expect(result.current.errorCode).toBe('internal'))
    expect(result.current.busy).toBeNull()
  })

  it('uninstall sends consent and returns to not installed', async () => {
    const uninstall = vi.fn(
      async () =>
        ({
          ok: true,
          action: 'uninstall',
          freecad: null,
          status: null,
          removed: true
        }) as AddonResult
    )
    const b = bridge({ status: vi.fn(async () => status('installed')), uninstall })
    const { result } = renderHook(() => useFreecadAddon(b))
    await waitFor(() => expect(result.current.phase).toBe('ready'))
    act(() => result.current.actions.uninstall())
    expect(uninstall).toHaveBeenCalledWith({ consent: true })
    await waitFor(() => expect(result.current.snapshot?.status.state).toBe('not_installed'))
  })

  it('recheck re-reads status', async () => {
    const s = vi
      .fn()
      .mockResolvedValueOnce(status('installed', true))
      .mockResolvedValueOnce(status('installed', false))
    const b = bridge({ status: s })
    const { result } = renderHook(() => useFreecadAddon(b))
    await waitFor(() => expect(result.current.snapshot?.status.restartRequired).toBe(true))
    act(() => result.current.actions.recheck())
    await waitFor(() => expect(result.current.snapshot?.status.restartRequired).toBe(false))
    expect(result.current.errorCode).toBeNull()
  })

  it('ignores a second install while one is running', async () => {
    const install = vi.fn(() => new Promise<AddonResult>(() => undefined))
    const b = bridge({ install })
    const { result } = renderHook(() => useFreecadAddon(b))
    await waitFor(() => expect(result.current.phase).toBe('ready'))
    act(() => result.current.actions.confirmInstall())
    act(() => result.current.actions.confirmInstall())
    expect(install).toHaveBeenCalledTimes(1)
  })
})
