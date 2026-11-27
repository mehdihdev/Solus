// SOLUSDEV-323/326: the main window has no native title bar on macOS or Windows;
// the renderer draws the header the window controls live in — the workspace's
// 44 px title row, or onboarding's 64 px header. Each screen asks for its kind:
// on macOS main moves the traffic lights so they stay centred in that header;
// on Windows main resizes the caption-button overlay to the header's height.
// No electron import: preload reads the channels and types from here too.

export type WindowChrome = 'title' | 'onboarding'

export const WINDOW_CHROME_CHANNEL = 'window:chrome'
/** Windows: the theme's text colour for the caption-button glyphs. */
export const WINDOW_CAPTION_COLOR_CHANNEL = 'window:caption-color'

/** Height of the renderer header each chrome kind draws. */
export const HEADER_HEIGHT: Readonly<Record<WindowChrome, number>> = {
  title: 44,
  onboarding: 64
}

/** Top-left of the 12 px lights, so they centre in each header. */
export const TRAFFIC_LIGHTS: Readonly<Record<WindowChrome, { x: number; y: number }>> = {
  title: { x: 16, y: 16 },
  onboarding: { x: 20, y: 26 }
}

/** Dark theme text — the caption glyphs' colour until the renderer sends its theme. */
const DEFAULT_CAPTION_COLOR = '#E6E9EE'
/** Transparent: the renderer's header shows through behind the caption buttons. */
const CAPTION_BACKGROUND = '#00000000'
const HEX_COLOR = /^#[0-9a-fA-F]{6}$/

export function isWindowChrome(value: unknown): value is WindowChrome {
  return value === 'title' || value === 'onboarding'
}

interface TitleBarOverlay {
  color?: string
  symbolColor?: string
  height?: number
}

export interface TitleBarOptions {
  titleBarStyle?: 'hidden' | 'hiddenInset'
  trafficLightPosition?: { x: number; y: number }
  titleBarOverlay?: TitleBarOverlay
}

/** BrowserWindow options that hand the title bar to the renderer, per platform. */
export function titleBarOptions(platform: string): TitleBarOptions {
  if (platform === 'darwin') {
    return { titleBarStyle: 'hiddenInset', trafficLightPosition: TRAFFIC_LIGHTS.title }
  }
  if (platform === 'win32') {
    const titleBarOverlay: TitleBarOverlay = {
      color: CAPTION_BACKGROUND,
      symbolColor: DEFAULT_CAPTION_COLOR,
      height: HEADER_HEIGHT.title
    }
    return { titleBarStyle: 'hidden', titleBarOverlay }
  }
  return {}
}

interface ChromeWindow {
  setWindowButtonPosition(position: { x: number; y: number } | null): void
  setTitleBarOverlay(options: TitleBarOverlay): void
}

/** Fit the window controls to `kind`'s header. Anything unrecognised is ignored. */
export function applyWindowChrome(
  win: ChromeWindow | null,
  kind: unknown,
  platform: string
): boolean {
  if (!win || !isWindowChrome(kind)) return false
  if (platform === 'darwin') {
    win.setWindowButtonPosition(TRAFFIC_LIGHTS[kind])
    return true
  }
  if (platform === 'win32') {
    win.setTitleBarOverlay({ height: HEADER_HEIGHT[kind] })
    return true
  }
  return false
}

/** Windows: recolour the caption glyphs to the theme. Only `#RRGGBB` is accepted. */
export function applyCaptionColor(
  win: ChromeWindow | null,
  color: unknown,
  platform: string
): boolean {
  if (platform !== 'win32' || !win || typeof color !== 'string' || !HEX_COLOR.test(color)) {
    return false
  }
  win.setTitleBarOverlay({ color: CAPTION_BACKGROUND, symbolColor: color })
  return true
}
