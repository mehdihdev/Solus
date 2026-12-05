// SOLUSDEV-331 — the FreeCAD add-on CLI's one JSON line, validated at the boundary.
import { describe, expect, it } from 'vitest'
import { parseAddonLine } from './protocol'

const line = (o: unknown): string => JSON.stringify(o)

describe('parseAddonLine', () => {
  it('maps a status line to the renderer view', () => {
    const r = parseAddonLine(
      line({
        ok: true,
        action: 'status',
        freecad: { found: true, version: '1.0.2' },
        status: { state: 'installed', token_present: true, restart_required: false, detail: null }
      }),
      'status'
    )
    expect(r).toEqual({
      ok: true,
      action: 'status',
      freecad: { found: true, version: '1.0.2' },
      status: { state: 'installed', restartRequired: false, tokenPresent: true },
      removed: null
    })
  })

  it('accepts an install line without a freecad block and keeps restart_required', () => {
    const r = parseAddonLine(
      line({
        ok: true,
        action: 'install',
        status: { state: 'installed', token_present: true, restart_required: true }
      }),
      'install'
    )
    expect(r).toMatchObject({ ok: true, freecad: null, status: { restartRequired: true } })
  })

  it('accepts an uninstall line', () => {
    expect(
      parseAddonLine(line({ ok: true, action: 'uninstall', removed: false }), 'uninstall')
    ).toEqual({ ok: true, action: 'uninstall', freecad: null, status: null, removed: false })
  })

  it('never forwards the free-text message or detail', () => {
    const r = parseAddonLine(
      line({ ok: false, error: { code: 'install_failed', message: '/Users/x/secret path' } }),
      'install'
    )
    expect(r).toEqual({ ok: false, code: 'install_failed' })
    expect(JSON.stringify(r)).not.toContain('secret')
  })

  it('maps an unknown error code to internal', () => {
    expect(parseAddonLine(line({ ok: false, error: { code: 'weird' } }), 'status')).toEqual({
      ok: false,
      code: 'internal'
    })
  })

  it.each([
    ['not json', 'nope'],
    ['an array', '[]'],
    ['null', 'null'],
    [
      'wrong action',
      line({
        ok: true,
        action: 'install',
        status: { state: 'installed', token_present: true, restart_required: false }
      })
    ],
    [
      'unknown state',
      line({
        ok: true,
        action: 'status',
        status: { state: 'bogus', token_present: true, restart_required: false }
      })
    ],
    [
      'bad types',
      line({
        ok: true,
        action: 'status',
        status: { state: 'installed', token_present: 'yes', restart_required: false }
      })
    ],
    ['status without status block', line({ ok: true, action: 'status' })],
    [
      'bad freecad block',
      line({
        ok: true,
        action: 'status',
        freecad: { found: 'y' },
        status: { state: 'installed', token_present: true, restart_required: false }
      })
    ],
    ['uninstall without removed', line({ ok: true, action: 'uninstall' })],
    ['failure without error', line({ ok: false })]
  ])('rejects %s', (_n, raw) => {
    expect(parseAddonLine(raw, action(_n))).toBeNull()
  })
})

function action(name: string): 'status' | 'install' | 'uninstall' {
  if (name === 'wrong action') return 'status'
  if (name === 'uninstall without removed') return 'uninstall'
  return 'status'
}
