// SOLUSDEV-250 P5 — a card carries its domain for the stylesheet and never prints its id.
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Entity } from '../../../lib/api/resources'
import { GraphCard } from './GraphCard'

const entity: Entity = {
  id: '0f9c2f2a-1111-4222-8333-444455556666',
  type: 'code_repo',
  name: 'firmware',
  domain: 'code',
  source_key: 'gh:1'
}

const base = {
  entity,
  point: { x: 0, y: 0 },
  offset: { x: 0, y: 0 },
  focused: false,
  childCount: 0,
  onSelect: vi.fn(),
  onEnter: vi.fn(),
  onBack: vi.fn(),
  onPreview: vi.fn(),
  onMove: vi.fn()
}

afterEach(() => {
  performance.clearMarks()
  performance.clearMeasures()
})

function mount(
  finding: { severity: 'info' | 'warning' | 'critical'; count: number } | null = null
): { onSelect: ReturnType<typeof vi.fn>; onMove: ReturnType<typeof vi.fn> } {
  const onSelect = vi.fn()
  const onMove = vi.fn()
  render(
    <GraphCard
      finding={finding}
      entity={entity}
      point={{ x: 0, y: 0 }}
      offset={{ x: 0, y: 0 }}
      focused={false}
      childCount={0}
      onSelect={onSelect}
      onEnter={vi.fn()}
      onBack={vi.fn()}
      onPreview={vi.fn()}
      onMove={onMove}
    />
  )
  return { onSelect, onMove }
}

describe('GraphCard', () => {
  // SOLUSDEV-320 P4-T3 — the badge carries the open count and the worst severity.
  it('shows a finding badge beside the domain dot only when findings are open', () => {
    const { unmount } = render(
      <GraphCard
        entity={entity}
        point={{ x: 0, y: 0 }}
        offset={{ x: 0, y: 0 }}
        focused={false}
        childCount={0}
        onSelect={vi.fn()}
        onEnter={vi.fn()}
        onBack={vi.fn()}
        onPreview={vi.fn()}
        onMove={vi.fn()}
      />
    )
    expect(document.querySelector('.graph-finding-badge')).toBeNull()
    unmount()
    mount({ severity: 'critical', count: 3 })
    const badge = document.querySelector('.graph-finding-badge')
    expect(badge).toHaveAttribute('data-severity', 'critical')
    expect(badge).toHaveTextContent('3')
    expect(badge).toHaveAttribute('title', '3 open findings, worst: critical')
    // The badge rides with the name; the domain dot is the header mark's tile.
    expect(badge?.closest('.graph-node-select')).not.toBeNull()
    expect(document.querySelector('.graph-node-mark .graph-domain-dot')).not.toBeNull()
    expect(screen.getByRole('button', { name: 'Select firmware' })).toBeInTheDocument()
  })

  it('exposes data-domain on the article and shows the name, not the id', () => {
    mount()
    const card = screen.getByTestId(`graph-node-${entity.id}`)
    expect(card).toHaveAttribute('data-domain', 'code')
    expect(card).toHaveTextContent('firmware')
    expect(card.textContent).not.toContain(entity.id)
  })

  it('hands its entity (not a closure) to select and its id to move — stable handlers memoise', () => {
    const { onSelect, onMove } = mount()
    fireEvent.click(screen.getByRole('button', { name: 'Select firmware' }))
    expect(onSelect).toHaveBeenCalledExactlyOnceWith(entity)
    fireEvent.keyDown(screen.getByRole('button', { name: 'Move firmware' }), { key: 'ArrowRight' })
    expect(onMove).toHaveBeenCalledExactlyOnceWith(entity.id, { x: 40, y: 0 })
    expect(performance.getEntriesByName('ws:select_clicked')).toHaveLength(1)
  })

  // Design template: header mark, mono meta line, footer count; Escape belongs to the navigator.
  it('leads with the Solus mark for .solus, a provider logo for an account anchor, else the domain dot', () => {
    const { rerender } = render(
      <GraphCard
        entity={{ ...entity, type: 'solus_config', name: '.solus' }}
        point={{ x: 0, y: 0 }}
        offset={{ x: 0, y: 0 }}
        focused={false}
        childCount={0}
        onSelect={vi.fn()}
        onEnter={vi.fn()}
        onBack={vi.fn()}
        onPreview={vi.fn()}
        onMove={vi.fn()}
      />
    )
    expect(document.querySelector('.graph-node-mark svg')).not.toBeNull()
    rerender(
      <GraphCard
        entity={{
          ...entity,
          type: 'integration_account',
          domain: 'integration',
          name: 'octocat',
          properties: { provider: 'github' }
        }}
        point={{ x: 0, y: 0 }}
        offset={{ x: 0, y: 0 }}
        focused={false}
        childCount={3}
        onSelect={vi.fn()}
        onEnter={vi.fn()}
        onBack={vi.fn()}
        onPreview={vi.fn()}
        onMove={vi.fn()}
      />
    )
    expect(document.querySelector('.graph-node-mark img')).not.toBeNull()
    expect(screen.getByText('integration account · github')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Zoom into octocat' })).toHaveTextContent('3 nodes')
    expect(screen.getByText('double-click to zoom')).toBeInTheDocument()
  })

  it('a leaf says so in the footer and shows its type on the meta line', () => {
    mount()
    expect(document.querySelector('.graph-node-mark .graph-domain-dot')).not.toBeNull()
    expect(screen.getByText('no nodes inside')).toBeInTheDocument()
    expect(screen.getByText('code repo')).toBeInTheDocument()
  })

  // SOLUSDEV-326 P4 (Design B5): one badge, last in the title row before the grip.
  it('puts its one badge in the title row, after the name and before the grip', () => {
    render(<GraphCard {...base} badge="brain" />)
    const heading = document.querySelector('.graph-node-heading')
    expect([...(heading?.children ?? [])].map((child) => child.className)).toEqual([
      'graph-node-mark',
      'graph-node-select',
      'graph-card-badge',
      'graph-node-drag'
    ])
    const badge = heading?.querySelector('.graph-card-badge')
    expect(badge).toHaveAttribute('data-badge', 'brain')
    expect(badge).toHaveTextContent('brain')
  })

  it('draws live as the word, and nothing without a badge', () => {
    const { rerender } = render(<GraphCard {...base} badge="live" />)
    expect(document.querySelector('.graph-card-badge[data-badge="live"]')).toHaveTextContent('live')
    rerender(<GraphCard {...base} badge={null} />)
    expect(document.querySelector('.graph-card-badge')).toBeNull()
  })

  // Design B1: a robot card is one line, not a grid of its parts.
  it("lets an owner's meta line stand in for its child chips", () => {
    const child = (id: string): { entity: Entity; childCount: number } => ({
      entity: { ...entity, id, name: id, type: 'part' },
      childCount: 0
    })
    render(
      <GraphCard
        {...base}
        childCount={2}
        childPreviews={[child('motor'), child('imu')]}
        meta="robot · 2 parts · connected"
      />
    )
    expect(screen.queryByRole('button', { name: /^Open / })).toBeNull()
    expect(document.querySelector('.graph-node-meta')).toHaveTextContent(
      'robot · 2 parts · connected'
    )
    expect(screen.getByRole('button', { name: 'Zoom into firmware' })).toHaveTextContent('2 nodes')
  })

  it('Escape on the card no longer navigates (the navigator owns it); ArrowLeft still does', () => {
    const onBack = vi.fn()
    render(
      <GraphCard
        entity={entity}
        point={{ x: 0, y: 0 }}
        offset={{ x: 0, y: 0 }}
        focused={false}
        childCount={0}
        onSelect={vi.fn()}
        onEnter={vi.fn()}
        onBack={onBack}
        onPreview={vi.fn()}
        onMove={vi.fn()}
      />
    )
    fireEvent.keyDown(screen.getByRole('button', { name: 'Select firmware' }), { key: 'Escape' })
    expect(onBack).not.toHaveBeenCalled()
    fireEvent.keyDown(screen.getByRole('button', { name: 'Select firmware' }), { key: 'ArrowLeft' })
    expect(onBack).toHaveBeenCalledOnce()
  })
})

// SOLUSDEV-321 P1-T6 — the entities SOL looked at glow. The class is the whole contract with the
// stylesheet, so a highlighted card keeps whatever else it is (focused, dragging).
describe('GraphCard highlight', () => {
  function cardWith(props: { highlighted?: boolean; focused?: boolean }): HTMLElement {
    render(
      <GraphCard
        entity={entity}
        point={{ x: 0, y: 0 }}
        offset={{ x: 0, y: 0 }}
        focused={props.focused ?? false}
        highlighted={props.highlighted}
        childCount={0}
        onSelect={vi.fn()}
        onEnter={vi.fn()}
        onBack={vi.fn()}
        onPreview={vi.fn()}
        onMove={vi.fn()}
      />
    )
    return screen.getByTestId(`graph-node-${entity.id}`)
  }

  it('is plain unless highlighted', () => {
    expect(cardWith({})).not.toHaveClass('graph-node-highlighted')
  })

  it('wears the glow class when highlighted, beside focused', () => {
    const card = cardWith({ highlighted: true, focused: true })
    expect(card).toHaveClass('graph-node', 'graph-node-focused', 'graph-node-highlighted')
  })

  it('has a stylesheet that glows without animation under prefers-reduced-motion', () => {
    const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), 'GraphCard.css'), 'utf8')
    expect(css).toMatch(/\.graph-node-highlighted\s*\{[^}]*outline:/)
    expect(css).toMatch(/\.graph-node-highlighted\s*\{[^}]*animation:\s*graph-node-glow/)
    const reduced = css.slice(css.indexOf('@media (prefers-reduced-motion: reduce)'))
    expect(reduced).toMatch(/\.graph-node-highlighted\s*\{[^}]*animation:\s*none/)
  })
})
