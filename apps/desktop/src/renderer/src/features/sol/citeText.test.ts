// SOLUSDEV-330: verified, named tokens become pill links; nothing else in the prose can.
import { describe, expect, it } from 'vitest'
import { CITE_SCHEME, citeIndex, markCitations } from './citeText'

const TOKEN = '[entity:01a239b0-4f81-7edd-8e92-a450a419c916]'

describe('markCitations', () => {
  it('turns a named, verified token into a pill link and drops every other token', () => {
    const out = markCitations(`${TOKEN} Shown, not [entity:x1] or [finding:f9].`, [TOKEN], {
      [TOKEN]: 'camera-adapter'
    })
    expect(out).toBe(`[camera\\-adapter](${CITE_SCHEME}0) Shown, not or.`)
  })

  it('keeps a synced name literal: its markdown punctuation is escaped', () => {
    const out = markCitations(TOKEN, [TOKEN], { [TOKEN]: '](javascript:x) *b* `c`' })
    expect(out).toBe(`[\\]\\(javascript:x\\) \\*b\\* \\\`c\\\`](${CITE_SCHEME}0)`)
  })

  it('defuses a model-written pill link and leaves ordinary links alone', () => {
    expect(markCitations('[x](solus-cite:0) [y](https://a.b)', [TOKEN], { [TOKEN]: 'n' })).toBe(
      '[x](solus-cite-0) [y](https://a.b)'
    )
  })

  it('reads only its own per-session scheme, with a bare digit index, as a pill', () => {
    expect(citeIndex(`${CITE_SCHEME}2`)).toBe(2)
    for (const href of [
      `${CITE_SCHEME}`,
      `${CITE_SCHEME}-1`,
      `${CITE_SCHEME}1e1`,
      'solus-cite:0'
    ]) {
      expect(citeIndex(href)).toBeNull()
    }
    expect(citeIndex(undefined)).toBeNull()
  })

  it('a model cannot write the scheme: it is unguessable per session', () => {
    expect(CITE_SCHEME).toMatch(/^solus-cite-[0-9a-f]{16}:$/)
  })

  it('escapes & so an entity reference in a synced name shows literally', () => {
    expect(markCitations(TOKEN, [TOKEN], { [TOKEN]: '&#91;x&lt;' })).toBe(
      `[\\&\\#91;x\\&lt;](${CITE_SCHEME}0)`
    )
  })
})
