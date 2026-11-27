// SOLUSDEV-235/326 — room each renderer header leaves for the native window
// controls: macOS traffic lights on the left, Windows caption buttons on the right.
import type { WindowControlsInset } from '../../lib/desktopBridge'

/** Room for the macOS traffic lights (x 16 + three 12px lights with 8px gaps). */
export const MAC_TRAFFIC_LIGHT_INSET = 84
/** Room for the Windows caption buttons (three 46px buttons) plus a gap. */
export const WIN_CAPTION_INSET = 152

/** Header padding that clears the native window controls on each side. */
export function controlsPadding(
  inset: WindowControlsInset,
  plain: number
): { paddingLeft: number; paddingRight: number } {
  return {
    paddingLeft: inset === 'mac' ? MAC_TRAFFIC_LIGHT_INSET : plain,
    paddingRight: inset === 'win' ? WIN_CAPTION_INSET : plain
  }
}
