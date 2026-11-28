import { act, render, renderHook, screen, cleanup } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { BenchRealtimeContext, useBenchRealtime, useBenchRealtimeData } from './BenchRealtime'
import { connectBenchStream } from './benchStream'
import { RING_STALE_MS, benchSampleRing } from './data/benchSampleRing'
import { resolvePartSignals } from './data/benchPartSignals'
import { getSignalAnomalies } from './signalAnomalies'
import { freshnessOf } from './windows/benchStateLines'
import type { PartView } from './benchScreen.types'
import { useAuthStore } from '../../store/authStore'
import { ApiError } from '../../lib/api/envelope.types'
import {
  getBenchDeviceRecent,
  type BenchDeviceRecent,
  type BenchSession
} from '../../lib/api/resources'
vi.mock('./benchStream', () => ({ connectBenchStream: vi.fn(() => vi.fn()) }))
vi.mock('./signalAnomalies', () => ({ getSignalAnomalies: vi.fn(async () => []) }))
vi.mock('../../lib/api/resources', () => ({ getBenchDeviceRecent: vi.fn(async () => []) }))
const recent = vi.mocked(getBenchDeviceRecent)
beforeEach(() => {
  recent.mockImplementation(async () => [])
  useAuthStore.setState({
    accessToken: 'fixture-a',
    status: 'authenticated',
    user: { email: 'a@example.test' }
  })
  benchSampleRing.reset()
})
afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  vi.useRealTimers()
})
const sessions = [{ id: 's', status: 'active' }] as BenchSession[]
function Consumer(): React.JSX.Element {
  const value = useBenchRealtimeData('p')
  return <span>{value?.devices[0]?.device_id ?? 'empty'}</span>
}
function Harness(): React.JSX.Element {
  const value = useBenchRealtime('p', sessions)
  return (
    <BenchRealtimeContext.Provider value={value}>
      <Consumer />
      <Consumer />
    </BenchRealtimeContext.Provider>
  )
}
it('shares one session socket across consumers and discards old account callbacks', async () => {
  useAuthStore.setState({
    accessToken: 'fixture-a',
    status: 'authenticated',
    user: { email: 'a@example.test' }
  })
  render(<Harness />)
  expect(connectBenchStream).toHaveBeenCalledTimes(1)
  const callback = vi.mocked(connectBenchStream).mock.calls[0][0].receive
  await act(async () => callback([{ device_id: 'arm', resolved_entity_id: null, signals: [] }]))
  expect(screen.getAllByText('arm')).toHaveLength(2)
  act(() => useAuthStore.setState({ accessToken: 'fixture-b', user: { email: 'b@example.test' } }))
  expect(screen.getAllByText('empty')).toHaveLength(2)
  await act(async () =>
    callback([{ device_id: 'old-secret', resolved_entity_id: null, signals: [] }])
  )
  expect(screen.queryByText('old-secret')).not.toBeInTheDocument()
  expect(vi.mocked(connectBenchStream).mock.results[0].value).toHaveBeenCalledOnce()
})

// ---- SOLUSDEV-330 P2-10: the ring, the REST fallback, extraDeviceIds ----

const T0 = Date.parse('2026-11-18T10:00:00.000Z')
const live = (
  id: string,
  deviceIds: string[] = [],
  status: BenchSession['status'] = 'active'
): BenchSession => ({ id, status, device_ids: deviceIds }) as BenchSession
const frame = (deviceId: string, signal: string, t: number): BenchDeviceRecent[] => [
  {
    device_id: deviceId,
    resolved_entity_id: null,
    signals: [{ signal, points: [{ timestamp: new Date(t).toISOString(), value: 1 }] }]
  }
]
type StreamOptions = Parameters<typeof connectBenchStream>[0]
/** The newest socket opened for a session. */
const socket = (session: string): StreamOptions => {
  const opened = vi.mocked(connectBenchStream).mock.calls.map(([options]) => options)
  const found = opened.reverse().find((options) => options.session === session)
  if (!found) throw new Error(`no socket was opened for ${session}`)
  return found
}
interface Props {
  project: string | null
  sessions: BenchSession[] | null
  extra?: readonly string[]
}
const mount = (
  props: Props
): ReturnType<typeof renderHook<ReturnType<typeof useBenchRealtime>, Props>> =>
  renderHook(
    (p: Props) => useBenchRealtime(p.project, p.sessions, undefined, { extraDeviceIds: p.extra }),
    { initialProps: props }
  )
const tick = (ms = 0): Promise<void> =>
  act(async () => void (await vi.advanceTimersByTimeAsync(ms)))
const batches = (): string[][] => recent.mock.calls.map(([, ids]) => [...ids])
const FORTY = Array.from({ length: 40 }, (_, n) => `d${String(n).padStart(2, '0')}`)

describe('the client ring behind useBenchRealtime', () => {
  it('hands every frame to the ring, with when it arrived', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(T0)
    mount({ project: 'p', sessions: [live('s', ['arm'])] })
    await tick()

    act(() => socket('s').receive(frame('arm', 'pos', T0 - 50)))

    expect(benchSampleRing.series('arm', 'pos')).toEqual({
      points: [{ t: T0 - 50, v: 1 }],
      lastArrival: T0,
      unit: null
    })
    await tick()
  })

  it('keeps a series and its lastArrival when a second session starts, a session ends and the token changes', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(T0)
    const { rerender } = mount({ project: 'p', sessions: [live('s', ['arm'])] })
    act(() => socket('s').receive(frame('arm', 'pos', T0 - 50)))
    const first = benchSampleRing.series('arm', 'pos')
    expect(first?.lastArrival).toBe(T0)
    vi.setSystemTime(T0 + 4000)

    rerender({ project: 'p', sessions: [live('s', ['arm']), live('t', ['leg'])] })
    act(() => socket('t').receive(frame('leg', 'pos', T0 + 3990)))
    expect(benchSampleRing.series('arm', 'pos')).toBe(first)

    rerender({ project: 'p', sessions: [live('s', ['arm'], 'ended'), live('t', ['leg'])] })
    expect(benchSampleRing.series('arm', 'pos')).toBe(first)

    act(() => useAuthStore.setState({ accessToken: 'fixture-b' }))
    act(() => socket('t').receive(frame('leg', 'pos', T0 + 4010)))
    expect(benchSampleRing.series('arm', 'pos')).toBe(first)
    expect(benchSampleRing.series('leg', 'pos')?.points).toHaveLength(2)
    await tick()
  })

  it('holds nothing of another project or another account', async () => {
    vi.useFakeTimers()
    const { rerender } = mount({ project: 'p', sessions: [live('s', ['arm'])] })
    await tick()
    act(() => socket('s').receive(frame('arm', 'pos', T0)))
    expect(benchSampleRing.series('arm', 'pos')).not.toBeNull()

    rerender({ project: 'q', sessions: [live('s', ['arm'])] })
    expect(benchSampleRing.series('arm', 'pos')).toBeNull()

    act(() => socket('s').receive(frame('arm', 'pos', T0)))
    expect(benchSampleRing.series('arm', 'pos')).not.toBeNull()
    act(() => useAuthStore.setState({ user: { email: 'b@example.test' } }))
    expect(benchSampleRing.series('arm', 'pos')).toBeNull()
    await tick()
  })
})

describe('the REST fallback of useBenchRealtime', () => {
  it('reads 40 device ids in three calls per cycle while no socket is ready', async () => {
    vi.useFakeTimers()
    mount({ project: 'p', sessions: [live('s', FORTY)] })
    await tick()

    expect(
      recent.mock.calls.map(([project, ids, options]) => [project, ids.length, options])
    ).toEqual([
      ['p', 16, { limit: 512 }],
      ['p', 16, { limit: 512 }],
      ['p', 8, { limit: 512 }]
    ])
    expect(batches().flat()).toEqual(FORTY)

    await tick(2499)
    expect(recent).toHaveBeenCalledTimes(3)
    await tick(1)
    expect(recent).toHaveBeenCalledTimes(6)
  })

  it('runs one cycle at a time', async () => {
    vi.useFakeTimers()
    recent.mockImplementation(() => new Promise(() => {}))
    mount({ project: 'p', sessions: [live('s', FORTY)] })

    await tick(60_000)

    expect(recent).toHaveBeenCalledTimes(1)
  })

  it('makes no call while the socket is ready, and reads again when it is lost', async () => {
    vi.useFakeTimers()
    mount({ project: 'p', sessions: [live('s', ['arm'])] })
    await tick()
    act(() => socket('s').receive(frame('arm', 'pos', T0)))
    recent.mockClear()

    await tick(30_000)
    expect(recent).not.toHaveBeenCalled()

    act(() => socket('s').unavailable())
    await tick()
    expect(batches()).toEqual([['arm']])
  })

  it('never polls a blocked session', async () => {
    vi.useFakeTimers()
    mount({ project: 'p', sessions: [live('s', ['arm'])] })
    await tick()
    act(() => socket('s').unavailable(true))
    recent.mockClear()

    await tick(30_000)

    expect(recent).not.toHaveBeenCalled()
  })

  it('reads nothing with no project and for a session with no device yet', async () => {
    vi.useFakeTimers()
    mount({ project: null, sessions: [live('s', ['arm'])] })
    mount({ project: 'p', sessions: [live('s')] })
    mount({ project: 'p', sessions: null })

    await tick(10_000)

    expect(recent).not.toHaveBeenCalled()
  })
})

describe('a refused or failing fallback read', () => {
  it('stops for that session on a 403 until the scope changes', async () => {
    vi.useFakeTimers()
    recent.mockRejectedValue(new ApiError(403, 'forbidden', 'Not yours to read'))
    mount({ project: 'p', sessions: [live('s', FORTY)] })
    await tick()
    expect(recent).toHaveBeenCalledTimes(1)

    await tick(120_000)
    expect(recent).toHaveBeenCalledTimes(1)

    act(() => useAuthStore.setState({ accessToken: 'fixture-b' }))
    await tick()
    expect(recent).toHaveBeenCalledTimes(2)
  })

  it('stops on a 401 too, and keeps reading the other session', async () => {
    vi.useFakeTimers()
    recent.mockImplementation(async (_project, ids) => {
      if (ids.includes('arm')) throw new ApiError(401, 'unauthorized', 'Sign in again')
      return []
    })
    mount({ project: 'p', sessions: [live('s', ['arm']), live('t', ['leg'])] })
    await tick()
    expect(batches()).toEqual([['arm'], ['leg']])

    await tick(2500)
    expect(batches().slice(2)).toEqual([['leg']])
  })

  it('doubles the wait on any other failure up to 30 s, and a success resets it', async () => {
    vi.useFakeTimers()
    recent.mockRejectedValue(new ApiError(500, 'internal_error', 'boom'))
    mount({ project: 'p', sessions: [live('s', ['arm'])] })
    await tick()
    const waits = [5000, 10_000, 20_000, 30_000, 30_000]

    for (const [index, wait] of waits.entries()) {
      await tick(wait - 1)
      expect(recent).toHaveBeenCalledTimes(index + 1)
      await tick(1)
      expect(recent).toHaveBeenCalledTimes(index + 2)
    }

    recent.mockResolvedValue([])
    await tick(30_000)
    expect(recent).toHaveBeenCalledTimes(7)
    await tick(2500)
    expect(recent).toHaveBeenCalledTimes(8)
  })
})

describe('extraDeviceIds and the returned data', () => {
  it('reads the extra ids too, and hands what it reads to the ring', async () => {
    vi.useFakeTimers()
    recent.mockImplementation(async (_project, ids) => ids.flatMap((id) => frame(id, 'a0', T0)))
    mount({ project: 'p', sessions: [live('s', ['arm'])], extra: ['http-1', 'arm', 'http-1'] })
    await tick()

    expect(batches()).toEqual([['arm'], ['http-1']])
    expect(benchSampleRing.series('http-1', 'a0')?.points).toHaveLength(1)

    act(() => socket('s').receive(frame('arm', 'pos', T0)))
    recent.mockClear()
    await tick(2500)
    expect(batches()).toEqual([['http-1']])
  })

  it('reads the extra ids with no session at all', async () => {
    vi.useFakeTimers()
    mount({ project: 'p', sessions: null, extra: ['http-1'] })
    await tick()

    expect(batches()).toEqual([['http-1']])
  })

  it('keeps the shape and the meaning of BenchRealtimeData for the Live Bench widget', async () => {
    vi.useFakeTimers()
    recent.mockImplementation(async (_project, ids) => ids.flatMap((id) => frame(id, 'a0', T0)))
    const { result } = mount({ project: 'p', sessions: [live('s', ['arm'])], extra: ['http-1'] })
    await tick()

    expect(Object.keys(result.current).sort()).toEqual(
      [
        'blocked',
        'clock',
        'devices',
        'events',
        'eventsFailed',
        'focusId',
        'focused',
        'project',
        'ready',
        'receivedAt'
      ].sort()
    )
    // What the fallback read counts as `devices` too; `ready`, `blocked` and `receivedAt` stay
    // what the sockets said.
    expect(result.current).toMatchObject({
      project: 'p',
      ready: false,
      blocked: false,
      devices: [...frame('arm', 'a0', T0), ...frame('http-1', 'a0', T0)],
      focused: [...frame('arm', 'a0', T0), ...frame('http-1', 'a0', T0)],
      receivedAt: 0
    })

    act(() => socket('s').receive(frame('arm', 'pos', T0)))
    expect(result.current.ready).toBe(true)
    expect(result.current.devices.map((device) => device.device_id)).toEqual(['arm', 'http-1'])
    await tick()
  })
})

// ---- SOLUSDEV-330 P2 fixes (DD-data-layer) ----

const resolved = (deviceId: string, signal: string, part: string): BenchDeviceRecent[] =>
  frame(deviceId, signal, T0).map((device) => ({ ...device, resolved_entity_id: part }))
const partView = (deviceKeys: string[]): PartView =>
  ({ entity_id: 'part-1', device_keys: deviceKeys, channels: [] }) as unknown as PartView

describe('what the REST fallback read is in devices', () => {
  it('a device read by the fallback is in devices, so a part lists its undeclared signal', async () => {
    vi.useFakeTimers()
    recent.mockImplementation(async () => resolved('http-1', 'a0', 'part-1'))
    const { result } = mount({ project: 'p', sessions: null, extra: ['http-1'] })
    await tick()

    expect(result.current.devices).toEqual(resolved('http-1', 'a0', 'part-1'))
    expect(result.current.ready).toBe(false)
    expect(result.current.receivedAt).toBe(0)
    expect(
      resolvePartSignals(partView(['http-1']), result.current.devices).map((entry) => [
        entry.deviceId,
        entry.signal,
        entry.live
      ])
    ).toEqual([['http-1', 'a0', true]])
  })

  it('the socket wins and the fallback rows leave when it is ready', async () => {
    vi.useFakeTimers()
    recent.mockImplementation(async (_project, ids) => ids.flatMap((id) => frame(id, 'a0', T0)))
    const { result } = mount({ project: 'p', sessions: [live('s', ['arm'])] })
    await tick()
    expect(result.current.devices).toEqual(frame('arm', 'a0', T0))

    act(() => socket('s').receive(frame('arm', 'pos', T0)))

    expect(result.current.ready).toBe(true)
    expect(result.current.devices).toEqual(frame('arm', 'pos', T0))
  })
})

describe('the row of a device a dropped socket last held', () => {
  it('keeps the resolution the socket row last held but takes the fresh points of an unresolved fallback row', async () => {
    vi.useFakeTimers()
    recent.mockImplementation(async (_project, ids) =>
      ids.flatMap((id) => frame(id, 'pos', T0 + 5000))
    )
    const { result } = mount({ project: 'p', sessions: [live('s', ['arm'])] })
    await tick()
    act(() => socket('s').receive(resolved('arm', 'pos', 'part-1')))

    act(() => socket('s').unavailable(false))
    await tick(3000)

    expect(recent.mock.calls.length).toBeGreaterThan(1)
    expect(result.current.ready).toBe(false)
    expect(result.current.devices).toHaveLength(1)
    expect(result.current.devices[0].resolved_entity_id).toBe('part-1')
    expect(result.current.devices[0].signals[0].points.at(-1)?.timestamp).toBe(
      new Date(T0 + 5000).toISOString()
    )
  })

  it('a ready socket row still wins over an unresolved fallback row', async () => {
    vi.useFakeTimers()
    recent.mockImplementation(async (_project, ids) =>
      ids.flatMap((id) => frame(id, 'pos', T0 + 5000))
    )
    const { result } = mount({ project: 'p', sessions: [live('s', ['arm'])] })
    await tick()

    act(() => socket('s').receive(resolved('arm', 'pos', 'part-1')))

    expect(result.current.ready).toBe(true)
    expect(result.current.devices).toEqual(resolved('arm', 'pos', 'part-1'))
  })

  it('takes the fresh resolved fallback row over the row a dropped socket last held', async () => {
    vi.useFakeTimers()
    const fresh = (id: string): BenchDeviceRecent[] =>
      frame(id, 'pos', T0 + 5000).map((device) => ({ ...device, resolved_entity_id: 'part-2' }))
    recent.mockImplementation(async (_project, ids) => ids.flatMap(fresh))
    const { result } = mount({ project: 'p', sessions: [live('s', ['arm'])] })
    await tick()
    act(() => socket('s').receive(resolved('arm', 'pos', 'part-1')))

    act(() => socket('s').unavailable(false))
    await tick(3000)

    expect(result.current.ready).toBe(false)
    expect(result.current.devices).toEqual(fresh('arm'))
    expect(result.current.devices[0].signals[0].points.at(-1)?.timestamp).toBe(
      new Date(T0 + 5000).toISOString()
    )
  })
})

describe('the fallback rows when a group leaves the plan, a read is refused or the scope changes', () => {
  it('forgets the rows a group read before it left the plan', async () => {
    vi.useFakeTimers()
    recent.mockImplementation(async (_project, ids) => ids.flatMap((id) => frame(id, 'a0', T0)))
    const { result } = mount({ project: 'p', sessions: [live('s', ['arm', 'leg'])] })
    await tick()
    expect(result.current.devices.map((device) => device.device_id)).toEqual(['arm', 'leg'])
    act(() => socket('s').receive(resolved('arm', 'pos', 'part-1')))
    recent.mockRejectedValue(new ApiError(500, 'internal_error', 'boom'))

    act(() => socket('s').unavailable(false))
    await tick(60_000)

    expect(result.current.devices).toEqual(resolved('arm', 'pos', 'part-1'))
  })

  it('keeps nothing from a read that answers after its group left the plan', async () => {
    vi.useFakeTimers()
    let answer: (rows: BenchDeviceRecent[]) => void = () => {}
    recent.mockImplementation(() => new Promise((resolve) => (answer = resolve)))
    // The extra id keeps the fallback running while the session's socket is ready.
    const { result } = mount({
      project: 'p',
      sessions: [live('s', ['arm', 'leg'])],
      extra: ['http-1']
    })
    await tick()
    act(() => socket('s').receive(resolved('arm', 'pos', 'part-1')))

    await act(async () => answer(frame('leg', 'a0', T0)))
    recent.mockRejectedValue(new ApiError(500, 'internal_error', 'boom'))
    act(() => socket('s').unavailable(false))
    await tick(60_000)

    expect(result.current.devices).toEqual(resolved('arm', 'pos', 'part-1'))
  })

  it('a 403 group and a changed scope contribute no rows', async () => {
    vi.useFakeTimers()
    recent.mockImplementation(async (_project, ids) => ids.flatMap((id) => frame(id, 'a0', T0)))
    const { result, rerender } = mount({ project: 'p', sessions: null, extra: ['http-1'] })
    await tick()
    expect(result.current.devices).toHaveLength(1)

    recent.mockRejectedValue(new ApiError(403, 'forbidden', 'Not yours to read'))
    await tick(2500)
    expect(result.current.devices).toEqual([])

    recent.mockImplementation(async (_project, ids) => ids.flatMap((id) => frame(id, 'a0', T0)))
    act(() => useAuthStore.setState({ accessToken: 'fixture-b' }))
    await tick()
    expect(result.current.devices).toHaveLength(1)

    recent.mockImplementation(() => new Promise(() => {}))
    rerender({ project: 'q', sessions: null, extra: ['http-1'] })
    expect(result.current.devices).toEqual([])
  })
})

describe('the pace of the REST fallback', () => {
  it('starts the next cycle 2.5 s after the last one started, however long its reads took', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(T0)
    recent.mockImplementation(
      (_project, ids) =>
        new Promise((resolve) => {
          setTimeout(() => resolve(ids.flatMap((id) => frame(id, 'a0', Date.now()))), 400)
        })
    )
    mount({ project: 'p', sessions: [live('s', FORTY)] })

    await tick(1200)
    expect(recent).toHaveBeenCalledTimes(3)
    const first = benchSampleRing.series('d00', 'a0')?.lastArrival ?? Number.NaN

    await tick(1299)
    expect(recent).toHaveBeenCalledTimes(3)
    await tick(1)
    expect(recent).toHaveBeenCalledTimes(4)

    await tick(400)
    const second = benchSampleRing.series('d00', 'a0')?.lastArrival ?? Number.NaN
    expect(second - first).toBe(2500)
    expect(second - first).toBeLessThanOrEqual(RING_STALE_MS)
    for (let t = first; t <= second; t += 1000) expect(freshnessOf(first, t).kind).toBe('fresh')
  })
})

describe('the anomaly events read', () => {
  const mountEvents = (events?: boolean): void => {
    renderHook(() => useBenchRealtime('p', [live('s', ['arm'])], undefined, { events }))
  }

  it('does not read the anomaly events for the bench', async () => {
    vi.useFakeTimers()
    mountEvents()
    await tick()
    act(() => socket('s').receive(frame('arm', 'pos', T0)))

    await tick(15_000)

    expect(getSignalAnomalies).not.toHaveBeenCalled()
  })

  it('reads the events only when asked', async () => {
    vi.useFakeTimers()
    mountEvents(true)
    await tick()
    act(() => socket('s').receive(frame('arm', 'pos', T0)))
    await tick()
    expect(getSignalAnomalies).toHaveBeenCalledTimes(1)

    await tick(5000)

    expect(getSignalAnomalies).toHaveBeenCalledTimes(2)
  })
})
