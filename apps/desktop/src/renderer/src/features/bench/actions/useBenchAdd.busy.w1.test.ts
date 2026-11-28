// SOLUSDEV-330 W1 ruling 6: a busy answer that names the program holding the port says the
// server's own sentence (fixed text it builds, with what to do); with no program named, the bench
// keeps its own line. A shown robot kept on the bench as Not connected follows the same rule.
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchItem, PartView } from '../benchScreen.types'
import { startBenchItem } from '../data/benchSessionStart'
import { useBenchLayoutStore } from '../layout/benchLayoutStore'
import { useBenchAdd, type BenchAdd } from './useBenchAdd'

vi.mock('../data/benchSessionStart', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../data/benchSessionStart')>()),
  startBenchItem: vi.fn()
}))
const start = vi.mocked(startBenchItem)

const PROJECT = '00000000-0000-4000-8000-000000009000'
const ARM = '00000000-0000-4000-8000-000000000010'
const SENSOR = '00000000-0000-4000-8000-000000000020'
const VIEWS = [
  { entity_id: SENSOR, root_id: SENSOR, name: 'load cell', robot_name: null, subassembly: null }
] as unknown as PartView[]
const SAID = 'screen is using this port. Close it, then try again.'
const store = useBenchLayoutStore
const items = (): BenchItem[] => store.getState().model.items
const mount = (): RenderHookResult<BenchAdd, unknown> =>
  renderHook(() =>
    useBenchAdd({ projectId: PROJECT, views: VIEWS, sessions: [], refetchViews: vi.fn() })
  )

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  store.getState().open({ email: null, projectId: 'reset' })
  store.getState().open({ email: 'ana@example.test', projectId: PROJECT })
})

describe('useBenchAdd: a busy answer that names a program', () => {
  it("says the server's sentence when a row names the program", async () => {
    start.mockResolvedValue({
      busy: [{ device_ref: 'usb_serial:A', holder: null, program: 'screen' }],
      message: SAID
    })
    const { result } = mount()
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))

    expect(items()).toEqual([])
    expect(result.current.error).toBe(SAID)
  })

  it('keeps its own line when no row names a program', async () => {
    start.mockResolvedValue({
      busy: [{ device_ref: 'usb_serial:A', holder: null, program: null }],
      message: 'usb_serial:A is busy: something else has it open.'
    })
    const { result } = mount()
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))

    expect(result.current.error).toBe('Something else is using usb_serial:A.')
  })

  it('keeps its own line when the sentence was past its bound', async () => {
    start.mockResolvedValue({
      busy: [{ device_ref: 'usb_serial:A', holder: null, program: 'screen' }],
      message: null
    })
    const { result } = mount()
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))

    expect(result.current.error).toBe('Something else is using usb_serial:A.')
  })

  it('a shown robot kept as Not connected says the same: the sentence, else its own line', async () => {
    start.mockResolvedValueOnce({
      busy: [{ device_ref: 'usb_serial:A', holder: null, program: 'screen' }],
      message: SAID
    })
    const { result } = mount()
    await act(() => result.current.add({ id: ARM, kind: 'robot' }, 'show'))
    expect(items()).toMatchObject([{ id: ARM, via: 'show' }])
    expect(result.current.error).toBe(SAID)

    start.mockResolvedValueOnce({
      busy: [{ device_ref: 'usb_serial:A', holder: null, program: null }],
      message: 'usb_serial:A is busy: something else has it open.'
    })
    await act(() => result.current.connect(items()[0]))
    expect(items()).toMatchObject([{ id: ARM, via: 'show' }])
    expect(result.current.error).toBe('Something else is using usb_serial:A.')
  })
})
