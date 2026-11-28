// SOLUSDEV-330 P5b round 2, R4 rulings 1 to 4 and 6: every kept camera off the page has a bound.
// (b) `record off` must last AWAY_RECORD_OFF_TURN_MS on an open socket (a direct turn, off then on,
// releases nothing), and a `record on` heard while the page was shown counts; an open socket that
// never says `record on` is released after AWAY_NEVER_ON_MS; a link the server closed for good is
// released at once. The watch looks again when a bound is up, by a timer of its own. A release by
// a refusal for good (c) closes as a capture that ended; every other release closes as a stop.
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import type { BenchSession } from '../../../lib/api/resources'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { workspaceSessionGeneration } from '../../graph/workspaceSession'
import { ACTIVE_SESSIONS_POLL_MS } from '../useActiveBenchSessions'
import {
  AWAY_NEVER_ON_MS,
  AWAY_RECORD_OFF_TURN_MS,
  awayReleases,
  observeAway,
  useAwayRecordingWatch,
  type AwayCamera,
  type AwayRead
} from './awayRecordingWatch'
import { releaseCloseOf, useCameraHostStore } from './cameraHostStore'
import { useCameraStreamStore, type CameraStreamEntry } from './cameraStreamStore'
import type { CameraStreamState } from './useCameraStream'

const AWB_A = '00000000-0000-4000-8000-0000000000e1'
const AWB_B = '00000000-0000-4000-8000-0000000000e2'
const AWB_S1 = '00000000-0000-4000-8000-000000000301'
const AWB_KEPT = new Map([
  [AWB_A, AWB_S1],
  [AWB_B, AWB_S1]
])
const AWB_NONE: AwayRead = { kind: 'none' }

const AWB_OPEN: CameraStreamState = {
  stream: null,
  phase: 'live',
  link: 'open',
  fps: 15,
  width: 640,
  height: 360,
  behindMs: 200,
  lastFrameAt: 1_000,
  recording: false,
  encoderFailed: false
}

const awbEntry = (
  stream: Partial<CameraStreamState> = {},
  heardRecordOn = false
): CameraStreamEntry => ({
  stream: { ...AWB_OPEN, ...stream },
  pick: null,
  choose: vi.fn(),
  forget: vi.fn(),
  sessionId: AWB_S1,
  heardRecordOn
})

/** B records the whole time: only A's own stream decides. */
const AWB_B_RECORDS = awbEntry({ recording: true }, true)

/** Observes and judges these moments in order: every camera released at any of them. */
function awbAt(moments: [number, Record<string, CameraStreamEntry>][]): string[] {
  let watched: ReadonlyMap<string, AwayCamera> = new Map()
  const released = new Set<string>()
  for (const [now, entries] of moments) {
    watched = observeAway(watched, AWB_KEPT, entries, AWB_NONE, now)
    awayReleases({ kept: AWB_KEPT, entries, watched, read: AWB_NONE, now }).forEach((partId) =>
      released.add(partId)
    )
  }
  return [...released]
}

const off = { [AWB_A]: awbEntry({}, true), [AWB_B]: AWB_B_RECORDS }
const on = { [AWB_A]: awbEntry({ recording: true }, true), [AWB_B]: AWB_B_RECORDS }

describe('(b) a record off that lasts', () => {
  it('a direct turn, off then on 300 ms later, releases nothing', () => {
    expect(awbAt([[0, on]])).toEqual([])
    expect(
      awbAt([
        [0, on],
        [1_000, off],
        [1_300, on],
        [1_000 + AWAY_RECORD_OFF_TURN_MS, on]
      ])
    ).toEqual([])
  })

  it('off for AWAY_RECORD_OFF_TURN_MS releases that camera only, and not a moment before', () => {
    const lasting = (ms: number): [number, typeof off][] => [
      [0, on],
      [1_000, off],
      [1_000 + ms, off]
    ]
    expect(awbAt(lasting(AWAY_RECORD_OFF_TURN_MS - 1))).toEqual([])
    expect(awbAt(lasting(AWAY_RECORD_OFF_TURN_MS))).toEqual([AWB_A])
  })

  it('a record on heard while the page was shown counts: off at the leave releases 2.5 s on', () => {
    expect(awbAt([[0, off]])).toEqual([])
    expect(
      awbAt([
        [0, off],
        [AWAY_RECORD_OFF_TURN_MS, off]
      ])
    ).toEqual([AWB_A])
  })

  it('the turn counts again after a socket that was not open', () => {
    const down = { ...off, [AWB_A]: awbEntry({ link: 'reconnecting' }, true) }
    expect(
      awbAt([
        [0, off],
        [2_000, down],
        [2_100, off],
        [AWAY_RECORD_OFF_TURN_MS + 100, off]
      ])
    ).toEqual([])
  })
})

describe('an open socket that never says record on', () => {
  const silent = { [AWB_A]: awbEntry(), [AWB_B]: AWB_B_RECORDS }

  it('is released AWAY_NEVER_ON_MS after the watch first saw it open, not before', () => {
    expect(
      awbAt([
        [0, silent],
        [AWAY_NEVER_ON_MS - 1, silent]
      ])
    ).toEqual([])
    expect(
      awbAt([
        [0, silent],
        [AWAY_NEVER_ON_MS, silent]
      ])
    ).toEqual([AWB_A])
  })

  it('counts from when it opened, and a socket that said record on is not this rule', () => {
    const connecting = { ...silent, [AWB_A]: awbEntry({ link: 'connecting' }) }
    expect(
      awbAt([
        [0, connecting],
        [1_000, silent],
        [AWAY_NEVER_ON_MS + 999, silent]
      ])
    ).toEqual([])
    expect(
      awbAt([
        [0, connecting],
        [1_000, silent],
        [AWAY_NEVER_ON_MS + 1_000, silent]
      ])
    ).toEqual([AWB_A])
    expect(
      awbAt([
        [0, on],
        [10 * AWAY_NEVER_ON_MS, on]
      ])
    ).toEqual([])
  })
})

describe('a link the server closed for good', () => {
  it.each(['closed', 'failed'] as const)('releases an on camera at once (%s)', (link) => {
    expect(awbAt([[0, { [AWB_A]: awbEntry({ link }), [AWB_B]: AWB_B_RECORDS }]])).toEqual([AWB_A])
  })

  it('not a link that is reconnecting, nor a capture that ended (inert)', () => {
    const entries = {
      [AWB_A]: awbEntry({ link: 'reconnecting' }, true),
      [AWB_B]: awbEntry({ phase: 'ended', link: 'closed' })
    }
    expect(awbAt([[0, entries]])).toEqual([])
  })
})

// The watch itself, with fake timers and an injected read that shows the session recording.
const awbSession = (recording: boolean): BenchSession => ({
  id: AWB_S1,
  mode: 'real',
  provider: 'local_media',
  status: 'active',
  link: 'streaming',
  label: 'cameras',
  created_at: '2026-11-22T09:00:00Z',
  ended_at: null,
  device: null,
  device_ids: [],
  counts: { ingested: 0, unresolved: 0 },
  last_summary: null,
  mine: true,
  recording: recording
    ? { run_id: '00000000-0000-4000-8000-000000000901', started_at: '2026-11-22T10:00:00Z' }
    : null
})

function awbAway(entries: Record<string, CameraStreamEntry>): void {
  useCameraStreamStore.setState({ entries })
  useCameraHostStore.setState({
    feed: {
      generation: workspaceSessionGeneration(),
      projectId: 'p1',
      email: 'a@example.test',
      parts: [],
      cameraSessions: new Map(),
      sessionsRead: true,
      recordingSessions: new Set(),
      benchRecording: false
    },
    onPage: false,
    kept: new Map(AWB_KEPT)
  })
}

const awbKept = (): string[] => [...useCameraHostStore.getState().kept.keys()]
const awbPass = async (ms = 0): Promise<void> => {
  await act(() => vi.advanceTimersByTimeAsync(ms))
}
const awbPublish = (entry: CameraStreamEntry): void =>
  act(() => useCameraStreamStore.getState().publish(AWB_A, entry))
const awbRecording = vi.fn(() => Promise.resolve([awbSession(true)]))

beforeEach(() => {
  vi.useFakeTimers()
  useWorkspaceStore.getState().reset()
  useCameraStreamStore.setState({ entries: {} })
  useCameraHostStore.getState().reset()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useAwayRecordingWatch, the bounds as time passes', () => {
  it('a direct turn while away releases nothing; a lasting off releases by its own timer', async () => {
    awbAway(on)
    renderHook(() => useAwayRecordingWatch(awbRecording))
    await awbPass()
    awbPublish(off[AWB_A])
    await awbPass(300)
    awbPublish(on[AWB_A])
    await awbPass(ACTIVE_SESSIONS_POLL_MS)
    expect(awbKept()).toEqual([AWB_A, AWB_B])

    awbPublish(off[AWB_A])
    await awbPass(AWAY_RECORD_OFF_TURN_MS - 1)
    expect(awbKept()).toEqual([AWB_A, AWB_B])
    await awbPass(1)
    expect(awbKept()).toEqual([AWB_B])
    expect(releaseCloseOf(AWB_A)).toBe('stopped')
  })

  it('a camera whose socket said on and then off before the leave is released 2.5 s after it', async () => {
    awbAway(off)
    renderHook(() => useAwayRecordingWatch(awbRecording))
    await awbPass(AWAY_RECORD_OFF_TURN_MS - 1)
    expect(awbKept()).toEqual([AWB_A, AWB_B])
    await awbPass(1)
    expect(awbKept()).toEqual([AWB_B])
  })

  it('an open socket that never says on is released at 10 s from its open, by its own timer', async () => {
    awbAway({ [AWB_A]: awbEntry({ link: 'connecting' }), [AWB_B]: AWB_B_RECORDS })
    renderHook(() => useAwayRecordingWatch(awbRecording))
    await awbPass(1_000)
    awbPublish(awbEntry())
    await awbPass(AWAY_NEVER_ON_MS - 1)
    expect(awbKept()).toEqual([AWB_A, AWB_B])
    await awbPass(1)
    expect(awbKept()).toEqual([AWB_B])
  })

  it('a link the server closes while away releases that camera at once', async () => {
    awbAway(on)
    renderHook(() => useAwayRecordingWatch(awbRecording))
    await awbPass()
    awbPublish(awbEntry({ link: 'closed' }, true))
    expect(awbKept()).toEqual([AWB_B])
  })

  it('its timer is cleared with the watch', async () => {
    awbAway(on)
    const { unmount } = renderHook(() => useAwayRecordingWatch(awbRecording))
    await awbPass()
    awbPublish(off[AWB_A])
    unmount()
    expect(vi.getTimerCount()).toBe(0)
  })
})

describe('useAwayRecordingWatch, how a release closes', () => {
  it.each([401, 403, 404])('a %i releases every kept camera as a fault', async (status) => {
    awbAway(on)
    const read = vi.fn().mockRejectedValue(new ApiError(status, 'refused', 'refused'))
    renderHook(() => useAwayRecordingWatch(read))
    await awbPass()
    expect(awbKept()).toEqual([])
    expect(releaseCloseOf(AWB_A)).toBe('capture_ended')
    expect(releaseCloseOf(AWB_B)).toBe('capture_ended')
  })

  it('a good read that no longer shows the recording releases as a stop', async () => {
    awbAway(on)
    renderHook(() => useAwayRecordingWatch(vi.fn(() => Promise.resolve([awbSession(false)]))))
    await awbPass()
    expect(awbKept()).toEqual([])
    expect(releaseCloseOf(AWB_A)).toBe('stopped')
  })
})
