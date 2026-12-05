// SOLUSDEV-331 — pure derivation of the FreeCAD add-on row's state from what
// the companion CLI reported (docs/wireflows/settings.md "FreeCAD add-on").
import type {
  AddonResult,
  AddonStatusView,
  FreecadInfo
} from '../../../../../main/freecadAddon/channels'

export interface AddonSnapshot {
  freecad: FreecadInfo
  status: AddonStatusView
}

export type AddonRowState =
  | 'no_freecad'
  | 'not_installed'
  | 'restart'
  | 'ready'
  | 'outdated'
  | 'tampered'

export function addonRowState({ freecad, status }: AddonSnapshot): AddonRowState {
  switch (status.state) {
    case 'version_mismatch':
      return 'outdated'
    case 'tampered':
      return 'tampered'
    case 'installed':
      return status.restartRequired ? 'restart' : 'ready'
    default:
      return freecad.found ? 'not_installed' : 'no_freecad'
  }
}

const NOT_INSTALLED: AddonStatusView = {
  state: 'not_installed',
  restartRequired: false,
  tokenPresent: false
}

/** The next snapshot after a result, or null when the result is a failure.
 *  An install/uninstall result carries no FreeCAD block, so the previous one
 *  is kept (an install only ever succeeds when FreeCAD was found). */
export function applyResult(prev: AddonSnapshot | null, result: AddonResult): AddonSnapshot | null {
  if (!result.ok) return null
  const freecad = result.freecad ?? prev?.freecad ?? { found: true, version: null }
  const status = result.action === 'uninstall' ? NOT_INSTALLED : result.status
  return status === null ? null : { freecad, status }
}
