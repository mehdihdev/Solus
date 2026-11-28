// SOLUSDEV-330 (merge of SOLUSDEV-326 P8): which robots this bench observes, so the Stop of a
// running routine shows in the bench header for them and for no other robot.
import { describe, expect, it } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { routineRobots } from './routineRobots'

const held = (extra: Partial<BenchSession>): BenchSession =>
  ({ id: 's', mode: 'real', status: 'active', ...extra }) as BenchSession

describe('routineRobots', () => {
  it('names no robot before the session list is read, or with no session', () => {
    expect(routineRobots(null)).toEqual([])
    expect(routineRobots([])).toEqual([])
  })

  it('names the robot a session observes', () => {
    expect(routineRobots([held({ robot_entity_id: 'r1' })])).toEqual(['r1'])
  })

  it('counts a session of a robot’s parts as observing that robot', () => {
    const parts = held({
      robot_entity_id: null,
      subject: { kind: 'parts', root_id: 'r2', name: 'arm', part_ids: ['a', 'b'] }
    })
    expect(routineRobots([parts])).toEqual(['r2'])
  })

  it('names each robot once, in the sessions’ order, and skips a session with no root', () => {
    const sessions = [
      held({
        robot_entity_id: 'r1',
        subject: { kind: 'robot', root_id: 'r1', name: 'a', part_ids: [] }
      }),
      held({ robot_entity_id: null, subject: null }),
      held({ robot_entity_id: 'r3' }),
      held({ robot_entity_id: 'r1' })
    ]
    expect(routineRobots(sessions)).toEqual(['r1', 'r3'])
  })
})
