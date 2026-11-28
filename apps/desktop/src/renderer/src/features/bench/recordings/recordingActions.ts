/**
 * `[Map]` only shows SOL's card (SOLUSDEV-330 P6; spec 1.19, Q14(a)). SOL parks a
 * `bench.map_channel` card in its own turn; a Raw channels row finds it in the SOL chat store
 * (read, never written) by the card's one preview row, which Solus authors as `ros2 · <device id>`
 * (spec 1.16). The row is compared as a string, never parsed or rendered as markup. Showing the
 * card opens the bench's SOL sidebar at it: no turn is sent and no model is called.
 */
import type { PendingConfirmation } from '../../../lib/api/solStream'
import { openSidebar } from '../../sol/sidebar/sidebarActions'
import { selectConversation, selectSession, useSolChatStore } from '../../sol/solChatStore'

/** The card's tool (`A/agent/tools/bench_tool_types.py:MAP_CHANNEL`). */
const MAP_CHANNEL_TOOL = 'bench.map_channel'

type SolChatView = ReturnType<typeof useSolChatStore.getState>

export interface ParkedMapCard {
  projectId: string
  /** The conversation the card was parked in; null for a chat the server has not named yet. */
  conversationId: string | null
  confirmationId: string
}

/** The fixed preview row's `after` of a card that maps `deviceId` (spec 1.16). */
const mapRowAfter = (deviceId: string): string => `ros2 · ${deviceId}`

const mapsDevice = (card: PendingConfirmation, after: string): boolean =>
  card.tool === MAP_CHANNEL_TOOL && card.preview.length === 1 && card.preview[0].after === after

/**
 * The newest undecided `bench.map_channel` card of the project's SOL session for `deviceId`, or
 * null. A decided card has left its message, so it matches nothing; a row the server cut does not
 * equal the device's row, so it matches nothing either.
 */
export function findMapCard(
  state: SolChatView,
  projectId: string,
  deviceId: string
): ParkedMapCard | null {
  const session = selectSession(state, projectId)
  const after = mapRowAfter(deviceId)
  for (const item of [...session.items].reverse()) {
    const card = [...item.confirmations].reverse().find((c) => mapsDevice(c, after))
    if (card) {
      return {
        projectId,
        conversationId: session.conversationId,
        confirmationId: card.confirmationId
      }
    }
  }
  return null
}

/** Every undecided `bench.map_channel` card for one of `deviceIds` now, as `[confirmation id,
 *  device id]` pairs (the match of `findMapCard`, for every device in one pass over the session).
 *  Two cards for one device are two pairs, so deciding either one is seen. */
export function parkedMapCards(
  state: SolChatView,
  projectId: string,
  deviceIds: readonly string[]
): [string, string][] {
  const cards = selectSession(state, projectId).items.flatMap((item) => item.confirmations)
  return cards.flatMap((card) => {
    const deviceId = deviceIds.find((id) => mapsDevice(card, mapRowAfter(id)))
    return deviceId === undefined ? [] : [[card.confirmationId, deviceId] as [string, string]]
  })
}

/**
 * Opens the SOL sidebar on the bench, at the card's conversation. The open conversation is never
 * selected again (that would cancel a turn SOL is still writing); nothing is sent.
 */
export function showMapCard(card: ParkedMapCard): void {
  openSidebar('bench', 'button')
  const open = selectSession(useSolChatStore.getState(), card.projectId).conversationId
  if (card.conversationId !== null && card.conversationId !== open) {
    selectConversation(card.projectId, card.conversationId)
  }
}
