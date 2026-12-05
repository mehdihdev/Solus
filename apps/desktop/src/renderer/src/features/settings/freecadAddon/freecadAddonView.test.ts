// SOLUSDEV-331 — which row state the FreeCAD add-on shows (docs/wireflows/settings.md).
import { describe, expect, it } from 'vitest'
import type { AddonState } from '../../../../../main/freecadAddon/channels'
import { addonRowState, applyResult, type AddonSnapshot } from './freecadAddonView'

const snap = (
  found: boolean,
  state: AddonState,
  restartRequired = false,
  version: string | null = '1.0.2'
): AddonSnapshot => ({
  freecad: { found, version: found ? version : null },
  status: { state, restartRequired, tokenPresent: state !== 'not_installed' }
})

describe('addonRowState', () => {
  it.each([
    [snap(false, 'not_installed'), 'no_freecad'],
    [snap(true, 'not_installed'), 'not_installed'],
    [snap(true, 'installed', true), 'restart'],
    [snap(true, 'installed'), 'ready'],
    [snap(true, 'version_mismatch'), 'outdated'],
    [snap(true, 'tampered'), 'tampered'],
    [snap(false, 'installed'), 'ready'],
    [snap(false, 'tampered'), 'tampered']
  ] as const)('maps %j to %s', (s, expected) => {
    expect(addonRowState(s)).toBe(expected)
  })
})

describe('applyResult', () => {
  const before = snap(true, 'not_installed')

  it('replaces the snapshot with a status result', () => {
    const next = applyResult(before, {
      ok: true,
      action: 'status',
      freecad: { found: true, version: '1.1' },
      status: { state: 'installed', restartRequired: false, tokenPresent: true },
      removed: null
    })
    expect(next).toEqual({
      freecad: { found: true, version: '1.1' },
      status: { state: 'installed', restartRequired: false, tokenPresent: true }
    })
  })

  it('keeps the known FreeCAD info across an install result that has none', () => {
    const next = applyResult(before, {
      ok: true,
      action: 'install',
      freecad: null,
      status: { state: 'installed', restartRequired: true, tokenPresent: true },
      removed: null
    })
    expect(next?.freecad).toEqual(before.freecad)
    expect(addonRowState(next as AddonSnapshot)).toBe('restart')
  })

  it('an uninstall returns the row to not installed', () => {
    const next = applyResult(snap(true, 'installed'), {
      ok: true,
      action: 'uninstall',
      freecad: null,
      status: null,
      removed: true
    })
    expect(next && addonRowState(next)).toBe('not_installed')
  })

  it('returns null for a failure so the caller keeps its snapshot', () => {
    expect(applyResult(before, { ok: false, code: 'install_failed' })).toBeNull()
  })

  it('returns null for a status/install result with no prior FreeCAD info and none given', () => {
    expect(
      applyResult(null, {
        ok: true,
        action: 'install',
        freecad: null,
        status: { state: 'installed', restartRequired: true, tokenPresent: true },
        removed: null
      })
    ).toEqual({
      freecad: { found: true, version: null },
      status: { state: 'installed', restartRequired: true, tokenPresent: true }
    })
  })
})
