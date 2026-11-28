// SOLUSDEV-330 P5b D13 (ruling H1.3): `withOwnRecording` lays the header's own start over a
// session list, so the take-off asks from the recording the header shows.
import { describe, expect, it } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { withOwnRecording } from './benchOwnRecording'

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const RUN = uuid(700)
const T0 = '2026-11-18T10:00:00Z'
const LATER = '2026-11-18T10:00:01Z'

const session = (n: number, extra: Partial<BenchSession> = {}): BenchSession =>
  ({
    id: uuid(100 + n),
    mode: 'real',
    status: 'active',
    label: `session ${n}`,
    mine: true,
    part_ids: [],
    subject: null,
    recording: null,
    ...extra
  }) as BenchSession
const LONE = session(1)
const ARM = session(2)
const own = { runId: RUN, startedAt: T0, sessionIds: [LONE.id, ARM.id] }
const laid = { run_id: RUN, started_at: T0 }

describe('withOwnRecording', () => {
  it('lays the recording over the covered rows that are not ended and name none', () => {
    const other = session(3)
    const ended = { ...ARM, status: 'ended' } as BenchSession
    const sessions = [LONE, ended, other]
    const out = withOwnRecording(sessions, own)

    expect(out).not.toBe(sessions)
    expect(out?.[0]).toEqual({ ...LONE, recording: laid })
    expect(out?.[1]).toBe(ended)
    expect(out?.[2]).toBe(other)
    expect(sessions[0].recording).toBeNull()
  })

  it('takes a row with no recording field as one that names none', () => {
    const bare = { ...LONE } as BenchSession
    delete bare.recording
    expect(withOwnRecording([bare], own)?.[0].recording).toEqual(laid)
  })

  it('never replaces a recording a row names', () => {
    const named = { ...LONE, recording: { run_id: uuid(701), started_at: LATER } }
    const sessions = [named, ARM]
    const out = withOwnRecording(sessions, own)

    expect(out?.[0]).toBe(named)
    expect(out?.[1]).toEqual({ ...ARM, recording: laid })
  })

  it('returns its argument itself when nothing changes', () => {
    const sessions = [session(3), { ...LONE, recording: laid }]
    expect(withOwnRecording(sessions, own)).toBe(sessions)
    const list = [LONE]
    expect(withOwnRecording(list, null)).toBe(list)
  })

  it('null in, null out', () => {
    expect(withOwnRecording(null, own)).toBeNull()
    expect(withOwnRecording(null, null)).toBeNull()
  })
})
