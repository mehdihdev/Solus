// SOLUSDEV-330: verified, named tokens become pill links; nothing else in the prose can.
import { describe, expect, it } from 'vitest'
import { citeIndex, markCitations } from './citeText'

const TOKEN = '[entity:01a239b0-4f81-7edd-8e92-a450a419c916]'

describe('markCitations', () => {
  it('turns a named, verified token into a pill link and drops every other token', () => {
    const out = markCitations(`${TOKEN} Shown, not [entity:x1] or [finding:f9].`, [TOKEN], {
      [TOKEN]: 'camera-adapter'
    })
    expect(out).toBe('[camera\\-adapter](solus-cite:0) Shown, not or.')
  })

  it('keeps a synced name literal: its markdown punctuation is escaped', () => {
    const out = markCitations(TOKEN, [TOKEN], { [TOKEN]: '](javascript:x) *b* `c`' })
    expect(out).toBe('[\\]\\(javascript:x\\) \\*b\\* \\`c\\`](solus-cite:0)')
  })

  it('defuses a model-written pill link and leaves ordinary links alone', () => {
    expect(markCitations('[x](solus-cite:0) [y](https://a.b)', [TOKEN], { [TOKEN]: 'n' })).toBe(
      '[x](solus-cite-0) [y](https://a.b)'
    )
  })

  it('reads only its own scheme as a pill index', () => {
    expect(citeIndex('solus-cite:2')).toBe(2)
    expect([citeIndex('solus-cite:-1'), citeIndex('solus-cite-0'), citeIndex(undefined)]).toEqual([
      null,
      null,
      null
    ])
  })
})
