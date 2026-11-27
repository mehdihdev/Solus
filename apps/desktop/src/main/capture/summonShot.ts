// SOLUSDEV-324: the summon picture (docs/wireflows/sol-window.md §D — "SOL can
// take a picture of your screen when you summon it … uses it for that one
// question, and then discards it"). refresh() runs at summon, before the pill
// is shown; take() hands the picture to exactly one turn; the pill hiding,
// sign-out and the setting going off clear() it. In memory only — never
// written to disk or logged (sol-window.md §6 "ephemeral by construction").
import { SUMMON_CAPTURE_WAIT_MS } from '../sol-window/solWindow.constants'
import type { ActiveWindowInfo } from './activeWindow'
import type { ScreenCapture } from './screenCapture'

/** A capture that lands later than this after its summon is dropped: the pill
 *  may already be on screen in it, and the question it was for may be gone. */
export const SUMMON_SHOT_MAX_LATENCY_MS = SUMMON_CAPTURE_WAIT_MS + 100

/** SOLUSDEV-326: Windows' desktopCapturer takes ~0.5–1 s, past the budget
 *  above, so every picture was dropped. There the pill window is excluded from
 *  capture (setContentProtection), so a late picture can never contain it. */
export const WINDOWS_SUMMON_SHOT_MAX_LATENCY_MS = 2000

/** True where the pill is kept out of screen captures by the OS. */
export function hidesPillFromCapture(platform: NodeJS.Platform): boolean {
  return platform === 'win32'
}

export function summonShotMaxLatencyMs(platform: NodeJS.Platform): number {
  return hidesPillFromCapture(platform)
    ? WINDOWS_SUMMON_SHOT_MAX_LATENCY_MS
    : SUMMON_SHOT_MAX_LATENCY_MS
}

/** What the pill receives over sol:take-screen. */
export interface SolScreenPayload {
  /** The whole display, JPEG. */
  jpegBase64: string
  width: number
  height: number
  source: ActiveWindowInfo | null
  capturedAt: number
}

export interface SummonShotDeps {
  capture: Pick<ScreenCapture, 'captureScreen'>
  cursor(): { x: number; y: number }
  now?(): number
  /** A capture landing later than this after its summon is dropped. */
  maxLatencyMs?: number
}

export interface SummonShot {
  /** Drop the old picture and take a new one of the display nearest `near`
   *  (else the cursor). The capture itself gates the setting. */
  refresh(near?: { x: number; y: number }): Promise<void>
  /** The picture, once; null when none. A capture still in flight never lands after. */
  take(): SolScreenPayload | null
  /** Forget it (and any capture still in flight). */
  clear(): void
}

export function createSummonShot(deps: SummonShotDeps): SummonShot {
  const now = deps.now ?? Date.now
  const maxLatencyMs = deps.maxLatencyMs ?? SUMMON_SHOT_MAX_LATENCY_MS
  let shot: SolScreenPayload | null = null
  // Only the newest refresh may land; take() and clear() bump it too.
  let generation = 0
  const forget = (): void => {
    generation += 1
    shot = null
  }
  return {
    async refresh(near) {
      forget()
      const mine = generation
      const startedAt = now()
      const result = await deps.capture.captureScreen(near ?? deps.cursor()).catch(() => null)
      if (mine !== generation || result === null || 'reason' in result) return
      const landedAt = now()
      if (landedAt - startedAt > maxLatencyMs) return
      shot = {
        jpegBase64: result.jpeg.toString('base64'),
        width: result.width,
        height: result.height,
        source: result.window,
        capturedAt: landedAt
      }
    },
    take() {
      const taken = shot
      forget()
      return taken
    },
    clear: forget
  }
}
