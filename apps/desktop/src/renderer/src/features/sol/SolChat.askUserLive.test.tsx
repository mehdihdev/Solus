// SOLUSDEV-330: a question SOL asks in the live turn shows its buttons at once. `ask_user` parks
// its row outside the gate, so its turn streams no `tool_confirmation` frame; the store reads the
// open rows when the turn ends and hangs the new ones on that reply.
import { act, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Card } from '@solus/shared-types'
import * as resources from '../../lib/api/resources'
import type { PendingConfirmation } from '../../lib/api/solStream'
import * as solApi from './solApi'
import { SolChat } from './SolChat'
import { resetSolChatSessions, sendMessage } from './solChatStore'
import { useSolSessionStore } from './solSessionStore'
import { useSolWindowStore } from './solWindowStore'

vi.mock('./solApi', () => ({
  listSolConfirmations: vi.fn().mockResolvedValue([]),
  createSolConversation: vi.fn(),
  listSolTurns: vi.fn().mockResolvedValue([]),
  streamSolMessage: vi.fn()
}))
vi.mock('../../lib/api/resources', async (importOriginal) => ({
  ...(await importOriginal<typeof resources>()),
  classifyQuery: vi.fn(() => new Promise(() => undefined)),
  decideSolConfirmation: vi.fn()
}))
vi.mock('../preferences/preferencesStore', () => ({ preferencesForTurn: async () => null }))

const listSolConfirmations = vi.mocked(solApi.listSolConfirmations)
const streamSolMessage = vi.mocked(solApi.streamSolMessage)

const QUESTION: Card = {
  kind: 'problem',
  title: 'Which force sensor?',
  body: 'Two fit the gripper.',
  more: null,
  field: null,
  primary: 'FSR 402',
  secondary: 'Load cell',
  receipt: '',
  resumes: true
}
const ASKED: PendingConfirmation = {
  confirmationId: 'q1',
  tool: 'ask_user',
  summary: 'Which force sensor?',
  preview: [],
  card: QUESTION
}

function askInTheTurn(): void {
  streamSolMessage.mockImplementationOnce(async ({ onEvent }) => {
    onEvent({ type: 'tool_call', callId: 'a1', tool: 'ask_user' })
    onEvent({ type: 'tool_result', callId: 'a1', ok: true, errorCode: null })
    // The row exists once the tool has run; the turn has streamed no card for it.
    listSolConfirmations.mockResolvedValue([ASKED])
    onEvent({ type: 'message', role: 'assistant', content: 'One question first.', citations: [] })
    onEvent({ type: 'done', conversationId: 'c1', turnId: 't1' })
  })
}

/** The sidebar's composer lives outside SolChat; it sends through the store, as this does. */
async function send(text: string): Promise<void> {
  await act(async () => void (await sendMessage('p1', text, 'do')))
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  resetSolChatSessions()
  useSolSessionStore.setState({ streaming: false, conversationByProject: { p1: 'c1' } })
  useSolWindowStore.setState({ state: null, region: null })
  listSolConfirmations.mockResolvedValue([])
  streamSolMessage.mockResolvedValue(undefined)
})

describe('a question SOL asks in the live turn', () => {
  it('shows both answer buttons in the sidebar when the turn ends', async () => {
    askInTheTurn()
    render(<SolChat projectId="p1" layout="sidebar" />)
    await waitFor(() => expect(listSolConfirmations).toHaveBeenCalled())
    await send('add two force sensors')

    const card = await screen.findByRole('region', { name: 'Which force sensor?' })
    expect(within(card).getByRole('button', { name: 'FSR 402' })).toBeInTheDocument()
    expect(within(card).getByRole('button', { name: 'Load cell' })).toBeInTheDocument()
  })

  it('shows a card the transcript already carries once', async () => {
    askInTheTurn()
    render(<SolChat projectId="p1" layout="sidebar" />)
    await waitFor(() => expect(listSolConfirmations).toHaveBeenCalled())
    await send('add two force sensors')
    await screen.findByRole('region', { name: 'Which force sensor?' })

    streamSolMessage.mockImplementationOnce(async ({ onEvent }) => {
      onEvent({ type: 'message', role: 'assistant', content: 'Still waiting.', citations: [] })
      onEvent({ type: 'done', conversationId: 'c1', turnId: 't2' })
    })
    await send('ok')
    await screen.findByText('Still waiting.')
    // The open rows are read again only after a turn that asked (`attachAskedRows`): the load and
    // the asking turn, never this one, so the question cannot be hung twice.
    await waitFor(() => expect(listSolConfirmations).toHaveBeenCalledTimes(2))

    expect(screen.getAllByRole('region', { name: 'Which force sensor?' })).toHaveLength(1)
  })

  it('hangs only questions: an approval card the turn did not stream waits for the next load', async () => {
    const write: PendingConfirmation = {
      confirmationId: 'w1',
      tool: 'machine.write_file',
      summary: 'Write a file',
      preview: []
    }
    streamSolMessage.mockImplementationOnce(async ({ onEvent }) => {
      listSolConfirmations.mockResolvedValue([write])
      onEvent({ type: 'message', role: 'assistant', content: 'Done.', citations: [] })
      onEvent({ type: 'done', conversationId: 'c1', turnId: 't1' })
    })
    render(<SolChat projectId="p1" layout="sidebar" />)
    await waitFor(() => expect(listSolConfirmations).toHaveBeenCalled())
    await send('go')
    await screen.findByText('Done.')
    // A turn with no question step reads no open rows at all (`attachAskedRows`).
    expect(listSolConfirmations).toHaveBeenCalledTimes(1)

    expect(screen.queryByLabelText('Action needs your approval')).toBeNull()
  })
})
