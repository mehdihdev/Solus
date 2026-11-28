// SOLUSDEV-233: a reply that finishes while nobody is looking raises the shell toast. Split from
// solChatStore.ts (which owns the turn) so "who is watching" is one small rule.
import type { SolNotice } from '@solus/shared-types'
import { ApiError } from '../../lib/api/envelope.types'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { useShellStore } from '../workspace/shellStore'
import { selectSidebarOpen, useSolSidebarStore } from './sidebar/solSidebarStore'

/** True when the user is looking at THIS project's SOL thread right now: on the SOL page, or with
 *  the SOL sidebar open on the current screen (it shows the same chat). */
export function userIsWatching(projectId: string): boolean {
  const screen = useShellStore.getState().lastMain
  const currentProject = useWorkspaceStore.getState().project?.id ?? null
  const looking = screen === 'sol' || selectSidebarOpen(useSolSidebarStore.getState(), screen)
  return looking && currentProject === projectId
}

/** A bench notice the server declined on purpose (409, 422, 503) is silent (live-bench.md Appendix
 *  D): no line and no toast either, since there is nothing to read. A device notice keeps its
 *  toast: the Hardware page's behaviour stays as it is. */
export function declinedBenchNotice(
  notice: Pick<SolNotice, 'kind'> | undefined,
  error: unknown
): boolean {
  if (notice?.kind !== 'bench' || !(error instanceof ApiError)) return false
  return error.status === 409 || error.status === 422 || error.status === 503
}

/** A backgrounded reply finished (or failed): raise the shell toast. The View
 *  action is offered only when the workspace is still on the turn's project. */
export function notifyAway(projectId: string, prompt: string, failed: boolean): void {
  if (userIsWatching(projectId)) return
  const sameProject = useWorkspaceStore.getState().project?.id === projectId
  useShellStore.getState().setToast({
    kind: failed ? 'warn' : 'ok',
    title: failed ? 'SOL turn failed' : 'SOL replied',
    // Another project's prompt is that project's business (SOLUSDEV-242): the
    // toast names the fact, not the text, when the user has moved on.
    body: sameProject
      ? `“${prompt.slice(0, 60)}${prompt.length > 60 ? '…' : ''}” — open SOL to read it.`
      : 'A turn finished in another project — switch back to read it.',
    ...(sameProject ? { action: 'View', screen: 'sol' as const } : {})
  })
}
