// SOLUSDEV-330 P4-14: Replay (spec 1.15 V7). Playing moves the playhead at 1x on a 100 ms timer;
// the run's ring is fed by window reads of 15 s ahead of the playhead, per part, 2,000 points, a
// bucket's mid value at its time, as the playhead passes it; a seek backwards resets the ring;
// pausing stops the reads; the live ring is never fed.
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import { useState, type Dispatch, type SetStateAction } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { benchSampleRing, type BenchSampleRing } from '../data/benchSampleRing'
import {
  getRunWindow,
  type RunDetail,
  type RunOverviewRow,
  type RunSignalWindow,
  type RunWindowAsk
} from '../runs/runsApi'
import {
  REPLAY_AROUND_MS,
  REPLAY_SEEK_SETTLE_MS,
  useRunReplay,
  type RunReplay
} from './useRunReplay'

vi.mock('../runs/runsApi', () => ({ getRunWindow: vi.fn() }))
const read = vi.mocked(getRunWindow)

/** What a harness hands the test: the playhead, its setter and the replay. */
interface UrrHarness {
  playheadMs: number
  setPlayhead: Dispatch<SetStateAction<number>>
  replay: RunReplay
}
type UrrDetailHarness = Pick<UrrHarness, 'setPlayhead' | 'replay'>

const STARTED = '2026-11-19T14:05:00.000Z'
const T0 = Date.parse(STARTED)
const SPAN_MS = 60_000

const overview = (deviceId: string, signal: string): RunOverviewRow => ({
  device_id: deviceId,
  signal,
  unit: null,
  count: 4,
  first_at: STARTED,
  last_at: STARTED,
  min: 0,
  max: 1,
  lo: [0],
  hi: [1]
})

const DETAIL: RunDetail = {
  summary: {
    id: 'run-1',
    robot_id: null,
    session_id: null,
    name: 'pick and place',
    origin: 'live',
    status: 'completed',
    started_at: STARTED,
    ended_at: new Date(T0 + SPAN_MS).toISOString(),
    packet_count: 4,
    drop_count: 0,
    artifact_id: null
  },
  manifest: {
    schema_version: 3,
    robot_id: null,
    started_at: STARTED,
    packets: [],
    sensors: [],
    parts: [
      { entity_id: 'part-a', name: 'servo A', device_id: 'dev-a' },
      { entity_id: 'part-b', name: 'servo B', device_id: 'dev-b' }
    ],
    snapshots: [],
    devices: ['dev-a', 'dev-b', 'dev-raw'],
    overview_bucket_ms: 1000,
    overview: [
      overview('dev-a', 'position'),
      overview('dev-b', 'current'),
      overview('dev-raw', 'x')
    ]
  }
}

function windowOf(
  partId: string,
  deviceId: string,
  signal: string,
  tMs: number[]
): RunSignalWindow {
  const answer: RunSignalWindow = {
    from_ms: 0,
    to_ms: 15_000,
    bucket_ms: 8,
    source: 'recording',
    truncated: false,
    t0: null,
    series: [
      {
        part_id: partId,
        device_id: deviceId,
        signal,
        unit: 'deg',
        t_ms: tMs,
        lo: tMs.map((t) => t / 100),
        hi: tMs.map((t) => t / 100 + 2)
      }
    ]
  }
  return answer
}

function answerReads(): void {
  read.mockImplementation(async (_p, _id, ask) =>
    ask.partIds[0] === 'part-a'
      ? windowOf('part-a', 'dev-a', 'position', [0, 500, 1000])
      : windowOf('part-b', 'dev-b', 'current', [0, 500])
  )
}

function useHarness(): UrrHarness {
  const [playheadMs, setPlayhead] = useState(0)
  const replay = useRunReplay({
    projectId: 'p',
    detail: DETAIL,
    spanMs: SPAN_MS,
    playheadMs,
    setPlayhead
  })
  return { playheadMs, setPlayhead, replay }
}

const flush = (): Promise<void> => act(async () => {})
const advance = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers()
  answerReads()
})

afterEach(() => {
  vi.useRealTimers()
  benchSampleRing.reset()
})

describe('useRunReplay: the clock and the reads', () => {
  it('moves the playhead at 1x while playing and stops it at the end', async () => {
    const { result } = renderHook(useHarness)
    expect(result.current.replay.playing).toBe(false)
    expect(result.current.replay.started).toBe(false)

    act(() => result.current.replay.play())
    await advance(1000)
    expect(result.current.playheadMs).toBe(1000)
    expect(result.current.replay.started).toBe(true)

    act(() => result.current.setPlayhead(SPAN_MS - 200))
    await advance(1000)
    expect(result.current.playheadMs).toBe(SPAN_MS)
    expect(result.current.replay.playing).toBe(false)
  })

  it('reads 15 s ahead of the playhead per part with 2,000 points', async () => {
    const { result } = renderHook(useHarness)
    act(() => result.current.replay.play())
    await flush()

    expect(read).toHaveBeenCalledTimes(2)
    expect(read.mock.calls.map(([p, id, ask]) => [p, id, ask])).toEqual([
      [
        'p',
        'run-1',
        { partIds: ['part-a'], signals: ['position'], fromMs: 0, toMs: 15_000, points: 2000 }
      ],
      [
        'p',
        'run-1',
        { partIds: ['part-b'], signals: ['current'], fromMs: 0, toMs: 15_000, points: 2000 }
      ]
    ])

    // The next chunk is read before the buffered 15 s run out, from where the last one ended.
    await advance(10_100)
    expect(read).toHaveBeenCalledTimes(4)
    const [, , next] = read.mock.calls[2]
    expect(next).toMatchObject({ partIds: ['part-a'], fromMs: 15_000, points: 2000 })
    expect(next.toMs).toBe(result.current.playheadMs + 15_000)
  })
})

describe('useRunReplay: the run ring', () => {
  it('feeds the run ring with bucket mid values at their times as the playhead passes them', async () => {
    const { result } = renderHook(useHarness)
    act(() => result.current.replay.play())
    await flush()
    const { ring } = result.current.replay
    expect(ring.series('dev-a', 'position')).toBeNull()

    await advance(600)
    expect(ring.series('dev-a', 'position')?.points).toEqual([
      { t: T0, v: 1 },
      { t: T0 + 500, v: 6 }
    ])
    expect(ring.series('dev-a', 'position')?.unit).toBe('deg')
    expect(ring.series('dev-b', 'current')?.points).toEqual([
      { t: T0, v: 1 },
      { t: T0 + 500, v: 6 }
    ])

    await advance(500)
    expect(ring.series('dev-a', 'position')?.points.at(-1)).toEqual({ t: T0 + 1000, v: 11 })
  })

  it('places a window that counts from its own t0 on the run time axis', async () => {
    read.mockImplementation(async () => ({
      ...windowOf('part-a', 'dev-a', 'position', [0]),
      t0: new Date(T0 + 300).toISOString()
    }))
    const { result } = renderHook(useHarness)
    act(() => result.current.replay.play())
    await flush()
    await advance(200)
    expect(result.current.replay.ring.series('dev-a', 'position')).toBeNull()
    await advance(200)
    expect(result.current.replay.ring.series('dev-a', 'position')?.points).toEqual([
      { t: T0 + 300, v: 1 }
    ])
  })
})

describe('useRunReplay: a run whose origin is before started_at', () => {
  it('asks a run whose origin is before started_at on the origin’s axis, up to its end', async () => {
    const LEAD = 3000
    const early = new Date(T0 - LEAD).toISOString()
    const lagging: RunDetail = {
      ...DETAIL,
      manifest: {
        ...DETAIL.manifest,
        packets: [{ device_id: 'dev-a', timestamp: early, values: { position: 0 }, units: {} }]
      }
    }
    read.mockImplementation(async (_p, _id, ask) => ({
      ...windowOf('part-a', 'dev-a', 'position', [ask.fromMs ?? 0, (ask.fromMs ?? 0) + 500]),
      t0: early
    }))
    const { result } = renderHook(() => {
      const [playheadMs, setPlayhead] = useState(0)
      const replay = useRunReplay({
        projectId: 'p',
        detail: lagging,
        spanMs: SPAN_MS,
        playheadMs,
        setPlayhead
      })
      return { playheadMs, setPlayhead, replay }
    })
    act(() => result.current.replay.play())
    await flush()
    expect(read.mock.calls[0][2]).toMatchObject({ fromMs: LEAD, toMs: 15_000 + LEAD })
    await advance(600)
    // A point at t_ms 3,500 from t0 is 500 ms after started_at.
    expect(result.current.replay.ring.series('dev-a', 'position')?.points.at(-1)?.t).toBe(T0 + 500)

    act(() => result.current.replay.pause())
    act(() => result.current.setPlayhead(SPAN_MS - 10_000))
    read.mockClear()
    act(() => result.current.replay.play())
    await flush()
    expect(read.mock.calls[0][2]).toMatchObject({
      fromMs: SPAN_MS - 10_000 + LEAD,
      toMs: SPAN_MS + LEAD
    })
  })
})

describe('useRunReplay: a seek', () => {
  it('resets the ring on a seek backwards and reads again from the new playhead', async () => {
    const { result } = renderHook(useHarness)
    act(() => result.current.replay.play())
    await flush()
    await advance(5000)
    const { ring } = result.current.replay
    expect(ring.series('dev-a', 'position')).not.toBeNull()
    read.mockClear()

    act(() => result.current.setPlayhead(2000))
    await flush()
    expect(ring.series('dev-a', 'position')).toBeNull()
    expect(read.mock.calls[0][2]).toMatchObject({ fromMs: 2000, toMs: 17_000 })
  })
})

describe('useRunReplay: pause, the live ring and the end', () => {
  it('stops reading and moving while paused', async () => {
    let held: AbortSignal | undefined
    read.mockImplementation((_p, _id, _ask, signal) => {
      held = signal
      return new Promise(() => {})
    })
    const { result } = renderHook(useHarness)
    act(() => result.current.replay.play())
    await flush()
    expect(read).toHaveBeenCalledTimes(2)

    act(() => result.current.replay.pause())
    expect(held?.aborted).toBe(true)
    const at = result.current.playheadMs
    await advance(30_000)
    expect(read).toHaveBeenCalledTimes(2)
    expect(result.current.playheadMs).toBe(at)
    expect(result.current.replay.playing).toBe(false)
    expect(result.current.replay.started).toBe(true)
  })

  it('never feeds the live ring', async () => {
    const ingest = vi.spyOn(benchSampleRing, 'ingest')
    const { result } = renderHook(useHarness)
    act(() => result.current.replay.play())
    await flush()
    await advance(3000)
    expect(result.current.replay.ring.series('dev-a', 'position')).not.toBeNull()
    expect(ingest).not.toHaveBeenCalled()
    expect(benchSampleRing.series('dev-a', 'position')).toBeNull()
    ingest.mockRestore()
  })

  it('reads nothing on a seek while paused before Replay was pressed (a recorded session)', async () => {
    const { result } = renderHook(useHarness)
    act(() => result.current.setPlayhead(30_000))
    await advance(REPLAY_SEEK_SETTLE_MS * 2)
    expect(read).not.toHaveBeenCalled()
  })

  it('plays again from the start when the playhead is at the end', async () => {
    const { result } = renderHook(useHarness)
    act(() => result.current.setPlayhead(SPAN_MS))
    act(() => result.current.replay.play())
    await advance(300)
    expect(result.current.playheadMs).toBe(300)
    expect(result.current.replay.playing).toBe(true)
  })
})

// SOLUSDEV-330 P6-25 (V14): a seek while paused reads one window around the playhead, one read a
// part, and feeds the ring up to the playhead, so a paused window shows its values at that moment.
/** Each part answers a point at the asked start, one at the playhead the read was asked around
 *  (its start plus `REPLAY_AROUND_MS`) and one past the asked end. */
function answerAround(): void {
  read.mockImplementation(async (_p, _id, ask) => {
    const from = ask.fromMs ?? 0
    const tMs = [from, from + REPLAY_AROUND_MS, (ask.toMs ?? 0) + 1000]
    return ask.partIds[0] === 'part-a'
      ? windowOf('part-a', 'dev-a', 'position', tMs)
      : windowOf('part-b', 'dev-b', 'current', tMs)
  })
}

function useOpenHarness(): UrrHarness {
  const [playheadMs, setPlayhead] = useState(0)
  const replay = useRunReplay({
    projectId: 'p',
    detail: DETAIL,
    spanMs: SPAN_MS,
    playheadMs,
    setPlayhead,
    windowsOnOpen: true
  })
  return { playheadMs, setPlayhead, replay }
}

const settle = (): Promise<void> => advance(REPLAY_SEEK_SETTLE_MS)
const asks = (): RunWindowAsk[] => read.mock.calls.map(([, , ask]) => ask)
const lastAt = (ring: BenchSampleRing): number | undefined =>
  ring.series('dev-a', 'position')?.points.at(-1)?.t

describe('useRunReplay: the paused read at the playhead', () => {
  beforeEach(answerAround)

  it('reads one window around the playhead, one read a part, when the windows show on open', async () => {
    const { result } = renderHook(useOpenHarness)
    await settle()
    expect(asks()).toEqual([
      {
        partIds: ['part-a'],
        signals: ['position'],
        fromMs: 0,
        toMs: REPLAY_AROUND_MS,
        points: 2000
      },
      { partIds: ['part-b'], signals: ['current'], fromMs: 0, toMs: REPLAY_AROUND_MS, points: 2000 }
    ])
    expect(result.current.replay.playing).toBe(false)
    expect(result.current.playheadMs).toBe(0)
  })

  it('feeds the ring up to the playhead on a seek while paused, and nothing past it', async () => {
    const { result } = renderHook(useOpenHarness)
    await settle()
    read.mockClear()
    act(() => result.current.setPlayhead(30_000))
    await settle()
    await flush()

    expect(asks().map((ask) => [ask.partIds[0], ask.fromMs, ask.toMs])).toEqual([
      ['part-a', 30_000 - REPLAY_AROUND_MS, 30_000 + REPLAY_AROUND_MS],
      ['part-b', 30_000 - REPLAY_AROUND_MS, 30_000 + REPLAY_AROUND_MS]
    ])
    const { ring } = result.current.replay
    expect(lastAt(ring)).toBe(T0 + 30_000)
    expect(ring.series('dev-b', 'current')?.points.at(-1)?.t).toBe(T0 + 30_000)
    expect(result.current.playheadMs).toBe(30_000)
  })

  it('reads once for a drag of many moves, after it settles', async () => {
    const { result } = renderHook(useOpenHarness)
    await settle()
    read.mockClear()
    for (const at of [5000, 6000, 7000, 8000]) {
      act(() => result.current.setPlayhead(at))
      await advance(REPLAY_SEEK_SETTLE_MS / 4)
    }
    await settle()
    expect(asks().map((ask) => [ask.partIds[0], ask.fromMs])).toEqual([
      ['part-a', 8000 - REPLAY_AROUND_MS],
      ['part-b', 8000 - REPLAY_AROUND_MS]
    ])
  })

  it('resets the ring on a seek back while paused, then reads at the new playhead', async () => {
    const { result } = renderHook(useOpenHarness)
    act(() => result.current.setPlayhead(30_000))
    await settle()
    await flush()
    const { ring } = result.current.replay
    expect(lastAt(ring)).toBe(T0 + 30_000)

    const reset = vi.spyOn(ring, 'reset')
    read.mockClear()
    act(() => result.current.setPlayhead(10_000))
    await settle()
    expect(reset).toHaveBeenCalledTimes(1)
    expect(asks()[0]).toMatchObject({ fromMs: 10_000 - REPLAY_AROUND_MS })
    await flush()
    expect(lastAt(ring)).toBe(T0 + 10_000)
    reset.mockRestore()
  })
})

/** The session view's windows show once the topics read answered, which may be after the run
 *  detail: `windowsOnOpen` turns true on a later render. */
function useLateWindowsHarness({ windowsOnOpen }: { windowsOnOpen: boolean }): {
  replay: RunReplay
} {
  const [playheadMs, setPlayhead] = useState(0)
  const replay = useRunReplay({
    projectId: 'p',
    detail: DETAIL,
    spanMs: SPAN_MS,
    playheadMs,
    setPlayhead,
    windowsOnOpen
  })
  return { replay }
}

describe('useRunReplay: windows that show after the first render', () => {
  beforeEach(answerAround)

  it('reads at the playhead when the windows show after the first render (the run detail answered first)', async () => {
    const { result, rerender } = renderHook(useLateWindowsHarness, {
      initialProps: { windowsOnOpen: false }
    })
    await settle()
    expect(read).not.toHaveBeenCalled()

    rerender({ windowsOnOpen: true })
    await settle()
    await flush()
    expect(asks().map((ask) => [ask.partIds[0], ask.fromMs, ask.toMs])).toEqual([
      ['part-a', 0, REPLAY_AROUND_MS],
      ['part-b', 0, REPLAY_AROUND_MS]
    ])
    expect(lastAt(result.current.replay.ring)).toBe(T0)
  })
})

// Finding 2 of the P6 review, round 2: a part newly mapped while paused (the run detail is read
// again) is read at the unchanged playhead; the same parts in a new detail read nothing again.
const ONLY_A: RunDetail = {
  ...DETAIL,
  manifest: { ...DETAIL.manifest, parts: [DETAIL.manifest.parts[0]] }
}

function useDetailHarness({ detail }: { detail: RunDetail }): UrrDetailHarness {
  const [playheadMs, setPlayhead] = useState(0)
  const replay = useRunReplay({
    projectId: 'p',
    detail,
    spanMs: SPAN_MS,
    playheadMs,
    setPlayhead,
    windowsOnOpen: true
  })
  return { setPlayhead, replay }
}

describe('useRunReplay: a part mapped while paused', () => {
  beforeEach(answerAround)

  it('reads the parts at the unchanged playhead once the detail holds another part', async () => {
    const { result, rerender } = renderHook(useDetailHarness, {
      initialProps: { detail: ONLY_A }
    })
    act(() => result.current.setPlayhead(30_000))
    await settle()
    await flush()
    expect(asks().map((ask) => ask.partIds[0])).toEqual(['part-a'])
    const { ring } = result.current.replay
    expect(ring.series('dev-b', 'current')?.points ?? []).toEqual([])

    read.mockClear()
    rerender({ detail: DETAIL })
    await settle()
    await flush()
    expect(asks().map((ask) => [ask.partIds[0], ask.fromMs, ask.toMs])).toEqual([
      ['part-a', 30_000 - REPLAY_AROUND_MS, 30_000 + REPLAY_AROUND_MS],
      ['part-b', 30_000 - REPLAY_AROUND_MS, 30_000 + REPLAY_AROUND_MS]
    ])
    expect(ring.series('dev-b', 'current')?.points.at(-1)?.t).toBe(T0 + 30_000)
    expect(lastAt(ring)).toBe(T0 + 30_000)
  })

  it('reads nothing again for a new detail with the same parts', async () => {
    const { rerender } = renderHook(useDetailHarness, { initialProps: { detail: DETAIL } })
    await settle()
    await flush()
    read.mockClear()
    rerender({ detail: { ...DETAIL, manifest: { ...DETAIL.manifest } } })
    await settle()
    expect(read).not.toHaveBeenCalled()
  })
})

// Finding D2 of the P6 review, round 3: a part mapped while PLAYING still reads at the playhead
// once the replay is paused, and only then; while playing it waits for the next chunk as before.
describe('useRunReplay: a part mapped while playing, then paused', () => {
  beforeEach(answerAround)

  /** Opens on ONLY_A at 30 s, lets the open read settle, presses Replay and plays 1 s. */
  async function playingFrom30s(): Promise<
    RenderHookResult<UrrDetailHarness, { detail: RunDetail }>
  > {
    const hook = renderHook(useDetailHarness, { initialProps: { detail: ONLY_A } })
    act(() => hook.result.current.setPlayhead(30_000))
    await settle()
    await flush()
    act(() => hook.result.current.replay.play())
    await advance(1000)
    return hook
  }

  it('reads around the paused playhead once when a part was mapped while playing', async () => {
    const { result, rerender } = await playingFrom30s()
    rerender({ detail: DETAIL })
    await advance(1000)
    act(() => result.current.replay.pause())
    read.mockClear()
    await settle()
    await flush()

    expect(asks().map((ask) => [ask.partIds[0], ask.fromMs, ask.toMs])).toEqual([
      ['part-a', 32_000 - REPLAY_AROUND_MS, 32_000 + REPLAY_AROUND_MS],
      ['part-b', 32_000 - REPLAY_AROUND_MS, 32_000 + REPLAY_AROUND_MS]
    ])
    const { ring } = result.current.replay
    expect(ring.series('dev-b', 'current')?.points.at(-1)?.t).toBe(T0 + 32_000)

    // Read once: no loop, and the next ordinary pause reads nothing more.
    read.mockClear()
    await settle()
    act(() => result.current.replay.play())
    await advance(REPLAY_SEEK_SETTLE_MS)
    act(() => result.current.replay.pause())
    read.mockClear()
    await settle()
    expect(read).not.toHaveBeenCalled()
  })

  it('reads nothing more on a pause when the parts did not change while playing', async () => {
    const { result } = await playingFrom30s()
    act(() => result.current.replay.pause())
    read.mockClear()
    await settle()
    expect(read).not.toHaveBeenCalled()
  })

  it('reads nothing on the pause after a first Replay with no read before it', async () => {
    const { result } = renderHook(useHarness)
    act(() => result.current.replay.play())
    await advance(1000)
    act(() => result.current.replay.pause())
    read.mockClear()
    await settle()
    expect(read).not.toHaveBeenCalled()
  })
})

describe('useRunReplay: the paused read after Replay', () => {
  beforeEach(answerAround)

  it('reads at the playhead once Replay was pressed and paused, for a recorded session too', async () => {
    const { result } = renderHook(useHarness)
    act(() => result.current.replay.play())
    await flush()
    act(() => result.current.replay.pause())
    read.mockClear()
    await settle()
    expect(read).not.toHaveBeenCalled()

    act(() => result.current.setPlayhead(20_000))
    await settle()
    expect(asks().map((ask) => ask.fromMs)).toEqual([
      20_000 - REPLAY_AROUND_MS,
      20_000 - REPLAY_AROUND_MS
    ])
  })

  it('plays as before from a paused playhead whose read is still in flight', async () => {
    let held: AbortSignal | undefined
    read.mockImplementation((_p, _id, _ask, signal) => {
      held = signal
      return new Promise(() => {})
    })
    const { result } = renderHook(useOpenHarness)
    act(() => result.current.setPlayhead(20_000))
    await settle()
    const paused = held
    answerAround()
    read.mockClear()

    act(() => result.current.replay.play())
    await flush()
    expect(paused?.aborted).toBe(true)
    expect(asks()[0]).toMatchObject({ fromMs: 20_000, toMs: 35_000, points: 2000 })
  })
})
