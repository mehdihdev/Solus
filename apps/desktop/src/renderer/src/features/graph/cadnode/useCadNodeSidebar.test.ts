// The CAD node panel's hook (SOLUSDEV-330 P8-19, spec 1.17): which entity is a CAD node, its
// header label, and "Show on Live Bench", which queues the node as a `cad` item for the bench
// and then opens it, as the robot panel's handler does.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, renderHook, screen } from '@testing-library/react'
import type { ReactElement } from 'react'
import type { Entity } from '../../../lib/api/resources'
import { useShellStore } from '../../workspace/shellStore'
import { cadNodeLabel, isCadNode, useCadNodeSidebar } from './useCadNodeSidebar'

const getTwin = vi.hoisted(() => vi.fn())
vi.mock('../../bench/twin/twinApi', () => ({ getTwin }))

const cad = (over: Partial<Entity> = {}): Entity => ({
  id: 'asm',
  type: 'part',
  domain: 'mechanical',
  name: 'Arm assembly',
  source_key: 'cad:asm',
  source_id: 's1',
  origin: 'connector',
  properties: { is_assembly: true },
  ...over
})

beforeEach(() => {
  vi.clearAllMocks()
  useShellStore.getState().reset()
  getTwin.mockReturnValue(new Promise(() => undefined))
})

describe('isCadNode', () => {
  it('takes a connector-written mechanical part with a source', () => {
    expect(isCadNode(cad())).toBe(true)
  })

  it.each<[string, Partial<Entity>]>([
    ['another type', { type: 'physical_robot' }],
    ['another domain', { domain: 'software' }],
    ['no source', { source_id: null }],
    ['an absent source', { source_id: undefined }],
    ['a manual node', { origin: 'manual' }],
    ['no origin', { origin: undefined }]
  ])('refuses %s', (_, over) => {
    expect(isCadNode(cad(over))).toBe(false)
  })
})

describe('cadNodeLabel', () => {
  it('names an assembly and a part', () => {
    expect(cadNodeLabel(cad())).toBe('CAD · ASSEMBLY')
    expect(cadNodeLabel(cad({ properties: { is_assembly: false } }))).toBe('CAD · PART')
    expect(cadNodeLabel(cad({ properties: undefined }))).toBe('CAD · PART')
  })
})

describe('useCadNodeSidebar', () => {
  it('labels a CAD node only', () => {
    const { result } = renderHook(() => useCadNodeSidebar('p1', new Map(), vi.fn()))
    expect(result.current.labelOf(cad())).toBe('CAD · ASSEMBLY')
    expect(result.current.labelOf(cad({ origin: 'manual' }))).toBeNull()
  })

  it('queues the node as a cad item, then opens the bench', () => {
    const order: string[] = []
    const onOpenBench = vi.fn(() => {
      order.push(`open:${JSON.stringify(useShellStore.getState().benchAdd)}`)
    })
    const { result } = renderHook(() => useCadNodeSidebar('p1', new Map(), vi.fn(), onOpenBench))
    render(result.current.renderSidebar(cad()) as ReactElement)
    fireEvent.click(screen.getByRole('button', { name: 'Show on Live Bench' }))
    expect(onOpenBench).toHaveBeenCalledTimes(1)
    expect(order).toEqual([`open:${JSON.stringify([{ id: 'asm', kind: 'cad' }])}`])
  })

  it('draws no Live Bench section without a way to open the bench', () => {
    const { result } = renderHook(() => useCadNodeSidebar('p1', new Map(), vi.fn()))
    render(result.current.renderSidebar(cad()) as ReactElement)
    expect(screen.queryByRole('button', { name: 'Show on Live Bench' })).toBeNull()
    expect(useShellStore.getState().benchAdd).toEqual([])
  })

  it('keeps its functions stable across renders with the same inputs', () => {
    const findings = new Map()
    const onReveal = vi.fn()
    const { result, rerender } = renderHook(() => useCadNodeSidebar('p1', findings, onReveal))
    const first = result.current
    rerender()
    expect(result.current.renderSidebar).toBe(first.renderSidebar)
    expect(result.current.labelOf).toBe(first.labelOf)
  })
})
