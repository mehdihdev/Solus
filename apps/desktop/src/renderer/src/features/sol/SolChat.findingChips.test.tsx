// SOLUSDEV-330 P2 (sol-sidebar.md "On Live Bench"): a finding the bench has tagged shows its tag
// in SOL's citation chip, before the token. The tag is a display index from the bench's focus
// store: never sent, never stored. Split from SolChat.test.tsx, which is at its size limit.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import * as solApi from './solApi'
import * as resources from '../../lib/api/resources'
import { useBenchFindingFocusStore } from '../bench/findings/benchFindingFocusStore'
import { useSolSessionStore } from './solSessionStore'
import { resetSolChatSessions } from './solChatStore'
import { SolChat } from './SolChat'
import { useSolWindowStore } from './solWindowStore'

vi.mock('./solApi', () => ({
  listSolConfirmations: vi.fn().mockResolvedValue([]),
  createSolConversation: vi.fn(),
  listSolTurns: vi.fn(),
  streamSolMessage: vi.fn()
}))
vi.mock('../../lib/api/resources', async (importOriginal) => ({
  ...(await importOriginal<typeof resources>()),
  classifyQuery: vi.fn()
}))
vi.mock('./ProcessStrip', () => ({ ProcessStrip: () => <div data-testid="process-strip" /> }))

const streamSolMessage = vi.mocked(solApi.streamSolMessage)

/** SOL's reply cites these tokens. */
function cite(...citations: string[]): void {
  streamSolMessage.mockImplementation(async ({ onEvent }) => {
    onEvent({ type: 'message', role: 'assistant', content: 'Two findings.', citations })
    onEvent({ type: 'done', conversationId: 'c1', turnId: 't1' })
  })
}

/** Send one message and wait for the reply's citations. */
async function citationsOf(chat: React.JSX.Element): Promise<HTMLElement> {
  render(chat)
  fireEvent.change(screen.getByPlaceholderText('Ask about a signal, a change, a part…'), {
    target: { value: 'why?' }
  })
  fireEvent.click(screen.getByRole('button', { name: 'Send' }))
  const region = await screen.findByTestId('citations-region')
  // SOLUSDEV-330: the chips sit behind the "N sources" toggle until it is opened.
  fireEvent.click(within(region).getByRole('button', { name: /^\d+ sources?$/ }))
  return region
}

const tags = (region: HTMLElement): HTMLElement[] =>
  within(region).queryAllByRole('button', { name: /^Finding F\d+$/ })

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  resetSolChatSessions()
  useSolSessionStore.setState({ streaming: false, conversationByProject: {} })
  useSolWindowStore.setState({ state: null, region: null })
  vi.mocked(solApi.createSolConversation).mockResolvedValue({ id: 'c1' } as solApi.SolConversation)
  vi.mocked(solApi.listSolTurns).mockResolvedValue([])
  vi.mocked(resources.classifyQuery).mockReturnValue(new Promise(() => undefined))
  useBenchFindingFocusStore.getState().resetScope()
  useBenchFindingFocusStore.getState().setFindings([{ id: 'f1', at: 1 }])
})

describe('SolChat finding chips', () => {
  it('shows the tag before the token of a tagged finding, and none on any other chip', async () => {
    cite('[finding:f1]', '[finding:f9]', '[entity:e1]')
    const region = await citationsOf(<SolChat projectId="p1" />)
    const [tag, ...more] = tags(region)
    expect(more).toEqual([])
    expect(tag).toHaveTextContent('F1')
    const token = within(region).getByText('[finding:f1]')
    expect(tag.compareDocumentPosition(token) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(tag.parentElement).toBe(token.parentElement)
    expect(tag.parentElement?.textContent).toBe('F1[finding:f1]')
    expect(within(region).getByText('[finding:f9]')).toBeInTheDocument()
  })

  it('shows none when the bench has tagged nothing', async () => {
    useBenchFindingFocusStore.getState().resetScope()
    cite('[finding:f1]')
    const region = await citationsOf(<SolChat projectId="p1" />)
    expect(within(region).getByText('[finding:f1]')).toBeInTheDocument()
    expect(tags(region)).toEqual([])
  })

  it('on the bench the tag jumps to its window and the token opens the finding, as two buttons side by side', async () => {
    const onFocusEntity = vi.fn()
    const onJumpFinding = vi.fn()
    cite('[finding:f1]')
    const region = await citationsOf(
      <SolChat projectId="p1" onFocusEntity={onFocusEntity} onJumpFinding={onJumpFinding} />
    )
    expect(region.querySelector('button button')).toBeNull()
    fireEvent.click(tags(region)[0])
    expect(onJumpFinding).toHaveBeenCalledExactlyOnceWith('f1')
    expect(onFocusEntity).not.toHaveBeenCalled()
    fireEvent.click(within(region).getByRole('button', { name: '[finding:f1]' }))
    expect(onFocusEntity).toHaveBeenCalledExactlyOnceWith({ kind: 'finding', id: 'f1' })
    expect(onJumpFinding).toHaveBeenCalledTimes(1)
  })

  it('off the bench, with no window to jump to, the tag opens the finding like the token', async () => {
    const onFocusEntity = vi.fn()
    cite('[finding:f1]')
    const region = await citationsOf(<SolChat projectId="p1" onFocusEntity={onFocusEntity} />)
    fireEvent.click(tags(region)[0])
    expect(onFocusEntity).toHaveBeenCalledExactlyOnceWith({ kind: 'finding', id: 'f1' })
  })

  it('an untagged finding’s chip is the one button it always was', async () => {
    const onFocusEntity = vi.fn()
    cite('[finding:f9]')
    const region = await citationsOf(<SolChat projectId="p1" onFocusEntity={onFocusEntity} />)
    const chip = within(region).getByRole('button', { name: '[finding:f9]' })
    const toggle = within(region).getByRole('button', { name: '1 source' })
    expect(within(region).getAllByRole('button')).toEqual([toggle, chip])
    fireEvent.click(chip)
    expect(onFocusEntity).toHaveBeenCalledExactlyOnceWith({ kind: 'finding', id: 'f9' })
  })
})

// The strip follows the host's choice; left out, today's rule holds (none beside a card slot).
describe('SolChat process strip', () => {
  const strip = (): HTMLElement | null => screen.queryByTestId('process-strip')

  it('shows by default and hides beside a card slot', () => {
    const { rerender } = render(<SolChat projectId="p1" />)
    expect(strip()).toBeInTheDocument()
    rerender(<SolChat projectId="p1" cardsInSlot />)
    expect(strip()).toBeNull()
  })

  it('hides when the host turns it off, with no card slot', () => {
    render(<SolChat projectId="p1" processStrip={false} />)
    expect(strip()).toBeNull()
  })
})
