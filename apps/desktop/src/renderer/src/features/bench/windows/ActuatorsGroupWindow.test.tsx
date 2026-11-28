// SOLUSDEV-330 P2-17: the Actuators window (live-bench.md §6, "Actuators"): tabs only with two or
// more groups, one signal select for every tile, tiles with a one-line state line and their tags,
// and `focusPart` selecting a part's tab and ringing its tile.
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { createRef } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Finding } from '../../../lib/api/findings'
import type { BenchDeviceRecent, BenchSignalSeries } from '../../../lib/api/resources'
import { BenchRealtimeContext, type BenchRealtimeData } from '../BenchRealtime'
import type { BenchPart, BenchWindowGroup, PartView } from '../benchScreen.types'
import type { PartCheck } from '../data/benchChecksApi'
import { benchSampleRing } from '../data/benchSampleRing'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import {
  ActuatorsGroupWindow,
  type ActuatorsGroupHandle,
  type ActuatorsGroupWindowProps
} from './ActuatorsGroupWindow'

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const ROOT = uuid(1)
const [SHOULDER, ELBOW, WRIST, GRIP, PAN] = [uuid(11), uuid(12), uuid(13), uuid(14), uuid(15)]
const NAMES: Record<string, string> = {
  [SHOULDER]: 'shoulder',
  [ELBOW]: 'elbow',
  [WRIST]: 'wrist',
  [GRIP]: 'grip',
  [PAN]: 'pan'
}

const view = (id: string): PartView => ({
  entity_id: id,
  name: NAMES[id],
  model: 'servo A',
  root_id: ROOT,
  robot_id: ROOT,
  robot_name: 'arm',
  robot_in_graph: true,
  in_graph: true,
  plain: false,
  device_keys: [`bus/${NAMES[id]}`],
  channels: ['position', 'current'].map((q) => ({
    name: `${NAMES[id]}.${q}`,
    unit: q === 'position' ? 'deg' : 'A',
    display: 'plot' as const,
    range: null,
    role: null,
    declared: true,
    live: false
  })),
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: null },
  subassembly: null,
  cad_node_id: null,
  truncated: false
})
const part = (id: string, i: number): BenchPart => ({
  partId: id,
  itemId: ROOT,
  addedAt: i + 1,
  view: view(id),
  kind: 'actuator'
})
const series = (signal: string, value: number): BenchSignalSeries => ({
  signal,
  points: [
    { timestamp: '2026-11-18T10:00:00Z', value: value - 1 },
    { timestamp: '2026-11-18T10:00:01Z', value }
  ]
})
/** The grip streams no current: one select still changes every tile that has the signal. */
const device = (id: string, i: number): BenchDeviceRecent => ({
  device_id: `bus/${NAMES[id]}`,
  resolved_entity_id: id,
  signals: [
    series(`${NAMES[id]}.position`, 10 * (i + 1)),
    ...(id === GRIP ? [] : [series(`${NAMES[id]}.current`, i + 0.5)])
  ]
})
const ALL = [SHOULDER, ELBOW, WRIST, GRIP, PAN]
const DEVICES = ALL.map(device)
const ONE_GROUP: BenchWindowGroup[] = [
  { id: null, name: 'Other', partIds: [SHOULDER, ELBOW, GRIP] }
]
const TWO_GROUPS: BenchWindowGroup[] = [
  { id: uuid(40), name: 'Arm', partIds: [SHOULDER, ELBOW, WRIST] },
  { id: null, name: 'Other', partIds: [GRIP, PAN] }
]
const FINDING = {
  id: 'fa',
  headline: 'elbow position drifts',
  subjects: [ELBOW],
  evidence: { channel: 'elbow.position' }
} as unknown as Finding

const realtime: BenchRealtimeData = {
  project: 'p1',
  ready: true,
  blocked: false,
  clock: 0,
  devices: DEVICES,
  receivedAt: 0,
  focused: null,
  events: [],
  eventsFailed: false
}

function renderGroup(props: Partial<ActuatorsGroupWindowProps> = {}): ReturnType<typeof vi.fn> {
  const onPick = vi.fn()
  const groups = props.groups ?? ONE_GROUP
  const ids = groups.flatMap((group) => group.partIds)
  render(
    <BenchRealtimeContext.Provider value={realtime}>
      <ActuatorsGroupWindow
        parts={ids.map((id) => part(id, ALL.indexOf(id)))}
        groups={groups}
        span={3}
        checks={new Map()}
        findingsByPart={new Map()}
        pick={undefined}
        onPick={onPick}
        mountedAt={0}
        {...props}
      />
    </BenchRealtimeContext.Provider>
  )
  return onPick
}

const tile = (id: string): HTMLElement => {
  const found = document.querySelector<HTMLElement>(`[data-bench-tile="${id}"]`)
  if (!found) throw new Error(`no tile for ${NAMES[id]}`)
  return found
}

beforeEach(() => {
  benchSampleRing.reset()
  benchSampleRing.ingest('scope', DEVICES, Date.now())
  act(() => {
    useBenchFindingFocusStore.getState().resetScope()
    useBenchFindingFocusStore.getState().setFindings([{ id: 'fa', at: 1 }])
  })
})

describe('ActuatorsGroupWindow: frame and tabs', () => {
  it('is titled by its parts and has no tabs with one group', () => {
    renderGroup()
    const region = screen.getByRole('region', { name: 'Actuators · 3' })
    expect(region).toHaveAttribute('data-kind', 'actuators')
    expect(within(region).getByText('actuators')).toHaveClass('bench-window__kind')
    expect(screen.queryByRole('tablist')).toBeNull()
    expect(region.querySelectorAll('[data-bench-tile]')).toHaveLength(3)
  })

  it('has a tab per group with two or more, the last Other', () => {
    renderGroup({ groups: TWO_GROUPS })
    expect(screen.getByRole('region', { name: 'Actuators · 5' })).toBeInTheDocument()
    const tabs = screen.getAllByRole('tab').map((tab) => tab.textContent)
    expect(tabs).toEqual(['Arm · 3', 'Other · 2'])
    expect(screen.getByRole('tab', { name: 'Arm · 3' })).toHaveAttribute('aria-selected', 'true')
    expect(document.querySelectorAll('[data-bench-tile]')).toHaveLength(3)
  })

  it('moves between tabs with the arrow keys', () => {
    renderGroup({ groups: TWO_GROUPS })
    const arm = screen.getByRole('tab', { name: 'Arm · 3' })
    fireEvent.keyDown(arm, { key: 'ArrowRight' })
    const other = screen.getByRole('tab', { name: 'Other · 2' })
    expect(other).toHaveAttribute('aria-selected', 'true')
    expect(other).toHaveFocus()
    expect(document.querySelectorAll('[data-bench-tile]')).toHaveLength(2)
    fireEvent.keyDown(other, { key: 'ArrowRight' })
    expect(screen.getByRole('tab', { name: 'Arm · 3' })).toHaveAttribute('aria-selected', 'true')
    fireEvent.keyDown(screen.getByRole('tab', { name: 'Arm · 3' }), { key: 'ArrowLeft' })
    expect(screen.getByRole('tab', { name: 'Other · 2' })).toHaveAttribute('aria-selected', 'true')
  })

  it('selects a part’s tab and rings its tile on focusPart', () => {
    const ref = createRef<ActuatorsGroupHandle>()
    renderGroup({ groups: TWO_GROUPS, ref })
    act(() => ref.current?.focusPart(PAN))
    expect(screen.getByRole('tab', { name: 'Other · 2' })).toHaveAttribute('aria-selected', 'true')
    expect(tile(PAN)).toHaveClass('bench-tile--ringed')
    expect(tile(GRIP)).not.toHaveClass('bench-tile--ringed')
  })
})

describe('ActuatorsGroupWindow: the select and the tiles', () => {
  it('has one signal select that changes every tile that has the signal', () => {
    const onPick = renderGroup()
    const select = screen.getByRole('combobox', { name: 'Signal for Actuators · 3' })
    expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual(['Position', 'Current'])
    expect(select).toHaveValue('position')
    expect(screen.getAllByRole('combobox')).toHaveLength(1)
    fireEvent.change(select, { target: { value: 'current' } })
    expect(onPick).toHaveBeenCalledWith('actuators', 'current')
  })

  it('shows the picked signal on every tile, and no data on a tile that lacks it', () => {
    renderGroup({ pick: 'current' })
    expect(tile(SHOULDER).querySelector('.bench-tile__value')).toHaveTextContent('0.5 A')
    expect(tile(ELBOW).querySelector('.bench-tile__value')).toHaveTextContent('1.5 A')
    expect(tile(GRIP).querySelector('.bench-tile__value')).toHaveTextContent('no data yet')
  })

  it('shows name, value, plot and a one-line state line with its full text in its title', () => {
    renderGroup()
    const elbow = tile(ELBOW)
    expect(within(elbow).getByText('elbow')).toHaveClass('bench-tile__name')
    expect(elbow.querySelector('.bench-tile__value')).toHaveTextContent('20°')
    expect(elbow.querySelector('.bench-plot')).not.toBeNull()
    const trace = elbow.querySelector('.bench-plot [data-trace]')
    expect(trace).toHaveAttribute('viewBox', '0 0 120 28')
    expect(trace).toHaveAttribute('preserveAspectRatio', 'none')
    const state = within(elbow).getByText('position · no limit set')
    expect(state).toHaveAttribute('title', 'position · no limit set')
  })

  it('gives a tile with a finding its tag and the finding class', () => {
    renderGroup({ findingsByPart: new Map([[ELBOW, [FINDING]]]) })
    expect(tile(ELBOW)).toHaveClass('bench-tile--finding')
    expect(within(tile(ELBOW)).getByRole('button', { name: 'Finding F1' })).toBeInTheDocument()
    expect(within(tile(ELBOW)).getByText('elbow position drifts')).toHaveClass(
      'bench-window__state'
    )
    expect(tile(SHOULDER)).not.toHaveClass('bench-tile--finding')
  })

  it('shows three tags and +N on a tile and in the header with eight findings (entry 234)', () => {
    const eight = Array.from({ length: 8 }, (_, i) => ({ ...FINDING, id: `f${i + 1}` }))
    act(() => {
      useBenchFindingFocusStore.getState().resetScope()
      useBenchFindingFocusStore.getState().setFindings(eight.map(({ id }, at) => ({ id, at })))
    })
    renderGroup({ findingsByPart: new Map([[ELBOW, eight]]) })
    const head = tile(ELBOW).querySelector<HTMLElement>('.bench-tile__head')
    if (!head) throw new Error('no tile head')
    const tagsOf = (el: Element): (string | null)[] =>
      [...el.querySelectorAll('.finding-tag')].map((t) => t.textContent)
    expect(tagsOf(head)).toEqual(['F1', 'F2', 'F3'])
    expect(within(head).getByRole('img', { name: '5 more findings' })).toHaveTextContent('+5')
    expect(within(head).getByText('elbow')).toHaveClass('bench-tile__name')
    const header = document.querySelector('.bench-window__header')
    if (!header) throw new Error('no window header')
    expect(tagsOf(header)).toEqual(['F1', 'F2', 'F3'])
  })

  it('puts a tile’s tags on their own line under its name, so the name keeps the tile’s width (entry 307)', () => {
    const css = fs.readFileSync(
      path.join(path.dirname(fileURLToPath(import.meta.url)), 'benchWindows.css'),
      'utf8'
    )
    const rule = (selector: string): string => {
      const at = css.indexOf(`${selector} {`)
      return at < 0 ? '' : css.slice(at, css.indexOf('}', at))
    }
    expect(rule('.bench-tile__head')).toContain('flex-wrap: wrap;')
    // The name fills the head's line and never shrinks for the tags: they wrap under it.
    expect(rule('.bench-tile__head > .bench-tile__name')).toContain('flex: 0 0 100%;')
  })
})

describe('ActuatorsGroupWindow: a tile says only what is true', () => {
  it('draws no value and no plot on a tile whose part has no such signal at all', () => {
    const positionOnly = view(GRIP)
    const grip: BenchPart = {
      ...part(GRIP, 3),
      view: {
        ...positionOnly,
        channels: positionOnly.channels.filter((c) => c.name.endsWith('.position'))
      }
    }
    renderGroup({ parts: [part(SHOULDER, 0), grip], pick: 'current' })
    expect(within(tile(GRIP)).getByText('grip')).toHaveClass('bench-tile__name')
    expect(tile(GRIP).querySelector('.bench-tile__value')).toBeNull()
    expect(tile(GRIP).querySelector('.bench-plot')).toBeNull()
    expect(tile(GRIP)).not.toHaveTextContent('no data yet')
    expect(tile(SHOULDER).querySelector('.bench-tile__value')).toHaveTextContent('0.5 A')
  })

  it.each([
    [false, 'position · not checked yet'],
    [true, 'position · in range']
  ])('reads a judged tile with the findings known %s as %s', (findingsKnown, line) => {
    const limit = {
      slot: 'limit' as const,
      quantity: 'position',
      channel: null,
      lo: -90,
      hi: 90,
      hz: null,
      unit: 'deg',
      source: 'config' as const
    }
    const limited: BenchPart = { ...part(ELBOW, 1), view: { ...view(ELBOW), limits: [limit] } }
    const check: PartCheck = {
      part_id: ELBOW,
      root_id: ROOT,
      channels: [],
      references: [
        {
          channel: 'elbow.position',
          quantity: 'position',
          slot: 'limit',
          source: 'config',
          judged: true
        }
      ],
      unmet: [],
      dropped: { off_unit: [], future: [] },
      rules_skipped: 0,
      truncated: false
    }
    renderGroup({ parts: [limited], checks: new Map([[ELBOW, check]]), findingsKnown })
    expect(within(tile(ELBOW)).getByText(line)).toHaveClass('bench-window__state')
  })
})
