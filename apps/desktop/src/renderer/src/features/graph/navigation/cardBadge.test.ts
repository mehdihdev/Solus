// SOLUSDEV-326 P4 (Design B5): one badge per canvas card.
import { expect, it } from 'vitest'
import { cardBadge } from './cardBadge'

it('gives a node one badge: source changed, then brain, then live', () => {
  expect(cardBadge({ sourceChanged: true, brain: true, live: true })).toBe('source changed')
  expect(cardBadge({ brain: true, live: true })).toBe('brain')
  expect(cardBadge({ live: true })).toBe('live')
  expect(cardBadge({})).toBeNull()
})
