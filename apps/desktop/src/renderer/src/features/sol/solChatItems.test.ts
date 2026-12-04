// The pure transcript-item helpers split out of solChatStore.ts.
import { describe, expect, it } from 'vitest'
import { ApiError } from '../../lib/api/envelope.types'
import type { SolTurn } from './solApi'
import type { ChatItem } from './solChatStore'
import {
  MAX_TURN_CHARS,
  answerReceipt,
  appendContent,
  applyEvent,
  applyReasoningFrame,
  blankItem,
  decidedContent,
  turnFailureText,
  turnToReasonedItem,
  withRestored,
  type Patch
} from './solChatItems'
import type { PendingConfirmation } from '../../lib/api/solStream'
import type { SolStreamEvent } from './solStream'

function patcher(start: ChatItem): {
  patch: (fn: (item: ChatItem) => ChatItem) => void
  item: () => ChatItem
} {
  let current = start
  return { patch: (fn) => (current = fn(current)), item: () => current }
}

describe('solChatItems', () => {
  it('caps appended content at MAX_TURN_CHARS', () => {
    const p = patcher(blankItem('a', 'assistant', 'x'.repeat(MAX_TURN_CHARS - 1)))
    appendContent(p.patch, 'yyy')
    expect(p.item().content).toHaveLength(MAX_TURN_CHARS)
    appendContent(p.patch, 'z')
    expect(p.item().content).toHaveLength(MAX_TURN_CHARS)
  })

  it('does not duplicate a re-sent confirmation card', () => {
    const p = patcher(blankItem('a', 'assistant', ''))
    const pending = { confirmationId: 'c1', tool: 'code.exec', summary: 's', preview: [] }
    applyEvent(p.patch, { type: 'tool_confirmation', pending })
    applyEvent(p.patch, { type: 'tool_confirmation', pending })
    expect(p.item().confirmations).toHaveLength(1)
  })

  it('maps credit and rate-limit failures to author-safe text', () => {
    expect(turnFailureText(new ApiError(402, 'x', 'raw'))).toMatch(/credits/)
    expect(turnFailureText(new ApiError(429, 'x', 'raw'))).toMatch(/Too many/)
    expect(turnFailureText(new Error('secret detail'))).toBe('SOL is unreachable right now.')
  })

  it('marks a stored user turn Solus wrote from its attrs, never from its words', () => {
    const stored = (role: SolTurn['role'], content: string, attrs: object): SolTurn => ({
      id: 't',
      conversation_id: 'c',
      role,
      content,
      attrs: attrs as Record<string, unknown>,
      created_at: '2026-11-16T00:00:00Z'
    })
    const kind = (turn: SolTurn): ChatItem['kind'] => turnToReasonedItem(turn).kind
    expect(kind(stored('user', 'Solus noticed a device.', { authored_by: 'solus' }))).toBe('notice')
    expect(kind(stored('user', 'Chose "Yes"', { answer: { question_id: 'q', choice: 0 } }))).toBe(
      'answer'
    )
    // The person can type either sentence; only the server's attrs make a turn Solus's.
    expect(kind(stored('user', 'Chose "Yes"', {}))).toBeUndefined()
    expect(kind(stored('user', 'Solus noticed a device.', { authored_by: 'me' }))).toBeUndefined()
    expect(kind(stored('assistant', 'x', { authored_by: 'solus' }))).toBeUndefined()
  })

  it('reads an answer turn as a receipt naming the button', () => {
    expect(answerReceipt('Chose "Yes"')).toBe('Answered: Yes')
    expect(answerReceipt('Chose "Use \\"this\\"" — Scout')).toBe('Answered: Use "this" — Scout')
    expect(answerReceipt('Chose "a — b"')).toBe('Answered: a — b')
    // Words that are not the server's shape are shown as they are, never guessed at.
    expect(answerReceipt('Answered')).toBe('Answered')
    expect(answerReceipt('Chose "bad \\x escape"')).toBe('Chose "bad \\x escape"')
  })

  it('appends an auto-run row once per call, immutably', () => {
    const before = blankItem('a', 'assistant', '')
    const { patch, item } = patcher(before)
    const autoRun = { callId: 'c1', program: 'ls', status: 'exited 0', output: 'x' }
    const event = { type: 'tool_result' as const, callId: 'c1', ok: true, errorCode: null, autoRun }
    applyEvent(patch, event)
    applyEvent(patch, event)
    expect(item().autoRuns).toEqual([autoRun])
    expect(before.autoRuns).toBeUndefined()
  })
})

// SOLUSDEV-321 P1-T6: the frames that say how an answer was reached land on the assistant item
// that streamed them. A separate pass after `applyEvent`: that switch is already at the
// complexity limit, so two more cases would not lint.
describe('withRestored — the restored item’s heading', () => {
  const open = (id: string, tool: string): PendingConfirmation => ({
    confirmationId: id,
    tool,
    summary: tool,
    preview: []
  })
  const heading = (...rows: PendingConfirmation[]): string =>
    withRestored([], [], 'c1', rows, () => false)[0].content

  it('is "Waiting for your answer" when every row is a question', () => {
    expect(heading(open('q1', 'ask_user'), open('q2', 'ask_user'))).toBe('Waiting for your answer')
  })

  it('stays "Awaiting your approval" for approvals and for a mix', () => {
    expect(heading(open('a1', 'onshape.set_variable'))).toBe('Awaiting your approval')
    expect(heading(open('q1', 'ask_user'), open('a1', 'onshape.set_variable'))).toBe(
      'Awaiting your approval'
    )
  })
})

describe('applyReasoningFrame', () => {
  const fresh = (): ReturnType<typeof patcher> => patcher(blankItem('a1', 'assistant', '', true))

  it('puts the tier that answered on the assistant item', () => {
    const { patch, item } = fresh()
    applyReasoningFrame(patch, {
      type: 'answer_source',
      answer: { source: 'graph', sources: ['config'] }
    })
    expect(item().answerSource).toEqual({ source: 'graph', sources: ['config'] })
    expect(item().budgetReached).toBeUndefined()
  })

  it('puts the ceiling the turn reached on the assistant item', () => {
    const { patch, item } = fresh()
    applyReasoningFrame(patch, {
      type: 'budget_reached',
      budget: { limit: 'tool_calls', used: 24, cap: 24 }
    })
    expect(item().budgetReached).toEqual({ limit: 'tool_calls', used: 24, cap: 24 })
    expect(item().answerSource).toBeUndefined()
  })

  it('hangs a call’s args on its own trace step, by call id', () => {
    const { patch, item } = fresh()
    for (const callId of ['k1', 'k2']) {
      applyEvent(patch, { type: 'tool_call', callId, tool: 'get_entity' })
    }
    applyReasoningFrame(patch, {
      type: 'tool_call',
      callId: 'k2',
      tool: 'get_entity',
      args: { entity_id: 'imu', password: '[REDACTED]' }
    })
    expect(item().trace.map((step) => step.args)).toEqual([
      undefined,
      { entity_id: 'imu', password: '[REDACTED]' }
    ])
    // The step itself is untouched.
    expect(item().trace[1]).toMatchObject({ callId: 'k2', tool: 'get_entity', ok: null })
  })

  it('leaves the item alone for a call with no args and for every other frame', () => {
    const { patch, item } = fresh()
    applyEvent(patch, { type: 'tool_call', callId: 'k1', tool: 'get_entity' })
    const before = item()
    applyReasoningFrame(patch, { type: 'tool_call', callId: 'k1', tool: 'get_entity' })
    applyReasoningFrame(patch, { type: 'token', text: 'hi' })
    applyReasoningFrame(patch, { type: 'done', conversationId: 'c1', turnId: 't1' })
    expect(item()).toBe(before)
  })
})

// SOLUSDEV-321 P7: a round's reasoning streams before the calls it precedes, so it waits on the
// item until the proposal card arrives, then hangs on that card — and only on that one.
describe('applyReasoningFrame — a proposal’s reasoning', () => {
  const fresh = (): ReturnType<typeof patcher> => patcher(blankItem('a1', 'assistant', '', true))
  const reasoning = {
    considered: ['raise the lid 2 mm'],
    ruledOut: [{ what: 'a thinner wall', why: 'under the print minimum' }],
    proposing: 'Set WIDTH to 120 mm.'
  }
  const card = (confirmationId: string): SolStreamEvent => ({
    type: 'tool_confirmation',
    pending: { confirmationId, tool: 'onshape.set_variable', summary: 's', preview: [] }
  })
  const land = (patch: Patch, event: SolStreamEvent): void => {
    applyEvent(patch, event)
    applyReasoningFrame(patch, event)
  }

  it('hangs a round’s reasoning on the proposal card that follows it, and on no later card', () => {
    const { patch, item } = fresh()
    land(patch, { type: 'reasoning', reasoning })
    expect(item().reasoning).toEqual([{ confirmationId: null, reasoning }])
    land(patch, card('cf1'))
    expect(item().reasoning).toEqual([{ confirmationId: 'cf1', reasoning }])
    land(patch, card('cf2'))
    expect(item().reasoning).toEqual([{ confirmationId: 'cf1', reasoning }])
  })

  it('lets a newer round’s reasoning replace one still waiting, and keeps the cards’ own', () => {
    const { patch, item } = fresh()
    const later = { ...reasoning, proposing: 'Move the port instead.' }
    land(patch, { type: 'reasoning', reasoning })
    land(patch, card('cf1'))
    land(patch, { type: 'reasoning', reasoning: { ...reasoning, proposing: 'stale' } })
    land(patch, { type: 'reasoning', reasoning: later })
    land(patch, card('cf2'))
    expect(item().reasoning).toEqual([
      { confirmationId: 'cf1', reasoning },
      { confirmationId: 'cf2', reasoning: later }
    ])
  })

  it('leaves the item as it is when a card arrives with no reasoning waiting', () => {
    const { patch, item } = fresh()
    applyEvent(patch, card('cf1'))
    const before = item()
    applyReasoningFrame(patch, card('cf1'))
    expect(item()).toBe(before)
  })
})

describe('turnToReasonedItem', () => {
  const turn = (role: SolTurn['role'], attrs: SolTurn['attrs']): SolTurn => ({
    id: 't1',
    conversation_id: 'c1',
    role,
    content: 'The IMU is at 0x4A.',
    attrs,
    created_at: ''
  })

  it('reads the stored answer source and budget ceiling back onto the item', () => {
    const item = turnToReasonedItem(
      turn('assistant', {
        answer_source: 'graph',
        sources: ['config', 'telemetry'],
        citations: ['[config:imu]'],
        budget_reached: { limit: 'web_searches', used: 1, cap: 1 }
      })
    )
    expect(item.answerSource).toEqual({ source: 'graph', sources: ['config', 'telemetry'] })
    expect(item.budgetReached).toEqual({ limit: 'web_searches', used: 1, cap: 1 })
    expect(item).toMatchObject({ id: 't1', role: 'assistant', content: 'The IMU is at 0x4A.' })
  })

  it("restores the reply's citations, their names and its picture cards (SOLUSDEV-330)", () => {
    const id = '01a239b0-4f81-7edd-8e92-a450a419c916'
    const token = `[entity:${id}]`
    const item = turnToReasonedItem(
      turn('assistant', {
        citations: [token],
        citation_labels: { [token]: 'camera-adapter', '[entity:other]': 'never cited' },
        artifacts: [
          {
            artifact_id: 'a1',
            uri: '/api/v1/projects/p1/artifacts/a1/content',
            media_type: 'image/png',
            title: 'camera-adapter (board3d)',
            source_tool: 'render_view',
            summary: 'A labelled board3d render by the kicad renderer.',
            model_entity_id: id
          },
          { artifact_id: 7 },
          'junk'
        ]
      })
    )
    expect(item.citations).toEqual([token])
    expect(item.citationLabels).toEqual({ [token]: 'camera-adapter' })
    expect(item.artifacts).toHaveLength(1)
    expect(item.artifacts?.[0]).toMatchObject({
      artifactId: 'a1',
      mediaType: 'image/png',
      modelEntityId: id,
      filedTo: null
    })
  })

  it('ignores stored citations and artifacts that do not validate', () => {
    const item = turnToReasonedItem(
      turn('assistant', { citations: [1, 2], citation_labels: 'x', artifacts: { a: 1 } })
    )
    expect(item.citations).toEqual([])
    expect(item.citationLabels ?? {}).toEqual({})
    expect(item.artifacts).toEqual([])
  })

  it('reads a stored answer source that carries no fact sources as none', () => {
    const item = turnToReasonedItem(turn('assistant', { answer_source: 'graph' }))
    expect(item.answerSource).toEqual({ source: 'graph', sources: [] })
  })

  it('keeps the research sources the earlier reader already attached', () => {
    const item = turnToReasonedItem(
      turn('assistant', {
        research_sources: {
          call_id: 'c1',
          question: 'OV9281 supply',
          cached: false,
          searches: 1,
          pages: 1,
          sources: [{ url: 'https://docs.example.com/ov9281', title: 'OV9281', fetched: true }]
        }
      })
    )
    expect(item.researchSources?.sources).toHaveLength(1)
    expect(item.answerSource).toBeUndefined()
  })

  it('shows nothing it cannot prove — a malformed stored value is left off, not half shown', () => {
    const item = turnToReasonedItem(
      turn('assistant', {
        answer_source: 7,
        sources: ['config'],
        budget_reached: { limit: 'tool_calls', used: -1, cap: 24 }
      })
    )
    expect(item).not.toHaveProperty('answerSource')
    expect(item).not.toHaveProperty('budgetReached')
  })

  it('adds neither key to a turn that carries no such attrs', () => {
    const item = turnToReasonedItem(turn('user', {}))
    expect(item).not.toHaveProperty('answerSource')
    expect(item).not.toHaveProperty('budgetReached')
  })
})

describe('decidedContent — SOLUSDEV-330', () => {
  const withCard = (tool: string): ChatItem => ({
    ...blankItem('a', 'assistant', 'Waiting for your approval.'),
    confirmations: [{ confirmationId: 'c1', tool, summary: 's', preview: [] }]
  })

  it('shows the stored outcome line for an approved action, not a client-only note', () => {
    const content = decidedContent(withCard('onshape_fs.test_feature'), 'c1', 'approve')
    expect(content).toBe(
      'Waiting for your approval.\n\nonshape_fs.test_feature → approved by you and applied ok'
    )
    expect(content).not.toMatch(/Approval update/)
  })

  it('shows the stored line for a rejection', () => {
    expect(decidedContent(withCard('machine.read_file'), 'c1', 'reject')).toBe(
      'Waiting for your approval.\n\nmachine.read_file → rejected by you; nothing was applied'
    )
  })

  it('leaves a command approval to its exit-status strip', () => {
    expect(decidedContent(withCard('code.exec'), 'c1', 'approve')).toMatch(
      /code\.exec approval recorded/
    )
  })

  it('keeps a restored approvals item to its one line', () => {
    const restored = { ...withCard('onshape_fs.test_feature'), id: 'approvals-1' }
    expect(decidedContent(restored, 'c1', 'approve')).toBe('Approval recorded.')
  })
})
