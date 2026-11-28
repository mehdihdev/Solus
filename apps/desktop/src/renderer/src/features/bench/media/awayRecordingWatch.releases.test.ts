// SOLUSDEV-330 P5b round 1, R2 ruling 2: when a kept camera is released off the page. One
// function decides (`awayReleases`, after `observeAway` noted what the watch saw): (a) a good
// away read no longer shows its session recording; (b) its own socket said `record on` and then
// `record off`; (c) the away read is refused for good (401, 403, 404): every kept camera; (d) no
// contact for AWAY_NO_CONTACT_MS: no good away read and its own socket not open. A transient
// failure alone releases nothing.
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { ApiError } from '../../../lib/api/envelope.types'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { workspaceSessionGeneration } from '../../graph/workspaceSession'
import { ACTIVE_SESSIONS_POLL_MS } from '../useActiveBenchSessions'
import {
  AWAY_NO_CONTACT_MS,
  AWAY_RECORD_OFF_TURN_MS,
  awayReleases,
  observeAway,
  useAwayRecordingWatch,
  type AwayCamera,
  type AwayRead
} from './awayRecordingWatch'
import { useCameraHostStore } from './cameraHostStore'
import { useCameraStreamStore, type CameraStreamEntry } from './cameraStreamStore'
import type { CameraStreamState } from './useCameraStream'

const CAM_A = '00000000-0000-4000-8000-0000000000a1'
const CAM_B = '00000000-0000-4000-8000-0000000000b2'
const SESSION_1 = '00000000-0000-4000-8000-000000000101'
const SESSION_2 = '00000000-0000-4000-8000-000000000102'
const KEPT = new Map([
  [CAM_A, SESSION_1],
  [CAM_B, SESSION_2]
])
const NONE: AwayRead = { kind: 'none' }

const arrSession = (id: string, recording = true): BenchSession => ({
  id,
  mode: 'real',
  provider: 'local_media',
  status: 'active',
  link: 'streaming',
  label: 'cam',
  created_at: '2026-11-22T09:00:00Z',
  ended_at: null,
  device: null,
  device_ids: [],
  counts: { ingested: 0, unresolved: 0 },
  last_summary: null,
  mine: true,
  recording: recording
    ? { run_id: '00000000-0000-4000-8000-000000000900', started_at: '2026-11-22T10:00:00Z' }
    : null
})

const LIVE: CameraStreamState = {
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

const arrEntry = (stream: Partial<CameraStreamState> = {}): CameraStreamEntry => ({
  stream: { ...LIVE, ...stream },
  pick: null,
  choose: vi.fn(),
  forget: vi.fn(),
  sessionId: null
})

const watch = (heardOn: boolean, contactAt = 0, offSince: number | null = null): AwayCamera => ({
  heardOn,
  contactAt,
  offSince,
  openSince: null
})
const WATCHED = new Map([
  [CAM_A, watch(false)],
  [CAM_B, watch(false)]
])

describe('awayReleases, case by case', () => {
  const both = { [CAM_A]: arrEntry(), [CAM_B]: arrEntry() }
  const judge = (
    read: AwayRead,
    entries: Record<string, CameraStreamEntry> = both,
    watched: ReadonlyMap<string, AwayCamera> = WATCHED,
    now = 1_000
  ): string[] => awayReleases({ kept: KEPT, entries, watched, read, now })

  it('(a) a good answer releases the cameras whose session it no longer shows recording', () => {
    expect(
      judge({ kind: 'answer', sessions: [arrSession(SESSION_1), arrSession(SESSION_2)] })
    ).toEqual([])
    expect(judge({ kind: 'answer', sessions: [arrSession(SESSION_2)] })).toEqual([CAM_A])
    expect(
      judge({ kind: 'answer', sessions: [arrSession(SESSION_1, false), arrSession(SESSION_2)] })
    ).toEqual([CAM_A])
  })

  it('(b) its own socket said record on and has said record off for the turn: that camera only', () => {
    const lasting = new Map([
      [CAM_A, watch(true, 1_000, 1_000 - AWAY_RECORD_OFF_TURN_MS)],
      [CAM_B, watch(false, 1_000)]
    ])
    expect(judge(NONE, both, lasting)).toEqual([CAM_A])
    // Round 2, R4 ruling 1: a record off just said may be a direct turn.
    const fresh = new Map([
      [CAM_A, watch(true, 1_000, 1_000)],
      [CAM_B, watch(false, 1_000)]
    ])
    expect(judge(NONE, both, fresh)).toEqual([])
  })

  it('(b) a socket that never said record on, or that is not open, releases nothing', () => {
    expect(judge(NONE)).toEqual([])
    const heard = new Map([
      [CAM_A, watch(true)],
      [CAM_B, watch(true)]
    ])
    const entries = {
      [CAM_A]: arrEntry({ link: 'reconnecting' }),
      [CAM_B]: arrEntry({ recording: true })
    }
    expect(judge(NONE, entries, heard)).toEqual([])
  })

  it('(c) a refusal for good releases every kept camera', () => {
    expect(judge({ kind: 'refused' })).toEqual([CAM_A, CAM_B])
  })

  it('(d) no contact for AWAY_NO_CONTACT_MS releases only a camera on whose socket is not open', () => {
    const entries = { [CAM_A]: arrEntry({ link: 'reconnecting' }), [CAM_B]: arrEntry() }
    expect(judge(NONE, entries, WATCHED, AWAY_NO_CONTACT_MS - 1)).toEqual([])
    expect(judge(NONE, entries, WATCHED, AWAY_NO_CONTACT_MS)).toEqual([CAM_A, CAM_B])
    // CAM_B's open socket is contact: observeAway brings its contactAt up to now.
    const seen = observeAway(WATCHED, KEPT, entries, NONE, AWAY_NO_CONTACT_MS)
    expect(judge(NONE, entries, seen, AWAY_NO_CONTACT_MS)).toEqual([CAM_A])
  })

  it('(d) a capture that ended or failed stays kept, inert (its window says so on return)', () => {
    const entries = {
      [CAM_A]: arrEntry({ phase: 'ended', link: null }),
      [CAM_B]: arrEntry({ phase: 'failed', link: 'closed' })
    }
    expect(judge(NONE, entries, WATCHED, 10 * AWAY_NO_CONTACT_MS)).toEqual([])
  })
})

// Round 3, R6 ruling 7 (finding #3): an open socket saying `record on` stays while it says so,
// unless a good read no longer shows its session active and recording (a).
describe('awayReleases, a socket that says record on', () => {
  it('stays while nothing is read, and (a) releases it once a good answer drops its session', () => {
    const entries = { [CAM_A]: arrEntry({ recording: true }), [CAM_B]: arrEntry() }
    const watched = new Map([
      [CAM_A, watch(true)],
      [CAM_B, watch(false)]
    ])
    const judge = (read: AwayRead): string[] =>
      awayReleases({ kept: KEPT, entries, watched, read, now: 1_000 })

    expect(judge(NONE)).toEqual([])
    expect(judge({ kind: 'answer', sessions: [arrSession(SESSION_2)] })).toEqual([CAM_A])
  })
})

describe('observeAway', () => {
  it('starts each kept camera at the leave, hearing the record on its socket says then', () => {
    const entries = { [CAM_A]: arrEntry({ recording: true }), [CAM_B]: arrEntry({ link: null }) }
    const seen = observeAway(new Map(), KEPT, entries, NONE, 500)
    expect(seen.get(CAM_A)).toEqual({
      heardOn: true,
      contactAt: 500,
      offSince: null,
      openSince: 500
    })
    expect(seen.get(CAM_B)).toEqual({
      heardOn: false,
      contactAt: 500,
      offSince: null,
      openSince: null
    })
  })

  it('a good answer is contact for every camera; a failed read or a refusal is not', () => {
    const entries = {
      [CAM_A]: arrEntry({ link: 'reconnecting' }),
      [CAM_B]: arrEntry({ link: null })
    }
    const answer: AwayRead = { kind: 'answer', sessions: [] }
    expect(observeAway(WATCHED, KEPT, entries, answer, 900).get(CAM_B)?.contactAt).toBe(900)
    expect(observeAway(WATCHED, KEPT, entries, NONE, 900).get(CAM_B)?.contactAt).toBe(0)
    expect(
      observeAway(WATCHED, KEPT, entries, { kind: 'refused' }, 900).get(CAM_A)?.contactAt
    ).toBe(0)
  })

  it('keeps what it heard, and forgets a camera no longer kept', () => {
    const heard = new Map([
      [CAM_A, watch(true)],
      ['gone', watch(true)]
    ])
    const seen = observeAway(heard, KEPT, { [CAM_A]: arrEntry() }, NONE, 10)
    expect(seen.get(CAM_A)?.heardOn).toBe(true)
    expect(seen.has('gone')).toBe(false)
  })
})

// The watch itself: what it releases off the page, through an injected read.
const arrKept = (): [string, string][] => [...useCameraHostStore.getState().kept.entries()]

function arrAway(entries: Record<string, CameraStreamEntry>): void {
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
    kept: new Map(KEPT)
  })
}

const arrPass = async (ms = 0): Promise<void> => {
  await act(() => vi.advanceTimersByTimeAsync(ms))
}

beforeEach(() => {
  vi.useFakeTimers()
  useWorkspaceStore.getState().reset()
  useCameraStreamStore.setState({ entries: {} })
  useCameraHostStore.getState().reset()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useAwayRecordingWatch releases', () => {
  const recordingAnswer = (): Promise<BenchSession[]> =>
    Promise.resolve([arrSession(SESSION_1), arrSession(SESSION_2)])

  it('(b) the camera whose own socket says record off after record on, once it lasts', async () => {
    arrAway({ [CAM_A]: arrEntry({ recording: true }), [CAM_B]: arrEntry({ recording: true }) })
    renderHook(() => useAwayRecordingWatch(vi.fn(recordingAnswer)))
    await arrPass()
    expect(arrKept()).toEqual([...KEPT])

    act(() => useCameraStreamStore.getState().publish(CAM_A, arrEntry({ recording: false })))
    expect(arrKept()).toEqual([...KEPT])
    await arrPass(AWAY_RECORD_OFF_TURN_MS)

    expect(arrKept()).toEqual([[CAM_B, SESSION_2]])
  })

  it('(b) not a reconnect: a socket down drops record with no word of the server', async () => {
    arrAway({ [CAM_A]: arrEntry({ recording: true }), [CAM_B]: arrEntry() })
    renderHook(() => useAwayRecordingWatch(vi.fn(recordingAnswer)))
    await arrPass()

    act(() =>
      useCameraStreamStore
        .getState()
        .publish(CAM_A, arrEntry({ link: 'reconnecting', recording: false }))
    )

    expect(arrKept()).toEqual([...KEPT])
  })

  it.each([401, 403, 404])('(c) a %i releases every kept camera', async (status) => {
    arrAway({ [CAM_A]: arrEntry(), [CAM_B]: arrEntry() })
    const read = vi.fn().mockRejectedValue(new ApiError(status, 'refused', 'refused'))
    renderHook(() => useAwayRecordingWatch(read))
    await arrPass()

    expect(arrKept()).toEqual([])
  })

  // B's open socket says record on: it stays for its own word (round 2, R4 ruling 3).
  it('(d) no contact: only the camera whose socket stays closed, and only after the bound', async () => {
    arrAway({ [CAM_A]: arrEntry({ link: 'reconnecting' }), [CAM_B]: arrEntry({ recording: true }) })
    const read = vi.fn().mockRejectedValue(new Error('unreachable'))
    renderHook(() => useAwayRecordingWatch(read))
    await arrPass(AWAY_NO_CONTACT_MS - ACTIVE_SESSIONS_POLL_MS)
    expect(arrKept()).toEqual([...KEPT])

    await arrPass(ACTIVE_SESSIONS_POLL_MS)
    expect(arrKept()).toEqual([[CAM_B, SESSION_2]])
  })

  it('(d) a good read is contact: the bound counts again from it', async () => {
    arrAway({ [CAM_A]: arrEntry({ link: 'reconnecting' }), [CAM_B]: arrEntry({ recording: true }) })
    const read = vi.fn(recordingAnswer)
    renderHook(() => useAwayRecordingWatch(read))
    await arrPass(AWAY_NO_CONTACT_MS - ACTIVE_SESSIONS_POLL_MS)
    read.mockRejectedValue(new Error('unreachable'))
    await arrPass(AWAY_NO_CONTACT_MS - 2 * ACTIVE_SESSIONS_POLL_MS)
    expect(arrKept()).toEqual([...KEPT])

    await arrPass(2 * ACTIVE_SESSIONS_POLL_MS)
    expect(arrKept()).toEqual([[CAM_B, SESSION_2]])
  })

  it('a transient failure alone releases nothing', async () => {
    arrAway({ [CAM_A]: arrEntry({ recording: true }), [CAM_B]: arrEntry({ recording: true }) })
    const read = vi.fn().mockRejectedValue(new ApiError(503, 'unavailable', 'unavailable'))
    renderHook(() => useAwayRecordingWatch(read))
    await arrPass(3 * AWAY_NO_CONTACT_MS)

    expect(arrKept()).toEqual([...KEPT])
  })
})
