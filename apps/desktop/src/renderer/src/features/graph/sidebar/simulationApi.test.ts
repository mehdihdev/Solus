// The Simulation panel's client (SOLUSDEV-330 P9-14): the read route's strict decoder (spec
// 1.11), a stored test's decoder (1.3), the status words (1.13) and the part words.
import { describe, expect, it, vi } from 'vitest'
import type { ApiClient } from '../../../lib/api/client'
import type { SolusEntry } from '../../../lib/api/resources'
import {
  decodeBenchSimulation,
  decodeStoredTest,
  getBenchSimulation,
  isTestRunning,
  partWords,
  testStatus,
  type StoredTestRow
} from './simulationApi'
import { SIMULATION_COPY } from './simulationCopy.constants'

const SCENE_ID = '11111111-1111-4111-8111-111111111111'
const ROBOT_ID = '22222222-2222-4222-8222-222222222222'
const PART_A = '33333333-3333-4333-8333-333333333333'
const PART_B = '44444444-4444-4444-8444-444444444444'
const SESSION_ID = '55555555-5555-4555-8555-555555555555'
const FINDING_ID = '66666666-6666-4666-8666-666666666666'
const USER_ID = '77777777-7777-4777-8777-777777777777'
const HEX = 'a'.repeat(64)

/** The server's `BenchSimulationOut` (spec 1.11), as JSON. */
function serverSimulation(): Record<string, unknown> {
  return {
    runner: true,
    companion: 'connected',
    simulators: [
      {
        provider: 'gazebo',
        on_server: false,
        installed: true,
        version: '8.9.0',
        connected: true,
        runnable: true,
        owned_running: 1,
        attached_running: 0,
        reason: null
      }
    ],
    scenes: [
      {
        id: SCENE_ID,
        name: 'rover_sim',
        robot_id: ROBOT_ID,
        robot_name: 'Rover',
        parts: 6,
        joints: 4,
        compiled: true
      }
    ],
    scenes_more: 0,
    files: [{ provider: 'gazebo', ref: 'worlds/arena.sdf' }],
    files_more: 0,
    files_dropped: 2,
    roots: 1,
    owned_world: { provider: 'gazebo', yours: true }
  }
}

/** A stored `StoredBenchTest` (spec 1.3), as `GET /solus` answers its payload. */
function storedTest(): Record<string, unknown> {
  return {
    schema_version: 1,
    spec: {
      schema_version: 1,
      part_ids: [PART_A, PART_B],
      routine: {
        kind: 'joint_trajectory',
        duration_s: 10.0,
        waypoints: [
          { t_s: 0.0, targets: [{ part_id: PART_A, rad: 0.0 }] },
          { t_s: 5.0, targets: [{ part_id: PART_A, rad: 1.2 }] }
        ],
        sweep: null
      },
      pass_rule: [
        {
          rule_ids: ['current_over_rating', 'position_tracking_error'],
          part_ids: [PART_B],
          severity_at_least: 'warning'
        },
        { rule_ids: ['current_over_rating'], part_ids: [], severity_at_least: 'critical' }
      ],
      notes: 'Watch the elbow.\nAnd the motor.'
    },
    fingerprint: HEX,
    last_result: null,
    running: null
  }
}

function entry(payload: unknown, over: Partial<SolusEntry> = {}): SolusEntry {
  return {
    id: 'entry-1',
    section: 'tests',
    subsection: null,
    kind: 'sol',
    author: 'sol',
    text: 'Elbow sweep',
    payload: payload as Record<string, unknown>,
    name: null,
    artifact_id: null,
    entity_id: 'node-1',
    media_type: null,
    size_bytes: null,
    created_by: USER_ID,
    created_at: '2026-11-22T10:00:00Z',
    updated_at: '2026-11-22T10:00:00Z',
    ...over
  }
}

function result(over: Record<string, unknown>): Record<string, unknown> {
  return {
    verdict: 'passed',
    where: 'sim',
    at: '2026-11-22T10:00:00Z',
    fingerprint: HEX,
    session_id: SESSION_ID,
    run_id: null,
    sim_run_id: null,
    failing: [],
    failing_count: 0,
    reason: null,
    ...over
  }
}

function running(expiresAt: string): Record<string, unknown> {
  return {
    session_id: SESSION_ID,
    run_id: null,
    started_by: USER_ID,
    started_at: '2026-11-22T10:00:00Z',
    expires_at: expiresAt,
    fingerprint: HEX,
    routed_digest: 'b'.repeat(64),
    provider: 'gazebo',
    opened_session: true,
    opened_recording: false
  }
}

/** A hardware test's running mark as P9H-02 writes it (spec 1.2). */
function hardwareRunning(expiresAt: string): Record<string, unknown> {
  return {
    ...running(expiresAt),
    where: 'hardware',
    robot_id: ROBOT_ID,
    provider: 'hardware',
    opened_session: false,
    opened_recording: false
  }
}

const failing = (n: number): Record<string, unknown>[] =>
  Array.from({ length: n }, () => ({
    finding_id: FINDING_ID,
    rule_id: 'current_over_rating',
    part_id: PART_B,
    severity: 'critical',
    at: '2026-11-22T10:00:03Z'
  }))

describe('decodeBenchSimulation', () => {
  it("takes the server's shape and answers it in the client's words", () => {
    expect(decodeBenchSimulation(serverSimulation())).toEqual({
      runner: true,
      companion: 'connected',
      simulators: [
        {
          provider: 'gazebo',
          onServer: false,
          installed: true,
          version: '8.9.0',
          connected: true,
          runnable: true,
          ownedRunning: 1,
          attachedRunning: 0,
          reason: null
        }
      ],
      scenes: [
        {
          id: SCENE_ID,
          name: 'rover_sim',
          robotId: ROBOT_ID,
          robotName: 'Rover',
          parts: 6,
          joints: 4,
          compiled: true
        }
      ],
      scenesMore: 0,
      files: [{ provider: 'gazebo', ref: 'worlds/arena.sdf' }],
      filesMore: 0,
      filesDropped: 2,
      roots: 1,
      ownedWorld: { provider: 'gazebo', yours: true }
    })
  })

  it('reads where a simulator runs from its on_server key', () => {
    const base = serverSimulation()
    const row = { ...(base.simulators as object[])[0], on_server: true }
    expect(decodeBenchSimulation({ ...base, simulators: [row] }).simulators[0].onServer).toBe(true)
  })

  it('takes the empty answer of a person with no companion', () => {
    const decoded = decodeBenchSimulation({
      ...serverSimulation(),
      companion: 'not_connected',
      simulators: [],
      scenes: [],
      files: [],
      files_dropped: 0,
      roots: null,
      owned_world: null
    })
    expect(decoded.companion).toBe('not_connected')
    expect(decoded.roots).toBeNull()
    expect(decoded.ownedWorld).toBeNull()
  })

  it('takes 500 files and 200 scenes, the bounds themselves', () => {
    const base = serverSimulation()
    const files = Array.from({ length: 500 }, (_, i) => ({ provider: 'gazebo', ref: `w/${i}.sdf` }))
    const scenes = Array.from({ length: 200 }, () => (base.scenes as unknown[])[0])
    const decoded = decodeBenchSimulation({ ...base, files, scenes, files_more: 7, scenes_more: 3 })
    expect(decoded.files).toHaveLength(500)
    expect(decoded.scenes).toHaveLength(200)
    expect(decoded.filesMore).toBe(7)
    expect(decoded.scenesMore).toBe(3)
  })

  it.each(REFUSED)('refuses %s', (_, change) => {
    expect(() => decodeBenchSimulation(change(serverSimulation()))).toThrow(/Invalid simulation/)
  })
})

describe("decodeBenchSimulation — the companion's untrusted version", () => {
  it('takes an empty version and keeps every other section', () => {
    const base = serverSimulation()
    const row = { ...(base.simulators as object[])[0], version: '' }
    const decoded = decodeBenchSimulation({ ...base, simulators: [row] })
    expect(decoded.simulators[0].version).toBe('')
    expect(decoded.scenes).toHaveLength(1)
    expect(decoded.files).toHaveLength(1)
    expect(decoded.ownedWorld).toEqual({ provider: 'gazebo', yours: true })
  })
})

type Change = [string, (raw: Record<string, unknown>) => unknown]
/** A copy of `raw` without `keys`. */
function without(raw: Record<string, unknown>, ...keys: string[]): Record<string, unknown> {
  return Object.fromEntries(Object.entries(raw).filter(([key]) => !keys.includes(key)))
}

const REFUSED: Change[] = [
  ['an unknown key', (raw) => ({ ...raw, extra: 1 })],
  [
    'an unknown key in a row',
    (raw) => ({ ...raw, scenes: [{ ...(raw.scenes as object[])[0], path: '/x' }] })
  ],
  [
    '501 files',
    (raw) => ({
      ...raw,
      files: Array.from({ length: 501 }, () => ({ provider: 'gazebo', ref: 'a.sdf' }))
    })
  ],
  [
    '201 scenes',
    (raw) => ({ ...raw, scenes: Array.from({ length: 201 }, () => (raw.scenes as object[])[0]) })
  ],
  ['a negative count', (raw) => ({ ...raw, files_more: -1 })],
  ['a fractional count', (raw) => ({ ...raw, scenes_more: 1.5 })],
  ['a negative roots', (raw) => ({ ...raw, roots: -1 })],
  ['a companion word outside the three', (raw) => ({ ...raw, companion: 'offline' })],
  ['a missing field', (raw) => without(raw, 'runner')],
  ['a scene id that is no uuid', (raw) => ({ ...raw, scenes: [{ id: 'x' }] })],
  [
    'a provider outside its pattern',
    (raw) => ({ ...raw, files: [{ provider: 'Gazebo Sim', ref: 'a.sdf' }] })
  ],
  [
    'a file ref that climbs out',
    (raw) => ({ ...raw, files: [{ provider: 'gazebo', ref: '../secret.sdf' }] })
  ],
  [
    'an absolute file ref',
    (raw) => ({ ...raw, files: [{ provider: 'gazebo', ref: '/etc/a.sdf' }] })
  ],
  ['a dotfile ref', (raw) => ({ ...raw, files: [{ provider: 'gazebo', ref: 'w/.hidden.sdf' }] })],
  [
    'a ref of 17 components',
    (raw) => ({
      ...raw,
      files: [{ provider: 'gazebo', ref: Array.from({ length: 17 }, () => 'a').join('/') }]
    })
  ],
  [
    'nine simulators',
    (raw) => ({
      ...raw,
      simulators: Array.from({ length: 9 }, () => (raw.simulators as object[])[0])
    })
  ],
  [
    'a simulator row without on_server',
    (raw) => ({
      ...raw,
      simulators: [without((raw.simulators as Record<string, unknown>[])[0], 'on_server')]
    })
  ],
  [
    'a simulator row whose on_server is not a boolean',
    (raw) => ({ ...raw, simulators: [{ ...(raw.simulators as object[])[0], on_server: 'yes' }] })
  ],
  [
    'a version past 64 characters',
    (raw) => ({
      ...raw,
      simulators: [{ ...(raw.simulators as object[])[0], version: 'v'.repeat(65) }]
    })
  ],
  ['an array', () => []],
  ['null', () => null]
]

describe('getBenchSimulation', () => {
  it("reads the project's route through the typed client and decodes it", async () => {
    const request = vi.fn().mockResolvedValue(serverSimulation())
    const client = { request, requestPage: vi.fn() } as unknown as ApiClient
    const read = await getBenchSimulation('p 1', client)
    expect(request).toHaveBeenCalledWith('/projects/p%201/bench/simulation')
    expect(read.scenes[0].robotName).toBe('Rover')
  })

  it('refuses a response it cannot read', async () => {
    const client = {
      request: vi.fn().mockResolvedValue({ runner: true }),
      requestPage: vi.fn()
    } as unknown as ApiClient
    await expect(getBenchSimulation('p1', client)).rejects.toThrow(/Invalid simulation/)
  })
})

describe('decodeStoredTest', () => {
  it('takes a stored payload: ids, clauses and the rule ids it must not raise', () => {
    expect(decodeStoredTest(entry(storedTest()))).toEqual({
      entryId: 'entry-1',
      entityId: 'node-1',
      name: 'Elbow sweep',
      partIds: [PART_A, PART_B],
      clauses: 2,
      rules: ['current_over_rating', 'position_tracking_error'],
      result: null,
      running: null
    })
  })

  it('takes a sweep routine, a result and a running mark', () => {
    const raw = storedTest()
    const spec = raw.spec as Record<string, unknown>
    const sweep = {
      part_id: PART_A,
      lower_rad: -1,
      upper_rad: 1,
      speed_rad_s: 0.5
    }
    const row = decodeStoredTest(
      entry({
        ...raw,
        spec: { ...spec, routine: { kind: 'sweep', duration_s: 5, waypoints: null, sweep } },
        last_result: result({ verdict: 'failed', failing: failing(1), failing_count: 9 }),
        running: running('2026-11-22T10:05:00Z')
      })
    )
    expect(row?.result).toEqual({
      verdict: 'failed',
      where: 'sim',
      at: '2026-11-22T10:00:00Z',
      failingCount: 9,
      reason: null
    })
    expect(row?.running).toEqual({ where: 'sim', expiresAt: '2026-11-22T10:05:00Z' })
  })

  it.each([
    ['a scene ref', 'worlds/arena.sdf'],
    ['a scene ref of 512 characters', 's'.repeat(512)],
    ['a null scene ref', null],
    ['no scene ref', undefined]
  ])('takes a running mark with %s', (_, sceneRef) => {
    const mark = running('2026-11-22T10:05:00Z')
    const withRef = sceneRef === undefined ? mark : { ...mark, scene_ref: sceneRef }
    const row = decodeStoredTest(entry({ ...storedTest(), running: withRef }))
    expect(row?.running).toEqual({ where: 'sim', expiresAt: '2026-11-22T10:05:00Z' })
  })

  it('takes a payload that leaves out the keys with defaults', () => {
    const raw = without(storedTest(), 'last_result', 'running', 'schema_version')
    expect(decodeStoredTest(entry(raw))?.result).toBeNull()
  })

  it.each(UNREADABLE)('answers null for %s', (_, change) => {
    expect(decodeStoredTest(entry(change(storedTest())))).toBeNull()
  })

  it('answers null for an entry of another section or with no name', () => {
    expect(decodeStoredTest(entry(storedTest(), { section: 'goals' }))).toBeNull()
    expect(decodeStoredTest(entry(storedTest(), { text: null }))).toBeNull()
  })
})

describe('decodeStoredTest — a test on hardware (P9H, spec 1.2 and 1.10)', () => {
  it('takes a hardware mark with where and robot_id and a result with routine_end', () => {
    const row = decodeStoredTest(
      entry({
        ...storedTest(),
        last_result: result({
          verdict: 'not_judged',
          where: 'hardware',
          reason: 'routine_ended',
          routine_end: 'stopped',
          run_id: FINDING_ID
        }),
        running: hardwareRunning('2026-11-22T10:08:00Z')
      })
    )
    expect(row?.result).toEqual({
      verdict: 'not_judged',
      where: 'hardware',
      at: '2026-11-22T10:00:00Z',
      failingCount: 0,
      reason: 'routine_ended'
    })
    expect(row?.running).toEqual({ where: 'hardware', expiresAt: '2026-11-22T10:08:00Z' })
  })

  it('tolerates an explicit where sim and robot_id null on a sim mark (the server writes neither)', () => {
    const mark = { ...running('2026-11-22T10:05:00Z'), where: 'sim', robot_id: null }
    const row = decodeStoredTest(entry({ ...storedTest(), running: mark }))
    expect(row?.running).toEqual({ where: 'sim', expiresAt: '2026-11-22T10:05:00Z' })
  })

  it("reads a payload of today's shape, a mark with neither key, as sim", () => {
    const raw = {
      ...storedTest(),
      last_result: result({}),
      running: running('2026-11-22T10:05:00Z')
    }
    const row = decodeStoredTest(entry(raw))
    expect(row?.result?.where).toBe('sim')
    expect(row?.running?.where).toBe('sim')
  })

  it.each(['not_started', 'routine_ended', 'routine_limited', 'not_in_graph'])(
    'takes the reason %s on a hardware result',
    (reason) => {
      // the server writes a not_in_graph result with no session (solus.md, the tests section)
      const gone = reason === 'not_in_graph' ? { session_id: null } : {}
      const last = result({ verdict: 'not_judged', where: 'hardware', reason, ...gone })
      expect(decodeStoredTest(entry({ ...storedTest(), last_result: last }))?.result?.reason).toBe(
        reason
      )
    }
  )
})

const UNREADABLE: Change[] = [
  ['an unknown key', (raw) => ({ ...raw, extra: true })],
  ['a result where of moon', (raw) => ({ ...raw, last_result: result({ where: 'moon' }) })],
  [
    'a capitalised routine_end',
    (raw) => ({ ...raw, last_result: result({ where: 'hardware', routine_end: 'Stopped' }) })
  ],
  [
    'a routine_end that is not a string',
    (raw) => ({ ...raw, last_result: result({ where: 'hardware', routine_end: 7 }) })
  ],
  [
    'an unknown key in the result',
    (raw) => ({ ...raw, last_result: result({ routine: 'sweep' }) })
  ],
  [
    'a running where of moon',
    (raw) => ({ ...raw, running: { ...running('2026-11-22T10:05:00Z'), where: 'moon' } })
  ],
  [
    'a running robot_id that is no uuid',
    (raw) => ({ ...raw, running: { ...hardwareRunning('2026-11-22T10:05:00Z'), robot_id: 'r1' } })
  ],
  [
    'an unknown key in the spec',
    (raw) => ({ ...raw, spec: { ...(raw.spec as object), scene: 'arena' } })
  ],
  ['a bad verdict', (raw) => ({ ...raw, last_result: result({ verdict: 'flaky' }) })],
  [
    'a not_judged result with no reason',
    (raw) => ({ ...raw, last_result: result({ verdict: 'not_judged' }) })
  ],
  [
    'a reason on a passed result',
    (raw) => ({ ...raw, last_result: result({ reason: 'not_finished' }) })
  ],
  [
    'failing findings on a passed result',
    (raw) => ({ ...raw, last_result: result({ failing: failing(1), failing_count: 1 }) })
  ],
  [
    'nine failing findings kept',
    (raw) => ({
      ...raw,
      last_result: result({ verdict: 'failed', failing: failing(9), failing_count: 9 })
    })
  ],
  ['a missing spec', (raw) => without(raw, 'spec')],
  ['a fingerprint that is no digest', (raw) => ({ ...raw, fingerprint: 'abc' })],
  ['a schema version 2', (raw) => ({ ...raw, schema_version: 2 })],
  ['no part', (raw) => ({ ...raw, spec: { ...(raw.spec as object), part_ids: [] } })],
  [
    'a repeated part',
    (raw) => ({ ...raw, spec: { ...(raw.spec as object), part_ids: [PART_A, PART_A] } })
  ],
  ['no clause', (raw) => ({ ...raw, spec: { ...(raw.spec as object), pass_rule: [] } })],
  [
    'a rule id outside its pattern',
    (raw) => ({
      ...raw,
      spec: { ...(raw.spec as object), pass_rule: [{ rule_ids: ['Bad Rule'], part_ids: [] }] }
    })
  ],
  [
    'a routine of another kind',
    (raw) => ({
      ...raw,
      spec: { ...(raw.spec as object), routine: { kind: 'dance', duration_s: 5 } }
    })
  ],
  [
    'a running scene ref of 513 characters',
    (raw) => ({
      ...raw,
      running: { ...running('2026-11-22T10:05:00Z'), scene_ref: 's'.repeat(513) }
    })
  ],
  [
    'a running scene ref that is not a string',
    (raw) => ({ ...raw, running: { ...running('2026-11-22T10:05:00Z'), scene_ref: 7 } })
  ],
  [
    'an unknown key in the running mark',
    (raw) => ({ ...raw, running: { ...running('2026-11-22T10:05:00Z'), scene: 'arena' } })
  ],
  ['a payload that is a string', () => 'not a test'],
  ['no payload', () => null]
]

const NOW = Date.parse('2026-11-22T10:03:00Z')
const row = (over: Partial<StoredTestRow>): StoredTestRow => ({
  entryId: 'entry-1',
  entityId: null,
  name: 'Elbow sweep',
  partIds: [PART_A],
  clauses: 1,
  rules: ['current_over_rating'],
  result: null,
  running: null,
  ...over
})
const judged = (
  verdict: 'passed' | 'failed' | 'not_judged',
  failingCount = 0,
  reason: string | null = null,
  where: 'sim' | 'hardware' = 'sim'
): StoredTestRow['result'] => ({
  verdict,
  where,
  at: '2026-11-22T10:00:00Z',
  failingCount,
  reason
})
const mark = (expiresAt: string, where: 'sim' | 'hardware' = 'sim'): StoredTestRow['running'] => ({
  where,
  expiresAt
})

describe('testStatus on hardware', () => {
  const status = (over: Partial<StoredTestRow>): string => testStatus(row(over), NOW)

  it('says running, unfinished, passed and failed, each on hardware', () => {
    expect(status({ running: mark('2026-11-22T10:04:00Z', 'hardware') })).toBe(
      'running on hardware'
    )
    expect(status({ running: mark('2026-11-22T10:03:00Z', 'hardware') })).toBe(
      'did not finish · on hardware'
    )
    expect(status({ result: judged('passed', 0, null, 'hardware') })).toBe(
      'passed 3 min ago · on hardware'
    )
    expect(status({ result: judged('failed', 2, null, 'hardware') })).toBe(
      'failed 3 min ago · 2 findings · on hardware'
    )
    expect(status({ result: judged('failed', 1, null, 'hardware') })).toBe(
      'failed 3 min ago · 1 finding · on hardware'
    )
  })

  it.each([
    ['not_started', 'not judged · the routine did not run while the test waited'],
    ['routine_ended', 'not judged · the routine stopped before it finished'],
    ['routine_limited', "not judged · the robot's limits changed the routine"],
    ['not_in_graph', 'not judged · its hardware left the project graph']
  ])('says why it was not judged: %s', (reason, words) => {
    expect(status({ result: judged('not_judged', 0, reason, 'hardware') })).toBe(words)
  })
})

describe('isTestRunning', () => {
  it('is true only while the mark has not expired, for either place', () => {
    expect(isTestRunning(row({}), NOW)).toBe(false)
    expect(isTestRunning(row({ running: mark('2026-11-22T10:04:00Z') }), NOW)).toBe(true)
    expect(isTestRunning(row({ running: mark('2026-11-22T10:04:00Z', 'hardware') }), NOW)).toBe(
      true
    )
    expect(isTestRunning(row({ running: mark('2026-11-22T10:03:00Z') }), NOW)).toBe(false)
    expect(isTestRunning(row({ running: mark('2026-11-22T10:02:00Z', 'hardware') }), NOW)).toBe(
      false
    )
  })
})

describe('testStatus', () => {
  it('says never run, running before the mark expires, and unfinished past it', () => {
    expect(testStatus(row({}), NOW)).toBe('never run')
    expect(testStatus(row({ running: mark('2026-11-22T10:04:00Z') }), NOW)).toBe('running in sim')
    expect(testStatus(row({ running: mark('2026-11-22T10:03:00Z') }), NOW)).toBe(
      'did not finish · in sim'
    )
    expect(
      testStatus(row({ running: mark('2026-11-22T10:02:00Z'), result: judged('passed') }), NOW)
    ).toBe('did not finish · in sim')
  })

  it('says passed and failed with how long ago and the findings counted', () => {
    expect(testStatus(row({ result: judged('passed') }), NOW)).toBe('passed 3 min ago · in sim')
    expect(testStatus(row({ result: judged('failed', 1) }), NOW)).toBe(
      'failed 3 min ago · 1 finding · in sim'
    )
    expect(testStatus(row({ result: judged('failed', 3) }), NOW)).toBe(
      'failed 3 min ago · 3 findings · in sim'
    )
  })

  it.each([
    ['no_part_checked', 'not judged · no part was checked'],
    ['rules_not_checkable', 'not judged · its rules could not be checked'],
    ['other_routine', 'not judged · another routine ran'],
    ['not_finished', 'not judged · the run did not finish'],
    ['test_changed', 'not judged · the test changed while it ran']
  ])('says why it was not judged: %s', (reason, words) => {
    expect(testStatus(row({ result: judged('not_judged', 0, reason) }), NOW)).toBe(words)
  })
})

describe('partWords', () => {
  it('answers a name from the map and the hidden-part words for an id it does not hold', () => {
    const names = new Map([[PART_A, 'Elbow servo']])
    expect(partWords([PART_A, PART_B], names)).toEqual(['Elbow servo', 'a part you cannot see'])
    expect(partWords([], names)).toEqual([])
  })

  it('answers the given words for an id it does not hold, when names are not read yet', () => {
    const names = new Map([[PART_A, 'Elbow servo']])
    expect(partWords([PART_A, PART_B], names, 'still loading')).toEqual([
      'Elbow servo',
      'still loading'
    ])
  })
})

describe('SIMULATION_COPY', () => {
  it("reads spec 1.13's words exactly", () => {
    const c = SIMULATION_COPY
    expect([c.title, c.sub]).toEqual(['Simulation', 'Scenes and tests for this project'])
    const s = c.simulators
    expect([s.title, s.chip, s.setup, s.noCompanion, s.timedOut]).toEqual([
      'Simulators',
      'per user',
      'Connected once for you. There is nothing to set up per project.',
      'Connect the Solus companion on this computer to see your simulators.',
      'Your computer did not answer in time.'
    ])
    expect(s.yours('Gazebo', '8.9.0')).toBe('Gazebo 8.9.0 · this computer')
    expect(s.yours('Gazebo', null)).toBe('Gazebo · this computer')
    expect(s.notInstalled('Isaac Sim')).toBe('Isaac Sim · not installed on this computer')
    expect(s.thisSolus('MuJoCo')).toBe('MuJoCo · on this Solus')
    expect(c.scenes.title(2)).toBe('Simulation models · 2')
    expect(c.scenes.run).toBe('Run')
    expect(c.scenes.empty).toBe('No simulation model yet. A robot gets one when SOL makes it.')
    expect(c.scenes.more(4)).toBe('4 more not shown')
    expect(c.scenes.line(6, 4)).toBe('6 parts · 4 joints')
    expect(c.files.title(3)).toBe('Scenes in your sim folders · 3')
    expect(c.files.more(5)).toBe('5 more not shown')
    expect(c.files.dropped(1)).toBe('1 file Solus does not read')
    expect(c.files.dropped(2)).toBe('2 files Solus does not read')
    expect(c.files.sync).toBe('Scenes are files in your sim folders. They follow those files.')
    expect(c.files.hint).toBe('SOL can open one of these when you press Run on Live Bench.')
    expect(c.tests.title(1)).toBe('Tests · 1')
    expect([c.tests.run, c.tests.empty, c.tests.hiddenPart, c.tests.unreadable]).toEqual([
      'Run',
      'No test yet. Ask SOL to save one.',
      'a part you cannot see',
      'This test cannot be read. Ask SOL to save it again.'
    ])
    expect(c.tests.hardware).toBe(
      'On hardware it runs in your own live session, after you approve its card.'
    )
    expect(c.tests.runHardware).toBe('Run on hardware')
    expect(c.status.onHardware.running).toBe('running on hardware')
    expect(c.status.onHardware.unfinished).toBe('did not finish · on hardware')
    expect(c.status.onHardware.passed('now')).toBe('passed now · on hardware')
    expect(c.status.onHardware.failed('now', 1)).toBe('failed now · 1 finding · on hardware')
    expect(c.status.onHardware.failed('now', 2)).toBe('failed now · 2 findings · on hardware')
    expect(c.tests.rules(1)).toBe('1 rule it must not raise')
    expect(c.tests.rules(3)).toBe('3 rules it must not raise')
    expect([c.status.never, c.status.running, c.status.unfinished]).toEqual([
      'never run',
      'running in sim',
      'did not finish · in sim'
    ])
    expect(c.status.passed('now')).toBe('passed now · in sim')
    expect(c.status.failed('now', 1)).toBe('failed now · 1 finding · in sim')
    expect(c.status.failed('now', 2)).toBe('failed now · 2 findings · in sim')
    expect(c.status.notJudged('why')).toBe('not judged · why')
    expect(c.status.why).toEqual({
      no_part_checked: 'no part was checked',
      rules_not_checkable: 'its rules could not be checked',
      other_routine: 'another routine ran',
      not_finished: 'the run did not finish',
      test_changed: 'the test changed while it ran',
      not_started: 'the routine did not run while the test waited',
      routine_ended: 'the routine stopped before it finished',
      routine_limited: "the robot's limits changed the routine",
      not_in_graph: 'its hardware left the project graph'
    })
    expect(c.runOnBench).toBe('Run on Live Bench')
    expect(c.runOnBenchSub).toBe(
      'SOL works inside the simulator. Solus has no simulator screen of its own.'
    )
    expect(c.hosted).toBe("Runs on your own computer's Solus.")
    expect(c.worldRunning).toBe('A world Solus started is still running in this project.')
    expect(c.providers).toEqual({ gazebo: 'Gazebo', isaac: 'Isaac Sim', mujoco: 'MuJoCo' })
  })
})
