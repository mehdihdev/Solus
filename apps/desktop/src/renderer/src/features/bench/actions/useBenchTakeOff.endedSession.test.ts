// Security review of 12e56b30 (L1): `Take off the bench` on a `session` item follows the §9 rule
// for every item kind. Each session of the person's own that then carries nothing left on the
// bench is stopped, also one only that item kept on the bench (a replay of its parts started
// later, or the person's own hardware session), and a recorded one is asked about first. A
// session item whose own session ended no longer leaves its other sessions running unseen.
import { describe, expect, it } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import type { BenchItem, PartView } from '../benchScreen.types'
import { planTakeOff } from './useBenchTakeOff'

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const ARM = uuid(10)
const SERVO1 = uuid(11)
const SERVO2 = uuid(12)
const SIM = uuid(101)
const REPLAY = uuid(102)
const BOARD = uuid(103)
const RUN = uuid(201)

const VIEWS = [SERVO1, SERVO2].map(
  (id) => ({ entity_id: id, root_id: ARM, name: id, robot_name: 'Fake arm' }) as PartView
)
const session = (
  id: string,
  status: BenchSession['status'],
  extra: Partial<BenchSession> = {}
): BenchSession =>
  ({
    id,
    mode: 'sim',
    status,
    label: 'Gazebo p9_arm/fake_arm',
    mine: true,
    part_ids: [SERVO1, SERVO2],
    subject: null,
    recording: null,
    ...extra
  }) as unknown as BenchSession
const stale: BenchItem = { id: SIM, kind: 'session', via: 'sol', added_at: 1 }

describe('planTakeOff: a session item', () => {
  it('whose session ended still stops the own session only it kept on the bench', () => {
    const replay = session(REPLAY, 'active')
    const sessions = [session(SIM, 'ended'), replay]
    const plan = planTakeOff({ items: [stale] }, { item: stale }, VIEWS, sessions)

    expect(plan.removed).toEqual([SERVO1, SERVO2])
    expect(plan.stop).toEqual([replay])
    expect(plan.recorded).toBe(false)
  })

  it('stops an own real session carrying only its parts, and asks first when it records', () => {
    const board = session(BOARD, 'active', {
      mode: 'real',
      label: 'Desk board',
      recording: { run_id: RUN } as BenchSession['recording']
    })
    const own = session(SIM, 'active')
    const plan = planTakeOff({ items: [stale] }, { item: stale }, VIEWS, [own, board])

    expect(plan.stop).toEqual([own, board])
    expect(plan.recorded).toBe(true)
    expect(plan.runIds).toEqual([RUN])
  })

  it("never stops a teammate's session that carries its parts", () => {
    const theirs = session(REPLAY, 'active', { mine: false })
    const plan = planTakeOff({ items: [stale] }, { item: stale }, VIEWS, [
      session(SIM, 'ended'),
      theirs
    ])

    expect(plan.stop).toEqual([])
  })
})
