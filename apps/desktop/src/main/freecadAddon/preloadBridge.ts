// SOLUSDEV-331 — the renderer end of freecadAddon:*, exposed as
// window.solus.freecadAddon. A pure factory over an injected ipcRenderer so the
// renderer never holds raw ipcRenderer. Three fixed channels, no generic exec.
import { FREECAD_ADDON_CHANNELS, type FreecadAddonBridge } from './channels'

export interface FreecadAddonIpcRenderer {
  invoke(channel: string, ...args: unknown[]): Promise<unknown>
}

export function createFreecadAddonBridge(ipc: FreecadAddonIpcRenderer): FreecadAddonBridge {
  const c = FREECAD_ADDON_CHANNELS
  return {
    status: () => ipc.invoke(c.status) as ReturnType<FreecadAddonBridge['status']>,
    install: (request) =>
      ipc.invoke(c.install, request) as ReturnType<FreecadAddonBridge['install']>,
    uninstall: (request) =>
      ipc.invoke(c.uninstall, request) as ReturnType<FreecadAddonBridge['uninstall']>
  }
}
