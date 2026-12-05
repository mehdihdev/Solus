// SOLUSDEV-331 — Settings › FreeCAD add-on, driven through a fake
// window.solus.freecadAddon bridge: every state in the wireflow.
import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { AddonResult, FreecadAddonBridge } from '../../../../../main/freecadAddon/channels'
import { useSettingsStore } from '../../../store/settingsStore'
import { FreecadAddonSection } from './FreecadAddonSection'
import { useFreecadAddon } from './useFreecadAddon'

const st = (
  state: 'not_installed' | 'installed' | 'version_mismatch' | 'tampered',
  opts: { restart?: boolean; found?: boolean } = {}
): AddonResult => ({
  ok: true,
  action: 'status',
  freecad: { found: opts.found ?? true, version: opts.found === false ? null : '26.3' },
  status: {
    state,
    restartRequired: opts.restart ?? false,
    tokenPresent: state !== 'not_installed'
  },
  removed: null
})

function Host({ bridge }: { bridge: FreecadAddonBridge | null }): React.JSX.Element {
  return <FreecadAddonSection addon={useFreecadAddon(bridge)} />
}

function fake(first: AddonResult, over: Partial<FreecadAddonBridge> = {}): FreecadAddonBridge {
  return {
    status: vi.fn(async () => first),
    install: vi.fn(
      async (): Promise<AddonResult> => ({
        ok: true,
        action: 'install',
        freecad: null,
        status: { state: 'installed', restartRequired: true, tokenPresent: true },
        removed: null
      })
    ),
    uninstall: vi.fn(
      async (): Promise<AddonResult> => ({
        ok: true,
        action: 'uninstall',
        freecad: null,
        status: null,
        removed: true
      })
    ),
    ...over
  }
}

async function mount(
  bridge: FreecadAddonBridge,
  mode: 'Guide' | 'Expert' = 'Guide'
): Promise<void> {
  useSettingsStore.setState({ solMode: mode })
  render(<Host bridge={bridge} />)
  await waitFor(() => expect(screen.queryByTestId('freecad-detecting')).toBeNull())
}

beforeEach(() => useSettingsStore.setState({ solMode: 'Guide' }))

describe('FreecadAddonSection', () => {
  it('shows the detecting skeleton first', () => {
    render(
      <Host bridge={{ ...fake(st('installed')), status: () => new Promise(() => undefined) }} />
    )
    expect(screen.getByTestId('freecad-detecting')).toBeInTheDocument()
  })

  it('FreeCAD not found: message, no action', async () => {
    await mount(fake(st('not_installed', { found: false })))
    expect(screen.getByText("FreeCAD isn't installed.")).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Set up' })).toBeNull()
  })

  it('not installed: Set up opens a consent step naming the folder and restart; Cancel installs nothing', async () => {
    const bridge = fake(st('not_installed'))
    await mount(bridge)
    expect(screen.getByText(/Lets SOL design parts in FreeCAD/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Set up' }))
    expect(screen.getByTestId('freecad-consent')).toHaveTextContent(/SolusFreeCAD/)
    expect(screen.getByTestId('freecad-consent')).toHaveTextContent(/Restart FreeCAD/)
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(bridge.install).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Set up' })).toBeInTheDocument()
  })

  it('confirming installs with consent and lands on Restart FreeCAD to finish', async () => {
    const bridge = fake(st('not_installed'))
    await mount(bridge)
    await userEvent.click(screen.getByRole('button', { name: 'Set up' }))
    await userEvent.click(screen.getByRole('button', { name: 'Install add-on' }))
    expect(bridge.install).toHaveBeenCalledWith({ consent: true })
    expect(await screen.findByText(/Restart FreeCAD to finish/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Recheck' })).toBeInTheDocument()
  })

  it('shows progress while installing', async () => {
    let finish: (r: AddonResult) => void = () => undefined
    const bridge = fake(st('not_installed'), {
      install: vi.fn(() => new Promise<AddonResult>((r) => (finish = r)))
    })
    await mount(bridge)
    await userEvent.click(screen.getByRole('button', { name: 'Set up' }))
    await userEvent.click(screen.getByRole('button', { name: 'Install add-on' }))
    expect(screen.getByText(/Copying the add-on/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Set up' })).toBeNull()
    await act(async () => finish({ ok: false, code: 'install_failed' }))
  })

  it('Recheck re-reads status and reaches Ready', async () => {
    const status = vi
      .fn()
      .mockResolvedValueOnce(st('installed', { restart: true }))
      .mockResolvedValueOnce(st('installed'))
    await mount(fake(st('installed'), { status }))
    await userEvent.click(screen.getByRole('button', { name: 'Recheck' }))
    expect(await screen.findByText(/The add-on is installed/)).toBeInTheDocument()
  })

  it('ready: Uninstall and Reinstall; uninstall returns to Set up', async () => {
    const bridge = fake(st('installed'))
    await mount(bridge)
    expect(screen.getByRole('button', { name: 'Reinstall' })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Uninstall' }))
    expect(bridge.uninstall).toHaveBeenCalledWith({ consent: true })
    expect(await screen.findByRole('button', { name: 'Set up' })).toBeInTheDocument()
  })

  it.each([
    ['version_mismatch', /out of date/],
    ['tampered', /can't authenticate/]
  ] as const)('needs repair (%s): Reinstall goes through consent', async (state, text) => {
    const bridge = fake(st(state))
    await mount(bridge)
    expect(screen.getByText(text)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Reinstall' }))
    expect(bridge.install).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: 'Install add-on' }))
    expect(bridge.install).toHaveBeenCalledWith({ consent: true })
  })

  it('maps an install error code to friendly copy without a path', async () => {
    const bridge = fake(st('not_installed'), {
      install: vi.fn(async (): Promise<AddonResult> => ({ ok: false, code: 'unsafe_target' }))
    })
    await mount(bridge)
    await userEvent.click(screen.getByRole('button', { name: 'Set up' }))
    await userEvent.click(screen.getByRole('button', { name: 'Install add-on' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/isn't safe to write to/)
  })

  it('an unreachable helper shows a message and Check again', async () => {
    const bridge = fake(st('installed'), {
      status: vi.fn(async (): Promise<AddonResult> => ({ ok: false, code: 'unavailable' }))
    })
    await mount(bridge)
    expect(screen.getByRole('alert')).toHaveTextContent(/local helper/)
    expect(screen.getByRole('button', { name: 'Check again' })).toBeInTheDocument()
  })

  it('Expert mode is terse and has no Learn more; Guide has it', async () => {
    await mount(fake(st('installed')), 'Expert')
    expect(screen.getByText('Installed.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Learn more' })).toBeNull()
  })

  it('Guide Learn more expands in place', async () => {
    await mount(fake(st('installed')))
    await userEvent.click(screen.getByRole('button', { name: 'Learn more' }))
    expect(screen.getByText(/small folder FreeCAD loads/)).toBeInTheDocument()
  })
})
