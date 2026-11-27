// Typed access to the Electron preload bridge (window.solus). Returns null when
// the app isn't running under Electron (e.g. the static browser preview), so
// callers can degrade gracefully instead of crashing.
import type { OAuthBridge } from '../features/auth/githubOAuth'
import type { ExtensionsBridge } from '../../../preload/index'
import type { SolBridge } from '../../../preload/solBridge'
import type { DiagnosticsBridge } from '../../../preload/diagnosticsBridge'
import type { EngineeringPreferences } from '@solus/shared-types'

export type { DiagnosticsBridge, ExtensionsBridge, SolBridge }

/** Preload's `solus.bridge` namespace: relays the Supabase access token to the
 *  local companion (SOLUSDEV-154 / BRG-04). Null token means signout. */
export interface CompanionBridge {
  setToken: (token: string | null) => Promise<void>
  /** The project the companion serves. Its bridge URL is project-scoped, so it
   *  stays idle until this is set and respawns when it changes. */
  setProject: (projectId: string | null) => Promise<void>
}

/** Machine-local folder bridge (SOLUSDEV-164): pick a directory, clone a repo,
 *  reveal a linked folder, or open it in VSCode. Only present under the
 *  Electron desktop app.
 *  SOLUSDEV-166 (ADR-034) adds the ~/.solus registry surface: `link`/`unlink`
 *  write the durable machine copy the companion's workspace derives from, and
 *  `links` reads it back for cache hydration. */
export interface FolderBridge {
  pick: () => Promise<string | null>
  reveal: (path: string) => Promise<{ ok: boolean }>
  openInVscode: (path: string) => Promise<{ ok: boolean }>
  clone: (input: {
    repoUrl: string
    parentDir: string
  }) => Promise<{ path?: string; error?: string }>
  link: (projectId: string, link: { path: string; repoUrl?: string }) => Promise<{ ok: boolean }>
  unlink: (projectId: string) => Promise<{ ok: boolean }>
  links: () => Promise<Record<string, { path: string; repoUrl?: string; lastOpenedAt?: string }>>
  /** This machine's identity for local-folder sources (SOLUSDEV-249): the
   *  companion's instance id and the hostname. Null when the id file can be
   *  neither read nor created. */
  machine: () => Promise<{ id: string; name: string } | null>
}

/** Hosted MCP add-ons (SOLUSDEV-168): open a vendor's App Store page in the
 *  system browser. The main process re-validates the URL against its own host
 *  allowlist, so a compromised renderer cannot use this to open anything. */
export interface HostedBridge {
  openStore: (url: string) => Promise<{ ok: boolean }>
}

/** The user's engineering preferences file, ~/.solus/preferences.json
 *  (SOLUSDEV-244 / ADR-034 amendment 2026-09-06). `readOnly` means a newer app
 *  wrote the file: it is shown but never overwritten by this one. Null outside
 *  Electron — Home then shows the editor as unavailable. */
export interface PreferencesBridge {
  read: () => Promise<{ preferences: EngineeringPreferences; readOnly: boolean } | null>
  write: (document: EngineeringPreferences) => Promise<{ ok: boolean }>
}

interface SolusWindow {
  solus?: {
    oauth?: OAuthBridge
    preferences?: PreferencesBridge
    bridge?: CompanionBridge
    folder?: FolderBridge
    /** `process.platform` of the host, so the renderer can inset for native window controls. */
    platform?: string
    /** SOLUSDEV-323: centre the macOS lights in the current screen's header. */
    setWindowChrome?: (kind: 'title' | 'onboarding') => void
    /** SOLUSDEV-326: the Windows caption glyphs' colour (`#RRGGBB`). */
    setCaptionColor?: (color: string) => void
    /** SOLUSDEV-323: compact starter ↔ full window; resolves once the resize settles. */
    setWindowSize?: (request: DesktopWindowSizeRequest) => Promise<boolean>
    extensions?: ExtensionsBridge
    hosted?: HostedBridge
    sol?: SolBridge
    diagnostics?: DiagnosticsBridge
    app?: AppInfoBridge
  }
}

/** The running app's identity (SOLUSDEV-318: Settings › About). */
export interface AppInfoBridge {
  version: () => Promise<string | null>
}

/** Null outside Electron (the browser preview has no app version to show). */
export function getDesktopAppInfoBridge(): AppInfoBridge | null {
  return (window as unknown as SolusWindow).solus?.app ?? null
}

export function getDesktopOAuthBridge(): OAuthBridge | null {
  const w = window as unknown as SolusWindow
  return w.solus?.oauth ?? null
}

export function getDesktopCompanionBridge(): CompanionBridge | null {
  const w = window as unknown as SolusWindow
  return w.solus?.bridge ?? null
}

export function getDesktopFolderBridge(): FolderBridge | null {
  const w = window as unknown as SolusWindow
  return w.solus?.folder ?? null
}

/** Extensions runtime (SOLUSDEV-235 / ADR-035): bundle cache, developer mode,
 *  window host, network proxy. Null outside Electron — the Store degrades to
 *  browse-only. */
export function getDesktopExtensionsBridge(): ExtensionsBridge | null {
  const w = window as unknown as SolusWindow
  return w.solus?.extensions ?? null
}

/** Host platform under Electron ('darwin', 'win32', 'linux'); null in a plain browser. */
export function getDesktopPlatform(): string | null {
  return (window as SolusWindow).solus?.platform ?? null
}

/** SOLUSDEV-323: the main window's size per screen (main owns the bounds). */
export type DesktopWindowSize = 'starter' | 'auth' | 'full'

export interface DesktopWindowSizeRequest {
  size: DesktopWindowSize
  animate?: boolean
  background?: string
}

/** Ask main to resize the main window; resolves once it settles (at once outside Electron). */
export async function setDesktopWindowSize(request: DesktopWindowSizeRequest): Promise<void> {
  await (window as SolusWindow).solus?.setWindowSize?.(request)
}

/** Ask main to fit the window controls to this screen's header; no-op outside Electron. */
export function setDesktopWindowChrome(kind: 'title' | 'onboarding'): void {
  ;(window as SolusWindow).solus?.setWindowChrome?.(kind)
}

/** Recolour the Windows caption buttons to the theme; no-op elsewhere. */
export function setDesktopCaptionColor(color: string): void {
  ;(window as SolusWindow).solus?.setCaptionColor?.(color)
}

/** Which native window controls the renderer's header must leave room for. */
export type WindowControlsInset = 'mac' | 'win' | 'none'

export function getWindowControlsInset(): WindowControlsInset {
  const platform = getDesktopPlatform()
  if (platform === 'darwin') return 'mac'
  if (platform === 'win32') return 'win'
  return 'none'
}

export function getDesktopHostedBridge(): HostedBridge | null {
  const w = window as unknown as SolusWindow
  return w.solus?.hosted ?? null
}

export function getDesktopPreferencesBridge(): PreferencesBridge | null {
  const w = window as unknown as SolusWindow
  return w.solus?.preferences ?? null
}

/** The SOL window surface (SOLUSDEV-252 S3): action mode, sees-your-screen,
 *  always-on-top, open, and the state/region pushes. Null outside Electron. */
export function getDesktopSolBridge(): SolBridge | null {
  return (window as unknown as SolusWindow).solus?.sol ?? null
}

/** Error reporting to main (SOLUSDEV-311): validated, scrubbed and logged
 *  there, then sent to Sentry when configured. Null outside Electron. */
export function getDesktopDiagnosticsBridge(): DiagnosticsBridge | null {
  return (window as unknown as SolusWindow).solus?.diagnostics ?? null
}
