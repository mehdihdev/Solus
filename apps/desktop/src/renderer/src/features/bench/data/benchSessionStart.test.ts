// SOLUSDEV-330 P2-10: starting and stopping the connection behind a bench item
// (live-bench.md §7 to §9; bench-sessions.md §2, §4, §5).
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import { createBenchSession, stopBenchSession, type BenchSession } from '../../../lib/api/resources'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchItem, PartView } from '../benchScreen.types'
import {
  connectionOpen,
  partsOnBench,
  sessionCarries,
  startBenchItem,
  stopOwnSessions,
  stopSessions
} from './benchSessionStart'

vi.mock('../../../lib/api/resources', () => ({
  createBenchSession: vi.fn(),
  stopBenchSession: vi.fn()
}))
const create = vi.mocked(createBenchSession)
const stop = vi.mocked(stopBenchSession)

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const ARM = uuid(10)
const SHOULDER = uuid(11)
const ELBOW = uuid(12)
const SENSOR = uuid(20)
const RIG = uuid(30)
const ROVER = uuid(40)
const WHEEL = uuid(41)

const view = (id: string, rootId: string, extra: Partial<PartView> = {}): PartView =>
  ({ entity_id: id, root_id: rootId, name: 'x', plain: false, channels: [], ...extra }) as PartView
/** An arm of two parts, a lone sensor, a plain connection and another robot. */
const VIEWS: PartView[] = [
  view(SHOULDER, ARM),
  view(ELBOW, ARM),
  view(SENSOR, SENSOR),
  view(RIG, RIG, { plain: true }),
  view(WHEEL, ROVER)
]
type Subject = NonNullable<BenchSession['subject']>
const subject = (
  kind: Subject['kind'],
  rootId: string | null,
  partIds: string[] = []
): Subject => ({
  kind,
  root_id: rootId,
  name: 'x',
  part_ids: partIds
})
const session = (n: number, extra: Partial<BenchSession> = {}): BenchSession =>
  ({
    id: uuid(100 + n),
    mode: 'real',
    status: 'active',
    mine: true,
    part_ids: [],
    subject: null,
    ...extra
  }) as BenchSession
const item = (kind: BenchItem['kind'], id: string, partIds?: string[]): BenchItem => ({
  id,
  kind,
  via: 'menu',
  added_at: 1,
  ...(partIds ? { part_ids: partIds } : {})
})
const refusal = (code: string, details?: unknown[]): ApiError =>
  new ApiError(409, code, `refused: ${code}`, details)

beforeEach(() => {
  vi.clearAllMocks()
  create.mockResolvedValue(session(9))
  stop.mockImplementation(async (_project, id) => session(0, { id, status: 'ended' }))
})

describe('startBenchItem', () => {
  it('starts a robot item, and a plain connection, with the robot provider', async () => {
    const started = await startBenchItem('p', item('robot', ARM), VIEWS, [])
    await startBenchItem('p', item('robot', RIG), VIEWS, [])

    expect(create.mock.calls).toEqual([
      ['p', { mode: 'real', config: { provider: 'robot', robot_entity_id: ARM } }],
      ['p', { mode: 'real', config: { provider: 'robot', robot_entity_id: RIG } }]
    ])
    expect(started).toEqual({ session: session(9) })
  })

  it('starts picked parts, and a part item, with the parts provider', async () => {
    await startBenchItem('p', item('robot', ARM, [ELBOW, SHOULDER]), VIEWS, [])
    await startBenchItem('p', item('part', SENSOR), VIEWS, [])

    expect(create.mock.calls).toEqual([
      ['p', { mode: 'real', config: { provider: 'parts', part_ids: [ELBOW, SHOULDER] } }],
      ['p', { mode: 'real', config: { provider: 'parts', part_ids: [SENSOR] } }]
    ])
  })

  it('starts nothing for a session item, the scene and the reserved kind', async () => {
    for (const kind of ['session', 'scene', 'cad'] as const)
      expect(await startBenchItem('p', item(kind, uuid(77)), VIEWS, [])).toEqual({ session: null })

    expect(create).not.toHaveBeenCalled()
  })

  it('starts nothing for an item a visible active session already carries', async () => {
    const teammate = session(1, { mine: false, subject: subject('robot', ARM) })
    const picked = session(2, { subject: subject('parts', ARM, [ELBOW]), part_ids: [ELBOW] })

    expect(await startBenchItem('p', item('robot', ARM), VIEWS, [teammate])).toEqual({
      session: null
    })
    expect(await startBenchItem('p', item('part', ELBOW), VIEWS, [picked])).toEqual({
      session: null
    })
    expect(create).not.toHaveBeenCalled()
  })

  it('starts an item that a session carries only in part, or that an ended one carried', async () => {
    const picked = session(2, { subject: subject('parts', ARM, [ELBOW]), part_ids: [ELBOW] })
    const ended = session(3, { status: 'ended', subject: subject('robot', ARM) })

    await startBenchItem('p', item('robot', ARM), VIEWS, [picked, ended])
    await startBenchItem('p', item('robot', uuid(99)), VIEWS, [picked])

    expect(create).toHaveBeenCalledTimes(2)
  })

  it('starts a part that only a dead session carries, so the server can end that one', async () => {
    const dead = session(4, { link: 'disconnected', part_ids: [SENSOR] })

    const started = await startBenchItem('p', item('part', SENSOR), VIEWS, [dead])

    expect(create.mock.calls).toEqual([
      ['p', { mode: 'real', config: { provider: 'parts', part_ids: [SENSOR] } }]
    ])
    expect(started).toEqual({ session: session(9) })
  })

  it('starts nothing for a part a starting or a streaming session carries', async () => {
    const starting = session(5, { status: 'starting', link: 'disconnected', part_ids: [SENSOR] })
    const streaming = session(6, { link: 'streaming', part_ids: [SENSOR] })

    await startBenchItem('p', item('part', SENSOR), VIEWS, [starting])
    await startBenchItem('p', item('part', SENSOR), VIEWS, [streaming])

    expect(create).not.toHaveBeenCalled()
  })
})

// SOLUSDEV-330 P5-14: a camera is on no brain, so it starts the person's own camera session
// (`local_media`, live-bench.md §7, spec 1.14 W6), beside the hardware session of the rest.
const WRIST_CAM = uuid(13)
const LONE_CAM = uuid(50)
const CAMERA_CHANNELS = [{ name: 'frame', display: 'video' }] as PartView['channels']
const camera = (id: string, rootId: string): PartView =>
  view(id, rootId, { channels: CAMERA_CHANNELS })
/** The arm with a wrist camera, and a lone camera of its own root. */
const CAM_VIEWS: PartView[] = [...VIEWS, camera(WRIST_CAM, ARM), camera(LONE_CAM, LONE_CAM)]
const media = (
  partIds: string[]
): { mode: string; config: { provider: string; part_ids: string[] } } => ({
  mode: 'real',
  config: { provider: 'local_media', part_ids: partIds }
})
const cameraSession = (
  n: number,
  partIds: string[],
  extra: Partial<BenchSession> = {}
): BenchSession =>
  session(n, {
    provider: 'local_media',
    link: 'connected',
    subject: subject('part', partIds[0] ?? null, partIds),
    part_ids: partIds,
    ...extra
  })

describe('startBenchItem: cameras on this computer', () => {
  it('a camera part posts local_media', async () => {
    const started = await startBenchItem('p', item('part', LONE_CAM), CAM_VIEWS, [])

    expect(create.mock.calls).toEqual([['p', media([LONE_CAM])]])
    expect(started).toEqual({ session: session(9) })
  })

  it("a robot with an arm and a camera posts the robot's session and one local_media session", async () => {
    const camSession = cameraSession(8, [WRIST_CAM])
    create.mockResolvedValueOnce(session(9)).mockResolvedValueOnce(camSession)

    const started = await startBenchItem('p', item('robot', ARM), CAM_VIEWS, [])

    expect(create.mock.calls).toEqual([
      ['p', { mode: 'real', config: { provider: 'robot', robot_entity_id: ARM } }],
      ['p', media([WRIST_CAM])]
    ])
    expect(started).toEqual({ session: session(9), camera: camSession })
  })

  it('picks [arm part, camera] send the arm part to the hardware session and the camera to local_media', async () => {
    await startBenchItem('p', item('robot', ARM, [ELBOW, WRIST_CAM]), CAM_VIEWS, [])

    expect(create.mock.calls).toEqual([
      ['p', { mode: 'real', config: { provider: 'parts', part_ids: [ELBOW] } }],
      ['p', media([WRIST_CAM])]
    ])
  })

  // P10 on-screen record, defect 1: a robot computer streams its own camera (named by a topic,
  // not this computer's `uvc:` binding): it starts with the robot's session, never local_media.
  it("a robot computer's camera starts with the robot's session, never local_media", async () => {
    const topicCam = view(WRIST_CAM, ARM, {
      channels: CAMERA_CHANNELS,
      device_keys: ['/camera/image_raw']
    })
    const views = [...VIEWS, topicCam]
    await startBenchItem('p', item('robot', ARM), views, [])
    expect(create.mock.calls).toEqual([
      ['p', { mode: 'real', config: { provider: 'robot', robot_entity_id: ARM } }]
    ])
    create.mockClear()
    await startBenchItem('p', item('robot', ARM, [WRIST_CAM]), views, [])
    expect(create.mock.calls).toEqual([
      ['p', { mode: 'real', config: { provider: 'parts', part_ids: [WRIST_CAM] } }]
    ])
  })

  it('picks of a camera only post local_media and no hardware session', async () => {
    const started = await startBenchItem('p', item('robot', ARM, [WRIST_CAM]), CAM_VIEWS, [])

    expect(create.mock.calls).toEqual([['p', media([WRIST_CAM])]])
    expect(started).toEqual({ session: session(9) })
  })
})

describe('startBenchItem: cameras on this computer, the bound and what is already carried', () => {
  it('more cameras of one root than a start takes post nothing and say so; eight post', async () => {
    const rig = uuid(60)
    const cams = Array.from({ length: 9 }, (_, i) => camera(uuid(61 + i), rig))
    const views = [view(uuid(70), rig), ...cams]

    await expect(startBenchItem('p', item('robot', rig), views, [])).rejects.toThrow(
      BENCH_COPY.menu.tooManyCameras(8)
    )
    expect(create).not.toHaveBeenCalled()

    await startBenchItem('p', item('robot', rig), views.slice(0, 9), [])
    expect(create.mock.calls[1]).toEqual(['p', media(cams.slice(0, 8).map((c) => c.entity_id))])
  })

  it('a camera an open local_media session of mine carries posts nothing', async () => {
    const mine = cameraSession(1, [LONE_CAM])

    expect(await startBenchItem('p', item('part', LONE_CAM), CAM_VIEWS, [mine])).toEqual({
      session: null
    })
    expect(create).not.toHaveBeenCalled()
  })

  it("a camera carried only by a robot session or a teammate's session still posts local_media", async () => {
    const robot = session(2, {
      provider: 'robot',
      subject: subject('robot', ARM),
      link: 'streaming'
    })
    const teammate = cameraSession(3, [WRIST_CAM], { mine: false })
    const ended = cameraSession(4, [WRIST_CAM], { status: 'ended' })

    await startBenchItem('p', item('robot', ARM), CAM_VIEWS, [robot, teammate, ended])

    expect(create.mock.calls).toEqual([['p', media([WRIST_CAM])]])
  })

  it('a hardware start that asks for a restart posts no camera session', async () => {
    create.mockRejectedValueOnce(refusal('restart_required', [{ device_ref: 'serial:board-a' }]))

    const started = await startBenchItem('p', item('robot', ARM), CAM_VIEWS, [])

    expect(started).toEqual({ restart: ['serial:board-a'] })
    expect(create).toHaveBeenCalledTimes(1)
  })

  it('the camera start never sends allow_restart', async () => {
    await startBenchItem('p', item('robot', ARM, [ELBOW, WRIST_CAM]), CAM_VIEWS, [], true)

    expect(create.mock.calls[1]).toEqual(['p', media([WRIST_CAM])])
  })
})

// SOLUSDEV-330 P5-20: a camera refusal never undoes the item's hardware side (R1 to R3).
describe('startBenchItem: a camera start the server refuses', () => {
  const NO_KEY = 'This camera has no device key.'
  const noKey = (): ApiError => new ApiError(422, 'no_device_key', NO_KEY)
  const armSession = session(2, { provider: 'robot', subject: subject('robot', ARM) })

  it('a robot with an arm and a refused camera answers the hardware session and the refusal', async () => {
    create.mockResolvedValueOnce(session(9)).mockRejectedValueOnce(noKey())

    const started = await startBenchItem('p', item('robot', ARM), CAM_VIEWS, [])

    expect(started).toEqual({
      session: session(9),
      cameraRefused: NO_KEY,
      cameraRefusedCode: 'no_device_key'
    })
    expect(create).toHaveBeenCalledTimes(2)
  })

  it('the same refusal with the hardware already carried answers no session and the refusal', async () => {
    create.mockRejectedValueOnce(noKey())

    const started = await startBenchItem('p', item('robot', ARM), CAM_VIEWS, [armSession])

    expect(create.mock.calls).toEqual([['p', media([WRIST_CAM])]])
    expect(started).toEqual({
      session: null,
      cameraRefused: NO_KEY,
      cameraRefusedCode: 'no_device_key'
    })
  })

  it('a lone camera part, and picks that are all cameras, throw the refusal', async () => {
    create.mockRejectedValueOnce(noKey()).mockRejectedValueOnce(noKey())

    await expect(startBenchItem('p', item('part', LONE_CAM), CAM_VIEWS, [])).rejects.toThrow(NO_KEY)
    await expect(
      startBenchItem('p', item('robot', ARM, [WRIST_CAM]), CAM_VIEWS, [])
    ).rejects.toThrow(NO_KEY)
  })

  it('a camera start answered 409 busy or restart beside a hardware plan is a refusal', async () => {
    for (const code of ['device_busy', 'restart_required']) {
      create.mockResolvedValueOnce(session(9))
      create.mockRejectedValueOnce(refusal(code, [{ device_ref: 'serial:board-a' }]))

      const started = await startBenchItem('p', item('robot', ARM), CAM_VIEWS, [])

      expect(started).toEqual({
        session: session(9),
        cameraRefused: `refused: ${code}`,
        cameraRefusedCode: code
      })
    }
  })

  it('a camera start refused for too many sessions carries its code (review r2, finding 6)', async () => {
    create.mockResolvedValueOnce(session(9))
    create.mockRejectedValueOnce(refusal('too_many_sessions'))

    const started = await startBenchItem('p', item('robot', ARM), CAM_VIEWS, [])

    expect(started).toEqual({
      session: session(9),
      cameraRefused: 'refused: too_many_sessions',
      cameraRefusedCode: 'too_many_sessions'
    })
  })

  it('a lone camera part answered 409 busy throws, never answers busy', async () => {
    create.mockRejectedValueOnce(refusal('device_busy', [{ device_ref: 'serial:board-a' }]))

    await expect(startBenchItem('p', item('part', LONE_CAM), CAM_VIEWS, [])).rejects.toThrow(
      'refused: device_busy'
    )
  })
})

describe('connectionOpen', () => {
  it('is true while a session starts, and while an active one has a link that is not down', () => {
    expect(connectionOpen(session(1, { status: 'starting', link: 'disconnected' }))).toBe(true)
    expect(connectionOpen(session(2, { link: 'connected' }))).toBe(true)
    expect(connectionOpen(session(3, { link: 'streaming' }))).toBe(true)
  })

  it('is false for an ended session and for a dead one (active, link disconnected)', () => {
    expect(connectionOpen(session(1, { status: 'ended', link: 'disconnected' }))).toBe(false)
    expect(connectionOpen(session(2, { status: 'ended', link: 'streaming' }))).toBe(false)
    expect(connectionOpen(session(3, { link: 'disconnected' }))).toBe(false)
  })
})

describe('partsOnBench', () => {
  it('is every part the items put on the bench, each once', () => {
    const feed = session(1, { part_ids: [WHEEL] })
    const items = [
      item('robot', ARM),
      item('part', ELBOW),
      item('part', SENSOR),
      item('session', feed.id),
      item('scene', 'scene')
    ]

    expect(partsOnBench(items, VIEWS, [feed])).toEqual([SHOULDER, ELBOW, SENSOR, WHEEL])
    expect(partsOnBench([item('robot', ARM, [ELBOW])], VIEWS, [])).toEqual([ELBOW])
    expect(partsOnBench([], VIEWS, [feed])).toEqual([])
  })
})

describe('a refused start', () => {
  it('resolves restart_required to the boards and never retries by itself', async () => {
    create.mockRejectedValue(
      refusal('restart_required', [
        { device_ref: 'serial:board-a' },
        { device_ref: 'serial:board-b' },
        { note: 'no ref' },
        'not a row'
      ])
    )

    const result = await startBenchItem('p', item('robot', ARM), VIEWS, [])

    expect(result).toEqual({ restart: ['serial:board-a', 'serial:board-b'] })
    expect(create).toHaveBeenCalledTimes(1)
  })

  it('counts a board reference in code points: 512 emoji are a board, 513 are not', async () => {
    const long = '\u{1F916}'.repeat(512)
    create.mockRejectedValue(
      refusal('restart_required', [{ device_ref: long }, { device_ref: `${long}\u{1F916}` }])
    )

    expect(await startBenchItem('p', item('robot', ARM), VIEWS, [])).toEqual({ restart: [long] })
  })

  it('sends allow_restart on the retry', async () => {
    await startBenchItem('p', item('part', SENSOR), VIEWS, [], true)

    expect(create).toHaveBeenCalledWith('p', {
      mode: 'real',
      config: { provider: 'parts', part_ids: [SENSOR] },
      allow_restart: true
    })
  })

  it('resolves device_busy to its holder detail', async () => {
    create.mockRejectedValue(
      refusal('device_busy', [
        { device_ref: 'serial:board-a', holder: 'session' },
        { device_ref: 'serial:board-b', holder: null },
        { device_ref: 'serial:board-c' },
        { holder: 'upload' }
      ])
    )

    expect(await startBenchItem('p', item('robot', ARM), VIEWS, [])).toEqual({
      busy: [
        { device_ref: 'serial:board-a', holder: 'session', program: null },
        { device_ref: 'serial:board-b', holder: null, program: null },
        { device_ref: 'serial:board-c', holder: null, program: null }
      ],
      message: 'refused: device_busy'
    })
  })

  it('passes every other refusal on with the server message', async () => {
    create.mockRejectedValue(refusal('too_many_sessions'))
    await expect(startBenchItem('p', item('robot', ARM), VIEWS, [])).rejects.toThrow(
      'refused: too_many_sessions'
    )

    create.mockRejectedValue(new Error('unreachable'))
    await expect(startBenchItem('p', item('robot', ARM), VIEWS, [])).rejects.toThrow('unreachable')
  })
})

describe('sessionCarries', () => {
  it('is the resolved parts, the picked parts and the whole root of an unpicked subject', () => {
    expect(sessionCarries(session(1, { part_ids: [WHEEL] }), VIEWS)).toEqual([WHEEL])
    expect(
      sessionCarries(
        session(2, { part_ids: [ELBOW], subject: subject('parts', ARM, [ELBOW, SHOULDER]) }),
        VIEWS
      )
    ).toEqual([ELBOW, SHOULDER])
    expect(sessionCarries(session(3, { subject: subject('robot', ARM) }), VIEWS)).toEqual([
      SHOULDER,
      ELBOW
    ])
    expect(sessionCarries(session(4, { subject: subject('part', SENSOR) }), VIEWS)).toEqual([
      SENSOR
    ])
    expect(sessionCarries(session(5, { subject: subject('robot', RIG) }), VIEWS)).toEqual([RIG])
  })

  it('is nothing for a device or scene session that resolved nothing', () => {
    expect(sessionCarries(session(1, { subject: subject('device', null) }), VIEWS)).toEqual([])
    expect(
      sessionCarries(session(2, { mode: 'sim', subject: subject('scene', null) }), VIEWS)
    ).toEqual([])
    expect(sessionCarries(session(3, { part_ids: undefined }), VIEWS)).toEqual([])
  })
})

describe('stopOwnSessions', () => {
  const armSession = session(1, { subject: subject('robot', ARM), part_ids: [SHOULDER, ELBOW] })

  it('returns an own session when the last part it carries is taken off', () => {
    expect(stopOwnSessions([armSession], VIEWS, [ELBOW], [SHOULDER])).toEqual([])
    expect(stopOwnSessions([armSession], VIEWS, [SHOULDER, ELBOW], [SENSOR])).toEqual([armSession])
    expect(stopOwnSessions([armSession], VIEWS, [ELBOW], [])).toEqual([armSession])
  })

  it("returns the silent board's session when its part is taken off", () => {
    const silent = session(2, { subject: subject('part', SENSOR), part_ids: [] })

    expect(stopOwnSessions([silent], VIEWS, [SENSOR], [ELBOW])).toEqual([silent])
  })

  it('returns a session the Hardware page opened: it carried what is taken off', () => {
    const hardware = session(3, { started_via: 'hardware', subject: subject('robot', ARM) })

    expect(stopOwnSessions([hardware], VIEWS, [SHOULDER, ELBOW], [])).toEqual([hardware])
  })

  it('never returns an own session that carried nothing on the bench', () => {
    const otherRobot = session(4, { started_via: 'hardware', subject: subject('robot', ROVER) })
    const rawDevice = session(5, { subject: subject('device', null), part_ids: [] })

    expect(stopOwnSessions([otherRobot, rawDevice], VIEWS, [SHOULDER, ELBOW, SENSOR], [])).toEqual(
      []
    )
  })

  it("never returns a teammate's session or an ended one", () => {
    const teammate = { ...armSession, mine: false }
    const unknownOwner = { ...armSession, mine: undefined }
    const ended = { ...armSession, status: 'ended' as const }

    expect(stopOwnSessions([teammate, unknownOwner, ended], VIEWS, [SHOULDER, ELBOW], [])).toEqual(
      []
    )
    expect(stopOwnSessions(null, VIEWS, [SHOULDER], [])).toEqual([])
  })
})

describe('stopSessions', () => {
  it('stops each session and says which stop failed', async () => {
    stop.mockImplementation(async (_project, id) => {
      if (id === uuid(102)) throw new Error('unreachable')
      return session(0, { id, status: 'ended' })
    })

    const result = await stopSessions('p', [session(1), session(2), session(3)])

    expect(stop.mock.calls.map((call) => call.slice(0, 2))).toEqual([
      ['p', uuid(101)],
      ['p', uuid(102)],
      ['p', uuid(103)]
    ])
    expect(result).toEqual({ stopped: [uuid(101), uuid(103)], failed: [uuid(102)] })
  })
})
