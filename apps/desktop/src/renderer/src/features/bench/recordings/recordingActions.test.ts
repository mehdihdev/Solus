// SOLUSDEV-330 P6-23 (spec 1.19 "[Map] only shows SOL's card", Q14(a)): a Raw channels row finds
// SOL's parked `bench.map_channel` card by its fixed preview row, read from the chat store only,
// and `[Map]` shows that card in the sidebar without sending a turn.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { PendingConfirmation } from '../../../lib/api/solStream'
import { openSidebar } from '../../sol/sidebar/sidebarActions'
import {
  EMPTY_SESSION,
  selectConversation,
  sendMessage,
  useSolChatStore,
  type ChatItem
} from '../../sol/solChatStore'
import { findMapCard, parkedMapCards, showMapCard } from './recordingActions'

vi.mock('../../sol/sidebar/sidebarActions', () => ({ openSidebar: vi.fn() }))
vi.mock('../../sol/solChatStore', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../sol/solChatStore')>()),
  selectConversation: vi.fn(),
  sendMessage: vi.fn()
}))

const PROJECT = 'project-1'
const DEVICE = '/joint_states/elbow'

function card(id: string, after: string | null, tool = 'bench.map_channel'): PendingConfirmation {
  return {
    confirmationId: id,
    tool,
    summary: 'Add one name the part answers to',
    preview: [{ label: 'elbow', before: 'no part', after }]
  }
}

function item(id: string, confirmations: PendingConfirmation[]): ChatItem {
  return {
    id,
    role: 'assistant',
    content: '',
    citations: [],
    trace: [],
    pending: false,
    error: null,
    confirmations
  }
}

function seed(items: ChatItem[], conversationId: string | null = 'conv-1'): void {
  useSolChatStore.setState({
    sessions: { [PROJECT]: { ...EMPTY_SESSION, conversationId, items } }
  })
}

const state = (): ReturnType<typeof useSolChatStore.getState> => useSolChatStore.getState()

beforeEach(() => {
  vi.mocked(openSidebar).mockReset()
  vi.mocked(selectConversation).mockReset()
  vi.mocked(sendMessage).mockReset()
  useSolChatStore.setState({ sessions: {} })
})

describe('findMapCard', () => {
  it('finds the undecided map_channel card whose preview row reads ros2 · <device id>', () => {
    seed([item('m1', [card('c1', `ros2 · ${DEVICE}`)])])
    expect(findMapCard(state(), PROJECT, DEVICE)).toEqual({
      projectId: PROJECT,
      conversationId: 'conv-1',
      confirmationId: 'c1'
    })
  })

  it("matches nothing for another tool's card, another device, a prefix or a cut row", () => {
    seed([
      item('m1', [
        card('other-tool', `ros2 · ${DEVICE}`, 'bench.set_baseline'),
        card('other-device', 'ros2 · /joint_states/wrist'),
        card('prefix', 'ros2 · /joint_states/elb'),
        card('longer', `ros2 · ${DEVICE}/x`),
        card('cut', 'ros2 · /joint_states/elbow…'),
        card('none', null)
      ])
    ])
    expect(findMapCard(state(), PROJECT, DEVICE)).toBeNull()
    expect(findMapCard(state(), PROJECT, '/joint_states/elb')).toEqual(
      expect.objectContaining({ confirmationId: 'prefix' })
    )
  })

  it('no longer matches once the card is decided (it leaves the message)', () => {
    seed([item('m1', [card('c1', `ros2 · ${DEVICE}`)])])
    expect(findMapCard(state(), PROJECT, DEVICE)).not.toBeNull()
    seed([item('m1', [])])
    expect(findMapCard(state(), PROJECT, DEVICE)).toBeNull()
  })

  it('answers the newest of two cards for one device', () => {
    seed([
      item('m1', [card('older', `ros2 · ${DEVICE}`)]),
      item('m2', [card('newer', `ros2 · ${DEVICE}`)])
    ])
    expect(findMapCard(state(), PROJECT, DEVICE)?.confirmationId).toBe('newer')
  })

  it("reads only the project's own session", () => {
    seed([item('m1', [card('c1', `ros2 · ${DEVICE}`)])])
    expect(findMapCard(state(), 'project-2', DEVICE)).toBeNull()
  })

  it('needs exactly one preview row', () => {
    const two: PendingConfirmation = {
      ...card('c1', `ros2 · ${DEVICE}`),
      preview: [
        { label: 'elbow', before: 'no part', after: `ros2 · ${DEVICE}` },
        { label: 'wrist', before: 'no part', after: `ros2 · ${DEVICE}` }
      ]
    }
    seed([item('m1', [two])])
    expect(findMapCard(state(), PROJECT, DEVICE)).toBeNull()
  })
})

describe('parkedMapCards', () => {
  it("answers each undecided map card of an asked device, by findMapCard's match only", () => {
    seed([
      item('m1', [card('c1', `ros2 · ${DEVICE}`), card('c2', 'ros2 · /imu', 'files.edit')]),
      item('m2', [card('c3', 'ros2 · /joint_states/el'), card('c4', null)])
    ])
    const asked = [DEVICE, '/imu', '/joint_states/el', '/joint_states/elb', '/gone']
    expect(parkedMapCards(state(), PROJECT, asked)).toEqual([
      ['c1', DEVICE],
      ['c3', '/joint_states/el']
    ])
    expect(parkedMapCards(state(), 'other', asked)).toEqual([])
    expect(parkedMapCards(state(), PROJECT, [])).toEqual([])
  })

  it('answers two cards for one device as two pairs', () => {
    seed([
      item('m1', [card('older', `ros2 · ${DEVICE}`)]),
      item('m2', [card('newer', `ros2 · ${DEVICE}`)])
    ])
    expect(parkedMapCards(state(), PROJECT, [DEVICE])).toEqual([
      ['older', DEVICE],
      ['newer', DEVICE]
    ])
  })
})

describe('showMapCard', () => {
  it('opens the sidebar on the bench and sends no turn; the store is only read', () => {
    seed([item('m1', [card('c1', `ros2 · ${DEVICE}`)])])
    const before = state()
    showMapCard({ projectId: PROJECT, conversationId: 'conv-1', confirmationId: 'c1' })
    expect(openSidebar).toHaveBeenCalledWith('bench', 'button')
    expect(sendMessage).not.toHaveBeenCalled()
    // The card's conversation is the open one: selecting it again would cancel a live turn.
    expect(selectConversation).not.toHaveBeenCalled()
    expect(state()).toBe(before)
  })

  it("selects the card's conversation when another one is open", () => {
    seed([], 'conv-2')
    showMapCard({ projectId: PROJECT, conversationId: 'conv-1', confirmationId: 'c1' })
    expect(openSidebar).toHaveBeenCalledWith('bench', 'button')
    expect(selectConversation).toHaveBeenCalledWith(PROJECT, 'conv-1')
    expect(sendMessage).not.toHaveBeenCalled()
  })
})
