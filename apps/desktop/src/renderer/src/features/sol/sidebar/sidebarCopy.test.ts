// SOLUSDEV-327 — the sidebar's per-screen tag, greeting, chips and placeholder (sol-sidebar.md §6).
import { describe, expect, it } from 'vitest'
import { MAX_TAG_NAME, sidebarCopy } from './sidebarCopy'

describe('sidebarCopy', () => {
  it('names the workspace and its focused node', () => {
    const copy = sidebarCopy('workspace', 'imu')
    expect(copy.tag).toBe('WORKSPACE · imu')
    expect(copy.placeholder).toBe('Ask about the workspace')
    expect(copy.suggestions.length).toBeGreaterThan(0)
  })

  it('shows only the screen when nothing is focused', () => {
    expect(sidebarCopy('workspace', null).tag).toBe('WORKSPACE')
  })

  it('ignores focus outside the workspace', () => {
    expect(sidebarCopy('bench', 'imu').tag).toBe('LIVE BENCH · sees the bench')
    expect(sidebarCopy('hardware', 'imu').tag).toBe('HARDWARE')
  })

  it('gives the Hardware screen its own copy', () => {
    const copy = sidebarCopy('hardware', 'imu')
    expect(copy.tag).toBe('HARDWARE')
    expect(copy.greeting).toMatch(/^SOL sees what is plugged into this computer\./)
    expect(copy.suggestions).toContain('What is plugged in?')
    expect(copy.placeholder).toBe('Ask SOL, or tell it what you have')
  })

  it('caps a long focused name', () => {
    const tag = sidebarCopy('workspace', 'x'.repeat(80)).tag
    expect(tag).toBe(`WORKSPACE · ${'x'.repeat(MAX_TAG_NAME - 1)}…`)
  })

  it('collapses whitespace and control characters in the name', () => {
    expect(sidebarCopy('workspace', ' imu\n\tdriver ').tag).toBe('WORKSPACE · imu driver')
    expect(sidebarCopy('workspace', '   ').tag).toBe('WORKSPACE')
  })

  it('strips bidi overrides and invisible format characters', () => {
    expect(sidebarCopy('workspace', 'imu\u202Egpj.exe\u200B').tag).toBe('WORKSPACE · imugpj.exe')
    expect(sidebarCopy('workspace', '\u2066\u200F').tag).toBe('WORKSPACE')
  })

  it('caps by code point, never splitting a surrogate pair', () => {
    const tag = sidebarCopy('workspace', '🤖'.repeat(40)).tag
    expect(tag).toBe(`WORKSPACE · ${'🤖'.repeat(MAX_TAG_NAME - 1)}…`)
  })

  it('gives screens without their own copy a plain greeting and no chips', () => {
    const copy = sidebarCopy('billing', null)
    expect(copy.tag).toBe('BILLING')
    expect(copy.greeting).toBe('Ask SOL about this project.')
    expect(copy.suggestions).toEqual([])
    expect(copy.placeholder).toBe('Ask SOL anything')
  })

  it('labels detail routes', () => {
    expect(sidebarCopy('alert', null).tag).toBe('ALERT')
    expect(sidebarCopy('ext-page', null).tag).toBe('EXTENSION')
  })
})

// SOLUSDEV-330 P2 — the Live Bench's copy (sol-sidebar.md §6, live-bench.md §12 state 1).
describe('sidebarCopy on Live Bench', () => {
  const TAG = 'LIVE BENCH · sees the bench'
  const PLACEHOLDER = 'Ask SOL about anything on the bench'
  const SUGGESTIONS = ['What should I test first?', 'What can I put on the bench?']

  it('tells the bench what SOL sees and what to ask', () => {
    const copy = sidebarCopy('bench', null)
    expect(copy.tag).toBe(TAG)
    expect(copy.placeholder).toBe(PLACEHOLDER)
    expect(copy.suggestions).toEqual(SUGGESTIONS)
  })

  it('greets an empty bench with how to start, and a bench with something on it openly', () => {
    const start =
      'Nothing is on the bench yet. Press the plus to add hardware you have onboarded, ' +
      'a CAD node, a Simulation scene or a recording.'
    const ask = 'Ask SOL about anything on the bench.'
    expect(sidebarCopy('bench', null, { empty: true }).greeting).toBe(start)
    expect(sidebarCopy('bench', null, { empty: false }).greeting).toBe(ask)
    // Not told what is on the bench, it promises nothing about an empty one.
    expect(sidebarCopy('bench', null).greeting).toBe(ask)
  })

  it('keeps its tag, placeholder and two suggestions whatever is on the bench', () => {
    for (const bench of [{ empty: true }, { empty: false }]) {
      const copy = sidebarCopy('bench', null, bench)
      expect(copy.tag).toBe(TAG)
      expect(copy.placeholder).toBe(PLACEHOLDER)
      expect(copy.suggestions).toEqual(SUGGESTIONS)
    }
  })

  it('keeps the bench state away from every other screen', () => {
    expect(sidebarCopy('workspace', null, { empty: true })).toEqual(sidebarCopy('workspace', null))
    expect(sidebarCopy('hardware', null, { empty: true })).toEqual(sidebarCopy('hardware', null))
  })
})
