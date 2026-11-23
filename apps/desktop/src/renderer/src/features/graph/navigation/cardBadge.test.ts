// SOLUSDEV-326 P4 (Design B5): one badge per canvas card.
import { expect, it } from 'vitest'
import { cardBadge, isBoardPart } from './cardBadge'

it('gives a node one badge: source changed, then brain, then live', () => {
  expect(cardBadge({ sourceChanged: true, brain: true, live: true })).toBe('source changed')
  expect(cardBadge({ brain: true, live: true })).toBe('brain')
  expect(cardBadge({ live: true })).toBe('live')
  expect(cardBadge({})).toBeNull()
})

it('treats a part with attrs.design as a board brain; source changed still wins', () => {
  const board = { type: 'part', properties: { design: { component_id: 'c1' } } }
  expect(isBoardPart(board)).toBe(true)
  expect(isBoardPart({ type: 'part', properties: {} })).toBe(false)
  expect(isBoardPart({ type: 'part' })).toBe(false)
  expect(isBoardPart({ type: 'component', properties: { design: {} } })).toBe(false)
  expect(cardBadge({ brain: isBoardPart(board), live: true })).toBe('brain')
  expect(cardBadge({ sourceChanged: true, brain: isBoardPart(board) })).toBe('source changed')
})
