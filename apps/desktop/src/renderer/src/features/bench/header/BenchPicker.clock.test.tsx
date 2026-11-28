// SOLUSDEV-330 lint lane L2: the picker's rows read a clock moved once a second (no clock read
// while rendering): an open list's `Last seen` word moves on with the time, with no new props.
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchItem, PartView } from '../benchScreen.types'
import { benchParts } from '../layout/benchBoardModel'
import { BenchPicker, type BenchPickerProps } from './BenchPicker'

const BPC_NOW = Date.parse('2026-11-24T12:00:00Z')

const bpcProbe: PartView = {
  entity_id: 'probe',
  name: 'probe',
  model: null,
  root_id: 'probe',
  robot_id: null,
  robot_name: null,
  robot_in_graph: null,
  in_graph: true,
  plain: false,
  device_keys: [],
  channels: [],
  limits: [],
  bands: [],
  status: { kind: 'last_seen', at: new Date(BPC_NOW - 30_000).toISOString(), session_id: null },
  subassembly: null,
  cad_node_id: null,
  truncated: false
}

function bpcProps(): BenchPickerProps {
  const items: BenchItem[] = [{ id: 'probe', kind: 'part', via: 'menu', added_at: 1 }]
  return {
    items,
    views: [bpcProbe],
    parts: benchParts({ items }, [bpcProbe], []).parts,
    sessions: [],
    findingsByPart: new Map(),
    onChoose: vi.fn(),
    onTakeOff: vi.fn(),
    onTakeOffPart: vi.fn()
  }
}

beforeEach(() => {
  vi.useFakeTimers({ now: BPC_NOW })
})
afterEach(() => {
  vi.useRealTimers()
})

describe('BenchPicker: the rows clock', () => {
  it("moves an open list's Last seen word on with the time, with no new props", () => {
    render(<BenchPicker {...bpcProps()} />)
    fireEvent.click(screen.getByRole('button', { name: 'probe' }))
    const list = screen.getByRole('dialog', { name: 'probe' })
    expect(within(list).getAllByRole('listitem')[0]).toHaveTextContent('Last seen just now')

    act(() => {
      vi.advanceTimersByTime(60_000)
    })

    const after = screen.getByRole('dialog', { name: 'probe' })
    expect(within(after).getAllByRole('listitem')[0]).toHaveTextContent('Last seen 1 minute ago')
  })
})
