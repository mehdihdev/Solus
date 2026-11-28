// SOLUSDEV-330: the server's `ask_user` tool parks a PENDING row and streams no `tool_confirmation`
// frame, so a question SOL asked on the bench reached the thread only on a history load. A reply
// whose trace holds a successful question step lists the open rows once more and hangs the ones
// the thread does not hold on THAT reply.
import { act } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Card } from '@solus/shared-types'
import { QUESTION_TOOL } from '../../lib/api/card'
import type { PendingConfirmation } from '../../lib/api/solStream'
import * as solApi from './solApi'
import {
  cardDecided,
  resetSolChatSessions,
  selectSession,
  sendMessage,
  useSolChatStore,
  type ChatItem
} from './solChatStore'
import { useSolSessionStore } from './solSessionStore'
import type { SolStreamEvent } from './solStream'

vi.mock('../preferences/preferencesStore', () => ({ preferencesForTurn: async () => null }))
vi.mock('./solApi', () => ({
  listSolConfirmations: vi.fn().mockResolvedValue([]),
  createSolConversation: vi.fn(),
  listSolTurns: vi.fn().mockResolvedValue([]),
  streamSolMessage: vi.fn()
}))
const streamSolMessage = vi.mocked(solApi.streamSolMessage)
const listSolConfirmations = vi.mocked(solApi.listSolConfirmations)

const QUESTION_CARD: Card = {
  kind: 'step',
  title: 'How many servos are on the arm?',
  body: 'The adapter shows 3.',
  more: null,
  field: null,
  primary: 'Three',
  secondary: 'Not sure',
  receipt: 'Answered',
  resumes: true
}
const row = (id: string, tool: string, card?: Card): PendingConfirmation => ({
  confirmationId: id,
  tool,
  summary: `summary of ${tool}`,
  preview: [],
  ...(card ? { card } : {})
})
const asked = (ok: boolean): SolStreamEvent[] => [
  { type: 'tool_call', callId: 'k1', tool: QUESTION_TOOL },
  { type: 'tool_result', callId: 'k1', ok, errorCode: ok ? null : 'invalid_args' }
]

async function streamed(...events: SolStreamEvent[]): Promise<void> {
  streamSolMessage.mockImplementation(async ({ onEvent }) => events.forEach(onEvent))
  await act(async () => void (await sendMessage('p1', 'what is on the bench?', 'do')))
}
const items = (): readonly ChatItem[] => selectSession(useSolChatStore.getState(), 'p1').items
const reply = (): ChatItem | undefined => items().find((m) => m.role === 'assistant')
const shownIds = (): string[] =>
  items().flatMap((m) => m.confirmations.map((c) => c.confirmationId))

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  resetSolChatSessions()
  useSolSessionStore.setState({ streaming: false, conversationByProject: {} })
  useSolSessionStore.getState().setConversation('p1', 'c1')
  listSolConfirmations.mockResolvedValue([])
})

describe('a question asked in a live turn', () => {
  it('is drawn on the reply that asked it, without a reload', async () => {
    listSolConfirmations.mockResolvedValue([row('q1', QUESTION_TOOL, QUESTION_CARD)])
    await streamed(...asked(true), { type: 'token', text: 'One question first.' })
    await vi.waitFor(() => expect(reply()?.confirmations).toHaveLength(1), { timeout: 1000 })
    expect(listSolConfirmations).toHaveBeenCalledWith('p1', 'c1')
    expect(reply()?.confirmations[0]).toMatchObject({ confirmationId: 'q1', card: QUESTION_CARD })
    // On the reply itself, not a separate restored item.
    expect(items().map((m) => m.role)).toEqual(['user', 'assistant'])
  })

  it('a card the thread already shows is not drawn twice', async () => {
    listSolConfirmations.mockResolvedValue([
      row('a1', 'onshape.set_variable'),
      row('q1', QUESTION_TOOL, QUESTION_CARD)
    ])
    await streamed(
      { type: 'tool_confirmation', pending: row('a1', 'onshape.set_variable') },
      ...asked(true)
    )
    await vi.waitFor(() => expect(shownIds()).toContain('q1'), { timeout: 1000 })
    expect(shownIds()).toEqual(['a1', 'q1'])
  })

  it('a row decided here since is not drawn again', async () => {
    act(() => cardDecided('p1', 'q0', 'approve'))
    listSolConfirmations.mockResolvedValue([
      row('q0', QUESTION_TOOL, QUESTION_CARD),
      row('q1', QUESTION_TOOL, QUESTION_CARD)
    ])
    await streamed(...asked(true))
    await vi.waitFor(() => expect(shownIds()).toContain('q1'), { timeout: 1000 })
    expect(shownIds()).toEqual(['q1'])
  })

  it('a failed read leaves the turn as it is', async () => {
    listSolConfirmations.mockRejectedValue(new Error('offline'))
    await streamed(...asked(true), { type: 'token', text: 'One question first.' })
    await vi.waitFor(() => expect(listSolConfirmations).toHaveBeenCalledTimes(1), {
      timeout: 1000
    })
    await act(async () => undefined)
    expect(reply()).toMatchObject({ content: 'One question first.', confirmations: [] })
  })
})

describe('a turn with no question step', () => {
  it('makes no extra request', async () => {
    await streamed({ type: 'token', text: 'Nothing to ask.' })
    await act(async () => undefined)
    expect(listSolConfirmations).not.toHaveBeenCalled()
  })

  it('nor does a question the server refused', async () => {
    await streamed(...asked(false))
    await act(async () => undefined)
    expect(listSolConfirmations).not.toHaveBeenCalled()
  })
})
