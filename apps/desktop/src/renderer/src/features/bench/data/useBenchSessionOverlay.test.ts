// SOLUSDEV-330 P2 fixes (DA1): what this screen started and stopped, laid over the session list
// that is only read every five seconds. Add, take-off and Record decide from the merged list, so
// a session that has just started is known and one that has just stopped no longer counts.
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import {
  overlaidSessions,
  settledOverlay,
  useBenchSessionOverlay,
  type BenchSessionOverlay,
  type SessionOverlayEntries
} from './useBenchSessionOverlay'

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = uuid(9000)
const ARM = uuid(10)
const ELBOW = uuid(11)
const WRIST = uuid(12)
const T0 = Date.parse('2026-11-19T10:00:00Z')
/** Two reads of the session list: after that long the list is the truth again. */
const GRACE_MS = 10_000

type Subject = NonNullable<BenchSession['subject']>
const picked = (partIds: string[]): Subject => ({
  kind: 'parts',
  root_id: ARM,
  name: 'Arm',
  part_ids: partIds
})
const session = (n: number, extra: Partial<BenchSession> = {}): BenchSession =>
  ({
    id: uuid(100 + n),
    mode: 'real',
    status: 'active',
    link: 'streaming',
    mine: true,
    part_ids: [],
    subject: null,
    recording: null,
    ...extra
  }) as BenchSession

const NOTHING: SessionOverlayEntries = { started: [], stopped: [] }
const started = (held: BenchSession, at = T0): SessionOverlayEntries => ({
  started: [{ session: held, at }],
  stopped: []
})
const stopped = (id: string, at = T0): SessionOverlayEntries => ({
  started: [],
  stopped: [{ id, at }]
})

describe('overlaidSessions', () => {
  it('is the list as it was read while this screen started and stopped nothing', () => {
    const polled = [session(1)]

    expect(overlaidSessions(polled, NOTHING)).toBe(polled)
    expect(overlaidSessions(null, NOTHING)).toBeNull()
  })

  it('adds a session this screen started that the list does not show yet', () => {
    const polled = [session(1)]
    const fresh = session(2, { subject: picked([ELBOW]) })

    expect(overlaidSessions(polled, started(fresh))).toEqual([session(1), fresh])
    // The list has not been read at all yet: what was started is known all the same.
    expect(overlaidSessions(null, started(fresh))).toEqual([fresh])
  })

  it('shows what an attach widened the session to, and keeps the facts the list read', () => {
    const recording = { run_id: uuid(700), started_at: '2026-11-19T09:59:00Z' }
    const listed = session(1, { subject: picked([ELBOW]), part_ids: [ELBOW], recording })
    const widened = session(1, { subject: picked([ELBOW, WRIST]) })

    expect(overlaidSessions([listed], started(widened))).toEqual([
      { ...listed, subject: picked([ELBOW, WRIST]) }
    ])
  })

  it('reads a session this screen stopped as ended, whatever the list still says', () => {
    const listed = session(1, { part_ids: [ELBOW] })
    const other = session(2)

    expect(overlaidSessions([listed, other], stopped(listed.id))).toEqual([
      { ...listed, status: 'ended' },
      other
    ])
  })

  it('never brings back a session the list says has ended', () => {
    const ended = session(1, { status: 'ended', subject: picked([ELBOW]) })
    const mine = session(1, { subject: picked([ELBOW, WRIST]) })

    expect(overlaidSessions([ended], started(mine))).toEqual([ended])
  })

  it('leaves out a session that was started and then stopped here', () => {
    const fresh = session(2)
    const both: SessionOverlayEntries = {
      started: [{ session: fresh, at: T0 }],
      stopped: [{ id: fresh.id, at: T0 }]
    }

    expect(overlaidSessions([], both)).toEqual([])
  })
})

describe('settledOverlay', () => {
  it('keeps a start the list does not show yet, and drops it once the list shows the same', () => {
    const fresh = session(2, { subject: picked([ELBOW]) })
    const held = started(fresh)

    expect(settledOverlay(held, [], T0 + 1000)).toBe(held)
    expect(settledOverlay(held, [{ ...fresh }], T0 + 5000)).toEqual(NOTHING)
  })

  it('keeps a widened session until the list shows the same parts', () => {
    const widened = session(1, { subject: picked([ELBOW, WRIST]) })
    const held = started(widened)

    expect(settledOverlay(held, [session(1, { subject: picked([ELBOW]) })], T0 + 1000)).toBe(held)
    expect(
      settledOverlay(held, [session(1, { subject: picked([WRIST, ELBOW]) })], T0 + 5000)
    ).toEqual(NOTHING)
  })

  it('drops a start the list says has ended', () => {
    const held = started(session(2))

    expect(settledOverlay(held, [session(2, { status: 'ended' })], T0 + 1000)).toEqual(NOTHING)
  })

  it('drops a stop once the list shows the session ended or no longer shows it', () => {
    const held = stopped(uuid(101))

    expect(settledOverlay(held, [session(1)], T0 + 1000)).toBe(held)
    expect(settledOverlay(held, [session(1, { status: 'ended' })], T0 + 5000)).toEqual(NOTHING)
    expect(settledOverlay(held, [], T0 + 5000)).toEqual(NOTHING)
  })

  it('believes the list again after two reads, whatever it shows', () => {
    const widened = started(session(1, { subject: picked([ELBOW, WRIST]) }))
    const listed = [session(1, { subject: picked([ELBOW]) })]

    expect(settledOverlay(widened, listed, T0 + GRACE_MS)).toBe(widened)
    expect(settledOverlay(widened, listed, T0 + GRACE_MS + 1)).toEqual(NOTHING)
    expect(settledOverlay(stopped(uuid(101)), listed, T0 + GRACE_MS + 1)).toEqual(NOTHING)
    expect(settledOverlay(started(session(2)), [], T0 + GRACE_MS + 1)).toEqual(NOTHING)
  })

  it('keeps everything while the list is unknown, within the two reads', () => {
    const held = started(session(2))

    expect(settledOverlay(held, null, T0 + 1000)).toBe(held)
    expect(settledOverlay(held, null, T0 + GRACE_MS + 1)).toEqual(NOTHING)
  })
})

type Props = { polled: BenchSession[] | null; projectId: string }
const mount = (polled: BenchSession[] | null): RenderHookResult<BenchSessionOverlay, Props> =>
  renderHook((props: Props) => useBenchSessionOverlay(props.projectId, props.polled), {
    initialProps: { polled, projectId: PROJECT }
  })

describe('useBenchSessionOverlay', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(T0)
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('returns the read list itself until something is started or stopped here', () => {
    const polled = [session(1)]
    const { result } = mount(polled)

    expect(result.current.sessions).toBe(polled)
    expect(mount(null).result.current.sessions).toBeNull()
  })

  it('knows a session from its start answer, before the next read of the list', () => {
    const { result, rerender } = mount([])
    const fresh = session(2, { subject: picked([ELBOW]) })
    act(() => result.current.noteStarted(fresh))
    expect(result.current.sessions).toEqual([fresh])

    // The next read shows it: the list is the truth again, and is returned as it was read.
    const read = [{ ...fresh, part_ids: [ELBOW] }]
    vi.setSystemTime(T0 + 5000)
    rerender({ polled: read, projectId: PROJECT })
    expect(result.current.sessions).toBe(read)
  })

  it('counts a session it stopped as ended until the list says so itself', () => {
    const live = session(1, { part_ids: [ELBOW] })
    const { result, rerender } = mount([live])
    act(() => result.current.noteStopped(live.id))
    expect(result.current.sessions).toEqual([{ ...live, status: 'ended' }])

    // A read that was already on its way still says active: the stop is believed.
    rerender({ polled: [{ ...live }], projectId: PROJECT })
    expect(result.current.sessions?.[0].status).toBe('ended')

    const read = [{ ...live, status: 'ended' as const }]
    vi.setSystemTime(T0 + 5000)
    rerender({ polled: read, projectId: PROJECT })
    expect(result.current.sessions).toBe(read)
  })
})

describe('useBenchSessionOverlay: a start and a stop of one session, and its scope', () => {
  it('forgets a start once the same session is stopped here', () => {
    const { result } = mount([])
    const fresh = session(2)
    act(() => result.current.noteStarted(fresh))
    act(() => result.current.noteStopped(fresh.id))

    expect(result.current.sessions).toEqual([])
  })

  it('a session started again after a stop counts as open', () => {
    const live = session(1)
    const { result } = mount([live])
    act(() => result.current.noteStopped(live.id))
    act(() => result.current.noteStarted({ ...live, subject: picked([ELBOW]) }))

    expect(result.current.sessions).toEqual([{ ...live, subject: picked([ELBOW]) }])
  })

  it('carries nothing over to another project', () => {
    const { result, rerender } = mount([])
    act(() => result.current.noteStarted(session(2)))
    rerender({ polled: [], projectId: uuid(9001) })

    expect(result.current.sessions).toEqual([])
  })

  it('settles by time while the list cannot be read: an unknown list reads unknown again', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(T0)
    const { result, rerender } = mount([])
    const fresh = session(2)
    act(() => result.current.noteStarted(fresh))
    rerender({ polled: null, projectId: PROJECT })
    expect(result.current.sessions).toEqual([fresh])

    await act(() => vi.advanceTimersByTimeAsync(GRACE_MS - 1000))
    expect(result.current.sessions).toEqual([fresh])

    await act(() => vi.advanceTimersByTimeAsync(2000))
    expect(result.current.sessions).toBeNull()
    vi.useRealTimers()
  })

  it('settles a stop by time while the list is not read again', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(T0)
    const live = session(1)
    const polled = [live]
    const { result } = mount(polled)
    act(() => result.current.noteStopped(live.id))
    expect(result.current.sessions?.[0].status).toBe('ended')

    await act(() => vi.advanceTimersByTimeAsync(GRACE_MS + 1000))
    expect(result.current.sessions).toBe(polled)
    vi.useRealTimers()
  })

  it('sets no timer while nothing is laid over the list, and clears its timer on unmount', async () => {
    vi.useFakeTimers()
    const { result, unmount } = mount([])
    expect(vi.getTimerCount()).toBe(0)
    act(() => result.current.noteStarted(session(2)))
    expect(vi.getTimerCount()).toBe(1)

    unmount()
    expect(vi.getTimerCount()).toBe(0)
    vi.useRealTimers()
  })

  it('keeps its two callbacks stable', () => {
    const { result, rerender } = mount([])
    const { noteStarted, noteStopped } = result.current
    rerender({ polled: [session(1)], projectId: PROJECT })

    expect(result.current.noteStarted).toBe(noteStarted)
    expect(result.current.noteStopped).toBe(noteStopped)
  })
})

// Round 4, ruling E2.1: whether the list was read is told apart from the merged list, which
// this screen's own start lays over an unread list.
describe('useBenchSessionOverlay: whether the list was read', () => {
  it('answers read false while the list is unknown, even with a start laid over it', () => {
    const { result, rerender } = mount(null)
    expect(result.current.read).toBe(false)
    const fresh = session(2)
    act(() => result.current.noteStarted(fresh))

    expect(result.current.sessions).toEqual([fresh])
    expect(result.current.read).toBe(false)
    rerender({ polled: [], projectId: PROJECT })
    expect(result.current.read).toBe(true)
    rerender({ polled: null, projectId: PROJECT })
    expect(result.current.sessions).toEqual([fresh])
    expect(result.current.read).toBe(false)
  })
})

// SOLUSDEV-330 P5B-05 (spec 1.4, decision 35): the list is kept on screen while its newest read
// failed. The entries stand until the first good read; `known` is what is known now.
type StaleProps = { polled: BenchSession[] | null; stale: boolean }
const mountStale = (
  polled: BenchSession[] | null,
  stale: boolean
): RenderHookResult<BenchSessionOverlay, StaleProps> =>
  renderHook((props: StaleProps) => useBenchSessionOverlay(PROJECT, props.polled, props.stale), {
    initialProps: { polled, stale }
  })

describe('useBenchSessionOverlay: a stale list', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(T0)
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('lets a start stand past its grace while stale, and settles it at the first good read', async () => {
    const kept = [session(1)]
    const { result, rerender } = mountStale(kept, true)
    const fresh = session(2, { subject: picked([ELBOW]) })
    act(() => result.current.noteStarted(fresh))
    await act(() => vi.advanceTimersByTimeAsync(3 * GRACE_MS))
    expect(result.current.sessions).toEqual([session(1), fresh])

    const read = [session(1), { ...fresh, part_ids: [ELBOW] }]
    rerender({ polled: read, stale: false })
    expect(result.current.sessions).toBe(read)
  })

  it('arms no settling timer while stale, and arms one again once the list is fresh', () => {
    const kept = [session(1)]
    const { result, rerender } = mountStale(kept, true)
    act(() => result.current.noteStarted(session(2)))
    expect(vi.getTimerCount()).toBe(0)

    rerender({ polled: kept, stale: false })
    expect(vi.getTimerCount()).toBe(1)
  })

  it('knows only its own entries while stale, and the shown list once fresh', () => {
    const kept = [session(1)]
    const { result, rerender } = mountStale(kept, true)
    const fresh = session(2)
    act(() => result.current.noteStarted(fresh))

    expect(result.current.sessions).toEqual([session(1), fresh])
    expect(result.current.known).toEqual([fresh])
    rerender({ polled: kept, stale: false })
    expect(result.current.known).toEqual(result.current.sessions)
    expect(result.current.known).toEqual([session(1), fresh])
  })

  it('knows nothing while stale with nothing of its own, and the list itself when fresh', () => {
    const kept = [session(1)]
    const { result, rerender } = mountStale(kept, true)

    expect(result.current.sessions).toBe(kept)
    expect(result.current.known).toBeNull()
    rerender({ polled: kept, stale: false })
    expect(result.current.known).toBe(kept)
  })

  it('answers read false while stale, though the list is shown', () => {
    const kept = [session(1)]
    const { result, rerender } = mountStale(kept, true)

    expect(result.current.sessions).toBe(kept)
    expect(result.current.read).toBe(false)
    rerender({ polled: kept, stale: false })
    expect(result.current.read).toBe(true)
  })

  it('keeps a stop ended over a stale list that still shows the session active', async () => {
    const live = session(1, { part_ids: [ELBOW] })
    const { result } = mountStale([live], true)
    act(() => result.current.noteStopped(live.id))
    await act(() => vi.advanceTimersByTimeAsync(3 * GRACE_MS))

    expect(result.current.sessions).toEqual([{ ...live, status: 'ended' }])
    // A stop laid over nothing names nothing: what is known now is unknown.
    expect(result.current.known).toBeNull()
  })
})

// Round 3, R6 ruling 1 (findings #4, #5): a list kept from an earlier mount and not read in this
// one is shown, but known only as a stale list is: `known` is the entries alone, `read` false.
describe('useBenchSessionOverlay: a list not read in this mount', () => {
  it('treats it as stale for known and read, and shows it', () => {
    const kept = [session(1, { part_ids: [ELBOW] })]
    const { result, rerender } = renderHook(
      (props: { readHere: boolean }) =>
        useBenchSessionOverlay(PROJECT, kept, false, props.readHere),
      { initialProps: { readHere: false } }
    )
    expect(result.current.sessions).toBe(kept)
    expect(result.current.known).toBeNull()
    expect(result.current.read).toBe(false)
    const fresh = session(2)
    act(() => result.current.noteStarted(fresh))
    expect(result.current.known).toEqual([fresh])

    rerender({ readHere: true })
    expect(result.current.known).toEqual([...kept, fresh])
    expect(result.current.read).toBe(true)
  })
})
