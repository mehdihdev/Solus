// SOLUSDEV-331 — binds the freecadAddon:* handlers to Electron and node. Glue
// only: every decision is in ipc.ts / run.ts / protocol.ts, tested there. Finds
// the companion exactly as the mcpRuntime wiring does (resolveCompanionCommand,
// runtimeCliEnv, killTree).
import { app, type IpcMainInvokeEvent } from 'electron'
import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { killTree, resolveCompanionCommand } from '../companion'
import { findIntegrationsRoot, runtimeCliEnv } from '../companionEnv'
import { createFreecadAddonIpc, registerFreecadAddonIpc, type FreecadIpcMainLike } from './ipc'
import { runAddonCli } from './run'

/** Copying a small folder; generous for a slow disk, bounded for a hung child. */
const ADDON_TIMEOUT_MS = 60_000

export interface FreecadAddonWiring {
  ipcMain: FreecadIpcMainLike
  isAllowed: (event: IpcMainInvokeEvent) => boolean
}

export function registerFreecadAddon(wiring: FreecadAddonWiring): void {
  const ipc = createFreecadAddonIpc({
    isAllowed: (event) => wiring.isAllowed(event as unknown as IpcMainInvokeEvent),
    commandLine: () =>
      resolveCompanionCommand({
        isPackaged: app.isPackaged,
        resourcesPath: process.resourcesPath,
        platform: process.platform,
        env: process.env
      }),
    env: () =>
      runtimeCliEnv(
        process.env,
        app.isPackaged,
        app.isPackaged ? null : findIntegrationsRoot(app.getAppPath(), existsSync)
      ),
    run: (base, action, env) =>
      runAddonCli(base, action, env, {
        spawn: (command, args, options) => spawn(command, args, options),
        kill: killTree,
        timeoutMs: ADDON_TIMEOUT_MS
      })
  })
  registerFreecadAddonIpc(wiring.ipcMain, ipc)
}
