// SOLUSDEV-331 — validates the add-on CLI's single stdout JSON line
// (packages/companion/.../cli.py) into the renderer-safe AddonResult. Free text
// (`message`, `detail`) is dropped on purpose: it may carry paths.
import {
  ADDON_ERROR_CODES,
  ADDON_STATES,
  type AddonAction,
  type AddonErrorCode,
  type AddonResult,
  type AddonState,
  type AddonStatusView,
  type FreecadInfo
} from './channels'

const VERSION_MAX_CHARS = 32

const isRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v)

function parseStatus(v: unknown): AddonStatusView | null {
  if (!isRecord(v)) return null
  const { state, token_present: token, restart_required: restart } = v
  if (!(ADDON_STATES as readonly unknown[]).includes(state)) return null
  if (typeof token !== 'boolean' || typeof restart !== 'boolean') return null
  return { state: state as AddonState, restartRequired: restart, tokenPresent: token }
}

function parseFreecad(v: unknown): FreecadInfo | null {
  if (!isRecord(v) || typeof v.found !== 'boolean') return null
  const { version } = v
  if (version === null) return { found: v.found, version: null }
  if (typeof version !== 'string' || version.length > VERSION_MAX_CHARS) return null
  return { found: v.found, version }
}

function parseFailure(v: Record<string, unknown>): AddonResult | null {
  if (!isRecord(v.error) || typeof v.error.code !== 'string') return null
  const known = (ADDON_ERROR_CODES as readonly string[]).includes(v.error.code)
  return { ok: false, code: known ? (v.error.code as AddonErrorCode) : 'internal' }
}

function parseSuccess(v: Record<string, unknown>, action: AddonAction): AddonResult | null {
  if (v.action !== action) return null
  const freecad = v.freecad === undefined ? null : parseFreecad(v.freecad)
  if (v.freecad !== undefined && freecad === null) return null
  if (action === 'uninstall') {
    if (typeof v.removed !== 'boolean') return null
    return { ok: true, action, freecad, status: null, removed: v.removed }
  }
  const status = parseStatus(v.status)
  if (status === null) return null
  return { ok: true, action, freecad, status, removed: null }
}

/** The result for one CLI line, or null when it is not a valid line for `action`. */
export function parseAddonLine(raw: string, action: AddonAction): AddonResult | null {
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return null
  }
  if (!isRecord(parsed)) return null
  if (parsed.ok === true) return parseSuccess(parsed, action)
  return parsed.ok === false ? parseFailure(parsed) : null
}
