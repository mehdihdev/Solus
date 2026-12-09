// SOLUSDEV-331 — the freecadAddon:* IPC handlers. Sender-gated to the app's own
// renderer; install and uninstall change the user's FreeCAD folder, so they
// require an exact `{ consent: true }` (the user's click on the consent step)
// and at most one runs at a time. The renderer never names a path or argument.
import { FREECAD_ADDON_CHANNELS, type AddonAction, type AddonResult } from './channels'
import type { CommandLine } from '../mcpRuntime/runtimeCli'

export interface FreecadIpcEvent {
  sender: unknown
}

export interface FreecadAddonIpcDeps {
  isAllowed(event: FreecadIpcEvent): boolean
  /** The companion's own command (resolveCompanionCommand); null ⇒ unavailable. */
  commandLine(): CommandLine | null
  env(): Record<string, string | undefined>
  run(
    base: CommandLine,
    action: AddonAction,
    env: Record<string, string | undefined>
  ): Promise<AddonResult>
}

export interface FreecadAddonIpc {
  status(event: FreecadIpcEvent): Promise<AddonResult>
  install(event: FreecadIpcEvent, input: unknown): Promise<AddonResult>
  uninstall(event: FreecadIpcEvent, input: unknown): Promise<AddonResult>
}

export interface FreecadIpcMainLike {
  handle(channel: string, listener: (event: FreecadIpcEvent, input: unknown) => unknown): void
}

const isConsent = (input: unknown): boolean =>
  typeof input === 'object' &&
  input !== null &&
  !Array.isArray(input) &&
  (input as Record<string, unknown>).consent === true &&
  Object.keys(input).length === 1

export function createFreecadAddonIpc(deps: FreecadAddonIpcDeps): FreecadAddonIpc {
  let mutating = false

  const gate = (event: FreecadIpcEvent): void => {
    if (!deps.isAllowed(event)) throw new Error('unauthorized sender')
  }

  const exec = async (action: AddonAction): Promise<AddonResult> => {
    const base = deps.commandLine()
    if (base === null) return { ok: false, code: 'unavailable' }
    return deps.run(base, action, deps.env())
  }

  const mutate = async (
    event: FreecadIpcEvent,
    input: unknown,
    action: 'install' | 'uninstall'
  ): Promise<AddonResult> => {
    gate(event)
    if (!isConsent(input) || mutating) return { ok: false, code: 'internal' }
    mutating = true
    try {
      return await exec(action)
    } finally {
      mutating = false
    }
  }

  return {
    status: async (event) => {
      gate(event)
      return exec('status')
    },
    install: (event, input) => mutate(event, input, 'install'),
    uninstall: (event, input) => mutate(event, input, 'uninstall')
  }
}

export function registerFreecadAddonIpc(ipcMain: FreecadIpcMainLike, ipc: FreecadAddonIpc): void {
  const c = FREECAD_ADDON_CHANNELS
  ipcMain.handle(c.status, (event) => ipc.status(event))
  ipcMain.handle(c.install, (event, input) => ipc.install(event, input))
  ipcMain.handle(c.uninstall, (event, input) => ipc.uninstall(event, input))
}
