// The Simulation panel's words (SOLUSDEV-330 P9, spec 1.13), exact. Display names of the
// simulators live here only: an unknown provider shows its own word.
import type { NotJudgedReason } from './simulationApi'

const plural = (n: number, one: string, many: string): string => `${n} ${n === 1 ? one : many}`

const WHY: Readonly<Record<NotJudgedReason, string>> = {
  no_part_checked: 'no part was checked',
  rules_not_checkable: 'its rules could not be checked',
  other_routine: 'another routine ran',
  not_finished: 'the run did not finish',
  test_changed: 'the test changed while it ran',
  not_started: 'the routine did not run while the test waited',
  routine_ended: 'the routine stopped before it finished',
  routine_limited: "the robot's limits changed the routine",
  not_in_graph: 'its hardware left the project graph'
}

export const SIMULATION_COPY = {
  title: 'Simulation',
  sub: 'Scenes and tests for this project',
  simulators: {
    title: 'Simulators',
    chip: 'per user',
    yours: (name: string, version: string | null): string =>
      version ? `${name} ${version} · this computer` : `${name} · this computer`,
    notInstalled: (name: string): string => `${name} · not installed on this computer`,
    thisSolus: (name: string): string => `${name} · on this Solus`,
    setup: 'Connected once for you. There is nothing to set up per project.',
    noCompanion: 'Connect the Solus companion on this computer to see your simulators.',
    timedOut: 'Your computer did not answer in time.'
  },
  scenes: {
    title: (n: number): string => `Simulation models · ${n}`,
    run: 'Run',
    empty: 'No simulation model yet. A robot gets one when SOL makes it.',
    more: (n: number): string => `${n} more not shown`,
    line: (parts: number, joints: number): string => `${parts} parts · ${joints} joints`
  },
  files: {
    title: (n: number): string => `Scenes in your sim folders · ${n}`,
    more: (n: number): string => `${n} more not shown`,
    dropped: (n: number): string => `${plural(n, 'file', 'files')} Solus does not read`,
    sync: 'Scenes are files in your sim folders. They follow those files.',
    hint: 'SOL can open one of these when you press Run on Live Bench.'
  },
  tests: {
    title: (n: number): string => `Tests · ${n}`,
    label: 'Tests',
    run: 'Run',
    empty: 'No test yet. Ask SOL to save one.',
    loading: 'Loading the tests…',
    offline: 'The tests could not be read right now.',
    hiddenPart: 'a part you cannot see',
    partLoading: 'a part still loading',
    partUnread: 'a part whose name could not be read',
    unreadable: 'This test cannot be read. Ask SOL to save it again.',
    hardware: 'On hardware it runs in your own live session, after you approve its card.',
    runHardware: 'Run on hardware',
    rules: (n: number): string => `${plural(n, 'rule', 'rules')} it must not raise`
  },
  status: {
    never: 'never run',
    running: 'running in sim',
    unfinished: 'did not finish · in sim',
    passed: (ago: string): string => `passed ${ago} · in sim`,
    failed: (ago: string, n: number): string =>
      `failed ${ago} · ${plural(n, 'finding', 'findings')} · in sim`,
    onHardware: {
      running: 'running on hardware',
      unfinished: 'did not finish · on hardware',
      passed: (ago: string): string => `passed ${ago} · on hardware`,
      failed: (ago: string, n: number): string =>
        `failed ${ago} · ${plural(n, 'finding', 'findings')} · on hardware`
    },
    notJudged: (why: string): string => `not judged · ${why}`,
    why: WHY
  },
  runOnBench: 'Run on Live Bench',
  runOnBenchSub: 'SOL works inside the simulator. Solus has no simulator screen of its own.',
  /** No simulator answers installed and there is no scene file, model or world (P11-B item 8). */
  runOnBenchNothing: 'Nothing to run yet: no simulator is connected and there is no scene.',
  hosted: "Runs on your own computer's Solus.",
  worldRunning: 'A world Solus started is still running in this project.',
  providers: {
    gazebo: 'Gazebo',
    isaac: 'Isaac Sim',
    mujoco: 'MuJoCo'
  } as Readonly<Record<string, string>>
} as const
