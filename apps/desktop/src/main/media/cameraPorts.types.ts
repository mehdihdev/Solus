// SOLUSDEV-330 P5C: the shapes of `bench:cameras:here`, shared by the main
// process and the preload. No Node import: the preload bundles this file.

export const CAMERAS_HERE_CHANNEL = 'bench:cameras:here'

/** What the renderer sends: bindings it already holds (`PartView.device_keys`), and `fresh` to
 *  skip the 500 ms reuse (Look again, a device change). */
export interface CamerasHereAsk {
  bindings: readonly string[]
  fresh?: true
}

export interface CameraHere {
  /** `<name> (<vid>:<pid>)`, the label Chromium gives this USB camera on Linux; null when the
   *  name is empty or the vendor or product id cannot be read. */
  label: string | null
  /** The USB port path, e.g. `3-2.1` (matches CP_PORT). */
  port: string
  /** Indexes into the asked bindings that this camera answers (1.3), ascending, never empty. */
  claims: number[]
  /** How many cameras present (claimed or not, this one included) carry this label, compared
   *  with every whitespace run as one space; a count only, never what the others are. When the
   *  read stopped at a bound (64 nodes, 16 cameras), at least 2: a twin may be uncounted. */
  sameLabel: number
}

export type CamerasHereAnswer =
  | { ok: true; cameras: CameraHere[]; unclaimed: number } // cameras: only those with a claim
  | { ok: false; reason: 'unsupported' | 'refused' | 'unreadable' }
