// SOLUSDEV-330 P8-14: the twin's body states (live-bench.md §6 "Digital twin"): finding over live
// over design only; a live body never turns grey; the ghost only with a commanded position; the
// legend lists only the states present.
import { describe, expect, it } from 'vitest'
import { TWIN_COPY } from './twinCopy.constants'
import type { Twin, TwinBinding, TwinBody } from './twin.types'
import {
  commandedChannel,
  twinBodyStates,
  twinGhost,
  type TwinFinding,
  type TwinPartData,
  type TwinPoint
} from './twinStates'

const ROOT = 'root-1'
const ROBOT = 'robot-1'
const NOW = 1_000_000
const IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]

const body = (id: string, name: string, linkedPartId: string | null): TwinBody => ({
  cadNodeId: id,
  name,
  rootId: ROOT,
  groupId: null,
  parentBody: null,
  jointId: null,
  matrix: IDENTITY,
  bboxMinM: [0, 0, 0],
  bboxMaxM: [0.1, 0.1, 0.1],
  mesh: null,
  reason: 'preparing',
  linkedPartId
})

const binding = (partId: string, cadNodeId: string, channel: string): TwinBinding => ({
  partId,
  cadNodeId,
  jointId: 'joint-1',
  channel,
  zero: 0,
  direction: 1,
  zeroState: 'not_confirmed',
  lower: null,
  upper: null,
  status: 'bound',
  reason: null
})

const twinOf = (bodies: TwinBody[], bindings: TwinBinding[] = []): Twin => ({
  roots: [{ id: ROOT, name: 'Arm assembly', kind: 'auto', robotId: ROBOT, sceneModelId: null }],
  bodies,
  joints: [],
  groups: [],
  bindings,
  links: [],
  syncedAt: null,
  cut: 0,
  pinned: false
})

const point = (ageMs: number, v = 1, unit: string | null = 'deg'): TwinPoint => ({
  t: NOW - ageMs,
  v,
  unit
})

const partWith = (entries: [string, TwinPoint][]): TwinPartData => ({ points: new Map(entries) })

const finding = (id: string, subjects: string[], robotId: string | null = ROBOT): TwinFinding => ({
  id,
  subjects,
  robot_id: robotId
})

const statesOf = (
  twin: Twin,
  parts: [string, TwinPartData][] = [],
  findings: TwinFinding[] = [],
  hiddenParts: ReadonlySet<string> = new Set()
): ReturnType<typeof twinBodyStates> =>
  twinBodyStates({ twin, parts: new Map(parts), findings, hiddenParts, now: NOW })

describe('twinBodyStates', () => {
  it('puts a finding over live over design only', () => {
    const twin = twinOf([
      body('a', 'elbow', 'p1'),
      body('b', 'wrist', 'p2'),
      body('c', 'base', null)
    ])
    const parts: [string, TwinPartData][] = [
      ['p1', partWith([['elbow.position', point(1000)]])],
      ['p2', partWith([['wrist.position', point(1000)]])]
    ]
    const states = statesOf(twin, parts, [finding('f1', ['p1'])])
    expect(states.bodies.get('a')?.state).toBe('finding')
    expect(states.bodies.get('a')?.findingIds).toEqual(['f1'])
    expect(states.bodies.get('b')?.state).toBe('live')
    expect(states.bodies.get('c')?.state).toBe('design')
    expect(states.bodies.get('c')?.label).toBe(TWIN_COPY.designOnly('base'))
    expect(states.outlinedRoots).toEqual([])
  })

  it('outlines the root for a finding with no part subject, and no body', () => {
    const twin = twinOf([body('a', 'elbow', 'p1')])
    const states = statesOf(twin, [['p1', partWith([])]], [finding('f9', [ROBOT])])
    expect(states.outlinedRoots).toEqual([ROOT])
    expect(states.bodies.get('a')?.state).toBe('live')
    expect(states.legend).toContain('finding')
  })

  it('outlines no root for a finding of another robot', () => {
    const states = statesOf(twinOf([body('a', 'elbow', null)]), [], [finding('f9', [], 'other')])
    expect(states.outlinedRoots).toEqual([])
  })

  it('reads notOnBench for a body whose linked part is not on the bench', () => {
    const states = statesOf(twinOf([body('a', 'wrist', 'p9')]))
    expect(states.bodies.get('a')).toMatchObject({
      state: 'design',
      label: TWIN_COPY.notOnBench('wrist')
    })
  })
})

describe('twinBodyStates freshness and names', () => {
  it('reads live with lastData for a point 4 s old', () => {
    const twin = twinOf([body('a', 'elbow', 'p1')])
    const states = statesOf(twin, [['p1', partWith([['elbow.position', point(4000)]])]])
    expect(states.bodies.get('a')).toMatchObject({
      state: 'live',
      dimmed: false,
      label: TWIN_COPY.lastData('elbow', '4 s')
    })
  })

  it('reads live dimmed with lastData for a point 11 s old, never grey', () => {
    const twin = twinOf([body('a', 'elbow', 'p1')])
    const states = statesOf(twin, [['p1', partWith([['elbow.position', point(11_000)]])]])
    expect(states.bodies.get('a')).toMatchObject({
      state: 'live',
      dimmed: true,
      label: TWIN_COPY.lastData('elbow', '11 s')
    })
    expect(states.legend).toEqual(['live'])
  })

  it('takes the newest point of the part across its channels', () => {
    const twin = twinOf([body('a', 'elbow', 'p1')])
    const part = partWith([
      ['elbow.position', point(30_000)],
      ['elbow.current', point(2000)]
    ])
    const states = statesOf(twin, [['p1', part]])
    expect(states.bodies.get('a')).toMatchObject({ dimmed: false })
    expect(states.bodies.get('a')?.label).toBe(TWIN_COPY.lastData('elbow', '2 s'))
  })

  it('reads live dimmed with no label for a part on the bench with no point yet', () => {
    const states = statesOf(twinOf([body('a', 'elbow', 'p1')]), [['p1', partWith([])]])
    expect(states.bodies.get('a')).toMatchObject({ state: 'live', dimmed: true, label: null })
  })

  it('reads hiddenBody for a hidden part, never its name', () => {
    const states = statesOf(twinOf([body('a', 'secret arm', 'p7')]), [], [], new Set(['p7']))
    expect(states.bodies.get('a')).toMatchObject({ state: 'design', label: TWIN_COPY.hiddenBody })
  })

  it('reads hiddenBody for a body with no name', () => {
    const states = statesOf(twinOf([body('a', '', null)]))
    expect(states.bodies.get('a')?.label).toBe(TWIN_COPY.hiddenBody)
  })
})

describe('twinBodyStates ghost and legend', () => {
  it('draws the ghost only with a <role>.commanded_position point', () => {
    const twin = twinOf(
      [body('a', 'elbow', 'p1'), body('b', 'wrist', 'p2')],
      [binding('p1', 'a', 'elbow.position'), binding('p2', 'b', 'wrist.position')]
    )
    const parts: [string, TwinPartData][] = [
      [
        'p1',
        partWith([
          ['elbow.position', point(500)],
          ['elbow.commanded_position', point(500)]
        ])
      ],
      ['p2', partWith([['wrist.position', point(500)]])]
    ]
    const states = statesOf(twin, parts)
    expect(states.bodies.get('a')?.ghost).toBe(true)
    expect(states.bodies.get('b')?.ghost).toBe(false)
    expect(states.legend).toEqual(['live', 'expected'])
  })

  it('draws no ghost for a binding that is not moved', () => {
    const notMoved: TwinBinding = {
      ...binding('p1', 'a', 'elbow.position'),
      status: 'not_moved',
      reason: 'two_joints'
    }
    const parts: [string, TwinPartData][] = [
      ['p1', partWith([['elbow.commanded_position', point(500)]])]
    ]
    const states = statesOf(twinOf([body('a', 'elbow', 'p1')], [notMoved]), parts)
    expect(states.bodies.get('a')?.ghost).toBe(false)
    expect(states.legend).not.toContain('expected')
  })

  it('lists only the states present, in the legend order', () => {
    const twin = twinOf([body('a', 'elbow', 'p1'), body('c', 'base', null)])
    const states = statesOf(twin, [['p1', partWith([])]], [finding('f1', ['p1'])])
    expect(states.legend).toEqual(['design', 'finding'])
    expect(statesOf(twinOf([])).legend).toEqual([])
  })
})

describe('twinGhost', () => {
  it('names the commanded joints and the bodies they move', () => {
    const twin: Twin = {
      ...twinOf(
        [body('a', 'elbow', 'p1'), { ...body('b', 'hand', null), parentBody: 'a' }],
        [binding('p1', 'a', 'elbow.position')]
      ),
      joints: [
        {
          id: 'joint-1',
          kind: 'revolute',
          parentBody: 'base',
          childBody: 'a',
          axis: [0, 0, 1],
          originM: [0, 0, 0],
          fromMateOrder: true
        }
      ]
    }
    const commanded = partWith([['elbow.commanded_position', point(100)]])
    const ghost = twinGhost(twin, statesOf(twin, [['p1', commanded]]))
    expect([...ghost.joints]).toEqual(['joint-1'])
    expect([...ghost.shown].sort()).toEqual(['a', 'b'])
    const none = twinGhost(twin, statesOf(twin, [['p1', partWith([])]]))
    expect(none.joints.size + none.shown.size).toBe(0)
  })
})

describe('commandedChannel', () => {
  it('swaps the last segment for commanded_position', () => {
    expect(commandedChannel('elbow.position')).toBe('elbow.commanded_position')
    expect(commandedChannel('arm.elbow.position')).toBe('arm.elbow.commanded_position')
    expect(commandedChannel('position')).toBe('commanded_position')
  })
})
