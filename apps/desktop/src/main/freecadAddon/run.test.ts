// SOLUSDEV-331 — running `solus-companion freecad addon <action>`: argv only,
// bounded stdout, a timeout, and an AddonResult in every outcome.
import { EventEmitter } from 'node:events'
import { PassThrough } from 'node:stream'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ADDON_KILL_GRACE_MS, ADDON_MAX_STDOUT_BYTES, addonArgv, runAddonCli } from './run'

class FakeChild extends EventEmitter {
  stdout = new PassThrough()
  stderr = new PassThrough()
  pid = 55
  async finish(out: string, code: number): Promise<void> {
    this.stdout.write(out)
    this.stdout.end()
    await new Promise((r) => setImmediate(r))
    this.emit('close', code)
  }
}

const base = { command: '/app/solus-companion', args: ['-m', 'x'] }

function harness(): {
  child: FakeChild
  spawn: ReturnType<typeof vi.fn>
  kill: ReturnType<typeof vi.fn>
} {
  const child = new FakeChild()
  return { child, spawn: vi.fn(() => child), kill: vi.fn() }
}

afterEach(() => vi.useRealTimers())

describe('addonArgv', () => {
  it.each(['status', 'install', 'uninstall'] as const)('appends freecad addon %s', (a) => {
    expect(addonArgv(base, a)).toEqual({
      command: base.command,
      args: ['-m', 'x', 'freecad', 'addon', a]
    })
  })

  it('rejects an action outside the fixed set', () => {
    expect(() => addonArgv(base, '--evil' as 'status')).toThrow()
  })
})

describe('runAddonCli', () => {
  it('spawns without a shell and parses the line', async () => {
    const h = harness()
    const p = runAddonCli(
      base,
      'status',
      { A: '1' },
      { spawn: h.spawn, kill: h.kill, timeoutMs: 1000 }
    )
    await h.child.finish(
      JSON.stringify({
        ok: true,
        action: 'status',
        freecad: { found: false, version: null },
        status: { state: 'not_installed', token_present: false, restart_required: false }
      }) + '\n',
      0
    )
    await expect(p).resolves.toMatchObject({ ok: true, status: { state: 'not_installed' } })
    expect(h.spawn).toHaveBeenCalledWith(
      base.command,
      ['-m', 'x', 'freecad', 'addon', 'status'],
      expect.objectContaining({ shell: false, env: { A: '1' } })
    )
  })

  it('returns the CLI failure code (exit 1)', async () => {
    const h = harness()
    const p = runAddonCli(base, 'install', {}, { spawn: h.spawn, kill: h.kill, timeoutMs: 1000 })
    await h.child.finish(
      JSON.stringify({ ok: false, error: { code: 'freecad_not_found', message: 'x' } }) + '\n',
      1
    )
    await expect(p).resolves.toEqual({ ok: false, code: 'freecad_not_found' })
  })

  it('maps a usage error (exit 2) to internal', async () => {
    const h = harness()
    const p = runAddonCli(base, 'status', {}, { spawn: h.spawn, kill: h.kill, timeoutMs: 1000 })
    await h.child.finish('', 2)
    await expect(p).resolves.toEqual({ ok: false, code: 'internal' })
  })

  it('maps garbage stdout to internal', async () => {
    const h = harness()
    const p = runAddonCli(base, 'status', {}, { spawn: h.spawn, kill: h.kill, timeoutMs: 1000 })
    await h.child.finish('not json\n', 0)
    await expect(p).resolves.toEqual({ ok: false, code: 'internal' })
  })

  it('takes the last non-empty line', async () => {
    const h = harness()
    const p = runAddonCli(base, 'uninstall', {}, { spawn: h.spawn, kill: h.kill, timeoutMs: 1000 })
    await h.child.finish(
      '\n' + JSON.stringify({ ok: true, action: 'uninstall', removed: true }) + '\n\n',
      0
    )
    await expect(p).resolves.toMatchObject({ ok: true, removed: true })
  })

  it('kills the tree and reports timeout', async () => {
    vi.useFakeTimers()
    const h = harness()
    const p = runAddonCli(base, 'install', {}, { spawn: h.spawn, kill: h.kill, timeoutMs: 500 })
    await vi.advanceTimersByTimeAsync(500)
    expect(h.kill).toHaveBeenCalledWith(55, 'SIGTERM')
    h.child.emit('close', null)
    await expect(p).resolves.toEqual({ ok: false, code: 'timeout' })
  })

  it('escalates to SIGKILL and still settles when the child ignores SIGTERM', async () => {
    // Phase 4 finding: a hung CLI that never closed left install/uninstall wedged until restart.
    vi.useFakeTimers()
    const h = harness()
    const p = runAddonCli(base, 'install', {}, { spawn: h.spawn, kill: h.kill, timeoutMs: 500 })
    await vi.advanceTimersByTimeAsync(500)
    expect(h.kill).toHaveBeenCalledWith(55, 'SIGTERM')
    await vi.advanceTimersByTimeAsync(ADDON_KILL_GRACE_MS)
    expect(h.kill).toHaveBeenCalledWith(55, 'SIGKILL')
    await expect(p).resolves.toEqual({ ok: false, code: 'timeout' })
  })

  it('kills and reports internal when stdout overflows', async () => {
    const h = harness()
    const p = runAddonCli(base, 'status', {}, { spawn: h.spawn, kill: h.kill, timeoutMs: 1000 })
    h.child.stdout.write('a'.repeat(ADDON_MAX_STDOUT_BYTES + 1))
    await new Promise((r) => setImmediate(r))
    expect(h.kill).toHaveBeenCalledWith(55, 'SIGTERM')
    h.child.emit('close', null)
    await expect(p).resolves.toEqual({ ok: false, code: 'internal' })
  })

  it('reports unavailable when spawn throws, and when the child errors', async () => {
    const thrower = vi.fn(() => {
      throw new Error('ENOENT')
    })
    await expect(
      runAddonCli(base, 'status', {}, { spawn: thrower, kill: vi.fn(), timeoutMs: 1000 })
    ).resolves.toEqual({ ok: false, code: 'unavailable' })
    const h = harness()
    const p = runAddonCli(base, 'status', {}, { spawn: h.spawn, kill: h.kill, timeoutMs: 1000 })
    h.child.emit('error', new Error('boom'))
    await expect(p).resolves.toEqual({ ok: false, code: 'unavailable' })
  })

  it('discards stderr', async () => {
    const h = harness()
    const p = runAddonCli(base, 'uninstall', {}, { spawn: h.spawn, kill: h.kill, timeoutMs: 1000 })
    h.child.stderr.write('/Users/me/leak')
    await h.child.finish(JSON.stringify({ ok: true, action: 'uninstall', removed: true }), 0)
    expect(JSON.stringify(await p)).not.toContain('leak')
  })
})
