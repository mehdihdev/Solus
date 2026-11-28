import type { BenchSession } from '../../../lib/api/resources'

/** The robots this bench's sessions observe, each once, in the sessions' order: the Stop of a
 *  running routine shows in the bench header for them (SOLUSDEV-326 P8). A session of a robot's
 *  parts counts as observing that robot. A root that is not a robot is harmless here: the
 *  running row's status names the robot it moves, and the Stop shows for that robot only. */
export function routineRobots(sessions: readonly BenchSession[] | null): string[] {
  const roots = (sessions ?? []).flatMap((session) => [
    session.robot_entity_id,
    session.subject?.root_id
  ])
  return [...new Set(roots.filter((id): id is string => typeof id === 'string' && id !== ''))]
}
