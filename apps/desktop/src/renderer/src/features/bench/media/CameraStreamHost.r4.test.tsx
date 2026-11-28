// SOLUSDEV-330 P5C review round 4 (rulings R2, R3): the REAL camera host with the REAL capture
// hook over a fake camera. The test decides when each open goes live, fails, or its track ends,
// and counts the opens in flight or live per device: at no open and after no event may two parts
// have one on the same camera. Round 4's and round 5's scenarios step by step, then a seeded walk
// (a small LCG: no Math.random, no Date) over picks, ties and the camera's own events, asserting
// four invariants after every event against the test's own log. No camera opens.
import { act, render } from '@testing-library/react'
import { useLayoutEffect, type ReactElement } from 'react'
import { beforeEach, describe, expect, it } from 'vitest'
import type { BenchPart, PartView } from '../benchScreen.types'
import { pickKey, useCameraPickStore } from './cameraPicks'
import type { CameraSource } from './cameraSource'
import { CameraStreamHost } from './CameraStreamHost'
import {
  selectCameraStream,
  useCameraStreamStore,
  type CameraStreamEntry
} from './cameraStreamStore'
import type { CameraTie } from './cameraTie'
import {
  useCameraStream,
  type CameraDeps,
  type CameraStreamInput,
  type CameraStreamState
} from './useCameraStream'
import { UcsEncoder, UcsSender, UcsSource, frame } from './useCameraStream.testRig'
import type { CameraTies } from './useCameraTies'

const R4_PROJECT = 'p1'
const R4_EMAIL = 'a@example.test'
const R4_LABEL = 'Desk Cam (046d:0825)'
const R4_SESSIONS: ReadonlyMap<string, string> = new Map()
const R4_UNTIED: CameraTies = { ties: new Map<string, CameraTie>(), again: () => undefined }
/** The ties every part has: none (untied) unless a test names some. */
let r4TieSet: CameraTies = R4_UNTIED
/** As useCameraTies: the ties of the parts that run only. */
const r4Ties = (running: readonly BenchPart[]): CameraTies => {
  const ids = new Set(running.map((part) => part.partId))
  const ties = new Map([...r4TieSet.ties].filter(([id]) => ids.has(id)))
  return { ties, again: r4TieSet.again }
}

interface R4Open {
  part: string
  device: string
  outcome: 'inflight' | 'live' | 'failed'
  source: UcsSource | null
  resolve: (source: CameraSource) => void
  reject: (error: Error) => void
}

/** Every open asked of the fake camera, in order. */
let opens: R4Open[] = []
/** Each mounted part's device, as its capture hook was last handed it (set before paint). */
let current = new Map<string, string | null>()
/** Opens that started or went live while another part had one in flight or live there. */
let clashes: string[] = []

const r4Status = (open: R4Open): R4Open['outcome'] | 'closed' =>
  open.source !== null && open.source.stop.mock.calls.length > 0 ? 'closed' : open.outcome

function r4LastOpen(part: string): R4Open | undefined {
  for (let k = opens.length - 1; k >= 0; k -= 1) if (opens[k].part === part) return opens[k]
  return undefined
}

/** The device the part has an open in flight or live on, now (its current run's), else null. */
function r4Active(part: string): string | null {
  const device = current.get(part) ?? null
  const last = r4LastOpen(part)
  if (device === null || last === undefined || last.device !== device) return null
  const status = r4Status(last)
  return status === 'inflight' || status === 'live' ? device : null
}

const r4Others = (part: string, device: string): string[] =>
  [...current.keys()].filter((other) => other !== part && r4Active(other) === device)

function r4Deps(part: string): CameraDeps {
  return {
    openSource: (device) =>
      new Promise<CameraSource>((resolve, reject) => {
        const busy = r4Others(part, device)
        if (busy.length > 0) clashes.push(`open ${part} ${device} while ${busy.join(',')}`)
        opens.push({ part, device, outcome: 'inflight', source: null, resolve, reject })
      }),
    makeSender: (sessionId) => new UcsSender(sessionId),
    encoder: { makeEncoder: (init) => new UcsEncoder(init) },
    thumbnail: async () => new Uint8ClampedArray(64 * 36 * 4),
    luma: async () => new Uint8Array(64 * 64),
    now: () => 1_700_000_000_000
  }
}

const r4DepsByPart = new Map<string, CameraDeps>()

/** The real hook, handed the fake camera; it notes the device it was handed before paint. */
function useR4Stream(input: CameraStreamInput): CameraStreamState {
  const id = input.part.entity_id
  const device = input.deviceId
  useLayoutEffect(() => {
    current.set(id, device)
    return () => {
      current.delete(id)
    }
  }, [id, device])
  let deps = r4DepsByPart.get(id)
  if (deps === undefined) {
    deps = r4Deps(id)
    r4DepsByPart.set(id, deps)
  }
  return useCameraStream({ ...input, deps })
}

const r4Part = (id: string): BenchPart => ({
  partId: id,
  itemId: id,
  addedAt: 1,
  kind: 'camera',
  view: { entity_id: id, device_keys: [`usb:${id}`], channels: [] } as unknown as PartView
})

const r4Host = (parts: readonly BenchPart[]): ReactElement => (
  <CameraStreamHost
    projectId={R4_PROJECT}
    parts={parts}
    cameraSessions={R4_SESSIONS}
    email={R4_EMAIL}
    useStream={useR4Stream}
    useTies={r4Ties}
  />
)

const r4Pick = (part: string, deviceId: string): void =>
  useCameraPickStore
    .getState()
    .setPick(pickKey(R4_EMAIL, R4_PROJECT, part), { deviceId, label: R4_LABEL })
const r4Entry = (part: string): CameraStreamEntry | null =>
  selectCameraStream(useCameraStreamStore.getState(), part)
const r4Log = (): string[] => opens.map((open) => `${open.part} ${open.device}`)

/** Every device with two parts holding an open in flight or live on it. */
function r4Doubles(): string[] {
  const parts = [...current.keys()]
  return parts.flatMap((part) => {
    const device = r4Active(part)
    const others = device === null ? [] : r4Others(part, device)
    return others.length > 0 ? [`${part}+${others.join(',')}:${device}`] : []
  })
}

async function r4Flush(): Promise<void> {
  for (let round = 0; round < 2; round += 1) {
    await act(async () => {
      for (let tick = 0; tick < 8; tick += 1) await Promise.resolve()
    })
  }
}

function r4GoLive(open: R4Open): void {
  open.source = new UcsSource()
  open.outcome = 'live'
  const busy = r4Active(open.part) === open.device ? r4Others(open.part, open.device) : []
  if (busy.length > 0) clashes.push(`live ${open.part} ${open.device} while ${busy.join(',')}`)
  open.resolve(open.source)
}

function r4FailOpen(open: R4Open): void {
  open.outcome = 'failed'
  open.reject(new Error('busy'))
}

async function r4Do(step: () => void): Promise<void> {
  await act(async () => step())
  await r4Flush()
}

beforeEach(() => {
  localStorage.clear()
  useCameraPickStore.setState({ picks: {} })
  useCameraStreamStore.setState({ entries: {} })
  opens = []
  current = new Map()
  clashes = []
  r4DepsByPart.clear()
  r4TieSet = R4_UNTIED
})

describe("round 4's scenarios, step by step, with the real capture hook", () => {
  it('the busy camera: A fails, B takes it and fails, then nothing more opens', async () => {
    r4Pick('A', 'd')
    r4Pick('B', 'd')
    const parts = [r4Part('A'), r4Part('B')]
    const { rerender } = render(r4Host(parts))
    await r4Flush()
    expect(r4Log()).toEqual(['A d'])
    await r4Do(() => r4FailOpen(opens[0]))
    expect(r4Log()).toEqual(['A d', 'B d'])
    expect(r4Entry('A')).toMatchObject({ deviceId: 'd', stream: { phase: 'failed' } })
    expect(r4Doubles()).toEqual([])
    await r4Do(() => r4FailOpen(opens[1]))
    for (let k = 0; k < 6; k += 1) {
      rerender(r4Host(parts))
      await r4Flush()
    }
    expect(r4Log()).toEqual(['A d', 'B d'])
    expect(clashes).toEqual([])
    expect(r4Doubles()).toEqual([])
    expect(r4Entry('A')).toMatchObject({ deviceId: 'd', stream: { phase: 'failed' } })
    expect(r4Entry('B')).toMatchObject({ deviceId: 'd', stream: { phase: 'failed' } })
  })

  it('the USB glitch: E ends, L takes it and fails; E stays saying it stopped, nothing reopens', async () => {
    r4Pick('E', 'd')
    r4Pick('L', 'd')
    const parts = [r4Part('E'), r4Part('L')]
    const { rerender } = render(r4Host(parts))
    await r4Flush()
    await r4Do(() => r4GoLive(opens[0]))
    await r4Do(() => opens[0].source?.push(frame(0)))
    expect(r4Entry('E')?.stream.phase).toBe('live')
    await r4Do(() => opens[0].source?.fakeTrack.dispatchEvent(new Event('ended')))
    expect(r4Log()).toEqual(['E d', 'L d'])
    expect(r4Entry('E')).toMatchObject({ deviceId: 'd', stream: { phase: 'ended' } })
    expect(r4Doubles()).toEqual([])
    await r4Do(() => r4FailOpen(opens[1]))
    for (let k = 0; k < 6; k += 1) {
      rerender(r4Host(parts))
      await r4Flush()
    }
    expect(r4Log()).toEqual(['E d', 'L d'])
    expect(clashes).toEqual([])
    expect(r4Entry('E')).toMatchObject({ deviceId: 'd', stream: { phase: 'ended' } })
    expect(r4Entry('L')).toMatchObject({ deviceId: 'd', stream: { phase: 'failed' } })
  })

  it('the camera back: L goes live; Change camera on E asks, and d is not offered', async () => {
    r4Pick('E', 'd')
    r4Pick('L', 'd')
    const parts = [r4Part('E'), r4Part('L')]
    render(r4Host(parts))
    await r4Flush()
    await r4Do(() => r4FailOpen(opens[0]))
    await r4Do(() => r4GoLive(opens[1]))
    expect(r4Entry('E')).toMatchObject({ deviceId: 'd', stream: { phase: 'failed' } })
    expect(r4Entry('L')?.stream.phase).toBe('live')
    await r4Do(() => r4Entry('E')?.forget())
    expect(r4Entry('E')).toMatchObject({ deviceId: null, pick: null, taken: ['d'] })
    expect(r4Entry('E')?.stream.phase).toBe('no_pick')
    expect(r4Log()).toEqual(['E d', 'L d'])
    expect(r4Entry('L')?.stream.phase).toBe('live')
    expect(clashes).toEqual([])
  })
})

const r4HereD: CameraTie = { kind: 'here', deviceId: 'd', label: R4_LABEL, port: '1-2' }

describe('who moves a capture that ended or failed (R1, R2)', () => {
  it('a holder lets go: the waiting part takes it, the part dead on it does not', async () => {
    for (const id of ['D', 'H', 'W']) r4Pick(id, 'd')
    render(r4Host([r4Part('D'), r4Part('H'), r4Part('W')]))
    await r4Flush()
    await r4Do(() => r4FailOpen(opens[0]))
    await r4Do(() => r4GoLive(opens[1]))
    expect(r4Log()).toEqual(['D d', 'H d'])
    expect(r4Entry('W')).toMatchObject({ deviceId: null, taken: ['d'] })
    await r4Do(() => r4Entry('H')?.forget())
    expect(r4Log()).toEqual(['D d', 'H d', 'W d'])
    expect(r4Entry('D')).toMatchObject({ deviceId: 'd', stream: { phase: 'failed' } })
    expect(clashes).toEqual([])
    expect(r4Doubles()).toEqual([])
  })

  it.each(['failed', 'live'] as const)(
    'a serial tie that arrives late takes its camera from a pick that is %s',
    async (phase) => {
      r4Pick('U', 'd')
      const parts = [r4Part('U'), r4Part('T')]
      const absent: CameraTie = { kind: 'absent', port: null }
      r4TieSet = { ties: new Map([['T', absent]]), again: () => undefined }
      const { rerender } = render(r4Host(parts))
      await r4Flush()
      await r4Do(() => (phase === 'failed' ? r4FailOpen(opens[0]) : r4GoLive(opens[0])))
      expect(r4Entry('U')?.stream.phase).toBe(phase)
      r4TieSet = { ties: new Map([['T', r4HereD]]), again: () => undefined }
      rerender(r4Host(parts))
      await r4Flush()
      expect(r4Log()).toEqual(['U d', 'T d'])
      expect(r4Entry('U')).toMatchObject({ deviceId: null, taken: ['d'] })
      expect(r4Entry('T')?.deviceId).toBe('d')
      expect(clashes).toEqual([])
      expect(r4Doubles()).toEqual([])
    }
  )

  it('R1: a part the person moves back to its dead camera holds it while it reopens', async () => {
    r4Pick('A', 'd')
    const parts = [r4Part('A'), r4Part('B')]
    render(r4Host(parts))
    await r4Flush()
    await r4Do(() => r4FailOpen(opens[0]))
    await r4Do(() => r4Entry('A')?.forget())
    await r4Do(() => r4Entry('A')?.choose({ deviceId: 'd', label: R4_LABEL }))
    expect(r4Log()).toEqual(['A d', 'A d'])
    expect(r4Entry('A')).toMatchObject({ deviceId: 'd', stream: { phase: 'opening' } })
    await r4Do(() => r4Entry('B')?.choose({ deviceId: 'd', label: R4_LABEL }))
    expect(r4Log()).toEqual(['A d', 'A d'])
    expect(r4Entry('B')).toMatchObject({ deviceId: null, taken: ['d'] })
    expect(clashes).toEqual([])
    expect(r4Doubles()).toEqual([])
  })
})

const r4Choose = (part: string, deviceId: string): Promise<void> =>
  r4Do(() => r4Entry(part)?.choose({ deviceId, label: R4_LABEL }))

describe('round 5: an open in flight, a same-camera pick, a tie that lets go', () => {
  it('a later part with its open in flight keeps it when an earlier part picks it (finding 2)', async () => {
    render(r4Host([r4Part('A'), r4Part('B')]))
    await r4Flush()
    await r4Choose('B', 'd1')
    const flight = opens[0]
    expect(r4Log()).toEqual(['B d1'])
    await r4Choose('A', 'd1')
    expect(r4Log()).toEqual(['B d1'])
    expect(r4LastOpen('B')).toBe(flight)
    expect(r4Status(flight)).toBe('inflight')
    expect(r4Active('B')).toBe('d1')
    expect(r4Entry('B')).toMatchObject({ deviceId: 'd1', stream: { phase: 'opening' } })
    expect(r4Entry('A')).toMatchObject({ deviceId: null, taken: ['d1'] })
    expect(clashes).toEqual([])
  })

  it('a part live on d1 that picks d1 again stays on the same open (finding 3)', async () => {
    r4Pick('A', 'd1')
    render(r4Host([r4Part('A')]))
    await r4Flush()
    await r4Do(() => r4GoLive(opens[0]))
    const live = opens[0]
    await r4Choose('A', 'd1')
    expect(r4Log()).toEqual(['A d1'])
    expect(r4LastOpen('A')).toBe(live)
    expect(r4Status(live)).toBe('live')
    expect(r4Entry('A')?.stream).toMatchObject({ phase: 'live', stream: live.source?.stream })
  })

  it('a dead part a tie moved off its camera waits, and takes it once when the tie lets go (finding 1)', async () => {
    r4Pick('U', 'd')
    const parts = [r4Part('U'), r4Part('T')]
    const absent: CameraTie = { kind: 'absent', port: null }
    r4TieSet = { ties: new Map([['T', absent]]), again: () => undefined }
    const { rerender } = render(r4Host(parts))
    await r4Flush()
    await r4Do(() => r4FailOpen(opens[0]))
    r4TieSet = { ties: new Map([['T', r4HereD]]), again: () => undefined }
    rerender(r4Host(parts))
    await r4Flush()
    expect(r4Entry('U')).toMatchObject({ deviceId: null, stream: { phase: 'no_pick' } })
    r4TieSet = { ties: new Map([['T', absent]]), again: () => undefined }
    rerender(r4Host(parts))
    await r4Flush()
    expect(r4Log()).toEqual(['U d', 'T d', 'U d'])
    expect(r4Entry('U')).toMatchObject({ deviceId: 'd', stream: { phase: 'opening' } })
    for (let k = 0; k < 4; k += 1) {
      rerender(r4Host(parts))
      await r4Flush()
    }
    expect(r4Log()).toEqual(['U d', 'T d', 'U d'])
    expect(clashes).toEqual([])
    expect(r4Doubles()).toEqual([])
  })
})

// ---- the walk ----

const R4_CAMERAS = ['d1', 'd2'] as const
const R4_WALKS = 1_000
const R4_EVENTS = 12
const R4_ABSENT: CameraTie = { kind: 'absent', port: null }
const R4_HERE: Readonly<Record<string, CameraTie>> = Object.fromEntries(
  R4_CAMERAS.map((device, k) => [
    device,
    { kind: 'here', deviceId: device, label: R4_LABEL, port: `1-${k + 1}` }
  ])
)

type R4Event =
  | { kind: 'live'; open: R4Open }
  | { kind: 'fail'; open: R4Open }
  | { kind: 'end'; open: R4Open }
  | { kind: 'pick'; part: string; device: string }
  | { kind: 'change'; part: string }
  | { kind: 'leave'; part: string }
  | { kind: 'back'; part: string }
  /** A serial tie to the camera arrives for the part. */
  | { kind: 'tie'; part: string; device: string }
  /** The part's serial tie turns absent. */
  | { kind: 'untie'; part: string }

/** A small LCG; the seed is scrambled (murmur3's fmix32, then 4 warm-up draws), so the first
 *  draws differ across neighbouring seeds (review r5). */
class R4Lcg {
  private state: number
  constructor(seed: number) {
    let h = seed >>> 0
    h = Math.imul(h ^ (h >>> 16), 0x85eb_ca6b)
    h = Math.imul(h ^ (h >>> 13), 0xc2b2_ae35)
    this.state = (h ^ (h >>> 16)) >>> 0
    for (let k = 0; k < 4; k += 1) this.below(2)
  }
  below(n: number): number {
    this.state = (Math.imul(this.state, 1_664_525) + 1_013_904_223) >>> 0
    return Math.floor((this.state / 2 ** 32) * n)
  }
}

/** The test's own log of the bench: never read from the rule's output. */
interface R4Walk {
  ids: readonly string[]
  bench: Set<string>
  /** The person's camera per part: the last pick, null after Change camera. */
  picks: Map<string, string | null>
  /** A part's serial tie: the camera it names, or null once absent; no entry: untied. */
  ties: Map<string, string | null>
  /** Devices a part's own capture ended or failed on since the person last acted for it. */
  dead: Map<string, Set<string>>
  rerender: (ui: ReactElement) => void
}

const r4OnBench = (w: R4Walk): BenchPart[] =>
  w.ids.filter((id) => w.bench.has(id)).map((id) => r4Part(id))

/** The fake ties hook's answer: the walk's ties of the parts that run (as useCameraTies). */
function r4SetTies(w: R4Walk): void {
  const ties = new Map(
    [...w.ties].map(([id, device]) => [id, device === null ? R4_ABSENT : R4_HERE[device]] as const)
  )
  r4TieSet = { ties, again: R4_UNTIED.again }
}

const r4TiedTo = (w: R4Walk, part: string): string | null => w.ties.get(part) ?? null

function r4Choices(w: R4Walk): R4Event[][] {
  const inflight = opens.filter((open) => r4Status(open) === 'inflight')
  const lives = [...current.keys()].flatMap((part) => {
    const last = r4LastOpen(part)
    return last !== undefined && r4Active(part) !== null && r4Status(last) === 'live' ? [last] : []
  })
  const on = w.ids.filter((id) => w.bench.has(id))
  const untied = on.filter((id) => !w.ties.has(id))
  const free = R4_CAMERAS.filter((device) => ![...w.ties.values()].includes(device))
  const groups: R4Event[][] = [
    inflight.map((open) => ({ kind: 'live', open })),
    inflight.map((open) => ({ kind: 'fail', open })),
    lives.map((open) => ({ kind: 'end', open })),
    untied.flatMap((part) => R4_CAMERAS.map((device) => ({ kind: 'pick', part, device }) as const)),
    untied.map((part) => ({ kind: 'change', part })),
    on.map((part) => ({ kind: 'leave', part })),
    w.ids.filter((id) => !w.bench.has(id)).map((part) => ({ kind: 'back', part })),
    on
      .filter((id) => r4TiedTo(w, id) === null)
      .flatMap((part) => free.map((device) => ({ kind: 'tie', part, device }) as const)),
    on.filter((id) => r4TiedTo(w, id) !== null).map((part) => ({ kind: 'untie', part }))
  ]
  return groups.filter((group) => group.length > 0)
}

const r4Name = (e: R4Event): string =>
  'open' in e
    ? `${e.kind} ${e.open.part}:${e.open.device}`
    : `${e.kind} ${e.part}${'device' in e ? `:${e.device}` : ''}`

/** Parts waiting for the device, earliest first, from the test's own log (review r5, ruling 4):
 *  on the bench, untied, the person's last action a pick of it, no open in flight or live, and
 *  not dead on it since (a part a tie moved off its camera is not dead on it: ruling 3). */
const r4Waiting = (w: R4Walk, device: string): string[] =>
  w.ids.filter(
    (id) =>
      w.bench.has(id) &&
      !w.ties.has(id) &&
      w.picks.get(id) === device &&
      r4Active(id) === null &&
      w.dead.get(id)?.has(device) !== true
  )

interface R4Before {
  /** Parts with an open in flight or live: that open. */
  active: Map<string, R4Open>
  /** Each mounted part's device as its hook was handed it. */
  devices: Map<string, string | null>
  waiting: Map<string, string[]>
  /** The walk's ties before the event. */
  ties: Map<string, string | null>
  opened: number
}

function r4Snapshot(w: R4Walk): R4Before {
  const active = new Map<string, R4Open>()
  for (const part of current.keys()) {
    const last = r4LastOpen(part)
    if (r4Active(part) !== null && last !== undefined) active.set(part, last)
  }
  const waiting = new Map(R4_CAMERAS.map((device) => [device, r4Waiting(w, device)]))
  const ties = new Map(w.ties)
  return { active, devices: new Map(current), waiting, ties, opened: opens.length }
}

const r4ActiveOn = (before: R4Before, part: string): string | null =>
  before.active.get(part)?.device ?? null

const r4Subject = (e: R4Event): string => ('open' in e ? e.open.part : e.part)

/** The camera a tie takes in this event (a tie arriving, or a tied part coming back), else null. */
function r4TieTakes(before: R4Before, e: R4Event): string | null {
  if (e.kind === 'tie') return e.device
  return e.kind === 'back' ? (before.ties.get(e.part) ?? null) : null
}

type R4Release = (e: R4Event, tied: string | null, streams: string | null) => string | null
const r4Moves: R4Release = (e, _tied, streams) =>
  'device' in e && streams === e.device ? null : streams
const r4Dies: R4Release = (_e, tied, streams) => (tied === null ? streams : null)

/** What each kind of event lets go of: a tied part holds its tie's camera whatever its phase;
 *  any other part holds the device it has an open in flight or live on. */
const R4_RELEASES: Record<R4Event['kind'], R4Release> = {
  live: () => null,
  back: () => null,
  fail: r4Dies,
  end: r4Dies,
  pick: r4Moves,
  tie: r4Moves,
  change: (_e, _tied, streams) => streams,
  leave: (_e, tied, streams) => tied ?? streams,
  untie: (_e, tied) => tied
}

function r4Released(e: R4Event, before: R4Before): string | null {
  const subject = r4Subject(e)
  // a stale open (one its part already left) settling lets go of nothing
  if ('open' in e && before.active.get(subject) !== e.open) return null
  return R4_RELEASES[e.kind](e, before.ties.get(subject) ?? null, r4ActiveOn(before, subject))
}

/** The walk's own log, before the event's checks: what the person did, and the ties. */
function r4LogAction(w: R4Walk, e: R4Event, before: R4Before): void {
  if (e.kind === 'pick') w.picks.set(e.part, e.device)
  if (e.kind === 'change') w.picks.set(e.part, null)
  if (e.kind === 'leave') w.bench.delete(e.part)
  if (e.kind === 'back') w.bench.add(e.part)
  if (e.kind === 'tie') w.ties.set(e.part, e.device)
  if (e.kind === 'untie') w.ties.set(e.part, null)
  // a person's action (and a tie that arrives: the camera found anew) forgets what died; a pick
  // or a tie of the device the part already sits on changes nothing (its run goes on, dead or not)
  const part = r4Subject(e)
  const same = 'device' in e && before.devices.get(part) === e.device
  if (['pick', 'change', 'leave', 'tie'].includes(e.kind) && !same) w.dead.set(part, new Set())
}

async function r4Apply(w: R4Walk, e: R4Event): Promise<void> {
  if (e.kind === 'leave' || e.kind === 'back' || e.kind === 'tie' || e.kind === 'untie') {
    r4SetTies(w)
    w.rerender(r4Host(r4OnBench(w)))
    await r4Flush()
    return
  }
  await r4Do(() => {
    if (e.kind === 'live') r4GoLive(e.open)
    else if (e.kind === 'fail') r4FailOpen(e.open)
    else if (e.kind === 'end') e.open.source?.fakeTrack.dispatchEvent(new Event('ended'))
    else if (e.kind === 'pick') r4Entry(e.part)?.choose({ deviceId: e.device, label: R4_LABEL })
    else r4Entry(e.part)?.forget()
  })
}

/** The opens the event itself may cause for its own part (finding 3: a pick or a tie of the
 *  device the part already sits on, streaming or dead, keeps its run and opens nothing). */
function r4OwnOpen(w: R4Walk, e: R4Event, before: R4Before): string | null {
  const sits = before.devices.get(r4Subject(e)) ?? null
  if (e.kind === 'pick' || e.kind === 'tie') return sits === e.device ? null : e.device
  if (e.kind !== 'back') return null
  return w.ties.has(e.part) ? r4TiedTo(w, e.part) : (w.picks.get(e.part) ?? null)
}

/** I2: no part opens a device it died on since the person last acted for it (a part a tie moved
 *  off its camera is not dead on it: ruling 3). */
const r4CheckDead = (w: R4Walk, fresh: readonly R4Open[]): string[] =>
  fresh.flatMap((open) =>
    w.dead.get(open.part)?.has(open.device) === true
      ? [`I2: ${open.part} reopened ${open.device}, which it died on`]
      : []
  )

/** I2 and I4: what opened during the event, against what the event may cause. */
function r4CheckOpens(w: R4Walk, e: R4Event, before: R4Before): string[] {
  const fresh = opens.slice(before.opened)
  const problems = r4CheckDead(w, fresh)
  const released = r4Released(e, before)
  const taker = released === null ? undefined : before.waiting.get(released)?.[0]
  const own = r4OwnOpen(w, e, before)
  const allowed = (open: R4Open): boolean =>
    (open.part === r4Subject(e) && open.device === own) ||
    (open.device === released && open.part === taker)
  for (const open of fresh) {
    if (!allowed(open)) problems.push(`I2/I4: ${open.part} opened ${open.device}`)
  }
  const takes = fresh.filter((open) => open.device === released).map((open) => open.part)
  if (released !== null && takes.join() !== (taker ?? '')) {
    problems.push(`I4: ${released} released, taken by [${takes.join()}], not ${taker ?? 'nobody'}`)
  }
  return [...problems, ...r4CheckTieOpened(e, own, fresh)]
}

/** A tie that arrives opens its camera (unless its part already had an open on it). */
function r4CheckTieOpened(e: R4Event, own: string | null, fresh: readonly R4Open[]): string[] {
  if (e.kind !== 'tie' || own === null) return []
  return fresh.some((open) => open.part === e.part && open.device === own)
    ? []
    : [`I4: the tie of ${e.part} did not open ${own}`]
}

/** Whether the event is the part's own, or a tie taking its camera (I3's exemptions). */
function r4Exempt(e: R4Event, before: R4Before, part: string, open: R4Open): boolean {
  if ('open' in e) return e.open === open && e.kind !== 'live'
  const mine = r4Subject(e) === part
  if (mine && ['change', 'leave', 'untie'].includes(e.kind)) return true
  if (mine && (e.kind === 'pick' || e.kind === 'tie')) return e.device !== open.device
  return !mine && r4TieTakes(before, e) === open.device
}

/** I3: a part with an open in flight or live before the event still has that same open, in
 *  flight or live, after it, unless the event was its own or a tie took its camera. */
function r4CheckHeld(e: R4Event, before: R4Before): string[] {
  return [...before.active].flatMap(([part, open]) => {
    if (r4Exempt(e, before, part, open)) return []
    const still = r4Active(part) === open.device && r4LastOpen(part) === open
    return still ? [] : [`I3: ${part} lost its open on ${open.device}`]
  })
}

/** After the event: what the part's own capture died on. */
function r4LogDeath(w: R4Walk, e: R4Event, before: R4Before): void {
  if (e.kind !== 'fail' && e.kind !== 'end') return
  const { part, device } = e.open
  if (before.active.get(part) === e.open)
    w.dead.set(part, new Set([...(w.dead.get(part) ?? []), device]))
}

/** After the event: a part a tie moved off its camera asks again; it is not dead on it. */
function r4LogTieMoves(w: R4Walk, e: R4Event, before: R4Before): void {
  const taken = r4TieTakes(before, e)
  if (taken === null) return
  for (const [part, device] of before.devices) {
    const moved = part !== r4Subject(e) && device === taken && current.get(part) !== taken
    if (moved) w.dead.get(part)?.delete(taken)
  }
}

/** What the walks did, so they cannot pass by doing nothing. */
const r4Tally = new Map<string, number>()
const r4Count = (what: string, yes = true): void => {
  if (yes) r4Tally.set(what, (r4Tally.get(what) ?? 0) + 1)
}

/** The camera each part on the bench is after: its tie's, else the person's pick. */
const r4Wants = (w: R4Walk): (string | null)[] =>
  w.ids
    .filter((id) => w.bench.has(id))
    .map((id) => (w.ties.has(id) ? r4TiedTo(w, id) : (w.picks.get(id) ?? null)))

function r4Note(w: R4Walk, e: R4Event, before: R4Before): void {
  r4Count(e.kind)
  const released = r4Released(e, before)
  const waiting = released === null ? 0 : (before.waiting.get(released)?.length ?? 0)
  const taken = r4TieTakes(before, e)
  const sitting = [...before.devices].some(
    ([part, device]) => device === released && part !== r4Subject(e) && !before.active.has(part)
  )
  const wants = r4Wants(w).filter((device) => device !== null)
  r4Count('release', released !== null)
  r4Count('taken', waiting > 0)
  r4Count('two waiting at a release', waiting > 1)
  r4Count('dead part sitting on a released camera', released !== null && sitting)
  r4Count('two parts after one camera', new Set(wants).size < wants.length)
  r4Count('two streaming', before.active.size > 1)
  const streamed = [...before.active].some(([p, o]) => o.device === taken && p !== r4Subject(e))
  r4Count('tie takes a streaming pick', taken !== null && streamed)
  const tieGoes = e.kind === 'untie' || (e.kind === 'leave' && before.ties.get(e.part) != null)
  r4Count('tie lets go to a waiting part', tieGoes && waiting > 0)
}

async function r4Step(w: R4Walk, e: R4Event): Promise<string[]> {
  const before = r4Snapshot(w)
  r4LogAction(w, e, before)
  await r4Apply(w, e)
  const problems = [
    ...clashes.map((clash) => `I1: ${clash}`),
    ...r4Doubles().map((double) => `I1: ${double}`),
    ...r4CheckOpens(w, e, before),
    ...r4CheckHeld(e, before)
  ]
  r4LogDeath(w, e, before)
  r4LogTieMoves(w, e, before)
  r4Note(w, e, before)
  return problems
}

/** Each part's state for a failure message: the walk's log and what the host published. */
function r4PartState(w: R4Walk, id: string): string {
  const entry = r4Entry(id)
  const host = entry === null ? 'off' : `${entry.deviceId ?? '-'}/${entry.stream.phase}`
  const tie = w.ties.has(id) ? (r4TiedTo(w, id) ?? 'absent') : '-'
  const dead = [...(w.dead.get(id) ?? [])].join()
  return `${id}{pick ${w.picks.get(id) ?? '-'}, tie ${tie}, dead[${dead}], ${host}}`
}

const r4State = (w: R4Walk): string => w.ids.map((id) => r4PartState(w, id)).join(' ')

async function r4Walk(seed: number, count: number): Promise<void> {
  const lcg = new R4Lcg(seed)
  const ids = ['P0', 'P1', 'P2'].slice(0, count)
  const picks = new Map<string, string | null>()
  for (const id of ids) {
    const at = lcg.below(R4_CAMERAS.length + 1)
    picks.set(id, at > 0 ? R4_CAMERAS[at - 1] : null)
    if (at > 0) r4Pick(id, R4_CAMERAS[at - 1])
  }
  const { rerender, unmount } = render(r4Host(ids.map(r4Part)))
  const w: R4Walk = { ids, bench: new Set(ids), picks, ties: new Map(), dead: new Map(), rerender }
  await r4Flush()
  const names: string[] = []
  const fail = (what: string[]): string =>
    `seed ${seed}, ${count} parts, events: ${names.join(' | ')}: ${what.join('; ')}; now ${r4State(w)}`
  expect([...clashes, ...r4Doubles()], fail(['I1 at mount'])).toEqual([])
  for (let step = 0; step < R4_EVENTS; step += 1) {
    const groups = r4Choices(w)
    const group = groups[lcg.below(groups.length)]
    const e = group[lcg.below(group.length)]
    names.push(r4Name(e))
    const problems = await r4Step(w, e)
    expect(problems, fail(problems)).toEqual([])
  }
  r4Tally.set('opens', (r4Tally.get('opens') ?? 0) + opens.length)
  unmount()
}

describe('a seeded walk over 2 and 3 parts, ties and 2 cameras (round 4, R3; round 5)', () => {
  it(`${R4_WALKS} walks of ${R4_EVENTS} events keep I1 to I4 after every event`, async () => {
    for (let walk = 0; walk < R4_WALKS; walk += 1) {
      localStorage.clear()
      useCameraPickStore.setState({ picks: {} })
      useCameraStreamStore.setState({ entries: {} })
      opens = []
      current = new Map()
      clashes = []
      r4DepsByPart.clear()
      r4TieSet = R4_UNTIED
      await r4Walk(walk + 1, walk % 2 === 0 ? 2 : 3)
    }
    // Lower bounds at about two thirds of what seeds 1 to 1,000 reach (12,000 events: 4,460
    // opens; 553 releases with a taker, 45 with two waiting, 118 with a dead part sitting on the
    // released camera; a tie took a streaming pick 287 times and let go to a waiting part 213).
    const bounds: Record<string, number> = {
      live: 900,
      fail: 900,
      end: 150,
      pick: 900,
      change: 900,
      leave: 1_200,
      back: 700,
      tie: 1_000,
      untie: 500,
      opens: 3_000,
      taken: 350,
      'two streaming': 1_200,
      'two parts after one camera': 1_500,
      'two waiting at a release': 25,
      'dead part sitting on a released camera': 75,
      'tie takes a streaming pick': 180,
      'tie lets go to a waiting part': 130
    }
    for (const [what, least] of Object.entries(bounds)) {
      expect(r4Tally.get(what) ?? 0, what).toBeGreaterThanOrEqual(least)
    }
  }, 20_000)
})
