// SOLUSDEV-330 P2 fixes: a picker row keeps its name and `Take off the bench` in view with many
// findings (entry 234: three tags and `+N`), and a robot row opens to its parts in natural order
// (entry 237).
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchItem, PartView } from '../benchScreen.types'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { benchParts } from '../layout/benchBoardModel'
import { BenchPicker, type BenchPickerProps } from './BenchPicker'

const ARM = 'arm'

const view = (id: string, name: string): PartView => ({
  entity_id: id,
  name,
  model: null,
  root_id: ARM,
  robot_id: ARM,
  robot_name: 'Fake arm',
  robot_in_graph: true,
  in_graph: true,
  plain: false,
  device_keys: [],
  channels: [],
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: 's1' },
  subassembly: null,
  cad_node_id: null,
  truncated: false
})

const ITEMS: BenchItem[] = [{ id: ARM, kind: 'robot', via: 'menu', added_at: 1 }]

function props(views: PartView[], extra: Partial<BenchPickerProps> = {}): BenchPickerProps {
  return {
    items: ITEMS,
    views,
    parts: benchParts({ items: ITEMS }, views, []).parts,
    sessions: [],
    findingsByPart: new Map(),
    onChoose: vi.fn(),
    onTakeOff: vi.fn(),
    onTakeOffPart: vi.fn(),
    ...extra
  }
}

const EIGHT = Array.from({ length: 8 }, (_, i) => ({ id: `f${i + 1}` }))

beforeEach(() => {
  act(() => {
    useBenchFindingFocusStore.getState().resetScope()
    useBenchFindingFocusStore.getState().setFindings(EIGHT.map(({ id }, at) => ({ id, at })))
  })
})

const openList = (): HTMLElement => {
  fireEvent.click(screen.getByRole('button', { name: 'Fake arm' }))
  return screen.getByRole('dialog', { name: 'Fake arm' })
}

describe('BenchPicker: a row with many findings (entry 234)', () => {
  it('shows F1 F2 F3 and +5, with the name and the take-off button in the row', () => {
    const views = [view('s1', 'servo 1'), view('s2', 'servo 2')]
    const findingsByPart = new Map([
      ['s1', EIGHT.slice(0, 5)],
      ['s2', EIGHT.slice(3)]
    ])
    render(<BenchPicker {...props(views, { findingsByPart })} />)
    const line = openList().querySelector<HTMLElement>('.bench-picker__line')
    if (!line) throw new Error('no row line')
    const tags = [...line.querySelectorAll('.finding-tag')].map((tag) => tag.textContent)
    expect(tags).toEqual(['F1', 'F2', 'F3'])
    expect(within(line).getByRole('img', { name: '5 more findings' })).toHaveTextContent('+5')
    expect(within(line).getByRole('button', { name: 'Fake arm' })).toBeInTheDocument()
    expect(within(line).getByRole('button', { name: 'Take off the bench' })).toBeInTheDocument()
  })

  it('never lets the name or the take-off button shrink below their content', () => {
    const css = fs.readFileSync(
      path.join(path.dirname(fileURLToPath(import.meta.url)), '../windows/benchWindows.css'),
      'utf8'
    )
    const rule = (selector: string): string => {
      const at = css.indexOf(`${selector} {`)
      return at < 0 ? '' : css.slice(at, css.indexOf('}', at))
    }
    expect(rule('.bench-picker__line')).toContain('flex-wrap: wrap;')
    expect(rule('.bench-picker__line > .bench-picker__name')).toContain('flex: 1 0 auto;')
    expect(rule('.bench-picker__line > .bench-picker__off')).toContain('flex: none;')
  })

  it('keeps a long name on the line of its status ring: the name leaves room for the ring and the gap', () => {
    const here = path.dirname(fileURLToPath(import.meta.url))
    const read = (file: string): string => fs.readFileSync(path.join(here, file), 'utf8')
    const rule = (css: string, selector: string): string => {
      const at = css.indexOf(`${selector} {`)
      return at < 0 ? '' : css.slice(at, css.indexOf('}', at))
    }
    const header = read('benchHeader.css')
    // The ring is 8 px wide and the line's items are 6 px apart (header/benchHeader.css).
    expect(rule(header, '.bench-picker__ring')).toContain('width: 8px;')
    expect(rule(header, '.bench-picker__line')).toContain('gap: 6px;')
    const name = rule(
      read('../windows/benchWindows.css'),
      '.bench-picker__line > .bench-picker__name'
    )
    expect(name).toContain('max-width: calc(100% - 8px - 6px);')
  })
})

describe('BenchPicker: a robot row opens to its parts in natural order (entry 237)', () => {
  it('lists servo 1, servo 2, servo 10 whatever order the part views came in', () => {
    const connected = { kind: 'connected' as const, at: null, session_id: 's1' }
    const off = { kind: 'not_connected' as const, at: null, session_id: null }
    const views = [
      { ...view('s10', 'servo 10'), status: connected },
      { ...view('s2', 'servo 2'), status: off },
      { ...view('s1', 'servo 1'), status: connected }
    ]
    render(<BenchPicker {...props(views)} />)
    const list = openList()
    fireEvent.click(within(list).getByRole('button', { name: '2 of 3 connected' }))
    const names = [...list.querySelectorAll('.bench-picker__parts .bench-picker__name')]
    expect(names.map((name) => name.textContent)).toEqual(['servo 1', 'servo 2', 'servo 10'])
  })
})
