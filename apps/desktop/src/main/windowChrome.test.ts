// SOLUSDEV-323/326: the main window's controls sit in the renderer's header —
// the workspace's 44 px title row, onboarding's 64 px header. macOS moves the
// traffic lights; Windows resizes and recolours the caption-button overlay.
import { describe, expect, it, vi, type Mock } from 'vitest'
import {
  HEADER_HEIGHT,
  TRAFFIC_LIGHTS,
  applyCaptionColor,
  applyWindowChrome,
  isWindowChrome,
  titleBarOptions
} from './windowChrome'

const fakeWindow = (): { setWindowButtonPosition: Mock; setTitleBarOverlay: Mock } => ({
  setWindowButtonPosition: vi.fn(),
  setTitleBarOverlay: vi.fn()
})

describe('isWindowChrome', () => {
  it('accepts exactly the two chrome kinds', () => {
    expect(isWindowChrome('title')).toBe(true)
    expect(isWindowChrome('onboarding')).toBe(true)
    expect(isWindowChrome('kiosk')).toBe(false)
    expect(isWindowChrome({ x: 0, y: 0 })).toBe(false)
    expect(isWindowChrome(undefined)).toBe(false)
  })
})

describe('TRAFFIC_LIGHTS', () => {
  it('centres the 12 px lights in each header (44 px title row, 64 px onboarding header)', () => {
    expect(TRAFFIC_LIGHTS.title.y + 6).toBe(HEADER_HEIGHT.title / 2)
    expect(TRAFFIC_LIGHTS.onboarding.y + 6).toBe(HEADER_HEIGHT.onboarding / 2)
  })
})

describe('titleBarOptions', () => {
  it('insets the traffic lights on macOS', () => {
    expect(titleBarOptions('darwin')).toEqual({
      titleBarStyle: 'hiddenInset',
      trafficLightPosition: TRAFFIC_LIGHTS.title
    })
  })

  it('hides the Windows title bar and overlays transparent caption buttons on the title row', () => {
    expect(titleBarOptions('win32')).toEqual({
      titleBarStyle: 'hidden',
      titleBarOverlay: { color: '#00000000', symbolColor: '#E6E9EE', height: 44 }
    })
  })

  it('keeps the native frame elsewhere', () => {
    expect(titleBarOptions('linux')).toEqual({})
  })
})

describe('applyWindowChrome', () => {
  it('moves the lights on macOS', () => {
    const win = fakeWindow()
    expect(applyWindowChrome(win, 'onboarding', 'darwin')).toBe(true)
    expect(win.setWindowButtonPosition).toHaveBeenCalledWith(TRAFFIC_LIGHTS.onboarding)
    expect(win.setTitleBarOverlay).not.toHaveBeenCalled()
  })

  it('fits the caption overlay to the header height on Windows', () => {
    const win = fakeWindow()
    expect(applyWindowChrome(win, 'onboarding', 'win32')).toBe(true)
    expect(win.setTitleBarOverlay).toHaveBeenCalledWith({ height: 64 })
    expect(applyWindowChrome(win, 'title', 'win32')).toBe(true)
    expect(win.setTitleBarOverlay).toHaveBeenLastCalledWith({ height: 44 })
    expect(win.setWindowButtonPosition).not.toHaveBeenCalled()
  })

  it('does nothing on Linux, for an unknown kind, or with no window', () => {
    const win = fakeWindow()
    expect(applyWindowChrome(win, 'onboarding', 'linux')).toBe(false)
    expect(applyWindowChrome(win, 'kiosk', 'darwin')).toBe(false)
    expect(applyWindowChrome(win, 'kiosk', 'win32')).toBe(false)
    expect(applyWindowChrome(null, 'title', 'darwin')).toBe(false)
    expect(win.setWindowButtonPosition).not.toHaveBeenCalled()
    expect(win.setTitleBarOverlay).not.toHaveBeenCalled()
  })
})

describe('applyCaptionColor', () => {
  it('recolours the caption glyphs on Windows, keeping the overlay transparent', () => {
    const win = fakeWindow()
    expect(applyCaptionColor(win, '#1A1E26', 'win32')).toBe(true)
    expect(win.setTitleBarOverlay).toHaveBeenCalledWith({
      color: '#00000000',
      symbolColor: '#1A1E26'
    })
  })

  it('rejects anything but #RRGGBB, other platforms, and a missing window', () => {
    const win = fakeWindow()
    for (const bad of ['red', '#fff', 'url(x)', '#1A1E26; x', 42, null]) {
      expect(applyCaptionColor(win, bad, 'win32')).toBe(false)
    }
    expect(applyCaptionColor(win, '#1A1E26', 'darwin')).toBe(false)
    expect(applyCaptionColor(null, '#1A1E26', 'win32')).toBe(false)
    expect(win.setTitleBarOverlay).not.toHaveBeenCalled()
  })
})
