// SOLUSDEV-331 — every string Settings › FreeCAD add-on shows
// (docs/wireflows/settings.md). Copy follows the SOL mode (ADR-016): Guide says
// in one plain sentence what the add-on is and why the restart is needed;
// Expert gives the state and the action only. Errors never show a path.
import type { SolMode } from '../../../store/settingsStore'
import type { AddonErrorCode } from '../../../../../main/freecadAddon/channels'
import type { AddonRowState } from './freecadAddonView'

export const SECTION_TITLE = 'FreeCAD add-on'
export const SET_UP_LABEL = 'Set up'
export const CONSENT_CONFIRM_LABEL = 'Install add-on'
export const RESTART_LABEL = 'Restart FreeCAD to finish.'

type ByMode = Readonly<Record<SolMode, string>>

export const STATE_COPY: Readonly<
  Record<AddonRowState | 'detecting' | 'installing' | 'removing', ByMode>
> = {
  detecting: {
    Guide: 'Looking for FreeCAD and the add-on…',
    Expert: 'Detecting…'
  },
  no_freecad: {
    Guide: "FreeCAD isn't installed.",
    Expert: "FreeCAD isn't installed."
  },
  not_installed: {
    Guide:
      "Lets SOL design parts in FreeCAD. Copies one folder into FreeCAD's Mod folder; takes effect after you restart FreeCAD.",
    Expert: 'Add-on not installed.'
  },
  installing: {
    Guide: "Copying the add-on into FreeCAD's Mod folder…",
    Expert: 'Installing…'
  },
  removing: {
    Guide: "Removing the add-on from FreeCAD's Mod folder…",
    Expert: 'Uninstalling…'
  },
  restart: {
    Guide: 'Restart FreeCAD to finish. FreeCAD only loads add-ons when it starts.',
    Expert: RESTART_LABEL
  },
  ready: {
    Guide: 'The add-on is installed. SOL can design parts in FreeCAD.',
    Expert: 'Installed.'
  },
  outdated: {
    Guide: 'The add-on is out of date. Reinstall it to update.',
    Expert: 'The add-on is out of date.'
  },
  tampered: {
    Guide: "The add-on can't authenticate with Solus. Reinstall it to fix that.",
    Expert: "The add-on can't authenticate."
  }
}

export const CONSENT_COPY: ByMode = {
  Guide:
    "Solus will copy one folder, SolusFreeCAD, into FreeCAD's Mod folder and keep a private access key in its own app-data folder. Nothing else changes. Restart FreeCAD afterwards so it loads the add-on.",
  Expert: "Copies SolusFreeCAD into FreeCAD's Mod folder. Restart FreeCAD afterwards."
}

export const LEARN_MORE =
  "An add-on is a small folder FreeCAD loads when it starts. Solus's one folder is what lets SOL talk to FreeCAD on this computer; it never leaves your machine, and Uninstall removes it."

export const UNAVAILABLE: ByMode = {
  Guide:
    "Solus couldn't reach its local helper, so it can't check FreeCAD right now. Restart Solus and try again.",
  Expert: 'Local helper unavailable.'
}

const ERRORS: Readonly<Record<AddonErrorCode, string>> = {
  freecad_not_found: "FreeCAD wasn't found. Install FreeCAD, then check again.",
  freecad_version_unknown:
    "Solus couldn't tell which FreeCAD version this is. Open FreeCAD once, then check again.",
  unsupported_platform: "FreeCAD add-ons aren't supported on this computer.",
  source_missing: 'The add-on files that ship with Solus are missing. Reinstall Solus.',
  unsafe_source:
    "The add-on files that ship with Solus didn't pass their safety check. Reinstall Solus.",
  unsafe_target: "FreeCAD's Mod folder isn't safe to write to, so nothing was changed.",
  copy_verification_failed: "The add-on copy didn't verify, so nothing was changed. Try again.",
  install_failed: "The add-on couldn't be installed. Nothing was changed. Try again.",
  uninstall_failed: "The add-on couldn't be fully removed. Quit FreeCAD, then try Uninstall again.",
  unavailable: "Solus couldn't reach its local helper. Restart Solus and try again.",
  timeout: 'That took too long and was stopped. Try again.',
  internal: 'Something went wrong. Try again in a moment.'
}

export function errorMessage(code: AddonErrorCode): string {
  return ERRORS[code]
}
