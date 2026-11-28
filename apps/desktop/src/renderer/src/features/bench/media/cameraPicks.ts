// SOLUSDEV-330 P5 (live-bench.md, the camera window): which camera on this computer the
// person picked for a camera part. Client-side only: the device id is this computer's, so it
// never goes to the API. Keyed `<email>:<projectId>:<partId>` (the renderer knows the
// signed-in person by email only); a sign-out does not clear it, and another email reads
// none of it. Nothing is guessed: a part with no pick shows the pick prompt.
import { create } from 'zustand'
import { persist } from 'zustand/middleware'

export interface CameraPick {
  deviceId: string
  label: string
}

export interface CameraPickState {
  /** Insertion order is age: the first key is the oldest. */
  picks: Readonly<Record<string, CameraPick>>
  setPick: (key: string, pick: CameraPick) => void
  clearPick: (key: string) => void
}

export const CAMERA_PICKS_STORAGE_KEY = 'solus_bench_camera_picks_v1'
export const CAMERA_PICKS_MAX = 256

export const pickKey = (email: string, projectId: string, partId: string): string =>
  `${email}:${projectId}:${partId}`

export const selectCameraPick = (
  state: Pick<CameraPickState, 'picks'>,
  key: string | null
): CameraPick | null => (key === null ? null : (state.picks[key] ?? null))

function cpWithout(
  picks: Readonly<Record<string, CameraPick>>,
  key: string
): Record<string, CameraPick> {
  return Object.fromEntries(Object.entries(picks).filter(([existing]) => existing !== key))
}

/** The pick as the newest entry; past the bound the oldest leave first. */
function cpWith(
  picks: Readonly<Record<string, CameraPick>>,
  key: string,
  pick: CameraPick
): Record<string, CameraPick> {
  const entries = [...Object.entries(cpWithout(picks, key)), [key, { ...pick }] as const]
  return Object.fromEntries(entries.slice(-CAMERA_PICKS_MAX))
}

export const useCameraPickStore = create<CameraPickState>()(
  persist(
    (set) => ({
      picks: {},
      setPick: (key, pick) => set((s) => ({ picks: cpWith(s.picks, key, pick) })),
      clearPick: (key) => set((s) => ({ picks: cpWithout(s.picks, key) }))
    }),
    {
      name: CAMERA_PICKS_STORAGE_KEY,
      partialize: (s) => ({ picks: s.picks })
    }
  )
)
