// SOLUSDEV-331 — desktop IPC for the FreeCAD add-on (docs/wireflows/settings.md
// "FreeCAD add-on", docs/architecture/freecad-live-design.md §2). A fixed set of
// three channels; shapes shared by main, preload and the renderer, with no
// runtime dependencies. Nothing here carries a path or raw CLI text.

export const FREECAD_ADDON_CHANNELS = {
  status: 'freecadAddon:status',
  install: 'freecadAddon:install',
  uninstall: 'freecadAddon:uninstall'
} as const

export const ADDON_STATES = ['not_installed', 'installed', 'version_mismatch', 'tampered'] as const
export type AddonState = (typeof ADDON_STATES)[number]

/** The CLI's own stable codes (cli.py / freecad_addon.py) plus three raised by main. */
export const ADDON_ERROR_CODES = [
  'freecad_not_found',
  'freecad_version_unknown',
  'unsupported_platform',
  'source_missing',
  'unsafe_source',
  'unsafe_target',
  'copy_verification_failed',
  'install_failed',
  'uninstall_failed',
  'unavailable',
  'timeout',
  'internal'
] as const
export type AddonErrorCode = (typeof ADDON_ERROR_CODES)[number]

export interface FreecadInfo {
  found: boolean
  version: string | null
}

export interface AddonStatusView {
  state: AddonState
  restartRequired: boolean
  tokenPresent: boolean
}

export type AddonAction = 'status' | 'install' | 'uninstall'

/** `freecad` is null when the CLI did not report it (install, uninstall). */
export type AddonResult =
  | {
      ok: true
      action: AddonAction
      freecad: FreecadInfo | null
      status: AddonStatusView | null
      removed: boolean | null
    }
  | { ok: false; code: AddonErrorCode }

export interface FreecadAddonBridge {
  status(): Promise<AddonResult>
  /** Consent is the user's click on the consent step; main requires it. */
  install(request: { consent: true }): Promise<AddonResult>
  uninstall(request: { consent: true }): Promise<AddonResult>
}
