// SOLUSDEV-330 P2 fixes round 2 (entry 215): every bench decoder that caps a string counts what
// the server counts, code points, so a name of emoji within the server's cap is never refused.
import { describe, expect, it } from 'vitest'
import { withinCodePoints } from './benchText'

const ROBOT = '\u{1F916}'

describe('withinCodePoints', () => {
  it('counts a character outside the basic plane as one', () => {
    expect(withinCodePoints(ROBOT.repeat(120), 120)).toBe(true)
    expect(withinCodePoints(ROBOT.repeat(121), 120)).toBe(false)
  })

  it('holds the lower bound, one by default', () => {
    expect(withinCodePoints('', 10)).toBe(false)
    expect(withinCodePoints('', 10, 0)).toBe(true)
    expect(withinCodePoints('ab', 10, 3)).toBe(false)
  })

  it('refuses a string past twice the cap in UTF-16 units before it is split, and a non-string', () => {
    expect(withinCodePoints('a'.repeat(241), 120)).toBe(false)
    expect(withinCodePoints(42, 120)).toBe(false)
    expect(withinCodePoints(null, 120)).toBe(false)
  })
})
