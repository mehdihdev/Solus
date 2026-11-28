// SOLUSDEV-330 P2-09: the finding tag rule (live-bench.md Appendix B, spec 1.10).
import { describe, expect, it } from 'vitest'
import type { FindingTagName } from '../benchScreen.types'
import { assignFindingTags } from './findingTags'

const asObject = (tags: ReadonlyMap<string, FindingTagName>): Record<string, string> =>
  Object.fromEntries(tags)

describe('assignFindingTags', () => {
  it('tags are stable in time order: at ascending, ties by id', () => {
    const tags = assignFindingTags([
      { id: 'c', at: 30 },
      { id: 'b', at: 10 },
      { id: 'a', at: 10 }
    ])
    expect(asObject(tags)).toEqual({ a: 'F1', b: 'F2', c: 'F3' })
  })

  it('with previous, existing ids keep their tag and a new earlier-dated finding takes the next number', () => {
    const previous = new Map<string, FindingTagName>([
      ['x', 'F1'],
      ['y', 'F2']
    ])
    const tags = assignFindingTags(
      [
        { id: 'y', at: 50 },
        { id: 'x', at: 40 },
        { id: 'early', at: 1 }
      ],
      previous
    )
    expect(asObject(tags)).toEqual({ x: 'F1', y: 'F2', early: 'F3' })
  })

  it('several new ids take the next numbers in their time order', () => {
    const previous = new Map<string, FindingTagName>([['x', 'F4']])
    const tags = assignFindingTags(
      [
        { id: 'n2', at: 20 },
        { id: 'n1', at: 10 },
        { id: 'x', at: 0 }
      ],
      previous
    )
    expect(asObject(tags)).toEqual({ x: 'F4', n1: 'F5', n2: 'F6' })
  })

  it('a removed id frees nothing: its tag is kept and its number never reused', () => {
    const previous = new Map<string, FindingTagName>([
      ['a', 'F1'],
      ['b', 'F2']
    ])
    const tags = assignFindingTags(
      [
        { id: 'a', at: 1 },
        { id: 'c', at: 2 }
      ],
      previous
    )
    expect(tags.get('c')).toBe('F3')
    expect(tags.get('b')).toBe('F2')
  })

  it('no previous restarts at F1', () => {
    const tags = assignFindingTags([{ id: 'z', at: 99 }])
    expect(tags.get('z')).toBe('F1')
  })

  it('an empty list gives no tags and never touches the previous map', () => {
    const previous = new Map<string, FindingTagName>([['a', 'F1']])
    expect(assignFindingTags([]).size).toBe(0)
    const kept = assignFindingTags([], previous)
    expect(asObject(kept)).toEqual({ a: 'F1' })
    expect(kept).not.toBe(previous)
    expect(asObject(previous)).toEqual({ a: 'F1' })
  })

  it('a duplicate id is tagged once', () => {
    const tags = assignFindingTags([
      { id: 'a', at: 1 },
      { id: 'a', at: 2 }
    ])
    expect(asObject(tags)).toEqual({ a: 'F1' })
  })
})
