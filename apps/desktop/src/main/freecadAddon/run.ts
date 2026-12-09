// SOLUSDEV-331 — runs `solus-companion freecad addon <action>` from desktop main.
// The command is the companion's own (resolveCompanionCommand) with a fixed
// subcommand appended as argv: never a shell, never a renderer-supplied string.
// Stdout is size-bounded and validated; stderr is drained and discarded (it may
// carry paths). Every run settles exactly once with an AddonResult.
import type { SpawnOptions } from 'node:child_process'
import type { Readable } from 'node:stream'
import type { AddonAction, AddonErrorCode, AddonResult } from './channels'
import { parseAddonLine } from './protocol'
import type { CommandLine } from '../mcpRuntime/runtimeCli'

/** One short JSON line; anything bigger is not our CLI. */
export const ADDON_MAX_STDOUT_BYTES = 16 * 1024
/** How long a stopped CLI gets to exit on SIGTERM before SIGKILL; the run settles either way. */
export const ADDON_KILL_GRACE_MS = 3000
const ACTIONS: readonly AddonAction[] = ['status', 'install', 'uninstall']

export interface AddonChild {
  readonly pid?: number
  readonly stdout: Readable | null
  readonly stderr: Readable | null
  on(event: 'close', listener: (code: number | null) => void): unknown
  on(event: 'error', listener: (error: Error) => void): unknown
}

export interface AddonRunDeps {
  spawn: (command: string, args: string[], options: SpawnOptions) => AddonChild
  kill: (pid: number, signal: 'SIGTERM' | 'SIGKILL') => void
  timeoutMs: number
}

export function addonArgv(base: CommandLine, action: AddonAction): CommandLine {
  if (!ACTIONS.includes(action)) throw new Error('invalid add-on action')
  return { command: base.command, args: [...base.args, 'freecad', 'addon', action] }
}

const fail = (code: AddonErrorCode): AddonResult => ({ ok: false, code })

function lastLine(text: string): string {
  const lines = text.split('\n').filter((l) => l.trim() !== '')
  return lines[lines.length - 1] ?? ''
}

export function runAddonCli(
  base: CommandLine,
  action: AddonAction,
  env: Record<string, string | undefined>,
  deps: AddonRunDeps
): Promise<AddonResult> {
  const line = addonArgv(base, action)
  return new Promise<AddonResult>((resolve) => {
    let child: AddonChild
    try {
      child = deps.spawn(line.command, line.args, {
        shell: false,
        stdio: ['ignore', 'pipe', 'pipe'],
        env,
        windowsHide: true,
        detached: process.platform !== 'win32'
      })
    } catch {
      resolve(fail('unavailable'))
      return
    }
    const chunks: Buffer[] = []
    let bytes = 0
    let stopReason: AddonErrorCode | null = null
    let settled = false
    let grace: ReturnType<typeof setTimeout> | undefined
    const stop = (reason: AddonErrorCode): void => {
      const pid = child.pid
      if (stopReason !== null || pid === undefined) return
      stopReason = reason
      deps.kill(pid, 'SIGTERM')
      grace = setTimeout(() => {
        deps.kill(pid, 'SIGKILL')
        settle(fail(reason))
      }, ADDON_KILL_GRACE_MS)
    }
    const timer = setTimeout(() => stop('timeout'), deps.timeoutMs)
    child.stdout?.on('data', (chunk: Buffer) => {
      bytes += chunk.length
      if (bytes > ADDON_MAX_STDOUT_BYTES) return stop('internal')
      chunks.push(chunk)
    })
    child.stderr?.on('data', () => undefined)
    const settle = (result: AddonResult): void => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      clearTimeout(grace)
      resolve(result)
    }
    child.on('error', () => settle(fail('unavailable')))
    child.on('close', () => {
      if (stopReason !== null) return settle(fail(stopReason))
      const parsed = parseAddonLine(lastLine(Buffer.concat(chunks).toString('utf8')), action)
      settle(parsed ?? fail('internal'))
    })
  })
}
