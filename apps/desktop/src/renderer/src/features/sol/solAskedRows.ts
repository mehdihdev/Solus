// SOLUSDEV-330: the server's `ask_user` tool parks a PENDING row and streams no `tool_confirmation`
// frame, so a question SOL asked reached the thread only on a history load. A reply whose trace
// holds a successful question step lists the conversation's open rows once more and hangs the ones
// the thread does not hold on THAT reply. A page with a card slot leaves carded rows out of its
// thread (`cardsInSlot`), so the Hardware page still shows a question only in its slot.
import { QUESTION_TOOL } from '../../lib/api/card'
import type { PendingConfirmation } from '../../lib/api/solStream'
import { listSolConfirmations } from './solApi'
import type { ChatItem, SolSession, useSolChatStore } from './solChatStore'

type PatchSession = (projectId: string, fn: (session: SolSession) => SolSession) => void

/** The reply asked the person a question, and the server took it. */
export const askedAQuestion = (item: ChatItem | undefined): boolean =>
  item?.trace.some((step) => step.tool === QUESTION_TOOL && step.ok === true) === true

/** `rows` the thread does not already hold, added to `replyId`'s own cards. */
export function withAskedRows(
  items: readonly ChatItem[],
  replyId: string,
  rows: readonly PendingConfirmation[]
): readonly ChatItem[] {
  const held = new Set(items.flatMap((m) => m.confirmations.map((c) => c.confirmationId)))
  const fresh = rows.filter((c) => !held.has(c.confirmationId))
  if (fresh.length === 0) return items
  return items.map((m) =>
    m.id === replyId ? { ...m, confirmations: [...m.confirmations, ...fresh] } : m
  )
}

/** After a turn: a reply with no question step makes no request, and a failed read leaves the
 *  turn as it is. `decided` is the store's `${projectId}:${confirmationId}` set of rows decided
 *  here, which a listing that has not caught up must not bring back. */
export async function attachAskedRows(
  store: Pick<typeof useSolChatStore, 'getState'>,
  patchSession: PatchSession,
  projectId: string,
  replyId: string,
  decided: ReadonlySet<string>
): Promise<void> {
  const session = store.getState().sessions[projectId]
  const conversationId = session?.conversationId ?? null
  if (conversationId === null || !askedAQuestion(session?.items.find((m) => m.id === replyId)))
    return
  let rows: PendingConfirmation[]
  try {
    rows = await listSolConfirmations(projectId, conversationId)
  } catch {
    return
  }
  const open = rows.filter((c) => !decided.has(`${projectId}:${c.confirmationId}`))
  patchSession(projectId, (s) => {
    if (s.conversationId !== conversationId) return s
    const items = withAskedRows(s.items, replyId, open)
    return items === s.items ? s : { ...s, items }
  })
}
