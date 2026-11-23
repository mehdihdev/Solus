// SOLUSDEV-326 P7: the live line of the guided step in the slot, read once a second while that
// step card is shown and the page is visible (docs/wireflows/hardware-onboarding.md, "The Step card").
import { useEffect, useState } from 'react'
import type { OpenCard } from '@solus/shared-types'
import { getStepStatus, type StepStatus } from '../../lib/api/hardware'
import { STEP_TOOLS } from './cardDecision'

const POLL_MS = 1000

/** The shown card's id when it is a guided step or a running routine, else null. */
export const stepCardId = (shown: { type: string; open?: OpenCard } | null): string | null =>
  shown?.type === 'open' && shown.open && STEP_TOOLS.has(shown.open.tool)
    ? shown.open.confirmation_id
    : null

/** What a step reading draws on the card: the line, 0..1 progress, and whether the primary waits. */
export const stepProps = (
  step: StepStatus | null
): { status: string | null; progress: number | null; primaryDisabled: boolean } => ({
  status: step?.line ?? null,
  progress: step && step.total > 0 ? step.done / step.total : null,
  primaryDisabled: step?.ok === false
})

/** `confirmationId` is the shown step card's, or null when no step card is in the slot (or it was
 *  decided). Returns the newest reading: null before the first, and once the step is over. A
 *  failed read keeps the last one; the next second reads again (no backoff). */
export function useStepStatus(
  projectId: string,
  confirmationId: string | null,
  intervalMs: number = POLL_MS
): StepStatus | null {
  const [read, setRead] = useState<{ id: string; status: StepStatus | null } | null>(null)
  useEffect(() => {
    if (confirmationId === null) return
    let live = true
    let reading = false
    const poll = async (): Promise<void> => {
      if (reading || document.visibilityState !== 'visible') return
      reading = true
      try {
        const status = await getStepStatus(projectId, confirmationId)
        if (live) setRead({ id: confirmationId, status })
      } catch {
        // ponytail: keep the last line; no retry storm.
      } finally {
        reading = false
      }
    }
    void poll()
    const timer = setInterval(() => void poll(), intervalMs)
    return () => {
      live = false
      clearInterval(timer)
    }
  }, [projectId, confirmationId, intervalMs])
  return read !== null && read.id === confirmationId ? read.status : null
}
